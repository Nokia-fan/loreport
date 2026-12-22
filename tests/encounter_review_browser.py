"""Local Chrome acceptance for two players reviewing an AI KP's encounter."""

import argparse
import json
import os
from pathlib import Path
from secrets import token_hex
from tempfile import TemporaryDirectory
from uuid import uuid4

from playwright.sync_api import expect, sync_playwright

from browser_acceptance import launch_browser, local_server
from tactical_browser import api, command
from v3_browser_acceptance import choose_tool
from bridge import client
from integrations import mcp_stdio


def answer(server, memory, admin, root, request, seats):
    adapter = client.FileAdapter(root / "exchange")
    policy = client.HostPolicy({})
    client.process_once(server, memory, adapter, admin, policy)
    turn = mcp_stdio.next_wake(adapter.root)
    assert turn and turn["job"]["encounterRequest"] == request
    units = [
        dict(
            card=seat,
            score=18 - i,
            side="party",
            at=at,
            art="mage",
            actions=[
                dict(
                    name=action, kind="damage", check="none", formula="1d4+2", range=30
                )
            ],
        )
        for i, (seat, at, action) in enumerate(
            zip(seats, ("A2", "D1"), ("雾针", "霜箭"))
        )
    ]
    units.append(
        dict(
            name="暗哨",
            at="E2",
            hidden=True,
            score=9,
            side="hostile",
            art="warden",
            core={"HP": 18, "HP_MAX": 18, "AC": 12},
        )
    )
    plan = dict(
        version=1,
        request=request,
        name="潮门伏击",
        units=units,
        map=dict(
            version=1,
            name="潮门",
            rows=[".#...", ".....", "...#."],
            scale=5,
            unit="尺",
            theme="hall",
            fog=False,
        ),
    )
    mcp_stdio.tool(
        adapter.root,
        "reply",
        {
            "key": turn["key"],
            "text": "请核对草案。",
            "intents": [{"op": "game.encounter_prepare", "data": plan}],
        },
        require_live=True,
    )
    client.process_once(server, memory, adapter, admin, policy)


def exercise(browser, base, root, out):
    errors = []
    host = browser.new_page(viewport={"width": 1440, "height": 900})
    guest = browser.new_page(
        viewport={"width": 390, "height": 844}, has_touch=True, is_mobile=True
    )
    for page in (host, guest):
        page.set_default_timeout(8000)
        page.on("pageerror", lambda error: errors.append(str(error)))
    admin = api(host, base, "register", {"name": "房主", "password": token_hex(16)})[
        "user"
    ]["id"]
    api(guest, base, "register", {"name": "旅人", "password": token_hex(16)})
    path = (
        "rooms/"
        + api(host, base, "rooms", {"name": "潮门之夜", "ruleset": "dnd"})["id"]
    )

    def view(page=host):
        return api(page, base, path)

    def act(op, **data):
        return api(
            host, base, path + "/action", {"id": uuid4().hex, "op": op, "data": data}
        )

    def shot(page, name):
        if out:
            expect(page.locator("#toast-layer .toast")).to_have_count(0)
            page.screenshot(path=out / (name + ".png"), animations="disabled")

    api(guest, base, "join", {"invite": view()["invite"]})
    seats = [view(page)["me"]["id"] for page in (host, guest)]
    for seat, name, action in zip(seats, ("青岚", "白露"), ("雾针", "霜箭")):
        act("game.card_create", seat=seat, id=seat, name=name)
        act(
            "game.import",
            card=seat,
            text=f"HP: 12\nHP_MAX: 18\n装备：{action}免检定造成1d4+2伤害，射程30尺。",
        )
    bot = act("seat.add", name="引路人", role="kp")
    act("seat.update", seat=seats[0], role="pl")
    server = client.Server(base.rstrip("/"))
    memory = client.Memory(root / "memory")
    memory.root.mkdir()
    memory.initialize(server.identify(bot["credential"]))
    server.connect(bot["credential"], memory.manifest())
    for page in (host, guest):
        assert view(page)["me"]["role"] == "pl"
        page.goto(base + "#room/" + path.split("/")[1])
        choose_tool(page, "战斗")
    expect(guest.get_by_test_id("encounter-ai")).to_be_hidden()

    def request():
        host.get_by_test_id("encounter-ai").click()
        host.get_by_test_id("encounter-host").select_option(bot["seat"])
        cards = host.get_by_test_id("encounter-card")
        expect(cards).to_have_count(2)
        for card in cards.all():
            card.check()
        host.get_by_test_id("encounter-brief").fill(
            "按两人的原卡整理动作，在潮门布阵。"
        )
        sent, result = command(
            host, "game.encounter_request", host.get_by_test_id("encounter-request")
        )
        assert set(sent["cards"]) == set(seats)
        answer(server, memory, admin, root, result["id"], seats)
        for page, seat in zip((host, guest), seats):
            expect(page.get_by_test_id("encounter-review-cards")).to_be_visible()
            (review,) = view(page)["game"]["encounters"]["reviews"]
            assert [c["card"] for c in review["cards"]] == [seat]
            assert bool(review.get("map")) == (page is host)
            assert not review["cardsApproved"] and not review["mapApproved"]
            assert "暗哨" not in json.dumps(review, ensure_ascii=False)
        expect(guest.get_by_test_id("encounter-review-map")).to_be_hidden()

    def decide(page, part, status, screenshot=None):
        assert not view()["scenes"]["items"]
        page.get_by_test_id("encounter-review-" + part).click()
        if part == "map":
            expect(page.locator(".tac-draft .tac-unit")).to_have_count(2)
            expect(page.locator("body")).not_to_contain_text("暗哨")
        else:
            modal = page.locator(".enc-modal")
            expect(modal).to_contain_text("雾针" if page is host else "霜箭")
            expect(modal).not_to_contain_text("霜箭" if page is host else "雾针")
            if status == "rejected":
                page.get_by_test_id("encounter-review-reason").fill("请再核对霜箭射程")
        if screenshot:
            shot(page, screenshot)
        button = "reject" if status == "rejected" else "approve"
        sent, result = command(
            page,
            "game.encounter_review",
            page.get_by_test_id("encounter-review-" + button),
        )
        assert sent["part"] == part and result["status"] == status
        if status == "rejected":
            assert sent["reason"] == "请再核对霜箭射程"
            assert sent["reason"] not in json.dumps(view(), ensure_ascii=False)
        if status != "confirmed":
            assert not view()["scenes"]["items"]

    request()
    decide(host, "cards", "waiting")
    decide(guest, "cards", "rejected")
    for page in (host, guest):
        expect(page.get_by_test_id("encounter-review-cards")).to_be_hidden()
    request()
    decide(host, "cards", "waiting", "review-desktop-card")
    decide(guest, "cards", "waiting", "review-mobile-card")
    decide(host, "map", "confirmed", "review-desktop-map")
    for page in (host, guest):
        state = view(page)
        assert len(state["scenes"]["items"]) == 1 and state["game"]["mode"] == "free"
        assert state["game"]["encounters"]["active"]
        assert "暗哨" not in json.dumps(state, ensure_ascii=False)
        expect(page.get_by_test_id("encounter-review-map")).to_be_hidden()
    assert not errors, errors
    print(
        "PASS AI KP encounter: reject, fresh player approvals, separate map approval, free mode"
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--out", type=Path, help="Optional screenshot directory")
    args = parser.parse_args()
    if args.out:
        args.out.mkdir(parents=True, exist_ok=True)
    with (
        TemporaryDirectory() as temp,
        local_server() as address,
        sync_playwright() as pw,
    ):
        chromium = (
            pw.chromium.launch(executable_path=os.environ["CHROMIUM"], headless=True)
            if os.environ.get("CHROMIUM")
            else launch_browser(pw)
        )
        try:
            exercise(chromium, address, Path(temp), args.out)
        finally:
            chromium.close()
