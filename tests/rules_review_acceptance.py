"""Exercise real table rolls and the projected HP gauge."""

import unittest
from unittest.mock import patch
from uuid import uuid4

from playwright.sync_api import expect, sync_playwright

from browser_acceptance import launch_browser, local_server, register


class RulesReview(unittest.TestCase):
    def test_players_roll_signed_card_values_and_initiative(self):
        with local_server() as base, sync_playwright() as playwright:
            browser = launch_browser(playwright)
            try:
                host, player = browser.new_page(), browser.new_page(viewport={"width": 1440, "height": 950})
                player.set_default_timeout(7000)
                register(host, base, "测试主持")
                register(player, base, "测试玩家")
                rid = host.request.post(base + "api/rooms", data={"name": "技能桌", "ruleset": "dnd"}).json()["id"]
                url = base + "api/rooms/" + rid
                invite = host.request.get(url).json()["invite"]
                self.assertTrue(player.request.post(base + "api/join", data={"invite": invite}).ok)
                me = player.request.get(url).json()["me"]
                self.assertEqual(me["role"], "pl")

                def act(op, *, actor=player, **data):
                    res = actor.request.post(url + "/action", data={"id": uuid4().hex, "op": op, "data": data})
                    self.assertTrue(res.ok, res.text())

                def roll(button, die, modifier, mode, *, advantage="normal", initiative=False):
                    dice = [die] if advantage == "normal" else [1 if advantage == "advantage" else 20, die]
                    with patch("game.secrets.randbelow", side_effect=[value - 1 for value in dice]):
                        with player.expect_response(url + "/action") as reply:
                            button.click()
                    data = reply.value.request.post_data_json["data"]
                    self.assertEqual(data.get("attributeMode"), mode)
                    self.assertEqual(data.get("advantage", "normal"), advantage)
                    self.assertEqual(reply.value.json()["total"], die + modifier)
                    result = player.request.get(url).json()["game"]["rolls"][-1]
                    self.assertEqual(result["detail"][0]["modifier"], modifier)
                    self.assertEqual(result["detail"][0]["values"], dice)
                    if initiative:
                        self.assertEqual(data["attribute"], "先攻")
                        self.assertTrue(data["initiative"])
                        self.assertIsNone(result["result"])
                        self.assertIsNone(result["target"])
                    else:
                        self.assertEqual(result["result"], "成功" if die + modifier >= 10 else "失败")

                act("game.card_create", name="巡林人")
                act("game.st", text=".st WIS12 察觉5 洞悉0 先攻4")
                act("game.change", change={"kind": "core", "key": "隐匿", "value": -2})
                act("game.review", actor=host, all=True, approve=True)
                player.goto(base + "#room/" + rid)
                skill = player.get_by_label("选择属性或技能")
                skill.select_option("察觉")
                expect(player.get_by_text("察觉 +5，本次 d20+5")).to_be_visible()
                submit = player.get_by_test_id("dice-roll-submit")
                roll(submit, 5, 5, "modifier")
                act("game.change", change={"kind": "core", "key": "察觉", "value": 3})
                # A pending edit must not change the authoritative modifier.
                roll(submit, 4, 5, "modifier")
                act("game.review", actor=host, all=True, approve=True)
                expect(player.get_by_text("察觉 +3，本次 d20+3")).to_be_visible()
                quick = player.get_by_test_id("dnd-quick-checks").get_by_text("1d20", exact=True)
                extra = player.get_by_label("额外调整值（可与属性叠加）")
                roll(quick, 7, 3, "modifier")
                extra.fill("2")
                skill.select_option("隐匿")
                roll(quick, 12, -2, "modifier")
                skill.select_option("")
                player.get_by_label("骰式 (如 1d20+5 / 2d6+3)").fill("2d6+3")
                extra.fill("2")
                player.get_by_test_id("dnd-adv-advantage").click()
                roll(quick, 8, 2, None, advantage="advantage")
                player.get_by_test_id("dnd-adv-normal").click()
                skill.select_option("WIS")
                roll(submit, 9, 1, "score")
                player.get_by_label("额外调整值（可与属性叠加）").fill("2")
                roll(submit, 7, 3, "score")
                player.get_by_label("D&D 属性计算方式").select_option("score")
                player.get_by_role("navigation", name="桌上工具").get_by_role("button", name="角色", exact=True).click()
                player.locator(".stat-cell").filter(has_text="隐匿").click()
                expect(player.get_by_text("隐匿 -2，本次 d20-2")).to_be_visible()
                roll(submit, 12, -2, "modifier")
                skill.select_option("洞悉")
                note = player.get_by_label("检定标注", exact=True)
                expect(note).to_have_value("洞悉 检定")
                roll(submit, 8, 0, "modifier")
                note.fill("玩家自填说明")
                skill.select_option("察觉")
                expect(note).to_have_value("玩家自填说明")
                roll(submit, 2, 3, "modifier")
                act("game.collect", actor=host, enabled=True)
                host.goto(base + "#room/" + rid)
                host.get_by_label("选择角色卡", exact=True).select_option(me["id"])
                with host.expect_response(url + "/action") as rejected:
                    host.get_by_role("button", name="⚡ 掷先攻").click()
                self.assertEqual(rejected.value.status, 400)
                self.assertIn("本人角色卡", rejected.value.json()["error"])
                self.assertFalse(host.request.get(url).json()["game"]["initiative"])
                roll(player.get_by_role("button", name="⚡ 掷先攻"), 3, 4, "modifier", initiative=True)
                self.assertEqual(player.request.get(url).json()["game"]["initiative"][0]["score"], 7)
                act("game.collect", actor=host, enabled=False)

                skill.select_option("察觉")
                extra.fill("2")
                player.get_by_test_id("dnd-adv-advantage").click()
                roll(submit, 7, 5, "modifier", advantage="advantage")
                skill.select_option("隐匿")
                player.get_by_test_id("dnd-adv-disadvantage").click()
                roll(submit, 12, -2, "modifier", advantage="disadvantage")
                player.get_by_test_id("dnd-adv-normal").click()
                roll(player.get_by_role("button", name="⚡ 掷先攻"), 8, 4, "modifier", initiative=True)
            finally:
                browser.close()

    def test_compound_initiative_and_combat_turns(self):
        with local_server() as base, sync_playwright() as playwright:
            browser = launch_browser(playwright)
            try:
                host, player = browser.new_page(), browser.new_page()
                for page, name in ((host, "裁判"), (player, "玩家")):
                    page.set_default_timeout(7000)
                    register(page, base, name)
                rid = host.request.post(base + "api/rooms", data={"name": "先攻", "ruleset": "dnd"}).json()["id"]
                url = base + "api/rooms/" + rid
                invite = host.request.get(url).json()["invite"]
                self.assertTrue(player.request.post(base + "api/join", data={"invite": invite}).ok)
                sid = player.request.get(url).json()["me"]["id"]

                def act(op, actor=host, **data):
                    res = actor.request.post(url + "/action", data={"id": uuid4().hex, "op": op, "data": data})
                    self.assertTrue(res.ok, res.text())

                def click(page, button):
                    with page.expect_response(url + "/action") as response:
                        button.click()
                    self.assertTrue(response.value.ok, response.value.text())
                    return response.value.json()

                act("game.card_create", player, name="时序法师")
                act("game.st", player, text=".st 先攻12")
                act("game.review", all=True, approve=True)
                act("game.unit", id="guard", name="护卫", score=23)
                act("game.collect", enabled=True)
                player.goto(base + "#room/" + rid)
                player.get_by_test_id("dnd-adv-advantage").click()
                player.get_by_label("选择属性或技能").select_option("先攻")
                extra = player.get_by_label("额外调整值（可与属性叠加）")
                expr = player.get_by_label("骰式 (如 1d20+5 / 2d6+3)")
                button = player.get_by_role("button", name="⚡ 掷先攻")
                extra.fill("1d8")
                with patch("game.secrets.randbelow", side_effect=[4, 13, 6]):
                    result = click(player, button)
                self.assertEqual((result["total"], result["result"]), (33, None))
                state = player.request.get(url).json()["game"]
                self.assertEqual([(u["seat"], u["score"]) for u in state["initiative"]], [(sid, 33), (None, 23)])
                expect(player.get_by_text("+1d8 [7]", exact=False).first).to_be_visible()
                act("game.collect", enabled=False)
                player.get_by_test_id("dnd-adv-normal").click()
                expr.fill("1d20优势+12+1")
                expect(extra).to_have_value("0")
                with patch("game.secrets.randbelow", side_effect=[7, 14]):
                    result = click(player, button)
                self.assertEqual((result["total"], result["result"]), (28, None))
                self.assertEqual(player.request.get(url).json()["game"]["initiative"][0]["score"], 33)
                submit = player.get_by_test_id("dice-roll-submit")
                with patch("game.secrets.randbelow", side_effect=[7, 14]):
                    self.assertEqual(click(player, submit)["total"], 28)

                def combat(page):
                    page.get_by_role("navigation", name="桌上工具").get_by_role("button", name="战斗", exact=True).click()
                    return page.get_by_test_id("panel-combat")

                host.goto(base + "#room/" + rid)
                gm, pl = combat(host), combat(player)
                click(host, gm.get_by_test_id("combat-toggle-mode"))
                advance = gm.get_by_role("button", name="下一回合 →")
                click(host, advance)
                expect(pl).to_contain_text("当前行动：时序法师")
                click(player, pl.get_by_role("button", name="结束本回合"))
                expect(gm).to_contain_text("本回合已结束")
                click(host, advance)
                expect(pl).to_contain_text("当前行动：护卫")
            finally:
                browser.close()

    def test_dnd_manual_rolls_and_hp_gauge(self):
        with local_server() as base, sync_playwright() as playwright:
            browser = launch_browser(playwright)
            try:
                page = browser.new_page(viewport={"width": 1440, "height": 950})
                register(page, base, "规则验收")
                page.get_by_role("button", name="创建战役", exact=True).click()
                dialog = page.get_by_role("dialog", name="创建战役")
                rules = dialog.get_by_role("button", name="D&D", exact=True)
                if rules.get_attribute("aria-pressed") != "true":
                    rules.click()
                dialog.get_by_label("战役名称").fill("规则桌")
                dialog.get_by_role("button", name="创建并入桌").click()
                expect(page.get_by_role("heading", name="规则桌")).to_be_visible()
                room_hash = page.evaluate("location.hash")
                room_url = base + "api/rooms/" + room_hash.split("/")[-1]
                page.get_by_label("额外调整值（可与属性叠加）").fill("5")
                with patch("game.secrets.randbelow", return_value=9):
                    with page.expect_response(lambda r: r.url == room_url + "/action") as reply:
                        page.get_by_test_id("dice-roll-submit").click()
                    self.assertEqual(reply.value.json()["total"], 15)
                page.get_by_role("navigation", name="桌上工具").get_by_role(
                    "button", name="角色", exact=True
                ).click()
                page.get_by_test_id("sheet-create-self").click()
                page.get_by_role("button", name="确认创建").click()
                page.get_by_role("button", name=".st 录入").click()
                page.get_by_role("dialog").locator("textarea").fill(".st HP4 HP_MAX12")
                page.get_by_role("button", name="提交录入").click()
                hp = page.get_by_test_id("dnd-vitals").locator(".vital-box").filter(has_text="HP 生命")
                expect(hp.locator(".vital-value")).to_have_text("4/ 12")
                percent = hp.locator(".vital-bar-fill").evaluate("el => parseFloat(el.style.width)")
                self.assertAlmostEqual(percent, 100 / 3, places=2)
            finally:
                browser.close()


if __name__ == "__main__":
    unittest.main()
