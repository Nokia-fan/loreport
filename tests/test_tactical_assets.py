"""Black-box checks for room-scoped tactical artwork."""

import io
import json
import tempfile
import threading
import unittest
from contextlib import contextmanager
from pathlib import Path
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.parse import quote
from urllib.request import Request

from PIL import Image

import test_room
import media
from server import make_server
from storage import load_room


def picture(fmt="PNG", animated=False):
    output = io.BytesIO()
    image = Image.new("RGB", (96, 96), "white")
    options = dict(save_all=True, append_images=[Image.new("RGB", image.size)]) if animated else {}
    image.save(output, fmt, **options)
    return output.getvalue()


class TacticalAssetTests(unittest.TestCase):
    setUp = test_room.LiveRoom.setUp

    @contextmanager
    def rejected(self):
        with self.assertRaises(HTTPError) as caught:
            yield
        # Player.api already closes the response; direct upload requests do not.
        caught.exception.close()
        self.assertIn(caught.exception.code, (400, 403, 404, 409, 413, 415, 422))

    def upload(self, user, kind="token", body=None, name="白塔", fmt="PNG", room=None):
        url = f"{user.base}/api/rooms/{room or self.room}/tactical-assets?kind={kind}"
        request = Request(url, picture(fmt) if body is None else body, {
            "Content-Type": "image/" + fmt.lower(), "X-Filename": quote(name),
        })
        with user.client.open(request, timeout=5) as response:
            asset = json.load(response)
        self.assertEqual((asset["kind"], asset["name"]), (kind, name))
        self.assertRegex(asset["id"], r"^room:[0-9a-f]{24}$")
        return asset["id"]

    def raw(self, key, room=None):
        return f"/api/rooms/{room or self.room}/tactical-assets/{key[5:]}"

    def read_image(self, user, path):
        with user.client.open(user.base + path, timeout=5) as response:
            self.assertRegex(response.headers.get("Cache-Control", ""), "no-store|private.*no-cache")
            return Image.open(io.BytesIO(response.read())).convert("RGB")

    def catalog(self, user):
        items = self.view(user).get("tacticalAssets", [])
        self.assertNotIn("base64", json.dumps(items))
        return {item["id"] for item in items}

    def create(self, room=None, **fields):
        data = dict(version=1, name="灯塔", rows=["...."] * 4, activate=True, fog=False)
        return self.kp.action(room or self.room, "scene.tactical", {**data, **fields})["id"]

    def test_private_catalog_and_live_role_changes(self):
        key = self.upload(self.pl)
        self.assertEqual(self.catalog(self.pl), {key})
        self.assertEqual(self.catalog(self.kp), {key})
        self.assertEqual(self.catalog(self.other), set())
        path = self.raw(key)
        self.read_image(self.pl, path)
        with self.rejected():
            self.other.api(path)
        with self.rejected():
            self.other.api(path + "/delete", {})

        seat = self.view(self.other)["me"]["id"]

        def role(value, permissions):
            self.kp.action(self.room, "seat.update", dict(seat=seat, role=value, permissions=permissions))

        role("assistant", ["map"])
        self.read_image(self.other, path)
        self.assertIn(key, self.catalog(self.other))
        role("assistant", [])
        with self.rejected():
            self.other.api(path)
        own = self.upload(self.other, fmt="JPEG")
        self.assertEqual(self.catalog(self.other), {own})
        role("observer", [])
        with self.rejected():
            self.upload(self.other)
        self.pl.api(path + "/delete", {})
        with self.rejected():
            self.pl.api(path)
        self.kp.api(self.raw(own) + "/delete", {})
        self.assertFalse(self.catalog(self.kp))

    def test_room_boundary_and_unknown_ids(self):
        second = self.kp.api("/api/rooms", {"name": "别馆"})["id"]
        key = self.upload(self.kp, "background")
        private = self.upload(self.kp, "token", room=second)
        for user, path in [(self.kp, self.raw(key, second)), (self.pl, self.raw(private, second)),
                           (self.kp, self.raw("room:" + "0" * 24))]:
            with self.subTest(path=path), self.rejected():
                user.api(path)
        with self.rejected():
            self.create(second, theme=key)
        with self.rejected():
            self.kp.api(self.raw(key, second) + "/delete", {})
        self.read_image(self.kp, self.raw(key))

    def test_fog_masks_pixels_and_rechecks_used_art(self):
        bg = self.upload(self.kp, "background")
        tile = self.upload(self.kp, "terrain", fmt="WEBP")
        token = self.upload(self.kp)
        sid = self.create(theme=bg, fog=True, rows=["...X"] * 4,
                          legend={"X": dict(kind="cover", name="暗门", art=tile)},
                          tokens=[dict(at="A1", name="暗哨", art=token, visibility=[])])
        path = self.path + "/tactical-backgrounds/" + sid
        self.kp.action(self.room, "scene.fog", dict(scene=sid, mode="reveal", x=0, y=0, w=250, h=250))
        view = json.dumps(self.view(self.pl))
        for key in (token, tile):
            self.assertNotIn(key, view)
        for key in (token, tile, bg):
            with self.rejected():
                self.pl.api(self.raw(key))
            with self.rejected():
                self.kp.api(self.raw(key) + "/delete", {})
        self.read_image(self.kp, self.raw(bg))
        # Isometric plane. A1 is the top vertex and D4 the bottom, not screen corners.
        pixels = self.read_image(self.pl, path)
        self.assertGreater(min(pixels.getpixel((282, 148))), 225)
        self.assertLess(max(pixels.getpixel((282, 340))), 50)
        self.assertLess(max(pixels.getpixel((0, 0))), 50)
        actor = self.view(self.kp)["scenes"]["items"][0]["tokens"][0]["id"]
        self.kp.action(self.room, "scene.token", dict(scene=sid, id=actor, visibility="all"))
        self.kp.action(self.room, "scene.settings", dict(scene=sid, fog=False))
        for key in (token, tile):
            self.read_image(self.pl, self.raw(key))
        self.kp.action(self.room, "scene.settings", dict(scene=sid, visibility=[]))
        for url in (path, self.raw(token), self.raw(tile)):
            with self.rejected():
                self.pl.api(url)

    def test_typed_edits_and_map_permissions(self):
        art = self.upload(self.pl)
        sid = self.create(theme="hall", tokens=[dict(at="B2", name="学生", art="civilian")])
        actor = self.view(self.kp)["scenes"]["items"][0]["tokens"][0]["id"]
        for user, op, extra in [
            (self.pl, "scene.token", dict(id=actor, art=art)),
            (self.pl, "scene.settings", dict(theme="street")),
            (self.kp, "scene.settings", dict(theme=art)),
            (self.kp, "scene.token", dict(id=actor, art="desk")),
            (self.kp, "scene.settings", dict(terrain=dict(at="A1", name="桌", kind="cover", art=art))),
        ]:
            with self.subTest(op=op, extra=extra), self.rejected():
                user.action(self.room, op, dict(scene=sid, **extra))
        self.kp.action(self.room, "scene.token", dict(scene=sid, id=actor, art=art))
        self.read_image(self.other, self.raw(art))
        with self.rejected():
            self.pl.api(self.raw(art) + "/delete", {})
        self.kp.action(self.room, "scene.token", dict(scene=sid, id=actor, art="nurse"))
        with self.rejected():
            self.other.api(self.raw(art))
        tile = self.upload(self.pl, "terrain")
        desk = dict(at="A1", name="桌", kind="cover", art=tile)
        self.kp.action(self.room, "scene.settings", dict(scene=sid, theme="street", terrain=desk))
        board = self.view(self.other)["scenes"]["items"][0]["tactical"]
        self.assertEqual(board["theme"], "street")
        self.assertEqual(board["legend"][board["rows"][0][0]]["art"], tile)
        self.read_image(self.other, self.raw(tile))

    def test_rejects_foreign_token_and_terrain_in_every_write_path(self):
        second = self.kp.api("/api/rooms", {"name": "异地"})["id"]
        foreign = {kind: self.upload(self.kp, kind, room=second) for kind in ("token", "terrain", "background")}
        sid = self.create(tokens=[dict(name="路人", at="B3", art="civilian")])
        before = self.view(self.kp)["scenes"]
        actor = before["items"][0]["tokens"][0]["id"]
        tile = dict(kind="hazard", name="漏电", art=foreign["terrain"])
        for op, changes in [
            ("scene.tactical", dict(rows=["..", ".."], tokens=[dict(at="A1", name="人", art=foreign["token"])])),
            ("scene.tactical", dict(rows=["A.", ".."], legend={"A": tile})),
            ("scene.settings", dict(scene=sid, theme=foreign["background"])),
            ("scene.settings", dict(scene=sid, terrain=dict(at="A1", **tile))),
            ("scene.token", dict(scene=sid, id=actor, art=foreign["token"])),
        ]:
            if op == "scene.tactical":
                changes.update(name="测试", version=1)
            with self.subTest(op=op, keys=list(changes)), self.rejected():
                self.kp.action(self.room, op, changes)
            self.assertEqual(self.view(self.kp)["scenes"], before)
        self.assertFalse(self.catalog(self.kp))

    def test_background_respects_alpha_and_custom_void_cells(self):
        out = io.BytesIO()
        image = Image.new("RGBA", (564, 452), (255, 255, 255, 255))
        image.paste((255, 0, 0, 0), (254, 116, 310, 180))
        image.save(out, format="PNG")
        bg = self.upload(self.kp, kind="background", body=out.getvalue())
        sid = self.create(theme=bg, fog=True, rows=[".V..", "-...", "....", "...."],
                          legend={"V": dict(name="缺口", kind="void")})
        self.kp.action(self.room, "scene.fog", dict(scene=sid, mode="reveal", x=0, y=0, w=1000, h=1000))
        pixels = self.read_image(self.pl, self.path + "/tactical-backgrounds/" + sid)
        self.assertEqual(pixels.getpixel((282, 148)), (13, 23, 30))
        self.assertEqual(pixels.getpixel((346, 180)), pixels.getpixel((218, 180)))
        self.assertLess(max(pixels.getpixel((346, 180))), 50)
        self.assertGreater(min(pixels.getpixel((282, 212))), 230)

    def test_clear_last_tile_and_reuse_legend_slot(self):
        key = self.upload(self.pl, "terrain")
        legend = {c: dict(name=c, kind="floor") for c in "ABCDEFGH"}
        legend["A"].update(name="碎石", art=key)
        sid = self.create(rows=["ABCD", "EFGH", "A..."], legend=legend)
        def update(**data):
            self.kp.action(self.room, "scene.settings", dict(scene=sid, **data))
        update(tiles={"A1": "."})
        with self.rejected():
            self.pl.api(self.raw(key) + "/delete", {})
        update(tiles={"A3": "."})
        update(terrain=dict(at="A1", name="橡木桌", kind="cover", art="desk"))
        self.pl.api(self.raw(key) + "/delete", {})
        again = self.upload(self.other, "terrain")
        update(terrain=dict(at="A1", name="倒椅", kind="difficult", art=again))
        update(tiles={"A1": "."})
        self.kp.api(self.raw(again) + "/delete", {})
        with self.rejected():
            self.other.api(self.raw(again))
        self.assertNotIn(again, json.dumps(self.view(self.kp)["scenes"]))

    def test_unauthorized_image_head_and_conditional_get_after_revocation(self):
        key = self.upload(self.pl, "token")
        path = self.raw(key)
        sid = self.create(tokens=[dict(at="B1", name="护士", art=key)])
        with self.other.client.open(self.other.base + path) as opened:
            etag = opened.headers["ETag"]
            self.assertIn("no-store", opened.headers["Cache-Control"])
            self.assertEqual(opened.headers["Cross-Origin-Resource-Policy"], "same-origin")
        self.kp.action(self.room, "scene.settings", dict(scene=sid, visibility=[]))
        for method in ("HEAD", "GET"):
            req = Request(self.other.base + path, headers={"If-None-Match": etag}, method=method)
            with self.subTest(method=method), self.rejected():
                self.other.client.open(req)
        self.kp.action(self.room, "seat.remove", {"seat": self.view(self.pl)["me"]["id"]})
        with self.rejected():
            self.pl.api(path)
        self.read_image(self.kp, path)

    def test_upload_caps_deduplicate_retries_and_strip_metadata(self):
        raw = picture() + b"trailing untrusted payload"
        ref = self.upload(self.pl, body=raw)
        self.assertEqual(self.upload(self.pl, body=raw), ref)
        self.assertNotIn(b"trailing untrusted payload", self.pl.api(self.raw(ref)))
        for n in range(11):
            self.upload(self.pl, name="棋子" + str(n))
        with self.rejected():
            self.upload(self.pl, name="超过玩家配额")
        with self.rejected():
            self.upload(self.other, body=picture() + bytes(4 * 1024 * 1024))
        self.assertEqual(len(self.catalog(self.kp)), 12)
        self.assertFalse(self.catalog(self.other))

    def test_invalid_uploads_lounge_and_archive(self):
        lounge = self.kp.api("/api/lounge", {})["id"]
        for params in (dict(body=b"<svg/>"), dict(body=picture(animated=True)),
                       dict(name="界" * 25), dict(kind="other"), dict(room=lounge)):
            with self.rejected():
                self.upload(self.kp, **params)
        self.assertFalse(self.catalog(self.kp))
        key = self.upload(self.kp)
        self.kp.action(self.room, "room.archive", {"archived": True})
        with self.rejected():
            self.upload(self.kp)
        with self.rejected():
            self.kp.api(self.raw(key) + "/delete", {})

    def test_upload_rechecks_membership_after_decoding_without_holding_sqlite_writer(self):
        seat = self.view(self.pl)["me"]["id"]
        original = media.validate_image

        def revoke(*args, **kwargs):
            bitmap = original(*args, **kwargs)
            self.kp.action(self.room, "seat.update", {"seat": seat, "role": "observer"})
            return bitmap

        with patch.object(media, "validate_image", side_effect=revoke), self.rejected():
            self.upload(self.pl)
        self.assertEqual(self.view(self.pl)["me"]["role"], "observer")
        self.assertFalse(self.catalog(self.kp))

    def test_restart_keeps_bytes_out_of_the_hot_room_and_scopes_identical_files(self):
        @contextmanager
        def site(db):
            with make_server("127.0.0.1", 0, db) as app:
                thread = threading.Thread(target=app.serve_forever, daemon=True)
                thread.start()
                try:
                    yield app, f"http://127.0.0.1:{app.server_port}"
                finally:
                    app.shutdown()
                    thread.join(5)

        with tempfile.TemporaryDirectory() as tmp:
            db = Path(tmp) / "test.sqlite3"
            with site(db) as (_, address):
                member = test_room.Player(address)
                member.api("/api/register", {"name": "素材测试", "password": "test-fixture-pass"})
                rooms = [member.api("/api/rooms", {"name": n})["id"] for n in ("北门", "南门")]
                a, b = [self.upload(member, room=rid) for rid in rooms]
                self.assertNotEqual(a, b)
            with site(db) as (service, address):
                member.base = address
                with service.app.db.transaction() as con:
                    for rid, ref, other in ((rooms[0], a, b), (rooms[1], b, a)):
                        loaded = load_room(con, rid)
                        self.assertEqual(set(loaded["scenes"]["artwork"]), {ref})
                        self.assertNotIn(ref, con.execute("SELECT body FROM rooms WHERE id=?", (rid,)).fetchone()[0])
                        self.assertEqual(con.execute(
                            "SELECT key FROM map_assets WHERE room=?", (rid,)).fetchone()[0], ref)
                        self.assertNotIn(other, json.dumps(loaded["scenes"]))
                self.read_image(member, self.raw(a, rooms[0]))
                with self.rejected():
                    member.api(self.raw(a, rooms[1]))
                member.api(self.raw(a, rooms[0]) + "/delete", {})
                self.read_image(member, self.raw(b, rooms[1]))
