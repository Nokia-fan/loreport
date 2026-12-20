"""Scheduler regressions for bounded, permissioned AI replies."""

import json
import tempfile
import threading
import unittest
import urllib.error
from pathlib import Path
from unittest.mock import patch

import room
import scheduler
from server import make_server
from storage import uid
from test_room import Player


class SchedulerTests(unittest.TestCase):
    def setUp(self):
        self.kp = room.make_seat("kp", "Host", "kp")
        self.owner = room.make_seat("owner", "Owner", "pl")
        self.assistant = room.make_seat("assistant", "Reviewer", "assistant")
        self.assistant["permissions"] = ["drafts"]
        self.alpha = room.make_seat("owner", "Alpha", "pl", "ai")
        self.beta = room.make_seat("other", "Beta", "pl", "ai")
        self.alpha["status"] = "online"
        self.beta["status"] = "online"
        self.seats = {
            seat["id"]: seat
            for seat in (self.kp, self.owner, self.assistant, self.alpha, self.beta)
        }
        self.room = {
            "settings": {
                "frozen": False,
                "listen": "off",
                "publicLimit": 3,
                "privateLimit": 3,
            },
            "threads": {},
            "seats": self.seats,
        }
        self.sent = []

    def thread(self, name, *members):
        self.room["threads"][name] = {"members": [seat["id"] for seat in members]}
        return "dm/" + name

    def event(self, actor=None, channel="ic", text="message", **extra):
        return {
            "seat": (actor or self.owner)["id"],
            "channel": channel,
            "text": text,
            **extra,
        }

    def wake(self, bot=None, actor=None, channel="ic", manual=False, **extra):
        return scheduler.wake(
            self.room,
            (bot or self.alpha)["id"],
            self.event(actor, channel, **extra),
            manual,
        )

    def emit(self, seat, channel, text):
        self.sent.append((seat["id"], channel, text))
        scheduler.on_event(self.room, self.event(seat, channel, text), [])
        return {"id": "event"}

    def submit(self, bot, job, text="reply"):
        return scheduler.reply(self.room, bot, job, text, self.emit)

    def test_parallel_fanout_and_one_in_flight_per_seat(self):
        scheduler.on_event(
            self.room,
            self.event(),
            [self.alpha["id"], self.alpha["id"], self.beta["id"]],
        )
        self.assertEqual(len(scheduler.jobs(self.room, self.alpha["id"])), 1)
        self.assertEqual(len(scheduler.jobs(self.room, self.beta["id"])), 1)
        self.assertIsNone(self.wake(channel="ooc"))
        alpha_job = scheduler.jobs(self.room, self.alpha["id"])[0]
        beta_job = scheduler.jobs(self.room, self.beta["id"])[0]
        with self.assertRaises(PermissionError):
            self.submit(self.beta, alpha_job["id"])
        self.submit(self.alpha, alpha_job["id"])
        self.submit(self.beta, beta_job["id"])
        with self.assertRaises(PermissionError):
            self.submit(self.alpha, alpha_job["id"])
        self.assertEqual(len(self.sent), 2)

    def test_loop_budgets_are_shared_by_scope_and_only_humans_reset_them(self):
        self.room["settings"].update(publicLimit=1, privateLimit=1)
        first_dm = self.thread("first", self.owner, self.alpha, self.beta)
        next_dm = self.thread("next", self.owner, self.alpha, self.beta)
        self.submit(self.alpha, self.wake())
        self.assertIsNone(self.wake(self.beta, channel="ooc"))
        self.assertIsNone(self.wake(self.beta, actor=self.alpha, manual=True))
        self.submit(self.alpha, self.wake(channel=first_dm))
        self.assertIsNone(self.wake(self.beta, actor=self.alpha, channel=next_dm))
        with self.assertRaises(PermissionError):
            self.emit(self.alpha, next_dm, "direct AI send")
        scheduler.on_event(self.room, self.event(channel=next_dm), [self.beta["id"]])
        self.assertEqual(len(scheduler.jobs(self.room, self.beta["id"])), 1)
        self.assertIsNone(self.wake(channel="ooc"))
        manual = self.wake(actor=self.kp, manual=True)
        self.assertIsNotNone(manual)
        self.submit(self.alpha, manual)

    def test_draft_acl_requires_approval_authority_and_live_visibility(self):
        self.alpha["draft"] = True
        private = self.thread("secret", self.owner, self.alpha, self.assistant)
        audience = [self.owner["id"], self.alpha["id"], self.assistant["id"]]
        job = self.wake(channel=private, audience=audience)
        self.submit(self.alpha, job, "secret draft")
        self.assertEqual(self.sent, [])
        self.assertEqual(scheduler.seat_activity(self.room, self.alpha["id"]), "draft")
        self.assertIsNone(self.wake())
        self.assertEqual(scheduler.project(self.room, self.kp), [])
        self.room["settings"]["listen"] = "read"
        self.assertEqual(scheduler.project(self.room, self.kp), [])
        self.assertEqual(
            scheduler.project(self.room, self.owner)[0]["text"], "secret draft"
        )
        self.assertEqual(
            scheduler.project(self.room, self.assistant)[0]["text"], "secret draft"
        )
        self.assertEqual(scheduler.project(self.room, self.alpha), [])
        for approve in (True, False):
            with self.assertRaises(PermissionError):
                scheduler.review(self.room, self.kp, job, approve, None, self.emit)
        self.room["threads"]["secret"]["members"].remove(self.assistant["id"])
        self.assertEqual(scheduler.project(self.room, self.assistant), [])
        with self.assertRaises(PermissionError):
            scheduler.review(self.room, self.assistant, job, True, None, self.emit)
        scheduler.review(self.room, self.owner, job, True, "edited", self.emit)
        self.assertEqual(self.sent, [(self.alpha["id"], private, "edited")])
        self.assertFalse(scheduler.busy(self.room, self.alpha["id"]))

    def test_draft_intents_are_private_and_only_committed_after_approval(self):
        self.alpha["draft"] = True
        job = self.wake()
        payload = {"change": {"kind": "core"}}
        self.assertEqual(
            scheduler.stage(self.room, self.alpha, job, "game.change", payload),
            {"staged": True},
        )
        payload["change"]["kind"] = "archive"
        poll = scheduler.jobs(self.room, self.alpha["id"])[0]
        self.assertNotIn("intents", poll)
        with self.assertRaises(PermissionError):
            scheduler.stage(self.room, self.alpha, job, "chat.send", {"channel": "ooc"})
        self.submit(self.alpha, job)
        self.assertEqual(self.sent, [])
        self.assertEqual(
            scheduler.project(self.room, self.owner)[0]["intents"], ["game.change"]
        )
        with self.assertRaises(ValueError):
            scheduler.review(self.room, self.owner, job, "false", None, self.emit)

        def commit(seat, operation, data):
            self.assertEqual(seat["id"], self.alpha["id"])
            self.assertEqual(operation, "game.change")
            self.assertEqual(data, {"change": {"kind": "core"}})
            self.sent.append(operation)

        scheduler.review(self.room, self.owner, job, True, None, self.emit, commit)
        self.assertEqual(self.sent, [(self.alpha["id"], "ic", "reply"), "game.change"])
        job = self.wake(actor=self.kp, manual=True)
        scheduler.stage(
            self.room, self.alpha, job, "thread.create", {"members": [self.beta["id"]]}
        )
        self.submit(self.alpha, job)
        scheduler.review(self.room, self.owner, job, False, None, self.emit, self.fail)
        self.assertEqual(len(self.sent), 2)

    def test_proxy_identity_intent_precedes_prose_and_turn_end_follows_it(self):
        self.alpha.update(role="kp", draft=True)
        job = self.wake()
        scheduler.stage(self.room, self.alpha, job, "game.proxy", {"id": "unit"})
        scheduler.stage(self.room, self.alpha, job, "game.end_turn", {})
        self.submit(self.alpha, job)
        scheduler.review(
            self.room,
            self.kp,
            job,
            True,
            None,
            self.emit,
            lambda seat, op, data: self.sent.append(op),
        )
        self.assertEqual(
            self.sent,
            ["game.proxy", (self.alpha["id"], "ic", "reply"), "game.end_turn"],
        )

    def test_reviewerless_private_draft_is_discarded_and_releases_seat(self):
        self.alpha["draft"] = True
        private = self.thread("ai-only", self.alpha, self.beta)
        job = self.wake(
            actor=self.beta,
            channel=private,
            audience=[self.alpha["id"], self.beta["id"]],
        )
        self.assertEqual(
            self.submit(self.alpha, job), {"discarded": True, "reason": "no_reviewer"}
        )
        self.assertEqual(scheduler.project(self.room, self.owner), [])
        self.assertEqual(scheduler.project(self.room, self.kp), [])
        self.assertFalse(scheduler.busy(self.room, self.alpha["id"]))
        self.assertIsNotNone(self.wake())
        self.assertEqual(self.sent, [])

    def test_expiry_freeze_and_cancel_reject_late_results(self):
        with (
            patch.object(scheduler.time, "time", return_value=100),
            patch.object(scheduler.time, "monotonic", return_value=10),
        ):
            expired = self.wake()
        with (
            patch.object(scheduler.time, "time", return_value=101),
            patch.object(
                scheduler.time, "monotonic", return_value=10 + scheduler.JOB_TTL
            ),
        ):
            self.assertFalse(scheduler.jobs(self.room, self.alpha["id"]))
            with self.assertRaises(PermissionError):
                self.submit(self.alpha, expired)
        frozen = self.wake(actor=self.kp, manual=True)
        self.room["settings"]["frozen"] = True
        scheduler.freeze(self.room)
        self.assertIsNone(self.wake(actor=self.kp, manual=True))
        with self.assertRaises(PermissionError):
            self.submit(self.alpha, frozen)
        self.room["settings"]["frozen"] = False
        with self.assertRaises(PermissionError):
            self.submit(self.alpha, frozen)
        self.alpha["draft"] = True
        transferred = self.wake(actor=self.kp, manual=True)
        self.submit(self.alpha, transferred)
        scheduler.cancel(self.room, self.alpha["id"])
        self.alpha["admin"] = self.kp["owner"]
        self.assertEqual(scheduler.project(self.room, self.kp), [])
        self.assertEqual(self.sent, [])

    def test_observers_can_wake_and_reply_in_ooc_but_cannot_approve_ic(self):
        self.owner["role"] = "observer"
        self.alpha["draft"] = True
        job = self.wake()
        self.submit(self.alpha, job)
        self.assertEqual(scheduler.project(self.room, self.owner), [])
        with self.assertRaises(PermissionError):
            scheduler.review(self.room, self.owner, job, True, None, self.emit)
        scheduler.review(self.room, self.kp, job, False, None, self.emit)
        self.alpha["role"] = "observer"
        self.assertIsNone(self.wake())
        job = self.wake(channel="ooc")
        self.submit(self.alpha, job)
        scheduler.review(self.room, self.owner, job, True, None, self.emit)
        self.assertEqual(self.sent, [(self.alpha["id"], "ooc", "reply")])

    def test_combat_reaction_and_current_turn_invalidate_old_work(self):
        self.room["game"] = {
            "mode": "combat",
            "current": "alpha-unit",
            "round": 1,
            "initiative": [
                {"id": "alpha-unit", "seat": self.alpha["id"]},
                {"id": "beta-unit", "seat": self.beta["id"]},
            ],
        }
        self.assertIsNone(self.wake(self.beta))
        job = scheduler.wake_turn(
            self.room, self.kp, self.alpha["id"], self.event(self.kp)
        )
        self.assertIsNotNone(job)
        self.room = json.loads(json.dumps(self.room))
        self.assertEqual(scheduler.jobs(self.room, self.alpha["id"])[0]["id"], job)
        self.room["game"]["reaction"] = {"seat": self.beta["id"], "reason": "defend"}
        scheduler.combat_changed(self.room)
        with self.assertRaises(PermissionError):
            self.submit(self.alpha, job)
        scheduler.check_chat(self.room, self.alpha, "ic", "（发生什么了？）")
        with self.assertRaises(PermissionError):
            scheduler.check_chat(self.room, self.alpha, "ic", "我移动和攻击")
        with self.assertRaises(PermissionError):
            scheduler.check_intent(self.room, self.alpha, "scene.move", {})
        self.room["game"]["collecting"] = True
        scheduler.check_intent(self.room, self.alpha, "game.roll", {"initiative": True})
        reaction = scheduler.wake_turn(
            self.room, self.kp, self.beta["id"], self.event(self.kp)
        )
        self.submit(self.beta, reaction)
        self.assertEqual(self.sent, [(self.beta["id"], "ic", "reply")])

    def test_ai_host_can_signal_turn_but_cannot_reset_budget(self):
        ai_kp = room.make_seat("owner", "AI Host", "kp", "ai")
        ai_kp["status"] = "online"
        self.seats[ai_kp["id"]] = ai_kp
        self.room["game"] = {
            "mode": "combat",
            "current": "alpha-unit",
            "round": 1,
            "initiative": [
                {"id": "alpha-unit", "seat": self.alpha["id"]},
            ],
        }
        self.room["settings"]["publicLimit"] = 1
        event = self.event(ai_kp)
        job = scheduler.wake_turn(self.room, ai_kp, self.alpha["id"], event)
        self.assertIsNotNone(job)
        self.submit(self.alpha, job)
        self.assertIsNone(
            scheduler.wake_turn(self.room, ai_kp, self.alpha["id"], event)
        )

    def test_human_end_turn_wakes_ai_host_who_can_wake_next_player(self):
        ai_host = room.make_seat("owner", "AI Host", "kp", "ai")
        ai_host["status"] = "online"
        self.seats[ai_host["id"]] = ai_host
        self.room["game"] = {
            "mode": "combat",
            "current": "owner-unit",
            "round": 1,
            "ended": True,
            "initiative": [
                {"id": "owner-unit", "seat": self.owner["id"]},
                {"id": "alpha-unit", "seat": self.alpha["id"]},
            ],
        }
        end = self.event(self.owner)
        self.assertIsNone(
            scheduler.wake_referee(self.room, self.owner, self.beta["id"], end)
        )
        job = scheduler.wake_referee(self.room, self.owner, ai_host["id"], end)
        self.assertIsNotNone(job)
        scheduler.preserve_job(self.room, ai_host, job, "game.next")
        self.room["game"].update(current="alpha-unit", ended=False)
        scheduler.combat_changed(self.room)
        self.assertIsNotNone(
            scheduler.wake_turn(
                self.room, ai_host, self.alpha["id"], self.event(ai_host)
            )
        )
        self.submit(ai_host, job, "轮到 Alpha")
        self.assertEqual(self.sent, [(ai_host["id"], "ic", "轮到 Alpha")])

    def test_timeline_correction_invalidates_work_only_for_visible_event_and_channel(
        self,
    ):
        private = self.thread("secret", self.owner, self.alpha, self.beta)
        self.alpha["draft"] = True
        alpha = self.wake(channel=private)
        self.submit(self.alpha, alpha)
        beta = self.wake(self.beta, channel=private)
        scheduler.timeline_changed(self.room, self.event(channel="ic", hidden=True))
        self.assertTrue(scheduler.busy(self.room, self.alpha["id"]))
        scheduler.timeline_changed(
            self.room,
            self.event(channel=private, audience=[self.alpha["id"]], hidden=True),
        )
        self.assertEqual(scheduler.project(self.room, self.owner), [])
        self.assertEqual(scheduler.jobs(self.room, self.beta["id"])[0]["id"], beta)
        with self.assertRaises(LookupError):
            scheduler.review(self.room, self.owner, alpha, True, None, self.emit)
        scheduler.timeline_changed(
            self.room, self.event(channel=private, audience=[self.beta["id"]])
        )
        with self.assertRaises(PermissionError):
            self.submit(self.beta, beta)

    def test_job_projection_checks_source_audience_before_and_after_wake(self):
        private = self.thread("secret", self.owner, self.alpha, self.beta)
        self.assertIsNone(
            self.wake(self.beta, channel=private, audience=[self.alpha["id"]])
        )
        job = self.wake(
            channel=private,
            audience=[self.alpha["id"]],
            acl={"direct": [], "permission": "secrets"},
        )
        self.assertIsNone(job)
        self.alpha.update(role="assistant", permissions=["secrets"])
        job = self.wake(
            channel=private,
            audience=[self.alpha["id"]],
            acl={"direct": [], "permission": "secrets"},
        )
        projected = scheduler.jobs(self.room, self.alpha["id"])[0]
        self.assertEqual(projected["event"]["knowers"], [self.alpha["id"]])
        self.assertNotIn("acl", projected["event"])
        self.alpha["permissions"].clear()
        self.assertFalse(scheduler.jobs(self.room, self.alpha["id"]))
        with self.assertRaises(PermissionError):
            self.submit(self.alpha, job)

    def test_archive_cancels_ic_and_campaign_intents_but_keeps_ooc_and_dm(self):
        self.beta["draft"] = True
        ic = self.wake()
        staged = self.wake(self.beta, channel="ooc")
        scheduler.stage(
            self.room, self.beta, staged, "game.roll", {"expression": "1d6"}
        )
        self.submit(self.beta, staged)
        self.room["archived"] = True
        scheduler.combat_changed(self.room)
        with self.assertRaises(PermissionError):
            self.submit(self.alpha, ic)
        self.assertEqual(scheduler.project(self.room, self.kp), [])
        self.assertIsNone(self.wake(actor=self.kp, manual=True))
        ooc = self.wake(actor=self.kp, channel="ooc", manual=True)
        self.submit(self.alpha, ooc)
        private = self.thread("archived", self.owner, self.alpha)
        self.submit(self.alpha, self.wake(channel=private))
        self.assertEqual([channel for _, channel, _ in self.sent], ["ooc", private])
        with self.assertRaises(PermissionError):
            scheduler.check_intent(self.room, self.alpha, "game.roll", {})

    def test_one_human_ooc_message_dispatches_at_most_public_limit_idle_mentions(self):
        self.room["settings"]["publicLimit"] = 1
        scheduler.on_event(
            self.room,
            self.event(channel="ooc", text="@Alpha @Beta 场外问一句"),
            {self.alpha["id"]: "mention", self.beta["id"]: "mention"},
        )
        dispatched = [
            seat["id"]
            for seat in (self.alpha, self.beta)
            if scheduler.jobs(self.room, seat["id"])
        ]
        self.assertEqual(len(dispatched), 1)
        self.assertEqual(self.room["scheduler"]["chains"]["public"]["count"], 1)
        self.assertEqual(self.room["scheduler"].get("mentions", {}), {})
        self.submit(
            self.alpha if dispatched[0] == self.alpha["id"] else self.beta,
            scheduler.jobs(self.room, dispatched[0])[0]["id"],
            "场外答复",
        )
        self.assertEqual(len(self.sent), 1)

    def test_ooc_mention_burst_keeps_ic_reservation_and_busy_mentions_queue(self):
        gamma = room.make_seat("third", "Gamma", "pl", "ai")
        gamma["status"] = "online"
        self.seats[gamma["id"]] = gamma
        self.room["settings"]["publicLimit"] = 1
        scheduler.on_event(
            self.room, self.event(channel="ic", text="主持推进"), {gamma["id"]: "free"}
        )
        (ic_job,) = scheduler.jobs(self.room, gamma["id"])
        epoch = self.room["scheduler"]["chains"]["public"]["epoch"]

        scheduler.on_event(
            self.room,
            self.event(channel="ooc", text="@Alpha @Beta 场外问一句"),
            {self.alpha["id"]: "mention", self.beta["id"]: "mention"},
        )
        # The in-flight IC slot is neither reset nor released by the OOC burst.
        self.assertEqual(self.room["scheduler"]["chains"]["public"]["epoch"], epoch)
        self.assertGreaterEqual(self.room["scheduler"]["chains"]["public"]["count"], 1)
        self.assertEqual(scheduler.jobs(self.room, gamma["id"])[0]["id"], ic_job["id"])
        # Same-message cap: one human message still wakes a single idle AI.
        self.assertEqual(
            sum(
                1
                for seat in (self.alpha, self.beta)
                if scheduler.jobs(self.room, seat["id"])
            ),
            1,
        )
        # The reserved IC job still finishes without hitting the exhausted chain.
        self.submit(gamma, ic_job["id"], "gamma ic")
        self.assertEqual(self.sent, [(gamma["id"], "ic", "gamma ic")])

        # A mention of a busy seat queues behind its IC work, then runs after it.
        scheduler.on_event(
            self.room, self.event(channel="ic", text="继续"), {gamma["id"]: "free"}
        )
        busy = scheduler.jobs(self.room, gamma["id"])[0]
        queued = self.event(channel="ooc", text="@Gamma 场外补一句")
        scheduler.on_event(self.room, queued, {gamma["id"]: "mention"})
        self.assertEqual(scheduler.jobs(self.room, gamma["id"])[0]["id"], busy["id"])
        self.assertIn(gamma["id"], self.room["scheduler"]["mentions"])
        self.submit(gamma, busy["id"], "gamma second ic")
        (ooc_job,) = scheduler.jobs(self.room, gamma["id"])
        self.assertEqual(ooc_job["channel"], "ooc")
        self.submit(gamma, ooc_job["id"], "gamma ooc")
        self.assertEqual(
            self.sent[-2:],
            [(gamma["id"], "ic", "gamma second ic"), (gamma["id"], "ooc", "gamma ooc")],
        )

    def test_ooc_chat_preserves_active_ic_jobs_and_epoch_for_multi_agent_rooms(self):
        self.room["settings"]["publicLimit"] = 2
        scheduler.on_event(
            self.room,
            self.event(channel="ic", text="open door"),
            {self.alpha["id"]: "free", self.beta["id"]: "free"},
        )
        alpha_ic = scheduler.jobs(self.room, self.alpha["id"])[0]
        beta_ic = scheduler.jobs(self.room, self.beta["id"])[0]
        epoch_before = self.room["scheduler"]["chains"]["public"]["epoch"]

        # Unmentioned OOC chat must not reset the public chain epoch or count.
        scheduler.on_event(self.room, self.event(channel="ooc", text="idle banter"), {})
        self.assertEqual(
            self.room["scheduler"]["chains"]["public"]["epoch"], epoch_before
        )
        # Explicit OOC mention must queue behind active IC job instead of replacing it.
        scheduler.on_event(
            self.room,
            self.event(channel="ooc", text="@Alpha quick ooc question"),
            {self.alpha["id"]: "mention"},
        )
        self.assertEqual(
            scheduler.jobs(self.room, self.alpha["id"])[0]["id"], alpha_ic["id"]
        )
        self.assertEqual(
            scheduler.jobs(self.room, self.beta["id"])[0]["id"], beta_ic["id"]
        )

        # Both active IC replies finish cleanly without 403; Alpha then receives queued OOC.
        self.submit(self.beta, beta_ic["id"], "beta ic")
        self.submit(self.alpha, alpha_ic["id"], "alpha ic")
        alpha_ooc = scheduler.jobs(self.room, self.alpha["id"])[0]
        self.assertEqual(alpha_ooc["channel"], "ooc")
        self.submit(self.alpha, alpha_ooc["id"], "alpha ooc")
        self.assertEqual(scheduler.jobs(self.room, self.alpha["id"]), [])
        self.assertEqual(scheduler.jobs(self.room, self.beta["id"]), [])
        self.assertEqual(
            self.sent,
            [
                (self.beta["id"], "ic", "beta ic"),
                (self.alpha["id"], "ic", "alpha ic"),
                (self.alpha["id"], "ooc", "alpha ooc"),
            ],
        )


class SchedulerRouteTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        service = make_server("127.0.0.1", 0, Path(temporary.name) / "scheduler.sqlite")
        thread = threading.Thread(target=service.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(service.server_close)
        self.addCleanup(thread.join, 5)
        self.addCleanup(service.shutdown)
        origin = f"http://127.0.0.1:{service.server_port}"
        self.host, self.owner = Player(origin), Player(origin)
        for name, player in (("Host", self.host), ("Owner", self.owner)):
            player.api("/api/register", {"name": name, "password": "fixture-password"})
        self.room = self.host.api("/api/rooms", {"name": "Scheduler routes"})["id"]
        self.path = "/api/rooms/" + self.room
        self.owner.api("/api/join", {"invite": self.view(self.host)["invite"]})
        bot = self.owner.action(self.room, "seat.add", {"name": "Bot"})
        self.bot = bot["seat"]
        self.credential = bot["credential"]
        self.manifest = self.owner.api(
            "/api/bridge/identify", {"credential": self.credential}
        )
        self.lease = self.connect()

    def view(self, player):
        return player.api(self.path)

    def connect(self):
        return self.owner.api(
            "/api/bridge/connect",
            {
                "manifest": self.manifest,
                "credential": self.credential,
            },
        )["lease"]

    def jobs(self):
        return self.owner.api("/api/bridge/state", token=self.lease)["jobs"]

    def bridge(self, op, data, job=None, lease=None, identifier=None):
        return self.owner.api(
            "/api/bridge/action",
            {"id": identifier or uid(), "op": op, "data": data, "job": job},
            lease or self.lease,
        )

    def ai_seat(self, name, role="kp", draft=False):
        agent = self.host.action(self.room, "seat.add", {"name": name, "role": role})
        manifest = self.host.api(
            "/api/bridge/identify", {"credential": agent["credential"]}
        )
        lease = self.host.api(
            "/api/bridge/connect",
            {
                "manifest": manifest,
                "credential": agent["credential"],
            },
        )["lease"]
        if draft:
            self.host.action(
                self.room, "seat.update", {"seat": agent["seat"], "draft": True}
            )
        return agent["seat"], lease

    def ai_job(self, lease):
        return self.host.api("/api/bridge/state", token=lease)["jobs"][0]["id"]

    def http_denial(self, code, call, *args, **kwargs):
        with self.assertRaises(urllib.error.HTTPError) as failure:
            call(*args, **kwargs)
        try:
            self.assertEqual(failure.exception.code, code)
        finally:
            failure.exception.close()

    def test_identical_prose_has_separate_stable_publication_receipts(self):
        event_ids = []
        for _ in range(2):
            self.host.action(self.room, "ai.wake", {"seat": self.bot})
            job = self.jobs()[0]["id"]
            data = {"job": job, "text": "收到，稍后行动。", "channel": "ic"}
            receipt = self.bridge("bridge.reply", data, identifier="job:" + job)
            self.assertEqual(
                receipt, self.bridge("bridge.reply", data, identifier="job:" + job)
            )
            event_ids.append(receipt["eventId"])
        self.assertEqual(len(set(event_ids)), 2)
        self.assertEqual(
            [
                item["id"]
                for item in self.view(self.host)["events"]
                if item["text"] == "收到，稍后行动。"
            ],
            event_ids,
        )

    def test_private_draft_intent_approval_and_active_lease_reissue(self):
        self.host.action(self.room, "room.settings", {"listen": "off"})
        self.owner.action(self.room, "seat.update", {"seat": self.bot, "draft": True})
        thread = self.owner.action(self.room, "thread.create", {"members": [self.bot]})[
            "id"
        ]
        self.owner.action(
            self.room,
            "chat.send",
            {"channel": "dm/" + thread, "text": "private prompt"},
        )
        job = self.jobs()[0]["id"]
        old = self.lease
        self.lease = self.connect()
        self.assertEqual(self.jobs()[0]["id"], job)
        payload = {"job": job, "text": "private response"}
        self.http_denial(401, self.bridge, "bridge.reply", payload, lease=old)
        self.http_denial(
            403,
            self.bridge,
            "chat.send",
            {"channel": "ooc", "text": "bypass attempt"},
            job,
        )
        self.bridge("game.roll", {"expression": "1d6"}, job)
        self.bridge("bridge.reply", payload)
        self.assertEqual(self.jobs(), [])
        owner = self.view(self.owner)
        self.assertEqual(owner["game"]["rolls"], [])
        self.assertEqual(owner["drafts"][0]["intents"], ["game.roll"])
        self.assertEqual(self.view(self.host)["drafts"], [])
        review = {"id": job, "approve": True}
        self.http_denial(403, self.host.action, self.room, "ai.draft", review)
        self.owner.action(self.room, "ai.draft", review)
        self.assertEqual(len(self.view(self.owner)["game"]["rolls"]), 1)
        self.assertTrue(
            any(
                event["text"] == "private response"
                for event in self.view(self.owner)["events"]
            )
        )
        self.assertFalse(
            any(
                event["text"] == "private response"
                for event in self.view(self.host)["events"]
            )
        )

    def test_corrected_timeline_disallows_late_reply_and_invalid_draft_rolls_back(self):
        self.owner.action(self.room, "seat.update", {"seat": self.bot, "draft": True})
        source = self.host.action(
            self.room, "chat.send", {"channel": "ic", "text": "old @Bot"}
        )["id"]
        outdated = self.jobs()[0]["id"]
        self.host.action(self.room, "timeline.edit", {"event": source, "hide": True})
        self.assertEqual(self.jobs(), [])
        self.http_denial(
            403,
            self.bridge,
            "bridge.reply",
            {"job": outdated, "text": "obsolete reply"},
        )
        self.host.action(self.room, "chat.send", {"channel": "ic", "text": "new @Bot"})
        active = self.jobs()[0]["id"]
        self.bridge("game.roll", {"expression": "1d6"}, active)
        self.bridge("scene.delete", {"scene": "does-not-exist"}, active)
        self.bridge("bridge.reply", {"job": active, "text": "would roll back"})
        review = {"id": active, "approve": True}
        self.http_denial(400, self.owner.action, self.room, "ai.draft", review)
        owner = self.view(self.owner)
        self.assertEqual(owner["game"]["rolls"], [])
        self.assertEqual(owner["drafts"][0]["id"], active)
        self.assertFalse(
            any(event["text"] == "would roll back" for event in owner["events"])
        )

    def test_human_end_turn_to_ai_host_to_ai_player_and_archived_ooc(self):
        ai_host = self.host.action(
            self.room, "seat.add", {"name": "Referee", "role": "kp"}
        )
        manifest = self.host.api(
            "/api/bridge/identify", {"credential": ai_host["credential"]}
        )
        host_lease = self.host.api(
            "/api/bridge/connect",
            {
                "manifest": manifest,
                "credential": ai_host["credential"],
            },
        )["lease"]
        owner = self.view(self.owner)["me"]["id"]
        self.host.action(self.room, "game.mode", {"mode": "combat"})
        for name, seat, score in (("human", owner, 20), ("ai", self.bot, 10)):
            self.host.action(
                self.room,
                "game.unit",
                {"id": name, "name": name, "seat": seat, "score": score},
            )
        self.host.action(self.room, "game.next", {})
        self.host.action(
            self.room, "chat.send", {"channel": "ic", "text": "off-turn @Bot"}
        )
        self.assertEqual(self.jobs(), [])
        self.owner.action(self.room, "game.end_turn", {})
        referee_job = self.host.api("/api/bridge/state", token=host_lease)["jobs"][0][
            "id"
        ]
        self.bridge("game.next", {}, referee_job, host_lease)
        pending = self.jobs()[0]
        active = pending["id"]
        self.assertEqual(pending["event"]["speakerId"], ai_host["seat"])
        self.bridge(
            "bridge.reply",
            {"job": referee_job, "text": "Bot is next"},
            lease=host_lease,
        )
        self.bridge("game.end_turn", {}, active)
        self.assertFalse(self.view(self.owner)["game"]["ended"])
        self.bridge("bridge.reply", {"job": active, "text": "Bot acts"})
        view = self.view(self.owner)
        self.assertTrue(view["game"]["ended"])
        self.assertTrue(any(event["text"] == "Bot acts" for event in view["events"]))
        self.host.action(self.room, "room.archive", {"archived": True})
        self.owner.action(self.room, "ai.wake", {"seat": self.bot})
        retrospective = self.jobs()[0]
        self.assertEqual(retrospective["channel"], "ooc")
        self.http_denial(
            403, self.bridge, "game.roll", {"expression": "1d6"}, retrospective["id"]
        )
        self.bridge(
            "bridge.reply", {"job": retrospective["id"], "text": "Looking back"}
        )
        self.assertTrue(
            any(
                event["channel"] == "ooc" and event["text"] == "Looking back"
                for event in self.view(self.owner)["events"]
            )
        )

    def test_ai_battle_handoff_waits_for_current_host_and_stops_at_public_limit(self):
        referee, host_lease = self.ai_seat("Referee")
        self.host.action(self.room, "room.settings", {"publicLimit": 4})
        self.host.action(self.room, "game.mode", {"mode": "combat"})
        self.host.action(
            self.room, "game.unit", {"id": "bot", "seat": self.bot, "name": "Bot"}
        )
        self.host.action(self.room, "ai.wake", {"seat": referee})
        host_jobs = []
        for turn in (1, 2):
            referee_job = self.ai_job(host_lease)
            host_jobs.append(referee_job)
            self.bridge("game.next", {}, referee_job, host_lease)
            bot_job = self.ai_job(self.lease)
            self.bridge("game.end_turn", {}, bot_job)
            self.bridge(
                "bridge.reply", {"job": bot_job, "text": f"Bot ends turn {turn}"}
            )
            self.assertEqual(self.ai_job(host_lease), referee_job)
            self.bridge(
                "bridge.reply",
                {"job": referee_job, "text": f"Referee turn {turn}"},
                lease=host_lease,
            )
        self.assertEqual(len(set(host_jobs)), 2)
        self.assertEqual(self.jobs(), [])
        self.assertEqual(
            self.host.api("/api/bridge/state", token=host_lease)["jobs"], []
        )
        view = self.view(self.owner)
        self.assertEqual(view["game"]["round"], 2)
        self.assertTrue(view["game"]["ended"])

    def test_primary_ai_host_archives_only_after_an_ic_ending_and_retries_once(self):
        referee, host_lease = self.ai_seat("Referee")
        self.host.action(self.room, "ai.wake", {"seat": self.bot})
        bot_job = self.ai_job(self.lease)
        close = {"archived": True}
        self.http_denial(403, self.bridge, "room.archive", close, bot_job)
        self.host.action(
            self.room, "chat.send", {"channel": "ooc", "text": "OOC @Referee"}
        )
        ooc = self.ai_job(host_lease)
        self.http_denial(403, self.bridge, "room.archive", close, ooc, host_lease)
        self.bridge(
            "bridge.reply", {"job": ooc, "text": "OOC discussion"}, lease=host_lease
        )
        self.host.action(
            self.room,
            "chat.send",
            {"channel": "terminal/" + referee, "text": "terminal"},
        )
        terminal_job = self.ai_job(host_lease)
        self.http_denial(
            403, self.bridge, "room.archive", close, terminal_job, host_lease
        )
        self.bridge(
            "bridge.reply", {"job": terminal_job, "text": "private"}, lease=host_lease
        )
        self.host.action(self.room, "ai.wake", {"seat": referee})
        current = self.ai_job(host_lease)
        self.http_denial(
            403, self.bridge, "room.archive", {"archived": False}, current, host_lease
        )
        self.http_denial(
            403,
            self.bridge,
            "room.archive",
            {"archived": True, "force": True},
            current,
            host_lease,
        )
        self.http_denial(403, self.bridge, "room.archive", close, lease=host_lease)
        self.bridge("room.archive", close, current, host_lease, identifier="close")
        self.bridge("room.archive", close, current, host_lease, identifier="close")
        self.host.action(self.room, "game.roll", {"expression": "1d6"})
        before = self.view(self.owner)
        self.assertFalse(before["archived"])
        ending = {"job": current, "text": "The gates close. The End."}
        self.bridge("bridge.reply", ending, lease=host_lease, identifier="ending")
        self.bridge("bridge.reply", ending, lease=host_lease, identifier="ending")
        self.http_denial(
            403, self.bridge, "bridge.reply", {"job": bot_job, "text": "late"}
        )
        view = self.view(self.owner)
        self.assertTrue(view["archived"])
        self.assertEqual(view["game"]["rolls"], before["game"]["rolls"])
        endings = [event for event in view["events"] if event["text"] == ending["text"]]
        announcements = [
            event for event in view["events"] if event["text"].startswith("战役已封存")
        ]
        self.assertEqual((len(endings), len(announcements)), (1, 1))
        self.assertLess(endings[0]["id"], announcements[0]["id"])
        self.assertIn(
            ending["text"].encode(), self.owner.api(self.path + "/export?mode=story")
        )

    def test_ai_archive_draft_requires_review_and_respects_freeze(self):
        assistant, assistant_lease = self.ai_seat("Assistant", role="assistant")
        self.host.action(
            self.room,
            "seat.update",
            {"seat": assistant, "permissions": ["combat", "drafts"]},
        )
        self.host.action(self.room, "ai.wake", {"seat": assistant})
        close = {"archived": True}
        assistant_job = self.ai_job(assistant_lease)
        self.http_denial(
            403, self.bridge, "room.archive", close, assistant_job, assistant_lease
        )
        referee, host_lease = self.ai_seat("Referee", draft=True)
        self.host.action(self.room, "ai.wake", {"seat": referee})
        frozen_job = self.ai_job(host_lease)
        self.bridge("room.archive", close, frozen_job, host_lease)
        self.host.action(self.room, "room.settings", {"frozen": True})
        self.host.action(self.room, "room.settings", {"frozen": False})
        self.http_denial(
            403,
            self.bridge,
            "bridge.reply",
            {"job": frozen_job, "text": "stale ending"},
            lease=host_lease,
        )

        self.host.action(self.room, "ai.wake", {"seat": referee})
        bad_draft = self.ai_job(host_lease)
        self.bridge("room.archive", close, bad_draft, host_lease)
        self.bridge("scene.delete", {"scene": "does-not-exist"}, bad_draft, host_lease)
        self.bridge(
            "bridge.reply",
            {"job": bad_draft, "text": "Rolled back ending"},
            lease=host_lease,
        )
        self.http_denial(
            400,
            self.host.action,
            self.room,
            "ai.draft",
            {"id": bad_draft, "approve": True},
        )
        view = self.view(self.owner)
        self.assertFalse(view["archived"])
        self.assertFalse(
            any(event["text"] == "Rolled back ending" for event in view["events"])
        )
        self.host.action(self.room, "ai.draft", {"id": bad_draft, "approve": False})

        self.host.action(self.room, "ai.wake", {"seat": referee})
        current = self.ai_job(host_lease)
        self.bridge("room.archive", close, current, host_lease)
        ending = {"job": current, "text": "An approved ending."}
        self.bridge("bridge.reply", ending, lease=host_lease)
        self.assertFalse(self.view(self.owner)["archived"])
        self.assertEqual(self.view(self.host)["drafts"][0]["intents"], ["room.archive"])
        approval = {"id": current, "approve": True}
        self.http_denial(403, self.owner.action, self.room, "ai.draft", approval)
        self.host.action(self.room, "room.settings", {"frozen": True})
        self.http_denial(403, self.host.action, self.room, "ai.draft", approval)
        self.host.action(self.room, "room.settings", {"frozen": False})
        self.host.action(self.room, "ai.draft", approval)
        self.assertTrue(self.view(self.owner)["archived"])


if __name__ == "__main__":
    unittest.main()
