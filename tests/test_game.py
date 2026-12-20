import unittest
from unittest.mock import patch

import game


class GameTests(unittest.TestCase):
    def setUp(self):
        self.kp = {"id": "k", "name": "主持", "role": "kp", "permissions": []}
        self.a = {"id": "a", "name": "甲", "role": "pl", "permissions": []}
        self.b = {"id": "b", "name": "乙", "role": "pl", "permissions": []}
        self.assistant = {
            "id": "s",
            "name": "副主持",
            "role": "assistant",
            "permissions": ["combat"],
        }
        self.room = {
            "seats": {s["id"]: s for s in [self.kp, self.a, self.b, self.assistant]},
            "settings": {"teamHP": "fuzzy"},
        }
        self.events = []

    def act(self, seat, op, data=None):
        return game.apply(
            self.room,
            seat,
            "game." + op,
            data or {},
            lambda text, audience=None: self.events.append((text, audience)),
        )

    def card(self, seat, hp=10):
        self.act(seat, "card_create", {"name": seat["name"]})
        for key, value in [("HP", hp), ("HP_MAX", 10), ("侦查", 55)]:
            self.act(
                seat, "change", {"change": {"kind": "core", "key": key, "value": value}}
            )

    def test_hidden_projection_and_explicit_share(self):
        self.card(self.a)
        self.act(
            self.a,
            "change",
            {"change": {"kind": "archive", "key": "秘密", "value": "钥匙在桌下"}},
        )
        view = game.project(self.room, self.b)
        card = view["cards"][0]
        self.assertNotIn("core", card)
        self.assertNotIn("秘密", card["archive"])
        self.assertEqual("健康", card["condition"])
        self.act(self.a, "share", {"key": "秘密", "seats": ["b"]})
        self.assertEqual(
            "钥匙在桌下", game.project(self.room, self.b)["cards"][0]["archive"]["秘密"]
        )
        self.assertNotIn(
            "秘密", game.project(self.room, self.assistant)["cards"][0]["archive"]
        )
        self.assertIn("core", game.project(self.room, self.kp)["cards"][0])

    def test_authoritative_secret_dice_and_initiative(self):
        self.act(
            self.kp,
            "unit",
            {"id": "ambush", "name": "伏兵", "score": 12, "hidden": True},
        )
        self.act(self.kp, "unit", {"id": "hero", "name": "甲", "seat": "a", "score": 5})
        self.act(self.kp, "mode", {"mode": "combat"})
        self.act(self.kp, "next")
        view = game.project(self.room, self.a)
        self.assertIsNone(view["current"])
        self.assertEqual(["hero"], [x["id"] for x in view["initiative"]])
        with patch("game.secrets.randbelow", return_value=5):
            self.act(
                self.a, "roll", {"expression": "2d6+2", "audience": [], "total": 999}
            )
        roll = game.project(self.room, self.a)["rolls"][-1]
        self.assertEqual(14, roll["total"])
        self.assertEqual([], game.project(self.room, self.b)["rolls"])
        self.assertEqual(14, game.project(self.room, self.kp)["rolls"][-1]["total"])
        with self.assertRaises(ValueError):
            self.act(self.kp, "initiative_roll", {"id": "hero", "roll": roll["id"]})
        self.act(self.kp, "initiative_roll", {"id": "ambush", "roll": roll["id"]})
        self.assertEqual(14, game.project(self.room, self.kp)["initiative"][0]["score"])

    def test_settlement_receipt_identifies_target_and_applied_hp(self):
        self.card(self.a, 12)
        self.card(self.b, 9)
        roll = self.act(self.b, "roll", {"expression": "1d4"})
        result = self.act(self.kp, "settle", {"card": "a", "roll": roll["id"]})
        self.assertEqual(
            (result["targetName"], result["card"], result["resource"]),
            ("甲", "a", "HP"),
        )
        self.assertEqual(
            (result["status"], result["before"], result["after"], result["delta"]),
            ("applied", 12, 12 - roll["total"], -roll["total"]),
        )
        self.assertEqual(result["rollId"], roll["id"])
        self.assertEqual(self.room["game"]["cards"]["b"]["core"]["HP"], 9)
        self.room["settings"]["cardApproval"] = True
        pending = self.act(self.b, "settle", {"card": "b", "roll": roll["id"]})
        self.assertEqual(pending["status"], "pending")
        self.assertNotIn("after", pending)
        self.assertEqual(self.room["game"]["cards"]["b"]["core"]["HP"], 9)

    def test_approval_and_damage_ledger(self):
        self.card(self.a)
        self.room["settings"]["cardApproval"] = True
        self.act(
            self.a,
            "change",
            {"change": {"kind": "core", "key": "HP", "action": "delta", "value": -6}},
        )
        self.assertEqual(10, game.project(self.room, self.a)["cards"][0]["core"]["HP"])
        request = game.project(self.room, self.kp)["requests"][-1]
        self.assertEqual([], game.project(self.room, self.b)["requests"])
        with self.assertRaises(PermissionError):
            self.act(self.assistant, "review", {"id": request["id"], "approve": True})
        self.act(self.kp, "review", {"id": request["id"], "approve": True})
        self.assertEqual(4, game.project(self.room, self.a)["cards"][0]["core"]["HP"])
        self.assertIn(
            "单次失血", game.project(self.room, self.a)["ledger"][-1]["action"]
        )
        with self.assertRaises(ValueError):
            self.act(self.kp, "review", {"id": request["id"], "approve": True})

    def test_turns_reactions_and_status_expiry(self):
        self.card(self.a)
        self.act(
            self.a,
            "change",
            {"change": {"kind": "status", "name": "中毒", "rounds": 1}},
        )
        self.act(self.kp, "unit", {"id": "one", "name": "甲", "seat": "a", "score": 10})
        self.act(self.kp, "unit", {"id": "two", "name": "怪物", "score": 5})
        self.act(self.kp, "mode", {"mode": "combat"})
        self.act(self.kp, "next")
        self.act(self.kp, "reaction", {"seat": "b", "reason": "闪避"})
        self.assertEqual("one", game.project(self.room, self.kp)["current"])
        self.act(self.kp, "next")
        self.assertIsNone(game.project(self.room, self.kp)["reaction"])
        self.act(self.kp, "proxy", {"id": "two"})
        self.act(self.kp, "next")
        view = game.project(self.room, self.kp)
        self.assertEqual(2, view["round"])
        self.assertIsNone(view["proxy"])
        self.assertTrue(view["cards"][0]["statuses"][0]["expired"])

    def test_dice_validation_and_coc(self):
        for expr in ("__import__(x)", "1000d6", "1d1", "1d6++1"):
            with self.assertRaises(ValueError):
                self.act(self.a, "roll", {"expression": expr})
        with patch("game.secrets.randbelow", side_effect=[0, 0, 1]):
            self.act(self.a, "roll", {"system": "coc", "bonus": 1, "target": 50})
        roll = game.project(self.room, self.a)["rolls"][-1]
        self.assertEqual(10, roll["total"])
        self.assertEqual("极难成功", roll["result"])

    def test_archive_sync_conflicts_and_review(self):
        self.card(self.a)
        original = game.project(self.room, self.a)["cards"][0]
        version = original["archiveVersion"]
        self.assertEqual(game.archive_hash({}), version)
        self.room["settings"]["cardApproval"] = True
        self.act(self.a, "card_sync", {"base": version, "archive": {"背包": "钥匙"}})
        pending = game.project(self.room, self.a)["requests"][-1]
        self.assertEqual({}, game.project(self.room, self.a)["cards"][0]["archive"])
        self.act(
            self.kp,
            "change",
            {
                "card": "a",
                "change": {"kind": "archive", "key": "背景", "value": "旅人"},
            },
        )
        with self.assertRaisesRegex(ValueError, "角色卡版本冲突"):
            self.act(self.kp, "review", {"id": pending["id"], "approve": True})
        with self.assertRaisesRegex(ValueError, "角色卡版本冲突"):
            self.act(
                self.a, "card_sync", {"base": version, "archive": {"背包": "钥匙"}}
            )
        current = game.project(self.room, self.a)["cards"][0]
        self.act(
            self.a,
            "card_sync",
            {"base": current["archiveVersion"], "archive": {"背包": "钥匙"}},
        )
        pending = game.project(self.room, self.a)["requests"][-1]
        self.act(self.kp, "review", {"id": pending["id"], "approve": True})
        updated = game.project(self.room, self.a)["cards"][0]
        self.assertEqual({"背包": "钥匙"}, updated["archive"])
        self.assertEqual(10, updated["core"]["HP"])
        self.assertEqual(
            game.archive_hash(updated["archive"]), updated["archiveVersion"]
        )

    def test_batch_is_atomic_and_auto_initiative_preserves_hidden_unit(self):
        with self.assertRaises(ValueError):
            self.act(
                self.kp,
                "unit_batch",
                {
                    "units": [
                        {"name": "有效", "score": 2},
                        {"name": "无效", "score": "bad"},
                    ]
                },
            )
        self.assertEqual([], game.project(self.room, self.kp)["initiative"])
        self.act(
            self.kp,
            "unit_batch",
            {
                "units": [
                    {"id": "one", "name": "明卫", "score": 0},
                    {"id": "two", "name": "伏兵", "score": 0, "hidden": True},
                ]
            },
        )
        with patch("game.secrets.randbelow", return_value=9):
            self.act(
                self.kp,
                "initiative_auto",
                {"ids": ["one", "two"], "expression": "1d20"},
            )
        public = game.project(self.room, self.a)
        self.assertEqual(["明卫"], [u["name"] for u in public["initiative"]])
        self.assertEqual(1, len(public["rolls"]))
        self.assertEqual(10, public["initiative"][0]["score"])

    def test_single_line_st_and_inventory_changes(self):
        self.act(self.a, "card_create", {"name": "调查员"})
        self.act(self.a, "st", {"text": ".st 力量60敏捷50 HP12 SAN55"})
        core = game.project(self.room, self.a)["cards"][0]["core"]
        self.assertEqual({"力量": 60, "敏捷": 50, "HP": 12, "SAN": 55}, core)
        with self.assertRaises(ValueError):
            self.act(self.a, "st", {"text": ".st 力量80 错误!"})
        self.assertEqual(
            60, game.project(self.room, self.a)["cards"][0]["core"]["力量"]
        )
        self.act(
            self.a,
            "change",
            {"change": {"kind": "item", "action": "add", "item": "治疗药水"}},
        )
        self.act(
            self.a,
            "change",
            {"change": {"kind": "item", "action": "add", "item": "治疗药水"}},
        )
        self.act(
            self.a,
            "change",
            {"change": {"kind": "item", "action": "remove", "item": "治疗药水"}},
        )
        view = game.project(self.room, self.a)
        self.assertEqual("治疗药水", view["cards"][0]["archive"]["背包"])
        self.assertIn("消耗/移除物品：治疗药水", view["ledger"][-1]["action"])
        self.assertEqual([], game.project(self.room, self.b)["ledger"])

    def test_secret_npc_card_roll_and_kp_only(self):
        self.act(
            self.kp,
            "card_create",
            {"id": "npc-card", "seat": None, "name": "秘密敌人", "npc": True},
        )
        self.assertEqual([], game.project(self.room, self.a)["cards"])
        self.act(
            self.kp,
            "unit",
            {
                "id": "ambush",
                "card": "npc-card",
                "name": "秘密敌人",
                "score": 15,
                "hidden": True,
            },
        )
        self.act(self.kp, "card_visibility", {"card": "npc-card", "public": True})
        self.assertEqual([], game.project(self.room, self.a)["cards"])
        with self.assertRaises(ValueError):
            self.act(self.kp, "roll", {"card": "npc-card", "expression": "1d6"})
        self.act(
            self.kp,
            "roll",
            {"card": "npc-card", "expression": "1d6", "visibility": "kp_only"},
        )
        self.assertEqual([], game.project(self.room, self.a)["rolls"])
        self.assertEqual([], game.project(self.room, self.assistant)["rolls"])
        self.assertEqual(1, len(game.project(self.room, self.kp)["rolls"]))
        self.act(self.kp, "unit", {"id": "ambush", "name": "秘密敌人", "hidden": False})
        self.assertEqual(
            "秘密敌人", game.project(self.room, self.a)["cards"][0]["name"]
        )
        self.assertNotIn("core", game.project(self.room, self.a)["cards"][0])

    def test_end_turn_and_dnd_advantage(self):
        self.act(
            self.kp,
            "unit",
            {"id": "npc", "name": "守卫", "score": 10, "controller": "s"},
        )
        self.act(self.kp, "mode", {"mode": "combat"})
        self.act(self.kp, "next")
        self.act(self.assistant, "proxy", {"id": "npc"})
        self.act(self.assistant, "end_turn")
        view = game.project(self.room, self.kp)
        self.assertTrue(view["ended"])
        self.assertIsNone(view["proxy"])
        with self.assertRaises(ValueError):
            self.act(self.assistant, "proxy", {"id": "npc"})
        with patch("game.secrets.randbelow", side_effect=[2, 17]):
            self.act(
                self.a,
                "roll",
                {
                    "system": "dnd",
                    "advantage": "advantage",
                    "modifier": 3,
                    "target": 20,
                },
            )
        roll = game.project(self.room, self.a)["rolls"][-1]
        self.assertEqual(21, roll["total"])
        self.assertEqual("成功", roll["result"])
        self.assertEqual([3, 18], roll["detail"][0]["values"])

    def test_tie_order_and_selected_dark_roll_recipient(self):
        self.act(
            self.kp,
            "unit_batch",
            {
                "units": [
                    {"id": "a-unit", "name": "甲", "score": 10},
                    {"id": "b-unit", "name": "乙", "score": 10},
                ]
            },
        )
        self.act(self.kp, "order", {"ids": ["b-unit", "a-unit"]})
        self.act(self.kp, "unit", {"id": "a-unit", "name": "甲", "score": 10})
        self.assertEqual(
            ["b-unit", "a-unit"],
            [x["id"] for x in game.project(self.room, self.kp)["initiative"]],
        )
        self.act(
            self.a,
            "roll",
            {"expression": "1d6", "visibility": "self_gm", "audience": ["b"]},
        )
        self.assertEqual(1, len(game.project(self.room, self.a)["rolls"]))
        self.assertEqual(1, len(game.project(self.room, self.b)["rolls"]))
        self.assertEqual(1, len(game.project(self.room, self.kp)["rolls"]))
        with self.assertRaises(PermissionError):
            self.act(self.a, "roll", {"expression": "1d6", "visibility": "kp_only"})

    def test_revoked_permissions_remove_rolls_without_granting_new_recipients(self):
        self.card(self.assistant)
        self.act(self.a, "roll", {"expression": "1d6", "visibility": "self_gm"})
        roll = game.project(self.room, self.a)["rolls"][-1]
        event_audience = self.events[-1][1]
        self.assertEqual({"direct": ["a"], "permission": "combat"}, event_audience.acl)
        self.assertEqual(1, len(game.project(self.room, self.assistant)["rolls"]))
        self.assistant["permissions"] = []
        self.assertEqual([], game.project(self.room, self.assistant)["rolls"])
        with self.assertRaises(ValueError):
            self.act(self.assistant, "settle", {"roll": roll["id"]})
        self.b.update(role="assistant", permissions=["combat"])
        self.assertEqual([], game.project(self.room, self.b)["rolls"])
        self.assertEqual(1, len(game.project(self.room, self.a)["rolls"]))

    def test_explicit_recipient_retains_access_after_revocation(self):
        self.act(
            self.a,
            "roll",
            {"expression": "1d6", "visibility": "self_gm", "audience": ["s"]},
        )
        self.assertIn("s", self.events[-1][1].acl["direct"])
        self.assistant["permissions"] = []
        self.assertEqual(1, len(game.project(self.room, self.assistant)["rolls"]))

    def test_host_roller_loses_role_only_access_when_demoted(self):
        self.act(self.assistant, "roll", {"expression": "1d6", "visibility": "self_gm"})
        self.assertNotIn("s", self.events[-1][1].acl["direct"])
        self.assistant["permissions"] = []
        self.assertEqual([], game.project(self.room, self.assistant)["rolls"])

    def test_secret_macros_are_not_projected_or_executable(self):
        self.act(
            self.kp,
            "macro",
            {"name": "埋伏伤害", "expression": "2d6", "visibility": "gm"},
        )
        self.act(
            self.kp,
            "macro",
            {"name": "通用伤害", "expression": "1d6", "visibility": "public"},
        )
        self.assertEqual({"通用伤害": "1d6"}, game.project(self.room, self.a)["macros"])
        self.assertIn("埋伏伤害", game.project(self.room, self.assistant)["macros"])
        with self.assertRaises(ValueError):
            self.act(self.a, "roll", {"expression": "埋伏伤害"})
        with self.assertRaises(ValueError):
            self.act(self.kp, "roll", {"expression": "埋伏伤害"})
        self.act(self.kp, "roll", {"expression": "埋伏伤害", "visibility": "self_gm"})
        self.assertEqual([], game.project(self.room, self.a)["rolls"])
        self.assistant["permissions"] = []
        self.assertNotIn("埋伏伤害", game.project(self.room, self.assistant)["macros"])
        with self.assertRaises(ValueError):
            self.act(self.assistant, "roll", {"expression": "埋伏伤害"})
        self.act(self.a, "roll", {"expression": "通用伤害"})

    def test_spawn_structured_and_legacy_templates_independently(self):
        self.room["modules"] = {
            "m": {
                "id": "m",
                "kind": "monster",
                "name": "守卫",
                "text": "战术仅主持可见",
                "core": {"HP": 12, "HP_MAX": 16},
                "archive": {"秘密": "听命于叛徒"},
                "appearance": "带锈锁甲",
                "statuses": [{"name": "中毒", "rounds": 2, "public": True}],
            },
            "legacy": {"id": "legacy", "kind": "npc", "name": "旅人", "text": "旧线索"},
        }
        self.assistant["permissions"] = ["modules", "cards"]
        with self.assertRaises(PermissionError):
            self.act(self.a, "spawn_template", {"template": "m"})
        with self.assertRaises(PermissionError):
            self.act(
                self.assistant, "spawn_template", {"template": "m", "initiative": True}
            )
        with self.assertRaises(ValueError):
            self.act(
                self.kp,
                "spawn_template",
                {"template": "m", "initiative": True, "score": "bad"},
            )
        self.assertEqual([], game.project(self.room, self.kp)["cards"])
        first = self.act(
            self.kp, "spawn_template", {"template": "m", "initiative": True}
        )
        second = self.act(
            self.assistant, "spawn_template", {"template": "m", "name": "另一守卫"}
        )
        legacy = self.act(self.kp, "spawn_template", {"template": "legacy"})
        self.assertNotEqual(first["card"], second["card"])
        self.assertIsNone(second["unit"])
        self.assertEqual(first["unit"], first["card"])
        self.act(
            self.kp,
            "change",
            {
                "card": first["card"],
                "change": {"kind": "core", "key": "HP", "value": 3},
            },
        )
        host = game.project(self.room, self.kp)
        self.assertEqual([3, 12], [c["core"]["HP"] for c in host["cards"][:2]])
        self.assertEqual("旧线索", host["cards"][-1]["archive"]["模板备注"])
        self.assertEqual(legacy["card"], host["cards"][-1]["id"])
        self.assertTrue(host["initiative"][0]["hidden"])
        peer = game.project(self.room, self.b)
        self.assertEqual([], peer["initiative"])
        self.assertEqual([], peer["cards"])
        self.act(self.kp, "unit", {"id": first["unit"], "hidden": False})
        visible = game.project(self.room, self.b)["cards"][0]
        self.assertEqual("带锈锁甲", visible["appearance"])
        self.assertEqual([{"name": "中毒"}], visible["statuses"])
        self.assertEqual({}, visible["archive"])
        self.assertNotIn("core", visible)

    def test_public_appearance_is_explicit_and_stealth_conditions_remain_private(self):
        self.card(self.a)
        for change in (
            {"kind": "archive", "key": "外貌", "value": "真实形态"},
            {"kind": "appearance", "value": "戴帽子"},
            {"kind": "status", "name": "眩晕", "rounds": 3, "public": True},
            {"kind": "status", "name": "ＩＮＶＩＳＩＢＬＥ", "rounds": 2},
            {"kind": "status", "name": "私密疾病", "rounds": 1},
        ):
            self.act(self.a, "change", {"change": change})
        for label in ("隐身", "IN-VISIBLE", "伏兵", "隱匿"):
            with self.assertRaises(ValueError):
                self.act(
                    self.a,
                    "change",
                    {
                        "change": {
                            "kind": "status",
                            "name": label,
                            "public": True,
                        }
                    },
                )
        peer = game.project(self.room, self.b)["cards"][0]
        self.assertEqual("戴帽子", peer["appearance"])
        self.assertEqual([{"name": "眩晕"}], peer["statuses"])
        self.assertEqual({}, peer["archive"])
        self.assertEqual(
            3, len(game.project(self.room, self.a)["cards"][0]["statuses"])
        )
        self.act(self.a, "change", {"change": {"kind": "appearance", "value": ""}})
        self.assertEqual("", game.project(self.room, self.b)["cards"][0]["appearance"])

    def test_structured_import_is_atomic_and_revokes_changed_section_shares(self):
        self.card(self.a)
        self.act(
            self.a,
            "change",
            {"change": {"kind": "archive", "key": "背包", "value": "钥匙"}},
        )
        self.act(self.a, "share", {"key": "背包", "seats": ["b"]})
        self.room["settings"]["cardApproval"] = True
        source = (
            "调查员甲\n.st 力量60敏捷50 SAN55\nHP：7/12\n"
            "技能：侦查 70%\n图书馆：45\n"
            "【物品】\n药水：2\n火把\nSpells: 驱散雾气\n"
            "【背景】\n归乡的旅人\n秘密：债务\n债主：2"
        )
        self.act(self.a, "import", {"text": source})
        view = game.project(self.room, self.a)
        self.assertEqual(1, len(view["requests"]))
        self.assertEqual(10, view["cards"][0]["core"]["HP"])
        self.assertEqual({"背包": "钥匙"}, view["cards"][0]["archive"])
        self.act(self.kp, "review", {"id": view["requests"][0]["id"], "approve": True})
        card = game.project(self.room, self.a)["cards"][0]
        self.assertEqual(
            {
                "HP": 7,
                "HP_MAX": 12,
                "侦查": 70,
                "图书馆": 45,
                "力量": 60,
                "敏捷": 50,
                "SAN": 55,
            },
            card["core"],
        )
        self.assertEqual(
            {
                "背包": "钥匙\n药水：2\n火把",
                "背景": "归乡的旅人",
                "秘密": "债务\n债主：2",
                "导入档案": "调查员甲",
                "法术": "驱散雾气",
            },
            card["archive"],
        )
        self.assertEqual({}, game.project(self.room, self.b)["cards"][0]["archive"])
        self.act(
            self.kp,
            "change",
            {
                "card": "a",
                "change": {"kind": "item", "action": "remove", "item": "药水"},
            },
        )
        self.assertEqual(
            "钥匙\n药水：1\n火把",
            game.project(self.room, self.a)["cards"][0]["archive"]["背包"],
        )
        # Incoming duplicate numeric labels remain in the private fallback.
        self.act(self.kp, "import", {"card": "a", "text": "HP: 6\nHP: 99"})
        card = game.project(self.room, self.a)["cards"][0]
        self.assertEqual(6, card["core"]["HP"])
        self.assertIn("HP: 99", card["archive"]["导入档案"])

    def test_resource_defaults_and_private_detailed_ledger(self):
        self.card(self.a)
        self.act(self.a, "st", {"text": ".st 银弹3"})
        self.act(
            self.a,
            "change",
            {"change": {"kind": "resource_key", "resource": "ammo", "key": "银弹"}},
        )
        self.act(
            self.a,
            "change",
            {"change": {"kind": "archive", "key": "秘密", "value": "不能泄露"}},
        )
        owner = game.project(self.room, self.a)
        self.assertEqual(
            {
                "hp": "HP",
                "ammo": "银弹",
                "san": None,
                "mp": None,
                "luck": None,
                "slots": None,
            },
            owner["cards"][0]["resources"],
        )
        self.assertEqual("不能泄露", owner["ledger"][-1]["detail"]["value"])
        self.assistant["permissions"] = ["ledger"]
        assistant = game.project(self.room, self.assistant)
        self.assertEqual("修改档案", assistant["ledger"][-1]["action"])
        self.assertNotIn("detail", assistant["ledger"][-1])
        self.assertNotIn("resources", assistant["cards"][0])
        self.assertEqual([], game.project(self.room, self.b)["ledger"])
        self.assistant["permissions"] = []
        self.assertEqual([], game.project(self.room, self.assistant)["ledger"])

    def test_normal_dnd_check_applies_manual_modifier_and_room_dc(self):
        self.room["settings"]["dndDC"] = 15
        with patch("game.secrets.randbelow", return_value=9):
            for modifier, expected in [(5, "成功"), (-2, "失败")]:
                with self.subTest(modifier=modifier):
                    receipt = self.act(
                        self.a, "roll",
                        {"system": "dnd", "expression": "1d20", "modifier": modifier, "advantage": "normal"},
                    )
                    self.assertEqual((receipt["total"], receipt["result"]), (10 + modifier, expected))
        with patch("game.secrets.randbelow", return_value=9):
            for raw_mod in ("", "  ", None):
                with self.subTest(raw_mod=raw_mod):
                    receipt = self.act(
                        self.a,
                        "roll",
                        {"system": "dnd", "expression": "1d20", "modifier": raw_mod, "advantage": "normal"},
                    )
                    self.assertEqual((receipt["total"], receipt["result"]), (10, "失败"))
            with self.assertRaises(ValueError):
                self.act(
                    self.a,
                    "roll",
                    {"system": "dnd", "expression": "1d20", "modifier": "bad", "advantage": "normal"},
                )
        # Non-d20 expressions still evaluate their own dice and apply any explicit modifier.
        with patch("game.secrets.randbelow", return_value=1):
            damage = self.act(self.a, "roll", {"system": "dnd", "expression": "2d6+3", "modifier": 5})
        self.assertEqual((damage["expression"], damage["total"]), ("2d6+3+5", 12))

    def test_compound_initiative_rolls_only_the_leading_d20_twice(self):
        self.room["settings"]["dndDC"] = 30
        self.card(self.a)
        self.act(self.a, "st", {"text": ".st 先攻12"})
        self.act(self.kp, "unit", {"name": "护卫", "score": 22})
        self.act(self.kp, "collect", {"enabled": True})
        with patch("game.secrets.randbelow", side_effect=[4, 13, 6]) as rng:
            result = self.act(self.a, "roll", {
                "system": "dnd", "attribute": "先攻", "advantage": "advantage",
                "modifier": "1d8+1", "initiative": True,
            })
            self.assertEqual([args.args[0] for args in rng.call_args_list], [20, 20, 8])
            with self.assertRaisesRegex(ValueError, "重复"):
                self.act(self.a, "roll", {"initiative": True})
        self.assertEqual((result["total"], result["result"]), (34, None))
        self.assertIn("5/14→14+13+1d8(7)", self.events[-1][0])
        view = game.project(self.room, self.a)
        self.assertEqual(view["rolls"][-1]["detail"][1], {"dice": "1d8", "sign": 1, "values": [7]})
        self.assertEqual([u["score"] for u in view["initiative"]], [34, 22])
        self.assertEqual(view["initiative"][0]["seat"], "a")

    def test_manual_d20_inline_advantage_and_signed_dice(self):
        for expr, mode, values, total in (
            ("1d20优势+12+1", "normal", [2, 13], 26),
            ("优势 D20 ＋12 ＋1d8", "advantage", [13, 2, 8], 33),
            ("1d20+12+1d8", "advantage", [2, 13, 8], 33),
            ("1d20劣势+12-1d4", "normal", [13, 2, 4], 10),
            ("1d20+12+1d8", "normal", [13, 8], 33),
        ):
            with self.subTest(expr=expr), patch("game.secrets.randbelow", side_effect=[n-1 for n in values]):
                result = self.act(self.a, "roll", {
                    "system": "dnd", "initiative": True, "expression": expr, "advantage": mode,
                })
                self.assertEqual(result["total"], total)
                self.assertIsNone(result["result"])
        self.assertFalse(game.project(self.room, self.a)["initiative"])

    def test_d20_rejects_conflicts_and_excess_dice_before_random_draw(self):
        with patch("game.secrets.randbelow") as rng:
            for expr, extra in (
                ("d20劣势+12", 0), ("优势d20优势", 0), ("d20+99d8", 0),
                ("1d20", "1d8++2"), ("1d20", "1d10001"), ("1d20", "1d8*2"),
                ("1d20+999999", 2), ("d20", "+1"*20), ("1d20", "1d8"*50),
            ):
                with self.subTest(expr=expr, extra=extra), self.assertRaises(ValueError):
                    self.act(self.a, "roll", {"system": "dnd", "expression": expr,
                                             "modifier": extra, "advantage": "advantage"})
            rng.assert_not_called()

    def test_initiative_collection_cannot_borrow_another_card(self):
        self.card(self.a)
        self.act(self.a, "st", {"text": ".st 先攻4"})
        self.act(self.kp, "card_create", {"npc": True, "name": "护卫", "id": "guard"})
        self.act(self.kp, "collect", {"enabled": True})
        base = {"system": "dnd", "initiative": True}
        with patch("game.secrets.randbelow") as dice:
            for binding in ({"card": "a", "attribute": "先攻"}, {"card": "a"}, {"card": "guard"}):
                with self.assertRaisesRegex(ValueError, "本人角色卡"):
                    self.act(self.kp, "roll", {**base, **binding})
            dice.assert_not_called()
        self.assertFalse(self.room["game"]["initiative"])
        self.assertFalse(self.room["game"]["collectedSeats"])
        with patch("game.secrets.randbelow", return_value=2):
            self.act(self.a, "roll", {**base, "card": "a", "attribute": "先攻"})
            self.act(self.kp, "roll", base)
        self.assertEqual([("a", 7), ("k", 3)], [
            (unit["seat"], unit["score"]) for unit in self.room["game"]["initiative"]
        ])

    def test_dnd_card_checks_only_convert_ability_scores(self):
        self.card(self.a)
        self.room["settings"]["dndDC"] = 10
        for key, value, die, expected in (
            ("察觉", 5, 5, 5), ("察觉", 3, 7, 3), ("隐匿", -2, 12, -2),
            ("洞悉", 0, 10, 0), ("感知豁免", 10, 1, 10), ("先攻", 12, 1, 12),
            ("法术攻击", 8, 2, 8), ("Perception", 3, 7, 3), ("感知", 12, 9, 1),
            ("wis", 9, 11, -1), ("Wisdom", 16, 7, 3), ("力量", 3, 14, -4),
        ):
            with self.subTest(key=key, value=value), patch("game.secrets.randbelow", return_value=die - 1):
                self.act(self.a, "change", {"change": {"kind": "core", "key": key, "value": value}})
                receipt = self.act(self.a, "roll", {"system": "dnd", "attribute": key})
                self.assertEqual((die + expected, "成功"), (receipt["total"], receipt["result"]))
                self.assertEqual(expected, game.project(self.room, self.a)["rolls"][-1]["detail"][0]["modifier"])
        with patch("game.secrets.randbelow", side_effect=[13, 6]):
            result = self.act(self.a, "roll", {
                "system": "dnd", "attribute": "察觉", "advantage": "disadvantage", "modifier": -1,
            })
            self.assertEqual((9, "失败"), (result["total"], result["result"]))
        with patch("game.secrets.randbelow", return_value=6):
            for key, mode, total in (("感知", "modifier", 19), ("察觉", "score", 3)):
                result = self.act(self.a, "roll", {"system": "dnd", "attribute": key, "attributeMode": mode})
                self.assertEqual(total, result["total"])

    def test_dnd_card_check_uses_authoritative_modifier_and_returns_visible_receipt(
        self,
    ):
        self.card(self.a)
        self.act(self.a, "st", {"text": ".st STR16 Athletics4"})
        self.room["settings"]["dndDC"] = 15
        with patch("game.secrets.randbelow", return_value=10):
            base = self.act(
                self.a,
                "roll",
                {
                    "system": "dnd",
                    "attribute": "STR",
                    "expression": "999",
                },
            )
        self.assertEqual(
            (14, "失败", "1d20"), (base["total"], base["result"], base["expression"])
        )
        roll = game.project(self.room, self.a)["rolls"][-1]
        self.assertEqual(base["id"], roll["id"])
        self.assertEqual(15, roll["target"])
        self.assertEqual(3, roll["detail"][0]["modifier"])
        with patch("game.secrets.randbelow", return_value=10):
            stacked = self.act(
                self.a,
                "roll",
                {
                    "system": "dnd",
                    "attribute": "STR",
                    "modifier": 2,
                },
            )
        self.assertEqual(
            (16, "成功", "1d20"),
            (stacked["total"], stacked["result"], stacked["expression"]),
        )
        self.assertEqual(
            5, game.project(self.room, self.a)["rolls"][-1]["detail"][0]["modifier"]
        )
        with patch("game.secrets.randbelow", side_effect=[8, 15]):
            skill = self.act(
                self.a,
                "roll",
                {
                    "system": "dnd",
                    "attribute": "Athletics",
                    "attributeMode": "modifier",
                    "target": 20,
                    "advantage": "advantage",
                    "visibility": "self_gm",
                },
            )
        self.assertEqual((20, "成功"), (skill["total"], skill["result"]))
        self.assertEqual(2, len(game.project(self.room, self.b)["rolls"]))
        with patch("game.secrets.randbelow", side_effect=[4, 3]):
            coc = self.act(
                self.a, "roll", {"system": "coc", "attribute": "侦查", "target": 1}
            )
        self.assertEqual((34, "成功"), (coc["total"], coc["result"]))


if __name__ == "__main__":
    unittest.main()
