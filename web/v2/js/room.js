/**
 * Loreport V2 — Room Studio Orchestrator (3-Column Adaptive Workspace)
 */

import { RoomPoller, api } from "./api.js";
import {
  ROLE_LABELS,
  applyTheme,
  createUiSwitcher,
  getRulesetMeta,
  getSeatStatusMeta,
  getStoredTheme,
  getTabsForRuleset,
  hasPerm,
  isRoomWritable,
  normalizeRuleset,
} from "./contract.js";
import { createCombatPanel } from "./combat-panel.js";
import { createDicePanel } from "./dice-panel.js";
import { agentConnectionLabel, inviteSiteInfo, mentionNotice } from "/agents.js";
import { createMediaClient } from "/media-shared.js";
import {
  closeAllMediaDialogs,
  createAvatarNode,
  createBackdropController,
  openAvatarDialog,
  openBackdropDialog,
  updateAvatarNode,
} from "/media-ui.js";
import { clear, copyText, el, openModal, toast, uid } from "./dom.js";
import { createIdleChatDock } from "./idle-chat.js";
import { createScenesPanel } from "./scenes-panel.js";
import { createSheetPanel } from "./sheet-panel.js";
import { createStudioPanel } from "./studio-panel.js";
import { createStageTimeline } from "./timeline.js";

function loadLocalAudioPref() {
  let muted = false;
  let volume = 1;
  try {
    muted = window.localStorage.getItem("loreport.bgm.muted") === "1";
    const raw = Number(window.localStorage.getItem("loreport.bgm.volume"));
    if (Number.isFinite(raw) && raw >= 0 && raw <= 1) volume = raw;
  } catch {
    // ignore storage errors
  }
  return { muted, volume };
}

export function mountRoomView(root, { roomId, user, rooms = [], onLeave, onAuthInvalid }) {
  clear(root);

  let currentView = null;
  let activeRightTab = "dice";
  let theme = getStoredTheme();
  let mobileDrawer = null; // null | "left" | "right"
  let lastLeftDigest = "";
  let lastRightTabsKey = "";
  let lastAudioTrack = "";
  let lastEffectId = null;
  let activeBackdropDialog = null;
  const media = createMediaClient({ onAuthInvalid });

  // Unread tracking per channel
  let unreadSeeded = false;
  const lastReadEventByChannel = new Map();
  const lastReadCtrlByChannel = new Map();

  // Audio elements for room BGM & SFX with local player volume/mute
  const bgmAudio = new Audio();
  bgmAudio.loop = true;
  const sfxAudio = new Audio();
  const localAudio = loadLocalAudioPref();
  const audioListeners = new Set();

  function persistLocalAudio() {
    try {
      window.localStorage.setItem("loreport.bgm.muted", localAudio.muted ? "1" : "0");
      window.localStorage.setItem("loreport.bgm.volume", String(localAudio.volume));
    } catch {
      // ignore
    }
  }

  function applyAudioVolumes() {
    const broadcastVol = Math.max(0, Math.min(1, Number(currentView?.audio?.volume ?? 0.5)));
    bgmAudio.muted = localAudio.muted;
    sfxAudio.muted = localAudio.muted;
    bgmAudio.volume = localAudio.muted ? 0 : Math.max(0, Math.min(1, broadcastVol * localAudio.volume));
    sfxAudio.volume = localAudio.muted ? 0 : Math.max(0, Math.min(1, localAudio.volume));
    muteBtn.textContent = localAudio.muted ? "🔇" : "🔊";
    muteBtn.title = localAudio.muted ? "取消静音房间音频" : "静音房间音频";
  }

  const audioControl = {
    getState: () => ({ muted: localAudio.muted, volume: localAudio.volume }),
    setMuted(next) {
      localAudio.muted = Boolean(next);
      persistLocalAudio();
      applyAudioVolumes();
      for (const fn of audioListeners) fn();
    },
    setVolume(next) {
      const v = Math.max(0, Math.min(1, Number(next)));
      if (Number.isFinite(v)) localAudio.volume = v;
      persistLocalAudio();
      applyAudioVolumes();
      for (const fn of audioListeners) fn();
    },
    onChange(fn) {
      audioListeners.add(fn);
      return () => audioListeners.delete(fn);
    },
  };

  const shell = el("div", { class: "room-shell", "data-testid": "room-shell" });

  // Action helper: sends action + pokes poller + handles 401 session expiry cleanly
  let poller = null;
  let destroyed = false;
  async function act(op, data = {}, actionId = uid("act")) {
    const isLeave = op === "room.leave";
    if (isLeave && poller) poller.stop();
    try {
      const res = await api.sendRoomAction(roomId, op, data, actionId);
      if (!isLeave && poller && !destroyed) {
        poller.poke();
      }
      return res;
    } catch (err) {
      if (isLeave && err && (err.status === 403 || err.status === 404)) {
        try {
          await api.getRoomSnapshot(roomId);
          if (poller && !destroyed) poller.start();
        } catch (probeErr) {
          if (probeErr && (probeErr.status === 403 || probeErr.status === 404)) {
            return { left: true };
          }
          if (probeErr && probeErr.status === 401 && typeof onAuthInvalid === "function") {
            toast(probeErr.message || "登录已过期，请重新登录", "error");
            onAuthInvalid();
            throw probeErr;
          }
          if (poller && !destroyed) poller.start();
        }
      } else if (isLeave && poller && !destroyed && !(err && err.status === 401)) {
        poller.start();
      }
      if (err && err.status === 401 && typeof onAuthInvalid === "function") {
        toast(err.message || "登录已过期，请重新登录", "error");
        onAuthInvalid();
      }
      throw err;
    }
  }

  // ---- Top Room Bar ----
  const roomNameHeading = el("span", { class: "room-name-heading", "data-testid": "room-title" }, "正在载入房间…");
  const rulesetBadge = el("span", { class: "badge", "data-testid": "room-ruleset-badge" }, "");
  const statusBadge = el("span", { class: "badge", hidden: true }, "");
  const connBadge = el("span", { class: "badge badge-danger", hidden: true }, "重连中…");

  function openInviteModal() {
    if (!currentView?.invite || currentView.siteArchived || currentView.kind === "lounge") return;
    let currentCode = currentView.invite;
    const { site, note } = inviteSiteInfo();
    const hintEl = el("div", { class: "field-hint", role: "status" });
    const codeEl = el(
      "code",
      {
        class: "copy-box",
        style: { display: "block", textAlign: "center", fontSize: "16px", userSelect: "all" },
      },
      currentCode
    );

    openModal({
      title: "邀请团友",
      buildBody: (body) => {
        body.append(el("p", { class: "field-hint" }, "站点地址 ",
          el("span", { style: { overflowWrap: "anywhere" } }, site), el("br"), note,
        ), codeEl, hintEl);
      },
      buildFooter: (footer, close) => {
        const rotateBtn = el("button", {
          type: "button",
          class: "btn-danger",
          style: { marginRight: "auto" },
          onClick: async () => {
            if (rotateBtn.disabled) return;
            if (!window.confirm("重置后旧邀请码立即失效，继续吗？")) return;
            rotateBtn.disabled = true;
            try {
              const res = await act("invite.rotate", {});
              if (res?.invite) {
                currentCode = res.invite;
                codeEl.textContent = currentCode;
                if (currentView) currentView.invite = currentCode;
                inviteBtn.textContent = `邀请码: ${currentCode}`;
              }
              hintEl.textContent = "邀请码已重置，旧邀请码已立即失效。";
              toast("邀请码已重置", "ok");
            } catch (err) {
              toast(err.message || "重置邀请码失败", "error");
            } finally {
              if (rotateBtn.isConnected) rotateBtn.disabled = false;
            }
          },
        }, "重置邀请码");
        const copyBtn = el("button", {
          type: "button",
          class: "btn-primary",
          onClick: async () => {
            const ok = await copyText(currentCode);
            toast(ok ? `已复制邀请码：${currentCode}` : `邀请码：${currentCode}`, ok ? "ok" : "info");
          },
        }, "复制邀请码");
        footer.append(
          rotateBtn,
          el("button", { type: "button", class: "btn-ghost", onClick: close }, "关闭"),
          copyBtn
        );
      },
    });
  }

  const inviteBtn = el("button", {
    type: "button",
    class: "btn-ghost btn-sm font-mono",
    hidden: true,
    "data-testid": "copy-invite-btn",
    onClick: openInviteModal,
  }, "");

  const muteBtn = el("button", {
    type: "button",
    class: "btn-ghost btn-sm",
    hidden: true,
    title: localAudio.muted ? "取消静音房间音频" : "静音房间音频",
    onClick: () => audioControl.setMuted(!localAudio.muted),
  }, localAudio.muted ? "🔇" : "🔊");

  const themeBtn = el("button", {
    type: "button",
    class: "btn-ghost btn-sm",
    "data-testid": "theme-toggle",
    onClick: () => {
      theme = applyTheme(theme === "dark" ? "light" : "dark");
      themeBtn.textContent = theme === "dark" ? "☀" : "☾";
    },
  }, theme === "dark" ? "☀" : "☾");

  const uiSwitcher = createUiSwitcher("v2", { roomId });

  const mobileLeftBadge = el("span", { class: "tab-badge", "aria-hidden": "true", hidden: true }, "0");
  const mobileRightBadge = el("span", { class: "tab-badge", "aria-hidden": "true", hidden: true }, "0");

  function setMobileDrawer(next) {
    mobileDrawer = mobileDrawer === next ? null : next;
    workspace.classList.toggle("open-left", mobileDrawer === "left");
    workspace.classList.toggle("open-right", mobileDrawer === "right");
  }

  function refreshRoomSnapshot() {
    if (poller && !destroyed) {
      poller.needFullSnapshot = true;
      poller.poke();
    }
  }

  function openRoomBackdrop(triggerEl = backdropBtn) {
    if (!currentView || currentView.siteArchived) return;
    activeBackdropDialog = openBackdropDialog({
      roomName: currentView.name || "当前战役",
      desktopBackground: currentView.desktopBackground,
      variant: "v2",
      triggerEl,
      onAuthInvalid,
      onUpload: (file, opts) => media.uploadRoomBackground(roomId, file, opts),
      onReset: (opts) => media.resetRoomBackground(roomId, opts),
      onChanged: (nextBg) => {
        if (currentView) {
          currentView = { ...currentView, desktopBackground: nextBg };
          studioPanel.update(currentView);
        }
        backdropCtrl.apply(nextBg);
        refreshRoomSnapshot();
      },
    });
  }

  function openSelfAvatarDialog(triggerEl = null) {
    if (!currentView || currentView.siteArchived) return;
    openAvatarDialog({
      title: "我的头像",
      subtitle: "更改后立即应用于你在本团的新消息与大厅个人资料（历史消息快照保持不变）。",
      currentUrl: currentView.me?.avatar ?? user?.avatar ?? null,
      fallbackText: currentView.me?.name || user?.name || "?",
      kind: "human",
      variant: "v2",
      triggerEl,
      onAuthInvalid,
      onUpload: (file, { requestId }) => media.uploadMyAvatar(file, { requestId }),
      onReset: () => media.deleteMyAvatar(),
      onSaved: (res, { action }) => {
        const nextAvatar = res?.user ? (res.user.avatar ?? null) : (res?.avatar ?? null);
        if (user) user.avatar = nextAvatar;
        if (currentView) {
          const nextMe = currentView.me ? { ...currentView.me, avatar: nextAvatar } : currentView.me;
          const nextSeats = (currentView.seats || []).map((seat) =>
            seat.id === currentView.me?.id ? { ...seat, avatar: nextAvatar } : seat
          );
          currentView = { ...currentView, me: nextMe, seats: nextSeats };
          renderLeftRail(currentView, true);
          stage.update(currentView);
          studioPanel.update(currentView);
        }
        toast(action === "reset" ? "已恢复默认头像" : "已更新我的头像", "ok");
        refreshRoomSnapshot();
      },
    });
  }

  function openAiSeatAvatarDialog(seat, triggerEl = null) {
    if (!seat || seat.kind !== "ai" || seat.admin !== user?.id || !currentView || currentView.siteArchived) {
      return;
    }
    const isLobbyAgent = Boolean(seat.agentId);
    openAvatarDialog({
      title: `AI 头像 · ${seat.name}`,
      subtitle: isLobbyAgent
        ? "更改后将在大厅「我的 AI」及该 AI 入桌后的新消息中生效（历史消息快照保持不变）。"
        : "为本桌旧式 AI 席位设置独立头像。",
      currentUrl: seat.avatar || null,
      fallbackText: seat.name,
      kind: "ai",
      variant: "v2",
      triggerEl,
      onAuthInvalid,
      onUpload: (file, { requestId }) =>
        isLobbyAgent
          ? media.uploadAgentAvatar(seat.agentId, file, { requestId })
          : media.uploadSeatAvatar(roomId, seat.id, file, { requestId }),
      onReset: () =>
        isLobbyAgent
          ? media.deleteAgentAvatar(seat.agentId)
          : media.deleteSeatAvatar(roomId, seat.id),
      onSaved: (res, { action }) => {
        const nextAvatar = res?.agent && typeof res.agent === "object"
          ? (res.agent.avatar ?? null)
          : (res?.seat && typeof res.seat === "object" ? (res.seat.avatar ?? null) : (res?.avatar ?? null));
        if (currentView) {
          const nextSeats = (currentView.seats || []).map((item) =>
            item.id === seat.id || (isLobbyAgent && item.agentId === seat.agentId)
              ? { ...item, avatar: nextAvatar }
              : item
          );
          currentView = { ...currentView, seats: nextSeats };
          renderLeftRail(currentView, true);
          studioPanel.update(currentView);
        }
        toast(action === "reset" ? "已恢复 AI 默认头像" : "已更新 AI 头像", "ok");
        refreshRoomSnapshot();
      },
    });
  }

  const backdropBtn = el("button", {
    type: "button",
    class: "btn-ghost btn-sm",
    title: "自定义本团桌面背景（不影响其他战役和战术地图）",
    "data-testid": "room-backdrop-btn",
    hidden: true,
    onClick: () => openRoomBackdrop(backdropBtn),
  }, "🖼 背景");

  const topbar = el(
    "header",
    { class: "topbar" },
    el(
      "div",
      { class: "topbar-left" },
      el("button", {
        type: "button",
        class: "btn-ghost btn-sm",
        "data-testid": "room-back-lobby",
        onClick: () => onLeave(),
      }, "← 大厅"),
      el("div", { class: "room-topbar-title" }, roomNameHeading, rulesetBadge, statusBadge, connBadge)
    ),
    el(
      "div",
      { class: "topbar-right" },
      inviteBtn,
      backdropBtn,
      muteBtn,
      el("button", {
        type: "button",
        class: "btn-sm mobile-drawer-btn",
        onClick: () => setMobileDrawer("left"),
      }, "频道/闲聊", mobileLeftBadge),
      el("button", {
        type: "button",
        class: "btn-sm mobile-drawer-btn",
        onClick: () => setMobileDrawer("right"),
      }, "工具栏", mobileRightBadge),
      themeBtn,
      uiSwitcher
    )
  );

  // ---- Center Stage Timeline ----
  const stage = createStageTimeline({
    roomId,
    act,
    variant: "v2",
    onAuthInvalid,
    onRefreshView: refreshRoomSnapshot,
    onOpenQuickDice: () => {
      selectRightTab("dice");
      if (window.innerWidth <= 980) setMobileDrawer("right");
    },
    onChannelChange: (ch) => {
      if (currentView) {
        markChannelRead(currentView, ch);
        renderLeftRail(currentView, true);
      }
    },
  });

  // ---- Bring Lobby AI into Room Modal (V2) ----
  function openBringAgentModal() {
    if (!currentView || !isRoomWritable(currentView) || currentView.me?.role === "observer") return;
    const view = currentView;
    const isOwner = view.owner === user?.id;
    const canHostRole = isOwner || view.me?.role === "kp";
    const roomNameById = new Map((rooms || []).map((r) => [r.id, r.name]));
    const resolveRoomName = (rid) => {
      if (!rid) return "暂未入桌";
      if (rid === "0".repeat(24)) return "团友闲聊";
      return roomNameById.get(rid) || "其他战役";
    };

    const listHost = el("div", { style: { display: "flex", flexDirection: "column", gap: "8px" } });

    async function loadAgents(close) {
      clear(listHost);
      listHost.append(el("div", { class: "field-hint" }, "正在读取大厅已登记的 AI…"));
      try {
        const result = await api.listAgents();
        clear(listHost);
        const list = result?.agents || [];
        if (!list.length) {
          listHost.append(
            el("div", { class: "empty-state" }, "还没有登记大厅 AI。请点击下方「管理我的 AI」登记并配对。")
          );
          return;
        }
        for (const agent of list) {
          const here = agent.activeRoom === view.id;
          const roleOpts = canHostRole ? ["pl", "kp", "assistant", "observer"] : ["pl", "observer"];
          const roleSel = el(
            "select",
            { style: { width: "auto", minWidth: "100px", padding: "4px 8px", fontSize: "12px" } },
            roleOpts.map((r) => el("option", { value: r }, ROLE_LABELS[r]))
          );
          const bringBtn = el("button", {
            type: "button",
            class: "btn-xs btn-primary",
            onClick: async () => {
              if (bringBtn.disabled) return;
              bringBtn.disabled = true;
              try {
                const moved = await api.moveAgentRoom(agent.id, view.id, roleSel.value);
                const message = moved.online ? "可以点名" : moved.paired
                  ? "等待连接本桌，在线后再点名"
                  : "请先连接 Agent";
                toast(`${moved.name || agent.name} 已派入本桌，${message}`, moved.online ? "ok" : "info");
                if (poller) poller.poke();
                close();
              } catch (err) {
                toast(err.message || "派入失败", "error");
                bringBtn.disabled = false;
              }
            },
          }, "派入本桌");

          const avatarNode = createAvatarNode({
            url: agent.avatar || null,
            name: agent.name,
            fallbackText: agent.name,
            kind: "ai",
            size: "sm",
          });
          const avatarBtn = el("button", {
            type: "button",
            class: "btn-xs btn-soft",
            "data-testid": `bring-agent-avatar-btn-${agent.id}`,
            title: `修改或重置 ${agent.name} 的头像`,
            onClick: (event) => {
              openAvatarDialog({
                title: `AI 头像 · ${agent.name}`,
                subtitle: "更改后将在大厅「我的 AI」与该 AI 入桌后的新消息中生效（历史消息快照保持不变）。",
                currentUrl: agent.avatar || null,
                fallbackText: agent.name,
                kind: "ai",
                variant: "v2",
                triggerEl: event.currentTarget,
                onAuthInvalid,
                onUpload: (file, { requestId }) => media.uploadAgentAvatar(agent.id, file, { requestId }),
                onReset: () => media.deleteAgentAvatar(agent.id),
                onSaved: (res, { action }) => {
                  const nextAvatar = res?.agent ? (res.agent.avatar ?? null) : (res?.avatar ?? null);
                  agent.avatar = nextAvatar;
                  updateAvatarNode(avatarNode, {
                    url: nextAvatar,
                    name: agent.name,
                    fallbackText: agent.name,
                    kind: "ai",
                  });
                  avatarBtn.textContent = nextAvatar ? "更换头像" : "设置头像";
                  toast(action === "reset" ? "已恢复 AI 默认头像" : "已更新 AI 头像", "ok");
                  refreshRoomSnapshot();
                },
              });
            },
          }, agent.avatar ? "更换头像" : "设置头像");

          listHost.append(
            el(
              "div",
              { class: "archive-item" },
              el(
                "div",
                { class: "tool-card-head" },
                el(
                  "div",
                  { style: { display: "flex", alignItems: "center", gap: "9px", minWidth: "0" } },
                  avatarNode,
                  el(
                    "div",
                    { style: { minWidth: "0" } },
                    el("strong", { style: { fontSize: "13px" } }, agent.name),
                    el("div", { class: "field-hint" }, `${agentConnectionLabel(agent)} · ${here ? "已在本桌" : resolveRoomName(agent.activeRoom)}`)
                  )
                ),
                el(
                  "div",
                  { style: { display: "flex", gap: "6px", alignItems: "center", flexWrap: "wrap" } },
                  avatarBtn,
                  here
                    ? el("span", { class: "badge badge-ok" }, "已在本桌")
                    : roleSel,
                  here ? null : bringBtn
                )
              )
            )
          );
        }
      } catch (err) {
        clear(listHost);
        listHost.append(el("div", { class: "banner-alert error" }, err.message || "读取我的 AI 失败"));
      }
    }

    openModal({
      title: `带 AI 入桌 · ${view.name}`,
      buildBody: (body, close) => {
        body.append(listHost);
        void loadAgents(close);
      },
      buildFooter: (footer, close) => {
        footer.append(
          el("a", { href: "/v2/#agents", target: "_blank", rel: "noopener", class: "btn btn-sm btn-ghost" }, "管理我的 AI ↗"),
          el("button", { type: "button", class: "btn-sm", onClick: () => void loadAgents(close) }, "刷新列表"),
          el("button", { type: "button", class: "btn-ghost btn-sm", onClick: close }, "关闭")
        );
      },
    });
  }

  // ---- Left Rail (Channels + Seats + Multi-Agent-Safe Idle Chat) ----
  const leftTopPane = el("div", { class: "left-top-pane" });
  const idleChat = createIdleChatDock({
    act,
    onOpenFullOoc: () => {
      stage.setChannel("ooc");
      if (mobileDrawer === "left") setMobileDrawer(null);
      if (currentView) renderLeftRail(currentView, true);
    },
  });
  const colLeft = el("aside", { class: "room-col-left", "aria-label": "频道、席位与左侧闲聊" }, leftTopPane, idleChat.el);

  // ---- Center Column (isolated per-campaign desktop background host) ----
  const colCenter = el("main", { class: "room-col-center" }, stage.el);
  const backdropCtrl = createBackdropController(colCenter, {
    onLoadError: (msg) => toast(msg, "warn"),
  });

  // ---- Right Tool Atelier (Ruleset-Filtered) ----
  const dicePanel = createDicePanel({ act });
  const sheetPanel = createSheetPanel({
    act,
    roomId,
    variant: "v2",
    onAuthInvalid,
    onRefreshView: refreshRoomSnapshot,
    actionId: () => uid("vault-import"),
    onQuickRollAttribute: (cardId, attrKey) => {
      dicePanel.prefillAttributeRoll(cardId, attrKey);
      selectRightTab("dice");
    },
  });
  const combatPanel = createCombatPanel({ act });
  const scenesPanel = createScenesPanel({ roomId, act });
  const studioPanel = createStudioPanel({
    roomId,
    user,
    act,
    variant: "v2",
    onAuthInvalid,
    onOpenBackdrop: (btn) => openRoomBackdrop(btn),
    onRefreshView: refreshRoomSnapshot,
    onBringAgent: openBringAgentModal,
    manageAgentHref: "/v2/#agents",
    getActiveChannel: () => stage.getChannel(),
    audioControl,
    onLeaveRoom: () => {
      if (poller) poller.stop();
      return onLeave();
    },
  });

  const rightPanelsById = {
    dice: dicePanel,
    sheet: sheetPanel,
    combat: combatPanel,
    scenes: scenesPanel,
    studio: studioPanel,
  };

  const rightRulesetStrip = el("div", { class: "right-ruleset-strip" });
  const rightTabsBar = el("div", { class: "right-tabs", role: "tablist", "data-testid": "right-panel-tabs" });
  const rightPanelBody = el("div", { class: "right-panel-body", "data-testid": "right-panel-body" });

  const colRight = el(
    "aside",
    { class: "room-col-right", "aria-label": "规则专属跑团工具栏", "data-testid": "right-tool-panel" },
    el("div", { class: "right-panel-header" }, rightRulesetStrip, rightTabsBar),
    rightPanelBody
  );

  const drawerBackdrop = el("div", {
    class: "drawer-backdrop",
    onClick: () => setMobileDrawer(null),
  });

  const workspace = el("div", { class: "room-workspace" }, colLeft, colCenter, colRight, drawerBackdrop);
  shell.append(topbar, workspace);
  root.appendChild(shell);

  // ---- Unread helpers ----
  function getEventsForChannel(view, ch) {
    const events = view?.events || [];
    if (ch === "ic") return events.filter((ev) => ev.channel === "ic" || ev.channel === "system" || !ev.channel);
    return events.filter((ev) => ev.channel === ch);
  }

  function getControlsForTerminal(view, ch) {
    const sid = ch.slice("terminal/".length);
    return (view?.controls || []).filter((c) => c.seat === sid || c.channel === ch);
  }

  function markChannelRead(view, ch) {
    if (!view || !ch) return;
    if (ch.startsWith("terminal/")) {
      const items = getControlsForTerminal(view, ch);
      const seenSet = lastReadCtrlByChannel.get(ch) || new Set();
      for (const c of items) {
        if (c.id) seenSet.add(String(c.id));
      }
      lastReadCtrlByChannel.set(ch, seenSet);
    } else {
      const items = getEventsForChannel(view, ch);
      let maxId = lastReadEventByChannel.get(ch) || 0;
      for (const ev of items) {
        if (typeof ev.id === "number" && ev.id > maxId) maxId = ev.id;
      }
      lastReadEventByChannel.set(ch, maxId);
    }
  }

  function syncUnreadTracking(view) {
    const activeCh = stage.getChannel();
    const allChannels = ["ic", "ooc", ...(view.threads || []).map((t) => `dm/${t.id}`)];
    const myAdminAis = (view.seats || []).filter((s) => s.kind === "ai" && s.admin === user?.id);
    for (const ai of myAdminAis) allChannels.push(`terminal/${ai.id}`);

    if (!unreadSeeded) {
      unreadSeeded = true;
      for (const ch of allChannels) markChannelRead(view, ch);
      return;
    }
    markChannelRead(view, activeCh);
  }

  function getUnreadCount(view, ch) {
    if (!unreadSeeded || ch === stage.getChannel()) return 0;
    const meId = view?.me?.id;
    if (ch.startsWith("terminal/")) {
      const seenSet = lastReadCtrlByChannel.get(ch);
      const items = getControlsForTerminal(view, ch);
      if (!seenSet) return items.filter((c) => c.speaker !== meId).length;
      return items.filter((c) => c.id && !seenSet.has(String(c.id)) && c.speaker !== meId).length;
    }
    const lastId = lastReadEventByChannel.get(ch) ?? 0;
    return getEventsForChannel(view, ch).filter((ev) => typeof ev.id === "number" && ev.id > lastId && ev.seat !== meId).length;
  }

  function openNewDmModal() {
    if (!currentView) return;
    const otherSeats = (currentView.seats || []).filter((s) => s.id !== currentView.me?.id);
    if (!otherSeats.length) {
      toast("房间内暂无其他可私聊席位", "warn");
      return;
    }
    const nameInput = el("input", { type: "text", placeholder: "私聊名称（可选，如 密室商议）", maxlength: "60" });
    const firstMsgInput = el("textarea", { rows: "3", placeholder: "首条私聊消息（可选）" });
    const checks = new Map();

    openModal({
      title: "发起私聊频道",
      buildBody: (body) => {
        body.append(
          el("label", { class: "field" }, el("span", { class: "field-label" }, "私聊标题"), nameInput),
          el(
            "div",
            { class: "field" },
            el("span", { class: "field-label" }, "选择私聊成员"),
            otherSeats.map((s) => {
              const cb = el("input", { type: "checkbox" });
              checks.set(s.id, cb);
              return el("label", { class: "checkbox-row" }, cb, `${s.name} (${ROLE_LABELS[s.role] || s.role})`);
            })
          ),
          el("label", { class: "field" }, el("span", { class: "field-label" }, "首条消息"), firstMsgInput)
        );
      },
      buildFooter: (footer, close) => {
        const submitBtn = el("button", {
          type: "button",
          class: "btn-primary",
          onClick: async () => {
            if (submitBtn.disabled) return;
            const members = [...checks.entries()].filter(([, cb]) => cb.checked).map(([id]) => id);
            if (!members.length) {
              toast("请至少选择一个私聊成员", "warn");
              return;
            }
            submitBtn.disabled = true;
            const data = { members };
            if (nameInput.value.trim()) data.name = nameInput.value.trim();
            if (firstMsgInput.value.trim()) data.text = firstMsgInput.value.trim();
            try {
              const res = await act("thread.create", data);
              if (res?.channel) {
                stage.setChannel(res.channel);
                renderLeftRail(currentView, true);
              }
              toast("私聊频道已创建", "ok");
              const delivery = mentionNotice(res, currentView?.seats);
              if (delivery) toast(delivery, "info", 6000);
              close();
            } catch (err) {
              toast(err.message || "创建私聊失败", "error");
              submitBtn.disabled = false;
            }
          },
        }, "创建私聊");
        footer.append(el("button", { type: "button", class: "btn-ghost", onClick: close }, "取消"), submitBtn);
      },
    });
  }

  function renderLeftRail(view, force = false) {
    if (!view) return;
    const activeCh = stage.getChannel();
    const threads = view.threads || [];
    const myAdminAis = (view.seats || []).filter((s) => s.kind === "ai" && s.admin === user?.id);

    const unreadMap = new Map();
    let totalUnread = 0;
    const chKeys = [
      ...(view.kind !== "lounge" ? ["ic"] : []),
      "ooc",
      ...threads.map((t) => `dm/${t.id}`),
      ...myAdminAis.map((ai) => `terminal/${ai.id}`),
    ];
    for (const ch of chKeys) {
      const cnt = getUnreadCount(view, ch);
      unreadMap.set(ch, cnt);
      totalUnread += cnt;
    }

    mobileLeftBadge.hidden = totalUnread === 0;
    mobileLeftBadge.textContent = totalUnread > 99 ? "99+" : String(totalUnread);

    const digest = JSON.stringify({
      activeCh,
      kind: view.kind,
      siteArchived: Boolean(view.siteArchived),
      seats: (view.seats || []).map((s) => ({
        id: s.id, name: s.name, role: s.role, kind: s.kind, status: s.status, admin: s.admin, agentId: s.agentId || null, health: s.health, avatar: s.avatar || null,
      })),
      threads,
      meId: view.me?.id,
      unreads: [...unreadMap.entries()],
    });
    if (!force && digest === lastLeftDigest) return;
    lastLeftDigest = digest;

    clear(leftTopPane);

    const pill = (ch) => {
      const n = unreadMap.get(ch) || 0;
      return n > 0 ? el("span", { class: "unread-pill", "aria-hidden": "true" }, n > 99 ? "99+" : String(n)) : null;
    };

    // 1. Channels Section
    const channelSection = el(
      "div",
      { class: "rail-section" },
      el("div", { class: "rail-section-head" }, el("span", null, "剧场频道"))
    );

    if (view.kind !== "lounge") {
      channelSection.append(
        el(
          "button",
          {
            type: "button",
            class: `channel-item${activeCh === "ic" ? " active" : ""}`,
            "data-testid": "channel-ic",
            onClick: () => {
              stage.setChannel("ic");
              if (mobileDrawer === "left") setMobileDrawer(null);
              renderLeftRail(currentView, true);
            },
          },
          el("span", { class: "channel-item-label" }, el("span", { class: "channel-dot ic" }), "剧场主频 · IC"),
          pill("ic")
        )
      );
    }

    channelSection.append(
      el(
        "button",
        {
          type: "button",
          class: `channel-item${activeCh === "ooc" ? " active" : ""}`,
          "data-testid": "channel-ooc",
          onClick: () => {
            stage.setChannel("ooc");
            if (mobileDrawer === "left") setMobileDrawer(null);
            renderLeftRail(currentView, true);
          },
        },
        el("span", { class: "channel-item-label" }, el("span", { class: "channel-dot ooc" }), "场外讨论 · OOC"),
        pill("ooc")
      )
    );
    leftTopPane.append(channelSection);

    // 2. Private Threads (DM)
    const dmSection = el(
      "div",
      { class: "rail-section" },
      el(
        "div",
        { class: "rail-section-head" },
        el("span", null, `私聊频道 (${threads.length})`),
        view.me?.role !== "observer" && !view.siteArchived
          ? el("button", {
              type: "button",
              class: "btn-ghost btn-xs",
              "data-testid": "new-dm-btn",
              onClick: openNewDmModal,
            }, "+ 新建")
          : null
      )
    );

    if (!threads.length) {
      dmSection.append(el("div", { class: "field-hint", style: { padding: "2px 8px" } }, "暂无私聊"));
    } else {
      for (const th of threads) {
        const chKey = `dm/${th.id}`;
        dmSection.append(
          el(
            "button",
            {
              type: "button",
              class: `channel-item${activeCh === chKey ? " active" : ""}`,
              onClick: () => {
                stage.setChannel(chKey);
                if (mobileDrawer === "left") setMobileDrawer(null);
                renderLeftRail(currentView, true);
              },
            },
            el("span", { class: "channel-item-label" }, el("span", { class: "channel-dot dm" }), th.name || "私聊"),
            pill(chKey)
          )
        );
      }
    }
    leftTopPane.append(dmSection);

    // 3. AI Terminals (only for AI seats managed by current user)
    if (myAdminAis.length) {
      const termSection = el(
        "div",
        { class: "rail-section" },
        el("div", { class: "rail-section-head" }, el("span", null, "AI 终端"))
      );
      for (const ai of myAdminAis) {
        const chKey = `terminal/${ai.id}`;
        termSection.append(
          el(
            "button",
            {
              type: "button",
              class: `channel-item${activeCh === chKey ? " active" : ""}`,
              onClick: () => {
                stage.setChannel(chKey);
                if (mobileDrawer === "left") setMobileDrawer(null);
                renderLeftRail(currentView, true);
              },
            },
            el("span", { class: "channel-item-label" }, el("span", { class: "channel-dot terminal" }), ai.name),
            pill(chKey)
          )
        );
      }
      leftTopPane.append(termSection);
    }

    // 4. Seat Roster with Accurate Status & Health Indicators
    const seats = view.seats || [];
    const rosterSection = el(
      "div",
      { class: "rail-section" },
      el("div", { class: "rail-section-head" }, el("span", null, `入席成员 (${seats.length})`))
    );
    const seatList = el("div", { class: "seat-list", "data-testid": "seat-roster" });
    for (const s of seats) {
      const meta = getSeatStatusMeta(s);
      const isThinking = meta.key === "thinking";
      const showStatusTag = s.kind === "ai" && meta.key !== "online" && meta.key !== "offline" && !isThinking;
      const canWake = s.kind === "ai" && s.status !== "standby" && (hasPerm(view, "chat") || s.admin === user?.id) && !view.siteArchived;

      const wakeBtn = canWake
        ? el("button", {
            type: "button",
            class: "btn-ghost btn-xs",
            title: `手动唤醒 ${s.name}`,
            onClick: async () => {
              if (wakeBtn.disabled) return;
              wakeBtn.disabled = true;
              const payload = { seat: s.id };
              const ch = stage.getChannel();
              if (ch === "ic" || ch === "ooc" || ch.startsWith("dm/")) payload.channel = ch;
              try {
                const res = await act("ai.wake", payload);
                if (res?.woken === false) {
                  toast(res.reason || `${s.name} 当前无法唤醒`, "warn");
                } else {
                  toast(`已唤醒 ${s.name}`, "ok");
                }
              } catch (e) {
                toast(e.message || "唤醒失败", "error");
              } finally {
                if (wakeBtn.isConnected) wakeBtn.disabled = false;
              }
            },
          }, "⚡")
        : null;

      const isSelfSeat = s.id === view.me?.id;
      const canEditAiAvatar = s.kind === "ai" && s.admin === user?.id && !view.siteArchived;
      const aiAvatarBtn = canEditAiAvatar
        ? el("button", {
            type: "button",
            class: "btn-ghost btn-xs",
            "data-testid": `seat-ai-avatar-btn-${s.id}`,
            title: `修改或重置 ${s.name} 的头像`,
            onClick: (event) => openAiSeatAvatarDialog(s, event.currentTarget),
          }, "头像")
        : null;
      const selfAvatarBtn = isSelfSeat && !view.siteArchived
        ? el("button", {
            type: "button",
            class: "btn-ghost btn-xs",
            "data-testid": "seat-self-avatar-btn",
            title: "修改或重置我的头像",
            onClick: (event) => openSelfAvatarDialog(event.currentTarget),
          }, "头像")
        : null;

      seatList.append(
        el(
          "div",
          { class: "seat-row", "data-testid": `seat-row-${s.id}`, title: meta.title || undefined },
          el(
            "div",
            { class: "seat-row-main" },
            el("span", { class: `agent-status-dot${meta.dotClass ? ` ${meta.dotClass}` : ""}`, title: meta.title }),
            createAvatarNode({
              url: s.avatar || null,
              name: s.name,
              fallbackText: s.name,
              kind: s.kind === "ai" ? "ai" : "human",
              size: "xs",
              className: "seat-avatar",
              testId: `seat-avatar-${s.id}`,
            }),
            el("span", { class: "seat-name" }, s.name),
            el("span", { class: "badge", style: { fontSize: "10px", padding: "0 5px" } }, s.kind === "ai" ? `AI·${ROLE_LABELS[s.role] || s.role}` : (ROLE_LABELS[s.role] || s.role)),
            isThinking
              ? el(
                  "span",
                  { class: "seat-thinking-tag", "data-testid": `seat-thinking-${s.id}` },
                  el("span", { class: "thinking-dots" }, el("span"), el("span"), el("span")),
                  "思考中"
                )
              : showStatusTag
                ? el("span", { class: `badge ${meta.badgeClass}`, style: { fontSize: "10px", padding: "0 5px" }, title: meta.title }, meta.label)
                : null
          ),
          isSelfSeat
            ? selfAvatarBtn
              ? el("div", { class: "seat-row-actions" }, selfAvatarBtn)
              : null
            : el(
                "div",
                { class: "seat-row-actions" },
                aiAvatarBtn,
                el("button", {
                  type: "button",
                  class: "btn-ghost btn-xs",
                  title: `在主舞台 @${s.name}`,
                  onClick: () => {
                    if (mobileDrawer === "left") setMobileDrawer(null);
                    stage.addMention(s.id);
                  },
                }, "@"),
                wakeBtn
              )
        )
      );
    }
    rosterSection.append(seatList);
    leftTopPane.append(rosterSection);
  }

  function getAllowedRightTabs(view) {
    if (!view) return [];
    if (view.kind === "lounge") {
      return [{ id: "studio", label: "房间管理" }];
    }
    return getTabsForRuleset(view);
  }

  function selectRightTab(tabId) {
    const allowed = getAllowedRightTabs(currentView);
    if (allowed.length && !allowed.some((t) => t.id === tabId)) {
      activeRightTab = allowed[0].id;
    } else {
      activeRightTab = tabId;
    }
    mountActiveRightPanel();
    for (const btn of rightTabsBar.children) {
      btn.classList.toggle("active", btn.dataset.tabId === activeRightTab);
      btn.setAttribute("aria-selected", btn.dataset.tabId === activeRightTab ? "true" : "false");
    }
  }

  function mountActiveRightPanel() {
    const panel = rightPanelsById[activeRightTab];
    if (!panel) return;
    if (rightPanelBody.firstChild !== panel.el) {
      clear(rightPanelBody);
      rightPanelBody.appendChild(panel.el);
    }
    if (currentView) panel.update(currentView);
  }

  function updateTabBadges(view) {
    const pendingApprovals = (view?.game?.requests || []).filter((r) => r.status === "pending").length;
    const pendingMoves = (view?.scenes?.items || []).reduce((acc, sc) => acc + (sc.proposals?.length || 0), 0);
    const countsByTab = {
      sheet: pendingApprovals,
      scenes: pendingMoves,
    };
    for (const btn of rightTabsBar.children) {
      const badgeEl = btn.querySelector(".tab-badge");
      if (!badgeEl) continue;
      const n = countsByTab[btn.dataset.tabId] || 0;
      badgeEl.hidden = n === 0;
      badgeEl.textContent = n > 99 ? "99+" : String(n);
    }
    const totalPending = pendingApprovals + pendingMoves;
    mobileRightBadge.hidden = totalPending === 0;
    mobileRightBadge.textContent = totalPending > 99 ? "99+" : String(totalPending);
  }

  function syncRightTabs(view) {
    const rs = normalizeRuleset(view);
    const meta = getRulesetMeta(rs);
    const allowed = getAllowedRightTabs(view);
    const key = `${view.kind}|${rs}|${allowed.map((t) => t.id).join(",")}`;

    if (key !== lastRightTabsKey) {
      lastRightTabsKey = key;
      clear(rightRulesetStrip);
      rightRulesetStrip.append(
        el("span", null, view.kind === "lounge" ? "公共闲聊模式" : `${meta.icon} ${meta.label}`),
        el("span", null, view.kind === "lounge" ? "精简工具" : (rs === "custom" ? "完整工具集" : "规则专属精简"))
      );

      if (!allowed.some((t) => t.id === activeRightTab)) {
        activeRightTab = allowed[0]?.id || "studio";
      }

      clear(rightTabsBar);
      for (const t of allowed) {
        rightTabsBar.append(
          el("button", {
            type: "button",
            role: "tab",
            class: `right-tab${activeRightTab === t.id ? " active" : ""}`,
            dataset: { tabId: t.id },
            "data-testid": `right-tab-${t.id}`,
            "aria-selected": activeRightTab === t.id ? "true" : "false",
            onClick: () => selectRightTab(t.id),
          }, t.label, el("span", { class: "tab-badge", "aria-hidden": "true", hidden: true }, "0"))
        );
      }
      mountActiveRightPanel();
    } else {
      const panel = rightPanelsById[activeRightTab];
      if (panel) panel.update(view);
    }
    updateTabBadges(view);
  }

  function isSafeAudioUrl(url) {
    if (!url || typeof url !== "string") return false;
    return url.startsWith("/") || url.startsWith("data:audio/");
  }

  function syncAudio(view) {
    const audio = view?.audio || {};
    const safeTrack = isSafeAudioUrl(audio.track) ? audio.track : "";
    muteBtn.hidden = !safeTrack;
    if (safeTrack !== lastAudioTrack) {
      lastAudioTrack = safeTrack;
      if (lastAudioTrack) {
        bgmAudio.src = lastAudioTrack;
      } else {
        bgmAudio.pause();
        bgmAudio.removeAttribute("src");
      }
    }
    applyAudioVolumes();
    if (lastAudioTrack) {
      if (audio.playing) {
        if (bgmAudio.paused) {
          bgmAudio.play().catch(() => {});
        }
      } else if (!bgmAudio.paused) {
        bgmAudio.pause();
      }
    }
    if (audio.effect && audio.effect.id && audio.effect.id !== lastEffectId && isSafeAudioUrl(audio.effect.track)) {
      lastEffectId = audio.effect.id;
      if (!localAudio.muted) {
        sfxAudio.src = audio.effect.track;
        sfxAudio.play().catch(() => {});
      }
    }
  }

  function applyView(view) {
    currentView = view;
    const rs = normalizeRuleset(view);
    const meta = getRulesetMeta(rs);
    shell.setAttribute("data-ruleset", rs);

    // Topbar metadata
    roomNameHeading.textContent = view.name || "未命名房间";
    if (view.kind === "lounge") {
      rulesetBadge.className = "badge badge-ooc";
      rulesetBadge.textContent = "公共闲聊";
    } else {
      rulesetBadge.className = `badge ${meta.badgeClass}`;
      rulesetBadge.textContent = `${meta.icon} ${meta.shortLabel}`;
    }

    const pendingDrafts = Array.isArray(view.drafts) ? view.drafts.length : 0;
    if (view.siteArchived) {
      statusBadge.hidden = false;
      statusBadge.className = "badge badge-danger";
      statusBadge.textContent = "站点封存";
    } else if (view.archived) {
      statusBadge.hidden = false;
      statusBadge.className = "badge badge-warn";
      statusBadge.textContent = "已结团";
    } else if (pendingDrafts > 0) {
      statusBadge.hidden = false;
      statusBadge.className = "badge badge-warn";
      statusBadge.textContent = `待审草稿 ${pendingDrafts}`;
    } else if (view.game?.mode === "combat") {
      statusBadge.hidden = false;
      statusBadge.className = `badge ${rs === "coc" ? "badge-coc" : "badge-dnd"} font-mono`;
      statusBadge.textContent = `⚔ 战斗 R${view.game.round || 1}`;
    } else {
      statusBadge.hidden = true;
    }

    if (view.invite && !view.siteArchived && view.kind !== "lounge") {
      inviteBtn.hidden = false;
      inviteBtn.textContent = `邀请码: ${view.invite}`;
    } else {
      inviteBtn.hidden = true;
    }
    backdropBtn.hidden = Boolean(view.siteArchived);
    backdropCtrl.apply(view.desktopBackground);

    // Avoid duplicating OOC side-by-side in Lounge rooms!
    idleChat.el.hidden = view.kind === "lounge";

    // Update timeline first so activeChannel resolves (e.g. lounge defaults to OOC), then seed/compute unread
    stage.update(view);
    syncUnreadTracking(view);
    renderLeftRail(view);
    if (!idleChat.el.hidden) idleChat.update(view);
    syncRightTabs(view);
    syncAudio(view);
  }

  poller = new RoomPoller(roomId, {
    onView: (view) => applyView(view),
    onConnectionChange: (online) => {
      connBadge.hidden = online;
    },
    onFatal: (err) => {
      toast(err.message || "无法继续访问此房间", "error");
      if (err.status === 401) {
        onAuthInvalid();
      } else {
        onLeave();
      }
    },
  });
  poller.start();

  const onPageHide = () => {
    closeAllMediaDialogs();
  };
  window.addEventListener("pagehide", onPageHide);

  return {
    destroy() {
      destroyed = true;
      window.removeEventListener("pagehide", onPageHide);
      if (poller) poller.stop();
      closeAllMediaDialogs();
      activeBackdropDialog = null;
      backdropCtrl.destroy();
      sheetPanel.destroy?.();
      studioPanel.destroy?.();
      stage.destroy();
      bgmAudio.pause();
      sfxAudio.pause();
      audioListeners.clear();
    },
  };
}
