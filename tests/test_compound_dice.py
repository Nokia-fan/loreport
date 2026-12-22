"""Check the deployed check path against independent arithmetic for every d20 pair."""

from itertools import product
from unittest import TestCase
from unittest.mock import patch

import battle_rules as rules
import game
from encounters import _initiative


class CompoundDice(TestCase):
    def setUp(self):
        self.pl = dict(id="roller", role="pl", kind="human")
        self.room = dict(seats={"roller": self.pl})
        self.state = game._state(self.room)
        self.card = dict(
            id="pc", seat="roller", name="巡游者", core={"先攻": 12, "察觉": 3}
        )
        self.state["cards"]["pc"] = self.card

    def test_all_pairs_advantage_disadvantage_and_extra_d8(self):
        values = []

        def draw(sides):
            die, number = values.pop(0)
            self.assertEqual(sides, die)
            return number - 1

        for adv, choose in (("advantage", max), ("disadvantage", min)):
            row = dict(
                initiative=_initiative(self.card["core"], "dnd"),
                initiativeRoll=rules.initiative_spec(
                    dict(advantage=adv, adjustment="1d8")
                ),
            )
            req = rules.initiative_request(self.card, row)
            totals = []
            with patch("game.secrets.randbelow", draw):
                for a, b, extra in product(range(1, 21), range(1, 21), range(1, 9)):
                    values[:] = [(20, a), (20, b), (8, extra)]
                    got = rules.roll_initiative(
                        self.room, self.pl, self.card, req, lambda *_: None
                    )
                    self.assertFalse(values)
                    self.assertEqual(got, choose(a, b) + extra + 12)
                    totals.append(got)
            self.assertEqual((len(totals), min(totals), max(totals)), (3200, 14, 40))

    def test_check_arithmetic_for_signed_and_compound_modifiers(self):
        for modifier, extra, expected in (
            (-4, "1d8+1d4-3", 10),
            (3, "-1d8+1d4+2", 10),
            (0, "1d8-1d4", 13),
        ):
            self.card["core"]["察觉"] = modifier
            (action,) = rules.normalize_actions(
                [
                    dict(
                        name="留意",
                        kind="check",
                        check="dnd",
                        range=0,
                        attribute="察觉",
                        adjustment=extra,
                        dc=11,
                    )
                ],
                "dnd",
            )
            with patch("game.secrets.randbelow", side_effect=[8, 5, 1]):
                rules.advance(
                    self.room,
                    self.pl,
                    action,
                    self.card,
                    [self.card],
                    lambda *_: None,
                    {},
                )
            self.assertEqual(self.state["rolls"][-1]["total"], expected)

    def test_ability_score_is_not_a_saving_throw_bonus(self):
        self.card["core"]["敏捷"] = 16
        (action,) = rules.normalize_actions(
            [
                dict(
                    name="闪避",
                    kind="check",
                    check="dnd",
                    range=0,
                    attribute="敏捷",
                    dc=12,
                )
            ],
            "dnd",
        )
        with patch("game.secrets.randbelow", return_value=8):
            rules.advance(
                self.room, self.pl, action, self.card, [self.card], lambda *_: None, {}
            )
        self.assertEqual(self.state["rolls"][-1]["total"], 12)
        (save,) = rules.normalize_actions(
            [
                dict(
                    name="法术",
                    kind="damage",
                    check="save",
                    attribute="敏捷",
                    formula="2d6",
                    range=12,
                    dc=15,
                    onSave="half",
                )
            ],
            "dnd",
        )
        self.assertIn("六维", rules.preflight(save, self.card, [self.card]))

    def test_coc_standalone_check_penalty_not_damage(self):
        self.card["core"]["辨识"] = 67
        (action,) = rules.normalize_actions(
            [
                dict(
                    name="检视",
                    kind="check",
                    check="coc",
                    range=0,
                    attribute="辨识",
                    bonus=-1,
                )
            ],
            "coc",
        )
        with patch("game._coc_roll", return_value=(72, [{"bonus": -1}])) as dice:
            result = rules.advance(
                self.room, self.pl, action, self.card, [self.card], lambda *_: None, {}
            )
        dice.assert_called_once_with(-1)
        self.assertEqual(self.state["rolls"][-1]["result"], "失败")
        self.assertEqual(result["status"], "resolved")
        self.assertFalse(self.state["ledger"])

    def test_excess_dice_and_illegal_claims_rejected_before_roll(self):
        for invalid in (
            dict(advantage="double"),
            dict(modifier=12),
            dict(result=20),
            dict(adjustment="1d8+-1"),
            dict(adjustment="2d1"),
            dict(advantage="advantage", adjustment="99d8"),
            dict(adjustment=None),
        ):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                rules.initiative_spec(invalid)
        for mod in ("2d-8", "1d4+5", "-1d4", "21d4", {}, "2+2"):
            with self.assertRaises(ValueError):
                rules.normalize_actions(
                    [
                        dict(
                            name="祝祷",
                            kind="buff",
                            range=0,
                            check="none",
                            effect=dict(type="save", rounds=2, dice=mod),
                        )
                    ],
                    "dnd",
                )
        self.assertFalse(self.state["rolls"])

    def test_too_many_active_bonus_dice_go_to_host_without_partial_roll(self):
        (action,) = rules.normalize_actions(
            [
                dict(
                    name="扫击",
                    kind="damage",
                    check="dnd",
                    range=5,
                    attribute="察觉",
                    adjustment="90d4",
                    formula="1d4",
                )
            ],
            "dnd",
        )
        self.state["encounters"] = {
            "active": {
                "effects": [dict(target="pc", type="attack", name="增能", dice="10d4")]
            }
        }
        target = dict(id="npc", npc=True, core={"AC": 16, "HP": 20})
        out = rules.advance(
            self.room, self.pl, action, self.card, [target], lambda *_: None, {}
        )
        self.assertEqual(out["status"], "manual")
        self.assertFalse(self.state["rolls"])
        self.assertEqual(target["core"]["HP"], 20)
