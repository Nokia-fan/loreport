"""Campaign-scoped helper rights, using the local throwaway HTTP fixture."""

import io
import json
import unittest
from unittest.mock import patch

import helpers
import test_helpers
from loreport_cli import helper
from test_library_ingest import file


READS = ["cards", "scenes", "combat"]
HOST = ["map", "cards", "combat"]


class EncounterHelpers(unittest.TestCase):
    setUp = test_helpers.Helpers.setUp
    denied = test_helpers.Helpers.denied
    config = test_helpers.Helpers.config
    pair = test_helpers.Helpers.pair
    read = test_helpers.Helpers.read
    act = test_helpers.Helpers.act

    def promote(self, permissions):
        self.host.action(
            self.rid,
            "seat.update",
            {
                "seat": self.sid,
                "role": "assistant",
                "permissions": permissions,
            },
        )

    def test_library_live_authority_and_campaign_scope(self):
        def upload(rid, text):
            return self.host.api(
                "/api/rooms/" + rid + "/library/import",
                {
                    "version": "0",
                    "files": [file("规则.md", text.encode())],
                },
            )["files"][0]["id"]

        doc = upload(self.rid, "命中造成雷鸣伤害")
        other = upload(self.host.api("/api/rooms", {"name": "别团"})["id"], "秘密")
        self.denied(403, self.pair, {self.sid: ["library"]}, [])
        self.promote(["modules"])
        self.pair({self.sid: ["modules"]}, [])
        self.denied(403, self.act, "library.query", {"op": "list"})
        self.user.api(self.grant + "/update", self.config({self.sid: ["library"]}, []))
        self.assertNotIn("modules", self.read()["views"][0])
        self.assertEqual(
            self.act("library.query", {"op": "list"})["items"][0]["id"], doc
        )
        match = self.act("library.query", {"op": "search", "q": "雷鸣"})["items"][0]
        self.assertEqual(match["id"], doc)
        data = {"op": "read", "id": doc, "offset": match["offset"], "limit": 2}
        self.assertEqual(self.act("library.query", data)["text"], "雷鸣")
        self.denied(404, self.act, "library.query", dict(data, id=other))
        self.denied(400, self.act, "library.query", {"op": "delete", "id": doc})
        self.promote([])
        self.denied(403, self.act, "library.query", data)
        self.assertNotIn("library", self.read()["views"][0]["scopes"])

    def test_old_grant_and_action_boundaries(self):
        scopes = {self.sid: READS}
        self.denied(403, self.pair, scopes, ["encounter"])
        self.promote(HOST)
        self.pair(scopes, [])
        self.assertNotIn("encounters", self.read()["views"][0]["game"])
        self.denied(403, self.act, "game.encounter_prepare", {"request": "a"})
        self.denied(403, self.pair, {self.sid: ["combat"]}, ["encounterAct"])
        self.user.api(self.grant + "/update", self.config(scopes, ["encounter"]))
        for op in (
            "encounter_act",
            "encounter_confirm",
            "encounter_discard",
            "encounter_rule",
            "encounter_request",
            "next",
            "mode",
            "card_create",
            "end_turn",
            "encounter_prepare",
        ):
            self.denied(403, self.act, "game." + op, {})
        with self.db.transaction() as con:
            _, state, seat = helpers.authenticate(con, self.token)
            self.assertTrue(helpers.available(con, state, seat))
        self.promote(["combat", "cards"])
        self.denied(403, self.act, "game.encounter_prepare", {"request": "a"})
        self.assertEqual(self.read()["actions"], [])
        self.assertNotIn("encounters", self.read()["views"][0]["game"])
        with self.db.transaction() as con:
            _, state, seat = helpers.authenticate(con, self.token)
            self.assertFalse(helpers.available(con, state, seat))

    def test_host_prepares_from_original_card_and_retries_once(self):
        self.rid = self.user.api("/api/rooms", {"name": "山关", "ruleset": "dnd"})["id"]
        self.path = "/api/rooms/" + self.rid
        self.sid = self.user.api(self.path)["me"]["id"]
        self.user.action(
            self.rid,
            "game.card_create",
            {
                "id": "guard",
                "name": "守卫",
                "npc": True,
                "seat": None,
            },
        )
        original = "开山斩。触及五尺，命中后造成 1d8+2 点伤害。"
        self.user.action(
            self.rid,
            "game.change",
            {
                "card": "guard",
                "change": {"kind": "archive", "key": "招式", "value": original},
            },
        )
        self.pair({self.sid: READS}, ["encounter"])
        request = self.user.action(
            self.rid,
            "game.encounter_request",
            {
                "host": "helper",
                "cards": ["guard"],
                "brief": "准备山关",
            },
        )
        view = self.read()["views"][0]["game"]
        self.assertEqual(view["cards"][0]["archive"]["招式"], original)
        self.assertEqual(view["encounters"]["requests"][0]["id"], request["id"])
        draft = {
            "request": request["id"],
            "version": 1,
            "name": "山关",
            "notes": "仅主持可见",
            "map": {
                "version": 1,
                "name": "山道",
                "rows": ["....."] * 3,
                "scale": 5,
                "unit": "尺",
            },
            "units": [
                {
                    "card": "guard",
                    "at": "A1",
                    "score": 15,
                    "actions": [
                        {
                            "name": "开山斩",
                            "kind": "damage",
                            "check": "dnd",
                            "attribute": "命中",
                            "range": 5,
                            "formula": "1d8+2",
                        }
                    ],
                }
            ],
        }
        op = "game.encounter_prepare"
        receipt = self.act(op, draft, "same")
        self.assertEqual(receipt["status"], "pending")
        self.assertEqual(self.act(op, draft, "same"), receipt)
        self.denied(400, self.act, op, dict(draft, name="不同"), "same")
        self.denied(
            403,
            self.act,
            "game.encounter_confirm",
            {
                "id": receipt["id"],
                "revision": receipt["revision"],
            },
        )
        self.assertEqual(
            self.read()["views"][0]["game"]["encounters"], {"requests": []}
        )
        self.assertEqual(
            len(self.user.api(self.path)["game"]["encounters"]["drafts"]), 1
        )
        self.user.api(
            self.grant + "/update", self.config({self.sid: READS}, ["encounterAct"])
        )
        self.denied(403, self.act, op, draft, "same")
        self.assertNotIn("requests", self.read()["views"][0]["game"]["encounters"])

    def test_only_the_selected_helper_can_receive_and_answer(self):
        self.host.action(self.rid, "room.settings", {"ruleset": "dnd"})
        self.promote(HOST)
        self.pair({self.sid: READS}, ["encounter"])
        first_id = self.grant.split("/")[-1]
        first_token = self.token
        self.pair({self.sid: READS}, ["encounter"])
        host = "helper:" + first_id
        request = self.user.action(
            self.rid,
            "game.encounter_request",
            {"host": host, "cards": [], "brief": "仅给一位助手"},
        )
        self.assertNotIn("仅给一位助手", str(self.read()))
        selected = self.bot.api("/api/helper/read", token=first_token)
        self.assertIn("仅给一位助手", str(selected))
        draft = dict(
            request=request["id"],
            name="临时战斗",
            version=1,
            map=dict(version=1, name="街口", rows=["..", ".."]),
            units=[dict(name="守卫", at="A1", score=12)],
        )
        self.denied(403, self.act, "game.encounter_prepare", draft)
        self.token = first_token
        self.assertEqual(self.act("game.encounter_prepare", draft)["status"], "pending")

    def test_selection_needs_own_card_and_freeze_retracts_request(self):
        self.host.action(self.rid, "room.settings", {"ruleset": "coc"})
        self.promote(HOST)
        self.pair({self.sid: READS}, ["encounter"])
        self.host.action(
            self.rid,
            "game.card_create",
            {"id": self.sid, "seat": self.sid, "name": "私卡"},
        )
        self.denied(
            403,
            self.user.action,
            self.rid,
            "game.encounter_request",
            dict(host="helper", cards=[self.sid]),
        )
        self.user.api(
            self.grant + "/update",
            self.config({self.sid: [*READS, "ownCard"]}, ["encounter"]),
        )
        req = self.user.action(
            self.rid, "game.encounter_request", dict(host="helper", cards=[self.sid])
        )
        self.assertIn(req["id"], str(self.read()))
        self.host.action(self.rid, "room.settings", {"frozen": True})
        self.assertNotIn(req["id"], str(self.read()))
        self.assertNotIn("encounter", self.read()["actions"])
        self.denied(403, self.act, "game.encounter_prepare", {"request": req["id"]})
        self.host.action(self.rid, "room.settings", {"frozen": False})
        self.assertNotIn(req["id"], str(self.read()))

    def test_own_npc_action_needs_own_card_scope_and_no_dice_override(self):
        def command(op, **data):
            return self.host.action(self.rid, op, data)

        command("room.settings", ruleset="dnd")
        self.promote(HOST)
        self.pair({self.sid: READS}, ["encounterAct"])
        command("game.card_create", id="npc", seat=self.sid, name="守卫", npc=True)
        prepared = command(
            "game.encounter_prepare",
            version=1,
            name="测试交接",
            map=dict(version=1, name="门口", rows=["....."] * 3, fog=False),
            units=[
                dict(
                    card="npc",
                    at="A1",
                    score=20,
                    actions=[
                        dict(
                            name="秘密动作",
                            kind="damage",
                            check="none",
                            formula="1d4",
                            range=10,
                            area=dict(shape="radius", size=1),
                        )
                    ],
                ),
                dict(name="木人", at="D2", score=10, core={"HP": 30}),
            ],
        )
        command(
            "game.encounter_confirm", id=prepared["id"], revision=prepared["revision"]
        )
        command("game.mode", mode="combat")
        command("game.next")
        active = self.read()["views"][0]["game"]["encounters"]["active"]
        self.assertFalse(active["actors"])
        data = dict(
            id=active["id"],
            scene=active["scene"],
            actor=active["current"],
            turn=active["turn"],
            action=0,
            to="D2",
        )
        self.denied(403, self.act, "game.encounter_act", data)
        self.user.api(
            self.grant + "/update",
            self.config({self.sid: READS + ["ownCard"]}, ["encounterAct"]),
        )
        self.assertIn("秘密动作", str(self.read()))
        self.denied(403, self.act, "game.encounter_act", dict(data, formula="1d100"))
        self.denied(403, self.act, "game.encounter_roll", dict(id="fake"))
        with patch("game.secrets.randbelow", return_value=2):
            self.assertEqual(
                self.act("game.encounter_act", data), {"status": "resolved"}
            )
        self.assertEqual(
            next(
                c
                for c in self.host.api(self.path)["game"]["cards"]
                if c["name"] == "木人"
            )["core"]["HP"],
            27,
        )

    def test_encounter_allowlist(self):
        request = {
            "id": "r",
            "host": "helper",
            "owner": "me",
            "cards": ["one"],
            "brief": "伏击",
        }
        source = {
            "requests": [
                dict(request, extra="hidden"),
                dict(request, owner="other"),
                dict(request, cards=["two"]),
                dict(request, host="ai"),
            ],
            "drafts": ["hidden"],
            "templates": ["hidden"],
            "active": {
                "id": "b",
                "scene": "s",
                "turn": "t",
                "current": "a",
                "pending": ["hidden"],
                "actors": [
                    {"token": "a", "canAct": True, "actions": []},
                    {"token": "b", "canAct": False, "actions": ["hidden"]},
                ],
            },
        }
        cards = [{"id": "one"}]
        self.assertEqual(
            helpers._encounter_view(source, cards, "me", ["encounter"]),
            {"requests": [request]},
        )
        active = helpers._encounter_view(source, cards, "me", ["encounterAct"])
        self.assertEqual(list(active), ["active"])
        self.assertEqual(len(active["active"]["actors"]), 1)
        self.assertNotIn("hidden", json.dumps(active))

    def test_cli_protocol(self):
        parser = helper._parser()
        for args, expected in (
            (["list"], {"op": "list", "offset": 0}),
            (["search", "巷战"], {"op": "search", "q": "巷战", "offset": 0}),
            (["read", "a", "--offset", "1"], {"op": "read", "id": "a", "offset": 1}),
        ):
            self.assertEqual(
                helper._action(parser.parse_args(["library", *args])),
                ("library.query", expected),
            )
        examples = [
            line for line in helper.ENCOUNTER_HELP.splitlines() if line.startswith("{")
        ]
        self.assertEqual(len(examples), 2)
        for line in examples:
            with patch("sys.stdin", io.StringIO(line)):
                op, data = helper._action(parser.parse_args(["action", "--json"]))
                self.assertEqual({"op": op, "data": data}, json.loads(line))
