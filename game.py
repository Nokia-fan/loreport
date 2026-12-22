"""Authoritative tabletop rules and seat-scoped projections.

room['game'] contains cards keyed by seat/unit id, initiative entries, rolls,
pending change requests and a ledger. A card's ``core`` is its sole numeric
source; ``archive`` stores descriptive sections. Projections combine the two
without maintaining a second, drifting copy of the numbers. No client supplied
roll result is trusted. All mutations raise on invalid input or permissions.
"""

from __future__ import annotations

import copy
import hashlib
import json
import re
import secrets
import unicodedata
import uuid


MAX_ROLLS = 500
MAX_LEDGER = 500
MAX_PENDING_REQUESTS = 200
MAX_HISTORY_REQUESTS = 200


def _id():
    return uuid.uuid4().hex


def archive_hash(archive):
    """Stable digest used by local archive synchronization and conflict checks."""
    return hashlib.sha256(
        json.dumps(
            archive, sort_keys=True, ensure_ascii=False, separators=(",", ":")
        ).encode("utf8")
    ).hexdigest()


def _state(room):
    return room.setdefault(
        "game",
        {
            "mode": "free",
            "round": 0,
            "current": None,
            "initiative": [],
            "collecting": False,
            "reaction": None,
            "proxy": None,
            "cards": {},
            "rolls": [],
            "requests": [],
            "ledger": [],
            "macros": {},
        },
    )


def hot_summary(state):
    """Keep turn guards and chat identity independent of the full game payload."""
    current = state.get("current")
    proxy = state.get("proxy")
    cards = state.get("cards", {})
    current_unit = proxy_speaker = None
    for unit in state.get("initiative", []):
        if unit["id"] == current and current_unit is None:
            current_unit = {
                "seat": unit.get("seat"),
                "controller": unit.get("controller"),
                "active": unit.get("active", True),
                "hidden": unit.get("hidden", False),
            }
        if proxy and unit["id"] == proxy.get("unit") and not unit.get("hidden"):
            card_id = unit.get("card")
            proxy_speaker = {
                "seat": proxy.get("seat"),
                "name": unit["name"],
                "card": card_id,
            }
    plans = state.get("encounters", {})
    character_names = {}
    npc_cards = {}
    for cid, card in cards.items():
        if card.get("npc"):
            npc_cards[cid] = {
                "name": card["name"],
                "avatarId": card.get("avatarId") or None,
                "public": bool(card.get("public", False)),
                "hidden": _hidden_card(state, card),
            }
        elif card.get("seat") is not None:
            character_names.setdefault(card["seat"], card["name"])
    return {
        "mode": state.get("mode"),
        "round": state.get("round"),
        "current": current,
        "ended": state.get("ended", False),
        "reaction": copy.deepcopy(state.get("reaction")),
        "collecting": state.get("collecting"),
        "currentUnit": current_unit,
        **({"encounterWaiting": True} if plans.get("starting") or plans.get("active", {}).get("rolling") else {}),
        "proxySpeaker": proxy_speaker,
        "characterNames": character_names,
        "npcCards": npc_cards,
    }


def _gm(seat, permission=None):
    return seat.get("role") == "kp" or (
        seat.get("role") == "assistant"
        and (
            permission is None
            or permission in seat.get("permissions", [])
            or "*" in seat.get("permissions", [])
        )
    )


def can_manage_cards(seat):
    """Use the same permission for hidden cards and their portraits, including legacy seats."""
    return _gm(seat, "cards")


def _require_gm(seat, permission):
    if not _gm(seat, permission):
        raise PermissionError("需要主持权限：" + permission)


class Audience(list):
    """Recipients at creation time, with live authorization metadata for events."""

    def __init__(self, recipients, direct=(), permission="combat"):
        super().__init__(dict.fromkeys(recipients))
        self.acl = {"direct": list(dict.fromkeys(direct)), "permission": permission}


def _gm_ids(room, permission="combat"):
    eligible = (
        (lambda s: s.get("role") == "kp")
        if permission == "kp_only"
        else (lambda s: _gm(s, permission))
    )
    return Audience(
        [s["id"] for s in room.get("seats", {}).values() if eligible(s)],
        permission=permission,
    )


def _text(value, label, limit=4000):
    value = str(value or "").strip()
    if not value or len(value) > limit:
        raise ValueError(label + "不能为空或过长")
    return value


def _num(value, label="数值"):
    if isinstance(value, bool):
        raise ValueError(label + "必须是整数")
    try:
        n = int(value)
        if str(value).strip() != str(n) and not isinstance(value, int):
            raise ValueError()
    except (ValueError, TypeError):
        raise ValueError(label + "必须是整数")
    if abs(n) > 1000000:
        raise ValueError(label + "超出范围")
    return n


def _archive_fields(archive):
    if (
        not isinstance(archive, dict)
        or len(archive) > 200
        or any(
            not isinstance(k, str)
            or not k.strip()
            or len(k) > 80
            or not isinstance(v, str)
            or len(v) > 20000
            for k, v in archive.items()
        )
    ):
        raise ValueError("角色卡档案格式无效")
    return dict(archive)


def _appearance(value):
    if not isinstance(value, str) or len(value) > 2000:
        raise ValueError("公开外貌应为 2000 字以内的文字")
    return value.strip()


_PRIVATE_STATUS = re.compile(
    r"hidden|invisib|stealth|conceal|undetected|伏兵|埋伏|隐身|隱身|隐形|隱形|"
    r"隐匿|隱匿|隐藏|隱藏|潜行|潛行"
)


def _public_status(status):
    normalized = unicodedata.normalize("NFKC", status["name"]).casefold()
    label = "".join(ch for ch in normalized if ch.isalnum())
    return status.get("public") is True and not _PRIVATE_STATUS.search(label)


def _status(data):
    status = {"name": _text(data.get("name"), "状态", 80)}
    status["rounds"] = _num(data.get("rounds", 0), "持续轮数")
    if not 0 <= status["rounds"] <= 10000:
        raise ValueError("持续轮数超出范围")
    public = data.get("public", False)
    if type(public) is not bool:
        raise ValueError("公开状态标识无效")
    if public:
        status["public"] = True
        if not _public_status(status):
            raise ValueError("隐藏或隐身状态不能公开")
    return status


def _core_fields(core):
    if not isinstance(core, dict) or len(core) > 200:
        raise ValueError("模板数值格式无效")
    numbers = {}
    for key, value in core.items():
        name = _text(key, "数值名称", 80)
        if name in numbers:
            raise ValueError("模板数值名称重复")
        numbers[name] = _num(value)
    return numbers


def validate_core(core):
    return _core_fields(core)


def validate_archive(archive):
    return _archive_fields(archive)


def validate_appearance(value):
    return _appearance(value)


def validate_resource_keys(raw):
    if raw is None:
        return {}
    if not isinstance(raw, dict):
        raise ValueError("资源快捷映射格式无效")
    cleaned = {}
    for resource, value in raw.items():
        if not isinstance(resource, str) or resource not in _RESOURCE_KEYS:
            raise ValueError("资源类型无效")
        if value is None:
            continue
        if not isinstance(value, str) or len(value) > 80:
            raise ValueError("资源数值名称无效")
        trimmed = value.strip()
        if trimmed:
            cleaned[resource] = trimmed
    return cleaned


def seat_card(game_state, target_seat_id):
    cards = game_state.get("cards", {}) if isinstance(game_state, dict) else {}
    card = cards.get(target_seat_id)
    if card is not None:
        return card
    return next(
        (
            c
            for c in cards.values()
            if not c.get("npc") and c.get("seat") == target_seat_id
        ),
        None,
    )


def card_snapshot_digest(card):
    payload = {
        "id": card.get("id"),
        "seat": card.get("seat"),
        "name": card.get("name", ""),
        "appearance": card.get("appearance", ""),
        "core": card.get("core", {}),
        "archive": card.get("archive", {}),
        "resourceKeys": card.get("resourceKeys", {}),
        "statuses": card.get("statuses", []),
        "shares": card.get("shares", {}),
    }
    return hashlib.sha256(
        json.dumps(
            payload, sort_keys=True, ensure_ascii=False, separators=(",", ":")
        ).encode("utf8")
    ).hexdigest()


def template_fields(data):
    """Validate the shared structured NPC and monster template fields."""
    numbers = _core_fields(data.get("core", {}))
    raw = data.get("statuses", [])
    if (
        not isinstance(raw, list)
        or len(raw) > 100
        or any(not isinstance(item, dict) for item in raw)
    ):
        raise ValueError("模板状态格式无效")
    statuses = [_status(item) for item in raw]
    if len({item["name"] for item in statuses}) != len(statuses):
        raise ValueError("模板状态名称重复")
    return {
        "core": numbers,
        "archive": _archive_fields(data.get("archive", {})),
        "appearance": _appearance(data.get("appearance", "")),
        "statuses": statuses,
    }


def _card(game, key):
    card = game["cards"].get(str(key))
    if not card:
        raise ValueError("角色卡不存在")
    return card


def _own(seat, card):
    return card.get("seat") == seat["id"]


def _read_card(seat, card):
    return _own(seat, card) or _gm(seat, "cards")


def _audience(room, *ids, permission="cards"):
    direct = list(dict.fromkeys(filter(None, ids)))
    return Audience(
        [*direct, *_gm_ids(room, permission)], direct=direct, permission=permission
    )


def _dice_terms(expression, *, extra_d20=False):
    """Validate the entire sum before rolling, including the second d20 if used."""
    expression = re.sub(r"\s+", "", str(expression).lower())
    if (
        not expression
        or len(expression) > 120
        or not re.fullmatch(r"[0-9d+\-]+", expression)
    ):
        raise ValueError("骰式格式应为 2d6+3 或 1d20-1")
    tokens = re.findall(r"[+-]?[^+-]+", expression)
    if "".join(tokens) != expression or len(tokens) > 20:
        raise ValueError("无效骰式")
    terms = []
    dice_count = int(extra_d20)
    for token in tokens:
        sign = -1 if token.startswith("-") else 1
        part = token.lstrip("+-")
        if "d" in part:
            match = re.fullmatch(r"(\d*)d(\d+)", part)
            if not match:
                raise ValueError("无效骰式")
            count, sides = int(match.group(1) or 1), int(match.group(2))
            dice_count += count
            if count < 1 or dice_count > 100 or sides < 2 or sides > 10000:
                raise ValueError("骰子数量或面数超出范围")
            terms.append((sign, part, count, sides))
        else:
            value = int(part)
            if value > 1000000:
                raise ValueError("修正值过大")
            terms.append(sign * value)
    return terms


def _roll_terms(terms):
    total, detail = 0, []
    for term in terms:
        if isinstance(term, int):
            total += term
            detail.append({"modifier": term})
            continue
        sign, part, count, sides = term
        values = [secrets.randbelow(sides) + 1 for _ in range(count)]
        total += sign * sum(values)
        detail.append({"sign": sign, "dice": part, "values": values})
    return total, detail


def _dice(expression):
    return _roll_terms(_dice_terms(expression))


def _coc_roll(bonus):
    # CoC percentile tens digits: 00 is 100, not zero.
    bonus = _num(bonus, "奖惩骰")
    if abs(bonus) > 2:
        raise ValueError("奖惩骰支持 -2 至 2")
    ones = secrets.randbelow(10)
    tens = [secrets.randbelow(10) for _ in range(abs(bonus) + 1)]
    candidates = [10 * t + ones or 100 for t in tens]
    value = (
        min(candidates)
        if bonus > 0
        else max(candidates)
        if bonus < 0
        else candidates[0]
    )
    return value, [
        {"ones": ones, "tens": tens, "candidates": candidates, "bonus": bonus}
    ]


_ST_TOKEN = re.compile(
    r"(?P<sep>[,，;；])|(?P<assign>[:：=])|(?P<pct>[%％])|(?P<chunk>[^\s,，;；:：=%％]+)",
    re.UNICODE,
)
_ST_INT = re.compile(r"[+-]?\d+")
_ST_LEAD_INT = re.compile(r"([+-]?\d+)(.*)")
_ST_KEY_WORD = re.compile(
    r"(?:\d+[^\W\d_]|[^\W\d_])(?:[^\d\s,，;；:：=%％+-]|[+-](?=[^\d\s,，;；:：=%％+-]))*",
    re.UNICODE,
)
_ST_SINGLE_KEY = re.compile(
    r"(?:\d+[^\W\d_]|[^\W\d_])(?:[^\d\s,，;；:：=%％+-]|[+-](?=[^\d\s,，;；:：=%％+-]))*(?:-\d+)?",
    re.UNICODE,
)
_ST_GLUED_PART = re.compile(
    r"(?P<k>(?:\d+[^\W\d_]|[^\W\d_])(?:[^\d\s,，;；:：=%％+-]|[+-](?=[^\d\s,，;；:：=%％+-]))*)(?P<v>[+-]?\d+)",
    re.UNICODE,
)


def _parse_st(text):
    text = _text(text, "录卡指令", 4000)
    text = re.sub(r"^\.st\s*", "", text, flags=re.I)
    tokens = [(m.lastgroup, m.group()) for m in _ST_TOKEN.finditer(text)]
    result = []
    i = 0
    n = len(tokens)
    bad = "录卡格式错误，请使用 .st 力量60敏捷50 HP12"

    def consume_assigned(key, idx):
        if idx >= n or tokens[idx][0] != "chunk":
            raise ValueError(bad)
        m = _ST_LEAD_INT.fullmatch(tokens[idx][1])
        if not m:
            raise ValueError(bad)
        result.append((key, _num(int(m.group(1)))))
        rest = m.group(2)
        if rest:
            tokens[idx] = ("chunk", rest)
            return idx
        nxt = idx + 1
        if nxt < n and tokens[nxt][0] == "pct":
            nxt += 1
        return nxt

    while i < n:
        if tokens[i][0] == "sep":
            i += 1
            if i >= n or tokens[i][0] == "sep":
                raise ValueError(bad)
        kind, tok = tokens[i]
        if kind != "chunk":
            raise ValueError(bad)
        if _ST_KEY_WORD.fullmatch(tok):
            words = [tok]
            j = i + 1
            while (
                j < n
                and tokens[j][0] == "chunk"
                and not tokens[j][1][0].isdigit()
                and _ST_KEY_WORD.fullmatch(tokens[j][1])
            ):
                words.append(tokens[j][1])
                j += 1
            if j < n and tokens[j][0] == "assign":
                i = consume_assigned(" ".join(words), j + 1)
                continue
            if (
                j < n
                and tokens[j][0] == "chunk"
                and _ST_INT.fullmatch(tokens[j][1])
            ):
                if (
                    j + 1 < n
                    and tokens[j + 1][0] == "assign"
                    and tokens[j][1].isdigit()
                ):
                    words.append(tokens[j][1])
                    i = consume_assigned(" ".join(words), j + 2)
                    continue
                result.append((" ".join(words), _num(int(tokens[j][1]))))
                i = j + 1
                if i < n and tokens[i][0] == "pct":
                    i += 1
                continue
            if j < n and tokens[j][0] == "chunk":
                lead = _ST_LEAD_INT.fullmatch(tokens[j][1])
                if lead and lead.group(2):
                    result.append((" ".join(words), _num(int(lead.group(1)))))
                    tokens[j] = ("chunk", lead.group(2))
                    i = j
                    continue
            if (
                j + 1 < n
                and tokens[j][0] == "chunk"
                and tokens[j + 1][0] == "assign"
                and _ST_SINGLE_KEY.fullmatch(tokens[j][1])
            ):
                words.append(tokens[j][1])
                i = consume_assigned(" ".join(words), j + 2)
                continue
            raise ValueError(bad)
        if (
            i + 1 < n
            and tokens[i + 1][0] == "assign"
            and _ST_SINGLE_KEY.fullmatch(tok)
        ):
            i = consume_assigned(tok, i + 2)
            continue
        if (
            i + 1 < n
            and tokens[i + 1][0] == "chunk"
            and _ST_INT.fullmatch(tokens[i + 1][1])
            and _ST_SINGLE_KEY.fullmatch(tok)
        ):
            result.append((tok, _num(int(tokens[i + 1][1]))))
            i += 2
            if i < n and tokens[i][0] == "pct":
                i += 1
            continue
        m = _ST_GLUED_PART.match(tok)
        if not m:
            raise ValueError(bad)
        result.append((m.group("k"), _num(int(m.group("v")))))
        rest = tok[m.end() :]
        if rest:
            tokens[i] = ("chunk", rest)
            continue
        i += 1
        if i < n and tokens[i][0] == "pct":
            i += 1
    if not result or len(result) > 100 or any(len(key) > 80 for key, _ in result):
        raise ValueError("录卡需要 1 至 100 个数值")
    if len({key for key, _ in result}) != len(result):
        raise ValueError("录卡包含重复数值名称")
    return result


_IMPORT_SECTIONS = {
    "属性": None,
    "attributes": None,
    "能力值": None,
    "ability scores": None,
    "技能": None,
    "skills": None,
    "资源": None,
    "resources": None,
    "背包": "背包",
    "物品": "背包",
    "装备": "背包",
    "携带物品": "背包",
    "inventory": "背包",
    "equipment": "背包",
    "gear": "背包",
    "法术": "法术",
    "法术列表": "法术",
    "spells": "法术",
    "能力": "能力",
    "特质": "能力",
    "abilities": "能力",
    "traits": "能力",
    "外貌": "外貌",
    "appearance": "外貌",
    "背景": "背景",
    "背景故事": "背景",
    "background": "背景",
    "backstory": "背景",
    "秘密": "秘密",
    "秘密栏": "秘密",
    "隐藏秘密": "秘密",
    "secret": "秘密",
    "secrets": "秘密",
}
_IMPORT_RESOURCES = {
    "hp": "HP",
    "生命": "HP",
    "生命值": "HP",
    "体力": "HP",
    "hit points": "HP",
    "san": "SAN",
    "理智": "SAN",
    "理智值": "SAN",
    "sanity": "SAN",
    "mp": "MP",
    "魔法值": "MP",
    "魔力": "MP",
    "magic points": "MP",
    "hpmax": "HP_MAX",
    "hp_max": "HP_MAX",
    "最大生命": "HP_MAX",
    "最大生命值": "HP_MAX",
    "luck": "幸运",
    "幸运值": "幸运",
    "ammo": "弹药",
    "slots": "法术位",
}
_RESOURCE_KEYS = {
    "hp": ("HP", "生命值", "生命", "Hit Points"),
    "san": ("SAN", "理智", "理智值", "Sanity"),
    "mp": ("MP", "魔法值", "魔力", "Magic Points"),
    "luck": ("幸运", "Luck", "幸运值"),
    "ammo": ("弹药", "Ammo", "弹药量"),
    "slots": ("法术位", "Slots", "Spell Slots"),
}


_HP_MAX_ALIASES = (
    "HP_MAX",
    "HPmax",
    "HP MAX",
    "最大生命值",
    "最大生命",
    "生命上限",
    "生命值上限",
    "max_hp",
    "maxhp",
)


def _hp_limit_names(hp_key):
    if not hp_key:
        return _HP_MAX_ALIASES
    return (hp_key + "_MAX", hp_key + "max", hp_key + "上限", "最大" + hp_key, *_HP_MAX_ALIASES)


def _hp_keys(card):
    hp_key = _resource_shortcuts(card).get("hp")
    keys = {key.casefold(): key for key in card["core"]}
    max_key = next(
        (keys[name.casefold()] for name in _hp_limit_names(hp_key) if name.casefold() in keys),
        None,
    )
    return hp_key, max_key


def health_supplement(card, fields, *, live=False):
    """Do not let added aliases change which balance damage and healing use."""
    if not fields:
        return {}
    core = card["core"]
    hp, limit = _hp_keys(card)
    hp_names = set(_RESOURCE_KEYS["hp"])
    if custom := card.get("resourceKeys", {}).get("hp"):
        hp_names.add(custom)
    limit_names = {key for name in hp_names for key in _hp_limit_names(name)}
    result = dict(fields)
    for original, aliases in ((hp, hp_names), (limit, limit_names)):
        names = {name.casefold() for name in aliases}
        additions = [k for k in result if k.casefold() in names]
        if original is None:
            if not live and len(additions) > 1:
                raise ValueError("请为生命值和生命上限分别保留一个明确字段")
            continue
        for key in additions:
            # In an ongoing encounter the real card always supersedes old local values.
            if not live and result[key] != core[original]:
                raise ValueError(f"补录的「{key}」与原卡「{original}」冲突，请核对生命值及上限")
            del result[key]
    return result


def _parse_d20_expr(expression, advantage):
    """Only the leading d20 is eligible for advantage. Later dice roll once."""
    compact = re.sub(r"\s+", "", expression.lower()).replace("＋", "+").replace("－", "-")
    match = re.fullmatch(r"(优势|劣势)?1?d20(优势|劣势)?([+-].*)?", compact)
    if not match:
        return None, advantage
    prefix, suffix, rest = match.groups()
    if prefix and suffix:
        raise ValueError("优势或劣势只需指定一次")
    if prefix or suffix:
        inline = "advantage" if (prefix or suffix) == "优势" else "disadvantage"
        if advantage not in ("normal", inline):
            raise ValueError("骰式与面板选择的优势或劣势冲突")
        advantage = inline
    return rest or "", advantage


def _dnd_check(tail, advantage, base, adjustment):
    extra = "" if adjustment is None else re.sub(r"\s+", "", str(adjustment))
    if extra and extra != "0":
        tail += ("" if extra.startswith(("+", "-")) else "+") + extra
    # Validate one combined expression so modifiers cannot bypass the dice budget.
    terms = _dice_terms("1d20" + tail, extra_d20=advantage != "normal")[1:]
    modifier = base + sum(term for term in terms if isinstance(term, int))
    if abs(modifier) > 1000000:
        raise ValueError("检定修正超出范围")
    values = [secrets.randbelow(20) + 1 for _ in range(1 if advantage == "normal" else 2)]
    chosen = min(values) if advantage == "disadvantage" else max(values)
    bonus, dice = _roll_terms(term for term in terms if not isinstance(term, int))
    detail = [{"dice": f"{len(values)}d20", "values": values, "chosen": chosen, "modifier": modifier}, *dice]
    return chosen + modifier + bonus, detail


def _hp_warning(old, new, max_hp):
    note = ""
    if new <= 0:
        note += "（生命归零，请裁决）"
    if max_hp > 0 and old - new >= max_hp / 2:
        note += "（单次失血至少一半，请裁决）"
    return note
def _resource_shortcuts(card):
    keys = {key.casefold(): key for key in card["core"]}
    custom = card.get("resourceKeys", {})
    shortcuts = {}
    for name, aliases in _RESOURCE_KEYS.items():
        configured = custom.get(name)
        if configured:
            shortcuts[name] = configured if configured in card["core"] else None
        else:
            shortcuts[name] = next(
                (
                    keys[label.casefold()]
                    for label in aliases
                    if label.casefold() in keys
                ),
                None,
            )
    return shortcuts


def resource_shortcuts(core, resource_keys=None):
    return _resource_shortcuts({"core": core, "resourceKeys": resource_keys or {}})


def parse_st(text):
    return _parse_st(text)


def parse_import(source):
    return _parse_import(source)


_IMPORT_STAT = re.compile(
    r"([^:：=\d\n]{1,80}?)\s*[:：=]\s*([+-]?\d+)"
    r"(?:\s*/\s*(\d+))?\s*[%％]?"
)
_IMPORT_KEY = re.compile(r"[\w\-]+(?: [\w\-'()（）/]+)*")
_IMPORT_ATTRIBUTES = frozenset(
    "力量 敏捷 体质 智力 感知 魅力 意志 体型 外貌 教育 STR DEX CON INT WIS CHA SIZ POW APP EDU".casefold().split()
)


_ABILITIES = dict(zip("力量 敏捷 体质 智力 感知 魅力".split(), "STR DEX CON INT WIS CHA".split()))
# Only ability scores need conversion. Skills, saves and initiative already
# contain signed modifiers, even when their values look like ability scores.
_DND_ABILITY_SCORES = frozenset(
    name.casefold()
    for name in (
        *_ABILITIES, *_ABILITIES.values(),
        "Strength", "Dexterity", "Constitution", "Intelligence", "Wisdom", "Charisma",
    )
)
_CARD_STATS = {
    **{k.replace(" ", ""): v for k, v in _IMPORT_RESOURCES.items()},
    "生命值上限": "HP_MAX", "hp上限": "HP_MAX",
    "护甲等级": "AC", "护甲值": "AC", "ac": "AC", "armorclass": "AC",
    "先攻": "先攻", "先攻加值": "先攻", "initiative": "先攻",
    "速度": "速度", "移动速度": "速度", "步行": "速度", "speed": "速度",
    "被动察觉": "被动察觉", "熟练加值": "熟练加值", "熟练奖励": "熟练加值",
    "法术攻击": "法术攻击", "法术攻击加值": "法术攻击",
    "法术豁免dc": "法术豁免DC", "豁免dc": "法术豁免DC", "武器主攻": "武器主攻",
}
_SCORE_LABELS = ("最终", "最终值", "最终属性值", "属性值", "能力值", "数值", "score", "值")


def _md_cells(line):
    return [
        unicodedata.normalize("NFKC", cell).strip().replace("−", "-")
        .replace("**", "").replace("__", "").replace("`", "")
        for cell in line.strip().removeprefix("|").removesuffix("|").split("|")
    ]


def _md_label(text):
    if re.search(r"临时|调整值|修正|加成", text):
        return ""
    return text.split("(", 1)[0].replace(" ", "").casefold()


def _ability(label):
    for name, code in _ABILITIES.items():
        if label.upper() in (name, code, name + code, code + name):
            return code


def _md_stat(label, value, notes=""):
    """Only read the leading value of a known field, never bonuses in surrounding prose."""
    key = _ability(label) or _CARD_STATS.get(label)
    signed = key in ("先攻", "熟练加值", "法术攻击", "武器主攻")
    if key and (signed or not value.startswith(("+", "-"))):
        match = re.match(r"([+-]?\d{1,7})(?:\s*/\s*(\d{1,7}))?(?=$|[\s,，;。(/]|尺|ft|次)", value)
        resource = key in ("HP", "MP", "SAN")
        if match and (resource or not match[2]):
            suffix = value[match.end():].lstrip()
            if resource and (suffix.startswith("/") or suffix.lstrip("( ").startswith("临时")):
                return
            yield key, int(match[1])
            if match[2]:
                yield key + "_MAX", int(match[2])
    if label == "感官":
        passive = re.search(r"被动察觉\s*(\d{1,7})\b", notes)
        if passive:
            yield "被动察觉", int(passive[1])
    if label in ("法术攻击/豁免dc", "法术攻击/法术豁免dc", "法术攻击/dc", "施法属性", "法术攻击"):
        spells = notes if label == "施法属性" else value
        match = re.fullmatch(r"(?:法术攻击\s*)?([+-]?\d{1,7})\s*/\s*(?:DC\s*)?(\d{1,7})", spells, re.I)
        if match:
            yield "法术攻击", int(match[1])
            yield "法术豁免DC", int(match[2])


def _md_resources(label, remaining):
    names = label.split("(", 1)[0].split("/")
    counts = remaining.split("/")
    if len(names) == 1:
        counts = [remaining]
    if len(names) != len(counts):
        return
    for name, count in zip(names, counts):
        name = re.sub(r"\s+\d+d\d+$", "", name.strip(), flags=re.I)
        if re.fullmatch(r"[一二三四五六七八九1-9]环", name):
            name += "法术位"
        if not re.fullmatch(r"[\w -]{1,80}", name):
            continue
        count = count.strip()
        if re.fullmatch(r"[□☐■☑\s]+", count):
            yield name, count.count("□") + count.count("☐")
        else:
            match = re.fullmatch(r"(\d{1,7})(?:\s*/\s*\d{1,7})?\s*(?:次|HP|小时)?", count, re.I)
            if match:
                yield _CARD_STATS.get(_md_label(name), name), int(match[1])


def _md_table(headers, rows):
    labels = [_md_label(cell) for cell in headers]
    first = labels[0]
    if first in ("属性", "能力", "能力值", "ability", "项目", "名称", "指标", "字段"):
        score = next((labels.index(key) for key in _SCORE_LABELS if key in labels), None)
        if score is not None:
            for row in rows:
                label = _md_label(row[0])
                notes = row[labels.index("说明")] if "说明" in labels else ""
                yield from _md_stat(label, row[score], notes)
                if _ability(label) and "豁免" in labels:
                    yield from _md_save(_ability(label), row[labels.index("豁免")])
            return
    if first == "资源" and labels[1] in ("可用次数", "剩余次数", "剩余", "数量", "次数", "当前"):
        for row in rows:
            available = row[1]
            if "消耗记录" in labels:
                record = row[labels.index("消耗记录")]
                if re.fullmatch(r"[□☐■☑\s]+|\d{1,7}\s*/\s*\d{1,7}", record):
                    available = record
            yield from _md_resources(row[0], available)
        return
    if labels == ["关联属性", "技能与检定加值"]:
        for row in rows:
            for skill in row[1].split("、"):
                match = re.match(r"([\u3400-\u9fff]{1,12})\s*([+-]\d{1,7})(?=$|\s|\()", skill)
                if match:
                    yield match[1], int(match[2])
        return
    # A horizontal ability matrix may also contain base scores, bonuses and modifiers.
    if first in ("属性", "能力", "能力值", "ability", "项目", "") and any(_ability(key) for key in labels[1:]):
        by_label = {_md_label(row[0]): row for row in rows}
        for key in _SCORE_LABELS:
            if key in by_label:
                for label, value in zip(labels[1:], by_label[key][1:]):
                    yield from _md_stat(label, value)
                break
        if "豁免" in by_label:
            for label, value in zip(labels[1:], by_label["豁免"][1:]):
                if code := _ability(label):
                    yield from _md_save(code, value)
    elif len(rows) == 1 and sum(bool(_ability(key) or key in _CARD_STATS) for key in labels) >= 2:
        for label, value in zip(labels, rows[0]):
            yield from _md_stat(label, value)


def _md_save(code, value):
    if re.fullmatch(r"[+-]?\d{1,7}", value):
        name = next(key for key, abbr in _ABILITIES.items() if abbr == code)
        yield name + "豁免", int(value)


def _parse_import(source):
    """Recognize numerical blocks and keep other lines in private archive sections."""
    core = {}
    archive = {}
    section = "导入档案"
    lines = source.splitlines()
    table_end = 0
    fence = None
    for index, line in enumerate(lines):
        stripped = line.strip()
        if index < table_end:
            archive.setdefault(section or "导入档案", []).append(line)
            continue
        if fence or stripped.startswith(("```", "~~~")):
            if fence is None:
                # Remember the whole opening run. Shorter fences can be
                # literal examples inside a longer Markdown code block.
                fence = re.match(r"`{3,}|~{3,}", stripped)[0]
            elif stripped.startswith(fence) and not stripped.rstrip(fence[0]):
                fence = None
            archive.setdefault(section or "导入档案", []).append(line)
            continue
        if "|" in line and index + 2 < len(lines) and "|" in lines[index + 1]:
            headers = _md_cells(line)
            dividers = _md_cells(lines[index + 1])
            if (len(headers) == len(dividers) >= 2
                    and all(re.fullmatch(r":?-+:?", cell) for cell in dividers)):
                table_end = index + 2
                rows = []
                while table_end < len(lines) and "|" in lines[table_end]:
                    if lines[table_end].lstrip().startswith(("```", "~~~")):
                        break
                    cells = _md_cells(lines[table_end])
                    if len(cells) == len(headers):
                        rows.append(cells)
                    table_end += 1
                if section in (None, "导入档案"):
                    for key, number in _md_table(headers, rows):
                        if len(core) >= 200:
                            break
                        if abs(number) <= 1000000:
                            core.setdefault(key, number)
                archive.setdefault(section or "导入档案", []).append(line)
                continue
        if section in (None, "导入档案") and stripped.startswith(("- ", "* ")):
            bonus = re.match(r"^[-*] 熟练加值\s*([+-]\d{1,7})(?=$|[。,\s])", _md_cells(stripped)[0])
            if bonus and len(core) < 200 and abs(int(bonus[1])) <= 1000000:
                core.setdefault("熟练加值", int(bonus[1]))
        title, *suffix = re.split(r"[:：]", stripped, maxsplit=1)
        value = suffix[0] if suffix else ""
        header = title.strip("#【】[]").strip().casefold()
        if header in _IMPORT_SECTIONS and not (
            header in ("外貌", "appearance") and value.strip().isdigit()
        ):
            section = _IMPORT_SECTIONS[header]
            if not value.strip():
                continue
            if section is not None:
                archive.setdefault(section, []).append(value.strip())
                continue
            stripped = value.strip()
        pairs = None
        if section in (None, "导入档案"):
            inline_st = re.match(
                r"^\.st(?=\s|[\u3400-\u9fff]|$)", stripped, re.IGNORECASE
            )
            if inline_st or (stripped and stripped[0].isalpha()):
                try:
                    candidates = _parse_st(stripped)
                except ValueError:
                    candidates = []
                if (
                    candidates
                    and not re.search(r"\d[dD]\d", stripped)
                    and (
                        inline_st
                        or section is None
                        or candidates[0][0].casefold() in _IMPORT_RESOURCES
                        or candidates[0][0].casefold() in _IMPORT_ATTRIBUTES
                    )
                ):
                    pairs = candidates
            scalar = _IMPORT_STAT.fullmatch(stripped)
            if scalar:
                key, value, maximum = scalar.groups()
                key = key.strip()
                if _IMPORT_KEY.fullmatch(key) and header not in (
                    "姓名",
                    "角色名",
                    "年龄",
                    "name",
                    "character name",
                    "age",
                ):
                    resource = _IMPORT_RESOURCES.get(key.casefold(), key)
                    if not maximum or resource in ("HP", "SAN", "MP"):
                        pairs = [(resource, _num(int(value)))]
                        if maximum:
                            pairs.append((resource + "_MAX", _num(int(maximum))))
        if pairs is not None:
            keys = {_IMPORT_RESOURCES.get(k.casefold(), k): v for k, v in pairs}
            if (
                len(keys) == len(pairs)
                and core.keys().isdisjoint(keys)
                and len(core) + len(keys) <= 200
            ):
                core.update(keys)
                continue
        archive.setdefault(section or "导入档案", []).append(line)
    return {
        "kind": "import",
        "core": core,
        "archive": _archive_fields(
            {
                key: "\n".join(lines).strip()
                for key, lines in archive.items()
                if any(lines)
            }
        ),
    }


def _check_result(total, target, system):
    if system == "coc":
        if total == 1:
            return "大成功"
        if total == 100 or (target < 50 and total >= 96):
            return "大失败"
        if total <= target // 5:
            return "极难成功"
        if total <= target // 2:
            return "困难成功"
        return "成功" if total <= target else "失败"
    return "成功" if total >= target else "失败"


def _visible_roll(roll, seat):
    audience = roll["audience"]
    if audience is None:
        return True
    if seat["id"] not in audience:
        return False
    # Older records did not retain recipient provenance. The roller is known;
    # all other historical recipients require a currently held combat role.
    acl = roll.get("acl") or {"direct": [roll.get("seat")], "permission": "combat"}
    if seat["id"] in acl.get("direct", []):
        return True
    permission = acl.get("permission")
    if permission == "kp_only":
        return seat.get("role") == "kp"
    return permission in ("combat", "cards") and _gm(seat, permission)


def _unit(game, uid):
    unit = next((u for u in game["initiative"] if u["id"] == uid), None)
    if unit is None:
        raise ValueError("先攻单位不存在")
    return unit


def _linked_units(game, card):
    return [
        u
        for u in game.get("initiative", [])
        if u["id"] == card["id"] or u.get("card") == card["id"]
    ]


def _hidden_card(game, card):
    if not card.get("npc"):
        return False
    units = _linked_units(game, card)
    return any(u["hidden"] for u in units) or (
        not card.get("public", False) and not any(not u["hidden"] for u in units)
    )


def _record(room, game, card, actor, action, detail, emit):
    entry = {
        "id": _id(),
        "card": card["id"],
        "actor": actor["id"],
        "action": action,
        "detail": detail,
    }
    game["ledger"].append(entry)
    if len(game["ledger"]) > MAX_LEDGER:
        del game["ledger"][:-MAX_LEDGER]
    if emit is not None:
        emit(
            "角色卡变更：" + card["name"] + " · " + action,
            _audience(room, card.get("seat")),
        )


def _enqueue_requests(g, new_requests):
    pending_count = sum(1 for r in g["requests"] if r["status"] == "pending")
    if pending_count + len(new_requests) > MAX_PENDING_REQUESTS:
        raise ValueError(
            f"待审核角色卡申请已达上限（{MAX_PENDING_REQUESTS} 条），请先由主持处理"
        )
    g["requests"].extend(new_requests)
    done = [r for r in g["requests"] if r["status"] != "pending"]
    if len(done) > MAX_HISTORY_REQUESTS:
        drop = set(r["id"] for r in done[:-MAX_HISTORY_REQUESTS])
        g["requests"] = [r for r in g["requests"] if r["id"] not in drop]


def _validate_change(card, change):
    if not isinstance(change, dict):
        raise ValueError("缺少变更内容")
    kind = change.get("kind")
    if kind == "core":
        _text(change.get("key"), "数值名称", 80)
        action = change.get("action", "set")
        if action in ("set", "delta"):
            _num(change.get("value"))
        elif action != "half":
            raise ValueError("未知数值操作")
    elif kind == "st_batch":
        entries = change.get("entries")
        if (
            not isinstance(entries, list)
            or not 1 <= len(entries) <= 100
            or any(not isinstance(item, dict) for item in entries)
        ):
            raise ValueError("批量录卡格式无效")
        keys = [_text(item.get("key"), "数值名称", 80) for item in entries]
        for item in entries:
            _num(item.get("value"))
        if len(set(keys)) != len(keys):
            raise ValueError("批量录卡包含重复数值名称")
    elif kind == "archive":
        _text(change.get("key"), "栏目", 80)
        if not change.get("remove"):
            if len(str(change.get("value", ""))) > 20000:
                raise ValueError("栏目内容过长")
    elif kind == "item":
        item = _text(change.get("item"), "物品名称", 120)
        if "\n" in item or "\r" in item:
            raise ValueError("物品名称不能换行")
        if change.get("action") not in ("add", "remove"):
            raise ValueError("未知物品操作")
    elif kind == "archive_sync":
        if not isinstance(change.get("base"), str):
            raise ValueError("角色卡版本无效")
        _archive_fields(change.get("archive"))
    elif kind == "import":
        _core_fields(change.get("core"))
        _archive_fields(change.get("archive"))
    elif kind == "appearance":
        _appearance(change.get("value"))
    elif kind == "resource_key":
        resource = change.get("resource")
        if not isinstance(resource, str) or resource not in _RESOURCE_KEYS:
            raise ValueError("资源类型无效")
        value = change.get("key", "")
        if not isinstance(value, str) or len(value) > 80:
            raise ValueError("资源数值名称无效")
    elif kind == "status":
        _status(change)
    elif kind == "card_rename":
        _text(change.get("name"), "角色名", 100)
    elif kind == "card_delete":
        pass
    elif kind == "library_import":
        raise ValueError("请通过个人卡库带入操作提交")
    else:
        raise ValueError("未知变更类型")


def _validate_library_import(change):
    if not isinstance(change, dict) or change.get("kind") != "library_import":
        raise ValueError("个人卡带入参数无效")
    _text(change.get("seat"), "席位 ID", 120)
    _text(change.get("name"), "角色名", 100)
    _appearance(change.get("appearance", ""))
    _core_fields(change.get("core", {}))
    _archive_fields(change.get("archive", {}))
    validate_resource_keys(change.get("resourceKeys", {}))
    if type(change.get("replace")) is not bool:
        raise ValueError("覆盖标识无效")
    expected = change.get("expectedExistingDigest")
    if expected is not None and not isinstance(expected, str):
        raise ValueError("原有角色卡摘要无效")


_STACK_LINE = re.compile(
    r"(\s*(?:[-*•]\s*)?.+?\s*(?:[:：×xX]\s*))([0-9]{1,7})(\s*)"
)


def _consume_item(lines, item):
    if item in lines:
        index = lines.index(item)
        match = _STACK_LINE.fullmatch(lines[index])
        if match and int(match[2]) > 0:
            remaining = int(match[2]) - 1
            if remaining:
                lines[index] = match[1] + str(remaining) + match[3]
            else:
                lines.pop(index)
            return
        lines.pop(index)
        return
    # Imports commonly describe stacks as "药水：2" or "药水 ×2".
    stack = re.compile(
        r"(\s*(?:[-*•]\s*)?" + re.escape(item) + r"\s*(?:[:：×xX]\s*))([0-9]{1,7})(\s*)"
    )
    for index, line in enumerate(lines):
        match = stack.fullmatch(line)
        if match and int(match[2]) > 0:
            remaining = int(match[2]) - 1
            if remaining:
                lines[index] = match[1] + str(remaining) + match[3]
            else:
                lines.pop(index)
            return
    raise ValueError("背包中没有该物品")


def _change(room, game, card, actor, change, emit, *, exclude_request_id=None):
    kind = change.get("kind")
    if kind == "core":
        key = _text(change.get("key"), "数值名称", 80)
        action = change.get("action", "set")
        old = card["core"].get(key, 0)
        if action == "set":
            new = _num(change.get("value"))
        elif action == "delta":
            new = old + _num(change.get("value"))
        elif action == "half":
            new = old // 2
        else:
            raise ValueError("未知数值操作")
        if abs(new) > 1000000:
            raise ValueError("数值超出范围")
        card["core"][key] = new
        note = f"{key}: {old} → {new}"
        hp_key, hp_max_key = _hp_keys(card)
        if hp_key and key == hp_key:
            if new < old and game.get("encounters"):
                import battle_effects

                battle_effects.damage(room, (card["id"],))
            max_hp = card["core"].get(hp_max_key, 0) if hp_max_key else 0
            note += _hp_warning(old, new, max_hp)
    elif kind == "st_batch":
        entries = change.get("entries")
        if (
            not isinstance(entries, list)
            or not 1 <= len(entries) <= 100
            or any(not isinstance(item, dict) for item in entries)
        ):
            raise ValueError("批量录卡格式无效")
        pairs = [
            (_text(item.get("key"), "数值名称", 80), _num(item.get("value")))
            for item in entries
        ]
        if len({k for k, _ in pairs}) != len(pairs):
            raise ValueError("批量录卡包含重复数值名称")
        old_core = dict(card["core"])
        parts = []
        for key, new in pairs:
            card["core"][key] = new
            parts.append(f"{key}:{new}")
        preview = "、".join(parts[:6]) + (
            f" 等 {len(parts)} 项" if len(parts) > 6 else ""
        )
        note = f"批量录卡（{preview}）"
        hp_key, hp_max_key = _hp_keys(card)
        if hp_key and any(k == hp_key for k, _ in pairs) and hp_key in old_core:
            max_hp = card["core"].get(hp_max_key, 0) if hp_max_key else 0
            if card["core"][hp_key] < old_core[hp_key] and game.get("encounters"):
                import battle_effects

                battle_effects.damage(room, (card["id"],))
            note += _hp_warning(old_core[hp_key], card["core"][hp_key], max_hp)
    elif kind == "archive":
        key = _text(change.get("key"), "栏目", 80)
        if change.get("remove"):
            card["archive"].pop(key, None)
            card["shares"].pop(key, None)
            note = key + " 已移除"
        else:
            value = str(change.get("value", ""))
            if len(value) > 20000:
                raise ValueError("栏目内容过长")
            card["archive"][key] = value
            note = key + " 已更新"
    elif kind == "item":
        item = _text(change.get("item"), "物品名称", 120)
        if "\n" in item or "\r" in item:
            raise ValueError("物品名称不能换行")
        action = change.get("action")
        lines = [line for line in card["archive"].get("背包", "").splitlines() if line]
        if action == "add":
            lines.append(item)
        elif action == "remove":
            _consume_item(lines, item)
        else:
            raise ValueError("未知物品操作")
        value = "\n".join(lines)
        if len(value) > 20000:
            raise ValueError("背包内容过长")
        card["archive"]["背包"] = value
        note = ("获得" if action == "add" else "消耗/移除") + "物品：" + item
    elif kind == "archive_sync":
        if change.get("base") != archive_hash(card["archive"]):
            raise ValueError("角色卡版本冲突")
        archive = _archive_fields(change.get("archive"))
        card["archive"] = archive
        card["shares"] = {k: v for k, v in card["shares"].items() if k in archive}
        note = "完整档案已同步"
    elif kind == "import":
        numbers = _core_fields(change.get("core"))
        sections = _archive_fields(change.get("archive"))
        archive = dict(card["archive"])
        for key, value in sections.items():
            old = archive.get(key, "")
            archive[key] = (
                "\n".join(filter(None, (old, value))) if old != value else old
            )
        # Validate the complete merged card before changing either layer.
        archive = _archive_fields(archive)
        card["core"].update(numbers)
        card["archive"] = archive
        card["shares"] = {k: v for k, v in card["shares"].items() if k not in sections}
        note = f"导入角色卡（{len(numbers)} 项数值、{len(sections)} 个栏目）"
    elif kind == "appearance":
        card["appearance"] = _appearance(change.get("value"))
        note = "公开外貌已更新"
    elif kind == "resource_key":
        resource = change.get("resource")
        if not isinstance(resource, str) or resource not in _RESOURCE_KEYS:
            raise ValueError("资源类型无效")
        value = change.get("key", "")
        if not isinstance(value, str) or len(value) > 80:
            raise ValueError("资源数值名称无效")
        keys = card.setdefault("resourceKeys", {})
        if value.strip():
            keys[resource] = value.strip()
        else:
            keys.pop(resource, None)
        note = "资源快捷键已更新"
    elif kind == "status":
        status = _status(change)
        name, rounds = status["name"], status["rounds"]
        card["statuses"] = [x for x in card["statuses"] if x["name"] != name]
        if not change.get("remove"):
            card["statuses"].append(status)
        note = name + (
            " 已移除" if change.get("remove") else f"（{rounds or '持续'}轮）"
        )
    elif kind == "card_rename":
        new_name = _text(change.get("name"), "角色名", 100)
        old_name = card["name"]
        card["name"] = new_name
        _record(
            room,
            game,
            card,
            actor,
            f"角色改名：{old_name} → {new_name}",
            {"kind": "card_rename", "from": old_name, "to": new_name},
            emit,
        )
        return
    elif kind == "card_delete":
        cid = card["id"]
        name = card["name"]
        del game["cards"][cid]
        game["requests"] = [
            r
            for r in game["requests"]
            if not (
                r["card"] == cid
                and r["status"] == "pending"
                and r["id"] != exclude_request_id
            )
        ]
        for unit in game["initiative"]:
            if unit.get("card") == cid:
                unit["card"] = None
        _record(
            room,
            game,
            card,
            actor,
            f"删除角色卡：{name}",
            {"kind": "card_delete", "name": name},
            emit,
        )
        return
    else:
        raise ValueError("未知变更类型")
    _record(room, game, card, actor, note, copy.deepcopy(change), emit)


def _apply_library_import(
    room,
    g,
    card_key,
    actor,
    change,
    emit,
    *,
    exclude_request_id=None,
    requester_seat_id=None,
):
    from room import room_ruleset

    _validate_library_import(change)
    if "targetRuleset" in change and change["targetRuleset"] != room_ruleset(room):
        raise ValueError("战役规则已变化，请驳回申请并让玩家重新预览带入")
    target_sid = change["seat"]
    target_seat = room.get("seats", {}).get(target_sid)
    if target_seat is None or target_seat.get("role") == "observer":
        raise ValueError("目标席位已离开或不可用，无法应用个人卡带入")
    if requester_seat_id is not None and requester_seat_id != target_sid:
        requester_seat = room.get("seats", {}).get(requester_seat_id)
        if not requester_seat or not _gm(requester_seat, "cards"):
            raise PermissionError("无权将个人卡带入其他席位")
    existing = seat_card(g, target_sid)
    if existing is not None and (
        existing.get("npc") or existing.get("seat") != target_sid
    ):
        raise ValueError("目标席位标识已被其他角色卡占用，无法覆盖")
    expected_card_key = existing["id"] if existing is not None else target_sid
    if card_key is not None and card_key != expected_card_key:
        raise ValueError("待审核个人卡申请与目标席位不一致，无法应用")
    if not change["replace"]:
        if existing is not None:
            raise ValueError(
                "目标席位已有角色卡，为防止静默覆盖已拒绝自动应用，请驳回后重新确认覆盖"
            )
    else:
        if existing is None:
            raise ValueError("目标席位原角色卡已被删除，请驳回后重新带入")
        expected_digest = change.get("expectedExistingDigest")
        if not expected_digest or card_snapshot_digest(existing) != expected_digest:
            raise ValueError(
                "目标席位原角色卡已发生变更，为防止覆盖未确认改动已拒绝应用，请驳回后重新预览带入"
            )
    if existing is None:
        key = target_sid
        card = {
            "id": key,
            "seat": target_sid,
            "name": _text(change["name"], "角色名", 100),
            "npc": False,
            "public": False,
            "appearance": _appearance(change.get("appearance", "")),
            "core": _core_fields(change.get("core", {})),
            "archive": _archive_fields(change.get("archive", {})),
            "resourceKeys": validate_resource_keys(change.get("resourceKeys", {})),
            "statuses": [],
            "shares": {},
        }
        g["cards"][key] = card
        action_label = f"从个人卡库带入角色卡：{card['name']}"
    else:
        card = existing
        card["name"] = _text(change["name"], "角色名", 100)
        card["appearance"] = _appearance(change.get("appearance", ""))
        card["core"] = _core_fields(change.get("core", {}))
        card["archive"] = _archive_fields(change.get("archive", {}))
        card["resourceKeys"] = validate_resource_keys(change.get("resourceKeys", {}))
        card["statuses"] = []
        card["shares"] = {}
        action_label = f"从个人卡库覆盖角色卡：{card['name']}"
    # An edit on the previous card must not be approved against its replacement.
    # Keep the author's work in normal, seat-scoped request history.
    retained = []
    for req in g["requests"]:
        if req["status"] == "pending" and req["id"] != exclude_request_id:
            if req["change"].get("kind") == "library_import":
                if req["change"].get("seat") == target_sid:
                    continue
            elif existing is not None and req["card"] == card["id"]:
                req.update(status="cancelled", reason="card_replaced")
        retained.append(req)
    g["requests"] = retained
    _record(
        room,
        g,
        card,
        actor,
        action_label,
        {
            "kind": "library_import",
            "seat": target_sid,
            "name": card["name"],
            "replace": existing is not None,
            "coreCount": len(card["core"]),
            "archiveCount": len(card["archive"]),
            "sourceRuleset": change.get("sourceRuleset"),
        },
        emit,
    )
    return card


def _submit_changes(room, g, card, seat, changes, pending_message, emit):
    for change in changes:
        _validate_change(card, change)
    if not _gm(seat, "cards") and room.get("settings", {}).get("cardApproval", False):
        created = [
            {
                "id": _id(),
                "card": card["id"],
                "seat": seat["id"],
                "change": copy.deepcopy(change),
                "status": "pending",
            }
            for change in changes
        ]
        _enqueue_requests(g, created)
        emit(pending_message, _audience(room, seat["id"]))
        return {
            "status": "pending",
            "pending": True,
            "requestId": created[0]["id"],
            "requestIds": [item["id"] for item in created],
        }
    for change in changes:
        _change(room, g, card, seat, change, emit)
    return None


def _spawn_template(room, g, seat, data, emit):
    _require_gm(seat, "modules")
    _require_gm(seat, "cards")
    template = room.get("modules", {}).get(str(data.get("template")))
    if not template or template.get("kind") not in ("npc", "monster"):
        raise ValueError("NPC 或怪物模板不存在")
    initiative = data.get("initiative", False)
    hidden = data.get("hidden", True)
    if type(initiative) is not bool or type(hidden) is not bool:
        raise ValueError("先攻或隐藏标识无效")
    if initiative:
        _require_gm(seat, "combat")
    score = _num(data.get("score", 0), "先攻")
    name = _text(data.get("name", template["name"]), "角色名", 100)
    fields = template_fields(template)
    notes = template.get("text", "")
    archive = fields["archive"]
    for offset in range(0, len(notes), 20000):
        number = 1 + offset // 20000
        label = "模板备注" if number == 1 else f"模板备注（{number}）"
        while label in archive:
            number += 1
            label = f"模板备注（{number}）"
        archive[label] = notes[offset : offset + 20000]
    _archive_fields(archive)
    key = _id()
    used = g["cards"].keys() | {u["id"] for u in g["initiative"]}
    while key in used:
        key = _id()
    card = {
        "id": key,
        "seat": None,
        "name": name,
        "npc": True,
        "public": False,
        "shares": {},
        **fields,
    }
    g["cards"][key] = card
    _record(room, g, card, seat, "从模板创建角色卡", {"template": template["id"]}, emit)
    if initiative:
        apply(
            room,
            seat,
            "game.unit",
            {"id": key, "card": key, "name": name, "score": score, "hidden": hidden},
            emit,
        )
    return {"card": key, "unit": key if initiative else None}


def apply(room, seat, op, data, emit):
    """Apply a game.* operation; ``emit(text, audience=None)`` records events."""
    g = _state(room)
    data = data or {}
    sid = seat["id"]
    if seat.get("role") == "observer":
        raise PermissionError("旁观者不能修改游戏状态")
    if op == "game.mode":
        _require_gm(seat, "combat")
        mode = data.get("mode")
        if mode not in ("free", "combat"):
            raise ValueError("未知模式")
        was_mode = g.get("mode", "free")
        g.update(mode=mode, proxy=None, reaction=None)
        g.pop("resumeAfter", None)
        g.pop("resumeSkip", None)
        if mode == "combat" and (was_mode != "combat" or not g["round"]):
            g.update(round=1, current=None, ended=False)
        elif mode == "free":
            g.update(current=None, ended=False)
        emit("进入" + ("战斗轮" if mode == "combat" else "自由叙事"))
    elif op == "game.roll":
        raw_expr = data.get("expression")
        explicit_expr = isinstance(raw_expr, str) and bool(raw_expr.strip())
        expr = str(raw_expr) if explicit_expr else "1d20"
        macro = g["macros"].get(expr) if explicit_expr else None
        private_macro = False
        if macro:
            if isinstance(macro, dict):
                if macro.get("visibility") == "gm" and not _gm(seat, "combat"):
                    raise ValueError("骰式格式应为 2d6+3 或 1d20-1")
                private_macro = macro.get("visibility") == "gm"
                expr = macro["expression"]
            else:  # Existing macros were public.
                expr = macro
        system = data.get("system", "generic")
        if system not in ("generic", "coc", "dnd"):
            raise ValueError("未知规则")
        card_id = data.get("card", sid)
        if g["collecting"] and data.get("initiative") is True:
            if sid in g.get("collectedSeats", []):
                raise ValueError("本轮先攻收集已提交过先攻骰，不能重复掷骰")
            # Collected initiative belongs to the submitting seat, never a proxy.
            if "card" in data or data.get("attribute"):
                source = g["cards"].get(str(card_id))
                if not source or source.get("npc") or not _own(seat, source):
                    raise ValueError("先攻收集只能使用本人角色卡，请切换角色卡或取消绑定")
        target = data.get("target")
        attribute_value = None
        if data.get("attribute"):
            card = _card(g, card_id)
            if not _read_card(seat, card):
                raise PermissionError("无法读取该角色的数值")
            key = _text(data["attribute"], "属性", 80)
            if key not in card["core"]:
                raise ValueError("属性不存在")
            attribute_value = card["core"][key]
        raw_bonus = data.get("bonus")
        has_nonzero_bonus = False
        if raw_bonus not in (None, "") and not (
            isinstance(raw_bonus, str) and not raw_bonus.strip()
        ):
            has_nonzero_bonus = _num(raw_bonus, "奖惩骰") != 0
        expr_compact = re.sub(r"\s+", "", expr.lower())
        is_coc_percentile_expr = bool(re.fullmatch(r"1?d100(?:[+-]0+)*", expr_compact))
        dnd_chat_detail = None
        if system == "coc":
            if (
                explicit_expr
                and not is_coc_percentile_expr
                and attribute_value is None
                and target in (None, "")
                and not has_nonzero_bonus
            ):
                total, detail = _dice(expr)
            else:
                total, detail = _coc_roll(data.get("bonus", 0))
                expr = "CoC 百分骰"
        elif system == "dnd":
            advantage = data.get("advantage", "normal")
            if advantage not in ("normal", "advantage", "disadvantage"):
                raise ValueError("优势状态无效")
            tail, advantage = _parse_d20_expr(expr, advantage)
            use_dnd_d20 = attribute_value is not None or (
                tail is not None
                and (advantage != "normal" or (not macro and "modifier" in data)
                     or data.get("initiative") is True)
            )
            if use_dnd_d20:
                base = 0
                if attribute_value is not None:
                    default_mode = "score" if key.casefold() in _DND_ABILITY_SCORES else "modifier"
                    mode = data.get("attributeMode", default_mode)
                    if mode not in ("score", "modifier"):
                        raise ValueError("角色数值类型无效")
                    base = (attribute_value - 10) // 2 if mode == "score" else attribute_value
                    # Card checks take their base only from the card, never a stale free expression.
                    tail = ""
                if target in (None, "") and data.get("initiative") is not True:
                    target = room.get("settings", {}).get("dndDC")
                total, detail = _dnd_check(tail, advantage, base, data.get("modifier"))
                primary = detail[0]
                expr = {
                    "normal": "1d20",
                    "advantage": "优势 2d20",
                    "disadvantage": "劣势 2d20",
                }[advantage]
                expr += "".join(("+" if d["sign"] > 0 else "-") + d["dice"] for d in detail[1:])
                dnd_chat_detail = (primary["values"], primary["chosen"], primary["modifier"], advantage)
            else:
                total, detail = _dice(expr)
                raw_modifier = data.get("modifier")
                if raw_modifier not in (None, "") and not (
                    isinstance(raw_modifier, str) and not raw_modifier.strip()
                ):
                    extra_mod = _num(raw_modifier, "检定修正")
                    if extra_mod != 0:
                        total += extra_mod
                        detail.append({"modifier": extra_mod})
                        expr = f"{expr.strip()}{extra_mod:+d}"
                if (
                    len(detail) >= 1
                    and detail[0].get("dice") in ("1d20", "d20")
                    and detail[0].get("sign") == 1
                    and all("modifier" in d for d in detail[1:])
                ):
                    nat = detail[0]["values"][0]
                    mod_sum = sum(d["modifier"] for d in detail[1:])
                    dnd_chat_detail = ([nat], nat, mod_sum, "normal")
        else:
            total, detail = _dice(expr)
        if system != "dnd" and attribute_value is not None:
            target = attribute_value
        audience = data.get("audience")
        if data.get("visibility") == "kp_only":
            if seat.get("role") != "kp":
                raise PermissionError("仅主主持可以进行仅 KP 可见的暗骰")
            audience = _gm_ids(room, "kp_only")
        elif data.get("visibility") not in (None, "public", "self_gm"):
            raise ValueError("骰点可见范围无效")
        elif data.get("visibility") == "self_gm":
            audience = data.get("audience", [])
        if audience is not None:
            if not isinstance(audience, list) or any(
                not isinstance(x, str) or x not in room["seats"] for x in audience
            ):
                raise ValueError("暗骰对象无效")
            if data.get("visibility") != "kp_only":
                # A PL's own dark roll remains visible; hosts receive it by role
                # unless the caller explicitly included them as a recipient.
                owner = [] if _gm(seat, "combat") else [sid]
                audience = _audience(room, *owner, *audience, permission="combat")
        if private_macro and (
            audience is None
            or any(
                not _gm(room["seats"][recipient], "combat") for recipient in audience
            )
        ):
            raise ValueError("主持专用宏只能向主持团队暗骰")
        if (
            audience is None
            and str(card_id) in g["cards"]
            and _hidden_card(g, g["cards"][str(card_id)])
        ):
            raise ValueError("隐藏单位的骰点必须使用暗骰")
        result = (
            _check_result(total, _num(target, "检定目标"), system)
            if target not in (None, "")
            else None
        )
        roll = {
            "id": _id(),
            "seat": sid,
            "card": str(card_id),
            "expression": expr,
            "total": total,
            "detail": detail,
            "system": system,
            "target": _num(target) if target not in (None, "") else None,
            "result": result,
            "label": str(data.get("label", ""))[:120],
            "audience": list(audience) if audience is not None else None,
            "acl": copy.deepcopy(audience.acl)
            if isinstance(audience, Audience)
            else None,
        }
        g["rolls"].append(roll)
        if len(g["rolls"]) > MAX_ROLLS:
            del g["rolls"][:-MAX_ROLLS]
        if dnd_chat_detail is not None:
            values, chosen, modifier, advantage = dnd_chat_detail
            roll_part = (
                f"{values[0]}/{values[1]}→{chosen}"
                if advantage != "normal"
                else f"d20={chosen}"
            )
            mod_part = f"{modifier:+d}" if modifier else ""
            for item in detail[1:]:
                if "values" in item:
                    sign = "+" if item["sign"] > 0 else "-"
                    mod_part += sign + item["dice"] + "(" + "+".join(map(str, item["values"])) + ")"
            tags = []
            if result:
                tags.append(result)
            if chosen == 20:
                tags.append("自然20")
            elif chosen == 1:
                tags.append("自然1")
            suffix = f"（{' · '.join(tags)}）" if tags else ""
            emit(
                f"{seat['name']} 掷出 {expr} [{roll_part}{mod_part}] = {total}{suffix}",
                audience,
            )
        else:
            emit(
                f"{seat['name']} 掷出 {expr} = {total}"
                + (f"（{result}）" if result else ""),
                audience,
            )
        if g["collecting"] and (data.get("initiative") is True):
            collected = g.setdefault("collectedSeats", [])
            unit = next((u for u in g["initiative"] if u.get("seat") == sid), None)
            if unit is None and audience is None:
                own_card = next(
                    (
                        c
                        for c in g["cards"].values()
                        if not c.get("npc") and c.get("seat") == sid
                    ),
                    None,
                )
                unit = {
                    "id": _id(),
                    "name": own_card["name"] if own_card else seat["name"],
                    "seat": sid,
                    "score": total,
                    "hidden": False,
                    "active": True,
                    "controller": None,
                    "card": own_card["id"] if own_card else None,
                }
                g["initiative"].append(unit)
                g["initiative"].sort(key=lambda u: u["score"], reverse=True)
                collected.append(sid)
            elif unit and (audience is None or unit["hidden"]):
                unit["score"] = total
                g["initiative"].sort(key=lambda u: u["score"], reverse=True)
                collected.append(sid)
        if not _visible_roll(roll, seat):
            return {"accepted": True}
        return {key: roll[key] for key in ("id", "total", "result", "expression")}
    elif op == "game.macro":
        _require_gm(seat, "combat")
        name = _text(data.get("name"), "宏名称", 80)
        if data.get("delete"):
            g["macros"].pop(name, None)
        else:
            expr = _text(data.get("expression"), "骰式", 120)
            # Validate grammar without using a roll as an authoritative event.
            if not re.fullmatch(
                r"\s*\d*d\d+(?:\s*[+-]\s*(?:\d*d\d+|\d+))*\s*", expr.lower()
            ):
                raise ValueError("无效宏骰式")
            visibility = data.get("visibility", "public")
            if visibility not in ("public", "gm"):
                raise ValueError("宏可见性无效")
            g["macros"][name] = {"expression": expr, "visibility": visibility}
        emit("规则宏已更新", _gm_ids(room, "combat"))
    elif op == "game.collect":
        _require_gm(seat, "combat")
        g["collecting"] = bool(data.get("enabled"))
        g["collectedSeats"] = []
        emit("先攻收集" + ("已开启" if g["collecting"] else "已结束"))
    elif op == "game.unit":
        _require_gm(seat, "combat")
        uid = str(data.get("id") or _id())
        existing = next((u for u in g["initiative"] if u["id"] == uid), None)
        unit = copy.deepcopy(existing) if existing else {"id": uid, "active": True}
        unit.update(
            name=_text(data.get("name", unit.get("name")), "单位名称", 100),
            seat=data.get("seat", unit.get("seat")),
            score=_num(data.get("score", unit.get("score", 0))),
            hidden=bool(data.get("hidden", unit.get("hidden", False))),
            active=bool(data.get("active", unit.get("active", True))),
            controller=data.get("controller", unit.get("controller")),
            card=data.get("card", unit.get("card")),
        )
        if unit["seat"] and unit["seat"] not in room["seats"]:
            raise ValueError("席位不存在")
        if unit["controller"] and unit["controller"] not in room["seats"]:
            raise ValueError("代理席位不存在")
        if unit["card"] and unit["card"] not in g["cards"]:
            raise ValueError("角色卡不存在")
        # Regranting the same seat during a turn must not resurrect old move requests.
        if (existing and g.get("current") == uid
                and any(existing.get(k) != unit[k] for k in ("controller", "seat", "hidden", "active"))):
            g["controlRevision"] = g.get("controlRevision", 0) + 1
        score_changed = existing is None or unit["score"] != existing["score"]
        if (
            existing
            and existing.get("active", True)
            and not unit["active"]
            and g["current"] == existing["id"]
        ):
            active_before = [u for u in g["initiative"] if u["active"]]
            cur_idx = next(
                (i for i, u in enumerate(active_before) if u["id"] == existing["id"]),
                -1,
            )
            if cur_idx >= 0:
                g["resumeSkip"] = [u["id"] for u in active_before[:cur_idx]]
                g.pop("resumeAfter", None)
            g.update(current=None, ended=False)
            if g.get("proxy") and g["proxy"].get("unit") == existing["id"]:
                g["proxy"] = None
        elif not unit["active"] and g.get("proxy") and g["proxy"].get("unit") == uid:
            g["proxy"] = None
        if existing:
            existing.update(unit)
        else:
            g["initiative"].append(unit)
        if score_changed:
            g["initiative"].sort(key=lambda u: u["score"], reverse=True)
        emit(
            "先攻表已更新" if not unit["hidden"] else "隐藏先攻单位已更新",
            _gm_ids(room, "combat") if unit["hidden"] else None,
        )
    elif op == "game.unit_batch":
        _require_gm(seat, "combat")
        entries = data.get("units")
        if (
            not isinstance(entries, list)
            or not 1 <= len(entries) <= 50
            or any(not isinstance(e, dict) for e in entries)
        ):
            raise ValueError("批量单位应为 1 至 50 项")
        staged = copy.deepcopy(room)
        events = []
        for entry in entries:
            apply(
                staged,
                seat,
                "game.unit",
                entry,
                lambda text, audience=None: events.append((text, audience)),
            )
        room["game"] = staged["game"]
        for text, audience in events:
            emit(text, audience)
    elif op == "game.initiative_auto":
        _require_gm(seat, "combat")
        ids = data.get("ids")
        if (
            not isinstance(ids, list)
            or not 1 <= len(ids) <= 50
            or any(not isinstance(x, str) for x in ids)
            or len(set(ids)) != len(ids)
        ):
            raise ValueError("请选择 1 至 50 个不同单位")
        staged = copy.deepcopy(room)
        events = []
        for uid in ids:
            unit = _unit(staged["game"], uid)
            roll_data = {
                "expression": data.get("expression", "1d20"),
                "label": unit["name"] + " 先攻",
            }
            if unit["hidden"]:
                roll_data["audience"] = []
            apply(
                staged,
                seat,
                "game.roll",
                roll_data,
                lambda text, audience=None: events.append((text, audience)),
            )
            roll_id = staged["game"]["rolls"][-1]["id"]
            apply(
                staged,
                seat,
                "game.initiative_roll",
                {"id": uid, "roll": roll_id},
                lambda text, audience=None: events.append((text, audience)),
            )
        room["game"] = staged["game"]
        for text, audience in events:
            emit(text, audience)
    elif op == "game.initiative_roll":
        _require_gm(seat, "combat")
        unit = _unit(g, data.get("id"))
        roll = next((r for r in g["rolls"] if r["id"] == data.get("roll")), None)
        if not roll or not _visible_roll(roll, seat):
            raise ValueError("骰点不存在或不可见")
        if roll["audience"] is not None and not unit["hidden"]:
            raise ValueError("暗骰只能录入隐藏单位的先攻")
        unit["score"] = roll["total"]
        g["initiative"].sort(key=lambda u: u["score"], reverse=True)
        emit(
            "先攻骰已录入",
            _gm_ids(room, "combat")
            if unit["hidden"] or roll["audience"] is not None
            else None,
        )
    elif op == "game.contest":
        first = next((r for r in g["rolls"] if r["id"] == data.get("first")), None)
        second = next((r for r in g["rolls"] if r["id"] == data.get("second")), None)
        if (
            not first
            or not second
            or not all(_visible_roll(r, seat) for r in (first, second))
        ):
            raise ValueError("对抗骰不存在或不可见")
        # CoC compares success tiers first; ties remain a GM decision.
        tiers = {
            "大失败": 0,
            "失败": 1,
            "成功": 2,
            "困难成功": 3,
            "极难成功": 4,
            "大成功": 5,
        }
        if first["system"] == second["system"] == "coc":
            if first["result"] and second["result"]:
                a, b = tiers[first["result"]], tiers[second["result"]]
                if a < 2 and b < 2:
                    outcome = "双方均未成功，请主持裁决"
                else:
                    outcome = (
                        "第一方胜出"
                        if a > b
                        else "第二方胜出"
                        if b > a
                        else "平局，请主持裁决"
                    )
            else:
                a, b = first["total"], second["total"]
                outcome = (
                    "第一方胜出"
                    if a < b
                    else "第二方胜出"
                    if b < a
                    else "平局，请主持裁决"
                )
        else:
            a, b = first["total"], second["total"]
            outcome = (
                "第一方胜出"
                if a > b
                else "第二方胜出"
                if b > a
                else "平局，请主持裁决"
            )
        private = [r for r in (first, second) if r["audience"] is not None]
        audience = None
        if private:
            recipients = set.intersection(*(set(r["audience"]) for r in private))
            acls = [
                r.get("acl") or {"direct": [r.get("seat")], "permission": "combat"}
                for r in private
            ]
            direct = (
                set.intersection(*(set(a.get("direct", [])) for a in acls)) & recipients
            )
            permission = (
                "kp_only"
                if any(a.get("permission") == "kp_only" for a in acls)
                else "combat"
            )
            audience = Audience(
                sorted(recipients), direct=sorted(direct), permission=permission
            )
        emit("对抗检定：" + outcome, audience)
    elif op == "game.unit_remove":
        _require_gm(seat, "combat")
        u = _unit(g, data.get("id"))
        if g["current"] == u["id"]:
            active_before = [item for item in g["initiative"] if item["active"]]
            cur_idx = next(
                (i for i, item in enumerate(active_before) if item["id"] == u["id"]),
                -1,
            )
            if cur_idx >= 0:
                g["resumeSkip"] = [item["id"] for item in active_before[:cur_idx]]
                g.pop("resumeAfter", None)
            g["current"] = None
            g["proxy"] = None
            g["ended"] = False
        elif g.get("proxy") and g["proxy"].get("unit") == u["id"]:
            g["proxy"] = None
        g["initiative"].remove(u)
        emit("先攻单位已移除", _gm_ids(room, "combat") if u["hidden"] else None)
    elif op == "game.order":
        _require_gm(seat, "combat")
        ids = data.get("ids")
        if (
            not isinstance(ids, list)
            or len(ids) != len(g["initiative"])
            or set(ids) != {u["id"] for u in g["initiative"]}
        ):
            raise ValueError("先攻顺序必须包含所有单位且不能重复")
        by_id = {u["id"]: u for u in g["initiative"]}
        g["initiative"] = [by_id[x] for x in ids]
        emit(
            "先攻顺序已调整",
            _gm_ids(room, "combat")
            if any(u["hidden"] for u in g["initiative"])
            else None,
        )
    elif op == "game.next":
        _require_gm(seat, "combat")
        if g["mode"] != "combat":
            raise ValueError("请先进入战斗轮")
        active = [u for u in g["initiative"] if u["active"]]
        if not active:
            raise ValueError("没有可行动单位")
        current = next((i for i, u in enumerate(active) if u["id"] == g["current"]), -1)
        wrapped = False
        if current >= 0:
            next_i = (current + 1) % len(active)
            wrapped = next_i == 0
        elif "resumeSkip" in g:
            acted_ids = set(g.pop("resumeSkip") or ())
            g.pop("resumeAfter", None)
            resume_i = next(
                (i for i, u in enumerate(active) if u["id"] not in acted_ids), None
            )
            if resume_i is not None:
                next_i = resume_i
            else:
                next_i = 0
                wrapped = True
        elif "resumeAfter" in g:
            remaining_ids = set(g.pop("resumeAfter") or ())
            resume_i = next(
                (i for i, u in enumerate(active) if u["id"] in remaining_ids), None
            )
            if resume_i is not None:
                next_i = resume_i
            else:
                next_i = 0
                wrapped = True
        else:
            next_i = 0
        if wrapped:
            g["round"] += 1
            for card in g["cards"].values():
                for status in card["statuses"]:
                    if status["rounds"] > 0:
                        status["rounds"] -= 1
                        if status["rounds"] == 0:
                            status["expired"] = True
                            emit(
                                f"{card['name']} 的状态 {status['name']} 已到期，请裁决",
                                _audience(room, card.get("seat")),
                            )
        u = active[next_i]
        g.pop("resumeAfter", None)
        g.pop("resumeSkip", None)
        g.update(current=u["id"], reaction=None, proxy=None, ended=False)
        emit(
            f"第 {g['round']} 轮：{u['name']} 行动",
            _gm_ids(room, "combat") if u["hidden"] else None,
        )
    elif op == "game.focus":
        _require_gm(seat, "combat")
        if g["mode"] != "combat":
            raise ValueError("请先进入战斗轮")
        u = _unit(g, data.get("id"))
        if not u["active"]:
            raise ValueError("单位已退场")
        g.pop("resumeAfter", None)
        g.pop("resumeSkip", None)
        g.update(current=u["id"], reaction=None, proxy=None, ended=False)
        emit(f"点名 {u['name']} 行动", _gm_ids(room, "combat") if u["hidden"] else None)
    elif op == "game.end_turn":
        if g["mode"] != "combat":
            raise ValueError("当前没有行动单位")
        reaction = g.get("reaction")
        if reaction and reaction.get("seat") == sid:
            g["reaction"] = None
            emit(f"{seat['name']} 完成了临时响应")
            return {"reactionEnded": True}
        if not g["current"]:
            raise ValueError("当前没有行动单位")
        u = _unit(g, g["current"])
        if not _gm(seat, "combat") and sid not in (u.get("seat"), u.get("controller")):
            raise PermissionError("无权结束此单位的行动")
        if g.get("ended"):
            raise ValueError("该单位已结束行动")
        g.update(proxy=None, reaction=None, ended=True)
        emit(
            f"{u['name']} 行动结束，返回中立主持",
            _gm_ids(room, "combat") if u["hidden"] else None,
        )
    elif op == "game.reaction":
        if data.get("complete"):
            current_reaction = g.get("reaction")
            if not _gm(seat, "combat") and (
                not current_reaction or current_reaction.get("seat") != sid
            ):
                raise PermissionError("无权结束当前临时响应")
            if data.get("seat") is not None and data.get("seat") not in room["seats"]:
                raise ValueError("席位不存在")
            g["reaction"] = None
            emit("临时响应已结束")
        else:
            _require_gm(seat, "combat")
            target = data.get("seat")
            if target not in room["seats"]:
                raise ValueError("席位不存在")
            g["reaction"] = {
                "seat": target,
                "reason": str(data.get("reason", ""))[:300],
            }
            emit("临时响应已点名")
    elif op == "game.proxy":
        uid = data.get("id")
        if uid is None:
            _require_gm(seat, "combat")
            g["proxy"] = None
        else:
            unit = _unit(g, uid)
            if not _gm(seat, "combat") and unit.get("controller") != sid:
                raise PermissionError("无权代理该单位")
            if g["mode"] != "combat" or g["current"] != uid:
                raise ValueError("只能代理当前行动单位")
            if g.get("ended"):
                raise ValueError("该单位已结束行动")
            g["proxy"] = {"unit": uid, "seat": sid}
        emit("主持代理状态已切换", _gm_ids(room, "combat"))
    elif op == "game.spawn_template":
        return _spawn_template(room, g, seat, data, emit)
    elif op == "game.card_create":
        key = str(data.get("id") or (_id() if data.get("npc") else sid))
        owner = data.get("seat", sid)
        if data.get("npc") or owner != sid or key != sid:
            _require_gm(seat, "cards")
        if key in g["cards"]:
            raise ValueError("角色卡已存在")
        if owner is not None and owner not in room["seats"]:
            raise ValueError("席位不存在")
        card = {
            "id": key,
            "seat": owner,
            "name": _text(data.get("name", seat.get("name")), "角色名", 100),
            "npc": bool(data.get("npc", False)),
            "public": False,
            "core": {},
            "archive": {},
            "statuses": [],
            "shares": {},
        }
        g["cards"][key] = card
        if not card["npc"] and owner is not None:
            g["requests"] = [
                r
                for r in g["requests"]
                if not (
                    r["status"] == "pending"
                    and (r.get("change") or {}).get("kind") == "library_import"
                    and (r.get("change") or {}).get("replace") is False
                    and (
                        r["card"] == owner
                        or (r.get("change") or {}).get("seat") == owner
                    )
                )
            ]
        _record(room, g, card, seat, "创建角色卡", {}, emit)
    elif op == "game.card_rename":
        card = _card(g, data.get("card", sid))
        if not _read_card(seat, card):
            raise PermissionError("无权修改角色卡")
        new_name = _text(data.get("name"), "角色名", 100)
        change = {"kind": "card_rename", "name": new_name}
        _validate_change(card, change)
        if not _gm(seat, "cards") and room.get("settings", {}).get(
            "cardApproval", False
        ):
            request = {
                "id": _id(),
                "card": card["id"],
                "seat": sid,
                "change": change,
                "status": "pending",
            }
            _enqueue_requests(g, [request])
            emit("角色卡改名待审核", _audience(room, sid))
            return {"status": "pending", "pending": True, "requestId": request["id"]}
        _change(room, g, card, seat, change, emit)
        return {"card": card["id"], "name": new_name}
    elif op == "game.card_delete":
        card = _card(g, data.get("card", sid))
        if not _read_card(seat, card):
            raise PermissionError("无权删除角色卡")
        change = {"kind": "card_delete"}
        _validate_change(card, change)
        if not _gm(seat, "cards") and room.get("settings", {}).get(
            "cardApproval", False
        ):
            request = {
                "id": _id(),
                "card": card["id"],
                "seat": sid,
                "change": change,
                "status": "pending",
            }
            _enqueue_requests(g, [request])
            emit("角色卡删除待审核", _audience(room, sid))
            return {"status": "pending", "pending": True, "requestId": request["id"]}
        cid = card["id"]
        _change(room, g, card, seat, change, emit)
        return {"deleted": cid}
    elif op == "game.card_visibility":
        _require_gm(seat, "cards")
        card = _card(g, data.get("card"))
        if not card["npc"]:
            raise ValueError("只有 NPC 卡可设置公开状态")
        card["public"] = bool(data.get("public"))
        emit("NPC 卡可见性已更新", _gm_ids(room, "cards"))
    elif op == "game.st":
        card = _card(g, data.get("card", sid))
        if not _read_card(seat, card):
            raise PermissionError("无权修改角色卡")
        pairs = _parse_st(data.get("text"))
        change = {
            "kind": "st_batch",
            "entries": [{"key": key, "value": value} for key, value in pairs],
        }
        return _submit_changes(room, g, card, seat, [change], "批量录卡待审核", emit)
    elif op == "game.card_sync":
        card = _card(g, data.get("card", sid))
        if not _read_card(seat, card):
            raise PermissionError("无权同步角色卡")
        if data.get("base") != archive_hash(card["archive"]):
            raise ValueError("角色卡版本冲突")
        change = {
            "kind": "archive_sync",
            "base": data["base"],
            "archive": _archive_fields(data.get("archive")),
        }
        return _submit_changes(room, g, card, seat, [change], "角色卡同步待审核", emit)
    elif op in ("game.change", "game.request"):
        card = _card(g, data.get("card", sid))
        if not _read_card(seat, card):
            raise PermissionError("无权修改角色卡")
        change = data.get("change")
        _validate_change(card, change)
        if op == "game.request" or (
            not _gm(seat, "cards")
            and room.get("settings", {}).get("cardApproval", False)
        ):
            request = {
                "id": _id(),
                "card": card["id"],
                "seat": sid,
                "change": copy.deepcopy(change),
                "status": "pending",
            }
            _enqueue_requests(g, [request])
            emit("角色卡变更待审核", _audience(room, sid))
            return {"status": "pending", "pending": True, "requestId": request["id"]}
        else:
            _change(room, g, card, seat, change, emit)
    elif op == "game.card_import":
        change = data.get("change")
        _validate_library_import(change)
        target_sid = change["seat"]
        if target_sid not in room.get("seats", {}):
            raise ValueError("目标席位不存在")
        if target_sid != sid:
            _require_gm(seat, "cards")
        if room["seats"][target_sid].get("role") == "observer":
            raise ValueError("旁观者席位不能带入角色卡")
        existing = seat_card(g, target_sid)
        if existing is not None and (
            existing.get("npc") or existing.get("seat") != target_sid
        ):
            raise ValueError("目标席位标识已被其他角色卡占用，无法覆盖")
        target_card_id = existing["id"] if existing is not None else target_sid
        if not _gm(seat, "cards") and room.get("settings", {}).get(
            "cardApproval", False
        ):
            if any(
                r["status"] == "pending"
                and r.get("change", {}).get("kind") == "library_import"
                and (
                    r["card"] == target_card_id
                    or r.get("change", {}).get("seat") == target_sid
                )
                for r in g["requests"]
            ):
                raise ValueError(
                    "目标席位已有一条待审核的个人卡带入申请，请等待主持处理或先撤回原申请"
                )
            request = {
                "id": _id(),
                "card": target_card_id,
                "seat": sid,
                "change": copy.deepcopy(change),
                "status": "pending",
            }
            _enqueue_requests(g, [request])
            emit(
                f"个人角色卡{'覆盖' if change['replace'] else '带入'}待审核：{change['name']}",
                _audience(room, sid),
            )
            return {
                "status": "pending",
                "pending": True,
                "requestId": request["id"],
                "card": target_card_id,
                "seat": target_sid,
                "name": change["name"],
                "replaced": bool(change["replace"]),
                "sourceId": data.get("sourceId"),
                "sourceVersion": data.get("sourceVersion"),
            }
        card = _apply_library_import(room, g, target_card_id, seat, change, emit)
        return {
            "status": "applied",
            "pending": False,
            "card": card["id"],
            "seat": target_sid,
            "name": card["name"],
            "replaced": bool(change["replace"]),
            "sourceId": data.get("sourceId"),
            "sourceVersion": data.get("sourceVersion"),
        }
    elif op == "game.request_cancel":
        request = next((r for r in g["requests"] if r["id"] == data.get("id")), None)
        if not request or request["status"] != "pending":
            raise ValueError("待审核申请不存在或已处理")
        if request["seat"] != sid and not _gm(seat, "cards"):
            raise PermissionError("无权撤回该角色卡申请")
        request["status"] = "cancelled"
        emit("角色卡申请已撤回", _audience(room, request["seat"]))
        return {"cancelled": request["id"]}
    elif op == "game.review":
        _require_gm(seat, "cards")
        approve = data.get("approve")
        if type(approve) is not bool:
            raise ValueError("审批标识无效")
        feedback = data.get("feedback", "")
        if not isinstance(feedback, str) or len(feedback) > 500:
            raise ValueError("打回意见应为不超过 500 字的文字")
        feedback = feedback.strip()
        if feedback and (approve or data.get("all") is True or "ids" in data):
            raise ValueError("仅单条打回时可填写意见")
        if data.get("all") is True or "ids" in data:
            if data.get("all") is True:
                targets = [r for r in g["requests"] if r["status"] == "pending"]
                if not targets:
                    raise ValueError("没有待处理的角色卡申请")
            else:
                ids = data.get("ids")
                if (
                    not isinstance(ids, list)
                    or not 1 <= len(ids) <= MAX_PENDING_REQUESTS
                    or any(not isinstance(x, str) for x in ids)
                    or len(set(ids)) != len(ids)
                ):
                    raise ValueError("请选择有效的待审核申请列表")
                by_id = {r["id"]: r for r in g["requests"]}
                targets = []
                for rid in ids:
                    req = by_id.get(rid)
                    if not req or req["status"] != "pending":
                        raise ValueError("申请不存在或已处理")
                    targets.append(req)
            processed = []
            failed = []
            for req in targets:
                if not any(r is req and r["status"] == "pending" for r in g["requests"]):
                    continue
                if approve:
                    try:
                        if req["change"].get("kind") == "library_import":
                            _apply_library_import(
                                room,
                                g,
                                req["card"],
                                seat,
                                req["change"],
                                None,
                                exclude_request_id=req["id"],
                                requester_seat_id=req["seat"],
                            )
                        else:
                            _change(
                                room,
                                g,
                                _card(g, req["card"]),
                                seat,
                                req["change"],
                                None,
                                exclude_request_id=req["id"],
                            )
                    except (ValueError, PermissionError) as exc:
                        failed.append({"id": req["id"], "error": str(exc)})
                        continue
                req["status"] = "approved" if approve else "rejected"
                processed.append(req)
            if not processed and failed:
                raise ValueError(failed[0]["error"])
            if processed:
                suffix = f"（{len(failed)} 条失败）" if failed else ""
                emit(
                    f"已批量{'通过' if approve else '拒绝'} {len(processed)} 条角色卡申请{suffix}",
                    _audience(room, *(r["seat"] for r in processed)),
                )
            return {
                "processed": len(processed),
                "ids": [r["id"] for r in processed],
                "failed": failed,
            }
        request = next((r for r in g["requests"] if r["id"] == data.get("id")), None)
        if not request or request["status"] != "pending":
            raise ValueError("申请不存在或已处理")
        if approve:
            if request["change"].get("kind") == "library_import":
                _apply_library_import(
                    room,
                    g,
                    request["card"],
                    seat,
                    request["change"],
                    emit,
                    exclude_request_id=request["id"],
                    requester_seat_id=request["seat"],
                )
            else:
                _change(
                    room,
                    g,
                    _card(g, request["card"]),
                    seat,
                    request["change"],
                    emit,
                    exclude_request_id=request["id"],
                )
        request["status"] = "approved" if approve else "rejected"
        if feedback:
            request["feedback"] = feedback
        emit(
            "角色卡申请已" + ("通过" if approve else "拒绝") + ("，请在角色面板查看意见" if feedback else ""),
            _audience(room, request["seat"]),
        )
    elif op == "game.share":
        card = _card(g, data.get("card", sid))
        if not _read_card(seat, card):
            raise PermissionError("无权分享角色卡")
        key = _text(data.get("key"), "栏目", 80)
        if key not in card["archive"]:
            raise ValueError("栏目不存在")
        recipients = data.get("seats", [])
        if not isinstance(recipients, list) or any(
            x not in room["seats"] for x in recipients
        ):
            raise ValueError("分享对象无效")
        card["shares"][key] = list(dict.fromkeys(recipients))
        emit("角色卡栏目分享范围已更新", _audience(room, card.get("seat"), *recipients))
    elif op == "game.import":
        card = _card(g, data.get("card", sid))
        if not _read_card(seat, card):
            raise PermissionError("无权导入角色卡")
        source = _text(data.get("text"), "角色卡文本", 30000)
        change = _parse_import(source)
        return _submit_changes(room, g, card, seat, [change], "角色卡导入待审核", emit)
    elif op == "game.settle":
        card = _card(g, data.get("card", sid))
        if not _read_card(seat, card):
            raise PermissionError("无权结算该角色")
        roll = next((r for r in g["rolls"] if r["id"] == data.get("roll")), None)
        if not roll or not _visible_roll(roll, seat):
            raise ValueError("骰点不存在或不可见")
        if roll.get("autoSettled"):
            raise ValueError("战棋动作已结算，不能重复应用骰点")
        if roll["total"] < 0:
            raise ValueError("结算骰点不能为负数")
        amount = roll["total"] * (
            -1 if data.get("direction", "damage") == "damage" else 1
        )
        if data.get("direction", "damage") not in ("damage", "heal"):
            raise ValueError("结算方向无效")
        resource = _text(data.get("key", "HP"), "资源名", 80)
        change = {
            "kind": "core",
            "key": resource,
            "action": "delta",
            "value": amount,
            "roll": roll["id"],
        }
        if not _gm(seat, "cards") and room.get("settings", {}).get(
            "cardApproval", False
        ):
            request_id = _id()
            _enqueue_requests(
                g,
                [
                    {
                        "id": request_id,
                        "card": card["id"],
                        "seat": sid,
                        "change": change,
                        "status": "pending",
                    }
                ],
            )
            emit("骰点结算待审核", _audience(room, sid))
            return {"status": "pending", "pending": True, "requestId": request_id}
        else:
            before = card["core"].get(resource, 0)
            _change(room, g, card, seat, change, emit)
            return {
                "status": "applied",
                "card": card["id"],
                "targetName": card["name"],
                "resource": resource,
                "before": before,
                "after": card["core"][resource],
                "delta": card["core"][resource] - before,
                "rollId": roll["id"],
            }
    else:
        raise ValueError("未知游戏操作")
    return None


def project(room, seat):
    """Return a detached projection; never expose secret state to other seats."""
    g = _state(room)
    sid = seat["id"]
    combat_gm = _gm(seat, "combat")
    cards_gm = can_manage_cards(seat)
    units = [copy.deepcopy(u) for u in g["initiative"] if not u["hidden"] or combat_gm]
    visible_ids = {u["id"] for u in units}
    cards = []
    for card in g["cards"].values():
        if not cards_gm and _hidden_card(g, card):
            continue
        result = {
            "id": card["id"],
            "seat": card["seat"],
            "name": card["name"],
            "npc": card["npc"],
            "appearance": card.get("appearance", ""),
        }
        if card.get("npc"):
            result["public"] = bool(card.get("public", False))
            aid = card.get("avatarId") or None
            result["avatar"] = f"/api/avatars/{aid}" if aid else None
            result["avatarId"] = aid
        if _read_card(seat, card):
            result.update(
                core=copy.deepcopy(card["core"]),
                archive=copy.deepcopy(card["archive"]),
                archiveVersion=archive_hash(card["archive"]),
                statuses=copy.deepcopy(card["statuses"]),
                shares=copy.deepcopy(card["shares"]),
                resourceKeys=dict(card.get("resourceKeys", {})),
                resources=_resource_shortcuts(card),
            )
        else:
            result["statuses"] = [
                {"name": status["name"]}
                for status in card["statuses"]
                if not status.get("expired") and _public_status(status)
            ]
            result["archive"] = {
                k: v
                for k, v in card["archive"].items()
                if sid in card["shares"].get(k, [])
            }
            if not card["npc"]:
                hp_key, hp_max_key = _hp_keys(card)
                hp = card["core"].get(hp_key) if hp_key else None
                maximum = card["core"].get(hp_max_key) if hp_max_key else None
                if room.get("settings", {}).get("teamHP", "fuzzy") == "exact":
                    result["hp"] = hp
                    result["hpMax"] = maximum
                else:
                    if hp is not None and maximum and maximum > 0:
                        result["condition"] = (
                            "濒死"
                            if hp <= 0
                            else "重伤"
                            if hp / maximum <= 0.25
                            else "轻伤"
                            if hp < maximum
                            else "健康"
                        )
        cards.append(result)
    visible_cards = {card["id"] for card in cards}
    ledger_gm = _gm(seat, "ledger")
    ledger = []
    for entry in g["ledger"]:
        card = g["cards"].get(entry["card"])
        if cards_gm or (card and _own(seat, card)):
            ledger.append(copy.deepcopy(entry))
        elif ledger_gm and entry["card"] in visible_cards:
            # A ledger grant permits audit metadata, independently of private card access.
            summary = {
                "appearance": "更新公开外貌",
                "archive": "修改档案",
                "archive_sync": "同步档案",
                "card_delete": "删除角色卡",
                "card_rename": "角色改名",
                "core": "修改数值",
                "import": "导入角色卡",
                "item": "更新背包",
                "library_import": "从个人卡库带入角色卡",
                "resource_key": "更新资源快捷键",
                "st_batch": "批量录卡",
                "status": "更新状态",
            }
            ledger.append(
                {
                    **{key: entry[key] for key in ("id", "card", "actor")},
                    "action": summary.get(
                        entry.get("detail", {}).get("kind"), "创建角色卡"
                    ),
                }
            )
    return {
        "mode": g["mode"],
        "round": g["round"],
        "current": g["current"] if g["current"] in visible_ids else None,
        "ended": g.get("ended", False) if g["current"] in visible_ids else False,
        "initiative": units,
        "collecting": g["collecting"],
        "reaction": copy.deepcopy(g["reaction"]),
        "proxy": copy.deepcopy(g["proxy"])
        if combat_gm or (g["proxy"] and g["proxy"]["unit"] in visible_ids)
        else None,
        "cards": cards,
        "rolls": [copy.deepcopy(r) for r in g["rolls"] if _visible_roll(r, seat)],
        "requests": [
            copy.deepcopy(r) for r in g["requests"] if cards_gm or r["seat"] == sid
        ],
        "ledger": ledger,
        "macros": {
            name: (macro["expression"] if isinstance(macro, dict) else macro)
            for name, macro in g["macros"].items()
            if not isinstance(macro, dict)
            or macro.get("visibility") != "gm"
            or combat_gm
        },
    }
