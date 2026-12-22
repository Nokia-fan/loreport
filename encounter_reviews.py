"""Approval of AI-only tables. The reviewer never inherits GM visibility or actions."""

import copy

import game
import tactical


def fallback(room):
    from encounters import manages

    seats = room["seats"].values()
    return any(s["kind"] == "ai" and s["role"] == "kp" for s in seats) and not any(
        s["kind"] == "human" and manages(s) for s in seats
    )


def owner(room, seat):
    return (
        seat
        and seat["kind"] == "human"
        and seat.get("owner") == room["owner"]
        and seat["role"] != "observer"
        and fallback(room)
    )


def voters(room, draft):
    """Seat and user must both match. One person can review several own cards."""
    result = {}
    for row in draft["units"]:
        card = room["game"]["cards"].get(row.get("card"))
        if not card or card.get("npc"):
            continue
        member = room["seats"].get(card.get("seat"))
        if member and member["kind"] == "human":
            result[member["id"]] = member["owner"]
    return result


def assign(room, draft):
    if fallback(room):
        for row in draft["units"]:
            card = room["game"]["cards"].get(row.get("card"))
            if card and game._hidden_card(room["game"], card):
                row["hidden"] = True
        draft["_review"] = {
            "owner": room["owner"],
            "players": voters(room, draft),
            "approved": [],
            "map": False,
        }


def _blocked(room, draft):
    from encounters import manages
    from room import room_ruleset

    policy, state = draft["_review"], room["game"]
    author = room["seats"].get(draft["_by"])
    if room["settings"].get("frozen") or room.get("archived"):
        return "房间已暂停，暂不能确认。"
    if (
        policy.get("invalid")
        or not manages(author)
        or author.get("kind") != "ai"
        or room_ruleset(room) != draft["_ruleset"]
        or room["owner"] != policy["owner"]
        or voters(room, draft) != policy["players"]
        or any(
            room["seats"][sid].get("role") == "observer" for sid in policy["players"]
        )
        or not any(owner(room, s) for s in room["seats"].values())
        or any(
            not row["hidden"]
            and (card := state["cards"].get(row.get("card")))
            and game._hidden_card(state, card)
            for row in draft["units"]
        )
    ):
        return "席位、房主或规则已变化，请重新生成。"
    if any(
        cid not in state["cards"]
        or game.card_snapshot_digest(state["cards"][cid]) != stamp
        for cid, stamp in draft["_cards"].items()
    ):
        return "参战卡片已变化，请打回重做。"
    if any(
        row["score"] is None and not row.get("initiative") for row in draft["units"]
    ):
        return "有单位缺少先攻依据，请打回并提供数值。"
    if (
        state["mode"] == "combat"
        or state.get("collecting")
        or state["encounters"].get("active", {}).get("pending")
    ):
        return "需先完成当前战斗、先攻收集和待裁定事项。"


def _public_map(room, seat, draft):
    spec = draft["map"]
    board = {
        k: copy.deepcopy(spec[k])
        for k in ("version", "theme", "rows", "legend", "diagonal")
    }
    step = 1000 / max(len(board["rows"]), len(board["rows"][0]))
    scene = dict(
        id="review-" + draft["id"],
        kind="map",
        name=spec["name"],
        grid="square",
        grid_size=step,
        visibility="all",
        fog=spec["fog"],
        scale=spec["scale"],
        unit=spec["unit"],
        tactical=board,
        tokens=[],
        effects=[],
        reveals=[],
        covers=[],
    )
    own_cells = set()
    for row in draft["units"]:
        card = room["game"]["cards"].get(row.get("card"))
        mine = card and not card.get("npc") and card.get("seat") == seat["id"]
        if (
            row.get("hidden")
            or (spec["fog"] and not mine)
            or (card and game._hidden_card(room["game"], card))
        ):
            continue
        token = {k: row[k] for k in ("at", "name", "side", "size", "art")}
        pos = tactical.parse(token["at"])
        if mine:
            own_cells.update(tactical.squares(pos, token["size"]))
        token.update(id="p" + str(len(scene["tokens"])), **tactical.center(scene, pos))
        scene["tokens"].append(token)
    if spec["fog"]:
        scene["tactical"] = tactical.project(scene, lambda pos: pos in own_cells)
        if board["theme"].startswith("room:"):
            scene["tactical"]["theme"] = "hall"
    return scene


def project(room, seat):
    result = []
    if seat["kind"] != "human" or seat["role"] == "observer" or not fallback(room):
        return result
    for draft in room.get("game", {}).get("encounters", {}).get("drafts", {}).values():
        review = draft.get("_review")
        if not review:
            continue
        mine = (
            seat["id"] in review["players"]
            and review["players"][seat["id"]] == seat["owner"]
        )
        map_owner = room["owner"] == seat["owner"] == review["owner"]
        if not mine and not map_owner:
            continue
        row = dict(
            id=draft["id"],
            revision=draft["revision"],
            title=draft["map"]["name"],
            unit=draft["map"]["unit"],
            cards=[],
            playersTotal=len(review["players"]),
            playersApproved=len(review["approved"]),
            mapApproved=review["map"],
            cardsApproved=seat["id"] in review["approved"],
        )
        if blocked := _blocked(room, draft):
            row["blocked"] = blocked
        if mine:
            for unit in draft["units"]:
                card = room["game"]["cards"].get(unit.get("card"))
                if card and not card.get("npc") and card.get("seat") == seat["id"]:
                    row["cards"].append(
                        copy.deepcopy(
                            {
                                k: unit[k]
                                for k in (
                                    "card",
                                    "name",
                                    "score",
                                    "initiative",
                                    "initiativeRoll",
                                    "actions",
                                    "supplement",
                                )
                                if k in unit
                            }
                        )
                    )
        if map_owner:
            row["map"] = _public_map(room, seat, draft)
        result.append(row)
    return result


def decide(room, seat, data, plans, ruleset, emit):
    from encounters import _deploy, _id, _require, _text

    _require(
        seat["kind"] == "human" and seat["role"] != "observer" and fallback(room),
        "有真人主持时由真人主持核对，AI 不能代人确认",
    )
    tactical.fields(data, {"id", "revision", "part", "decision", "reason"}, "复查")
    draft = plans["drafts"].get(_id(data))
    if (
        not draft
        or draft["revision"] != _id(data, "revision")
        or not draft.get("_review")
    ):
        raise ValueError("草案已更新或已处理")
    policy = draft["_review"]
    part = data.get("part")
    if part == "map":
        _require(
            seat["owner"] == policy["owner"] == room["owner"],
            "仅当前房主可复查公开地图",
        )
    elif part == "cards":
        _require(
            policy["players"].get(seat["id"]) == seat["owner"], "只能复查本人的参战卡"
        )
    else:
        raise ValueError("复查项目无效")
    if data.get("decision") == "reject":
        reason = _text(data.get("reason", ""), 400, optional=True)
        if reason:
            plans.setdefault("feedback", {})[draft["_by"]] = dict(
                cards=list(draft["_cards"]), part=part, reason=reason
            )
        del plans["drafts"][draft["id"]]
        emit("战斗模板已打回，需重新生成和复查。")
        return {"status": "rejected"}
    if data.get("decision") != "accept":
        raise ValueError("请选择确认或打回")
    if blocked := _blocked(room, draft):
        raise ValueError(blocked)
    if part == "map":
        if policy["map"]:
            raise ValueError("已确认本次公开地图")
        policy["map"] = True
    else:
        if seat["id"] in policy["approved"]:
            raise ValueError("已确认本人参战卡")
        policy["approved"].append(seat["id"])
    if policy["map"] and set(policy["approved"]) == set(policy["players"]):
        return _deploy(room, room["seats"][draft["_by"]], draft, plans, ruleset, emit)
    return {"status": "waiting"}
