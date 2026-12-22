import { el, toast } from "./dom.js";
import { diceDisplay, describeRoll } from "./dice-display.js";
import { createDiceTray } from "./dice-tray.js";

const rolls = { attack: "攻击", save: "豁免", damage: "伤害", heal: "治疗", check: "检定", initiative: "先攻" };

function rollHint(req) {
  if (req.advantage && req.advantage !== "normal") {
    return (req.advantage === "advantage" ? "两颗 d20 取高" : "两颗 d20 取低") +
      (req.extra ? "，额外骰只投一次" : "");
  }
  if (typeof req.bonus === "number") return req.bonus ? "共用个位，百分骰取" + (req.bonus > 0 ? "低" : "高") : "十位与个位均为 0 时计 100";
  return "";
}

// A room owns one dialog across tool changes. Preserve a matching throw through
// fast polls, but never infer a result from the newest roll or a different seat.
export function createRollPrompt(act) {
  let current, next;

  function close() {
    if (!current) return;
    clearTimeout(current.timer);
    current.tray?.destroy();
    current.dialog.close();
    current.dialog.remove();
    current = null;
  }

  function show(req) {
    close();
    if (!req) return;
    const preview = diceDisplay(req);
    const canvas = el("canvas", { "aria-hidden": "true" });
    const well = el("div", { class: "enc-felt", hidden: !preview.count, "data-testid": "dice-tray" },
      el("span", { class: "enc-inlay", "aria-hidden": "true" }), canvas,
      preview.more ? el("small", { class: "enc-more" }, "另有 " + preview.more + " 颗") : null);
    const error = el("small", { class: "enc-roll-error", role: "alert" });
    const caption = el("div", { class: "enc-roll-reading", "aria-live": "polite", "aria-atomic": "true" },
      el("strong", { class: "enc-roll-formula" }, describeRoll(req)),
      rollHint(req) && el("small", null, rollHint(req)));
    const subtitle = req.kind === "initiative" ? "" :
      [req.roller, req.attribute === rolls[req.kind] || (req.kind === "save" && /豁免/.test(req.attribute)) ? null : rolls[req.kind],
        req.attribute].filter(Boolean).join(" · ");
    const roll = el("button", { type: "button", class: "btn-room-accent", "data-testid": "encounter-roll" }, "掷骰");
    const done = el("button", { type: "button", class: "btn-room-accent", "data-testid": "encounter-roll-done", hidden: true,
      onClick: () => { if (current === state) show(next); } });
    const dialog = el("dialog", { class: "enc-roll-dialog", "aria-label": "轮到你掷骰", "data-testid": "encounter-roll-prompt",
      "data-phase": "ready", onKeydown: e => e.stopPropagation(),
      onCancel(e) { e.preventDefault(); if (!done.hidden) done.click(); } },
      el("div", { class: "enc-roll-head" },
        el("strong", null, req.name), subtitle && el("span", null, subtitle)),
      well, caption, error, roll, done);
    const state = current = { req, dialog, caption, roll, done };
    document.body.append(dialog);
    dialog.showModal();
    if (preview.count) {
      try { state.tray = createDiceTray(canvas, preview.dice, () => { well.hidden = true; }); }
      catch { well.hidden = true; } // Keep the button usable without a canvas.
    }
    roll.addEventListener("click", async () => {
      if (roll.disabled || current !== state) return;
      dialog.dataset.phase = "rolling";
      roll.disabled = true;
      roll.textContent = "掷骰中…";
      error.textContent = "";
      state.tray?.toss();
      try {
        await act("game.encounter_roll", { id: req.id }, "encounter-roll-" + req.id);
      } catch (e) {
        if (current !== state || dialog.dataset.phase !== "rolling") return;
        state.tray?.reset();
        dialog.dataset.phase = "ready";
        error.textContent = e.message;
        roll.disabled = false;
        roll.textContent = "重新提交";
        roll.focus();
      }
    });
  }

  function land(state, record) {
    const { req, dialog, caption, roll, done } = state;
    dialog.dataset.phase = "landing";
    const outcome = diceDisplay(req, record);
    function reveal() {
      if (current !== state) return;
      dialog.dataset.phase = "result";
      const score = el("strong", { class: "enc-roll-total", "data-testid": "encounter-roll-total" }, record.total);
      const verdict = record.result && el("strong", { class: "enc-roll-verdict",
        "data-success": String(record.result.endsWith("成功")) }, record.result);
      const simple = outcome.breakdown === String(record.total) || outcome.breakdown === "+" + record.total;
      const math = !simple && el("span", { class: "enc-roll-math" }, outcome.breakdown);
      caption.replaceChildren(score);
      if (verdict || math) caption.append(el("span", { class: "enc-roll-detail" }, verdict || null, math));
      roll.hidden = true;
      done.hidden = false;
      done.textContent = next ? "继续" : "完成";
      done.focus({ preventScroll: true });
      state.timer = setTimeout(() => { if (current === state) show(next); }, outcome.more ? 3300 : 1550);
    }
    if (state.tray) state.tray.settle(outcome.dice, reveal);
    else reveal();
  }

  function update(view) {
    const data = view?.game?.encounters;
    if (typeof data?.autoRoll !== "boolean" || view.siteArchived || view.archived) return destroy();
    next = data.rollRequests?.[0];
    if (current?.dialog.open && current.req.id === next?.id) return;
    if (current?.dialog.open && current.dialog.dataset.phase !== "ready" && current.req.rollId) {
      const record = view.game.rolls?.find(r => r.id === current.req.rollId && r.seat === view.me.id && r.autoSettled);
      if (record) {
        if (current.dialog.dataset.phase === "rolling") land(current, record);
        else if (current.dialog.dataset.phase === "result") current.done.textContent = next ? "继续" : "完成";
        return;
      }
    }
    show(next);
  }

  function destroy() {
    next = undefined;
    close();
  }
  return { update, destroy };
}

export function rollSetting(data, act, writable) {
  if (typeof data?.autoRoll !== "boolean") return null;
  const check = el("input", { type: "checkbox", checked: data.autoRoll, disabled: !writable,
    "data-testid": "encounter-auto", async onChange() {
      check.disabled = true;
      try { await act("game.encounter_auto", { enabled: check.checked }); }
      catch (e) { check.checked = data.autoRoll; toast(e.message, "error"); }
      finally { check.disabled = false; }
    } });
  return el("label", { class: "enc-row enc-auto" }, check, "自动掷骰",
    el("small", null, "关闭后，每次战棋掷骰都由你点击。"));
}

export function waitingControl(active, admin, act) {
  if (!active?.waiting) return null;
  const abort = admin && el("button", { class: "btn-xs", "data-testid": "encounter-abort",
    async onClick() {
      if (!window.confirm("取消这次等待？已掷出的骰点会保留。")) return;
      abort.disabled = true;
      try { await act("game.encounter_abort", { id: active.id, turn: active.turn }); }
      catch (e) { toast(e.message, "error"); }
      finally { abort.disabled = false; }
    } }, "取消等待");
  return el("div", { class: "enc-row" }, "等待掷骰", abort);
}
