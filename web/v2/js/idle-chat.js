/**
 * Loreport V2 — Dedicated Left-Side Multi-Agent-Safe Idle Chat ("闲聊")
 * Docked inside the Left Rail so players can chat freely while multiple AI
 * agents are thinking on the main stage without disturbing AI generation.
 */

import { isSeatThinking } from "./contract.js";
import { mentionNotice } from "/agents.js";
import { createImeGuard, el, formatShortTime, toast, uid } from "./dom.js";

export function createIdleChatDock({ act, onOpenFullOoc }) {
  let currentView = null;
  let collapsed = false;
  let sending = false;
  let pendingActionId = null;
  let isNearBottom = true;

  const rendered = new Map(); // eventId -> { node, digest }

  const collapseBtn = el("button", {
    type: "button",
    class: "btn-ghost btn-xs",
    title: "折叠或展开左侧闲聊",
    "data-testid": "idle-chat-toggle",
    onClick: () => {
      collapsed = !collapsed;
      dock.classList.toggle("collapsed", collapsed);
      aiBanner.hidden = collapsed || !hasThinkingAI();
      feed.hidden = collapsed;
      form.hidden = collapsed;
      collapseBtn.textContent = collapsed ? "展开" : "收起";
    },
  }, "收起");

  const openFullBtn = el("button", {
    type: "button",
    class: "btn-ghost btn-xs",
    title: "在主窗口打开完整场外频道",
    onClick: () => {
      if (onOpenFullOoc) onOpenFullOoc();
    },
  }, "⤢");

  const header = el(
    "div",
    { class: "idle-chat-header" },
    el("span", { class: "idle-chat-title" }, "☕ 团友闲聊"),
    el("div", { style: { display: "flex", gap: "3px" } }, openFullBtn, collapseBtn)
  );

  const aiBannerText = el("span", { class: "truncate" }, "");
  const aiBanner = el(
    "div",
    { class: "idle-chat-ai-banner", hidden: true, "data-testid": "idle-chat-ai-banner" },
    el("span", { class: "thinking-dots", "aria-hidden": "true" }, el("span"), el("span"), el("span")),
    aiBannerText
  );

  const feed = el("div", {
    class: "idle-chat-feed",
    role: "log",
    "aria-live": "polite",
    "data-testid": "idle-chat-feed",
  });

  const emptyNote = el("div", { class: "field-hint", style: { textAlign: "center", padding: "14px 6px" } }, "等待 AI 思考时，可随时在此闲聊（不打断主舞台）");
  feed.appendChild(emptyNote);

  feed.addEventListener("scroll", () => {
    isNearBottom = (feed.scrollHeight - feed.scrollTop - feed.clientHeight) <= 48;
  }, { passive: true });

  const input = el("textarea", {
    class: "idle-chat-input",
    rows: "1",
    maxlength: "16000",
    placeholder: "说点场外闲聊…",
    "data-testid": "idle-chat-input",
  });

  const sendBtn = el("button", {
    type: "submit",
    class: "btn-soft btn-sm",
    style: { height: "36px", flexShrink: "0" },
    "data-testid": "idle-chat-send",
  }, "发送");

  const imeGuard = createImeGuard(input);
  input.addEventListener("input", () => { pendingActionId = null; });
  input.addEventListener("keydown", (e) => {
    if (e.key === "Enter" && !e.shiftKey && !e.ctrlKey && !e.metaKey && !e.altKey && !imeGuard.isComposing(e)) {
      e.preventDefault();
      submitIdle();
    }
  });

  const form = el(
    "form",
    {
      class: "idle-chat-form",
      onSubmit: (e) => {
        e.preventDefault();
        submitIdle();
      },
    },
    input,
    sendBtn
  );

  const dock = el(
    "section",
    { class: "idle-chat-dock", "aria-label": "左侧团友闲聊", "data-testid": "idle-chat-dock" },
    header,
    aiBanner,
    feed,
    form
  );

  function hasThinkingAI() {
    return (currentView?.seats || []).some(isSeatThinking);
  }

  function extractIdleEvents(view) {
    // Uses room OOC events by default; cleanly swappable once backend-core posts contract
    return (view?.events || []).filter((ev) => ev.channel === "ooc" && !ev.hidden);
  }

  async function submitIdle() {
    if (sending || !currentView || currentView.siteArchived) return;
    const text = input.value.trim();
    if (!text) return;

    sending = true;
    sendBtn.disabled = true;
    if (!pendingActionId) pendingActionId = uid("idle");
    const sentId = pendingActionId;

    try {
      const response = await act("chat.send", { channel: "ooc", text }, sentId);
      const delivery = mentionNotice(response, currentView?.seats);
      if (delivery && input.isConnected) toast(delivery, "info", 6000);
      if (pendingActionId === sentId) {
        pendingActionId = null;
        input.value = "";
      }
      isNearBottom = true;
    } catch (err) {
      if (err.status >= 400 && err.status < 500) pendingActionId = null;
      toast(err.message || "闲聊发送失败", "error");
    } finally {
      sending = false;
      sendBtn.disabled = Boolean(currentView?.siteArchived);
      if (document.activeElement === sendBtn) input.focus();
    }
  }

  return {
    el: dock,
    update(view) {
      currentView = view;

      const thinking = (view?.seats || []).filter(isSeatThinking);
      if (thinking.length > 0) {
        const names = thinking.map((s) => s.name).join("、");
        aiBannerText.textContent = `${names} 正在主舞台思考 · 闲聊不会打断推理`;
        aiBanner.hidden = collapsed;
      } else {
        aiBanner.hidden = true;
      }

      const disabled = Boolean(view?.siteArchived);
      input.disabled = disabled;
      sendBtn.disabled = disabled || sending;
      input.placeholder = disabled ? "房间已封存" : "说点场外闲聊…";

      const items = extractIdleEvents(view);
      emptyNote.hidden = items.length > 0;
      const keepKeys = new Set(items.map((i) => String(i.id)));

      for (const [k, entry] of rendered.entries()) {
        if (!keepKeys.has(k)) {
          entry.node.remove();
          rendered.delete(k);
        }
      }

      const shouldAutoScroll = isNearBottom;
      for (const ev of items) {
        const key = String(ev.id);
        const digest = `${ev.version || 1}|${ev.text || ""}|${ev.identity || ev.name || ""}`;
        const existing = rendered.get(key);
        if (existing) {
          if (existing.digest !== digest) {
            existing.body.textContent = ev.text || "";
            existing.digest = digest;
          }
        } else {
          const body = el("div", { class: "idle-msg-body" }, ev.text || "");
          const node = el(
            "div",
            { class: "idle-msg", "data-testid": "idle-chat-message" },
            el(
              "div",
              { class: "idle-msg-head" },
              el("span", { class: "idle-msg-author" }, ev.identity || ev.name || "成员"),
              el("span", { class: "idle-msg-time" }, formatShortTime(ev.at))
            ),
            body
          );
          feed.appendChild(node);
          rendered.set(key, { node, body, digest });
        }
      }

      if (shouldAutoScroll) {
        feed.scrollTop = feed.scrollHeight;
      }
    },
  };
}
