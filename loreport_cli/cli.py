"""Command line entry point. All room writes pass through Context.action."""
import argparse
import json
import math
import os
import re
import sys

from . import actors, events, gameplay, output, rooms
from .common import add_payload, atomic_write, optional_room, payload
from .context import Context, GROUPS, OPS, SENSITIVE, CONTROL_WRITES
from .errors import CLIError


class Parser(argparse.ArgumentParser):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, allow_abbrev=False, **kwargs)

    def _parse_optional(self, arg_string):
        # room.py uses token_urlsafe(12). A leading '-', '--' or '-h' is
        # part of a 16-character invite, even with options after it.
        if (self.get_default("path") == "room join"
                and re.fullmatch(r"-[A-Za-z0-9_-]{15}", arg_string)):
            return None
        return super()._parse_optional(arg_string)

    def error(self, message):
        # argparse's original diagnostic may contain a password pasted on argv.
        if message.startswith("the following arguments are required:"):
            message = "缺少参数：" + message.partition(":")[2].strip()
        else:
            message = "参数无法解析，使用 --help 查看本命令的语法"
        raise CLIError(message, 2)


def json_line(obj):
    return json.dumps(obj, ensure_ascii=False, allow_nan=False)


def globals_for(p):
    opts = p.add_argument_group("全局选项（可放在命令前后）")
    for name, kw in (
        ("server", {"metavar": "ORIGIN", "help": "服务地址，覆盖 LOREPORT_SERVER"}),
        ("profile", {"metavar": "NAME", "help": "隔离的配置名称"}),
        ("room", {"metavar": "ROOM", "help": "房间 ID 或唯一名称"}),
        ("timeout", {"type": float, "metavar": "SECONDS", "help": "HTTP 超时和控制回执等待时限"}),
        ("action-id", {"metavar": "ID", "help": "同一写入重试时复用的唯一 ID"}),
        ("json", {"action": "store_true", "help": "机器输出；watch 为 NDJSON"}),
        ("yes", {"action": "store_true", "help": "明确确认本命令的高敏操作"}),
    ):
        opts.add_argument("--" + name, default=argparse.SUPPRESS, **kw)


def action(ctx, a):
    return ctx.action(ctx.room_id(a.room_arg), a.op, payload(a))


def audio_download(ctx, a):
    rid = ctx.room_id()
    if not re.fullmatch(r"[0-9a-f]{64}", a.sha256):
        raise CLIError("音频资源须为当前房间的 SHA-256 ID", 2)
    body = ctx.client.get_bytes(f"/api/rooms/{rid}/audio/{a.sha256}")
    atomic_write(a.out, body)
    return {"path": a.out, "bytes": len(body)}


def attachment_download(ctx, a):
    rid = ctx.room_id()
    if not re.fullmatch(r"[0-9a-f]{24}", a.attachment_id):
        raise CLIError("图片附件 ID 须为 24 位十六进制字符", 2)
    query = {"variant": a.variant} if a.variant and a.variant != "orig" else None
    body = ctx.client.get_bytes(f"/api/rooms/{rid}/attachments/{a.attachment_id}", query)
    atomic_write(a.out, body)
    return {"path": a.out, "bytes": len(body), "attachmentId": a.attachment_id}


def parser():
    root = Parser(prog="loreport", description="幕间人类席位命令行")
    globals_for(root)
    nodes = {"": root}
    subcommands = {}
    commands = {}

    def add(path, handler, summary):
        parent = ""
        for word in path.split():
            child = (parent + " " + word).strip()
            if child not in nodes:
                if parent not in subcommands:
                    subcommands[parent] = nodes[parent].add_subparsers(required=True)
                nodes[child] = subcommands[parent].add_parser(word, help=summary if child == path else word)
                globals_for(nodes[child])
            parent = child
        if path in commands:
            raise RuntimeError("duplicate command: " + path)
        p = nodes[path]
        p.set_defaults(handler=handler, path=path)
        commands[path] = summary
        return p

    rooms.register(add)
    actors.register(add)
    events.register(add)
    gameplay.register(add)
    p = add("audio download", audio_download, "下载房间音频")
    p.add_argument("sha256")
    p.add_argument("--out", required=True)
    p = add("attachment download", attachment_download, "下载授权的聊天图片附件")
    p.add_argument("attachment_id")
    p.add_argument("--out", required=True)
    p.add_argument("--variant", choices=("orig", "thumb"), default="orig")
    p = add("action", action, "按现有协议提交人类房间动作")
    optional_room(p)
    p.add_argument("op")
    add_payload(p)
    add("ops", None, "查看命令与完整人类动作清单")
    return root, commands, nodes


def emit(obj, machine, command=""):
    if machine:
        print(json_line(obj), flush=True)
    else:
        output.show(command, obj)


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    options_argv = argv[:argv.index("--")] if "--" in argv else argv
    machine = "--json" in options_argv
    try:
        root, commands, nodes = parser()
        if machine:
            # Resolve the same command parser argparse would use, without leaking
            # other user-supplied arguments or writing plain text to stdout.
            parts = []
            skip = False
            wants_help = False
            for token in options_argv:
                if skip:
                    skip = False
                elif token in ("--profile", "--server", "--room", "--timeout", "--action-id"):
                    skip = True
                elif token in ("--help", "-h"):
                    wants_help = True
                    break
                elif " ".join([*parts, token]) in nodes:
                    parts.append(token)
            if wants_help:
                emit({"help": nodes[" ".join(parts)].format_help()}, True)
                return 0
        ns = root.parse_args(argv)
        ns.room_explicit = hasattr(ns, "room")
        defaults = {"profile": os.environ.get("LOREPORT_PROFILE", "default"), "server": None,
                    "room": os.environ.get("LOREPORT_ROOM"), "action_id": None,
                    "timeout": os.environ.get("LOREPORT_TIMEOUT", 30), "yes": False, "json": False}
        for key, value in defaults.items():
            if not hasattr(ns, key):
                setattr(ns, key, value)
        try:
            ns.timeout = float(ns.timeout)
            if not math.isfinite(ns.timeout) or ns.timeout <= 0:
                raise ValueError()
        except ValueError as exc:
            raise CLIError("--timeout 需要正的有限秒数", 2) from exc
        if ns.action_id is not None and not 0 < len(ns.action_id.strip()) <= 200:
            raise CLIError("--action-id 需要 1 至 200 个字符", 2)
        machine = ns.json
        if ns.path == "ops":
            result = {"commands": sorted(commands), "ops": sorted(OPS),
                      "categories": {group: [group + "." + name for name in names.split()]
                                     for group, names in GROUPS.items()},
                      "requiresConfirmation": sorted(SENSITIVE), "controlWrites": sorted(CONTROL_WRITES),
                      "conditionalConfirmation": {"seat.update": ["admin", "permissions", "role"],
                                                  "game.macro": {"delete": True},
                                                  "game.card_import": {"replace": True},
                                                  "control.request": {"operation": sorted(CONTROL_WRITES)}}}
        else:
            ctx = Context(ns)
            ctx.emit = lambda obj: emit(obj, machine, ns.path)
            result = ns.handler(ctx, ns)
        if result is not None:
            emit(result, machine, ns.path)
        return 0
    except CLIError as exc:
        print(json_line({"error": str(exc), "code": exc.code}) if machine else str(exc), file=sys.stderr)
        return exc.code
    except (EOFError, UnicodeError, OSError) as exc:
        if isinstance(exc, BrokenPipeError):
            return 0
        message = "输入或输出失败"
        print(json_line({"error": message, "code": 1}) if machine else message, file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        return 0
