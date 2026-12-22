"""Temporary encounter state. Sources and targets are room card IDs."""

import copy

from storage import uid


def _active(room):
    return room.get("game", {}).get("encounters", {}).get("active")


def modifiers(room, card_id):
    result = dict(
        attack=0,
        ac=0,
        save=0,
        dexSave=0,
        coc=0,
        attackAdv=False,
        attackDis=False,
        againstAdv=False,
        dexDis=False,
        stasis=False,
        immobile=False,
    )
    # Independent casts retain their durations when a stronger copy overlaps.
    strongest = {}
    for item in (_active(room) or {}).get("effects", []):
        if item["target"] != card_id:
            continue
        name = item["name"]
        if name not in strongest or abs(item.get("value", 0)) >= abs(
            strongest[name].get("value", 0)
        ):
            strongest[name] = item

    for item in strongest.values():
        kind = item["type"]
        if item.get("dice"):
            result.setdefault(kind + "Dice", []).append(item["dice"])
        elif kind in ("attack", "save", "ac", "coc"):
            result[kind] += item["value"]
        elif kind == "cover":
            result["dexSave"] = max(result["dexSave"], item["value"])
        elif kind == "stasis":
            result.update(stasis=True, immobile=True)
        elif kind == "immobile":
            result["immobile"] = True
        elif kind == "restrained":
            result.update(immobile=True, attackDis=True, againstAdv=True, dexDis=True)
    result["ac"] += result["dexSave"]
    return result


def _discard(active, matches):
    """Remove matching records, including all restraints owned by a removed zone."""
    zones = active.get("zones", [])
    removed = {z["id"] for z in zones if matches(z)}
    zones[:] = [z for z in zones if z["id"] not in removed]
    effects = active.get("effects", [])
    effects[:] = [e for e in effects if e.get("zone") not in removed and not matches(e)]


def apply_effect(room, action, source_id, affected_ids, *, cells=None):
    """Apply one validated cast or one saving throw failure inside an existing web."""
    active = _active(room)
    if active is None:
        raise ValueError("当前没有战斗模板")
    spec = action["effect"]
    base = dict(
        source=source_id, name=action["name"], type=spec["type"], rounds=spec["rounds"]
    )
    for key in ("value", "dice", "until", "breakOnDamage", "concentration"):
        if key in spec:
            base[key] = spec[key]
    if spec.get("until") == "sourceEnd":
        base["skipEnd"] = True

    zone_id = action.get("_zone")
    if zone_id:
        parent = next((z for z in active.get("zones", []) if z["id"] == zone_id), None)
        if not parent or parent["source"] != source_id:
            raise ValueError("区域效果已失效")
        base.update(zone=zone_id, rounds=parent["rounds"], concentration=False)
    elif spec.get("concentration"):
        _discard(
            active,
            lambda item: item["source"] == source_id and item.get("concentration"),
        )

    if cells is not None:
        active.setdefault("zones", []).append(
            dict(base, id=uid(), cells=list(cells), action=copy.deepcopy(action))
        )
        return

    targets = set(affected_ids)
    effects = active.setdefault("effects", [])
    effects[:] = [
        e
        for e in effects
        if not (
            e["source"] == source_id
            and e["name"] == base["name"]
            and e["target"] in targets
            and e.get("zone") == zone_id
        )
    ]
    effects.extend(dict(base, id=uid(), target=target) for target in sorted(targets))


def remove(room, effect_id):
    active = _active(room) or {}
    if not any(
        item["id"] == effect_id
        for key in ("effects", "zones")
        for item in active.get(key, [])
    ):
        raise ValueError("效果已失效或不存在")
    _discard(active, lambda item: item["id"] == effect_id)


def damage(room, card_ids):
    damaged = set(card_ids)
    _discard(
        _active(room) or {},
        lambda e: e.get("breakOnDamage") and e.get("target") in damaged,
    )


def tick(room, *, round_changed=False, ended_card=None):
    """Count round boundaries or the end of the caster's next turn, never both."""
    active = _active(room) or {}
    for key in ("zones", "effects"):
        for item in active.get(key, []):
            if item.get("zone"):
                continue  # The parent is the only clock for a web.
            if item.get("until") == "sourceEnd":
                if item["source"] == ended_card and not item.pop("skipEnd", False):
                    item["rounds"] = 0
                if round_changed:
                    item.pop("skipEnd", None)
            elif round_changed:
                item["rounds"] -= 1
    _discard(active, lambda item: item["rounds"] <= 0)
    remaining = {z["id"]: z["rounds"] for z in active.get("zones", [])}
    for item in active.get("effects", []):
        if item.get("zone"):
            item["rounds"] = remaining[item["zone"]]


def clear_actor(room, card_id):
    _discard(
        _active(room) or {},
        lambda item: card_id in (item["source"], item.get("target")),
    )
