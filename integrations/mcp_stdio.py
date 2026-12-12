"""MCP stdio endpoint for a single seat's local BYOH file exchange."""

import argparse
import json
import math
import os
import re
import stat
import sys
import tempfile
import time
from pathlib import Path

if not __package__:  # Also supported as python integrations/mcp_stdio.py.
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from bridge import client, persona, turn_context

VERSIONS = ("2025-11-25", "2025-06-18", "2025-03-26", "2024-11-05")
TURN_KEY = re.compile(r"[0-9a-f]{64}")
MEMORY_ENTRIES = {
    "type": "array",
    "maxItems": 20,
    "items": {
        "type": "object",
        "properties": {
            "text": {"type": "string", "minLength": 1, "maxLength": 4000},
            "event": {
                "type": ["string", "integer"],
                "description": "ID of a visible source event",
            },
        },
        "required": ["text", "event"],
        "additionalProperties": False,
    },
}
TOOLS = [
    {
        "name": "next_turn",
        "description": "Read the pending step. Use job.text, job.event.id and job.action_receipts. Re-read the same key with history or detail for more context.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "wait": {"type": "integer", "minimum": 0, "maximum": 30},
                "history": {
                    "type": "integer",
                    "minimum": 0,
                    "maximum": turn_context.MAX_HISTORY,
                    "default": turn_context.DEFAULT_HISTORY,
                    "description": "Prior events, excluding the trigger. Use 0 only when caught up. This also omits notebooks unless detail is true.",
                },
                "detail": {
                    "type": "boolean",
                    "default": False,
                    "description": "Expand notes and character details for this read.",
                },
                "key": {
                    "type": "string",
                    "pattern": "^[0-9a-f]{64}$",
                    "description": "Read only the step identified by this wake notification.",
                },
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "reply",
        "description": "Answer the active step by its returned key. Set continue to read the referee's results before your final reply.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "key": {"type": "string", "pattern": "^[0-9a-f]{64}$"},
                "text": {"type": "string", "minLength": 1, "maxLength": 16000},
                "intents": {
                    "type": "array",
                    "maxItems": 20,
                    "items": {
                        "type": "object",
                        "properties": {
                            "op": {"type": "string"},
                            "data": {"type": "object"},
                        },
                        "required": ["op", "data"],
                    },
                },
                "continue": {"type": "boolean"},
                "aside": {
                    "type": "string",
                    "maxLength": 1000,
                    "description": "Optional out-of-character remark rendered in parentheses",
                },
                "memory": {
                    "type": "object",
                    "properties": {
                        "campaign": MEMORY_ENTRIES,
                        "persona": MEMORY_ENTRIES,
                    },
                    "additionalProperties": False,
                },
            },
            "required": ["key", "text"],
            "additionalProperties": False,
        },
    },
]
STATUS_TOOL = {
    "name": "status",
    "description": "Check which room the lobby-paired Agent is serving and whether it is ready.",
    "inputSchema": {"type": "object", "additionalProperties": False},
}


def regular(path):
    try:
        info = path.lstat()
    except FileNotFoundError:
        return False
    reparse = getattr(info, "st_file_attributes", 0) & getattr(
        stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400
    )
    return stat.S_ISREG(info.st_mode) and not reparse and info.st_nlink == 1


def active(directory, *, require_live=False):
    manifest = directory / "active.json"
    try:
        document = (
            json.loads(manifest.read_text(encoding="utf-8"))
            if regular(manifest)
            else {}
        )
    except FileNotFoundError:
        document = {}
    if not isinstance(document, dict):
        raise ValueError("invalid active manifest")
    if require_live or "expires" in document:
        expires = document.get("expires")
        if (
            type(expires) not in (int, float)
            or expires <= time.time()
            or (type(expires) is float and not math.isfinite(expires))
        ):
            if require_live:
                raise ValueError(
                    "Bridge offline or not synchronized: no recent seat heartbeat."
                )
            return []
    keys = document.get("active", [])
    if not isinstance(keys, list):
        raise ValueError("invalid active manifest")
    return [k for k in keys if isinstance(k, str) and TURN_KEY.fullmatch(k)]


def turn_wait(args):
    if not isinstance(args, dict):
        raise ValueError("tool arguments must be an object")
    wait = args.get("wait", 0)
    if (
        type(wait) is not int
        or not 0 <= wait <= 30
        or set(args) - {"wait", "key", "history", "detail"}
    ):
        raise ValueError("wait must be an integer from 0 to 30")
    turn_context.options(args)
    if "key" in args and not valid_turn_key(args["key"]):
        raise ValueError("invalid turn key")
    return wait


def valid_turn_key(key):
    return isinstance(key, str) and TURN_KEY.fullmatch(key) is not None


def _source(directory, key):
    try:
        value = client.load_json(directory / (key + ".request.json"))
        if value is None:
            raise FileNotFoundError()
        if "sourceHash" not in value:
            return value  # Legacy single-room exchange or a minimal request.
        source = client.load_json(directory / ".authority" / (key + ".json"))
    except client.BridgeError as exc:
        raise ValueError("unsafe turn source") from exc
    if (
        isinstance(source, dict)
        and "job" not in source
        and str(value["job"].get("channel", "")).startswith("terminal/")
    ):
        # The same hash binds the live terminal envelope and the private context.
        source = dict(source, job=value["job"])
    if (
        not isinstance(source, dict)
        or client.archive_hash([key, source]) != value["sourceHash"]
    ):
        raise ValueError("turn source unavailable or changed")
    return source


def pending_turns(directory, *, require_live=False, key=None, skip=()):
    for pending in active(directory, require_live=require_live):
        if (key is not None and pending != key) or pending in skip:
            continue
        path = directory / (pending + ".request.json")
        response = directory / (pending + ".response.json")
        if not regular(path) or response.exists():
            continue
        try:
            value = _source(directory, pending)
        except FileNotFoundError:
            continue
        if (
            pending not in active(directory, require_live=require_live)
            or response.exists()
        ):
            continue
        yield {
            "key": pending,
            "job": value["job"],
            "context": value.get("context", {}),
        }


def eligible_wake(turn):
    job = turn.get("job")
    if not isinstance(job, dict):
        return False
    channel, expiry = job.get("channel"), job.get("expires")
    if not (
        isinstance(channel, str)
        and (channel in ("ic", "ooc") or channel.startswith("dm/"))
        and type(expiry) in (int, float)
        and time.time() < expiry < math.inf
    ):
        return False
    reason = job.get("wakeReason")
    actor = job.get("wakeBy")
    if reason == "manual":
        return actor == "human"
    if reason == "mention":
        return actor in ("human", "ai")
    if reason == "direct":
        return channel.startswith("dm/") and actor in ("human", "ai")
    if reason == "free":
        return actor in ("human", "ai")
    if reason == "turn":
        if channel != "ic" or actor not in ("human", "ai"):
            return False
        if job.get("decision") == "combat":
            return True
        context = turn.get("context")
        snapshot = context.get("snapshot") if isinstance(context, dict) else None
        game = snapshot.get("game") if isinstance(snapshot, dict) else None
        return isinstance(game, dict) and game.get("mode") == "combat"
    return False


def next_wake(directory, *, key=None, skip=()):
    return next(
        (
            turn
            for turn in pending_turns(directory, require_live=True, key=key, skip=skip)
            if eligible_wake(turn)
        ),
        None,
    )


def tool(directory, name, args, *, require_live=False):
    if not isinstance(args, dict):
        raise ValueError("tool arguments must be an object")
    if name == "next_turn":
        until = time.monotonic() + turn_wait(args)
        while True:
            turn = next(
                pending_turns(
                    directory, require_live=require_live, key=args.get("key")
                ),
                None,
            )
            if turn is not None:
                return turn_context.project(turn, args)
            if time.monotonic() >= until:
                return {"waiting": True}
            time.sleep(0.25)
    if name != "reply":
        raise ValueError("unknown tool")
    key = args.get("key")
    if not isinstance(key, str) or not TURN_KEY.fullmatch(key):
        raise ValueError("invalid turn key")
    req = directory / (key + ".request.json")
    dest = directory / (key + ".response.json")
    if key not in active(directory, require_live=require_live) or not regular(req):
        raise ValueError("turn not active")
    text = args.get("text")
    intents = args.get("intents", [])
    if (
        set(args) - {"key", "text", "intents", "memory", "continue", "aside"}
        or not isinstance(text, str)
        or not text.strip()
        or len(text) > 16000
        or not isinstance(intents, list)
        or len(intents) > 20
    ):
        raise ValueError("invalid response")
    if any(
        not isinstance(intent, dict)
        or not isinstance(intent.get("op"), str)
        or not isinstance(intent.get("data"), dict)
        for intent in intents
    ):
        raise ValueError("invalid intent")
    result = {"text": text, "intents": intents}
    if "aside" in args:
        if not isinstance(args["aside"], str) or len(args["aside"]) > 1000:
            raise ValueError("invalid out-of-character remark")
        try:
            client.render_speech(text, args["aside"])
        except client.BridgeError as exc:
            raise ValueError(str(exc)) from exc
        result["aside"] = args["aside"]
    if "continue" in args:
        if type(args["continue"]) is not bool:
            raise ValueError("continue must be a boolean")
        result["continue"] = args["continue"]
    source = _source(directory, key)
    try:
        persona.check_reply(
            args, [source.get("context", {}).get("master_card", {}).get("text")]
        )
    except client.BridgeError as exc:
        raise ValueError(str(exc)) from exc
    if "memory" in args:
        memory = args["memory"]
        if not isinstance(memory, dict) or set(memory) - {"campaign", "persona"}:
            raise ValueError("invalid memory proposal")
        for entries in memory.values():
            if not isinstance(entries, list) or len(entries) > 20:
                raise ValueError("invalid memory entries")
            for entry in entries:
                if (
                    not isinstance(entry, dict)
                    or set(entry) != {"text", "event"}
                    or not isinstance(entry["text"], str)
                    or not entry["text"].strip()
                    or len(entry["text"]) > 4000
                    or type(entry["event"]) not in (str, int)
                    or not 0 < len(str(entry["event"])) <= 200
                ):
                    raise ValueError("invalid memory entry")
        turn_context.validate_memory(source["job"], source.get("context", {}), memory)
        result["memory"] = memory
    if dest.exists():
        if regular(dest) and json.loads(dest.read_text(encoding="utf-8")) == result:
            return {"queued": True}
        raise ValueError("turn already answered")
    fd, tempname = tempfile.mkstemp(dir=directory, prefix=".mcp-")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as out:
            json.dump(result, out, ensure_ascii=False)
        if key not in active(directory, require_live=require_live) or not regular(req):
            raise ValueError("turn not active")
        os.link(tempname, dest)
    finally:
        os.unlink(tempname)
    return {"queued": True}


def serve(directory, source, sink, *, require_live=False, dispatch=None):
    def seat_dispatch(name, args):
        return tool(directory, name, args, require_live=require_live)

    invoke = dispatch or seat_dispatch
    tools = [*TOOLS, STATUS_TOOL] if dispatch else TOOLS
    initialized = False
    for raw in source:
        message = {}
        try:
            message = json.loads(raw)
            if not isinstance(message, dict) or message.get("jsonrpc") != "2.0":
                raise ValueError("invalid JSON-RPC request")
            if "id" not in message:
                continue
            method = message.get("method")
            params = message.get("params", {})
            if not isinstance(params, dict):
                raise ValueError("params must be an object")
            if method == "initialize":
                requested = params.get("protocolVersion")
                result = {
                    "protocolVersion": requested
                    if requested in VERSIONS
                    else VERSIONS[0],
                    "capabilities": {"tools": {}},
                    "serverInfo": {"name": "byoh-seat", "version": "1.0.0"},
                }
                initialized = True
            elif method == "ping":
                result = {}
            elif initialized and method == "tools/list":
                result = {"tools": tools}
            elif initialized and method == "tools/call":
                try:
                    answer = invoke(params.get("name"), params.get("arguments", {}))
                    result = {
                        "content": [
                            {
                                "type": "text",
                                "text": json.dumps(answer, ensure_ascii=False),
                            }
                        ]
                    }
                except (OSError, ValueError, TypeError, KeyError) as exc:
                    result = {
                        "isError": True,
                        "content": [{"type": "text", "text": str(exc)}],
                    }
            else:
                raise LookupError("method not found")
            response = {"jsonrpc": "2.0", "id": message["id"], "result": result}
        except json.JSONDecodeError:
            response = {
                "jsonrpc": "2.0",
                "id": None,
                "error": {"code": -32700, "message": "invalid JSON"},
            }
        except (ValueError, LookupError, TypeError) as exc:
            response = {
                "jsonrpc": "2.0",
                "id": message.get("id") if isinstance(message, dict) else None,
                "error": {
                    "code": -32601 if isinstance(exc, LookupError) else -32600,
                    "message": str(exc),
                },
            }
        sink.write(json.dumps(response, ensure_ascii=True) + "\n")
        sink.flush()


if __name__ == "__main__":
    p = argparse.ArgumentParser(description="BYOH 席位 MCP stdio 接入")
    p.add_argument("--exchange", required=True, type=Path)
    args = p.parse_args()
    directory = args.exchange.resolve(strict=True)
    if not directory.is_dir():
        p.error("exchange must be an existing private seat directory")
    from bridge import portable

    marker = directory / portable.ROUTE
    client.check_path(marker, file=True)
    dispatch = None
    if marker.is_file():

        def dispatch(name, payload):
            if name not in ("next_turn", "reply", "status"):
                raise ValueError("unknown tool")
            return portable.exchange_tool(directory, name, payload)

    sys.stdin.reconfigure(encoding="utf-8", errors="replace")
    sys.stdout.reconfigure(encoding="utf-8", newline="\n")
    serve(
        directory,
        sys.stdin,
        sys.stdout,
        require_live=dispatch is not None,
        dispatch=dispatch,
    )
