"""Exercise actual helper grants through HTTP and the public zipapp."""

import hashlib
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import threading
import unittest
from urllib.error import HTTPError

import admin
import helpers
from server import make_server
from storage import Database, SCHEMA_VERSION, uid
from test_room import Player
from test_media import MediaHTTPClient, make_png


class Helpers(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        service = make_server("127.0.0.1", 0, self.root / "site.db")
        thread = threading.Thread(target=service.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(service.server_close)
        self.addCleanup(thread.join, 5)
        self.addCleanup(service.shutdown)
        self.base = f"http://127.0.0.1:{service.server_port}"
        self.db = service.app.db
        self.host, self.user, self.bot = MediaHTTPClient(self.base), Player(self.base), Player(self.base)
        for player, name in ((self.host, "主持"), (self.user, "千帆")):
            player.api("/api/register", {"name": name, "password": "helper-local-password"})
        self.rid = self.host.api("/api/rooms", {"name": "雾港"})["id"]
        self.path = "/api/rooms/" + self.rid
        self.invite = self.host.api(self.path)["invite"]
        self.user.api("/api/join", {"invite": self.invite})
        self.me = self.user.api(self.path)["me"]
        self.sid = self.me["id"]

    def denied(self, status, call, *args, **kwargs):
        with self.assertRaises(HTTPError) as caught:
            call(*args, **kwargs)
        self.assertEqual(caught.exception.code, status)

    def config(self, reads, actions):
        return {"room": self.rid, "name": "助手", "reads": reads, "actions": actions}

    def pair(self, reads, actions):
        issued = self.user.api("/api/helpers", self.config(reads, actions))
        self.grant = "/api/helpers/" + issued["id"]
        self.code = issued["code"]
        self.token = self.bot.api("/api/helper/pair", {"code": self.code})["token"]

    def read(self):
        return self.bot.api("/api/helper/read", token=self.token)

    def act(self, op, data, cid=None):
        return self.bot.api("/api/helper/action", {"op": op, "data": data, "id": cid or uid()}, self.token)

    def mount(self, player):
        agent = player.api("/api/agents", {"requestId": uid(), "name": "小雨"})
        route = "/api/agents/" + agent["id"] + "/room"
        return player.api(route, {"room": self.rid})["activeSeat"], route

    def test_no_seat_or_identity_and_independent_updates(self):
        self.pair({}, ["ic"])
        self.assertEqual(self.read()["views"], [])
        self.assertEqual(len(self.host.api(self.path)["seats"]), 2)
        self.assertFalse(self.user.api("/api/agents")["agents"])
        msg = {"channel": "ic", "text": "我推开门"}
        for _ in range(2):
            self.assertEqual(self.act("chat.send", msg, "same"), {"accepted": True})
        events = [e for e in self.host.api(self.path)["events"] if e["text"] == msg["text"]]
        self.assertEqual(len(events), 1)
        self.assertEqual(
            (events[0]["kind"], events[0]["seat"], events[0]["speakerId"]),
            ("human", self.sid, self.me["owner"]),
        )
        for extra in (
            {"channel": "ooc"},
            {"channel": "terminal/" + self.sid},
            {"as": "盗贼"},
            {"asNpc": "npc"},
            {"seat": self.sid},
            {"attachments": []},
        ):
            self.denied(403, self.act, "chat.send", {**msg, **extra})
        for op in ("room.settings", "bridge.reply", "thread.create", "game.roll", "game.end_turn"):
            self.denied(403, self.act, op, {})
        self.user.api(self.grant + "/update", self.config({self.sid: ["ic"]}, []))
        self.denied(403, self.act, "chat.send", msg, "same")
        view = self.read()["views"][0]
        self.assertEqual(view["events"], events)
        self.assertEqual(set(view), {"source", "scopes", "events"})

    def test_pairing_isolation_and_revocation(self):
        self.pair({self.sid: ["table"]}, [])
        self.denied(401, self.bot.api, "/api/helper/pair", {"code": self.code})
        self.denied(401, self.bot.api, "/api/helpers", token=self.token)
        self.denied(401, self.bot.api, self.path, token=self.token)
        self.denied(401, self.bot.api, "/api/bridge/state", token=self.token)
        self.denied(404, self.host.api, self.grant + "/revoke", {})
        listing = json.dumps(self.user.api("/api/helpers"))
        for word in (self.token, self.code, self.invite):
            self.assertNotIn(word, listing)
        new = self.user.api(self.grant + "/pair", {})
        self.denied(401, self.read)
        self.token = self.bot.api("/api/helper/pair", {"code": new["code"]})["token"]
        self.assertTrue(self.read()["views"])
        self.user.api(self.grant + "/revoke", {})
        self.denied(401, self.read)
        self.assertFalse(self.user.api("/api/helpers")["helpers"])

    def test_proxy_cannot_change_speaker_and_archive_pauses_access(self):
        self.pair({}, ["ic"])
        self.host.action(self.rid, "game.mode", {"mode": "combat"})
        self.host.action(self.rid, "game.unit", {"id": "npc", "name": "水手", "controller": self.sid})
        self.host.action(self.rid, "game.focus", {"id": "npc"})
        self.user.action(self.rid, "game.proxy", {"id": "npc"})
        self.denied(403, self.act, "chat.send", {"channel": "ic", "text": "不可代演"})
        self.host.action(self.rid, "room.archive", {"archived": True})
        self.denied(403, self.read)
        self.user.api(self.grant + "/revoke", {})
        self.denied(401, self.read)

    def test_owned_ai_requires_both_views_and_current_assignment(self):
        ai, route = self.mount(self.user)
        foreign, _ = self.mount(self.host)
        listing = self.user.api("/api/helpers")
        sources = next(r for r in listing["rooms"] if r["id"] == self.rid)["sources"]
        self.assertEqual({s["id"] for s in sources}, {self.sid, ai})
        self.denied(403, self.user.api, "/api/helpers", self.config({foreign: ["ic"]}, []))
        self.denied(400, self.user.api, "/api/helpers", self.config({}, []))
        self.denied(400, self.user.api, "/api/helpers", self.config({}, ["admin"]))
        self.host.action(self.rid, "room.settings", {"listen": "off"})
        for sender, text in ((self.user, "shared-message"), (self.host, "ai-only")):
            tid = sender.action(self.rid, "thread.create", {"members": [ai], "name": "秘密"})["id"]
            sender.action(self.rid, "chat.send", {"channel": "dm/" + tid, "text": text})
        self.host.action(self.rid, "game.card_create", {"id": ai, "seat": ai, "name": "水手"})
        self.user.action(self.rid, "game.card_create", {"name": "领航员"})
        self.host.action(self.rid, "module.save", {"name": "密卷", "kind": "module", "text": "secret"})
        self.host.action(self.rid, "chat.send", {"channel": "ooc", "text": "out-of-scope"})
        self.pair({self.sid: ["ownCard"], ai: ["dm", "ownCard", "modules"]}, [])
        human, partner = self.read()["views"]
        self.assertEqual(len(human["game"]["cards"]), 1)
        self.assertIn("core", human["game"]["cards"][0])
        self.assertEqual(partner["game"]["cards"][0]["id"], ai)
        self.assertNotIn("core", partner["game"]["cards"][0])
        self.assertIn("shared-message", json.dumps(partner))
        for word in ("ai-only", "out-of-scope", "secret", self.invite):
            self.assertNotIn(word, json.dumps(self.read()))
        self.user.api(route, {"room": "lounge"})
        self.assertEqual(self.read()["views"], [human])

    def test_ai_cards_keep_only_the_shared_hp_projection(self):
        ai, _ = self.mount(self.user)
        for sid in (ai, self.sid):
            self.host.action(self.rid, "game.card_create", {"id": sid, "seat": sid, "name": "水手"})
            for key, value in (("HP", 4), ("HP_MAX", 10), ("侦查", 55)):
                self.host.action(
                    self.rid,
                    "game.change",
                    {
                        "card": sid,
                        "change": {"kind": "core", "key": key, "value": value},
                    },
                )
        self.pair({ai: ["ownCard", "cards"]}, [])
        for mode, expected in (("exact", {"hp": 4, "hpMax": 10}), ("fuzzy", {"condition": "轻伤"})):
            with self.subTest(mode=mode):
                self.host.action(self.rid, "room.settings", {"teamHP": mode})
                cards = self.read()["views"][0]["game"]["cards"]
                self.assertEqual({c["id"] for c in cards}, {ai, self.sid})
                for card in cards:
                    self.assertEqual(
                        {k: card[k] for k in ("hp", "hpMax", "condition") if k in card}, expected
                    )
                    self.assertNotIn("core", card)
                    self.assertNotIn("侦查", json.dumps(card, ensure_ascii=False))

    def test_ai_source_omits_portraits_from_cards_and_chat(self):
        ai, _ = self.mount(self.user)
        self.host.action(self.rid, "game.card_create", {"id": "boss", "npc": True, "name": "船长"})
        avatar = self.host.upload(self.path + "/cards/boss/avatar", make_png())[2]["avatar"]
        self.host.action(self.rid, "game.card_visibility", {"card": "boss", "public": True})
        self.host.action(self.rid, "chat.send", {"channel": "ic", "text": "启航", "asNpc": "card:boss"})
        self.pair({ai: ["cards", "ic"], self.sid: ["cards", "ic"]}, [])
        partner, human = self.read()["views"]
        self.assertEqual(human["game"]["cards"][0]["avatar"], avatar)
        self.assertEqual(human["events"][-1]["avatar"], avatar)
        self.assertEqual(partner["events"][-1]["identity"], "船长")
        card = partner["game"]["cards"][0]
        self.assertEqual(card["id"], "boss")
        self.assertNotIn("avatar", card)
        self.assertNotIn("avatarId", card)
        self.assertNotIn("avatar", partner["events"][-1])

    def test_full_read_hidden_edit_dm_roll_and_leave(self):
        other = self.host.api(self.path)["me"]["id"]
        tid = self.user.action(self.rid, "thread.create", {"members": [other], "name": "私聊"})["id"]
        self.pair({self.sid: list(helpers.READS)}, ["dm", "roll", "endTurn"])
        self.act("chat.send", {"channel": "dm/" + tid, "text": "private"})
        view = self.read()["views"][0]
        self.assertNotIn("controls", view)
        self.assertNotIn("invite", view)
        event = next(e for e in view["events"] if e["text"] == "private")
        self.host.action(self.rid, "timeline.edit", {"event": event["id"], "hide": True})
        self.assertEqual(self.read()["views"][0]["events"][-1]["text"], "")
        roll = self.act("game.roll", {"expression": "1d6"}, "dice")
        self.assertEqual(roll, self.act("game.roll", {"expression": "1d6"}, "dice"))
        self.assertTrue(1 <= roll["total"] <= 6)
        self.denied(403, self.act, "game.roll", {"expression": "1d6", "attribute": "HP"})
        self.denied(403, self.act, "game.end_turn", {})
        self.host.action(self.rid, "game.mode", {"mode": "combat"})
        self.host.action(self.rid, "game.unit", {"id": "hero", "name": "英雄", "seat": self.sid})
        self.host.action(self.rid, "game.focus", {"id": "hero"})
        self.assertTrue(self.act("game.end_turn", {})["accepted"])
        self.assertTrue(self.user.api(self.path)["game"]["ended"])
        self.host.action(self.rid, "game.mode", {"mode": "free"})
        self.user.action(self.rid, "room.leave", {})
        self.user.api("/api/join", {"invite": self.invite})
        self.denied(401, self.read)
        self.assertFalse(self.user.api("/api/helpers")["helpers"])

    def test_expiry_and_account_revocation(self):
        self.pair({}, ["ic"])
        with self.db.transaction(True) as con:
            con.execute("UPDATE helper_grants SET expires=1")
        self.denied(401, self.read)
        self.pair({}, ["ic"])
        with self.db.transaction(True) as con:
            admin._revoke_access(con, self.me["owner"])
        self.denied(401, self.read)

    def test_fog_and_redacted_status(self):
        ai, _ = self.mount(self.user)
        scene = self.host.action(self.rid, "scene.create", {"name": "荒地", "kind": "map"})["id"]
        for sid, x in ((self.sid, 10), (ai, 900)):
            self.host.action(
                self.rid,
                "scene.token",
                {
                    "scene": scene,
                    "seat": sid,
                    "name": sid,
                    "x": x,
                    "y": 15,
                    "sight": 20,
                },
            )
        self.pair({ai: ["scenes"]}, [])
        item = self.read()["views"][0]["scenes"]["items"][0]
        self.assertNotIn("origin", item)
        self.assertNotIn("relative", item)
        self.assertEqual(item["tokens"], [])
        public = {"statuses": [{"name": "疲惫"}]}
        full = {"statuses": [{"name": "疲惫", "rounds": 10}, {"name": "潜行"}]}
        self.assertEqual(helpers._common(public, full), public)
        self.assertEqual(helpers._common(full, public), public)

    def test_helper_tactical_grid_shows_only_common_cells_and_legend(self):
        ai, _ = self.mount(self.user)
        self.host.action(self.rid, "scene.tactical", {
            "name": "渡口", "version": 1, "rows": ["X.B.X", "....."],
            "legend": {"X": {"kind": "hazard", "name": "暗流"}, "B": {"kind": "floor", "name": "桥"}},
            "tokens": [
                {"name": "南岸", "at": "A1", "seat": self.sid, "sight": 405},
                {"name": "北岸", "at": "E1", "seat": ai, "sight": 405},
            ],
        })
        self.pair({ai: ["scenes"]}, [])
        scene = self.read()["views"][0]["scenes"]["items"][0]
        self.assertEqual(scene["tactical"]["rows"], ["??B??", "?????"])
        self.assertEqual(set(scene["tactical"]["legend"]), {"B"})
        self.assertEqual(scene["tokens"], [])
        self.assertEqual(scene["effects"], [])

    def test_images_need_same_source_channel_and_live_message(self):
        ai, _ = self.mount(self.user)
        att = self.host.upload(self.path + "/attachments", make_png())[2]["attachment"]
        path = "/api/helper/attachments/" + att["id"]
        self.pair({ai: ["ic", "images"], self.sid: ["ooc"]}, [])
        self.denied(404, self.bot.api, path, token=self.token)
        event = self.host.action(
            self.rid,
            "chat.send",
            {
                "channel": "ooc",
                "text": "线索",
                "attachments": [att["id"]],
            },
        )
        self.assertNotIn(att["id"], json.dumps(self.read()))
        self.denied(403, self.bot.api, path, token=self.token)
        self.user.api(self.grant + "/update", self.config({ai: ["ooc", "images"]}, []))
        self.assertIn(att["id"], json.dumps(self.read()))
        self.assertEqual(self.bot.api(path, token=self.token), self.host.api(att["url"]))
        self.host.action(self.rid, "timeline.edit", {"event": event["id"], "hide": True})
        self.denied(403, self.bot.api, path, token=self.token)

    def test_downloaded_cli(self):
        issued = self.user.api("/api/helpers", self.config({self.sid: ["ooc", "images"]}, ["ooc"]))
        bundle = self.root / "loreport-helper.pyz"
        bundle.write_bytes(self.bot.api("/agent/loreport-helper.pyz"))
        self.assertEqual(issued["sha256"], hashlib.sha256(bundle.read_bytes()).hexdigest())

        def cli(*args, stdin="", success=True):
            result = subprocess.run(
                [sys.executable, "-I", str(bundle), "--profile", issued["id"], *args],
                env=dict(os.environ, LOREPORT_HELPER_CONFIG_DIR=str(self.root / "profile")),
                input=stdin,
                capture_output=True,
                encoding="utf-8",
                timeout=15,
                cwd=self.root,
            )
            self.assertNotIn(issued["code"], result.stdout + result.stderr)
            self.assertEqual(result.returncode == 0, success, result.stderr)
            return json.loads(result.stdout if success else result.stderr)

        self.assertTrue(cli("pair", "--server", self.base, stdin=issued["code"])["paired"])
        self.assertTrue(cli("ooc", "--stdin", stdin="接到委托")["accepted"])
        cli("say", "不应发送", success=False)
        self.assertEqual(cli("read")["views"][0]["events"][-1]["text"], "接到委托")
        att = self.host.upload(self.path + "/attachments", make_png())[2]["attachment"]
        self.host.action(self.rid, "chat.send", {"channel": "ooc", "attachments": [att["id"]]})
        cli("image", att["id"], "--out", "clue.png")
        self.assertEqual((self.root / "clue.png").read_bytes(), self.host.api(att["url"]))
        cli("image", att["id"], "--out", "clue.png", success=False)
        self.user.api("/api/helpers/" + issued["id"] + "/revoke", {})
        cli("read", success=False)

    def test_v3_migration_reopen(self):
        path = self.root / "old.db"
        Database(path).close()
        with sqlite3.connect(path) as con:
            con.executescript("DROP TRIGGER helper_leave; DROP TABLE helper_grants; PRAGMA user_version=3;")
        con.close()
        for _ in range(2):
            db = Database(path)
            try:
                with db.transaction() as con:
                    self.assertEqual(con.execute("PRAGMA user_version").fetchone()[0], SCHEMA_VERSION)
                    self.assertEqual(con.execute("SELECT count(*) FROM helper_grants").fetchone()[0], 0)
            finally:
                db.close()
