"""Check local wake lifecycle with a disposable bridge and model transport."""

import json
import os
import queue
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch

from test_room import Player

from bridge import agent_setup, client, device, dsh, portable, wake, wake_transports
from integrations import mcp_stdio
from server import make_server
from storage import uid


def turn(
    key,
    *,
    job_id=None,
    step=0,
    reason="mention",
    actor="human",
    channel="ic",
    expiry=None,
    target=None,
    access_revision=0,
    knowers=None,
):
    event = {"channel": channel}
    if knowers is not None:
        event["knowers"] = knowers
    value = {
        "key": key,
        "job": {
            "id": key if job_id is None else job_id,
            "step": step,
            "seat": "guest",
            "expires": time.time() + 60 if expiry is None else expiry,
            "wakeReason": reason,
            "wakeBy": actor,
            "channel": channel,
            "event": event,
        },
        "context": {"snapshot": {"id": "room", "accessRevision": access_revision}},
    }
    if target is not None:
        value["target"] = target
    return value


class WakeSelectionTests(unittest.TestCase):
    def test_attach_uses_the_environment_that_passed_provider_preflight(self):
        for host, inherited in (("dsh", True), ("dsh", False), ("codex", True), ("codex", False)):
            config = {"agent": host}
            custom = {"env_key": "FIXTURE_API_KEY"} if inherited else None
            with (
                self.subTest(host=host, inherited=inherited),
                tempfile.TemporaryDirectory() as scratch,
                patch.object(agent_setup, "get_wake_config", return_value=config),
                patch.object(portable, "ipc_connection", return_value={}),
                patch.object(wake, "locked", return_value=False),
                patch.object(dsh, "preflight", return_value={"usesProcessEnvironment": inherited}),
                patch.object(wake_transports, "_codex_route", return_value=(custom, "test-model")),
                patch.object(agent_setup, "_start_wake_ipc", return_value={"ok": True}) as ipc,
                patch.object(agent_setup, "_start_wake_standalone", return_value={"ok": True}) as standalone,
                patch.object(device, "persist_listener") as persist,
                patch.object(agent_setup, "emit"),
            ):
                path = Path(scratch).resolve()
                (path / portable.ROUTE).write_text("{}", encoding="utf-8")
                agent_setup.wake_command("wake", ["--exchange", str(path), "--wake-agent", host])
                if inherited:
                    ipc.assert_not_called()
                    standalone.assert_called_once_with(path, config)
                    persist.assert_called_once_with(path, config)
                else:
                    ipc.assert_called_once_with(path, config)
                    standalone.assert_not_called()

    def test_filters_free_ai_terminal_expired_and_legacy_without_hiding_mention(self):
        with tempfile.TemporaryDirectory() as root:
            directory = Path(root)
            turns = [
                turn("4" * 64, reason=None),
                turn("2" * 64, channel="terminal/session"),
                turn("3" * 64, expiry=time.time() - 1),
                turn("7" * 64, reason="turn"),
                turn("0" * 64, reason="free"),
                turn("1" * 64, actor="ai"),
                turn("5" * 64),
                turn("6" * 64, reason="manual"),
            ]
            client.atomic_json(
                directory / "active.json",
                {
                    "expires": time.time() + 60,
                    "active": [value["key"] for value in turns],
                },
            )
            for value in turns:
                client.atomic_json(directory / (value["key"] + ".request.json"), value)
            normal = mcp_stdio.tool(directory, "next_turn", {})
            self.assertEqual(normal["key"], turns[0]["key"])
            eligible = []
            seen = []
            while True:
                item = mcp_stdio.next_wake(directory, skip=seen)
                if item is None:
                    break
                eligible.append(item)
                seen.append(item["key"])
            self.assertEqual(eligible, turns[4:])
            self.assertEqual(
                mcp_stdio.tool(directory, "next_turn", {"key": eligible[0]["key"]}),
                eligible[0],
            )

    def test_scope_change_cancels_inference_and_prevents_delivery(self):
        ready, cancelled = threading.Event(), threading.Event()
        initial = turn("a" * 64)

        class Exchange:
            pending = initial

            def __init__(self):
                self.replies = []

            def poll(self, **_options):
                return self.pending

            def reply(self, current, response):
                self.replies.append((current, response))

        def dispatch(_config, _turn, cancel):
            ready.set()
            if cancel.wait(3):
                cancelled.set()
            return {"text": "late answer"}

        with (
            tempfile.TemporaryDirectory() as directory,
            patch.object(wake_transports, "dispatch", side_effect=dispatch),
        ):
            exchange = Exchange()
            listener = wake.Listener(exchange, {"agent": "codex"}, Path(directory))
            listener.begin()
            self.assertTrue(ready.wait(3))
            exchange.pending = dict(
                initial,
                context={"snapshot": {"id": "room", "accessRevision": 1}},
            )
            listener.finish()
            self.assertTrue(cancelled.wait(3))
            if listener.inflight is not None:
                listener.inflight.thread.join(3)
                listener.finish()
            self.assertEqual(listener.records[initial["key"]]["status"], "cancelled")
            self.assertFalse(exchange.replies)

    def test_transient_authority_failure_retries_only_after_current_turn_is_verified(
        self,
    ):
        current = turn("a" * 64)

        class Exchange:
            def __init__(self):
                self.authorized = True
                self.answers = []

            def poll(self, **_options):
                if not self.authorized:
                    raise wake.BridgeUnverified("temporary verification failure")
                return current

            def reply(self, pending, result):
                self.answers.append((pending["key"], result))

        with (
            tempfile.TemporaryDirectory() as directory,
            patch.object(wake, "RETRY_DELAYS", (0, 0)),
            patch.object(
                wake_transports, "dispatch", return_value={"text": "reply"}
            ) as dispatch,
        ):
            exchange = Exchange()
            listener = wake.Listener(exchange, {"agent": "codex"}, Path(directory))
            listener.begin()
            listener.inflight.thread.join(3)
            exchange.authorized = False
            listener.finish()
            self.assertFalse(exchange.answers)
            self.assertEqual(listener.records[current["key"]]["status"], "retrying")
            self.assertRaises(wake.BridgeUnverified, listener.begin)
            self.assertEqual(dispatch.call_count, 1)
            exchange.authorized = True
            listener.begin()
            listener.inflight.thread.join(3)
            listener.finish()
            self.assertEqual(exchange.answers, [(current["key"], {"text": "reply"})])
            self.assertEqual(listener.records[current["key"]]["attempts"], 2)

    def test_local_reply_retries_without_repeating_inference(self):
        current = turn("a" * 64)

        class Exchange:
            attempts = 0

            def poll(self, **_options):
                return current

            def reply(self, _pending, response):
                self.attempts += 1
                if self.attempts == 1:
                    raise OSError("temporary local IO failure")
                self.response = response

        with (
            tempfile.TemporaryDirectory() as directory,
            patch.object(wake, "RETRY_DELAYS", (0, 0)),
            patch.object(
                wake_transports, "dispatch", return_value={"text": "reply"}
            ) as dispatch,
        ):
            exchange = Exchange()
            listener = wake.Listener(exchange, {"agent": "codex"}, Path(directory))
            listener.begin()
            listener.inflight.thread.join(3)
            listener.finish()
            self.assertEqual(listener.published["status"], "retrying")
            listener.finish()
            self.assertEqual(listener.published["status"], "delivered")
            self.assertEqual(exchange.response, {"text": "reply"})
            dispatch.assert_called_once()

    def test_legacy_bridge_requires_advancing_matching_publications(self):
        current = turn("a" * 64)
        with (
            tempfile.TemporaryDirectory() as directory,
            patch.object(wake, "locked", return_value=True),
        ):
            path = Path(directory)
            key = current["key"]
            client.atomic_json(path / (key + ".request.json"), current)
            manifest = {"active": [key], "seat": {"room": "room", "seat": "guest"}}

            def publish(stamp):
                client.atomic_json(path / "active.json", dict(manifest, expires=stamp))

            expires = time.time() + 57
            publish(expires)
            exchange = wake.Exchange(path)
            self.assertIsNone(exchange.poll())
            self.assertIsNone(exchange.poll())
            publish(expires + 1)
            pending = exchange.poll()
            self.assertEqual(pending["key"], key)
            with self.assertRaises(wake.BridgeUnverified):
                exchange.reply(pending, {"text": "reply"})
            publish(expires + 2)
            self.assertEqual(
                exchange.reply(pending, {"text": "reply"}), {"queued": True}
            )

    def test_unattested_native_legacy_context_contains_only_current_public_trigger(
        self,
    ):
        current = turn("a" * 64)
        current["job"]["text"] = "The current mention"
        current["job"]["event"] = {
            "channel": "ic",
            "hidden": False,
            "knowers": "public",
        }
        current["context"]["campaign"] = {"notes": "cached secret notebook"}
        current["context"]["snapshot"]["events"] = [{"text": "older hidden line"}]
        current["context"]["snapshot"]["game"] = {"rolls": [{"text": "private roll"}]}
        trimmed = wake.legacy_trigger(current)
        self.assertEqual(trimmed["job"]["text"], current["job"]["text"])
        self.assertEqual(wake.scope(trimmed), wake.scope(current))
        for stale in ("cached secret notebook", "older hidden line", "private roll"):
            self.assertNotIn(stale, json.dumps(trimmed))
        current["job"]["channel"] = "dm/secret"
        self.assertIsNone(wake.legacy_trigger(current))

    def test_new_room_manifest_binds_key_to_access_revision(self):
        current = turn("a" * 64)
        with tempfile.TemporaryDirectory() as directory:
            adapter = client.FileAdapter(Path(directory), strict_access=True)
            adapter.access_revision = 2
            adapter.sync_active([current["job"]])
            initial = client.load_json(adapter.root / "active.json")
            self.assertEqual(initial["accessRevision"], 2)
            adapter.access_revision = 3
            adapter.sync_active([current["job"]])
            updated = client.load_json(adapter.root / "active.json")
            self.assertEqual(updated["accessRevision"], 3)
            self.assertNotEqual(initial["active"], updated["active"])

    def test_records_attempts_before_dispatch_and_bounds_retries_after_restart(self):
        first, second = turn("a" * 64), turn("b" * 64)

        class Exchange:
            pending = first

            def poll(self, *, key=None, skip=(), target=None):
                selected = self.pending
                if selected["key"] not in skip and (
                    key is None or selected["key"] == key
                ):
                    return selected
                return None

        with (
            tempfile.TemporaryDirectory() as directory,
            patch.object(wake, "RETRY_DELAYS", (0, 0)),
            patch.object(
                wake_transports,
                "dispatch",
                side_effect=wake_transports.WakeTransportError("test failure"),
            ) as dispatch,
        ):
            exchange, path = Exchange(), Path(directory)
            config = {"agent": "webhook"}
            for i in range(3):
                listener = wake.Listener(exchange, config, path)
                listener.begin()
                listener.inflight.thread.join(3)
                listener.finish()
                self.assertEqual(listener.records[first["key"]]["attempts"], i + 1)
            listener.begin()
            self.assertEqual(listener.published["status"], "failed")
            self.assertEqual(dispatch.call_count, 3)
            exchange.pending = second
            listener.begin()
            listener.inflight.thread.join(3)
            listener.finish()
            self.assertEqual(listener.records[second["key"]]["attempts"], 1)

    def test_event_driven_listener_wakes_immediately_on_turn_dispatch_and_stop(self):
        first = turn("c" * 64)

        class EventExchange:
            def __init__(self):
                self.lock = threading.Lock()
                self.cond = threading.Condition(self.lock)
                self.seq = 0
                self.pending = None
                self.polls = 0
                self.replies = []
                self.replied = threading.Event()

            def current_seq(self):
                with self.lock:
                    return self.seq

            def notify(self):
                with self.lock:
                    self.seq += 1
                    self.cond.notify_all()

            def wait_change(self, seq, timeout, *, stop_event=None, extra_event=None):
                deadline = time.monotonic() + timeout
                with self.lock:
                    while (
                        self.seq == seq
                        and not (stop_event and stop_event.is_set())
                        and not (extra_event and extra_event.is_set())
                    ):
                        remaining = deadline - time.monotonic()
                        if remaining <= 0:
                            break
                        self.cond.wait(remaining)
                    return self.seq

            def poll(self, *, key=None, skip=(), target=None, require_verified=False):
                with self.lock:
                    self.polls += 1
                    selected = self.pending
                    if selected is None:
                        return None
                    if selected["key"] in skip:
                        return None
                    if key is not None and selected["key"] != key:
                        return None
                    return selected

            def reply(self, pending, response):
                with self.lock:
                    self.replies.append((pending["key"], response))
                    self.replied.set()
                return {"queued": True}

        with (
            tempfile.TemporaryDirectory() as directory,
            patch.object(
                wake_transports, "dispatch", return_value={"text": "fast reply"}
            ),
        ):
            exchange = EventExchange()
            stop_event = threading.Event()
            delivered = threading.Event()
            published = []

            def on_publish(report):
                published.append(report)
                if report.get("status") == "delivered":
                    delivered.set()

            listener = wake.Listener(
                exchange,
                {"agent": "codex"},
                Path(directory),
                stop_event=stop_event,
                on_publish=on_publish,
            )
            worker = threading.Thread(target=listener.run, daemon=True)
            worker.start()
            try:
                time.sleep(0.15)
                self.assertEqual(exchange.polls, 1)
                started_at = time.monotonic()
                with exchange.lock:
                    exchange.pending = first
                exchange.notify()
                self.assertTrue(delivered.wait(0.8))
                elapsed = time.monotonic() - started_at
                self.assertLess(elapsed, 0.5)
                self.assertEqual(
                    exchange.replies, [(first["key"], {"text": "fast reply"})]
                )
                self.assertTrue(any(item["status"] == "dispatching" for item in published))
                self.assertTrue(any(item["status"] == "delivered" for item in published))
                self.assertTrue(all(item.get("ok") is True for item in published))
                stop_started = time.monotonic()
                stop_event.set()
                exchange.notify()
                worker.join(0.8)
                self.assertFalse(worker.is_alive())
                self.assertLess(time.monotonic() - stop_started, 0.5)
            finally:
                stop_event.set()
                exchange.notify()
                worker.join(3)

    def test_event_driven_listener_cancels_inflight_immediately_on_scope_change(self):
        initial = turn("d" * 64)
        ready, cancelled = threading.Event(), threading.Event()

        class EventExchange:
            def __init__(self):
                self.lock = threading.Lock()
                self.cond = threading.Condition(self.lock)
                self.seq = 0
                self.pending = initial
                self.replies = []

            def current_seq(self):
                with self.lock:
                    return self.seq

            def notify(self):
                with self.lock:
                    self.seq += 1
                    self.cond.notify_all()

            def wait_change(self, seq, timeout, *, stop_event=None, extra_event=None):
                deadline = time.monotonic() + timeout
                with self.lock:
                    while (
                        self.seq == seq
                        and not (stop_event and stop_event.is_set())
                        and not (extra_event and extra_event.is_set())
                    ):
                        remaining = deadline - time.monotonic()
                        if remaining <= 0:
                            break
                        self.cond.wait(remaining)
                    return self.seq

            def poll(self, *, key=None, skip=(), target=None, require_verified=False):
                with self.lock:
                    selected = self.pending
                    if selected is None or selected["key"] in skip:
                        return None
                    if key is not None and selected["key"] != key:
                        return None
                    return selected

            def reply(self, pending, response):
                self.replies.append((pending, response))

        def slow_dispatch(_config, _turn, cancel):
            ready.set()
            if cancel.wait(3):
                cancelled.set()
            return {"text": "late"}

        with (
            tempfile.TemporaryDirectory() as directory,
            patch.object(wake_transports, "dispatch", side_effect=slow_dispatch),
        ):
            exchange = EventExchange()
            stop_event = threading.Event()
            listener = wake.Listener(
                exchange, {"agent": "codex"}, Path(directory), stop_event=stop_event
            )
            worker = threading.Thread(target=listener.run, daemon=True)
            worker.start()
            try:
                self.assertTrue(ready.wait(2))
                changed_at = time.monotonic()
                with exchange.lock:
                    exchange.pending = dict(
                        initial,
                        context={"snapshot": {"id": "room", "accessRevision": 1}},
                    )
                exchange.notify()
                self.assertTrue(cancelled.wait(0.8))
                self.assertLess(time.monotonic() - changed_at, 0.5)
                stop_event.set()
                exchange.notify()
                worker.join(2)
                self.assertFalse(worker.is_alive())
                self.assertEqual(
                    listener.records[initial["key"]]["status"], "cancelled"
                )
                self.assertFalse(exchange.replies)
            finally:
                stop_event.set()
                exchange.notify()
                worker.join(3)

    def test_event_driven_dsh_play_wakes_immediately_on_receipt(self):
        current = {
            "key": "e" * 64,
            "target": {"room": "room", "seat": "guest", "generation": 1},
            "job": {
                "id": "job-dsh-fast",
                "step": 0,
                "seat": "guest",
                "channel": "ic",
                "expires": time.time() + 60,
                "event": {"channel": "ic", "knowers": "public"},
            },
            "context": {"snapshot": {"id": "room", "accessRevision": 0}},
        }

        class EventExchange:
            def __init__(self):
                self.lock = threading.Lock()
                self.cond = threading.Condition(self.lock)
                self.seq = 0
                self.receipt_value = {"result": "queued"}
                self.replied = threading.Event()

            def current_seq(self):
                with self.lock:
                    return self.seq

            def notify(self):
                with self.lock:
                    self.seq += 1
                    self.cond.notify_all()

            def wait_change(self, seq, timeout, *, stop_event=None, extra_event=None):
                deadline = time.monotonic() + timeout
                with self.lock:
                    while self.seq == seq and not (stop_event and stop_event.is_set()):
                        remaining = deadline - time.monotonic()
                        if remaining <= 0:
                            break
                        self.cond.wait(remaining)
                    return self.seq

            def poll(self, **_options):
                return current

            def reply(self, _turn, _answer):
                self.replied.set()
                return {"queued": True}

            def receipt(self, _turn):
                with self.lock:
                    return dict(self.receipt_value)

        with tempfile.TemporaryDirectory() as tmp, patch.object(dsh, "ACP") as cls:
            exchange = EventExchange()
            listener = wake.Listener(
                exchange,
                {"agent": "dsh", "workspace": tmp, "session": None},
                Path(tmp),
            )
            peer = cls.return_value.__enter__.return_value
            peer.sid = "fast-session"
            peer.prompt.return_value = '{"text":"quick"}'

            def publish_receipt():
                exchange.replied.wait(2)
                time.sleep(0.05)
                with exchange.lock:
                    exchange.receipt_value = {"result": "published", "eventId": 9}
                exchange.notify()

            notifier = threading.Thread(target=publish_receipt, daemon=True)
            notifier.start()
            started = time.monotonic()
            result = dsh.play(listener, current)
            elapsed = time.monotonic() - started
            notifier.join(2)
            self.assertEqual(result, "published")
            self.assertLess(elapsed, 0.35)

    def test_attach_wake_start_wake_and_stop_delegate_to_device_control_ipc(self):
        config = {"agent": "webhook", "url": "http://127.0.0.1:8123/wake"}
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            exchange = root / "exchange"
            exchange.mkdir()
            admin = root / device.ADMIN
            admin.mkdir()
            (admin / portable.ROUTE).write_text("{}", encoding="utf-8")

            # attach_wake leaves report untouched if portable already started wake.
            preattached = {
                "ok": True,
                "exchange": str(exchange),
                "wake": {"ok": True, "enabled": True, "pid": 99},
            }
            with patch.object(agent_setup, "start_wake") as start_mock:
                self.assertEqual(
                    agent_setup.attach_wake(preattached, config), preattached
                )
                start_mock.assert_not_called()

            # start_wake uses device-control IPC wake-start when available.
            inproc = {"ok": True, "enabled": True, "status": "waiting", "pid": 777}
            with (
                patch.object(
                    portable, "ipc_connection", return_value=inproc
                ) as ipc_mock,
                patch.object(agent_setup, "launch_worker") as spawn_mock,
            ):
                self.assertEqual(agent_setup.start_wake(exchange, config), inproc)
                ipc_mock.assert_called_once_with(
                    admin, "wake-start", {"config": config}, reply_timeout=25
                )
                spawn_mock.assert_not_called()

            # Old portable worker error falls back cleanly to standalone _wake-worker.
            standalone = {"ok": True, "enabled": True, "status": "waiting", "pid": 888}
            with (
                patch.object(
                    portable,
                    "ipc_connection",
                    side_effect=ValueError("无效的设备管理请求。"),
                ),
                patch.object(
                    agent_setup, "launch_worker", return_value=standalone
                ) as spawn_mock,
            ):
                self.assertEqual(agent_setup.start_wake(exchange, config), standalone)
                spawn_mock.assert_called_once()

            # Real validation/conflict errors propagate without spawning standalone worker.
            with (
                patch.object(
                    portable,
                    "ipc_connection",
                    side_effect=ValueError(
                        "A different wake configuration is running. Stop it before changing adapters."
                    ),
                ),
                patch.object(agent_setup, "launch_worker") as spawn_mock,
            ):
                with self.assertRaisesRegex(
                    client.BridgeError, "different wake configuration"
                ):
                    agent_setup.start_wake(exchange, config)
                spawn_mock.assert_not_called()

            # wake.stop delegates to device-control IPC wake-stop when non-QQ.
            stopped = {"ok": True, "enabled": False, "status": "stopped"}
            with (
                patch.object(
                    wake, "status", return_value={"ok": True, "enabled": True, "agent": "webhook"}
                ),
                patch.object(
                    portable, "ipc_connection", return_value=stopped
                ) as ipc_mock,
            ):
                self.assertEqual(wake.stop(exchange), stopped)
                ipc_mock.assert_called_once_with(
                    admin, "wake-stop", {}, reply_timeout=23
                )

            # wake.stop skips IPC for deepseek-qq and falls back cleanly on old workers.
            with (
                patch.object(
                    wake,
                    "status",
                    return_value={"ok": True, "enabled": True, "agent": "deepseek-qq"},
                ),
                patch.object(portable, "ipc_connection") as ipc_mock,
                patch.object(wake, "running", return_value=None),
            ):
                wake.stop(exchange)
                ipc_mock.assert_not_called()

            with (
                patch.object(
                    wake, "status", return_value={"ok": True, "enabled": False, "status": "stopped"}
                ),
                patch.object(
                    portable,
                    "ipc_connection",
                    side_effect=ValueError("无效的设备管理请求。"),
                ),
                patch.object(wake, "running", return_value=None),
            ):
                self.assertEqual(wake.stop(exchange), stopped)

    def test_scope_includes_channel_and_dm_audience_knowers(self):
        target = {"room": "room", "seat": "guest", "generation": 1}
        ic = turn("a" * 64, job_id="job-scope", target=target, channel="ic")
        ooc = turn("a" * 64, job_id="job-scope", target=target, channel="ooc")
        dm1 = turn(
            "a" * 64,
            job_id="job-scope",
            target=target,
            channel="dm/t1",
            knowers=["guest", "owner"],
        )
        dm1_reordered = turn(
            "a" * 64,
            job_id="job-scope",
            target=target,
            channel="dm/t1",
            knowers=["owner", "guest"],
        )
        dm1_wider = turn(
            "a" * 64,
            job_id="job-scope",
            target=target,
            channel="dm/t1",
            knowers=["guest", "owner", "kp"],
        )
        dm2 = turn(
            "a" * 64,
            job_id="job-scope",
            target=target,
            channel="dm/t2",
            knowers=["guest", "owner"],
        )
        self.assertEqual(wake.scope(dm1), wake.scope(dm1_reordered))
        self.assertEqual(
            len(
                {
                    wake.scope(ic),
                    wake.scope(ooc),
                    wake.scope(dm1),
                    wake.scope(dm1_wider),
                    wake.scope(dm2),
                }
            ),
            5,
        )

    def test_resume_key_rotation_recovers_webhook_and_bounds_crash_loops(self):
        target = {"room": "room", "seat": "guest", "generation": 1}

        class SessionExchange:
            def __init__(self, session, pending):
                self.session = session
                self.pending = pending

            def poll(self, *, key=None, skip=(), target=None):
                selected = self.pending
                if selected["key"] in skip:
                    return None
                if key is not None and selected["key"] != key:
                    return None
                return selected

        with (
            tempfile.TemporaryDirectory() as directory,
            patch.object(wake, "RETRY_DELAYS", (0, 0)),
            patch.object(wake_transports, "dispatch", return_value=None) as dispatch,
        ):
            path = Path(directory)
            config = {"agent": "webhook", "url": "http://127.0.0.1:8123/wake"}
            # Deliver on session s1 with k1, then simulate kill + resume across s2..s5.
            k1 = "1" * 64
            t1 = turn(k1, job_id="job-resume", target=target)
            l1 = wake.Listener(SessionExchange("s1", t1), config, path)
            l1.begin()
            l1.inflight.thread.join(3)
            l1.finish()
            self.assertEqual(l1.records[k1]["status"], "delivered")
            self.assertEqual(l1.records[k1]["session"], "s1")

            # Crash-loop recoveries are bounded to len(RETRY_DELAYS) + 1 = 3.
            keys = [k1]
            for idx, ch in enumerate(("2", "3", "4"), start=1):
                key = ch * 64
                keys.append(key)
                current = turn(key, job_id="job-resume", target=target)
                listener = wake.Listener(
                    SessionExchange(f"s{idx + 1}", current), config, path
                )
                listener.begin()
                self.assertIsNotNone(listener.inflight)
                listener.inflight.thread.join(3)
                listener.finish()
                self.assertEqual(listener.records[keys[-2]]["status"], "superseded")
                self.assertEqual(listener.records[key]["status"], "delivered")
                self.assertEqual(listener.records[key]["recoveries"], idx)
            self.assertEqual(dispatch.call_count, 4)

            # 4th recovery exceeds the cap and fails without dispatching again.
            k5 = "5" * 64
            t5 = turn(k5, job_id="job-resume", target=target)
            l5 = wake.Listener(SessionExchange("s5", t5), config, path)
            l5.begin()
            self.assertIsNone(l5.inflight)
            self.assertEqual(l5.records[keys[-1]]["status"], "superseded")
            self.assertEqual(l5.records[k5]["status"], "failed")
            self.assertEqual(dispatch.call_count, 4)

            # Subsequent resume startup calling retry_previous_failures() must stay capped.
            k6 = "6" * 64
            t6 = turn(k6, job_id="job-resume", target=target)
            l6 = wake.Listener(SessionExchange("s6", t6), config, path)
            l6.retry_previous_failures()
            self.assertEqual(l6.records[k5]["status"], "failed")
            l6.begin()
            self.assertIsNone(l6.inflight)
            self.assertEqual(l6.records[k6]["status"], "failed")
            self.assertEqual(dispatch.call_count, 4)

            # Superseded keys are permanently skipped in begin().
            l_old = wake.Listener(SessionExchange("s6", t1), config, path)
            l_old.begin()
            self.assertIsNone(l_old.inflight)
            self.assertEqual(dispatch.call_count, 4)

        # Normal 3-attempt delivery failure (recoveries=0) still retries after retry_previous_failures() on both same-session restart and resume.
        for label, next_session, next_key in (
            ("same_session_restart", "s1", "1" * 64),
            ("resume_rotated_key", "s2", "2" * 64),
        ):
            with (
                self.subTest(restart=label),
                tempfile.TemporaryDirectory() as directory,
                patch.object(wake, "RETRY_DELAYS", (0, 0)),
                patch.object(
                    wake_transports,
                    "dispatch",
                    side_effect=[
                        wake_transports.WakeTransportError("down 1"),
                        wake_transports.WakeTransportError("down 2"),
                        wake_transports.WakeTransportError("down 3"),
                        None,
                    ],
                ) as dispatch,
            ):
                path = Path(directory)
                config = {"agent": "webhook", "url": "http://127.0.0.1:8123/wake"}
                t1 = turn("1" * 64, job_id="job-normal-fail", target=target)
                l1 = wake.Listener(SessionExchange("s1", t1), config, path)
                for _ in range(3):
                    l1.begin()
                    l1.inflight.thread.join(3)
                    l1.finish()
                self.assertEqual(l1.records[t1["key"]]["status"], "failed")
                self.assertEqual(l1.records[t1["key"]]["recoveries"], 0)
                t_next = turn(next_key, job_id="job-normal-fail", target=target)
                restarted = wake.Listener(
                    SessionExchange(next_session, t_next), config, path
                )
                restarted.retry_previous_failures()
                restarted.begin()
                self.assertIsNotNone(restarted.inflight)
                restarted.inflight.thread.join(3)
                restarted.finish()
                self.assertEqual(restarted.records[next_key]["status"], "delivered")
                self.assertEqual(dispatch.call_count, 4)

        # In-session retry of a recovered key must not self-cancel against the superseded key.
        with (
            tempfile.TemporaryDirectory() as directory,
            patch.object(wake, "RETRY_DELAYS", (0, 0)),
            patch.object(
                wake_transports,
                "dispatch",
                side_effect=[
                    None,
                    wake_transports.WakeTransportError("temporary 503"),
                    None,
                ],
            ) as dispatch,
        ):
            path = Path(directory)
            config = {"agent": "webhook", "url": "http://127.0.0.1:8123/wake"}
            t1 = turn("1" * 64, job_id="job-in-session-retry", target=target)
            l1 = wake.Listener(SessionExchange("s1", t1), config, path)
            l1.begin()
            l1.inflight.thread.join(3)
            l1.finish()
            t2 = turn("2" * 64, job_id="job-in-session-retry", target=target)
            l2 = wake.Listener(SessionExchange("s2", t2), config, path)
            l2.begin()
            l2.inflight.thread.join(3)
            l2.finish()
            self.assertEqual(l2.records[t2["key"]]["status"], "retrying")
            l2.begin()
            l2.inflight.thread.join(3)
            l2.finish()
            self.assertEqual(l2.records[t2["key"]]["status"], "delivered")
            self.assertEqual(dispatch.call_count, 3)

    def test_key_rotation_refuses_recovery_on_scope_session_or_committed_status(self):
        target = {"room": "room", "seat": "guest", "generation": 1}

        class SessionExchange:
            def __init__(self, session, pending):
                self.session = session
                self.pending = pending

            def poll(self, *, key=None, skip=(), target=None):
                selected = self.pending
                if selected["key"] in skip:
                    return None
                if key is not None and selected["key"] != key:
                    return None
                return selected

            def reply(self, _pending, _response):
                return {"queued": True}

        cases = [
            (
                "same_session",
                "webhook",
                "delivered",
                "s1",
                "s1",
                turn("2" * 64, job_id="job-guard", target=target),
            ),
            (
                "missing_current_session",
                "webhook",
                "delivered",
                "s1",
                None,
                turn("2" * 64, job_id="job-guard", target=target),
            ),
            (
                "room_moved",
                "webhook",
                "delivered",
                "s1",
                "s2",
                turn(
                    "2" * 64,
                    job_id="job-guard",
                    target={"room": "room-2", "seat": "guest", "generation": 2},
                ),
            ),
            (
                "generation_changed",
                "webhook",
                "delivered",
                "s1",
                "s2",
                turn(
                    "2" * 64,
                    job_id="job-guard",
                    target={"room": "room", "seat": "guest", "generation": 2},
                ),
            ),
            (
                "access_revision_changed",
                "webhook",
                "delivered",
                "s1",
                "s2",
                turn("2" * 64, job_id="job-guard", target=target, access_revision=1),
            ),
            (
                "channel_changed",
                "webhook",
                "delivered",
                "s1",
                "s2",
                turn(
                    "2" * 64,
                    job_id="job-guard",
                    target=target,
                    channel="dm/t1",
                    knowers=["guest", "owner"],
                ),
            ),
            (
                "codex_already_delivered",
                "codex",
                "delivered",
                "s1",
                "s2",
                turn("2" * 64, job_id="job-guard", target=target),
            ),
            *[
                (
                    f"committed_{status}",
                    "webhook",
                    status,
                    "s1",
                    "s2",
                    turn("2" * 64, job_id="job-guard", target=target),
                )
                for status in (
                    "queued",
                    "unknown",
                    "published",
                    "draft_pending",
                    "discarded",
                    "rejected",
                    "cancelled",
                )
            ],
        ]
        for label, agent, prior_status, old_sess, new_sess, t2 in cases:
            with (
                self.subTest(case=label),
                tempfile.TemporaryDirectory() as directory,
                patch.object(wake_transports, "dispatch") as dispatch,
            ):
                path = Path(directory)
                t1 = turn("1" * 64, job_id="job-guard", target=target)
                cfg = (
                    {"agent": "webhook", "url": "http://127.0.0.1:8123/wake"}
                    if agent == "webhook"
                    else {"agent": "codex"}
                )
                seed = wake.Listener(SessionExchange(old_sess, t1), cfg, path)
                seed.mark(t1, prior_status, 1)
                resumed = wake.Listener(SessionExchange(new_sess, t2), cfg, path)
                resumed.begin()
                self.assertIsNone(resumed.inflight)
                dispatch.assert_not_called()
                self.assertEqual(resumed.records[t2["key"]]["status"], "cancelled")
                self.assertEqual(resumed.records[t1["key"]]["status"], prior_status)

        # DM audience knowers change must also fail closed across sessions.
        with (
            tempfile.TemporaryDirectory() as directory,
            patch.object(wake_transports, "dispatch") as dispatch,
        ):
            path = Path(directory)
            cfg = {"agent": "webhook", "url": "http://127.0.0.1:8123/wake"}
            dm_before = turn(
                "1" * 64,
                job_id="job-dm-guard",
                target=target,
                channel="dm/t1",
                knowers=["guest", "owner"],
            )
            dm_after = turn(
                "2" * 64,
                job_id="job-dm-guard",
                target=target,
                channel="dm/t1",
                knowers=["guest", "owner", "kp"],
            )
            seed = wake.Listener(SessionExchange("s1", dm_before), cfg, path)
            seed.mark(dm_before, "delivered", 1)
            resumed = wake.Listener(SessionExchange("s2", dm_after), cfg, path)
            resumed.begin()
            self.assertIsNone(resumed.inflight)
            dispatch.assert_not_called()
            self.assertEqual(resumed.records[dm_after["key"]]["status"], "cancelled")

        # Older jobs.json record missing "session" still recovers when scope matches & current session exists.
        with (
            tempfile.TemporaryDirectory() as directory,
            patch.object(wake_transports, "dispatch", return_value=None) as dispatch,
        ):
            path = Path(directory)
            cfg = {"agent": "webhook", "url": "http://127.0.0.1:8123/wake"}
            t1 = turn("1" * 64, job_id="job-legacy-rec", target=target)
            t2 = turn("2" * 64, job_id="job-legacy-rec", target=target)
            client.atomic_json(
                path / "jobs.json",
                {
                    t1["key"]: {
                        "scope": wake.scope(t1),
                        "job": wake.job_identity(t1),
                        "status": "delivered",
                        "attempts": 1,
                        "next_at": 0,
                    }
                },
            )
            resumed = wake.Listener(SessionExchange("s2", t2), cfg, path)
            resumed.begin()
            self.assertIsNotNone(resumed.inflight)
            resumed.inflight.thread.join(3)
            resumed.finish()
            dispatch.assert_called_once()
            self.assertEqual(resumed.records[t1["key"]]["status"], "superseded")
            self.assertEqual(resumed.records[t2["key"]]["status"], "delivered")

    def test_exchange_wraps_ipc_offline_and_deadline_on_poll_and_reply(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / portable.ROUTE).write_text("{}", encoding="utf-8")
            exchange = wake.Exchange(root)
            sample = turn("a" * 64)
            with patch.object(
                portable,
                "ipc_connection",
                side_effect=portable.ExchangeDeadline("timed out"),
            ):
                with self.assertRaises(wake.BridgeUnverified):
                    exchange.poll(require_verified=True)
                with self.assertRaises(wake.BridgeUnverified):
                    exchange.reply(sample, {"text": "hi"})
            with patch.object(
                portable,
                "ipc_connection",
                side_effect=portable.ExchangeOffline("gone"),
            ):
                with self.assertRaises(wake.BridgeStopped):
                    exchange.poll(require_verified=True)
                with self.assertRaises(wake.BridgeStopped):
                    exchange.reply(sample, {"text": "hi"})


class WakeCliTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        home = self.root / "isolated home"
        home.mkdir()
        self.env = dict(os.environ, HOME=str(home), USERPROFILE=str(home))
        service = make_server("127.0.0.1", 0, self.root / "site.sqlite")
        self.serve(service)
        self.origin = f"http://127.0.0.1:{service.server_port}"
        self.owner = Player(self.origin)
        self.owner.api(
            "/api/register", {"name": "Wake tester", "password": "test-only-password"}
        )
        self.room = self.owner.api("/api/rooms", {"name": "Wake test room"})["id"]
        self.posts = queue.Queue()
        posts = self.posts

        class Webhook(BaseHTTPRequestHandler):
            def do_POST(self):
                payload = json.loads(
                    self.rfile.read(int(self.headers["Content-Length"]))
                )
                posts.put((payload, self.headers["Idempotency-Key"]))
                self.send_response(204)
                self.end_headers()

            def log_message(self, *_args):
                pass

        endpoint = ThreadingHTTPServer(("127.0.0.1", 0), Webhook)
        self.serve(endpoint)
        self.flags = [
            "--wake-agent",
            "webhook",
            "--wake-url",
            f"http://127.0.0.1:{endpoint.server_port}/wake",
        ]
        archive = self.root / "byoh-agent.pyz"
        archive.write_bytes(self.owner.api("/agent/byoh-agent.pyz"))
        self.command = [
            getattr(sys, "_base_executable", None) or sys.executable,
            str(archive),
        ]

    def serve(self, service):
        thread = threading.Thread(target=service.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(service.server_close)
        self.addCleanup(thread.join, 5)
        self.addCleanup(service.shutdown)

    def cli(self, *args, stdin=None):
        result = subprocess.run(
            [*self.command, *args],
            cwd=self.root,
            env=self.env,
            input=stdin,
            capture_output=True,
            encoding="utf-8",
            timeout=35,
            check=False,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        return json.loads(result.stdout)

    def pair(self, code, *flags):
        process = subprocess.Popen(
            [*self.command, "--server", self.origin, "--worker", *flags],
            cwd=self.root,
            env=self.env,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            text=True,
            encoding="utf-8",
        )
        self.addCleanup(self.kill, process)
        with process.stdin:
            process.stdin.write(code + "\n")
        lines = queue.Queue()
        threading.Thread(
            target=lambda: lines.put(process.stdout.readline()), daemon=True
        ).start()
        result = json.loads(lines.get(timeout=30))
        self.assertTrue(result.get("ok"), result)
        self.exchange = result["exchange"]
        self.addCleanup(self.cli, "wake-stop", "--exchange", self.exchange)
        return process, result

    @staticmethod
    def kill(process):
        if process.poll() is None:
            process.terminate()
            process.wait(timeout=10)
        process.stdout.close()

    def eventually(self, probe):
        deadline = time.monotonic() + 12
        while time.monotonic() < deadline:
            if result := probe():
                return result
            time.sleep(0.2)
        self.fail("Timed out awaiting the local bridge or turn")

    def in_exchange(self, command, *args, stdin=None):
        return self.cli(command, "--exchange", self.exchange, *args, stdin=stdin)

    def test_portable_pair_starts_wake_once_and_keyed_reply_uses_same_room(self):
        agent = self.owner.api("/api/agents", {"name": "ColdGuest", "requestId": uid()})
        api = "/api/agents/" + agent["id"]
        seat = self.owner.api(api + "/room", {"room": self.room})["activeSeat"]
        code = self.owner.api(api + "/pair", {"requestId": uid()})["code"]
        process, report = self.pair(code, *self.flags)
        self.assertTrue(report["wake"]["enabled"])
        self.assertEqual(report["pid"], report["wake"]["pid"])
        self.assertEqual(
            self.in_exchange("wake", *self.flags)["pid"], report["wake"]["pid"]
        )
        active = self.eventually(
            lambda: self.in_exchange("status")["status"] == "ready"
        )
        self.assertTrue(active)
        self.owner.action(
            self.room, "chat.send", {"channel": "ic", "text": "A normal line."}
        )
        with self.assertRaises(queue.Empty):
            self.posts.get(timeout=3)
        self.owner.action(
            self.room, "chat.send", {"channel": "ic", "text": "Testing @ColdGuest now."}
        )
        request, idempotency = self.posts.get(timeout=12)
        key = request["key"]
        self.assertEqual(request["target"], {"room": self.room, "seat": seat})
        self.assertEqual(idempotency, key)
        self.assertNotIn("Testing", json.dumps(request))
        self.eventually(
            lambda: self.in_exchange("wake-status")["status"] == "delivered"
        )
        self.assertFalse(self.in_exchange("wake-stop")["enabled"])
        restarted = self.in_exchange("wake", *self.flags)
        self.assertTrue(restarted["enabled"])
        self.assertEqual(restarted["pid"], report["pid"])
        with self.assertRaises(queue.Empty):
            self.posts.get(timeout=2)
        self.assertTrue(self.in_exchange("next-turn", "--key", "0" * 64)["waiting"])
        pending = self.in_exchange("next-turn", "--key", key)
        self.assertEqual(pending["key"], key)
        self.assertEqual(pending["job"]["wakeReason"], "mention")
        self.assertEqual(
            self.in_exchange(
                "reply",
                stdin=json.dumps({"key": key, "text": "Delivered in the correct room"}),
            ),
            {"queued": True},
        )
        self.eventually(
            lambda: any(
                event.get("text") == "Delivered in the correct room"
                for event in self.owner.api("/api/rooms/" + self.room)["events"]
            )
        )
        self.kill(process)
        self.eventually(lambda: not self.in_exchange("wake-status")["enabled"])

    def test_existing_room_exchange_can_enable_wake_without_pairing_again(self):
        seat = self.owner.action(self.room, "seat.add", {"name": "Old seat"})["seat"]
        code = self.owner.action(self.room, "seat.pair", {"seat": seat})["code"]
        _, report = self.pair(code)
        self.assertNotIn("wake", report)
        started = self.in_exchange("wake", *self.flags)
        self.assertTrue(started["enabled"])
        self.assertNotEqual(report["pid"], started["pid"])
        self.owner.action(self.room, "ai.wake", {"seat": seat})
        payload, _ = self.posts.get(timeout=12)
        self.assertEqual(payload["target"], {"room": self.room, "seat": seat})
        self.assertEqual(
            self.in_exchange("next-turn", "--key", payload["key"])["job"]["wakeReason"],
            "manual",
        )
        self.assertFalse(self.in_exchange("wake-stop")["enabled"])

    def test_post_pair_wake_start_failure_leaves_room_bridge_online(self):
        seat = self.owner.action(self.room, "seat.add", {"name": "Guest"})["seat"]
        code = self.owner.action(self.room, "seat.pair", {"seat": seat})["code"]
        preview = self.owner.api("/api/bridge/pair-info", {"code": code})
        identity = client.registry_identity(client.Server(self.origin), preview)
        state = self.root / "isolated home" / ".byoh-seats" / identity / "exchange.wake"
        state.parent.mkdir(parents=True)
        state.touch()
        process, report = self.pair(code, *self.flags)
        self.assertIsNone(process.poll())
        self.assertFalse(report["wake"]["enabled"])
        self.assertEqual(report["wake"]["status"], "failed")
        state.unlink()
        self.assertTrue(self.in_exchange("wake", *self.flags)["enabled"])

    def resume_bridge(self):
        process = subprocess.Popen(
            [
                *self.command,
                "resume",
                "--foreground",
                "--exchange",
                self.exchange,
            ],
            cwd=self.root,
            env=self.env,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            text=True,
            encoding="utf-8",
        )
        self.addCleanup(self.kill, process)
        process.stdin.close()
        lines = queue.Queue()
        threading.Thread(
            target=lambda: lines.put(process.stdout.readline()), daemon=True
        ).start()
        result = json.loads(lines.get(timeout=30))
        self.assertTrue(result.get("ok"), result)
        return process, result

    def test_kill_and_resume_recovers_webhook_with_single_reply_and_blocks_room_move(
        self,
    ):
        room_b = self.owner.api("/api/rooms", {"name": "Wake room B"})["id"]
        agent = self.owner.api("/api/agents", {"name": "ResumeGuest", "requestId": uid()})
        api = "/api/agents/" + agent["id"]
        seat = self.owner.api(api + "/room", {"room": self.room})["activeSeat"]
        code = self.owner.api(api + "/pair", {"requestId": uid()})["code"]
        process, report = self.pair(code, "--token-store", "secure", *self.flags)
        self.assertTrue(report["wake"]["enabled"])
        self.eventually(lambda: self.in_exchange("status")["status"] == "ready")

        # Mention arrives and webhook receives key1, then bridge is hard-killed before reply.
        self.owner.action(
            self.room, "chat.send", {"channel": "ic", "text": "Ping @ResumeGuest once."}
        )
        req1, idem1 = self.posts.get(timeout=12)
        key1 = req1["key"]
        self.assertEqual(idem1, key1)
        self.eventually(
            lambda: self.in_exchange("wake-status")["status"] == "delivered"
        )
        process.kill()
        process.wait(timeout=10)

        # Resume starts a new Worker with rotated exchange keys -> old key1 is dead, key2 is delivered.
        resumed_proc, resumed = self.resume_bridge()
        self.assertTrue(resumed["wake"]["enabled"])
        self.eventually(lambda: self.in_exchange("status")["status"] == "ready")
        self.assertTrue(self.in_exchange("next-turn", "--key", key1)["waiting"])
        req2, idem2 = self.posts.get(timeout=12)
        key2 = req2["key"]
        self.assertNotEqual(key2, key1)
        self.assertEqual(idem2, key2)
        self.assertEqual(req2["target"], {"room": self.room, "seat": seat})
        pending = self.in_exchange("next-turn", "--key", key2)
        self.assertEqual(pending["key"], key2)
        self.assertEqual(
            self.in_exchange(
                "reply",
                stdin=json.dumps({"key": key2, "text": "Recovered exactly once"}),
            ),
            {"queued": True},
        )
        self.eventually(
            lambda: any(
                event.get("text") == "Recovered exactly once"
                for event in self.owner.api("/api/rooms/" + self.room)["events"]
            )
        )
        self.assertEqual(
            sum(
                event.get("text") == "Recovered exactly once"
                for event in self.owner.api("/api/rooms/" + self.room)["events"]
            ),
            1,
        )

        # If the agent moves rooms while killed, resume must NOT re-deliver the stale mention.
        self.owner.action(
            self.room,
            "chat.send",
            {"channel": "ic", "text": "Second @ResumeGuest before move."},
        )
        req3, _ = self.posts.get(timeout=12)
        key3 = req3["key"]
        resumed_proc.kill()
        resumed_proc.wait(timeout=10)
        self.owner.api(api + "/room", {"room": room_b})
        moved_proc, moved = self.resume_bridge()
        self.assertTrue(moved["wake"]["enabled"])
        self.eventually(lambda: self.in_exchange("status")["status"] == "ready")
        self.assertTrue(self.in_exchange("next-turn", "--key", key3)["waiting"])
        with self.assertRaises(queue.Empty):
            self.posts.get(timeout=3)

        # If the device is disconnected/revoked while killed, resume must fail closed with no re-delivery.
        self.owner.action(
            room_b,
            "chat.send",
            {"channel": "ic", "text": "Third @ResumeGuest before revoke."},
        )
        self.posts.get(timeout=12)
        moved_proc.kill()
        moved_proc.wait(timeout=10)
        self.owner.api(api + "/disconnect", {})
        revoked = subprocess.run(
            [
                *self.command,
                "resume",
                "--foreground",
                "--exchange",
                self.exchange,
            ],
            cwd=self.root,
            env=self.env,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=20,
            check=False,
        )
        self.assertNotEqual(revoked.returncode, 0)
        with self.assertRaises(queue.Empty):
            self.posts.get(timeout=2)


if __name__ == "__main__":
    unittest.main()
