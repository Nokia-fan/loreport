"""Offline ACP protocol and disposable-site integration checks. No user account."""

import contextlib
import json
import os
import secrets
import subprocess
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from bridge import client, dsh, portable, wake, wake_transports
from storage import uid
from test_bridge import FakeServer


def options(model, *others):
    return {
        "configOptions": [
            {
                "id": "model",
                "category": "model",
                "currentValue": json.dumps(["p", model]),
                "options": [
                    {
                        "options": [
                            {"value": json.dumps(["p", name])}
                            for name in (model, *others)
                        ]
                    }
                ],
            }
        ]
    }


class TurnPromptTests(unittest.TestCase):
    def prompt(self, turn, answer=None, *, omit_trigger=True):
        material = wake_transports._prompt(turn, omit_trigger=omit_trigger)
        peer = Mock()
        peer.prompt.return_value = json.dumps(answer or {"text": "收到"})
        reply = dsh._answer(peer, material)
        header, body = peer.prompt.call_args.args[0].rsplit("\n", 1)
        self.assertLess(len(header), 850)
        self.assertIn("in character", header)
        self.assertIn("no Markdown or extra text", header)
        self.assertNotIn("QQ", header)
        self.assertNotIn("Codex", header)
        return header, json.loads(body), reply

    def test_trigger_removed_from_history_and_public_memories_only(self):
        events = [{"id": i, "channel": "ic", "text": f"发言 {i}"} for i in range(1, 26)]
        events[-1].update(text="开门", name="团友", seat="player")
        events[-2]["text"] = "开门"  # A different message with the same words.
        turn = {
            "job": {"channel": "ic", "text": "开门", "event": events[-1]},
            "context": {
                "snapshot": {"id": "r", "me": {"role": "pl"}, "events": events},
                "shared_persona": {
                    "public_memories": [
                        {"source": {"room": "r", "event": i}} for i in (4, 25)
                    ]
                },
            },
        }
        original = wake_transports._prompt(turn)
        header, data, _ = self.prompt(turn)
        self.assertIn('{"op":"game.roll","data":{"expression":"1d100"}}', header)
        self.assertIn("action_receipts", header)
        self.assertNotIn("room.archive", header)
        self.assertNotIn("game.end_turn", header)
        self.assertEqual(data["job"]["text"], "开门")
        self.assertEqual(
            data["job"]["event"], {"id": 25, "name": "团友", "seat": "player"}
        )
        context = data["context"]
        # Pre-truncation omission preserves all 24 prior events instead of spending a slot on the trigger.
        self.assertEqual(context["snapshot"]["events"], events[:-1])
        self.assertEqual(context["public_memories"], [events[3]])
        self.assertEqual(original, wake_transports._prompt(turn))
        self.assertIn(events[-1], json.loads(original)["context"]["snapshot"]["events"])
        # Direct callers passing material projected without omit_trigger still drop the duplicate.
        _, fallback_data, _ = self.prompt(turn, omit_trigger=False)
        self.assertEqual(fallback_data["context"]["snapshot"]["events"], events[1:-1])
        self.assertEqual(fallback_data["context"]["public_memories"], [events[3]])

    def test_long_trigger_does_not_starve_prior_history_budget(self):
        long_text = "长剧情描述" * 1400  # ~21 KB UTF-8, fits inside 24 KB recent_bytes.
        events = [
            {"id": i, "channel": "ic", "text": f"前文事件 {i} " + ("内容" * 40)}
            for i in range(1, 17)
        ]
        trigger = {"id": 17, "channel": "ic", "text": long_text, "name": "KP", "seat": "kp"}
        turn = {
            "job": {"channel": "ic", "text": long_text, "event": trigger},
            "context": {
                "snapshot": {
                    "id": "r",
                    "me": {"role": "pl"},
                    "events": events + [trigger],
                }
            },
        }
        _, data, _ = self.prompt(turn, omit_trigger=True)
        self.assertEqual(data["job"]["text"], long_text)
        self.assertEqual(data["context"]["snapshot"]["events"], events)
        # Default Codex/QQ projection behavior remains untouched.
        default_events = json.loads(wake_transports._prompt(turn))["context"]["snapshot"]["events"]
        self.assertIn(trigger, default_events)
        self.assertLess(len(default_events), len(events) + 1)

    def test_keep_history_when_trigger_is_missing_or_different(self):
        event = {"channel": "ic", "id": 5, "text": "继续"}
        for channel, source, text in (
            ("ic", {}, "继续"),
            ("ic", {"id": 5}, "其他任务"),
            ("ooc", {"id": 5}, "继续"),
        ):
            with self.subTest(channel=channel, source=source, text=text):
                header, data, _ = self.prompt(
                    {
                        "job": {"channel": channel, "event": source, "text": text},
                        "context": {
                            "snapshot": {"me": {"role": "kp"}, "events": [event]}
                        },
                    }
                )
                self.assertEqual(data["context"]["snapshot"]["events"], [event])
                self.assertEqual("room.archive" in header, channel == "ic")
                self.assertIn('{"op":"game.roll","data":{"expression":"1d100"}}', header)

    def test_closed_rooms_and_combat_turns_receive_matching_action_instructions(self):
        for snapshot_extra in ({"kind": "lounge"}, {"archived": True}):
            with self.subTest(room=snapshot_extra):
                header, _, _ = self.prompt(
                    {
                        "job": {"channel": "ooc", "event": {"id": 1}, "text": "闲聊"},
                        "context": {
                            "snapshot": {
                                "me": {"role": "kp"},
                                "events": [],
                                **snapshot_extra,
                            }
                        },
                    }
                )
                self.assertIn("thread.create", header)
                self.assertNotIn("game.*", header)
                self.assertNotIn("game.roll", header)
                self.assertNotIn("scene.*", header)
                self.assertNotIn("module.save", header)
                self.assertNotIn("room.archive", header)

        combat_turn = {
            "job": {
                "channel": "ic",
                "seat": "s1",
                "decision": "combat",
                "event": {"id": 2},
                "text": "轮到你行动",
            },
            "context": {"snapshot": {"me": {"id": "s1", "role": "pl"}, "events": []}},
        }
        combat_header, _, _ = self.prompt(combat_turn)
        self.assertIn('{"op":"game.end_turn","data":{}}', combat_header)

        reaction_turn = {
            "job": dict(combat_turn["job"]),
            "context": {
                "snapshot": {
                    "me": {"id": "s1", "role": "pl"},
                    "events": [],
                    "game": {"reaction": {"seat": "s1", "reason": "dodge"}},
                }
            },
        }
        reaction_header, _, _ = self.prompt(reaction_turn)
        self.assertNotIn("game.end_turn", reaction_header)

    def test_private_trigger_stays_citable_without_exposing_other_audiences(self):
        current = {
            "channel": "dm/thread",
            "id": 8,
            "text": "看纸条",
            "knowers": ["a", "b"],
        }
        turn = {
            "job": {"channel": "dm/thread", "event": current, "text": current["text"]},
            "context": {
                "snapshot": {
                    "threads": [{"id": "thread", "members": ["a", "b"]}],
                    "events": [
                        dict(current, id=6, knowers=["a"], text="不可见"),
                        dict(current, id=7, channel="dm/other", text="其他线程"),
                        current,
                    ],
                }
            },
        }
        memo = {"event": 8, "text": "纸条"}
        header, data, reply = self.prompt(
            turn,
            {
                "text": "看到了",
                "intents": [{"op": "game.roll", "data": {"expression": "1d6"}}],
                "continue": True,
                "memory": {"campaign": [memo, {"event": 6, "text": "越权"}]},
            },
        )
        self.assertNotIn("intents", header)
        self.assertNotIn("game.roll", header)
        self.assertNotIn("room.archive", header)
        self.assertEqual(data["job"]["text"], current["text"])
        self.assertNotIn("events", data["context"]["snapshot"])
        self.assertEqual(reply, {"text": "看到了", "memory": {"campaign": [memo]}})
        turn["context"]["snapshot"]["threads"][0]["members"].append("c")
        with self.assertRaises(dsh.Error):
            self.prompt(turn)


class NativeProtocolTests(unittest.TestCase):
    def test_existing_model_preserved_and_explicit_switch_verified(self):
        cfg = {"workspace": str(Path.cwd()), "model": None}
        peer = dsh.ACP(cfg, Path.cwd())
        peer.call = Mock(return_value=options("current", "alternate"))
        self.assertEqual(peer.open("existing")[0], "p/current")
        peer.call.assert_called_once_with(
            "session/resume", sessionId="existing", cwd=cfg["workspace"], mcpServers=[]
        )
        cfg["model"] = "p/alternate"
        peer.call.side_effect = [options("current", "alternate"), options("alternate")]
        self.assertEqual(peer.open("existing")[0], "p/alternate")
        self.assertEqual(peer.call.call_args.args, ("session/set_config_option",))
        for results in (
            [options("current")],
            [options("current", "alternate"), options("current")],
        ):
            peer.call.side_effect = results
            with self.assertRaises(dsh.Error):
                peer.open("existing")

    def test_end_turn_without_answer_foreign_frames_and_tool_requests_rejected(self):
        for update in (
            None,
            "agent_thought_chunk",
            "tool_call",
            "foreign",
            "permission",
        ):
            peer = dsh.ACP({}, Path.cwd())
            peer.sid = "target"
            peer.send = Mock()
            if update == "permission":
                frame = {"id": 7, "method": "session/request_permission"}
            else:
                frame = {
                    "method": "session/update",
                    "params": {
                        "sessionId": "other" if update == "foreign" else "target",
                        "update": {
                            "sessionUpdate": update,
                            "content": {"type": "text", "text": "secret"},
                        },
                    },
                }
            if update:
                peer.frames.put(json.dumps(frame))
            peer.frames.put(json.dumps({"id": 1, "result": {"stopReason": "end_turn"}}))
            with self.assertRaises(dsh.Error) as error:
                peer.prompt("check")
            self.assertNotIn("secret", str(error.exception))
            if update == "permission":
                self.assertEqual(
                    peer.send.call_args.args[0]["result"]["outcome"]["outcome"],
                    "cancelled",
                )

    def test_preflight_fails_closed_on_invalid_auth_or_different_resumed_model(self):
        with patch.object(dsh, "ACP") as cls:
            peer = cls.return_value.__enter__.return_value
            peer.open.return_value = ("p/one", ["p/one"])
            peer.prompt.return_value = "not authenticated"
            with self.assertRaises(dsh.Error):
                dsh.preflight({"session": None})
            peer.prompt.side_effect = lambda text: text.split()[-1]
            peer.open.side_effect = [("p/one", []), ("p/two", [])]
            with self.assertRaises(dsh.Error):
                dsh.preflight({"session": None})

    def test_scope_isolates_dms_and_generation_even_at_same_workspace(self):
        turn = {
            "target": {"room": "one", "seat": "agent", "generation": 1},
            "context": {"snapshot": {"accessRevision": 2}},
            "job": {"channel": "ic", "event": {"knowers": ["one", "two"]}},
        }
        cfg = {"workspace": str(Path.cwd()), "session": None}

        def scope():
            return dsh.bind_session(cfg, Path.cwd(), turn)[2]

        values = {scope()}
        turn["job"]["channel"] = "dm/one"
        values.add(scope())
        turn["job"]["event"]["knowers"].append("third")
        values.add(scope())
        turn["context"]["snapshot"]["accessRevision"] += 1
        values.add(scope())
        turn["target"]["generation"] += 1
        values.add(scope())
        self.assertEqual(len(values), 5)

    def test_disabled_tools_and_no_embedded_transport_credentials(self):
        self.assertEqual(len(dsh.DISABLED), len(set(dsh.DISABLED)))
        self.assertTrue(
            {
                "tool-pwsh",
                "tool-bash",
                "tool-fs",
                "tool-plugin-manager",
                "tool-jobs",
                "tool-web",
                "tool-subagent",
                "tool-workflow",
                "tool-skill",
                "mcp-resources",
            }
            <= set(dsh.DISABLED)
        )
        with patch.dict(
            "os.environ",
            {
                "NODE_OPTIONS": "unsafe",
                "DEEPSEEK_API_KEY": "secret",
                "BYOH_TOKEN": "private",
            },
        ):
            self.assertTrue(
                set(dsh.environment()).isdisjoint(
                    {"NODE_OPTIONS", "DEEPSEEK_API_KEY", "BYOH_TOKEN"}
                )
            )

    def test_acp_environment_forwards_only_the_selected_explicit_api_key(self):
        ambient = {
            "NODE_OPTIONS": "unsafe",
            "BYOH_TOKEN": "private",
            "SSH_PRIVATE_KEY": "private-signing-key",
            "AWS_ACCESS_KEY_ID": "cloud-access-id",
            "BYOH_OFFLINE_TEST_KEY": "unsupported-alias-key",
            "SELECTED_API_KEY": "selected-key",
            "UNRELATED_API_KEY": "unrelated-key",
        }
        capabilities = {
            "agentCapabilities": {
                "sessionCapabilities": dict.fromkeys(("list", "resume", "close"))
            }
        }
        for provider, reference, expected in (
            ("selected", "SELECTED_API_KEY", {"SELECTED_API_KEY": "selected-key"}),
            ("selected", "EMPTY_API_KEY", {}),
            (None, "SELECTED_API_KEY", {}),
            ("built-in", "SELECTED_API_KEY", {}),
            ("selected", "MISSING_API_KEY", {}),
            ("selected", "NODE_OPTIONS", {}),
            ("selected", "BYOH_TOKEN", {}),
            ("selected", "SSH_PRIVATE_KEY", {}),
            ("selected", "AWS_ACCESS_KEY_ID", {}),
            ("selected", "BYOH_OFFLINE_TEST_KEY", {}),
        ):
            with (
                self.subTest(provider=provider, reference=reference),
                tempfile.TemporaryDirectory() as tmp,
                patch.dict("os.environ", ambient, clear=True),
                patch.object(dsh, "settings") as settings,
                patch.object(dsh.subprocess, "Popen") as spawn,
            ):
                os.environ["EMPTY_API_KEY"] = "   "
                providers = {
                    "selected": {"apiKeyEnv": reference},
                    "unrelated": {"apiKeyEnv": "UNRELATED_API_KEY"},
                }
                settings.return_value = (
                    [{"id": "llm-pi-ai", "config": {"providers": providers}}],
                    {"provider": provider} if provider else {},
                    None,
                )
                peer = dsh.ACP({"node": "node", "entry": "entry"}, tmp)
                peer.call = Mock(return_value=capabilities)
                spawn.return_value.stdout.readline.return_value = b""
                with peer:
                    kwargs = spawn.call_args.kwargs
                    patch_file = Path(spawn.call_args.args[0][-1]).read_text(encoding="utf8")
                    extra_env = {
                        key: value for key, value in kwargs["env"].items()
                        if key not in ("DSH_HOME", "DSH_TELEMETRY_DISABLED")
                    }
                    self.assertEqual(extra_env, expected)
                    for value in ambient.values():
                        self.assertNotIn(value, patch_file)

    def test_provider_credential_cannot_reference_the_runtime_environment(self):
        for name in ("PATH", "http_proxy", "DSH_HOME", "DSH_TELEMETRY_DISABLED"):
            with self.subTest(name=name):
                self.assertFalse(dsh._valid_provider_config("example", {"apiKeyEnv": name}))

    def test_env_authenticated_acp_refuses_a_restored_different_provider(self):
        peer = dsh.ACP({"workspace": str(Path.cwd()), "model": None}, Path.cwd())
        peer.credential_provider = "another-provider"
        peer.call = Mock(return_value=options("current"))
        with self.assertRaisesRegex(dsh.Error, "提供方不一致"):
            peer.open("existing")
        peer.call.assert_called_once()

    def test_provider_errors_do_not_expose_arbitrary_keys(self):
        peer = dsh.ACP({}, Path.cwd())
        secret = "any-format-test-key"
        failure = peer._acp_error("session/prompt", {"message": f"Rejected {secret}"})
        self.assertNotIn(secret, failure)
        missing = peer._acp_error(
            "session/prompt", {"message": f"no credential for provider route: {secret}"}
        )
        self.assertNotIn(secret, missing)
        self.assertIn("doctor", missing)

    def test_unbound_or_private_session_is_never_adopted(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(dsh, "ACP") as cls:
            root = Path(tmp)
            cfg = {"session": "unrelated", "model": "p/alternate"}
            for directory in (None, root):
                with self.assertRaises(dsh.Error):
                    dsh.preflight(cfg, directory)
            client.atomic_json(
                root / "dsh" / "scope" / "session.json",
                {"id": "unrelated", "public": False},
            )
            with self.assertRaises(dsh.Error):
                dsh.preflight(cfg, root)
            cls.assert_not_called()

    def test_explicit_game_session_resolves_its_actual_route_before_preflight_and_play(self):
        turn = {
            "key": "a" * 64,
            "target": {"room": "one", "seat": "s", "generation": 1},
            "job": {"seat": "s", "channel": "ic", "id": "one", "expires": time.time() + 60,
                    "event": {"channel": "ic", "knowers": "public"}},
            "context": {"snapshot": {"id": "one", "accessRevision": 2}},
        }
        with tempfile.TemporaryDirectory() as tmp, patch.object(dsh, "ACP") as acp:
            root = Path(tmp)
            config = dict(workspace=tmp, home=tmp, session="existing", model=None, profile="acp")
            binding, _, identity, _ = dsh.bind_session(config, root, turn)
            client.atomic_json(binding / "session.json", {"id": "existing", "public": True, "scope": identity})
            chosen = "bound/kimi/k3[1m]"
            launches = []

            def peer(cfg, *_args, **kwargs):
                launches.append((cfg["model"], kwargs))
                session = Mock()
                session.open.return_value = (chosen, [chosen])
                session.sid = "existing"
                session.credential_provider = "bound" if cfg["model"] == chosen else None
                session.prompt.side_effect = lambda text, *a, **kw: (
                    text.split()[-1] if text.startswith("Reply with exactly") else '{"text":"ok"}'
                )
                return contextlib.nullcontext(session)

            acp.side_effect = peer
            result = dsh.preflight(config, root)
            self.assertEqual([item[0] for item in launches], [None, chosen, chosen])
            self.assertTrue(result["usesProcessEnvironment"])
            self.assertEqual(result["model"], chosen)
            launches.clear()
            listener = Mock(config=config, directory=root)
            listener.stopped.return_value = False
            listener.exchange.poll.return_value = turn
            listener.exchange.receipt.return_value = {"result": "published", "eventId": 1}
            self.assertEqual(dsh.play(listener, turn), "published")
            self.assertEqual([item[0] for item in launches], [None, chosen])
            self.assertIsNone(config["model"])

    def test_lost_commit_reconciles_same_identity_and_never_guesses_publication(self):
        with tempfile.TemporaryDirectory() as tmp:
            adapter = client.FileAdapter(Path(tmp), strict_access=True)
            job = {"id": "example", "step": 1}
            data = {"job": job["id"], "text": "answer", "channel": "ic"}
            key = adapter.exchange_key(job)
            adapter.pending_replies[key] = (job, data)
            server = Mock()
            server.action.side_effect = [client.TransportError("lost"), {"eventId": 4}]
            with self.assertRaises(client.TransportError):
                adapter.reconcile(server, [])
            self.assertNotIn(key, adapter.receipts)
            adapter.reconcile(server, [])
            self.assertEqual(
                adapter.receipts[key], {"result": "published", "eventId": 4}
            )
            self.assertFalse(adapter.pending_replies)
            self.assertEqual(*server.action.call_args_list)
            server.action.assert_called_with("bridge.reply", data, "job:example")

    def test_missing_followup_or_unconfirmed_publication_only_aborts(self):
        import time

        turn = {
            "key": "a" * 64,
            "target": {"room": "one", "seat": "s", "generation": 1},
            "job": {
                "seat": "s",
                "channel": "ic",
                "id": "id",
                "expires": time.time() + 60,
                "event": {"channel": "ic", "knowers": "public"},
            },
            "context": {"snapshot": {"id": "one", "accessRevision": 2}},
        }
        for receipt in (
            {"result": "continued"},
            {"result": "published", "eventId": 0},
            {"result": "unknown"},
        ):
            with (
                self.subTest(receipt=receipt),
                tempfile.TemporaryDirectory() as tmp,
                patch.object(dsh, "ACP") as cls,
            ):
                listener = Mock()
                listener.stopped.return_value = False
                listener.config = {"workspace": tmp, "session": None}
                listener.directory = Path(tmp)
                listener.exchange.poll.side_effect = [turn, turn, None]
                listener.exchange.receipt.return_value = receipt
                peer = cls.return_value.__enter__.return_value
                peer.sid = "temporary"
                peer.prompt.return_value = '{"text":"one"}'
                if receipt["result"] == "continued":
                    listener.exchange.poll.side_effect = [
                        turn,
                        turn,
                        wake.BridgeStopped("offline"),
                    ]
                    with self.assertRaises(wake.BridgeStopped):
                        dsh.play(listener, turn)
                else:
                    self.assertEqual(dsh.play(listener, turn), "unknown")
                self.assertIs(peer.awaiting_receipt, True)
                self.assertEqual(listener.exchange.reply.call_count, 1)

    def test_unknown_bundle_fails_before_boot(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cfg = dict(
                agent="dsh",
                node=str(root / "node"),
                entry=str(root / "dsh/lib/bin.js"),
                home=tmp,
                workspace=tmp,
                profile="acp",
                model=None,
                session=None,
            )
            with patch("subprocess.Popen") as spawn, self.assertRaises(dsh.Error):
                with dsh.ACP(cfg, root):
                    self.fail()
            spawn.assert_not_called()

    def test_receipts_and_response_loss_do_not_repeat_inference(self):
        for raw, kind in (
            ({"eventId": 41}, "published"),
            ({"draftPending": True}, "draft_pending"),
            ({"discarded": True}, "discarded"),
            ({}, "unknown"),
            ({"eventId": True}, "unknown"),
        ):
            with self.subTest(kind=kind), tempfile.TemporaryDirectory() as tmp:
                memory = client.Memory(Path(tmp) / "memory")
                memory.root.mkdir()
                memory.initialize(
                    {"room": "r", "owner": "o", "persona": "p", "seat": "s"}
                )
                adapter = client.FileAdapter(Path(tmp) / "exchange")
                server = FakeServer()
                server.action = Mock(side_effect=[client.TransportError("lost"), raw])
                adapter.respond = Mock(return_value={"text": "one"})
                job = server.state()["jobs"][0]
                for _ in range(2):
                    client.process_once(
                        server, memory, adapter, "admin", client.HostPolicy({})
                    )
                adapter.respond.assert_called_once()
                self.assertEqual(server.action.call_count, 2)
                self.assertEqual(*server.action.call_args_list)
                self.assertEqual(
                    adapter.receipts[adapter.exchange_key(job)]["result"], kind
                )

    def test_answer_strips_think_and_fences_sanitizes_nulls_and_rejects_plain_errors(
        self,
    ):
        material = json.dumps(
            {
                "job": {"channel": "ic", "event": {"id": 7}},
                "context": {"snapshot": {"events": [{"id": 7, "channel": "ic"}]}},
            }
        ).encode("utf-8")
        peer = Mock()
        peer.prompt.return_value = (
            "<think>check door</think>\n"
            "```json\n"
            '{"text": "我推开木门。", "aside": null, "intents": null, "memory": null}\n'
            "```"
        )
        self.assertEqual(dsh._answer(peer, material), {"text": "我推开木门。"})

        peer.prompt.return_value = (
            "~~~\n"
            '{"text": "先听动静。", "aside": "小心陷阱", "intents": "bad"}\n'
            "~~~"
        )
        self.assertEqual(dsh._answer(peer, material), {"text": "先听动静。"})

        peer.prompt.return_value = "Error: 401 unauthorized"
        with self.assertRaises(dsh.Error):
            dsh._answer(peer, material)

    def test_listen_retries_precommit_failures_and_never_retries_unknown(self):
        import time

        turn = {
            "key": "b" * 64,
            "target": {"room": "one", "seat": "s", "generation": 1},
            "job": {
                "seat": "s",
                "channel": "ic",
                "id": "job-retry",
                "step": 0,
                "expires": time.time() + 60,
                "event": {"channel": "ic", "knowers": "public"},
            },
            "context": {"snapshot": {"id": "one", "accessRevision": 2}},
        }
        with tempfile.TemporaryDirectory() as tmp:
            directory = Path(tmp)
            cfg = {"agent": "dsh", "workspace": tmp, "session": None}
            ex = Mock()
            polls = []

            def poll(*, skip=(), require_verified=False):
                polls.append(list(skip))
                if turn["key"] in skip:
                    raise wake.BridgeStopped("done")
                return turn

            ex.poll.side_effect = poll
            listener = wake.Listener(ex, cfg, directory)
            # First run fails pre-commit -> marked retrying (not permanently skipped).
            with (
                patch.object(dsh, "play", side_effect=dsh.Error("transient")),
                patch.object(wake, "POLL_INTERVAL", 0),
            ):
                dsh.listen(listener)
            rec = listener.records[turn["key"]]
            self.assertEqual(rec["status"], "retrying")
            self.assertEqual(rec["attempts"], 1)
            self.assertEqual(listener.last_reply["result"], "retrying")

            # Simulate restart after terminal failure -> retry_previous_failures works without self-cancel.
            listener.mark(turn, "failed", 3)
            restarted = wake.Listener(ex, cfg, directory)
            restarted.retry_previous_failures()
            with (
                patch.object(dsh, "play", return_value="published") as play_mock,
                patch.object(wake, "POLL_INTERVAL", 0),
            ):
                dsh.listen(restarted)
            play_mock.assert_called_once()
            self.assertEqual(restarted.records[turn["key"]]["status"], "published")
            self.assertEqual(restarted.last_reply["result"], "published")

            # Post-commit error (committed=True) must become unknown and never retry.
            ex2 = Mock()
            ex2.poll.side_effect = poll
            listener2 = wake.Listener(ex2, cfg, Path(tmp) / "u")
            listener2.directory.mkdir()

            def post_commit_fail(_listener, _turn, *, attempts=1, state=None):
                if state is not None:
                    state["committed"] = True
                raise dsh.Error("late error")

            with (
                patch.object(dsh, "play", side_effect=post_commit_fail),
                patch.object(wake, "POLL_INTERVAL", 0),
            ):
                dsh.listen(listener2)
            self.assertEqual(listener2.records[turn["key"]]["status"], "unknown")
            # Restarting must still skip unknown.
            restarted2 = wake.Listener(ex2, cfg, listener2.directory)
            restarted2.retry_previous_failures()
            self.assertEqual(restarted2.records[turn["key"]]["status"], "unknown")

    def test_listen_retries_precommit_bridge_unverified_and_keeps_postcommit_unknown(
        self,
    ):
        import time

        current = {
            "key": "c" * 64,
            "target": {"room": "one", "seat": "s", "generation": 1},
            "job": {
                "seat": "s",
                "channel": "ic",
                "id": "job-unverified",
                "step": 0,
                "expires": time.time() + 60,
                "event": {"channel": "ic", "knowers": "public"},
            },
            "context": {"snapshot": {"id": "one", "accessRevision": 2}},
        }

        class FakeACP:
            def __init__(self, _config, _root, check=lambda: None):
                self.check = check
                self.sid = "acp-session"
                self.awaiting_receipt = False
                self.prompts = 0

            def __enter__(self):
                self.check()
                return self

            def __exit__(self, *_exc):
                return False

            def open(self, _sid=None):
                return ("p/one", ["p/one"])

            def prompt(self, _text):
                self.prompts += 1
                return '{"text":"verified answer"}'

        # 1. Pre-commit BridgeUnverified before ACP launch -> retries with backoff, then succeeds.
        with tempfile.TemporaryDirectory() as tmp:
            directory = Path(tmp)
            cfg = {"agent": "dsh", "workspace": tmp, "session": None}
            ex = Mock()
            ex.session = "sess-1"
            checked = {"count": 0}
            acp_instances = []

            def make_acp(config, root, check=lambda: None):
                peer = FakeACP(config, root, check)
                acp_instances.append(peer)
                return peer

            def poll(*, key=None, skip=(), target=None, require_verified=False):
                if key is not None:
                    checked["count"] += 1
                    if checked["count"] == 1:
                        raise wake.BridgeUnverified(
                            "The bridge is refreshing authorization."
                        )
                    return current
                if current["key"] in skip:
                    raise wake.BridgeStopped("done")
                return current

            ex.poll.side_effect = poll
            ex.reply.return_value = {"queued": True}
            ex.receipt.return_value = {"result": "published", "eventId": 12}
            listener = wake.Listener(ex, cfg, directory)
            with (
                patch.object(dsh, "ACP", side_effect=make_acp),
                patch.object(wake, "RETRY_DELAYS", (0, 0)),
                patch.object(wake, "POLL_INTERVAL", 0),
            ):
                dsh.listen(listener)
            self.assertEqual(ex.reply.call_count, 1)
            self.assertEqual(len(acp_instances), 2)
            self.assertEqual(acp_instances[0].prompts, 0)
            self.assertEqual(acp_instances[1].prompts, 1)
            self.assertEqual(listener.records[current["key"]]["status"], "published")
            self.assertEqual(listener.records[current["key"]]["attempts"], 2)
            self.assertEqual(listener.last_reply["result"], "published")

        # 2. Persistent pre-commit BridgeUnverified stops after bounded retries -> failed.
        with tempfile.TemporaryDirectory() as tmp:
            directory = Path(tmp)
            cfg = {"agent": "dsh", "workspace": tmp, "session": None}
            ex = Mock()
            ex.session = "sess-1"

            def always_unverified(
                *, key=None, skip=(), target=None, require_verified=False
            ):
                if key is not None:
                    raise wake.BridgeUnverified("still refreshing")
                if current["key"] in skip:
                    raise wake.BridgeStopped("done")
                return current

            ex.poll.side_effect = always_unverified
            listener = wake.Listener(ex, cfg, directory)
            with (
                patch.object(dsh, "ACP", side_effect=FakeACP),
                patch.object(wake, "RETRY_DELAYS", (0, 0)),
                patch.object(wake, "POLL_INTERVAL", 0),
            ):
                dsh.listen(listener)
            self.assertEqual(ex.reply.call_count, 0)
            self.assertEqual(listener.records[current["key"]]["status"], "failed")
            self.assertEqual(listener.records[current["key"]]["attempts"], 3)
            self.assertEqual(listener.last_reply["result"], "failed")

        # 3. Scope/audience change before retry cancels instead of re-sending.
        with tempfile.TemporaryDirectory() as tmp:
            directory = Path(tmp)
            cfg = {"agent": "dsh", "workspace": tmp, "session": None}
            ex = Mock()
            ex.session = "sess-1"
            poll_calls = {"top": 0}
            changed = dict(
                current,
                context={"snapshot": {"id": "one", "accessRevision": 3}},
            )

            def poll_then_change(
                *, key=None, skip=(), target=None, require_verified=False
            ):
                if key is not None:
                    raise wake.BridgeUnverified("refreshing")
                if current["key"] in skip:
                    raise wake.BridgeStopped("done")
                poll_calls["top"] += 1
                return current if poll_calls["top"] == 1 else changed

            ex.poll.side_effect = poll_then_change
            listener = wake.Listener(ex, cfg, directory)
            with (
                patch.object(dsh, "ACP", side_effect=FakeACP),
                patch.object(wake, "RETRY_DELAYS", (0, 0)),
                patch.object(wake, "POLL_INTERVAL", 0),
            ):
                dsh.listen(listener)
            self.assertEqual(ex.reply.call_count, 0)
            self.assertEqual(listener.records[current["key"]]["status"], "cancelled")

        # 4. Post-commit BridgeUnverified must stay unknown and never retry.
        with tempfile.TemporaryDirectory() as tmp:
            directory = Path(tmp)
            cfg = {"agent": "dsh", "workspace": tmp, "session": None}
            ex = Mock()
            ex.session = "sess-1"

            def poll_once(*, key=None, skip=(), target=None, require_verified=False):
                if current["key"] in skip:
                    raise wake.BridgeStopped("done")
                return current

            ex.poll.side_effect = poll_once
            listener = wake.Listener(ex, cfg, directory)

            def post_commit_unverified(_listener, _turn, *, attempts=1, state=None):
                if state is not None:
                    state["committed"] = True
                raise wake.BridgeUnverified("post-commit authority lost")

            with (
                patch.object(dsh, "play", side_effect=post_commit_unverified) as play_fn,
                patch.object(wake, "RETRY_DELAYS", (0, 0)),
                patch.object(wake, "POLL_INTERVAL", 0),
            ):
                dsh.listen(listener)
            play_fn.assert_called_once()
            self.assertEqual(listener.records[current["key"]]["status"], "unknown")
            self.assertEqual(listener.last_reply["result"], "unknown")

    def test_listen_recovers_rotated_key_after_resume_and_blocks_unsafe_changes(self):
        import time

        def make_turn(
            key,
            *,
            room="one",
            generation=1,
            access_revision=2,
            channel="ic",
            knowers="public",
        ):
            return {
                "key": key,
                "target": {"room": room, "seat": "s", "generation": generation},
                "job": {
                    "seat": "s",
                    "channel": channel,
                    "id": "job-dsh-resume",
                    "step": 0,
                    "expires": time.time() + 60,
                    "event": {"channel": channel, "knowers": knowers},
                },
                "context": {"snapshot": {"id": room, "accessRevision": access_revision}},
            }

        # 1. Pre-commit dispatching/retrying recovers cleanly when session + key rotate with same scope.
        with tempfile.TemporaryDirectory() as tmp:
            directory = Path(tmp)
            cfg = {"agent": "dsh", "workspace": tmp, "session": None}
            t1 = make_turn("1" * 64)
            t2 = make_turn("2" * 64)
            ex1 = Mock()
            ex1.session = "s1"
            seed = wake.Listener(ex1, cfg, directory)
            seed.mark(t1, "dispatching", 1)

            ex2 = Mock()
            ex2.session = "s2"

            def poll_t2(*, skip=(), require_verified=False):
                if t2["key"] in skip:
                    raise wake.BridgeStopped("done")
                return t2

            ex2.poll.side_effect = poll_t2
            resumed = wake.Listener(ex2, cfg, directory)
            with (
                patch.object(dsh, "play", return_value="published") as play_fn,
                patch.object(wake, "POLL_INTERVAL", 0),
            ):
                dsh.listen(resumed)
            play_fn.assert_called_once()
            self.assertEqual(resumed.records[t1["key"]]["status"], "superseded")
            self.assertEqual(resumed.records[t2["key"]]["status"], "published")
            self.assertEqual(resumed.records[t2["key"]]["attempts"], 2)

        # 1b. Pre-commit dispatching crash-loop stays capped even across retry_previous_failures().
        with tempfile.TemporaryDirectory() as tmp:
            directory = Path(tmp)
            cfg = {"agent": "dsh", "workspace": tmp, "session": None}
            dispatches = 0

            def run_crash(session_name, key_char):
                nonlocal dispatches
                current = make_turn(key_char * 64)
                ex = Mock()
                ex.session = session_name

                def poll_once(*, skip=(), require_verified=False):
                    if current["key"] in skip:
                        raise wake.BridgeStopped("done")
                    return current

                ex.poll.side_effect = poll_once
                listener = wake.Listener(ex, cfg, directory)
                listener.retry_previous_failures()

                def crash_before_commit(*_a, **_kw):
                    nonlocal dispatches
                    dispatches += 1
                    raise wake.BridgeStopped("killed")

                with (
                    patch.object(dsh, "play", side_effect=crash_before_commit),
                    patch.object(wake, "POLL_INTERVAL", 0),
                ):
                    dsh.listen(listener)
                return listener, current["key"]

            for sess, ch in (("s1", "1"), ("s2", "2"), ("s3", "3")):
                run_crash(sess, ch)
            self.assertEqual(dispatches, 3)
            l4, k4 = run_crash("s4", "4")
            self.assertEqual(l4.records[k4]["status"], "failed")
            self.assertEqual(dispatches, 3)
            l5, k5 = run_crash("s5", "5")
            self.assertEqual(l5.records[k5]["status"], "failed")
            self.assertEqual(dispatches, 3)

        # 2. Never recover if committed/non-webhook-delivered, same session, or scope/audience changed.
        unsafe_cases = [
            ("same_session", "dispatching", "s1", "s1", make_turn("1" * 64), make_turn("2" * 64)),
            ("missing_session", "dispatching", "s1", None, make_turn("1" * 64), make_turn("2" * 64)),
            ("room_moved", "dispatching", "s1", "s2", make_turn("1" * 64), make_turn("2" * 64, room="two", generation=2)),
            ("access_changed", "dispatching", "s1", "s2", make_turn("1" * 64), make_turn("2" * 64, access_revision=3)),
            (
                "dm_audience_changed",
                "dispatching",
                "s1",
                "s2",
                make_turn("1" * 64, channel="dm/t1", knowers=["s", "owner"]),
                make_turn("2" * 64, channel="dm/t1", knowers=["s", "owner", "kp"]),
            ),
            *[
                (
                    f"status_{status}",
                    status,
                    "s1",
                    "s2",
                    make_turn("1" * 64),
                    make_turn("2" * 64),
                )
                for status in (
                    "queued",
                    "unknown",
                    "published",
                    "draft_pending",
                    "discarded",
                    "rejected",
                    "cancelled",
                    "delivered",
                )
            ],
        ]
        for label, prior_status, old_sess, new_sess, t1, t2 in unsafe_cases:
            with self.subTest(case=label), tempfile.TemporaryDirectory() as tmp:
                directory = Path(tmp)
                cfg = {"agent": "dsh", "workspace": tmp, "session": None}
                ex1 = Mock()
                ex1.session = old_sess
                seed = wake.Listener(ex1, cfg, directory)
                seed.mark(t1, prior_status, 1)

                ex2 = Mock()
                ex2.session = new_sess

                def poll_once(*, skip=(), require_verified=False, current=t2):
                    if current["key"] in skip:
                        raise wake.BridgeStopped("done")
                    return current

                ex2.poll.side_effect = poll_once
                resumed = wake.Listener(ex2, cfg, directory)
                with (
                    patch.object(dsh, "play") as play_fn,
                    patch.object(wake, "POLL_INTERVAL", 0),
                ):
                    dsh.listen(resumed)
                play_fn.assert_not_called()
                self.assertEqual(resumed.records[t2["key"]]["status"], "cancelled")
                self.assertEqual(resumed.records[t1["key"]]["status"], prior_status)

    def test_play_queries_receipt_after_ipc_reply_timeout_for_published_and_continued(
        self,
    ):
        import time

        step0 = {
            "key": "d" * 64,
            "target": {"room": "one", "seat": "s", "generation": 1},
            "job": {
                "seat": "s",
                "channel": "ic",
                "id": "job-ipc-timeout",
                "step": 0,
                "expires": time.time() + 60,
                "event": {"channel": "ic", "knowers": "public"},
            },
            "context": {"snapshot": {"id": "one", "accessRevision": 2}},
        }
        step1 = {
            "key": "e" * 64,
            "target": {"room": "one", "seat": "s", "generation": 1},
            "job": {
                "seat": "s",
                "channel": "ic",
                "id": "job-ipc-timeout",
                "step": 1,
                "expires": time.time() + 60,
                "action_receipts": [{"index": 0, "op": "game.roll", "ok": True}],
                "event": {"channel": "ic", "knowers": "public"},
            },
            "context": {"snapshot": {"id": "one", "accessRevision": 2}},
        }

        # 1. Standalone IPC wake.Exchange.reply times out -> queries wake_receipt in same ACP session -> published.
        with tempfile.TemporaryDirectory() as tmp, patch.object(dsh, "ACP") as cls:
            root = Path(tmp)
            ex_dir = root / "exchange"
            ex_dir.mkdir()
            (ex_dir / portable.ROUTE).write_text("{}", encoding="utf-8")
            wake_dir = root / "wake"
            wake_dir.mkdir()
            calls = {"reply": 0, "receipt": 0}
            order = []

            def fake_ipc(_dir, tool, _args, *, reply_timeout=7):
                if tool == "wake_poll":
                    return {
                        "session": "sess-ipc",
                        "target": step0["target"],
                        "uncertain": False,
                        "turn": step0,
                    }
                if tool == "wake_reply":
                    calls["reply"] += 1
                    order.append("reply_timeout")
                    raise portable.ExchangeDeadline(
                        "The local Agent bridge did not respond in time."
                    )
                if tool == "wake_receipt":
                    calls["receipt"] += 1
                    res = (
                        {"result": "queued"}
                        if calls["receipt"] == 1
                        else {"result": "published", "eventId": 42}
                    )
                    order.append("receipt:" + res["result"])
                    return res
                raise AssertionError(f"unexpected tool {tool}")

            peer = cls.return_value.__enter__.return_value
            peer.sid = "ipc-session"
            peer.prompt.return_value = '{"text":"confirmed after timeout"}'
            cls.return_value.__exit__.side_effect = lambda *_a: order.append("closed")
            with (
                patch.object(portable, "ipc_connection", side_effect=fake_ipc),
                patch.object(dsh, "_wait"),
            ):
                exchange = wake.Exchange(ex_dir)
                listener = wake.Listener(
                    exchange, {"agent": "dsh", "workspace": tmp, "session": None}, wake_dir
                )
                result = dsh.play(listener, step0)
            self.assertEqual(result, "published")
            self.assertEqual(calls["reply"], 1)
            self.assertEqual(calls["receipt"], 2)
            self.assertEqual(cls.call_count, 1)
            self.assertEqual(peer.prompt.call_count, 1)
            self.assertEqual(
                order,
                ["reply_timeout", "receipt:queued", "receipt:published", "closed"],
            )
            self.assertIs(peer.awaiting_receipt, False)
            self.assertEqual(listener.records[step0["key"]]["status"], "published")

        # 2. IPC reply timeout on step 0 -> receipt returns continued -> step 1 runs in SAME ACP session.
        with tempfile.TemporaryDirectory() as tmp, patch.object(dsh, "ACP") as cls:
            root = Path(tmp)
            ex_dir = root / "exchange"
            ex_dir.mkdir()
            (ex_dir / portable.ROUTE).write_text("{}", encoding="utf-8")
            wake_dir = root / "wake"
            wake_dir.mkdir()
            calls = {"reply": [], "receipt": []}
            order = []
            current_turn = {"value": step0}

            def fake_ipc_multi(_dir, tool, args, *, reply_timeout=7):
                if tool == "wake_poll":
                    return {
                        "session": "sess-ipc",
                        "target": step0["target"],
                        "uncertain": False,
                        "turn": current_turn["value"],
                    }
                if tool == "wake_reply":
                    calls["reply"].append(args["key"])
                    if args["key"] == step0["key"]:
                        current_turn["value"] = step1
                        order.append("reply0_timeout")
                        raise portable.ExchangeDeadline("reply timed out")
                    order.append("reply1_ok")
                    return {"queued": True}
                if tool == "wake_receipt":
                    calls["receipt"].append(args["key"])
                    if args["key"] == step0["key"]:
                        order.append("receipt0_continued")
                        return {"result": "continued"}
                    order.append("receipt1_published")
                    return {"result": "published", "eventId": 99}
                raise AssertionError(f"unexpected tool {tool}")

            peer = cls.return_value.__enter__.return_value
            peer.sid = "ipc-multi-session"
            peer.prompt.side_effect = [
                json.dumps(
                    {
                        "text": "rolling",
                        "intents": [{"op": "game.roll", "data": {"expression": "1d6"}}],
                        "continue": True,
                    }
                ),
                '{"text":"final step answer"}',
            ]
            cls.return_value.__exit__.side_effect = lambda *_a: order.append("closed")
            with (
                patch.object(portable, "ipc_connection", side_effect=fake_ipc_multi),
                patch.object(dsh, "_wait"),
            ):
                exchange = wake.Exchange(ex_dir)
                listener = wake.Listener(
                    exchange, {"agent": "dsh", "workspace": tmp, "session": None}, wake_dir
                )
                result = dsh.play(listener, step0)
            self.assertEqual(result, "published")
            self.assertEqual(cls.call_count, 1)
            self.assertEqual(peer.prompt.call_count, 2)
            self.assertEqual(calls["reply"], [step0["key"], step1["key"]])
            self.assertEqual(calls["receipt"], [step0["key"], step1["key"]])
            self.assertEqual(
                order,
                [
                    "reply0_timeout",
                    "receipt0_continued",
                    "reply1_ok",
                    "receipt1_published",
                    "closed",
                ],
            )
            self.assertIs(peer.awaiting_receipt, False)
            self.assertEqual(listener.records[step0["key"]]["status"], "delivered")
            self.assertEqual(listener.records[step1["key"]]["status"], "published")

        # 3. IPC reply timeout with no confirmed receipt before expiry returns unknown (never double-sends).
        with tempfile.TemporaryDirectory() as tmp, patch.object(dsh, "ACP") as cls:
            root = Path(tmp)
            ex_dir = root / "exchange"
            ex_dir.mkdir()
            (ex_dir / portable.ROUTE).write_text("{}", encoding="utf-8")
            wake_dir = root / "wake"
            wake_dir.mkdir()
            calls = {"reply": 0, "receipt": 0}
            now_box = {"t": 100.0}

            def fake_monotonic():
                return now_box["t"]

            def fake_wait(_listener, _seq, _max_wait, *, fallback=None):
                now_box["t"] += 100.0

            def fake_ipc_unconfirmed(_dir, tool, _args, *, reply_timeout=7):
                if tool == "wake_poll":
                    return {
                        "session": "sess-ipc",
                        "target": step0["target"],
                        "uncertain": False,
                        "turn": step0,
                    }
                if tool == "wake_reply":
                    calls["reply"] += 1
                    raise portable.ExchangeDeadline("reply timed out")
                if tool == "wake_receipt":
                    calls["receipt"] += 1
                    return {"result": "queued"}
                raise AssertionError(f"unexpected tool {tool}")

            peer = cls.return_value.__enter__.return_value
            peer.sid = "ipc-unconfirmed"
            peer.prompt.return_value = '{"text":"uncertain"}'
            with (
                patch.object(portable, "ipc_connection", side_effect=fake_ipc_unconfirmed),
                patch.object(dsh.time, "monotonic", side_effect=fake_monotonic),
                patch.object(dsh, "_wait", side_effect=fake_wait),
            ):
                exchange = wake.Exchange(ex_dir)
                listener = wake.Listener(
                    exchange, {"agent": "dsh", "workspace": tmp, "session": None}, wake_dir
                )
                result = dsh.play(listener, step0)
            self.assertEqual(result, "unknown")
            self.assertEqual(calls["reply"], 1)
            self.assertGreaterEqual(calls["receipt"], 1)
            self.assertIs(peer.awaiting_receipt, True)
            self.assertEqual(listener.records[step0["key"]]["status"], "unknown")

    def test_play_bounded_pending_retry_exhaustion_and_dm_audience_invalidation(self):
        base_turn = {
            "key": "f" * 64,
            "target": {"room": "one", "seat": "s", "generation": 1},
            "job": {
                "seat": "s",
                "channel": "dm/t1",
                "id": "job-pending-retry",
                "step": 0,
                "expires": time.time() + 60,
                "event": {"channel": "dm/t1", "knowers": ["s", "owner"]},
            },
            "context": {
                "snapshot": {
                    "id": "one",
                    "accessRevision": 2,
                    "threads": [{"id": "t1", "members": ["s", "owner"]}],
                }
            },
        }

        # 1. Bounded retry exhaustion when receipt stays "pending" leaves committed=False
        #    and never marks queued or runs a second model inference.
        with tempfile.TemporaryDirectory() as tmp, patch.object(dsh, "ACP") as cls:
            wake_dir = Path(tmp) / "wake"
            wake_dir.mkdir()
            ex = Mock()
            ex.session = "sess-pending"
            ex.poll.return_value = base_turn
            ex.reply.side_effect = wake.BridgeUnverified(
                "The local bridge is synchronizing the room."
            )
            ex.receipt.return_value = {"result": "pending"}
            peer = cls.return_value.__enter__.return_value
            peer.sid = "pending-exhaust-session"
            peer.prompt.return_value = '{"text":"same answer"}'
            listener = wake.Listener(
                ex, {"agent": "dsh", "workspace": tmp, "session": None}, wake_dir
            )
            state = {"turn": base_turn, "committed": False, "attempts": 1}
            with (
                patch.object(dsh, "ENQUEUE_RETRY_DELAYS", (0.0, 0.0, 0.0)),
                patch.object(dsh, "_wait"),
                self.assertRaises(wake.BridgeUnverified),
            ):
                dsh.play(listener, base_turn, state=state)
            self.assertEqual(peer.prompt.call_count, 1)
            self.assertEqual(ex.reply.call_count, 4)
            self.assertEqual(ex.receipt.call_count, 4)
            self.assertIs(state["committed"], False)
            self.assertIs(peer.awaiting_receipt, False)
            self.assertNotIn(base_turn["key"], listener.records)

        # 2. DM audience (knowers) change after "pending" receipt discards stale answer.
        with tempfile.TemporaryDirectory() as tmp, patch.object(dsh, "ACP") as cls:
            wake_dir = Path(tmp) / "wake"
            wake_dir.mkdir()
            changed_dm = dict(
                base_turn,
                job=dict(
                    base_turn["job"],
                    event={"channel": "dm/t1", "knowers": ["s", "owner", "kp"]},
                ),
            )
            ex = Mock()
            ex.session = "sess-dm"
            ex.poll.side_effect = [base_turn, base_turn, changed_dm]
            ex.reply.side_effect = wake.BridgeUnverified(
                "The local bridge is synchronizing the room."
            )
            ex.receipt.return_value = {"result": "pending"}
            peer = cls.return_value.__enter__.return_value
            peer.sid = "dm-audience-session"
            peer.prompt.return_value = '{"text":"private secret"}'
            listener = wake.Listener(
                ex, {"agent": "dsh", "workspace": tmp, "session": None}, wake_dir
            )
            state = {"turn": base_turn, "committed": False, "attempts": 1}
            with (
                patch.object(dsh, "_wait"),
                self.assertRaises(InterruptedError),
            ):
                dsh.play(listener, base_turn, state=state)
            self.assertEqual(peer.prompt.call_count, 1)
            self.assertEqual(ex.reply.call_count, 1)
            self.assertIs(state["committed"], False)
            self.assertIs(peer.awaiting_receipt, False)
            self.assertNotIn(base_turn["key"], listener.records)

        # 3. TimeoutError exhaustion while proven "pending" in dsh.listen() schedules
        #    "retrying" (not terminal "unknown") via listener.fail().
        with tempfile.TemporaryDirectory() as tmp, patch.object(dsh, "ACP") as cls:
            wake_dir = Path(tmp) / "wake"
            wake_dir.mkdir()
            ex = Mock()
            ex.session = "sess-timeout"
            top_polls = {"count": 0}

            def poll_for_listen(
                *, key=None, skip=(), target=None, require_verified=False
            ):
                if key is not None:
                    return base_turn
                if base_turn["key"] in skip:
                    raise wake.BridgeStopped("done")
                top_polls["count"] += 1
                if top_polls["count"] > 1:
                    raise wake.BridgeStopped("done")
                return base_turn

            ex.poll.side_effect = poll_for_listen
            ex.reply.side_effect = TimeoutError("reply timed out")
            ex.receipt.return_value = {"result": "pending"}
            peer = cls.return_value.__enter__.return_value
            peer.sid = "timeout-listen-session"
            peer.prompt.return_value = '{"text":"retryable timeout"}'
            listener = wake.Listener(
                ex, {"agent": "dsh", "workspace": tmp, "session": None}, wake_dir
            )
            with (
                patch.object(dsh, "ENQUEUE_RETRY_DELAYS", (0.0, 0.0)),
                patch.object(dsh, "_wait"),
                patch.object(wake, "POLL_INTERVAL", 0),
            ):
                dsh.listen(listener)
            self.assertEqual(peer.prompt.call_count, 1)
            self.assertEqual(ex.reply.call_count, 3)
            self.assertEqual(ex.receipt.call_count, 3)
            self.assertEqual(listener.records[base_turn["key"]]["status"], "retrying")
            self.assertEqual(listener.records[base_turn["key"]]["attempts"], 1)
            self.assertEqual(listener.last_reply["result"], "retrying")

        # 4. Continuous BridgeUnverified during submit()'s receipt probe terminates
        #    cleanly at `until` with "unknown", committed=True, and only 1 reply call.
        with tempfile.TemporaryDirectory() as tmp, patch.object(dsh, "ACP") as cls:
            wake_dir = Path(tmp) / "wake"
            wake_dir.mkdir()
            ex = Mock()
            ex.session = "sess-probe-unverified"
            ex.poll.return_value = base_turn
            ex.reply.side_effect = wake.BridgeUnverified("reply uncertain")
            ex.receipt.side_effect = wake.BridgeUnverified("receipt unverified")
            peer = cls.return_value.__enter__.return_value
            peer.sid = "probe-unverified-session"
            peer.prompt.return_value = '{"text":"uncertain delivery"}'
            now_box = {"t": 100.0}

            def fake_monotonic():
                return now_box["t"]

            def fake_wait(_listener, _seq, _max_wait, *, fallback=None):
                now_box["t"] += 40.0

            listener = wake.Listener(
                ex, {"agent": "dsh", "workspace": tmp, "session": None}, wake_dir
            )
            state = {"turn": base_turn, "committed": False, "attempts": 1}
            with (
                patch.object(dsh.time, "monotonic", side_effect=fake_monotonic),
                patch.object(dsh, "_wait", side_effect=fake_wait),
            ):
                result = dsh.play(listener, base_turn, state=state)
            self.assertEqual(result, "unknown")
            self.assertEqual(peer.prompt.call_count, 1)
            self.assertEqual(ex.reply.call_count, 1)
            self.assertGreaterEqual(ex.receipt.call_count, 2)
            self.assertIs(state["committed"], True)
            self.assertIs(peer.awaiting_receipt, True)
            self.assertEqual(listener.records[base_turn["key"]]["status"], "unknown")


class DSHBridgeTests(unittest.TestCase):
    def setUp(self):
        from test_portable_bridge import PortableBridgeTests

        self.site = site = PortableBridgeTests()
        self.addCleanup(site.doCleanups)
        site.setUp()
        self.agent = site.owner.api(
            "/api/agents", {"name": "Azure", "requestId": uid()}
        )
        self.path = "/api/agents/" + self.agent["id"]

    def test_no_surviving_doctor_leaves_code_usable(self):
        site = self.site
        code = site.owner.api(self.path + "/pair", {"requestId": uid()})["code"]
        entry = site.root / "bin.js"
        entry.touch()
        result = subprocess.run(
            [
                *site.command,
                "--server",
                site.origin,
                "--wake-agent",
                "dsh",
                "--dsh-bin",
                str(entry),
                "--dsh-home",
                str(site.home),
                "--workspace",
                str(site.root),
            ],
            input=code + "\n",
            text=True,
            capture_output=True,
            env=site.env,
            cwd=site.root,
            timeout=15,
        )
        self.assertNotEqual(result.returncode, 0)
        self.assertNotIn(code, result.stdout + result.stderr)
        self.assertEqual(
            site.owner.api("/api/bridge/agent-pair-info", {"code": code})["agentId"],
            self.agent["id"],
        )

    def launch(self, private=False, draft=False):
        site = self.site
        site.start(self.agent)
        self.seat = site.move(site.a)
        if draft:
            site.owner.action(site.a, "seat.update", {"seat": self.seat, "draft": True})
        site.ready(site.a)
        channel = "ic"
        if private:
            channel = (
                "dm/"
                + site.owner.action(site.a, "thread.create", {"members": [self.seat]})[
                    "id"
                ]
            )
        site.owner.action(
            site.a,
            "chat.send",
            {"channel": channel, "text": "@Azure probe " + secrets.token_hex(6)},
        )
        ex = wake.Exchange(site.exchange)
        value = site.eventually(lambda: ex.poll())
        directory = site.root / "wake"
        directory.mkdir()
        cfg = dict(agent="dsh", workspace=str(site.root), session=None)
        listener = wake.Listener(ex, cfg, directory)
        return listener, value

    def test_multistep_one_session_receipt_before_close_duplicate_suppressed(self):
        listener, turn = self.launch()
        order = []
        original = listener.exchange.receipt

        def receipt(t):
            result = original(t)
            order.append(result["result"])
            return result

        listener.exchange.receipt = receipt
        with patch.object(dsh, "ACP") as cls:
            peer = cls.return_value.__enter__.return_value
            peer.sid = "temporary-session"
            peer.prompt.side_effect = [
                json.dumps(
                    {
                        "text": "checking",
                        "intents": [{"op": "game.roll", "data": {"expression": "1d6"}}],
                        "continue": True,
                    }
                ),
                '{"text":"only-once"}',
            ]
            cls.return_value.__exit__.side_effect = lambda *args: order.append("closed")
            self.assertEqual(dsh.play(listener, turn), "published")
            self.assertEqual(order[-2:], ["published", "closed"])
            self.assertIn("continued", order)
            self.assertEqual(cls.call_count, 1)
            self.assertEqual(peer.prompt.call_count, 2)
            bodies = []
            for call in peer.prompt.call_args_list:
                body = json.loads(call.args[0].rsplit("\n", 1)[1])
                bodies.append(body)
                self.assertEqual(body["job"]["text"], turn["job"]["text"])
                self.assertEqual(call.args[0].count(turn["job"]["text"]), 1)
            self.assertEqual(bodies[0]["job"]["action_receipts"], [])
            receipts = bodies[1]["job"]["action_receipts"]
            self.assertEqual(len(receipts), 1)
            self.assertEqual(receipts[0]["op"], "game.roll")
            self.assertIs(receipts[0]["ok"], True)
            self.assertEqual(receipts[0]["result"]["expression"], "1d6")
            with self.assertRaises(ValueError):
                listener.exchange.reply(turn, {"text": "second"})
        view = self.site.owner.api("/api/rooms/" + self.site.a)
        self.assertEqual(
            sum(
                e.get("seat") == self.seat and e["channel"] == "ic"
                for e in view["events"]
            ),
            1,
        )
        self.assertEqual(len(view["game"]["rolls"]), 1)

    def test_draft_waits_for_approval(self):
        listener, turn = self.launch(draft=True)
        with patch.object(dsh, "ACP") as cls:
            peer = cls.return_value.__enter__.return_value
            peer.sid = "temporary-session"
            peer.prompt.return_value = '{"text":"await approval"}'
            self.assertEqual(dsh.play(listener, turn), "draft_pending")
        site = self.site
        view = site.owner.api("/api/rooms/" + site.a)
        self.assertFalse(any(e.get("text") == "await approval" for e in view["events"]))
        site.owner.action(
            site.a, "ai.draft", {"id": view["drafts"][0]["id"], "approve": True}
        )
        view = site.owner.api("/api/rooms/" + site.a)
        self.assertEqual(
            sum(e.get("text") == "await approval" for e in view["events"]), 1
        )

    def invalidate(self, operation, private=False):
        listener, turn = self.launch(private=private)
        with patch.object(dsh, "ACP") as cls:
            peer = cls.return_value.__enter__.return_value
            peer.sid = "temporary-session"

            def answer(_):
                operation()
                return '{"text":"stale reply"}'

            peer.prompt.side_effect = answer
            with self.assertRaises(
                (
                    InterruptedError,
                    wake.BridgeUnverified,
                    wake.BridgeStopped,
                    ValueError,
                )
            ):
                dsh.play(listener, turn)
        for rid in (self.site.a, self.site.b):
            view = self.site.owner.api("/api/rooms/" + rid)
            self.assertFalse(
                any(e.get("text") == "stale reply" for e in view["events"])
            )

    def test_move_cancels_inflight(self):
        self.invalidate(lambda: self.site.move(self.site.b))

    def test_revocation_cancels_inflight(self):
        self.invalidate(lambda: self.site.owner.api(self.path + "/disconnect", {}))

    def test_new_private_audience_cancels_inflight(self):
        self.site.owner.action(self.site.a, "room.settings", {"listen": "off"})
        self.invalidate(
            lambda: self.site.owner.action(
                self.site.a, "room.settings", {"listen": "read"}
            ),
            True,
        )

    def launch_local_worker(self, private=False):
        site = self.site
        site.agent = self.path
        self.seat = site.move(site.a)
        code = site.owner.api(self.path + "/pair", {"requestId": uid()})["code"]
        server = client.Server(site.origin)
        snapshot = portable.pairing_snapshot(server, code)
        identity = {key: snapshot[key] for key in portable.IDENTITY}
        token = portable.redeem(server, code, snapshot)
        agent_root = (
            site.home
            / ".byoh-agents"
            / client.archive_hash([server.origin, identity["agentId"]])
        )
        portable.private_directory(agent_root / "exchange")
        worker = portable.Worker(
            server, identity, token, site.home, agent_root, None, None
        )
        worker.step(allow_wait=False)

        def run_worker():
            while not worker.stopping.is_set() and not worker.revoked:
                try:
                    outcome, delay = worker.step(allow_wait=True)
                except portable.PairingRevoked:
                    return
                if outcome == "sleep_fallback" and delay:
                    worker.wakeup.wait(timeout=min(delay, 0.2))
                elif outcome == "backoff":
                    worker.wakeup.wait(timeout=0.2)

        worker_thread = threading.Thread(
            target=run_worker, name="test-local-worker", daemon=True
        )
        worker_thread.start()

        def cleanup():
            worker.stopping.set()
            worker.nudge()
            worker.notify_state()
            worker_thread.join(timeout=5)
            with worker.lock:
                worker.detach()
            server.close()

        self.addCleanup(cleanup)
        site.eventually(lambda: worker.ready and worker.route is not None)
        channel = "ic"
        if private:
            channel = (
                "dm/"
                + site.owner.action(site.a, "thread.create", {"members": [self.seat]})[
                    "id"
                ]
            )
        site.owner.action(
            site.a,
            "chat.send",
            {"channel": channel, "text": "@Azure lock-check " + secrets.token_hex(6)},
        )
        ex = portable.LocalExchange(worker)
        turn = site.eventually(lambda: ex.poll(require_verified=True))
        wake_dir = site.root / ("wake-" + secrets.token_hex(4))
        wake_dir.mkdir()
        cfg = dict(agent="dsh", workspace=str(site.root), session=None)
        listener = wake.Listener(ex, cfg, wake_dir)
        return worker, listener, turn, channel

    def test_lock_contention_before_enqueue_retries_same_answer_and_publishes_once(self):
        worker, listener, turn, channel = self.launch_local_worker()
        # Shorten turn expiry as in the review repro so a stall fails fast.
        turn["job"]["expires"] = time.time() + 5
        adapter = worker.route[1]
        original_reply = listener.exchange.reply
        original_receipt = listener.exchange.receipt
        reply_calls = []
        receipt_results = []
        response_files_after_first = []
        holder_threads = []

        def contended_reply(current_turn, answer):
            reply_calls.append(answer)
            if len(reply_calls) == 1:
                locked = threading.Event()

                def hold_lock():
                    with worker.lock:
                        locked.set()
                        time.sleep(1.2)

                holder = threading.Thread(target=hold_lock, daemon=True)
                holder_threads.append(holder)
                holder.start()
                self.assertTrue(locked.wait(timeout=2.0))
                try:
                    return original_reply(current_turn, answer)
                except wake.BridgeUnverified:
                    response_files_after_first.append(
                        list(adapter.root.glob("*.response.json"))
                    )
                    raise
            return original_reply(current_turn, answer)

        def observed_receipt(current_turn):
            res = original_receipt(current_turn)
            receipt_results.append(res)
            return res

        listener.exchange.reply = contended_reply
        listener.exchange.receipt = observed_receipt
        try:
            with patch.object(dsh, "ACP") as cls:
                peer = cls.return_value.__enter__.return_value
                peer.sid = "lock-retry-session"
                peer.prompt.return_value = '{"text":"lock-recovered-once"}'
                result = dsh.play(listener, turn)
            self.assertEqual(result, "published")
            self.assertEqual(peer.prompt.call_count, 1)
            self.assertEqual(len(reply_calls), 2)
            self.assertEqual(reply_calls[0], reply_calls[1])
            self.assertEqual(response_files_after_first, [[]])
            self.assertIn({"result": "pending"}, receipt_results)
            published = [r for r in receipt_results if r.get("result") == "published"]
            self.assertEqual(len(published), 1)
            event_id = published[0].get("eventId")
            self.assertIs(type(event_id), int)
            self.assertGreater(event_id, 0)
            self.assertEqual(listener.records[turn["key"]]["status"], "published")
            view = self.site.owner.api("/api/rooms/" + self.site.a)
            seat_events = [
                e
                for e in view["events"]
                if e.get("seat") == self.seat and e["channel"] == channel
            ]
            self.assertEqual(len(seat_events), 1)
            self.assertEqual(seat_events[0]["id"], event_id)
            self.assertEqual(seat_events[0]["text"], "lock-recovered-once")
        finally:
            for holder in holder_threads:
                holder.join(timeout=3.0)

    def _assert_lock_wait_invalidation_discards_answer(
        self, operation, *, private=False, expect_stopped=False
    ):
        worker, listener, turn, _channel = self.launch_local_worker(private=private)
        turn["job"]["expires"] = time.time() + 5
        adapter = worker.route[1]
        original_reply = listener.exchange.reply
        reply_calls = 0
        holder_threads = []

        def contended_reply(current_turn, answer):
            nonlocal reply_calls
            reply_calls += 1
            if reply_calls == 1:
                locked = threading.Event()

                def hold_and_invalidate():
                    with worker.lock:
                        locked.set()
                        operation()
                        time.sleep(1.2)

                holder = threading.Thread(target=hold_and_invalidate, daemon=True)
                holder_threads.append(holder)
                holder.start()
                self.assertTrue(locked.wait(timeout=2.0))
            return original_reply(current_turn, answer)

        listener.exchange.reply = contended_reply
        try:
            with patch.object(dsh, "ACP") as cls:
                peer = cls.return_value.__enter__.return_value
                peer.sid = "lock-invalidate-session"
                peer.prompt.return_value = '{"text":"stale-after-lock"}'
                if expect_stopped:
                    with self.assertRaises(wake.BridgeStopped):
                        dsh.play(listener, turn)
                else:
                    try:
                        outcome = dsh.play(listener, turn)
                    except InterruptedError:
                        outcome = "cancelled"
                    self.assertEqual(outcome, "cancelled")
            self.assertEqual(peer.prompt.call_count, 1)
            self.assertEqual(reply_calls, 1)
            self.assertEqual(list(adapter.root.glob("*.response.json")), [])
            for rid in (self.site.a, self.site.b):
                view = self.site.owner.api("/api/rooms/" + rid)
                self.assertFalse(
                    any(e.get("text") == "stale-after-lock" for e in view["events"])
                )
        finally:
            for holder in holder_threads:
                holder.join(timeout=3.0)

    def test_lock_contention_room_move_discards_stale_reply(self):
        self._assert_lock_wait_invalidation_discards_answer(
            lambda: self.site.move(self.site.b)
        )

    def test_lock_contention_revocation_discards_stale_reply(self):
        self._assert_lock_wait_invalidation_discards_answer(
            lambda: self.site.owner.api(self.path + "/disconnect", {}),
            expect_stopped=True,
        )

    def test_lock_contention_dm_audience_change_discards_stale_reply(self):
        self.site.owner.action(self.site.a, "room.settings", {"listen": "off"})
        self._assert_lock_wait_invalidation_discards_answer(
            lambda: self.site.owner.action(
                self.site.a, "room.settings", {"listen": "read"}
            ),
            private=True,
        )
