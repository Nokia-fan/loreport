"""First mentions sent during a portable Agent's room transfer, through HTTP."""

import unittest
from unittest.mock import patch

import test_agent_accounts as fixtures
import room
from room_runtime import AGENT_MOVE_TTL
from storage import load_room
from test_room import Player


class MoveMentionTests(unittest.TestCase):
    setUp = fixtures.AgentAccountTests.setUp
    auth = fixtures.AgentAccountTests.auth
    expect_http = fixtures.AgentAccountTests.expect_http
    make_agent = fixtures.AgentAccountTests.make_agent
    action = fixtures.AgentAccountTests.action
    pair = fixtures.AgentAccountTests.pair
    redeem = fixtures.AgentAccountTests.redeem
    target = fixtures.AgentAccountTests.target
    enter = fixtures.AgentAccountTests.enter
    state = fixtures.AgentAccountTests.state
    reply = fixtures.AgentAccountTests.reply
    make_room = fixtures.AgentAccountTests.make_room
    room_view = fixtures.AgentAccountTests.room_view
    join = fixtures.AgentAccountTests.join

    def online_agent(self, name="Echo"):
        agent = self.make_agent(name=name)
        token = self.redeem(self.pair(agent)["code"])["token"]
        return agent, token, self.enter(token, self.target(token))

    def test_auto_host_waits_for_moving_player_and_rejects_late_transfer(self):
        for late in (False, True):
            with self.subTest(late=late):
                agent, token, _ = self.online_agent("Echo" + str(late))
                rid = self.make_room()
                kp = self.owner.action(rid, "seat.add", {"name": "主持", "role": "kp"})
                credential = kp["credential"]
                manifest = self.owner.api("/api/bridge/identify", {"credential": credential})
                host = self.owner.api("/api/bridge/connect", {
                    "credential": credential, "manifest": manifest,
                })["lease"]
                sid = self.action(agent, "room", room=rid)["activeSeat"]
                trigger = self.owner.action(rid, "chat.send", {
                    "channel": "ic", "text": "请先查看", "mentions": [sid, kp["seat"]],
                })
                self.assertIn("connecting", [r["status"] for r in trigger["agentMentions"]])
                self.assertFalse(self.state(host)["jobs"])
                if late:
                    import time
                    with patch("scheduler.time.time", return_value=time.time() + AGENT_MOVE_TTL + 1):
                        turn, = self.state(host)["jobs"]
                        self.reply(host, turn["id"], "已裁定")
                lease = self.enter(token, self.target(token))
                if not late:
                    job, = self.state(lease)["jobs"]
                    self.assertEqual(job["event"]["id"], trigger["id"])
                    self.assertFalse(self.state(host)["jobs"])
                    self.reply(lease, job["id"], "已查看")
                    turn, = self.state(host)["jobs"]
                    self.reply(host, turn["id"], "已裁定")
                self.assertFalse(self.state(lease)["jobs"])
                self.assertFalse(self.state(host)["jobs"])

    def test_move_defers_first_mention_and_repeated_write_is_idempotent(self):
        agent, token, old_lease = self.online_agent()
        rid = self.make_room()
        invited = Player(self.origin)
        self.auth(invited, "Invited speaker")
        self.join(rid, invited)
        moved = self.action(agent, "room", room=rid)
        seat = moved["activeSeat"]
        self.assertTrue(moved["connecting"])
        self.assertFalse(moved["online"])
        self.expect_http(401, self.state, old_lease)

        payload = {"text": "@Echo first message"}
        original = invited.action(rid, "chat.send", payload, key="same-request")
        (notice,) = original["agentMentions"]
        self.assertEqual((notice["seat"], notice["status"]), (seat, "connecting"))
        self.assertGreater(notice["expiresInMs"], 0)
        self.assertLessEqual(notice["expiresInMs"], AGENT_MOVE_TTL * 1000)
        self.assertTrue(self.action(agent, "room", room=rid)["connecting"])
        self.assertEqual(
            invited.action(rid, "chat.send", payload, key="same-request"), original
        )
        later = invited.action(
            rid, "chat.send", {"text": "second message", "mentions": [seat]}
        )
        self.assertEqual(
            later["agentMentions"],
            [{"seat": seat, "status": "not_sent", "reason": "already_waiting"}],
        )

        lease = self.enter(token, self.target(token))
        (job,) = self.state(lease)["jobs"]
        self.assertEqual(self.state(lease)["jobs"], [job])
        self.assertEqual(job["event"]["id"], original["id"])
        self.assertEqual(
            (job["channel"], job["wakeReason"], job["wakeBy"]),
            ("ic", "mention", "human"),
        )
        receipt = self.reply(lease, job["id"], "received exactly once")
        self.assertEqual(self.state(lease)["jobs"], [])
        events = self.room_view(rid)["events"]
        self.assertEqual(
            [event["id"] for event in events if event["text"] == payload["text"]],
            [original["id"]],
        )
        reply = next(event for event in events if event["id"] == receipt["eventId"])
        self.assertEqual((reply["channel"], reply["seat"]), ("ic", seat))
        self.assertFalse(self.owner.api("/api/agents")["agents"][0]["connecting"])

    def test_private_mention_stays_in_original_authorized_channel(self):
        agent, token, _ = self.online_agent()
        rid = self.make_room()
        outsider = Player(self.origin)
        self.auth(outsider, "Outsider")
        self.join(rid, outsider)
        seat = self.action(agent, "room", room=rid)["activeSeat"]
        denied = outsider.action(
            rid, "thread.create", {"members": [self.room_view(rid)["me"]["id"]]}
        )
        result = outsider.action(
            rid,
            "chat.send",
            {
                "channel": denied["channel"],
                "text": "@Echo excluded",
                "mentions": [seat],
            },
        )
        self.assertNotIn("agentMentions", result)
        secret = self.owner.action(rid, "thread.create", {"members": [seat]})["channel"]
        result = self.owner.action(
            rid, "chat.send", {"channel": secret, "text": "private", "mentions": [seat]}
        )
        self.assertEqual(result["agentMentions"][0]["status"], "connecting")

        lease = self.enter(token, self.target(token))
        (job,) = self.state(lease)["jobs"]
        self.assertEqual(job["event"]["id"], result["id"])
        self.assertEqual(job["channel"], secret)
        reply = self.reply(lease, job["id"], "private reply")
        visible = {event["id"] for event in self.room_view(rid, outsider)["events"]}
        self.assertNotIn(result["id"], visible)
        self.assertNotIn(reply["eventId"], visible)

    def test_thread_initial_message_reports_authorized_mentions(self):
        agent, token, _ = self.online_agent()
        other, other_token, _ = self.online_agent("Other")
        rid = self.make_room()
        outsider = Player(self.origin)
        self.auth(outsider, "Outsider")
        self.join(rid, outsider)
        seat = self.action(agent, "room", room=rid)["activeSeat"]
        self.action(other, "room", room=rid)
        before = self.target(token)["accessRevision"]
        payload = {"members": [seat], "text": "@Echo @Other private question"}
        original = self.owner.action(rid, "thread.create", payload, key="same-thread")
        (notice,) = original["agentMentions"]
        self.assertEqual((notice["seat"], notice["status"]), (seat, "connecting"))
        self.assertGreater(notice["expiresInMs"], 0)
        self.assertEqual(original["channel"], "dm/" + original["id"])
        self.assertEqual(self.target(token)["accessRevision"], before)
        self.assertEqual(
            self.owner.action(rid, "thread.create", payload, key="same-thread"), original
        )
        empty = self.owner.action(rid, "thread.create", {"members": [seat]})
        self.assertNotIn("agentMentions", empty)
        ordinary = self.owner.action(
            rid, "thread.create", {"members": [seat], "text": "An ordinary opening"}
        )
        self.assertNotIn("agentMentions", ordinary)

        lease = self.enter(token, self.target(token))
        (job,) = self.state(lease)["jobs"]
        self.assertEqual(job["channel"], original["channel"])
        self.assertEqual(job["event"]["text"], payload["text"])
        reply = self.reply(lease, job["id"], "private answer")
        host_events = self.room_view(rid)["events"]
        self.assertEqual(
            [event["id"] for event in host_events if event["text"] == payload["text"]],
            [job["event"]["id"]],
        )
        outsider_view = self.room_view(rid, outsider)
        visible = {event["id"] for event in outsider_view["events"]}
        self.assertTrue({job["event"]["id"], reply["eventId"]}.isdisjoint(visible))
        self.assertNotIn(original["id"], {item["id"] for item in outsider_view["threads"]})
        other_lease = self.enter(other_token, self.target(other_token))
        other_state = self.state(other_lease)
        self.assertEqual(other_state["jobs"], [])
        self.assertNotIn(
            job["event"]["id"], {event["id"] for event in other_state["view"]["events"]}
        )

    def test_moving_twice_discards_the_old_mention(self):
        agent, token, origin_lease = self.online_agent()
        old, new = (
            self.make_room("Original destination"),
            self.make_room("New destination"),
        )
        seat = self.action(agent, "room", room=old)["activeSeat"]
        stale = self.target(token)
        result = self.owner.action(
            old, "chat.send", {"text": "old task", "mentions": [seat]}
        )
        self.assertEqual(result["agentMentions"][0]["status"], "connecting")
        moved = self.action(agent, "room", room=new)
        self.assertTrue(moved["connecting"])
        self.expect_http(401, self.state, origin_lease)
        self.expect_http(409, self.enter, token, stale)
        sent = self.owner.action(
            new, "chat.send", {"text": "new task", "mentions": [moved["activeSeat"]]}
        )
        self.assertEqual(sent["agentMentions"][0]["status"], "connecting")
        new_lease = self.enter(token, self.target(token))
        (job,) = self.state(new_lease)["jobs"]
        self.assertEqual(job["event"]["id"], sent["id"])

        self.assertEqual(self.action(agent, "room", room=old)["activeSeat"], seat)
        self.expect_http(401, self.state, new_lease)
        self.assertEqual(self.state(self.enter(token, self.target(token)))["jobs"], [])

    def test_generation_change_for_a_different_seat_invalidates_the_buffer(self):
        agent, token, _ = self.online_agent()
        rid = self.make_room()
        seat = self.action(agent, "room", room=rid)["activeSeat"]
        before = self.target(token)
        sent = self.owner.action(
            rid, "chat.send", {"text": "old generation", "mentions": [seat]}
        )
        self.assertEqual(sent["agentMentions"][0]["status"], "connecting")
        self.action(agent, "reset-seat", room=room.LOUNGE)
        after = self.target(token)
        self.assertEqual(after["seat"], seat)
        self.assertGreater(after["generation"], before["generation"])
        self.assertEqual(self.state(self.enter(token, after))["jobs"], [])

    def test_edit_cancels_transfer_even_when_event_stays_visible(self):
        agent, token, _ = self.online_agent()
        rid = self.make_room()
        seat = self.action(agent, "room", room=rid)["activeSeat"]
        sent = self.owner.action(
            rid, "chat.send", {"text": "will edit", "mentions": [seat]}
        )
        self.assertEqual(sent["agentMentions"][0]["status"], "connecting")
        self.owner.action(
            rid, "timeline.edit", {"event": sent["id"], "text": "visible edited text"}
        )
        replacement = self.owner.action(
            rid, "chat.send", {"text": "new mention", "mentions": [seat]}
        )
        self.assertEqual(replacement["agentMentions"][0]["status"], "connecting")
        state = self.state(self.enter(token, self.target(token)))
        (job,) = state["jobs"]
        self.assertEqual(job["event"]["id"], replacement["id"])
        event = next(
            event for event in state["view"]["events"] if event["id"] == sent["id"]
        )
        self.assertEqual(event["text"], "visible edited text")

    def test_public_mention_survives_unrelated_member_leaving(self):
        agent, token, _ = self.online_agent()
        rid = self.make_room()
        guest = Player(self.origin)
        self.auth(guest, "Guest")
        self.join(rid, guest)
        seat = self.action(agent, "room", room=rid)["activeSeat"]
        sent = self.owner.action(
            rid, "chat.send", {"text": "public", "mentions": [seat]}
        )
        self.assertEqual(sent["agentMentions"][0]["status"], "connecting")
        before = self.target(token)
        guest.action(rid, "room.leave", {})
        after = self.target(token)
        self.assertGreater(after["accessRevision"], before["accessRevision"])
        (job,) = self.state(self.enter(token, after))["jobs"]
        self.assertEqual(job["event"]["id"], sent["id"])

    def test_original_sender_leaving_makes_room_for_a_fresh_mention(self):
        agent, token, _ = self.online_agent()
        rid = self.make_room()
        guest = Player(self.origin)
        self.auth(guest, "First sender")
        self.join(rid, guest)
        seat = self.action(agent, "room", room=rid)["activeSeat"]
        original = guest.action(
            rid, "chat.send", {"text": "guest message", "mentions": [seat]}
        )
        self.assertEqual(original["agentMentions"][0]["status"], "connecting")
        guest.action(rid, "room.leave", {})
        replacement = self.owner.action(
            rid, "chat.send", {"text": "host message", "mentions": [seat]}
        )
        self.assertEqual(replacement["agentMentions"][0]["status"], "connecting")
        (job,) = self.state(self.enter(token, self.target(token)))["jobs"]
        self.assertEqual(job["event"]["id"], replacement["id"])

    def test_sender_downgrade_makes_room_for_a_fresh_ic_mention(self):
        agent, token, _ = self.online_agent()
        rid = self.make_room()
        guest = Player(self.origin)
        self.auth(guest, "First sender")
        self.join(rid, guest)
        guest_seat = self.room_view(rid, guest)["me"]["id"]
        seat = self.action(agent, "room", room=rid)["activeSeat"]
        original = guest.action(rid, "chat.send", {"text": "@Echo first IC"})
        self.assertEqual(original["agentMentions"][0]["status"], "connecting")
        self.owner.action(rid, "seat.update", {"seat": guest_seat, "role": "observer"})
        self.expect_http(403, guest.action, rid, "chat.send", {"text": "@Echo blocked"})
        replacement = self.owner.action(rid, "chat.send", {"text": "@Echo fresh IC"})
        (notice,) = replacement["agentMentions"]
        self.assertEqual((notice["seat"], notice["status"]), (seat, "connecting"))
        (job,) = self.state(self.enter(token, self.target(token)))["jobs"]
        self.assertEqual(job["event"]["id"], replacement["id"])
        self.assertIn(
            original["id"], {event["id"] for event in self.room_view(rid)["events"]}
        )

    def test_sender_downgrade_preserves_still_authorized_ooc_mention(self):
        agent, token, _ = self.online_agent()
        rid = self.make_room()
        guest = Player(self.origin)
        self.auth(guest, "First sender")
        self.join(rid, guest)
        guest_seat = self.room_view(rid, guest)["me"]["id"]
        seat = self.action(agent, "room", room=rid)["activeSeat"]
        original = guest.action(
            rid, "chat.send", {"channel": "ooc", "text": "@Echo first OOC"}
        )
        self.assertEqual(original["agentMentions"][0]["status"], "connecting")
        self.owner.action(rid, "seat.update", {"seat": guest_seat, "role": "observer"})
        later = self.owner.action(rid, "chat.send", {"channel": "ooc", "text": "@Echo later"})
        self.assertEqual(
            later["agentMentions"],
            [{"seat": seat, "status": "not_sent", "reason": "already_waiting"}],
        )
        (job,) = self.state(self.enter(token, self.target(token)))["jobs"]
        self.assertEqual(job["event"]["id"], original["id"])

    def test_private_mention_is_dropped_when_recipient_loses_access(self):
        agent, token, _ = self.online_agent()
        rid = self.make_room()
        seat = self.action(agent, "room", room=rid)["activeSeat"]
        channel = self.owner.action(rid, "thread.create", {"members": [seat]})[
            "channel"
        ]
        sent = self.owner.action(
            rid,
            "chat.send",
            {"channel": channel, "text": "private", "mentions": [seat]},
        )
        self.assertEqual(sent["agentMentions"][0]["status"], "connecting")
        self.owner.action(rid, "seat.update", {"seat": seat, "role": "observer"})
        self.assertEqual(self.state(self.enter(token, self.target(token)))["jobs"], [])

    def test_timeout_keeps_the_message_and_does_not_wake_a_late_connection(self):
        agent, token, _ = self.online_agent()
        rid = self.make_room()
        intermediate = self.make_room("Intermediate")
        clock = self.db._runtime.monotonic()
        with patch.object(
            self.db._runtime, "monotonic", return_value=clock
        ) as monotonic:
            self.assertTrue(self.action(agent, "room", room=intermediate)["connecting"])
            monotonic.return_value += AGENT_MOVE_TTL - 10
            seat = self.action(agent, "room", room=rid)["activeSeat"]
            sent = self.owner.action(rid, "chat.send", {"text": "@Echo expires"})
            self.assertEqual(sent["agentMentions"][0]["status"], "connecting")
            self.assertEqual(sent["agentMentions"][0]["expiresInMs"], 10_000)
            monotonic.return_value += 11
            self.assertFalse(self.owner.api("/api/agents")["agents"][0]["connecting"])
            late = self.owner.action(rid, "chat.send", {"text": "@Echo offline"})
            self.assertEqual(
                late["agentMentions"],
                [{"seat": seat, "status": "not_sent", "reason": "offline"}],
            )
            lease = self.enter(token, self.target(token))
            self.assertEqual(self.state(lease)["jobs"], [])
            self.assertIn(
                sent["id"], [event["id"] for event in self.room_view(rid)["events"]]
            )
            sent_again = self.owner.action(
                rid, "chat.send", {"text": "@Echo please answer"}
            )
            self.assertEqual(
                sent_again["agentMentions"], [{"seat": seat, "status": "scheduled"}]
            )
            self.assertEqual(
                self.state(lease)["jobs"][0]["event"]["id"], sent_again["id"]
            )

    def test_queue_respects_current_policy_and_per_message_limit(self):
        agent, token, _ = self.online_agent("One")
        other, other_token, _ = self.online_agent("Two")
        rid = self.make_room()
        seats = [
            self.action(item, "room", room=rid)["activeSeat"] for item in (agent, other)
        ]
        self.owner.action(rid, "room.settings", {"publicLimit": 1})
        result = self.owner.action(
            rid, "chat.send", {"channel": "ooc", "text": "@One @Two", "mentions": seats}
        )
        first, second = result["agentMentions"]
        self.assertEqual((first["seat"], first["status"]), (seats[0], "connecting"))
        self.assertEqual(
            second, {"seat": seats[1], "status": "not_sent", "reason": "limit"}
        )
        with self.db.transaction() as con:
            public = load_room(con, rid)["scheduler"]["chains"]["public"]
            self.assertEqual(public["count"], 0)
        self.owner.action(rid, "room.settings", {"frozen": True})
        self.owner.action(rid, "room.settings", {"frozen": False})
        for device in (token, other_token):
            self.assertEqual(
                self.state(self.enter(device, self.target(device)))["jobs"], []
            )

    def test_later_message_has_its_own_budget(self):
        agent, token, _ = self.online_agent("Echo")
        other, other_token, _ = self.online_agent("Other")
        rid = self.make_room()
        self.action(other, "room", room=rid)
        other_lease = self.enter(other_token, self.target(other_token))
        self.action(agent, "room", room=rid)
        self.owner.action(rid, "room.settings", {"publicLimit": 1})
        first = self.owner.action(rid, "chat.send", {"text": "@Echo first"})
        second = self.owner.action(rid, "chat.send", {"text": "@Other second"})
        self.assertEqual(first["agentMentions"][0]["status"], "connecting")
        self.assertEqual(second["agentMentions"][0]["status"], "scheduled")
        with self.db.transaction() as con:
            current_chain = load_room(con, rid)["scheduler"]["chains"]["public"]
            self.assertEqual(current_chain["count"], 1)
        lease = self.enter(token, self.target(token))
        (job,) = self.state(lease)["jobs"]
        (other_job,) = self.state(other_lease)["jobs"]
        self.assertEqual(job["event"]["id"], first["id"])
        self.assertEqual(other_job["event"]["id"], second["id"])
        with self.db.transaction() as con:
            scheduler = load_room(con, rid)["scheduler"]
            self.assertEqual(scheduler["chains"]["public"], current_chain)
            self.assertNotEqual(scheduler["jobs"][job["id"]]["epoch"], current_chain["epoch"])
        self.reply(lease, job["id"])
        self.reply(other_lease, other_job["id"])

    def test_full_original_epoch_cannot_spend_the_next_messages_budget(self):
        agent, token, _ = self.online_agent()
        other, other_token, _ = self.online_agent("Other")
        rid = self.make_room()
        other_seat = self.action(other, "room", room=rid)["activeSeat"]
        other_lease = self.enter(other_token, self.target(other_token))
        self.action(agent, "room", room=rid)
        self.owner.action(rid, "room.settings", {"publicLimit": 1})
        self.owner.action(rid, "chat.send", {"text": "@Other prior turn"})
        (busy,) = self.state(other_lease)["jobs"]
        original = self.owner.action(rid, "chat.send", {"text": "@Echo original mention"})
        self.assertEqual(original["agentMentions"][0]["status"], "connecting")
        with self.db.transaction() as con:
            chain = load_room(con, rid)["scheduler"]["chains"]["public"]
            self.assertEqual(chain["count"], 0)
        self.bridge.api(
            "/api/bridge/action",
            {
                "id": "spend-slot",
                "op": "chat.send",
                "job": busy["id"],
                "data": {"channel": "ooc", "text": "Other spends the free public slot"},
            },
            token=other_lease,
        )
        with self.db.transaction() as con:
            spent = load_room(con, rid)["scheduler"]["chains"]["public"]
            self.assertEqual(spent, {"epoch": chain["epoch"], "count": 1})
        lease = self.enter(token, self.target(token))
        self.assertEqual(self.state(lease)["jobs"], [])
        self.reply(other_lease, busy["id"])

        fresh = self.owner.action(rid, "chat.send", {"text": "@Other new message"})
        self.assertEqual(
            fresh["agentMentions"], [{"seat": other_seat, "status": "scheduled"}]
        )
        (fresh_job,) = self.state(other_lease)["jobs"]
        self.assertEqual(fresh_job["event"]["id"], fresh["id"])
        self.assertEqual(self.state(lease)["jobs"], [])
        with self.db.transaction() as con:
            scheduler = load_room(con, rid)["scheduler"]
            self.assertEqual(scheduler.get("mentions", {}), {})
            self.assertEqual(scheduler["chains"]["public"]["count"], 1)

    def test_unpaired_and_offline_seats_never_queue_after_move(self):
        disconnected, token, lease = self.online_agent("Stopped")
        self.bridge.api(
            "/api/bridge/action",
            {"id": "stop", "op": "bridge.status", "data": {"status": "offline"}},
            token=lease,
        )
        unpaired = self.make_agent(name="Unpaired")
        rid = self.make_room()
        moved = [
            self.action(agent, "room", room=rid) for agent in (disconnected, unpaired)
        ]
        self.assertFalse(any(agent["connecting"] for agent in moved))
        result = self.owner.action(rid, "chat.send", {"text": "@Stopped @Unpaired"})
        self.assertEqual(
            result["agentMentions"],
            [
                {"seat": agent["activeSeat"], "status": "not_sent", "reason": "offline"}
                for agent in moved
            ],
        )
        self.assertEqual(self.state(self.enter(token, self.target(token)))["jobs"], [])
