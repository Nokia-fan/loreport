"""Agent pairing UX with a temporary service and installed Chrome."""

import re
from time import time
from urllib.parse import urlsplit
from uuid import uuid4

from playwright.sync_api import expect, sync_playwright

from browser_acceptance import isolate_clipboard, local_server, register, verify_width


def create_room(page, name):
    page.get_by_label("房间名称").fill(name)
    page.locator("#create-form").get_by_role("button", name="创建房间").click()
    expect(page.locator("[data-room-name]")).to_have_text(name)


def add_ai(page, name):
    page.get_by_role("button", name="挂载 AI 席位").click()
    page.get_by_label("席位名称").fill(name)
    page.get_by_role("button", name="创建 AI 席位", exact=True).click()


def shorten_window(route):
    response = route.fetch()
    result = response.json()
    assert 590 < result["expiresAt"] / 1000 - time() <= 600
    result["expiresAt"] = round(time() * 1000) + 1000
    route.fulfill(response=response, json=result)


def step_through_pairing(base, browser):
    origin = base.rstrip("/")
    localhost = base.replace("127.0.0.1", "localhost")
    host_context = browser.new_context()
    isolate_clipboard(host_context)
    host = host_context.new_page()
    player = browser.new_page()
    errors = []
    host.on("pageerror", lambda error: errors.append(str(error)))
    register(host, localhost, "配对主持")
    register(player, localhost, "配对玩家")
    create_room(host, "配对验收")
    room_path = f"{localhost}api/rooms/{host.url.rsplit('/', 1)[-1]}"
    host.get_by_role("button", name="邀请", exact=True).click()
    invitation = host.get_by_role("dialog", name="邀请同桌")
    expect(invitation).to_contain_text(localhost.rstrip("/"))
    expect(invitation).to_contain_text("仅限同一台机器访问")
    invite = host.locator(".room-credential").input_value()
    invitation.get_by_role("button", name="复制邀请码").click()
    assert host.evaluate("navigator.clipboard.readText()") == invite
    host.get_by_role("button", name="关闭", exact=True).click()
    player.get_by_label("邀请信息").fill(invite)
    player.get_by_role("button", name="加入房间").click()
    expect(player.locator("[data-room-name]")).to_have_text("配对验收")
    with local_server() as wrong_site:
        wrong_page = browser.new_page()
        register(wrong_page, wrong_site, "另一站团友")
        wrong_page.get_by_label("邀请信息").fill(invite)
        wrong_page.get_by_role("button", name="加入房间").click()
        expect(wrong_page.locator("#notices")).to_contain_text("无效的邀请码")
        wrong_page.close()

    creation_ids = []
    pairing_ids = []

    def lose_responses(route):
        body = route.request.post_data_json
        response = route.fetch()
        if body.get("op") == "seat.add":
            creation_ids.append(body["id"])
            assert response.ok
            if len(creation_ids) <= 2:
                route.abort()
                return
            assert "credential" not in response.json()
        elif body.get("op") == "seat.pair":
            pairing_ids.append(body["id"])
            assert response.ok
            if len(pairing_ids) == 1:
                route.abort()
                return
            if len(pairing_ids) == 2:
                assert "code" not in response.json()
        route.fulfill(response=response)

    host.route(f"{room_path}/action", lose_responses)
    expect(host.get_by_role("link", name="从「我的 AI」派入本桌（推荐）")).to_have_attribute("href", "/#agents")
    add_ai(host, "独立席位")
    expect(host.get_by_text("暂未确认创建结果", exact=False)).to_be_visible()
    expect(host.get_by_label("席位名称")).to_be_disabled()
    host.get_by_role("button", name="继续创建 AI 席位").click()
    pairing = host.get_by_role("dialog", name="连接 Agent")
    expect(pairing.get_by_role("status")).to_contain_text("本次未取得有效配对码")
    expect(pairing.get_by_role("button", name="查看接入凭证")).to_have_count(0)
    assert len(creation_ids) == 3 and len(set(creation_ids)) == 1
    assert len(pairing_ids) == 2 and len(set(pairing_ids)) == 1
    seats = host_context.request.get(room_path).json()["seats"]
    assert sum(seat["name"] == "独立席位" for seat in seats) == 1

    host.evaluate("Date.now = (() => { const now = Date.now; return () => now() + 660000; })()")
    pairing.get_by_role("button", name="生成新配对码").click()
    instructions = pairing.get_by_role("textbox", name="发给 Agent 的接入文字")
    message = instructions.input_value()
    assert pairing_ids[2] != pairing_ids[1]
    guide = f"{origin}/agent/setup.md"
    assert f"接入指南：{guide}\n站点地址：{origin}\n" in message
    assert "同一台机器" in message
    match = re.search(r"^一次性配对码：([A-Za-z0-9_-]{43})$", message, re.M)
    assert match
    code = match[1]
    assert not urlsplit(guide).query and message.count(code) == 1
    assert host_context.request.get(guide).ok
    assert "仅用于本桌" in message and "手动接单" in message
    verify_width(host, 320)
    copy = pairing.get_by_role("button", name="复制给 Agent")
    assert pairing.evaluate("dialog => dialog.scrollWidth === dialog.clientWidth")
    copy.click()
    expect(host.locator("#notices")).to_have_text("已复制接入文字，可以粘贴给 Agent。")
    clipboard = host.evaluate("navigator.clipboard.readText()")
    assert clipboard.splitlines() == message.splitlines()
    host.evaluate("Object.defineProperty(navigator, 'clipboard', {value: undefined})")
    copy.click()
    assert instructions.evaluate(
        "field => field.selectionStart === 0 && field.selectionEnd === field.value.length"
    )

    player.locator("[data-members]").get_by_role("button", name="独立席位").click()
    other_seat = player.get_by_role("dialog", name="独立席位")
    expect(other_seat.get_by_role("button", name="连接 Agent")).to_have_count(0)
    expect(other_seat.get_by_role("button", name="重置接入凭证")).to_have_count(0)
    player.close()

    redeem = f"{origin}/api/bridge/redeem"
    response = host_context.request.post(redeem, data={"code": code})
    assert response.ok and len(response.json()["credential"]) > 30
    assert not host_context.request.post(redeem, data={"code": code}).ok
    pairing.get_by_role("button", name="完成").click()
    host.unroute(f"{room_path}/action")

    host.route(f"{room_path}/action", shorten_window, times=1)
    host.locator("[data-members]").get_by_role("button", name="独立席位").click()
    host.get_by_role("dialog", name="独立席位").get_by_role(
        "button", name="连接 Agent"
    ).click()
    expect(copy).to_be_visible()
    expect(pairing.get_by_role("status")).to_contain_text("配对码已过期")
    expect(copy).to_have_count(0)
    expect(instructions).to_have_count(0)
    pairing.get_by_role("button", name="生成新配对码").click()
    expect(copy).to_be_visible()
    assert code not in instructions.input_value()
    pairing.get_by_role("button", name="完成").click()
    host.get_by_role("link", name="从「我的 AI」派入本桌（推荐）").click()
    expect(host.get_by_role("heading", name="我的 AI", exact=True)).to_be_visible()
    assert urlsplit(host.url).fragment == "agents"
    assert not errors, errors
    host_context.close()


def remote_http(base, browser):
    # Chrome maps this hostname to the local fixture.
    remote = base.replace("127.0.0.1", "loreport.test")
    page = browser.new_page()
    register(page, remote, "HTTP 验收")
    create_room(page, "HTTP 限制")
    page.get_by_role("button", name="邀请", exact=True).click()
    invitation = page.get_by_role("dialog", name="邀请同桌")
    expect(invitation).to_contain_text(remote.rstrip("/"))
    expect(invitation).to_contain_text("同一幕间站点")
    invitation.get_by_role("button", name="关闭", exact=True).click()
    add_ai(page, "手动席位")
    pairing = page.get_by_role("dialog", name="连接 Agent")
    expect(pairing.get_by_role("status")).to_contain_text("HTTPS")
    expect(pairing.get_by_role("button", name="复制给 Agent")).to_have_count(0)
    expect(pairing.get_by_role("button", name="生成配对码")).to_have_count(0)
    pairing.get_by_role("button", name="查看接入凭证").click()
    manual = page.get_by_role("dialog", name="AI 接入凭证").locator("textarea")
    assert len(manual.input_value()) > 30
    page.close()


def moving_mentions(base, browser):
    """Delay entry until the real UI has sent the first @ and seen the receipt."""
    for route in ("", "v2/", "v3/"):
        page = browser.new_page(viewport={"width": 1440, "height": 950})
        register(page, base, "换桌" + (route or "经典"))
        api = page.request
        rid = api.post(base + "api/rooms", data={"name": "等候室"}).json()["id"]
        agent = api.post(base + "api/agents", data={"name": "纸船", "requestId": str(uuid4())}).json()
        path = base + "api/agents/" + agent["id"]
        enter = bridge_enter(base, api, agent)
        enter()
        moved = api.post(path + "/room", data={"room": rid}).json()
        assert moved["connecting"] and not moved["online"]
        page.goto(base + route + "#room/" + rid)
        message = "@纸船 第一次点名"
        if not route:
            editor = page.locator('[data-form="chat"] textarea')
            editor.fill(message)
            editor.press("Enter")
        else:
            page.get_by_test_id("composer-input").fill(message)
            page.get_by_test_id("composer-send").click()
        expect(page.get_by_text("系统已暂存请求", exact=False).first).to_be_visible()
        if route == "v2/":
            page.get_by_test_id("idle-chat-input").fill("@纸船 不覆盖前一条")
            page.get_by_test_id("idle-chat-send").click()
            expect(page.get_by_text("已经在等上一条点名", exact=False)).to_be_visible()
        lease = enter()
        state = api.get(base + "api/bridge/state", headers={"Authorization": "Bearer " + lease}).json()
        assert [job["text"] for job in state["jobs"]] == [message]
        page.close()


def room_variants(base, browser):
    context = browser.new_context(viewport={"width": 1440, "height": 950})
    isolate_clipboard(context)
    page = context.new_page()
    page.add_init_script(
        "Date.now = (() => { const now = Date.now; return () => now() - 660000; })();"
    )
    register(page, base, "三版邀请主持")
    create_room(page, "旧席位和邀请")
    fragment = urlsplit(page.url).fragment
    room_path = base + "api/rooms/" + fragment.rsplit("/", 1)[-1]
    expected_invite = page.request.get(room_path).json()["invite"]

    for version in ("v2", "v3"):
        page.goto(f"{base}{version}/#{fragment}")
        if version == "v2":
            page.get_by_test_id("copy-invite-btn").click()
        else:
            page.get_by_role("button", name="邀请团友", exact=True).click()
        invite = page.get_by_role("dialog", name="邀请团友")
        expect(invite).to_contain_text(base.rstrip("/"))
        expect(invite).to_contain_text("仅限同一台机器访问")
        expect(invite.get_by_text(expected_invite, exact=True)).to_be_visible()
        verify_width(page, 320)
        assert invite.evaluate("dialog => dialog.scrollWidth === dialog.clientWidth")
        invite.get_by_role("button", name="复制邀请码").click()
        assert page.evaluate("navigator.clipboard.readText()") == expected_invite
        page.keyboard.press("Escape")
        page.set_viewport_size({"width": 1440, "height": 950})
        if version == "v2":
            page.get_by_test_id("right-tab-studio").click()
        else:
            page.get_by_role("navigation", name="桌上工具").get_by_role("button", name="团务").click()
        studio = page.get_by_test_id("panel-studio")
        studio.get_by_role("button", name="仅本桌 AI").click()
        legacy = page.get_by_role("dialog", name="添加 AI 席位 · 仅本桌")
        expect(legacy).to_contain_text("默认需要手动接单")
        expect(legacy.get_by_role("link", name="大厅的「我的 AI」")).to_have_attribute(
            "href", "/v2/#agents" if version == "v2" else "#agents"
        )
        name = f"旧席位 {version}"
        legacy.get_by_label("AI 名称").fill(name)
        legacy.get_by_role("button", name="创建 AI 席位").click()
        created = page.get_by_role("dialog", name=f"AI 席位已创建 · {name}")
        created.get_by_role("button", name="关闭", exact=True).click()
        page.route(f"{room_path}/action", shorten_window, times=1)
        studio.locator(".archive-item").filter(has_text=name).get_by_role("button", name="配对码", exact=True).click()
        pairing = page.get_by_role("dialog", name=f"签发一次性配对码 · {name}")
        expect(pairing).to_contain_text("默认需要手动接单")
        expect(pairing.get_by_role("button", name="复制接入文案")).to_be_visible()
        expect(pairing.get_by_role("status")).to_contain_text("配对码已过期")
        expect(pairing.get_by_role("button", name="复制接入文案")).to_have_count(0)
        pairing.get_by_role("button", name="关闭", exact=True).click()

    context.close()


def bridge_enter(base, api, agent):
    path = base + "api/agents/" + agent["id"]
    issued = api.post(path + "/pair", data={"requestId": str(uuid4())})
    assert issued.ok, issued.text()
    paired = api.post(base + "api/bridge/agent-pair", data={"code": issued.json()["code"]})
    assert paired.ok, paired.text()
    headers = {"Authorization": "Bearer " + paired.json()["token"]}

    def enter():
        target = api.get(base + "api/bridge/agent-target", headers=headers).json()["target"]
        response = api.post(
            base + "api/bridge/agent-enter", headers=headers,
            data={**target, "manifest": target},
        )
        assert response.ok, response.text()
        return response.json()["lease"]

    return enter


def bring_agents(base, browser):
    for version in ("v2", "v3"):
        page = browser.new_page(viewport={"width": 1440, "height": 950})
        register(page, base, "派入" + version)
        api = page.request
        rid = api.post(base + "api/rooms", data={"name": "派入验收"}).json()["id"]
        specs = (
            ("正在值班的 AI", "在线"),
            ("正在换桌的 AI", "连接中"),
            ("暂时离线的 AI", "离线"),
            ("尚未连接的 AI", "未连接"),
        )
        for name, expected in specs:
            agent = api.post(base + "api/agents", data={
                "name": name, "requestId": str(uuid4())
            }).json()
            if expected == "未连接":
                continue
            enter = bridge_enter(base, api, agent)
            if expected != "离线":
                enter()
            if expected == "连接中":
                response = api.post(
                    base + "api/agents/" + agent["id"] + "/room", data={"room": rid}
                )
                assert response.ok and response.json()["connecting"], response.text()
        page.goto(f"{base}{version}/#room/{rid}")
        if version == "v2":
            page.get_by_test_id("right-tab-studio").click()
            scope = page.get_by_test_id("panel-studio")
            row_class = ".archive-item"
        else:
            scope = page.get_by_role("complementary", name="本桌成员")
            row_class = ".guest-row"
        scope.get_by_role("button", name="带 AI 入桌").click()
        dispatch = page.get_by_role("dialog", name=re.compile("带 AI 入桌"))
        for name, label in specs:
            row = dispatch.locator(row_class).filter(has_text=name)
            expect(row).to_contain_text(label + " ·")
        unpaired = dispatch.locator(row_class).filter(has_text="尚未连接的 AI")
        if version == "v2":
            unpaired.get_by_role("button", name="派入本桌").click()
        else:
            unpaired.get_by_role("button", name="选入").click()
            expect(dispatch).to_contain_text("入席后还需在「我的 AI」连接 Agent")
            dispatch.get_by_role("button", name="确认派入").click()
        expect(page.locator("#toast-layer")).to_contain_text("请先连接 Agent")
        page.close()


def private_thread_mentions(base, browser):
    page = browser.new_page(viewport={"width": 1440, "height": 950})
    register(page, base, "私聊主持")
    api = page.request
    rid = api.post(base + "api/rooms", data={"name": "密室"}).json()["id"]
    account = api.post(base + "api/agents", data={
        "name": "旅伴", "requestId": str(uuid4())
    }).json()
    action = f"{base}api/rooms/{rid}/action"
    moved = api.post(base + "api/agents/" + account["id"] + "/room", data={"room": rid})
    assert moved.ok, moved.text()
    first_message = "@旅伴 这里有一封信"
    page.goto(f"{base}v2/#room/{rid}")
    page.get_by_test_id("new-dm-btn").click()
    dialog = page.get_by_role("dialog", name="发起私聊频道")
    dialog.get_by_role("checkbox", name=re.compile("^旅伴")).check()
    dialog.get_by_placeholder("如 密室商议").fill("密谈")
    dialog.get_by_placeholder("首条私聊消息（可选）").fill(first_message)
    with page.expect_response(action) as receipt:
        dialog.get_by_role("button", name="创建私聊").click()
    assert receipt.value.ok, receipt.value.text()
    expect(page.get_by_text(first_message, exact=True)).to_be_visible()
    expect(page.locator("#toast-layer")).to_contain_text("旅伴 未收到点名，尚未在线")
    page.close()


if __name__ == "__main__":
    with local_server() as base, sync_playwright() as playwright:
        browser = playwright.chromium.launch(
            channel="chrome",
            args=[
                "--host-resolver-rules=MAP loreport.test 127.0.0.1",
                "--no-proxy-server",
            ],
        )
        step_through_pairing(base, browser)
        remote_http(base, browser)
        room_variants(base, browser)
        moving_mentions(base, browser)
        bring_agents(base, browser)
        private_thread_mentions(base, browser)
        browser.close()
        print("Chrome Agent onboarding acceptance passed")
