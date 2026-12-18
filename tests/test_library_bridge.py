import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock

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
