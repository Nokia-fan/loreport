"""Comprehensive regression tests for all backend audit fixes (P0/P1/P2/UX)."""

import base64
import http.client
import io
import json
import math
import os
import socket
import tempfile
import threading
import time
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
from storage import load_map_image, load_room, save, uid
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

    def test_head_reject_returns_400_and_413_with_empty_body(self):
        svc = self._start()
        host, port = svc.server_address

        def send_raw(raw_bytes):
            with socket.create_connection((host, port), timeout=3) as sock:
                sock.sendall(raw_bytes)
                with sock.makefile("rb") as reader:
                    status_line = reader.readline().decode("latin-1")
                    self.assertTrue(status_line.startswith("HTTP/1.1 "), status_line)
                    code = int(status_line.split()[1])
                    hdrs = http.client.parse_headers(reader)
                    body = reader.read()
                    return code, hdrs, body

        # 1. Oversize URI on HEAD -> 400 with 0-byte body (not h11 LocalProtocolError drop).
        long_path = "/" + "a" * 9000
        code, hdrs, body = send_raw(
            f"HEAD {long_path} HTTP/1.1\r\nHost: {host}:{port}\r\nConnection: close\r\n\r\n".encode(
                "ascii"
            )
        )
        self.assertEqual(code, 400)
        self.assertEqual(body, b"")

        # 2. Invalid/oversize Content-Length on HEAD -> 400 with 0-byte body.
        code2, _, body2 = send_raw(
            (
                f"HEAD / HTTP/1.1\r\nHost: {host}:{port}\r\n"
                f"Content-Length: 999999999\r\nConnection: close\r\n\r\n"
            ).encode("ascii")
        )
        self.assertEqual(code2, 400)
        self.assertEqual(body2, b"")

        # 3. Oversize chunked body on HEAD -> 413 with 0-byte body.
        with patch.object(async_http, "MAX_REQUEST_BODY", 32):
            chunk = b"x" * 64
            raw_chunked = (
                f"HEAD / HTTP/1.1\r\nHost: {host}:{port}\r\n"
                f"Transfer-Encoding: chunked\r\nConnection: close\r\n\r\n"
                f"{len(chunk):x}\r\n"
            ).encode("ascii") + chunk + b"\r\n0\r\n\r\n"
            code3, _, body3 = send_raw(raw_chunked)
            self.assertEqual(code3, 413)
            self.assertEqual(body3, b"")

    def test_secure_cookie_rejects_http_origin_with_403(self):
        self.assertFalse(
            server._origin_matches_host(
                "http://example.com", "example.com", secure_cookie=True
            )
        )
        self.assertFalse(
            server._origin_matches_host(
                "http://example.com:80", "example.com", secure_cookie=True
            )
        )
        self.assertTrue(
            server._origin_matches_host(
                "https://example.com", "example.com", secure_cookie=True
            )
        )
        self.assertTrue(
            server._origin_matches_host(
                "https://Example.COM:443", "example.com", secure_cookie=True
            )
        )
        self.assertTrue(
            server._origin_matches_host(
                "http://example.com", "example.com", secure_cookie=False
            )
        )

        svc = self._start(secure_cookie=True)
        host, port = svc.server_address
        conn = http.client.HTTPConnection(host, port, timeout=3)
        self.addCleanup(conn.close)
        payload = json.dumps(
            {"name": "HttpsOriginUser", "password": "origin-password-1"}
        ).encode()
        conn.request(
            "POST",
            "/api/register",
            body=payload,
            headers={
                "Content-Type": "application/json",
                "Host": "example.com",
                "Origin": "http://example.com",
            },
        )
        with conn.getresponse() as resp:
            self.assertEqual(resp.status, 403)
            resp.read()

        conn.request(
            "POST",
            "/api/register",
            body=payload,
            headers={
                "Content-Type": "application/json",
                "Host": "example.com",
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
            # Empty thread members list MUST NOT vacuously satisfy issubset!
            state["threads"][ch[3:]]["members"] = []
            self.assertFalse(
                room.visible(
                    state,
                    kp_seat,
                    {"channel": ch, "audience": []},
                )
            )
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

    def test_remove_seat_cleans_scenes_cards_requests_and_combat_scheduler(self):
        kp_seat = self.kp.api(f"/api/rooms/{self.rid}")["me"]["id"]
        pl_seat = self.pl.api(f"/api/rooms/{self.rid}")["me"]["id"]
        bot_seat, bot_lease = self._connect_legacy_ai(self.kp, "CombatBot")

        # 1. Create map scene + token + explored + mark + move proposal for pl_seat.
        self.kp.action(self.rid, "room.settings", {"map_move_approval": True, "cardApproval": True})
        map_id = self.kp.action(
            self.rid,
            "scene.create",
            {"kind": "map", "name": "Crypt", "visibility": [kp_seat, pl_seat]},
        )["id"]
        self.kp.action(
            self.rid,
            "scene.token",
            {
                "scene": map_id,
                "name": "AliceToken",
                "seat": pl_seat,
                "x": 100,
                "y": 100,
                "sight": 50,
                "visibility": [pl_seat],
            },
        )
        map_view = self.kp.api(f"/api/rooms/{self.rid}")["scenes"]["items"][0]
        token_id = map_view["tokens"][0]["id"]
        self.kp.action(
            self.rid,
            "scene.mark",
            {
                "scene": map_id,
                "x": 120,
                "y": 120,
                "text": "Clue",
                "visibility": [pl_seat],
            },
        )
        self.pl.action(
            self.rid,
            "scene.move",
            {"scene": map_id, "id": token_id, "x": 150, "y": 150},
        )

        # 2. Create board scene + player notes + proposed edge (all have visibility=[pl_seat]).
        board_id = self.kp.action(
            self.rid,
            "scene.create",
            {"kind": "board", "name": "Evidence", "visibility": [kp_seat, pl_seat]},
        )["id"]
        self.pl.action(
            self.rid,
            "scene.node",
            {"scene": board_id, "title": "Note A", "text": "suspect", "x": 100, "y": 100},
        )
        self.pl.action(
            self.rid,
            "scene.node",
            {"scene": board_id, "title": "Note B", "text": "alibi", "x": 300, "y": 100},
        )
        board_view = next(
            s
            for s in self.kp.api(f"/api/rooms/{self.rid}")["scenes"]["items"]
            if s["id"] == board_id
        )
        node_a_id, node_b_id = board_view["nodes"][0]["id"], board_view["nodes"][1]["id"]
        self.pl.action(
            self.rid,
            "scene.edge",
            {"scene": board_id, "from": node_a_id, "to": node_b_id, "text": "linked"},
        )
        board_view = next(
            s
            for s in self.kp.api(f"/api/rooms/{self.rid}")["scenes"]["items"]
            if s["id"] == board_id
        )
        edge_id = board_view["edges"][0]["id"]

        # 3. Card share with pl_seat + pending card request from pl_seat.
        self.kp.action(self.rid, "game.card_create", {"name": "KP卡"})
        self.kp.action(
            self.rid,
            "game.change",
            {"card": kp_seat, "change": {"kind": "archive", "key": "线索", "value": "密室"}},
        )
        self.kp.action(
            self.rid, "game.share", {"card": kp_seat, "key": "线索", "seats": [pl_seat]}
        )
        self.pl.action(self.rid, "game.card_create", {"name": "Alice卡"})
        self.pl.action(
            self.rid,
            "game.change",
            {"card": pl_seat, "change": {"kind": "core", "key": "HP", "value": 9}},
        )

        # 4. Combat state referencing pl_seat + active turn job on bot_seat.
        self.kp.action(self.rid, "game.mode", {"mode": "combat"})
        self.kp.action(
            self.rid,
            "game.unit",
            {"id": "u-bot", "name": "BotUnit", "seat": bot_seat, "score": 20},
        )
        self.kp.action(
            self.rid,
            "game.unit",
            {
                "id": "u-pl",
                "name": "AliceUnit",
                "seat": pl_seat,
                "controller": pl_seat,
                "score": 10,
            },
        )
        self.kp.action(self.rid, "game.next", {})
        self.assertEqual(len(self.kp.api("/api/bridge/state", token=bot_lease)["jobs"]), 1)
        self.kp.action(self.rid, "game.reaction", {"seat": pl_seat, "reason": "闪避"})
        with self.svc.app.db.transaction() as con:
            turn_before = load_room(con, self.rid).get("scheduler", {}).get("turn", 0)

        # 5. Remove pl_seat -> cleans scenes, cards.shares, pending requests, and combat scheduler!
        self.kp.action(self.rid, "seat.remove", {"seat": pl_seat})

        with self.svc.app.db.transaction() as con:
            st = load_room(con, self.rid)
            m_scene = next(s for s in st["scenes"]["items"] if s["id"] == map_id)
            b_scene = next(s for s in st["scenes"]["items"] if s["id"] == board_id)
            self.assertNotIn(pl_seat, m_scene["visibility"])
            self.assertIsNone(m_scene["tokens"][0]["seat"])
            self.assertNotIn(pl_seat, m_scene["tokens"][0]["visibility"])
            self.assertNotIn(pl_seat, m_scene["marks"][0]["visibility"])
            self.assertNotIn(pl_seat, m_scene["explored"])
            self.assertEqual(m_scene["proposals"], [])
            self.assertNotIn(pl_seat, b_scene["visibility"])
            self.assertNotIn(pl_seat, b_scene["nodes"][0]["visibility"])
            self.assertNotIn(pl_seat, b_scene["edges"][0]["visibility"])
            self.assertNotIn(pl_seat, st["game"]["cards"][kp_seat]["shares"]["线索"])
            self.assertEqual(
                [r for r in st["game"]["requests"] if r["status"] == "pending"], []
            )
            self.assertIsNone(st["game"]["reaction"])
            u_pl = next(u for u in st["game"]["initiative"] if u["id"] == "u-pl")
            self.assertIsNone(u_pl["seat"])
            self.assertIsNone(u_pl["controller"])
            self.assertGreater(st["scheduler"]["turn"], turn_before)

        # 6. KP dragging removed player's whiteboard note, edge, and editing token all return 200!
        self.assertEqual(
            self.kp.action(
                self.rid,
                "scene.node",
                {"scene": board_id, "id": node_a_id, "x": 220, "y": 180},
            ),
            {"ok": True},
        )
        self.assertEqual(
            self.kp.action(
                self.rid,
                "scene.edge",
                {"scene": board_id, "id": edge_id, "text": "confirmed"},
            ),
            {"ok": True},
        )
        self.assertEqual(
            self.kp.action(
                self.rid,
                "scene.token",
                {"scene": map_id, "id": token_id, "x": 260, "y": 240},
            ),
            {"ok": True},
        )

    def test_scheduler_releases_handoff_on_fail_job_and_expiry_without_recursion(self):
        bot_seat, bot_lease = self._connect_legacy_ai(self.kp, "HandoffBot", role="pl")
        kp_ai_seat, kp_ai_lease = self._connect_legacy_ai(self.kp, "RefereeBot", role="kp")

        # Part A: Busy AI PL gets a combat turn handoff -> bridge.fail releases handoff!
        ooc = self.kp.action(self.rid, "ai.wake", {"seat": bot_seat, "channel": "ooc"})
        self.assertTrue(ooc["woken"])
        self.kp.api(
            "/api/bridge/action",
            {"id": uid(), "op": "bridge.status", "data": {"status": "thinking"}},
            token=bot_lease,
        )
        self.kp.action(self.rid, "game.mode", {"mode": "combat"})
        self.kp.action(
            self.rid,
            "game.unit",
            {"id": "u-hbot", "name": "HandoffBot", "seat": bot_seat, "score": 20},
        )
        self.kp.action(self.rid, "game.next", {})
        # OOC job is still running and now carries the combat turn handoff.
        jobs_before = self.kp.api("/api/bridge/state", token=bot_lease)["jobs"]
        self.assertEqual([j["id"] for j in jobs_before], [ooc["job"]])

        self.kp.api(
            "/api/bridge/action",
            {
                "id": uid(),
                "op": "bridge.fail",
                "data": {"job": ooc["job"], "reason": "timeout", "stage": "generate"},
            },
            token=bot_lease,
        )
        jobs_after = self.kp.api("/api/bridge/state", token=bot_lease)["jobs"]
        self.assertEqual(len(jobs_after), 1)
        self.assertNotEqual(jobs_after[0]["id"], ooc["job"])
        self.assertEqual(jobs_after[0]["channel"], "ic")
        self.assertEqual(jobs_after[0]["wakeReason"], "turn")
        self.assertEqual(jobs_after[0]["decision"], "combat")
        # Persisted seat status was reset from thinking->online, while projected view shows
        # thinking for the newly scheduled combat handoff job.
        with self.svc.app.db.transaction() as con:
            st_mid = load_room(con, self.rid)
            self.assertEqual(st_mid["seats"][bot_seat]["status"], "online")
        seat_view = next(
            s for s in self.kp.api(f"/api/rooms/{self.rid}")["seats"] if s["id"] == bot_seat
        )
        self.assertEqual(seat_view["status"], "thinking")

        # Part B: Busy AI KP gets a referee handoff -> expiring job in _clean releases handoff!
        kp_ooc = self.kp.action(self.rid, "ai.wake", {"seat": kp_ai_seat, "channel": "ooc"})
        self.assertTrue(kp_ooc["woken"])
        self.kp.api(
            "/api/bridge/action",
            {"id": uid(), "op": "bridge.status", "data": {"status": "thinking"}},
            token=kp_ai_lease,
        )
        self.kp.action(self.rid, "game.end_turn", {})

        with self.svc.app.db.transaction() as con:
            st = load_room(con, self.rid)
            self.assertIn("handoff", st["scheduler"]["jobs"][kp_ooc["job"]])
            # Expire the OOC job via wall/monotonic clock advance and run scheduler.jobs (_clean).
            future_t = time.time() + scheduler.JOB_TTL + 5
            future_m = time.monotonic() + scheduler.JOB_TTL + 5
            with (
                patch.object(scheduler.time, "time", return_value=future_t),
                patch.object(scheduler.time, "monotonic", return_value=future_m),
            ):
                released_jobs = scheduler.jobs(st, kp_ai_seat)
            self.assertEqual(len(released_jobs), 1)
            self.assertNotEqual(released_jobs[0]["id"], kp_ooc["job"])
            self.assertEqual(released_jobs[0]["channel"], "ic")
            self.assertEqual(released_jobs[0]["wakeReason"], "turn")
            self.assertEqual(released_jobs[0]["decision"], "combat")
            self.assertEqual(st["seats"][kp_ai_seat]["status"], "online")

            # Recursion guard: even if JOB_TTL <= 0 makes the woken handoff immediately expired,
            # _clean MUST NOT recurse infinitely.
            st["scheduler"]["jobs"][released_jobs[0]["id"]]["handoff"] = {
                "kind": "referee",
                "turn": scheduler._turn(st),
                "event": released_jobs[0]["event"],
            }
            with (
                patch.object(scheduler, "JOB_TTL", 0),
                patch.object(scheduler.time, "time", return_value=future_t + 10),
                patch.object(scheduler.time, "monotonic", return_value=future_m + 10),
            ):
                scheduler._clean(st)

    def test_reaction_complete_via_end_turn_and_reaction_resumes_interrupted_ai_turn(self):
        bot_a, lease_a = self._connect_legacy_ai(self.kp, "BotA", role="pl")
        ref_kp, lease_ref = self._connect_legacy_ai(self.kp, "RefKP", role="kp")
        pl_seat = self.pl.api(f"/api/rooms/{self.rid}")["me"]["id"]

        self.kp.action(self.rid, "game.mode", {"mode": "combat"})
        self.kp.action(self.rid, "game.unit", {"id": "uA", "name": "BotA", "seat": bot_a, "score": 20})
        self.kp.action(self.rid, "game.unit", {"id": "uB", "name": "Alice", "seat": pl_seat, "score": 10})
        self.kp.action(self.rid, "game.next", {})
        self.assertEqual(len(self.kp.api("/api/bridge/state", token=lease_a)["jobs"]), 1)

        # Path 1: player completes reaction via game.end_turn -> resumes BotA, does NOT wake RefKP.
        self.kp.action(self.rid, "game.reaction", {"seat": pl_seat, "reason": "闪避检定"})
        self.assertEqual(self.kp.api("/api/bridge/state", token=lease_a)["jobs"], [])
        self.pl.action(self.rid, "game.end_turn", {})
        self.assertEqual(self.kp.api("/api/bridge/state", token=lease_ref)["jobs"], [])
        resumed_1 = self.kp.api("/api/bridge/state", token=lease_a)["jobs"]
        self.assertEqual(len(resumed_1), 1)
        self.assertEqual(resumed_1[0]["decision"], "combat")
        self.assertEqual(resumed_1[0]["wakeReason"], "turn")

        # Path 2: player completes reaction via game.reaction {complete: true} -> also resumes BotA.
        self.kp.action(self.rid, "game.reaction", {"seat": pl_seat, "reason": "借机攻击"})
        self.assertEqual(self.kp.api("/api/bridge/state", token=lease_a)["jobs"], [])
        self.pl.action(self.rid, "game.reaction", {"complete": True})
        resumed_2 = self.kp.api("/api/bridge/state", token=lease_a)["jobs"]
        self.assertEqual(len(resumed_2), 1)
        self.assertEqual(resumed_2[0]["decision"], "combat")

        # Path 3: if BotA is busy replying in OOC when reaction ends, deferred handoff still wakes BotA.
        self.kp.action(self.rid, "game.reaction", {"seat": pl_seat, "reason": "临时反击"})
        ooc = self.kp.action(self.rid, "ai.wake", {"seat": bot_a, "channel": "ooc"})
        self.assertTrue(ooc["woken"])
        self.pl.action(self.rid, "game.end_turn", {})
        self.kp.api(
            "/api/bridge/action",
            {"id": uid(), "op": "bridge.reply", "data": {"job": ooc["job"], "text": "OOC完毕"}},
            token=lease_a,
        )
        resumed_3 = self.kp.api("/api/bridge/state", token=lease_a)["jobs"]
        self.assertEqual(len(resumed_3), 1)
        self.assertEqual(resumed_3[0]["channel"], "ic")
        self.assertEqual(resumed_3[0]["decision"], "combat")

    def test_remove_non_current_seat_preserves_ai_combat_turn_and_removing_reactor_resumes_ai(self):
        bot_a, lease_a = self._connect_legacy_ai(self.kp, "BotA", role="pl")
        pl_seat = self.pl.api(f"/api/rooms/{self.rid}")["me"]["id"]
        bob = Player(self.origin)
        bob.api("/api/register", {"name": "BobLeave", "password": "audit-password-1"})
        bob.api("/api/join", {"invite": self.kp.api(f"/api/rooms/{self.rid}")["invite"]})
        bob_seat = bob.api(f"/api/rooms/{self.rid}")["me"]["id"]

        self.kp.action(self.rid, "game.mode", {"mode": "combat"})
        self.kp.action(self.rid, "game.unit", {"id": "uA", "name": "BotA", "seat": bot_a, "score": 20})
        self.kp.action(self.rid, "game.unit", {"id": "uB", "name": "Alice", "seat": pl_seat, "score": 10})
        self.kp.action(self.rid, "game.unit", {"id": "uC", "name": "Bob", "seat": bob_seat, "score": 5})
        self.kp.action(self.rid, "game.next", {})
        initial_jobs = self.kp.api("/api/bridge/state", token=lease_a)["jobs"]
        self.assertEqual(len(initial_jobs), 1)
        active_job_id = initial_jobs[0]["id"]

        # Removing non-current Bob MUST NOT cancel BotA's active combat job!
        self.kp.action(self.rid, "seat.remove", {"seat": bob_seat})
        after_non_current = self.kp.api("/api/bridge/state", token=lease_a)["jobs"]
        self.assertEqual([j["id"] for j in after_non_current], [active_job_id])

        # Opening reaction for Alice cancels BotA; Alice leaving clears reaction and re-wakes BotA!
        self.kp.action(self.rid, "game.reaction", {"seat": pl_seat, "reason": "濒死豁免"})
        self.assertEqual(self.kp.api("/api/bridge/state", token=lease_a)["jobs"], [])
        self.pl.action(self.rid, "room.leave", {})
        resumed = self.kp.api("/api/bridge/state", token=lease_a)["jobs"]
        self.assertEqual(len(resumed), 1)
        self.assertEqual(resumed[0]["decision"], "combat")

    def test_expired_ooc_handoff_persists_stable_combat_job_id_across_reads_and_accepts_reply(self):
        bot_a, lease_a = self._connect_legacy_ai(self.kp, "BotA", role="pl")
        pl_seat = self.pl.api(f"/api/rooms/{self.rid}")["me"]["id"]

        self.kp.action(self.rid, "game.mode", {"mode": "combat"})
        self.kp.action(self.rid, "game.unit", {"id": "uA", "name": "BotA", "seat": bot_a, "score": 20})
        self.kp.action(self.rid, "game.unit", {"id": "uB", "name": "Alice", "seat": pl_seat, "score": 10})
        self.kp.action(self.rid, "game.next", {})

        # Interrupt BotA with a reaction, wake BotA in OOC, then Alice finishes reaction (queues handoff).
        self.kp.action(self.rid, "game.reaction", {"seat": pl_seat, "reason": "闪避"})
        ooc = self.kp.action(self.rid, "ai.wake", {"seat": bot_a, "channel": "ooc"})
        self.assertTrue(ooc["woken"])
        self.pl.action(self.rid, "game.end_turn", {})

        # Expire the OOC job naturally in storage with ZERO subsequent room writes.
        with self.svc.app.db.transaction(True) as con:
            st = load_room(con, self.rid)
            ooc_job = st["scheduler"]["jobs"][ooc["job"]]
            self.assertIn("handoff", ooc_job)
            ooc_job["expires"] = time.time() - 5
            ooc_job["deadline"] = time.monotonic() - 5
            save(con, st)

        # Two independent HTTP GET /api/bridge/state calls MUST return the EXACT SAME persisted job ID!
        state1 = self.kp.api("/api/bridge/state", token=lease_a)
        state2 = self.kp.api("/api/bridge/state", token=lease_a)
        self.assertEqual(len(state1["jobs"]), 1)
        self.assertEqual(len(state2["jobs"]), 1)
        self.assertEqual(state1["jobs"][0]["id"], state2["jobs"][0]["id"])
        self.assertNotEqual(state1["jobs"][0]["id"], ooc["job"])
        self.assertEqual(state1["jobs"][0]["decision"], "combat")
        self.assertEqual(state1["cursor"], state2["cursor"])

        # Immediately replying with the second read's job ID MUST succeed with HTTP 200!
        reply_res = self.kp.api(
            "/api/bridge/action",
            {
                "id": uid(),
                "op": "bridge.reply",
                "data": {"job": state2["jobs"][0]["id"], "text": "接续战斗行动完成"},
            },
            token=lease_a,
        )
        self.assertIn("eventId", reply_res)
        self.assertEqual(self.kp.api("/api/bridge/state", token=lease_a)["jobs"], [])

    def test_reaction_completed_then_responder_leaves_preserves_deferred_handoff(self):
        bot_a, lease_a = self._connect_legacy_ai(self.kp, "BotA", role="pl")
        pl_seat = self.pl.api(f"/api/rooms/{self.rid}")["me"]["id"]

        self.kp.action(self.rid, "game.mode", {"mode": "combat"})
        self.kp.action(self.rid, "game.unit", {"id": "uA", "name": "BotA", "seat": bot_a, "score": 20})
        self.kp.action(self.rid, "game.unit", {"id": "uB", "name": "Alice", "seat": pl_seat, "score": 10})
        self.kp.action(self.rid, "game.next", {})

        # BotA is busy in OOC; Alice completes reaction AND THEN immediately leaves the room.
        self.kp.action(self.rid, "game.reaction", {"seat": pl_seat, "reason": "临时格挡"})
        ooc = self.kp.action(self.rid, "ai.wake", {"seat": bot_a, "channel": "ooc"})
        self.assertTrue(ooc["woken"])
        self.pl.action(self.rid, "game.end_turn", {})
        self.pl.action(self.rid, "room.leave", {})

        # When BotA finishes its OOC reply, the deferred combat handoff MUST still wake BotA!
        self.kp.api(
            "/api/bridge/action",
            {"id": uid(), "op": "bridge.reply", "data": {"job": ooc["job"], "text": "OOC结束"}},
            token=lease_a,
        )
        resumed1 = self.kp.api("/api/bridge/state", token=lease_a)["jobs"]
        resumed2 = self.kp.api("/api/bridge/state", token=lease_a)["jobs"]
        self.assertEqual(len(resumed1), 1)
        self.assertEqual(resumed1[0]["id"], resumed2[0]["id"])
        self.assertEqual(resumed1[0]["decision"], "combat")
        reply_res = self.kp.api(
            "/api/bridge/action",
            {
                "id": uid(),
                "op": "bridge.reply",
                "data": {"job": resumed2[0]["id"], "text": "继续战斗回合"},
            },
            token=lease_a,
        )
        self.assertIn("eventId", reply_res)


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

        # Explicit modifier on D&D non-d20 damage expression is applied to total, detail, and expr.
        with patch("game.secrets.randbelow", return_value=3):  # each d6 -> 4
            dmg_mod = self.act(
                self.a,
                "roll",
                {"system": "dnd", "expression": "2d6", "modifier": 3},
            )
            dmg_neg = self.act(
                self.a,
                "roll",
                {"system": "dnd", "expression": "2d6", "modifier": -2},
            )
            dmg_zero = self.act(
                self.a,
                "roll",
                {"system": "dnd", "expression": "2d6", "modifier": 0},
            )
        self.assertEqual((dmg_mod["expression"], dmg_mod["total"]), ("2d6+3", 11))
        self.assertEqual(
            game.project(self.room, self.a)["rolls"][-3]["detail"][-1], {"modifier": 3}
        )
        self.assertEqual((dmg_neg["expression"], dmg_neg["total"]), ("2d6-2", 6))
        self.assertEqual(
            game.project(self.room, self.a)["rolls"][-2]["detail"][-1], {"modifier": -2}
        )
        self.assertEqual((dmg_zero["expression"], dmg_zero["total"]), ("2d6", 8))
        with self.assertRaises(ValueError):
            self.act(
                self.a,
                "roll",
                {"system": "dnd", "expression": "2d6", "modifier": "bad"},
            )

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

        # card_rename and card_delete respect cardApproval=True and update hot_summary + ledger on approval.
        ren_req = self.act(self.a, "card_rename", {"card": "a", "name": "新名字"})
        self.assertTrue(ren_req["pending"])
        self.assertEqual(game.hot_summary(self.room["game"])["characterNames"]["a"], "旧名字")
        self.act(self.kp, "review", {"id": ren_req["requestId"], "approve": True})
        self.assertEqual(game.hot_summary(self.room["game"])["characterNames"]["a"], "新名字")
        self.assertEqual(
            game.project(self.room, self.kp)["ledger"][-1]["detail"]["kind"],
            "card_rename",
        )
        del_req = self.act(self.a, "card_delete", {"card": "a"})
        self.assertTrue(del_req["pending"])
        self.assertIn("a", game.hot_summary(self.room["game"])["characterNames"])
        self.act(self.kp, "review", {"id": del_req["requestId"], "approve": True})
        self.assertNotIn("a", game.hot_summary(self.room["game"])["characterNames"])
        self.assertEqual(
            game.project(self.room, self.kp)["ledger"][-1]["detail"]["kind"],
            "card_delete",
        )

        # Rolls & ledger are capped at MAX_ROLLS / MAX_LEDGER.
        for _ in range(game.MAX_ROLLS + 25):
            self.act(self.kp, "roll", {"expression": "1d6"})
        self.assertEqual(len(self.room["game"]["rolls"]), game.MAX_ROLLS)

    def test_card_rename_and_delete_approval_rejection_direct_and_ledger(self):
        self.act(self.a, "card_create", {"name": "初始卡"})
        self.act(
            self.kp,
            "unit",
            {"id": "ua", "name": "甲单位", "seat": "a", "card": "a", "score": 10},
        )
        self.room["settings"]["cardApproval"] = True

        # Rejecting card_rename leaves name untouched.
        r1 = self.act(self.a, "card_rename", {"card": "a", "name": "未批准名"})
        self.assertEqual(r1["status"], "pending")
        self.assertEqual(self.room["game"]["cards"]["a"]["name"], "初始卡")
        self.act(self.kp, "review", {"id": r1["requestId"], "approve": False})
        self.assertEqual(self.room["game"]["cards"]["a"]["name"], "初始卡")

        # Empty rename is rejected at submission time even under cardApproval.
        with self.assertRaises(ValueError):
            self.act(self.a, "card_rename", {"card": "a", "name": "   "})
        with self.assertRaises(ValueError):
            self.act(self.a, "request", {"change": {"kind": "card_rename", "name": ""}})

        # Pending core change + pending card_delete: rejecting delete keeps card & core request.
        core_req = self.act(
            self.a,
            "change",
            {"change": {"kind": "core", "key": "HP", "value": 8}},
        )
        d1 = self.act(self.a, "card_delete", {"card": "a"})
        self.assertTrue(d1["pending"])
        self.assertIn("a", self.room["game"]["cards"])
        self.act(self.kp, "review", {"id": d1["requestId"], "approve": False})
        self.assertIn("a", self.room["game"]["cards"])
        self.assertTrue(
            any(
                r["id"] == core_req["requestId"] and r["status"] == "pending"
                for r in self.room["game"]["requests"]
            )
        )

        # Approving card_delete removes card, clears other pending requests for card,
        # unbinds unit["card"], marks delete request approved, and writes a ledger entry.
        d2 = self.act(self.a, "card_delete", {"card": "a"})
        self.act(self.kp, "review", {"id": d2["requestId"], "approve": True})
        self.assertNotIn("a", self.room["game"]["cards"])
        self.assertIsNone(self.room["game"]["initiative"][0]["card"])
        self.assertEqual(
            [r for r in self.room["game"]["requests"] if r["status"] == "pending"], []
        )
        self.assertTrue(
            any(
                r["id"] == d2["requestId"] and r["status"] == "approved"
                for r in self.room["game"]["requests"]
            )
        )
        last_ledger = game.project(self.room, self.kp)["ledger"][-1]
        self.assertEqual(last_ledger["detail"]["kind"], "card_delete")
        self.assertEqual(last_ledger["card"], "a")

        # Direct GM execution under cardApproval=True writes ledger immediately.
        self.act(self.a, "card_create", {"name": "GM直接卡"})
        res_ren = self.act(self.kp, "card_rename", {"card": "a", "name": "GM改名"})
        self.assertEqual(res_ren, {"card": "a", "name": "GM改名"})
        self.assertEqual(
            game.project(self.room, self.kp)["ledger"][-1]["detail"],
            {"kind": "card_rename", "from": "GM直接卡", "to": "GM改名"},
        )
        res_del = self.act(self.kp, "card_delete", {"card": "a"})
        self.assertEqual(res_del, {"deleted": "a"})
        self.assertEqual(
            game.project(self.room, self.kp)["ledger"][-1]["detail"],
            {"kind": "card_delete", "name": "GM改名"},
        )

        # Direct player execution when cardApproval=False writes ledger immediately.
        self.room["settings"]["cardApproval"] = False
        self.act(self.a, "card_create", {"name": "自由卡"})
        self.assertEqual(
            self.act(self.a, "card_rename", {"card": "a", "name": "自由改名"}),
            {"card": "a", "name": "自由改名"},
        )
        self.assertEqual(
            game.project(self.room, self.kp)["ledger"][-1]["detail"]["kind"],
            "card_rename",
        )
        self.assertEqual(self.act(self.a, "card_delete", {"card": "a"}), {"deleted": "a"})
        self.assertEqual(
            game.project(self.room, self.kp)["ledger"][-1]["detail"]["kind"],
            "card_delete",
        )

    def test_st_hyphens_negatives_multiword_digits_and_linear_time_malformed(self):
        self.act(self.a, "card_create", {"name": "技能测试"})
        self.act(
            self.a,
            "st",
            {
                "text": (
                    ".st First-Aid 50, Sleight-of-Hand 5, 侦查-隐藏 50, "
                    "HP-2 敏捷-5, Sleight of Hand 5, 1环法术位3, MK-2 40"
                )
            },
        )
        core = game.project(self.room, self.a)["cards"][0]["core"]
        self.assertEqual(
            core,
            {
                "First-Aid": 50,
                "Sleight-of-Hand": 5,
                "侦查-隐藏": 50,
                "HP": -2,
                "敏捷": -5,
                "Sleight of Hand": 5,
                "1环法术位": 3,
                "MK-2": 40,
            },
        )
        # Tight negative glued onto hyphenated skill name & glued negative-positive pairs.
        self.assertEqual(
            game._parse_st(".st First-Aid-5 HP-2SAN55 侦查-隐藏：60"),
            [("First-Aid", -5), ("HP", -2), ("SAN", 55), ("侦查-隐藏", 60)],
        )
        # 4KB malformed inputs must fail cleanly in linear time (no quadratic backtracking).
        adversarial = [
            " " * 3990 + "!",
            "a " * 1990 + "!",
            "1" * 3990 + "!",
            "a-" * 1990 + "!",
            "a" * 3990 + "!",
            "a1" * 1990 + "!",
            "First-Aid " * 390 + "!",
        ]
        started = time.perf_counter()
        for bad in adversarial:
            with self.assertRaises(ValueError):
                game._parse_st(bad)
        elapsed = time.perf_counter() - started
        self.assertLess(elapsed, 0.5)

    def test_npc_card_projects_public_boolean(self):
        self.act(self.a, "card_create", {"name": "调查员"})
        self.act(self.kp, "card_create", {"id": "npc-1", "npc": True, "name": "旅店老板"})
        kp_cards = {c["id"]: c for c in game.project(self.room, self.kp)["cards"]}
        self.assertNotIn("public", kp_cards["a"])
        self.assertIs(kp_cards["npc-1"]["public"], False)
        self.assertNotIn(
            "npc-1", {c["id"] for c in game.project(self.room, self.a)["cards"]}
        )

        self.act(self.kp, "card_visibility", {"card": "npc-1", "public": True})
        kp_cards2 = {c["id"]: c for c in game.project(self.room, self.kp)["cards"]}
        pl_cards2 = {c["id"]: c for c in game.project(self.room, self.a)["cards"]}
        self.assertIs(kp_cards2["npc-1"]["public"], True)
        self.assertIs(pl_cards2["npc-1"]["public"], True)

        self.act(self.kp, "card_visibility", {"card": "npc-1", "public": False})
        self.act(
            self.kp,
            "unit",
            {"id": "u-npc", "name": "旅店老板", "card": "npc-1", "score": 5, "hidden": False},
        )
        pl_cards3 = {c["id"]: c for c in game.project(self.room, self.a)["cards"]}
        self.assertIs(pl_cards3["npc-1"]["public"], False)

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

        # Defense-in-depth: legacy pre-existing stale seat refs on node/token/edge
        # still allow KP edits while explicit invalid visibility/seat inputs are rejected.
        board_sid = scenes.apply(
            self.room,
            self.kp,
            "scene.create",
            {"kind": "board", "name": "LegacyBoard"},
            lambda text, audience=None: self.events.append((text, audience)),
        )["id"]
        board = next(s for s in self.room["scenes"]["items"] if s["id"] == board_sid)
        board["nodes"].append(
            {
                "id": "stale-note",
                "author": "ghost",
                "kind": "note",
                "title": "GhostNote",
                "text": "old",
                "x": 100,
                "y": 100,
                "link": None,
                "visibility": ["ghost"],
            }
        )
        scenes.apply(
            self.room,
            self.kp,
            "scene.node",
            {"scene": board_sid, "id": "stale-note", "x": 200, "y": 250},
            lambda text, audience=None: self.events.append((text, audience)),
        )
        self.assertEqual(board["nodes"][0]["visibility"], [])
        self.assertEqual((board["nodes"][0]["x"], board["nodes"][0]["y"]), (200, 250))
        with self.assertRaises(ValueError):
            scenes.apply(
                self.room,
                self.kp,
                "scene.node",
                {"scene": board_sid, "id": "stale-note", "visibility": ["ghost"]},
                lambda text, audience=None: self.events.append((text, audience)),
            )

    def test_mixed_format_st_commands_do_not_swallow_adjacent_pairs(self):
        self.act(self.kp, "card_create", {"id": "st-mix", "seat": "a", "name": "混合录入卡"})
        for cmd, expected in (
            (".st 力量60敏捷:50 HP12", [("力量", 60), ("敏捷", 50), ("HP", 12)]),
            (".st 力量60敏捷 50 HP12", [("力量", 60), ("敏捷", 50), ("HP", 12)]),
            (".st 力量60敏捷50 HP12", [("力量", 60), ("敏捷", 50), ("HP", 12)]),
            (".st 力量60敏捷 之魂 50", [("力量", 60), ("敏捷 之魂", 50)]),
            (".st HP-2敏捷:50", [("HP", -2), ("敏捷", 50)]),
            (".st 力量60 1环法术位:3", [("力量", 60), ("1环法术位", 3)]),
            (".st MK-2 40", [("MK-2", 40)]),
            (".st First-Aid 50", [("First-Aid", 50)]),
        ):
            with self.subTest(cmd=cmd):
                self.assertEqual(game._parse_st(cmd[4:]), expected)

        # End-to-end game.st persists the clean mixed-format attributes onto the card.
        self.act(self.a, "st", {"card": "st-mix", "text": ".st 力量60敏捷:50 HP12"})
        card = self.room["game"]["cards"]["st-mix"]
        self.assertEqual(card["core"]["力量"], 60)
        self.assertEqual(card["core"]["敏捷"], 50)
        self.assertEqual(card["core"]["HP"], 12)
        self.assertNotIn("力量60敏捷", card["core"])

    def test_bulk_review_explicit_ids_partial_failure_and_bulleted_item_remove(self):
        self.room["settings"]["cardApproval"] = True
        self.act(
            self.kp,
            "card_create",
            {"id": "bag-card", "seat": "a", "name": "背包测试卡"},
        )
        self.act(
            self.kp,
            "change",
            {
                "card": "bag-card",
                "change": {
                    "kind": "archive",
                    "key": "背包",
                    "value": "- Torch\nTorch\nPotion",
                },
            },
        )
        r1 = self.act(
            self.a,
            "change",
            {"card": "bag-card", "change": {"kind": "item", "action": "remove", "item": "Potion"}},
        )["requestId"]
        r2 = self.act(
            self.a,
            "change",
            {"card": "bag-card", "change": {"kind": "item", "action": "remove", "item": "Potion"}},
        )["requestId"]
        r_del = self.act(self.a, "card_delete", {"card": "bag-card"})["requestId"]

        # Reviewing explicit visible IDs ignores concurrently arrived card_delete and reports partial failure!
        res = self.act(self.kp, "review", {"ids": [r1, r2], "approve": True})
        self.assertEqual(res["processed"], 1)
        self.assertEqual(res["ids"], [r1])
        self.assertEqual(len(res["failed"]), 1)
        self.assertEqual(res["failed"][0]["id"], r2)
        self.assertIn("背包中没有该物品", res["failed"][0]["error"])
        self.assertIn("bag-card", self.room["game"]["cards"])
        pending_ids = [
            req["id"]
            for req in self.room["game"]["requests"]
            if req["status"] == "pending"
        ]
        self.assertEqual(pending_ids, [r2, r_del])

        # Stale / unknown IDs are rejected explicitly.
        with self.assertRaises(ValueError):
            self.act(self.kp, "review", {"ids": ["nonexistent-req"], "approve": True})

        # Exact bulleted item removal removes `- Torch` without touching bare `Torch`!
        self.room["settings"]["cardApproval"] = False
        self.act(
            self.a,
            "change",
            {"card": "bag-card", "change": {"kind": "item", "action": "remove", "item": "- Torch"}},
        )
        self.assertEqual(self.room["game"]["cards"]["bag-card"]["archive"]["背包"], "Torch")

    def test_pr8_round2_coc_macro_resume_skip_st_glued_stack_fog_and_board_note(self):
        # P2-1: Public macro named "1d20" MUST NOT hijack default CoC roll when expression is omitted.
        self.act(self.kp, "macro", {"name": "1d20", "expression": "2d6", "visibility": "public"})
        r_coc = self.act(self.a, "roll", {"system": "coc", "bonus": 0})
        self.assertEqual(r_coc["expression"], "CoC 百分骰")
        r_macro = self.act(self.a, "roll", {"system": "coc", "expression": "1d20"})
        self.assertEqual(r_macro["expression"], "2d6")

        # P2-2: Removing current unit A(20) and adding D(15) runs D, B, C in Round 1, then D in Round 2.
        self.act(self.kp, "mode", {"mode": "combat"})
        self.act(
            self.kp,
            "unit_batch",
            {
                "units": [
                    {"id": "A", "name": "A", "score": 20},
                    {"id": "B", "name": "B", "score": 10},
                    {"id": "C", "name": "C", "score": 5},
                ]
            },
        )
        self.act(self.kp, "next")
        self.assertEqual((self.room["game"]["round"], self.room["game"]["current"]), (1, "A"))
        self.act(self.kp, "unit_remove", {"id": "A"})
        self.act(self.kp, "unit", {"id": "D", "name": "D", "score": 15})
        seq = []
        for _ in range(4):
            self.act(self.kp, "next")
            seq.append((self.room["game"]["round"], self.room["game"]["current"]))
        self.assertEqual(seq, [(1, "D"), (1, "B"), (1, "C"), (2, "D")])

        # P2-3: Space-separated value glued to next attribute parses cleanly alongside mixed formats.
        for cmd, expected in (
            (".st 力量 60敏捷50 HP12", [("力量", 60), ("敏捷", 50), ("HP", 12)]),
            (".st 力量 60敏捷:50 HP12", [("力量", 60), ("敏捷", 50), ("HP", 12)]),
            (".st 力量 -2敏捷50", [("力量", -2), ("敏捷", 50)]),
            (".st Model MK-2: 40", [("Model MK-2", 40)]),
            (".st Level 2: 5", [("Level 2", 5)]),
            (".st 1环 法术位 3", [("1环 法术位", 3)]),
        ):
            with self.subTest(cmd=cmd):
                self.assertEqual(game._parse_st(cmd[4:]), expected)

        # P2-4: Exact stacked line removal decrements `- Potion ×2` without touching bare `Potion`.
        self.act(self.kp, "card_create", {"id": "stack-card", "seat": "a", "name": "堆叠卡"})
        self.act(
            self.kp,
            "change",
            {
                "card": "stack-card",
                "change": {"kind": "archive", "key": "背包", "value": "- Potion ×2\nPotion"},
            },
        )
        self.act(
            self.a,
            "change",
            {"card": "stack-card", "change": {"kind": "item", "action": "remove", "item": "- Potion ×2"}},
        )
        self.assertEqual(
            self.room["game"]["cards"]["stack-card"]["archive"]["背包"],
            "- Potion ×1\nPotion",
        )
        self.act(
            self.a,
            "change",
            {"card": "stack-card", "change": {"kind": "item", "action": "remove", "item": "- Potion ×1"}},
        )
        self.assertEqual(
            self.room["game"]["cards"]["stack-card"]["archive"]["背包"],
            "Potion",
        )

        # P2-5: Fog compaction does NOT discard non-subsumed circles while under MAX_ITEMS (500).
        sid = scenes.apply(
            self.room,
            self.kp,
            "scene.create",
            {"kind": "map", "name": "SnakeFog"},
            lambda text, audience=None: self.events.append((text, audience)),
        )["id"]
        scenes.apply(
            self.room,
            self.kp,
            "scene.token",
            {"scene": sid, "name": "Scout", "seat": "a", "x": 20, "y": 20, "sight": 10},
            lambda text, audience=None: self.events.append((text, audience)),
        )
        scene = next(s for s in self.room["scenes"]["items"] if s["id"] == sid)
        tid = scene["tokens"][0]["id"]
        waypoints = [
            (25, 20), (925, 20), (925, 70), (25, 70),
            (25, 120), (925, 120), (925, 170), (25, 170),
            (25, 220), (925, 220),
        ]
        for wx, wy in waypoints:
            scenes.apply(
                self.room,
                self.a,
                "scene.move",
                {"scene": sid, "id": tid, "x": wx, "y": wy},
                lambda text, audience=None: self.events.append((text, audience)),
            )
        self.assertLessEqual(len(scene["explored"]["a"]), scenes.MAX_ITEMS)
        # (11, 20) lies inside initial (20, 20, r=10) and outside (25, 20, r=10) — MUST stay explored!
        self.assertTrue(
            any(
                math.hypot(11 - c["x"], 20 - c["y"]) <= c["r"]
                for c in scene["explored"]["a"]
            )
        )

        # P2-7: Player moving a KP-published board note preserves visibility="all".
        bsid = scenes.apply(
            self.room,
            self.kp,
            "scene.create",
            {"kind": "board", "name": "ClueBoard"},
            lambda text, audience=None: self.events.append((text, audience)),
        )["id"]
        scenes.apply(
            self.room,
            self.a,
            "scene.node",
            {"scene": bsid, "title": "玩家便笺", "x": 100, "y": 100},
            lambda text, audience=None: self.events.append((text, audience)),
        )
        board = next(s for s in self.room["scenes"]["items"] if s["id"] == bsid)
        nid = board["nodes"][0]["id"]
        scenes.apply(
            self.room,
            self.kp,
            "scene.node",
            {"scene": bsid, "id": nid, "visibility": "all"},
            lambda text, audience=None: self.events.append((text, audience)),
        )
        self.assertEqual(len(scenes.project(self.room, self.b)["items"][-1]["nodes"]), 1)
        # Author drags the note -> third player b MUST still see it!
        scenes.apply(
            self.room,
            self.a,
            "scene.node",
            {"scene": bsid, "id": nid, "x": 320, "y": 240},
            lambda text, audience=None: self.events.append((text, audience)),
        )
        self.assertEqual(board["nodes"][0]["visibility"], "all")
        self.assertEqual(len(scenes.project(self.room, self.b)["items"][-1]["nodes"]), 1)


if __name__ == "__main__":
    unittest.main()
