/**
 * Loreport V2 — Application Entry & Hash/Session Router
 */

import { api } from "./api.js";
import { guardVaultHashNavigation } from "/character-vault-ui.js";
import { closeAllMediaDialogs } from "/media-ui.js";
import { mountAuthView } from "./auth.js";
import {
  applyTheme,
  getStoredTheme,
  handleV2QueryOverride,
  parseRoomIdFromLocation,
  setRoomHash,
} from "./contract.js";
import { clear, closeModal, el, toast } from "./dom.js";
import { mountLobbyView } from "./lobby.js";
import { mountRoomView } from "./room.js";

const appRoot = document.getElementById("app");
const accountChannel = "BroadcastChannel" in window ? new BroadcastChannel("loreport-account") : null;
let routeGen = 0;

let state = {
  user: null,
  rooms: [],
  settings: { siteName: "幕间 BYOH", registrationsOpen: true },
  activeRoomId: null,
  activeView: null,
};

function getLobbyTabFromHash() {
  const hash = String(window.location.hash || "").toLowerCase();
  if (hash === "#agents") return "agents";
  if (hash === "#cards") return "cards";
  return "campaigns";
}

function unmountCurrentView() {
  closeModal();
  closeAllMediaDialogs();
  if (state.activeView && typeof state.activeView.destroy === "function") {
    state.activeView.destroy();
  }
  state.activeView = null;
}

async function refreshMe() {
  const gen = routeGen;
  const data = await api.getMe();
  if (gen !== routeGen) return state;
  state.user = data.user || null;
  state.rooms = Array.isArray(data.rooms) ? data.rooms : [];
  state.settings = data.settings || state.settings;
  if (state.settings.siteName) {
    document.title = `${state.settings.siteName} · 跑团工坊`;
  }
  return state;
}

function enterLobby(initialTab = null) {
  unmountCurrentView();
  state.activeRoomId = null;
  const rawTab = initialTab || getLobbyTabFromHash();
  const tab = rawTab === "agents" || rawTab === "cards" ? rawTab : "campaigns";
  if (tab === "agents" || tab === "cards") {
    const targetHash = `#${tab}`;
    if (window.location.hash !== targetHash) {
      history.replaceState(null, "", `${window.location.pathname}${window.location.search}${targetHash}`);
    }
  } else {
    setRoomHash(null);
  }
  state.activeView = mountLobbyView(appRoot, {
    user: state.user,
    rooms: state.rooms,
    settings: state.settings,
    initialTab: tab,
    onEnterRoom: (rid) => enterRoom(rid),
    onRefreshMe: async () => {
      await refreshMe();
      if (!state.user) {
        enterAuth();
        return;
      }
      if (state.activeView && typeof state.activeView.updateRooms === "function") {
        state.activeView.updateRooms(state.rooms);
      }
    },
    onAuthInvalid: async () => {
      state.user = null;
      state.rooms = [];
      await refreshMe().catch(() => {});
      enterAuth();
    },
    onLoggedOut: async () => {
      state.user = null;
      state.rooms = [];
      accountChannel?.postMessage("change");
      await refreshMe().catch(() => {});
      enterAuth();
    },
  });
}

function enterRoom(rid) {
  if (!rid) {
    enterLobby();
    return;
  }
  unmountCurrentView();
  state.activeRoomId = rid;
  setRoomHash(rid);
  state.activeView = mountRoomView(appRoot, {
    roomId: rid,
    user: state.user,
    rooms: state.rooms,
    onLeave: async () => {
      try {
        await refreshMe();
      } catch {
        // Keep current user if transient network blip
      }
      if (!state.user) {
        enterAuth();
      } else {
        enterLobby("campaigns");
      }
    },
    onAuthInvalid: async () => {
      state.user = null;
      state.rooms = [];
      await refreshMe().catch(() => {});
      enterAuth();
    },
  });
}

function enterAuth() {
  unmountCurrentView();
  state.activeRoomId = null;
  state.activeView = mountAuthView(appRoot, {
    settings: state.settings,
    onAuthenticated: async () => {
      accountChannel?.postMessage("change");
      await refreshMe();
      if (!state.user) {
        enterAuth();
        return;
      }
      const deepRid = parseRoomIdFromLocation();
      if (deepRid) {
        enterRoom(deepRid);
      } else {
        enterLobby(getLobbyTabFromHash());
      }
    },
  });
}

function renderBootError(err) {
  unmountCurrentView();
  state.activeRoomId = null;
  clear(appRoot);
  const retryBtn = el("button", {
    type: "button",
    class: "btn-primary",
    onClick: () => {
      retryBtn.disabled = true;
      void bootLoad();
    },
  }, "重新连接");
  appRoot.append(
    el(
      "div",
      { class: "boot-screen" },
      el("div", { class: "boot-emblem", "aria-hidden": "true" }, "✦"),
      el("div", { class: "boot-title" }, state.settings.siteName || "幕间 · BYOH"),
      el("div", { class: "boot-sub", role: "alert" }, err?.message || "暂时无法连接到服务端，请稍后重试。"),
      el("div", { style: { marginTop: "12px", display: "flex", gap: "8px" } }, retryBtn)
    )
  );
}

async function routeFromLocation() {
  if (!state.user) {
    enterAuth();
    return;
  }
  const targetRid = parseRoomIdFromLocation();
  const lobbyTab = getLobbyTabFromHash();
  if (targetRid) {
    if (state.activeRoomId !== targetRid) {
      enterRoom(targetRid);
    }
  } else if (state.activeRoomId !== null || !state.activeView || typeof state.activeView.setTab !== "function") {
    await refreshMe().catch(() => {});
    if (state.user) enterLobby(lobbyTab);
    else enterAuth();
  } else {
    state.activeView.setTab(lobbyTab);
  }
}

async function bootLoad() {
  const gen = ++routeGen;
  try {
    await refreshMe();
  } catch (err) {
    if (gen !== routeGen) return;
    toast(err.message || "无法连接到服务端", "error");
    renderBootError(err);
    return;
  }
  if (gen !== routeGen) return;
  await routeFromLocation();
}

async function syncAccountFromOtherTab() {
  const gen = ++routeGen;
  unmountCurrentView();
  state.user = null;
  state.rooms = [];
  state.activeRoomId = null;
  clear(appRoot);
  try {
    await refreshMe();
  } catch (err) {
    if (gen === routeGen) renderBootError(err);
    return;
  }
  if (gen !== routeGen) return;
  if (!state.user) {
    enterAuth();
    return;
  }
  await routeFromLocation();
}

async function boot() {
  // Handle ?ui=classic or ?ui=v2 query overrides per backend contract
  if (handleV2QueryOverride()) return;

  applyTheme(getStoredTheme());

  window.addEventListener("hashchange", (event) => {
    if (guardVaultHashNavigation(event)) void routeFromLocation();
  });
  window.addEventListener("pagehide", () => {
    routeGen++;
    unmountCurrentView();
    state.user = null;
    state.rooms = [];
    state.activeRoomId = null;
    clear(appRoot);
  });
  window.addEventListener("pageshow", (event) => {
    if (event.persisted) void bootLoad();
  });

  accountChannel?.addEventListener("message", (event) => {
    if (event.data === "change") {
      void syncAccountFromOtherTab();
    }
  });

  await bootLoad();
}

boot();
