"""Device status privacy, assignment boundaries, and server-owned reply outcomes."""

import copy
import json
import unittest

import room
from room_runtime import AGENT_REPORT_TTL, AGENT_REPLY_TTL, RoomRuntime
from tests import test_agent_accounts as fixtures
from tests.test_room import Player


class AgentReportTests(unittest.TestCase):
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

    def setup_agent(self):
        agent = self.make_agent()
        token = self.redeem(self.pair(agent)["code"])["token"]
        return agent, token, self.target(token)

    def payload(self, target):
        return {
            "generation": target["generation"],
            "target": {k: target[k] for k in ("room", "seat", "accessRevision")},
            "bridge": {"state": "ready", "recovery": "memory"},
            "wake": {
                "host": "dsh",
                "capability": "cold",
                "verification": "probed",
                "state": "waiting",
            },
        }

    def send_report(self, token, payload):
        return self.bridge.api("/api/bridge/agent-report", payload, token=token)

    def item(self):
        return self.owner.api("/api/agents")["agents"][0]

    def test_strict_allowlist_auth_and_private_projection(self):
        agent, token, target = self.setup_agent()
        payload = self.payload(target)
        self.assertEqual(self.send_report(token, payload), {"ok": True})
        item = self.item()
        self.assertEqual(item["bridge"]["state"], "ready")
        self.assertIsInstance(item["bridge"]["lastSeenAt"], int)
        self.assertEqual(item["wake"], payload["wake"])
        self.assertIsNone(item["lastReply"])
        other = Player(self.origin)
        self.auth(other, "Other")
        self.assertEqual(other.api("/api/agents")["agents"], [])
        self.expect_http(401, self.send_report, "invalid", payload)
        lease = self.enter(token, target)
        self.expect_http(401, self.send_report, lease, payload)
        variants = []
        for path, value in [
            ((), {"text": "private marker"}),
            (("bridge",), {"text": "private marker"}),
            (("wake",), {"eventId": 123}),
            (("target",), {"owner": "secret"}),
        ]:
            bad = copy.deepcopy(payload)
            dst = bad
            for part in path:
                dst = dst[part]
            dst.update(value)
            variants.append(bad)
        for section, field, value in [
            (None, "generation", True),
            ("target", "accessRevision", True),
            ("bridge", "state", "published"),
            ("bridge", "recovery", "disk"),
            ("wake", "verification", "verified"),
            ("wake", "host", []),
            ("wake", "capability", "verified"),
            ("wake", "state", "published"),
        ]:
            bad = copy.deepcopy(payload)
            (bad if section is None else bad[section])[field] = value
            variants.append(bad)
        for host in ("antigravity", "webhook", "qq", "other"):
            bad = copy.deepcopy(payload)
            bad["wake"]["host"] = host
            variants.append(bad)
        for bad in variants:
            with self.subTest(bad=bad):
                self.expect_http(400, self.send_report, token, bad)
        self.assertNotIn("private marker", json.dumps(self.item()))
        with self.db.transaction() as con:
            self.assertNotIn("private marker", "\n".join(con.iterdump()))

    def test_move_return_revision_and_revocation_isolate_reports(self):
        agent, token, first = self.setup_agent()
        self.send_report(token, self.payload(first))
        campaign = self.make_room()
        self.action(agent, "room", room=campaign)
        self.assertIsNone(self.item()["bridge"])
        self.expect_http(409, self.send_report, token, self.payload(first))
        current = self.target(token)
        self.send_report(token, self.payload(current))
        self.owner.action(
            campaign, "seat.update", {"seat": current["seat"], "draft": True}
        )
        self.assertIsNotNone(self.item()["wake"])
        self.assertEqual(self.send_report(token, self.payload(current)), {"ok": True})
        self.action(agent, "room", room="lounge")
        self.assertIsNone(self.item()["bridge"])
        self.expect_http(409, self.send_report, token, self.payload(first))
        self.action(agent, "disconnect")
        self.expect_http(401, self.send_report, token, self.payload(first))
        self.assertIsNone(self.item()["lastReply"])

    def test_unassigned_target_has_generation(self):
        agent, token, _ = self.setup_agent()
        with self.db.transaction(True) as con:
            con.execute(
                "UPDATE agent_accounts SET active_room=NULL, generation=generation+1 WHERE id=?",
                (agent["id"],),
            )
        snapshot = self.bridge.api("/api/bridge/agent-target", token=token)
        self.assertIsNone(snapshot["target"])
        payload = {
            "generation": snapshot["generation"],
            "target": None,
            "bridge": {"state": "waiting", "recovery": "secure"},
            "wake": {
                "host": "other",
                "capability": "manual",
                "verification": "unknown",
                "state": "disabled",
            },
        }
        self.assertEqual(self.send_report(token, payload), {"ok": True})
        self.assertEqual(self.item()["bridge"]["state"], "waiting")

    def test_owner_loses_and_regains_room_access(self):
        agent, token, _ = self.setup_agent()
        host = Player(self.origin)
        self.auth(host, "Host")
        campaign = self.make_room(player=host)
        self.join(campaign, self.owner, host)
        self.action(agent, "room", room=campaign)
        target = self.target(token)
        self.send_report(token, self.payload(target))
        member = self.room_view(campaign)["me"]["id"]
        host.action(campaign, "seat.update", {"seat": member, "role": "observer"})
        self.assertEqual(self.item()["activeRoom"], room.LOUNGE)
        self.assertIsNone(self.item()["bridge"])
        self.expect_http(409, self.send_report, token, self.payload(target))
        host.action(campaign, "seat.update", {"seat": member, "role": "pl"})
        self.action(agent, "room", room=campaign)
        self.assertIsNone(self.item()["bridge"])
        self.expect_http(409, self.send_report, token, self.payload(target))

    def test_actual_reply_and_draft_review(self):
        agent, token, target = self.setup_agent()
        lease = self.enter(token, target)
        self.owner.action(
            room.LOUNGE, "chat.send", {"channel": "ooc", "text": "trigger"}
        )
        job = self.state(lease)["jobs"][0]
        result = self.reply(lease, job["id"], "server published")
        self.assertIn("eventId", result)
        self.assertEqual(self.item()["lastReply"]["result"], "published")
        self.assertEqual(set(self.item()["lastReply"]), {"result", "at"})
        campaign = self.make_room()
        self.action(agent, "room", room=campaign, role="assistant")
        target = self.target(token)
        lease = self.enter(token, target)
        self.owner.action(
            campaign, "seat.update", {"seat": target["seat"], "draft": True}
        )
        for approve in (True, False):
            self.owner.action(campaign, "ai.wake", {"seat": target["seat"]})
            job = self.state(lease)["jobs"][0]
            self.assertEqual(
                self.reply(lease, job["id"], "draft text"), {"draftPending": True}
            )
            self.assertEqual(self.item()["lastReply"]["result"], "draft_pending")
            self.owner.action(
                campaign, "ai.draft", {"id": job["id"], "approve": approve}
            )
            self.assertEqual(
                self.item()["lastReply"]["result"],
                "published" if approve else "rejected",
            )

    def test_private_draft_without_visible_reviewer_has_no_publication(self):
        agent, token, _ = self.setup_agent()
        campaign = self.make_room()
        self.action(agent, "room", room=campaign)
        target = self.target(token)
        lease = self.enter(token, target)
        self.owner.action(
            campaign, "seat.update", {"seat": target["seat"], "draft": True}
        )
        other = Player(self.origin)
        self.owner.action(campaign, "room.settings", {"listen": "off"})
        self.auth(other, "Second participant")
        self.join(campaign, other)
        channel = other.action(
            campaign, "thread.create", {"members": [target["seat"]]}
        )["channel"]
        other.action(
            campaign, "chat.send", {"channel": channel, "text": "@Echo private request"}
        )
        job = self.state(lease)["jobs"][0]
        response = self.reply(lease, job["id"], "private draft")
        self.assertEqual(response, {"discarded": True, "reason": "no_reviewer"})
        self.assertEqual(self.item()["lastReply"]["result"], "discarded")
        self.assertNotIn("private", json.dumps(self.item()["lastReply"]))

    def test_runtime_expiry_and_rollback(self):
        now = [100.0]
        runtime = RoomRuntime(clock=lambda: now[0], monotonic=lambda: now[0])
        key = ("test",)
        tx = runtime.transaction(write=True)
        tx.save_agent_report(key, {"state": "ready"}, {"state": "waiting"})
        tx.save_agent_reply(key, "published")
        tx.close()
        read = runtime.transaction()
        self.assertIsNone(read.agent_report(key))
        tx = runtime.transaction(write=True)
        tx.save_agent_report(key, {"state": "ready"}, {"state": "waiting"})
        tx.save_agent_reply(key, "published")
        tx.commit()
        tx.close()
        now[0] += AGENT_REPORT_TTL
        self.assertIsNone(read.agent_report(key))
        self.assertEqual(read.agent_reply(key)["result"], "published")
        now[0] += AGENT_REPLY_TTL
        self.assertIsNone(read.agent_reply(key))
