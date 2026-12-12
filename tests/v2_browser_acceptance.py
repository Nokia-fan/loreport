"""Playwright end-to-end browser acceptance test for Loreport V2 frontend (/v2/)."""

from __future__ import annotations

import socket
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from pathlib import Path

from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parent.parent


def find_free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def wait_for_server(base_url: str, timeout: float = 15.0) -> None:
    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            with urllib.request.urlopen(f"{base_url}/api/me", timeout=2) as resp:
                if resp.status == 200:
                    return
        except Exception:
            time.sleep(0.15)
    raise RuntimeError(f"Server did not become ready at {base_url} within {timeout}s")


def launch_browser(p):
    try:
        return p.chromium.launch(headless=True)
    except Exception:
        return p.chromium.launch(channel="chrome", headless=True)


def run_acceptance(base_url: str) -> None:
    console_errors: list[str] = []
    page_errors: list[str] = []
    failed_requests: list[str] = []

    with sync_playwright() as p:
        browser = launch_browser(p)
        try:
            ctx_kp = browser.new_context(viewport={"width": 1440, "height": 900})
            ctx_pl = browser.new_context(viewport={"width": 1440, "height": 900})
            page = ctx_kp.new_page()
            pl_page = ctx_pl.new_page()

            def attach_listeners(pg, label: str) -> None:
                pg.on(
                    "console",
                    lambda msg: console_errors.append(f"[{label}] ({pg.url}) {msg.text}")
                    if msg.type == "error" and "/v2/" in pg.url
                    else None,
                )
                pg.on("pageerror", lambda err: page_errors.append(f"[{label}] ({pg.url}) {err}") if "/v2/" in pg.url else None)
                pg.on(
                    "response",
                    lambda res: failed_requests.append(f"[{label}] {res.status} {res.url}")
                    if ("/v2/" in res.url or "/api/" in res.url) and res.status >= 400
                    else None,
                )

            attach_listeners(page, "kp")
            attach_listeners(pl_page, "pl")

            # 1. Verify /v2 redirect -> /v2/ and Auth view loads cleanly
            page.goto(f"{base_url}/v2", wait_until="networkidle")
            assert page.url.rstrip("/").endswith("/v2"), f"Unexpected URL: {page.url}"
            assert page.locator(".topbar").get_by_test_id("ui-switcher").is_visible()
            assert page.get_by_test_id("ui-switch-v2").get_attribute("aria-current") == "page"
            assert page.get_by_test_id("ui-switch-classic").is_visible()
            assert page.get_by_test_id("ui-switch-v3").is_visible()
            assert page.locator(".auth-card a[href^='/v3']").count() == 0
            for width in (320, 820, 1440):
                page.set_viewport_size({"width": width, "height": 900})
                assert page.evaluate("() => document.documentElement.scrollWidth <= window.innerWidth"), f"V2 auth overflow at {width}px"
            page.get_by_test_id("auth-tab-register").click()
            page.get_by_test_id("auth-name").fill("v2_kp")
            page.get_by_test_id("auth-password").fill("Pass123456!")
            page.get_by_test_id("auth-submit").click()
            page.get_by_test_id("lobby-username").wait_for(timeout=10000)
            assert page.get_by_test_id("lobby-username").text_content() == "v2_kp"
            assert page.locator(".topbar").get_by_test_id("ui-switcher").is_visible()
            assert page.get_by_test_id("ui-switch-v2").get_attribute("aria-current") == "page"
            assert page.locator(".lobby-main a[href^='/v3']").count() == 0
            for width in (320, 820, 1440):
                page.set_viewport_size({"width": width, "height": 900})
                assert page.evaluate("() => document.documentElement.scrollWidth <= window.innerWidth"), f"V2 lobby overflow at {width}px"

            # Verify reload keeps session
            page.reload(wait_until="networkidle")
            page.get_by_test_id("lobby-username").wait_for(timeout=10000)

            # 2. Create CoC room and verify strict CoC right-panel filtering
            page.get_by_test_id("open-create-room").click()
            page.get_by_test_id("create-room-name").fill("阿卡姆雾夜")
            page.get_by_test_id("ruleset-option-coc").click()
            page.get_by_test_id("create-room-submit").click()

            page.get_by_test_id("room-shell").wait_for(timeout=10000)
            page.wait_for_function(
                "() => document.querySelector('[data-testid=\"room-shell\"]')?.getAttribute('data-ruleset') === 'coc'",
                timeout=10000,
            )
            assert "CoC" in (page.get_by_test_id("room-ruleset-badge").text_content() or "")

            # Right panel tabs in CoC: MUST have dice/sheet/combat/scenes/studio
            assert page.get_by_test_id("right-tab-dice").is_visible()
            assert page.get_by_test_id("right-tab-sheet").is_visible()
            assert page.get_by_test_id("right-tab-scenes").is_visible()
            assert page.get_by_test_id("right-tab-studio").is_visible()
            assert page.get_by_test_id("right-tab-combat").is_visible()

            # Dice panel in CoC: MUST have CoC bonus bar & SAN quick button, MUST NOT have D&D adv bar
            assert page.get_by_test_id("dice-coc-section").is_visible()
            assert page.get_by_test_id("coc-bonus-bar").is_visible()
            assert page.get_by_test_id("coc-quick-san").is_visible()
            assert page.get_by_test_id("dnd-adv-bar").count() == 0

            # Execute a CoC roll
            page.get_by_test_id("dice-roll-submit").click()
            page.get_by_test_id("roll-entry").first.wait_for(timeout=10000)

            # Sheet panel in CoC: create self card -> shows HP/SAN/MP/LUCK vitals
            page.get_by_test_id("right-tab-sheet").click()
            page.get_by_test_id("sheet-create-self").click()
            page.locator(".modal-footer .btn-primary").click()
            page.get_by_test_id("coc-vitals").wait_for(timeout=10000)
            coc_vitals_text = page.get_by_test_id("coc-vitals").text_content() or ""
            assert "SAN" in coc_vitals_text and "幸运" in coc_vitals_text

            # Studio panel in CoC: MUST NOT show D&D default DC input
            page.get_by_test_id("right-tab-studio").click()
            page.get_by_test_id("studio-settings-card").wait_for(timeout=10000)
            assert page.get_by_test_id("settings-dnd-dc").count() == 0

            coc_invite = (page.get_by_test_id("copy-invite-btn").text_content() or "").replace("邀请码:", "").strip()
            assert coc_invite, "Expected invite code on KP room bar"
            coc_room_hash = page.evaluate("() => window.location.hash")
            assert coc_room_hash.startswith("#room/"), f"Expected #room/<id>, got {coc_room_hash}"

            # 3. Create D&D room and verify strict D&D right-panel filtering
            page.get_by_test_id("room-back-lobby").click()
            page.get_by_test_id("lobby-room-grid").wait_for(timeout=10000)
            assert "CoC" in (page.get_by_test_id("lobby-room-grid").text_content() or "")

            page.get_by_test_id("open-create-room").click()
            page.get_by_test_id("create-room-name").fill("费伦地城")
            page.get_by_test_id("ruleset-option-dnd").click()
            page.get_by_test_id("create-room-submit").click()

            page.wait_for_function(
                "() => document.querySelector('[data-testid=\"room-shell\"]')?.getAttribute('data-ruleset') === 'dnd'",
                timeout=10000,
            )
            assert page.get_by_test_id("right-tab-combat").is_visible()
            assert page.get_by_test_id("dice-dnd-section").is_visible()
            assert page.get_by_test_id("dnd-adv-bar").is_visible()
            assert page.get_by_test_id("coc-bonus-bar").count() == 0
            assert page.get_by_test_id("coc-quick-san").count() == 0

            page.get_by_test_id("right-tab-sheet").click()
            page.get_by_test_id("sheet-create-self").click()
            page.locator(".modal-footer .btn-primary").click()
            page.get_by_test_id("dnd-vitals").wait_for(timeout=10000)
            dnd_vitals_text = page.get_by_test_id("dnd-vitals").text_content() or ""
            assert "法术位" in dnd_vitals_text and "SAN" not in dnd_vitals_text

            page.get_by_test_id("right-tab-combat").click()
            page.get_by_test_id("panel-combat").wait_for(timeout=10000)
            assert "null" not in page.get_by_test_id("panel-combat").inner_text()
            page.get_by_test_id("combat-toggle-mode").click()
            page.wait_for_function(
                "() => (document.querySelector('[data-testid=\"panel-combat\"]')?.textContent || '').includes('战斗轮')",
                timeout=10000,
            )

            # 4. Create Custom room and verify full toolkit
            page.get_by_test_id("room-back-lobby").click()
            page.get_by_test_id("open-create-room").click()
            page.get_by_test_id("create-room-name").fill("星际漫游")
            page.get_by_test_id("ruleset-option-custom").click()
            page.get_by_test_id("create-room-submit").click()

            page.wait_for_function(
                "() => document.querySelector('[data-testid=\"room-shell\"]')?.getAttribute('data-ruleset') === 'custom'",
                timeout=10000,
            )
            assert page.get_by_test_id("right-tab-dice").is_visible()
            assert page.get_by_test_id("right-tab-sheet").is_visible()
            assert page.get_by_test_id("right-tab-combat").is_visible()
            assert page.get_by_test_id("right-tab-scenes").is_visible()
            assert page.get_by_test_id("right-tab-studio").is_visible()
            assert page.get_by_test_id("dice-custom-section").is_visible()
            assert page.get_by_test_id("custom-dice-mode-coc").is_visible()
            assert page.get_by_test_id("custom-dice-mode-dnd").is_visible()

            # 5. Scrollable timeline, jump-to-bottom + unread counter, persistent composer focus & idle chat
            # Return to CoC room and join with second user (PL)
            page.goto(f"{base_url}/v2/{coc_room_hash}", wait_until="domcontentloaded")
            page.get_by_test_id("main-timeline").wait_for(timeout=10000)

            pl_page.goto(f"{base_url}/v2/", wait_until="networkidle")
            pl_page.get_by_test_id("auth-tab-register").click()
            pl_page.get_by_test_id("auth-name").fill("v2_pl")
            pl_page.get_by_test_id("auth-password").fill("Pass123456!")
            pl_page.get_by_test_id("auth-submit").click()
            pl_page.get_by_test_id("join-invite-input").wait_for(timeout=10000)
            pl_page.get_by_test_id("join-invite-input").fill(coc_invite)
            pl_page.get_by_test_id("join-room-submit").click()
            pl_page.get_by_test_id("main-timeline").wait_for(timeout=10000)

            # Flood 24 IC messages via PL session so KP timeline overflows clearly
            pl_page.evaluate(
                """async () => {
                  const rid = decodeURIComponent(location.hash.replace('#room/', ''));
                  for (let i = 1; i <= 24; i++) {
                    await fetch(`/api/rooms/${encodeURIComponent(rid)}/action`, {
                      method: 'POST',
                      credentials: 'same-origin',
                      headers: { 'Content-Type': 'application/json' },
                      body: JSON.stringify({
                        id: `flood-${i}-${Date.now()}`,
                        op: 'chat.send',
                        data: { channel: 'ic', text: `第 ${i} 段调查记录：雨夜中的阿卡姆钟楼传来低沉回响，灯火摇曳。` }
                      })
                    });
                  }
                }"""
            )

            page.wait_for_function(
                "() => document.querySelectorAll('[data-testid=\"timeline-message\"]').length >= 24",
                timeout=15000,
            )

            # Confirm timeline is genuinely scrollable
            metrics = page.evaluate(
                """() => {
                  const el = document.querySelector('[data-testid="main-timeline"]');
                  return { scrollHeight: el.scrollHeight, clientHeight: el.clientHeight, scrollTop: el.scrollTop };
                }"""
            )
            assert metrics["scrollHeight"] > metrics["clientHeight"] + 250, f"Timeline did not overflow: {metrics}"

            # Scroll up to top (simulate reading older history) -> jump-to-bottom MUST appear
            page.evaluate(
                """() => {
                  const el = document.querySelector('[data-testid="main-timeline"]');
                  el.scrollTop = 0;
                  el.dispatchEvent(new Event('scroll'));
                }"""
            )
            page.get_by_test_id("jump-to-bottom").wait_for(state="visible", timeout=5000)

            # Focus composer and type unsent draft BEFORE new incoming messages arrive
            composer = page.get_by_test_id("composer-input")
            composer.click()
            composer.fill("未发送的场内草稿，轮询不可清空")

            # PL sends 2 more IC messages while KP is scrolled up reading history
            pl_page.evaluate(
                """async () => {
                  const rid = decodeURIComponent(location.hash.replace('#room/', ''));
                  for (let i = 1; i <= 2; i++) {
                    await fetch(`/api/rooms/${encodeURIComponent(rid)}/action`, {
                      method: 'POST',
                      credentials: 'same-origin',
                      headers: { 'Content-Type': 'application/json' },
                      body: JSON.stringify({
                        id: `extra-${i}-${Date.now()}`,
                        op: 'chat.send',
                        data: { channel: 'ic', text: `新到达的紧急线索 #${i}` }
                      })
                    });
                  }
                }"""
            )

            page.wait_for_function(
                "() => (document.querySelector('[data-testid=\"jump-unread-badge\"]')?.textContent || '').includes('2')",
                timeout=15000,
            )
            # Verify scroll was NOT yanked to bottom and composer draft + focus survived!
            scroll_after = page.evaluate("() => document.querySelector('[data-testid=\"main-timeline\"]').scrollTop")
            assert scroll_after < 50, f"Scroll was yanked while reading history: scrollTop={scroll_after}"
            assert composer.input_value() == "未发送的场内草稿，轮询不可清空"

            # Click floating jump-to-bottom -> jumps smoothly to bottom and hides itself
            page.get_by_test_id("jump-to-bottom").click()
            page.wait_for_function(
                """() => {
                  const el = document.querySelector('[data-testid="main-timeline"]');
                  return (el.scrollHeight - el.scrollTop - el.clientHeight) <= 30;
                }""",
                timeout=5000,
            )
            page.get_by_test_id("jump-to-bottom").wait_for(state="hidden", timeout=5000)

            # 6. Left-side Idle Chat ("闲聊") + XSS safety + unsent IC draft untouched
            xss_probe = "闲聊测试 <img src=x onerror=window.__v2_xss=1> 不打断主舞台"
            page.get_by_test_id("idle-chat-input").fill(xss_probe)
            page.get_by_test_id("idle-chat-send").click()
            page.wait_for_function(
                "() => (document.querySelector('[data-testid=\"idle-chat-feed\"]')?.textContent || '').includes('不打断主舞台')",
                timeout=10000,
            )
            assert page.evaluate("() => window.__v2_xss === undefined"), "XSS probe executed!"
            # Main IC composer draft must remain intact!
            assert composer.input_value() == "未发送的场内草稿，轮询不可清空"

            # Verify switching main composer IC <-> OOC preserves per-channel unsent draft
            page.get_by_test_id("composer-mode-ooc").click()
            assert composer.input_value() == ""
            composer.fill("场外临时草稿")
            page.get_by_test_id("composer-mode-ic").click()
            assert composer.input_value() == "未发送的场内草稿，轮询不可清空"

            # 7. Seamless 3-way Top-Bar Switcher (V2 <-> V3 <-> Classic) preserving room hash & localStorage
            assert page.locator(".topbar").get_by_test_id("ui-switcher").is_visible()
            assert page.get_by_test_id("ui-switch-v2").get_attribute("aria-current") == "page"
            for width in (320, 820, 1440):
                page.set_viewport_size({"width": width, "height": 900})
                assert page.evaluate("() => document.documentElement.scrollWidth <= window.innerWidth"), f"V2 room overflow at {width}px"

            # V2 -> V3
            page.get_by_test_id("ui-switch-v3").click()
            page.wait_for_function("() => window.location.pathname === '/v3/'", timeout=10000)
            page.get_by_test_id("main-timeline").wait_for(timeout=10000)
            assert page.evaluate("() => window.location.hash") == coc_room_hash
            assert page.evaluate("() => window.localStorage.getItem('loreport_ui_version')") == "v3"
            assert page.get_by_test_id("ui-switch-v3").get_attribute("aria-current") == "page"
            assert "阿卡姆雾夜" in (page.locator("#desk").text_content() or "")

            # V3 -> Classic
            page.get_by_test_id("ui-switch-classic").click()
            page.wait_for_function("() => window.location.pathname === '/'", timeout=10000)
            page.locator("[data-room-name]").wait_for(timeout=10000)
            assert page.evaluate("() => window.location.hash") == coc_room_hash
            assert page.evaluate("() => window.localStorage.getItem('loreport_ui_version')") == "classic"
            assert page.get_by_test_id("ui-switch-classic").get_attribute("aria-current") == "page"
            assert (page.locator("[data-room-name]").text_content() or "").strip() == "阿卡姆雾夜"

            # Classic -> V2
            page.get_by_test_id("ui-switch-v2").click()
            page.wait_for_function("() => window.location.pathname === '/v2/'", timeout=10000)
            page.get_by_test_id("room-shell").wait_for(timeout=10000)
            assert page.evaluate("() => window.location.hash") == coc_room_hash
            assert page.evaluate("() => window.localStorage.getItem('loreport_ui_version')") == "v2"
            assert page.get_by_test_id("ui-switch-v2").get_attribute("aria-current") == "page"

            # Verify ?ui=v3 on /v2/ redirects to /v3/#room/<rid>
            page.goto(f"{base_url}/v2/?ui=v3{coc_room_hash}", wait_until="domcontentloaded")
            page.wait_for_function("() => window.location.pathname === '/v3/'", timeout=10000)
            page.get_by_test_id("main-timeline").wait_for(timeout=10000)
            assert page.evaluate("() => window.location.hash") == coc_room_hash
            assert page.evaluate("() => window.localStorage.getItem('loreport_ui_version')") == "v3"

            # Verify ?ui=v2 on /v3/ redirects back to /v2/#room/<rid>
            page.goto(f"{base_url}/v3/?ui=v2{coc_room_hash}", wait_until="domcontentloaded")
            page.wait_for_function("() => window.location.pathname === '/v2/'", timeout=10000)
            page.get_by_test_id("room-shell").wait_for(timeout=10000)
            assert page.evaluate("() => window.localStorage.getItem('loreport_ui_version')") == "v2"
            assert page.evaluate("() => window.location.hash") == coc_room_hash

            # Verify ?ui=classic on /v2/ redirects back to /#room/<rid>
            page.goto(f"{base_url}/v2/?ui=classic{coc_room_hash}", wait_until="domcontentloaded")
            page.wait_for_function("() => window.location.pathname === '/'", timeout=10000)
            page.locator("[data-room-name]").wait_for(timeout=10000)
            assert page.evaluate("() => window.location.hash") == coc_room_hash
            assert page.evaluate("() => window.localStorage.getItem('loreport_ui_version')") == "classic"

            ctx_kp.close()
            ctx_pl.close()
        finally:
            browser.close()

    assert not console_errors, f"Console errors encountered: {console_errors}"
    assert not page_errors, f"Uncaught page errors encountered: {page_errors}"
    assert not failed_requests, f"Failed V2 asset requests: {failed_requests}"


def main() -> int:
    port = find_free_port()
    base_url = f"http://127.0.0.1:{port}"
    with tempfile.TemporaryDirectory(prefix="loreport-v2-test-") as tmpdir:
        db_path = Path(tmpdir) / "v2_acceptance.db"
        proc = subprocess.Popen(
            [sys.executable, str(ROOT / "server.py"), "--host", "127.0.0.1", "--port", str(port), "--db", str(db_path)],
            cwd=str(ROOT),
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        try:
            wait_for_server(base_url)
            run_acceptance(base_url)
            print("V2 BROWSER ACCEPTANCE PASSED")
            return 0
        finally:
            proc.terminate()
            try:
                proc.communicate(timeout=5)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.communicate()


if __name__ == "__main__":
    raise SystemExit(main())
