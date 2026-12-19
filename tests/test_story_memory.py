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
