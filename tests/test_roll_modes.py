"""Recorded server dice, resumable clicks and multi-target settlement."""

import json
import unittest
from copy import deepcopy
from unittest.mock import patch

import battle_rules
import game


class RollModesTest(unittest.TestCase):
    def setUp(self):
        self.room = {
            "seats": {
                key: dict(
                    id=key,
                    role="kp" if key == "kp" else "pl",
                    kind="ai" if key == "bot" else "human",
                )
                for key in ("kp", "p", "a", "b", "bot")
            }
        }
        self.game = game._state(self.room)
        self.effects = []
        self.game["encounters"] = {"active": {"effects": self.effects}}
        self.source = dict(
            id="caster",
            name="法师",
            seat="p",
            core={"法术DC": 15, "法术位": 2, "攻击": 5},
        )
        self.targets = [
            dict(
                id="card_" + key,
                name=key,
                seat=key if key != "npc" else None,
                npc=key == "npc",
                core={"HP": 20, "HP_MAX": 22, "AC": 15, "敏捷豁免": 2},
            )
            for key in ("a", "b", "npc", "bot")
        ]
        self.game["cards"].update({c["id"]: c for c in [self.source, *self.targets]})
        self.action = dict(
            name="火球",
            kind="damage",
            origin="spell",
            check="save",
            attribute="敏捷豁免",
            dcKey="法术DC",
            onSave="half",
            range=150,
            area=dict(shape="radius", size=4),
            formula="2d6+1",
            resource="法术位",
            cost=1,
        )
        self.work = {}

    def run_action(self, *dice, manual=(), click=None, ruleset="dnd"):
        (action,) = battle_rules.normalize_actions([self.action], ruleset)
        with patch("game.secrets.randbelow", side_effect=dice) as rand:
            outcome = battle_rules.advance(
                self.room,
                self.room["seats"]["p"],
                action,
                self.source,
                self.targets,
                lambda *_: None,
                self.work,
                manual=manual,
                clicked=click,
            )
            self.assertEqual(rand.call_count, len(dice))
        self.work = json.loads(json.dumps(self.work))
        return outcome

    def test_simultaneous_saves_resume_out_of_order_single_damage(self):
        manual = set(self.room["seats"])
        first = self.run_action(1, 15, manual=manual)
        self.assertEqual(first["status"], "waiting")
        a, b = first["requests"]
        self.assertEqual(
            [(r["seat"], r["kind"], r["modifier"]) for r in (a, b)],
            [("a", "save", 2), ("b", "save", 2)],
        )
        self.assertEqual(len(first["rolls"]), 2)
        second = self.run_action(12, manual=manual, click=b["id"])
        self.assertEqual(second["requests"], [a])
        with self.assertRaises(ValueError):
            self.run_action(manual=manual, click=b["id"])
        third = self.run_action(11, manual=manual, click=a["id"])
        (damage,) = third["requests"]
        self.assertEqual(
            (damage["seat"], damage["kind"], damage["expression"]),
            ("p", "damage", "2d6+1"),
        )
        self.assertEqual(len(third["rolls"]), 4)
        self.assertFalse(self.game["ledger"])
        self.assertEqual(self.source["core"]["法术位"], 2)
        outcome = self.run_action(3, 3, manual=manual, click=damage["id"])
        self.assertEqual(outcome["amount"], 9)
        self.assertEqual([c["core"]["HP"] for c in self.targets], [11, 16, 11, 16])
        self.assertEqual(self.source["core"]["法术位"], 1)
        self.assertEqual(len(self.game["ledger"]), 5)
        self.assertEqual(outcome["damaged"], [c["id"] for c in self.targets])
        self.assertEqual(outcome["rolls"], [r["id"] for r in self.game["rolls"]])
        self.assertEqual(len(outcome["rolls"]), 5)
        for roll in self.game["rolls"]:
            self.assertTrue(roll["autoSettled"])
            self.assertIsNone(roll["target"])
            self.assertTrue(game._visible_roll(roll, self.room["seats"]["kp"]))
            for player in ("a", "b", "p", "bot"):
                expected = roll["card"] == (
                    "caster" if player == "p" else "card_" + player
                )
                self.assertEqual(
                    game._visible_roll(roll, self.room["seats"][player]), expected
                )
        with self.assertRaises(ValueError):
            self.run_action(manual=manual, click=damage["id"])

    def test_roll_issued_before_animation_upgrade_still_works(self):
        self.targets = self.targets[:1]
        queued = self.run_action(manual={"a"})
        nonce = queued["requests"][0]["id"]
        (request,) = self.work["pending"].values()
        del request["rollId"]
        result = self.run_action(12, 3, 4, manual={"a"}, click=nonce)
        self.assertEqual(result["status"], "resolved")
        self.assertEqual(len(set(result["rolls"])), 2)
        self.assertNotIn(nonce, result["rolls"])

    def test_incomplete_save_no_partial_roll_or_payment(self):
        for key in ("敏捷豁免", "HP"):
            del self.targets[-1]["core"][key]
            before = deepcopy(self.game)
            self.assertEqual(self.run_action()["status"], "manual")
            self.assertEqual(self.game, before)
            self.targets[-1]["core"][key] = 20
        del self.action["onSave"]
        self.assertEqual(self.run_action()["status"], "manual")
        self.assertFalse(self.game["ledger"])

    def test_all_saved_negate_cost_without_damage(self):
        self.action["onSave"] = "negate"
        self.assertEqual(
            self.run_action(12, 12, 12, 12, manual={"p"})["status"], "miss"
        )
        self.assertEqual(self.source["core"]["法术位"], 1)
        self.assertEqual(len(self.game["ledger"]), 1)

    def test_control_dex_only_and_no_critical_on_save(self):
        self.targets = self.targets[:1]
        self.effects.extend(
            [
                dict(name="掩护", type="cover", value=2, target="card_a"),
                dict(name="祝福", type="save", value=1, target="card_a"),
                dict(name="网", type="restrained", target="card_a"),
            ]
        )
        self.action = dict(
            name="冰冻",
            kind="control",
            check="save",
            dc=26,
            attribute="敏捷豁免",
            range=60,
            effect=dict(type="stasis", rounds=1, breakOnDamage=True),
        )
        waiting = self.run_action(manual={"a"})
        (request,) = waiting["requests"]
        self.assertEqual(
            (request["modifier"], request["advantage"]), (5, "disadvantage")
        )
        result = self.run_action(19, 19, manual={"a"}, click=request["id"])
        self.assertEqual(result["affected"], ["card_a"])
        self.assertFalse(self.game["ledger"])
        self.work = {}
        self.targets[0]["core"]["体质豁免"] = 2
        self.action.update(attribute="体质豁免", dc=4)
        self.assertEqual(self.run_action(0)["status"], "miss")
        self.assertEqual(self.game["rolls"][-1]["total"], 4)

    def test_attack_then_critical_click_and_automatic_heal(self):
        self.targets = self.targets[:1]
        self.effects.extend(
            [
                dict(name="祝福", type="attack", value=2, target="caster"),
                dict(name="网", type="restrained", target="caster"),
                dict(name="困住", type="restrained", target="card_a"),
                dict(name="掩护", type="cover", value=2, target="card_a"),
            ]
        )
        self.action = dict(
            name="箭",
            kind="damage",
            check="dnd",
            attribute="攻击",
            formula="d4+2",
            range=30,
        )
        (attack,) = self.run_action(manual={"p"})["requests"]
        self.assertEqual((attack["modifier"], attack["advantage"]), (7, "normal"))
        self.assertEqual(
            self.run_action(8, manual={"p"}, click=attack["id"])["status"], "miss"
        )
        self.work = {}
        (attack,) = self.run_action(manual={"p"})["requests"]
        (amount,) = self.run_action(19, manual={"p"}, click=attack["id"])["requests"]
        self.assertEqual(amount["expression"], "2d4+2")
        self.assertEqual(
            self.run_action(1, 1, click=amount["id"], manual={"p"})["amount"], 6
        )
        self.work = {}
        self.action = dict(
            name="疗伤", kind="heal", check="none", formula="1d10+4", range=30
        )
        (heal,) = self.run_action(manual={"p"})["requests"]
        self.assertEqual(heal["kind"], "heal")
        self.assertEqual(self.run_action(9)["amount"], 14)
        self.assertEqual(self.targets[0]["core"]["HP"], 22)

    def test_coc_penalty_cancels_bonus(self):
        self.targets = self.targets[:1]
        self.source["core"]["射击"] = 45
        self.effects.append(dict(name="昏暗", type="coc", value=-1, target="caster"))
        self.action = dict(
            name="射击",
            kind="damage",
            check="coc",
            attribute="射击",
            bonus=1,
            formula="1d4",
            range=15,
        )
        (req,) = self.run_action(manual={"p"}, ruleset="coc")["requests"]
        self.assertEqual((req["kind"], req["bonus"]), ("check", 0))
        self.assertEqual(
            self.run_action(0, 5, click=req["id"], manual={"p"}, ruleset="coc")[
                "status"
            ],
            "miss",
        )

    def test_strict_structure(self):
        for change in (
            dict(dc=1),
            dict(dcKey=[]),
            dict(origin="unknown"),
            dict(onSave="kill"),
            dict(area=dict(shape="radius", size=True)),
            dict(area=dict(shape="square", size=13)),
            dict(area=dict(shape="radius", size=2, targets=[])),
            dict(effect={}),
        ):
            with self.subTest(change=change), self.assertRaises(ValueError):
                battle_rules.normalize_actions([dict(self.action, **change)], "dnd")
        for change in (
            dict(rounds=False),
            dict(rounds=601),
            dict(maxSize=0),
            dict(concentration=1),
            dict(value=-1),
            dict(type="web"),
            dict(until="end"),
            dict(hp=1),
        ):
            effect = dict(type="attack", value=2, rounds=1)
            effect.update(change)
            action = dict(
                name="鼓舞", kind="buff", check="none", range=30, effect=effect
            )
            with self.subTest(change=change), self.assertRaises(ValueError):
                battle_rules.normalize_actions([action], "dnd")

    def test_web_preflight_then_save_without_charging_again(self):
        self.targets = self.targets[:1]
        zone = dict(
            name="蛛网",
            kind="zone",
            check="save",
            attribute="敏捷豁免",
            dcKey="法术DC",
            range=60,
            area=dict(shape="square", size=4),
            effect=dict(type="web", rounds=60),
            resource="法术位",
            cost=1,
        )
        (zone,) = battle_rules.normalize_actions([zone], "dnd")
        self.assertIsNone(battle_rules.preflight(zone, self.source, []))
        self.assertTrue(
            battle_rules.preflight(dict(zone, dcKey="未知"), self.source, [])
        )
        self.action = dict(
            name="蛛网",
            kind="control",
            check="save",
            attribute="敏捷豁免",
            dcKey="法术DC",
            range=60,
            effect=dict(type="restrained", rounds=60),
        )
        (req,) = self.run_action(manual={"a"})["requests"]
        self.assertEqual(
            self.run_action(2, click=req["id"], manual={"a"})["affected"], ["card_a"]
        )
        self.assertFalse(self.game["ledger"])

    def test_buff_no_roll_and_untyped_control_needs_host(self):
        self.targets = self.targets[:1]
        self.action = dict(
            name="鼓舞",
            kind="buff",
            check="none",
            range=30,
            effect=dict(type="attack", value=2, rounds=1, until="sourceEnd"),
        )
        result = self.run_action(manual={"p"})
        self.assertEqual(result, dict(status="resolved", affected=["card_a"], rolls=[]))
        self.work = {}
        self.action = dict(name="催眠", kind="control", check="none", range=30)
        self.assertEqual(self.run_action()["status"], "manual")

    def test_mixed_negate_and_hp_floor(self):
        self.action.update(onSave="negate")
        self.targets[0]["core"]["HP"] = 1
        self.targets[2]["core"]["HP"] = 0
        result = self.run_action(0, 12, 0, 12, 5, 5)
        self.assertEqual([c["core"]["HP"] for c in self.targets], [0, 20, 0, 20])
        self.assertEqual(result["damaged"], ["card_a"])
        self.assertEqual(result["amount"], 13)
