"""Dice, combat, character sheets, scenes, modules and room audio."""
import argparse
import base64
from pathlib import Path
import re
import sys

from .common import add_payload, atomic_write, optional_room, payload, read_text, select
from .errors import CLIError


SYSTEMS = ("generic", "coc", "dnd")
SCOPES = ("public", "self_gm", "kp_only")
KINDS = ("module", "npc", "monster")
RESOURCES = ("hp", "san", "mp", "luck", "ammo", "slots")
AUDIO_BYTES = 3 * 1024 * 1024
IMAGE_BYTES = 4 * 1024 * 1024
HEX_ID = re.compile(r"[0-9a-f]{1,64}")


def _view(ctx, a):
    return ctx.view(getattr(a, "room_arg", None))


def _game(view):
    game = view.get("game")
    if not isinstance(game, dict):
        raise CLIError("当前房间没有游戏状态")
    return game


def _unit(view, ref):
    return select(_game(view)["initiative"], ref, "先攻单位")


def _card(view, ref):
    return select(_game(view)["cards"], ref, "角色卡")


def _scene(view, ref):
    return select(view["scenes"]["items"], ref, "场景")


def _module(view, ref):
    return select(view["modules"], ref, "模组")


def _roll(view, ref):
    rolls = _game(view)["rolls"]
    for roll in reversed(rolls):
        if roll["id"] == ref:
            return roll
    matches = [roll for roll in rolls if ref and ref in (roll.get("label"), roll.get("expression"))]
    if len(matches) == 1:
        return matches[0]
    if matches:
        raise CLIError("骰点不唯一，请使用骰点 ID：" + "、".join(roll["id"] for roll in matches), 2)
    raise CLIError("当前席位没有匹配的骰点", 2)


def _seats(ctx, view, refs):
    return list(dict.fromkeys(ctx.seat(view, ref) for ref in refs or []))


def _visibility(ctx, view, values):
    if "all" in values:
        if len(values) != 1:
            raise CLIError("--visibility all 不能与其他席位同时使用", 2)
        return "all"
    return _seats(ctx, view, values)


def _integer(value, label):
    if isinstance(value, bool):
        raise CLIError(f"{label}需要整数", 2)
    try:
        return int(value)
    except (TypeError, ValueError):
        raise CLIError(f"{label}需要整数", 2) from None


def _bonus(value):
    try:
        number = int(value)
    except ValueError as exc:
        raise argparse.ArgumentTypeError("需要整数") from exc
    if not 0 <= number <= 2:
        raise argparse.ArgumentTypeError("奖惩骰支持 0 至 2")
    return number


def _read_bytes(path):
    try:
        return Path(path).read_bytes()
    except OSError as exc:
        raise CLIError("无法读取本地文件", 2) from exc


def _audio_mime(raw, name):
    if raw[:4] == b"RIFF" and raw[8:12] == b"WAVE":
        return "wav"
    if raw[:4] == b"OggS":
        return "ogg"
    if raw[:3] == b"ID3" or raw[:1] == b"\xff":
        return "mpeg"
    if raw[4:8] == b"ftyp":
        return "mp4"
    if raw[:4] == b"\x1a\x45\xdf\xa3":
        return "webm"
    suffix = Path(name).suffix.lower()
    known = {".mp3": "mpeg", ".ogg": "ogg", ".wav": "wav", ".m4a": "mp4",
             ".mp4": "mp4", ".webm": "webm"}
    if suffix not in known:
        raise CLIError("无法识别的音频格式", 2)
    return known[suffix]


def _track(a):
    if not a.file:
        return a.track
    raw = _read_bytes(a.file)
    if not 0 < len(raw) <= AUDIO_BYTES:
        raise CLIError("音频须大于 0 且不超过 3 MiB", 2)
    mime = _audio_mime(raw, a.file)
    return "data:audio/" + mime + ";base64," + base64.b64encode(raw).decode("ascii")


def roll(ctx, a):
    view = _view(ctx, a)
    ruleset = view.get("ruleset")
    if a.expr is not None and not a.expr.strip():
        raise CLIError("骰式不能为空", 2)
    explicit = a.expr.strip().lower() if a.expr is not None else None
    coc_expr = explicit is None or explicit in ("d100", "1d100")
    has_coc = a.bonus is not None or a.penalty is not None
    if a.system:
        system = a.system
    elif ruleset == "coc":
        if explicit is not None and not coc_expr:
            if has_coc:
                raise CLIError("CoC 百分骰仅支持 1d100 或省略骰式，不能与 --bonus/--penalty 搭配其他骰式", 2)
            system = "generic"
        else:
            system = "coc"
    elif ruleset == "dnd":
        system = "dnd"
    else:
        system = "generic"
    if system == "coc" and not coc_expr:
        raise CLIError("CoC 百分骰仅支持 1d100 或省略骰式；其他骰式请用 --system generic", 2)
    expr = a.expr if a.expr is not None else ("1d100" if system == "coc" else "1d20")
    bare = expr.strip().lower() in ("d20", "1d20")
    if has_coc and system != "coc":
        raise CLIError("--bonus/--penalty 仅用于 CoC 百分骰", 2)
    if (a.advantage or a.modifier is not None) and system != "dnd":
        raise CLIError("--adv/--dis/--mod 仅用于 D&D 检定", 2)
    if system == "dnd" and a.attribute and a.modifier is not None:
        raise CLIError("D&D 属性检定自动按角色卡计算修正，不能同时指定 --mod", 2)
    if a.modifier is not None and system == "dnd" and not bare:
        raise CLIError("--mod 只叠加在 1d20 检定上", 2)
    data = {"system": system, "expression": expr}
    if a.label:
        data["label"] = a.label
    if system == "coc" and has_coc:
        data["bonus"] = (a.bonus or 0) - (a.penalty or 0)
    if system == "dnd":
        if a.advantage:
            data["advantage"] = a.advantage
        if a.attribute_mode:
            data["attributeMode"] = a.attribute_mode
        # A bare d20 uses the room's default DC exactly like the web panels:
        # the server only runs its d20 check when ``modifier`` is present.
        if bare and not a.attribute:
            data["modifier"] = 0 if a.modifier is None else a.modifier
    if a.target is not None:
        data["target"] = a.target
    if a.visibility:
        data["visibility"] = a.visibility
    if a.audience:
        data["audience"] = _seats(ctx, view, a.audience)
    if a.card:
        data["card"] = _card(view, a.card)["id"]
    if a.attribute:
        data["attribute"] = a.attribute
    if a.initiative:
        data["initiative"] = True
    return ctx.action(view["id"], "game.roll", data)


def combat(ctx, a):
    cmd = a.path.split()[-1]
    view = _view(ctx, a)
    game = _game(view)
    rid = view["id"]
    if cmd == "status":
        current = next((u for u in game["initiative"] if u["id"] == game["current"]), None)
        # Keys mirror game.project so the output matches GET /api/rooms/{rid}.
        return {
            "mode": game["mode"],
            "round": game["round"],
            "current": game["current"],
            "ended": game["ended"],
            "collecting": game["collecting"],
            "reaction": game["reaction"],
            "proxy": game["proxy"],
            "initiative": game["initiative"],
            "currentUnit": current,
            "lastRoll": game["rolls"][-1] if game["rolls"] else None,
            "pendingRequests": sum(1 for r in game["requests"] if r.get("status") == "pending"),
        }
    if cmd in ("start", "end"):
        return ctx.action(rid, "game.mode", {"mode": "combat" if cmd == "start" else "free"})
    if cmd == "next":
        return ctx.action(rid, "game.next", {})
    if cmd == "end-turn":
        return ctx.action(rid, "game.end_turn", {})
    if cmd == "focus":
        data = dict(_json(a) or {})
        if a.unit:
            data["id"] = _unit(view, a.unit)["id"]
        if not data.get("id"):
            raise CLIError("请指定先攻单位", 2)
        return ctx.action(rid, "game.focus", data)
    if cmd == "add":
        data = dict(_json(a) or {})
        if a.id:
            data["id"] = a.id
        if a.name is not None:
            data["name"] = a.name
        if a.score is not None:
            data["score"] = a.score
        if a.hidden:
            data["hidden"] = True
        if a.inactive:
            data["active"] = False
        if a.seat:
            data["seat"] = ctx.seat(view, a.seat)
        if a.controller:
            data["controller"] = ctx.seat(view, a.controller)
        if a.card:
            data["card"] = _card(view, a.card)["id"]
        if "id" not in data and not data.get("name"):
            raise CLIError("添加单位需要名称；更新单位请用 --id", 2)
        return ctx.action(rid, "game.unit", data)
    if cmd == "remove":
        data = dict(_json(a) or {})
        if a.unit:
            data["id"] = _unit(view, a.unit)["id"]
        if not data.get("id"):
            raise CLIError("请指定要移除的先攻单位", 2)
        return ctx.action(rid, "game.unit_remove", data)
    if cmd == "order":
        data = dict(_json(a) or {})
        if a.units:
            data["ids"] = [_unit(view, ref)["id"] for ref in a.units]
        if not isinstance(data.get("ids"), list):
            raise CLIError("请给出完整的先攻单位序列", 2)
        return ctx.action(rid, "game.order", data)
    if cmd == "initiative-auto":
        data = dict(_json(a) or {})
        if a.units:
            data["ids"] = [_unit(view, ref)["id"] for ref in a.units]
        elif "ids" not in data:
            data["ids"] = [unit["id"] for unit in game["initiative"]]
        if a.expression is not None:
            data["expression"] = a.expression
        if not data["ids"]:
            raise CLIError("先攻表为空，请先添加单位")
        return ctx.action(rid, "game.initiative_auto", data)
    if cmd == "initiative-roll":
        data = dict(_json(a) or {})
        if a.unit:
            data["id"] = _unit(view, a.unit)["id"]
        if a.roll:
            data["roll"] = _roll(view, a.roll)["id"]
        if not data.get("id") or not data.get("roll"):
            raise CLIError("请指定先攻单位与骰点", 2)
        return ctx.action(rid, "game.initiative_roll", data)
    if cmd == "contest":
        data = dict(_json(a) or {})
        if a.first:
            data["first"] = _roll(view, a.first)["id"]
        if a.second:
            data["second"] = _roll(view, a.second)["id"]
        if not data.get("first") or not data.get("second"):
            raise CLIError("请指定两个可见骰点", 2)
        return ctx.action(rid, "game.contest", data)
    if cmd == "reaction":
        data = dict(_json(a) or {})
        reaction = game.get("reaction") or {}
        if a.seat:
            data["seat"] = ctx.seat(view, a.seat)
        elif not data.get("seat"):
            data["seat"] = reaction.get("seat")
        if a.reason is not None:
            data["reason"] = a.reason
        if a.complete:
            data["complete"] = True
        if not data.get("seat"):
            raise CLIError("请指定响应席位", 2)
        data.setdefault("complete", False)
        return ctx.action(rid, "game.reaction", data)
    raise CLIError("未知战斗命令", 2)


def _json(a):
    """Return the explicit JSON object, or None when no payload was supplied."""
    if (getattr(a, "data", None) is not None or getattr(a, "data_file", None)
            or getattr(a, "data_stdin", False)):
        return payload(a)
    return None


def _text_input(a):
    if getattr(a, "text_stdin", False):
        if a.text:
            raise CLIError("正文和 --text-stdin 只能指定一项", 2)
        return sys.stdin.read()
    return a.text


def sheet(ctx, a):
    cmd = a.path.split()[-1]
    view = _view(ctx, a)
    game = _game(view)
    rid = view["id"]
    if cmd == "list":
        return game["cards"]
    if cmd == "show":
        return _card(view, a.card)
    given = _json(a)
    if cmd == "create":
        data = dict(given or {})
        if a.name:
            data["name"] = a.name
        if a.id:
            data["id"] = a.id
        if a.npc:
            data["npc"] = True
        if a.no_seat:
            data["seat"] = None
        elif a.seat:
            data["seat"] = ctx.seat(view, a.seat)
        return ctx.action(rid, "game.card_create", data)
    if cmd == "st":
        if given is not None:
            if a.text or a.text_stdin:
                raise CLIError("JSON 与文本参数不能混用", 2)
            data = dict(given)
            if "text" not in data:
                raise CLIError("JSON 需要 text 字段", 2)
        else:
            text = _text_input(a)
            if not a.text_stdin and isinstance(a.text, list):
                text = " ".join(a.text)
            if not text or not text.strip():
                raise CLIError("请提供 .st 文本或从 --text-stdin 输入", 2)
            if len(text) > 4000:
                raise CLIError("录卡指令不能超过 4000 字", 2)
            data = {"text": text}
        if a.card:
            data["card"] = _card(view, a.card)["id"]
        return ctx.action(rid, "game.st", data)
    if cmd in ("change", "request"):
        if given is not None:
            data = dict(given)
            if "change" not in data and "kind" in data:
                data = {"change": data}
            if not isinstance(data.get("change"), dict):
                raise CLIError("JSON 需要 change 对象", 2)
        else:
            data = {"change": _change(a)}
        if a.card:
            data["card"] = _card(view, a.card)["id"]
        return ctx.action(rid, "game." + cmd, data)
    if cmd == "review":
        data = dict(given or {})
        if a.request:
            data["id"] = a.request
        if a.approve is not None:
            data["approve"] = a.approve
        if not isinstance(data.get("id"), str) or not data["id"]:
            raise CLIError("请指定申请 ID（位置参数或 JSON 的 id）", 2)
        if type(data.get("approve")) is not bool:
            raise CLIError("请用 --approve/--reject 或 JSON 的 approve 指定决定", 2)
        return ctx.action(rid, "game.review", data)
    if cmd == "share":
        data = dict(given or {})
        if a.key is not None:
            data["key"] = a.key
        if a.clear:
            data["seats"] = []
        elif a.seats:
            data["seats"] = _seats(ctx, view, a.seats)
        if not isinstance(data.get("key"), str) or not data["key"]:
            raise CLIError("请指定档案栏目 --key", 2)
        if not isinstance(data.get("seats"), list):
            raise CLIError("请用 --seats 指定分享席位，或用 --clear 撤销分享", 2)
        if a.card:
            data["card"] = _card(view, a.card)["id"]
        return ctx.action(rid, "game.share", data)
    if cmd == "import":
        if given is not None:
            data = dict(given)
        else:
            text = _text_input(a)
            if a.file:
                if a.text is not None or a.text_stdin:
                    raise CLIError("正文和 --file 只能指定一项", 2)
                text = read_text(a.file)
            if not isinstance(text, str):
                raise CLIError("请提供角色卡文本、--file 或 --text-stdin", 2)
            data = {"text": text}
        if not isinstance(data.get("text"), str):
            raise CLIError("JSON 需要 text 字段", 2)
        if len(data["text"]) > 30000:
            raise CLIError("角色卡文本不能超过 30000 字", 2)
        if a.card:
            data["card"] = _card(view, a.card)["id"]
        return ctx.action(rid, "game.import", data)
    if cmd == "settle":
        data = dict(given or {})
        card, roll = a.card, a.roll
        if card and not roll and "roll" not in data:
            card, roll = None, card
        if roll:
            data["roll"] = _roll(view, roll)["id"]
        if a.key is not None:
            data["key"] = a.key
        if a.heal:
            data["direction"] = "heal"
        if not isinstance(data.get("roll"), str) or not data["roll"]:
            raise CLIError("请指定骰点（位置参数或 JSON 的 roll）", 2)
        data.setdefault("key", "HP")
        if card:
            data["card"] = _card(view, card)["id"]
        return ctx.action(rid, "game.settle", data)
    if cmd == "visibility":
        data = dict(given or {})
        if a.card:
            data["card"] = _card(view, a.card)["id"]
        if a.public is not None:
            data["public"] = a.public
        if data.get("card") is None:
            raise CLIError("请指定 NPC 卡", 2)
        if type(data.get("public")) is not bool:
            raise CLIError("请用 --public/--hidden 或 JSON 的 public 指定可见性", 2)
        return ctx.action(rid, "game.card_visibility", data)
    raise CLIError("未知角色卡命令", 2)


def _change(a):
    kind = a.kind
    if not kind:
        raise CLIError("请用 --data/--json-file/--stdin 提供变更，或指定 --kind 与分项选项", 2)
    if kind == "core":
        if not a.key:
            raise CLIError("core 变更需要 --key", 2)
        action = a.action or "set"
        if action not in ("set", "delta", "half"):
            raise CLIError("core 的 --action 应为 set、delta 或 half", 2)
        change = {"kind": "core", "key": a.key, "action": action}
        if action != "half":
            if a.value is None:
                raise CLIError("core 变更需要 --value", 2)
            change["value"] = _integer(a.value, "数值")
        return change
    if kind == "archive":
        if not a.key:
            raise CLIError("archive 变更需要 --key", 2)
        value = a.value if a.value is not None else (read_text(a.value_file) if a.value_file else "")
        return {"kind": "archive", "key": a.key, "value": value}
    if kind == "item":
        item = a.item or a.key
        if not item:
            raise CLIError("item 变更需要 --item", 2)
        if a.action not in ("add", "remove"):
            raise CLIError("item 的 --action 应为 add 或 remove", 2)
        return {"kind": "item", "item": item, "action": a.action}
    if kind == "status":
        name = a.status_name or a.key
        if not name:
            raise CLIError("status 变更需要 --name", 2)
        change = {"kind": "status", "name": name, "rounds": a.rounds or 0}
        if a.public is not None:
            change["public"] = a.public
        if a.remove:
            change["remove"] = True
        return change
    if kind == "appearance":
        value = a.value if a.value is not None else (read_text(a.value_file) if a.value_file else "")
        return {"kind": "appearance", "value": value}
    if kind == "resource_key":
        if not a.resource:
            raise CLIError("resource_key 变更需要 --resource", 2)
        return {"kind": "resource_key", "resource": a.resource, "key": a.key or ""}
    raise CLIError("未知变更类型", 2)


def scene(ctx, a):
    cmd = a.path.split()[-1]
    view = _view(ctx, a)
    rid = view["id"]
    if cmd == "list":
        return view["scenes"]
    if cmd == "show":
        return _scene(view, a.scene_id)
    if cmd == "tactical":
        return ctx.action(rid, "scene.tactical", payload(a))
    if cmd == "move":
        target = _scene(view, a.scene_id)
        if not target.get("tactical"):
            raise CLIError("格号移动需要战棋地图", 2)
        token = select(target["tokens"], a.token, "棋子")
        return ctx.action(rid, "scene.move", {"scene": target["id"], "id": token["id"], "to": a.to})
    if cmd == "create":
        data = dict(_json(a) or {})
        if a.name is not None:
            data["name"] = a.name
        if a.kind is not None:
            data["kind"] = a.kind
        if a.visibility:
            data["visibility"] = _visibility(ctx, view, a.visibility)
        if not isinstance(data.get("name"), str) or not data["name"].strip():
            raise CLIError("新建场景需要名称", 2)
        if data.get("kind") not in ("map", "board"):
            raise CLIError("场景类型须为 map 或 board", 2)
        return ctx.action(rid, "scene.create", data)
    if cmd == "activate":
        data = dict(_json(a) or {})
        if a.scene_id:
            data["scene"] = _scene(view, a.scene_id)["id"]
        if not data.get("scene"):
            raise CLIError("请指定场景", 2)
        return ctx.action(rid, "scene.activate", data)
    if cmd == "settings":
        data = dict(_json(a) or {})
        if a.scene_id:
            data["scene"] = _scene(view, a.scene_id)["id"]
        if a.name is not None:
            data["name"] = a.name
        if a.visibility:
            data["visibility"] = _visibility(ctx, view, a.visibility)
        if a.link:
            data["link"] = None if a.link == "none" else _scene(view, a.link)["id"]
        if a.grid:
            data["grid"] = a.grid
        if a.grid_size is not None:
            data["grid_size"] = a.grid_size
        if a.scale is not None:
            data["scale"] = a.scale
        if a.unit is not None:
            data["unit"] = a.unit
        if a.fog is not None:
            data["fog"] = a.fog
        if a.image_file:
            raw = _read_bytes(a.image_file)
            if len(raw) > IMAGE_BYTES:
                raise CLIError("底图不能超过 4 MiB", 2)
            data["image"] = base64.b64encode(raw).decode("ascii")
        if a.clear_image:
            data["image"] = None
        if not data.get("scene"):
            raise CLIError("请指定场景", 2)
        if set(data) == {"scene"}:
            return _scene(view, data["scene"])
        return ctx.action(rid, "scene.settings", data)
    if cmd == "map-download":
        target = _scene(view, a.scene_id)
        if target["kind"] != "map":
            raise CLIError("只有地图可以下载 PNG", 2)
        if not HEX_ID.fullmatch(target["id"]):
            raise CLIError("场景 ID 无效", 2)
        body = ctx.client.get_bytes(f"/api/rooms/{rid}/maps/{target['id']}")
        atomic_write(a.out, body)
        return {"scene": target["id"], "path": a.out, "bytes": len(body)}
    raise CLIError("未知场景命令", 2)


def module(ctx, a):
    cmd = a.path.split()[-1]
    view = _view(ctx, a)
    rid = view["id"]
    if cmd == "list":
        return view["modules"]
    if cmd == "show":
        return _module(view, a.module_id)
    if cmd == "delete":
        data = dict(_json(a) or {})
        if a.module_id:
            data["id"] = _module(view, a.module_id)["id"]
        if not data.get("id"):
            raise CLIError("请指定要删除的模组", 2)
        return ctx.action(rid, "module.delete", data)
    if cmd == "save":
        data = dict(_json(a) or {})
        text = _module_text(a)
        if text is not None:
            data["text"] = text
        if a.name is not None:
            data["name"] = a.name
        if a.kind is not None:
            data["kind"] = a.kind
        if a.module_id is not None:
            if "id" in data and data["id"] != a.module_id:
                raise CLIError("--id 与 JSON 的 id 不一致", 2)
            data["id"] = a.module_id
        if "id" in data:
            existing = next((m for m in view["modules"] if m["id"] == data["id"]), None)
            if existing is None:
                raise CLIError("档案不存在", 2)
            if set(data) == {"id"}:
                raise CLIError("没有要保存的变更", 2)
        else:
            data.setdefault("kind", "module")
            data.setdefault("text", "")
            if not isinstance(data.get("name"), str) or not data["name"].strip():
                raise CLIError("新建档案需要标题", 2)
        if "name" in data and (not isinstance(data["name"], str) or not data["name"].strip()):
            raise CLIError("档案标题不能为空", 2)
        if isinstance(data.get("name"), str) and len(data["name"]) > 100:
            raise CLIError("档案标题不能超过 100 字", 2)
        if "text" in data:
            if not isinstance(data["text"], str):
                raise CLIError("档案正文须为文字", 2)
            if len(data["text"]) > 80000:
                raise CLIError("档案正文不能超过 80000 字", 2)
        return ctx.action(rid, "module.save", data)
    raise CLIError("未知模组命令", 2)


def _module_text(a):
    if a.text_stdin:
        return sys.stdin.read()
    if a.file:
        return read_text(a.file)
    if a.text is not None:
        return a.text
    return None


def audio(ctx, a):
    cmd = a.path.split()[-1]
    view = _view(ctx, a)
    track = _track(a)
    if cmd == "effect":
        if not track:
            raise CLIError("音效需要 --track 或 --file", 2)
        return ctx.action(view["id"], "audio.effect", {"track": track})
    if a.position < 0:
        raise CLIError("播放位置不能为负", 2)
    if not 0 <= a.volume <= 1:
        raise CLIError("音量须在 0 到 1 之间", 2)
    return ctx.action(view["id"], "audio.set",
                      {"track": track or "", "playing": bool(a.playing),
                       "position": a.position, "volume": a.volume})


def _change_args(p):
    p.add_argument("--kind", choices=("core", "archive", "item", "status", "appearance", "resource_key"))
    p.add_argument("--key")
    p.add_argument("--value")
    p.add_argument("--value-file")
    p.add_argument("--action", choices=("set", "delta", "half", "add", "remove"))
    p.add_argument("--item")
    p.add_argument("--name", dest="status_name")
    p.add_argument("--rounds", type=int)
    p.add_argument("--public", dest="public", action=argparse.BooleanOptionalAction)
    p.add_argument("--remove", action="store_true")
    p.add_argument("--resource", choices=RESOURCES)


def register(add):
    p = add("roll", roll, "掷骰：通用 / CoC 百分骰 / D&D d20，默认按房间规则")
    p.add_argument("expr", nargs="?", metavar="EXPR", help="骰式，默认 CoC 为 1d100、其余为 1d20")
    p.add_argument("--system", choices=SYSTEMS)
    p.add_argument("--label")
    group = p.add_mutually_exclusive_group()
    group.add_argument("--bonus", type=_bonus, metavar="N")
    group.add_argument("--penalty", type=_bonus, metavar="N")
    group = p.add_mutually_exclusive_group()
    group.add_argument("--adv", dest="advantage", action="store_const", const="advantage")
    group.add_argument("--dis", dest="advantage", action="store_const", const="disadvantage")
    p.add_argument("--mod", dest="modifier", type=int)
    p.add_argument("--target", "--dc", dest="target", type=int)
    p.add_argument("--visibility", choices=SCOPES)
    p.add_argument("--audience", nargs="+", action="extend", default=[], metavar="SEAT")
    p.add_argument("--card")
    p.add_argument("--attribute")
    p.add_argument("--attribute-mode", choices=("score", "modifier"), dest="attribute_mode")
    p.add_argument("--initiative", action="store_true")
    optional_room(p)

    for cmd, summary in (("status", "查看战斗轮、先攻与最近骰点"),
                         ("start", "进入战斗轮"), ("end", "回到自由叙事"),
                         ("next", "推进到下一位行动单位"), ("end-turn", "结束当前单位行动")):
        p = add("combat " + cmd, combat, summary)
        optional_room(p)
    p = add("combat focus", combat, "点名当前行动单位")
    p.add_argument("unit", nargs="?")
    add_payload(p)
    optional_room(p)
    p = add("combat add", combat, "添加或更新一个先攻单位")
    p.add_argument("name", nargs="?")
    p.add_argument("--id")
    p.add_argument("--score", type=int)
    p.add_argument("--hidden", action="store_true")
    p.add_argument("--inactive", action="store_true")
    p.add_argument("--seat")
    p.add_argument("--controller")
    p.add_argument("--card")
    add_payload(p)
    optional_room(p)
    p = add("combat remove", combat, "移除一个先攻单位")
    p.add_argument("unit", nargs="?")
    add_payload(p)
    optional_room(p)
    p = add("combat order", combat, "按完整 ID 序列重排先攻")
    p.add_argument("units", nargs="*", metavar="UNIT")
    add_payload(p)
    p = add("combat initiative-auto", combat, "批量代掷先攻；省略单位时为全部单位")
    p.add_argument("units", nargs="*", metavar="UNIT")
    p.add_argument("--expression")
    add_payload(p)
    p = add("combat initiative-roll", combat, "把一枚可见骰点录入单位先攻")
    p.add_argument("unit", nargs="?")
    p.add_argument("roll", nargs="?")
    add_payload(p)
    optional_room(p)
    p = add("combat contest", combat, "比较两个骰点，CoC 按成功等级")
    p.add_argument("first", nargs="?")
    p.add_argument("second", nargs="?")
    add_payload(p)
    optional_room(p)
    p = add("combat reaction", combat, "点名或结束临时响应")
    p.add_argument("seat", nargs="?")
    p.add_argument("--reason")
    p.add_argument("--complete", action="store_true")
    add_payload(p)
    optional_room(p)

    p = add("sheet list", sheet, "列出当前席位可见的角色卡")
    optional_room(p)
    p = add("sheet show", sheet, "查看一张角色卡")
    p.add_argument("card")
    optional_room(p)
    p = add("sheet create", sheet, "创建角色卡；NPC 与代建需要主持权限")
    p.add_argument("name", nargs="?")
    p.add_argument("--id")
    p.add_argument("--npc", action="store_true")
    group = p.add_mutually_exclusive_group()
    group.add_argument("--seat")
    group.add_argument("--no-seat", dest="no_seat", action="store_true")
    add_payload(p)
    optional_room(p)
    p = add("sheet st", sheet, "按 .st 指令批量录入数值")
    p.add_argument("text", nargs="*", metavar="TEXT")
    p.add_argument("--card")
    p.add_argument("--text-stdin", dest="text_stdin", action="store_true", help="从 stdin 读取录卡指令")
    add_payload(p)
    p = add("sheet change", sheet, "直接修改角色卡；审核开启时自动入待审")
    p.add_argument("card", nargs="?")
    _change_args(p)
    add_payload(p)
    optional_room(p)
    p = add("sheet request", sheet, "提交角色卡变更待审")
    p.add_argument("card", nargs="?")
    _change_args(p)
    add_payload(p)
    optional_room(p)
    p = add("sheet review", sheet, "通过或拒绝待审的角色卡申请")
    p.add_argument("request", nargs="?", metavar="REQUEST")
    group = p.add_mutually_exclusive_group()
    group.add_argument("--approve", dest="approve", action="store_true", default=None)
    group.add_argument("--reject", dest="approve", action="store_false")
    add_payload(p)
    optional_room(p)
    p = add("sheet share", sheet, "设置某个档案栏目的分享范围")
    p.add_argument("card", nargs="?")
    p.add_argument("--key")
    group = p.add_mutually_exclusive_group()
    group.add_argument("--seats", nargs="+", metavar="SEAT")
    group.add_argument("--clear", action="store_true")
    add_payload(p)
    optional_room(p)
    p = add("sheet import", sheet, "从角色卡文本导入数值与栏目")
    p.add_argument("card", nargs="?")
    group = p.add_mutually_exclusive_group()
    group.add_argument("--text")
    group.add_argument("--file")
    group.add_argument("--text-stdin", dest="text_stdin", action="store_true")
    add_payload(p)
    optional_room(p)
    p = add("sheet settle", sheet, "用一枚可见骰点结算伤害或治疗")
    p.add_argument("card", nargs="?")
    p.add_argument("roll", nargs="?", metavar="ROLL")
    p.add_argument("--key")
    p.add_argument("--heal", action="store_true")
    add_payload(p)
    optional_room(p)
    p = add("sheet visibility", sheet, "设置 NPC 卡是否公开")
    p.add_argument("card", nargs="?")
    group = p.add_mutually_exclusive_group()
    group.add_argument("--public", dest="public", action="store_true", default=None)
    group.add_argument("--hidden", dest="public", action="store_false")
    add_payload(p)
    optional_room(p)

    p = add("scene list", scene, "列出当前席位可见的场景")
    optional_room(p)
    p = add("scene show", scene, "查看一个场景的投影")
    p.add_argument("scene_id", metavar="SCENE")
    optional_room(p)
    p = add("scene tactical", scene, "从 JSON 创建战棋地图，格式见 docs/tactical-maps.md")
    add_payload(p)
    optional_room(p)
    p = add("scene move", scene, "按格号移动战棋棋子（如 C4）")
    p.add_argument("scene_id", metavar="SCENE")
    p.add_argument("token", metavar="TOKEN")
    p.add_argument("to", metavar="CELL")
    optional_room(p)
    p = add("scene create", scene, "新建地图或白板")
    p.add_argument("name", nargs="?")
    p.add_argument("--kind", choices=("map", "board"))
    p.add_argument("--visibility", nargs="+", metavar="SEAT")
    add_payload(p)
    optional_room(p)
    p = add("scene activate", scene, "把场景设为全房间当前场景")
    p.add_argument("scene_id", nargs="?", metavar="SCENE")
    add_payload(p)
    optional_room(p)
    p = add("scene settings", scene, "修改名称、可见范围、网格、迷雾或底图")
    p.add_argument("scene_id", nargs="?", metavar="SCENE")
    p.add_argument("--name")
    p.add_argument("--visibility", nargs="+", metavar="SEAT", help="all 或席位")
    p.add_argument("--link", help="关联场景，none 清除")
    p.add_argument("--grid", choices=("square", "hex", "none"))
    p.add_argument("--grid-size", dest="grid_size", type=float)
    p.add_argument("--scale", type=float)
    p.add_argument("--unit")
    p.add_argument("--fog", action=argparse.BooleanOptionalAction)
    group = p.add_mutually_exclusive_group()
    group.add_argument("--image-file")
    group.add_argument("--clear-image", dest="clear_image", action="store_true")
    add_payload(p)
    optional_room(p)
    p = add("scene map-download", scene, "下载当前席位可见的地图 PNG")
    p.add_argument("scene_id", metavar="SCENE")
    p.add_argument("--out", required=True)
    optional_room(p)

    p = add("module list", module, "列出可读的模组与 NPC 模板")
    optional_room(p)
    p = add("module show", module, "查看一个模组或模板")
    p.add_argument("module_id", metavar="MODULE")
    optional_room(p)
    p = add("module save", module, "新建或保存模组；正文可用本地 Markdown")
    p.add_argument("name", nargs="?")
    p.add_argument("--id", dest="module_id")
    p.add_argument("--kind", choices=KINDS)
    group = p.add_mutually_exclusive_group()
    group.add_argument("--text")
    group.add_argument("--file")
    group.add_argument("--text-stdin", dest="text_stdin", action="store_true")
    add_payload(p)
    optional_room(p)
    p = add("module delete", module, "删除一个模组或模板")
    p.add_argument("module_id", nargs="?", metavar="MODULE")
    add_payload(p)
    optional_room(p)

    p = add("audio set", audio, "提交完整播放参数，空音轨表示清空")
    group = p.add_mutually_exclusive_group(required=True)
    group.add_argument("--track")
    group.add_argument("--file")
    group.add_argument("--clear", action="store_true")
    p.add_argument("--playing", action=argparse.BooleanOptionalAction, default=False)
    p.add_argument("--position", type=float, default=0.0)
    p.add_argument("--volume", type=float, default=0.5)
    optional_room(p)
    p = add("audio effect", audio, "播放一次性音效")
    group = p.add_mutually_exclusive_group(required=True)
    group.add_argument("--track")
    group.add_argument("--file")
    optional_room(p)
