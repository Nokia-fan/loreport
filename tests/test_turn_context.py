"""External turn views, old exchange interoperability, and channel boundaries."""

import copy
import json
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

import game
from bridge import client, portable, turn_context, wake
from integrations import mcp_stdio as mcp
from server import agent_download


def event(i, text, channel="ic", **extra):
    return dict(id=i, channel=channel, text=text, **extra)


def sample(private=False):
    thread = {"id": "t", "members": ["s", "kp"]}
    trigger = event(501, "触发消息仅出现一次", seat="kp")
    if private:
        trigger.update(channel="dm/t", knowers=thread["members"])
    job = {
        "id": "job",
        "seat": "s",
        "text": trigger["text"],
        "channel": trigger["channel"],
        "event": trigger,
        "step": 0,
        "expires": time.time() + 60,
        "wakeReason": "mention",
        "wakeBy": "human",
    }
    snapshot = {
        "id": "room",
        "revision": 45,
        "accessRevision": 8,
        "threads": [thread],
        "me": {"id": "s", "role": "pl", "name": "旅人", "owner": "NEVER_OWNER"},
        "seats": [{"id": "s", "role": "pl"}, {"id": "kp", "role": "kp"}],
        "events": [event(i, f"前文{i}") for i in range(2, 501)] + [trigger],
        "controls": [{"text": "NEVER_CONTROL"}],
        "game": {"mode": "combat", "current": "u", "round": 4, "rolls": []},
    }
    context = {
        "snapshot": snapshot,
        "campaign": {"notes": "团" * 5000, "facts": []},
        "persona": {"notes": "旅人", "growth": []},
        "shared_persona": {
            "notes": "共用",
            "public_memories": [
                {
                    "source": {"room": "room", "event": 501, "channel": "ic"},
                    "text": job["text"],
                    "knowers": "public",
                },
            ],
        },
    }
    return {"job": job, "context": context}


class TurnContextTests(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.root = Path(scratch.name)
        self.adapter = client.FileAdapter(self.root / "exchange")
        self.directory = self.adapter.root

    def publish(self, turn):
        job = turn["job"]
        self.adapter.sync_active([job])
        self.assertIsNone(self.adapter.respond(job, turn["context"]))
        return self.adapter.exchange_key(job)

    def read(self, **opts):
        return mcp.tool(self.directory, "next_turn", opts, require_live=True)

    def test_compact_file_and_mcp_but_full_wake_authority(self):
        turn = sample()
        original = copy.deepcopy(turn)
        key = self.publish(turn)
        direct = client.load_json(self.directory / (key + ".request.json"))
        direct.pop("sourceHash")
        default = self.read()
        self.assertEqual(dict(direct, key=key), default)
        self.assertEqual(self.read(wait=0, key=key), default)
        self.assertEqual(self.read(key="0" * 64), {"waiting": True})
        self.assertNotIn("NEVER", json.dumps(default))
        self.assertEqual(
            json.dumps(default, ensure_ascii=False).count(turn["job"]["text"]), 1
        )
        self.assertNotIn("text", default["job"]["event"])
        self.assertEqual(default["job"]["event"]["id"], 501)
        view = default["context"]["snapshot"]
        self.assertEqual(
            (view["me"]["id"], view["accessRevision"], view["game"]["current"]),
            ("s", 8, "u"),
        )
        self.assertEqual([x["id"] for x in view["events"]], list(range(489, 501)))
        self.assertEqual(len(default["context"]["campaign"]["notes"]), 600)
        self.assertTrue(default["context"]["campaign"]["notesTruncated"])
        expanded = self.read(history=64, detail=True, key=key)
        self.assertEqual(len(expanded["context"]["snapshot"]["events"]), 64)
        self.assertEqual(len(expanded["context"]["campaign"]["notes"]), 5000)
        self.assertEqual(self.read(history=0)["context"]["snapshot"]["events"], [])
        self.assertNotIn("persona", self.read(history=0)["context"])
        self.assertIn("persona", self.read(history=0, detail=True)["context"])
        self.assertEqual(
            mcp.next_wake(self.directory, key=key), dict(original, key=key)
        )
        self.assertEqual(original, turn)
        self.adapter.disconnect()
        self.assertFalse(list(self.directory.rglob(key + "*")))

    def test_key_bound_source_missing_or_changed_fails_closed(self):
        turn = sample()
        key = self.publish(turn)
        backing = self.directory / ".authority" / (key + ".json")
        client.atomic_json(backing, sample(private=True))
        with self.assertRaisesRegex(ValueError, "source"):
            self.read(key=key)
        backing.unlink()
        with self.assertRaisesRegex(ValueError, "source"):
            mcp.next_wake(self.directory, key=key)
        self.adapter.sync_active([])
        self.assertEqual(self.read(), {"waiting": True})

    def test_windows_validate_before_wait_or_ipc(self):
        for args in (
            {"history": -1},
            {"history": 65},
            {"history": True},
            {"history": 0.5},
            {"detail": 1},
            {"detail": "yes"},
            {"other": 1},
            {"key": "../unsafe"},
        ):
            with (
                self.subTest(args=args),
                patch.object(portable, "ipc_connection") as ipc,
            ):
                with self.assertRaises(ValueError):
                    self.read(**args)
                with self.assertRaises(ValueError):
                    portable.exchange_tool(self.directory, "next_turn", args)
                ipc.assert_not_called()

    def test_dedup_before_byte_limit_and_preserve_distinct_events(self):
        turn = sample()
        job = turn["job"]
        job["event"]["text"] = job["text"] = "雨" * 7900
        events = turn["context"]["snapshot"]["events"]
        events[-2]["text"] = "雪" * 8100
        events[-3]["text"] = "雪" * 1000
        key = self.publish(turn)
        view = self.read(key=key)
        self.assertEqual(json.dumps(view, ensure_ascii=False).count(job["text"]), 1)
        recent = view["context"]["snapshot"]["events"]
        self.assertEqual(len(recent), 12)
        self.assertEqual(recent[-1]["id"], 499)
        self.assertLessEqual(
            sum(
                len(json.dumps(e, ensure_ascii=False, separators=(",", ":")).encode())
                for e in recent
            ),
            24000,
        )
        expanded = self.read(history=13)["context"]["snapshot"]["events"]
        self.assertEqual(expanded[-1]["id"], 500)
        events[-1] = event(501, "later edit")
        events[-2] = event(500, job["text"])
        events[-3] = event(501, job["text"], "ooc")
        rows = turn_context.project(turn, {"history": 64})["context"]["snapshot"][
            "events"
        ]
        self.assertEqual(rows[-3:], events[-3:])

    def test_private_audience_memory_sources_and_idempotent_continuation(self):
        turn = sample(private=True)
        view = turn["context"]["snapshot"]
        view["threads"].append(
            {"id": "other", "name": "NEVER_THREAD", "members": ["s", "kp"]}
        )
        view["events"][-1:-1] = [
            event(600, "NEVER_OTHER", "dm/other", knowers=["s", "kp"]),
            event(601, "NEVER_NARROW", "dm/t", knowers=["s"]),
            event(602, "NEVER_HIDDEN", hidden=True),
            event(603, "NEVER_RESTRICTED", knowers=["s"]),
            event(604, "NEVER_TERMINAL", "terminal/a"),
            event(605, "same thread", "dm/t", knowers=["s", "kp"]),
        ]
        turn["context"]["campaign"]["facts"] = [
            {
                "source": {"event": i, "channel": "dm/t"},
                "knowers": ["s", "kp"],
                "text": text,
            }
            for i, text in [(600, "NEVER_INFERENCE"), (605, "same clue")]
        ]
        key = self.publish(turn)
        for detail in (True, False):
            value = json.dumps(self.read(key=key, history=64, detail=detail))
            self.assertNotIn("NEVER", value)
            self.assertIn("same thread", value)
            self.assertIn("same clue", value)
        reply = {"key": key, "text": "等候裁定", "continue": True}
        for source in (600, 601, 602, 603, 604, 999):
            with self.assertRaisesRegex(ValueError, "audience"):
                mcp.tool(
                    self.directory,
                    "reply",
                    dict(reply, memory={"campaign": [{"event": source, "text": "x"}]}),
                )
        reply["memory"] = {
            "campaign": [
                {"event": 501, "text": "current"},
                {"event": 605, "text": "prior"},
            ]
        }
        for _ in range(2):
            self.assertEqual(mcp.tool(self.directory, "reply", reply), {"queued": True})
        self.assertEqual(self.read(key=key), {"waiting": True})
        self.assertEqual(self.adapter.respond(**turn)["memory"], reply["memory"])
        game_view = view["game"]
        game_view["rolls"] = [
            {"id": "ok", "audience": ["s", "kp"], "total": 14},
            {"id": "blocked", "audience": ["s"], "total": 77},
        ]
        receipts = [
            {
                "index": 0,
                "op": "game.roll",
                "ok": True,
                "result": {"id": "ok", "total": 14},
            },
            {
                "index": 1,
                "op": "game.roll",
                "ok": True,
                "result": {"id": "blocked", "total": 77},
            },
            {"index": 2, "op": "game.roll", "ok": False, "error": "HTTP 403"},
            {"index": 3, "op": "scene.move", "ok": True, "result": {"staged": True}},
        ]
        turn["job"].update(step=1, action_receipts=receipts)
        second = self.publish(turn)
        self.assertNotEqual(second, key)
        self.assertEqual(self.read(key=key), {"waiting": True})
        fresh = self.read(history=0, key=second)
        self.assertEqual(fresh["job"]["step"], 1)
        actual = fresh["job"]["action_receipts"]
        self.assertEqual(actual[0], receipts[0])
        self.assertNotIn("result", actual[1])
        self.assertEqual(actual[2:], receipts[2:])
        self.assertNotIn("blocked", json.dumps(fresh))
        self.assertEqual(
            mcp.next_wake(self.directory)["job"]["action_receipts"], receipts
        )

    def test_reject_changed_dm_and_direct_file_cross_thread_memory(self):
        turn = sample(private=True)
        view = turn["context"]["snapshot"]
        view["events"].append(event(601, "wrong thread", "dm/z", knowers=["s", "kp"]))
        key = self.publish(turn)
        client.atomic_json(
            self.directory / (key + ".response.json"),
            {
                "text": "reply",
                "memory": {"persona": [{"event": 601, "text": "bad"}]},
            },
        )
        submitted = self.adapter.respond(**turn)
        with self.assertRaisesRegex(ValueError, "audience"):
            turn_context.validate_memory(**turn, memory=submitted["memory"])
        view["threads"][0]["members"] = ["s", "kp", "added"]
        with self.assertRaisesRegex(ValueError, "audience"):
            turn_context.project(turn, {"history": 0})
        with self.assertRaisesRegex(ValueError, "audience"):
            turn_context.project(turn, {"detail": True})

    def test_legacy_files_and_portable_rejecting_key(self):
        key = "b" * 64
        turn = dict(sample(), key=key)
        client.atomic_json(
            self.directory / "active.json",
            {"active": [key], "expires": time.time() + 60},
        )
        client.atomic_json(self.directory / (key + ".request.json"), turn)
        expected = self.read(wait=0, key=key, history=2, detail=True)
        self.assertEqual(len(expected["context"]["snapshot"]["events"]), 2)
        self.assertEqual(mcp.next_wake(self.directory, key=key), turn)
        for actual_key in (key, "c" * 64):
            calls = []

            def old_worker(directory, name, args):
                calls.append(args)
                if set(args) - {"wait"}:
                    raise ValueError("wait must be an integer from 0 to 30")
                return dict(turn, key=actual_key)

            with patch.object(portable, "ipc_connection", side_effect=old_worker):
                result = portable.exchange_tool(
                    self.directory,
                    "next_turn",
                    {
                        "wait": 0,
                        "key": key,
                        "history": 2,
                        "detail": True,
                    },
                )
            self.assertEqual(calls, [{"key": key, "wait": 0}, {"wait": 0}])
            self.assertEqual(
                result, expected if actual_key == key else {"waiting": True}
            )
        client.atomic_json(self.directory / portable.ROUTE, {"version": 1})
        legacy = wake.Exchange(self.directory)
        with patch.object(
            portable, "ipc_connection", side_effect=[ValueError("unknown tool"), turn]
        ):
            self.assertEqual(legacy.poll(key=key), turn)

    def test_public_turn_hides_private_receipts_and_protects_late_roll(self):
        turn = sample()
        snapshot = turn["context"]["snapshot"]
        snapshot["events"].append(event(777, "NEVER_DM", "dm/t", knowers=["s", "kp"]))
        snapshot["game"]["rolls"] = [
            {"id": "dark", "audience": ["s"], "total": 88},
            {"id": "public", "audience": None, "total": 32},
        ]
        turn["job"]["action_receipts"] = [
            {
                "index": 0,
                "op": "scene.create",
                "ok": True,
                "result": {"data": "大" * 12000},
            },
            {
                "index": 1,
                "op": "game.roll",
                "ok": True,
                "result": {"id": "dark", "total": 88},
            },
            {
                "index": 2,
                "op": "game.roll",
                "ok": True,
                "result": {"id": "public", "total": 32},
            },
        ]
        key = self.publish(turn)
        reply = {
            "key": key,
            "text": "回应",
            "memory": {"campaign": [{"event": 777, "text": "bad"}]},
        }
        with self.assertRaisesRegex(ValueError, "audience"):
            mcp.tool(self.directory, "reply", reply)
        result = self.read()
        self.assertNotIn("NEVER", json.dumps(result))
        large, dark, public = result["job"]["action_receipts"]
        self.assertIn("omitted", large["result"])
        self.assertNotIn("result", dark)
        self.assertEqual(public["result"]["total"], 32)
        self.assertEqual(
            len(self.read(detail=True)["job"]["action_receipts"][0]["result"]["data"]),
            12000,
        )

    def test_downloaded_cli_is_the_same_projection(self):
        key = self.publish(sample())
        bundle = self.root / "agent.pyz"
        bundle.write_bytes(agent_download()[0])
        output = subprocess.check_output(
            [
                sys.executable,
                "-I",
                str(bundle),
                "next-turn",
                "--exchange",
                str(self.directory),
                "--key",
                key,
                "--history",
                "1",
                "--detail",
            ],
            cwd=self.root,
            timeout=10,
        )
        self.assertEqual(json.loads(output), self.read(key=key, history=1, detail=True))

    def test_live_game_projection_keeps_status_and_bounded_character_detail(self):
        turn = sample()
        snapshot = turn["context"]["snapshot"]
        room = {"seats": {"s": snapshot["me"]}}
        state = game._state(room)
        state["cards"]["c"] = {
            "id": "c",
            "seat": "s",
            "npc": False,
            "name": "旅人",
            "core": {"HP": 4},
            "archive": {"skills": "观察"},
            "statuses": [{"name": "流血"}],
            "shares": {},
        }
        state["macros"]["listen"] = "1d100"
        snapshot["game"] = game.project(room, snapshot["me"])
        compact = turn_context.project(turn, {})["context"]["snapshot"]["game"]
        self.assertEqual(compact["cards"][0]["statuses"], [{"name": "流血"}])
        self.assertEqual(compact["cards"][0]["core"]["HP"], 4)
        self.assertNotIn("archive", compact["cards"][0])
        detail = turn_context.project(turn, {"detail": True})["context"]["snapshot"][
            "game"
        ]
        self.assertEqual(detail["cards"][0]["archive"]["skills"], "观察")
        self.assertEqual(detail["macros"]["listen"], "1d100")

    def test_terminal_seat_binding_and_nested_sanitization(self):
        turn = sample()
        job = turn["job"]
        job.update(
            channel="terminal/s",
            text="only here",
            event={
                "channel": "terminal/s",
                "id": "local-1",
                "text": "only here",
                "seat": "kp",
                "token": "NEVER_TOKEN",
            },
        )
        turn["context"]["snapshot"]["events"].extend(
            [
                event(502, "NEVER_TERMINAL", "terminal/s"),
                event(503, "NEVER_CONTROL", "control/s"),
            ]
        )
        projected = turn_context.project(turn, {})
        self.assertEqual(projected["job"]["event"]["id"], "local-1")
        self.assertEqual(json.dumps(projected).count("only here"), 1)
        self.assertNotIn("NEVER", json.dumps(projected))
        key = self.publish(turn)
        bundle = self.root / "agent.pyz"
        bundle.write_bytes(agent_download()[0])
        command = [
            sys.executable,
            "-I",
            str(bundle),
            "next-turn",
            "--exchange",
            str(self.directory),
            "--key",
            key,
        ]
        delivered = json.loads(
            subprocess.check_output(command, cwd=self.root, timeout=10)
        )
        self.assertEqual(delivered, dict(projected, key=key))
        self.assertNotIn(
            "only here",
            (self.directory / ".authority" / (key + ".json")).read_text(
                encoding="utf-8"
            ),
        )
        path = self.directory / (key + ".request.json")
        altered = client.load_json(path)
        altered["job"]["text"] = "different"
        client.atomic_json(path, altered)
        with self.assertRaisesRegex(ValueError, "source"):
            self.read(key=key)
        for seat in ("other", "", None):
            turn["context"]["snapshot"]["me"]["id"] = seat
            with self.assertRaisesRegex(ValueError, "seat"):
                turn_context.project(turn, {})
        turn["context"]["snapshot"]["me"]["id"] = "s"
        job["seat"] = "other"
        with self.assertRaisesRegex(ValueError, "seat"):
            turn_context.project(turn, {})

    def test_fuzzy_teammate_condition_never_gives_exact_hp(self):
        turn = sample()
        snapshot = turn["context"]["snapshot"]
        room = {"settings": {"teamHP": "fuzzy"}, "seats": {"s": snapshot["me"]}}
        state = game._state(room)
        state["cards"]["ally"] = {
            "id": "ally",
            "seat": "other",
            "npc": False,
            "name": "同伴",
            "core": {"HP": 1, "HP_MAX": 10},
            "archive": {},
            "shares": {},
            "statuses": [],
        }
        snapshot["game"] = game.project(room, snapshot["me"])
        for detail in (False, True):
            view = turn_context.project(turn, {"detail": detail})["context"]["snapshot"]
            (card,) = view["game"]["cards"]
            self.assertEqual(card["condition"], "重伤")
            self.assertTrue({"hp", "hpMax", "core"}.isdisjoint(card))

    def test_verified_notes_outlive_both_history_limits_and_revalidate(self):
        memory = client.Memory(self.root / "memory")
        memory.root.mkdir()
        memory.initialize({"room": "room", "owner": "u", "seat": "s", "persona": "p"})
        memory.shared = client.SharedPersona(self.root / "shared", "owner-persona")
        memory.shared.initialize()
        view = sample(private=True)["context"]["snapshot"]
        public = event(1, "original public clue", knowers=None)
        private = event(2, "secret clue", "dm/t", knowers=["kp", "s"])
        view.update(events=[public, private], eventsComplete=True)
        memory.sync(view, 1)
        for i, text in ((1, "public note"), (2, "private note")):
            client.append_model_memory(
                memory,
                {"id": f"job-{i}"},
                {
                    "memory": {
                        kind: [{"event": i, "text": text}]
                        for kind in ("campaign", "persona")
                    }
                },
            )
        campaign = client.load_json(memory.root / "campaign.json")
        campaign["facts"].append(
            {"text": "unverified old entry", "source": {"event": 1, "channel": "ic"}}
        )
        client.atomic_json(memory.root / "campaign.json", campaign)

        def books(context, *, dm):
            turn = sample(private=dm)
            turn["context"] = context
            clean = turn_context.project(turn, {"detail": True})["context"]
            self.assertNotIn("_memory_sources", clean)
            return tuple(
                [x["text"] for x in clean[book][field]]
                for book, field in (
                    ("campaign", "facts"),
                    ("persona", "growth"),
                    ("shared_persona", "public_memories"),
                )
            )

        # Neither an explicit null public audience nor recipient ordering
        # should invalidate an otherwise unchanged source fingerprint.
        reordered = dict(private, knowers=["s", "kp"])
        for tail in (
            [event(i, "history") for i in range(3, 504)],
            [event(i, "段" * 12000) for i in range(3, 30)],
        ):
            with self.subTest(count=len(tail)):
                memory.sync(dict(view, events=[public, reordered, *tail]), 2)
                context = memory.context()
                self.assertTrue(all(e["id"] > 2 for e in context["snapshot"]["events"]))
                self.assertEqual(
                    books(context, dm=False),
                    (["public note"], ["public note"], ["original public clue"]),
                )
                both = ["public note", "private note"]
                self.assertEqual(
                    books(context, dm=True), (both, both, ["original public clue"])
                )
                self.assertNotIn("secret clue", json.dumps(context["_memory_sources"]))
                self.assertNotIn(
                    "unverified old entry", json.dumps(books(context, dm=False))
                )
                # A stale or altered note cannot borrow a sibling's verification.
                changed = copy.deepcopy(context)
                changed["campaign"]["facts"][0]["text"] = "changed inference"
                self.assertEqual(books(changed, dm=False)[0], [])
                changed = copy.deepcopy(context)
                changed["snapshot"]["threads"][0]["id"] = "other"
                other = sample(private=True)
                other["job"]["channel"] = other["job"]["event"]["channel"] = "dm/other"
                other["context"] = changed
                notes = turn_context.project(other, {"detail": True})["context"][
                    "campaign"
                ]["facts"]
                self.assertEqual([n["text"] for n in notes], ["public note"])
                # A current hidden or narrowed event outranks any older proof.
                context["snapshot"]["events"][:0] = [
                    dict(public, hidden=True),
                    dict(reordered, knowers=["s"]),
                ]
                self.assertEqual(books(context, dm=True), ([], [], []))
        memory.sync(
            dict(
                view,
                events=[dict(public, text="edited"), dict(private, hidden=True), *tail],
            ),
            3,
        )
        self.assertEqual(books(memory.context(), dm=True), ([], [], []))

    def test_visible_note_audience_normalization_and_wrong_thread(self):
        turn = sample(private=True)
        snapshot = turn["context"]["snapshot"]
        snapshot["events"].extend(
            [
                event(601, "public", knowers=None),
                event(602, "private", "dm/t", knowers=["kp", "s"]),
                event(603, "other", "dm/x", knowers=["kp", "s"]),
            ]
        )
        turn["context"]["campaign"]["facts"] = [
            {"source": {"event": i, "channel": ch}, "text": text, "knowers": who}
            for i, ch, text, who in (
                (601, "ic", "ok public", "public"),
                (602, "dm/t", "ok private", ["s", "kp"]),
                (602, "dm/t", "too narrow", ["s"]),
                (603, "dm/x", "other thread", ["kp", "s"]),
            )
        ]
        facts = turn_context.project(turn, {})["context"]["campaign"]["facts"]
        self.assertEqual([f["text"] for f in facts], ["ok public", "ok private"])
