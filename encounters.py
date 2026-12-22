"""Room-local encounter proposals, approved battlefields and turn-bound execution."""

import copy
import json
import time

import battle_effects
import battle_rules
import encounter_runtime as runtime
import encounter_reviews as reviews
import game
import scenes
import scheduler
import tactical
from storage import encode, uid


MAX_PLANS = 12
MAX_DRAFT_BYTES = 128 * 1024
MAX_ROSTER = 32
ACTION_SECTION = "战棋动作"
OPS = {
    "game.encounter_" + op
    for op in (
        "request",
        "cancel",
        "prepare",
        "confirm",
        "discard",
        "act",
        "rule",
        "review",
        "auto",
        "roll",
        "abort",
        "remove_effect",
    )
}


def manages(seat):
    return seat and (
        seat.get("role") == "kp"
        or (
            seat.get("role") == "assistant"
            and {"map", "combat", "cards"} <= set(seat.get("permissions", []))
        )
    )


def _room_owner(room, seat):
    return bool(
        seat
        and seat.get("kind") == "human"
        and seat.get("role") != "observer"
        and seat.get("owner") == room["owner"]
    )


def _ai_keeper(seat):
    return seat.get("kind") == "ai" and seat.get("role") == "kp"


def _auto_cleanup(room):
    return not room["settings"].get("frozen") and any(
        _ai_keeper(s) for s in room["seats"].values()
    )


def _inactive(plans):
    # The stored JSON object preserves confirmation order, including old rooms.
    current = plans.get("active", {}).get("id")
    return [t for t in plans["templates"].values() if t["id"] != current]


def _replacement(room, plans):
    if len(plans["templates"]) < MAX_PLANS:
        return None
    idle = _inactive(plans)
    if _auto_cleanup(room) and idle:
        return idle[0]["id"]
    raise ValueError(f"已保存 {MAX_PLANS} 份模板，请房主或真人主持先清理一份闲置模板")


def _storage_view(room, seat, plans, maps):
    """Grant maintenance separately from permission to inspect saved contents."""
    if not plans.get("templates") or room.get("archived"):
        return
    if seat["kind"] != "human" or not (manages(seat) or _room_owner(room, seat)):
        return
    info = dict(
        count=len(plans["templates"]), limit=MAX_PLANS, automatic=_auto_cleanup(room)
    )
    if not manages(seat):
        # A template name, full map and monster roster can contain GM secrets.
        public = {
            s["id"]: s["name"]
            for s in maps.get("items", [])
            if s.get("visibility") == "all"
        }
        info["inactive"] = [
            dict(
                id=t["id"],
                revision=t["revision"],
                **({"savedAt": t["_savedAt"]} if "_savedAt" in t else {}),
                **(
                    {"sceneName": public[t["_scene"]]}
                    if t.get("_scene") in public
                    else {}
                ),
            )
            for t in _inactive(plans)
        ]
    return info


def is_cleanup_message(seat, text):
    """Match only the dedicated instruction, never quoted or incidental prose."""
    if not _ai_keeper(seat) or not isinstance(text, str):
        return False
    text = (
        text.strip()
        .replace("＠", "@", 1)
        .removeprefix("@" + seat.get("name", ""))
        .strip()
    )
    return text.rstrip("。！!") in ("清理旧模板", "请清理旧模板")


def cleanup_order(room, seat, event):
    """Pin the oldest eligible template when the owner asks, then recheck on delivery."""
    if (
        event.get("channel") != "ic"
        or type(event.get("id")) is not int
        or seat.get("draft")
        or not is_cleanup_message(seat, event.get("text"))
    ):
        return
    if not _room_owner(room, room["seats"].get(event.get("seat"))):
        return
    state = room.get("game", {})
    plans = state.get("encounters", {})
    if (
        room["settings"].get("frozen")
        or state.get("mode") != "free"
        or plans.get("starting")
        or len(plans.get("templates", {})) < MAX_PLANS
    ):
        return
    if idle := _inactive(plans):
        return {k: idle[0][k] for k in ("id", "revision")}


def _require(value, message="需要地图、战斗和角色卡管理权限"):
    if not value:
        raise PermissionError(message)


def _text(value, limit, *, optional=False):
    if (
        not isinstance(value, str)
        or len(value) > limit
        or (not optional and not value.strip())
    ):
        raise ValueError("战斗模板文本缺失或过长")
    return value.strip()


def _id(data, key="id"):
    return _text(data.get(key), 128)


def _stamp(card):
    return game.card_snapshot_digest(card)


def _card(state, cid):
    card = state["cards"].get(cid)
    if not card:
        raise ValueError("角色卡已变更或不在本团，请重新选择")
    return card


def _layout(room, data):
    if ("scene" in data) == ("map" in data):
        raise ValueError("请指定一张战棋地图或提供一份地形")
    if "scene" in data:
        scene = scenes._scene(room, _id(data, "scene"))
        _require(
            "tactical" in scene and scene.get("visibility") == "all",
            "只能复用本团公开战棋的地形",
        )
        spec = {
            **scene["tactical"],
            **{k: scene[k] for k in ("name", "scale", "unit", "fog")},
        }
    else:
        spec = data["map"]
    tactical.fields(
        spec, tactical.MAP_FIELDS - {"tokens", "activate", "visibility"}, "战斗地形"
    )
    board = tactical.build(spec, room.get("scenes", {}).get("artwork"))
    scale = spec.get("scale", 1)
    if type(scale) not in (int, float) or not 0.001 <= scale <= 100000:
        raise ValueError("请填有效的每格距离")
    return dict(
        board,
        name=_text(spec.get("name"), 100),
        scale=scale,
        unit=_text(spec.get("unit", "m"), 12),
        fog=spec.get("fog", True),
    )


def _mark_request(room, seat, payload, plans, con):
    import helpers
    import room as rooms

    tactical.fields(payload, {"cards", "brief", "host", "scene"}, "建模请求")
    _require(
        rooms.human(seat) and not room["settings"].get("frozen"),
        "仅真人主持能发起未冻结战役的建模请求",
    )
    host = _id(payload, "host")
    helper_id = host.removeprefix("helper:") if host.startswith("helper:") else None
    if helper_id is not None:
        host = "helper"
    if host != "helper":
        ai = room["seats"].get(host)
        _require(
            manages(ai) and ai.get("kind") == "ai", "目标 AI 没有制作战斗模板的权限"
        )
        _require(rooms._ai_online(con, room["id"], ai), "请先启动该 AI 的桥接")
    cards = payload.get("cards", [])
    if (
        not isinstance(cards, list)
        or len(cards) > MAX_ROSTER
        or any(not isinstance(cid, str) or not cid or len(cid) > 128 for cid in cards)
        or len(set(cards)) != len(cards)
    ):
        raise ValueError("请选择不重复的本团角色卡，最多 32 张")
    if not manages(seat):
        _require(
            host != "helper" and reviews.owner(room, seat),
            "仅无真人主持时的房主可发起复查申请",
        )
        _require(
            all(
                cid in room["game"]["cards"] and not room["game"]["cards"][cid]["npc"]
                for cid in cards
            ),
            "房主申请只能选择本团公开的玩家卡",
        )
    request = dict(
        id=uid(),
        host=host,
        owner=seat["id"],
        cards=cards,
        brief=_text(payload.get("brief", ""), 2000, optional=True),
    )
    if "scene" in payload:
        _layout(room, payload)
        request["scene"] = payload["scene"]
    request["_cards"] = {cid: _stamp(_card(room["game"], cid)) for cid in cards}
    feedback = plans.get("feedback", {}).get(host)
    if feedback and set(feedback["cards"]) == set(cards):
        request["_feedback"] = feedback["reason"]
        del plans["feedback"][host]
    if host == "helper":
        choices = [
            r
            for r in helpers.designers(con, room, seat, cards)
            if helper_id is None or r["id"] == helper_id
        ]
        _require(choices, "请给同一个辅助 AI 授权战斗模板制作及全部所选卡片")
        if len(choices) != 1:
            raise ValueError("请指定一个辅助 AI")
        request["_helper"] = choices[0]["id"]
        request["helperName"] = choices[0]["name"]
    if len(plans["requests"]) >= MAX_PLANS:
        raise ValueError("待处理请求过多，请先取消过期请求")
    if host != "helper":
        request["_job"] = scheduler.wake_encounter(room, seat, host, request["id"])
    plans["requests"][request["id"]] = request
    return {"id": request["id"], "status": "requested"}


def _check_cards(room, stamps):
    if any(_stamp(_card(room["game"], cid)) != v for cid, v in stamps.items()):
        raise ValueError("角色卡已修改，请按最新卡片重新制作模板")


def _initiative(core, ruleset):
    keys = {key.casefold(): key for key in core}
    if ruleset == "dnd":
        for name in ("先攻", "先攻加值", "先攻调整值", "initiative", "敏捷调整值"):
            if name in keys:
                return {"key": keys[name], "mode": "modifier"}
    for name in ("敏捷", "dex", "dexterity"):
        if name in keys:
            return {"key": keys[name], "mode": "score" if ruleset == "dnd" else "value"}


def _unit(room, raw, ruleset, stamps):
    tactical.fields(
        raw,
        {
            "card",
            "name",
            "core",
            "supplement",
            "at",
            "size",
            "side",
            "art",
            "hidden",
            "score",
            "actions",
            "initiativeRoll",
        },
        "战斗单位",
    )
    if (raw.get("score") is not None and type(raw["score"]) is not int) or type(
        raw.get("hidden", False)
    ) is not bool:
        raise ValueError("先攻应填整数或留空，隐藏设置为布尔值")
    row = {
        "score": game._num(raw["score"]) if raw.get("score") is not None else None,
        "hidden": raw.get("hidden", False),
    }
    actions = raw.get("actions", [])
    if "card" in raw:
        cid = _id(raw, "card")
        card = _card(room["game"], cid)
        if (
            cid in stamps
            or "core" in raw
            or ("name" in raw and raw["name"] != card["name"])
        ):
            raise ValueError("不得重复绑定、改名或覆盖参战角色卡")
        if row["hidden"] and not card.get("npc"):
            raise ValueError("玩家角色不能作为隐藏 NPC 部署")
        if not card.get("npc") and card.get("seat") not in room["seats"]:
            raise ValueError("参战玩家卡尚未绑定本团席位")
        stamps[cid] = _stamp(card)
        row.update(card=cid, name=card["name"])
        # Free-form imports sometimes have no numeric layer. Show any additions
        # explicitly at approval, never replace existing values or edit a vault.
        supplement = game.health_supplement(
            card, game.validate_core(raw.get("supplement", {}))
        )
        core = {**card["core"], **supplement}
        if supplement:
            if (
                len(supplement) > 40
                or len(core) > 200
                or len({k.casefold() for k in core})
                != len(card["core"]) + len(supplement)
            ):
                raise ValueError("只能补录缺失的数值，禁止覆盖原有字段")
            row["supplement"] = supplement
        if "actions" not in raw and ACTION_SECTION in card["archive"]:
            try:
                actions = json.loads(card["archive"][ACTION_SECTION])
            except (ValueError, RecursionError):
                raise ValueError(
                    "卡上战棋动作格式无效，请在草案中补全或选择人工裁定"
                ) from None
    else:
        if "supplement" in raw:
            raise ValueError("临时 NPC 请使用 core 填写数值")
        row.update(
            name=_text(raw.get("name"), 80),
            core=game.validate_core(raw.get("core", {})),
        )
        core = row["core"]
    if row["score"] is None:
        row["initiative"] = _initiative(core, ruleset)
    if "initiativeRoll" in raw:
        if ruleset != "dnd" or row["score"] is not None:
            raise ValueError("仅待投的 D&D 先攻可设置优势和额外调整")
        row["initiativeRoll"] = battle_rules.initiative_spec(raw["initiativeRoll"])
    if row.get("initiative") and ruleset == "dnd":
        battle_rules.initiative_request(
            dict(name=row["name"], core=core), row, validate=True
        )
    row["actions"] = battle_rules.normalize_actions(actions, ruleset)
    row.update(
        at=tactical.label(tactical.parse(raw.get("at"))),
        size=raw.get("size", 1),
        art=raw.get("art", "pin"),
        side=raw.get("side", "neutral"),
    )
    return row


def _validate_placement(room, layout, units):
    assets = room.get("scenes", {}).get("artwork")
    board = tactical.build(layout, assets)
    arena = {
        "tactical": board,
        "tokens": [],
        "grid_size": 1000 / max(len(board["rows"]), len(board["rows"][0])),
    }
    for unit in units:
        item = {"initiative": None}
        tactical.place(arena, unit, None, item, assets)
        arena["tokens"].append(item)


def _prepare(room, seat, data, plans, ruleset, job):
    tactical.fields(
        data,
        {"version", "request", "name", "map", "scene", "units", "notes"},
        "战斗模板",
    )
    raw = data.get("units")
    if (
        type(data.get("version")) is not int
        or data["version"] != 1
        or not isinstance(raw, list)
        or not 1 <= len(raw) <= MAX_ROSTER
    ):
        raise ValueError("战斗模板须为版本 1，含 1 至 32 个单位")
    if (
        len(encode(data).encode()) > MAX_DRAFT_BYTES
        or len(plans["drafts"]) >= MAX_PLANS
    ):
        raise ValueError("草案过多或内容过大，请删去旧草案或精简本次遭遇")
    request = None
    if "request" in data:
        _require(not room["settings"].get("frozen"), "AI 已冻结")
        request = plans["requests"].get(_id(data, "request"))
        requester = room["seats"].get(request["owner"]) if request else None
        _require(
            request and (manages(requester) or reviews.owner(room, requester)),
            "建模请求不存在或已失效",
        )
        if seat["kind"] == "ai":
            _require(
                request["host"] == seat["id"] and request.get("_job") == job,
                "请求不是交给当前 AI 的",
            )
        else:
            _require(
                request["host"] == "helper" and request["owner"] == seat["id"],
                "这不是本人的辅助 AI 请求",
            )
        _check_cards(room, request["_cards"])
        if request.get("scene") and request["scene"] != data.get("scene"):
            raise ValueError("请使用申请指定的地形")
    layout = _layout(room, data)
    stamps = {}
    units = [_unit(room, row, ruleset, stamps) for row in raw]
    if request and set(stamps) != set(request["cards"]):
        raise ValueError("请在模板中逐一绑定选中的本团角色卡，不要添加其他角色卡")
    _validate_placement(room, layout, units)
    draft = dict(
        id=uid(),
        revision=uid(),
        status="pending",
        version=1,
        name=_text(data.get("name"), 100),
        notes=_text(data.get("notes", ""), 2000, optional=True),
        map=layout,
        units=units,
        _cards=stamps,
        _ruleset=ruleset,
        _job=job,
        _by=seat["id"],
        _requested=bool(request),
    )
    if seat["kind"] == "ai":
        reviews.assign(room, draft)
    if len(encode(draft).encode()) > MAX_DRAFT_BYTES:
        raise ValueError("战斗模板超过 128 KiB，请只保留本次遭遇的相关能力")
    if request:
        del plans["requests"][request["id"]]
    plans["drafts"][draft["id"]] = draft
    return {k: draft[k] for k in ("id", "revision", "status")}


def _deploy(room, seat, draft, plans, ruleset, emit):
    state = room["game"]
    if state["mode"] == "combat" or state.get("collecting"):
        raise ValueError("请先结束当前战斗和先攻收集")
    if plans.get("active", {}).get("pending"):
        raise ValueError("请先处理上一场尚未裁定的动作")
    if draft["_ruleset"] != ruleset:
        raise ValueError("战役规则已变更，请重新制作")
    if any(r["score"] is None and not r.get("initiative") for r in draft["units"]):
        raise ValueError("有单位缺少先攻或敏捷依据，请编辑草案补充")
    _check_cards(room, draft["_cards"])
    # Recheck persisted drafts created before alias handling, before any dice.
    for row in draft["units"]:
        if extra := row.get("supplement"):
            if game.health_supplement(state["cards"][row["card"]], extra) != extra:
                raise ValueError("旧草案重复补录了生命值或上限，请按原卡重新制作")
    _validate_placement(room, draft["map"], draft["units"])
    replacement = _replacement(room, plans)
    scores = runtime.initiative(room, seat, draft, plans, emit)
    if scores is None:
        return {"id": draft["id"], "status": "waiting", "stage": "initiative"}
    # Prepare on detached sections, including all bindings. No partial map,
    # NPC or initiative edits can survive an invalid last item.
    staged = {
        **room,
        "game": copy.deepcopy(state),
        "scenes": copy.deepcopy(scenes._state(room)),
    }
    g = staged["game"]
    events = []

    def record(text, audience=None):
        events.append((text, audience))

    for old in g["initiative"]:
        old["active"] = False
    g.update(current=None, ended=False, proxy=None, reaction=None, round=0)
    for key in ("resumeSkip", "resumeAfter"):
        g.pop(key, None)
    pieces = []
    bindings = {}
    for index, row in enumerate(draft["units"]):
        cid = row.get("card")
        if not cid:
            cid = uid()
            game.apply(
                staged,
                seat,
                "game.card_create",
                dict(id=cid, npc=True, name=row["name"], seat=None),
                record,
            )
            g["cards"][cid]["core"] = dict(row["core"])
        card = g["cards"][cid]
        # An AI-only table has no human reviewer for an existing AI or NPC card.
        # Such new fields stay with this encounter and never alter the original.
        local = bool(
            seat["kind"] == "ai"
            and row.get("supplement")
            and (card["npc"] or card.get("seat") not in draft["_review"]["players"])
        )
        if row.get("supplement") and not local:
            game._change(
                staged,
                g,
                card,
                seat,
                {
                    "kind": "st_batch",
                    "entries": [
                        {"key": k, "value": v} for k, v in row["supplement"].items()
                    ],
                },
                record,
            )
        score = scores.get(cid, row["score"])
        if score is None:
            initiative = row["initiative"]
            if initiative["mode"] == "value":
                score = {**card["core"], **row.get("supplement", {})}[initiative["key"]]
            else:
                req = battle_rules.initiative_request(card, row)
                score = battle_rules.roll_initiative(staged, seat, card, req, record)
        unit = uid()
        owner = None if card["npc"] else card["seat"]
        game.apply(
            staged,
            seat,
            "game.unit",
            dict(
                id=unit,
                seat=owner,
                name=card["name"],
                card=cid,
                score=score,
                hidden=row["hidden"],
            ),
            lambda *args: None,
        )
        pieces.append(
            dict(initiative=unit, **{k: row[k] for k in ("at", "size", "side", "art")})
        )
        bindings[unit] = dict(
            card=cid,
            owner=owner,
            npc=card["npc"],
            index=index,
            archive=game.archive_hash(card["archive"]),
            **({"localCore": dict(row["supplement"])} if local else {}),
        )
    created = scenes.apply(
        staged,
        seat,
        "scene.tactical",
        dict(draft["map"], tokens=pieces, activate=True),
        record,
    )
    scene = scenes._scene(staged, created["id"])
    deployed = g["encounters"]
    plan = deployed["drafts"].pop(draft["id"])
    plan.update(
        status="confirmed",
        revision=uid(),
        _scene=scene["id"],
        _savedAt=int(time.time()),
    )
    catalog = deployed["templates"]
    if replacement:
        # Only the successfully staged board can replace a template. A pending
        # roll, aborted review or failed deployment must leave every copy intact.
        del catalog[replacement]
    catalog[plan["id"]] = plan
    deployed["active"] = dict(
        id=plan["id"],
        scene=scene["id"],
        turn=uid(),
        used={},
        pending=[],
        bindings={
            t["id"]: dict(bindings[t["initiative"]], unit=t["initiative"])
            for t in scene["tokens"]
        },
    )
    room.update(game=g, scenes=staged["scenes"])
    for text, audience in events:
        emit(text, audience)
    if replacement:
        emit("AI 主持已自动清理最早的一份闲置战斗模板，原场景、角色卡和骰点均已保留。")
    emit("战棋模板已确认，地图和先攻就绪。")
    return dict(id=plan["id"], status="confirmed", scene=scene["id"])


def rotate(room, *, reset=True):
    active = room.get("game", {}).get("encounters", {}).get("active")
    if active:
        # Invalidate UI/bridge commands at reaction boundaries without
        # restoring a spent main action when a temporary response ends.
        active["turn"] = uid()
        if reset:
            active["used"] = {}
            active["sequence"] = active["turn"]


def _binding(state, scene, active, token, units):
    ref = active["bindings"].get(token["id"])
    if not ref or token.get("initiative") != ref["unit"]:
        return
    unit = units.get(ref["unit"])
    card = state["cards"].get(ref["card"])
    if (
        unit
        and card
        and unit.get("card") == ref["card"]
        and unit.get("active")
        and unit.get("seat") == ref["owner"]
        and card["npc"] == ref["npc"]
        and (card["npc"] or card.get("seat") == ref["owner"])
    ):
        if ref.get("localCore"):
            local = game.health_supplement(card, ref["localCore"], live=True)
            card = dict(
                card,
                core={**local, **card["core"]},
                _localCore=ref["localCore"],
            )
        return ref, card


def _may_act(room, seat, scene, token, units, binding):
    state = room["game"]
    ref, card = binding
    unit = units[ref["unit"]]
    if state["mode"] != "combat" or state.get("ended") or state.get("proxy"):
        return False
    if card.get("npc"):
        return bool(
            manages(seat)
            and not unit.get("controller")
            and not token.get("seat")
            and not state.get("reaction")
            and state.get("current") == unit["id"]
        )
    return game._own(seat, card) and scenes._acting(room, seat, scene, token, units)


def _selected(active, state, units):
    reaction = state.get("reaction")
    for token, ref in active["bindings"].items():
        unit = units.get(ref["unit"])
        if not unit or not unit.get("active"):
            continue
        if reaction:
            if ref["owner"] == reaction.get("seat"):
                return token
        elif ref["unit"] == state.get("current"):
            return token


def _public(record):
    return copy.deepcopy({k: v for k, v in record.items() if not k.startswith("_")})


def project(room, seat, maps):
    state = room.get("game", {})
    plans = state.get("encounters", {})
    result = {}
    gm = manages(seat)
    runtime.private_view(room, seat, plans, result, gm)
    if storage := _storage_view(room, seat, plans, maps):
        result["templateStorage"] = storage
    if gm:
        result["requests"] = [
            _public(req)
            for req in plans.get("requests", {}).values()
            if seat["id"] in (req["host"], req["owner"])
        ]
        for req in result["requests"]:
            stored = plans["requests"][req["id"]]
            if req["host"] == seat["id"] and stored.get("_feedback"):
                req["feedback"] = stored["_feedback"]
        for group in ("drafts", "templates"):
            result[group] = [
                _public(row)
                for row in plans.get(group, {}).values()
                if seat.get("kind") == "human"
                or (
                    group == "drafts"
                    and row.get("_by") == seat["id"]
                    and not row.get("_requested")
                )
            ]
    active = plans.get("active")
    if not active or not (gm or seat.get("role") == "pl"):
        return result
    if active["scene"] != maps.get("active"):
        if gm and active["pending"]:
            result["active"] = dict(
                id=active["id"],
                scene=active["scene"],
                turn=active["turn"],
                current=None,
                actors=[],
                pending=[_public(r) for r in active["pending"]],
            )
        return result
    board = next((s for s in maps["items"] if s["id"] == active["scene"]), None)
    if not board or "tactical" not in board:
        return result
    visible = {t["id"] for t in board["tokens"]}
    scene = scenes._scene(room, active["scene"])
    template = plans["templates"][active["id"]]
    units = scenes._units(room)
    current = _selected(active, state, units)
    out = {k: active[k] for k in ("id", "turn", "scene")}
    out.update(
        name=template["name"],
        current=current if current in visible else None,
        actors=[],
    )
    runtime.battlefield_view(active, out, board)
    for token in scene["tokens"]:
        tid = token["id"]
        if tid not in visible:
            continue
        binding = _binding(state, scene, active, token, units)
        if not binding:
            continue
        ref, card = binding
        if not gm and (card["npc"] or not game._own(seat, card)):
            continue
        actions = template["units"][ref["index"]]["actions"]
        out["actors"].append(
            dict(
                token=tid,
                actions=copy.deepcopy(actions),
                **(
                    {
                        "localCore": {
                            k: v
                            for k, v in card["core"].items()
                            if k not in state["cards"][ref["card"]]["core"]
                        }
                    }
                    if "localCore" in ref
                    else {}
                ),
                used=list(active["used"].get(tid, [])),
                canAct=bool(
                    current == tid
                    and not out["waiting"]
                    and not battle_effects.modifiers(room, card["id"])["stasis"]
                    and _may_act(room, seat, scene, token, units, binding)
                ),
            )
        )
    if gm:
        out["pending"] = [_public(item) for item in active["pending"]]
    result["active"] = out
    return result


def _aim(scene, actor, target, seat, units):
    """Match the board's nearest unobstructed line, including multi-cell pieces."""
    eligible = [t for t in scene["tokens"] if scenes._token_visible(t, seat, units)]
    visible = scenes._cell_visibility(scene, seat, eligible)

    def cells(token):
        return tactical.squares(tactical.point(scene, token), token["size"])

    lines = []
    for ax, ay in cells(actor):
        for bx, by in cells(target):
            if not visible((bx, by)) and actor is not target:
                continue
            n = max(abs(ax - bx), abs(ay - by))
            cover = False
            for step in range(1, n):
                # Round half up, matching Math.round on nonnegative grid coordinates.
                cell = tuple(
                    (2 * (a * n + (b - a) * step) + n) // (2 * n)
                    for a, b in ((ax, bx), (ay, by))
                )
                kind = tactical.kind(scene["tactical"], cell)
                if not visible(cell) or kind in ("wall", "void"):
                    break
                cover |= kind == "cover"
            else:
                lines.append((n, cover, (bx, by)))
    if not lines:
        raise ValueError("目标不可见或被阻挡")
    n, cover, dest = min(lines)
    return n * scene["scale"], cover, tactical.label(dest)


def _act(room, seat, data, plans, emit):
    tactical.fields(
        data, {"id", "scene", "actor", "target", "action", "turn", "to"}, "战棋行动"
    )
    state = room["game"]
    active = plans.get("active")
    if (
        not active
        or any(data.get(k) != active[k] for k in ("id", "scene", "turn"))
        or active["scene"] != scenes._state(room).get("active")
    ):
        raise ValueError("战场或回合已变更，请刷新后重选")
    scene = scenes._scene(room, active["scene"])
    units = scenes._units(room)
    actor = scenes._item(scene["tokens"], _id(data, "actor"))
    source = _binding(state, scene, active, actor, units)
    _require(
        source
        and actor["id"] == _selected(active, state, units)
        and _may_act(room, seat, scene, actor, units, source),
        "只能使用当前获准行动的棋子",
    )
    ref, card = source
    actions = plans["templates"][active["id"]]["units"][ref["index"]]["actions"]
    idx = data.get("action")
    if type(idx) is not int or not 0 <= idx < len(actions):
        raise ValueError("本单位没有该动作")
    action = actions[idx]
    slot = "reaction" if state.get("reaction") else action["slot"]
    used = active["used"].get(actor["id"], [])
    if slot in used:
        raise ValueError("本回合已经使用该动作栏，请勿重复结算")
    return runtime.act(
        room, seat, data, active, scene, units, actor, card, action, slot, emit
    )


def _discard(room, seat, data, plans, emit, job):
    """Maintaining confirmed templates never confers draft or approval rights."""
    human = seat["kind"] == "human"
    editor = human and manages(seat)
    if human:
        _require(editor or _room_owner(room, seat), "仅房主或真人主持可清理旧模板")
    else:
        # The bridge checked the exact order against the current owner message.
        # Staged actions have no live job and cannot acquire this permission.
        _require(
            job
            and _ai_keeper(seat)
            and not room["settings"].get("frozen")
            and room["game"]["mode"] == "free"
            and not plans.get("starting")
            and len(plans["templates"]) >= MAX_PLANS
        )
    tactical.fields(data, {"id", "revision"}, "清理战斗模板")
    identifier, revision = _id(data), _id(data, "revision")
    template = plans["templates"].get(identifier)
    if template:
        if not human:
            idle = _inactive(plans)
            _require(idle and idle[0]["id"] == identifier, "只能清理最早的闲置模板")
        if identifier == plans.get("active", {}).get("id"):
            raise ValueError("正在使用的战斗模板不能删除")
        if template["revision"] != revision:
            raise ValueError("模板已变化，请刷新后重试")
        del plans["templates"][identifier]
        emit("已清理一份闲置战斗模板，原场景、角色卡和骰点均已保留。")
    else:
        _require(editor, "仅真人主持可丢弃草案")
        if plans.get("starting"):
            raise ValueError("正在等待先攻，请先完成或取消")
        draft = plans["drafts"].get(identifier)
        if not draft or draft["revision"] != revision:
            raise ValueError("草案已更新或已处理")
        del plans["drafts"][identifier]
    return {"status": "discarded"}


def apply(con, room, seat, op, data, emit, *, job=None):
    import room as rooms

    ruleset = rooms.room_ruleset(room)
    if ruleset not in ("dnd", "coc") and op != "game.encounter_abort":
        raise ValueError("当前战斗模板支持 D&D 和 CoC")
    if op not in OPS or not isinstance(data, dict):
        raise ValueError("战斗模板操作无效")
    if op in ("game.encounter_request", "game.encounter_cancel"):
        _require(manages(seat) or reviews.owner(room, seat))
    elif op not in (
        "game.encounter_act",
        "game.encounter_review",
        "game.encounter_discard",
        "game.encounter_auto",
        "game.encounter_roll",
    ):
        _require(manages(seat))
    plans = game._state(room).setdefault(
        "encounters", {"requests": {}, "drafts": {}, "templates": {}}
    )
    if op == "game.encounter_discard":
        return _discard(room, seat, data, plans, emit, job)
    if op in (
        "game.encounter_auto",
        "game.encounter_roll",
        "game.encounter_abort",
        "game.encounter_remove_effect",
    ):
        return runtime.roll_command(room, seat, op, data, plans, emit, ruleset)
    if op == "game.encounter_review":
        return reviews.decide(room, seat, data, plans, ruleset, emit)
    if op == "game.encounter_act":
        if (
            plans.get("active")
            and plans["templates"][plans["active"]["id"]]["_ruleset"] != ruleset
        ):
            raise ValueError("战役规则已改变，请重新确认战斗模板")
        return _act(room, seat, data, plans, emit)
    if op == "game.encounter_request":
        return _mark_request(room, seat, data, plans, con)
    if op == "game.encounter_cancel":
        tactical.fields(data, {"id"}, "取消请求")
        request = plans["requests"].get(_id(data))
        _require(
            request and request["owner"] == seat["id"] and rooms.human(seat),
            "只能取消本人请求",
        )
        if request.get("_job"):
            scheduler.fail_job(room, request["host"], request["_job"])
        plans["requests"].pop(request["id"], None)
        return {"status": "cancelled"}
    if op == "game.encounter_prepare":
        result = _prepare(room, seat, data, plans, ruleset, job)
        if reviews.fallback(room):
            emit("战斗模板待复查，请参战玩家核对自己的卡，房主核对公开地图。")
        else:
            emit(
                "已准备战斗模板草案，请主持核对。",
                game._audience(room, permission="combat"),
            )
        return result
    if op == "game.encounter_rule":
        tactical.fields(data, {"id", "request", "decision"}, "主持裁定")
        active = plans.get("active")
        if (
            not active
            or _id(data) != active["id"]
            or data.get("decision") not in ("resolved", "cancel")
        ):
            raise ValueError("请核对当前战场和裁定结果")
        request = scenes._item(active["pending"], _id(data, "request"))
        if (
            request.get("_slot")
            and data["decision"] == "cancel"
            and request["_turn"] == active.get("sequence", active["turn"])
        ):
            active["used"][request["actor"]].remove(request["_slot"])
        active["pending"].remove(request)
        emit("主持已处理待裁定的战棋行动。", game._audience(room, permission="combat"))
        return {"status": data["decision"]}
    tactical.fields(data, {"id", "revision"}, "战斗模板确认")
    identifier = _id(data)
    draft = plans["drafts"].get(identifier)
    if not draft or draft["revision"] != _id(data, "revision"):
        raise ValueError("草案已更新或已处理")
    _require(rooms.human(seat), "战斗模板必须经真人复查，AI 不得确认或丢弃")
    _require(
        not job or draft.get("_job") != job, "制作草案的同一次 AI 请求不能直接确认"
    )
    return _deploy(room, seat, draft, plans, ruleset, emit)
