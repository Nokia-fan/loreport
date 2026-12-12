/**
 * Loreport V2 — Shared Backend/UI Contract Configuration
 * Single place to keep ruleset definitions, UI switcher keys, room URL handoff,
 * and idle-chat contract synced with backend-core.
 */

export const UI_VERSION_STORAGE_KEY = "loreport_ui_version";
export const THEME_STORAGE_KEY = "loreport_v2_theme";
export const CLASSIC_ENTRY_PATH = "/";
export const V2_ENTRY_PATH = "/v2/";
export const V3_ENTRY_PATH = "/v3/";

export const UI_VERSIONS = Object.freeze([
  Object.freeze({ id: "classic", label: "经典版", title: "经典界面", testId: "ui-switch-classic" }),
  Object.freeze({ id: "v2", label: "V2", title: "Studio V2 工坊", testId: "ui-switch-v2" }),
  Object.freeze({ id: "v3", label: "V3", title: "幕间跑团桌 V3", testId: "ui-switch-v3" }),
]);

export const RULESETS = Object.freeze({
  coc: {
    id: "coc",
    shortLabel: "CoC",
    label: "CoC · 克苏鲁的呼唤",
    defaultRuleName: "CoC 7th",
    icon: "◈",
    description: "百分骰奖惩检定、理智/幸运追踪、调查员卡与线索白板。",
    tags: ["1d100 奖惩骰", "HP / SAN / MP / 幸运", "线索白板"],
    badgeClass: "badge-coc",
    tabs: [
      { id: "dice", label: "CoC 检定" },
      { id: "combat", label: "敏捷战斗" },
      { id: "sheet", label: "调查员" },
      { id: "scenes", label: "场景线索" },
      { id: "studio", label: "团务" },
    ],
  },
  dnd: {
    id: "dnd",
    shortLabel: "D&D",
    label: "D&D · 龙与地下城",
    defaultRuleName: "D&D 5e",
    icon: "❖",
    description: "d20 优势/劣势检定、先攻战斗轮、属性调整值与法术位。",
    tags: ["d20 优/劣势", "先攻战斗轮", "法术位 & DC"],
    badgeClass: "badge-dnd",
    tabs: [
      { id: "dice", label: "D&D 掷骰" },
      { id: "combat", label: "战斗先攻" },
      { id: "sheet", label: "角色卡" },
      { id: "scenes", label: "战术地图" },
      { id: "studio", label: "团务" },
    ],
  },
  custom: {
    id: "custom",
    shortLabel: "自定义",
    label: "自定义 · 完整工坊",
    defaultRuleName: "通用",
    icon: "✦",
    description: "开放全部规则引擎：通用/CoC/D&D 骰式、完整战斗与自定义卡。",
    tags: ["全规则骰式", "战斗 & 宏", "自由资源"],
    badgeClass: "badge-custom",
    tabs: [
      { id: "dice", label: "掷骰" },
      { id: "sheet", label: "角色卡" },
      { id: "combat", label: "战斗" },
      { id: "scenes", label: "场景" },
      { id: "studio", label: "团务" },
    ],
  },
});

export const RULESET_LIST = [RULESETS.coc, RULESETS.dnd, RULESETS.custom];

/**
 * Normalize ruleset from room summary or room snapshot.
 * Checks canonical `ruleset` field first, then `settings.ruleset`, then infers from `rule`.
 */
export function normalizeRuleset(source) {
  const rawDirect = typeof source === "string"
    ? source
    : (source?.ruleset ?? source?.settings?.ruleset ?? "");
  const direct = String(rawDirect || "").trim().toLowerCase();
  if (direct === "coc" || direct === "dnd" || direct === "custom") {
    return direct;
  }

  const ruleText = typeof source === "string"
    ? source
    : String(source?.rule ?? source?.settings?.rule ?? "");
  const lower = ruleText.trim().toLowerCase();
  if (!lower) return "custom";
  if (lower.includes("coc") || lower.includes("克苏鲁") || lower.includes("call of cthulhu")) {
    return "coc";
  }
  if (lower.includes("dnd") || lower.includes("d&d") || lower.includes("龙与地下城") || lower.includes("5e")) {
    return "dnd";
  }
  return "custom";
}

export function getRulesetMeta(source) {
  return RULESETS[normalizeRuleset(source)] || RULESETS.custom;
}

export function getTabsForRuleset(source) {
  return getRulesetMeta(source).tabs;
}

export function buildCreateRoomPayload({ name, ruleset, rule }) {
  const normalized = normalizeRuleset(ruleset);
  const meta = RULESETS[normalized];
  const ruleLabel = (rule || "").trim() || meta.defaultRuleName;
  return {
    name: name.trim(),
    ruleset: normalized,
    rule: ruleLabel,
  };
}

/**
 * Parse room id from current URL hash (`#room/<rid>`) or query (`?room=<rid>`).
 */
export function parseRoomIdFromLocation(loc = window.location) {
  const hash = String(loc.hash || "");
  const m = hash.match(/^#\/?room\/([^/?#]+)/);
  if (m) return decodeURIComponent(m[1]);
  const params = new URLSearchParams(loc.search || "");
  const qRoom = params.get("room");
  return qRoom ? qRoom.trim() : null;
}

export function setRoomHash(roomId) {
  const targetHash = roomId ? `#room/${encodeURIComponent(roomId)}` : "";
  if (window.location.hash !== targetHash) {
    if (targetHash) {
      window.location.hash = targetHash;
    } else {
      history.replaceState(null, "", `${window.location.pathname}${window.location.search}`);
    }
  }
}

export function buildRoomHash(roomId = null, loc = window.location) {
  const activeRid = roomId || parseRoomIdFromLocation(loc);
  return activeRid ? `#room/${encodeURIComponent(activeRid)}` : "";
}

export function buildUiUrl(version, roomId = null, loc = window.location) {
  const hash = buildRoomHash(roomId, loc);
  if (version === "v2") return `${V2_ENTRY_PATH}${hash}`;
  if (version === "v3") return `${V3_ENTRY_PATH}${hash}`;
  return `${CLASSIC_ENTRY_PATH}?ui=classic${hash}`;
}

export function setUiVersionPref(version) {
  const normalized = version === "v2" || version === "v3" ? version : "classic";
  try {
    window.localStorage.setItem(UI_VERSION_STORAGE_KEY, normalized);
  } catch {
    // Ignore storage errors
  }
}

/**
 * Handle ?ui=classic|v2|v3 query override on /v2/ or /v3/ load.
 * Returns true if redirecting away to another UI frontend.
 */
export function handleUiQueryOverride(currentVersion = "v2") {
  const params = new URLSearchParams(window.location.search || "");
  const ui = (params.get("ui") || "").trim().toLowerCase();
  if (ui !== "classic" && ui !== "v2" && ui !== "v3") {
    return false;
  }
  setUiVersionPref(ui);
  if (ui !== currentVersion) {
    window.location.replace(buildUiUrl(ui));
    return true;
  }
  params.delete("ui");
  const nextSearch = params.toString() ? `?${params.toString()}` : "";
  history.replaceState(null, "", `${window.location.pathname}${nextSearch}${window.location.hash || ""}`);
  return false;
}

/**
 * Handle ?ui=classic, ?ui=v2, or ?ui=v3 query override on /v2/ load.
 * Returns true if redirecting away from V2.
 */
export function handleV2QueryOverride() {
  return handleUiQueryOverride("v2");
}

/**
 * Switch seamlessly to Classic, Studio V2, or V3 while preserving the active room.
 */
export function switchToUI(version, roomId = null) {
  const target = version === "v2" || version === "v3" ? version : "classic";
  setUiVersionPref(target);
  window.location.assign(buildUiUrl(target, roomId));
}

/**
 * Switch seamlessly back to the Classic UI while preserving the active room.
 */
export function switchToClassicUI(roomId = null) {
  switchToUI("classic", roomId);
}

/**
 * Create the unified 3-way top-bar UI switcher (Classic / V2 / V3).
 */
export function createUiSwitcher(currentVersion, { roomId = null } = {}) {
  const nav = document.createElement("nav");
  nav.className = "ui-switcher";
  nav.setAttribute("aria-label", "界面切换");
  nav.setAttribute("data-testid", "ui-switcher");

  for (const item of UI_VERSIONS) {
    const isCurrent = item.id === currentVersion;
    const link = document.createElement("a");
    link.className = isCurrent ? "ui-switcher-item active" : "ui-switcher-item";
    link.href = buildUiUrl(item.id, roomId);
    link.dataset.uiVersion = item.id;
    link.setAttribute("data-testid", item.testId);
    link.title = item.title;
    link.textContent = item.label;
    if (isCurrent) {
      link.setAttribute("aria-current", "page");
    }
    link.addEventListener("click", (event) => {
      if (
        event.defaultPrevented ||
        event.button !== 0 ||
        event.metaKey ||
        event.ctrlKey ||
        event.shiftKey ||
        event.altKey
      ) {
        return;
      }
      event.preventDefault();
      if (isCurrent) {
        setUiVersionPref(item.id);
        return;
      }
      switchToUI(item.id, roomId);
    });
    nav.appendChild(link);
  }
  return nav;
}

export function getStoredTheme() {
  try {
    const val = window.localStorage.getItem(THEME_STORAGE_KEY);
    if (val === "light" || val === "dark") return val;
  } catch {
    // ignore
  }
  return "dark";
}

export function applyTheme(theme) {
  const next = theme === "light" ? "light" : "dark";
  document.documentElement.setAttribute("data-theme", next);
  try {
    window.localStorage.setItem(THEME_STORAGE_KEY, next);
  } catch {
    // ignore
  }
  return next;
}

/**
 * Detect whether an AI seat is currently thinking/busy based on seat status fields.
 */
export function isSeatThinking(seat) {
  if (!seat || seat.kind !== "ai") return false;
  const st = String(seat.status || "").toLowerCase();
  return (
    st === "thinking" ||
    st === "busy" ||
    st === "working" ||
    st === "generating" ||
    st === "responding" ||
    seat.thinking === true ||
    seat.busy === true
  );
}

export function isSeatOnline(seat) {
  if (!seat) return false;
  const st = String(seat.status || "").toLowerCase();
  if (st === "offline" || st === "standby" || st === "handover" || st === "waiting") return false;
  if (seat.health?.state === "failed") return false;
  if (seat.online === true) return true;
  return st === "online" || st === "idle" || st === "ready" || st === "draft" || isSeatThinking(seat);
}

/**
 * Canonical status presentation for AI and human seats across V2 and V3.
 * Ensures draft / standby / handover / waiting / retrying / failed are never mislabeled as offline.
 */
export function getSeatStatusMeta(seat) {
  if (!seat) {
    return { key: "offline", label: "离线", dotClass: "", badgeClass: "", title: "", reason: "" };
  }
  if (seat.kind !== "ai") {
    return { key: "human", label: "", dotClass: "human", badgeClass: "", title: "", reason: "" };
  }
  const health = seat.health && typeof seat.health === "object" ? seat.health : null;
  const healthState = String(health?.state || "").toLowerCase();
  const reason = typeof health?.reason === "string" ? health.reason.trim() : "";
  const st = String(seat.status || "").toLowerCase();

  if (healthState === "failed") {
    return {
      key: "failed",
      label: "异常",
      dotClass: "failed",
      badgeClass: "badge-danger",
      title: reason || "AI 响应异常",
      reason,
    };
  }
  if (isSeatThinking(seat)) {
    if (healthState === "retrying") {
      return {
        key: "retrying",
        label: "重试中",
        dotClass: "thinking",
        badgeClass: "badge-warn",
        title: reason || "AI 正在重试响应",
        reason,
      };
    }
    return {
      key: "thinking",
      label: "思考中",
      dotClass: "thinking",
      badgeClass: "badge-accent",
      title: "正在生成回复",
      reason: "",
    };
  }
  if (healthState === "retrying") {
    return {
      key: "retrying",
      label: "重试中",
      dotClass: "warn",
      badgeClass: "badge-warn",
      title: reason || "AI 正在重试响应",
      reason,
    };
  }
  if (st === "draft") {
    return {
      key: "draft",
      label: "待审核",
      dotClass: "warn",
      badgeClass: "badge-warn",
      title: "已提交草稿，等待人类审批",
      reason: "",
    };
  }
  if (st === "handover") {
    return {
      key: "handover",
      label: "待交接",
      dotClass: "warn",
      badgeClass: "badge-warn",
      title: "凭证已重置或更换管理员，等待重新连接",
      reason: "",
    };
  }
  if (st === "waiting") {
    return {
      key: "waiting",
      label: "待配对",
      dotClass: "warn",
      badgeClass: "badge-warn",
      title: "等待设备完成配对",
      reason: "",
    };
  }
  if (st === "standby") {
    return {
      key: "standby",
      label: "未连接此桌",
      dotClass: "standby",
      badgeClass: "",
      title: "该 AI 当前已前往其他房间",
      reason: "",
    };
  }
  if (seat.online === true || st === "online" || st === "idle" || st === "ready") {
    return {
      key: "online",
      label: "在线",
      dotClass: "online",
      badgeClass: "badge-ok",
      title: "AI 在线就绪",
      reason: "",
    };
  }
  return {
    key: "offline",
    label: "离线",
    dotClass: "",
    badgeClass: "",
    title: "AI 当前离线",
    reason: "",
  };
}

export const ROLE_LABELS = Object.freeze({
  kp: "主 KP",
  assistant: "副 KP",
  pl: "玩家",
  observer: "旁观",
});

export function hasPerm(view, perm) {
  const me = view?.me;
  if (!me) return false;
  if (me.role === "kp") return true;
  if (me.role !== "assistant") return false;
  const perms = Array.isArray(me.permissions) ? me.permissions : [];
  return perms.includes("*") || perms.includes(perm);
}

export function isRoomWritable(view) {
  if (!view) return false;
  return !view.archived && !view.siteArchived && view.kind !== "lounge";
}
