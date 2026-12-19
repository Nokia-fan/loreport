import concurrent.futures
import json
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from http.cookiejar import CookieJar
from pathlib import Path

import server
from storage import uid


class Player:
    def __init__(self, base):
        self.base = base
        self.client = urllib.request.build_opener(
            urllib.request.ProxyHandler({}),
            urllib.request.HTTPCookieProcessor(CookieJar()),
        )

    def api(self, path, body=None, token=None):
        request = urllib.request.Request(
            self.base + path,
            None if body is None else json.dumps(body).encode(),
            {"Content-Type": "application/json"},
        )
        if token:
            request.add_header("Authorization", "Bearer " + token)
        try:
            opened = self.client.open(request, timeout=10)
        except urllib.error.HTTPError as exc:
            exc.close()
            raise
        with opened as response:
            raw = response.read()
            return (
                json.loads(raw)
                if response.headers.get_content_type() == "application/json"
                else raw
            )

    def action(self, room, op, data, key=None):
        return self.api(
            f"/api/rooms/{room}/action", {"op": op, "data": data, "id": key or uid()}
        )


class LiveRoom(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        service = server.make_server("127.0.0.1", 0, Path(temp.name) / "room.sqlite")
        thread = threading.Thread(target=service.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(service.server_close)
        self.addCleanup(thread.join, 5)
        self.addCleanup(service.shutdown)
        self.kp, self.pl, self.other = [
            Player(f"http://127.0.0.1:{service.server_port}") for _ in range(3)
        ]
        for n, p in enumerate((self.kp, self.pl, self.other)):
            p.api(
                "/api/register",
                {"name": "团友" + str(n), "password": "local-test-pass"},
            )
        self.room = self.kp.api("/api/rooms", {"name": "观星台"})["id"]
        self.path = "/api/rooms/" + self.room
        self.view = lambda p: p.api(self.path)
        invite = self.view(self.kp)["invite"]
        for p in (self.pl, self.other):
            p.api("/api/join", {"invite": invite})

    def test_human_mention_is_bound_to_recipient_and_visible_version(self):
        kp, pl, other = (self.view(p)["me"]["id"] for p in (self.kp, self.pl, self.other))

        def event(player, key):
            return next(e for e in self.view(player)["events"] if e["id"] == key)

        msg = self.kp.action(self.room, "chat.send", {
            "channel": "ic", "text": "甲", "mentions": [kp, pl, pl, "unknown"],
        })["id"]
        self.assertTrue(event(self.pl, msg)["mentioned"])
        for player in self.kp, self.other:
            self.assertNotIn("mentioned", event(player, msg))
            self.assertNotIn("_humanMentions", event(player, msg))
        self.kp.action(self.room, "timeline.edit", {"event": msg, "hide": True})
        self.assertNotIn("mentioned", event(self.pl, msg))
        self.kp.action(self.room, "timeline.edit", {"event": msg, "restore": True})
        self.assertTrue(event(self.pl, msg)["mentioned"])
        self.pl.action(self.room, "game.card_create", {"name": "水手"})
        msg = self.other.action(self.room, "chat.send", {"channel": "ooc", "text": "＠水手 你好"})["id"]
        self.assertTrue(event(self.pl, msg)["mentioned"])
        self.assertNotIn("mentioned", event(self.kp, msg))
        self.kp.action(self.room, "room.settings", {"listen": "read"})
        tid = self.pl.action(self.room, "thread.create", {"members": [other], "name": "支线"})["id"]
        msg = self.pl.action(self.room, "chat.send", {
            "channel": "dm/" + tid, "text": "乙", "mentions": [kp, other],
        })["id"]
        self.assertTrue(event(self.other, msg)["mentioned"])
        self.assertNotIn("mentioned", event(self.kp, msg))

    def test_rejection_feedback_is_private_and_single_item_only(self):
        self.kp.action(self.room, "room.settings", {"cardApproval": True})
        self.pl.action(self.room, "game.card_create", {})
        rid = self.pl.action(self.room, "game.import", {"text": "HP: 9/13"})["requestId"]
        for params in (
            {"ids": [rid], "approve": False, "feedback": "反馈"},
            {"id": rid, "approve": True, "feedback": "反馈"},
            {"id": rid, "approve": False, "feedback": "多" * 501},
        ):
            with self.assertRaises(urllib.error.HTTPError) as err:
                self.kp.action(self.room, "game.review", params)
            self.assertEqual(err.exception.code, 400)
        msg = "私密打回意见"
        self.kp.action(self.room, "game.review", {"id": rid, "approve": False, "feedback": msg})
        for player in self.kp, self.pl:
            req = self.view(player)["game"]["requests"][0]
            self.assertEqual((req["status"], req["feedback"]), ("rejected", msg))
            self.assertNotIn(msg, json.dumps(self.view(player)["events"], ensure_ascii=False))
        self.assertNotIn(msg, json.dumps(self.view(self.other), ensure_ascii=False))
        self.assertNotIn("HP", self.view(self.pl)["game"]["cards"][0]["core"])

    def test_secrets_corrections_and_export(self):
        kp, pl, other = (
            self.view(p)["me"]["id"] for p in (self.kp, self.pl, self.other)
        )
        self.kp.action(self.room, "room.settings", {"listen": "off"})
        tid = self.pl.action(
            self.room, "thread.create", {"members": [other], "name": "暗线"}
        )["id"]
        self.pl.action(
            self.room, "chat.send", {"channel": "dm/" + tid, "text": "private marker"}
        )
        self.assertNotIn("private marker", json.dumps(self.view(self.kp)))
        event = self.pl.action(
            self.room, "chat.send", {"channel": "ic", "text": "天亮了（骰运真好）"}
        )["id"]
        self.kp.action(
            self.room, "timeline.edit", {"event": event, "text": "傍晚了（骰运真好）"}
        )
        full = self.pl.api(self.path + "/export?mode=full").decode()
        story = self.pl.api(self.path + "/export?mode=story").decode()
        self.assertIn("傍晚了（骰运真好）", full)
        self.assertNotIn("private marker", full)
        self.assertIn("傍晚了", story)
        self.assertNotIn("骰运真好", story)
        self.kp.action(self.room, "timeline.edit", {"event": event, "hide": True})
        self.assertFalse(
            next(e["text"] for e in self.view(self.pl)["events"] if e["id"] == event)
        )
        self.kp.action(self.room, "timeline.edit", {"event": event, "restore": True})
        self.assertIn("傍晚了", self.pl.api(self.path + "/export").decode())

    def test_retry_atomic_and_privilege(self):
        cid = uid()

        def roll(_):
            return self.pl.action(self.room, "game.roll", {"expression": "1d6"}, cid)

        with concurrent.futures.ThreadPoolExecutor(max_workers=6) as workers:
            list(workers.map(roll, range(6)))
        self.assertEqual(1, len(self.view(self.pl)["game"]["rolls"]))
        with self.assertRaises(urllib.error.HTTPError):
            self.pl.action(self.room, "game.roll", {"expression": "1d100"}, cid)
        with self.assertRaises(urllib.error.HTTPError):
            self.pl.action(self.room, "seat.add", {"name": "无权席位", "role": "kp"})
        mid = self.kp.action(
            self.room,
            "module.save",
            {"name": "密卷", "kind": "module", "text": "secret module marker"},
        )
        self.assertTrue(mid["id"])
        self.assertNotIn("secret module marker", json.dumps(self.view(self.pl)))

    def test_relay_rotation_and_seat_handover(self):
        info = self.pl.action(self.room, "seat.add", {"name": "记录者", "role": "pl"})
        token = info["credential"]
        sid = info["seat"]
        who = self.pl.api("/api/bridge/identify", {"credential": token})

        def connect(m):
            return self.pl.api(
                "/api/bridge/connect", {"credential": token, "manifest": m}
            )

        self.assertEqual("handover", connect({})["state"])
        lease = connect(who)["lease"]
        self.pl.action(
            self.room,
            "control.request",
            {
                "seat": sid,
                "channel": "ic",
                "operation": "host.read",
                "path": "notes.txt",
            },
        )
        state = self.pl.api("/api/bridge/state", token=lease)
        self.assertEqual("public", state["control"][0]["channel"])
        self.pl.api(
            "/api/bridge/action",
            {
                "op": "bridge.control_result",
                "id": uid(),
                "data": {
                    "request": state["control"][0]["id"],
                    "text": "private contents",
                },
            },
            lease,
        )
        self.assertIn("private contents", json.dumps(self.view(self.pl)))
        self.assertNotIn("private contents", json.dumps(self.view(self.kp)))
        with self.assertRaises(urllib.error.HTTPError):
            self.kp.action(
                self.room,
                "control.request",
                {"seat": sid, "operation": "host.read", "path": "notes.txt"},
            )
        connect(who)
        with self.assertRaises(urllib.error.HTTPError):
            self.pl.api("/api/bridge/state", token=lease)
        newadmin = self.view(self.other)["me"]["owner"]
        self.pl.action(self.room, "seat.update", {"seat": sid, "admin": newadmin})
        self.assertNotIn("private contents", json.dumps(self.view(self.other)))
        with self.assertRaises(urllib.error.HTTPError):
            connect(who)

    def test_room_ruleset_creation_aliases_projection_and_settings(self):
        cases = [
            ({"name": "克苏鲁房间", "ruleset": "coc"}, "coc", "CoC"),
            (
                {"name": "冰风谷", "ruleset": "dnd", "rule": "D&D 5e 冰风谷"},
                "dnd",
                "D&D 5e 冰风谷",
            ),
            ({"name": "自定义房间", "ruleset": "custom"}, "custom", "通用"),
            ({"name": "别名 CoC", "ruleset": "克苏鲁的呼唤"}, "coc", "CoC"),
            ({"name": "别名 DnD", "ruleset": "D&D 5e"}, "dnd", "D&D"),
            ({"name": "别名自定义", "ruleset": "自定义"}, "custom", "通用"),
            ({"name": "推断 CoC", "rule": "CoC 7e 调查"}, "coc", "CoC 7e 调查"),
            ({"name": "推断 DnD", "rule": "龙与地下城 5e"}, "dnd", "龙与地下城 5e"),
            ({"name": "默认房间"}, "custom", "通用"),
        ]
        created = {}
        for payload, expected_ruleset, expected_rule in cases:
            res = self.kp.api("/api/rooms", payload)
            self.assertEqual(res["ruleset"], expected_ruleset)
            rid = res["id"]
            created[rid] = (expected_ruleset, expected_rule)
            snap = self.kp.api("/api/rooms/" + rid)
            self.assertEqual(snap["ruleset"], expected_ruleset)
            self.assertEqual(snap["settings"]["ruleset"], expected_ruleset)
            self.assertEqual(snap["settings"]["rule"], expected_rule)

        lounge_id = self.kp.api("/api/lounge", {})["id"]
        lounge_snap = self.kp.api("/api/rooms/" + lounge_id)
        self.assertEqual(lounge_snap["ruleset"], "custom")
        self.assertEqual(lounge_snap["settings"]["ruleset"], "custom")

        me_rooms = {r["id"]: r for r in self.kp.api("/api/me")["rooms"]}
        for rid, (expected_ruleset, expected_rule) in created.items():
            self.assertEqual(me_rooms[rid]["ruleset"], expected_ruleset)
            self.assertEqual(me_rooms[rid]["rule"], expected_rule)
        self.assertEqual(me_rooms[lounge_id]["ruleset"], "custom")

        for bad in ({"name": "坏规则", "ruleset": "shadowrun"}, {"name": "坏类型", "ruleset": 7}):
            with self.assertRaises(urllib.error.HTTPError) as err:
                self.kp.api("/api/rooms", bad)
            self.assertEqual(err.exception.code, 400)

        # KP can update ruleset via room.settings; default rule syncs unless customized.
        self.kp.action(self.room, "room.settings", {"ruleset": "coc"})
        updated = self.view(self.kp)
        self.assertEqual(updated["ruleset"], "coc")
        self.assertEqual(updated["settings"]["ruleset"], "coc")
        self.assertEqual(updated["settings"]["rule"], "CoC")

        self.kp.action(self.room, "room.settings", {"rule": "雾港自制", "ruleset": "dnd"})
        custom_label = self.view(self.kp)
        self.assertEqual(custom_label["ruleset"], "dnd")
        self.assertEqual(custom_label["settings"]["rule"], "雾港自制")

        self.kp.action(self.room, "room.settings", {"ruleset": "custom"})
        preserved = self.view(self.kp)
        self.assertEqual(preserved["ruleset"], "custom")
        self.assertEqual(preserved["settings"]["rule"], "雾港自制")

        with self.assertRaises(urllib.error.HTTPError) as err:
            self.pl.action(self.room, "room.settings", {"ruleset": "coc"})
        self.assertEqual(err.exception.code, 403)

        with self.assertRaises(urllib.error.HTTPError) as err:
            self.kp.action(self.room, "room.settings", {"ruleset": "unknown"})
        self.assertEqual(err.exception.code, 400)

    def test_legacy_room_without_stored_ruleset_resolves_safely(self):
        # Simulate pre-ruleset SQLite rows missing settings.ruleset.
        from storage import encode

        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        db_path = Path(temp.name) / "legacy.sqlite"
        service = server.make_server("127.0.0.1", 0, db_path)
        thread = threading.Thread(target=service.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(service.server_close)
        self.addCleanup(thread.join, 5)
        self.addCleanup(service.shutdown)
        user = Player(f"http://127.0.0.1:{service.server_port}")
        user.api("/api/register", {"name": "旧团主", "password": "local-test-pass"})
        r_coc = user.api("/api/rooms", {"name": "旧 CoC", "rule": "CoC 7e"})["id"]
        r_dnd = user.api("/api/rooms", {"name": "旧 DnD", "rule": "D&D 5e"})["id"]
        r_plain = user.api("/api/rooms", {"name": "旧通用"})["id"]

        with service.app.db.transaction(True) as con:
            for rid in (r_coc, r_dnd, r_plain):
                row = con.execute("SELECT body FROM rooms WHERE id=?", (rid,)).fetchone()
                body = json.loads(row["body"])
                body["settings"].pop("ruleset", None)
                con.execute("UPDATE rooms SET body=? WHERE id=?", (encode(body), rid))
        service.app.db._rooms._entries.clear()

        listed = {r["id"]: r for r in user.api("/api/me")["rooms"]}
        self.assertEqual(listed[r_coc]["ruleset"], "coc")
        self.assertEqual(listed[r_dnd]["ruleset"], "dnd")
        self.assertEqual(listed[r_plain]["ruleset"], "custom")
        self.assertEqual(user.api("/api/rooms/" + r_coc)["ruleset"], "coc")
        self.assertEqual(user.api("/api/rooms/" + r_dnd)["ruleset"], "dnd")
        self.assertEqual(user.api("/api/rooms/" + r_plain)["ruleset"], "custom")
        self.assertEqual(user.api("/api/rooms/" + r_coc)["settings"]["ruleset"], "coc")
