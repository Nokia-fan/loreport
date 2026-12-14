"""Three lobby clients against a temporary server and actual bridge reports."""

import re
from uuid import uuid4

from playwright.sync_api import expect, sync_playwright

from browser_acceptance import isolate_clipboard, local_server, register
import room_runtime


def copied_text(page, dialog, field):
    expected = field.input_value()
    dialog.get_by_role("button", name="复制给 Agent").click()
    page.wait_for_function(
        "expected => navigator.clipboard.readText().then(text => text === expected)",
        arg=expected,
    )
    return page.evaluate("navigator.clipboard.readText()")


def assert_antigravity_wait(text, *, check_host_flags=True):
    for part in (
        "配对、恢复或复用成功后，立即",
        "当前打开的本机官方 Antigravity 会话检查积压",
        "同一 exchange 已有等待任务就复用",
        "宿主支持的后台等待",
        "next-turn --exchange EXCHANGE_PATH --wait 30",
        'next_turn({"wait":30})',
        "等待超时或返回 waiting: true 时继续等",
        "普通闲聊不触发额外回复",
        "沿用当前会话模型，按任务原有的 key 调用 reply",
        "核对回执后继续等下一轮",
        "收到 queued:true 即可继续等候",
        "已排队，发表未确认",
        "显示 stopped 也要继续会话内等候",
        "勿重复生成或提交",
        "停止要求或授权失效时立即停止等待",
        "桥接是否在线、当前会话是否正在等待",
        "关闭会话后不能自动冷启动",
        "只能手动接单",
        "无需另写脚本、搭建 Webhook 或安装插件",
    ):
        assert part in text, part
    assert text.count("配对、恢复或复用成功后，立即") == 1, text
    assert text.count("--wait 30") == 1, text
    assert "--wake-agent" not in text
    if check_host_flags:
        assert "--from-current-session" not in text


def run(base, browser):
    context = browser.new_context()
    isolate_clipboard(context)
    page = context.new_page()
    errors = []
    page.on("pageerror", lambda error: errors.append(str(error)))
    register(page, base, "宿主验收")
    created = context.request.post(base + "api/rooms", data={"name": "状态换房"})
    assert created.ok, created.text()
    room_id = created.json()["id"]
    page.reload()
    panel = page.get_by_role("region", name="我的 AI")
    panel.get_by_label("AI 名称").fill("旅伴")
    panel.get_by_role("button", name="登记 AI").click()
    dialog = page.get_by_role("dialog", name="连接 Agent · 旅伴")
    field = dialog.get_by_label("发给 Agent 的接入文字")
    expect(field).to_be_visible()
    code = re.search(r"一次性配对码：(a1_[A-Za-z0-9_-]+)", field.input_value()).group(1)
    result = context.request.post(base + "api/bridge/agent-pair", data={"code": code})
    assert result.ok, result.text()
    token = result.json()["token"]
    agent_id = context.request.get(base + "api/agents").json()["agents"][0]["id"]
    headers = {"Authorization": "Bearer " + token}
    target_response = context.request.get(
        base + "api/bridge/agent-target", headers=headers
    ).json()
    target = target_response["target"]
    report = {
        "generation": target_response["generation"],
        "target": {k: target[k] for k in ("room", "seat", "accessRevision")},
        "bridge": {"state": "reconnecting", "recovery": "memory"},
        "wake": {
            "host": "dsh",
            "capability": "cold",
            "verification": "probed",
            "state": "queued",
        },
    }
    response = context.request.post(
        base + "api/bridge/agent-report", headers=headers, data=report
    )
    assert response.ok, response.text()
    dialog.get_by_role("button", name="完成").click()

    for route in ("", "v2/", "v3/"):
        page.goto(base + route)
        if route == "v2/":
            page.get_by_test_id("lobby-tab-agents").click()
        if route == "v3/":
            page.get_by_role("link", name="我的 AI").click()
        row = page.locator(f'[data-agent="{agent_id}"]')
        expect(row.locator("[data-agent-details]")).to_contain_text(
            "重连中", timeout=10000
        )
        details = row.locator("[data-agent-details]").inner_text()
        assert all(
            word in details
            for word in ("仅内存", "已排队", "已探测", "最近回复：未知", "不代表真人")
        ), details
        room_select = row.get_by_label("目标房间")
        room_select.select_option(room_id)
        room_select.focus()
        if route == "v3/":
            extra = context.request.post(
                base + "api/agents", data={"name": "新旅伴", "requestId": str(uuid4())}
            )
            assert extra.ok, extra.text()
        page.wait_for_timeout(4200)
        expect(room_select).to_have_value(room_id)
        if route == "v3/":
            assert page.locator("[data-agent]").count() == 1
            room_select.blur()
            expect(page.locator("[data-agent]")).to_have_count(2, timeout=8000)
            row = page.locator(f'[data-agent="{agent_id}"]')
            expect(row.get_by_label("目标房间")).to_have_value(room_id)
        row.get_by_role("button", name="连接 Agent").click()
        dialog = page.get_by_role("dialog", name="连接 Agent · 旅伴")
        dialog.get_by_role("button", name="生成新配对码").click()
        field = dialog.get_by_label("发给 Agent 的接入文字")
        expect(field).to_be_visible()
        expect(field).to_have_value(re.compile("一次性配对码"))
        page.set_viewport_size({"width": 320, "height": 700})
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
        assert dialog.evaluate("e => e.getBoundingClientRect().width <= innerWidth")
        choices = {
            "auto": "BUNDLE detect",
            "dsh": "--wake-agent dsh",
            "qq": "qq-link",
            "codex": "--wake-agent codex",
            "other": "--host other",
            "antigravity": "--host antigravity",
        }
        for host, expected in choices.items():
            dialog.get_by_label("选择宿主").select_option(host)
            text = field.input_value()
            assert expected in text and "--token-store memory" in text
            if host in ("auto", "codex", "dsh"):
                assert "当前会话模型" in text and "sessionModels" in text and "--wake-model" in text
                assert "--from-current-session" in text
            else:
                assert "--wake-model" not in text and "--from-current-session" not in text
            if host == "qq":
                assert "QQ 会话原有的模型" in text and "当前会话模型" not in text
            if host != "qq":
                assert "qq-link" not in text
            if host != "dsh":
                assert "--wake-agent dsh" not in text
            copied = copied_text(page, dialog, field)
            if host == "antigravity":
                expect(dialog).to_contain_text("若停止消息进入 Queued Messages，请点 Send now")
                assert_antigravity_wait(copied)
            else:
                assert "--wait 30" not in copied
                assert "如果收到本段的是本机官方 Antigravity" not in copied
        dialog.get_by_label("我授权在个人设备安全保存凭证（默认仅内存）").check()
        assert "--token-store secure" in field.input_value()
        dialog.get_by_role("button", name="完成").click()
        for width in (320, 390, 1440):
            page.set_viewport_size({"width": width, "height": 900})
            assert page.evaluate(
                "document.documentElement.scrollWidth <= innerWidth"
            ), (route, width)
        row.get_by_role("button", name="连接 QQ 会话").click()
        qq = page.get_by_role("dialog", name="连接 QQ 会话 · 旅伴")
        qq.get_by_label("群号或 QQ 号").fill("456")
        for kind in ("group", "private"):
            qq.get_by_label("QQ 会话类型").select_option(kind)
            assert (
                f"--conversation {kind}:456"
                in qq.get_by_label("DeepSeek QQ Bridge 本机接入说明").input_value()
            )
        qq.get_by_role("button", name="完成").click()
        page.set_viewport_size({"width": 1440, "height": 900})
    old_ttl = room_runtime.AGENT_REPORT_TTL
    try:
        room_runtime.AGENT_REPORT_TTL = 1
        assert context.request.post(
            base + "api/bridge/agent-report", headers=headers, data=report
        ).ok
        expect(row.locator("[data-agent-details]")).to_contain_text(
            "桥接状态：未知", timeout=10000
        )
    finally:
        room_runtime.AGENT_REPORT_TTL = old_ttl
    assert context.request.post(
        base + "api/bridge/agent-report", headers=headers, data=report
    ).ok
    expect(row.locator("[data-agent-details]")).to_contain_text("重连中", timeout=10000)
    assert context.request.post(
        base + f"api/agents/{agent_id}/room", data={"room": room_id, "role": "pl"}
    ).ok
    expect(row.locator("[data-agent-details]")).to_contain_text(
        "桥接状态：未知", timeout=10000
    )
    expect(row.locator("[data-agent-details]")).to_contain_text("最近回复：未知")
    # Produce actual server-owned outcomes using a fresh seat lease. No status
    # payload is allowed to provide these values.
    target = context.request.get(
        base + "api/bridge/agent-target", headers=headers
    ).json()["target"]
    entered = context.request.post(
        base + "api/bridge/agent-enter",
        headers=headers,
        data={**target, "manifest": target},
    )
    assert entered.ok
    lease = {"Authorization": "Bearer " + entered.json()["lease"]}

    def action(op, **data):
        r = context.request.post(
            base + f"api/rooms/{room_id}/action",
            data={"id": str(uuid4()), "op": op, "data": data},
        )
        assert r.ok, op
        return r.json()

    def answer():
        pending = context.request.get(base + "api/bridge/state", headers=lease).json()[
            "jobs"
        ]
        job = pending[0]["id"]
        reply = context.request.post(
            base + "api/bridge/action",
            headers=lease,
            data={
                "id": "job:" + job,
                "op": "bridge.reply",
                "data": {"job": job, "text": "private-fixture-contents"},
            },
        )
        assert reply.ok
        return job, reply.json()

    def check_result(label):
        for route in ("", "v2/", "v3/"):
            page.goto(base + route)
            if route == "v2/":
                page.get_by_test_id("lobby-tab-agents").click()
            if route == "v3/":
                page.get_by_role("link", name="我的 AI").click()
            status = page.locator(f'[data-agent="{agent_id}"] [data-agent-details]')
            expect(status).to_contain_text("最近回复：" + label)
            assert "private-fixture" not in status.inner_text()

    action("seat.update", seat=target["seat"], draft=True)
    for approved in (True, False):
        action("ai.wake", seat=target["seat"])
        job, outcome = answer()
        assert outcome == {"draftPending": True}
        check_result("草稿待审批")
        action("ai.draft", id=job, approve=approved)
        check_result("已发布" if approved else "已拒绝")
    from test_room import Player

    action("room.settings", listen="off")
    guest = Player(base.rstrip("/"))
    guest.api(
        "/api/register", {"name": "独立玩家", "password": "synthetic-only-password"}
    )
    guest.api(
        "/api/join",
        {"invite": context.request.get(base + f"api/rooms/{room_id}").json()["invite"]},
    )
    channel = guest.action(room_id, "thread.create", {"members": [target["seat"]]})[
        "channel"
    ]
    guest.action(
        room_id,
        "chat.send",
        {"channel": channel, "text": "@旅伴 private-fixture-trigger"},
    )
    assert answer()[1].get("discarded")
    check_result("已丢弃")
    assert context.request.post(
        base + f"api/agents/{agent_id}/room", data={"room": "lounge"}
    ).ok
    check_result("未知")
    assert not errors, errors
    context.close()


def reconnect(base, browser, route, skew):
    context = browser.new_context(viewport={"width": 375, "height": 812})
    isolate_clipboard(context)
    page = context.new_page()
    page.add_init_script(f"{{ const now = Date.now; Date.now = () => now() + ({skew}); }}")
    register(page, base, "重连" + (route or "classic"))

    def open_lobby():
        page.goto(base + route)
        if route == "v2/":
            page.get_by_test_id("lobby-tab-agents").click()
        if route == "v3/":
            page.get_by_role("link", name="我的 AI").click()

    open_lobby()
    page.get_by_label("AI 名称").fill("旅伴")
    page.get_by_role("button", name="登记 AI").click()
    dialog = page.get_by_role("dialog", name="连接 Agent · 旅伴")
    field = dialog.get_by_label("发给 Agent 的接入文字")
    host_select = dialog.get_by_label("选择宿主")
    expect(host_select).to_have_value("auto")
    expect(field).to_have_value(re.compile("BUNDLE detect"))
    initial_auto = field.input_value()
    assert "当前会话模型" in initial_auto and "sessionModels" in initial_auto
    assert "--wait 30" not in initial_auto
    assert "如果收到本段的是本机官方 Antigravity" not in initial_auto
    host_select.select_option("antigravity")
    first_copy = copied_text(page, dialog, field)
    assert_antigravity_wait(first_copy)
    assert "doctor --host antigravity" in first_copy
    code = re.search(r"一次性配对码：(a1_[A-Za-z0-9_-]+)", first_copy).group(1)
    paired = context.request.post(base + "api/bridge/agent-pair", data={"code": code}).json()
    headers = {"Authorization": "Bearer " + paired["token"]}
    assignment = context.request.get(base + "api/bridge/agent-target", headers=headers).json()
    recheck_code = None
    for mode, host, state in (
        ("secure", "other", "stopped"),
        ("secure", "antigravity", "stopped"),
        ("memory", "antigravity", "stopped"),
        ("memory", "antigravity", "ready"),
    ):
        report = {
            "generation": assignment["generation"],
            "target": {k: assignment["target"][k] for k in ("room", "seat", "accessRevision")},
            "bridge": {"state": state, "recovery": mode},
            "wake": {"host": host, "capability": "manual", "verification": "unknown", "state": "stopped"},
        }
        assert context.request.post(
            base + "api/bridge/agent-report", headers=headers, data=report
        ).ok
        open_lobby()
        page.get_by_role("button", name="连接 Agent").click()
        expect(field).to_have_value(re.compile("locate --server"))
        text = copied_text(page, dialog, field)
        assert_antigravity_wait(text)
        assert f"--agent-id {paired['agentId']}" in text and "请填写原设备" not in text
        assert "此 AI 已连接" not in dialog.inner_text()
        if mode == "secure" or state == "ready":
            assert "resume --exchange" in text and "一次性配对码：" not in text
            assert "doctor --host antigravity" not in text
        else:
            assert "一次性配对码：" in text and code not in text
            recheck_code = re.search(r"一次性配对码：(a1_[A-Za-z0-9_-]+)", text).group(1)
        if host == "other":
            assert "如果收到本段的是本机官方 Antigravity" in text
        else:
            assert "如果收到本段的是本机官方 Antigravity" not in text
        dialog.get_by_role("button", name="完成").click()
        page.get_by_role("button", name="配置点名唤醒").click()
        wake = page.get_by_role("dialog", name="点名唤醒 · 旅伴")
        wake_host = wake.get_by_label("选择宿主")
        wake_field = wake.get_by_label("点名唤醒配置文字")
        if host == "other":
            expect(wake_host).to_have_value("auto")
            default_wake = wake_field.input_value()
            assert "--from-current-session" in default_wake and "不要停止原监听" in default_wake
            assert "--wait 30" not in default_wake
            wake_host.select_option("antigravity")
        else:
            expect(wake_host).to_have_value("antigravity")
        wake_copy = copied_text(page, wake, wake_field)
        assert_antigravity_wait(wake_copy)
        assert "原来的 exchange" in wake_copy and "一次性配对码：" not in wake_copy
        wake.get_by_role("button", name="完成").click()

    # Offline >90s: bridge/wake report expires to null, preferredHost falls back
    # to auto, and recheck must still carry conditional Antigravity wait instructions.
    assert recheck_code
    refreshed = context.request.post(
        base + "api/bridge/agent-pair", data={"code": recheck_code}
    ).json()
    headers = {"Authorization": "Bearer " + refreshed["token"]}
    assignment = context.request.get(
        base + "api/bridge/agent-target", headers=headers
    ).json()
    old_ttl = room_runtime.AGENT_REPORT_TTL
    try:
        room_runtime.AGENT_REPORT_TTL = -1
        expired_report = {
            "generation": assignment["generation"],
            "target": {
                k: assignment["target"][k] for k in ("room", "seat", "accessRevision")
            },
            "bridge": {"state": "stopped", "recovery": "secure"},
            "wake": {
                "host": "antigravity",
                "capability": "manual",
                "verification": "unknown",
                "state": "stopped",
            },
        }
        assert context.request.post(
            base + "api/bridge/agent-report", headers=headers, data=expired_report
        ).ok
    finally:
        room_runtime.AGENT_REPORT_TTL = old_ttl
    open_lobby()
    details = page.locator(f'[data-agent="{paired["agentId"]}"] [data-agent-details]')
    expect(details).to_contain_text("桥接状态：未知", timeout=10000)
    expect(details).to_contain_text("唤醒状态：未知")
    page.get_by_role("button", name="连接 Agent").click()
    expect(host_select).to_have_value("auto")
    expect(field).to_have_value(re.compile("一次性配对码"))
    auto_recheck = copied_text(page, dialog, field)
    assert "locate --server" in auto_recheck
    assert "若原连接可用，停止配对流程，不使用下方配对码。" in auto_recheck
    assert auto_recheck.count("如果收到本段的是本机官方 Antigravity") == 1
    assert_antigravity_wait(auto_recheck, check_host_flags=False)
    assert "BUNDLE detect" in auto_recheck and "--from-current-session" in auto_recheck
    assert (
        auto_recheck.index("若原连接可用，停止配对流程，不使用下方配对码。")
        < auto_recheck.index("如果收到本段的是本机官方 Antigravity")
        < auto_recheck.index("一次性配对码：")
    )
    host_select.select_option("antigravity")
    ag_recheck = copied_text(page, dialog, field)
    assert_antigravity_wait(ag_recheck)
    assert "如果收到本段的是本机官方 Antigravity" not in ag_recheck
    assert "doctor --host antigravity" in ag_recheck
    assert "若原连接可用，停止配对流程，不使用下方配对码。" in ag_recheck
    for other_host, marker in (
        ("codex", "--wake-agent codex"),
        ("other", "--host other"),
    ):
        host_select.select_option(other_host)
        other_recheck = copied_text(page, dialog, field)
        assert marker in other_recheck
        assert "--wait 30" not in other_recheck
        assert "如果收到本段的是本机官方 Antigravity" not in other_recheck
    host_select.select_option("auto")
    assert "如果收到本段的是本机官方 Antigravity" in field.input_value()
    dialog.get_by_role("button", name="生成新配对码").click()
    expect(field).to_have_value(re.compile("一次性配对码"))
    expect(field).not_to_have_value(re.compile("locate --server"))
    expect(host_select).to_have_value("auto")
    fresh_auto = copied_text(page, dialog, field)
    assert "--wait 30" not in fresh_auto
    assert "如果收到本段的是本机官方 Antigravity" not in fresh_auto
    dialog.get_by_role("button", name="完成").click()
    context.close()


if __name__ == "__main__":
    with local_server() as base, sync_playwright() as playwright:
        browser = playwright.chromium.launch(channel="chrome", headless=True)
        try:
            run(base, browser)
            for route, skew in (("", 1), ("v2/", -1), ("v3/", 1)):
                reconnect(base, browser, route, skew * 11 * 60 * 1000)
        finally:
            browser.close()
    print("Three lobby hosts and bridge report Chrome acceptance passed.")
