/** Geometry and previews on a seat's visible grid. The server recomputes moves. */

export const artNames = {
  pin: "房间头像 / 姓名棋", archer: "射手", mage: "法师", cleric: "治疗者", warden: "剑士",
  knight: "骑士", beast: "巨兽", detective: "调查员",
  civilian: "平民", nurse: "护士", officer: "巡警", cultist: "教徒",
};
export const themeNames = { hall: "旧式大厅", street: "雨夜街道", harbor: "港口", keep: "城堡", wild: "野外" };
export const propNames = { desk: "木桌", chairs: "倒椅", electric: "漏电电线", rubble: "碎石" };
export const stocks = { background: themeNames, token: artNames, terrain: propNames };
export const isUpload = key => typeof key === "string" && /^room:[0-9a-f]{24}$/.test(key);
export function choices(view, kind) {
  const choices = { ...stocks[kind] };
  for (const item of view.tacticalAssets || []) {
    if (item.kind === kind && isUpload(item.id)) choices[item.id] = "本团 · " + item.name;
  }
  return choices;
}

// Never interpret JSON, filenames, or saved preferences as CSS or URLs.
export function artURL(view, kind, key) {
  if (isUpload(key) && /^[0-9a-f]{24}$/.test(view.id)) {
    return "/api/rooms/" + view.id + "/tactical-assets/" + key.slice(5);
  }
  if (typeof key !== "string" || !Object.hasOwn(stocks[kind], key)) return "";
  return "/v3/media/tactical/" + (key === "harbor" ? "island" : key) + ".webp";
}

function preferenceKey(view, scene) {
  return ["loreport", "tactical", view.id, view.me.id, scene.id].join(".");
}
export function personalTheme(view, scene) {
  if (!scene || scene.id === "preview" || !view.me) return "";
  try {
    const key = localStorage.getItem(preferenceKey(view, scene));
    if (Object.hasOwn(themeNames, key) ||
        view.tacticalAssets?.some(a => a.own && a.kind === "background" && a.id === key && isUpload(key))) return key;
  } catch { /* The campaign default is also available without browser storage. */ }
  return "";
}
export function savePersonalTheme(view, scene, key) {
  const pref = preferenceKey(view, scene);
  if (key) localStorage.setItem(pref, key);
  else localStorage.removeItem(pref);
}
export const sideNames = { party: "我方", hostile: "敌方", neutral: "中立" };
const kinds = { ".": "floor", "#": "wall", "+": "cover", "~": "difficult", "!": "hazard", "-": "void", "?": "fog" };
const labels = { floor: "平地", wall: "石墙", cover: "掩体", difficult: "浅水", hazard: "余火", void: "界外", fog: "未探索" };
const symbols = Object.fromEntries(Object.entries(kinds).map(([s, k]) => [k, s]));
export const cellName = (x, y) => String.fromCharCode(65 + x) + (y + 1);
export const coords = name => [name.charCodeAt(0) - 65, Number(name.slice(1)) - 1];
export const distance = (a, b) => Math.max(Math.abs(a.x - b.x), Math.abs(a.y - b.y));
export const order = (a, b) => a.x - b.x || a.y - b.y;

/** Local, unmasked designer preview. Only use known or authorized art and a bounded grid.
 *  The server still validates the complete document and room permissions on save. */
export function draftScene(data, view) {
  const { rows, legend = {}, tokens = [], theme = "harbor", diagonal = true } = data;
  if (!Array.isArray(rows) || rows.length < 2 || rows.length > 24 ||
      rows.some(r => typeof r !== "string" || r.length < 2 || r.length > 24 || r.length !== rows[0].length)) {
    throw new Error("地图需要 2 至 24 行，每行等宽且在 2 至 24 格之间。");
  }
  if (typeof theme !== "string" || !Object.hasOwn(choices(view, "background"), theme) ||
      !legend || typeof legend !== "object" || Array.isArray(legend) || Object.keys(legend).length > 8 ||
      !Array.isArray(tokens) || tokens.length > 64) throw new Error("请检查主题、图例和棋子数量。");
  const terrain = choices(view, "terrain"), figures = choices(view, "token");
  for (const [symbol, entry] of Object.entries(legend)) {
    if (!/^[A-Z]$/.test(symbol) || !entry || !Object.hasOwn(symbols, entry.kind) || entry.kind === "fog" ||
        typeof entry.name !== "string" || !entry.name.trim() || entry.name.length > 32 ||
        (Object.hasOwn(entry, "art") && (typeof entry.art !== "string" || !Object.hasOwn(terrain, entry.art)))) {
      throw new Error("请检查地形名称、规则和本团素材。");
    }
  }
  for (const s of new Set(rows.join(""))) {
    if (s !== "?" && Object.hasOwn(kinds, s)) continue;
    const kind = legend[s]?.kind;
    if (!/^[A-Z]$/.test(s) || typeof legend[s]?.name !== "string" || kind === "fog" ||
        !Object.hasOwn(symbols, kind)) throw new Error("地形未定义：" + s);
  }
  const scene = { id: "preview", tactical: { rows, theme, legend, diagonal }, tokens: [] };
  const grid = gridFor(scene);
  const taken = new Set();
  for (const [index, spec] of tokens.entries()) {
    const { initiative, size = 1, side = "neutral", art = "pin" } = spec || {};
    const unit = view.game.initiative.find(u => u.id === initiative);
    const name = spec?.name || unit?.name;
    const cell = typeof spec?.at === "string" && grid.cells.get(spec.at.toUpperCase());
    if (!cell || typeof name !== "string" || !name.trim() || (initiative && !unit) ||
        typeof art !== "string" || !Object.hasOwn(figures, art) ||
        typeof side !== "string" || !Object.hasOwn(sideNames, side) ||
        !Number.isInteger(size) || size < 1 || size > 4) throw new Error("请检查第 " + (index + 1) + " 枚棋子。");
    for (const part of grid.square(cell, size)) {
      if (!part || part.solid || taken.has(part)) throw new Error(name + " 在 " + cell.id + " 越界、重叠或被阻挡。");
      taken.add(part);
    }
    const seat = Object.hasOwn(spec, "seat") ? spec.seat : !unit?.hidden && unit?.seat;
    scene.tokens.push({ id: String(index), name, at: cell.id, size, art, side, initiative, seat,
      hp: spec.hp, max_hp: spec.max_hp });
  }
  return scene;
}

export function gridFor(scene, zones = []) {
  const { rows, legend, diagonal } = scene.tactical;
  const cols = rows[0].length;
  const cells = new Map(), footprints = new Map();
  const at = (x, y) => cells.get(cellName(x, y));
  const fromXY = p => at(Math.floor(p.x / scene.grid_size), Math.floor(p.y / scene.grid_size));
  const iso = (x, y) => ({ left: (rows.length + x - y) * 64 + 26, top: (x + y) * 32 + 148 });
  const width = (rows.length + cols) * 64 + 52;
  const height = (rows.length + cols) * 32 + 196;
  rows.forEach((row, y) => [...row].forEach((s, x) => {
    const id = cellName(x, y);
    const kind = legend[s]?.kind || kinds[s];
    const name = legend[s]?.name || labels[kind];
    const solid = ["wall", "cover", "void", "fog"].includes(kind);
    cells.set(id, { id, x, y, kind, solid, name, art: legend[s]?.art, symbol: s, ...iso(x, y) });
  }));
  for (const zone of zones) for (const id of zone.cells) {
    const cell = cells.get(id);
    if (!cell || ["fog", "void"].includes(cell.kind)) continue;
    cell.web = true;
    (cell.marks ||= []).push(zone.name + " · 困难地形");
  }
  function square(cell, size) {
    const body = [];
    for (let i = 0; i < size; i++) for (let j = 0; j < size; j++) {
      body.push(at(cell.x + i, cell.y + j));
    }
    return body;
  }
  for (const token of scene.tokens) {
    const parts = square(cells.get(token.at), token.size).filter(Boolean);
    footprints.set(token.id, parts);
    for (const cell of parts) cell.token = token;
  }
  for (const mark of scene.marks || []) {
    const cell = fromXY(mark);
    if (cell) (cell.marks ||= []).push(mark.text || mark.kind);
  }
  const center = t => {
    const [x, y] = coords(t.at), offset = (t.size - 1) / 2;
    return iso(x + offset, y + offset);
  };
  const parts = t => footprints.get(t.id) || [];

  // Match the server's tie break (cost, column, row) so the preview stays stable.
  function routes(t) {
    const moves = new Map(), weights = new Map();
    if (!t) return moves;
    for (const cell of cells.values()) {
      const body = square(cell, t.size);
      if (body.some(c => !c || (c.token ? c.token.id !== t.id : c.solid))) continue;
      weights.set(cell, body.some(c => c.kind === "difficult" || c.web) ? 2 : 1);
    }
    const start = cells.get(t.at);
    const queue = new Set([start]);
    moves.set(start, { cost: 0, path: [] });
    while (queue.size) {
      let node;
      for (const next of queue) {
        const diff = node && moves.get(next).cost - moves.get(node).cost;
        if (!node || diff < 0 || (diff === 0 && order(next, node) < 0)) node = next;
      }
      queue.delete(node);
      const prev = moves.get(node);
      for (let dx = -1; dx <= 1; dx++) for (let dy = -1; dy <= 1; dy++) {
        if (dx && dy && (!diagonal || !weights.has(at(node.x + dx, node.y)) ||
          !weights.has(at(node.x, node.y + dy)))) continue;
        const next = at(node.x + dx, node.y + dy);
        if (!weights.has(next)) continue;
        const cost = prev.cost + weights.get(next);
        if (moves.has(next) && moves.get(next).cost <= cost) continue;
        moves.set(next, { cost, path: [...prev.path, next] });
        queue.add(next);
      }
    }
    moves.delete(start);
    return moves;
  }

  function trace(a, b) {
    const length = distance(a, b);
    const path = [];
    for (let i = 1; i < length; i++) {
      path.push(at(Math.round(a.x + (b.x - a.x) * i / length), Math.round(a.y + (b.y - a.y) * i / length)));
    }
    const blocked = path.some(c => ["wall", "void", "fog"].includes(c.kind));
    const cover = path.some(c => c.kind === "cover");
    return { a, b, length, path, blocked, cover };
  }
  function aim(actor, target, radius, shape) {
    if (!actor || !target) return null;
    const targets = target.token && !radius && !shape ? parts(target.token) : [target];
    const lines = parts(actor).flatMap(a => targets.map(b => trace(a, b)));
    lines.sort((a, b) => Number(a.blocked) - Number(b.blocked) || a.length - b.length ||
      Number(a.cover) - Number(b.cover));
    const area = shape?.shape === "square"
      ? square(target, shape.size).filter(c => c && !["void", "fog"].includes(c.kind))
      : radius || shape ? [...cells.values()].filter(c =>
      !["void", "fog"].includes(c.kind) && distance(c, target) <= (shape?.size ?? radius)) : targets;
    const affected = [...new Set(area.map(c => c.token).filter(Boolean))];
    return { ...lines[0], area, affected };
  }
  return { cells, at, fromXY, center, parts, square, width, height, routes, aim };
}

/** Honor the card projection, including fuzzy health and hidden status fields. */
export function vitals(game, t) {
  const unit = game.initiative?.find(u => u.id === t.initiative);
  const card = game.cards?.find(c => unit?.card ? c.id === unit.card : t.seat && c.seat === t.seat && !c.npc);
  const tags = (card?.statuses || []).filter(s => !s.expired).map(s =>
    s.name + (s.rounds > 0 ? " · " + s.rounds + " 轮" : ""));
  const encounter = game.encounters?.active;
  for (const effect of encounter?.effects || []) if (effect.target === t.id) tags.push(effect.name);
  if (t.status) tags.push(t.status);
  if (unit?.active === false) tags.push("退场");
  let hp = card?.hp, max = card?.hpMax;
  const local = encounter?.actors?.find(a => a.token === t.id)?.localCore;
  if (card?.core && local && (local.HP != null || card.resources?.hp)) {
    const stats = { ...local, ...card.core };
    hp = stats[card.resources?.hp || "HP"];
    max = stats.HP_MAX ?? stats["生命上限"] ?? stats["最大生命值"];
  } else if (card?.core && card.resources?.hp) {
    hp = card.core[card.resources.hp];
    const key = Object.keys(card.core).find(k => /^(hp[_ ]?max|max_?hp|最大生命值?|生命值上限)$/i.test(k));
    max = card.core[key];
  } else if (!card && t.max_hp > 0) {
    hp = t.hp;
    max = t.max_hp;
  }
  const ratio = Number.isFinite(hp) && max > 0 ? Math.max(0, Math.min(hp / max, 1)) : null;
  const text = Number.isFinite(hp) ? String(hp) + (max > 0 ? " / " + max : "") : card?.condition || "";
  return { text, ratio, tags, card, unit };
}
