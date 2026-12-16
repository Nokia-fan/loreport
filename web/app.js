import { mergeEvents } from "./lobby-events.js";
import { mountLobbyAgents, withPairDeadline } from "./agents.js";
import { guardVaultHashNavigation, mountPersonalCards } from "./character-vault-ui.js";
import { createMediaClient, sanitizeMediaUrl } from "./media-shared.js";
import {
  closeAllMediaDialogs,
  createAvatarNode,
  openAvatarDialog,
  updateAvatarNode,
} from "./media-ui.js";

const app = document.querySelector("#app");
const notices = document.querySelector("#notices");
const defaultSettings = { siteName: "幕间", registrationsOpen: true };
let session = { user: null, rooms: [], settings: defaultSettings };
let room = null;
let roomEpoch = 0;
let routeEpoch = 0;
let sessionEpoch = 0;
let destroyLobbyAgents;
let destroyLobbyVault;
let activeLobbyAvatarDialog = null;
let noticeTimer;
const adminPath = /^\/admin\/?$/.test(location.pathname);
const accountChannel = !adminPath && typeof BroadcastChannel === "function"
  ? new BroadcastChannel("loreport-account")
  : null;
let adminView;
let adminEpoch = 0;
let adminPending = false;

const UI_VERSION_KEY = "loreport_ui_version";
const RULESET_META = {
  coc: {
    short: "CoC",
    label: "CoC（克苏鲁的呼唤）",
    defaultRule: "CoC",
    hint: "右侧工作台仅显示 CoC 调查员功能：百分检定、奖惩骰、SAN/HP/MP/幸运与疯狂速查。",
    placeholder: "选填，默认 CoC（如 CoC 7e）",
  },
  dnd: {
    short: "D&D",
    label: "D&D（龙与地下城）",
    defaultRule: "D&D",
    hint: "右侧工作台仅显示 D&D 冒险者功能：d20 检定、优劣势、DC、先攻与法术位资源。",
    placeholder: "选填，默认 D&D（如 D&D 5e）",
  },
  custom: {
    short: "自定义",
    label: "自定义（完整功能）",
    defaultRule: "",
    hint: "显示完整跑团工具集，可自由组合普通 / CoC / D&D 检定与全部资源项。",
    placeholder: "例如：自由叙事 / 无限流 / 赛博朋克",
  },
};

function readUiPref() {
  try {
    const value = String(localStorage.getItem(UI_VERSION_KEY) || "")
      .trim()
      .toLowerCase();
    return value === "classic" || value === "v2" || value === "v3"
      ? value
      : null;
  } catch {
    return null;
  }
}

function writeUiPref(version) {
  const normalized =
    version === "v2" || version === "v3" ? version : "classic";
  try {
    localStorage.setItem(UI_VERSION_KEY, normalized);
  } catch {
    /* Storage may be unavailable in restricted contexts. */
  }
}

function buildUiUrl(target, roomId = null) {
  const hash = roomId
    ? `#room/${encodeURIComponent(roomId)}`
    : location.hash || "";
  if (target === "v2") return `/v2/${hash}`;
  if (target === "v3") return `/v3/${hash}`;
  return `/?ui=classic${hash}`;
}

function switchUi(target, roomId = null) {
  const normalized = target === "v2" || target === "v3" ? target : "classic";
  writeUiPref(normalized);
  if (normalized === "classic") return;
  location.assign(buildUiUrl(normalized, roomId));
}

function switchToV2(roomId = null) {
  switchUi("v2", roomId);
}

function renderUiSwitcherHtml() {
  return `<nav class="ui-switcher" aria-label="界面切换" data-testid="ui-switcher"><a class="ui-switcher-item active" href="${escapeHTML(buildUiUrl("classic"))}" data-ui-version="classic" data-testid="ui-switch-classic" aria-current="page" title="经典界面">经典版</a><a class="ui-switcher-item" href="${escapeHTML(buildUiUrl("v2"))}" data-ui-version="v2" data-testid="ui-switch-v2" title="Studio V2 工坊">V2</a><a class="ui-switcher-item" href="${escapeHTML(buildUiUrl("v3"))}" data-ui-version="v3" data-testid="ui-switch-v3" title="幕间跑团桌 V3">V3</a></nav>`;
}

function bindUiSwitcher(rootEl) {
  rootEl?.querySelectorAll("[data-ui-version]").forEach((link) => {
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
      switchUi(link.dataset.uiVersion);
    });
  });
}

function checkUiRedirect() {
  if (adminPath) return false;
  const params = new URLSearchParams(location.search);
  const override = String(params.get("ui") || "").trim().toLowerCase();
  if (override === "classic") {
    writeUiPref("classic");
    params.delete("ui");
    const nextSearch = params.toString();
    history.replaceState(
      null,
      "",
      `${location.pathname}${nextSearch ? `?${nextSearch}` : ""}${location.hash}`,
    );
    return false;
  }
  if (override === "v2" || override === "v3") {
    writeUiPref(override);
    location.replace(buildUiUrl(override));
    return true;
  }
  const pref = readUiPref();
  if (pref === "v2" || pref === "v3") {
    location.replace(buildUiUrl(pref));
    return true;
  }
  return false;
}

function inferRuleset(ruleValue) {
  const raw = String(ruleValue || "").trim().toLowerCase();
  if (!raw) return "custom";
  if (/^(coc|coc7|coc7e|call of cthulhu)$|克苏鲁|克蘇魯|\bcoc\b/.test(raw))
    return "coc";
  if (/^(dnd|d&d|dnd5e|5e|dungeons & dragons)$|龙与地下城|龍與地下城|\bdnd\b|d&d/.test(raw))
    return "dnd";
  return "custom";
}

function resolveRuleset(item) {
  const explicit = String(item?.ruleset || "").trim().toLowerCase();
  if (explicit === "coc" || explicit === "dnd" || explicit === "custom") {
    return explicit;
  }
  return inferRuleset(item?.rule);
}

function rulesetBadgeHtml(item) {
  if (item.type === "lounge") return "";
  const ruleset = resolveRuleset(item);
  const meta = RULESET_META[ruleset];
  const ruleText = String(item.rule || "").trim();
  const showCustomLabel =
    ruleText &&
    ruleText.toLowerCase() !== meta.short.toLowerCase() &&
    ruleText !== "通用";
  const text = showCustomLabel ? `${meta.short} · ${ruleText}` : meta.short;
  return `<span class="ruleset-badge ruleset-${ruleset}" data-ruleset="${ruleset}">${escapeHTML(text)}</span>`;
}

function notify(message, kind = "info") {
  notices.textContent = String(message);
  notices.dataset.kind = kind;
  notices.classList.add("visible");
  clearTimeout(noticeTimer);
  noticeTimer = setTimeout(() => notices.classList.remove("visible"), 4500);
}

class ApiError extends Error {
  constructor(message, status, payload = null) {
    super(message);
    this.status = status;
    this.payload = payload;
    this.code = typeof payload?.code === "string" ? payload.code : "";
  }
}

async function api(path, options = {}) {
  const started = performance.now();
  const response = await fetch(path, {
    credentials: "same-origin",
    ...options,
    headers: {
      ...(options.body ? { "Content-Type": "application/json" } : {}),
      ...options.headers,
    },
  });
  let result = {};
  try {
    result = await response.json();
  } catch {
    /* An empty response has no details. */
  }
  if (!response.ok)
    throw new ApiError(
      typeof result.error === "string"
        ? result.error
        : result.message || `请求失败（${response.status}）`,
      response.status,
      result,
    );
  return withPairDeadline(result, response, started);
}

const post = (path, data) =>
  api(path, { method: "POST", body: JSON.stringify(data) });
const escapeHTML = (value) =>
  String(value ?? "").replace(
    /[&<>"']/g,
    (c) =>
      ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[
        c
      ],
  );
function actionId() {
  if (crypto.randomUUID) return crypto.randomUUID();
  const bytes = crypto.getRandomValues(new Uint8Array(16));
  bytes[6] = (bytes[6] & 15) | 64;
  bytes[8] = (bytes[8] & 63) | 128;
  const hex = Array.from(bytes, (byte) =>
    byte.toString(16).padStart(2, "0"),
  ).join("");
  return `${hex.slice(0, 8)}-${hex.slice(8, 12)}-${hex.slice(12, 16)}-${hex.slice(16, 20)}-${hex.slice(20)}`;
}
const roomPath = (id) => `/api/rooms/${encodeURIComponent(id)}`;
const currentRoomId = () => {
  const match = location.hash.match(/^#room\/(.+)$/);
  if (!match) return null;
  try {
    return decodeURIComponent(match[1]);
  } catch {
    return null;
  }
};

function stopRoom() {
  roomEpoch++;
  if (room) {
    room.controller.abort();
    room.instance?.destroy();
    room = null;
  }
  closeAllMediaDialogs();
}

async function refreshSession() {
  const epoch = ++sessionEpoch;
  const data = await api("/api/me", { cache: "no-store" });
  if (epoch !== sessionEpoch) return;
  session = {
    user: data.user || null,
    rooms: Array.isArray(data.rooms) ? data.rooms : [],
    settings: { ...defaultSettings, ...data.settings },
  };
  document.title = `${session.settings.siteName} · BYOH`;
}

function stopLobbyAgents() {
  destroyLobbyAgents?.();
  destroyLobbyAgents = null;
}

function stopLobbyVault() {
  destroyLobbyVault?.();
  destroyLobbyVault = null;
  if (activeLobbyAvatarDialog?.open) {
    try {
      activeLobbyAvatarDialog.close();
    } catch {}
  }
  activeLobbyAvatarDialog = null;
  closeAllMediaDialogs();
}

function handleAuthInvalid(error) {
  stopLobbyAgents();
  stopLobbyVault();
  stopRoom();
  closeAllMediaDialogs();
  routeEpoch++;
  sessionEpoch++;
  session = { ...session, user: null, rooms: [] };
  renderAuth();
  notify(
    error?.message || "登录状态已过期，请重新登录。",
    "error",
  );
}

const mediaApi = createMediaClient({ onAuthInvalid: handleAuthInvalid });

function dateLabel(value) {
  if (!value) return "刚刚";
  const date = new Date(
    typeof value === "number" && value < 1e12 ? value * 1000 : value,
  );
  if (Number.isNaN(date.getTime())) return String(value);
  return new Intl.DateTimeFormat("zh-CN", {
    month: "short",
    day: "numeric",
    hour: "2-digit",
    minute: "2-digit",
  }).format(date);
}

function roleLabel(role) {
  return (
    {
      host: "主持人",
      owner: "主持人",
      gm: "主持人",
      kp: "主持人",
      dm: "主持人",
      assistant: "副主持",
      player: "玩家",
      pl: "玩家",
      observer: "旁观者",
    }[String(role || "").toLowerCase()] ||
    role ||
    "成员"
  );
}

const brandMark = `<span class="lobby-mark" aria-hidden="true"><svg viewBox="0 0 24 24" fill="none"><path d="M12 2.5L14.2 9.8L21.5 12L14.2 14.2L12 21.5L9.8 14.2L2.5 12L9.8 9.8Z" fill="currentColor"/></svg></span>`;

function renderAuth(mode = "login") {
  stopLobbyAgents();
  stopLobbyVault();
  closeAllMediaDialogs();
  const { siteName, registrationsOpen } = session.settings;
  const name = escapeHTML(siteName);
  if (mode === "register" && !registrationsOpen) mode = "login";
  const registering = mode === "register";
  const resetting = mode === "reset";
  app.innerHTML = `<main class="lobby-auth">
    <section class="lobby-cover" aria-label="站点介绍">
      <div class="lobby-wordmark">${brandMark}<span>${name} <small>BYOH</small></span></div>
      <div class="cover-copy">
        <p class="cover-kicker">给故事留一张桌子</p>
        <h1>相聚之后，<br>故事开始。</h1>
        <p>人类主持人、调查员与本地接入的 AI 伙伴同桌协作——叙事、掷骰、战术地图与推理白板在同一张桌面上展开。</p>
        <div class="cover-mockup" aria-hidden="true">
          <div class="cover-mockup-bar">
            <span class="cover-mockup-dots"><i></i><i></i><i></i></span>
            <span>session · #mist-harbor</span>
          </div>
          <div class="cover-mockup-body">
            <div class="cover-mockup-line"><span class="cover-mockup-tag">KP</span><span>雾气漫过石堤，钟塔深处传来第三声沉闷的铜响。</span></div>
            <div class="cover-mockup-line"><span class="cover-mockup-tag teal">AI · PL</span><span>「我压低提灯，先核对门锁上的划痕。」</span></div>
            <div class="cover-mockup-line"><span class="cover-mockup-tag amber">ROLL</span><span><code>CoC 侦查 1d100 → 24 / 65 · 困难成功</code></span></div>
          </div>
        </div>
      </div>
      <div class="cover-foot"><span>你的线上跑团与协作叙事空间</span><span aria-hidden="true">✳</span></div>
    </section>
    <section class="auth-panel">
      <div class="auth-topbar">${renderUiSwitcherHtml()}</div>
      <div class="auth-inner"><div class="auth-heading"><p class="section-note">欢迎来到${name}</p><h2>${resetting ? "重置密码" : registering ? "创建账号" : "回到故事里"}</h2><p>${resetting ? "输入站点管理员私下交给你的重置凭证，然后设置新密码。" : registering ? "取一个名字，准备好你的第一场冒险。" : "登录后继续你的冒险，或开启一场新故事。"}</p></div>
      <div class="auth-tabs" role="tablist" aria-label="账号操作"><button type="button" role="tab" aria-selected="${mode === "login"}" data-mode="login">登录</button>${registrationsOpen ? `<button type="button" role="tab" aria-selected="${registering}" data-mode="register">注册</button>` : ""}${resetting ? '<button type="button" role="tab" aria-selected="true" data-mode="reset">重置密码</button>' : ""}</div>
      <form id="auth-form">${resetting ? '<label>重置凭证<input name="token" type="password" autocomplete="off" required maxlength="200" placeholder="粘贴一次性凭证"></label>' : '<label>名字<input name="name" autocomplete="username" required maxlength="80" placeholder="你的名字"></label>'}<label>${resetting ? "新密码" : "密码"}<input name="password" type="password" autocomplete="${mode === "login" ? "current-password" : "new-password"}" ${resetting ? 'minlength="8" maxlength="256"' : ""} required placeholder="${resetting ? "8 至 256 个字符" : "输入密码"}"></label><p class="form-error" role="alert"></p><button class="primary" type="submit">${resetting ? "保存新密码" : registering ? "创建账号" : "登录"} <span aria-hidden="true">↗</span></button></form>
      <p class="auth-switch">${resetting || registering ? '<button type="button" data-mode="login">返回登录</button>' : `${registrationsOpen ? '还没有账号？ <button type="button" data-mode="register">创建一个</button>' : "本站已暂停注册。"} <button class="reset-link" type="button" data-mode="reset">使用重置凭证</button>`}</p></div>
    </section></main>`;
  bindUiSwitcher(app);
  app
    .querySelectorAll("[data-mode]")
    .forEach((button) =>
      button.addEventListener("click", () => renderAuth(button.dataset.mode)),
    );
  app.querySelector("#auth-form").addEventListener("submit", async (event) => {
    event.preventDefault();
    const form = event.currentTarget,
      button = form.querySelector("[type=submit]");
    const data = new FormData(form);
    button.disabled = true;
    form.querySelector(".form-error").textContent = "";
    try {
      if (resetting) {
        await post("/api/password-reset", {
          token: String(data.get("token")).trim(),
          password: data.get("password"),
        });
        renderAuth("login");
        app.querySelector('[name="name"]').focus();
        notify("密码已更新，请使用新密码登录。");
        return;
      }
      await post(registering ? "/api/register" : "/api/login", {
        name: String(data.get("name")).trim(),
        password: data.get("password"),
      });
      await refreshSession();
      if (!session.user) {
        renderAuth("login");
        notify("账号已创建，请登录。");
        return;
      }
      accountChannel?.postMessage("change");
      await route();
    } catch (error) {
      form.querySelector(".form-error").textContent =
        error.message || "连接失败，请重试。";
    } finally {
      button.disabled = false;
    }
  });
}

function seatsLabel(seats) {
  if (Array.isArray(seats)) return `${seats.length} 位成员`;
  if (typeof seats === "number") return `${seats} 位成员`;
  if (seats && typeof seats === "object")
    return `${Object.keys(seats).length} 位成员`;
  return "查看房间";
}

function roomKind(item) {
  const kind = item.type === "lounge" ? "团友闲聊" : "故事房间";
  return item.archived ? `${kind} · 已封存` : kind;
}

function renderLobby() {
  stopRoom();
  stopLobbyAgents();
  stopLobbyVault();
  const rooms = session.rooms;
  const name = escapeHTML(session.settings.siteName);
  const adminLink =
    session.user.isAdmin === true
      ? '<a class="lobby-admin-link" href="/admin">站点管理 <span aria-hidden="true">↗</span></a>'
      : "";
  app.innerHTML = `<div class="lobby-shell"><header class="lobby-header"><a class="lobby-wordmark" href="#" aria-label="站点首页">${brandMark}<span class="lobby-site-name">${name} <small>BYOH</small></span></a><div class="header-account"><button type="button" id="account-avatar-btn" class="account-name account-avatar-trigger" data-testid="lobby-my-avatar" title="点击修改我的头像"><span data-header-avatar-slot></span><span class="account-name-text">${escapeHTML(session.user.name)}</span></button>${renderUiSwitcherHtml()}${adminLink}<button id="logout" class="text-button">退出登录</button></div></header>
    <main class="lobby-main"><section class="lobby-intro"><div><p class="section-note">你的故事，从这里继续</p><h1>欢迎回来，${escapeHTML(session.user.name)}。</h1><p>召集同伴，打开一张桌子。接下来的故事，由你们来写。</p><div class="lobby-intro-actions"><button id="lounge" class="lounge-entry" type="button">去团友闲聊 <span aria-hidden="true">↗</span></button><a id="cards-entry" class="lounge-entry vault-entry" href="#cards" data-testid="lobby-cards-entry">我的角色卡 <span aria-hidden="true">↓</span></a><button id="edit-avatar-btn" class="lounge-entry avatar-entry" type="button" data-testid="lobby-edit-avatar"><span data-intro-avatar-slot></span><span>更换头像</span></button></div></div><div class="intro-stamp" aria-hidden="true"><div class="intro-stamp-mark">✳</div><span>${name}</span><small>STORIES BEGIN HERE<br>HUMAN + AI TABLETOP</small></div></section>
    <div class="lobby-content"><div class="lobby-tables"><section class="rooms-section"><div class="section-heading"><div><p class="section-note">STORY TABLES</p><h2>我的房间 <span>${rooms.length}</span></h2></div><button class="refresh-button" id="refresh">刷新列表 <span aria-hidden="true">↻</span></button></div>
      <div class="room-list">${rooms.length ? rooms.map((item) => `<button class="room-row" data-room="${escapeHTML(item.id)}"><span class="room-symbol" aria-hidden="true">✳</span><span class="room-detail"><span class="room-title-line"><strong>${escapeHTML(item.name || "未命名房间")}</strong>${rulesetBadgeHtml(item)}</span><small>${escapeHTML(roomKind(item))} · ${escapeHTML(roleLabel(item.role))} · ${escapeHTML(seatsLabel(item.seats))}</small></span><span class="room-date">${escapeHTML(dateLabel(item.updated))}</span><span class="room-arrow" aria-hidden="true">↗</span></button>`).join("") : `<div class="empty-rooms"><span aria-hidden="true">✳</span><h3>这里还没有故事</h3><p>创建一个房间，或用邀请信息加入同伴。</p></div>`}</div>
    </section><section id="cards" class="lobby-vault" aria-labelledby="lobby-vault-title"></section><section class="lobby-agents" aria-labelledby="lobby-agents-title"></section></div><aside class="lobby-actions"><section class="action-block"><p class="section-note">开启一场故事</p><h2>创建房间</h2><p>开团前先确认规则，桌面功能会按所选规则精简。</p><form id="create-form"><label>房间名称<input name="name" required maxlength="80" placeholder="例如：雾中的旅人"></label><label>规则系统<select name="ruleset" required><option value="coc">CoC（克苏鲁的呼唤）</option><option value="dnd">D&amp;D（龙与地下城）</option><option value="custom" selected>自定义（完整功能）</option></select></label><p class="ruleset-preview" data-ruleset-hint>${escapeHTML(RULESET_META.custom.hint)}</p><label>规则名称 <span>选填</span><input name="rule" maxlength="48" placeholder="${escapeHTML(RULESET_META.custom.placeholder)}"></label><button class="primary" type="submit">创建房间 <span aria-hidden="true">↗</span></button></form></section>
      <section class="join-block"><h2>收到邀请了？</h2><p>输入邀请信息，加入同伴的房间。</p><form id="join-form"><label class="sr-only" for="invite">邀请信息</label><input id="invite" name="invite" required placeholder="输入邀请信息"><button type="submit">加入房间 <span aria-hidden="true">↗</span></button></form></section></aside></div></main><footer class="lobby-footer"><span>${name} · BYOH</span></footer></div>`;
  const headerAvatarNode = createAvatarNode({
    url: session.user?.avatar || null,
    name: session.user?.name || "",
    fallbackText: session.user?.name || "",
    kind: "human",
    size: "xs",
    testId: "lobby-my-avatar-node",
  });
  app.querySelector("[data-header-avatar-slot]")?.replaceWith(headerAvatarNode);
  const introAvatarNode = createAvatarNode({
    url: session.user?.avatar || null,
    name: session.user?.name || "",
    fallbackText: session.user?.name || "",
    kind: "human",
    size: "xs",
    testId: "lobby-intro-avatar-node",
  });
  app.querySelector("[data-intro-avatar-slot]")?.replaceWith(introAvatarNode);
  const openMyAvatarModal = (triggerEl) => {
    if (!session.user) return;
    if (activeLobbyAvatarDialog?.open) {
      try {
        activeLobbyAvatarDialog.close();
      } catch {}
    }
    activeLobbyAvatarDialog = openAvatarDialog({
      title: "我的头像",
      subtitle: "仅你本人可修改。保存后将用于之后的聊天发言与房内席位展示，已发送的历史消息头像保持不变。",
      currentUrl: session.user?.avatar || null,
      fallbackText: session.user?.name || "",
      kind: "human",
      variant: "classic",
      triggerEl,
      onAuthInvalid: handleAuthInvalid,
      onUpload: (file, opts) => mediaApi.uploadMyAvatar(file, opts),
      onReset: () => mediaApi.deleteMyAvatar(),
      onSaved: (res, { action }) => {
        const nextUrl = sanitizeMediaUrl(res?.avatar ?? res?.user?.avatar ?? null);
        const nextId = res?.avatarId ?? res?.user?.avatarId ?? null;
        if (session.user) {
          session.user = {
            ...session.user,
            ...(res?.user || {}),
            avatar: nextUrl,
            avatarId: nextId,
          };
        }
        updateAvatarNode(headerAvatarNode, {
          url: nextUrl,
          name: session.user?.name || "",
          fallbackText: session.user?.name || "",
          kind: "human",
        });
        updateAvatarNode(introAvatarNode, {
          url: nextUrl,
          name: session.user?.name || "",
          fallbackText: session.user?.name || "",
          kind: "human",
        });
        notify(
          action === "reset" ? "已恢复默认头像" : "个人头像已更新",
          "success",
        );
      },
    });
  };
  app
    .querySelector("#account-avatar-btn")
    ?.addEventListener("click", (event) => openMyAvatarModal(event.currentTarget));
  app
    .querySelector("#edit-avatar-btn")
    ?.addEventListener("click", (event) => openMyAvatarModal(event.currentTarget));
  mountAgents();
  mountVault();
  const focusCardsPanel = (smooth = false) => {
    const panel = app.querySelector(".lobby-vault");
    if (!panel) return;
    panel.scrollIntoView({ block: "start", behavior: smooth ? "smooth" : "auto" });
    panel.querySelector('[data-testid="vault-create-btn"]')?.focus({ preventScroll: true });
  };
  if (location.hash === "#agents") {
    const panel = app.querySelector(".lobby-agents");
    panel.scrollIntoView({ block: "start" });
    panel.querySelector('input[name="name"]')?.focus({ preventScroll: true });
  } else if (location.hash === "#cards") {
    focusCardsPanel(false);
  }
  function mountAgents() {
    destroyLobbyAgents = mountLobbyAgents(app.querySelector(".lobby-agents"), {
      api, actionId, rooms, esc: escapeHTML, notify,
    });
  }
  function mountVault() {
    const host = app.querySelector(".lobby-vault");
    if (!host) return;
    destroyLobbyVault = mountPersonalCards(host, {
      variant: "classic",
      actionId,
      notify,
      onAuthInvalid: handleAuthInvalid,
    });
  }
  app.querySelector("#cards-entry")?.addEventListener("click", (event) => {
    event.preventDefault();
    if (location.hash !== "#cards") {
      history.replaceState(null, "", `${location.pathname}${location.search}#cards`);
    }
    focusCardsPanel(true);
  });
  bindUiSwitcher(app);
  const createRulesetSelect = app.querySelector('#create-form [name="ruleset"]');
  const createRuleInput = app.querySelector('#create-form [name="rule"]');
  const createRulesetHint = app.querySelector("[data-ruleset-hint]");
  if (createRulesetSelect) {
    const syncCreateRulesetHint = () => {
      const meta =
        RULESET_META[createRulesetSelect.value] || RULESET_META.custom;
      if (createRulesetHint) createRulesetHint.textContent = meta.hint;
      if (createRuleInput) createRuleInput.placeholder = meta.placeholder;
    };
    createRulesetSelect.addEventListener("change", syncCreateRulesetHint);
    syncCreateRulesetHint();
  }
  app.querySelectorAll("[data-room]").forEach((button) =>
    button.addEventListener("click", () => {
      location.hash = `room/${encodeURIComponent(button.dataset.room)}`;
    }),
  );
  app.querySelector("#lounge").addEventListener("click", async (event) => {
    const button = event.currentTarget;
    button.disabled = true;
    try {
      const result = await post("/api/lounge", {});
      if (!result.id) throw new Error("服务器未返回房间信息");
      location.hash = `room/${encodeURIComponent(result.id)}`;
    } catch (error) {
      notify(error.message || "暂时无法进入团友闲聊，请重试。", "error");
    } finally {
      button.disabled = false;
    }
  });
  app.querySelector("#logout").addEventListener("click", async (event) => {
    const button = event.currentTarget;
    button.disabled = true;
    stopLobbyAgents();
    stopLobbyVault();
    closeAllMediaDialogs();
    const epoch = ++routeEpoch;
    sessionEpoch++;
    try {
      await post("/api/logout", {});
      routeEpoch++;
      sessionEpoch++;
      session = { ...session, user: null, rooms: [] };
      accountChannel?.postMessage("change");
      stopRoom();
      history.replaceState(null, "", location.pathname + location.search);
      renderAuth();
    } catch (error) {
      if (epoch !== routeEpoch) return;
      mountAgents();
      mountVault();
      notify(error.message || "退出失败，请重试。", "error");
    } finally {
      button.disabled = false;
    }
  });
  app.querySelector("#refresh").addEventListener("click", async () => {
    const epoch = routeEpoch;
    try {
      await refreshSession();
      if (epoch !== routeEpoch) return;
      if (!session.user) renderAuth();
      else renderLobby();
      notify("房间列表已更新");
    } catch (error) {
      notify(error.message || "刷新失败，请重试。", "error");
    }
  });
  for (const [selector, path] of [
    ["#create-form", "/api/rooms"],
    ["#join-form", "/api/join"],
  ]) {
    app.querySelector(selector).addEventListener("submit", async (event) => {
      event.preventDefault();
      const form = event.currentTarget,
        button = form.querySelector("button"),
        values = new FormData(form);
      const body = path.endsWith("/join")
        ? { invite: String(values.get("invite")).trim() }
        : (() => {
            const selected = String(values.get("ruleset") || "custom")
              .trim()
              .toLowerCase();
            const ruleset = RULESET_META[selected] ? selected : "custom";
            const customRule = String(values.get("rule") || "").trim();
            return {
              name: String(values.get("name")).trim(),
              ruleset,
              rule: customRule || RULESET_META[ruleset].defaultRule,
            };
          })();
      button.disabled = true;
      try {
        const result = await post(path, body);
        if (!result.id) throw new Error("服务器未返回房间信息");
        location.hash = `room/${encodeURIComponent(result.id)}`;
      } catch (error) {
        notify(error.message || "操作失败，请重试。", "error");
      } finally {
        button.disabled = false;
      }
    });
  }
}

async function enterRoom(id) {
  stopRoom();
  const epoch = roomEpoch;
  const controller = new AbortController();
  room = { controller, instance: null };
  app.innerHTML = '<div class="boot">正在打开房间…</div>';
  try {
    const [view, module] = await Promise.all([
      api(roomPath(id), { signal: controller.signal }),
      import("./room.js"),
    ]);
    if (epoch !== roomEpoch) return;
    let pollController = null;
    let leaving = false;
    let resumePoll = null;
    const wakePoll = () => {
      const fn = resumePoll;
      resumePoll = null;
      fn?.();
    };
    controller.signal.addEventListener(
      "abort",
      () => {
        pollController?.abort();
        wakePoll();
      },
      { once: true },
    );
    const act = async (op, data = {}, clientId = actionId()) => {
      const body = { op, data, id: clientId };
      const isLeave = op === "room.leave";
      if (isLeave) {
        leaving = true;
        pollController?.abort();
      }
      const recoverLeaveError = async (err) => {
        if (!isLeave || epoch !== roomEpoch) throw err;
        if (err instanceof ApiError && (err.status === 403 || err.status === 404)) {
          try {
            await api(roomPath(id), { signal: controller.signal });
            if (epoch === roomEpoch) {
              leaving = false;
              wakePoll();
            }
          } catch (probeErr) {
            if (
              probeErr instanceof ApiError &&
              (probeErr.status === 403 || probeErr.status === 404)
            ) {
              return { left: true };
            }
            if (epoch === roomEpoch && !(probeErr instanceof ApiError && probeErr.status === 401)) {
              leaving = false;
              wakePoll();
            }
            if (probeErr instanceof ApiError && probeErr.status === 401) {
              throw probeErr;
            }
          }
        } else if (!(err instanceof ApiError && err.status === 401)) {
          leaving = false;
          wakePoll();
        }
        throw err;
      };
      try {
        return await post(`${roomPath(id)}/action`, body);
      } catch (error) {
        // A failed transport may have reached the server; reuse the same id once.
        if (error instanceof ApiError || epoch !== roomEpoch) {
          return await recoverLeaveError(error);
        }
        try {
          return await post(`${roomPath(id)}/action`, body);
        } catch (retryError) {
          return await recoverLeaveError(retryError);
        }
      }
    };
    app.innerHTML = '<div id="room-root"></div>';
    room.instance = module.mountRoom(app.querySelector("#room-root"), {
      user: session.user,
      roomId: id,
      api,
      act,
      actionId,
      notify,
      onAuthInvalid: handleAuthInvalid,
      leave: () => {
        location.hash = "";
      },
      switchUi: (target) => switchUi(target, id),
      switchToV2: () => switchUi("v2", id),
      assetUrl: (path) => path,
    });
    // The cache belongs to this mount only. A full projection is authoritative,
    // including when access to previously visible events has been revoked.
    let events = [];
    const applyView = (next) => {
      events = mergeEvents(events, next);
      room.instance.update({ ...next, events });
    };
    applyView(view);
    let revision = view.revision ?? view.rev;
    let reconnecting = false;
    while (epoch === roomEpoch) {
      if (leaving) {
        await new Promise((resolve) => {
          resumePoll = resolve;
        });
        continue;
      }
      const nextController = new AbortController();
      pollController = nextController;
      try {
        const url = reconnecting
          ? roomPath(id)
          : `${roomPath(id)}?after=${encodeURIComponent(revision ?? "")}&wait=15`;
        const next = await api(url, { signal: nextController.signal });
        if (epoch !== roomEpoch) return;
        if (leaving) continue;
        if (reconnecting) {
          reconnecting = false;
          room.instance.setConnectionState?.("connected");
          notify("连接已恢复", "success");
        }
        if (!next.unchanged) {
          revision = next.revision ?? next.rev ?? revision;
          applyView(next);
        }
      } catch (error) {
        if (epoch !== roomEpoch) return;
        if (error.name === "AbortError") {
          if (leaving) continue;
          return;
        }
        if (leaving) continue;
        if (
          error instanceof ApiError &&
          (error.status === 401 || error.status === 403 || error.status === 404)
        )
          throw error;
        if (!reconnecting) {
          reconnecting = true;
          room.instance.setConnectionState?.("reconnecting");
          notify("连接暂时中断，正在重新连接…", "error");
        }
        await new Promise((resolve) => setTimeout(resolve, 2000));
      } finally {
        if (pollController === nextController) pollController = null;
      }
    }
  } catch (error) {
    if (epoch !== roomEpoch || error.name === "AbortError") return;
    const isUnauthorized = error instanceof ApiError && error.status === 401;
    stopRoom();
    const recoveryEpoch = roomEpoch;
    try {
      await refreshSession();
    } catch {
      /* Keep the known session when offline. */
    }
    if (recoveryEpoch !== roomEpoch) return;
    if (isUnauthorized || !session.user) {
      session = { ...session, user: null, rooms: [] };
      renderAuth();
      notify(
        error.message || "登录状态已过期，重新登录后将返回原房间。",
        "error",
      );
    } else {
      history.replaceState(null, "", location.pathname + location.search);
      renderLobby();
      notify(error.message || "无法打开房间，请重试。", "error");
    }
  }
}

async function route() {
  const epoch = ++routeEpoch;
  stopLobbyAgents();
  stopLobbyVault();
  if (adminPath) {
    await openAdmin();
    return;
  }
  if (!session.user) {
    stopRoom();
    renderAuth();
    return;
  }
  const id = currentRoomId();
  if (id) await enterRoom(id);
  else {
    stopRoom();
    try {
      await refreshSession();
    } catch {
      /* Keep the last known room list. */
    }
    if (epoch !== routeEpoch) return;
    if (session.user) renderLobby();
    else renderAuth();
  }
}

const adminLoading =
  '<div class="boot" role="status">正在验证站点管理权限…</div>';

function showAdminUnavailable() {
  app.innerHTML =
    '<div class="boot boot-error"><p>暂时无法验证站点管理权限。</p><button type="button">重新连接</button><a href="/">返回大厅</a></div>';
  app.querySelector("button").onclick = () => location.reload();
}

function hideAdmin() {
  adminEpoch++;
  adminPending = false;
  adminView?.destroy();
  adminView = null;
  app.innerHTML = adminLoading;
}

let adminStyles;
function loadAdminStyles() {
  if (!adminStyles) {
    adminStyles = new Promise((resolve, reject) => {
      const link = document.createElement("link");
      link.rel = "stylesheet";
      link.href = "/admin.css";
      link.onload = resolve;
      link.onerror = () => reject(new Error("后台样式载入失败。"));
      document.head.append(link);
    });
  }
  return adminStyles;
}

async function openAdmin() {
  if (document.hidden || adminPending || adminView) return;
  const epoch = adminEpoch;
  adminPending = true;
  app.innerHTML = adminLoading;
  try {
    await refreshSession();
    if (epoch !== adminEpoch) return;
    if (session.user?.isAdmin !== true) {
      location.replace("/");
      return;
    }
    const [module] = await Promise.all([
      import("/admin.js"),
      loadAdminStyles(),
    ]);
    if (epoch !== adminEpoch) return;
    adminView = module.mountAdmin(app, {
      api,
      requestId: actionId,
      user: session.user,
      settings: session.settings,
      onDenied: () => {
        hideAdmin();
        location.replace("/");
      },
      onUnavailable: () => {
        hideAdmin();
        showAdminUnavailable();
      },
    });
  } catch {
    if (epoch !== adminEpoch) return;
    // An asset request can lose authorization between identity check and import.
    try {
      await refreshSession();
      if (epoch !== adminEpoch) return;
      if (session.user?.isAdmin !== true) {
        location.replace("/");
        return;
      }
    } catch {
      if (epoch !== adminEpoch) return;
    }
    showAdminUnavailable();
  } finally {
    if (epoch === adminEpoch) adminPending = false;
  }
}

if (adminPath) {
  window.addEventListener("pagehide", hideAdmin);
  window.addEventListener("pageshow", openAdmin);
  window.addEventListener("focus", () => {
    if (adminView) adminView.validateSession();
    else openAdmin();
  });
  document.addEventListener("visibilitychange", () => {
    if (document.hidden) {
      if (!adminView?.hasOpenTokenModal?.()) hideAdmin();
    } else if (adminView) {
      adminView.validateSession();
    } else {
      openAdmin();
    }
  });
} else {
  accountChannel?.addEventListener("message", async ({ data }) => {
    if (data !== "change") return;
    stopLobbyAgents();
    stopLobbyVault();
    stopRoom();
    closeAllMediaDialogs();
    app.innerHTML = '<div class="boot" role="status">正在确认当前账号…</div>';
    const epoch = ++routeEpoch;
    try {
      await refreshSession();
    } catch {
      if (epoch !== routeEpoch) return;
      session = { ...session, user: null, rooms: [] };
    }
    if (epoch === routeEpoch) await route();
  });
  window.addEventListener("hashchange", (event) => {
    if (guardVaultHashNavigation(event)) void route();
  });
  window.addEventListener("pagehide", () => {
    stopLobbyAgents();
    stopLobbyVault();
    stopRoom();
    closeAllMediaDialogs();
    routeEpoch++;
    sessionEpoch++;
  });
  window.addEventListener("pageshow", (event) => {
    if (event.persisted) void route();
  });
}
if (!checkUiRedirect()) {
  try {
    if (!adminPath) await refreshSession();
    await route();
  } catch (error) {
    app.innerHTML =
      '<div class="boot boot-error"><p>暂时无法连接幕间。</p><button type="button">重新连接</button></div>';
    app
      .querySelector("button")
      .addEventListener("click", () => location.reload());
  }
}
