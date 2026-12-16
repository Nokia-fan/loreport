"""Lobby AI identities, reusable seats, and scoped bridge credentials."""

import base64
import hmac
import re
import secrets
import time

import room as rooms
import scheduler
from storage import active_user, digest, encode, load_room, save, uid


class InvalidCredential(Exception):
    pass


class TargetChanged(Exception):
    pass


class UnavailableRoom(PermissionError):
    pass


_SECRET_RE = re.compile(
    r"(?:at1_[A-Za-z0-9_-]+|a1_[A-Za-z0-9_-]+|sk-[A-Za-z0-9_-]+|(?i:bearer)\s+\S+)"
)
_PATH_RE = re.compile(
    r"(?:[A-Za-z]:\\[^\s\"'<>|]+|/(?:Users|home|root|var|tmp|etc)/[^\s\"'<>|]+)"
)


def sanitize_reason(value, limit=160):
    if value is None:
        return ""
    if not isinstance(value, str):
        raise ValueError("原因必须是文本")
    cleaned = re.sub(r"\s+", " ", value).strip()
    if not cleaned:
        return ""
    cleaned = _SECRET_RE.sub("[redacted]", cleaned)
    cleaned = _PATH_RE.sub("[path]", cleaned)
    return cleaned[:limit]


def _fields(data, expected):
    if data.keys() != expected:
        raise ValueError("参数不完整或包含不支持的字段")


def _room_id(value):
    if not isinstance(value, str) or not re.fullmatch("[a-f0-9]{24}", value):
        raise ValueError("房间 ID 无效")
    return value


def owned(con, agent_id, owner):
    account = con.execute(
        "SELECT * FROM agent_accounts WHERE id=? AND owner=?", (agent_id, owner)
    ).fetchone()
    if account is None:
        raise LookupError("AI 不存在")
    return account


def _member(con, state, owner):
    membership = con.execute(
        "SELECT seat FROM members WHERE room=? AND user=?", (state["id"], owner)
    ).fetchone()
    return state["seats"].get(membership["seat"]) if membership else None


def _bound_seat(con, state, account):
    binding = con.execute(
        "SELECT seat FROM agent_seats WHERE agent=? AND room=?",
        (account["id"], state["id"]),
    ).fetchone()
    return state["seats"].get(binding["seat"]) if binding else None


def _site_archived(con, rid):
    return con.execute("SELECT 1 FROM site_archives WHERE room=?", (rid,)).fetchone()


def _can_enter(con, state, owner):
    if state.get("archived") or _site_archived(con, state["id"]):
        return False
    actor = _member(con, state, owner)
    return bool(actor and rooms.human(actor) and actor["role"] != "observer")


def _valid_assignment(con, account, state, seat):
    return (
        state["id"] == account["active_room"]
        and seat.get("agentId") == account["id"]
        and seat.get("kind") == "ai"
        and seat["owner"] == seat["admin"] == account["owner"]
        and seat["persona"] == account["persona"]
        and _can_enter(con, state, account["owner"])
    )


def _assignment(con, account):
    if account["active_room"]:
        state = load_room(con, account["active_room"])
        seat = _bound_seat(con, state, account)
        if seat and _valid_assignment(con, account, state, seat):
            return state, seat
    return None, None


def _lease_online(con, state, seat):
    return bool(
        seat
        and seat["status"] not in ("standby", "offline")
        and rooms.recently_seen(con, state["id"], seat["id"])
        and con.execute(
            "SELECT 1 FROM keys WHERE room=? AND seat=? AND type='agent_lease' AND expires>?",
            (state["id"], seat["id"], time.time()),
        ).fetchone()
    )


def public_agent(con, account):
    state, seat = _assignment(con, account)
    key = _runtime_key(account, state, seat) if account["token_hash"] else None
    runtime = getattr(con, "runtime", None)
    report = runtime.agent_report(key) if runtime and key else None
    reply = runtime.agent_reply(key) if runtime and key else None
    connecting = bool(
        runtime and key and seat and seat["status"] == "standby"
        and runtime.agent_move(rooms.agent_move_key(state, seat))[0]
    )
    aid = (account["avatar_id"] if "avatar_id" in account.keys() else None) or None
    return {
        "id": account["id"],
        "name": account["name"],
        "persona": account["persona"],
        "avatar": f"/api/avatars/{aid}" if aid else None,
        "avatarId": aid,
        "activeRoom": state["id"] if state else None,
        "activeSeat": seat["id"] if seat else None,
        "role": seat["role"] if seat else None,
        "online": _lease_online(con, state, seat),
        "connecting": connecting,
        "paired": bool(account["token_hash"]),
        "bridge": report["bridge"] if report else None,
        "wake": report["wake"] if report else None,
        "lastReply": {k: reply[k] for k in ("result", "at")} if reply else None,
        "pairingPending": bool(
            con.execute(
                "SELECT 1 FROM agent_pairs WHERE agent=? AND code_hash IS NOT NULL AND expires>?",
                (account["id"], time.time()),
            ).fetchone()
        ),
    }


def list_owned(con, owner):
    accounts = con.execute(
        "SELECT * FROM agent_accounts WHERE owner=? ORDER BY name,id", (owner,)
    ).fetchall()
    return {
        "agents": [public_agent(con, account) for account in accounts],
        "legacy": [
            dict(row)
            for row in con.execute(
                """SELECT r.id AS room,s.seat,s.name,r.name AS roomName
                   FROM room_seats s JOIN rooms r ON r.id=s.room
                   JOIN members m ON m.room=s.room AND m.user=s.owner
                   WHERE s.owner=? AND s.kind='ai' AND s.admin=s.owner
                     AND NOT EXISTS (SELECT 1 FROM agent_seats a WHERE a.room=r.id AND a.seat=s.seat)
                     AND NOT EXISTS (SELECT 1 FROM site_archives sa WHERE sa.room=r.id)
                   ORDER BY roomName,s.name,s.seat""",
                (owner,),
            )
        ],
    }


def _drop_room_keys(con, state, seat):
    con.execute("DELETE FROM keys WHERE room=? AND seat=?", (state["id"], seat["id"]))


def _pause_seat(con, state, seat):
    _drop_room_keys(con, state, seat)
    scheduler.cancel(state, seat["id"])
    if runtime := getattr(con, "runtime", None):
        runtime.clear_seat(state["id"], seat["id"])
    seat["status"] = "standby"
    seat["agentEpoch"] = seat.get("agentEpoch", 0) + 1


def _bind(con, account, state, seat):
    seat["agentId"] = account["id"]
    con.execute(
        "INSERT INTO agent_seats VALUES(?,?,?)",
        (account["id"], state["id"], seat["id"]),
    )


def _destination(con, account, user, rid, role):
    if _site_archived(con, rid):
        raise UnavailableRoom("站点已封存该房间")
    if rid == rooms.LOUNGE:
        row = con.execute("SELECT 1 FROM rooms WHERE id=?", (rid,)).fetchone()
        if row:
            state = load_room(con, rid)
            if state.get("archived"):
                raise UnavailableRoom("房间已结团")
            if _member(con, state, user["id"]) is None:
                rooms.join_lounge(con, user)
                state = load_room(con, rid)
        else:
            rooms.join_lounge(con, user)
            state = load_room(con, rid)
    else:
        state = load_room(con, rid)
    if not _can_enter(con, state, user["id"]):
        raise UnavailableRoom("请先以非旁观者身份加入未结团的房间")
    seat = _bound_seat(con, state, account)
    if not seat:
        seat = rooms.make_ai_seat(
            state,
            _member(con, state, user["id"]),
            account["name"],
            "pl" if rid == rooms.LOUNGE else role,
            account["persona"],
        )
        if rid == rooms.LOUNGE:
            seat["wake"] = "free"
        state["seats"][seat["id"]] = seat
        _bind(con, account, state, seat)
    return state, seat


def _assign(con, account, destination, origin=None, *, track_move=False):
    """Change active assignment, leaving an in-flight command's origin for its caller to save."""
    new_room, new_seat = destination if destination else (None, None)
    old_rid = account["active_room"]
    new_rid = new_room["id"] if new_room else None
    if old_rid == new_rid:
        return set()
    changed = set()
    runtime = getattr(con, "runtime", None)
    connecting = False
    move_deadline = None
    if old_rid:
        old_room = origin if origin is not None else load_room(con, old_rid)
        old_seat = _bound_seat(con, old_room, account)
        if old_seat:
            if track_move and runtime and account["token_hash"]:
                connecting = scheduler.accepts_jobs(old_seat) and _lease_online(con, old_room, old_seat)
                if old_seat["status"] == "standby":
                    move_deadline = runtime.agent_move_deadline(
                        rooms.agent_move_key(old_room, old_seat), account["generation"]
                    )
            _pause_seat(con, old_room, old_seat)
            if origin is None:
                save(con, old_room)
            changed.add(old_rid)
    if new_room:
        _pause_seat(con, new_room, new_seat)
        if connecting or move_deadline is not None:
            runtime.start_agent_move(
                rooms.agent_move_key(new_room, new_seat), account["generation"] + 1,
                deadline=move_deadline,
            )
        save(con, new_room)
        changed.add(new_rid)
    con.execute(
        "UPDATE agent_accounts SET active_room=?,generation=generation+1 WHERE id=?",
        (new_rid, account["id"]),
    )
    return changed


def _default_lounge(con, account, user, origin=None):
    destination = None
    if account["active_room"] != rooms.LOUNGE and user:
        try:
            destination = _destination(con, account, user, rooms.LOUNGE, "pl")
        except UnavailableRoom:
            pass
    return _assign(con, account, destination, origin)


def create(con, user, data):
    if "legacyRoom" in data or "legacySeat" in data:
        _fields(data, {"legacyRoom", "legacySeat", "requestId"})
        rid = _room_id(data["legacyRoom"])
        sid = rooms.string(data["legacySeat"], "席位 ID", 120)
        signature = digest(encode([rid, sid]))
    else:
        _fields(data, {"name", "requestId"})
        name = rooms.string(data["name"], "名称", 80)
        signature = digest(encode([name]))
        rid = None
    request = rooms.string(data["requestId"], "请求 ID", 200)
    prior = con.execute(
        "SELECT signature,agent FROM agent_creations WHERE owner=? AND request_id=?",
        (user["id"], request),
    ).fetchone()
    if prior:
        if prior["signature"] != signature:
            raise ValueError("同一请求 ID 的参数已改变")
        return public_agent(con, owned(con, prior["agent"], user["id"])), set()
    persona = uid()
    avatar_id = None
    if rid:
        state = load_room(con, rid)
        seat = rooms.target(state, sid)
        rooms.allow(
            not _site_archived(con, rid)
            and _member(con, state, user["id"])
            and seat["kind"] == "ai"
            and seat["owner"] == seat["admin"] == user["id"]
            and not seat.get("agentId"),
            "只有同时持有和管理的旧 AI 席位可以认领",
        )
        name, persona = seat["name"], seat["persona"]
        legacy_avatar = seat.get("avatarId")
        if (
            isinstance(legacy_avatar, str)
            and legacy_avatar
            and con.execute(
                "SELECT 1 FROM avatar_assets WHERE id=? AND scope='agent' AND owner_user=?",
                (legacy_avatar, user["id"]),
            ).fetchone()
            is not None
        ):
            avatar_id = legacy_avatar
    aid = uid()
    con.execute(
        "INSERT INTO agent_accounts(id,owner,name,persona,avatar_id) VALUES(?,?,?,?,?)",
        (aid, user["id"], name, persona, avatar_id),
    )
    account = owned(con, aid, user["id"])
    changed = set()
    if rid:
        if avatar_id is not None:
            seat.pop("avatarId", None)
        _bind(con, account, state, seat)
        _pause_seat(con, state, seat)
        save(con, state)
        changed.add(rid)
        if _can_enter(con, state, user["id"]):
            con.execute(
                "UPDATE agent_accounts SET active_room=?,generation=generation+1 WHERE id=?",
                (rid, account["id"]),
            )
        else:
            changed.update(_default_lounge(con, account, user))
    else:
        changed.update(_default_lounge(con, account, user))
    con.execute(
        "INSERT INTO agent_creations VALUES(?,?,?,?)",
        (user["id"], request, signature, aid),
    )
    return public_agent(con, owned(con, aid, user["id"])), changed


def move(con, account, user, data):
    if not {"room"} <= data.keys() <= {"room", "role"}:
        raise ValueError("需要指定目标房间")
    role = data.get("role", "pl")
    if not isinstance(role, str) or role not in rooms.ROLES:
        raise ValueError("职能无效")
    rid = rooms.LOUNGE if data["room"] == "lounge" else _room_id(data["room"])
    destination = _destination(con, account, user, rid, role)
    changed = _assign(con, account, destination, track_move=True)
    return public_agent(con, owned(con, account["id"], user["id"])), changed


def room_changed(con, state, *, archived=False):
    """Detach active AI when the room closes or the owner's human seat becomes unusable."""
    changed = set()
    for account in con.execute(
        "SELECT * FROM agent_accounts WHERE active_room=?", (state["id"],)
    ).fetchall():
        if not archived and _can_enter(con, state, account["owner"]):
            continue
        user = con.execute(
            "SELECT id,name FROM users WHERE id=? AND disabled=0 AND reset_required=0",
            (account["owner"],),
        ).fetchone()
        changed.update(_default_lounge(con, account, user, origin=state))
    return changed


def issue_pair(con, account, data, session):
    _fields(data, {"requestId"})
    request = rooms.string(data["requestId"], "请求 ID", 200)
    # The caller can recover a lost response with the same login and request ID.
    # SQLite only stores a digest of the code, and the cookie itself stays in the browser.
    message = encode(["agent-pair", account["id"], request]).encode()
    signature = hmac.digest(session.encode(), message, "sha256")
    code = "a1_" + base64.urlsafe_b64encode(signature).decode().rstrip("=")
    key = digest(code)
    now = int(time.time())
    prior = con.execute(
        "SELECT code_hash,expires FROM agent_pairs WHERE agent=? AND request_id=?",
        (account["id"], request),
    ).fetchone()
    if prior:
        if prior["code_hash"] != key or prior["expires"] <= now:
            raise TargetChanged("本次配对码已失效，请生成新的配对码")
        return {"code": code, "expiresAt": prior["expires"] * 1000}
    expires = now + rooms.PAIRING_SECONDS
    con.execute("UPDATE agent_pairs SET code_hash=NULL WHERE agent=?", (account["id"],))
    con.execute(
        "INSERT INTO agent_pairs VALUES(?,?,?,?)",
        (account["id"], request, key, expires),
    )
    return {"code": code, "expiresAt": expires * 1000}


def _identity(account):
    return {
        "agentId": account["id"],
        "owner": account["owner"],
        "persona": account["persona"],
    }


def _revoke_lease(con, account):
    changed = set()
    if account["active_room"]:
        state = load_room(con, account["active_room"])
        seat = _bound_seat(con, state, account)
        if seat:
            _pause_seat(con, state, seat)
            save(con, state)
            changed.add(state["id"])
    con.execute(
        "UPDATE agent_accounts SET generation=generation+1 WHERE id=?", (account["id"],)
    )
    return changed


def _disconnect(con, account):
    con.execute(
        "UPDATE agent_pairs SET code_hash=NULL WHERE agent=? AND code_hash IS NOT NULL",
        (account["id"],),
    )
    if not account["token_hash"]:
        return set()
    con.execute(
        "UPDATE agent_accounts SET token_hash=NULL WHERE id=?", (account["id"],)
    )
    return _revoke_lease(con, account)


def disconnect(con, account, data):
    _fields(data, set())
    changed = _disconnect(con, account)
    return public_agent(con, owned(con, account["id"], account["owner"])), changed


def reset_seat(con, account, data):
    if not data.keys() <= {"room"}:
        raise ValueError("参数不完整或包含不支持的字段")
    raw_room = data.get("room")
    if raw_room is None:
        rid = account["active_room"]
    else:
        rid = rooms.LOUNGE if raw_room == "lounge" else _room_id(raw_room)
    if not rid:
        raise ValueError("当前没有可重置的房间席位")
    if _site_archived(con, rid):
        raise UnavailableRoom("站点已封存该房间")
    state = load_room(con, rid)
    if state.get("archived"):
        raise UnavailableRoom("房间已结团，无法重置席位")
    if not _can_enter(con, state, account["owner"]):
        raise UnavailableRoom("当前无权操作该房间的 AI 席位")
    seat = _bound_seat(con, state, account)
    if not seat:
        raise ValueError("该房间未绑定此 AI 席位")
    if (
        seat.get("agentId") != account["id"]
        or seat.get("kind") != "ai"
        or seat["owner"] != account["owner"]
        or seat["admin"] != account["owner"]
    ):
        raise PermissionError("无权重置该 AI 席位")
    _pause_seat(con, state, seat)
    if rid != account["active_room"] and (runtime := getattr(con, "runtime", None)):
        active_room, active_seat = _assignment(con, account)
        if active_seat:
            runtime.finish_agent_move(rooms.agent_move_key(active_room, active_seat))
    seat["generation"] = 0
    save(con, state)
    con.execute(
        "UPDATE agent_accounts SET generation=generation+1 WHERE id=?", (account["id"],)
    )
    return public_agent(con, owned(con, account["id"], account["owner"])), {rid}


def detach_seat(con, state, seat):
    """Unbind a removed lobby AI seat from a room, moving the account back to lounge if active here."""
    aid = seat.get("agentId")
    if not aid:
        return set()
    changed = set()
    account = con.execute("SELECT * FROM agent_accounts WHERE id=?", (aid,)).fetchone()
    if account and account["active_room"] == state["id"]:
        user = con.execute(
            "SELECT id,name FROM users WHERE id=? AND disabled=0 AND reset_required=0",
            (account["owner"],),
        ).fetchone()
        changed.update(_default_lounge(con, account, user, origin=state))
    con.execute(
        "DELETE FROM agent_seats WHERE agent=? AND room=? AND seat=?",
        (aid, state["id"], seat["id"]),
    )
    return changed


def revoke_user(con, owner):
    changed = set()
    for account in con.execute(
        "SELECT * FROM agent_accounts WHERE owner=?", (owner,)
    ).fetchall():
        changed.update(_disconnect(con, account))
    return changed


def delete_owned(con, owner):
    """Drop the account's pairings and bindings without creating any replacement seats."""
    con.execute(
        "DELETE FROM agent_pairs WHERE agent IN (SELECT id FROM agent_accounts WHERE owner=?)",
        (owner,),
    )
    con.execute(
        "DELETE FROM agent_seats WHERE agent IN (SELECT id FROM agent_accounts WHERE owner=?)",
        (owner,),
    )
    con.execute("DELETE FROM agent_creations WHERE owner=?", (owner,))
    con.execute("DELETE FROM agent_accounts WHERE owner=?", (owner,))


def _pair_account(con, code):
    if not isinstance(code, str) or not re.fullmatch(r"a1_[A-Za-z0-9_-]{43}", code):
        raise InvalidCredential()
    key = digest(code)
    account = con.execute(
        """SELECT a.* FROM agent_accounts a JOIN agent_pairs p ON a.id=p.agent
           WHERE p.code_hash=? AND p.expires>?""",
        (key, time.time()),
    ).fetchone()
    if not account or not active_user(con, account["owner"]):
        raise InvalidCredential()
    return account, key


def _pair_snapshot(con, account):
    return dict(bridge_target(con, account), generation=account["generation"])


def pair_info(con, data):
    _fields(data, {"code"})
    account, _ = _pair_account(con, data["code"])
    return _pair_snapshot(con, account)


def redeem(con, data):
    if not {"code"} <= data.keys() <= {"code", "expected"}:
        raise ValueError("参数不完整或包含不支持的字段")
    account, key = _pair_account(con, data["code"])
    if "expected" in data:
        expected = data["expected"]
        snapshot = _pair_snapshot(con, account)
        if (
            expected != snapshot
            or type(expected["generation"]) is not int
            or (
                expected["target"] is not None
                and (
                    type(expected["target"]["generation"]) is not int
                    or type(expected["target"]["fresh"]) is not bool
                    or type(expected["target"]["accessRevision"]) is not int
                )
            )
        ):
            raise TargetChanged("AI 活动席位已变化，请重新检查配对信息")
    con.execute("UPDATE agent_pairs SET code_hash=NULL WHERE code_hash=?", (key,))
    token = "at1_" + secrets.token_urlsafe(32)
    con.execute(
        "UPDATE agent_accounts SET token_hash=? WHERE id=?",
        (digest(token), account["id"]),
    )
    changed = _revoke_lease(con, account)
    return dict(_identity(account), token=token), changed


def authenticate(con, token):
    if not re.fullmatch(r"at1_[A-Za-z0-9_-]{43}", token):
        raise InvalidCredential()
    account = con.execute(
        "SELECT * FROM agent_accounts WHERE token_hash=?", (digest(token),)
    ).fetchone()
    if not account or not active_user(con, account["owner"]):
        raise InvalidCredential()
    return account


def _target(account, state, seat):
    seat_generation = seat.get("generation")
    return {
        "room": state["id"],
        "seat": seat["id"],
        "owner": seat["owner"],
        "persona": seat["persona"],
        "admin": seat["admin"],
        "fresh": type(seat_generation) is int and seat_generation == 0,
        "generation": account["generation"],
        "accessRevision": state.get("accessRevision", 0),
    }


def bridge_target(con, account):
    state, seat = _assignment(con, account)
    return dict(
        _identity(account), generation=account["generation"],
        target=_target(account, state, seat) if seat else None
    )


def _runtime_key(account, state, seat):
    return (
        account["id"],
        account["generation"],
        account["token_hash"],
        state["id"] if state else None,
        seat["id"] if seat else None,
    )


def room_wake_health(con, state):
    """Return wake failure/retrying health keyed by seat ID for active Lobby AIs in this room."""
    runtime = getattr(con, "runtime", None)
    if not runtime or not any(
        s.get("kind") == "ai" and s.get("agentId") for s in state["seats"].values()
    ):
        return {}
    accounts = con.execute(
        "SELECT * FROM agent_accounts WHERE active_room=? AND token_hash IS NOT NULL",
        (state["id"],),
    ).fetchall()
    if not accounts:
        return {}
    by_agent = {
        s["agentId"]: s
        for s in state["seats"].values()
        if s.get("kind") == "ai" and s.get("agentId")
    }
    health = {}
    for account in accounts:
        seat = by_agent.get(account["id"])
        if not seat or seat.get("status") == "standby":
            continue
        report_data = runtime.agent_report(_runtime_key(account, state, seat))
        if not report_data:
            continue
        wake = report_data.get("wake") or {}
        wake_state = wake.get("state")
        seen_at = (report_data.get("bridge") or {}).get("lastSeenAt")
        if wake_state in ("failed", "retrying"):
            entry = {"state": wake_state, "at": seen_at}
            if wake.get("reason"):
                entry["reason"] = wake["reason"]
            health[seat["id"]] = entry
        elif wake_state in ("waiting", "dispatching", "queued"):
            health[seat["id"]] = {"state": "ok", "at": seen_at}
    return health


def report(con, account, data):
    if not isinstance(data, dict):
        raise ValueError("上报必须是对象")
    _fields(data, {"generation", "target", "bridge", "wake"})
    if type(data["generation"]) is not int:
        raise ValueError("代次无效")
    target, bridge, wake = data["target"], data["bridge"], data["wake"]
    if target is not None:
        if not isinstance(target, dict):
            raise ValueError("目标无效")
        if not {"room", "seat"} <= target.keys() <= {"room", "seat", "accessRevision"}:
            raise ValueError("参数不完整或包含不支持的字段")
        if (
            not isinstance(target["room"], str)
            or not isinstance(target["seat"], str)
            or (
                "accessRevision" in target
                and type(target["accessRevision"]) is not int
            )
        ):
            raise ValueError("目标无效")
    if not isinstance(bridge, dict) or not isinstance(wake, dict):
        raise ValueError("状态无效")
    _fields(bridge, {"state", "recovery"})
    if not {"host", "capability", "verification", "state"} <= wake.keys() <= {
        "host",
        "capability",
        "verification",
        "state",
        "reason",
    }:
        raise ValueError("参数不完整或包含不支持的字段")
    enums = (
        (bridge["state"], ("ready", "waiting", "reconnecting", "stopped")),
        (bridge["recovery"], ("memory", "secure")),
        (wake["host"], ("dsh", "codex", "webhook", "qq", "other", "antigravity")),
        (wake["capability"], ("cold", "session", "manual", "unavailable")),
        (wake["verification"], ("unknown", "detected", "probed")),
        (
            wake["state"],
            (
                "disabled",
                "waiting",
                "dispatching",
                "queued",
                "retrying",
                "failed",
                "stopped",
                "unknown",
            ),
        ),
    )
    if any(not isinstance(value, str) or value not in allowed for value, allowed in enums):
        raise ValueError("状态无效")
    if (
        (wake["capability"] == "cold" and wake["host"] not in ("dsh", "codex"))
        or (wake["verification"] == "probed" and wake["host"] != "dsh")
        or (
            wake["host"] == "antigravity"
            and wake["capability"] not in ("manual", "unavailable")
        )
    ):
        raise ValueError("不支持该宿主能力组合")
    wake_payload = {
        k: wake[k] for k in ("host", "capability", "verification", "state")
    }
    if "reason" in wake and wake["reason"] is not None:
        if not isinstance(wake["reason"], str) or len(wake["reason"]) > 400:
            raise ValueError("状态原因无效")
        cleaned = sanitize_reason(wake["reason"], 160)
        if cleaned:
            wake_payload["reason"] = cleaned
    state, seat = _assignment(con, account)
    expected = (state["id"], seat["id"]) if seat else None
    actual = (target["room"], target["seat"]) if target is not None else None
    if data["generation"] != account["generation"] or actual != expected:
        raise TargetChanged("AI 活动席位已变化，请重新查询")
    con.runtime.save_agent_report(_runtime_key(account, state, seat), bridge, wake_payload)
    return {"ok": True}


def record_reply(con, state, seat, result, *, draft=None, review=False):
    aid = seat.get("agentId")
    account = con.execute("SELECT * FROM agent_accounts WHERE id=?", (aid,)).fetchone()
    runtime = getattr(con, "runtime", None)
    if not runtime or not account or not account["token_hash"]:
        return
    current_state, current_seat = _assignment(con, account)
    if not current_seat or current_state["id"] != state["id"] or current_seat["id"] != seat["id"]:
        return
    key = _runtime_key(account, state, seat)
    if review:
        previous = runtime.agent_reply(key)
        if not previous or previous["result"] != "draft_pending" or previous["draft"] != draft:
            return
    runtime.save_agent_reply(key, result, draft=draft if result == "draft_pending" else None)


def enter(con, account, data):
    state, seat = _assignment(con, account)
    manifest = data.get("manifest")
    reset_memory = data.get("resetMemory", False)
    if type(reset_memory) is not bool:
        raise ValueError("重置标识无效")
    binding = _target(account, state, seat) if seat else None
    if (
        not binding
        or data.get("room") != binding["room"]
        or data.get("seat") != binding["seat"]
        or type(data.get("generation")) is not int
        or data["generation"] != binding["generation"]
        or not isinstance(manifest, dict)
        or any(
            manifest.get(k) != binding[k] for k in ("room", "seat", "owner", "persona")
        )
    ):
        raise TargetChanged("AI 活动席位已变化，请重新查询")
    runtime = getattr(con, "runtime", None)
    pending = runtime.finish_agent_move(rooms.agent_move_key(state, seat)) if runtime else None
    if reset_memory:
        _drop_room_keys(con, state, seat)
        scheduler.cancel(state, seat["id"])
        if runtime:
            runtime.clear_seat(state["id"], seat["id"])
        seat["agentEpoch"] = seat.get("agentEpoch", 0) + 1
        seat["generation"] = 1
        binding = dict(binding, fresh=True, memoryReset=True)
    else:
        seat["generation"] = seat.get("generation", 0) + 1
    seat["status"] = "online"
    lease = rooms.issue_key(con, state, seat, "agent_lease")
    rooms.seen(con, state, seat)
    if pending and not reset_memory and pending[0] == account["generation"]:
        _resume_move_mention(con, state, seat, *pending[1])
    if runtime:
        runtime.save_seat_health(state["id"], seat["id"], "ok")
    save(con, state)
    return dict(binding, agentId=account["id"], lease=lease, state="ready"), {
        state["id"]
    }


def _resume_move_mention(con, state, seat, job, access_revision):
    if job["channel"].startswith("dm/") and state.get("accessRevision", 0) != access_revision:
        return
    original = job["event"]
    row = con.execute(
        "SELECT id,body FROM events WHERE room=? AND id=?", (state["id"], original["id"])
    ).fetchone()
    if not row:
        return
    event = rooms.event_from_row(row)
    sender = state["seats"].get(original["seat"])
    if (
        event["version"] == original["version"]
        and event["seat"] == original["seat"]
        and sender and rooms.human(sender)
        and rooms.channel_access(state, sender, event["channel"], True)
    ):
        scheduler.resume_move_mention(state, seat, dict(job, event=event, text=event["text"]))


def valid_lease(con, state, seat):
    aid = seat.get("agentId")
    account = con.execute("SELECT * FROM agent_accounts WHERE id=?", (aid,)).fetchone()
    return bool(
        account
        and account["token_hash"]
        and _valid_assignment(con, account, state, seat)
        and _bound_seat(con, state, account) is seat
    )
