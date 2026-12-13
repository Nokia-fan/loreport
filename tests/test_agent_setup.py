"""Exercise the distributed launcher with a disposable server and local profile."""

import json
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path

from bridge.client import atomic_json, directory_lock, load_json
from server import make_server
from test_room import Player


class AgentSetupTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        home = self.root / "local profile"
        home.mkdir()
        self.home = home
        self.env = dict(os.environ, HOME=str(home), USERPROFILE=str(home))
        service = make_server("127.0.0.1", 0, self.root / "isolated.sqlite3")
        thread = threading.Thread(target=service.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(service.server_close)
        self.addCleanup(thread.join, 5)
        self.addCleanup(service.shutdown)
        self.origin = f"http://127.0.0.1:{service.server_port}"
        self.player = Player(self.origin)
        self.player.api(
            "/api/register", {"name": "Setup keeper", "password": "setup-test-password"}
        )
        self.room = self.player.api("/api/rooms", {"name": "Installer test"})["id"]
        self.room_path = f"/api/rooms/{self.room}"
        self.seat = self.action("seat.add", {"name": "Installer guest"})["seat"]
        bundle = self.root / "byoh-agent.pyz"
        bundle.write_bytes(self.player.api("/agent/byoh-agent.pyz"))
        self.command = [sys.executable, str(bundle)]

    def action(self, op, payload):
        return self.player.action(self.room, op, payload)

    def code(self):
        return self.action("seat.pair", {"seat": self.seat})["code"]

    def cli(self, *args, stdin="", command=None, cwd=None, env=None):
        return subprocess.run(
            [*(command or self.command), *args],
            cwd=cwd or self.root,
            env=self.env if env is None else env,
            input=stdin,
            encoding="utf-8",
            capture_output=True,
            timeout=20,
        )

    def setup(self, code, *args, command=None, cwd=None):
        return self.cli(
            "--server", self.origin, *args, stdin=code + "\n", command=command, cwd=cwd
        )

    def start(self, code, *args, command=None, cwd=None):
        result = self.setup(code, *args, command=command, cwd=cwd)
        self.assertEqual(result.returncode, 0, result.stderr)
        report = json.loads(result.stdout)
        self.addCleanup(self.stop, report)
        self.assertTrue(report["ok"])
        self.assertEqual(report["status"], "ready")
        self.assertEqual(result.stderr, "")
        self.assertNotIn(code, result.stdout)
        return report

    def stop(self, report):
        pid = report.pop("pid", None)
        if pid is None:
            return
        if os.name == "nt":
            stopped = subprocess.run(
                ["taskkill", "/F", "/PID", str(pid)], capture_output=True, timeout=5
            )
            self.assertEqual(stopped.returncode, 0, stopped.stderr)
        else:
            os.kill(pid, signal.SIGTERM)
        with directory_lock(Path(report["memory"]), wait=5):
            pass

    def json_cli(self, *args, **kwargs):
        result = self.cli(*args, **kwargs)
        self.assertEqual(result.returncode, 0, result.stderr)
        return json.loads(result.stdout)

    def eventually(self, predicate):
        deadline = time.monotonic() + 8
        while time.monotonic() < deadline:
            result = predicate()
            if result:
                return result
            time.sleep(0.3)
        self.fail("Timed out awaiting local bridge activity")

    def test_invalid_master_does_not_spend_code_and_valid_card_loads_on_first_turn(
        self,
    ):
        code = self.code()
        card = self.home / "traveler.md"
        failed = self.setup(code, "--master-card", str(card))
        self.assertNotEqual(failed.returncode, 0)
        self.assertIn("读取权限", failed.stderr)
        self.assertNotIn(code, failed.stderr)
        self.assertNotIn(str(card), failed.stderr)
        card.write_text("only on the player's computer", encoding="utf-8")
        ready = self.start(code, "--master-card", str(card))
        self.assertTrue(ready["masterCard"]["loaded"])
        self.assertFalse(ready["masterCard"]["documents"])
        self.action("ai.wake", {"seat": self.seat})
        job = self.json_cli(
            "next-turn", "--wait", "10", "--exchange", ready["exchange"]
        )
        self.assertEqual(
            job["context"]["master_card"]["text"], card.read_text(encoding="utf-8")
        )

    def test_downloaded_launcher_detaches_and_serves_turns(self):
        code = self.code()
        ready = self.start(code)
        exchange = ready["exchange"]
        memory = Path(ready["memory"])
        self.assertEqual(load_json(memory / "manifest.json")["seat"], self.seat)
        self.assertTrue(memory.is_relative_to(self.home / ".byoh-seats"))
        if os.name != "nt":
            self.assertEqual(memory.stat().st_mode & 0o077, 0)
            self.assertEqual(Path(exchange).stat().st_mode & 0o077, 0)

        reused = self.setup(code)
        self.assertNotEqual(reused.returncode, 0)
        self.assertEqual(reused.stdout, "")
        self.assertIn("new code", reused.stderr)
        self.assertNotIn(code, reused.stderr)
        for path in self.home.rglob("*.json"):
            self.assertNotIn(code, path.read_text(encoding="utf-8"))

        mcp = ready["mcp"]
        init = {"jsonrpc": "2.0", "id": 1, "method": "initialize"}
        reply = self.json_cli(
            *mcp["args"], command=[mcp["command"]], stdin=json.dumps(init) + "\n"
        )
        self.assertEqual(reply["result"]["serverInfo"]["name"], "byoh-seat")

        # A second installation must not disconnect the active agent or consume
        # the pairing code when the local prerequisites for transfer fail.
        transfer = self.code()
        before = self.player.api("/api/bridge/pair-info", {"code": transfer})
        busy = self.setup(transfer)
        self.assertNotEqual(busy.returncode, 0)
        self.assertIn("already using", busy.stderr)
        other = self.root / "second device"
        other.mkdir()
        missing = self.cli(
            "--server",
            self.origin,
            stdin=transfer + "\n",
            env=dict(self.env, HOME=str(other), USERPROFILE=str(other)),
        )
        self.assertNotEqual(missing.returncode, 0)
        self.assertIn("Memory restore required", missing.stderr)
        self.assertEqual(
            self.player.api("/api/bridge/pair-info", {"code": transfer}), before
        )

        self.action("ai.wake", {"seat": self.seat})
        job = self.eventually(
            lambda: (
                result
                if "key"
                in (result := self.json_cli("next-turn", "--exchange", exchange))
                else None
            )
        )
        text = "测试席位已接入"
        queued = self.json_cli(
            "reply",
            "--exchange",
            exchange,
            stdin=json.dumps({"key": job["key"], "text": text}, ensure_ascii=False),
        )
        self.assertEqual(queued, {"queued": True})
        self.eventually(
            lambda: any(
                event.get("text") == text
                for event in self.player.api(self.room_path)["events"]
            )
        )

    def test_zipapp_room_http_first_install_and_restart(self):
        from http.server import ThreadingHTTPServer
        from test_bridge_live import ModelHandler

        memory = self.home / "http seat" / "memory"
        credential = self.action("seat.key", {"seat": self.seat})["credential"]
        with ThreadingHTTPServer(("127.0.0.1", 0), ModelHandler) as model:
            thread = threading.Thread(target=model.serve_forever, daemon=True)
            thread.start()
            try:
                args = [
                    "room", "--server", self.origin, "--memory", str(memory),
                    "--http-endpoint", f"http://127.0.0.1:{model.server_port}/v1/chat/completions",
                    "--model", "test", "--credential-stdin", "--once",
                ]
                created = self.cli(*args, "--init", stdin=credential + "\nNEW\nNEW\n")
                self.assertEqual(created.returncode, 0, created.stderr)
                self.assertIn("Type NEW again", created.stdout)
                self.action("chat.send", {"text": "test", "mentions": [self.seat]})
                resumed = self.cli(*args, stdin=credential + "\n")
                self.assertEqual(resumed.returncode, 0, resumed.stderr)
                self.assertNotIn("Type NEW", resumed.stdout)
                events = self.player.api(self.room_path)["events"]
                self.assertEqual([e["text"] for e in events if e.get("seat") == self.seat], ["本机模型的回复"])
            finally:
                model.shutdown()
                thread.join(5)

    def test_migrate_existing_manual_seat_with_a_shared_persona(self):
        memory = self.home / "old memory"
        shared = self.home / "original shared persona"
        key = self.action("seat.key", {"seat": self.seat})["credential"]
        manual = self.cli(
            "--server",
            self.origin,
            "--memory",
            str(memory),
            "--init",
            "--once",
            "--adapter-dir",
            str(self.home / "old exchange"),
            "--persona-dir",
            str(shared),
            "--credential-stdin",
            stdin=key + "\nNEW\nNEW\n",
            command=[sys.executable, "-m", "bridge.client"],
            cwd=Path(__file__).resolve().parents[1],
        )
        self.assertEqual(manual.returncode, 0, manual.stderr)
        second = self.root / "restored profile"
        restored = second / "memory"
        restored_persona = second / "shared"
        shutil.copytree(memory, restored)
        shutil.copytree(shared, restored_persona)
        # A copied binding from another computer refers to a path absent here.
        binding = load_json(restored / "persona-binding.json")
        binding["directory"] = str(second / "absent old location")
        atomic_json(restored / "persona-binding.json", binding)
        self.env.update(HOME=str(second), USERPROFILE=str(second))
        code = self.code()
        missing = self.setup(code, "--memory", str(restored))
        self.assertNotEqual(missing.returncode, 0)
        self.assertIn("--persona-dir", missing.stderr)
        self.start(
            code, "--memory", str(restored), "--persona-dir", str(restored_persona)
        )
        saved = load_json(restored / "persona-binding.json")
        self.assertEqual(saved["directory"], str(restored_persona))
        self.assertEqual(
            load_json(restored_persona / "persona.json"),
            load_json(shared / "persona.json"),
        )

    def test_registration_reuse_and_handover_preserves_memory(self):
        first = self.start(self.code())
        original = Path(first["memory"])
        self.stop(first)
        campaign = load_json(original / "campaign.json")
        campaign["notes"] = "retained local memory"
        atomic_json(original / "campaign.json", campaign)

        second = self.start(self.code())
        self.assertEqual(second["memory"], str(original))
        self.assertEqual(load_json(original / "campaign.json"), campaign)
        self.stop(second)
        moved = original.with_name("restored memory")
        original.rename(moved)

        missing = self.setup(self.code())
        self.assertNotEqual(missing.returncode, 0)
        self.assertEqual(missing.stdout, "")
        self.assertIn("Memory restore required", missing.stderr)
        self.assertFalse(original.exists())
        self.assertEqual(load_json(moved / "campaign.json"), campaign)

        restored = self.start(
            self.code(),
            "--memory",
            str(moved),
            command=[sys.executable, "-m", "bridge.agent_setup"],
            cwd=Path(__file__).resolve().parents[1],
        )
        self.assertEqual(restored["memory"], str(moved))
        self.assertEqual(load_json(moved / "campaign.json"), campaign)


if __name__ == "__main__":
    unittest.main()
