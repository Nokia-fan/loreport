"""Persona setup stays local in all three real Chrome lobby clients."""

import json
import re

from playwright.sync_api import expect, sync_playwright

from browser_acceptance import isolate_clipboard, local_server, register


def run(base, browser, route):
    print("Checking", route or "classic", flush=True)
    context = browser.new_context()
    isolate_clipboard(context)
    page = context.new_page()
    requests = []
    errors = []
    page.on(
        "request",
        lambda request: requests.append((request.url, request.post_data or "")),
    )
    page.on("pageerror", lambda error: errors.append(str(error)))
    register(page, base, "人格卡" + (route or "classic"))
    page.goto(base + route)
    if route == "v2/":
        page.get_by_test_id("lobby-tab-agents").click()
    if route == "v3/":
        page.get_by_role("link", name="我的 AI").click()
    page.get_by_label("AI 名称").fill("旅伴")
    page.get_by_role("button", name="登记 AI").click()
    dialog = page.get_by_role("dialog", name="连接 Agent · 旅伴")
    field = dialog.get_by_label("发给 Agent 的接入文字")
    expect(field).to_be_visible()
    path = "C:\\用户\\私密 \"角色\" 'x' & $(marker)\\卡.json"
    literal = json.dumps(path, ensure_ascii=False)
    input_field = dialog.get_by_label("主人格卡路径")
    input_field.fill("   ")
    expect(dialog.locator("[data-card-preview]")).to_contain_text(
        "路径只有空白，此次配对不会传入主人格卡路径。"
    )
    expect(dialog.get_by_role("button", name="复制给 Agent")).to_be_enabled()
    assert "--master-card PATH" not in field.input_value()
    pasted = '  "D:\\我的 角色\\旅伴.md"  '
    input_field.fill(pasted)
    expect(dialog.locator("[data-card-preview]")).to_contain_text(pasted.strip()[1:-1])
    assert json.dumps(pasted.strip()[1:-1], ensure_ascii=False) in field.input_value()
    assert json.dumps(pasted, ensure_ascii=False) not in field.input_value()
    input_field.fill(path)
    text = field.input_value()
    assert literal in text and "--master-card PATH" in text and "doctor" in text
    dialog.get_by_role("button", name="复制给 Agent").click()
    page.wait_for_function(
        "expected => navigator.clipboard.readText().then(text => text === expected)",
        arg=text,
    )
    code = re.search(r"一次性配对码：(a1_[A-Za-z0-9_-]+)", text).group(1)
    result = context.request.post(base + "api/bridge/agent-pair", data={"code": code})
    assert result.ok, result.text()
    agent_id = context.request.get(base + "api/agents").json()["agents"][0]["id"]
    dialog.get_by_role("button", name="完成").click()
    page.reload()
    if route == "v2/":
        page.get_by_test_id("lobby-tab-agents").click()
    if route == "v3/":
        page.get_by_role("link", name="我的 AI").click()
    row = page.locator(f'[data-agent="{agent_id}"]')
    expect(row).to_be_visible()
    before = len([r for r in requests if "/pair" in r[0]])
    row.get_by_role("button", name="主人格卡").click()
    dialog = page.get_by_role("dialog", name="主人格卡 · 旅伴")
    field = dialog.get_by_label("发给 Agent 的接入文字")
    input_field = dialog.get_by_label("主人格卡路径")
    expect(dialog.get_by_label("人格卡操作")).to_be_visible()
    assert len([r for r in requests if "/pair" in r[0]]) == before
    assert input_field.input_value() == ""
    empty = field.input_value()
    expect(dialog.get_by_role("button", name="复制给 Agent")).to_be_disabled()
    assert f"locate --server {base.rstrip('/')} --agent-id {agent_id}" in empty
    assert "请填写" in empty and "不修改" in empty
    assert "首次配对" not in empty and "doctor" not in empty
    input_field.fill("   ")
    expect(dialog.locator("[data-card-preview]")).to_contain_text(
        "路径只有空白。请填写主人格卡文件路径。"
    )
    expect(dialog.get_by_role("button", name="复制给 Agent")).to_be_disabled()
    assert field.input_value() == empty
    input_field.fill(path)
    text = field.input_value()
    assert (
        literal in text
        and "persona --exchange EXCHANGE_PATH --master-card PATH" in text
    )
    assert "一次性配对码" not in text
    assert "首次配对" not in text and "doctor" not in text
    assert "--persona-dir" not in text and "--persona-card" not in text
    assert text.count("--master-card PATH") == 1
    dialog.get_by_role("button", name="复制给 Agent").click()
    page.wait_for_function(
        "expected => navigator.clipboard.readText().then(text => text === expected)",
        arg=text,
    )
    for action, flag in (("clear", "--clear"), ("status", "--status")):
        dialog.get_by_label("人格卡操作").select_option(action)
        text = field.input_value()
        assert flag in text and literal not in text and "一次性配对码" not in text
        assert "首次配对" not in text and "doctor" not in text
        assert "--persona-dir" not in text and "--persona-card" not in text
        dialog.get_by_role("button", name="复制给 Agent").click()
        page.wait_for_function(
            "expected => navigator.clipboard.readText().then(text => text === expected)",
            arg=text,
        )
    dialog.get_by_label("人格卡操作").select_option("bind")
    input_field.fill("")
    assert field.input_value() == empty
    page.set_viewport_size({"width": 320, "height": 700})
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    assert dialog.evaluate("e => e.getBoundingClientRect().width <= innerWidth")
    dialog.get_by_role("button", name="完成").click()
    row.get_by_role("button", name="主人格卡").click()
    assert input_field.input_value() == ""
    storage = page.evaluate(
        "JSON.stringify({url: location.href, local: {...localStorage}, session: {...sessionStorage}})"
    )
    assert path not in storage and literal not in storage
    assert all(
        "marker" not in url + body
        and path not in url + body
        and literal not in url + body
        for url, body in requests
    )
    assert not errors, errors
    context.close()


if __name__ == "__main__":
    with local_server() as base, sync_playwright() as playwright:
        browser = playwright.chromium.launch(channel="chrome", headless=True)
        try:
            for route in ("", "v2/", "v3/"):
                run(base, browser, route)
        finally:
            browser.close()
    print("Three lobby persona Chrome acceptance passed.")
