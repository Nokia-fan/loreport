/**
 * Loreport Shared Personal Character Vault — Core Logic, Templates & API Client
 *
 * Pure ES module with zero DOM dependencies so Classic (/) and V3 (/v3/)
 * share identical ruleset metadata, templates, API contracts, diff normalizers, and
 * pending-change summaries.
 */

export const VAULT_LIMITS = Object.freeze({
  MAX_CARDS: 100,
  MAX_NAME_LEN: 100,
  MAX_RULE_LEN: 48,
  MAX_APPEARANCE_LEN: 2000,
  MAX_CORE_ITEMS: 200,
  MAX_CORE_KEY_LEN: 80,
  MAX_CORE_ABS: 1_000_000,
  MAX_ARCHIVE_ITEMS: 200,
  MAX_ARCHIVE_KEY_LEN: 80,
  MAX_ARCHIVE_VAL_LEN: 20000,
  MAX_RAW_TEXT_LEN: 30000,
  MAX_QUERY_LEN: 120,
});

export const RESOURCE_DEFS = Object.freeze([
  Object.freeze({ id: "hp", label: "HP 生命", defaultKey: "HP" }),
  Object.freeze({ id: "san", label: "SAN 理智", defaultKey: "SAN" }),
  Object.freeze({ id: "mp", label: "MP 魔法", defaultKey: "MP" }),
  Object.freeze({ id: "luck", label: "幸运", defaultKey: "幸运" }),
  Object.freeze({ id: "ammo", label: "弹药", defaultKey: "弹药" }),
  Object.freeze({ id: "slots", label: "法术位", defaultKey: "法术位" }),
]);

export const DND_CORE_SIX = new Set([
  "str", "dex", "con", "int", "wis", "cha",
  "strength", "dexterity", "constitution", "intelligence", "wisdom", "charisma",
  "力量", "敏捷", "体质", "智力", "感知", "魅力",
]);

// Match game.py's default for callers that omit attributeMode.
export function dndAttributeMode(key, mode = "auto") {
  if (mode !== "auto") return mode;
  return DND_CORE_SIX.has(key.trim().toLowerCase()) ? "score" : "modifier";
}

export function dndInitiativeFields(card, expression, advantage, modifier) {
  const fields = { expression: "1d20", advantage, modifier, initiative: true };
  if (card) fields.card = card.id;
  // A complete manual d20 replaces the card bonus. Ignore stale damage dice.
  const manual = expression.replace(/\s/g, "");
  if (!/^1?d20$/i.test(manual) && /^(?:优势|劣势|1?d20(?!\d))/i.test(manual)) {
    return { ...fields, expression };
  }
  const keys = Object.keys(card?.core || {});
  for (const name of ["先攻", "先攻加值", "initiative"]) {
    const attribute = keys.find((key) => key.trim().toLowerCase() === name);
    if (attribute) return { ...fields, attribute, attributeMode: "modifier" };
  }
  return fields;
}

export function dndCheckHint(card, key, mode, extra) {
  const value = card?.core?.[key];
  if (!Number.isFinite(value)) return "";
  const score = dndAttributeMode(key, mode) === "score";
  const base = score ? Math.floor((value - 10) / 2) : value;
  const signed = (n) => (n >= 0 ? "+" : "") + n;
  const source = score ? key + " " + value + " → " + signed(base) : key + " " + signed(base);
  const raw = String(extra ?? "").trim();
  if (raw && !/^[+-]?\d+$/.test(raw)) {
    const suffix = /^[+-]/.test(raw) ? raw : "+" + raw;
    return source + "，本次 d20" + signed(base) + suffix;
  }
  const adjustment = Number(raw) || 0;
  return source + (adjustment ? "，额外 " + signed(adjustment) : "") + "，本次 d20" + signed(base + adjustment);
}

export const CARD_TEMPLATES = Object.freeze({
  coc: Object.freeze({
    id: "coc",
    shortLabel: "CoC",
    label: "CoC · 克苏鲁的呼唤",
    defaultRule: "CoC 7th",
    stPlaceholder: ".st 力量50 体质50 体型50 敏捷50 外貌50 智力60 意志60 教育70 HP10 HP_MAX10 MP12 SAN60 幸运50 侦查60 图书馆60",
    stTemplate: ".st 力量50 体质50 体型50 敏捷50 外貌50 智力60 意志60 教育70 HP10 HP_MAX10 MP12 SAN60 幸运50 侦查60 图书馆60",
    textPlaceholder: "粘贴 CoC 调查员卡文本（支持 .st 数值行、HP: 10/10、属性技能及「外貌」「背景」「背包」「秘密」等栏目）…",
    suggestedSections: Object.freeze(["背景", "背包", "随身物品", "重要之人", "秘密"]),
    summaryOrder: Object.freeze(["HP", "HP_MAX", "SAN", "MP", "幸运", "LUCK", "侦查", "图书馆", "力量", "敏捷", "意志"]),
    core: Object.freeze({
      力量: 50,
      体质: 50,
      体型: 50,
      敏捷: 50,
      外貌: 50,
      智力: 60,
      意志: 60,
      教育: 70,
      HP: 10,
      HP_MAX: 10,
      MP: 12,
      SAN: 60,
      幸运: 50,
      侦查: 60,
      图书馆: 60,
    }),
    archive: Object.freeze({
      背景: "",
      背包: "",
      秘密: "",
    }),
  }),
  dnd: Object.freeze({
    id: "dnd",
    shortLabel: "D&D",
    label: "D&D · 龙与地下城",
    defaultRule: "D&D 5e",
    stPlaceholder: ".st STR16 DEX14 CON14 INT10 WIS12 CHA10 HP24 HP_MAX24 AC16 法术位4",
    stTemplate: ".st STR16 DEX14 CON14 INT10 WIS12 CHA10 HP24 HP_MAX24 AC16 法术位4",
    textPlaceholder: "粘贴 D&D 角色卡文本（支持六维属性、HP: 24/24、AC、法术位及「外貌」「背景」「背包」「法术」「能力」等栏目）…",
    suggestedSections: Object.freeze(["背景", "背包", "法术", "能力", "秘密"]),
    summaryOrder: Object.freeze(["HP", "HP_MAX", "AC", "法术位", "STR", "DEX", "CON", "INT", "WIS", "CHA", "力量", "敏捷"]),
    core: Object.freeze({
      STR: 16,
      DEX: 14,
      CON: 14,
      INT: 10,
      WIS: 12,
      CHA: 10,
      HP: 24,
      HP_MAX: 24,
      AC: 16,
      法术位: 4,
    }),
    archive: Object.freeze({
      背景: "",
      背包: "",
      法术: "",
    }),
  }),
  custom: Object.freeze({
    id: "custom",
    shortLabel: "自定义",
    label: "自定义 · 通用规则",
    defaultRule: "通用",
    stPlaceholder: ".st HP12 HP_MAX12 力量50 敏捷50 感知50",
    stTemplate: ".st HP12 HP_MAX12 力量50 敏捷50 感知50",
    textPlaceholder: "粘贴任意规则角色卡文本（支持 .st 数值行、属性: 数值、HP: 10/12 以及「背景」「背包」「能力」「秘密」等栏目）…",
    suggestedSections: Object.freeze(["背景", "背包", "能力", "秘密"]),
    summaryOrder: Object.freeze(["HP", "HP_MAX", "SAN", "MP", "AC", "力量", "敏捷", "智力"]),
    core: Object.freeze({
      HP: 12,
      HP_MAX: 12,
      力量: 50,
      敏捷: 50,
      感知: 50,
    }),
    archive: Object.freeze({
      背景: "",
      背包: "",
    }),
  }),
});

export const CARD_RULESET_LIST = Object.freeze([
  CARD_TEMPLATES.coc,
  CARD_TEMPLATES.dnd,
  CARD_TEMPLATES.custom,
]);

export const DEFAULT_RULE_NAMES = new Set([
  "",
  "coc",
  "coc 7th",
  "coc 7e",
  "dnd",
  "d&d",
  "d&d 5e",
  "dnd 5e",
  "通用",
  "自定义",
]);

export class VaultApiError extends Error {
  constructor(message, status = 0, payload = null) {
    super(message || `请求失败 (${status})`);
    this.name = "VaultApiError";
    this.status = status;
    this.payload = payload;
    this.code = typeof payload?.code === "string" ? payload.code : "";
  }
}

export function createVaultId(prefix = "vault") {
  if (typeof crypto !== "undefined" && typeof crypto.randomUUID === "function") {
    return `${prefix}-${crypto.randomUUID()}`;
  }
  const bytes = new Uint8Array(12);
  if (typeof crypto !== "undefined" && typeof crypto.getRandomValues === "function") {
    crypto.getRandomValues(bytes);
  } else {
    for (let i = 0; i < bytes.length; i++) bytes[i] = Math.floor(Math.random() * 256);
  }
  const hex = Array.from(bytes, (b) => b.toString(16).padStart(2, "0")).join("");
  return `${prefix}-${Date.now().toString(36)}-${hex}`;
}

export function normalizeCardRuleset(source) {
  const direct = String(
    typeof source === "string"
      ? source
      : (source?.ruleset ?? source?.settings?.ruleset ?? ""),
  )
    .trim()
    .toLowerCase();
  if (direct === "coc" || direct === "dnd" || direct === "custom") {
    return direct;
  }
  const text = String(
    typeof source === "string"
      ? source
      : (source?.rule ?? source?.settings?.rule ?? ""),
  )
    .trim()
    .toLowerCase();
  if (!text) return "custom";
  if (/^(coc|coc7|coc7e|call of cthulhu)$|克苏鲁|克蘇魯|\bcoc\b/.test(text)) {
    return "coc";
  }
  if (/^(dnd|d&d|dnd5e|5e|dungeons & dragons)$|龙与地下城|龍與地下城|\bdnd\b|d&d|\b5e\b/.test(text)) {
    return "dnd";
  }
  return "custom";
}

export function getCardTemplate(ruleset) {
  return CARD_TEMPLATES[normalizeCardRuleset(ruleset)] || CARD_TEMPLATES.custom;
}

export function getRulesetDisplayLabel(cardOrRuleset, ruleText = "") {
  const rs = normalizeCardRuleset(cardOrRuleset);
  const tpl = getCardTemplate(rs);
  const explicitRule = String(
    ruleText || (typeof cardOrRuleset === "object" ? cardOrRuleset?.rule : "") || "",
  ).trim();
  if (
    explicitRule &&
    explicitRule.toLowerCase() !== tpl.shortLabel.toLowerCase() &&
    explicitRule.toLowerCase() !== tpl.id &&
    explicitRule !== "通用"
  ) {
    return `${tpl.shortLabel} · ${explicitRule}`;
  }
  return tpl.shortLabel;
}

export function formatVaultTime(ms) {
  if (!ms) return "刚刚";
  const ts = typeof ms === "number" && ms < 1e12 ? ms * 1000 : Number(ms);
  if (!Number.isFinite(ts)) return "";
  const diff = Date.now() - ts;
  if (diff < 60_000) return "刚刚";
  if (diff < 3_600_000) return `${Math.floor(diff / 60_000)} 分钟前`;
  if (diff < 86_400_000) return `${Math.floor(diff / 3_600_000)} 小时前`;
  const d = new Date(ts);
  if (Number.isNaN(d.getTime())) return "";
  return `${d.getMonth() + 1}/${d.getDate()} ${String(d.getHours()).padStart(2, "0")}:${String(d.getMinutes()).padStart(2, "0")}`;
}

export function formatExactTime(ms) {
  if (!ms) return "";
  const ts = typeof ms === "number" && ms < 1e12 ? ms * 1000 : Number(ms);
  const d = new Date(ts);
  if (Number.isNaN(d.getTime())) return "";
  try {
    return new Intl.DateTimeFormat("zh-CN", {
      year: "numeric",
      month: "2-digit",
      day: "2-digit",
      hour: "2-digit",
      minute: "2-digit",
    }).format(d);
  } catch {
    return d.toISOString();
  }
}

/**
 * Normalize card summary stats whether supplied by backend `summaryStats` or raw `core`.
 * Always returns an array of `{ key, value }` pairs.
 */
export function summarizeCardStats(card, maxItems = 5) {
  if (!card || typeof card !== "object") return [];
  const rawSummary = card.summaryStats;
  if (Array.isArray(rawSummary) && rawSummary.length) {
    const parsed = [];
    for (const item of rawSummary) {
      if (Array.isArray(item) && item.length >= 2) {
        parsed.push({ key: String(item[0]), value: item[1] });
      } else if (item && typeof item === "object" && item.key != null) {
        parsed.push({ key: String(item.key), value: item.value });
      }
      if (parsed.length >= maxItems) break;
    }
    if (parsed.length) return parsed;
  } else if (rawSummary && typeof rawSummary === "object" && !Array.isArray(rawSummary)) {
    const entries = Object.entries(rawSummary);
    if (entries.length) {
      return entries.slice(0, maxItems).map(([key, value]) => ({ key, value }));
    }
  }

  const core = card.core && typeof card.core === "object" ? card.core : {};
  const keys = Object.keys(core);
  if (!keys.length) return [];

  const tpl = getCardTemplate(card.ruleset || card);
  const keyMap = new Map(keys.map((k) => [k.toLowerCase(), k]));
  const picked = [];
  const used = new Set();

  for (const preferred of tpl.summaryOrder) {
    const actual = keyMap.get(preferred.toLowerCase());
    if (actual && !used.has(actual)) {
      used.add(actual);
      picked.push({ key: actual, value: core[actual] });
      if (picked.length >= maxItems) return picked;
    }
  }
  for (const k of keys) {
    if (!used.has(k)) {
      used.add(k);
      picked.push({ key: k, value: core[k] });
      if (picked.length >= maxItems) break;
    }
  }
  return picked;
}

export function getStatDerivedTag(ruleset, key, value) {
  const num = Number(value);
  if (!Number.isFinite(num)) return "";
  const rs = normalizeCardRuleset(ruleset);
  if (rs === "coc" && num > 0) {
    return `${Math.floor(num / 2)}/${Math.floor(num / 5)}`;
  }
  if (rs === "dnd" && DND_CORE_SIX.has(String(key || "").trim().toLowerCase())) {
    const mod = Math.floor((num - 10) / 2);
    return mod >= 0 ? `+${mod}` : String(mod);
  }
  return "";
}

/**
 * Default HTTP JSON client matching Loreport server.py (GET/POST only, same-origin cookie).
 */
export async function vaultRequestJson(url, { method = "GET", body = undefined, signal = undefined } = {}) {
  const headers = { Accept: "application/json" };
  const init = {
    method,
    credentials: "same-origin",
    headers,
    signal,
  };
  if (body !== undefined) {
    headers["Content-Type"] = "application/json";
    init.body = JSON.stringify(body);
  } else if (method === "POST") {
    headers["Content-Type"] = "application/json";
    init.body = "{}";
  }

  let res;
  try {
    res = await fetch(url, init);
  } catch (err) {
    if (err && err.name === "AbortError") throw err;
    throw new VaultApiError("网络连接异常，请检查服务是否在线", 0, null);
  }

  let payload = null;
  const contentType = res.headers.get("content-type") || "";
  if (contentType.includes("application/json")) {
    try {
      payload = await res.json();
    } catch (err) {
      if (signal?.aborted || err?.name === "AbortError") throw err;
      payload = null;
    }
  } else {
    try {
      const text = await res.text();
      if (text) {
        try {
          payload = JSON.parse(text);
        } catch {
          payload = { error: text };
        }
      }
    } catch (err) {
      if (signal?.aborted || err?.name === "AbortError") throw err;
    }
  }

  if (!res.ok) {
    const msg = typeof payload?.error === "string"
      ? payload.error
      : typeof payload?.message === "string"
        ? payload.message
        : `请求失败 (${res.status})`;
    throw new VaultApiError(msg, res.status, payload);
  }
  return payload ?? {};
}

/**
 * Create a personal character vault API client bound to the backend #5 contract.
 */
export function createVaultClient(requestFn = vaultRequestJson) {
  const call = (url, opts = {}) => requestFn(url, opts);

  return {
    listCards({ ruleset = "all", status = "all", q = "", signal = undefined } = {}) {
      const params = new URLSearchParams();
      if (ruleset && ruleset !== "all") params.set("ruleset", ruleset);
      if (status && status !== "all") params.set("status", status);
      const trimmed = String(q || "").trim();
      if (trimmed) params.set("q", trimmed.slice(0, VAULT_LIMITS.MAX_QUERY_LEN));
      const qs = params.toString();
      return call(`/api/characters${qs ? `?${qs}` : ""}`, { method: "GET", signal });
    },

    getCard(id, { signal = undefined } = {}) {
      return call(`/api/characters/${encodeURIComponent(id)}`, { method: "GET", signal });
    },

    createCard(payload, { signal = undefined } = {}) {
      return call("/api/characters", { method: "POST", body: payload, signal });
    },

    updateCard(id, payload, { signal = undefined } = {}) {
      return call(`/api/characters/${encodeURIComponent(id)}`, { method: "POST", body: payload, signal });
    },

    duplicateCard(id, payload = {}, { signal = undefined } = {}) {
      return call(`/api/characters/${encodeURIComponent(id)}/duplicate`, { method: "POST", body: payload, signal });
    },

    deleteCard(id, payload = {}, { signal = undefined } = {}) {
      return call(`/api/characters/${encodeURIComponent(id)}/delete`, { method: "POST", body: payload, signal });
    },

    parseSource(payload, { signal = undefined } = {}) {
      return call("/api/characters/parse", { method: "POST", body: payload, signal });
    },

    previewRoomImport(roomId, payload, { signal = undefined } = {}) {
      return call(`/api/rooms/${encodeURIComponent(roomId)}/card-import/preview`, {
        method: "POST",
        body: payload,
        signal,
      });
    },
  };
}

export const vaultClient = createVaultClient();

/**
 * Extract conflict error code from VaultApiError, V3 ApiError, or generic error.
 */
export function getConflictCode(err) {
  if (!err || typeof err !== "object") return "";
  if (typeof err.code === "string" && err.code) return err.code;
  if (typeof err.payload?.code === "string" && err.payload.code) return err.payload.code;
  return "";
}

export function isConflictError(err) {
  if (!err || typeof err !== "object") return false;
  if (err.status === 409) return true;
  const code = getConflictCode(err);
  return [
    "version_conflict",
    "created_card_deleted",
    "source_version_changed",
    "import_context_changed",
    "existing_card_changed",
    "ruleset_mismatch",
    "seat_has_card",
    "pending_import_exists",
  ].includes(code);
}

/**
 * Normalize backend `existingCard.diff` into a uniform rendering model regardless of
 * whether entries arrive as arrays of objects, tuples, or keyed maps.
 */
export function normalizeExistingCardDiff(diff) {
  const out = {
    nameChanged: null, // { from, to } | null
    appearanceChanged: false,
    coreAdded: [],     // [{ key, value }]
    coreChanged: [],   // [{ key, before, after }]
    coreRemoved: [],   // [{ key, value }]
    archiveAdded: [],  // [sectionName]
    archiveChanged: [],// [sectionName]
    archiveRemoved: [],// [sectionName]
  };
  if (!diff || typeof diff !== "object") return out;

  if (diff.name && typeof diff.name === "object") {
    const from = diff.name.from ?? diff.name.before ?? diff.name.old ?? diff.name[0];
    const to = diff.name.to ?? diff.name.after ?? diff.name.new ?? diff.name[1];
    if (from !== undefined && to !== undefined && from !== to) {
      out.nameChanged = { from: String(from), to: String(to) };
    }
  }
  out.appearanceChanged = Boolean(diff.appearanceChanged);

  const normalizeKeyValList = (raw) => {
    if (!raw) return [];
    if (Array.isArray(raw)) {
      return raw.map((item) => {
        if (Array.isArray(item)) return { key: String(item[0] ?? ""), value: item[1] };
        if (item && typeof item === "object") {
          return {
            key: String(item.key ?? item.name ?? ""),
            value: item.value ?? item.after ?? item.before ?? item.to ?? item.from ?? "",
          };
        }
        return { key: String(item), value: undefined };
      }).filter((x) => x.key);
    }
    if (typeof raw === "object") {
      return Object.entries(raw).map(([key, value]) => ({ key, value }));
    }
    return [];
  };

  const normalizeChangedList = (raw) => {
    if (!raw) return [];
    if (Array.isArray(raw)) {
      return raw.map((item) => {
        if (Array.isArray(item)) return { key: String(item[0] ?? ""), before: item[1], after: item[2] };
        if (item && typeof item === "object") {
          return {
            key: String(item.key ?? item.name ?? ""),
            before: item.before ?? item.from ?? item.old,
            after: item.after ?? item.to ?? item.new,
          };
        }
        return { key: String(item), before: undefined, after: undefined };
      }).filter((x) => x.key);
    }
    if (typeof raw === "object") {
      return Object.entries(raw).map(([key, val]) => {
        if (val && typeof val === "object") {
          return {
            key,
            before: val.before ?? val.from ?? val.old ?? val[0],
            after: val.after ?? val.to ?? val.new ?? val[1],
          };
        }
        return { key, before: undefined, after: val };
      });
    }
    return [];
  };

  const normalizeSectionList = (raw) => {
    if (!raw) return [];
    if (Array.isArray(raw)) {
      return raw.map((item) => (typeof item === "object" && item ? String(item.key ?? item.name ?? "") : String(item))).filter(Boolean);
    }
    if (typeof raw === "object") return Object.keys(raw);
    return [];
  };

  out.coreAdded = normalizeKeyValList(diff.coreAdded);
  out.coreChanged = normalizeChangedList(diff.coreChanged);
  out.coreRemoved = normalizeKeyValList(diff.coreRemoved);
  out.archiveAdded = normalizeSectionList(diff.archiveAdded);
  out.archiveChanged = normalizeSectionList(diff.archiveChanged);
  out.archiveRemoved = normalizeSectionList(diff.archiveRemoved);
  return out;
}

export function normalizeAlertList(items) {
  if (!Array.isArray(items)) return [];
  return items
    .map((item) => {
      if (typeof item === "string") return { code: "", message: item };
      if (item && typeof item === "object") {
        return {
          code: String(item.code || ""),
          message: String(item.message || item.text || item.code || ""),
        };
      }
      return null;
    })
    .filter((item) => item && item.message);
}

/**
 * Sort personal cards for the room import picker:
 * matching ruleset + ready first, then other ready, then matching draft, then other draft.
 * Preserves updatedAt DESC within the same priority tier.
 */
export function sortCardsForRoom(cards, roomRuleset) {
  const targetRs = normalizeCardRuleset(roomRuleset);
  const rank = (card) => {
    const rs = normalizeCardRuleset(card);
    const isReady = card?.status === "ready";
    const exactMatch = rs === targetRs;
    const compatMatch = exactMatch || targetRs === "custom";
    if (isReady && exactMatch) return 0;
    if (isReady && compatMatch) return 1;
    if (isReady) return 2;
    if (exactMatch) return 3;
    if (compatMatch) return 4;
    return 5;
  };
  return [...(cards || [])].sort((a, b) => {
    const diff = rank(a) - rank(b);
    if (diff !== 0) return diff;
    return Number(b?.updatedAt || 0) - Number(a?.updatedAt || 0);
  });
}

/**
 * Human-readable summary of a pending `library_import` change request for Classic and V3.
 * Returns null for non-library_import changes so callers can fall through to existing formatters.
 */
export function describeVaultImportChange(change) {
  if (!change || typeof change !== "object" || change.kind !== "library_import") {
    return null;
  }
  const name = String(change.name || "").trim() || "未命名角色";
  const rsLabel = change.sourceRuleset ? `${getCardTemplate(change.sourceRuleset).shortLabel} · ` : "";
  const coreCount = change.core && typeof change.core === "object" ? Object.keys(change.core).length : 0;
  const archiveCount = change.archive && typeof change.archive === "object" ? Object.keys(change.archive).length : 0;
  const modeTag = change.replace ? "覆盖现有角色卡" : "新建席位角色卡";
  return `从个人卡库带入「${name}」（${rsLabel}${coreCount} 项数值、${archiveCount} 个栏目 · ${modeTag}）`;
}

/**
 * Resolve display title for a pending review request, gracefully handling empty-seat
 * `library_import` requests whose card ID is not yet in `view.game.cards`.
 */
export function resolvePendingCardTitle(req, cardNamesMap, seatNamesMap) {
  if (!req || typeof req !== "object") return "角色卡";
  const existing = cardNamesMap?.get?.(req.card);
  if (existing) return existing;
  const changeName = String(req.change?.name || "").trim();
  if (changeName) return changeName;
  const seatId = req.change?.seat || req.card;
  const seatName = seatNamesMap?.get?.(seatId);
  if (seatName) return seatName;
  return String(req.card || "角色卡");
}

// Keep the complete text of a player's superseded edits available for copying.
// Pending summaries normally shorten long archive entries.
export function replacedCardEdits(requests, seatId, describe) {
  return (requests || [])
    .filter((r) => r.seat === seatId && r.status === "cancelled" && r.reason === "card_replaced")
    .reverse()
    .map(({ change }) => {
      if (change.kind === "archive" && !change.remove) {
        return `【${change.key}】\n${change.value ?? ""}`;
      }
      if (change.kind === "appearance") return `【公开外貌】\n${change.value || ""}`;
      if (change.kind === "archive_sync" || change.kind === "import") {
        return [
          ...Object.entries(change.core || {}).map(([key, value]) => `${key} = ${value}`),
          ...Object.entries(change.archive || {}).map(([key, value]) => `【${key}】\n${value}`),
        ].join("\n") || describe(change);
      }
      if (change.kind === "st_batch") {
        return ".st " + change.entries.map((entry) => `${entry.key}${entry.value}`).join(" ");
      }
      return describe(change);
    });
}

/**
 * Client-side validation mirroring backend `character_library.py` / `game.py` constraints
 * for immediate form feedback before submitting.
 */
export function validateVaultCardDraft(draft) {
  const errors = [];
  const name = String(draft?.name ?? "").trim();
  const status = draft?.status === "ready" ? "ready" : "draft";
  if (name.length > VAULT_LIMITS.MAX_NAME_LEN) {
    errors.push(`角色名不能超过 ${VAULT_LIMITS.MAX_NAME_LEN} 个字符`);
  }
  if (status === "ready" && !name) {
    errors.push("标记为「就绪」前请填写角色名称");
  }
  const rule = String(draft?.rule ?? "").trim();
  if (rule.length > VAULT_LIMITS.MAX_RULE_LEN) {
    errors.push(`规则标注不能超过 ${VAULT_LIMITS.MAX_RULE_LEN} 个字符`);
  }
  const appearance = String(draft?.appearance ?? "");
  if (appearance.length > VAULT_LIMITS.MAX_APPEARANCE_LEN) {
    errors.push(`公开外貌不能超过 ${VAULT_LIMITS.MAX_APPEARANCE_LEN} 个字符`);
  }
  const rawText = String(draft?.rawText ?? "");
  if (rawText.length > VAULT_LIMITS.MAX_RAW_TEXT_LEN) {
    errors.push(`草稿原文不能超过 ${VAULT_LIMITS.MAX_RAW_TEXT_LEN} 个字符`);
  }

  const core = draft?.core && typeof draft.core === "object" ? draft.core : {};
  const coreEntries = Object.entries(core);
  if (coreEntries.length > VAULT_LIMITS.MAX_CORE_ITEMS) {
    errors.push(`核心数值最多 ${VAULT_LIMITS.MAX_CORE_ITEMS} 项`);
  }
  for (const [k, v] of coreEntries) {
    const key = String(k).trim();
    if (!key || key.length > VAULT_LIMITS.MAX_CORE_KEY_LEN) {
      errors.push(`数值名称长度需在 1 至 ${VAULT_LIMITS.MAX_CORE_KEY_LEN} 字之间`);
      break;
    }
    if (!Number.isInteger(v) || Math.abs(v) > VAULT_LIMITS.MAX_CORE_ABS) {
      errors.push(`数值「${key}」必须为绝对值不超过 ${VAULT_LIMITS.MAX_CORE_ABS} 的整数`);
      break;
    }
  }

  const archive = draft?.archive && typeof draft.archive === "object" ? draft.archive : {};
  const archiveEntries = Object.entries(archive);
  if (archiveEntries.length > VAULT_LIMITS.MAX_ARCHIVE_ITEMS) {
    errors.push(`档案栏目最多 ${VAULT_LIMITS.MAX_ARCHIVE_ITEMS} 个`);
  }
  for (const [k, v] of archiveEntries) {
    const key = String(k).trim();
    if (!key || key.length > VAULT_LIMITS.MAX_ARCHIVE_KEY_LEN) {
      errors.push(`档案栏目名长度需在 1 至 ${VAULT_LIMITS.MAX_ARCHIVE_KEY_LEN} 字之间`);
      break;
    }
    if (String(v ?? "").length > VAULT_LIMITS.MAX_ARCHIVE_VAL_LEN) {
      errors.push(`档案栏目「${key}」正文不能超过 ${VAULT_LIMITS.MAX_ARCHIVE_VAL_LEN} 个字符`);
      break;
    }
  }

  return errors;
}

/**
 * Lightweight client-side .st fallback parser (used only if parse endpoint is unavailable
 * or for pure unit tests; normal flow uses POST /api/characters/parse as authority).
 */
export function parseStFallback(text) {
  const stripped = String(text || "").trim().replace(/^\.st\s*/i, "");
  if (!stripped) throw new Error("请输入 .st 录卡文本");
  const core = {};
  const re = /([^\d\s,，;；:：=%％+-][^,，;；:：=%％\s]*?)\s*(?:[:：=]\s*)?([+-]?\d+)\s*[%％]?/gu;
  let match;
  let count = 0;
  while ((match = re.exec(stripped)) !== null) {
    const key = match[1].trim();
    const val = Number.parseInt(match[2], 10);
    if (!key || key.length > VAULT_LIMITS.MAX_CORE_KEY_LEN || !Number.isInteger(val)) continue;
    if (Object.prototype.hasOwnProperty.call(core, key)) {
      throw new Error(`录卡包含重复数值名称：${key}`);
    }
    core[key] = val;
    count++;
    if (count > 100) throw new Error("单次 .st 录卡最多 100 个数值");
  }
  if (!count) throw new Error("录卡格式错误，请使用 .st 力量60 敏捷50 HP12");
  return core;
}
