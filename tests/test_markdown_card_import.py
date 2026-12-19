import unittest

import character_library
import game


class MarkdownImportTests(unittest.TestCase):
    def parse(self, text):
        change = game.parse_import(text)
        preview = character_library.parse_source({"text": text, "baseCore": {"AC": 9}})
        self.assertEqual(change["core"], preview["core"])
        self.assertEqual(change["archive"], preview["archive"])
        self.assertEqual(preview["mergedCore"], {"AC": 9, **change["core"]})
        self.assertEqual(preview["archive"]["导入档案"], text.strip())
        return change["core"]

    def test_vertical_stats_and_saves(self):
        core = self.parse("""项目 | 数值 | 说明
--- | :---: | ---
生命值 | **12 / 26** | 3d8
护甲等级 | 14 | 持盾时 16
先攻 | +2 | 优势
移动速度 | 25 尺 / 飞行 60 尺 | —
熟练加值 | +2 | —
施法属性 | 智力 | 法术攻击 +6 / DC 14
感官 | 黑暗视觉 | 被动察觉 12

|属性|基础|最终值|调整值|豁免|法术豁免|
|---|---|---|---|---|---|
|敏捷 DEX|11|**14**|+2|+4|+8|
|力量 STR|9|9|−1|−1|+3|
""")
        self.assertEqual(
            core,
            {
                "HP": 12,
                "HP_MAX": 26,
                "AC": 14,
                "先攻": 2,
                "速度": 25,
                "熟练加值": 2,
                "法术攻击": 6,
                "法术豁免DC": 14,
                "被动察觉": 12,
                "DEX": 14,
                "敏捷豁免": 4,
                "STR": 9,
                "力量豁免": -1,
            },
        )

    def test_horizontal_final_scores_and_conditional_effects(self):
        core = self.parse("""|HP|AC|先攻|步行|法术攻击 / 豁免 DC|
|---|---|---|---|---|
|0/28|**13**，施法后 18|−1，战斗时有优势|35 尺|+5 / DC 13|

属性|力量|敏捷|体质|智力|感知|魅力
---|---|---|---|---|---|---
基础|10|8|10|10|10|10
种族|+2|—|—|—|—|—
最终（合计）|12|8|10|10|10|10
调整值|+1|-1|0|0|0|0
豁免|+3|−1|0|+0|+2|0

- **熟练加值 +2**。施法时 AC +5。
HP: 999
""")
        self.assertEqual(
            [core[key] for key in "STR DEX CON INT WIS CHA".split()],
            [12, 8, 10, 10, 10, 10],
        )
        self.assertEqual(
            [
                core[key]
                for key in "HP HP_MAX AC 先攻 速度 熟练加值 法术攻击 法术豁免DC 敏捷豁免".split()
            ],
            [0, 28, 13, -1, 35, 2, 5, 13, -1],
        )

    def test_resources_keep_separate_counts(self):
        self.assertEqual(
            self.parse("""|资源|剩余次数|恢复|
|---|---|---|
|一环 / 二环|□■□ / □□|长休|
|闪避 / 反击|☐ / ☑|短休|
|生命骰 3d6|□□□|长休|
|甲 / 乙|□|不明确|

资源|可用次数|消耗记录
---|---|---
灵力（共用 / 共享）|4|□ □ □ ■
治疗池|15 HP|4 / 15
"""),
            {
                "一环法术位": 2,
                "二环法术位": 2,
                "闪避": 1,
                "反击": 0,
                "生命骰": 3,
                "灵力": 3,
                "治疗池": 4,
            },
        )

    def test_private_notes_fences_and_modifiers(self):
        change = game.parse_import("""~~~
HP: 55
~~~
|属性|调整值|修正|
|---|---|---|
|敏捷|+2|+3|

|项目|数值|
|---|---|
|AC（临时）|20|
|力量|+2|
|HP|3d6|
|速度|9999999|

## 秘密
|HP|AC|
|---|---|
|23|12|""")
        self.assertEqual(change["core"], {})
        self.assertIn("|23|12|", change["archive"]["秘密"])

    def test_temporary_resource_changes_are_not_totals(self):
        core = self.parse("""项目|数值
---|---
HP|+5 (临时增益)
MP|+3
力量|1 / 2
生命值|5 (临时)
Hit points|17/20
""")
        self.assertEqual(core, {"HP": 17, "HP_MAX": 20})

    def test_long_fences_preserve_embedded_examples(self):
        for marker in ("~", "`"):
            with self.subTest(marker=marker):
                prefix = "|项目|数值|\n|---|---|\n|AC|14|\n"
                example = (
                    f"{marker * 4}markdown | 示例\n{marker * 3}\nHP: 55\n"
                    f"{marker * 4}not-a-close\n.st STR20\n"
                    "|项目|数值|\n|---|---|\n|敏捷|16|\n"
                    f"{marker * 5}   "
                )
                text = prefix + example + "\nHP: 8/12"
                for parsed in (game.parse_import(text), character_library.parse_source({"text": text})):
                    self.assertEqual(parsed["core"], {"AC": 14, "HP": 8, "HP_MAX": 12})
                    self.assertEqual(parsed["archive"]["导入档案"], (prefix + example).strip())
                self.assertEqual(game.parse_import(marker * 4 + "\n~~~\nHP: 55")["core"], {})

    def test_limits(self):
        text = "资源|次数\n---|---\n" + "\n".join(f"能力{i}|1" for i in range(220))
        self.assertEqual(len(game.parse_import(text)["core"]), 200)
        with self.assertRaises(ValueError):
            character_library.parse_source({"text": text + " " * 30000})
