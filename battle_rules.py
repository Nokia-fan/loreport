"""Confirmed encounter actions. The caller owns authorization, range and transaction."""

import re

import battle_effects
import game


_TEXT = {
    "adjustment": 120,
    "name": 60,
    "attribute": 80,
    "formula": 120,
    "resource": 80,
    "notes": 600,
    "dcKey": 80,
}
_OPTIONS = {
    "kind": ("damage", "heal", "control", "buff", "debuff", "cover", "zone", "check"),
    "check": ("dnd", "coc", "none", "manual", "save"),
    "onSave": ("half", "negate"),
    "origin": ("class", "spell", "weapon", "item", "other"),
    "advantage": ("normal", "advantage", "disadvantage"),
    "slot": ("action", "bonus"),
}
_FIELDS = (
    set(_TEXT)
    | set(_OPTIONS)
    | {"manual", "cost", "range", "bonus", "area", "effect", "dc"}
)


def _extra(value):
    if not isinstance(value, str) or not value.strip() or len(value) > 120:
        raise ValueError("掷骰额外调整应为带符号的数值或骰式")
    compact = re.sub(r"\s+", "", value.casefold()).replace("＋", "+").replace("－", "-")
    return compact if compact.startswith(("+", "-")) else "+" + compact


def _d20_request(kind, attribute, base, advantage, *adjustments):
    """Only the initial d20 has advantage. Keep extra dice out of critical damage."""
    tail = "".join(_extra(value) for value in adjustments if value is not None)
    terms = game._dice_terms("1d20" + tail, extra_d20=advantage != "normal")[1:]
    modifier = base + sum(t for t in terms if isinstance(t, int))
    if abs(modifier) > 1000000:
        raise ValueError("检定修正超出范围")
    extra = "".join(
        ("+" if t[0] > 0 else "-") + t[1] for t in terms if isinstance(t, tuple)
    )
    expr = {"normal": "1d20", "advantage": "优势 2d20", "disadvantage": "劣势 2d20"}[
        advantage
    ]
    return dict(
        kind=kind,
        attribute=attribute,
        modifier=modifier,
        advantage=advantage,
        expression=expr + extra,
        **({"extra": extra} if extra else {}),
    )


def initiative_spec(value):
    if not isinstance(value, dict) or value.keys() - {"advantage", "adjustment"}:
        raise ValueError("先攻只接受优劣势和额外调整")
    advantage = value.get("advantage", "normal")
    if advantage not in _OPTIONS["advantage"]:
        raise ValueError("先攻优劣势无效")
    result = dict(advantage=advantage)
    if "adjustment" in value:
        result["adjustment"] = _extra(value["adjustment"])
    _d20_request("initiative", "", 0, advantage, result.get("adjustment"))
    return result


def initiative_request(card, row, *, validate=False):
    spec = row["initiative"]
    base = {**card["core"], **row.get("supplement", {})}[spec["key"]]
    modifier = (base - 10) // 2 if spec["mode"] == "score" else base
    options = row.get("initiativeRoll", {})
    req = _d20_request(
        "initiative",
        spec["key"],
        modifier,
        options.get("advantage", "normal"),
        options.get("adjustment"),
    )
    if validate:
        return
    return dict(
        req,
        id=game._id(),
        rollId=game._id(),
        seat=card.get("seat") if not card.get("npc") else None,
        name=card["name"][:60] + " · 先攻",
    )


def roll_initiative(room, seat, card, req, emit):
    return _roll(room, seat, card, req, None, emit)["total"]


def _critical(formula):
    doubled = re.sub(r"([0-9]*)d", lambda m: f"{2 * int(m[1] or 1)}d", formula)
    game._dice_terms(doubled)
    return doubled


def normalize_actions(actions, ruleset):
    if not isinstance(actions, list) or len(actions) > 80:
        raise ValueError("战棋动作必须是最多 80 项的数组")
    result = []
    for raw in actions:
        if (
            not isinstance(raw, dict)
            or raw.keys() - _FIELDS
            or not {"name", "kind", "check"} <= raw.keys()
        ):
            raise ValueError("战棋动作字段不完整或包含未知字段")
        action = dict(raw)
        for key, limit in _TEXT.items():
            if key not in action:
                continue
            value = action[key]
            if (
                not isinstance(value, str)
                or len(value) > limit
                or (key != "notes" and not value.strip())
            ):
                raise ValueError(f"动作字段 {key} 应为最多 {limit} 字的文本")
            if key != "notes" and ("\n" in value or "\r" in value):
                raise ValueError(f"动作字段 {key} 不能换行")
            action[key] = value.strip()
        for key, options in _OPTIONS.items():
            if key in action and action[key] not in options:
                raise ValueError(f"动作字段 {key} 无效")
        if type(action.get("manual", False)) is not bool:
            raise ValueError("manual 应为布尔值")
        for key, minimum, maximum in (
            ("cost", 1, 1000000),
            ("bonus", -2, 2),
            ("dc", 1, 1000000),
        ):
            if key in action and (
                type(action[key]) is not int or not minimum <= action[key] <= maximum
            ):
                raise ValueError(f"动作字段 {key} 超出整数范围")
        distance = action.get("range", 0)
        if type(distance) not in (int, float) or not 0 <= distance <= 1000000:
            raise ValueError("动作范围无效")
        check = action["check"]
        if (check in ("dnd", "coc") and check != ruleset) or (
            check == "save" and ruleset != "dnd"
        ):
            raise ValueError("动作检定与本团规则不符")
        if (check != "coc" and action.get("bonus")) or (
            check not in ("dnd", "save")
            and action.get("advantage", "normal") != "normal"
        ):
            raise ValueError("奖惩骰或优势与检定不符")
        if "adjustment" in action:
            if check not in ("dnd", "save"):
                raise ValueError("额外调整仅适用于 d20 检定和豁免")
            action["adjustment"] = _extra(action["adjustment"])
            _d20_request(
                "check", "", 0, action.get("advantage", "normal"), action["adjustment"]
            )
        if "formula" in action:
            formula = (
                re.sub(r"\s+", "", action["formula"].lower())
                .replace("＋", "+")
                .replace("－", "-")
            )
            game._dice_terms(formula)
            if check == "dnd" and action["kind"] == "damage":
                _critical(formula)
            action["formula"] = formula
        _validate_effects(action, ruleset)
        action.setdefault("slot", "action")
        result.append(action)
    return result


_EFFECT_TYPES = {
    "buff": ("attack", "ac", "save", "coc"),
    "debuff": ("attack", "ac", "save", "coc"),
    "control": ("immobile", "stasis", "restrained"),
    "zone": ("web",),
    "cover": ("cover",),
}


def _integer(value, low, high):
    return type(value) is int and low <= value <= high


def _validate_effects(action, ruleset):
    kind, check = action["kind"], action["check"]
    if "dc" in action and "dcKey" in action:
        raise ValueError("豁免难度只能指定一个来源")
    if kind == "check" and (
        check == "save"
        or action.get("range", 0) != 0
        or ("formula" in action and check != "none")
    ):
        raise ValueError("个人检定请选择自己，普通骰使用 none，D&D 与 CoC 按属性检定")
    if (
        check != "save"
        and not (kind == "check" and check == "dnd")
        and {"dc", "dcKey", "onSave"} & action.keys()
    ):
        raise ValueError("仅豁免检定可指定豁免规则")
    if "onSave" in action and kind != "damage":
        raise ValueError("仅伤害动作可指定豁免后伤害")
    if "area" in action:
        area = action["area"]
        if not isinstance(area, dict) or set(area) != {"shape", "size"}:
            raise ValueError("区域需要形状与大小")
        if area["shape"] not in ("square", "radius") or not _integer(
            area["size"], 1, 12 if area["shape"] == "square" else 8
        ):
            raise ValueError("区域形状或大小无效")
        if kind != "zone" and (kind != "damage" or check not in ("none", "save")):
            raise ValueError("区域只支持直接伤害、豁免伤害或持续区域")
        action["area"] = dict(area)
    if kind == "zone" and (
        check != "save" or "area" not in action or "effect" not in action
    ):
        raise ValueError("蛛网区域需要区域、效果和豁免检定")
    if "effect" not in action:
        return
    effect = action["effect"]
    fields = {
        "type",
        "dice",
        "rounds",
        "until",
        "value",
        "breakOnDamage",
        "concentration",
        "maxSize",
    }
    if (
        not isinstance(effect, dict)
        or effect.keys() - fields
        or effect.get("type") not in _EFFECT_TYPES.get(kind, ())
    ):
        raise ValueError("效果与动作类型不匹配或包含未知字段")
    if not _integer(effect.get("rounds"), 1, 600) or effect.get(
        "until", "rounds"
    ) not in ("rounds", "sourceEnd"):
        raise ValueError("效果持续时间无效")
    if not _integer(effect.get("maxSize", 1), 1, 4):
        raise ValueError("效果体型上限无效")
    if any(
        type(effect.get(key, False)) is not bool
        for key in ("breakOnDamage", "concentration")
    ):
        raise ValueError("效果标记应为布尔值")
    if "dice" in effect:
        raw = effect["dice"]
        if (
            effect["type"] not in ("attack", "save")
            or "value" in effect
            or ruleset != "dnd"
            or not isinstance(raw, str)
            or not re.fullmatch(r"[+-]?[0-9]{0,2}[dD][0-9]{1,5}", raw)
        ):
            raise ValueError("攻击或豁免增减益可选一个附加骰式，如 1d4 或 -1d4")
        (term,) = game._dice_terms(raw)
        if term[2] > 20 or (term[0] > 0) != (kind == "buff"):
            raise ValueError("请核对增减益骰子的正负和数量")
        action["effect"] = dict(effect, dice=raw.lower())
        return
    value = effect.get("value")
    if kind in ("buff", "debuff"):
        coc = effect["type"] == "coc"
        if ruleset != ("coc" if coc else "dnd"):
            raise ValueError("效果与本团规则不符")
        limit = 2 if coc else 1000000
        if not _integer(value, -limit, limit) or (
            value <= 0 if kind == "buff" else value >= 0
        ):
            raise ValueError("增益需正修正，减益需负修正")
    elif kind == "cover":
        if type(value) is not int or value not in (2, 5):
            raise ValueError("掩护加值应为 2 或 5")
    elif "value" in effect:
        raise ValueError("此效果不接受数值修正")
    action["effect"] = dict(effect)


def _number(card, key):
    value = card["core"].get(key)
    if _integer(value, -1000000, 1000000):
        return value


def _dc(action, source):
    return action.get("dc", _number(source, action.get("dcKey")))


def preflight(action, source, targets):
    """Check every participant before the first die or resource change."""
    check, kind = action["check"], action["kind"]
    if action.get("manual") or check == "manual":
        return "此动作需要主持裁定"
    if "range" not in action or (
        kind in ("damage", "heal") and "formula" not in action
    ):
        return "缺少范围或骰式"
    if kind in _EFFECT_TYPES and ("effect" not in action or "formula" in action):
        return "需要核对效果规则"
    if kind == "check":
        if check == "none" and not action.get("formula"):
            return "缺少检定骰式"
        if "dcKey" in action and not _integer(_dc(action, source), 1, 1000000):
            return "缺少难度值"
    resource, cost = action.get("resource"), action.get("cost")
    if resource or cost:
        available = _number(source, resource)
        if available is None or not cost:
            return "缺少资源数值或费用"
        if available < cost:
            raise ValueError("动作资源不足")
        if resource in game._hp_keys(source):
            return "生命值费用需要主持裁定"
    attribute = action.get("attribute")
    if (
        check in ("save", "dnd")
        and kind != "check"
        and attribute
        and attribute.casefold() in game._DND_ABILITY_SCORES
    ):
        return "请使用明确的总命中或豁免加值，不能直接套用六维分数"
    if check == "save":
        if not attribute or not _integer(_dc(action, source), 1, 1000000):
            return "缺少豁免属性或难度"
        if (kind == "damage" and "onSave" not in action) or kind in (
            "heal",
            "cover",
            "buff",
        ):
            return "需要核对豁免成功后的效果"
    if check in ("coc", "dnd"):
        value = _number(source, attribute)
        if value is None:
            return "缺少检定属性"
        if check == "coc" and not 0 <= value <= 100:
            return "百分骰技能值需要核对"
    for target in targets:
        if check == "save" and _number(target, attribute) is None:
            return "缺少目标豁免属性"
        if check == "dnd" and kind != "check" and _number(target, "AC") is None:
            return "缺少目标 AC"
        if kind in ("damage", "heal"):
            hp_key, max_key = game._hp_keys(target)
            hp, maximum = _number(target, hp_key), _number(target, max_key)
            if hp is None or hp < 0 or (max_key and maximum is None):
                return "需要核对目标生命值"
            if kind == "heal" and (maximum is None or maximum < hp):
                return "需要核对治疗上限"


def _advantage(action, positive, negative):
    positive = positive or action.get("advantage") == "advantage"
    negative = negative or action.get("advantage") == "disadvantage"
    if bool(positive) == bool(negative):
        return "normal"
    return "advantage" if positive else "disadvantage"


def dex_save(action):
    return action["check"] == "save" and action.get("attribute", "").casefold() in (
        "敏捷豁免",
        "dex",
        "dex豁免",
        "dex save",
        "dex_save",
        "dexterity save",
        "敏捷豁免加值",
    )


def adjust(room, seat, card, key, delta, emit):
    """Only values missing on nonhuman cards use the approved encounter overlay."""
    change = dict(kind="core", key=key, action="delta", value=delta)
    game._change(room, room["game"], card, seat, change, emit)
    if "_localCore" in card:
        real = room["game"]["cards"][card["id"]]["core"]
        dest = real if key in real else card["_localCore"]
        dest[key] = card["core"][key]


def _checks(room, action, source, targets):
    check, attribute = action["check"], action.get("attribute")
    if check == "none":
        if action["kind"] == "check":
            yield source, None, dict(kind="check", expression=action["formula"])
        return
    if check == "dnd" and action["kind"] == "check":
        score = source["core"][attribute]
        base = (
            (score - 10) // 2
            if attribute.casefold() in game._DND_ABILITY_SCORES
            else score
        )
        yield (
            source,
            _dc(action, source),
            _d20_request(
                "check",
                attribute,
                base,
                action.get("advantage", "normal"),
                action.get("adjustment"),
            ),
        )
        return
    src = battle_effects.modifiers(room, source["id"])
    if check == "coc":
        bonus = max(-2, min(2, action.get("bonus", 0) + src.get("coc", 0)))
        yield (
            source,
            source["core"][attribute],
            dict(
                kind="check", expression="CoC 百分骰", attribute=attribute, bonus=bonus
            ),
        )
        return
    for target in targets:
        dst = battle_effects.modifiers(room, target["id"])
        if check == "save":
            dex = dex_save(action)
            modifier = target["core"][attribute] + dst.get("save", 0)
            if dex:
                modifier += dst.get("dexSave", 0)
            advantage = _advantage(action, False, dex and dst.get("dexDis"))
            roller, threshold, kind = target, _dc(action, source), "save"
        else:
            modifier = source["core"][attribute] + src.get("attack", 0)
            advantage = _advantage(
                action,
                src.get("attackAdv") or dst.get("againstAdv"),
                src.get("attackDis"),
            )
            roller, threshold, kind = (
                source,
                target["core"]["AC"] + dst.get("ac", 0),
                "attack",
            )
        bonus_dice = (dst if check == "save" else src).get(kind + "Dice", [])
        yield (
            roller,
            threshold,
            _d20_request(
                kind,
                attribute,
                modifier,
                advantage,
                action.get("adjustment"),
                *bonus_dice,
            ),
        )


def _roll(room, seat, card, request, threshold, emit):
    """Only the roller and combat arbiters see a roll. AC and DC stay private."""
    kind, expr = request["kind"], request["expression"]
    system, result, public_target = "generic", None, None
    success, critical = True, False
    if kind in ("attack", "save", "initiative") or (
        kind == "check" and "advantage" in request
    ):
        system = "dnd"
        total, detail = game._dnd_check(
            "", request["advantage"], request["modifier"], request.get("extra")
        )
        natural = detail[0]["chosen"]
        success = threshold is None or total >= threshold
        if kind == "attack":
            critical = natural == 20
            success = critical or (natural != 1 and success)
            result = {1: "大失败", 20: "大成功"}.get(natural)
        if threshold is not None:
            result = result or ("成功" if success else "失败")
    elif kind == "check" and "bonus" in request:
        system, public_target = "coc", threshold
        total, detail = game._coc_roll(request["bonus"])
        result = game._check_result(total, threshold, system)
        success = result.endswith("成功")
    else:
        total, detail = game._dice(expr)
    owner = request["seat"]
    audience = game._audience(room, owner, permission="combat")
    # Reserve the record ID separately from the private click nonce. All faces
    # are still rolled here, only after authorization, including on a retry.
    rid = request.get("rollId") or game._id()
    rolls = room["game"]["rolls"]
    rolls.append(
        dict(
            id=rid,
            seat=owner or seat["id"],
            card=card["id"],
            expression=expr,
            total=total,
            detail=detail,
            system=system,
            target=public_target,
            result=result,
            label=request["name"],
            audience=list(audience),
            acl=audience.acl,
            autoSettled=True,
        )
    )
    del rolls[: -game.MAX_ROLLS]
    emit(f"{request['name']} · {expr} = {total}", audience)
    return dict(id=rid, success=success, critical=critical, total=total)


def _owner(room, card):
    if not card.get("npc"):
        owner = room.get("seats", {}).get(card.get("seat"))
        if owner and owner.get("role") == "pl":
            return owner["id"]


def resolve(room, seat, action, source, target, emit):
    return advance(room, seat, action, source, [target], emit, {})


def advance(
    room, seat, action, source, targets, emit, work, *, manual=(), clicked=None
):
    """Resume trusted JSON work. Caller authenticates clicks and pins participants."""
    if work.get("done"):
        raise ValueError("该动作已经结算")
    if (
        not targets
        or len({t["id"] for t in targets}) != len(targets)
        or (len(targets) > 1 and "area" not in action)
    ):
        raise ValueError("动作目标无效")
    if action["kind"] == "zone":
        raise ValueError("区域应先放置，再逐个触发")
    pending = work.setdefault("pending", {})
    if clicked is not None and all(r["id"] != clicked for r in pending.values()):
        raise ValueError("待投骰子已失效")
    ids = work.setdefault("rolls", [])
    reason = preflight(action, source, targets)
    if reason:
        return dict(status="manual", reason=reason, rolls=list(ids))
    if action["kind"] == "check" and [t["id"] for t in targets] != [source["id"]]:
        raise ValueError("个人检定只能使用自己的卡")
    try:
        checks = list(_checks(room, action, source, targets))
    except ValueError:
        return dict(
            status="manual", reason="叠加后的检定超出骰式或数值上限", rolls=list(ids)
        )
    if any(abs(spec.get("modifier", 0)) > 1000000 for _, _, spec in checks):
        return dict(status="manual", reason="检定修正超出范围", rolls=list(ids))
    results = work.setdefault("results", {})

    def attempt(key, card, threshold, spec):
        if key in results:
            return results[key]
        owner = _owner(room, card)
        request = dict(
            seat=owner, name=action["name"], roller=card.get("name", ""), **spec
        )
        if key in pending:
            saved = pending[key]
            # Older queued rolls did not reserve an ID. Keep them playable.
            if {k: v for k, v in saved.items() if k not in ("id", "rollId")} != request:
                raise ValueError("待投骰子已变化，请主持取消后重试")
            request = saved
        if (
            owner
            and owner in manual
            and room["seats"][owner].get("kind", "human") == "human"
        ):
            if key not in pending:
                pending[key] = dict(request, id=game._id(), rollId=game._id())
            if pending[key]["id"] != clicked:
                return None
        pending.pop(key, None)
        result = _roll(room, seat, card, request, threshold, emit)
        ids.append(result["id"])
        results[key] = result
        return result

    def waiting():
        return dict(status="waiting", requests=list(pending.values()), rolls=list(ids))

    outcomes = [
        attempt("check:" + card["id"], card, dc, spec) for card, dc, spec in checks
    ]
    if None in outcomes:
        return waiting()
    saved = set()
    if action["check"] == "save":
        saved = {card["id"] for card, roll in zip(targets, outcomes) if roll["success"]}
        affected = [
            t for t in targets if t["id"] not in saved or action.get("onSave") == "half"
        ]
    else:
        affected = targets if not outcomes or outcomes[0]["success"] else []

    kind = action["kind"]
    amount = None
    if affected and kind in ("damage", "heal"):
        formula = action["formula"]
        if kind == "damage" and outcomes and outcomes[0]["critical"]:
            formula = _critical(formula)
        roll = attempt("amount", source, None, dict(kind=kind, expression=formula))
        if roll is None:
            return waiting()
        amount = max(0, roll["total"])

    if "resource" in action:
        adjust(room, seat, source, action["resource"], -action["cost"], emit)
    work["done"] = True
    if action["kind"] == "check":
        return dict(status="resolved", rolls=list(ids), success=outcomes[0]["success"])
    if not affected:
        return dict(status="miss", rolls=list(ids))
    if amount is None:
        return dict(
            status="resolved",
            rolls=list(ids),
            affected=[card["id"] for card in affected],
        )
    damaged = []
    for target in affected:
        hp_key, max_key = game._hp_keys(target)
        hp = target["core"][hp_key]
        if kind == "heal":
            delta = min(target["core"][max_key] - hp, amount)
        else:
            delta = -min(hp, amount // 2 if target["id"] in saved else amount)
            if delta < 0:
                damaged.append(target["id"])
        adjust(room, seat, target, hp_key, delta, emit)
    return dict(status="resolved", rolls=list(ids), amount=amount, damaged=damaged)
