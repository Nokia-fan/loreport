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

    def test_all_eligible_players_then_one_host_without_retrigger(self):
        t = self.site
        seats = [t.seat(name, wake="free") for name in ("侦探", "医生", "向导")]
        leases = [t.connect(s) for s in seats]
        t.act("room.settings", publicLimit=1)
        with patch.object(scheduler, "HOST_PAUSE", 0):
            event = t.send("先分头调查", mentions=[seats[2]["seat"]])
            active = [(lease, job) for lease in leases for job in t.jobs(lease)]
            self.assertEqual(len(active), 3)
            self.assertIn(leases[2], [lease for lease, _ in active])
            self.assertFalse(self.jobs())
            for i, (lease, job) in enumerate(active):
                self.assertFalse(self.jobs())
                self.assertEqual(job["event"]["id"], event)
                t.reply(lease, job["id"], f"玩家行动{i} @引路人")
            host, = self.jobs()
            self.assertEqual(host["event"]["id"], event)
            view = t.user.api("/api/bridge/state", token=self.lease)["view"]
            lines = [e["text"] for e in view["events"] if e["channel"] == "ic"]
            self.assertEqual(lines[-3:], [f"玩家行动{i} @引路人" for i in range(3)])
            t.reply(self.lease, host["id"], "统一裁定")
            self.assertFalse(self.jobs())
            for lease in leases:
                self.assertFalse(t.jobs(lease))

    def test_two_humans_each_offer_every_ai_player_one_turn(self):
        t = self.site
        guest = player(t.user, t.rid)
        t.act("room.settings", publicLimit=2)
        leases = [t.connect(t.seat(name, wake="free")) for name in ("甲", "乙", "丙")]
        silent = t.connect(t.seat("仅点名"))
        first = t.send("第一条")
        for lease in leases:
            job, = t.jobs(lease)
            self.assertEqual(job["event"]["id"], first)
        data = {"channel": "ic", "text": "第二条", "mentions": [self.sid]}
        second = guest.action(t.rid, "chat.send", data, key="second")
        self.assertEqual(guest.action(t.rid, "chat.send", data, key="second"), second)
        for lease in reversed(leases):
            for source in (first, second["id"]):
                job, = t.jobs(lease)
                self.assertEqual(job["event"]["id"], source)
                self.assertFalse(self.jobs())
                t.reply(lease, job["id"], "已参与")
            self.assertFalse(t.jobs(lease))
        host, = self.jobs()
        self.assertEqual([e["id"] for e in host["hostBatch"]], [first])
        self.assertEqual(host["event"]["id"], second["id"])
        t.reply(self.lease, host["id"], "合并裁定")
        self.assertFalse(t.jobs(silent) or self.jobs())
        self.assertFalse(any(t.jobs(lease) for lease in leases))

    def test_one_slot_merged_players_and_pending_host_followup(self):
        t = self.site
        t.act("room.settings", publicLimit=1)
        seat = t.seat("侦探", wake="free")
        lease = t.connect(seat)
        t.send("查看")
        first, = t.jobs(lease)
        t.send("补充", mentions=[self.sid])
        self.assertFalse(self.jobs())
        t.reply(lease, first["id"], "我检查入口")
        supplement, = t.jobs(lease)
        self.assertEqual(supplement["text"], "补充")
        self.assertFalse(self.jobs())
        t.reply(lease, supplement["id"], "回应补充")
        host, = self.jobs()
        self.assertEqual([e["text"] for e in host["hostBatch"]], ["查看"])
        self.assertEqual(host["text"], "补充")
        t.bridge(self.lease, "bridge.status", host["id"], status="thinking")
        t.send("下一步", mentions=[self.sid])
        self.assertFalse(t.jobs(lease))
        self.assertEqual(self.jobs()[0]["id"], host["id"])
        t.reply(self.lease, host["id"], "第一次裁定")
        second, = t.jobs(lease)
        self.assertEqual(second["text"], "下一步")
        self.assertFalse(self.jobs())
        t.reply(lease, second["id"], "继续")
        follow, = self.jobs()
        self.assertEqual(follow["text"], "下一步")
        t.reply(self.lease, follow["id"], "第二次裁定")
        self.assertFalse(t.jobs(lease))
        self.assertFalse(self.jobs())

    def test_host_waits_for_draft_or_player_failure(self):
        t = self.site
        bot = t.seat("侦探", wake="free", draft=True)
        lease = t.connect(bot)
        for approve in (True, False):
            event = t.send("等待审核", mentions=[self.sid])
            job, = t.jobs(lease)
            t.reply(lease, job["id"], "审核行动")
            self.assertFalse(self.jobs())
            t.act("ai.draft", id=job["id"], approve=approve)
            host, = self.jobs()
            self.assertEqual(host["event"]["id"], event)
            t.reply(self.lease, host["id"])
            self.assertFalse(t.jobs(lease))
        t.send("任务失败", mentions=[self.sid])
        job, = t.jobs(lease)
        t.bridge(lease, "bridge.fail", job["id"], job=job["id"], reason="test")
        host, = self.jobs()
        self.assertEqual(host["text"], "任务失败")
        t.reply(self.lease, host["id"])
        self.assertFalse(t.jobs(lease))

    def test_busy_named_player_and_new_player_both_get_the_next_message(self):
        t = self.site
        t.act("room.settings", publicLimit=1)
        named = t.seat("侦探", wake="free")
        lease = t.connect(named)
        t.send("检查门锁")
        first, = t.jobs(lease)
        t.bridge(lease, "bridge.status", first["id"], status="thinking")
        other = t.connect(t.seat("新队友", wake="free"))
        second_id = t.send("请继续", mentions=[named["seat"], self.sid])
        self.assertFalse(self.jobs())
        teammate, = t.jobs(other)
        self.assertEqual(teammate["event"]["id"], second_id)
        t.reply(other, teammate["id"], "新队友响应")
        t.reply(lease, first["id"], "我开始检查")
        follow, = t.jobs(lease)
        self.assertEqual(follow["event"]["id"], second_id)
        self.assertFalse(self.jobs())
        t.reply(lease, follow["id"], "确认门锁")
        host, = self.jobs()
        self.assertEqual(host["text"], "请继续")
        t.reply(self.lease, host["id"])
        self.assertFalse(t.jobs(other))
        self.assertFalse(t.jobs(lease))

    def test_mixed_disconnect_zero_freeze_and_combat(self):
        t = self.site
        bot = t.seat("侦探", wake="free")
        lease = t.connect(bot)
        t.send("中途掉线", mentions=[self.sid])
        pending, = t.jobs(lease)
        t.bridge(lease, "bridge.status", None, status="offline")
        host, = self.jobs()
        self.assertEqual(host["text"], "中途掉线")
        t.reply(self.lease, host["id"])
        lease = t.connect(bot)
        self.assertFalse(t.jobs(lease))
        with self.assertRaises(HTTPError):
            t.reply(lease, pending["id"])
        t.act("room.settings", publicLimit=0)
        t.send("静默", mentions=[self.sid, bot["seat"]])
        self.assertFalse(t.jobs(lease))
        self.assertFalse(self.jobs())
        t.act("room.settings", publicLimit=2)
        t.send("待冻结", mentions=[self.sid])
        self.assertTrue(t.jobs(lease))
        t.act("room.settings", frozen=True)
        t.act("room.settings", frozen=False)
        self.assertFalse(t.jobs(lease))
        self.assertFalse(self.jobs())
        t.send("待切入战斗", mentions=[self.sid])
        self.assertTrue(t.jobs(lease))
        t.act("game.mode", mode="combat")
        self.assertFalse(t.jobs(lease))
        self.assertFalse(self.jobs())

    def test_each_message_reaches_all_players_and_manual_wake_does_not_skip_them(self):
        t = self.site
        leases = [t.connect(t.seat(name, wake="free")) for name in ("甲", "乙", "丙")]
        seen = []
        for n in range(3):
            t.send(f"第{n}轮")
            expedited = t.act("ai.wake", seat=self.sid)
            active = [(lease, job) for lease in leases for job in t.jobs(lease)]
            self.assertEqual(len(active), 3)
            self.assertFalse(self.jobs())
            for lease, job in active:
                seen.append(leases.index(lease))
                t.reply(lease, job["id"])
            host, = self.jobs()
            self.assertEqual((host["id"], host["wakeReason"]), (expedited["job"], "manual"))
            t.reply(self.lease, host["id"])
        self.assertEqual(sorted(seen), [0, 0, 0, 1, 1, 1, 2, 2, 2])

    def test_only_one_auto_host_and_no_player_slot_refund_on_host_failure(self):
        t = self.site
        other = t.act("seat.add", name="第二主持", role="kp")
        alternate = t.connect(other)
        lease = t.connect(t.seat("调查员", wake="free"))
        t.act("room.settings", publicLimit=1)
        t.send("点名主持", mentions=[other["seat"]])
        job, = t.jobs(lease)
        t.reply(lease, job["id"])
        self.assertFalse(self.jobs())
        host, = t.jobs(alternate)
        t.bridge(alternate, "bridge.fail", host["id"], job=host["id"], reason="test")
        from storage import load_room
        with t.db.transaction() as con:
            state = load_room(con, t.rid)["scheduler"]
            self.assertEqual(state["chains"]["public"]["count"], 1)
            self.assertFalse(state.get("hosting"))

    def test_unreviewed_player_draft_has_finite_host_deadline(self):
        from room import make_seat

        owner = make_seat("owner", "主人", "kp")
        host = make_seat("owner", "主持", "kp", "ai")
        guest = make_seat("owner", "调查员", "pl", "ai")
        host.update(status="online", wake="host")
        guest.update(status="online", wake="free", draft=True)
        room = dict(seats={s["id"]: s for s in (host, owner, guest)}, settings={"publicLimit": 1})
        event = dict(id=1, channel="ic", seat=owner["id"], version=1, text="查看")
        with patch("scheduler.time.time") as clock:
            clock.return_value = 1000
            scheduler.on_event(room, event, {host["id"]: "host", guest["id"]: "free"})
            job, = scheduler.jobs(room, guest["id"])
            scheduler.reply(room, guest, job["id"], "未批准的行动", None)
            self.assertEqual(scheduler.next_expiry(room), 1000 + scheduler.JOB_TTL)
            clock.return_value += scheduler.JOB_TTL
            turn, = scheduler.jobs(room, host["id"])
            self.assertEqual(turn["event"]["id"], 1)
            self.assertNotIn("未批准的行动", str(turn))

    def test_ooc_cannot_overwrite_multiple_ic_requests_for_busy_player(self):
        t = self.site
        bot = t.seat("调查员", wake="free")
        lease = t.connect(bot)
        t.send("甲")
        first, = t.jobs(lease)
        t.bridge(lease, "bridge.status", first["id"], status="thinking")
        for text in ("乙", "丙"):
            sent = t.act("chat.send", channel="ic", text=text, mentions=[bot["seat"]])
            self.assertEqual(sent["agentMentions"][0]["status"], "queued")
        t.send("场外", "ooc", mentions=[bot["seat"]])
        t.act("ai.wake", seat=self.sid)
        for text in ("甲", "乙", "丙"):
            job, = t.jobs(lease)
            self.assertEqual(job["text"], text)
            self.assertFalse(self.jobs())
            t.reply(lease, job["id"], "回应" + text)
        other, = t.jobs(lease)
        self.assertEqual((other["channel"], other["text"]), ("ooc", "场外"))
        host, = self.jobs()
        self.assertEqual([e["text"] for e in host["hostBatch"]] + [host["text"]], ["甲", "乙", "丙"])

    def test_two_hosts_wait_for_prior_players_and_ruling(self):
        t = self.site
        guest = player(t.user, t.rid)
        alternate = t.act("seat.add", name="第二主持", role="kp")
        second = t.connect(alternate)
        lease = t.connect(t.seat("调查员", wake="free"))
        t.send("先行动", mentions=[self.sid])
        action, = t.jobs(lease)
        guest.action(t.rid, "chat.send", {"text": "后行动", "channel": "ic", "mentions": [alternate["seat"]]})
        self.assertFalse(t.jobs(second))
        t.reply(lease, action["id"], "玩家甲")
        first, = self.jobs()
        self.assertFalse(t.jobs(second))
        self.assertFalse(t.jobs(lease))
        t.reply(self.lease, first["id"], "先裁定")
        next_action, = t.jobs(lease)
        self.assertEqual(next_action["text"], "后行动")
        self.assertFalse(t.jobs(second))
        t.reply(lease, next_action["id"], "玩家乙")
        final, = t.jobs(second)
        self.assertEqual(final["text"], "后行动")
        t.reply(second, final["id"], "后裁定")
        self.assertFalse(self.jobs() or t.jobs(second) or t.jobs(lease))

    def test_player_tool_mention_cannot_wake_host_twice(self):
        t = self.site
        lease = t.connect(t.seat("调查员", wake="free"))
        t.act("room.settings", publicLimit=4)
        t.send("查看门口", mentions=[self.sid])
        job, = t.jobs(lease)
        t.bridge(lease, "chat.send", job["id"], channel="ic", text="@引路人 我在检查")
        self.assertFalse(self.jobs())
        t.reply(lease, job["id"], "已完成")
        host, = self.jobs()
        self.assertEqual(host["text"], "查看门口")
        t.reply(self.lease, host["id"])
        self.assertFalse(self.jobs() or t.jobs(lease))

    def test_player_draft_cannot_be_published_after_disconnect_and_ruling(self):
        t = self.site
        lease = t.connect(t.seat("侦探", wake="free", draft=True))
        t.send("请检查", mentions=[self.sid])
        job, = t.jobs(lease)
        t.reply(lease, job["id"], "迟到的行动")
        t.bridge(lease, "bridge.status", None, status="offline")
        turn, = self.jobs()
        t.reply(self.lease, turn["id"], "已经裁定")
        with self.assertRaises(HTTPError):
            t.act("ai.draft", id=job["id"], approve=True)
        self.assertFalse(self.jobs())
        view = t.user.api("/api/rooms/" + t.rid)
        self.assertNotIn("迟到的行动", [e["text"] for e in view["events"]])

    def test_slow_player_does_not_extend_the_merge_window(self):
        t = self.site
        lease = t.connect(t.seat("侦探", wake="free"))
        with patch("scheduler.time.time", return_value=time.time()) as clock:
            t.send("第一批")
            first, = t.jobs(lease)
            clock.return_value += scheduler.HOST_MAX_WAIT + 1
            t.send("第二批", mentions=[self.sid])
            t.reply(lease, first["id"], "第一位回应")
            ruling, = self.jobs()
            self.assertEqual((ruling["text"], ruling["hostBatch"]), ("第一批", []))
            self.assertFalse(t.jobs(lease))
            t.reply(self.lease, ruling["id"], "第一批已完成")
            second, = t.jobs(lease)
            self.assertEqual(second["text"], "第二批")
            t.reply(lease, second["id"], "第二位回应")
            follow, = self.jobs()
            self.assertEqual((follow["text"], follow["hostBatch"]), ("第二批", []))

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

    def start_combat(self):
        t = self.site
        pl = player(t.user, t.rid)
        sid = pl.api("/api/rooms/" + t.rid)["me"]["id"]
        t.act("game.unit", id="pc", name="法师", seat=sid, score=24)
        t.act("game.unit", id="next", name="护卫", score=10)
        t.act("game.mode", mode="combat")
        t.act("game.next")
        return pl

    def test_mixed_table_switches_to_combat_and_back_without_stale_replies(self):
        t = self.site
        lease = t.connect(t.seat("同伴", wake="free"))
        t.act("room.settings", publicLimit=1)
        t.send("准备交涉", mentions=[self.sid])
        old, = t.jobs(lease)
        pl = self.start_combat()
        with self.assertRaises(HTTPError):
            t.reply(lease, old["id"], "过期交涉")
        with patch.object(scheduler, "HOST_PAUSE", 5):
            pl.action(t.rid, "game.roll", {"expression": "1d8"})
            t.send("结算攻击", mentions=[self.sid])
        self.assertFalse(t.jobs(lease))
        ruling, = self.jobs()
        self.assertEqual(ruling["combatHost"], "ruling")
        roll, = ruling["hostBatch"]
        self.assertTrue(roll["combatRoll"])
        with self.assertRaises(HTTPError):
            t.bridge(self.lease, "game.next", ruling["id"])
        t.reply(self.lease, ruling["id"], "攻击已结算")
        t.act("game.mode", mode="free")
        t.send("继续交涉", mentions=[self.sid])
        current, = t.jobs(lease)
        self.assertEqual(current["text"], "继续交涉")
        self.assertFalse(self.jobs())
        t.reply(lease, current["id"], "协助交涉")
        final, = self.jobs()
        self.assertEqual((final["text"], final["hostBatch"]), ("继续交涉", []))
        self.assertNotIn("combatHost", final)
        t.reply(self.lease, final["id"])
        self.assertFalse(t.jobs(lease) or self.jobs())

    def test_combat_roll_and_messages_are_one_ordered_decision(self):
        t = self.site
        pl = self.start_combat()
        with patch.object(scheduler, "HOST_PAUSE", 3):
            first = pl.action(t.rid, "chat.send", {"channel": "ic", "text": "施放火球术"})
            roll = {"expression": "8d6"}
            result = pl.action(t.rid, "game.roll", roll, key="roll1")
            self.assertEqual(pl.action(t.rid, "game.roll", roll, key="roll1"), result)
            last = t.send("补充目标", mentions=[self.sid])
        job, = self.jobs()
        self.assertEqual(job["combatHost"], "ruling")
        self.assertNotIn("decision", job)
        a, b = job["hostBatch"]
        self.assertEqual((a["id"], job["event"]["id"]), (first["id"], last))
        self.assertTrue(b["combatRoll"])
        self.assertIn("8d6 = " + str(result["total"]), b["text"])
        self.assertEqual(a["seat"], b["seat"])
        self.assertNotEqual(b["seat"], job["event"]["seat"])
        self.assertLess(a["id"], b["id"])
        self.assertLess(b["id"], last)
        ctx = {"job": job, "context": {"snapshot": t.user.api("/api/bridge/state", token=self.lease)["view"]}}
        for prompt in (json.loads(wake_transports._prompt(ctx)), turn_context.project(ctx, {"history": 0})):
            self.assertTrue(prompt["job"]["hostBatch"][1]["combatRoll"])
            self.assertIn("Do not end", prompt["context"]["combatGuide"])
        t.bridge(self.lease, "game.roll", job["id"], expression="1d20")
        t.reply(self.lease, job["id"], "已结算")
        self.assertFalse(self.jobs())
        view = pl.api("/api/rooms/" + t.rid)
        self.assertEqual(len(view["game"]["rolls"]), 2)
        self.assertEqual((view["game"]["current"], view["game"]["ended"]), ("pc", False))

    def test_combat_roll_during_thinking_and_explicit_handoff(self):
        t = self.site
        pl = self.start_combat()
        t.send("我来投", mentions=[self.sid])
        first, = self.jobs()
        t.bridge(self.lease, "bridge.status", first["id"], status="thinking")
        pl.action(t.rid, "chat.send", {"channel": "ic", "text": "改为范围伤害"})
        pl.action(t.rid, "game.roll", {"expression": "8d6"})
        self.assertEqual(self.jobs(), [first])
        pl.action(t.rid, "game.end_turn", {})
        t.reply(self.lease, first["id"], "等骰点")
        follow, = self.jobs()
        self.assertEqual(follow["combatHost"], "referee")
        self.assertEqual([e["text"] for e in follow["hostBatch"]], ["改为范围伤害"])
        self.assertTrue(follow["event"]["combatRoll"])
        t.bridge(self.lease, "game.next", follow["id"])
        t.reply(self.lease, follow["id"], "结算完毕，护卫行动")
        self.assertEqual(pl.api("/api/rooms/" + t.rid)["game"]["current"], "next")
        self.assertFalse(self.jobs())

    def test_combat_ruling_cannot_take_a_player_turn_even_with_drafts(self):
        t = self.site
        pl = self.start_combat()
        for draft in (False, True):
            t.act("seat.update", seat=self.sid, draft=draft)
            t.send("这次命中了吗", mentions=[self.sid])
            job, = self.jobs()
            for op, data in (
                ("game.next", {}), ("game.end_turn", {}), ("game.mode", {"mode": "free"}),
                ("game.focus", {"id": "next"}), ("game.unit_remove", {"id": "pc"}),
                ("game.unit_batch", {"units": [{"id": "pc", "active": False}]}),
                ("room.archive", {"archived": True}),
            ):
                with self.subTest(op=op, draft=draft), self.assertRaises(HTTPError) as err:
                    t.bridge(self.lease, op, job["id"], **data)
                self.assertEqual(err.exception.code, 403)
            t.reply(self.lease, job["id"], "仍在行动")
            if draft:
                t.act("ai.draft", id=job["id"], approve=True)
            game = pl.api("/api/rooms/" + t.rid)["game"]
            self.assertEqual((game["current"], game["ended"]), ("pc", False))

    def test_ending_during_ruling_only_hands_off_once(self):
        t = self.site
        pl = self.start_combat()
        pl.action(t.rid, "chat.send", {"channel": "ic", "text": "移动", "mentions": [self.sid]})
        ruling, = self.jobs()
        pl.action(t.rid, "game.end_turn", {})
        self.assertEqual(self.jobs(), [ruling])
        t.reply(self.lease, ruling["id"], "已结算移动")
        handoff, = self.jobs()
        self.assertEqual(handoff["combatHost"], "advance")
        view = t.user.api("/api/bridge/state", token=self.lease)["view"]
        prompt = json.loads(wake_transports._prompt({"job": handoff, "context": {"snapshot": view}}))
        self.assertIn("do not repeat", prompt["context"]["combatGuide"])
        self.assertNotIn("game.end_turn", wake_transports._codex_instructions(prompt))
        t.bridge(self.lease, "game.next", handoff["id"])
        t.reply(self.lease, handoff["id"], "下一位")
        self.assertFalse(self.jobs())

    def test_late_roll_after_explicit_end_is_processed_before_advancing(self):
        t = self.site
        pl = self.start_combat()
        pl.action(t.rid, "game.end_turn", {})
        advance, = self.jobs()
        with patch.object(scheduler, "HOST_PAUSE", 0):
            pl.action(t.rid, "game.roll", {"expression": "1d8"})
            with self.assertRaises(HTTPError) as denied:
                t.bridge(self.lease, "game.next", advance["id"])
            self.assertEqual(denied.exception.code, 403)
            t.reply(self.lease, advance["id"], "等待最后一次伤害")
            last, = self.jobs()
            self.assertTrue(last["event"]["combatRoll"])
            self.assertEqual(last["combatHost"], "referee")
            t.bridge(self.lease, "game.next", last["id"])
            t.reply(self.lease, last["id"], "已结算")
            self.assertFalse(self.jobs())
        self.assertEqual(pl.api("/api/rooms/" + t.rid)["game"]["current"], "next")

    def test_combat_single_host_survives_draft_and_roll_retraction(self):
        t = self.site
        pl = self.start_combat()
        second = t.act("seat.add", name="第二主持", role="kp")
        lease = t.connect(second)
        t.act("seat.update", seat=second["seat"], draft=True)
        pl.action(t.rid, "chat.send", {"channel": "ic", "text": "攻击", "mentions": [second["seat"]]})
        first, = t.jobs(lease)
        t.reply(lease, first["id"], "投伤害")
        pl.action(t.rid, "game.roll", {"expression": "1d8"})
        t.send("追加信息", mentions=[second["seat"]])
        self.assertFalse(self.jobs() or t.jobs(lease))
        t.act("ai.draft", id=first["id"], approve=True)
        follow, = t.jobs(lease)
        self.assertTrue(follow["hostBatch"][0]["combatRoll"])
        t.act("timeline.edit", event=follow["hostBatch"][0]["id"], hide=True)
        with self.assertRaises(HTTPError):
            t.reply(lease, follow["id"], "旧骰点作废")
        fresh, = t.jobs(lease)
        self.assertEqual((fresh["text"], fresh["hostBatch"]), ("追加信息", []))
        self.assertFalse(self.jobs())

    def test_each_handoff_advances_only_once_and_retries_replay(self):
        t = self.site
        pl = self.start_combat()
        pl.action(t.rid, "chat.send", {"channel": "ic", "text": "最后一次攻击"})
        pl.action(t.rid, "game.end_turn", {})
        job, = self.jobs()
        self.assertEqual(job["combatHost"], "referee")
        body = {"id": uid(), "op": "game.next", "job": job["id"], "data": {}}
        for _ in range(2):
            t.user.api("/api/bridge/action", body, token=self.lease)
        with self.assertRaises(HTTPError) as err:
            t.bridge(self.lease, "game.next", job["id"])
        self.assertEqual(err.exception.code, 403)
        t.reply(self.lease, job["id"], "下一位")
        self.assertEqual(pl.api("/api/rooms/" + t.rid)["game"]["current"], "next")
        t.act("game.next")
        pl.action(t.rid, "game.end_turn", {})
        standalone, = self.jobs()
        t.bridge(self.lease, "game.next", standalone["id"])
        with self.assertRaises(HTTPError):
            t.bridge(self.lease, "game.next", standalone["id"])
        t.reply(self.lease, standalone["id"])

    def test_human_advance_revokes_old_referee_and_staged_next(self):
        t = self.site
        pl = self.start_combat()
        pl.action(t.rid, "game.end_turn", {})
        old, = self.jobs()
        t.act("game.next")
        with self.assertRaises(HTTPError):
            t.bridge(self.lease, "game.next", old["id"])
        self.assertFalse(self.jobs())
        t.act("game.next")
        t.act("seat.update", seat=self.sid, draft=True)
        pl.action(t.rid, "game.end_turn", {})
        job, = self.jobs()
        t.bridge(self.lease, "game.next", job["id"])
        with self.assertRaises(HTTPError):
            t.bridge(self.lease, "game.next", job["id"])
        t.reply(self.lease, job["id"])
        t.act("game.next")
        self.assertFalse(t.user.api("/api/rooms/" + t.rid)["drafts"])

    def test_second_host_cannot_lose_a_late_correction(self):
        t = self.site
        pl = self.start_combat()
        other = t.act("seat.add", name="另一主持", role="kp")
        lease = t.connect(other)
        pl.action(t.rid, "game.end_turn", {})
        advance, = self.jobs()
        pl.action(t.rid, "chat.send", {"channel": "ic", "text": "补充目标", "mentions": [other["seat"]]})
        with self.assertRaises(HTTPError):
            t.bridge(self.lease, "game.next", advance["id"])
        t.reply(self.lease, advance["id"], "等待补充")
        follow, = self.jobs() + t.jobs(lease)
        self.assertEqual(follow["text"], "补充目标")
        self.assertEqual(follow["seat"], other["seat"])
        t.bridge(lease, "game.next", follow["id"])
        t.reply(lease, follow["id"])
        self.assertFalse(self.jobs() or t.jobs(lease))

    def _handoff_draft_before_correction(self, op, **data):
        t = self.site
        pl = self.start_combat()
        other = t.act("seat.add", name="另一主持", role="kp")
        lease = t.connect(other)
        t.act("seat.update", seat=self.sid, draft=True)
        pl.action(t.rid, "game.end_turn", {})
        job, = self.jobs()
        t.bridge(self.lease, op, job["id"], **data)
        t.reply(self.lease, job["id"], "待审交接")
        pl.action(t.rid, "chat.send", {"channel": "ic", "text": "更正目标", "mentions": [other["seat"]]})
        self.assertFalse(t.jobs(lease))
        if op == "game.next":
            with self.assertRaises(HTTPError) as err:
                t.act("ai.draft", id=job["id"], approve=True)
            self.assertEqual(err.exception.code, 403)
        snapshot = t.user.api("/api/rooms/" + t.rid)
        self.assertEqual(snapshot["game"]["current"], "pc")
        self.assertEqual([d["id"] for d in snapshot["drafts"]], [job["id"]])
        t.act("ai.draft", id=job["id"], approve=op != "game.next")
        follow, = t.jobs(lease)
        self.assertEqual((follow["text"], follow["combatHost"]), ("更正目标", "referee"))
        t.bridge(lease, "game.next", follow["id"])
        t.reply(lease, follow["id"])
        self.assertEqual(pl.api("/api/rooms/" + t.rid)["game"]["current"], "next")
        self.assertFalse(self.jobs() or t.jobs(lease))

    def test_second_host_waits_for_approval_of_standalone_roll(self):
        self._handoff_draft_before_correction("game.roll", expression="1d6")

    def test_second_host_waits_for_rejection_of_outdated_advance(self):
        self._handoff_draft_before_correction("game.next")

    def test_hide_last_merged_input_restores_only_end_turn(self):
        t = self.site
        pl = self.start_combat()
        event = pl.action(t.rid, "chat.send", {"channel": "ic", "text": "撤回此动作"})
        pl.action(t.rid, "game.end_turn", {})
        old, = self.jobs()
        t.act("timeline.edit", event=event["id"], hide=True)
        restored, = self.jobs()
        self.assertNotEqual(old["id"], restored["id"])
        self.assertEqual(restored["combatHost"], "advance")
        self.assertNotIn("撤回此动作", str(restored))
        t.bridge(self.lease, "game.next", restored["id"])
        t.reply(self.lease, restored["id"])
        self.assertFalse(self.jobs())

    def test_combat_roll_visibility_and_stale_turn(self):
        t = self.site
        pl = self.start_combat()
        with patch.object(scheduler, "HOST_PAUSE", 0):
            pl.action(t.rid, "game.roll", {"expression": "1d6", "visibility": "self_gm"})
            pl.action(t.rid, "game.roll", {"expression": "1d20", "initiative": True})
            t.send("不是行动", "ooc")
            self.assertFalse(self.jobs())
            pl.action(t.rid, "game.roll", {"expression": "1d8"})
            job, = self.jobs()
            self.assertEqual(job["channel"], "ic")
            self.assertTrue(job["event"]["combatRoll"])
            self.assertEqual(job["hostBatch"], [])
            t.act("game.next")
            self.assertFalse(self.jobs())
            with self.assertRaises(HTTPError):
                t.reply(self.lease, job["id"], "迟到的回复")
            t.act("seat.update", seat=self.sid, wake="mention")
            pl.action(t.rid, "game.roll", {"expression": "1d10"})
            self.assertFalse(self.jobs())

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
    def test_downloaded_worker_combat_inputs_and_slow_reply(self):
        from test_portable_bridge import PortableBridgeTests

        site = PortableBridgeTests()
        self.addCleanup(site.doCleanups)
        site.setUp()
        guest = player(site.owner, site.a)
        ai = site.owner.api("/api/agents", {"name": "战斗主持", "requestId": uid()})
        site.start(ai)
        sid = site.owner.api(site.agent + "/room", {"room": site.a, "role": "kp"})["activeSeat"]
        site.ready(site.a)
        exchange = wake.Exchange(site.exchange)
        url = "/api/rooms/" + site.a
        pl = guest.api(url)["me"]["id"]
        site.owner.action(site.a, "game.unit", {"id": "mage", "seat": pl, "name": "法师", "score": 24})
        site.owner.action(site.a, "game.mode", {"mode": "combat"})
        site.owner.action(site.a, "game.next", {})
        guest.action(site.a, "chat.send", {"channel": "ic", "text": "火球术"})
        guest.action(site.a, "chat.send", {"channel": "ic", "text": "我来投伤害"})
        first = site.eventually(exchange.poll)
        self.assertEqual(first["job"]["combatHost"], "ruling")
        self.assertEqual([e["text"] for e in first["job"]["hostBatch"]], ["火球术"])
        self.assertEqual(first["job"]["text"], "我来投伤害")
        roll = guest.action(site.a, "game.roll", {"expression": "8d6"}, key="damage")
        guest.action(site.a, "game.roll", {"expression": "8d6"}, key="damage")
        site.owner.action(site.a, "chat.send", {"channel": "ic", "text": "补充目标"})
        time.sleep(scheduler.HOST_PAUSE + 0.15)
        self.assertEqual(exchange.poll()["key"], first["key"])
        exchange.reply(first, {"text": "等待骰点"})
        follow = site.eventually(lambda: exchange.poll(skip=[first["key"]]))
        self.assertEqual(follow["job"]["text"], "补充目标")
        for prompt in (json.loads(wake_transports._prompt(follow, omit_trigger=True)),
                       turn_context.project(follow, {"history": 0})):
            item, = prompt["job"]["hostBatch"]
            self.assertTrue(item["combatRoll"])
            self.assertIn("8d6 = " + str(roll["total"]), item["text"])
            self.assertEqual(json.dumps(prompt, ensure_ascii=False).count(item["text"]), 1)
        exchange.reply(follow, {"text": "已结算伤害"})
        def published():
            return [e["text"] for e in site.owner.api(url)["events"] if e["seat"] == sid and e["channel"] == "ic"]
        site.eventually(lambda: len(published()) >= 2)
        self.assertEqual(published(), ["等待骰点", "已结算伤害"])
        game = guest.api(url)["game"]
        self.assertEqual((game["current"], game["ended"], len(game["rolls"])), ("mage", False, 1))
        self.assertIsNone(exchange.poll())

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
    def test_advance_excludes_late_inputs_and_rejected_prose(self):
        from bridge.client import HTTPAdapter, process_once
        from test_bridge_live import LiveBridgeTests

        site = LiveBridgeTests()
        self.addCleanup(site.doCleanups)
        site.setUp()
        site.human("seat.update", {"seat": site.seat, "role": "kp"})
        site.human("game.unit", {"id": "pc", "name": "法师", "seat": site.kp, "score": 20})
        site.human("game.unit", {"id": "npc", "name": "守卫", "score": 10})
        site.human("game.mode", {"mode": "combat"})
        site.human("game.next", {})
        site.human("game.end_turn", {})
        site.human("chat.send", {"channel": "ic", "text": "补充伤害"})
        site.human("game.roll", {"expression": "8d6"})
        adapter = HTTPAdapter("http://127.0.0.1:8099/unused", "fake")
        def step(text):
            reply = {"text": text, "intents": [{"op": "game.next", "data": {}}]}
            with patch.object(HTTPAdapter, "respond", autospec=True, return_value=reply) as respond:
                process_once(site.server, site.memory, adapter, site.owner["id"], site.policy)
            job, context = respond.call_args.args[1:3]
            return json.loads(wake_transports._prompt({"job": job, "context": context}, omit_trigger=True))
        prompt = step("已轮到守卫")
        view = site.server.state()["view"]
        self.assertEqual(view["game"]["current"], "pc")
        self.assertNotIn("已轮到守卫", [e["text"] for e in view["events"]])
        self.assertNotIn("补充伤害", json.dumps(prompt, ensure_ascii=False))
        self.assertNotIn("8d6 = ", json.dumps(prompt))
        self.assertFalse(prompt["context"]["snapshot"]["game"].get("rolls"))
        time.sleep(scheduler.HOST_PAUSE + .1)
        follow = step("结算完成")
        self.assertEqual(follow["job"]["hostBatch"][0]["text"], "补充伤害")
        self.assertIn("8d6 = ", follow["job"]["text"])
        self.assertEqual(site.server.state()["view"]["game"]["current"], "npc")

    def test_later_combat_roll_is_not_in_earlier_prompt_or_retry(self):
        from bridge.client import HTTPAdapter, process_once
        from test_bridge_live import LiveBridgeTests

        site = LiveBridgeTests()
        self.addCleanup(site.doCleanups)
        site.setUp()
        site.human("seat.update", {"seat": site.seat, "role": "kp"})
        site.human("game.mode", {"mode": "combat"})
        site.human("chat.send", {"channel": "ic", "text": "火球术", "mentions": [site.seat]})
        with patch.object(scheduler, "HOST_PAUSE", 0):
            site.human("game.roll", {"expression": "8d6", "label": "后续伤害"})
        adapter = HTTPAdapter("http://127.0.0.1:8099/unused", "fake")
        def capture(result):
            with patch.object(HTTPAdapter, "respond", autospec=True, return_value=result) as respond:
                process_once(site.server, site.memory, adapter, site.owner["id"], site.policy)
            job, context = respond.call_args.args[1:3]
            return json.loads(wake_transports._prompt({"job": job, "context": context}, omit_trigger=True))
        first = capture({"text": "检查", "continue": True, "intents": [
            {"op": "game.roll", "data": {"expression": "1d20"}},
        ]})
        retry = capture({"text": "等待伤害"})
        for prompt in (first, retry):
            self.assertEqual(prompt["job"]["text"], "火球术")
            self.assertNotIn("8d6 = ", json.dumps(prompt))
        follow = capture({"text": "伤害已结算"})
        self.assertTrue(follow["job"]["event"]["combatRoll"])
        self.assertIn("8d6 = ", follow["job"]["text"])
        # Random hexadecimal IDs can contain the substring "8d6".
        self.assertEqual(json.dumps(follow, ensure_ascii=False).count(follow["job"]["text"]), 1)
        for prompt in (first, retry, follow):
            rolls = prompt["context"]["snapshot"].get("game", {}).get("rolls", [])
            self.assertNotIn("8d6", [r["expression"] for r in rolls])
        self.assertFalse(site.server.state()["jobs"])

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

    def test_pending_ooc_does_not_spin_while_prior_host_is_thinking(self):
        from room import make_seat

        owner = make_seat("owner", "GM", "kp")
        host = make_seat("owner", "AI-KP", "kp", "ai")
        pl = make_seat("owner", "AI-PL", "pl", "ai")
        host["status"] = pl["status"] = "online"
        room = {"kind": "campaign", "settings": {"publicLimit": 4},
                "seats": {s["id"]: s for s in (owner, host, pl)}}
        sid, pid = host["id"], pl["id"]

        def send(i, channel, *targets):
            event = dict(id=i, seat=owner["id"], channel=channel, version=1, text=str(i))
            scheduler.on_event(room, event, dict.fromkeys(targets, "mention"))

        send(1, "ic", sid)
        send(2, "ooc", pid)
        send(3, "ic", sid, pid)
        send(4, "ooc", pid)
        state = room["scheduler"]
        jobs = {j["seat"]: j["id"] for j in state["jobs"].values()}
        scheduler.fail_job(room, pid, jobs[pid])
        self.assertIn(pid, state["mentions"])
        self.assertFalse(scheduler.needs_clean(room))
        scheduler.fail_job(room, sid, jobs[sid])
        action, = state["jobs"].values()
        self.assertEqual(action["event"]["id"], 3)
        scheduler.fail_job(room, pid, action["id"])
        self.assertEqual([j["event"]["id"] for j in state["jobs"].values() if j["seat"] == pid], [4])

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
