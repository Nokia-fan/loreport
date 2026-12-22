"""Health aliases must not redirect encounter effects to a second balance."""

import unittest

import test_encounters as fx
from storage import load_room, save


class EncounterHealthTests(unittest.TestCase):
    setUp = fx.Encounters.setUp
    human = fx.Encounters.human
    view = fx.Encounters.view
    rejected = fx.Encounters.rejected
    command = fx.Encounters.command
    play = fx.Encounters.play

    def stats(self, fields):
        for key, value in fields.items():
            self.human(
                "game.change",
                dict(card=self.pc, change=dict(kind="core", key=key, value=value)),
            )

    def test_damage_and_healing_keep_original_chinese_fields(self):
        self.stats({"生命值": 30, "生命值上限": 40})
        player, enemy = self.cmd["units"]
        player.update(
            supplement={"HP": 30, "HP_MAX": 40, "药剂": 3},
            actions=[
                dict(name="急救", kind="heal", check="none", formula="3", range=0)
            ],
        )
        enemy["actions"] = [
            dict(name="打击", kind="damage", check="none", formula="5", range=20)
        ]
        draft = self.human("game.encounter_prepare", self.cmd)
        entry = self.view()["game"]["encounters"]["drafts"][0]["units"][0]
        self.assertEqual(entry["supplement"], {"药剂": 3})
        self.human("game.encounter_confirm", fx.pair(draft))
        self.human("game.mode", dict(mode="combat"))
        self.human("game.next", {})
        self.human("game.next", {})
        cmd = self.command()
        self.human(
            "game.encounter_act", dict(cmd, actor=cmd["target"], target=cmd["actor"])
        )
        self.assertEqual(self.view()["game"]["cards"][0]["core"]["生命值"], 25)
        self.human("game.next", {})
        cmd = self.command()
        self.play(dict(cmd, target=cmd["actor"]))
        self.assertEqual(
            self.view()["game"]["cards"][0]["core"],
            {"生命值": 28, "生命值上限": 40, "药剂": 3},
        )

    def test_reject_conflicting_aliases_before_review(self):
        self.stats({"生命值": 30, "生命上限": 40})
        for extra in (
            {"hp": 25},
            {"Hit Points": 35},
            {"HP_MAX": 60},
            {"生命值上限": 50},
        ):
            self.cmd["units"][0]["supplement"] = extra
            self.rejected(400, self.browser, "game.encounter_prepare", self.cmd)
        self.assertFalse(self.view()["game"]["encounters"].get("drafts", []))

    def test_no_conflicting_new_health_fields_and_custom_mapping(self):
        self.cmd["units"][0]["supplement"] = {"HP": 20, "生命值": 25}
        self.rejected(400, self.browser, "game.encounter_prepare", self.cmd)
        self.stats({"耐久": 20, "耐久上限": 40})
        self.human(
            "game.change",
            dict(
                card=self.pc,
                change=dict(kind="resource_key", resource="hp", key="耐久"),
            ),
        )
        self.cmd["units"][0]["supplement"] = {"HP": 20, "HP_MAX": 40}
        self.human("game.encounter_prepare", self.cmd)
        self.assertNotIn(
            "supplement", self.view()["game"]["encounters"]["drafts"][0]["units"][0]
        )

    def test_old_draft_checked_again_before_rolling(self):
        self.stats({"生命": 15, "先攻": 6})
        self.cmd["units"][0].pop("score")
        self.pl.action(self.room_id, "game.encounter_auto", dict(enabled=False))
        draft = self.human("game.encounter_prepare", self.cmd)
        with self.app.db.transaction(True) as con:
            room = load_room(con, self.room_id)
            room["game"]["encounters"]["drafts"][draft["id"]]["units"][0][
                "supplement"
            ] = {"HP": 42}
            save(con, room)
        self.rejected(400, self.browser, "game.encounter_confirm", fx.pair(draft))
        self.assertFalse(self.view()["game"]["encounters"].get("starting"))
        self.assertFalse(self.view()["game"]["rolls"])

    def test_legacy_local_fields_cannot_shadow_live_health(self):
        self.cmd["units"][1]["core"] = {"生命": 30, "生命上限": 40, "AC": 15}
        self.cmd["units"][0]["actions"] = [
            dict(name="光弹", kind="damage", check="none", formula="5", range=30)
        ]
        draft = self.human("game.encounter_prepare", self.cmd)
        self.human("game.encounter_confirm", fx.pair(draft))
        self.human("game.mode", dict(mode="combat"))
        self.human("game.next", {})
        cmd = self.command()
        with self.app.db.transaction(True) as con:
            room = load_room(con, self.room_id)
            ref = room["game"]["encounters"]["active"]["bindings"][cmd["target"]]
            ref["localCore"] = {"HP": 28, "HP_MAX": 35, "法力": 3}
            save(con, room)
        self.assertEqual(
            self.view()["game"]["encounters"]["active"]["actors"][1]["localCore"],
            {"法力": 3},
        )
        self.play(cmd)
        self.assertEqual(self.view()["game"]["cards"][1]["core"]["生命"], 25)
