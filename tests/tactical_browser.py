"""Tactical browser acceptance using a temporary server, KP, player and no AI provider."""

import argparse
import json
import os
import re
from pathlib import Path
from secrets import token_hex
from uuid import uuid4

from playwright.sync_api import expect, sync_playwright

from browser_acceptance import launch_browser, local_server
from test_media import make_png
from v3_browser_acceptance import choose_tool

ASSETS = Path(__file__).resolve().parents[1] / "web/v3/media/tactical"


def api(page, base, path, body=None):
    url = base + "api/" + path
    if body is not None:
        res = page.request.post(url, data=body, headers={"Origin": base.rstrip("/")})
    else:
        res = page.request.get(url)
    assert res.ok, (res.status, res.text()[:160])
    return res.json()


def on_field(page, at, unit=False):
    return page.locator((".tac-unit" if unit else ".tac-tile") + f'[data-cell="{at}"]')


def mode(page, name):
    page.locator(f'[data-mode="{name}"]').click()


def command(page, expected, trigger=None):
    with page.expect_response(lambda r: r.request.method == "POST" and r.url.endswith("/action")) as future:
        (trigger or page.get_by_test_id("tactical-confirm")).click()
    res = future.value
    assert res.ok, (res.status, res.text()[:160])
    sent = res.request.post_data_json
    assert sent["id"] and sent["op"] == expected
    return sent["data"], res.json()


def exercise(browser, base, system, template, out):
    errors = []
    kp = browser.new_page(viewport={"width": 1440, "height": 900})
    pl = browser.new_page(viewport={"width": 390, "height": 844}, has_touch=True, is_mobile=True)
    for page, name in [(kp, "主持"), (pl, "旅人")]:
        page.set_default_timeout(6500)
        page.on("pageerror", lambda error: errors.append(str(error)))
        api(page, base, "register", {"name": name + system, "password": token_hex(16)})
    rid = api(kp, base, "rooms", {"name": "渡口 " + system, "ruleset": system})["id"]
    path = "rooms/" + rid

    def view(page=kp):
        return api(page, base, path)

    def act(op, **args):
        return api(kp, base, path + "/action", {"id": uuid4().hex, "op": op, "data": args})

    def shot(page, kind):
        if out:
            expect(page.locator("#toast-layer .toast")).to_have_count(0)
            expect(page.locator(".tac-fx")).to_have_count(0)
            page.wait_for_timeout(350)
            page.screenshot(path=out / f"{system}-{kind}.png")

    api(pl, base, "join", {"invite": view()["invite"]})
    owner = view(pl)["me"]["id"]
    spec = json.loads((ASSETS / f"{template}.json").read_text("utf-8"))
    units = []
    for i, t in enumerate(spec["tokens"]):
        t["initiative"] = "actor-" + str(i)
        units.append({"id": t["initiative"], "name": t["name"], "score": 20 - i})
    units[0].update(seat=owner, card=owner)
    act("game.card_create", seat=owner, id=owner, name="旅人")
    act("game.st", card=owner, text="HP12 HP_MAX18")
    act("game.unit_batch", units=units)
    act("room.settings", map_move_approval=True)
    kp.goto(base + "#room/" + rid)
    choose_tool(kp, "战斗")
    kp.get_by_test_id("tactical-design").click()
    editor = kp.get_by_test_id("tactical-json")
    expect(editor).to_have_value(re.compile(".*actor-0.*", re.S))
    editor.fill(json.dumps({"op": "scene.tactical", "data": spec}, ensure_ascii=False))
    preview = kp.get_by_test_id("tactical-preview")
    preview.click()
    expect(kp.locator(".tac-draft .tac-unit")).to_have_count(len(units))
    expect(kp.locator(".tac-draft")).to_contain_text("尚未发布")
    assert view()["scenes"]["items"] == []
    shot(kp, "preview")
    preview.click()
    assert json.loads(editor.input_value())["data"] == spec
    if system != "dnd":
        editor.fill(json.dumps(spec, ensure_ascii=False))
    _, created = command(kp, "scene.tactical", kp.get_by_test_id("tactical-create"))
    sid = created["id"]
    act("game.mode", mode="combat")
    act("game.next")
    pl.goto(base + "#room/" + rid)
    choose_tool(pl, "战斗")
    for page in (kp, pl):
        page.get_by_test_id("tactical-open").click()
        expect(page.locator(".tac-unit.is-current")).to_have_count(1)
        expect(page.locator(".tac-unit")).to_have_count(len(units))
    assert not pl.get_by_test_id("tactical-design").count()
    if system == "dnd":
        source, target, dest = "B4", "G2", "B5"
    elif system == "coc":
        source, target, dest = "B3", "J4", "C3"
    else:
        source, target, dest = "C8", "D2", "C7"
    expect(pl.locator(".tac-bio")).to_contain_text("12 / 18")
    if system == "custom":
        act("scene.settings", scene=sid, tiles={"D6": "."})
        expect(on_field(pl, "D6")).to_have_attribute("data-kind", "floor")
    mode(kp, "ranged")
    on_field(kp, target, True).click()
    shot(kp, "desktop")
    mode(pl, "ranged")
    on_field(pl, target, True).tap()
    if system == "dnd":
        pl.get_by_label("加值", exact=True).fill("4")
        pl.get_by_label("方式", exact=True).select_option("advantage")
        expect(pl.locator(".tac-hint")).to_contain_text("掩体")
    elif system == "coc":
        pl.get_by_label("技能值", exact=True).fill("60")
        pl.get_by_label("方式", exact=True).select_option("-1")
    else:
        pl.get_by_label("骰式", exact=True).fill("2d6+1")
    shot(pl, "phone")
    if system == "dnd":
        pl.locator(".tac-zoom").get_by_text("格号").tap()
        expect(pl.locator(".tac-plane.is-labelled")).to_have_count(1)
        pl.locator(".tac-zoom").get_by_text("格号").tap()
        guard = view()["scenes"]["items"][0]["tokens"][-1]["id"]
        act("scene.token", scene=sid, id=guard, at="H2")
        expect(pl.get_by_test_id("tactical-confirm")).to_be_disabled()
        expect(pl.locator(".tac-result")).to_contain_text("目标位置已变")
        act("scene.token", scene=sid, id=guard, at=target, visibility=[owner])
        on_field(pl, target, True).tap()
        visibility = pl.get_by_label("骰点可见范围", exact=True)
        expect(visibility).to_be_disabled()
        expect(visibility).to_have_value("self_gm")
        act("scene.token", scene=sid, id=guard, visibility="all")
        expect(visibility).to_be_enabled()
        visibility.select_option("public")
        assert view()["game"]["rolls"] == []
    sent, roll = command(pl, "game.roll")
    expect(kp.locator(".tac-fx[data-fx=ranged]")).to_have_count(1)
    expect(kp.locator(".tac-result")).to_contain_text(str(roll["total"]))
    assert view()["scenes"]["items"][0]["effects"][-1]["roll"] == roll["id"]
    assert sent["system"] == ("generic" if system == "custom" else system)
    if system == "dnd":
        assert sent["advantage"] == "advantage" and sent["modifier"] == 4
        for text in ("1d8+12","1d20优势+1d8+12"):
            pl.get_by_label("加值", exact=True).fill(text)
            if "优势" in text:
                pl.get_by_label("方式", exact=True).select_option("normal")
            request, rolled = command(pl,"game.roll")
            result=view()["game"]["rolls"][-1]
            d20, extra = result["detail"]
            assert len(d20["values"])==2 and d20["chosen"]==max(d20["values"])
            assert extra["dice"]=="1d8" and len(extra["values"])==1 and d20["modifier"]==12
            assert result["total"]==rolled["total"]==d20["chosen"]+12+extra["values"][0]
            assert request["expression"]==(text if "优势" in text else "1d20")
            roll=rolled
    if system == "coc":
        assert sent["bonus"] == -1 and sent["target"] == 60
    assert roll["total"] == view()["game"]["rolls"][-1]["total"]
    expect(pl.locator(".tac-result")).to_contain_text("确认结算")
    mode(pl, "area")
    on_field(pl, target, True).tap()
    expect(pl.locator(".tac-hint")).to_contain_text("范围内")
    mode(pl, "move")
    on_field(pl, dest).tap()
    shot(pl, "move")
    _, receipt = command(pl, "scene.move")
    assert receipt["pending"] and receipt["cost"] == 1
    assert view()["scenes"]["items"][0]["tokens"][0]["at"] == source
    command(kp, "scene.approve", kp.locator(".tac-queue").get_by_text("批准"))
    expect(on_field(pl, dest, True)).to_be_visible()
    if system == "dnd":
        mode(kp, "heal")
        on_field(kp, dest, True).click()
        kp.locator(".tac-settle summary").click()
        kp.locator(".tac-settle").get_by_label("HP 变化").fill("3")
        command(kp, "game.change", kp.get_by_text("提交增减"))
        expect(pl.locator(".tac-bio")).to_contain_text("15 / 18")
        kp.locator(".tac-settle").get_by_label("状态").fill("祝福")
        command(kp, "game.change", kp.get_by_text("提交状态"))
        expect(pl.locator(".tac-bio")).to_contain_text("祝福")
        token_id = view()["scenes"]["items"][0]["tokens"][0]["id"]
        act("scene.token", scene=sid, id=token_id, art="pin")
        response = pl.request.post(base + "api/me/avatar", data=make_png(),
                                   headers={"Origin": base.rstrip("/"), "Content-Type": "image/png"})
        assert response.ok
        expected = response.json()["avatar"]
        img = on_field(kp, dest, True).locator(".tac-pin img")
        expect(img).to_have_attribute("src", expected)
        img.evaluate("image => image.decode()")
        api(pl, base, "me/avatar/delete", {})
        expect(img).to_have_count(0)
    command(pl, "game.end_turn", pl.locator(".tac-turns").get_by_text("结束行动"))
    command(kp, "game.next", kp.locator(".tac-turns").get_by_text("下一位"))
    expect(pl.locator(".tac-round")).to_contain_text(units[1]["name"])
    for w, h in ((320, 568), (844, 390), (768, 1024), (390, 844)):
        pl.set_viewport_size({"width": w, "height": h})
        pl.wait_for_function("""() => {
          const body = document.querySelector('.tac-modal');
          return body.scrollWidth <= body.clientWidth + 1 && body.getBoundingClientRect().bottom <= innerHeight + 1;
        }""")
    new = act("scene.create", kind="map", name="沙洲")["id"]
    act("scene.activate", scene=new)
    for page in (kp, pl):
        expect(page.locator(".tac-modal")).to_have_count(0)
        expect(page.get_by_test_id("tactical-open")).to_have_count(0)
        page.close()
    assert not errors, errors
    print("PASS", system, template, flush=True)


def exercise_control(browser, base):
    errors = []
    pages = [browser.new_page(viewport={"width": 1440, "height": 900}) for _ in range(3)]
    kp, owner, proxy = pages
    for page, name in zip(pages, ("主持战棋", "玩家甲", "代理乙")):
        page.set_default_timeout(6500)
        page.on("pageerror", lambda error: errors.append(str(error)))
        api(page, base, "register", {"name": name, "password": token_hex(16)})
    rid = api(kp, base, "rooms", {"name": "代理战斗", "ruleset": "dnd"})["id"]
    path = "rooms/" + rid

    def view(page=kp):
        return api(page, base, path)

    def act(op, **data):
        return api(kp, base, path + "/action", {"id": uuid4().hex, "op": op, "data": data})

    for player in (owner, proxy):
        api(player, base, "join", {"invite": view()["invite"]})
    seat = view(owner)["me"]["id"]
    act("game.unit", id="hero", name="弓手", score=20, seat=seat, controller=view(proxy)["me"]["id"])
    act("game.unit", id="beast", name="怪物", score=10)
    act("room.settings", map_move_approval=True)
    sid = act("scene.tactical", version=1, name="哨站", theme="harbor", fog=False,
              rows=["......"] * 6, tokens=[
                  {"at": "B2", "initiative": "hero", "side": "party", "art": "archer"},
                  {"at": "B5", "name": "随从", "seat": seat, "side": "party", "art": "mage"},
                  {"at": "E2", "initiative": "beast", "side": "hostile", "art": "beast"},
              ])["id"]
    tokens = {t["at"]: t["id"] for t in view()["scenes"]["items"][0]["tokens"]}
    act("game.mode", mode="combat")
    act("game.next")
    for page in pages:
        page.goto(base + "#room/" + rid)
        choose_tool(page, "战斗")
        page.get_by_test_id("tactical-open").click()
        expect(page.locator(".tac-unit.is-current")).to_have_attribute("data-cell", "B2")

    def move(page, source, dest):
        mode(page, "inspect")
        on_field(page, source, True).click()
        mode(page, "move")
        on_field(page, dest).click()
        return page.get_by_test_id("tactical-confirm")

    expect(move(owner, "B2", "B3")).to_be_disabled()
    expect(move(proxy, "B2", "B3")).to_be_enabled()
    sent, receipt = command(proxy, "scene.move")
    assert sent["id"] == tokens["B2"] and receipt["pending"]
    for page in pages:
        expect(on_field(page, "B2", True)).to_be_visible()
    command(kp, "scene.approve", kp.locator(".tac-queue").get_by_text("批准"))
    for page in pages:
        expect(page.locator(".tac-unit.is-current")).to_have_attribute("data-cell", "B3")
    act("game.unit", id="hero", controller=None)
    expect(move(owner, "B3", "C3")).to_be_enabled()
    expect(move(owner, "B5", "C5")).to_be_disabled()
    expect(move(proxy, "B3", "C3")).to_be_disabled()

    for page in pages:
        mode(page, "inspect")
        on_field(page, "E2", True).click()
        expect(page.locator(".tac-bio")).to_contain_text("怪物")
        if page != kp:
            expect(page.get_by_test_id("tactical-retire")).to_have_count(0)

    posts = []
    dialogs = []

    def record(request):
        if request.method == "POST" and request.url.endswith("/action"):
            posts.append(request.post_data_json)

    def decide(dialog):
        dialogs.append(dialog.type)
        if len(dialogs) == 1:
            dialog.dismiss()
        else:
            dialog.accept()

    kp.on("request", record)
    kp.on("dialog", decide)
    retire = kp.get_by_test_id("tactical-retire")
    retire.click()
    expect(on_field(kp, "E2", True)).to_be_visible()
    assert [u["id"] for u in view()["game"]["initiative"]] == ["hero", "beast"]
    assert dialogs == ["confirm"] and not posts
    sent, _ = command(kp, "game.unit_remove", retire)
    assert sent == {"id": "beast", "scene": sid, "token": tokens["E2"]}
    for page in pages:
        expect(on_field(page, "E2", True)).to_have_count(0)
        expect(page.locator(".tac-unit.is-current")).to_have_attribute("data-cell", "B3")
        state = view(page)
        game = state["game"]
        assert [u["id"] for u in game["initiative"]] == ["hero"]
        assert game["current"] == "hero" and game["round"] == 1 and not game["ended"]
        assert {t["at"]: t["id"] for t in state["scenes"]["items"][0]["tokens"]} == {
            "B3": tokens["B2"], "B5": tokens["B5"]}
    assert dialogs == ["confirm", "confirm"] and len(posts) == 1
    for page in pages:
        page.close()
    assert not errors, errors
    print("PASS tactical control and retirement", flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--out", type=Path, help="Optional screenshot directory")
    args = parser.parse_args()
    if args.out:
        args.out.mkdir(parents=True, exist_ok=True)
    with local_server() as address, sync_playwright() as pw:
        chromium = (pw.chromium.launch(executable_path=os.environ["CHROMIUM"], headless=True)
                    if os.environ.get("CHROMIUM") else launch_browser(pw))
        try:
            for pair in [("dnd", "harbor"), ("coc", "marsh"), ("custom", "keep")]:
                exercise(chromium, address, *pair, args.out)
            exercise_control(chromium, address)
        finally:
            chromium.close()
