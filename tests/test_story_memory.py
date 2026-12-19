"""Regression tests for live host context, corrections and native session binding."""

import copy
import json
import unittest
import uuid
from unittest.mock import Mock

from bridge import client, dsh, story, turn_context, wake_transports as wake
from integrations import mcp_stdio


def event(i, text, **kw):
    return dict(dict(channel="ic", kind="human", name="航海家", seat="human", id=i, text=text), **kw)


def example():
    view = dict(id="port", kind="campaign", me=dict(id="host", role="kp", kind="ai"),
                historyVersion="history:12", accessRevision=2, events=[])
    job = dict(id="turn", step=0, seat="host", channel="ic", text="神父", hostBatch=[],
               event=event(800, "神父"))
    return dict(key="a" * 64, job=job, context=dict(snapshot=view))


class StoryTest(unittest.TestCase):
    def test_full_transcript_filtered_even_outside_the_recent_window(self):
        turn = example()
        view, job = turn["context"]["snapshot"], turn["job"]
        hidden = "DO_NOT_SHOW"
        view["events"] = [
            event(1, "神父答应引荐。" + "很久以前" * 400),
            event(2, hidden, hidden=True), event(3, hidden, knowers=["host"]),
            event(4, hidden, channel="dm/a"), event(5, hidden, channel="ooc"),
            event(6, hidden, channel="terminal/a"), event(7, hidden, room="other"),
            event(8, hidden, acl={"direct": []}), event(9, hidden, audience=["host"]),
            *[event(i, "赶路。") for i in range(10, 790)],
            event(799, hidden), job["event"], event(801, hidden),
        ]
        job["hostBatch"] = [event(799, "当前批次")]
        material = story.prepare(view, job)
        self.assertNotIn(hidden, str(material))
        self.assertEqual(material["digest"]["npcs"][0]["interactions"][0]["id"], 1)
        read = story.query(view, job, dict(op="read", id=1))
        self.assertEqual(read["next"], 1500)
        for i in (2, 3, 4, 5, 6, 7, 8, 9, 799, 800, 801):
            with self.assertRaises(ValueError):
                story.query(view, job, dict(op="read", id=i))
        with self.assertRaises(ValueError):
            story.query(view, job, dict(op="read", id=1, room="other"))
        page = story.query(view, job, dict(op="search", q="赶路"))
        older = story.query(view, job, dict(op="search", q="赶路", before=page["nextBefore"]))
        self.assertEqual([r["id"] for r in older["items"]], list(range(783, 777, -1)))
        turn["context"]["_story"] = material
        view["events"] = client._turn_events(job, view["events"][-500:])
        turn["context"]["shared_persona"] = {"public_memories": [
            dict(text=hidden, source=dict(event=1, room="other", channel="ic"), knowers="public")
        ]}
        for prompt in (json.loads(wake._prompt(turn, omit_trigger=True)), turn_context.project(turn, {})):
            self.assertNotIn(hidden, str(prompt))
            self.assertIn("引荐", str(prompt["context"]["story"]))
            self.assertEqual(len(prompt["context"]["snapshot"]["events"]), 100)
        self.assertNotIn("story", turn_context.project(turn, {"history": 0})["context"])
        self.assertNotIn("story", json.loads(wake._prompt(turn, public_only=True))["context"])

    def test_stale_material_and_foreign_receipts_fail_closed(self):
        turn = example()
        view, job = turn["context"]["snapshot"], turn["job"]
        view["events"] = [event(10, "SECRET")]
        answer = story.query(view, job, dict(op="search", q="SECRET"))
        job["action_receipts"] = [dict(index=0, op="story.query", result=answer, ok=True)]
        turn["context"]["_story"] = story.prepare(view, job)
        view["events"] = []
        for update in (dict(id="elsewhere"), dict(me=dict(view["me"], role="pl")),
                       dict(historyVersion="history:13"), dict(archived=True), dict(kind="lounge")):
            modified = copy.deepcopy(turn)
            modified["context"]["snapshot"].update(update)
            self.assertNotIn("SECRET", str(turn_context.project(modified, {})))
            self.assertNotIn(b"SECRET", wake._prompt(modified))
        value = json.dumps({"text": "查阅", "intents": [
            {"op": "story.query", "data": {"op": "search", "q": "约定"}},
            {"op": "game.roll", "data": {}},
        ]})
        reply = dsh._answer(Mock(prompt=Mock(return_value=value)), wake._prompt(turn))
        self.assertEqual([i["op"] for i in reply["intents"]], ["story.query"])
        self.assertTrue(reply["continue"])
        with self.assertRaises(client.BridgeError):
            client.parse_model_response(value[:-1])

    def test_only_confirmed_session_is_resumed(self):
        session = wake.CodexContinuity()
        thread = str(uuid.uuid4())
        good = json.dumps({"type": "thread.started", "thread_id": thread}).encode()
        self.assertEqual(wake._game_thread(good, None), thread)
        for value in (good.replace(thread.encode(), b"--last"), good + b"\n" + good):
            with self.assertRaises(wake.WakeTransportError):
                wake._game_thread(value, None)
        with self.assertRaises(wake.WakeTransportError):
            wake._game_thread(good, str(uuid.uuid4()))
        turn = example()
        key, _ = session.begin(turn, "model", 1)
        next_turn = copy.deepcopy(turn)
        next_turn["job"]["id"] = "next"
        next_turn["context"]["snapshot"]["events"] = [event(900, "好", kind="ai", seat="host")]

        def resume(*, queued=True, result="published", eid=900, route="model", attempt=1, **view):
            session.remember(key, thread, turn, dict(text="好"))
            if queued:
                session.queued(turn)
            new = copy.deepcopy(next_turn)
            new["context"]["_previousReceipt"] = dict(key=turn["key"], result=result, eventId=eid)
            new["context"]["snapshot"].update(view)
            return session.begin(new, route, attempt)[1]

        self.assertEqual(resume(), thread)
        for update in (dict(queued=False), dict(eid=901), dict(result="draft_pending"),
                       dict(result="cancelled"), dict(attempt=2), dict(route="model-B"),
                       dict(id="other"), dict(accessRevision=6), dict(historyVersion="history:13"),
                       dict(library=dict(version="2")), dict(me=dict(role="pl", id="host", kind="ai"))):
            self.assertIsNone(resume(**update), update)

    def test_cached_lookup_withdraw_edit_restore_and_revoke(self):
        from test_bridge_live import LiveBridgeTests

        t = LiveBridgeTests()
        self.addCleanup(t.doCleanups)
        t.setUp()
        import room
        from storage import load_room, save

        with t.app.db.transaction(True) as con:
            state = load_room(con, t.room_id)
            notice = room.Commands(con, state, state["seats"][t.kp]).emit("旧通告")["id"]
            save(con, state)
        eid = t.human("chat.send", dict(channel="ic", text="神父答应送信"))["id"]
        t.human("seat.update", dict(seat=t.seat, role="kp"))
        t.human("chat.send", dict(channel="ic", text="报信", mentions=[t.seat]))
        adapter = client.FileAdapter(t.root / "exchange", strict_access=True)

        def sync():
            client.process_once(t.server, t.memory, adapter, t.owner["id"], t.policy)
            return mcp_stdio.next_wake(adapter.root)

        first = sync()
        mcp_stdio.tool(adapter.root, "reply", dict(
            key=first["key"], text="PRIVATE_LOOKUP", intents=[
                dict(op="story.query", data=dict(op="read", id=eid)),
                dict(op="game.roll", data=dict(expression="1d6")),
            ],
        ))
        sync()
        current = sync()
        self.assertEqual(current["job"]["action_receipts"][0]["result"]["text"], "神父答应送信")
        self.assertFalse(current["job"]["action_receipts"][1]["ok"])
        self.assertNotIn("PRIVATE_LOOKUP", str(t.memory._load_snapshot()))
        for change, expected, forbidden in (
            ({"text": "神父改成带路"}, "带路", "送信"),
            ({"hide": True}, "报信", "带路"),
            ({"restore": True}, "带路", "送信"),
            ({"restore": True}, "送信", "带路"),
        ):
            t.human("timeline.edit", dict(change, event=eid))
            self.assertIsNone(mcp_stdio.next_wake(adapter.root, key=current["key"]))
            with self.assertRaises(ValueError):
                mcp_stdio.tool(adapter.root, "reply", dict(key=current["key"], text="OLD"))
            fresh = sync()
            self.assertNotEqual(current["key"], fresh["key"])
            for prompt in (json.loads(wake._prompt(fresh)), mcp_stdio.tool(adapter.root, "next_turn", {})):
                self.assertIn(expected, str(prompt))
                self.assertNotIn(forbidden, str(prompt))
            ids = [e["id"] for e in t.memory._load_snapshot()["events"]]
            self.assertEqual(ids, sorted(ids))
            current = fresh
        self.assertIn("旧通告", str(json.loads(wake._prompt(current))))
        t.human("timeline.edit", dict(event=notice, text="新通告"))
        self.assertIsNone(mcp_stdio.next_wake(adapter.root, key=current["key"]))
        fresh = sync()
        self.assertNotEqual(current["key"], fresh["key"])
        self.assertIn("新通告", str(json.loads(wake._prompt(fresh))))
        t.human("seat.update", {"seat": t.seat, "role": "pl"})
        self.assertIsNone(mcp_stdio.next_wake(adapter.root))

    def test_history_zero_preserves_story_receipts_without_digest(self):
        turn = example()
        view, job = turn["context"]["snapshot"], turn["job"]
        view["events"] = [event(1, "古老誓言")]
        ans = story.query(view, job, dict(op="read", id=1))
        job["step"] = 1
        job["action_receipts"] = [dict(index=0, op="story.query", ok=True, result=ans)]
        turn["context"]["_story"] = story.prepare(view, job)
        projected = turn_context.project(turn, {"history": 0})
        self.assertNotIn("story", projected["context"])
        self.assertIn("storyGuide", projected["context"])
        self.assertEqual(projected["context"]["snapshot"]["historyVersion"], "history:12")
        self.assertEqual(projected["job"]["action_receipts"][0]["result"]["text"], "古老誓言")

    def test_multi_job_history_version_and_proofs_keep_ooc_dm_visible(self):
        import server as srv
        from storage import digest

        app = srv.App.__new__(srv.App)
        state = dict(
            id="port",
            kind="campaign",
            archived=False,
            settings=dict(frozen=False),
            storyRevision=7,
            accessRevision=3,
            me=dict(id="host", role="kp", kind="ai"),
        )
        seat = dict(id="host", role="kp", kind="ai")
        ic_job = dict(id="j-ic", seat="host", channel="ic", text="hi", event=event(10, "hi"))
        ooc_job = dict(id="j-ooc", seat="host", channel="ooc", text="ooc", event=event(11, "ooc", channel="ooc"))
        dm_job = dict(
            id="j-dm",
            seat="host",
            channel="dm/t1",
            text="dm",
            event=event(12, "dm", channel="dm/t1", knowers=["host", "human"]),
        )
        bearer = "tok"
        for ordered in ([ic_job, ooc_job, dm_job], [ooc_job, ic_job, dm_job]):
            job_histories = {j["id"]: app.history_version(state, seat, j) for j in ordered}
            history = next((v for v in job_histories.values() if v), None)
            self.assertEqual(history, "history:7")
            proofs = {
                j["id"]: app.library_proof(
                    digest(bearer), state["id"], seat["id"], j["id"], job_histories[j["id"]], state["accessRevision"]
                )
                for j in ordered
                if job_histories[j["id"]]
            }
            self.assertEqual(set(proofs), {"j-ic"})
        snap = dict(state, historyVersion="history:7")
        self.assertTrue(mcp_stdio._library_current(None, dict(job=ooc_job, context=dict(snapshot=snap))))
        self.assertTrue(mcp_stdio._library_current(None, dict(job=dm_job, context=dict(snapshot=snap))))
        forged = dict(job=ooc_job, context=dict(snapshot=snap, _story=dict(scope={}, digest={})))
        self.assertFalse(mcp_stdio._library_current(None, forged))
        forged_receipt = dict(
            job=dict(ooc_job, action_receipts=[dict(op="story.query", ok=True, result={})]),
            context=dict(snapshot=snap),
        )
        self.assertFalse(mcp_stdio._library_current(None, forged_receipt))
        demoted = dict(snap, me=dict(id="host", role="pl", kind="ai"))
        self.assertFalse(mcp_stdio._library_current(None, dict(job=ic_job, context=dict(snapshot=demoted))))
        self.assertIsNone(dsh._history_version(dict(job=ooc_job, context=dict(snapshot=snap))))
        self.assertEqual(dsh._history_version(dict(job=ic_job, context=dict(snapshot=snap))), "history:7")

    def test_memory_citation_accepts_recalled_old_story_and_rejects_unverified(self):
        turn = example()
        view, job = turn["context"]["snapshot"], turn["job"]
        all_events = [event(1, "神父答应交付银钥"), *[event(i, "赶路") for i in range(2, 602)]]
        view["events"] = all_events
        job["event"] = all_events[-1]
        read_ans = story.query(view, job, dict(op="read", id=1))
        search_ans = story.query(view, job, dict(op="search", q="赶路"))
        material = story.prepare(view, job)
        # Keep only the trailing 500 events in snapshot context like Memory.context()
        view_500 = dict(view, events=all_events[-500:])
        job_with_receipt = dict(
            job,
            step=1,
            action_receipts=[
                dict(index=0, op="story.query", ok=True, result=read_ans),
                dict(index=1, op="story.query", ok=True, result=search_ans),
            ],
        )
        ctx = dict(snapshot=view_500, _story=material)
        turn_context.validate_memory(job_with_receipt, ctx, {"campaign": [{"text": "银钥", "event": 1}]})
        # Also passes via digest alone (without read receipt)
        turn_context.validate_memory(job, ctx, {"campaign": [{"text": "银钥", "event": 1}]})
        # Unrecalled old event ID is still rejected
        with self.assertRaises(ValueError):
            turn_context.validate_memory(job_with_receipt, ctx, {"campaign": [{"text": "猜的", "event": 50}]})
        # Forged scope receipt ID is rejected
        forged_ans = dict(read_ans, id=50, room="other")
        forged_job = dict(job, step=1, action_receipts=[dict(index=0, op="story.query", ok=True, result=forged_ans)])
        with self.assertRaises(ValueError):
            turn_context.validate_memory(forged_job, dict(snapshot=view_500), {"campaign": [{"text": "越权", "event": 50}]})
        # Hidden event in current window overrides digest ID
        hidden_view = dict(view, events=[event(1, "隐藏", hidden=True), *all_events[-500:]])
        with self.assertRaises(ValueError):
            turn_context.validate_memory(job, dict(snapshot=hidden_view, _story=material), {"campaign": [{"text": "银钥", "event": 1}]})
        # wake_transports._scope_reply keeps recalled ID from prompt
        prompt = dict(job=job_with_receipt, context=dict(snapshot=view_500, story=material["digest"]))
        scoped = wake._scope_reply({"text": "记下", "memory": {"campaign": [{"text": "银钥", "event": 1}]}}, prompt)
        self.assertEqual(scoped["memory"]["campaign"][0]["event"], 1)

    def test_dsh_and_http_instructions_include_story_guide(self):
        turn = example()
        turn["context"]["_story"] = story.prepare(turn["context"]["snapshot"], turn["job"])
        prompt = json.loads(wake._prompt(turn, omit_trigger=True))
        self.assertIn("storyGuide", prompt["context"])
        dsh_text = dsh._instructions(prompt)
        self.assertIn("context.storyGuide", dsh_text)
        self.assertIn("story.query", dsh_text)
        captured = {}

        def fake_req(url, payload, **kw):
            captured["content"] = payload["messages"][0]["content"]
            return {"choices": [{"message": {"content": "收到"}}]}

        from unittest.mock import patch

        adapter = client.HTTPAdapter("http://127.0.0.1:9999/v1/chat/completions", "test-model")
        with patch.object(client, "request_json", fake_req):
            adapter._infer(prompt, "", ())
        sent = json.loads(captured["content"])
        self.assertIn("context.storyGuide", sent["instruction"])
        self.assertIn("story.query", sent["instruction"])

    def test_codex_private_documents_round_uses_ephemeral_without_resume(self):
        import tempfile
        from pathlib import Path
        from unittest.mock import patch

        turn = example()
        turn["context"]["snapshot"]["events"] = [event(1, "港口")]
        turn["context"]["master_card"] = {"text": "主卡", "documents": True}
        continuity = wake.CodexContinuity()
        thread = str(uuid.uuid4())
        calls = []

        def fake_run(cmd, workspace, cancel, **kw):
            calls.append(list(cmd))
            out_path = Path(cmd[cmd.index("--output-last-message") + 1])
            if len(calls) == 1:
                out_path.write_text(
                    json.dumps({"text": json.dumps({"read_documents": ["secret.txt"]})}),
                    encoding="utf-8",
                )
            else:
                out_path.write_text(json.dumps({"text": "已阅。"}), encoding="utf-8")
            stdout = json.dumps({"type": "thread.started", "thread_id": thread}) + "\n"
            stdout += json.dumps({"type": "turn.completed"}) + "\n"
            return 0, stdout.encode(), b""

        class FakeReader:
            def __init__(self, *args, **kw):
                pass

            def read(self, path):
                return "机密文档正文"

        with tempfile.TemporaryDirectory() as td:
            config = {
                "agent": "codex",
                "model": "gpt-test",
                "_continuity": continuity,
                "_exchange": Path(td),
            }
            with (
                patch.object(wake, "_codex_route", return_value=(None, "gpt-test")),
                patch.object(wake, "_find_codex", return_value="codex"),
                patch.object(wake, "_run_process", fake_run),
                patch("bridge.persona._revision_for", return_value="rev1"),
                patch("bridge.persona._TurnReader", FakeReader),
            ):
                wake._codex(config, turn, None)
        self.assertEqual(len(calls), 2)
        self.assertNotIn("--ephemeral", calls[0])
        self.assertIn("--ephemeral", calls[1])
        self.assertNotIn("resume", calls[1])
        self.assertIsNone(continuity.pending)
