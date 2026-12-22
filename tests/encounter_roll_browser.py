"""Local Chrome acceptance for room-wide human encounter roll prompts."""

import argparse
import os
from pathlib import Path
from secrets import token_hex
from unittest.mock import patch
from uuid import uuid4

from playwright.sync_api import expect, sync_playwright

from browser_acceptance import launch_browser, local_server
from tactical_browser import api, command
from test_encounters import original, pair, payload
from v3_browser_acceptance import choose_tool


def exercise(browser, base, out):
    errors, clicks = [], []
    kp = browser.new_page(viewport={"width": 1440, "height": 900})
    pl = browser.new_page(
        viewport={"width": 390, "height": 844}, has_touch=True, is_mobile=True
    )
    for page, name in ((kp, "主持"), (pl, "旅人")):
        page.set_default_timeout(8000)
        page.on("pageerror", lambda error: errors.append(str(error)))
        api(page, base, "register", {"name": name, "password": token_hex(16)})
    rid = api(kp, base, "rooms", {"name": "火球试炼", "ruleset": "dnd"})["id"]
    path = "rooms/" + rid

    def view(page=kp):
        return api(page, base, path)

    def act(op, page=kp, **data):
        return api(
            page, base, path + "/action", {"id": uuid4().hex, "op": op, "data": data}
        )

    def shot(name):
        if out:
            expect(pl.locator("#toast-layer .toast")).to_have_count(0)
            pl.screenshot(path=out / (name + ".png"), animations="disabled")

    api(pl, base, "join", {"invite": view()["invite"]})
    owner = view(pl)["me"]["id"]
    act("game.card_create", seat=owner, id=owner, name="青岚")
    act("game.import", card=owner, text="HP: 60\nHP_MAX: 60\n攻击: 8\n敏捷豁免: 3")
    draft = act(
        "game.encounter_prepare",
        version=1,
        name="火球试炼",
        map=dict(
            version=1, name="庭院", rows=["....."] * 3, scale=5, unit="尺", fog=False
        ),
        units=[
            dict(
                card=owner,
                at="A2",
                score=18,
                side="party",
                actions=[
                    dict(
                        name="星弓",
                        kind="damage",
                        check="dnd",
                        attribute="攻击",
                        formula="1d6",
                        range=30,
                    )
                ],
            ),
            dict(
                name="术士",
                at="D2",
                score=11,
                side="hostile",
                core={"HP": 30, "HP_MAX": 30, "AC": 12},
                actions=[
                    dict(
                        name="火球",
                        kind="damage",
                        check="save",
                        attribute="敏捷豁免",
                        dc=14,
                        onSave="half",
                        area=dict(shape="radius", size=1),
                        formula="2d6",
                        range=30,
                    )
                ],
            ),
        ],
    )
    act("game.encounter_confirm", id=draft["id"], revision=draft["revision"])
    act("game.mode", mode="combat")
    act("game.next")
    hero, mage = view()["scenes"]["items"][0]["tokens"]

    def attack(page):
        active = view()["game"]["encounters"]["active"]
        target = dict(to="A2") if page is kp else dict(target=mage["id"])
        return act(
            "game.encounter_act",
            page,
            id=active["id"],
            scene=active["scene"],
            turn=active["turn"],
            actor=(mage if page is kp else hero)["id"],
            action=0,
            **target,
        )

    for page in (kp, pl):
        page.goto(base + "#room/" + rid)
        choose_tool(page, "战斗")
    expect(kp.get_by_test_id("encounter-panel")).to_be_visible()
    setting = pl.get_by_test_id("encounter-auto")
    prompt = pl.get_by_test_id("encounter-roll-prompt")
    expect(kp.get_by_test_id("encounter-auto")).to_have_count(0)
    expect(setting).to_have_count(1)
    expect(setting).to_be_checked()
    act("game.next")
    assert attack(kp)["status"] == "resolved"
    assert not view(pl)["game"]["encounters"].get("rollRequests")
    expect(prompt).to_have_count(0)
    sent, _ = command(pl, "game.encounter_auto", setting)
    assert sent == {"enabled": False}
    expect(setting).not_to_be_checked()
    setting.scroll_into_view_if_needed()
    shot("mobile-auto-off")
    choose_tool(pl, "角色")
    expect(setting).to_be_hidden()

    def record(request):
        if request.method == "POST" and request.url.endswith("/action"):
            body = request.post_data_json
            if body["op"] == "game.encounter_roll":
                clicks.append(body["data"])

    pl.on("request", record)

    def roll(kind, label, double=False):
        expect(prompt).to_contain_text(label)
        expect(kp.get_by_test_id("encounter-roll-prompt")).to_have_count(0)
        (req,) = view(pl)["game"]["encounters"]["rollRequests"]
        assert req["kind"] == kind
        button = pl.get_by_test_id("encounter-roll")
        expect(button).to_be_in_viewport()
        if double:
            expect(prompt).to_contain_text("火球")
            expect(prompt).to_contain_text("敏捷豁免")
            shot("mobile-save")
            with pl.expect_response(
                lambda r: r.request.method == "POST" and r.url.endswith("/action")
            ) as response:
                # Both clicks target the same node before the server can replace the dialog.
                assert button.evaluate(
                    "(b) => { b.click(); b.click(); return b.disabled; }"
                )
            assert response.value.ok
        else:
            sent, _ = command(pl, "game.encounter_roll", button)
            assert sent == {"id": req["id"]}
        expect(prompt).to_have_attribute("data-phase", "result")
        record = next(r for r in view(pl)["game"]["rolls"] if r["id"] == req["rollId"])
        expect(pl.get_by_test_id("encounter-roll-total")).to_have_text(
            str(record["total"])
        )
        if double:
            shot("mobile-save-result")
        return {"id": req["id"]}

    act("game.next")
    act("game.next")
    assert attack(kp)["status"] == "waiting"
    save = roll("save", "豁免", double=True)
    expect(prompt).to_have_count(0)
    assert clicks == [save]
    act("game.next")
    assert attack(pl)["status"] == "waiting"
    with patch(
        "game._dnd_check",
        return_value=(18, [{"chosen": 10, "modifier": 8, "values": [10]}]),
    ):
        hit = roll("attack", "攻击")
    damage = roll("damage", "伤害")
    expect(prompt).to_have_count(0)
    assert clicks == [save, hit, damage] and hit != damage
    assert not view()["game"]["encounters"]["active"].get("waiting")
    assert not errors, errors
    print(
        "PASS encounter rolls: default auto, KP exclusion, mobile off-panel save, double click, attack + damage"
    )


def compound(browser, base, out):
    errors = []
    kp = browser.new_page(viewport={"width": 1420, "height": 960})
    pl = browser.new_page(
        viewport={"width": 390, "height": 844}, has_touch=True, is_mobile=True
    )
    for page, name in ((kp, "战斗主持"), (pl, "巡游者")):
        page.set_default_timeout(8000)
        page.on("pageerror", lambda error: errors.append(str(error)))
        api(page, base, "register", {"name": name, "password": token_hex(16)})
    rid = api(kp, base, "rooms", {"name": "河滩", "ruleset": "dnd"})["id"]
    path = "rooms/" + rid

    def view(page=kp):
        return api(page, base, path)

    def act(op, page=kp, **data):
        return api(
            page, base, path + "/action", {"id": uuid4().hex, "op": op, "data": data}
        )

    def shot(page, name):
        if out:
            expect(page.locator("#toast-layer .toast")).to_have_count(0)
            page.screenshot(path=out / (name + ".png"), animations="disabled")

    api(pl, base, "join", dict(invite=view()["invite"]))
    owner = view(pl)["me"]["id"]
    act("game.card_create", seat=owner, id=owner, name="河谷法师")
    act("game.encounter_auto", pl, enabled=False)
    act(
        "game.encounter_prepare",
        version=1,
        name="伏击前哨",
        map=dict(
            version=1,
            name="芦苇河滩",
            rows=["......"] * 4,
            scale=5,
            unit="尺",
            theme="wild",
            fog=False,
        ),
        units=[
            dict(
                card=owner,
                at="A2",
                side="party",
                art="mage",
                supplement={
                    "先攻": 12,
                    "敏捷豁免": 3,
                    "法力": 3,
                    "HP": 60,
                    "HP_MAX": 60,
                },
                initiativeRoll=dict(advantage="advantage", adjustment="1d8"),
                actions=[
                    dict(
                        name="蛛网",
                        kind="zone",
                        origin="spell",
                        check="save",
                        attribute="敏捷豁免",
                        dc=18,
                        area=dict(shape="square", size=2),
                        effect=dict(type="web", rounds=6, concentration=True),
                        range=60,
                        resource="法力",
                        cost=1,
                    )
                ],
            ),
            dict(
                name="守卫",
                at="D2",
                score=8,
                side="hostile",
                art="warden",
                core={"HP": 35, "敏捷豁免": 2},
            ),
        ],
    )
    for page in (kp, pl):
        page.goto(base + "#room/" + rid)
    choose_tool(kp, "战斗")
    kp.get_by_test_id("encounter-preview").click()
    preview = kp.locator(".enc-modal")
    expect(preview).to_contain_text("1d8")
    expect(preview).to_contain_text("优势")
    _, queued = command(
        kp, "game.encounter_confirm", kp.get_by_test_id("encounter-confirm")
    )
    assert queued["status"] == "waiting" and not view()["scenes"]["items"]
    prompt = pl.get_by_test_id("encounter-roll-prompt")
    expect(prompt).to_contain_text("先攻")
    first = view(pl)["game"]["encounters"]["rollRequests"][0]["id"]
    pl.reload()
    expect(prompt).to_contain_text("1d8")
    expect(prompt).to_contain_text("+12")
    expect(prompt).to_contain_text("优势")
    shot(pl, "compound-initiative")
    with patch("game.secrets.randbelow", side_effect=[4, 16, 5]):
        data, result = command(
            pl, "game.encounter_roll", pl.get_by_test_id("encounter-roll")
        )
    assert data == {"id": first} and result["status"] == "confirmed"
    expect(prompt).to_have_attribute("data-phase", "result")
    expect(pl.get_by_test_id("encounter-roll-total")).to_have_text("35")
    expect(prompt).to_contain_text("取 17")
    shot(pl, "compound-result")
    expect(prompt).to_have_count(0)
    assert view()["game"]["initiative"][0]["score"] == 35
    expect(kp.get_by_test_id("tactical-open")).to_be_visible()
    expect(kp.get_by_text("自动 1d20", exact=True)).to_have_count(0)
    command(kp, "game.mode", kp.get_by_test_id("combat-toggle-mode"))
    command(kp, "game.next", kp.get_by_role("button", name="下一回合 →", exact=True))
    choose_tool(pl, "战斗")
    for page in (kp, pl):
        page.get_by_test_id("tactical-open").click()
    pl.get_by_test_id("encounter-action").select_option(label="蛛网")
    pl.locator('.tac-unit[data-cell="D2"]').tap()
    expect(pl.locator(".tac-tile.is-zone")).to_have_count(4)
    shot(pl, "web-aim")
    sent, result = command(pl, "game.encounter_act")
    assert (
        sent["to"] == "D2" and "target" not in sent and result["status"] == "resolved"
    )
    expect(kp.locator(".tac-tile.is-web")).to_have_count(4)
    assert len(view()["game"]["rolls"]) == 1
    with patch("game.secrets.randbelow", return_value=3):
        command(kp, "game.next", kp.locator(".tac-turns").get_by_text("下一位"))
    expect(kp.get_by_test_id("encounter-effects")).to_contain_text("束缚")
    shot(kp, "web-restrained")
    assert len(view()["game"]["rolls"]) == 2
    assert (
        next(c for c in view()["game"]["cards"] if c["id"] == owner)["core"]["法力"]
        == 2
    )
    kp.once("dialog", lambda dialog: dialog.accept())
    command(
        kp,
        "game.encounter_remove_effect",
        kp.get_by_test_id("encounter-remove-effect").last,
    )
    expect(pl.locator(".tac-tile.is-web")).to_have_count(0)
    expect(pl.get_by_test_id("encounter-effects")).to_have_count(0)
    assert not errors, errors
    kp.close()
    pl.close()
    print(
        "PASS compound initiative after refresh, four web tiles, turn-start restraint, removal"
    )


def percentile(browser, base, out):
    """Use a real room projection, including a 00 + 0 and a shared units die."""
    kp, pl = browser.new_page(), browser.new_page()
    errors = []
    pl.on("pageerror", lambda error: errors.append(str(error)))
    for page, name in [(kp, "守秘人"), (pl, "调查员")]:
        api(page, base, "register", dict(name=name, password=token_hex(16)))
    rid = api(kp, base, "rooms", dict(name="射击场", ruleset="coc"))["id"]
    room = "rooms/" + rid

    def act(op, page=kp, **data):
        return api(
            page,
            base,
            room + "/action",
            dict(id=uuid4().hex, op="game." + op, data=data),
        )

    api(pl, base, "join", dict(invite=api(kp, base, room)["invite"]))
    owner = api(pl, base, room)["me"]["id"]
    act("card_create", seat=owner, id=owner, name="调查员")
    act("encounter_auto", pl, enabled=False)
    spec = payload(owner, "coc")
    hero = spec["units"][0]
    hero["supplement"] = original("coc")
    shot = hero["actions"][0]
    hero["actions"] = [dict(shot, name="远射"), dict(shot, name="瞄准", bonus=1)]
    draft = act("encounter_prepare", **spec)
    act("encounter_confirm", **pair(draft))
    act("mode", mode="combat")
    act("next")
    pl.goto(base + "#room/" + rid)
    prompt = pl.get_by_test_id("encounter-roll-prompt")

    def roll(faces, expected):
        (req,) = api(pl, base, room)["game"]["encounters"]["rollRequests"]
        with patch("game.secrets.randbelow", side_effect=faces):
            data, _ = command(
                pl, "game.encounter_roll", pl.get_by_test_id("encounter-roll")
            )
        assert data == {"id": req["id"]}
        expect(pl.get_by_test_id("encounter-roll-total")).to_have_text(str(expected))
        result = api(pl, base, room)["game"]["rolls"][-1]
        assert (result["id"], result["total"]) == (req["rollId"], expected)
        expect(prompt.locator("canvas")).to_be_visible()

    for i, (label, faces, total) in enumerate(
        [("惩罚", [0, 0, 5], 100), ("奖励", [2, 8, 3], 32)]
    ):
        view = api(pl, base, room)
        active = view["game"]["encounters"]["active"]
        source, target = view["scenes"]["items"][0]["tokens"]
        act(
            "encounter_act",
            pl,
            id=active["id"],
            scene=active["scene"],
            turn=active["turn"],
            actor=source["id"],
            target=target["id"],
            action=i,
        )
        expect(prompt).to_contain_text(label)
        roll(faces, total)
        expect(prompt).to_contain_text(f"个位 {faces[0]}")
        if out:
            pl.screenshot(path=out / f"coc-{i}.png", animations="disabled")
        pl.get_by_test_id("encounter-roll-done").click()
        if i == 0:
            expect(prompt).to_have_count(0)
            act("next")
            act("next")
    expect(prompt).to_contain_text("伤害")
    roll([5, 4], 14)
    expect(prompt).to_have_count(0)
    assert len(api(pl, base, room)["game"]["rolls"]) == 3
    assert not errors, errors
    pl.close()
    kp.close()
    print("PASS CoC penalty 00 + 0, bonus with shared units and subsequent damage")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--out", type=Path, help="Optional screenshot directory")
    args = parser.parse_args()
    if args.out:
        args.out.mkdir(parents=True, exist_ok=True)
    with local_server() as address, sync_playwright() as pw:
        chromium = (
            pw.chromium.launch(executable_path=os.environ["CHROMIUM"], headless=True)
            if os.environ.get("CHROMIUM")
            else launch_browser(pw)
        )
        try:
            exercise(chromium, address, args.out)
            compound(chromium, address, args.out)
            percentile(chromium, address, args.out)
        finally:
            chromium.close()
