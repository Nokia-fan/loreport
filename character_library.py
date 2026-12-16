"""Owner-scoped personal character card library and campaign bring-in helpers."""

from __future__ import annotations

import copy
import json
import re
import time

import game
from storage import digest, encode, uid


MAX_CARDS_PER_USER = 100
MAX_CARD_BYTES = 512 * 1024
MAX_RAW_TEXT = 30000
CARD_STATUSES = ("draft", "ready")

_CARD_ID_RE = re.compile(r"[0-9a-f]{24}")
_INLINE_ST_RE = re.compile(r"^\.st(?=\s|[\u3400-\u9fff]|$)", re.IGNORECASE)

RULESET_TEMPLATES = {
    "coc": {
        "力量": 50,
        "体质": 50,
        "体型": 50,
        "敏捷": 50,
        "外貌": 50,
        "智力": 60,
        "意志": 60,
        "教育": 70,
        "HP": 10,
        "HP_MAX": 10,
        "MP": 12,
        "SAN": 60,
        "幸运": 50,
        "侦查": 60,
        "图书馆": 60,
    },
    "dnd": {
        "STR": 16,
        "DEX": 14,
        "CON": 14,
        "INT": 10,
        "WIS": 12,
        "CHA": 10,
        "HP": 24,
        "HP_MAX": 24,
        "AC": 16,
        "法术位": 4,
    },
    "custom": {
        "HP": 10,
        "HP_MAX": 10,
    },
}

CREATE_FIELDS = frozenset(
    {
        "name",
        "ruleset",
        "rule",
        "status",
        "appearance",
        "core",
        "archive",
        "resourceKeys",
        "rawText",
        "template",
        "requestId",
    }
)
UPDATE_FIELDS = frozenset(
    {
        "name",
        "ruleset",
        "rule",
        "status",
        "appearance",
        "core",
        "archive",
        "resourceKeys",
        "rawText",
        "expectedVersion",
    }
)
DUPLICATE_FIELDS = frozenset({"name", "status", "requestId"})
DELETE_FIELDS = frozenset({"expectedVersion"})
PARSE_FIELDS = frozenset({"mode", "text", "baseCore", "baseArchive", "mergeMode"})
PREVIEW_FIELDS = frozenset({"characterId", "seat", "name"})
IMPORT_ACTION_FIELDS = frozenset(
    {
        "characterId",
        "seat",
        "name",
        "replace",
        "expectedExistingDigest",
        "expectedSourceVersion",
        "expectedRoomRuleset",
        "expectedRequiresApproval",
        "allowRulesetMismatch",
    }
)


class CardConflict(Exception):
    """Conflict requiring the caller to refresh preview or confirm explicitly."""

    def __init__(self, message: str, *, code: str | None = None):
        super().__init__(message)
        self.code = code


def _now_ms() -> int:
    return int(time.time() * 1000)


def _check_fields(data, allowed):
    if not isinstance(data, dict) or (set(data) - allowed):
        raise ValueError("参数包含不支持的字段")


def _card_id(value) -> str:
    if not isinstance(value, str) or not _CARD_ID_RE.fullmatch(value):
        raise LookupError("角色卡不存在")
    return value


def _validate_status(value) -> str:
    if not isinstance(value, str) or value not in CARD_STATUSES:
        raise ValueError("角色卡状态无效（仅支持 draft、ready）")
    return value


def _validate_name(value, *, required: bool) -> str:
    if value is None:
        cleaned = ""
    elif isinstance(value, str):
        cleaned = value.strip()
    else:
        raise ValueError("角色名无效（最多 100 个字符）")
    if len(cleaned) > 100:
        raise ValueError("角色名无效（最多 100 个字符）")
    if required and not cleaned:
        raise ValueError("就绪状态的角色卡必须填写角色名")
    return cleaned


def _validate_rule(value, ruleset: str) -> str:
    import room as rooms

    if value is None:
        return rooms.RULESET_LABELS[ruleset]
    if not isinstance(value, str) or len(value) > 48:
        raise ValueError("规则名称无效（最多 48 个字符）")
    cleaned = value.strip()
    return cleaned or rooms.RULESET_LABELS[ruleset]


def _validate_raw_text(value) -> str:
    if value is None:
        return ""
    if not isinstance(value, str) or len(value) > MAX_RAW_TEXT:
        raise ValueError(f"原始角色卡文本过长（最多 {MAX_RAW_TEXT} 个字符）")
    return value


def _validate_version(value) -> int:
    if type(value) is not int or value < 1:
        raise ValueError("角色卡版本号无效")
    return value


def _check_payload_size(appearance, core, archive, resource_keys, raw_text):
    size = len(
        encode(
            {
                "appearance": appearance,
                "core": core,
                "archive": archive,
                "resourceKeys": resource_keys,
                "rawText": raw_text,
            }
        ).encode("utf-8")
    )
    if size > MAX_CARD_BYTES:
        raise ValueError(f"角色卡内容体积超出上限（最多 {MAX_CARD_BYTES // 1024} KB）")


def _query_param(params, key, default):
    values = params.get(key) if params else None
    if not values:
        return default
    if len(values) != 1:
        raise ValueError("筛选参数重复")
    return values[0]


def _hp_max_key(core, hp_key):
    keys = {key.casefold(): key for key in core}
    candidates = []
    if hp_key:
        candidates.extend(
            (hp_key + "_MAX", hp_key + "max", hp_key + "上限", "最大" + hp_key)
        )
    candidates.extend(
        (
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
    )
    return next(
        (keys[label.casefold()] for label in candidates if label.casefold() in keys),
        None,
    )


def _summary_stats(ruleset: str, core: dict, resources: dict) -> list[dict]:
    if not core:
        return []
    lower_map = {key.casefold(): key for key in core}
    hp_key = resources.get("hp")
    hp_max = _hp_max_key(core, hp_key)
    if ruleset == "coc":
        priority = [
            hp_key,
            hp_max,
            resources.get("san"),
            resources.get("mp"),
            resources.get("luck"),
            "侦查",
            "力量",
            "敏捷",
        ]
    elif ruleset == "dnd":
        priority = [
            hp_key,
            hp_max,
            "AC",
            resources.get("slots"),
            "STR",
            "力量",
            "DEX",
            "敏捷",
            "CON",
            "体质",
        ]
    else:
        priority = [
            hp_key,
            hp_max,
            resources.get("san"),
            resources.get("mp"),
            resources.get("luck"),
            resources.get("ammo"),
            resources.get("slots"),
        ]
    selected = []
    seen = set()
    for candidate in priority:
        if not candidate:
            continue
        actual = candidate if candidate in core else lower_map.get(candidate.casefold())
        if actual and actual not in seen:
            seen.add(actual)
            selected.append({"key": actual, "value": core[actual]})
            if len(selected) >= 6:
                return selected
    for key, value in core.items():
        if key not in seen:
            seen.add(key)
            selected.append({"key": key, "value": value})
            if len(selected) >= 6:
                break
    return selected


def _decode_row(row) -> dict:
    import room as rooms

    ruleset = row["ruleset"]
    rule = row["rule"] or rooms.RULESET_LABELS.get(ruleset, "通用")
    core = json.loads(row["core"]) if row["core"] else {}
    archive = json.loads(row["archive"]) if row["archive"] else {}
    resource_keys = json.loads(row["resource_keys"]) if row["resource_keys"] else {}
    resources = game.resource_shortcuts(core, resource_keys)
    return {
        "id": row["id"],
        "owner": row["owner"],
        "name": row["name"],
        "ruleset": ruleset,
        "rule": rule,
        "status": row["status"],
        "appearance": row["appearance"],
        "core": core,
        "archive": archive,
        "resourceKeys": resource_keys,
        "resources": resources,
        "rawText": row["raw_text"],
        "version": row["version"],
        "createdAt": row["created_at"],
        "updatedAt": row["updated_at"],
    }


def _summary(card: dict) -> dict:
    return {
        "id": card["id"],
        "name": card["name"],
        "ruleset": card["ruleset"],
        "rule": card["rule"],
        "status": card["status"],
        "appearance": card["appearance"],
        "coreCount": len(card["core"]),
        "archiveCount": len(card["archive"]),
        "archiveKeys": list(card["archive"].keys()),
        "summaryStats": _summary_stats(card["ruleset"], card["core"], card["resources"]),
        "resources": card["resources"],
        "version": card["version"],
        "createdAt": card["createdAt"],
        "updatedAt": card["updatedAt"],
    }


def _detail(card: dict) -> dict:
    return {
        **_summary(card),
        "core": copy.deepcopy(card["core"]),
        "archive": copy.deepcopy(card["archive"]),
        "resourceKeys": copy.deepcopy(card["resourceKeys"]),
        "rawText": card["rawText"],
    }


def owned_row(con, card_id: str, owner: str):
    cid = _card_id(card_id)
    row = con.execute(
        "SELECT * FROM character_cards WHERE id=? AND owner=?", (cid, owner)
    ).fetchone()
    if row is None:
        raise LookupError("角色卡不存在")
    return row


def count_owned(con, owner: str) -> int:
    return con.execute(
        "SELECT COUNT(*) FROM character_cards WHERE owner=?", (owner,)
    ).fetchone()[0]


def delete_owned(con, owner: str) -> int:
    con.execute("DELETE FROM character_card_creations WHERE owner=?", (owner,))
    return con.execute(
        "DELETE FROM character_cards WHERE owner=?", (owner,)
    ).rowcount


def list_owned(con, owner: str, params=None) -> dict:
    import room as rooms

    raw_ruleset = _query_param(params, "ruleset", "all")
    raw_status = _query_param(params, "status", "all")
    raw_q = _query_param(params, "q", "")
    if raw_ruleset != "all":
        ruleset_filter = rooms.parse_ruleset(raw_ruleset)
    else:
        ruleset_filter = None
    if raw_status != "all":
        status_filter = _validate_status(raw_status)
    else:
        status_filter = None
    if not isinstance(raw_q, str) or len(raw_q.strip()) > 120:
        raise ValueError("搜索字词过长")
    needle = raw_q.strip().casefold()

    rows = con.execute(
        "SELECT * FROM character_cards WHERE owner=? ORDER BY updated_at DESC, id ASC",
        (owner,),
    ).fetchall()
    matched = []
    for row in rows:
        card = _decode_row(row)
        if ruleset_filter and card["ruleset"] != ruleset_filter:
            continue
        if status_filter and card["status"] != status_filter:
            continue
        if needle:
            haystack = "\n".join(
                (
                    card["name"],
                    card["rule"],
                    card["appearance"],
                    " ".join(card["core"].keys()),
                    " ".join(card["archive"].keys()),
                )
            ).casefold()
            if needle not in haystack:
                continue
        matched.append(_summary(card))
    return {
        "cards": matched,
        "total": len(matched),
        "ownedCount": len(rows),
        "limit": MAX_CARDS_PER_USER,
    }


def get_owned(con, card_id: str, owner: str) -> dict:
    return {"card": _detail(_decode_row(owned_row(con, card_id, owner)))}


def _claim_creation(con, owner: str, request_id: str, signature: str):
    prior = con.execute(
        """SELECT signature, card_id FROM character_card_creations
           WHERE owner=? AND request_id=?""",
        (owner, request_id),
    ).fetchone()
    if prior is None:
        return None
    if prior["signature"] != signature:
        raise ValueError("同一请求 ID 的参数已改变")
    existing = con.execute(
        "SELECT * FROM character_cards WHERE id=? AND owner=?",
        (prior["card_id"], owner),
    ).fetchone()
    if existing is None:
        raise CardConflict(
            "该请求对应的角色卡已删除，请使用新的请求 ID 重新创建",
            code="created_card_deleted",
        )
    return _detail(_decode_row(existing))


def create(con, user: dict, data: dict) -> dict:
    import room as rooms

    _check_fields(data, CREATE_FIELDS)
    owner = user["id"]
    raw_template = data.get("template", False)
    if type(raw_template) is not bool:
        raise ValueError("模板标识无效")
    raw_ruleset = data.get("ruleset")
    if raw_ruleset is None or (isinstance(raw_ruleset, str) and not raw_ruleset.strip()):
        ruleset = "custom"
    else:
        ruleset = rooms.parse_ruleset(raw_ruleset)
    rule = _validate_rule(data.get("rule"), ruleset)
    status = _validate_status(data.get("status", "draft"))
    name = _validate_name(data.get("name", ""), required=status == "ready")
    appearance = game.validate_appearance(data.get("appearance", ""))
    supplied_core = game.validate_core(data.get("core", {}))
    if raw_template:
        core = {**RULESET_TEMPLATES[ruleset], **supplied_core}
        core = game.validate_core(core)
    else:
        core = supplied_core
    archive = game.validate_archive(data.get("archive", {}))
    resource_keys = game.validate_resource_keys(data.get("resourceKeys", {}))
    raw_text = _validate_raw_text(data.get("rawText", ""))
    _check_payload_size(appearance, core, archive, resource_keys, raw_text)

    request_id = None
    signature = None
    if data.get("requestId") is not None:
        request_id = rooms.string(data["requestId"], "请求 ID", 200)
        signature = digest(
            encode(
                [
                    "create",
                    name,
                    ruleset,
                    rule,
                    status,
                    appearance,
                    core,
                    archive,
                    resource_keys,
                    raw_text,
                    raw_template,
                ]
            )
        )
        replayed = _claim_creation(con, owner, request_id, signature)
        if replayed is not None:
            return {"card": replayed, "replayed": True}

    if count_owned(con, owner) >= MAX_CARDS_PER_USER:
        raise ValueError(
            f"个人角色卡数量已达上限（{MAX_CARDS_PER_USER} 张），请先清理不需要的角色卡"
        )

    cid = uid()
    now = _now_ms()
    con.execute(
        """INSERT INTO character_cards
           (id,owner,name,ruleset,rule,status,appearance,core,archive,resource_keys,raw_text,version,created_at,updated_at)
           VALUES(?,?,?,?,?,?,?,?,?,?,?,1,?,?)""",
        (
            cid,
            owner,
            name,
            ruleset,
            rule,
            status,
            appearance,
            encode(core),
            encode(archive),
            encode(resource_keys),
            raw_text,
            now,
            now,
        ),
    )
    if request_id is not None:
        con.execute(
            "INSERT INTO character_card_creations VALUES(?,?,?,?)",
            (owner, request_id, signature, cid),
        )
    return {"card": _detail(_decode_row(owned_row(con, cid, owner)))}


def update(con, card_id: str, owner: str, data: dict) -> dict:
    import room as rooms

    _check_fields(data, UPDATE_FIELDS)
    row = owned_row(con, card_id, owner)
    current = _decode_row(row)

    if "expectedVersion" in data and data["expectedVersion"] is not None:
        expected_version = _validate_version(data["expectedVersion"])
        if current["version"] != expected_version:
            raise CardConflict(
                "角色卡已在其他窗口更新，请刷新后再保存",
                code="version_conflict",
            )

    if "ruleset" in data:
        ruleset = rooms.parse_ruleset(data["ruleset"])
    else:
        ruleset = current["ruleset"]

    if "rule" in data:
        rule = _validate_rule(data["rule"], ruleset)
    elif (
        "ruleset" in data
        and row["rule"] in ("", *rooms.RULESET_LABELS.values())
    ):
        rule = rooms.RULESET_LABELS[ruleset]
    else:
        rule = current["rule"]

    status = _validate_status(data["status"]) if "status" in data else current["status"]
    raw_name = data["name"] if "name" in data else current["name"]
    name = _validate_name(raw_name, required=status == "ready")
    appearance = (
        game.validate_appearance(data["appearance"])
        if "appearance" in data
        else current["appearance"]
    )
    core = game.validate_core(data["core"]) if "core" in data else current["core"]
    archive = (
        game.validate_archive(data["archive"])
        if "archive" in data
        else current["archive"]
    )
    resource_keys = (
        game.validate_resource_keys(data["resourceKeys"])
        if "resourceKeys" in data
        else current["resourceKeys"]
    )
    raw_text = (
        _validate_raw_text(data["rawText"])
        if "rawText" in data
        else current["rawText"]
    )
    _check_payload_size(appearance, core, archive, resource_keys, raw_text)

    if (
        name == current["name"]
        and ruleset == current["ruleset"]
        and rule == current["rule"]
        and status == current["status"]
        and appearance == current["appearance"]
        and core == current["core"]
        and archive == current["archive"]
        and resource_keys == current["resourceKeys"]
        and raw_text == current["rawText"]
    ):
        return {"card": _detail(current), "unchanged": True}

    now = _now_ms()
    cursor = con.execute(
        """UPDATE character_cards
           SET name=?, ruleset=?, rule=?, status=?, appearance=?,
               core=?, archive=?, resource_keys=?, raw_text=?,
               version=version+1, updated_at=?
           WHERE id=? AND owner=? AND version=?""",
        (
            name,
            ruleset,
            rule,
            status,
            appearance,
            encode(core),
            encode(archive),
            encode(resource_keys),
            raw_text,
            now,
            current["id"],
            owner,
            current["version"],
        ),
    )
    if cursor.rowcount != 1:
        raise CardConflict(
            "角色卡已在其他窗口更新，请刷新后再保存",
            code="version_conflict",
        )
    return {"card": _detail(_decode_row(owned_row(con, current["id"], owner)))}


def duplicate(con, card_id: str, owner: str, data: dict) -> dict:
    import room as rooms

    _check_fields(data, DUPLICATE_FIELDS)
    card_id = _card_id(card_id)
    # Defaults depend on the source *at the first attempt*. A retry must still
    # find the original copy after an edit or deletion of that source.
    request_id = None
    signature = None
    if data.get("requestId") is not None:
        request_id = rooms.string(data["requestId"], "请求 ID", 200)
        signature = digest(encode(["duplicate", card_id, data.get("name"), data.get("status")]))
        replayed = _claim_creation(con, owner, request_id, signature)
        if replayed is not None:
            return {"card": replayed, "replayed": True}
    source = _decode_row(owned_row(con, card_id, owner))

    if "name" in data and data["name"] is not None:
        new_name = _validate_name(data["name"], required=False)
    elif source["name"]:
        new_name = f"{source['name'][:95]}（副本）"
    else:
        new_name = ""

    if "status" in data and data["status"] is not None:
        new_status = _validate_status(data["status"])
    else:
        new_status = source["status"] if new_name else "draft"

    new_name = _validate_name(new_name, required=new_status == "ready")

    if count_owned(con, owner) >= MAX_CARDS_PER_USER:
        raise ValueError(
            f"个人角色卡数量已达上限（{MAX_CARDS_PER_USER} 张），请先清理不需要的角色卡"
        )

    cid = uid()
    now = _now_ms()
    con.execute(
        """INSERT INTO character_cards
           (id,owner,name,ruleset,rule,status,appearance,core,archive,resource_keys,raw_text,version,created_at,updated_at)
           VALUES(?,?,?,?,?,?,?,?,?,?,?,1,?,?)""",
        (
            cid,
            owner,
            new_name,
            source["ruleset"],
            source["rule"],
            new_status,
            source["appearance"],
            encode(source["core"]),
            encode(source["archive"]),
            encode(source["resourceKeys"]),
            source["rawText"],
            now,
            now,
        ),
    )
    if request_id is not None:
        con.execute(
            "INSERT INTO character_card_creations VALUES(?,?,?,?)",
            (owner, request_id, signature, cid),
        )
    return {"card": _detail(_decode_row(owned_row(con, cid, owner)))}


def delete(con, card_id: str, owner: str, data: dict) -> dict:
    _check_fields(data, DELETE_FIELDS)
    row = owned_row(con, card_id, owner)
    if "expectedVersion" in data and data["expectedVersion"] is not None:
        expected_version = _validate_version(data["expectedVersion"])
        if row["version"] != expected_version:
            raise CardConflict(
                "角色卡已在其他窗口更新，请刷新后再删除",
                code="version_conflict",
            )
    con.execute(
        "DELETE FROM character_cards WHERE id=? AND owner=?", (row["id"], owner)
    )
    return {"deleted": row["id"]}


def parse_source(data: dict) -> dict:
    _check_fields(data, PARSE_FIELDS)
    mode = data.get("mode", "auto")
    if mode not in ("st", "text", "auto"):
        raise ValueError("解析模式无效（仅支持 st、text、auto）")
    merge_mode = data.get("mergeMode", "merge")
    if merge_mode not in ("merge", "replace"):
        raise ValueError("合并模式无效（仅支持 merge、replace）")
    raw_text = data.get("text")
    if not isinstance(raw_text, str) or not raw_text.strip():
        raise ValueError("请输入要解析的录卡指令或角色卡文本")
    base_core = game.validate_core(data.get("baseCore", {}))
    base_archive = game.validate_archive(data.get("baseArchive", {}))

    effective_mode = mode
    stripped = raw_text.strip()
    if effective_mode == "auto":
        lines = [line.strip() for line in stripped.splitlines() if line.strip()]
        if lines and all(_INLINE_ST_RE.match(line) for line in lines):
            effective_mode = "st"
        else:
            effective_mode = "text"

    parsed_core = {}
    parsed_archive = {}
    if effective_mode == "st":
        if len(raw_text) > 4000:
            raise ValueError("录卡指令不能为空或过长")
        lines = [line.strip() for line in stripped.splitlines() if line.strip()]
        if len(lines) == 1:
            pairs = game.parse_st(lines[0])
            parsed_core = dict(pairs)
        else:
            for line in lines:
                pairs = game.parse_st(line)
                for key, value in pairs:
                    if key in parsed_core:
                        raise ValueError(f"批量录卡包含重复数值名称：{key}")
                    parsed_core[key] = value
            parsed_core = game.validate_core(parsed_core)
    else:
        if len(raw_text) > MAX_RAW_TEXT:
            raise ValueError(f"角色卡文本不能为空或过长（最多 {MAX_RAW_TEXT} 个字符）")
        parsed = game.parse_import(raw_text)
        parsed_core = parsed["core"]
        parsed_archive = parsed["archive"]

    if merge_mode == "replace":
        merged_core = copy.deepcopy(parsed_core)
        merged_archive = (
            copy.deepcopy(base_archive)
            if effective_mode == "st"
            else copy.deepcopy(parsed_archive)
        )
        overwritten_core = [
            key
            for key in base_core
            if key not in parsed_core or base_core[key] != parsed_core[key]
        ]
    else:
        merged_core = game.validate_core({**base_core, **parsed_core})
        merged_archive = dict(base_archive)
        for key, value in parsed_archive.items():
            old = merged_archive.get(key, "")
            merged_archive[key] = (
                "\n".join(filter(None, (old, value))) if old != value else old
            )
        merged_archive = game.validate_archive(merged_archive)
        overwritten_core = [
            key
            for key in parsed_core
            if key in base_core and base_core[key] != parsed_core[key]
        ]

    suggested_appearance = None
    if "外貌" in parsed_archive and 0 < len(parsed_archive["外貌"].strip()) <= 2000:
        suggested_appearance = parsed_archive["外貌"].strip()

    warnings = []
    if not parsed_core and not parsed_archive:
        warnings.append("未能识别出任何数值或档案栏目")
    if "导入档案" in parsed_archive:
        warnings.append("部分未识别内容已归入「导入档案」栏目")
    if overwritten_core:
        warnings.append(f"应用后将更新 {len(overwritten_core)} 项已有核心数值")

    return {
        "mode": effective_mode,
        "core": parsed_core,
        "archive": parsed_archive,
        "mergedCore": merged_core,
        "mergedArchive": merged_archive,
        "appliedKeys": list(parsed_core.keys()),
        "overwrittenCoreKeys": overwritten_core,
        "suggestedAppearance": suggested_appearance,
        "warnings": warnings,
    }


def check_ruleset_compatibility(
    card_ruleset: str, room_ruleset: str, core: dict | None = None
) -> dict:
    import room as rooms

    core = core or {}
    lower_keys = {key.casefold() for key in core}
    card_label = rooms.RULESET_LABELS.get(card_ruleset, card_ruleset)
    room_label = rooms.RULESET_LABELS.get(room_ruleset, room_ruleset)
    hints = []

    if room_ruleset == "coc":
        if not lower_keys.intersection({"hp", "生命", "生命值", "体力"}):
            hints.append("目标战役为 CoC 规则，该角色卡未设置 HP / 生命值")
        if not lower_keys.intersection({"san", "理智", "理智值", "sanity"}):
            hints.append("目标战役为 CoC 规则，该角色卡未设置 SAN / 理智值")
    elif room_ruleset == "dnd":
        if not lower_keys.intersection({"hp", "生命", "生命值", "hit points"}):
            hints.append("目标战役为 D&D 规则，该角色卡未设置 HP / 生命值")
        if "ac" not in lower_keys:
            hints.append("目标战役为 D&D 规则，该角色卡未设置 AC 防御等级")
        if lower_keys.intersection({"san", "理智", "理智值", "sanity"}):
            hints.append("该角色卡包含 CoC 常见属性 SAN，在 D&D 面板中将作为普通属性保留")

    if card_ruleset == room_ruleset:
        return {
            "cardRuleset": card_ruleset,
            "roomRuleset": room_ruleset,
            "compatible": True,
            "mismatch": False,
            "requiresAck": False,
            "hints": hints,
            "warning": None,
        }
    if room_ruleset == "custom":
        hints.insert(
            0,
            f"个人卡为 {card_label} 规则，目标战役为自定义规则，带入后将完整保留全部数值与档案",
        )
        return {
            "cardRuleset": card_ruleset,
            "roomRuleset": room_ruleset,
            "compatible": True,
            "mismatch": False,
            "requiresAck": False,
            "hints": hints,
            "warning": None,
        }
    if card_ruleset == "custom":
        warning = (
            f"规则差异提示：个人卡为{card_label}规则，目标战役为 {room_label} 规则，"
            "请确认属性与技能名称符合本团检定习惯后再带入"
        )
    else:
        warning = (
            f"规则不兼容：个人卡为 {card_label} 规则，目标战役为 {room_label} 规则。"
            "跨规则带入不会自动换算数值，如确认继续请勾选跨规则带入确认"
        )
    return {
        "cardRuleset": card_ruleset,
        "roomRuleset": room_ruleset,
        "compatible": False,
        "mismatch": True,
        "requiresAck": True,
        "hints": hints,
        "warning": warning,
    }


def _diff_cards(existing: dict, incoming: dict) -> dict:
    old_core = existing.get("core", {})
    new_core = incoming["core"]
    old_archive = existing.get("archive", {})
    new_archive = incoming["archive"]
    return {
        "name": {
            "changed": existing.get("name", "") != incoming["name"],
            "from": existing.get("name", ""),
            "to": incoming["name"],
        },
        "appearanceChanged": existing.get("appearance", "") != incoming["appearance"],
        "coreAdded": [
            {"key": key, "to": new_core[key]}
            for key in new_core
            if key not in old_core
        ],
        "coreChanged": [
            {"key": key, "from": old_core[key], "to": new_core[key]}
            for key in new_core
            if key in old_core and old_core[key] != new_core[key]
        ],
        "coreRemoved": [
            {"key": key, "from": old_core[key]}
            for key in old_core
            if key not in new_core
        ],
        "archiveAdded": [key for key in new_archive if key not in old_archive],
        "archiveChanged": [
            key
            for key in new_archive
            if key in old_archive and old_archive[key] != new_archive[key]
        ],
        "archiveRemoved": [key for key in old_archive if key not in new_archive],
    }


def _resolve_import_context(con, state: dict, actor_seat: dict, data: dict) -> dict:
    import room as rooms

    rooms.allow(rooms.human(actor_seat), "仅真人席位可从个人卡库带入角色卡")
    rooms.allow(actor_seat.get("role") != "observer", "旁观者不能带入角色卡")
    if con.execute(
        "SELECT 1 FROM site_archives WHERE room=?", (state["id"],)
    ).fetchone():
        raise PermissionError("站点已封存该房间")
    if state.get("archived"):
        raise PermissionError("房间已结团封存，无法带入角色卡")
    if state.get("kind") == "lounge":
        raise PermissionError("闲聊大厅不支持带入战役角色卡")

    target_sid = data.get("seat")
    if target_sid is None or target_sid == "":
        target_sid = actor_seat["id"]
    elif not isinstance(target_sid, str):
        raise ValueError("目标席位无效")

    target_seat = state["seats"].get(target_sid)
    if target_seat is None:
        raise ValueError("目标席位不存在")
    if target_sid != actor_seat["id"]:
        rooms.allow(
            rooms.can(actor_seat, "cards"),
            "仅主持或具角色卡管理权限的助理可为其他席位带入角色卡",
        )
    if target_seat.get("role") == "observer":
        raise ValueError("旁观者席位不能带入角色卡")

    source = _decode_row(owned_row(con, data.get("characterId"), actor_seat["owner"]))
    override_name = data.get("name")
    if override_name is not None and (not isinstance(override_name, str) or override_name.strip()):
        effective_name = _validate_name(override_name, required=True)
    else:
        effective_name = source["name"]

    incoming = {
        "name": effective_name,
        "appearance": game.validate_appearance(source["appearance"]),
        "core": game.validate_core(source["core"]),
        "archive": game.validate_archive(source["archive"]),
        "resourceKeys": game.validate_resource_keys(source["resourceKeys"]),
    }
    incoming["resources"] = game.resource_shortcuts(
        incoming["core"], incoming["resourceKeys"]
    )

    game_state = state.get("game", {})
    existing = game.seat_card(game_state, target_sid)
    card_conflict = existing is not None and (
        bool(existing.get("npc")) or existing.get("seat") != target_sid
    )
    existing_digest = (
        game.card_snapshot_digest(existing)
        if existing is not None and not card_conflict
        else None
    )
    target_card_id = (
        existing["id"] if existing is not None and not card_conflict else target_sid
    )

    room_rs = rooms.room_ruleset(state)
    ruleset_check = check_ruleset_compatibility(
        source["ruleset"], room_rs, incoming["core"]
    )
    requires_approval = (not rooms.can(actor_seat, "cards")) and bool(
        state.get("settings", {}).get("cardApproval", False)
    )
    pending_imports = [
        req
        for req in game_state.get("requests", [])
        if req.get("status") == "pending"
        and req.get("change", {}).get("kind") == "library_import"
        and (
            req.get("card") == target_card_id
            or req.get("change", {}).get("seat") == target_sid
        )
    ]

    return {
        "source": source,
        "targetSeat": target_seat,
        "incoming": incoming,
        "existing": existing,
        "cardConflict": card_conflict,
        "existingDigest": existing_digest,
        "targetCardId": target_card_id,
        "roomRuleset": room_rs,
        "rulesetCheck": ruleset_check,
        "requiresApproval": requires_approval,
        "pendingImportCount": len(pending_imports),
    }


def preview_import(con, state: dict, actor_seat: dict, data: dict) -> dict:
    import room as rooms

    _check_fields(data, PREVIEW_FIELDS)
    ctx = _resolve_import_context(con, state, actor_seat, data)
    source = ctx["source"]
    target_seat = ctx["targetSeat"]
    incoming = ctx["incoming"]
    existing = ctx["existing"]
    card_conflict = ctx["cardConflict"]
    ruleset_check = ctx["rulesetCheck"]
    requires_approval = ctx["requiresApproval"]
    pending_count = ctx["pendingImportCount"]
    game_state = state.get("game", {})

    blockers = []
    warnings = []
    if not incoming["name"]:
        blockers.append(
            {
                "code": "missing_name",
                "message": "该角色草稿尚未填写角色名，请先填写角色名再带入战役",
            }
        )
    if card_conflict:
        blockers.append(
            {
                "code": "seat_card_conflict",
                "message": "目标席位标识已被其他角色卡占用，请先由主持调整该角色卡",
            }
        )
    if requires_approval and pending_count > 0:
        blockers.append(
            {
                "code": "pending_import_exists",
                "message": "目标席位已有一条待审核的个人卡带入申请，请等待主持处理或先撤回原申请",
            }
        )
    if source["status"] == "draft":
        warnings.append(
            {
                "code": "card_is_draft",
                "message": "该角色卡仍处于草稿状态，带入前请确认数值与档案完整",
            }
        )
    if ruleset_check["warning"]:
        warnings.append(
            {
                "code": "ruleset_mismatch",
                "message": ruleset_check["warning"],
            }
        )
    if existing is not None and not card_conflict:
        warnings.append(
            {
                "code": "seat_has_card",
                "message": f"目标席位已有角色卡「{existing['name']}」。覆盖会清空原卡状态与分享范围，原卡待审修改将失效，仍可查看记录。",
            }
        )
    if requires_approval:
        warnings.append(
            {
                "code": "requires_approval",
                "message": "本房间已开启角色卡审核，提交后将进入主持待审队列，审批通过前不会改动原卡",
            }
        )

    if rooms.can(actor_seat, "cards"):
        eligible_raw = [
            seat
            for seat in state["seats"].values()
            if seat.get("role") != "observer"
        ]
    else:
        eligible_raw = [actor_seat]
    eligible_seats = []
    for seat in eligible_raw:
        seat_existing = game.seat_card(game_state, seat["id"])
        valid_seat_card = (
            seat_existing is not None
            and not seat_existing.get("npc")
            and seat_existing.get("seat") == seat["id"]
        )
        eligible_seats.append(
            {
                "id": seat["id"],
                "name": seat["name"],
                "kind": seat["kind"],
                "role": seat["role"],
                "hasCard": valid_seat_card,
                "cardName": seat_existing["name"] if valid_seat_card else None,
            }
        )

    existing_info = None
    if existing is not None and not card_conflict:
        shared_sections = [
            key
            for key, recipients in existing.get("shares", {}).items()
            if isinstance(recipients, list) and recipients
        ]
        existing_info = {
            "id": existing["id"],
            "name": existing["name"],
            "digest": ctx["existingDigest"],
            "coreCount": len(existing.get("core", {})),
            "archiveCount": len(existing.get("archive", {})),
            "statusesCount": len(existing.get("statuses", [])),
            "sharedSections": shared_sections,
            "diff": _diff_cards(existing, incoming),
        }

    settings = state.get("settings") or {}
    return {
        "canImport": not blockers,
        "blockers": blockers,
        "warnings": warnings,
        "room": {
            "id": state["id"],
            "name": state["name"],
            "ruleset": ctx["roomRuleset"],
            "rule": settings.get("rule") or rooms.RULESET_LABELS[ctx["roomRuleset"]],
            "cardApproval": bool(settings.get("cardApproval", False)),
        },
        "seat": {
            "id": target_seat["id"],
            "name": target_seat["name"],
            "kind": target_seat["kind"],
            "role": target_seat["role"],
        },
        "eligibleSeats": eligible_seats,
        "source": {
            "id": source["id"],
            "name": source["name"],
            "ruleset": source["ruleset"],
            "rule": source["rule"],
            "status": source["status"],
            "version": source["version"],
            "updatedAt": source["updatedAt"],
        },
        "incoming": incoming,
        "rulesetCheck": {
            key: value for key, value in ruleset_check.items() if key != "warning"
        },
        "existingCard": existing_info,
        "requiresApproval": requires_approval,
        "requiresReplaceConfirm": existing_info is not None,
        "pendingImportCount": pending_count,
    }


def prepare_import(con, state: dict, actor_seat: dict, data: dict) -> dict:
    _check_fields(data, IMPORT_ACTION_FIELDS)
    replace = data.get("replace", False)
    allow_mismatch = data.get("allowRulesetMismatch", False)
    if type(replace) is not bool:
        raise ValueError("覆盖确认标识无效")
    if type(allow_mismatch) is not bool:
        raise ValueError("跨规则确认标识无效")
    expected_source_version = data.get("expectedSourceVersion")
    if expected_source_version is not None:
        expected_source_version = _validate_version(expected_source_version)
    expected_digest = data.get("expectedExistingDigest")
    if expected_digest is not None and not isinstance(expected_digest, str):
        raise ValueError("原有角色卡摘要格式无效")

    ctx = _resolve_import_context(con, state, actor_seat, data)
    source = ctx["source"]
    incoming = ctx["incoming"]
    existing = ctx["existing"]
    ruleset_check = ctx["rulesetCheck"]

    if "expectedRequiresApproval" in data and type(data["expectedRequiresApproval"]) is not bool:
        raise ValueError("审核确认标识无效")
    if (
        ("expectedRoomRuleset" in data and data["expectedRoomRuleset"] != ctx["roomRuleset"])
        or ("expectedRequiresApproval" in data and data["expectedRequiresApproval"] != ctx["requiresApproval"])
    ):
        raise CardConflict(
            "战役规则或审核要求已变化，请重新预览后再确认带入",
            code="import_context_changed",
        )
    if expected_source_version is not None and source["version"] != expected_source_version:
        raise CardConflict(
            "个人角色卡已更新，请重新预览后再确认带入",
            code="source_version_changed",
        )
    if not incoming["name"]:
        raise ValueError("请先填写角色名再带入战役")
    if ctx["cardConflict"]:
        raise ValueError("目标席位标识已被其他角色卡占用，无法带入或覆盖")
    if ruleset_check["requiresAck"] and not allow_mismatch:
        raise CardConflict(
            ruleset_check["warning"] or "规则不兼容，请确认跨规则带入后再提交",
            code="ruleset_mismatch",
        )
    if existing is not None:
        if not replace:
            raise CardConflict(
                f"目标席位已有角色卡「{existing['name']}」，请先查看差异并显式确认覆盖",
                code="seat_has_card",
            )
        if not expected_digest or expected_digest != ctx["existingDigest"]:
            raise CardConflict(
                "目标席位原有角色卡已变化，请重新预览差异后再确认覆盖",
                code="existing_card_changed",
            )
    elif expected_digest:
        raise CardConflict(
            "目标席位原有角色卡已被删除，请重新预览后再确认带入",
            code="existing_card_changed",
        )
    if ctx["requiresApproval"] and ctx["pendingImportCount"] > 0:
        raise CardConflict(
            "目标席位已有一条待审核的个人卡带入申请，请等待主持处理或先撤回原申请",
            code="pending_import_exists",
        )

    change = {
        "kind": "library_import",
        "seat": ctx["targetSeat"]["id"],
        "name": incoming["name"],
        "appearance": copy.deepcopy(incoming["appearance"]),
        "core": copy.deepcopy(incoming["core"]),
        "archive": copy.deepcopy(incoming["archive"]),
        "resourceKeys": copy.deepcopy(incoming["resourceKeys"]),
        "replace": existing is not None,
        "expectedExistingDigest": ctx["existingDigest"],
        "sourceRuleset": source["ruleset"],
        "targetRuleset": ctx["roomRuleset"],
    }
    return {
        "change": change,
        "sourceId": source["id"],
        "sourceVersion": source["version"],
    }
