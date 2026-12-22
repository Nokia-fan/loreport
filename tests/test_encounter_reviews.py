"""Private, per-player encounter approvals on an isolated localhost server."""

import json
import unittest

import test_encounters as fixtures
from bridge import client
from integrations import mcp_stdio

REVIEW = "game.encounter_review"


class EncounterReviews(unittest.TestCase):
    human = fixtures.Encounters.human
    view = fixtures.Encounters.view
    rejected = fixtures.Encounters.rejected

    def setUp(self):
        fixtures.Encounters.setUp(self)
        self.human("room.settings", {"cardApproval": False})
        self.human("game.card_create", dict(id=self.kp, seat=self.kp, name="青岚"))
        self.human("seat.update", dict(seat=self.seat, role="kp"))
        self.human("seat.update", dict(seat=self.kp, role="pl"))
        guest, npc = self.cmd["units"]
        guest["supplement"] = fixtures.original()
        npc.update(hidden=True, name="暗哨")
        self.cmd["units"].append(
            dict(
                card=self.kp,
                score=13,
                side="party",
                at="B1",
                actions=[dict(name="雾针", kind="heal", check="none", formula="1d4")],
            )
        )
        self.request = dict(host=self.seat, cards=[self.kp, self.pc], brief="秘密委托")

    def plans(self, player=None):
        return self.view(player)["game"].get("encounters", {})

    def prepare(self, feedback=None):
        req = self.browser.action(self.room_id, "game.encounter_request", self.request)
        adapter = client.FileAdapter(self.root / req["id"])
        client.process_once(
            self.server, self.memory, adapter, self.owner["id"], self.policy
        )
        turn = mcp_stdio.next_wake(adapter.root)
        job = turn["job"]["id"]
        if feedback:
            self.assertIn(feedback, json.dumps(turn, ensure_ascii=False))
        draft = self.server.action(
            "game.encounter_prepare",
            dict(self.cmd, request=req["id"]),
            "draft-" + req["id"],
            job=job,
        )
        self.vote = dict(fixtures.pair(draft), part="cards", decision="accept")
        for op, data in [
            (REVIEW, self.vote),
            ("game.encounter_confirm", fixtures.pair(draft)),
        ]:
            with self.assertRaises(client.HTTPFailure) as denied:
                self.server.action(op, data, op + req["id"], job=job)
            self.assertEqual(403, denied.exception.status)
        self.server.action(
            "bridge.reply", dict(job=job, text="草案"), "done-" + req["id"]
        )

    def decide(self, player, status="waiting", **changes):
        result = player.action(self.room_id, REVIEW, dict(self.vote, **changes))
        self.assertEqual(status, result["status"])

    def test_separate_approvals_deploy_once(self):
        self.assertTrue(self.plans()["canRequest"])
        self.assertFalse(self.plans(self.pl)["canRequest"])
        self.rejected(403, self.pl, "game.encounter_request", self.request)
        self.prepare()
        (owner,) = self.plans()["reviews"]
        (guest,) = self.plans(self.pl)["reviews"]
        for row, seat, secret in [(owner, self.kp, "星弓"), (guest, self.pc, "雾针")]:
            self.assertEqual([seat], [card["card"] for card in row["cards"]])
            self.assertEqual(2, row["playersTotal"])
            for value in ("暗哨", "私密备注", secret):
                self.assertNotIn(value, json.dumps(row, ensure_ascii=False))
        self.assertEqual({"A2", "B1"}, {t["at"] for t in owner["map"]["tokens"]})
        self.assertNotIn("map", guest)
        self.rejected(403, self.pl, REVIEW, dict(self.vote, part="map"))
        self.rejected(400, self.pl, REVIEW, dict(self.vote, revision="stale"))
        self.decide(self.browser)
        self.rejected(400, self.browser, REVIEW, self.vote)
        self.assertEqual(1, self.plans(self.pl)["reviews"][0]["playersApproved"])
        self.decide(self.pl)
        self.assertFalse(self.view()["scenes"]["items"])
        self.decide(self.browser, "confirmed", part="map")
        self.rejected(400, self.browser, REVIEW, dict(self.vote, part="map"))
        self.assertEqual(1, len(self.view()["scenes"]["items"]))
        self.assertEqual("free", self.view()["game"]["mode"])
        self.assertFalse(self.plans()["reviews"])

    def test_nonparticipating_owner_only_reviews_map(self):
        self.cmd["units"].pop()
        self.request["cards"] = [self.pc]
        self.prepare()
        (review,) = self.plans()["reviews"]
        self.assertEqual([], review["cards"])
        self.assertEqual(1, review["playersTotal"])
        self.rejected(403, self.browser, REVIEW, self.vote)
        self.decide(self.browser, part="map")
        self.decide(self.pl, "confirmed")

    def test_rejection_is_private_and_resets_approvals(self):
        self.cmd["map"]["fog"] = True
        self.prepare()
        board = self.plans()["reviews"][0]["map"]
        self.assertEqual(["B1"], [token["at"] for token in board["tokens"]])
        self.assertIn("?", "".join(board["tactical"]["rows"]))
        self.decide(self.browser, part="map")
        self.rejected(400, self.browser, REVIEW, dict(self.vote, part="map"))
        reason = "请核对弓的魔力消耗"
        self.decide(self.pl, "rejected", decision="reject", reason=reason)
        self.assertNotIn(reason, json.dumps(self.view(), ensure_ascii=False))
        self.rejected(400, self.browser, REVIEW, self.vote)
        self.prepare(reason)
        self.assertFalse(self.plans()["reviews"][0]["mapApproved"])
        self.assertNotIn(reason, json.dumps(self.view(), ensure_ascii=False))

    def test_changed_card_blocks_remaining_votes(self):
        self.prepare()
        self.decide(self.pl)
        self.pl.action(self.room_id, "game.import", dict(card=self.pc, text="HP: 7"))
        self.assertTrue(self.plans()["reviews"][0]["blocked"])
        self.rejected(400, self.browser, REVIEW, self.vote)
        self.assertFalse(self.view()["scenes"]["items"])

    def test_ruleset_change_blocks_acceptance(self):
        self.prepare()
        self.decide(self.pl)
        self.human("seat.update", dict(seat=self.kp, role="kp"))
        self.human("room.settings", {"ruleset": "coc"})
        self.human("seat.update", dict(seat=self.kp, role="pl"))
        self.assertTrue(self.plans()["reviews"][0]["blocked"])
        self.rejected(400, self.browser, REVIEW, self.vote)
        self.decide(self.browser, "rejected", decision="reject")
        self.assertFalse(self.view()["scenes"]["items"])

    def check_host(self, role, permissions):
        self.prepare()
        self.human(
            "seat.update", dict(seat=self.pc, role=role, permissions=permissions)
        )
        self.assertFalse(self.plans().get("playerReview"))
        self.rejected(403, self.browser, REVIEW, self.vote)
        (draft,) = self.plans(self.pl)["drafts"]
        self.pl.action(self.room_id, "game.encounter_confirm", fixtures.pair(draft))
        self.assertEqual(1, len(self.view()["scenes"]["items"]))

    def test_observer_cannot_keep_old_approval(self):
        self.prepare()
        self.decide(self.pl)
        self.decide(self.browser)
        self.human("seat.update", dict(seat=self.pc, role="observer"))
        self.assertTrue(self.plans()["reviews"][0]["blocked"])
        self.assertFalse(self.plans(self.pl).get("reviews"))
        self.rejected(400, self.browser, REVIEW, dict(self.vote, part="map"))
        self.assertFalse(self.view()["scenes"]["items"])
        self.human("seat.update", dict(seat=self.pc, role="pl"))
        self.assertTrue(self.plans(self.pl)["reviews"][0]["blocked"])
        self.assertEqual(self.plans(self.pl)["reviews"][0]["playersApproved"], 0)

    def test_human_kp_takes_priority(self):
        self.check_host("kp", [])

    def test_assistant_needs_all_three_permissions(self):
        self.human(
            "seat.update",
            dict(seat=self.pc, role="assistant", permissions=["map", "combat"]),
        )
        self.assertTrue(self.plans()["canRequest"])
        self.check_host("assistant", ["map", "combat", "cards"])
