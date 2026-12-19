"""Browser acceptance for V3 with two humans and a local, scripted bridge peer."""

import argparse
import re
from pathlib import Path
from secrets import token_hex
from urllib.parse import urlsplit
from uuid import uuid4

from playwright.sync_api import expect, sync_playwright

from browser_acceptance import launch_browser, local_server
from lobby_agents_browser import read_code


def button(scope, label):
    return scope.get_by_role("button", name=label, exact=True)


def choose_tool(page, label):
    button(page.get_by_role("navigation", name="桌上工具"), label).click()


def snapshot(page, base):
    response = page.request.get(base + "api/rooms/" + page.url.rsplit("/", 1)[1])
    assert response.ok
    return response.json()


def register(page, name):
    dialog = page.get_by_role("dialog")
    button(dialog, "注册").click()
    dialog.get_by_label("账号名").fill(name)
    dialog.get_by_label("密码", exact=True).fill(token_hex(16))
    button(dialog, "创建账号").click()


def speak(page, message):
    editor = page.get_by_test_id("composer-input")
    editor.fill(message)
    with page.expect_response(
        lambda r: r.request.method == "POST" and r.url.endswith("/action")
    ) as sent:
        page.get_by_test_id("composer-send").click()
    assert sent.value.ok, sent.value.status
    expect(page.get_by_test_id("main-timeline")).to_contain_text(message)
    expect(editor).to_have_value("")
    return sent.value.request.post_data_json


def check_layout(page, widths):
    for width, height in widths:
        page.set_viewport_size({"width": width, "height": height})
        page.evaluate(
            "new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve)))"
        )
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth"), (
            width,
            height,
        )


def trial(page):
    page.get_by_role("link", name="单人试玩").click()
    button(page, "试掷骰子").click()
    dialog = page.get_by_role("dialog")
    button(dialog, "掷骰").click()
    expect(dialog.get_by_role("status")).to_have_text(
        re.compile(r"掷出了 ([1-9]|1\d|20) 点")
    )
    page.keyboard.press("Escape")
    button(page, "接听桌上的红电话").click()
    for key in ("照片墙", "壁钟", "黑猫"):
        button(page, "调查" + key).click()
        button(dialog, "掷骰").click()
        button(dialog, "记入手册").wait_for()
        result = dialog.get_by_role("status").locator("strong").inner_text()
        roll, plus, total = map(int, re.findall(r"\d+", result))
        assert 1 <= roll <= 20 and roll + plus == total
        button(dialog, "记入手册").click()
    button(page, "保持安静").click()
    expect(page.get_by_role("heading", name="雨停之前")).to_be_visible()
    button(page, "再玩一次").click()
    expect(page.get_by_role("heading", name="午夜来电")).to_be_visible()
    page.get_by_role("link", name="退出试玩").click()
    expect(button(page, "创建战役")).to_be_visible()


def send_scripted_reply(base, page, code, seat, text):
    # No model or external service. All fixtures and the bridge run on loopback.
    api = page.request
    endpoint = base + "api/bridge/"
    paired = api.post(endpoint + "agent-pair", data={"code": code})
    assert paired.ok
    headers = {"Authorization": "Bearer " + paired.json()["token"]}
    assignment = api.get(endpoint + "agent-target", headers=headers).json()["target"]
    assert assignment["seat"] == seat["id"]
    entered = api.post(
        endpoint + "agent-enter",
        headers=headers,
        data={**assignment, "manifest": assignment},
    )
    assert entered.ok
    lease = {"Authorization": "Bearer " + entered.json()["lease"]}
    expect(page.locator(".party-list .companion")).to_contain_text("在线")
    button(page, "点名 望舒").click()
    expect(page.locator(".mention-chip")).to_contain_text("@望舒")
    sent = speak(page, "你听清刚才那几声敲击了吗？")
    assert sent["op"] == "chat.send" and sent["id"]
    assert sent["data"]["mentions"] == [seat["id"]]
    expect(page.locator(".mention-chip")).to_have_count(0)
    jobs = api.get(endpoint + "state", headers=lease).json()["jobs"]
    assert len(jobs) == 1 and jobs[0]["channel"] == "ic"
    assert jobs[0]["text"] == sent["data"]["text"]
    reply = api.post(
        endpoint + "action",
        headers=lease,
        data={
            "id": str(uuid4()),
            "op": "bridge.reply",
            "data": {"job": jobs[0]["id"], "text": text},
        },
    )
    assert reply.ok
    expect(page.get_by_test_id("main-timeline")).to_contain_text(text)


def companions(base, page, phone):
    roster = page.get_by_role("complementary", name="本桌成员")
    button(roster, "带 AI 入桌").click()
    dispatch = page.get_by_role("dialog", name="带 AI 入桌")
    expect(dispatch).to_contain_text("还没有登记")
    with page.expect_popup() as opened:
        dispatch.get_by_role("link", name="管理我的 AI").click()
    agent = opened.value
    agent.get_by_label("AI 名称").fill("望舒")
    button(agent, "登记 AI").click()
    connect = agent.get_by_role("dialog", name="连接 Agent · 望舒")
    expect(connect.get_by_label("发给 Agent 的接入文字")).to_be_visible()
    code, _ = read_code(connect, base)
    button(connect, "完成").click()
    agent.close()
    button(dispatch, "刷新列表").click()
    expect(dispatch).to_contain_text("团友闲聊")
    button(dispatch, "选入").click()
    expect(dispatch).to_contain_text("入席后还需在「我的 AI」连接 Agent")
    dispatch.get_by_label("新席位职能").select_option("pl")
    button(dispatch, "确认派入").click()
    expect(page.locator("#toast-layer")).to_contain_text("望舒 已入桌")
    expect(roster.locator("li")).to_have_count(3)
    view = snapshot(page, base)
    [seat] = [s for s in view["seats"] if s["kind"] == "ai"]
    assert seat["role"] == "pl" and seat["owner"] == view["me"]["owner"]
    assert seat["name"] == "望舒" and seat["status"] == "standby"
    assert not phone.request.get(base + "api/agents").json()["agents"]
    expect(page.get_by_label("私聊和终端")).to_contain_text("终端 · 望舒")
    expect(phone.get_by_label("私聊和终端")).not_to_contain_text("终端 · 望舒")
    reply = "三短一长，像是从地下室传来的。"
    send_scripted_reply(base, page, code, seat, reply)
    expect(phone.get_by_test_id("main-timeline")).to_contain_text(reply)
    assert any(
        e.get("text") == reply and e["channel"] == "ic"
        for e in snapshot(phone, base)["events"]
    )
    return seat["id"]


def create_game(page, name, rules, label=""):
    dialog = page.get_by_role("dialog", name="创建战役")
    choice = button(dialog, rules)
    if choice.get_attribute("aria-pressed") != "true":
        choice.click()
    dialog.get_by_label("战役名称").fill(name)
    if label:
        dialog.get_by_label("规则名称").fill(label)
    button(dialog, "创建并入桌").click()
    expect(page.get_by_role("heading", name=name)).to_be_visible()
    expect(page.get_by_test_id("main-timeline")).to_be_visible()


def coc_tools(page, phone):
    expect(page.get_by_test_id("coc-bonus-bar")).to_be_visible()
    expect(page.get_by_test_id("dnd-adv-bar")).to_have_count(0)
    page.get_by_test_id("coc-bonus-1").click()
    page.get_by_label("目标技能值").fill("55")
    with page.expect_response(
        lambda r: r.url.endswith("/action") and r.request.method == "POST"
    ) as result:
        page.get_by_test_id("dice-roll-submit").click()
    assert result.value.ok
    data = result.value.request.post_data_json["data"]
    assert (data["target"], data["bonus"], data["system"]) == (55, 1, "coc")
    expect(page.get_by_test_id("roll-entry").first).to_be_visible()
    choose_tool(phone, "角色")
    phone.get_by_test_id("sheet-create-self").click()
    button(phone.get_by_role("dialog"), "确认创建").click()
    vitals = phone.get_by_test_id("coc-vitals")
    expect(vitals).to_contain_text("SAN")
    expect(vitals).to_contain_text("幸运")
    choose_tool(phone, "掷骰")
    phone.get_by_test_id("coc-quick-san").click()
    manual = phone.get_by_role("dialog", name="理智检定 (SAN)")
    expect(manual).to_contain_text("手动输入")
    button(manual, "取消").click()
    phone.get_by_test_id("coc-quick-luck").click()
    manual = phone.get_by_role("dialog", name="幸运检定")
    manual.get_by_label("当前幸运值").fill("48")
    with phone.expect_response(
        lambda r: r.url.endswith("/action") and r.request.method == "POST"
    ) as check:
        button(manual, "执行检定").click()
    assert check.value.ok and check.value.request.post_data_json["data"]["target"] == 48
    choose_tool(phone, "角色")
    button(phone, ".st 录入").click()
    dialog = phone.get_by_role("dialog")
    dialog.locator("textarea").fill(".st SAN63 幸运47")
    button(dialog, "提交录入").click()
    choose_tool(page, "角色")
    approvals = button(page, "通过")
    expect(page.get_by_test_id("panel-sheet")).to_contain_text("批量录卡")
    expect(approvals).to_have_count(1)
    approvals.first.click()
    expect(approvals).to_have_count(0)
    expect(vitals).to_contain_text("63")
    expect(vitals).to_contain_text("47")
    choose_tool(phone, "掷骰")
    for name, attribute in (("san", "SAN"), ("luck", "幸运")):
        with phone.expect_response(
            lambda r: r.url.endswith("/action") and r.request.method == "POST"
        ) as roll:
            phone.get_by_test_id("coc-quick-" + name).click()
        assert roll.value.ok
        data = roll.value.request.post_data_json["data"]
        assert (
            data["system"] == "coc" and data["attribute"] == attribute and data["card"]
        )
    choose_tool(page, "场景")
    board = page.get_by_test_id("panel-scenes")
    button(board, "+ 白板").click()
    page.get_by_label("场景名称").fill("星期四的时间线")
    button(page.get_by_role("dialog"), "创建").click()
    expect(board).to_contain_text("星期四的时间线")
    choose_tool(phone, "场景")
    expect(phone.get_by_test_id("panel-scenes")).to_contain_text("星期四的时间线")
    choose_tool(phone, "记录")
    choose_tool(page, "团务")
    studio = page.get_by_test_id("panel-studio")
    expect(studio).to_contain_text("楼梯下的密室")
    expect(studio.get_by_test_id("studio-settings-card")).to_be_visible()
    expect(button(studio, "配对码")).to_have_count(0)
    button(studio, "设置").click()
    dialog = page.get_by_role("dialog", name="管理席位 · 望舒")
    expect(dialog).not_to_contain_text("null")
    dialog.get_by_label("角色身份").select_option("assistant")
    expect(dialog.get_by_text("副 KP 细粒度权限")).to_be_visible()
    button(dialog, "取消").click()
    choose_tool(page, "记录")


def room_channels(page, phone):
    editor = page.get_by_test_id("composer-input")
    editor.fill("场内草稿")
    button(page, "场外").click()
    expect(editor).to_have_value("")
    editor.fill("场外草稿")
    button(page, "场内").click()
    expect(editor).to_have_value("场内草稿")
    button(page, "场外").click()
    expect(editor).to_have_value("场外草稿")
    sent = speak(page, "今晚的时间够用吗？")
    assert sent["data"]["channel"] == "ooc"
    button(phone, "场外").click()
    expect(phone.get_by_test_id("main-timeline")).to_contain_text("时间够用吗")
    button(page, "新建私聊").click()
    dialog = page.get_by_role("dialog")
    dialog.get_by_label("频道名称").fill("两人商议")
    dialog.get_by_label("阿梨", exact=True).check()
    button(dialog, "创建私聊").click()
    chooser = page.get_by_label("私聊和终端")
    expect(chooser).to_have_value(re.compile("^dm/"))
    channel = chooser.input_value()
    msg = "这张纸条只给你看。"
    sent = speak(page, msg)
    assert sent["data"]["channel"] == channel
    expect(phone.get_by_test_id("main-timeline")).not_to_contain_text(msg)
    phone.get_by_label("私聊和终端").select_option(channel)
    expect(phone.get_by_test_id("main-timeline")).to_contain_text(msg)
    button(page, "场内").click()
    button(phone, "场内").click()
    expect(editor).to_have_value("场内草稿")
    expect(page.get_by_test_id("main-timeline")).not_to_contain_text(msg)
    # An IME confirmation must not submit an unfinished line.
    editor.dispatch_event("compositionstart")
    editor.press("Enter")
    editor.dispatch_event("compositionend")
    expect(editor).to_have_value(re.compile("^场内草稿"))
    editor.fill("")


def switching(page, base, room_hash, title):
    for version, label in (("classic", "/"), ("v3", "/v3/")):
        link = page.get_by_test_id("ui-switch-" + version)
        assert link.get_attribute("href").endswith(room_hash)
        link.click()
        page.wait_for_url(
            re.compile(
                re.escape(label) + r"(\?ui=classic)?" + re.escape(room_hash) + r"$"
            )
        )
        expect(page.get_by_test_id("ui-switch-" + version)).to_have_attribute(
            "aria-current", "page"
        )
        assert page.evaluate("location.hash") == room_hash
        assert page.evaluate("localStorage.getItem('loreport_ui_version')") == version
        if version == "classic":
            expect(page.locator("[data-room-name]")).to_have_text(title)
        else:
            expect(page.get_by_role("heading", name=title)).to_be_visible()
    page.evaluate("localStorage.setItem('loreport_ui_version', 'v2')")
    for path in ("", "?ui=v2", "v2/", "v2/index.html?room=" + room_hash.split("/")[-1]):
        if path:
            page.evaluate("localStorage.setItem('loreport_ui_version', 'classic')")
        page.goto(base + path + ("" if "room=" in path else room_hash))
        expect(page.get_by_role("heading", name=title)).to_be_visible()
        assert page.evaluate("location.pathname") == "/v3/"
        assert page.evaluate("location.hash") == room_hash
        if not path or path.startswith("?"):
            assert page.evaluate("localStorage.getItem('loreport_ui_version')") == "v3"
    page.goto(base + "v3/?ui=v3&room=" + room_hash.split("/")[-1])
    expect(page.get_by_role("heading", name=title)).to_be_visible()
    assert page.evaluate("location.hash") == room_hash
    page.get_by_role("link", name="返回战役大厅").click()
    expect(page.get_by_role("link", name="打开战役 " + title)).to_be_visible()
    assert "room=" not in page.url


def more_rules(base, page, original_seat, room_hash):
    original = page.context.new_page()
    original.goto(base + "v3/" + room_hash)
    original.get_by_label("私聊和终端").select_option("terminal/" + original_seat)
    editor = original.get_by_test_id("composer-input")
    expect(editor).to_be_enabled()
    button(page, "创建战役").click()
    create_game(page, "赤铜城堡", "D&D")
    expect(page.get_by_test_id("dnd-adv-bar")).to_be_visible()
    expect(page.get_by_test_id("coc-quick-san")).to_have_count(0)
    choose_tool(page, "战斗")
    expect(page.get_by_test_id("panel-combat")).to_contain_text("先攻表为空")
    expect(page.get_by_test_id("panel-combat")).not_to_contain_text("null")
    button(page.get_by_role("complementary", name="本桌成员"), "带 AI 入桌").click()
    dialog = page.get_by_role("dialog", name="带 AI 入桌")
    button(dialog, "选入").click()
    expect(dialog).to_contain_text("失踪的星期四")
    dialog.get_by_label("新席位职能").select_option("kp")
    button(dialog, "确认派入").click()
    expect(page.locator(".party-list .companion")).to_contain_text("主 KP")
    expect(editor).to_be_disabled()
    expect(original.get_by_role("button", name="控制请求")).to_have_count(0)
    original.close()
    page.get_by_role("link", name="返回战役大厅").click()
    button(page, "创建战役").click()
    create_game(page, "浮空群岛", "自定义", "六面骰房规")
    assert snapshot(page, base)["settings"]["rule"] == "六面骰房规"
    expect(page.get_by_test_id("custom-dice-mode-generic")).to_be_visible()
    for mode in ("coc", "dnd", "generic"):
        page.get_by_test_id("custom-dice-mode-" + mode).click()
    page.get_by_role("link", name="返回战役大厅").click()
    expect(page.get_by_role("article")).to_have_count(3)
    button(page, "已封存").click()
    expect(page.get_by_role("article")).to_have_count(0)
    button(page, "清除筛选").click()
    button(page, "列表视图").click()
    page.get_by_label("搜索战役").fill("星期四")
    expect(page.get_by_role("article")).to_have_count(1)
    button(page, "带 AI 入桌").click()
    button(dialog, "选入").click()
    expect(dialog).to_contain_text("恢复原来的席位")
    button(dialog, "确认派入").click()
    expect(dialog).to_have_count(0)
    agent = page.request.get(base + "api/agents").json()["agents"][0]
    assert agent["activeSeat"] == original_seat and agent["role"] == "pl"
    page.get_by_role("link", name="我的 AI").click()
    expect(page.locator("[data-agent-status]")).to_contain_text("失踪的星期四")
    page.get_by_role("link", name="战役大厅").click()
    button(page, "团友闲聊").click()
    expect(button(page, "场外")).to_have_attribute("aria-pressed", "true")
    expect(button(page, "场内")).to_have_count(0)
    expect(button(page, "掷骰")).to_have_count(0)
    page.get_by_role("link", name="返回战役大厅").click()


def acceptance(base, browser, screenshots=None):
    ctx = browser.new_context(viewport={"width": 1440, "height": 900})
    mobile = browser.new_context(
        viewport={"width": 390, "height": 844},
        is_mobile=True,
        has_touch=True,
        reduced_motion="reduce",
    )
    page, phone = ctx.new_page(), mobile.new_page()
    sizes = [
        (320, 568),
        (390, 844),
        (768, 1024),
        (844, 390),
        (921, 720),
        (1024, 768),
        (1191, 800),
        (1440, 900),
    ]
    errors = []
    writes = []

    def observe(tab):
        tab.set_default_timeout(6500)
        tab.on("pageerror", lambda e: errors.append(str(e)))
        tab.on(
            "response",
            lambda r: (
                errors.append((r.status, urlsplit(r.url).path))
                if r.status >= 400
                else None
            ),
        )
        tab.on(
            "request",
            lambda req: (
                writes.append(urlsplit(req.url).path) if req.method == "POST" else None
            ),
        )

    def capture(tab, name):
        if screenshots:
            screenshots.mkdir(exist_ok=True, parents=True)
            tab.evaluate("document.fonts.ready")
            tab.evaluate("Promise.all([...document.images].map(img=>img.decode()))")
            tab.screenshot(path=screenshots / (name + ".png"), animations="disabled")

    try:
        redirect = ctx.request.get(base + "v3?from=table", max_redirects=0)
        assert (
            redirect.status == 302 and redirect.headers["location"] == "/v3/?from=table"
        )
        for tab in (page, phone):
            observe(tab)
            tab.goto(base + "v3/")
            expect(button(tab, "CoC")).to_have_attribute("aria-pressed", "true")
            expect(tab.get_by_test_id("ui-switch-v3")).to_have_attribute(
                "aria-current", "page"
            )
            expect(tab.get_by_test_id("ui-switch-classic")).to_be_visible()
            expect(tab.get_by_test_id("ui-switch-v2")).to_have_count(0)
            capture(tab, "welcome" if tab is page else "welcome-mobile")
            for mode, filename in (
                ("D&D", "dragon"),
                ("自定义", "airship"),
                ("CoC", "office"),
            ):
                button(tab, mode).click()
                tab.locator(f'.piece img[src$="{filename}.webp"]').evaluate(
                    "el => el.decode()"
                )
            trial(tab)
        assert not writes, writes
        check_layout(page, sizes)
        print("Public entry, rule choices, local trial and replay passed.", flush=True)
        button(page, "创建战役").click()
        register(page, "林深")
        dialog = page.get_by_role("dialog")
        expect(button(dialog, "CoC")).to_have_attribute("aria-pressed", "true")
        capture(page, "create")
        title = "失踪的星期四"
        create_game(page, title, "CoC")
        room_hash = page.evaluate("location.hash")
        view = snapshot(page, base)
        assert (
            view["ruleset"] == "coc"
            and not view["modules"]
            and not view["events"]
            and len(view["seats"]) == 1
        )
        expect(button(page, "战斗")).to_be_visible()
        capture(page, "fresh-room")
        button(page, "写入剧本").click()
        dialog.get_by_label("名称", exact=True).fill("楼梯下的密室")
        secret = "仅主持人可见的地下室线索"
        dialog.get_by_label("正文 / 模板备注").fill(secret)
        button(dialog, "保存").click()
        expect(dialog).to_have_count(0)
        assert snapshot(page, base)["modules"][0]["text"] == secret
        button(page, "邀请团友").click()
        invite = dialog.locator("code").inner_text()
        page.keyboard.press("Escape")
        button(phone, "凭码加入").click()
        register(phone, "阿梨")
        phone.get_by_role("dialog").get_by_label("邀请码").fill(invite)
        button(phone, "加入战役").click()
        expect(phone.get_by_role("heading", name=title)).to_be_visible()
        assert not snapshot(phone, base)["modules"]
        expect(phone.locator("body")).not_to_contain_text(secret)
        expect(page.locator(".party-list li")).to_have_count(2)
        expect(phone.get_by_test_id("main-timeline")).to_be_visible()
        capture(phone, "fresh-room-mobile")
        speak(page, "楼道里很静，深处突然传来一连串敲击声。")
        expect(phone.get_by_test_id("main-timeline")).to_contain_text("敲击声")
        speak(phone, "我蹲下来，把耳朵贴近木地板。")
        expect(page.get_by_test_id("main-timeline")).to_contain_text("木地板")
        print(
            "Own CoC room, host-only module, invite and two human seats passed.",
            flush=True,
        )
        original_seat = companions(base, page, phone)
        capture(page, "party")
        capture(phone, "party-mobile")
        print(
            "Assigned a personal AI, verified the offline seat, paired a scripted peer and received its same-channel reply.",
            flush=True,
        )

        coc_tools(page, phone)
        room_channels(page, phone)
        check_layout(page, sizes)
        print(
            "CoC rolls and investigator card, board, AI settings, drafts and private chat passed.",
            flush=True,
        )
        switching(page, base, room_hash, title)
        more_rules(base, page, original_seat, room_hash)
        print(
            "UI handoff, D&D, custom rules, return assignment, filters and lounge passed.",
            flush=True,
        )
        check_layout(page, sizes)
        capture(page, "lobby")
        button(page, "我的账号").click()
        button(page, "退出登录").click()
        expect(page.get_by_role("button", name="登录 / 注册")).to_be_visible()
        assert ctx.request.get(base + "api/me").json()["user"] is None

        assert not errors, errors
    finally:
        mobile.close()
        ctx.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--screenshots", type=Path)
    args = parser.parse_args()
    with local_server() as base, sync_playwright() as playwright:
        browser = launch_browser(playwright)
        try:
            print("Browser", browser.version, flush=True)
            acceptance(base, browser, args.screenshots)
        finally:
            browser.close()
    print("V3 desktop and mobile browser acceptance passed.")
