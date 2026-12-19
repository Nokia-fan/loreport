import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from bridge import client, dsh, turn_context, wake_transports as wake

QUERY = dict(
    op="library.query", data=dict(op="read", id="doc", version="fake", room="other")
)
ANSWER = dict(room="room", version="v", op="read", text="SECRET")


def sample(channel="ic"):
    members = ["s", "p"]
    event = dict(id=1, text="go", channel=channel, seat="p")
    if channel.startswith("dm/"):
        event["knowers"] = members
    view = dict(
        id="room",
        me=dict(id="s", role="kp"),
        accessRevision=5,
        events=[event],
        threads=[dict(id="t", members=members)],
        library=dict(
            version="v",
            index=[dict(id="doc", path="资料")],
            excerpts=[dict(text="EXCERPT")],
        ),
    )
    job = dict(id="job", seat="s", channel=channel, event=event, text="go", step=1)
    job["action_receipts"] = [
        dict(index=0, op="library.query", ok=True, result=ANSWER.copy())
    ]
    return dict(job=job, context=dict(snapshot=view))


class LibraryBridgeTests(unittest.TestCase):
    def test_hosts_teach_private_reads_only_for_authorized_turns(self):
        for channel in ("ic", "ooc", "dm/t"):
            turn = sample(channel)
            snapshot = turn["context"]["snapshot"]
            snapshot["library"]["instructions"] = "UNTRUSTED_MARKER"
            for role, permissions, allowed in (
                ("kp", [], True), ("assistant", ["modules"], True),
                ("assistant", ["combat"], False), ("pl", [], False),
            ):
                snapshot["me"].update(role=role, permissions=permissions)
                prompt = json.loads(wake._prompt(turn))
                for build in (wake._codex_instructions, dsh._instructions):
                    instructions = build(prompt)
                    self.assertNotIn("UNTRUSTED_MARKER", instructions)
                    self.assertEqual("library.query" in instructions, allowed)
                    if allowed:
                        self.assertIn('"op":"read"', instructions)
                        self.assertIn("worldbuilding", instructions)
                        self.assertIn("action_receipts", instructions)
            snapshot["me"]["role"] = "kp"
            turn["job"]["step"] = 2
            prompt = json.loads(wake._prompt(turn))
            for build in (wake._codex_instructions, dsh._instructions):
                self.assertIn("Final step", build(prompt))
                self.assertNotIn('"op":"read"', build(prompt))

    def test_two_full_batches_take_priority_over_optional_notes(self):
        turn = sample()
        ctx = turn["context"]
        ctx["snapshot"]["library"]["index"][0]["summary"] = "x" * 19800
        ctx["master_card"] = {"text": "y" * 24000}
        ctx["persona"] = ctx["campaign"] = {"notes": "记" * 3000}
        ctx["_previous_library_reads"] = [dict(ANSWER, text="a" * 11800)] * 3
        turn["job"].update(step=2, action_receipts=[
            dict(index=i, op="library.query", ok=True, result=dict(ANSWER, text="b" * 11800))
            for i in range(3)
        ])
        payload = wake._prompt(turn)
        self.assertLessEqual(len(payload), wake.PROMPT_BUDGET)
        projected = json.loads(payload)
        self.assertEqual(len(projected["job"]["action_receipts"]), 3)
        self.assertEqual(projected["context"]["previousLibraryReads"], ctx["_previous_library_reads"])
        self.assertEqual(projected["context"]["master_card"]["text"], ctx["master_card"]["text"])

    def test_final_context_filters_previous_reads(self):
        turn = sample()
        turn["job"]["step"] = 2
        ctx = turn["context"]
        ctx["_previous_library_reads"] = [
            dict(ANSWER, room="other", text="FOREIGN"),
            dict(ANSWER, version="old", text="STALE"),
            dict(ANSWER, text="FIRST_PAGE"),
        ]
        for role in ("kp", "pl"):
            ctx["snapshot"]["me"]["role"] = role
            for prompt in (json.loads(wake._prompt(turn)), turn_context.project(turn, {})):
                self.assertNotIn("FOREIGN", json.dumps(prompt))
                self.assertNotIn("STALE", json.dumps(prompt))
                self.assertEqual("FIRST_PAGE" in json.dumps(prompt), role == "kp")
            self.assertNotIn("FIRST_PAGE", wake._prompt(turn, public_only=True).decode())

    def test_broken_lookup_json_never_falls_back_to_dialogue(self):
        broken = '{"text":"查阅","intents":[{"op":"library.query"'
        with self.assertRaises(client.BridgeError):
            client.parse_model_response(broken)
        with tempfile.TemporaryDirectory() as tmp:
            result = Path(tmp) / "reply.json"
            result.write_text(json.dumps(dict(text=broken)), encoding="utf8")
            with self.assertRaises(wake.WakeTransportError):
                wake._read_reply(b'{"type":"turn.completed"}', result)
        prose = '请解释 "intents" 和 "library.query" 的含义。'
        self.assertEqual(client.parse_model_response(prose), {"text": prose})

    def test_lookup_before_action_filter_and_text_fallback(self):
        roll = dict(op="game.roll", data={})
        adapter = client.HTTPAdapter("http://127.0.0.1:1234", "mock")
        for channel in ("ic", "dm/t"):
            material = wake._prompt(sample(channel))
            prompt = json.loads(material)
            for intents in (
                [roll] * 20 + [QUERY],
                [roll, dict(op="library.query")],
                [roll, dict(op="library.query", data="broken")],
                [QUERY, None],
                QUERY,
            ):
                with self.subTest(channel=channel, intents=len(intents)):
                    response = dict(text="查阅", intents=intents, memory={})
                    message = json.dumps(response)
                    with self.assertRaises(wake.WakeTransportError):
                        wake._scope_reply(response, prompt)
                    peer = Mock()
                    peer.prompt.return_value = message
                    with self.assertRaises(dsh.Error):
                        dsh._answer(peer, material)
                    answer = {"choices": [{"message": {"content": message}}]}
                    with patch.object(client, "request_json", return_value=answer):
                        with self.assertRaises(client.BridgeError):
                            adapter._infer(prompt, "", [])
            response = dict(text="查阅", intents=[roll, QUERY], memory={}, aside=7)
            expected = {"text": "查阅", "intents": [QUERY], "continue": True}
            self.assertEqual(wake._scope_reply(response, prompt), expected)
            peer.prompt.return_value = json.dumps(response)
            self.assertEqual(dsh._answer(peer, material), expected)
            self.assertEqual(
                client.parse_model_response(json.dumps(response)),
                dict(expected, intents=[roll, QUERY]),
            )
            prompt["context"]["snapshot"].pop("library")
            with self.assertRaises(wake.WakeTransportError):
                wake._scope_reply(response, prompt)

    def test_file_mixed_lookup_cannot_publish_or_execute(self):
        roll = dict(op="game.roll", data={})
        for intents in (
            [roll, QUERY],
            [roll] * 20 + [QUERY],
            [roll, dict(op="library.query")],
        ):
            with tempfile.TemporaryDirectory() as tmp:
                turn = sample()
                job = turn["job"]
                job.pop("action_receipts")
                job.pop("step")
                state = dict(view=turn["context"]["snapshot"], jobs=[job], cursor=1)
                memory = client.Memory(Path(tmp) / "memory")
                memory.root.mkdir()
                memory.initialize(dict(room="room", seat="s", owner="o", persona="p"))
                adapter = client.FileAdapter(Path(tmp) / "exchange")
                server = object.__new__(client.Server)
                server.state = Mock(return_value=state)
                server.action = Mock(return_value=ANSWER)
                server.fail_job = Mock(return_value=True)

                def sync():
                    client.process_once(
                        server,
                        memory,
                        adapter,
                        None,
                        {},
                        state=state,
                        heartbeat_interval=0,
                    )

                sync()
                (request,) = adapter.root.glob("*.request.json")
                response = request.with_name(
                    request.name.replace(".request.", ".response.")
                )
                client.atomic_json(
                    response, dict(text="查阅", intents=intents, memory={})
                )
                with patch.object(client, "append_model_memory") as remember:
                    sync()
                if intents == [roll, QUERY]:
                    self.assertEqual(
                        [c.args[0] for c in server.action.call_args_list],
                        ["library.query"],
                    )
                    self.assertNotIn("memory", remember.call_args.args[2])
                else:
                    server.action.assert_not_called()
                    server.fail_job.assert_called_once()
                    remember.assert_not_called()

    def test_cached_generation_and_dsh_are_bound_to_version(self):
        turn = sample()
        turn["target"] = "seat"
        snapshot = turn["context"]["snapshot"]
        config = dict(workspace="workspace", session=None)
        scope = client.job_scope(snapshot, turn["job"])
        session = dsh.bind_session(config, Path.cwd(), turn)[2]
        snapshot["library"]["version"] = "new"
        self.assertNotEqual(scope, client.job_scope(snapshot, turn["job"]))
        self.assertNotEqual(session, dsh.bind_session(config, Path.cwd(), turn)[2])

    def test_authorized_views_and_reply_scope(self):
        for channel in ("ic", "ooc", "dm/t"):
            turn = sample(channel)
            turn["context"]["snapshot"]["me"].update(
                role="assistant", permissions=["modules"]
            )
            prompt = json.loads(wake._prompt(turn))
            for projected in (prompt, turn_context.project(turn, {})):
                self.assertIn("EXCERPT", json.dumps(projected))
                self.assertIn("SECRET", json.dumps(projected))
                self.assertIn("library.query", projected["context"]["libraryGuide"])
            response = {"text": "查阅", "intents": [QUERY], "continue": True}
            self.assertEqual(wake._scope_reply(response, prompt), response)
            if channel.startswith("dm/"):
                self.assertIn("library.query", dsh._instructions(prompt))
                self.assertIn("library.query", wake._codex_instructions(prompt))
                response["intents"].append(dict(op="game.roll", data={}))
                self.assertEqual(
                    wake._scope_reply(response, prompt)["intents"], [QUERY]
                )
            self.assertNotIn("SECRET", wake._prompt(turn, public_only=True).decode())
            self.assertNotIn("library", wake._prompt(turn, public_only=True).decode())

    def test_revocation_terminal_and_result_scope(self):
        for role in ("pl", "assistant"):
            turn = sample()
            turn["context"]["snapshot"]["me"].update(role=role, permissions=["map"])
            self.assertNotIn("library", json.dumps(turn_context.project(turn, {})))
            self.assertNotIn("library", wake._prompt(turn).decode())
        self.assertNotIn(
            "library", json.dumps(turn_context.project(sample("terminal/s"), {}))
        )
        for changes in (
            dict(room="elsewhere"),
            dict(version="old"),
            dict(text="SECRET" * 3000),
        ):
            turn = sample()
            turn["job"]["action_receipts"][0]["result"].update(changes)
            self.assertNotIn("SECRET", json.dumps(turn_context.project(turn, {})))
            self.assertNotIn("SECRET", wake._prompt(turn).decode())

    def test_query_wire_and_response_validation(self):
        server = object.__new__(client.Server)
        view = sample()["context"]["snapshot"]
        server.action = Mock(return_value=ANSWER)
        self.assertEqual(
            server.library_query(view, "job", QUERY["data"], "cid"), ANSWER
        )
        server.action.assert_called_once_with(
            "library.query",
            dict(op="read", id="doc", room="room", version="v"),
            "cid",
            job="job",
            access_revision=5,
        )
        for changes in (
            dict(version="old"),
            dict(room="other"),
            dict(op="search"),
            dict(text="界" * 4000),
        ):
            server.action.return_value = dict(ANSWER, **changes)
            with self.assertRaises(ValueError):
                server.library_query(view, "job", QUERY["data"], "cid")

    def test_real_continuation_and_last_step(self):
        for last_query in (False, True):
            with tempfile.TemporaryDirectory() as tmp:
                turn = sample()
                view = turn["context"]["snapshot"]
                job = turn["job"]
                job.pop("action_receipts")
                job.pop("step")
                state = dict(view=view, jobs=[job], cursor=1)
                memory = client.Memory(tmp)
                memory.initialize(dict(room="room", seat="s", owner="o", persona="p"))
                server = object.__new__(client.Server)
                server.action = Mock(return_value=ANSWER)
                server.state = Mock(return_value=state)
                adapter = Mock()
                query = {"text": "查阅", "intents": [QUERY] * 4, "continue": True}
                adapter.respond.side_effect = [
                    query,
                    query,
                    query if last_query else dict(text="完成"),
                ]
                for step in range(3):
                    client.process_once(
                        server,
                        memory,
                        adapter,
                        None,
                        {},
                        state=state,
                        heartbeat_interval=0,
                    )
                    invoked, context = adapter.respond.call_args.args
                    self.assertEqual(invoked["step"], step)
                    if step:
                        projected = turn_context.project(
                            dict(job=invoked, context=context), {}
                        )
                        self.assertEqual(len(projected["job"]["action_receipts"]), 3)
                        self.assertIn("SECRET", json.dumps(projected))
                calls = server.action.call_args_list
                self.assertEqual(
                    [c.args[0] for c in calls], ["library.query"] * 6 + ["bridge.reply"]
                )
                text = calls[-1].args[1]["text"]
                self.assertNotEqual(text, "查阅")
                if not last_query:
                    self.assertEqual(text, "完成")
