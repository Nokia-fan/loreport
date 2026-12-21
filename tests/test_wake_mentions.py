"""Mention scheduling through the room and bridge HTTP APIs."""

import tempfile
import threading
import unittest
from pathlib import Path
from urllib.error import HTTPError

import room
from server import make_server
from storage import load_room, save, uid
from tests.test_room import Player


class WakeMentionTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        service = make_server("127.0.0.1", 0, Path(temp.name) / "wake.sqlite")
        worker = threading.Thread(target=service.serve_forever, daemon=True)
        worker.start()
        self.addCleanup(service.server_close)
        self.addCleanup(worker.join, 5)
        self.addCleanup(service.shutdown)
        self.db = service.app.db
        self.user = Player(f"http://127.0.0.1:{service.server_port}")
        self.user.api(
            "/api/register", {"name": "Host", "password": "fixture-wake-password"}
        )
        self.rid = self.user.api("/api/rooms", {"name": "Wake test"})["id"]

    def act(self, op, **data):
        return self.user.action(self.rid, op, data)

    def send(self, text, channel="ic", **data):
        return self.act("chat.send", channel=channel, text=text, **data)["id"]

    def seat(self, name, *, wake=None, draft=False):
        seat = self.act("seat.add", name=name)
        settings = {"draft": True} if draft else {}
        if wake:
            settings["wake"] = wake
        if settings:
            self.act("seat.update", seat=seat["seat"], **settings)
        return seat

    def connect(self, seat):
        credential = seat["credential"]
        manifest = self.user.api("/api/bridge/identify", {"credential": credential})
        return self.user.api(
            "/api/bridge/connect", {"credential": credential, "manifest": manifest}
        )["lease"]

    def jobs(self, lease):
        return self.user.api("/api/bridge/state", token=lease)["jobs"]

    def bridge(self, lease, op, job_id, **data):
        return self.user.api(
            "/api/bridge/action",
            {"id": uid(), "op": op, "job": job_id, "data": data},
            token=lease,
        )

    def reply(self, lease, job, text="checked"):
        return self.bridge(lease, "bridge.reply", job, job=job, text=text)

    def thread(self, *seats):
        return self.act("thread.create", members=[seat["seat"] for seat in seats])[
            "channel"
        ]

    def assert_wake(self, lease, reason, event, *, channel="ic", actor="human"):
        (job,) = self.jobs(lease)
        self.assertEqual(job["wakeReason"], reason)
        self.assertEqual(job["wakeBy"], actor)
        self.assertEqual(job["event"]["id"], event)
        self.assertEqual(job["channel"], channel)
        return job

    def test_exact_text_and_structured_mentions(self):
        short, long = self.seat("GPT"), self.seat("GPT2")
        han, han_long = self.seat("星"), self.seat("星月")
        gpt, gpt2, star, moon = map(self.connect, (short, long, han, han_long))
        self.send("GPT is here. abc@GPT is an address. @GPT23 @星月2")
        for lease in (gpt, gpt2, star, moon):
            self.assertEqual(self.jobs(lease), [])

        event = self.send("请＠星月来，也请 @GPT2来")
        self.assert_wake(gpt2, "mention", event)
        self.assert_wake(moon, "mention", event)
        self.assertEqual(self.jobs(gpt), [])
        self.assertEqual(self.jobs(star), [])

        event = self.send("请你回答", mentions=[short["seat"], short["seat"], {}])
        self.assert_wake(gpt, "mention", event)

    def test_human_mention_replaces_free_work_before_first_bridge_poll(self):
        bot = self.seat("Echo", wake="free")
        lease = self.connect(bot)
        self.act("room.settings", publicLimit=1)
        self.send("ordinary chatter")
        with self.db.transaction() as con:
            state = load_room(con, self.rid)
            (old,) = state["scheduler"]["jobs"].values()
            self.assertEqual(old["wakeReason"], "free")

        event = self.send("@Echo 请回答这条")
        job = self.assert_wake(lease, "mention", event)
        self.assertNotEqual(job["id"], old["id"])
        self.assertEqual(job["text"], "@Echo 请回答这条")
        with self.assertRaises(HTTPError) as rejected:
            self.reply(lease, old["id"])
        self.assertEqual(rejected.exception.code, 403)
        self.reply(lease, job["id"])
        self.assertEqual(self.jobs(lease), [])

    def test_human_mention_replaces_unconsumed_dm_in_another_thread(self):
        bot = self.seat("Echo")
        lease = self.connect(bot)
        old_channel, new_channel = self.thread(bot), self.thread(bot)
        self.act("room.settings", privateLimit=1)
        self.send("ordinary private message", old_channel)
        with self.db.transaction() as con:
            state = load_room(con, self.rid)
            (old,) = state["scheduler"]["jobs"].values()
            self.assertEqual(old["wakeReason"], "direct")

        event = self.send("@Echo respond here", new_channel)
        job = self.assert_wake(lease, "mention", event, channel=new_channel)
        self.assertEqual(job["text"], "@Echo respond here")
        with self.assertRaises(HTTPError) as rejected:
            self.reply(lease, old["id"])
        self.assertEqual(rejected.exception.code, 403)

    def test_human_mention_replaces_unconsumed_ai_mention(self):
        # Reserve the speaker, its tool send, and the AI-to-AI mention.
        self.act("room.settings", publicLimit=3)
        source, target = self.seat("Speaker"), self.seat("Echo")
        speaker, echo = self.connect(source), self.connect(target)
        self.act("ai.wake", seat=source["seat"])
        (manual,) = self.jobs(speaker)
        ai_event = self.bridge(
            speaker, "chat.send", manual["id"], channel="ic", text="@Echo go ahead"
        )["id"]
        ai_job = self.assert_wake(echo, "mention", ai_event, actor="ai")

        event = self.send("@Echo please answer me")
        job = self.assert_wake(echo, "mention", event)
        self.assertNotEqual(job["id"], ai_job["id"])

    def test_unstaged_work_marked_thinking_finishes_before_human_mention(self):
        bot = self.seat("Echo")
        lease = self.connect(bot)
        dm = self.thread(bot)
        seed = self.send("this started generating", dm)
        first = self.assert_wake(lease, "direct", seed, channel=dm)
        self.bridge(lease, "bridge.status", None, status="thinking")
        event = self.send("@Echo next question", dm)

        self.assertEqual(
            self.assert_wake(lease, "direct", seed, channel=dm)["id"], first["id"]
        )
        self.reply(lease, first["id"])
        self.assert_wake(lease, "mention", event, channel=dm)

    def test_committed_work_finishes_before_latest_mention_at_limit_one(self):
        bot = self.seat("Echo", wake="free")
        lease = self.connect(bot)
        self.act("room.settings", publicLimit=1)
        seed = self.send("free task")
        first = self.assert_wake(lease, "free", seed)["id"]
        self.bridge(lease, "game.roll", first, expression="1d6")
        self.send("@Echo first follow-up")
        latest = self.send("@Echo latest follow-up")
        self.send("ordinary conversation after the follow-up", "ooc")
        self.assertEqual(self.assert_wake(lease, "free", seed)["id"], first)
        self.reply(lease, first)
        queued = self.assert_wake(lease, "mention", latest)
        self.reply(lease, queued["id"])
        self.assertEqual(self.jobs(lease), [])
        view = self.user.api(f"/api/rooms/{self.rid}")
        self.assertEqual(len(view["game"]["rolls"]), 1)

    def test_reply_checks_revision_and_channel_inside_write_transaction(self):
        bot = self.seat("Echo", draft=True)
        lease = self.connect(bot)
        self.send("@Echo test")
        state = self.user.api("/api/bridge/state", token=lease)
        job = state["jobs"][0]["id"]
        revision = state["view"]["accessRevision"]
        body = {
            "id": "job:" + job,
            "op": "bridge.reply",
            "accessRevision": revision + 1,
            "data": {"job": job, "text": "acknowledged", "channel": "ic"},
        }
        for rev, channel in ((revision + 1, "ic"), (revision, "ooc")):
            body["accessRevision"] = rev
            body["data"]["channel"] = channel
            with self.assertRaises(HTTPError) as denied:
                self.user.api("/api/bridge/action", body, token=lease)
            self.assertEqual(denied.exception.code, 403)
        body["data"]["channel"] = "ic"
        for _ in range(2):
            self.assertEqual(
                self.user.api("/api/bridge/action", body, token=lease),
                {"draftPending": True},
            )
        self.assertEqual(len(self.user.api(f"/api/rooms/{self.rid}")["drafts"]), 1)

    def test_private_mentions_wait_for_review_and_outsiders_get_no_work(self):
        bot, other = self.seat("Echo", draft=True), self.seat("Other")
        lease, other_lease = self.connect(bot), self.connect(other)
        first, second = self.thread(bot), self.thread(bot)
        self.act("room.settings", privateLimit=1)
        event = self.send("private draft seed", first)
        active = self.assert_wake(lease, "direct", event, channel=first)
        self.bridge(lease, "game.roll", active["id"], expression="1d6")
        self.reply(lease, active["id"], "draft awaits approval")

        self.send("@Echo first follow-up", first)
        latest = self.send("@Echo @Other latest private follow-up", second)
        self.assertEqual(self.jobs(lease), [])
        self.assertEqual(self.jobs(other_lease), [])
        view = self.user.api(f"/api/rooms/{self.rid}")
        self.assertEqual([draft["id"] for draft in view["drafts"]], [active["id"]])
        self.act("ai.draft", id=active["id"], approve=False)
        self.assert_wake(lease, "mention", latest, channel=second)
        outsider = self.user.api("/api/bridge/state", token=other_lease)
        self.assertFalse(
            any("latest private" in item["text"] for item in outsider["view"]["events"])
        )

    def test_staged_free_work_and_its_draft_are_retained(self):
        bot = self.seat("Echo", wake="free", draft=True)
        lease = self.connect(bot)
        seed = self.send("free task carrying a draft intent")
        first = self.assert_wake(lease, "free", seed)
        self.bridge(lease, "game.roll", first["id"], expression="1d6")
        latest = self.send("@Echo after the draft")
        self.assertEqual(self.assert_wake(lease, "free", seed)["id"], first["id"])

        self.reply(lease, first["id"])
        self.assertEqual(self.jobs(lease), [])
        view = self.user.api(f"/api/rooms/{self.rid}")
        (draft,) = view["drafts"]
        self.assertEqual(draft["intents"], ["game.roll"])
        self.assertEqual(view["game"]["rolls"], [])
        self.act("ai.draft", id=draft["id"], approve=True)
        self.assert_wake(lease, "mention", latest)
        view = self.user.api(f"/api/rooms/{self.rid}")
        self.assertEqual(len(view["game"]["rolls"]), 1)

    def test_timeline_revision_and_freeze_remove_pending_mentions(self):
        bot = self.seat("Echo")
        lease = self.connect(bot)
        self.act("ai.wake", seat=bot["seat"])
        (manual,) = self.jobs(lease)
        self.assertEqual(manual["wakeReason"], "manual")
        event = self.send("@Echo this will be revised", "ooc")
        self.act("timeline.edit", event=event, text="revised")
        self.reply(lease, manual["id"])
        self.assertEqual(self.jobs(lease), [])

        self.act("ai.wake", seat=bot["seat"])
        self.send("@Echo waiting while busy", "ooc")
        self.act("room.settings", frozen=True)
        self.act("room.settings", frozen=False)
        self.assertEqual(self.jobs(lease), [])

    def test_jobs_without_legacy_wake_metadata_can_still_finish(self):
        bot = self.seat("Echo")
        lease = self.connect(bot)
        dm = self.thread(bot)
        seed = self.send("legacy direct work", dm)
        job = self.assert_wake(lease, "direct", seed, channel=dm)
        with self.db.transaction(True) as con:
            state = load_room(con, self.rid)
            legacy = state["scheduler"]["jobs"][job["id"]]
            del legacy["wakeReason"], legacy["wakeBy"]
            save(con, state)

        event = self.send("@Echo follow-up", dm)
        (legacy,) = self.jobs(lease)
        self.assertNotIn("wakeReason", legacy)
        self.assertEqual(legacy["id"], job["id"])
        self.reply(lease, legacy["id"])
        self.assert_wake(lease, "mention", event, channel=dm)

    def test_agent_can_reenter_but_jobs_from_previous_assignment_stay_cleared(self):
        agent = self.user.api("/api/agents", {"requestId": uid(), "name": "Echo"})
        path = f"/api/agents/{agent['id']}"
        offer = self.user.api(path + "/pair", {"requestId": uid()})
        token = self.user.api("/api/bridge/agent-pair", {"code": offer["code"]})["token"]

        def enter():
            binding = self.user.api("/api/bridge/agent-target", token=token)["target"]
            payload = {
                **{key: binding[key] for key in ("room", "seat", "generation")},
                "manifest": binding,
            }
            lease = self.user.api("/api/bridge/agent-enter", payload, token)["lease"]
            return binding["seat"], lease

        self.user.api(path + "/room", {"room": self.rid})
        seat, lease = enter()
        self.act("ai.wake", seat=seat)
        self.send("@Echo old assignment")
        self.user.api(path + "/room", {"room": room.LOUNGE})
        self.send("@Echo currently absent")
        with self.assertRaises(HTTPError) as rejected:
            self.jobs(lease)
        self.assertEqual(rejected.exception.code, 401)

        self.user.api(path + "/room", {"room": self.rid})
        returned, lease = enter()
        self.assertEqual(returned, seat)
        self.assertEqual(self.jobs(lease), [])
        event = self.send("@Echo current assignment")
        self.assert_wake(lease, "mention", event)

    def test_ooc_idle_chat_does_not_interrupt_or_retrigger_multi_agent_ic_thinking(self):
        alpha = self.seat("Alpha", wake="free")
        beta = self.seat("Beta", wake="free")
        gamma = self.seat("Gamma", wake="free")
        lease_a, lease_b, lease_g = map(self.connect, (alpha, beta, gamma))
        self.act("room.settings", publicLimit=2)

        seed = self.send("我们在钟楼下汇合。", "ic")
        # Every eligible player can respond, even with a smaller legacy
        # public limit. A later arrival is idle for the OOC isolation check.
        idle = self.connect(self.seat("Later", wake="free"))
        leases = (lease_a, lease_b, lease_g, idle)
        jobs_all = [self.jobs(lease) for lease in leases]
        active_pairs = [
            (lease, jobs[0])
            for lease, jobs in zip(leases, jobs_all)
            if jobs
        ]
        idle_leases = [
            lease
            for lease, jobs in zip(leases, jobs_all)
            if not jobs
        ]
        self.assertEqual(len(active_pairs), 3)
        self.assertEqual(len(idle_leases), 1)
        for _, job in active_pairs:
            self.assertEqual(job["channel"], "ic")
            self.assertEqual(job["event"]["id"], seed)

        # Use left-side OOC idle chat while two agents are thinking in IC (without bridge.status="thinking").
        self.send("哈哈先去倒杯水，等AI想完", "ooc")
        self.send("顺便聊聊刚才的线索", "ooc")

        # Neither active IC agent is interrupted; idle wake="free" agent is not dragged into OOC.
        for lease, job in active_pairs:
            (current,) = self.jobs(lease)
            self.assertEqual(current["id"], job["id"])
            self.assertEqual(current["channel"], "ic")
        for lease in idle_leases:
            self.assertEqual(self.jobs(lease), [])

        # Both thinking IC agents submit cleanly without 403 and without re-triggering each other.
        for idx, (lease, job) in enumerate(active_pairs, start=1):
            receipt = self.reply(lease, job["id"], f"场内回复 {idx}")
            self.assertIn("eventId", receipt)
        for lease in leases:
            self.assertEqual(self.jobs(lease), [])

    def test_ooc_mention_queues_behind_active_multi_agent_ic_job_without_cancelling(self):
        speaker = self.seat("Speaker")
        echo = self.seat("Echo", wake="free")
        idle = self.seat("IdleBot")
        lease_s, lease_e, lease_i = map(self.connect, (speaker, echo, idle))
        self.act("room.settings", publicLimit=3)

        # AI-to-AI mention in IC starts Echo thinking (bridge does not call bridge.status="thinking").
        # Budget fills to publicLimit=3: speaker wake (1) + tool chat.send (2) + Echo mention wake (3).
        self.act("ai.wake", seat=speaker["seat"])
        (speaker_job,) = self.jobs(lease_s)
        ai_event = self.bridge(
            lease_s, "chat.send", speaker_job["id"], channel="ic", text="@Echo 你先检查锁孔"
        )["id"]
        echo_ic = self.assert_wake(lease_e, "mention", ai_event, channel="ic", actor="ai")

        # Human uses left-side OOC idle chat to mention both busy Echo and idle IdleBot.
        ooc_echo = self.send("@Echo 场外问个问题", "ooc")
        ooc_idle = self.send("@IdleBot 场外陪我聊聊", "ooc")

        # Echo's in-flight IC job MUST remain intact (never cancelled/replaced by OOC).
        self.assertEqual(self.jobs(lease_e)[0]["id"], echo_ic["id"])
        self.assertEqual(self.jobs(lease_e)[0]["channel"], "ic")
        # Speaker's in-flight IC job ALSO remains intact.
        self.assertEqual(self.jobs(lease_s)[0]["id"], speaker_job["id"])
        # IdleBot can answer in OOC immediately without disrupting IC agents.
        idle_job = self.assert_wake(lease_i, "mention", ooc_idle, channel="ooc")

        # All active IC jobs finish cleanly without 403 or re-output.
        self.reply(lease_s, speaker_job["id"], "主持继续推进。")
        self.reply(lease_e, echo_ic["id"], "我伏低身子检查锁孔。")
        self.reply(lease_i, idle_job["id"], "场外随时在。")

        # Only AFTER Echo finishes its IC turn does the queued OOC mention activate.
        queued_ooc = self.assert_wake(lease_e, "mention", ooc_echo, channel="ooc")
        self.reply(lease_e, queued_ooc["id"], "场外回答你的问题。")
        self.assertEqual(self.jobs(lease_e), [])
        self.assertEqual(self.jobs(lease_s), [])
        self.assertEqual(self.jobs(lease_i), [])

    def test_dm_create_and_dm_mention_do_not_interrupt_active_ic_agents(self):
        alpha = self.seat("Alpha", wake="free")
        beta = self.seat("Beta", wake="free")
        lease_a, lease_b = map(self.connect, (alpha, beta))

        seed = self.send("推开地下室铁门。", "ic")
        job_a = self.assert_wake(lease_a, "free", seed, channel="ic")
        job_b = self.assert_wake(lease_b, "free", seed, channel="ic")
        before_access = self.user.api(f"/api/rooms/{self.rid}")["accessRevision"]

        dm = self.thread(alpha)
        after_access = self.user.api(f"/api/rooms/{self.rid}")["accessRevision"]
        self.assertEqual(after_access, before_access)

        dm_event = self.send("@Alpha 私聊同步一条秘密", dm)
        # Active IC turns stay untouched.
        self.assertEqual(self.jobs(lease_a)[0]["id"], job_a["id"])
        self.assertEqual(self.jobs(lease_b)[0]["id"], job_b["id"])

        self.reply(lease_a, job_a["id"], "Alpha 场内行动。")
        self.reply(lease_b, job_b["id"], "Beta 场内行动。")
        queued_dm = self.assert_wake(lease_a, "mention", dm_event, channel=dm)
        self.reply(lease_a, queued_dm["id"], "Alpha 私聊收到。")
        self.assertEqual(self.jobs(lease_a), [])
        self.assertEqual(self.jobs(lease_b), [])

    def test_archived_campaign_keeps_free_wake_in_ooc(self):
        bot = self.seat("Echo", wake="free")
        lease = self.connect(bot)
        self.act("room.archive", archived=True)
        ooc = self.send("结团后大家复盘聊聊", "ooc")
        job = self.assert_wake(lease, "free", ooc, channel="ooc")
        self.reply(lease, job["id"], "这场冒险很精彩。")
        self.assertEqual(self.jobs(lease), [])


if __name__ == "__main__":
    unittest.main()
