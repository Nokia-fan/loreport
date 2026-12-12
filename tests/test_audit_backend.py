"""Comprehensive regression tests for all backend audit fixes (P0/P1/P2/UX)."""

import base64
import http.client
import io
import json
import os
import socket
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch
from urllib.error import HTTPError

from PIL import Image

import async_http
import game
import room
import scenes
import scheduler
import server
from room_runtime import PRESENCE_TTL, RoomRuntime
from runtime_bus import AppRuntime
from server import make_server
from storage import load_map_image, load_room, uid
from test_room import Player


def _png_b64(color="white", size=(80, 80)):
    im = Image.new("RGB", size, color)
    buf = io.BytesIO()
    im.save(buf, "PNG")
    return base64.b64encode(buf.getvalue()).decode("ascii")


def _send_chunked(host, port, path, chunks, *, headers=None):
    hdrs = {
        "Host": f"{host}:{port}",
        "Content-Type": "application/json",
        "Transfer-Encoding": "chunked",
        "Connection": "close",
        **(headers or {}),
    }
    raw_req = f"POST {path} HTTP/1.1\r\n".encode("ascii")
    for k, v in hdrs.items():
        raw_req += f"{k}: {v}\r\n".encode("latin-1")
    raw_req += b"\r\n"
    for chunk in chunks:
        if isinstance(chunk, str):
            chunk = chunk.encode("utf-8")
        if chunk:
            raw_req += f"{len(chunk):x}\r\n".encode("ascii") + chunk + b"\r\n"
    raw_req += b"0\r\n\r\n"
    with socket.create_connection((host, port), timeout=5) as sock:
        sock.sendall(raw_req)
        with sock.makefile("rb") as reader:
            status_line = reader.readline().decode("latin-1")
            code = int(status_line.split()[1])
            resp_headers = http.client.parse_headers(reader)
            length = resp_headers.get("Content-Length")
            body = reader.read(int(length)) if length is not None else reader.read()
            return code, body, resp_headers


class HTTPAndProxyAuditTests(unittest.TestCase):
    def _start(self, *, secure_cookie=False, trust_proxy=(), clock=None):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        rt = (
            AppRuntime(rooms=RoomRuntime(clock=clock, monotonic=clock))
            if clock
            else None
        )
        svc = make_server(
            "127.0.0.1",
            0,
            Path(temp.name) / "http.sqlite3",
            secure_cookie=secure_cookie,
            runtime=rt,
            trust_proxy=trust_proxy,
        )
        self.addCleanup(svc.server_close)
        thread = threading.Thread(target=svc.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(thread.join, 5)
        self.addCleanup(svc.shutdown)
        return svc

    def test_chunked_post_accepted_and_oversize_chunked_rejected(self):
        svc = self._start()
        host, port = svc.server_address
        payload = json.dumps({"name": "ChunkedUser", "password": "chunked-password-1"}).encode()
        code, body, headers = _send_chunked(
            host, port, "/api/register", [payload[:10], payload[10:25], payload[25:]]
        )
        self.assertEqual(code, 200, body)
        self.assertEqual(json.loads(body)["user"]["name"], "ChunkedUser")

        # Streaming MAX_REQUEST_BODY check rejects oversize chunked body cleanly.
        with patch.object(async_http, "MAX_REQUEST_BODY", 64):
            code2, body2, _ = _send_chunked(
                host, port, "/api/login", [b"{" + b"a" * 40, b"b" * 40 + b"}"]
            )
            self.assertEqual(code2, 413, body2)

    def test_trust_proxy_xff_isolates_throttle_and_ignores_spoof_when_untrusted(self):
        svc = self._start(trust_proxy="127.0.0.1/32")
        host, port = svc.server_address
        # Exhaust throttle for real client 203.0.113.10 behind trusted proxy 127.0.0.1.
        for _ in range(45):
            svc.app.throttle("203.0.113.10")
        conn = http.client.HTTPConnection(host, port, timeout=3)
        self.addCleanup(conn.close)
        body = json.dumps({"name": "NoSuchUser", "password": "wrong-password-1"}).encode()
        # Spoofed left-side IP 8.8.8.8 is ignored; rightmost untrusted hop 203.0.113.10 is throttled.
        conn.request(
            "POST",
            "/api/login",
            body=body,
            headers={
                "Content-Type": "application/json",
                "X-Forwarded-For": "8.8.8.8, 203.0.113.10",
            },
        )
        with conn.getresponse() as resp:
            self.assertEqual(resp.status, 400)
            self.assertIn("过于频繁", resp.read().decode("utf-8"))
        # Different real client behind the same proxy succeeds (403 bad credentials, not 400 throttle).
        conn.request(
            "POST",
            "/api/login",
            body=body,
            headers={
                "Content-Type": "application/json",
                "X-Forwarded-For": "203.0.113.99",
            },
        )
        with conn.getresponse() as resp:
            self.assertEqual(resp.status, 403)
            resp.read()

        # Without trust_proxy, X-Forwarded-For is ignored and peer 127.0.0.1 is used.
        untrusted = self._start(trust_proxy=())
        for _ in range(45):
            untrusted.app.throttle("127.0.0.1")
        conn2 = http.client.HTTPConnection(
            untrusted.server_address[0], untrusted.server_address[1], timeout=3
        )
        self.addCleanup(conn2.close)
        conn2.request(
            "POST",
            "/api/login",
            body=body,
            headers={
                "Content-Type": "application/json",
                "X-Forwarded-For": "198.51.100.5",
            },
        )
        with conn2.getresponse() as resp:
            self.assertEqual(resp.status, 400)
            self.assertIn("过于频繁", resp.read().decode("utf-8"))

    def test_cookies_samesite_lax_secure_logout_multi_header_and_env_bool(self):
        with patch.dict(os.environ, {"BYOH_SECURE_COOKIE": "1"}):
            self.assertTrue(server._env_bool("BYOH_SECURE_COOKIE"))
        with patch.dict(os.environ, {"BYOH_SECURE_COOKIE": "0"}):
            self.assertFalse(server._env_bool("BYOH_SECURE_COOKIE"))

        svc = self._start(secure_cookie=True)
        host, port = svc.server_address
        conn = http.client.HTTPConnection(host, port, timeout=3)
        self.addCleanup(conn.close)
        conn.request(
            "POST",
            "/api/register",
            body=json.dumps({"name": "CookieUser", "password": "cookie-password-1"}).encode(),
            headers={"Content-Type": "application/json"},
        )
        with conn.getresponse() as resp:
            self.assertEqual(resp.status, 200)
            set_cookie = resp.headers.get("Set-Cookie", "")
            resp.read()
        self.assertIn("SameSite=Lax", set_cookie)
        self.assertIn("; Secure", set_cookie)
        token = set_cookie.split("byoh=", 1)[1].split(";", 1)[0]

        # Sibling malformed cookies with brackets/spaces + multiple Cookie headers still authenticate.
        with socket.create_connection((host, port), timeout=3) as raw:
            raw.sendall(
                (
                    f"GET /api/me HTTP/1.1\r\n"
                    f"Host: {host}:{port}\r\n"
                    f"Cookie: bad[key]=1; weird name=hello world\r\n"
                    f"Cookie: other=2; byoh={token}\r\n"
                    f"Connection: close\r\n\r\n"
                ).encode("latin-1")
            )
            with raw.makefile("rb") as reader:
                self.assertTrue(reader.readline().startswith(b"HTTP/1.1 200 "))
                hdrs = http.client.parse_headers(reader)
                data = json.loads(reader.read(int(hdrs["Content-Length"])))
                self.assertEqual(data["user"]["name"], "CookieUser")

        # Logout cookie also carries SameSite=Lax and ; Secure.
        conn.request(
            "POST",
            "/api/logout",
            body=b"{}",
            headers={"Content-Type": "application/json", "Cookie": f"byoh={token}"},
        )
        with conn.getresponse() as resp:
            self.assertEqual(resp.status, 200)
            logout_cookie = resp.headers.get("Set-Cookie", "")
            resp.read()
        self.assertIn("SameSite=Lax", logout_cookie)
        self.assertIn("; Secure", logout_cookie)
        self.assertIn("Max-Age=0", logout_cookie)

    def test_origin_host_case_default_ports_and_head_support(self):
        self.assertTrue(
            server._origin_matches_host("https://Example.COM", "example.com:443")
        )
        self.assertTrue(
            server._origin_matches_host("https://example.com:443", "EXAMPLE.COM")
        )
        self.assertTrue(
            server._origin_matches_host("http://example.com:80", "example.com")
        )
        self.assertFalse(
            server._origin_matches_host("https://evil.com", "example.com")
        )
        self.assertFalse(
            server._origin_matches_host("https://example.com:8443", "example.com")
        )

        svc = self._start()
        host, port = svc.server_address
        conn = http.client.HTTPConnection(host, port, timeout=3)
        self.addCleanup(conn.close)
        conn.request("HEAD", "/")
        with conn.getresponse() as resp:
            self.assertEqual(resp.status, 200)
            self.assertGreater(int(resp.headers["Content-Length"]), 0)
            self.assertEqual(resp.read(), b"")

        # POST with uppercase Host / Origin matching default port passes Origin check.
        conn.request(
            "POST",
            "/api/register",
            body=json.dumps({"name": "OriginUser", "password": "origin-password-1"}).encode(),
            headers={
                "Content-Type": "application/json",
                "Host": "EXAMPLE.COM:443",
                "Origin": "https://example.com",
            },
        )
        with conn.getresponse() as resp:
            self.assertEqual(resp.status, 200)
            resp.read()

    def test_maps_etag_304_skips_png_encode_and_sets_cache_control_on_versioned_url(
        self,
    ):
        svc = self._start()
        origin = f"http://{svc.server_address[0]}:{svc.server_address[1]}"
        kp = Player(origin)
        kp.api("/api/register", {"name": "MapKP", "password": "map-password-1"})
        rid = kp.api("/api/rooms", {"name": "MapRoom"})["id"]
        sid = kp.action(rid, "scene.create", {"kind": "map", "name": "Dungeon"})["id"]
        kp.action(rid, "scene.settings", {"scene": sid, "image": _png_b64("red")})
        ai = kp.action(rid, "seat.add", {"name": "MapAI", "role": "pl"})
        ident = kp.api("/api/bridge/identify", {"credential": ai["credential"]})
        lease = kp.api(
            "/api/bridge/connect", {"credential": ai["credential"], "manifest": ident}
        )["lease"]

        # Persisted "map:<sha>" ref and hydrated base64 MUST produce the exact same ETag!
        with svc.app.db.transaction() as con:
            st = load_room(con, rid)
            kp_seat = st["seats"][kp.api(f"/api/rooms/{rid}")["me"]["id"]]
            self.assertTrue(st["scenes"]["items"][0]["image"].startswith("map:"))
            etag_ref = scenes.image_etag(st, kp_seat, sid)
            load_map_image(con, st, sid)
            self.assertFalse(st["scenes"]["items"][0]["image"].startswith("map:"))
            etag_hydrated = scenes.image_etag(st, kp_seat, sid)
            self.assertEqual(etag_ref, etag_hydrated)
            rev_before = st["revision"]

        # Extract cookie from Player's cookie jar for raw http.client ETag assertions.
        jar = next(h.cookiejar for h in kp.client.handlers if hasattr(h, "cookiejar"))
        token = next(c.value for c in jar if c.name == "byoh")
        conn = http.client.HTTPConnection(
            svc.server_address[0], svc.server_address[1], timeout=3
        )
        self.addCleanup(conn.close)
        url = f"/api/rooms/{rid}/maps/{sid}?v=1"
        conn.request("GET", url, headers={"Cookie": f"byoh={token}"})
        with conn.getresponse() as resp:
            self.assertEqual(resp.status, 200)
            etag = resp.headers["ETag"]
            self.assertEqual(etag, etag_ref)
            self.assertEqual(resp.headers["Cache-Control"], "private, no-cache")
            body = resp.read()
            self.assertTrue(body.startswith(b"\x89PNG"))

        # Conditional Cookie GET with If-None-Match returns 304 and never calls scenes.image()!
        with patch.object(scenes, "image", side_effect=AssertionError("must not re-encode")):
            conn.request(
                "GET",
                url,
                headers={"Cookie": f"byoh={token}", "If-None-Match": etag},
            )
            with conn.getresponse() as resp:
                self.assertEqual(resp.status, 304)
                self.assertEqual(resp.headers["ETag"], etag)
                self.assertEqual(resp.headers["Cache-Control"], "private, no-cache")
                self.assertEqual(resp.read(), b"")

        # Bearer GET + If-None-Match 304 also works cleanly and never mutates room revision!
        conn.request("GET", url, headers={"Authorization": f"Bearer {lease}"})
        with conn.getresponse() as resp:
            self.assertEqual(resp.status, 200)
            ai_etag = resp.headers["ETag"]
            self.assertNotEqual(ai_etag, etag)
            self.assertEqual(resp.headers["Cache-Control"], "private, no-cache")
            self.assertTrue(resp.read().startswith(b"\x89PNG"))
        with patch.object(scenes, "image", side_effect=AssertionError("must not re-encode")):
            conn.request(
                "GET",
                url,
                headers={"Authorization": f"Bearer {lease}", "If-None-Match": ai_etag},
            )
            with conn.getresponse() as resp:
                self.assertEqual(resp.status, 304)
                self.assertEqual(resp.headers["ETag"], ai_etag)
                self.assertEqual(resp.headers["Cache-Control"], "private, no-cache")
                self.assertEqual(resp.read(), b"")

        # Neither Cookie nor Bearer GET /maps/ may ever increment room["revision"]!
        with svc.app.db.transaction() as con:
            self.assertEqual(load_room(con, rid)["revision"], rev_before)

    def test_tcp_fin_does_not_refresh_bridge_presence(self):
        now = [1000.0]
        svc = self._start(clock=lambda: now[0])
        origin = f"http://{svc.server_address[0]}:{svc.server_address[1]}"
        owner = Player(origin)
        owner.api("/api/register", {"name": "FinOwner", "password": "fin-password-1"})
        rid = owner.api("/api/rooms", {"name": "FinRoom"})["id"]
        ai = owner.action(rid, "seat.add", {"name": "Bot"})
        ident = owner.api("/api/bridge/identify", {"credential": ai["credential"]})
        lease = owner.api(
            "/api/bridge/connect", {"credential": ai["credential"], "manifest": ident}
        )["lease"]
        rev = owner.api(f"/api/rooms/{rid}")["revision"]

        # Park a bridge long-poll, advance clock past PRESENCE_TTL/2, then close with FIN.
        conn = http.client.HTTPConnection(
            svc.server_address[0], svc.server_address[1], timeout=3
        )
        self.addCleanup(conn.close)
        conn.request(
            "GET",
            f"/api/bridge/state?since={rev}&wait=10",
            headers={"Authorization": f"Bearer {lease}", "Connection": "close"},
        )
        now[0] += PRESENCE_TTL + 5
        conn.sock.shutdown(socket.SHUT_WR)
        with self.assertRaises(http.client.RemoteDisconnected):
            conn.getresponse()

        # Presence must have expired rather than being renewed on FIN.
        with svc.app.db.transaction() as con:
            self.assertFalse(room.recently_seen(con, rid, ai["seat"]))


class SchedulerRoomAndAgentAuditTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.now = [1000.0]
        rt = AppRuntime(
            rooms=RoomRuntime(clock=lambda: self.now[0], monotonic=lambda: self.now[0])
        )
        self.svc = make_server(
            "127.0.0.1", 0, Path(temp.name) / "audit.sqlite3", runtime=rt
        )
        self.addCleanup(self.svc.server_close)
        thread = threading.Thread(target=self.svc.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(thread.join, 5)
        self.addCleanup(self.svc.shutdown)
        self.origin = f"http://127.0.0.1:{self.svc.server_address[1]}"
        self.kp = Player(self.origin)
        self.pl = Player(self.origin)
        self.kp.api("/api/register", {"name": "Keeper", "password": "audit-password-1"})
        self.pl.api("/api/register", {"name": "Alice", "password": "audit-password-1"})
        self.rid = self.kp.api("/api/rooms", {"name": "AuditRoom", "ruleset": "coc"})[
            "id"
        ]
        invite = self.kp.api(f"/api/rooms/{self.rid}")["invite"]
        self.pl.api("/api/join", {"invite": invite})

    def _connect_legacy_ai(self, player, name, role="pl", wake=None, draft=False):
        added = player.action(self.rid, "seat.add", {"name": name, "role": role})
        upd = {}
        if wake:
            upd["wake"] = wake
        if draft:
            upd["draft"] = True
        if upd:
            player.action(self.rid, "seat.update", {"seat": added["seat"], **upd})
        ident = player.api("/api/bridge/identify", {"credential": added["credential"]})
        lease = player.api(
            "/api/bridge/connect", {"credential": added["credential"], "manifest": ident}
        )["lease"]
        return added["seat"], lease

    def test_access_revision_narrowing_on_routine_updates(self):
        sid, lease = self._connect_legacy_ai(self.kp, "Bot")
        base_rev = self.kp.api(f"/api/rooms/{self.rid}")["accessRevision"]
        ev_id = self.kp.action(
            self.rid, "chat.send", {"channel": "ic", "text": "hello wrld"}
        )["id"]

        # None of these routine tweaks should bump accessRevision.
        self.kp.action(self.rid, "timeline.edit", {"event": ev_id, "text": "hello world"})
        self.kp.action(self.rid, "room.settings", {"frozen": True})
        self.kp.action(self.rid, "room.settings", {"frozen": False})
        self.kp.action(self.rid, "room.settings", {"dndDC": 15, "teamHP": "exact", "rule": "CoC 7e"})
        self.kp.action(self.rid, "seat.update", {"seat": sid, "wake": "free", "draft": True, "name": "BotRenamed"})
        self.assertEqual(
            self.kp.api(f"/api/rooms/{self.rid}")["accessRevision"], base_rev
        )

        # Real access/visibility changes DO bump accessRevision.
        self.kp.action(self.rid, "room.settings", {"listen": "off"})
        rev1 = self.kp.api(f"/api/rooms/{self.rid}")["accessRevision"]
        self.assertGreater(rev1, base_rev)

        self.kp.action(self.rid, "seat.update", {"seat": sid, "role": "assistant"})
        rev2 = self.kp.api(f"/api/rooms/{self.rid}")["accessRevision"]
        self.assertGreater(rev2, rev1)

        self.kp.action(self.rid, "timeline.edit", {"event": ev_id, "hide": True})
        rev3 = self.kp.api(f"/api/rooms/{self.rid}")["accessRevision"]
        self.assertGreater(rev3, rev2)

    def test_bridge_fail_releases_job_resets_thinking_and_projects_health(self):
        sid, lease = self._connect_legacy_ai(self.kp, "FailBot")
        wake_res = self.kp.action(self.rid, "ai.wake", {"seat": sid})
        self.assertTrue(wake_res["woken"])
        job_id = wake_res["job"]

        # Bridge marks itself thinking, then fails the job.
        self.kp.api(
            "/api/bridge/action",
            {"id": uid(), "op": "bridge.status", "data": {"status": "thinking"}},
            token=lease,
        )
        fail_res = self.kp.api(
            "/api/bridge/action",
            {
                "id": uid(),
                "op": "bridge.fail",
                "data": {
                    "job": job_id,
                    "reason": "429 rate limited at C:\\Users\\secret\\key.txt",
                    "stage": "generate",
                },
            },
            token=lease,
        )
        self.assertEqual(fail_res, {"released": True, "job": job_id})
        self.assertEqual(
            self.kp.api("/api/bridge/state", token=lease)["jobs"], []
        )
        seat_view = next(
            s for s in self.kp.api(f"/api/rooms/{self.rid}")["seats"] if s["id"] == sid
        )
        self.assertEqual(seat_view["status"], "online")
        self.assertEqual(seat_view["health"]["state"], "failed")
        self.assertNotIn("C:\\Users\\secret", seat_view["health"]["reason"])
        self.assertIn("[path]", seat_view["health"]["reason"])

        # Subsequent wake + successful reply clears health back to ok.
        wake2 = self.kp.action(self.rid, "ai.wake", {"seat": sid})
        self.assertTrue(wake2["woken"])
        self.kp.api(
            "/api/bridge/action",
            {
                "id": uid(),
                "op": "bridge.reply",
                "data": {"job": wake2["job"], "text": "Recovered!"},
            },
            token=lease,
        )
        seat_view2 = next(
            s for s in self.kp.api(f"/api/rooms/{self.rid}")["seats"] if s["id"] == sid
        )
        self.assertEqual(seat_view2["health"]["state"], "ok")

    def test_stale_bridge_fail_preserves_live_job_and_ok_health_and_rejects_foreign_local_job(
        self,
    ):
        sid1, lease1 = self._connect_legacy_ai(self.kp, "BotOne")
        sid2, lease2 = self._connect_legacy_ai(self.kp, "BotTwo")

        # 1. Start a live job on BotOne and mark it thinking.
        live = self.kp.action(self.rid, "ai.wake", {"seat": sid1})
        self.assertTrue(live["woken"])
        self.kp.api(
            "/api/bridge/action",
            {"id": uid(), "op": "bridge.status", "data": {"status": "thinking"}},
            token=lease1,
        )
        # Stale bridge.fail for an old/unknown job MUST NOT clobber status or health!
        stale_res = self.kp.api(
            "/api/bridge/action",
            {
                "id": uid(),
                "op": "bridge.fail",
                "data": {"job": "stale-expired-job", "reason": "late timeout", "stage": "generate"},
            },
            token=lease1,
        )
        self.assertEqual(stale_res, {"released": False, "job": "stale-expired-job"})
        seat1 = next(
            s for s in self.kp.api(f"/api/rooms/{self.rid}")["seats"] if s["id"] == sid1
        )
        self.assertEqual(seat1["status"], "thinking")
        self.assertEqual(seat1["health"]["state"], "ok")

        # 2. Complete the live job (health stays ok); another stale bridge.fail MUST NOT overwrite ok!
        self.kp.api(
            "/api/bridge/action",
            {"id": uid(), "op": "bridge.reply", "data": {"job": live["job"], "text": "Done"}},
            token=lease1,
        )
        stale_after_ok = self.kp.api(
            "/api/bridge/action",
            {
                "id": uid(),
                "op": "bridge.fail",
                "data": {"job": "stale-expired-job-2", "reason": "stale err", "stage": "generate"},
            },
            token=lease1,
        )
        self.assertEqual(stale_after_ok, {"released": False, "job": "stale-expired-job-2"})
        seat1_after = next(
            s for s in self.kp.api(f"/api/rooms/{self.rid}")["seats"] if s["id"] == sid1
        )
        self.assertEqual(seat1_after["health"]["state"], "ok")

        # 3. Foreign local- job ID belonging to BotOne MUST be rejected with 403 when called by BotTwo!
        term = self.kp.action(
            self.rid,
            "chat.send",
            {"channel": f"terminal/{sid1}", "text": "check status"},
        )
        local_id = term["id"]
        self.assertTrue(local_id.startswith("local-"))
        with self.assertRaises(HTTPError) as err:
            self.kp.api(
                "/api/bridge/action",
                {
                    "id": uid(),
                    "op": "bridge.fail",
                    "data": {"job": local_id, "reason": "foreign attack", "stage": "generate"},
                },
                token=lease2,
            )
        self.assertEqual(err.exception.code, 403)
        # BotOne's awaiting local job is untouched and can be released cleanly by BotOne itself.
        self.assertEqual(
            [j["id"] for j in self.kp.api("/api/bridge/state", token=lease1)["jobs"]],
            [local_id],
        )
        own_local_fail = self.kp.api(
            "/api/bridge/action",
            {
                "id": uid(),
                "op": "bridge.fail",
                "data": {"job": local_id, "reason": "local error", "stage": "generate"},
            },
            token=lease1,
        )
        self.assertEqual(own_local_fail, {"released": True, "job": local_id})
        self.assertEqual(self.kp.api("/api/bridge/state", token=lease1)["jobs"], [])
        seat1_failed = next(
            s for s in self.kp.api(f"/api/rooms/{self.rid}")["seats"] if s["id"] == sid1
        )
        self.assertEqual(seat1_failed["health"]["state"], "failed")

    def test_lobby_agent_report_wake_failure_projects_onto_in_room_seat_and_survives_settings(
        self,
    ):
        agent = self.kp.api("/api/agents", {"name": "LobbyBot", "requestId": uid()})
        pair = self.kp.api(f"/api/agents/{agent['id']}/pair", {"requestId": uid()})
        token = self.kp.api("/api/bridge/agent-pair", {"code": pair["code"]})["token"]
        self.kp.api(f"/api/agents/{agent['id']}/room", {"room": self.rid})
        target = self.kp.api("/api/bridge/agent-target", token=token)["target"]
        self.kp.api(
            "/api/bridge/agent-enter",
            {
                "room": target["room"],
                "seat": target["seat"],
                "generation": target["generation"],
                "manifest": target,
            },
            token=token,
        )
        self.kp.api(
            "/api/bridge/agent-report",
            {
                "generation": target["generation"],
                "target": {
                    "room": target["room"],
                    "seat": target["seat"],
                    "accessRevision": target["accessRevision"],
                },
                "bridge": {"state": "ready", "recovery": "memory"},
                "wake": {
                    "host": "dsh",
                    "capability": "cold",
                    "verification": "probed",
                    "state": "failed",
                    "reason": "upstream 502 error",
                },
            },
            token=token,
        )
        seat_view = next(
            s
            for s in self.kp.api(f"/api/rooms/{self.rid}")["seats"]
            if s["id"] == target["seat"]
        )
        self.assertEqual(seat_view["health"]["state"], "failed")
        self.assertEqual(seat_view["health"]["reason"], "upstream 502 error")

        # Even after an accessRevision bump (listen change), agent_report stays alive & no 409!
        self.kp.action(self.rid, "room.settings", {"listen": "off"})
        self.assertEqual(
            self.kp.api(
                "/api/bridge/agent-report",
                {
                    "generation": target["generation"],
                    "target": {
                        "room": target["room"],
                        "seat": target["seat"],
                        "accessRevision": target["accessRevision"],
                    },
                    "bridge": {"state": "ready", "recovery": "memory"},
                    "wake": {
                        "host": "dsh",
                        "capability": "cold",
                        "verification": "probed",
                        "state": "retrying",
                        "reason": "retrying after 429",
                    },
                },
                token=token,
            ),
            {"ok": True},
        )
        seat_view2 = next(
            s
            for s in self.kp.api(f"/api/rooms/{self.rid}")["seats"]
            if s["id"] == target["seat"]
        )
        self.assertEqual(seat_view2["health"]["state"], "retrying")

    def test_offline_ai_never_steals_quota_or_combat_referee_and_ai_kp_gets_combat_decision(
        self,
    ):
        # Create an offline (never connected) AI KP and an online AI KP.
        self.kp.action(self.rid, "seat.add", {"name": "OfflineKP", "role": "kp"})
        online_kp, kp_lease = self._connect_legacy_ai(self.kp, "OnlineKP", role="kp")
        # Create an offline free AI PL and an online free AI PL with publicLimit=1.
        self.kp.action(self.rid, "seat.add", {"name": "OfflinePL", "role": "pl"})
        online_pl, pl_lease = self._connect_legacy_ai(
            self.kp, "OnlinePL", role="pl", wake="free"
        )
        self.kp.action(self.rid, "room.settings", {"publicLimit": 1})
        self.pl.action(self.rid, "chat.send", {"channel": "ic", "text": "anyone there?"})
        pl_jobs = self.kp.api("/api/bridge/state", token=pl_lease)["jobs"]
        self.assertEqual(len(pl_jobs), 1)
        self.kp.api(
            "/api/bridge/action",
            {"id": uid(), "op": "bridge.reply", "data": {"job": pl_jobs[0]["id"], "text": "here"}},
            token=pl_lease,
        )

        # Enter combat: human ends turn -> OnlineKP (not OfflineKP!) wakes with decision="combat".
        pl_seat = self.pl.api(f"/api/rooms/{self.rid}")["me"]["id"]
        self.kp.action(self.rid, "game.mode", {"mode": "combat"})
        self.kp.action(
            self.rid, "game.unit", {"id": "p1", "name": "Alice", "seat": pl_seat, "score": 20}
        )
        self.kp.action(
            self.rid,
            "game.unit",
            {"id": "npc1", "name": "Cultist", "controller": online_kp, "score": 10},
        )
        self.kp.action(self.rid, "game.next", {})
        self.pl.action(self.rid, "game.end_turn", {})
        ref_jobs = self.kp.api("/api/bridge/state", token=kp_lease)["jobs"]
        self.assertEqual(len(ref_jobs), 1)
        self.assertEqual(ref_jobs[0]["decision"], "combat")
        self.assertEqual(ref_jobs[0]["wakeReason"], "turn")
        # Referee finishes and advances to its own AI-controlled NPC -> also gets decision="combat"!
        self.kp.api(
            "/api/bridge/action",
            {"id": uid(), "op": "bridge.reply", "data": {"job": ref_jobs[0]["id"], "text": "Cultist acts"}},
            token=kp_lease,
        )
        self.kp.action(self.rid, "game.next", {})
        npc_jobs = self.kp.api("/api/bridge/state", token=kp_lease)["jobs"]
        self.assertEqual(len(npc_jobs), 1)
        self.assertEqual(npc_jobs[0]["decision"], "combat")

    def test_concurrent_human_epoch_race_allows_already_reserved_ai_reply(self):
        bot1, lease1 = self._connect_legacy_ai(self.kp, "BotOne")
        bot2, lease2 = self._connect_legacy_ai(self.kp, "BotTwo")
        self.kp.action(self.rid, "room.settings", {"publicLimit": 1})
        self.kp.action(self.rid, "chat.send", {"channel": "ic", "text": "@BotOne think"})
        job1 = self.kp.api("/api/bridge/state", token=lease1)["jobs"][0]["id"]

        # While BotOne is thinking, another human speaks and consumes the new epoch's 1 slot with BotTwo.
        self.pl.action(self.rid, "chat.send", {"channel": "ic", "text": "@BotTwo reply"})
        job2 = self.kp.api("/api/bridge/state", token=lease2)["jobs"][0]["id"]

        # BotOne's already-reserved job MUST NOT fail with 403!
        res1 = self.kp.api(
            "/api/bridge/action",
            {"id": uid(), "op": "bridge.reply", "data": {"job": job1, "text": "BotOne finished"}},
            token=lease1,
        )
        self.assertIn("eventId", res1)
        self.assertEqual(self.kp.api("/api/bridge/state", token=lease1)["jobs"], [])
        res2 = self.kp.api(
            "/api/bridge/action",
            {"id": uid(), "op": "bridge.reply", "data": {"job": job2, "text": "BotTwo finished"}},
            token=lease2,
        )
        self.assertIn("eventId", res2)

    def test_no_reviewer_discard_emits_visible_system_notice_without_leaking_text(self):
        bot, lease = self._connect_legacy_ai(self.kp, "DraftBot", draft=True)
        self.kp.action(self.rid, "room.settings", {"listen": "off"})
        ch = self.pl.action(self.rid, "thread.create", {"members": [bot]})["channel"]
        self.pl.action(self.rid, "chat.send", {"channel": ch, "text": "secret hello"})
        job = self.kp.api("/api/bridge/state", token=lease)["jobs"][0]["id"]
        res = self.kp.api(
            "/api/bridge/action",
            {"id": uid(), "op": "bridge.reply", "data": {"job": job, "text": "TOP_SECRET_DRAFT"}},
            token=lease,
        )
        self.assertEqual(res, {"discarded": True, "reason": "no_reviewer"})
        for viewer in (self.pl, self.kp):
            sys_texts = [
                e["text"]
                for e in viewer.api(f"/api/rooms/{self.rid}")["events"]
                if e["channel"] == "system"
            ]
            self.assertTrue(any("缺少可见审核人" in t for t in sys_texts))
            self.assertFalse(any("TOP_SECRET_DRAFT" in t for t in sys_texts))

    def test_ai_wake_channel_and_clear_chinese_reasons(self):
        offline = self.kp.action(self.rid, "seat.add", {"name": "Sleepy"})["seat"]
        r_off = self.kp.action(self.rid, "ai.wake", {"seat": offline})
        self.assertFalse(r_off["woken"])
        self.assertIn("离线", r_off["reason"])

        bot, lease = self._connect_legacy_ai(self.kp, "Awake")
        r_ooc = self.kp.action(self.rid, "ai.wake", {"seat": bot, "channel": "ooc"})
        self.assertTrue(r_ooc["woken"])
        self.assertEqual(
            self.kp.api("/api/bridge/state", token=lease)["jobs"][0]["channel"], "ooc"
        )
        # Second wake while busy returns clear Chinese reason.
        r_busy = self.kp.action(self.rid, "ai.wake", {"seat": bot})
        self.assertFalse(r_busy["woken"])
        self.assertIn("思考", r_busy["reason"])

    def test_timeline_edit_restore_v3_v2_v1_and_targeted_cancel(self):
        bot, lease = self._connect_legacy_ai(self.kp, "EditBot")
        ev1 = self.kp.action(self.rid, "chat.send", {"channel": "ic", "text": "v1"})["id"]
        self.kp.action(self.rid, "timeline.edit", {"event": ev1, "text": "v2"})
        self.kp.action(self.rid, "timeline.edit", {"event": ev1, "text": "v3"})
        # Restore twice: v3 -> v2 -> v1 (no ping-pong!).
        self.kp.action(self.rid, "timeline.edit", {"event": ev1, "restore": True})
        text_after_1 = next(
            e["text"]
            for e in self.kp.api(f"/api/rooms/{self.rid}")["events"]
            if e["id"] == ev1
        )
        self.assertEqual(text_after_1, "v2")
        self.kp.action(self.rid, "timeline.edit", {"event": ev1, "restore": True})
        text_after_2 = next(
            e["text"]
            for e in self.kp.api(f"/api/rooms/{self.rid}")["events"]
            if e["id"] == ev1
        )
        self.assertEqual(text_after_2, "v1")
        with self.assertRaises(HTTPError) as err:
            self.kp.action(self.rid, "timeline.edit", {"event": ev1, "restore": True})
        self.assertEqual(err.exception.code, 400)

        # Editing an unrelated event text does NOT cancel Bot's in-flight job in the same channel!
        self.kp.action(self.rid, "chat.send", {"channel": "ic", "text": "@EditBot stay active"})
        active_job = self.kp.api("/api/bridge/state", token=lease)["jobs"][0]["id"]
        self.kp.action(self.rid, "timeline.edit", {"event": ev1, "text": "v1-typo-fixed"})
        self.assertEqual(
            self.kp.api("/api/bridge/state", token=lease)["jobs"][0]["id"], active_job
        )

    def test_dm_history_visibility_on_listen_enable_and_respects_explicit_exclusion(self):
        self.kp.action(self.rid, "room.settings", {"listen": "off"})
        other = Player(self.origin)
        other.api("/api/register", {"name": "Bob", "password": "audit-password-1"})
        other.api(
            "/api/join", {"invite": self.kp.api(f"/api/rooms/{self.rid}")["invite"]}
        )
        bob_seat = other.api(f"/api/rooms/{self.rid}")["me"]["id"]
        ch = self.pl.action(self.rid, "thread.create", {"members": [bob_seat]})["channel"]
        self.pl.action(self.rid, "chat.send", {"channel": ch, "text": "historical dm secret"})
        self.assertNotIn("historical dm secret", json.dumps(self.kp.api(f"/api/rooms/{self.rid}")))

        # KP turns listen back on -> historical DM messages become visible!
        self.kp.action(self.rid, "room.settings", {"listen": "read"})
        self.assertIn("historical dm secret", json.dumps(self.kp.api(f"/api/rooms/{self.rid}")))

        # Newly promoted assistant with `secrets` also sees historical DM!
        third = Player(self.origin)
        third.api("/api/register", {"name": "Carol", "password": "audit-password-1"})
        third.api(
            "/api/join", {"invite": self.kp.api(f"/api/rooms/{self.rid}")["invite"]}
        )
        carol_seat = third.api(f"/api/rooms/{self.rid}")["me"]["id"]
        self.assertNotIn("historical dm secret", json.dumps(third.api(f"/api/rooms/{self.rid}")))
        self.kp.action(
            self.rid,
            "seat.update",
            {"seat": carol_seat, "role": "assistant", "permissions": ["secrets"]},
        )
        self.assertIn("historical dm secret", json.dumps(third.api(f"/api/rooms/{self.rid}")))

        # Explicit exclusion of a thread member (audience smaller than thread members) is still hidden.
        with self.svc.app.db.transaction() as con:
            state = load_room(con, self.rid)
            kp_seat = next(s for s in state["seats"].values() if s["role"] == "kp")
            self.assertFalse(
                room.visible(
                    state,
                    kp_seat,
                    {"channel": ch, "audience": [bob_seat]},
                )
            )

    def test_mention_case_insensitive_card_name_and_human_ai_tie_break(self):
        # AI named "Alice" (same name as human player Alice!) + character card "Sherlock".
        ai_alice, lease_alice = self._connect_legacy_ai(self.kp, "Alice")
        self.kp.action(
            self.rid,
            "game.card_create",
            {"id": "card-ai", "seat": ai_alice, "name": "Sherlock"},
        )
        # Human-vs-AI name tie: @alice (lowercase!) breaks cleanly in favor of AI Alice.
        self.kp.action(self.rid, "chat.send", {"channel": "ic", "text": "@alice investigate"})
        jobs = self.kp.api("/api/bridge/state", token=lease_alice)["jobs"]
        self.assertEqual(len(jobs), 1)
        self.kp.api(
            "/api/bridge/action",
            {"id": uid(), "op": "bridge.reply", "data": {"job": jobs[0]["id"], "text": "on it"}},
            token=lease_alice,
        )
        # Mention by character card name (case-insensitive @sherlock) wakes AI Alice too!
        self.kp.action(self.rid, "chat.send", {"channel": "ic", "text": "@sherlock check clues"})
        jobs2 = self.kp.api("/api/bridge/state", token=lease_alice)["jobs"]
        self.assertEqual(len(jobs2), 1)

    def test_invite_rotate_seat_remove_and_room_leave(self):
        old_invite = self.kp.api(f"/api/rooms/{self.rid}")["invite"]
        rotated = self.kp.action(self.rid, "invite.rotate", {})
        new_invite = rotated["invite"]
        self.assertNotEqual(old_invite, new_invite)

        joiner = Player(self.origin)
        joiner.api("/api/register", {"name": "Joiner", "password": "audit-password-1"})
        with self.assertRaises(HTTPError) as err:
            joiner.api("/api/join", {"invite": old_invite})
        self.assertEqual(err.exception.code, 400)
        joiner.api("/api/join", {"invite": new_invite})
        joiner_seat = joiner.api(f"/api/rooms/{self.rid}")["me"]["id"]

        # KP kicks joiner -> joiner loses access immediately.
        self.kp.action(self.rid, "seat.remove", {"seat": joiner_seat})
        with self.assertRaises(HTTPError) as err2:
            joiner.api(f"/api/rooms/{self.rid}")
        self.assertEqual(err2.exception.code, 403)

        # Non-owner human self-leaves via room.leave; owner cannot leave own room.
        with self.assertRaises(HTTPError) as err3:
            self.kp.action(self.rid, "room.leave", {})
        self.assertEqual(err3.exception.code, 403)
        self.assertEqual(self.pl.action(self.rid, "room.leave", {}), {"left": True})
        with self.assertRaises(HTTPError) as err4:
            self.pl.api(f"/api/rooms/{self.rid}")
        self.assertEqual(err4.exception.code, 403)

    def test_claim_open_legacy_keeps_campaign_room_and_reset_memory_endpoints(self):
        legacy_ai = self.kp.action(self.rid, "seat.add", {"name": "OldBot", "role": "kp"})
        agent = self.kp.api(
            "/api/agents",
            {"legacyRoom": self.rid, "legacySeat": legacy_ai["seat"], "requestId": uid()},
        )
        # Open campaign room stays activeRoom (does NOT bounce to Lounge!).
        self.assertEqual(agent["activeRoom"], self.rid)
        self.assertEqual(agent["activeSeat"], legacy_ai["seat"])
        self.assertEqual(agent["role"], "kp")

        pair = self.kp.api(f"/api/agents/{agent['id']}/pair", {"requestId": uid()})
        token = self.kp.api("/api/bridge/agent-pair", {"code": pair["code"]})["token"]
        t1 = self.kp.api("/api/bridge/agent-target", token=token)["target"]
        self.assertTrue(t1["fresh"])
        lease1 = self.kp.api(
            "/api/bridge/agent-enter",
            {"room": t1["room"], "seat": t1["seat"], "generation": t1["generation"], "manifest": t1},
            token=token,
        )["lease"]
        self.assertFalse(self.kp.api("/api/bridge/agent-target", token=token)["target"]["fresh"])

        # Bridge-side resetMemory=True re-initializes cleanly and revokes old lease.
        t2 = self.kp.api("/api/bridge/agent-target", token=token)["target"]
        entered = self.kp.api(
            "/api/bridge/agent-enter",
            {
                "room": t2["room"],
                "seat": t2["seat"],
                "generation": t2["generation"],
                "manifest": t2,
                "resetMemory": True,
            },
            token=token,
        )
        self.assertTrue(entered["memoryReset"])
        with self.assertRaises(HTTPError) as err:
            self.kp.api("/api/bridge/state", token=lease1)
        self.assertEqual(err.exception.code, 401)

        # Authenticated owner endpoint POST /api/agents/<id>/reset-seat resets generation to fresh=True.
        self.kp.api(f"/api/agents/{agent['id']}/reset-seat", {})
        t3 = self.kp.api("/api/bridge/agent-target", token=token)["target"]
        self.assertTrue(t3["fresh"])
        self.assertGreater(t3["generation"], t2["generation"])

    def test_reset_seat_enforces_membership_role_and_archive_authorization(self):
        # PL creates a lobby agent, binds it into self.rid, and enters the seat.
        pl_agent = self.pl.api("/api/agents", {"name": "AliceBot", "requestId": uid()})
        pl_pair = self.pl.api(f"/api/agents/{pl_agent['id']}/pair", {"requestId": uid()})
        pl_token = self.pl.api("/api/bridge/agent-pair", {"code": pl_pair["code"]})["token"]
        self.pl.api(f"/api/agents/{pl_agent['id']}/room", {"room": self.rid})
        t0 = self.pl.api("/api/bridge/agent-target", token=pl_token)["target"]
        self.pl.api(
            "/api/bridge/agent-enter",
            {"room": t0["room"], "seat": t0["seat"], "generation": t0["generation"], "manifest": t0},
            token=pl_token,
        )
        pl_seat_id = self.pl.api(f"/api/rooms/{self.rid}")["me"]["id"]
        ai_seat_id = t0["seat"]

        def room_rev_and_gen():
            with self.svc.app.db.transaction() as con:
                st = load_room(con, self.rid)
                return st["revision"], st["seats"][ai_seat_id]["generation"]

        # 1. Observer demotion MUST block reset-seat with 403 and leave room state unchanged.
        self.kp.action(self.rid, "seat.update", {"seat": pl_seat_id, "role": "observer"})
        before = room_rev_and_gen()
        with self.assertRaises(HTTPError) as err:
            self.pl.api(f"/api/agents/{pl_agent['id']}/reset-seat", {"room": self.rid})
        self.assertEqual(err.exception.code, 403)
        self.assertEqual(room_rev_and_gen(), before)

        # Restore PL role, then remove PL from the room (kicked user) -> MUST block with 403.
        self.kp.action(self.rid, "seat.update", {"seat": pl_seat_id, "role": "pl"})
        self.kp.action(self.rid, "seat.remove", {"seat": pl_seat_id})
        before = room_rev_and_gen()
        with self.assertRaises(HTTPError) as err:
            self.pl.api(f"/api/agents/{pl_agent['id']}/reset-seat", {"room": self.rid})
        self.assertEqual(err.exception.code, 403)
        self.assertEqual(room_rev_and_gen(), before)

        # 2. KP's own agent in an archived room -> MUST block reset-seat with 403.
        kp_agent = self.kp.api("/api/agents", {"name": "KeeperBot", "requestId": uid()})
        kp_pair = self.kp.api(f"/api/agents/{kp_agent['id']}/pair", {"requestId": uid()})
        kp_token = self.kp.api("/api/bridge/agent-pair", {"code": kp_pair["code"]})["token"]
        self.kp.api(f"/api/agents/{kp_agent['id']}/room", {"room": self.rid})
        kt = self.kp.api("/api/bridge/agent-target", token=kp_token)["target"]
        self.kp.api(
            "/api/bridge/agent-enter",
            {"room": kt["room"], "seat": kt["seat"], "generation": kt["generation"], "manifest": kt},
            token=kp_token,
        )
        self.kp.action(self.rid, "room.archive", {"archived": True})
        with self.svc.app.db.transaction() as con:
            archived_rev = load_room(con, self.rid)["revision"]
        with self.assertRaises(HTTPError) as err:
            self.kp.api(f"/api/agents/{kp_agent['id']}/reset-seat", {"room": self.rid})
        self.assertEqual(err.exception.code, 403)
        with self.svc.app.db.transaction() as con:
            self.assertEqual(load_room(con, self.rid)["revision"], archived_rev)

        # 3. Unarchive room, then site-archive it in site_archives -> MUST block with 403.
        self.kp.action(self.rid, "room.archive", {"archived": False})
        with self.svc.app.db.transaction(True) as con:
            con.execute("INSERT INTO site_archives VALUES(?)", (self.rid,))
            site_rev = load_room(con, self.rid)["revision"]
        with self.assertRaises(HTTPError) as err:
            self.kp.api(f"/api/agents/{kp_agent['id']}/reset-seat", {"room": self.rid})
        self.assertEqual(err.exception.code, 403)
        with self.svc.app.db.transaction() as con:
            self.assertEqual(load_room(con, self.rid)["revision"], site_rev)


class GameAndScenesAuditTests(unittest.TestCase):
    def setUp(self):
        self.kp = {"id": "k", "name": "KP", "role": "kp", "permissions": []}
        self.a = {"id": "a", "name": "甲", "role": "pl", "permissions": []}
        self.b = {"id": "b", "name": "乙", "role": "pl", "permissions": []}
        self.room = {
            "seats": {s["id"]: s for s in (self.kp, self.a, self.b)},
            "settings": {"teamHP": "fuzzy", "dndDC": 15, "cardApproval": False},
        }
        self.events = []

    def act(self, seat, op, data=None):
        return game.apply(
            self.room,
            seat,
            "game." + op,
            data or {},
            lambda text, audience=None: self.events.append((text, audience)),
        )

    def test_coc_explicit_dice_and_macro_not_overwritten_by_percentile(self):
        self.act(self.kp, "macro", {"name": "shotgun", "expression": "2d6+4"})
        with patch("game.secrets.randbelow", return_value=2):  # each d6 -> 3
            dmg = self.act(self.a, "roll", {"system": "coc", "expression": "shotgun"})
            self.assertEqual((dmg["expression"], dmg["total"]), ("2d6+4", 10))
            direct = self.act(self.a, "roll", {"system": "coc", "expression": "1d4+1"})
            self.assertEqual((direct["expression"], direct["total"]), ("1d4+1", 4))
        # Explicit 1d100, trivial +0/-0 variants, or bonus/target still roll CoC percentile!
        with patch("game.secrets.randbelow", side_effect=[5, 2]):
            pct = self.act(self.a, "roll", {"system": "coc", "expression": "1d100", "target": 50})
            self.assertEqual((pct["expression"], pct["total"], pct["result"]), ("CoC 百分骰", 25, "困难成功"))
        for trivial in ("1d100+0", "d100-0", "1d100 - 0", "d100+00"):
            with patch("game.secrets.randbelow", side_effect=[4, 3]):
                res = self.act(self.a, "roll", {"system": "coc", "expression": trivial})
                self.assertEqual((res["expression"], res["total"]), ("CoC 百分骰", 34))
        # Non-zero modifier on 1d100 stays an explicit dice expression.
        with patch("game.secrets.randbelow", return_value=9):  # 10 + 5 = 15
            mod = self.act(self.a, "roll", {"system": "coc", "expression": "1d100+5"})
            self.assertEqual((mod["expression"], mod["total"]), ("1d100+5", 15))

    def test_dnd_expression_modifier_advantage_damage_and_chat_breakdown(self):
        # 1d20+5 with advantage preserves +5 and reports both dice + Nat 20.
        with patch("game.secrets.randbelow", side_effect=[4, 19]):  # 5 and 20
            res = self.act(
                self.a,
                "roll",
                {"system": "dnd", "expression": "1d20+5", "advantage": "advantage"},
            )
        self.assertEqual(res["total"], 25)
        self.assertIn("5/20→20+5", self.events[-1][0])
        self.assertIn("自然20", self.events[-1][0])

        # Non-d20 damage formula 2d6+3 with advantage evaluates _dice("2d6+3"), NOT 2d20!
        with patch("game.secrets.randbelow", return_value=3):  # each d6 -> 4
            dmg = self.act(
                self.a,
                "roll",
                {"system": "dnd", "expression": "2d6+3", "advantage": "advantage"},
            )
        self.assertEqual((dmg["expression"], dmg["total"]), ("2d6+3", 11))

        # Nat 1 marker appears on disadvantage roll of 1.
        with patch("game.secrets.randbelow", side_effect=[0, 14]):  # 1 and 15
            nat1 = self.act(
                self.a,
                "roll",
                {"system": "dnd", "expression": "1d20-1", "advantage": "disadvantage"},
            )
        self.assertEqual(nat1["total"], 0)
        self.assertIn("1/15→1-1", self.events[-1][0])
        self.assertIn("自然1", self.events[-1][0])

    def test_coc_contest_failure_vs_fumble_and_no_target_lower_wins(self):
        # Failure (80 vs 50) vs Fumble (100 vs 50) -> neither succeeded (tier < 2)!
        with patch("game.secrets.randbelow", side_effect=[0, 8]):  # 80 -> 失败
            r_fail = self.act(self.a, "roll", {"system": "coc", "target": 50})
        with patch("game.secrets.randbelow", side_effect=[0, 0]):  # 100 -> 大失败
            r_fumble = self.act(self.b, "roll", {"system": "coc", "target": 50})
        self.act(self.kp, "contest", {"first": r_fail["id"], "second": r_fumble["id"]})
        self.assertIn("双方均未成功", self.events[-1][0])

        # Without targets, lower total wins in CoC.
        with patch("game.secrets.randbelow", side_effect=[2, 1]):  # 12
            r_low = self.act(self.a, "roll", {"system": "coc"})
        with patch("game.secrets.randbelow", side_effect=[5, 6]):  # 65
            r_high = self.act(self.b, "roll", {"system": "coc"})
        self.act(self.kp, "contest", {"first": r_low["id"], "second": r_high["id"]})
        self.assertIn("第一方胜出", self.events[-1][0])

    def test_initiative_auto_collect_creates_unit_and_rejects_duplicate(self):
        self.act(self.a, "card_create", {"name": "侦探甲"})
        self.act(self.kp, "collect", {"enabled": True})
        with patch("game.secrets.randbelow", return_value=14):  # 15
            self.act(self.a, "roll", {"expression": "1d20", "initiative": True})
        units = game.project(self.room, self.kp)["initiative"]
        self.assertEqual(len(units), 1)
        self.assertEqual((units[0]["name"], units[0]["score"]), ("侦探甲", 15))
        with self.assertRaisesRegex(ValueError, "重复"):
            self.act(self.a, "roll", {"expression": "1d20", "initiative": True})
        # Re-enabling collection starts a new collection phase.
        self.act(self.kp, "collect", {"enabled": False})
        self.act(self.kp, "collect", {"enabled": True})
        with patch("game.secrets.randbelow", return_value=17):
            self.act(self.a, "roll", {"expression": "1d20", "initiative": True})
        self.assertEqual(game.project(self.room, self.kp)["initiative"][0]["score"], 18)

    def test_combat_remove_deactivate_resume_order_mode_reset_and_reactions(self):
        self.act(
            self.kp,
            "unit_batch",
            {
                "units": [
                    {"id": "u1", "name": "U1", "seat": "a", "score": 30},
                    {"id": "u2", "name": "U2", "seat": "b", "score": 20},
                    {"id": "u3", "name": "U3", "score": 10},
                ]
            },
        )
        # Manual order preserved when score does not change.
        self.act(self.kp, "order", {"ids": ["u3", "u1", "u2"]})
        self.act(self.kp, "unit", {"id": "u1", "name": "U1-renamed"})
        self.assertEqual(
            [u["id"] for u in game.project(self.room, self.kp)["initiative"]],
            ["u3", "u1", "u2"],
        )

        # Remove current unit u1 -> next advances to u2 (NOT back to u3!), then wraps to u3 + round 2.
        self.act(self.kp, "mode", {"mode": "combat"})
        self.act(self.kp, "next")  # u3
        self.act(self.kp, "next")  # u1
        self.act(self.kp, "unit_remove", {"id": "u1"})
        self.act(self.kp, "next")
        view = game.project(self.room, self.kp)
        self.assertEqual((view["round"], view["current"]), (1, "u2"))

        # Deactivating current unit u2 clears proxy and advances round on wrap to u3.
        self.act(self.kp, "proxy", {"id": "u2"})
        self.act(self.kp, "unit", {"id": "u2", "active": False})
        self.assertIsNone(game.project(self.room, self.kp)["proxy"])
        self.act(self.kp, "next")
        view = game.project(self.room, self.kp)
        self.assertEqual((view["round"], view["current"]), (2, "u3"))

        # Reaction completion: KP completes without seat; responder ends via reaction OR end_turn without ending active unit's turn!
        self.act(self.kp, "reaction", {"seat": "b", "reason": "躲闪"})
        self.act(self.kp, "reaction", {"complete": True})
        self.assertIsNone(game.project(self.room, self.kp)["reaction"])

        self.act(self.kp, "reaction", {"seat": "b", "reason": "借机攻击"})
        self.act(self.b, "end_turn")
        view = game.project(self.room, self.kp)
        self.assertIsNone(view["reaction"])
        self.assertFalse(view["ended"])
        self.assertEqual(view["current"], "u3")

        # Re-entering combat from free resets round=1, current=None, ended=False.
        self.act(self.kp, "end_turn")
        self.act(self.kp, "mode", {"mode": "free"})
        self.act(self.kp, "mode", {"mode": "combat"})
        view = game.project(self.room, self.kp)
        self.assertEqual((view["round"], view["current"], view["ended"]), (1, None, False))

    def test_st_digits_spaces_batch_approval_bulk_review_validation_hp_rename_delete_and_caps(
        self,
    ):
        self.act(self.a, "card_create", {"name": "旧名字"})
        self.room["settings"]["cardApproval"] = True

        # `.st` with digits & spaces groups into ONE st_batch request under cardApproval!
        res = self.act(
            self.a,
            "st",
            {"text": ".st 1环法术位3 2环法术位 2, Sleight of Hand 5, 生命值 12, 最大生命值 12"},
        )
        self.assertTrue(res["pending"])
        reqs = game.project(self.room, self.kp)["requests"]
        self.assertEqual(len(reqs), 1)
        self.assertEqual(reqs[0]["change"]["kind"], "st_batch")

        # Invalid game.request payload is rejected at submission time.
        with self.assertRaises(ValueError):
            self.act(self.a, "request", {"change": {"kind": "bogus"}})

        # Add a second valid request, then bulk-approve all with 1 concise summary message.
        self.act(
            self.a,
            "change",
            {"change": {"kind": "core", "key": "生命值", "action": "delta", "value": -7}},
        )
        before_events = len(self.events)
        bulk = self.act(self.kp, "review", {"all": True, "approve": True})
        self.assertEqual(bulk["processed"], 2)
        self.assertEqual(len(self.events) - before_events, 1)
        self.assertIn("批量通过 2 条", self.events[-1][0])

        card_a = game.project(self.room, self.a)["cards"][0]
        self.assertEqual(card_a["core"]["1环法术位"], 3)
        self.assertEqual(card_a["core"]["2环法术位"], 2)
        self.assertEqual(card_a["core"]["Sleight of Hand"], 5)
        self.assertEqual(card_a["core"]["生命值"], 5)
        # Major wound warning fired for Chinese 生命值 / 最大生命值!
        self.assertIn("单次失血", game.project(self.room, self.a)["ledger"][-1]["action"])
        # Teammate teamHP fuzzy & exact work with Chinese 生命值!
        self.assertEqual(game.project(self.room, self.b)["cards"][0]["condition"], "轻伤")
        self.room["settings"]["teamHP"] = "exact"
        peer = game.project(self.room, self.b)["cards"][0]
        self.assertEqual((peer["hp"], peer["hpMax"]), (5, 12))

        # card_rename and card_delete update hot_summary cleanly.
        self.act(self.a, "card_rename", {"card": "a", "name": "新名字"})
        self.assertEqual(game.hot_summary(self.room["game"])["characterNames"]["a"], "新名字")
        self.act(self.a, "card_delete", {"card": "a"})
        self.assertNotIn("a", game.hot_summary(self.room["game"])["characterNames"])

        # Rolls & ledger are capped at MAX_ROLLS / MAX_LEDGER.
        for _ in range(game.MAX_ROLLS + 25):
            self.act(self.kp, "roll", {"expression": "1d6"})
        self.assertEqual(len(self.room["game"]["rolls"]), game.MAX_ROLLS)

    def test_scenes_fog_compaction_reset_revision_and_approval_audience(self):
        self.room["settings"]["map_move_approval"] = True
        sid = scenes.apply(
            self.room,
            self.kp,
            "scene.create",
            {"kind": "map", "name": "MegaDungeon"},
            lambda text, audience=None: self.events.append((text, audience)),
        )["id"]
        scenes.apply(
            self.room,
            self.kp,
            "scene.token",
            {"scene": sid, "name": "Scout", "seat": "a", "x": 10, "y": 10, "sight": 30},
            lambda text, audience=None: self.events.append((text, audience)),
        )
        scene = self.room["scenes"]["items"][0]
        token = scene["tokens"][0]
        rev0 = scene["revision"]
        self.assertGreater(rev0, 0)

        # Player move under map_move_approval notifies BOTH player and KP!
        scenes.apply(
            self.room,
            self.a,
            "scene.move",
            {"scene": sid, "id": token["id"], "x": 50, "y": 50},
            lambda text, audience=None: self.events.append((text, audience)),
        )
        msg, audience = self.events[-1]
        self.assertIn("移动申请", msg)
        self.assertIn("a", audience)
        self.assertIn("k", audience)

        # Moving 600+ times across the map compacts explored circles and NEVER raises MAX_ITEMS!
        self.room["settings"]["map_move_approval"] = False
        for i in range(600):
            x = (i * 37) % 980 + 10
            y = (i * 53) % 980 + 10
            scenes.apply(
                self.room,
                self.a,
                "scene.move",
                {"scene": sid, "id": token["id"], "x": x, "y": y},
                lambda text, audience=None: self.events.append((text, audience)),
            )
        self.assertLessEqual(len(scene["explored"]["a"]), scenes.MAX_ITEMS)
        self.assertGreater(scene["revision"], rev0)

        # scene.fog_reset clears explored, bumps revision, and emits public/private audit events.
        rev_before_reset = scene["revision"]
        scenes.apply(
            self.room,
            self.kp,
            "scene.fog_reset",
            {"scene": sid},
            lambda text, audience=None: self.events.append((text, audience)),
        )
        self.assertEqual(scene["explored"], {})
        self.assertGreater(scene["revision"], rev_before_reset)
        self.assertEqual(self.events[-1], ("场景迷雾已重置", None))

        # Private scene fog_reset emits a manager-only audit event instead of staying silent.
        assist = {"id": "assist", "name": "副KP", "role": "assistant", "permissions": ["map"]}
        self.room["seats"]["assist"] = assist
        priv_sid = scenes.apply(
            self.room,
            self.kp,
            "scene.create",
            {"kind": "map", "name": "SecretRoom", "visibility": ["k"]},
            lambda text, audience=None: self.events.append((text, audience)),
        )["id"]
        before_priv = len(self.events)
        scenes.apply(
            self.room,
            self.kp,
            "scene.fog_reset",
            {"scene": priv_sid},
            lambda text, audience=None: self.events.append((text, audience)),
        )
        self.assertEqual(len(self.events), before_priv + 1)
        priv_msg, priv_aud = self.events[-1]
        self.assertEqual(priv_msg, "场景迷雾已重置")
        self.assertEqual(set(priv_aud), {"k", "assist"})
        self.assertNotIn("a", priv_aud)
        self.assertNotIn("b", priv_aud)


if __name__ == "__main__":
    unittest.main()
