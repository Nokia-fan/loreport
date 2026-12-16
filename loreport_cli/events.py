"""Read human projections, follow revisions and export authorized transcripts."""
import argparse
from collections import Counter
from datetime import datetime, timedelta, timezone
import hashlib
import html
import json
import math
import re
import sys
import time

from .common import atomic_write, optional_room, select
from .errors import CLIError


def iso(ms):
    return datetime.fromtimestamp(ms / 1000, timezone.utc).isoformat(timespec="milliseconds")


def instant(raw):
    try:
        value = float(raw)
    except ValueError:
        try:
            value = datetime.fromisoformat(raw.replace("Z", "+00:00"))
            if value.tzinfo is None:
                value = value.replace(tzinfo=timezone.utc)
            return (value - datetime(1970, 1, 1, tzinfo=timezone.utc)) // timedelta(milliseconds=1)
        except (ValueError, OverflowError, OSError) as exc:
            raise argparse.ArgumentTypeError("需要 ISO 时间或 Unix 时间戳") from exc
    if not math.isfinite(value) or abs(value) >= 1e15:
        raise argparse.ArgumentTypeError("无效 Unix 时间戳")
    return int(value * 1000 if abs(value) < 1e11 else value)


def split_asides(text):
    # Same pairing and unmatched-tail semantics as server.prose_only.
    prose, aside, pending, stack = [], [], [], []
    for char in text:
        if char in ("(", "（"):
            pending.append(char)
            stack.append(")" if char == "(" else "）")
        elif stack:
            pending.append(char)
            if char == stack[-1]:
                stack.pop()
                if not stack:
                    aside.append("".join(pending)[1:-1])
                    pending.clear()
        else:
            prose.append(char)
    return "".join(prose + pending).strip(), aside


def channels(values, threads=None):
    chosen = {channel for group in (values or []) for channel in group.split(",")}
    resolved = set()
    for channel in chosen:
        if channel in ("ic", "ooc", "system", "all"):
            resolved.add(channel)
            continue
        if not channel.startswith("dm/") or not channel[3:]:
            raise CLIError("频道应为 ic、ooc、system、all 或 dm/<线程ID或名称>", 2)
        ref = channel[3:]
        if threads is None:
            resolved.add(channel)
        elif re.fullmatch(r"[0-9a-f]+", ref) and not any(t["id"] == ref or t.get("name") == ref for t in threads):
            resolved.add(channel)
        else:
            resolved.add("dm/" + select(threads, ref, "私聊")["id"])
    return resolved


def filtered(ctx, view, a, *, public=False):
    chosen = channels(a.channel, view["threads"])
    speaker = ctx.seat(view, a.seat) if a.seat else None
    if a.from_id is not None and a.to_id is not None and a.from_id > a.to_id:
        raise CLIError("起始事件 ID 晚于结束 ID", 2)
    if a.after is not None and a.before is not None and a.after > a.before:
        raise CLIError("起始时间晚于结束时间", 2)
    story = getattr(a, "mode", None) == "story"
    items = []
    # The human snapshot iterates the whole authorized DB stream in one response.
    # The bridge's next cursor belongs to another identity and protocol.
    for event in view["events"]:
        ch = event["channel"]
        if (story or public) and (event.get("hidden") or "knowers" in event or ch not in {"ic", "ooc", "system"}):
            continue
        if (story and ch != "ic") or (ch == "system" and not a.include_system):
            continue
        if chosen and "all" not in chosen and ch not in chosen:
            continue
        if speaker and event.get("seat") != speaker:
            continue
        if a.from_id is not None and event["id"] < a.from_id or a.to_id is not None and event["id"] > a.to_id:
            continue
        if a.after is not None and event["at"] < a.after or a.before is not None and event["at"] > a.before:
            continue
        raw_text = event.get("text") or ""
        text, asides = split_asides(raw_text)
        has_atts = bool(event.get("attachments")) and not event.get("hidden")
        if story and not text and not has_atts:
            continue
        items.append(dict(event, text=text if story else raw_text, aside=[] if story else asides))
    return items


def history(ctx, a):
    if a.limit is not None and a.limit < 0:
        raise CLIError("--limit 需要非负整数", 2)
    items = filtered(ctx, ctx.view(a.room_arg), a)
    if a.all:
        return items
    limit = 100 if a.limit is None else a.limit
    return items[-limit:] if limit else []


def md_text(value):
    return re.sub(r"([\\\x60*_{}\[\]()#+.!|>~-])", r"\\\1", html.escape(str(value), quote=False))


def _attachment_summary(item):
    atts = item.get("attachments")
    if item.get("hidden") or not isinstance(atts, list) or not atts:
        return ""
    labels = [
        str(att.get("name") or att.get("id") or "image")
        for att in atts
        if isinstance(att, dict)
    ]
    if not labels:
        return ""
    return f"[图片×{len(labels)}: {', '.join(labels)}]"


def render_text(view, events, fmt, a):
    now = datetime.now(timezone.utc).isoformat(timespec="seconds")
    rule = view["settings"].get("rule") or view["ruleset"]
    if fmt == "md":
        lines = ["# " + md_text(view["name"]), "", f"规则　{md_text(rule)}", "", f"导出时间　{now}", ""]
    else:
        lines = []
    for item in events:
        parts = []
        if a.timestamps:
            parts.append(iso(item["at"]))
        if a.channels:
            parts.append(item["channel"])
        if a.identities:
            parts.append(item["identity"])
        label = " · ".join(parts)
        if item.get("hidden"):
            body = "〔已隐藏〕"
        else:
            raw_body = item.get("text") or ""
            att_tag = _attachment_summary(item)
            body = f"{raw_body}\n{att_tag}".strip() if att_tag else raw_body
        if fmt == "md":
            if label:
                lines.extend(["**" + md_text(label) + "**", ""])
            lines.extend("> " + md_text(line) for line in (body.splitlines() or [""]))
            lines.append("")
        else:
            lines.append((label + "　" if label else "") + body)
    return "\n".join(lines).rstrip() + ("\n" if lines else "")


def filtered_html(view, events):
    pieces = ['<!doctype html><html lang="zh-CN"><meta charset="utf-8"><title>',
              html.escape(view["name"]), ' · 战报</title><style>body{max-width:48em;margin:3em auto}'
              'article{border-top:1px solid #ccc}p{white-space:pre-wrap}</style><h1>',
              html.escape(view["name"]), "</h1>"]
    for event in events:
        color = int(hashlib.sha256(event["seat"].encode()).hexdigest()[:4], 16) % 360
        raw_body = event.get("text") or ""
        att_tag = _attachment_summary(event)
        body = f"{raw_body}\n{att_tag}".strip() if att_tag else raw_body
        pieces.extend([f'<article><b style="color:hsl({color} 42% 34%)">', html.escape(event["identity"]),
                       "</b> <small>", html.escape(event["channel"].upper()), "</small><p>",
                       html.escape(body), "</p></article>"])
    return "".join(pieces) + "</html>"


def stats(events):
    counted = [e for e in events if not e.get("hidden")]
    speeches = [e for e in counted if e["channel"] != "system"]
    at = [e["at"] for e in counted]
    return {"count": len(counted), "speechCount": len(speeches), "systemCount": len(counted) - len(speeches),
            "byIdentity": dict(Counter(e["identity"] for e in speeches)),
            "bySeat": dict(Counter(e["seat"] for e in speeches)),
            "firstAt": min(at, default=None), "lastAt": max(at, default=None)}


def export(ctx, a):
    rid = ctx.room_id(a.room_arg)
    constrained = any(v is not None for v in (a.seat, a.from_id, a.to_id, a.after, a.before))
    selected = channels(a.channel)
    chosen = set() if "all" in selected else selected
    authoritative = a.format == "html" and not (constrained or chosen or not a.include_system)
    events = []
    if not authoritative or a.stats:
        view = ctx.client.get(f"/api/rooms/{rid}")
        events = filtered(ctx, view, a, public=a.format == "html")
    if authoritative:
        for _ in range(3):
            content = ctx.client.get_bytes(f"/api/rooms/{rid}/export", {"mode": a.mode}).decode("utf-8")
            if not a.stats:
                break
            # A live table may change between the HTML and the statistics read.
            changed = ctx.client.get(f"/api/rooms/{rid}", {"after": view["revision"], "wait": 0})
            if changed.get("unchanged"):
                break
            view = ctx.client.get(f"/api/rooms/{rid}")
            events = filtered(ctx, view, a, public=True)
        else:
            raise CLIError("房间持续变更，无法生成与 HTML 同版本的统计，请重试")
    elif a.format == "html":
        content = filtered_html(view, events)
    elif a.format == "json":
        content = json.dumps(events, ensure_ascii=False, indent=2) + "\n"
    elif a.format == "jsonl":
        content = "".join(json.dumps(e, ensure_ascii=False) + "\n" for e in events)
    else:
        content = render_text(view, events, a.format, a)
    totals = stats(events) if a.stats else None
    if a.out:
        atomic_write(a.out, content.encode("utf-8"))
        return {"path": a.out, **({"stats": totals} if totals is not None else {})}
    if totals is not None:
        print(json.dumps(totals, ensure_ascii=False), file=sys.stderr)
    if ctx.options.json:
        return events if a.format in ("json", "jsonl") else content
    sys.stdout.write(content)
    return None


def watch(ctx, a):
    rid = ctx.room_id(a.room_arg)
    cursor = a.since
    if cursor is not None and cursor < 0:
        raise CLIError("--since 需要非负房间版本", 2)
    channel_specs = a.channel or ["all"]
    raw = channels(channel_specs)
    chosen = None if any(ch.startswith("dm/") for ch in raw) else raw
    previous = None
    failures = 0
    while True:
        wait = 0 if a.once else min(15, ctx.options.timeout / 2)
        query = {"after": cursor, "wait": wait} if cursor is not None else None
        try:
            view = ctx.client.get(f"/api/rooms/{rid}", query)
        except CLIError as exc:
            if not exc.retryable or a.once or failures >= 3:
                raise
            # Reconnect from a new authorized projection, including permission
            # changes made while the network was down.
            time.sleep(0.25 * (2 ** failures))
            failures += 1
            cursor, previous = None, None
            continue
        failures = 0
        if view.get("unchanged"):
            if a.once:
                ctx.emit({"type": "unchanged", "revision": cursor, "events": []})
        else:
            if chosen is None:
                chosen = channels(channel_specs, view["threads"])
            all_channels = "all" in chosen
            events = [e for e in view["events"] if all_channels or e["channel"] in chosen]
            # Private terminal results are retrieved explicitly by control --wait.
            if all_channels:
                state = {k: v for k, v in view.items() if k not in ("events", "eventsDelta", "controls")}
            else:
                state = {k: view[k] for k in ("id", "name", "kind", "ruleset", "archived", "siteArchived",
                                               "accessRevision", "settings", "seats")}
                state["drafts"] = [d for d in view["drafts"] if d["channel"] in chosen]
                state["activeScene"] = view["scenes"]["active"]
                state["combat"] = {k: view["game"].get(k) for k in ("mode", "round", "current")}
            full = not view.get("eventsDelta")
            if full or events or state != previous or a.once:
                ctx.emit({"type": "snapshot" if full else "delta", "revision": view["revision"],
                          "eventsDelta": not full, "events": events, "state": state})
            cursor = view["revision"]
            previous = state
        if a.once:
            return None


def filters(p):
    p.add_argument("--channel", nargs="+", action="extend", help="可重复或逗号分隔")
    p.add_argument("--seat")
    p.add_argument("--from-id", type=int)
    p.add_argument("--to-id", type=int)
    p.add_argument("--after", type=instant)
    p.add_argument("--before", type=instant)
    group = p.add_mutually_exclusive_group()
    group.add_argument("--no-system", dest="include_system", action="store_false")
    group.add_argument("--include-system", dest="include_system", action="store_true")
    p.set_defaults(include_system=True)


def register(add):
    p = add("room watch", watch, "长轮询当前席位的可见事件与房间状态")
    optional_room(p)
    p.add_argument("--since", type=int)
    p.add_argument("--channel", action="append", default=None, help="频道，默认 all，可逗号分隔或重复")
    p.add_argument("--once", action="store_true")
    p = add("chat history", history, "读取授权事件，默认最近 100 条")
    optional_room(p)
    filters(p)
    group = p.add_mutually_exclusive_group()
    group.add_argument("--limit", type=int)
    group.add_argument("--all", action="store_true")
    p = add("log export", export, "导出战报或本席完整记录")
    optional_room(p)
    filters(p)
    p.add_argument("--format", choices=("html", "md", "txt", "json", "jsonl"), default="md")
    p.add_argument("--mode", choices=("full", "story"), default="full")
    p.add_argument("--out")
    p.add_argument("--stats", action="store_true")
    for key in ("timestamps", "channels", "identities"):
        p.add_argument("--" + key, action=argparse.BooleanOptionalAction, default=True)
