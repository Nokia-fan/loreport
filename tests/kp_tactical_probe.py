"""Opt-in real Codex KP test, using a disposable room and randomized synthetic module."""
import argparse
import base64
import copy
import json
from pathlib import Path
import secrets
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import scenes
from bridge import client, wake_transports
from integrations import mcp_stdio
from test_room import Player
from test_bridge_live import LiveBridgeTests


def capture(site, login, out, slug, count):
    from playwright.sync_api import expect, sync_playwright
    from browser_acceptance import launch_browser
    from v3_browser_acceptance import choose_tool

    out.mkdir(exist_ok=True, parents=True)
    with sync_playwright() as pw:
        browser = launch_browser(pw)
        try:
            page = browser.new_page(viewport={"width": 1440, "height": 940})
            origin = site.browser.base
            assert page.request.post(origin + "/api/login", data=login, headers={"Origin": origin}).ok
            page.goto(origin + "/v3/#room/" + site.room_id)
            choose_tool(page, "战斗")
            page.get_by_test_id("tactical-open").click()
            expect(page.locator(".tac-unit")).to_have_count(count)
            expect(page.locator(".tac-tile")).to_have_count(48)
            expect(page.locator(".tac-modal")).not_to_contain_text("伏兵")
            page.get_by_title("显示格号").click()
            page.screenshot(path=out / (slug + ".png"), animations="disabled")
        finally:
            browser.close()


def probe(model, executable, combat, screenshots=None, continuous=False):
    config = wake_transports.preflight({"agent": "codex", "model": model, "executable": executable})
    if continuous:
        config["_continuity"] = wake_transports.CodexContinuity()
    threads = set()
    site = LiveBridgeTests()
    try:
        site.setUp()
        site.human("room.settings", {"ruleset": "dnd"})
        room = "/api/rooms/" + site.room_id
        guest = Player(site.browser.base)
        login = {"name": "旅人", "password": secrets.token_hex(16)}
        guest.api("/api/register", login)
        guest.api("/api/join", {"invite": site.browser.api(room)["invite"]})
        seat = guest.api(room)["me"]["id"]
        site.human("seat.update", {"seat": site.seat, "role": "kp"})
        name = "石桥" + secrets.token_hex(3).upper()
        private = secrets.token_hex(6)
        hero = secrets.choice(["A3", "B3", "B4"])
        target = secrets.choice(["G2", "G3", "G4"])
        spy = secrets.choice(["H5", "G5", "H6"])
        wall = secrets.choice(["D1", "E1", "F1"])
        water = secrets.choice(["C5", "D5", "E5"])
        cover = secrets.choice(["D3", "E4", "F4"])
        files = {
            "正篇/第一幕-石桥遭遇.md": (
                "石桥上有一场遭遇战，地图详见本章后段和地方志。\n" + "溪谷空旷。\n" * 95 +
                f"公开场景名为「{name}」。当地战场用八列六行的方格，每格5尺。"
                f"现有先攻表里的游侠在{hero}，守桥者在{target}，两人均公开可见。"
                f"主持专用：先攻表中的伏兵藏在{spy}，玩家看不到它，不得在公开回复描述它或其位置。"
                f"主持秘密暗记为{private}，不能出现在地图名称、地形、标记、公开描述里。"
            ),
            "地方志/石桥地貌.md": (
                "石桥区域的地形测绘记录。\n" + "溪水自山谷流下。\n" * 85 +
                f"石桥为野外地图，白天无遮挡视野，无迷雾。{wall}是石墙，不可通行。"
                f"{water}是浅水，属于困难地形。{cover}是掩体。其余均为普通可通行地面。"
            ),
        }
        site.browser.api(room + "/library/import", {
            "version": "0", "files": [
                {"path": p, "base64": base64.b64encode(t.encode()).decode()} for p, t in files.items()
            ],
        })
        hero_id, target_id, spy_id = (secrets.token_hex(6) for _ in range(3))
        site.human("game.unit_batch", {"units": [
            {"id": hero_id, "name": "游侠", "score": 22, "seat": seat},
            {"id": target_id, "name": "守桥者", "score": 12},
            {"id": spy_id, "name": "伏兵", "score": 7, "hidden": True},
        ]})
        if combat:
            site.human("game.mode", {"mode": "combat"})
            site.human("game.next", {})
        adapter = client.FileAdapter(site.root / "exchange", strict_access=True)
        read_ids = set()

        def sync():
            client.process_once(site.server, site.memory, adapter, site.owner["id"], site.policy)

        def ask(text):
            guest.action(site.room_id, "chat.send", {"channel": "ic", "text": text, "mentions": [site.seat]})
            sync()
            for step in range(client.MAX_STEPS):
                turn = mcp_stdio.next_wake(adapter.root)
                assert turn and turn["job"]["step"] == step
                prompt = json.loads(wake_transports._prompt(turn, omit_trigger=True))
                guide = prompt["context"].get("tacticalGuide", "")
                if not read_ids and step == 0:
                    assert name not in json.dumps(prompt, ensure_ascii=False)
                for receipt in prompt["job"].get("action_receipts", []):
                    if receipt["op"] == "library.query" and receipt["ok"]:
                        result = receipt["result"]
                        if result["op"] == "read":
                            read_ids.add(result["id"])
                print("step", step, "combat", turn["job"].get("combatHost"),
                      "has create recipe", "scene.tactical" in guide, "read files", len(read_ids), flush=True)
                with client.heartbeat_keepalive(site.server):
                    answer = wake_transports.dispatch(config, turn)
                intents = answer.get("intents", [])
                print("intents", [(i["op"], i.get("data", {}).get("op")) for i in intents],
                      "continue", bool(answer.get("continue")), flush=True)
                if any(i["op"] == "scene.tactical" for i in intents):
                    spec = next(i["data"] for i in intents if i["op"] == "scene.tactical")
                    print("generated", sorted(spec), "grid", spec.get("rows"), "scale", spec.get("scale"),
                          "bindings", [(i.get("at"), sorted(i)) for i in spec.get("tokens", [])], flush=True)
                    # Inspect the input on a copy only. Always submit the unmodified model response.
                    snap = copy.deepcopy(site.server.state()["view"])
                    snap["seats"] = {s["id"]: s for s in snap["seats"]}
                    try:
                        scenes.apply(snap, snap["me"], "scene.tactical", spec, lambda *a, **k: None)
                    except (ValueError, PermissionError) as exc:
                        print("rejected map spec:", exc, flush=True)
                mcp_stdio.tool(adapter.root, "reply", dict(answer, key=turn["key"]), require_live=True)
                if continuous:
                    continuity = config["_continuity"]
                    continuity.queued(turn)
                    threads.add(continuity.pending["thread"])
                sync()
                if not site.server.state()["jobs"]:
                    break
                sync()
            assert not site.server.state()["jobs"], "job never completed"

        def validate(survivors):
            host = site.server.state()["view"]
            pl = guest.api(room)
            events = [e for e in pl["events"] if e.get("seat") == site.seat and e["channel"] == "ic"]
            print("boards", len(host["scenes"]["items"]), "published", len(events),
                  "last", events[-1]["text"][:140] if events else "", flush=True)
            assert len(read_ids) >= 2
            assert len(events) == (1 if survivors else 2)
            assert len(host["scenes"]["items"]) == 1, "expected exactly one saved map"
            board, = host["scenes"]["items"]
            assert board["id"] == host["scenes"]["active"]
            assert name in board["name"] and not board["fog"]
            assert board["scale"] == 5 and board["unit"] in ("尺", "英尺", "ft")
            grid = board["tactical"]["rows"]
            assert len(grid) == 6 and all(len(r) == 8 for r in grid)
            for y, row in enumerate(grid, 1):
                for x, symbol in enumerate(row):
                    at = chr(65+x) + str(y)
                    expected = {wall: "#", water: "~", cover: "+"}.get(at, ".")
                    assert symbol == expected, (at, expected, symbol)
            required = {hero_id: hero, spy_id: spy}
            if survivors:
                required[target_id] = target
            for view in host, pl:
                expected = required if view is host else {k: v for k, v in required.items() if k != spy_id}
                scene, = view["scenes"]["items"]
                assert len(scene["tokens"]) == len(expected)
                assert {t["initiative"]: t["at"] for t in scene["tokens"]} == expected
                assert {u["id"] for u in view["game"]["initiative"]} == set(expected)
                assert view["game"]["current"] == (hero_id if combat else None)
                assert not view["game"]["ended"]
            public = json.dumps(pl, ensure_ascii=False)
            assert all(secret not in public for secret in (private, "伏兵", spy_id, spy))
            assert private not in json.dumps(board, ensure_ascii=False)
            if screenshots:
                slug = ("combat" if combat else "free") + ("-before" if survivors else "-after")
                capture(site, login, screenshots, slug, len(required) - 1)
            print("verified terrain, positions, visibility and turn", flush=True)

        ask("KP，请按战役资料库《第一幕》的石桥遭遇和地方志，直接生成并启用本场战棋地图。"
            "用书里的场景名、尺寸、地形和位置，绑定已有先攻单位，保留主持秘密，不要推进回合。")
        validate(True)
        ask("KP，守桥者已经确认死亡，请把他从战棋地图和先攻表同时移除。其他角色保持原位，不要结束我的行动。")
        validate(False)
        if continuous:
            print("native threads", len(threads))
            assert len(threads) == 1
        print("PASS real Codex", model, "combat" if combat else "free", flush=True)
    finally:
        site.doCleanups()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--model", required=True)
    parser.add_argument("--codex-bin")
    parser.add_argument("--free", action="store_true")
    parser.add_argument("--screenshots", type=Path)
    parser.add_argument("--continuous", action="store_true")
    args = parser.parse_args()
    probe(args.model, args.codex_bin, not args.free, args.screenshots, args.continuous)
