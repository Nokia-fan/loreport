"""Personal card actions round-trip on an isolated server, without model calls."""
import json

from playwright.sync_api import expect, sync_playwright

from vault_editor_browser import api_post, launch_browser, local_server, open_cards, register
from battle_rules import normalize_actions


def check(page, base):
    page.set_default_timeout(6000)
    register(page, base, "action_editor")
    cards = base + "api/characters"
    original = "非标准卡 · 治疗 1d8\n见附注"
    card = api_post(page, cards, {
        "name": "医师", "ruleset": "coc", "rawText": "私有笔记",
        "archive": {"技能原文": original}, "status": "ready",
    }).json()["card"]
    open_cards(page, base)
    edit = page.get_by_test_id("vault-edit-" + card["id"])
    edit.click()
    dialog = page.get_by_test_id("vault-editor-dialog")
    dialog.get_by_test_id("vault-text-details").locator("summary").click()
    dialog.get_by_test_id("vault-text-input").fill("原文 A")
    dialog.get_by_test_id("vault-keep-text").click()
    dialog.get_by_test_id("vault-text-input").fill("原文 B")
    dialog.get_by_test_id("vault-keep-text").click()
    section = dialog.get_by_test_id("vault-actions")
    expect(section.locator(".action-editor")).to_be_hidden()
    section.locator(":scope > summary").click()
    section.get_by_text("＋ 添加动作").click()
    save = dialog.get_by_test_id("vault-save-ready-btn")
    save.click()
    expect(dialog).to_be_visible()
    name = section.get_by_label("动作名", exact=True)
    name.fill("包扎")
    section.get_by_label("效果", exact=True).select_option("heal")
    section.get_by_label("效果骰式").fill("1d8")
    dialog.get_by_test_id("vault-add-archive-btn").click()
    expect(name).to_have_value("包扎")
    save.click()
    expect(dialog).to_be_hidden()
    edit.click()
    section.locator(":scope > summary").click()
    expect(name).to_have_value("包扎")
    name.fill("紧急包扎")
    save.click()
    expect(dialog).to_be_hidden()
    fresh = page.request.get(cards + "/" + card["id"]).json()["card"]
    assert fresh["rawText"] == "私有笔记"
    assert fresh["archive"]["技能原文"] == original
    actions = fresh["archive"]["战棋动作"]
    assert json.loads(actions)[0]["name"] == "紧急包扎"
    room = api_post(page, base + "api/rooms", {"name": "测试", "ruleset": "coc"}).json()
    url = base + "api/rooms/" + room["id"]
    assert api_post(page, url + "/action", {
        "id": "import-actions", "op": "game.card_import", "data": {"characterId": card["id"]},
    }).ok
    copied = page.request.get(url).json()["game"]["cards"][0]
    assert copied["archive"]["战棋动作"] == actions
    assert copied["archive"]["技能原文"] == original
    assert copied["archive"]["角色卡原文"] == "原文 A"
    assert copied["archive"]["角色卡原文 2"] == "原文 B"
    check_effects(page, cards)
    broken = api_post(page, cards, {
        "name": "旧卡", "ruleset": "coc", "archive": {"战棋动作": "[旧版原文"},
    }).json()["card"]
    page.reload()
    page.get_by_test_id("vault-edit-" + broken["id"]).click()
    expect(section).to_contain_text("已保留栏目原文")
    dialog.get_by_test_id("vault-name-input").fill("旧卡改名")
    dialog.get_by_test_id("vault-save-draft-btn").click()
    expect(dialog).to_be_hidden()
    assert page.request.get(cards + "/" + broken["id"]).json()["card"]["archive"]["战棋动作"] == "[旧版原文"


def check_effects(page, cards):
    actions = [
        {"name": "爆炎", "kind": "damage", "origin": "spell", "check": "save", "formula": "8d6",
         "dc": 16, "attribute": "敏捷豁免", "onSave": "half", "area": {"shape": "radius", "size": 4},
         "advantage": "disadvantage", "manual": False, "range": 120, "resource": "三环", "cost": 1},
        {"name": "战吼", "kind": "buff", "origin": "class", "check": "none",
         "effect": {"type": "attack", "value": 2, "rounds": 1, "until": "sourceEnd"}},
        {"name": "诅咒", "kind": "debuff", "check": "save", "dcKey": "法术DC",
         "attribute": "体质豁免", "effect": {"type": "save", "value": -2, "rounds": 3}},
        {"name": "石化", "kind": "control", "check": "save", "dc": 13, "attribute": "体质豁免",
         "effect": {"type": "stasis", "rounds": 2, "maxSize": 3, "breakOnDamage": True}},
        {"name": "盾墙", "kind": "cover", "check": "none", "origin": "item",
         "effect": {"type": "cover", "value": 5, "rounds": 2}},
        {"name": "短弓", "kind": "damage", "check": "dnd", "origin": "weapon", "attribute": "远攻",
         "slot": "bonus", "bonus": 0, "notes": "保留旧字段"},
    ]
    data = {"name": "术士", "ruleset": "dnd", "archive": {"战棋动作": json.dumps(actions, ensure_ascii=False)}}
    card = api_post(page, cards, data).json()["card"]
    page.reload()
    page.get_by_test_id("vault-edit-" + card["id"]).click()
    dialog = page.get_by_test_id("vault-editor-dialog")
    section = dialog.get_by_test_id("vault-actions")
    section.locator(":scope > summary").click()
    rows = section.locator(".action-editor-row")
    first = rows.first
    expect(first.get_by_label("固定 DC")).to_be_hidden()
    first.locator("summary").click()
    expect(first.get_by_label("固定 DC")).to_have_value("16")
    first.get_by_label("来源卡 DC 键").fill("法术DC")
    save = dialog.get_by_test_id("vault-save-draft-btn")
    save.click()
    expect(dialog.get_by_text("第 1 个动作：固定 DC 和来源卡 DC 键只填一项")).to_be_visible()
    first.get_by_label("来源卡 DC 键").fill("")
    first.get_by_label("豁免成功时").select_option("negate")
    actions[0]["onSave"] = "negate"
    first.get_by_label("额外修正").fill("1d4+2-1d6")
    actions[0]["adjustment"] = "1d4+2-1d6"
    buff = rows.nth(1)
    buff.locator("summary").click()
    buff.get_by_label("状态骰").fill("1d4")
    save.click()
    expect(dialog.get_by_text("第 2 个动作：仅命中或豁免可填状态骰，和状态数值二选一")).to_be_visible()
    buff.get_by_label("状态数值").fill("")
    del actions[1]["effect"]["value"]
    actions[1]["effect"]["dice"] = "1d4"
    section.get_by_text("＋ 添加动作").click()
    skill = rows.last
    skill.get_by_label("动作名", exact=True).fill("察觉")
    skill.get_by_label("效果", exact=True).select_option("check")
    expect(skill.get_by_label("范围", exact=True)).to_have_value("0")
    skill.get_by_label("命中修正或技能").fill("察觉")
    skill.get_by_label("额外修正").fill("1d4")
    skill.locator("summary").click()
    skill.get_by_label("固定 DC").fill("12")
    actions.append({"name": "察觉", "kind": "check", "check": "dnd", "attribute": "察觉",
                    "adjustment": "1d4", "range": 0, "dc": 12})
    section.get_by_text("＋ 添加动作").click()
    web = rows.last
    web.get_by_label("动作名", exact=True).fill("蛛网术")
    web.get_by_label("效果", exact=True).select_option("zone")
    web.get_by_label("动作来源").select_option("spell")
    web.get_by_label("来源卡 DC 键").fill("法术DC")
    web.get_by_label("目标豁免加值键").fill("敏捷豁免")
    web.get_by_label("作用区域").select_option("square")
    web.get_by_label("区域格数").fill("4")
    web.get_by_label("持续轮数").fill("10")
    web.get_by_label("需要专注").check()
    assert section.evaluate("el => el.scrollWidth <= el.clientWidth + 1")
    save.click()
    expect(dialog).to_be_hidden()
    actions.append({"name": "蛛网术", "kind": "zone", "origin": "spell", "check": "save",
                    "dcKey": "法术DC", "attribute": "敏捷豁免", "area": {"shape": "square", "size": 4},
                    "effect": {"type": "web", "rounds": 10, "concentration": True}})
    stored = page.request.get(cards + "/" + card["id"]).json()["card"]
    result = json.loads(stored["archive"]["战棋动作"])
    assert result == actions, stored
    assert len(normalize_actions(result, "dnd")) == 8


if __name__ == "__main__":
    with local_server() as base, sync_playwright() as playwright:
        browser = launch_browser(playwright)
        try:
            check(browser.new_page(viewport={"width": 390, "height": 844}), base)
            print("Card actions round-trip, import and damaged JSON preservation passed")
        finally:
            browser.close()
