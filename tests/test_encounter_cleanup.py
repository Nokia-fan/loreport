"""Room-local template retention on the real temporary room and bridge."""

import json
import time
import unittest
from unittest.mock import patch
from urllib.error import HTTPError

from bridge import client, wake_transports
from integrations import mcp_stdio
from storage import load_room
import test_encounter_reviews as reviews
import test_encounters as fx


class TemplateCleanupTests(unittest.TestCase):
    human = fx.Encounters.human
    view = fx.Encounters.view
    rejected = fx.Encounters.rejected
    setUp = fx.Encounters.setUp

    def plans(self, player=None):
        return self.view(player)["game"]["encounters"]

    def prepare(self):
        return self.human("game.encounter_prepare", self.cmd)

    def confirm(self):
        draft = self.prepare()
        self.human("game.encounter_confirm", fx.pair(draft))
        return self.plans()["templates"][-1]

    def test_human_room_full_before_initiative_owner_can_make_space(self):
        with patch("encounters.MAX_PLANS", 2):
            first = self.confirm()
            current = self.confirm()
            self.human(
                "game.change",
                dict(card=self.pc, change=dict(kind="core", key="先攻", value=8)),
            )
            self.cmd["units"][0].pop("score")
            self.pl.action(self.room_id, "game.encounter_auto", dict(enabled=False))
            draft = self.prepare()
            with self.assertRaisesRegex(ValueError, "模板"):
                self.human("game.encounter_confirm", fx.pair(draft))
            self.assertFalse(self.plans().get("starting"))
            self.assertFalse(self.view()["game"]["rolls"])
            self.assertFalse(self.plans()["templateStorage"]["automatic"])
            self.rejected(400, self.browser, "game.encounter_discard", fx.pair(current))
            self.rejected(403, self.pl, "game.encounter_discard", fx.pair(first))
            self.human("game.encounter_discard", fx.pair(first))
            result = self.human("game.encounter_confirm", fx.pair(draft))
            self.assertEqual(result["stage"], "initiative")
            (req,) = self.plans(self.pl)["rollRequests"]
            self.assertEqual(
                self.pl.action(self.room_id, "game.encounter_roll", dict(id=req["id"]))[
                    "status"
                ],
                "confirmed",
            )

    def test_cancelled_initiative_keeps_templates_and_can_clear_old_slot(self):
        with patch("encounters.MAX_PLANS", 2):
            self.human("seat.update", dict(seat=self.seat, role="kp"))
            first, second = self.confirm(), self.confirm()
            self.human(
                "game.change",
                dict(card=self.pc, change=dict(kind="core", key="先攻", value=7)),
            )
            self.cmd["units"][0].pop("score")
            self.pl.action(self.room_id, "game.encounter_auto", dict(enabled=False))
            draft = self.prepare()
            self.human("game.encounter_confirm", fx.pair(draft))
            start = self.plans()["starting"]
            self.human("game.encounter_abort", dict(id=start["id"], turn=start["turn"]))
            self.assertEqual(self.plans()["templates"], [first, second])
            self.human("game.encounter_confirm", fx.pair(draft))
            # A previously queued initiative can no longer auto-clean if AI is frozen.
            self.human("room.settings", dict(frozen=True))
            self.assertFalse(self.plans()["templateStorage"]["automatic"])
            self.rejected(400, self.browser, "game.encounter_discard", fx.pair(draft))
            self.rejected(400, self.browser, "game.encounter_discard", fx.pair(second))
            self.human("game.encounter_discard", fx.pair(first))
            (req,) = self.plans(self.pl)["rollRequests"]
            result = self.pl.action(
                self.room_id, "game.encounter_roll", dict(id=req["id"])
            )
            self.assertEqual(result["status"], "confirmed")
            self.assertEqual(self.plans()["templates"][0]["id"], second["id"])

    def test_busy_keeper_cannot_retarget_owner_order_when_catalog_changes(self):
        with patch("encounters.MAX_PLANS", 2):
            self.human("seat.update", dict(seat=self.seat, role="kp", wake="mention"))
            first, second = self.confirm(), self.confirm()
            self.browser.action(
                self.room_id,
                "chat.send",
                dict(channel="ic", text="清理旧模板", mentions=[self.seat]),
            )
            (job,) = self.server.state()["jobs"]
            self.assertEqual(job["templateCleanup"], fx.pair(first))
            self.human("game.encounter_discard", fx.pair(first))
            latest = self.confirm()
            self.assertNotIn("templateCleanup", self.server.state()["jobs"][0])
            for record in (first, second):
                with self.assertRaises(client.HTTPFailure):
                    self.server.action(
                        "game.encounter_discard",
                        fx.pair(record),
                        "late-" + record["id"],
                        job=job["id"],
                    )
            self.assertEqual(self.plans()["templates"], [second, latest])

    def test_owner_pl_without_host_rights_sees_only_public_labels(self):
        self.cmd["name"] = "主持的秘密标题"
        self.cmd["units"][1]["hidden"] = True
        first = self.confirm()
        current = self.confirm()
        draft = self.prepare()
        self.human("seat.update", dict(seat=self.pc, role="kp"))
        self.human("seat.update", dict(seat=self.kp, role="pl"))
        data = self.plans()
        self.assertFalse(data.get("playerReview"))
        self.assertNotIn("templates", data)
        self.assertNotIn("drafts", data)
        storage = data["templateStorage"]
        self.assertEqual(storage["count"], 2)
        (choice,) = storage["inactive"]
        self.assertEqual(fx.pair(choice), fx.pair(first))
        self.assertEqual(choice["sceneName"], "集市")
        for value in ("主持的秘密标题", "木人", "私密备注", "敲击", "星弓"):
            self.assertNotIn(value, json.dumps(storage, ensure_ascii=False))
        self.rejected(403, self.browser, "game.encounter_confirm", fx.pair(draft))
        self.rejected(403, self.browser, "game.encounter_discard", fx.pair(draft))
        self.rejected(400, self.browser, "game.encounter_discard", fx.pair(current))
        self.rejected(
            400,
            self.browser,
            "game.encounter_discard",
            dict(fx.pair(first), revision="stale"),
        )
        self.rejected(
            400, self.browser, "game.encounter_discard", dict(fx.pair(first), all=True)
        )
        other = self.browser.api("/api/rooms", dict(name="隔壁团", ruleset="dnd"))["id"]
        with self.assertRaises(HTTPError) as exc:
            self.browser.action(other, "game.encounter_discard", fx.pair(first))
        self.assertEqual(exc.exception.code, 400)
        before = self.view()
        for _ in range(2):
            reply = self.browser.action(
                self.room_id, "game.encounter_discard", fx.pair(first), "owner-clean"
            )
            self.assertEqual(reply, {"status": "discarded"})
        after = self.view()
        self.assertEqual(after["scenes"], before["scenes"])
        for key in ("cards", "rolls", "initiative", "ledger"):
            self.assertEqual(after["game"][key], before["game"][key])
        self.assertEqual(self.plans()["templateStorage"]["count"], 1)
        self.assertEqual(self.plans(self.pl)["drafts"][0]["id"], draft["id"])
        self.assertEqual(self.plans()["active"]["id"], current["id"])

    def test_owner_helper_may_speak_but_not_issue_a_cleanup_order(self):
        self.human("seat.update", dict(seat=self.seat, role="kp"))
        self.human("seat.update", dict(seat=self.kp, role="pl"))
        grant = self.browser.api(
            "/api/helpers",
            dict(room=self.room_id, name="代发", reads={}, actions=["ic"]),
        )
        token = self.browser.api("/api/helper/pair", dict(code=grant["code"]))["token"]

        def speak(text):
            return self.browser.api(
                "/api/helper/action",
                dict(
                    id=text,
                    op="chat.send",
                    data=dict(channel="ic", text=text, mentions=[self.seat]),
                ),
                token,
            )

        for text in ("清理旧模板", "＠Bot 请清理旧模板！"):
            with self.assertRaises(HTTPError) as err:
                speak(text)
            self.assertEqual(err.exception.code, 403)
        self.assertEqual(speak("今天不清理旧模板"), {"accepted": True})

    def test_nonowner_and_observer_have_no_maintenance_controls(self):
        first = self.confirm()
        self.confirm()
        self.assertNotIn("templateStorage", self.plans(self.pl))
        self.human("seat.update", dict(seat=self.pc, role="kp"))
        self.human("seat.update", dict(seat=self.kp, role="observer"))
        self.assertNotIn("templateStorage", self.plans())
        self.rejected(403, self.browser, "game.encounter_discard", fx.pair(first))


class HostedRetentionTests(unittest.TestCase):
    human = reviews.EncounterReviews.human
    view = reviews.EncounterReviews.view
    rejected = reviews.EncounterReviews.rejected
    setUp = reviews.EncounterReviews.setUp
    prepare = reviews.EncounterReviews.prepare
    plans = reviews.EncounterReviews.plans
    decide = reviews.EncounterReviews.decide

    def approve(self, status="confirmed"):
        self.prepare()
        self.decide(self.pl)
        self.decide(self.browser)
        self.decide(self.browser, status, part="map")
        self.cmd["units"][0].pop("supplement", None)

    def stored(self):
        with self.app.db.transaction(False) as con:
            return load_room(con, self.room_id)["game"]["encounters"]["templates"]

    def test_thirteenth_manual_initiative_deletes_only_oldest_after_success(self):
        for _ in range(12):
            self.approve()
        previous = list(self.stored())
        self.assertEqual(len(previous), 12)
        self.assertEqual(self.plans()["templateStorage"]["count"], 12)
        self.assertTrue(self.plans()["templateStorage"]["automatic"])
        self.assertNotIn("templateStorage", self.plans(self.pl))
        self.cmd["units"][0].pop("score")
        self.pl.action(self.room_id, "game.encounter_auto", dict(enabled=False))
        self.approve("waiting")
        self.assertEqual(list(self.stored()), previous)
        (req,) = self.plans(self.pl)["rollRequests"]
        for _ in range(2):
            reply = self.pl.action(
                self.room_id,
                "game.encounter_roll",
                dict(id=req["id"]),
                "last-initiative",
            )
            self.assertEqual(reply["status"], "confirmed")
        now = list(self.stored())
        self.assertEqual(now, previous[1:] + [reply["id"]])
        self.assertEqual(len(self.view()["scenes"]["items"]), 13)
        self.assertEqual(len(self.view(self.pl)["game"]["rolls"]), 1)
        self.assertFalse(self.plans().get("starting"))
        self.assertFalse(self.plans()["active"]["waiting"])
        self.assertEqual(self.view()["game"]["mode"], "free")

    def test_rejection_and_failed_map_do_not_evict(self):
        with patch("encounters.MAX_PLANS", 2):
            self.approve()
            self.approve()
            previous = list(self.stored())
            self.prepare()
            self.decide(self.browser, "rejected", part="map", decision="reject")
            self.assertEqual(list(self.stored()), previous)
            self.prepare()
            self.decide(self.pl)
            self.decide(self.browser)
            with patch("encounters.scenes.apply", side_effect=ValueError("场景已满")):
                self.rejected(
                    400, self.browser, reviews.REVIEW, dict(self.vote, part="map")
                )
            self.assertEqual(list(self.stored()), previous)
            self.decide(self.browser, "confirmed", part="map")
            self.assertEqual(list(self.stored())[:-1], previous[1:])

    def test_owner_manual_cleanup_at_capacity_and_ai_cannot_delete_current(self):
        with patch("encounters.MAX_PLANS", 2):
            self.approve()
            self.approve()
            inactive, active = self.stored().values()
            self.human("ai.wake", dict(seat=self.seat))
            job = self.server.state()["jobs"][0]["id"]
            with self.assertRaises(client.HTTPFailure):
                self.server.action(
                    "game.encounter_discard", fx.pair(active), "protected", job=job
                )
            self.server.action("bridge.reply", dict(job=job, text="完成"), "done")
            self.browser.action(
                self.room_id, "game.encounter_discard", fx.pair(inactive)
            )
            self.approve()
            self.assertEqual(
                list(self.stored()), [active["id"], self.plans()["active"]["id"]]
            )

    def test_auto_host_keeps_owner_cleanup_between_consecutive_player_lines(self):
        with patch("encounters.MAX_PLANS", 2):
            self.approve()
            self.approve()
            first, current = self.stored().values()
            self.human("seat.update", dict(seat=self.seat, wake="host"))
            with patch("scheduler.time.time", return_value=time.time()) as clock:
                for who, text in (
                    (self.pl, "我去门边"),
                    (self.browser, "清理旧模板"),
                    (self.pl, "我看看地图"),
                ):
                    who.action(self.room_id, "chat.send", dict(channel="ic", text=text))
                clock.return_value += 2
                for i, text in enumerate(("我去门边", "清理旧模板", "我看看地图")):
                    (job,) = self.server.state()["jobs"]
                    self.assertEqual(job["text"], text)
                    self.assertFalse(job["hostBatch"])
                    if i == 1:
                        self.assertEqual(job["templateCleanup"], fx.pair(first))
                        self.server.action(
                            "game.encounter_discard",
                            fx.pair(first),
                            "clean",
                            job=job["id"],
                        )
                    else:
                        self.assertNotIn("templateCleanup", job)
                    self.server.action(
                        "bridge.reply", dict(job=job["id"], text="已处理"), f"reply-{i}"
                    )
                self.assertFalse(self.server.state()["jobs"])
                self.assertEqual(list(self.stored()), [current["id"]])

    def test_ai_keeper_receives_exactly_one_owner_order(self):
        self.human("seat.update", dict(seat=self.seat, wake="mention"))

        def ask(actor, text):
            actor.action(
                self.room_id,
                "chat.send",
                dict(channel="ic", text=text, mentions=[self.seat]),
            )
            return self.server.state()["jobs"][0]

        with patch("encounters.MAX_PLANS", 3):
            for _ in range(3):
                self.approve()
            first, second, current = self.stored().values()
            for i, (actor, text) in enumerate(
                ((self.pl, "清理旧模板"), (self.browser, "不要清理旧模板"))
            ):
                job = ask(actor, text)
                self.assertNotIn("templateCleanup", job)
                with self.assertRaises(client.HTTPFailure) as err:
                    self.server.action(
                        "game.encounter_discard",
                        fx.pair(first),
                        f"blocked-{i}",
                        job=job["id"],
                    )
                self.assertEqual(err.exception.status, 403)
                self.server.action(
                    "bridge.reply", dict(job=job["id"], text="未清理"), f"no-{i}"
                )

            job = ask(self.browser, "清理旧模板")
            self.assertEqual(job["templateCleanup"], fx.pair(first))
            adapter = client.FileAdapter(self.root / "cleanup-turn")
            client.process_once(
                self.server, self.memory, adapter, self.owner["id"], self.policy
            )
            turn = mcp_stdio.next_wake(adapter.root)
            for material in (
                json.loads(wake_transports._prompt(turn)),
                mcp_stdio.tool(adapter.root, "next_turn", {}),
            ):
                self.assertEqual(
                    material["context"]["encounter"],
                    {"templateCleanup": fx.pair(first)},
                )
                self.assertIn(
                    "game.encounter_discard", material["context"]["encounterGuide"]
                )
            for i, other in enumerate((second, current)):
                with self.assertRaises(client.HTTPFailure):
                    self.server.action(
                        "game.encounter_discard",
                        fx.pair(other),
                        f"wrong-{i}",
                        job=job["id"],
                    )
            for _ in range(2):
                receipt = self.server.action(
                    "game.encounter_discard",
                    fx.pair(first),
                    "clean-once",
                    job=job["id"],
                )
                self.assertEqual(receipt["status"], "discarded")
            self.assertNotIn("templateCleanup", self.server.state()["jobs"][0])
            self.assertEqual(list(self.stored()), [second["id"], current["id"]])
            self.assertEqual(len(self.view()["scenes"]["items"]), 3)
            self.server.action(
                "bridge.reply", dict(job=job["id"], text="清理完毕"), "cleanup-done"
            )
            self.assertNotIn("templateCleanup", ask(self.browser, "清理旧模板"))
