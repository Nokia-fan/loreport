"""Exercise the downloaded portable bridge against a disposable site and profile."""

import base64
import io
import json
import os
import queue
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from multiprocessing import AuthenticationError, connection
from pathlib import Path
from unittest.mock import patch

from PIL import Image

from test_room import Player

from bridge import portable
from bridge.client import atomic_json, load_json
from room import LOUNGE
from server import make_server
from storage import uid


class PortableBridgeTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.home = self.root / "local profile"
        self.home.mkdir()
        self.env = dict(os.environ, HOME=str(self.home), USERPROFILE=str(self.home))
        service = make_server("127.0.0.1", 0, self.root / "site.sqlite3")
        thread = threading.Thread(target=service.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(service.server_close)
        self.addCleanup(thread.join, 5)
        self.addCleanup(service.shutdown)
        self.origin = f"http://127.0.0.1:{service.server_port}"
        self.owner = Player(self.origin)
        self.owner.api(
            "/api/register",
            {"name": "Portable keeper", "password": "test-only-password"},
        )
        self.a, self.b = [
            self.owner.api("/api/rooms", {"name": name})["id"]
            for name in ("First room", "Second room")
        ]
        bundle = self.root / "byoh-agent.pyz"
        bundle.write_bytes(self.owner.api("/agent/byoh-agent.pyz"))
        # Use the interpreter directly. Windows virtual environments may launch
        # it through a redirector whose PID differs from the worker's real PID.
        self.python = getattr(sys, "_base_executable", None) or sys.executable
        self.command = [self.python, str(bundle)]

    def process(self, args):
        proc = subprocess.Popen(
            args,
            cwd=self.root,
            env=self.env,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            text=True,
            encoding="utf-8",
        )
        self.addCleanup(self.stop, proc)
        return proc

    @staticmethod
    def stop(proc):
        if proc.poll() is None:
            proc.terminate()
            proc.wait(timeout=10)
        proc.stdin.close()
        proc.stdout.close()

    def read(self, proc):
        data = queue.Queue()
        thread = threading.Thread(
            target=lambda: data.put(proc.stdout.readline()), daemon=True
        )
        thread.start()
        try:
            line = data.get(timeout=20)
        except queue.Empty:
            self.fail("Timed out awaiting the local Agent process")
        self.assertTrue(line, f"Process stopped with {proc.poll()}")
        return json.loads(line)

    def rpc(self, method, params=None):
        self.request += 1
        req = {
            "jsonrpc": "2.0",
            "id": self.request,
            "method": method,
            "params": params or {},
        }
        self.mcp.stdin.write(json.dumps(req) + "\n")
        self.mcp.stdin.flush()
        result = self.read(self.mcp)
        self.assertEqual(result["id"], self.request)
        return result["result"]

    def tool(self, name, **args):
        result = self.rpc("tools/call", {"name": name, "arguments": args})
        payload = result["content"][0]["text"]
        return {"error": payload} if result.get("isError") else json.loads(payload)

    def eventually(self, predicate):
        deadline = time.monotonic() + 12
        while time.monotonic() < deadline:
            result = predicate()
            if result:
                return result
            time.sleep(0.15)
        self.fail("Timed out awaiting the selected room or its latest turn")

    def move(self, room):
        return self.owner.api(self.agent + "/room", {"room": room})["activeSeat"]

    def start(self, agent, *extra):
        self.agent = "/api/agents/" + agent["id"]
        self.request = 0
        code = self.owner.api(self.agent + "/pair", {"requestId": uid()})["code"]
        worker = self.process([*self.command, "--server", self.origin, "--worker", *extra])
        worker.stdin.write(code + "\n")
        worker.stdin.close()
        report = self.read(worker)
        self.assertTrue(report["ok"], report)
        self.assertEqual(report["pid"], worker.pid)
        self.assertNotIn(code, json.dumps(report))
        self.worker = worker
        self.exchange = Path(report["exchange"])
        mcp = report["mcp"]
        self.mcp = self.process([mcp["command"], *mcp["args"]])
        self.rpc("initialize")
        return report

    def ready(self, room):
        def target():
            result = self.tool("status")
            return (
                result["target"]
                if result.get("status") == "ready" and result["target"]["room"] == room
                else None
            )

        return self.eventually(target)

    def next_turn(self, room):
        def turn():
            result = self.tool("next_turn")
            return (
                result if "key" in result and result["target"]["room"] == room else None
            )

        return self.eventually(turn)

    def legacy_memory(self):
        cwd = Path(__file__).resolve().parents[1]
        seat = self.owner.action(self.a, "seat.add", {"name": "Travelling guest"})[
            "seat"
        ]
        key = self.owner.action(self.a, "seat.key", {"seat": seat})["credential"]
        old = self.home / "existing seat memory"
        shared = self.home / "original shared persona"
        args = [
            self.python,
            "-m",
            "bridge.client",
            "--server",
            self.origin,
            "--memory",
            str(old),
            "--adapter-dir",
            str(self.home / "existing seat exchange"),
            "--persona-dir",
            str(shared),
            "--init",
            "--once",
            "--credential-stdin",
        ]
        completed = subprocess.run(
            args,
            cwd=cwd,
            env=self.env,
            input=key + "\nNEW\nNEW\n",
            encoding="utf-8",
            capture_output=True,
            timeout=20,
        )
        self.assertEqual(completed.returncode, 0, completed.stderr)
        atomic_json(old / "campaign.json", {"notes": "old room notebook", "facts": []})
        atomic_json(
            shared / "persona.json",
            {"notes": "portable public persona", "public_memories": []},
        )
        return seat, old, shared

    def assert_pair_preflight_preserves_worker(self):
        code = self.owner.api(self.agent + "/pair", {"requestId": uid()})["code"]
        preview = self.owner.api("/api/bridge/agent-pair-info", {"code": code})
        self.assertFalse(preview["target"]["fresh"])
        other = self.root / "second local profile"
        other.mkdir()
        for home, message in (
            (self.home, "already using"),
            (other, "Memory restore required"),
        ):
            result = subprocess.run(
                [*self.command, "--server", self.origin, "--foreground"],
                env=dict(self.env, HOME=str(home), USERPROFILE=str(home)),
                input=code + "\n",
                encoding="utf-8",
                capture_output=True,
                timeout=15,
            )
            self.assertNotEqual(result.returncode, 0)
            self.assertIn(message, result.stderr)
            self.assertNotIn(code, result.stderr)
            self.assertEqual(
                self.owner.api("/api/bridge/agent-pair-info", {"code": code}), preview
            )
        self.assertIsNone(self.worker.poll())
        self.assertEqual(self.tool("status")["status"], "ready")

    def test_library_live_mcp_and_cli_bound_to_current_campaign(self):
        library = f"/api/rooms/{self.a}/library"
        text = "海雾" * 9000 + "灯塔暗号：落潮见"
        doc = self.owner.api(library + "/import", {
            "version": "0", "files": [{"path": "世界观/港口.md",
                                       "base64": base64.b64encode(text.encode()).decode()}],
        })["files"][0]
        agent = self.owner.api("/api/agents", {"name": "主持", "requestId": uid()})
        self.start(agent)
        tools = self.rpc("tools/list")["tools"]
        self.assertIn("campaign_library", {t["name"] for t in tools})
        sid = self.owner.api(self.agent + "/room", {"room": self.a, "role": "kp"})["activeSeat"]
        self.ready(self.a)
        self.owner.action(self.a, "ai.wake", {"seat": sid})
        turn = self.next_turn(self.a)
        self.assertNotIn("灯塔暗号", json.dumps(turn, ensure_ascii=False))
        self.assertEqual(turn["context"]["snapshot"]["library"]["index"][0]["path"], doc["path"])
        key = turn["key"]
        hit = self.tool("campaign_library", key=key, op="search", q="灯塔暗号")["items"][0]
        self.assertEqual((hit["id"], hit["offset"]), (doc["id"], 18000))
        result = subprocess.run(
            [*self.command, "library", "--exchange", str(self.exchange), "--key", key,
             "read", "--id", doc["id"], "--offset", "18000"],
            env=self.env, cwd=self.root, capture_output=True, encoding="utf-8", timeout=20,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout)["text"], "灯塔暗号：落潮见")
        self.assertIn("error", self.tool("campaign_library", key=key, op="read", id=doc["id"], room=self.b))
        sid = self.owner.api(self.agent + "/room", {"room": self.b, "role": "kp"})["activeSeat"]
        self.ready(self.b)
        self.assertIn("error", self.tool("campaign_library", key=key, op="read", id=doc["id"]))
        self.owner.action(self.b, "ai.wake", {"seat": sid})
        other = self.next_turn(self.b)
        self.assertNotIn("library", other["context"]["snapshot"])
        self.assertIn("error", self.tool("campaign_library", key=other["key"], op="read", id=doc["id"]))

    def test_downloaded_worker_mcp_pixels_and_legacy_client_notice(self):
        agent = self.owner.api("/api/agents", {"name": "Viewer", "requestId": uid()})
        self.start(agent)
        sid = self.move(self.a)
        self.ready(self.a)
        buf = io.BytesIO()
        rgb = (41, 186, 124)
        Image.new("RGB", (18, 24), rgb).save(buf, format="PNG")
        attachment = self.owner.api(
            f"/api/rooms/{self.a}/attachments",
            {"data": base64.b64encode(buf.getvalue()).decode("ascii"), "filename": "clue.png"},
        )["attachment"]
        eid = self.owner.action(self.a, "chat.send", {
            "attachments": [attachment["id"]], "mentions": [sid],
        })["id"]
        turn = self.next_turn(self.a)
        self.assertEqual(turn["job"]["text"], "")
        # Pre-media clients use the original authenticated next_turn envelope.
        descriptor = load_json(self.exchange / portable.ROUTE)
        descriptor.pop("media")
        with patch.object(portable.client, "load_json", return_value=descriptor):
            old = portable.exchange_tool(self.exchange, "next_turn", {})
        self.assertIn("升级桥接", old["job"]["text"])
        self.assertEqual(old["key"], turn["key"])
        for name, args in (
            ("next_turn", {}),
            ("read_image", {"eventId": eid, "attachmentId": attachment["id"]}),
        ):
            response = self.rpc("tools/call", {
                "name": name, "arguments": {"key": turn["key"], **args},
            })
            self.assertFalse(response.get("isError"))
            content = response["content"]
            self.assertNotIn("升级桥接", content[0]["text"])
            images = [part for part in content if part["type"] == "image"]
            self.assertEqual(len(images), 1)
            with Image.open(io.BytesIO(base64.b64decode(images[0]["data"]))) as decoded:
                self.assertEqual(decoded.size, (18, 24))
                self.assertEqual(decoded.convert("RGB").getpixel((3, 4)), rgb)
        self.assertEqual(self.tool("reply", key=turn["key"], text="Got it"), {"queued": True})

    def test_downloaded_worker_one_stdio_session_for_legacy_room_second_room_and_lounge(
        self,
    ):
        old_seat, old, shared = self.legacy_memory()
        agent = self.owner.api(
            "/api/agents",
            {"legacyRoom": self.a, "legacySeat": old_seat, "requestId": uid()},
        )
        report = self.start(agent)
        self.assertIn(
            "status", {item["name"] for item in self.rpc("tools/list")["tools"]}
        )
        self.assertEqual(self.move(self.a), old_seat)
        first_target = self.ready(self.a)
        self.assert_pair_preflight_preserves_worker()
        private_text = "First room only, secret tunnel under the ruins."
        private_memory = "A private inference about the tunnel."
        public_event = self.owner.action(
            self.a,
            "chat.send",
            {
                "channel": "ooc",
                "text": "Public character likes fireworks.",
                "mentions": [old_seat],
            },
        )["id"]
        public_turn = self.next_turn(self.a)
        self.assertEqual(public_turn["job"]["channel"], "ooc")
        self.assertEqual(
            self.tool(
                "reply",
                key=public_turn["key"],
                text="I remember the fireworks.",
                memory={
                    "persona": [
                        {"text": "An optional inference", "event": public_event}
                    ]
                },
            ),
            {"queued": True},
        )
        self.eventually(lambda: load_json(shared / "persona.json")["public_memories"])
        channel = self.owner.action(
            self.a, "thread.create", {"members": [old_seat], "name": "private team"}
        )["channel"]
        dm = self.owner.action(
            self.a, "chat.send", {"channel": channel, "text": private_text}
        )["id"]
        first = self.next_turn(self.a)
        self.assertIn(private_text, json.dumps(first))
        # The upgrade suite also runs this scenario using an actual previous
        # worker AND its old MCP client. Test the current reader against both
        # workers without sending new options to the old client's schema.
        reread = portable.exchange_tool(
            self.exchange,
            "next_turn",
            {"key": first["key"], "history": 0, "detail": True},
        )
        self.assertEqual(json.dumps(reread).count(private_text), 1)
        self.assertEqual(reread["context"]["snapshot"]["events"], [])
        self.assertEqual(reread["job"]["event"]["id"], dm)
        self.assertEqual(reread["target"], first["target"])
        self.assertEqual(first["context"]["campaign"]["notes"], "old room notebook")
        self.assertEqual(
            first["context"]["shared_persona"]["notes"], "portable public persona"
        )
        self.assertEqual(
            self.tool(
                "reply",
                key=first["key"],
                text="I will keep the clue private.",
                memory={
                    "campaign": [{"text": private_memory, "event": dm}],
                    "persona": [{"text": private_memory, "event": dm}],
                },
            ),
            {"queued": True},
        )
        self.eventually(lambda: load_json(old / "campaign.json")["facts"])
        self.eventually(
            lambda: any(
                event.get("text") == "I will keep the clue private."
                for event in self.owner.api(f"/api/rooms/{self.a}")["events"]
            )
        )
        self.owner.action(
            self.a,
            "chat.send",
            {"channel": channel, "text": "A second secret to cancel."},
        )
        stale = self.next_turn(self.a)

        second_seat = self.move(self.b)
        self.assertNotIn(private_text, json.dumps(self.tool("next_turn")))
        self.assertIn(
            "turn not active",
            self.tool("reply", key=stale["key"], text="Must not cross rooms.")["error"],
        )
        second_target = self.ready(self.b)
        self.assertGreater(second_target["generation"], first_target["generation"])
        self.owner.action(self.b, "ai.wake", {"seat": second_seat})
        second = self.next_turn(self.b)
        snapshot = second["context"]["snapshot"]
        self.assertEqual((snapshot["id"], snapshot["me"]["id"]), (self.b, second_seat))
        self.assertEqual(second["context"]["campaign"]["facts"], [])
        self.assertEqual(
            second["context"]["shared_persona"]["public_memories"][0]["text"],
            "Public character likes fireworks.",
        )
        self.assertNotIn(private_text, json.dumps(second))
        self.assertNotIn(private_memory, json.dumps(second))
        self.assertNotIn("old room notebook", json.dumps(second))
        self.assertEqual(
            load_json(old / "campaign.json")["facts"][0]["text"], private_memory
        )
        self.assertEqual(
            load_json(shared / "persona.json")["notes"], "portable public persona"
        )

        self.owner.action(self.b, "room.archive", {"archived": True})
        lounge = self.ready(LOUNGE)
        self.assertIn(
            "turn not active",
            self.tool("reply", key=second["key"], text="Too late.")["error"],
        )
        self.owner.action(LOUNGE, "ai.wake", {"seat": lounge["seat"]})
        last = self.next_turn(LOUNGE)
        self.assertEqual(last["context"]["snapshot"]["kind"], "lounge")
        self.assertEqual(last["job"]["channel"], "ooc")
        self.assertNotIn(private_text, json.dumps(last))
        self.assertEqual(self.worker.pid, report["pid"])
        self.assertIsNone(self.worker.poll())
        cli = subprocess.run(
            [*self.command, "status", "--exchange", str(self.exchange)],
            env=self.env,
            capture_output=True,
            encoding="utf-8",
            timeout=10,
        )
        self.assertEqual(cli.returncode, 0, cli.stderr)
        self.assertEqual(json.loads(cli.stdout)["target"], lounge)
        self.assertEqual(
            {path.name for path in self.exchange.iterdir()},
            {"portable.json", ".bridge.lock"},
        )
        snapshots = list(self.home.rglob("snapshot.json"))
        self.assertEqual(
            {load_json(path)["id"] for path in snapshots}, {self.a, self.b, LOUNGE}
        )

        self.owner.api(self.agent + "/disconnect", {})
        self.worker.wait(timeout=12)
        self.assertIn("offline", self.tool("status")["error"])

    def test_account_deletion_retires_only_its_worker_while_peer_holds_a_turn(self):
        from contextlib import closing

        import admin
        from storage import Database, new_password

        password = "this-temporary-site-only"
        with closing(Database(self.root / "site.sqlite3", existing_only=True)) as db:
            with db.transaction(True) as con:
                admin._local_create(con, {"name": "Test operator"}, "Site admin", new_password(password))
        root, guest = Player(self.origin), Player(self.origin)
        root.api("/api/login", {"name": "Site admin", "password": password})
        target = guest.api("/api/register", {"name": "Departing", "password": password})["user"]
        path = "/api/rooms/" + self.a
        guest.api("/api/join", {"invite": self.owner.api(path)["invite"]})
        current = self.owner.api("/api/agents", {"name": "Echo", "requestId": uid()})
        self.start(current)
        mine = self.move(self.a)
        self.ready(self.a)
        other = guest.api("/api/agents", {"name": "Echo", "requestId": uid()})
        agent = "/api/agents/" + other["id"]
        theirs = guest.api(agent + "/room", {"room": self.a})["activeSeat"]
        code = guest.api(agent + "/pair", {"requestId": uid()})["code"]
        peer = self.process([*self.command, "--server", self.origin, "--worker"])
        peer.stdin.write(code + "\n")
        peer.stdin.close()
        report = self.read(peer)
        self.assertEqual(report["target"]["seat"], theirs)
        memories = list(self.home.rglob("manifest.json"))
        self.assertTrue(any(load_json(f).get("seat") == theirs for f in memories))
        self.owner.action(self.a, "chat.send", {"text": "everyone", "mentions": [mine, theirs]})
        turn = self.next_turn(self.a)
        endpoint = "/api/admin/users/" + target["id"] + "/delete"
        root.api(endpoint, {"confirmName": target["name"], "impact": root.api(endpoint)["impact"]})
        peer.wait(timeout=15)
        self.assertIsNone(self.worker.poll())
        self.assertTrue(all(f.is_file() for f in memories))
        result = self.tool("reply", key=turn["key"], text="continued")
        self.assertEqual(result, {"queued": True})
        self.eventually(lambda: any(e["seat"] == mine and e["text"] == "continued"
                                    for e in self.owner.api(path)["events"]))
        self.owner.api(self.agent + "/disconnect", {})
        self.worker.wait(timeout=12)

    def test_master_card_follows_agent_without_repairing_or_uploading(self):
        card = self.home / "主卡 one.md"
        other = self.home / "主卡 two.txt"
        card.write_text("initial-local-personality", encoding="utf-8")
        other.write_text("replacement-local-personality", encoding="utf-8")
        agent = self.owner.api("/api/agents", {"name": "Guest", "requestId": uid()})
        report = self.start(agent, "--master-card", str(card))
        self.assertTrue(report["masterCard"]["loaded"])
        self.assertFalse(report["masterCard"]["documents"])
        self.assertIn("warning", report["masterCard"])
        self.assertNotIn(card.name, json.dumps(report, ensure_ascii=False))
        self.assertNotIn("initial-local-personality", json.dumps(report))

        def manage(*args):
            out = subprocess.run(
                [*self.command, "persona", "--exchange", str(self.exchange), *args],
                cwd=self.root,
                env=self.env,
                capture_output=True,
                text=True,
                encoding="utf-8",
                timeout=15,
            )
            self.assertEqual(out.returncode, 0, out.stderr)
            self.assertNotIn(str(self.home), out.stdout)
            return json.loads(out.stdout)["masterCard"]

        def play(room, seat, expected):
            self.owner.action(room, "ai.wake", {"seat": seat})
            turn = self.next_turn(room)
            if expected is None:
                self.assertNotIn("master_card", turn["context"])
            else:
                self.assertEqual(turn["context"]["master_card"]["text"], expected)
            spoken = "answer-" + uid()
            self.assertEqual(
                self.tool("reply", key=turn["key"], text=spoken), {"queued": True}
            )
            self.eventually(
                lambda: any(
                    e.get("text") == spoken
                    for e in self.owner.api(f"/api/rooms/{room}")["events"]
                )
            )
            view = json.dumps(self.owner.api(f"/api/rooms/{room}"), ensure_ascii=False)
            self.assertNotIn("local-personality", view)
            self.assertNotIn(card.name, view)

        seat = self.move(self.a)
        self.ready(self.a)
        play(self.a, seat, "initial-local-personality")
        card.write_text("updated-local-personality", encoding="utf-8")
        play(self.a, seat, "updated-local-personality")
        seat = self.move(self.b)
        self.ready(self.b)
        play(self.b, seat, "updated-local-personality")
        self.assertTrue(manage("--master-card", str(other))["loaded"])
        self.assertTrue(manage("--status")["loaded"])
        play(self.b, seat, "replacement-local-personality")
        self.assertFalse(manage("--clear")["bound"])
        play(self.b, seat, None)
        self.assertEqual(card.read_text(encoding="utf-8"), "updated-local-personality")
        self.assertEqual(other.read_text(encoding="utf-8"), "replacement-local-personality")
        self.assertIsNone(self.worker.poll())

    def test_changes_in_same_room_withdraw_cached_kp_context(self):
        agent = self.owner.api(
            "/api/agents", {"name": "Visiting keeper", "requestId": uid()}
        )
        self.owner.api(
            f"/api/agents/{agent['id']}/room", {"room": self.a, "role": "kp"}
        )
        self.start(agent)
        target = self.ready(self.a)
        descriptor = load_json(self.exchange / "portable.json")
        with self.assertRaises(AuthenticationError):
            connection.Client(
                descriptor["address"], authkey=b"unrelated local capability"
            )

        other = Player(self.origin)
        other.api(
            "/api/register",
            {"name": "Player under the keeper", "password": "test-only-password"},
        )
        room_path = f"/api/rooms/{self.a}"
        other.api("/api/join", {"invite": self.owner.api(room_path)["invite"]})
        self.owner.action(self.a, "room.settings", {"listen": "read"})
        channel = self.owner.action(
            self.a,
            "thread.create",
            {
                "members": [other.api(room_path)["me"]["id"]],
                "name": "Keeper can read initially",
            },
        )["channel"]
        private_text = "Only the original keeper can see the hidden alley."
        self.owner.action(
            self.a, "chat.send", {"channel": channel, "text": private_text}
        )
        self.owner.action(self.a, "ai.wake", {"seat": target["seat"]})
        old_turn = self.next_turn(self.a)
        expanded = self.tool("next_turn", key=old_turn["key"], history=64, detail=True)
        self.assertEqual(expanded["key"], old_turn["key"])
        self.assertNotIn(private_text, json.dumps(expanded))
        # Even a keeper's public MCP prompt omits unrelated threads. Check
        # revocation separately against the full, authenticated wake input.
        self.assertNotIn(private_text, json.dumps(old_turn))
        old_wake = portable.ipc_connection(
            self.exchange, "wake_poll", {"key": old_turn["key"]}
        )
        self.assertIn(private_text, json.dumps(old_wake["turn"]))

        self.owner.action(self.a, "seat.update", {"seat": target["seat"], "role": "pl"})
        self.assertNotIn(private_text, json.dumps(self.tool("next_turn")))
        reply = self.tool("reply", key=old_turn["key"], text="old permissions")
        self.assertIn("turn not active", reply["error"])
        self.assertEqual(self.ready(self.a)["generation"], target["generation"])
        self.owner.action(self.a, "ai.wake", {"seat": target["seat"]})
        new_turn = self.next_turn(self.a)
        self.assertNotEqual(old_turn["key"], new_turn["key"])
        self.assertNotIn(private_text, json.dumps(new_turn))
        new_wake = portable.ipc_connection(
            self.exchange, "wake_poll", {"key": new_turn["key"]}
        )
        self.assertEqual(new_wake["turn"]["key"], new_turn["key"])
        self.assertNotIn(private_text, json.dumps(new_wake["turn"]))


if __name__ == "__main__":
    unittest.main()
