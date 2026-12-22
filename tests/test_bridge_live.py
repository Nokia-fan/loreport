"""End-to-end bridge tests against the actual server and an isolated local model."""

import json
import base64
import io
import tempfile
import threading
import time
import unittest
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch

import room
import room_runtime
from bridge import client
from integrations import mcp_stdio
from bridge.client import (
    BridgeError,
    FileAdapter,
    HostPolicy,
    HTTPAdapter,
    HTTPFailure,
    Memory,
    Server,
    atomic_json,
    process_once,
)
from server import make_server
from storage import load_room
from test_room import Player


class ModelHandler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        assert "tools" not in body
        result = json.dumps(
            {"choices": [{"message": {"content": "本机模型的回复"}}]},
            ensure_ascii=False,
        ).encode()
        self.send_response(200)
        self.send_header("Content-Length", str(len(result)))
        self.end_headers()
        self.wfile.write(result)


class LiveBridgeTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.http = make_server("127.0.0.1", 0, self.root / "server.sqlite")
        thread = threading.Thread(target=self.http.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(thread.join)
        self.addCleanup(self.http.server_close)
        self.addCleanup(self.http.shutdown)
        self.app = self.http.app
        origin = "http://127.0.0.1:" + str(self.http.server_port)
        self.browser = Player(origin)
        self.owner = self.browser.api(
            "/api/register", {"name": "KP", "password": "fixture-password"}
        )["user"]
        with self.app.db.transaction(True) as con:
            self.room_id = room.create(con, self.owner, {"name": "test"})["id"]
            state = load_room(con, self.room_id)
            self.kp = next(iter(state["seats"]))
            result = self.app.action(
                con,
                state,
                state["seats"][self.kp],
                {
                    "op": "seat.add",
                    "id": "create-ai",
                    "data": {"name": "Bot", "persona": "persona"},
                },
            )
            self.seat, self.credential = result["seat"], result["credential"]
        self.server = Server(origin)
        self.identity = self.server.identify(self.credential)
        self.memory = Memory(self.root / "memory")
        self.memory.root.mkdir()
        self.memory.initialize(self.identity)
        self.server.connect(self.credential, self.memory.manifest())
        self.policy = HostPolicy({})

    def human(self, op, data):
        with self.app.db.transaction(True) as con:
            state = load_room(con, self.room_id)
            return self.app.action(
                con,
                state,
                state["seats"][self.kp],
                {"op": op, "data": data, "id": uuid.uuid4().hex},
            )

    def wake(self):
        self.human("ai.wake", {"seat": self.seat})
        return self.server.state()["jobs"][0]

    def library_fixture(self):
        route = "/api/rooms/" + self.room_id + "/library"
        raw = ("海浪" * 12000 + "约定灯号 蓝绿红").encode()
        body = {"version": "0", "files": [{"path": "港口/秘密.md", "base64": base64.b64encode(raw).decode()}]}
        inventory = self.browser.api(route + "/import", body)
        self.human("seat.update", {"seat": self.seat, "role": "kp"})
        return route, inventory["version"], inventory["files"][0]["id"]

    def test_review_receipts_for_wrong_id_and_stale_archive(self):
        self.human("seat.update", {"seat": self.seat, "role": "kp"})
        self.human("room.settings", {"cardApproval": True})
        player = Player(self.browser.base)
        player.api("/api/register", {"name": "船长", "password": "fixture-password"})
        rid = self.room_id
        path = "/api/rooms/" + rid
        player.api("/api/join", {"invite": self.browser.api(path)["invite"]})
        player.action(rid, "game.card_create", {"name": "水手"})
        card = player.api(path)["game"]["cards"][0]
        req = player.action(rid, "game.card_sync", {
            "base": card["archiveVersion"], "archive": {"经历": "未经审核的档案"},
        })["requestId"]
        self.human("game.change", {
            "card": card["id"], "change": {"kind": "archive", "key": "经历", "value": "新档案"},
        })
        job = self.wake()
        with self.assertRaises(HTTPFailure) as exc:
            self.server.action("game.review", {"id": card["id"], "approve": True},
                               "wrong-id", job=job["id"])
        self.assertEqual(exc.exception.status, 400)
        self.assertIn("申请", exc.exception.review_reason)
        adapter = FileAdapter(self.root / "exchange")

        def sync():
            process_once(self.server, self.memory, adapter, self.owner["id"], self.policy)

        sync()
        turn = mcp_stdio.tool(adapter.root, "next_turn", {})
        self.assertIn("未经审核的档案", json.dumps(turn, ensure_ascii=False))
        mcp_stdio.tool(adapter.root, "reply", {
            "key": turn["key"], "text": "错误的提前确认",
            "intents": [{"op": "game.review", "data": {"requestId": req, "approved": True}}],
        })
        sync()
        sync()
        follow = mcp_stdio.tool(adapter.root, "next_turn", {})
        receipt = follow["job"]["action_receipts"][0]
        self.assertFalse(receipt["ok"])
        self.assertIn("版本", receipt["error"])
        mcp_stdio.tool(adapter.root, "reply", {"key": follow["key"], "text": "档案已变更，请重新提交"})
        sync()
        state = player.api(path)
        self.assertEqual(state["game"]["requests"][0]["status"], "pending")
        self.assertEqual(state["game"]["cards"][0]["archive"]["经历"], "新档案")
        self.assertEqual([e["text"] for e in state["events"] if e["seat"] == self.seat
                          and e["channel"] == "ic"], ["档案已变更，请重新提交"])

    def test_final_review_step_does_not_claim_cancelled_edits_were_approved(self):
        self.human("seat.update", {"seat": self.seat, "role": "kp"})
        self.human("room.settings", {"cardApproval": True})
        player = Player(self.browser.base)
        rid = self.room_id
        path = "/api/rooms/" + rid
        player.api("/api/register", {"name": "水手", "password": "fixture-password"})
        player.api("/api/join", {"invite": self.browser.api(path)["invite"]})
        player.action(rid, "game.card_create", {"name": "旧卡"})
        card = player.api("/api/characters", {
            "name": "新卡", "status": "ready", "ruleset": player.api(path)["ruleset"], "core": {"HP": 15},
        })["card"]
        preview = player.api(path + "/card-import/preview", {"characterId": card["id"]})
        replace = player.action(rid, "game.card_import", {
            "characterId": card["id"], "replace": True,
            "expectedExistingDigest": preview["existingCard"]["digest"],
        })["requestId"]
        edit = player.action(rid, "game.change", {
            "change": {"kind": "core", "key": "HP", "value": 1},
        })["requestId"]
        self.wake()
        adapter = FileAdapter(self.root / "exchange")
        with patch.object(client, "MAX_STEPS", 1):
            process_once(self.server, self.memory, adapter, self.owner["id"], self.policy)
            turn = mcp_stdio.tool(adapter.root, "next_turn", {})
            mcp_stdio.tool(adapter.root, "reply", {
                "key": turn["key"], "text": "已全部通过",
                "intents": [{"op": "game.review", "data": {"ids": [replace, edit], "approve": True}}],
            })
            process_once(self.server, self.memory, adapter, self.owner["id"], self.policy)
        state = player.api(path)
        statuses = {r["id"]: r["status"] for r in state["game"]["requests"]}
        self.assertEqual(statuses, {replace: "approved", edit: "cancelled"})
        self.assertEqual(state["game"]["cards"][0]["core"]["HP"], 15)
        replies = [e["text"] for e in state["events"] if e["seat"] == self.seat and e["channel"] == "ic"]
        self.assertEqual(len(replies), 1)
        self.assertIn("未全部完成", replies[0])

    def test_library_probe_rechecks_role_job_and_version(self):
        route, version, fid = self.library_fixture()
        self.assertNotIn("library", self.server.state()["view"])
        job = self.wake()
        view = self.server.state()["view"]
        read = {"op": "read", "id": fid, "offset": 24000}
        def fetch(snapshot, jid):
            return self.server.library_query(snapshot, jid, read, "probe")

        self.assertEqual(fetch(view, job["id"])["text"], "约定灯号 蓝绿红")
        self.assertEqual(self.server.state()["view"]["revision"], view["revision"])
        with self.assertRaises(HTTPFailure):
            fetch(view, "nonexistent")
        inventory = self.browser.api(route + "/update", {
            "id": fid, "version": version, "current": True, "pinned": True,
            "kind": "chapter", "summary": "灯塔",
        })
        current = self.server.state()
        new_job = current["jobs"][0]["id"]
        self.assertNotEqual(new_job, job["id"])
        self.assertEqual(current["view"]["library"]["index"][0]["summary"], "灯塔")
        self.assertEqual(len(current["view"]["library"]["excerpts"][0]["text"]), 512)
        with self.assertRaises(HTTPFailure):
            fetch(view, job["id"])
        with self.assertRaises(HTTPFailure):
            fetch(current["view"], job["id"])
        self.assertEqual(fetch(current["view"], new_job)["text"], "约定灯号 蓝绿红")
        self.human("seat.update", {"seat": self.seat, "role": "pl"})
        self.assertNotIn("library", self.server.state()["view"])
        with self.assertRaises(HTTPFailure):
            fetch(current["view"], new_job)
        self.human("seat.update", {"seat": self.seat, "role": "kp"})
        job = self.wake()
        current = self.server.state()
        self.browser.api(route + "/delete", {"id": fid, "version": inventory["version"]})
        self.assertNotIn("library", self.server.state()["view"])
        with self.assertRaises(HTTPFailure):
            fetch(current["view"], job["id"])

    def test_cached_library_turn_is_checked_before_the_next_sync(self):
        route, version, fid = self.library_fixture()
        self.browser.api(route + "/update", {
            "id": fid, "version": version, "current": False, "pinned": True,
            "kind": "chapter", "summary": "灯塔",
        })
        self.human("chat.send", {"channel": "ic", "text": "问路", "mentions": [self.seat]})
        adapter = FileAdapter(self.root / "exchange")
        process_once(self.server, self.memory, adapter, self.owner["id"], self.policy)
        turn = mcp_stdio.tool(adapter.root, "next_turn", {})
        key = turn["key"]
        library = turn["context"]["snapshot"]["library"]
        self.assertEqual(len(library["excerpts"][0]["text"]), 512)
        self.assertTrue(mcp_stdio.next_wake(adapter.root, key=key))
        manifest = client.load_json(adapter.root / "active.json")
        job = turn["job"]["id"]
        proof = manifest["libraryValidation"]["proofs"][job]
        self.assertNotIn(proof, json.dumps(turn))
        self.assertNotIn(self.server.lease, json.dumps(manifest))
        with patch.object(client, "request_json", side_effect=client.TransportError("offline")):
            self.assertIsNone(mcp_stdio.next_wake(adapter.root, key=key))
        changed = dict(manifest, libraryValidation={"site": self.server.base, "proofs": {job: "0" * 64}})
        atomic_json(adapter.root / "active.json", changed)
        self.assertEqual(mcp_stdio.tool(adapter.root, "next_turn", {}), {"waiting": True})
        atomic_json(adapter.root / "active.json", manifest)
        self.assertTrue(mcp_stdio.next_wake(adapter.root, key=key))
        self.browser.api(route + "/delete", {"id": fid, "version": library["version"]})
        # No new process_once: even the still-live local exchange must not serve this.
        self.assertEqual(mcp_stdio.tool(adapter.root, "next_turn", {"key": key}), {"waiting": True})
        self.assertIsNone(mcp_stdio.next_wake(adapter.root, key=key))
        with self.assertRaises(ValueError):
            mcp_stdio.tool(adapter.root, "reply", {"key": key, "text": "旧版本"})
        self.assertFalse((adapter.root / (key + ".response.json")).exists())

    def test_library_turn_refreshes_after_another_seat_changes_access(self):
        self.library_fixture()
        other = self.human("seat.add", {"name": "同行", "persona": "导游"})["seat"]
        self.wake()
        adapter = FileAdapter(self.root / "exchange")

        def sync():
            process_once(self.server, self.memory, adapter, self.owner["id"], self.policy)
            return mcp_stdio.tool(adapter.root, "next_turn", {})

        initial = sync()
        self.human("seat.update", {"seat": other, "role": "assistant", "permissions": ["modules"]})
        self.assertEqual(mcp_stdio.tool(adapter.root, "next_turn", {}), {"waiting": True})
        refreshed = sync()
        self.assertEqual(refreshed["job"]["id"], initial["job"]["id"])
        self.assertNotEqual(refreshed["key"], initial["key"])
        self.assertEqual(mcp_stdio.tool(adapter.root, "next_turn", {"key": initial["key"]}), {"waiting": True})

    def test_library_cached_query_rejects_revoked_lease(self):
        self.library_fixture()
        self.wake()
        adapter = FileAdapter(self.root / "exchange")

        def sync():
            process_once(self.server, self.memory, adapter, self.owner["id"], self.policy)

        sync()
        initial = mcp_stdio.tool(adapter.root, "next_turn", {})
        mcp_stdio.tool(adapter.root, "reply", {
            "key": initial["key"], "text": "查阅", "continue": True,
            "intents": [{"op": "library.query", "data": {"op": "search", "q": "约定灯号"}}],
        })
        sync()
        sync()
        turn = mcp_stdio.tool(adapter.root, "next_turn", {})
        self.assertIn("蓝绿红", json.dumps(turn["job"]["action_receipts"], ensure_ascii=False))
        self.server.connect(self.credential, self.memory.manifest())
        self.assertEqual(mcp_stdio.tool(adapter.root, "next_turn", {}), {"waiting": True})

    def test_library_two_read_batches_survive_fresh_codex_processes(self):
        from bridge import wake_transports as wake

        _, _, fid = self.library_fixture()
        self.wake()
        adapter = FileAdapter(self.root / "exchange", strict_access=True)

        def sync():
            process_once(self.server, self.memory, adapter, self.owner["id"], self.policy)

        sync()
        for offset in (0, 24000):
            turn = mcp_stdio.next_wake(adapter.root)
            self.assertNotIn("previousLibraryReads", json.loads(wake._prompt(turn))["context"])
            mcp_stdio.tool(adapter.root, "reply", {
                "key": turn["key"], "text": "查阅", "continue": True,
                "intents": [{"op": "library.query", "data": {
                    "op": "read", "id": fid, "offset": offset, "limit": 10,
                }}],
            })
            sync()
            sync()
        final = mcp_stdio.next_wake(adapter.root)
        for prompt in (json.loads(wake._prompt(final)), mcp_stdio.tool(adapter.root, "next_turn", {})):
            self.assertEqual(prompt["context"]["previousLibraryReads"][0]["text"], "海浪" * 5)
            self.assertEqual(prompt["job"]["action_receipts"][0]["result"]["text"], "约定灯号 蓝绿红")
        self.human("seat.update", {"seat": self.seat, "role": "pl"})
        self.assertIsNone(mcp_stdio.next_wake(adapter.root))

    def test_library_loopback_model_search_read_reply_is_private(self):
        _, _, fid = self.library_fixture()
        self.wake()
        prompts = []

        class Reader(ModelHandler):
            def do_POST(self):
                request = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                prompts.append(json.loads(request["messages"][0]["content"]))
                if len(prompts) == 1:
                    data = {"op": "search", "q": "约定灯号"}
                elif len(prompts) == 2:
                    hit = prompts[-1]["job"]["action_receipts"][0]["result"]["items"][0]
                    data = {"op": "read", "id": hit["id"], "offset": hit["offset"]}
                else:
                    data = None
                message = {"text": "船长点亮了信号灯。"} if data is None else {
                    "text": "查阅中", "continue": True,
                    "intents": [
                        {"op": "library.query", "data": data},
                        {"op": "chat.send", "data": {"channel": "ic", "text": "不应发布"}},
                    ],
                }
                body = json.dumps({"choices":[{"message":{"content":json.dumps(message)}}]}).encode()
                self.send_response(200)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

        model = ThreadingHTTPServer(("127.0.0.1", 0), Reader)
        thread = threading.Thread(target=model.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(thread.join, 5)
        self.addCleanup(model.server_close)
        self.addCleanup(model.shutdown)
        adapter = HTTPAdapter(f"http://127.0.0.1:{model.server_port}/v1/chat/completions", "local-test")
        for _ in range(3):
            process_once(self.server, self.memory, adapter, self.owner["id"], self.policy)
        self.assertEqual(len(prompts), 3)
        self.assertIn("library.query", prompts[0]["instruction"])
        self.assertIn("Final step", prompts[2]["instruction"])
        self.assertNotIn("蓝绿红", json.dumps(prompts[0], ensure_ascii=False))
        read = prompts[-1]["job"]["action_receipts"][0]["result"]
        self.assertEqual((read["id"], read["text"]), (fid, "约定灯号 蓝绿红"))
        events = self.server.state()["view"]["events"]
        self.assertEqual([e["text"] for e in events if e["seat"] == self.seat], ["船长点亮了信号灯。"])
        with self.app.db.transaction() as con:
            self.assertFalse(con.execute("SELECT 1 FROM receipts WHERE result LIKE '%蓝绿红%'").fetchone())

    def test_library_refreshes_pending_file_turn_and_preserves_committed_actions(self):
        route, version, fid = self.library_fixture()
        self.human("seat.update", {"seat": self.seat, "role": "assistant", "permissions": ["modules"]})
        self.wake()
        adapter = FileAdapter(self.root / "exchange")

        def sync():
            process_once(self.server, self.memory, adapter, self.owner["id"], self.policy)
            return mcp_stdio.tool(adapter.root, "next_turn", {})

        initial = sync()
        self.assertEqual(initial["context"]["snapshot"]["library"]["version"], version)
        new = self.browser.api(route + "/update", {
            "id": fid, "version": version, "current": True, "pinned": False,
            "kind": "chapter", "summary": "只供主持",
        })
        current = sync()
        self.assertNotEqual(initial["key"], current["key"])
        self.assertEqual(current["context"]["snapshot"]["library"]["version"], new["version"])
        self.assertTrue(mcp_stdio.tool(adapter.root, "next_turn", {"key":initial["key"]})["waiting"])
        private = client.edit_memory(self.memory, self.memory.root, "memory.read", {"path": "snapshot.json"})
        self.assertNotIn("library", json.loads(private))
        self.assertIn("library", self.memory.context()["snapshot"])
        # An already committed roll must not be replayed by changing the job ID.
        self.server.action("game.roll", {"expression": "1d6"}, "first-roll", job=current["job"]["id"])
        from urllib.error import HTTPError

        with self.assertRaises(HTTPError) as exc:
            self.browser.api(route + "/delete", {"id": fid, "version": new["version"]})
        self.assertEqual(exc.exception.code, 400)
        self.assertEqual(self.browser.api(route), new)
        self.assertEqual(self.server.state()["jobs"][0]["id"], current["job"]["id"])
        mcp_stdio.tool(adapter.root, "reply", {"key": current["key"], "text": "已查阅"})
        self.assertTrue(sync()["waiting"])
        self.assertEqual(len(self.server.state()["view"]["game"]["rolls"]), 1)

    def test_library_large_index_search_and_pins_stay_bounded(self):
        route, version, _ = self.library_fixture()
        files = [{"path": f"地理/海图{i:03}.md", "base64": base64.b64encode(
            ("浪" * 900 + f"灯号{i:03}").encode()).decode()} for i in range(200)]
        inventory = self.browser.api(route + "/import", {"files": files, "version": version})
        for i in range(5):
            inventory = self.browser.api(route + "/update", {
                "id": inventory["files"][i]["id"], "version": inventory["version"],
                "current": i == 4, "pinned": i < 4, "kind": "world", "summary": "海" * 300,
            })
        job = self.wake()
        view = self.server.state()["view"]
        preview = view["library"]
        self.assertEqual(len(preview["excerpts"]), 5)
        self.assertLessEqual(len(json.dumps(preview, ensure_ascii=False, separators=(",",":")).encode()), 20480)
        self.assertTrue(preview["more"])
        self.assertNotIn("海图199", json.dumps(preview, ensure_ascii=False))
        hit = self.server.library_query(view, job["id"], {"op":"search","q":"灯号199"}, "search")["items"][0]
        self.assertEqual(hit["path"], "地理/海图199.md")

    def test_terminal_file_turn_keeps_only_the_current_seat_job(self):
        adapter = FileAdapter(self.root / "exchange")
        channel = "terminal/" + self.seat
        marker = "private-runtime-message"
        pub = self.human("chat.send", {"channel": "ic", "text": "public"})["id"]
        source = self.human("chat.send", {"channel": channel, "text": marker})["id"]

        def sync():
            process_once(
                self.server, self.memory, adapter, self.owner["id"], self.policy
            )

        sync()
        offered = mcp_stdio.tool(adapter.root, "next_turn", {})
        key = offered["key"]
        request = client.load_json(adapter.root / (key + ".request.json"))
        for value in (offered, request):
            job = value["job"]
            self.assertEqual(job["id"], source)
            self.assertEqual(job["channel"], channel)
            self.assertEqual(job["text"], marker)
            self.assertEqual(job["event"]["id"], source)
            self.assertEqual(job["event"]["seat"], self.kp)
            self.assertNotIn("text", job["event"])
            self.assertNotIn(marker, json.dumps(value["context"]))
            self.assertNotIn("terminal/", json.dumps(value["context"]))
        self.assertIsNone(mcp_stdio.next_wake(adapter.root))
        self.assertFalse(
            any(
                marker in p.read_text(encoding="utf-8")
                for p in (adapter.root / ".authority").glob("*.json")
            )
        )
        memory = {"campaign": [{"event": pub, "text": marker}]}
        with self.assertRaisesRegex(ValueError, "terminal"):
            mcp_stdio.tool(
                adapter.root, "reply", {"key": key, "text": "ok", "memory": memory}
            )
        with self.assertRaisesRegex(BridgeError, "terminal"):
            client.append_model_memory(self.memory, offered["job"], {"memory": memory})
        client.atomic_json(
            adapter.root / (key + ".response.json"),
            {"text": "private response", "memory": memory},
        )
        sync()
        self.assertEqual(self.memory.terminal_turns, {})
        for path in self.memory.root.rglob("*.json"):
            self.assertNotIn("private response", path.read_text(encoding="utf-8"))
            self.assertNotIn(marker, path.read_text(encoding="utf-8"))
        sync()
        self.assertFalse(list(adapter.root.rglob(key + "*")))
        self.assertTrue(
            any(
                item.get("text") == "private response"
                for item in self.browser.api("/api/rooms/" + self.room_id)["controls"]
            )
        )
        self.assertFalse(
            any(
                marker in path.read_text(encoding="utf-8")
                for path in self.memory.root.rglob("*.json")
            )
        )

    def test_dm_cannot_publish_memories_using_public_citations(self):
        adapter = FileAdapter(self.root / "exchange")
        public = [
            self.human("chat.send", {"channel": name, "text": "public"})["id"]
            for name in ("ic", "ooc")
        ]
        channel = self.human("thread.create", {"members": [self.seat]})["channel"]
        secret = "private inference that must not receive a public label"
        self.human("chat.send", {"channel": channel, "text": "私聊调查"})

        def sync():
            process_once(
                self.server, self.memory, adapter, self.owner["id"], self.policy
            )

        sync()
        turn = mcp_stdio.tool(adapter.root, "next_turn", {})
        self.assertEqual(turn["job"]["channel"], channel)
        for event_id in public:
            for kind in ("campaign", "persona"):
                payload = {
                    "key": turn["key"],
                    "text": "received",
                    "memory": {kind: [{"event": event_id, "text": secret}]},
                }
                with self.assertRaisesRegex(ValueError, "audience"):
                    mcp_stdio.tool(adapter.root, "reply", payload)
                with self.assertRaisesRegex(BridgeError, "audience"):
                    client.append_model_memory(self.memory, turn["job"], payload)
        # A direct file reply still delivers the speech, but cannot write the proposal.
        client.atomic_json(
            adapter.root / (turn["key"] + ".response.json"),
            {
                "text": "received",
                "memory": {"campaign": [{"event": public[0], "text": secret}]},
            },
        )
        sync()
        sync()
        self.assertEqual(self.memory.context()["campaign"]["facts"], [])
        self.assertEqual(self.memory.context()["persona"].get("growth", []), [])
        self.wake()
        sync()
        public_turn = mcp_stdio.tool(adapter.root, "next_turn", {"detail": True})
        self.assertEqual(public_turn["job"]["channel"], "ic")
        self.assertNotIn(secret, json.dumps(public_turn))

    def test_terminal_continuation_retries_in_memory_only(self):
        adapter = FileAdapter(self.root / "exchange")
        channel = "terminal/" + self.seat
        self.human("chat.send", {"channel": channel, "text": "runtime question"})

        def sync():
            process_once(
                self.server, self.memory, adapter, self.owner["id"], self.policy
            )

        sync()
        first = mcp_stdio.tool(adapter.root, "next_turn", {})
        mcp_stdio.tool(
            adapter.root,
            "reply",
            {"key": first["key"], "text": "runtime pending", "continue": True},
        )
        sync()
        sync()
        followup = mcp_stdio.tool(adapter.root, "next_turn", {})
        self.assertNotEqual(first["key"], followup["key"])
        self.assertEqual(followup["job"]["step"], 1)
        self.assertEqual(followup["job"]["channel"], channel)
        self.assertTrue(self.memory.terminal_turns)
        self.assertFalse(
            any(
                "runtime pending" in path.read_text(encoding="utf-8")
                for path in self.memory.root.rglob("*.json")
            )
        )
        mcp_stdio.tool(
            adapter.root, "reply", {"key": followup["key"], "text": "runtime done"}
        )
        sync()
        self.assertEqual(self.memory.terminal_turns, {})
        records = self.browser.api("/api/rooms/" + self.room_id)["controls"]
        self.assertEqual(sum(r.get("text") == "runtime done" for r in records), 1)
        self.assertFalse(any(r.get("text") == "runtime pending" for r in records))

    def test_file_mcp_continue_cites_trigger_and_queues_once(self):
        adapter = FileAdapter(self.root / "exchange")
        channel = self.human("thread.create", {"members": [self.seat]})["channel"]
        trigger = self.human("chat.send", {"channel": channel, "text": "铜铃声"})["id"]

        def sync():
            process_once(
                self.server, self.memory, adapter, self.owner["id"], self.policy
            )

        sync()
        first = mcp_stdio.tool(adapter.root, "next_turn", {"history": 0})
        self.assertEqual(first["job"]["event"]["id"], trigger)
        self.assertEqual(first["context"]["snapshot"]["events"], [])
        proposal = {
            "key": first["key"],
            "text": "等待裁定",
            "continue": True,
            "memory": {"campaign": [{"event": trigger, "text": "铃响"}]},
            "intents": [
                {
                    "op": "game.roll",
                    "data": {"expression": "1d100", "visibility": "self_gm"},
                }
            ],
        }
        for _ in range(2):
            self.assertEqual(
                mcp_stdio.tool(adapter.root, "reply", proposal), {"queued": True}
            )
        sync()
        sync()
        following = mcp_stdio.tool(adapter.root, "next_turn", {})
        self.assertNotEqual(following["key"], first["key"])
        self.assertEqual(following["job"]["step"], 1)
        (receipt,) = following["job"]["action_receipts"]
        (roll,) = self.server.state()["view"]["game"]["rolls"]
        self.assertEqual(receipt["result"]["total"], roll["total"])
        self.assertEqual(receipt["result"]["id"], roll["id"])
        self.assertEqual(receipt["result"]["expression"], "1d100")
        (fact,) = self.memory.context()["campaign"]["facts"]
        self.assertEqual(fact["source"]["event"], trigger)
        self.assertEqual(set(fact["knowers"]), {self.kp, self.seat})
        # A raw file client cannot sneak an invalid citation past MCP validation.
        client.atomic_json(
            adapter.root / (following["key"] + ".response.json"),
            {
                "text": "我听见了",
                "memory": {"campaign": [{"event": "bad", "text": "伪造"}]},
            },
        )
        sync()
        sync()
        self.assertEqual(len(self.memory.context()["campaign"]["facts"]), 1)
        events = self.server.state()["view"]["events"]
        self.assertEqual(
            [e["channel"] for e in events if e["text"] == "我听见了"], [channel]
        )
        self.assertFalse(any(e["text"] == "等待裁定" for e in events))

    def test_loopback_model_builds_and_uses_a_tactical_scene(self):
        from test_auto_host import player
        from test_media import make_png

        prompts = []
        uploader = player(self.browser, self.room_id)
        base = "/api/rooms/" + self.room_id + "/tactical-assets?kind="
        pictures = {}
        for kind, label in (("background", "码头"), ("token", "守卫"), ("terrain", "木栅")):
            response = uploader.api(base + kind, {
                "data": base64.b64encode(make_png()).decode("ascii"), "filename": label,
            })
            pictures[kind] = response["id"]

        class Mapper(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_POST(self):
                request = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                prompt = json.loads(request["messages"][0]["content"])
                prompts.append(prompt)
                view = prompt["context"]["snapshot"]
                if len(prompts) == 1:
                    art = {a["kind"]: a["id"] for a in view["tacticalAssets"]}
                    reply = {"text": "布置栈道", "continue": True, "intents": [
                        {"op": "scene.tactical", "data": {
                            "version": 1, "name": "栈道", "rows": ["..P...", "......", "......"],
                            "theme": art["background"],
                            "legend": {"P": {"kind": "cover", "name": "木栅", "art": art["terrain"]}},
                            "tokens": [{"initiative": view["game"]["initiative"][0]["id"],
                                        "at": "A1", "art": "archer"},
                                       {"name": "守卫", "at": "E1", "size": 2, "art": art["token"]}],
                            "fog": False, "activate": True,
                        }},
                    ]}
                else:
                    scene = view["scene"]
                    actor, guard = scene["tokens"]
                    sid = scene["id"]
                    reply = {"text": "木栅倒下，弓手走上栈道。", "intents": [
                        {"op": "scene.settings", "data": {"scene": sid, "tiles": {"C1": "."}}},
                        {"op": "scene.move", "data": {"scene": sid, "id": actor["id"], "to": "C1"}},
                        {"op": "game.roll", "data": {"expression": "1d20", "tactical": {
                            "scene": sid, "actor": actor["id"], "mode": "ranged",
                            "target": guard["id"], "to": guard["at"],
                        }}},
                    ]}
                body = json.dumps({"choices": [{"message": {"content": json.dumps(reply)}}]}).encode()
                self.send_response(200)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

        self.human("seat.update", {"seat": self.seat, "role": "kp"})
        self.human("game.unit", {"id": "archer", "name": "弓手"})
        self.wake()
        model = ThreadingHTTPServer(("127.0.0.1", 0), Mapper)
        thread = threading.Thread(target=model.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(thread.join, 5)
        self.addCleanup(model.server_close)
        self.addCleanup(model.shutdown)
        adapter = HTTPAdapter(f"http://127.0.0.1:{model.server_port}/v1/chat/completions", "local-test")
        for _ in range(2):
            process_once(self.server, self.memory, adapter, self.owner["id"], self.policy)
        self.assertEqual(len(prompts), 2)
        self.assertIn("scene.tactical", prompts[0]["context"]["tacticalGuide"])
        for prompt in prompts:
            assets = prompt["context"]["snapshot"]["tacticalAssets"]
            self.assertEqual({item["kind"]: item["id"] for item in assets}, pictures)
            self.assertTrue(all(set(a) == {"name", "id", "kind"} for a in assets))
            self.assertNotIn("/tactical-assets/", str(prompt))
        self.assertEqual(prompts[1]["context"]["snapshot"]["scene"]["tactical"]["rows"][0], "..P...")
        self.assertEqual(prompts[1]["context"]["snapshot"]["scene"]["tactical"]["legend"]["P"]["art"],
                         pictures["terrain"])
        view = self.server.state()["view"]
        scene, = view["scenes"]["items"]
        self.assertEqual(scene["tactical"]["theme"], pictures["background"])
        self.assertEqual(scene["tokens"][1]["art"], pictures["token"])
        self.assertEqual(scene["tactical"]["rows"][0], "......")
        self.assertEqual(scene["tokens"][0]["at"], "C1")
        roll, = view["game"]["rolls"]
        self.assertEqual(scene["effects"][0]["roll"], roll["id"])

    def test_tactical_failure_reaches_the_model_and_cannot_publish_false_success(self):
        self.human("seat.update", {"seat": self.seat, "role": "kp"})
        self.wake()
        adapter = HTTPAdapter("http://127.0.0.1:8099/unused", "fake")
        invalid = {"op": "scene.tactical", "data": {
            "version": 1, "name": "临时试验", "rows": ["..", ".."],
            "tokens": [{"name": "守卫", "at": "A1", "hidden": True}],
        }}
        wrong = {"op": "scene.create", "data": {"kind": "map", "rows": ["..", ".."], "name": "地图"}}
        for step in range(3):
            answer = {"text": "战场已经创建", "intents": [wrong if step == 0 else invalid],
                      "continue": step < 2}
            with patch.object(HTTPAdapter, "respond", autospec=True, return_value=answer) as respond:
                process_once(self.server, self.memory, adapter, self.owner["id"], self.policy)
            if step:
                receipt, = respond.call_args.args[1]["action_receipts"]
                self.assertFalse(receipt["ok"])
                self.assertIn("scene.tactical", receipt["error"])
                if step == 2:
                    self.assertIn("hidden", receipt["error"])
        final = self.server.state()["view"]
        self.assertFalse(final["scenes"]["items"])
        messages = [e["text"] for e in final["events"] if e.get("seat") == self.seat]
        self.assertEqual(len(messages), 1)
        self.assertIn("未通过校验", messages[0])
        self.assertNotIn("战场已经创建", messages[0])

    def test_invalid_tactical_create_and_missing_retirement_bindings_do_not_claim_success(self):
        self.human("seat.update", {"seat": self.seat, "role": "kp"})
        self.human("game.unit", {"id": "guard", "name": "守卫"})
        self.human("scene.tactical", {
            "name": "桥头", "version": 1, "rows": ["..", ".."],
            "tokens": [{"at": "A1", "initiative": "guard"}],
        })
        adapter = HTTPAdapter("http://127.0.0.1:8099/unused", "fake")
        for intent in ({"op": "game.unit_remove", "data": {"id": "guard"}},
                       {"op": "scene.tactical"}):
            self.wake()
            with patch.object(HTTPAdapter, "respond", autospec=True, return_value={
                "text": "操作已经完成", "intents": [intent],
            }):
                process_once(self.server, self.memory, adapter, self.owner["id"], self.policy)
            view = self.server.state()["view"]
            self.assertEqual(len(view["game"]["initiative"]), 1)
            self.assertEqual(len(view["scenes"]["items"]), 1)
            self.assertEqual(len(view["scenes"]["items"][0]["tokens"]), 1)
            self.assertIn("未通过校验", view["events"][-1]["text"])

    def test_loopback_model_closing_intent_archives_after_prose(self):
        closing = "火种归位，调查结束。"

        class ClosingModel(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_POST(self):
                request = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                prompt = json.loads(request["messages"][0]["content"])
                assert prompt["job"]["channel"] == "ic"
                message = json.dumps({
                    "text": closing,
                    "intents": [{"op": "room.archive", "data": {"archived": True}}],
                }, ensure_ascii=False)
                body = json.dumps({"choices": [{"message": {"content": message}}]}).encode()
                self.send_response(200)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

        self.human("seat.update", {"seat": self.seat, "role": "kp"})
        self.wake()
        model = ThreadingHTTPServer(("127.0.0.1", 0), ClosingModel)
        thread = threading.Thread(target=model.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(thread.join, 5)
        self.addCleanup(model.server_close)
        self.addCleanup(model.shutdown)
        adapter = HTTPAdapter(f"http://127.0.0.1:{model.server_port}/v1/chat/completions", "local-test")
        process_once(self.server, self.memory, adapter, self.owner["id"], self.policy)
        state = self.server.state()
        self.assertTrue(state["view"]["archived"])
        self.assertEqual(state["jobs"], [])
        last_two = state["view"]["events"][-2:]
        self.assertEqual(last_two[0]["text"], closing)
        self.assertTrue(last_two[1]["text"].startswith("战役已封存"))
        for mode in ("full", "story"):
            report = self.browser.api(f"/api/rooms/{self.room_id}/export?mode={mode}")
            self.assertIn(closing.encode(), report)

    def test_invalid_credential_and_handover(self):
        with self.assertRaises(HTTPFailure) as bad:
            self.server.identify("not-a-valid-seat-token")
        self.assertEqual(bad.exception.status, 401)
        other = Server(self.server.base)
        from bridge.client import BridgeError

        with self.assertRaises(BridgeError):
            other.connect(self.credential, dict(self.memory.manifest(), seat="wrong"))
        self.assertEqual(self.server.state()["view"]["me"]["id"], self.seat)
        other.connect(self.credential, self.memory.manifest())
        with self.assertRaises(HTTPFailure):
            self.server.state()
        self.assertEqual(other.state()["view"]["me"]["id"], self.seat)

    def test_file_http_swap_freeze_and_idempotent_reply(self):
        adapter = FileAdapter(self.root / "exchange")
        job = self.wake()
        process_once(self.server, self.memory, adapter, self.owner["id"], self.policy)
        request = next(adapter.root.glob("*.request.json"))
        atomic_json(
            request.with_name(request.name.replace(".request.json", ".response.json")),
            {"text": "文件工具的回复"},
        )
        self.human("room.settings", {"frozen": True})
        process_once(self.server, self.memory, adapter, self.owner["id"], self.policy)
        self.assertFalse(list(adapter.root.glob("*.request.json")))
        self.assertFalse(
            any(
                e.get("text") == "文件工具的回复"
                for e in self.server.state()["view"]["events"]
            )
        )
        self.human("room.settings", {"frozen": False})
        # Wake again if freezing canceled the original in-flight job.
        jobs = self.server.state()["jobs"]
        if not jobs:
            job = self.wake()
        process_once(self.server, self.memory, adapter, self.owner["id"], self.policy)
        request = next(adapter.root.glob("*.request.json"))
        atomic_json(
            request.with_name(request.name.replace(".request.json", ".response.json")),
            {"text": "文件工具的回复"},
        )
        process_once(self.server, self.memory, adapter, self.owner["id"], self.policy)
        self.server.action(
            "bridge.reply",
            {
                "job": str(job["id"]),
                "text": "文件工具的回复",
                "channel": job["channel"],
            },
            "job:" + str(job["id"]),
        )
        self.assertEqual(
            sum(
                e.get("text") == "文件工具的回复"
                for e in self.server.state()["view"]["events"]
            ),
            1,
        )
        model = ThreadingHTTPServer(("127.0.0.1", 0), ModelHandler)
        thread = threading.Thread(target=model.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(thread.join)
        self.addCleanup(model.server_close)
        self.addCleanup(model.shutdown)
        replacement = Server(self.server.base)
        replacement.connect(self.credential, self.memory.manifest())
        with self.assertRaises(HTTPFailure):
            self.server.state()
        self.server = replacement
        self.wake()
        process_once(
            self.server,
            self.memory,
            HTTPAdapter(
                "http://127.0.0.1:" + str(model.server_port) + "/v1/chat/completions",
                "test",
            ),
            self.owner["id"],
            self.policy,
        )
        self.assertTrue(
            any(
                e.get("text") == "本机模型的回复"
                for e in self.server.state()["view"]["events"]
            )
        )

    def test_private_relay_and_card_conflict(self):
        self.human(
            "game.card_create", {"id": self.seat, "seat": self.seat, "name": "Bot"}
        )
        self.human(
            "control.request",
            {
                "seat": self.seat,
                "operation": "memory.write",
                "path": "campaign.json",
                "content": '{"notes":"unique-private-test"}',
            },
        )
        process_once(
            self.server,
            self.memory,
            FileAdapter(self.root / "exchange"),
            self.owner["id"],
            self.policy,
        )
        self.assertEqual(
            json.loads(
                (self.memory.root / "campaign.json").read_text(encoding="utf-8")
            )["notes"],
            "unique-private-test",
        )
        self.assertNotIn(
            "unique-private-test",
            (self.memory.root / "snapshot.json").read_text(encoding="utf-8"),
        )
        with self.app.db.transaction() as con:
            for table in ("rooms", "events", "receipts", "corrections"):
                self.assertNotIn(
                    "unique-private-test",
                    str([tuple(row) for row in con.execute("SELECT * FROM " + table)]),
                )
        card_path = next((self.memory.root / "cards").glob("*.json"))
        card = json.loads(card_path.read_text(encoding="utf-8"))
        card["archive"]["background"] = "local change"
        atomic_json(card_path, card)
        self.human(
            "game.change",
            {
                "card": self.seat,
                "change": {
                    "kind": "archive",
                    "key": "background",
                    "value": "remote change",
                },
            },
        )
        process_once(
            self.server,
            self.memory,
            FileAdapter(self.root / "exchange"),
            self.owner["id"],
            self.policy,
        )
        self.assertEqual(
            json.loads(card_path.read_text(encoding="utf-8"))["archive"]["background"],
            "local change",
        )
        self.assertTrue(list((self.memory.root / "card-conflicts").glob("*.json")))

    def test_offline_card_upload_waits_for_kp_and_deduplicates(self):
        self.human(
            "game.card_create", {"id": self.seat, "seat": self.seat, "name": "Bot"}
        )
        self.human(
            "game.change",
            {
                "card": self.seat,
                "change": {"kind": "appearance", "value": "Brown coat"},
            },
        )
        self.human(
            "game.change",
            {"card": self.seat, "change": {"kind": "status", "name": "Ready"}},
        )
        adapter = FileAdapter(self.root / "exchange")
        process_once(self.server, self.memory, adapter, self.owner["id"], self.policy)
        path = next((self.memory.root / "cards").glob("*.json"))
        card = json.loads(path.read_text(encoding="utf-8"))
        self.assertEqual(card["name"], "Bot")
        self.assertEqual(card["appearance"], "Brown coat")
        self.assertEqual(card["statuses"][0]["name"], "Ready")
        card["archive"]["background"] = "offline edit"
        card["name"] = "untrusted local override"
        card["statuses"] = []
        atomic_json(path, card)
        process_once(self.server, self.memory, adapter, self.owner["id"], self.policy)
        process_once(self.server, self.memory, adapter, self.owner["id"], self.policy)
        game = self.server.state()["view"]["game"]
        requests = [
            r
            for r in game["requests"]
            if r["status"] == "pending" and r["change"]["kind"] == "archive_sync"
        ]
        self.assertEqual(len(requests), 1)
        restored = json.loads(path.read_text(encoding="utf-8"))
        self.assertEqual(restored["name"], "Bot")
        self.assertEqual(restored["statuses"][0]["name"], "Ready")
        self.human("game.review", {"id": requests[0]["id"], "approve": True})
        process_once(self.server, self.memory, adapter, self.owner["id"], self.policy)
        self.assertEqual(
            json.loads(path.read_text(encoding="utf-8"))["archive"]["background"],
            "offline edit",
        )

    def test_cli_missing_path_reports_handover_and_reuses_registration(self):
        credential = self.human("seat.key", {"seat": self.seat})["credential"]
        profile = self.root / "profile"
        args = [
            "--server",
            self.server.base,
            "--credential-stdin",
            "--adapter-dir",
            str(self.root / "exchange-cli"),
            "--once",
        ]
        with patch.object(Path, "home", return_value=profile):
            with patch("sys.stdin", io.StringIO(credential + "\n")):
                with self.assertRaisesRegex(BridgeError, "no registered memory"):
                    client.main(args)
            with self.app.db.transaction() as con:
                self.assertEqual(
                    load_room(con, self.room_id)["seats"][self.seat]["status"],
                    "handover",
                )
            with patch("sys.stdin", io.StringIO(credential + "\n")):
                self.assertEqual(
                    client.main(args + ["--memory", str(self.memory.root)]), 0
                )
            self.human("chat.send", {"channel": "ic", "text": "catch up during swap"})
            with patch("sys.stdin", io.StringIO(credential + "\n")):
                self.assertEqual(client.main(args), 0)
        self.assertIn(
            "catch up during swap",
            (self.memory.root / "snapshot.json").read_text(encoding="utf-8"),
        )
        manifest = json.loads(
            (self.root / "exchange-cli" / "active.json").read_text(encoding="utf-8")
        )
        self.assertEqual(manifest["seat"]["seat"], self.seat)
        self.assertEqual(manifest["active"], [])

    def test_paged_history_restarts_after_role_revocation(self):
        self.human("seat.update", {"seat": self.seat, "role": "kp"})
        with self.app.db.transaction(True) as con:
            state = load_room(con, self.room_id)
            channel = "page-test-thread"
            state["threads"][channel] = {
                "id": channel,
                "members": [self.kp],
                "name": "private catchup",
            }
            commands = room.Commands(con, state, state["seats"][self.kp])
            commands.record(
                state["seats"][self.kp],
                "dm/" + channel,
                "private marker",
                audience=[self.kp, self.seat],
            )
            for index in range(510):
                commands.record(
                    state["seats"][self.kp], "ooc", "page item " + str(index)
                )
            from storage import save

            save(con, state)
        requested = []
        actual_request = client.request_json

        def revoke_mid_sync(url, *args, **kwargs):
            requested.append(url)
            if (
                "/api/bridge/events?" in url
                and sum("/api/bridge/events?" in item for item in requested) == 1
            ):
                self.human("room.settings", {"listen": "off"})
            return actual_request(url, *args, **kwargs)

        with patch.object(client, "request_json", revoke_mid_sync):
            result = self.server.state()
        self.assertEqual(
            len([item for item in requested if item.endswith("/api/bridge/state")]), 2
        )
        self.assertEqual(
            sum(
                item["text"].startswith("page item ")
                for item in result["view"]["events"]
            ),
            510,
        )
        self.assertTrue(result["view"]["eventsComplete"])
        self.assertFalse(
            any(item["text"] == "private marker" for item in result["view"]["events"])
        )

    def test_kp_recovers_combat_setup_without_repeating_successful_rolls(self):
        from bridge import wake_transports

        self.human("seat.update", {"seat": self.seat, "role": "kp"})
        self.wake()
        adapter = HTTPAdapter("http://127.0.0.1:8099/unused", "fake")

        def step(reply):
            with patch.object(HTTPAdapter, "respond", autospec=True, return_value=reply) as respond:
                process_once(self.server, self.memory, adapter, self.owner["id"], self.policy)
            return respond.call_args.args[1]

        turn = json.loads(wake_transports._prompt({
            "job": {"channel": "ic", "event": {"id": 1}}, "context": {"snapshot": self.server.state()["view"]},
        }))
        self.assertIn("game.unit_batch", turn["context"]["combatGuide"])
        self.assertIn("context.combatGuide", wake_transports._codex_instructions(turn))
        step({"text": "先攻", "continue": True, "intents": [
            {"op": "game.combat.start", "data": {"round": 1, "participants": []}},
            {"op": "game.roll", "data": {"expression": "1d20+1"}},
            {"op": "game.roll", "data": {"expression": "1d20+1"}},
        ]})
        view = self.server.state()["view"]
        scores = [r["total"] for r in view["game"]["rolls"]]
        self.assertEqual(len(scores), 2)
        self.assertEqual(view["game"]["mode"], "free")
        job = step({"text": "建立顺序", "continue": True, "intents": [
            {"op": "game.unit_batch", "data": {"units": [
                {"name": "玩家", "seat": self.kp, "score": 24},
                {"name": "甲", "score": scores[0]}, {"name": "乙", "score": scores[1]},
            ]}},
        ]})
        refused, first, second = job["action_receipts"]
        self.assertFalse(refused["ok"])
        self.assertIn("game.unit_batch", refused["error"])
        self.assertEqual([first["result"]["total"], second["result"]["total"]], scores)
        job = step({"text": "开始第一轮", "intents": [
            {"op": "game.mode", "data": {"mode": "combat"}},
            {"op": "game.next", "data": {}},
        ]})
        self.assertTrue(job["action_receipts"][0]["ok"])
        game = self.server.state()["view"]["game"]
        self.assertEqual((game["mode"], game["round"]), ("combat", 1))
        self.assertEqual(game["current"], game["initiative"][0]["id"])
        self.assertEqual([u["score"] for u in game["initiative"]], [24, *sorted(scores, reverse=True)])
        self.assertEqual(len(game["rolls"]), 2)

    def test_structured_continuation_crosses_adapters_with_authoritative_receipts(self):
        self.human(
            "game.card_create", {"id": self.seat, "seat": self.seat, "name": "Bot"}
        )
        job = self.wake()
        adapter = FileAdapter(self.root / "exchange-continuation")
        process_once(self.server, self.memory, adapter, self.owner["id"], self.policy)
        # A player turn now binds the server-approved card revision. File
        # writers must use the advertised key rather than reconstructing it.
        turn = mcp_stdio.tool(adapter.root, "next_turn", {})
        self.assertEqual(turn["job"]["id"], job["id"])
        key = turn["key"]
        self.assertNotEqual(key, client.turn_key(job))
        atomic_json(
            adapter.root / (key + ".response.json"),
            {
                "text": "private intermediate text",
                "intents": [
                    {"op": "game.roll", "data": {"expression": "1d6"}},
                    {"op": "host.read", "data": {"path": "anything"}},
                ],
                "continue": True,
            },
        )
        process_once(self.server, self.memory, adapter, self.owner["id"], self.policy)
        self.assertFalse((adapter.root / (key + ".request.json")).exists())
        self.assertEqual(
            json.loads((adapter.root / "active.json").read_text())["active"],
            [adapter.exchange_key(dict(job, step=1))],
        )
        self.assertFalse(
            any(
                e.get("text") == "private intermediate text"
                for e in self.server.state()["view"]["events"]
            )
        )
        with patch.object(
            HTTPAdapter, "respond", autospec=True, return_value={"text": "final answer"}
        ) as respond:
            process_once(
                self.server,
                self.memory,
                HTTPAdapter("http://127.0.0.1:8099/unused", "fake"),
                self.owner["id"],
                self.policy,
            )
        next_job = respond.call_args.args[1]
        self.assertEqual(next_job["step"], 1)
        receipt, refused = next_job["action_receipts"]
        self.assertEqual((receipt["op"], receipt["ok"]), ("game.roll", True))
        self.assertIsInstance(receipt["result"], dict)
        self.assertFalse(refused["ok"])
        self.assertEqual(
            sum(
                e.get("text") == "final answer"
                for e in self.server.state()["view"]["events"]
            ),
            1,
        )

    def test_map_is_authorized_and_old_copy_deleted_when_access_is_removed(self):
        visible = self.human("scene.create", {"kind": "map", "name": "Visible"})["id"]
        hidden = self.human(
            "scene.create", {"kind": "map", "name": "Keeper only", "visibility": []}
        )["id"]
        with self.assertRaisesRegex(BridgeError, "not visible"):
            client.acquire_map(self.server, self.memory, hidden)
        result = client.acquire_map(self.server, self.memory, visible)
        self.assertEqual(result.read_bytes()[:8], b"\x89PNG\r\n\x1a\n")
        info = json.loads(
            (self.memory.root / "latest-map.json").read_text(encoding="utf-8")
        )
        self.assertEqual((info["scene"], info["projection"]["unit"]), (visible, "m"))
        self.human("scene.settings", {"scene": visible, "visibility": []})
        process_once(
            self.server,
            self.memory,
            FileAdapter(self.root / "exchange-map"),
            self.owner["id"],
            self.policy,
        )
        self.assertFalse(result.exists())

    def test_control_requires_current_lease_after_public_confirmation(self):
        host = self.root / "approved-files"
        host.mkdir()
        target = host / "approved.txt"
        target.write_text("unchanged", encoding="utf-8")
        self.human(
            "control.request",
            {
                "seat": self.seat,
                "channel": "ic",
                "operation": "host.write",
                "path": "approved.txt",
                "content": "changed",
            },
        )

        def revoke_on_confirmation(details):
            self.assertEqual(details["content"], "changed")
            self.human("seat.key", {"seat": self.seat})
            return True

        policy = HostPolicy(
            {
                "root": str(host),
                "files": {"approved.txt": ["write"]},
                "confirm_private": False,
            },
            revoke_on_confirmation,
        )
        with self.assertRaises(HTTPFailure) as unavailable:
            process_once(
                self.server,
                self.memory,
                FileAdapter(self.root / "exchange-revoked"),
                self.owner["id"],
                policy,
            )
        self.assertEqual(unavailable.exception.status, 401)
        self.assertEqual(target.read_text(encoding="utf-8"), "unchanged")
        self.assertFalse((self.memory.root / "control-receipts.json").exists())

    def test_draft_continuation_only_returns_staged_receipt_until_review(self):
        self.human(
            "game.card_create", {"id": self.seat, "seat": self.seat, "name": "Bot"}
        )
        self.human("seat.update", {"seat": self.seat, "draft": True})
        self.wake()
        adapter = HTTPAdapter("http://127.0.0.1:8099/unused", "fake")
        model_results = [
            {
                "text": "draft intermediate",
                "intents": [{"op": "game.roll", "data": {"expression": "1d6"}}],
                "continue": True,
            },
            {"text": "draft final"},
        ]
        with patch.object(
            HTTPAdapter, "respond", autospec=True, side_effect=model_results
        ) as respond:
            process_once(
                self.server, self.memory, adapter, self.owner["id"], self.policy
            )
            self.assertEqual(self.server.state()["view"]["game"]["rolls"], [])
            process_once(
                self.server, self.memory, adapter, self.owner["id"], self.policy
            )
            receipt = respond.call_args.args[1]["action_receipts"][0]
        self.assertEqual(receipt["result"], {"staged": True})
        with self.app.db.transaction() as con:
            state = load_room(con, self.room_id)
            drafts = room.project(con, state, state["seats"][self.kp])["drafts"]
            self.assertEqual(len(drafts), 1)
            self.assertEqual(drafts[0]["text"], "draft final")
        self.assertEqual(self.server.state()["view"]["game"]["rolls"], [])
        self.human("ai.draft", {"id": drafts[0]["id"], "approve": True})
        self.assertEqual(len(self.server.state()["view"]["game"]["rolls"]), 1)

    def test_long_thinking_http_model_stays_online_past_presence_ttl(self):
        model_started = threading.Event()
        release_model = threading.Event()
        fenced_reply = (
            "```json\n"
            + json.dumps(
                {
                    "text": "我掀开帷幕查看。",
                    "aside": "希望别触发机关",
                    "intents": [{"op": "game.roll", "data": {"expression": "1d100"}}],
                },
                ensure_ascii=False,
            )
            + "\n```"
        )

        class LongThinkingModel(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_POST(self):
                _ = self.rfile.read(int(self.headers["Content-Length"]))
                model_started.set()
                release_model.wait(timeout=5)
                body = json.dumps(
                    {"choices": [{"message": {"content": fenced_reply}}]},
                    ensure_ascii=False,
                ).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

        model = ThreadingHTTPServer(("127.0.0.1", 0), LongThinkingModel)
        model_thread = threading.Thread(target=model.serve_forever, daemon=True)
        model_thread.start()
        self.addCleanup(model_thread.join, 5)
        self.addCleanup(model.server_close)
        self.addCleanup(model.shutdown)

        def seat_status():
            view = self.browser.api(f"/api/rooms/{self.room_id}")
            return next(
                item["status"] for item in view["seats"] if item["id"] == self.seat
            )

        with patch.object(room_runtime, "PRESENCE_TTL", 0.35):
            room_state = self.app.runtime.rooms
            with room_state._lock:
                room_state._presence.clear()
                room_state._next_purge = 0
            # Re-establish presence under the short TTL before waking the AI seat.
            self.server.state()
            self.wake()
            adapter = HTTPAdapter(
                f"http://127.0.0.1:{model.server_port}/v1/chat/completions",
                "qwen-thinking",
            )
            errors = []

            def run_turn():
                try:
                    process_once(
                        self.server,
                        self.memory,
                        adapter,
                        self.owner["id"],
                        self.policy,
                        heartbeat_interval=0.08,
                    )
                except BaseException as exc:
                    errors.append(exc)

            worker = threading.Thread(target=run_turn, daemon=True)
            worker.start()
            try:
                self.assertTrue(model_started.wait(timeout=5))
                # Wait past PRESENCE_TTL while the model is still thinking.
                time.sleep(0.55)
                self.assertEqual(seat_status(), "thinking")
            finally:
                release_model.set()
                worker.join(timeout=5)
            self.assertEqual(errors, [])
            self.assertEqual(seat_status(), "online")
            view = self.browser.api(f"/api/rooms/{self.room_id}")
            self.assertEqual(len(view["game"]["rolls"]), 1)
            self.assertTrue(
                any(
                    event.get("text") == "我掀开帷幕查看。（希望别触发机关）"
                    for event in view["events"]
                )
            )
            # Once the bridge stops sending heartbeats, presence still expires normally.
            time.sleep(0.45)
            self.assertEqual(seat_status(), "offline")


if __name__ == "__main__":
    unittest.main()
