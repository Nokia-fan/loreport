import { bindHostWake } from "/host-wake.js";
import { createMentionInbox, decorateMention } from "./mentions.js";
import { createLibraryEntry } from "/library.js";
import { renderGame } from "./game.js";
import { renderScenes } from "./scenes.js";
import { agentAddress, agentInstructions, copyAgentInstructions, inviteSiteInfo, legacyAiSeatNote, mentionNotice } from "./agents.js";
import {
  buildChatIdempotencyKey,
  buildEventMediaSignature,
  createAttachmentQueue,
  createMediaClient,
  encodePortrayalValue,
  isPersistedNpcId,
  moduleNpc,
  normalizeAttachments,
  normalizeDesktopBackground,
  normalizeNpcIdentities,
  resolvePortrayalSelection,
  sanitizeMediaUrl,
} from "./media-shared.js";
import {
  bindComposerMediaInputs,
  closeAllMediaDialogs,
  createAvatarNode,
  createBackdropController,
  createComposerAttachmentsBar,
  createPortrayalControl,
  openAvatarDialog,
  openBackdropDialog,
  openImageLightbox,
  openNpcManagerDialog,
  renderMessageAttachments,
  updateAvatarNode,
} from "./media-ui.js";

const esc = (value) =>
  String(value ?? "").replace(
    /[&<>"']/g,
    (c) =>
      ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[
        c
      ],
  );
const labels = {
  kp: "主持人",
  dm: "主持人",
  assistant: "副主持",
  pl: "玩家",
  observer: "旁观者",
  human: "人类",
  ai: "AI",
  online: "在线",
  offline: "离线",
  thinking: "思考中",
  handoff: "待交接",
  handover: "待交接",
  waiting: "待审核",
  standby: "未连接此桌",
  draft: "待审核",
  idle: "空闲",
  read: "只读旁听",
  intervene: "可介入",
  off: "不旁听",
};
const label = (x) => labels[x] || x || "未知";
const shortId = (id) => String(id || "").slice(0, 12);
const identity = (e) => e.identity || e.name || "未知席位";
const color = (id) => {
  let n = 0;
  for (const c of String(id || "")) n = (n * 31 + c.charCodeAt(0)) >>> 0;
  return `hsl(${n % 360} 48% 45%)`;
};
const portraits = {
  persona: "场外本体",
  character: "场内角色",
  host: "中立主持",
  npc: "NPC / 怪物",
  system: "系统",
  private: "私聊",
  terminal: "终端",
};

function portrait(event) {
  if (event.channel === "ooc") return "persona";
  if (event.channel === "system") return "system";
  if (event.channel.startsWith("dm/")) return "private";
  if (event.channel.startsWith("terminal/")) return "terminal";
  if (Object.hasOwn(portraits, event.portrayal)) return event.portrayal;
  return identity(event).startsWith("主持 ·") ? "host" : "character";
}

const portraitColor = (event, style) => {
  if (style === "host") return "#5e6474";
  if (style === "persona") return color(event.seat);
  return color(`${event.seat}/${style}/${identity(event)}`);
};

function proseOnly(text) {
  const closing = { "(": ")", "（": "）" };
  let prose = "";
  let start = 0;
  const stack = [];
  for (let index = 0; index < text.length; index++) {
    const char = text[index];
    if (Object.hasOwn(closing, char)) {
      if (!stack.length) start = index;
      stack.push(closing[char]);
    } else if (stack.length) {
      if (char === stack.at(-1)) stack.pop();
    } else {
      prose += char;
    }
  }
  return (prose + (stack.length ? text.slice(start) : "")).trim();
}
const opts = (list, value) =>
  list
    .map(
      ([v, t]) =>
        `<option value="${esc(v)}" ${String(v) === String(value) ? "selected" : ""}>${esc(t)}</option>`,
    )
    .join("");

const isTemplate = (kind) => kind === "npc" || kind === "monster";
const moduleType = { module: "模组", npc: "NPC 模板", monster: "怪物模板" };
const ROOM_RULESET_META = {
  coc: {
    short: "CoC",
    badge: "CoC 规则",
    workspaceEyebrow: "TABLE TOOLS · CoC",
    workspaceTitle: "调查员桌面",
    defaultRule: "CoC",
    panels: ["game", "scenes", "library", "review"],
  },
  dnd: {
    short: "D&D",
    badge: "D&D 规则",
    workspaceEyebrow: "TABLE TOOLS · D&D",
    workspaceTitle: "冒险者桌面",
    defaultRule: "D&D",
    panels: ["game", "scenes", "library", "review"],
  },
  custom: {
    short: "自定义",
    badge: "自定义规则",
    workspaceEyebrow: "TABLE TOOLS · 自定义",
    workspaceTitle: "游戏桌面",
    defaultRule: "通用",
    panels: ["game", "scenes", "library", "review"],
  },
};

function inferRoomRuleset(ruleValue) {
  const raw = String(ruleValue || "").trim().toLowerCase();
  if (!raw) return "custom";
  if (/^(coc|coc7|coc7e|call of cthulhu)$|克苏鲁|克蘇魯|\bcoc\b/.test(raw))
    return "coc";
  if (
    /^(dnd|d&d|dnd5e|5e|dungeons & dragons)$|龙与地下城|龍與地下城|\bdnd\b|d&d/.test(
      raw,
    )
  )
    return "dnd";
  return "custom";
}

function resolveRoomRuleset(view) {
  const explicit = String(
    view?.ruleset || view?.settings?.ruleset || "",
  )
    .trim()
    .toLowerCase();
  if (explicit === "coc" || explicit === "dnd" || explicit === "custom") {
    return explicit;
  }
  return inferRoomRuleset(view?.settings?.rule);
}

function templateRow(type, value = {}) {
  const remove =
    '<button type="button" class="room-icon-button" data-template-remove aria-label="移除此项">移除</button>';
  if (type === "statuses") {
    return `<div class="room-template-row" data-template-row>
      <label>状态名称<input data-key maxlength="80" value="${esc(value.name || "")}"></label>
      <label>剩余轮数<input data-value type="number" min="0" max="9999" step="1" value="${esc(value.rounds ?? "")}" placeholder="0 为持续"></label>
      <label class="room-check"><input data-public type="checkbox" ${value.public ? "checked" : ""}> 公开显示</label>
      ${remove}
    </div>`;
  }
  const field =
    type === "core"
      ? `<input data-value type="number" step="1" value="${esc(value[1] ?? "")}">`
      : `<textarea data-value rows="2">${esc(value[1] ?? "")}</textarea>`;
  return `<div class="room-template-row" data-template-row><label>条目名称<input data-key maxlength="100" value="${esc(value[0] || "")}" ${type === "core" ? 'placeholder="HP / HP_MAX"' : ""}></label><label>${type === "core" ? "数值" : "内容"}${field}</label>${remove}</div>`;
}

function templatesData(form, appearance) {
  const read = (type) =>
    Array.from(
      form.querySelectorAll(
        `[data-template-group="${type}"] [data-template-row]`,
      ),
    )
      .map((row) => ({
        key: row.querySelector("[data-key]").value.trim(),
        value: row.querySelector("[data-value]").value,
        public: row.querySelector("[data-public]")?.checked,
      }))
      .filter((item) => item.key);
  return {
    appearance,
    core: Object.fromEntries(
      read("core").map(({ key, value }) => [key, Number(value)]),
    ),
    archive: Object.fromEntries(
      read("archive").map(({ key, value }) => [key, value]),
    ),
    statuses: read("statuses").map(({ key, value, public: visible }) => ({
      name: key,
      rounds: Number(value),
      public: visible,
    })),
  };
}

export function mountRoom(root, ctx) {
  let view = {
    seats: [],
    events: [],
    threads: [],
    settings: {},
    modules: [],
    drafts: [],
  };
  let channel = "ic",
    panel = "game",
    destroyed = false,
    game,
    scenes,
    receivedView = false;
  let mention = "",
    audioSource = "",
    effectId = "",
    replayTimer = null,
    replayIndex = 0,
    replayMode = "full",
    sending = false,
    connectionState = "connected",
    composing = false,
    compositionEndedAt = 0,
    backdropPointerDown = false;
  const LOCAL_BGM_MUTED_KEY = "loreport_local_bgm_muted";
  const LOCAL_BGM_VOLUME_KEY = "loreport_local_bgm_volume";
  let localMuted = (() => {
    try {
      return localStorage.getItem(LOCAL_BGM_MUTED_KEY) === "1";
    } catch {
      return false;
    }
  })();
  let localVolume = (() => {
    try {
      const raw = Number(localStorage.getItem(LOCAL_BGM_VOLUME_KEY));
      return Number.isFinite(raw) ? Math.max(0, Math.min(1, raw)) : 1;
    } catch {
      return 1;
    }
  })();
  const saveLocalAudioPrefs = () => {
    try {
      localStorage.setItem(LOCAL_BGM_MUTED_KEY, localMuted ? "1" : "0");
      localStorage.setItem(LOCAL_BGM_VOLUME_KEY, String(localVolume));
    } catch {}
  };
  let unreadInitialized = false;
  const seenEventIds = new Set();
  const seenControlIds = new Set();
  const unreadByChannel = new Map();
  const dom = (tag, cls, text) => {
    const node = document.createElement(tag);
    if (cls) node.className = cls;
    if (text !== undefined && text !== null) node.textContent = String(text);
    return node;
  };
  const syncSelectOptions = (select, pairs, fallback = "") => {
    const sig = JSON.stringify(pairs);
    if (select.dataset.sig === sig) return;
    const current = select.value;
    select.dataset.sig = sig;
    select.replaceChildren(
      ...pairs.map(([value, text]) => {
        const option = dom("option", "", text);
        option.value = String(value);
        return option;
      }),
    );
    if (pairs.some(([value]) => String(value) === current)) {
      select.value = current;
    } else {
      select.value = String(fallback);
    }
  };
  const audio = new Audio();
  audio.preload = "metadata";
  const roomHash = ctx.roomId
    ? `#room/${encodeURIComponent(ctx.roomId)}`
    : location.hash || "";
  root.innerHTML = `<div class="room-shell"><header class="room-header"><div><span class="room-eyebrow">LOREPORT / 跑团工作台</span><div class="room-title-row"><h1 data-room-name>房间</h1><span class="room-ruleset-badge" data-room-ruleset hidden></span></div></div><div class="room-header-actions"><button class="room-icon-button" type="button" data-action="full-chat" aria-pressed="false">聊天全屏</button><span class="room-live"><i></i> <span data-room-state>实时房间</span></span><button class="room-icon-button" data-action="archive" data-archive>结团封存</button><button class="room-icon-button" data-action="freeze" data-freeze>冻结 AI</button><button class="room-icon-button" data-action="invite">邀请</button><button class="room-icon-button" type="button" data-action="room-backdrop" data-backdrop data-testid="room-backdrop-btn">桌面背景</button><button class="room-icon-button" data-action="settings">房间设置</button><button class="room-icon-button room-danger-button" type="button" data-action="leave-room" data-leave-room hidden>退出房间</button><nav class="room-ui-switcher" aria-label="界面切换" data-testid="ui-switcher"><a class="room-ui-switcher-item active" href="/?ui=classic${esc(roomHash)}" data-action="switch-ui" data-ui-version="classic" data-testid="ui-switch-classic" aria-current="page" title="经典界面">经典</a><a class="room-ui-switcher-item" href="/v2/${esc(roomHash)}" data-action="switch-ui" data-ui-version="v2" data-testid="ui-switch-v2" title="Studio V2 工坊">V2</a><a class="room-ui-switcher-item" href="/v3/${esc(roomHash)}" data-action="switch-ui" data-ui-version="v3" data-testid="ui-switch-v3" title="幕间跑团桌 V3">V3</a></nav><button class="room-icon-button" data-action="leave">离开</button></div></header><div class="room-layout"><aside class="room-sidebar"><div data-navigation></div><div data-members></div><div data-audio></div></aside><main class="room-main"><div class="room-main-top"><div><span class="room-eyebrow">ROOM CHANNEL</span><h2 data-channel-title>场内叙事</h2><p data-channel-hint></p></div><button class="room-icon-button" data-action="thread">＋ 新建私聊</button></div><div class="room-thinking-banner" data-thinking-banner role="status" aria-live="polite" hidden><span class="room-thinking-dot" aria-hidden="true"></span><span data-thinking-text></span></div><div class="room-messages-wrap"><div class="room-messages" data-messages tabindex="0" aria-label="聊天消息流"></div><button class="room-jump-bottom" type="button" data-action="scroll-bottom" data-jump-bottom hidden aria-label="回到底部"><span class="room-jump-icon" aria-hidden="true">↓</span><span data-jump-label>回到底部</span><span class="room-jump-badge" data-jump-count hidden>0</span></button></div><div data-composer></div></main><div class="room-divider" role="separator" tabindex="0" aria-label="调整聊天和工具区宽度" aria-orientation="vertical" aria-valuemin="0" aria-valuemax="100" aria-valuenow="38"></div><aside class="room-workspace"><div class="room-workspace-head"><div><span class="room-eyebrow" data-workspace-eyebrow>TABLE TOOLS</span><h2 data-workspace-title>游戏桌面</h2></div><button class="room-icon-button" data-action="expand" title="展开工具区">↗</button></div><div class="room-tabs"><button data-panel="game">战斗与角色</button><button data-panel="scenes">地图与线索</button><button data-panel="library">模组与 NPC</button><button data-panel="review">草稿与记录<span class="room-tab-badge" data-draft-badge hidden></span></button></div><div class="room-workspace-content"><div data-game></div><div data-scenes hidden></div><div data-library hidden></div><div data-review hidden></div></div></aside></div><div data-modal></div></div>`;
  const q = (s) => root.querySelector(s);
  const shell = q(".room-shell");
  const layout = q(".room-layout");
  const divider = q(".room-divider");
  const workspace = q(".room-workspace");
  const fullChat = q('[data-action="full-chat"]');
  const toggleChat = (enabled) => {
    shell.classList.toggle("room-chat-only", enabled);
    fullChat.setAttribute("aria-pressed", String(enabled));
    fullChat.textContent = enabled ? "返回分栏" : "聊天全屏";
  };
  const resizeWorkspace = (width) => {
    const total = layout.clientWidth;
    const sidebar = shell.classList.contains("room-expanded")
      ? 0
      : q(".room-sidebar").offsetWidth;
    const minimum = total > 1100 ? 370 : 300;
    const maximum = total - sidebar - divider.offsetWidth - 320;
    const size = Math.min(maximum, Math.max(minimum, width));
    layout.style.setProperty(
      "--room-workspace-width",
      `${(size / total) * 100}%`,
    );
    divider.setAttribute(
      "aria-valuenow",
      String(Math.round((size / total) * 100)),
    );
  };
  divider.addEventListener("pointerdown", (event) => {
    if (event.button !== 0) return;
    event.preventDefault();
    divider.focus();
    divider.setPointerCapture(event.pointerId);
  });
  divider.addEventListener("pointermove", (event) => {
    if (divider.hasPointerCapture(event.pointerId)) {
      resizeWorkspace(
        layout.getBoundingClientRect().right -
          event.clientX -
          divider.offsetWidth / 2,
      );
    }
  });
  divider.addEventListener("keydown", (event) => {
    const directions = {
      ArrowLeft: 24,
      ArrowRight: -24,
      Home: -Infinity,
      End: Infinity,
    };
    if (!(event.key in directions)) return;
    event.preventDefault();
    resizeWorkspace(workspace.offsetWidth + directions[event.key]);
  });
  const seats = () => view.seats || [];
  const myId = () => (typeof view.me === "object" ? view.me?.id : view.me);
  const mySeat = () =>
    seats().find((s) => s.id === myId()) ||
    (typeof view.me === "object" ? view.me : {});
  const myUser = () => mySeat()?.owner;
  const can = (feature) =>
    mySeat()?.role === "kp" ||
    (mySeat()?.role === "assistant" &&
      (mySeat()?.permissions || []).includes(feature));
  const canManage = () => can("chat");
  const canAddAI = () =>
    mySeat()?.kind === "human" && mySeat().role !== "observer";
  const canAssignRole = () =>
    mySeat()?.kind === "human" &&
    (mySeat().role === "kp" || myUser() === view.owner);
  const managedAIs = () =>
    seats().filter(
      (s) =>
        s.kind === "ai" && s.admin === myUser() && mySeat()?.kind === "human",
    );
  const canOpenTerminal = (seat) =>
    seat?.kind === "ai" &&
    (seat.id === myId() || managedAIs().some((ai) => ai.id === seat.id));
  const thread = () =>
    (view.threads || []).find((t) => channel === `dm/${t.id}`);
  const terminalSeat = () =>
    channel.startsWith("terminal/")
      ? seats().find((s) => s.id === channel.slice(9))
      : null;
  const isStandby = (seat) => seat?.status === "standby";
  const standbyReason = "AI 当前未连接此桌";
  const canWriteThread = () =>
    mySeat()?.role !== "observer" &&
    (thread()?.members.includes(myId()) ||
      (can("secrets") && view.settings?.listen === "intervene"));
  const controlSeats = () =>
    managedAIs().filter(
      (s) =>
        channel === "ic" ||
        channel === "ooc" ||
        channel === `terminal/${s.id}` ||
        (channel.startsWith("dm/") &&
          thread()?.members?.length === 2 &&
          thread().members.includes(s.id) &&
          thread().members.includes(myId())),
    );
  const controlTargets = () => controlSeats().filter((s) => !isStandby(s));
  const notify = (msg, type = "error") => ctx.notify?.(msg, type);
  const mediaApi = createMediaClient({ onAuthInvalid: ctx.onAuthInvalid });
  const canManageNpcs = () =>
    !view.archived &&
    !view.siteArchived &&
    view.kind !== "lounge" &&
    (can("npc") || can("combat"));
  const canSendImages = () =>
    !view.siteArchived &&
    channel !== "system" &&
    !channel.startsWith("terminal/") &&
    !(view.archived && channel === "ic") &&
    !(channel === "ic" && mySeat()?.role === "observer") &&
    !(channel.startsWith("dm/") && !canWriteThread());
  const backdropCtrl = createBackdropController(q(".room-main"), {
    onLoadError: (msg) => {
      if (!destroyed) notify(msg, "error");
    },
  });
  let activeBackdropDialog = null;
  let activeNpcDialog = null;
  let activeSeatAvatarDialog = null;
  let activeModuleAvatarDialog = null;
  const closeDialogSafely = (dlg) => {
    if (dlg?.open) {
      try {
        dlg.close();
      } catch {}
    }
  };
  const runRaw = async (op, data, clientId) => {
    if (view.siteArchived) {
      throw new Error("站点管理员已将房间设为只读");
    }
    const result = await ctx.act(op, data, clientId);
    if (result?.error) {
      const err = new Error(
        typeof result.error === "string"
          ? result.error
          : result.error.message || "操作失败",
      );
      err.payload = result;
      err.code = typeof result.code === "string" ? result.code : "";
      throw err;
    }
    return result;
  };
  const run = async (op, data, clientId) => {
    if (view.siteArchived) {
      notify("站点管理员已将房间设为只读");
      const err = new Error("房间只读");
      err._notified = true;
      throw err;
    }
    try {
      return await runRaw(op, data, clientId);
    } catch (e) {
      notify(e.message || "操作失败");
      try {
        if (e && typeof e === "object") e._notified = true;
      } catch {}
      throw e;
    }
  };
  let modalInvoker;
  let onboarding = null;
  let pairingTimer;
  let credentialSeat;
  let pendingCreation = null;
  let creatingAI = false;
  const clearOnboarding = () => {
    clearTimeout(pairingTimer);
    onboarding = null;
    credentialSeat = null;
  };
  const showModal = (html) => {
    clearOnboarding();
    const mount = q("[data-modal]");
    if (!mount.firstChild) modalInvoker = document.activeElement;
    mount.innerHTML = `<div class="room-overlay" data-action="backdrop"><section class="room-dialog" role="dialog" aria-modal="true" aria-labelledby="room-dialog-title">${html}</section></div>`;
    mount.querySelector(".room-close")?.focus();
  };
  const closeModal = () => {
    clearOnboarding();
    if (replayTimer) {
      clearInterval(replayTimer);
      replayTimer = null;
    }
    q("[data-modal]").replaceChildren();
    if (modalInvoker?.isConnected) modalInvoker.focus();
    modalInvoker = null;
  };
  const modalHead = (title) =>
    `<div class="room-dialog-head"><h2 id="room-dialog-title">${esc(title)}</h2><button type="button" class="room-close" data-action="close" aria-label="关闭">×</button></div>`;
  const canPairSeat = (id) =>
    !view.siteArchived && managedAIs().some((seat) => seat.id === id && !seat.agentId);
  const pairingAllowed = (state) => {
    // The creation receipt can arrive before the room projection lists the seat.
    if (state.created && seats().some((seat) => seat.id === state.seat))
      state.created = false;
    return !view.siteArchived && (state.created || canPairSeat(state.seat));
  };
  const drawOnboarding = (state) => {
    const { supported } = agentAddress();
    const text = state.code
      ? agentInstructions(state.code, `请按指南接入幕间的 AI 席位。${legacyAiSeatNote}`)
      : "";
    const message = !supported
      ? "当前站点使用非本机 HTTP。请从 HTTPS 站点地址打开房间后再生成配对码。"
      : state.issuing
        ? "正在生成一次性配对码…"
        : state.message || "将下方整段文字粘贴给你要接入的 Agent。配对码 10 分钟内有效，仅可使用一次。";
    showModal(
      `${modalHead("连接 Agent")}<p class="room-dialog-intro" role="status">${esc(message)}</p>${
        text
          ? `<textarea class="room-credential room-agent-instructions" aria-label="发给 Agent 的接入文字" readonly rows="5">${esc(text)}</textarea><button type="button" class="room-primary room-agent-copy" data-action="pair-copy">复制给 Agent</button>`
          : ""
      }<div class="room-form-actions">${
        supported
          ? `<button type="button" data-action="pair-issue" ${state.issuing ? "disabled" : ""}>${state.attempted ? "生成新配对码" : "生成配对码"}</button>`
          : ""
      }${state.credential ? '<button type="button" data-action="pair-manual">查看接入凭证</button>' : ""}<button type="button" data-action="close">完成</button></div>`,
    );
    onboarding = state;
    if (text)
      pairingTimer = setTimeout(
        expirePairing,
        Math.max(0, state.pairDeadline - performance.now()),
      );
  };
  const expirePairing = () => {
    onboarding.code = "";
    onboarding.message = "配对码已过期，请生成新配对码。";
    drawOnboarding(onboarding);
  };
  const issuePairing = async (state) => {
    if (state.issuing || !pairingAllowed(state) || !agentAddress().supported)
      return;
    state.issuing = true;
    state.code = "";
    drawOnboarding(state);
    try {
      const result = await run("seat.pair", { seat: state.seat });
      if (result?.code && result.pairDeadline > performance.now()) {
        state.code = result.code;
        state.pairDeadline = result.pairDeadline;
        state.message = "";
      } else {
        state.message = "本次未取得有效配对码，请生成新配对码。";
      }
    } catch {
      state.message = "配对码生成失败，请重试。";
    } finally {
      state.attempted = true;
      state.issuing = false;
      if (onboarding === state && pairingAllowed(state)) {
        drawOnboarding(state);
        q('[data-action="pair-copy"], [data-action="pair-issue"]')?.focus();
      }
    }
  };
  const openOnboarding = (seat, options = {}) => {
    const state = { seat, ...options };
    if (!pairingAllowed(state)) return;
    if (agentAddress().supported) return issuePairing(state);
    drawOnboarding(state);
  };
  const selectSeat = (name, selected = "", list = seats()) =>
    `<select name="${esc(name)}">${opts([["", "请选择"], ...list.map((s) => [s.id, `${s.name} · ${shortId(s.id)}`])], selected)}</select>`;
  const channelLabel = (ch) => {
    if (!ch) return "未知频道";
    if (ch === "ic") return "场内叙事";
    if (ch === "ooc") return view.kind === "lounge" ? "大厅闲聊" : "场外闲聊";
    if (ch === "system") return "系统记录";
    if (ch.startsWith("dm/")) {
      const t = (view.threads || []).find((item) => item.id === ch.slice(3));
      return `私聊 · ${t?.name || "私密对话"}`;
    }
    if (ch.startsWith("terminal/")) {
      const s = seats().find((item) => item.id === ch.slice(9));
      return `终端 · ${s?.name || "AI"}`;
    }
    return ch;
  };
  const syncUnreadCounts = () => {
    const events = view.events || [];
    const controls = view.controls || [];
    if (!unreadInitialized) {
      for (const e of events) seenEventIds.add(e.id);
      for (const c of controls) if (c.id) seenControlIds.add(c.id);
      unreadInitialized = true;
      return;
    }
    const me = myId();
    for (const e of events) {
      if (seenEventIds.has(e.id)) continue;
      seenEventIds.add(e.id);
      if (e.hidden) continue;
      if (e.channel === "system") {
        if (view.kind !== "lounge" && channel !== "ic" && channel !== "system") {
          unreadByChannel.set("ic", (unreadByChannel.get("ic") || 0) + 1);
        }
        continue;
      }
      if (e.seat === me) continue;
      if (
        (e.channel === "ic" ||
          e.channel === "ooc" ||
          e.channel.startsWith("dm/")) &&
        e.channel !== channel
      ) {
        unreadByChannel.set(e.channel, (unreadByChannel.get(e.channel) || 0) + 1);
      }
    }
    for (const c of controls) {
      if (!c.id || seenControlIds.has(c.id)) continue;
      seenControlIds.add(c.id);
      if (!c.seat) continue;
      const termCh = `terminal/${c.seat}`;
      if (termCh === channel || c.speaker === me) continue;
      unreadByChannel.set(termCh, (unreadByChannel.get(termCh) || 0) + 1);
    }
    unreadByChannel.delete(channel);
    const validDms = new Set((view.threads || []).map((t) => `dm/${t.id}`));
    const validTerms = new Set(
      seats()
        .filter((s) => canOpenTerminal(s))
        .map((s) => `terminal/${s.id}`),
    );
    for (const ch of [...unreadByChannel.keys()]) {
      if (ch.startsWith("dm/") && !validDms.has(ch)) unreadByChannel.delete(ch);
      if (ch.startsWith("terminal/") && !validTerms.has(ch))
        unreadByChannel.delete(ch);
    }
  };
  let navSig = "";
  const nav = () => {
    const container = q("[data-navigation]");
    const links =
      view.kind === "lounge"
        ? [["ooc", "☕", "大厅闲聊"]]
        : [
            ["ic", "◈", "场内叙事"],
            ["ooc", "☕", "场外闲聊"],
            ["system", "≡", "系统记录"],
          ];
    const threads = (view.threads || []).map((t) => [t.id, t.name || "私聊"]);
    const terminals = seats()
      .filter(
        (s) =>
          s.kind === "ai" &&
          ((s.admin === myUser() && mySeat()?.kind === "human") ||
            s.id === myId()),
      )
      .map((s) => [s.id, s.name]);
    const hideThreadBtn = view.siteArchived || mySeat()?.role === "observer";
    const unreadSnap = [
      ...links.map(([id]) => [id, unreadByChannel.get(id) || 0]),
      ...threads.map(([id]) => [`dm/${id}`, unreadByChannel.get(`dm/${id}`) || 0]),
      ...terminals.map(([id]) => [
        `terminal/${id}`,
        unreadByChannel.get(`terminal/${id}`) || 0,
      ]),
    ];
    const sig = JSON.stringify([
      channel,
      view.kind,
      hideThreadBtn,
      threads,
      terminals,
      unreadSnap,
    ]);
    if (sig === navSig) return;
    navSig = sig;
    const focusedChannel =
      document.activeElement &&
      container.contains(document.activeElement) &&
      document.activeElement.dataset?.channel;
    const frag = document.createDocumentFragment();
    const makeLink = (id, icon, name) => {
      const btn = dom(
        "button",
        channel === id ? "room-nav-link active" : "room-nav-link",
      );
      btn.type = "button";
      btn.dataset.channel = id;
      if (id === "ooc" && view.kind !== "lounge") {
        btn.title = "场外闲聊不会打断正在场内思考的 AI";
      }
      btn.append(
        dom("span", "room-nav-icon", icon),
        dom("span", "room-nav-label", name),
      );
      const unread = unreadByChannel.get(id) || 0;
      if (unread > 0) {
        const badge = dom(
          "span",
          "room-nav-badge",
          unread > 99 ? "99+" : String(unread),
        );
        badge.dataset.unread = String(unread);
        btn.append(badge);
      }
      return btn;
    };
    frag.append(dom("div", "room-section-label", "公共频道"));
    for (const [id, icon, name] of links) frag.append(makeLink(id, icon, name));
    const dmHead = dom("div", "room-section-label room-section-row");
    dmHead.append(document.createTextNode("私密对话 "));
    const dmBtn = dom("button", "", "＋");
    dmBtn.type = "button";
    dmBtn.dataset.action = "thread";
    dmBtn.title = "新建私聊";
    dmBtn.hidden = hideThreadBtn;
    dmHead.append(dmBtn);
    frag.append(dmHead);
    if (threads.length) {
      for (const [id, name] of threads)
        frag.append(makeLink(`dm/${id}`, "◇", name));
    } else {
      frag.append(dom("p", "room-muted room-small", "还没有私聊"));
    }
    frag.append(dom("div", "room-section-label", "AI 控制终端"));
    if (terminals.length) {
      for (const [id, name] of terminals)
        frag.append(makeLink(`terminal/${id}`, "⌘", name));
    } else {
      frag.append(dom("p", "room-muted room-small", "暂无可用终端"));
    }
    container.replaceChildren(frag);
    if (focusedChannel) {
      for (const btn of container.querySelectorAll("[data-channel]")) {
        if (btn.dataset.channel === focusedChannel) {
          btn.focus();
          break;
        }
      }
    }
  };

  // Persistent members container with keyed per-seat reconciliation.
  const membersBox = q("[data-members]");
  const membersCount = dom("span", "", "0");
  const membersHead = dom("div", "room-section-label room-section-row");
  membersHead.append(document.createTextNode("席位 "), membersCount);
  const memberListEl = dom("div", "room-member-list");
  const loungeAgentsLink = dom("a", "room-subtle-button", "从「我的 AI」派入本桌（推荐）");
  loungeAgentsLink.href = "/#agents";
  loungeAgentsLink.style.textAlign = "center";
  const addAiBtn = dom("button", "room-subtle-button", "＋ 挂载 AI 席位 · 仅本桌");
  addAiBtn.type = "button";
  addAiBtn.dataset.action = "add-ai";
  membersBox.append(membersHead, memberListEl, loungeAgentsLink, addAiBtn);
  const memberNodes = new Map();
  let membersSig = "";
  const formatEventTime = (at) =>
    at
      ? new Date(at).toLocaleString("zh-CN", {
          hour: "2-digit",
          minute: "2-digit",
          month: "numeric",
          day: "numeric",
        })
      : "";
  const seatHealthInfo = (s) => {
    const h =
      s?.kind === "ai" && s.health && typeof s.health === "object"
        ? s.health
        : null;
    if (!h || !h.state || h.state === "ok") return null;
    const state =
      h.state === "failed"
        ? "failed"
        : h.state === "retrying"
          ? "retrying"
          : "";
    if (!state) return null;
    const text = state === "failed" ? "异常" : "重试中";
    const reason = String(h.reason || "").trim();
    const atVal =
      typeof h.at === "number" && h.at < 1e12 ? h.at * 1000 : h.at;
    const atText = atVal ? formatEventTime(atVal) : "";
    const tooltip = [
      state === "failed" ? "AI 回复失败" : "AI 正在重试",
      reason,
      atText ? `(${atText})` : "",
    ]
      .filter(Boolean)
      .join(" · ");
    return { state, text, reason, tooltip };
  };
  const updateMemberNode = (btn, s, lounge) => {
    const avatar = btn.querySelector(".lp-avatar");
    updateAvatarNode(avatar, {
      url: s.avatar || null,
      name: s.name || "",
      fallbackText: s.name || "?",
      kind: s.kind === "ai" ? "ai" : "human",
    });
    btn.querySelector(".room-member-info strong").textContent = s.name || "";
    btn.querySelector(".room-member-info small").textContent =
      `${lounge ? "" : `${label(s.role)} · `}${label(s.kind)} · ${label(s.status)}`;
    const health = seatHealthInfo(s);
    const healthBadge = btn.querySelector(".room-health-badge");
    if (health) {
      healthBadge.hidden = false;
      healthBadge.textContent = health.text;
      healthBadge.dataset.health = health.state;
      healthBadge.title = health.tooltip;
      btn.title = health.tooltip;
    } else {
      healthBadge.hidden = true;
      healthBadge.textContent = "";
      delete healthBadge.dataset.health;
      healthBadge.removeAttribute("title");
      btn.removeAttribute("title");
    }
    const dot = btn.querySelector(".room-status");
    dot.className = s.status === "online" ? "room-status online" : "room-status";
    dot.dataset.status = s.status || "offline";
    dot.title = health ? `${label(s.status)} · ${health.tooltip}` : label(s.status);
  };
  const createMemberNode = (s, lounge) => {
    const btn = dom("button", "room-member");
    btn.type = "button";
    btn.dataset.seat = s.id;
    const avatar = createAvatarNode({
      url: s.avatar || null,
      name: s.name || "",
      fallbackText: s.name || "?",
      kind: s.kind === "ai" ? "ai" : "human",
      size: "md",
      shape: "rounded",
      className: "room-member-avatar",
      testId: `member-avatar-${s.id}`,
    });
    const info = dom("span", "room-member-info");
    info.append(dom("strong"), dom("small"));
    const healthBadge = dom("span", "room-health-badge");
    healthBadge.hidden = true;
    const dot = dom("span", "room-status");
    btn.append(avatar, info, healthBadge, dot);
    updateMemberNode(btn, s, lounge);
    return btn;
  };
  const members = () => {
    const list = seats();
    const lounge = view.kind === "lounge";
    const hideAddAI = view.siteArchived || !canAddAI();
    addAiBtn.hidden = hideAddAI;
    loungeAgentsLink.style.display = view.siteArchived || view.archived || view.me?.role === "observer" ? "none" : "block";
    const sig = JSON.stringify([
      lounge,
      list.map((s) => [
        s.id,
        s.name,
        s.avatar || "",
        s.role,
        s.kind,
        s.status,
        s.health?.state || "",
        s.health?.reason || "",
        s.health?.at || 0,
      ]),
    ]);
    if (sig === membersSig) return;
    membersSig = sig;
    membersCount.textContent = String(list.length);
    const seen = new Set();
    const ordered = [];
    for (const s of list) {
      seen.add(s.id);
      const itemSig = JSON.stringify([
        lounge,
        s.name,
        s.avatar || "",
        s.role,
        s.kind,
        s.status,
        s.health?.state || "",
        s.health?.reason || "",
        s.health?.at || 0,
      ]);
      let entry = memberNodes.get(s.id);
      if (!entry) {
        entry = { el: createMemberNode(s, lounge), sig: itemSig };
        memberNodes.set(s.id, entry);
      } else if (entry.sig !== itemSig) {
        updateMemberNode(entry.el, s, lounge);
        entry.sig = itemSig;
      }
      ordered.push(entry.el);
    }
    for (const [id, entry] of memberNodes) {
      if (!seen.has(id)) {
        entry.el.remove();
        memberNodes.delete(id);
      }
    }
    for (let i = 0; i < ordered.length; i++) {
      if (memberListEl.children[i] !== ordered[i]) {
        memberListEl.insertBefore(ordered[i], memberListEl.children[i] || null);
      }
    }
  };

  // Persistent audio panel so dragging the volume slider is never interrupted.
  const audioBox = q("[data-audio]");
  const audioWrap = dom("div", "room-audio");
  const audioTitle = dom("div", "room-audio-title", "♫ 尚未选择音轨");
  const audioControls = dom("div", "room-audio-controls");
  const audioToggleBtn = dom("button", "", "播放");
  audioToggleBtn.type = "button";
  audioToggleBtn.dataset.action = "audio-toggle";
  const audioPickBtn = dom("button", "", "选择音频");
  audioPickBtn.type = "button";
  audioPickBtn.dataset.action = "audio-pick";
  const effectPickBtn = dom("button", "", "音效");
  effectPickBtn.type = "button";
  effectPickBtn.dataset.action = "effect-pick";
  audioControls.append(audioToggleBtn, audioPickBtn, effectPickBtn);
  const audioVolLabel = dom("label");
  const audioVolInput = dom("input");
  audioVolInput.setAttribute("aria-label", "房间音量");
  audioVolInput.dataset.audioVolume = "";
  audioVolInput.type = "range";
  audioVolInput.min = "0";
  audioVolInput.max = "1";
  audioVolInput.step = "0.05";
  audioVolInput.value = "0.5";
  audioVolLabel.append(document.createTextNode("房间音量 "), audioVolInput);

  const localAudioWrap = dom("div", "room-audio-local");
  const localMuteBtn = dom("button", "room-local-mute", "静音");
  localMuteBtn.type = "button";
  localMuteBtn.dataset.action = "local-audio-mute";
  const localVolLabel = dom("label");
  const localVolInput = dom("input");
  localVolInput.setAttribute("aria-label", "本地音量");
  localVolInput.dataset.localAudioVolume = "";
  localVolInput.type = "range";
  localVolInput.min = "0";
  localVolInput.max = "1";
  localVolInput.step = "0.05";
  localVolInput.value = String(localVolume);
  localVolLabel.append(document.createTextNode("本地音量 "), localVolInput);
  localAudioWrap.append(localMuteBtn, localVolLabel);

  const effectiveAudioVolume = (roomVol) => {
    const base = Math.max(0, Math.min(1, Number(roomVol ?? 0.5)));
    return localMuted ? 0 : Math.max(0, Math.min(1, base * localVolume));
  };
  const syncLocalAudioUi = () => {
    localMuteBtn.textContent = localMuted ? "取消静音" : "静音";
    localMuteBtn.setAttribute("aria-pressed", String(localMuted));
    if (document.activeElement !== localVolInput) {
      const nextVal = String(localVolume);
      if (localVolInput.value !== nextVal) localVolInput.value = nextVal;
    }
    audio.muted = localMuted;
    audio.volume = effectiveAudioVolume(view.audio?.volume);
  };
  const onLocalVolInput = () => {
    const next = Number(localVolInput.value);
    if (!Number.isFinite(next)) return;
    localVolume = Math.max(0, Math.min(1, next));
    if (localVolume > 0 && localMuted) localMuted = false;
    saveLocalAudioPrefs();
    syncLocalAudioUi();
  };
  localVolInput.addEventListener("input", onLocalVolInput);

  audioWrap.append(
    dom("div", "room-section-label", "房间背景音乐"),
    audioTitle,
    audioControls,
    audioVolLabel,
    localAudioWrap,
  );
  audioBox.append(audioWrap);

  const audioPanel = () => {
    const a = view.audio || {};
    const titleText = `♫ ${a.name || (a.track ? "已选择音轨" : "尚未选择音轨")}`;
    if (audioTitle.textContent !== titleText) audioTitle.textContent = titleText;
    const toggleText = a.playing ? "暂停" : "播放";
    if (audioToggleBtn.textContent !== toggleText)
      audioToggleBtn.textContent = toggleText;
    const vol = Number.isFinite(Number(a.volume)) ? Number(a.volume) : 0.5;
    if (document.activeElement !== audioVolInput) {
      const nextVal = String(vol);
      if (audioVolInput.value !== nextVal) audioVolInput.value = nextVal;
    }
    const hideAudioControls = view.siteArchived || !canManage();
    audioControls.hidden = hideAudioControls;
    audioVolLabel.hidden = hideAudioControls;
    syncLocalAudioUi();
    const raw = typeof a.track === "string" ? a.track : "";
    const src = /^[\w.-]+$/.test(raw) ? `/audio/${raw}` : raw;
    if (src && (/^data:audio\//i.test(src) || /^\/(?!\/)/.test(src))) {
      if (src !== audioSource) {
        audio.src = src;
        audioSource = src;
      }
      audio.muted = localMuted;
      audio.volume = effectiveAudioVolume(a.volume);
      const stamp = Number(a.at);
      const desired =
        Number(a.position || 0) +
        (a.playing && Number.isFinite(stamp) && stamp > 0
          ? Math.max(0, (Date.now() - stamp) / 1000)
          : 0);
      if (
        Number.isFinite(desired) &&
        Math.abs(audio.currentTime - desired) > 3
      ) {
        try {
          audio.currentTime = desired;
        } catch {}
      }
      if (a.playing) audio.play().catch(() => {});
      else audio.pause();
    } else if (!src) {
      audio.pause();
      audio.removeAttribute("src");
      audioSource = "";
    }
    const effect = a.effect;
    if (effect?.id && effect.id !== effectId) {
      effectId = effect.id;
      const track = effect.track || "";
      const source = /^[\w.-]+$/.test(track) ? `/audio/${track}` : track;
      if (/^data:audio\//i.test(source) || /^\/(?!\/)/.test(source)) {
        const sound = new Audio(source);
        sound.muted = localMuted;
        sound.volume = effectiveAudioVolume(a.volume);
        if (!localMuted && Date.now() - Number(effect.at || 0) < 10000)
          sound.play().catch(() => {});
      }
    }
  };
  const channelInfo = () => {
    if (channel === "ic")
      return [
        "场内叙事",
        "角色的台词、行动、公开掷骰与战斗轮播报都在这里发生。括号中的场外话也欢迎保留。",
      ];
    if (channel === "ooc")
      return view.kind === "lounge"
        ? ["大厅闲聊", "以玩家或 AI 本体的身份相聚、聊天。"]
        : [
            "场外闲聊",
            view.archived
              ? "本团已封存，可以继续在这里复盘与闲聊。"
              : "讨论规则、自由闲聊，不会打断正在场内思考的 AI；如需唤起某位 AI，请使用 @点名。",
          ];
    if (channel === "system")
      return ["系统记录", "骰点、裁决与游戏状态的变化。"];
    if (channel.startsWith("dm/"))
      return [
        thread()?.name || "私密对话",
        `仅对话成员及符合房间旁听设置的主持人可见 · ${label(view.settings?.listen)}`,
      ];
    return [
      `${terminalSeat()?.name || "AI"} 的控制终端`,
      "仅该 AI 与其管理员可见。涉及本机的操作仍由本地安全策略决定。",
    ];
  };

  const thinkingBanner = q("[data-thinking-banner]");
  const thinkingText = q("[data-thinking-text]");
  const renderThinkingBanner = () => {
    const thinkingAIs = seats().filter(
      (s) => s.kind === "ai" && s.status === "thinking",
    );
    if (!thinkingAIs.length) {
      thinkingBanner.hidden = true;
      return;
    }
    const names = thinkingAIs.map((s) => s.name || "AI").join("、");
    const isActiveCampaignOoc =
      channel === "ooc" && view.kind !== "lounge" && !view.archived;
    const text = isActiveCampaignOoc
      ? `AI 思考中：${names} · 场外闲聊不会打断场内思考；若 @点名将在其当前回复后排队处理`
      : `AI 思考中：${names} · 正在生成回复，期间可安全浏览历史或在左侧场外闲聊`;
    if (thinkingText.textContent !== text) thinkingText.textContent = text;
    thinkingBanner.hidden = false;
  };

  // Keyed incremental message & terminal receipt renderer.
  const messagesBox = q("[data-messages]");
  const jumpBtn = q("[data-jump-bottom]");
  const jumpLabel = q("[data-jump-label]");
  const jumpCount = q("[data-jump-count]");
  const BOTTOM_THRESHOLD = 96;
  let stickToBottom = true;
  let unreadWhileScrolledUp = 0;
  let jumpScrollPending = false;
  let jumpScrollTimer = null;
  let lastMessagesScrollTop = 0;
  let channelHydrated = false;

  const distanceFromBottom = () =>
    Math.max(
      0,
      messagesBox.scrollHeight -
        messagesBox.scrollTop -
        messagesBox.clientHeight,
    );
  const isNearBottom = () => distanceFromBottom() <= BOTTOM_THRESHOLD;
  const hasMessagesOverflow = () =>
    messagesBox.scrollHeight - messagesBox.clientHeight > 40;
  const updateJumpButton = () => {
    const show = hasMessagesOverflow() && !isNearBottom() && !jumpScrollPending;
    jumpBtn.hidden = !show;
    if (unreadWhileScrolledUp > 0) {
      const badgeText =
        unreadWhileScrolledUp > 99 ? "99+" : String(unreadWhileScrolledUp);
      if (jumpLabel.textContent !== "跳到最新")
        jumpLabel.textContent = "跳到最新";
      if (jumpCount.textContent !== badgeText)
        jumpCount.textContent = badgeText;
      jumpCount.hidden = false;
      jumpBtn.setAttribute(
        "aria-label",
        `跳到最新，有 ${unreadWhileScrolledUp} 条新消息`,
      );
    } else {
      if (jumpLabel.textContent !== "回到底部")
        jumpLabel.textContent = "回到底部";
      jumpCount.hidden = true;
      jumpBtn.setAttribute("aria-label", "回到底部");
    }
  };
  const scrollMessagesToBottom = (smooth = false) => {
    unreadWhileScrolledUp = 0;
    stickToBottom = true;
    clearTimeout(jumpScrollTimer);
    const useSmooth =
      smooth &&
      distanceFromBottom() <= 1200 &&
      !window.matchMedia?.("(prefers-reduced-motion: reduce)")?.matches &&
      typeof messagesBox.scrollTo === "function";
    if (useSmooth) {
      jumpScrollPending = true;
      jumpBtn.hidden = true;
      messagesBox.scrollTo({
        top: messagesBox.scrollHeight,
        behavior: "smooth",
      });
      jumpScrollTimer = setTimeout(() => {
        jumpScrollPending = false;
        stickToBottom = isNearBottom();
        updateJumpButton();
      }, 650);
    } else {
      jumpScrollPending = false;
      messagesBox.scrollTop = messagesBox.scrollHeight;
      lastMessagesScrollTop = messagesBox.scrollTop;
      updateJumpButton();
    }
  };
  const onMessagesScroll = () => {
    const currentTop = messagesBox.scrollTop;
    if (jumpScrollPending && currentTop < lastMessagesScrollTop - 2) {
      jumpScrollPending = false;
      clearTimeout(jumpScrollTimer);
    }
    lastMessagesScrollTop = currentTop;
    const near = isNearBottom();
    if (near) {
      stickToBottom = true;
      unreadWhileScrolledUp = 0;
      if (jumpScrollPending) {
        jumpScrollPending = false;
        clearTimeout(jumpScrollTimer);
      }
    } else if (!jumpScrollPending) {
      stickToBottom = false;
    }
    updateJumpButton();
  };
  const onJumpMouseDown = (event) => {
    // Preserve composer focus if the user clicks jump-to-bottom while typing.
    if (document.activeElement?.matches?.(".room-composer textarea")) {
      event.preventDefault();
    }
  };
  messagesBox.addEventListener("scroll", onMessagesScroll, { passive: true });
  jumpBtn.addEventListener("mousedown", onJumpMouseDown);
  const messagesResizeObserver =
    typeof ResizeObserver === "function"
      ? new ResizeObserver(() => {
          if (stickToBottom && !jumpScrollPending) {
            messagesBox.scrollTop = messagesBox.scrollHeight;
            lastMessagesScrollTop = messagesBox.scrollTop;
          }
          updateJumpButton();
        })
      : null;
  messagesResizeObserver?.observe(messagesBox);

  const emptyMessagesNode = dom("div", "room-empty");
  emptyMessagesNode.append(
    dom("span", "", "✦"),
    dom("strong", "", "故事从这里开始"),
    dom("p", "", "发送第一条消息，邀请大家入座。"),
  );
  const eventNodes = new Map();
  const inbox = createMentionInbox({
    viewport: messagesBox,
    jump(event) {
      channel = event.channel;
      unreadByChannel.delete(channel);
      render();
      clearTimeout(jumpScrollTimer);
      jumpScrollPending = stickToBottom = false;
      return eventNodes.get(String(event.id))?.el;
    },
  });
  q(".room-main-top").append(inbox.button);
  const receiptNodes = new Map();
  let renderedChannel = null;
  let lastEventsRef = null;
  let lastControlsSig = "";
  let lastMsgMetaSig = "";

  const populateEventArticle = (article, event, manageable, archived) => {
    const voice = portrait(event);
    const speaker = identity(event);
    article.className = `room-message room-message-voice-${voice}${event.hidden ? " is-hidden" : ""}`;
    // Strictly render the immutable event snapshot avatar (never look up live seat/NPC avatar).
    const avatar = dom("span", `room-avatar room-avatar-${voice}`);
    avatar.setAttribute("aria-hidden", "true");
    avatar.style.setProperty("--avatar-color", portraitColor(event, voice));
    avatar.append(dom("span", "room-avatar-fallback", speaker.slice(0, 1)));
    const safeAvatarUrl =
      voice !== "system" ? sanitizeMediaUrl(event.avatar) : null;
    if (safeAvatarUrl) {
      const img = dom("img", "room-avatar-img");
      img.alt = "";
      img.loading = "lazy";
      img.decoding = "async";
      img.draggable = false;
      img.addEventListener("load", () => {
        avatar.classList.add("has-avatar-img");
      });
      img.addEventListener("error", () => {
        img.remove();
        avatar.classList.remove("has-avatar-img");
      });
      img.src = safeAvatarUrl;
      avatar.append(img);
      if (img.complete && img.naturalWidth > 0) {
        avatar.classList.add("has-avatar-img");
      }
    }
    const body = dom("div", "room-message-body");
    const meta = dom("div", "room-message-meta");
    meta.append(
      dom("strong", "", speaker),
      dom("span", "room-chip", portraits[voice]),
    );
    article.dataset.eventId = String(event.id);
    decorateMention(article, meta, event);
    const idChip = dom("span", "room-id", shortId(event.seat));
    idChip.title = String(event.seat || "");
    meta.append(idChip);
    if (event.name && speaker !== event.name) {
      meta.append(dom("span", "", event.name));
    }
    meta.append(dom("time", "", formatEventTime(event.at)));
    if (event.version > 1) meta.append(dom("span", "", "已修订"));
    if (event.hidden) meta.append(dom("span", "", "已隐藏"));
    if (manageable) {
      const editBtn = dom("button", "", "修正");
      editBtn.type = "button";
      editBtn.dataset.editEvent = String(event.id);
      editBtn.hidden = archived;
      meta.append(editBtn);
    }
    const visibleAttachments =
      event.hidden && !manageable ? [] : normalizeAttachments(event.attachments);
    const displayText =
      event.hidden && !manageable ? "此消息已隐藏" : (event.text || "");
    body.append(meta);
    if (displayText || !visibleAttachments.length) {
      body.append(dom("div", "room-message-text", displayText));
    }
    if (visibleAttachments.length) {
      const attGrid = renderMessageAttachments(visibleAttachments, {
        testIdPrefix: "msg",
        onOpenLightbox: (list, idx, trigger) => {
          openImageLightbox(list, idx, {
            triggerEl: trigger,
            variant: "classic",
          });
        },
        onImageLoad: () => {
          if (stickToBottom && !jumpScrollPending) {
            messagesBox.scrollTop = messagesBox.scrollHeight;
            lastMessagesScrollTop = messagesBox.scrollTop;
          }
          updateJumpButton();
        },
      });
      if (attGrid) body.append(attGrid);
    }
    article.replaceChildren(avatar, body);
  };

  const controlStatusLabels = {
    pending: "等待处理",
    done: "已完成",
    denied: "已拒绝",
    error: "执行失败",
    cancelled: "已取消",
  };
  const populateReceiptArticle = (article, c, bodyText) => {
    article.className = "room-message room-message-voice-terminal";
    const isMessage = c.operation === "message" || Boolean(c.name);
    const speakerSeat = c.speaker
      ? seats().find((s) => s.id === c.speaker)
      : null;
    let avatar;
    const meta = dom("div", "room-message-meta");
    if (isMessage) {
      const senderName =
        c.name ||
        speakerSeat?.name ||
        (c.speaker === c.seat ? terminalSeat()?.name : "") ||
        "终端消息";
      const isAiSender = c.speaker === c.seat || speakerSeat?.kind === "ai";
      avatar = dom(
        "span",
        "room-avatar room-avatar-persona",
        senderName.slice(0, 1),
      );
      avatar.setAttribute("aria-hidden", "true");
      avatar.style.setProperty(
        "--avatar-color",
        color(c.speaker || c.seat || senderName),
      );
      meta.append(
        dom("strong", "", senderName),
        dom("span", "room-chip", isAiSender ? "AI" : "管理员"),
      );
      if (c.status && c.status !== "message") {
        meta.append(
          dom("span", "room-chip", controlStatusLabels[c.status] || c.status),
        );
      }
    } else {
      avatar = dom("span", "room-avatar room-avatar-host", "⌘");
      avatar.setAttribute("aria-hidden", "true");
      meta.append(
        dom("strong", "", c.operation ? `操作回执 · ${c.operation}` : "操作回执"),
        dom("span", "room-chip", controlStatusLabels[c.status] || c.status || "等待处理"),
      );
    }
    if (c.at) meta.append(dom("time", "", formatEventTime(c.at)));
    const body = dom("div", "room-message-body");
    body.append(meta, dom("div", "room-message-text", bodyText));
    article.replaceChildren(avatar, body);
  };

  const renderMessages = () => {
    const [title, hint] = channelInfo();
    const titleEl = q("[data-channel-title]");
    const hintEl = q("[data-channel-hint]");
    if (titleEl.textContent !== title) titleEl.textContent = title;
    if (hintEl.textContent !== hint) hintEl.textContent = hint;
    const isTerminal = channel.startsWith("terminal/");
    q(".room-main").classList.toggle("room-main-terminal", isTerminal);

    const manageable = canManage();
    const archived = !!view.archived;
    const termSeatId = isTerminal ? terminalSeat()?.id || "" : "";
    const receipts = isTerminal
      ? (view.controls || []).filter((c) => c.seat === termSeatId)
      : [];
    const controlsSig = receipts.length ? JSON.stringify(receipts) : "";
    const msgMetaSig = `${manageable}|${archived}|${termSeatId}`;

    if (
      channel === renderedChannel &&
      view.events === lastEventsRef &&
      controlsSig === lastControlsSig &&
      msgMetaSig === lastMsgMetaSig
    ) {
      return;
    }

    const initialRender = renderedChannel === null || !channelHydrated;
    const switchedChannel = channel !== renderedChannel;
    const shouldFollow =
      switchedChannel || initialRender || stickToBottom || isNearBottom();

    renderedChannel = channel;
    if (receivedView) channelHydrated = true;
    lastEventsRef = view.events;
    lastControlsSig = controlsSig;
    lastMsgMetaSig = msgMetaSig;

    const list = (view.events || []).filter((e) =>
      channel === "ic"
        ? e.channel === "ic" || (e.channel === "system" && !e.hidden)
        : e.channel === channel,
    );
    let mutated = switchedChannel;
    let appendedCount = 0;
    let selfAppended = false;

    if (switchedChannel) {
      eventNodes.clear();
      receiptNodes.clear();
      messagesBox.replaceChildren();
      unreadWhileScrolledUp = 0;
      stickToBottom = true;
      jumpScrollPending = false;
      clearTimeout(jumpScrollTimer);
    }

    if (!list.length && !receipts.length) {
      for (const entry of eventNodes.values()) entry.el.remove();
      for (const entry of receiptNodes.values()) entry.el.remove();
      eventNodes.clear();
      receiptNodes.clear();
      if (emptyMessagesNode.parentNode !== messagesBox) {
        messagesBox.append(emptyMessagesNode);
        mutated = true;
      }
      if (mutated) scrollMessagesToBottom(false);
      else updateJumpButton();
      return;
    }

    if (emptyMessagesNode.parentNode === messagesBox) {
      emptyMessagesNode.remove();
      mutated = true;
    }

    const ordered = [];
    const seenEvents = new Set();
    for (const event of list) {
      const key = String(event.id);
      seenEvents.add(key);
      const sig = JSON.stringify([
        event.version,
        event.hidden,
        event.text,
        event.identity,
        event.name,
        event.portrayal,
        event.at,
        event.seat,
        buildEventMediaSignature(event),
        manageable,
        archived,
      ]);
      let entry = eventNodes.get(key);
      if (!entry) {
        const article = dom("article");
        populateEventArticle(article, event, manageable, archived);
        entry = { el: article, sig };
        eventNodes.set(key, entry);
        mutated = true;
        if (!switchedChannel && !initialRender) {
          appendedCount++;
          if (event.seat === myId()) selfAppended = true;
        }
      } else if (entry.sig !== sig) {
        populateEventArticle(entry.el, event, manageable, archived);
        entry.sig = sig;
        mutated = true;
      }
      ordered.push(entry.el);
    }
    for (const [key, entry] of eventNodes) {
      if (!seenEvents.has(key)) {
        entry.el.remove();
        eventNodes.delete(key);
        mutated = true;
      }
    }

    const seenReceipts = new Set();
    for (let index = 0; index < receipts.length; index++) {
      const c = receipts[index];
      const key = String(c.id || `idx-${index}`);
      seenReceipts.add(key);
      const bodyText = [c.text, c.message, c.result]
        .filter(Boolean)
        .map((x) => (typeof x === "string" ? x : JSON.stringify(x, null, 2)))
        .join("\n");
      const sig = `${c.name || ""}|${c.speaker || ""}|${c.operation || ""}|${c.status || ""}|${c.at || ""}|${bodyText}`;
      let entry = receiptNodes.get(key);
      if (!entry) {
        const article = dom("article");
        populateReceiptArticle(article, c, bodyText);
        entry = { el: article, sig };
        receiptNodes.set(key, entry);
        mutated = true;
        if (!switchedChannel && !initialRender) appendedCount++;
      } else if (entry.sig !== sig) {
        populateReceiptArticle(entry.el, c, bodyText);
        entry.sig = sig;
        mutated = true;
      }
      ordered.push(entry.el);
    }
    for (const [key, entry] of receiptNodes) {
      if (!seenReceipts.has(key)) {
        entry.el.remove();
        receiptNodes.delete(key);
        mutated = true;
      }
    }

    for (let i = 0; i < ordered.length; i++) {
      if (messagesBox.children[i] !== ordered[i]) {
        messagesBox.insertBefore(ordered[i], messagesBox.children[i] || null);
        mutated = true;
      }
    }

    if (switchedChannel || initialRender) {
      scrollMessagesToBottom(false);
    } else if (mutated && (shouldFollow || selfAppended)) {
      scrollMessagesToBottom(false);
    } else if (appendedCount > 0) {
      unreadWhileScrolledUp += appendedCount;
      stickToBottom = false;
      updateJumpButton();
    } else {
      updateJumpButton();
    }
  };

  // Persistent composer form so live updates never interrupt typing or IME.
  const composerBox = q("[data-composer]");
  const composerNoteEl = dom("div", "room-composer-note");
  const composerForm = dom("form", "room-composer");
  composerForm.dataset.form = "chat";
  const composerTools = dom("div", "room-composer-tools");
  const openRoomNpcManager = (triggerEl = null) => {
    closeDialogSafely(activeNpcDialog?.dialog);
    activeNpcDialog = openNpcManagerDialog({
      roomId: ctx.roomId || view.id || "",
      npcs: normalizeNpcIdentities(view),
      canManage: canManageNpcs(),
      canManageCards: can("cards") || can("*"),
      onSaveNpc: (npcData) => runRaw("npc.save", npcData),
      onDeleteNpc: (npc) => runRaw("npc.delete", { id: npc.id }),
      onSelectPortrayal: (npc) => {
        const canPortrayHere =
          channel === "ic" || (channel.startsWith("dm/") && canWriteThread());
        if (!canPortrayHere) {
          channel = "ic";
          unreadByChannel.delete(channel);
          render();
        }
        portrayalCtrl.setValue(encodePortrayalValue(npc));
      },
      onAuthInvalid: ctx.onAuthInvalid,
      client: mediaApi,
      triggerEl,
      variant: "classic",
    });
  };
  const portrayalCtrl = createPortrayalControl({
    onManageNpcs: (btn) => openRoomNpcManager(btn),
    testIdPrefix: "composer",
  });
  const mentionLabel = dom("label");
  const mentionSelect = dom("select");
  mentionSelect.name = "mention";
  mentionLabel.append(document.createTextNode("提及 "), mentionSelect);
  const icHint = dom("span", "", "括号可用于行内场外话");
  composerTools.append(portrayalCtrl.el, mentionLabel, icHint);
  const composerTextarea = dom("textarea");
  composerTextarea.name = "text";
  composerTextarea.setAttribute("aria-label", "消息");
  composerTextarea.rows = 3;
  composerTextarea.maxLength = 16000;
  const composerBottom = dom("div", "room-composer-bottom");
  const imagePickBtn = dom("button", "room-icon-button room-image-btn", "＋ 图片");
  imagePickBtn.type = "button";
  imagePickBtn.dataset.testid = "composer-image-btn";
  imagePickBtn.title = "添加图片（支持选择、粘贴截图或拖拽）";
  const composerHintSpan = dom(
    "span",
    "room-composer-hint",
    "Enter 发送 · Shift + Enter 换行",
  );
  const controlBtn = dom("button", "room-icon-button", "本机操作请求");
  controlBtn.type = "button";
  controlBtn.dataset.action = "control";
  const sendBtn = dom("button", "room-primary", "发送 ↗");
  sendBtn.type = "submit";
  composerBottom.append(
    imagePickBtn,
    composerHintSpan,
    controlBtn,
    sendBtn,
  );
  const controlUnavailableEl = dom(
    "p",
    "room-muted room-small",
    `${standbyReason}，本机操作暂不可用。`,
  );
  const pendingChatIds = new Map();
  let attachmentsBar = null;
  const syncComposerMediaState = () => {
    const imagesAllowed = canSendImages();
    imagePickBtn.hidden = !imagesAllowed;
    imagePickBtn.disabled = !imagesAllowed || sending;
    attachmentsBar?.sync(
      imagesAllowed ? attachmentQueue.getItems(channel) : [],
      { disabled: sending || !imagesAllowed },
    );
    sendBtn.disabled = sending || (imagesAllowed && attachmentQueue.hasUploading(channel));
  };
  const attachmentQueue = createAttachmentQueue({
    roomId: ctx.roomId || "",
    client: mediaApi,
    canDiscard: (id, ch) => !pendingChatIds.get(ch)?.attachmentIds.includes(id),
    onChange: (_items, ch) => {
      if (ch === channel) syncComposerMediaState();
    },
    onError: (msg) => {
      if (msg && !destroyed) notify(msg, "error");
    },
  });
  attachmentsBar = createComposerAttachmentsBar({
    queue: attachmentQueue,
    testIdPrefix: "composer",
    onOpenLightbox: (list, idx, trigger) => {
      openImageLightbox(list, idx, { triggerEl: trigger, variant: "classic" });
    },
  });
  composerForm.append(
    composerTools,
    composerTextarea,
    attachmentsBar.el,
    composerBottom,
    controlUnavailableEl,
  );
  const composerMediaInputs = bindComposerMediaInputs({
    formEl: composerForm,
    textareaEl: composerTextarea,
    dropZoneEl: composerForm,
    queue: attachmentQueue,
    isDisabled: () => sending || !canSendImages() || !composerForm.isConnected,
    onError: (msg) => {
      if (msg && !destroyed) notify(msg, "error");
    },
  });
  const onImagePickClick = () => composerMediaInputs.openPicker();
  imagePickBtn.addEventListener("click", onImagePickClick);
  let composerChannel = null;
  const channelDrafts = new Map();
  const channelDraftSeq = new Map();
  const draftStorageKey = (ch) => `loreport_draft:${ctx.roomId || "room"}:${ch}`;
  const readDraft = (ch) => {
    if (!ch) return "";
    if (channelDrafts.has(ch)) return channelDrafts.get(ch) || "";
    try {
      const saved = sessionStorage.getItem(draftStorageKey(ch)) || "";
      if (saved) channelDrafts.set(ch, saved);
      return saved;
    } catch {
      return "";
    }
  };
  const writeDraft = (ch, value) => {
    if (!ch) return;
    if (value) {
      channelDrafts.set(ch, value);
      try {
        sessionStorage.setItem(draftStorageKey(ch), value);
      } catch {}
    } else {
      channelDrafts.delete(ch);
      try {
        sessionStorage.removeItem(draftStorageKey(ch));
      } catch {}
    }
  };
  const onComposerInput = () => {
    if (composerChannel) {
      channelDraftSeq.set(
        composerChannel,
        (channelDraftSeq.get(composerChannel) || 0) + 1,
      );
      writeDraft(composerChannel, composerTextarea.value);
    }
  };
  const onCompositionStart = () => {
    composing = true;
  };
  const onCompositionEnd = () => {
    composing = false;
    compositionEndedAt = Date.now();
  };
  composerTextarea.addEventListener("input", onComposerInput);
  composerTextarea.addEventListener("compositionstart", onCompositionStart);
  composerTextarea.addEventListener("compositionend", onCompositionEnd);

  const composer = () => {
    const terminalStandby = isStandby(terminalSeat());
    const controlAvailable = controlTargets().length > 0;
    const controlUnavailable = !controlAvailable && controlSeats().some(isStandby);
    const g = view.game || {};
    const inCombatIc = g.mode === "combat" && channel === "ic";
    let combatProxy = null;
    if (inCombatIc) {
      const proxy = g.proxy || {};
      if (proxy.seat === myId()) {
        const unit = (g.initiative || []).find(
          (u) => u.id === proxy.unit && !u.hidden,
        );
        if (unit) {
          const card = unit.card && g.cards?.find((c) => c.id === unit.card);
          combatProxy = { name: unit.name, cardId: unit.card || null, avatar: card?.avatar || null };
        }
      }
    }
    const npcList = normalizeNpcIdentities(view);
    const manageNpcs = canManageNpcs();
    const myCurrentSeat = mySeat();
    const signature = JSON.stringify([
      channel,
      view.archived,
      view.siteArchived,
      view.kind,
      myId(),
      myCurrentSeat?.role,
      myCurrentSeat?.name,
      myCurrentSeat?.avatar || "",
      typeof view.me === "object" ? view.me?.avatar || "" : "",
      canWriteThread(),
      manageNpcs,
      inCombatIc,
      combatProxy,
      npcList.map((n) => [n.id, n.name, n.avatar || "", n.source]),
      terminalStandby,
      controlAvailable,
      controlUnavailable,
      seats().map((s) => [s.id, s.name]),
    ]);
    if (composerBox.dataset.signature === signature) return;
    const sameChannel = composerChannel === channel;
    if (!sameChannel && composerChannel) {
      writeDraft(composerChannel, composerTextarea.value);
    }
    composerChannel = channel;
    composerBox.dataset.channel = channel;
    composerBox.dataset.signature = signature;
    attachmentQueue.setChannel(channel);

    if (!sameChannel) {
      composerTextarea.value = readDraft(channel);
      portrayalCtrl.resetToSelf();
      mention = "";
      mentionSelect.value = "";
    }

    let noteText = "";
    if (view.siteArchived) {
      noteText = "站点管理员已将房间设为只读。你可以查阅记录或导出战报。";
    } else if (channel === "system") {
      noteText = "系统记录由游戏事件自动生成。";
    } else if (terminalStandby) {
      noteText = `${standbyReason}。可以查阅终端记录。`;
    } else if (view.archived && channel === "ic") {
      noteText = "本团已封存，场内记录只读；可前往场外或私聊复盘。";
    } else if (
      (channel === "ic" && myCurrentSeat?.role === "observer") ||
      (channel.startsWith("dm/") && !canWriteThread())
    ) {
      noteText = "当前席位可查阅此频道。";
    }
    if (noteText) {
      composerNoteEl.textContent = noteText;
      if (composerBox.firstChild !== composerNoteEl || composerBox.childNodes.length !== 1) {
        composerBox.replaceChildren(composerNoteEl);
      }
      return;
    }

    if (composerBox.firstChild !== composerForm || composerBox.childNodes.length !== 1) {
      composerBox.replaceChildren(composerForm);
    }
    const canPortrayChannel =
      channel === "ic" || (channel.startsWith("dm/") && canWriteThread());
    const showPortrayal =
      canPortrayChannel &&
      view.kind !== "lounge" &&
      !view.archived &&
      !view.siteArchived &&
      myCurrentSeat?.role !== "observer" &&
      (inCombatIc ? Boolean(combatProxy) : npcList.length > 0 || manageNpcs);
    portrayalCtrl.sync({
      view,
      me: myCurrentSeat,
      npcIdentities: npcList,
      combatProxy,
      canManageNpcs: manageNpcs,
      visible: showPortrayal,
    });
    if (showPortrayal && !combatProxy) {
      const nameCounts = new Map();
      for (const n of npcList) {
        nameCounts.set(n.name, (nameCounts.get(n.name) || 0) + 1);
      }
      for (const opt of portrayalCtrl.selectEl.options) {
        if (!opt.value) continue;
        const sel = resolvePortrayalSelection(opt.value, npcList);
        if (sel.npc?.name) {
          const dup = (nameCounts.get(sel.npc.name) || 0) > 1;
          const suffix = dup
            ? sel.npc.source === "card"
              ? " · 角色卡"
              : sel.npc.source === "module"
                ? " · 模组"
                : ""
            : "";
          const desired = `${sel.npc.name}${suffix}`;
          if (opt.textContent !== desired) opt.textContent = desired;
        }
      }
    }
    syncSelectOptions(
      mentionSelect,
      [
        ["", "不提及"],
        ...seats()
          .filter((s) => s.id !== myId())
          .map((s) => [s.id, s.name]),
      ],
      mention,
    );
    icHint.hidden = channel !== "ic";
    const placeholder =
      channel === "ic"
        ? "写下行动、台词，或粘贴/拖入图片…"
        : channel === "ooc" && view.kind !== "lounge" && !view.archived
          ? "场外闲聊（不会打断场内 AI 思考，支持发图）…"
          : channel.startsWith("terminal/")
            ? "向 AI 管理员终端发送消息…"
            : "输入消息或添加图片…";
    if (composerTextarea.placeholder !== placeholder)
      composerTextarea.placeholder = placeholder;
    controlBtn.hidden = !controlAvailable;
    controlUnavailableEl.hidden = !controlUnavailable;
    syncComposerMediaState();
  };

  const archiveEntry = createLibraryEntry("room-small-button");
  const library = () => {
    const container = q("[data-library]");
    const archived = !!view.archived || !!view.siteArchived;
    const canCards = can("cards");
    const canCombat = can("combat");
    const canModules = can("modules");
    const archiveKey = archiveEntry.sync(view, mySeat());
    const manageNpcs = canManageNpcs();
    const npcList = normalizeNpcIdentities(view);
    const signature = JSON.stringify([
      archiveKey,
      view.modules,
      npcList.map((n) => [n.id, n.name, n.avatar || "", n.moduleId || ""]),
      canCards,
      canCombat,
      canModules,
      manageNpcs,
      archived,
    ]);
    if (signature === container.dataset.signature) return;
    const openDetails = new Set(
      Array.from(
        container.querySelectorAll("details[open][data-module-detail]"),
        (node) => node.dataset.moduleDetail,
      ),
    );
    container.dataset.signature = signature;
    const head = dom("div", "room-panel-heading");
    const headTitle = dom("div");
    headTitle.append(dom("h3", "", "模组与 NPC"));
    const headBtns = dom("div", "room-panel-heading-actions");
    if (manageNpcs) {
      const manageNpcBtn = dom("button", "room-small-button", "管理 NPC 头像");
      manageNpcBtn.type = "button";
      manageNpcBtn.dataset.action = "manage-npcs";
      manageNpcBtn.dataset.testid = "library-manage-npcs";
      headBtns.append(manageNpcBtn);
    }
    const newBtn = dom("button", "room-small-button", "＋ 新建");
    newBtn.type = "button";
    newBtn.dataset.action = "module-new";
    newBtn.hidden = archived || !canModules;
    headBtns.append(newBtn);
    if (archiveKey) headBtns.append(archiveEntry.button);
    head.append(headTitle, headBtns);

    const listWrap = dom("div", "room-library-list");
    const modules = view.modules || [];
    if (!modules.length) {
      listWrap.append(dom("div", "room-panel-empty", "还没有手动录入的模组或 NPC 模板。"));
    } else {
      for (const m of modules) {
        const template = isTemplate(m.kind);
        const linkedNpc = template ? moduleNpc(npcList, m) : null;
        const fields = [
          m.appearance,
          ...Object.entries(m.core || {}).map(([key, value]) => `${key} ${value}`),
          ...Object.entries(m.archive || {}).map(
            ([key, value]) => `${key}：${value}`,
          ),
          ...(m.statuses || []).map(
            (status) => `${status.name}（${status.rounds} 轮）`,
          ),
        ].filter(Boolean);
        const card = dom("article", "room-library-card");
        const info = dom("div");
        const titleLine = dom("div", "room-library-card-head");
        if (template) {
          titleLine.append(
            createAvatarNode({
              url: linkedNpc?.avatar || null,
              name: m.name || "NPC",
              fallbackText: m.name || "N",
              kind: "npc",
              size: "sm",
              testId: `library-npc-avatar-${m.id}`,
            }),
          );
        }
        const titleMeta = dom("div", "room-library-card-title");
        titleMeta.append(
          dom("span", "room-chip", moduleType[m.kind] || moduleType.module),
          dom("h4", "", m.name || ""),
        );
        titleLine.append(titleMeta);
        info.append(titleLine, dom("p", "", m.text || ""));
        if (template && fields.length) {
          const details = dom("details");
          details.dataset.moduleDetail = String(m.id);
          details.open = openDetails.has(details.dataset.moduleDetail);
          const ul = dom("ul");
          for (const field of fields) ul.append(dom("li", "", field));
          details.append(dom("summary", "", "模板属性与档案"), ul);
          info.append(details);
        }
        const actionsWrap = dom("div");
        if (template && manageNpcs && (!linkedNpc?.cardId || canCards)) {
          const avBtn = dom(
            "button",
            "",
            linkedNpc?.avatar ? "更换头像" : "设置头像",
          );
          avBtn.type = "button";
          avBtn.dataset.moduleAvatar = m.id;
          avBtn.dataset.testid = `library-npc-avatar-btn-${m.id}`;
          actionsWrap.append(avBtn);
        }
        if (template && canCards) {
          const spawnBtn = dom("button", "", "生成角色卡");
          spawnBtn.type = "button";
          spawnBtn.dataset.moduleSpawn = m.id;
          spawnBtn.hidden = archived;
          actionsWrap.append(spawnBtn);
        }
        if (template && canCards && canCombat) {
          const initBtn = dom("button", "", "加入先攻");
          initBtn.type = "button";
          initBtn.dataset.moduleSpawn = m.id;
          initBtn.setAttribute("data-spawn-initiative", "");
          initBtn.hidden = archived;
          actionsWrap.append(initBtn);
        }
        const editBtn = dom("button", "", "编辑");
        editBtn.type = "button";
        editBtn.dataset.moduleEdit = m.id;
        editBtn.hidden = archived;
        const delBtn = dom("button", "", "删除");
        delBtn.type = "button";
        delBtn.dataset.moduleDelete = m.id;
        delBtn.hidden = archived;
        actionsWrap.append(editBtn, delBtn);
        card.append(info, actionsWrap);
        listWrap.append(card);
      }
    }
    container.replaceChildren(head, listWrap);
  };

  let reviewSig = "";
  const review = () => {
    const container = q("[data-review]");
    const seatNames = new Map(seats().map((s) => [s.id, s.name]));
    const drafts = (view.drafts || []).map((d) => ({
      id: d.id,
      name: d.name || seatNames.get(d.seat) || "AI 草稿",
      channel: d.channel || "",
      channelName: channelLabel(d.channel),
      text: d.text || "",
      intents: d.intents || [],
    }));
    const draftBadge = q("[data-draft-badge]");
    const reviewTabBtn = q('[data-panel="review"]');
    if (draftBadge) {
      draftBadge.hidden = drafts.length === 0;
      draftBadge.textContent =
        drafts.length > 99 ? "99+" : String(drafts.length);
    }
    if (reviewTabBtn) {
      reviewTabBtn.title = drafts.length
        ? `草稿与记录（${drafts.length} 条待审核草稿）`
        : "草稿与记录";
    }
    const sig = JSON.stringify([ctx.roomId, drafts]);
    if (sig === reviewSig) return;
    reviewSig = sig;
    const frag = document.createDocumentFragment();
    const draftHead = dom("div", "room-panel-heading");
    const draftTitle = dom("div");
    draftTitle.append(
      dom("h3", "", "待审核草稿"),
      dom("p", "", "确认后才会发送到对应频道。"),
    );
    draftHead.append(draftTitle);
    frag.append(draftHead);
    if (!drafts.length) {
      frag.append(dom("div", "room-panel-empty", "没有待审核草稿"));
    } else {
      for (const d of drafts) {
        const card = dom("article", "room-draft");
        const headRow = dom("div", "room-draft-head");
        headRow.append(
          dom("strong", "", d.name),
          dom("span", "room-chip", d.channelName),
        );
        card.append(headRow, dom("p", "", d.text));
        if (d.intents.length) {
          card.append(
            dom("p", "", `确认发送时一并执行：${d.intents.join("、")}`),
          );
        }
        const btnRow = dom("div", "room-draft-actions");
        const editBtn = dom("button", "", "编辑并发送");
        editBtn.type = "button";
        editBtn.dataset.draftEdit = d.id;
        const rejectBtn = dom("button", "", "拒绝");
        rejectBtn.type = "button";
        rejectBtn.dataset.draftReject = d.id;
        btnRow.append(editBtn, rejectBtn);
        card.append(btnRow);
        frag.append(card);
      }
    }
    const exportHead = dom("div", "room-panel-heading room-export-heading");
    const exportTitle = dom("div");
    exportTitle.append(
      dom("h3", "", "跑团记录"),
      dom("p", "", "按权限导出带角色区分的回放。"),
    );
    exportHead.append(exportTitle);
    const exportBtns = dom("div", "room-export-buttons");
    for (const [mode, caption] of [
      ["full", "完整实录 ↗"],
      ["story", "纯剧情 ↗"],
    ]) {
      const link = dom("a", "", caption);
      link.href = `/api/rooms/${encodeURIComponent(ctx.roomId)}/export?mode=${mode}`;
      link.target = "_blank";
      link.rel = "noopener";
      exportBtns.append(link);
    }
    const replayBtn = dom("button", "room-small-button", "染色回放");
    replayBtn.type = "button";
    replayBtn.dataset.action = "replay";
    exportBtns.append(replayBtn);
    frag.append(exportHead, exportBtns);
    container.replaceChildren(frag);
  };

  const panels = () => {
    const ruleset = resolveRoomRuleset(view);
    const allowed =
      ROOM_RULESET_META[ruleset]?.panels || ROOM_RULESET_META.custom.panels;
    root.querySelectorAll("[data-panel]").forEach((b) => {
      b.hidden = !allowed.includes(b.dataset.panel);
    });
    if (!allowed.includes(panel)) {
      panel = allowed[0] || "game";
    }
    root
      .querySelectorAll("[data-panel]")
      .forEach((b) => b.classList.toggle("active", b.dataset.panel === panel));
    for (const name of ["game", "scenes", "library", "review"])
      q(`[data-${name}]`).hidden = name !== panel;
    if (view.kind !== "lounge") {
      if (panel === "game") game?.update?.(view);
      else if (panel === "scenes") scenes?.update?.(view);
    }
  };
  const renderConnectionState = () => {
    const liveEl = q(".room-live");
    const stateEl = q("[data-room-state]");
    if (!stateEl) return;
    const lounge = view.kind === "lounge";
    const isReconnecting = connectionState === "reconnecting";
    liveEl?.classList.toggle("is-reconnecting", isReconnecting);
    stateEl.textContent = isReconnecting
      ? "重连中"
      : view.siteArchived
        ? "站点已封存 · 只读"
        : lounge
          ? "大厅"
          : view.archived
            ? "已结团 · 复盘中"
            : "实时房间";
  };
  const render = () => {
    if (destroyed) return;
    const lounge = view.kind === "lounge";
    const ruleset = lounge ? "custom" : resolveRoomRuleset(view);
    const rulesetMeta =
      ROOM_RULESET_META[ruleset] || ROOM_RULESET_META.custom;
    shell.classList.toggle("room-lounge", lounge);
    shell.dataset.ruleset = ruleset;
    workspace.dataset.ruleset = ruleset;
    fullChat.hidden = lounge;
    q("[data-room-name]").textContent = view.name || "未命名房间";
    const rulesetBadgeEl = q("[data-room-ruleset]");
    if (rulesetBadgeEl) {
      rulesetBadgeEl.hidden = lounge;
      rulesetBadgeEl.dataset.ruleset = ruleset;
      rulesetBadgeEl.className = `room-ruleset-badge ruleset-${ruleset}`;
      const ruleText = String(view.settings?.rule || "").trim();
      const showRuleSuffix =
        ruleText &&
        ruleText.toLowerCase() !== rulesetMeta.short.toLowerCase() &&
        ruleText !== "通用";
      rulesetBadgeEl.textContent = showRuleSuffix
        ? `${rulesetMeta.short} · ${ruleText}`
        : rulesetMeta.badge;
    }
    q("[data-workspace-eyebrow]").textContent = rulesetMeta.workspaceEyebrow;
    q("[data-workspace-title]").textContent = rulesetMeta.workspaceTitle;
    renderConnectionState();
    q("[data-archive]").hidden = q("[data-freeze]").hidden =
      lounge || view.siteArchived || !canAssignRole();
    q("[data-archive]").textContent = view.archived ? "恢复跑团" : "结团封存";
    q("[data-freeze]").textContent = view.settings?.frozen
      ? "解除冻结"
      : "冻结 AI";
    q('[data-action="settings"]').hidden =
      lounge || view.siteArchived || mySeat()?.role !== "kp";
    const backdropBtn = q("[data-backdrop]");
    if (backdropBtn) {
      backdropBtn.hidden = view.siteArchived || mySeat()?.kind !== "human";
    }
    backdropCtrl.apply(view.desktopBackground);
    activeNpcDialog?.updateNpcs?.(normalizeNpcIdentities(view));
    q('[data-action="invite"]').hidden =
      lounge || view.siteArchived || !view.invite;
    q("[data-leave-room]").hidden =
      lounge ||
      view.siteArchived ||
      mySeat()?.kind !== "human" ||
      !myUser() ||
      myUser() === view.owner;
    nav();
    members();
    audioPanel();
    renderThinkingBanner();
    renderMessages();
    inbox.update(view);
    composer();
    library();
    review();
    panels();
    root.querySelectorAll('[data-action="thread"]').forEach((button) => {
      button.hidden = view.siteArchived || mySeat()?.role === "observer";
    });
    if (!lounge) {
      game?.update?.(view);
      scenes?.update?.(view);
    }
  };
  try {
    game = renderGame(q("[data-game]"), {
      ...ctx,
      act: run,
      rawAct: runRaw,
      view,
    });
  } catch (e) {
    q("[data-game]").textContent = "游戏面板暂不可用";
    console.error(e);
  }
  try {
    scenes = renderScenes(q("[data-scenes]"), { ...ctx, act: run, view });
  } catch (e) {
    q("[data-scenes]").textContent = "场景面板暂不可用";
    console.error(e);
  }
  const settingsModal = () => {
    const s = view.settings || {};
    const ruleset = resolveRoomRuleset(view);
    if (mySeat()?.role !== "kp") {
      showModal(
        `${modalHead("房间设置")}<p class="room-dialog-intro">房间设置由主持人管理。房主可使用顶部冻结按钮暂停 AI。</p>`,
      );
      return;
    }
    showModal(
      `${modalHead("房间设置")}<form data-form="settings" class="room-form"><label>规则系统<select name="ruleset">${opts(
        [
          ["coc", "CoC（克苏鲁的呼唤）"],
          ["dnd", "D&D（龙与地下城）"],
          ["custom", "自定义（完整功能）"],
        ],
        ruleset,
      )}</select></label><label>私聊旁听<select name="listen">${opts(
        [
          ["read", "主持人只读旁听"],
          ["intervene", "主持人可介入"],
          ["off", "纯秘密模式"],
        ],
        s.listen,
      )}</select></label><label>队友血量可见性<select name="teamHP">${opts(
        [
          ["exact", "精确数值"],
          ["fuzzy", "模糊伤势"],
        ],
        s.teamHP,
      )}</select></label><div class="room-form-row"><label>规则名称<input name="rule" maxlength="48" required value="${esc(s.rule || "通用")}"></label><label data-dnd-dc-field ${ruleset === "coc" ? "hidden" : ""}>D&amp;D 默认难度<input name="dndDC" type="number" min="1" max="40" required value="${esc(s.dndDC ?? 10)}"></label></div><div class="room-form-row"><label>公屏 AI 连续回复上限<input type="number" name="publicLimit" min="0" max="100" value="${esc(s.publicLimit ?? 3)}"></label><label>私聊 AI 连续回复上限<input type="number" name="privateLimit" min="0" max="100" value="${esc(s.privateLimit ?? 3)}"></label></div><label class="room-check"><input type="checkbox" name="cardApproval" ${s.cardApproval ? "checked" : ""}> 玩家角色卡修改需审核</label><label class="room-check"><input type="checkbox" name="map_move_approval" ${s.map_move_approval ? "checked" : ""}> 玩家移动棋子需审核</label><label class="room-check"><input type="checkbox" name="frozen" ${s.frozen ? "checked" : ""}> 冻结所有 AI 自动响应</label><div class="room-form-actions"><button class="room-primary">保存设置</button><button type="button" class="room-icon-button" data-action="room-backdrop">桌面背景设置</button></div></form>`,
    );
  };
  const seatModal = (s) => {
    const permissions = {
      chat: "聊天",
      combat: "战斗",
      cards: "角色卡",
      map: "地图",
      scenes: "场景",
      modules: "模组",
      ledger: "记账",
      secrets: "秘密",
      drafts: "草稿",
      npc: "NPC",
    };
    const current = Array.isArray(s.permissions) ? s.permissions : [];
    const steward =
      view.kind !== "lounge" &&
      canAssignRole() &&
      (s.owner !== view.owner || myUser() === view.owner);
    const manager =
      s.kind === "ai" && s.admin === myUser() && mySeat()?.kind === "human";
    const rename = manager || s.id === myId();
    const reviewers = canManage() || manager;
    const canDraft = s.kind === "ai" && (manager || can("drafts"));
    const isOwner = mySeat()?.kind === "human" && myUser() === view.owner;
    const isKp = mySeat()?.kind === "human" && mySeat()?.role === "kp";
    const isOwnerHumanSeat = s.kind !== "ai" && s.owner === view.owner;
    const canRemoveSeat =
      !view.siteArchived &&
      view.kind !== "lounge" &&
      (isOwner || (isKp && s.role !== "kp")) &&
      s.id !== myId() &&
      !isOwnerHumanSeat;
    const health = seatHealthInfo(s);
    const avatarEditMode = view.siteArchived
      ? ""
      : s.kind === "human" && s.id === myId()
        ? "self"
        : s.kind === "ai" && !s.agentId && manager
          ? "seat"
          : s.kind === "ai" && s.agentId && s.owner === myUser()
            ? "agent"
            : "";
    showModal(
      `${modalHead(s.name)}<div class="room-identity-card"><span data-seat-modal-avatar></span><div><strong>${esc(s.name)}</strong><p>${esc(label(s.kind))} · ${esc(label(s.status))}</p><code title="真实席位 ID">${esc(s.id)}</code>${s.kind === "ai" ? `<p>本体标识：${esc(s.persona)}</p>` : ""}${health ? `<p class="room-health-note" data-health="${esc(health.state)}">${esc(health.tooltip)}</p>` : ""}${avatarEditMode ? `<div class="room-identity-actions"><button type="button" class="room-small-button" data-seat-avatar="${esc(s.id)}" data-seat-avatar-mode="${esc(avatarEditMode)}" data-testid="seat-edit-avatar">${s.avatar ? "更换头像" : "设置头像"}</button></div>` : ""}</div></div><form data-form="seat" class="room-form"><input type="hidden" name="seat" value="${esc(s.id)}">${rename ? `<label>${s.agentId ? "房内显示名称" : "显示名称"}<input name="name" value="${esc(s.name)}" required></label>` : ""}${
        steward
          ? `<label>跑团职能<select name="role">${opts(
              [
                ["kp", "主持人 KP"],
                ["assistant", "副主持"],
                ["pl", "玩家 PL"],
                ["observer", "旁观者"],
              ],
              s.role,
            )}</select></label><fieldset><legend>副主持权限</legend><div class="room-check-grid">${Object.entries(
              permissions,
            )
              .map(
                ([p, title]) =>
                  `<label class="room-check"><input type="checkbox" name="permission" value="${p}" ${current.includes(p) ? "checked" : ""}> ${title}</label>`,
              )
              .join("")}</div></fieldset>`
          : ""
      }${
        manager && !s.agentId
          ? `<label>专属管理员<select name="admin">${opts(
              seats()
                .filter((x) => x.kind === "human")
                .map((x) => [x.owner, `${x.name} · ${shortId(x.owner)}`]),
              s.admin,
            )}</select></label><p class="room-dialog-intro">更换管理员将使现有接入凭证失效。</p>`
          : ""
      }${
        manager
          ? `<label>唤醒策略<select name="wake">${opts(
              [
                ["mention", "点名或私聊"],
                ["free", "自由互动"],
                ["manual", "手动唤醒"],
              ],
              s.wake,
            )}</select></label><p class="room-dialog-intro" data-host-hint hidden></p>`
          : ""
      }${canDraft ? `<label class="room-check"><input type="checkbox" name="draft" ${s.draft ? "checked" : ""}> 发言前审核草稿</label>` : ""}${manager && s.agentId ? '<p class="room-dialog-intro">这个席位已绑定到站点 AI。可在<a href="#">大厅的「我的 AI」</a>管理连接和所在房间。</p>' : ""}<div class="room-form-actions">${rename || steward || manager || canDraft ? '<button class="room-primary">保存席位</button>' : ""}${s.kind === "ai" && reviewers ? `<button type="button" data-wake="${esc(s.id)}" aria-describedby="room-wake-note">唤醒 AI</button>` : ""}${canPairSeat(s.id) ? `<button type="button" data-action="pair-seat" data-pair-seat="${esc(s.id)}">连接 Agent</button><button type="button" data-key="${esc(s.id)}">重置接入凭证</button>` : ""}${canRemoveSeat ? `<button type="button" class="room-danger-button" data-remove-seat="${esc(s.id)}">移出房间</button>` : ""}</div>${s.kind === "ai" && reviewers ? `<p id="room-wake-note" class="room-dialog-intro" hidden>${standbyReason}，暂时无法唤醒。</p>` : ""}</form>`,
    );
    const seatForm = q('[data-form="seat"]');
    bindHostWake(view, s, seatForm.elements.role, seatForm.elements.wake, q("[data-host-hint]"));
    q("[data-seat-modal-avatar]")?.replaceWith(
      createAvatarNode({
        url: s.avatar || null,
        name: s.name || "",
        fallbackText: s.name || "?",
        kind: s.kind === "ai" ? "ai" : "human",
        size: "lg",
        shape: "rounded",
      }),
    );
    updateAgentActions();
  };
  const updateAgentActions = () => {
    const wake = q("[data-wake]");
    if (wake) {
      const seat = seats().find((item) => item.id === wake.dataset.wake);
      wake.disabled = isStandby(seat);
      q("#room-wake-note").hidden = !wake.disabled;
    }
    const form = q('[data-form="control"]');
    if (!form) return;
    const targets = controlTargets();
    if (!targets.length) {
      closeModal();
      notify(standbyReason);
      return;
    }
    const select = form.elements.seat;
    const selected = select.value;
    const options = [["", "请选择"], ...targets.map((s) => [s.id, `${s.name} · ${shortId(s.id)}`])];
    syncSelectOptions(select, options, "");
    if (selected && !select.value) q("[data-control-status]").textContent = standbyReason;
  };
  const moduleModal = (m) => {
    const kind = m?.kind || "module";
    const groups = [
      ["core", "属性与资源", Object.entries(m?.core || {})],
      ["archive", "完整档案", Object.entries(m?.archive || {})],
      ["statuses", "初始状态", m?.statuses || []],
    ];
    showModal(`${modalHead(m ? "编辑资料" : "新建资料")}
      <form data-form="module" class="room-form">
        <input type="hidden" name="id" value="${esc(m?.id || "")}">
        <label>类型<select name="kind">${opts(Object.entries(moduleType), kind)}</select></label>
        <label>名称<input name="name" required maxlength="100" value="${esc(m?.name || "")}"></label>
        <label>内容<textarea name="text" rows="4">${esc(m?.text || "")}</textarea></label>
        <div class="room-template-fields" data-template-fields ${isTemplate(kind) ? "" : "hidden"}>
          <label>外貌<input name="appearance" maxlength="1000" value="${esc(m?.appearance || "")}"></label>
          ${groups
            .map(
              ([type, label, rows]) => `<fieldset data-template-group="${type}">
            <legend>${label}</legend><div data-template-rows>${rows.map((row) => templateRow(type, row)).join("")}</div>
            <button type="button" class="room-icon-button" data-template-add="${type}">添加${label}条目</button>
          </fieldset>`,
            )
            .join("")}
        </div>
        <button class="room-primary">保存资料</button>
      </form>`);
  };
  const replayItems = () =>
    (view.events || [])
      .filter(
        (event) =>
          !event.hidden &&
          (event.channel === "ic" ||
            (replayMode === "full" && event.channel === "ooc")),
      )
      .map((event) => ({
        ...event,
        text: replayMode === "story" ? proseOnly(event.text) : event.text,
      }))
      .filter((event) => event.text.trim());
  const replayDraw = () => {
    const box = q("[data-replay-body]");
    if (!box) return;
    const list = replayItems();
    replayIndex = Math.max(0, Math.min(replayIndex, list.length));
    const slice = list.slice(0, replayIndex);
    if (!slice.length) {
      if (
        box.children.length !== 1 ||
        !box.firstElementChild.classList.contains("room-panel-empty")
      ) {
        box.replaceChildren(
          dom("div", "room-panel-empty", "按播放或下一条开始回放"),
        );
      }
      box.dataset.replaySig = "";
    } else {
      if (box.firstElementChild?.classList.contains("room-panel-empty")) {
        box.replaceChildren();
      }
      if (box.dataset.replayMode !== replayMode) {
        box.dataset.replayMode = replayMode;
        box.replaceChildren();
      }
      while (box.children.length > slice.length) {
        box.lastElementChild.remove();
      }
      for (let i = 0; i < slice.length; i++) {
        const e = slice[i];
        const speaker = identity(e);
        const lineSig = `${e.id}|${e.version}|${speaker}|${e.text}`;
        const existing = box.children[i];
        if (existing && existing.dataset.sig === lineSig) continue;
        const line = dom("article", "room-replay-line");
        line.dataset.sig = lineSig;
        line.style.setProperty("--avatar-color", portraitColor(e, portrait(e)));
        line.append(dom("strong", "", speaker), dom("span", "", e.text));
        if (existing) existing.replaceWith(line);
        else box.append(line);
      }
    }
    box.scrollTop = box.scrollHeight;
    const count = q("[data-replay-count]");
    if (count) count.textContent = `${replayIndex} / ${list.length}`;
    const button = q('[data-action="replay-play"]');
    if (button) button.textContent = replayTimer ? "暂停" : "播放";
  };
  const replayModal = () => {
    replayIndex = 0;
    replayMode = "full";
    showModal(
      `${modalHead("染色回放")}<p class="room-dialog-intro">按席位颜色重温公开频道。纯剧情隐藏场外频道和行内括号内容。</p><div class="room-replay-toolbar"><label>视图 <select data-replay-mode aria-label="视图"><option value="full">完整实录</option><option value="story">纯剧情</option></select></label><span data-replay-count></span></div><div class="room-replay-body" data-replay-body></div><div class="room-form-actions"><button data-action="replay-prev">上一条</button><button data-action="replay-play">播放</button><button data-action="replay-next">下一条</button></div>`,
    );
    replayDraw();
  };
  const actions = async (action, target, event) => {
    if (
      action === "close" ||
      (action === "backdrop" &&
        target.classList.contains("room-overlay") &&
        (backdropPointerDown || event?.detail === 0))
    )
      closeModal();
    else if (action === "local-audio-mute") {
      localMuted = !localMuted;
      saveLocalAudioPrefs();
      syncLocalAudioUi();
    } else if (action === "leave") {
      closeAllMediaDialogs();
      ctx.leave?.();
    } else if (action === "leave-room") {
      if (
        view.kind === "lounge" ||
        view.siteArchived ||
        mySeat()?.kind !== "human" ||
        !myUser() ||
        myUser() === view.owner
      )
        return;
      if (target?.disabled) return;
      if (!confirm("确定退出该房间吗？退出后需重新凭邀请码加入。")) return;
      if (target) target.disabled = true;
      try {
        await run("room.leave", {});
        closeAllMediaDialogs();
        notify("已退出房间", "success");
        ctx.leave?.();
      } finally {
        if (target && target.isConnected) target.disabled = false;
      }
    } else if (action === "switch-ui" || action === "switch-v2") {
      const targetVersion =
        action === "switch-v2"
          ? "v2"
          : String(target?.dataset?.uiVersion || "classic")
              .trim()
              .toLowerCase();
      if (ctx.switchUi) {
        ctx.switchUi(targetVersion);
      } else if (targetVersion === "v2" && ctx.switchToV2) {
        ctx.switchToV2();
      } else {
        const normalized =
          targetVersion === "v2" || targetVersion === "v3"
            ? targetVersion
            : "classic";
        try {
          localStorage.setItem("loreport_ui_version", normalized);
        } catch {}
        if (normalized !== "classic") {
          const hash =
            location.hash ||
            (ctx.roomId ? `#room/${encodeURIComponent(ctx.roomId)}` : "");
          location.assign(`/${normalized}/${hash}`);
        }
      }
    } else if (action === "scroll-bottom") scrollMessagesToBottom(true);
    else if (action === "full-chat")
      toggleChat(!shell.classList.contains("room-chat-only"));
    else if (action === "expand")
      root.querySelector(".room-shell").classList.toggle("room-expanded");
    else if (action === "archive") {
      const archived = !view.archived;
      if (
        !archived ||
        confirm(
          "结团后场内记录将封存，仍可在场外、私聊中复盘并导出记录。确认结团？",
        )
      ) {
        if (target) target.disabled = true;
        try {
          await run("room.archive", { archived });
        } finally {
          if (target) target.disabled = false;
        }
      }
    } else if (action === "freeze") {
      if (target) target.disabled = true;
      try {
        await run("room.settings", { frozen: !view.settings?.frozen });
      } finally {
        if (target) target.disabled = false;
      }
    }
    else if (action === "invite") {
      const { site, note } = inviteSiteInfo();
      showModal(
        `${modalHead("邀请同桌")}<p class="room-dialog-intro">站点地址 <span style="overflow-wrap:anywhere">${esc(site)}</span><br>${esc(note)}</p><textarea class="room-credential" aria-label="邀请码" readonly rows="2">${esc(view.invite || "当前身份无法查看邀请码")}</textarea><div class="room-form-actions"><button type="button" data-action="copy-key">复制邀请码</button>${
          view.invite && !view.siteArchived && view.kind !== "lounge"
            ? '<button type="button" class="room-danger-button" data-action="invite-rotate">重置邀请码</button>'
            : ""
        }</div>`,
      );
    } else if (action === "invite-rotate") {
      if (!view.invite || view.siteArchived || view.kind === "lounge") return;
      if (target?.disabled) return;
      if (!confirm("重置后旧邀请码立即失效，继续吗？")) return;
      if (target) target.disabled = true;
      try {
        const res = await run("invite.rotate", {});
        if (res?.invite) {
          view.invite = res.invite;
          const field = q(".room-credential");
          if (field) field.value = res.invite;
        }
        notify("邀请码已重置", "success");
      } finally {
        if (target && target.isConnected) target.disabled = false;
      }
    }
    else if (action === "replay") replayModal();
    else if (action === "replay-next") {
      replayIndex++;
      replayDraw();
    } else if (action === "replay-prev") {
      replayIndex--;
      replayDraw();
    } else if (action === "replay-play") {
      if (replayTimer) {
        clearInterval(replayTimer);
        replayTimer = null;
      } else {
        if (replayIndex >= replayItems().length) replayIndex = 0;
        replayTimer = setInterval(() => {
          if (replayIndex >= replayItems().length) {
            clearInterval(replayTimer);
            replayTimer = null;
          } else replayIndex++;
          replayDraw();
        }, 1200);
      }
      replayDraw();
    } else if (action === "settings") settingsModal();
    else if (action === "room-backdrop") {
      if (view.siteArchived || mySeat()?.kind !== "human") return;
      closeModal();
      closeDialogSafely(activeBackdropDialog);
      activeBackdropDialog = openBackdropDialog({
        roomName: view.name || "当前战役",
        desktopBackground: view.desktopBackground,
        onUpload: (file, { scope, requestId }) =>
          mediaApi.uploadRoomBackground(ctx.roomId || view.id, file, {
            scope,
            requestId,
          }),
        onReset: ({ scope, mode }) =>
          mediaApi.resetRoomBackground(ctx.roomId || view.id, { scope, mode }),
        onChanged: (nextBg) => {
          view.desktopBackground = normalizeDesktopBackground(nextBg);
          backdropCtrl.apply(view.desktopBackground);
          notify("桌面背景已更新", "success");
        },
        onAuthInvalid: ctx.onAuthInvalid,
        triggerEl: target,
        variant: "classic",
      });
    } else if (action === "manage-npcs") {
      openRoomNpcManager(target);
    } else if (action === "pair-seat") {
      const seat = target.dataset.pairSeat;
      if (canPairSeat(seat)) await openOnboarding(seat);
    } else if (action === "pair-issue" && onboarding) {
      await issuePairing(onboarding);
    } else if (
      action === "pair-manual" &&
      onboarding?.credential &&
      pairingAllowed(onboarding)
    ) {
      credentialModal(onboarding.credential, onboarding.seat);
    } else if (action === "pair-copy" && onboarding && pairingAllowed(onboarding)) {
      if (onboarding.pairDeadline <= performance.now()) return expirePairing();
      const field = q(".room-agent-instructions");
      await copyAgentInstructions(field, notify, () => !destroyed && field.isConnected);
    } else if (action === "add-ai") {
      const saved = pendingCreation?.data;
      showModal(
        `${modalHead("挂载 AI 席位 · 仅本桌")}<p class="room-dialog-intro">推荐在<a href="/#agents">大厅的「我的 AI」</a>登记和连接，再把 AI 派入本桌。${legacyAiSeatNote}</p><p class="room-dialog-intro" data-create-status role="status">${saved ? "正在确认上次请求，请继续创建。" : "创建后可复制接入文字给 Agent。"}</p><form data-form="add-ai" class="room-form"><label>席位名称<input name="name" required maxlength="80" placeholder="例如：小岚" value="${esc(saved?.name)}" ${saved ? "disabled" : ""}></label>${
          view.kind === "lounge"
            ? '<input type="hidden" name="role" value="pl">'
            : `<label>跑团职能<select name="role" ${saved ? "disabled" : ""}>${opts(
                [
                  ["pl", "玩家 PL"],
                  ...(canAssignRole()
                    ? [
                        ["kp", "主持人 KP"],
                        ["assistant", "副主持"],
                      ]
                    : []),
                  ["observer", "旁观者"],
                ],
                saved?.role || "pl",
              )}</select></label>`
        }<label>本体标识（可留空自动生成）<input name="persona" maxlength="120" placeholder="接入端使用的本体标识" value="${esc(saved?.persona)}" ${saved ? "disabled" : ""}></label><button class="room-primary" ${creatingAI ? "disabled" : ""}>${saved ? "继续创建 AI 席位" : "创建 AI 席位"}</button></form>`,
      );
    } else if (action === "thread")
      showModal(
        `${modalHead("新建私聊")}<form data-form="thread" class="room-form"><label>对话名称<input name="name" required placeholder="例如：秘密调查"></label><fieldset><legend>选择参与席位</legend><div class="room-check-grid">${seats()
          .filter((s) => s.id !== myId())
          .map(
            (s) =>
              `<label class="room-check"><input type="checkbox" name="member" value="${esc(s.id)}"> ${esc(s.name)} <small>${esc(shortId(s.id))}</small></label>`,
          )
          .join(
            "",
          )}</div></fieldset><button class="room-primary">创建对话</button></form>`,
      );
    else if (action === "module-new") moduleModal();
    else if (action === "control" && controlTargets().length)
      showModal(
        `${modalHead("本机操作请求")}<p class="room-dialog-intro">请求由该 AI 的本地接入端按管理员身份及本机策略处理，当前入口：${esc(channel)}。</p><form data-form="control" class="room-form"><label>目标 AI${selectSeat("seat", terminalSeat()?.id || "", controlTargets())}</label><p class="room-dialog-intro" data-control-status role="status"></p><label>操作<select name="operation">${opts(
          [
            ["host.read", "读取宿主文件"],
            ["host.write", "写入宿主文件"],
            ["host.delete", "删除宿主文件"],
            ["memory.list", "列出记忆"],
            ["memory.read", "读取记忆"],
            ["memory.write", "写入记忆"],
            ["persona.rollback", "回滚主人设"],
          ],
        )}</select></label><label>目标路径或回滚版本<input name="path"></label><label>写入内容<textarea name="content" rows="4"></textarea></label><button class="room-primary">提交请求</button></form>`,
      );
    else if (action === "audio-pick")
      showModal(
        `${modalHead("选择背景音乐")}<p class="room-dialog-intro">上传音频并同步给房间成员；文件会作为房间数据传输，上限 3 MiB。</p><form data-form="audio" class="room-form"><label>音频文件<input name="file" type="file" accept="audio/*" required></label><button class="room-primary">上传并播放</button></form>`,
      );
    else if (action === "effect-pick")
      showModal(
        `${modalHead("播放一次音效")}<p class="room-dialog-intro">音效会叠加在背景音乐上，并同步给房间成员（上限 3 MiB）。</p><form data-form="effect" class="room-form"><label>音频文件<input name="file" type="file" accept="audio/*" required></label><button class="room-primary">发送音效</button></form>`,
      );
    else if (action === "audio-toggle") {
      const a = view.audio || {};
      if (!a.track) {
        notify("请先选择音频");
        return;
      }
      if (target) target.disabled = true;
      try {
        await run("audio.set", {
          track: a.track,
          playing: !a.playing,
          position: audio.currentTime || 0,
          volume: Number(a.volume ?? 0.5),
        });
      } finally {
        if (target) target.disabled = false;
      }
    }
  };
  const onClick = async (e) => {
    const t = e.target.closest("button,[data-channel],[data-action]");
    if (
      !t ||
      !root.contains(t) ||
      (t.dataset.action === "backdrop" && e.target !== t)
    )
      return;
    try {
      if (t.dataset.channel) {
        channel = t.dataset.channel;
        unreadByChannel.delete(channel);
        render();
        return;
      }
      if (t.dataset.panel) {
        panel = t.dataset.panel;
        panels();
        return;
      }
      if (t.dataset.seat) {
        const s = seats().find((x) => x.id === t.dataset.seat);
        if (s) seatModal(s);
        return;
      }
      if (t.dataset.editEvent) {
        const ev = (view.events || []).find(
          (x) => String(x.id) === t.dataset.editEvent,
        );
        if (ev)
          showModal(
            `${modalHead("修正时间线")}<form data-form="timeline" class="room-form"><input type="hidden" name="event" value="${esc(ev.id)}"><label>消息内容<textarea name="text" rows="7">${esc(ev.text)}</textarea></label><div class="room-form-actions"><button class="room-primary" name="mode" value="edit">保存修订</button><button name="mode" value="restore">回滚上一版本</button>${ev.hidden ? "" : `<button name="mode" value="hide">隐藏消息</button>`}</div></form>`,
          );
        return;
      }
      if (t.dataset.seatAvatar) {
        const seatId = t.dataset.seatAvatar;
        const mode = t.dataset.seatAvatarMode || "";
        const s = seats().find((x) => x.id === seatId);
        if (!s || !mode) return;
        closeDialogSafely(activeSeatAvatarDialog);
        activeSeatAvatarDialog = openAvatarDialog({
          title:
            mode === "self"
              ? "我的头像"
              : `AI 头像 · ${s.name || "AI"}`,
          subtitle:
            mode === "self"
              ? "保存后将用于之后的聊天发言与席位展示，已发历史消息保持原快照。"
              : "独立设置该 AI 的头像，不会与其他 AI 或本人头像混用。",
          currentUrl: s.avatar || null,
          fallbackText: s.name || "?",
          kind: s.kind === "ai" ? "ai" : "human",
          variant: "classic",
          triggerEl: t,
          onAuthInvalid: ctx.onAuthInvalid,
          onUpload: (file, opts) => {
            if (mode === "self") return mediaApi.uploadMyAvatar(file, opts);
            if (mode === "agent" && s.agentId)
              return mediaApi.uploadAgentAvatar(s.agentId, file, opts);
            return mediaApi.uploadSeatAvatar(
              ctx.roomId || view.id,
              s.id,
              file,
              opts,
            );
          },
          onReset: () => {
            if (mode === "self") return mediaApi.deleteMyAvatar();
            if (mode === "agent" && s.agentId)
              return mediaApi.deleteAgentAvatar(s.agentId);
            return mediaApi.deleteSeatAvatar(ctx.roomId || view.id, s.id);
          },
          onSaved: (res, { action: saveAction }) => {
            const nextUrl = sanitizeMediaUrl(
              res?.avatar ?? res?.user?.avatar ?? res?.agent?.avatar ?? null,
            );
            s.avatar = nextUrl;
            const liveSeat = seats().find((x) => x.id === seatId);
            if (liveSeat) liveSeat.avatar = nextUrl;
            if (mode === "self" && typeof view.me === "object" && view.me) {
              view.me.avatar = nextUrl;
            }
            const modalAv = q(".room-identity-card .lp-avatar");
            if (modalAv) {
              updateAvatarNode(modalAv, {
                url: nextUrl,
                name: s.name || "",
                fallbackText: s.name || "?",
                kind: s.kind === "ai" ? "ai" : "human",
              });
            }
            if (t.isConnected) {
              t.textContent = nextUrl ? "更换头像" : "设置头像";
            }
            members();
            if (mode === "self") composer();
            notify(
              saveAction === "reset" ? "已恢复默认头像" : "头像已更新",
              "success",
            );
          },
        });
        return;
      }
      if (t.dataset.moduleAvatar) {
        const m = (view.modules || []).find(
          (x) => x.id === t.dataset.moduleAvatar,
        );
        if (!m || !canManageNpcs()) return;
        const npcList = normalizeNpcIdentities(view);
        const linkedNpc = moduleNpc(npcList, m);
        let resolvedNpcId = linkedNpc?.id || "";
        const ensureModuleNpcId = async () => {
          if (isPersistedNpcId(resolvedNpcId)) return resolvedNpcId;
          const saved = await runRaw("npc.save", {
            name: m.name,
            moduleId: m.id,
          });
          const nextId = saved?.id || saved?.npc?.id || "";
          if (!isPersistedNpcId(nextId)) {
            throw new Error("服务端未返回 NPC 身份 ID");
          }
          resolvedNpcId = nextId;
          return resolvedNpcId;
        };
        closeDialogSafely(activeModuleAvatarDialog);
        activeModuleAvatarDialog = openAvatarDialog({
          title: `NPC 头像 · ${m.name}`,
          subtitle: "更改后仅应用于后续以该 NPC 身份发送的消息，历史消息快照不变。",
          currentUrl: linkedNpc?.avatar || null,
          fallbackText: m.name || "N",
          kind: "npc",
          variant: "classic",
          triggerEl: t,
          onAuthInvalid: ctx.onAuthInvalid,
          onUpload: async (file, opts) => {
            const nid = await ensureModuleNpcId();
            return mediaApi.uploadNpcAvatar(
              ctx.roomId || view.id,
              nid,
              file,
              opts,
            );
          },
          onReset: async () => {
            const nid = await ensureModuleNpcId();
            return mediaApi.deleteNpcAvatar(ctx.roomId || view.id, nid);
          },
          onSaved: (_res, { action: saveAction }) => {
            notify(
              saveAction === "reset" ? "已恢复默认 NPC 头像" : "NPC 头像已更新",
              "success",
            );
          },
        });
        return;
      }
      if (t.dataset.moduleEdit) {
        const m = (view.modules || []).find(
          (x) => x.id === t.dataset.moduleEdit,
        );
        if (m) moduleModal(m);
        return;
      }
      if (t.dataset.moduleDelete) {
        if (confirm("删除这份资料？")) {
          t.disabled = true;
          try {
            await run("module.delete", { id: t.dataset.moduleDelete });
          } finally {
            t.disabled = false;
          }
        }
        return;
      }
      if (t.dataset.moduleSpawn) {
        t.disabled = true;
        try {
          await run("game.spawn_template", {
            template: t.dataset.moduleSpawn,
            initiative: t.hasAttribute("data-spawn-initiative"),
          });
          panel = "game";
          panels();
          notify("角色卡已生成", "success");
        } finally {
          t.disabled = false;
        }
        return;
      }
      if (t.hasAttribute("data-template-remove")) {
        t.closest("[data-template-row]").remove();
        return;
      }
      if (t.dataset.templateAdd) {
        const targetRows = t
          .closest("[data-template-group]")
          .querySelector("[data-template-rows]");
        targetRows.insertAdjacentHTML(
          "beforeend",
          templateRow(t.dataset.templateAdd),
        );
        targetRows.lastElementChild.querySelector("input").focus();
        return;
      }
      if (t.dataset.draftEdit) {
        const d = (view.drafts || []).find((x) => x.id === t.dataset.draftEdit);
        if (d)
          showModal(
            `${modalHead("审核 AI 草稿")}<p class="room-dialog-intro">目标频道：${esc(channelLabel(d.channel))}</p><form data-form="draft" class="room-form"><input type="hidden" name="id" value="${esc(d.id)}"><label>发送内容<textarea name="text" rows="8" required>${esc(d.text)}</textarea></label><button class="room-primary">确认并发送</button></form>`,
          );
        return;
      }
      if (t.dataset.draftReject) {
        if (t.disabled) return;
        t.disabled = true;
        try {
          await run("ai.draft", { id: t.dataset.draftReject, approve: false });
        } finally {
          t.disabled = false;
        }
        return;
      }
      if (t.dataset.wake) {
        if (
          t.disabled ||
          isStandby(seats().find((seat) => seat.id === t.dataset.wake))
        )
          return;
        t.disabled = true;
        try {
          const res = await run("ai.wake", { seat: t.dataset.wake });
          if (res?.woken === false) {
            notify(res.reason || "当前无法唤醒该 AI", "error");
          } else {
            notify("已请求唤醒", "success");
          }
        } finally {
          if (t.isConnected) updateAgentActions();
        }
        return;
      }
      if (t.dataset.key && canPairSeat(t.dataset.key)) {
        if (t.disabled || !confirm("重新生成凭证会使旧凭证失效，继续吗？"))
          return;
        t.disabled = true;
        try {
          const r = await run("seat.key", { seat: t.dataset.key });
          if (t.isConnected && canPairSeat(t.dataset.key))
            credentialModal(r?.credential, t.dataset.key);
        } finally {
          t.disabled = false;
        }
        return;
      }
      if (t.dataset.removeSeat) {
        const seatId = t.dataset.removeSeat;
        const targetSeat = seats().find((item) => item.id === seatId);
        if (!targetSeat || t.disabled) return;
        if (!confirm(`确定将「${targetSeat.name}」移出房间吗？`)) return;
        t.disabled = true;
        try {
          await run("seat.remove", { seat: seatId });
          notify(`已将「${targetSeat.name}」移出房间`, "success");
          closeModal();
        } finally {
          if (t.isConnected) t.disabled = false;
        }
        return;
      }
      if (t.dataset.action === "switch-ui") {
        if (
          e.defaultPrevented ||
          e.button !== 0 ||
          e.metaKey ||
          e.ctrlKey ||
          e.shiftKey ||
          e.altKey
        ) {
          return;
        }
        e.preventDefault();
        await actions("switch-ui", t, e);
        return;
      }
      if (t.dataset.action) await actions(t.dataset.action, t, e);
    } catch (_) {}
  };
  const credentialModal = (credential, seat) => {
    showModal(
      `${modalHead("AI 接入凭证")}<p class="room-dialog-intro">请立即复制并妥善保存此凭证，用于连接该 AI 席位。</p><textarea class="room-credential" readonly rows="4">${esc(credential || "未返回凭证")}</textarea><div class="room-form-actions"><button type="button" data-action="copy-key">复制凭证</button><button type="button" data-action="close">完成</button></div>`,
    );
    credentialSeat = seat;
  };
  const createAI = async (data) => {
    if (creatingAI) return;
    pendingCreation ||= {
      id: ctx.actionId(),
      data: { name: data.name, kind: "ai", role: data.role, persona: data.persona },
    };
    creatingAI = true;
    const showProgress = (message) => {
      const form = q('[data-form="add-ai"]');
      if (!form) return;
      q("[data-create-status]").textContent = message;
      for (const input of form.querySelectorAll("input, select"))
        input.disabled = !!pendingCreation;
      const button = form.querySelector("button");
      button.disabled = creatingAI;
      button.textContent = pendingCreation ? "继续创建 AI 席位" : "创建 AI 席位";
    };
    showProgress("正在创建 AI 席位…");
    let result;
    let errorMessage;
    try {
      result = await run("seat.add", pendingCreation.data, pendingCreation.id);
      if (result?.seat) pendingCreation = null;
    } catch (error) {
      if (error.status >= 400 && error.status < 500 && error.status !== 408) {
        pendingCreation = null;
        errorMessage = error.message;
      }
    } finally {
      creatingAI = false;
    }
    if (result?.seat) {
      if (q('[data-form="add-ai"]'))
        await openOnboarding(result.seat, {
          created: true,
          credential: result.credential,
        });
      else if (!destroyed) notify("AI 席位已创建，可从席位详情连接 Agent。", "success");
    } else {
      showProgress(errorMessage || "暂未确认创建结果。继续创建会重试同一请求。");
    }
  };
  const onSubmit = async (e) => {
    const form = e.target.closest("form[data-form]");
    if (!form) return;
    e.preventDefault();
    const f = new FormData(form);
    const data = Object.fromEntries(f.entries());
    const type = form.dataset.form;
    const submitter = e.submitter;
    if (type === "chat") {
      if (sending || isStandby(terminalSeat())) return;
      const sentChannel = channel;
      const text = String(composerTextarea.value || "").trim();
      const imagesAllowed = canSendImages();
      if (imagesAllowed && attachmentQueue.hasUploading(sentChannel)) {
        notify("图片仍在上传中，请稍候完成后再发送。", "info");
        return;
      }
      if (imagesAllowed && attachmentQueue.hasErrors(sentChannel)) {
        notify("存在上传失败的图片，请先重试或移除后再发送。", "error");
        return;
      }
      const attachmentIds = imagesAllowed
        ? attachmentQueue.getReadyAttachmentIds(sentChannel)
        : [];
      if (!text && !attachmentIds.length) return;
      const sentDraftSeq = channelDraftSeq.get(sentChannel) || 0;
      const portrayalPayload =
        sentChannel === "ic" ||
        (sentChannel.startsWith("dm/") && canWriteThread())
          ? portrayalCtrl.getPayload()
          : {};
      const payload = { channel: sentChannel, text };
      if (attachmentIds.length) payload.attachments = attachmentIds;
      if (portrayalPayload.asNpc) payload.asNpc = portrayalPayload.asNpc;
      else if (portrayalPayload.as) payload.as = portrayalPayload.as;
      const mentions = data.mention ? [data.mention] : [];
      if (mentions.length) payload.mentions = mentions;

      const idemKey = buildChatIdempotencyKey({
        channel: sentChannel,
        text,
        attachments: attachmentIds,
        as: payload.as || "",
        asNpc: payload.asNpc || "",
        mentions,
      });
      let pendingSend = pendingChatIds.get(sentChannel);
      if (!pendingSend || pendingSend.key !== idemKey) {
        pendingSend = { key: idemKey, id: ctx.actionId(), attachmentIds };
        pendingChatIds.set(sentChannel, pendingSend);
      }

      sending = true;
      syncComposerMediaState();
      try {
        const response = await run("chat.send", payload, pendingSend.id);
        if (destroyed) return;
        pendingChatIds.delete(sentChannel);
        const delivery = mentionNotice(response, seats());
        if (delivery && channel === sentChannel) notify(delivery, "info");
        const draftChanged =
          (channelDraftSeq.get(sentChannel) || 0) !== sentDraftSeq;
        const savedDraft = readDraft(sentChannel);
        if (!draftChanged && (!savedDraft || savedDraft.trim() === text)) {
          writeDraft(sentChannel, "");
        }
        const current = q("[data-composer] textarea");
        if (
          !draftChanged &&
          channel === sentChannel &&
          current?.value.trim() === text
        ) {
          current.value = "";
        }
        if (attachmentIds.length) {
          attachmentQueue.clearChannel(sentChannel);
        }
        if (channel === sentChannel) {
          mention = "";
          mentionSelect.value = "";
          scrollMessagesToBottom(false);
        }
      } catch (err) {
        if (err.status >= 400 && err.status < 500 && err.status !== 408) {
          pendingChatIds.delete(sentChannel);
        }
      } finally {
        sending = false;
        if (!destroyed) syncComposerMediaState();
      }
      return;
    }
    if (type === "add-ai") {
      try {
        await createAI(data);
      } catch (_) {}
      return;
    }
    if (form.dataset.submitting === "1") return;
    form.dataset.submitting = "1";
    const formButtons = [...form.querySelectorAll("button")];
    const prevDisabled = new Map(formButtons.map((b) => [b, b.disabled]));
    formButtons.forEach((b) => {
      b.disabled = true;
    });
    try {
      if (type === "settings") {
        const parsedDc = Number(data.dndDC);
        const settingsPayload = {
          listen: data.listen,
          teamHP: data.teamHP,
          rule: data.rule,
          dndDC:
            Number.isInteger(parsedDc) && parsedDc >= 1 && parsedDc <= 40
              ? parsedDc
              : Number(view.settings?.dndDC ?? 10),
          cardApproval: f.has("cardApproval"),
          map_move_approval: f.has("map_move_approval"),
          publicLimit: Number(data.publicLimit),
          privateLimit: Number(data.privateLimit),
          frozen: f.has("frozen"),
        };
        if (
          data.ruleset &&
          (view.ruleset !== undefined || view.settings?.ruleset !== undefined)
        ) {
          settingsPayload.ruleset = data.ruleset;
        }
        await run("room.settings", settingsPayload);
      } else if (type === "seat") {
        const s = seats().find((x) => x.id === data.seat);
        const payload = { seat: data.seat };
        for (const key of ["name", "role", "admin"])
          if (data[key] !== undefined && data[key] !== s?.[key])
            payload[key] = data[key];
        if (form.elements.wake?.dataset.explicit === "true")
          payload.wake = data.wake;
        if (
          form.querySelector('[name="draft"]') &&
          f.has("draft") !== !!s?.draft
        )
          payload.draft = f.has("draft");
        if (form.querySelector('[name="permission"]')) {
          const p = f.getAll("permission");
          if (
            JSON.stringify([...p].sort()) !==
            JSON.stringify([...(s?.permissions || [])].sort())
          )
            payload.permissions = p;
        }
        if (Object.keys(payload).length > 1) await run("seat.update", payload);
      } else if (type === "thread") {
        const members = f.getAll("member");
        if (!members.length) {
          notify("请选择至少一位参与者");
          return;
        }
        const r = await run("thread.create", { name: data.name, members });
        if (r?.id) {
          channel = `dm/${r.id}`;
          unreadByChannel.delete(channel);
          render();
        }
      } else if (type === "timeline") {
        const mode = submitter?.value || "edit";
        await run("timeline.edit", {
          event: data.event,
          text: data.text,
          ...(mode === "hide"
            ? { hide: true }
            : mode === "restore"
              ? { restore: true }
              : {}),
        });
      } else if (type === "module")
        await run("module.save", {
          ...(data.id ? { id: data.id } : {}),
          name: data.name,
          kind: data.kind,
          text: data.text,
          ...(isTemplate(data.kind)
            ? templatesData(form, data.appearance)
            : {}),
        });
      else if (type === "draft")
        await run("ai.draft", { id: data.id, approve: true, text: data.text });
      else if (type === "control") {
        if (!data.seat) {
          notify("请选择目标 AI");
          return;
        }
        if (!controlTargets().some((seat) => seat.id === data.seat)) {
          notify(standbyReason);
          return;
        }
        await run("control.request", {
          seat: data.seat,
          channel,
          operation: data.operation,
          path: data.path,
          content: data.content,
        });
      } else if (type === "audio" || type === "effect") {
        const file = f.get("file");
        if (!file || !file.type.startsWith("audio/")) {
          notify("请选择音频文件");
          return;
        }
        if (file.size <= 0) {
          notify("所选音频文件为空");
          return;
        }
        if (file.size > 3 * 1024 * 1024) {
          notify("音频文件请小于 3 MiB");
          return;
        }
        let track;
        try {
          track = await new Promise((resolve, reject) => {
            const reader = new FileReader();
            reader.onload = () => resolve(reader.result);
            reader.onerror = () => reject(new Error("读取音频文件失败，请重试"));
            reader.readAsDataURL(file);
          });
        } catch (err) {
          notify(err?.message || "读取音频文件失败，请重试");
          return;
        }
        if (type === "effect") await run("audio.effect", { track });
        else
          await run("audio.set", {
            track,
            playing: true,
            position: 0,
            volume: Number(view.audio?.volume ?? 0.5),
          });
      }
      closeModal();
    } catch (_) {
    } finally {
      delete form.dataset.submitting;
      if (form.isConnected) {
        for (const b of formButtons) b.disabled = prevDisabled.get(b) || false;
        if (type === "seat") updateAgentActions();
      }
    }
  };
  const onKey = (e) => {
    const imeActive =
      e.isComposing ||
      composing ||
      e.keyCode === 229 ||
      Date.now() - compositionEndedAt < 30;
    if (
      e.key === "Enter" &&
      !e.shiftKey &&
      !e.ctrlKey &&
      !e.metaKey &&
      !e.altKey &&
      !imeActive &&
      e.target.matches(".room-composer textarea")
    ) {
      e.preventDefault();
      e.target.closest("form").requestSubmit();
    }
    if (e.key === "Escape" && !imeActive) {
      if (q("[data-modal]").firstChild) closeModal();
      else if (
        shell.classList.contains("room-chat-only") &&
        !e.defaultPrevented
      )
        toggleChat(false);
    }
  };
  const onChange = async (e) => {
    if (e.target.matches('[data-form="settings"] [name="ruleset"]')) {
      const form = e.target.form;
      const nextRuleset = e.target.value;
      const dcField = form.querySelector("[data-dnd-dc-field]");
      if (dcField) dcField.hidden = nextRuleset === "coc";
      const ruleInput = form.querySelector('[name="rule"]');
      if (ruleInput) {
        const cur = ruleInput.value.trim();
        if (!cur || ["CoC", "D&D", "通用"].includes(cur)) {
          ruleInput.value =
            ROOM_RULESET_META[nextRuleset]?.defaultRule || "通用";
        }
      }
    }
    if (e.target.matches('[data-form="control"] [name="seat"]'))
      q("[data-control-status]").textContent = "";
    if (e.target.matches('[data-form="module"] [name="kind"]')) {
      e.target.form.querySelector("[data-template-fields]").hidden =
        !isTemplate(e.target.value);
    }
    if (e.target.matches("[data-replay-mode]")) {
      replayMode = e.target.value;
      replayIndex = 0;
      replayDraw();
    }
    if (e.target.matches("[data-audio-volume]")) {
      const a = view.audio || {};
      try {
        await run("audio.set", {
          track: a.track || "",
          playing: !!a.playing,
          position: audio.currentTime || 0,
          volume: Number(e.target.value),
        });
      } catch (_) {}
    }
  };
  const copy = async (e) => {
    if (e.target.closest('[data-action="copy-key"]')) {
      try {
        await navigator.clipboard.writeText(q(".room-credential").value);
        notify("凭证已复制", "success");
      } catch {
        notify("复制失败，请手动选择并复制");
      }
    }
  };
  const onPointerDown = (e) => {
    backdropPointerDown = e.target.classList?.contains("room-overlay") || false;
  };
  root.addEventListener("pointerdown", onPointerDown);
  root.addEventListener("click", onClick);
  root.addEventListener("click", copy);
  root.addEventListener("submit", onSubmit);
  root.addEventListener("keydown", onKey);
  root.addEventListener("change", onChange);
  render();
  return {
    setConnectionState(state) {
      connectionState = state === "reconnecting" ? "reconnecting" : "connected";
      renderConnectionState();
    },
    update(next) {
      const previousThread = thread();
      const previousTerminal = terminalSeat();
      const enteringLounge =
        next?.kind === "lounge" && (!receivedView || view.kind !== "lounge");
      view = next || view;
      receivedView = true;
      if (
        enteringLounge ||
        (previousThread && !thread()) ||
        (previousTerminal && !canOpenTerminal(terminalSeat()))
      ) {
        channel = "ooc";
        closeModal();
      }
      syncUnreadCounts();
      const pairButton = q("[data-pair-seat]");
      if (
        (onboarding && !pairingAllowed(onboarding)) ||
        (credentialSeat && !canPairSeat(credentialSeat)) ||
        (pairButton && !canPairSeat(pairButton.dataset.pairSeat))
      ) {
        closeModal();
      }
      updateAgentActions();
      render();
    },
    destroy() {
      destroyed = true;
      archiveEntry.destroy();
      clearOnboarding();
      closeDialogSafely(activeBackdropDialog);
      closeDialogSafely(activeNpcDialog?.dialog);
      closeDialogSafely(activeSeatAvatarDialog);
      closeDialogSafely(activeModuleAvatarDialog);
      activeBackdropDialog = null;
      activeNpcDialog = null;
      activeSeatAvatarDialog = null;
      activeModuleAvatarDialog = null;
      closeAllMediaDialogs();
      attachmentQueue.destroy();
      attachmentsBar.destroy();
      composerMediaInputs.destroy();
      imagePickBtn.removeEventListener("click", onImagePickClick);
      backdropCtrl.destroy();
      pendingChatIds.clear();
      clearTimeout(jumpScrollTimer);
      inbox.destroy();
      messagesResizeObserver?.disconnect();
      messagesBox.removeEventListener("scroll", onMessagesScroll);
      jumpBtn.removeEventListener("mousedown", onJumpMouseDown);
      composerTextarea.removeEventListener("input", onComposerInput);
      composerTextarea.removeEventListener("compositionstart", onCompositionStart);
      composerTextarea.removeEventListener("compositionend", onCompositionEnd);
      localVolInput.removeEventListener("input", onLocalVolInput);
      channelDrafts.clear();
      if (replayTimer) clearInterval(replayTimer);
      audio.pause();
      audio.removeAttribute("src");
      memberNodes.clear();
      eventNodes.clear();
      receiptNodes.clear();
      game?.destroy?.();
      scenes?.destroy?.();
      root.removeEventListener("pointerdown", onPointerDown);
      root.removeEventListener("click", onClick);
      root.removeEventListener("click", copy);
      root.removeEventListener("submit", onSubmit);
      root.removeEventListener("keydown", onKey);
      root.removeEventListener("change", onChange);
      root.replaceChildren();
    },
  };
}
