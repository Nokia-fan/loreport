import { api, RoomPoller } from "/v3/js/api.js";
import { getRulesetMeta, getTabsForRuleset, hasPerm, isRoomWritable } from "/v3/js/contract.js";
import { closeModal } from "/v3/js/dom.js";
import { createDicePanel } from "/v3/js/dice-panel.js";
import { createSheetPanel } from "/v3/js/sheet-panel.js";
import { createRollPrompt } from "/v3/js/encounter-rolls.js";
import { createCombatPanel } from "/v3/js/combat-panel.js";
import { createStudioPanel } from "/v3/js/studio-panel.js";
import { createScenesPanel } from "/v3/js/scenes-panel.js";
import { createStageTimeline } from "/v3/js/timeline.js";
import { mediaClient } from "/media-shared.js";
import { closeAllMediaDialogs, createBackdropController, openBackdropDialog } from "/media-ui.js";
import { partyPanel, soundDesk } from "./party.js";
import { el, field, sheet, glyph, action, iconAction, toast, uid, handleForm } from "./ui.js";

const dockItems = {
  messages: ["记录", "bubble"],
  party: ["同桌", "group"],
  dice: ["掷骰", "die"],
  sheet: ["角色", "card"],
  combat: ["战斗", "battle"],
  scenes: ["场景", "map"],
  studio: ["团务", "tune"],
};

function permissionsShrunk(prevMe, nextMe) {
  if (!prevMe || !nextMe) return false;
  if (prevMe.role !== nextMe.role) return true;
  const prevPerms = new Set(Array.isArray(prevMe.permissions) ? prevMe.permissions : []);
  const nextPerms = new Set(Array.isArray(nextMe.permissions) ? nextMe.permissions : []);
  if (nextPerms.has("*")) return false;
  for (const p of prevPerms) {
    if (!nextPerms.has(p)) return true;
  }
  return false;
}

function welcomeAtTable(party, openModule, openSheet) {
  const title = el("strong", null, "正在载入桌面…");
  const note = el("p");
  const invite = action("邀请团友", party.showInvite, "outline", "plus");
  const agent = action("带 AI 入桌", party.showAgents, "outline", "agent");
  const script = action("写入剧本", openModule, "quiet", "book");
  const card = action("填写角色卡", openSheet, "quiet", "card");
  for (const btn of [invite, agent, script, card]) btn.disabled = true;
  const keys = el("div", { class: "first-actions", hidden: true }, invite, agent, script, card);
  const root = el("div", { class: "first-line" }, glyph("bubble", 34), title, note, keys);
  let previous;
  function update(view, channel) {
    if (!view) return;
    const playing = channel === "ic" && isRoomWritable(view) && view.me.role !== "observer";
    const canWrite = playing && hasPerm(view, "modules");
    const prepared = canWrite && (view.modules?.length > 0 || view.library?.count > 0);
    const signature = [channel, playing, canWrite, Boolean(view.invite), prepared].join("|");
    if (previous === signature) return;
    previous = signature;
    title.textContent = playing
      ? "从你们的第一句话开始"
      : channel === "ic"
        ? "这里还没有场内记录"
        : channel === "ooc"
          ? "和同桌的人聊一聊"
          : channel.startsWith("dm/")
            ? "这里还没有私聊消息"
            : "还没有终端消息";
    note.textContent = !playing
      ? ""
      : prepared
        ? "资料已保存在团务里，可以开始讲故事了。"
        : canWrite
          ? "可以直接描述开场，也可以先把剧本存进团务。"
          : "写好角色卡，或直接发出你的第一句台词。";
    script.lastChild.textContent = prepared ? "补充剧本" : "写入剧本";
    for (const btn of [invite, agent, script, card]) btn.disabled = false;
    keys.hidden = !playing;
    invite.hidden = !view.invite;
    script.hidden = !canWrite;
    card.hidden = canWrite;
  }
  return { root, update };
}

function newThread(view, act, open) {
  if (!view || !view.me) return;
  const { dialog, area } = sheet("新建私聊");
  const choices = (view.seats || []).filter((s) => s.id !== view.me.id);
  if (!choices.length) {
    area.append(el("p", null, "目前只有你在桌上。邀请团友或带 AI 入桌后即可私聊。"));
    dialog.showModal();
    return;
  }
  const name = el("input", { type: "text", name: "name", maxlength: 80, placeholder: "可选" });
  const members = el("fieldset", { class: "recipients" }, el("legend", null, "选择参与者"));
  for (const seat of choices) {
    members.append(
      el("label", null, el("input", { type: "checkbox", name: "members", value: seat.id }), seat.name),
    );
  }
  const form = el("form", { class: "vertical" }, field("频道名称", name), members);
  let attempt;
  handleForm(form, "创建私聊", async (data) => {
    const ids = data.getAll("members");
    if (ids.length === 0) throw new Error("请选择至少一位参与者。");
    const body = { members: ids };
    if (name.value.trim()) body.name = name.value.trim();
    const key = JSON.stringify(body);
    if (attempt?.key !== key) attempt = { key, id: uid("thread") };
    const response = await act("thread.create", body, attempt.id);
    if (!dialog.open) return;
    dialog.close();
    if (response.channel) open(response.channel);
  });
  area.append(form);
  dialog.showModal();
}

function modalSupport(page, bar) {
  const container = document.getElementById("modal-layer");
  let before;
  const observer = new MutationObserver(() => {
    const card = container.querySelector('[role="dialog"]');
    if (card) {
      before ??= document.activeElement;
      const title = card.querySelector(".modal-title");
      if (title) {
        title.id = "active-tool-heading";
        card.setAttribute("aria-labelledby", title.id);
      }
      bar.inert = page.inert = true;
      if (!card.contains(document.activeElement)) card.querySelector("button")?.focus();
    } else {
      bar.inert = page.inert = false;
      if (before?.isConnected) before.focus({ preventScroll: true });
      before = null;
    }
  });
  observer.observe(container, { childList: true });
  return () => {
    observer.disconnect();
    bar.inert = page.inert = false;
  };
}

export function mountTable({ page, bar, nav, roomId, user, rooms, current, leaveRoom, onAuthInvalid }) {
  let view;
  let modes = [];
  let lastBindings = "";
  let requestedChannel;
  const compact = matchMedia("(max-width: 920px)");
  const collapsed = matchMedia("(max-width: 1190px)");
  let tool = compact.matches ? "messages" : "dice";
  const sound = soundDesk();
  const unfocus = modalSupport(page, bar);
  const safeAuthInvalid = (err) => {
    if (current()) onAuthInvalid?.(err);
  };
  const refreshRoomView = () => {
    if (!current()) return;
    poller.needFullSnapshot = true;
    poller.poke();
  };
  let activeBackdropDialog = null;

  // Unread tracking across channels
  let unreadSeeded = false;
  let unreadMentions = 0;
  const lastReadEventByChannel = new Map();
  const lastReadCtrlByChannel = new Map();

  async function act(op, data = {}, id = uid("play")) {
    if (!current() || !view || view.siteArchived) throw new Error("当前战役不可写。");
    const isLeave = op === "room.leave";
    if (isLeave) poller.stop();
    try {
      const response = await api.sendRoomAction(roomId, op, data, id);
      if (!current()) throw new Error("已经离开这张桌子。");
      if (!isLeave) poller.poke();
      return response;
    } catch (err) {
      if (isLeave && current() && (err?.status === 403 || err?.status === 404)) {
        try {
          await api.getRoomSnapshot(roomId);
          if (current()) poller.start();
        } catch (probeErr) {
          if (probeErr?.status === 403 || probeErr?.status === 404) {
            return { left: true };
          }
          if (probeErr?.status === 401 && current() && typeof onAuthInvalid === "function") {
            onAuthInvalid(probeErr);
            throw probeErr;
          }
          if (current()) poller.start();
        }
      } else if (isLeave && current() && err?.status !== 401) {
        poller.start();
      }
      if (err?.status === 401 && current() && typeof onAuthInvalid === "function") {
        onAuthInvalid(err);
      }
      throw err;
    }
  }

  const heading = el("h1", null, "正在入桌…");
  const badge = el("span", { class: "rule-badge" });
  const alert = el("span", { class: "connection", role: "status", hidden: true }, "重连中");
  const caption = el(
    "div",
    { class: "table-caption" },
    el(
      "a",
      { href: "#", class: "return", "aria-label": "返回战役大厅", title: "返回战役大厅" },
      glyph("back", 20),
    ),
    heading,
    badge,
    alert,
  );
  bar.insertBefore(caption, nav);

  const party = partyPanel({
    user,
    current,
    rooms,
    act,
    onAuthInvalid: safeAuthInvalid,
    getActiveChannel: () => stage.getChannel(),
    refresh: refreshRoomView,
    mention: (id) => {
      if (!view) return;
      if (stage.getChannel().startsWith("terminal/") || input.disabled) {
        toast("请先切换到可发言的聊天频道。", "info");
        return;
      }
      if (compact.matches || tool === "scenes") select("messages");
      stage.addMention(id);
    },
  });
  const introduction = welcomeAtTable(
    party,
    () => {
      if (!view) return;
      panels.studio.update(view);
      panels.studio.newModule();
    },
    () => {
      if (!view) return;
      select("sheet");
    },
  );
  const stage = createStageTimeline({
    roomId,
    act,
    onAuthInvalid: safeAuthInvalid,
    onRefreshView: refreshRoomView,
    onOpenQuickDice: () => select("dice"),
    onMentionCount: (count) => {
      unreadMentions = count;
      updateDockBadges();
    },
    onChannelChange: (channel) => {
      if (view) {
        markChannelRead(view, channel);
        syncChannel();
        updateDockBadges();
      }
      reflectChannel(channel);
    },
    compactComposer: true,
    emptyState: introduction.root,
  });
  const input = stage.el.querySelector('[data-testid="composer-input"]');
  input.setAttribute("aria-label", "输入消息");
  input.title = "Enter 发送，Shift+Enter 换行";
  const search = stage.el.querySelector('input[type="search"]');
  search.setAttribute("aria-label", "搜索当前频道");
  const searchButton = search.parentNode.lastElementChild;
  searchButton.replaceChildren(glyph("look", 17));
  searchButton.setAttribute("aria-label", "搜索消息");
  const quick =
    stage.el.querySelector('[data-testid="composer-quick-dice"]') ||
    stage.el.querySelector(".composer-toolbar-right button");
  if (quick) quick.replaceChildren(glyph("die", 18), "检定");

  const icUnread = el("span", { class: "channel-badge", "aria-hidden": "true", hidden: true }, "0");
  const oocUnread = el("span", { class: "channel-badge", "aria-hidden": "true", hidden: true }, "0");
  const dmUnread = el("span", { class: "channel-badge", "aria-hidden": "true", hidden: true }, "0");

  const ic = action("场内", () => { if (view) stage.setChannel("ic"); }, "quiet");
  ic.append(icUnread);
  ic.disabled = true;

  const ooc = action("场外", () => { if (view) stage.setChannel("ooc"); }, "quiet");
  ooc.append(oocUnread);
  ooc.disabled = true;

  const privateChannel = el("select", {
    "aria-label": "私聊和终端",
    disabled: true,
    onChange: () => {
      if (view && privateChannel.value) stage.setChannel(privateChannel.value);
    },
  });
  const privateWrap = el("div", { class: "channel-select-wrap" }, privateChannel, dmUnread);

  const create = iconAction("新建私聊", "plus", () => {
    if (!view) return;
    newThread(view, act, (channel) => {
      requestedChannel = channel;
      syncChannel();
    });
  });
  create.disabled = true;

  function syncBackdropButton() {
    if (!view) {
      backdropBtn.disabled = true;
      backdropBtn.classList.remove("has-backdrop");
      return;
    }
    backdropBtn.hidden = Boolean(view.siteArchived);
    backdropBtn.disabled = Boolean(view.siteArchived);
    const active = Boolean(view.desktopBackground?.effective?.url);
    backdropBtn.classList.toggle("has-backdrop", active);
    backdropBtn.title = active ? "管理本团桌面背景（已启用自定义背景）" : "设置本团桌面背景";
  }

  function openBackdrop(triggerEl = backdropBtn) {
    if (!current() || !view || view.siteArchived) return;
    if (activeBackdropDialog?.open) activeBackdropDialog.close();
    activeBackdropDialog = openBackdropDialog({
      roomName: view.name || "当前战役",
      desktopBackground: view.desktopBackground,
      host: page,
      triggerEl,
      onAuthInvalid: safeAuthInvalid,
      onUpload: (file, opts) => mediaClient.uploadRoomBackground(roomId, file, opts),
      onReset: (opts) => mediaClient.resetRoomBackground(roomId, opts),
      onChanged: (nextBg) => {
        if (!current()) return;
        if (view) view.desktopBackground = nextBg;
        backdropCtrl.apply(nextBg);
        syncBackdropButton();
        refreshRoomView();
      },
    });
    if (activeBackdropDialog) {
      activeBackdropDialog.addEventListener(
        "close",
        () => {
          activeBackdropDialog = null;
        },
        { once: true },
      );
    }
  }

  const backdropBtn = action(
    el("span", { class: "backdrop-btn-label" }, "桌面背景"),
    () => openBackdrop(backdropBtn),
    "quiet backdrop-btn",
    "photo",
  );
  backdropBtn.setAttribute("aria-label", "桌面背景");
  backdropBtn.title = "设置本团桌面背景";
  backdropBtn.dataset.testid = "v3-backdrop-btn";
  backdropBtn.disabled = true;

  const controls = el(
    "div",
    { class: "chat-channels", role: "group", "aria-label": "切换频道" },
    ic,
    ooc,
    privateWrap,
    create,
    backdropBtn,
    sound.resume,
    sound.controls,
  );
  const journal = el("section", { class: "journal-pane", "aria-label": "桌面记录" }, controls, stage.el);
  const backdropCtrl = createBackdropController(journal, {
    onLoadError: (msg) => {
      if (current()) toast(msg || "桌面背景加载失败，已自动回退为默认纯色背景。", "warn");
    },
  });
  const work = el("section", { class: "work-pane", "aria-label": "跑团工具" });
  const dock = el("nav", { class: "tool-dock", "aria-label": "桌上工具" });
  const desk = el("div", { class: "play-table" }, party.root, journal, work, dock);
  page.replaceChildren(desk);

  const dice = createDicePanel({ act });
  const rollPrompt = createRollPrompt(act);
  const panels = {
    dice,
    sheet: createSheetPanel({
      act,
      roomId,
      onAuthInvalid: safeAuthInvalid,
      onRefreshView: refreshRoomView,
      actionId: () => uid("vault-import"),
      onQuickRollAttribute: (id, attribute) => {
        select("dice");
        dice.prefillAttributeRoll(id, attribute);
      },
    }),
    scenes: createScenesPanel({ act, roomId }),
    combat: createCombatPanel({ act }),
    studio: createStudioPanel({
      act,
      roomId,
      user,
      onAuthInvalid: safeAuthInvalid,
      onRefreshView: refreshRoomView,
      onOpenBackdrop: () => openBackdrop(backdropBtn),
      onBringAgent: party.showAgents,
      manageAgentHref: "#agents",
      getActiveChannel: () => stage.getChannel(),
      audioControl: sound.control,
      onLeaveRoom: () => {
        poller.stop();
        return leaveRoom();
      },
    }),
  };

  // ---- Unread helpers ----
  function getEventsForChannel(snap, ch) {
    const events = snap?.events || [];
    if (ch === "ic") return events.filter((ev) => ev.channel === "ic" || ev.channel === "system" || !ev.channel);
    return events.filter((ev) => ev.channel === ch);
  }

  function getControlsForTerminal(snap, ch) {
    const sid = ch.slice("terminal/".length);
    return (snap?.controls || []).filter((c) => c.seat === sid || c.channel === ch);
  }

  function markChannelRead(snap, ch) {
    if (!snap || !ch) return;
    if (ch.startsWith("terminal/")) {
      const seenSet = lastReadCtrlByChannel.get(ch) || new Set();
      for (const c of getControlsForTerminal(snap, ch)) {
        if (c.id) seenSet.add(String(c.id));
      }
      lastReadCtrlByChannel.set(ch, seenSet);
    } else {
      let maxId = lastReadEventByChannel.get(ch) || 0;
      for (const ev of getEventsForChannel(snap, ch)) {
        if (typeof ev.id === "number" && ev.id > maxId) maxId = ev.id;
      }
      lastReadEventByChannel.set(ch, maxId);
    }
  }

  function getUnreadCount(snap, ch) {
    if (!unreadSeeded || !snap) return 0;
    const readingActiveChannel = ch === stage.getChannel() && (tool === "messages" || (!compact.matches && tool !== "scenes"));
    if (readingActiveChannel) return 0;
    const meId = snap.me?.id;
    if (ch.startsWith("terminal/")) {
      const seenSet = lastReadCtrlByChannel.get(ch);
      const items = getControlsForTerminal(snap, ch);
      if (!seenSet) return items.filter((c) => c.speaker !== meId).length;
      return items.filter((c) => c.id && !seenSet.has(String(c.id)) && c.speaker !== meId).length;
    }
    const lastId = lastReadEventByChannel.get(ch) ?? 0;
    return getEventsForChannel(snap, ch).filter((ev) => typeof ev.id === "number" && ev.id > lastId && ev.seat !== meId).length;
  }

  function syncUnreadTracking(snap) {
    const allChannels = [
      "ic",
      "ooc",
      ...(snap.threads || []).map((t) => "dm/" + t.id),
      ...(snap.seats || []).filter((s) => s.kind === "ai" && s.admin === user.id).map((s) => "terminal/" + s.id),
    ];
    if (!unreadSeeded) {
      unreadSeeded = true;
      for (const ch of allChannels) markChannelRead(snap, ch);
      return;
    }
    const readingMessages = tool === "messages" || (!compact.matches && tool !== "scenes");
    if (readingMessages) {
      markChannelRead(snap, stage.getChannel());
    }
  }

  function formatBadgeCount(n) {
    return n > 99 ? "99+" : String(n);
  }

  function reflectChannel(channel) {
    if (!view) return;
    introduction.update(view, channel);
    ic.setAttribute("aria-pressed", String(channel === "ic"));
    ooc.setAttribute("aria-pressed", String(channel === "ooc"));
    privateChannel.value = /^(dm|terminal)\//.test(channel) ? channel : "";
    privateChannel.classList.toggle("chosen", Boolean(privateChannel.value));
  }

  function syncChannel() {
    if (!view) return;
    const lounge = view.kind === "lounge";
    ic.hidden = lounge;
    if (quick) quick.hidden = lounge;
    ic.disabled = false;
    ooc.disabled = false;
    create.disabled = view.siteArchived || view.me.role === "observer";

    const icCount = lounge ? 0 : getUnreadCount(view, "ic");
    const oocCount = getUnreadCount(view, "ooc");
    icUnread.hidden = icCount === 0;
    icUnread.textContent = formatBadgeCount(icCount);
    ic.title = icCount > 0 ? `场内（${icCount} 条未读）` : "场内";
    oocUnread.hidden = oocCount === 0;
    oocUnread.textContent = formatBadgeCount(oocCount);
    ooc.title = oocCount > 0 ? `场外（${oocCount} 条未读）` : "场外";

    let privUnreadTotal = 0;
    const entries = [
      ...(view.threads || []).map((t) => {
        const ch = "dm/" + t.id;
        const cnt = getUnreadCount(view, ch);
        privUnreadTotal += cnt;
        return [ch, `私聊 · ${t.name || "未命名"}${cnt > 0 ? ` (${formatBadgeCount(cnt)})` : ""}`];
      }),
      ...(view.seats || [])
        .filter((s) => s.kind === "ai" && s.admin === user.id)
        .map((s) => {
          const ch = "terminal/" + s.id;
          const cnt = getUnreadCount(view, ch);
          privUnreadTotal += cnt;
          return [ch, `终端 · ${s.name}${cnt > 0 ? ` (${formatBadgeCount(cnt)})` : ""}`];
        }),
    ];
    dmUnread.hidden = privUnreadTotal === 0;
    dmUnread.textContent = formatBadgeCount(privUnreadTotal);

    const key = JSON.stringify(entries);
    if (lastBindings !== key) {
      lastBindings = key;
      privateChannel.replaceChildren(
        el("option", { value: "", disabled: true }, "私聊 / 终端"),
        ...entries.map(([value, name]) => el("option", { value }, name)),
      );
      privateChannel.disabled = !entries.length;
    }
    const present = (id) => entries.some((item) => item[0] === id);
    const selected = stage.getChannel();
    if (requestedChannel && present(requestedChannel)) {
      stage.setChannel(requestedChannel);
      requestedChannel = undefined;
    } else if (selected !== "ooc" && (lounge || selected !== "ic") && !present(selected)) {
      stage.setChannel(lounge ? "ooc" : "ic");
    }
    reflectChannel(stage.getChannel());
  }

  function updateDockBadges() {
    if (!view) return;
    const lounge = view.kind === "lounge";
    const channels = [
      ...(lounge ? [] : ["ic"]),
      "ooc",
      ...(view.threads || []).map((t) => "dm/" + t.id),
      ...(view.seats || []).filter((s) => s.kind === "ai" && s.admin === user.id).map((s) => "terminal/" + s.id),
    ];
    let totalUnread = 0;
    for (const ch of channels) totalUnread += getUnreadCount(view, ch);
    const pendingDrafts = Array.isArray(view.drafts) ? view.drafts.length : 0;
    const pendingApprovals = (view.game?.requests || []).filter((r) => r.status === "pending").length;
    const pendingMoves = (view.scenes?.items || []).reduce((acc, sc) => acc + (sc.proposals?.length || 0), 0);

    const badgeCounts = {
      messages: totalUnread + pendingDrafts,
      sheet: pendingApprovals,
      scenes: pendingMoves,
    };

    for (const btn of dock.children) {
      const b = btn.querySelector(".dock-badge");
      if (!b) continue;
      const n = badgeCounts[btn.dataset.tool] || 0;
      const mentioned = btn.dataset.tool === "messages" && unreadMentions > 0;
      b.hidden = !n && !mentioned;
      b.textContent = mentioned ? "@" + formatBadgeCount(unreadMentions) : formatBadgeCount(n);
      if (btn.dataset.tool === "messages") {
        btn.title = mentioned ? unreadMentions + " 条未读点名" : "记录";
      }
      if (btn.dataset.tool === "sheet") btn.title = n ? n + " 条角色卡申请待审核" : "角色";
    }
  }

  function layout() {
    if (!view) return;
    const bigMap = tool === "scenes";
    const people = tool === "party";
    const reading = tool === "messages";
    desk.dataset.tool = tool;
    const wasInert = journal.inert;
    journal.inert = bigMap || (compact.matches && !reading);
    if (wasInert && !journal.inert) stage.checkMentions();
    party.root.hidden = bigMap || (collapsed.matches && !people);
    work.hidden = reading || people;
    for (const btn of dock.children) btn.setAttribute("aria-pressed", String(btn.dataset.tool === tool));
    if (reading || (!compact.matches && !bigMap)) {
      markChannelRead(view, stage.getChannel());
    }
    if (!work.hidden) {
      const panel = panels[tool];
      if (panel.el !== work.firstChild) {
        work.replaceChildren(panel.el);
        work.scrollTop = 0;
      }
      panel.update(view);
    }
    syncChannel();
    updateDockBadges();
  }

  function select(next) {
    if (!view || !modes.includes(next)) return;
    if (journal.contains(document.activeElement) && (compact.matches || next === "scenes"))
      dock.querySelector('[data-tool="' + next + '"]')?.focus({ preventScroll: true });
    tool = next;
    layout();
    if (next === "sheet" && view.game?.requests?.some(r => r.status === "pending")) {
      work.scrollTop = 0;
    }
  }

  function syncDock() {
    if (!view) return;
    const tabs = view.kind === "lounge" ? ["studio"] : getTabsForRuleset(view).map((t) => t.id);
    const desired = ["messages", ...(collapsed.matches ? ["party"] : []), ...tabs];
    if (modes.join() !== desired.join()) {
      modes = desired;
      dock.replaceChildren(
        ...modes.map((key) => {
          const [label, symbol] = dockItems[key];
          const btn = action(label, () => select(key), "tool-key", symbol);
          btn.dataset.tool = key;
          btn.append(el("span", { class: "dock-badge", "aria-hidden": "true", hidden: true }, "0"));
          return btn;
        }),
      );
    }
    if (!modes.includes(tool)) tool = "messages";
    layout();
  }

  function stopWithError(err) {
    if (!current()) return;
    if (err?.status === 401 && typeof onAuthInvalid === "function") {
      onAuthInvalid(err);
      return;
    }
    leaveRoom().then(() => toast(err.message, "error"));
  }

  function update(snapshot) {
    if (!current()) return;
    if (snapshot.me?.owner !== user.id || (view && snapshot.me.id !== view.me.id)) {
      stopWithError(new Error("当前席位发生变化，请重新入桌。"));
      return;
    }
    // Only close open modals/dialogs if role changed, permissions shrunk, or room became site-archived!
    if (view && (permissionsShrunk(view.me, snapshot.me) || (!view.siteArchived && snapshot.siteArchived))) {
      closeModal();
      closeAllMediaDialogs();
      page.querySelectorAll("dialog[open]").forEach((d) => d.close());
    }
    if (!view && !snapshot.archived && snapshot.kind !== "lounge") {
      try {
        sessionStorage.setItem("loreport.recent." + user.id, roomId);
      } catch {}
    }
    view = snapshot;
    if (heading.textContent !== view.name) {
      heading.textContent = heading.title = view.name;
      document.title = view.name + " · 幕间";
    }
    badge.textContent = view.archived
      ? "已封存"
      : view.kind === "lounge"
        ? "闲聊"
        : getRulesetMeta(view).shortLabel;
    rollPrompt.update(view);
    party.update(view);
    backdropCtrl.apply(view.desktopBackground);
    syncBackdropButton();
    // Set the dock height before the timeline decides where the last message ends.
    syncDock();
    introduction.update(view, stage.getChannel());
    stage.update(view);
    syncUnreadTracking(view);
    syncChannel();
    updateDockBadges();
    sound.update(view.audio);
  }

  const poller = new RoomPoller(roomId, {
    onView: update,
    onFatal: stopWithError,
    onConnectionChange: (online) => {
      alert.hidden = online;
    },
  });
  const onAvatarUpdated = () => refreshRoomView();
  window.addEventListener("loreport:avatar-updated", onAvatarUpdated);
  compact.addEventListener("change", syncDock);
  collapsed.addEventListener("change", syncDock);
  poller.start();
  return () => {
    poller.stop();
    window.removeEventListener("loreport:avatar-updated", onAvatarUpdated);
    if (activeBackdropDialog?.open) activeBackdropDialog.close();
    activeBackdropDialog = null;
    closeAllMediaDialogs();
    rollPrompt.destroy();
    backdropCtrl.destroy();
    panels.sheet.destroy?.();
    panels.studio.destroy?.();
    stage.destroy?.();
    compact.removeEventListener("change", syncDock);
    collapsed.removeEventListener("change", syncDock);
    sound.close();
    unfocus();
  };
}
