"""Bounded external turn views. The local wake transport keeps its own projection."""

from . import client, media, story
from . import wake_transports as wake

DEFAULT_HISTORY = 12
MAX_HISTORY = 64
NOTEBOOKS = (
    ("persona", "growth"),
    ("campaign", "facts"),
    ("shared_persona", "public_memories"),
)
SEAT_FIELDS = ("id", "name", "role", "kind", "status", "permissions", "draft")
EVENT_FIELDS = (
    "id",
    "channel",
    "kind",
    "seat",
    "name",
    "speakerId",
    "identity",
    "portrayal",
    "combatRoll",
    "text",
    "knowers",
    "at",
    "time",
)


def options(args):
    history = args.get("history", DEFAULT_HISTORY)
    if type(history) is not int or not 0 <= history <= MAX_HISTORY:
        raise ValueError(f"history must be an integer from 0 to {MAX_HISTORY}")
    detail = args.get("detail", False)
    if type(detail) is not bool:
        raise ValueError("detail must be a boolean")
    return history, detail


def _scope(job, snapshot):
    channel = job.get("channel", "")
    event = job.get("event") or {}
    if not isinstance(channel, str) or not isinstance(event, dict):
        raise ValueError("invalid turn source")
    if event.get("channel", channel) != channel:
        raise ValueError("turn channel mismatch")
    if channel.startswith("terminal/"):
        me = snapshot.get("me")
        seat = me.get("id") if isinstance(me, dict) else None
        # Runtime messages have no job.seat. event.seat is the human sender.
        if (
            not isinstance(seat, str)
            or not seat
            or channel != "terminal/" + seat
            or job.get("seat", seat) != seat
        ):
            raise ValueError("terminal channel does not match the current seat")
    if channel.startswith("control/"):
        raise ValueError("control records are not turns")
    audience = None
    if channel.startswith("dm/"):
        try:
            audience = wake._thread_audience(channel, snapshot, event)
        except (wake.WakeTransportError, TypeError, KeyError, AttributeError):
            raise ValueError("private turn audience changed") from None
        if job.get("seat") and job["seat"] not in audience:
            raise ValueError("private turn seat is not a recipient")
    if channel in ("ic", "ooc") or audience is not None:
        if not wake._safe_event(dict(event, channel=channel), channel, audience):
            raise ValueError("turn source is not visible to the channel")
    return channel, audience


def validate_memory(job, context, memory):
    """Check before MCP queueing and again on the refreshed view at commit."""
    if memory is None or not job.get("channel"):
        return
    snapshot = context.get("snapshot", {})
    channel, audience = _scope(job, snapshot)
    if channel.startswith("terminal/"):
        raise ValueError("terminal turns cannot persist memory")
    trigger = {"channel": channel, **(job.get("event") or {})}
    batch = (
        [
            e
            for e in job.get("hostBatch", [])
            if channel == "ic"
            and isinstance(e, dict)
            and e.get("id") is not None
            and e.get("channel") == "ic"
            and e.get("kind") == "human"
            and e.get("audience") is None
            and not e.get("acl")
            and not e.get("hidden")
        ]
        if isinstance(job.get("hostBatch"), list)
        else []
    )
    # A refreshed source supersedes the trigger or batch if its visibility has changed.
    sources = {
        str(e["id"]): e
        for e in [*batch, trigger, *snapshot.get("events", [])]
        if isinstance(e, dict) and e.get("id") is not None
    }
    allowed = {
        key
        for key, e in sources.items()
        if wake._safe_event(e, channel, audience)
        and (audience is None or e.get("channel") == channel)
    }
    if audience is None and (bound := story.scope(snapshot, job)):
        material = context.get("_story")
        digest = (
            material.get("digest")
            if isinstance(material, dict) and material.get("scope") == bound
            else None
        )
        story_ids = story.cited_ids(digest, job.get("action_receipts", []), bound=bound)
        # If an event is in the current window, its visibility in `sources` is authoritative.
        allowed.update(eid for eid in story_ids if eid not in sources)
    if not isinstance(memory, dict):
        raise ValueError("invalid memory proposal")
    for entries in memory.values():
        if not isinstance(entries, list) or any(
            not isinstance(entry, dict) or str(entry.get("event")) not in allowed
            for entry in entries
        ):
            raise ValueError("memory source outside turn audience")


def _matches_source(entry, field, event):
    source = entry["source"]
    if (
        not event
        or event.get("hidden")
        or source.get("channel", event.get("channel")) != event.get("channel")
    ):
        return False
    if not client.same_knowers(entry.get("knowers"), event.get("knowers")):
        return False
    if "fingerprint" in source and not client.matches_fingerprint(entry, event):
        return False
    if field == "public_memories":
        return (
            event.get("channel") in ("ic", "ooc")
            and isinstance(event.get("text"), str)
            and entry["text"] == event["text"][:500]
        )
    return True


def verified_sources(context, full):
    """Only carry provenance for verified notes outside the local event window."""
    snapshot = context["snapshot"]
    retained = {str(e.get("id")) for e in snapshot["events"]}
    sources = {}
    for name, field in NOTEBOOKS:
        book = context.get(name)
        entries = book.get(field) if isinstance(book, dict) else None
        for entry in entries if isinstance(entries, list) else ():
            source = entry.get("source") if isinstance(entry, dict) else None
            if not isinstance(source, dict) or not source.get("fingerprint"):
                continue
            event_id = str(source.get("event"))
            if event_id in retained or source.get(
                "room", snapshot.get("id")
            ) != snapshot.get("id"):
                continue
            event = full.get(event_id)
            if not isinstance(entry.get("text"), str) or not _matches_source(
                entry, field, event
            ):
                continue
            # The digest covers the exact text, citation, recipients and book.
            # The proof contains no historical message body.
            sources[client.archive_hash([field, entry])] = wake._fields(
                event, ("id", "channel", "knowers")
            )
    return sources


def _notebook(
    book,
    field,
    snapshot,
    visible,
    trigger,
    detail,
    verified,
    *,
    notes_limit=None,
    entries_limit=None,
    entries_budget=None,
):
    """Keep authored notes and only sourced facts with a compatible audience."""
    result = {}
    if isinstance(book.get("notes"), str):
        limit = notes_limit if notes_limit is not None else (8192 if detail else 600)
        notes = book["notes"]
        result["notes"] = notes[:limit]
        if len(notes) > limit:
            result["notesTruncated"] = True
    if field not in book:
        return result
    selected = []
    remaining = (
        entries_budget
        if entries_budget is not None
        else (16000 if detail else 2000)
    )
    max_entries = (
        entries_limit if entries_limit is not None else (20 if detail else 4)
    )
    for entry in reversed(book[field] if isinstance(book[field], list) else []):
        if not isinstance(entry, dict) or not isinstance(entry.get("text"), str):
            continue
        source = entry.get("source")
        if not isinstance(source, dict) or source.get("event") is None:
            continue
        if source.get("room", snapshot.get("id")) != snapshot.get("id"):
            # Only public memories from other rooms may cross campaign boundaries.
            if (
                snapshot.get("me", {}).get("role") == "kp"
                or field != "public_memories"
                or not source.get("room")
                or entry.get("knowers") != "public"
                or source.get("channel") not in ("ic", "ooc")
            ):
                continue
        else:
            known = visible.get(str(source["event"]))
            if known is not None:
                if known is trigger or not _matches_source(entry, field, known):
                    continue
            elif (
                not source.get("fingerprint")
                or client.archive_hash([field, entry]) not in verified
            ):
                continue
        item = {
            "text": entry["text"],
            "source": wake._fields(source, ("room", "roomName", "event", "channel")),
        }
        size = len(wake._encode(item))
        if size <= remaining:
            selected.append(item)
            remaining -= size
        if len(selected) == max_entries:
            break
    result[field] = list(reversed(selected))
    return result


def _roll_visible(roll, audience, *, me=None, seat=None):
    return wake._roll_visible(roll, audience, me=me, seat=seat)


def _receipts(receipts, game, audience, detail, *, me=None, seat=None):
    """Retain each disposition; disclose roll values only to a proven audience."""
    rolls = {
        r["id"]
        for r in game.get("rolls", [])
        if "id" in r and _roll_visible(r, audience, me=me, seat=seat)
    }
    selected = []
    budget = 65536 if detail else 16384
    for receipt in receipts:
        if receipt.get("op") in client.LOOKUPS:
            continue
        row = wake._fields(receipt, ("index", "op", "ok", "error"))
        answer = receipt.get("result")
        if isinstance(answer, dict) and answer.get("staged") is True:
            row["result"] = {"staged": True}
        elif row.get("op") == "game.roll" and isinstance(answer, dict):
            if answer.get("id") not in rolls:
                if limited := wake._fields(answer, ("accepted", "omitted")):
                    row["result"] = limited
            else:
                row["result"] = wake._fields(
                    answer, ("id", "total", "result", "expression")
                )
        elif row.get("op") == "game.review" and isinstance(answer, dict) and len(wake._encode(answer)) <= 2000:
            # Keep the disposition even if unrelated actions consumed the budget.
            row["result"] = wake._fields(answer, ("id", "approve", "requested", "processed", "failed", "skipped"))
        elif answer is not None:
            size = len(wake._encode(answer))
            if size <= budget:
                row["result"] = answer
                budget -= size
            else:
                row["result"] = {"omitted": "turn size limit"}
        selected.append(row)
    return selected


def _game(game, seat, detail, audience, *, me=None, focus=(), defer_archives=()):
    combat_gm = wake._has_perm(me, "combat")
    result = wake._fields(
        game, ("mode", "round", "current", "ended", "collecting", "reaction", "proxy")
    )
    result["initiative"] = [
        wake._fields(
            unit, ("id", "seat", "controller", "name", "score", "active", "hidden")
        )
        for unit in game.get("initiative", [])
        if combat_gm or not unit.get("hidden")
    ]
    if not combat_gm and any(
        u.get("hidden") and u.get("id") == game.get("current")
        for u in game.get("initiative", [])
    ):
        result.pop("current", None)
        result.pop("proxy", None)
    result["cards"] = []
    remaining = 48000 if detail else 8000
    cards_gm = wake._has_perm(me, "cards", "npc")
    # Keep battle status and resource shortcuts ahead of large archives.
    for card in sorted(game.get("cards", []), key=lambda c: c.get("seat") != seat):
        if card.get("hidden") and not cards_gm:
            continue
        row = wake._fields(
            card, ("id", "seat", "name", "npc", "hp", "hpMax", "condition")
        )
        fields = ["statuses"]
        if detail or card.get("seat") == seat:
            fields.extend(("resources", "core", "resourceKeys", "appearance"))
        if detail and card.get("id") not in defer_archives:
            fields.append("archive")
        for field in fields:
            if field not in card:
                continue
            size = len(wake._encode(card[field]))
            if size <= remaining:
                row[field] = card[field]
                remaining -= size
            else:
                row.setdefault("omitted", []).append(field)
        result["cards"].append(row)
    if detail and "macros" in game and len(wake._encode(game["macros"])) <= 16000:
        result["macros"] = game["macros"]
    if isinstance(game.get("requests"), list):
        budget = 16000 if detail else 4000
        if wake._has_perm(me, "cards") and any(
            isinstance(r, dict) and r.get("status") == "pending" for r in game["requests"]
        ):
            budget = 600 * 1024 if detail else wake.REVIEW_BYTES
        relevant = wake._select_requests(
            game["requests"], me, seat, limit=50 if detail else 10, budget=budget, focus=focus
        )
        if relevant:
            result["requests"] = relevant
    result["rolls"] = [
        wake._fields(roll, ("id", "seat", "label", "expression", "total", "result"))
        for roll in game.get("rolls", [])
        if _roll_visible(roll, audience, me=me, seat=seat)
    ][-(12 if detail else 3) :]
    return result


def background(
    context,
    job,
    *,
    detail=False,
    include_notes=True,
    notes_limit=None,
    entries_limit=None,
    entries_budget=None,
):
    """The only model-facing projection of master identity and long-term notes."""
    snapshot = context.get("snapshot", {})
    channel, audience = _scope(job, snapshot)
    event = job.get("event") or {}
    compact = {}
    master = context.get("master_card")
    if isinstance(master, dict):
        card = {
            field: master[field]
            for field in ("text", "warning")
            if isinstance(master.get(field), str)
        }
        if card:
            card["documents"] = master.get("documents") is True and "text" in card
            compact["master_card"] = card
    visible = {
        str(item["id"]): item
        for item in snapshot.get("events", [])
        if wake._safe_event(item, channel, audience) and item.get("id") is not None
    }
    trigger = visible.get(str(event.get("id")))
    if trigger and not wake._is_trigger_copy(
        trigger, channel, event.get("id"), job.get("text"), trigger_event=event
    ):
        trigger = None
    # Even a hidden or restricted event in the current window overrides
    # historical provenance. Apply this turn's audience to every older source.
    retained = {
        str(e.get("id")) for e in snapshot.get("events", []) if isinstance(e, dict)
    }
    verified = {
        digest
        for digest, origin in context.get("_memory_sources", {}).items()
        if wake._safe_event(origin, channel, audience)
        and str(origin.get("id")) not in retained
        and not (
            origin.get("id") == event.get("id") and origin.get("channel") == channel
        )
    }
    for name, field in NOTEBOOKS:
        if include_notes and isinstance(context.get(name), dict):
            compact[name] = _notebook(
                context[name],
                field,
                snapshot,
                visible,
                trigger,
                detail,
                verified,
                notes_limit=notes_limit,
                entries_limit=entries_limit,
                entries_budget=entries_budget,
            )
    return compact


def external_card(context, *, allow_host_read=True):
    """External consumers have their own permissions, never a new file grant."""
    card = context.get("master_card")
    if card and card.get("documents"):
        card.update(
            documents=False,
            warning=(
                "这里只提供主卡。附带资料需宿主已有只读权限和明确的目录，无法访问时请向玩家说明。"
                if allow_host_read
                else "QQ 共享会话只提供主卡，不能读取附档或调用工具。缺少资料时请向玩家说明。"
            ),
        )


def _project_event_fields(item, delivery_map=None, *, include_media_paths=False):
    reduced = wake._fields(item, EVENT_FIELDS)
    attachments = media.sanitize_event_attachments(
        item,
        delivery_by_key=delivery_map,
        include_paths=include_media_paths,
    )
    if attachments:
        reduced["attachments"] = attachments
    return reduced


def project(turn, args, *, local_documents=False, include_media_paths=True):
    """Return a fresh view; never mutate the authority used by next_wake or reply."""
    from . import encounter_guide, player_cards

    history, detail = options(args)
    if "job" not in turn:
        return turn
    if turn["job"].get("encounterRequest"):
        import json

        payload = json.loads(wake._prompt(turn, omit_trigger=True))
        payload.update(wake._fields(turn, ("key", "target")))
        payload["job"].update(wake._fields(turn["job"], ("expires", "wakeReason", "wakeBy")))
        return payload
    job = wake._fields(
        turn["job"],
        (
            "id",
            "seat",
            "channel",
            "text",
            "event",
            "step",
            "action_receipts",
            "expires",
            "wakeReason",
            "wakeBy",
            "decision",
        ),
    )
    context = turn.get("context", {})
    snapshot = context.get("snapshot", {})
    media_state = context.get("_media") if isinstance(context, dict) else None
    delivery_map = media.delivery_lookup(media_state)
    channel, audience = _scope(job, snapshot)
    event = job.get("event") or {}
    if "event" in job:
        job["event"] = _project_event_fields(
            event, delivery_map, include_media_paths=include_media_paths
        )
        if "text" in job and event.get("text") == job["text"]:
            job["event"].pop("text", None)
    view = wake._fields(
        snapshot,
        ("id", "name", "kind", "archived", "ruleset", "revision", "accessRevision"),
    )
    if "me" in snapshot:
        view["me"] = wake._fields(snapshot["me"], SEAT_FIELDS)
    if "seats" in snapshot:
        view["seats"] = [wake._fields(seat, SEAT_FIELDS) for seat in snapshot["seats"]]
    if "settings" in snapshot:
        view["settings"] = wake._fields(
            snapshot["settings"], ("rule", "ruleset", "listen", "approval")
        )
    if audience is not None:
        view["threads"] = [
            wake._fields(thread, ("id", "name", "members"))
            for thread in snapshot["threads"]
            if thread.get("id") == channel[3:]
        ]
    me = snapshot.get("me") if isinstance(snapshot.get("me"), dict) else None
    my_seat = job.get("seat") or (me.get("id") if me else None)
    wake.project_host_batch(turn["job"], snapshot, job)
    player = player_cards.own(snapshot, job)
    if "game" in snapshot:
        view["game"] = _game(
            snapshot["game"], my_seat, detail, audience, me=me, focus=wake._review_focus(snapshot, job),
            defer_archives=player,
        )
    if "action_receipts" in job:
        job["action_receipts"] = _receipts(
            job["action_receipts"],
            snapshot.get("game", {}),
            audience,
            detail,
            me=me,
            seat=my_seat,
        )
    if library := wake._library(snapshot, channel):
        view["library"] = library
        if "action_receipts" in job:
            job["action_receipts"].extend(
                wake._library_receipts(turn["job"]["action_receipts"], snapshot, library)
            )
    scene = wake._project_scene(
        snapshot.get("scenes"), me, budget=16000 if detail else 6000,
        visible_rolls=view.get("game", {}).get("rolls", ()),
    )
    if scene:
        view["scene"] = scene
    modules = wake._project_modules(
        snapshot.get("modules"),
        me,
        budget=24000 if detail else 8000,
        text_limit=4000 if detail else 1200,
    )
    if modules:
        view["modules"] = modules
    aliases = wake._project_npc_aliases(snapshot.get("npcAliases"), me)
    if aliases:
        view["npcAliases"] = aliases

    recent = []
    host = story.scope(snapshot, job)
    if host and "history" not in args:
        history = 100
    remaining = 96000 if history > DEFAULT_HISTORY else 24000
    for item in reversed(snapshot.get("events", [])):
        if host and item.get("channel") not in ("ic", "system"):
            continue
        if not wake._safe_event(item, channel, audience):
            continue
        if wake._is_trigger_copy(
            item, channel, event.get("id"), job.get("text"), trigger_event=event
        ):
            continue
        if len(recent) >= history:
            continue
        reduced = _project_event_fields(
            item, delivery_map, include_media_paths=include_media_paths
        )
        size = len(wake._encode(reduced))
        if size <= remaining:
            recent.append(reduced)
            remaining -= size
    if "events" in snapshot:
        view["events"] = list(reversed(recent))
    compact = {"snapshot": view} if "snapshot" in context else {}
    if turn["job"].get("combatHost") != "advance":
        compact.update(encounter_guide.build(snapshot, turn["job"]))
    if player:
        if previous := player_cards.previous(context, turn["job"]):
            compact["previousPlayerReceipts"] = previous
        player_cards.attach(snapshot, job, player, compact)
    if "action_receipts" in job and (player or encounter_guide.table_request(turn["job"])):
        job["action_receipts"].extend(player_cards.receipts(snapshot, turn["job"]))
    if host:
        material = story.attach(context, turn["job"], compact, job)
        if history and material:
            compact["story"] = material
    if "action_receipts" in job:
        job["action_receipts"].sort(key=wake._receipt_index)
    if "library" in view:
        compact["libraryGuide"] = (
            wake.FINAL_LIBRARY_GUIDE if job.get("step") == 2 else wake.LIBRARY_GUIDE
        )
        if previous := wake._previous_reads(context, job, snapshot):
            compact["previousLibraryReads"] = previous
    compact.update(
        background(context, job, detail=detail, include_notes=bool(history or detail))
    )
    if not local_documents:
        external_card(compact)
    result = wake._fields(turn, ("key", "target"))
    result.update(job=job, context=compact)
    if "hostBatch" in job:
        compact["hostGuide"] = wake.HOST_GUIDE
    if guide := wake.combat_instructions(result):
        compact["combatGuide"] = guide
    if guide := wake.tactical_instructions(result):
        compact["tacticalGuide"] = guide
        if assets := wake._tactical_assets(snapshot):
            view["tacticalAssets"] = assets
    if guide := wake.review_instructions(result):
        compact["reviewGuide"] = guide
    summary = media.public_delivery_summary(
        media_state, include_paths=include_media_paths
    )
    if summary is not None:
        result["_mediaDelivery"] = summary
    if channel.startswith("terminal/"):
        # Only these two verified envelopes may carry a terminal channel.
        # Keep recursive secret and control filtering intact everywhere else.
        job.pop("channel")
        event_channel = job.get("event", {}).pop("channel", None)
        clean = wake._game_material(result)
        clean["job"]["channel"] = channel
        if event_channel is not None:
            clean["job"]["event"]["channel"] = channel
        return clean
    return wake._game_material(result)
