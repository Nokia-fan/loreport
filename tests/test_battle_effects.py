"""Offline checks for encounter clocks, casts and linked web restraints."""

import json
import unittest

import battle_effects as effects


class BattleEffectsTests(unittest.TestCase):
    def setUp(self):
        self.active = {"id": "fight"}
        self.room = {"game": {"encounters": {"active": self.active}}}

    def cast(self, kind, *, name=None, source="s", targets=("t",), rounds=2, **extra):
        action = dict(name=name or kind, effect=dict(type=kind, rounds=rounds, **extra))
        effects.apply_effect(self.room, action, source, targets)

    def web(self, source="s", **extra):
        action = dict(
            name="蛛网", effect=dict(type="web", rounds=3, concentration=True, **extra)
        )
        effects.apply_effect(self.room, action, source, [], cells=["A1", "A2"])
        zone = self.active["zones"][-1]
        action["effect"]["type"] = "restrained"
        action["_zone"] = zone["id"]
        effects.apply_effect(self.room, action, source, ["t"])
        self.assertEqual(zone["action"]["effect"]["type"], "web")
        self.assertNotIn("_zone", zone["action"])
        return zone, action

    def mods(self, target="t"):
        return effects.modifiers(self.room, target)

    def test_empty_reads_do_not_change_old_rooms(self):
        room = {"game": {}}
        self.assertFalse(any(effects.modifiers(room, "s").values()))
        effects.tick(room, round_changed=True)
        effects.damage(room, ["s"])
        effects.clear_actor(room, "s")
        self.assertEqual(room, {"game": {}})

    def test_modifiers_cover_and_control(self):
        for kind, value in (
            ("attack", -3),
            ("ac", 1),
            ("save", -2),
            ("coc", 1),
            ("cover", 2),
        ):
            self.cast(kind, value=value)
        self.cast("cover", name="墙", value=5)
        self.cast("restrained")
        self.assertEqual(
            self.mods(),
            dict(
                attack=-3,
                ac=6,
                save=-2,
                dexSave=5,
                coc=1,
                attackAdv=False,
                attackDis=True,
                againstAdv=True,
                dexDis=True,
                stasis=False,
                immobile=True,
            ),
        )
        self.assertFalse(any(self.mods("s").values()))
        self.cast("stasis", targets=["s"])
        self.assertTrue(self.mods("s")["immobile"])
        self.assertTrue(self.mods("s")["stasis"])
        self.assertFalse(self.mods("s")["attackDis"])

    def test_same_name_refresh_and_strongest_active_copy(self):
        self.cast("attack", value=1, targets=["t", "t"])
        self.cast("attack", value=2)
        self.assertEqual(len(self.active["effects"]), 1)
        self.cast("attack", value=4, rounds=1, source="other")
        self.cast("attack", name="虚弱", value=-1)
        self.assertEqual(self.mods()["attack"], 3)
        effects.tick(self.room, round_changed=True)
        self.assertEqual(self.mods()["attack"], 1)
        effects.tick(self.room, round_changed=True)
        self.assertEqual(self.mods()["attack"], 0)

    def test_source_end_skips_current_turn_and_survives_round_change(self):
        self.cast("stasis", until="sourceEnd", rounds=1)
        effects.tick(self.room, ended_card="s")
        effects.tick(self.room, ended_card="t", round_changed=True)
        self.room = json.loads(json.dumps(self.room))
        self.assertTrue(self.mods()["stasis"])
        effects.tick(self.room, ended_card="s")
        self.assertFalse(self.mods()["stasis"])

    def test_source_end_when_cast_turn_was_skipped(self):
        self.cast("immobile", until="sourceEnd")
        effects.tick(self.room, round_changed=True)
        self.assertTrue(self.mods()["immobile"])
        effects.tick(self.room, ended_card="s")
        self.assertFalse(self.mods()["immobile"])

    def test_damage_breaks_only_marked_targets(self):
        self.cast("stasis", targets=["t", "u"], breakOnDamage=True, concentration=True)
        self.cast("immobile")
        effects.damage(self.room, ["s", "t"])
        self.assertFalse(self.mods()["stasis"])
        self.assertTrue(self.mods()["immobile"])
        self.assertTrue(self.mods("u")["stasis"])

    def test_web_expires_by_parent_clock_even_for_late_entry(self):
        zone, action = self.web()
        effects.tick(self.room, round_changed=True)
        effects.apply_effect(self.room, action, "s", ["u"])
        self.assertEqual([e["rounds"] for e in self.active["effects"]], [2, 2])
        effects.tick(self.room, round_changed=True)
        effects.tick(self.room, round_changed=True)
        self.assertEqual(self.active["zones"], [])
        self.assertEqual(self.active["effects"], [])
        with self.assertRaises(ValueError):
            effects.apply_effect(self.room, action, "s", ["u"])

    def test_remove_one_overlapping_web_then_release_restraint(self):
        first, _ = self.web()
        second, _ = self.web("other")
        effects.remove(self.room, first["id"])
        self.assertTrue(self.mods()["immobile"])
        with self.assertRaises(ValueError):
            effects.remove(self.room, first["id"])
        effects.remove(self.room, self.active["effects"][0]["id"])
        self.assertFalse(self.mods()["immobile"])
        self.assertEqual(self.active["zones"], [second])

    def test_concentration_is_per_source_and_per_cast(self):
        self.cast("save", value=1, concentration=True, targets=["t", "u"])
        self.assertEqual(self.mods("u")["save"], 1)
        self.assertEqual(self.mods()["save"], 1)
        self.web()
        self.assertEqual(self.mods("u")["save"], 0)
        self.cast("attack", source="other", concentration=True, value=1)
        self.assertTrue(self.mods()["immobile"])
        self.cast("ac", concentration=True, value=1, targets=[])
        self.assertFalse(self.mods()["immobile"])
        self.assertEqual(self.mods()["attack"], 1)

    def test_leave_removes_source_and_target_links(self):
        self.web()
        self.cast("immobile", source="t", targets=["u"])
        self.cast("save", source="u", value=1, targets=["t", "s"])
        effects.clear_actor(self.room, "t")
        self.assertFalse(any(self.mods().values()))
        self.assertFalse(self.mods("u")["immobile"])
        self.assertEqual(self.mods("s")["save"], 1)
        self.assertEqual(len(self.active["zones"]), 1)
        effects.clear_actor(self.room, "s")
        self.assertFalse(self.active["zones"])
        self.assertFalse(self.active["effects"])
