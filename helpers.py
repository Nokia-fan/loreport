"""Scoped delegation to a human's assistant. Never creates a seat."""

import json
import re
import secrets
import time

import admin
import agent_accounts
import campaign_library
import game
import media
import room as rooms
import scenes
import scheduler
from storage import active_user, combat_state, digest, encode, load_room, uid

READS = {
    "table": "房间设置与席位名单",
    "ic": "场内发言",
    "ooc": "场外发言",
    "dm": "私聊与可见旁听记录",
    "images": "已选频道的聊天图片",
    "system": "系统记录（含骰点和角色卡变动）",
    "ownCard": "本席角色卡",
    "cards": "其他可见角色卡",
    "records": "角色卡申请与变动台账",
    "rolls": "骰点与骰式宏",
    "combat": "战斗与先攻",
    "scenes": "地图数据与线索板",
    "modules": "模组正文",
    "drafts": "待审发言",
    "audio": "音频状态",
}
HUMAN_READS = {**READS, "library": "本团资料库查阅"}
ENCOUNTER_READS = {"cards", "combat", "scenes"}
ENCOUNTER_ACTIONS = {"encounter", "encounterAct"}
ACTIONS = {
    "encounter": "提交战棋草案",
    "encounterAct": "执行已确认的 NPC 动作",
    "ic": "代发场内消息",
    "ooc": "代发场外消息",
    "dm": "代发已有私聊",
    "roll": "掷骰并查看本次结果",
    "endTurn": "结束自己的行动或响应",
}


def _actor(con, state, owner):
    admin.require_room_open(con, state["id"])
    actor = agent_accounts._member(con, state, owner)
    rooms.allow(
        not state.get("archived") and actor and rooms.human(actor) and actor["owner"] == owner,
        "房间已封存或本人已离席",
    )
    return actor


def _sources(con, state, actor):
    sources = {actor["id"]: actor}
    for account in con.execute(
        "SELECT * FROM agent_accounts WHERE owner=? AND active_room=?",
        (actor["owner"], state["id"]),
    ):
        seat = agent_accounts._bound_seat(con, state, account)
        if (
            seat
            and seat.get("agentId") == account["id"]
            and agent_accounts._valid_assignment(con, account, state, seat)
        ):
            sources[seat["id"]] = seat
    return sources


def _summary(seat):
    return {key: seat[key] for key in ("id", "name", "kind", "role")}


def _host(state, actor):
    return (
        state.get("kind", "campaign") == "campaign"
        and not state.get("archived")
        and not state.get("settings", {}).get("frozen")
        and rooms.human(actor)
        and all(rooms.can(actor, key) for key in ("map", "combat", "cards"))
    )


def designers(con, state, actor, cards=()):
    """Select a specific paired helper covering all requested character cards."""
    if not _host(state, actor):
        return []
    required = set(ENCOUNTER_READS)
    if any(state["game"]["cards"][cid].get("seat") == actor["id"] for cid in cards):
        required.add("ownCard")
    return [
        {"id": row["id"], "name": row["name"]}
        for row in con.execute(
            """SELECT id,name,actions,reads FROM helper_grants
               WHERE owner=? AND room=? AND seat=? AND token_hash IS NOT NULL AND expires>? ORDER BY rowid""",
            (actor["owner"], state["id"], actor["id"], time.time()),
        )
        if "encounter" in json.loads(row["actions"])
        and required.issubset(json.loads(row["reads"]).get(actor["id"], ()))
    ]


def available(con, state, actor, cards=()):
    return bool(designers(con, state, actor, cards))


def list_grants(con, owner):
    choices = []
    for row in con.execute(
        """SELECT r.id FROM rooms r JOIN members m ON m.room=r.id
           WHERE m.user=? AND NOT r.archived AND NOT EXISTS
           (SELECT 1 FROM site_archives a WHERE a.room=r.id) ORDER BY r.updated DESC""",
        (owner,),
    ):
        state = load_room(con, row["id"])
        actor = _actor(con, state, owner)
        choices.append(
            {
                "id": state["id"],
                "name": state["name"],
                "library": state.get("kind", "campaign") == "campaign" and rooms.can(actor, "modules"),
                "encounter": _host(state, actor),
                "sources": [_summary(s) for s in _sources(con, state, actor).values()],
            }
        )
    grants = [
        {
            "id": row["id"],
            "name": row["name"],
            "room": row["room"],
            "roomName": row["room_name"],
            "reads": json.loads(row["reads"]),
            "actions": json.loads(row["actions"]),
            "paired": bool(row["token_hash"] and row["expires"] > time.time()),
            "expiresAt": row["expires"] * 1000,
        }
        for row in con.execute(
            """SELECT h.*,r.name AS room_name FROM helper_grants h
               JOIN rooms r ON r.id=h.room WHERE h.owner=? ORDER BY h.rowid DESC""",
            (owner,),
        )
    ]
    return {"rooms": choices, "helpers": grants, "readOptions": HUMAN_READS, "actionOptions": ACTIONS}


def _choices(raw, options):
    if not isinstance(raw, list) or any(not isinstance(v, str) or v not in options for v in raw):
        raise ValueError("辅助权限无效")
    return list(dict.fromkeys(raw))


def manage(con, owner, data, hid=None, command="create"):
    if hid:
        grant = con.execute("SELECT * FROM helper_grants WHERE id=? AND owner=?", (hid, owner)).fetchone()
        if not grant:
            raise LookupError("找不到这项授权")
        if command == "revoke":
            con.execute("DELETE FROM helper_grants WHERE id=?", (hid,))
            return {"revoked": True}
        rid = grant["room"]
    else:
        rid = rooms.string(data.get("room"), "房间", 64)
    state = load_room(con, rid)
    actor = _actor(con, state, owner)
    if hid:
        rooms.allow(actor["id"] == grant["seat"], "本人席位已变更")
    if command in ("create", "update"):
        if set(data) != {"name", "room", "reads", "actions"} or data["room"] != rid:
            raise ValueError("请指定房间、名称和权限，已有授权不能换房")
        name = rooms.string(data["name"], "辅助 Agent 名称", 80)
        sources = _sources(con, state, actor)
        raw = data["reads"]
        if not isinstance(raw, dict) or not raw.keys() <= sources.keys():
            raise PermissionError("只能选择本人或当前派入的自有 AI")
        reads = {
            sid: _choices(scopes, HUMAN_READS if sid == actor["id"] else READS)
            for sid, scopes in raw.items()
        }
        if any(
            "images" in scopes and not {"ic", "ooc", "dm"}.intersection(scopes) for scopes in reads.values()
        ):
            raise ValueError("读取图片还需选择同一来源的发言或私聊频道")
        actions = _choices(data["actions"], ACTIONS)
        own = reads.get(actor["id"], [])
        if "library" in own:
            campaign_library._authorize(con, state, actor)
        if ENCOUNTER_ACTIONS.intersection(actions):
            rooms.allow(
                _host(state, actor) and ENCOUNTER_READS.issubset(own),
                "主持需有地图、战斗和角色卡权限，并授权助手读取本人来源的这三项",
            )
        if not any(reads.values()) and not actions:
            raise ValueError("请至少选择一项权限")
        if hid:
            con.execute(
                "UPDATE helper_grants SET name=?,reads=?,actions=? WHERE id=?",
                (name, encode(reads), encode(actions), hid),
            )
            return {"id": hid}
        hid = uid()
        con.execute(
            """INSERT INTO helper_grants(id,owner,room,seat,name,reads,actions,expires)
                       VALUES(?,?,?,?,?,?,?,0)""",
            (hid, owner, rid, actor["id"], name, encode(reads), encode(actions)),
        )
    code = secrets.token_urlsafe(24)
    expires = int(time.time()) + 600
    con.execute(
        "UPDATE helper_grants SET code_hash=?,token_hash=NULL,expires=? WHERE id=?",
        (digest(code), expires, hid),
    )
    return {"id": hid, "code": code, "expiresAt": expires * 1000}


def _resolve(con, grant):
    if not grant or not active_user(con, grant["owner"]):
        raise agent_accounts.InvalidCredential()
    state = load_room(con, grant["room"])
    actor = _actor(con, state, grant["owner"])
    rooms.allow(actor["id"] == grant["seat"], "授权席位已失效")
    return grant, state, actor


def redeem(con, data):
    code = rooms.string(data.get("code"), "配对码", 128)
    grant = con.execute(
        "SELECT * FROM helper_grants WHERE code_hash=? AND expires>?", (digest(code), time.time())
    ).fetchone()
    _resolve(con, grant)
    token = secrets.token_urlsafe(32)
    expires = int(time.time()) + 30 * 86400
    con.execute(
        "UPDATE helper_grants SET code_hash=NULL,token_hash=?,expires=? WHERE id=?",
        (digest(token), expires, grant["id"]),
    )
    return {"token": token, "expiresAt": expires * 1000}


def authenticate(con, token):
    grant = con.execute(
        "SELECT * FROM helper_grants WHERE token_hash=? AND expires>?", (digest(token), time.time())
    ).fetchone()
    return _resolve(con, grant)


def _common(source, owner, field=None):
    """Intersect two redacted projections. Never match objects by list position."""
    if source == owner:
        return source
    if isinstance(source, dict) and isinstance(owner, dict):
        if source.get("id") != owner.get("id"):
            return {}
        return {
            key: _common(value, owner[key], key)
            for key, value in source.items()
            if key in owner and (value == owner[key] or isinstance(value, (dict, list)))
        }
    if isinstance(source, list) and isinstance(owner, list):
        if field == "statuses":
            names = {s["name"] for s in owner}
            return [{"name": name} for name in dict.fromkeys(s["name"] for s in source) if name in names]
        by_id = {item["id"]: item for item in owner if isinstance(item, dict) and "id" in item}
        return [
            _common(item, by_id[item["id"]])
            for item in source
            if isinstance(item, dict) and item.get("id") in by_id
        ]
    return None


def _shared_game(state, seat, owner_game):
    source = game.project(state, seat)
    # Match the AI room projection without stripping player-authored archive fields.
    for card in source["cards"]:
        card.pop("avatar", None)
        card.pop("avatarId", None)
    shared = _common(source, owner_game)
    source_cards = {c["id"]: c for c in source["cards"]}
    owner_cards = {c["id"]: c for c in owner_game["cards"]}
    for card in shared["cards"]:
        a, b = source_cards[card["id"]], owner_cards[card["id"]]
        if ("core" in a) != ("core" in b):
            # Only the less privileged view contains the already redacted HP summary.
            public = b if "core" in a else a
            card.update({k: public[k] for k in ("hp", "hpMax", "condition") if k in public})
    return shared


def _shared_scenes(state, seat, owner_scenes):
    projected = scenes.project(state, seat)
    # Relative distances depend on a different origin for each seat. Only
    # expose absolute coordinates of tokens that both seats can actually see.
    for scene in projected["items"]:
        scene.pop("origin", None)
        scene.pop("relative", None)
    shared = _common(projected, owner_scenes)
    # Grid rows have fixed coordinates. Intersect by cell, not by token order.
    owners = {s["id"]: s for s in owner_scenes["items"]}
    sources = {s["id"]: s for s in projected["items"]}
    for scene in shared["items"]:
        if "tactical" not in scene:
            continue
        left = sources[scene["id"]]["tactical"]["rows"]
        right = owners[scene["id"]]["tactical"]["rows"]
        rows = ["".join(x if x == y else "?" for x, y in zip(a, b)) for a, b in zip(left, right)]
        board = scene["tactical"]
        board["rows"] = rows
        symbols = set("".join(rows))
        board["legend"] = {k: v for k, v in board["legend"].items() if k in symbols}
    return shared


def _game_view(projected, sid, scopes):
    keys = []
    if "combat" in scopes:
        keys.extend(("mode", "round", "current", "ended", "initiative", "collecting", "reaction", "proxy"))
    if "records" in scopes:
        keys.extend(("requests", "ledger"))
    if "rolls" in scopes:
        keys.extend(("rolls", "macros"))
    view = {key: projected[key] for key in keys if key in projected}
    if scopes & {"cards", "ownCard"}:
        view["cards"] = [
            c for c in projected["cards"] if ("ownCard" if c["seat"] == sid else "cards") in scopes
        ]
    return view


def _encounter_view(source, cards, sid, actions):
    result = {}
    if "encounter" in actions:
        visible = {card["id"] for card in cards}
        result["requests"] = [
            {key: item[key] for key in ("id", "host", "owner", "brief", "cards", "scene") if key in item}
            for item in source.get("requests", [])
            if item.get("host") == "helper" and item.get("owner") == sid
            and visible.issuperset(item["cards"])
        ]
    active = source.get("active")
    if "encounterAct" in actions and active:
        result["active"] = {key: active[key] for key in ("id", "scene", "turn", "current","waiting","effects","zones") if key in active}
        result["active"]["actors"] = [
            {key: unit[key] for key in ("token", "actions", "used", "canAct", "localCore") if key in unit}
            for unit in active["actors"]
            if unit.get("canAct") and unit["token"] == active["current"]
        ]
    return result


def read(con, grant, state, actor):
    sources = _sources(con, state, actor)
    reads = json.loads(grant["reads"])
    actions = json.loads(grant["actions"])
    if not _host(state, actor) or not ENCOUNTER_READS.issubset(reads.get(actor["id"], ())):
        actions = [action for action in actions if action not in ENCOUNTER_ACTIONS]
    views = []
    channels = []
    owner_game = owner_scenes = None
    for sid, selected in reads.items():
        if not selected or sid not in sources:
            continue
        seat = sources[sid]
        scopes = set(selected)
        if "library" in scopes and (seat is not actor or not rooms.can(actor, "modules")
                                    or state["settings"].get("frozen")):
            scopes.remove("library")
        view = {"source": _summary(seat), "scopes": [s for s in selected if s in scopes]}
        views.append(view)
        if "table" in scopes:
            view["settings"] = state["settings"]
            view["seats"] = [_summary(s) for s in state["seats"].values()]
            view["ruleset"] = rooms.room_ruleset(state)
        if scopes & {"ic", "ooc", "dm", "system"}:
            view["events"] = []
            channels.append((seat, scopes, view["events"]))
        if "dm" in scopes:
            view["threads"] = [
                {k: v for k, v in t.items() if k != "_departures"}
                for t in state["threads"].values()
                if all(rooms.channel_access(state, s, "dm/" + t["id"]) for s in (actor, seat))
            ]
        if scopes & {"combat", "cards", "ownCard", "rolls", "records"}:
            if owner_game is None:
                owner_game = game.project(state, actor)
            projected = owner_game if seat is actor else _shared_game(state, seat, owner_game)
            view["game"] = _game_view(projected, sid, scopes)
        if "scenes" in scopes:
            if owner_scenes is None:
                owner_scenes = scenes.project(state, actor)
            view["scenes"] = owner_scenes if seat is actor else _shared_scenes(state, seat, owner_scenes)
        if seat is actor and ENCOUNTER_ACTIONS.intersection(actions):
            import encounters

            view["ruleset"] = rooms.room_ruleset(state)
            source = encounters.project(state, actor, owner_scenes)
            plans = state.get("game", {}).get("encounters", {})
            if "active" in source:
                allowed_cards = {c["id"] for c in view["game"]["cards"]}
                bindings = plans["active"]["bindings"]
                source["active"]["actors"] = [
                    unit for unit in source["active"]["actors"]
                    if bindings[unit["token"]]["card"] in allowed_cards
                ]
            assigned = plans.get("requests", {})
            source["requests"] = [r for r in source.get("requests", [])
                                  if assigned.get(r["id"], {}).get("_helper") == grant["id"]]
            view["game"]["encounters"] = _encounter_view(source, view["game"]["cards"], sid, actions)
        if "modules" in scopes and all(rooms.can(s, "modules") for s in (actor, seat)):
            view["modules"] = list(state["modules"].values())
        if "drafts" in scopes and seat is actor:
            view["drafts"] = scheduler.project(state, actor)
        if "audio" in scopes:
            view["audio"] = state["audio"]
    if channels:
        for row in con.event_rows(state["id"]):
            event = rooms.event_from_row(row)
            if not rooms.visible(state, actor, event):
                continue
            channel = event["channel"].split("/", 1)[0]
            for seat, scopes, events in channels:
                if channel in scopes and rooms.visible(state, seat, event):
                    message = rooms.public_event(event)
                    if seat is not actor:
                        message.pop("avatar", None)
                    if "images" not in scopes:
                        message.pop("attachments", None)
                    elif message.get("attachments"):
                        message["attachments"] = [
                            {k: v for k, v in item.items() if k not in ("url", "thumbUrl")}
                            for item in message["attachments"]
                        ]
                    events.append(message)
    return {
        "name": grant["name"],
        "room": state["id"],
        "actions": actions,
        "views": views,
    }


def image(con, grant, state, actor, aid):
    row = con.execute(
        """SELECT e.id,e.body FROM room_attachments a JOIN events e
           ON e.id=a.event_id AND e.room=a.room WHERE a.room=? AND a.id=?""",
        (state["id"], aid),
    ).fetchone()
    if not row:
        raise LookupError()
    event = rooms.event_from_row(row)
    channel = event["channel"].split("/", 1)[0]
    sources = _sources(con, state, actor)
    rooms.allow(
        any(
            sid in sources
            and "images" in scopes
            and channel in scopes
            and rooms.visible(state, sources[sid], event)
            for sid, scopes in json.loads(grant["reads"]).items()
        )
    )
    # Recheck the owner's current visibility and hidden flag in the same transaction.
    return media.read_attachment(con, state, actor, aid)


def act(app, con, grant, state, actor, body):
    """Validate the complete wire shape before entering the human action path."""
    actions = json.loads(grant["actions"])
    rooms.allow(set(body) == {"id", "op", "data"})
    cid = rooms.string(body["id"], "操作 ID", 200)
    op, data = body["op"], body["data"]
    if not isinstance(data, dict):
        raise ValueError("操作参数须为对象")
    scopes = set(json.loads(grant["reads"]).get(actor["id"], []))
    if op == "library.query":
        rooms.allow("library" in scopes and not state["settings"].get("frozen"))
        campaign_library._authorize(con, state, actor)
        return campaign_library.query(con, state, data)
    if op in ("game.encounter_prepare", "game.encounter_act"):
        prepare = op == "game.encounter_prepare"
        rooms.allow(
            ("encounter" if prepare else "encounterAct") in actions
            and _host(state, actor)
            and ENCOUNTER_READS.issubset(scopes)
        )
        if prepare:
            rooms.allow(
                data.keys() <= {"version", "name", "request", "map", "scene", "units", "notes"}
                and isinstance(data.get("request"), str) and data["request"].strip()
            )
            # The game checks the live request and the selected card set on first submission.
            rid = data["request"].strip()
            current = state.get("game", {}).get("encounters", {}).get("requests", {}).get(rid)
            if current:
                rooms.allow(current.get("_helper") == grant["id"])
            if "ownCard" not in scopes and isinstance(data.get("units"), list):
                for unit in data["units"]:
                    if isinstance(unit, dict) and isinstance(unit.get("card"), str):
                        card = state.get("game", {}).get("cards", {}).get(unit["card"].strip(), {})
                        rooms.allow(card.get("seat") != actor["id"])
        else:
            rooms.allow(
                set(data) - {"target", "to"} == {"id", "scene", "actor", "action", "turn"}
                and bool({"to", "target"} & set(data)) and isinstance(data["actor"], str)
            )
            if "ownCard" not in scopes:
                game_state = state.get("game", {})
                bindings = game_state.get("encounters", {}).get("active", {}).get("bindings", {})
                ref = bindings.get(data["actor"].strip(), {})
                rooms.allow(game_state.get("cards", {}).get(ref.get("card"), {}).get("seat") != actor["id"])
    elif op == "chat.send":
        rooms.allow(data.keys() <= {"channel", "text", "mentions"})
        ch = data.get("channel")
        rooms.allow(isinstance(ch, str) and re.fullmatch(r"ic|ooc|dm/[0-9a-f]{24}", ch))
        rooms.allow(ch.split("/", 1)[0] in actions)
        if ch.startswith("dm/"):
            rooms.allow(actor["id"] in state["threads"].get(ch[3:], {}).get("members", []))
        if ch == "ic":
            if actor["owner"] == state["owner"]:
                import encounters

                rooms.allow(
                    not any(encounters.is_cleanup_message(s, data.get("text")) for s in state["seats"].values()),
                    "请房主本人发送模板清理指令",
                )
            proxy = combat_state(state).get("proxySpeaker")
            rooms.allow(not proxy or proxy["seat"] != actor["id"], "代演 NPC 期间不能代发场内消息")
    elif op == "game.roll":
        rooms.allow(
            "roll" in actions
            and data.keys()
            <= {
                "expression",
                "system",
                "modifier",
                "target",
                "bonus",
                "advantage",
                "visibility",
            }
        )
        expr = data.get("expression")
        rooms.allow(
            isinstance(expr, str)
            and re.fullmatch(r"[0-9dD+\s-]{1,120}", expr)
            and "d" in expr.lower()
            and expr not in state.get("game", {}).get("macros", {})
            and data.get("visibility", "public") in ("public", "self_gm"),
            "请使用明确骰式，不能调用宏",
        )
    elif op == "game.end_turn":
        rooms.allow("endTurn" in actions and not data)
        g = state.get("game", {})
        unit = next((u for u in g.get("initiative", []) if u["id"] == g.get("current")), {})
        rooms.allow(
            actor["id"] == (g.get("reaction") or {}).get("seat")
            or actor["id"] in (unit.get("seat"), unit.get("controller"))
        )
    else:
        raise PermissionError("辅助 Agent 无权执行该操作")
    # Isolate retries from both human clients and other grants.
    key = "helper-" + digest(encode([grant["id"], cid]))
    result = app.action(con, state, actor, {"op": op, "data": data, "id": key})
    if op in ("game.encounter_prepare", "game.encounter_act"):
        return {k: result[k] for k in ("id", "revision", "status", "accepted") if k in result}
    return result if op == "game.roll" else {"accepted": True}
