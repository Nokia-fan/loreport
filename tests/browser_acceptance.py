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


def register(page, base, name):
    page.goto(base)
    page.get_by_role("tab", name="注册").click()
    page.get_by_label("名字").fill(name)
    page.get_by_label("密码").fill("browser-fixture-password")
    page.get_by_role("button", name="创建账号").click()
    expect(page.get_by_role("heading", name="我的房间")).to_be_visible()


def send(page, text):
    page.locator('[data-form="chat"] textarea').fill(text)
    page.locator('[data-form="chat"] textarea').press("Enter")
    expect(
        page.locator("[data-messages]").get_by_text(text, exact=True)
    ).to_be_visible()


def scene(page, kind, name):
    page.locator("[data-scenes]").get_by_role("button", name="新建", exact=True).click()
    editor = page.get_by_role("dialog")
    editor.get_by_label("场景类型").select_option(kind)
    editor.get_by_label("名称", exact=True).fill(name)
    editor.get_by_role("button", name="保存", exact=True).click()
    expect(
        page.get_by_label("场景", exact=True).locator("option").filter(has_text=name)
    ).to_have_count(1)


def verify_width(page, width):
    page.set_viewport_size({"width": width, "height": 850})
    actual = page.evaluate("document.documentElement.scrollWidth")
    assert actual == width, f"{width}px viewport scrolls horizontally to {actual}px"


def acceptance(base, browser, screenshots=None):
    host_context = browser.new_context(
        accept_downloads=True, viewport={"width": 1440, "height": 950}
    )
    player_context = browser.new_context(
        accept_downloads=True, viewport={"width": 1440, "height": 950}
    )
    host, player = host_context.new_page(), player_context.new_page()
    errors = []
    for page in (host, player):
        page.set_default_timeout(8000)
        page.on("pageerror", lambda error: errors.append(str(error)))
        page.on(
            "console",
            lambda message: (
                errors.append(message.text) if message.type == "error" else None
            ),
        )

    register(host, base, "示例主持")
    register(player, base, "示例调查员")
    player.get_by_role("button", name="退出登录").click()
    expect(player.get_by_role("tab", name="登录")).to_be_visible()
    expect(player.locator(".auth-topbar").get_by_test_id("ui-switcher")).to_be_visible()
    expect(player.get_by_test_id("ui-switch-classic")).to_have_attribute("aria-current", "page")
    expect(player.get_by_test_id("ui-switch-v2")).to_have_count(0)
    expect(player.get_by_test_id("ui-switch-v3")).to_be_visible()
    expect(player.locator(".auth-bottom")).to_have_count(0)
    expect(player.locator("a[href^='/v3']:not([data-testid='ui-switch-v3'])")).to_have_count(0)
    verify_width(player, 320)
    player.set_viewport_size({"width": 1440, "height": 950})
    player.get_by_label("名字").fill("示例调查员")
    player.get_by_label("密码").fill("browser-fixture-password")
    player.get_by_role("button", name="登录", exact=True).click()
    expect(player.get_by_role("heading", name="我的房间")).to_be_visible()
    verify_width(player, 320)
    player.set_viewport_size({"width": 1440, "height": 950})
    expect(host.locator(".lobby-header").get_by_test_id("ui-switcher")).to_be_visible()
    expect(host.get_by_test_id("ui-switch-classic")).to_have_attribute("aria-current", "page")
    expect(host.get_by_test_id("ui-switch-v2")).to_have_count(0)
    expect(host.get_by_test_id("ui-switch-v3")).to_be_visible()
    expect(host.locator(".lobby-footer a[href^='/v3']")).to_have_count(0)
    host.get_by_label("房间名称").fill("雾港调查")
    host.get_by_label("规则系统").select_option("coc")
    host.locator("#create-form").get_by_role("button", name="创建房间").click()
    expect(host.locator("[data-room-name]")).to_have_text("雾港调查")
    expect(host.locator("[data-room-ruleset]")).to_have_attribute("data-ruleset", "coc")
    expect(host.locator(".room-header").get_by_test_id("ui-switcher")).to_be_visible()
    expect(host.get_by_test_id("ui-switch-classic")).to_have_attribute("aria-current", "page")
    expect(host.get_by_test_id("ui-switch-v2")).to_have_count(0)
    expect(host.get_by_test_id("ui-switch-v3")).to_be_visible()
    # CoC ruleset strictly filters out D&D-only controls.
    expect(host.locator("[data-game] [data-ruleset-only='coc']")).to_be_visible()
    expect(host.locator("[data-game] [data-ruleset-only='dnd']")).to_be_hidden()
    expect(host.locator("[data-game]").get_by_label("奖惩骰")).to_be_visible()
    expect(host.locator("[data-game]").get_by_label("优势或劣势")).to_be_hidden()
    tabs = host.locator(".room-tabs")
    for width in (320, 800, 801, 820, 821, 1024, 1440):
        verify_width(host, width)
        clipped = tabs.evaluate("""bar => {
            const bounds = bar.getBoundingClientRect();
            return [...bar.querySelectorAll("button")].filter(button => {
                const rect = button.getBoundingClientRect();
                return rect.left < bounds.left - 1 || rect.right > bounds.right + 1 ||
                       rect.top < bounds.top - 1 || rect.bottom > bounds.bottom + 1;
            }).map(button => button.textContent.trim());
        }""")
        assert not clipped, f"{width}px clips room tabs: {clipped}"
        if width == 820:
            tabs.get_by_role("button", name="草稿与记录").click()
            expect(host.locator("[data-review]")).to_be_visible()
            tabs.get_by_role("button", name="战斗与角色").click()
    host.get_by_role("button", name="邀请", exact=True).click()
    invite = host.locator(".room-credential").input_value()
    host.get_by_role("button", name="关闭", exact=True).click()
    player.get_by_label("邀请信息").fill(invite)
    player.get_by_role("button", name="加入房间").click()
    expect(player.locator("[data-room-name]")).to_have_text("雾港调查")
    expect(host.locator("[data-members]")).to_contain_text("示例调查员")
    room_path = f"{base}api/rooms/{host.url.rsplit('/', 1)[-1]}"
    host_view = host_context.request.get(room_path).json()
    player_view = player_context.request.get(room_path).json()
    assert host_view["me"]["role"] == "kp" and player_view["me"]["role"] == "pl"
    assert host_view["me"]["id"] != player_view["me"]["id"]
    expect(player.get_by_role("button", name="邀请", exact=True)).to_have_count(0)
    expect(player.get_by_role("button", name="结团封存", exact=True)).to_have_count(0)

    send(host, "窗外，雾笼罩了港口。 （场外：稍后掷骰）")
    expect(player.get_by_text("窗外，雾笼罩了港口。", exact=False)).to_be_visible()
    delta = player_context.request.get(
        f"{room_path}?after={player_view['revision']}"
    ).json()
    assert delta["eventsDelta"] and len(delta["events"]) == 1
    assert delta["events"][0]["text"].startswith("窗外")
    host.get_by_role("button", name="修正", exact=True).click()
    host.get_by_label("消息内容").fill(
        "钟声越过港口。 （场外：稍后掷骰 (内部）细节) 也隐藏）"
    )
    host.get_by_role("button", name="保存修订").click()
    expect(player.get_by_text("钟声越过港口。", exact=False)).to_be_visible()
    expect(player.get_by_text("窗外，雾笼罩了港口。", exact=False)).to_have_count(0)
    expect(host.locator(".room-avatar-host")).to_have_count(1)
    expect(host.get_by_text("中立主持", exact=True)).to_have_count(1)

    feed = host.locator("[data-messages]")
    feed.evaluate("node => { window.originalFeed = node.firstElementChild; }")
    divider = host.get_by_role("separator", name="调整聊天和工具区宽度")
    position = divider.bounding_box()
    workspace = host.locator(".room-workspace")
    original_width = workspace.bounding_box()["width"]
    host.mouse.move(position["x"] + position["width"] / 2, position["y"] + 80)
    host.mouse.down()
    host.mouse.move(position["x"] - 100, position["y"] + 80, steps=5)
    host.mouse.up()
    assert workspace.bounding_box()["width"] > original_width + 70
    divider.press("ArrowRight")
    expect(host.get_by_role("button", name="聊天全屏")).to_be_visible()
    host.get_by_role("button", name="聊天全屏").click()
    expect(workspace).to_be_hidden()
    expect(host.locator(".room-sidebar")).to_be_hidden()
    assert feed.evaluate("node => node.firstElementChild === window.originalFeed")
    host.keyboard.press("Escape")
    expect(workspace).to_be_visible()

    host.get_by_role("button", name="房间设置").click()
    expect(host.locator("[data-dnd-dc-field]")).to_be_hidden()
    host.get_by_label("规则系统").select_option("dnd")
    expect(host.locator("[data-dnd-dc-field]")).to_be_visible()
    host.get_by_label("规则名称").fill("D&D")
    host.get_by_label("D&D 默认难度").fill("16")
    host.get_by_role("button", name="保存设置").click()
    expect(host.get_by_role("dialog")).to_have_count(0)
    settings = host_context.request.get(room_path).json()["settings"]
    assert settings["rule"] == "D&D" and settings["dndDC"] == 16
    expect(host.locator("[data-room-ruleset]")).to_have_attribute("data-ruleset", "dnd")
    # D&D ruleset strictly filters out CoC-only controls.
    expect(host.locator("[data-game] [data-ruleset-only='dnd']")).to_be_visible()
    expect(host.locator("[data-game] [data-ruleset-only='coc']")).to_be_hidden()
    expect(host.locator("[data-game]").get_by_label("优势或劣势")).to_be_visible()
    expect(host.locator("[data-game]").get_by_label("奖惩骰")).to_be_hidden()

    host.locator("[data-members]").get_by_role("button", name="示例调查员").click()
    host.get_by_label("跑团职能").select_option("assistant")
    host.get_by_label("聊天管理", exact=True).check()
    host.get_by_role("button", name="保存席位").click()
    expect(
        player.locator("[data-members]").get_by_role("button", name="示例调查员")
    ).to_contain_text("副主持")
    host.get_by_role("button", name="新建私聊").last.click()
    host.get_by_label("对话名称").fill("调查备忘")
    host.get_by_role("checkbox", name="示例调查员").check()
    host.get_by_role("button", name="创建对话").click()
    expect(host.locator("[data-channel-title]")).to_have_text("调查备忘")
    send(host, "私聊调查备忘。")
    player.get_by_role("button", name="调查备忘").click()
    expect(player.locator("[data-messages]")).to_contain_text("私聊调查备忘。")
    host.get_by_role("button", name="场内叙事").click()
    player.get_by_role("button", name="场内叙事").click()
    send(player, "我举起灯，沿着潮湿的木栈道去找钟声的来处。")
    expect(
        host.get_by_text("我举起灯，沿着潮湿的木栈道去找钟声的来处。", exact=True)
    ).to_be_visible()
    expect(host.locator(".room-avatar-character")).to_have_count(1)
    send(host, "（只在回放完整视图保留的场外话）")
    host.get_by_role("button", name="挂载 AI 席位").click()
    host.get_by_label("席位名称").fill("守钟人")
    host.get_by_role("button", name="创建 AI 席位").click()
    expect(host.get_by_role("button", name="复制给 Agent")).to_be_visible()
    host.get_by_role("button", name="查看接入凭证").click()
    credential = host.get_by_role("dialog", name="AI 接入凭证").locator("textarea")
    assert len(credential.input_value()) > 30
    host.get_by_role("button", name="完成", exact=True).click()
    expect(
        player.locator("[data-members]").get_by_role("button", name="守钟人")
    ).to_contain_text("AI · 离线")

    host.get_by_role("button", name="模组与 NPC").click()
    host.locator("[data-library]").get_by_role("button", name="新建").click()
    editor = host.get_by_role("dialog", name="新建资料")
    editor.get_by_label("类型").select_option("monster")
    editor.get_by_label("名称", exact=True).fill("钟塔守卫")
    editor.get_by_label("外貌").fill("穿着铆钉铁甲")
    editor.get_by_label("内容", exact=True).fill("午夜时巡逻。")
    for key, value in (("HP", "8"), ("HP_MAX", "8")):
        editor.get_by_role("button", name="添加属性与资源条目").click()
        row = editor.locator('[data-template-group="core"] [data-template-row]').last
        row.get_by_label("条目名称").fill(key)
        row.get_by_label("数值").fill(value)
    editor.get_by_role("button", name="添加完整档案条目").click()
    row = editor.locator('[data-template-group="archive"] [data-template-row]').last
    row.get_by_label("条目名称").fill("装备")
    row.get_by_label("内容", exact=True).fill("锈铁戟")
    editor.get_by_role("button", name="保存资料").click()
    entry = host.locator(".room-library-card").filter(has_text="钟塔守卫")
    expect(entry).to_be_visible()
    entry.get_by_text("模板属性与档案").click()
    expect(entry.get_by_text("装备：锈铁戟")).to_be_visible()
    entry.get_by_role("button", name="生成角色卡").click()
    expect(host.get_by_text("角色卡已生成", exact=True)).to_be_visible()
    card = next(
        card
        for card in host_context.request.get(room_path).json()["game"]["cards"]
        if card["name"] == "钟塔守卫"
    )
    assert card["core"]["HP"] == 8 and card["archive"]["装备"] == "锈铁戟"
    host.get_by_label("发言身份").select_option("钟塔守卫")
    send(host, "钟响之后，谁还留在这里？")
    expect(player.locator(".room-avatar-npc")).to_have_count(1)
    expect(host.get_by_text("保存规则宏", exact=True)).to_be_visible()
    host.get_by_role("button", name="地图与线索").click()
    scene(host, "map", "港口码头")
    expect(host.get_by_role("button", name="地图设置")).to_be_visible()
    scene(host, "board", "失踪船员关系")
    board = (
        host.get_by_label("场景", exact=True)
        .locator("option")
        .filter(has_text="失踪船员关系")
        .get_attribute("value")
    )
    host.get_by_label("场景", exact=True).select_option(board)
    expect(host.locator(".scene-board")).to_be_visible()
    port_map = (
        host.get_by_label("场景", exact=True)
        .locator("option")
        .filter(has_text="港口码头")
        .get_attribute("value")
    )
    host.get_by_label("场景", exact=True).select_option(port_map)
    expect(host.locator(".scene-map-image")).to_be_visible()
    if screenshots:
        screenshots.mkdir(parents=True, exist_ok=True)
        host.screenshot(path=screenshots / "room-desktop.png", animations="disabled")

    host.once("dialog", lambda dialog: dialog.accept())
    host.get_by_role("button", name="结团封存").click()
    expect(host.locator("[data-room-state]")).to_contain_text("已结团")
    expect(player.locator("[data-composer]")).to_contain_text("场内记录只读")
    host.get_by_role("button", name="场外闲聊").click()
    send(host, "今晚的调查先到这里。")
    expect(host.locator(".room-avatar-persona")).to_have_count(1)
    host.get_by_role("button", name="草稿与记录").click()
    host.get_by_role("button", name="染色回放").click()
    host.get_by_label("视图", exact=True).select_option("story")
    expect(host.locator("[data-replay-count]")).to_have_text("0 / 3")
    host.get_by_role("button", name="下一条").click()
    expect(host.locator(".room-replay-line span")).to_have_text("钟声越过港口。")
    host.get_by_role("button", name="关闭", exact=True).click()
    for label, story_only in (("完整实录", False), ("纯剧情", True)):
        with host.expect_download() as download:
            host.get_by_role("link", name=label).click()
        content = download.value.path().read_text(encoding="utf-8")
        assert "钟声越过港口" in content
        assert ("稍后掷骰" in content) != story_only
        assert ("今晚的调查" in content) != story_only
        assert "私聊调查备忘" not in content

    host.get_by_role("button", name="场内叙事").click()
    host.get_by_role("button", name="地图与线索").click()
    for width in (1024, 768, 390, 320):
        verify_width(host, width)
    if screenshots:
        host.screenshot(
            path=screenshots / "room-mobile.png", full_page=True, animations="disabled"
        )

    host.get_by_role("button", name="离开", exact=True).click()
    expect(host.locator(".room-row").filter(has_text="雾港调查")).to_contain_text(
        "已封存"
    )
    host.get_by_role("button", name="去团友闲聊").click()
    player.get_by_role("button", name="离开", exact=True).click()
    player.get_by_role("button", name="去团友闲聊").click()
    expect(host.locator("[data-room-name]")).to_have_text("团友闲聊")
    expect(player.locator("[data-room-name]")).to_have_text("团友闲聊")
    send(host, "团友大厅测试消息")
    expect(player.get_by_text("团友大厅测试消息", exact=True)).to_be_visible()
    assert not errors, errors


if __name__ == "__main__":
    with local_server() as base, sync_playwright() as playwright:
        browser = playwright.chromium.launch(channel="chrome")
        acceptance(base, browser, Path(sys.argv[1]) if len(sys.argv) > 1 else None)
        print("Chrome browser acceptance passed")
