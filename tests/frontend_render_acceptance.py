"""Frontend incremental rendering, focus preservation, and map caching checks in Chrome."""

import sys
from pathlib import Path
from uuid import uuid4

from playwright.sync_api import expect, sync_playwright

sys.path.insert(0, str(Path(__file__).resolve().parent))
from browser_acceptance import create_room, join_room, local_server, open_tool, register, scene, send


def verify_merge_events(page):
    result = page.evaluate("""async () => {
        const { applyRoomView } = await import("/v3/js/api.js");
        const mergeEvents = (events, update) => applyRoomView({ events }, update).events;
        const base = [{ id: 1, text: "a", version: 1 }, { id: 2, text: "b", version: 1 }];
        const sameRef = mergeEvents(base, { unchanged: true });
        const appended = mergeEvents(base, { eventsDelta: true, events: [{ id: 3, text: "c", version: 1 }] });
        const revised = mergeEvents(appended, { eventsDelta: true, events: [{ id: 2, text: "b2", version: 2 }] });
        const replaced = mergeEvents(revised, { eventsDelta: false, events: [{ id: 1, text: "a", version: 1 }] });
        return {
            sameRef: sameRef === base,
            appendedIds: appended.map(e => e.id),
            revisedIds: revised.map(e => e.id),
            revisedText: revised[1].text,
            replacedIds: replaced.map(e => e.id),
        };
    }""")
    assert result["sameRef"], result
    assert result["appendedIds"] == [1, 2, 3], result
    assert result["revisedIds"] == [1, 2, 3] and result["revisedText"] == "b2", result
    assert result["replacedIds"] == [1], result


def acceptance(base, browser):
    host_ctx = browser.new_context(viewport={"width": 1440, "height": 950})
    player_ctx = browser.new_context(viewport={"width": 1440, "height": 950})
    late_ctx = browser.new_context(viewport={"width": 1440, "height": 950})
    host = host_ctx.new_page()
    player = player_ctx.new_page()
    late = late_ctx.new_page()
    errors = []
    map_requests = []
    for label, page in (("host", host), ("player", player), ("late", late)):
        page.set_default_timeout(10000)
        page.on("pageerror", lambda err, name=label: errors.append(f"{name}: {err}"))
        page.on(
            "console",
            lambda msg, name=label: (
                errors.append(f"{name}: {msg.text}") if msg.type == "error" else None
            ),
        )
    host.on(
        "request",
        lambda req: map_requests.append(req.url) if "/maps/" in req.url else None,
    )

    register(host, base, "增量主持")
    verify_merge_events(host)
    register(player, base, "增量玩家")
    register(late, base, '新团友<img src=x onerror="window.__xss=1">')

    create_room(host, "前端增量渲染验收")
    room_id = host.url.rsplit("/", 1)[-1]
    room_url = f"{base}api/rooms/{room_id}"
    room_action = f"{room_url}/action"
    invite = host_ctx.request.get(room_url).json()["invite"]

    def submit(context, op, **data):
        reply = context.request.post(room_action, data={"id": uuid4().hex, "op": op, "data": data})
        assert reply.ok, reply.status
        return reply.json()

    join_room(player, invite)
    expect(host.locator(".party-list")).to_contain_text("增量玩家")
    expect(player.get_by_test_id("composer-input")).to_be_enabled()
    timeline = host.get_by_test_id("main-timeline")
    messages = timeline.get_by_test_id("timeline-message")
    send(host, "第一条")
    payload = '<img src=x onerror="window.__xss=1"> 安全文本'
    send(player, payload)
    expect(messages).to_have_count(2)
    expect(messages.last.locator(".msg-body")).to_have_text(payload)
    expect(messages.last.locator(".msg-body img")).to_have_count(0)
    assert not host.evaluate("window.__xss")
    first = messages.first.element_handle()
    second = messages.last.element_handle()
    send(player, "第三条")
    expect(messages).to_have_count(3)
    assert messages.first.evaluate("(node, old) => node === old", first)
    messages.first.hover()
    messages.first.get_by_role("button", name="编辑").click()
    dialog = host.get_by_role("dialog")
    dialog.get_by_label("消息正文").fill("第一条已修订消息")
    dialog.get_by_role("button", name="保存修订").click()
    expect(messages.first).to_contain_text("第一条已修订消息")
    assert messages.first.evaluate("(node, old) => node === old", first)
    assert messages.nth(1).evaluate("(node, old) => node === old", second)

    # Live roster and dice updates must not replace active inputs or their selection.
    composer = host.get_by_test_id("composer-input")
    composer.fill("草稿输入中不被打断")
    composer.evaluate("node => node.setSelectionRange(2, 4)")
    original = composer.element_handle()
    join_room(late, invite)
    expect(host.locator(".party-list")).to_contain_text("新团友<img")
    assert not host.evaluate("window.__xss")
    assert composer.evaluate("(node, old) => node === old && node.selectionStart === 2 && node.selectionEnd === 4", original)
    expect(composer).to_be_focused()
    expect(composer).to_have_value("草稿输入中不被打断")
    open_tool(host, "掷骰")
    expect(host.get_by_test_id("coc-bonus-bar")).to_be_visible()
    expect(host.get_by_test_id("dnd-adv-bar")).to_have_count(0)
    purpose = host.get_by_label("检定标注")
    purpose.fill("主持的检定说明")
    purpose.evaluate("node => node.setSelectionRange(1, 3)")
    original = purpose.element_handle()
    send(player, "游戏面板输入期间发来的消息")
    submit(player_ctx, "game.roll", expression="1d100", label="外部检定")
    expect(host.get_by_test_id("rolls-list")).to_contain_text("外部检定")
    assert purpose.evaluate("(node, old) => node === old && node.selectionStart === 1 && node.selectionEnd === 3", original)
    expect(purpose).to_be_focused()
    expect(purpose).to_have_value("主持的检定说明")
    expect(composer).to_have_value("草稿输入中不被打断")

    # The grid uses a scene revision. Changing the room revision alone must not refetch its PNG.
    assert not map_requests
    scene(host, "map", "港口码头")
    image = host.locator(".map-image")
    expect(image).to_be_visible()
    image.evaluate("node => node.decode()")
    original = image.element_handle()
    assert len(map_requests) == 1, map_requests
    send(player, "查看地图时的普通聊天")
    submit(host_ctx, "game.unit", id="guard", name="巡逻员", score=14)
    expect(timeline).to_contain_text("查看地图时的普通聊天")
    assert image.evaluate("(node, old) => node === old", original)
    open_tool(host, "掷骰")
    send(player, "隐藏地图期间的聊天")
    expect(timeline).to_contain_text("隐藏地图期间的聊天")
    open_tool(host, "场景")
    expect(image).to_be_visible()
    assert len(map_requests) == 1, map_requests
    sid = host_ctx.request.get(room_url).json()["scenes"]["items"][0]["id"]
    submit(host_ctx, "scene.fog", scene=sid, mode="reveal", x=100, y=100, w=200, h=200)
    expect(image).not_to_have_attribute("src", map_requests[0].removeprefix(base.rstrip("/")))
    image.evaluate("node => node.decode()")
    assert len(map_requests) == 2, map_requests

    # Incoming messages must not hijack a reader's scroll or wipe the IC draft.
    open_tool(host, "掷骰")
    for idx in range(18):
        submit(player_ctx, "chat.send", channel="ic", text=f"长历史消息 #{idx}：" + "雾港钟声回荡在潮湿的码头。" * 5)
    expect(timeline).to_contain_text("长历史消息 #17")
    assert timeline.evaluate("el => el.scrollHeight > el.clientHeight + 150 && el.clientHeight < innerHeight")
    jump = host.get_by_test_id("jump-to-bottom")
    expect(jump).to_be_hidden()
    composer.fill("阅读历史期间保留草稿")
    timeline.hover()
    host.mouse.wheel(0, -1200)
    expect(jump).to_be_visible()
    scroll = timeline.evaluate("el => el.scrollTop")
    send(player, "在历史上方时到达的新消息")
    expect(host.get_by_test_id("jump-unread-badge")).to_contain_text("新消息")
    assert timeline.evaluate("el => el.scrollTop") <= scroll + 2
    expect(composer).to_be_focused()
    jump.click()
    expect(jump).to_be_hidden()
    expect(host.get_by_test_id("jump-unread-badge")).to_be_hidden()
    host.wait_for_function("""() => {
        const el = document.querySelector('[data-testid="main-timeline"]');
        return el.scrollHeight - el.scrollTop - el.clientHeight <= 40;
    }""")
    expect(composer).to_have_value("阅读历史期间保留草稿")
    host.get_by_role("button", name="场外", exact=True).click()
    expect(composer).to_have_value("")
    mention = host.get_by_test_id("composer-mention-select")
    mention.select_option(index=1)
    send(host, "场外闲聊测试消息")
    expect(mention).to_have_value("")
    expect(host.locator(".mention-chips")).to_be_empty()

    # Thinking state should be visible while typing in another channel, without stealing focus.
    ai = submit(host_ctx, "seat.add", name="守夜人AI", role="pl")
    credential = ai["credential"]
    ident = host_ctx.request.post(base + "api/bridge/identify", data={"credential": credential})
    assert ident.ok
    conn = host_ctx.request.post(
        base + "api/bridge/connect", data={"credential": credential, "manifest": ident.json()}
    )
    assert conn.ok
    expect(host.locator(".party-list")).to_contain_text("守夜人AI")
    composer.fill("AI思考时我在场外聊天")
    submit(host_ctx, "ai.wake", seat=ai["seat"])
    expect(host.get_by_test_id("stage-thinking-strip")).to_contain_text("守夜人AI")
    expect(composer).to_be_focused()
    expect(composer).to_have_value("AI思考时我在场外聊天")
    host.get_by_role("button", name="场内", exact=True).click()
    expect(composer).to_have_value("阅读历史期间保留草稿")
    host.get_by_role("link", name="返回战役大厅").click()
    expect(host.get_by_role("link", name="打开战役 前端增量渲染验收")).to_be_visible()
    expect(host.get_by_test_id("ui-switcher")).to_have_count(0)
    for ruleset in ("custom", "dnd"):
        new_room = host_ctx.request.post(base + "api/rooms", data={"name": ruleset, "ruleset": ruleset})
        assert new_room.ok
        host.goto(base + "#room/" + new_room.json()["id"])
        open_tool(host, "掷骰")
        expect(host.get_by_test_id(f"dice-{ruleset}-section")).to_be_visible()
        if ruleset == "dnd":
            expect(host.get_by_test_id("dnd-adv-bar")).to_be_visible()
            expect(host.get_by_test_id("coc-bonus-bar")).to_have_count(0)
        else:
            for mode in ("coc", "dnd"):
                host.get_by_test_id("custom-dice-mode-" + mode).click()
                expect(host.get_by_test_id("coc-bonus-bar" if mode == "coc" else "dnd-adv-bar")).to_be_visible()

    assert not errors, errors
    host_ctx.close()
    player_ctx.close()
    late_ctx.close()


if __name__ == "__main__":
    with local_server() as base, sync_playwright() as playwright:
        browser = playwright.chromium.launch(channel="chrome")
        acceptance(base, browser)
        browser.close()
        print("Chrome frontend incremental render acceptance passed.")
