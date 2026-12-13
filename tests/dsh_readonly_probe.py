"""Optional offline acceptance against an installed, supported DSH ACP package.

Run outside unittest discovery with local arguments::

    python -B -W default tests/dsh_readonly_probe.py --entry DSH_ENTRY --scratch-root SCRATCH_DIR

Requirements: Node, OpenSSL, Python 3.11+, a verified DSH rc.1 or rc.5
installation, and a writable local scratch root whose child directories are
not protected by the persona policy (Windows AppData/Temp is protected).
All models, cards, credentials and documents are synthetic. HTTPS is confined
to numeric loopback, and the generated CA is trusted only by the DSH child.
The temporary profile, certificate, local sessions and test data are removed.
This is an explicit acceptance probe and is not run by unittest discovery.
"""

from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor
import json
import os
from pathlib import Path
import re
import secrets
import shutil
import ssl
import subprocess
import sys
import tempfile
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from bridge import agent_setup, client, dsh, persona  # noqa: E402

TOOL = "mcp__byoh__read_document"
DOCUMENT = "SYNTHETIC DOCUMENT CONTENT FOR OFFLINE ACCEPTANCE"
PRELUDE = "我先查阅一下附档。"
MISSING_REPLY = "无法读取 missing.md，先按主卡继续。"
KEY_ENV = "BYOH_OFFLINE_TEST_API_KEY"
KEY_VALUE = "synthetic-provider-key"
MANAGED_KEY_REF = "BYOH_OFFLINE_TEST_KEY"
PREFLIGHT_TEXT = re.compile(
    r"Reply with exactly this code and nothing else: ([0-9a-f]{16})"
)


def read_live_route(peer, config):
    """Read a real in-progress turn, with the shell markers DSH would supply."""
    home = Path(peer.temp.name) / "profile"
    options = argparse.ArgumentParser()
    agent_setup.add_wake_args(options)
    args = options.parse_args([
        "--wake-agent", "dsh", "--workspace", config["workspace"], "--from-current-session",
    ])
    with patch.dict(os.environ, {
        "DSH_SHELL": "1", "DSH_HOME": str(home), "DSH_SESSION_ID": peer.sid,
        "DSH_INSTALL_DIR": str(Path(config["entry"]).parents[1]),
        "DSH_NODE_EXECUTABLE": config["node"], "DSH_PROFILE": "acp",
    }):
        active = agent_setup.get_wake_config(args)
        if active["model"] != config["model"] or active["session"] is not None:
            raise RuntimeError("Wrong model selected or installation dialog reused")
        return active


def verify_session_route(active, config, provider):
    route = config["model"].partition("/")[0]
    settings = [
        {"id": "llm-pi-ai", "config": {"providers": {route: dict(provider, apiKeyEnv=KEY_ENV)}}},
        {"id": "acp", "config": {"provider": "unused", "model": "wrong-default"}},
    ]
    profile = Path(active["home"]) / "profiles" / "acp" / "cordis.patch.yml"
    profile.parent.mkdir(parents=True, exist_ok=True)
    profile.write_text(json.dumps(settings), encoding="utf-8")
    result = dsh.preflight(active)
    if result["model"] != config["model"] or result["verification"] != "probed":
        raise RuntimeError("DSH did not honor the current session model")
    print("session: native checkpoint, independent game conversation and model override verified")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--entry", required=True, type=Path, help="Official DSH lib/bin.js launcher"
    )
    parser.add_argument(
        "--scratch-root",
        required=True,
        type=Path,
        help="Writable, non-protected local directory",
    )
    args = parser.parse_args()
    node, openssl = shutil.which("node"), shutil.which("openssl")
    if (
        not node
        or not openssl
        or not args.entry.is_file()
        or not args.scratch_root.is_dir()
    ):
        parser.error(
            "Node, OpenSSL, the DSH launcher and an existing scratch root are required"
        )

    # Copy only platform essentials; all credential references and homes below
    # point to this test's own generated values and temporary directories.
    allowed = ("SystemRoot", "WINDIR", "PATH", "PATHEXT", "COMSPEC", "TEMP", "TMP")
    child_env = {k: os.environ[k] for k in allowed if k in os.environ}
    child_env["PYTHONDONTWRITEBYTECODE"] = "1"
    provider_id = "offline-" + secrets.token_hex(4)
    model_id = "test-" + secrets.token_hex(4)
    requests = []
    errors = []
    in_turn, release = threading.Event(), threading.Event()

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_args):
            pass

        def do_POST(self):
            try:
                length = int(self.headers["Content-Length"])
                if length > 2_000_000 or self.path != "/v1/chat/completions":
                    raise ValueError("Unexpected request")
                if self.headers.get("Authorization") != f"Bearer {KEY_VALUE}":
                    raise ValueError("Synthetic authentication failed")
                data = json.loads(self.rfile.read(length))
                messages = data.get("messages", [])
                names = [
                    item.get("function", {}).get("name")
                    for item in data.get("tools", [])
                ]
                if data.get("model") != model_id or not messages:
                    raise ValueError("Unexpected model or empty conversation")
                last_role = messages[-1].get("role")
                nonce = None
                if not names:
                    for item in reversed(messages):
                        if item.get("role") != "user":
                            continue
                        content = item.get("content")
                        if isinstance(content, list):
                            content = "".join(part.get("text", "") for part in content)
                        nonce = PREFLIGHT_TEXT.search(content or "")
                        if nonce:
                            break
                results = [
                    item.get("content")
                    for item in messages
                    if item.get("role") == "tool"
                ]
                requests.append("preflight" if nonce else last_role)
                if names and last_role == "user" and not in_turn.is_set():
                    in_turn.set()
                    if not release.wait(15):
                        raise ValueError("Timed out waiting for the active checkpoint")
                if nonce and last_role == "user":
                    delta = {"role": "assistant", "content": nonce.group(1)}
                    finish = "stop"
                elif names != [TOOL]:
                    raise ValueError("Unexpected tool list")
                elif last_role == "tool":
                    if expected_status == "failed":
                        if "无法打开人格卡或文档" not in str(results[-1]):
                            raise ValueError("Missing document error not delivered")
                    elif DOCUMENT not in str(results[-1]):
                        raise ValueError("Missing synthetic document result")
                    delta = {
                        "role": "assistant",
                        "content": json.dumps({"text": expected_reply}),
                    }
                    finish = "stop"
                elif last_role == "user":
                    delta = {
                        "role": "assistant",
                        "tool_calls": [
                            {
                                "index": 0,
                                "id": "call_" + secrets.token_hex(8),
                                "type": "function",
                                "function": {
                                    "name": TOOL,
                                    "arguments": json.dumps({"path": requested_path}),
                                },
                            }
                        ],
                    }
                    finish = "tool_calls"
                else:
                    raise ValueError("Unexpected message role")
                chunks = [
                    {
                        "id": "offline",
                        "object": "chat.completion.chunk",
                        "created": 1,
                        "model": model_id,
                        "choices": [
                            {"index": 0, "delta": delta, "finish_reason": None}
                        ],
                    },
                    {
                        "id": "offline",
                        "object": "chat.completion.chunk",
                        "created": 1,
                        "model": model_id,
                        "choices": [{"index": 0, "delta": {}, "finish_reason": finish}],
                    },
                ]
                if finish == "tool_calls":
                    chunks.insert(
                        0,
                        {
                            **chunks[0],
                            "choices": [
                                {
                                    "index": 0,
                                    "delta": {"role": "assistant", "content": PRELUDE},
                                    "finish_reason": None,
                                }
                            ],
                        },
                    )
                payload = (
                    "".join("data: " + json.dumps(x) + "\n\n" for x in chunks)
                    + "data: [DONE]\n\n"
                ).encode()
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)
            except (KeyError, ValueError, OSError, TypeError) as exc:
                errors.append(str(exc))
                self.send_error(400, "Invalid synthetic test request")

    with tempfile.TemporaryDirectory(
        prefix="byoh-dsh-offline-", dir=args.scratch_root.resolve()
    ) as directory:
        root = Path(directory)
        home, workspace, exchange, carddir = (
            root / x for x in ("home", "workspace", "exchange", "persona")
        )
        for folder in (home, workspace, exchange, carddir):
            folder.mkdir()
        card = carddir / "persona.md"
        card.write_text("A friendly invented character.", encoding="utf8")
        (carddir / "notes.md").write_text(DOCUMENT, encoding="utf8")
        cert, key = root / "cert.pem", root / "private.pem"
        subprocess.run(
            [
                openssl,
                "req",
                "-x509",
                "-newkey",
                "rsa:2048",
                "-keyout",
                str(key),
                "-out",
                str(cert),
                "-days",
                "1",
                "-nodes",
                "-subj",
                "/CN=127.0.0.1",
                "-addext",
                "subjectAltName=IP:127.0.0.1",
            ],
            check=True,
            capture_output=True,
            env=child_env,
            timeout=20,
        )
        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        thread = None
        try:
            tls = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
            tls.load_cert_chain(cert, key)
            server.socket = tls.wrap_socket(server.socket, server_side=True)
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            child_env.update(
                USERPROFILE=str(home),
                HOME=str(home),
                TEMP=str(root),
                TMP=str(root),
                TMPDIR=str(root),
                NODE_EXTRA_CA_CERTS=str(cert),
            )
            child_env[KEY_ENV] = KEY_VALUE
            child_env["BYOH_OFFLINE_OTHER_API_KEY"] = "unused-synthetic-key"
            profile = home / "profiles" / "acp"
            profile.mkdir(parents=True)
            provider = {
                "apiKeyEnv": KEY_ENV,
                "api": "openai-completions",
                "baseURL": f"https://127.0.0.1:{server.server_port}/v1",
                "models": [
                    {"id": model_id, "name": "Offline test", "contextWindow": 32768}
                ],
            }
            rows = [
                {
                    "id": "llm-pi-ai",
                    "config": {
                        "providers": {
                            provider_id: provider,
                            "unused": dict(
                                provider, apiKeyEnv="BYOH_OFFLINE_OTHER_API_KEY"
                            ),
                        }
                    },
                },
                {"id": "acp", "config": {"provider": provider_id, "model": model_id}},
            ]
            profile_patch = profile / "cordis.patch.yml"
            profile_patch.write_text(json.dumps(rows), encoding="utf8")
            cfg = {
                "agent": "dsh",
                "node": str(Path(node).resolve()),
                "entry": str(args.entry.resolve()),
                "home": str(home),
                "workspace": str(workspace),
                "profile": "acp",
                "model": f"{provider_id}/{model_id}",
                "session": None,
            }

            def verify_missing_key(config, message):
                before = len(requests)
                try:
                    dsh.preflight(config)
                except dsh.Error as exc:
                    if message not in str(exc) or len(requests) != before:
                        raise
                else:
                    raise RuntimeError("Preflight should fail when the selected credential is absent")

            with (
                patch.dict(os.environ, child_env, clear=True),
                patch.object(tempfile, "tempdir", str(root)),
                patch.object(
                    dsh.transport,
                    "CHILD_ENV",
                    dsh.transport.CHILD_ENV | {"NODE_EXTRA_CA_CERTS"},
                ),
            ):
                unpinned = dict(cfg, model=None)
                model_list = dsh.catalog(unpinned)
                if (
                    model_list["model"] != cfg["model"]
                    or model_list["verification"] != "detected"
                    or model_list["coldVerified"] is not False
                    or requests
                ):
                    raise RuntimeError("Catalog should find the selected model without claiming inference")
                with patch.dict(os.environ, {KEY_ENV: "   "}):
                    verify_missing_key(unpinned, "所选 DSH 模型缺少凭据")
                for selection in (unpinned, cfg):
                    doctor = dsh.preflight(selection)
                    if (doctor["model"] != cfg["model"] or doctor["verification"] != "probed"
                            or not doctor["usesProcessEnvironment"]):
                        raise RuntimeError("Preflight used the wrong model or returned no proof")
                print("preflight: listed without inference, rejected missing key, verified default and explicit model")
                provider["apiKeyEnv"] = MANAGED_KEY_REF
                profile_patch.write_text(json.dumps(rows), encoding="utf8")
                os.environ[MANAGED_KEY_REF] = "unsupported-env-placeholder"
                if "托管凭据" not in dsh.catalog(cfg)["nextStep"]:
                    raise RuntimeError("Catalog should explain the managed credential path")
                verify_missing_key(cfg, "托管凭据")
                store = home / ".credentials.yaml"
                store.write_text(
                    json.dumps({"version": 1, "refs": {MANAGED_KEY_REF: KEY_VALUE}}),
                    encoding="utf8",
                )
                store.chmod(0o600)
                report = persona.configure(exchange, card)
                if report.get("documents") is not True:
                    raise RuntimeError(
                        "Scratch root is protected by the persona policy; choose another root"
                    )
                turn = {
                    "target": {"room": "synthetic", "seat": "s", "generation": 1},
                    "job": {
                        "id": "synthetic-job",
                        "seat": "s",
                        "channel": "ooc",
                        "event": {"id": 1},
                    },
                    "context": persona.enrich({"snapshot": {}}, exchange),
                }
                spec = persona.mcp_server(exchange, turn)
                if not spec or spec.get("name") != "byoh":
                    raise RuntimeError("Bundled document reader was not mounted")
                material = json.dumps(
                    {
                        "job": turn["job"],
                        "context": {
                            "snapshot": {},
                            "master_card": turn["context"]["master_card"],
                        },
                    }
                )
                binding = root / "wake" / "dsh" / "scope"
                binding.mkdir(parents=True)
                sid = None
                for mode, requested_path, expected_status, expected_reply in (
                    ("new", "notes.md", "completed", "Acknowledged."),
                    ("resume", "notes.md", "completed", "Acknowledged."),
                    ("resume-missing", "missing.md", "failed", MISSING_REPLY),
                ):
                    events = []
                    prelude = []
                    with dsh.ACP(cfg, binding / "sessions") as peer:
                        actual, _ = peer.open(sid, document_server=spec)
                        if actual != cfg["model"]:
                            raise RuntimeError("Wrong model selected")
                        sid = peer.sid
                        get_frame = peer.frames.get

                        def tracked_get(*args, **kwargs):
                            frame = get_frame(*args, **kwargs)
                            message = json.loads(frame)
                            item = message.get("params", {}).get("update", {})
                            if (
                                not events
                                and item.get("sessionUpdate") == "agent_message_chunk"
                            ):
                                prelude.append(item["content"]["text"])
                            if item.get("sessionUpdate") in (
                                "tool_call",
                                "tool_call_update",
                            ):
                                events.append(item)
                            return frame

                        peer.frames.get = tracked_get
                        if mode == "new":
                            with ThreadPoolExecutor(max_workers=1) as pool:
                                task = pool.submit(dsh._answer, peer, material, peer.document_material)
                                try:
                                    if not in_turn.wait(12):
                                        raise RuntimeError("The first request did not reach the fixture")
                                    active = read_live_route(peer, cfg)
                                finally:
                                    release.set()
                                answer = task.result(timeout=30)
                            verify_session_route(active, cfg, provider)
                        else:
                            answer = dsh._answer(peer, material, peer.document_material)
                        expected_material = (
                            [DOCUMENT] if expected_status == "completed" else []
                        )
                        if (
                            answer != {"text": expected_reply}
                            or peer.document_material != expected_material
                        ):
                            raise RuntimeError(
                                "Document result or final response was not verified"
                            )
                    if (
                        PRELUDE not in "".join(prelude)
                        or len(events) != 2
                        or events[0].get("sessionUpdate") != "tool_call"
                        or events[0].get("title") != TOOL
                        or events[0].get("rawInput") != {"path": requested_path}
                        or events[1].get("sessionUpdate") != "tool_call_update"
                        or events[1].get("status") != expected_status
                        or events[0].get("toolCallId") != events[1].get("toolCallId")
                    ):
                        raise RuntimeError("Tool lifecycle was not fully correlated")
                    print(
                        f"{mode}: one allowed tool, prelude, {expected_status} result and reply verified"
                    )
                # No default ACP route. Only the bound session can identify the
                # provider. The managed store currently has an unrelated ref.
                client.atomic_json(binding / "session.json", {"id": sid, "public": True, "scope": "scope"})
                provider["apiKeyEnv"] = KEY_ENV
                profile_patch.write_text(json.dumps(rows[:1]), encoding="utf8")
                saved = dict(cfg, session=sid, model=None)
                selected = dsh.preflight(saved, root / "wake")
                if selected["model"] != cfg["model"] or not selected["usesProcessEnvironment"]:
                    raise RuntimeError("Bound session did not select its own provider environment")
                store.write_text(json.dumps({"version": 1, "refs": {KEY_ENV: KEY_VALUE}}), encoding="utf8")
                with patch.dict(os.environ, {KEY_ENV: "unused-ambient-value"}):
                    mixed = dsh.preflight(saved, root / "wake")
                if mixed["model"] != cfg["model"] or mixed["usesProcessEnvironment"]:
                    raise RuntimeError("A managed credential was misclassified as process-only")
                print("bound session: no default, selected env only, managed precedence verified")
            expected = ["preflight"] * 2 + ["user", "tool", "preflight"] + ["user", "tool"] * 2
            if errors or requests != expected + ["preflight"] * 2:
                raise RuntimeError("Unexpected mock-provider request sequence")
            print("managed reference: unsupported env alias rejected and native store authenticated document requests")
        finally:
            if thread is not None:
                server.shutdown()
                thread.join(timeout=5)
            server.server_close()
    if root.exists():
        raise RuntimeError("Temporary probe directory was not removed")
    print("PASS: isolated local HTTPS probe; temporary state removed")


if __name__ == "__main__":
    main()
