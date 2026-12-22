"""Room-level encounter and private drafting checks against an isolated localhost site."""

import base64
import json
import secrets
import unittest
from unittest.mock import patch
from urllib.error import HTTPError

import test_bridge_live as live
from bridge import client, wake_transports as wake
from integrations import mcp_stdio
from test_room import Player


def original(ruleset="dnd"):
    if ruleset == "dnd":
        return {"攻击": 8, "先攻": 6, "HP": 12, "HP_MAX": 20, "魔力": 3}
    return {"攻击": 68, "敏捷": 60, "HP": 8, "HP_MAX": 12, "魔力": 3}


def payload(card, ruleset="dnd"):
    actions = [
        dict(
            name="星弓",
            kind="damage",
            check=ruleset,
            formula="2d10+3",
            attribute="攻击",
            range=30,
            resource="魔力",
            cost=1,
            **({"bonus": -1} if ruleset == "coc" else {}),
        ),
        dict(name="春泉", kind="heal", check="none", slot="bonus", range=0, formula="1d4+4"),
        dict(name="雾锁", kind="control", check="manual", notes="等待主持判定"),
        dict(name="无公式", kind="damage", check="none", range=15),
    ]
    return dict(
        version=1,
        name="测试遭遇",
        notes="私密备注",
        map=dict(version=1, name="集市", rows=["....."] * 3, scale=5, unit="尺", fog=False),
        units=[
            dict(card=card, score=18, at="A2", side="party", actions=actions),
            dict(
                name="木人",
                score=11,
                at="D2",
                side="hostile",
                core={"HP": 30, "HP_MAX": 30, "AC": 12},
                actions=[dict(name="敲击", kind="damage", check="none", formula="1d4", range=20)],
            ),
        ],
    )


def pair(row):
    return {k: row[k] for k in ("id", "revision")}


class Encounters(unittest.TestCase):
    human = live.LiveBridgeTests.human

    def setUp(self):
        live.LiveBridgeTests.setUp(self)
        self.url = "/api/rooms/" + self.room_id
        self.pl = Player(self.browser.base)
        self.pl.api("/api/register", {"name": "旅人", "password": secrets.token_hex(18)})
        self.pl.api("/api/join", {"invite": self.view()["invite"]})
        self.pc = self.view(self.pl)["me"]["id"]
        self.human("room.settings", {"ruleset": "dnd"})
        self.human("game.card_create", {"id": self.pc, "seat": self.pc, "name": "行者"})
        self.human("game.import", {"card": self.pc, "text": "背景：我是游侠，带着祖传长弓。"})
        self.cmd = payload(self.pc)

    def view(self, player=None):
        return (player or self.browser).api(self.url)

    def rejected(self, code, actor, op, data, key=None):
        with self.assertRaises(HTTPError) as caught:
            actor.action(self.room_id, op, data, key)
        self.assertEqual(code, caught.exception.code)

    def start(self, rule="dnd", begin=True):
        self.human("room.settings", {"ruleset": rule})
        self.cmd["units"][0]["supplement"] = original(rule)
        draft = self.human("game.encounter_prepare", self.cmd)
        self.assertNotIn("私密备注", json.dumps(self.view(self.pl), ensure_ascii=False))
        self.assertFalse(self.view()["scenes"]["items"])
        self.assertFalse(self.view()["game"]["cards"][0]["core"])
        self.human("game.encounter_confirm", pair(draft))
        self.assertEqual("free", self.view()["game"]["mode"])
        if begin:
            self.human("game.mode", {"mode": "combat"})
            self.human("game.next", {})
        return draft

    def command(self, index=0):
        v = self.view()
        active = v["game"]["encounters"]["active"]
        tokens = v["scenes"]["items"][0]["tokens"]
        hero, foe = tokens
        return dict(
            id=active["id"],
            scene=active["scene"],
            actor=hero["id"],
            target=foe["id"],
            turn=active["turn"],
            action=index,
        )

    def play(self, data, key=None):
        return self.pl.action(self.room_id, "game.encounter_act", data, key)

    def test_real_http_settlement_once_and_authority(self):
        self.start()
        cmd = self.command()
        self.rejected(403, self.browser, "game.encounter_act", cmd)
        self.rejected(400, self.pl, "game.encounter_act", dict(cmd, formula="20d10"))
        self.rejected(400, self.pl, "game.encounter_act", dict(cmd, to="E1"))
        cmd["to"] = "D2"
        with patch("game._dnd_check", return_value=(18, [{"chosen": 10, "modifier": 8, "values": [10]}])):
            result = self.play(cmd, "one")
        self.assertEqual("resolved", result["status"])
        self.assertEqual(result, self.play(cmd, "one"))
        self.rejected(400, self.pl, "game.encounter_act", cmd)
        self.rejected(400, self.pl, "game.encounter_act", dict(cmd, action=1), "one")
        game = self.view()["game"]
        pc, foe = game["cards"]
        self.assertEqual(pc["core"]["魔力"], 2)
        self.assertEqual(foe["core"]["HP"], 30 - result["amount"])
        self.assertEqual(len(game["rolls"]), 2)
        self.assertFalse(game["ended"])
        self.assertTrue(all(r["autoSettled"] for r in game["rolls"]))
        self.assertIsNone(self.view(self.pl)["game"]["rolls"][0]["target"])
        self.rejected(400, self.browser, "game.settle", dict(card=foe["id"], roll=result["rolls"][-1]))
        self.assertEqual(len(self.view()["scenes"]["items"][0]["effects"]), 1)
        self.rejected(400, self.pl, "game.encounter_act", dict(cmd, action=1))
        healed = self.play(dict(cmd, action=1, target=cmd["actor"], to="A2"))
        self.assertEqual(self.view()["game"]["cards"][0]["core"]["HP"], 12 + healed["amount"])
        self.human("game.next", {})
        npc = self.command()
        fired = dict(npc, actor=npc["target"], target=npc["actor"])
        self.rejected(403, self.pl, "game.encounter_act", fired)
        self.assertEqual("resolved", self.human("game.encounter_act", fired)["status"])
        self.assertEqual(4, len(self.view()["game"]["rolls"]))

    def test_coc_miss_penalty_cost_and_dead_target(self):
        self.cmd = payload(self.pc, "coc")
        self.start("coc")
        with patch("game._coc_roll", return_value=(88, [{"bonus": -1}])) as roll:
            result = self.play(self.command())
            roll.assert_called_once_with(-1)
        self.assertEqual(result["status"], "miss")
        pc, foe = self.view()["game"]["cards"]
        self.assertEqual((pc["core"]["魔力"], foe["core"]["HP"]), (2, 30))
        self.assertEqual(len(result["rolls"]), 1)
        self.human("game.next", {})
        self.human("game.next", {})
        self.human("game.change", {"card": self.pc, "change": dict(kind="core", key="魔力", value=0)})
        self.rejected(400, self.pl, "game.encounter_act", self.command())
        self.assertEqual(len(self.view()["game"]["rolls"]), 1)

    def test_manual_slot_cancel_and_suspend_before_deletion(self):
        self.start()
        cmd = self.command(2)
        manual = self.play(cmd)
        self.assertEqual(manual["status"], "manual")
        self.assertEqual(self.view()["game"]["rolls"], [])
        self.assertNotIn("pending", self.view(self.pl)["game"]["encounters"]["active"])
        rule = dict(id=cmd["id"], request=manual["request"], decision="cancel")
        self.rejected(403, self.pl, "game.encounter_rule", rule)
        self.human("game.encounter_rule", rule)
        missing = self.play(dict(cmd, action=3))
        self.assertEqual("manual", missing["status"])
        self.assertEqual(self.view()["game"]["cards"][0]["core"]["魔力"], 3)
        self.human("game.mode", {"mode": "free"})
        self.rejected(400, self.browser, "scene.delete", {"scene": cmd["scene"]})
        self.human("scene.tactical", dict(self.cmd["map"], activate=True))
        self.assertEqual(self.view()["game"]["encounters"]["active"]["pending"][0]["id"], missing["request"])
        self.human("game.encounter_rule", dict(rule, request=missing["request"], decision="resolved"))
        self.human("scene.delete", {"scene": cmd["scene"]})

    def test_reaction_and_ruleset_switch_never_replay(self):
        self.start()
        original_cmd = self.command()
        self.human("game.reaction", {"seat": self.pc, "reason": "临时应对"})
        reaction = self.command()
        self.assertNotEqual(reaction["turn"], original_cmd["turn"])
        self.assertEqual(self.play(reaction)["status"], "manual")
        self.human("game.reaction", {"complete": True})
        self.rejected(400, self.pl, "game.encounter_act", reaction)
        self.human("room.settings", {"ruleset": "coc"})
        self.rejected(400, self.pl, "game.encounter_act", self.command())
        self.assertFalse(self.view()["game"]["rolls"])

    def test_hidden_target_and_obstacles(self):
        self.cmd["units"][1]["hidden"] = True
        self.start()
        self.assertNotIn("木人", json.dumps(self.view(self.pl), ensure_ascii=False))
        self.rejected(403, self.pl, "game.encounter_act", self.command())
        self.assertFalse(self.view()["game"]["rolls"])

    def test_no_shooting_through_wall_and_cover_requires_gm(self):
        self.cmd["map"]["rows"] = [".....", ".#...", "....."]
        self.start()
        cmd = self.command()
        self.rejected(400, self.pl, "game.encounter_act", cmd)
        self.human("scene.settings", dict(scene=cmd["scene"], tiles={"B2": "+"}))
        self.assertEqual("manual", self.play(cmd)["status"])
        self.assertEqual(self.view()["game"]["rolls"], [])

    def test_confirm_stale_foreign_and_invalid(self):
        self.rejected(403, self.pl, "game.encounter_prepare", self.cmd)
        bad = payload(self.pc)
        bad["units"][1]["at"] = "A2"
        self.rejected(400, self.browser, "game.encounter_prepare", bad)
        self.assertEqual(self.view()["game"]["encounters"].get("drafts", []), [])
        preview = self.human("game.encounter_prepare", self.cmd)
        self.rejected(403, self.pl, "game.encounter_confirm", pair(preview))
        self.rejected(400, self.browser, "game.encounter_confirm", dict(pair(preview), revision="stale"))
        other = self.browser.api("/api/rooms", {"name": "另一个团", "ruleset": "dnd"})["id"]
        for op, data in [("prepare", self.cmd), ("confirm", pair(preview))]:
            with self.assertRaises(HTTPError) as err:
                self.browser.action(other, "game.encounter_" + op, data)
            self.assertEqual(err.exception.code, 400)
        self.human("game.change", {"card": self.pc, "change": dict(kind="core", key="生命", value=12)})
        self.rejected(400, self.browser, "game.encounter_confirm", pair(preview))
        self.assertFalse(self.view()["game"]["initiative"])
        bad = payload(self.pc)
        bad["units"][0]["supplement"] = {"生命": 55}
        self.rejected(400, self.browser, "game.encounter_prepare", bad)
        self.assertEqual(self.view()["game"]["cards"][0]["core"], {"生命": 12})

    def test_no_initiative_uses_card_or_requests_review(self):
        for unit in self.cmd["units"]:
            unit.pop("score")
        pending = self.human("game.encounter_prepare", self.cmd)
        self.rejected(400, self.browser, "game.encounter_confirm", pair(pending))
        self.cmd["units"][1]["core"]["敏捷"] = 14
        self.start(begin=False)
        g = self.view()["game"]
        self.assertEqual(len(g["rolls"]), 2)
        self.assertEqual({r["detail"][0]["modifier"] for r in g["rolls"]}, {2, 6})
        self.assertEqual({r["total"] for r in g["rolls"]}, {u["score"] for u in g["initiative"]})

    def test_coc_initiative_and_card_fallback(self):
        actions = [dict(name="叮铃", kind="control", check="manual")]
        self.human(
            "game.change",
            dict(
                card=self.pc,
                change=dict(kind="archive", key="战棋动作", value=json.dumps(actions, ensure_ascii=False)),
            ),
        )
        self.cmd = payload(self.pc, "coc")
        self.cmd["units"][0].pop("actions")
        for row in self.cmd["units"]:
            row.pop("score")
        self.cmd["units"][1]["core"]["敏捷"] = 12
        self.start("coc")
        g = self.view(self.pl)["game"]
        self.assertEqual(g["rolls"], [])
        self.assertEqual([u["score"] for u in g["initiative"]], [60, 12])
        self.assertEqual(g["encounters"]["active"]["actors"][0]["actions"][0]["name"], "叮铃")

    def request(self, permissions=None):
        self.human(
            "seat.update",
            dict(
                seat=self.seat,
                role="assistant",
                permissions=permissions or ["cards", "map", "combat", "modules"],
            ),
        )
        return self.human("game.encounter_request", dict(host=self.seat, cards=[self.pc], brief="隐藏申请"))

    def test_private_job_act_exclusivity_and_draft_only(self):
        req = self.request()
        self.assertNotIn("隐藏申请", json.dumps(self.view(self.pl), ensure_ascii=False))
        self.human("game.card_create", dict(id="other", name="未选中的秘密卡", npc=True))
        adapter = client.FileAdapter(self.root / "draft-test", strict_access=True)
        client.process_once(self.server, self.memory, adapter, self.owner["id"], self.policy)
        turn = mcp_stdio.next_wake(adapter.root)
        self.assertIsNotNone(turn)
        raw = wake._prompt(turn).decode()
        self.assertIn("隐藏申请", raw)
        self.assertNotIn("未选中的秘密卡", raw)
        self.assertNotIn(
            "未选中的秘密卡", json.dumps(mcp_stdio.tool(adapter.root, "next_turn", {}), ensure_ascii=False)
        )
        with self.assertRaises(wake.WakeTransportError):
            wake._prompt(turn, public_only=True)
        from bridge import deepseek_qq

        self.assertIsNone(deepseek_qq.public_material(turn))
        job = turn["job"]["id"]
        with self.assertRaises(client.HTTPFailure) as denied:
            self.server.action("scene.tactical", self.cmd["map"], "not-allowed", job=job)
        self.assertEqual(denied.exception.status, 403)
        with self.assertRaises(client.HTTPFailure):
            self.server.action("game.encounter_prepare", dict(self.cmd, request="bad"), "bad", job=job)
        draft = self.server.action(
            "game.encounter_prepare", dict(self.cmd, request=req["id"]), "draft", job=job
        )
        with self.assertRaises(client.HTTPFailure):
            self.server.action("game.encounter_confirm", pair(draft), "forbidden", job=job)
        self.server.action("bridge.reply", dict(job=job, text="绝密的原文不能发出"), "done")
        self.assertFalse(self.view()["scenes"]["items"])
        self.assertFalse(self.server.state()["jobs"])
        self.assertNotIn("绝密的原文", json.dumps(self.view()["events"], ensure_ascii=False))
        self.assertEqual(len(self.view()["game"]["encounters"]["drafts"]), 1)

    def test_private_job_follows_library_revision_then_cancels_and_freezes(self):
        req = self.request()
        first = self.server.state()["jobs"][0]["id"]
        self.browser.api(
            self.url + "/library/import",
            dict(version="0", files=[dict(path="线索.md", base64=base64.b64encode(b"new").decode())]),
        )
        second = self.server.state()["jobs"][0]["id"]
        self.assertNotEqual(first, second)
        self.human("game.encounter_cancel", {"id": req["id"]})
        self.assertEqual(self.server.state()["jobs"], [])
        self.request()
        self.human("room.settings", dict(frozen=True))
        self.assertEqual(self.server.state()["jobs"], [])
        self.assertEqual(self.view()["game"]["encounters"]["requests"], [])

    def test_template_approval_checks_actor_permissions_and_card_scope(self):
        self.human("seat.update", dict(seat=self.pc, role="assistant", permissions=["cards", "combat"]))
        self.rejected(403, self.pl, "game.encounter_prepare", self.cmd)
        self.human(
            "seat.update", dict(seat=self.pc, role="assistant", permissions=["cards", "combat", "map"])
        )
        pending = self.pl.action(self.room_id, "game.encounter_prepare", self.cmd)
        self.human("seat.update", dict(seat=self.pc, role="assistant", permissions=["map", "combat"]))
        self.assertNotIn("drafts", self.view(self.pl)["game"].get("encounters", {}))
        self.rejected(403, self.pl, "game.encounter_confirm", pair(pending))
