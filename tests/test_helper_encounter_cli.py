"""Offline tests only. Exercise real private prompt and lookup projection without Codex."""

import io
import json
import unittest
from copy import deepcopy
from unittest.mock import patch

from bridge import wake_transports as wake
from loreport_cli import helper


def intent(op, **data):
    return {"op": op, "data": data}


def answer(*rows, lookup=False):
    return {"text": "PRIVATE MODEL RESPONSE", "intents": list(rows), "continue": lookup}


class LocalDraft(unittest.TestCase):
    def setUp(self):
        self.request = dict(
            id="req", host="helper", owner="me", cards=["card"], brief="SECRET BRIEF", scene="hall"
        )
        self.view = {
            "source": {"id": "me", "kind": "human", "role": "assistant"},
            "scopes": ["combat", "cards", "scenes", "modules", "library", "dm"],
            "ruleset": "dnd",
            "events": [{"text": "EXCLUDED CHAT"}],
            "modules": [{"name": "地形", "text": "前院", "private": "EXCLUDED FIELD"}],
            "game": {
                "cards": [
                    dict(id="card", name="守卫", archive={"刀法": "PRIVATE CARD"}, core={"HP": 3}),
                    dict(id="other", archive={"x": "EXCLUDED CARD"}),
                ],
                "encounters": {"requests": [self.request], "drafts": ["EXCLUDED PLAN"]},
            },
            "scenes": {
                "items": [
                    dict(id="hall", visibility="all", tactical={"rows": ["..."]}, tokens=["EXCLUDED TOKEN"]),
                    dict(id="other", tactical={"rows": ["EXCLUDED MAP"]}),
                ]
            },
        }
        self.payload = dict(
            room="room",
            actions=["encounter"],
            views=[
                self.view,
                {"source": {"id": "other", "kind": "ai"}, "game": "EXCLUDED AI"},
            ],
        )
        self.final = answer(
            intent(
                "game.encounter_prepare",
                request="req",
                version=1,
                name="战斗",
                scene="hall",
                units=[{"card": "card", "at": "A1", "score": 12}],
            )
        )
        self.version = "v1"
        self.actions = []
        self.enterContext(
            patch.object(helper, "_credential", return_value=("https://unused.invalid", "EXCLUDED BEARER"))
        )
        self.enterContext(patch.object(helper, "_request", side_effect=self.api))
        self.check = self.enterContext(patch.object(wake, "preflight", side_effect=lambda config: config))
        self.model = self.enterContext(patch.object(wake, "dispatch"))

    def api(self, origin, endpoint, payload, token):
        self.assertEqual(token, "EXCLUDED BEARER")
        if endpoint == "read":
            return deepcopy(self.payload)
        self.assertEqual(endpoint, "action")
        if payload["op"] == "library.query":
            data = payload["data"]
            reply = dict(room="room", version=self.version, op=data["op"], next=None)
            if data["op"] == "read":
                return dict(reply, id=data["id"], text="PRIVATE FILE")
            return dict(reply, items=[{"id": "doc", "path": "章节.md"}])
        self.actions.append(payload)
        return {"status": "pending", "id": "EXCLUDED RESPONSE"}

    def invoke(self, *flags, success=True):
        with patch("sys.stdout", io.StringIO()) as out, patch("sys.stderr", io.StringIO()) as err:
            code = helper.main(["--profile", "test", "encounter", "--model", "explicit-model", *flags])
        text = out.getvalue() + err.getvalue()
        self.assertEqual(code == 0, success, text)
        for word in ("EXCLUDED", "PRIVATE", "SECRET"):
            self.assertNotIn(word, text)
        return json.loads(text)

    def test_three_rounds_scoped_lookups_and_single_submission(self):
        self.model.side_effect = [
            answer(
                {"op": "card.query", "data": {"op": "read", "card": "card", "section": "刀法"}}, lookup=True
            ),
            answer({"op": "library.query", "data": {"op": "read", "id": "doc"}}, lookup=True),
            self.final,
        ]
        result = self.invoke("--request", "req")
        self.assertEqual((result["status"], result["calls"], result["files"]), ("pending", 3, 1))
        self.assertEqual(self.check.call_args.args[0]["model"], "explicit-model")
        self.assertEqual([p["op"] for p in self.actions], ["game.encounter_prepare"])
        for call in self.model.call_args_list:
            turn = call.args[1]
            self.assertRegex(turn["key"], wake.TURN_KEY)
            self.assertNotIn("EXCLUDED", str(turn))
            prompt = json.loads(wake._prompt(turn))
            self.assertEqual(prompt["context"]["encounter"]["request"]["id"], "req")
            self.assertEqual(prompt["context"]["snapshot"]["terrain"]["id"], "hall")
            self.assertEqual(prompt["context"]["snapshot"]["modules"][0]["text"], "前院")
            self.assertNotIn("EXCLUDED", str(prompt))
        self.assertEqual(prompt["context"]["previousPlayerReceipts"][0]["result"]["text"], "PRIVATE CARD")
        self.assertEqual(prompt["job"]["action_receipts"][0]["result"]["text"], "PRIVATE FILE")

    def test_missing_or_multiple_requests_require_selection(self):
        requests = self.view["game"]["encounters"]["requests"]
        requests.clear()
        self.assertEqual(self.invoke()["status"], "no_request")
        requests.extend([self.request, dict(self.request, id="two", brief="EXCLUDED SECOND")])
        self.invoke(success=False)
        self.check.assert_not_called()
        self.model.assert_not_called()
        self.model.return_value = self.final
        self.invoke("--request", "req")
        self.assertNotIn("EXCLUDED", str(self.model.call_args))

    def test_mixed_wrong_scope_and_extra_round_fail_closed(self):
        self.view["scopes"] = ["cards", "combat", "scenes"]
        for response in (
            answer(self.final["intents"][0], intent("game.next")),
            answer(intent("game.encounter_prepare", request="other", units=[{"card": "card"}])),
            answer(intent("game.encounter_prepare", request="req", scene="hall", units=[{"card": "other"}])),
            answer({"op": "library.query", "data": {"op": "list"}}, lookup=True),
            answer({"op": "card.query", "data": {"op": "list", "card": "other"}}, lookup=True),
            answer({"op": "card.query", "data": {"op": "list", "card": "card"}}, lookup=True),
        ):
            self.model.reset_mock()
            self.model.return_value = response
            self.invoke(success=False)
            snapshot = self.model.call_args.args[1]["context"]["snapshot"]
            self.assertNotIn("modules", snapshot)
            self.assertNotIn("library", snapshot)
        self.assertEqual(self.model.call_count, 3)
        self.assertFalse(self.actions)

    def test_inference_race_and_errors_never_submit(self):
        for change in (
            lambda: self.view["game"]["cards"][0].update(archiveVersion="new"),
            lambda: setattr(self, "version", "v2"),
            lambda: self.payload["actions"].clear(),
        ):

            def respond(config, turn):
                change()
                return self.final

            self.model.side_effect = respond
            self.invoke(success=False)
        self.payload["actions"].append("encounter")
        self.model.side_effect = RuntimeError("PRIVATE MODEL ERROR")
        self.invoke(success=False)
        self.assertFalse(self.actions)
