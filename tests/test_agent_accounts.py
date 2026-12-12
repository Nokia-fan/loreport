"""Lobby AI account and bridge scopes through HTTP on a temporary database."""

import json
import tempfile
import threading
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from urllib.error import HTTPError

import admin
import room
from server import make_server
from storage import digest, load_room, new_password, save, uid
from tests.test_room import Player


PASSWORD = "agent-accounts-fixture-password"


class AgentAccountTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        service = make_server("127.0.0.1", 0, Path(temp.name) / "agents.sqlite3")
        thread = threading.Thread(target=service.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(service.server_close)
        self.addCleanup(thread.join, 5)
        self.addCleanup(service.shutdown)
        self.db = service.app.db
        self.origin = f"http://127.0.0.1:{service.server_port}"
        self.owner, self.bridge = (Player(self.origin) for _ in range(2))
        self.owner_id = self.auth(self.owner, "Owner")["id"]

    def auth(self, player, name, op="register", password=PASSWORD):
        return player.api(f"/api/{op}", {"name": name, "password": password})["user"]

    def site_admin(self):
        with self.db.transaction(True) as con:
            admin._local_create(
                con, {"name": "Local operator"}, "Site admin", new_password(PASSWORD)
            )
        player = Player(self.origin)
        self.auth(player, "Site admin", "login")
        return player

    def expect_http(self, status, call, *args, **kwargs):
        with self.assertRaises(HTTPError) as caught:
            call(*args, **kwargs)
        self.assertEqual(caught.exception.code, status)

    def make_agent(self, **data):
        return self.owner.api(
            "/api/agents", {"requestId": uid(), **(data or {"name": "Echo"})}
        )

    def action(self, agent, op, **data):
        return self.owner.api(f"/api/agents/{agent['id']}/{op}", data)

    def pair(self, agent):
        return self.action(agent, "pair", requestId=uid())

    def redeem(self, code, **options):
        return self.bridge.api("/api/bridge/agent-pair", {"code": code, **options})

    def target(self, token):
        return self.bridge.api("/api/bridge/agent-target", token=token)["target"]

    def enter(self, token, target, manifest=None):
        return self.bridge.api(
            "/api/bridge/agent-enter",
            {
                **{k: target[k] for k in ("room", "seat", "generation")},
                "manifest": manifest or target,
            },
            token=token,
        )["lease"]

    def state(self, lease):
        return self.bridge.api("/api/bridge/state", token=lease)

    def reply(self, lease, job, text="received"):
        return self.bridge.api(
            "/api/bridge/action",
            {"id": uid(), "op": "bridge.reply", "data": {"job": job, "text": text}},
            token=lease,
        )

    def make_room(self, name="Campaign", player=None):
        return (player or self.owner).api("/api/rooms", {"name": name})["id"]

    def room_view(self, rid, player=None):
        return (player or self.owner).api(f"/api/rooms/{rid}")

    def join(self, rid, player, host=None):
        player.api("/api/join", {"invite": self.room_view(rid, host)["invite"]})

    def test_create_and_pair_are_idempotent_and_exchange_is_atomic(self):
        payload = {"requestId": uid(), "name": "Echo"}
        with ThreadPoolExecutor(max_workers=6) as pool:
            results = list(
                pool.map(lambda _: self.owner.api("/api/agents", payload), range(6))
            )
        self.assertTrue(all(item == results[0] for item in results))
        agent = results[0]
        self.assertEqual(agent["activeRoom"], room.LOUNGE)
        self.assertFalse(agent["paired"])
        self.assertEqual(
            self.owner.api("/api/agents"), {"agents": [agent], "legacy": []}
        )
        self.expect_http(
            400, self.owner.api, "/api/agents", dict(payload, name="changed")
        )

        request = uid()
        with ThreadPoolExecutor(max_workers=6) as pool:
            results = list(
                pool.map(
                    lambda _: self.action(agent, "pair", requestId=request), range(6)
                )
            )
        self.assertTrue(all(item == results[0] for item in results))
        offer = results[0]
        self.assertRegex(offer["code"], r"\Aa1_[A-Za-z0-9_-]{43}\Z")
        self.assertLess(abs(offer["expiresAt"] - (time.time() + 600) * 1000), 1200)
        self.assertTrue(self.owner.api("/api/agents")["agents"][0]["pairingPending"])

        def exchange(_):
            try:
                return self.redeem(offer["code"])
            except HTTPError as error:
                self.assertEqual(error.code, 401)
                return None

        with ThreadPoolExecutor(max_workers=6) as pool:
            accepted = [result for result in pool.map(exchange, range(6)) if result]
        self.assertEqual(len(accepted), 1)
        token = accepted[0]["token"]
        self.assertEqual(accepted[0]["agentId"], agent["id"])
        self.assertEqual(accepted[0]["owner"], self.owner_id)
        self.assertEqual(accepted[0]["persona"], agent["persona"])
        self.expect_http(409, self.action, agent, "pair", requestId=request)
        self.expect_http(401, self.state, token)
        with self.db.transaction() as con:
            contents = "\n".join(con.iterdump())
            self.assertNotIn(offer["code"], contents)
            self.assertNotIn(token, contents)
            self.assertIn(digest(token), contents)
        expired = self.pair(agent)
        with self.db.transaction(True) as con:
            con.execute(
                "UPDATE agent_pairs SET expires=0 WHERE code_hash=?",
                (digest(expired["code"]),),
            )
        self.expect_http(401, self.redeem, expired["code"])
        self.assertFalse(self.owner.api("/api/agents")["agents"][0]["pairingPending"])
        self.assertEqual(self.target(token)["room"], room.LOUNGE)

    def test_lounge_jobs_room_move_and_return_never_resurrect_old_work(self):
        agent = self.make_agent()
        token = self.redeem(self.pair(agent)["code"])["token"]
        lounge = self.target(token)
        self.assertTrue(lounge["fresh"])
        lounge_lease = self.enter(token, lounge)
        self.assertTrue(self.owner.api("/api/agents")["agents"][0]["online"])
        self.expect_http(401, self.target, lounge_lease)
        revision = self.room_view(room.LOUNGE)["revision"]
        for _ in range(3):
            self.assertEqual(self.target(token)["generation"], lounge["generation"])
            self.state(lounge_lease)
        self.assertEqual(self.room_view(room.LOUNGE)["revision"], revision)
        self.owner.action(
            room.LOUNGE, "chat.send", {"channel": "ooc", "text": "lounge job seed"}
        )
        job = self.state(lounge_lease)["jobs"][0]
        self.assertEqual(job["text"], "lounge job seed")
        self.reply(lounge_lease, job["id"], "lounge reply")

        campaign = self.make_room()
        info = self.action(agent, "room", room=campaign, role="assistant")
        self.assertEqual(info["role"], "assistant")
        self.expect_http(401, self.state, lounge_lease)
        self.expect_http(409, self.enter, token, lounge)
        target = self.target(token)
        self.expect_http(409, self.enter, token, target, dict(target, persona="other"))
        lease = self.enter(token, target)
        self.assertNotIn("lounge job seed", json.dumps(self.state(lease)))

        seat = target["seat"]
        self.owner.action(campaign, "seat.update", {"seat": seat, "draft": True})
        self.assertEqual(self.target(token)["accessRevision"], target["accessRevision"])
        self.owner.action(
            campaign, "seat.update", {"seat": seat, "permissions": ["chat"]}
        )
        revised = self.target(token)
        self.assertGreater(revised["accessRevision"], target["accessRevision"])
        self.assertEqual(revised["generation"], target["generation"])
        thread = self.owner.action(campaign, "thread.create", {"members": [seat]})["id"]
        self.owner.action(
            campaign,
            "chat.send",
            {"channel": "dm/" + thread, "text": "private campaign draft seed"},
        )
        job = self.state(lease)["jobs"][0]
        self.reply(lease, job["id"], "pending draft")
        draft = self.room_view(campaign)["drafts"][0]["id"]
        self.owner.action(
            campaign,
            "control.request",
            {"seat": seat, "operation": "host.read", "path": "draft-key.txt"},
        )
        self.assertTrue(self.state(lease)["control"])

        self.action(agent, "room", room="lounge")
        self.expect_http(401, self.reply, lease, job["id"], "late write")
        self.expect_http(403, self.owner.action, campaign, "ai.wake", {"seat": seat})
        self.expect_http(
            404, self.owner.action, campaign, "ai.draft", {"id": draft, "approve": True}
        )
        self.owner.action(
            campaign,
            "chat.send",
            {"channel": "dm/" + thread, "text": "queued while absent"},
        )
        self.owner.action(
            campaign, "chat.send", {"channel": "ooc", "text": "@Echo absent mention"}
        )
        lounge_current = self.target(token)
        self.assertEqual(lounge_current["seat"], lounge["seat"])
        self.assertFalse(lounge_current["fresh"])
        lounge_state = self.state(self.enter(token, lounge_current))
        self.assertNotIn("private campaign draft seed", json.dumps(lounge_state))
        self.assertEqual(lounge_state["control"], [])
        self.assertIn("lounge reply", json.dumps(lounge_state))

        moved = self.action(agent, "room", room=campaign, role="kp")
        self.assertEqual((moved["activeSeat"], moved["role"]), (seat, "assistant"))
        campaign_state = self.state(self.enter(token, self.target(token)))
        self.assertEqual(campaign_state["jobs"], [])
        self.assertEqual(campaign_state["control"], [])
        self.assertIn("queued while absent", json.dumps(campaign_state))
        self.assertNotIn("late write", json.dumps(campaign_state))

    def test_only_owner_can_move_and_campaign_roles_use_seat_rules(self):
        agent = self.make_agent()
        other = Player(self.origin)
        self.auth(other, "Other")
        host_room = self.make_room(player=other)
        room_path = f"/api/agents/{agent['id']}/room"
        self.expect_http(404, other.api, room_path, {"room": host_room})
        self.expect_http(403, self.action, agent, "room", room=host_room)
        self.join(host_room, self.owner, other)
        self.expect_http(403, self.action, agent, "room", room=host_room, role="kp")
        self.expect_http(
            403, self.action, agent, "room", room=host_room, role="assistant"
        )
        assignment = self.action(agent, "room", room=host_room)
        self.assertEqual(assignment["role"], "pl")
        self.assertFalse(
            next(r for r in self.owner.api("/api/me")["rooms"] if r["id"] == host_room)[
                "isOwner"
            ]
        )
        own = self.make_room("Owner's room")
        self.assertTrue(
            next(r for r in self.owner.api("/api/me")["rooms"] if r["id"] == own)[
                "isOwner"
            ]
        )
        self.assertEqual(self.action(agent, "room", room=own, role="kp")["role"], "kp")
        self.action(agent, "room", room=host_room)
        member = self.room_view(host_room)["me"]["id"]
        other.action(host_room, "seat.update", {"seat": member, "role": "observer"})
        self.assertEqual(
            self.owner.api("/api/agents")["agents"][0]["activeRoom"], room.LOUNGE
        )
        self.expect_http(403, self.action, agent, "room", room=host_room)

    def test_claim_archived_legacy_revokes_all_old_credentials_and_preserves_history(
        self,
    ):
        rid = self.make_room()
        old = self.owner.action(rid, "seat.add", {"name": "Legacy", "role": "kp"})
        sid = old["seat"]
        credential = old["credential"]
        identity = self.bridge.api("/api/bridge/identify", {"credential": credential})
        lease = self.bridge.api(
            "/api/bridge/connect", {"credential": credential, "manifest": identity}
        )["lease"]
        code = self.owner.action(rid, "seat.pair", {"seat": sid})["code"]
        self.owner.action(
            rid, "chat.send", {"channel": "ic", "text": "old room history"}
        )
        other = Player(self.origin)
        other_id = self.auth(other, "Other")["id"]
        self.join(rid, other)
        self.owner.action(rid, "room.archive", {"archived": True})
        outsider = Player(self.origin)
        self.auth(outsider, "Outsider")
        self.expect_http(403, self.join, rid, outsider)
        delegated = self.owner.action(rid, "seat.add", {"name": "Delegated"})["seat"]
        self.owner.action(rid, "seat.update", {"seat": delegated, "admin": other_id})
        self.assertEqual(other.api("/api/agents")["legacy"], [])
        legacy = {"legacyRoom": rid, "legacySeat": sid, "requestId": uid()}
        self.expect_http(403, other.api, "/api/agents", legacy)
        self.assertEqual(
            self.owner.api("/api/agents")["legacy"],
            [{"room": rid, "roomName": "Campaign", "seat": sid, "name": "Legacy"}],
        )
        agent = self.owner.api("/api/agents", legacy)
        self.assertEqual(self.owner.api("/api/agents", legacy), agent)
        self.expect_http(
            403, self.owner.api, "/api/agents", dict(legacy, requestId=uid())
        )
        self.assertEqual(agent["persona"], identity["persona"])
        self.assertEqual(agent["activeRoom"], room.LOUNGE)
        self.expect_http(401, self.state, lease)
        self.expect_http(401, self.target, credential)
        self.expect_http(401, self.redeem, code)
        self.expect_http(
            401, self.bridge.api, "/api/bridge/identify", {"credential": credential}
        )
        self.expect_http(401, self.bridge.api, "/api/bridge/redeem", {"code": code})
        for op, data in (
            ("seat.key", {}),
            ("seat.pair", {}),
            ("seat.update", {"admin": other_id}),
        ):
            self.expect_http(403, self.owner.action, rid, op, {"seat": sid, **data})
        self.owner.action(rid, "seat.update", {"seat": sid, "name": "Room nickname"})
        self.assertEqual(self.owner.api("/api/agents")["agents"][0]["name"], "Legacy")
        self.owner.action(rid, "room.archive", {"archived": False})
        active = self.action(agent, "room", room=rid, role="observer")
        self.assertEqual((active["activeSeat"], active["role"]), (sid, "kp"))
        self.assertIn("old room history", json.dumps(self.room_view(rid)))

    def test_archive_fallback_and_standby_when_lounge_is_closed(self):
        agent = self.make_agent()
        token = self.redeem(self.pair(agent)["code"])["token"]
        rid = self.make_room()
        self.action(agent, "room", room=rid)
        lease = self.enter(token, self.target(token))
        self.owner.action(rid, "room.archive", {"archived": True})
        self.assertEqual(self.target(token)["room"], room.LOUNGE)
        self.expect_http(401, self.state, lease)
        self.expect_http(403, self.action, agent, "room", room=rid)
        administrator = self.site_admin()
        administrator.api(f"/api/admin/rooms/{room.LOUNGE}", {"archived": True})
        self.assertIsNone(self.target(token))
        self.expect_http(403, self.action, agent, "room", room="lounge")

        self.owner.action(rid, "room.archive", {"archived": False})
        self.action(agent, "room", room=rid)
        lease = self.enter(token, self.target(token))
        administrator.api(f"/api/admin/rooms/{rid}", {"archived": True})
        self.assertIsNone(self.target(token))
        self.expect_http(401, self.state, lease)
        standby = self.make_agent(name="Standby")
        self.assertIsNone(standby["activeRoom"])
        administrator.api(f"/api/admin/rooms/{room.LOUNGE}", {"archived": False})
        entered = self.action(standby, "room", room=room.LOUNGE, role="observer")
        self.assertEqual(entered["role"], "pl")

    def test_lounge_seats_across_users_have_no_campaign_capacity_limit(self):
        self.owner.api("/api/lounge", {})
        rid = self.make_room()
        with self.db.transaction(True) as con:
            for room_id, count in ((room.LOUNGE, 120), (rid, 99)):
                state = load_room(con, room_id)
                for index in range(count):
                    seat = room.make_seat(uid(), f"Prior {index}", "pl")
                    state["seats"][seat["id"]] = seat
                save(con, state)
        agent = self.make_agent()
        self.assertEqual(agent["activeRoom"], room.LOUNGE)
        self.expect_http(400, self.action, agent, "room", room=rid)
        other = Player(self.origin)
        self.auth(other, "Other")
        added = other.api("/api/agents", {"name": "New arrival", "requestId": uid()})
        self.assertEqual(added["activeRoom"], room.LOUNGE)
        self.assertGreater(len(self.room_view(room.LOUNGE)["seats"]), 120)

    def test_standby_kp_does_not_block_combat_or_ai_archive(self):
        rid = self.make_room()
        away = self.make_agent(name="Away KP")
        around = self.make_agent(name="Active KP")
        away_seat = self.action(away, "room", room=rid, role="kp")["activeSeat"]
        self.action(around, "room", room=rid, role="kp")
        self.action(away, "room", room=room.LOUNGE)
        away_projected = next(
            s for s in self.room_view(rid)["seats"] if s["id"] == away_seat
        )
        self.assertEqual(away_projected["status"], "standby")
        token = self.redeem(self.pair(around)["code"])["token"]
        lease = self.enter(token, self.target(token))
        human = self.room_view(rid)["me"]["id"]
        self.owner.action(rid, "game.mode", {"mode": "combat"})
        self.owner.action(
            rid, "game.unit", {"id": "human", "name": "Human", "seat": human}
        )
        self.owner.action(rid, "game.next", {})
        self.owner.action(rid, "game.end_turn", {})
        job = self.state(lease)["jobs"][0]
        self.assertEqual(job["channel"], "ic")
        self.bridge.api(
            "/api/bridge/action",
            {
                "op": "room.archive",
                "id": uid(),
                "job": job["id"],
                "data": {"archived": True},
            },
            token=lease,
        )
        self.assertFalse(self.room_view(rid)["archived"])
        self.reply(lease, job["id"], "final narration")
        self.assertTrue(self.room_view(rid)["archived"])
        self.assertIn("final narration", json.dumps(self.room_view(rid)))
        self.assertEqual(self.target(token)["room"], room.LOUNGE)
        self.expect_http(401, self.state, lease)

    def test_pair_preflight_holds_no_room_authority_and_cas_preserves_old_session(self):
        agent = self.make_agent()
        token = self.redeem(self.pair(agent)["code"])["token"]
        target = self.target(token)
        lease = self.enter(token, target)
        offer = self.pair(agent)

        def probe():
            return self.bridge.api(
                "/api/bridge/agent-pair-info", {"code": offer["code"]}
            )

        revision = self.room_view(room.LOUNGE)["revision"]
        snapshot = probe()
        self.assertEqual(
            set(snapshot), {"agentId", "owner", "persona", "target", "generation"}
        )
        self.assertEqual(snapshot["target"], self.target(token))
        self.state(lease)
        self.assertEqual(probe(), snapshot)
        self.assertEqual(self.room_view(room.LOUNGE)["revision"], revision)
        self.expect_http(
            409,
            self.redeem,
            offer["code"],
            expected=dict(snapshot, generation=float(snapshot["generation"])),
        )
        self.state(lease)
        rid = self.make_room()
        self.action(agent, "room", room=rid)
        current_lease = self.enter(token, self.target(token))
        self.expect_http(409, self.redeem, offer["code"], expected=snapshot)
        self.state(current_lease)
        current = probe()
        self.assertEqual(current["target"]["room"], rid)
        replacement = self.redeem(offer["code"], expected=current)["token"]
        self.assertEqual(self.target(replacement)["room"], rid)
        self.expect_http(401, self.state, current_lease)
        self.expect_http(401, probe)

    def test_timeline_edit_invalidates_job_and_stale_bridge_snapshot(self):
        agent = self.make_agent()
        rid = self.make_room()
        self.action(agent, "room", room=rid)
        token = self.redeem(self.pair(agent)["code"])["token"]
        target = self.target(token)
        lease = self.enter(token, target)
        for edit in ({"text": "corrected message"}, {"hide": True}):
            with self.subTest(edit=edit):
                original = f"@Echo old message {uid()}"
                before_send = self.target(token)
                event = self.owner.action(
                    rid, "chat.send", {"channel": "ooc", "text": original}
                )["id"]
                self.assertEqual(self.target(token), before_send)
                previous = self.state(lease)
                job = previous["jobs"][0]
                self.assertEqual(job["text"], original)

                self.owner.action(rid, "timeline.edit", {"event": event, **edit})
                current = self.target(token)
                self.assertEqual(current["generation"], before_send["generation"])
                cursor = previous["cursor"]
                if edit.get("hide"):
                    self.assertGreater(
                        current["accessRevision"], before_send["accessRevision"]
                    )
                    self.assertEqual(
                        self.bridge.api(
                            f"/api/bridge/events?through={cursor}&after=0", token=lease
                        ),
                        {"restart": True},
                    )
                else:
                    self.assertEqual(
                        current["accessRevision"], before_send["accessRevision"]
                    )
                self.expect_http(403, self.reply, lease, job["id"])
                refreshed = self.bridge.api(
                    f"/api/bridge/state?since={cursor}", token=lease
                )
                self.assertEqual(refreshed["view"]["eventsComplete"], bool(edit.get("hide")))
                self.assertEqual(refreshed["jobs"], [])
                self.assertNotIn(original, json.dumps(refreshed))

    def test_redeem_disconnect_and_admin_reset_revoke_global_and_room_authority(self):
        agent = self.make_agent()
        token = self.redeem(self.pair(agent)["code"])["token"]
        lease = self.enter(token, self.target(token))
        offer = self.pair(agent)
        self.state(lease)
        self.assertEqual(self.target(token)["room"], room.LOUNGE)
        new_token = self.redeem(offer["code"])["token"]
        self.expect_http(401, self.target, token)
        self.expect_http(401, self.state, lease)
        lease = self.enter(new_token, self.target(new_token))
        self.owner.action(
            room.LOUNGE, "chat.send", {"channel": "ooc", "text": "queued before detach"}
        )
        job = self.state(lease)["jobs"][0]
        pending = self.pair(agent)["code"]
        disconnected = self.action(agent, "disconnect")
        self.assertEqual(disconnected["activeRoom"], room.LOUNGE)
        self.assertFalse(disconnected["online"])
        self.assertFalse(disconnected["paired"])
        self.assertFalse(disconnected["pairingPending"])
        revision = self.room_view(room.LOUNGE)["revision"]
        self.assertEqual(self.action(agent, "disconnect"), disconnected)
        self.assertEqual(self.room_view(room.LOUNGE)["revision"], revision)
        self.expect_http(401, self.target, new_token)
        self.expect_http(401, self.reply, lease, job["id"])
        self.expect_http(401, self.redeem, pending)

        token = self.redeem(self.pair(agent)["code"])["token"]
        lease = self.enter(token, self.target(token))
        self.assertEqual(self.state(lease)["jobs"], [])
        pending = self.pair(agent)["code"]
        root = self.site_admin()
        path = f"/api/admin/users/{self.owner_id}"
        root.api(path, {"disabled": True})
        self.expect_http(401, self.target, token)
        self.expect_http(401, self.state, lease)
        self.expect_http(401, self.redeem, pending)
        root.api(path, {"disabled": False})
        self.auth(self.owner, "Owner", "login")
        token = self.redeem(self.pair(agent)["code"])["token"]
        lease = self.enter(token, self.target(token))
        pending = self.pair(agent)["code"]
        reset = root.api(path + "/password", {"requestId": uid()})
        self.expect_http(401, self.target, token)
        self.expect_http(401, self.state, lease)
        self.expect_http(401, self.redeem, pending)
        self.owner.api(
            "/api/password-reset", {"token": reset["resetToken"], "password": PASSWORD}
        )
        self.auth(self.owner, "Owner", "login")
        token = self.redeem(self.pair(agent)["code"])["token"]
        lease = self.enter(token, self.target(token))
        root.api(path, {"siteRole": "admin"})
        self.expect_http(401, self.target, token)
        self.expect_http(401, self.state, lease)


if __name__ == "__main__":
    unittest.main()
