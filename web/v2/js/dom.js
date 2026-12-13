/**
 * Loreport V2 — Safe DOM Builders, Formatting, Toasts & Modal Manager
 * All text content uses textContent/createTextNode (never raw innerHTML for data).
 */

import { agentAddress, agentInstructions, legacyAiSeatNote, legacyModelInstructions, wakeInstructions } from "/agents.js";

export function el(tag, props = null, ...children) {
  const node = document.createElement(tag);
  if (props) {
    for (const [key, value] of Object.entries(props)) {
      if (value === undefined || value === null || value === false) continue;
      if (key === "class" || key === "className") {
        node.className = String(value);
      } else if (key === "dataset" && typeof value === "object") {
        for (const [dk, dv] of Object.entries(value)) {
          if (dv !== undefined && dv !== null) node.dataset[dk] = String(dv);
        }
      } else if (key === "style" && typeof value === "object") {
        Object.assign(node.style, value);
      } else if (key.startsWith("on") && typeof value === "function") {
        node.addEventListener(key.slice(2).toLowerCase(), value);
      } else if (key === "value" && ("value" in node)) {
        node.value = String(value);
      } else if (key === "checked" && ("checked" in node)) {
        node.checked = Boolean(value);
      } else if (key === "disabled" || key === "hidden" || key === "readOnly" || key === "required" || key === "selected") {
        node[key] = Boolean(value);
      } else if (key === "text") {
        node.textContent = String(value);
      } else {
        node.setAttribute(key, value === true ? "" : String(value));
      }
    }
  }
  appendChildren(node, children);
  return node;
}

export function appendChildren(parent, children) {
  for (const child of children) {
    if (child === undefined || child === null || child === false) continue;
    if (Array.isArray(child)) {
      appendChildren(parent, child);
    } else if (child instanceof Node) {
      parent.appendChild(child);
    } else {
      parent.appendChild(document.createTextNode(String(child)));
    }
  }
}

export function clear(node) {
  while (node.firstChild) node.removeChild(node.firstChild);
  return node;
}

export function uid(prefix = "act") {
  if (typeof crypto !== "undefined" && typeof crypto.randomUUID === "function") {
    return `${prefix}-${crypto.randomUUID()}`;
  }
  const rand = Math.random().toString(36).slice(2, 10);
  return `${prefix}-${Date.now().toString(36)}-${rand}-${Math.random().toString(36).slice(2, 8)}`;
}

export function formatTime(ms) {
  if (!ms) return "";
  const d = new Date(ms);
  const hh = String(d.getHours()).padStart(2, "0");
  const mm = String(d.getMinutes()).padStart(2, "0");
  const ss = String(d.getSeconds()).padStart(2, "0");
  return `${hh}:${mm}:${ss}`;
}

export function formatShortTime(ms) {
  if (!ms) return "";
  const d = new Date(ms);
  const hh = String(d.getHours()).padStart(2, "0");
  const mm = String(d.getMinutes()).padStart(2, "0");
  return `${hh}:${mm}`;
}

export function formatRelativeTime(ms) {
  if (!ms) return "刚刚";
  const diff = Date.now() - Number(ms);
  if (diff < 60_000) return "刚刚";
  if (diff < 3_600_000) return `${Math.floor(diff / 60_000)} 分钟前`;
  if (diff < 86_400_000) return `${Math.floor(diff / 3_600_000)} 小时前`;
  const d = new Date(ms);
  return `${d.getMonth() + 1}/${d.getDate()} ${String(d.getHours()).padStart(2, "0")}:${String(d.getMinutes()).padStart(2, "0")}`;
}

export async function copyText(text) {
  const str = String(text ?? "");
  if (navigator.clipboard && typeof navigator.clipboard.writeText === "function") {
    try {
      await navigator.clipboard.writeText(str);
      return true;
    } catch {
      // Fallback below
    }
  }
  const area = document.createElement("textarea");
  area.value = str;
  area.style.position = "fixed";
  area.style.opacity = "0";
  document.body.appendChild(area);
  area.focus();
  area.select();
  let ok = false;
  try {
    ok = document.execCommand("copy");
  } catch {
    ok = false;
  }
  document.body.removeChild(area);
  return ok;
}

export function toast(message, type = "info", durationMs = 2400) {
  const layer = document.getElementById("toast-layer");
  if (!layer) return;
  while (layer.children.length >= 2) {
    layer.firstElementChild.remove();
  }
  const item = el("div", { class: `toast ${type}` }, String(message));
  layer.appendChild(item);
  const timer = setTimeout(() => {
    item.remove();
  }, durationMs);
  item.addEventListener("click", () => {
    clearTimeout(timer);
    item.remove();
  });
}

let activeModalCleanup = null;

export function closeModal() {
  const layer = document.getElementById("modal-layer");
  if (!layer) return;
  if (activeModalCleanup) {
    const fn = activeModalCleanup;
    activeModalCleanup = null;
    fn();
  }
  clear(layer);
  layer.hidden = true;
}

export function openModal({ title, wide = false, buildBody, buildFooter = null, onClose = null }) {
  closeModal();
  const layer = document.getElementById("modal-layer");
  if (!layer) return;

  const closeBtn = el("button", {
    type: "button",
    class: "btn-ghost btn-icon",
    "aria-label": "关闭弹窗",
    onClick: () => closeModal(),
  }, "✕");

  const body = el("div", { class: "modal-body" });
  if (typeof buildBody === "function") buildBody(body, closeModal);

  const card = el(
    "div",
    { class: `modal-card${wide ? " wide" : ""}`, role: "dialog", "aria-modal": "true", "aria-label": title },
    el("div", { class: "modal-header" }, el("h3", { class: "modal-title" }, title), closeBtn),
    body
  );

  if (typeof buildFooter === "function") {
    const footer = el("div", { class: "modal-footer" });
    buildFooter(footer, closeModal);
    card.appendChild(footer);
  }

  let backdropPress = false;
  const onBackdropDown = (e) => {
    backdropPress = e.target === layer;
  };
  const onBackdropClick = (e) => {
    if (e.target === layer && backdropPress) closeModal();
    backdropPress = false;
  };
  const onKeyDown = (e) => {
    if (e.key === "Escape" && !e.isComposing && e.keyCode !== 229) closeModal();
  };

  layer.addEventListener("pointerdown", onBackdropDown);
  layer.addEventListener("click", onBackdropClick);
  document.addEventListener("keydown", onKeyDown);

  activeModalCleanup = () => {
    layer.removeEventListener("pointerdown", onBackdropDown);
    layer.removeEventListener("click", onBackdropClick);
    document.removeEventListener("keydown", onKeyDown);
    if (typeof onClose === "function") onClose();
  };

  layer.appendChild(card);
  layer.hidden = false;
  return { card, body, close: closeModal };
}

export function createImeGuard(inputEl) {
  let composing = false;
  let justComposed = false;
  inputEl.addEventListener("compositionstart", () => {
    composing = true;
    justComposed = false;
  });
  inputEl.addEventListener("compositionend", () => {
    composing = false;
    justComposed = true;
    queueMicrotask(() => {
      justComposed = false;
    });
  });
  return {
    isComposing(e) {
      return composing || justComposed || Boolean(e?.isComposing) || e?.keyCode === 229;
    },
  };
}

export function buildSetupInstructions(code, name = "AI") {
  const { supported } = agentAddress();
  if (!supported) return "请从 HTTPS 站点打开大厅后接入。";
  return agentInstructions(code, `请按指南接入幕间的 AI 席位：${name}。${legacyAiSeatNote}`);
}

export function buildWakeInstructions(name = "AI") {
  const { origin, supported } = agentAddress();
  if (!supported) return "请从 HTTPS 站点打开大厅后配置。";
  const setupUrl = `${origin}/agent/setup.md`;
  return [
    wakeInstructions,
    legacyModelInstructions,
    "房内旧席位不支持设备恢复。独立 DSH 或安全恢复需要先在大厅认领该 AI。",
    `请参照站点指南配置「点名唤醒」（复用当前已配对设备与席位，无需重新配对）：`,
    `${setupUrl}`,
    `目标 AI：${name}`,
  ].join("\n");
}
