"""Local V3 encounter acceptance with two browsers and a scripted AI assistant."""
import argparse
import json
import os
from pathlib import Path
from secrets import token_hex
from tempfile import TemporaryDirectory
from uuid import uuid4

from playwright.sync_api import expect, sync_playwright

from browser_acceptance import launch_browser, local_server
from tactical_browser import api, command, on_field
from v3_browser_acceptance import choose_tool
from bridge import client
from integrations import mcp_stdio


def answer(server, memory, admin, root, request, owner, brief):
    """Use the live local bridge exchange, without starting a model."""
    adapter = client.FileAdapter(root / "exchange")
    policy = client.HostPolicy({})

    def sync():
        client.process_once(server, memory, adapter, admin, policy)

    sync()
    turn = mcp_stdio.next_wake(adapter.root)
    assert turn and turn["job"]["encounterRequest"] == request
    material = json.dumps(turn, ensure_ascii=False)
    assert brief in material and "每次消耗一枚晶砂" in material
    plan = {
        "version": 1, "request": request, "name": "潮门伏击",
        "map": {"version": 1, "name": "潮门", "rows": [".#...", ".....", "...#."],
                "scale": 5, "unit": "尺", "theme": "hall", "fog": False},
        "units": [
            {"card": owner, "at": "A2", "score": 18, "side": "party", "art": "mage", "actions": [
                {"name": "雾针", "kind": "damage", "check": "none", "formula": "1d4+2",
                 "range": 30, "resource": "晶砂", "cost": 1},
                {"name": "霜缚", "kind": "control", "slot": "bonus", "check": "manual", "range": 30},
            ]},
            {"name": "守卫", "at": "D2", "score": 9, "side": "hostile", "art": "warden",
             "core": {"HP": 18, "HP_MAX": 18, "AC": 12}},
        ],
    }
    mcp_stdio.tool(adapter.root, "reply", {
        "key": turn["key"], "text": "请核对草案。", "intents": [{"op": "game.encounter_prepare", "data": plan}],
    }, require_live=True)
    sync()


def exercise(browser, base, root, out):
    errors = []
    kp = browser.new_page(viewport={"width": 1440, "height": 900})
    pl = browser.new_page(viewport={"width": 390, "height": 844}, has_touch=True, is_mobile=True)
    for page in (kp, pl):
        page.set_default_timeout(8000)
        page.on("pageerror", lambda error: errors.append(str(error)))
    admin = api(kp, base, "register", {"name": "主持", "password": token_hex(16)})["user"]["id"]
    api(pl, base, "register", {"name": "旅人", "password": token_hex(16)})
    rid = api(kp, base, "rooms", {"name": "潮门之夜", "ruleset": "dnd"})["id"]
    path = "rooms/" + rid

    def view(page=kp):
        return api(page, base, path)

    def act(op, **data):
        return api(kp, base, path + "/action", {"id": uuid4().hex, "op": op, "data": data})

    def shot(page, name):
        if out:
            expect(page.locator("#toast-layer .toast")).to_have_count(0)
            expect(page.locator(".tac-fx")).to_have_count(0)
            page.screenshot(path=out / (name + ".png"), animations="disabled")

    api(pl, base, "join", {"invite": view()["invite"]})
    owner = view(pl)["me"]["id"]
    act("game.card_create", seat=owner, id=owner, name="青岚")
    act("game.import", card=owner, text=(
        "HP: 12\nHP_MAX: 18\n晶砂: 3\n装备：雾针免检定造成1d4+2伤害，每次消耗一枚晶砂。"
        "霜缚为附赠动作，控制效果由主持裁定。两者射程均为30尺。"))
    bot = act("seat.add", name="副主持", persona="assistant")
    act("seat.update", seat=bot["seat"], role="assistant", permissions=["cards", "combat", "map"])
    server = client.Server(base.rstrip("/"))
    memory = client.Memory(root / "memory")
    memory.root.mkdir()
    memory.initialize(server.identify(bot["credential"]))
    server.connect(bot["credential"], memory.manifest())

    kp.goto(base + "#room/" + rid)
    choose_tool(kp, "战斗")
    kp.get_by_test_id("encounter-ai").click()
    kp.get_by_test_id("encounter-host").select_option(bot["seat"])
    card = kp.get_by_test_id("encounter-card")
    card.uncheck()
    card.check()
    brief = "按原卡整理动作，安排一名守卫把守潮门。"
    kp.get_by_test_id("encounter-brief").fill(brief)
    sent, request = command(kp, "game.encounter_request", kp.get_by_test_id("encounter-request"))
    assert sent == {"host": bot["seat"], "cards": [owner], "brief": brief}
    assert request["status"] == "requested"
    expect(kp.get_by_test_id("encounter-panel")).to_contain_text(brief)
    answer(server, memory, admin, root, request["id"], owner, brief)
    kp.get_by_test_id("encounter-preview").click()
    expect(kp.locator(".tac-draft .tac-unit")).to_have_count(2)
    expect(kp.locator(".enc-modal")).to_contain_text("霜缚（主持裁定）")
    assert not view()["scenes"]["items"]
    assert "潮门伏击" not in json.dumps(view(pl), ensure_ascii=False)
    shot(kp, "encounter-preview")
    sent, result = command(kp, "game.encounter_confirm", kp.get_by_test_id("encounter-confirm"))
    assert result["status"] == "confirmed" and result["id"] == sent["id"]
    assert view()["game"]["mode"] == "free"
    command(kp, "game.mode", kp.get_by_test_id("combat-toggle-mode"))
    command(kp, "game.next", kp.get_by_role("button", name="下一回合 →", exact=True))

    pl.goto(base + "#room/" + rid)
    choose_tool(pl, "战斗")
    expect(pl.get_by_test_id("encounter-panel")).to_be_hidden()
    pl.get_by_test_id("tactical-open").tap()
    expect(pl.locator(".tac-unit.is-current")).to_have_attribute("data-cell", "A2")
    on_field(pl, "A2", True).tap()
    picker = pl.get_by_test_id("encounter-action")
    picker.select_option(label="雾针")
    on_field(pl, "D2", True).tap()
    shot(pl, "encounter-mobile")
    state = view(pl)
    active = state["game"]["encounters"]["active"]
    foe = next(t["id"] for t in state["scenes"]["items"][0]["tokens"] if t["at"] == "D2")
    sent, reply = command(pl, "game.encounter_act")
    assert sent == dict(id=result["id"], scene=result["scene"], actor=active["current"],
                        target=foe, to="D2", action=0, turn=active["turn"])
    assert reply["status"] == "resolved" and 3 <= reply["amount"] <= 6
    expect(pl.locator(".tac-result")).to_contain_text("已结算")
    expect(picker.locator('option[value="0"]')).to_be_disabled()
    game = view()["game"]
    cards = {c["name"]: c["core"] for c in game["cards"]}
    assert cards["守卫"]["HP"] == 18 - reply["amount"] and cards["青岚"]["晶砂"] == 2
    assert len(game["rolls"]) == 1 and not game["ended"]

    picker.select_option(value="1")
    on_field(pl, "D2", True).tap()
    _, manual = command(pl, "game.encounter_act")
    assert manual["status"] == "manual"
    expect(picker.locator('option[value="1"]')).to_be_disabled()
    expect(kp.get_by_test_id("encounter-rulings")).to_contain_text("霜缚")
    assert "pending" not in view(pl)["game"]["encounters"]["active"]
    data, reply = command(kp, "game.encounter_rule", kp.get_by_test_id("encounter-cancel"))
    assert data["request"] == manual["request"] and reply["status"] == "cancel"
    expect(picker.locator('option[value="1"]')).to_be_enabled()
    expect(picker.locator('option[value="0"]')).to_be_disabled()
    final = view()["game"]
    assert not final["encounters"]["active"]["pending"]
    assert final["rolls"] == game["rolls"] and final["cards"] == game["cards"]
    assert not errors, errors
    print("PASS V3 encounter: assistant draft, deployment, mobile action and KP cancellation")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--out", type=Path, help="Optional screenshot directory")
    args = parser.parse_args()
    if args.out:
        args.out.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory() as temp, local_server() as address, sync_playwright() as pw:
        chromium = (pw.chromium.launch(executable_path=os.environ["CHROMIUM"], headless=True)
                    if os.environ.get("CHROMIUM") else launch_browser(pw))
        try:
            exercise(chromium, address, Path(temp), args.out)
        finally:
            chromium.close()
