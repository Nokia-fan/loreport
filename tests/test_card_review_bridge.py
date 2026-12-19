"""Checks for the projection and acknowledgement of private card changes."""

import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock

from bridge import client, dsh, turn_context, wake_transports as wake


def application(key, text):
    return dict(
        id=key, card="sheet", seat="player", status="pending",
        change=dict(kind="import", core={"STR": 16}, archive={"背景": text}),
    )


def sample():
    requests = [
        application("older", "雨" * 18000 + "EARLY"),
        application("newer", "雪" * 18000 + "LATE"),
    ]
    snapshot = dict(
        id="room", me=dict(id="host", role="kp"),
        game={"requests": requests, "cards": [dict(id="sheet", name="水手", seat="player")]},
        events=[], seats=[dict(id="player", name="船长")],
    )
    job = dict(id="job", seat="host", channel="ic", step=0, text="审核水手的 older 申请")
    return dict(job=job, context=dict(snapshot=snapshot))


def review(**data):
    return dict(text="已通过", intents=[dict(op="game.review", data=data)])


class CardReviewTests(unittest.TestCase):
    def test_explicit_id_prioritized_and_no_partial_change(self):
        turn = sample()
        ctx = turn["context"]
        ctx["master_card"] = {"text": "x" * 23000}
        ctx["snapshot"]["events"] = [
            dict(id=i, text="旧" * 2300, channel="ic") for i in range(20)
        ]
        prompt = wake._prompt(turn)
        self.assertLessEqual(len(prompt), wake.PROMPT_BUDGET)
        for view in (json.loads(prompt), turn_context.project(turn, {})):
            selected, omitted = view["context"]["snapshot"]["game"]["requests"]
            self.assertEqual(selected, ctx["snapshot"]["game"]["requests"][0])
            self.assertNotIn("change", omitted)
            self.assertTrue(omitted["changeOmitted"])
            for guide in (wake._codex_instructions(view), dsh._instructions(view)):
                self.assertIn('"op":"game.review"', guide)
                self.assertIn("request.id", guide)
                self.assertNotIn("EARLY", guide)
            valid = wake._scope_reply(review(requestId="older", approved=True), view)
            self.assertEqual(valid["intents"][0]["data"], {"id": "older", "approve": True})
            self.assertTrue(valid["continue"])
            for invalid in (
                dict(id="newer", approve=True), dict(id="sheet", approve=True),
                dict(id="older", approve="false"), dict(all=True, approve=True),
                dict(id="older", requestId="newer", approve=True),
                dict(ids=["older", "older"], approve=False),
            ):
                answer = wake._scope_reply(review(**invalid), view)
                self.assertEqual(answer["intents"][0]["data"], {})
        detail = turn_context.project(turn, {"detail": True})
        self.assertIn("LATE", json.dumps(detail))

    def test_named_card_has_priority_over_newer_requests(self):
        turn = sample()
        turn["job"]["text"] = "请审核水手的角色卡"
        game = turn["context"]["snapshot"]["game"]
        game["requests"][1].update(card="other", seat="second")
        for view in (json.loads(wake._prompt(turn)), turn_context.project(turn, {})):
            rows = view["context"]["snapshot"]["game"]["requests"]
            self.assertEqual(rows[0]["id"], "older")
            self.assertIn("change", rows[0])
            self.assertTrue(rows[1]["changeOmitted"])

    def test_public_and_unauthorized_projections(self):
        turn = sample()
        self.assertNotIn("EARLY", wake._prompt(turn, public_only=True).decode())
        me = turn["context"]["snapshot"]["me"]
        for role, perms, allowed in (
            ("assistant", ["cards"], True), ("assistant", ["npc"], False),
            ("assistant", ["modules"], False), ("pl", [], False),
        ):
            me.update(role=role, permissions=perms)
            for view in (json.loads(wake._prompt(turn)), turn_context.project(turn, {"detail": True})):
                self.assertEqual("EARLY" in json.dumps(view), allowed)
                self.assertEqual("game.review" in wake.review_instructions(view), allowed)

    def test_raw_file_cannot_approve_a_skimmed_request(self):
        with tempfile.TemporaryDirectory() as tmp:
            turn = sample()
            adapter = client.FileAdapter(Path(tmp))
            adapter.respond(**turn)
            key = client.turn_key(turn["job"])
            client.atomic_json(Path(tmp) / (key + ".response.json"), review(id="newer", approve=True))
            result = adapter.respond(**turn)
            self.assertTrue(result["continue"])
            self.assertEqual(result["intents"][0]["data"], {})

    def test_large_batch_receipt_and_staged_ruling(self):
        with tempfile.TemporaryDirectory() as tmp:
            memory = client.Memory(tmp)
            turn = sample()
            view = turn["context"]["snapshot"]
            ids = [str(n) for n in range(100)]
            view["game"]["requests"] = [application(i, "note") for i in ids]
            client.atomic_json(Path(tmp) / "snapshot.json", view)
            server = Mock()
            server.action.return_value = {
                "processed": 1, "ids": ["0"],
                "failed": [dict(id=i, error="x" * 250) for i in ids[1:]],
            }
            decision = review(ids=ids, approve=False)
            receipts = client.deliver_intents(server, turn["job"], memory, decision, decision["intents"])
            turn["job"]["action_receipts"] = [
                {"op": "game.change", "ok": True, "result": {"x": "a" * 16374}},
                *receipts,
            ]
            for projected in (json.loads(wake._prompt(turn)), turn_context.project(turn, {})):
                result = projected["job"]["action_receipts"][-1]["result"]
                self.assertEqual(result, dict(approve=False, requested=100, processed=1, failed=99, skipped=0))
            server.action.return_value = {"staged": True}
            receipts = client.deliver_intents(server, turn["job"], memory, {}, decision["intents"])
            self.assertEqual(receipts[0]["result"], {"staged": True})

    def test_skipped_applications_survive_both_receipt_projections(self):
        data = {"ids": ["replace", "edit", "delete"], "approve": True}
        outcome = client._review_outcome(data, {"processed": 1, "ids": ["replace"], "failed": []})
        receipt = {"op": "game.review", "ok": True, "result": outcome}
        self.assertFalse(client._review_complete(receipt))
        turn = sample()
        turn["job"]["action_receipts"] = [receipt]
        for view in (json.loads(wake._prompt(turn)), turn_context.project(turn, {})):
            self.assertIn("skipped=0", wake.review_instructions(view))
            self.assertEqual(view["job"]["action_receipts"][0]["result"], dict(
                approve=True, requested=3, processed=1, failed=0, skipped=2,
            ))
        success = client._review_outcome(data, {"processed": 3, "ids": data["ids"], "failed": []})
        self.assertTrue(client._review_complete(dict(receipt, result=success)))

    def test_lost_reply_reuses_the_same_decision_and_idempotency_key(self):
        with tempfile.TemporaryDirectory() as tmp:
            memory = client.Memory(tmp)
            turn = sample()
            job = turn["job"]
            view = turn["context"]["snapshot"]
            client.atomic_json(Path(tmp) / "snapshot.json", view)
            server = Mock()
            server.action.side_effect = [client.TransportError("lost reply"), {}]
            decision = review(requestId="older", approved=True)
            with self.assertRaises(client.TransportError):
                client.deliver_intents(server, job, memory, decision, decision["intents"])
            view["game"]["requests"][0]["status"] = "approved"
            client.atomic_json(Path(tmp) / "snapshot.json", view)
            retry = client._read_turn(memory, job)
            receipts = client.deliver_intents(server, job, memory, retry, retry["intents"])
            self.assertTrue(receipts[0]["ok"])
            self.assertEqual(server.action.call_count, 2)
            self.assertEqual(*server.action.call_args_list)
            self.assertEqual(server.action.call_args.args[1], {"id": "older", "approve": True})

    def test_review_error_never_echoes_a_response_body(self):
        for value in (b"private gateway html", b'{"error":"secret"}', b'{"error":[]}', b"x" * 5000):
            self.assertIsNone(client._review_reason(io.BytesIO(value)))
        error = json.dumps({"error": "角色卡版本冲突 secret"}).encode()
        result = client._review_reason(io.BytesIO(error))
        self.assertNotIn("secret", result)
        self.assertIn("版本", result)
