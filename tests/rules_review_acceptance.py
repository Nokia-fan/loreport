"""Exercise real Classic and V3 rolls and the projected V3 HP gauge."""

import unittest
from unittest.mock import patch

from playwright.sync_api import expect, sync_playwright

from browser_acceptance import launch_browser, local_server, register


class RulesReview(unittest.TestCase):
    def test_dnd_manual_rolls_and_hp_gauge(self):
        with local_server() as base, sync_playwright() as playwright:
            browser = launch_browser(playwright)
            try:
                page = browser.new_page(viewport={"width": 1440, "height": 950})
                register(page, base, "规则验收")
                page.get_by_label("房间名称").fill("规则桌")
                page.get_by_label("规则系统").select_option("dnd")
                page.locator("#create-form").get_by_role("button", name="创建房间").click()
                expect(page.locator("[data-room-name]")).to_have_text("规则桌")
                room_hash = page.evaluate("location.hash")
                room_url = base + "api/rooms/" + room_hash.split("/")[-1]
                page.locator("[data-game] input[aria-label*='修正']").fill("5")
                with self.subTest(ui="classic"), patch("game.secrets.randbelow", return_value=9):
                    with page.expect_response(lambda r: r.url == room_url + "/action") as reply:
                        page.get_by_role("button", name="1d20 检定", exact=True).click()
                    self.assertEqual(reply.value.json()["total"], 15)
                page.goto(base + "v3/" + room_hash)
                page.get_by_label("额外调整值（可与属性叠加）").fill("5")
                with self.subTest(ui="v3"), patch("game.secrets.randbelow", return_value=9):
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
