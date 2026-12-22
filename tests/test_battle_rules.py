import unittest
from copy import deepcopy
from unittest.mock import patch

import battle_rules
import game


class BattleRulesTest(unittest.TestCase):
    def setUp(self):
        self.pl = {"id": "player", "role": "pl"}
        self.kp = {"id": "host", "role": "kp"}
        self.room = {"seats": {"player": self.pl, "host": self.kp}}
        self.state = game._state(self.room)
        self.source = {"id": "s", "name": "弓手", "seat": "player", "core": {"攻击": 7, "箭": 3}}
        self.target = {"id": "t", "name": "守卫", "core": {"AC": 15, "HP": 9, "HP_MAX": 12}}
        self.state["cards"].update(s=self.source, t=self.target)
        self.action = dict(
            name="射箭",
            kind="damage",
            check="dnd",
            attribute="攻击",
            formula="d6+2",
            range=30,
            resource="箭",
            cost=1,
        )
        self.events = []

    def resolve(self, *dice, **changes):
        action = dict(self.action, **changes)
        (normalized,) = battle_rules.normalize_actions([action], changes.get("check", "dnd"))
        with patch("game.secrets.randbelow", side_effect=dice):
            return battle_rules.resolve(
                self.room,
                self.pl,
                normalized,
                self.source,
                self.target,
                lambda *args: self.events.append(args),
            )

    def test_critical_privacy_and_macros(self):
        self.target["core"]["AC"] = 99
        self.state["macros"]["2d6+2"] = "1000"
        result = self.resolve(0, 19, 1, 2, advantage="advantage")
        self.assertEqual(result["amount"], 7)
        self.assertEqual(self.target["core"]["HP"], 2)
        self.assertEqual(len(self.state["ledger"]), 2)
        self.assertEqual(result["rolls"], [r["id"] for r in self.state["rolls"]])
        for roll in self.state["rolls"]:
            self.assertIsNone(roll["target"])
            self.assertTrue(game._visible_roll(roll, self.pl))
            self.assertTrue(game._visible_roll(roll, self.kp))
            self.assertFalse(game._visible_roll(roll, {"id": "other", "role": "pl"}))
        self.assertNotIn("99", str([e[0] for e in self.events if "player" in e[1]]))

    def test_fumble_cost_and_rejection(self):
        self.source["core"].update(攻击=100, 箭=1)
        self.assertEqual(self.resolve(19, 0, advantage="disadvantage")["status"], "miss")
        self.assertEqual(self.source["core"]["箭"], 0)
        self.assertEqual(self.target["core"]["HP"], 9)
        with self.assertRaises(ValueError):
            self.resolve()
        self.assertEqual(len(self.state["rolls"]), 1)

    def test_hit_at_ac_and_hp_floor(self):
        self.assertEqual(self.resolve(7, formula="12")["amount"], 12)
        self.assertEqual(self.target["core"]["HP"], 0)

    def test_coc(self):
        self.source["core"]["攻击"] = 40
        self.assertEqual(self.resolve(0, 0, 3, 0, check="coc", bonus=1)["status"], "resolved")
        self.assertEqual(self.resolve(0, 0, 3, check="coc", bonus=-1)["status"], "miss")
        self.assertEqual(self.state["rolls"][-1]["result"], "大失败")

    def test_heal(self):
        self.assertEqual(self.resolve(5, check="none", kind="heal")["amount"], 8)
        self.assertEqual(self.target["core"]["HP"], 12)

    def test_manual_has_no_effect(self):
        for field in ("range", "formula", "attribute", "cost"):
            value = self.action.pop(field)
            before = deepcopy(self.state)
            self.assertEqual(self.resolve()["status"], "manual")
            self.assertEqual(self.state, before)
            self.action[field] = value
        self.assertEqual(self.resolve(kind="control")["status"], "manual")
        del self.target["core"]["AC"]
        self.assertEqual(self.resolve()["status"], "manual")
        del self.target["core"]["HP_MAX"]
        self.assertEqual(self.resolve(kind="heal", check="none")["status"], "manual")
        self.assertFalse(self.events)

    def test_strict_format(self):
        for invalid in (
            dict(formula="1d6;foo"),
            dict(formula="51d6"),
            dict(cost=True),
            dict(range=float("nan")),
            dict(range=False),
            dict(check="coc"),
            dict(manual=0),
            dict(target=1),
            dict(bonus=1),
            dict(name=[]),
        ):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                battle_rules.normalize_actions([dict(self.action, **invalid)], "dnd")
