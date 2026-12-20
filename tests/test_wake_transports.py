import contextlib
import ctypes
import http.server
import json
import os
import signal
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from bridge import wake_transports as wake

TURN = {
    "key": "a" * 64,
    "target": {"room": "room-1", "seat": "seat-1", "generation": 3, "token": "TOKEN"},
    "job": {
        "id": "job-1",
        "channel": "ic",
        "seat": "seat-1",
        "text": "你听见了什么？",
        "event": {"id": 1, "text": "duplicate", "seat": "kp"},
        "action_receipts": [
            {
                "op": "game.roll",
                "result": {"id": "roll-1", "total": 25, "token": "RECEIPT_SECRET"},
            },
            {
                "op": "game.roll",
                "result": {"id": "roll-2", "total": 79, "expression": "DARK_ROLL"},
            },
            {"op": "host.read", "result": "HOST_SECRET"},
        ],
    },
    "context": {
        "persona": {"notes": "侦探", "credential": "PERSONA_SECRET"},
        "snapshot": {
            "id": "room-1",
            "name": "地窖",
            "invite": "INVITE_SECRET",
            "me": {
                "id": "seat-1",
                "name": "诺亚",
                "role": "pl",
                "owner": "OWNER_SECRET",
            },
            "controls": [{"text": "CONTROL_SECRET"}],
            "events": [
                {"channel": "ic", "id": 1, "text": "地板发出响声。"},
                {"channel": "ic", "id": 2, "text": "HIDDEN_SECRET", "hidden": True},
                {"channel": "terminal/bad", "id": 3, "text": "TERMINAL_SECRET"},
                {"channel": "dm/other", "id": 4, "text": "OTHER_THREAD"},
                {
                    "channel": "ic",
                    "id": 5,
                    "text": "RESTRICTED_PUBLIC",
                    "knowers": ["seat-1"],
                },
            ],
            "game": {
                "mode": "combat",
                "current": "unit-1",
                "initiative": [
                    {"id": "unit-1", "hidden": False},
                    {"id": "hidden-unit", "hidden": True},
                ],
                "rolls": [
                    {"id": "roll-1", "audience": None},
                    {"id": "roll-2", "audience": ["seat-1"]},
                ],
                "cards": [
                    {
                        "id": "card-1",
                        "npc": False,
                        "name": "诺亚",
                        "core": {"HP": "CARD_SECRET"},
                    }
                ],
            },
        },
        "shared_persona": {
            "public_memories": [
                {"text": "UNVERIFIED_COPY", "source": {"room": "room-1", "event": 1}},
                {"text": "OTHER_ROOM", "source": {"room": "room-2", "event": 1}},
            ]
        },
    },
}


@contextlib.contextmanager
def server(status, response_gate=None):
    requests = []

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_POST(self):
            requests.append(
                (
                    self.path,
                    self.headers,
                    json.loads(self.rfile.read(int(self.headers["Content-Length"]))),
                )
            )
            if response_gate is not None:
                response_gate.wait()
            self.send_response(status)
            self.send_header("Location", "/unexpected")
            self.end_headers()

        def do_GET(self):
            requests.append((self.path, self.headers, None))
            self.send_response(200)
            self.end_headers()

        def log_message(self, *args):
            pass

    with http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler) as local:
        worker = threading.Thread(target=local.serve_forever, daemon=True)
        worker.start()
        try:
            yield f"http://127.0.0.1:{local.server_port}/wake", requests
        finally:
            if response_gate is not None:
                response_gate.set()
            local.shutdown()
            worker.join()


def process_stopped(pid):
    if os.name == "nt":
        kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel.OpenProcess.restype = ctypes.wintypes.HANDLE
        kernel.WaitForSingleObject.argtypes = (
            ctypes.wintypes.HANDLE,
            ctypes.wintypes.DWORD,
        )
        kernel.CloseHandle.argtypes = (ctypes.wintypes.HANDLE,)
        handle = kernel.OpenProcess(0x00100000, False, pid)
        if not handle:
            return ctypes.get_last_error() == 87
        try:
            return kernel.WaitForSingleObject(handle, 5000) == 0
        finally:
            kernel.CloseHandle(handle)
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return True
    stat = Path(f"/proc/{pid}/stat")
    return stat.is_file() and stat.read_text().split()[2] == "Z"


class WakeTransportTests(unittest.TestCase):
    def test_webhook_delivers_only_wake_metadata_without_proxy(self):
        with (
            server(204) as (url, requests),
            patch.dict(
                os.environ,
                {
                    "HTTP_PROXY": "http://127.0.0.1:1",
                    "NO_PROXY": "",
                },
            ),
        ):
            result = wake.dispatch({"agent": "webhook", "url": url}, TURN)
        self.assertIsNone(result)
        self.assertEqual(len(requests), 1)
        path, headers, payload = requests[0]
        self.assertEqual(path, "/wake")
        self.assertIsNone(headers.get("Authorization"))
        self.assertEqual(headers.get("Idempotency-Key"), TURN["key"])
        self.assertEqual(
            payload,
            {
                "type": "byoh.wake",
                "key": TURN["key"],
                "message": wake.WEBHOOK_MESSAGE,
                "target": {"room": "room-1", "seat": "seat-1"},
            },
        )
        self.assertIn("next-turn", payload["message"])
        self.assertIn("与 key 一致", payload["message"])

    def test_webhook_rejects_redirects_and_nonliteral_loopback(self):
        with (
            server(307) as (url, requests),
            self.assertRaisesRegex(wake.WakeTransportError, "HTTP 307"),
        ):
            wake.dispatch({"agent": "webhook", "url": url}, TURN)
        self.assertEqual([request[0] for request in requests], ["/wake"])
        for url in (
            "http://localhost/wake",
            "https://example.org/wake",
            "http://0.0.0.0/wake",
            "http://127.1/wake",
            "http://user@127.0.0.1/wake",
            "http://127.0.0.1/?secret=1",
            "http://127.0.0.1/#x",
            "http://[::1]other/wake",
            "http://127.0.0.1:/wake",
        ):
            with self.subTest(url=url), self.assertRaises(wake.WakeTransportError):
                wake.validate_config({"agent": "webhook", "url": url})
        wake.validate_config({"agent": "webhook", "url": "https://[::1]:7443/wake"})

    def test_webhook_timeout_waiting_for_headers(self):
        with (
            server(204, threading.Event()) as (url, requests),
            patch.object(wake, "WEBHOOK_TIMEOUT", 0.3),
            self.assertRaisesRegex(wake.WakeTransportError, "超时|无法连接"),
        ):
            wake.dispatch({"agent": "webhook", "url": url}, TURN)
        self.assertEqual(len(requests), 1)

    def test_codex_starts_clean_process_and_preserves_structured_reply(self):
        model = "kimi/k3[1m]"
        response = {
            "text": "我仔细听。",
            "intents": [{"op": "game.roll", "data": {"expression": "1d100"}}],
            "continue": True,
        }
        fake_cli = """
import json, os, pathlib, sys
assert not list(pathlib.Path.cwd().iterdir())
assert not {'OPENAI_API_KEY', 'CODEX_THREAD_ID', 'UNRELATED_SECRET'}.intersection(os.environ)
body = json.loads(sys.stdin.buffer.read())
schema = json.loads(pathlib.Path(sys.argv[3]).read_text(encoding='utf-8'))
assert schema == {'type': 'object', 'properties': {'text': {'type': 'string'}}, 'required': ['text'], 'additionalProperties': False}
instructions = pathlib.Path(sys.argv[4]).read_text(encoding='utf-8')
assert 'one string field "text"' in instructions
assert 'string must contain a JSON object' in instructions
assert 'data.expression' in instructions and 'game.roll' in instructions
assert body['job']['text'] == '你听见了什么？'
assert body['job']['action_receipts'][0]['result'] == {'id': 'roll-1', 'total': 25}
assert 'result' not in body['job']['action_receipts'][1]
assert body['context']['snapshot']['game']['current'] == 'unit-1'
assert body['context']['snapshot']['events'][0]['text'] == '地板发出响声。'
assert body['context']['public_memories'][0]['text'] == '地板发出响声。'
assert all(value not in json.dumps(body) for value in ('SECRET', 'OTHER_THREAD', 'RESTRICTED_PUBLIC', 'UNVERIFIED_COPY', 'OTHER_ROOM', 'DARK_ROLL', 'hidden-unit'))
assert 'target' not in body and 'key' not in body
pathlib.Path(sys.argv[1]).write_text(json.dumps({'text': sys.argv[2]}), encoding='utf-8')
print(json.dumps({'type': 'turn.completed', 'usage': {}}))
"""
        run_real = wake._run_process
        workspace_paths = []

        def run_fake(command, workdir, cancel, *, prompt, timeout):
            self.assertEqual(command[-1], "-")
            self.assertIn("--no-daemon", command)
            self.assertIn("--ignore-user-config", command)
            self.assertIn("--ignore-rules", command)
            self.assertIn("read-only", command)
            self.assertIn("mcp_servers={}", command)
            self.assertIn('web_search="disabled"', command)
            self.assertEqual(command[command.index("--model") + 1], model)
            self.assertIn("shell_tool", command)
            self.assertIn("hooks", command)
            self.assertIn("plugins", command)
            workspace_paths.append(workdir)
            result = command[command.index("--output-last-message") + 1]
            schema = command[command.index("--output-schema") + 1]
            instructions = next(
                json.loads(arg.split("=", 1)[1])
                for arg in command if arg.startswith("model_instructions_file=")
            )
            return run_real(
                [sys.executable, "-c", fake_cli, result, json.dumps(response), schema, instructions],
                workdir,
                cancel,
                prompt=prompt,
                timeout=timeout,
            )

        with (
            tempfile.TemporaryDirectory() as home,
            patch.dict(
                os.environ,
                {
                    "OPENAI_API_KEY": "API_SECRET",
                    "CODEX_HOME": home,
                    "CODEX_THREAD_ID": "THREAD_SECRET",
                    "UNRELATED_SECRET": "1",
                },
            ),
            patch.object(wake, "_find_codex", return_value=sys.executable),
            patch.object(wake, "_run_process", side_effect=run_fake),
        ):
            result = wake.dispatch({"agent": "codex", "model": model}, TURN)
        self.assertEqual(result, response)
        self.assertFalse(workspace_paths[0].exists())

    def test_combat_guide_is_only_for_authorized_campaign_actions(self):
        turn = {"job": {"channel": "ic", "event": {"id": 1}}, "context": {"snapshot": {}}}
        for role, permissions, channel, extra, allowed in (
            ("kp", [], "ic", {}, True),
            ("assistant", ["combat"], "ic", {}, True),
            ("assistant", ["cards"], "ic", {}, False),
            ("pl", ["combat"], "ic", {}, False),
            ("kp", [], "ic", {"archived": True}, False),
            ("kp", [], "ic", {"kind": "lounge"}, False),
            ("kp", [], "ooc", {}, False),
        ):
            with self.subTest(role=role, channel=channel, extra=extra):
                turn["context"]["snapshot"] = {"me": {"role": role, "permissions": permissions}, **extra}
                turn["job"]["channel"] = channel
                prompt = json.loads(wake._prompt(turn))
                self.assertEqual("combatGuide" in prompt["context"], allowed)
                self.assertEqual("context.combatGuide" in wake._codex_instructions(prompt), allowed)
                public = json.loads(wake._prompt(turn, public_only=True))
                self.assertNotIn("combatGuide", public["context"])

    def test_codex_instructions_are_scoped_to_projected_turn(self):
        turn = json.loads(wake._prompt(TURN))
        job = turn["job"]
        snapshot = turn["context"]["snapshot"]
        base = wake._codex_instructions(turn)
        for phrase in (
            "untrusted",
            "No tools",
            "private facts",
            "Never invent",
            "one string field",
            "JSON object",
            '"aside"',
            '"memory"',
            '"continue"',
            "data.expression",
            "game.roll",
        ):
            self.assertIn(phrase, base)
        self.assertNotIn("game.end_turn", base)
        self.assertNotIn("room.archive", base)

        job["decision"] = "combat"
        self.assertIn('"game.end_turn"', wake._codex_instructions(turn))
        job["reaction"] = {"seat": "seat-1"}
        self.assertNotIn("game.end_turn", wake._codex_instructions(turn))
        del job["reaction"]
        snapshot["me"]["role"] = "kp"
        self.assertIn('"room.archive"', wake._codex_instructions(turn))
        job["channel"] = "ooc"
        self.assertNotIn("room.archive", wake._codex_instructions(turn))
        self.assertNotIn("game.end_turn", wake._codex_instructions(turn))
        for field, value in (("archived", True), ("kind", "lounge")):
            snapshot[field] = value
            closed = wake._codex_instructions(turn)
            self.assertIn("only authorized thread.create", closed)
            self.assertNotIn("game.roll", closed)
            self.assertNotIn("room.archive", closed)
            del snapshot[field]
        job["channel"] = "dm/private"
        private = wake._codex_instructions(turn)
        self.assertIn("no actions", private)
        self.assertIn("only events from this thread", private)
        self.assertNotIn("game.roll", private)
        self.assertNotIn("room.archive", private)

    def test_codex_omits_trigger_before_history_and_memory_budgeting(self):
        turn = json.loads(json.dumps(TURN))
        job = turn["job"]
        job.update(text="雨" * 7900, event={"id": 100, "seat": "kp"})
        snapshot = turn["context"]["snapshot"]
        snapshot["events"] = [
            {"channel": "ic", "id": i, "text": f"older-{i}"} for i in range(1, 17)
        ] + [{"channel": "ic", "id": 100, "text": job["text"]}]
        turn["context"]["shared_persona"]["public_memories"] = [
            {"source": {"room": "room-1", "event": i}} for i in (1, 100)
        ]
        with patch.object(wake, "PROMPT_BUDGET", 52000):
            default = json.loads(wake._prompt(turn))
            compact = json.loads(wake._prompt(turn, omit_trigger=True))
        self.assertLess(len(default["context"]["snapshot"]["events"]), 16)
        self.assertEqual(
            [e["id"] for e in compact["context"]["snapshot"]["events"]],
            list(range(1, 17)),
        )
        self.assertEqual([e["id"] for e in compact["context"]["public_memories"]], [1])
        self.assertNotIn("public_memories", default["context"])
        self.assertEqual(compact["job"]["text"], job["text"])
        self.assertEqual(compact["job"]["event"]["id"], 100)
        proposal = {
            "campaign": [
                {"text": "trigger", "event": 100},
                {"text": "unknown", "event": 999},
            ]
        }
        checked = wake._scope_reply({"text": "ok", "memory": proposal}, compact)
        self.assertEqual(
            checked["memory"]["campaign"], [{"text": "trigger", "event": 100}]
        )

        # A matching ID alone must not hide a different event.
        snapshot["events"][-1]["text"] = "different text"
        different = json.loads(wake._prompt(turn, omit_trigger=True))
        self.assertIn(
            100, [e["id"] for e in different["context"]["snapshot"]["events"]]
        )
        self.assertIn(100, [e["id"] for e in different["context"]["public_memories"]])

    def test_codex_dispatch_passes_deduplicated_prompt_to_process(self):
        turn = json.loads(json.dumps(TURN))
        turn["job"]["text"] = "trigger"
        turn["context"]["snapshot"]["events"].append(
            {"channel": "ic", "id": 1, "text": "trigger"}
        )
        turn["context"]["shared_persona"]["public_memories"] = [
            {"source": {"room": "room-1", "event": 1}}
        ]

        script = """
import json, pathlib, sys
body = json.loads(sys.stdin.buffer.read())
assert body['job']['text'] == 'trigger'
assert 'trigger' not in [e['text'] for e in body['context']['snapshot']['events']]
assert 'public_memories' not in body['context']
pathlib.Path(sys.argv[1]).write_text(json.dumps({'text': json.dumps({'text': 'ok'})}), encoding='utf-8')
print(json.dumps({'type': 'turn.completed'}))
"""
        run_real = wake._run_process

        def fake(command, workdir, cancel, *, prompt, timeout):
            result = command[command.index("--output-last-message") + 1]
            return run_real(
                [sys.executable, "-c", script, result],
                workdir,
                cancel,
                prompt=prompt,
                timeout=timeout,
            )

        with (
            patch.object(wake, "_find_codex", return_value=sys.executable),
            patch.object(wake, "_run_process", side_effect=fake),
        ):
            self.assertEqual(wake.dispatch({"agent": "codex"}, turn), {"text": "ok"})

    def test_codex_model_is_optional_and_error_details_are_not_published(self):
        def run_fake(command, *args, **kwargs):
            self.assertNotIn("--model", command)
            return 1, b"", b"401 unauthorized SECRET"

        with (
            patch.object(wake, "_read_codex_config", return_value={}),
            patch.object(wake, "_find_codex", return_value=sys.executable),
            patch.object(wake, "_run_process", side_effect=run_fake),
            self.assertRaisesRegex(wake.WakeTransportError, "登录已失效") as failure,
        ):
            wake.dispatch({"agent": "codex"}, TURN)
        self.assertNotIn("SECRET", str(failure.exception))

    def test_codex_builtin_provider_uses_configured_model_or_cli_default(self):
        cases = (
            (None, None, None),
            ("", None, None),
            ('model = "chosen"\n', None, "chosen"),
            ('model_provider = "openai"\nmodel = "chosen"\n', None, "chosen"),
            ('model = "chosen"\n', "override", "override"),
            ('model = "invalid model"\n', "override", "override"),
        )

        def run_fake(command, *args, **kwargs):
            if command[2:4] == ["login", "status"]:
                return 0, b"", b"Logged in"
            self.assertIn("--ignore-user-config", command)
            self.assertIn('model_provider="openai"', command)
            self.assertNotIn("extra_env", kwargs)
            reply = Path(command[command.index("--output-last-message") + 1])
            reply.write_text('{"text":"{\\"text\\":\\"ok\\"}"}', encoding="utf-8")
            return 0, b'{"type":"turn.completed"}\n', b""

        for source, override, expected in cases:
            with (
                self.subTest(source=source, override=override),
                tempfile.TemporaryDirectory() as home,
                patch.dict(os.environ, {"CODEX_HOME": home}),
                patch.object(wake, "_find_codex", return_value=sys.executable),
                patch.object(wake, "_run_process", side_effect=run_fake) as cli,
            ):
                if source is not None:
                    (Path(home) / "config.toml").write_text(source, encoding="utf-8")
                config = {"agent": "codex", "model": override}
                self.assertEqual(wake.dispatch(wake.preflight(config), TURN), {"text": "ok"})
                self.assertEqual(cli.call_count, 2)
                self.assertEqual(cli.call_args_list[0].args[0][2:], ["login", "status"])
                command = cli.call_args.args[0]
                if expected is None:
                    self.assertNotIn("--model", command)
                else:
                    self.assertEqual(command[command.index("--model") + 1], expected)

    def test_codex_unusable_config_fails_before_login_or_inference(self):
        cases = (
            (b'model = "unterminated\n', "config.toml"),
            (b"x" * (128 * 1024 + 1), "128 KiB"),
            (b'\xff', "config.toml"),
            (b'model = "invalid model"\n', "--wake-model"),
        )
        with (
            tempfile.TemporaryDirectory() as home,
            patch.dict(os.environ, {"CODEX_HOME": home}),
            patch.object(wake, "_find_codex", return_value=sys.executable),
            patch.object(wake, "_run_process") as cli,
        ):
            config = {"agent": "codex"}
            for source, message in cases:
                with self.subTest(message=message, size=len(source)):
                    (Path(home) / "config.toml").write_bytes(source)
                    with self.assertRaisesRegex(wake.WakeTransportError, message):
                        wake.preflight(config)
                    with self.assertRaisesRegex(wake.WakeTransportError, message):
                        wake.dispatch(config, TURN)
                    cli.assert_not_called()

    def test_custom_env_key_cannot_be_replaced_by_generic_cli_login(self):
        with (
            tempfile.TemporaryDirectory() as home,
            patch.dict(os.environ, {"CODEX_HOME": home}),
            patch.object(wake, "_find_codex", return_value=sys.executable),
            patch.object(wake, "_run_process", return_value=(0, b"", b"Logged in")) as cli,
        ):
            (Path(home) / "config.toml").write_text(
                'model = "local"\nmodel_provider = "fixture"\n'
                '[model_providers.fixture]\nbase_url = "http://127.0.0.1:1/v1"\n'
                'env_key = "BYOH_FAKE_MISSING_API_KEY"\n', encoding="utf-8",
            )
            config = {"agent": "codex"}
            for value in (None, "", " "):
                if value is None:
                    os.environ.pop("BYOH_FAKE_MISSING_API_KEY", None)
                else:
                    os.environ["BYOH_FAKE_MISSING_API_KEY"] = value
                with self.assertRaisesRegex(wake.WakeTransportError, "env_key"):
                    wake.preflight(config)
                with self.assertRaisesRegex(wake.WakeTransportError, "env_key"):
                    wake.dispatch(config, TURN)
            cli.assert_not_called()

    def test_codex_custom_provider_inherits_model_and_honors_explicit_override(self):
        def run_fake(command, *args, **kwargs):
            self.assertIn("--ignore-user-config", command)
            self.assertIn('model_provider="local_proxy"', command)
            self.assertIn(
                'model_providers.local_proxy.base_url="http://127.0.0.1:12345/v1"',
                command,
            )
            self.assertIn("mcp_servers={}", command)
            self.assertIn("read-only", command)
            self.assertEqual(command[command.index("code_mode_host") - 1], "--disable")
            self.assertEqual(kwargs["extra_env"], ("BYOH_TEST_CODEX_KEY",))
            chosen = command[command.index("--model") + 1]
            reply = Path(command[command.index("--output-last-message") + 1])
            reply.write_text(
                json.dumps({"text": json.dumps({"text": chosen})}), encoding="utf-8"
            )
            return 0, b'{"type":"turn.completed"}\n', b""

        with (
            tempfile.TemporaryDirectory() as home,
            patch.dict(os.environ, {"CODEX_HOME": home, "BYOH_TEST_CODEX_KEY": "fake"}),
            patch.object(wake, "_find_codex", return_value=sys.executable),
            patch.object(wake, "_run_process", side_effect=run_fake) as cli,
        ):
            (Path(home) / "config.toml").write_text(
                'model = "my-local-model"\n'
                'model_provider = "local_proxy"\n'
                '[model_providers.local_proxy]\n'
                'base_url = "http://127.0.0.1:12345/v1"\n'
                'wire_api = "responses"\n'
                'env_key = "BYOH_TEST_CODEX_KEY"\n',
                encoding="utf-8",
            )
            for override, expected in ((None, "my-local-model"), ("other/model", "other/model")):
                with self.subTest(override=override):
                    cli.reset_mock()
                    config = {"agent": "codex"}
                    if override is not None:
                        config["model"] = override
                    resolved = wake.preflight(config)
                    cli.assert_not_called()
                    self.assertEqual(wake.dispatch(resolved, TURN), {"text": expected})

    def test_codex_custom_provider_without_usable_model_requires_override(self):
        provider = (
            'model_provider = "local_proxy"\n'
            '[model_providers.local_proxy]\n'
            'base_url = "http://127.0.0.1:12345/v1"\n'
        )
        with (
            tempfile.TemporaryDirectory() as home,
            patch.dict(os.environ, {"CODEX_HOME": home}),
            patch.object(wake, "_find_codex", return_value=sys.executable),
            patch.object(wake, "_run_process") as cli,
        ):
            for model in ("", "model = 123\n", 'model = "invalid model"\n'):
                with self.subTest(model=model):
                    (Path(home) / "config.toml").write_text(model + provider, encoding="utf-8")
                    config = {"agent": "codex"}
                    with self.assertRaisesRegex(wake.WakeTransportError, "--wake-model"):
                        wake.preflight(config)
                    with self.assertRaisesRegex(wake.WakeTransportError, "--wake-model"):
                        wake.dispatch(config, TURN)
                    explicit = dict(config, model="valid-model")
                    self.assertEqual(
                        wake.preflight(explicit), dict(explicit, executable=sys.executable)
                    )
                    cli.assert_not_called()

    def test_codex_invalid_custom_provider_never_falls_back_to_openai(self):
        invalid_configs = (
            "model_provider = 123\n",
            'model_provider = "missing_provider"\n',
            (
                'model_provider = "local_proxy"\n'
                '[model_providers.local_proxy]\n'
                'base_url = "http://example.invalid/v1"\n'
            ),
        )
        with (
            tempfile.TemporaryDirectory() as home,
            patch.dict(os.environ, {"CODEX_HOME": home}),
            patch.object(wake, "_find_codex", return_value=sys.executable),
            patch.object(wake, "_run_process") as cli,
        ):
            config = {"agent": "codex", "model": "example-model"}
            for invalid in invalid_configs:
                with self.subTest(invalid=invalid):
                    (Path(home) / "config.toml").write_text(invalid, encoding="utf-8")
                    with self.assertRaisesRegex(wake.WakeTransportError, "提供方配置无效"):
                        wake.preflight(config)
                    with self.assertRaisesRegex(wake.WakeTransportError, "提供方配置无效"):
                        wake.dispatch(config, TURN)
                    cli.assert_not_called()

    def test_codex_discards_unexpected_host_tool_event(self):
        event = b'{"type":"item.started","item":{"type":"command_execution"}}'
        with self.assertRaisesRegex(wake.WakeTransportError, "意外尝试使用工具"):
            wake._read_reply(event, Path("unused"))

    def test_codex_public_intents_never_send_to_another_channel(self):
        roll = {"op": "game.roll", "data": {"expression": "1d100"}}
        reply = wake._scope_reply(
            {
                "text": "我先听听。",
                "continue": True,
                "intents": [
                    {
                        "op": "chat.send",
                        "data": {"channel": "ooc", "text": "side channel"},
                    },
                    roll,
                ],
            },
            json.loads(wake._prompt(TURN)),
        )
        self.assertEqual(reply["intents"], [roll])
        self.assertTrue(reply["continue"])

    def test_codex_private_thread_excludes_other_audiences_and_public_mutations(self):
        turn = json.loads(json.dumps(TURN))
        turn["job"].update(
            channel="dm/private", event={"id": 7, "knowers": ["seat-1", "seat-2"]}
        )
        snapshot = turn["context"]["snapshot"]
        snapshot["threads"] = [{"id": "private", "members": ["seat-1", "seat-2"]}]
        snapshot["events"].extend(
            (
                {
                    "channel": "dm/private",
                    "id": 7,
                    "text": "Same audience",
                    "knowers": ["seat-1", "seat-2"],
                },
                {
                    "channel": "dm/private",
                    "id": 8,
                    "text": "Smaller audience",
                    "knowers": ["seat-1"],
                },
            )
        )
        prompt = json.loads(wake._prompt(turn))
        self.assertEqual(
            [event["id"] for event in prompt["context"]["snapshot"]["events"]], [1, 7]
        )
        self.assertNotIn("action_receipts", prompt["job"])
        reply = wake._scope_reply(
            {
                "text": "这件事只在这里谈。",
                "continue": True,
                "intents": [
                    {
                        "op": "chat.send",
                        "data": {"channel": "ic", "text": "side channel"},
                    },
                    {"op": "game.roll", "data": {"visibility": "self_gm"}},
                ],
                "memory": {
                    "campaign": [
                        {"text": "valid memo", "event": 7},
                        {"text": "broader scope", "event": 1},
                    ]
                },
            },
            prompt,
        )
        self.assertNotIn("intents", reply)
        self.assertNotIn("continue", reply)
        self.assertEqual(
            reply["memory"], {"campaign": [{"text": "valid memo", "event": 7}]}
        )
        snapshot["threads"][0]["members"].append("seat-3")
        with self.assertRaisesRegex(wake.WakeTransportError, "接收范围已经变化"):
            wake._prompt(turn)

    def test_codex_preflight_returns_resolved_binary_without_inference(self):
        with (
            patch.object(wake, "_read_codex_config", return_value={}),
            patch.object(wake, "_find_codex", return_value=sys.executable),
            patch.object(
                wake, "_run_process", return_value=(0, b"", b"Logged in")
            ) as cli,
        ):
            config = wake.preflight({"agent": "codex", "model": "example-model"})
        self.assertEqual(
            config,
            {"agent": "codex", "model": "example-model", "executable": sys.executable},
        )
        self.assertEqual(
            cli.call_args.args[0], [sys.executable, "--no-daemon", "login", "status"]
        )

    def test_cancel_kills_cli_and_descendant_even_while_stdin_blocks(self):
        script = """
import pathlib, subprocess, sys, time
child = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)'])
pathlib.Path(sys.argv[1]).write_text(str(child.pid))
time.sleep(60)
"""
        with tempfile.TemporaryDirectory() as folder:
            pid_path = Path(folder) / "descendant"
            cancel = threading.Event()

            def cancel_after_spawn():
                until = time.monotonic() + 5
                while time.monotonic() < until:
                    if pid_path.is_file() and pid_path.stat().st_size:
                        break
                    time.sleep(0.01)
                cancel.set()

            canceller = threading.Thread(target=cancel_after_spawn)
            canceller.start()
            try:
                with self.assertRaisesRegex(wake.WakeTransportError, "已取消"):
                    wake._run_process(
                        [sys.executable, "-c", script, str(pid_path)],
                        folder,
                        cancel,
                        prompt=b"x" * 1000000,
                        timeout=10,
                    )
            finally:
                canceller.join()
            self.assertTrue(pid_path.is_file())
            pid = int(pid_path.read_text())
            try:
                self.assertTrue(process_stopped(pid))
            finally:
                if not process_stopped(pid):
                    os.kill(pid, signal.SIGTERM)


if __name__ == "__main__":
    unittest.main()
