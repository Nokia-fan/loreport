"""P2-1 lock-free Worker + P2-2 in-process WakeHost consolidation tests."""

from __future__ import annotations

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

from bridge import client, device, dsh, portable, wake
from server import make_server
from storage import uid


class P2UnitTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.home = self.root / "home"
        self.home.mkdir()
        self.agent_root = self.home / ".byoh-agents" / ("b" * 64)
        self.exchange = self.agent_root / "exchange"
        self.exchange.mkdir(parents=True)

    def _make_worker(self, server=None):
        srv = server or client.Server("http://127.0.0.1:1")
        identity = {
            "agentId": "ag-1",
            "owner": "owner-1",
            "persona": "Harbor",
        }
        worker = portable.Worker(
            srv, identity, "at1_token", self.home, self.agent_root, None, None
        )
        worker.generation = 1
        worker.target = {
            "room": "room-1",
            "seat": "seat-1",
            "persona": "Harbor",
            "owner": "owner-1",
            "admin": "owner-1",
            "fresh": False,
            "generation": 1,
            "accessRevision": 0,
        }
        return worker

    def test_report_409_triggers_refresh_and_nudge_without_revoking(self):
        class FakeServer:
            base = "http://127.0.0.1:1"
            origin = ("http", "127.0.0.1", 1, "")
            identity = None
            lease = None

            def __init__(self):
                self.interrupted = 0
                self.reports = 0

            def agent_report(self, _token, _payload, *, timeout=3):
                self.reports += 1
                raise client.HTTPFailure(409)

            def interrupt_poll(self):
                self.interrupted += 1

        srv = FakeServer()
        worker = self._make_worker(srv)
        worker.needs_refresh = False
        worker.ready = True
        worker.recovery = "secure"
        with patch.object(device, "forget") as forget:
            device.report(worker)
            forget.assert_not_called()
        self.assertFalse(worker.revoked)
        self.assertEqual(worker.token, "at1_token")
        self.assertTrue(worker.needs_refresh)
        self.assertTrue(worker.wakeup.is_set())
        self.assertEqual(srv.interrupted, 1)
        self.assertIsNone(worker.last_report)

    def test_report_401_never_revokes_or_forgets(self):
        class FakeServer:
            base = "http://127.0.0.1:1"
            origin = ("http", "127.0.0.1", 1, "")
            identity = None
            lease = None

            def agent_report(self, _token, _payload, *, timeout=3):
                raise client.HTTPFailure(401)

        worker = self._make_worker(FakeServer())
        worker.recovery = "secure"
        worker.needs_refresh = False
        with patch.object(device, "forget") as forget:
            device.report(worker)
            forget.assert_not_called()
        self.assertFalse(worker.revoked)
        self.assertEqual(worker.token, "at1_token")

    def test_report_interval_is_19_seconds(self):
        self.assertEqual(device.REPORT_INTERVAL, 19)

    def test_wake_summary_uses_inproc_memory_and_detects_external_deepseek_qq(self):
        worker = self._make_worker()

        class StubWakeHost:
            def __init__(self, value):
                self.value = value

            def status(self):
                return self.value

        worker.wake_host = StubWakeHost(
            {
                "ok": True,
                "enabled": True,
                "status": "dispatching",
                "agent": "webhook",
                "pid": os.getpid(),
            }
        )
        with patch("bridge.wake.status", side_effect=AssertionError("disk touched")):
            summary = device.wake_summary(worker)
        self.assertEqual(
            summary,
            {
                "host": "webhook",
                "capability": "session",
                "verification": "detected",
                "state": "dispatching",
            },
        )

        # When wake_host is inactive, wake_summary falls back to wake.status and
        # detects external deepseek-qq listeners.
        worker.wake_host = StubWakeHost(None)
        wake_dir = wake.state_path(self.exchange)
        wake_dir.mkdir(parents=True, exist_ok=True)
        with client.directory_lock(wake_dir):
            client.atomic_json(
                wake_dir / "status.json",
                {
                    "run": "qq-link-1",
                    "config": "cfg",
                    "report": {
                        "enabled": True,
                        "status": "waiting",
                        "agent": "deepseek-qq",
                        "pid": 99999,
                    },
                },
            )
            with patch.object(wake, "locked", return_value=True):
                qq_summary = device.wake_summary(worker)
        self.assertEqual(
            qq_summary,
            {
                "host": "qq",
                "capability": "session",
                "verification": "detected",
                "state": "waiting",
            },
        )

    def test_control_wake_start_rolls_back_on_save_profile_error(self):
        worker = self._make_worker()
        worker.recovery = "secure"
        worker.wake_host = portable.WakeHost(worker)
        control = device.Control(worker)
        cfg = {"agent": "webhook", "url": "http://127.0.0.1:9999/wake"}
        with patch.object(
            device, "save_profile", side_effect=OSError("disk full")
        ):
            with self.assertRaisesRegex(ValueError, "无法保存唤醒设置"):
                control("wake-start", {"config": cfg})
        self.assertIsNone(worker.wake_config)
        self.assertIsNone(worker.wake_host.status())
        self.assertFalse(wake.status(self.exchange)["enabled"])

    def test_managed_model_switch_serializes_with_dispatch_and_secure_profile(self):
        worker = self._make_worker()
        worker.recovery = "secure"
        host = worker.wake_host = portable.WakeHost(worker)
        control = device.Control(worker)
        cfg = dict(agent="codex", model="first", provider="openai", home=str(self.home))
        with patch.object(worker, "schedule_report"):
            self.addCleanup(host.stop)
            control("wake-start", {"config": cfg})
            state = wake.running(self.exchange)
            args = dict(expected=state["config"], run=state["run"], model="second", needs_environment=False)
            listener = host._listener
            self.assertTrue(state["report"]["managed"])
            for status in ("dispatching", "queued", "retrying"):
                listener.publish(status)
                with self.assertRaisesRegex(client.BridgeError, "处理任务"):
                    control("wake-model", args)
            listener.publish("delivered")
            with patch.object(device, "save_profile", side_effect=OSError("disk full")):
                with self.assertRaisesRegex(client.BridgeError, "无法保存"):
                    control("wake-model", args)
            with patch.object(listener, "publish", side_effect=OSError("status unavailable")):
                with self.assertRaisesRegex(client.BridgeError, "已保留原监听"):
                    control("wake-model", args)
                self.assertEqual(client.load_json(self.agent_root / device.PROFILE)["metadata"]["wake"], cfg)
                with patch.object(device, "save_profile", side_effect=(None, OSError("disk full"))):
                    with self.assertRaisesRegex(client.BridgeError, "恢复配置未能回滚"):
                        control("wake-model", args)
            self.assertEqual(worker.wake_config, cfg)
            self.assertEqual(wake.status(self.exchange)["model"], "first")
            with self.assertRaisesRegex(client.BridgeError, "状态已变化"):
                control("wake-model", dict(args, run="stale"))
            report = control("wake-model", args)
            self.assertEqual(report["model"], "second")
            self.assertIs(host._listener, listener)
            self.assertEqual(wake.running(self.exchange)["run"], state["run"])
            self.assertEqual(listener.config, dict(cfg, model="second"))
            self.assertEqual(worker.wake_config, listener.config)
            stored = client.load_json(self.agent_root / device.PROFILE)["metadata"]
            self.assertEqual(stored["wake"], listener.config)
            self.assertNotIn("model", device.wake_summary(worker))
            with self.assertRaisesRegex(client.BridgeError, "状态已变化"):
                control("wake-model", dict(args, model="stale"))
            self.assertEqual(host.start(worker.wake_config)["model"], "second")
            host.stop()

    def test_managed_dsh_checks_worker_environment_and_retains_its_game_scope(self):
        worker = self._make_worker()
        host = worker.wake_host = portable.WakeHost(worker)
        control = device.Control(worker)
        cfg = dict(agent="dsh", node=str(self.root / "node"), entry=str(self.root / "bin.js"),
                   home=str(self.home), workspace=str(self.root), profile="acp",
                   session=None, model="fixture/first")
        reference = "BYOH_SYNTHETIC_ROUTE_API_KEY"
        providers = {"fixture": {"apiKeyEnv": reference}}
        overlay = [{"id": "llm-pi-ai", "config": {"providers": providers}}]
        with (patch.object(worker, "schedule_report"),
              patch.object(dsh, "listen", side_effect=lambda listener: listener.stop_event.wait(15)),
              patch.object(dsh, "settings", return_value=(overlay, {"provider": "fixture"}, None)),
              patch.dict(os.environ, {reference: ""})):
            self.addCleanup(host.stop)
            control("wake-start", {"config": cfg})
            state = wake.running(self.exchange)
            args = dict(expected=state["config"], run=state["run"], model="fixture/new", needs_environment=True)
            with self.assertRaisesRegex(client.BridgeError, "环境变量"):
                control("wake-model", args)
            self.assertEqual(worker.wake_config, cfg)
            os.environ[reference] = "synthetic-value"
            with self.assertRaisesRegex(client.BridgeError, "同一设备"):
                control("wake-model", dict(args, model="another/new"))
            result = control("wake-model", args)
            self.assertEqual(result["model"], "fixture/new")
            self.assertEqual(worker.wake_config, dict(cfg, model="fixture/new"))
            self.assertNotIn("synthetic-value", str(result))
            host.stop()

    def test_managed_model_switch_rejects_live_wake_work_hidden_by_waiting(self):
        for agent, status in (("codex", "retrying"), ("dsh", "dispatching"), ("dsh", "queued")):
            with self.subTest(agent=agent, status=status):
                worker = self._make_worker()
                host = worker.wake_host = portable.WakeHost(worker)
                control = device.Control(worker)
                config = (
                    dict(agent="codex", model="first", provider="openai", home=str(self.home))
                    if agent == "codex"
                    else dict(
                        agent="dsh", model="fixture/first", node=str(self.root / "node"),
                        entry=str(self.root / "bin.js"), workspace=str(self.root),
                        home=str(self.home), profile="acp", session=None,
                    )
                )
                model = "second" if agent == "codex" else "fixture/second"
                task = {
                    "key": "a" * 64,
                    "target": worker.status()["target"],
                    "job": {"id": "job-1", "seat": "seat-1", "expires": time.time() + 60},
                }

                def idle(listener):
                    listener.stop_event.wait(5)

                with (patch.object(worker, "schedule_report"),
                      patch.object(wake.Listener, "run", autospec=True, side_effect=idle),
                      patch.object(dsh, "listen", side_effect=idle)):
                    try:
                        control("wake-start", {"config": config})
                        listener = host._listener
                        listener.mark(task, status, 1, next_at=time.time() + 3)
                        listener.publish("waiting", reason="Could not verify the active turn.")
                        args = dict(expected=listener.signature, run=listener.run_id,
                                    model=model, needs_environment=False)
                        with self.assertRaisesRegex(client.BridgeError, "处理任务"):
                            control("wake-model", args)
                        self.assertEqual(worker.wake_config, config)
                        self.assertEqual(listener.config, config)

                        host.stop()
                        if status == "retrying":
                            # Old listeners recorded failed jobs without an expiry.
                            record = listener.records[task["key"]]
                            record["status"] = "failed"
                            del record["expires"]
                            client.atomic_json(listener.directory / "jobs.json", listener.records)
                        control("wake-start", {"config": config})
                        listener = host._listener
                        args.update(expected=listener.signature, run=listener.run_id)
                        self.assertEqual(listener.published["status"], "waiting")
                        self.assertEqual(listener.records[task["key"]]["status"], status)
                        with self.assertRaisesRegex(client.BridgeError, "处理任务"):
                            control("wake-model", args)
                        self.assertEqual(worker.wake_config, config)
                    finally:
                        host.stop()

    def test_managed_dsh_restart_only_retries_an_unsubmitted_active_dispatch(self):
        for status in ("dispatching", "queued"):
            with self.subTest(status=status):
                worker = self._make_worker()
                adapter = client.FileAdapter(self.root / ("room-" + status), strict_access=True)
                worker.route, worker.ready, worker.needs_refresh = (None, adapter), True, False
                worker.access_revision = adapter.access_revision = 0
                job = {"id": "job-1", "seat": "seat-1", "channel": "ic", "wakeReason": "mention",
                       "wakeBy": "human", "expires": time.time() + 60}
                context = {"snapshot": {"id": "room-1", "accessRevision": 0}}
                key = adapter.exchange_key(job)
                adapter.sync_active([job])
                client.atomic_json(adapter.root / (key + ".request.json"), {"job": job, "context": context})
                task = dict(key=key, target=worker.status()["target"], job=job, context=context)
                cfg = {"agent": "dsh", "model": "p/first"}
                path = self.root / status
                path.mkdir()
                exchange = portable.LocalExchange(worker)
                original = wake.Listener(exchange, cfg, path, on_publish=lambda _: None)
                if status == "queued":
                    task["job"] = dict(job, expires=time.time() - 1)
                    adapter.pending_replies[key] = (job, {"text": "queued"})
                    client.atomic_json(adapter.root / (key + ".response.json"), {"text": "queued"})
                original.mark(task, status, 1)
                stop = threading.Event()
                listener = wake.Listener(exchange, cfg, path, on_publish=lambda _: None, stop_event=stop)
                listener.retry_previous_failures()
                listener.publish("waiting")
                with (patch.object(worker, "verify_exchange", return_value=True),
                      patch.object(dsh, "_wait", side_effect=lambda *args, **kw: stop.set()),
                      patch.object(dsh, "play", return_value="published") as play):
                    dsh.listen(listener)
                if status == "dispatching":
                    play.assert_called_once()
                    self.assertEqual(listener.records[key]["attempts"], 2)
                    self.assertEqual(listener.records[key]["status"], "published")
                    self.assertFalse(listener.model_work_pending())
                else:
                    play.assert_not_called()
                    self.assertTrue(listener.model_work_pending())
                    adapter.receipts[key] = {"result": "published", "eventId": 33}
                    listener.reconcile_model_work()
                    self.assertFalse(listener.model_work_pending())

    def test_managed_model_switch_recovers_after_retry_withdrawal_or_expiry(self):
        worker = self._make_worker()
        host = worker.wake_host = portable.WakeHost(worker)
        control = device.Control(worker)
        config = dict(agent="codex", model="first", provider="openai", home=str(self.home))
        adapter = client.FileAdapter(self.root / "wake-room", strict_access=True)
        adapter.access_revision = 0
        job = {"id": "job-1", "seat": "seat-1", "channel": "ic", "wakeReason": "mention",
               "wakeBy": "human", "expires": time.time() + 60}
        context = {"snapshot": {"id": "room-1", "accessRevision": 0}}
        old_key = "a" * 64
        key = adapter.exchange_key(job)
        adapter.sync_active([job])
        client.atomic_json(adapter.root / (key + ".request.json"), {"job": job, "context": context})
        worker.route = (None, adapter)
        worker.ready = True
        worker.access_revision = 0
        worker.needs_refresh = False

        def idle(listener):
            listener.stop_event.wait(5)

        # Stop the listener before restoring the report callback; otherwise its
        # shutdown report can recreate the lock file during temporary cleanup.
        self.enterContext(patch.object(worker, "schedule_report"))
        self.addCleanup(host.stop)
        with (patch.object(worker, "verify_exchange", return_value=True),
              patch.object(wake.Listener, "run", autospec=True, side_effect=idle)):
            control("wake-start", {"config": config})
            listener = host._listener
            args = dict(expected=listener.signature, run=listener.run_id,
                        model="second", needs_environment=False)
            task = dict(key=old_key, target=worker.status()["target"], job=job, context=context)
            journal = listener.directory / "jobs.json"
            with patch.object(client, "atomic_json", wraps=client.atomic_json) as write:
                listener.fail(task, 1, "Invalid JSON")
            self.assertEqual(sum(call.args[0] == journal for call in write.call_args_list), 1)
            self.assertIn("hint", client.load_json(journal)[old_key])
            listener.reconcile_model_work()
            self.assertNotEqual(old_key, key)
            self.assertEqual(listener.records[old_key]["status"], "retrying")
            with self.assertRaisesRegex(client.BridgeError, "处理任务"):
                control("wake-model", args)

            # A fresh active manifest confirms the rotated job was withdrawn.
            adapter.sync_active([])
            listener.reconcile_model_work()
            self.assertEqual(listener.records[old_key]["status"], "cancelled")
            self.assertEqual(listener.published["status"], "waiting")

            # Uncertain authority cannot retire an unexpired job; expiry can.
            worker.ready = False
            task = dict(task, job=dict(job, expires=time.time() + 1))
            listener.fail(task, 1, "Synthetic inference failure")
            listener.reconcile_model_work()
            self.assertEqual(listener.records[old_key]["status"], "retrying")
            with patch.object(wake.time, "time", return_value=task["job"]["expires"] + 1):
                listener.reconcile_model_work()
            self.assertEqual(listener.records[old_key]["status"], "cancelled")
            self.assertEqual(listener.published["status"], "waiting")
            self.assertEqual(control("wake-model", args)["model"], "second")

    def test_local_exchange_wait_change_wakes_immediately_on_notify_and_stop(self):
        worker = self._make_worker()
        local = portable.LocalExchange(worker)
        self.assertTrue(local.native_wake)
        self.assertEqual(local.session, worker.wake_session)
        seq = local.current_seq()
        stop_ev = threading.Event()

        def bump_soon():
            time.sleep(0.05)
            local.notify()

        threading.Thread(target=bump_soon, daemon=True).start()
        t0 = time.monotonic()
        new_seq = local.wait_change(seq, 5.0, stop_event=stop_ev)
        self.assertGreater(new_seq, seq)
        self.assertLess(time.monotonic() - t0, 0.8)

        # Wakes promptly when stop_event is set + notify_state is called.
        seq2 = local.current_seq()

        def stop_soon():
            time.sleep(0.05)
            stop_ev.set()
            worker.notify_state()

        threading.Thread(target=stop_soon, daemon=True).start()
        t1 = time.monotonic()
        local.wait_change(seq2, 5.0, stop_event=stop_ev)
        self.assertLess(time.monotonic() - t1, 0.8)

    def test_old_server_ignoring_wait_triggers_sleep_fallback(self):
        class OldServer:
            base = "http://127.0.0.1:1"
            origin = ("http", "127.0.0.1", 1, "")
            identity = None
            lease = "lease-1"

            def state(self, since=None, *, wait=0, lease=None):
                return {
                    "cursor": since,
                    "view": {
                        "id": "room-1",
                        "accessRevision": 0,
                        "me": {"id": "seat-1", "admin": "owner-1"},
                        "events": [],
                        "eventsComplete": False,
                    },
                    "jobs": [],
                    "control": [],
                }

        worker = self._make_worker(OldServer())
        mem = client.Memory(self.root / "mem")
        mem.root.mkdir()
        mem.initialize(worker.target)
        client.atomic_json(mem.root / "sync.json", {"cursor": 5, "completed": []})
        adapter = client.FileAdapter(self.root / "room-ex", strict_access=True)
        adapter.access_revision = 0
        adapter.bind(mem.manifest())
        adapter.sync_active([])
        worker.route = (mem, adapter)
        worker.ready = True
        worker.access_revision = 0
        worker.needs_refresh = False

        outcome, delay = worker.step(allow_wait=True)
        self.assertEqual(outcome, "sleep_fallback")
        self.assertIsNotNone(delay)
        self.assertGreater(delay, 1.0)

    def test_old_server_ignoring_wait_with_pending_job_sleeps_and_wakes_on_reply(self):
        job = {"id": "job-think", "seat": "seat-1", "channel": "ic", "text": "hello"}

        class OldPendingServer:
            base = "http://127.0.0.1:1"
            origin = ("http", "127.0.0.1", 1, "")
            identity = None
            lease = "lease-1"

            def __init__(self, target):
                self._target = target
                self.waits = []
                self.jobs = [job]
                self.cursor = 5
                self.replies = []

            def agent_target(self, _token):
                return {
                    "agentId": "ag-1",
                    "owner": "owner-1",
                    "persona": "Harbor",
                    "generation": 1,
                    "target": dict(self._target),
                }

            def action(self, op, data, identifier, job_id=None, *, timeout=30):
                self.replies.append((op, data, identifier, job_id))
                return {"eventId": 42}

            def state(self, since=None, *, wait=0, lease=None):
                self.waits.append(wait)
                return {
                    "cursor": self.cursor,
                    "view": {
                        "id": "room-1",
                        "accessRevision": 0,
                        "me": {"id": "seat-1", "admin": "owner-1"},
                        "events": [],
                        "eventsComplete": False,
                    },
                    "jobs": list(self.jobs),
                    "control": [],
                }

        worker = self._make_worker()
        srv = OldPendingServer(worker.target)
        worker.server = srv
        mem = client.Memory(self.root / "mem-think")
        mem.root.mkdir()
        mem.initialize(worker.target)
        client.atomic_json(mem.root / "sync.json", {"cursor": 5, "completed": []})
        adapter = client.FileAdapter(self.root / "room-think", strict_access=True)
        adapter.access_revision = 0
        adapter.bind(mem.manifest())
        worker.route = (mem, adapter)
        worker.ready = False
        worker.access_revision = 0
        worker.needs_refresh = False

        # Initial step publishes the pending job (no .response.json yet).
        outcome, _ = worker.step(allow_wait=False)
        self.assertEqual(outcome, "ok")
        active = client.load_json(adapter.root / "active.json")["active"]
        self.assertEqual(len(active), 1)
        key = active[0]

        # While the model is thinking, an old server ignoring wait=20 returns the
        # same cursor + pending job immediately -> must pace via sleep_fallback.
        srv.waits.clear()
        for _ in range(5):
            outcome, delay = worker.step(allow_wait=True)
            self.assertEqual(outcome, "sleep_fallback")
            self.assertIsNotNone(delay)
            self.assertGreater(delay, 1.0)
        self.assertEqual(srv.waits, [portable.LONG_POLL_WAIT] * 5)

        # Adding a new job while the first is still thinking must NOT sleep_fallback.
        job2 = {"id": "job-second", "seat": "seat-1", "channel": "ic", "text": "next"}
        srv.jobs = [job, job2]
        outcome, delay = worker.step(allow_wait=True)
        self.assertEqual((outcome, delay), ("ok", None))
        # Once both jobs are published and unchanged, subsequent polls pace again.
        outcome, delay = worker.step(allow_wait=True)
        self.assertEqual(outcome, "sleep_fallback")
        self.assertGreater(delay, 1.0)

        # Calling reply -> nudge() wakes _wait_interruptible immediately (zero 2s lag)
        # and the next step submits the reply with wait=0.
        srv.jobs = [job]
        worker.step(allow_wait=False)
        outcome, delay = worker.step(allow_wait=True)
        self.assertEqual(outcome, "sleep_fallback")

        control = device.Control(worker)
        woke = threading.Event()

        def sleeper():
            portable._wait_interruptible(worker, control, delay)
            woke.set()

        t = threading.Thread(target=sleeper, daemon=True)
        t.start()
        time.sleep(0.05)
        t0 = time.monotonic()
        queued = worker.tool("reply", {"key": key, "text": "Done thinking!"})
        self.assertEqual(queued, {"queued": True})
        self.assertTrue(woke.wait(timeout=0.5))
        self.assertLess(time.monotonic() - t0, 0.5)
        t.join(timeout=1.0)

        srv.waits.clear()
        outcome, _ = worker.step(allow_wait=True)
        self.assertEqual(srv.waits, [0])
        self.assertEqual(outcome, "ok")
        self.assertEqual(len(srv.replies), 1)
        self.assertEqual(srv.replies[0][0], "bridge.reply")
        self.assertEqual(adapter.receipts[key], {"result": "published", "eventId": 42})

    def test_rejected_corrupt_and_stray_response_files_do_not_busy_spin(self):
        job = {"id": "job-1", "seat": "seat-1", "channel": "ic", "text": "hi"}

        class StubServer:
            base = "http://127.0.0.1:1"
            origin = ("http", "127.0.0.1", 1, "")
            identity = None
            lease = "lease-1"

            def __init__(self):
                self.waits = []
                self.jobs = [job]
                self.cursor = 5
                self.actions = 0

            def action(self, _op, _data, _identifier, _job=None, *, timeout=30):
                self.actions += 1
                raise client.HTTPFailure(409)

            def state(self, since=None, *, wait=0, lease=None):
                self.waits.append(wait)
                return {
                    "cursor": self.cursor,
                    "view": {
                        "id": "room-1",
                        "accessRevision": 0,
                        "me": {"id": "seat-1", "admin": "owner-1"},
                        "events": [],
                        "eventsComplete": False,
                    },
                    "jobs": list(self.jobs),
                    "control": [],
                }

        srv = StubServer()
        worker = self._make_worker(srv)
        mem = client.Memory(self.root / "mem-spin")
        mem.root.mkdir()
        mem.initialize(worker.target)
        client.atomic_json(mem.root / "sync.json", {"cursor": 5, "completed": []})
        adapter = client.FileAdapter(self.root / "room-spin", strict_access=True)
        adapter.access_revision = 0
        adapter.bind(mem.manifest())
        worker.route = (mem, adapter)
        worker.ready = True
        worker.access_revision = 0
        worker.needs_refresh = False

        # Publish the active job once so <key>.request.json exists.
        worker.step(allow_wait=False)
        active = client.load_json(adapter.root / "active.json")["active"]
        self.assertEqual(len(active), 1)
        key = active[0]

        # 1. Stray *.response.json (not in active.json) must not disable long-poll.
        (adapter.root / ("0" * 64 + ".response.json")).write_text(
            '{"text": "stray"}', encoding="utf-8"
        )
        self.assertFalse(portable._has_local_work(adapter))
        srv.waits.clear()
        worker.step(allow_wait=True)
        self.assertEqual(srv.waits, [portable.LONG_POLL_WAIT])

        # 2. Denials #1 and #2 pace via sleep_fallback; denial #3 marks rejected and resumes wait=20.
        (adapter.root / (key + ".response.json")).write_text(
            '{"text": "denied"}', encoding="utf-8"
        )
        for attempt in (1, 2):
            srv.waits.clear()
            outcome, delay = worker.step(allow_wait=True)
            self.assertEqual(srv.waits, [0], f"attempt {attempt}")
            self.assertEqual(outcome, "sleep_fallback", f"attempt {attempt}")
            self.assertGreater(delay, 1.0, f"attempt {attempt}")
        srv.waits.clear()
        outcome, _ = worker.step(allow_wait=True)
        self.assertEqual(outcome, "ok")
        self.assertEqual(adapter.receipts[key], {"result": "rejected"})
        self.assertEqual(srv.actions, 3)
        self.assertFalse(portable._has_local_work(adapter))
        srv.waits.clear()
        worker.step(allow_wait=True)
        self.assertEqual(srv.waits, [portable.LONG_POLL_WAIT])
        self.assertEqual(srv.actions, 3)

        # 3. Corrupt .response.json on an active non-rejected key must pace via sleep_fallback.
        adapter.receipts.pop(key, None)
        client.prune_job_cache(mem, [])
        (adapter.root / (key + ".response.json")).write_text(
            "{not valid json", encoding="utf-8"
        )
        self.assertTrue(portable._has_local_work(adapter))
        srv.waits.clear()
        outcome, delay = worker.step(allow_wait=True)
        self.assertEqual(srv.waits, [0])
        self.assertEqual(outcome, "sleep_fallback")
        self.assertGreater(delay, 1.0)

        # 4. Non-int cursor when already ready must pace via sleep_fallback rather than spin.
        (adapter.root / (key + ".response.json")).unlink()
        srv.jobs = []
        srv.cursor = None
        worker.step(allow_wait=False)  # clears active job & sets cursor=None
        srv.waits.clear()
        outcome, delay = worker.step(allow_wait=True)
        self.assertEqual(srv.waits, [0])
        self.assertEqual(outcome, "sleep_fallback")
        self.assertGreater(delay, 1.0)

    def test_step_arms_poll_before_clearing_wakeup(self):
        class RacingServer:
            base = "http://127.0.0.1:1"
            origin = ("http", "127.0.0.1", 1, "")
            identity = None
            lease = "lease-1"

            def __init__(self):
                self.events = []
                self.armed_seq = None
                self.interrupt_seq = 0

            def arm_poll(self):
                self.events.append("arm")
                self.armed_seq = self.interrupt_seq

            def interrupt_poll(self):
                self.events.append("interrupt")
                self.interrupt_seq += 1

            def state(self, since=None, *, wait=0, lease=None):
                self.events.append(("state", wait))
                # Simulate a foreign thread calling interrupt_poll() right after
                # Phase 1 released worker.lock and before PollPool acquired _poll_guard.
                self.interrupt_poll()
                if self.armed_seq is not None and self.interrupt_seq != self.armed_seq:
                    raise client.PollInterrupted("poll interrupted")
                raise AssertionError("expected PollInterrupted")

        srv = RacingServer()
        worker = self._make_worker(srv)
        mem = client.Memory(self.root / "mem-arm")
        mem.root.mkdir()
        mem.initialize(worker.target)
        client.atomic_json(mem.root / "sync.json", {"cursor": 5, "completed": []})
        adapter = client.FileAdapter(self.root / "room-arm", strict_access=True)
        adapter.access_revision = 0
        adapter.bind(mem.manifest())
        adapter.sync_active([])
        worker.route = (mem, adapter)
        worker.ready = True
        worker.access_revision = 0
        worker.needs_refresh = False

        outcome, delay = worker.step(allow_wait=True)
        self.assertEqual((outcome, delay), ("interrupted", None))
        self.assertEqual(
            srv.events, ["arm", ("state", portable.LONG_POLL_WAIT), "interrupt"]
        )
        self.assertTrue(worker.ready)

    def test_wake_receipt_distinguishes_pending_queued_receipts_and_cancelled(self):
        class ReceiptServer:
            base = "http://127.0.0.1:1"
            origin = ("http", "127.0.0.1", 1, "")
            identity = None
            lease = "lease-1"

            def __init__(self, target):
                self.target = dict(target)

            def agent_target(self, _token):
                return {
                    "agentId": "ag-1",
                    "owner": "owner-1",
                    "persona": "Harbor",
                    "generation": self.target["generation"],
                    "target": dict(self.target),
                }

        worker = self._make_worker()
        srv = ReceiptServer(worker.target)
        worker.server = srv
        mem = client.Memory(self.root / "mem-receipt")
        mem.root.mkdir()
        mem.initialize(worker.target)
        adapter = client.FileAdapter(self.root / "room-receipt", strict_access=True)
        adapter.access_revision = 0
        adapter.bind(mem.manifest())
        job = {"id": "job-rcpt", "seat": "seat-1", "channel": "ic", "text": "hi"}
        adapter.sync_active([job])
        key = adapter.exchange_key(job)
        client.atomic_json(adapter.root / (key + ".request.json"), {"job": job, "context": {}})
        worker.route = (mem, adapter)
        worker.ready = True
        worker.access_revision = 0
        worker.needs_refresh = False

        req = {
            "key": key,
            "target": worker.status()["target"],
            "session": worker.wake_session,
            "accessRevision": 0,
        }
        # 1. Active turn without .response.json, pending_replies, or receipts -> pending.
        self.assertEqual(worker.tool("wake_receipt", req), {"result": "pending"})

        # 2. Writing .response.json transitions receipt to queued.
        resp_path = adapter.root / (key + ".response.json")
        client.atomic_json(resp_path, {"text": "answer"})
        self.assertEqual(worker.tool("wake_receipt", req), {"result": "queued"})

        # 3. pending_replies also reports queued even without .response.json.
        resp_path.unlink()
        adapter.pending_replies[key] = ({"id": "job-rcpt", "step": 0}, {"job": "job-rcpt", "text": "answer"})
        self.assertEqual(worker.tool("wake_receipt", req), {"result": "queued"})

        # 4. Recorded terminal receipt takes precedence.
        adapter.receipts[key] = {"result": "published", "eventId": 77}
        self.assertEqual(
            worker.tool("wake_receipt", req), {"result": "published", "eventId": 77}
        )

        # 5. Unknown key not in active.json / pending_replies / receipts -> unknown.
        self.assertEqual(
            worker.tool("wake_receipt", dict(req, key="f" * 64)),
            {"result": "unknown"},
        )

        # 6. Access revision bump immediately cancels the old receipt query.
        adapter.receipts.clear()
        adapter.pending_replies.clear()
        srv.target["accessRevision"] = 1
        self.assertEqual(worker.tool("wake_receipt", req), {"result": "cancelled"})

    def test_local_exchange_wait_change_respects_timeout_under_lock_contention(self):
        worker = self._make_worker()
        local = portable.LocalExchange(worker)
        locked = threading.Event()
        release = threading.Event()

        def hold_lock():
            with worker.lock:
                locked.set()
                release.wait(timeout=2.0)

        holder = threading.Thread(target=hold_lock, daemon=True)
        holder.start()
        self.assertTrue(locked.wait(timeout=2.0))
        try:
            seq = local.current_seq()
            t0 = time.monotonic()
            local.wait_change(seq, 0.15)
            elapsed = time.monotonic() - t0
            self.assertLess(elapsed, 0.5)
        finally:
            release.set()
            holder.join(timeout=2.0)


class P2LiveConsolidationTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.home = self.root / "home"
        self.home.mkdir()
        self.env = dict(os.environ, HOME=str(self.home), USERPROFILE=str(self.home))

        service = make_server("127.0.0.1", 0, self.root / "site.sqlite3")
        self._serve(service)
        self.origin = f"http://127.0.0.1:{service.server_port}"
        self.owner = Player(self.origin)
        self.owner.api(
            "/api/register",
            {"name": "P2 tester", "password": "test-only-password"},
        )
        self.room_a = self.owner.api("/api/rooms", {"name": "Room Alpha"})["id"]
        self.room_b = self.owner.api("/api/rooms", {"name": "Room Beta"})["id"]

        self.posts = queue.Queue()
        self.webhook_delay = 0.0
        self.webhook_started = threading.Event()
        self.webhook_release = threading.Event()
        self.webhook_release.set()
        test_case = self

        class Webhook(BaseHTTPRequestHandler):
            def do_POST(self):
                length = int(self.headers.get("Content-Length", "0"))
                payload = json.loads(self.rfile.read(length))
                test_case.webhook_started.set()
                if test_case.webhook_delay > 0:
                    test_case.webhook_release.wait(test_case.webhook_delay)
                test_case.posts.put((payload, self.headers.get("Idempotency-Key")))
                self.send_response(204)
                self.end_headers()

            def log_message(self, *_args):
                pass

        endpoint = ThreadingHTTPServer(("127.0.0.1", 0), Webhook)
        self._serve(endpoint)
        self.webhook_url = f"http://127.0.0.1:{endpoint.server_port}/wake"
        self.alt_webhook_url = f"http://127.0.0.1:{endpoint.server_port}/other"
        self.wake_flags = ["--wake-agent", "webhook", "--wake-url", self.webhook_url]

        archive = self.root / "byoh-agent.pyz"
        archive.write_bytes(self.owner.api("/agent/byoh-agent.pyz"))
        self.python = getattr(sys, "_base_executable", None) or sys.executable
        self.command = [self.python, str(archive)]

    def _serve(self, service):
        thread = threading.Thread(target=service.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(service.server_close)
        self.addCleanup(thread.join, 5)
        self.addCleanup(service.shutdown)

    def _kill(self, proc):
        if proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=8)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait()
        if proc.stdin and not proc.stdin.closed:
            proc.stdin.close()
        if proc.stdout and not proc.stdout.closed:
            proc.stdout.close()

    def _read_json_line(self, proc, timeout=25):
        lines = queue.Queue()
        threading.Thread(
            target=lambda: lines.put(proc.stdout.readline()), daemon=True
        ).start()
        try:
            line = lines.get(timeout=timeout)
        except queue.Empty:
            self.fail("Timed out reading JSON line from worker")
        self.assertTrue(line, f"Worker exited with {proc.poll()}")
        return json.loads(line)

    def _cli(self, *args, check=True, stdin=None):
        result = subprocess.run(
            [*self.command, *args],
            cwd=self.root,
            env=self.env,
            input=stdin,
            capture_output=True,
            encoding="utf-8",
            errors="replace",
            timeout=30,
            check=False,
        )
        if check:
            self.assertEqual(result.returncode, 0, result.stderr)
            return json.loads(result.stdout)
        return result

    def _spawn_portable(self, name="Harbor", *, room=None, role=None, mode="memory", extra=()):
        agent = self.owner.api("/api/agents", {"name": name, "requestId": uid()})
        api = "/api/agents/" + agent["id"]
        room_id = room or self.room_a
        move_body = {"room": room_id}
        if role:
            move_body["role"] = role
        seat = self.owner.api(api + "/room", move_body)["activeSeat"]
        code = self.owner.api(api + "/pair", {"requestId": uid()})["code"]
        proc = subprocess.Popen(
            [
                *self.command,
                "--server",
                self.origin,
                "--worker",
                "--token-store",
                mode,
                *extra,
            ],
            cwd=self.root,
            env=self.env,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            text=True,
            encoding="utf-8",
        )
        self.addCleanup(self._kill, proc)
        proc.stdin.write(code + "\n")
        proc.stdin.close()
        report = self._read_json_line(proc)
        self.assertTrue(report.get("ok"), report)
        return agent, api, seat, proc, report

    def _eventually(self, probe, timeout=10.0, interval=0.05):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            val = probe()
            if val:
                return val
            time.sleep(interval)
        self.fail("Timed out waiting for condition")

    def test_single_process_wake_lifecycle_and_mismatch_rejection(self):
        _, _, seat, proc, report = self._spawn_portable(
            "Solo", extra=self.wake_flags
        )
        exchange = Path(report["exchange"])
        self.assertEqual(report["pid"], proc.pid)
        self.assertTrue(report["wake"]["enabled"])
        self.assertEqual(report["wake"]["pid"], report["pid"])

        # wake-status reflects the same single process PID.
        st = self._cli("wake-status", "--exchange", str(exchange))
        self.assertTrue(st["enabled"])
        self.assertEqual(st["pid"], report["pid"])

        # Idempotent wake call returns the same in-process PID.
        same = self._cli("wake", "--exchange", str(exchange), *self.wake_flags)
        self.assertEqual(same["pid"], report["pid"])

        # Different wake configuration is rejected while running.
        bad = self._cli(
            "wake",
            "--exchange",
            str(exchange),
            "--wake-agent",
            "webhook",
            "--wake-url",
            self.alt_webhook_url,
            check=False,
        )
        self.assertNotEqual(bad.returncode, 0)
        self.assertIn("different wake configuration", bad.stderr.lower())

        # Mention wakes promptly while bridge is parked in 20s long-poll.
        time.sleep(0.4)
        t0 = time.monotonic()
        self.owner.action(
            self.room_a, "chat.send", {"channel": "ic", "text": "Hello @Solo!"}
        )
        payload, idempotency = self.posts.get(timeout=3.0)
        self.assertLess(time.monotonic() - t0, 1.5)
        self.assertEqual(payload["target"], {"room": self.room_a, "seat": seat})
        self.assertEqual(idempotency, payload["key"])

        # wake-stop stops in-process wake without stopping the bridge.
        stopped = self._cli("wake-stop", "--exchange", str(exchange))
        self.assertFalse(stopped["enabled"])
        self.assertEqual(stopped["status"], "stopped")
        self.assertIsNone(proc.poll())
        self.assertEqual(portable.exchange_tool(exchange, "status", {})["status"], "ready")

        # Re-attaching wake starts it in-process again (same PID as worker!).
        reattached = self._cli("wake", "--exchange", str(exchange), *self.wake_flags)
        self.assertTrue(reattached["enabled"])
        self.assertEqual(reattached["pid"], report["pid"])

        # Stop cleanly via device-control.
        self._cli("stop", "--exchange", str(exchange))
        proc.wait(timeout=5)
        self.assertFalse(self._cli("wake-status", "--exchange", str(exchange))["enabled"])

    @unittest.skipUnless(sys.platform == "win32", "native Windows DPAPI integration")
    def test_resume_restores_inprocess_wake_in_single_process(self):
        _, _, _, proc, report = self._spawn_portable(
            "Restorable", mode="secure", extra=self.wake_flags
        )
        exchange = Path(report["exchange"])
        self.addCleanup(self._cli, "forget", "--exchange", str(exchange), check=False)
        self.assertEqual(report["pid"], report["wake"]["pid"])

        self._cli("stop", "--exchange", str(exchange))
        proc.wait(timeout=5)
        self.assertFalse(self._cli("wake-status", "--exchange", str(exchange))["enabled"])

        resumed = subprocess.Popen(
            [*self.command, "resume", "--foreground", "--exchange", str(exchange)],
            cwd=self.root,
            env=self.env,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            text=True,
            encoding="utf-8",
        )
        self.addCleanup(self._kill, resumed)
        resumed.stdin.close()
        resumed_report = self._read_json_line(resumed)
        self.assertTrue(resumed_report.get("ok"), resumed_report)
        self.assertEqual(resumed_report["pid"], resumed.pid)
        self.assertTrue(resumed_report["wake"]["enabled"])
        self.assertEqual(resumed_report["wake"]["pid"], resumed_report["pid"])

        st = self._cli("wake-status", "--exchange", str(exchange))
        self.assertTrue(st["enabled"])
        self.assertEqual(st["pid"], resumed_report["pid"])

        self._cli("stop", "--exchange", str(exchange))
        resumed.wait(timeout=5)
        self._cli("forget", "--exchange", str(exchange))

    def test_lock_free_responsiveness_during_20s_long_poll(self):
        _, api, seat, proc, report = self._spawn_portable("Swift")
        exchange = Path(report["exchange"])
        # Allow worker to enter parked 20s long-poll.
        time.sleep(0.5)

        # 1. status while parked in 20s long-poll: < 1s
        t0 = time.monotonic()
        st = portable.exchange_tool(exchange, "status", {})
        self.assertLess(time.monotonic() - t0, 1.0)
        self.assertEqual(st["status"], "ready")
        self.assertEqual(st["target"]["room"], self.room_a)

        # 2. next_turn(wait=10) + reply while parked in 20s long-poll: < 1s
        turn_box = queue.Queue()

        def wait_turn():
            turn_box.put(portable.exchange_tool(exchange, "next_turn", {"wait": 10}))

        waiter = threading.Thread(target=wait_turn, daemon=True)
        waiter.start()
        time.sleep(0.15)
        t_mention = time.monotonic()
        self.owner.action(
            self.room_a, "chat.send", {"channel": "ic", "text": "Ping @Swift"}
        )
        turn = turn_box.get(timeout=3.0)
        self.assertLess(time.monotonic() - t_mention, 1.0)
        self.assertEqual(turn["job"]["seat"], seat)

        # Reply while worker re-parked in 20s long-poll -> queued & published < 1s
        time.sleep(0.3)
        t_reply = time.monotonic()
        queued = portable.exchange_tool(
            exchange, "reply", {"key": turn["key"], "text": "Fast reply!"}
        )
        self.assertEqual(queued, {"queued": True})
        self._eventually(
            lambda: any(
                e.get("text") == "Fast reply!"
                for e in self.owner.api(f"/api/rooms/{self.room_a}")["events"]
            ),
            timeout=2.0,
        )
        self.assertLess(time.monotonic() - t_reply, 1.0)

        # 3. Room move while parked in 20s long-poll: < 1s
        time.sleep(0.4)
        t_move = time.monotonic()
        new_seat = self.owner.api(api + "/room", {"room": self.room_b})["activeSeat"]
        self._eventually(
            lambda: (
                (res := portable.exchange_tool(exchange, "status", {})).get("status")
                == "ready"
                and (res.get("target") or {}).get("room") == self.room_b
                and (res.get("target") or {}).get("seat") == new_seat
            ),
            timeout=2.5,
        )
        self.assertLess(time.monotonic() - t_move, 1.0)

        # 4. stop while parked in 20s long-poll: < 1s
        time.sleep(0.4)
        t_stop = time.monotonic()
        with patch.object(Path, "home", return_value=self.home):
            result = device.manage(exchange, "stop")
        proc.wait(timeout=3.0)
        self.assertLess(time.monotonic() - t_stop, 1.0)
        self.assertEqual(result["status"], "stopped")

    def test_revocation_exits_promptly_during_20s_long_poll(self):
        _, api, _, proc, _ = self._spawn_portable("Revoked")
        time.sleep(0.5)
        t0 = time.monotonic()
        self.owner.api(api + "/disconnect", {})
        proc.wait(timeout=3.0)
        self.assertLess(time.monotonic() - t0, 1.0)

    def test_access_revision_change_invalidates_inflight_and_queued_turn_promptly(self):
        # Slow webhook so the turn stays in-flight while accessRevision changes.
        self.webhook_delay = 4.0
        self.webhook_release.clear()
        self.addCleanup(self.webhook_release.set)

        _, _, seat, proc, report = self._spawn_portable(
            "Keeper", room=self.room_a, role="kp", extra=self.wake_flags
        )
        exchange = Path(report["exchange"])
        time.sleep(0.4)

        self.owner.action(self.room_a, "ai.wake", {"seat": seat})
        self.assertTrue(self.webhook_started.wait(timeout=3.0))
        old_turn = portable.exchange_tool(exchange, "next_turn", {})
        self.assertIn("key", old_turn)

        # Change role kp -> pl, bumping accessRevision while parked in 20s long-poll.
        t_change = time.monotonic()
        self.owner.action(
            self.room_a, "seat.update", {"seat": seat, "role": "pl"}
        )

        # Old key must be rejected promptly and worker must recover ready state < 1s.
        with self.assertRaisesRegex(ValueError, "turn not active"):
            portable.exchange_tool(
                exchange, "reply", {"key": old_turn["key"], "text": "stale kp"}
            )
        self._eventually(
            lambda: portable.exchange_tool(exchange, "status", {}).get("status")
            == "ready",
            timeout=2.5,
        )
        self.assertLess(time.monotonic() - t_change, 1.0)

        # Release slow webhook; wake listener must cancel/drop it rather than deliver.
        self.webhook_release.set()
        self._eventually(
            lambda: self._cli("wake-status", "--exchange", str(exchange))["status"]
            == "waiting",
            timeout=3.0,
        )
        self.assertIsNone(proc.poll())

    def _drain_posts(self):
        while True:
            try:
                self.posts.get_nowait()
            except queue.Empty:
                return

    def _spawn_resume(self, exchange):
        proc = subprocess.Popen(
            [*self.command, "resume", "--foreground", "--exchange", str(exchange)],
            cwd=self.root,
            env=self.env,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            text=True,
            encoding="utf-8",
        )
        self.addCleanup(self._kill, proc)
        proc.stdin.close()
        report = self._read_json_line(proc)
        self.assertTrue(report.get("ok"), report)
        return proc, report

    @unittest.skipUnless(sys.platform == "win32", "native Windows DPAPI integration")
    def test_kill_before_reply_and_resume_recovers_pending_mention_once(self):
        self._drain_posts()
        _, _, seat, proc, report = self._spawn_portable(
            "Phoenix", mode="secure", extra=self.wake_flags
        )
        exchange = Path(report["exchange"])
        self.addCleanup(self._cli, "forget", "--exchange", str(exchange), check=False)
        self.assertEqual(report["status"], "ready")
        self.assertTrue(report["wake"]["enabled"])

        # Send human @ mention and wait for webhook to receive key1 + record delivered.
        self.owner.action(
            self.room_a,
            "chat.send",
            {"channel": "ic", "text": "Hello @Phoenix please answer"},
        )
        payload1, idem1 = self.posts.get(timeout=5.0)
        key1 = payload1["key"]
        self.assertEqual(idem1, key1)
        self.assertEqual(payload1["target"], {"room": self.room_a, "seat": seat})
        jobs_file = wake.state_path(exchange) / "jobs.json"
        self._eventually(
            lambda: (client.load_json(jobs_file, {}).get(key1) or {}).get("status")
            == "delivered",
            timeout=5.0,
        )

        # Do NOT reply yet; hard-kill the bridge process and run resume.
        proc.kill()
        proc.wait(timeout=8)

        resumed, resumed_report = self._spawn_resume(exchange)
        self.assertEqual(resumed_report["status"], "ready")
        self.assertTrue(resumed_report["wake"]["enabled"])

        # Old key1 must now be invalid (next-turn --key key1 returns waiting).
        stale_turn = self._cli(
            "next-turn", "--exchange", str(exchange), "--key", key1
        )
        self.assertTrue(stale_turn.get("waiting"))
        self.assertNotIn("key", stale_turn)

        # Webhook must receive a fresh notification with a new key2 != key1.
        payload2, idem2 = self.posts.get(timeout=8.0)
        key2 = payload2["key"]
        self.assertNotEqual(key2, key1)
        self.assertEqual(idem2, key2)
        self.assertEqual(payload2["target"], {"room": self.room_a, "seat": seat})

        fresh_turn = self._cli(
            "next-turn", "--exchange", str(exchange), "--key", key2
        )
        self.assertEqual(fresh_turn.get("key"), key2)

        # Replying with key2 publishes exactly 1 event in the original channel.
        queued = self._cli(
            "reply",
            "--exchange",
            str(exchange),
            stdin=json.dumps({"key": key2, "text": "Recovered single answer"}),
        )
        self.assertEqual(queued, {"queued": True})
        self._eventually(
            lambda: any(
                e.get("text") == "Recovered single answer"
                for e in self.owner.api(f"/api/rooms/{self.room_a}")["events"]
            ),
            timeout=5.0,
        )
        time.sleep(0.4)
        seat_events = [
            e
            for e in self.owner.api(f"/api/rooms/{self.room_a}")["events"]
            if e.get("seat") == seat and e.get("channel") == "ic"
        ]
        self.assertEqual(len(seat_events), 1)
        self.assertEqual(seat_events[0]["text"], "Recovered single answer")
        self.assertTrue(self.posts.empty())

        self._cli("stop", "--exchange", str(exchange))
        resumed.wait(timeout=5)
        self._cli("forget", "--exchange", str(exchange))

    @unittest.skipUnless(sys.platform == "win32", "native Windows DPAPI integration")
    def test_kill_and_resume_no_stale_redelivery_after_room_move_or_revocation(self):
        # 1. Room moved before resume (and even moved back with bumped generation).
        self._drain_posts()
        _, api, _, proc, report = self._spawn_portable(
            "Nomad", mode="secure", extra=self.wake_flags
        )
        exchange = Path(report["exchange"])
        self.addCleanup(self._cli, "forget", "--exchange", str(exchange), check=False)
        initial_gen = report["target"]["generation"]

        self.owner.action(
            self.room_a, "chat.send", {"channel": "ic", "text": "Ping @Nomad"}
        )
        payload1, _ = self.posts.get(timeout=5.0)
        key1 = payload1["key"]
        jobs_file = wake.state_path(exchange) / "jobs.json"
        self._eventually(
            lambda: (client.load_json(jobs_file, {}).get(key1) or {}).get("status")
            == "delivered",
            timeout=5.0,
        )
        proc.kill()
        proc.wait(timeout=8)

        # Move agent to room_b before resume.
        self.owner.api(api + "/room", {"room": self.room_b})
        resumed, resumed_report = self._spawn_resume(exchange)
        self.assertEqual(resumed_report["status"], "ready")
        self.assertEqual(resumed_report["target"]["room"], self.room_b)
        self.assertTrue(
            self._cli("next-turn", "--exchange", str(exchange), "--key", key1).get(
                "waiting"
            )
        )
        time.sleep(0.8)
        self.assertTrue(self.posts.empty())

        # Moving back to room_a increments generation -> scope changed -> still no re-delivery.
        self.owner.api(api + "/room", {"room": self.room_a})
        self._eventually(
            lambda: (
                (st := portable.exchange_tool(exchange, "status", {})).get("status")
                == "ready"
                and (st.get("target") or {}).get("room") == self.room_a
                and (st.get("target") or {}).get("generation", -1) > initial_gen
            ),
            timeout=5.0,
        )
        time.sleep(0.8)
        self.assertTrue(self.posts.empty())

        self._cli("stop", "--exchange", str(exchange))
        resumed.wait(timeout=5)
        self._cli("forget", "--exchange", str(exchange))

        # 2. Device disconnected/revoked BEFORE resume -> resume fails & no re-delivery.
        self._drain_posts()
        _, api2, _, proc2, report2 = self._spawn_portable(
            "RevokedBefore", mode="secure", extra=self.wake_flags
        )
        exchange2 = Path(report2["exchange"])
        self.addCleanup(self._cli, "forget", "--exchange", str(exchange2), check=False)

        self.owner.action(
            self.room_a, "chat.send", {"channel": "ic", "text": "Ping @RevokedBefore"}
        )
        payload_b, _ = self.posts.get(timeout=5.0)
        key_b = payload_b["key"]
        jobs_file2 = wake.state_path(exchange2) / "jobs.json"
        self._eventually(
            lambda: (client.load_json(jobs_file2, {}).get(key_b) or {}).get("status")
            == "delivered",
            timeout=5.0,
        )
        proc2.kill()
        proc2.wait(timeout=8)

        self.owner.api(api2 + "/disconnect", {})
        failed_resume = self._cli(
            "resume", "--foreground", "--exchange", str(exchange2), check=False
        )
        self.assertNotEqual(failed_resume.returncode, 0)
        self.assertFalse((exchange2.parent / device.PROFILE).exists())
        time.sleep(0.5)
        self.assertTrue(self.posts.empty())

        # 3. Device disconnected/revoked AFTER resume -> exits promptly, key2 cannot publish.
        self._drain_posts()
        _, api3, seat3, proc3, report3 = self._spawn_portable(
            "RevokedAfter", mode="secure", extra=self.wake_flags
        )
        exchange3 = Path(report3["exchange"])
        self.addCleanup(self._cli, "forget", "--exchange", str(exchange3), check=False)

        self.owner.action(
            self.room_a, "chat.send", {"channel": "ic", "text": "Ping @RevokedAfter"}
        )
        payload_c, _ = self.posts.get(timeout=5.0)
        key_c1 = payload_c["key"]
        jobs_file3 = wake.state_path(exchange3) / "jobs.json"
        self._eventually(
            lambda: (client.load_json(jobs_file3, {}).get(key_c1) or {}).get("status")
            == "delivered",
            timeout=5.0,
        )
        proc3.kill()
        proc3.wait(timeout=8)

        resumed3, resumed_report3 = self._spawn_resume(exchange3)
        self.assertEqual(resumed_report3["status"], "ready")
        payload_c2, _ = self.posts.get(timeout=8.0)
        key_c2 = payload_c2["key"]
        self.assertNotEqual(key_c2, key_c1)

        self.owner.api(api3 + "/disconnect", {})
        resumed3.wait(timeout=8)
        self.assertFalse((exchange3.parent / device.PROFILE).exists())
        bad_reply = self._cli(
            "reply",
            "--exchange",
            str(exchange3),
            stdin=json.dumps({"key": key_c2, "text": "Must not publish"}),
            check=False,
        )
        self.assertNotEqual(bad_reply.returncode, 0)
        seat3_events = [
            e
            for e in self.owner.api(f"/api/rooms/{self.room_a}")["events"]
            if e.get("seat") == seat3
        ]
        self.assertEqual(seat3_events, [])
        self.assertNotEqual(
            self._cli(
                "resume", "--foreground", "--exchange", str(exchange3), check=False
            ).returncode,
            0,
        )
        self.assertTrue(self.posts.empty())


if __name__ == "__main__":
    unittest.main()
