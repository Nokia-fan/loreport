"""Real Chrome, local disposable site, synthetic cards. No production accounts or AI."""

import json
from uuid import uuid4

from browser_acceptance import local_server
from playwright.sync_api import expect, sync_playwright


def check(base, browser):
    errors = []
    host, player, peer = [browser.new_context(viewport={"width": 1620, "height": 930}).new_page() for _ in range(3)]

    def post(page, path, data):
        response = page.request.post(base + "api/" + path, data=data)
        assert response.ok, (path, response.status)
        return response.json()

    for page, name in zip([host, player, peer], ["主持人", "船长", "水手"]):
        page.on("pageerror", lambda e: errors.append(str(e)))
        page.set_default_timeout(8000)
        post(page, "register", {"name": name, "password": "browser-fixture-password"})
    rid = post(host, "rooms", {"name": "渡口", "ruleset": "dnd"})["id"]
    path = "rooms/" + rid
    url = base + "api/" + path

    def view(p):
        return p.request.get(url).json()

    def act(p, op, **data):
        return post(p, path + "/action", {"id": uuid4().hex, "op": op, "data": data})

    for page in [player, peer]:
        post(page, "join", {"invite": view(host)["invite"]})
    sid = view(player)["me"]["id"]
    room = "v3/#room/" + rid
    for page in [host, player, peer]:
        page.goto(base + room)
        expect(page.get_by_test_id("composer-input")).to_be_visible()
    inbox = player.locator(".mention-inbox")
    player.get_by_role("button", name="场外", exact=True).click()
    player.get_by_test_id("composer-input").fill("保留我的草稿")
    host.get_by_test_id("composer-mention-select").select_option(value=sid)
    host.get_by_test_id("composer-input").fill("还有几张船票？")
    host.get_by_test_id("composer-input").press("Enter")
    expect(inbox).to_have_text("@ 你 · 1 条未读")
    expect(peer.get_by_text("还有几张船票？", exact=True)).to_be_visible()
    expect(peer.locator(".mention-tag")).to_have_count(0)
    expect(peer.locator(".mention-inbox")).to_be_hidden()
    act(host, "chat.send", channel="ic", text="@船长 请查票")
    expect(inbox).to_have_text("@ 你 · 2 条未读")
    player.reload()
    expect(inbox).to_have_text("@ 你 · 2 条未读")
    inbox.click()
    expect(player.locator(".is-mentioned:focus")).to_contain_text("还有几张船票？")
    expect(inbox).to_have_text("@ 你 · 1 条未读")
    inbox.click()
    expect(player.locator(".is-mentioned:focus")).to_contain_text("请查票")
    expect(inbox).to_be_hidden()
    player.get_by_role("button", name="场外", exact=True).click()
    expect(player.get_by_test_id("composer-input")).to_have_value("保留我的草稿")
    player.reload()
    expect(player.locator(".mention-tag")).to_have_count(2)
    expect(inbox).to_be_hidden()
    act(host, "chat.send", channel="ic", text="提醒消失", mentions=[sid])
    expect(inbox).to_be_visible()
    expect(inbox).to_be_hidden(timeout=6000)
    print("V3 structured + typed mentions, isolation, reload, jump, draft and visible read passed", flush=True)

    # A message below the viewport must not pull a reader off an older page.
    act(host, "chat.send", channel="ic", text="历史航线\n" * 90)
    timeline = player.get_by_test_id("main-timeline")
    expect(timeline.get_by_text("历史航线", exact=False)).to_be_visible()
    timeline.evaluate("el => { el.scrollTop = 0; }")
    player.wait_for_function("document.querySelector('[data-testid=main-timeline]').scrollTop === 0")
    act(host, "chat.send", channel="ic", text="到港", mentions=[sid])
    expect(inbox).to_have_text("@ 你 · 1 条未读")
    player.wait_for_timeout(2500)
    expect(inbox).to_be_visible()
    assert timeline.evaluate("el => el.scrollTop") == 0
    inbox.click()
    expect(player.locator(".is-mentioned:focus")).to_contain_text("到港")

    # An inactive tab cannot consume a mention in another channel. Reading
    # a newer IC message must preserve the older OOC reminder.
    other_tab = player.context.new_page()
    other_tab.goto(base + room)
    expect(other_tab.get_by_test_id("composer-input")).to_be_visible()
    act(host, "chat.send", channel="ooc", text="场外旧消息", mentions=[sid])
    expect(other_tab.locator(".mention-inbox")).to_have_text("@ 你 · 1 条未读")
    act(host, "chat.send", channel="ic", text="场内新消息", mentions=[sid])
    expect(inbox).to_have_text("@ 你 · 2 条未读")
    expect(inbox).to_have_text("@ 你 · 1 条未读", timeout=6000)
    other_tab.locator(".mention-inbox").click()
    expect(other_tab.locator(".is-mentioned:focus")).to_contain_text("场外旧消息")
    expect(inbox).to_be_hidden()
    other_tab.close()
    print("Cross-tab reads and out-of-order mentions passed", flush=True)

    act(host, "room.settings", cardApproval=True)
    act(player, "game.card_create", name="渡船人")
    body = ("|项目|数值|\n|---|---|\n|HP|18/23|\n|AC|15|\n\n"
            + "船运记录六点出发。\n" * 1120 + "<img onerror=alert(1)>私密尾页")
    player.get_by_role("navigation", name="桌上工具").get_by_role("button", name="角色", exact=True).click()

    def submit():
        player.get_by_role("button", name="文本导入", exact=True).click()
        player.get_by_placeholder("粘贴完整角色卡文本").fill(body)
        with player.expect_response(url + "/action") as response:
            player.get_by_role("button", name="导入", exact=True).click()
        return response.value.json()["requestId"]

    def row(page, token):
        return page.locator(f'.review-row[data-request-id="{token}"]')

    first = submit()
    expect(host.locator('[data-tool="sheet"] .dock-badge')).to_have_text("1")
    host.get_by_role("navigation", name="桌上工具").get_by_role("button", name="角色", exact=True).click()
    proposal = row(host, first)
    expect(proposal.locator(".review-stats")).to_contain_text("18")
    expect(proposal.locator(".review-content")).to_contain_text("私密尾页")
    expect(proposal.locator("img")).to_have_count(0)
    assert not view(player)["game"]["cards"][0]["core"]
    expect(row(player, first).get_by_role("button", name="通过")).to_have_count(0)
    proposal.get_by_label("打回意见").fill("请核对护甲来源")
    second = act(player, "game.change", change={"kind": "core", "key": "WIS", "value": 12})["requestId"]
    expect(row(host, second)).to_be_visible()
    expect(proposal.get_by_label("打回意见")).to_have_value("请核对护甲来源")
    proposal.get_by_role("button", name="打回", exact=True).click()
    expect(proposal).to_have_count(0)
    player.get_by_text("打回意见（1）", exact=True).click()
    expect(player.get_by_text("请核对护甲来源", exact=True)).to_be_visible()
    assert "请核对护甲来源" not in json.dumps(view(peer), ensure_ascii=False)
    row(host, second).get_by_role("button", name="通过", exact=True).click()
    expect(row(host, second)).to_have_count(0)
    assert view(player)["game"]["cards"][0]["core"] == {"WIS": 12}
    third = submit()
    host.set_viewport_size({"width": 390, "height": 844})
    expect(row(host, third)).to_be_visible()
    host.locator(".work-pane").evaluate("el => { el.scrollTop = el.scrollHeight; }")
    host.locator('button[data-tool="sheet"]').click()
    expect(row(host, third).get_by_role("button", name="通过", exact=True)).to_be_in_viewport()
    assert host.evaluate("document.documentElement.scrollWidth <= innerWidth")
    row(host, third).get_by_role("button", name="通过", exact=True).click()
    expect(row(host, third)).to_have_count(0)
    card = view(player)["game"]["cards"][0]
    assert card["core"] == {"WIS": 12, "AC": 15, "HP": 18, "HP_MAX": 23}
    assert "私密尾页" in card["archive"]["导入档案"]
    assert "私密尾页" not in json.dumps(view(peer), ensure_ascii=False)
    print("V3 long card, feedback, live queue, privacy and mobile approval passed", flush=True)
    change = act(player, "game.change", change={"kind": "core", "key": " HP ", "action": "delta", "value": -3})
    delta = row(host, change["requestId"])
    expect(delta.locator(".review-stats")).to_contain_text("18 → 15")
    delta.get_by_role("button", name="通过", exact=True).click()
    expect(delta).to_have_count(0)
    assert view(player)["game"]["cards"][0]["core"]["HP"] == 15

    # Verify batch review only submits the visible, explicit request IDs.
    batch = [
        act(player, "game.change", change={"kind": "core", "key": key, "value": n})["requestId"]
        for key, n in (("INT", 14), ("DEX", 13))
    ]
    bulk = host.get_by_role("button", name="全部通过", exact=True)
    expect(bulk).to_be_visible()
    host.once("dialog", lambda dialog: dialog.dismiss())
    bulk.click()
    assert [r["id"] for r in view(host)["game"]["requests"] if r["status"] == "pending"] == batch
    host.once("dialog", lambda dialog: dialog.accept())
    with host.expect_response(url + "/action") as result:
        bulk.click()
    assert result.value.request.post_data_json["data"] == {"ids": batch, "approve": True}
    expect(bulk).to_have_count(0)
    assert view(player)["game"]["cards"][0]["core"]["DEX"] == 13
    print("V3 cancel and confirm batch review passed", flush=True)

    # Both other frontends use the same private queue and event projection.
    host.set_viewport_size({"width": 1620, "height": 930})
    for variant in ("v2/", ""):
        host.goto(base + variant + "#room/" + rid)
        if variant:
            host.get_by_test_id("right-tab-sheet").click()
        else:
            expect(host.locator("[data-game]")).to_be_visible()
        act(player, "chat.send", channel="ooc", text="@主持人 请看申请")
        expect(host.locator(".mention-inbox")).to_be_visible()
        host.locator(".mention-inbox").click()
        expect(host.locator(".is-mentioned:focus")).to_contain_text("请看申请")
        req = act(player, "game.change", change={"kind": "archive", "key": "旧船", "value": "档案" * 90 + "尾注"})
        item = row(host, req["requestId"])
        expect(item.locator(".review-content")).to_contain_text("尾注")
        item.get_by_label("打回意见").fill("请补船名")
        item.get_by_role("button", name="打回", exact=True).click()
        expect(item).to_have_count(0)
        assert view(player)["game"]["requests"][-1]["feedback"] == "请补船名"
        print(variant or "Classic", "mention and human review passed", flush=True)
    assert not errors, errors


if __name__ == "__main__":
    with local_server() as base, sync_playwright() as w, w.chromium.launch(channel="chrome") as browser:
        check(base, browser)
