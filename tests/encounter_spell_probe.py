"""Opt-in real Codex test for free-form rules, consent, and compound initiative."""

import argparse
import base64
import json
from pathlib import Path
import secrets
from unittest.mock import patch

import encounter_probe as probe
from storage import load_room


def setup(site, host):
    path = "/api/rooms/" + site.room_id
    guest = probe.Player(site.browser.base)
    guest.api("/api/register", {"name": "巡林客", "password": secrets.token_hex(16)})
    guest.api("/api/join", {"invite": site.browser.api(path)["invite"]})
    sid = guest.api(path)["me"]["id"]
    site.human("room.settings", {"ruleset": "dnd", "cardApproval": False})
    site.human("game.card_create", {"id": sid, "seat": sid, "name": "阿梨"})
    prose = (
        "背景：阿梨 HP 剩下 33，上限 40，AC 是 17。我的先攻总加值 +9，本场先攻有优势且精灵恩典已经生效，"
        "先攻额外加 1d8，我还没投过。本场我的敏捷豁免加值 +4，法术攻击加值 +7，法术豁免难度 17，余下法力 5 点。"
        "我只有以下四个动作，每个都是一个动作，每次均消耗 1 法力。"
        "雾针是一支法术箭，射程 60 尺，法术攻击对 AC，额外加 1d4 命中，命中伤害 2d6+1d8+3。"
        "职业能力「凝时」不是法术，60 尺单体，不大于大型（边长两格）。目标体质豁免难度 15，"
        "失败失能且不能移动，直到阿梨下一回合结束或目标受到伤害，二者以先到者为准。"
        "法术「缚丝」在射程 60 尺内创造边长 10 尺的方形蛛网，需要专注，至多 10 轮，困难地形，"
        "进入或在其中开始回合做敏捷豁免，失败束缚。"
        "法术「焰团」射程 90 尺，选一点，半径 10 尺内每个生物敏捷豁免，6d6 点伤害，成功减半。"
    )
    site.human("game.import", {"card": sid, "text": prose})
    assert not guest.api(path)["game"]["cards"][0]["core"]
    name = "河口" + secrets.token_hex(2).upper()
    module = (
        f"战斗名为涨潮，公开地图的名字是{name}。水平六格，垂直四格，每格五尺，不开迷雾，"
        "只有最左上角有一格石墙，其余是空地。阿梨在 A2，对面唯一的木甲人在 E2，木甲人已投出先攻 5。"
        "木甲人 HP 和上限都是 60，AC 15，体质豁免加值 +2，敏捷豁免加值 +1。没有主动能力。"
    )
    site.browser.api(
        path + "/library/import",
        {
            "version": "0",
            "files": [
                dict(
                    path="遭遇/河口.md",
                    base64=base64.b64encode(module.encode()).decode(),
                )
            ],
        },
    )
    marker = "未选中" + secrets.token_hex(5)
    site.human("game.card_create", {"name": marker})
    if host == "kp":
        site.human("seat.update", dict(seat=site.seat, role="kp"))
        site.human("seat.update", dict(seat=site.kp, role="pl"))
    guest.action(site.room_id, "game.encounter_auto", {"enabled": False})
    brief = "请照资料库的河口遭遇和阿梨卡上的本场规则整理可直接跑的战斗模板。"
    return dict(
        url=path,
        sid=sid,
        guest=guest,
        marker=marker,
        name=name,
        rule="dnd",
        request=dict(
            host=site.seat if host == "kp" else "helper", cards=[sid], brief=brief
        ),
    )


def verify(site, ctx, args):
    path = ctx["url"]
    player = ctx["guest"]

    def view(who=None):
        return (who or site.browser).api(path)

    before = view()
    with site.app.db.transaction(False) as con:
        room = load_room(con, site.room_id)
        (draft,) = list(room["game"]["encounters"]["drafts"].values())
    assert not before["scenes"]["items"]
    assert not any(e.get("channel") == "ic" for e in before["events"])
    assert (
        draft["map"]["name"] == ctx["name"]
        and draft["map"]["rows"] == ["#....."] + ["......"] * 3
    )
    hero = next(u for u in draft["units"] if u.get("card") == ctx["sid"])
    npc = next(u for u in draft["units"] if not u.get("card"))
    print("model", json.dumps(dict(hero=hero, npc=npc), ensure_ascii=False), flush=True)
    assert hero["at"] == "A2" and npc["at"] == "E2" and npc["score"] == 5
    assert hero["score"] is None and hero["supplement"][hero["initiative"]["key"]] == 9
    assert hero["initiativeRoll"] == dict(advantage="advantage", adjustment="+1d8")
    acts = hero["actions"]
    assert len(acts) == 4 and all(
        not a.get("manual")
        and a["cost"] == 1
        and hero["supplement"][a["resource"]] == 5
        for a in acts
    )

    def action(name):
        return next(a for a in acts if name in a["name"])

    def dc(a):
        return a.get("dc") or hero["supplement"][a["dcKey"]]

    bolt, stun, web, blast = map(action, ("雾针", "凝时", "缚丝", "焰团"))
    assert (
        bolt["formula"] == "2d6+1d8+3"
        and bolt["adjustment"] == "+1d4"
        and hero["supplement"][bolt["attribute"]] == 7
    )
    assert (
        dc(stun) == 15
        and stun["effect"]["type"] == "stasis"
        and stun["effect"]["maxSize"] == 2
    )
    assert stun["effect"]["until"] == "sourceEnd" and stun["effect"]["breakOnDamage"]
    assert dc(web) == dc(blast) == 17 and web["area"] == dict(shape="square", size=2)
    assert (
        web["effect"]["type"] == "web"
        and web["effect"]["rounds"] == 10
        and web["effect"]["concentration"]
    )
    assert (
        blast["area"] == dict(shape="radius", size=2)
        and blast["onSave"] == "half"
        and blast["formula"] == "6d6"
    )
    assert npc["core"][blast["attribute"]] == npc["core"][web["attribute"]] == 1
    assert npc["core"][stun["attribute"]] == 2
    pair = dict(id=draft["id"], revision=draft["revision"])
    if args.host == "kp":
        owner = before["game"]["encounters"]
        guest = view(player)["game"]["encounters"]
        assert "drafts" not in owner and not owner["reviews"][0]["cards"]
        assert (
            "map" not in guest["reviews"][0] and len(guest["reviews"][0]["cards"]) == 1
        )
        v = player.action(
            site.room_id,
            "game.encounter_review",
            dict(pair, part="cards", decision="accept"),
        )
        assert v["status"] == "waiting" and not view()["scenes"]["items"]
        status = site.human(
            "game.encounter_review", dict(pair, part="map", decision="accept")
        )
    else:
        status = site.human("game.encounter_confirm", pair)
    assert status["status"] == "waiting" and not view()["scenes"]["items"]
    (req,) = view(player)["game"]["encounters"]["rollRequests"]
    with patch("game.secrets.randbelow", side_effect=[2, 15, 4]):
        receipt = player.action(site.room_id, "game.encounter_roll", {"id": req["id"]})
    assert receipt["status"] == "confirmed" and view()["game"]["mode"] == "free"
    assert view()["game"]["initiative"][0]["score"] == 30
    assert len(view()["scenes"]["items"]) == 1
    out = dict(
        host=args.host,
        initiative=30,
        approved=True,
        mapping=acts,
        source="synthetic",
        mapRows=draft["map"]["rows"],
    )
    if args.host != "kp":
        site.human("game.mode", {"mode": "combat"})
        site.human("game.next", {})
        active = view(player)["game"]["encounters"]["active"]
        cmd = dict(
            id=active["id"],
            scene=active["scene"],
            actor=active["current"],
            to="E2",
            turn=active["turn"],
            action=acts.index(blast),
        )
        with patch("game.secrets.randbelow", side_effect=[15, 0, 1, 2, 3, 4, 5]):
            assert (
                player.action(site.room_id, "game.encounter_act", cmd)["status"]
                == "waiting"
            )
            (req,) = view(player)["game"]["encounters"]["rollRequests"]
            assert req["kind"] == "damage"
            player.action(site.room_id, "game.encounter_roll", {"id": req["id"]})
        cards = view()["game"]["cards"]
        npc_card = next(c for c in cards if c["npc"])
        assert npc_card["core"]["HP"] == 50
        out["hp"] = 50
        assert (
            next(c for c in cards if c["id"] == ctx["sid"])["core"][blast["resource"]]
            == 4
        )
    return out


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--host", choices=["kp", "helper", "subhelper"], required=True)
    parser.add_argument(
        "--model", help="Only specify with permission for real Codex inference"
    )
    parser.add_argument("--codex-bin")
    parser.add_argument("--out", type=Path)
    args = parser.parse_args()
    site = probe.LiveBridgeTests()
    try:
        site.setUp()
        ctx = setup(site, args.host)
        run = probe.ask_bot if args.host == "kp" else probe.ask_helper
        steps = run(site, ctx, args)
        if args.model:
            out = verify(site, ctx, args)
            out.update(model=args.model, steps=steps)
            print("verified", json.dumps(out, ensure_ascii=False))
            if args.out:
                args.out.mkdir(exist_ok=True, parents=True)
                (args.out / (args.host + "-spell.json")).write_text(
                    json.dumps(out, ensure_ascii=False, indent=2), encoding="utf8"
                )
    finally:
        site.doCleanups()
