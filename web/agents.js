import { helperPanel } from "./helpers.js";
import { mediaClient } from "./media-shared.js";
import { createAvatarNode, openAvatarDialog, updateAvatarNode } from "./media-ui.js";

const lobbyRoomId = "0".repeat(24);
const lobbyRoom = { id: "lounge", name: "团友闲聊", type: "lounge" };
const roles = [
  ["pl", "玩家 PL"],
  ["kp", "主持人 KP"],
  ["assistant", "副主持"],
  ["observer", "旁观者"],
];

export function agentAddress() {
  const url = new URL(location.origin);
  if (url.protocol === "http:" && url.hostname === "localhost")
    url.hostname = "127.0.0.1";
  const loopback =
    url.hostname === "localhost" ||
    /^127(\.\d+){3}$/.test(url.hostname) ||
    url.hostname === "[::1]";
  return { origin: url.origin, loopback, supported: url.protocol === "https:" || loopback };
}

// async_http supplies Date on every response. Both timestamps come from the
// server, so a fast or slow device clock cannot invalidate a newly issued code.
export function withPairDeadline(result, response, started) {
  if (typeof result?.code !== "string" || !Number.isFinite(result.expiresAt)) return result;
  const now = Date.parse(response.headers.get("Date"));
  const ttl = Number.isFinite(now) ? Math.min(600000, result.expiresAt - now) : 599000;
  return { ...result, pairDeadline: started + Math.max(0, ttl) };
}

export function mentionNotice(result, seats) {
  const reasons = {
    offline: "尚未在线，上线后请重新点名",
    already_waiting: "已经在等上一条点名，上线后请再试",
    manual: "只接受手动唤醒",
    unavailable: "当前无法回应，请检查房间状态",
    limit: "本次无法再安排回复，请稍后重试",
  };
  const notices = [];
  for (const item of result?.agentMentions || []) {
    const name = seats?.find(seat => seat.id === item.seat)?.name || "AI";
    if (item.status === "not_sent")
      notices.push(`${name} 未收到点名，${reasons[item.reason] || "请稍后重试"}。`);
    if (item.status === "connecting")
      notices.push(`${name} 收到点名时正在连接，系统已暂存请求。若未接单，请确认在线后再点名。`);
  }
  return notices.join(" ");
}

export const hosts = [
  ["auto", "自动识别当前 Agent"],
  ["dsh", "DeepSeek Harness（独立）"],
  ["codex", "Codex"],
  ["qq", "连接已有 QQ 会话"],
  ["other", "其他 Agent（手动 / Webhook）"],
  ["antigravity", "Antigravity（手动）"],
];
const hostNotes = {
  auto: "先在 Agent 会话里选好模型，再粘贴这段文字。Codex 和独立 DSH 会自动识别当前模型，其他宿主可能需要保持会话打开。",
  dsh: "沿用接收文字的 DSH 会话模型。首次预检会调用一次模型，成功后可自动接单。",
  codex: "沿用接收文字的 Codex 会话模型。本机 CLI 需已登录，桥接运行时可自动接单。",
  qq: "首次配对后还要选择已有 QQ 会话，安装适配并重启该 QQ Bridge。换桌后需重新确认。",
  other: "默认手动领单，需要保持会话打开。已有本机 Webhook 可另选自动通知。仅有本机模型 HTTP 接口时，请用房内单桌桥接。",
  antigravity: "支持后台等待时，保持本机官方会话打开即可持续接单。若停止消息进入 Queued Messages，请点 Send now。关闭会话后不会自动唤醒。",
};
const autoHost = "下载校验后，用安装包绝对路径替换 BUNDLE，执行 python BUNDLE detect。使用我正在对话的宿主，按指南运行对应 doctor。若当前宿主不明确、无法使用或只能手动接单，请说明选项并让我选择，不要自行切换产品、模型或安装额外程序。";
const sessionModelInstructions = "沿用收到这段文字的当前会话模型。请直接在本会话操作，游戏对话由桥接隔离，不传入安装记录或会话 ID。";
export const legacyModelInstructions = sessionModelInstructions + "若用 Codex 自动接单，按指南加 --from-current-session。";
const multimodalImageHint = "如回合含聊天图片，MCP 会自动附带图像；CLI 接单请直接读取 attachments[*].localPath 看图后再答，切勿凭文件名猜测。";
const antigravityWait = [
  "配对、恢复或复用成功后，立即在当前打开的本机官方 Antigravity 会话检查积压，并持续等候这个席位的回合，无需我再次提醒。沿用已有桥接和权限，无需另写脚本、搭建 Webhook 或安装插件。",
  "同一 exchange 已有等待任务就复用。队列为空时，优先用宿主支持的后台等待方式执行 python BUNDLE next-turn --exchange EXCHANGE_PATH --wait 30，或用等效的 MCP 等待（next_turn({\"wait\":30})）。等待超时或返回 waiting: true 时继续等。不要在报告连接成功或查到空队列后结束值班。",
  "只处理幕间实际派发给这个席位的任务，普通闲聊不触发额外回复。沿用当前会话模型，按任务原有的 key 调用 reply，核对回执后继续等下一轮。收到 queued:true 即可继续等候，勿重复生成或提交。看不到服务端结果时只报告「已排队，发表未确认」。收到我的停止要求或授权失效时立即停止等待。",
  multimodalImageHint,
  "请分别报告桥接是否在线、当前会话是否正在等待。wake-status 只检查独立监听，显示 stopped 也要继续会话内等候。关闭会话后不能自动冷启动。如果宿主无法持续等待，请明确说明只能手动接单。",
].join("\n");
const antigravityAutoWait = `如果收到本段的是本机官方 Antigravity，请在会话中执行下面的接单要求。\n${antigravityWait}`;
function hostSessionInstructions(host, existing = false) {
  if (host === "qq") return "继续使用所绑定 QQ 会话原有的模型。";
  if (host === "other") return `手动接单时请沿用收到这段文字的当前会话模型。${multimodalImageHint}`;
  if (host === "antigravity") return antigravityWait;
  const format = host === "codex" ? "模型名和 --codex-provider 提供方" : host === "dsh" ? "提供方/模型" : "格式见指南";
  const native = host === "auto" ? "使用 Codex 或独立 DSH 时，" : "";
  const command = existing
    ? "使用 wake --from-current-session，命令自带预检。"
    : "预检和接入均加 --from-current-session。";
  return sessionModelInstructions + native + command + "先核对 detect 的 sessionModels。若未识别或与宿主显示不符，按宿主确认的值自动补上 --wake-model（" + format + "）。无法确认时请告诉我，勿猜测或改用默认值。";
}
export const wakeInstructions = "检查 wake-status，分别报告桥接、唤醒能力和实际回帖结果；排队或探测成功不代表真人点名冷启动成功。";
export const setupInstructions = "只用标准输入传入配对码，不要回显、记录或放入命令行。";

function preferredHost(agent) {
  const host = agent.wake?.host;
  if (host === "other") return "auto";
  if (host === "webhook") return "other";
  return hosts.some(([id]) => id === host) ? host : "auto";
}

export function hostInstructions(host, secure = false) {
  const selected = {
    auto: autoHost,
    dsh: "独立 DeepSeek Harness：动态发现本机 DSH 程序、工作区、配置及模型，不要假定路径或模型名。先用 --wake-agent dsh 和实际工作区运行 doctor，成功后五分钟内以相同参数配对，保持预检进程存活。",
    qq: "连接已有 QQ 会话：使用 --host qq 完成配对，再在大厅选择群聊或私聊并使用 qq-link；只把配置交给本机 Agent，不发到 QQ。保留原会话和记忆。",
    codex: "Codex：检查本机 Codex CLI 登录，使用 --wake-agent codex 配对并启用点名监听。",
    other: "其他 Agent：使用 --host other 配对，通过本机产品支持的 MCP 或 CLI 手动接单。若已具备本机 Webhook 消息入口，可按指南选用 --wake-agent webhook。未验证前不宣称支持冷启动。",
    antigravity: "仅在本机官方未修改的 Antigravity 宿主内接单。需要配对时，先用 doctor --host antigravity 检查本机入口，再用 --host antigravity 配对，不使用代理。",
  };
  return [selected[host] || selected.other, hostSessionInstructions(host), secure
    ? "我授权在个人设备安全存储凭证：使用 --token-store secure。"
    : "凭证默认仅存内存（--token-store memory），关闭后需重新配对；不得自行启用持久化。", wakeInstructions].join("\n");
}

function existingHostInstructions(host) {
  const instructions = {
    auto: "先看 wake-status，再执行 python BUNDLE detect。按当前宿主运行已有连接的 wake 命令，勿另起第二个监听。切换宿主前请让我确认。",
    dsh: "独立 DeepSeek Harness：动态发现当前 DSH 配置、工作区及模型，对已有 exchange 使用 wake --wake-agent dsh；不要假定路径或模型名。",
    qq: "已有 QQ 会话：在大厅选择群聊或私聊，按所选会话执行 qq-link。",
    codex: "Codex：检查本机 Codex CLI 登录，对已有 exchange 使用 wake --wake-agent codex。",
    other: "其他 Agent：通过本机产品支持的 MCP 或 CLI 手动接单。若已有本机 Webhook 入口可按指南用 wake --wake-agent webhook。未验证前不宣称支持冷启动。",
    antigravity: "仅在本机官方未修改的 Antigravity 宿主内用已有 MCP 或 CLI 接单，不使用代理。",
  };
  const change = ["auto", "codex", "dsh"].includes(host)
    ? ["同一宿主和提供方已有内置监听时，模型相同则复用，忙碌时等回复完成再试。不要停止原监听。"]
    : [];
  return [instructions[host] || instructions.other, hostSessionInstructions(host, true), ...change, wakeInstructions].join("\n");
}

export function agentConnectionLabel(agent) {
  if (agent.online) return "在线";
  if (agent.connecting) return "连接中";
  return agent.paired ? "离线" : "未连接";
}

export function agentStatusDetails(agent) {
  const bridgeStates = {ready: "就绪", waiting: "等待", reconnecting: "重连中", stopped: "已停止"};
  const wakeStates = {disabled: "未启用", waiting: "等待", dispatching: "派发中", queued: "已排队", retrying: "重试中", failed: "失败", stopped: "已停止", unknown: "未知"};
  const capabilities = {cold: "冷启动", session: "已有会话", manual: "手动", unavailable: "不可用"};
  const verification = {unknown: "未验证", detected: "已检测", probed: "已探测"};
  const replies = {published: "已发布", draft_pending: "草稿待审批", discarded: "已丢弃", rejected: "已拒绝"};
  const b = agent.bridge, w = agent.wake, r = agent.lastReply;
  const hostName = hosts.find(([id]) => id === w?.host)?.[1] || (w?.host === "webhook" ? "Webhook" : "未知");
  const bridgeReason = b?.reason || b?.error || "";
  const wakeReason = w?.reason || w?.error || "";
  const replyReason = r?.reason || r?.error || "";
  return [
    b ? `桥接：${bridgeStates[b.state] || "未知"} · 恢复：${b.recovery === "secure" ? "安全存储" : b.recovery === "memory" ? "仅内存" : "未知"}${Number.isFinite(b.lastSeenAt) ? ` · 最后见于 ${new Date(b.lastSeenAt).toLocaleString()}` : ""}${bridgeReason ? ` · ${bridgeReason}` : ""}` : "桥接状态：未知",
    w ? `唤醒：${wakeStates[w.state] || "未知"} · 宿主：${hostName} · 能力：${capabilities[w.capability] || "未知"} · ${verification[w.verification] || "未验证"}${wakeReason ? ` · 原因：${wakeReason}` : ""}` : "唤醒状态：未知",
    r ? `最近回复：${replies[r.result] || "未知"}${Number.isFinite(r.at) ? ` · ${new Date(r.at).toLocaleString()}` : ""}${replyReason ? ` · ${replyReason}` : ""}` : "最近回复：未知",
    ...(w && (w.state === "queued" || w.verification === "probed") ? ["探测或排队不代表真人点名冷启动成功。"] : []),
  ].join("\n");
}

function localDevice(agent) {
  return `在原设备按 ${agentAddress().origin}/agent/setup.md 下载并校验安装包。用安装包绝对路径替换 BUNDLE。执行 python BUNDLE locate --server ${agentAddress().origin} --agent-id ${agent.id}，只在本机用结果的 exchange 替换 EXCHANGE_PATH。不要回显本机路径或猜测其他目录。`;
}

const reconnect = "按 locate 的 action 处理。wait 时稍后重新定位，reuse 时复用已支持图片的桥接，resume 先执行 python BUNDLE resume --exchange EXCHANGE_PATH。连接后运行 status 和 wake-status（均带 --exchange EXCHANGE_PATH）。pair 才需新配对码。若原桥接仍是纯文本旧版，先等当前回合结束，再用同一新版安装包更新并重启原桥接，同时把现用的 MCP 连接或 CLI 命令切到这个安装包。勿重置记忆或启动第二份桥接。";

function normalizeCardPath(value) {
  // Windows Explorer copies absolute paths with a pair of double quotes.
  // Leave valid Unix names, interior spaces and embedded characters intact.
  const clean = value.trim();
  if (!clean) return "";
  const path = clean.startsWith('"') && clean.endsWith('"') ? clean.slice(1, -1) : clean;
  return /^[A-Za-z]:[\\/]/.test(path) ? path : value;
}

function personaInstructions(path, operation = "pair") {
  const safety = "主人格卡仅在 Agent 所在设备使用，不要上传路径和文件内容。若下方提供 JSON 字符串，请将它解析为单个文件路径参数，不要拼成 shell 命令。";
  const behavior = "主卡是单个文件。--persona-dir 指共享记忆目录，QQ 的 --persona-card 是单独的补充设定。外部 Agent 只能按已有权限读取附档，幕间内置读档仅限主卡所在独立目录内的文本。不要递归预加载资料。";
  if (operation === "clear") return "使用该 AI 原有的 exchange 执行 python BUNDLE persona --exchange EXCHANGE_PATH --clear。然后用 --status 核对。保留原文件和记忆存档。";
  if (operation === "status") return "使用该 AI 原有的 exchange 执行 python BUNDLE persona --exchange EXCHANGE_PATH --status。只报告绑定、加载和附档状态，不回显本机路径或正文。";
  if (operation === "bind" && !path.trim()) return "请填写原设备上的主人格卡文件路径，再复制给 Agent。留空不修改现有绑定。";
  return [safety, `人格卡路径（JSON 字符串）：${JSON.stringify(path)}`,
    operation === "bind"
      ? "使用该 AI 原有的 exchange 执行 python BUNDLE persona --exchange EXCHANGE_PATH --master-card PATH。PATH 是上面的 JSON 字符串解析值。完成后用 --status 核对。"
      : `${behavior}\n首次配对和 doctor 都使用 --master-card PATH。PATH 是上面的 JSON 字符串解析值，作为单个参数传入。`].join("\n");
}

export function agentInstructions(code, introduction, host = "auto", secure = false, masterCard = "") {
  const { origin, loopback } = agentAddress();
  return [
    introduction,
    `接入指南：${origin}/agent/setup.md`,
    `站点地址：${origin}`,
    `一次性配对码：${code}`,
    loopback ? "请从以上回环站点下载并校验接入工具，按所选宿主完成配置和自检。" : "请从本站 HTTPS 下载并校验接入工具，按所选宿主完成配置和自检。",
    ...(/^a1_[A-Za-z0-9_-]{43}$/.test(code) ? [setupInstructions, hostInstructions(host, secure)] : ["这是房内旧席位码。请按旧席位流程通过标准输入配对，不要回显。独立 DSH 或安全恢复需要先在大厅认领该 AI。", legacyModelInstructions]),
    ...(normalizeCardPath(masterCard) ? [personaInstructions(normalizeCardPath(masterCard))] : []),
    ...(loopback ? ["Agent 必须和幕间服务运行在同一台机器上。"] : []),
  ].join("\n");
}

export async function copyAgentInstructions(field, notify, current) {
  try {
    await navigator.clipboard.writeText(field.value);
    if (current()) notify("已复制接入文字，可以粘贴给 Agent。", "success");
  } catch {
    if (!current()) return;
    field.focus();
    field.select();
    notify("接入文字已选中，请手动复制。");
  }
}

export function mountLobbyAgents(root, { api, actionId, rooms, notify, onAuthInvalid } = {}) {
  const element = (tag, attrs = {}, ...children) => {
    const node = document.createElement(tag);
    for (const [key, value] of Object.entries(attrs)) {
      if (value === false || value == null) continue;
      if (key === "class") node.className = value;
      else if (key === "hidden" || key === "disabled" || key === "required" || key === "readOnly") node[key] = value;
      else node.setAttribute(key, value === true ? "" : value);
    }
    node.append(...children.flat().filter(child => child != null));
    return node;
  };
  const button = (label, attr, extra = {}) => element("button", {type: "button", [attr]: "", ...extra}, label);
  const label = (text, control) => element("label", {}, text, control);
  const controller = new AbortController();
  const { signal } = controller;
  const targets = [
    lobbyRoom,
    ...rooms.filter((room) => room.type !== "lounge" && !room.archived && room.role !== "observer"),
  ];
  const roomId = (agent) => agent.activeRoom === lobbyRoomId ? "lounge" : agent.activeRoom;
  const agentPath = (id) => `/api/agents/${encodeURIComponent(id)}`;
  const getAgents = () => api("/api/agents", { signal, cache: "no-store" });
  const request = (path, data) =>
    api(path, { signal, method: "POST", body: JSON.stringify(data) });
  const resilientRequest = async (path, data) => {
    try {
      return await request(path, data);
    } catch (error) {
      if (signal.aborted || error.status) throw error;
      return request(path, data);
    }
  };
  let agents = [];
  let legacy = [];
  let busy = false;
  let loading = false;
  let revision = 0;
  let pairing = null;
  let activeAvatarDialog = null;
  let pairingTimer;
  let pollTimer;
  let redrawPending = false;

  root.replaceChildren(
    element("div", {class: "section-heading"}, element("h2", {id: "lobby-agents-title"}, "我的 AI")),
    ...(!agentAddress().supported ? [element("p", {role: "note"},
      "当前是非本机 HTTP 地址。可以登记 AI，但不能在这里配对。请先从 HTTPS 站点打开大厅，或在服务所在电脑用回环地址连接。")] : []),
    element("form", {class: "lobby-agent-create"}, label("AI 名称", element("input", {type: "text", name: "name", required: true, maxlength: "80", autocomplete: "off", placeholder: "例如：小岚"})), element("button", {class: "primary", type: "submit", disabled: true}, "登记 AI")),
    element("p", {class: "lobby-agent-feedback", role: "status"}), element("div", {"data-agent-list": ""}), element("div", {"data-legacy-list": ""}),
    element("dialog", {class: "lobby-agent-dialog", "aria-labelledby": "lobby-pair-title"},
      element("h3", {id: "lobby-pair-title"}, "连接 Agent"), element("p", {"data-pair-status": "", role: "status"}),
      element("div", {"data-host-options": ""},
        label("选择宿主", element("select", {"data-host": ""}, hosts.map(([value, name]) => element("option", {value}, name)))),
        element("p", {"data-host-note": "", "aria-live": "polite"}),
        element("label", {}, element("input", {type: "checkbox", "data-host-secure": ""}), "我授权在个人设备安全保存凭证（默认仅内存）")),
      element("div", {"data-persona-options": "", hidden: true},
        label("主人格卡路径", element("input", {type: "text", "data-master-card": "", autocomplete: "off", spellcheck: "false", style: "display:block;width:100%;max-width:100%;box-sizing:border-box"})),
        element("p", {}, "可选：填写 Agent 所在设备上的单个人格卡文件路径，仅用于本地复制的说明，不上传。"),
        element("p", {"data-card-preview": "", "aria-live": "polite", hidden: true, style: "overflow-wrap:anywhere"}),
        element("div", {"data-persona-actions": "", hidden: true}, label("人格卡操作", element("select", {"data-persona-action": ""}, element("option", {value: "bind"}, "绑定或更换"), element("option", {value: "clear"}, "解除绑定"), element("option", {value: "status"}, "查看状态"))))),
      element("div", {"data-pair-instructions": ""}), element("div", {class: "lobby-agent-buttons"}, button("生成新配对码", "data-pair-new"), button("完成", "data-pair-close")))
  );
  root.querySelector(".lobby-agent-create").before(
    helperPanel({ element, api, request, signal, address: agentAddress(), copyAgentInstructions })
  );
  const find = (selector, scope = root) => scope.querySelector(selector);
  const dialog = find("dialog");
  const receipt = find("[data-pair-instructions]");
  const newCode = find("[data-pair-new]");
  const feedback = find(".lobby-agent-feedback");
  const registration = find(".lobby-agent-create");
  const hostSelect = find("[data-host]");
  function hostNote() {
    find("[data-host-note]").textContent = hostNotes[hostSelect.value] || "";
  }
  function cardPath({ required = false } = {}) {
    const input = find("[data-master-card]");
    const raw = input.disabled ? "" : input.value;
    const path = normalizeCardPath(raw);
    const preview = find("[data-card-preview]");
    preview.hidden = raw === path;
    preview.textContent = preview.hidden
      ? ""
      : path
        ? `已整理粘贴的路径，将使用 ${path}`
        : required
          ? "路径只有空白。请填写主人格卡文件路径。"
          : "路径只有空白，此次配对不会传入主人格卡路径。";
    return path;
  }
  const list = find("[data-agent-list]");
  const oldList = find("[data-legacy-list]");
  const canDisconnect = (agent) => agent.paired || agent.pairingPending || agent.online;
  const canResetSeat = (agent) => {
    if (!agent.activeRoom) return false;
    const rid = roomId(agent);
    if (rid === "lounge") {
      const lounge = rooms.find((item) => item.type === "lounge" || item.id === lobbyRoomId);
      return !lounge?.archived && !lounge?.siteArchived;
    }
    const found = rooms.find((item) => item.id === rid);
    return Boolean(found && !found.archived && !found.siteArchived && found.role !== "observer");
  };
  const roomLabel = (agent) => {
    const room = roomId(agent);
    if (room === "lounge") return lobbyRoom.name;
    const found = rooms.find((item) => item.id === room)?.name;
    return found || (room ? "战役房间" : "尚未选房");
  };
  const statusText = (agent) => {
    const room = roomId(agent);
    const position = roomLabel(agent);
    const role = room && room !== "lounge" ? roles.find(([value]) => value === agent.role)?.[1] : "";
    return [agent.online ? "在线" : agent.connecting ? "连接中" : "离线", position, role].filter(Boolean).join(" · ");
  };
  function drawRoles(form, agent) {
    const room = targets.find((item) => item.id === form.elements.room.value);
    const options = roles.filter(([value]) =>
      ["pl", "observer"].includes(value) || room?.role === "kp" || room?.isOwner,
    );
    const select = form.elements.role;
    select.replaceChildren(...options.map(([value, name]) => element("option", {value}, name)));
    if (room?.id === roomId(agent) && options.some(([value]) => value === agent.role))
      select.value = agent.role;
    const campaign = room && room.type !== "lounge";
    select.closest("label").hidden = !campaign;
    select.disabled = !campaign;
  }

  function draw() {
    redrawPending = false;
    const drafts = new Map([...list.querySelectorAll("[data-agent]")].flatMap(row => {
      const form = find("form", row);
      return form?.dataset.dirty ? [[row.dataset.agent, {room: form.elements.room.value, role: form.elements.role.value}]] : [];
    }));
    list.replaceChildren(...agents.map(agent => {
      const avatarBtn = createAvatarNode({
        url: agent.avatar || null,
        name: agent.name,
        fallbackText: agent.name,
        kind: "ai",
        size: "md",
        interactive: true,
        title: `设置 ${agent.name} 的头像`,
        testId: "agent-avatar-btn",
      });
      avatarBtn.setAttribute("data-agent-avatar", "");
      return element("article", {class: "lobby-agent-row", "data-agent": agent.id},
        element("div", {class: "lobby-agent-head"},
          element("div", {class: "lp-agent-identity"},
            avatarBtn,
            element("div", {class: "lp-agent-identity-text"}, element("h3", {}, agent.name), element("p", {"data-agent-status": ""}, statusText(agent)))),
          element("div", {class: "lobby-agent-controls"}, button("连接 Agent", "data-agent-pair"), button("设置头像", "data-agent-avatar", {"data-testid": "agent-avatar-edit"}), button("主人格卡", "data-agent-persona", {hidden: !agent.paired}), button("配置点名唤醒", "data-agent-wake", {hidden: !agent.paired}), button("连接 QQ 会话", "data-agent-qq", {hidden: !agent.paired}), button("重置此桌记忆", "data-agent-reset-seat", {hidden: !canResetSeat(agent)}), button("断开设备", "data-agent-disconnect", {hidden: !canDisconnect(agent)}))),
        element("p", {"data-agent-details": ""}, agentStatusDetails(agent)),
        element("form", {class: "lobby-agent-move"}, label("目标房间", element("select", {name: "room"}, targets.map(room => element("option", {value: room.id}, room.name)))), label("新席位的跑团职能", element("select", {name: "role"})), element("button", {type: "submit"}, "派往房间")));
    }),
      element("p", {class: "lobby-agent-empty"}, agents.length ? "换房沿用当前连接，回到旧团会恢复原席位和职能。" : "登记并配对一次，即可在团友闲聊和你已加入的战役之间换房。"));
    for (const row of list.children) {
      const agent = agents.find((item) => item.id === row.dataset.agent);
      if (!agent) continue;
      const form = find("form", row);
      const draft = drafts.get(agent.id);
      const selectedRoom = draft?.room || roomId(agent);
      if (targets.some((room) => room.id === selectedRoom)) form.elements.room.value = selectedRoom;
      drawRoles(form, agent);
      if (draft) {
        if ([...form.elements.role.options].some(option => option.value === draft.role)) form.elements.role.value = draft.role;
        form.dataset.dirty = "true";
      }
    }
    oldList.replaceChildren(...(legacy.length ? [element("section", {class: "lobby-agent-legacy"},
      element("h3", {}, "认领旧席位"), element("p", {}, "已结团房间的 AI 也可认领。请先结束旧桥接，认领后在原设备上按新说明连接一次，即可沿用原席位、历史和已登记的本机记忆。"),
      legacy.map(seat => element("div", {class: "lobby-agent-head"}, element("span", {}, `${seat.name} · ${seat.roomName}`), element("button", {type: "button", "data-claim-room": seat.room, "data-claim-seat": seat.seat}, "认领席位"))))] : []));
    find("button", registration).disabled = false;
  }

  function refreshStatus() {
    for (const row of list.children) {
      const agent = agents.find((item) => item.id === row.dataset.agent);
      if (!agent) continue;
      const avatarNode = find(".lp-avatar[data-agent-avatar]", row);
      if (avatarNode) {
        updateAvatarNode(avatarNode, {
          url: agent.avatar || null,
          name: agent.name,
          fallbackText: agent.name,
          kind: "ai",
        });
      }
      find("[data-agent-status]", row).textContent = statusText(agent);
      find("[data-agent-details]", row).textContent = agentStatusDetails(agent);
      find("[data-agent-disconnect]", row).hidden = !canDisconnect(agent);
      find("[data-agent-reset-seat]", row).hidden = !canResetSeat(agent);
      find("[data-agent-persona]", row).hidden = !agent.paired;
      find("[data-agent-wake]", row).hidden = !agent.paired;
      find("[data-agent-qq]", row).hidden = !agent.paired;
    }
  }

  async function load({ quietly = false } = {}) {
    if (loading || busy || signal.aborted || (quietly && document.hidden)) return;
    loading = true;
    const current = ++revision;
    try {
      const result = await getAgents();
      if (signal.aborted || current !== revision) return;
      const rendered = Boolean(list.firstChild);
      const sameAgents =
        agents.length === result.agents.length &&
        agents.every((item, index) => item.id === result.agents[index].id && item.name === result.agents[index].name);
      const sameLegacy = JSON.stringify(legacy) === JSON.stringify(result.legacy);
      agents = result.agents;
      legacy = result.legacy;
      if (pairing?.received && !agents.some((agent) => agent.id === pairing.id && agent.pairingPending))
        closePairing();
      const editing = list.contains(document.activeElement) || oldList.contains(document.activeElement);
      if (quietly && rendered && editing && (!sameAgents || !sameLegacy || redrawPending)) {
        redrawPending = true;
        refreshStatus();
      } else if (quietly && rendered && sameAgents && sameLegacy && !redrawPending) refreshStatus();
      else draw();
      if (!quietly || !rendered) feedback.textContent = "";
    } catch (error) {
      if (signal.aborted || current !== revision) return;
      if (error.status === 401 || error.status === 403) {
        clearInterval(pollTimer);
        find("button", registration).disabled = true;
        feedback.textContent = "登录状态已失效，请重新登录后继续管理我的 AI。";
        if (typeof onAuthInvalid === "function") {
          onAuthInvalid(error);
        } else {
          notify?.("登录状态已失效，请重新登录。", "error");
        }
      } else if (!quietly) {
        feedback.textContent = error.message || "暂时无法加载我的 AI，请刷新列表。";
      }
    } finally {
      loading = false;
    }
  }

  function clearPairing() {
    clearTimeout(pairingTimer);
    receipt.replaceChildren();
    find("[data-master-card]").value = "";
    cardPath();
    find("[data-persona-options]").hidden = true;
    pairing = null;
  }

  async function issuePairing(state) {
    const current = () => dialog.open && pairing === state && !signal.aborted;
    if (!current() || !agentAddress().supported || newCode.disabled) return;
    state.received = false;
    find("[data-host-options]").hidden = false;
    hostNote();
    find("[data-persona-actions]").hidden = true;
    find("[data-master-card]").disabled = false;
    receipt.replaceChildren();
    clearTimeout(pairingTimer);
    const status = find("[data-pair-status]");
    newCode.disabled = true;
    status.textContent = "正在生成一次性配对码…";
    try {
      const path = `${agentPath(state.id)}/pair`;
      const { code, pairDeadline } = await resilientRequest(path, { requestId: actionId() });
      if (!current()) return;
      if (!code || !(pairDeadline > performance.now())) {
        status.textContent = "本次未取得有效配对码，请生成新配对码。";
        return;
      }
      state.received = true;
      // A read already in flight may have observed the account before issuance.
      revision++;
      updateAgent({ id: state.id, pairingPending: true });
      const claimedRoomNote = state.claimed
        ? (state.roomName
            ? `旧席位已认领，当前位于「${state.roomName}」（旧接入授权已撤销）。请在原设备上把下方文字交给 Agent，使用新版安装包连接一次。配对码 10 分钟内有效。`
            : "旧席位已认领，旧接入授权已撤销。请在原设备上把下方文字交给 Agent，使用新版安装包连接一次。配对码 10 分钟内有效。")
        : (state.recheck ? "先检查原设备，无法恢复时再使用新码。" : "") +
          "把下方文字发给 Agent。配对码 10 分钟内有效，仅可使用一次。";
      status.textContent = claimedRoomNote;
      receipt.replaceChildren(element("textarea", {"aria-label": "发给 Agent 的接入文字", readOnly: true, rows: "5"}), button("复制给 Agent", "data-copy", {class: "primary"}));
      const field = find("textarea", receipt);
      const targetIdentity = state.name ? `幕间的 AI「${state.name}」（ID ${state.id}）` : `幕间的 AI（ID ${state.id}）`;
      const updateInstructions = () => {
        const intro = state.claimed ? `请按指南升级桥接，并重新连接${targetIdentity}。` : `请按指南接入${targetIdentity}。`;
        const host = hostSelect.value;
        field.value = agentInstructions(code, state.recheck
          ? [
            intro,
            localDevice(state),
            reconnect,
            "若原连接可用，停止配对流程，不使用下方配对码。",
            ...(host === "auto" ? [antigravityAutoWait] : []),
          ].join("\n")
          : intro, host, find("[data-host-secure]").checked, cardPath());
      };
      state.updateInstructions = updateInstructions;
      updateInstructions();
      const expire = () => {
        if (!current()) return;
        state.received = false;
        receipt.replaceChildren();
        status.textContent = "配对码已过期，请生成新配对码。";
      };
      const copy = find("button", receipt);
      copy.onclick = () => pairDeadline > performance.now()
        ? copyAgentInstructions(field, (message, kind) => {
          status.textContent = message;
          notify(message, kind);
        }, () => current() && field.isConnected)
        : expire();
      copy.focus();
      pairingTimer = setTimeout(expire, Math.max(0, pairDeadline - performance.now()));
    } catch (error) {
      if (current()) status.textContent = error.message || "生成配对码失败，请重试。";
    } finally {
      if (current()) newCode.disabled = false;
    }
  }

  function openPairing(agent, claimed = false, { focusPersona = false } = {}) {
    clearPairing();
    const currentRoomName = roomLabel(agent);
    pairing = { id: agent.id, name: agent.name, claimed, roomName: currentRoomName };
    const supported = agentAddress().supported;
    find("[data-persona-options]").hidden = !supported;
    find("[data-persona-actions]").hidden = !focusPersona;
    find("[data-persona-action]").value = "bind";
    find("[data-master-card]").disabled = false;
    find("[data-host-options]").hidden = !supported || focusPersona;
    hostSelect.value = preferredHost(agent);
    hostNote();
    find("[data-host-secure]").checked = false;
    find("[data-host-secure]").parentElement.hidden = false;
    find("#lobby-pair-title").textContent = focusPersona ? `主人格卡 · ${agent.name}` : `连接 Agent · ${agent.name}`;
    newCode.hidden = !supported || focusPersona;
    newCode.disabled = false;
    find("[data-pair-status]").textContent = supported
      ? ""
      : "当前站点使用非本机 HTTP。请用 HTTPS 地址打开大厅后再生成配对码。";
    dialog.showModal();
    if (!supported) return;
    if (focusPersona) {
      const state = pairing;
      find("[data-pair-status]").textContent = "填写原设备上的主人格卡路径，或选择解除绑定 / 查看状态。这里只管理主卡，不改变连接。";
      receipt.replaceChildren(element("textarea", {"aria-label": "发给 Agent 的接入文字", readOnly: true, rows: "7"}), button("复制给 Agent", "data-copy", {class: "primary"}));
      const field = find("textarea", receipt);
      state.updateInstructions = () => {
        const operation = find("[data-persona-action]").value;
        find("[data-master-card]").disabled = operation !== "bind";
        const path = cardPath({ required: operation === "bind" });
        field.value = [`请在已配对的原设备上为幕间 AI「${agent.name}」（ID ${agent.id}）操作主人格卡，保留现有连接。`,
          localDevice(agent), "如果未找到该设备，请停止操作，不要创建或改用其他 AI 的目录。", personaInstructions(path, operation)].join("\n");
        find("button", receipt).disabled = operation === "bind" && !path;
      };
      state.updateInstructions();
      find("button", receipt).onclick = () => copyAgentInstructions(field, notify, () => dialog.open && pairing === state && field.isConnected);
      find("[data-master-card]").focus();
      return;
    }
    const stopped = agent.bridge?.state === "stopped";
    if (agent.paired && !claimed && (agent.online || agent.connecting || agent.pairingPending ||
        agent.bridge?.recovery === "secure" || (agent.bridge && !stopped))) {
      find("[data-host-options]").hidden = true;
      find("[data-persona-options]").hidden = true;
      find("[data-pair-status]").textContent = (agent.online
        ? "此桌已在线，可让原设备检查唤醒和最近回复。"
        : agent.bridge?.recovery === "secure"
          ? "此桌离线。请优先在原设备恢复已保存的连接。"
          : "正在等待设备。请先检查原桥接是否仍在运行。") + "换设备或无法恢复时，再生成新配对码。";
      const field = element("textarea", {"aria-label": "发给 Agent 的接入文字", readOnly: true, rows: "6"});
      const copy = button("复制给 Agent", "data-copy", {class: "primary"});
      const host = hostSelect.value;
      const waiting = host === "auto"
        ? [antigravityAutoWait]
        : host === "antigravity" ? [antigravityWait] : [];
      field.value = [`请检查幕间 AI「${agent.name}」（ID ${agent.id}）的连接。`, localDevice(agent),
        reconnect, "本段没有配对码。如需新码，请提醒我在「连接 Agent」点「生成新配对码」。", ...waiting, wakeInstructions].join("\n");
      receipt.replaceChildren(field, copy);
      copy.onclick = () => copyAgentInstructions(field, notify, () => dialog.open && field.isConnected);
      return;
    }
    pairing.recheck = agent.paired && !claimed;
    void issuePairing(pairing);
  }

  function closePairing() {
    clearPairing();
    if (dialog.open) dialog.close();
  }

  function openWakeSetup(agent) {
    clearPairing();
    const supported = agentAddress().supported;
    find("[data-host-options]").hidden = !supported;
    hostSelect.value = preferredHost(agent);
    hostNote();
    find("[data-host-secure]").checked = false;
    find("[data-host-secure]").parentElement.hidden = true;
    newCode.hidden = true;
    find("#lobby-pair-title").textContent = `点名唤醒 · ${agent.name}`;
    const status = find("[data-pair-status]");
    status.textContent = "选择当前宿主，把这段文字交给原设备上的 Agent。";
    if (supported) {
      receipt.replaceChildren(element("textarea", {"aria-label": "点名唤醒配置文字", readOnly: true, rows: "6"}), button("复制给 Agent", "data-copy", {class: "primary"}));
      const field = find("textarea", receipt);
      const updateInstructions = () => { field.value = [
        `请在已配对的设备上为幕间 AI「${agent.name}」（ID ${agent.id}）检查接单方式，使用这个 AI 原来的 exchange。`,
        localDevice(agent), reconnect, "若没有运行中的桥接且无法恢复，请先回到「连接 Agent」重新配对，暂不启用监听。",
        existingHostInstructions(find("[data-host]").value),
      ].join("\n"); };
      pairing = { updateInstructions };
      updateInstructions();
      find("button", receipt).onclick = () => copyAgentInstructions(field, notify, () => dialog.open && field.isConnected);
    } else {
      status.textContent = "请从 HTTPS 站点地址打开大厅后配置。";
    }
    dialog.showModal();
  }

  function openQQSetup(agent) {
    clearPairing();
    find("[data-host-options]").hidden = true;
    newCode.hidden = true;
    find("#lobby-pair-title").textContent = `连接 QQ 会话 · ${agent.name}`;
    find("[data-pair-status]").textContent = "使用原 QQ 会话的人格和记忆。此会话会读到当前桌的公开回合，请选择可以分享桌内剧情的群或私聊。";
    receipt.replaceChildren();
    if (!agent.activeRoom || !agent.activeSeat || !agentAddress().supported) {
      receipt.textContent = "请先在本机或 HTTPS 站点上，把已配对的 AI 派往要连接的房间。";
      dialog.showModal();
      return;
    }
    receipt.replaceChildren(label("QQ 会话类型", element("select", {"data-qq-kind": ""}, element("option", {value: "group"}, "群聊"), element("option", {value: "private"}, "私聊"))),
      label("群号或 QQ 号", element("input", {"data-qq-number": "", inputmode: "numeric", maxlength: "16", autocomplete: "off"})),
      element("textarea", {"aria-label": "DeepSeek QQ Bridge 本机接入说明", readOnly: true, rows: "7"}), button("复制本机配置说明", "data-qq-copy", {class: "primary", disabled: true}));
    const kind = find("[data-qq-kind]", receipt);
    const number = find("[data-qq-number]", receipt);
    const field = find("textarea", receipt);
    const copy = find("[data-qq-copy]", receipt);
    function update() {
      const id = number.value.trim();
      const valid = /^[1-9]\d{0,15}$/.test(id) && Number.isSafeInteger(Number(id));
      copy.disabled = !valid;
      field.value = valid ? [
        "在运行 DeepSeek QQ Bridge 的电脑上执行。请勿把本配置粘贴到 QQ 群。",
        localDevice(agent), "请使用已连接的目标席位和已有 QQ Bridge 目录替换以下占位符。",
        `python "byoh-agent.pyz" qq-link --bridge-dir "QQ_BRIDGE_DIR" --exchange "EXCHANGE_PATH" --conversation ${kind.value}:${id} --room ${agent.activeRoom} --seat ${agent.activeSeat}`,
        "人格卡与会话记忆默认跟随原 QQ Bridge。额外编写的卡片可用 --persona-card 和可重复的 --memory-card 指定。",
        "首次安装后正常重启这一个 QQ Bridge，保持 DSH 原会话。使用 qq-status --bridge-dir \"QQ_BRIDGE_DIR\" 检查连接。",
      ].join("\n") : "";
    }
    number.oninput = kind.onchange = update;
    copy.onclick = () => copyAgentInstructions(field, notify, () => dialog.open && field.isConnected);
    dialog.showModal();
    number.focus();
  }

  async function mutate(button, operation) {
    if (busy) return;
    busy = true;
    revision++;
    button.disabled = true;
    feedback.textContent = "";
    try {
      await operation();
    } catch (error) {
      if (!signal.aborted) feedback.textContent = error.message || "操作失败，请重试。";
    } finally {
      busy = false;
      button.disabled = false;
    }
  }

  function updateAgent(agent) {
    agents = agents.map((item) => item.id === agent.id
      ? { ...item, ...(agent.activeRoom !== undefined && agent.activeRoom !== item.activeRoom ? { bridge: null, wake: null, lastReply: null } : {}), ...agent }
      : item);
    refreshStatus();
  }

  async function registerAgent(button, data, claimed = false) {
    await mutate(button, async () => {
      const agent = await resilientRequest("/api/agents", { ...data, requestId: actionId() });
      if (signal.aborted) return;
      agents = [agent, ...agents.filter((item) => item.id !== agent.id)];
      if (claimed) {
        legacy = legacy.filter((seat) => seat.room !== data.legacyRoom || seat.seat !== data.legacySeat);
        feedback.textContent = `已认领「${agent.name}」，当前所在房间：${roomLabel(agent)}。`;
      } else registration.reset();
      draw();
      const row = [...list.children].find((item) => item.dataset.agent === agent.id);
      find("[data-agent-pair]", row)?.focus();
      openPairing(agent, claimed);
    });
  }

  root.addEventListener("submit", (event) => {
    const form = event.target;
    const button = find("button[type=submit]", form);
    event.preventDefault();
    if (form === registration) {
      const name = form.elements.name.value.trim();
      if (name) void registerAgent(button, { name });
      else feedback.textContent = "请输入 AI 名称。";
      return;
    }
    const row = form.closest("[data-agent]");
    if (!row) return;
    const target = targets.find((item) => item.id === form.elements.room.value);
    if (!target) return;
    const body = { room: target.id };
    if (!form.elements.role.disabled) body.role = form.elements.role.value;
    void mutate(button, async () => {
      const agent = await request(`${agentPath(row.dataset.agent)}/room`, body);
      if (signal.aborted) return;
      updateAgent(agent);
      if (form.elements.room.value === target.id) {
        delete form.dataset.dirty;
        drawRoles(form, agent);
      }
      feedback.textContent = `${agent.name} 已派往${target.name}。${agent.online ? "已在线。" : agent.paired ? "请等本桌显示在线后再点名。长时间离线时，点「连接 Agent」检查设备。" : "请先连接 Agent。"}`;
    });
  }, { signal });

  root.addEventListener("change", (event) => {
    if (event.target.matches("[data-host], [data-host-secure], [data-persona-action]")) {
      hostNote();
      pairing?.updateInstructions?.();
      return;
    }
    if (event.target.name === "role" && event.target.form?.matches(".lobby-agent-move")) {
      event.target.form.dataset.dirty = "true";
      return;
    }
    if (event.target.name !== "room") return;
    const form = event.target.form;
    form.dataset.dirty = "true";
    const agent = agents.find((item) => item.id === form.closest("[data-agent]").dataset.agent);
    if (agent) drawRoles(form, agent);
  }, { signal });
  root.addEventListener("input", (event) => {
    if (event.target.matches("[data-master-card]")) pairing?.updateInstructions?.();
  }, { signal });
  function openAgentAvatar(agent, triggerEl) {
    if (activeAvatarDialog?.open) {
      try {
        activeAvatarDialog.close();
      } catch {
        // ignore
      }
    }
    activeAvatarDialog = openAvatarDialog({
      title: `AI 头像 · ${agent.name}`,
      subtitle: "每只 AI 拥有独立头像，带入房间或离开后重新入桌都会保留。",
      currentUrl: agent.avatar || null,
      fallbackText: agent.name,
      kind: "ai",
      triggerEl,
      onAuthInvalid,
      onUpload: (file, { requestId }) => mediaClient.uploadAgentAvatar(agent.id, file, { requestId }),
      onReset: () => mediaClient.deleteAgentAvatar(agent.id),
      onSaved: (res, { action }) => {
        if (signal.aborted) return;
        revision++;
        const nextAgent = res?.agent
          ? res.agent
          : { id: agent.id, avatar: res?.avatar ?? null, avatarId: res?.avatarId ?? null };
        updateAgent(nextAgent);
        const msg = action === "reset" ? `已恢复「${agent.name}」的默认头像。` : `已更新「${agent.name}」的头像。`;
        feedback.textContent = msg;
        notify?.(msg, "success");
      },
    });
  }

  root.addEventListener("click", (event) => {
    const button = event.target.closest("button");
    if (!button) return;
    if (button.matches("[data-agent-avatar]")) {
      const agent = agents.find((item) => item.id === button.closest("[data-agent]")?.dataset.agent);
      if (agent) openAgentAvatar(agent, button);
    } else if (button.matches("[data-agent-pair]")) {
      const agent = agents.find((item) => item.id === button.closest("[data-agent]").dataset.agent);
      if (agent) openPairing(agent);
    } else if (button.matches("[data-agent-persona]")) {
      const agent = agents.find((item) => item.id === button.closest("[data-agent]").dataset.agent);
      if (agent?.paired) openPairing(agent, false, { focusPersona: true });
    } else if (button.matches("[data-agent-wake]")) {
      const agent = agents.find((item) => item.id === button.closest("[data-agent]").dataset.agent);
      if (agent?.paired) openWakeSetup(agent);
    } else if (button.matches("[data-agent-qq]")) {
      const agent = agents.find((item) => item.id === button.closest("[data-agent]").dataset.agent);
      if (agent?.paired) openQQSetup(agent);
    } else if (button.matches("[data-agent-reset-seat]")) {
      const row = button.closest("[data-agent]");
      const id = row?.dataset.agent;
      const agent = agents.find((item) => item.id === id);
      if (!agent || !canResetSeat(agent)) return;
      if (!window.confirm("仅在换设备丢失本机 ~/.byoh-seats 记忆目录导致无法重新入桌时使用。确认重置该 AI 在当前房间的记忆代数吗？")) return;
      const targetRoom = agent.activeRoom;
      void mutate(button, async () => {
        const updated = await request(`${agentPath(id)}/reset-seat`, { room: targetRoom });
        if (signal.aborted) return;
        updateAgent(updated);
        const message = "已重置该 AI 在当前房间的记忆代数，新设备可用 --reset-memory 重新连接。";
        feedback.textContent = message;
        notify?.(message, "success");
      });
    } else if (button.matches("[data-agent-disconnect]")) {
      const id = button.closest("[data-agent]").dataset.agent;
      if (!window.confirm("断开设备会撤销当前连接和未使用的配对码。AI 仍保留所选房间。继续吗？")) return;
      void mutate(button, async () => {
        const agent = await request(`${agentPath(id)}/disconnect`, {});
        if (signal.aborted) return;
        updateAgent(agent);
        feedback.textContent = `${agent.name} 的设备已断开。`;
        find("[data-agent-pair]", button.closest("[data-agent]"))?.focus();
      });
    } else if (button.matches("[data-claim-seat]")) {
      void registerAgent(button, { legacyRoom: button.dataset.claimRoom, legacySeat: button.dataset.claimSeat }, true);
    } else if (button === newCode && pairing) {
      pairing.recheck = false;
      find("[data-persona-options]").hidden = false;
      void issuePairing(pairing);
    } else if (button.matches("[data-pair-close]")) {
      closePairing();
    }
  }, { signal });
  dialog.addEventListener("cancel", closePairing, { signal });
  document.addEventListener("visibilitychange", () => {
    if (!document.hidden) void load({ quietly: true });
  }, { signal });

  function destroy() {
    controller.abort();
    clearInterval(pollTimer);
    closePairing();
    if (activeAvatarDialog?.open) {
      try {
        activeAvatarDialog.close();
      } catch {
        // ignore
      }
    }
    activeAvatarDialog = null;
    root.replaceChildren();
  }
  feedback.textContent = "正在加载…";
  void load();
  pollTimer = setInterval(() => load({ quietly: true }), 4000);
  return destroy;
}

export const legacyAiSeatNote = "旧式 AI 席位仅用于本桌，默认需要手动接单，不支持独立 DSH 唤醒或安全存储恢复。";

export function inviteSiteInfo() {
  const { loopback } = agentAddress();
  return {
    site: location.origin,
    note: loopback
      ? "这个地址仅限同一台机器访问。团友需在同一幕间站点的大厅凭码加入。"
      : "请一起分享站点地址和邀请码。团友打开同一幕间站点，在大厅凭码加入。",
  };
}
