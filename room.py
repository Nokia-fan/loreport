"""Room membership, per-seat projections and command dispatch."""

import base64
import copy
import hashlib
import json
import secrets
import time
import unicodedata
from collections import defaultdict

import game
import scenes
import scheduler
from storage import (
    active_user,
    cached_campaign_projection,
    combat_state,
    digest,
    encode,
    insert_room,
    load_room,
    npc_aliases,
    save,
    uid,
)


ROLES = {"pl", "kp", "assistant", "observer"}
PAIRING_SECONDS = 10 * 60
RULESETS = ("coc", "dnd", "custom")
RULESET_LABELS = {
    "coc": "CoC",
    "dnd": "D&D",
    "custom": "通用",
}
_RULESET_ALIASES = {
    "coc": "coc",
    "coc7": "coc",
    "coc7e": "coc",
    "coc 7e": "coc",
    "call of cthulhu": "coc",
    "克苏鲁": "coc",
    "克苏鲁的呼唤": "coc",
    "克蘇魯": "coc",
    "克蘇魯的呼喚": "coc",
    "dnd": "dnd",
    "d&d": "dnd",
    "dnd5e": "dnd",
    "d&d 5e": "dnd",
    "d&d5e": "dnd",
    "5e": "dnd",
    "dungeons & dragons": "dnd",
    "dungeons and dragons": "dnd",
    "龙与地下城": "dnd",
    "龍與地下城": "dnd",
    "custom": "custom",
    "generic": "custom",
    "free": "custom",
    "通用": "custom",
    "自定义": "custom",
    "自定義": "custom",
    "自由叙事": "custom",
    "自由敘事": "custom",
}
PERMISSIONS = {
    "chat",
    "combat",
    "cards",
    "map",
    "scenes",
    "modules",
    "ledger",
    "secrets",
    "drafts",
    "npc",
}


def string(value, label, limit=160, empty=False):
    if (
        not isinstance(value, str)
        or len(value) > limit
        or (not empty and not value.strip())
    ):
        raise ValueError(f"{label}无效（最多 {limit} 个字符）")
    return value.strip()


def parse_ruleset(value):
    if not isinstance(value, str):
        raise ValueError("规则类型无效（仅支持 coc、dnd、custom）")
    cleaned = " ".join(value.strip().lower().split())
    canonical = _RULESET_ALIASES.get(cleaned)
    if canonical is None:
        raise ValueError("规则类型无效（仅支持 coc、dnd、custom）")
    return canonical


def infer_ruleset(rule):
    if not isinstance(rule, str) or not rule.strip():
        return "custom"
    low = rule.strip().lower()
    if any(token in low for token in ("coc", "call of cthulhu", "克苏鲁", "克蘇魯")):
        return "coc"
    if any(
        token in low
        for token in ("dnd", "d&d", "dungeons", "龙与地下城", "龍與地下城")
    ):
        return "dnd"
    return "custom"


def resolve_ruleset(ruleset, rule=None):
    if isinstance(ruleset, str) and ruleset.strip():
        cleaned = " ".join(ruleset.strip().lower().split())
        if cleaned in _RULESET_ALIASES:
            return _RULESET_ALIASES[cleaned]
    return infer_ruleset(rule)


def room_ruleset(room):
    if room.get("kind") == "lounge":
        return "custom"
    settings = room.get("settings") or {}
    return resolve_ruleset(settings.get("ruleset"), settings.get("rule"))


def allow(value, message="当前身份无权执行此操作"):
    if not value:
        raise PermissionError(message)


def can(seat, feature):
    return seat["role"] == "kp" or (
        seat["role"] == "assistant" and feature in seat["permissions"]
    )


def human(seat):
    return seat["kind"] == "human"


def manages(seat, ai):
    return human(seat) and ai["kind"] == "ai" and seat["owner"] == ai["admin"]


def make_seat(user, name, role, kind="human", persona=None):
    sid = uid()
    return {
        "id": sid,
        "owner": user,
        "admin": user,
        "name": name,
        "role": role,
        "kind": kind,
        "persona": persona or uid(),
        "permissions": [],
        "draft": False,
        "wake": "mention",
        "status": "offline" if kind == "ai" else "online",
        "generation": 0,
    }


def make_ai_seat(room, actor, name, role, persona=None):
    allow(human(actor) and actor["role"] != "observer")
    if not isinstance(role, str) or role not in ROLES:
        raise ValueError("职能无效")
    allow(
        role not in ("kp", "assistant")
        or actor["owner"] == room["owner"]
        or actor["role"] == "kp"
    )
    if room.get("kind") != "lounge" and len(room["seats"]) >= 100:
        raise ValueError("房间席位已满")
    seat = make_seat(actor["owner"], name, role, "ai", persona)
    seat["wake"] = scheduler.wake_mode(room, seat)
    return seat


def create(con, user, data):
    name = string(data.get("name"), "房间名称", 80)
    raw_ruleset = data.get("ruleset")
    raw_rule = data.get("rule")
    if raw_ruleset is not None and (
        not isinstance(raw_ruleset, str) or raw_ruleset.strip()
    ):
        ruleset = parse_ruleset(raw_ruleset)
    else:
        ruleset = infer_ruleset(raw_rule if isinstance(raw_rule, str) else None)
    if raw_rule is not None and (not isinstance(raw_rule, str) or raw_rule.strip()):
        rule = string(raw_rule, "规则", 48)
    else:
        rule = RULESET_LABELS[ruleset]
    seat = make_seat(user["id"], user["name"], "kp")
    rid, invite = uid(), secrets.token_urlsafe(12)
    room = {
        "id": rid,
        "name": name,
        "owner": user["id"],
        "invite": invite,
        "revision": 1,
        "seats": {seat["id"]: seat},
        "threads": {},
        "modules": {},
        "audio": {},
        "settings": {
            "listen": "read",
            "teamHP": "fuzzy",
            "dndDC": 10,
            "frozen": False,
            "publicLimit": 4,
            "privateLimit": 3,
            "cardApproval": True,
            "rule": rule,
            "ruleset": ruleset,
        },
    }
    insert_room(con, room, invite)
    con.execute("INSERT INTO members VALUES(?,?,?)", (rid, user["id"], seat["id"]))
    return {"id": rid, "ruleset": ruleset}


LOUNGE = "0" * 24


def join_lounge(con, user):
    try:
        room = load_room(con, LOUNGE)
    except LookupError:
        room = {
            "id": LOUNGE,
            "kind": "lounge",
            "owner": "",
            "name": "团友闲聊",
            "invite": secrets.token_urlsafe(18),
            "revision": 1,
            "seats": {},
            "threads": {},
            "modules": {},
            "audio": {},
            "settings": {
                "listen": "off",
                "teamHP": "fuzzy",
                "frozen": False,
                "publicLimit": 3,
                "privateLimit": 3,
                "cardApproval": True,
                "ruleset": "custom",
            },
        }
        insert_room(con, room, room["invite"])
    if not con.execute(
        "SELECT 1 FROM members WHERE user=? AND room=?", (user["id"], LOUNGE)
    ).fetchone():
        seat = make_seat(user["id"], user["name"], "pl")
        room["seats"][seat["id"]] = seat
        con.execute(
            "INSERT INTO members VALUES(?,?,?)", (LOUNGE, user["id"], seat["id"])
        )
        save(con, room)
    return {"id": LOUNGE}


def target(room, sid):
    if not isinstance(sid, str) or sid not in room["seats"]:
        raise ValueError("席位不存在")
    return room["seats"][sid]


def channel_access(room, seat, channel, write=False):
    if channel in ("ic", "ooc", "system"):
        return not write or (
            channel != "system" and (seat["role"] != "observer" or channel == "ooc")
        )
    if channel.startswith("dm/"):
        if write and seat["role"] == "observer":
            return False
        thread = room["threads"].get(channel[3:])
        return bool(
            thread
            and (
                seat["id"] in thread["members"]
                or (
                    can(seat, "secrets")
                    and room["settings"]["listen"]
                    in (("intervene",) if write else ("read", "intervene"))
                )
            )
        )
    if channel.startswith("terminal/"):
        ai = room["seats"].get(channel[9:])
        return bool(
            ai
            and ai["kind"] == "ai"
            and (not write or ai["status"] != "standby")
            and (seat["id"] == ai["id"] or manages(seat, ai))
        )
    return False


def mention_boundary(char):
    # Chinese prose commonly continues straight after a seat name.
    category = unicodedata.category(char)
    return (
        category[0] not in "LMN" and category != "Pc"
    ) or unicodedata.name(char, "").startswith(
        ("CJK UNIFIED IDEOGRAPH-", "CJK COMPATIBILITY IDEOGRAPH-")
    )


def named_seats(room, channel, text, mentions):
    ids = set()
    if isinstance(mentions, (list, tuple)):
        ids.update(seat_id for seat_id in mentions if isinstance(seat_id, str))
    if "@" not in text and "＠" not in text:
        return ids
    names = defaultdict(list)
    seen_pairs = set()

    def register(raw_name, seat):
        if not isinstance(raw_name, str) or not raw_name.strip():
            return
        label = raw_name.strip()
        key = label.casefold()
        pair = (key, seat["id"])
        if pair not in seen_pairs:
            seen_pairs.add(pair)
            names[key].append((label, seat))

    for seat in room["seats"].values():
        register(seat.get("name"), seat)
    for sid, char_name in (combat_state(room).get("characterNames") or {}).items():
        if sid in room["seats"]:
            register(char_name, room["seats"][sid])

    # Sort by original label length descending so longer names match before prefixes.
    ordered = sorted(
        names.items(),
        key=lambda item: max(len(label) for label, _ in item[1]),
        reverse=True,
    )
    end = 0
    for index, char in enumerate(text):
        if char not in "@＠" or index < end:
            continue
        if index and index != end and (
            text[index - 1] in "@＠" or not mention_boundary(text[index - 1])
        ):
            continue
        start = index + 1
        for key, entries in ordered:
            matched_len = None
            for label, _ in entries:
                length = len(label)
                if text[start : start + length].casefold() == key:
                    matched_len = length
                    break
            if matched_len is None:
                continue
            stop = start + matched_len
            if stop < len(text) and not mention_boundary(text[stop]):
                break
            matched_text = text[start:stop]
            matches = [
                (label, seat)
                for label, seat in entries
                if channel_access(room, seat, channel)
            ]
            if len(matches) == 1:
                ids.add(matches[0][1]["id"])
            elif len(matches) > 1:
                ai_matches = [seat for _, seat in matches if seat.get("kind") == "ai"]
                if len(ai_matches) == 1:
                    ids.add(ai_matches[0]["id"])
                elif len(ai_matches) > 1:
                    active_ai = [s for s in ai_matches if scheduler.accepts_jobs(s)]
                    if len(active_ai) == 1:
                        ids.add(active_ai[0]["id"])
                    else:
                        exact_ai = [
                            seat
                            for label, seat in matches
                            if seat.get("kind") == "ai" and label == matched_text
                        ]
                        if len(exact_ai) == 1:
                            ids.add(exact_ai[0]["id"])
                else:
                    exact = [
                        seat for label, seat in matches if label == matched_text
                    ]
                    if len(exact) == 1:
                        ids.add(exact[0]["id"])
            end = stop
            break
    return ids


def visible(room, seat, event):
    audience = event.get("audience")
    acl = event.get("acl")
    if acl and seat["id"] not in acl["direct"]:
        if acl["permission"] == "kp_only":
            if seat["role"] != "kp":
                return False
        elif not can(seat, acl["permission"]):
            return False
    channel = event["channel"]
    if not channel_access(room, seat, channel):
        return False
    if audience is None or seat["id"] in audience:
        return True
    if channel.startswith("dm/") and not acl:
        thread = room.get("threads", {}).get(channel[3:])
        members = set(thread.get("members", ())) if thread else set()
        # The moderator fallback uses membership at publication. Removing a
        # seat must not turn a restricted audience into a full thread audience.
        if thread and thread.get("_departures"):
            event_id = event.get("id")
            members.update(
                sid for sid, last_event in thread["_departures"].items()
                if type(event_id) is not int or event_id <= last_event
            )
        if (
            members
            and members.issubset(audience)
            and seat["id"] not in members
            and can(seat, "secrets")
        ):
            return True
    return False


def public_event(event, viewer_id=None):
    result = {
        k: v
        for k, v in event.items()
        if k not in ("audience", "acl", "restoredFrom", "_humanMentions")
    }
    if not event["hidden"] and viewer_id in event.get("_humanMentions", ()):
        result["mentioned"] = True
    if event["hidden"]:
        result["text"] = ""
        if "attachments" in result:
            result["attachments"] = []
    if event.get("audience") is not None:
        result["knowers"] = list(event["audience"])
    return result


def event_from_row(row):
    # Older rows duplicated this ID in the JSON body.
    event = json.loads(row["body"])
    event["id"] = row["id"]
    return event


def event_stream(con, room, seat, since=None, through=None, start_id=0):
    for row in con.event_rows(room["id"], since, through, start_id):
        event = event_from_row(row)
        if visible(room, seat, event):
            yield public_event(event, seat["id"])


def export_events(con, room, seat):
    for row in con.event_rows(room["id"]):
        event = event_from_row(row)
        if (
            not event["hidden"]
            and event.get("audience") is None
            and event["channel"] in ("ic", "ooc", "system")
            and visible(room, seat, event)
        ):
            yield public_event(event)


def events(con, room, seat, since=None):
    return list(event_stream(con, room, seat, since))


def event_page(con, room, seat, since, through, start_id):
    batch = []
    size = 0
    for event in event_stream(con, room, seat, since, through, start_id):
        cost = len(encode(event).encode())
        if batch and (size + cost > 512 * 1024 or len(batch) >= 500):
            return batch, batch[-1]["id"]
        batch.append(event)
        size += cost
    return batch, None


def private_records(con, rid):
    runtime = getattr(con, "runtime", None)
    return runtime.records(rid) if runtime else {}


def private_record(con, rid, record_id):
    runtime = getattr(con, "runtime", None)
    return runtime.record(rid, record_id) if runtime else None


def update_private(con, rid, record_id, **changes):
    con.runtime.update_record(rid, record_id, **changes)


def private_receipt(con, rid, sid, client_id):
    return con.runtime.receipt(rid, sid, client_id)


def save_private_receipt(con, rid, sid, client_id, signature, result):
    con.runtime.save_receipt(rid, sid, client_id, signature, result)


def _can_view_private(room, seat, record):
    ai = room["seats"].get(record["seat"])
    return bool(
        ai
        and record["admin"] == ai["admin"]
        and channel_access(room, seat, "terminal/" + ai["id"])
        and (human(seat) or current_agent_work(ai, record))
    )


def private_audience(con, room, record_id):
    record = private_record(con, room["id"], record_id)
    if not record:
        return set()
    return {
        seat["id"]
        for seat in room["seats"].values()
        if _can_view_private(room, seat, record)
    }


def private_view(con, room, seat):
    result = []
    for record in private_records(con, room["id"]).values():
        if record["_roomRevision"] > room["revision"] or not _can_view_private(
            room, seat, record
        ):
            continue
        item = {k: v for k, v in record.items() if not k.startswith("_")}
        if not current_agent_work(room["seats"][record["seat"]], record):
            item["awaiting"] = False
            if item["status"] == "pending":
                item["status"] = "cancelled"
        result.append(item)
    return result


def current_agent_work(seat, record):
    return record.get("_agentEpoch") == seat.get("agentEpoch")


def seen(con, room, seat):
    runtime = getattr(con, "runtime", None)
    if runtime and not human(seat):
        runtime.seen(room["id"], seat["id"])


def recently_seen(con, room_id, seat_id):
    runtime = getattr(con, "runtime", None)
    return bool(runtime and runtime.recently_seen(room_id, seat_id))


def _ai_online(con, room_id, seat):
    if not scheduler.accepts_jobs(seat):
        return False
    runtime = getattr(con, "runtime", None)
    return runtime is None or recently_seen(con, room_id, seat["id"])


def agent_move_key(room, seat):
    return room["id"], seat["id"], seat.get("agentId"), seat.get("agentEpoch")


def _campaign_projection(room, seat):
    import encounters

    rules = game.project(room, seat)
    maps = scenes.project(room, seat, visible_rolls=rules.get("rolls", ()))
    if room.get("game", {}).get("encounters"):
        rules["encounters"] = encounters.project(room, seat, maps)
    result = {"game": rules, "scenes": maps}
    if room.get("scenes", {}).get("artwork"):
        from tactical_assets import catalog

        if available := catalog(room, seat):
            result["tacticalAssets"] = available
    return result


def campaign_projection(con, room, seat):
    return cached_campaign_projection(
        con, room, seat, lambda: _campaign_projection(room, seat)
    )


def project(con, room, seat, since=None, with_events=True):
    import agent_accounts
    import media

    runtime = getattr(con, "runtime", None)
    wake_health = agent_accounts.room_wake_health(con, room)
    avatars = media.seat_avatars(con, room) if human(seat) else {}
    seatlist = []
    activities = None
    for member in room["seats"].values():
        item = dict(member)
        item["wake"] = scheduler.wake_mode(room, member)
        item.pop("_wakeExplicit", None)
        if member["kind"] == "ai" and manages(seat, member):
            item["wakeExplicit"] = member.get("_wakeExplicit", False) or member.get("wake") in ("manual", "free")
        aid = avatars.get(item["id"])
        item["avatar"] = media.avatar_url(aid)
        item["avatarId"] = aid
        if (
            item["kind"] == "ai"
            and item["status"] not in ("handover", "waiting", "standby")
            and not recently_seen(con, room["id"], item["id"])
        ):
            item["status"] = "offline"
        elif item["kind"] == "ai" and item["status"] not in (
            "offline",
            "handover",
            "standby",
        ):
            if activities is None:
                activities = scheduler.seat_activities(room)
            item["status"] = activities.get(item["id"], item["status"])
        if item["kind"] == "ai":
            rt_health = (
                runtime.seat_health(room["id"], item["id"])
                if runtime and item["status"] not in ("handover", "standby")
                else None
            )
            wp_health = wake_health.get(item["id"])
            merged = None
            if rt_health and wp_health:
                r_at = rt_health.get("at") or 0
                w_at = wp_health.get("at") or 0
                if rt_health["state"] in ("failed", "retrying") and wp_health["state"] == "ok":
                    merged = rt_health
                elif wp_health["state"] in ("failed", "retrying") and rt_health["state"] == "ok":
                    merged = wp_health if w_at >= r_at else rt_health
                else:
                    merged = rt_health if r_at >= w_at else wp_health
            elif rt_health:
                merged = rt_health
            elif wp_health:
                merged = wp_health
            item["health"] = (
                {
                    k: v
                    for k, v in merged.items()
                    if k in ("state", "reason", "stage", "at")
                }
                if merged
                else {"state": "ok"}
            )
        seatlist.append(item)
    ruleset = room_ruleset(room)
    settings = dict(room["settings"], ruleset=ruleset)
    me_item = dict(seat, wake=scheduler.wake_mode(room, seat))
    me_item.pop("_wakeExplicit", None)
    me_aid = avatars.get(seat["id"])
    me_item["avatar"] = media.avatar_url(me_aid)
    me_item["avatarId"] = me_aid
    can_npc = can(seat, "npc") or can(seat, "combat")
    projected = {
        "id": room["id"],
        "name": room["name"],
        "owner": room["owner"],
        "revision": room["revision"],
        "accessRevision": room.get("accessRevision", 0),
        "kind": room.get("kind", "campaign"),
        "ruleset": ruleset,
        "archived": room.get("archived", False),
        "invite": room["invite"]
        if human(seat) and (seat["owner"] == room["owner"] or seat["role"] == "kp")
        else "",
        "me": me_item,
        "seats": seatlist,
        "settings": settings,
        "events": events(con, room, seat, since) if with_events else [],
        "threads": [
            {key: value for key, value in t.items() if key != "_departures"}
            for t in room["threads"].values()
            if channel_access(room, seat, "dm/" + t["id"])
        ],
        "drafts": scheduler.project(room, seat),
        "controls": private_view(con, room, seat),
        "modules": list(room["modules"].values()) if can(seat, "modules") else [],
        "npcAliases": npc_aliases(room) if can_npc else [],
        "npcIdentities": media.build_npc_identities(room, seat) if can_npc else [],
        "audio": room["audio"],
        **campaign_projection(con, room, seat),
    }
    if (room.get("libraryCount") and can(seat, "modules") and not room.get("archived")
            and room.get("kind", "campaign") == "campaign"):
        projected["library"] = {"version": room["libraryVersion"], "count": room["libraryCount"]}
    if human(seat):
        import encounter_reviews
        import encounters
        import helpers

        fallback = encounter_reviews.fallback(room)
        can_request = encounter_reviews.owner(room, seat)
        if fallback and seat["role"] != "observer" and room_ruleset(room) in ("dnd", "coc"):
            has_plans = "encounters" in projected["game"]
            data = projected["game"].setdefault("encounters", {})
            data.update(playerReview=True, canRequest=bool(can_request))
            if has_plans:
                data["reviews"] = encounter_reviews.project(room, seat)
            if can_request and has_plans:
                data["requests"] = [encounters._public(r)
                                    for r in room["game"]["encounters"]["requests"].values()
                                    if r["owner"] == seat["id"]]
        if (seat["role"] == "pl" and room_ruleset(room) in ("dnd", "coc")
                and room.get("kind","campaign") == "campaign"):
            projected["game"].setdefault("encounters", {}).setdefault("autoRoll", True)
        if ((encounters.manages(seat) or can_request) and not room.get("archived")
                and room_ruleset(room) in ("dnd", "coc")):
            hosts = [dict(id=member["id"], name=member["name"]) for member in room["seats"].values()
                     if member["kind"] == "ai" and encounters.manages(member)
                     and _ai_online(con, room["id"], member)]
            hosts.extend(dict(id="helper:" + grant["id"], name="辅助 AI · " + grant["name"])
                         for grant in helpers.designers(con, room, seat))
            projected["game"].setdefault("encounters", {})["hosts"] = hosts
        projected["desktopBackground"] = media.project_background(con, room, seat)
    else:
        # Portraits are UI assets, not conversational media. Only remove
        # presentation fields, never similarly named player-authored data.
        for item in (me_item, *seatlist, *projected["npcIdentities"], *projected["game"]["cards"]):
            item.pop("avatar", None)
            item.pop("avatarId", None)
    return projected


def _handover_legacy(con, state, seat, admin):
    scheduler.cancel(state, seat["id"])
    con.execute("DELETE FROM keys WHERE room=? AND seat=?", (state["id"], seat["id"]))
    seat["admin"] = admin
    # A CLI handover can run in a different process from the live terminal
    # queue. An older request must stay inactive even if the same admin returns.
    seat["agentEpoch"] = seat.get("agentEpoch", 0) + 1
    seat["status"] = "handover"
    if runtime := getattr(con, "runtime", None):
        runtime.clear_seat(state["id"], seat["id"])


def remove_account(con, state, user_id, agent_ids):
    """Reconcile an entire account, preserving other owners' seats and the room archive."""
    rid = state["id"]
    removed = []
    for seat in state["seats"].values():
        owned = seat["owner"] == user_id
        agent_id = seat.get("agentId")
        if agent_id and (owned != (agent_id in agent_ids)):
            raise ValueError("AI 席位与账号的归属不一致，已取消删除")
        if not owned and seat["admin"] != user_id:
            continue
        sid = seat["id"]
        if owned:
            con.execute("DELETE FROM receipts WHERE room=? AND seat=?", (rid, sid))
            removed.append(seat)
        else:
            # A legacy AI may be managed by someone other than its owner.
            if human(seat) or agent_id:
                raise ValueError("席位的代管关系不一致，已取消删除")
            _handover_legacy(con, state, seat, seat["owner"])
    if removed:
        actor = next(
            (s for s in state["seats"].values() if s["owner"] != user_id and s["role"] == "kp"),
            removed[0],
        )
        commands = Commands(con, state, actor)
        # Remove AI first so no in-flight action can migrate back to the lounge.
        for seat in sorted(removed, key=human):
            commands._remove_seat(seat)
        if "game" in state:
            # Keep character data and ledger entries, but release active bindings.
            departed = {seat["id"] for seat in removed}
            game_state = state["game"]
            for card in game_state.get("cards", {}).values():
                if card.get("seat") in departed:
                    card["seat"] = None
            if "collectedSeats" in game_state:
                game_state["collectedSeats"] = [
                    sid for sid in game_state["collectedSeats"] if sid not in departed
                ]
    # Saving advances the room revision and refreshes the roster. Affected
    # leases are revoked above. Historical DM visibility is unchanged, so
    # do not invalidate other seats' in-flight work via accessRevision.


def issue_key(con, room, seat, kind="credential", *, expires=None):
    token = secrets.token_urlsafe(32)
    if kind == "credential":
        con.execute(
            "DELETE FROM keys WHERE room=? AND seat=? AND type IN ('credential','lease','pair')",
            (room["id"], seat["id"]),
        )
    else:
        con.execute(
            "DELETE FROM keys WHERE room=? AND seat=? AND type=?",
            (room["id"], seat["id"], kind),
        )
    if expires is None:
        expires = int(time.time()) + (86400 * 365 if kind == "credential" else 86400)
    con.execute(
        "INSERT INTO keys VALUES(?,?,?,?,?)",
        (digest(token), room["id"], seat["id"], kind, expires),
    )
    return token


def rotate_credential(con, room, seat):
    seat["status"] = "handover"
    if runtime := getattr(con, "runtime", None):
        # A new credential may follow a cross-process handover. Only retries
        # still visible to this seat under its current admin and epoch survive.
        runtime.clear_seat(
            room["id"], seat["id"],
            keep_receipt_for=lambda record: _can_view_private(room, seat, record),
        )
    return issue_key(con, room, seat)


_UNSET = object()


class Commands:
    def __init__(self, con, room, seat):
        self.con, self.room, self.seat = con, room, seat

    def record(
        self,
        seat,
        channel,
        text,
        audience=None,
        identity=None,
        portrayal=None,
        *,
        attachments=None,
        avatar_id=_UNSET,
        as_npc=None,
        human_mentions=(),
    ):
        if channel.strip().startswith("terminal/"):
            raise ValueError("终端消息不进入公共记录")
        import media

        eff_portrayal = portrayal or ("system" if channel == "system" else "persona")
        if channel == "system" or eff_portrayal == "system":
            resolved_avatar = None
        elif avatar_id is _UNSET:
            resolved_avatar = media.resolve_seat_avatar_id(self.con, seat)
        else:
            resolved_avatar = avatar_id or None
        event = {
            "channel": channel,
            "text": text,
            "seat": seat["id"],
            "name": seat["name"],
            "speakerId": seat["owner"] if human(seat) else seat["id"],
            "kind": seat["kind"],
            "identity": identity or seat["name"],
            "portrayal": eff_portrayal,
            "avatar": media.avatar_url(resolved_avatar),
            "at": int(time.time() * 1000),
            "version": 1,
            "revision": self.room["revision"] + 1,
            "hidden": False,
            "audience": audience,
        }
        if attachments:
            event["attachments"] = attachments
        if as_npc:
            event["asNpc"] = as_npc
        if human_mentions:
            event["_humanMentions"] = human_mentions
        if hasattr(audience, "acl"):
            event["acl"] = audience.acl
        row = self.con.execute(
            "INSERT INTO events(room,revision,body) VALUES(?,?,?) RETURNING id",
            (self.room["id"], event["revision"], encode(event)),
        ).fetchone()
        event.pop("_humanMentions", None)
        event["id"] = row["id"]
        if resolved_avatar and eff_portrayal != "npc":
            media.record_room_avatar_ref(self.con, self.room["id"], resolved_avatar)
        return event

    def emit(self, text, audience=None):
        return self.record(self.seat, "system", text, audience, "系统")

    def chat(
        self,
        seat,
        channel,
        text,
        mentions=(),
        identity=None,
        portrayal=None,
        *,
        result=None,
        attachments=None,
        avatar_id=_UNSET,
        as_npc=None,
    ):
        room = self.room
        allow(channel_access(room, seat, channel, True))
        if channel.startswith("terminal/"):
            if attachments:
                raise ValueError("终端通道不支持图片附件")
            ai = target(room, channel[9:])
            item = {
                "id": "local-" + uid(),
                "seat": ai["id"],
                "admin": ai["admin"],
                "actor": seat["owner"],
                "channel": channel,
                "operation": "message",
                "text": text,
                "status": "message",
                "expires": self.con.runtime.expires(3600),
                "_agentEpoch": ai.get("agentEpoch"),
                "_roomRevision": room["revision"] + 1,
            }
            item["speaker"] = seat["id"]
            item["name"] = seat["name"]
            item["awaiting"] = human(seat) and not room["settings"]["frozen"]
            self.con.runtime.add_record(room["id"], item)
            return {"id": item["id"]}
        audience = (
            None
            if channel in ("ooc", "ic")
            else [
                s["id"]
                for s in room["seats"].values()
                if channel_access(room, s, channel)
            ]
        )
        if channel == "ic" and (room.get("archived") or room.get("kind") == "lounge"):
            raise ValueError("请到场外频道继续交流")
        scheduler.check_chat(room, seat, channel, text)
        described = []
        att_ids = []
        if attachments:
            import media

            described, att_ids = media.validate_and_describe_attachments(
                self.con, room["id"], seat["id"], attachments
            )
        if channel == "ic" and portrayal is None:
            game_state = combat_state(room)
            proxy = game_state.get("proxySpeaker")
            if proxy and proxy["seat"] != seat["id"]:
                proxy = None
            host = can(seat, "combat")
            identity = identity or (
                proxy["name"]
                if proxy
                else "主持 · " + seat["name"]
                if host
                else game_state.get("characterNames", {}).get(seat["id"], seat["name"])
            )
            portrayal = "npc" if proxy else "host" if host else "character"
            if proxy and avatar_id is _UNSET:
                import media

                avatar_id, as_npc = media.proxy_portrait(room, seat, game_state, as_npc)
        named = named_seats(room, channel, text, mentions)
        # Bind notifications to eligible seats at send time. A moderator who
        # can listen to a private thread is not a participant in that thread.
        members = room["threads"][channel[3:]]["members"] if channel.startswith("dm/") else None
        human_mentions = [
            sid for sid, recipient in room["seats"].items()
            if sid in named and sid != seat["id"] and human(recipient)
            and (members is None or sid in members) and channel_access(room, recipient, channel)
        ]
        event = self.record(
            seat,
            channel,
            text,
            audience,
            identity,
            portrayal,
            attachments=described or None,
            human_mentions=human_mentions,
            avatar_id=avatar_id,
            as_npc=as_npc,
        )
        if att_ids:
            import media

            media.bind_attachments(
                self.con, room["id"], seat["id"], event["id"], att_ids
            )
        eligible, connecting = {}, {}
        runtime = getattr(self.con, "runtime", None)
        access_revision = room.get("accessRevision", 0)
        mention_results = {}
        from_human = human(seat)
        private = channel.startswith("dm/")
        for candidate in room["seats"].values():
            sid = candidate["id"]
            if (
                candidate["kind"] != "ai"
                or sid == seat["id"]
                or not channel_access(room, candidate, channel, True)
            ):
                continue
            if not _ai_online(self.con, room["id"], candidate):
                if not from_human or sid not in named:
                    continue
                remaining, pending = (0, False)
                if runtime and candidate.get("agentId") and candidate["status"] == "standby":
                    remaining, pending = runtime.agent_move(
                        agent_move_key(room, candidate), access_revision=access_revision
                    )
                if not remaining or pending:
                    if result is not None:
                        mention_results[sid] = {
                            "status": "not_sent", "reason": "already_waiting" if remaining else "offline"
                        }
                    continue
                connecting[sid] = remaining
            if sid in named:
                eligible[sid] = "mention"
            elif private and sid in room["threads"][channel[3:]]["members"]:
                eligible[sid] = "direct"
            elif from_human and channel == "ic" and scheduler.auto_host(room, candidate):
                eligible[sid] = "host"
            elif (
                candidate.get("wake") == "free"
                and combat_state(room).get("mode") != "combat"
                and (
                    channel != "ooc"
                    or room.get("archived")
                    or room.get("kind") == "lounge"
                )
            ):
                eligible[sid] = "free"
        delivered, deferred = scheduler.on_event(room, event, eligible, connecting=connecting)
        for sid, job in deferred.items():
            remaining = runtime.queue_move_mention(
                agent_move_key(room, room["seats"][sid]), job, access_revision
            )
            if remaining:
                delivered[sid]["expiresInMs"] = remaining
            else:
                delivered[sid] = {"status": "not_sent", "reason": "offline"}
        if result is not None:
            mention_results.update(delivered)
            if mention_results:
                result["agentMentions"] = [
                    {"seat": sid, **delivery} for sid, delivery in mention_results.items()
                ]
        return event

    def run(self, op, d, *, job=None):
        room, s, con = self.room, self.seat, self.con
        if op == "room.archive":
            allow(
                room.get("kind") != "lounge"
                and (s["role"] == "kp" or (human(s) and s["owner"] == room["owner"]))
            )
            if type(d.get("archived")) is not bool:
                raise ValueError("封存标识无效")
            if not human(s):
                allow(
                    s["role"] == "kp"
                    and d["archived"]
                    and not room["settings"]["frozen"]
                )
            if d["archived"] and combat_state(room).get("encounterWaiting"):
                raise ValueError("请先完成或取消待投骰子，再封存战役")
            room["archived"] = d["archived"]
            if room["archived"]:
                scheduler.combat_changed(room)
            self.emit(
                "战役已封存，角色卡与场内记录已归档"
                if room["archived"]
                else "战役已恢复"
            )
            return {}
        if (room.get("archived") or room.get("kind") == "lounge") and op.startswith(
            ("game.", "scene.", "module.", "timeline.", "npc.")
        ):
            raise PermissionError("当前只开放场外交流和档案查阅")
        if op.startswith(("game.", "scene.")):
            import encounter_runtime

            if op == "game.roll" and ("tactical" in d or not human(s)):
                encounter_runtime.guard(room, "game.encounter_act")
            else:
                encounter_runtime.guard(room, op)
        if op.startswith("game.encounter_"):
            import encounters

            allow(s["role"] != "observer")
            return encounters.apply(con, room, s, op, d, self.emit, job=job)
        if op.startswith("game."):
            allow(s["role"] != "observer")
            old = room.get("game", {})
            before = (
                old.get("mode"),
                old.get("round"),
                old.get("current"),
                old.get("ended"),
                copy.deepcopy(old.get("reaction")),
            )
            payload = d
            if op == "game.card_import":
                import character_library

                payload = character_library.prepare_import(con, room, s, d)
            prior_npcs = {}
            if op in ("game.card_delete", "game.review") or (
                op == "game.change" and isinstance(d.get("change"), dict)
                and d["change"].get("kind") == "card_delete"
            ):
                prior_npcs = {
                    cid: (card.get("avatarId"), game._hidden_card(old, card))
                    for cid, card in old.get("cards", {}).items()
                    if card.get("npc")
                }
            combat_roll = (
                op == "game.roll" and human(s) and before[0] == "combat"
                and d.get("initiative") is not True
            )

            def emit_roll(text, audience=None):
                event = self.emit(text, audience)
                if audience is None:
                    # Link the authoritative roll to its one public system event.
                    # No parsing chat text or reposting the result to the table.
                    room["game"]["rolls"][-1]["eventId"] = event["id"]
                    host_id = scheduler.combat_host(room, (
                        candidate["id"] for candidate in room["seats"].values()
                        if scheduler.auto_host(room, candidate) and channel_access(room, candidate, "ic", True)
                        and _ai_online(con, room["id"], candidate)
                    ))
                    if host_id:
                        scheduler.on_public_roll(room, host_id, event)
                return event

            if op in ("game.unit", "game.unit_batch"):
                scenes.check_unit_visibility(room, s, d.get("units") if op == "game.unit_batch" else [d])
            retirement = []
            if op == "game.unit_remove":
                game._require_gm(s, "combat")
                retirement = scenes.prepare_retirement(room, s, d)
            cue = None
            if op == "game.roll" and "tactical" in d:
                cue = scenes.prepare_effect(room, s, d["tactical"], can(s, "combat"))
            res = game.apply(room, s, op, payload, emit_roll if combat_roll else self.emit)
            g = room.get("game", {})
            if op == "game.unit_remove":
                encounter_runtime.retire(room, d["id"])
                for board, token in retirement:
                    scenes.remove_token(board, token)
            if cue:
                scene, effect = cue
                effect["roll"] = g["rolls"][-1]["id"]
                scene["effects"] = [*scene.get("effects", [])[-7:], effect]
            removed = prior_npcs.keys() - g.get("cards", {}).keys() if prior_npcs else set()
            if removed:
                import media

                # Direct, requested and bulk-approved deletion must have identical effects.
                for entry in (room.get("npcs") or {}).values():
                    cid = entry.get("cardId")
                    if cid in removed:
                        entry.pop("cardId")
                        entry["avatarId"] = None
                        if prior_npcs[cid][1]:
                            entry["requiresCards"] = True
                for cid in removed:
                    media.prune_orphan_avatar(con, prior_npcs[cid][0], current_room=room)
            after = (
                g.get("mode"),
                g.get("round"),
                g.get("current"),
                g.get("ended"),
                g.get("reaction"),
            )
            before_reaction = before[4]
            after_reaction = after[4]
            reaction_completed = (
                bool(before_reaction)
                and after_reaction is None
                and after[0] == "combat"
                and not after[3]
            )
            if before != after:
                scheduler.combat_changed(room)
                if g.get("encounters"):
                    encounter_runtime.transition(room, before, after, self.emit)
            if op == "game.end_turn" and not reaction_completed:
                host_id = scheduler.combat_host(room, (
                    agent["id"] for agent in room["seats"].values()
                    if agent["kind"] == "ai" and agent["role"] == "kp"
                    and agent["id"] != s["id"] and _ai_online(con, room["id"], agent)
                ))
                if host_id:
                    scheduler.wake_referee(
                        room,
                        s,
                        host_id,
                        {
                            "channel": "ic",
                            "seat": s["id"],
                            "speakerId": s["owner"] if human(s) else s["id"],
                            "id": uid(),
                            "through": con.execute(
                                "SELECT COALESCE(MAX(id),0) FROM events WHERE room=?", (room["id"],)
                            ).fetchone()[0],
                            "text": "行动已结束，请主持裁决并调度下一位。",
                        },
                    )
            if before != after and (
                op
                in (
                    "game.next",
                    "game.focus",
                    "game.reaction",
                    "game.advance",
                    "game.mode",
                    "game.start",
                )
                or (op == "game.end_turn" and reaction_completed)
            ):
                g = room.get("game", {})
                unit = next(
                    (u for u in g.get("initiative", []) if u["id"] == g.get("current")),
                    {},
                )
                sid = (
                    (g.get("reaction") or {}).get("seat")
                    or unit.get("controller")
                    or unit.get("seat")
                )
                if (
                    sid in room["seats"]
                    and room["seats"][sid]["kind"] == "ai"
                    and _ai_online(con, room["id"], room["seats"][sid])
                ):
                    from_reaction = (
                        reaction_completed
                        and isinstance(before_reaction, dict)
                        and before_reaction.get("seat") == s["id"]
                    )
                    scheduler.wake_turn(
                        room,
                        s,
                        sid,
                        {
                            "channel": "ic",
                            "text": (
                                "临时响应已结束，请继续当前回合行动"
                                if reaction_completed
                                else "主持人点名，请按当前回合或反应行动"
                            ),
                            "seat": s["id"],
                            "speakerId": s["owner"] if human(s) else s["id"],
                            "id": uid(),
                        },
                        from_reaction=from_reaction,
                    )
            return res or {}
        if op.startswith("scene."):
            allow(s["role"] != "observer")
            return scenes.apply(room, s, op, d, self.emit) or {}
        if op == "chat.send":
            ch = string(d.get("channel", "ic"), "频道", 100)
            raw_attachments = d.get("attachments")
            if raw_attachments is not None and not isinstance(raw_attachments, list):
                raise ValueError("图片附件列表格式无效")
            has_attachments = bool(raw_attachments)
            if has_attachments:
                allow(human(s), "当前身份不能发送图片附件")
            raw_text = d.get("text")
            if raw_text is None and has_attachments:
                raw_text = ""
            text = string(raw_text, "消息", 16000, empty=has_attachments)
            identity = None
            portrayal = None
            avatar_id = _UNSET
            as_npc = None
            raw_as = d.get("as")
            raw_as_npc = d.get("asNpc")
            if raw_as_npc is not None and raw_as_npc != "":
                if not isinstance(raw_as_npc, str) or len(raw_as_npc) > 120:
                    raise ValueError("NPC 身份参数无效")
                allow(
                    ch == "ic" or ch.startswith("dm/"),
                    "仅场内与私聊频道支持 NPC 扮演发言",
                )
            if (ch == "ic" or ch.startswith("dm/")) and (raw_as or raw_as_npc):
                import media

                game_state = combat_state(room)
                if ch == "ic" and game_state.get("mode") == "combat":
                    proxy = game_state.get("proxySpeaker")
                    allow(proxy and proxy["seat"] == s["id"], "无权以该单位发言")
                    allow(raw_as_npc or raw_as == proxy["name"], "无权以该单位发言")
                    identity = proxy["name"]
                    portrayal = "npc"
                    avatar_id, as_npc = media.proxy_portrait(room, s, game_state, raw_as_npc)
                else:
                    allow(can(s, "npc") or can(s, "combat"), "无权以该单位发言")
                    identities = media.build_npc_identities(room, s)
                    matched = None
                    if raw_as_npc:
                        matched = next(
                            (
                                item
                                for item in identities
                                if item["id"] == raw_as_npc
                                or (item.get("cardId") and item["cardId"] == raw_as_npc)
                            ),
                            None,
                        )
                    elif raw_as:
                        matched = next(
                            (item for item in identities if item["name"] == raw_as),
                            None,
                        )
                    allow(matched is not None, "无权以该单位发言")
                    identity = matched["name"]
                    portrayal = "npc"
                    avatar_id = matched.get("avatarId")
                    as_npc = matched["id"]
            result = {}
            event = self.chat(
                s,
                ch,
                text,
                d.get("mentions", []),
                identity,
                portrayal,
                result=result,
                attachments=raw_attachments if has_attachments else None,
                avatar_id=avatar_id,
                as_npc=as_npc,
            )
            return {"id": event["id"], **result}
        if op == "thread.create":
            allow(s["role"] != "observer")
            members = d.get("members")
            if (
                not isinstance(members, list)
                or not members
                or any(
                    not isinstance(x, str) or x not in room["seats"] for x in members
                )
            ):
                raise ValueError("请选择私聊对象")
            raw_attachments = d.get("attachments")
            if raw_attachments is not None and not isinstance(raw_attachments, list):
                raise ValueError("图片附件列表格式无效")
            has_attachments = bool(raw_attachments)
            if has_attachments:
                allow(human(s), "当前身份不能发送图片附件")
            tid = uid()
            room["threads"][tid] = {
                "id": tid,
                "name": string(d.get("name") or "私聊", "名称", 80),
                "members": list(dict.fromkeys([s["id"], *members])),
            }
            channel = "dm/" + tid
            result = {"id": tid, "channel": channel}
            if d.get("text") or has_attachments:
                raw_text = d.get("text")
                if raw_text is None and has_attachments:
                    raw_text = ""
                self.chat(
                    s,
                    channel,
                    string(raw_text, "首条私聊", 16000, empty=has_attachments),
                    result=result,
                    attachments=raw_attachments if has_attachments else None,
                )
            return result
        if op == "timeline.edit":
            allow(can(s, "chat"))
            row = con.execute(
                "SELECT id,body FROM events WHERE id=? AND room=?",
                (d.get("event"), room["id"]),
            ).fetchone()
            if not row:
                raise LookupError("消息不存在")
            event = event_from_row(row)
            allow(visible(room, s, event))
            if d.get("restore"):
                cursor = event.get("restoredFrom", event["version"])
                old = con.execute(
                    "SELECT version,body FROM corrections WHERE event=? AND version<? ORDER BY version DESC LIMIT 1",
                    (event["id"], cursor),
                ).fetchone()
                if not old:
                    raise ValueError("没有上一版本")
                original = json.loads(old["body"])
                con.execute(
                    "INSERT INTO corrections VALUES(?,?,?)",
                    (event["id"], event["version"], encode(event)),
                )
                event.update(
                    text=original["text"],
                    hidden=original["hidden"],
                    restoredFrom=original.get("restoredFrom", old["version"]),
                )
            elif d.get("hide"):
                con.execute(
                    "INSERT INTO corrections VALUES(?,?,?)",
                    (event["id"], event["version"], encode(event)),
                )
                event.pop("restoredFrom", None)
                event["hidden"] = True
            else:
                has_att = bool(event.get("attachments"))
                raw_text = d.get("text")
                if raw_text is None and has_att:
                    raw_text = ""
                new_text = string(raw_text, "修订内容", 16000, empty=has_att)
                con.execute(
                    "INSERT INTO corrections VALUES(?,?,?)",
                    (event["id"], event["version"], encode(event)),
                )
                event.pop("restoredFrom", None)
                event.update(text=new_text, hidden=False)
            event.update(version=event["version"] + 1, revision=room["revision"] + 1)
            con.execute(
                "UPDATE events SET revision=?,body=? WHERE id=?",
                (event["revision"], encode(event), event["id"]),
            )
            scheduler.timeline_changed(room, event)
            if runtime := getattr(con, "runtime", None):
                runtime.cancel_move_mentions(room["id"], event_id=event["id"])
            return {}
        if op == "room.settings":
            allow(
                s["role"] == "kp"
                or (human(s) and s["owner"] == room["owner"] and set(d) == {"frozen"})
            )
            updates = {}
            for key, val in d.items():
                if (
                    key in ("frozen", "cardApproval", "map_move_approval")
                    and type(val) is bool
                ):
                    updates[key] = val
                elif (
                    key in ("privateLimit", "publicLimit")
                    and type(val) is int
                    and 0 <= val <= 100
                ):
                    updates[key] = val
                elif key == "listen" and val in ("off", "read", "intervene"):
                    updates[key] = val
                elif key == "teamHP" and val in ("fuzzy", "exact"):
                    updates[key] = val
                elif (
                    key == "rule"
                    and isinstance(val, str)
                    and 0 < len(val) <= 48
                    and val.strip()
                ):
                    updates[key] = val.strip()
                elif key == "ruleset":
                    updates[key] = parse_ruleset(val)
                elif key == "dndDC" and type(val) is int and 1 <= val <= 40:
                    updates[key] = val
                else:
                    raise ValueError("房间设置无效")
            if (
                "ruleset" in updates
                and "rule" not in updates
                and room["settings"].get("rule") in (None, "", *RULESET_LABELS.values())
            ):
                updates["rule"] = RULESET_LABELS[updates["ruleset"]]
            if "ruleset" in updates and updates["ruleset"] != room_ruleset(room):
                import encounter_runtime

                encounter_runtime.guard(room,"game.mode")
            room["settings"].update(updates)
            if updates.get("publicLimit") == 0:
                room.get("scheduler", {}).pop("hosting", None)
            if d.get("frozen"):
                scheduler.freeze(room)
                if runtime := getattr(con, "runtime", None):
                    runtime.cancel_move_mentions(room["id"])
                for entry in private_records(con, room["id"]).values():
                    if entry.get("awaiting") is not False:
                        update_private(
                            con,
                            room["id"],
                            entry["id"],
                            awaiting=False,
                            _roomRevision=room["revision"] + 1,
                        )
            return {}
        if op == "invite.rotate":
            allow(
                room.get("kind") != "lounge"
                and human(s)
                and (s["owner"] == room["owner"] or s["role"] == "kp")
            )
            new_invite = secrets.token_urlsafe(12)
            room["invite"] = new_invite
            con.execute(
                "UPDATE rooms SET invite=? WHERE id=?", (new_invite, room["id"])
            )
            self.emit("房间邀请码已重置")
            return {"invite": new_invite}
        if op == "room.leave":
            allow(human(s), "只有真人席位可以主动退出房间")
            allow(s["owner"] != room["owner"], "房主不能退出自己创建的房间")
            self._remove_seat(s)
            self.emit(f"{s['name']} 已退出房间")
            return {"left": True}
        if op in ("seat.add", "seat.update", "seat.key", "seat.pair", "seat.remove"):
            return self.membership(op, d)
        if op == "ai.wake":
            ai = target(room, d.get("seat"))
            allow(can(s, "chat") or manages(s, ai))
            allow(ai["status"] != "standby", "AI 当前未连接此桌")
            if ai["kind"] != "ai":
                return {"woken": False, "reason": "只能唤醒 AI 席位"}
            if d.get("channel") is not None and d.get("channel") != "":
                ch = string(d.get("channel"), "频道", 100)
                if ch not in ("ic", "ooc") and not ch.startswith("dm/"):
                    raise ValueError("唤醒频道无效")
                if ch == "ic" and (room.get("archived") or room.get("kind") == "lounge"):
                    return {"woken": False, "reason": "当前仅开放场外频道"}
                allow(channel_access(room, s, ch, True), "无权在该频道唤醒 AI")
            else:
                ch = (
                    "ooc"
                    if room.get("archived") or room.get("kind") == "lounge"
                    else "ic"
                )
            if room["settings"].get("frozen"):
                return {"woken": False, "reason": "房间 AI 已冻结"}
            if ch == "ic" and (room.get("archived") or room.get("kind") == "lounge"):
                return {"woken": False, "reason": "当前仅开放场外频道"}
            if not channel_access(room, ai, ch, True):
                return {"woken": False, "reason": "该 AI 无权在此频道发言"}
            if not _ai_online(con, room["id"], ai):
                return {"woken": False, "reason": "该 AI 当前离线，请先启动本地桥接"}
            if ch == "ic" and scheduler._out_of_turn(combat_state(room), ai):
                return {"woken": False, "reason": "战斗轮中尚未轮到该 AI 行动"}
            activity = scheduler.seat_activity(room, ai["id"])
            if activity == "draft":
                return {"woken": False, "reason": "该 AI 有一条待审核草稿，请先审核"}
            if activity == "thinking":
                return {"woken": False, "reason": "该 AI 正在思考或处理其他任务"}
            jid = scheduler.wake(
                room,
                ai["id"],
                {
                    "id": uid(),
                    "seat": s["id"],
                    "speakerId": s["owner"] if human(s) else s["id"],
                    "channel": ch,
                    "text": "请回应主持点名",
                },
                manual=True,
            )
            if jid:
                return {"woken": True, "job": jid}
            return {"woken": False, "reason": "当前无法唤醒该 AI"}
        if op == "ai.draft":
            if type(d.get("approve")) is not bool:
                raise ValueError("缺少审批决定")

            def apply_staged(actor, action, payload):
                scheduler.check_intent(room, actor, action, payload)
                return Commands(con, room, actor).run(action, payload)

            scheduler.review(
                room,
                s,
                d.get("id"),
                d["approve"],
                d.get("text"),
                self.chat,
                apply_staged,
            )
            return {}
        if op.startswith("npc."):
            import media

            allow(can(s, "npc") or can(s, "combat"), "需要主持或 NPC 权限")
            npcs = room.setdefault("npcs", {})
            if op == "npc.save":
                nid = d.get("id")
                if nid is not None and nid != "":
                    if not isinstance(nid, str) or nid not in npcs:
                        raise LookupError("NPC 身份不存在")
                    existing = npcs[nid]
                else:
                    if len(npcs) >= media.MAX_NPCS_PER_ROOM:
                        raise ValueError("房间 NPC 身份数量已达上限")
                    nid = uid()
                    existing = {"id": nid, "avatarId": None}
                name = string(d.get("name", existing.get("name")), "NPC 名称", 80)
                card_id = d.get("cardId", existing.get("cardId"))
                media.require_card_management(s, existing, card_id)
                npc_cards = combat_state(room).get("npcCards") or {}
                if card_id is not None and card_id != "":
                    if not isinstance(card_id, str) or card_id not in npc_cards:
                        raise ValueError("关联的 NPC 角色卡不存在")
                else:
                    card_id = None
                module_id = d.get("moduleId", existing.get("moduleId"))
                if module_id is not None and module_id != "":
                    module_id = string(module_id, "关联模组 ID", 80)
                else:
                    module_id = None
                entry = {
                    "id": nid,
                    "name": name,
                    "avatarId": None if card_id or existing.get("cardId") else existing.get("avatarId"),
                }
                if card_id:
                    entry["cardId"] = card_id
                elif existing.get("requiresCards"):
                    entry["requiresCards"] = True
                if module_id:
                    entry["moduleId"] = module_id
                npcs[nid] = entry
                if existing.get("avatarId") and not entry["avatarId"]:
                    media.prune_orphan_avatar(con, existing["avatarId"], current_room=room)
                card_info = npc_cards.get(card_id) if card_id else None
                return {"id": nid, "npc": media.public_npc(entry, card_info=card_info)}
            if op == "npc.delete":
                nid = d.get("id")
                if not isinstance(nid, str) or nid not in npcs:
                    raise LookupError("NPC 身份不存在")
                media.require_card_management(s, npcs[nid])
                removed = npcs.pop(nid)
                media.prune_orphan_avatar(
                    con, removed.get("avatarId"), current_room=room
                )
                return {"deleted": nid}
            raise ValueError("未知 NPC 操作")
        if op.startswith("module."):
            allow(can(s, "modules"))
            if op == "module.save":
                mid = d.get("id") or uid()
                if d.get("id") and mid not in room["modules"]:
                    raise LookupError("档案不存在")
                template = {**room["modules"].get(mid, {}), **d}
                room["modules"][mid] = {
                    "id": mid,
                    "name": string(template.get("name"), "标题", 100),
                    "text": string(template.get("text", ""), "内容", 80000, True),
                    "kind": string(template.get("kind", "module"), "类型", 24),
                }
                if room["modules"][mid]["kind"] in ("npc", "monster"):
                    room["modules"][mid].update(game.template_fields(template))
                return {"id": mid}
            if op == "module.delete" and d.get("id") in room["modules"]:
                del room["modules"][d["id"]]
                return {}
        if op in ("audio.set", "audio.effect"):
            allow(can(s, "chat"))
            track = string(d.get("track", ""), "音轨", 6000000, True)
            if track.startswith("data:"):
                header, _, encoded = track.partition(",")
                if header not in {
                    "data:audio/" + mime + ";base64"
                    for mime in ("mpeg", "ogg", "wav", "x-wav", "mp4", "webm")
                }:
                    raise ValueError("音频格式不支持")
                body = base64.b64decode(encoded, validate=True)
                if not 0 < len(body) <= 3 * 1024 * 1024:
                    raise ValueError("音频过大或为空")
                key = hashlib.sha256(body).hexdigest()
                con.execute(
                    "INSERT INTO audio_assets VALUES(?,?,?,?) ON CONFLICT(room,key) DO NOTHING",
                    (room["id"], key, header[5:-7], body),
                )
                track = f"/api/rooms/{room['id']}/audio/{key}"
            elif track:
                base = f"/api/rooms/{room['id']}/audio/"
                if (
                    not track.startswith(base)
                    or not con.execute(
                        "SELECT 1 FROM audio_assets WHERE room=? AND key=?",
                        (room["id"], track[len(base) :]),
                    ).fetchone()
                ):
                    raise ValueError("音轨不存在")
            stamp = int(time.time() * 1000)
            if op == "audio.effect":
                room["audio"]["effect"] = {"id": uid(), "track": track, "at": stamp}
            else:
                room["audio"].update(
                    track=track,
                    playing=bool(d.get("playing")),
                    position=max(0, float(d.get("position", 0))),
                    volume=max(0, min(1, float(d.get("volume", 0.5)))),
                    at=stamp,
                )
            return {}
        if op == "control.request":
            ai = target(room, d.get("seat"))
            allow(manages(s, ai))
            allow(ai["status"] != "standby", "AI 当前未连接此桌")
            ch = string(d.get("channel") or "terminal/" + ai["id"], "入口", 100)
            allow(
                channel_access(room, s, ch, True)
                and channel_access(room, ai, ch)
                and (
                    not ch.startswith("dm/")
                    or set(room["threads"][ch[3:]]["members"]) == {s["id"], ai["id"]}
                )
            )
            cmd = d.get("operation")
            if cmd not in (
                "host.read",
                "host.write",
                "host.delete",
                "memory.read",
                "memory.write",
                "memory.list",
                "persona.rollback",
            ):
                raise ValueError("不支持的本地操作")
            destination = string(d.get("path", ""), "目标", 512, True)
            content = string(d.get("content", ""), "内容", 100000, True)
            obj = {
                "id": uid(),
                "seat": ai["id"],
                "admin": ai["admin"],
                "actor": s["owner"],
                "channel": ch,
                "operation": cmd,
                "path": destination,
                "content": content,
                "revision": d.get("revision", destination),
                "status": "pending",
                "expires": con.runtime.expires(300),
                "_agentEpoch": ai.get("agentEpoch"),
                "_roomRevision": room["revision"] + 1,
            }
            con.runtime.add_record(room["id"], obj)
            return {"id": obj["id"]}
        raise ValueError("未知操作")

    def _remove_seat(self, subject):
        import agent_accounts
        import encounter_runtime

        r, con = self.room, self.con
        sid = subject["id"]
        encounter_runtime.authority_changed(r, sid, self.emit, leaving=True)
        con.execute(
            "DELETE FROM room_attachments WHERE room=? AND uploader_seat=? AND event_id IS NULL",
            (r["id"], sid),
        )
        if human(subject):
            if runtime := getattr(con, "runtime", None):
                runtime.cancel_move_mentions(r["id"], sender_id=sid)
            con.execute(
                "DELETE FROM members WHERE room=? AND user=?",
                (r["id"], subject["owner"]),
            )
            for other in list(r["seats"].values()):
                if other["kind"] == "ai" and not other.get("agentId"):
                    if other.get("admin") == subject["owner"]:
                        scheduler.cancel(r, other["id"])
                        con.execute(
                            "DELETE FROM keys WHERE room=? AND seat=?",
                            (r["id"], other["id"]),
                        )
                        other["status"] = "handover"
                        if runtime := getattr(con, "runtime", None):
                            runtime.clear_seat(r["id"], other["id"])
        else:
            scheduler.cancel(r, sid)
            con.execute("DELETE FROM keys WHERE room=? AND seat=?", (r["id"], sid))
            if subject.get("agentId"):
                agent_accounts.detach_seat(con, r, subject)
            if runtime := getattr(con, "runtime", None):
                runtime.clear_seat(r["id"], sid)
        r["seats"].pop(sid, None)
        if subject.get("avatarId"):
            import media

            media.prune_orphan_avatar(con, subject["avatarId"], current_room=r)
        last_event = None
        for thread in r.get("threads", {}).values():
            if sid in thread.get("members", []):
                if last_event is None:
                    last_event = con.execute(
                        "SELECT COALESCE(MAX(id),0) FROM events WHERE room=?", (r["id"],)
                    ).fetchone()[0]
                thread.setdefault("_departures", {})[sid] = last_event
                thread["members"] = [m for m in thread["members"] if m != sid]

        def _strip_seat(vis):
            return [m for m in vis if m != sid] if isinstance(vis, list) else vis

        for scene in r.get("scenes", {}).get("items", []):
            if isinstance(scene.get("visibility"), list):
                scene["visibility"] = _strip_seat(scene["visibility"])
            for token in scene.get("tokens", []):
                if token.get("seat") == sid:
                    token["seat"] = None
                if isinstance(token.get("visibility"), list):
                    token["visibility"] = _strip_seat(token["visibility"])
            for collection in ("marks", "nodes", "edges"):
                for item in scene.get(collection, []):
                    if isinstance(item.get("visibility"), list):
                        item["visibility"] = _strip_seat(item["visibility"])
            if isinstance(scene.get("explored"), dict):
                scene["explored"].pop(sid, None)
            if isinstance(scene.get("proposals"), list):
                scene["proposals"] = [
                    p for p in scene["proposals"] if p.get("seat") != sid
                ]

        combat_dirty = False
        reaction_cleared = False
        if "game" in r:
            g = r["game"]
            current_unit_id = g.get("current")
            if (g.get("reaction") or {}).get("seat") == sid:
                g["reaction"] = None
                combat_dirty = True
                reaction_cleared = True
            if (g.get("proxy") or {}).get("seat") == sid:
                g["proxy"] = None
                combat_dirty = True
            if current_unit_id == sid:
                combat_dirty = True
            for unit in g.get("initiative", []):
                is_current_unit = unit.get("id") == current_unit_id
                if unit.get("seat") == sid:
                    unit["seat"] = None
                    if is_current_unit:
                        combat_dirty = True
                if unit.get("controller") == sid:
                    unit["controller"] = None
                    if is_current_unit:
                        combat_dirty = True
            for card in g.get("cards", {}).values():
                shares = card.get("shares")
                if isinstance(shares, dict):
                    for key, recipients in list(shares.items()):
                        if isinstance(recipients, list) and sid in recipients:
                            shares[key] = [m for m in recipients if m != sid]
            if isinstance(g.get("requests"), list):
                g["requests"] = [
                    req
                    for req in g["requests"]
                    if not (
                        req.get("status") == "pending"
                        and (
                            req.get("by") == sid
                            or req.get("seat") == sid
                            or (
                                (req.get("change") or {}).get("kind") == "library_import"
                                and req["change"].get("seat") == sid
                            )
                        )
                    )
                ]
        if combat_dirty:
            scheduler.combat_changed(r)
            if (
                reaction_cleared
                and "game" in r
                and r["game"].get("mode") == "combat"
                and not r["game"].get("ended")
                and r["game"].get("current")
            ):
                g = r["game"]
                unit = next(
                    (
                        u
                        for u in g.get("initiative", [])
                        if u.get("id") == g.get("current")
                    ),
                    {},
                )
                target_sid = unit.get("controller") or unit.get("seat")
                if (
                    target_sid in r["seats"]
                    and r["seats"][target_sid]["kind"] == "ai"
                    and _ai_online(con, r["id"], r["seats"][target_sid])
                ):
                    actor = r["seats"].get(self.seat["id"])
                    if actor is None:
                        actor = next(
                            (
                                seat_obj
                                for seat_obj in r["seats"].values()
                                if seat_obj.get("role") == "kp"
                            ),
                            self.seat,
                        )
                    scheduler.wake_turn(
                        r,
                        actor,
                        target_sid,
                        {
                            "channel": "ic",
                            "text": "临时响应已结束，请继续当前回合行动",
                            "seat": actor["id"],
                            "speakerId": (
                                actor["owner"] if human(actor) else actor["id"]
                            ),
                            "id": uid(),
                        },
                        from_reaction=True,
                    )
        scheduler.on_seat_removed(r, sid)

    def membership(self, op, d):
        r, s = self.room, self.seat
        owner = human(s) and r["owner"] == s["owner"]
        steward = owner or (human(s) and s["role"] == "kp")
        if op == "seat.add":
            persona = d.get("persona")
            ai = make_ai_seat(
                r,
                s,
                string(d.get("name"), "名称", 80),
                d.get("role", "pl"),
                string(persona, "本体标识", 120) if persona else None,
            )
            r["seats"][ai["id"]] = ai
            return {"seat": ai["id"], "credential": issue_key(self.con, r, ai)}
        subject = target(r, d.get("seat"))
        if op == "seat.remove":
            allow(steward, "只有房主或主持可以移出席位")
            allow(subject["id"] != s["id"], "不能移出自己的席位，请使用退出房间")
            allow(
                not (human(subject) and subject["owner"] == r["owner"]),
                "不能移出房主席位",
            )
            allow(
                subject["role"] != "kp" or owner,
                "只有房主可以移出主持席位",
            )
            name = subject["name"]
            self._remove_seat(subject)
            self.emit(f"{name} 已移出房间")
            return {"removed": subject["id"]}
        if op in ("seat.key", "seat.pair"):
            allow(manages(s, subject))
            allow(not subject.get("agentId"), "请在大厅管理此 AI 的连接")
            allow(
                active_user(self.con, subject["owner"])
                and active_user(self.con, subject["admin"]),
                "停用或待重置的账户无法签发席位凭证",
            )
            if op == "seat.pair":
                expires = int(time.time()) + PAIRING_SECONDS
                return {
                    "seat": subject["id"],
                    "code": issue_key(self.con, r, subject, "pair", expires=expires),
                    "expiresAt": expires * 1000,
                }
            return {
                "seat": subject["id"],
                "credential": rotate_credential(self.con, r, subject),
            }
        access_before = subject["role"], subject.get("permissions")
        prior_admin = subject.get("admin")
        previous_wake = scheduler.wake_mode(r, subject)
        for k, v in d.items():
            if k == "seat":
                continue
            if k in ("role", "permissions"):
                allow(steward and (subject["owner"] != r["owner"] or owner))
                if k == "role" and v in ROLES:
                    subject[k] = v
                elif (
                    k == "permissions"
                    and isinstance(v, list)
                    and all(x in PERMISSIONS for x in v)
                ):
                    subject[k] = v
                else:
                    raise ValueError("席位职能或授权无效")
            elif k in ("admin", "draft", "wake", "name"):
                if k == "admin":
                    allow(not subject.get("agentId"), "请在大厅管理此 AI 的身份")
                allow(
                    manages(s, subject)
                    or (k == "name" and s["id"] == subject["id"])
                    or (k == "draft" and can(s, "drafts"))
                )
                if k == "admin":
                    allow(active_user(self.con, v), "管理员账户必须处于启用状态")
                    if not any(
                        human(x) and x["owner"] == v for x in r["seats"].values()
                    ):
                        raise ValueError("管理员必须是房间内的人类用户")
                    if subject["admin"] == v:
                        continue
                    _handover_legacy(self.con, r, subject, v)
                elif k == "draft" and type(v) is bool:
                    subject[k] = v
                elif k == "name":
                    subject[k] = string(v, "名称", 80)
                elif k == "wake" and v in ("mention", "free", "manual", "host"):
                    subject[k] = v
                    subject["_wakeExplicit"] = True
                else:
                    raise ValueError("席位设置无效")
            else:
                raise ValueError("不支持的席位设置")
        if subject["kind"] == "ai":
            if subject["wake"] == "host" and (subject["role"] != "kp" or r.get("kind") == "lounge"):
                if "wake" in d:
                    raise ValueError("自动主持仅适用于战役中的主 KP/DM")
                subject["wake"] = "mention"
                subject.pop("_wakeExplicit", None)
            subject["wake"] = scheduler.wake_mode(r, subject)
            if previous_wake == "host" and subject["wake"] != "host":
                scheduler.maintain(r)
        if (
            human(subject)
            and access_before != (subject["role"], subject.get("permissions"))
            and (runtime := getattr(self.con, "runtime", None))
        ):
            runtime.cancel_move_mentions(
                r["id"],
                sender_id=subject["id"],
                can_send=lambda channel: channel_access(r, subject, channel, write=True),
            )
        if access_before != (subject["role"], subject.get("permissions")) or prior_admin != subject.get("admin"):
            import encounter_runtime

            encounter_runtime.authority_changed(r, subject["id"], self.emit)
        return {}
