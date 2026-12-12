"""Regression tests for the same memory at every external harness boundary."""

import copy
import json
import os
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest.mock import Mock, patch

from bridge import client, deepseek_qq, dsh, persona, wake_transports as wake
from integrations import mcp_stdio
from server import agent_download


def _ordinary_temp_parent():
    if os.name != "nt":
        return None
    repo = Path(__file__).resolve().parents[1]
    if not any(part.startswith(".") or part.lower() == "appdata" for part in repo.parts):
        return repo
    home = Path.home()
    if not any(part.startswith(".") or part.lower() == "appdata" for part in home.parts):
        return home
    return repo


class HarnessMemoryTests(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory(dir=_ordinary_temp_parent())
        self.addCleanup(scratch.cleanup)
        self.root = Path(scratch.name)
        env = patch.dict("os.environ", HOME=str(self.root), USERPROFILE=str(self.root))
        env.start()
        self.addCleanup(env.stop)
        self.exchange = self.root / "exchange"
        self.adapter = client.FileAdapter(self.exchange)
        cards = self.root / "cards"
        cards.mkdir()
        self.card_a = cards / "card-a.txt"
        self.card_b = cards / "card-b.txt"
        self.card_a.write_text("CARD_A owner instruction", encoding="utf-8")
        self.card_b.write_text("CARD_B replacement", encoding="utf-8")
        (cards / "attachment.txt").write_text("ATTACHMENT_SECRET", encoding="utf-8")
        (self.root / "AGENTS.md").write_text("HOST_CHAT_SECRET", encoding="utf-8")
        persona.configure(self.exchange, self.card_a)
        self.shared = client.SharedPersona(self.root / "shared", "owner-persona")
        self.shared.initialize()
        client.save_persona(
            self.shared.root, {"notes": "SHARED owner persona", "public_memories": []}
        )
        old = self.memory("old-room", "old-seat")
        old.sync(
            {
                "id": "old-room",
                "eventsComplete": True,
                "events": [
                    {"id": 1, "channel": "ic", "text": "OLD_ROOM public clue"},
                    {
                        "id": 2,
                        "channel": "dm/old",
                        "text": "OLD_ROOM private clue",
                        "knowers": ["old-seat", "kp"],
                    },
                ],
            },
            1,
        )
        client.append_model_memory(
            old,
            {"id": "old-job"},
            {
                "memory": {
                    "persona": [
                        {"event": 1, "text": "OLD public reflection"},
                        {"event": 2, "text": "OLD private inference"},
                    ]
                }
            },
        )
        self.memory_now = self.memory("current-room", "s")
        events = [
            {"id": 10, "channel": "ic", "text": "PUBLIC source"},
            {
                "id": 11,
                "channel": "dm/t",
                "text": "PRIVATE source",
                "knowers": ["s", "kp"],
            },
            {
                "id": 12,
                "channel": "dm/other",
                "text": "OTHER_DM secret",
                "knowers": ["s", "other"],
            },
            {"id": 13, "channel": "terminal/s", "text": "TERMINAL secret"},
            {"id": 14, "channel": "ic", "text": "HIDDEN original"},
            {"id": 15, "channel": "ic", "text": "EDITED original"},
            {"id": 16, "channel": "ic", "text": "NARROWED original"},
            {"id": 20, "channel": "ic", "text": "trigger", "seat": "kp"},
        ]
        snapshot = {
            "id": "current-room",
            "eventsComplete": True,
            "me": {
                "id": "s",
                "name": "Traveler",
                "role": "pl",
                "owner": "RAW_OWNER_SECRET",
            },
            "threads": [
                {"id": "t", "members": ["s", "kp"]},
                {"id": "other", "members": ["s", "other"]},
            ],
            "events": events,
            "controls": [{"text": "RAW_CONTROL_SECRET"}],
        }
        self.memory_now.sync(snapshot, 1)
        for event_id, value in (
            (10, "PUBLIC note"),
            (11, "PRIVATE note"),
            (12, "OTHER_DM note"),
            (14, "HIDDEN note"),
            (15, "EDITED note"),
            (16, "NARROWED note"),
        ):
            client.append_model_memory(
                self.memory_now,
                {"id": f"job-{event_id}"},
                {
                    "memory": {
                        kind: [{"event": event_id, "text": value}]
                        for kind in ("persona", "campaign")
                    }
                },
            )
        client.save_persona(
            self.memory_now.root,
            dict(
                client.load_json(self.memory_now.root / "persona.json"),
                notes="LOCAL persona notes",
            ),
        )
        campaign = client.load_json(self.memory_now.root / "campaign.json")
        client.atomic_json(
            self.memory_now.root / "campaign.json",
            dict(campaign, notes="CAMPAIGN notes"),
        )
        revised = copy.deepcopy(snapshot)
        revised["events"][4]["hidden"] = True
        revised["events"][5]["text"] = "EDITED replacement"
        revised["events"][6]["knowers"] = ["s"]
        # Push the source events out of Memory.context's recent window: notebook
        # proofs, rather than host chat history, must preserve eligible notes.
        revised["events"].extend(
            {"id": i, "channel": "ic", "text": "filler"} for i in range(100, 620)
        )
        self.memory_now.sync(revised, 2)
        self.context = self.memory_now.context()
        self.job = {
            "id": "current-job",
            "seat": "s",
            "channel": "ic",
            "text": "trigger",
            "event": {"id": 20, "channel": "ic", "text": "trigger", "seat": "kp"},
            "step": 0,
            "expires": time.time() + 60,
            "wakeReason": "mention",
            "wakeBy": "human",
        }

    def memory(self, room, seat):
        root = self.root / ("memory-" + room)
        root.mkdir()
        memory = client.Memory(root)
        memory.initialize(
            {"room": room, "owner": "owner", "seat": seat, "persona": "p"}
        )
        memory.shared = self.shared
        return memory

    def publish(self):
        self.adapter.sync_active([self.job])
        self.assertIsNone(self.adapter.respond(self.job, self.context))
        return self.adapter.exchange_key(self.job)

    def check_material(self, obj, card="CARD_A owner instruction"):
        context = obj["context"]
        self.assertEqual(context["master_card"]["text"], card)
        self.assertIsInstance(context["master_card"]["documents"], bool)
        self.assertEqual(context["shared_persona"]["notes"], "SHARED owner persona")
        self.assertEqual(context["persona"]["notes"], "LOCAL persona notes")
        self.assertEqual(context["campaign"]["notes"], "CAMPAIGN notes")
        for book, field in (("persona", "growth"), ("campaign", "facts")):
            self.assertEqual([v["text"] for v in context[book][field]], ["PUBLIC note"])
        self.assertEqual(
            [v["text"] for v in context["shared_persona"]["public_memories"]],
            ["OLD public reflection", "PUBLIC note"],
        )
        data = json.dumps(obj, ensure_ascii=False)
        for secret in (
            "PRIVATE",
            "OTHER_DM",
            "TERMINAL",
            "HIDDEN",
            "EDITED original",
            "EDITED note",
            "NARROWED",
            "OLD private inference",
            "RAW_OWNER_SECRET",
            "RAW_CONTROL_SECRET",
            "ATTACHMENT_SECRET",
            "HOST_CHAT_SECRET",
            "_memory_sources",
            "_card_revision",
            "fingerprint",
            "knowers",
        ):
            self.assertNotIn(secret, data)
        self.assertNotIn(json.dumps(str(self.root), ensure_ascii=False)[1:-1], data)

    def test_all_harnesses_receive_same_safe_memory(self):
        key = self.publish()
        request = client.load_json(self.exchange / (key + ".request.json"))
        self.check_material(request)
        turn = mcp_stdio.next_wake(self.exchange, key=key)
        peer = Mock()
        peer.prompt.return_value = json.dumps({"text": "ok"})
        dsh._answer(peer, wake._prompt(turn, omit_trigger=True))
        self.check_material(
            json.loads(peer.prompt.call_args.args[0].rsplit("\n", 1)[1])
        )
        captured = {}

        def process(command, workspace, cancel, *, prompt, timeout):
            captured["prompt"] = json.loads(prompt)
            self.assertEqual(list(Path(workspace).iterdir()), [])
            self.assertIn("--ignore-user-config", command)
            self.assertIn("--ephemeral", command)
            self.assertIn("project_doc_max_bytes=0", command)
            result = Path(command[command.index("--output-last-message") + 1])
            result.write_text(json.dumps({"text": "ok"}), encoding="utf-8")
            return 0, b'{"type":"turn.completed"}\n', b""

        with (
            patch.object(wake, "_find_codex", return_value="fake-codex"),
            patch.object(wake, "_run_process", side_effect=process),
        ):
            wake._codex({}, turn, None)
        self.check_material(captured["prompt"])
        qq = deepseek_qq.public_material(turn)
        self.check_material(qq)
        qq_card = qq["context"]["master_card"]
        self.assertFalse(qq_card["documents"])
        self.assertIn("QQ", qq_card["warning"])
        self.assertIn("不能读取附档", qq_card["warning"])
        self.assertNotIn("已有只读权限", qq_card["warning"])
        self.assertIn("已有只读权限", request["context"]["master_card"]["warning"])

        bundle = self.root / "agent.pyz"
        bundle.write_bytes(agent_download()[0])
        output = subprocess.check_output(
            [
                sys.executable,
                "-I",
                str(bundle),
                "next-turn",
                "--exchange",
                str(self.exchange),
                "--key",
                key,
                "--detail",
            ],
            cwd=self.root,
            timeout=15,
        )
        self.check_material(json.loads(output))
        messages = [
            {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "initialize",
                "params": {"protocolVersion": "2025-11-25"},
            },
            {
                "jsonrpc": "2.0",
                "id": 2,
                "method": "tools/call",
                "params": {
                    "name": "next_turn",
                    "arguments": {"key": key, "detail": True},
                },
            },
        ]
        script = Path(mcp_stdio.__file__).resolve()
        output = subprocess.run(
            [sys.executable, "-I", str(script), "--exchange", str(self.exchange)],
            input="".join(json.dumps(m) + "\n" for m in messages),
            text=True,
            capture_output=True,
            cwd=self.root,
            timeout=15,
            check=True,
        )
        result = json.loads(output.stdout.splitlines()[-1])["result"]
        self.assertFalse(result.get("isError", False), result)
        self.check_material(json.loads(result["content"][0]["text"]))

        requests = []

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                requests.append(body)
                answer = (
                    {"choices": [{"message": {"content": "ok"}}]}
                    if "messages" in body
                    else {"ok": True}
                )
                data = json.dumps(answer).encode()
                self.send_response(200)
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(thread.join, 5)
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        url = f"http://127.0.0.1:{server.server_port}/"
        wake.dispatch({"agent": "webhook", "url": url}, turn)
        notification = requests[-1]
        self.assertEqual(notification["key"], key)
        self.assertNotIn("CARD_A", json.dumps(notification))
        self.check_material(
            mcp_stdio.tool(
                self.exchange,
                "next_turn",
                {"key": notification["key"], "detail": True},
                require_live=True,
            )
        )
        original = copy.deepcopy(self.context)
        enriched = persona.enrich(self.context, self.exchange)
        self.assertIsNot(enriched, self.context)
        self.assertEqual(self.context, original)
        client.HTTPAdapter(url, "synthetic-model").respond(self.job, enriched)
        self.check_material(json.loads(requests[-1]["messages"][0]["content"]))

    def test_persona_restoration_and_harness_switch(self):
        key = self.publish()
        self.check_material(
            mcp_stdio.tool(self.exchange, "next_turn", {"key": key, "detail": True})
        )
        persona.configure(self.exchange, self.card_b)
        # A published turn is immutable, even after the binding is replaced.
        self.check_material(
            mcp_stdio.tool(self.exchange, "next_turn", {"key": key, "detail": True})
        )
        self.job["id"] = "next-b"
        key = self.publish()
        self.check_material(
            mcp_stdio.tool(self.exchange, "next_turn", {"key": key, "detail": True}),
            "CARD_B replacement",
        )
        persona.configure(self.exchange, self.card_a)
        self.job["id"] = "next-a"
        key = self.publish()
        turn = mcp_stdio.next_wake(self.exchange, key=key)
        self.check_material(deepseek_qq.public_material(turn))
        self.check_material(
            mcp_stdio.tool(self.exchange, "next_turn", {"key": key, "detail": True})
        )

    def test_private_audience_and_terminal_do_not_reveal_other_threads(self):
        from bridge import turn_context

        context = persona.enrich(self.context, self.exchange)
        private = copy.deepcopy(self.job)
        private.update(
            channel="dm/t",
            text="private trigger",
            event={
                "id": 21,
                "channel": "dm/t",
                "text": "private trigger",
                "knowers": ["s", "kp"],
                "seat": "kp",
            },
        )
        projected = turn_context.project(
            {"job": private, "context": context}, {"detail": True}
        )
        for book, field in (("persona", "growth"), ("campaign", "facts")):
            notes = [v["text"] for v in projected["context"][book][field]]
            self.assertEqual(notes, ["PUBLIC note", "PRIVATE note"])
        data = json.dumps(projected)
        for secret in (
            "OTHER_DM",
            "TERMINAL",
            "HIDDEN",
            "EDITED note",
            "NARROWED",
            "fingerprint",
            "_memory_sources",
        ):
            self.assertNotIn(secret, data)
        terminal = copy.deepcopy(self.job)
        terminal.update(
            channel="terminal/s",
            text="local trigger",
            event={"id": 22, "channel": "terminal/s", "text": "local trigger"},
        )
        projected = turn_context.project(
            {"job": terminal, "context": context}, {"detail": True}
        )
        self.assertNotIn("OTHER_DM", json.dumps(projected))
        self.assertNotIn("PRIVATE note", json.dumps(projected))
        with self.assertRaises(ValueError):
            turn_context.validate_memory(
                terminal, context, {"persona": [{"event": 10, "text": "x"}]}
            )


if __name__ == "__main__":
    unittest.main()
