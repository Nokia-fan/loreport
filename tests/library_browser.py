"""Exercise the campaign library in real Chrome against a disposable local site."""

import argparse
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import uuid4
from zipfile import ZIP_DEFLATED, ZipFile

from playwright.sync_api import expect, sync_playwright

from browser_acceptance import local_server, register


CHAPTER = "雾港/主线/灯塔.md"
SUPPLEMENT = "外传/灯塔.md"
LITERAL = "航标[7].*"
MARKUP = '<img id="untrusted-note" src=x onerror="window.noteRan=true">'
SUMMARY = "潮汐退去后，调查灯塔地下室。"


def fixtures(root):
    chapter = root / CHAPTER
    chapter.parent.mkdir(parents=True)
    chapter.write_text(
        f"开场白\n{MARKUP}\n" + "潮声渐近。\n" * 800 + f"尾声 {LITERAL}",
        encoding="utf-8",
        newline="\n",
    )
    archive = root / "增补.zip"
    with ZipFile(archive, "w", ZIP_DEFLATED) as bundle:
        bundle.writestr(SUPPLEMENT, "航标7 的旧址。")
    return root / "雾港", archive


def open_panel(page, route):
    if route == "v3/":
        page.get_by_role("navigation", name="桌上工具").get_by_role(
            "button", name="团务", exact=True
        ).click()
    elif route == "v2/":
        page.get_by_role("button", name="工具栏", exact=True).click()
        page.get_by_test_id("right-tab-studio").click()
    else:
        page.locator('[data-panel="library"]').click()
    page.get_by_test_id("library-open").click()


def exercise(base, browser, route, width, folder, archive, screenshots):
    label = route.rstrip("/") or "classic"
    context = browser.new_context(viewport={"width": width, "height": 850})
    page = context.new_page()
    errors = []
    page.on("pageerror", lambda error: errors.append(str(error)))
    page.set_default_timeout(8000)
    register(page, base, "馆长" + label)
    rooms = base + "api/rooms/"
    rid, other = [
        context.request.post(rooms.rstrip("/"), data={"name": name}).json()["id"]
        for name in ("雾港", "雨城")
    ]
    endpoint = rooms + rid + "/library"
    page.goto(f"{base}{route}#room/{rid}")
    open_panel(page, route)
    dialog = page.get_by_test_id("library-dialog")
    expect(dialog).to_be_visible()

    def control(name):
        return dialog.get_by_test_id("library-" + name)

    def files():
        return {f["path"]: f for f in context.request.get(endpoint).json()["files"]}

    control("folder").set_input_files(folder)
    chapter = dialog.locator(f'[data-testid="library-file"][title="{CHAPTER}"]')
    expect(chapter).to_be_visible()
    invalid = archive.with_name("不合规.zip")
    with ZipFile(invalid, "w", ZIP_DEFLATED) as bundle:
        bundle.writestr("增补/正常.md", "不应部分写入")
        bundle.writestr("../越界.txt", "拒绝")
    with page.expect_response(lambda r: r.url == endpoint + "/import") as rejected:
        control("zip").set_input_files(invalid)
    assert rejected.value.status == 400
    expect(control("status")).to_have_class("failed")
    assert set(files()) == {CHAPTER}
    control("zip").set_input_files(archive)
    expect(control("file")).to_have_count(2)
    assert set(files()) == {CHAPTER, SUPPLEMENT}
    chapter.click()
    text = control("text")
    expect(text).to_contain_text(MARKUP)
    expect(text).not_to_contain_text(LITERAL)
    assert not page.evaluate(
        "Boolean(document.querySelector('#untrusted-note') || window.noteRan)"
    )
    control("next").click()
    expect(text).to_contain_text(LITERAL)
    control("prev").click()
    expect(text).to_contain_text("开场白")
    control("search").fill(LITERAL)
    control("search").press("Enter")
    expect(control("hit")).to_have_count(1)
    control("hit").click()
    expect(text).to_contain_text(LITERAL)
    control("kind").select_option("chapter")
    control("summary").fill(SUMMARY)
    control("pinned").check()
    control("current").check()
    with page.expect_response(
        lambda r: r.url == endpoint + "/update" and r.request.method == "POST"
    ) as saved:
        control("save").click()
    assert saved.value.ok
    record = files()[CHAPTER]
    assert record["summary"] == SUMMARY and record["kind"] == "chapter"
    assert record["pinned"] and record["current"]
    second = rooms + other + "/library"
    assert context.request.get(second).json()["files"] == []
    read = {"op": "read", "id": record["id"], "offset": 0}
    assert context.request.post(endpoint + "/query", data=read).ok
    denied = context.request.post(second + "/query", data=read)
    assert denied.status == 404 and "开场白" not in denied.text()
    control("close").click()
    expect(dialog).to_be_hidden()
    page.get_by_test_id("library-open").click()
    chapter.click()
    expect(control("summary")).to_have_value(SUMMARY)
    expect(control("kind")).to_have_value("chapter")
    expect(control("pinned")).to_be_checked()
    expect(control("current")).to_be_checked()
    assert dialog.evaluate("""el => {
        const rect = el.getBoundingClientRect();
        return rect.left >= 0 && rect.right <= innerWidth && el.scrollWidth <= el.clientWidth + 1;
    }""")
    if screenshots:
        page.screenshot(path=screenshots / f"{label}-{width}.png")
    page.once("dialog", lambda prompt: prompt.accept())
    control("delete").click()
    expect(control("file")).to_have_count(1)
    assert set(files()) == {SUPPLEMENT}
    control("file").click()
    expect(control("text")).to_contain_text("航标7")
    archived = context.request.post(rooms + rid + "/action", data={
        "op": "room.archive", "id": uuid4().hex, "data": {"archived": True},
    })
    assert archived.ok
    expect(dialog).to_have_count(0)
    expect(page.get_by_test_id("library-open")).to_have_count(0)
    assert context.request.get(endpoint).status == 403
    assert not errors, errors
    context.close()
    print(label, width, "passed", flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--screenshots", type=Path)
    args = parser.parse_args()
    with TemporaryDirectory(prefix="library-") as directory, local_server() as base:
        folder, archive = fixtures(Path(directory))
        with (
            sync_playwright() as playwright,
            playwright.chromium.launch(channel="chrome") as browser,
        ):
            for route, width in (("", 1280), ("v2/", 390), ("v3/", 360)):
                exercise(base, browser, route, width, folder, archive, args.screenshots)
