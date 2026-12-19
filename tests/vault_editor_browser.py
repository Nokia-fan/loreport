"""Exercise vault editor and import races against an isolated local server."""

from playwright.sync_api import expect, sync_playwright

from personal_cards_browser import (
    api_post,
    assert_no_overflow,
    launch_browser,
    local_server,
    register_classic,
)


def open_editor(page):
    page.get_by_test_id("vault-create-btn").click()
    editor = page.get_by_test_id("vault-editor-dialog")
    expect(editor).to_be_visible()
    # Wait for deferred name focus before filling other fields.
    expect(editor.get_by_test_id("vault-name-input")).to_be_focused()
    return editor


def open_cards(page, base, prefix):
    page.goto(base + prefix, wait_until="domcontentloaded")
    page.evaluate('location.hash = "cards"')
    expect(page.get_by_test_id("vault-create-btn")).to_be_visible()


def check_history_and_account(page, base, prefix):
    editor = open_editor(page)
    name = editor.get_by_test_id("vault-name-input")
    name.fill("不会被后退清掉的草稿")
    take_discard = False

    def respond(dialog):
        assert dialog.type == "confirm"
        assert "尚未保存" in dialog.message
        if take_discard:
            dialog.accept()
        else:
            dialog.dismiss()

    page.on("dialog", respond)
    with page.expect_event("dialog"):
        page.evaluate("history.back()")
    expect(page).to_have_url(base + prefix + "#cards")
    expect(name).to_have_value("不会被后退清掉的草稿")
    take_discard = True
    with page.expect_event("dialog"):
        page.evaluate("history.back()")
    expect(page).to_have_url(base + prefix)
    expect(editor).to_be_hidden()
    page.remove_listener("dialog", respond)

    open_cards(page, base, prefix)
    editor = open_editor(page)
    name = editor.get_by_test_id("vault-name-input")
    name.fill("只属于旧账号")
    page.once("dialog", lambda dialog: dialog.dismiss())
    with page.expect_event("dialog") as confirmation:
        page.evaluate("location.reload()")
    assert confirmation.value.type == "beforeunload"
    expect(name).to_have_value("只属于旧账号")
    pending_identity = []
    page.route(base + "api/me", lambda route: pending_identity.append(route), times=1)
    other = page.context.new_page()
    try:
        other.goto(base, wait_until="domcontentloaded")
        with page.expect_request(base + "api/me"):
            other.get_by_role("button", name="退出登录").click()
        expect(editor).to_be_hidden()
        pending_identity.pop().continue_()
        register_classic(other, base, "other_" + (prefix.rstrip("/") or "classic"))
        expect(page.get_by_test_id("vault-root")).to_be_visible()
        expect(page.get_by_test_id("vault-count")).to_have_text("0 / 100")
        expect(editor).to_be_hidden()
        assert page.request.get(base + "api/characters").json()["cards"] == []
    finally:
        other.close()


def check_unapplied_inputs(page):
    for kind in ("text", "st", "add-stat-key", "add-stat-val"):
        editor = open_editor(page)
        if kind in ("text", "st"):
            editor.get_by_test_id(f"vault-{kind}-details").locator("summary").click()
        value = "15" if kind == "add-stat-val" else "这段内容尚未应用"
        entry = editor.get_by_test_id(f"vault-{kind}-input" if kind in ("text", "st") else f"vault-{kind}")
        entry.fill(value)
        expect(editor.get_by_text("未保存修改", exact=True)).to_be_visible()
        page.once("dialog", lambda dialog: dialog.dismiss())
        with page.expect_event("dialog") as confirmation:
            editor.get_by_role("button", name="关闭编辑器").click()
        assert "尚未保存" in confirmation.value.message
        expect(entry).to_have_value(value)
        page.once("dialog", lambda dialog: dialog.accept())
        editor.get_by_role("button", name="取消", exact=True).click()
        expect(editor).to_be_hidden()


def add_stat(editor, key, value):
    editor.get_by_test_id("vault-add-stat-key").fill(key)
    editor.get_by_test_id("vault-add-stat-val").fill(value)
    editor.get_by_test_id("vault-add-stat-btn").click()


def check_editor_wheel(page):
    editor = open_editor(page)
    name = editor.get_by_test_id("vault-name-input")
    notes = editor.locator("summary").last
    value = editor.get_by_test_id("vault-add-stat-val")
    name.fill("滚轮回归")
    editor.get_by_test_id("vault-ruleset-select").select_option("dnd")
    editor.get_by_test_id("vault-add-stat-key").fill("智力")
    value.fill("20")

    def wheel_over(target, delta):
        # Playwright's hover() could scroll a target into view and mask a broken wheel.
        expect(target).to_be_in_viewport(ratio=0.95)
        box = target.bounding_box()
        page.mouse.move(box["x"] + box["width"] / 2, box["y"] + box["height"] / 2)
        page.mouse.wheel(0, delta)

    expect(notes).not_to_be_in_viewport()
    wheel_over(editor.get_by_test_id("vault-template-btn"), 1500)
    expect(notes).to_be_in_viewport(ratio=0.95)
    expect(name).not_to_be_in_viewport()
    expect(editor.get_by_role("button", name="关闭编辑器")).to_be_in_viewport()
    expect(editor.get_by_test_id("vault-save-draft-btn")).to_be_in_viewport()
    wheel_over(notes, -1500)
    expect(name).to_be_in_viewport(ratio=0.95)

    expect(value).to_be_focused()
    wheel_over(value, 1500)
    expect(notes).to_be_in_viewport(ratio=0.95)
    expect(value).to_have_value("20")
    expect(value).to_be_focused()
    editor.get_by_test_id("vault-add-stat-btn").click()
    stat = editor.get_by_role("spinbutton", name="智力 数值")
    stat.focus()
    wheel_over(stat, -1500)
    expect(name).to_be_in_viewport(ratio=0.95)
    expect(stat).to_have_value("20")
    expect(stat).to_be_focused()
    stat.press("ArrowDown")
    expect(stat).to_have_value("19")
    page.once("dialog", lambda dialog: dialog.accept())
    editor.get_by_role("button", name="取消", exact=True).click()
    expect(editor).to_be_hidden()


def check_editor_operations(page, base):
    editor = open_editor(page)
    assert_no_overflow(page, "Vault editor", dialog_selector=".vault-editor-dialog")
    name = editor.get_by_test_id("vault-name-input")
    name.fill("角色卡竞态回归")
    add_stat(editor, "HP", "10")
    hp = editor.get_by_role("spinbutton", name="HP 数值")
    save = editor.get_by_test_id("vault-save-draft-btn")
    hp.fill("1.5")
    add_stat(editor, "AC", "20")
    expect(hp).to_have_value("1.5")
    save.click()
    expect(hp).to_have_value("1.5")
    expect(editor.get_by_role("alert")).to_contain_text("必须为整数")
    assert page.request.get(base + "api/characters").json()["cards"] == []
    hp.fill("25")

    editor.get_by_test_id("vault-add-archive-btn").click()
    archive_name = editor.get_by_role("textbox", name="档案栏目名称")
    archive_name.fill("")
    save.click()
    expect(archive_name).to_have_value("")
    expect(editor.get_by_role("alert")).to_contain_text("栏目名不能为空")
    archive_name.fill("背景")

    editor.get_by_test_id("vault-st-details").locator("summary").click()
    editor.get_by_test_id("vault-st-input").fill(".st 侦查75")
    parse = editor.get_by_test_id("vault-st-parse-btn")
    pending_parse = []
    page.route("**/api/characters/parse", lambda route: pending_parse.append(route))
    with page.expect_request("**/api/characters/parse"):
        parse.click()
    expect(parse).to_be_disabled()
    expect(save).to_be_disabled()
    expect(hp).to_be_disabled()
    expect(editor.get_by_test_id("vault-add-stat-btn")).to_be_disabled()
    pending_parse.pop().abort()
    expect(parse).to_be_enabled()
    expect(save).to_be_enabled()
    expect(hp).to_have_value("25")
    with page.expect_request("**/api/characters/parse"):
        parse.click()
    pending_parse.pop().continue_()
    expect(editor.get_by_role("spinbutton", name="侦查 数值")).to_have_value("75")
    expect(hp).to_have_value("25")
    page.unroute("**/api/characters/parse")
    add_stat(editor, "AC", "20")

    pending_save = []

    def hold_post(route):
        if route.request.method == "POST":
            pending_save.append(route)
        else:
            route.continue_()

    page.route("**/api/characters", hold_post)
    with page.expect_request(lambda req: req.url == base + "api/characters" and req.method == "POST"):
        save.click()
    expect(name).to_be_disabled()
    expect(editor.get_by_role("button", name="关闭编辑器")).to_be_disabled()
    expect(editor.get_by_role("button", name="取消", exact=True)).to_be_disabled()
    page.keyboard.press("Escape")
    expect(editor).to_be_visible()
    pending_save.pop().abort()
    expect(save).to_be_enabled()
    name.fill("重试仍保留修改")
    with page.expect_request(lambda req: req.url == base + "api/characters" and req.method == "POST"):
        save.click()
    pending_save.pop().continue_()
    expect(editor).to_be_hidden()
    page.unroute("**/api/characters")
    cards = page.request.get(base + "api/characters").json()["cards"]
    assert len(cards) == 1 and cards[0]["name"] == "重试仍保留修改", cards
    card = page.request.get(base + "api/characters/" + cards[0]["id"]).json()["card"]
    assert card["core"] == {"HP": 25, "侦查": 75, "AC": 20}, card
    return card



def check_duplicate_retry(page, base, card):
    url = base + "api/characters/" + card["id"] + "/duplicate"
    duplicate = page.get_by_test_id("vault-duplicate-" + card["id"])
    request_ids = []

    def lose_first_response(route):
        request_ids.append(route.request.post_data_json["requestId"])
        if len(request_ids) == 1:
            response = route.fetch()
            assert response.ok, response.text()
            route.abort()
        else:
            route.continue_()

    page.route(url, lose_first_response)
    duplicate.click()
    expect(duplicate).to_be_enabled()
    assert len(page.request.get(base + "api/characters").json()["cards"]) == 2
    duplicate.click()
    expect(page.get_by_test_id("vault-count")).to_have_text("2 / 100")
    assert len(request_ids) == 2 and request_ids[0] == request_ids[1], request_ids
    duplicate.click()
    expect(page.get_by_test_id("vault-count")).to_have_text("3 / 100")
    assert request_ids[2] != request_ids[1], request_ids
    page.unroute(url)


def check_import_submit(page, base):
    create = api_post(page, base + "api/characters", {"name": "可带入角色", "status": "ready", "ruleset": "coc"})
    assert create.ok, create.text()
    card_id = create.json()["card"]["id"]
    create_room = api_post(page, base + "api/rooms", {"name": "带入确认回归", "ruleset": "coc"})
    assert create_room.ok, create_room.text()
    room_id = create_room.json()["id"]
    room_url = base + "api/rooms/" + room_id
    page.evaluate("(id) => { location.hash = 'room/' + id; }", room_id)
    page.get_by_test_id("sheet-import-vault").click()
    dialog = page.get_by_test_id("vault-import-dialog")
    dialog.get_by_test_id("vault-import-pick-" + card_id).click()
    submit = dialog.get_by_test_id("vault-import-submit-btn")
    cancel = dialog.get_by_role("button", name="取消", exact=True)
    back = dialog.get_by_test_id("vault-import-back")
    close = dialog.get_by_role("button", name="关闭带入弹窗")
    pending = []
    action_url = room_url + "/action"
    page.route(action_url, lambda route: pending.append(route))
    with page.expect_request(action_url) as action:
        submit.click()
    payload = action.value.post_data_json["data"]
    assert payload["expectedRoomRuleset"] == "coc" and payload["expectedRequiresApproval"] is False
    for button in (submit, cancel, back, close):
        expect(button).to_be_disabled()
    page.keyboard.press("Escape")
    expect(dialog).to_be_visible()
    page.evaluate("""() => new Promise(resolve => {
        addEventListener("hashchange", () => resolve(), {once: true});
        history.back();
    })""")
    expect(page).to_have_url(base + "#room/" + room_id)
    expect(dialog).to_be_visible()
    assert page.request.get(room_url).json()["game"]["cards"] == []
    pending.pop().fulfill(status=503, json={"error": "夹具模拟暂时失败"})
    expect(dialog.get_by_test_id("vault-import-error")).to_contain_text("夹具模拟暂时失败")
    for button in (submit, cancel, back, close):
        expect(button).to_be_enabled()
    with page.expect_request(action_url) as retry:
        submit.click()
    assert retry.value.post_data_json["id"] == action.value.post_data_json["id"]
    change_rules = api_post(page, action_url, {
        "id": "switch-rules-during-vault-submit",
        "op": "room.settings",
        "data": {"ruleset": "dnd"},
    })
    assert change_rules.ok, change_rules.text()
    pending.pop().continue_()
    expect(dialog.get_by_test_id("vault-import-error")).to_contain_text("战役规则或审核设置已变化")
    ack_ruleset = dialog.get_by_test_id("vault-import-ack-ruleset")
    expect(ack_ruleset).not_to_be_checked()
    expect(submit).to_be_disabled()
    assert page.request.get(room_url).json()["game"]["cards"] == []
    ack_ruleset.check()
    with page.expect_request(action_url) as updated:
        submit.click()
    updated_request = updated.value.post_data_json
    assert updated_request["id"] != action.value.post_data_json["id"]
    assert updated_request["data"]["expectedRoomRuleset"] == "dnd"
    pending.pop().continue_()
    expect(dialog).to_be_hidden()
    cards = page.request.get(room_url).json()["game"]["cards"]
    assert len(cards) == 1 and cards[0]["name"] == "可带入角色", cards
    page.unroute(action_url)


def main():
    with local_server() as base, sync_playwright() as playwright:
        browser = launch_browser(playwright)
        try:
            for prefix in ("", "v3/"):
                context = browser.new_context(viewport={"width": 820, "height": 900})
                page = context.new_page()
                register_classic(page, base, "editor_" + (prefix.rstrip("/") or "classic"))
                open_cards(page, base, prefix)
                check_editor_wheel(page)
                print(f"{prefix or 'Classic'}: editor wheel and focused numbers passed", flush=True)
                check_history_and_account(page, base, prefix)
                print(f"{prefix or 'Classic'}: history and account isolation passed", flush=True)
                if not prefix:
                    check_unapplied_inputs(page)
                    card = check_editor_operations(page, base)
                    check_duplicate_retry(page, base, card)
                    page.set_viewport_size({"width": 320, "height": 590})
                    check_import_submit(page, base)
                    print("Classic: editor inputs, races, duplicate retry and import control passed", flush=True)
                context.close()
        finally:
            browser.close()


if __name__ == "__main__":
    main()
