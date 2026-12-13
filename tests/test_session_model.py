"""Capture the invoking model at setup, without attaching the source conversation."""

import argparse
import contextlib
import io
import json
import os
from pathlib import Path
import queue
import sqlite3
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import Mock, patch

from bridge import agent_setup, client, device, dsh, wake, wake_transports as transport


THREAD = "12345678-1234-1234-1234-123456789abc"
OTHER = "12345678-1234-1234-1234-123456789def"


class SessionModelTests(unittest.TestCase):
    def setUp(self):
        self.home = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.enterContext(patch.dict(os.environ, {
            "CODEX_HOME": str(self.home), "CODEX_SQLITE_HOME": "",
            "CODEX_THREAD_ID": THREAD, "CODEX_SESSION_ID": "",
            "DSH_HOME": str(self.home), "DSH_SHELL": "", "DSH_SESSION_ID": "",
        }))
        self.enterContext(patch.object(transport, "_find_codex", return_value=sys.executable))
        self.run_cli = self.enterContext(patch.object(transport, "_run_process", return_value=(0, b"", b"")))
        self.config = self.home / "config.toml"
        self.config.write_text('model = "global"\n', encoding="utf-8")

    def database(self, directory=None, model="conversation", provider="openai"):
        path = (directory or self.home) / "state_5.sqlite"
        with contextlib.closing(sqlite3.connect(path)) as db, db:
            db.execute("CREATE TABLE threads(id TEXT PRIMARY KEY, model, model_provider, private_note)")
            db.executemany("INSERT INTO threads VALUES(?,?,?,?)", [
                (THREAD, model, provider, "private installation note"),
                (OTHER, "more-recent", "openai", "unrelated conversation"),
            ])
        return path

    def select(self, host, *extra):
        parser = argparse.ArgumentParser()
        agent_setup.add_wake_args(parser)
        args = parser.parse_args(["--wake-agent", host, *extra])
        return agent_setup.get_wake_config(args)

    def doctor(self, *flags, expected=0):
        with patch.object(agent_setup, "emit") as emit:
            code = agent_setup.main(["doctor", "--server", "http://127.0.0.1:1", *flags])
        self.assertEqual(code, expected)
        report = emit.call_args.args[0]
        for value in (THREAD, OTHER, "private installation note", "unrelated conversation"):
            self.assertNotIn(value, json.dumps(report))
        return report

    def test_current_thread_not_newest_or_global_is_pinned_before_detach(self):
        path = self.database()
        before = path.read_bytes()
        report = self.doctor("--wake-agent", "codex")
        self.assertEqual((report["model"], report["modelSource"], report["provider"]),
                         ("conversation", "session", "openai"))
        self.assertFalse(report["coldVerified"])
        config = self.select("codex")
        self.assertEqual(path.read_bytes(), before)
        os.environ["CODEX_THREAD_ID"] = OTHER
        self.config.write_text('model = "changed"\nmodel_provider = "different"\n', encoding="utf-8")
        self.assertEqual(transport._codex_route(config), (None, "conversation"))
        self.assertEqual(self.select("codex")["model"], "more-recent")
        self.assertNotIn("CODEX_THREAD_ID", transport._child_env())
        self.assertNotIn(THREAD, json.dumps(config))
        device.validate_wake(config)
        self.assertEqual(agent_setup.attach_wake({"wake": {}}, config)["wakeModel"], "conversation")
        with patch.object(agent_setup, "launch_worker", return_value={}) as launch:
            agent_setup.launch(Mock(base="http://127.0.0.1:1"), "fixture", None, None, config)
        cmd, payload = launch.call_args.args[:2]
        self.assertIn("--wake-config-stdin", cmd)
        self.assertEqual(json.loads(payload.splitlines()[1]), config)
        self.assertNotIn("conversation", str(cmd))

    def test_configured_sqlite_home_beats_environment_and_preserves_provider(self):
        directory = self.home / "模型 #1"
        directory.mkdir()
        os.environ.update(CODEX_SQLITE_HOME=str(self.home / "unused"),
                          CODEX_THREAD_ID="", CODEX_SESSION_ID=THREAD)
        self.config.write_text(
            f'sqlite_home = "{directory.as_posix()}"\nmodel = "global"\n'
            '[model_providers.local]\nname = "Local"\nbase_url = "http://127.0.0.1:1/v1"\n',
            encoding="utf-8",
        )
        self.database(directory, model="org/session-1", provider="local")
        report = self.doctor("--wake-agent", "codex")
        self.assertEqual((report["model"], report["provider"]), ("org/session-1", "local"))
        config = self.select("codex")
        self.run_cli.assert_not_called()
        override = self.select("codex", "--wake-model", "other")
        self.assertEqual((override["model"], override["provider"]), ("other", "local"))
        with patch.dict(os.environ, CODEX_HOME=str(self.home / "other profile")):
            self.assertEqual(transport._codex_route(config)[0]["id"], "local")
        self.config.write_text('model = "unrelated"\n', encoding="utf-8")
        with self.assertRaisesRegex(transport.WakeTransportError, "提供方"):
            transport._codex_route(config)
        os.environ["CODEX_SQLITE_HOME"] = str(directory)
        self.assertEqual(transport.codex_session_model()["model"], "org/session-1")

    def test_explicit_model_wins_and_outside_a_session_default_is_unchanged(self):
        self.database()
        result = self.doctor("--wake-agent", "codex", "--wake-model", "explicit-version")
        self.assertEqual((result["modelSource"], result["model"]), ("explicit", "explicit-version"))
        with patch.object(transport, "codex_session_model", side_effect=AssertionError):
            self.assertIsNone(agent_setup.get_wake_config(self.no_host()))
            self.assertNotIn("model", self.select("webhook", "--wake-url", "http://127.0.0.1:8171/wake"))
        os.environ["CODEX_THREAD_ID"] = ""
        result = self.doctor("--wake-agent", "codex")
        self.assertEqual((result["model"], result["modelSource"]), ("global", "config"))
        self.config.write_text("", encoding="utf-8")
        result = self.doctor("--wake-agent", "codex")
        self.assertEqual((result["model"], result["modelSource"]), (None, "cli_default"))

    def test_paste_in_stripped_environment_needs_both_model_and_provider(self):
        flags = ("--wake-agent", "codex", "--from-current-session")
        os.environ["CODEX_THREAD_ID"] = ""
        for extra in ((), ("--wake-model", "verified"), ("--codex-provider", "openai")):
            self.assertIn("--codex-provider", self.doctor(*flags, *extra, expected=1)["error"])
        self.run_cli.assert_not_called()
        result = self.doctor(*flags, "--wake-model", "verified", "--codex-provider", "openai")
        self.assertEqual((result["model"], result["provider"]), ("verified", "openai"))
        self.assertEqual(result["modelSource"], "explicit")
        self.assertIn("仅适用", self.doctor("--host", "other", "--from-current-session", expected=1)["error"])

    @staticmethod
    def no_host():
        parser = argparse.ArgumentParser()
        agent_setup.add_wake_args(parser)
        return parser.parse_args([])

    def test_unknown_thread_and_unavailable_metadata_do_not_silently_switch(self):
        for value in (THREAD, "../wrong", "not-a-thread"):
            os.environ["CODEX_THREAD_ID"] = value
            failure = self.doctor("--wake-agent", "codex", expected=1)
            self.assertIn("--wake-model", failure["error"])
        os.environ["CODEX_THREAD_ID"] = THREAD
        self.assertFalse(list(self.home.glob("*.sqlite")))
        self.database(model="bad model")
        self.assertIsNone(transport.codex_session_model())
        (self.home / "state_12.sqlite").write_bytes(b"invalid")
        self.assertIsNone(transport.codex_session_model())
        self.run_cli.assert_not_called()
        for invalid in ({"provider": "openai"}, {"model": "v", "provider": "wrong.id"}):
            with self.assertRaises(client.BridgeError):
                device.validate_wake(dict(agent="codex", **invalid))

    def setup_dsh(self):
        entry = self.home / "bin.js"
        entry.touch()
        os.environ.update(DSH_SHELL="1", DSH_SESSION_ID=THREAD, DSH_PROFILE="acp", DSH_BIN=str(entry))
        self.enterContext(patch.object(dsh.shutil, "which", return_value=sys.executable))
        self.path = self.home / "storages" / "session_projcache" / "sessions" / (THREAD + ".json")
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.selection = {"pending": {"provider": "first", "model": "org/selected"},
                          "lastUsed": {"provider": "second", "model": "previous"}}
        self.rows = {"modelSelection": {"ver": 3, "seq": 12, "val": self.selection},
                     "turnBoundary": {"ver": 2, "seq": 12, "val": {"openTurnStartSeq": 8}},
                     "title": {"seq": 12, "val": "private installation note"}}
        self.checkpoint = {"version": 7, "record": {"rows": self.rows}}
        client.atomic_json(self.path, self.checkpoint)

    def test_dsh_alias_resolves_only_the_trusted_home(self):
        self.setup_dsh()
        parent = Path(self.enterContext(tempfile.TemporaryDirectory()))
        alias = parent / "home-alias"
        if os.name == "nt":
            import _winapi
            _winapi.CreateJunction(str(self.home), str(alias))
            self.addCleanup(alias.rmdir)
        else:
            alias.symlink_to(self.home, target_is_directory=True)
        with patch.dict(os.environ, DSH_HOME=str(alias)):
            self.assertEqual(self.select("dsh", "--from-current-session")["model"], "first/org/selected")
            self.assertIsNone(dsh.session_model(parent))
            # A linked subdirectory is outside the explicitly trusted root.
            cache = self.home / "storages"
            outside = self.home / "saved-storage"
            cache.rename(outside)
            if os.name == "nt":
                _winapi.CreateJunction(str(outside), str(cache))
                self.addCleanup(cache.rmdir)
            else:
                cache.symlink_to(outside, target_is_directory=True)
            self.assertIsNone(dsh.session_model(alias))

    def test_dsh_home_tilde_and_node_alias_use_the_same_route(self):
        self.setup_dsh()
        other = self.home / "profiles" / "web"
        other.mkdir(parents=True)
        (other / "cordis.patch.yml").touch()
        node = self.home / ("node.exe" if os.name == "nt" else "node")
        node.touch()
        with patch.dict(os.environ, HOME=str(self.home.parent), USERPROFILE=str(self.home.parent),
                        DSH_HOME="~/" + self.home.name,
                        DSH_NODE_EXECUTABLE=str(other / ".." / ".." / node.name)):
            config = self.select("dsh", "--from-current-session")
            self.assertEqual(config["profile"], "acp")
            self.assertEqual(config["node"], str(node))
            with patch.dict(os.environ, DSH_NODE_EXECUTABLE="", DSH_HOME=str(self.home)):
                with patch.object(dsh.shutil, "which", return_value=str(other / ".." / ".." / node.name)):
                    self.assertEqual(self.select("dsh"), config)

    def test_dsh_context_suffix_in_session_cli_and_acp_catalog(self):
        self.setup_dsh()
        selected = "kimi/k3[1m]"
        self.selection["pending"]["model"] = selected
        client.atomic_json(self.path, self.checkpoint)
        config = self.select("dsh", "--from-current-session")
        self.assertEqual(config["model"], "first/" + selected)
        self.assertEqual(self.select("dsh", "--wake-model", config["model"]), config)
        value = json.dumps(["first", selected])
        options = {"category": "model", "currentValue": value, "options": [{"value": value}]}
        self.assertEqual(dsh.model_options({"configOptions": [options]})[0], config["model"])
        options["currentValue"] = json.dumps(["first/kimi", "k3[1m]"])
        with self.assertRaises(dsh.Error):
            dsh.model_options({"configOptions": [options]})
        for bad in ("first/k3[1m", "first/k3[?]", "first/../path", "first/bad model", "first/k3[*]"):
            with self.subTest(bad=bad), self.assertRaises(dsh.Error):
                self.select("dsh", "--wake-model", bad)

    def test_dsh_waits_for_live_turn_after_empty_stale_or_recent_finished_turn(self):
        self.setup_dsh()
        for mode in ("new", "stale", "finished", "partial", "incomplete-json"):
            with self.subTest(mode=mode):
                prior = json.loads(json.dumps(self.checkpoint))
                row = prior["record"]["rows"]
                row["turnBoundary"]["val"]["openTurnStartSeq"] = None
                row["modelSelection"]["val"]["pending"] = None
                if mode == "new":
                    row["modelSelection"]["seq"] = -1
                if mode == "partial":
                    row.clear()
                client.atomic_json(self.path, prior)
                if mode == "incomplete-json":
                    self.path.write_text("{", encoding="utf-8")
                if mode == "stale":
                    os.utime(self.path, (1, 1))
                with patch.object(dsh.time, "sleep", side_effect=lambda _: client.atomic_json(
                    self.path, self.checkpoint
                )) as flush:
                    self.assertEqual(self.select("dsh")["model"], "first/org/selected")
                flush.assert_called_once()
        self.rows["turnBoundary"]["val"]["openTurnStartSeq"] = None
        client.atomic_json(self.path, self.checkpoint)
        with patch.object(dsh.time, "monotonic", side_effect=[0, 7]):
            with self.assertRaisesRegex(client.BridgeError, "无法确认"):
                self.select("dsh", "--from-current-session")

    def test_dsh_cache_uses_current_choice_not_source_session_or_codex(self):
        self.setup_dsh()
        self.database()
        with (patch.object(transport, "_executables", return_value=[Path(sys.executable)]),
              patch.object(agent_setup, "emit") as emit):
            agent_setup.local_info("detect", [])
        result = emit.call_args.args[0]
        self.assertEqual(result["sessionModels"]["dsh"], {
            "model": "org/selected", "provider": "first", "source": "session_cache",
        })
        self.assertEqual(result["sessionModels"]["codex"]["model"], "conversation")
        self.assertNotIn("private installation note", str(result))
        self.assertNotIn(THREAD, str(result))
        config = self.select("dsh")
        self.assertEqual(config["model"], "first/org/selected")
        self.assertIsNone(config["session"])
        self.assertNotIn(THREAD, str(config))
        device.validate_wake(config)
        with patch.object(agent_setup, "launch_worker", return_value={"ok": True}) as launch:
            result = self.doctor("--wake-agent", "dsh")
        self.assertEqual(result["modelSource"], "session_cache")
        command, payload = launch.call_args.args[:2]
        self.assertIn("--wake-config-stdin", command)
        self.assertEqual(json.loads(payload), config)
        self.assertNotIn(THREAD, payload + str(command))
        self.selection["pending"] = None
        client.atomic_json(self.path, self.checkpoint)
        self.assertEqual(self.select("dsh")["model"], "second/previous")
        self.assertEqual(self.select("dsh", "--wake-model", "third/chosen")["model"], "third/chosen")
        self.assertIsNone(self.select("dsh", "--dsh-session", "existing-public")["model"])
        self.assertNotIn("DSH_SESSION_ID", dsh.environment())

    def test_dsh_embedded_shell_prefers_its_own_install_and_profile_over_path(self):
        self.setup_dsh()
        package = self.home / "node_modules" / "@deepseek-ai" / "dsh"
        entry = package / "lib" / "bin.js"
        entry.parent.mkdir(parents=True)
        entry.touch()
        runtime = self.home / ("node.exe" if os.name == "nt" else "node")
        runtime.touch()
        web = self.home / "profiles" / "web" / "cordis.patch.yml"
        web.parent.mkdir(parents=True)
        web.touch()
        os.environ.update(DSH_BIN="", DSH_INSTALL_DIR=str(package), DSH_NODE_EXECUTABLE=str(runtime))
        with patch.object(dsh.shutil, "which", side_effect=AssertionError):
            config = self.select("dsh", "--from-current-session")
        self.assertEqual((config["entry"], config["node"], config["profile"]),
                         (str(entry), str(runtime), "acp"))
        explicit = self.select("dsh", "--dsh-bin", str(self.home / "bin.js"), "--dsh-profile", "web")
        self.assertEqual((explicit["entry"], explicit["profile"]), (str(self.home / "bin.js"), "web"))

    def test_existing_wake_reuses_same_model_without_probe_and_checks_before_switch(self):
        self.setup_dsh()
        (self.home / agent_setup.portable.ROUTE).touch()
        config = self.select("dsh")
        status = {"model": config["model"], "managed": True, "status": "waiting", "agent": "dsh"}
        state = {"config": client.archive_hash(config), "run": "job", "report": status}
        flags = ["--exchange", str(self.home), "--wake-agent", "dsh", "--from-current-session"]
        with (patch.object(wake, "running", return_value=state),
              patch.object(agent_setup.portable, "ipc_connection", return_value={"ok": True}) as ipc,
              patch.object(dsh, "preflight", return_value={}) as probe,
              patch.object(agent_setup, "emit")):
            self.assertEqual(agent_setup.wake_command("wake", flags), 0)
            probe.assert_not_called()
            ipc.assert_not_called()
            for value in ("second/model", "first/next"):
                status["status"] = "dispatching" if value.startswith("first/") else "waiting"
                with self.assertRaises(client.BridgeError):
                    agent_setup.wake_command("wake", [*flags, "--wake-model", value])
            probe.assert_not_called()
            ipc.assert_not_called()
            for terminal in ("discarded", "rejected", "cancelled", "unknown", "waiting"):
                status["status"] = terminal
                wake.check_model_change(dict(config, model="first/next"), state["config"], status)
            self.assertEqual(agent_setup.wake_command("wake", [*flags, "--wake-model", "first/next"]), 0)
            probe.assert_called_once_with(dict(config, model="first/next"), wake.state_path(self.home))
            self.assertEqual(ipc.call_args.args[1:], ("wake-model", {
                "model": "first/next", "expected": state["config"], "run": "job",
                "needs_environment": False,
            }))
            self.assertNotIn(THREAD, str(ipc.call_args))

    def test_dsh_pair_uses_only_its_own_live_doctor_even_when_cache_expires(self):
        self.setup_dsh()
        flags = ["--server", "http://127.0.0.1:1", "--wake-agent", "dsh", "--from-current-session"]
        stage = []

        def fake_listen(folder, *_args, **_kwargs):
            stage.append(folder)
            return contextlib.nullcontext()

        with (
            patch.object(Path, "home", return_value=self.home),
            patch.object(agent_setup.signal, "signal"),
            patch.object(dsh, "settings", return_value={}),
            patch.object(dsh, "preflight", return_value={"model": "first/org/selected"}) as probe,
            patch.object(agent_setup.portable, "listen", side_effect=fake_listen),
            patch.object(agent_setup.queue.Queue, "get", side_effect=agent_setup.queue.Empty),
            patch.object(agent_setup, "emit"),
            patch.object(agent_setup.portable, "ipc_connection", return_value={"ok": True}) as activate,
            patch.object(agent_setup, "read_code", return_value="a1_" + "x" * 43) as read,
        ):
            pinned = self.select("dsh")
            self.path.write_text("expired", encoding="utf-8")
            with patch.object(sys, "stdin", io.StringIO(json.dumps(pinned) + "\n")):
                self.assertEqual(agent_setup.main(["_doctor", *flags, "--wake-config-stdin"]), 0)
            probe.assert_called_once_with(pinned)
            self.assertEqual(len(stage), 1)
            self.assertNotIn(THREAD, str(stage[0]))
            (stage[0] / agent_setup.portable.ROUTE).touch()
            with (patch.dict(os.environ, DSH_SESSION_ID=OTHER),
                  contextlib.redirect_stderr(io.StringIO())):
                self.assertEqual(agent_setup.main(flags), 1)
                read.assert_not_called()
            self.assertEqual(agent_setup.main(flags), 0)
            self.assertEqual(activate.call_args.args[:2], (stage[0], "activate"))
            read.assert_called_once()

    @contextlib.contextmanager
    def live_doctor(self):
        self.setup_dsh()
        flags = ["--server", "http://127.0.0.1:1", "--wake-agent", "dsh", "--from-current-session"]
        reports, workers, paired = queue.Queue(), [], []

        def start():
            thread = threading.Thread(
                target=agent_setup.main, args=(["doctor", "--foreground", *flags],), daemon=True
            )
            thread.start()
            workers.append(thread)
            return reports.get(timeout=5)

        def bridge(_server, _code, _memory, _persona, ready, config, **_kwargs):
            paired.append(config["model"])
            ready({"ok": True})
            return 0

        def probe(config):
            return {"model": config["model"], "verification": "probed"}

        with (
            patch.object(Path, "home", return_value=self.home),
            patch.object(agent_setup.signal, "signal"),
            patch.object(dsh, "settings", return_value={}),
            patch.object(dsh, "preflight", side_effect=probe),
            patch.object(agent_setup, "emit", side_effect=reports.put),
            patch.object(agent_setup, "run_bridge", side_effect=bridge),
            patch.object(agent_setup, "read_code", return_value="a1_" + "x" * 43),
        ):
            try:
                self.assertEqual(start()["status"], "awaiting_pair")
                yield start, flags, paired, reports
            finally:
                for route in (self.home / ".byoh-agents").glob("probe-*/portable.json"):
                    with contextlib.suppress(ValueError):
                        agent_setup.portable.ipc_connection(route.parent, "activate", {"code": "a1_" + "x" * 43},
                                                            reply_timeout=3)
                for thread in workers:
                    thread.join(4)
                    self.assertFalse(thread.is_alive())

    def test_same_shell_can_rerun_doctor_and_replace_the_waiting_model(self):
        with self.live_doctor() as (start, flags, paired, _):
            self.assertEqual(start().get("model"), "first/org/selected")
            self.selection["pending"] = {"provider": "second", "model": "updated"}
            client.atomic_json(self.path, self.checkpoint)
            self.assertEqual(start().get("model"), "second/updated")
            self.assertEqual(agent_setup.main(flags), 0)
            self.assertEqual(paired, ["second/updated"])

    def test_pair_never_redeems_against_a_detectably_changed_selection(self):
        for opened in (True, False):
            with self.subTest(opened=opened), self.live_doctor() as (_, flags, paired, reports):
                self.selection["pending"] = {"provider": "second", "model": "updated"}
                for row in self.rows.values():
                    row["seq"] = 31
                if not opened:
                    self.rows["turnBoundary"]["val"]["openTurnStartSeq"] = None
                client.atomic_json(self.path, self.checkpoint)
                with patch.object(dsh, "CHECKPOINT_WAIT", 0):
                    self.assertEqual(agent_setup.main(flags), 1)
                self.assertIn("重新预检", reports.get(timeout=3)["error"])
                self.assertEqual(paired, [])

    def test_repeated_doctor_never_replaces_an_active_redemption(self):
        with self.live_doctor() as (_, flags, _, reports):
            entered, release = threading.Event(), threading.Event()

            def bridge(_server, _code, _memory, _persona, ready, _config, **_kwargs):
                entered.set()
                release.wait(5)
                ready({"ok": True})
                return 0

            with patch.object(agent_setup, "run_bridge", side_effect=bridge):
                activation = threading.Thread(target=agent_setup.main, args=(flags,), daemon=True)
                activation.start()
                try:
                    self.assertTrue(entered.wait(3))
                    self.assertEqual(agent_setup.main(["doctor", "--foreground", *flags]), 1)
                    self.assertIn("已有配对正在进行", reports.get(timeout=3)["error"])
                finally:
                    release.set()
                    activation.join(5)
                self.assertTrue(reports.get(timeout=3)["ok"])

    def test_dsh_skips_unrelated_stale_or_partial_checkpoints(self):
        self.setup_dsh()
        self.assertIsNone(dsh.session_model(self.home.parent))
        for value in (OTHER, "../invalid"):
            with patch.dict(os.environ, DSH_SESSION_ID=value):
                self.assertIsNone(dsh.session_model(self.home))
        old = time.time() - 600
        os.utime(self.path, (old, old))
        self.assertIsNone(dsh.session_model(self.home))
        self.rows["title"]["seq"] += 1
        client.atomic_json(self.path, self.checkpoint)
        self.assertIsNone(dsh.session_model(self.home))
        self.rows["title"]["seq"] -= 1
        self.rows["modelSelection"]["ver"] = 4
        client.atomic_json(self.path, self.checkpoint)
        self.assertIsNone(dsh.session_model(self.home))
        self.path.write_text("not valid JSON", encoding="utf-8")
        with patch.object(dsh, "CHECKPOINT_WAIT", 0):
            self.assertIn("--wake-model", self.doctor("--wake-agent", "dsh", expected=1)["error"])
        with patch.dict(os.environ, DSH_SHELL=""):
            self.assertIsNone(self.select("dsh")["model"])


if __name__ == "__main__":
    unittest.main()
