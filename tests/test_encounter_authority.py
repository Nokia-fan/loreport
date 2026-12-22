"""Approval, access changes and resumed actions through the local bridge and real HTTP API."""

from unittest import TestCase
from unittest.mock import patch

from bridge import client
from storage import load_room
import test_encounter_runtime as rt
from test_encounters import pair, payload


class GateTests(TestCase):
    human = rt.RuntimeTests.human
    view = rt.RuntimeTests.view
    rejected = rt.RuntimeTests.rejected
    setUp = rt.RuntimeTests.setUp
    setup_board = rt.RuntimeTests.setup_board
    next = rt.RuntimeTests.next
    tokens = rt.RuntimeTests.tokens
    plans = rt.RuntimeTests.plans
    active = rt.RuntimeTests.active
    request = rt.RuntimeTests.request
    player = rt.RuntimeTests.player
    action = rt.RuntimeTests.action
    core = rt.RuntimeTests.core

    def gmjob(self, draft=False):
        self.human(
            "seat.update", dict(seat=self.seat, role="kp", draft=draft, wake="manual")
        )
        self.human("ai.wake", dict(seat=self.seat))
        return self.server.state()["jobs"][0]["id"]

    def shots(self):
        tokens, active = self.tokens(), self.active()
        return dict(
            id=active["id"],
            scene=active["scene"],
            actor=tokens[1]["id"],
            turn=active["turn"],
            action=0,
            to="A2",
        )

    def test_ai_draft_approval_with_end_turn_commits_prompt(self):
        self.player("auto", enabled=False)
        self.setup_board(opponents=[rt.spell()])
        self.next()
        job = self.gmjob(draft=True)
        for i, (op, data) in enumerate(
            [("game.encounter_act", self.shots()), ("game.end_turn", {})]
        ):
            self.assertEqual(
                self.server.action(op, data, "op" + str(i), job=job), {"staged": True}
            )
        self.assertEqual(
            self.server.action("bridge.reply", dict(job=job, text="早已全部结算"), "r"),
            {"draftPending": True},
        )
        self.assertFalse(self.active()["waiting"])
        self.human("ai.draft", dict(id=job, approve=True))
        self.assertTrue(self.active()["waiting"])
        self.assertFalse(self.view()["game"]["ended"])
        self.assertFalse(any("早已全部" in ev["text"] for ev in self.view()["events"]))
        req = self.request("save")
        self.player("roll", id=req["id"])
        self.assertFalse(self.view()["game"]["ended"])
        self.assertEqual(self.core(1)["法术位"], 1)

    def test_ai_wait_does_not_allow_early_deferred_close_or_claim_success(self):
        self.player("auto", enabled=False)
        self.setup_board(opponents=[rt.spell()])
        self.next()
        job = self.gmjob()
        result = self.server.action(
            "game.encounter_act", self.shots(), "spell", job=job
        )
        self.assertEqual(result, {"status": "waiting"})
        with self.assertRaises(client.HTTPFailure):
            self.server.action("game.end_turn", {}, "end", job=job)
        self.server.action("bridge.reply", dict(job=job, text="提前宣布扣血"), "r")
        self.assertFalse(any("提前宣布" in ev["text"] for ev in self.view()["events"]))
        self.assertTrue(self.active()["waiting"])
        self.player("roll", id=self.request("save")["id"])
        self.assertFalse(self.view()["game"]["ended"])

    def test_stale_receipt_hidden_after_demotion(self):
        self.setup_board()
        self.next()
        self.human(
            "seat.update",
            dict(
                seat=self.pc, role="assistant", permissions=["map", "combat", "cards"]
            ),
        )
        cmd = self.shots()
        del cmd["to"]
        cmd["target"] = self.tokens()[0]["id"]
        answer = self.pl.action(self.room_id, "game.encounter_act", cmd, "npc-roll")
        self.assertTrue(answer["rolls"])
        self.human("seat.update", dict(seat=self.pc, role="observer", permissions=[]))
        self.assertFalse(self.view(self.pl)["game"]["rolls"])
        self.assertEqual(
            self.pl.action(self.room_id, "game.encounter_act", cmd, "npc-roll"),
            {"accepted": True},
        )
        self.assertEqual(len(self.view()["game"]["rolls"]), 1)

    def test_pending_dice_invalidate_after_seat_change_or_reassignment(self):
        self.player("auto", enabled=False)
        self.setup_board()
        self.action()
        req = self.request("attack")
        self.rejected(400, self.browser, "room.settings", dict(ruleset="custom"))
        self.human("seat.update", dict(seat=self.pc, role="observer"))
        self.human("seat.update", dict(seat=self.pc, role="pl"))
        self.assertFalse(self.active()["waiting"])
        self.rejected(400, self.pl, "game.encounter_roll", dict(id=req["id"]))
        self.assertFalse(self.view()["game"]["rolls"])
        self.assertFalse(self.active()["actors"][0]["used"])

    def test_ai_only_hides_private_npc_and_keeps_pending_supplements_local(self):
        self.human(
            "game.card_create", dict(id="guard", name="隐藏哨兵", npc=True, seat=None)
        )
        self.human("seat.update", dict(seat=self.seat, role="kp", wake="manual"))
        self.human("seat.update", dict(seat=self.kp, role="pl"))
        self.human("ai.wake", dict(seat=self.seat))
        job = self.server.state()["jobs"][0]["id"]
        prop = payload("guard")
        prop["units"] = prop["units"][:1]
        prop["units"][0]["supplement"] = {"HP": 30, "魔力": 3}
        draft = self.server.action("game.encounter_prepare", prop, "d", job=job)
        self.server.action("bridge.reply", dict(job=job, text="准备中"), "r")
        self.assertEqual(self.plans()["reviews"][0]["map"]["tokens"], [])
        self.assertNotIn("隐藏哨兵", str(self.view()))
        result = self.human(
            "game.encounter_review", dict(pair(draft), part="map", decision="accept")
        )
        self.assertEqual(result["status"], "confirmed")
        self.assertNotIn("隐藏哨兵", str(self.view()))
        with self.app.db.transaction(False) as con:
            game = load_room(con, self.room_id)["game"]
            self.assertFalse(game["cards"]["guard"]["core"])
            (ref,) = game["encounters"]["active"]["bindings"].values()
            self.assertEqual(ref["localCore"], {"HP": 30, "魔力": 3})

    def test_no_archiving_while_waiting(self):
        self.player("auto", enabled=False)
        self.setup_board(opponents=[rt.spell()])
        self.next()
        job = self.gmjob()
        self.assertEqual(
            self.server.action("game.encounter_act", self.shots(), "act", job=job)[
                "status"
            ],
            "waiting",
        )
        with self.assertRaises(client.HTTPFailure):
            self.server.action("room.archive", {"archived": True}, "archive", job=job)
        self.rejected(400, self.browser, "room.archive", {"archived": True})
        self.server.action("bridge.reply", dict(job=job, text="尚未结束"), "reply")
        self.assertFalse(self.view()["archived"])
        self.player("roll", id=self.request("save")["id"])
        self.assertFalse(self.active()["waiting"])

    def check_late_reply(self, abort):
        self.player("auto", enabled=False)
        self.setup_board(opponents=[rt.spell()])
        self.next()
        job = self.gmjob()
        self.assertTrue(
            self.server.action("game.end_turn", {}, "end", job=job)["staged"]
        )
        self.assertTrue(
            self.server.action("room.archive", {"archived": True}, "pre", job=job)[
                "staged"
            ]
        )
        self.assertEqual(
            self.human("game.encounter_act", self.shots())["status"], "waiting"
        )
        if abort:
            self.human(
                "game.encounter_abort",
                dict(id=self.active()["id"], turn=self.active()["turn"]),
            )
        else:
            self.player("roll", id=self.request("save")["id"])
        with self.assertRaises(client.HTTPFailure):
            self.server.action("game.end_turn", {}, "again", job=job)
        self.server.action("bridge.reply", dict(job=job, text="过期收尾"), "r")
        self.assertFalse(self.view()["archived"])
        self.assertFalse(self.view()["game"]["ended"])
        self.assertFalse(self.active()["waiting"])
        self.assertNotIn("过期收尾", str(self.view()["events"]))

    def test_late_close_after_player_roll(self):
        self.check_late_reply(False)

    def test_late_close_after_host_cancel(self):
        self.check_late_reply(True)

    def test_noncombatant_leaving_does_not_cancel_initiative(self):
        from test_room import Player

        other = Player(self.browser.base)
        other.api(
            "/api/register", dict(name="旁听旅人", password="local-encounter-fixture")
        )
        other.api("/api/join", dict(invite=self.view()["invite"]))
        other.action(self.room_id, "game.encounter_auto", dict(enabled=False))
        self.player("auto", enabled=False)
        self.cmd["units"][0].pop("score")
        draft = self.setup_board(deploy=False)
        self.human("game.encounter_confirm", pair(draft))
        req = self.request("initiative")
        other.action(self.room_id, "room.leave", {})
        self.assertEqual(self.request("initiative"), req)
        self.assertEqual(self.player("roll", id=req["id"])["status"], "confirmed")

    def test_bound_initiative_cannot_be_reset_by_legacy_batch_button(self):
        self.setup_board()
        units = self.view()["game"]["initiative"]
        self.rejected(
            400,
            self.browser,
            "game.initiative_auto",
            dict(ids=[u["id"] for u in units]),
        )
        self.assertEqual(self.view()["game"]["initiative"], units)
        self.assertFalse(self.view()["game"]["rolls"])

    def test_replaced_concentration_on_successful_save(self):
        lock = rt.stasis()
        lock["effect"]["concentration"] = True
        self.setup_board(actions=[rt.web(), lock])
        self.action(to="B1")
        self.assertEqual(len(self.active()["zones"]), 1)
        self.next(2)
        with patch("game.secrets.randbelow", return_value=19):
            self.assertEqual(self.action(1)["status"], "miss")
        self.assertFalse(self.active()["zones"])
        self.assertEqual(self.core()["魔力"], 1)

    def test_web_respects_size(self):
        self.cmd["map"].update(rows=["......"] * 4)
        self.cmd["units"][1].update(size=2)
        cast = rt.web()
        cast["effect"]["maxSize"] = 1
        self.setup_board(actions=[cast])
        self.action(to="D2")
        self.next()
        self.assertFalse(self.active()["effects"])
        self.assertFalse(self.view()["game"]["rolls"])

    def test_zone_cannot_cover_unreachable_behind_wall(self):
        self.cmd["map"]["rows"] = ["..#.."] * 3
        cast = rt.web()
        cast["area"]["size"] = 3
        self.setup_board(actions=[cast])
        self.assertEqual(self.action(to="B1")["status"], "manual")
        self.assertFalse(self.active()["zones"])
        self.assertEqual(self.core()["魔力"], 3)

    def test_ambiguous_cover_on_dex_control_needs_host(self):
        self.cmd["map"]["rows"] = ["..+.."] * 3
        self.setup_board(actions=[dict(rt.stasis(), attribute="敏捷豁免")])
        self.assertEqual(self.action()["status"], "manual")
        self.assertFalse(self.view()["game"]["rolls"])
        self.assertEqual(self.core()["魔力"], 3)
