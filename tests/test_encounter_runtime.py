"""Real local room transactions for deterministic dice, authority, zones and turns."""

import json
import secrets
from unittest import TestCase
from unittest.mock import patch

import test_encounters as fx
from storage import load_room, save
from test_room import Player


def spell(**kw):
    return dict(
        dict(
            name="火球",
            origin="spell",
            kind="damage",
            check="save",
            attribute="敏捷豁免",
            dcKey="法术DC",
            formula="8d6",
            range=150,
            onSave="half",
            resource="法术位",
            cost=1,
            area=dict(shape="radius", size=1),
        ),
        **kw,
    )


def web():
    return dict(
        name="蛛网",
        origin="spell",
        kind="zone",
        check="save",
        attribute="敏捷豁免",
        dc=18,
        effect=dict(type="web", rounds=600, concentration=True),
        range=60,
        area=dict(shape="square", size=2),
        resource="魔力",
        cost=1,
    )


def stasis():
    return dict(
        name="瞬间停滞",
        origin="class",
        kind="control",
        check="save",
        attribute="体质豁免",
        dc=16,
        effect=dict(
            type="stasis", until="sourceEnd", rounds=1, maxSize=2, breakOnDamage=True
        ),
        resource="魔力",
        cost=1,
        range=60,
    )


def aura(kind, typ, name, **kw):
    return dict(
        name=name,
        kind=kind,
        check="none",
        range=30,
        slot="bonus",
        effect=dict(type=typ, rounds=3, **kw),
    )


class RuntimeTests(TestCase):
    human = fx.Encounters.human
    view = fx.Encounters.view
    rejected = fx.Encounters.rejected
    setUp = fx.Encounters.setUp

    def plans(self, p=None):
        return self.view(p)["game"]["encounters"]

    def active(self, p=None):
        return self.plans(p)["active"]

    def player(self, op, **kw):
        return self.pl.action(self.room_id, "game.encounter_" + op, kw)

    def request(self, kind, p=None):
        (req,) = self.plans(p or self.pl)["rollRequests"]
        self.assertEqual(req["kind"], kind)
        self.assertNotIn("seat", req)
        return req

    def setup_board(
        self, *, actions=None, opponents=None, hero=None, npc=None, deploy=True
    ):
        a, b = self.cmd["units"][:2]
        a["supplement"] = {
            **fx.original(),
            "先攻": 12,
            "敏捷豁免": 3,
            "体质豁免": 8,
            "法术DC": 18,
            "HP": 50,
            "HP_MAX": 68,
            "AC": 20,
            **(hero or {}),
        }
        b["core"].update(
            {"法术DC": 18, "法术位": 2, "敏捷豁免": 3, "体质豁免": 2, **(npc or {})}
        )
        if actions is not None:
            a["actions"] = actions
        if opponents is not None:
            b["actions"] = opponents
        draft = self.human("game.encounter_prepare", self.cmd)
        if deploy:
            self.human("game.encounter_confirm", fx.pair(draft))
            self.human("game.mode", dict(mode="combat"))
            self.next()
        return draft

    def next(self, times=1):
        for _ in range(times):
            self.human("game.next", {})

    def tokens(self):
        return self.view()["scenes"]["items"][0]["tokens"]

    def action(self, index=0, *, actor=0, target=1, to=None):
        active, tokens = self.active(), self.tokens()
        data = dict(
            id=active["id"],
            scene=active["scene"],
            turn=active["turn"],
            actor=tokens[actor]["id"],
            action=index,
        )
        if to:
            data["to"] = to
        else:
            data["target"] = tokens[target]["id"]
        if actor:
            return self.human("game.encounter_act", data)
        return self.player("act", **data)

    def core(self, index=0):
        name = self.tokens()[index]["name"]
        return next(
            c["core"] for c in self.view()["game"]["cards"] if c["name"] == name
        )

    def move(self, index, to):
        data = dict(scene=self.active()["scene"], id=self.tokens()[index]["id"], to=to)
        if index:
            return self.human("scene.move", data)
        return self.pl.action(self.room_id, "scene.move", data)

    def initiative(self, manual):
        unit = self.cmd["units"][0]
        unit.pop("score")
        unit["initiativeRoll"] = dict(advantage="advantage", adjustment="1d8")
        self.assertTrue(self.plans(self.pl)["autoRoll"])
        if manual:
            self.player("auto", enabled=False)
        draft = self.setup_board(deploy=False)
        with patch("game.secrets.randbelow", side_effect=[4, 16, 5]) as rng:
            result = self.human("game.encounter_confirm", fx.pair(draft))
            if manual:
                self.assertEqual(result["status"], "waiting")
                self.assertFalse(self.view()["scenes"]["items"])
                self.assertFalse(self.view()["game"]["rolls"])
                req = self.request("initiative")
                self.assertNotEqual(req["id"], req["rollId"])
                self.assertNotIn(req["rollId"], json.dumps(self.view()))
                self.assertEqual(
                    (req["modifier"], req["expression"]), (12, "优势 2d20+1d8")
                )
                self.rejected(400, self.browser, "game.mode", dict(mode="combat"))
                self.rejected(
                    403, self.browser, "game.encounter_roll", dict(id=req["id"])
                )
                result = self.player("roll", id=req["id"])
                self.rejected(400, self.pl, "game.encounter_roll", dict(id=req["id"]))
            self.assertEqual(result["status"], "confirmed")
            self.assertEqual([c.args for c in rng.call_args_list], [(20,), (20,), (8,)])
        g = self.view(self.pl)["game"]
        (roll,) = g["rolls"]
        if manual:
            self.assertEqual(roll["id"], req["rollId"])
            self.assertNotIn(req["id"], json.dumps(roll))
        self.assertEqual((roll["total"], g["initiative"][0]["score"]), (35, 35))
        self.assertEqual(
            (
                roll["detail"][0]["values"],
                roll["detail"][0]["chosen"],
                roll["detail"][0]["modifier"],
                roll["detail"][1]["values"],
            ),
            ([5, 17], 17, 12, [6]),
        )
        self.assertEqual(g["mode"], "free")

    def test_manual_compound_initiative(self):
        self.initiative(True)

    def test_auto_compound_initiative(self):
        self.initiative(False)

    def test_legacy_queued_initiative_uses_fresh_roll_id(self):
        self.cmd["units"][0].pop("score")
        self.player("auto", enabled=False)
        draft = self.setup_board(deploy=False)
        self.human("game.encounter_confirm", fx.pair(draft))
        nonce = self.request("initiative")["id"]
        with self.app.db.transaction(True) as con:
            room = load_room(con, self.room_id)
            pending = room["game"]["encounters"]["starting"]["pending"]
            del pending[self.pc]["rollId"]
            save(con, room)
        self.assertNotIn("rollId", self.request("initiative"))
        with patch("game.secrets.randbelow", return_value=9) as dice:
            self.assertEqual(self.player("roll", id=nonce)["status"], "confirmed")
        dice.assert_called_once_with(20)
        game = self.view(self.pl)["game"]
        (record,) = game["rolls"]
        self.assertNotEqual(record["id"], nonce)
        self.assertEqual((record["total"], game["initiative"][0]["score"]), (22, 22))

    def test_fireball_multiple_humans_and_ai_click_ownership(self):
        guest = Player(self.browser.base)
        guest.api("/api/register", {"name": "同伴", "password": secrets.token_hex(16)})
        guest.api("/api/join", {"invite": self.view()["invite"]})
        second = self.view(guest)["me"]["id"]
        for seat, at, name in ((second, "B1", "战士"), (self.seat, "B3", "守护者")):
            self.human("game.card_create", dict(id=seat, seat=seat, name=name))
            self.cmd["units"].append(
                dict(
                    card=seat,
                    score=6,
                    at=at,
                    side="party",
                    actions=[],
                    supplement={"HP": 50, "HP_MAX": 50, "敏捷豁免": 3},
                )
            )
        self.rejected(403, self.browser, "game.encounter_auto", dict(enabled=False))
        self.rejected(
            400, self.pl, "game.encounter_auto", dict(enabled=True, attack=False)
        )
        self.player("auto", enabled=False)
        guest.action(self.room_id, "game.encounter_auto", {"enabled": False})
        self.setup_board(opponents=[spell()])
        self.next()
        with patch(
            "game.secrets.randbelow", side_effect=[16, 5, 14, 0, 1, 2, 3, 4, 5, 1, 3]
        ) as rnd:
            self.assertEqual(self.action(actor=1, to="A2"), {"status": "waiting"})
            self.assertTrue(self.active()["waiting"])
            self.assertNotIn("rollRequests", self.plans())
            self.assertNotIn("autoRoll", self.plans())
            self.assertEqual(len(self.view()["game"]["rolls"]), 1)
            mine = self.request("save")
            theirs = self.request("save", guest)
            self.assertNotIn(theirs["rollId"], json.dumps(self.view(self.pl)))
            self.assertNotIn(mine["rollId"], json.dumps(self.view(guest)))
            self.assertNotEqual(theirs["rollId"], mine["rollId"])
            self.rejected(400, self.pl, "game.encounter_roll", dict(id=mine["rollId"]))
            self.rejected(
                400,
                self.pl,
                "game.encounter_roll",
                dict(id=mine["id"], rollId=mine["rollId"]),
            )
            self.assertNotIn(theirs["id"], json.dumps(self.view(self.pl)))
            self.assertNotEqual(mine["id"], theirs["id"])
            self.assertEqual(self.core(1)["法术位"], 2)
            self.rejected(403, self.pl, "game.encounter_roll", dict(id=theirs["id"]))
            self.rejected(
                400, self.pl, "game.encounter_roll", dict(id=mine["id"], total=20)
            )
            self.rejected(400, self.browser, "game.next", {})
            self.rejected(400, self.browser, "game.end_turn", {})
            self.rejected(
                400,
                self.browser,
                "game.change",
                dict(card=self.pc, change=dict(kind="core", key="HP", value=0)),
            )
            self.rejected(
                400,
                self.browser,
                "scene.move",
                dict(id=self.tokens()[1]["id"], scene=self.active()["scene"], to="E1"),
            )
            # Changing the preference affects future actions, not outstanding nonces.
            self.player("auto", enabled=True)
            response = guest.action(
                self.room_id,
                "game.encounter_roll",
                dict(id=theirs["id"]),
                "second-click",
            )
            self.assertEqual(response, {"status": "waiting"})
            self.assertEqual(self.core()["HP"], 50)
            self.assertEqual(self.core(2)["HP"], 50)
            self.assertEqual(
                guest.action(
                    self.room_id,
                    "game.encounter_roll",
                    dict(id=theirs["id"]),
                    "second-click",
                ),
                response,
            )
            self.rejected(400, guest, "game.encounter_roll", dict(id=theirs["id"]))
            self.assertEqual(self.player("roll", id=mine["id"]), {"status": "resolved"})
            self.assertEqual(rnd.call_count, 11)
        # 1+2+3+4+5+6+2+4 = 27. Successful saves take floor(27/2).
        self.assertEqual([self.core(i)["HP"] for i in (0, 2, 3)], [37, 23, 37])
        self.assertEqual(self.core(1)["法术位"], 1)
        self.assertEqual(
            [r["total"] for r in self.view()["game"]["rolls"]], [20, 9, 18, 27]
        )
        self.assertEqual(
            [r["total"] for r in self.view(self.pl)["game"]["rolls"]], [18]
        )
        self.assertEqual([r["total"] for r in self.view(guest)["game"]["rolls"]], [9])
        self.assertEqual(self.view(guest)["game"]["rolls"][0]["id"], theirs["rollId"])
        self.assertEqual(self.view(self.pl)["game"]["rolls"][0]["id"], mine["rollId"])
        self.assertFalse(self.active()["waiting"])
        self.assertFalse(self.view()["game"]["ended"])

    def test_manual_attack_critical_damage_and_heal(self):
        attack = self.cmd["units"][0]["actions"][0]
        attack.update(formula="1d8+2d6+5", advantage="advantage", adjustment="1d4-1")
        self.player("auto", enabled=False)
        self.setup_board()
        with patch(
            "game.secrets.randbelow", side_effect=[2, 19, 2, 0, 1, 2, 3, 4, 5, 3]
        ) as rng:
            self.assertEqual(self.action()["status"], "waiting")
            strike = self.request("attack")
            self.assertEqual(strike["expression"], "优势 2d20+1d4")
            self.assertEqual(strike["modifier"], 7)
            self.assertEqual(self.player("roll", id=strike["id"])["status"], "waiting")
            damage = self.request("damage")
            self.assertEqual(damage["expression"], "2d8+4d6+5")
            self.rejected(400, self.pl, "game.encounter_roll", dict(id=strike["id"]))
            self.assertEqual(self.core()["魔力"], 3)
            self.assertEqual(self.core(1)["HP"], 30)
            self.assertEqual(self.player("roll", id=damage["id"])["amount"], 26)
            self.assertEqual((self.core(1)["HP"], self.core()["魔力"]), (4, 2))
            self.assertEqual(self.action(1, target=0)["status"], "waiting")
            req = self.request("heal")
            self.assertEqual(self.player("roll", id=req["id"])["amount"], 8)
            self.assertEqual(
                [m.args[0] for m in rng.call_args_list],
                [20, 20, 4, 8, 8, 6, 6, 6, 6, 4],
            )
        self.assertEqual(self.core()["HP"], 58)
        self.assertEqual(
            [r["id"] for r in self.view(self.pl)["game"]["rolls"]],
            [strike["rollId"], damage["rollId"], req["rollId"]],
        )
        self.assertEqual(
            [r["total"] for r in self.view()["game"]["rolls"]], [30, 26, 8]
        )

    def test_abort_invalidate_old_prompts_does_not_repeat_attack(self):
        self.player("auto", enabled=False)
        self.setup_board()
        self.action()
        req = self.request("attack")
        active = self.active()
        abort = dict(id=active["id"], turn=active["turn"])
        self.rejected(403, self.pl, "game.encounter_abort", abort)
        self.human("game.encounter_abort", abort)
        self.assertFalse(self.active()["actors"][0]["used"])
        self.action()
        self.rejected(400, self.browser, "game.encounter_abort", abort)
        self.rejected(400, self.pl, "game.encounter_roll", dict(id=req["id"]))
        with patch("game.secrets.randbelow", return_value=14):
            self.player("roll", id=self.request("attack")["id"])
        self.request("damage")
        self.human(
            "game.encounter_abort", dict(id=active["id"], turn=self.active()["turn"])
        )
        self.assertEqual(self.active()["actors"][0]["used"], ["action"])
        self.assertEqual(len(self.view()["game"]["rolls"]), 1)
        self.assertEqual(self.core()["魔力"], 3)
        self.assertEqual(self.core(1)["HP"], 30)

    def test_stasis_uses_class_not_spell_dc_blocks_then_damage_breaks(self):
        self.setup_board(actions=[stasis()])
        with patch("game.secrets.randbelow", side_effect=[13, 12]):
            self.assertEqual(
                self.action()["status"], "miss"
            )  # 14+2 exactly class DC 16
            self.next(2)
            self.assertEqual(self.action()["status"], "resolved")
        self.assertEqual(self.core()["魔力"], 1)
        self.assertEqual(self.active()["effects"][0]["type"], "stasis")
        self.human("game.end_turn", {})
        self.next()
        self.assertFalse(self.active()["actors"][1]["canAct"])
        with self.assertRaisesRegex(ValueError, "失能"):
            self.action(actor=1, target=0)
        with self.assertRaisesRegex(ValueError, "移动"):
            self.move(1, "E2")
        cid = next(c["id"] for c in self.view()["game"]["cards"] if c["npc"])
        self.human(
            "game.change",
            dict(
                card=cid, change=dict(kind="core", key="HP", action="delta", value=-1)
            ),
        )
        self.assertFalse(self.active()["effects"])
        self.assertTrue(self.active()["actors"][1]["canAct"])
        self.assertEqual(self.move(1, "E2")["to"], "E2")

    def test_next_source_end_and_retirement(self):
        self.setup_board(actions=[stasis()])
        with patch("game.secrets.randbelow", return_value=0):
            self.action()
            self.human("game.end_turn", {})
            self.next(2)
            self.assertEqual(len(self.active()["effects"]), 1)
            self.human("game.end_turn", {})
            self.assertFalse(self.active()["effects"])
            self.next(2)
            self.action()
            self.assertTrue(self.active()["effects"])
        foe = self.tokens()[1]
        self.human(
            "game.unit_remove",
            dict(id=foe["initiative"], scene=self.active()["scene"], token=foe["id"]),
        )
        self.assertEqual(len(self.tokens()), 1)
        self.assertFalse(self.active()["effects"])

    def test_caster_retirement_after_map_only_removal(self):
        self.setup_board(opponents=[dict(stasis(), resource="法术位")])
        self.next()
        with patch("game.secrets.randbelow", return_value=0):
            self.action(actor=1, target=0)
        self.next()
        caster = self.tokens()[1]
        self.human(
            "scene.remove",
            dict(scene=self.active()["scene"], collection="tokens", id=caster["id"]),
        )
        self.assertEqual(self.active()["effects"][0]["type"], "stasis")
        self.assertFalse(self.active(self.pl)["actors"][0]["canAct"])
        self.human("game.unit_remove", dict(id=caster["initiative"]))
        self.assertFalse(self.active()["effects"])
        self.assertTrue(self.active(self.pl)["actors"][0]["canAct"])
        self.assertEqual(self.move(0, "B2")["to"], "B2")
        self.assertEqual(len(self.view()["game"]["rolls"]), 1)

    def test_caster_retirement_clears_web_after_unlink(self):
        self.setup_board(opponents=[dict(web(), resource="法术位")])
        self.next()
        self.action(actor=1, to="A1")
        with patch("game.secrets.randbelow", return_value=0):
            self.next()
        caster = self.tokens()[1]
        self.assertTrue(self.active()["zones"])
        self.assertEqual(self.active()["effects"][0]["type"], "restrained")
        self.human(
            "scene.remove",
            dict(scene=self.active()["scene"], collection="tokens", id=caster["id"]),
        )
        self.human("game.unit_remove", dict(id=caster["initiative"]))
        self.assertFalse(self.active()["zones"])
        self.assertFalse(self.active()["effects"])
        self.assertEqual(self.move(0, "B2")["cost"], 1)

    def test_stasis_size_and_no_cue_without_roll(self):
        self.cmd["map"]["rows"] = ["......"] * 4
        self.cmd["units"][1].update(size=3, at="D1")
        self.setup_board(actions=[stasis(), aura("buff", "attack", "激励", value=2)])
        self.rejected(
            400,
            self.pl,
            "game.encounter_act",
            dict(
                id=self.active()["id"],
                scene=self.active()["scene"],
                actor=self.tokens()[0]["id"],
                target=self.tokens()[1]["id"],
                turn=self.active()["turn"],
                action=0,
            ),
        )
        self.assertFalse(self.active()["actors"][0]["used"])
        self.assertEqual(self.action(1, target=0)["rolls"], [])
        self.assertFalse(self.view()["game"]["rolls"])
        self.assertFalse(self.view()["scenes"]["items"][0].get("effects"))
        self.assertEqual(self.core()["魔力"], 3)

    def test_web_zone_entry_difficult_and_concentration(self):
        self.cmd["map"]["rows"] = ["......"] * 3
        self.cmd["map"]["diagonal"] = False
        self.setup_board(actions=[web()])
        self.assertEqual(self.action(to="B1")["status"], "resolved")
        self.assertEqual(self.core()["魔力"], 2)
        self.assertFalse(self.view()["game"]["rolls"])
        self.assertEqual(self.active()["zones"][0]["cells"], ["B1", "C1", "B2", "C2"])
        self.next()
        with self.assertRaisesRegex(ValueError, "持续区域"):
            self.move(1, "B2")
        with patch("game.secrets.randbelow", return_value=13):
            self.assertEqual(self.move(1, "C2")["cost"], 2)
        self.assertEqual(self.active()["effects"][0]["type"], "restrained")
        self.assertEqual(self.core()["魔力"], 2)
        with self.assertRaisesRegex(ValueError, "移动"):
            self.move(1, "C3")
        self.next()
        self.action(to="E1")
        self.assertEqual(len(self.active()["zones"]), 1)
        self.assertFalse(self.active()["effects"])
        self.assertEqual(self.core()["魔力"], 1)
        self.assertEqual(len(self.view()["game"]["rolls"]), 1)

    def test_web_turn_start_waits_for_manual_save_then_removal(self):
        self.player("auto", enabled=False)
        self.setup_board(opponents=[dict(web(), resource="法术位")])
        self.next()
        self.action(actor=1, to="A1")
        self.assertFalse(self.view()["game"]["rolls"])
        self.assertEqual(self.core(1)["法术位"], 1)
        self.next()
        save = self.request("save")
        self.assertEqual(save["attribute"], "敏捷豁免")
        self.assertTrue(self.active()["waiting"])
        self.assertFalse(self.active(self.pl)["actors"][0]["canAct"])
        with patch("game.secrets.randbelow", return_value=13):
            self.player("roll", id=save["id"])
        self.assertEqual(self.view()["game"]["rolls"][0]["total"], 17)
        self.assertFalse(self.active()["waiting"])
        self.assertEqual(self.active()["effects"][0]["type"], "restrained")
        self.assertEqual(self.core(1)["法术位"], 1)
        # Restrained does not imply incapacitated.
        self.assertTrue(self.active(self.pl)["actors"][0]["canAct"])
        self.assertEqual(self.action()["status"], "waiting")
        self.assertEqual(self.request("attack")["advantage"], "disadvantage")
        self.human(
            "game.encounter_abort",
            dict(id=self.active()["id"], turn=self.active()["turn"]),
        )
        remove = dict(id=self.active()["id"], effect=self.active()["zones"][0]["id"])
        self.rejected(403, self.pl, "game.encounter_remove_effect", remove)
        self.human("game.encounter_remove_effect", remove)
        self.assertFalse(self.active()["effects"])
        self.assertFalse(self.active()["zones"])
        self.assertEqual(self.move(0, "B2")["cost"], 1)

    def test_web_on_accepted_move_only(self):
        self.human("room.settings", dict(map_move_approval=True))
        self.player("auto", enabled=False)
        self.setup_board(opponents=[dict(web(), resource="法术位")])
        self.next()
        self.action(actor=1, to="B1")
        self.next()
        self.assertTrue(self.move(0, "B2")["pending"])
        self.assertFalse(self.active()["waiting"])
        board = self.view()["scenes"]["items"][0]
        self.human(
            "scene.approve",
            dict(scene=board["id"], id=board["proposals"][0]["id"], decision="accept"),
        )
        self.assertEqual(self.request("save")["modifier"], 3)
        with patch("game.secrets.randbelow", return_value=14):
            self.player("roll", id=self.request("save")["id"])
        self.assertFalse(self.active()["effects"])
        self.assertEqual(self.tokens()[0]["at"], "B2")

    def test_status_attack_dice_cover_ac_and_debuff(self):
        attack = self.cmd["units"][0]["actions"][0]
        attack["formula"] = "1d4+2"
        self.setup_board(
            actions=[
                attack,
                aura("buff", "attack", "祝福", dice="1d4"),
                aura("debuff", "ac", "破甲", value=-2),
            ],
            opponents=[aura("cover", "cover", "掩护", value=5)],
        )
        self.action(1, target=0)
        self.next()
        self.action(actor=1, target=1)
        self.next()
        with patch("game.secrets.randbelow", side_effect=[5, 1, 5, 1, 2]):
            # 6+8+2 vs 17, then 6+8+2 vs 15 with the debuff.
            self.assertEqual(self.action()["status"], "miss")
            self.next(2)
            self.action(2)
            self.assertEqual(self.action()["amount"], 5)
        self.assertEqual(
            [r["total"] for r in self.view()["game"]["rolls"]], [16, 16, 5]
        )
        self.assertEqual(self.core(1)["HP"], 25)
        self.assertEqual(self.core(1)["AC"], 12)

    def test_save_adjustment_disadvantage_bonus_and_penalty(self):
        self.setup_board(
            actions=[aura("buff", "save", "祷言", dice="1d4")],
            opponents=[
                spell(advantage="disadvantage", adjustment="-1d6+1", formula="2d6+1")
            ],
        )
        self.player("auto", enabled=False)
        self.action(target=0)
        self.next()
        self.action(actor=1, to="A2")
        req = self.request("save")
        self.assertEqual((req["expression"], req["modifier"]), ("劣势 2d20-1d6+1d4", 4))
        with patch("game.secrets.randbelow", side_effect=[14, 16, 2, 1, 3, 4]):
            self.player("roll", id=req["id"])
        self.assertEqual([r["total"] for r in self.view()["game"]["rolls"]], [18, 10])
        self.assertEqual(self.core()["HP"], 45)

    def test_custom_checks_and_non_damage_formula(self):
        self.setup_board(
            actions=[
                dict(
                    name="识破",
                    kind="check",
                    check="dnd",
                    attribute="察觉",
                    dc=15,
                    advantage="advantage",
                    adjustment="-1d4",
                    range=0,
                ),
                dict(
                    name="共鸣",
                    kind="check",
                    check="none",
                    formula="2d10+1d8-4",
                    range=0,
                    slot="bonus",
                ),
            ],
            hero={"察觉": 3},
        )
        with patch("game.secrets.randbelow", side_effect=[2, 15, 3, 3, 6, 7]):
            self.assertEqual(self.action(target=0)["status"], "resolved")
            self.assertEqual(self.action(1, target=0)["status"], "resolved")
        self.assertEqual([r["total"] for r in self.view()["game"]["rolls"]], [15, 15])
        self.assertEqual(self.view()["game"]["rolls"][0]["result"], "成功")
        self.assertEqual((self.core()["HP"], self.core(1)["HP"]), (50, 30))

    def test_waiting_nonce_cross_room_and_preference_isolation(self):
        self.player("auto", enabled=False)
        self.setup_board()
        self.action()
        req = self.request("attack")
        rid = self.browser.api("/api/rooms", {"name": "另一个团", "ruleset": "dnd"})[
            "id"
        ]
        self.pl.api(
            "/api/join", {"invite": self.browser.api("/api/rooms/" + rid)["invite"]}
        )
        elsewhere = self.pl.api("/api/rooms/" + rid)
        self.assertTrue(elsewhere["game"]["encounters"]["autoRoll"])
        self.assertNotIn(req["id"], json.dumps(elsewhere))
        with self.assertRaises(fx.HTTPError) as err:
            self.pl.action(rid, "game.encounter_roll", dict(id=req["id"]))
        self.assertEqual(err.exception.code, 400)
        self.assertEqual(self.request("attack"), req)
