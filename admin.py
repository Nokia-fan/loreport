"""Site administration. The CLI requires access to the server database."""

import argparse
import getpass
import json
import re
import secrets
import sqlite3
import sys
import time
from contextlib import closing
from pathlib import Path

import agent_accounts
import character_library
import media
import room as rooms
import scheduler
from storage import (
    ACTIVE_ACCOUNT,
    DEFAULT_DB,
    Database,
    account_name,
    active_user,
    audit,
    digest,
    encode,
    load_room,
    new_password,
    platform_settings,
    save,
    uid,
)

PAGE_SIZE = 25
RESET_SECONDS = 30 * 60
ROOM_ARCHIVED = "(sa.room IS NOT NULL OR r.archived=1)"


def require_admin(user):
    if not user or user["siteRole"] != "admin":
        raise PermissionError("需要站点管理员权限")


def room_is_archived(con, room_id):
    return (
        con.execute("SELECT 1 FROM site_archives WHERE room=?", (room_id,)).fetchone()
        is not None
    )


def require_room_open(con, room_id):
    if room_is_archived(con, room_id):
        raise PermissionError("站点已封存该房间")


def _user(con, user_id):
    row = con.execute(
        "SELECT id,name,site_role,disabled,reset_required FROM users WHERE id=?",
        (user_id,),
    ).fetchone()
    if row is None:
        raise LookupError("账户不存在")
    return row


def _user_item(row):
    return {
        "id": row["id"],
        "name": row["name"],
        "siteRole": row["site_role"],
        "disabled": bool(row["disabled"]),
        "resetRequired": bool(row["reset_required"]),
        "localPasswordOnly": row["site_role"] == "admin",
    }


def _revoke_access(con, user_id):
    con.execute("DELETE FROM helper_grants WHERE owner=?", (user_id,))
    con.execute("DELETE FROM sessions WHERE user=?", (user_id,))
    rooms = {
        row["room"]
        for row in con.execute("SELECT room FROM members WHERE user=?", (user_id,))
    }
    rows = con.execute(
        """
        DELETE FROM keys
        WHERE (room,seat) IN (
            SELECT room,seat FROM room_seats WHERE owner=? OR admin=?
        )
        RETURNING room
        """,
        (user_id, user_id),
    )
    rooms.update(row["room"] for row in rows)
    rooms.update(agent_accounts.revoke_user(con, user_id))
    return rooms


def _last_admin(con, row):
    if row["site_role"] != "admin" or row["disabled"] or row["reset_required"]:
        return False
    return con.execute(
        "SELECT 1 FROM users WHERE id!=? AND site_role='admin' AND "
        + ACTIVE_ACCOUNT + " LIMIT 1",
        (row["id"],),
    ).fetchone() is None


def _update_user(con, actor, row, data):
    _fields(data, {"siteRole", "disabled"})
    old_role, old_disabled = row["site_role"], bool(row["disabled"])
    role = data.get("siteRole", old_role)
    disabled = data.get("disabled", old_disabled)
    if role not in ("member", "admin") or type(disabled) is not bool:
        raise ValueError("账户角色或停用状态无效")
    if old_role == role and old_disabled == disabled:
        return _user_item(row), ()

    if (disabled or role != "admin") and _last_admin(con, row):
        raise PermissionError("必须保留至少一名可用的站点管理员")
    if old_role != "admin" and role == "admin" and (disabled or row["reset_required"]):
        raise ValueError("晋升前须启用账户并完成口令重置")

    user_id = row["id"]
    con.execute(
        "UPDATE users SET site_role=?,disabled=? WHERE id=?", (role, disabled, user_id)
    )
    rooms = set()
    if old_role != role:
        con.execute("DELETE FROM helper_grants WHERE owner=?", (user_id,))
        con.execute("DELETE FROM sessions WHERE user=?", (user_id,))
        if not (disabled and not old_disabled):
            rooms.update(agent_accounts.revoke_user(con, user_id))
        audit(con, actor, "user.role", "user", user_id, {"from": old_role, "to": role})
    if old_disabled != disabled:
        if disabled:
            con.execute("DELETE FROM password_resets WHERE user_id=?", (user_id,))
            rooms.update(_revoke_access(con, user_id))
        audit(
            con, actor, "user.disable" if disabled else "user.enable", "user", user_id
        )
    return _user_item(_user(con, user_id)), rooms


def _issue_reset(con, user_id):
    token = secrets.token_urlsafe(32)
    expires = int(time.time()) + RESET_SECONDS
    con.execute(
        """
        INSERT INTO password_resets(user_id,token_hash,expires) VALUES(?,?,?)
        ON CONFLICT(user_id) DO UPDATE SET token_hash=excluded.token_hash,expires=excluded.expires
        """,
        (user_id, digest(token), expires),
    )
    con.execute("UPDATE users SET reset_required=1 WHERE id=?", (user_id,))
    return {"resetToken": token, "expiresAt": expires * 1000}


def _reset_password(con, actor, row):
    if row["site_role"] == "admin":
        raise PermissionError("站点管理员的口令须在服务器本机重置")
    if row["disabled"]:
        raise PermissionError("请先启用该账户")
    user_id = row["id"]
    response = _issue_reset(con, user_id)
    rooms = _revoke_access(con, user_id)
    audit(con, actor, "user.password_reset", "user", user_id)
    return response, rooms


def _claim_issuance(con, actor, request_id, operation, subject):
    if (
        not isinstance(request_id, str)
        or re.fullmatch("[a-zA-Z0-9_-]{16,80}", request_id) is None
    ):
        raise ValueError("操作 ID 无效")
    signature = digest(encode((operation, subject)))
    created = con.execute(
        "INSERT INTO admin_issuances VALUES(?,?,?) ON CONFLICT(actor_id,request_id) DO NOTHING",
        (actor["id"], request_id, signature),
    ).rowcount
    if created:
        return
    stored = con.execute(
        "SELECT signature FROM admin_issuances WHERE actor_id=? AND request_id=?",
        (actor["id"], request_id),
    ).fetchone()
    if stored["signature"] != signature:
        raise ValueError("同一操作 ID 的参数已改变")
    raise ValueError("重置码已签发且仅显示一次。如未收到，请重新发放。")


def _invite_member(con, actor, data):
    _fields(data, {"name", "requestId"}, required=True)
    name = account_name(data.get("name"))
    _claim_issuance(con, actor, data.get("requestId"), "create", name)
    user_id = uid()
    try:
        con.execute(
            "INSERT INTO users(id,name,salt,password,reset_required) VALUES(?,?,?,?,1)",
            (user_id, name, secrets.token_bytes(16), secrets.token_bytes(64)),
        )
    except sqlite3.IntegrityError as exc:
        raise ValueError("该账户名已被使用") from exc
    response = _issue_reset(con, user_id)
    response["user"] = _user_item(_user(con, user_id))
    audit(con, actor, "user.create", "user", user_id, {"siteRole": "member"})
    return response


def _fields(data, allowed, required=False):
    if set(data) - allowed or (required and not data):
        raise ValueError("操作参数无效")


class ImpactChanged(ValueError):
    """An operator must see the new scope before confirming again."""


def _active_owner(con, state):
    owner_id = state.get("owner")
    if not owner_id:
        return False
    row = con.execute(
        """SELECT m.seat FROM members m JOIN users u ON u.id=m.user
           WHERE m.room=? AND m.user=? AND u.disabled=0 AND u.reset_required=0""",
        (state["id"], owner_id),
    ).fetchone()
    seat = state["seats"].get(row["seat"]) if row else None
    return bool(seat and rooms.human(seat) and seat["owner"] == owner_id)


def _valid_ai_host(con, state, host):
    if not (
        host.get("kind") == "ai"
        and scheduler.accepts_jobs(host)
        and active_user(con, host["owner"])
        and active_user(con, host["admin"])
    ):
        return False
    if host.get("agentId"):
        lease_type = "agent_lease"
        if not agent_accounts.valid_lease(con, state, host):
            return False
    else:
        lease_type = "lease"
    return (
        con.execute(
            """SELECT 1 FROM keys WHERE room=? AND seat=?
               AND type=? AND expires>?""",
            (state["id"], host["id"], lease_type, time.time()),
        ).fetchone()
        is not None
    )


def _room_impact(con, state, user_id):
    owner = state["owner"] == user_id
    affected = []
    hosts = []
    removes_host = False
    for sid, seat in sorted(state["seats"].items()):
        owned = seat["owner"] == user_id
        if owned or seat["admin"] == user_id:
            affected.append({
                "id": sid, "name": seat["name"], "kind": seat["kind"],
                "role": seat["role"], "action": "remove" if owned else "return",
            })
            # A returned AI also loses its lease until the original owner reconnects.
            removes_host |= seat["role"] == "kp"
        elif seat["role"] == "kp":
            hosts.append(seat)
    successors = []
    remaining_host = False
    if owner or removes_host:
        # An AI KP cannot appoint human KPs, kick seats, rotate invites, or unarchive;
        # only count it when the room is open and an active remaining owner can steward.
        ai_steward_ok = None
        for host in hosts:
            if rooms.human(host):
                member = con.execute(
                    """SELECT u.id,u.name,m.seat FROM members m JOIN users u ON u.id=m.user
                       WHERE m.room=? AND m.seat=? AND m.user=?
                       AND u.disabled=0 AND u.reset_required=0""",
                    (state["id"], host["id"], host["owner"]),
                ).fetchone()
                if member:
                    remaining_host = True
                    if owner:
                        successors.append(dict(member))
            elif not remaining_host:
                if ai_steward_ok is None:
                    ai_steward_ok = (
                        not owner
                        and not state.get("archived")
                        and not room_is_archived(con, state["id"])
                        and _active_owner(con, state)
                    )
                if ai_steward_ok and _valid_ai_host(con, state, host):
                    remaining_host = True
    blockers = []
    if owner:
        blockers.append("该账号是房主，请先交接给房内另一名可用的真人主持。")
    if removes_host and not remaining_host and state.get("kind") != "lounge":
        blockers.append("移除后没有可用主持，请先在房间内将另一名可用成员设为主持。")
    return {
        "id": state["id"], "name": state["name"], "owner": owner,
        "seats": affected, "successors": successors, "blockers": blockers,
    }


def _deletion_preview(con, actor, row):
    """Bind the confirmation to identities and ownership, not chat or heartbeat revisions."""
    user_id = row["id"]
    if actor.get("id") == user_id:
        raise PermissionError("不可在后台删除当前登录的管理员账号")
    blockers = ["必须保留至少一名可用的站点管理员"] if _last_admin(con, row) else []
    accounts = con.execute(
        "SELECT id,name,active_room,generation FROM agent_accounts WHERE owner=? ORDER BY id",
        (user_id,),
    ).fetchall()
    agents = [{"id": a["id"], "name": a["name"]} for a in accounts]
    memberships = dict(con.execute(
        "SELECT room,seat FROM members WHERE user=? ORDER BY room", (user_id,)
    ))
    room_ids = set(memberships)
    room_ids.update(r[0] for r in con.execute(
        """SELECT id FROM rooms WHERE owner=?
           UNION SELECT room FROM room_seats WHERE owner=? OR admin=?
           UNION SELECT s.room FROM agent_seats s JOIN agent_accounts a ON s.agent=a.id
                 WHERE a.owner=?""",
        (user_id,) * 4,
    ))
    affected = []
    identities = []
    for rid in sorted(room_ids):
        state = load_room(con, rid)
        item = _room_impact(con, state, user_id)
        affected.append(item)
        for entry in item["seats"]:
            seat = state["seats"][entry["id"]]
            identities.append((rid, seat["id"], seat["owner"], seat["admin"], seat.get("agentId")))
    character_cards = [
        tuple(card)
        for card in con.execute(
            "SELECT id,version FROM character_cards WHERE owner=? ORDER BY id",
            (user_id,),
        )
    ]
    media_counts, media_fingerprint = media.preview_owned(con, user_id)
    plan = {
        "user": _user_item(row),
        "agents": agents,
        "characterCards": len(character_cards),
        "avatars": media_counts["avatars"],
        "backgrounds": media_counts["backgrounds"],
        "rooms": affected,
        "blockers": blockers,
    }
    # Require a new preview after authority changes or a personal card changes.
    # The fingerprint includes private card IDs and versions without exposing them.
    # Exclude expired sessions because Database.session() globally prunes rows
    # with expires<=int(time.time()) whenever any unrelated user logs in or registers.
    now = int(time.time())
    grants = con.execute(
        """SELECT key FROM sessions WHERE user=? AND expires>?
           UNION ALL SELECT token_hash FROM password_resets WHERE user_id=?
           UNION ALL SELECT token_hash FROM agent_accounts WHERE owner=? AND token_hash IS NOT NULL
           UNION ALL SELECT p.code_hash FROM agent_pairs p JOIN agent_accounts a ON p.agent=a.id
                     WHERE a.owner=? AND p.code_hash IS NOT NULL
           UNION ALL SELECT key FROM keys WHERE (room,seat) IN (
               SELECT room,seat FROM room_seats WHERE owner=? OR admin=?
           ) ORDER BY 1""",
        (user_id, now, user_id, user_id, user_id, user_id, user_id),
    )
    plan["impact"] = digest(encode([
        actor.get("id"), plan, identities, memberships,
        [tuple(a) for a in accounts], [r[0] for r in grants], character_cards,
        media_fingerprint, [tuple(r) for r in con.execute(
            "SELECT * FROM helper_grants WHERE owner=? ORDER BY id", (user_id,)
        )],
    ]))
    return plan


def _checked_impact(con, actor, user_id, data):
    plan = _deletion_preview(con, actor, _user(con, user_id))
    if not isinstance(data.get("impact"), str) or not data["impact"]:
        raise ValueError("请先查看删除影响范围")
    if plan["impact"] != data["impact"]:
        raise ImpactChanged("账号或影响范围已变化，请重新预览并确认")
    return plan


def _transfer_room(con, actor, user_id, data):
    _fields(data, {"roomId", "successorId", "impact"}, required=True)
    plan = _checked_impact(con, actor, user_id, data)
    item = next((r for r in plan["rooms"] if r["id"] == data.get("roomId")), None)
    if not item or not item["owner"] or not any(
        person["id"] == data.get("successorId") for person in item["successors"]
    ):
        raise ValueError("只能将该账号的房间交接给房内另一名可用的真人主持")
    state = load_room(con, item["id"])
    state["owner"] = data["successorId"]
    # A successor is already a human KP. No listener's audience has changed.
    save(con, state)
    audit(con, actor, "room.transfer", "room", state["id"], {
        "from": user_id, "to": state["owner"], "result": "transferred",
    })
    return {"transferred": True}, {state["id"]}


def _delete_user(con, actor, user_id, data):
    """Run after BEGIN IMMEDIATE. The preview and all affected rooms share this snapshot."""
    _fields(data, {"confirmName", "impact"}, required=True)
    plan = _checked_impact(con, actor, user_id, data)
    user = plan["user"]
    if data.get("confirmName") != user["name"]:
        raise ValueError("输入的账号名与目标不一致，未删除账号")
    if plan["blockers"]:
        raise PermissionError(plan["blockers"][0])
    if any(r["blockers"] for r in plan["rooms"]):
        raise ImpactChanged("仍有房间需要交接房主或主持，请先完成交接")

    # Remove lobby registrations before detaching seats so no departing AI
    # can be automatically reassigned to the lounge.
    agent_ids = {agent["id"] for agent in plan["agents"]}
    agent_accounts.delete_owned(con, user_id)
    deleted_cards = character_library.delete_owned(con, user_id)
    con.execute("DELETE FROM helper_grants WHERE owner=?", (user_id,))
    memberships = con.execute("DELETE FROM members WHERE user=?", (user_id,)).rowcount
    removed, returned = set(), set()
    for item in plan["rooms"]:
        rid = item["id"]
        state = load_room(con, rid)
        for entry in item["seats"]:
            pair = (rid, entry["id"])
            (removed if entry["action"] == "remove" else returned).add(pair)
        rooms.remove_account(con, state, user_id, agent_ids)
        save(con, state)
    deleted_media = media.delete_owned(con, user_id, removed_seats=removed)
    if con.runtime:
        con.runtime.forget_account(user_id, agent_ids, removed)
    con.execute("DELETE FROM sessions WHERE user=?", (user_id,))
    con.execute("DELETE FROM password_resets WHERE user_id=?", (user_id,))
    con.execute("DELETE FROM admin_issuances WHERE actor_id=?", (user_id,))
    con.execute("DELETE FROM users WHERE id=?", (user_id,))
    counts = {
        "agents": len(agent_ids),
        "characterCards": deleted_cards,
        "avatars": deleted_media["avatars"],
        "backgrounds": deleted_media["backgrounds"],
        "rooms": len(plan["rooms"]),
        "memberships": memberships,
        "seats": len(removed),
        "returned": len(returned),
    }
    audit(con, actor, "user.delete", "user", user_id, {
        "name": user["name"], "result": "deleted", "counts": counts,
    })
    return {"deleted": True, "user": {"id": user_id, "name": user["name"]},
            "counts": counts}, {item["id"] for item in plan["rooms"]}


def _update_settings(con, actor, data):
    _fields(data, {"siteName", "registrationsOpen"}, required=True)
    old = platform_settings(con)
    name = data.get("siteName", old["siteName"])
    opened = data.get("registrationsOpen", old["registrationsOpen"])
    if not isinstance(name, str) or not 1 <= len(name.strip()) <= 60:
        raise ValueError("站点名称须为 1 至 60 个字符")
    if type(opened) is not bool:
        raise ValueError("注册状态无效")
    current = {"siteName": name.strip(), "registrationsOpen": opened}
    if current != old:
        con.execute(
            "UPDATE platform_settings SET site_name=?,registrations_open=? WHERE id=1",
            (current["siteName"], opened),
        )
        audit(
            con,
            actor,
            "settings.update",
            "settings",
            "site",
            {
                key: {"from": old[key], "to": value}
                for key, value in current.items()
                if value != old[key]
            },
        )
    return current


def _query_param(params, key, default):
    values = params.get(key)
    if not values:
        return default
    if len(values) != 1:
        raise ValueError("筛选参数重复")
    return values[0]


def _page(params):
    page = int(_query_param(params, "page", "1"))
    if not 1 <= page <= 1_000_000:
        raise ValueError("页码无效")
    return page


def _paged(con, page, fields, source, params, order, transform):
    total = con.execute("SELECT COUNT(*) " + source, params).fetchone()[0]
    rows = con.execute(
        "SELECT " + fields + " " + source + " ORDER BY " + order + " LIMIT ? OFFSET ?",
        (*params, PAGE_SIZE, (page - 1) * PAGE_SIZE),
    )
    return {
        "items": [transform(row) for row in rows],
        "total": total,
        "page": page,
        "pageSize": PAGE_SIZE,
    }


def _like(params):
    query = _query_param(params, "q", "").strip()
    if len(query) > 120:
        raise ValueError("搜索字词过长")
    return (
        "%" + query.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"
    )


def _users(con, params):
    status = _query_param(params, "status", "all")
    role = _query_param(params, "role", "all")
    statuses = {
        "all": "1",
        "active": ACTIVE_ACCOUNT,
        "disabled": "disabled=1",
        "reset": "disabled=0 AND reset_required=1",
    }
    if status not in statuses or role not in ("all", "member", "admin"):
        raise ValueError("账户筛选条件无效")
    query = _like(params)
    return _paged(
        con,
        _page(params),
        "id,name,site_role,disabled,reset_required",
        "FROM users WHERE (" + statuses[status] + ") AND (?='all' OR site_role=?) "
        "AND (name LIKE ? ESCAPE '\\' OR id LIKE ? ESCAPE '\\')",
        (role, role, query, query),
        "name,id",
        _user_item,
    )


_ROOM_SOURCE = """
    FROM rooms r
    LEFT JOIN site_archives sa ON sa.room=r.id
    LEFT JOIN users u ON u.id=r.owner
"""
_ROOM_FIELDS = (
    """
    r.id, r.name, r.kind AS type, COALESCE(u.name,'') AS ownerName,
    r.seat_count AS seats,
    sa.room IS NOT NULL AS siteArchived,
    """
    + ROOM_ARCHIVED
    + """ AS archived,
    r.updated*1000 AS updated
"""
)


def _room_item(row):
    item = dict(row)
    item["siteArchived"] = bool(item["siteArchived"])
    item["archived"] = bool(item["archived"])
    return item


def _rooms(con, params):
    status = _query_param(params, "status", "all")
    status_filters = {
        "all": "1",
        "active": "NOT " + ROOM_ARCHIVED,
        "archived": ROOM_ARCHIVED,
    }
    if status not in status_filters:
        raise ValueError("房间筛选条件无效")
    query = _like(params)
    return _paged(
        con,
        _page(params),
        _ROOM_FIELDS,
        _ROOM_SOURCE
        + " WHERE "
        + status_filters[status]
        + """ AND (
            r.name LIKE ? ESCAPE '\\'
            OR r.id LIKE ? ESCAPE '\\' OR u.name LIKE ? ESCAPE '\\'
        )""",
        (query, query, query),
        "r.updated DESC,r.id",
        _room_item,
    )


def _archive_room(con, actor, room_id, data):
    _fields(data, {"archived"}, required=True)
    archived = data.get("archived")
    if type(archived) is not bool:
        raise ValueError("封存状态无效")
    query = "SELECT " + _ROOM_FIELDS + _ROOM_SOURCE + " WHERE r.id=?"
    row = con.execute(query, (room_id,)).fetchone()
    if row is None:
        raise LookupError("房间不存在")
    if bool(row["siteArchived"]) == archived:
        return _room_item(row), ()
    state = load_room(con, room_id)
    changed = {room_id}
    if archived:
        con.execute("INSERT INTO site_archives(room) VALUES(?)", (room_id,))
        con.execute(
            "DELETE FROM keys WHERE room=? AND type IN ('lease','agent_lease')",
            (room_id,),
        )
        changed.update(agent_accounts.room_changed(con, state, archived=True))
    else:
        con.execute("DELETE FROM site_archives WHERE room=?", (room_id,))
    con.execute("DELETE FROM keys WHERE room=? AND type='pair'", (room_id,))
    save(con, state)
    audit(con, actor, "room.archive" if archived else "room.restore", "room", room_id)
    return _room_item(con.execute(query, (room_id,)).fetchone()), changed


def _audit(con, params):
    def item(row):
        return dict(row, details=json.loads(row["details"]))

    return _paged(
        con,
        _page(params),
        "id,at,actor,actor_id AS actorId,action,target_type AS targetType,target_id AS targetId,details",
        "FROM admin_audit",
        (),
        "id DESC",
        item,
    )


def _dashboard(con):
    members = con.execute(
        """
        SELECT COUNT(*) AS users,
               COUNT(CASE WHEN disabled=0 AND reset_required=0 THEN 1 END) AS activeUsers,
               COUNT(CASE WHEN disabled=1 THEN 1 END) AS disabledUsers,
               COUNT(CASE WHEN site_role='admin' THEN 1 END) AS admins
        FROM users
        """
    ).fetchone()
    rooms = con.execute(
        "SELECT COUNT(*) AS rooms,COUNT(CASE WHEN "
        + ROOM_ARCHIVED
        + " THEN 1 END) AS archivedRooms FROM rooms r LEFT JOIN site_archives sa ON sa.room=r.id"
    ).fetchone()
    now = int(time.time())
    sessions = con.execute(
        "SELECT COUNT(*) FROM sessions s JOIN users u ON u.id=s.user WHERE s.expires>? AND "
        + ACTIVE_ACCOUNT,
        (now,),
    ).fetchone()[0]
    leases = con.execute(
        "SELECT COUNT(*) FROM keys WHERE type IN ('lease','agent_lease') AND expires>?",
        (now,),
    ).fetchone()[0]
    return {
        "status": "ok",
        "counts": dict(
            members, **dict(rooms), activeSessions=sessions, activeLeases=leases
        ),
        "settings": platform_settings(con),
    }


def handle(con, user, path, post, params, data):
    """Dispatch authenticated requests inside the caller's DB transaction."""
    require_admin(user)
    if path == "/api/admin/settings":
        return (
            _update_settings(con, user, data) if post else platform_settings(con)
        ), ()
    if post and path == "/api/admin/users":
        return _invite_member(con, user, data), ()
    removal = re.fullmatch(r"/api/admin/users/([0-9a-f]{24})/(delete|transfer-room)", path)
    if removal:
        if post:
            operation = _delete_user if removal[2] == "delete" else _transfer_room
            return operation(con, user, removal[1], data)
        if removal[2] == "delete":
            return _deletion_preview(con, user, _user(con, removal[1])), ()
    if not post:
        if path == "/api/admin/dashboard":
            return _dashboard(con), ()
        readers = {
            "/api/admin/users": _users,
            "/api/admin/rooms": _rooms,
            "/api/admin/audit": _audit,
        }
        if path in readers:
            return readers[path](con, params), ()
    else:
        room = re.fullmatch(r"/api/admin/rooms/([0-9a-f]{24})", path)
        if room:
            return _archive_room(con, user, room[1], data)
        account = re.fullmatch(
            r"/api/admin/users/([0-9a-f]{24})(?:/(password|sessions))?", path
        )
        if account:
            row = _user(con, account[1])
            if account[2] is None:
                return _update_user(con, user, row, data)
            if account[2] == "password":
                _fields(data, {"requestId"}, required=True)
                _claim_issuance(con, user, data.get("requestId"), "reset", row["id"])
                return _reset_password(con, user, row)
            _fields(data, set())
            revoked = con.execute(
                "DELETE FROM sessions WHERE user=?", (row["id"],)
            ).rowcount
            if revoked:
                audit(
                    con, user, "user.sessions", "user", row["id"], {"revoked": revoked}
                )
            return {"revoked": revoked}, ()
    raise LookupError()


def _local_create(con, actor, name, credentials):
    if con.execute("SELECT 1 FROM users WHERE site_role='admin' LIMIT 1").fetchone():
        raise PermissionError("已存在站点管理员，请使用 grant 或 reset")
    user_id = uid()
    try:
        con.execute(
            "INSERT INTO users(id,name,salt,password,site_role) VALUES(?,?,?,?,'admin')",
            (user_id, name, *credentials),
        )
    except sqlite3.IntegrityError as exc:
        raise ValueError("该账户名已被使用，可用 grant 升级现有账户") from exc
    audit(con, actor, "user.create", "user", user_id, {"siteRole": "admin"})


def _interactive_password():
    if not sys.stdin.isatty():
        raise ValueError("请在本机交互式终端输入口令")
    first = getpass.getpass("新口令：")
    second = getpass.getpass("重复口令：")
    if not secrets.compare_digest(first.encode(), second.encode()):
        raise ValueError("两次输入的口令不同")
    return new_password(first)


def _show_impact(plan):
    user = plan["user"]
    print(f'目标账号 {encode(user["name"])}  ID {user["id"]}')
    print(
        f'名下大厅 AI 共 {len(plan["agents"])} 个，个人角色卡 {plan.get("characterCards", 0)} 张，'
        f'头像 {plan.get("avatars", 0)} 个，桌面背景 {plan.get("backgrounds", 0)} 项，'
        f'涉及 {len(plan["rooms"])} 个房间。'
    )
    for agent in plan["agents"]:
        print(f'  AI {encode(agent["name"])}  ID {agent["id"]}')
    for item in plan["rooms"]:
        print(f'房间 {encode(item["name"])}  ID {item["id"]}')
        for seat in item["seats"]:
            action = "归还原主" if seat["action"] == "return" else "移除"
            print(f'  {action} {seat["kind"]} {seat["role"]} {encode(seat["name"])}  ID {seat["id"]}')
        for message in item["blockers"]:
            print("  需交接  " + message)
        for successor in item["successors"]:
            print(f'  可接任房主 {encode(successor["name"])}  账号 ID {successor["id"]}')
    for message in plan["blockers"]:
        print(message)
    print("删除不可恢复。将移除账号、名下 AI、成员关系和自有席位，撤销登录、重置码、配对和设备授权。")
    print("保留其他玩家、共享房间、战役存档、原权限内的历史发言、管理审计和设备本地文件。")


def _local_removal(db, actor, name, args):
    # Do not hold a transaction or the single writer while asking for input.
    with db.transaction() as con:
        found = con.execute("SELECT id FROM users WHERE name=?", (name,)).fetchone()
        if not found:
            raise LookupError("账户不存在")
        user_id = found["id"]
        plan = _deletion_preview(con, actor, _user(con, user_id))
    _show_impact(plan)
    if args.command == "delete":
        if args.preview:
            return
        if plan["blockers"] or any(r["blockers"] for r in plan["rooms"]):
            raise ValueError("当前不能删除，请先处理上述事项。交接房主可用 transfer-room 子命令。")
        expected = plan["user"]["name"]
        prompt = "输入目标账号全名确认永久删除，直接回车取消。\n> "
        operation = _delete_user
        data = {"impact": plan["impact"], "confirmName": expected}
    else:
        target = next((r for r in plan["rooms"] if r["id"] == args.room_id), None)
        successor = next((s for s in target["successors"] if s["id"] == args.successor_id), None) if target else None
        if not successor:
            raise ValueError("房间或接任人不在可交接名单内")
        expected = successor["name"]
        print(f'仅将房间 {encode(target["name"])} 交给 {encode(expected)}，不会删除账号。')
        prompt = "输入接任人账号全名确认交接，直接回车取消。\n> "
        operation = _transfer_room
        data = {"impact": plan["impact"], "roomId": args.room_id, "successorId": successor["id"]}
    if not sys.stdin.isatty():
        raise ValueError("请在服务器本机交互式终端确认。只查看影响可使用 delete 名称 --preview。")
    try:
        typed = input(prompt)
    except (EOFError, KeyboardInterrupt):
        typed = ""
    if not typed:
        print("已取消，未作更改。")
        return
    if typed != expected:
        raise ValueError("输入的账号名不匹配，未作更改。")
    with db.transaction(True) as con:
        result, _ = operation(con, actor, user_id, data)
    if result.get("transferred"):
        print("房主已交接。请重新查看删除范围。")
        return
    counts = result["counts"]
    print(
        f'已删除账号 {encode(expected)}、{counts["agents"]} 个大厅 AI 和 '
        f'{counts.get("characterCards", 0)} 张个人角色卡，'
        f'从 {counts["rooms"]} 个房间移除 {counts["memberships"]} 条成员关系、'
        f'{counts["seats"]} 个席位，归还 {counts["returned"]} 个代管席位。'
    )


def main(argv=None):
    parser = argparse.ArgumentParser(description="管理 BYOH 站点账户")
    parser.add_argument(
        "--db", default=str(DEFAULT_DB), help="服务端 SQLite 数据库路径"
    )
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("create", help="在没有管理员时创建首个站点管理员").add_argument(
        "name"
    )
    commands.add_parser("grant", help="晋升现有可用账户为站点管理员").add_argument(
        "name"
    )
    commands.add_parser("reset", help="通过本机终端重置现有账户口令").add_argument(
        "name"
    )
    remove = commands.add_parser("delete", help="预览删除范围，确认后永久删除账号及其名下 AI")
    remove.add_argument("name", help="目标账号名")
    remove.add_argument("--preview", action="store_true", help="仅预览，不执行删除")
    transfer = commands.add_parser("transfer-room", help="把房主交给房内已有的真人主持")
    transfer.add_argument("name", help="现任房主账号名")
    transfer.add_argument("room_id", help="预览中的房间 ID")
    transfer.add_argument("successor_id", help="预览中的接任人账号 ID")
    args = parser.parse_args(argv)
    try:
        name = account_name(args.name)
        actor = {"name": "本机操作员 · " + getpass.getuser()}
        if args.command in ("delete", "transfer-room"):
            if not Path(args.db).is_file():
                raise ValueError("数据库不存在，请用 --db 指定服务端的数据库文件")
            with closing(Database(args.db, existing_only=True)) as db:
                return _local_removal(db, actor, name, args)
        credentials = None if args.command == "grant" else _interactive_password()
        db = Database(args.db)
        with db.transaction(True) as con:
            if args.command == "create":
                _local_create(con, actor, name, credentials)
            else:
                user = con.execute(
                    "SELECT id FROM users WHERE name=?", (name,)
                ).fetchone()
                if user is None:
                    raise LookupError("账户不存在")
                row = _user(con, user["id"])
                if args.command == "grant":
                    if row["disabled"] or row["reset_required"]:
                        raise ValueError("晋升前须启用账户并完成口令重置")
                    _update_user(con, actor, row, {"siteRole": "admin"})
                else:
                    con.execute(
                        "UPDATE users SET salt=?,password=?,reset_required=0 WHERE id=?",
                        (*credentials, row["id"]),
                    )
                    con.execute(
                        "DELETE FROM password_resets WHERE user_id=?", (row["id"],)
                    )
                    _revoke_access(con, row["id"])
                    audit(con, actor, "user.password_changed", "user", row["id"])
    except (ValueError, PermissionError, LookupError, sqlite3.Error, OSError) as exc:
        parser.exit(1, f"{exc}\n")
    print("已完成。")


if __name__ == "__main__":
    main()
