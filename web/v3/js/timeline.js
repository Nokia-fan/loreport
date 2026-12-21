import { createMentionInbox, decorateMention } from "/mentions.js";
/**
 * Loreport V3 — Main Narrative Timeline, Floating Jump-to-Bottom,
 * Draft Approval Dock, and Persistent IME-Safe Composer
 */

import { hasPerm, isRoomWritable, isSeatThinking } from "./contract.js";
import { mentionNotice } from "/agents.js";
import {
  buildChatIdempotencyKey,
  buildEventMediaSignature,
  createAttachmentQueue,
  createMediaClient,
  encodePortrayalValue,
  normalizeNpcIdentities,
} from "/media-shared.js";
import {
  bindComposerMediaInputs,
  createAvatarNode,
  createComposerAttachmentsBar,
  createPortrayalControl,
  openImageLightbox,
  openNpcManagerDialog,
  renderMessageAttachments,
} from "/media-ui.js";
import { appendChildren, clear, createImeGuard, el, formatTime, openModal, toast, uid } from "./dom.js";

const NEAR_BOTTOM_THRESHOLD = 96;
const JUMP_SHOW_THRESHOLD = 110;
const COMPOSER_MAX_LENGTH = 16000;

const PORTRAYAL_LABELS = {
  persona: "角色",
  character: "调查员",
  host: "主持",
  npc: "NPC",
  system: "系统",
};

export function createStageTimeline({
  roomId = "",
  act,
  onOpenQuickDice,
  onChannelChange,
  onMentionCount,
  emptyState,
  compactComposer = false,
  onAuthInvalid = null,
  onRefreshView = null,
}) {
  let currentView = null;
  let activeChannel = "ic"; // "ic" | "ooc" | "dm/<id>" | "terminal/<seatId>"
  let searchFilter = "";
  let searchOpen = false;
  let sending = false;
  let destroyed = false;
  let composerWritable = false;
  let activeNpcDialog = null;
  const pendingByChannel = new Map();
  let selectedMentions = []; // seatIds
  const draftByChannel = new Map(); // channel -> unsent textarea text
  const draftRevisionByChannel = new Map();
  let isNearBottom = true;
  let scrollingToBottom = false;
  let scrollSettleTimer = null;
  let unreadWhileScrolledUp = 0;
  let lastSeenMaxId = 0;

  const resolveRoomId = () => roomId || currentView?.id || currentView?.room?.id || "";
  const media = createMediaClient({ onAuthInvalid });

  function isImageUploadAllowed() {
    return Boolean(
      currentView &&
      composerWritable &&
      activeChannel !== "system" &&
      !activeChannel.startsWith("terminal/")
    );
  }

  function draftStorageKey(channel) {
    const rid = roomId || currentView?.id || "";
    return rid ? `loreport.draft.${rid}.${channel}` : "";
  }

  function loadStoredDraft(channel) {
    if (draftByChannel.has(channel)) return draftByChannel.get(channel) || "";
    const key = draftStorageKey(channel);
    if (!key) return "";
    try {
      const val = sessionStorage.getItem(key) || "";
      if (val) draftByChannel.set(channel, val);
      return val;
    } catch {
      return "";
    }
  }

  function saveStoredDraft(channel, value) {
    if (value) {
      draftByChannel.set(channel, value);
    } else {
      draftByChannel.delete(channel);
    }
    const key = draftStorageKey(channel);
    if (!key) return;
    try {
      if (value) sessionStorage.setItem(key, value);
      else sessionStorage.removeItem(key);
    } catch {
      // Ignore storage quota errors
    }
  }

  // Incremental DOM caches
  const renderedEvents = new Map(); // key -> { node, digest }
  const renderedDrafts = new Map(); // draftId -> { node, textarea }

  // Root container
  const root = el("div", {
    style: { display: "flex", flexDirection: "column", flex: "1", minHeight: "0", overflow: "hidden" },
  });

  // 1. Stage Header
  const channelDot = el("span", { class: "channel-dot ic" });
  const channelTitleEl = el("span", { class: "stage-channel-name", "data-testid": "stage-channel-name" }, "剧场主频 · IC");
  const channelDescEl = el("span", { class: "stage-channel-desc" }, "场内叙事与系统裁决");

  const thinkingNamesEl = el("span", null, "");
  const thinkingStrip = el(
    "div",
    { class: "stage-thinking-strip", hidden: true, "data-testid": "stage-thinking-strip" },
    el("span", { class: "thinking-dots", "aria-hidden": "true" }, el("span"), el("span"), el("span")),
    thinkingNamesEl
  );

  const searchInput = el("input", {
    type: "search",
    placeholder: "筛选当前频道消息…",
    style: { width: "180px", padding: "4px 9px", fontSize: "12px" },
    hidden: true,
    onInput: () => {
      searchFilter = searchInput.value.trim().toLowerCase();
      applySearchFilter();
    },
  });

  const searchToggleBtn = el("button", {
    type: "button",
    class: "btn-ghost btn-sm",
    title: "搜索消息",
    onClick: () => {
      searchOpen = !searchOpen;
      searchInput.hidden = !searchOpen;
      if (searchOpen) {
        searchInput.focus();
      } else {
        searchInput.value = "";
        searchFilter = "";
        applySearchFilter();
      }
    },
  }, "⌕");

  const terminalReqBtn = el("button", {
    type: "button",
    class: "btn-soft btn-sm",
    hidden: true,
    onClick: () => openControlRequestModal(),
  }, "⌘ 控制请求");

  const stageHeader = el(
    "div",
    { class: "stage-header" },
    el("div", { class: "stage-channel-info" }, channelDot, channelTitleEl, channelDescEl),
    el("div", { style: { display: "flex", alignItems: "center", gap: "8px" } }, thinkingStrip, terminalReqBtn, searchInput, searchToggleBtn)
  );

  // 2. Scrollable Timeline Viewport + Floating Jump-to-Bottom
  const timelineList = el("div", {
    class: "stage-timeline",
    role: "log",
    "aria-live": "polite",
    "data-testid": "main-timeline",
  });

  const emptyPlaceholder = emptyState || el("div", { class: "empty-state", style: { margin: "auto", maxWidth: "420px" } }, "幕布已拉开，发出第一句台词开始故事吧。");
  const noMatchPlaceholder = el("div", { class: "empty-state", hidden: true, style: { margin: "auto", maxWidth: "420px" } }, "无匹配消息");
  timelineList.append(emptyPlaceholder, noMatchPlaceholder);
  const inbox = createMentionInbox({
    viewport: timelineList,
    onCount: onMentionCount,
    jump(event) {
      setChannel(event.channel);
      searchFilter = searchInput.value = "";
      applySearchFilter();
      cancelAutoScroll();
      isNearBottom = false;
      return renderedEvents.get(String(event.id))?.node;
    },
  });
  stageHeader.lastElementChild.prepend(inbox.button);

  const jumpUnreadBadge = el("span", { class: "jump-unread-badge", hidden: true, "data-testid": "jump-unread-badge" }, "0");
  const jumpBottomBtn = el(
    "button",
    {
      type: "button",
      class: "jump-bottom-btn",
      hidden: true,
      "data-testid": "jump-to-bottom",
      onClick: () => scrollToBottom(true),
    },
    el("span", { "aria-hidden": "true" }, "↓"),
    el("span", null, "跳到最新"),
    jumpUnreadBadge
  );

  const timelineWrap = el("div", { class: "stage-timeline-wrap" }, timelineList, jumpBottomBtn);

  function distanceFromBottom() {
    return timelineList.scrollHeight - timelineList.scrollTop - timelineList.clientHeight;
  }

  function updateJumpButtonVisibility() {
    const dist = distanceFromBottom();
    if (scrollingToBottom) {
      if (dist <= NEAR_BOTTOM_THRESHOLD) {
        scrollingToBottom = false;
        if (scrollSettleTimer) {
          clearTimeout(scrollSettleTimer);
          scrollSettleTimer = null;
        }
      } else {
        isNearBottom = true;
        jumpBottomBtn.hidden = true;
        jumpUnreadBadge.hidden = true;
        return;
      }
    }
    isNearBottom = dist <= NEAR_BOTTOM_THRESHOLD;
    if (isNearBottom) {
      unreadWhileScrolledUp = 0;
    }
    const shouldShow = dist > JUMP_SHOW_THRESHOLD || unreadWhileScrolledUp > 0;
    jumpBottomBtn.hidden = !shouldShow;
    if (unreadWhileScrolledUp > 0) {
      jumpUnreadBadge.hidden = false;
      jumpUnreadBadge.textContent = `${unreadWhileScrolledUp} 条新消息`;
    } else {
      jumpUnreadBadge.hidden = true;
    }
  }

  function scrollToBottom(smooth = false) {
    unreadWhileScrolledUp = 0;
    isNearBottom = true;
    jumpBottomBtn.hidden = true;
    jumpUnreadBadge.hidden = true;
    if (scrollSettleTimer) {
      clearTimeout(scrollSettleTimer);
      scrollSettleTimer = null;
    }
    if (smooth && typeof timelineList.scrollTo === "function") {
      scrollingToBottom = true;
      timelineList.scrollTo({
        top: timelineList.scrollHeight,
        behavior: "smooth",
      });
      scrollSettleTimer = setTimeout(() => {
        scrollSettleTimer = null;
        scrollingToBottom = false;
        if (distanceFromBottom() > NEAR_BOTTOM_THRESHOLD) {
          timelineList.scrollTop = timelineList.scrollHeight;
        }
        updateJumpButtonVisibility();
      }, 450);
    } else {
      scrollingToBottom = false;
      timelineList.scrollTop = timelineList.scrollHeight;
      updateJumpButtonVisibility();
    }
  }

  const cancelAutoScroll = () => {
    if (scrollingToBottom) {
      scrollingToBottom = false;
      if (scrollSettleTimer) {
        clearTimeout(scrollSettleTimer);
        scrollSettleTimer = null;
      }
    }
  };
  timelineList.addEventListener("wheel", cancelAutoScroll, { passive: true });
  timelineList.addEventListener("touchstart", cancelAutoScroll, { passive: true });
  timelineList.addEventListener("scroll", () => {
    updateJumpButtonVisibility();
  }, { passive: true });

  const resizeObserver = typeof ResizeObserver !== "undefined"
    ? new ResizeObserver(() => {
        if (!currentView) return;
        if (isNearBottom) scrollToBottom(false);
        else updateJumpButtonVisibility();
      })
    : null;
  resizeObserver?.observe(timelineList);

  // 3. AI Draft Approval Dock
  const draftDock = el("div", { class: "draft-dock", hidden: true, "data-testid": "draft-dock" });

  // 4. Persistent IME-Safe Composer
  const modeIcBtn = el("button", {
    type: "button",
    class: "active",
    "data-testid": "composer-mode-ic",
    onClick: () => setChannel("ic"),
  }, "场内 IC");
  const modeOocBtn = el("button", {
    type: "button",
    "data-testid": "composer-mode-ooc",
    onClick: () => setChannel("ooc"),
  }, "场外 OOC");
  const channelSeg = el("div", { class: "segmented" }, modeIcBtn, modeOocBtn);

  const attachQueue = createAttachmentQueue({
    roomId,
    client: media,
    uploadFn: (file, { requestId, signal }) =>
      media.uploadRoomAttachment(resolveRoomId(), file, { requestId, signal }),
    canDiscard: (id, channel) => !pendingByChannel.get(channel)?.attachmentIds.includes(id),
    onChange: (_items, ch) => {
      if (ch === activeChannel) syncAttachmentUi();
    },
    onError: (msg) => {
      if (msg) toast(msg, "error");
    },
  });

  const attachBar = createComposerAttachmentsBar({
    queue: attachQueue,
    onOpenLightbox: (list, idx, btn) => openImageLightbox(list, idx, { triggerEl: btn }),
    testIdPrefix: "composer",
  });

  const attachBtn = el("button", {
    type: "button",
    class: "btn-ghost btn-sm composer-attach-btn",
    title: "添加图片（支持选图、粘贴截图或拖拽）",
    "data-testid": "composer-image-btn",
    onClick: () => mediaInputs.openPicker(),
  }, "🖼 图片");

  function openNpcManager(triggerEl) {
    if (!currentView) return;
    const canManage =
      isRoomWritable(currentView) &&
      currentView.kind !== "lounge" &&
      (hasPerm(currentView, "npc") || hasPerm(currentView, "combat"));
    activeNpcDialog = openNpcManagerDialog({
      roomId: resolveRoomId(),
      npcs: normalizeNpcIdentities(currentView),
      canManage,
      canManageCards: hasPerm(currentView, "cards"),
      client: media,
      triggerEl,
      onAuthInvalid,
      onSaveNpc: (payload) => act("npc.save", payload),
      onDeleteNpc: (npc) => act("npc.delete", { id: npc.id }),
      onSelectPortrayal: (npc) => {
        portrayalCtrl.setValue(encodePortrayalValue(npc));
        composerTextarea.focus();
      },
      onChanged: () => {
        onRefreshView?.();
      },
    });
  }

  const portrayalCtrl = createPortrayalControl({
    testIdPrefix: "composer",
    onManageNpcs: (btn) => openNpcManager(btn),
  });

  const mentionSelect = el(
    "select",
    { class: "composer-select-inline", "aria-label": "点名席位", "data-testid": "composer-mention-select" },
    el("option", { value: "" }, "@ 点名席位…")
  );

  mentionSelect.addEventListener("change", () => {
    const sid = mentionSelect.value;
    mentionSelect.value = "";
    if (sid) addMention(sid);
  });

  const mentionChipsWrap = el("div", { class: "mention-chips" });

  const quickDiceBtn = el("button", {
    type: "button",
    class: "btn-ghost btn-sm",
    "data-testid": "composer-quick-dice",
    onClick: () => {
      if (onOpenQuickDice) onOpenQuickDice();
    },
  }, "🎲 检定");

  const composerTextarea = el("textarea", {
    class: "composer-textarea",
    rows: compactComposer ? "1" : "2",
    maxlength: String(COMPOSER_MAX_LENGTH),
    placeholder: "输入场内描写或对话…（Enter 发送，Shift+Enter 换行）",
    "data-testid": "composer-input",
  });

  const sendBtn = el("button", {
    type: "button",
    class: "btn-room-accent composer-send-btn",
    "data-testid": "composer-send",
    onClick: () => submitMessage(),
  }, "发送");

  const noticeTextEl = el("span", null, "");
  const charCountEl = el("span", { class: "font-mono", hidden: true });
  const noticeBar = el("div", { class: "composer-notice" }, noticeTextEl, charCountEl);

  function updateCharCounter() {
    const len = composerTextarea.value.length;
    if (len === 0) {
      charCountEl.hidden = true;
      return;
    }
    charCountEl.hidden = false;
    charCountEl.textContent = `${len}/${COMPOSER_MAX_LENGTH}`;
    charCountEl.className = len >= 15000 ? "font-mono text-danger" : "font-mono";
  }

  const imeGuard = createImeGuard(composerTextarea);
  composerTextarea.addEventListener("input", () => {
    draftRevisionByChannel.set(activeChannel, (draftRevisionByChannel.get(activeChannel) || 0) + 1);
    saveStoredDraft(activeChannel, composerTextarea.value);
    updateCharCounter();
    autoResizeTextarea();
  });
  composerTextarea.addEventListener("keydown", (e) => {
    if (e.key === "Enter" && !e.shiftKey && !e.ctrlKey && !e.metaKey && !e.altKey && !imeGuard.isComposing(e)) {
      e.preventDefault();
      submitMessage();
    }
  });

  function autoResizeTextarea() {
    composerTextarea.style.height = "auto";
    composerTextarea.style.height = `${Math.min(160, Math.max(46, composerTextarea.scrollHeight))}px`;
  }

  const stageComposer = el(
    "div",
    { class: "stage-composer" },
    el(
      "div",
      { class: "composer-toolbar" },
      el("div", { class: "composer-toolbar-left" }, channelSeg, attachBtn, mentionSelect),
      el("div", { class: "composer-toolbar-right" }, quickDiceBtn)
    ),
    portrayalCtrl.el,
    mentionChipsWrap,
    attachBar.el,
    el("div", { class: "composer-input-row" }, composerTextarea, sendBtn),
    noticeBar
  );

  const mediaInputs = bindComposerMediaInputs({
    formEl: stageComposer,
    textareaEl: composerTextarea,
    dropZoneEl: stageComposer,
    queue: attachQueue,
    isDisabled: () => !isImageUploadAllowed() || sending,
    onError: (msg) => {
      if (msg) toast(msg, "error");
    },
  });

  function syncAttachmentUi() {
    const allowed = isImageUploadAllowed();
    attachBtn.hidden = !allowed;
    attachBtn.disabled = !allowed || sending;
    attachBar.sync(allowed ? attachQueue.getItems(activeChannel) : [], { disabled: !allowed || sending });
    const uploading = allowed && attachQueue.hasUploading(activeChannel);
    const hasErr = allowed && attachQueue.hasErrors(activeChannel);
    sendBtn.disabled = !composerWritable || sending || uploading || hasErr;
  }

  root.append(stageHeader, timelineWrap, draftDock, stageComposer);

  function renderMentionChips() {
    clear(mentionChipsWrap);
    if (!selectedMentions.length || !currentView) return;
    const seatMap = new Map((currentView.seats || []).map((s) => [s.id, s]));
    for (const sid of selectedMentions) {
      const seat = seatMap.get(sid);
      const label = seat ? seat.name : sid;
      mentionChipsWrap.appendChild(
        el(
          "span",
          { class: "mention-chip" },
          `@${label}`,
          el("button", {
            type: "button",
            "aria-label": `移除点名 ${label}`,
            onClick: () => {
              selectedMentions = selectedMentions.filter((x) => x !== sid);
              renderMentionChips();
            },
          }, "✕")
        )
      );
    }
  }

  function addMention(seatId) {
    if (!seatId || selectedMentions.includes(seatId)) return;
    selectedMentions.push(seatId);
    renderMentionChips();
    composerTextarea.focus();
  }

  function applySearchFilter() {
    let visibleCount = 0;
    for (const { node } of renderedEvents.values()) {
      if (!searchFilter) {
        node.hidden = false;
        visibleCount += 1;
      } else {
        const hay = (node.dataset.searchText || "").toLowerCase();
        const hit = hay.includes(searchFilter);
        node.hidden = !hit;
        if (hit) visibleCount += 1;
      }
    }
    noMatchPlaceholder.hidden = !(searchFilter && renderedEvents.size > 0 && visibleCount === 0);
  }

  function openEditEventModal(ev) {
    const input = el("textarea", { rows: "5", value: ev.text || "" });
    openModal({
      title: `修订消息 #${ev.id}`,
      buildBody: (body) => {
        body.append(
          el("label", { class: "field" }, el("span", { class: "field-label" }, "消息正文"), input)
        );
        setTimeout(() => input.focus(), 20);
      },
      buildFooter: (footer, close) => {
        footer.append(
          el("button", { type: "button", class: "btn-ghost", onClick: close }, "取消"),
          el("button", {
            type: "button",
            class: "btn-primary",
            onClick: async () => {
              try {
                await act("timeline.edit", { event: ev.id, text: input.value });
                toast("消息已修订", "ok");
                close();
              } catch (err) {
                toast(err.message || "修订失败", "error");
              }
            },
          }, "保存修订")
        );
      },
    });
  }

  let controlDialog;
  function openControlRequestModal() {
    if (!composerWritable || !activeChannel.startsWith("terminal/")) return;
    const seatId = activeChannel.slice("terminal/".length);
    const opSelect = el(
      "select",
      null,
      ["memory.list", "memory.read", "memory.write", "host.read", "host.write", "host.delete", "persona.rollback"].map(
        (o) => el("option", { value: o }, o)
      )
    );
    const pathInput = el("input", { type: "text", placeholder: "路径（可选，如 notes.md）" });
    const contentInput = el("textarea", { rows: "4", placeholder: "内容（写入操作时填写）" });
    const revInput = el("input", { type: "text", placeholder: "版本号（回滚/更新时可选）" });

    const dialog = openModal({
      title: "发送 AI 终端控制请求",
      onClose: () => { controlDialog = null; },
      buildBody: (body) => {
        body.append(
          el("label", { class: "field" }, el("span", { class: "field-label" }, "操作类型"), opSelect),
          el("label", { class: "field" }, el("span", { class: "field-label" }, "路径 (path)"), pathInput),
          el("label", { class: "field" }, el("span", { class: "field-label" }, "内容 (content)"), contentInput),
          el("label", { class: "field" }, el("span", { class: "field-label" }, "版本 (revision)"), revInput)
        );
      },
      buildFooter: (footer, close) => {
        footer.append(
          el("button", { type: "button", class: "btn-ghost", onClick: close }, "取消"),
          el("button", {
            type: "button",
            class: "btn-primary",
            onClick: async () => {
              const data = { seat: seatId, operation: opSelect.value };
              if (pathInput.value.trim()) data.path = pathInput.value.trim();
              if (contentInput.value) data.content = contentInput.value;
              if (revInput.value.trim()) data.revision = revInput.value.trim();
              try {
                await act("control.request", data);
                if (controlDialog !== dialog) return;
                toast("控制请求已发送至终端", "ok");
                close();
              } catch (err) {
                if (controlDialog === dialog) toast(err.message || "发送控制请求失败", "error");
              }
            },
          }, "提交请求")
        );
      },
    });
    controlDialog = dialog;
    controlDialog.channel = activeChannel;
  }

  function buildEventNode(ev) {
    const canManageChat = hasPerm(currentView, "chat") && isRoomWritable(currentView);
    const isTerminal = ev._isControl === true;
    const chType = isTerminal
      ? "terminal"
      : ev.channel === "system"
        ? "system"
        : ev.channel === "ooc"
          ? "ooc"
          : String(ev.channel || "").startsWith("dm/")
            ? "dm"
            : "ic";

    const card = el("article", {
      class: `msg-card channel-${chType}${ev.hidden ? " is-hidden" : ""}${ev.kind === "ai" ? " is-ai" : ""}`,
      dataset: { eventId: String(ev.id) },
      "data-testid": "timeline-message",
    });

    const speakerWrap = el("div", { class: "msg-speaker" });
    const metaWrap = el("div", { class: "msg-meta" });
    const bodyEl = el("div", { class: "msg-body" });
    const attachmentsHost = el("div", { class: "msg-attachments-host", hidden: true });

    card.append(el("div", { class: "msg-header" }, speakerWrap, metaWrap), bodyEl, attachmentsHost);
    populateEventNode(card, ev, canManageChat);
    return card;
  }

  function populateEventNode(card, ev, canManageChat) {
    const isTerminal = ev._isControl === true;
    const chType = isTerminal
      ? "terminal"
      : ev.channel === "system"
        ? "system"
        : ev.channel === "ooc"
          ? "ooc"
          : String(ev.channel || "").startsWith("dm/")
            ? "dm"
            : "ic";

    const showAvatar = !isTerminal && chType !== "system";
    card.className = `msg-card channel-${chType}${ev.hidden ? " is-hidden" : ""}${ev.kind === "ai" ? " is-ai" : ""}${showAvatar ? " has-avatar" : ""}`;
    const [header, bodyEl, attachmentsHost] = card.children;
    const [speakerWrap, metaWrap] = header.children;
    clear(speakerWrap);
    clear(metaWrap);
    if (attachmentsHost) {
      clear(attachmentsHost);
      attachmentsHost.hidden = true;
    }

    if (isTerminal) {
      const isChatMessage = ev.operation === "message" || (!ev.operation && ev.name);
      const seat = ev.speaker ? (currentView?.seats || []).find((s) => s.id === ev.speaker) : null;
      const senderName = ev.name || seat?.name || ev.actor || "终端";
      const titleText = isChatMessage ? senderName : `⌘ ${ev.operation}`;
      appendChildren(speakerWrap, [
        el("span", { class: "msg-identity" }, titleText),
        isChatMessage && seat?.kind === "ai" ? el("span", { class: "badge badge-accent" }, "AI") : null,
        isChatMessage && ev.speaker === currentView?.me?.id ? el("span", { class: "badge badge-ok" }, "我") : null,
        !isChatMessage && ev.name ? el("span", { class: "msg-seat-sub" }, ev.name) : null,
        !isChatMessage && ev.status ? el("span", { class: "badge" }, ev.status) : null,
        ev.path ? el("span", { class: "msg-seat-sub font-mono" }, ev.path) : null,
      ]);
      metaWrap.append(el("span", { class: "msg-time" }, ev.at ? formatTime(ev.at) : ""));
      const parts = [];
      if (ev.text) parts.push(ev.text);
      if (ev.content) parts.push(ev.content);
      if (ev.result !== undefined && ev.result !== null) {
        parts.push(typeof ev.result === "string" ? ev.result : JSON.stringify(ev.result, null, 2));
      }
      bodyEl.hidden = false;
      bodyEl.textContent = parts.join("\n") || "（无正文）";
      card.dataset.searchText = `${titleText} ${ev.name || ""} ${bodyEl.textContent}`;
      return;
    }

    const hostLabel = ev.portrayal === "host" && ev.identity === "主持 · " + ev.name;
    const identity = compactComposer && hostLabel ? ev.name : ev.identity || ev.name || (chType === "system" ? "系统" : "未知席位");
    if (showAvatar) {
      const avatarKind = ev.portrayal === "npc" ? "npc" : ev.kind === "ai" ? "ai" : "human";
      // Strictly render the immutable snapshot `ev.avatar` recorded at send time
      speakerWrap.append(
        createAvatarNode({
          url: ev.avatar || null,
          name: identity,
          fallbackText: identity,
          kind: avatarKind,
          size: "sm",
          className: "msg-avatar",
          testId: "msg-avatar",
        })
      );
    }
    speakerWrap.append(el("span", { class: "msg-identity" }, identity));
    decorateMention(card, speakerWrap, ev);

    if (ev.name && ev.name !== identity) {
      speakerWrap.append(el("span", { class: "msg-seat-sub" }, `(${ev.name})`));
    }
    if (ev.kind === "ai") {
      speakerWrap.append(el("span", { class: "badge badge-accent" }, "AI"));
    }
    if (ev.portrayal && ev.portrayal !== "persona" && PORTRAYAL_LABELS[ev.portrayal]) {
      const player = ev.portrayal === "character" && currentView?.ruleset !== "coc";
      speakerWrap.append(el("span", { class: "badge" }, player ? "角色" : PORTRAYAL_LABELS[ev.portrayal]));
    }
    if (ev.knowers && Array.isArray(ev.knowers) && ev.knowers.length) {
      speakerWrap.append(el("span", { class: "badge badge-dm" }, "限定知情"));
    }
    if (ev.version > 1) {
      speakerWrap.append(el("span", { class: "badge" }, `已修订 v${ev.version}`));
    }

    if (canManageChat && chType !== "system" && typeof ev.id === "number") {
      const actions = el("div", { class: "msg-actions" });
      if (!ev.hidden) {
        actions.append(
          el("button", {
            type: "button",
            class: "btn-ghost btn-xs",
            onClick: () => openEditEventModal(ev),
          }, "编辑"),
          el("button", {
            type: "button",
            class: "btn-ghost btn-xs",
            onClick: async () => {
              try {
                await act("timeline.edit", { event: ev.id, hide: true });
                toast("已隐藏该消息", "info");
              } catch (err) {
                toast(err.message || "隐藏失败", "error");
              }
            },
          }, "隐藏")
        );
      } else {
        actions.append(
          el("button", {
            type: "button",
            class: "btn-soft btn-xs",
            onClick: async () => {
              try {
                await act("timeline.edit", { event: ev.id, restore: true });
                toast("已恢复上一版", "ok");
              } catch (err) {
                toast(err.message || "恢复失败", "error");
              }
            },
          }, "恢复")
        );
      }
      metaWrap.append(actions);
    }

    metaWrap.append(el("span", { class: "msg-time" }, formatTime(ev.at)));

    let attNames = "";
    if (ev.hidden) {
      bodyEl.hidden = false;
      bodyEl.textContent = "（此消息已被主持隐藏）";
    } else {
      const text = ev.text || "";
      const attGrid = renderMessageAttachments(ev.attachments, {
        onOpenLightbox: (list, idx, btn) => openImageLightbox(list, idx, { triggerEl: btn }),
        onImageLoad: () => {
          if (isNearBottom) scrollToBottom(false);
        },
      });
      bodyEl.textContent = text;
      bodyEl.hidden = !text && Boolean(attGrid);
      if (attGrid && attachmentsHost) {
        attachmentsHost.append(attGrid);
        attachmentsHost.hidden = false;
        attNames = (ev.attachments || []).map((a) => a?.name || "").filter(Boolean).join(" ");
      }
    }
    card.dataset.searchText = `${identity} ${ev.name || ""} ${bodyEl.textContent} ${attNames}`;
  }

  function getVisibleItemsForActiveChannel(view) {
    if (!view) return [];
    if (activeChannel.startsWith("terminal/")) {
      const seatId = activeChannel.slice("terminal/".length);
      const controls = (view.controls || []).filter((c) => c.seat === seatId || c.channel === activeChannel);
      return controls.map((c, idx) => ({
        ...c,
        id: c.id || `ctrl-${idx}`,
        _isControl: true,
      }));
    }
    const events = view.events || [];
    if (activeChannel === "ic") {
      return events.filter((ev) => ev.channel === "ic" || ev.channel === "system" || !ev.channel);
    }
    if (activeChannel === "ooc") {
      return events.filter((ev) => ev.channel === "ooc");
    }
    return events.filter((ev) => ev.channel === activeChannel);
  }

  function formatDraftChannel(channel, view) {
    if (!channel || channel === "ic") return "场内 IC";
    if (channel === "ooc") return "场外 OOC";
    if (channel.startsWith("dm/")) {
      const tid = channel.slice(3);
      const thread = (view?.threads || []).find((t) => t.id === tid);
      return `私聊 · ${thread?.name || "密谈"}`;
    }
    return channel;
  }

  function renderDrafts(view) {
    const drafts = Array.isArray(view?.drafts) ? view.drafts : [];
    draftDock.hidden = drafts.length === 0;
    const activeIds = new Set(drafts.map((d) => d.id));

    for (const [id, entry] of renderedDrafts.entries()) {
      if (!activeIds.has(id)) {
        entry.node.remove();
        renderedDrafts.delete(id);
      }
    }

    for (const draft of drafts) {
      if (renderedDrafts.has(draft.id)) {
        const entry = renderedDrafts.get(draft.id);
        if (entry.channelBadge) entry.channelBadge.textContent = formatDraftChannel(draft.channel, view);
        continue;
      }
      const textarea = el("textarea", { rows: "2", value: draft.text || "", style: { fontSize: "13px" } });
      let inFlight = false;
      const approveBtn = el("button", { type: "button", class: "btn-primary btn-sm" }, "批准发送");
      const rejectBtn = el("button", { type: "button", class: "btn-danger btn-sm" }, "驳回");
      const setBusy = (busy) => {
        inFlight = busy;
        approveBtn.disabled = busy;
        rejectBtn.disabled = busy;
        textarea.disabled = busy;
      };
      approveBtn.addEventListener("click", async () => {
        if (inFlight) return;
        setBusy(true);
        try {
          await act("ai.draft", { id: draft.id, approve: true, text: textarea.value });
          toast("已批准 AI 草稿发言", "ok");
        } catch (err) {
          toast(err.message || "审批失败", "error");
          setBusy(false);
        }
      });
      rejectBtn.addEventListener("click", async () => {
        if (inFlight) return;
        setBusy(true);
        try {
          await act("ai.draft", { id: draft.id, approve: false });
          toast("已驳回草稿", "info");
        } catch (err) {
          toast(err.message || "驳回失败", "error");
          setBusy(false);
        }
      });

      const intentsText = Array.isArray(draft.intents) && draft.intents.length
        ? `意图：${draft.intents.join(", ")}`
        : "";
      const channelBadge = el("span", { class: "badge" }, formatDraftChannel(draft.channel, view));

      const card = el(
        "div",
        { class: "draft-card" },
        el(
          "div",
          { style: { display: "flex", alignItems: "center", justifyContent: "space-between", gap: "8px", flexWrap: "wrap" } },
          el(
            "div",
            { style: { display: "flex", alignItems: "center", gap: "7px", flexWrap: "wrap" } },
            el("span", { class: "badge badge-warn" }, "待审草稿"),
            el("strong", { style: { fontSize: "13px" } }, draft.name || draft.seat),
            channelBadge,
            intentsText ? el("span", { class: "field-hint font-mono" }, intentsText) : null
          ),
          el("div", { style: { display: "flex", gap: "6px" } }, rejectBtn, approveBtn)
        ),
        textarea
      );
      draftDock.appendChild(card);
      renderedDrafts.set(draft.id, { node: card, textarea, channelBadge });
    }
  }

  function updateComposerChrome(view) {
    if (!view) return;
    const isMainStage = activeChannel === "ic" || activeChannel === "ooc";
    channelSeg.hidden = compactComposer || !isMainStage || view.kind === "lounge";
    modeIcBtn.classList.toggle("active", activeChannel === "ic");
    modeOocBtn.classList.toggle("active", activeChannel === "ooc");

    // Mention dropdown (preserve)
    const seats = (view.seats || []).filter((s) => s.id !== view.me?.id);
    const seatSig = seats.map((s) => `${s.id}:${s.name}`).join("|");
    if (mentionSelect.dataset.sig !== seatSig) {
      mentionSelect.dataset.sig = seatSig;
      clear(mentionSelect);
      mentionSelect.appendChild(el("option", { value: "" }, "@ 点名席位…"));
      for (const s of seats) {
        mentionSelect.appendChild(el("option", { value: s.id }, `@${s.name}${s.kind === "ai" ? " (AI)" : ""}`));
      }
    }
    mentionSelect.hidden = activeChannel.startsWith("terminal/");
    renderMentionChips();

    // Determine write permission in active channel
    const me = view.me;
    let writable = true;
    let reason = "";
    if (view.siteArchived) {
      writable = false;
      reason = "该房间已被站点管理员封存，当前仅可查阅与导出战报。";
    } else if (activeChannel === "ic") {
      if (view.kind === "lounge") {
        writable = false;
        reason = "公共闲聊室仅支持场外发言与私聊。";
      } else if (view.archived) {
        writable = false;
        reason = "战役已结团封存，场内频道已关闭；仍可在场外或私聊继续交流。";
      } else if (me?.role === "observer") {
        writable = false;
        reason = "旁观席位仅可在场外 (OOC) 发言。";
      }
    } else if (activeChannel.startsWith("dm/")) {
      const thread = (view.threads || []).find((t) => `dm/${t.id}` === activeChannel);
      const isMember = thread && Array.isArray(thread.members) && thread.members.includes(me?.id);
      if (me?.role === "observer") {
        writable = false;
        reason = "旁观席位不可写入私聊。";
      } else if (!isMember && view.settings?.listen !== "intervene") {
        writable = false;
        reason = "你当前正以监听权限旁听此私聊（只读）。";
      }
    } else if (activeChannel.startsWith("terminal/")) {
      const seat = view.seats.find(s => activeChannel === "terminal/" + s.id);
      if (!seat || seat.admin !== view.me.owner || seat.status === "standby") {
        writable = false;
        reason = "此 AI 暂未连接本桌，只能查阅终端记录。";
      }
    }
    terminalReqBtn.hidden = !writable || !activeChannel.startsWith("terminal/");
    if (controlDialog && (!writable || activeChannel !== controlDialog.channel)) controlDialog.close();

    // NPC portrayal control: sync after channel `writable` is known so read-only
    // listening hosts in DM threads do not see an interactive portrayal bar.
    // During combat IC, ONLY allow active proxySpeaker (prevents 403).
    const inCombat = view.game?.mode === "combat";
    const proxy = view.game?.proxy;
    const proxiedUnit = (inCombat && proxy && proxy.seat === view.me?.id)
      ? (view.game?.initiative || []).find((u) => u.id === proxy.unit && !u.hidden)
      : null;
    const canPortrayChannel = activeChannel === "ic" || activeChannel.startsWith("dm/");
    const canNpcPerm =
      isRoomWritable(view) &&
      view.kind !== "lounge" &&
      (hasPerm(view, "npc") || hasPerm(view, "combat"));
    const allNpcIdentities = normalizeNpcIdentities(view);

    if (activeChannel === "ic" && inCombat) {
      const proxyCard = proxiedUnit?.card
        ? (view.game?.cards || []).find((c) => c.id === proxiedUnit.card)
        : null;
      portrayalCtrl.sync({
        view,
        me: view.me,
        npcIdentities: proxiedUnit ? allNpcIdentities : [],
        combatProxy: proxiedUnit
          ? {
              name: proxiedUnit.name,
              cardId: proxiedUnit.card || null,
              avatar: proxyCard?.avatar || null,
            }
          : null,
        canManageNpcs: canNpcPerm,
        visible: writable && Boolean(proxiedUnit),
      });
    } else {
      portrayalCtrl.sync({
        view,
        me: view.me,
        npcIdentities: canNpcPerm ? allNpcIdentities : [],
        combatProxy: null,
        canManageNpcs: canNpcPerm,
        visible: writable && canPortrayChannel && canNpcPerm,
      });
    }

    composerWritable = writable;
    composerTextarea.disabled = !writable;
    syncAttachmentUi();
    if (!writable) {
      composerTextarea.placeholder = reason;
    } else if (activeChannel === "ic") {
      composerTextarea.placeholder = compactComposer ? "写下行动或台词…" : "输入场内叙事或台词…（Enter 发送，Shift+Enter 换行）";
    } else if (activeChannel === "ooc") {
      composerTextarea.placeholder = "输入场外讨论 (OOC)…";
    } else if (activeChannel.startsWith("dm/")) {
      composerTextarea.placeholder = "发送私聊消息…";
    } else {
      composerTextarea.placeholder = "向 AI 终端发送指令消息…";
    }

    noticeTextEl.textContent = writable
      ? (view.settings?.frozen
          ? "⏸ 当前房间 AI 响应已冻结（KP 可在团务设置解除）"
          : activeChannel === "ooc"
            ? "场外闲聊不会打断主舞台 AI 思考；@点名 思考中的 AI 将在其当前回复完成后排队响应"
            : compactComposer ? "" : "Enter 发送 · Shift+Enter 换行 · 支持中文输入法")
      : reason;
    updateCharCounter();
  }

  function updateStageHeader(view) {
    if (activeChannel === "ic") {
      channelDot.className = "channel-dot ic";
      channelTitleEl.textContent = "剧场主频 · IC";
      channelDescEl.textContent = "场内故事、检定与系统裁决";
    } else if (activeChannel === "ooc") {
      channelDot.className = "channel-dot ooc";
      channelTitleEl.textContent = "场外讨论 · OOC";
      channelDescEl.textContent = "玩家与主持的场外交流";
    } else if (activeChannel.startsWith("dm/")) {
      const tid = activeChannel.slice(3);
      const thread = (view?.threads || []).find((t) => t.id === tid);
      const seatMap = new Map((view?.seats || []).map((s) => [s.id, s.name]));
      const membersText = (thread?.members || []).map((id) => seatMap.get(id) || id).join("、");
      channelDot.className = "channel-dot dm";
      channelTitleEl.textContent = `私聊 · ${thread?.name || "密谈"}`;
      channelDescEl.textContent = membersText ? `成员：${membersText}` : "";
    } else if (activeChannel.startsWith("terminal/")) {
      const sid = activeChannel.slice("terminal/".length);
      const seat = (view?.seats || []).find((s) => s.id === sid);
      channelDot.className = "channel-dot terminal";
      channelTitleEl.textContent = `AI 终端 · ${seat?.name || sid}`;
      channelDescEl.textContent = "仅当前 AI 与其席位管理员可见（约保留 1 小时）";
    }

    // Live AI thinking strip
    const thinkingSeats = (view?.seats || []).filter(isSeatThinking);
    if (thinkingSeats.length > 0) {
      thinkingStrip.hidden = false;
      thinkingNamesEl.textContent = `${thinkingSeats.map((s) => s.name).join("、")} 正在思考`;
    } else {
      thinkingStrip.hidden = true;
    }
  }

  function syncMessages(view, forceScrollBottom = false) {
    const items = getVisibleItemsForActiveChannel(view);
    const wasNearBottom = forceScrollBottom || isNearBottom;
    const canManageChat = hasPerm(view, "chat") && isRoomWritable(view);
    const nextKeySet = new Set(items.map((it) => String(it.id)));

    // Remove stale items no longer in projection (e.g. switched channel or permission change)
    for (const [key, entry] of renderedEvents.entries()) {
      if (!nextKeySet.has(key)) {
        entry.node.remove();
        renderedEvents.delete(key);
      }
    }

    emptyPlaceholder.hidden = items.length > 0;
    let newlyAppendedCount = 0;

    for (const item of items) {
      const key = String(item.id);
      const digest = item._isControl
        ? `ctrl|${item.status || ""}|${item.text || ""}|${item.content || ""}|${JSON.stringify(item.result ?? "")}`
        : `${item.version || 1}|${item.hidden ? 1 : 0}|${item.text || ""}|${item.identity || ""}|${item.name || ""}|${item.portrayal || ""}|${canManageChat ? 1 : 0}|${buildEventMediaSignature(item)}`;

      const existing = renderedEvents.get(key);
      if (existing) {
        if (existing.digest !== digest) {
          populateEventNode(existing.node, item, canManageChat);
          existing.digest = digest;
        }
      } else {
        const node = buildEventNode(item);
        timelineList.appendChild(node);
        renderedEvents.set(key, { node, digest });
        if (typeof item.id === "number" && item.id > lastSeenMaxId) {
          newlyAppendedCount += 1;
        } else if (item._isControl) {
          newlyAppendedCount += 1;
        }
      }
    }

    const numericIds = items.filter((i) => typeof i.id === "number").map((i) => i.id);
    if (numericIds.length) {
      lastSeenMaxId = Math.max(lastSeenMaxId, ...numericIds);
    }

    applySearchFilter();

    if (wasNearBottom) {
      scrollToBottom(false);
    } else if (newlyAppendedCount > 0) {
      unreadWhileScrolledUp += newlyAppendedCount;
      updateJumpButtonVisibility();
    } else {
      updateJumpButtonVisibility();
    }
  }

  async function submitMessage() {
    if (sending || !currentView || !composerWritable) return;
    const channel = activeChannel;
    const canAttach = isImageUploadAllowed();
    if (canAttach && attachQueue.hasUploading(channel)) {
      toast("图片仍在上传中，请等待上传完成后发送", "info");
      return;
    }
    if (canAttach && attachQueue.hasErrors(channel)) {
      toast("有图片上传失败，请重试或移除失败图片后再发送", "error");
      return;
    }

    const text = composerTextarea.value.trim();
    const attachmentIds = canAttach ? attachQueue.getReadyAttachmentIds(channel) : [];
    if (!text && attachmentIds.length === 0) return;

    const draftRevision = draftRevisionByChannel.get(channel) || 0;
    sending = true;
    syncAttachmentUi();
    const data = { channel, text };
    if (attachmentIds.length > 0) {
      data.attachments = attachmentIds;
    }
    if ((channel === "ic" || channel.startsWith("dm/")) && !portrayalCtrl.el.hidden) {
      Object.assign(data, portrayalCtrl.getPayload());
    }
    if (!channel.startsWith("terminal/") && selectedMentions.length > 0) {
      data.mentions = [...selectedMentions];
    }

    const signature = buildChatIdempotencyKey({
      channel,
      text,
      attachments: attachmentIds,
      as: data.as || "",
      asNpc: data.asNpc || "",
      mentions: data.mentions || [],
    });
    let attempt = pendingByChannel.get(channel);
    if (attempt?.signature !== signature) {
      attempt = { signature, id: uid("chat"), attachmentIds };
      pendingByChannel.set(channel, attempt);
    }
    try {
      const response = await act("chat.send", data, attempt.id);
      if (destroyed) return;
      const delivery = mentionNotice(response, currentView?.seats);
      if (delivery && activeChannel === channel && composerTextarea.isConnected) toast(delivery, "info", 6000);
      if (pendingByChannel.get(channel) === attempt) {
        pendingByChannel.delete(channel);
        const draftChanged = (draftRevisionByChannel.get(channel) || 0) !== draftRevision;
        if (!draftChanged) saveStoredDraft(channel, "");
        if (attachmentIds.length) attachQueue.clearChannel(channel);
        if (activeChannel === channel) {
          if (!draftChanged) {
            composerTextarea.value = "";
            updateCharCounter();
            autoResizeTextarea();
          }
          selectedMentions = [];
          mentionSelect.value = "";
          renderMentionChips();
          scrollToBottom(true);
        }
      }
    } catch (err) {
      if (destroyed) return;
      if (err.status >= 400 && err.status < 500 && err.status !== 408 && pendingByChannel.get(channel) === attempt) {
        pendingByChannel.delete(channel);
      }
      // Keep textarea text and uploaded attachments intact on send failure for safe retry
      toast(err.message || "发送失败，已保留当前输入内容，可直接重试", "error");
    } finally {
      sending = false;
      if (!destroyed) {
        updateComposerChrome(currentView);
        if (activeChannel === channel && document.activeElement === sendBtn) composerTextarea.focus();
      }
    }
  }

  function setChannel(nextChannel) {
    if (activeChannel === nextChannel) return;
    saveStoredDraft(activeChannel, composerTextarea.value);
    activeChannel = nextChannel;
    portrayalCtrl.resetToSelf();
    attachQueue.setChannel(activeChannel);
    searchFilter = "";
    searchInput.value = "";
    searchOpen = false;
    searchInput.hidden = true;
    noMatchPlaceholder.hidden = true;
    selectedMentions = [];
    mentionSelect.value = "";
    renderMentionChips();
    composerTextarea.value = loadStoredDraft(activeChannel);
    updateCharCounter();
    autoResizeTextarea();
    unreadWhileScrolledUp = 0;
    lastSeenMaxId = 0;
    for (const { node } of renderedEvents.values()) node.remove();
    renderedEvents.clear();
    if (currentView) {
      updateStageHeader(currentView);
      updateComposerChrome(currentView);
      syncMessages(currentView, true);
    } else {
      syncAttachmentUi();
    }
    inbox.checkVisible();
    if (onChannelChange) onChannelChange(activeChannel);
  }

  return {
    el: root,
    getChannel: () => activeChannel,
    setChannel,
    addMention,
    scrollToBottom,
    checkMentions: inbox.checkVisible,
    resize() {
      if (!currentView) return;
      if (isNearBottom) scrollToBottom(false);
      else updateJumpButtonVisibility();
    },
    destroy() {
      destroyed = true;
      inbox.destroy();
      resizeObserver?.disconnect();
      if (scrollSettleTimer) {
        clearTimeout(scrollSettleTimer);
        scrollSettleTimer = null;
      }
      if (activeNpcDialog?.dialog?.open) {
        try { activeNpcDialog.dialog.close(); } catch {}
      }
      activeNpcDialog = null;
      attachQueue.destroy();
      mediaInputs.destroy();
      attachBar.destroy();
    },
    update(view) {
      const isFirstLoad = currentView === null;
      currentView = view;

      // In lounge rooms, default main stage to OOC
      if (isFirstLoad && view.kind === "lounge" && activeChannel === "ic") {
        activeChannel = "ooc";
        attachQueue.setChannel("ooc");
      }
      if (isFirstLoad) {
        const restored = loadStoredDraft(activeChannel);
        if (restored && !composerTextarea.value) {
          composerTextarea.value = restored;
          updateCharCounter();
          autoResizeTextarea();
        }
      }
      const allowed = new Set(["ic", "ooc", ...(view.threads || []).map(thread => "dm/" + thread.id)]);
      for (const seat of view.seats || []) {
        if (seat.kind === "ai" && seat.admin === view.me?.owner) allowed.add("terminal/" + seat.id);
      }
      if (!allowed.has(activeChannel)) {
        setChannel(view.kind === "lounge" ? "ooc" : "ic");
      }
      for (const channel of new Set([...draftByChannel.keys(), ...pendingByChannel.keys()])) {
        if (allowed.has(channel)) continue;
        saveStoredDraft(channel, "");
        draftRevisionByChannel.delete(channel);
        pendingByChannel.delete(channel);
        attachQueue.clearChannel(channel);
      }
      if (activeNpcDialog?.dialog?.open) {
        activeNpcDialog.updateNpcs(normalizeNpcIdentities(view));
      }

      updateStageHeader(view);
      updateComposerChrome(view);
      renderDrafts(view);
      syncMessages(view, isFirstLoad);
      inbox.update(view);
    },
  };
}

export { createStageTimeline as createTimeline };
