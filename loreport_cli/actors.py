"""Human management commands for seats, lobby agents and private receipts."""
import argparse
from pathlib import PurePosixPath, PureWindowsPath
import sys
import time

from .common import add_payload, optional_room, payload, select
from .errors import CLIError

ROLES = ("kp", "assistant", "pl", "observer")


def seats(ctx, a):
    view = ctx.view(a.room_arg)
    rid = view["id"]
    group, cmd = a.path.split()
    if cmd == "list":
        return view["seats"] if group == "seat" else view["drafts"]
    if group == "draft":
        data = {"id": a.draft, "approve": cmd == "approve"}
        if getattr(a, "text", None) is not None:
            data["text"] = a.text
        return ctx.action(rid, "ai.draft", data)
    if cmd in ("freeze", "unfreeze"):
        return ctx.action(rid, "room.settings", {"frozen": cmd == "freeze"})
    if cmd == "add":
        data = {"name": a.name, "role": a.role}
        if a.persona:
            data["persona"] = a.persona
        return ctx.action(rid, "seat.add", data)
    seat = select(view["seats"], a.seat, "席位")
    sid = seat["id"]
    if group == "ai":
        if seat["kind"] != "ai":
            raise CLIError("点名对象须为 AI 席位", 2)
        automatic = "ooc" if view["archived"] or view["kind"] == "lounge" else "ic"
        if a.channel is None or a.channel == automatic:
            return ctx.action(rid, "ai.wake", {"seat": sid})
        if a.channel not in ("ic", "ooc") and not a.channel.startswith("dm/"):
            raise CLIError("点名频道应为 ic、ooc 或 dm/<id>", 2)
        channel = a.channel
        if channel.startswith("dm/"):
            thread = select(view["threads"], channel[3:], "私聊")
            if sid not in thread["members"]:
                raise CLIError("所选私聊不含该 AI", 2)
            channel = "dm/" + thread["id"]
        return ctx.action(rid, "chat.send", {"channel": channel, "text": "请回应点名。", "mentions": [sid]})
    if cmd == "update":
        data = payload(a)
        for key in ("role", "name", "draft", "wake", "permissions"):
            if getattr(a, key) is not None:
                data[key] = getattr(a, key)
        if a.admin:
            humans = [s for s in view["seats"] if s["kind"] == "human"]
            data["admin"] = a.admin if any(s["owner"] == a.admin for s in humans) else select(humans, a.admin, "人类席位")["owner"]
        if not data:
            raise CLIError("请提供至少一个席位设置", 2)
    else:
        data = {}
    return ctx.action(rid, "seat." + cmd, dict(data, seat=sid))


def agents(ctx, a):
    cmd = a.path.split()[-1]
    url = "/api/agents"
    if cmd == "list":
        return ctx.client.get(url)
    if cmd == "create":
        if a.legacy_room or a.legacy_seat:
            if a.name or not (a.legacy_room and a.legacy_seat):
                raise CLIError("认领需要 --legacy-room、--legacy-seat，且不能另取名字", 2)
            view = ctx.view(a.legacy_room)
            data = {"legacyRoom": view["id"], "legacySeat": ctx.seat(view, a.legacy_seat)}
            ctx.confirm("认领旧席位并撤销旧接入授权")
        elif a.name:
            data = {"name": a.name}
        else:
            raise CLIError("请提供 AI 名称", 2)
        return ctx.post_idempotent(url, data)
    agent = select(ctx.client.get(url)["agents"], a.agent, "大厅 AI")
    prefix = url + "/" + agent["id"]
    if cmd == "pair":
        ctx.confirm("签发设备配对码")
        return ctx.post_idempotent(prefix + "/pair", {})
    if cmd == "disconnect":
        ctx.confirm("撤销 AI 设备授权和活动席位租约")
        return ctx.client.post(prefix + "/disconnect", {})
    dest = "lounge" if cmd == "unassign" else a.destination or ctx.options.room
    rid = dest if dest == "lounge" else ctx.room_id(dest)
    return ctx.client.post(prefix + "/room", {"room": rid, "role": getattr(a, "role", "pl")})


def control(ctx, a):
    _, kind, cmd = a.path.split()
    view = ctx.view()
    sid = ctx.seat(view, a.seat)
    rid = view["id"]
    operation = "persona.rollback" if cmd == "rollback" else kind + "." + cmd
    data = {"seat": sid, "operation": operation}
    if a.channel:
        data["channel"] = a.channel
    if cmd == "rollback":
        data["revision"] = a.revision
    elif cmd != "list":
        path = a.filepath
        if (not path or PureWindowsPath(path).drive or PureWindowsPath(path).root
                or ".." in PureWindowsPath(path).parts or ".." in PurePosixPath(path).parts
                or PurePosixPath(path).is_absolute()):
            raise CLIError("宿主文件须为白名单内的相对路径" if kind == "host" else "记忆文件须为相对路径", 2)
        data["path"] = path
    if cmd == "write":
        data["content"] = sys.stdin.read() if a.content_stdin else a.content
    response = ctx.action(rid, "control.request", data)
    if not a.wait:
        return response
    request = response.get("id")
    if not request:
        raise CLIError("当前席位无法读取该请求的回执")
    deadline = time.monotonic() + ctx.options.timeout
    cursor = None
    while True:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise CLIError(f"等待私密回执超时，请求 ID {request}")
        if cursor is not None:
            wait = min(15, remaining / 2)
            if wait < 0.05:
                time.sleep(remaining)
                raise CLIError(f"等待私密回执超时，请求 ID {request}")
            query = {"after": cursor, "wait": wait}
        else:
            query = None
        try:
            current = ctx.client.get(f"/api/rooms/{rid}", query, timeout=remaining)
        except CLIError as exc:
            if exc.code == 1:
                raise CLIError(f"未能读取私密回执，请求 ID {request}。{exc}", exc.code) from exc
            raise
        if current.get("unchanged"):
            continue
        record = next((c for c in current["controls"] if c["id"] == request and c["seat"] == sid
                       and c.get("actor") == view["me"]["owner"] and c.get("operation") == operation), None)
        if record is None or record["status"] == "cancelled":
            raise CLIError(f"私密请求已过期、取消或当前席位无权读取，ID {request}")
        if record["status"] == "done":
            return {"id": request, "seat": sid, "operation": operation, "status": "done", "result": record.get("result")}
        cursor = current["revision"]


def register(add):
    for group, names in (("seat", ("list","add","update","key","pair")),
                         ("ai", ("wake","freeze","unfreeze")), ("draft", ("list","approve","reject"))):
        for cmd in names:
            p = add(group + " " + cmd, seats, f"{group} {cmd}")
            optional_room(p)
            if group == "draft" and cmd != "list":
                p.add_argument("draft", metavar="DRAFT_ID")
                if cmd == "approve":
                    p.add_argument("--text")
            if cmd == "add":
                p.add_argument("name")
                p.add_argument("--role", choices=ROLES, default="pl")
                p.add_argument("--persona", help="公开本体标识")
            if cmd in ("update","pair","key","wake"):
                p.add_argument("seat")
            if cmd == "wake":
                p.add_argument("--channel", help="非默认频道用显式点名消息唤醒")
            if cmd == "update":
                add_payload(p)
                p.add_argument("--role", choices=ROLES)
                p.add_argument("--name")
                p.add_argument("--admin")
                p.add_argument("--permissions", nargs="*")
                p.add_argument("--draft", action=argparse.BooleanOptionalAction)
                p.add_argument("--wake", choices=("manual","mention","free","host"))
    for cmd in ("list","create","pair","assign","unassign","disconnect"):
        p = add("agent " + cmd, agents, "大厅 AI " + cmd)
        if cmd == "create":
            p.add_argument("name", nargs="?")
            p.add_argument("--legacy-room")
            p.add_argument("--legacy-seat")
        elif cmd != "list":
            p.add_argument("agent")
        if cmd == "assign":
            p.add_argument("destination", nargs="?", help="目标房间或 lounge")
            p.add_argument("--role", choices=ROLES, default="pl")
    for kind, names in (("host", ("read","write","delete")), ("memory", ("list","read","write","rollback"))):
        for cmd in names:
            p = add(f"control {kind} {cmd}", control, "请求目标桥接在授权范围内操作")
            p.add_argument("seat")
            p.add_argument("--channel")
            p.add_argument("--wait", action="store_true", help="等待本次请求的私密回执，最长 --timeout 秒")
            if cmd == "rollback":
                p.add_argument("--revision", required=True)
            elif cmd != "list":
                p.add_argument("--path", dest="filepath", required=True)
            if cmd == "write":
                group = p.add_mutually_exclusive_group(required=True)
                group.add_argument("--content")
                group.add_argument("--content-stdin", action="store_true")
