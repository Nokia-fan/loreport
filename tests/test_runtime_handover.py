"""RoomRuntime isolation across legacy seat handovers, account deletion, claims, and standby moves."""

import sqlite3
import unittest
from unittest.mock import patch

import admin
import room
from room_runtime import RoomRuntime
from storage import Database, encode, uid
from tests import test_agent_accounts
from tests.test_room import Player


class RuntimeClearSeatUnitTests(unittest.TestCase):
    def test_clear_seat_is_transactional_scoped_and_supports_same_tx_rewrites(self):
        now = [1000.0]
        runtime = RoomRuntime(clock=lambda: now[0], monotonic=lambda: now[0])
        move_a = ("r1", "s1", "a1", 1)
        move_b = ("r1", "s2", "a2", 1)

        with self.assertRaises(RuntimeError):
            read_tx = runtime.transaction(write=False)
            try:
                read_tx.clear_seat("r1", "s1")
            finally:
                read_tx.close()

        tx = runtime.transaction(write=True)
        try:
            tx.add_record("r1", {"id": "rec-1", "seat": "s1", "expires": tx.expires(300)})
            tx.save_receipt("r1", "s1", "cid-old", "sig-old", {"id": "rec-1"})
            tx.seen("r1", "s1")
            tx.save_seat_health("r1", "s1", "failed", reason="boom", stage="generate")
            tx.start_agent_move(move_a, 1)

            tx.add_record("r1", {"id": "rec-2", "seat": "s2", "expires": tx.expires(300)})
            tx.save_receipt("r1", "s2", "cid-s2", "sig-s2", {"id": "rec-2"})
            tx.seen("r1", "s2")
            tx.save_seat_health("r1", "s2", "failed", reason="other", stage="generate")
            tx.start_agent_move(move_b, 1)
            tx.commit()
        finally:
            tx.close()

        # Rolled-back clear_seat must leave all committed state untouched.
        aborted = runtime.transaction(write=True)
        try:
            aborted.clear_seat("r1", "s1")
            self.assertFalse(aborted.recently_seen("r1", "s1"))
            self.assertIsNone(aborted.seat_health("r1", "s1"))
            self.assertIsNone(aborted.receipt("r1", "s1", "cid-old"))
            self.assertEqual(aborted.agent_move(move_a)[0], 0)
            self.assertIn("rec-1", aborted.records("r1"))
        finally:
            aborted.close()

        check = runtime.transaction()
        try:
            self.assertTrue(check.recently_seen("r1", "s1"))
            self.assertEqual(check.seat_health("r1", "s1")["state"], "failed")
            self.assertIsNotNone(check.receipt("r1", "s1", "cid-old"))
            self.assertGreater(check.agent_move(move_a)[0], 0)
        finally:
            check.close()

        # Clearing then writing a new move in the same tx (as in _assign) must
        # clear prior seat state while preserving the newly staged move and _records.
        move_a_next = ("r1", "s1", "a1", 2)
        tx = runtime.transaction(write=True)
        try:
            tx.save_seat_health("r1", "s1", "failed", reason="staged-before-clear")
            tx.seen("r1", "s1")
            tx.clear_seat("r1", "s1")
            self.assertFalse(tx.recently_seen("r1", "s1"))
            self.assertIsNone(tx.seat_health("r1", "s1"))
            self.assertIsNone(tx.receipt("r1", "s1", "cid-old"))
            self.assertEqual(tx.agent_move(move_a)[0], 0)
            tx.start_agent_move(move_a_next, 2)
            self.assertGreater(tx.agent_move(move_a_next)[0], 0)
            tx.commit()
        finally:
            tx.close()

        after = runtime.transaction()
        try:
            self.assertFalse(after.recently_seen("r1", "s1"))
            self.assertIsNone(after.seat_health("r1", "s1"))
            self.assertIsNone(after.receipt("r1", "s1", "cid-old"))
            self.assertEqual(after.agent_move(move_a)[0], 0)
            self.assertGreater(after.agent_move(move_a_next)[0], 0)
            self.assertIn("rec-1", after.records("r1"))
            # Sibling seat s2 is untouched.
            self.assertTrue(after.recently_seen("r1", "s2"))
            self.assertEqual(after.seat_health("r1", "s2")["state"], "failed")
            self.assertIsNotNone(after.receipt("r1", "s2", "cid-s2"))
            self.assertGreater(after.agent_move(move_b)[0], 0)
        finally:
            after.close()


class RuntimeHandoverIsolationTests(unittest.TestCase):
    def setUp(self):
        site = self.site = test_agent_accounts.AgentAccountTests()
        self.addCleanup(site.doCleanups)
        site.setUp()
        self.a = site.site_admin()
        self.a_id = self.a.api("/api/me")["user"]["id"]
        self.b = site.owner
        self.b_id = site.owner_id
        self.c = Player(site.origin)
        site.auth(self.c, "ObserverMember")
        self.rid = site.make_room(player=self.a)
        site.join(self.rid, self.b, host=self.a)
        site.join(self.rid, self.c, host=self.a)
        self.delete_path = f"/api/admin/users/{self.b_id}/delete"

    def _confirm(self):
        preview = self.a.api(self.delete_path)
        return {"impact": preview["impact"], "confirmName": preview["user"]["name"]}

    def _seat_view(self, rid, sid, player=None):
        view = self.site.room_view(rid, player or self.a)
        return next(s for s in view["seats"] if s["id"] == sid)

    def _connect_legacy(self, manager, rid, sid):
        credential = manager.action(rid, "seat.key", {"seat": sid})["credential"]
        return self._connect_credential(credential)

    def _connect_credential(self, credential):
        info = self.site.bridge.api("/api/bridge/identify", {"credential": credential})
        return self.site.bridge.api(
            "/api/bridge/connect", {"credential": credential, "manifest": info}
        )["lease"]

    def test_same_admin_rotation_replays_private_receipts(self):
        rid = self.rid
        for mode, manager in (("seat.key", self.a), ("seat.pair", self.b)):
            with self.subTest(mode=mode):
                sid = self.a.action(rid, "seat.add", {"name": mode})["seat"]
                if manager is self.b:
                    self.a.action(rid, "seat.update", {"seat": sid, "admin": self.b_id})
                lease = self._connect_legacy(manager, rid, sid)
                request = manager.action(
                    rid, "control.request", {"seat": sid, "operation": "memory.list"}
                )["id"]
                job = manager.action(
                    rid, "chat.send", {"channel": "terminal/" + sid, "text": "Ping"}
                )["id"]
                actions = [
                    {"op": "bridge.control_result", "id": "control:" + request,
                     "data": {"request": request, "text": "OK"}},
                    {"op": "bridge.reply", "id": "reply:" + job,
                     "data": {"job": job, "text": "Pong"}},
                ]
                api = self.site.bridge.api
                path = "/api/bridge/action"
                results = [api(path, action, token=lease) for action in actions]
                before = self.site.room_view(rid, manager)["controls"]

                issued = manager.action(rid, mode, {"seat": sid})
                if mode == "seat.pair":
                    issued = api("/api/bridge/redeem", {"code": issued["code"]})
                self.site.expect_http(401, self.site.state, lease)
                renewed = self._connect_credential(issued["credential"])
                for action, result in zip(actions, results):
                    with self.subTest(op=action["op"]):
                        self.assertEqual(api(path, action, token=renewed), result)
                        changed = dict(action, data=dict(action["data"], text="Changed"))
                        self.site.expect_http(400, api, path, changed, token=renewed)
                self.assertEqual(self.site.room_view(rid, manager)["controls"], before)

    def _populate_delegated_legacy_runtime(
        self, name, *, fail_reason, client_id
    ):
        """Create A's legacy seat with pre-delegation work, delegate to B, and dirty runtime."""
        rid = self.rid
        sid = self.a.action(rid, "seat.add", {"name": name})["seat"]
        pre_control = self.a.action(
            rid, "control.request", {"seat": sid, "operation": "memory.list"}
        )
        self.a.action(rid, "chat.send", {"channel": "terminal/" + sid, "text": "A pre-delegation"})
        self.a.action(rid, "seat.update", {"seat": sid, "admin": self.b_id})

        lease = self._connect_legacy(self.b, rid, sid)
        # Populate _presence via bridge state poll.
        self.site.state(lease)
        # Populate _receipts via a volatile terminal reply from B's bridge.
        term_b = self.b.action(
            rid, "chat.send", {"channel": "terminal/" + sid, "text": "B private prompt"}
        )
        self.site.bridge.api(
            "/api/bridge/action",
            {
                "id": client_id,
                "op": "bridge.reply",
                "data": {"job": term_b["id"], "text": "B private reply"},
            },
            token=lease,
        )
        # Populate _seat_health with a failure and B-specific reason.
        wake = self.b.action(rid, "ai.wake", {"seat": sid})
        self.assertTrue(wake["woken"])
        self.site.bridge.api(
            "/api/bridge/action",
            {
                "id": uid(),
                "op": "bridge.fail",
                "data": {"job": wake["job"], "reason": fail_reason, "stage": "generate"},
            },
            token=lease,
        )
        # Verify dirty runtime state before handover/deletion.
        with self.site.db.transaction() as con:
            self.assertTrue(con.runtime.recently_seen(rid, sid))
            self.assertEqual(con.runtime.seat_health(rid, sid)["state"], "failed")
            self.assertIsNotNone(con.runtime.receipt(rid, sid, client_id))
        self.assertEqual(self._seat_view(rid, sid, self.c)["health"]["state"], "failed")
        self.assertIn(fail_reason, self._seat_view(rid, sid, self.c)["health"]["reason"])
        return sid, lease, pre_control["id"]

    def _assert_runtime_seat_clean(self, rid, sid, client_id):
        with self.site.db.transaction() as con:
            self.assertFalse(con.runtime.recently_seen(rid, sid))
            self.assertIsNone(con.runtime.seat_health(rid, sid))
            self.assertIsNone(con.runtime.receipt(rid, sid, client_id))

    def _assert_reused_client_id_executes_cleanly(self, rid, sid, lease, client_id):
        prompt = self.a.action(
            rid, "chat.send", {"channel": "terminal/" + sid, "text": "A fresh prompt"}
        )
        res = self.site.bridge.api(
            "/api/bridge/action",
            {
                "id": client_id,
                "op": "bridge.reply",
                "data": {"job": prompt["id"], "text": "A fresh reply"},
            },
            token=lease,
        )
        self.assertIn("id", res)
        self.assertIn("A fresh reply", encode(self.site.room_view(rid, self.a)["controls"]))

    def _claim_and_reconnect_in_lobby(self, rid, sid):
        claimed = self.a.api(
            "/api/agents",
            {"legacyRoom": rid, "legacySeat": sid, "requestId": uid()},
        )
        # Verify standby projection for all members.
        for viewer in (self.a, self.c):
            seat_view = self._seat_view(rid, sid, viewer)
            self.assertEqual(seat_view["status"], "standby")
            self.assertEqual(seat_view["health"], {"state": "ok"})
        code = self.a.api(
            f"/api/agents/{claimed['id']}/pair", {"requestId": uid()}
        )["code"]
        token = self.site.redeem(code)["token"]
        target = self.site.target(token)
        self.assertEqual((target["room"], target["seat"]), (rid, sid))
        lease = self.site.enter(token, target)
        for viewer in (self.a, self.c):
            seat_view = self._seat_view(rid, sid, viewer)
            self.assertEqual(seat_view["status"], "online")
            self.assertEqual(seat_view["health"]["state"], "ok")
            self.assertNotIn("reason", seat_view["health"])
        return claimed["id"], token, lease

    def test_http_delete_clears_returned_seat_runtime_and_preserves_on_rollback(self):
        rid = self.rid
        cid = "shared-http-delete-cid"
        reason = "B secret upstream 502"
        sid, old_lease, pre_control_id = self._populate_delegated_legacy_runtime(
            "DelegatedHTTP", fail_reason=reason, client_id=cid
        )

        # Audit failure must roll back SQLite AND runtime clear_seat for the returned seat.
        expected = self._confirm()
        actor = self.a.api("/api/me")["user"]
        with self.assertRaisesRegex(sqlite3.OperationalError, "synthetic audit failure"):
            with patch.object(
                admin, "audit", side_effect=sqlite3.OperationalError("synthetic audit failure")
            ):
                with self.site.db.transaction(True) as con:
                    admin.handle(con, actor, self.delete_path, True, {}, expected)
        with self.site.db.transaction() as con:
            self.assertTrue(con.runtime.recently_seen(rid, sid))
            self.assertEqual(con.runtime.seat_health(rid, sid)["state"], "failed")
            self.assertIsNotNone(con.runtime.receipt(rid, sid, cid))
        self.assertEqual(self._seat_view(rid, sid, self.c)["health"]["state"], "failed")
        self.assertEqual(self._seat_view(rid, sid, self.a)["admin"], self.b_id)

        # Now commit the HTTP delete.
        result = self.a.api(self.delete_path, expected)
        self.assertEqual(result["counts"]["returned"], 1)
        self.site.expect_http(401, self.site.state, old_lease)
        self._assert_runtime_seat_clean(rid, sid, cid)

        for viewer in (self.a, self.c):
            seat_view = self._seat_view(rid, sid, viewer)
            self.assertEqual(seat_view["admin"], self.a_id)
            self.assertEqual(seat_view["status"], "handover")
            self.assertEqual(seat_view["health"], {"state": "ok"})
            self.assertNotIn(reason, encode(seat_view))

        # A's pre-delegation terminal work remains visible as cancelled, never active,
        # while B's terminal work is gone.
        controls = self.site.room_view(rid, self.a)["controls"]
        self.assertNotIn("B private", encode(controls))
        pre_item = next(item for item in controls if item["id"] == pre_control_id)
        self.assertEqual(pre_item["status"], "cancelled")
        self.assertFalse(pre_item["awaiting"])

        # Claiming in lobby -> standby -> pair & enter -> online keeps health & receipts clean.
        _, _, new_lease = self._claim_and_reconnect_in_lobby(rid, sid)
        self._assert_reused_client_id_executes_cleanly(rid, sid, new_lease, cid)
        self.site.expect_http(
            403,
            self.site.bridge.api,
            "/api/bridge/action",
            {
                "id": uid(),
                "op": "bridge.control_result",
                "data": {"request": pre_control_id, "text": "late result"},
            },
            token=new_lease,
        )

    def test_cross_process_cli_delete_clears_stale_runtime_on_claim_and_legacy_reconnect(self):
        rid = self.rid
        cid_claim = "shared-cli-claim-cid"
        cid_key = "shared-cli-key-cid"
        cid_pair = "shared-cli-pair-cid"
        reason_claim = "B cli claim secret error"
        reason_key = "B cli key secret error"
        reason_pair = "B cli pair secret error"

        sid_claim, lease_claim, pre_ctrl = self._populate_delegated_legacy_runtime(
            "CliClaimBot", fail_reason=reason_claim, client_id=cid_claim
        )
        sid_key, lease_key, _ = self._populate_delegated_legacy_runtime(
            "CliKeyBot", fail_reason=reason_key, client_id=cid_key
        )
        sid_pair, lease_pair, _ = self._populate_delegated_legacy_runtime(
            "CliPairBot", fail_reason=reason_pair, client_id=cid_pair
        )

        # Simulate cross-process CLI deletion using a separate Database with no shared RoomRuntime.
        cli_db = Database(self.site.db.path)
        self.addCleanup(cli_db.close)
        cli_actor = {"id": None, "name": "local-cli", "siteRole": "admin"}
        with cli_db.transaction(False) as con:
            preview, _ = admin.handle(con, cli_actor, self.delete_path, False, {}, None)
        with cli_db.transaction(True) as con:
            deleted, _ = admin.handle(
                con,
                cli_actor,
                self.delete_path,
                True,
                {},
                {"impact": preview["impact"], "confirmName": preview["user"]["name"]},
            )
        self.assertEqual(deleted["counts"]["returned"], 3)

        # Live server's in-memory RoomRuntime still holds B's stale state right after CLI exit.
        for sid, cid, old_lease in (
            (sid_claim, cid_claim, lease_claim),
            (sid_key, cid_key, lease_key),
            (sid_pair, cid_pair, lease_pair),
        ):
            self.site.expect_http(401, self.site.state, old_lease)
            with self.site.db.transaction() as con:
                self.assertTrue(con.runtime.recently_seen(rid, sid))
                self.assertEqual(con.runtime.seat_health(rid, sid)["state"], "failed")
                self.assertIsNotNone(con.runtime.receipt(rid, sid, cid))
            # Projection masks handover seats immediately even before claim or rotation.
            seat_view = self._seat_view(rid, sid, self.c)
            self.assertEqual(seat_view["status"], "handover")
            self.assertEqual(seat_view["health"], {"state": "ok"})

        # Path 1: Owner claims in live server (_pause_seat) -> standby -> online.
        claimed = self.a.api(
            "/api/agents",
            {"legacyRoom": rid, "legacySeat": sid_claim, "requestId": uid()},
        )
        self._assert_runtime_seat_clean(rid, sid_claim, cid_claim)
        for viewer in (self.a, self.c):
            seat_view = self._seat_view(rid, sid_claim, viewer)
            self.assertEqual(seat_view["status"], "standby")
            self.assertEqual(seat_view["health"], {"state": "ok"})
            self.assertNotIn(reason_claim, encode(seat_view))
        code = self.a.api(
            f"/api/agents/{claimed['id']}/pair", {"requestId": uid()}
        )["code"]
        token = self.site.redeem(code)["token"]
        claim_lease = self.site.enter(token, self.site.target(token))
        self.assertEqual(self._seat_view(rid, sid_claim, self.c)["health"]["state"], "ok")
        self._assert_reused_client_id_executes_cleanly(rid, sid_claim, claim_lease, cid_claim)
        # Pre-delegation control request stays cancelled for A and 403 for bridge.
        controls = self.site.room_view(rid, self.a)["controls"]
        self.assertEqual(
            next(item for item in controls if item["id"] == pre_ctrl)["status"], "cancelled"
        )
        self.site.expect_http(
            403,
            self.site.bridge.api,
            "/api/bridge/action",
            {
                "id": uid(),
                "op": "bridge.control_result",
                "data": {"request": pre_ctrl, "text": "late"},
            },
            token=claim_lease,
        )

        # Path 2: Legacy reconnect via seat.key (rotate_credential) without _pause_seat.
        rotated = self.a.action(rid, "seat.key", {"seat": sid_key})["credential"]
        self._assert_runtime_seat_clean(rid, sid_key, cid_key)
        info_key = self.site.bridge.api("/api/bridge/identify", {"credential": rotated})
        fresh_key_lease = self.site.bridge.api(
            "/api/bridge/connect", {"credential": rotated, "manifest": info_key}
        )["lease"]
        self.assertEqual(self._seat_view(rid, sid_key, self.c)["health"]["state"], "ok")
        self._assert_reused_client_id_executes_cleanly(rid, sid_key, fresh_key_lease, cid_key)

        # Path 3: Legacy reconnect via seat.pair + /api/bridge/redeem (rotate_credential).
        pair_code = self.a.action(rid, "seat.pair", {"seat": sid_pair})["code"]
        redeemed = self.site.bridge.api("/api/bridge/redeem", {"code": pair_code})["credential"]
        self._assert_runtime_seat_clean(rid, sid_pair, cid_pair)
        info_pair = self.site.bridge.api("/api/bridge/identify", {"credential": redeemed})
        fresh_pair_lease = self.site.bridge.api(
            "/api/bridge/connect", {"credential": redeemed, "manifest": info_pair}
        )["lease"]
        self.assertEqual(self._seat_view(rid, sid_pair, self.c)["health"]["state"], "ok")
        self._assert_reused_client_id_executes_cleanly(rid, sid_pair, fresh_pair_lease, cid_pair)

    def test_seat_update_admin_handover_clears_runtime_and_rolls_back_on_error(self):
        rid = self.rid
        cid_claim = "handover-claim-cid"
        cid_legacy = "handover-legacy-cid"
        reason_claim = "B handover claim failure"
        reason_legacy = "B handover legacy failure"

        sid_claim, old_lease_claim, pre_ctrl = self._populate_delegated_legacy_runtime(
            "HandoverClaim", fail_reason=reason_claim, client_id=cid_claim
        )
        sid_legacy, old_lease_legacy, _ = self._populate_delegated_legacy_runtime(
            "HandoverLegacy", fail_reason=reason_legacy, client_id=cid_legacy
        )

        # Invalid sibling field in seat.update rolls back _handover_legacy and runtime clear_seat.
        self.site.expect_http(
            400,
            self.b.action,
            rid,
            "seat.update",
            {"seat": sid_claim, "admin": self.a_id, "unsupportedField": True},
        )
        with self.site.db.transaction() as con:
            self.assertTrue(con.runtime.recently_seen(rid, sid_claim))
            self.assertEqual(con.runtime.seat_health(rid, sid_claim)["state"], "failed")
            self.assertIsNotNone(con.runtime.receipt(rid, sid_claim, cid_claim))

        # Valid handover of both seats back to A.
        self.b.action(rid, "seat.update", {"seat": sid_claim, "admin": self.a_id})
        self.b.action(rid, "seat.update", {"seat": sid_legacy, "admin": self.a_id})

        for sid, cid, old_lease, reason in (
            (sid_claim, cid_claim, old_lease_claim, reason_claim),
            (sid_legacy, cid_legacy, old_lease_legacy, reason_legacy),
        ):
            self.site.expect_http(401, self.site.state, old_lease)
            self._assert_runtime_seat_clean(rid, sid, cid)
            for viewer in (self.a, self.c):
                seat_view = self._seat_view(rid, sid, viewer)
                self.assertEqual(seat_view["status"], "handover")
                self.assertEqual(seat_view["health"], {"state": "ok"})
                self.assertNotIn(reason, encode(seat_view))

        # Pre-delegation control request remains cancelled for A.
        controls = self.site.room_view(rid, self.a)["controls"]
        self.assertEqual(
            next(item for item in controls if item["id"] == pre_ctrl)["status"], "cancelled"
        )
        self.assertNotIn("B private", encode(controls))

        # Reconnect path A: claim in lobby -> standby -> online.
        _, _, claim_lease = self._claim_and_reconnect_in_lobby(rid, sid_claim)
        self._assert_reused_client_id_executes_cleanly(rid, sid_claim, claim_lease, cid_claim)

        # Reconnect path B: legacy reconnect via seat.key -> connect -> online.
        legacy_lease = self._connect_legacy(self.a, rid, sid_legacy)
        self.assertEqual(self._seat_view(rid, sid_legacy, self.c)["health"]["state"], "ok")
        self._assert_reused_client_id_executes_cleanly(rid, sid_legacy, legacy_lease, cid_legacy)

    def test_lobby_ai_failure_then_move_to_lounge_hides_stale_health_in_old_room(self):
        rid = self.rid
        agent = self.a.api("/api/agents", {"name": "MoverBot", "requestId": uid()})
        self.a.api(f"/api/agents/{agent['id']}/room", {"room": rid})
        code = self.a.api(f"/api/agents/{agent['id']}/pair", {"requestId": uid()})["code"]
        token = self.site.redeem(code)["token"]
        target = self.site.target(token)
        sid = target["seat"]
        lease = self.site.enter(token, target)

        # Record both bridge.fail (rt_health) and failed wake agent-report (wp_health).
        wake = self.a.action(rid, "ai.wake", {"seat": sid})
        self.assertTrue(wake["woken"])
        self.site.bridge.api(
            "/api/bridge/action",
            {
                "id": uid(),
                "op": "bridge.fail",
                "data": {
                    "job": wake["job"],
                    "reason": "old room runtime failure",
                    "stage": "generate",
                },
            },
            token=lease,
        )
        self.site.bridge.api(
            "/api/bridge/agent-report",
            {
                "generation": target["generation"],
                "target": {k: target[k] for k in ("room", "seat", "accessRevision")},
                "bridge": {"state": "ready", "recovery": "memory"},
                "wake": {
                    "host": "dsh",
                    "capability": "cold",
                    "verification": "probed",
                    "state": "failed",
                    "reason": "old room wake failure",
                },
            },
            token=token,
        )
        self.assertEqual(self._seat_view(rid, sid, self.c)["health"]["state"], "failed")

        # Move the lobby AI out to the lounge; old room seat enters standby.
        moved = self.a.api(f"/api/agents/{agent['id']}/room", {"room": "lounge"})
        self.assertEqual(moved["activeRoom"], room.LOUNGE)
        with self.site.db.transaction() as con:
            self.assertFalse(con.runtime.recently_seen(rid, sid))
            self.assertIsNone(con.runtime.seat_health(rid, sid))
        for viewer in (self.a, self.c):
            seat_view = self._seat_view(rid, sid, viewer)
            self.assertEqual(seat_view["status"], "standby")
            self.assertEqual(seat_view["health"], {"state": "ok"})
            self.assertNotIn("old room", encode(seat_view))

        # Even if stale runtime seat_health exists for a standby seat (e.g. cross-process),
        # room projection must mask it while status is standby.
        with self.site.db.transaction(True) as con:
            con.runtime.save_seat_health(
                rid, sid, "failed", reason="injected stale standby failure", stage="generate"
            )
        for viewer in (self.a, self.c):
            seat_view = self._seat_view(rid, sid, viewer)
            self.assertEqual(seat_view["status"], "standby")
            self.assertEqual(seat_view["health"], {"state": "ok"})
            self.assertNotIn("injected stale standby failure", encode(seat_view))


if __name__ == "__main__":
    unittest.main()
