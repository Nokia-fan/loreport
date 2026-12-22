import json
import unittest
from copy import deepcopy

from bridge.encounter_guide import build


class EncounterGuideTest(unittest.TestCase):
    def setUp(self):
        self.job = dict(id="job", channel="ic", seat="gm", encounterRequest="chosen")
        self.me = dict(id="gm", role="assistant", kind="ai", permissions=["combat", "map", "cards"])
        self.data = dict(
            requests=[
                dict(id="chosen", host="gm", brief="准备战斗", cards=["pc"], scene="hall"),
                dict(id="other", host="helper", brief="SECRET", cards=["other"]),
            ],
            drafts=[{"name": "SECRET"}],
            templates=[{"notes": "SECRET"}],
            active=dict(
                id="fight",
                scene="map",
                current="t",
                turn="1",
                actors=[
                    dict(token="t", actions=[dict(name="弓")], used=[]),
                    dict(token="x", actions=[dict(name="SECRET")], hidden=True),
                ],
                pending=[dict(id="p", reason="SECRET")],
            ),
        )
        self.view = dict(
            id="room",
            kind="campaign",
            me=self.me,
            ruleset="dnd",
            game=dict(
                encounters=self.data,
                cards=[
                    dict(id="pc", core={"弓": 4}, archive={"武器": "射程80尺"}, private="SECRET"),
                    dict(id="other", archive={"隐私": "SECRET"}),
                ],
            ),
        )

    def test_private_request(self):
        original = deepcopy(self.view)
        result = build(self.view, self.job)
        self.assertNotIn("SECRET", str(result))
        self.assertIn("game.encounter_prepare", result["encounterGuide"])
        self.assertIn("library.query", result["encounterGuide"])
        self.assertEqual(result["encounter"]["request"]["scene"], "hall")
        row = result["encounter"]["cards"][0]
        self.assertEqual(row["archive"]["武器"], "射程80尺")
        row["core"].clear()
        self.assertEqual(original, self.view)

    def test_scopes(self):
        for change in (
            dict(seat="pl"),
            dict(channel="ooc"),
            dict(room="other"),
            dict(encounterRequest="other"),
            dict(encounterRequest="absent"),
        ):
            self.assertEqual(build(self.view, self.job | change), {})
        for change in (dict(archived=True), dict(settings={"frozen": True}), dict(kind="lobby")):
            self.assertEqual(build(self.view | change, self.job), {})
        for change in (dict(permissions=["map", "cards"]), dict(kind="human"), dict(role="pl")):
            self.assertEqual(build(self.view | dict(me=self.me | change), self.job), {})

    def test_budget(self):
        self.view["game"]["cards"][0]["archive"]["武器"] *= 20000
        result = build(self.view, self.job, budget=5000)
        self.assertLessEqual(len(json.dumps(result, ensure_ascii=False).encode()), 5000)
        self.assertTrue(result["encounter"]["truncated"])
        self.assertIn("card.query", result["encounterGuide"])
        self.assertEqual(result["encounter"]["cards"][0]["core"], {"弓": 4})
        self.assertEqual(build(self.view, self.job, budget=32), {})

    def test_partial_actions_preserve_original_indices_and_host_review(self):
        del self.job["encounterRequest"]
        actor = self.data["active"]["actors"][0]
        actor["actions"].extend([dict(name="超长" * 5000), dict(name="后项")])
        result = build(self.view, self.job, budget=4000)
        self.assertTrue(result["encounter"]["truncated"])
        active = result["encounter"]["active"]
        self.assertEqual(active["actors"][0]["actions"], [{"name": "弓"}])
        self.assertEqual(active["pending"][0]["id"], "p")
        self.assertIn("game.encounter_rule", result["encounterGuide"])

    def test_player_and_host(self):
        del self.job["encounterRequest"]
        self.me["role"] = "pl"
        result = build(self.view, self.job)
        self.assertNotIn("SECRET", str(result))
        self.assertIn("game.encounter_act", result["encounterGuide"])
        self.assertNotIn("encounter_prepare", result["encounterGuide"])
        self.assertEqual(result["encounter"]["active"]["actors"][0]["actions"], [{"name": "弓"}])
        del self.data["active"]
        self.assertEqual(build(self.view, self.job), {})
        self.me["role"] = "kp"
        result = build(self.view, self.job)
        self.assertNotIn("SECRET", str(result))
        self.assertNotIn("request", result["encounter"])
        self.assertIn("game.encounter_prepare", result["encounterGuide"])
