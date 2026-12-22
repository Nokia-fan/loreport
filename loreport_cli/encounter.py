"""One private, explicitly requested draft. No chat, approval or persistent model session."""

import secrets
import uuid

from bridge import player_cards, wake_transports as wake
from .errors import CLIError


_CHANGED = "申请、授权或资料已变化，请重新核对。"
_INVALID = "模型未提供符合申请的单份草案或只读查询，已停止。"


def _pick(row, keys):
    return {key: row[key] for key in keys if key in row}


def _action(api, op, data):
    return api("action", {"id": uuid.uuid4().hex, "op": op, "data": data})


def _snapshot(api, requested):
    info = api("read")
    if "encounter" not in info["actions"]:
        raise CLIError("本助手没有提交战棋草案的权限。")
    (view,) = [v for v in info["views"] if v["source"]["kind"] == "human"]
    sid = view["source"]["id"]
    scopes = set(view["scopes"])
    if not {"cards", "combat", "scenes"} <= scopes or view["source"]["role"] not in ("assistant", "kp"):
        raise CLIError(_CHANGED)
    game = view["game"]
    requests = [
        r
        for r in game["encounters"]["requests"]
        if r["host"] == "helper" and r["owner"] == sid and (requested is None or r["id"] == requested)
    ]
    if not requests and requested is None:
        return None
    if len(requests) > 1:
        raise CLIError("有多项申请，请用 read 核对后通过 --request 指定一项。", 2)
    if not requests:
        raise CLIError(_CHANGED)
    request = _pick(requests[0], ("id", "owner", "cards", "brief", "scene"))
    request["host"] = sid
    selected = {card["id"]: card for card in game["cards"]}
    cards = []
    for cid in request["cards"]:
        card = selected.get(cid)
        if not card or card.get("hidden") or (card.get("seat") == sid and "ownCard" not in scopes):
            raise CLIError(_CHANGED)
        cards.append(
            _pick(
                card, ("id", "name", "npc", "core", "archive", "archiveVersion", "resourceKeys", "statuses")
            )
        )
    permissions = ["map", "combat", "cards"]
    snapshot = {
        "id": info["room"],
        "kind": "campaign",
        "ruleset": view["ruleset"],
        "me": {"id": sid, "kind": "ai", "role": "assistant", "permissions": permissions},
        "game": {"cards": cards, "encounters": {"requests": [request]}},
    }
    if "scene" in request:
        (scene,) = [row for row in view["scenes"]["items"] if row["id"] == request["scene"]]
        if scene.get("visibility") != "all" or not scene.get("tactical"):
            raise CLIError(_CHANGED)
        layout = _pick(scene, ("id", "kind", "name", "scale", "unit", "fog", "visibility", "revision"))
        layout["tactical"] = _pick(scene["tactical"], ("version", "rows", "legend", "diagonal", "theme"))
        snapshot["scenes"] = {"active": scene["id"], "items": [layout]}
    if "modules" in scopes and "modules" in view:
        snapshot["modules"] = [
            _pick(row, ("id", "name", "text", "kind", "appearance", "core", "hp", "hpMax", "statuses"))
            for row in view["modules"]
        ]
    if "library" in scopes:
        index = _action(api, "library.query", {"op": "list"})
        if index["room"] != info["room"] or index["op"] != "list" or not index["version"]:
            raise CLIError(_CHANGED)
        snapshot["library"] = dict(
            version=index["version"], index=index["items"], more=index["next"] is not None
        )
    if "modules" in snapshot or "library" in snapshot:
        permissions.append("modules")
    return snapshot


def _intents(reply, request, step, library):
    if not isinstance(reply, dict) or reply.keys() - {"text", "intents", "continue"}:
        raise CLIError(_INVALID)
    rows = reply.get("intents")
    if (
        not isinstance(rows, list)
        or not 1 <= len(rows) <= 3
        or any(
            not isinstance(row, dict) or set(row) != {"op", "data"} or not isinstance(row["data"], dict)
            for row in rows
        )
    ):
        raise CLIError(_INVALID)
    if len(rows) == 1 and rows[0]["op"] == "game.encounter_prepare":
        data = rows[0]["data"]
        units = data.get("units")
        if (
            reply.get("continue", False) is not False
            or data.get("request") != request["id"]
            or data.get("scene") != request.get("scene")
            or not isinstance(units, list)
            or not units
            or any(not isinstance(unit, dict) for unit in units)
            or sorted(unit["card"] for unit in units if "card" in unit) != sorted(request["cards"])
        ):
            raise CLIError(_INVALID)
        return rows
    if step >= 2 or reply.get("continue") is not True:
        raise CLIError(_INVALID)
    for row in rows:
        data = row["data"]
        if data.get("op") not in ("list", "search", "read"):
            raise CLIError(_INVALID)
        if row["op"] == "card.query" and data.get("card") in request["cards"]:
            continue
        if row["op"] != "library.query" or not library:
            raise CLIError(_INVALID)
    return rows


def run(args, api):
    """Only the projected snapshot crosses the model boundary, never the API closure."""
    calls, kinds, files = 0, set(), set()
    try:
        snapshot = _snapshot(api, args.request)
        if snapshot is None:
            return {"status": "no_request", "calls": 0, "queries": [], "files": 0}
        (request,) = snapshot["game"]["encounters"]["requests"]
        if "library" in snapshot:
            kinds.add("library.query.list")
        config = wake.preflight({"agent": "codex", "model": args.model, "executable": args.codex_bin})
        base = dict(
            id=uuid.uuid4().hex,
            seat=snapshot["me"]["id"],
            channel="ic",
            room=snapshot["id"],
            encounterRequest=request["id"],
            text="请按当前申请提交战棋草案。",
        )
        context = {"snapshot": snapshot}
        receipts = []
        for step in range(3):
            if _snapshot(api, request["id"]) != snapshot:
                raise CLIError(_CHANGED)
            job = dict(base, step=step, action_receipts=receipts)
            calls += 1
            reply = wake.dispatch(
                config, {"key": secrets.token_hex(32), "job": job, "context": dict(context)}
            )
            intents = _intents(reply, request, step, "library" in snapshot)
            if _snapshot(api, request["id"]) != snapshot:
                raise CLIError(_CHANGED)
            if intents[0]["op"] == "game.encounter_prepare":
                result = _action(api, "game.encounter_prepare", intents[0]["data"])
                if result.get("status") != "pending":
                    raise CLIError("提交结果不明，请回房间核对。")
                return {"status": "pending", "calls": calls, "queries": sorted(kinds), "files": len(files)}
            receipts = []
            for index, row in enumerate(intents):
                op, data = row["op"], row["data"]
                kinds.add(op + "." + data["op"])
                if op == "card.query":
                    result = player_cards.query(snapshot, job, data)
                else:
                    result = _action(api, op, data)
                    if (
                        not wake._library_result(result, snapshot, snapshot["library"])
                        or result["op"] != data["op"]
                    ):
                        raise CLIError(_CHANGED)
                    if result["op"] == "read":
                        files.add(result["id"])
                receipts.append(dict(index=index, op=op, ok=True, result=result))
            if step == 0:
                context["_previous_player_receipts"] = [r for r in receipts if r["op"] == "card.query"]
                context["_previous_library_reads"] = [
                    r["result"] for r in receipts if r["op"] == "library.query"
                ]
    except CLIError:
        raise
    except Exception:
        # Neither model diagnostics nor server payloads belong on stdout/stderr.
        raise CLIError(
            f"战棋准备未完成，已尝试调用模型 {calls} 次。请核对本机 Codex、授权和申请状态。"
        ) from None
    raise CLIError(_INVALID)
