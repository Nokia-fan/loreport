"""Frontend incremental rendering, focus preservation, and map caching checks in Chrome."""

import sys
from pathlib import Path
from uuid import uuid4

from playwright.sync_api import expect, sync_playwright

sys.path.insert(0, str(Path(__file__).resolve().parent))
from browser_acceptance import local_server, register, scene, send


def verify_merge_events(page):
    result = page.evaluate("""async () => {
        const { mergeEvents } = await import("/lobby-events.js");
        const base = [{ id: 1, text: "a", version: 1 }, { id: 2, text: "b", version: 1 }];
        const sameRef = mergeEvents(base, { eventsDelta: true, events: [] });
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

    host.get_by_label("房间名称").fill("前端增量渲染验收")
    host.get_by_label("规则系统").select_option("coc")
    host.locator("#create-form").get_by_role("button", name="创建房间").click()
    expect(host.locator("[data-room-name]")).to_have_text("前端增量渲染验收")
    expect(host.locator("[data-room-ruleset]")).to_have_attribute("data-ruleset", "coc")

    host.get_by_role("button", name="邀请", exact=True).click()
    invite = host.locator(".room-credential").input_value()
    host.get_by_role("button", name="关闭", exact=True).click()
    room_id = host.url.rsplit("/", 1)[-1]
    room_action = f"{base}api/rooms/{room_id}/action"

    player.get_by_label("邀请信息").fill(invite)
    player.get_by_role("button", name="加入房间").click()
    expect(player.locator("[data-room-name]")).to_have_text("前端增量渲染验收")
    expect(host.locator("[data-members]")).to_contain_text("增量玩家")

    # 1. Keyed message reconciliation & XSS safety.
    send(host, "第一条公开消息")
    xss_payload = '<img src=x onerror="window.__xss=1"> 安全文本'
    send(player, xss_payload)
    expect(host.locator("[data-messages] article")).to_have_count(2)
    host.evaluate("""() => {
        const articles = document.querySelectorAll("[data-messages] article");
        window.__msg0 = articles[0];
        window.__msg1 = articles[1];
        window.__vol = document.querySelector("[data-audio-volume]");
        window.__member0 = document.querySelector("[data-members] [data-seat]");
    }""")

    send(player, "第三条增量消息")
    expect(host.locator("[data-messages] article")).to_have_count(3)
    preserved = host.evaluate("""() => {
        const articles = document.querySelectorAll("[data-messages] article");
        return {
            msg0: articles[0] === window.__msg0,
            msg1: articles[1] === window.__msg1,
            vol: document.querySelector("[data-audio-volume]") === window.__vol,
            member0: document.querySelector("[data-members] [data-seat]") === window.__member0,
            xss: window.__xss === undefined,
        };
    }""")
    assert all(preserved.values()), preserved

    # Edit first message in place without recreating sibling nodes.
    host.locator("[data-messages] article").first.get_by_role("button", name="修正").click()
    host.get_by_label("消息内容").fill("第一条已修订消息")
    host.get_by_role("button", name="保存修订").click()
    expect(host.locator("[data-messages] article").first).to_contain_text("第一条已修订消息")
    edited_preserved = host.evaluate("""() => {
        const articles = document.querySelectorAll("[data-messages] article");
        return {
            msg0: articles[0] === window.__msg0,
            msg1: articles[1] === window.__msg1,
        };
    }""")
    assert all(edited_preserved.values()), edited_preserved

    # 2. Persistent composer & audio controls when a new seat joins.
    composer_box = host.locator('[data-form="chat"] textarea')
    composer_box.focus()
    composer_box.fill("草稿输入中不被打断")
    host.evaluate("""() => {
        window.__composer = document.querySelector('[data-form="chat"] textarea');
    }""")
    late.get_by_label("邀请信息").fill(invite)
    late.get_by_role("button", name="加入房间").click()
    expect(host.locator("[data-members]")).to_contain_text("新团友")
    composer_ok = host.evaluate("""() => {
        const ta = document.querySelector('[data-form="chat"] textarea');
        return {
            sameNode: ta === window.__composer,
            focused: document.activeElement === ta,
            value: ta.value,
            xss: window.__xss === undefined,
        };
    }""")
    assert composer_ok["sameNode"] and composer_ok["focused"] and composer_ok["value"] == "草稿输入中不被打断" and composer_ok["xss"], composer_ok

    # 3. Persistent game panel inputs, caret focus, and keyed card <details> under live updates.
    host.locator("[data-game]").get_by_placeholder("角色名").fill("林汐")
    host.locator("[data-game]").get_by_role("button", name="创建我的角色卡").click()
    expect(host.locator(".game-card")).to_have_count(1)
    host.locator("[data-game]").get_by_placeholder("档案栏目，如背包、背景").fill("背包")
    host.locator("[data-game]").get_by_placeholder("栏目内容").fill("黄铜提灯")
    host.locator("[data-game]").get_by_role("button", name="更新栏目").click()
    detail = host.locator(".game-card details").first
    expect(detail).to_be_visible()
    detail.locator("summary").click()
    expect(detail).to_have_attribute("open", "")

    purpose_input = host.locator("[data-game]").get_by_placeholder("用途，如伤害、先攻")
    purpose_input.focus()
    purpose_input.fill("正在输入侦查用途")
    host.evaluate("""() => {
        const input = document.querySelector('[data-game] input[placeholder="用途，如伤害、先攻"]');
        input.setSelectionRange(2, 5);
        window.__purpose = input;
        window.__card = document.querySelector(".game-card");
    }""")

    # Trigger live chat + another player's roll while host is typing in the game panel.
    send(player, "游戏面板输入期间发来的消息")
    roll_resp = player_ctx.request.post(
        room_action,
        data={
            "op": "game.roll",
            "data": {"expression": "1d100", "label": "外部检定"},
            "id": str(uuid4()),
        },
    )
    assert roll_resp.ok
    expect(host.locator("[data-game] .game-list")).to_contain_text("外部检定")

    game_ok = host.evaluate("""() => {
        const input = document.querySelector('[data-game] input[placeholder="用途，如伤害、先攻"]');
        const card = document.querySelector(".game-card");
        const detail = card?.querySelector("details");
        return {
            sameInput: input === window.__purpose,
            focused: document.activeElement === input,
            value: input.value,
            start: input.selectionStart,
            end: input.selectionEnd,
            sameCard: card === window.__card,
            detailOpen: Boolean(detail?.open),
        };
    }""")
    assert game_ok == {
        "sameInput": True,
        "focused": True,
        "value": "正在输入侦查用途",
        "start": 2,
        "end": 5,
        "sameCard": True,
        "detailOpen": True,
    }, game_ok

    # 4. Lazy hidden scenes panel & deterministic map image caching.
    assert len(map_requests) == 0, map_requests
    host.get_by_role("button", name="地图与线索").click()
    scene(host, "map", "港口码头")
    expect(host.locator(".scene-map-image")).to_be_visible()
    expect(host.locator(".scene-map-image")).to_have_js_property("complete", True)
    initial_map_count = len(map_requests)
    assert initial_map_count == 1, map_requests
    host.evaluate("""() => {
        window.__mapImg = document.querySelector(".scene-map-image");
    }""")

    # Unrelated chat + initiative changes must NOT re-download the map PNG.
    send(player, "查看地图时的普通聊天")
    unit_resp = host_ctx.request.post(
        room_action,
        data={
            "op": "game.unit",
            "data": {"name": "巡检机", "score": 12},
            "id": str(uuid4()),
        },
    )
    assert unit_resp.ok
    expect(host.locator("[data-messages]")).to_contain_text("查看地图时的普通聊天")
    assert len(map_requests) == initial_map_count, map_requests
    assert host.evaluate("() => document.querySelector('.scene-map-image') === window.__mapImg")

    # Switch away to game tab, send more updates, switch back -> still no extra PNG download!
    host.get_by_role("button", name="战斗与角色").click()
    send(player, "隐藏地图期间的聊天")
    expect(host.locator("[data-messages]")).to_contain_text("隐藏地图期间的聊天")
    assert len(map_requests) == initial_map_count, map_requests
    host.get_by_role("button", name="地图与线索").click()
    expect(host.locator(".scene-map-image")).to_be_visible()
    assert len(map_requests) == initial_map_count, map_requests
    assert host.evaluate("() => document.querySelector('.scene-map-image') === window.__mapImg")

    # Now change fog on the map -> must fetch fresh PNG once with a new version key.
    room_state = host_ctx.request.get(f"{base}api/rooms/{room_id}").json()
    scene_id = room_state["scenes"]["items"][0]["id"]
    fog_resp = host_ctx.request.post(
        room_action,
        data={
            "op": "scene.fog",
            "data": {"scene": scene_id, "mode": "reveal", "x": 100, "y": 100, "w": 200, "h": 200},
            "id": str(uuid4()),
        },
    )
    assert fog_resp.ok
    expect(host.locator(".scene-map-image")).not_to_have_attribute(
        "src", map_requests[0].removeprefix(base.rstrip("/"))
    )
    assert len(map_requests) == initial_map_count + 1, map_requests

    # 5. Chat internal scrolling, jump-to-bottom button, unread badge & non-hijacking scroll.
    host.get_by_role("button", name="战斗与角色").click()
    for idx in range(18):
        resp = player_ctx.request.post(
            room_action,
            data={
                "op": "chat.send",
                "data": {"channel": "ic", "text": f"长历史消息 #{idx}：" + ("雾港钟声回荡在潮湿的码头。" * 5)},
                "id": str(uuid4()),
            },
        )
        assert resp.ok
    expect(host.locator("[data-messages]")).to_contain_text("长历史消息 #17")
    scroll_box = host.evaluate("""() => {
        const el = document.querySelector("[data-messages]");
        return {
            scrollHeight: el.scrollHeight,
            clientHeight: el.clientHeight,
            innerHeight: window.innerHeight,
            distFromBottom: el.scrollHeight - el.scrollTop - el.clientHeight,
        };
    }""")
    assert scroll_box["scrollHeight"] > scroll_box["clientHeight"] + 150, scroll_box
    assert scroll_box["clientHeight"] < scroll_box["innerHeight"], scroll_box
    assert scroll_box["distFromBottom"] <= 40, scroll_box
    expect(host.locator("[data-jump-bottom]")).to_be_hidden()

    # Focus composer, scroll up via mouse wheel -> button appears and incoming messages must NOT hijack scroll.
    composer_box.focus()
    composer_box.fill("阅读历史期间保留草稿")
    msg_rect = host.locator("[data-messages]").bounding_box()
    host.mouse.move(msg_rect["x"] + msg_rect["width"] / 2, msg_rect["y"] + msg_rect["height"] / 2)
    host.mouse.wheel(0, -1400)
    host.wait_for_function("""() => {
        const el = document.querySelector("[data-messages]");
        return (el.scrollHeight - el.scrollTop - el.clientHeight) > 180;
    }""")
    expect(host.locator("[data-jump-bottom]")).to_be_visible()
    expect(host.locator("[data-jump-label]")).to_have_text("回到底部")
    expect(host.locator("[data-jump-count]")).to_be_hidden()

    before_new_top = host.evaluate("() => document.querySelector('[data-messages]').scrollTop")
    for extra in range(2):
        resp = player_ctx.request.post(
            room_action,
            data={
                "op": "chat.send",
                "data": {"channel": "ic", "text": f"上翻期间的新消息 {extra}"},
                "id": str(uuid4()),
            },
        )
        assert resp.ok
    expect(host.locator("[data-messages]")).to_contain_text("上翻期间的新消息 1")
    expect(host.locator("[data-jump-label]")).to_have_text("跳到最新")
    expect(host.locator("[data-jump-count]")).to_be_visible()
    expect(host.locator("[data-jump-count]")).to_have_text("2")
    reading_state = host.evaluate("""() => {
        const el = document.querySelector("[data-messages]");
        const ta = document.querySelector('[data-form="chat"] textarea');
        return {
            scrollTop: el.scrollTop,
            focused: document.activeElement === ta,
            draft: ta.value,
        };
    }""")
    assert abs(reading_state["scrollTop"] - before_new_top) < 60, (reading_state, before_new_top)
    assert reading_state["focused"] and reading_state["draft"] == "阅读历史期间保留草稿", reading_state

    # Clicking jump-to-bottom scrolls cleanly to latest, clears unread badge, and preserves composer focus.
    host.locator("[data-jump-bottom]").click()
    host.wait_for_function("""() => {
        const el = document.querySelector("[data-messages]");
        return (el.scrollHeight - el.scrollTop - el.clientHeight) <= 96;
    }""")
    expect(host.locator("[data-jump-bottom]")).to_be_hidden()
    after_jump = host.evaluate("""() => {
        const el = document.querySelector("[data-messages]");
        const ta = document.querySelector('[data-form="chat"] textarea');
        return {
            distFromBottom: el.scrollHeight - el.scrollTop - el.clientHeight,
            focused: document.activeElement === ta,
            draft: ta.value,
        };
    }""")
    assert after_jump["distFromBottom"] <= 96, after_jump
    assert after_jump["focused"] and after_jump["draft"] == "阅读历史期间保留草稿", after_jump

    # 6. Idle chat (ooc) preserves unsent IC draft, resets mention after sending,
    # and renders non-disruptive AI thinking banner without stealing focus.
    host.locator("[data-navigation]").get_by_role("button", name="场外闲聊").click()
    expect(composer_box).to_have_value("")
    host.locator('[data-form="chat"] select[name="mention"]').select_option(index=1)
    send(host, "场外闲聊测试消息")
    expect(host.locator('[data-form="chat"] select[name="mention"]')).to_have_value("")

    # Verify live AI thinking banner renders cleanly while typing in OOC without stealing focus.
    ai_resp = host_ctx.request.post(
        room_action,
        data={"op": "seat.add", "data": {"name": "守夜人AI", "role": "pl"}, "id": str(uuid4())},
    )
    assert ai_resp.ok
    ai_payload = ai_resp.json()
    ai_seat_id = ai_payload["seat"]
    ai_cred = ai_payload["credential"]
    ident = host_ctx.request.post(f"{base}api/bridge/identify", data={"credential": ai_cred})
    assert ident.ok
    conn = host_ctx.request.post(
        f"{base}api/bridge/connect",
        data={"credential": ai_cred, "manifest": ident.json()},
    )
    assert conn.ok
    expect(host.locator("[data-members]")).to_contain_text("守夜人AI")
    composer_box.focus()
    composer_box.fill("AI思考时我在场外聊天")
    wake_resp = host_ctx.request.post(
        room_action,
        data={"op": "ai.wake", "data": {"seat": ai_seat_id}, "id": str(uuid4())},
    )
    assert wake_resp.ok
    expect(host.locator("[data-thinking-banner]")).to_be_visible()
    expect(host.locator("[data-thinking-banner]")).to_contain_text("AI 思考中：守夜人AI")
    expect(host.locator("[data-thinking-banner]")).to_contain_text("不会打断场内思考")
    ooc_focus_ok = host.evaluate("""() => {
        const ta = document.querySelector('[data-form="chat"] textarea');
        return document.activeElement === ta && ta.value === "AI思考时我在场外聊天";
    }""")
    assert ooc_focus_ok

    host.locator("[data-navigation]").get_by_role("button", name="场内叙事").click()
    expect(composer_box).to_have_value("阅读历史期间保留草稿")

    # 7. Ruleset filtering & quick-roll actions across CoC, D&D, and Custom rooms.
    coc_resources = host.locator('[data-game] select[aria-label="资源类型"] option').all_text_contents()
    assert any("SAN" in opt for opt in coc_resources) and not any("法术位" in opt for opt in coc_resources), coc_resources
    coc_systems = host.locator('[data-game] select[aria-label="规则"] option').all_text_contents()
    assert any("CoC" in opt for opt in coc_systems) and not any("D&D" in opt for opt in coc_systems), coc_systems
    host.locator("[data-game]").get_by_role("button", name="1d100 技能").click()
    expect(host.locator("[data-game] .game-list")).to_contain_text("CoC 技能检定")

    host.get_by_role("button", name="离开", exact=True).click()
    me_rooms = host_ctx.request.get(f"{base}api/me").json()["rooms"]
    coc_summary = next(r for r in me_rooms if r["id"] == room_id)
    if coc_summary.get("ruleset") == "coc":
        expect(host.locator(".room-row").filter(has_text="前端增量渲染验收")).to_contain_text("CoC")
    else:
        expect(
            host.locator(".room-row").filter(has_text="前端增量渲染验收").locator(".ruleset-badge")
        ).to_be_visible()

    # Custom ruleset keeps full toolset (generic + CoC + D&D systems and all 6 resources).
    host.get_by_label("房间名称").fill("自定义完整工具验收")
    host.get_by_label("规则系统").select_option("custom")
    host.locator("#create-form").get_by_role("button", name="创建房间").click()
    expect(host.locator("[data-room-name]")).to_have_text("自定义完整工具验收")
    expect(host.locator("[data-room-ruleset]")).to_have_attribute("data-ruleset", "custom")
    custom_systems = host.locator('[data-game] select[aria-label="规则"] option').all_text_contents()
    assert any("CoC" in opt for opt in custom_systems) and any("D&D" in opt for opt in custom_systems), custom_systems
    host.locator("[data-game]").get_by_placeholder("角色名").fill("旅人")
    host.locator("[data-game]").get_by_role("button", name="创建我的角色卡").click()
    expect(host.locator(".game-card")).to_have_count(1)
    custom_resources = host.locator('[data-game] select[aria-label="资源类型"] option').all_text_contents()
    assert any("SAN" in opt for opt in custom_resources) and any("法术位" in opt for opt in custom_resources), custom_resources
    host.get_by_role("button", name="离开", exact=True).click()

    host.get_by_label("房间名称").fill("DND规则验收")
    host.get_by_label("规则系统").select_option("dnd")
    host.locator("#create-form").get_by_role("button", name="创建房间").click()
    expect(host.locator("[data-room-name]")).to_have_text("DND规则验收")
    expect(host.locator("[data-room-ruleset]")).to_have_attribute("data-ruleset", "dnd")
    expect(host.locator("[data-game] [data-ruleset-only='dnd']")).to_be_visible()
    expect(host.locator("[data-game] [data-ruleset-only='coc']")).to_be_hidden()
    expect(host.locator("[data-game]").get_by_label("优势或劣势")).to_be_visible()
    expect(host.locator("[data-game]").get_by_label("奖惩骰")).to_be_hidden()
    dnd_systems = host.locator('[data-game] select[aria-label="规则"] option').all_text_contents()
    assert any("D&D" in opt for opt in dnd_systems) and not any("CoC" in opt for opt in dnd_systems), dnd_systems
    host.locator("[data-game]").get_by_placeholder("角色名").fill("圣武士")
    host.locator("[data-game]").get_by_role("button", name="创建我的角色卡").click()
    expect(host.locator(".game-card")).to_have_count(1)
    dnd_resources = host.locator('[data-game] select[aria-label="资源类型"] option').all_text_contents()
    assert any("法术位" in opt for opt in dnd_resources) and not any("SAN" in opt for opt in dnd_resources), dnd_resources
    host.locator("[data-game]").get_by_role("button", name="优势 d20").click()
    expect(host.locator("[data-game] .game-list")).to_contain_text("D&D 优势检定")

    # 8. Unified top-bar switcher (Classic ↔ V3) sets localStorage and preserves current room hash.
    dnd_room_id = host.url.rsplit("/", 1)[-1]
    expect(host.locator(".room-header").get_by_test_id("ui-switcher")).to_be_visible()
    expect(host.get_by_test_id("ui-switch-classic")).to_have_attribute("aria-current", "page")
    expect(host.get_by_test_id("ui-switch-v2")).to_have_count(0)
    expect(host.get_by_test_id("ui-switch-v3")).to_be_visible()

    v3_nav = []

    def intercept_v3(route):
        v3_nav.append(route.request.url)
        route.fulfill(status=200, content_type="text/html; charset=utf-8", body="<html><body>v3 stub</body></html>")

    host.route("**/v3/**", intercept_v3)
    host.get_by_test_id("ui-switch-v3").click()
    expect(host.locator("body")).to_contain_text("v3 stub")
    assert v3_nav and "/v3/" in v3_nav[0], v3_nav
    assert host.url.endswith(f"/v3/#room/{dnd_room_id}"), host.url
    assert host.evaluate("() => localStorage.getItem('loreport_ui_version')") == "v3"

    host.goto(f"{base}?ui=classic#room/{dnd_room_id}")
    expect(host.locator("[data-room-name]")).to_have_text("DND规则验收")
    assert host.evaluate("() => localStorage.getItem('loreport_ui_version')") == "classic"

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
