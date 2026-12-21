"""HTTP persistence, cancellation and commit-scoped wakeups."""

import http.client
import json
import select
import socket
import struct
import sys
import tempfile
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from pathlib import Path
from unittest.mock import patch

from async_http import WORKERS
from runtime_bus import AppRuntime, RevisionBus
from server import make_server
from storage import load_room, save, uid


class ObservedBus(RevisionBus):
    def __init__(self):
        super().__init__()
        self.changed = threading.Condition()
        self.active = 0

    @contextmanager
    def subscribe(self, target, checkpoint):
        with super().subscribe(target, checkpoint) as subscription:
            with self.changed:
                self.active += 1
                self.changed.notify_all()
            try:
                yield subscription
            finally:
                with self.changed:
                    self.active -= 1
                    self.changed.notify_all()

    def parked(self, count):
        with self.changed:
            return self.changed.wait_for(lambda: self.active == count, timeout=2)


class AsyncRoomHTTP(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.bus = ObservedBus()
        self.service = make_server(
            "127.0.0.1",
            0,
            Path(temp.name) / "site.sqlite3",
            runtime=AppRuntime(bus=self.bus),
        )
        self.addCleanup(self.service.server_close)
        self.thread = threading.Thread(target=self.service.serve_forever, daemon=True)
        self.thread.start()
        self.addCleanup(self.thread.join, 3)
        self.addCleanup(self.service.shutdown)
        self.db = self.service.app.db
        self.host, self.port = self.service.server_address
        self.owner, self.token = self.user("KP")

    def user(self, name, role="member"):
        user = uid()
        with self.db.transaction(True) as con:
            con.execute(
                "INSERT INTO users(id,name,site_role) VALUES(?,?,?)",
                (user, name, role),
            )
            return user, self.db.session(con, user)

    def client(self):
        conn = http.client.HTTPConnection(self.host, self.port, timeout=3)
        self.addCleanup(conn.close)
        return conn

    @staticmethod
    def send(conn, path, data=None, *, token=None, lease=None):
        headers = {"Content-Type": "application/json"}
        if token:
            headers["Cookie"] = "byoh=" + token
        if lease:
            headers["Authorization"] = "Bearer " + lease
        conn.request(
            "GET" if data is None else "POST",
            path,
            body=None if data is None else json.dumps(data).encode(),
            headers=headers,
        )

    @staticmethod
    def read(conn):
        with conn.getresponse() as response:
            body = response.read()
            if response.headers.get_content_type() == "application/json":
                body = json.loads(body)
            return response.status, body, response.headers

    def api(self, path, data=None, *, token=None, lease=None, status=200):
        conn = self.client()
        try:
            self.send(conn, path, data, token=token, lease=lease)
            code, body, _ = self.read(conn)
        finally:
            conn.close()
        self.assertEqual(status, code, body)
        return body

    def room(self, name="room", token=None):
        token = self.token if token is None else token
        room = self.api("/api/rooms", {"name": name}, token=token)["id"]
        return "/api/rooms/" + room

    def act(self, path, op, data, *, token=None, lease=None, key=None):
        return self.api(
            path + "/action",
            {"op": op, "data": data, "id": uid() if key is None else key},
            token=token,
            lease=lease,
        )

    def wait(self, path, revision, *, delay=10, token=None, lease=None):
        conn = self.client()
        cursor = "since" if lease else "after"
        self.send(
            conn,
            f"{path}?{cursor}={revision}&wait={delay}",
            token=token,
            lease=lease,
        )
        return conn

    def assert_parked(self, count):
        self.assertTrue(self.bus.parked(count), self.bus.active)

    def assert_no_response(self, connection):
        self.assertFalse(select.select([connection.sock], [], [], 0.1)[0])

    def test_keep_alive_and_pipeline_use_same_connection(self):
        conn = self.client()
        self.send(conn, "/")
        status, body, headers = self.read(conn)
        self.assertEqual(200, status)
        self.assertIn(b"<!doctype html>", body.lower())
        self.assertEqual("nosniff", headers["X-Content-Type-Options"])
        stream = conn.sock
        self.send(conn, "/api/rooms", {"name": "persistent"}, token=self.token)
        self.assertEqual(200, self.read(conn)[0])
        self.assertIs(stream, conn.sock)
        self.send(conn, "/api/me", token=self.token)
        self.assertEqual("persistent", self.read(conn)[1]["rooms"][0]["name"])
        self.assertIs(stream, conn.sock)

        with socket.create_connection((self.host, self.port), timeout=3) as raw:
            raw.sendall(
                b"GET / HTTP/1.1\r\nHost: local\r\n\r\n"
                b"GET /api/me HTTP/1.1\r\nHost: local\r\nConnection: close\r\n\r\n"
            )
            with raw.makefile("rb") as reader:
                for _ in range(2):
                    self.assertEqual(b"HTTP/1.1 200 OK\r\n", reader.readline())
                    headers = http.client.parse_headers(reader)
                    size = int(headers["Content-Length"])
                    self.assertEqual(size, len(reader.read(size)))
                self.assertEqual(b"", reader.read(1))

    def test_rejects_invalid_request_framing_and_oversize_body(self):
        cases = (
            b"Content-Length: 3\r\nContent-Length: 4\r\n",
            b"Content-Length: 3\r\nTransfer-Encoding: chunked\r\n",
            b"Content-Length: 9437185\r\n",
        )
        for headers in cases:
            with (
                self.subTest(headers=headers),
                socket.create_connection((self.host, self.port), timeout=3) as raw,
            ):
                raw.sendall(
                    b"POST /api/login HTTP/1.1\r\nHost: local\r\n" + headers + b"\r\n"
                )
                with raw.makefile("rb") as reader:
                    self.assertTrue(reader.readline().startswith(b"HTTP/1.1 400 "))

    def test_waiters_use_bounded_workers_and_wake_only_committed_room(self):
        room = self.room()
        other = self.room("other")
        revision = self.api(room, token=self.token)["revision"]
        other_revision = self.api(other, token=self.token)["revision"]
        parked = [self.wait(room, revision, token=self.token) for _ in range(24)]
        unrelated = self.wait(other, other_revision, token=self.token)
        self.assert_parked(25)
        self.assertLessEqual(
            sum(t.name.startswith("byoh-db") for t in threading.enumerate()), WORKERS
        )
        self.api("/api/me", token=self.token)
        with self.assertRaisesRegex(ValueError, "rollback"):
            with self.db.transaction(True) as con:
                state = load_room(con, room.rsplit("/", 1)[1])
                save(con, state)
                raise ValueError("rollback")
        self.assert_no_response(parked[0])
        self.act(
            room, "chat.send", {"channel": "ooc", "text": "committed"}, token=self.token
        )
        for conn in parked:
            code, body, _ = self.read(conn)
            self.assertEqual(200, code)
            self.assertEqual(revision + 1, body["revision"])
            self.assertEqual("committed", body["events"][-1]["text"])
        self.assert_parked(1)
        self.assert_no_response(unrelated)
        unrelated.close()
        self.assert_parked(0)

    def test_concurrent_action_retries_commit_one_event_and_receipt(self):
        room = self.room()
        revision = self.api(room, token=self.token)["revision"]
        action_id = uid()
        starting = threading.Barrier(8)

        def send(_):
            starting.wait(timeout=2)
            return self.act(
                room,
                "chat.send",
                {"channel": "ooc", "text": "one durable action"},
                token=self.token,
                key=action_id,
            )

        with ThreadPoolExecutor(max_workers=8) as callers:
            results = list(callers.map(send, range(8)))
        self.assertEqual([results[0]] * 8, results)
        view = self.api(room, token=self.token)
        self.assertEqual(revision + 1, view["revision"])
        self.assertEqual(
            1, sum(event["text"] == "one durable action" for event in view["events"])
        )

    def test_commit_between_revision_probe_and_subscribe(self):
        room = self.room()
        revision = self.api(room, token=self.token)["revision"]
        entered = threading.Event()
        release = threading.Event()
        probe = self.service.app.poll_target

        def pause(*args):
            target = probe(*args)
            entered.set()
            release.wait(3)
            return target

        with patch.object(self.service.app, "poll_target", pause):
            waiting = self.wait(room, revision, token=self.token)
            try:
                self.assertTrue(entered.wait(2))
                self.act(
                    room,
                    "chat.send",
                    {"channel": "ooc", "text": "raced"},
                    token=self.token,
                )
            finally:
                release.set()
            self.assertEqual(revision + 1, self.read(waiting)[1]["revision"])

    def test_disconnect_read_preserves_next_request_and_releases_reset_peer(self):
        room = self.room()
        revision = self.api(room, token=self.token)["revision"]
        with socket.create_connection((self.host, self.port), timeout=3) as raw:
            raw.sendall(
                (
                    f"GET {room}?after={revision}&wait=10 HTTP/1.1\r\n"
                    f"Host: local\r\nCookie: byoh={self.token}\r\n\r\n"
                ).encode()
            )
            self.assert_parked(1)
            raw.sendall(b"G")
            self.act(
                room,
                "chat.send",
                {"channel": "ooc", "text": "continue"},
                token=self.token,
            )
            raw.sendall(
                b"ET /api/me HTTP/1.1\r\nHost: local\r\nConnection: close\r\n\r\n"
            )
            with raw.makefile("rb") as reader:
                for _ in range(2):
                    self.assertEqual(b"HTTP/1.1 200 OK\r\n", reader.readline())
                    headers = http.client.parse_headers(reader)
                    self.assertTrue(
                        json.loads(reader.read(int(headers["Content-Length"])))
                    )
                self.assertEqual(b"", reader.read(1))

        reset_peer = self.wait(room, revision + 1, token=self.token)
        self.assert_parked(1)
        linger = struct.pack("hh" if sys.platform == "win32" else "ii", 1, 0)
        reset_peer.sock.setsockopt(socket.SOL_SOCKET, socket.SO_LINGER, linger)
        reset_peer.close()
        self.assert_parked(0)
        self.api("/api/me", token=self.token)

    def test_graceful_fin_cancels_parked_poll_without_projecting_or_refreshing_presence(
        self,
    ):
        room = self.room()
        revision = self.api(room, token=self.token)["revision"]
        conn = self.client()
        conn.request(
            "GET",
            f"{room}?after={revision}&wait=10",
            headers={"Connection": "close", "Cookie": "byoh=" + self.token},
        )
        self.assert_parked(1)
        conn.sock.shutdown(socket.SHUT_WR)
        with self.assertRaises(http.client.RemoteDisconnected):
            self.read(conn)
        self.assert_parked(0)

    def test_timeout_future_cursor_and_logout_revocation(self):
        room = self.room()
        revision = self.api(room, token=self.token)["revision"]
        self.assertEqual(
            {"unchanged": True},
            self.api(f"{room}?after={revision}", token=self.token),
        )
        future = self.wait(room, revision + 10, token=self.token)
        self.assertEqual(revision, self.read(future)[1]["revision"])
        timeout = self.wait(room, revision, delay=0.05, token=self.token)
        self.assertEqual(revision, self.read(timeout)[1]["revision"])
        self.assert_parked(0)

        with self.db.transaction(True) as con:
            other_token = self.db.session(con, self.owner)
        browser = self.wait(room, revision, token=self.token)
        other = self.wait(room, revision, token=other_token)
        self.assert_parked(2)
        self.api("/api/logout", {}, token=self.token)
        self.assertEqual(401, self.read(browser)[0])
        self.assert_parked(1)
        self.assert_no_response(other)
        _, admin = self.user("admin", "admin")
        self.api(f"/api/admin/users/{self.owner}/sessions", {}, token=admin)
        self.assertEqual(401, self.read(other)[0])
        self.assert_parked(0)

    def test_delete_account_wakes_parked_browser_and_bridge_after_commit(self):
        path = self.room()
        guest_id, guest = self.user("departing")
        _, admin = self.user("site admin", "admin")
        invite = self.api(path, token=self.token)["invite"]
        self.api("/api/join", {"invite": invite}, token=guest)
        ai = self.act(path, "seat.add", {"name": "Bot"}, token=guest)
        credential = {"credential": ai["credential"]}
        identity = self.api("/api/bridge/identify", credential)
        lease = self.api("/api/bridge/connect", dict(credential, manifest=identity))["lease"]
        revision = self.api("/api/bridge/state", lease=lease)["cursor"]
        browser = self.wait(path, revision, token=guest)
        owner = self.wait(path, revision, token=self.token)
        bridge = self.wait("/api/bridge/state", revision, lease=lease)
        self.assert_parked(3)
        endpoint = f"/api/admin/users/{guest_id}/delete"
        impact = self.api(endpoint, token=admin)["impact"]
        self.api(endpoint, {"impact": impact, "confirmName": "wrong"}, token=admin, status=400)
        self.assert_parked(3)
        self.api(endpoint, {"impact": impact, "confirmName": "departing"}, token=admin)
        self.assertEqual(self.read(browser)[0], 401)
        self.assertEqual(self.read(bridge)[0], 401)
        code, refreshed, _ = self.read(owner)
        self.assertEqual(code, 200)
        self.assertGreater(refreshed["revision"], revision)
        self.assertEqual([s["owner"] for s in refreshed["seats"]], [self.owner])
        self.assert_parked(0)

    def test_terminal_wake_reaches_authorized_browser_and_bridge_only(self):
        room = self.room()
        _, guest = self.user("guest")
        invite = self.api(room, token=self.token)["invite"]
        self.api("/api/join", {"invite": invite}, token=guest)
        self.act(room, "room.settings", {"listen": "off"}, token=self.token)
        agent = self.act(
            room, "seat.add", {"name": "Bot", "persona": "test"}, token=self.token
        )
        credential = agent["credential"]
        identity = self.api("/api/bridge/identify", {"credential": credential})
        descriptor = {"credential": credential, "manifest": identity}
        lease = self.api("/api/bridge/connect", descriptor)["lease"]
        bridge = self.api("/api/bridge/state", lease=lease)
        revision = bridge["cursor"]
        owner_poll = self.wait(room, revision, token=self.token)
        guest_poll = self.wait(room, revision, token=guest)
        bridge_poll = self.wait("/api/bridge/state", revision, lease=lease)
        self.assert_parked(3)
        self.act(
            room,
            "chat.send",
            {"channel": " terminal/" + agent["seat"], "text": "only in terminal"},
            token=self.token,
        )
        self.assertIn("only in terminal", json.dumps(self.read(owner_poll)[1]))
        reply = self.read(bridge_poll)[1]
        self.assertIn("only in terminal", json.dumps(reply["jobs"]))
        self.assert_parked(1)
        self.assert_no_response(guest_poll)
        guest_poll.close()
        self.assert_parked(0)

        bridge_poll = self.wait("/api/bridge/state", reply["cursor"], lease=lease)
        self.assert_parked(1)
        self.api("/api/bridge/connect", descriptor)
        self.assertEqual(401, self.read(bridge_poll)[0])
        self.assert_parked(0)

    def test_retired_ui_and_private_entry_files_are_not_public(self):
        conn = self.client()
        for asset in (
            "ui-versions.js", "app.js", "lobby-events.js", "style.css", "room.js",
            "room.css", "game.js", "game.css", "scenes.js", "scenes.css", "admin.html",
            "admin-v3.css",
        ):
            with self.subTest(asset=asset):
                self.send(conn, "/" + asset)
                self.assertEqual(404, self.read(conn)[0])

    def test_static_routing_mime_types_and_traversal_protection(self):
        import server

        with tempfile.TemporaryDirectory() as web_tmp:
            web_root = Path(web_tmp)
            (web_root / "index.html").write_text("<!doctype html>classic", encoding="utf-8")
            (web_root / "secret.py").write_text("SECRET = 1", encoding="utf-8")
            v3 = web_root / "v3"
            (v3 / "js").mkdir(parents=True)
            (v3 / "css").mkdir(parents=True)
            (v3 / "index.html").write_text("<!doctype html><title>V3</title>", encoding="utf-8")
            (v3 / "js" / "app.js").write_text("export const v = 3;\n", encoding="utf-8")
            (v3 / "css" / "app.css").write_text("body{color:#fff}\n", encoding="utf-8")
            (v3 / "icon.svg").write_text("<svg></svg>", encoding="utf-8")
            (v3 / "manifest.json").write_text('{"name":"v3"}', encoding="utf-8")
            (v3 / ".hidden.json").write_text("{}", encoding="utf-8")
            (v3 / "forbidden.py").write_text("print(1)", encoding="utf-8")

            with patch.object(server, "WEB", web_root):
                conn = self.client()
                self.send(conn, "/")
                status, body, _ = self.read(conn)
                self.assertEqual(200, status)
                self.assertIn(b"<title>V3</title>", body)
                self.assertNotIn(b"classic", body)
                for legacy in ("/index.html", "/v2", "/v2/", "/v2/index.html", "/v3", "/v3/", "/v3/index.html"):
                    for query, clean in (
                        ("", "/"),
                        ("?ui=classic", "/"),
                        ("?ui=v2&room=demo", "/?room=demo"),
                        ("?from=a%2Fb&ui=v3&from=b&%75i=classic", "/?from=a%2Fb&from=b"),
                    ):
                        with self.subTest(legacy=legacy, query=query):
                            self.send(conn, legacy + query)
                            status, body, headers = self.read(conn)
                            self.assertEqual(302, status)
                            self.assertEqual(clean, headers["Location"])
                            self.assertEqual(b"", body)
                self.send(conn, "/?ui=classic&room=demo")
                status, _, headers = self.read(conn)
                self.assertEqual((status, headers["Location"]), (302, "/?room=demo"))

                for path, expected_mime, snippet in (
                    ("/", "text/html; charset=utf-8", b"<title>V3</title>"),
                    ("/v3/js/app.js", "text/javascript; charset=utf-8", b"export const v = 3"),
                    ("/v3/css/app.css", "text/css; charset=utf-8", b"body{color:#fff}"),
                    ("/v3/icon.svg", "image/svg+xml", b"<svg></svg>"),
                    ("/v3/manifest.json", "application/json; charset=utf-8", {"name": "v3"}),
                ):
                    with self.subTest(path=path):
                        self.send(conn, path)
                        status, body, headers = self.read(conn)
                        self.assertEqual(200, status)
                        self.assertEqual(expected_mime, headers["Content-Type"])
                        self.assertEqual("nosniff", headers["X-Content-Type-Options"])
                        if isinstance(snippet, bytes):
                            self.assertIn(snippet, body)
                        else:
                            self.assertEqual(snippet, body)

                for bad_path in (
                    "/v2/js/main.js",
                    "/v2/css/layout.css",
                    "/v2/%2e%2e/index.html",
                    "/v3/../index.html",
                    "/v3/%2e%2e/index.html",
                    "/v3/js/../../secret.py",
                    "/v3/.hidden.json",
                    "/v3/forbidden.py",
                    "/v3/js\\app.js",
                    "/v3/missing.js",
                ):
                    with self.subTest(bad_path=bad_path):
                        self.send(conn, bad_path)
                        status, _, _ = self.read(conn)
                        self.assertEqual(404, status)

                for path in ("/v2/", "/v3/"):
                    self.send(conn, path, {})
                    self.assertEqual(404, self.read(conn)[0])
