import { api } from "/v2/js/api.js";
import { createUiSwitcher, handleUiQueryOverride, parseRoomIdFromLocation } from "/v2/js/contract.js";
import { closeModal } from "/v2/js/dom.js";
import { guardVaultHashNavigation } from "/character-vault-ui.js";
import { el, glyph, action, field, sheet, handleForm, toast } from "./ui.js";
import { playCase } from "./case.js";
import { welcome } from "./welcome.js";

const page = document.querySelector("#main");
const bar = document.querySelector("#bar");
const accounts = "BroadcastChannel" in window ? new BroadcastChannel("loreport-account") : null;
let cleanup = null;
let navigation = 0;

function brand() {
  return el(
    "a",
    { class: "trademark", href: "#", "aria-label": "幕间首页" },
    el("img", { src: "./media/token.svg", alt: "", width: 43, height: 43 }),
    el("span", { class: "wordmark" }, "幕间", el("small", { lang: "en" }, "Loreport")),
  );
}

function signIn(settings, current, next = "") {
  const { dialog, heading, area } = sheet("登录幕间", "account-sheet");
  const form = el("form", { class: "vertical" });
  const tabs = el("div", { class: "account-options" });
  const groups = [
    ["login", "登录"],
    ["register", "注册"],
    ["reset", "重置密码"],
  ].filter(([mode]) => mode !== "register" || settings.registrationsOpen !== false);
  let locked = false;
  function display(mode) {
    if (locked) return;
    const reset = mode === "reset";
    heading.textContent = reset ? "重置密码" : mode === "register" ? "注册幕间" : "登录幕间";
    const name = el("input", {
      type: reset ? "password" : "text",
      name: "user",
      autocomplete: reset ? "off" : "username",
      required: true,
      maxlength: reset ? 256 : 48,
    });
    const password = el("input", {
      type: "password",
      name: "password",
      required: true,
      maxlength: 256,
      minlength: mode === "login" ? 1 : 8,
      autocomplete: mode === "login" ? "current-password" : "new-password",
    });
    for (const tab of tabs.children) tab.setAttribute("aria-pressed", String(tab.dataset.mode === mode));
    form.replaceChildren(
      field(reset ? "一次性重置凭证" : "账号名", name),
      field(reset ? "新密码" : "密码", password),
    );
    if (mode !== "login") form.append(el("small", null, "密码至少需要 8 个字符。"));
    handleForm(form, reset ? "保存新密码" : mode === "register" ? "创建账号" : "进入大厅", async (data) => {
      locked = true;
      try {
        const account = data.get("user").trim();
        const pass = data.get("password");
        if (reset) {
          await api.resetPassword(account, pass);
          if (current() && dialog.open) {
            locked = false;
            display("login");
            form.prepend(el("p", { role: "status" }, "已更新密码，请重新登录。"));
          }
        } else {
          await api[mode](account, pass);
          accounts?.postMessage("change");
          if (current()) {
            if (next === "agents") history.replaceState(null, "", location.pathname + "#agents");
            else if (next === "cards") history.replaceState(null, "", location.pathname + "#cards");
            else if (next) history.replaceState(null, "", location.pathname);
            if (dialog.open) dialog.close();
            await show(next);
          }
        }
      } finally {
        locked = false;
      }
    });
    if (dialog.open) name.focus();
  }
  for (const [mode, caption] of groups) {
    const tab = action(caption, () => display(mode));
    tab.dataset.mode = mode;
    tabs.append(tab);
  }
  area.append(tabs, form);
  display("login");
  dialog.showModal();
  form.querySelector("input").focus();
}

function guide() {
  const { dialog, area } = sheet("第一次跑团？", "how-to");
  const steps = [
    [
      "group",
      "和朋友同桌",
      "先选规则，为自己的战役起名。创建后，复制邀请码发给团友。手里已有邀请码就点「凭码加入」。",
    ],
    [
      "agent",
      "带上自己的 AI",
      "在「我的 AI」登记名字，把接入说明交给自己的 Agent。回到房间点「带 AI 入桌」选人和职能。AI 也可以当主持。",
    ],
    [
      "die",
      "按你们的规则跑团",
      "CoC 使用百分骰，D&D 支持优势和劣势检定。想用自己的规则，就选自定义。战役里的掷骰由服务端结算。",
    ],
    [
      "mask",
      "先试一小段",
      "首页的「单人试玩」是独立短篇。点击物件，掷出二十面骰，加上技能值，达到难度即成功。试玩不会写入你的战役。",
    ],
  ];
  for (const [mark, title, copy] of steps)
    area.append(
      el(
        "div",
        { class: "guide-step" },
        glyph(mark, 25),
        el("div", null, el("strong", null, title), el("p", null, copy)),
      ),
    );
  area.append(
    el(
      "a",
      { class: "text-link", href: "/agent/setup.md", target: "_blank", rel: "noopener" },
      "阅读 AI 接入指南",
      glyph("go", 16),
    ),
  );
  dialog.showModal();
}

async function logOut() {
  try {
    await api.logout();
  } catch (error) {
    if (error.status !== 401) {
      toast(error.message, "error");
      return;
    }
  }
  accounts?.postMessage("change");
  history.replaceState(null, "", location.pathname);
  await show();
}

function profile(user) {
  const { dialog, area } = sheet("我的账号");
  area.append(el("p", { class: "profile-name" }, user.name));
  if (user.isAdmin) area.append(el("a", { class: "text-link", href: "/admin" }, "站点管理", glyph("go")));
  area.append(action("退出登录", logOut, "outline", "enter"));
  dialog.showModal();
}

function visitRoom(id) {
  location.hash = "room/" + encodeURIComponent(id);
}

function leaveRoom() {
  history.replaceState(null, "", location.pathname);
  return show();
}

function handleAuthExpired(err) {
  // Preserve current hash (#room/<id>, #agents, or #cards) so re-login returns directly!
  const msg = err?.message || "登录状态已失效，请重新登录。";
  return show().then(() => toast(msg, "error"));
}

async function show(intent = "") {
  const run = ++navigation;
  const current = () => run === navigation;
  cleanup?.();
  cleanup = null;
  closeModal();
  document.querySelector("#toast-layer").replaceChildren();
  page.replaceChildren(el("p", { class: "waiting", role: "status" }, "正在打开幕间…"));
  bar.replaceChildren();
  window.scrollTo(0, 0);
  try {
    const session = await api.getMe();
    if (!current()) return;
    const { user, settings = {}, rooms } = session;
    const roomId = parseRoomIdFromLocation();
    const url = new URL(location.href);
    if (url.searchParams.has("room")) {
      url.searchParams.delete("room");
      if (roomId) url.hash = "room/" + encodeURIComponent(roomId);
      history.replaceState(null, "", url);
    }
    const versions = createUiSwitcher("v3", { roomId });
    const start = brand();
    const help = action(el("span", null, "玩法说明"), guide, "quiet help-key", "book");
    help.setAttribute("aria-label", "玩法说明");
    const nav = el("div", { class: "nav-tools" }, versions, help);
    bar.append(start, nav);
    const mode = user ? (roomId ? "table" : "club") : "guest";
    document.body.dataset.view = mode;
    document.title = "幕间 · Loreport 在线跑团";
    if (!user) {
      const showLogin = (next) => signIn(settings || {}, current, next);
      const play = action("登录", () => showLogin(), "solid login");
      if (settings.registrationsOpen !== false) play.append(el("span", null, " / 注册"));
      const ai = action(el("span", null, "我的 AI"), () => showLogin("agents"), "quiet ai-key", "agent");
      ai.setAttribute("aria-label", "我的 AI");
      nav.insertBefore(ai, help);
      nav.append(play);
      bar.insertBefore(el("span", { class: "subtitle" }, "多人在线跑团"), nav);
      if (location.hash === "#try") {
        cleanup = playCase(page, () => showLogin());
      } else {
        cleanup = welcome(page, showLogin);
        if (roomId || location.hash === "#agents" || location.hash === "#cards" || location.hash.startsWith("#cards/")) {
          showLogin();
        }
      }
    } else {
      const account = action(Array.from(user.name)[0], () => profile(user), "avatar");
      account.setAttribute("aria-label", "我的账号");
      account.title = user.name;
      nav.append(account);
      if (roomId) {
        const { mountTable } = await import("./table.js");
        if (current()) cleanup = mountTable({ page, bar, nav, roomId, user, current, leaveRoom, onAuthInvalid: handleAuthExpired, rooms });
      } else {
        const { mountClub } = await import("./club.js");
        if (current())
          cleanup = mountClub({
            page,
            bar,
            nav,
            rooms,
            user,
            current,
            visitRoom,
            onAuthInvalid: handleAuthExpired,
            agents: location.hash === "#agents",
            cards: location.hash === "#cards" || location.hash.startsWith("#cards/"),
            intent,
          });
      }
    }
  } catch (error) {
    if (!current()) return;
    document.body.dataset.view = "error";
    page.replaceChildren(
      el(
        "section",
        { class: "waiting" },
        el("p", { role: "alert" }, error.message),
        action("重新加载", () => show(), "solid"),
        action("返回首页", leaveRoom, "outline"),
      ),
    );
  }
}

if (!handleUiQueryOverride("v3")) {
  document.querySelector(".skip").onclick = (e) => {
    e.preventDefault();
    page.focus();
  };
  window.addEventListener("hashchange", (event) => {
    if (guardVaultHashNavigation(event)) void show();
  });
  window.addEventListener("pagehide", () => {
    navigation++;
    cleanup?.();
    cleanup = null;
    closeModal();
    page.replaceChildren();
    bar.replaceChildren();
  });
  window.addEventListener("pageshow", (e) => {
    if (e.persisted) show();
  });
  accounts?.addEventListener("message", (e) => {
    if (e.data === "change") show();
  });
  show();
}
