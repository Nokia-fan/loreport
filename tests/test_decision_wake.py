"""Run the combat decision through the packaged bridge, without a model or existing site."""

import json
import unittest

from bridge import deepseek_qq, wake
from integrations import mcp_stdio
from storage import uid


class DecisionWakeTests(unittest.TestCase):
    def test_only_current_public_decision_wakes_and_advancing_withdraws_it(self):
        from test_portable_bridge import PortableBridgeTests

        site = PortableBridgeTests()
        self.addCleanup(site.doCleanups)
        site.setUp()
        agent = site.owner.api(
            "/api/agents", {"name": "Turn player", "requestId": uid()}
        )
        site.start(agent)
        seat = site.move(site.a)
        site.ready(site.a)
        exchange = wake.Exchange(site.exchange)

        def act(op, **data):
            return site.owner.action(site.a, op, data)

        view = site.owner.api(f"/api/rooms/{site.a}")
        host = view["me"]["id"]
        act("game.mode", mode="combat")
        act("game.unit", id="host", name="Host", seat=host, score=20)
        act("game.unit", id="guest", name="Guest", seat=seat, score=10)
        act("game.next")
        self.assertIsNone(exchange.poll())
        act("game.next")
        first = site.eventually(exchange.poll)
        self.assertEqual(
            (first["job"]["decision"], first["job"]["channel"]), ("combat", "ic")
        )
        self.assertEqual(
            exchange.poll(key=first["key"], target=first["target"])["key"], first["key"]
        )
        act("game.focus", id="host")
        site.eventually(
            lambda: exchange.poll(key=first["key"], target=first["target"]) is None
        )
        with self.assertRaisesRegex(ValueError, "turn not active"):
            exchange.reply(first, {"text": "too late"})
        act("game.focus", id="guest")
        final = site.eventually(exchange.poll)
        self.assertNotEqual(first["key"], final["key"])
        self.assertEqual(
            exchange.reply(final, {"text": "A single decision."}), {"queued": True}
        )
        site.eventually(
            lambda: any(
                e.get("text") == "A single decision."
                for e in site.owner.api(f"/api/rooms/{site.a}")["events"]
            )
        )
        act("game.focus", id="guest")
        self.assertIsNone(exchange.poll())
        self.assertEqual(
            len(
                [
                    e
                    for e in site.owner.api(f"/api/rooms/{site.a}")["events"]
                    if e.get("text") == "A single decision."
                ]
            ),
            1,
        )
        self.assertNotIn(
            "too late", json.dumps(site.owner.api(f"/api/rooms/{site.a}")["events"])
        )
        act("game.focus", id="host")
        act("game.reaction", seat=seat, reason="Choose whether to dodge")
        reaction = site.eventually(exchange.poll)
        self.assertEqual(
            deepseek_qq.public_material(reaction)["job"]["reaction"],
            {"seat": seat, "reason": "Choose whether to dodge"},
        )

    def test_undifferentiated_legacy_turn_or_referee_job_does_not_cold_start(self):
        import time

        base = {
            "wakeReason": "turn",
            "wakeBy": "ai",
            "channel": "ic",
            "expires": time.time() + 60,
        }
        self.assertFalse(mcp_stdio.eligible_wake({"job": base}))
        self.assertTrue(mcp_stdio.eligible_wake({"job": dict(base, decision="combat")}))
        self.assertFalse(
            mcp_stdio.eligible_wake(
                {"job": dict(base, decision="combat", channel="dm/a")}
            )
        )

    def test_reaction_marker_checks_current_visibility_seat_preferences_and_authority(
        self,
    ):
        import scheduler
        from test_scheduler import SchedulerTests

        game_fixture = SchedulerTests()
        game_fixture.setUp()
        room, player, keeper = game_fixture.room, game_fixture.alpha, game_fixture.kp
        player.update(status="online", wake="mention")
        unit = {"id": "npc", "active": True, "seat": keeper["id"], "hidden": False}
        room["game"] = {
            "mode": "combat",
            "current": "npc",
            "initiative": [unit],
            "reaction": {"seat": player["id"]},
        }
        scheduler.wake_turn(room, keeper, player["id"], game_fixture.event(keeper))

        def can_wake():
            return any(
                mcp_stdio.eligible_wake({"job": job})
                for job in scheduler.jobs(room, player["id"])
            )

        self.assertTrue(can_wake())
        for target, key, value in (
            (unit, "hidden", True),
            (player, "wake", "manual"),
            (player, "status", "standby"),
            (player, "role", "observer"),
            (room["settings"], "frozen", True),
        ):
            with self.subTest(key=key):
                original = target[key]
                target[key] = value
                self.assertFalse(can_wake())
                target[key] = original
        room["archived"] = True
        self.assertFalse(can_wake())
