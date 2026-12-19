"""Automatic host scheduling, isolation and downloaded-bridge acceptance."""

import json
import time
import unittest
from unittest.mock import patch
from urllib.error import HTTPError

import scheduler
from bridge import dsh, turn_context, wake, wake_transports
from storage import uid
from test_room import Player


def player(owner, rid):
    guest = Player(owner.base)
    guest.api("/api/register", {"name": "水手", "password": "only-for-isolated-tests"})
    guest.api("/api/join", {"invite": owner.api("/api/rooms/" + rid)["invite"]})
    return guest


class AutoHostTests(unittest.TestCase):
    def setUp(self):
        from test_wake_mentions import WakeMentionTests

        self.site = t = WakeMentionTests()
        self.addCleanup(t.doCleanups)
        t.setUp()
        self.bot = t.act("seat.add", name="引路人", role="kp")
        self.sid = self.bot["seat"]
        self.lease = t.connect(self.bot)

    def jobs(self):
        return self.site.jobs(self.lease)

    def test_long_poll_releases_without_another_room_change(self):
        t = self.site
        guest = player(t.user, t.rid)
        t.send("我先点灯")
        guest.action(t.rid, "chat.send", {"channel": "ic", "text": "我来探路"})
        first = t.user.api("/api/bridge/state", token=self.lease)
        self.assertEqual(first["jobs"], [])
        start = time.monotonic()
        state = t.user.api(f"/api/bridge/state?since={first['cursor']}&wait=7", token=self.lease)
        self.assertLess(time.monotonic() - start, 5)
        job, = state["jobs"]
        self.assertEqual(job["text"], "我来探路")
        self.assertEqual(job["hostBatch"][0]["text"], "我先点灯")
        self.assertNotEqual(job["hostBatch"][0]["seat"], job["event"]["seat"])
        self.assertEqual(self.jobs()[0]["id"], job["id"])
        t.reply(self.lease, job["id"])
        self.assertEqual(self.jobs(), [])

    def test_mention_flushes_burst_and_opt_out_rejects_stale_reply(self):
        t = self.site
        t.send("先开门")
        t.send("有人吗", mentions=[self.sid])
        job, = self.jobs()
        self.assertEqual(job["wakeReason"], "mention")
        self.assertEqual([m["text"] for m in job["hostBatch"]], ["先开门"])
        t.send("再点灯")
        t.act("seat.update", seat=self.sid, wake="mention")
        self.assertFalse(self.jobs())
        with self.assertRaises(HTTPError) as cm:
            t.reply(self.lease, job["id"])
        self.assertEqual(cm.exception.code, 403)
        t.send("普通对话")
        self.assertFalse(self.jobs())
        t.send("点名", mentions=[self.sid])
        self.assertNotIn("hostBatch", self.jobs()[0])

    def test_manual_wake_flushes_pending_input_without_a_second_turn(self):
        t = self.site
        t.send("点灯")
        result = t.act("ai.wake", seat=self.sid)
        job, = self.jobs()
        self.assertEqual((job["id"], job["text"], job["wakeReason"]), (result["job"], "点灯", "manual"))
        t.reply(self.lease, job["id"])
        self.assertFalse(self.jobs())
        with t.db.transaction() as con:
            from storage import load_room
            self.assertFalse(load_room(con, t.rid)["scheduler"].get("hosting"))

    def test_draft_followup_and_separate_ooc_mention(self):
        t = self.site
        t.act("seat.update", seat=self.sid, draft=True)
        t.send("场外闲聊", "ooc")
        self.assertFalse(self.jobs())
        with patch.object(scheduler, "HOST_PAUSE", 0):
            t.send("第一轮")
            initial, = self.jobs()
            t.send("场外提问", "ooc", mentions=[self.sid])
            t.send("第二轮")
            self.assertEqual(self.jobs()[0]["id"], initial["id"])
            t.reply(self.lease, initial["id"])
            self.assertFalse(self.jobs())
            t.act("ai.draft", id=initial["id"], approve=False)
            question, = self.jobs()
            self.assertEqual(question["text"], "场外提问")
            t.reply(self.lease, question["id"])
            t.act("ai.draft", id=question["id"], approve=True)
            follow, = self.jobs()
            self.assertEqual(follow["text"], "第二轮")
            self.assertEqual(follow["channel"], "ic")

    def test_moderation_freeze_and_combat(self):
        t = self.site
        first = t.send("撤销我")
        t.send("保留我")
        t.act("timeline.edit", event=first, hide=True)
        t.send("继续", mentions=[self.sid])
        job, = self.jobs()
        self.assertEqual([e["text"] for e in job["hostBatch"]], ["保留我"])
        t.send("暂停之前")
        t.act("room.settings", frozen=True)
        t.act("room.settings", frozen=False)
        t.act("game.mode", mode="combat")
        t.send("战斗对话")
        self.assertFalse(self.jobs())
        t.act("game.mode", mode="free")
        t.send("重启", mentions=[self.sid])
        self.assertEqual(self.jobs()[0]["hostBatch"], [])

    def test_no_automatic_ai_echo_or_private_leak(self):
        t = self.site
        other = t.seat("同桌")
        lease = t.connect(other)
        t.act("ai.wake", seat=other["seat"])
        t.reply(lease, t.jobs(lease)[0]["id"], "AI 发言")
        self.assertFalse(self.jobs())
        ch = t.thread(other)
        t.send("私聊标记", ch)
        t.send("场外标记", "ooc")
        t.send("场内提问", mentions=[self.sid])
        job, = self.jobs()
        self.assertEqual(job["hostBatch"], [])
        self.assertEqual(job["text"], "场内提问")
        t.reply(self.lease, job["id"])
        t.act("room.settings", publicLimit=0)
        t.send("应当静默")
        self.assertFalse(self.jobs())

    def test_defaults_and_role_boundaries(self):
        t = self.site

        def mode():
            return next(s for s in t.user.api("/api/rooms/" + t.rid)["seats"] if s["id"] == self.sid)["wake"]

        self.assertEqual(mode(), "host")
        t.send("旧任务", mentions=[self.sid])
        t.act("seat.update", seat=self.sid, role="assistant")
        self.assertEqual(mode(), "mention")
        self.assertFalse(self.jobs())
        with self.assertRaises(HTTPError):
            t.act("seat.update", seat=self.sid, wake="host")
        t.act("seat.update", seat=self.sid, role="kp")
        self.assertEqual(mode(), "host")
        t.act("seat.update", seat=self.sid, wake="manual")
        t.act("seat.update", seat=self.sid, role="pl")
        t.act("seat.update", seat=self.sid, role="kp")
        self.assertEqual(mode(), "manual")
        self.assertEqual(scheduler.wake_mode({}, dict(kind="ai", role="kp", wake="mention")), "host")
        self.assertEqual(scheduler.wake_mode({}, dict(kind="ai", role="kp", wake="free")), "free")

    def test_explicit_host_turn_survives_actions_and_hands_off_to_combat(self):
        t = self.site
        t.send("开始战斗", mentions=[self.sid])
        job, = self.jobs()
        t.bridge(self.lease, "game.mode", job["id"], mode="combat")
        t.act("game.unit", id="host", name="主持单位", seat=self.sid, score=16)
        t.act("game.next")
        self.assertEqual(self.jobs()[0]["id"], job["id"])
        t.act("seat.update", seat=self.sid, wake="mention")
        combat, = self.jobs()
        self.assertNotEqual(combat["id"], job["id"])
        self.assertEqual(combat["decision"], "combat")

    def test_external_combat_start_discards_uncommitted_host_turn(self):
        t = self.site
        t.send("叙事", mentions=[self.sid])
        self.assertTrue(self.jobs())
        t.send("后续")
        t.act("game.mode", mode="combat")
        self.assertFalse(self.jobs())
        t.act("game.mode", mode="free")
        t.send("新开场", mentions=[self.sid])
        self.assertEqual(self.jobs()[0]["hostBatch"], [])

    def test_active_job_does_not_swallow_another_burst_or_duplicate_a_retry(self):
        t = self.site
        t.send("第一轮", mentions=[self.sid])
        job, = self.jobs()
        t.bridge(self.lease, "bridge.status", job["id"], status="thinking")
        with patch.object(scheduler, "HOST_BATCH_SIZE", 2):
            for n in range(5):
                t.user.action(t.rid, "chat.send", {"channel": "ic", "text": f"动作{n}"}, key=f"send-{n}")
            t.user.action(t.rid, "chat.send", {"channel": "ic", "text": "动作4"}, key="send-4")
        self.assertEqual(self.jobs()[0]["id"], job["id"])
        with patch.object(scheduler, "HOST_PAUSE", 0):
            t.send("补充", mentions=[self.sid])
        time.sleep(scheduler.HOST_PAUSE + 0.1)
        t.reply(self.lease, job["id"])
        messages = []
        for _ in range(3):
            follow, = self.jobs()
            messages.extend(e["text"] for e in follow["hostBatch"])
            messages.append(follow["text"])
            t.reply(self.lease, follow["id"])
        self.assertEqual(messages, [f"动作{n}" for n in range(5)] + ["补充"])
        self.assertFalse(self.jobs())

    def test_private_and_hidden_material_cannot_enter_host_batch(self):
        event = dict(channel="ic", kind="human", id=5, text="正常")
        job = dict(channel="ic", seat=self.sid, text="继续", event=event, hostBatch=[
            dict(event, channel="dm/private", text="私聊标记"),
            dict(event, acl={"permission": "cards"}, text="权限标记"),
            dict(event, hidden=True, text="隐藏标记"),
            dict(event, knowers=[self.sid], text="受限标记"),
        ])
        me = {"id": self.sid, "role": "kp"}
        turn = dict(job=job, context={"snapshot": {"me": me, "events": []}})
        for view in (json.loads(wake_transports._prompt(turn, public_only=True)),
                     json.loads(wake_transports._prompt(turn)), turn_context.project(turn, {})):
            self.assertEqual(view["job"]["hostBatch"], [])
            self.assertNotIn("标记", json.dumps(view, ensure_ascii=False))

    def test_disconnect_preserves_pending_draft_and_followup_but_no_offline_backfill(self):
        t = self.site
        t.act("seat.update", seat=self.sid, draft=True)
        t.send("观察")
        t.send("开门", mentions=[self.sid])
        first, = self.jobs()
        t.reply(self.lease, first["id"], "门打开了")
        with patch.object(scheduler, "HOST_PAUSE", 0):
            t.send("照明")
            t.bridge(self.lease, "bridge.status", None, status="offline")
            self.assertEqual(self.jobs(), [])
            drafts = t.user.api("/api/rooms/" + t.rid)["drafts"]
            self.assertEqual([d["id"] for d in drafts], [first["id"]])
            t.send("离线时不补发")
            t.act("ai.draft", id=first["id"], approve=True)
            self.assertFalse(self.jobs())
            self.lease = t.connect(self.bot)
            follow, = self.jobs()
            self.assertEqual(follow["text"], "照明")
            self.assertEqual(follow["hostBatch"], [])
            t.reply(self.lease, follow["id"], "灯亮了")
            t.act("ai.draft", id=follow["id"], approve=True)
            self.assertFalse(self.jobs())
        events = t.user.api("/api/rooms/" + t.rid)["events"]
        self.assertEqual([e["text"] for e in events if e["seat"] == self.sid], ["门打开了", "灯亮了"])

    def test_disconnect_and_reconnect_resume_the_same_inflight_job(self):
        t = self.site
        t.send("查验", mentions=[self.sid])
        first, = self.jobs()
        t.bridge(self.lease, "bridge.status", None, status="offline")
        self.assertFalse(self.jobs())
        self.lease = t.connect(self.bot)
        self.assertEqual(self.jobs()[0]["id"], first["id"])
        t.reply(self.lease, first["id"])
        self.assertFalse(self.jobs())

    def test_edit_during_review_keeps_other_speaker_ahead_of_followups(self):
        t = self.site
        guest = player(t.user, t.rid)
        t.act("seat.update", seat=self.sid, draft=True)
        edited = t.send("需要修订")
        guest.action(t.rid, "chat.send", {"channel": "ic", "text": "核对灯塔", "mentions": [self.sid]})
        first, = self.jobs()
        t.reply(self.lease, first["id"], "已过时")
        t.send("再读地图", mentions=[self.sid])
        t.act("timeline.edit", event=edited, text="已更正")
        self.assertFalse(t.user.api("/api/rooms/" + t.rid)["drafts"])
        retry, = self.jobs()
        self.assertNotEqual(retry["id"], first["id"])
        self.assertEqual((retry["text"], retry["hostBatch"]), ("核对灯塔", []))
        t.reply(self.lease, retry["id"], "灯塔在西边")
        t.act("ai.draft", id=retry["id"], approve=True)
        self.assertEqual(self.jobs()[0]["text"], "再读地图")

    def test_hide_trigger_revokes_old_job_and_requeues_surviving_message_once(self):
        t = self.site
        t.send("需要保留")
        hidden = t.send("待隐藏", mentions=[self.sid])
        first, = self.jobs()
        t.act("timeline.edit", event=hidden, hide=True)
        with self.assertRaises(HTTPError) as cm:
            t.reply(self.lease, first["id"])
        self.assertEqual(cm.exception.code, 403)
        retry, = self.jobs()
        self.assertEqual((retry["text"], retry["hostBatch"]), ("需要保留", []))
        t.reply(self.lease, retry["id"])
        self.assertFalse(self.jobs())

    def test_full_queue_can_fill_its_last_batch(self):
        t = self.site
        t.send("首条", mentions=[self.sid])
        first, = self.jobs()
        with patch.object(scheduler, "HOST_BACKLOG", 1), patch.object(scheduler, "HOST_BATCH_SIZE", 2):
            t.send("动作甲")
            t.send("动作乙", mentions=[self.sid])
            overflow = t.act("chat.send", channel="ic", text="动作丙", mentions=[self.sid])
            self.assertEqual(overflow["agentMentions"][0]["status"], "not_sent")
        t.reply(self.lease, first["id"])
        follow, = self.jobs()
        self.assertEqual([e["text"] for e in follow["hostBatch"]], ["动作甲"])
        self.assertEqual(follow["text"], "动作乙")

    def test_batch_deadline_and_long_draft_wait(self):
        from room import make_seat

        owner = make_seat("owner", "主人", "kp")
        host = make_seat("admin", "主持", "kp", "ai")
        host.update(status="online", draft=True)
        room = dict(seats={s["id"]: s for s in (host, owner)}, settings={"publicLimit": 1})
        sid = host["id"]

        def send(i):
            event = dict(id=i, channel="ic", seat=owner["id"], version=1, text=str(i))
            scheduler.on_event(room, event, {sid: "host"})

        with patch("scheduler.time.time") as clock:
            for now in range(5):
                clock.return_value = 1000 + now
                send(now)
                self.assertFalse(scheduler.jobs(room, sid))
            self.assertEqual(scheduler.next_expiry(room), 1005)
            clock.return_value = 1005
            job, = scheduler.jobs(room, sid)
            self.assertEqual(len(job["hostBatch"]), 4)
            scheduler.reply(room, host, job["id"], "草稿", None)
            send(5)
            clock.return_value += scheduler.JOB_TTL * 2
            self.assertFalse(scheduler.jobs(room, sid))
            scheduler.review(room, owner, job["id"], False, None, None)
            follow, = scheduler.jobs(room, sid)
            self.assertEqual(follow["event"]["id"], 5)


class PackagedHostTests(unittest.TestCase):
    def test_downloaded_worker_merges_players_and_queues_during_thinking(self):
        from test_portable_bridge import PortableBridgeTests

        site = PortableBridgeTests()
        self.addCleanup(site.doCleanups)
        site.setUp()
        guest = player(site.owner, site.a)
        agent = site.owner.api("/api/agents", {"name": "自动主持", "requestId": uid()})
        site.start(agent)
        sid = site.owner.api(site.agent + "/room", {"room": site.a, "role": "kp"})["activeSeat"]
        site.ready(site.a)
        exchange = wake.Exchange(site.exchange)

        def say(who, text, channel="ic"):
            who.action(site.a, "chat.send", {"channel": channel, "text": text})

        def inspect(turn, first, last):
            for view in (
                json.loads(wake_transports._prompt(turn, omit_trigger=True)),
                json.loads(wake_transports._prompt(turn, public_only=True)),
                turn_context.project(turn, {"history": 0}),
            ):
                self.assertIn("job.hostBatch", wake_transports._codex_instructions(view))
                self.assertIn("job.hostBatch", dsh._instructions(view))
                self.assertEqual([item["text"] for item in view["job"]["hostBatch"]], [first])
                self.assertEqual(view["job"]["text"], last)
                self.assertNotEqual(view["job"]["event"]["seat"], view["job"]["hostBatch"][0]["seat"])

        say(site.owner, "我检查船舱")
        say(guest, "我在门口望风")
        first = site.eventually(exchange.poll)
        inspect(first, "我检查船舱", "我在门口望风")
        say(guest, "我听到脚步声")
        say(site.owner, "场外闲聊", "ooc")
        say(site.owner, "我收起灯")
        time.sleep(scheduler.HOST_PAUSE + 0.2)
        self.assertEqual(exchange.poll()["key"], first["key"])
        self.assertEqual(exchange.reply(first, {"text": "舱内空无一人。"}), {"queued": True})
        follow = site.eventually(lambda: exchange.poll(skip=[first["key"]]))
        inspect(follow, "我听到脚步声", "我收起灯")
        self.assertEqual(exchange.reply(follow, {"text": "脚步停在门外。"}), {"queued": True})

        def published():
            events = site.owner.api("/api/rooms/" + site.a)["events"]
            return [e["text"] for e in events if e["seat"] == sid and e["channel"] == "ic"]

        site.eventually(lambda: len(published()) >= 2)
        self.assertEqual(published(), ["舱内空无一人。", "脚步停在门外。"])
        self.assertIsNone(exchange.poll())

        # Switch rooms with a pending batch. The previous assignment must
        # never reappear on the new seat, even after switching back again.
        say(guest, "上一桌的动作")
        site.move(site.b)
        site.ready(site.b)
        time.sleep(scheduler.HOST_PAUSE + 0.1)
        self.assertIsNone(exchange.poll())
        site.move(site.a)
        site.ready(site.a)
        self.assertIsNone(exchange.poll())


class HostInferenceTests(unittest.TestCase):
    def test_loopback_inference_during_concurrent_human_messages(self):
        from concurrent.futures import ThreadPoolExecutor
        from http.server import ThreadingHTTPServer
        from threading import Event, Thread

        from bridge.client import HTTPAdapter, process_once
        from test_bridge_live import LiveBridgeTests, ModelHandler

        site = LiveBridgeTests()
        self.addCleanup(site.doCleanups)
        site.setUp()
        site.human("seat.update", {"seat": site.seat, "role": "kp"})
        guest = player(site.browser, site.room_id)
        prompts = []
        started, resume = Event(), Event()

        class Host(ModelHandler):
            def do_POST(self):
                data = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                prompt = json.loads(data["messages"][0]["content"])
                prompts.append(prompt)
                if len(prompts) == 1:
                    started.set()
                    resume.wait(8)
                job = prompt["job"]
                texts = [item["text"] for item in job["hostBatch"]] + [job["text"]]
                text = "受理：" + "、".join(texts)
                body = json.dumps({"choices": [{"message": {"content": text}}]}).encode()
                self.send_response(200)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

        model = ThreadingHTTPServer(("127.0.0.1", 0), Host)
        worker = Thread(target=model.serve_forever, daemon=True)
        worker.start()
        self.addCleanup(worker.join, 5)
        self.addCleanup(model.server_close)
        self.addCleanup(model.shutdown)
        adapter = HTTPAdapter(f"http://127.0.0.1:{model.server_port}/v1/chat/completions", "test-host")

        def process():
            process_once(site.server, site.memory, adapter, site.owner["id"], site.policy)

        def say(who, text):
            who.action(site.room_id, "chat.send", {"channel": "ic", "text": text})

        with patch.object(scheduler, "HOST_PAUSE", 0.3):
            say(site.browser, "甲先出发")
            say(guest, "乙跟随")
            time.sleep(0.4)
            with ThreadPoolExecutor(max_workers=1) as pool:
                in_flight = pool.submit(process)
                try:
                    self.assertTrue(started.wait(5))
                    say(guest, "乙检查暗门")
                    say(site.browser, "甲查验地图")
                    time.sleep(0.4)
                finally:
                    resume.set()
                in_flight.result(timeout=8)
            # The next batch is already reserved. A third action arriving
            # before the next bridge sync must not be answered twice.
            say(guest, "乙拿出火把")
            process()
            time.sleep(0.4)
            process()
            process()
        self.assertEqual(len(prompts), 3)
        self.assertIn("job.hostBatch", prompts[0]["instruction"])
        self.assertNotIn("乙拿出火把", json.dumps(prompts[1], ensure_ascii=False))
        view = site.browser.api("/api/rooms/" + site.room_id)
        self.assertEqual(
            [e["text"] for e in view["events"] if e["seat"] == site.seat and e["channel"] == "ic"],
            ["受理：甲先出发、乙跟随", "受理：乙检查暗门、甲查验地图", "受理：乙拿出火把"],
        )

    def test_memory_citation_of_host_batch_commits_via_mcp(self):
        from bridge import client
        from integrations import mcp_stdio
        from test_bridge_live import LiveBridgeTests

        site = LiveBridgeTests()
        self.addCleanup(site.doCleanups)
        site.setUp()
        site.human("seat.update", {"seat": site.seat, "role": "kp"})
        first_id = site.human("chat.send", {"channel": "ic", "text": "甲拾起黄铜钥匙"})["id"]
        site.human("chat.send", {"channel": "ic", "text": "乙推开木门", "mentions": [site.seat]})
        adapter = client.FileAdapter(site.root / "exchange", strict_access=True)
        client.process_once(site.server, site.memory, adapter, site.owner["id"], site.policy)
        turn = mcp_stdio.next_wake(adapter.root)
        self.assertEqual([e["id"] for e in turn["job"]["hostBatch"]], [first_id])
        # wake_transports._scope_reply retains hostBatch ID
        prompt = json.loads(wake_transports._prompt(turn, omit_trigger=True))
        scoped = wake_transports._scope_reply(
            {"text": "记下钥匙", "memory": {"campaign": [{"text": "甲有黄铜钥匙", "event": first_id}]}},
            prompt,
        )
        self.assertEqual(scoped["memory"]["campaign"][0]["event"], first_id)
        # MCP reply validates memory against hostBatch and commits to campaign.json
        mcp_stdio.tool(
            adapter.root,
            "reply",
            {"key": turn["key"], "text": "好的", "memory": scoped["memory"]},
        )
        client.process_once(site.server, site.memory, adapter, site.owner["id"], site.policy)
        campaign = client.load_json(site.memory.root / "campaign.json", {})
        self.assertTrue(
            any(f.get("source", {}).get("event") == first_id for f in campaign.get("facts", []))
        )

    def test_manual_wake_cleans_expired_job_before_expediting_host_queue(self):
        from room import make_seat

        owner = make_seat("owner", "GM", "kp")
        host = make_seat("owner", "AI-KP", "kp", "ai")
        host["status"] = "online"
        room = {"id": "r1", "kind": "campaign", "seats": {owner["id"]: owner, host["id"]: host}, "settings": {"publicLimit": 5}}
        st = scheduler._state(room)
        # Case 1: quiet window (due > now) with stale expired job
        scheduler.on_event(room, {"id": 1, "channel": "ic", "seat": owner["id"], "version": 1, "text": "开门"}, {host["id"]: "host"})
        queued_id = st["hosting"][host["id"]][0]["id"]
        st["jobs"]["expired"] = {
            "id": "expired", "seat": host["id"], "channel": "ic", "event": {"id": 0, "channel": "ic"},
            "text": "old", "expires": time.time() - 10, "process": "other", "deadline": 0, "epoch": "e0", "turn": None,
        }
        manual_id = scheduler.wake(room, host["id"], {"id": 2, "channel": "ic", "seat": owner["id"], "text": ""}, manual=True)
        self.assertEqual(manual_id, queued_id)
        self.assertEqual(list(st["jobs"]), [queued_id])
        self.assertEqual(st["jobs"][queued_id]["wakeReason"], "manual")
        self.assertFalse(st.get("hosting"))
        # Case 2: already-due batch released during _clean() returns its ID instead of None
        st["jobs"].clear()
        with patch.object(scheduler, "HOST_PAUSE", 0):
            scheduler.on_event(room, {"id": 3, "channel": "ic", "seat": owner["id"], "version": 1, "text": "点灯"}, {host["id"]: "host"})
            # Move it back into hosting with due in the past alongside an expired job
            moved = st["jobs"].pop(next(iter(st["jobs"])))
            st.setdefault("hosting", {})[host["id"]] = [{
                "id": moved["id"], "events": [moved["event"]], "epoch": moved["epoch"],
                "due": time.time() - 1, "start": time.time() - 2, "sealed": True, "bytes": 0, "mention": False,
            }]
        st["jobs"]["expired2"] = {
            "id": "expired2", "seat": host["id"], "channel": "ic", "event": {"id": 0, "channel": "ic"},
            "text": "old", "expires": time.time() - 10, "process": "other", "deadline": 0, "epoch": "e0", "turn": None,
        }
        released = scheduler.wake(room, host["id"], {"id": 4, "channel": "ic", "seat": owner["id"], "text": ""}, manual=True)
        self.assertEqual(released, moved["id"])
        self.assertEqual(st["jobs"][moved["id"]]["wakeReason"], "manual")
        self.assertFalse(st.get("hosting"))

    def test_next_expiry_ignores_infinite_host_deadlines(self):
        from room import make_seat

        owner = make_seat("owner", "GM", "kp")
        host = make_seat("owner", "AI-KP", "kp", "ai")
        host["status"] = "offline"
        room = {"id": "r1", "kind": "campaign", "seats": {owner["id"]: owner, host["id"]: host}, "settings": {"publicLimit": 5}}
        st = scheduler._state(room)
        st["hosting"] = {host["id"]: [{
            "id": "g1", "events": [{"id": 1, "channel": "ic", "seat": owner["id"], "version": 1}],
            "epoch": "e0", "due": time.time() + 1, "start": time.time(), "sealed": False, "bytes": 10, "mention": False,
        }]}
        self.assertIsNone(scheduler.next_expiry(room))

    def test_timeline_changed_releases_handoff_on_deleted_non_batch_job(self):
        from room import make_seat

        owner = make_seat("owner", "GM", "kp")
        host = make_seat("owner", "AI-KP", "kp", "ai")
        host["status"] = "online"
        unit = {"id": "u1", "name": "主持单位", "seat": host["id"], "controller": host["id"], "active": True}
        room = {
            "id": "r1",
            "kind": "campaign",
            "seats": {owner["id"]: owner, host["id"]: host},
            "settings": {"publicLimit": 5},
            "game": {"mode": "combat", "round": 1, "current": "u1", "ended": False, "initiative": [unit]},
        }
        st = scheduler._state(room)
        turn = scheduler._turn(room)
        st["jobs"]["old"] = {
            "id": "old",
            "seat": host["id"],
            "channel": "ic",
            "event": {"id": 5, "channel": "ic", "seat": owner["id"], "hidden": False},
            "text": "开始",
            "epoch": "e0",
            "turn": turn,
            "expires": time.time() + 60,
            "handoff": {
                "kind": "turn",
                "turn": turn,
                "event": {"id": 6, "channel": "ic", "seat": owner["id"], "text": "轮到你了"},
                "fromReaction": False,
            },
        }
        scheduler.timeline_changed(room, {"id": 5, "channel": "ic", "hidden": True, "revision": 10})
        self.assertNotIn("old", st["jobs"])
        self.assertEqual(len(st["jobs"]), 1)
        new_job = next(iter(st["jobs"].values()))
        self.assertEqual(new_job.get("wakeReason"), "turn")
        self.assertEqual(new_job.get("combatKind"), "turn")
