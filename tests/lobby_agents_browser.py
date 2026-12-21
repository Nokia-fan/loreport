"""Account-level AI workflow in Chrome with an isolated SQLite database."""

import re
from contextlib import suppress
from uuid import uuid4

from playwright.sync_api import Error, expect, sync_playwright

from browser_acceptance import create_room, isolate_clipboard, local_server, open_tool, register, send, verify_width


def pair_dialog(page, name):
    dialog = page.get_by_role("dialog", name=f"连接 Agent · {name}")
    expect(dialog.get_by_role("button", name="复制给 Agent")).to_be_visible()
    return dialog


def read_code(dialog, base):
    field = dialog.get_by_role("textbox", name="发给 Agent 的接入文字")
    message = field.input_value()
    assert f"接入指南：{base}agent/setup.md\n站点地址：{base.rstrip('/')}\n" in message
    assert "同一台机器" in message
    match = re.search(r"^一次性配对码：(a1_[A-Za-z0-9_-]{43})$", message, re.M)
    assert match
    return match[1], message


def exercise_standby(page, context, room_action, move_url, seat_id):
    terminal = page.get_by_label("私聊和终端")
    terminal.select_option(f"terminal/{seat_id}")
    send(page, "离桌前的终端记录")
    control = page.get_by_role("button", name="控制请求")
    control.click()
    control_dialog = page.get_by_role("dialog", name="发送 AI 终端控制请求")
    expect(control_dialog).to_be_visible()
    expect(terminal).to_have_value(f"terminal/{seat_id}")
    assert context.request.post(move_url, data={"room": "lounge"}).ok
    expect(control_dialog).to_have_count(0)
    expect(terminal).to_have_value(f"terminal/{seat_id}")
    expect(page.get_by_test_id("composer-input")).to_be_disabled()
    expect(page.get_by_test_id("composer-input")).to_have_attribute("placeholder", re.compile("只能查阅终端记录"))
    expect(page.get_by_test_id("main-timeline")).to_contain_text("离桌前的终端记录")
    expect(control).to_be_hidden()
    seat_row = page.get_by_test_id("panel-studio").locator(".archive-item").filter(has_text="候鸟")
    expect(seat_row).to_be_visible()
    expect(seat_row.get_by_role("button", name="唤醒")).to_have_count(0)
    actor_id = context.request.get(room_action.removesuffix("/action")).json()["me"][
        "id"
    ]
    result = context.request.post(
        room_action,
        data={
            "op": "thread.create",
            "data": {"name": "离桌私聊", "members": [actor_id, seat_id]},
            "id": str(uuid4()),
        },
    )
    assert result.ok
    expect(terminal.locator("option").filter(has_text="离桌私聊")).to_have_count(1)
    terminal.select_option(terminal.locator("option").filter(has_text="离桌私聊").get_attribute("value"))
    send(page, "AI 离桌期间仍可留下私聊消息")
    expect(control).to_have_count(0)
    page.get_by_role("button", name="场外", exact=True).click()
    send(page, "AI 离桌期间也可继续场外交流")


def exercise_lobby(base, browser):
    context = browser.new_context(
        viewport={"width": 1440, "height": 900},
    )
    isolate_clipboard(context)
    page = context.new_page()
    page.set_default_timeout(10000)
    errors = []
    page.on("pageerror", lambda error: errors.append(str(error)))
    register(page, base, "大厅验收")
    create_room(page, "鸦港战役")
    room_id = page.url.rsplit("/", 1)[-1]
    room_url = f"{base}api/rooms/{room_id}"
    room_action = f"{room_url}/action"
    page.get_by_role("link", name="返回战役大厅").click()
    page.get_by_role("link", name="我的 AI").click()

    panel = page.get_by_role("region", name="我的 AI")
    name = panel.get_by_role("textbox", name="AI 名称")
    name.fill("候鸟")
    panel.get_by_role("button", name="登记 AI").click()
    dialog = pair_dialog(page, "候鸟")
    code, message = read_code(dialog, base)
    assert "BUNDLE detect" in message and "wake-status" in message and "doctor" in message
    assert "当前会话模型" in message and "--wake-model" in message
    assert "--wake-agent" not in message and "qq-link" not in message
    expect(dialog.get_by_label("选择宿主")).to_have_value("auto")
    dialog.get_by_role("button", name="复制给 Agent").click()
    expect(page.locator("#toast-layer")).to_contain_text("已复制接入文字，可以粘贴给 Agent。")
    assert (
        page.evaluate("navigator.clipboard.readText()").splitlines()
        == message.splitlines()
    )
    verify_width(page, 320)
    assert dialog.evaluate("el => el.scrollWidth === el.clientWidth")
    page.evaluate("Object.defineProperty(navigator, 'clipboard', {value: undefined})")
    dialog.get_by_role("button", name="复制给 Agent").click()
    field = dialog.get_by_role("textbox", name="发给 Agent 的接入文字")
    assert field.evaluate(
        "el => el.selectionStart === 0 && el.selectionEnd === el.value.length"
    )
    dialog.get_by_role("button", name="完成").click()
    expect(field).to_have_count(0)

    new_agent = panel.locator("[data-agent]")
    expect(new_agent.locator("[data-agent-status]")).to_have_text("离线 · 团友闲聊")
    target = new_agent.get_by_label("目标房间")
    move = new_agent.get_by_role("button", name="派往房间")
    expect(target).to_have_value("lounge")
    target.select_option(room_id)
    new_agent.get_by_label("新席位的跑团职能").select_option("assistant")
    move.click()
    expect(new_agent.locator("[data-agent-status]")).to_have_text(
        "离线 · 鸦港战役 · 副主持"
    )
    rows = context.request.get(f"{base}api/agents").json()["agents"]
    new_id = rows[0]["id"]
    assert rows[0]["activeRoom"] == room_id
    url = f"{base}api/bridge/agent-pair"
    response = context.request.post(url, data={"code": code})
    assert response.ok
    assert not context.request.post(url, data={"code": code}).ok
    headers = {"Authorization": f"Bearer {response.json()['token']}"}
    target_url = f"{base}api/bridge/agent-target"
    assignment = context.request.get(target_url, headers=headers).json()["target"]
    entered = context.request.post(
        f"{base}api/bridge/agent-enter",
        headers=headers,
        data={
            **assignment,
            "manifest": assignment,
        },
    )
    assert entered.ok
    expect(new_agent.locator("[data-agent-status]")).to_have_text(
        "在线 · 鸦港战役 · 副主持",
        timeout=7000,
    )
    new_agent.get_by_role("button", name="配置点名唤醒").click()
    wake = page.get_by_role("dialog", name="点名唤醒 · 候鸟")
    instructions = wake.get_by_role("textbox", name="点名唤醒配置文字").input_value()
    assert new_id in instructions and f"{base}agent/setup.md" in instructions
    assert "当前会话模型" in instructions and "--wake-model" in instructions
    assert "一次性配对码：" not in instructions
    expect(wake.get_by_role("button", name="生成新配对码")).to_have_count(0)
    wake.get_by_role("button", name="完成").click()
    assert context.request.get(target_url, headers=headers).ok

    new_agent.get_by_role("button", name="连接 QQ 会话").click()
    qq = page.get_by_role("dialog", name="连接 QQ 会话 · 候鸟")
    number = qq.get_by_label("群号或 QQ 号")
    number.fill("abc")
    expect(qq.get_by_role("button", name="复制本机配置说明")).to_be_disabled()
    number.fill("456")
    setup = qq.get_by_label("DeepSeek QQ Bridge 本机接入说明")
    assert "--conversation group:456" in setup.input_value()
    assert f"--room {room_id} --seat {assignment['seat']}" in setup.input_value()
    qq.get_by_label("QQ 会话类型").select_option("private")
    assert "--conversation private:456" in setup.input_value()
    assert code not in setup.input_value()
    qq.get_by_role("button", name="完成").click()

    verify_width(page, 1440)
    page.get_by_role("link", name="战役大厅").click()
    page.get_by_role("link", name="打开战役 鸦港战役").click()
    expect(page.get_by_role("heading", name="鸦港战役")).to_be_visible()
    open_tool(page, "团务")
    seat_row = page.get_by_test_id("panel-studio").locator(".archive-item").filter(has_text="候鸟")
    expect(seat_row.get_by_role("link", name="管理我的 AI")).to_have_attribute("href", "#agents")
    expect(seat_row.get_by_role("button", name="配对码")).to_have_count(0)
    expect(seat_row.get_by_role("button", name="唤醒")).to_be_enabled()
    move_url = f"{base}api/agents/{new_id}/room"
    exercise_standby(page, context, room_action, move_url, assignment["seat"])
    assert context.request.post(move_url, data={"room": room_id}).ok
    page.once("dialog", lambda prompt: prompt.accept())
    page.get_by_role("button", name="结团封存").click()
    expect(page.get_by_role("button", name="恢复战役")).to_be_visible()
    page.get_by_role("link", name="返回战役大厅").click()
    page.get_by_role("link", name="我的 AI").click()
    new_agent = panel.locator(f'[data-agent="{new_id}"]')
    expect(new_agent.locator("[data-agent-status]")).to_have_text("离线 · 团友闲聊")
    expect(
        new_agent.get_by_label("目标房间").get_by_role("option", name="鸦港战役")
    ).to_have_count(0)
    page.once("dialog", lambda prompt: prompt.accept())
    disconnect = new_agent.get_by_role("button", name="断开设备")
    disconnect.click()
    expect(disconnect).to_have_count(0)
    assert not context.request.get(target_url, headers=headers).ok
    expect(new_agent.locator("[data-agent-status]")).to_have_text("离线 · 团友闲聊")

    page.get_by_role("link", name="战役大厅").click()
    page.get_by_role("link", name="打开战役 鸦港战役").click()
    open_tool(page, "团务")
    page.get_by_role("button", name="恢复战役").click()
    expect(page.get_by_role("button", name="结团封存")).to_be_visible()
    old_seat = context.request.post(
        room_action,
        data={
            "op": "seat.add",
            "data": {"name": "候鸟", "role": "pl"},
            "id": str(uuid4()),
        },
    )
    assert old_seat.ok
    old_seat_id = old_seat.json()["seat"]
    page.get_by_role("link", name="返回战役大厅").click()
    page.get_by_role("link", name="我的 AI").click()
    expect(
        panel.get_by_text("请先结束旧桥接", exact=False)
    ).to_be_visible()
    panel.get_by_role("button", name="认领席位").click()
    dialog = pair_dialog(page, "候鸟")
    expect(dialog.get_by_role("status")).to_contain_text("使用新版安装包连接一次")
    claimed_code, _ = read_code(dialog, base)
    assert claimed_code != code
    expect(panel.get_by_role("button", name="认领席位")).to_have_count(0)
    current = context.request.get(f"{base}api/agents").json()
    assert current["legacy"] == []
    assert len(current["agents"]) == 2 and all(
        agent["name"] == "候鸟" for agent in current["agents"]
    )
    claimed = next(agent for agent in current["agents"] if agent["id"] != new_id)
    room = context.request.get(room_url).json()
    assert (
        next(seat for seat in room["seats"] if seat["id"] == old_seat_id)["agentId"]
        == claimed["id"]
    )

    # Navigating with the pairing dialog open clears the secret from the current page.
    page.evaluate("(roomId) => { location.hash = 'room/' + roomId; }", room_id)
    expect(page.get_by_role("heading", name="鸦港战役")).to_be_visible()
    expect(page.get_by_role("textbox", name="发给 Agent 的接入文字")).to_have_count(0)
    page.get_by_role("link", name="返回战役大厅").click()
    page.get_by_role("link", name="我的 AI").click()
    expect(panel.locator("[data-agent]")).to_have_count(2)
    expect(page.get_by_role("textbox", name="发给 Agent 的接入文字")).to_have_count(0)
    old_agent = panel.locator(f'[data-agent="{claimed["id"]}"]')
    old_agent.get_by_label("目标房间").select_option(room_id)
    old_agent.get_by_label("新席位的跑团职能").select_option("kp")
    old_agent.get_by_role("button", name="派往房间").click()
    expect(old_agent.locator("[data-agent-status]")).to_have_text(
        "离线 · 鸦港战役 · 玩家 PL"
    )
    claim_after_move = context.request.get(f"{base}api/agents").json()["agents"]
    assert (
        next(agent for agent in claim_after_move if agent["id"] == claimed["id"])[
            "activeSeat"
        ]
        == old_seat_id
    )
    old_agent.get_by_label("目标房间").select_option("lounge")
    old_agent.get_by_role("button", name="派往房间").click()
    expect(old_agent.locator("[data-agent-status]")).to_have_text("离线 · 团友闲聊")
    invite = context.request.get(room_url).json()["invite"]
    verify_width(page, 320)

    another_tab = context.new_page()
    another_tab.goto(base + "#agents")
    expect(
        another_tab.get_by_role("region", name="我的 AI").locator("[data-agent]")
    ).to_have_count(2)
    with page.expect_event(
        "requestfinished", predicate=lambda req: req.url.endswith("/pair")
    ):
        new_agent.get_by_role("button", name="连接 Agent").click()
    dialog = pair_dialog(page, "候鸟")
    delayed = []

    def hold_response(route):
        response = route.fetch()
        assert response.ok
        delayed.append((route, response))
        page.evaluate("document.documentElement.dataset.pairResponseHeld = 'true'")

    page.route("**/pair", hold_response, times=1)
    dialog.get_by_role("button", name="生成新配对码").click()
    expect(page.locator("html")).to_have_attribute("data-pair-response-held", "true")
    expect(dialog.get_by_role("status")).to_contain_text("正在生成")
    another_tab.get_by_role("button", name="我的账号").click()
    another_tab.get_by_role("button", name="退出登录").click()
    expect(page.get_by_role("dialog", name="登录幕间")).to_be_visible()
    expect(page.get_by_role("textbox", name="发给 Agent 的接入文字")).to_have_count(0)
    register(another_tab, base, "新账号")
    expect(
        page.get_by_role("region", name="我的 AI").get_by_text(
            "登记并配对一次", exact=False
        )
    ).to_be_visible()
    route, response = delayed.pop()
    with suppress(Error):
        # Chromium may have canceled the intercepted request when the view unmounted.
        route.fulfill(response=response)
    expect(page.locator("[data-agent]")).to_have_count(0)
    expect(page.get_by_role("textbox", name="发给 Agent 的接入文字")).to_have_count(0)

    joined = context.request.post(f"{base}api/join", data={"invite": invite})
    assert joined.ok
    page.reload()
    panel.get_by_role("textbox", name="AI 名称").fill("玩家的 AI")
    panel.get_by_role("button", name="登记 AI").click()
    pair_dialog(page, "玩家的 AI").get_by_role("button", name="完成").click()
    panel.get_by_label("目标房间").select_option(room_id)
    options = panel.get_by_label("新席位的跑团职能").locator("option")
    expect(options).to_have_text(["玩家 PL", "旁观者"])
    assert not errors, errors
    context.close()


def exercise_remote_http(base, browser):
    page = browser.new_page()
    remote = base.replace("127.0.0.1", "loreport.test")
    register(page, remote, "非 HTTPS 验收")
    page.goto(remote + "#agents")
    panel = page.get_by_role("region", name="我的 AI")
    expect(panel.get_by_role("note")).to_contain_text("不能在这里配对")
    panel.get_by_role("textbox", name="AI 名称").fill("网络地址测试")
    panel.get_by_role("button", name="登记 AI").click()
    dialog = page.get_by_role("dialog", name="连接 Agent · 网络地址测试")
    expect(dialog.get_by_role("status")).to_contain_text("请用 HTTPS 地址打开大厅")
    expect(dialog.get_by_role("button", name="复制给 Agent")).to_have_count(0)
    expect(dialog.get_by_role("button", name="生成新配对码")).to_have_count(0)
    expect(dialog.get_by_role("textbox", name="发给 Agent 的接入文字")).to_have_count(0)
    expect(dialog.get_by_label("选择宿主")).to_be_hidden()
    expect(dialog.get_by_role("checkbox")).to_have_count(0)
    expect(dialog.get_by_label("主人格卡路径")).to_be_hidden()
    dialog.get_by_role("button", name="完成").click()

    # Use Chrome's resolver for the synthetic hostname, which APIRequestContext cannot resolve.
    paired = page.evaluate(
        """async requestId => {
          const get = async (url, data) => {
            const response = await fetch(url, data && {
              method: "POST", headers: {"Content-Type": "application/json"},
              body: JSON.stringify(data),
            });
            if (!response.ok) throw new Error(url + " " + response.status);
            return response.json();
          };
          const {agents: [agent]} = await get("/api/agents");
          const {code} = await get("/api/agents/" + agent.id + "/pair", {requestId});
          return !!(await get("/api/bridge/agent-pair", {code})).token;
        }""",
        str(uuid4()),
    )
    assert paired
    page.reload()
    page.get_by_role("button", name="配置点名唤醒").click()
    wake = page.get_by_role("dialog", name="点名唤醒 · 网络地址测试")
    expect(wake.get_by_role("status")).to_contain_text("HTTPS")
    expect(wake.get_by_label("选择宿主")).to_be_hidden()
    expect(wake.get_by_role("button", name="复制给 Agent")).to_have_count(0)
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
        try:
            exercise_lobby(base, browser)
            exercise_remote_http(base, browser)
        finally:
            browser.close()
    print("Lobby AI Chrome acceptance passed.")
