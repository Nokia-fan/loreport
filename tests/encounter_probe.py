"""Opt-in Codex encounter acceptance. All materials and accounts are synthetic."""

import argparse
import base64
import json
import os
from pathlib import Path
import secrets
import subprocess
import sys
from urllib.error import HTTPError

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path.cwd()))

from bridge import client, wake_transports as wake
from integrations import mcp_stdio
from test_bridge_live import LiveBridgeTests
from test_room import Player


def fixture(site, rule, host, freeform=False):
    url = "/api/rooms/" + site.room_id
    guest = Player(site.browser.base)
    guest.api("/api/register", {"name": "旅人", "password": secrets.token_hex(16)})
    guest.api("/api/join", {"invite": site.browser.api(url)["invite"]})
    sid = guest.api(url)["me"]["id"]
    site.human("room.settings", {"ruleset": rule, "cardApproval": False})
    site.human("game.card_create", {"id": sid, "seat": sid, "name": "青岚"})
    code = secrets.token_hex(2).upper()
    location = "潮门" + code
    if rule == "dnd":
        card = (
            "HP: 12\nHP_MAX: 21\n法术攻击: 8\n晶砂: 3\n"
            "装备：我随身带着一卷河谷符文。已准备的「雾针」是一个动作，单体射程30尺，"
            "用法术攻击对目标护甲，命中时造成2d10+1寒冷伤害，每次消耗1枚晶砂。"
            "另有附赠动作「泉歌」，30尺内单体直接治疗1d4+4，不消耗晶砂。"
            "星丝束缚会禁锢目标，持续时间和豁免条件须由主持临场裁定。"
        )
        details = "每格5尺。守卫有HP 22、生命上限22、AC 12。"
    else:
        card = (
            "HP: 10\nHP_MAX: 14\n短枪: 67\n余弹: 3\n"
            "装备：青岚有一把雾港配枪，射程15米。单次开火做短枪检定，命中伤害1d10+2，"
            "消耗余弹1发。这一幕始终有逆光，按本团规则每枪用1颗惩罚骰。"
            "另有叫作回声匣的自制干扰器，可控制敌人，具体持续时间交给主持。"
        )
        details = "每格1米。守卫有HP 18、生命上限18。"
    if freeform:
        account = (
            "我的生命还剩 12，上限 21。法术攻击加值是 +8，晶砂还剩 3 枚。"
            if rule == "dnd"
            else "生命还剩 10，上限 14。我的短枪技能是 67%，余弹剩 3 发。"
        )
        card = "背景：" + account + card.split("装备：", 1)[1]
    site.human("game.import", {"card": sid, "text": card})
    if freeform:
        assert not next(c for c in site.browser.api(url)["game"]["cards"] if c["id"] == sid)["core"]
    chapter = (
        f"城门伏击。地图名称须为{location}。夜间一条五格宽、三格深的通道，"
        f"没有迷雾。B1是石墙，其余都是空地。{details}"
        "青岚在A2，先攻18。敌人只有守卫，位于D2，先攻9。"
        "守卫有普通攻击，但效果没有定，交给主持裁定。"
    )
    site.browser.api(
        url + "/library/import",
        {
            "version": "0",
            "files": [{"path": "场景/城门伏击.md", "base64": base64.b64encode(chapter.encode()).decode()}],
        },
    )
    # Other authorised cards are not part of this private request.
    marker = "未参战" + secrets.token_hex(5)
    site.human("game.card_create", {"name": marker})
    brief = "请按资料库中的城门伏击准备本场战斗，读原卡把每项能力整理进模板。保留手动裁定项。"
    if host in ("kp", "assistant"):
        site.human(
            "seat.update",
            {
                "seat": site.seat,
                "role": host,
                "permissions": ["cards", "combat", "map", "modules"] if host == "assistant" else [],
            },
        )
        target = site.seat
    else:
        target = "helper"
    return dict(
        sid=sid,
        rule=rule,
        url=url,
        marker=marker,
        name=location,
        guest=guest,
        freeform=freeform,
        request={"host": target, "brief": brief, "cards": [sid]},
    )


def ask_bot(site, setup, args):
    adapter = client.FileAdapter(site.root / "exchange", strict_access=True)
    config = (
        wake.preflight(dict(agent="codex", model=args.model, executable=args.codex_bin)) if args.model else {}
    )
    config["_continuity"] = wake.CodexContinuity()
    request = site.human("game.encounter_request", setup["request"])
    assert request["status"] == "requested"
    steps = []

    def sync():
        client.process_once(site.server, site.memory, adapter, site.owner["id"], site.policy)

    sync()
    for index in range(client.MAX_STEPS):
        turn = mcp_stdio.next_wake(adapter.root)
        assert turn and turn["job"]["encounterRequest"] == request["id"]
        material = wake._prompt(turn, omit_trigger=True).decode()
        assert setup["marker"] not in material
        assert ("雾针" if setup["rule"] == "dnd" else "雾港配枪") in material
        print("input", index, len(material.encode()), "has chapter", setup["name"] in material, flush=True)
        if not args.model:
            break
        with client.heartbeat_keepalive(site.server):
            answer = wake.dispatch(config, turn)
        ops = [(i["op"], i["data"].get("op")) for i in answer.get("intents", [])]
        steps.append(ops)
        print("step", index, ops, flush=True)
        if not ops:
            print("reply", answer["text"][:250], flush=True)
        for i in answer.get("intents", []):
            if i["op"] == "game.encounter_prepare":
                print("proposal", json.dumps(i["data"], ensure_ascii=False)[:2100], flush=True)
        mcp_stdio.tool(adapter.root, "reply", dict(answer, key=turn["key"]), require_live=True)
        config["_continuity"].queued(turn)
        sync()
        if not site.server.state()["jobs"]:
            break
        sync()
    if args.model:
        assert ("library.query", "read") in sum(steps, [])
        assert ("game.encounter_prepare", None) in sum(steps, [])
    return steps


def ask_helper(site, setup, args):
    actor = site.browser
    if args.host == "subhelper":
        actor = Player(site.browser.base)
        actor.api("/api/register", {"name": "副主持", "password": secrets.token_hex(16)})
        actor.api("/api/join", {"invite": site.browser.api(setup["url"])["invite"]})
        site.human(
            "seat.update",
            dict(
                seat=actor.api(setup["url"])["me"]["id"],
                role="assistant",
                permissions=["map", "combat", "cards", "modules"],
            ),
        )
    owner = actor.api(setup["url"])["me"]["id"]
    profile = actor.api(
        "/api/helpers",
        dict(
            room=site.room_id,
            name="测试建模助手",
            reads={owner: ["cards", "ownCard", "combat", "scenes", "modules", "library"]},
            actions=["encounter"],
        ),
    )
    bundle = site.root / "loreport-helper.pyz"
    bundle.write_bytes(actor.api("/agent/loreport-helper.pyz"))

    def cli(*params, stdin=""):
        result = subprocess.run(
            [sys.executable, "-I", str(bundle), "--profile", profile["id"], *params],
            input=stdin,
            encoding="utf8",
            capture_output=True,
            cwd=site.root,
            timeout=580,
            env=dict(os.environ, LOREPORT_HELPER_CONFIG_DIR=str(site.root / "helper")),
        )
        assert profile["code"] not in result.stderr + result.stdout
        if result.returncode:
            print("helper", result.stderr[-540:], flush=True)
        assert result.returncode == 0
        return json.loads(result.stdout)

    assert cli("pair", "--server", site.browser.base, stdin=profile["code"])["paired"]
    request = actor.action(site.room_id, "game.encounter_request", setup["request"])
    print("paired helper, pending request", request["status"], flush=True)
    if not args.model:
        assert cli("read")["views"][0]["game"]["encounters"]["requests"]
        return []
    options = ["encounter", "--model", args.model, "--request", request["id"]]
    if args.codex_bin:
        options.extend(["--codex-bin", args.codex_bin])
    result = cli(*options)
    print("helper", result, flush=True)
    assert result["status"] == "pending" and result["files"] >= 1
    return result


def verify(site, setup):
    def view():
        return site.browser.api(setup["url"])

    guest = setup["guest"]

    def player():
        return guest.api(setup["url"])

    before = view()
    assert not before["scenes"]["items"]
    plans = before["game"]["encounters"]
    assert len(plans["drafts"]) == 1, "expected one private draft"
    (draft,) = plans["drafts"]
    print("stored", json.dumps(draft, ensure_ascii=False)[:1700], flush=True)
    assert draft["map"]["name"] == setup["name"]
    assert draft["map"]["rows"] == [".#...", ".....", "....."]
    assert not draft["map"]["fog"]
    assert not any(e.get("channel") == "ic" for e in before["events"])
    assert setup["name"] not in json.dumps(player(), ensure_ascii=False)
    hero = next(u for u in draft["units"] if u.get("card") == setup["sid"])
    target = next(u for u in draft["units"] if not u.get("card"))
    assert (hero["at"], hero["score"], target["at"], target["score"]) == ("A2", 18, "D2", 9)
    actions = hero["actions"]
    index = next(i for i, a in enumerate(actions) if a["kind"] == "damage")
    attack = actions[index]
    dnd = setup["rule"] == "dnd"
    assert attack["attribute"] == ("法术攻击" if dnd else "短枪")
    assert attack["formula"] == ("2d10+1" if dnd else "1d10+2")
    assert attack["range"] == (30 if dnd else 15)
    assert attack["check"] == setup["rule"] and attack.get("bonus", 0) == (0 if dnd else -1)
    assert attack["cost"] == 1 and attack["resource"] == ("晶砂" if dnd else "余弹")
    if setup["freeform"]:
        assert hero["supplement"][attack["resource"]] == 3
        assert hero["supplement"][attack["attribute"]] == (8 if dnd else 67)
    ctrl = next(i for i, a in enumerate(actions) if a["kind"] == "control")
    if dnd:
        assert any(
            a.get("formula") == "1d4+4" and a["kind"] == "heal" and a.get("slot") == "bonus" for a in actions
        )
    approved = site.human("game.encounter_confirm", {"id": draft["id"], "revision": draft["revision"]})
    assert approved["status"] == "confirmed" and view()["game"]["mode"] == "free"
    site.human("game.mode", {"mode": "combat"})
    site.human("game.next", {})
    act = player()["game"]["encounters"]["active"]
    assert len(act["actors"]) == 1 and act["actors"][0]["canAct"]
    foe = next(t["id"] for t in player()["scenes"]["items"][0]["tokens"] if t["at"] == "D2")
    cmd = dict(
        id=act["id"], scene=act["scene"], turn=act["turn"], actor=act["current"], target=foe, action=index
    )
    reply = guest.action(site.room_id, "game.encounter_act", cmd, "attack")
    assert reply["status"] in ("resolved", "miss"), reply
    assert guest.action(site.room_id, "game.encounter_act", cmd, "attack") == reply
    try:
        guest.action(site.room_id, "game.encounter_act", cmd, "again")
    except HTTPError as err:
        assert err.code == 400
    else:
        raise AssertionError("action repeated")
    game = view()["game"]
    source = next(c for c in game["cards"] if c["id"] == setup["sid"])
    assert source["core"][attack["resource"]] == 2
    assert not game["ended"]
    assert len(game["rolls"]) == len(reply["rolls"])
    assert all(r["autoSettled"] for r in game["rolls"])
    foe_card = next(c for c in game["cards"] if c["name"] == target["name"])
    hp = foe_card["core"]["HP"]
    assert hp == max(0, target["core"]["HP"] - reply.get("amount", 0))
    if not dnd:
        assert game["rolls"][0]["detail"][0]["bonus"] == -1
    healing = None
    if dnd:
        idx = next(i for i, a in enumerate(actions) if a["kind"] == "heal")
        healing = guest.action(site.room_id, "game.encounter_act", dict(cmd, target=cmd["actor"], action=idx))
        assert healing["status"] == "resolved"
        updated = next(c for c in view()["game"]["cards"] if c["id"] == setup["sid"])
        assert updated["core"]["HP"] == min(21, 12 + healing["amount"])
    settled_count = len(view()["game"]["rolls"])
    print(
        "approved; action",
        reply["status"],
        "rolls",
        len(reply["rolls"]),
        "resource",
        source["core"][attack["resource"]],
        flush=True,
    )
    site.human("game.next", {})
    site.human("game.next", {})
    second = player()["game"]["encounters"]["active"]
    assert second["turn"] != act["turn"]
    manual = guest.action(site.room_id, "game.encounter_act", dict(cmd, turn=second["turn"], action=ctrl))
    assert manual["status"] == "manual"
    assert len(view()["game"]["rolls"]) == settled_count
    return {"draft": draft, "attack": reply, "targetHpAfter": hp, "healing": healing,
            "resourceRemaining": 2, "control": manual["status"]}


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--host", choices=["kp", "assistant", "helper", "subhelper"], required=True)
    parser.add_argument("--rule", choices=["dnd", "coc"], required=True)
    parser.add_argument("--model", help="Only specify with permission for real Codex inference")
    parser.add_argument("--codex-bin")
    parser.add_argument("--freeform", action="store_true", help="Use prose only without any parsed stats")
    parser.add_argument("--out", type=Path)
    args = parser.parse_args()
    site = LiveBridgeTests()
    try:
        site.setUp()
        setup = fixture(site, args.rule, args.host, args.freeform)
        run = ask_helper if "helper" in args.host else ask_bot
        steps = run(site, setup, args)
        if args.model:
            report = verify(site, setup)
            if args.out:
                args.out.mkdir(parents=True, exist_ok=True)
                report.update(
                    model=args.model, role=args.host, steps=steps, rule=args.rule, freeform=args.freeform
                )
                (args.out / (args.host + "-" + args.rule + ".json")).write_text(
                    json.dumps(report, ensure_ascii=False, indent=2), encoding="utf8"
                )
        print("PASS", args.host, args.rule, "real" if args.model else "dry")
    finally:
        site.doCleanups()


if __name__ == "__main__":
    main()
