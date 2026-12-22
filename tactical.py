"""Declarative tactical maps. Coordinates are zero-based internally, A1 on the wire."""

import heapq
import re

KINDS = {".": "floor", "#": "wall", "+": "cover", "~": "difficult", "!": "hazard", "-": "void"}
SOLID = {"wall", "cover", "void"}
THEMES = ("harbor", "keep", "wild", "hall", "street")
ART = ("pin", "warden", "knight", "detective", "beast", "archer", "mage", "cleric",
       "civilian", "nurse", "officer", "cultist")
PROPS = ("desk", "chairs", "electric", "rubble")
BUILTINS = {"background": THEMES, "token": ART, "terrain": PROPS}
MAX_TOKENS = 64
MAP_FIELDS = {
    "version", "name", "visibility", "activate", "fog", "scale", "unit", "theme",
    "rows", "legend", "tokens", "diagonal",
}
TOKEN_FIELDS = {
    "name", "at", "size", "art", "side", "initiative", "seat", "visibility",
    "sight", "hp", "max_hp", "status",
}


def fields(value, allowed, label):
    if not isinstance(value, dict):
        raise ValueError(f"{label} 应为对象")
    if extra := value.keys() - allowed:
        raise ValueError(f"{label} 含未知字段 {next(iter(extra))!s:.60}")


def artwork(value, category, assets):
    """Only the current room's catalog can authorize an uploaded reference."""
    if isinstance(value, str):
        if value in BUILTINS[category]:
            return value
        if re.fullmatch(r"room:[0-9a-f]{24}", value) and (assets or {}).get(value, {}).get("kind") == category:
            return value
    raise ValueError("请选用内置或本团同类型的战棋素材")


def terrain(entry, assets):
    fields(entry, {"name", "kind", "art"}, "地形")
    name = entry.get("name")
    if (not isinstance(name, str) or not name.strip() or len(name) > 32
            or entry.get("kind") not in KINDS.values()):
        raise ValueError("地形需要 1 至 32 字的 name 和有效 kind")
    if "art" in entry:
        artwork(entry["art"], "terrain", assets)
    return dict(entry)


def build(data, assets=None):
    fields(data, MAP_FIELDS, "战棋地图")
    if type(data.get("version")) is not int or data["version"] != 1:
        raise ValueError("战棋地图需要 version: 1")
    for key in ("activate", "fog", "diagonal"):
        if key in data and not isinstance(data[key], bool):
            raise ValueError(f"{key} 应为布尔值")
    theme = artwork(data.get("theme", "harbor"), "background", assets)
    legend = data.get("legend", {})
    if not isinstance(legend, dict) or len(legend) > 8:
        raise ValueError("legend 最多自定义 8 种地形")
    for symbol, entry in legend.items():
        if not isinstance(symbol, str) or not re.fullmatch("[A-Z]", symbol):
            raise ValueError("自定义地形请用 A 到 Z 单个字母")
        terrain(entry, assets)
    rows = data.get("rows")
    if not isinstance(rows, list) or not 2 <= len(rows) <= 24:
        raise ValueError("rows 应有 2 至 24 行")
    for y, row in enumerate(rows):
        if not isinstance(row, str) or not 2 <= len(row) <= 24 or len(row) != len(rows[0]):
            raise ValueError(f"第 {y + 1} 行宽度无效，请使用等宽的 2 至 24 列")
        for x, symbol in enumerate(row):
            if symbol not in KINDS and symbol not in legend:
                raise ValueError(f"{label((x, y))} 有未定义的地形符号")
    tokens = data.get("tokens", [])
    if not isinstance(tokens, list) or len(tokens) > MAX_TOKENS:
        raise ValueError(f"战棋地图最多放置 {MAX_TOKENS} 枚棋子")
    for index, item in enumerate(tokens):
        fields(item, TOKEN_FIELDS, f"棋子 {index + 1}")
        if "at" not in item:
            raise ValueError(f"棋子 {index + 1} 缺少 at 格号")
    return {
        "version": 1, "theme": theme, "rows": rows.copy(),
        "diagonal": data.get("diagonal", True),
        "legend": {key: dict(value) for key, value in legend.items()},
    }


def label(point):
    x, y = point
    return f"{chr(65 + x)}{y + 1}"


def parse(name):
    if not isinstance(name, str) or not re.fullmatch(r"[A-Xa-x][1-9][0-9]?", name):
        raise ValueError("格号无效，请使用 A1 这样的坐标")
    return ord(name[0].upper()) - 65, int(name[1:]) - 1


def point(scene, item):
    step = scene["grid_size"]
    return int(item["x"] // step), int(item["y"] // step)


def center(scene, pos):
    x, y = pos
    step = scene["grid_size"]
    return {"x": (x + 0.5) * step, "y": (y + 0.5) * step}


def kind(board, pos):
    x, y = pos
    rows = board["rows"]
    if not (0 <= y < len(rows) and 0 <= x < len(rows[0])):
        return "void"
    symbol = rows[y][x]
    return KINDS.get(symbol) or board["legend"][symbol]["kind"]


def squares(pos, size):
    x, y = pos
    return {(x + i, y + j) for i in range(size) for j in range(size)}


def _occupied(scene, exclude):
    return {
        cell for other in scene["tokens"] if other is not exclude
        for cell in squares(point(scene, other), other["size"])
    }


def place(scene, data, token, values, assets=None):
    prev = token or {}
    if token is None and len(scene["tokens"]) >= MAX_TOKENS:
        raise ValueError(f"战棋地图最多放置 {MAX_TOKENS} 枚棋子")
    if "at" in data and ("x" in data or "y" in data):
        raise ValueError("请只提供 at 或 x/y 坐标")
    pos = parse(data["at"]) if "at" in data else point(scene, values)
    size = data.get("size", prev.get("size", 1))
    side = data.get("side", prev.get("side", "neutral"))
    art = artwork(data.get("art", prev.get("art", "pin")), "token", assets)
    if type(size) is not int or not 1 <= size <= 4:
        raise ValueError("size 应为 1 至 4 的整数")
    if side not in ("party", "hostile", "neutral"):
        raise ValueError("无效的战棋阵营或立绘")
    cells = squares(pos, size)
    if (any(kind(scene["tactical"], cell) in SOLID for cell in cells)
            or cells & _occupied(scene, token)):
        raise ValueError(f"{label(pos)} 无法放下 {size}×{size} 棋子，请检查边界、障碍和占格")
    if values["initiative"] and any(
        t is not token and t["initiative"] == values["initiative"] for t in scene["tokens"]
    ):
        raise ValueError("同一先攻单位在一张战棋地图上只能绑定一次")
    values.update(center(scene, pos), at=label(pos), size=size, side=side, art=art)


def change_tiles(scene, tiles):
    board = scene["tactical"]
    rows = [list(row) for row in board["rows"]]
    if not isinstance(tiles, dict) or not 1 <= len(tiles) <= 576:
        raise ValueError("tiles 应为格号到地形符号的非空对象")
    occupied = _occupied(scene, None)
    for name, symbol in tiles.items():
        x, y = parse(name)
        if (y >= len(rows) or x >= len(rows[0]) or not isinstance(symbol, str)
                or symbol not in KINDS and symbol not in board["legend"]):
            raise ValueError(f"{name} 越界或地形符号无效")
        rows[y][x] = symbol
    updated = {**board, "rows": ["".join(row) for row in rows]}
    if any(kind(updated, cell) in SOLID for cell in occupied):
        raise ValueError("不能在棋子占格内放置障碍")
    return updated


def set_terrain(scene, spec, assets):
    """Paint one square without altering other cells that share its legend."""
    fields(spec, {"at", "name", "kind", "art"}, "地形替换")
    name = spec.get("at")
    x, y = parse(name)
    board = scene["tactical"]
    rows = board["rows"]
    if y >= len(rows) or x >= len(rows[0]):
        raise ValueError("格号越界")
    entry = terrain({k: v for k, v in spec.items() if k != "at"}, assets)
    legend = dict(board["legend"])
    old = rows[y][x]
    if old in legend and sum(row.count(old) for row in rows) == 1:
        del legend[old]
    symbol = next((k for k, v in legend.items() if v == entry), None)
    if symbol is None:
        if len(legend) >= 8:
            unused = next((k for k in legend if not any(k in row for row in rows)), None)
            if unused is None:
                raise ValueError("每张战棋地图最多自定义 8 种地形")
            del legend[unused]
        symbol = next(k for k in "ABCDEFGHIJKLMNOPQRSTUVWXYZ" if k not in legend)
        legend[symbol] = entry
    return change_tiles({**scene, "tactical": {**board, "legend": legend}}, {name: symbol})


def project(scene, visible):
    board = scene["tactical"]
    rows = [
        "".join(c if visible((x, y)) else "?" for x, c in enumerate(row))
        for y, row in enumerate(board["rows"])
    ]
    seen = set("".join(rows))
    legend = {key: dict(value) for key, value in board["legend"].items() if key in seen}
    return {**board, "rows": rows, "legend": legend}


def visible_effects(scene, tokens, visible, visible_rolls):
    """Match a visible roll to the original, still visible combatants and impact cell."""
    rolls = {r["id"] for r in visible_rolls}
    by_id = {t["id"]: t for t in tokens}
    result = []
    for cue in scene.get("effects", ()):
        actor = by_id.get(cue["actor"])
        if cue["roll"] not in rolls or not actor or actor["at"] != cue["from"]:
            continue
        pos = parse(cue["to"])
        if not visible(pos):
            continue
        if "target" in cue:
            target = by_id.get(cue["target"])
            if not target or pos not in squares(point(scene, target), target["size"]):
                continue
        result.append(dict(cue))
    return result


def route(scene, token, dest, visible, blockers, *, difficult=frozenset()):
    """Deterministic lowest-cost route. Never route around a secret on a player's behalf."""
    board = scene["tactical"]
    origin, size = point(scene, token), token["size"]
    if dest == origin:
        raise ValueError("棋子已在目标格")
    start = squares(origin, size)
    cache = {}

    def cost(pos):
        if pos not in cache:
            cells = squares(pos, size)
            kinds = {kind(board, cell) for cell in cells}
            if kinds & SOLID or cells & blockers or not all(visible(p) for p in cells - start):
                cache[pos] = 0
            else:
                cache[pos] = 2 if "difficult" in kinds or cells & difficult else 1
        return cache[pos]

    directions = [(1, 0), (0, 1), (-1, 0), (0, -1)]
    if board["diagonal"]:
        directions.extend([(1, 1), (-1, 1), (-1, -1), (1, -1)])
    distances, parent = {origin: 0}, {}
    queue = [(0, origin)]
    while queue:
        distance, pos = heapq.heappop(queue)
        if pos == dest:
            break
        if distance != distances[pos]:
            continue
        x, y = pos
        for dx, dy in directions:
            nxt = (x + dx, y + dy)
            step = cost(nxt)
            if not step or distance + step >= distances.get(nxt, 10_000):
                continue
            if dx and dy and (not cost((x + dx, y)) or not cost((x, y + dy))):
                continue
            parent[nxt] = pos
            distances[nxt] = distance + step
            heapq.heappush(queue, (distance + step, nxt))
    if dest not in parent:
        raise ValueError("无法到达目标格，请检查可见区域、地形和占格")
    cells = []
    at = dest
    while at != origin:
        cells.append(at)
        at = parent[at]
    cells.reverse()
    # A hidden blocker may invalidate the route. Do not return its location or an alternate route.
    occupied = _occupied(scene, token)
    for a, b in zip([origin, *cells], cells):
        if any(squares(p, size) & occupied for p in (b, (a[0], b[1]), (b[0], a[1]))):
            raise ValueError("无法到达目标格，请检查可见区域、地形和占格")
    if len(cells) > 100:
        raise ValueError("请把超过 100 步的移动分段提交")
    return [center(scene, p) for p in cells], distances[dest]


def paint(draw, scene, visible):
    """Native top-down rendering for the scene panel, downloads and local agent crops."""
    colors = {"floor": "#465958", "wall": "#222931", "cover": "#98714a",
              "difficult": "#306e87", "hazard": "#b24d2f", "void": "#12151c"}
    board, step = scene["tactical"], scene["grid_size"]
    draw.rectangle((0, 0, 999, 999), fill=colors["void"])
    for y, row in enumerate(board["rows"]):
        for x, symbol in enumerate(row):
            if not visible((x, y)):
                continue
            tile = kind(board, (x, y))
            if tile == "void":
                continue
            left, top = round(x * step), round(y * step)
            draw.rectangle(
                (left, top, round((x + 1) * step) - 1, round((y + 1) * step) - 1),
                fill=colors[tile], outline="#87938f",
            )
            if symbol != ".":
                draw.text((left + 6, top + 4), symbol, fill="white")
