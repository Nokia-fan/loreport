"""Three shared My AI panels against a local throwaway site."""

import hashlib
import re
from uuid import uuid4

from playwright.sync_api import expect, sync_playwright
from browser_acceptance import isolate_clipboard, local_server, register


def exercise(base, browser):
    context = browser.new_context()
    isolate_clipboard(context)
    page = context.new_page()
    page.set_default_timeout(6000)
    errors = []
    page.on("pageerror", lambda error: errors.append(str(error)))
    page.on("dialog", lambda dialog: dialog.accept())
    register(page, base, "辅助验收")
    req = context.request
    rid = req.post(base + "api/rooms", data={"name": "雾港"}).json()["id"]
    ai = req.post(base + "api/agents", data={"name": "小雨", "requestId": str(uuid4())}).json()
    sid = req.post(base + "api/agents/" + ai["id"] + "/room", data={"room": rid}).json()["activeSeat"]
    for route, width in (("", 1240), ("v2/", 390), ("v3/", 360)):
        page.set_viewport_size({"width": width, "height": 850})
        page.goto(base + route)
        if route == "v2/":
            page.get_by_test_id("lobby-tab-agents").click()
        if route == "v3/":
            page.get_by_role("link", name="我的 AI").click()
        panel = page.locator(".helper-panel")
        panel.locator("summary").click()

        def click(text):
            panel.get_by_role("button", name=text, exact=True).click()

        click("新增辅助 Agent")
        panel.locator("[name=helperName]").fill("小舟")
        panel.locator("[name=helperRoom]").select_option(rid)
        expect(panel.locator("input:checked")).to_have_count(0)
        expect(panel.locator("fieldset")).to_have_count(2)
        human = panel.locator("fieldset").first
        human.get_by_text("全选", exact=True).click()
        assert human.locator("input:checked").count() > 5
        human.get_by_text("清空", exact=True).click()
        human.locator("input[value=ic]").check()
        panel.locator(f"input[data-source='{sid}'][value=ooc]").check()
        panel.locator("input[name=helperAction][value=ic]").check()
        assert panel.evaluate("el => el.scrollWidth <= el.clientWidth + 1")
        click("创建并配对")
        field = panel.get_by_label("辅助 Agent 接入说明")
        expect(field).to_be_visible()
        click("复制接入说明")
        expect(panel.get_by_role("status")).to_contain_text("已复制")
        instructions = page.evaluate("navigator.clipboard.readText()")
        assert "loreport-helper.pyz" in instructions
        assert hashlib.sha256(req.get(base + "agent/loreport-helper.pyz").body()).hexdigest() in instructions
        code = re.search(r"一次性配对码 ([\w-]+)", instructions)[1]
        token = req.post(base + "api/helper/pair", data={"code": code}).json()["token"]
        headers = {"Authorization": "Bearer " + token}
        result = req.get(base + "api/helper/read", headers=headers).json()
        assert [v["scopes"] for v in result["views"]] == [["ic"], ["ooc"]]
        assert result["actions"] == ["ic"]
        click("完成")
        click("修改权限")
        panel.locator("input[name=helperAction][value=ic]").uncheck()
        click("保存权限")
        expect(panel.get_by_text("小舟 · 雾港")).to_be_visible()
        assert req.get(base + "api/helper/read", headers=headers).json()["actions"] == []
        click("重新配对")
        expect(field).to_be_visible()
        assert req.get(base + "api/helper/read", headers=headers).status == 401
        click("完成")
        click("撤销")
        expect(panel.locator(".helper-card")).to_have_count(0)
        expect(panel.get_by_text("新增辅助 Agent")).to_be_visible()
        assert not req.get(base + "api/helpers").json()["helpers"]
        assert not errors, errors
        print(route or "classic", width, "passed")
    context.close()


if __name__ == "__main__":
    with local_server() as base, sync_playwright() as playwright:
        with playwright.chromium.launch(channel="chrome") as browser:
            exercise(base, browser)
