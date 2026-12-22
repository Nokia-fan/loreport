"""Bounded, private reads of an AI player's approved campaign card."""

import copy
import json
import unittest
from unittest.mock import patch

from bridge import client, player_cards as sheets, turn_context, wake_transports as wake


def make_turn(archive, ruleset="coc"):
    card = dict(
        id="c1",
        seat="s",
        name="旅人",
        npc=False,
        core={"读图": 48},
        archive=archive,
        archiveVersion=client.archive_hash(archive),
    )
    view = dict(
        id="r",
        kind="campaign",
        ruleset=ruleset,
        accessRevision=3,
        settings={},
        me=dict(id="s", kind="ai", role="pl"),
        game=dict(mode="combat", cards=[card], rolls=[], initiative=[]),
        events=[],
    )
    job = dict(
        id="job",
        seat="s",
        text="行动",
        channel="ic",
        decision="combat",
        event=dict(id=9, channel="ic", seat="kp"),
        step=0,
    )
    return dict(job=job, context=dict(snapshot=view))


def receipt(turn, **data):
    marker = sheets.query(turn["context"]["snapshot"], turn["job"], dict(card="c1", **data))
    return dict(ok=True, index=0, op="card.query", result=marker)


def projected(turn):
    yield json.loads(wake._prompt(turn, omit_trigger=True))
    yield turn_context.project(turn, {})
    yield turn_context.project(turn, {"detail": True})


class PlayerCards(unittest.TestCase):
    def test_read_whole_own_card_without_changing_authority(self):
        book = {"履历": "旧" * 3200, "器具": "雾灯" * 2000 + "尾端暗记"}
        turn = make_turn(book)
        original = copy.deepcopy(turn)
        for result in projected(turn):
            context = result["context"]
            (card,) = context["snapshot"]["game"]["cards"]
            self.assertEqual(card["archive"], book)
            self.assertNotIn("archiveIncomplete", card)
            self.assertIn('"system":"coc"', context["playerGuide"])
            self.assertIn('"bonus"', context["playerGuide"])
            self.assertNotIn("card.query", context["playerGuide"])
        self.assertEqual(turn, original)
        public = json.loads(wake._prompt(turn, public_only=True))
        self.assertNotIn("playerGuide", public["context"])
        self.assertNotIn("archive", public["context"]["snapshot"]["game"]["cards"][0])

    def test_long_card_can_find_middle_and_read_escaped_unicode_across_pages(self):
        book = {
            "旅行日记": "水" * 15000,
            "配方": ("雪" + chr(10) + '"' + "🐟") * 3000 + "冰晶灯芯",
            "备注": "末页" * 7300,
        }
        turn = make_turn(book)
        for result in projected(turn):
            context = result["context"]
            (card,) = context["snapshot"]["game"]["cards"]
            self.assertTrue(card["archiveIncomplete"])
            self.assertEqual(card["archiveIndex"], {k: len(v) for k, v in book.items()})
            self.assertIn("card.query", context["playerGuide"])
        job = turn["job"]
        job.update(step=1, action_receipts=[receipt(turn, op="search", q="冰晶灯芯")])
        for result in projected(turn):
            (hit,) = result["job"]["action_receipts"][0]["result"]["items"]
            self.assertEqual(hit["section"], "配方")
            self.assertIn("冰晶灯芯", hit["text"])
        parts, offset = [], 0
        while offset is not None:
            job["action_receipts"] = [receipt(turn, op="read", section="配方", offset=offset)]
            piece = next(projected(turn))["job"]["action_receipts"][0]["result"]
            self.assertLessEqual(len(wake._encode(piece["text"])), sheets.READ_BYTES)
            parts.append(piece["text"])
            offset = piece.get("next")
        self.assertEqual("".join(parts), book["配方"])

    def test_pressure_preserves_own_core_and_recovery_instructions(self):
        turn = make_turn({"法术": "冰" * 19000}, "dnd")
        view, job = turn["context"]["snapshot"], turn["job"]
        view["game"]["cards"][0]["core"].update({f"数值{i}": i for i in range(100)})
        view["events"] = [dict(id=i, channel="ic", text="海" * 1950) for i in range(1, 5)]
        turn["context"]["master_card"] = dict(text="雪" * 8000)
        job.update(
            step=1,
            text="🐟" * 14300,
            action_receipts=[receipt(turn, op="read", section="法术", offset=i) for i in (0, 3000, 6000)],
        )
        payload = wake._prompt(turn)
        self.assertLessEqual(len(payload), wake.PROMPT_BUDGET)
        context = json.loads(payload)["context"]
        (card,) = context["snapshot"]["game"]["cards"]
        self.assertEqual(card["core"]["数值99"], 99)
        self.assertTrue(card["archiveIncomplete"])
        self.assertIn("card.query", context["playerGuide"])
        self.assertIn('"system":"dnd"', context["playerGuide"])
        with patch.object(wake, "PROMPT_BUDGET", 1024):
            with self.assertRaises(wake.WakeTransportError):
                wake._prompt(turn)

    def test_private_lookup_requires_current_authority_even_on_followup(self):
        turn = make_turn({"装备": "密文"})
        row = receipt(turn, op="read", section="装备")
        turn["job"].update(step=1, action_receipts=[row])
        self.assertNotIn("密文", json.dumps(row, ensure_ascii=False))
        for raw, updates in [
            ("job", dict(id="new")),
            ("job", dict(seat="other")),
            ("view", dict(id="new")),
            ("view", dict(accessRevision=4)),
            ("view", dict(archived=True)),
            ("view", dict(kind="lounge")),
            ("view", dict(settings={"frozen": True})),
            ("me", dict(role="assistant")),
            ("me", dict(kind="human")),
            ("me", dict(id="other")),
            ("card", dict(hidden=True)),
            ("card", dict(npc=True)),
            ("card", dict(seat="other")),
            ("card", dict(archiveVersion="v2")),
        ]:
            with self.subTest(target=raw, change=updates):
                bad = copy.deepcopy(turn)
                view, job = bad["context"]["snapshot"], bad["job"]
                dict(view=view, job=job, me=view["me"], card=view["game"]["cards"][0])[raw].update(updates)
                self.assertFalse(sheets.receipts(view, job)[0]["ok"])
        for channel in ("ooc", "dm/p", "terminal/s", "control/s"):
            self.assertFalse(sheets.own(turn["context"]["snapshot"], dict(turn["job"], channel=channel)))
        public = json.loads(wake._prompt(turn, public_only=True))
        self.assertNotIn("密文", json.dumps(public, ensure_ascii=False))
        self.assertNotIn("card.query", json.dumps(public))

    def test_query_cannot_read_arbitrary_data_or_override_scope(self):
        turn = make_turn({"法术": "蓝光", "token": "NEVER", "system-prompt": "NEVER"})
        for data in [
            dict(op="read", section="token"),
            dict(op="read", section="system-prompt"),
            dict(op="read", section="法术", offset=-1),
            dict(op="read", section="法术", offset=True),
            dict(op="read", section="法术", offset=999),
            dict(op="search", q="日", room="x"),
            dict(op="list", path="/"),
            dict(op="search", q=" "),
            dict(op="read", section=[]),
            dict(op="search", q="x" * 81),
            dict(op="list", offset="0"),
        ]:
            with self.subTest(data=data), self.assertRaises(ValueError):
                receipt(turn, **data)
        turn["job"].update(step=1, action_receipts=[receipt(turn, op="list")])
        for result in projected(turn):
            self.assertNotIn("NEVER", json.dumps(result))
            listing = result["job"]["action_receipts"][0]["result"]["items"]
            self.assertEqual([r["section"] for r in listing], ["法术"])

    def test_public_mode_cannot_publish_or_promote_a_lookup(self):
        turn = make_turn({"能力": "私密"})
        lookup = dict(
            text="不要发布",
            intents=[
                dict(op="card.query", data=dict(card="c1", op="read", section="能力")),
                dict(op="game.roll", data={"expression": "1d20"}),
            ],
        )
        with self.assertRaises(wake.WakeTransportError):
            wake._scope_reply(lookup, json.loads(wake._prompt(turn, public_only=True)))
        parsed = wake._scope_reply(lookup, next(projected(turn)))
        self.assertTrue(parsed["continue"])
        self.assertEqual([i["op"] for i in parsed["intents"]], ["card.query"])

    def test_final_step_rechecks_first_page_and_keeps_successful_movement(self):
        turn = make_turn({"说明": "X" * 18000, "其他": "冰" * 19000 + "独门标记"})
        turn["context"]["_previous_player_receipts"] = [receipt(turn, op="search", q="独门标记")]
        turn["job"].update(
            step=2, action_receipts=[dict(index=0, op="scene.move", ok=True, result={"to": "C1", "cost": 2})]
        )
        for result in projected(turn):
            (previous,) = result["context"]["previousPlayerReceipts"]
            self.assertIn("独门标记", previous["result"]["items"][0]["text"])
            self.assertEqual(result["job"]["action_receipts"][0]["op"], "scene.move")
            self.assertNotIn("card.query", result["context"]["playerGuide"])
        turn["context"]["snapshot"]["game"]["cards"][0].update(archiveVersion="v2", archive={})
        for result in projected(turn):
            self.assertNotIn("独门标记", json.dumps(result, ensure_ascii=False))
