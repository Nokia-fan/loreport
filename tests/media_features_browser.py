"""Comprehensive Playwright E2E acceptance for Issue #15:
Chat image attachments & Lightbox, Player/AI/NPC avatars & KP portrayal snapshots,
and per-campaign desktop backgrounds across Classic (/), V2 (/v2/), and V3 (/v3/).
"""

from __future__ import annotations

import argparse
import base64
import io
import json
import sys
from pathlib import Path
from uuid import uuid4

from PIL import Image, ImageDraw
from playwright.sync_api import expect, sync_playwright

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
TESTS_DIR = Path(__file__).resolve().parent
if str(TESTS_DIR) not in sys.path:
    sys.path.insert(0, str(TESTS_DIR))

from browser_acceptance import local_server  # noqa: E402
from v2_browser_acceptance import launch_browser  # noqa: E402


# ---------------------------------------------------------------------------
# Synthetic PNG / scene generators (Pillow) for crisp, visually clear assets
# ---------------------------------------------------------------------------


def make_avatar_png(bg_rgb: tuple[int, int, int], accent_rgb: tuple[int, int, int], shape: str = "circle") -> bytes:
    img = Image.new("RGBA", (160, 160), (*bg_rgb, 255))
    draw = ImageDraw.Draw(img)
    # Soft framed portrait motif so avatars are visually unmistakable
    draw.ellipse((14, 14, 146, 146), outline=(255, 255, 255, 190), width=4)
    if shape == "circle":
        draw.ellipse((46, 36, 114, 104), fill=(*accent_rgb, 255))
        draw.pieslice((30, 96, 130, 162), 180, 360, fill=(*accent_rgb, 230))
    elif shape == "diamond":
        draw.polygon([(80, 26), (132, 80), (80, 134), (28, 80)], fill=(*accent_rgb, 255))
        draw.ellipse((62, 62, 98, 98), fill=(255, 250, 240, 240))
    elif shape == "star":
        draw.rectangle((42, 42, 118, 118), fill=(*accent_rgb, 255), outline=(255, 255, 255, 220), width=4)
        draw.polygon([(80, 24), (104, 126), (56, 126)], fill=(255, 244, 214, 240))
    else:
        draw.rounded_rectangle((36, 36, 124, 124), radius=22, fill=(*accent_rgb, 255))
        draw.line([(48, 80), (112, 80)], fill=(255, 255, 255, 235), width=8)
        draw.line([(80, 48), (80, 112)], fill=(255, 255, 255, 235), width=8)
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


def make_clue_png(
    bg_rgb: tuple[int, int, int],
    fg_rgb: tuple[int, int, int],
    accent_rgb: tuple[int, int, int],
    motif: str = "lantern",
    size: tuple[int, int] = (420, 280),
) -> bytes:
    w, h = size
    img = Image.new("RGB", (w, h), bg_rgb)
    draw = ImageDraw.Draw(img)
    # Border & atmospheric panels
    draw.rectangle((10, 10, w - 11, h - 11), outline=accent_rgb, width=4)
    draw.rectangle((22, 22, w - 23, h - 23), outline=fg_rgb, width=2)
    if motif == "lantern":
        draw.ellipse((w // 2 - 58, 48, w // 2 + 58, 164), fill=accent_rgb, outline=fg_rgb, width=4)
        draw.polygon([(w // 2, 164), (w // 2 - 44, 234), (w // 2 + 44, 234)], fill=fg_rgb)
        for dx in (-110, 110):
            draw.ellipse((w // 2 + dx - 22, 110, w // 2 + dx + 22, 154), fill=fg_rgb)
    elif motif == "compass":
        cx, cy = w // 2, h // 2
        draw.ellipse((cx - 86, cy - 86, cx + 86, cy + 86), outline=accent_rgb, width=6)
        draw.polygon([(cx, cy - 76), (cx + 18, cy), (cx, cy + 76), (cx - 18, cy)], fill=fg_rgb)
        draw.polygon([(cx - 76, cy), (cx, cy - 18), (cx + 76, cy), (cx, cy + 18)], fill=accent_rgb)
    else:
        for i in range(4):
            x0 = 44 + i * 86
            draw.rounded_rectangle((x0, 58, x0 + 62, 220), radius=12, fill=fg_rgb if i % 2 == 0 else accent_rgb)
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


def make_backdrop_png(top_rgb: tuple[int, int, int], bot_rgb: tuple[int, int, int], glow_rgb: tuple[int, int, int]) -> bytes:
    w, h = 960, 540
    img = Image.new("RGB", (w, h), top_rgb)
    draw = ImageDraw.Draw(img)
    for y in range(h):
        t = y / max(1, h - 1)
        c = tuple(int(top_rgb[i] * (1 - t) + bot_rgb[i] * t) for i in range(3))
        draw.line([(0, y), (w, y)], fill=c)
    # Subtle painterly architectural arches & lantern glow
    draw.ellipse((640, 40, 880, 280), fill=glow_rgb)
    draw.polygon([(0, 420), (220, 310), (460, 400), (740, 290), (960, 390), (960, 540), (0, 540)], fill=bot_rgb)
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def api_post(page, url: str, body: dict, headers: dict | None = None):
    hdrs = {"Content-Type": "application/json", **(headers or {})}
    return page.request.post(url, data=json.dumps(body), headers=hdrs)


def register_classic(page, base: str, name: str, password: str = "MediaPass123!"):
    page.goto(base, wait_until="networkidle")
    page.get_by_role("tab", name="注册").click()
    page.get_by_label("名字").fill(name)
    page.get_by_label("密码").fill(password)
    page.get_by_role("button", name="创建账号").click()
    expect(page.get_by_role("heading", name="我的房间")).to_be_visible(timeout=10000)


def make_paired_lobby_ai(owner_page, base: str, name: str, room_id: str, role: str = "pl") -> tuple[str, str, str]:
    """Create a lobby AI account, move it into room_id, pair it and enter as bridge peer."""
    agent = api_post(owner_page, f"{base}api/agents", {"name": name, "requestId": f"ag-{uuid4().hex}"}).json()
    agent_id = agent["id"]
    mv = api_post(owner_page, f"{base}api/agents/{agent_id}/room", {"room": room_id, "role": role})
    assert mv.ok, f"move agent failed: {mv.status} {mv.text()}"
    pair_code = api_post(
        owner_page, f"{base}api/agents/{agent_id}/pair", {"requestId": f"pair-{uuid4().hex}"}
    ).json()["code"]
    # Pair via bridge endpoint
    token = api_post(owner_page, f"{base}api/bridge/agent-pair", {"code": pair_code}).json()["token"]
    target = owner_page.request.get(
        f"{base}api/bridge/agent-target", headers={"Authorization": f"Bearer {token}"}
    ).json()
    entered = api_post(
        owner_page,
        f"{base}api/bridge/agent-enter",
        {
            "room": target["target"]["room"],
            "seat": target["target"]["seat"],
            "generation": target["generation"],
            "manifest": {
                k: target["target"][k] for k in ("room", "seat", "owner", "persona")
            },
        },
        headers={"Authorization": f"Bearer {token}"},
    ).json()
    return agent_id, entered["seat"], entered["lease"]


def dispatch_paste_image(page, textarea_selector: str, filename: str, png_bytes: bytes):
    b64 = base64.b64encode(png_bytes).decode("ascii")
    page.evaluate(
        """({ sel, name, b64 }) => {
          const el = document.querySelector(sel);
          if (!el) throw new Error("Missing paste target: " + sel);
          const bin = atob(b64);
          const arr = new Uint8Array(bin.length);
          for (let i = 0; i < bin.length; i++) arr[i] = bin.charCodeAt(i);
          const file = new File([arr], name, { type: "image/png" });
          const dt = new DataTransfer();
          dt.items.add(file);
          const ev = new ClipboardEvent("paste", { bubbles: true, cancelable: true, clipboardData: dt });
          el.dispatchEvent(ev);
        }""",
        {"sel": textarea_selector, "name": filename, "b64": b64},
    )


def dispatch_drop_image(page, drop_selector: str, filename: str, png_bytes: bytes):
    b64 = base64.b64encode(png_bytes).decode("ascii")
    page.evaluate(
        """({ sel, name, b64 }) => {
          const el = document.querySelector(sel);
          if (!el) throw new Error("Missing drop target: " + sel);
          const bin = atob(b64);
          const arr = new Uint8Array(bin.length);
          for (let i = 0; i < bin.length; i++) arr[i] = bin.charCodeAt(i);
          const file = new File([arr], name, { type: "image/png" });
          const dt = new DataTransfer();
          dt.items.add(file);
          const ev = new DragEvent("drop", { bubbles: true, cancelable: true, dataTransfer: dt });
          el.dispatchEvent(ev);
        }""",
        {"sel": drop_selector, "name": filename, "b64": b64},
    )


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
            page.evaluate("() => new Promise(r => requestAnimationFrame(() => requestAnimationFrame(r)))")
            info = page.evaluate(
                "() => ({ sw: document.documentElement.scrollWidth, iw: window.innerWidth })"
            )
            if info["sw"] > info["iw"] + 1:
                fail(f"{label}: horizontal overflow at {width}px (scrollWidth={info['sw']} > innerWidth={info['iw']})")
            if dialog_selector:
                dlg = page.evaluate(
                    """(sel) => {
                      const d = document.querySelector(sel);
                      if (!d || !d.open) return null;
                      const rect = d.getBoundingClientRect();
                      return {
                        left: rect.left,
                        right: rect.right,
                        iw: window.innerWidth,
                        sw: d.scrollWidth,
                        cw: d.clientWidth,
                      };
                    }""",
                    dialog_selector,
                )
                if dlg is None:
                    fail(f"{label}: expected open dialog {dialog_selector} at {width}px")
                else:
                    if dlg["left"] < -2 or dlg["right"] > dlg["iw"] + 2:
                        fail(f"{label}: dialog clips outside viewport at {width}px: {dlg}")
                    if dlg["sw"] > dlg["cw"] + 2:
                        fail(f"{label}: dialog internal horizontal overflow at {width}px: {dlg}")
    finally:
        page.set_viewport_size(original)
        page.evaluate("() => new Promise(r => requestAnimationFrame(() => requestAnimationFrame(r)))")


def assert_pane_opaque_no_backdrop(page, pane_selector: str, label: str, failures: list[str]):
    res = page.evaluate(
        """(sel) => {
          const el = document.querySelector(sel);
          if (!el) return { found: false };
          const hasLayer = Boolean(el.querySelector('.lp-backdrop-layer'));
          const bg = getComputedStyle(el).backgroundColor;
          // Parse rgb/rgba
          const m = bg.match(/rgba?\\(\\s*(\\d+)\\s*,\\s*(\\d+)\\s*,\\s*(\\d+)(?:\\s*,\\s*([\\d.]+))?\\s*\\)/);
          const alpha = m ? (m[4] === undefined ? 1 : parseFloat(m[4])) : 0;
          return { found: true, hasLayer, bg, alpha };
        }""",
        pane_selector,
    )
    if not res.get("found"):
        failures.append(f"{label}: pane selector not found: {pane_selector}")
        return
    if res["hasLayer"]:
        failures.append(f"{label}: unexpected .lp-backdrop-layer leaked inside {pane_selector}")
    if res["alpha"] < 0.99:
        failures.append(f"{label}: pane {pane_selector} is not opaque (bg={res['bg']})")


def run_acceptance(base: str, screenshot_dir: Path | None = None) -> list[tuple[str, str]]:
    if screenshot_dir:
        screenshot_dir.mkdir(parents=True, exist_ok=True)
    saved_shots: list[tuple[str, str]] = []

    def snap(page, filename: str, caption: str):
        if not screenshot_dir:
            return
        page.set_viewport_size({"width": 1440, "height": 900})
        page.evaluate("() => new Promise(r => requestAnimationFrame(() => requestAnimationFrame(r)))")
        out = screenshot_dir / filename
        page.screenshot(path=str(out), full_page=False)
        saved_shots.append((str(out.resolve()), caption))

    # Build rich distinct synthetic PNG assets
    alice_av1 = make_avatar_png((34, 72, 92), (234, 178, 96), "circle")
    alice_av2 = make_avatar_png((45, 90, 74), (235, 198, 120), "circle")
    ai1_av = make_avatar_png((28, 66, 118), (112, 210, 245), "star")
    ai2_av = make_avatar_png((92, 40, 112), (242, 148, 218), "diamond")
    npc_a_av1 = make_avatar_png((118, 68, 34), (240, 198, 122), "square")
    npc_a_av2 = make_avatar_png((32, 96, 86), (176, 244, 214), "diamond")
    npc_b_av = make_avatar_png((78, 26, 52), (234, 126, 152), "star")

    clue_img_1 = make_clue_png((28, 38, 52), (234, 186, 98), (94, 174, 162), "lantern")
    clue_img_2 = make_clue_png((48, 34, 46), (226, 138, 112), (238, 206, 134), "compass")
    clue_img_3 = make_clue_png((30, 52, 48), (218, 178, 108), (124, 186, 216), "bars")

    bg_shared_a = make_backdrop_png((24, 34, 54), (16, 22, 34), (192, 138, 72))
    bg_personal_a = make_backdrop_png((42, 30, 52), (20, 18, 30), (146, 108, 196))
    bg_personal_b = make_backdrop_png((28, 54, 46), (16, 30, 26), (168, 196, 124))
    bg_v3_paper = make_backdrop_png((220, 226, 212), (178, 192, 176), (238, 216, 170))

    svg_disguised = b'<svg xmlns="http://www.w3.org/2000/svg"><script>alert(1)</script></svg>'
    oversize_png = b"\x89PNG\r\n\x1a\n" + (b"\x00" * (5 * 1024 * 1024 + 1024))

    console_errors: list[str] = []
    page_errors: list[str] = []
    unexpected_http: list[str] = []
    layout_failures: list[str] = []
    ignore_error_console = False
    allow_error_substrings: set[str] = set()

    with sync_playwright() as p:
        browser = launch_browser(p)
        try:
            ctx_alice = browser.new_context(viewport={"width": 1440, "height": 900})
            ctx_bob = browser.new_context(viewport={"width": 1440, "height": 900})
            ctx_charlie = browser.new_context(viewport={"width": 1440, "height": 900})
            ctx_outsider = browser.new_context(viewport={"width": 1440, "height": 900})

            alice = ctx_alice.new_page()
            bob = ctx_bob.new_page()
            charlie = ctx_charlie.new_page()
            outsider = ctx_outsider.new_page()

            def attach(pg, label: str):
                pg.on(
                    "console",
                    lambda msg: console_errors.append(f"[{label}] {msg.text}")
                    if msg.type == "error" and not ignore_error_console
                    else None,
                )
                pg.on("pageerror", lambda err: page_errors.append(f"[{label}] {err}"))
                pg.on(
                    "response",
                    lambda res: unexpected_http.append(f"[{label}] {res.status} {res.url}")
                    if res.status >= 400
                    and not any(sub in res.url for sub in allow_error_substrings)
                    else None,
                )

            attach(alice, "alice")
            attach(bob, "bob")
            attach(charlie, "charlie")
            attach(outsider, "outsider")

            # =================================================================
            # 1. REGISTER USERS & PLAYER AVATAR UPLOAD / CHANGE / RESET (Classic/V2/V3)
            # =================================================================
            register_classic(alice, base, "kp_alice")
            register_classic(bob, base, "pl_bob")
            register_classic(charlie, base, "pl_charlie")
            register_classic(outsider, base, "outsider_eve")

            # Classic lobby: upload player avatar #1
            alice.get_by_test_id("lobby-edit-avatar").click()
            av_dlg = alice.get_by_test_id("avatar-dialog")
            expect(av_dlg).to_be_visible()
            assert_no_overflow(alice, "Classic avatar dialog", dialog_selector='dialog[data-testid="avatar-dialog"]', failures=layout_failures)
            av_dlg.get_by_test_id("avatar-file-input").set_input_files(
                {"name": "alice1.png", "mimeType": "image/png", "buffer": alice_av1}
            )
            av_dlg.get_by_test_id("avatar-save-btn").click()
            expect(av_dlg).to_be_hidden(timeout=10000)

            # Reload Classic lobby -> avatar persists and renders
            alice.reload(wait_until="networkidle")
            av1_src = alice.get_by_test_id("lobby-my-avatar-node").locator("img").get_attribute("src")
            assert av1_src and av1_src.startswith("/api/avatars/"), f"Unexpected Classic avatar src: {av1_src}"
            assert alice.get_by_test_id("lobby-my-avatar-node").locator("img").evaluate("img => img.complete && img.naturalWidth > 0")
            assert_no_overflow(alice, "Classic lobby with avatar", failures=layout_failures)

            # V2 lobby: verify same avatar, then replace with avatar #2
            alice.goto(f"{base}v2/", wait_until="networkidle")
            expect(alice.get_by_test_id("lobby-user-avatar").locator("img")).to_have_attribute("src", av1_src, timeout=10000)
            assert_no_overflow(alice, "V2 lobby with avatar", failures=layout_failures)
            alice.get_by_test_id("user-avatar-chip").click()
            av_dlg = alice.get_by_test_id("avatar-dialog")
            expect(av_dlg).to_be_visible()
            av_dlg.get_by_test_id("avatar-file-input").set_input_files(
                {"name": "alice2.png", "mimeType": "image/png", "buffer": alice_av2}
            )
            av_dlg.get_by_test_id("avatar-save-btn").click()
            expect(av_dlg).to_be_hidden(timeout=10000)
            av2_src = alice.get_by_test_id("lobby-user-avatar").locator("img").get_attribute("src")
            assert av2_src and av2_src != av1_src

            # V3 lobby: verify avatar #2, test reset to default (no confirm dialog!), then re-upload avatar #2
            alice.goto(f"{base}v3/", wait_until="networkidle")
            expect(alice.get_by_test_id("v3-user-avatar").locator("img")).to_have_attribute("src", av2_src, timeout=10000)
            assert_no_overflow(alice, "V3 lobby with avatar", failures=layout_failures)
            alice.get_by_test_id("v3-user-avatar").click()
            expect(alice.get_by_test_id("v3-profile-avatar").locator("img")).to_have_attribute("src", av2_src, timeout=10000)
            alice.get_by_test_id("v3-profile-avatar-reset").click()
            expect(alice.get_by_test_id("v3-profile-avatar").locator("img")).to_have_count(0, timeout=10000)
            # Re-upload alice_av2 so Alice has a real avatar across all room checks & screenshots
            alice.get_by_test_id("v3-profile-avatar-edit").click()
            av_dlg = alice.get_by_test_id("avatar-dialog")
            expect(av_dlg).to_be_visible()
            av_dlg.get_by_test_id("avatar-file-input").set_input_files(
                {"name": "alice2.png", "mimeType": "image/png", "buffer": alice_av2}
            )
            av_dlg.get_by_test_id("avatar-save-btn").click()
            expect(av_dlg).to_be_hidden(timeout=10000)
            alice_avatar_url = alice.request.get(f"{base}api/me").json()["user"]["avatar"]
            assert alice_avatar_url and alice_avatar_url.startswith("/api/avatars/")

            # =================================================================
            # 2. CREATE CAMPAIGNS A/B/C & TWO LOBBY AIs WITH DISTINCT AVATARS
            # =================================================================
            rid_a = api_post(alice, f"{base}api/rooms", {"name": "雾港档案·A团", "ruleset": "coc"}).json()["id"]
            rid_b = api_post(alice, f"{base}api/rooms", {"name": "深渊灯塔·B团", "ruleset": "coc"}).json()["id"]
            rid_c = api_post(outsider, f"{base}api/rooms", {"name": "局外战役·C团", "ruleset": "coc"}).json()["id"]
            assert rid_c not in (rid_a, rid_b)
            invite_a = alice.request.get(f"{base}api/rooms/{rid_a}").json()["invite"]
            invite_b = alice.request.get(f"{base}api/rooms/{rid_b}").json()["invite"]
            assert api_post(bob, f"{base}api/join", {"invite": invite_a}).ok
            assert api_post(bob, f"{base}api/join", {"invite": invite_b}).ok
            assert api_post(charlie, f"{base}api/join", {"invite": invite_a}).ok

            # Create a tactical map scene in Room A for map/fog/token isolation checks & V3 screenshot
            sc_res = api_post(
                alice,
                f"{base}api/rooms/{rid_a}/action",
                {
                    "id": f"sc-{uuid4().hex}",
                    "op": "scene.create",
                    "data": {
                        "kind": "map",
                        "name": "港口酒馆一层",
                        "visibility": "all",
                    },
                },
            )
            assert sc_res.ok, sc_res.text()

            # Mount 2 lobby AI accounts owned by Alice into Room A
            ai1_id, ai1_seat, ai1_lease = make_paired_lobby_ai(alice, base, "星尘AI", rid_a)
            ai2_id, ai2_seat, ai2_lease = make_paired_lobby_ai(alice, base, "夜岚AI", rid_a)

            # Set distinct avatars on both AIs via Classic /#agents UI
            alice.goto(f"{base}#agents", wait_until="networkidle")
            agent_rows = alice.locator(".lobby-agent-row")
            expect(agent_rows).to_have_count(2, timeout=10000)

            for ag_name, ag_buf in [("星尘AI", ai1_av), ("夜岚AI", ai2_av)]:
                row = agent_rows.filter(has_text=ag_name)
                row.get_by_test_id("agent-avatar-edit").click()
                dlg = alice.get_by_test_id("avatar-dialog")
                expect(dlg).to_be_visible()
                dlg.get_by_test_id("avatar-file-input").set_input_files(
                    {"name": f"{ag_name}.png", "mimeType": "image/png", "buffer": ag_buf}
                )
                dlg.get_by_test_id("avatar-save-btn").click()
                expect(dlg).to_be_hidden(timeout=10000)

            agents_after = {a["id"]: a for a in alice.request.get(f"{base}api/agents").json()["agents"]}
            ai1_av_url = agents_after[ai1_id]["avatar"]
            ai2_av_url = agents_after[ai2_id]["avatar"]
            assert ai1_av_url and ai2_av_url and ai1_av_url != ai2_av_url

            # Non-owner Bob CANNOT modify Alice's AI avatar or Alice's seat avatar
            snap_a0 = alice.request.get(f"{base}api/rooms/{rid_a}").json()
            alice_seat_a = snap_a0["me"]["id"]
            bob_seat_a = next(s["id"] for s in snap_a0["seats"] if s["name"] == "pl_bob")
            allow_error_substrings.update([f"/api/agents/{ai1_id}/avatar", f"/seats/{alice_seat_a}/avatar"])
            r_forb_ai = bob.request.post(
                f"{base}api/agents/{ai1_id}/avatar",
                data=ai2_av,
                headers={"Content-Type": "image/png"},
            )
            assert r_forb_ai.status in (403, 404), f"Non-owner modified AI avatar: {r_forb_ai.status}"
            r_forb_seat = bob.request.post(
                f"{base}api/rooms/{rid_a}/seats/{alice_seat_a}/avatar",
                data=ai2_av,
                headers={"Content-Type": "image/png"},
            )
            assert r_forb_seat.status in (400, 403, 404), f"Non-owner modified Alice seat avatar: {r_forb_seat.status}"

            # Mention both AIs and have each reply via bridge.reply so their chat avatars are verified too
            for ai_seat_id, ai_lease, ai_prompt, ai_text in [
                (ai1_seat, ai1_lease, "请星尘AI汇报观测情况。", "星尘AI已就位观测港口感应器。"),
                (ai2_seat, ai2_lease, "请夜岚AI核对潮汐日志。", "夜岚AI正在交叉比对潮汐日志。"),
            ]:
                m_res = api_post(
                    alice,
                    f"{base}api/rooms/{rid_a}/action",
                    {"id": f"wake-{uuid4().hex}", "op": "chat.send", "data": {"channel": "ic", "text": ai_prompt, "mentions": [ai_seat_id]}},
                )
                assert m_res.ok, m_res.text()
                st = alice.request.get(
                    f"{base}api/bridge/state", headers={"Authorization": f"Bearer {ai_lease}"}
                ).json()
                assert st["jobs"], f"Expected wake job for {ai_seat_id}: {st}"
                br = api_post(
                    alice,
                    f"{base}api/bridge/action",
                    {"id": f"br-{uuid4().hex}", "op": "bridge.reply", "data": {"job": st["jobs"][0]["id"], "text": ai_text}},
                    headers={"Authorization": f"Bearer {ai_lease}"},
                )
                assert br.ok, f"AI bridge.reply failed: {br.status} {br.text()}"

            # =================================================================
            # 3. CLASSIC ROOM: CHAT IMAGES (PICK/REMOVE/PASTE/DROP/INVALID/OVERSIZE/
            #    UPLOAD RETRY/SEND RETRY), NPC PORTRAYAL SNAPSHOTS & BACKDROP
            # =================================================================
            alice.goto(f"{base}#room/{rid_a}", wait_until="domcontentloaded")
            expect(alice.get_by_test_id("composer-image-btn")).to_be_visible(timeout=10000)

            # Verify roster AND AI chat messages show distinct AI avatars in Classic
            expect(alice.get_by_test_id(f"member-avatar-{ai1_seat}").locator("img")).to_have_attribute("src", ai1_av_url, timeout=10000)
            expect(alice.get_by_test_id(f"member-avatar-{ai2_seat}").locator("img")).to_have_attribute("src", ai2_av_url, timeout=10000)
            expect(
                alice.locator("[data-messages] article").filter(has_text="星尘AI已就位观测港口感应器。").locator(".room-avatar img")
            ).to_have_attribute("src", ai1_av_url, timeout=10000)
            expect(
                alice.locator("[data-messages] article").filter(has_text="夜岚AI正在交叉比对潮汐日志。").locator(".room-avatar img")
            ).to_have_attribute("src", ai2_av_url, timeout=10000)

            # Verify file input accepts image/*
            img_input = alice.get_by_test_id("composer-image-input")
            assert "image/*" in (img_input.get_attribute("accept") or "")

            # Invalid disguised SVG and oversize file must be rejected client-side without adding valid items
            img_input.set_input_files({"name": "fake.png", "mimeType": "image/png", "buffer": svg_disguised})
            expect(alice.locator("#notices")).to_contain_text("图片", timeout=5000)
            expect(alice.get_by_test_id("composer-attach-item")).to_have_count(0)

            img_input.set_input_files({"name": "huge.png", "mimeType": "image/png", "buffer": oversize_png})
            expect(alice.locator("#notices")).to_contain_text("上限", timeout=5000)
            expect(alice.get_by_test_id("composer-attach-item")).to_have_count(0)

            # Upload failure & single-item retry test (intercept attachment POST once -> 500)
            upload_fail_once = {"hit": False}

            def intercept_upload_once(route):
                if route.request.method == "POST" and not upload_fail_once["hit"]:
                    upload_fail_once["hit"] = True
                    route.fulfill(status=500, content_type="application/json", body='{"error":"模拟上传中断"}')
                else:
                    route.continue_()

            allow_error_substrings.add(f"/api/rooms/{rid_a}/attachments")
            ignore_error_console = True
            alice.route(f"**/api/rooms/{rid_a}/attachments", intercept_upload_once)
            img_input.set_input_files({"name": "retry_clue.png", "mimeType": "image/png", "buffer": clue_img_1})
            expect(alice.get_by_test_id("composer-attach-retry")).to_be_visible(timeout=10000)
            alice.unroute(f"**/api/rooms/{rid_a}/attachments", intercept_upload_once)
            ignore_error_console = False
            alice.get_by_test_id("composer-attach-retry").click()
            expect(alice.get_by_test_id("composer-attach-retry")).to_have_count(0, timeout=10000)
            expect(alice.get_by_test_id("composer-attach-item")).to_have_count(1)

            # Add 2nd file via picker, remove 1st item, then paste 2nd image via ClipboardEvent -> 2 items total
            img_input.set_input_files({"name": "clue_pick2.png", "mimeType": "image/png", "buffer": clue_img_2})
            expect(alice.get_by_test_id("composer-attach-item")).to_have_count(2, timeout=10000)
            alice.get_by_test_id("composer-attach-remove").first.click()
            expect(alice.get_by_test_id("composer-attach-item")).to_have_count(1)
            dispatch_paste_image(alice, '[data-form="chat"] textarea', "pasted_clue.png", clue_img_1)
            expect(alice.get_by_test_id("composer-attach-item")).to_have_count(2, timeout=10000)
            # Check responsive layout while preview strip is visible
            assert_no_overflow(alice, "Classic room with attachment preview", failures=layout_failures)

            # Pure-image send (empty text) -> verify strict multi-image order [clue_pick2, pasted_clue]
            alice.locator('[data-form="chat"] button[type="submit"]').click()
            expect(alice.get_by_test_id("composer-attach-item")).to_have_count(0, timeout=10000)
            pure_att_imgs = alice.locator("[data-messages] [data-testid='msg-attachments']").last.locator("img")
            expect(pure_att_imgs).to_have_count(2, timeout=10000)
            snap_pure = alice.request.get(f"{base}api/rooms/{rid_a}").json()
            pure_ev = next(
                e for e in reversed(snap_pure["events"])
                if e.get("channel") == "ic" and not e.get("text") and len(e.get("attachments") or []) == 2
            )
            pure_atts = pure_ev["attachments"]
            assert [a["ord"] for a in pure_atts] == [0, 1], f"Unexpected attachment ord: {pure_atts}"
            assert [a["name"] for a in pure_atts] == ["clue_pick2.png", "pasted_clue.png"], (
                f"Attachment order mismatch: {[a['name'] for a in pure_atts]}"
            )
            rendered_pure_srcs = pure_att_imgs.evaluate_all("imgs => imgs.map(i => i.getAttribute('src'))")
            assert rendered_pure_srcs == [pure_atts[0]["thumbUrl"], pure_atts[1]["thumbUrl"]], (
                f"Rendered order mismatch: {rendered_pure_srcs} vs {[a['thumbUrl'] for a in pure_atts]}"
            )

            # Drag-and-drop image + text + simulated send failure -> edit text -> retry sends edited text!
            dispatch_drop_image(alice, '[data-form="chat"]', "dropped_clue.png", clue_img_3)
            expect(alice.get_by_test_id("composer-attach-item")).to_have_count(1, timeout=10000)
            retry_text_initial = "初版线索草稿（待改稿）"
            retry_text = "码头木箱中发现的铜灯与罗盘线索"
            alice.locator('[data-form="chat"] textarea').fill(retry_text_initial)

            send_fail_once = {"hit": False}

            def intercept_send_once(route):
                if route.request.method == "POST" and not send_fail_once["hit"]:
                    body = route.request.post_data or ""
                    if '"chat.send"' in body:
                        send_fail_once["hit"] = True
                        route.fulfill(status=500, content_type="application/json", body='{"error":"模拟发送失败"}')
                        return
                route.continue_()

            allow_error_substrings.add(f"/api/rooms/{rid_a}/action")
            ignore_error_console = True
            alice.route(f"**/api/rooms/{rid_a}/action", intercept_send_once)
            alice.locator('[data-form="chat"] button[type="submit"]').click()
            expect(alice.locator("#notices")).to_contain_text("模拟发送失败", timeout=10000)
            # Draft text and attachment MUST remain intact!
            expect(alice.locator('[data-form="chat"] textarea')).to_have_value(retry_text_initial)
            expect(alice.get_by_test_id("composer-attach-item")).to_have_count(1)
            alice.unroute(f"**/api/rooms/{rid_a}/action", intercept_send_once)
            ignore_error_console = False

            # Edit text after failure and retry -> succeeds with NEW text & preserved attachment, 0 copies of old text!
            alice.locator('[data-form="chat"] textarea').fill(retry_text)
            alice.locator('[data-form="chat"] button[type="submit"]').click()
            expect(alice.locator('[data-form="chat"] textarea')).to_have_value("", timeout=10000)
            retry_article = alice.locator("[data-messages] article").filter(has_text=retry_text)
            expect(retry_article).to_have_count(1, timeout=10000)
            expect(retry_article.locator("[data-testid='msg-attachment-item']")).to_have_count(1, timeout=10000)
            expect(alice.locator("[data-messages] article").filter(has_text=retry_text_initial)).to_have_count(0)

            # Reload Classic -> thumbnails still render & Lightbox prev/next navigation switches src/index!
            alice.reload(wait_until="domcontentloaded")
            pure_msg_items = alice.locator("[data-messages] [data-testid='msg-attachments']").first.locator("[data-testid='msg-attachment-item']")
            expect(pure_msg_items).to_have_count(2, timeout=10000)
            pure_msg_items.first.click()
            lb = alice.get_by_test_id("image-lightbox")
            expect(lb).to_be_visible(timeout=10000)
            expect(lb.locator("img")).to_have_attribute("src", pure_atts[0]["url"], timeout=10000)
            assert lb.locator("img").evaluate("img => img.complete && img.naturalWidth > 0")
            expect(lb).to_contain_text("1 / 2")
            lb.get_by_test_id("lightbox-next").click()
            expect(lb.locator("img")).to_have_attribute("src", pure_atts[1]["url"], timeout=10000)
            assert lb.locator("img").evaluate("img => img.complete && img.naturalWidth > 0")
            expect(lb).to_contain_text("2 / 2")
            lb.get_by_test_id("lightbox-prev").click()
            expect(lb.locator("img")).to_have_attribute("src", pure_atts[0]["url"], timeout=10000)
            expect(lb).to_contain_text("1 / 2")
            lb.get_by_test_id("lightbox-close").click()
            expect(lb).to_be_hidden()

            # ---- NPC portrayal sequence: Self -> NPC A -> NPC B -> Self, then change NPC A avatar ----
            alice.get_by_test_id("composer-portrayal-manage").click()
            npc_dlg = alice.get_by_test_id("npc-manager-dialog")
            expect(npc_dlg).to_be_visible(timeout=10000)
            for npc_name, npc_buf in [("老酒保", npc_a_av1), ("黑衣女巫", npc_b_av)]:
                npc_dlg.get_by_test_id("npc-create-name").fill(npc_name)
                npc_dlg.get_by_test_id("npc-create-submit").click()
                row = npc_dlg.locator(".lp-npc-row").filter(has_text=npc_name)
                expect(row).to_be_visible(timeout=10000)
                row.get_by_test_id("npc-edit-avatar").click()
                sub_av = alice.get_by_test_id("avatar-dialog")
                expect(sub_av).to_be_visible()
                sub_av.get_by_test_id("avatar-file-input").set_input_files(
                    {"name": f"{npc_name}.png", "mimeType": "image/png", "buffer": npc_buf}
                )
                sub_av.get_by_test_id("avatar-save-btn").click()
                expect(sub_av).to_be_hidden(timeout=10000)
            npc_dlg.locator(".lp-dialog-x").click()
            expect(npc_dlg).to_be_hidden()

            snap_npcs = alice.request.get(f"{base}api/rooms/{rid_a}").json()
            npc_a_info = next(n for n in snap_npcs["npcIdentities"] if n["name"] == "老酒保")
            npc_b_info = next(n for n in snap_npcs["npcIdentities"] if n["name"] == "黑衣女巫")
            npc_a_av1_url = npc_a_info["avatar"]
            npc_b_av_url = npc_b_info["avatar"]
            assert npc_a_av1_url and npc_b_av_url and npc_a_av1_url != npc_b_av_url

            def send_classic(text: str):
                alice.locator('[data-form="chat"] textarea').fill(text)
                alice.locator('[data-form="chat"] button[type="submit"]').click()
                expect(alice.locator("[data-messages]").get_by_text(text, exact=True)).to_be_visible(timeout=10000)

            msg1 = "【身份1】主持本人宣布雾夜调查开始。"
            msg2 = "【身份2】老酒保压低帽檐递来一把黄铜钥匙。"
            msg3 = "【身份3】黑衣女巫指着钟楼方向轻声警告。"
            msg4 = "【身份4】主持切回本人请各位进行侦查检定。"

            # 1. Self
            send_classic(msg1)
            # 2. NPC A
            portrayal_sel = alice.get_by_test_id("composer-portrayal-select")
            opt_a = portrayal_sel.locator("option", has_text="老酒保").first.get_attribute("value")
            portrayal_sel.select_option(opt_a)
            send_classic(msg2)
            # Verify Classic NPC real avatar has NO diamond clip-path!
            npc_msg_av = alice.locator("[data-messages] article").filter(has_text=msg2).locator(".room-avatar-npc.has-avatar-img")
            expect(npc_msg_av).to_be_visible(timeout=10000)
            clip_path = npc_msg_av.evaluate("el => getComputedStyle(el).clipPath")
            assert clip_path == "none", f"Classic NPC avatar still clipped: {clip_path}"

            # 3. NPC B
            opt_b = portrayal_sel.locator("option", has_text="黑衣女巫").first.get_attribute("value")
            portrayal_sel.select_option(opt_b)
            send_classic(msg3)
            # 4. Reset back to self
            alice.get_by_test_id("composer-portrayal-reset").click()
            send_classic(msg4)

            # Now update NPC A's avatar to v2 and reload!
            up_v2 = alice.request.post(
                f"{base}api/rooms/{rid_a}/npcs/{npc_a_info['id']}/avatar",
                data=npc_a_av2,
                headers={"Content-Type": "image/png"},
            )
            assert up_v2.ok, up_v2.text()
            npc_a_av2_url = up_v2.json()["avatar"]
            assert npc_a_av2_url != npc_a_av1_url

            alice.reload(wait_until="domcontentloaded")
            expect(alice.locator("[data-messages]").get_by_text(msg4, exact=True)).to_be_visible(timeout=10000)

            # Verify ALL 4 historical messages preserved their original identity & avatar snapshots!
            snap_after_npc_upd = alice.request.get(f"{base}api/rooms/{rid_a}").json()
            ev_by_text = {e.get("text"): e for e in snap_after_npc_upd["events"] if e.get("text")}
            assert ev_by_text[msg1]["avatar"] == alice_avatar_url, ev_by_text[msg1]
            assert "kp_alice" in ev_by_text[msg1]["identity"] and ev_by_text[msg1].get("portrayal") != "npc", ev_by_text[msg1]
            assert ev_by_text[msg2]["avatar"] == npc_a_av1_url and ev_by_text[msg2]["avatar"] != npc_a_av2_url, ev_by_text[msg2]
            assert ev_by_text[msg2]["identity"] == "老酒保" and ev_by_text[msg2].get("portrayal") == "npc", ev_by_text[msg2]
            assert ev_by_text[msg3]["avatar"] == npc_b_av_url and ev_by_text[msg3]["identity"] == "黑衣女巫", ev_by_text[msg3]
            assert ev_by_text[msg4]["avatar"] == alice_avatar_url, ev_by_text[msg4]
            assert "kp_alice" in ev_by_text[msg4]["identity"] and ev_by_text[msg4].get("portrayal") != "npc", ev_by_text[msg4]
            assert snap_after_npc_upd["me"]["role"] == "kp", "KP role altered after NPC portrayal!"

            # ---- Classic Regression: overlay backdrop click must NOT trigger room backdrop dialog ----
            alice.locator('button[data-action="settings"]').click()
            overlay = alice.locator('.room-overlay[data-action="backdrop"]')
            expect(overlay).to_be_visible(timeout=10000)
            overlay.click(position={"x": 8, "y": 8})
            expect(overlay).to_have_count(0, timeout=10000)
            expect(alice.get_by_test_id("backdrop-dialog")).to_have_count(0)

            # ---- Classic Room A: KP sets shared desktop background -> check map isolation & screenshot 1 ----
            alice.get_by_test_id("room-backdrop-btn").click()
            bg_dlg = alice.get_by_test_id("backdrop-dialog")
            expect(bg_dlg).to_be_visible(timeout=10000)
            assert_no_overflow(alice, "Classic backdrop dialog", dialog_selector='dialog[data-testid="backdrop-dialog"]', failures=layout_failures)
            bg_dlg.get_by_test_id("backdrop-shared-input").set_input_files(
                {"name": "shared_a.png", "mimeType": "image/png", "buffer": bg_shared_a}
            )
            expect(bg_dlg.get_by_test_id("backdrop-effective-status")).to_contain_text("全团共享", timeout=10000)
            bg_dlg.get_by_role("button", name="完成", exact=True).click()
            expect(bg_dlg).to_be_hidden()

            alice.wait_for_function("() => document.querySelector('.room-main')?.dataset?.hasBackdrop === '1'", timeout=10000)
            # Switch right workspace tab to scenes/map and verify opaque isolation
            alice.locator('.room-tabs button[data-panel="scenes"]').click()
            expect(alice.locator("[data-scenes]")).to_be_visible(timeout=10000)
            assert_pane_opaque_no_backdrop(alice, ".room-workspace", "Classic room workspace/scenes", layout_failures)

            # Capture Screenshot 1 (1440x900): Classic room with chat images, NPC portrayal avatars, and backdrop
            snap(
                alice,
                "classic-room-media-npc-backdrop.png",
                "Classic room showing chat images, NPC avatars, and custom backdrop",
            )

            # ---- Synthetic card:/module: NPCs (no invalid delete btn, upload persists 24-hex ID -> 200),
            #      deleting currently-portrayed NPC reverts to self, and combat hidden unit vs revealed NPC card ----
            card_npc_res = api_post(
                alice,
                f"{base}api/rooms/{rid_a}/action",
                {"id": f"cc-synth-{uuid4().hex}", "op": "game.card_create", "data": {"name": "船长NPC卡", "npc": True, "public": True}},
            )
            assert card_npc_res.ok, card_npc_res.text()
            mod_npc_res = api_post(
                alice,
                f"{base}api/rooms/{rid_a}/action",
                {"id": f"mod-synth-{uuid4().hex}", "op": "module.save", "data": {"name": "模组船医", "kind": "npc", "text": "老练的随船医生"}},
            )
            assert mod_npc_res.ok, mod_npc_res.text()
            mod_npc2_res = api_post(
                alice,
                f"{base}api/rooms/{rid_a}/action",
                {"id": f"mod-synth2-{uuid4().hex}", "op": "module.save", "data": {"name": "模组水手", "kind": "npc", "text": "守夜水手"}},
            )
            assert mod_npc2_res.ok, mod_npc2_res.text()
            mod_npc2_id = mod_npc2_res.json()["id"]

            # Reload so Classic picks up new card & module NPC identities cleanly
            alice.reload(wait_until="domcontentloaded")
            expect(alice.get_by_test_id("composer-portrayal-manage")).to_be_visible(timeout=10000)

            # 1) Open NPC manager: card: and module: rows must NOT have invalid delete btn; uploading persists 24-hex ID (0 404s!)
            alice.get_by_test_id("composer-portrayal-manage").click()
            npc_dlg = alice.get_by_test_id("npc-manager-dialog")
            expect(npc_dlg).to_be_visible(timeout=10000)
            for synth_name, synth_buf in [("船长NPC卡", npc_a_av2), ("模组船医", npc_b_av)]:
                srow = npc_dlg.locator(".lp-npc-row").filter(has_text=synth_name)
                expect(srow).to_be_visible(timeout=10000)
                expect(srow.get_by_test_id("npc-delete-btn")).to_have_count(0)
                srow.get_by_test_id("npc-edit-avatar").click()
                sub_av = alice.get_by_test_id("avatar-dialog")
                expect(sub_av).to_be_visible()
                sub_av.get_by_test_id("avatar-file-input").set_input_files(
                    {"name": f"{synth_name}.png", "mimeType": "image/png", "buffer": synth_buf}
                )
                sub_av.get_by_test_id("avatar-save-btn").click()
                expect(sub_av).to_be_hidden(timeout=10000)
            # Also create temporary persisted NPC "临时线人" to test delete-while-portraying revert
            npc_dlg.get_by_test_id("npc-create-name").fill("临时线人")
            npc_dlg.get_by_test_id("npc-create-submit").click()
            expect(npc_dlg.locator(".lp-npc-row").filter(has_text="临时线人")).to_be_visible(timeout=10000)
            npc_dlg.locator(".lp-dialog-x").click()
            expect(npc_dlg).to_be_hidden()

            snap_synth = alice.request.get(f"{base}api/rooms/{rid_a}").json()
            for synth_name in ("船长NPC卡", "模组船医"):
                entry = next(n for n in snap_synth["npcIdentities"] if n["name"] == synth_name)
                assert entry["source"] == "npc" and len(entry["id"]) == 24 and entry.get("avatar"), entry

            # Also test Classic Library tab module NPC avatar button directly (ensureModuleNpcId path)
            alice.locator('.room-tabs button[data-panel="library"]').click()
            lib_av_btn = alice.get_by_test_id(f"library-npc-avatar-btn-{mod_npc2_id}")
            expect(lib_av_btn).to_be_visible(timeout=10000)
            lib_av_btn.click()
            lib_av_dlg = alice.get_by_test_id("avatar-dialog")
            expect(lib_av_dlg).to_be_visible()
            lib_av_dlg.get_by_test_id("avatar-file-input").set_input_files(
                {"name": "sailor.png", "mimeType": "image/png", "buffer": npc_a_av1}
            )
            lib_av_dlg.get_by_test_id("avatar-save-btn").click()
            expect(lib_av_dlg).to_be_hidden(timeout=10000)

            # 2) Select "临时线人" as active portrayal -> delete it -> composer MUST revert to self!
            p_sel = alice.get_by_test_id("composer-portrayal-select")
            opt_tmp = p_sel.locator("option", has_text="临时线人").first.get_attribute("value")
            p_sel.select_option(opt_tmp)
            expect(alice.get_by_test_id("composer-portrayal-banner")).to_be_visible(timeout=5000)
            alice.get_by_test_id("composer-portrayal-manage").click()
            npc_dlg = alice.get_by_test_id("npc-manager-dialog")
            tmp_row = npc_dlg.locator(".lp-npc-row").filter(has_text="临时线人")
            expect(tmp_row.get_by_test_id("npc-delete-btn")).to_be_visible()
            alice.once("dialog", lambda d: d.accept())
            tmp_row.get_by_test_id("npc-delete-btn").click()
            expect(tmp_row).to_have_count(0, timeout=10000)
            npc_dlg.locator(".lp-dialog-x").click()
            expect(npc_dlg).to_be_hidden()
            expect(p_sel).to_have_value("", timeout=10000)
            expect(alice.get_by_test_id("composer-portrayal-banner")).to_be_hidden()

            # 3) Combat: hidden initiative unit (hidden=True) must NOT trigger proxy;
            #    non-public combat-revealed NPC card avatar returns 200 (not broken!) for PL while hidden stays 404!
            hid_card_id = "npc_hid"
            rev_card_id = "npc_rev"
            assert api_post(
                alice,
                f"{base}api/rooms/{rid_a}/action",
                {"id": f"cc-hid-{uuid4().hex}", "op": "game.card_create", "data": {"id": hid_card_id, "seat": None, "name": "潜行伏兵", "npc": True}},
            ).ok
            assert api_post(
                alice,
                f"{base}api/rooms/{rid_a}/action",
                {"id": f"cc-rev-{uuid4().hex}", "op": "game.card_create", "data": {"id": rev_card_id, "seat": None, "name": "现身打手", "npc": True}},
            ).ok
            hid_card_av = alice.request.post(
                f"{base}api/rooms/{rid_a}/cards/{hid_card_id}/avatar",
                data=npc_b_av,
                headers={"Content-Type": "image/png"},
            ).json()["avatar"]
            rev_card_av = alice.request.post(
                f"{base}api/rooms/{rid_a}/cards/{rev_card_id}/avatar",
                data=npc_a_av2,
                headers={"Content-Type": "image/png"},
            ).json()["avatar"]
            assert hid_card_av and rev_card_av and hid_card_av != rev_card_av

            # Add hidden initiative unit (hidden=True) and revealed initiative unit (hidden=False)
            assert api_post(
                alice,
                f"{base}api/rooms/{rid_a}/action",
                {"id": f"u-hid-{uuid4().hex}", "op": "game.unit", "data": {"id": "unit_hid", "name": "潜行伏兵", "score": 30, "hidden": True, "card": hid_card_id, "controller": alice_seat_a}},
            ).ok
            assert api_post(
                alice,
                f"{base}api/rooms/{rid_a}/action",
                {"id": f"u-rev-{uuid4().hex}", "op": "game.unit", "data": {"id": "unit_rev", "name": "现身打手", "score": 20, "hidden": False, "card": rev_card_id}},
            ).ok
            assert api_post(alice, f"{base}api/rooms/{rid_a}/action", {"id": f"cm-on-{uuid4().hex}", "op": "game.mode", "data": {"mode": "combat"}}).ok
            assert api_post(alice, f"{base}api/rooms/{rid_a}/action", {"id": f"cm-foc-{uuid4().hex}", "op": "game.focus", "data": {"id": "unit_hid"}}).ok
            assert api_post(alice, f"{base}api/rooms/{rid_a}/action", {"id": f"cm-prx-{uuid4().hex}", "op": "game.proxy", "data": {"id": "unit_hid"}}).ok

            # Classic composer must NOT trigger proxy onto hidden=True unit (combatProxy == null -> portrayal control hidden!)
            alice.reload(wait_until="domcontentloaded")
            expect(alice.locator('[data-form="chat"] textarea')).to_be_visible(timeout=10000)
            expect(alice.get_by_test_id("composer-portrayal")).to_be_hidden()

            # Contrast: focusing & proxying the visible unit (hidden=False) DOES activate combat proxy portrayal option
            assert api_post(alice, f"{base}api/rooms/{rid_a}/action", {"id": f"cm-foc-rev-{uuid4().hex}", "op": "game.focus", "data": {"id": "unit_rev"}}).ok
            assert api_post(alice, f"{base}api/rooms/{rid_a}/action", {"id": f"cm-prx-rev-{uuid4().hex}", "op": "game.proxy", "data": {"id": "unit_rev"}}).ok
            expect(alice.get_by_test_id("composer-portrayal")).to_be_visible(timeout=10000)
            combat_opts = alice.get_by_test_id("composer-portrayal-select").locator("option")
            expect(combat_opts).to_have_count(1)
            expect(alice.get_by_test_id("composer-portrayal-select")).to_be_disabled()
            assert any("现身打手" in t for t in combat_opts.all_text_contents())

            # PL Bob: non-public combat-revealed NPC card avatar is 200; truly hidden NPC card avatar is 404!
            assert bob.request.get(f"{base}{rev_card_av.lstrip('/')}").status == 200
            allow_error_substrings.add(hid_card_av)
            assert bob.request.get(f"{base}{hid_card_av.lstrip('/')}").status == 404

            # Return Room A to free mode (keeping unit_rev visible so Bob can view 现身打手 avatar in V2 sheet too)
            assert api_post(alice, f"{base}api/rooms/{rid_a}/action", {"id": f"cm-off-{uuid4().hex}", "op": "game.mode", "data": {"mode": "free"}}).ok

            # =================================================================
            # 4. CROSS-CHANNEL QUEUE ISOLATION & IN-UI DM IMAGE SEND + PRIVACY (403/404)
            # =================================================================
            dm_created = api_post(
                alice,
                f"{base}api/rooms/{rid_a}/action",
                {"id": f"dm-{uuid4().hex}", "op": "thread.create", "data": {"name": "密谈", "members": [bob_seat_a]}},
            ).json()
            dm_ch = "dm/" + dm_created["id"]

            # Reload Classic so new DM link appears in sidebar
            alice.reload(wait_until="domcontentloaded")
            expect(alice.locator(f'button[data-channel="{dm_ch}"]')).to_be_visible(timeout=10000)

            # Cross-channel pending queue isolation: stage 1 image on IC -> switch to OOC & DM (must show 0) -> back to IC (still 1)
            alice.get_by_test_id("composer-image-input").set_input_files(
                {"name": "ic_only_staged.png", "mimeType": "image/png", "buffer": clue_img_1}
            )
            expect(alice.get_by_test_id("composer-attach-item")).to_have_count(1, timeout=10000)
            alice.locator('button[data-channel="ooc"]').click()
            expect(alice.get_by_test_id("composer-attach-item")).to_have_count(0)
            alice.locator(f'button[data-channel="{dm_ch}"]').click()
            expect(alice.get_by_test_id("composer-attach-item")).to_have_count(0)
            alice.locator('button[data-channel="ic"]').click()
            expect(alice.get_by_test_id("composer-attach-item")).to_have_count(1, timeout=10000)
            # Clean up IC staged item
            alice.get_by_test_id("composer-attach-remove").first.click()
            expect(alice.get_by_test_id("composer-attach-item")).to_have_count(0)

            # In-UI DM image send in Classic!
            alice.locator(f'button[data-channel="{dm_ch}"]').click()
            alice.get_by_test_id("composer-image-input").set_input_files(
                {"name": "dm_ui_secret.png", "mimeType": "image/png", "buffer": clue_img_2}
            )
            expect(alice.get_by_test_id("composer-attach-item")).to_have_count(1, timeout=10000)
            dm_ui_text = "UI私聊仅鲍勃可见密图"
            alice.locator('[data-form="chat"] textarea').fill(dm_ui_text)
            alice.locator('[data-form="chat"] button[type="submit"]').click()
            dm_article = alice.locator("[data-messages] article").filter(has_text=dm_ui_text)
            expect(dm_article.locator("[data-testid='msg-attachment-item']")).to_have_count(1, timeout=10000)

            snap_dm = alice.request.get(f"{base}api/rooms/{rid_a}").json()
            dm_ev = next(e for e in snap_dm["events"] if e.get("channel") == dm_ch and e.get("text") == dm_ui_text)
            dm_up = dm_ev["attachments"][0]

            # Authorized Alice & Bob -> 200
            assert alice.request.get(f"{base}{dm_up['url'].lstrip('/')}").status == 200
            assert bob.request.get(f"{base}{dm_up['url'].lstrip('/')}").status == 200
            assert bob.request.get(f"{base}{dm_up['thumbUrl'].lstrip('/')}").status == 200

            # Unauthorized same-room human Charlie, unauthorized AI ai1, and outsider in Campaign C -> 403/404
            allow_error_substrings.add(dm_up["id"])
            assert charlie.request.get(f"{base}{dm_up['url'].lstrip('/')}").status in (403, 404)
            assert charlie.request.get(f"{base}{dm_up['thumbUrl'].lstrip('/')}").status in (403, 404)
            charlie_snap = charlie.request.get(f"{base}api/rooms/{rid_a}").json()
            assert dm_ui_text not in json.dumps(charlie_snap, ensure_ascii=False)
            assert alice.request.get(
                f"{base}{dm_up['url'].lstrip('/')}", headers={"Authorization": f"Bearer {ai1_lease}"}
            ).status in (403, 404)
            assert outsider.request.get(f"{base}{dm_up['url'].lstrip('/')}").status in (403, 404)

            # Classic media dialog lifecycle cleanup: open Lightbox -> leave room -> Lightbox auto-closes!
            dm_article.locator("[data-testid='msg-attachment-item']").first.click()
            expect(alice.get_by_test_id("image-lightbox")).to_be_visible(timeout=10000)
            alice.evaluate("() => { location.hash = ''; }")
            expect(alice.get_by_role("heading", name="我的房间")).to_be_visible(timeout=10000)
            expect(alice.locator("dialog.lp-dialog")).to_have_count(0)

            # =================================================================
            # 5. V2 ROOM: MULTI-IMAGE CHAT, OOC IDLE CHAT THUMBNAILS,
            #    PER-CAMPAIGN BACKDROP ISOLATION (A vs B, OVERRIDE/SOLID/INHERIT,
            #    LOAD-ERROR FALLBACK), LIGHTBOX & SCREENSHOT 2
            # =================================================================
            bob.goto(f"{base}v2/#room/{rid_a}", wait_until="domcontentloaded")
            expect(bob.get_by_test_id("main-timeline")).to_be_visible(timeout=10000)

            # Verify V2 roster shows distinct avatars for AI 1 & AI 2
            expect(bob.get_by_test_id(f"seat-avatar-{ai1_seat}").locator("img")).to_have_attribute("src", ai1_av_url, timeout=10000)
            expect(bob.get_by_test_id(f"seat-avatar-{ai2_seat}").locator("img")).to_have_attribute("src", ai2_av_url, timeout=10000)

            # Verify Bob automatically inherits Room A's shared backdrop
            bob.wait_for_function("() => document.querySelector('.room-col-center')?.dataset?.hasBackdrop === '1'", timeout=10000)

            # Bob sets personal override background in Room A
            bob.get_by_test_id("room-backdrop-btn").click()
            b_bg_dlg = bob.get_by_test_id("backdrop-dialog")
            expect(b_bg_dlg).to_be_visible(timeout=10000)
            assert_no_overflow(bob, "V2 backdrop dialog", dialog_selector='dialog[data-testid="backdrop-dialog"]', failures=layout_failures)
            b_bg_dlg.get_by_test_id("backdrop-personal-input").set_input_files(
                {"name": "bob_a.png", "mimeType": "image/png", "buffer": bg_personal_a}
            )
            expect(b_bg_dlg.get_by_test_id("backdrop-effective-status")).to_contain_text("我的本团背景", timeout=10000)
            b_bg_dlg.get_by_role("button", name="完成", exact=True).click()
            expect(b_bg_dlg).to_be_hidden()

            bob_bg_a_url = bob.request.get(f"{base}api/rooms/{rid_a}").json()["desktopBackground"]["effective"]["url"]
            assert bob_bg_a_url

            # Bob visits Campaign B -> NO background inherited from A; sets a different personal background in B
            bob.goto(f"{base}v2/#room/{rid_b}", wait_until="domcontentloaded")
            expect(bob.get_by_test_id("main-timeline")).to_be_visible(timeout=10000)
            assert bob.evaluate("() => document.querySelector('.room-col-center')?.dataset?.hasBackdrop") == "0", (
                "Campaign A background leaked into Campaign B!"
            )
            bob.get_by_test_id("room-backdrop-btn").click()
            b_bg_dlg = bob.get_by_test_id("backdrop-dialog")
            expect(b_bg_dlg).to_be_visible(timeout=10000)
            b_bg_dlg.get_by_test_id("backdrop-personal-input").set_input_files(
                {"name": "bob_b.png", "mimeType": "image/png", "buffer": bg_personal_b}
            )
            expect(b_bg_dlg.get_by_test_id("backdrop-effective-status")).to_contain_text("我的本团背景", timeout=10000)
            b_bg_dlg.get_by_role("button", name="完成", exact=True).click()
            expect(b_bg_dlg).to_be_hidden()
            bob_bg_b_url = bob.request.get(f"{base}api/rooms/{rid_b}").json()["desktopBackground"]["effective"]["url"]
            assert bob_bg_b_url and bob_bg_b_url != bob_bg_a_url

            # Return to Campaign A -> Campaign A still has bob_bg_a_url (independent!)
            bob.goto(f"{base}v2/#room/{rid_a}", wait_until="domcontentloaded")
            expect(bob.get_by_test_id("main-timeline")).to_be_visible(timeout=10000)
            bob.wait_for_function(
                f"() => document.querySelector('.room-col-center .lp-backdrop-img')?.getAttribute('src') === '{bob_bg_a_url}'",
                timeout=10000,
            )

            # Test force-solid ("none") & restore follow ("inherit") in Campaign A
            bob.get_by_test_id("room-backdrop-btn").click()
            b_bg_dlg = bob.get_by_test_id("backdrop-dialog")
            b_bg_dlg.get_by_test_id("backdrop-personal-solid").click()
            expect(b_bg_dlg.get_by_test_id("backdrop-effective-status")).to_contain_text("纯色", timeout=10000)
            b_bg_dlg.get_by_role("button", name="完成", exact=True).click()
            bob.wait_for_function("() => document.querySelector('.room-col-center')?.dataset?.hasBackdrop === '0'", timeout=10000)

            bob.get_by_test_id("room-backdrop-btn").click()
            b_bg_dlg = bob.get_by_test_id("backdrop-dialog")
            b_bg_dlg.get_by_test_id("backdrop-personal-inherit").click()
            expect(b_bg_dlg.get_by_test_id("backdrop-effective-status")).to_contain_text("全团共享", timeout=10000)
            b_bg_dlg.get_by_role("button", name="完成", exact=True).click()
            bob.wait_for_function("() => document.querySelector('.room-col-center')?.dataset?.hasBackdrop === '1'", timeout=10000)

            # Verify Bob sees the UI-sent DM image cleanly in V2 DM channel AND sees combat-revealed non-public NPC card avatar (200, non-broken!)
            bob.locator(".channel-item").filter(has_text="密谈").click()
            bob_dm_msg = bob.get_by_test_id("timeline-message").filter(has_text=dm_ui_text)
            expect(bob_dm_msg.locator("[data-testid='msg-attachment-item'] img")).to_have_count(1, timeout=10000)
            assert bob_dm_msg.locator("[data-testid='msg-attachment-item'] img").first.evaluate(
                "img => img.complete && img.naturalWidth > 0"
            )
            bob.get_by_test_id("channel-ic").click()
            bob.get_by_test_id("right-tab-sheet").click()
            bob.get_by_test_id("sheet-card-select").select_option(rev_card_id)
            bob_rev_av = bob.get_by_test_id("sheet-npc-avatar").locator("img")
            expect(bob_rev_av).to_have_attribute("src", rev_card_av, timeout=10000)
            assert bob_rev_av.evaluate("img => img.complete && img.naturalWidth > 0"), "Combat-revealed NPC card avatar broken for PL!"

            # Verify V2 right tool panel & scenes tactical map are opaque with zero backdrop layer
            bob.get_by_test_id("right-tab-scenes").click()
            expect(bob.locator(".scenes-panel, [data-testid='right-panel-body']")).to_be_visible(timeout=10000)
            assert_pane_opaque_no_backdrop(bob, ".room-col-right", "V2 right tool/map column", layout_failures)

            # V2 sends multi-image IC message -> verify strict order + Lightbox next/prev src switching!
            bob.get_by_test_id("composer-image-input").set_input_files(
                [
                    {"name": "v2_clue_1.png", "mimeType": "image/png", "buffer": clue_img_1},
                    {"name": "v2_clue_2.png", "mimeType": "image/png", "buffer": clue_img_2},
                ]
            )
            expect(bob.get_by_test_id("composer-attach-item")).to_have_count(2, timeout=10000)
            v2_multi_text = "V2 剧场附图：酒馆阁楼发现的双重线索"
            bob.get_by_test_id("composer-input").fill(v2_multi_text)
            bob.get_by_test_id("composer-send").click()
            v2_msg_node = bob.get_by_test_id("timeline-message").filter(has_text=v2_multi_text)
            expect(v2_msg_node.get_by_test_id("msg-attachment-item")).to_have_count(2, timeout=10000)
            snap_v2_m = bob.request.get(f"{base}api/rooms/{rid_a}").json()
            v2_ev = next(e for e in snap_v2_m["events"] if e.get("text") == v2_multi_text)
            v2_atts = v2_ev["attachments"]
            assert [a["name"] for a in v2_atts] == ["v2_clue_1.png", "v2_clue_2.png"]
            v2_rendered_srcs = v2_msg_node.locator("[data-testid='msg-attachment-item'] img").evaluate_all(
                "imgs => imgs.map(i => i.getAttribute('src'))"
            )
            assert v2_rendered_srcs == [v2_atts[0]["thumbUrl"], v2_atts[1]["thumbUrl"]]

            # Switch to OOC and send pure-image message -> verify left idle-chat dock renders thumbnail!
            bob.get_by_test_id("composer-mode-ooc").click()
            bob.get_by_test_id("composer-image-input").set_input_files(
                {"name": "ooc_meme.png", "mimeType": "image/png", "buffer": clue_img_3}
            )
            expect(bob.get_by_test_id("composer-attach-item")).to_have_count(1, timeout=10000)
            bob.get_by_test_id("composer-send").click()
            expect(bob.get_by_test_id("idle-chat-feed").get_by_test_id("idle-msg-attachment-item")).to_have_count(1, timeout=10000)

            # Switch back to IC for V2 dark-backdrop readability & Lightbox prev/next + leave-room cleanup
            bob.get_by_test_id("composer-mode-ic").click()
            expect(v2_msg_node).to_be_visible(timeout=10000)
            assert_no_overflow(bob, "V2 room with multi-image and backdrop", failures=layout_failures)
            snap(
                bob,
                "v2-room-dark-backdrop-chat.png",
                "V2 room multi-image chat, OOC thumbnail, and dark backdrop",
            )
            v2_msg_node.get_by_test_id("msg-attachment-item").first.click()
            lb2 = bob.get_by_test_id("image-lightbox")
            expect(lb2).to_be_visible(timeout=10000)
            expect(lb2.locator("img")).to_have_attribute("src", v2_atts[0]["url"], timeout=10000)
            assert lb2.locator("img").evaluate("img => img.complete && img.naturalWidth > 0")
            snap(
                bob,
                "v2-room-media-lightbox.png",
                "V2 room multi-image lightbox original image viewer",
            )
            lb2.get_by_test_id("lightbox-next").click()
            expect(lb2.locator("img")).to_have_attribute("src", v2_atts[1]["url"], timeout=10000)
            expect(lb2).to_contain_text("2 / 2")
            lb2.get_by_test_id("lightbox-prev").click()
            expect(lb2.locator("img")).to_have_attribute("src", v2_atts[0]["url"], timeout=10000)
            lb2.get_by_test_id("lightbox-close").click()
            expect(lb2).to_be_hidden()

            # Test backdrop image load failure -> graceful fallback to solid desktop (data-has-backdrop="0")
            # Use charlie (uncached browser context) so the background GET hits the intercepted route.
            allow_error_substrings.add(f"/api/rooms/{rid_a}/background/assets/")
            ignore_error_console = True

            def fail_bg_route(route):
                if route.request.method == "GET":
                    route.fulfill(status=500, body="bg load error")
                else:
                    route.continue_()

            charlie.route(f"**/api/rooms/{rid_a}/background/assets/*", fail_bg_route)
            charlie.goto(f"{base}v2/#room/{rid_a}", wait_until="domcontentloaded")
            expect(charlie.get_by_test_id("main-timeline")).to_be_visible(timeout=10000)
            charlie.wait_for_function(
                "() => document.querySelector('.room-col-center')?.dataset?.hasBackdrop === '0' && document.querySelector('.room-col-center .lp-backdrop-layer')?.hidden === true",
                timeout=10000,
            )
            charlie.unroute(f"**/api/rooms/{rid_a}/background/assets/*", fail_bg_route)
            ignore_error_console = False

            # =================================================================
            # 6. V3 ROOM: PAPER-INK SALON BACKDROP, PORTRAYAL AVATARS,
            #    CROSS-UI IMAGES, OPAQUE TACTICAL MAP ISOLATION & SCREENSHOT 3
            # =================================================================
            alice.goto(f"{base}v3/#room/{rid_a}", wait_until="domcontentloaded")
            expect(alice.get_by_test_id("main-timeline")).to_be_visible(timeout=10000)

            # Verify V3 party roster shows distinct avatars for AI 1 & AI 2
            expect(alice.get_by_test_id(f"v3-seat-avatar-{ai1_seat}").locator("img")).to_have_attribute("src", ai1_av_url, timeout=10000)
            expect(alice.get_by_test_id(f"v3-seat-avatar-{ai2_seat}").locator("img")).to_have_attribute("src", ai2_av_url, timeout=10000)

            # Verify V3 receives messages & images sent from Classic & V2
            expect(alice.get_by_test_id("timeline-message").filter(has_text=v2_multi_text)).to_be_visible(timeout=10000)
            expect(alice.get_by_test_id("timeline-message").filter(has_text=msg2)).to_be_visible(timeout=10000)

            # Set a bright paper-ink salon personal backdrop in V3 to test light backdrop readability
            alice.get_by_test_id("v3-backdrop-btn").click()
            v3_bg_dlg = alice.get_by_test_id("backdrop-dialog")
            expect(v3_bg_dlg).to_be_visible(timeout=10000)
            assert_no_overflow(alice, "V3 backdrop dialog", dialog_selector='dialog[data-testid="backdrop-dialog"]', failures=layout_failures)
            v3_bg_dlg.get_by_test_id("backdrop-personal-input").set_input_files(
                {"name": "v3_salon.png", "mimeType": "image/png", "buffer": bg_v3_paper}
            )
            expect(v3_bg_dlg.get_by_test_id("backdrop-effective-status")).to_contain_text("我的本团背景", timeout=10000)
            v3_bg_dlg.get_by_role("button", name="完成", exact=True).click()
            expect(v3_bg_dlg).to_be_hidden()
            alice.wait_for_function("() => document.querySelector('.journal-pane')?.dataset?.hasBackdrop === '1'", timeout=10000)

            # Send a V3 image message while portraying NPC A (now with updated v2 avatar!)
            v3_sel = alice.get_by_test_id("composer-portrayal-select")
            v3_opt_a = v3_sel.locator("option", has_text="老酒保").first.get_attribute("value")
            v3_sel.select_option(v3_opt_a)
            alice.get_by_test_id("composer-image-input").set_input_files(
                {"name": "v3_clue.png", "mimeType": "image/png", "buffer": clue_img_2}
            )
            expect(alice.get_by_test_id("composer-attach-item")).to_have_count(1, timeout=10000)
            v3_msg = "老酒保换装后展开航海图残页。"
            alice.get_by_test_id("composer-input").fill(v3_msg)
            alice.get_by_test_id("composer-send").click()
            v3_msg_el = alice.get_by_test_id("timeline-message").filter(has_text=v3_msg)
            expect(v3_msg_el.get_by_test_id("msg-attachment-item")).to_have_count(1, timeout=10000)
            # Confirm old msg2 still has v1 avatar while new v3_msg has v2 avatar!
            expect(alice.get_by_test_id("timeline-message").filter(has_text=msg2).get_by_test_id("msg-avatar").locator("img")).to_have_attribute("src", npc_a_av1_url)
            expect(v3_msg_el.get_by_test_id("msg-avatar").locator("img")).to_have_attribute("src", npc_a_av2_url)

            # Capture V3 screenshot showing paper-ink salon backdrop, portrayal avatars, chat image & right panel
            snap(
                alice,
                "v3-room-backdrop-portrayal.png",
                "V3 room with paper-ink backdrop, portrayal avatars, and chat image",
            )

            # Open V3 tactical map ("场景") on right work-pane and verify opaque isolation
            alice.get_by_role("navigation", name="桌上工具").get_by_role("button", name="场景", exact=True).click()
            expect(alice.locator(".work-pane")).to_be_visible(timeout=10000)
            assert_pane_opaque_no_backdrop(alice, ".work-pane", "V3 work-pane tactical map", layout_failures)

            # Responsive check on V3 room with backdrop, portrayal & map
            assert_no_overflow(alice, "V3 room with backdrop, portrayal, and map", failures=layout_failures)

            # Capture V3 tactical map opaque isolation screenshot
            snap(
                alice,
                "v3-room-backdrop-avatar-map.png",
                "V3 tactical map completely isolated from room desktop backdrop",
            )

            # V3 media dialog lifecycle cleanup: open backdrop dialog -> leave room -> auto-closed!
            alice.get_by_role("navigation", name="桌上工具").get_by_role("button", name="记录", exact=True).click()
            alice.get_by_test_id("v3-backdrop-btn").click()
            expect(alice.get_by_test_id("backdrop-dialog")).to_be_visible(timeout=10000)
            alice.evaluate("() => { location.hash = ''; }")
            expect(alice.locator("dialog.lp-dialog")).to_have_count(0, timeout=10000)

            # Classic lobby logout cleanup: open avatar dialog -> logout -> auto-closed!
            alice.goto(base, wait_until="networkidle")
            alice.get_by_test_id("lobby-edit-avatar").click()
            expect(alice.get_by_test_id("avatar-dialog")).to_be_visible(timeout=10000)
            alice.evaluate("() => document.querySelector('#logout')?.click()")
            expect(alice.locator("dialog.lp-dialog")).to_have_count(0, timeout=10000)

            assert not console_errors, f"Console errors: {console_errors}"
            assert not page_errors, f"Page errors: {page_errors}"
            assert not unexpected_http, f"Unexpected HTTP errors: {unexpected_http}"
            assert not layout_failures, f"Layout/isolation failures ({len(layout_failures)}): {layout_failures}"
        finally:
            browser.close()

    return saved_shots


def main():
    parser = argparse.ArgumentParser(description="Issue #15 Media Features Browser E2E acceptance")
    parser.add_argument("--screenshots", type=Path, default=None, help="Directory to save 1440x900 screenshots")
    args = parser.parse_args()
    with local_server() as base:
        shots = run_acceptance(base, args.screenshots)
    print("MEDIA FEATURES BROWSER ACCEPTANCE PASSED")
    for path, caption in shots:
        print(f"Screenshot: {path} | {caption}")


if __name__ == "__main__":
    main()
