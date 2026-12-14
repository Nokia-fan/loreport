"""Private relay work, receipts and presence through application transactions."""

import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Barrier

import room
from room_runtime import RoomRuntime
from runtime_bus import AppRuntime
from server import App
from storage import Database, load_room


class RuntimePrivacyTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.path = Path(temp.name) / "site.sqlite"
        self.now = 10000
        self.app = self.new_app()
        self.owner = {"id": "owner", "name": "Owner"}
        with self.app.db.transaction(True) as con:
            self.rid = room.create(con, self.owner, {"name": "Relay"})["id"]
            state = load_room(con, self.rid)
            self.kp = next(iter(state["seats"]))
            self.ai = self.action(
                con, "seat.add", "add-ai", {"name": "Agent"}, self.kp
            )["seat"]

    def new_app(self):
        db = Database(self.path)
        self.addCleanup(db.close)

        def clock():
            return self.now

        return App(
            db, runtime=AppRuntime(rooms=RoomRuntime(clock=clock, monotonic=clock))
        )

    def action(self, con, op, cid, data, sid):
        state = load_room(con, self.rid)
        seat = state["seats"][sid]
        return self.app.action(
            con,
            state,
            seat,
            {"op": op, "id": cid, "data": data},
            bridge=sid != self.kp,
        )

    def send(self, op, cid, data, sid=None):
        with self.app.db.transaction(True) as con:
            return self.action(con, op, cid, data, sid or self.kp)

    def terminal(self, cid="local-client", text="private-terminal-marker"):
        return self.send(
            "chat.send", cid, {"channel": f"  terminal/{self.ai}  ", "text": text}
        )

    def control(self, cid="control-client"):
        return self.send(
            "control.request",
            cid,
            {
                "seat": self.ai,
                "operation": "host.write",
                "path": "private-path-marker",
                "content": "private-content-marker",
            },
        )

    def records(self, app=None):
        with (app or self.app).db.transaction() as con:
            return room.private_records(con, self.rid)

    def presence(self, app=None):
        with (app or self.app).db.transaction() as con:
            return room.recently_seen(con, self.rid, self.ai)

    def test_all_private_action_families_retry_and_skip_persistence(self):
        terminal = self.terminal()
        control = self.control()
        reply_data = {"job": terminal["id"], "text": "private-reply-marker"}
        reply = self.send("bridge.reply", "local-reply-client", reply_data, self.ai)
        result_data = {"request": control["id"], "text": "private-result-marker"}
        result = self.send(
            "bridge.control_result", "control-result-client", result_data, self.ai
        )
        self.assertEqual(self.terminal(), terminal)
        self.assertEqual(self.control(), control)
        self.assertEqual(
            self.send("bridge.reply", "local-reply-client", reply_data, self.ai), reply
        )
        self.assertEqual(
            self.send(
                "bridge.control_result", "control-result-client", result_data, self.ai
            ),
            result,
        )
        with self.assertRaises(ValueError):
            self.terminal(text="different-private-content")

        records = self.records()
        self.assertEqual(len(records), 3)
        self.assertFalse(records[terminal["id"]]["awaiting"])
        self.assertEqual(records[reply["id"]]["text"], "private-reply-marker")
        self.assertEqual(records[control["id"]]["result"], "private-result-marker")
        with self.app.db.transaction() as con:
            self.assertEqual(
                [row[0] for row in con.execute("SELECT client_id FROM receipts")],
                ["add-ai"],
            )
            self.assertEqual(
                con.execute("SELECT COUNT(*) FROM events").fetchone()[0], 0
            )
        secrets = (
            b"private-terminal-marker",
            b"private-path-marker",
            b"private-content-marker",
            b"private-reply-marker",
            b"private-result-marker",
            *(value["id"].encode() for value in (terminal, control, reply)),
        )
        for path in self.path.parent.glob(self.path.name + "*"):
            disk = path.read_bytes()
            for secret in secrets:
                self.assertNotIn(secret, disk)

    def test_runtime_isolated_by_app_and_expires(self):
        terminal = self.terminal()
        control = self.control()
        with self.app.db.transaction() as con:
            state = load_room(con, self.rid)
            room.seen(con, state, state["seats"][self.ai])
        second = self.new_app()
        self.assertEqual(self.records(second), {})
        self.assertFalse(self.presence(second))
        self.assertTrue(self.presence())
        self.now += 46
        self.assertFalse(self.presence())
        self.assertIn(control["id"], self.records())
        self.now += 255
        self.assertNotIn(control["id"], self.records())
        self.assertIn(terminal["id"], self.records())
        self.assertNotEqual(self.control(), control)
        self.now += 3600
        self.assertEqual(self.records(), {})

    def test_rotation_keeps_original_receipt_expiry_and_respects_epoch_changes(self):
        request = self.control()
        data = {"request": request["id"], "text": "done"}
        key = (self.rid, self.ai, "result")
        with self.app.db.transaction(True) as con:
            # A receipt staged before rotation must survive the same commit.
            result = self.action(con, "bridge.control_result", "result", data, self.ai)
            state = load_room(con, self.rid)
            room.rotate_credential(con, state, state["seats"][self.ai])
            self.assertEqual(con.runtime.receipt(*key)[1], result)

        self.now += 299
        with self.app.db.transaction(True) as con:
            state = load_room(con, self.rid)
            room.rotate_credential(con, state, state["seats"][self.ai])
        with (
            self.assertRaisesRegex(RuntimeError, "rollback"),
            self.app.db.transaction(True) as con,
        ):
            state = load_room(con, self.rid)
            seat = state["seats"][self.ai]
            # The same admin can return after a handover in another process.
            seat["agentEpoch"] = 2
            room.rotate_credential(con, state, seat)
            self.assertIsNone(con.runtime.receipt(*key))
            del seat["agentEpoch"]
            room.rotate_credential(con, state, seat)
            self.assertIsNone(con.runtime.receipt(*key))
            raise RuntimeError("rollback")
        with self.app.db.transaction() as con:
            self.assertEqual(con.runtime.receipt(*key)[1], result)
        self.now += 2
        with self.app.db.transaction() as con:
            self.assertIsNone(con.runtime.receipt(*key))

    def test_rollback_preserves_existing_private_state(self):
        terminal = self.terminal()
        control = self.control()
        reply_data = {"job": terminal["id"], "text": "rollback reply"}
        result_data = {"request": control["id"], "text": "rollback result"}
        with (
            self.assertRaisesRegex(RuntimeError, "rollback"),
            self.app.db.transaction(True) as con,
        ):
            self.action(con, "bridge.reply", "reply", reply_data, self.ai)
            self.action(con, "bridge.control_result", "result", result_data, self.ai)
            state = load_room(con, self.rid)
            room.seen(con, state, state["seats"][self.ai])
            raise RuntimeError("rollback")
        records = self.records()
        self.assertEqual(len(records), 2)
        self.assertTrue(records[terminal["id"]]["awaiting"])
        self.assertEqual(records[control["id"]]["status"], "pending")
        self.assertFalse(self.presence())
        self.send("bridge.reply", "reply", reply_data, self.ai)
        self.send("bridge.control_result", "result", result_data, self.ai)

    def test_concurrent_duplicate_control_is_executed_once(self):
        barrier = Barrier(2)

        def create():
            barrier.wait(timeout=5)
            return self.control()

        with ThreadPoolExecutor(max_workers=2) as pool:
            first = pool.submit(create)
            second = pool.submit(create)
            self.assertEqual(first.result(timeout=15), second.result(timeout=15))
        self.assertEqual(len(self.records()), 1)

    def test_later_relay_work_is_excluded_from_an_older_sqlite_snapshot(self):
        with self.app.db.transaction() as con:
            old_room = load_room(con, self.rid)
            terminal = self.terminal()
            self.assertEqual(
                room.private_view(con, old_room, old_room["seats"][self.kp]), []
            )
        with self.app.db.transaction() as con:
            current = load_room(con, self.rid)
            items = room.private_view(con, current, current["seats"][self.kp])
        self.assertEqual([item["id"] for item in items], [terminal["id"]])


if __name__ == "__main__":
    unittest.main()
