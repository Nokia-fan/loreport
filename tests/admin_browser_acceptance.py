"""Site admin acceptance in local Chrome. Usage: python tests/admin_browser_acceptance.py."""

from contextlib import contextmanager
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Thread
from uuid import uuid4
import sys

from playwright.sync_api import expect, sync_playwright

from browser_acceptance import isolate_clipboard

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))


ADMIN = "雾港值班员"
KP = "雾港主持人"
MEMBER = "示例调查员"
INVITEE = "新加入的成员"
ROOM = "雾港档案馆"
SITE = "雾港跑团站"
PASSWORD = "synthetic-browser-fixture"
NEW_PASSWORD = "synthetic-new-browser-fixture"


@contextmanager
def local_server():
    from server import make_server

    with TemporaryDirectory(prefix="byoh-admin-browser-") as temporary:
        with make_server(
            "127.0.0.1", 0, Path(temporary) / "admin-acceptance.sqlite3"
        ) as server:
            db = server.app.db
            _, admin = db.authenticate(ADMIN, PASSWORD, True)
            with db.transaction(True) as connection:
                connection.execute(
                    "UPDATE users SET site_role='admin' WHERE id=?", (admin["id"],)
                )
            for index in range(27):
                db.authenticate(f"分页测试成员 {index:02}", PASSWORD, True)
            thread = Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                yield f"http://127.0.0.1:{server.server_port}/"
            finally:
                server.shutdown()
                thread.join()


def log_in(page, base, name, password=PASSWORD, register=False):
    page.goto(base)
    page.locator("#bar").get_by_role("button", name="登录").click()
    dialog = page.get_by_role("dialog")
    if register:
        dialog.get_by_role("button", name="注册", exact=True).click()
    dialog.get_by_label("账号名").fill(name)
    dialog.get_by_label("密码", exact=True).fill(password)
    dialog.get_by_role("button", name="创建账号" if register else "进入大厅").click()
    expect(page.get_by_role("heading", name="我的战役")).to_be_visible()


def section(page, name):
    page.get_by_role("navigation", name="管理后台").get_by_role("button", name=name, exact=True).click()
    expect(page.locator("[data-content]")).to_have_attribute("aria-busy", "false")


def find_user(page, name):
    page.get_by_label("搜索账号").fill(name)
    page.get_by_role("button", name="搜索", exact=True).click()
    return page.get_by_role("row").filter(has_text=name)


def manage_user(page, name, action):
    page.get_by_role("button", name=f"管理账号 {name}", exact=True).click()
    page.get_by_role("dialog").get_by_role("button", name=action, exact=True).click()
    confirm(page)


def confirm(page):
    page.get_by_role("dialog").get_by_role("button", name="确认", exact=False).click()


def redeem_token(page, base, token):
    page.goto(base)
    page.locator("#bar").get_by_role("button", name="登录").click()
    page.get_by_role("button", name="重置密码").click()
    page.get_by_label("一次性重置凭证", exact=True).fill(token)
    page.get_by_label("新密码", exact=True).fill(NEW_PASSWORD)
    page.get_by_role("button", name="保存新密码").click()
    expect(page.get_by_role("status").filter(has_text="已更新密码")).to_be_visible()


def only_admin_loads_assets(page, base, requests):
    expect(page.get_by_role("link", name="站点管理")).to_have_count(0)
    assert not any(path.startswith("/admin") or path.startswith("/api/admin") for path in requests), requests
    for target in ("admin", "admin/", "admin?ui=classic", "admin.js", "admin.css", "api/admin/dashboard", "api/admin/users"):
        assert page.request.get(base + target).status == 403, target


def verify_width(page, width):
    page.set_viewport_size({"width": width, "height": 900})
    actual = page.evaluate("document.documentElement.scrollWidth")
    assert actual == width, f"{width}px viewport scrolls horizontally to {actual}px"


def exercise_deletion(admin, owner, survivor, base, room_url):
    def post(page, url, data):
        response = page.request.post(url, data=data)
        assert response.ok, (url, response.status, response.text())
        return response.json()

    def room_action(page, op, **data):
        return post(page, f"{room_url}/action", {"id": uuid4().hex, "op": op, "data": data})

    def create_agent(page, name):
        return post(page, base + "api/agents", {"name": name, "requestId": uuid4().hex})

    def pair_code(page, agent):
        return post(
            page,
            f'{base}api/agents/{agent["id"]}/pair',
            {"requestId": uuid4().hex},
        )["code"]

    def connect(page, agent):
        paired = post(page, base + "api/bridge/agent-pair", {"code": pair_code(page, agent)})
        device_headers = {"Authorization": f'Bearer {paired["token"]}'}
        target = page.request.get(base + "api/bridge/agent-target", headers=device_headers).json()["target"]
        entered = page.request.post(
            base + "api/bridge/agent-enter",
            headers=device_headers,
            data={
                **{key: target[key] for key in ("room", "seat", "generation")},
                "manifest": target,
            },
        )
        assert entered.ok, (entered.status, entered.text())
        return device_headers, {"Authorization": f'Bearer {entered.json()["lease"]}'}

    def open_preview():
        admin.get_by_role("button", name=f"管理账号 {KP}", exact=True).click()
        admin.get_by_role("dialog").get_by_role("button", name="删除账号", exact=True).click()
        preview = admin.get_by_role("dialog", name="删除账号")
        expect(preview.get_by_role("heading", name="名下 AI")).to_be_visible()
        return preview

    owner_id = owner.request.get(base + "api/me").json()["user"]["id"]
    survivor_id = survivor.request.get(base + "api/me").json()["user"]["id"]
    account_url = base + "api/admin/users/" + owner_id
    delete_url = account_url + "/delete"
    assert survivor.request.get(delete_url).status == 403
    assert survivor.request.post(delete_url, data={"confirmName": KP, "impact": "x"}).status == 403
    owner_room = owner.request.get(room_url).json()
    post(survivor, base + "api/join", {"invite": owner_room["invite"]})
    successor = survivor.request.get(room_url).json()["me"]["id"]

    owner_agent = create_agent(owner, "同名 AI")
    survivor_agent = create_agent(survivor, "同名 AI")
    survivor_device, survivor_lease = connect(survivor, survivor_agent)
    post(
        owner,
        f'{base}api/agents/{owner_agent["id"]}/room',
        {"room": owner_room["id"], "role": "pl"},
    )
    owner_device, owner_lease = connect(owner, owner_agent)
    delegated_seat = room_action(survivor, "seat.add", name="其他成员的旧 AI")["seat"]
    room_action(survivor, "seat.update", seat=delegated_seat, admin=owner_id)
    history = "删号仍应保留这条公开发言"
    room_action(owner, "chat.send", channel="ooc", text=history)

    row = find_user(admin, KP)
    expect(row).to_contain_text("可登录")
    dialog = open_preview()
    expect(dialog).to_contain_text(owner_id)
    expect(dialog).to_contain_text(owner_agent["id"])
    expect(dialog).to_contain_text(delegated_seat)
    expect(dialog).to_contain_text("解除代管并归还原主")
    expect(dialog).to_contain_text("历史发言")
    expect(dialog).to_contain_text("先在房间将另一名可用的真人成员设为主持")
    expect(dialog.get_by_role("button", name="确认删除账号")).to_have_count(0)
    expect(dialog.get_by_role("button", name=f"交接房主 {ROOM}")).to_have_count(0)
    assert survivor_agent["id"] not in dialog.inner_text()
    verify_width(admin, 320)
    assert dialog.evaluate("el => el.scrollWidth === el.clientWidth")
    verify_width(admin, 1440)
    dialog.get_by_role("button", name="关闭", exact=True).click()

    old_preview = admin.request.get(delete_url).json()
    delayed = []

    def hold_preview(route):
        if delayed:
            route.continue_()
        else:
            delayed.append(route)

    admin.route(delete_url, hold_preview)
    admin.get_by_role("button", name=f"管理账号 {KP}", exact=True).click()
    with admin.expect_request(delete_url):
        admin.get_by_role("dialog").get_by_role("button", name="删除账号", exact=True).click()
    dialog.get_by_role("button", name="取消", exact=True).click()
    room_action(owner, "seat.update", seat=successor, role="kp")
    dialog = open_preview()
    with admin.expect_response(delete_url):
        delayed[0].fulfill(json=old_preview)
    admin.evaluate("""
        () => new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve)))
    """)
    admin.unroute(delete_url, hold_preview)

    dialog.get_by_role("button", name=f"交接房主 {ROOM}").click()
    chooser = admin.get_by_role("dialog", name="交接房主")
    chooser.get_by_label("新房主").select_option(survivor_id)
    chooser.get_by_role("button", name="继续").click()
    transfer = admin.get_by_role("dialog", name="确认交接房主")
    expect(transfer).to_contain_text(ROOM)
    expect(transfer).to_contain_text(INVITEE)
    transfer.get_by_role("button", name="取消").click()
    assert owner.request.get(room_url).json()["owner"] == owner_id
    dialog.get_by_role("button", name=f"交接房主 {ROOM}").click()
    chooser.get_by_label("新房主").select_option(survivor_id)
    chooser.get_by_role("button", name="继续").click()
    transfer.get_by_role("button", name="确认交接房主").click()
    expect(dialog.get_by_role("status")).to_contain_text(f"已交接给「{INVITEE}」")
    assert owner.request.get(room_url).json()["owner"] == survivor_id
    assert owner.request.get(base + "api/me").json()["user"]["id"] == owner_id

    name_input = dialog.get_by_role("textbox", name="输入账号名", exact=False)
    delete_button = dialog.get_by_role("button", name="确认删除账号", exact=True)
    name_input.fill(KP + " ")
    expect(delete_button).to_be_disabled()
    name_input.fill(KP)
    expect(delete_button).to_be_enabled()
    dialog.get_by_role("button", name="取消").click()
    expect(row).to_contain_text("可登录")

    dialog = open_preview()
    expect(name_input).to_have_value("")
    new_agent = create_agent(owner, "预览后新增的 AI")
    owner_code = pair_code(owner, new_agent)
    name_input.fill(KP)
    with admin.expect_response(lambda response: response.url == delete_url and response.request.method == "POST") as stale:
        delete_button.click()
    assert stale.value.status == 409
    expect(dialog).to_contain_text("请关闭窗口后重新预览")
    expect(delete_button).to_have_count(0)
    assert owner.request.get(base + "api/me").json()["user"]["id"] == owner_id
    dialog.get_by_role("button", name="关闭", exact=True).click()

    dialog = open_preview()
    expect(dialog).to_contain_text(new_agent["id"])
    expect(name_input).to_have_value("")
    name_input.fill(KP)
    delete_button.click()
    expect(admin.locator("[data-status]")).to_contain_text(f"已删除账号「{KP}」")
    expect(admin.locator("[data-status]")).to_contain_text("2 个 AI")
    expect(admin.locator("[data-status]")).to_contain_text("归还 1 个代管席位")
    expect(row).to_have_count(0)
    assert owner.request.get(base + "api/me").json()["user"] is None
    assert survivor.request.post(base + "api/bridge/agent-pair", data={"code": owner_code}).status == 401
    assert owner.request.get(base + "api/bridge/agent-target", headers=owner_device).status == 401
    assert owner.request.get(base + "api/bridge/state", headers=owner_lease).status == 401
    assert survivor.request.get(base + "api/bridge/agent-target", headers=survivor_device).ok
    assert survivor.request.get(base + "api/bridge/state", headers=survivor_lease).ok
    assert survivor.request.get(base + "api/me").json()["user"]["id"] == survivor_id
    survivors = survivor.request.get(base + "api/agents").json()["agents"]
    assert [(agent["name"], agent["id"]) for agent in survivors] == [("同名 AI", survivor_agent["id"])]
    room = survivor.request.get(room_url).json()
    assert any(event.get("text") == history for event in room["events"])
    assert all(seat["owner"] != owner_id for seat in room["seats"])
    assert next(seat for seat in room["seats"] if seat["id"] == delegated_seat)["admin"] == survivor_id

    section(admin, "审计日志")
    deletion = admin.get_by_role("row").filter(has=admin.get_by_text("删除账号", exact=True))
    expect(deletion).to_contain_text(KP)
    expect(deletion).to_contain_text(owner_id)
    expect(deletion).to_contain_text(ADMIN)
    transfer_row = admin.get_by_role("row").filter(has=admin.get_by_text("交接房主", exact=True))
    expect(transfer_row).to_contain_text(owner_room["id"])


def check_interrupted_load(browser, base):
    """The HTML can succeed even though the next protected request fails."""
    for asset in ("admin.js", "admin.css"):
        with browser.new_context() as context:
            page = context.new_page()
            log_in(page, base, ADMIN)
            requests = []

            def end_session(route):
                assert page.request.post(base + "api/logout", data={}).ok
                requests.append(route.request.url)
                route.continue_()

            page.route(base + asset, end_session, times=1)
            page.goto(base + "admin")
            expect(page).to_have_url(base)
            expect(page.locator("#bar").get_by_role("button", name="登录")).to_be_visible()
            expect(page.locator(".admin-shell")).to_have_count(0)
            assert requests == [base + asset]

    with browser.new_context() as context:
        page = context.new_page()
        log_in(page, base, ADMIN)
        page.route(base + "admin.js", lambda route: route.abort(), times=1)
        page.goto(base + "admin")
        page.get_by_role("button", name="重新连接").click(timeout=5000)
        expect(page.get_by_text("运行正常")).to_be_visible()


def acceptance(browser, base, screenshots):
    paths = {}
    errors = []

    def open_page(label):
        context = browser.new_context(viewport={"width": 1440, "height": 950})
        isolate_clipboard(context)
        page = context.new_page()
        page.set_default_timeout(10000)
        paths[label] = []
        page.on("request", lambda request: paths[label].append(request.url.removeprefix(base[:-1])))
        page.on("pageerror", lambda error: errors.append(f"{label}: {error}"))
        return page

    admin, kp, member, anonymous = map(open_page, ("admin", "kp", "member", "anonymous"))
    anonymous.goto(base)
    expect(anonymous.locator("#bar").get_by_role("button", name="登录")).to_be_visible()
    assert anonymous.goto(base + "admin").status in (401, 403)
    for asset in ("admin.js", "admin.css"):
        assert anonymous.request.get(base + asset).status in (401, 403)
    assert anonymous.request.get(base + "api/admin/dashboard").status == 401
    assert not any(path in ("/admin.js", "/admin.css") for path in paths["anonymous"])

    log_in(kp, base, KP, register=True)
    kp.get_by_role("button", name="创建战役").click()
    kp.get_by_label("战役名称").fill(ROOM)
    kp.get_by_role("button", name="创建并入桌").click()
    expect(kp.get_by_role("heading", name=ROOM)).to_be_visible()
    room_url = base + "api/rooms/" + kp.url.rsplit("/", 1)[-1]
    assert kp.request.get(room_url).json()["me"]["role"] == "kp"
    kp.goto(base)
    expect(kp.get_by_role("heading", name="我的战役")).to_be_visible()
    only_admin_loads_assets(kp, base, paths["kp"])

    log_in(member, base, MEMBER, register=True)
    only_admin_loads_assets(member, base, paths["member"])
    log_in(admin, base, ADMIN)
    admin.evaluate("localStorage.setItem('loreport_ui_version', 'classic')")
    admin.get_by_role("button", name="我的账号").click()
    expect(admin.get_by_role("link", name="站点管理")).to_have_attribute("href", "/admin")
    before_entering = paths["admin"][:]
    assert not any(path in ("/admin.js", "/admin.css") for path in before_entering)
    admin.get_by_role("link", name="站点管理").click()
    expect(admin.get_by_role("heading", name="站点管理")).to_be_visible()
    expect(admin.get_by_text("运行正常")).to_be_visible()

    assert admin.url == base + "admin"
    assert "/admin.css" in paths["admin"] and "/admin.js" in paths["admin"]
    for path in ("admin/", "admin?ui=classic", "admin/?ui=v2"):
        admin.goto(base + path)
        expect(admin.get_by_text("运行正常")).to_be_visible()
        expect(admin.locator(".admin-rail nav svg")).to_have_count(5)
        expect(admin.locator("[data-ui-version], .ui-switcher")).to_have_count(0)
        expect(admin.get_by_role("link", name="返回大厅")).to_have_attribute("href", "/")
        assert "ui=" not in admin.url
    for width in (320, 390, 740, 820, 1024, 1440):
        verify_width(admin, width)
    section(admin, "设置")
    admin.get_by_label("站点名称").fill(SITE)
    admin.get_by_label("允许新用户注册").uncheck()
    admin.get_by_role("button", name="保存设置", exact=True).click()
    confirm(admin)
    expect(admin.locator("[data-status]")).to_contain_text("保存设置成功")
    expect(admin.locator("[data-site-name]")).to_have_text(SITE)
    anonymous.goto(base)
    anonymous.locator("#bar").get_by_role("button", name="登录").click()
    expect(anonymous.get_by_role("button", name="注册", exact=True)).to_have_count(0)
    expect(anonymous).to_have_title(f"{SITE} · Loreport 在线跑团")
    assert anonymous.request.post(base + "api/register", data={"name": INVITEE, "password": PASSWORD}).status == 403

    section(admin, "房间")
    room = admin.get_by_role("row").filter(has_text=ROOM)
    expect(room).to_contain_text(KP)
    for width in (820, 740, 390, 320):
        verify_width(admin, width)
    verify_width(admin, 1440)
    admin.get_by_role("button", name=f"封存房间 {ROOM}").click()
    confirm(admin)
    expect(room).to_contain_text("站点已封存")
    assert kp.request.get(room_url).json()["siteArchived"] is True
    admin.get_by_role("button", name=f"解封房间 {ROOM}").click()
    confirm(admin)
    expect(room).to_contain_text("开放")
    assert kp.request.get(room_url).json()["siteArchived"] is False

    section(admin, "账号")
    admin.get_by_role("button", name="下一页").click()
    expect(admin.locator(".admin-pagination")).to_contain_text("第 2 / 2 页")
    verify_width(admin, 320)
    verify_width(admin, 1440)
    row = find_user(admin, MEMBER)
    expect(row).to_contain_text("可登录")
    manage_user(admin, MEMBER, "终止网页登录")
    expect(admin.locator("[data-status]")).to_contain_text("已终止 1 个登录会话")
    assert member.request.get(base + "api/me").json()["user"] is None

    manage_user(admin, MEMBER, "停用账号")
    expect(row).to_contain_text("已停用")
    manage_user(admin, MEMBER, "启用账号")
    expect(row).to_contain_text("可登录")
    manage_user(admin, MEMBER, "签发密码重置凭证")
    expect(admin.get_by_role("heading", name="一次性重置凭证")).to_be_visible()
    reset_token = admin.locator("[data-token]").input_value()
    admin.get_by_role("dialog").get_by_role("button", name="关闭").click()
    expect(admin.locator("[data-token]")).to_have_count(0)
    expect(row).to_contain_text("待重置密码")
    redeem_token(member, base, reset_token)
    log_in(member, base, MEMBER, NEW_PASSWORD)

    admin.get_by_role("button", name="新建成员").click()
    admin.get_by_label("成员名字").fill(INVITEE)
    admin.get_by_role("dialog").get_by_role("button", name="继续").click()
    confirm(admin)
    expect(admin.get_by_role("heading", name="一次性重置凭证")).to_be_visible()
    invite_token = admin.locator("[data-token]").input_value()
    admin.get_by_role("dialog").get_by_role("button", name="关闭").click()
    redeem_token(anonymous, base, invite_token)
    log_in(anonymous, base, INVITEE, NEW_PASSWORD)
    assert anonymous.request.get(base + "api/me").json()["user"]["siteRole"] == "member"

    manage_user(admin, MEMBER, "授予站点管理员")
    expect(row).to_contain_text("站点管理员")
    assert member.request.get(base + "api/me").json()["user"] is None
    log_in(member, base, MEMBER, NEW_PASSWORD)
    member.evaluate("localStorage.setItem('loreport_ui_version', 'v2')")
    member.goto(base + "admin")
    expect(member.locator(".admin-brand")).to_be_visible()
    expect(member.get_by_text("运行正常")).to_be_visible()
    manage_user(admin, MEMBER, "撤销站点管理员")
    expect(row).to_contain_text("成员")
    expect(member.locator(".admin-shell")).to_have_count(0, timeout=15000)
    expect(member.locator("#bar").get_by_role("button", name="登录")).to_be_visible()
    assert member.request.get(base + "admin.css").status in (401, 403)
    assert member.request.get(base + "api/admin/dashboard").status == 401
    member.go_back()
    expect(member.locator(".admin-shell")).to_have_count(0)
    assert member.goto(base + "admin").status in (401, 403)

    expect(find_user(admin, ADMIN)).to_contain_text("站点管理员")
    admin.get_by_role("button", name=f"管理账号 {ADMIN}", exact=True).click()
    own_dialog = admin.get_by_role("dialog")
    expect(own_dialog.get_by_role("button", name="删除账号", exact=True)).to_be_disabled()
    expect(own_dialog).to_contain_text("后台不能删除当前登录的账号")
    own_dialog.get_by_role("button", name="关闭", exact=True).click()
    manage_user(admin, ADMIN, "撤销站点管理员")
    expect(admin.get_by_role("alert").filter(has_text="必须保留至少一名可用的站点管理员")).to_be_visible()
    admin.keyboard.press("Escape")

    exercise_deletion(admin, kp, anonymous, base, room_url)
    expect(admin.get_by_text("更新站点设置", exact=True)).to_be_visible()
    expect(admin.get_by_text("终止网页登录会话", exact=True)).to_be_visible()
    expect(admin.get_by_text("创建账号", exact=True)).to_be_visible()
    page_content = admin.content()
    assert reset_token not in page_content and invite_token not in page_content
    section(admin, "总览")
    expect(admin.get_by_text("运行正常")).to_be_visible()
    admin.screenshot(path=screenshots / "admin-desktop.png", full_page=True, animations="disabled")
    verify_width(admin, 390)
    admin.screenshot(path=screenshots / "admin-mobile.png", full_page=True, animations="disabled")
    admin.get_by_role("link", name="返回大厅").click()
    expect(admin.get_by_role("heading", name="我的战役")).to_be_visible()
    assert admin.url == base
    admin.get_by_role("button", name="我的账号").click()
    expect(admin.get_by_role("link", name="站点管理")).to_be_visible()
    assert not errors, errors


if __name__ == "__main__":
    output = Path(sys.argv[1]) if len(sys.argv) > 1 else ROOT / "data" / "qa"
    output.mkdir(parents=True, exist_ok=True)
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(channel="chrome")
        with local_server() as base:
            check_interrupted_load(browser, base)
            acceptance(browser, base, output)
            print("Chrome site administrator acceptance passed.")
