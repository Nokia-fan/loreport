"""Comprehensive tests for chat image attachments, avatars, and per-campaign desktop backgrounds."""

import base64
import io
import json
import tempfile
import threading
import unittest
from pathlib import Path
from urllib.error import HTTPError
from urllib.parse import quote
from urllib.request import Request

from PIL import Image

import media
from server import PUBLIC_FILES, make_server
from storage import load_room, save, uid
from tests.test_room import Player


PASSWORD = "media-test-password-123"


def make_png(width=24, height=16, color=(40, 120, 200, 255), mode="RGBA"):
    img = Image.new(mode, (width, height), color)
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


def make_jpeg(width=40, height=20, color=(200, 80, 40), orientation=None, comment=None):
    img = Image.new("RGB", (width, height), color)
    exif = Image.Exif()
    if orientation is not None:
        exif[274] = orientation  # Orientation tag
    if comment is not None:
        exif[270] = comment  # ImageDescription
    buf = io.BytesIO()
    kwargs = {"format": "JPEG", "quality": 90}
    if orientation is not None or comment is not None:
        kwargs["exif"] = exif.tobytes()
    img.save(buf, **kwargs)
    return buf.getvalue()


def make_webp(width=32, height=32, color=(60, 180, 90, 200)):
    img = Image.new("RGBA", (width, height), color)
    buf = io.BytesIO()
    img.save(buf, format="WEBP")
    return buf.getvalue()


def make_animated_gif(width=30, height=20, comment=None):
    frames = [
        Image.new("RGB", (width, height), (255, 0, 0)),
        Image.new("RGB", (width, height), (0, 255, 0)),
        Image.new("RGB", (width, height), (0, 0, 255)),
    ]
    buf = io.BytesIO()
    kwargs = {
        "format": "GIF",
        "save_all": True,
        "append_images": frames[1:],
        "duration": [80, 90, 100],
        "loop": 0,
    }
    if comment is not None:
        kwargs["comment"] = comment
    frames[0].save(buf, **kwargs)
    return buf.getvalue()


def make_animated_webp(width=30, height=20, comment=None):
    frames = [
        Image.new("RGBA", (width, height), (255, 0, 0, 255)),
        Image.new("RGBA", (width, height), (0, 255, 0, 180)),
    ]
    buf = io.BytesIO()
    kwargs = {
        "format": "WEBP",
        "save_all": True,
        "append_images": frames[1:],
        "duration": [70, 90],
        "loop": 0,
    }
    if comment is not None:
        exif = Image.Exif()
        exif[270] = comment
        kwargs["exif"] = exif.tobytes()
    frames[0].save(buf, **kwargs)
    return buf.getvalue()


def make_apng(width=30, height=20, comment=None):
    frames = [
        Image.new("RGBA", (width, height), (20, 80, 220, 255)),
        Image.new("RGBA", (width, height), (220, 80, 20, 180)),
    ]
    buf = io.BytesIO()
    kwargs = {
        "format": "PNG",
        "save_all": True,
        "append_images": frames[1:],
        "duration": [60, 120],
        "loop": 0,
    }
    if comment is not None:
        exif = Image.Exif()
        exif[270] = comment
        kwargs["exif"] = exif.tobytes()
    frames[0].save(buf, **kwargs)
    return buf.getvalue()


class MediaHTTPClient(Player):
    def raw_request(self, method, path, body=None, headers=None, token=None):
        hdrs = dict(headers or {})
        if token:
            hdrs["Authorization"] = "Bearer " + token
        req = Request(self.base + path, data=body, headers=hdrs, method=method)
        try:
            with self.client.open(req, timeout=10) as res:
                return res.status, dict(res.headers.items()), res.read()
        except HTTPError as exc:
            if exc.code == 304:
                resp_hdrs = dict(exc.headers.items())
                exc.close()
                return 304, resp_hdrs, b""
            exc.close()
            raise

    def upload(self, path, data, content_type="image/png", extra_headers=None, token=None):
        hdrs = {"Content-Type": content_type}
        if extra_headers:
            hdrs.update(extra_headers)
        status, resp_headers, raw = self.raw_request("POST", path, data, hdrs, token=token)
        return status, resp_headers, json.loads(raw)

    def get_bytes(self, path, headers=None, token=None):
        return self.raw_request("GET", path, None, headers, token=token)


class MediaUnitValidationTests(unittest.TestCase):
    def test_static_transparency_survives_reencoding_and_resize(self):
        for fmt, mode, key in (("PNG", "RGB", (0, 0, 0)), ("PNG", "L", 0), ("GIF", "P", 0)):
            with self.subTest(fmt=fmt, mode=mode):
                img = Image.new(mode, (32, 16), 0)
                if mode == "P":
                    img.putpalette([0, 0, 0, 255, 255, 255])
                img.paste((255, 255, 255) if mode == "RGB" else 1, (16, 0, 32, 16))
                raw = io.BytesIO()
                img.save(raw, fmt, transparency=key, comment=b"private-comment")
                for limit in (None, 16):
                    out = media.validate_image(
                        raw.getvalue(), max_bytes=media.MAX_CHAT_IMAGE_BYTES,
                        make_thumb=True, max_dim=limit,
                    )
                    for part in ("body", "thumb_body"):
                        self.assertNotIn(b"private-comment", out[part])
                        with Image.open(io.BytesIO(out[part])) as decoded:
                            rgba = decoded.convert("RGBA")
                            self.assertEqual(rgba.getpixel((0, 0))[3], 0)
                            self.assertEqual(rgba.getpixel((rgba.width - 1, 0))[3], 255)

    def test_validate_image_rejects_unsafe_corrupt_oversize_and_bombs(self):
        svg = b'<svg xmlns="http://www.w3.org/2000/svg"><script>alert(1)</script></svg>'
        html_payload = b"<!doctype html><html><body><script>alert(1)</script></body></html>"
        for bad in (b"", svg, html_payload, b"\x89PNG\r\n\x1a\ncorrupt", b"not-an-image"):
            with self.assertRaises(ValueError):
                media.validate_image(bad, max_bytes=media.MAX_CHAT_IMAGE_BYTES)

        # Oversize rejected cleanly
        tiny = make_png(10, 10)
        with self.assertRaises(ValueError):
            media.validate_image(tiny, max_bytes=len(tiny) - 1)

        # Dimension > MAX_IMAGE_EDGE rejected before pixel allocation
        # Build a valid small-byte PNG header with 9000x10 dimensions
        tall_wide = Image.new("1", (9000, 10), 0)
        buf = io.BytesIO()
        tall_wide.save(buf, format="PNG")
        with self.assertRaises(ValueError):
            media.validate_image(buf.getvalue(), max_bytes=media.MAX_CHAT_IMAGE_BYTES)

        # Pixel count > 16M rejected (4500 x 4500 = 20.25M > 16M, both <= 8192)
        huge = Image.new("1", (4500, 4500), 0)
        buf = io.BytesIO()
        huge.save(buf, format="PNG")
        with self.assertRaises(ValueError):
            media.validate_image(buf.getvalue(), max_bytes=media.MAX_CHAT_IMAGE_BYTES)

    def test_validate_image_exif_transpose_strip_avatar_resize_and_animated_gif(self):
        # EXIF orientation 6 rotates 40x20 -> 20x40 and strips EXIF comment
        raw_jpg = make_jpeg(40, 20, orientation=6, comment="SECRET_GPS_TAG")
        self.assertIn(b"SECRET_GPS_TAG", raw_jpg)
        out = media.validate_image(
            raw_jpg, max_bytes=media.MAX_CHAT_IMAGE_BYTES, make_thumb=True
        )
        self.assertEqual(out["mime"], "image/jpeg")
        self.assertEqual((out["width"], out["height"]), (20, 40))
        self.assertNotIn(b"SECRET_GPS_TAG", out["body"])
        self.assertIsNotNone(out["thumb_body"])
        self.assertEqual(out["thumb_mime"], "image/jpeg")

        # Avatar oversized edge resized to <= 512 preserving aspect ratio
        big_png = make_png(1200, 600)
        av = media.validate_image(
            big_png, max_bytes=media.MAX_AVATAR_BYTES, max_dim=media.MAX_AVATAR_DIM
        )
        self.assertEqual((av["width"], av["height"]), (512, 256))
        self.assertIsNone(av["thumb_body"])

        # WebP accepted
        wp = media.validate_image(
            make_webp(32, 32), max_bytes=media.MAX_CHAT_IMAGE_BYTES, make_thumb=True
        )
        self.assertEqual(wp["mime"], "image/webp")
        self.assertEqual(wp["thumb_mime"], "image/png")

        # Animated GIF preserves frames for chat (re-encoded, comment & trailing stripped) and flattens for avatar
        gif_bytes = make_animated_gif(30, 20, comment=b"SECRET_GIF_COMMENT") + b"TRAILING_GIF_JUNK"
        self.assertIn(b"SECRET_GIF_COMMENT", gif_bytes)
        chat_gif = media.validate_image(
            gif_bytes, max_bytes=media.MAX_CHAT_IMAGE_BYTES, make_thumb=True
        )
        self.assertEqual(chat_gif["mime"], "image/gif")
        self.assertNotIn(b"SECRET_GIF_COMMENT", chat_gif["body"])
        self.assertNotIn(b"TRAILING_GIF_JUNK", chat_gif["body"])
        with Image.open(io.BytesIO(chat_gif["body"])) as ag:
            self.assertTrue(getattr(ag, "is_animated", False))
            self.assertEqual(getattr(ag, "n_frames", 1), 3)
        with Image.open(io.BytesIO(chat_gif["thumb_body"])) as th:
            self.assertFalse(getattr(th, "is_animated", False))

        av_gif = media.validate_image(
            gif_bytes, max_bytes=media.MAX_AVATAR_BYTES, max_dim=media.MAX_AVATAR_DIM
        )
        self.assertEqual(av_gif["mime"], "image/png")

        # Animated WebP & APNG strip EXIF and trailing bytes while preserving animation frames
        webp_anim = make_animated_webp(30, 20, comment="SECRET_WEBP_EXIF") + b"TRAILING_WEBP"
        self.assertIn(b"SECRET_WEBP_EXIF", webp_anim)
        out_webp = media.validate_image(
            webp_anim, max_bytes=media.MAX_CHAT_IMAGE_BYTES, make_thumb=True
        )
        self.assertEqual(out_webp["mime"], "image/webp")
        self.assertNotIn(b"SECRET_WEBP_EXIF", out_webp["body"])
        self.assertNotIn(b"TRAILING_WEBP", out_webp["body"])
        with Image.open(io.BytesIO(out_webp["body"])) as aw:
            self.assertTrue(getattr(aw, "is_animated", False))
            self.assertEqual(getattr(aw, "n_frames", 1), 2)

        apng_anim = make_apng(30, 20, comment="SECRET_APNG_EXIF") + b"TRAILING_APNG"
        self.assertIn(b"SECRET_APNG_EXIF", apng_anim)
        out_apng = media.validate_image(
            apng_anim, max_bytes=media.MAX_CHAT_IMAGE_BYTES, make_thumb=True
        )
        self.assertEqual(out_apng["mime"], "image/png")
        self.assertNotIn(b"SECRET_APNG_EXIF", out_apng["body"])
        self.assertNotIn(b"TRAILING_APNG", out_apng["body"])
        with Image.open(io.BytesIO(out_apng["body"])) as ap:
            self.assertTrue(getattr(ap, "is_animated", False))
            self.assertEqual(getattr(ap, "n_frames", 1), 2)

    def test_validate_image_rejects_multiframe_pixel_bomb_and_oversized_animated_avatar(self):
        # 20 distinct alternating frames of 2000x2000 = 80M pixels > 64M MAX_ANIMATED_TOTAL_PIXELS
        f1 = Image.new("P", (2000, 2000), 0)
        f2 = Image.new("P", (2000, 2000), 1)
        buf = io.BytesIO()
        alternating = [f2 if i % 2 == 0 else f1 for i in range(19)]
        f1.save(
            buf,
            format="GIF",
            save_all=True,
            append_images=alternating,
            duration=40,
            loop=0,
            optimize=False,
        )
        bomb = buf.getvalue()
        self.assertLess(len(bomb), media.MAX_CHAT_IMAGE_BYTES)
        with Image.open(io.BytesIO(bomb)) as chk:
            self.assertEqual(getattr(chk, "n_frames", 1), 20)
        with self.assertRaisesRegex(ValueError, "动图总像素超出限制"):
            media.validate_image(bomb, max_bytes=media.MAX_CHAT_IMAGE_BYTES)

        # Animated GIF whose static re-encoded PNG exceeds max_bytes must be rejected
        noisy_gif = io.BytesIO()
        import os

        r1 = Image.frombytes("RGB", (64, 64), os.urandom(64 * 64 * 3)).convert("P")
        r2 = Image.frombytes("RGB", (64, 64), os.urandom(64 * 64 * 3)).convert("P")
        r1.save(noisy_gif, format="GIF", save_all=True, append_images=[r2], duration=50, loop=0)
        raw_noisy = noisy_gif.getvalue()
        # Allow input bytes through raw cap, but static RGBA->PNG will be larger than raw_noisy
        out_png = media._encode_static(r1.convert("RGBA"), "PNG", 1024 * 1024)[0]
        if len(out_png) > len(raw_noisy):
            with self.assertRaisesRegex(ValueError, "处理后的图片体积超出限制"):
                media.validate_image(
                    raw_noisy, max_bytes=len(raw_noisy), max_dim=media.MAX_AVATAR_DIM
                )
        else:
            # Synthesize a max_bytes strictly between raw input and re-encoded PNG using a smaller cap
            with self.assertRaises(ValueError):
                media.validate_image(raw_noisy, max_bytes=len(out_png) - 1, max_dim=media.MAX_AVATAR_DIM)

    def test_sanitize_filename_strips_traversal_and_control_chars(self):
        self.assertEqual(
            media.sanitize_filename("../../secret/path/线索\x00\u202e图.png"),
            "线索图.png",
        )
        long_name = "a" * 200 + ".jpeg"
        cleaned = media.sanitize_filename(long_name)
        self.assertLessEqual(len(cleaned), 120)
        self.assertTrue(cleaned.endswith(".jpeg"))


class MediaHTTPIntegrationTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.db_path = Path(self.temp.name) / "media.sqlite3"
        self.server = make_server("127.0.0.1", 0, self.db_path)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.thread.join, 5)
        self.addCleanup(self.server.shutdown)
        self.base = f"http://127.0.0.1:{self.server.server_port}"

        self.kp = MediaHTTPClient(self.base)
        self.pl1 = MediaHTTPClient(self.base)
        self.pl2 = MediaHTTPClient(self.base)
        self.outsider = MediaHTTPClient(self.base)
        self.anon = MediaHTTPClient(self.base)
        self.bridge = MediaHTTPClient(self.base)

        self.kp_user = self.register(self.kp, "KP主持")
        self.pl1_user = self.register(self.pl1, "玩家甲")
        self.pl2_user = self.register(self.pl2, "玩家乙")
        self.outsider_user = self.register(self.outsider, "局外人")

        self.room_a = self.kp.api("/api/rooms", {"name": "雾港战役A"})["id"]
        invite_a = self.kp.api(f"/api/rooms/{self.room_a}")["invite"]
        self.pl1.api("/api/join", {"invite": invite_a})
        self.pl2.api("/api/join", {"invite": invite_a})
        self.kp_seat = self.kp.api(f"/api/rooms/{self.room_a}")["me"]["id"]
        self.pl1_seat = self.pl1.api(f"/api/rooms/{self.room_a}")["me"]["id"]
        self.pl2_seat = self.pl2.api(f"/api/rooms/{self.room_a}")["me"]["id"]

        self.room_b = self.kp.api("/api/rooms", {"name": "山庄战役B"})["id"]
        invite_b = self.kp.api(f"/api/rooms/{self.room_b}")["invite"]
        self.pl1.api("/api/join", {"invite": invite_b})

    def register(self, client, name):
        return client.api("/api/register", {"name": name, "password": PASSWORD})["user"]

    def expect_http(self, code, fn, *args, **kwargs):
        with self.assertRaises(HTTPError) as ctx:
            fn(*args, **kwargs)
        self.assertEqual(ctx.exception.code, code)
        return ctx.exception

    def make_lobby_ai(self, owner, name, rid, role="pl"):
        agent = owner.api("/api/agents", {"name": name, "requestId": uid()})
        owner.api(f"/api/agents/{agent['id']}/room", {"room": rid, "role": role})
        code = owner.api(f"/api/agents/{agent['id']}/pair", {"requestId": uid()})["code"]
        token = self.bridge.api("/api/bridge/agent-pair", {"code": code})["token"]
        target = self.bridge.api("/api/bridge/agent-target", token=token)
        entered = self.bridge.api(
            "/api/bridge/agent-enter",
            {
                "room": target["target"]["room"],
                "seat": target["target"]["seat"],
                "generation": target["generation"],
                "manifest": {
                    k: target["target"][k] for k in ("room", "seat", "owner", "persona")
                },
            },
            token=token,
        )
        return agent["id"], entered["seat"], entered["lease"]

    def test_only_uploader_can_discard_unbound_images(self):
        path = f"/api/rooms/{self.room_a}/attachments"
        first, second = [self.pl1.upload(path, make_png())[2]["attachment"] for _ in range(2)]
        url = first["url"] + "/discard"
        self.assertFalse(self.pl2.api(url, {})["discarded"])
        self.assertFalse(self.pl1.api(url.replace(self.room_a, self.room_b), {})["discarded"])
        self.assertTrue(self.pl1.api(url, {})["discarded"])
        self.assertFalse(self.pl1.api(url, {})["discarded"])
        self.expect_http(404, self.pl1.get_bytes, first["url"])
        self.pl1.action(self.room_a, "chat.send", {"attachments": [second["id"]]})
        self.assertFalse(self.pl1.api(second["url"] + "/discard", {})["discarded"])
        self.assertEqual(self.pl2.get_bytes(second["url"])[0], 200)

    def test_delegated_portrayal_respects_hidden_card_visibility(self):
        rid = self.room_a
        path = f"/api/rooms/{rid}"
        self.kp.action(rid, "game.card_create", {"id": "hidden", "npc": True, "name": "未揭晓"})
        avatar = self.kp.upload(path + "/cards/hidden/avatar", make_png())[2]["avatar"]
        linked = self.kp.action(rid, "npc.save", {"name": "别名", "cardId": "hidden"})["id"]
        self.kp.action(rid, "game.card_create", {"id": "other", "npc": True, "name": "另一个"})
        self.kp.action(rid, "npc.save", {"name": "普通身份"})
        for permission in ("combat", "npc", "modules"):
            with self.subTest(permission=permission):
                self.kp.action(rid, "seat.update", {
                    "seat": self.pl1_seat, "role": "assistant", "permissions": [permission],
                })
                identities = self.pl1.api(path)["npcIdentities"]
                self.assertNotIn("未揭晓", str(identities))
                self.assertNotIn("另一个", str(identities))
                self.expect_http(404, self.pl1.get_bytes, avatar)
                if permission == "modules":
                    continue
                self.assertEqual([i["name"] for i in identities], ["普通身份"])
                self.expect_http(403, self.pl1.action, rid, "chat.send", {"asNpc": linked, "text": "hello"})
                self.expect_http(403, self.pl1.action, rid, "npc.save", {"cardId": "hidden", "name": "链接"})
                self.expect_http(403, self.pl1.action, rid, "npc.save", {"id": linked, "cardId": None})
                self.expect_http(403, self.pl1.action, rid, "npc.delete", {"id": linked})
                self.expect_http(403, self.pl1.upload, path + f"/npcs/{linked}/avatar", make_png())
                self.expect_http(403, self.pl1.api, path + f"/npcs/{linked}/avatar/delete", {})
        self.kp.action(rid, "seat.update", {
            "seat": self.pl1_seat, "role": "assistant", "permissions": ["npc", "cards"],
        })
        self.assertEqual(self.pl1.get_bytes(avatar)[0], 200)
        self.assertIn("未揭晓", str(self.pl1.api(path)["npcIdentities"]))
        self.kp.action(rid, "game.card_visibility", {"card": "hidden", "public": True})
        self.kp.action(rid, "seat.update", {
            "seat": self.pl1_seat, "role": "assistant", "permissions": ["npc"],
        })
        self.assertIn("未揭晓", str(self.pl1.api(path)["npcIdentities"]))
        self.pl1.action(rid, "chat.send", {"asNpc": linked, "text": "hello"})
        self.expect_http(403, self.pl1.upload, path + f"/npcs/{linked}/avatar", make_png())

    def test_legacy_card_viewer_can_fetch_only_their_projected_portrait(self):
        rid = self.room_a
        path = f"/api/rooms/{rid}"
        self.kp.action(rid, "game.card_create", {"id": "hidden", "name": "狐", "npc": True})
        url = self.kp.upload(path + "/cards/hidden/avatar", make_png())[2]["avatar"]
        with self.server.app.db.transaction(True) as con:
            state = load_room(con, rid)
            state["seats"][self.pl1_seat].update(role="assistant", permissions=["*"])
            save(con, state)
        card = next(c for c in self.pl1.api(path)["game"]["cards"] if c["id"] == "hidden")
        self.assertEqual(card["avatar"], url)
        self.assertEqual(self.pl1.get_bytes(url)[0], 200)
        self.expect_http(404, self.pl2.get_bytes, url)

    def test_removing_unused_npc_and_legacy_seat_releases_avatar(self):
        rid = self.room_a
        path = f"/api/rooms/{rid}"
        sid = self.pl1.action(rid, "seat.add", {"name": "未使用的旧席"})["seat"]
        legacy = self.pl1.upload(path + f"/seats/{sid}/avatar", make_png())[2]["avatar"]
        self.kp.action(rid, "seat.remove", {"seat": sid})
        self.kp.action(rid, "game.card_create", {"id": "unused", "npc": True, "name": "未使用"})
        card = self.kp.upload(path + "/cards/unused/avatar", make_png())[2]["avatar"]
        self.kp.action(rid, "game.card_delete", {"card": "unused"})
        with self.server.app.db.transaction() as con:
            for url in (legacy, card):
                aid = url.rsplit("/", 1)[-1]
                self.assertIsNone(con.execute("SELECT id FROM avatar_assets WHERE id=?", (aid,)).fetchone())
                self.assertIsNone(con.execute("SELECT 1 FROM room_avatar_refs WHERE avatar_id=?", (aid,)).fetchone())

    def test_profile_changes_reach_existing_room_pollers(self):
        paths = [f"/api/rooms/{rid}" for rid in (self.room_a, self.room_b)]
        old = [self.kp.api(path)["revision"] for path in paths]
        user_url = self.pl1.upload("/api/me/avatar", make_png())[2]["avatar"]
        for path, revision in zip(paths, old):
            view = self.kp.api(f"{path}?after={revision}&wait=0")
            self.assertFalse(view.get("unchanged"))
            self.assertIn(user_url, [s["avatar"] for s in view["seats"]])
            self.assertEqual(view["events"], [])
        agent, sid, _ = self.make_lobby_ai(self.pl1, "新头像", self.room_a)
        path = paths[0]
        revision = self.kp.api(path)["revision"]
        url = self.pl1.upload(f"/api/agents/{agent}/avatar", make_png())[2]["avatar"]
        view = self.kp.api(f"{path}?after={revision}&wait=0")
        self.assertEqual(next(s for s in view["seats"] if s["id"] == sid)["avatar"], url)
        self.pl1.api(f"/api/agents/{agent}/avatar/delete", {})
        updated = self.kp.api(f"{path}?after={view['revision']}&wait=0")
        self.assertIsNone(next(s for s in updated["seats"] if s["id"] == sid)["avatar"])

    def test_npc_portrait_tracks_visible_sources_and_linked_aliases(self):
        rid = self.room_a
        path = f"/api/rooms/{rid}"
        self.kp.action(rid, "game.card_create", {"id": "fox", "npc": True, "name": "狐"})
        old = self.kp.upload(path + "/cards/fox/avatar", make_png())[2]["avatar"]
        for public in (True, False):
            self.kp.action(rid, "game.card_visibility", {"card": "fox", "public": public})
            if public:
                self.assertEqual(self.pl1.get_bytes(old)[0], 200)
            else:
                self.expect_http(404, self.pl1.get_bytes, old)
        ids = [self.kp.action(rid, "npc.save", {"name": alias, "cardId": "fox"})["id"]
               for alias in ("甲", "乙")]
        avatar_path = f"{path}/npcs/{ids[0]}/avatar"
        new = self.kp.upload(avatar_path, make_png(40, 40))[2]["avatar"]
        self.assertEqual([i["avatar"] for i in self.kp.api(path)["npcIdentities"]], [new, new])
        self.kp.api(avatar_path + "/delete", {})
        self.assertEqual([i["avatar"] for i in self.kp.api(path)["npcIdentities"]], [None, None])
        self.kp.upload(avatar_path, make_png())
        self.kp.action(rid, "npc.save", {"id": ids[0], "cardId": None})
        first = next(i for i in self.kp.api(path)["npcIdentities"] if i["id"] == ids[0])
        self.assertIsNone(first["avatar"])

    def test_reviewed_card_removal_unlinks_npc_and_preserves_only_real_snapshots(self):
        rid = self.room_a
        path = f"/api/rooms/{rid}"
        self.kp.action(rid, "room.settings", {"cardApproval": True})
        for index, spoken in enumerate((True, False)):
            cid = f"review{index}"
            self.kp.action(rid, "game.card_create", {
                "id": cid, "npc": True, "seat": self.pl1_seat, "name": cid,
            })
            url = self.kp.upload(path + f"/cards/{cid}/avatar", make_png())[2]["avatar"]
            nid = self.kp.action(rid, "npc.save", {
                "name": "化名" + cid, "cardId": cid, "moduleId": "archive",
            })["id"]
            if spoken:
                self.kp.action(rid, "chat.send", {"asNpc": nid, "text": "旧消息"})
            pending = self.pl1.action(rid, "game.card_delete", {"card": cid})
            self.kp.action(rid, "game.review", {"id": pending["requestId"], "approve": True})
            items = self.kp.api(path)["npcIdentities"]
            self.assertFalse(any(i.get("cardId") == cid or i["avatar"] == url for i in items))
            alias = next(i for i in items if i["id"] == nid)
            self.assertEqual((alias["name"], alias["moduleId"]), ("化名" + cid, "archive"))
            self.assertIsNone(alias["avatar"])
            self.assertNotIn("cardId", alias)
            if spoken:
                self.assertEqual(self.pl2.get_bytes(url)[0], 200)
            else:
                self.expect_http(404, self.kp.get_bytes, url)
        self.kp.action(rid, "seat.update", {
            "seat": self.pl2_seat, "role": "assistant", "permissions": ["npc"],
        })
        self.assertEqual(self.pl2.api(path)["npcIdentities"], [])
        self.expect_http(403, self.pl2.action, rid, "npc.delete", {"id": nid})
        self.expect_http(403, self.pl2.upload, path + f"/npcs/{nid}/avatar", make_png())

    def test_combat_proxy_does_not_borrow_a_hidden_same_name_portrait(self):
        rid = self.room_a
        path = f"/api/rooms/{rid}"
        self.kp.action(rid, "game.card_create", {"id": "masked", "npc": True, "name": "守卫"})
        img = self.kp.upload(path + "/cards/masked/avatar", make_png())[2]["avatar"]
        self.kp.action(rid, "npc.save", {"name": "守卫", "cardId": "masked"})
        self.kp.action(rid, "game.unit", {"id": "plain", "name": "守卫", "score": 12})
        self.kp.action(rid, "game.mode", {"mode": "combat"})
        self.kp.action(rid, "game.focus", {"id": "plain"})
        self.kp.action(rid, "game.proxy", {"id": "plain"})
        for args in ({}, {"as": "守卫"}):
            self.kp.action(rid, "chat.send", {"channel": "ic", "text": "巡逻", **args})
            self.assertIsNone(self.pl2.api(path)["events"][-1]["avatar"])
            self.expect_http(404, self.pl2.get_bytes, img)

    def test_public_files_register_media_shared_assets(self):
        self.assertTrue(
            {"media-shared.js", "media-ui.js", "media-shared.css"}.issubset(PUBLIC_FILES)
        )

    def test_chat_image_upload_send_order_idempotency_dm_hide_export_and_restart(self):
        png1 = make_png(60, 40, (255, 0, 0, 255))
        jpg2 = make_jpeg(80, 40, (0, 255, 0), orientation=6)
        webp3 = make_webp(50, 50, (0, 0, 255, 180))

        # Raw binary upload with URL-encoded Chinese filename + requestId idempotency
        req_id = "upload-req-" + uid()
        _, _, up1 = self.pl1.upload(
            f"/api/rooms/{self.room_a}/attachments",
            png1,
            "image/png",
            {"X-Filename": quote("线索一.png"), "X-Request-Id": req_id},
        )
        att1 = up1["attachment"]
        self.assertEqual(att1["name"], "线索一.png")
        self.assertEqual(att1["mime"], "image/png")
        self.assertEqual((att1["width"], att1["height"]), (60, 40))
        self.assertEqual(att1["url"], f"/api/rooms/{self.room_a}/attachments/{att1['id']}")
        self.assertEqual(att1["thumbUrl"], att1["url"] + "?variant=thumb")

        # Same requestId + same bytes -> idempotent replay
        _, _, up1_retry = self.pl1.upload(
            f"/api/rooms/{self.room_a}/attachments",
            png1,
            "image/png",
            {"X-Filename": quote("线索一.png"), "X-Request-Id": req_id},
        )
        self.assertEqual(up1_retry["attachment"]["id"], att1["id"])

        # Same requestId + different bytes -> 400
        self.expect_http(
            400,
            self.pl1.upload,
            f"/api/rooms/{self.room_a}/attachments",
            jpg2,
            "image/jpeg",
            {"X-Filename": quote("线索一.png"), "X-Request-Id": req_id},
        )

        # JSON Base64 Data URL upload
        b64_jpg = "data:image/jpeg;base64," + base64.b64encode(jpg2).decode("ascii")
        up2 = self.pl1.api(
            f"/api/rooms/{self.room_a}/attachments",
            {"data": b64_jpg, "filename": "笔记.jpg", "requestId": uid()},
        )
        att2 = up2["attachment"]
        self.assertEqual((att2["width"], att2["height"]), (40, 80))  # EXIF transposed

        # Reject SVG via both raw binary and JSON Data URL
        svg = b'<svg xmlns="http://www.w3.org/2000/svg"><script>alert(1)</script></svg>'
        self.expect_http(
            400,
            self.pl1.upload,
            f"/api/rooms/{self.room_a}/attachments",
            svg,
            "image/svg+xml",
        )
        self.expect_http(
            400,
            self.pl1.upload,
            f"/api/rooms/{self.room_a}/attachments",
            svg,
            "image/png",
        )
        self.expect_http(
            400,
            self.pl1.api,
            f"/api/rooms/{self.room_a}/attachments",
            {"data": "data:image/svg+xml;base64," + base64.b64encode(svg).decode("ascii")},
        )

        # Staged attachment readable ONLY by uploader, 404 for KP/peers/outsider
        st, hdrs, raw_staged = self.pl1.get_bytes(att1["url"])
        self.assertEqual(st, 200)
        self.assertTrue(raw_staged.startswith(b"\x89PNG"))
        self.expect_http(404, self.kp.get_bytes, att1["url"])
        self.expect_http(404, self.pl2.get_bytes, att1["url"])
        self.expect_http(403, self.outsider.get_bytes, att1["url"])
        self.expect_http(401, self.anon.get_bytes, att1["url"])

        # Forging another seat's staged attachment in chat.send -> 400
        self.expect_http(
            400,
            self.pl2.action,
            self.room_a,
            "chat.send",
            {"channel": "ic", "text": "steal", "attachments": [att1["id"]]},
        )

        # Duplicate attachment IDs in one message -> 400
        self.expect_http(
            400,
            self.pl1.action,
            self.room_a,
            "chat.send",
            {"channel": "ic", "text": "", "attachments": [att1["id"], att1["id"]]},
        )

        # Pure-image message (empty/omitted text) succeeds
        _, _, up3 = self.pl1.upload(
            f"/api/rooms/{self.room_a}/attachments", webp3, "image/webp"
        )
        att3 = up3["attachment"]
        pure_cid = "pure-img-" + uid()
        pure_res = self.pl1.api(
            f"/api/rooms/{self.room_a}/action",
            {
                "id": pure_cid,
                "op": "chat.send",
                "data": {"channel": "ic", "text": "", "attachments": [att3["id"]]},
            },
        )
        # Idempotent retry returns exact same event ID
        pure_retry = self.pl1.api(
            f"/api/rooms/{self.room_a}/action",
            {
                "id": pure_cid,
                "op": "chat.send",
                "data": {"channel": "ic", "text": "", "attachments": [att3["id"]]},
            },
        )
        self.assertEqual(pure_retry["id"], pure_res["id"])

        # Re-binding already-sent attachment in a new action -> 400
        self.expect_http(
            400,
            self.pl1.action,
            self.room_a,
            "chat.send",
            {"channel": "ic", "text": "reuse", "attachments": [att3["id"]]},
        )

        # Multi-image ordered message: [att2, att1] preserves exact order
        multi_res = self.pl1.action(
            self.room_a,
            "chat.send",
            {
                "channel": "ic",
                "text": "两张线索图",
                "attachments": [att2["id"], att1["id"]],
            },
        )
        events = self.pl2.api(f"/api/rooms/{self.room_a}")["events"]
        pure_ev = next(e for e in events if e["id"] == pure_res["id"])
        multi_ev = next(e for e in events if e["id"] == multi_res["id"])
        self.assertEqual(pure_ev["text"], "")
        self.assertEqual(len(pure_ev["attachments"]), 1)
        self.assertEqual(pure_ev["attachments"][0]["kind"], "image")
        self.assertEqual(
            [(a["id"], a["ord"]) for a in multi_ev["attachments"]],
            [(att2["id"], 0), (att1["id"], 1)],
        )

        # Security headers + ETag / 304 on original and thumbnail
        st, hdrs, body = self.pl2.get_bytes(att1["url"])
        self.assertEqual(st, 200)
        lower_hdrs = {k.lower(): v for k, v in hdrs.items()}
        self.assertEqual(lower_hdrs["x-content-type-options"], "nosniff")
        self.assertEqual(lower_hdrs["content-disposition"], "inline")
        self.assertEqual(
            lower_hdrs["content-security-policy"],
            "default-src 'none'; img-src 'self'; sandbox",
        )
        self.assertEqual(lower_hdrs["cache-control"], "private, no-cache")
        self.assertIn("Authorization", lower_hdrs["vary"])
        etag = lower_hdrs["etag"]
        st_304, _, body_304 = self.pl2.get_bytes(att1["url"], {"If-None-Match": etag})
        self.assertEqual(st_304, 304)
        self.assertEqual(body_304, b"")

        st_th, th_hdrs, th_body = self.pl2.get_bytes(att1["thumbUrl"])
        self.assertEqual(st_th, 200)
        self.assertTrue(len(th_body) > 0)

        # timeline.edit preserves attachments when editing caption or clearing caption
        self.kp.action(
            self.room_a,
            "timeline.edit",
            {"event": multi_res["id"], "text": ""},
        )
        edited_ev = next(
            e for e in self.pl2.api(f"/api/rooms/{self.room_a}")["events"]
            if e["id"] == multi_res["id"]
        )
        self.assertEqual(edited_ev["text"], "")
        self.assertEqual(len(edited_ev["attachments"]), 2)

        # Hide event -> public_event strips attachments AND GET returns 403 (even with ETag!)
        self.kp.action(self.room_a, "timeline.edit", {"event": multi_res["id"], "hide": True})
        hidden_ev = next(
            e for e in self.pl2.api(f"/api/rooms/{self.room_a}")["events"]
            if e["id"] == multi_res["id"]
        )
        self.assertEqual(hidden_ev["attachments"], [])
        self.expect_http(403, self.pl2.get_bytes, att1["url"], {"If-None-Match": etag})
        self.expect_http(403, self.kp.get_bytes, att1["url"])

        # Restore event -> attachments and GET return to 200
        self.kp.action(self.room_a, "timeline.edit", {"event": multi_res["id"], "restore": True})
        st_restored, _, _ = self.pl2.get_bytes(att1["url"])
        self.assertEqual(st_restored, 200)

        # HTML export includes pure-image events cleanly
        _, _, exported = self.kp.get_bytes(f"/api/rooms/{self.room_a}/export?mode=story")
        self.assertIn("[图片附件 ×1]".encode("utf-8"), exported)

        # Reopen database on an independent server instance -> persistence survives restart
        with make_server("127.0.0.1", 0, self.db_path) as reopened:
            t = threading.Thread(target=reopened.serve_forever, daemon=True)
            t.start()
            try:
                peer = MediaHTTPClient(f"http://127.0.0.1:{reopened.server_port}")
                peer.api("/api/login", {"name": "玩家乙", "password": PASSWORD})
                st_re, _, body_re = peer.get_bytes(att1["url"])
                self.assertEqual(st_re, 200)
                self.assertEqual(body_re, body)
            finally:
                reopened.shutdown()
                t.join(5)

    def test_legacy_bridge_gets_image_notice_without_mutating_modern_turn(self):
        from bridge.client import Memory, Server

        _, sid, lease = self.make_lobby_ai(self.pl1, "回顾", self.room_a)
        path = f"/api/rooms/{self.room_a}"
        avatar = self.pl1.upload("/api/me/avatar", make_png())[2]["avatar"]
        att = self.pl1.upload(path + "/attachments", make_png())[2]["attachment"]
        event_id = self.pl1.action(self.room_a, "chat.send", {
            "attachments": [att["id"]], "mentions": [sid],
        })["id"]
        legacy = self.bridge.api("/api/bridge/state", token=lease)
        self.assertIn("升级桥接", legacy["jobs"][0]["text"])
        self.assertNotIn(avatar, json.dumps(legacy))
        old_page = self.bridge.api(
            f"/api/bridge/events?through={legacy['cursor']}&after=0", token=lease
        )
        self.assertIn("升级桥接", old_page["events"][-1]["text"])
        modern = Server(self.base)
        self.addCleanup(modern.close)
        profile = Memory(Path(self.temp.name) / "upgraded")
        profile.root.mkdir()
        profile.sync(legacy["view"], legacy["cursor"])
        profile.mark_completed("already-replied")
        self.assertIsNone(profile.sync_cursor())
        current = modern.state(profile.sync_cursor(), lease=lease)
        profile.sync(current["view"], current["cursor"])
        self.assertTrue(profile.completed("already-replied"))
        self.assertNotIn("升级桥接", json.dumps(profile._load_snapshot(), ensure_ascii=False))
        self.assertEqual(profile.sync_cursor(), current["cursor"])
        self.assertNotIn(avatar, json.dumps(current))
        self.assertEqual(current["jobs"][0]["text"], "")
        self.assertEqual(current["jobs"][0]["event"]["attachments"][0]["id"], att["id"])
        self.assertEqual(current["view"]["events"][-1]["id"], event_id)
        self.assertEqual(current["view"]["events"][-1]["text"], "")
        self.assertEqual(self.pl1.api(path)["events"][-1]["avatar"], avatar)
        self.assertEqual(self.pl1.api(path)["events"][-1]["text"], "")

    def test_bridge_multimodal_attachment_auth_dm_isolation_and_fail_stage_media(self):
        _, ai_a_seat, ai_a_lease = self.make_lobby_ai(self.pl1, "助手甲", self.room_a)
        _, ai_b_seat, ai_b_lease = self.make_lobby_ai(self.pl1, "助手乙", self.room_b)

        # Upload staged attachment, verify Bridge cannot read staged attachment
        _, _, up_pub = self.pl1.upload(
            f"/api/rooms/{self.room_a}/attachments", make_png(32, 32), "image/png"
        )
        pub_att = up_pub["attachment"]
        self.expect_http(404, self.bridge.get_bytes, pub_att["url"], token=ai_a_lease)

        # Send pure-image message mentioning AI in IC -> wakes AI with event.attachments
        self.pl1.action(
            self.room_a,
            "chat.send",
            {
                "channel": "ic",
                "text": "",
                "attachments": [pub_att["id"]],
                "mentions": [ai_a_seat],
            },
        )
        st = self.bridge.api("/api/bridge/state", token=ai_a_lease)
        self.assertEqual(len(st["jobs"]), 1)
        job = st["jobs"][0]
        self.assertEqual(job["event"]["attachments"][0]["id"], pub_att["id"])
        # desktopBackground MUST NOT be projected to AI Bridge
        self.assertNotIn("desktopBackground", st["view"])

        # Authorized Bridge downloads original + thumb with ETag/304
        code, hdrs, raw = self.bridge.get_bytes(pub_att["url"], token=ai_a_lease)
        self.assertEqual(code, 200)
        self.assertTrue(raw.startswith(b"\x89PNG"))
        code304, _, _ = self.bridge.get_bytes(
            pub_att["url"], {"If-None-Match": hdrs["ETag"]}, token=ai_a_lease
        )
        self.assertEqual(code304, 304)

        # Cross-room Bridge gets 403
        self.expect_http(403, self.bridge.get_bytes, pub_att["url"], token=ai_b_lease)

        # Bridge can report media stage failure via bridge.fail
        fail_res = self.bridge.api(
            "/api/bridge/action",
            {
                "id": uid(),
                "op": "bridge.fail",
                "data": {"job": job["id"], "stage": "media", "reason": "多模态看图失败"},
            },
            token=ai_a_lease,
        )
        self.assertTrue(fail_res["released"])

        # Private DM image with thread.create (KP listen='off')
        self.kp.action(self.room_a, "room.settings", {"listen": "off"})
        _, _, up_dm = self.pl1.upload(
            f"/api/rooms/{self.room_a}/attachments", make_png(28, 28), "image/png"
        )
        dm_att = up_dm["attachment"]
        self.pl1.action(
            self.room_a,
            "thread.create",
            {
                "name": "机密私聊",
                "members": [self.pl2_seat],
                "text": "",
                "attachments": [dm_att["id"]],
            },
        )
        # DM members read 200; non-member AI and non-listening KP get 403
        self.assertEqual(self.pl1.get_bytes(dm_att["url"])[0], 200)
        self.assertEqual(self.pl2.get_bytes(dm_att["url"])[0], 200)
        self.expect_http(403, self.kp.get_bytes, dm_att["url"])
        self.expect_http(403, self.bridge.get_bytes, dm_att["url"], token=ai_a_lease)

        # Enabling listen='read' allows KP to view DM image, while AI still blocked
        self.kp.action(self.room_a, "room.settings", {"listen": "read"})
        self.assertEqual(self.kp.get_bytes(dm_att["url"])[0], 200)
        self.expect_http(403, self.bridge.get_bytes, dm_att["url"], token=ai_a_lease)

        # DM with AI included allows AI to read DM image
        _, _, up_ai_dm = self.pl1.upload(
            f"/api/rooms/{self.room_a}/attachments", make_png(24, 24), "image/png"
        )
        ai_dm_att = up_ai_dm["attachment"]
        self.pl1.action(
            self.room_a,
            "thread.create",
            {
                "name": "AI私聊",
                "members": [ai_a_seat],
                "attachments": [ai_dm_att["id"]],
            },
        )
        self.assertEqual(
            self.bridge.get_bytes(ai_dm_att["url"], token=ai_a_lease)[0], 200
        )
        self.expect_http(403, self.pl2.get_bytes, ai_dm_att["url"])

        # terminal/ rejects attachments
        _, _, up_term = self.pl1.upload(
            f"/api/rooms/{self.room_a}/attachments", make_png(16, 16), "image/png"
        )
        self.expect_http(
            400,
            self.pl1.action,
            self.room_a,
            "chat.send",
            {
                "channel": "terminal/" + ai_a_seat,
                "text": "check",
                "attachments": [up_term["attachment"]["id"]],
            },
        )

    def test_player_multi_ai_legacy_ai_avatars_and_immutable_event_snapshots(self):
        img_a1 = make_png(100, 100, (220, 40, 40, 255))
        img_a2 = make_png(100, 100, (40, 40, 220, 255))
        img_ai1 = make_png(90, 90, (40, 200, 80, 255))
        img_ai2 = make_png(90, 90, (200, 180, 40, 255))
        img_legacy = make_png(80, 80, (160, 40, 200, 255))

        # Unauthenticated avatar upload/fetch -> 401
        self.expect_http(401, self.anon.upload, "/api/me/avatar", img_a1)

        # Player 1 uploads avatar 1 -> /api/me, login, room seats reflect it
        _, _, av1_res = self.pl1.upload("/api/me/avatar", img_a1)
        url1 = av1_res["avatar"]
        self.assertEqual(av1_res["user"]["avatar"], url1)
        self.assertEqual(self.pl1.api("/api/me")["user"]["avatar"], url1)

        # Login also returns avatar
        relog = MediaHTTPClient(self.base)
        login_res = relog.api("/api/login", {"name": "玩家甲", "password": PASSWORD})
        self.assertEqual(login_res["user"]["avatar"], url1)

        # M1 with avatar 1
        m1 = self.pl1.action(self.room_a, "chat.send", {"channel": "ic", "text": "消息1"})["id"]
        # Replace avatar -> avatar 2, send M2
        _, _, av2_res = self.pl1.upload("/api/me/avatar", img_a2)
        url2 = av2_res["avatar"]
        self.assertNotEqual(url1, url2)
        m2 = self.pl1.action(self.room_a, "chat.send", {"channel": "ic", "text": "消息2"})["id"]
        # Reset to default, send M3
        reset_res = self.pl1.api("/api/me/avatar/delete", {})
        self.assertIsNone(reset_res["avatar"])
        self.assertIsNone(reset_res["user"]["avatar"])
        m3 = self.pl1.action(self.room_a, "chat.send", {"channel": "ic", "text": "消息3"})["id"]

        # Historical snapshots are immutable and avatars never enter event.attachments
        view = self.pl2.api(f"/api/rooms/{self.room_a}")
        by_id = {e["id"]: e for e in view["events"]}
        self.assertEqual(by_id[m1]["avatar"], url1)
        self.assertEqual(by_id[m2]["avatar"], url2)
        self.assertIsNone(by_id[m3]["avatar"])
        for mid in (m1, m2, m3):
            self.assertNotIn("attachments", by_id[mid])

        # Room peer can read both historical avatars (with ETag/304), outsider gets 404
        st1, h1, _ = self.pl2.get_bytes(url1)
        self.assertEqual(st1, 200)
        self.assertEqual(self.pl2.get_bytes(url1, {"If-None-Match": h1["ETag"]})[0], 304)
        self.assertEqual(self.pl2.get_bytes(url2)[0], 200)
        self.expect_http(404, self.outsider.get_bytes, url1)
        self.expect_http(404, self.outsider.get_bytes, url2)

        # Two Lobby AIs under same owner have completely independent avatars
        ai1_id, ai1_seat, ai1_lease = self.make_lobby_ai(self.pl1, "侦探一号", self.room_a)
        ai2_id, ai2_seat, ai2_lease = self.make_lobby_ai(self.pl1, "学者二号", self.room_a)
        _, _, a1_res = self.pl1.upload(f"/api/agents/{ai1_id}/avatar", img_ai1)
        _, _, a2_res = self.pl1.upload(f"/api/agents/{ai2_id}/avatar", img_ai2)
        self.assertNotEqual(a1_res["avatar"], a2_res["avatar"])
        # Non-owner cannot change or delete another user's AI avatar -> 404
        self.expect_http(404, self.pl2.upload, f"/api/agents/{ai1_id}/avatar", img_ai1)
        self.expect_http(404, self.pl2.api, f"/api/agents/{ai1_id}/avatar/delete", {})
        # Bridge lease cannot fetch /api/avatars/<id> -> 401
        self.expect_http(401, self.bridge.get_bytes, a1_res["avatar"], token=ai1_lease)

        # Room seats show distinct avatars for both AIs
        seats_by_id = {s["id"]: s for s in self.pl2.api(f"/api/rooms/{self.room_a}")["seats"]}
        self.assertEqual(seats_by_id[ai1_seat]["avatar"], a1_res["avatar"])
        self.assertEqual(seats_by_id[ai2_seat]["avatar"], a2_res["avatar"])
        self.assertEqual(self.pl2.get_bytes(a1_res["avatar"])[0], 200)
        self.assertEqual(self.pl2.get_bytes(a2_res["avatar"])[0], 200)
        self.expect_http(404, self.outsider.get_bytes, a1_res["avatar"])

        # Resetting AI 1 does not affect AI 2
        self.pl1.api(f"/api/agents/{ai1_id}/avatar/delete", {})
        agents = {a["id"]: a for a in self.pl1.api("/api/agents")["agents"]}
        self.assertIsNone(agents[ai1_id]["avatar"])
        self.assertEqual(agents[ai2_id]["avatar"], a2_res["avatar"])

        # Lobby-bound AI rejects legacy seat avatar route
        self.expect_http(
            403,
            self.pl1.upload,
            f"/api/rooms/{self.room_a}/seats/{ai2_seat}/avatar",
            img_legacy,
        )

        # Legacy AI seat avatar works for manager, blocked for non-manager
        legacy_sid = self.pl1.action(self.room_a, "seat.add", {"name": "旧式AI"})["seat"]
        self.expect_http(
            403,
            self.pl2.upload,
            f"/api/rooms/{self.room_a}/seats/{legacy_sid}/avatar",
            img_legacy,
        )
        _, _, leg_res = self.pl1.upload(
            f"/api/rooms/{self.room_a}/seats/{legacy_sid}/avatar", img_legacy
        )
        self.assertEqual(leg_res["seat"], legacy_sid)
        self.assertEqual(self.pl2.get_bytes(leg_res["avatar"])[0], 200)
        self.pl1.api(f"/api/rooms/{self.room_a}/seats/{legacy_sid}/avatar/delete", {})
        seats_after = {s["id"]: s for s in self.pl2.api(f"/api/rooms/{self.room_a}")["seats"]}
        self.assertIsNone(seats_after[legacy_sid]["avatar"])

    def test_npc_avatars_host_portrayal_switching_hidden_secrecy_and_hot_path(self):
        kp_av = self.kp.upload("/api/me/avatar", make_png(60, 60, (10, 10, 10, 255)))[2]["avatar"]
        npc_a_img = make_png(64, 64, (200, 100, 50, 255))
        npc_a_img2 = make_png(64, 64, (50, 200, 100, 255))
        npc_b_img = make_png(64, 64, (120, 40, 180, 255))

        # Regular player cannot manage NPCs or speak as NPC
        self.expect_http(403, self.pl1.action, self.room_a, "npc.save", {"name": "窃贼"})
        self.assertEqual(self.pl1.api(f"/api/rooms/{self.room_a}")["npcIdentities"], [])

        # KP creates standalone NPC A and sets its avatar (unexposed until spoken!)
        npc_a = self.kp.action(self.room_a, "npc.save", {"name": "老管家"})["npc"]
        _, _, npc_a_av = self.kp.upload(
            f"/api/rooms/{self.room_a}/npcs/{npc_a['id']}/avatar", npc_a_img
        )
        self.assertEqual(self.kp.get_bytes(npc_a_av["avatar"])[0], 200)
        self.expect_http(404, self.pl1.get_bytes, npc_a_av["avatar"])
        self.expect_http(403, self.pl1.upload, f"/api/rooms/{self.room_a}/npcs/{npc_a['id']}/avatar", npc_a_img)

        # KP creates hidden NPC card B and sets its avatar via /cards/<id>/avatar
        self.kp.action(self.room_a, "game.card_create", {"id": "npc-boss", "name": "神秘幕后人", "npc": True})
        _, _, npc_b_av = self.kp.upload(
            f"/api/rooms/{self.room_a}/cards/npc-boss/avatar", npc_b_img
        )
        # Hidden NPC card + avatar are invisible to regular players
        self.assertEqual(self.kp.get_bytes(npc_b_av["avatar"])[0], 200)
        self.expect_http(404, self.pl1.get_bytes, npc_b_av["avatar"])
        self.expect_http(404, self.pl2.get_bytes, npc_b_av["avatar"])
        pl1_cards = self.pl1.api(f"/api/rooms/{self.room_a}")["game"]["cards"]
        self.assertFalse(any(c["id"] == "npc-boss" for c in pl1_cards))

        # KP speaks as hidden NPC B in a private DM with PL1 ONLY:
        # PL1 can now load NPC B's avatar, while PL2 (not in DM) STILL gets 404!
        dm_ch = self.kp.action(
            self.room_a, "thread.create", {"name": "密会", "members": [self.pl1_seat]}
        )["channel"]
        self.kp.action(
            self.room_a,
            "chat.send",
            {"channel": dm_ch, "text": "嘘，别告诉别人。", "asNpc": "card:npc-boss"},
        )
        self.assertEqual(self.pl1.get_bytes(npc_b_av["avatar"])[0], 200)
        self.expect_http(404, self.pl2.get_bytes, npc_b_av["avatar"])

        # KP switches portrayal in IC: Host -> NPC A -> NPC B -> Host
        m_host1 = self.kp.action(self.room_a, "chat.send", {"channel": "ic", "text": "旁白开始"})["id"]
        m_npc_a = self.kp.action(
            self.room_a, "chat.send", {"channel": "ic", "text": "欢迎光临", "asNpc": npc_a["id"]}
        )["id"]
        m_npc_b = self.kp.action(
            self.room_a, "chat.send", {"channel": "ic", "text": "现身了", "asNpc": "card:npc-boss"}
        )["id"]
        m_host2 = self.kp.action(self.room_a, "chat.send", {"channel": "ic", "text": "请过侦查"})["id"]

        # PL1 cannot spoof asNpc
        self.expect_http(
            403,
            self.pl1.action,
            self.room_a,
            "chat.send",
            {"channel": "ic", "text": "冒充", "asNpc": npc_a["id"]},
        )

        # After speaking in IC, both NPC A and NPC B avatars are exposed to all room members
        self.assertEqual(self.pl2.get_bytes(npc_a_av["avatar"])[0], 200)
        self.assertEqual(self.pl2.get_bytes(npc_b_av["avatar"])[0], 200)
        self.expect_http(404, self.outsider.get_bytes, npc_a_av["avatar"])

        # Change NPC A's avatar and delete NPC A -> M_npc_a snapshot remains immutable!
        self.kp.upload(f"/api/rooms/{self.room_a}/npcs/{npc_a['id']}/avatar", npc_a_img2)
        self.kp.action(self.room_a, "npc.delete", {"id": npc_a["id"]})

        view = self.pl1.api(f"/api/rooms/{self.room_a}")
        by_id = {e["id"]: e for e in view["events"]}
        self.assertEqual((by_id[m_host1]["portrayal"], by_id[m_host1]["avatar"]), ("host", kp_av))
        self.assertEqual(
            (by_id[m_npc_a]["portrayal"], by_id[m_npc_a]["identity"], by_id[m_npc_a]["avatar"]),
            ("npc", "老管家", npc_a_av["avatar"]),
        )
        self.assertEqual(
            (by_id[m_npc_b]["portrayal"], by_id[m_npc_b]["identity"], by_id[m_npc_b]["avatar"]),
            ("npc", "神秘幕后人", npc_b_av["avatar"]),
        )
        self.assertEqual((by_id[m_host2]["portrayal"], by_id[m_host2]["avatar"]), ("host", kp_av))
        # Host seat role remains KP throughout
        kp_seat_view = next(s for s in view["seats"] if s["id"] == self.kp_seat)
        self.assertEqual(kp_seat_view["role"], "kp")

        # Verify card_visibility public=True exposes an unspoken hidden NPC card avatar
        self.kp.action(self.room_a, "game.card_create", {"id": "npc-hidden2", "name": "黑衣人", "npc": True})
        _, _, hid2_av = self.kp.upload(
            f"/api/rooms/{self.room_a}/cards/npc-hidden2/avatar", make_png(48, 48)
        )
        self.expect_http(404, self.pl2.get_bytes, hid2_av["avatar"])
        self.kp.action(self.room_a, "game.card_visibility", {"card": "npc-hidden2", "public": True})
        self.assertEqual(self.pl2.get_bytes(hid2_av["avatar"])[0], 200)

        # Verify hot-path invariant: chat.send with asNpc touches ZERO room_sections
        with self.server.app.db.transaction(True) as con:
            sql_log = []
            con._connection.set_trace_callback(sql_log.append)
            try:
                state = load_room(con, self.room_a)
                self.server.app.action(
                    con,
                    state,
                    state["seats"][self.kp_seat],
                    {
                        "id": uid(),
                        "op": "chat.send",
                        "data": {"channel": "ic", "text": "热路径核查", "asNpc": "card:npc-hidden2"},
                    },
                )
            finally:
                con._connection.set_trace_callback(None)
        self.assertFalse(any("room_sections" in s.lower() for s in sql_log))
        event_writes = [
            s.lower().strip()
            for s in sql_log
            if s.lower().strip().startswith(("insert into events", "update events"))
        ]
        self.assertEqual(len(event_writes), 1)

    def test_per_campaign_backgrounds_precedence_privacy_and_map_isolation(self):
        bg_personal_a = make_png(120, 80, (30, 50, 90, 255))
        bg_room_a = make_png(120, 80, (90, 50, 30, 255))
        bg_room_b = make_png(120, 80, (30, 90, 50, 255))
        map_img = make_png(64, 64, (200, 200, 200, 255))

        # Create a scene map with fog to confirm background changes never affect scenes/fog
        scene_id = self.kp.action(
            self.room_a,
            "scene.create",
            {
                "kind": "map",
                "name": "雾港码头",
                "image": base64.b64encode(map_img).decode("ascii"),
            },
        )["id"]
        self.kp.action(self.room_a, "scene.settings", {"scene": scene_id, "fog": True})
        map_before = self.pl1.get_bytes(f"/api/rooms/{self.room_a}/maps/{scene_id}")[2]

        # Initial state: default, KP canManageShared=True, PL canManageShared=False
        kp_bg0 = self.kp.api(f"/api/rooms/{self.room_a}")["desktopBackground"]
        pl1_bg0 = self.pl1.api(f"/api/rooms/{self.room_a}")["desktopBackground"]
        self.assertTrue(kp_bg0["canManageShared"])
        self.assertFalse(pl1_bg0["canManageShared"])
        self.assertEqual(pl1_bg0["effective"], {"url": None, "source": "default", "assetId": None})

        # PL cannot upload or reset room-shared background -> 403
        self.expect_http(
            403,
            self.pl1.upload,
            f"/api/rooms/{self.room_a}/background",
            bg_room_a,
            "image/png",
            {"X-Background-Scope": "room"},
        )
        self.expect_http(
            403,
            self.pl1.api,
            f"/api/rooms/{self.room_a}/background/reset",
            {"scope": "room"},
        )

        # PL sets personal background in Room A -> Room A personal, Room B stays default, KP unaffected
        _, _, pl1_set = self.pl1.upload(
            f"/api/rooms/{self.room_a}/background",
            bg_personal_a,
            "image/png",
            {"X-Background-Scope": "personal"},
        )
        p_url = pl1_set["desktopBackground"]["effective"]["url"]
        self.assertEqual(pl1_set["desktopBackground"]["effective"]["source"], "personal")
        self.assertEqual(pl1_set["desktopBackground"]["personal"]["mode"], "custom")
        self.assertEqual(
            self.pl1.api(f"/api/rooms/{self.room_b}")["desktopBackground"]["effective"]["source"],
            "default",
        )
        self.assertEqual(
            self.kp.api(f"/api/rooms/{self.room_a}")["desktopBackground"]["effective"]["source"],
            "default",
        )

        # Privacy: PL1 can fetch own personal background (200 + ETag/304);
        # same-room KP gets 404; outsider gets 403; unauth/Bridge gets 401!
        st_p, h_p, _ = self.pl1.get_bytes(p_url)
        self.assertEqual(st_p, 200)
        self.assertEqual(self.pl1.get_bytes(p_url, {"If-None-Match": h_p["ETag"]})[0], 304)
        self.expect_http(404, self.kp.get_bytes, p_url)
        self.expect_http(404, self.pl2.get_bytes, p_url)
        self.expect_http(403, self.outsider.get_bytes, p_url)
        self.expect_http(401, self.anon.get_bytes, p_url)
        _, _, ai_lease = self.make_lobby_ai(self.pl1, "背景隔离AI", self.room_a)
        self.expect_http(401, self.bridge.get_bytes, p_url, token=ai_lease)

        # KP sets shared background in Room A -> bumps revision, KP & PL2 see 'room', PL1 keeps 'personal'
        rev_before = self.kp.api(f"/api/rooms/{self.room_a}")["revision"]
        _, _, room_set = self.kp.upload(
            f"/api/rooms/{self.room_a}/background",
            bg_room_a,
            "image/png",
            {"X-Background-Scope": "room"},
        )
        rev_after = self.kp.api(f"/api/rooms/{self.room_a}")["revision"]
        self.assertGreater(rev_after, rev_before)
        shared_url = room_set["desktopBackground"]["shared"]["url"]
        self.assertEqual(room_set["desktopBackground"]["effective"]["source"], "room")
        self.assertEqual(self.pl2.get_bytes(shared_url)[0], 200)
        self.assertEqual(
            self.pl1.api(f"/api/rooms/{self.room_a}")["desktopBackground"]["effective"]["source"],
            "personal",
        )
        self.assertEqual(
            self.pl1.api(f"/api/rooms/{self.room_a}")["desktopBackground"]["shared"]["url"],
            shared_url,
        )

        # PL1 sets mode='none' -> forces default even though Room A has shared background
        none_res = self.pl1.api(
            f"/api/rooms/{self.room_a}/background/reset",
            {"scope": "personal", "mode": "none"},
        )
        self.assertEqual(
            none_res["desktopBackground"]["effective"],
            {"url": None, "source": "default", "assetId": None},
        )
        self.assertEqual(none_res["desktopBackground"]["personal"]["mode"], "none")
        # Old personal asset deleted immediately
        self.expect_http(404, self.pl1.get_bytes, p_url)

        # PL1 sets mode='inherit' -> falls back to Room A shared background
        inh_res = self.pl1.api(
            f"/api/rooms/{self.room_a}/background/reset",
            {"scope": "personal", "mode": "inherit"},
        )
        self.assertEqual(inh_res["desktopBackground"]["effective"]["source"], "room")
        self.assertEqual(inh_res["desktopBackground"]["effective"]["url"], shared_url)

        # Room B sets its own shared background -> independent from Room A
        self.kp.upload(
            f"/api/rooms/{self.room_b}/background",
            bg_room_b,
            "image/png",
            {"X-Background-Scope": "room"},
        )
        self.assertNotEqual(
            self.pl1.api(f"/api/rooms/{self.room_b}")["desktopBackground"]["effective"]["url"],
            shared_url,
        )

        # KP resets Room A shared background -> falls back to default for everyone in Room A
        self.kp.api(f"/api/rooms/{self.room_a}/background/reset", {"scope": "room"})
        self.assertEqual(
            self.pl1.api(f"/api/rooms/{self.room_a}")["desktopBackground"]["effective"]["source"],
            "default",
        )
        self.expect_http(404, self.pl1.get_bytes, shared_url)

        # Scene map image and fog remain 100% untouched
        map_after = self.pl1.get_bytes(f"/api/rooms/{self.room_a}/maps/{scene_id}")[2]
        self.assertEqual(map_after, map_before)
        scene_view = self.pl1.api(f"/api/rooms/{self.room_a}")["scenes"]["items"][0]
        self.assertTrue(scene_view["fog"])

    def test_audit_hardening_text_injection_combat_reveal_legacy_claim_orphan_gc_proxy_and_csrf(self):
        # 1. [P0-1] Chat text injection MUST NOT unlock hidden NPC avatar
        self.kp.action(
            self.room_a,
            "game.card_create",
            {"id": "npc-secret-inject", "name": "秘密暗影", "npc": True},
        )
        _, _, secret_av = self.kp.upload(
            f"/api/rooms/{self.room_a}/cards/npc-secret-inject/avatar",
            make_png(48, 48, (90, 10, 90, 255)),
        )
        self.expect_http(404, self.pl1.get_bytes, secret_av["avatar"])
        # Player attempts to inject the avatar URL and JSON snippet in IC chat text
        self.pl1.action(
            self.room_a,
            "chat.send",
            {
                "channel": "ic",
                "text": f'试图注入 "{secret_av["avatar"]}" 与 {{"avatar":"{secret_av["avatar"]}"}}',
            },
        )
        self.expect_http(404, self.pl1.get_bytes, secret_av["avatar"])

        # 2. [P1-8] Non-public NPC card revealed via non-hidden combat unit -> 200; hidden unit -> still 404
        self.kp.action(
            self.room_a,
            "game.card_create",
            {"id": "npc-combat-hid", "name": "伏兵甲", "npc": True},
        )
        _, _, hid_combat_av = self.kp.upload(
            f"/api/rooms/{self.room_a}/cards/npc-combat-hid/avatar",
            make_png(48, 48, (120, 30, 30, 255)),
        )
        self.kp.action(
            self.room_a,
            "game.unit",
            {"id": "u-hid", "name": "伏兵甲", "card": "npc-combat-hid", "score": 12, "hidden": True},
        )
        # Hidden unit keeps NPC card hidden -> 404 for player
        self.expect_http(404, self.pl1.get_bytes, hid_combat_av["avatar"])
        # Revealing unit (hidden=False) exposes card in game.project() AND allows avatar GET 200
        self.kp.action(
            self.room_a,
            "game.unit",
            {"id": "u-hid", "hidden": False},
        )
        self.assertEqual(self.pl1.get_bytes(hid_combat_av["avatar"])[0], 200)

        # Also test game.unit_batch revealing another non-public NPC card
        self.kp.action(
            self.room_a,
            "game.card_create",
            {"id": "npc-batch", "name": "增援乙", "npc": True},
        )
        _, _, batch_av = self.kp.upload(
            f"/api/rooms/{self.room_a}/cards/npc-batch/avatar",
            make_png(48, 48, (30, 120, 30, 255)),
        )
        self.expect_http(404, self.pl1.get_bytes, batch_av["avatar"])
        self.kp.action(
            self.room_a,
            "game.unit_batch",
            {"units": [{"id": "u-batch", "name": "增援乙", "card": "npc-batch", "score": 8, "hidden": False}]},
        )
        self.assertEqual(self.pl1.get_bytes(batch_av["avatar"])[0], 200)

        # 3. [P2-14c] Combat proxy without linked card MUST reject asNpc="card:None"
        self.kp.action(self.room_a, "game.mode", {"mode": "combat"})
        self.kp.action(
            self.room_a,
            "game.unit",
            {"id": "u-nocard", "name": "无卡守卫", "score": 30, "hidden": False},
        )
        self.kp.action(self.room_a, "game.focus", {"id": "u-nocard"})
        self.kp.action(self.room_a, "game.proxy", {"id": "u-nocard"})
        self.expect_http(
            403,
            self.kp.action,
            self.room_a,
            "chat.send",
            {"channel": "ic", "text": "绕过尝试", "asNpc": "card:None"},
        )
        # Valid proxy name still succeeds
        self.kp.action(
            self.room_a,
            "chat.send",
            {"channel": "ic", "text": "站住！", "as": "无卡守卫"},
        )
        self.kp.action(self.room_a, "game.mode", {"mode": "free"})

        # 4. [P2-12] Claiming a legacy AI seat preserves its avatar on agent_accounts
        legacy_sid = self.pl1.action(self.room_a, "seat.add", {"name": "可认领旧AI"})["seat"]
        _, _, leg_av = self.pl1.upload(
            f"/api/rooms/{self.room_a}/seats/{legacy_sid}/avatar",
            make_png(64, 64, (20, 160, 180, 255)),
        )
        claimed = self.pl1.api(
            "/api/agents",
            {"legacyRoom": self.room_a, "legacySeat": legacy_sid, "requestId": uid()},
        )
        self.assertEqual(claimed["avatarId"], leg_av["avatarId"])
        self.assertEqual(claimed["avatar"], leg_av["avatar"])
        # Room projection keeps showing the preserved avatar
        seats_after_claim = {
            s["id"]: s for s in self.pl2.api(f"/api/rooms/{self.room_a}")["seats"]
        }
        self.assertEqual(seats_after_claim[legacy_sid]["avatar"], leg_av["avatar"])
        self.assertEqual(self.pl2.get_bytes(leg_av["avatar"])[0], 200)

        # 5. [P2-14b] Replacing/clearing avatars prunes unreferenced orphans while keeping spoken snapshots
        _, _, u_av_unused = self.pl2.upload("/api/me/avatar", make_png(48, 48, (11, 22, 33, 255)))
        _, _, u_av_spoken = self.pl2.upload("/api/me/avatar", make_png(48, 48, (44, 55, 66, 255)))
        # u_av_unused was never used in any event -> pruned immediately on replacement!
        with self.server.app.db.transaction() as con:
            self.assertIsNone(
                con.execute(
                    "SELECT 1 FROM avatar_assets WHERE id=?", (u_av_unused["avatarId"],)
                ).fetchone()
            )
            self.assertIsNotNone(
                con.execute(
                    "SELECT 1 FROM avatar_assets WHERE id=?", (u_av_spoken["avatarId"],)
                ).fetchone()
            )
        # Now PL2 speaks with u_av_spoken, then resets avatar -> u_av_spoken MUST survive!
        self.pl2.action(self.room_a, "chat.send", {"channel": "ic", "text": "留存历史头像"})
        self.pl2.api("/api/me/avatar/delete", {})
        with self.server.app.db.transaction() as con:
            self.assertIsNotNone(
                con.execute(
                    "SELECT 1 FROM avatar_assets WHERE id=?", (u_av_spoken["avatarId"],)
                ).fetchone()
            )
        self.assertEqual(self.pl1.get_bytes(u_av_spoken["avatar"])[0], 200)

        # Same orphan GC for unspoken NPC avatar on replace & delete
        npc_tmp = self.kp.action(self.room_a, "npc.save", {"name": "临时路人"})["npc"]
        _, _, npc_unused1 = self.kp.upload(
            f"/api/rooms/{self.room_a}/npcs/{npc_tmp['id']}/avatar",
            make_png(48, 48, (77, 88, 99, 255)),
        )
        _, _, npc_unused2 = self.kp.upload(
            f"/api/rooms/{self.room_a}/npcs/{npc_tmp['id']}/avatar",
            make_png(48, 48, (99, 88, 77, 255)),
        )
        self.kp.action(self.room_a, "npc.delete", {"id": npc_tmp["id"]})
        with self.server.app.db.transaction() as con:
            for orphan_id in (npc_unused1["avatarId"], npc_unused2["avatarId"]):
                self.assertIsNone(
                    con.execute("SELECT 1 FROM avatar_assets WHERE id=?", (orphan_id,)).fetchone()
                )

        # 6. Upload CSRF / Content-Type hardening across all upload endpoints
        tiny = make_png(16, 16)
        npc_csrf = self.kp.action(self.room_a, "npc.save", {"name": "CSRF测试NPC"})["npc"]
        upload_paths = [
            (self.pl1, "/api/me/avatar"),
            (self.pl1, f"/api/agents/{claimed['id']}/avatar"),
            (self.pl1, f"/api/rooms/{self.room_a}/attachments"),
            (self.pl1, f"/api/rooms/{self.room_a}/background"),
            (self.kp, f"/api/rooms/{self.room_a}/npcs/{npc_csrf['id']}/avatar"),
        ]
        for client, path in upload_paths:
            self.expect_http(400, client.upload, path, tiny, "text/plain")
            self.expect_http(
                400,
                client.upload,
                path,
                tiny,
                "multipart/form-data; boundary=----boundary",
            )
            self.expect_http(
                403,
                client.upload,
                path,
                tiny,
                "image/png",
                {"Origin": "https://evil.example"},
            )


if __name__ == "__main__":
    unittest.main()
