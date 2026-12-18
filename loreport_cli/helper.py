"""Scoped, cookie-free client for a player's assistant."""

import argparse
import getpass
import http.client
import json
import os
from pathlib import Path
import re
import sys
import time
from urllib.parse import urlsplit
import uuid

from . import transport as private
from .errors import CLIError


ROLL_FIELDS = ("expression", "system", "modifier", "target", "bonus", "advantage", "visibility")


def _directory():
    override = os.environ.get("LOREPORT_HELPER_CONFIG_DIR")
    if override is not None:
        path = Path(override)
    elif os.name == "nt":
        path = Path(os.environ.get("APPDATA", "")) / "loreport-helper"
    else:
        path = Path.home() / ".config" / "loreport-helper"
    if not path.is_absolute() or ".." in path.parts or path == Path(path.anchor):
        raise CLIError(private.UNSAFE_PATH, 2)
    human = os.environ.get("LOREPORT_CONFIG_DIR")
    if path.name.casefold() == "loreport-cli" or (human and path == Path(human)):
        raise CLIError("请为助手指定独立的凭证目录", 2)
    if os.name == "nt" and (
        not re.fullmatch(r"[A-Za-z]:\\", path.anchor)
        or any(
            private._windows_reserved(p)
            or p.endswith((".", " "))
            or any(ord(c) < 32 or c in '<>:"|?*' for c in p)
            for p in path.parts[1:]
        )
    ):
        raise CLIError(private.UNSAFE_PATH, 2)
    return path


def _credential(name, new=None):
    path = _directory()
    with private._config_directory(path, os.name != "nt"), private._locked(path / private.LOCK_FILE):
        file = path / private.STATE_FILE
        state = private._load(file)
        profiles = state["profiles"]
        if profiles and state.get("kind") != "helper":
            raise CLIError("请为助手指定独立的凭证目录", 2)
        if new:
            origin, token, expires = new
            profiles[name] = {
                "origin": origin,
                "origins": {origin: {"helperToken": token, "expires": expires}},
            }
            state["kind"] = "helper"
            private._save(file, state)
            return
        if name not in profiles:
            raise CLIError("请先使用 pair 配对")
        profile = profiles[name]
        origin = profile["origin"]
        context = profile["origins"][origin]
        token, expires = context.get("helperToken"), context.get("expires")
        if not isinstance(token, str) or not private.TOKEN.fullmatch(token):
            raise CLIError("助手凭证无效")
        if type(expires) is not int or expires <= time.time() * 1000:
            raise CLIError("授权已过期，请重新配对")
        return origin, token


def _request(origin, endpoint, payload=None, token=None):
    url = urlsplit(origin)
    connection = http.client.HTTPSConnection if url.scheme == "https" else http.client.HTTPConnection
    client = connection(url.hostname, url.port, timeout=20)
    headers = {
        "Accept": "image/*" if endpoint.startswith("attachments/") else "application/json",
        "User-Agent": "Loreport-Helper/1.0",
    }
    if token:
        headers["Authorization"] = "Bearer " + token
    body = None
    if payload is not None:
        headers.update({"Origin": origin, "Content-Type": "application/json"})
        body = json.dumps(payload, allow_nan=False).encode()
    try:
        client.request("POST" if body else "GET", "/api/helper/" + endpoint, body, headers)
        with client.getresponse() as response:
            if response.status != 200:
                raise CLIError(f"助手请求失败（HTTP {response.status}）")
            raw = response.read(private.RESPONSE_LIMIT + 1)
            if len(raw) > private.RESPONSE_LIMIT:
                raise CLIError("响应过大")
            if endpoint.startswith("attachments/"):
                if response.headers.get_content_type() not in (
                    "image/png",
                    "image/jpeg",
                    "image/webp",
                    "image/gif",
                ):
                    raise CLIError("附件格式无效")
                return raw
            result = json.loads(raw)
            if not isinstance(result, dict):
                raise CLIError("服务器响应格式无效")
            if token and token in json.dumps(result):
                raise CLIError("响应包含凭证，已拒绝输出")
            return result
    finally:
        client.close()


def _action(args):
    command = args.command
    if command == "action":
        obj = json.load(sys.stdin)
        if not isinstance(obj, dict) or set(obj) != {"op", "data"}:
            raise CLIError("请输入仅含 op 和 data 的 JSON 对象", 2)
        op, data = obj["op"], obj["data"]
    elif command == "roll":
        op = "game.roll"
        data = {key: getattr(args, key) for key in ROLL_FIELDS if getattr(args, key) is not None}
    elif command == "end-turn":
        op, data = "game.end_turn", {}
    else:
        channel = "dm/" + args.thread if command == "dm" else "ic" if command == "say" else "ooc"
        text = sys.stdin.read() if args.stdin else args.text
        op, data = "chat.send", {"channel": channel, "text": text}
    if isinstance(data, dict):
        if op == "game.end_turn" and not data:
            return op, data
        if op == "game.roll" and set(data) <= set(ROLL_FIELDS):
            expr = data.get("expression")
            if (
                isinstance(expr, str)
                and "d" in expr.lower()
                and re.fullmatch(
                    r"[+-]?(?:[0-9]*[dD])?[0-9]+(?:[+-](?:[0-9]*[dD])?[0-9]+)*", expr.replace(" ", "")
                )
            ):
                return op, data
        if op == "chat.send" and set(data) <= {"channel", "text", "mentions"}:
            channel, text = data.get("channel"), data.get("text")
            if (
                isinstance(channel, str)
                and re.fullmatch(r"ic|ooc|dm/[A-Za-z0-9_-]+", channel)
                and isinstance(text, str)
                and text.strip()
            ):
                return op, data
    raise CLIError("助手仅支持文字发言、明确骰式和结束回合，请检查参数", 2)


def _parser():
    parser = argparse.ArgumentParser(
        description="幕间玩家助手，使用玩家授权的席位。配对码仅从标准输入读取。"
    )
    parser.add_argument("--profile", default="default", help="本机助手配置名")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("pair", help="输入一次性配对码").add_argument(
        "--server", required=True, help="服务器源地址"
    )
    sub.add_parser("read", help="读取授权范围、可用操作与席位视图")
    image = sub.add_parser("image", help="下载已授权的聊天图片")
    image.add_argument("attachment", help="消息附件 ID")
    image.add_argument("--out", required=True, help="新文件路径，不覆盖已有文件")
    for name, help_text in (
        ("say", "场内发言"),
        ("ooc", "场外发言"),
        ("dm", "在已有私聊中发言"),
        ("roll", "掷骰，如 2d6+3"),
        ("end-turn", "结束回合"),
        ("action", "提交 JSON 操作"),
    ):
        cmd = sub.add_parser(name, help=help_text, description=help_text)
        cmd.add_argument("--action-id", help="重试同一操作时沿用原 ID，新操作使用新 ID")
        if name == "action":
            cmd.add_argument(
                "--json",
                action="store_true",
                required=True,
                help="从标准输入读取含 op 和 data 的 JSON 对象",
            )
        elif name == "roll":
            cmd.add_argument("expression")
            cmd.add_argument("--system", choices=("generic", "coc", "dnd"))
            for key in ("modifier", "target", "bonus"):
                cmd.add_argument("--" + key, type=int)
            cmd.add_argument("--advantage", choices=("normal", "advantage", "disadvantage"))
            cmd.add_argument("--visibility", choices=("public", "self_gm"))
        elif name != "end-turn":
            if name == "dm":
                cmd.add_argument("thread", help="私聊线程 ID")
            source = cmd.add_mutually_exclusive_group(required=True)
            source.add_argument("text", nargs="?")
            source.add_argument("--stdin", action="store_true", help="从标准输入读取正文")
    return parser


def main(argv=None):
    for stream in (sys.stdin, sys.stdout, sys.stderr):
        if argv is None and hasattr(stream, "reconfigure") and not stream.isatty():
            stream.reconfigure(encoding="utf-8")
    args = _parser().parse_args(argv)
    action_id = None
    try:
        if not private.PROFILE_NAME.fullmatch(args.profile):
            raise CLIError("配置名称无效", 2)
        if args.command == "pair":
            origin = private._origin(args.server)
            code = (
                getpass.getpass("一次性配对码：") if sys.stdin.isatty() else sys.stdin.readline()
            ).strip()
            if not code:
                raise CLIError("请输入配对码", 2)
            result = _request(origin, "pair", {"code": code})
            token, expires = result.get("token"), result.get("expiresAt")
            if (
                not isinstance(token, str)
                or not private.TOKEN.fullmatch(token)
                or type(expires) is not int
                or expires <= time.time() * 1000
            ):
                raise CLIError("配对响应无效或已过期")
            _credential(args.profile, (origin, token, expires))
            output = {"paired": True, "expiresAt": expires}
        else:
            origin, token = _credential(args.profile)
            if args.command == "read":
                output = _request(origin, "read", token=token)
            elif args.command == "image":
                if not re.fullmatch(r"[0-9a-f]{24}", args.attachment):
                    raise CLIError("附件 ID 无效", 2)
                raw = _request(origin, "attachments/" + args.attachment, token=token)
                with open(args.out, "xb") as file:
                    file.write(raw)
                output = {"out": args.out, "size": len(raw)}
            else:
                op, data = _action(args)
                action_id = args.action_id if args.action_id is not None else uuid.uuid4().hex
                output = _request(origin, "action", {"id": action_id, "op": op, "data": data}, token)
                output["actionId"] = action_id
        print(json.dumps(output, ensure_ascii=False))
        return 0
    except (CLIError, OSError, http.client.HTTPException, ValueError, EOFError, RecursionError) as exc:
        error = {
            "error": str(exc) if isinstance(exc, CLIError) else "请检查输入、网络、凭证目录和服务器响应"
        }
        if action_id is not None:
            error.update(actionId=action_id, retry="请核对结果，重试同一操作时沿用 --action-id")
        print(json.dumps(error, ensure_ascii=False), file=sys.stderr)
        return exc.code if isinstance(exc, CLIError) else 1


if __name__ == "__main__":
    sys.exit(main())
