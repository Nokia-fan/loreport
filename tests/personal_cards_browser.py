"""Comprehensive Playwright E2E acceptance for Issue #13:
Lobby personal character vault & campaign bring-in across Classic (/), V2 (/v2/), and V3 (/v3/).

Covers all 5 Issue #13 acceptance scenarios:
1. 0-room account creates cards in lobby (CoC template, .st import, full-text import),
   saves draft, logs out and back in, edits, marks ready, duplicates, and deletes.
2. Cross-UI consistency across Classic, V2, and V3 for the same personal vault,
   plus bringing cards into eligible seats in Classic, V2, and V3 rooms.
3. Cross-campaign & vault isolation (same card into Campaign A & B; mutating HP,
   inventory/archive, status, and secret shares in A leaves B & vault untouched;
   editing/deleting vault card leaves A & B untouched; rawText never enters rooms).
4. Ruleset mismatch warning & explicit ack, existing-card Diff & anti-silent-overwrite
   (cancel, unchecked block, explicit replace clearing old statuses/shares),
   cardApproval=true (empty-seat & overwrite pending, invisible to other players,
   player cancel / KP reject preserve state with no empty shell, KP approve applies),
   plus rapid double-click & duplicate requestId/clientId idempotency.
5. Strict privacy isolation (other user UI & /api/characters/<id> 404, no cross-campaign
   secret leaks), observer has no bring-in entry & API 403, and 320/820/1440px zero
   horizontal overflow across Classic, V2, and V3 lobbies & dialogs (including
   compact input.vault-core-num-input width checks).
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path

from playwright.sync_api import expect, sync_playwright

from browser_acceptance import local_server
from v2_browser_acceptance import launch_browser


def api_post(page, url: str, body: dict):
    return page.request.post(
        url,
        data=json.dumps(body),
        headers={"Content-Type": "application/json"},
    )


def register_classic(page, base: str, name: str, password: str = "VaultPass123!"):
    page.goto(base, wait_until="networkidle")
    page.get_by_role("tab", name="注册").click()
    page.get_by_label("名字").fill(name)
    page.get_by_label("密码").fill(password)
    page.get_by_role("button", name="创建账号").click()
    expect(page.get_by_role("heading", name="我的房间")).to_be_visible(timeout=10000)


def login_classic(page, base: str, name: str, password: str = "VaultPass123!"):
    page.goto(base, wait_until="networkidle")
    page.get_by_role("tab", name="登录").click()
    page.get_by_label("名字").fill(name)
    page.get_by_label("密码").fill(password)
    page.get_by_role("button", name="登录", exact=False).click()
    expect(page.get_by_role("heading", name="我的房间")).to_be_visible(timeout=10000)


def assert_no_overflow(
    page,
    label: str,
    widths=(320, 820, 1440),
    dialog_selector: str | None = None,
    failures: list[str] | None = None,
):
    original = page.viewport_size or {"width": 1440, "height": 900}
    def fail(msg: str):
        if failures is not None:
            failures.append(msg)
        else:
            raise AssertionError(msg)
    try:
        for width in widths:
            page.set_viewport_size({"width": width, "height": 900})
            page.evaluate(
                "() => new Promise(r => requestAnimationFrame(() => requestAnimationFrame(r)))"
            )
            doc_info = page.evaluate(
                "() => ({ scrollWidth: document.documentElement.scrollWidth, innerWidth: window.innerWidth })"
            )
            if doc_info["scrollWidth"] > doc_info["innerWidth"]:
                fail(
                    f"{label}: horizontal page overflow at {width}px "
                    f"(scrollWidth={doc_info['scrollWidth']} > innerWidth={doc_info['innerWidth']})"
                )
            if dialog_selector:
                dlg_info = page.evaluate(
                    """(sel) => {
                      const d = document.querySelector(sel);
                      if (!d || !d.open) return null;
                      const body = d.querySelector('.vault-dialog-body');
                      const dRect = d.getBoundingClientRect();
                      return {
                        dlgScrollW: d.scrollWidth,
                        dlgClientW: d.clientWidth,
                        dlgRight: dRect.right,
                        dlgLeft: dRect.left,
                        innerWidth: window.innerWidth,
                        bodyScrollW: body ? body.scrollWidth : 0,
                        bodyClientW: body ? body.clientWidth : 0,
                      };
                    }""",
                    dialog_selector,
                )
                if dlg_info is None:
                    fail(f"{label}: expected open dialog {dialog_selector} at {width}px")
                else:
                    if not (dlg_info["dlgLeft"] >= -1 and dlg_info["dlgRight"] <= dlg_info["innerWidth"] + 1):
                        fail(f"{label}: dialog extends outside viewport at {width}px: {dlg_info}")
                    if dlg_info["dlgScrollW"] > dlg_info["dlgClientW"] + 2:
                        fail(f"{label}: dialog horizontal overflow at {width}px: {dlg_info}")
                    if dlg_info["bodyScrollW"] > dlg_info["bodyClientW"] + 2:
                        fail(f"{label}: dialog body horizontal overflow at {width}px: {dlg_info}")
    finally:
        page.set_viewport_size(original)
        page.evaluate(
            "() => new Promise(r => requestAnimationFrame(() => requestAnimationFrame(r)))"
        )


def assert_core_num_inputs_compact(page, label: str, failures: list[str] | None = None):
    """Guard against host CSS (e.g. V2 input[type=number] width:100%) blowing out stat inputs."""
    metrics = page.evaluate(
        """() => {
          const items = [...document.querySelectorAll('.vault-editor-dialog .vault-core-item')];
          return items.map((item) => {
            const inp = item.querySelector('input.vault-core-num-input');
            const key = item.querySelector('.vault-core-key');
            const iRect = inp ? inp.getBoundingClientRect() : null;
            const kRect = key ? key.getBoundingClientRect() : null;
            const itemRect = item.getBoundingClientRect();
            return {
              stat: item.dataset.statKey || '',
              inputWidth: iRect ? Math.round(iRect.width) : 0,
              keyWidth: kRect ? Math.round(kRect.width) : 0,
              itemWidth: Math.round(itemRect.width),
              itemOverflow: item.scrollWidth > item.clientWidth + 2,
            };
          });
        }"""
    )
    assert metrics, f"{label}: expected core stat items in editor"
    bad = [
        m for m in metrics
        if not (40 <= m["inputWidth"] <= 84) or m["keyWidth"] < 20 or m["itemOverflow"]
    ]
    if bad:
        msg = f"{label}: core stat numeric input width/layout broken: {bad[:5]}"
        if failures is not None:
            failures.append(msg)
        else:
            raise AssertionError(msg)


def run_acceptance(base: str, screenshot_dir: Path | None = None) -> list[tuple[str, str]]:
    if screenshot_dir:
        screenshot_dir.mkdir(parents=True, exist_ok=True)
    saved_shots: list[tuple[str, str]] = []

    def snap(page, filename: str, caption: str):
        if not screenshot_dir:
            return
        page.set_viewport_size({"width": 1440, "height": 900})
        page.evaluate(
            "() => new Promise(r => requestAnimationFrame(() => requestAnimationFrame(r)))"
        )
        out = screenshot_dir / filename
        page.screenshot(path=str(out), full_page=False)
        saved_shots.append((str(out.resolve()), caption))

    console_errors: list[str] = []
    page_errors: list[str] = []
    unexpected_http: list[str] = []
    layout_failures: list[str] = []
    allow_error_urls: set[str] = set()
    expect_409_console = False

    with sync_playwright() as p:
        browser = launch_browser(p)
        try:
            ctx_alice = browser.new_context(viewport={"width": 1440, "height": 900})
            ctx_bob = browser.new_context(viewport={"width": 1440, "height": 900})
            ctx_charlie = browser.new_context(viewport={"width": 1440, "height": 900})
            ctx_dave = browser.new_context(viewport={"width": 1440, "height": 900})

            alice = ctx_alice.new_page()
            bob = ctx_bob.new_page()
            charlie = ctx_charlie.new_page()
            dave = ctx_dave.new_page()

            def attach(pg, label: str):
                pg.on(
                    "console",
                    lambda msg: console_errors.append(f"[{label}] {msg.text}")
                    if msg.type == "error"
                    and not (expect_409_console and "status of 409" in msg.text)
                    else None,
                )
                pg.on("pageerror", lambda err: page_errors.append(f"[{label}] {err}"))
                pg.on(
                    "response",
                    lambda res: (
                        unexpected_http.append(f"[{label}] {res.status} {res.url}")
                        if res.status >= 400
                        and not any(tag in res.url for tag in allow_error_urls)
                        else None
                    ),
                )

            attach(alice, "alice")
            attach(bob, "bob")
            attach(charlie, "charlie")
            attach(dave, "dave")

            # =================================================================
            # SCENARIO 1: 0-room account creates cards in lobby, template/.st/text,
            # save draft, logout/re-login, edit, ready, duplicate, delete.
            # =================================================================
            register_classic(alice, base, "alice_vault")
            expect(alice.get_by_test_id("vault-root")).to_be_visible(timeout=10000)
            expect(alice.get_by_text("这里还没有故事")).to_be_visible()
            assert_no_overflow(alice, "Classic lobby 0-room", failures=layout_failures)

            # Test untitled draft creation & ready-without-name guard
            alice.get_by_test_id("vault-create-btn").click()
            editor = alice.get_by_test_id("vault-editor-dialog")
            expect(editor).to_be_visible()
            editor.get_by_test_id("vault-save-ready-btn").click()
            expect(editor.locator(".vault-banner-error")).to_contain_text("角色名称")
            editor.get_by_test_id("vault-save-draft-btn").click()
            expect(editor).to_be_hidden(timeout=10000)
            expect(alice.get_by_test_id("vault-card-list")).to_contain_text("未命名草稿")

            # Create CoC investigator with template + .st + full-text + private rawText
            alice.get_by_test_id("vault-create-btn").click()
            expect(editor).to_be_visible()
            editor.get_by_test_id("vault-name-input").fill("林雾")
            editor.get_by_test_id("vault-ruleset-select").select_option("coc")
            editor.get_by_test_id("vault-template-btn").click()
            assert_core_num_inputs_compact(alice, "Classic editor after CoC template", failures=layout_failures)

            # .st import
            editor.get_by_test_id("vault-st-details").locator("summary").click()
            editor.get_by_test_id("vault-st-input").fill(".st 侦查75 潜行65 HP11 HP_MAX11")
            editor.get_by_test_id("vault-st-parse-btn").click()
            expect(editor.locator(".vault-banner-info")).to_contain_text("解析 4 项核心数值")

            # Full-text import + save to private rawText scratchpad
            raw_secret_note = "PRIVATE-RAWTEXT-NEVER-ENTER-ROOM-98765"
            full_card_text = (
                "手枪: 55\n"
                "外貌：披着深灰风衣的旧书修复师，指节沾着铅灰。\n"
                "背景：曾在阿卡姆图书馆古籍部工作三年。\n"
                "背包：放大镜、防水笔记本、黄铜怀表\n"
                "秘密：在地下书库目击过无名残页。"
            )
            editor.get_by_test_id("vault-text-details").locator("summary").click()
            editor.get_by_test_id("vault-text-input").fill(full_card_text)
            editor.get_by_test_id("vault-text-details").locator("input[type='checkbox']").check()
            editor.get_by_test_id("vault-text-parse-btn").click()
            expect(editor.locator(".vault-banner-info")).to_contain_text("拆解")
            expect(editor.get_by_test_id("vault-appearance-input")).to_have_value(
                "披着深灰风衣的旧书修复师，指节沾着铅灰。"
            )
            expect(editor.get_by_test_id("vault-rawtext-input")).to_have_value(full_card_text)
            # Also open rawText collapsible and add a private scratchpad-only line that is NOT in archive
            raw_with_note = f"{full_card_text}\n{raw_secret_note}"
            editor.locator("summary", has_text="个人车卡草稿笔记").click()
            editor.get_by_test_id("vault-rawtext-input").fill(raw_with_note)

            # Check Classic editor responsive widths (320 / 820 / 1440)
            assert_no_overflow(
                alice,
                "Classic vault editor dialog",
                dialog_selector='dialog[data-testid="vault-editor-dialog"]',
                failures=layout_failures,
            )

            # Save as draft
            editor.get_by_test_id("vault-save-draft-btn").click()
            expect(editor).to_be_hidden(timeout=10000)
            expect(alice.get_by_test_id("vault-card-list")).to_contain_text("林雾")

            # Logout and re-login -> draft still exists and editable
            alice.locator("#logout").click()
            expect(alice.get_by_role("button", name="登录", exact=False)).to_be_visible(timeout=10000)
            login_classic(alice, base, "alice_vault")
            expect(alice.get_by_test_id("vault-card-list")).to_contain_text("林雾")
            expect(alice.get_by_test_id("vault-card-list")).to_contain_text("草稿")

            # Lookup Alice's cards via API for IDs
            cards_res = alice.request.get(f"{base}api/characters").json()
            linwu_card = next(c for c in cards_res["cards"] if c["name"] == "林雾")
            untitled_card = next(c for c in cards_res["cards"] if c["name"] == "")
            linwu_id = linwu_card["id"]

            # Delete untitled draft (handle confirm dialog)
            alice.once("dialog", lambda d: d.accept())
            alice.get_by_test_id(f"vault-delete-{untitled_card['id']}").click()
            expect(alice.get_by_test_id(f"vault-card-{untitled_card['id']}")).to_have_count(0, timeout=10000)

            # Re-open "林雾" draft, adjust SAN -> 58, save as ready
            alice.get_by_test_id(f"vault-edit-{linwu_id}").click()
            expect(editor).to_be_visible()
            san_input = editor.locator('.vault-core-item[data-stat-key="SAN"] input.vault-core-num-input')
            san_input.fill("58")
            san_input.dispatch_event("change")
            editor.get_by_test_id("vault-save-ready-btn").click()
            expect(editor).to_be_hidden(timeout=10000)
            expect(alice.get_by_test_id(f"vault-card-{linwu_id}")).to_contain_text("就绪")

            # Duplicate "林雾" and delete the duplicate
            alice.get_by_test_id(f"vault-duplicate-{linwu_id}").click()
            expect(alice.get_by_test_id("vault-card-list")).to_contain_text("林雾（副本）", timeout=10000)
            cards_after_dup = alice.request.get(f"{base}api/characters").json()["cards"]
            dup_card = next(c for c in cards_after_dup if "副本" in c["name"])
            alice.once("dialog", lambda d: d.accept())
            alice.get_by_test_id(f"vault-delete-{dup_card['id']}").click()
            expect(alice.get_by_test_id(f"vault-card-{dup_card['id']}")).to_have_count(0, timeout=10000)
            expect(alice.get_by_test_id(f"vault-card-{linwu_id}")).to_be_visible()

            # Create a second card (D&D ready) for ruleset mismatch & V3 bring-in
            alice.get_by_test_id("vault-create-btn").click()
            expect(editor).to_be_visible()
            editor.get_by_test_id("vault-name-input").fill("索林·铁锤")
            editor.get_by_test_id("vault-ruleset-select").select_option("dnd")
            editor.get_by_test_id("vault-template-btn").click()
            editor.get_by_test_id("vault-appearance-input").fill("披挂符文链甲的矮人圣武士，胡须编着铜环。")
            editor.get_by_test_id("vault-save-ready-btn").click()
            expect(editor).to_be_hidden(timeout=10000)

            cards_res = alice.request.get(f"{base}api/characters").json()
            thorin_id = next(c["id"] for c in cards_res["cards"] if c["name"] == "索林·铁锤")

            # Scroll to Classic lobby vault and capture Screenshot 1 (1440x900)
            alice.locator("#cards").scroll_into_view_if_needed()
            snap(alice, "classic-lobby-vault.png", "Classic lobby personal vault showing CoC and D&D cards")

            # =================================================================
            # SCENARIO 2: Cross-UI access (V2 & V3) + bring-in across Classic, V2, V3
            # =================================================================
            # Open V2 /v2/#cards -> verify exact same vault + compact core inputs + edit
            alice.goto(f"{base}v2/#cards", wait_until="networkidle")
            expect(alice.get_by_test_id("vault-root")).to_be_visible(timeout=10000)
            expect(alice.get_by_test_id(f"vault-card-{linwu_id}")).to_be_visible()
            expect(alice.get_by_test_id(f"vault-card-{thorin_id}")).to_be_visible()
            assert_no_overflow(alice, "V2 lobby #cards", failures=layout_failures)

            alice.get_by_test_id(f"vault-edit-{linwu_id}").click()
            v2_editor = alice.get_by_test_id("vault-editor-dialog")
            expect(v2_editor).to_be_visible()
            assert_core_num_inputs_compact(alice, "V2 editor core stat inputs", failures=layout_failures)
            assert_no_overflow(
                alice,
                "V2 vault editor dialog",
                dialog_selector='dialog[data-testid="vault-editor-dialog"]',
                failures=layout_failures,
            )
            # Capture Screenshot 2 (1440x900): V2 lobby vault + editor dialog
            snap(alice, "v2-lobby-vault-editor.png", "V2 lobby personal vault and structured character editor")

            # Add stat in V2 and save
            v2_editor.get_by_test_id("vault-add-stat-key").fill("博物学")
            v2_editor.get_by_test_id("vault-add-stat-val").fill("55")
            v2_editor.get_by_test_id("vault-add-stat-btn").click()
            v2_editor.get_by_test_id("vault-save-ready-btn").click()
            expect(v2_editor).to_be_hidden(timeout=10000)

            # Open V3 /v3/#cards -> verify V2 edit persisted & compact core inputs
            alice.goto(f"{base}v3/#cards", wait_until="networkidle")
            expect(alice.get_by_test_id("vault-root")).to_be_visible(timeout=10000)
            expect(alice.get_by_test_id(f"vault-card-{linwu_id}")).to_be_visible()
            expect(alice.get_by_test_id(f"vault-card-{thorin_id}")).to_be_visible()
            assert_no_overflow(alice, "V3 lobby #cards", failures=layout_failures)

            alice.get_by_test_id(f"vault-edit-{linwu_id}").click()
            v3_editor = alice.get_by_test_id("vault-editor-dialog")
            expect(v3_editor).to_be_visible()
            expect(v3_editor.locator('.vault-core-item[data-stat-key="博物学"]')).to_be_visible()
            assert_core_num_inputs_compact(alice, "V3 editor core stat inputs", failures=layout_failures)
            assert_no_overflow(
                alice,
                "V3 vault editor dialog",
                dialog_selector='dialog[data-testid="vault-editor-dialog"]',
                failures=layout_failures,
            )
            v3_editor.locator(".vault-icon-close").click()
            expect(v3_editor).to_be_hidden()

            # Create Campaign A (CoC), Campaign B (CoC), Campaign C (D&D)
            room_a = api_post(alice, f"{base}api/rooms", {"name": "战役A·雾夜", "ruleset": "coc"}).json()
            room_b = api_post(alice, f"{base}api/rooms", {"name": "战役B·孤岛", "ruleset": "coc"}).json()
            room_c = api_post(alice, f"{base}api/rooms", {"name": "战役C·龙巢", "ruleset": "dnd"}).json()
            rid_a, rid_b, rid_c = room_a["id"], room_b["id"], room_c["id"]
            invite_a = alice.request.get(f"{base}api/rooms/{rid_a}").json()["invite"]
            invite_b = alice.request.get(f"{base}api/rooms/{rid_b}").json()["invite"]

            # 2a. Classic room bring-in (Campaign A <- "林雾")
            alice.goto(f"{base}#room/{rid_a}", wait_until="domcontentloaded")
            expect(alice.get_by_test_id("sheet-import-vault")).to_be_visible(timeout=10000)
            alice.get_by_test_id("sheet-import-vault").click()
            imp_dlg = alice.get_by_test_id("vault-import-dialog")
            expect(imp_dlg).to_be_visible()
            imp_dlg.get_by_test_id(f"vault-import-pick-{linwu_id}").click()
            expect(imp_dlg.get_by_test_id("vault-import-preview")).to_be_visible(timeout=10000)
            assert_no_overflow(
                alice,
                "Classic room import preview dialog",
                dialog_selector='dialog[data-testid="vault-import-dialog"]',
                failures=layout_failures,
            )
            imp_dlg.get_by_test_id("vault-import-submit-btn").click()
            expect(imp_dlg).to_be_hidden(timeout=10000)
            expect(alice.locator("[data-game]")).to_contain_text("林雾", timeout=10000)

            # 2b. V2 room bring-in (Campaign B <- "林雾")
            alice.goto(f"{base}v2/#room/{rid_b}", wait_until="domcontentloaded")
            alice.get_by_test_id("right-tab-sheet").click()
            expect(alice.get_by_test_id("sheet-empty-import-vault")).to_be_visible(timeout=10000)
            alice.get_by_test_id("sheet-empty-import-vault").click()
            imp_dlg = alice.get_by_test_id("vault-import-dialog")
            expect(imp_dlg).to_be_visible()
            imp_dlg.get_by_test_id(f"vault-import-pick-{linwu_id}").click()
            expect(imp_dlg.get_by_test_id("vault-import-preview")).to_be_visible(timeout=10000)
            assert_no_overflow(
                alice,
                "V2 room import preview dialog",
                dialog_selector='dialog[data-testid="vault-import-dialog"]',
                failures=layout_failures,
            )
            imp_dlg.get_by_test_id("vault-import-submit-btn").click()
            expect(imp_dlg).to_be_hidden(timeout=10000)
            expect(alice.get_by_test_id("coc-vitals")).to_be_visible(timeout=10000)

            # 2c. V3 room bring-in (Campaign C D&D <- "索林·铁锤")
            alice.goto(f"{base}v3/#room/{rid_c}", wait_until="domcontentloaded")
            alice.get_by_role("navigation", name="桌上工具").get_by_role("button", name="角色", exact=True).click()
            expect(alice.get_by_test_id("sheet-empty-import-vault")).to_be_visible(timeout=10000)
            alice.get_by_test_id("sheet-empty-import-vault").click()
            imp_dlg = alice.get_by_test_id("vault-import-dialog")
            expect(imp_dlg).to_be_visible()
            imp_dlg.get_by_test_id(f"vault-import-pick-{thorin_id}").click()
            expect(imp_dlg.get_by_test_id("vault-import-preview")).to_be_visible(timeout=10000)
            imp_dlg.get_by_test_id("vault-import-submit-btn").click()
            expect(imp_dlg).to_be_hidden(timeout=10000)
            expect(alice.get_by_test_id("dnd-vitals")).to_be_visible(timeout=10000)

            # =================================================================
            # SCENARIO 3: Campaign A / B / Vault isolation + no rawText leak
            # =================================================================
            # Register Bob, Charlie, Dave; Bob joins A & B, Charlie joins A, Dave joins A (as observer)
            register_classic(bob, base, "bob_pl")
            register_classic(charlie, base, "charlie_pl")
            register_classic(dave, base, "dave_obs")
            assert api_post(bob, f"{base}api/join", {"invite": invite_a}).ok
            assert api_post(bob, f"{base}api/join", {"invite": invite_b}).ok
            assert api_post(charlie, f"{base}api/join", {"invite": invite_a}).ok
            assert api_post(dave, f"{base}api/join", {"invite": invite_a}).ok

            snap_a0 = alice.request.get(f"{base}api/rooms/{rid_a}").json()
            alice_seat_a = snap_a0["me"]["id"]
            bob_seat_a = next(s["id"] for s in snap_a0["seats"] if s["name"] == "bob_pl")
            dave_seat_a = next(s["id"] for s in snap_a0["seats"] if s["name"] == "dave_obs")
            # Demote Dave to observer in Room A
            assert api_post(
                alice,
                f"{base}api/rooms/{rid_a}/action",
                {"id": "set-dave-obs", "op": "seat.update", "data": {"seat": dave_seat_a, "role": "observer"}},
            ).ok

            # Mutate "林雾" in Campaign A: deduct HP, add item, edit archive, add status, share secret with Bob
            for act_id, op, data in [
                ("iso-hp", "game.change", {"card": alice_seat_a, "change": {"kind": "core", "key": "HP", "action": "delta", "value": -7}}),
                ("iso-item", "game.change", {"card": alice_seat_a, "change": {"kind": "item", "action": "add", "item": "血迹钥匙"}}),
                ("iso-arch", "game.change", {"card": alice_seat_a, "change": {"kind": "archive", "key": "秘密", "value": "A团专属秘密：地窖密码42"}}),
                ("iso-status", "game.change", {"card": alice_seat_a, "change": {"kind": "status", "action": "add", "name": "重伤", "rounds": 3, "public": True}}),
                ("iso-share", "game.share", {"card": alice_seat_a, "key": "秘密", "seats": [bob_seat_a]}),
            ]:
                res = api_post(alice, f"{base}api/rooms/{rid_a}/action", {"id": act_id, "op": op, "data": data})
                assert res.ok, f"Campaign A mutation {act_id} failed: {res.status} {res.text()}"

            # Verify Campaign A mutated, Campaign B untouched, personal card untouched, and rawText absent from both rooms
            snap_a = alice.request.get(f"{base}api/rooms/{rid_a}").json()
            snap_b = alice.request.get(f"{base}api/rooms/{rid_b}").json()
            vault_linwu = alice.request.get(f"{base}api/characters/{linwu_id}").json()["card"]

            assert raw_secret_note not in json.dumps(snap_a, ensure_ascii=False), "rawText leaked into Room A!"
            assert raw_secret_note not in json.dumps(snap_b, ensure_ascii=False), "rawText leaked into Room B!"
            assert vault_linwu["rawText"] == raw_with_note

            card_a = next(c for c in snap_a["game"]["cards"] if c["id"] == alice_seat_a)
            card_b = next(c for c in snap_b["game"]["cards"] if c["id"] == snap_b["me"]["id"])
            assert card_a["core"]["HP"] == 4
            assert "血迹钥匙" in card_a["archive"].get("背包", "")
            assert any(st["name"] == "重伤" for st in card_a["statuses"])
            assert bob_seat_a in card_a["shares"].get("秘密", [])

            assert card_b["core"]["HP"] == 11, f"Campaign B HP polluted: {card_b['core']}"
            assert "血迹钥匙" not in card_b["archive"].get("背包", "")
            assert card_b["archive"].get("秘密") == "在地下书库目击过无名残页。"
            assert card_b["statuses"] == []
            assert card_b["shares"] == {}

            assert vault_linwu["core"]["HP"] == 11, f"Vault original HP polluted: {vault_linwu['core']}"
            assert "血迹钥匙" not in vault_linwu["archive"].get("背包", "")
            assert vault_linwu["archive"].get("秘密") == "在地下书库目击过无名残页。"
            assert "statuses" not in vault_linwu and "shares" not in vault_linwu

            # Verify Bob sees Campaign A shared secret in Room A, but NOT in Room B
            bob_snap_a = bob.request.get(f"{base}api/rooms/{rid_a}").json()
            bob_snap_b = bob.request.get(f"{base}api/rooms/{rid_b}").json()
            bob_sees_a = next(c for c in bob_snap_a["game"]["cards"] if c["id"] == alice_seat_a)
            bob_sees_b = next(c for c in bob_snap_b["game"]["cards"] if c["id"] == snap_b["me"]["id"])
            assert bob_sees_a["archive"].get("秘密") == "A团专属秘密：地窖密码42"
            assert "秘密" not in bob_sees_b["archive"], "Campaign A share leaked into Campaign B!"

            # Edit personal card -> A & B untouched; duplicate -> bring in -> delete personal card -> room copy survives
            upd = api_post(
                alice,
                f"{base}api/characters/{linwu_id}",
                {
                    "name": "林雾·改",
                    "core": {**vault_linwu["core"], "HP": 15, "急救": 70},
                    "expectedVersion": vault_linwu["version"],
                },
            )
            assert upd.ok, upd.text()
            snap_a2 = alice.request.get(f"{base}api/rooms/{rid_a}").json()
            snap_b2 = alice.request.get(f"{base}api/rooms/{rid_b}").json()
            assert next(c for c in snap_a2["game"]["cards"] if c["id"] == alice_seat_a)["name"] == "林雾"
            assert next(c for c in snap_a2["game"]["cards"] if c["id"] == alice_seat_a)["core"]["HP"] == 4
            assert next(c for c in snap_b2["game"]["cards"] if c["id"] == snap_b["me"]["id"])["name"] == "林雾"
            assert next(c for c in snap_b2["game"]["cards"] if c["id"] == snap_b["me"]["id"])["core"]["HP"] == 11

            # Create a temp personal card, bring into a temp room, delete personal card -> room copy intact
            tmp_card = api_post(
                alice,
                f"{base}api/characters",
                {"name": "易逝旅人", "ruleset": "coc", "status": "ready", "core": {"HP": 9, "HP_MAX": 9, "SAN": 50}},
            ).json()["card"]
            tmp_room = api_post(alice, f"{base}api/rooms", {"name": "删卡隔离测试", "ruleset": "coc"}).json()
            assert api_post(
                alice,
                f"{base}api/rooms/{tmp_room['id']}/action",
                {"id": "bring-tmp-card", "op": "game.card_import", "data": {"characterId": tmp_card["id"]}},
            ).ok
            assert api_post(alice, f"{base}api/characters/{tmp_card['id']}/delete", {}).ok
            tmp_snap = alice.request.get(f"{base}api/rooms/{tmp_room['id']}").json()
            assert any(c["name"] == "易逝旅人" and c["core"]["HP"] == 9 for c in tmp_snap["game"]["cards"])

            # =================================================================
            # SCENARIO 4: Ruleset mismatch, existing-card Diff & anti-silent-overwrite,
            # cardApproval=true (empty seat & overwrite, cancel/reject/approve), idempotency
            # =================================================================
            # 4a. In V3 Campaign C (D&D, already has "索林·铁锤"), add a status first,
            # then open Import dialog and pick CoC card "林雾·改" -> ruleset warning + diff + dual ack!
            snap_c0 = alice.request.get(f"{base}api/rooms/{rid_c}").json()
            alice_seat_c = snap_c0["me"]["id"]
            assert api_post(
                alice,
                f"{base}api/rooms/{rid_c}/action",
                {"id": "c-old-status", "op": "game.change", "data": {"card": alice_seat_c, "change": {"kind": "status", "action": "add", "name": "祝福术", "rounds": 5, "public": True}}},
            ).ok

            alice.goto(f"{base}v3/#room/{rid_c}", wait_until="domcontentloaded")
            alice.get_by_role("navigation", name="桌上工具").get_by_role("button", name="角色", exact=True).click()
            expect(alice.get_by_test_id("sheet-import-vault")).to_be_visible(timeout=10000)
            alice.get_by_test_id("sheet-import-vault").click()
            imp_dlg = alice.get_by_test_id("vault-import-dialog")
            expect(imp_dlg).to_be_visible()
            imp_dlg.get_by_test_id(f"vault-import-pick-{linwu_id}").click()
            expect(imp_dlg.get_by_test_id("vault-import-preview")).to_be_visible(timeout=10000)
            expect(imp_dlg.get_by_test_id("vault-import-ruleset-warning")).to_be_visible()
            expect(imp_dlg.get_by_test_id("vault-import-existing-warning")).to_be_visible()
            expect(imp_dlg.get_by_test_id("vault-import-diff")).to_contain_text("索林·铁锤 → 林雾·改")

            # Capture Screenshot 3 (1440x900): V3 in-room Step 2 diff + ruleset warning preview
            snap(
                alice,
                "v3-room-import-diff-preview.png",
                "V3 room import step 2 showing ruleset warning and diff",
            )
            assert_no_overflow(
                alice,
                "V3 room import Step 2 diff dialog",
                dialog_selector='dialog[data-testid="vault-import-dialog"]',
                failures=layout_failures,
            )

            # Verify submit stays disabled until BOTH ruleset ack & replace ack are checked,
            # footer hint updates dynamically, and unapplied rename disables submit
            submit_btn = imp_dlg.get_by_test_id("vault-import-submit-btn")
            footer_hint = imp_dlg.get_by_test_id("vault-import-footer-hint")
            ack_rs = imp_dlg.get_by_test_id("vault-import-ack-ruleset")
            ack_rp = imp_dlg.get_by_test_id("vault-import-ack-replace")
            expect(submit_btn).to_be_disabled()
            expect(footer_hint).to_contain_text("请先勾选上方风险确认项")
            ack_rs.check()
            expect(submit_btn).to_be_disabled()
            ack_rs.uncheck()
            ack_rp.check()
            expect(submit_btn).to_be_disabled()
            ack_rs.check()
            expect(submit_btn).to_be_enabled()
            expect(footer_hint).not_to_contain_text("请先勾选上方风险确认项")
            # Unapplied rename must block submission and show inline notice
            imp_dlg.get_by_test_id("vault-import-name-input").fill("未应用临时名")
            expect(imp_dlg.get_by_test_id("vault-import-name-pending")).to_be_visible()
            expect(submit_btn).to_be_disabled()
            # Cancel -> zero side effects
            imp_dlg.get_by_role("button", name="取消", exact=True).click()
            expect(imp_dlg).to_be_hidden()
            snap_c_cancel = alice.request.get(f"{base}api/rooms/{rid_c}").json()
            c_card_still = next(c for c in snap_c_cancel["game"]["cards"] if c["id"] == alice_seat_c)
            assert c_card_still["name"] == "索林·铁锤"
            assert any(st["name"] == "祝福术" for st in c_card_still["statuses"])

            # Re-open, tick BOTH acks, confirm overwrite -> replaces & clears old statuses/shares!
            alice.get_by_test_id("sheet-import-vault").click()
            imp_dlg = alice.get_by_test_id("vault-import-dialog")
            imp_dlg.get_by_test_id(f"vault-import-pick-{linwu_id}").click()
            expect(imp_dlg.get_by_test_id("vault-import-preview")).to_be_visible(timeout=10000)
            imp_dlg.get_by_test_id("vault-import-ack-ruleset").check()
            imp_dlg.get_by_test_id("vault-import-ack-replace").check()
            expect(imp_dlg.get_by_test_id("vault-import-submit-btn")).to_be_enabled()
            imp_dlg.get_by_test_id("vault-import-submit-btn").click()
            expect(imp_dlg).to_be_hidden(timeout=10000)

            snap_c_after = alice.request.get(f"{base}api/rooms/{rid_c}").json()
            c_card_new = next(c for c in snap_c_after["game"]["cards"] if c["id"] == alice_seat_c)
            assert c_card_new["name"] == "林雾·改"
            assert c_card_new["statuses"] == [], "Old statuses were not cleared on overwrite!"
            assert c_card_new["shares"] == {}, "Old shares were not cleared on overwrite!"

            # Also test overwriting Campaign A card clears old statuses AND old shares
            alice_v = alice.request.get(f"{base}api/characters/{thorin_id}").json()["card"]["version"]
            prev_a = api_post(
                alice,
                f"{base}api/rooms/{rid_a}/card-import/preview",
                {"characterId": thorin_id, "seat": alice_seat_a},
            ).json()
            assert prev_a["existingCard"]["statusesCount"] == 1
            assert "秘密" in prev_a["existingCard"]["sharedSections"]
            res_rep_a = api_post(
                alice,
                f"{base}api/rooms/{rid_a}/action",
                {
                    "id": "rep-a-clear-shares",
                    "op": "game.card_import",
                    "data": {
                        "characterId": thorin_id,
                        "seat": alice_seat_a,
                        "replace": True,
                        "expectedExistingDigest": prev_a["existingCard"]["digest"],
                        "expectedSourceVersion": alice_v,
                        "allowRulesetMismatch": True,
                    },
                },
            )
            assert res_rep_a.ok, res_rep_a.text()
            snap_a_rep = alice.request.get(f"{base}api/rooms/{rid_a}").json()
            a_card_rep = next(c for c in snap_a_rep["game"]["cards"] if c["id"] == alice_seat_a)
            assert a_card_rep["name"] == "索林·铁锤"
            assert a_card_rep["statuses"] == [] and a_card_rep["shares"] == {}

            # 4b. cardApproval=true: empty-seat pending & overwrite pending
            assert api_post(
                alice,
                f"{base}api/rooms/{rid_a}/action",
                {"id": "enable-card-approval", "op": "room.settings", "data": {"cardApproval": True}},
            ).ok

            bob_card1 = api_post(
                bob,
                f"{base}api/characters",
                {
                    "name": "鲍勃调查员",
                    "ruleset": "coc",
                    "status": "ready",
                    "appearance": "戴圆框眼镜的法医",
                    "core": {"HP": 12, "HP_MAX": 12, "SAN": 65},
                    "archive": {"秘密": "BOB-PENDING-SECRET-XYZ"},
                },
            ).json()["card"]
            bob_card2 = api_post(
                bob,
                f"{base}api/characters",
                {
                    "name": "鲍勃二号",
                    "ruleset": "coc",
                    "status": "ready",
                    "appearance": "身着皮夹克的私家侦探",
                    "core": {"HP": 14, "HP_MAX": 14, "SAN": 55},
                    "archive": {"秘密": "BOB-OVERWRITE-SECRET-XYZ"},
                },
            ).json()["card"]

            # Empty-seat pending import by Bob in V2
            bob.goto(f"{base}v2/#room/{rid_a}", wait_until="domcontentloaded")
            bob.get_by_test_id("right-tab-sheet").click()
            bob.get_by_test_id("sheet-import-vault").click()
            b_dlg = bob.get_by_test_id("vault-import-dialog")
            b_dlg.get_by_test_id(f"vault-import-pick-{bob_card1['id']}").click()
            expect(b_dlg.get_by_test_id("vault-import-approval-notice")).to_be_visible(timeout=10000)
            b_dlg.get_by_test_id("vault-import-submit-btn").click()
            expect(b_dlg).to_be_hidden(timeout=10000)

            # Verify no empty-shell card created and Charlie (other PL) cannot see pending request
            bob_view_pending = bob.request.get(f"{base}api/rooms/{rid_a}").json()
            assert not any(c["id"] == bob_seat_a for c in bob_view_pending["game"]["cards"]), "Empty shell card created!"
            pending_req_1 = next(
                r for r in bob_view_pending["game"]["requests"] if r["status"] == "pending" and r["seat"] == bob_seat_a
            )
            charlie_view_pending = charlie.request.get(f"{base}api/rooms/{rid_a}").json()
            assert charlie_view_pending["game"]["requests"] == [], "Other player saw pending card import!"
            assert "BOB-PENDING-SECRET-XYZ" not in json.dumps(charlie_view_pending, ensure_ascii=False)
            assert not any(c["id"] == bob_seat_a for c in charlie_view_pending["game"]["cards"])

            # Player cancels own pending import via UI button -> still no card
            cancel_btn = bob.get_by_test_id(f"sheet-cancel-request-{pending_req_1['id']}")
            expect(cancel_btn).to_be_visible(timeout=10000)
            cancel_btn.click()
            bob.wait_for_function(
                f"() => !document.querySelector('[data-testid=\"sheet-cancel-request-{pending_req_1['id']}\"]')",
                timeout=10000,
            )
            bob_after_cancel = bob.request.get(f"{base}api/rooms/{rid_a}").json()
            assert not any(r["status"] == "pending" for r in bob_after_cancel["game"]["requests"])
            assert not any(c["id"] == bob_seat_a for c in bob_after_cancel["game"]["cards"])

            # Bob submits again -> KP rejects -> still no empty shell card
            r_pend2 = api_post(
                bob,
                f"{base}api/rooms/{rid_a}/action",
                {"id": "bob-empty-pend-2", "op": "game.card_import", "data": {"characterId": bob_card1["id"]}},
            ).json()
            assert r_pend2["pending"] is True
            # Duplicate clientId replay -> returns exact same requestId, no duplicate pending
            r_pend2_dup = api_post(
                bob,
                f"{base}api/rooms/{rid_a}/action",
                {"id": "bob-empty-pend-2", "op": "game.card_import", "data": {"characterId": bob_card1["id"]}},
            ).json()
            assert r_pend2_dup["requestId"] == r_pend2["requestId"]
            assert (
                len([r for r in alice.request.get(f"{base}api/rooms/{rid_a}").json()["game"]["requests"] if r["status"] == "pending"])
                == 1
            )

            assert api_post(
                alice,
                f"{base}api/rooms/{rid_a}/action",
                {"id": "kp-reject-empty", "op": "game.review", "data": {"id": r_pend2["requestId"], "approve": False}},
            ).ok
            assert not any(
                c["id"] == bob_seat_a for c in alice.request.get(f"{base}api/rooms/{rid_a}").json()["game"]["cards"]
            )

            # Bob submits empty-seat import a 3rd time -> KP approves in Classic UI -> card created!
            r_pend3 = api_post(
                bob,
                f"{base}api/rooms/{rid_a}/action",
                {"id": "bob-empty-pend-3", "op": "game.card_import", "data": {"characterId": bob_card1["id"]}},
            ).json()
            assert r_pend3["pending"] is True
            alice.goto(f"{base}#room/{rid_a}", wait_until="domcontentloaded")
            pending_item = alice.locator(".game-pending-item").filter(has_text="鲍勃调查员")
            expect(pending_item).to_be_visible(timeout=10000)
            pending_item.get_by_role("button", name="通过", exact=True).click()
            expect(pending_item).to_have_count(0, timeout=10000)
            snap_after_approve = alice.request.get(f"{base}api/rooms/{rid_a}").json()
            bob_card_live = next(c for c in snap_after_approve["game"]["cards"] if c["id"] == bob_seat_a)
            assert bob_card_live["name"] == "鲍勃调查员" and bob_card_live["core"]["HP"] == 12

            # Overwrite pending import under cardApproval=true: reject keeps original intact, approve replaces!
            prev_bob_ov = api_post(
                bob,
                f"{base}api/rooms/{rid_a}/card-import/preview",
                {"characterId": bob_card2["id"]},
            ).json()
            r_ov1 = api_post(
                bob,
                f"{base}api/rooms/{rid_a}/action",
                {
                    "id": "bob-ov-pend-1",
                    "op": "game.card_import",
                    "data": {
                        "characterId": bob_card2["id"],
                        "replace": True,
                        "expectedExistingDigest": prev_bob_ov["existingCard"]["digest"],
                    },
                },
            ).json()
            assert r_ov1["pending"] is True
            # Other player still cannot see pending overwrite
            charlie_ov = charlie.request.get(f"{base}api/rooms/{rid_a}").json()
            assert charlie_ov["game"]["requests"] == []
            assert "BOB-OVERWRITE-SECRET-XYZ" not in json.dumps(charlie_ov, ensure_ascii=False)
            # Reject -> original "鲍勃调查员" intact
            assert api_post(
                alice,
                f"{base}api/rooms/{rid_a}/action",
                {"id": "kp-reject-ov", "op": "game.review", "data": {"id": r_ov1["requestId"], "approve": False}},
            ).ok
            still_bob1 = next(
                c for c in alice.request.get(f"{base}api/rooms/{rid_a}").json()["game"]["cards"] if c["id"] == bob_seat_a
            )
            assert still_bob1["name"] == "鲍勃调查员" and still_bob1["core"]["HP"] == 12

            # Re-submit overwrite & approve -> replaced cleanly
            r_ov2 = api_post(
                bob,
                f"{base}api/rooms/{rid_a}/action",
                {
                    "id": "bob-ov-pend-2",
                    "op": "game.card_import",
                    "data": {
                        "characterId": bob_card2["id"],
                        "replace": True,
                        "expectedExistingDigest": prev_bob_ov["existingCard"]["digest"],
                    },
                },
            ).json()
            assert r_ov2["pending"] is True
            unsaved_note = "旧卡的待审档案仍需保留。" * 12 + "查阅末尾"
            assert api_post(
                bob, f"{base}api/rooms/{rid_a}/action",
                {"id": "old-archive", "op": "game.change", "data": {
                    "change": {"kind": "archive", "key": "笔记", "value": unsaved_note}
                }},
            ).json()["pending"] is True
            assert api_post(
                alice,
                f"{base}api/rooms/{rid_a}/action",
                {"id": "kp-approve-ov", "op": "game.review", "data": {"id": r_ov2["requestId"], "approve": True}},
            ).ok
            now_bob2 = next(
                c for c in alice.request.get(f"{base}api/rooms/{rid_a}").json()["game"]["cards"] if c["id"] == bob_seat_a
            )
            assert now_bob2["name"] == "鲍勃二号" and now_bob2["core"]["HP"] == 14
            assert "笔记" not in now_bob2["archive"]
            assert unsaved_note not in json.dumps(
                charlie.request.get(f"{base}api/rooms/{rid_a}").json(), ensure_ascii=False
            )
            for ui in ("", "v2/", "v3/"):
                bob.goto(f"{base}{ui}#room/{rid_a}", wait_until="domcontentloaded")
                if ui == "v2/":
                    bob.get_by_test_id("right-tab-sheet").click()
                elif ui == "v3/":
                    bob.get_by_role("navigation", name="桌上工具").get_by_role("button", name="角色", exact=True).click()
                history = bob.get_by_text("因角色卡被覆盖而失效的修改", exact=False)
                history.click(timeout=8000)
                expect(bob.get_by_text(unsaved_note, exact=False)).to_be_visible()

            # Idempotency on personal card creation with duplicate requestId + rapid UI double-click
            idem_payload = {"name": "幂等角色", "ruleset": "custom", "status": "ready", "requestId": "idem-create-001"}
            c1 = api_post(bob, f"{base}api/characters", idem_payload).json()
            c2 = api_post(bob, f"{base}api/characters", idem_payload).json()
            assert c1["card"]["id"] == c2["card"]["id"] and c2.get("replayed") is True

            # Rapid UI double-click on save-ready button must only create ONE card
            bob.goto(f"{base}v2/#cards", wait_until="networkidle")
            before_dbl = len(bob.request.get(f"{base}api/characters").json()["cards"])
            bob.get_by_test_id("vault-create-btn").click()
            b_ed = bob.get_by_test_id("vault-editor-dialog")
            expect(b_ed).to_be_visible()
            b_ed.get_by_test_id("vault-name-input").fill("双击防重角色")
            b_ed.evaluate(
                """() => {
                  const btn = document.querySelector('[data-testid="vault-save-ready-btn"]');
                  btn.click();
                  btn.click();
                  btn.click();
                }"""
            )
            expect(b_ed).to_be_hidden(timeout=10000)
            after_dbl = bob.request.get(f"{base}api/characters").json()["cards"]
            assert len(after_dbl) == before_dbl + 1, "Rapid clicks created duplicate personal cards!"
            assert sum(1 for c in after_dbl if c["name"] == "双击防重角色") == 1

            # =================================================================
            # SCENARIO 5: Privacy isolation, observer restrictions, viewports
            # =================================================================
            # Bob UI sees none of Alice's personal cards
            bob.goto(f"{base}#cards", wait_until="networkidle")
            expect(bob.get_by_test_id("vault-root")).to_be_visible(timeout=10000)
            bob_vault_text = bob.get_by_test_id("vault-card-list").text_content() or ""
            assert "林雾" not in bob_vault_text and "索林" not in bob_vault_text

            # Bob probing Alice's character endpoints -> 404
            allow_error_urls.add(f"/api/characters/{linwu_id}")
            allow_error_urls.add("/card-import/preview")
            allow_error_urls.add("/action")
            assert bob.request.get(f"{base}api/characters/{linwu_id}").status == 404
            assert api_post(bob, f"{base}api/characters/{linwu_id}", {"name": "hacked"}).status == 404
            assert api_post(bob, f"{base}api/characters/{linwu_id}/duplicate", {}).status == 404
            assert api_post(bob, f"{base}api/characters/{linwu_id}/delete", {}).status == 404
            assert api_post(bob, f"{base}api/rooms/{rid_a}/card-import/preview", {"characterId": linwu_id}).status == 404

            # Dave (observer in Room A): NO bring-in entry in Classic, V2, or V3, and API returns 403
            dave_card = api_post(
                dave,
                f"{base}api/characters",
                {"name": "旁观者自建卡", "ruleset": "coc", "status": "ready"},
            ).json()["card"]
            assert api_post(
                dave, f"{base}api/rooms/{rid_a}/card-import/preview", {"characterId": dave_card["id"]}
            ).status == 403
            assert api_post(
                dave,
                f"{base}api/rooms/{rid_a}/action",
                {"id": "obs-import-denied", "op": "game.card_import", "data": {"characterId": dave_card["id"]}},
            ).status == 403

            # Verify KP sees eligible seat selector (includes PLs, excludes observer Dave)
            # and does NOT see "需主持审核" badge in Step 1 even though cardApproval=true;
            # also verify Classic 409 conflict stays inline without double global #notices toast
            alice.goto(f"{base}#room/{rid_a}", wait_until="domcontentloaded")
            expect(alice.get_by_test_id("sheet-import-vault")).to_be_visible(timeout=10000)
            alice.get_by_test_id("sheet-import-vault").click()
            kp_imp = alice.get_by_test_id("vault-import-dialog")
            expect(kp_imp.get_by_test_id("vault-import-step-pick")).to_be_visible(timeout=10000)
            assert "需主持审核" not in (kp_imp.locator(".vault-context-bar").text_content() or ""), (
                "KP should not see 需主持审核 badge in Step 1"
            )
            kp_imp.get_by_test_id(f"vault-import-pick-{thorin_id}").click()
            seat_sel = kp_imp.get_by_test_id("vault-import-seat-select")
            expect(seat_sel).to_be_visible(timeout=10000)
            seat_opts = seat_sel.locator("option").all_text_contents()
            assert any("bob_pl" in o for o in seat_opts), f"Expected PL bob in eligibleSeats: {seat_opts}"
            assert not any("dave_obs" in o for o in seat_opts), f"Observer dave leaked into eligibleSeats: {seat_opts}"
            # Trigger Classic 409 source_version_changed while preview is open -> inline notice only, no global #notices
            thorin_now = alice.request.get(f"{base}api/characters/{thorin_id}").json()["card"]
            assert api_post(
                alice,
                f"{base}api/characters/{thorin_id}",
                {"appearance": "并发更新后的矮人外貌", "expectedVersion": thorin_now["version"]},
            ).ok
            kp_imp.get_by_test_id("vault-import-ack-ruleset").check()
            kp_imp.get_by_test_id("vault-import-ack-replace").check()
            expect_409_console = True
            try:
                kp_imp.get_by_test_id("vault-import-submit-btn").click()
                expect(kp_imp.get_by_test_id("vault-import-error")).to_be_visible(timeout=10000)
            finally:
                expect_409_console = False
            assert (alice.locator("#notices").text_content() or "").strip() == "", (
                "Classic 409 conflict triggered duplicate global #notices toast!"
            )
            kp_imp.get_by_role("button", name="取消", exact=True).click()
            expect(kp_imp).to_be_hidden()

            # Classic observer check
            dave.goto(f"{base}#room/{rid_a}", wait_until="domcontentloaded")
            expect(dave.locator("[data-game]")).to_be_visible(timeout=10000)
            expect(dave.get_by_test_id("sheet-import-vault")).to_be_hidden()

            # V2 observer check
            dave.goto(f"{base}v2/#room/{rid_a}", wait_until="domcontentloaded")
            dave.get_by_test_id("right-tab-sheet").click()
            expect(dave.get_by_test_id("sheet-import-vault")).to_be_hidden()
            expect(dave.get_by_test_id("sheet-empty-import-vault")).to_have_count(0)

            # V3 observer check
            dave.goto(f"{base}v3/#room/{rid_a}", wait_until="domcontentloaded")
            dave.get_by_role("navigation", name="桌上工具").get_by_role("button", name="角色", exact=True).click()
            expect(dave.get_by_test_id("sheet-import-vault")).to_be_hidden()
            expect(dave.get_by_test_id("sheet-empty-import-vault")).to_have_count(0)

            assert not console_errors, f"Console errors: {console_errors}"
            assert not page_errors, f"Page errors: {page_errors}"
            assert not unexpected_http, f"Unexpected HTTP errors: {unexpected_http}"
            assert not layout_failures, f"Layout/CSS failures ({len(layout_failures)}): {layout_failures}"
        finally:
            browser.close()

    return saved_shots


def main():
    parser = argparse.ArgumentParser(description="Issue #13 Personal Character Vault E2E acceptance")
    parser.add_argument("--screenshots", type=Path, default=None, help="Optional directory to save 1440x900 screenshots")
    args = parser.parse_args()
    with local_server() as base:
        shots = run_acceptance(base, args.screenshots)
    print("PERSONAL CARDS BROWSER ACCEPTANCE PASSED")
    for path, caption in shots:
        print(f"Screenshot: {path} | {caption}")


if __name__ == "__main__":
    main()
