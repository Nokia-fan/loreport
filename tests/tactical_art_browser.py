"""Temporary CoC room: tactical library, private uploads and personal background."""

import argparse
import json
from pathlib import Path
from secrets import token_hex

from tactical_browser import ASSETS, api, choose_tool, command, expect, launch_browser, local_server, sync_playwright

PROPS = {"desk": "cover", "chairs": "difficult", "electric": "hazard", "rubble": "difficult"}


def exercise(browser, base, out):
    kp = browser.new_page(viewport={"width": 1470, "height": 960})
    pl = browser.new_page(viewport={"width": 390, "height": 844}, is_mobile=True, has_touch=True)
    errors, images = [], set()

    def inspect(response):
        if response.request.resource_type != "image":
            return
        if not response.ok and response.status != 304:
            errors.append((response.url, response.status))
        images.add(response.url.split("/")[-1])

    def shot(page, name):
        if out:
            expect(page.locator("#toast-layer .toast")).to_have_count(0)
            page.evaluate("document.fonts.ready")
            page.wait_for_timeout(300)
            page.screenshot(path=out / (name + ".png"), animations="disabled")

    for page, name in ((kp, "主持"), (pl, "调查员")):
        page.on("pageerror", lambda err: errors.append(str(err)))
        page.on("response", inspect)
        page.set_default_timeout(8500)
        api(page, base, "register", {"name": name, "password": token_hex(15)})
    rid = api(kp, base, "rooms", {"name": "金菊救济院", "ruleset": "coc"})["id"]
    room = "rooms/" + rid
    api(pl, base, "join", {"invite": api(kp, base, room)["invite"]})
    seat = api(pl, base, room)["me"]["id"]
    for page in (kp, pl):
        page.goto(base + "#room/" + rid)
        choose_tool(page, "战斗")
        page.get_by_test_id("tactical-assets").click()
    expect(pl.get_by_test_id("tactical-design")).to_have_count(0)
    expect(kp.get_by_test_id("art-apply")).to_be_hidden()

    def tab(page, kind):
        page.locator(".art-tabs [data-kind=" + kind + "]").click()

    def option(page, ref):
        return page.locator(f'.art-gallery [data-art="{ref}"]')

    def upload(kind, name, file):
        tab(pl, kind)
        pl.get_by_test_id("art-file").set_input_files(ASSETS / file)
        pl.get_by_label("素材名称").fill(name)
        with pl.expect_response(lambda r: r.request.method == "POST" and "tactical-assets?" in r.url) as posted:
            pl.get_by_test_id("art-upload").click()
        assert posted.value.ok
        ref, = [item["id"] for item in api(pl, base, room)["tacticalAssets"]
                if item["name"] == name and item["kind"] == kind and item["own"]]
        expect(option(pl, ref)).to_have_attribute("aria-pressed", "true")
        tab(kp, kind)
        expect(option(kp, ref)).to_be_visible()
        return ref

    bg = upload("background", "本团石板街", "street.webp")
    shot(pl, "phone-library")
    token = upload("token", "随行医生", "nurse.webp")
    shot(kp, "token-library")
    prop = upload("terrain", "走廊碎石", "rubble.webp")
    shot(kp, "terrain-library")
    for page in (kp, pl):
        page.get_by_label("关闭弹窗").click()
    kp.get_by_test_id("tactical-design").click()
    editor = kp.get_by_test_id("tactical-json")
    spec = dict(
        version=1, name="金菊救济院大厅", fog=False, unit="米", theme="hall",
        rows=["#####.#####", "#.........#", "#.......E.#", "#.........#", "#......C..#",
              "#...D.....#", "#......R..#", "#.........#", "#.........#", "#.........#", "###########"],
        tokens=[dict(at="F2", name="陈澄", seat=seat, art="detective", side="party"),
                dict(at="C5", name="护士小方", art="nurse"), dict(at="E8", name="畸兽", art="beast", side="hostile"),
                dict(at="B9", name="伏哨", art="cultist", side="hostile", visibility=[]),
                dict(at="H8", name="管家", art="civilian"), dict(at="I4", name="巡警", art="officer")],
        legend={k: dict(kind=PROPS[art], art=art, name=name) for k, art, name in [
            ("E", "electric", "裸露电线"), ("D", "desk", "橡木桌"), ("C", "chairs", "倒椅"), ("R", "rubble", "碎石")]})
    editor.fill(json.dumps(spec, ensure_ascii=False))
    kp.get_by_test_id("tactical-preview").click()
    expect(kp.locator(".tac-draft .tac-decor")).to_have_count(4)
    _, created = command(kp, "scene.tactical", kp.get_by_test_id("tactical-create"))
    sid = created["id"]
    for page, count in ((kp, 6), (pl, 5)):
        page.get_by_test_id("tactical-open").click()
        expect(page.locator(".tac-unit")).to_have_count(count)
        expect(page.locator(".tac-field")).to_have_attribute("data-theme", "hall")
        expect(page.locator(".tac-decor")).to_have_count(4)
        if page is pl:
            expect(page.locator(".tac-modal")).not_to_contain_text("伏哨")
        shot(page, "host-hall" if page is kp else "phone-hall")
        page.get_by_label("关闭弹窗").click()
    for key in ["nurse", "civilian", "officer", "cultist", "street", "hall", *PROPS]:
        assert key + ".webp" in images, (key, images)
    pl.get_by_test_id("tactical-assets").click()
    option(pl, bg).click()
    pl.get_by_test_id("art-apply").click()
    pl.get_by_test_id("tactical-open").click()
    expect(pl.locator(".tac-field")).to_have_attribute("data-theme", "uploaded")
    assert api(kp, base, room)["scenes"]["items"][0]["tactical"]["theme"] == "hall"
    pl.get_by_label("关闭弹窗").click()
    pl.get_by_test_id("tactical-assets").click()
    pl.get_by_role("button", name="跟随主持").click()
    for kind, ref, op in [("token", token, "scene.token"), ("terrain", prop, "scene.settings"),
                           ("background", bg, "scene.settings")]:
        kp.get_by_test_id("tactical-assets").click()
        tab(kp, kind)
        option(kp, ref).click()
        if kind == "token":
            kp.get_by_label("目标棋子").select_option(index=0)
        elif kind == "terrain":
            kp.get_by_label("格号", exact=True).fill("D8")
            kp.get_by_label("通行规则").select_option("difficult")
        else:
            shot(kp, "background-library")
        sent, _ = command(kp, op, kp.get_by_test_id("art-apply"))
        assert ref in json.dumps(sent) and sent["scene"] == sid
    kp.get_by_test_id("tactical-open").click()
    expect(kp.locator(".tac-field")).to_have_attribute("data-theme", "uploaded")
    expect(kp.locator(".tac-unit .tac-uploaded")).to_have_count(1)
    expect(kp.locator('.tac-tile[data-cell="D8"]')).to_have_attribute("data-kind", "difficult")
    shot(kp, "room-materials")
    kp.get_by_label("关闭弹窗").click()
    # A draft can switch between supplied templates without posting a new scene.
    kp.get_by_test_id("tactical-design").click()
    for template, title in [("hall", "金菊救济院"), ("street", "雨夜街口")]:
        kp.get_by_label("地图示例").select_option(template)
        kp.get_by_role("button", name="载入示例").click()
        kp.wait_for_function("s => document.querySelector('[data-testid=tactical-json]').value.includes(s)", arg=title)
        kp.get_by_test_id("tactical-preview").click()
        expect(kp.locator(".tac-draft .tac-field")).to_have_attribute("data-theme", template)
        kp.get_by_test_id("tactical-preview").click()
    kp.get_by_label("关闭弹窗").click()
    assert len(api(kp, base, room)["scenes"]["items"]) == 1
    pl.get_by_test_id("tactical-assets").click()
    api(kp, base, room + "/action", dict(op="seat.update", id=token_hex(12), data=dict(seat=seat, role="observer")))
    expect(pl.locator(".tac-library")).to_have_count(0)
    expect(pl.get_by_test_id("tactical-assets")).to_have_count(0)
    assert not errors, errors
    for page in (kp, pl):
        page.close()
    print("PASS desktop and mobile, 10 stock images, 3 uploads, permissions, personal and shared appearance")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--out", type=Path)
    args = parser.parse_args()
    if args.out:
        args.out.mkdir(parents=True, exist_ok=True)
    with local_server() as url, sync_playwright() as pw:
        browser = launch_browser(pw)
        try:
            exercise(browser, url, args.out)
        finally:
            browser.close()
