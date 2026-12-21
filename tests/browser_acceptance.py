"""Local Chrome acceptance. Run with Python 3.11+, Playwright and Chrome installed."""

from contextlib import contextmanager
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Thread
import sys

from playwright.sync_api import expect, sync_playwright

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from server import make_server


def launch_browser(p):
    try:
        return p.chromium.launch(headless=True)
    except Exception:
        return p.chromium.launch(channel="chrome", headless=True)


@contextmanager
def local_server():
    with TemporaryDirectory(prefix="byoh-browser-") as temporary:
        with make_server(
            "127.0.0.1", 0, Path(temporary) / "acceptance.sqlite3"
        ) as server:
            server.daemon_threads = False
            thread = Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                yield f"http://127.0.0.1:{server.server_port}/"
            finally:
                server.shutdown()
                thread.join()


def isolate_clipboard(context):
    context.add_init_script(
        """(() => {
          let copied = "";
          Object.defineProperty(navigator, "clipboard", {
            configurable: true,
            value: {
              readText: async () => copied,
              writeText: async (text) => { copied = String(text); },
            },
          });
          const execCommand = document.execCommand.bind(document);
          document.execCommand = (command, ...args) => {
            if (command.toLowerCase() !== "copy") return execCommand(command, ...args);
            const active = document.activeElement;
            copied = typeof active?.selectionStart === "number"
              ? active.value.slice(active.selectionStart, active.selectionEnd)
              : String(window.getSelection());
            return true;
          };
        })();"""
    )


def register(page, base, name, password="browser-fixture-password"):
    page.goto(base)
    page.locator("#bar").get_by_role("button", name="登录").click()
    dialog = page.get_by_role("dialog")
    dialog.get_by_role("button", name="注册", exact=True).click()
    dialog.get_by_label("账号名").fill(name)
    dialog.get_by_label("密码", exact=True).fill(password)
    dialog.get_by_role("button", name="创建账号").click()
    expect(page.get_by_role("heading", name="我的战役")).to_be_visible()


def login(page, base, name, password="browser-fixture-password"):
    page.goto(base)
    page.locator("#bar").get_by_role("button", name="登录").click()
    dialog = page.get_by_role("dialog")
    dialog.get_by_label("账号名").fill(name)
    dialog.get_by_label("密码", exact=True).fill(password)
    dialog.get_by_role("button", name="进入大厅").click()
    expect(page.get_by_role("heading", name="我的战役")).to_be_visible()


def logout(page):
    page.get_by_role("button", name="我的账号").click()
    page.get_by_role("button", name="退出登录").click()
    expect(page.locator("#bar").get_by_role("button", name="登录")).to_be_visible()


def open_tool(page, name):
    page.get_by_role("navigation", name="桌上工具").get_by_role("button", name=name, exact=True).click()


def create_room(page, name):
    page.get_by_role("button", name="创建战役").click()
    page.get_by_label("战役名称").fill(name)
    page.get_by_role("button", name="创建并入桌").click()
    expect(page.get_by_role("heading", name=name)).to_be_visible()
    expect(page.get_by_test_id("main-timeline")).to_be_visible()


def join_room(page, invite):
    page.get_by_role("button", name="凭码加入").click()
    page.get_by_label("邀请码", exact=True).fill(invite)
    page.get_by_role("button", name="加入战役").click()


def send(page, text):
    editor = page.get_by_test_id("composer-input")
    editor.fill(text)
    page.get_by_test_id("composer-send").click()
    expect(page.get_by_test_id("main-timeline")).to_contain_text(text)
    expect(editor).to_have_value("")


def scene(page, kind, name):
    page.get_by_role("navigation", name="桌上工具").get_by_role("button", name="场景").click()
    page.get_by_role("button", name="+ 地图" if kind == "map" else "+ 白板").click()
    editor = page.get_by_role("dialog")
    editor.get_by_label("场景名称").fill(name)
    editor.get_by_role("button", name="创建", exact=True).click()
    expect(page.get_by_test_id("scene-select").locator("option").filter(has_text=name)).to_have_count(1)


def verify_width(page, width):
    page.set_viewport_size({"width": width, "height": 850})
    actual = page.evaluate("document.documentElement.scrollWidth")
    assert actual == width, f"{width}px viewport scrolls horizontally to {actual}px"


def verify_entry(page, base, fragment=""):
    expect(page.locator("[data-ui-version], .ui-switcher, [data-testid^=ui-switch]")).to_have_count(0)
    expect(page.get_by_role("navigation", name="界面切换")).to_have_count(0)
    assert page.url == base + fragment, page.url
    assert not page.evaluate("""() => [...document.querySelectorAll("a[href]")].some(a =>
        a.origin === location.origin && (/^\/v[23](?:\/|$)/.test(a.pathname) || new URL(a.href).searchParams.has("ui"))
    )""")
    assert not any(label in page.locator("#bar").inner_text() for label in ("经典版", "V2", "V3"))


def acceptance(base, browser, screenshots=None):
    host = browser.new_page(viewport={"width": 1440, "height": 950}, accept_downloads=True)
    player = browser.new_page(viewport={"width": 1440, "height": 950})
    errors = []
    retired = {"app.js", "ui-versions.js", "room.js", "style.css", "game.js", "scenes.js"}
    for page in (host, player):
        page.set_default_timeout(8000)
        page.on("pageerror", lambda error: errors.append(str(error)))
        page.on("response", lambda r: errors.append((r.status, r.url)) if r.status >= 400 else None)
        page.on("request", lambda r: errors.append(r.url) if r.url.removeprefix(base) in retired else None)
    host.add_init_script("localStorage.setItem('loreport_ui_version', 'classic')")
    host.goto(base + "v3/?ui=classic")
    expect(host.get_by_role("button", name="创建战役")).to_be_visible()
    verify_entry(host, base)
    verify_width(host, 320)
    verify_width(host, 1440)
    register(host, base, "示例主持")
    register(player, base, "示例调查员")
    verify_entry(host, base)
    # Old deep links still lead to the intended panel without ever switching products.
    for path, destination, test_id in (
        ("v2/?ui=v2#cards", "#cards", "vault-root"),
        ("index.html?ui=classic#agents", "#agents", None),
    ):
        host.goto(base + path)
        panel = host.get_by_test_id(test_id) if test_id else host.get_by_role("region", name="我的 AI")
        expect(panel).to_be_visible()
        verify_entry(host, base, destination)
    host.get_by_role("link", name="战役大厅").click()
    create_room(host, "雾港调查")
    fragment = "#" + host.url.split("#")[1]
    verify_entry(host, base, fragment)
    room_url = base + "api/rooms/" + fragment.split("/")[-1]
    host_view = host.request.get(room_url).json()
    join_room(player, host_view["invite"])
    expect(player.get_by_role("heading", name="雾港调查")).to_be_visible()
    expect(host.locator(".party-list")).to_contain_text("示例调查员")
    player_view = player.request.get(room_url).json()
    assert host_view["me"]["role"] == "kp" and player_view["me"]["role"] == "pl"
    assert host_view["me"]["id"] != player_view["me"]["id"]
    expect(player.get_by_role("button", name="邀请团友")).to_have_count(0)
    # A signed-out bookmark should resume its room directly after login.
    player.get_by_role("link", name="返回战役大厅").click()
    expect(player.get_by_role("heading", name="我的战役")).to_be_visible()
    logout(player)
    player.goto(base + "v3/index.html?ui=v2&room=" + fragment.split("/")[-1])
    dialog = player.get_by_role("dialog", name="登录幕间")
    dialog.get_by_label("账号名").fill("示例调查员")
    dialog.get_by_label("密码", exact=True).fill("browser-fixture-password")
    dialog.get_by_role("button", name="进入大厅").click()
    expect(player.get_by_role("heading", name="雾港调查")).to_be_visible()
    verify_entry(player, base, fragment)
    send(host, "窗外，雾笼罩了港口。")
    feed = player.get_by_test_id("main-timeline")
    expect(feed).to_contain_text("窗外，雾笼罩了港口。")
    delta = player.request.get(room_url + "?after=" + str(player_view["revision"])).json()
    assert delta["eventsDelta"] and [e["text"] for e in delta["events"]] == ["窗外，雾笼罩了港口。"]
    message = host.get_by_test_id("timeline-message").filter(has_text="窗外")
    message.hover()
    message.get_by_role("button", name="编辑").click()
    host.get_by_label("消息正文").fill("钟声越过港口。")
    host.get_by_role("button", name="保存修订").click()
    expect(feed).to_contain_text("钟声越过港口。")
    expect(feed).not_to_contain_text("窗外")
    host.get_by_role("button", name="新建私聊").click()
    dialog = host.get_by_role("dialog")
    dialog.get_by_label("频道名称").fill("调查备忘")
    dialog.get_by_label("示例调查员", exact=True).check()
    dialog.get_by_role("button", name="创建私聊").click()
    expect(host.get_by_label("私聊和终端")).not_to_have_value("")
    send(host, "私聊调查备忘。")
    expect(feed).not_to_contain_text("私聊调查备忘。")
    host.get_by_role("button", name="场内", exact=True).click()
    if screenshots:
        screenshots.mkdir(parents=True, exist_ok=True)
        host.screenshot(path=screenshots / "room-desktop.png", animations="disabled")
    open_tool(host, "团务")
    host.once("dialog", lambda dialog: dialog.accept())
    host.get_by_role("button", name="结团封存").click()
    expect(player.get_by_test_id("composer-input")).to_be_disabled()
    host.get_by_role("button", name="场外", exact=True).click()
    send(host, "今晚的调查先到这里。")
    for label, story_only in (("完整战报 HTML", False), ("纯故事版 HTML", True)):
        with host.expect_download() as download:
            host.get_by_role("link", name=label).click()
        content = download.value.path().read_text(encoding="utf-8")
        assert "钟声越过港口" in content
        assert ("今晚的调查" in content) != story_only
        assert "私聊调查备忘" not in content
    for page in (host, player):
        page.get_by_role("link", name="返回战役大厅").click()
        expect(page.get_by_text("已封存", exact=True).first).to_be_visible()
        page.get_by_role("button", name="团友闲聊").click()
        expect(page.get_by_role("heading", name="团友闲聊")).to_be_visible()
    send(host, "团友大厅测试消息")
    expect(player.get_by_test_id("main-timeline")).to_contain_text("团友大厅测试消息")
    assert not errors, errors


if __name__ == "__main__":
    with local_server() as base, sync_playwright() as playwright:
        browser = playwright.chromium.launch(channel="chrome")
        acceptance(base, browser, Path(sys.argv[1]) if len(sys.argv) > 1 else None)
        print("Chrome browser acceptance passed")
