"""Disposable zipapp, process death, authenticated recovery and manual fallback."""

import contextlib
import hashlib
import json
import os
from pathlib import Path
import plistlib
import secrets
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch
import xml.etree.ElementTree as ET

from bridge import client, device, login, portable, vault
from storage import uid


class DeviceTests(unittest.TestCase):
    def setUp(self):
        from test_portable_bridge import PortableBridgeTests

        site = self.site = PortableBridgeTests()
        self.addCleanup(site.doCleanups)
        site.setUp()
        self.user = site.owner
        self.agent = self.user.api(
            "/api/agents", {"name": "Harbor", "requestId": uid()}
        )
        self.path = "/api/agents/" + self.agent["id"]
        self.seat = site.owner.api(self.path + "/room", {"room": site.a})["activeSeat"]
        self.code = self.user.api(self.path + "/pair", {"requestId": uid()})["code"]
        self.exchange = (
            site.home
            / ".byoh-agents"
            / client.archive_hash([client.Server(site.origin).origin, self.agent["id"]])
            / "exchange"
        )

    def item(self):
        return self.user.api("/api/agents")["agents"][0]

    def cli(self, cmd, *args, success=True, stdin=""):
        result = subprocess.run(
            [*self.site.command, cmd, *args],
            input=stdin,
            cwd=self.site.root,
            env=self.site.env,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=45,
        )
        self.assertNotIn(self.code, result.stdout + result.stderr)
        self.assertNotIn("at1_", result.stdout + result.stderr)
        if not success:
            self.assertNotEqual(result.returncode, 0)
            return
        self.assertEqual(result.returncode, 0, result.stderr)
        return json.loads(result.stdout)

    def action(self, name, *args, **kwargs):
        return self.cli(name, "--exchange", str(self.exchange), *args, **kwargs)

    def start(self, mode="memory", resume=False, extra=()):
        cmd = (
            [
                *self.site.command,
                "resume",
                "--foreground",
                "--exchange",
                str(self.exchange),
            ]
            if resume
            else [
                *self.site.command,
                "--foreground",
                "--server",
                self.site.origin,
                "--token-store",
                mode,
                *extra,
            ]
        )
        p = self.site.process(cmd)
        if not resume:
            p.stdin.write(self.code + "\n")
        p.stdin.close()
        report = self.site.read(p)
        self.assertNotIn(self.code, json.dumps(report))
        self.assertEqual(report["status"], "ready")
        self.assertEqual(report["recovery"], mode)
        self.assertEqual(report["target"]["seat"], self.seat)
        self.assertEqual(Path(report["exchange"]), self.exchange)
        self.assertEqual(report["agentId"], self.agent["id"])
        return p

    def test_killed_memory_worker_cannot_resume(self):
        proc = self.start()
        proc.kill()
        proc.wait(8)
        self.action("resume", success=False)
        self.assertFalse((self.exchange.parent / device.PROFILE).exists())
        self.assertTrue(self.item()["paired"])
        self.assertEqual(self.action("stop")["status"], "stopped")
        self.assertFalse(self.action("forget")["running"])

    def test_locate_from_fresh_conversation_separates_same_names_and_sites(self):
        def locate(agent, origin=self.site.origin):
            return self.cli("locate", "--server", origin, "--agent-id", agent)

        aid = self.agent["id"]
        other = self.user.api("/api/agents", {"name": "Harbor", "requestId": uid()})
        self.assertEqual(locate(aid), {"ok": True, "found": False, "action": "pair"})
        self.assertFalse(self.exchange.exists())
        self.exchange.mkdir(parents=True)
        with client.directory_lock(self.exchange.parent):
            busy = locate(aid)
            self.assertEqual(busy["action"], "wait")
            self.assertNotIn("exchange", busy)
        self.start()
        active = locate(aid)
        self.assertEqual(active["action"], "reuse")
        self.assertEqual(Path(active["exchange"]), self.exchange)
        self.assertTrue(active["running"])
        self.assertFalse(locate(other["id"])["found"])
        self.assertFalse(locate(aid, "https://example.invalid")["found"])
        for origin, bad_id in ((self.site.origin + "/other", aid), (self.site.origin, "Harbor")):
            self.cli("locate", "--server", origin, "--agent-id", bad_id, success=False)
        self.action("stop")
        inactive = locate(aid)
        self.assertEqual(inactive["action"], "pair")
        self.assertFalse(inactive["running"])

    def test_detect_only_lists_local_candidates_without_executing_or_pairing(self):
        folder = self.site.home / "programs"
        folder.mkdir()
        cli = folder / ("codex.exe" if os.name == "nt" else "codex")
        cli.write_text("not an executable program", encoding="utf-8")
        cli.chmod(0o700)
        self.site.env.update(PATH=str(folder), APPDATA=str(folder), LOCALAPPDATA=str(folder),
                             CODEX_HOME=str(folder), CODEX_THREAD_ID="", CODEX_SESSION_ID="")
        self.assertEqual(self.cli("detect"), {
            "ok": True, "candidates": ["codex"], "coldVerified": False,
        })
        self.assertFalse(self.exchange.exists())
        self.assertTrue(self.item()["pairingPending"])

    def test_manual_antigravity_probe_no_credentials_and_actual_keyed_reply(self):
        for flag in ("--host", "--wake-agent"):
            info = self.cli("doctor", "--server", self.site.origin, flag, "antigravity")
            self.assertEqual(info["capability"], "manual")
            self.assertFalse(info["coldVerified"])
            self.assertIn(info["nativeEntry"], ("not_found", "unverified"))
        self.assertTrue(self.item()["pairingPending"])
        proc = self.start(extra=("--host", "antigravity"))
        report = self.site.eventually(lambda: self.item()["wake"])
        self.assertEqual(
            (report["host"], report["capability"]), ("antigravity", "manual")
        )
        self.user.action(
            self.site.a, "chat.send", {"channel": "ic", "text": "@Harbor hello"}
        )
        turn = self.action("next-turn", "--wait", "12")
        self.assertEqual(turn["job"]["seat"], self.seat)
        out = self.action(
            "reply", stdin=json.dumps({"key": turn["key"], "text": "manual success"})
        )
        self.assertTrue(out["queued"])
        self.assertEqual(
            self.site.eventually(lambda: self.item()["lastReply"])["result"],
            "published",
        )
        self.assertNotIn("manual success", json.dumps(self.item()))
        self.assertEqual(self.action("stop")["status"], "stopped")
        proc.wait(8)
        self.assertTrue(self.item()["paired"])
        self.assertFalse(self.item()["online"])

    def test_antigravity_wait_resumes_after_timeout_and_two_distinct_mentions(self):
        worker = self.start(extra=("--host", "antigravity"))
        self.user.action(self.site.a, "chat.send", {"channel": "ooc", "text": "ordinary chatter"})
        self.assertTrue(self.action("next-turn", "--wait", "1")["waiting"])
        keys = set()
        for channel in ("ic", "ooc"):
            located = self.cli("locate", "--server", self.site.origin, "--agent-id", self.agent["id"])
            self.assertEqual(located["action"], "reuse")
            self.assertEqual(Path(located["exchange"]), self.exchange)
            wait = self.site.process([*self.site.command, "next-turn", "--exchange",
                                      str(self.exchange), "--wait", "30"])
            self.user.action(self.site.a, "chat.send", {"channel": channel, "text": "@Harbor " + channel})
            turn = self.site.read(wait)
            self.assertEqual(wait.wait(5), 0)
            self.assertEqual(turn["job"]["seat"], self.seat)
            self.assertNotIn(turn["key"], keys)
            keys.add(turn["key"])
            text = "reply to " + channel
            payload = json.dumps({"key": turn["key"], "text": text})
            self.assertTrue(self.action("reply", stdin=payload)["queued"])
            self.site.eventually(lambda: any(
                e["seat"] == self.seat and e["channel"] == channel and e["text"] == text
                for e in self.user.api("/api/rooms/" + self.site.a)["events"]
            ))
            self.action("reply", stdin=payload, success=False)
            self.assertTrue(self.action("next-turn")["waiting"])
        self.assertEqual(
            [(e["channel"], e["text"]) for e in self.user.api("/api/rooms/" + self.site.a)["events"]
             if e["seat"] == self.seat],
            [("ic", "reply to ic"), ("ooc", "reply to ooc")],
        )
        self.assertEqual(self.item()["lastReply"]["result"], "published")
        self.assertEqual(self.action("stop")["status"], "stopped")
        worker.wait(8)

    def test_failed_vault_probe_precedes_redemption(self):
        server = client.Server(self.site.origin)
        with (
            patch("pathlib.Path.home", return_value=self.site.home),
            patch.object(
                vault.Store, "probe", side_effect=client.BridgeError("locked")
            ),
        ):
            with self.assertRaisesRegex(client.BridgeError, "locked"):
                portable.run(
                    server,
                    self.code,
                    None,
                    None,
                    self.fail,
                    self.fail,
                    recovery="secure",
                )
        self.assertTrue(self.item()["pairingPending"])
        self.assertFalse(self.item()["paired"])

    def test_probe_requires_evidence_and_status_projection_is_bounded(self):
        worker = portable.Worker(
            client.Server(self.site.origin),
            {},
            None,
            self.site.home,
            self.exchange.parent,
            None,
            None,
        )
        worker.wake_config = {"agent": "dsh"}
        raw = {
            "agent": "dsh",
            "enabled": True,
            "model": "private/selection",
            "managed": True,
            "status": "queued",
            "reason": "private",
            "lastReply": {"text": "secret"},
            "pid": 5566,
        }
        with patch("bridge.wake.status", return_value=raw):
            self.assertEqual(device.wake_summary(worker)["verification"], "detected")
            worker.probed = True
            self.assertEqual(
                device.wake_summary(worker),
                {
                    "host": "dsh",
                    "state": "queued",
                    "capability": "cold",
                    "verification": "probed",
                },
            )
            raw["agent"] = "codex"
            self.assertEqual(device.wake_summary(worker)["verification"], "detected")

    @unittest.skipUnless(sys.platform == "win32", "native Windows DPAPI integration")
    def test_waiting_worker_keeps_explicit_memory_for_first_assignment_after_crash(
        self,
    ):
        import sqlite3
        from contextlib import closing

        site = self.site
        snapshot = self.user.api("/api/bridge/agent-pair-info", {"code": self.code})
        memory = client.Memory(site.root / "restored seat")
        memory.root.mkdir()
        memory.initialize(snapshot["target"])
        client.atomic_json(
            memory.root / "campaign.json", {"notes": "restored notes", "facts": []}
        )
        with closing(sqlite3.connect(site.root / "site.sqlite3")) as db, db:
            db.execute(
                "UPDATE agent_accounts SET active_room=NULL,generation=generation+1 WHERE id=?",
                (self.agent["id"],),
            )
        proc = site.process(
            [
                *site.command,
                "--server",
                site.origin,
                "--foreground",
                "--token-store",
                "secure",
                "--memory",
                str(memory.root),
            ]
        )
        proc.stdin.write(self.code + "\n")
        proc.stdin.close()
        self.assertEqual(site.read(proc)["status"], "waiting")
        proc.kill()
        proc.wait(8)
        self.user.api(self.path + "/room", {"room": site.a})
        restored = self.start("secure", resume=True)
        self.assertEqual(
            client.load_json(memory.root / "campaign.json")["notes"], "restored notes"
        )
        self.assertTrue((memory.root / "snapshot.json").is_file())
        self.action("stop")
        restored.wait(10)
        self.action("forget")

    def test_revoke_cleanup_survives_local_teardown_error(self):
        worker = portable.Worker(
            client.Server(self.site.origin),
            {},
            "fixture",
            self.site.home,
            self.exchange.parent,
            None,
            None,
        )
        worker.recovery = "secure"
        with (
            patch.object(
                worker.server, "agent_target", side_effect=client.HTTPFailure(401)
            ),
            patch.object(worker, "detach", side_effect=OSError("seat offline")),
            patch.object(device, "forget") as forget,
        ):
            with self.assertRaises(portable.PairingRevoked):
                worker.refresh()
            forget.assert_called_once_with(self.exchange.parent)
            self.assertTrue(worker.revoked)
            self.assertIsNone(worker.token)

    def test_post_redemption_storage_failure_is_explicit_and_memory_only(self):
        server = client.Server(self.site.origin)
        with (
            patch.object(Path, "home", return_value=self.site.home),
            patch.object(vault.Store, "probe"),
            patch.object(vault.Store, "save", side_effect=client.BridgeError("locked")),
            patch.object(vault.Store, "delete") as delete,
            patch.object(portable, "serve", side_effect=lambda worker, *args: worker),
        ):
            worker = portable.run(
                server, self.code, None, None, self.fail, self.fail, recovery="secure"
            )
            delete.assert_called_once()
        self.assertTrue(self.item()["paired"])
        self.assertFalse(self.item()["pairingPending"])
        self.assertEqual(worker.status()["recovery"], "memory")
        self.assertIn("storageWarning", worker.status())
        self.assertNotIn(worker.token, json.dumps(worker.status()))
        self.assertFalse((worker.root / device.PROFILE).exists())
        self.assertFalse((worker.root / "credential").exists())

    def test_model_tools_cannot_control_device(self):
        proc = self.start()
        request = {"jsonrpc": "2.0", "id": 1, "method": "initialize"}
        malicious = {
            "jsonrpc": "2.0",
            "id": 2,
            "method": "tools/call",
            "params": {"name": "stop", "arguments": {}},
        }
        result = subprocess.run(
            [*self.site.command, "mcp", "--exchange", str(self.exchange)],
            input=json.dumps(request) + "\n" + json.dumps(malicious) + "\n",
            capture_output=True,
            env=self.site.env,
            cwd=self.site.root,
            text=True,
            timeout=10,
        )
        self.assertTrue(json.loads(result.stdout.splitlines()[-1])["result"]["isError"])
        self.assertEqual(self.action("status")["status"], "ready")
        self.assertIsNone(proc.poll())

    @unittest.skipUnless(sys.platform == "win32", "native Windows DPAPI integration")
    def test_kill_restore_listener_stop_forget_and_memory_integrity(self):
        proc = self.start(
            "secure",
            extra=(
                "--wake-agent",
                "webhook",
                "--wake-url",
                self.site.origin + "/test-wake",
            ),
        )
        self.addCleanup(self.action, "forget")
        self.site.eventually(lambda: self.item()["wake"])
        self.assertEqual(self.item()["wake"]["host"], "webhook")
        memories = list(self.site.home.rglob("campaign.json"))
        self.assertEqual(len(memories), 1)
        memo = client.load_json(memories[0])
        memo["notes"] = "preserve-local-notes"
        client.atomic_json(memories[0], memo)
        proc.kill()
        proc.wait(8)
        self.assertEqual(
            self.cli("locate", "--server", self.site.origin, "--agent-id", self.agent["id"])["action"],
            "resume",
        )
        token = vault.Store(self.exchange.parent).load()
        self.assertTrue(token and token.startswith("at1_"))
        profile = client.load_json(self.exchange.parent / device.PROFILE)
        self.assertEqual(
            set(profile["metadata"]),
            {"version", "origin", "identity", "host", "wake", "memory", "personaDir"},
        )
        resumed = self.start("secure", resume=True)
        self.assertTrue(self.action("wake-status")["enabled"])
        self.action("resume", success=False)
        self.assertEqual(client.load_json(memories[0])["notes"], "preserve-local-notes")
        self.action("stop")
        resumed.wait(8)
        self.assertFalse(self.action("wake-status")["enabled"])
        self.assertTrue(self.item()["paired"])
        self.assertFalse(self.item()["online"])
        self.assertTrue(vault.Store(self.exchange.parent).load() == token)
        for path in self.site.home.rglob("*"):
            if path.is_file():
                self.assertFalse(
                    any(
                        value.encode() in path.read_bytes()
                        for value in (token, self.code)
                    )
                )
        resumed = self.start("secure", resume=True)
        self.assertTrue(self.action("forget")["running"])
        self.assertEqual(self.action("status")["recovery"], "memory")
        self.assertIsNone(vault.Store(self.exchange.parent).load())
        self.assertTrue(self.item()["online"])
        self.assertTrue(self.item()["paired"])
        self.action("stop")
        resumed.wait(8)
        self.action("resume", success=False)
        self.assertTrue(memories[0].is_file())

    @unittest.skipUnless(sys.platform == "win32", "native Windows DPAPI integration")
    def test_active_and_offline_revocation_invalidates_and_cleans(self):
        for offline in (False, True):
            if offline:
                self.code = self.user.api(self.path + "/pair", {"requestId": uid()})[
                    "code"
                ]
            worker = self.start("secure")
            if offline:
                worker.kill()
                worker.wait(8)
            self.user.api(self.path + "/disconnect", {})
            if offline:
                self.action("resume", success=False)
            else:
                worker.wait(15)
            self.assertFalse(self.item()["paired"])
            self.assertIsNone(vault.Store(self.exchange.parent).load())
            self.assertFalse((self.exchange.parent / device.PROFILE).exists())
            self.action("resume", success=False)

    @unittest.skipUnless(sys.platform == "win32", "native Windows DPAPI integration")
    def test_site_disable_cleans_an_active_secure_device(self):
        import admin
        from storage import Database, new_password
        from test_room import Player

        worker = self.start("secure")
        db = Database(self.site.root / "site.sqlite3")
        password = secrets.token_urlsafe(24)
        with db.transaction(True) as con:
            admin._local_create(
                con,
                {"name": "Local operator"},
                "Device test admin",
                new_password(password),
            )
            owner = con.execute(
                "SELECT owner FROM agent_accounts WHERE id=?", (self.agent["id"],)
            ).fetchone()["owner"]
        operator = Player(self.site.origin)
        operator.api("/api/login", {"name": "Device test admin", "password": password})
        operator.api(f"/api/admin/users/{owner}", {"disabled": True})
        worker.wait(15)
        self.assertIsNone(vault.Store(self.exchange.parent).load())
        self.assertFalse((self.exchange.parent / device.PROFILE).exists())
        self.action("resume", success=False)

    @unittest.skipUnless(sys.platform == "win32", "native Windows DPAPI integration")
    def test_tampered_origin_cannot_receive_saved_bearer(self):
        worker = self.start("secure")
        self.action("stop")
        worker.wait(8)
        path = self.exchange.parent / device.PROFILE
        profile = client.load_json(path)
        profile["metadata"]["origin"] = "https://unrelated.invalid"
        client.atomic_json(path, profile)
        with patch.object(client.Server, "agent_target") as send:
            with self.assertRaisesRegex(client.BridgeError, "校验"):
                device.read_profile(self.exchange.parent)
            send.assert_not_called()
        self.action("forget")
        self.assertIsNone(vault.Store(self.exchange.parent).load())


class LoginTests(unittest.TestCase):
    def test_generators_only_register_user_resume_no_credentials(self):
        with tempfile.TemporaryDirectory() as tmp:
            command = [
                str(Path(tmp) / "Python App"),
                str(Path(tmp) / "game 100% 世界.pyz"),
                "resume",
                "--foreground",
                "--exchange",
                str(Path(tmp) / "exchange"),
            ]
            name = "org.loreport.bridge." + secrets.token_hex(32)
            tree = ET.fromstring(login._xml(name, command, "S-1-0-0"))
            self.assertEqual(tree.findtext(".//{*}RunLevel"), "LeastPrivilege")
            self.assertEqual(tree.findtext(".//{*}LogonType"), "InteractiveToken")
            self.assertIn("resume", tree.findtext(".//{*}Arguments"))
            with patch.object(sys, "platform", "darwin"):
                _, content = login._user_file(name, command)
                self.assertEqual(plistlib.loads(content)["ProgramArguments"], command)
            with (
                patch.object(sys, "platform", "linux"),
                patch.dict(os.environ, XDG_CONFIG_HOME=tmp),
            ):
                path, content = login._user_file(name, command)
                self.assertTrue(path.is_relative_to(Path(tmp)))
                self.assertIn(b"100%%", content)
                self.assertIn(b"--foreground", content)
                self.assertFalse(path.exists())

    def _run_windows_login(
        self,
        tmp,
        *,
        existing_xml,
        launcher,
        bundle,
        action="enable",
        sid="S-1-5-21-100-200-300-1001",
    ):
        home = Path(tmp) / "home"
        root = home / ".byoh-agents" / ("a" * 64)
        exchange = root / "exchange"
        exchange.mkdir(parents=True, exist_ok=True)
        (root / device.PROFILE).write_text("{}", encoding="utf-8")
        calls = []
        created_xml = []

        def fake_run(cmd, **_kwargs):
            calls.append(list(cmd))
            exe = Path(cmd[0]).name.lower()
            if exe == "whoami.exe":
                return subprocess.CompletedProcess(
                    cmd,
                    0,
                    stdout=f'"HOST\\user","{sid}"\r\n'.encode("ascii"),
                    stderr=b"",
                )
            if exe == "schtasks.exe":
                if "/Query" in cmd:
                    if existing_xml is None:
                        return subprocess.CompletedProcess(
                            cmd, 1, stdout=b"", stderr=b"ERROR: not found"
                        )
                    return subprocess.CompletedProcess(
                        cmd, 0, stdout=existing_xml, stderr=b""
                    )
                if "/Create" in cmd:
                    xml_path = Path(cmd[cmd.index("/XML") + 1])
                    created_xml.append(xml_path.read_bytes())
                    return subprocess.CompletedProcess(cmd, 0, stdout=b"", stderr=b"")
            raise AssertionError(f"unexpected command: {cmd!r}")

        with contextlib.ExitStack() as stack:
            stack.enter_context(patch.object(Path, "home", return_value=home))
            stack.enter_context(
                patch.object(device, "read_profile", return_value=(None, None, {}))
            )
            stack.enter_context(patch.object(login.os, "name", "nt"))
            stack.enter_context(
                patch.object(login.subprocess, "run", side_effect=fake_run)
            )
            if not hasattr(login.subprocess, "CREATE_NO_WINDOW"):
                stack.enter_context(
                    patch.object(login.subprocess, "CREATE_NO_WINDOW", 0, create=True)
                )
            if not hasattr(login.ctypes, "windll"):
                fake_windll = Mock()

                def fake_sysdir(buf, _size):
                    buf.value = r"C:\Windows\System32"
                    return len(buf.value)

                fake_windll.kernel32.GetSystemDirectoryW.side_effect = fake_sysdir
                stack.enter_context(
                    patch.object(login.ctypes, "windll", fake_windll, create=True)
                )
            result = login.configure(exchange, action, launcher, str(bundle))
        return result, calls, created_xml

    def test_windows_enable_updates_owned_task_when_bundle_or_launcher_changes(self):
        sid = "S-1-5-21-100-200-300-1001"
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp) / "home"
            root = home / ".byoh-agents" / ("a" * 64)
            exchange = root / "exchange"
            full_name = (
                "org.loreport.bridge."
                + root.name
                + "."
                + hashlib.sha256(sid.encode()).hexdigest()[:16]
            )
            old_py = str(Path(tmp) / "py311" / "pythonw.exe")
            new_py = str(Path(tmp) / "py312" / "pythonw.exe")
            old_bundle = Path(tmp) / "pkg-old" / "byoh-agent.pyz"
            new_bundle = Path(tmp) / "pkg-new" / "byoh-agent.pyz"
            old_cmd = [
                old_py,
                str(old_bundle),
                "resume",
                "--foreground",
                "--exchange",
                str(exchange),
            ]
            existing_xml = login._xml(full_name, old_cmd, sid)

            # 1. Updating to a new .pyz path calls schtasks.exe /Create /F with updated XML.
            result, calls, created_xml = self._run_windows_login(
                tmp,
                existing_xml=existing_xml,
                launcher=[old_py, str(new_bundle)],
                bundle=new_bundle,
                sid=sid,
            )
            self.assertEqual(result, {"ok": True, "loginEnabled": True})
            create_calls = [c for c in calls if "/Create" in c]
            self.assertEqual(len(create_calls), 1)
            self.assertIn("/F", create_calls[0])
            self.assertIn(full_name, create_calls[0])
            self.assertEqual(len(created_xml), 1)
            tree = ET.fromstring(created_xml[0])
            self.assertEqual(
                tree.findtext(".//{*}Description"), login.MARKER + full_name
            )
            self.assertEqual(tree.findtext(".//{*}Principal/{*}UserId"), sid)
            self.assertEqual(
                tree.findtext(".//{*}Actions/{*}Exec/{*}Command"), old_py
            )
            expected_args = subprocess.list2cmdline(
                [str(new_bundle), "resume", "--foreground", "--exchange", str(exchange)]
            )
            self.assertEqual(
                tree.findtext(".//{*}Actions/{*}Exec/{*}Arguments"), expected_args
            )
            self.assertNotIn(str(old_bundle), expected_args)

            # 2. Updating the Python launcher path also calls schtasks.exe /Create /F.
            result2, calls2, created_xml2 = self._run_windows_login(
                tmp,
                existing_xml=existing_xml,
                launcher=[new_py, str(old_bundle)],
                bundle=old_bundle,
                sid=sid,
            )
            self.assertEqual(result2, {"ok": True, "loginEnabled": True})
            create_calls2 = [c for c in calls2 if "/Create" in c]
            self.assertEqual(len(create_calls2), 1)
            self.assertIn("/F", create_calls2[0])
            tree2 = ET.fromstring(created_xml2[0])
            self.assertEqual(
                tree2.findtext(".//{*}Actions/{*}Exec/{*}Command"), new_py
            )

    def test_windows_enable_skips_recreate_when_owned_task_matches(self):
        sid = "S-1-5-21-100-200-300-1001"
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp) / "home"
            root = home / ".byoh-agents" / ("a" * 64)
            exchange = root / "exchange"
            full_name = (
                "org.loreport.bridge."
                + root.name
                + "."
                + hashlib.sha256(sid.encode()).hexdigest()[:16]
            )
            py_exe = str(Path(tmp) / "py311" / "pythonw.exe")
            bundle = Path(tmp) / "pkg" / "byoh-agent.pyz"
            cmd = [
                py_exe,
                str(bundle),
                "resume",
                "--foreground",
                "--exchange",
                str(exchange),
            ]
            existing_xml = login._xml(full_name, cmd, sid)

            result, calls, created_xml = self._run_windows_login(
                tmp,
                existing_xml=existing_xml,
                launcher=[py_exe, str(bundle)],
                bundle=bundle,
                sid=sid,
            )
            self.assertEqual(result, {"ok": True, "loginEnabled": True})
            self.assertTrue(any("/Query" in c for c in calls))
            self.assertFalse(any("/Create" in c for c in calls))
            self.assertEqual(created_xml, [])

    def test_windows_enable_refuses_unowned_task_without_overwriting(self):
        sid = "S-1-5-21-100-200-300-1001"
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp) / "home"
            root = home / ".byoh-agents" / ("a" * 64)
            exchange = root / "exchange"
            full_name = (
                "org.loreport.bridge."
                + root.name
                + "."
                + hashlib.sha256(sid.encode()).hexdigest()[:16]
            )
            py_exe = str(Path(tmp) / "py311" / "pythonw.exe")
            bundle = Path(tmp) / "pkg-new" / "byoh-agent.pyz"
            old_cmd = [
                py_exe,
                str(Path(tmp) / "pkg-old" / "byoh-agent.pyz"),
                "resume",
                "--foreground",
                "--exchange",
                str(exchange),
            ]

            wrong_desc_tree = ET.fromstring(login._xml(full_name, old_cmd, sid))
            wrong_desc_tree.find(".//{*}Description").text = "Unrelated scheduled task"
            wrong_desc_xml = ET.tostring(
                wrong_desc_tree, encoding="utf-16", xml_declaration=True
            )

            wrong_sid_xml = login._xml(full_name, old_cmd, "S-1-5-21-999-888-777-500")

            for label, bad_xml in (
                ("foreign_description", wrong_desc_xml),
                ("foreign_sid", wrong_sid_xml),
                ("malformed_xml", b"<Task><broken"),
            ):
                with self.subTest(case=label):
                    calls = []

                    def fake_run(cmd, _xml_bytes=bad_xml, _calls=calls, **_kwargs):
                        _calls.append(list(cmd))
                        exe = Path(cmd[0]).name.lower()
                        if exe == "whoami.exe":
                            return subprocess.CompletedProcess(
                                cmd,
                                0,
                                stdout=f'"HOST\\user","{sid}"\r\n'.encode("ascii"),
                                stderr=b"",
                            )
                        if exe == "schtasks.exe" and "/Query" in cmd:
                            return subprocess.CompletedProcess(
                                cmd, 0, stdout=_xml_bytes, stderr=b""
                            )
                        raise AssertionError(f"must not modify unowned task: {cmd!r}")

                    exchange.mkdir(parents=True, exist_ok=True)
                    (root / device.PROFILE).write_text("{}", encoding="utf-8")
                    with contextlib.ExitStack() as stack:
                        stack.enter_context(patch.object(Path, "home", return_value=home))
                        stack.enter_context(
                            patch.object(
                                device, "read_profile", return_value=(None, None, {})
                            )
                        )
                        stack.enter_context(patch.object(login.os, "name", "nt"))
                        stack.enter_context(
                            patch.object(login.subprocess, "run", side_effect=fake_run)
                        )
                        if not hasattr(login.subprocess, "CREATE_NO_WINDOW"):
                            stack.enter_context(
                                patch.object(
                                    login.subprocess, "CREATE_NO_WINDOW", 0, create=True
                                )
                            )
                        if not hasattr(login.ctypes, "windll"):
                            fake_windll = Mock()

                            def fake_sysdir(buf, _size):
                                buf.value = r"C:\Windows\System32"
                                return len(buf.value)

                            fake_windll.kernel32.GetSystemDirectoryW.side_effect = (
                                fake_sysdir
                            )
                            stack.enter_context(
                                patch.object(
                                    login.ctypes, "windll", fake_windll, create=True
                                )
                            )
                        with self.assertRaisesRegex(
                            client.BridgeError, "同名任务不属于当前设备"
                        ):
                            login.configure(
                                exchange, "enable", [py_exe, str(bundle)], str(bundle)
                            )
                    self.assertFalse(any("/Create" in c for c in calls))


class ForgetTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name) / ("a" * 64)
        self.root.mkdir()

    def test_forget_deletes_orphaned_non_file_vault_entry_without_profile(self):
        for platform, backend_name in (("darwin", "_Mac"), ("linux", "_Linux")):
            with self.subTest(platform=platform):
                backend = Mock()
                with (
                    patch.object(vault.sys, "platform", platform),
                    patch.object(vault, backend_name, return_value=backend),
                ):
                    device.forget(self.root)
                backend.delete.assert_called_once_with("device")

    def test_forget_memory_only_ignores_unavailable_vault_backend(self):
        with patch.object(
            vault, "Store", side_effect=client.BridgeError("unavailable")
        ):
            device.forget(self.root)
        with patch.object(vault, "Store") as store_cls:
            store_cls.return_value.delete.side_effect = client.BridgeError("locked")
            device.forget(self.root)
            store_cls.return_value.delete.assert_called_once_with()

    def test_forget_propagates_vault_error_and_preserves_profile_when_present(self):
        profile = self.root / device.PROFILE
        expected = '{"metadata": {}, "signature": "sig"}'
        profile.write_text(expected, encoding="utf-8")
        with patch.object(vault, "Store") as store_cls:
            store_cls.return_value.delete.side_effect = client.BridgeError("locked")
            with self.assertRaisesRegex(client.BridgeError, "locked"):
                device.forget(self.root)
            store_cls.return_value.delete.assert_called_once_with()
        self.assertTrue(profile.is_file())
        self.assertEqual(profile.read_text(encoding="utf-8"), expected)
