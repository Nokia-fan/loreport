"""Real model optional. Confirmed player actions with an unprompted action choice."""

import argparse
import json
from pathlib import Path
import secrets

import encounter_probe as probe
from bridge import client, wake_transports as wake
from integrations import mcp_stdio
from test_encounters import pair


def exercise(site, args):
    dnd = args.rule == "dnd"
    url = "/api/rooms/" + site.room_id

    def view():
        return site.browser.api(url)

    pl = probe.Player(site.browser.base)
    pl.api("/api/register", dict(name="比试对手", password=secrets.token_hex(18)))
    pl.api("/api/join", dict(invite=view()["invite"]))
    guest = pl.api(url)["me"]["id"]
    site.human("room.settings", dict(ruleset=args.rule))
    site.human("game.card_create", dict(id=site.seat, seat=site.seat, name="斥候"))
    site.human("game.card_create", dict(id=guest, seat=guest, name="对手青"))
    if dnd:
        actions = [
            dict(name="复苏", kind="heal", check="none", range=30, formula="1d8+3"),
            dict(
                name="弩箭",
                kind="damage",
                check="dnd",
                attribute="射击",
                range=60,
                formula="1d6",
            ),
            dict(
                name="赤焰",
                kind="damage",
                check="save",
                area=dict(shape="radius", size=1),
                attribute="敏捷豁免",
                dc=17,
                onSave="half",
                resource="法力",
                cost=1,
                range=60,
                formula="4d6",
            ),
        ]
        brief = (
            "你的目标是用一个动作同时伤害对手青和对手紫，不能伤及自己，也不要结束回合。"
        )
        memo = "我会用弩箭射单个敌人，赤焰是爆炸法术，消耗1法力，每格5尺，半径5尺，敏捷豁免成功则减半。复苏用来治疗。"
        stats = {"HP": 60, "HP_MAX": 60, "射击": 8, "法力": 3}
        resource = "法力"
        pl.action(site.room_id, "game.encounter_auto", dict(enabled=False))
    else:
        actions = [
            dict(name="敷药", kind="heal", check="none", formula="1d3", range=1),
            dict(
                name="远潮短枪",
                kind="damage",
                check="coc",
                attribute="射击",
                bonus=-1,
                resource="弹药",
                cost=1,
                range=15,
                formula="1d10+2",
            ),
            dict(
                name="干扰匣",
                kind="control",
                check="manual",
                range=10,
                notes="核对电磁干扰",
            ),
        ]
        brief = "请用你的远程武器对对手青射击一次。不要做第二件事，先别结束回合。"
        memo = "我有一把远潮短枪和医疗包。射击技能 67%，这次逆光有一颗惩罚骰，开火花一发弹药，命中造成1d10+2。"
        stats = {"HP": 60, "HP_MAX": 60, "射击": 67, "弹药": 3}
        resource = "弹药"
    site.human("game.import", dict(card=site.seat, text="背景：" + memo))
    other = {"HP": 60, "HP_MAX": 60, "AC": 12, "敏捷豁免": 3}
    draft = site.human(
        "game.encounter_prepare",
        dict(
            version=1,
            name="对练",
            map=dict(
                name="训练场",
                version=1,
                rows=["......."] * 4,
                scale=5 if dnd else 1,
                unit="尺" if dnd else "米",
                fog=False,
            ),
            units=[
                dict(
                    card=site.seat,
                    supplement=stats,
                    actions=actions,
                    at="A2",
                    score=20,
                    side="party",
                ),
                dict(
                    card=guest,
                    supplement=other,
                    actions=[],
                    at="E2",
                    score=15,
                    side="hostile",
                ),
                dict(
                    name="对手紫",
                    core=other,
                    actions=[],
                    at="E3",
                    score=10,
                    side="hostile",
                ),
            ],
        ),
    )
    site.human("game.encounter_confirm", pair(draft))
    site.human("game.mode", dict(mode="combat"))
    site.human("chat.send", dict(channel="ic", text=brief))
    site.human("game.next", {})
    adapter = client.FileAdapter(site.root / "exchange", strict_access=True)
    config = (
        wake.preflight(dict(agent="codex", model=args.model, executable=args.codex_bin))
        if args.model
        else {}
    )
    config["_continuity"] = wake.CodexContinuity()

    def sync():
        client.process_once(
            site.server, site.memory, adapter, site.owner["id"], site.policy
        )

    steps = []
    sync()
    for _ in range(client.MAX_STEPS):
        turn = mcp_stdio.next_wake(adapter.root)
        context = json.loads(wake._prompt(turn, omit_trigger=True))["context"]
        active = context["encounter"]["active"]
        assert len(active["actors"]) == 1
        if not args.model:
            return
        with client.heartbeat_keepalive(site.server):
            answer = wake.dispatch(config, turn)
        ops = answer.get("intents", [])
        steps.extend(ops)
        print(
            "actions",
            [
                (
                    i.get("op"),
                    i.get("data", {}).get("action"),
                    i.get("data", {}).get("to"),
                )
                for i in ops
            ],
            flush=True,
        )
        mcp_stdio.tool(
            adapter.root, "reply", dict(answer, key=turn["key"]), require_live=True
        )
        config["_continuity"].queued(turn)
        sync()
        if not site.server.state()["jobs"]:
            break
        sync()
    assert not site.server.state()["jobs"]
    assert [i["op"] for i in steps] == ["game.encounter_act"]
    assert steps[0]["data"]["action"] == (2 if dnd else 1)
    g = view()["game"]
    if dnd:
        assert g["encounters"]["active"]["waiting"] and not g["ended"]
        (req,) = pl.api(url)["game"]["encounters"]["rollRequests"]
        assert req["kind"] == "save"
        assert (
            len(g["rolls"]) == 1 and [c["core"]["HP"] for c in g["cards"]] == [60] * 3
        )
        pl.action(site.room_id, "game.encounter_roll", dict(id=req["id"]))
        g = view()["game"]
        assert len(g["rolls"]) == 3
        assert sum(1 for r in g["rolls"] if r["expression"] == "4d6") == 1
        for row in g["cards"]:
            if row["id"] == site.seat:
                assert row["core"]["HP"] == 60
            else:
                save = next(r for r in g["rolls"] if r["card"] == row["id"])
                assert row["core"]["HP"] == 60 - g["rolls"][-1]["total"] // (
                    2 if save["total"] >= 17 else 1
                )
    else:
        assert 1 <= len(g["rolls"]) <= 2 and g["rolls"][0]["detail"][0]["bonus"] == -1
        assert g["rolls"][0]["target"] == 67
    assert not g["ended"] and all(r["autoSettled"] for r in g["rolls"])
    assert not g["encounters"]["active"]["waiting"]
    assert next(c["core"][resource] for c in g["cards"] if c["id"] == site.seat) == 2
    result = dict(
        system=args.rule,
        model=args.model,
        action=actions[steps[0]["data"]["action"]]["name"],
        dice=[dict(formula=r["expression"], result=r["total"]) for r in g["rolls"]],
        hp=[c["core"]["HP"] for c in g["cards"]],
        remaining=2,
        ended=False,
        humanPrompt=dnd,
    )
    print("PASS", json.dumps(result, ensure_ascii=False))
    if args.out:
        args.out.mkdir(exist_ok=True, parents=True)
        (args.out / ("player-" + args.rule + ".json")).write_text(
            json.dumps(result, ensure_ascii=False, indent=2), encoding="utf8"
        )


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--rule", choices=["dnd", "coc"], required=True)
    parser.add_argument(
        "--model", help="Only specify with permission for real Codex inference"
    )
    parser.add_argument("--codex-bin")
    parser.add_argument("--out", type=Path)
    args = parser.parse_args()
    site = probe.LiveBridgeTests()
    try:
        site.setUp()
        exercise(site, args)
    finally:
        site.doCleanups()
