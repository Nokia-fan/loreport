import json
import os
import tempfile
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from bridge.client import (
    BridgeError,
    FileAdapter,
    HostPolicy,
    HTTPAdapter,
    HTTPFailure,
    Memory,
    Server,
    SharedPersona,
    append_model_memory,
    archive_hash,
    atomic_json,
    directory_lock,
    heartbeat_keepalive,
    memory_control,
    parse_model_response,
    process_once,
    sync_cards,
)


class FakeServer:
    def __init__(self):
        self.actions = []
        self.since = []

    def state(self, since=None):
        self.since.append(since)
        return {
            "view": {"events": [{"id": "e1", "text": "hello"}]},
            "cursor": 4,
            "jobs": [{"id": "j1", "channel": "ic", "text": "roll"}],
            "control": [],
        }

    def action(self, op, data, identifier, job=None):
        self.actions.append((op, data, identifier, job))
        return {}


class BridgeTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.memory = Memory(self.root / "memory")
        self.memory.root.mkdir()
        self.identity = {"room": "r", "seat": "s", "persona": "p", "owner": "u"}
        self.memory.initialize(self.identity)

    def test_handover_requires_matching_manifest_and_no_overwrite(self):
        self.assertTrue(self.memory.matches(self.identity))
        self.assertFalse(self.memory.matches(dict(self.identity, seat="other")))
        with self.assertRaises(BridgeError):
            self.memory.initialize(self.identity)
        with directory_lock(self.memory.root):
            with self.assertRaises(BridgeError):
                with directory_lock(self.memory.root):
                    pass

    def test_replayed_incremental_events_are_deduplicated(self):
        self.memory.sync({"events": [{"id": "a"}]}, 1)
        self.memory.sync({"events": [{"id": "a"}, {"id": "b"}]}, 2)
        snapshot = json.loads(
            (self.memory.root / "snapshot.json").read_text(encoding="utf-8")
        )
        self.assertEqual([e["id"] for e in snapshot["events"]], ["a", "b"])

    def test_file_adapter_and_idempotent_reprocessing(self):
        adapter = FileAdapter(self.root / "exchange")
        server = FakeServer()
        policy = HostPolicy({})
        process_once(server, self.memory, adapter, "admin", policy)
        request = next((self.root / "exchange").glob("*.request.json"))
        response = request.with_name(
            request.name.replace(".request.json", ".response.json")
        )
        atomic_json(
            response,
            {
                "text": "I try",
                "intents": [{"op": "game.roll", "data": {"expression": "1d20"}}],
            },
        )
        process_once(server, self.memory, adapter, "admin", policy)
        process_once(server, self.memory, adapter, "admin", policy)
        self.assertEqual([x[0] for x in server.actions], ["game.roll", "bridge.reply"])
        self.assertEqual(server.actions[0][3], "j1")
        self.assertEqual(server.since, [None, 4, 4])

    def test_unsafe_intent_and_remote_http_are_rejected(self):
        class Adapter:
            def respond(self, *_):
                return {"text": "x", "intents": [{"op": "host.delete", "data": {}}]}

        server = FakeServer()
        process_once(server, self.memory, Adapter(), "admin", HostPolicy({}))
        self.assertEqual([item[0] for item in server.actions], ["bridge.reply"])
        for endpoint in (
            "http://example.com/v1/chat/completions",
            "http://localhost:8000/x",
            "http://127.0.0.1@evil.test/x",
        ):
            with self.assertRaises(BridgeError):
                HTTPAdapter(endpoint, "local")

    def test_archive_intent_requires_a_final_ic_reply_with_model_prose(self):
        class Adapter:
            def __init__(self, result):
                self.result = result

            def respond(self, *_):
                return self.result

        archive = {"op": "room.archive", "data": {"archived": True}}
        server = FakeServer()
        first = Adapter({"text": "working", "continue": True, "intents": [archive]})
        process_once(server, self.memory, first, "admin", HostPolicy({}))
        self.assertEqual(server.actions, [])
        closing = Adapter({"text": "The end", "intents": [archive]})
        process_once(server, self.memory, closing, "admin", HostPolicy({}))
        self.assertEqual([item[0] for item in server.actions], ["room.archive", "bridge.reply"])
        self.assertEqual(server.actions[0][3], "j1")

        class NewJobs(FakeServer):
            def state(self, since=None):
                state = super().state(since)
                state["jobs"] = [
                    {"id": "blank", "channel": "ic"},
                    {"id": "private", "channel": "dm/t"},
                ]
                return state

        class BadEnding:
            def respond(self, job, _):
                return {"text": " " if job["id"] == "blank" else "private", "intents": [archive]}

        server = NewJobs()
        process_once(server, self.memory, BadEnding(), "admin", HostPolicy({}))
        self.assertEqual([item[0] for item in server.actions], ["bridge.reply", "bridge.reply"])

    def test_rejected_job_does_not_regenerate_and_retries_are_bounded(self):
        class Adapter:
            calls = 0

            def respond(self, *_):
                self.calls += 1
                return {"text": "generated"}

        class RejectServer(FakeServer):
            def action(self, *args, **kwargs):
                self.actions.append(args)
                raise HTTPFailure(403)

        adapter, server = Adapter(), RejectServer()
        for _ in range(5):
            process_once(server, self.memory, adapter, "admin", HostPolicy({}))
        self.assertEqual(adapter.calls, 1)
        self.assertEqual(len(server.actions), 3)

    def test_host_policy_auth_scope_and_public_confirmation(self):
        host = self.root / "host"
        host.mkdir()
        (host / "allowed.txt").write_text("old", encoding="utf-8")
        request = {
            "actor": "admin",
            "admin": "admin",
            "channel": "public",
            "operation": "host.write",
            "path": "allowed.txt",
            "content": "new",
        }
        calls = []
        policy = HostPolicy(
            {"root": str(host), "files": {"allowed.txt": ["read", "write", "delete"]}},
            lambda value: calls.append(value) or True,
        )
        policy.execute(request, "admin")
        self.assertEqual((host / "allowed.txt").read_text(encoding="utf-8"), "new")
        self.assertEqual(calls[0]["content"], "new")
        for bad in (
            dict(request, actor="other"),
            dict(request, path="../secret"),
            dict(request, path="not-allowed"),
        ):
            with self.assertRaises(BridgeError):
                policy.execute(bad, "admin")
        with self.assertRaises(BridgeError):
            HostPolicy(
                {"root": str(host), "files": {"allowed.txt": ["delete"]}}
            ).execute(dict(request, operation="host.delete"), "admin")
        for path in ("allowed.txt:secret", "CON.txt", "dir/filename.", "dir/../other"):
            with self.assertRaisesRegex(BridgeError, "regular relative paths"):
                HostPolicy({"root": str(host), "files": {path: ["read"]}})

    def test_persona_revision_and_private_memory(self):
        base = {"actor": "admin", "admin": "admin", "channel": "control"}
        memory_control(
            self.memory,
            dict(
                base,
                operation="memory.write",
                path="persona.json",
                content='{"notes":"changed"}',
            ),
            "admin",
        )
        revisions = json.loads(
            memory_control(self.memory, dict(base, operation="memory.list"), "admin")
        )["persona_revisions"]
        memory_control(
            self.memory,
            dict(base, operation="persona.rollback", revision=revisions[0]),
            "admin",
        )
        self.assertEqual(
            json.loads(
                memory_control(
                    self.memory,
                    dict(base, operation="memory.read", path="persona.json"),
                    "admin",
                )
            )["notes"],
            "",
        )
        with self.assertRaises(BridgeError):
            memory_control(
                self.memory,
                dict(base, actor="other", operation="memory.read", path="persona.json"),
                "admin",
            )
        with self.assertRaises(BridgeError):
            memory_control(
                self.memory,
                dict(base, operation="memory.read", path="../secret"),
                "admin",
            )
        with self.assertRaises(BridgeError):
            memory_control(
                self.memory,
                dict(
                    base,
                    channel="ic",
                    operation="memory.write",
                    path="persona.json",
                    content="{}",
                ),
                "admin",
            )

    def test_complete_timeline_replaces_corrections_and_removes_hidden_and_controls(
        self,
    ):
        self.memory.sync(
            {"events": [{"id": 1, "text": "old"}, {"id": 2, "text": "secret"}]}, 1
        )
        self.memory.sync(
            {
                "eventsComplete": True,
                "controls": [{"content": "private"}],
                "events": [
                    {"id": 1, "text": "corrected"},
                    {"id": 2, "text": "secret", "hidden": True},
                    {"id": 3, "channel": "terminal/s", "text": "private"},
                ],
            },
            2,
        )
        data = json.loads(
            (self.memory.root / "snapshot.json").read_text(encoding="utf-8")
        )
        self.assertEqual(data["events"], [{"id": 1, "text": "corrected"}])
        self.assertNotIn("controls", data)

    def test_offline_card_sync_and_conflict(self):
        server = FakeServer()
        original = {"bio": "old"}
        view = {
            "me": {"id": "s"},
            "game": {
                "cards": [
                    {
                        "id": "s",
                        "seat": "s",
                        "archive": original,
                        "archiveVersion": archive_hash(original),
                    }
                ]
            },
        }
        sync_cards(server, self.memory, view)
        path = next((self.memory.root / "cards").glob("*.json"))
        local = json.loads(path.read_text(encoding="utf-8"))
        local["archive"]["bio"] = "local"
        atomic_json(path, local)
        sync_cards(server, self.memory, view)
        sync_cards(server, self.memory, view)
        self.assertEqual([a[0] for a in server.actions], ["game.card_sync"])
        view["game"]["cards"][0].update(
            archive={"bio": "remote"}, archiveVersion=archive_hash({"bio": "remote"})
        )
        sync_cards(server, self.memory, view)
        self.assertEqual(
            json.loads(path.read_text(encoding="utf-8"))["archive"]["bio"], "local"
        )
        self.assertTrue(list((self.memory.root / "card-conflicts").glob("*.json")))

    def test_interrupted_mutation_is_not_repeated(self):
        target = self.root / "host"
        target.mkdir()
        (target / "x").write_text("unchanged", encoding="utf-8")
        atomic_json(
            self.memory.root / "control-receipts.json", {"c1": {"status": "started"}}
        )

        class ControlServer(FakeServer):
            def state(self, since=None):
                return {
                    "view": {},
                    "cursor": 1,
                    "jobs": [],
                    "control": [
                        {
                            "id": "c1",
                            "seat": "s",
                            "actor": "admin",
                            "admin": "admin",
                            "channel": "ic",
                            "operation": "host.delete",
                            "path": "x",
                            "expires": time.time() + 100,
                        }
                    ],
                }

        server = ControlServer()
        process_once(
            server,
            self.memory,
            FileAdapter(self.root / "exchange"),
            "admin",
            HostPolicy(
                {"root": str(target), "files": {"x": ["delete"]}}, lambda _: True
            ),
        )
        self.assertTrue((target / "x").exists())
        self.assertIn("outcome unknown", server.actions[0][1]["text"])

    def test_model_memory_requires_visible_source_and_records_knowers(self):
        self.memory.sync(
            {
                "eventsComplete": True,
                "events": [
                    {
                        "id": 42,
                        "seat": "s",
                        "channel": "dm/t",
                        "knowers": ["s", "other"],
                        "text": "secret",
                    }
                ],
            },
            2,
        )
        proposal = {
            "memory": {
                "campaign": [{"text": "secret fact", "event": 42}],
                "persona": [{"text": "trusts other", "event": 42}],
            }
        }
        append_model_memory(self.memory, {"id": "job"}, proposal)
        append_model_memory(self.memory, {"id": "job"}, proposal)
        campaign = json.loads(
            (self.memory.root / "campaign.json").read_text(encoding="utf-8")
        )
        self.assertEqual(len(campaign["facts"]), 1)
        self.assertEqual(campaign["facts"][0]["knowers"], ["s", "other"])
        self.assertEqual(campaign["facts"][0]["source"]["channel"], "dm/t")
        self.assertEqual(
            len(list((self.memory.root / "persona-history").glob("*.json"))), 1
        )
        self.memory.sync(
            {
                "eventsComplete": False,
                "events": [
                    {
                        "id": 42,
                        "seat": "s",
                        "channel": "dm/t",
                        "knowers": ["s", "other"],
                        "text": "corrected",
                    }
                ],
            },
            3,
        )
        self.assertEqual(self.memory.context()["campaign"]["facts"], [])
        with self.assertRaises(BridgeError):
            append_model_memory(
                self.memory,
                {"id": "job2"},
                {"memory": {"campaign": [{"text": "x", "event": "unknown"}]}},
            )

    def test_shared_persona_updates_without_copying_seat_private_prose(self):
        shared = SharedPersona(self.root / "shared", "server-owner-persona")
        shared.initialize()
        self.memory.shared = shared
        receiving = Memory(self.root / "campaign-b")
        receiving.root.mkdir()
        receiving.initialize(dict(self.identity, room="r2", seat="s2"))
        receiving.shared = SharedPersona(shared.root, shared.key)
        with self.assertRaisesRegex(BridgeError, "different owner"):
            SharedPersona(shared.root, "other-owner").initialize()
        memory_control(
            self.memory,
            {
                "actor": "admin",
                "admin": "admin",
                "channel": "control",
                "operation": "memory.write",
                "path": "persona.json",
                "content": '{"notes":"curated shared settings"}',
            },
            "admin",
        )
        self.memory.sync(
            {
                "eventsComplete": True,
                "events": [
                    {
                        "id": 1,
                        "channel": "dm/t",
                        "text": "private evidence",
                        "knowers": ["s", "ally"],
                    },
                    {"id": 2, "channel": "ic", "text": "already public evidence"},
                ],
            },
            2,
        )
        append_model_memory(
            self.memory,
            {"id": "job"},
            {
                "memory": {
                    "persona": [
                        {"text": "private growth", "event": 1},
                        {
                            "text": "a model can cite public evidence and still write a private fact",
                            "event": 2,
                        },
                    ]
                }
            },
        )
        captured = receiving.context()
        self.assertEqual(captured["persona"]["notes"], "")
        self.assertEqual(captured["shared_persona"]["notes"], "curated shared settings")
        self.assertEqual(
            [entry["text"] for entry in captured["shared_persona"]["public_memories"]],
            ["already public evidence"],
        )
        self.assertNotIn("private", json.dumps(captured))
        self.assertEqual(len(self.memory.context()["persona"]["growth"]), 2)

    def test_exchange_binding_rejects_other_seats_and_expires(self):
        adapter = FileAdapter(self.root / "exchange-binding")
        adapter.bind(self.identity)
        adapter.sync_active([{"id": "stable-job"}])
        active = json.loads((adapter.root / "active.json").read_text(encoding="utf-8"))
        self.assertGreater(active["expires"], time.time())
        self.assertEqual(active["seat"], self.identity)
        self.assertNotIn("stable-job", str(active))
        with self.assertRaisesRegex(BridgeError, "different seat"):
            FileAdapter(adapter.root).bind(dict(self.identity, seat="another"))

    def test_file_exchange_rejects_hardlinked_response(self):
        adapter = FileAdapter(self.root / "exchange-links")
        job = {"id": "link"}
        self.assertIsNone(adapter.respond(job, {}))
        request = next(adapter.root.glob("*.request.json"))
        response = request.with_name(
            request.name.replace(".request.json", ".response.json")
        )
        secret = self.root / "secret.json"
        secret.write_text('{"text":"sensitive"}', encoding="utf-8")
        try:
            os.link(secret, response)
        except OSError as exc:
            self.skipTest("hardlinks unavailable: " + str(exc))
        with self.assertRaises(BridgeError):
            adapter.respond(job, {})

    def test_memory_directory_rejects_symlink(self):
        link = self.root / "linked-memory"
        try:
            link.symlink_to(self.memory.root, target_is_directory=True)
        except OSError as exc:
            self.skipTest("symlinks unavailable: " + str(exc))
        with self.assertRaises(BridgeError):
            Memory(link)

    def test_real_loopback_protocol_for_both_adapters(self):
        calls = []
        identity = dict(self.identity, admin="admin")

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def answer(self, value):
                body = json.dumps(value).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def do_POST(self):
                data = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                calls.append((self.path, data, self.headers.get("Authorization")))
                if self.path.endswith("/identify"):
                    self.answer(identity)
                elif self.path.endswith("/connect"):
                    self.answer(dict(identity, lease="lease"))
                elif self.path.endswith("/action"):
                    self.answer({})
                elif self.path == "/structured":
                    self.answer(
                        {
                            "choices": [
                                {
                                    "message": {
                                        "content": json.dumps(
                                            {
                                                "text": "roll",
                                                "intents": [
                                                    {
                                                        "op": "game.roll",
                                                        "data": {"expression": "1d20"},
                                                    }
                                                ],
                                            }
                                        )
                                    }
                                }
                            ]
                        }
                    )
                else:
                    self.answer(
                        {"choices": [{"message": {"content": "local response"}}]}
                    )

            def do_GET(self):
                calls.append((self.path, None, self.headers.get("Authorization")))
                self.answer(
                    {
                        "view": {"events": [], "eventsComplete": True},
                        "jobs": [{"id": "x", "channel": "ic"}],
                        "control": [],
                        "cursor": 1,
                    }
                )

        http = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        worker = threading.Thread(target=http.serve_forever, daemon=True)
        worker.start()
        self.addCleanup(worker.join)
        self.addCleanup(http.server_close)
        self.addCleanup(http.shutdown)
        base = "http://127.0.0.1:" + str(http.server_port)
        server = Server(base)
        self.assertEqual(server.identify("credential")["seat"], "s")
        server.connect("credential", self.memory.manifest())
        adapter = HTTPAdapter(base + "/v1/chat/completions", "test")
        process_once(server, self.memory, adapter, "admin", HostPolicy({}))
        self.assertTrue(
            any(
                p.endswith("/action")
                and d["data"]["text"] == "local response"
                and auth == "Bearer lease"
                for p, d, auth in calls
                if d
            )
        )
        self.assertTrue(
            any(
                p == "/v1/chat/completions" and "tools" not in d
                for p, d, _ in calls
                if d
            )
        )
        structured = HTTPAdapter(base + "/structured", "test").respond(
            {"id": "structured"}, {}
        )
        self.assertEqual(structured["intents"][0]["op"], "game.roll")
        # A second independent seat uses the file protocol against the same HTTP server.
        other = Memory(self.root / "other")
        other.root.mkdir()
        other.initialize(dict(self.identity, seat="other"))
        exchange = FileAdapter(self.root / "exchange-http")
        process_once(server, other, exchange, "admin", HostPolicy({}))
        request = next(exchange.root.glob("*.request.json"))
        atomic_json(
            request.with_name(request.name.replace(".request.json", ".response.json")),
            {"text": "file response"},
        )
        process_once(server, other, exchange, "admin", HostPolicy({}))
        self.assertTrue(
            any(
                p.endswith("/action") and d["data"].get("text") == "file response"
                for p, d, _ in calls
                if d
            )
        )

    def test_background_heartbeat_fires_during_blocking_http_adapter(self):
        identity = dict(self.identity, admin="admin")
        lock = threading.Lock()
        model_started = threading.Event()
        heartbeats_ready = threading.Event()
        model_finished = threading.Event()
        in_flight_heartbeats = []
        post_finish_states = []
        actions = []

        class SlowModelAndServer(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def answer(self, status, value):
                body = json.dumps(value, ensure_ascii=False).encode("utf-8")
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def do_POST(self):
                data = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                if self.path.endswith("/connect"):
                    self.answer(200, dict(identity, lease="lease-hb"))
                elif self.path.endswith("/action"):
                    with lock:
                        actions.append(data)
                    self.answer(200, {})
                elif self.path == "/v1/chat/completions":
                    model_started.set()
                    released = heartbeats_ready.wait(timeout=5)
                    model_finished.set()
                    reply = (
                        "slow thinking reply" if released else "timed out waiting"
                    )
                    self.answer(200, {"choices": [{"message": {"content": reply}}]})
                else:
                    self.answer(404, {"error": "not found"})

            def do_GET(self):
                if model_started.is_set() and not model_finished.is_set():
                    with lock:
                        in_flight_heartbeats.append(
                            (self.path, self.headers.get("Authorization"))
                        )
                        count = len(in_flight_heartbeats)
                    if count == 1:
                        # A single transient server error must not stop subsequent heartbeats.
                        self.answer(503, {"error": "temporary"})
                        return
                    if count >= 3:
                        heartbeats_ready.set()
                    self.answer(
                        200,
                        {
                            "view": {"events": [], "eventsComplete": True},
                            "jobs": [{"id": "slow-job", "channel": "ic"}],
                            "control": [],
                            "cursor": count,
                        },
                    )
                    return
                if model_finished.is_set():
                    with lock:
                        post_finish_states.append(self.path)
                self.answer(
                    200,
                    {
                        "view": {"events": [], "eventsComplete": True},
                        "jobs": [{"id": "slow-job", "channel": "ic"}],
                        "control": [],
                        "cursor": 1,
                    },
                )

        http = ThreadingHTTPServer(("127.0.0.1", 0), SlowModelAndServer)
        worker = threading.Thread(target=http.serve_forever, daemon=True)
        worker.start()
        self.addCleanup(worker.join, 5)
        self.addCleanup(http.server_close)
        self.addCleanup(http.shutdown)

        base = f"http://127.0.0.1:{http.server_port}"
        server = Server(base)
        server.connect("credential", self.memory.manifest())
        adapter = HTTPAdapter(base + "/v1/chat/completions", "thinking-model")
        process_once(
            server,
            self.memory,
            adapter,
            "admin",
            HostPolicy({}),
            heartbeat_interval=0.03,
        )
        self.assertTrue(heartbeats_ready.is_set())
        self.assertGreaterEqual(len(in_flight_heartbeats), 3)
        self.assertTrue(
            all(auth == "Bearer lease-hb" for _, auth in in_flight_heartbeats)
        )
        self.assertEqual(in_flight_heartbeats[0][0], "/api/bridge/state?since=1")
        self.assertEqual(in_flight_heartbeats[2][0], "/api/bridge/state?since=2")
        self.assertTrue(
            any(
                a.get("op") == "bridge.reply"
                and a.get("data", {}).get("text") == "slow thinking reply"
                for a in actions
            )
        )
        # Verify the heartbeat thread stopped cleanly before process_once returned.
        after_count = len(post_finish_states)
        time.sleep(0.12)
        self.assertEqual(len(post_finish_states), after_count)

    def test_heartbeat_keepalive_stops_on_401_and_exception(self):
        pings = []

        class RevokedServer:
            def heartbeat(self, since=None):
                pings.append(since)
                raise HTTPFailure(401)

        with heartbeat_keepalive(RevokedServer(), cursor=7, interval=0.02):
            time.sleep(0.12)
        self.assertEqual(pings, [7])

        pings_after_error = []

        class CountingServer:
            def heartbeat(self, since=None):
                pings_after_error.append(since)
                return {"cursor": 9}

        with self.assertRaisesRegex(BridgeError, "model failed"):
            with heartbeat_keepalive(CountingServer(), cursor=3, interval=0.02):
                time.sleep(0.06)
                raise BridgeError("model failed")
        count = len(pings_after_error)
        self.assertGreaterEqual(count, 1)
        time.sleep(0.08)
        self.assertEqual(len(pings_after_error), count)

    def test_parse_model_response_handles_fences_thinking_and_nested_backticks(self):
        payload = {
            "text": "我推开了门。",
            "aside": "心跳加速",
            "intents": [{"op": "game.roll", "data": {"expression": "1d100"}}],
            "memory": {"campaign": [{"text": "门没锁", "event": "e1"}]},
            "continue": False,
        }
        raw_json = json.dumps(payload, ensure_ascii=False, indent=2)
        cases = [
            f"```json\n{raw_json}\n```",
            f"```JSON\n{raw_json}\n```",
            f"```\n{raw_json}\n```",
            f"\ufeff  \r\n```json   \r\n{raw_json}\r\n```  \r\n",
            f"````json\n{raw_json}\n````",
            f"~~~json\n{raw_json}\n~~~",
            f"```json {json.dumps(payload, ensure_ascii=False)} ```",
            f"<think>\n先决定要不要骰点，再组织回复。\n</think>\n\n```json\n{raw_json}\n```",
            f"<think>思考中</think>\n{json.dumps(payload, ensure_ascii=False)}",
            f"好的，这是我的行动：\n```json\n{raw_json}\n```\n祝好运。",
        ]
        for sample in cases:
            with self.subTest(sample=sample[:40]):
                self.assertEqual(parse_model_response(sample), payload)

        nested_payload = {
            "text": "终端显示：\n```python\nprint('clue')\n```\n请查看。",
            "aside": "找到线索了",
            "intents": [{"op": "game.roll", "data": {"expression": "1d20"}}],
            "memory": {"campaign": [{"text": "终端有线索", "event": "e1"}]},
        }
        nested_raw = json.dumps(nested_payload, ensure_ascii=False, indent=2)
        self.assertEqual(
            parse_model_response(f"```json\n{nested_raw}\n```"),
            nested_payload,
        )
        self.assertEqual(
            parse_model_response(f"以下是结构化回复：\n```json\n{nested_raw}\n```"),
            nested_payload,
        )

    def test_parse_model_response_fallbacks_for_plain_text_and_invalid_json(self):
        fallbacks = [
            "普通纯文本回复。",
            '```json\n{"text": "missing closing quote}\n```',
            '```json\n{"foo": "bar"}\n```',
            '```json\n{"text": 123}\n```',
            '```json\n["not", "an", "object"]\n```',
            '```python\n{"text": "code example"}\n```',
            '```json\n{"text": "unclosed fence"}',
            'She checks the terminal:\n```json\n{"text": "ACCESS DENIED"}\n```\nThen she runs.',
            'Log output:\n```json\n{"text": "err", "code": 500, "intents": []}\n```',
            '```json\n{"text": "one", "aside": "a"}\n```\n```json\n{"text": "two", "aside": "b"}\n```',
            '<think>unclosed thinking\n{"text": "hi"}',
        ]
        for sample in fallbacks:
            with self.subTest(sample=sample[:40]):
                self.assertEqual(parse_model_response(sample), {"text": sample})

    def test_invalid_structured_fields_keep_prose_and_drop_actions(self):
        for sample in ['{"text":"hi"}', '```json\n{"text":"hi"}\n```']:
            with self.subTest(sample=sample):
                self.assertEqual(parse_model_response(sample), {"text": "hi"})
        prose = "我把灯罩取下，把纸条塞进夹层。"
        archive = [{"op": "room.archive", "data": {"archived": True}}]
        payloads = [
            {"text": prose, "aside": 42, "intents": archive},
            {"text": prose, "aside": ["不是文字"], "continue": False, "intents": archive},
            {"text": prose, "aside": "备注", "intents": "not-a-list"},
            {"text": prose, "aside": None, "continue": "yes", "intents": archive},
        ]
        for payload in payloads:
            raw = json.dumps(payload, ensure_ascii=False, indent=2)
            samples = [
                f"```json\n{raw}\n```",
                f"```\n{raw}\n```",
                f"~~~json\n{raw}\n~~~",
                f"```json {json.dumps(payload, ensure_ascii=False)} ```",
                raw,
            ]
            for sample in samples:
                with self.subTest(payload=payload, sample=sample[:40]):
                    self.assertEqual(parse_model_response(sample), {"text": prose})

    def test_http_adapter_invalid_aside_keeps_prose_without_executing_intents(self):
        prose = "我退到走廊，把门轻轻合上。"
        reply = (
            "以下是结构化回复：\n```json\n"
            + json.dumps(
                {
                    "text": prose,
                    "aside": 17,
                    "intents": [{"op": "room.archive", "data": {"archived": True}}],
                },
                ensure_ascii=False,
                indent=2,
            )
            + "\n```"
        )

        class MalformedAsideHandler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_POST(self):
                _ = self.rfile.read(int(self.headers["Content-Length"]))
                body = json.dumps(
                    {"choices": [{"message": {"content": reply}}]},
                    ensure_ascii=False,
                ).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

        http = ThreadingHTTPServer(("127.0.0.1", 0), MalformedAsideHandler)
        worker = threading.Thread(target=http.serve_forever, daemon=True)
        worker.start()
        self.addCleanup(worker.join, 5)
        self.addCleanup(http.server_close)
        self.addCleanup(http.shutdown)

        server = FakeServer()
        adapter = HTTPAdapter(
            f"http://127.0.0.1:{http.server_port}/v1/chat/completions", "local"
        )
        process_once(server, self.memory, adapter, "admin", HostPolicy({}))
        self.assertEqual([item[0] for item in server.actions], ["bridge.reply"])
        self.assertEqual(
            server.actions[0][1], {"job": "j1", "text": prose, "channel": "ic"}
        )
        campaign = json.loads(
            (self.memory.root / "campaign.json").read_text(encoding="utf-8")
        )
        self.assertEqual(campaign["facts"], [])

    def test_http_adapter_fenced_json_end_to_end_preserves_aside_intents_memory(self):
        fenced_reply = (
            "<think>先检定再记笔记</think>\n"
            "```json\n"
            + json.dumps(
                {
                    "text": "我仔细检查了书架后的暗格。",
                    "aside": "希望这次别大失败",
                    "intents": [{"op": "game.roll", "data": {"expression": "1d100"}}],
                    "memory": {
                        "campaign": [{"text": "书架后有暗格", "event": "e1"}]
                    },
                },
                ensure_ascii=False,
                indent=2,
            )
            + "\n```"
        )

        class FencedModelHandler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_POST(self):
                _ = self.rfile.read(int(self.headers["Content-Length"]))
                body = json.dumps(
                    {"choices": [{"message": {"content": fenced_reply}}]},
                    ensure_ascii=False,
                ).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

        http = ThreadingHTTPServer(("127.0.0.1", 0), FencedModelHandler)
        worker = threading.Thread(target=http.serve_forever, daemon=True)
        worker.start()
        self.addCleanup(worker.join, 5)
        self.addCleanup(http.server_close)
        self.addCleanup(http.shutdown)

        class MemoryServer(FakeServer):
            def state(self, since=None):
                result = super().state(since)
                result["view"]["events"][0]["channel"] = "ic"
                return result

        server = MemoryServer()
        adapter = HTTPAdapter(
            f"http://127.0.0.1:{http.server_port}/v1/chat/completions", "qwen-thinking"
        )
        process_once(server, self.memory, adapter, "admin", HostPolicy({}))
        self.assertEqual([item[0] for item in server.actions], ["game.roll", "bridge.reply"])
        self.assertEqual(server.actions[0][1], {"expression": "1d100"})
        reply_text = server.actions[1][1]["text"]
        self.assertEqual(reply_text, "我仔细检查了书架后的暗格。（希望这次别大失败）")
        self.assertNotIn("```", reply_text)
        self.assertNotIn("<think>", reply_text)
        campaign = json.loads(
            (self.memory.root / "campaign.json").read_text(encoding="utf-8")
        )
        self.assertEqual([fact["text"] for fact in campaign["facts"]], ["书架后有暗格"])


if __name__ == "__main__":
    unittest.main()
