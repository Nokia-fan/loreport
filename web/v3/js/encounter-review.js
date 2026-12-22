import { el, openModal, toast } from "./dom.js";
import { button } from "./tactical-controls.js";
import { mountBoard } from "./tactical-board.js";
import { actionText, initiativeText, manualOnly } from "./encounter-actions.js";

const btn = (text, id, click, cls = "btn-soft btn-xs") =>
  button(text, click, { class: cls, "data-testid": "encounter-review-" + id });
const fields = values => Object.entries(values || {}).map(([k,v]) => k + " " + v).join(" / ");
const original = (view, unit) => view.game.cards.find(c => c.id === unit.card);
const progress = r => "玩家已确认 " + r.playersApproved + "/" + r.playersTotal +
  (r.mapApproved ? " · 房主已确认地图" : " · 地图待房主确认");

function compare(card, unit, distanceUnit) {
  const score = initiativeText(unit);
  const source = el("section", { class: "enc-item", tabindex: 0 },
    el("strong", null, "原卡 · " + (card?.name || unit.name)),
    el("div", null, fields(card?.core) || "暂无数值"));
  for (const [key, text] of Object.entries(card?.archive || {})) {
    source.append(el("b", null, key), el("div", { class: "enc-notes" }, text));
  }
  const proposed = el("section", { class: "enc-item", tabindex: 0 },
    el("strong", null, "AI 提取结果 · 先攻 " + score));
  if (fields(unit.supplement)) proposed.append(el("div", { class: "banner-alert warn" },
    "布阵时补入本团角色卡 · " + fields(unit.supplement)));
  for (const a of unit.actions || []) {
    proposed.append(el("b", null, a.name + (manualOnly(a) ? "（主持裁定）" : "")),
      el("div", null, actionText(a, distanceUnit)));
    if (a.notes) proposed.append(el("div", { class: "enc-notes" }, a.notes));
  }
  if (!unit.actions?.length) proposed.append(el("span", null, "未提取到动作，可手动掷骰。"));
  return el("div", { class: "enc-compare" }, source, proposed);
}

function review(view, act, r, part) {
  const cards = part === "cards";
  const { id, revision, map } = r;
  const reason = el("textarea", { rows: 2, maxlength: 400, "data-testid": "encounter-review-reason",
    placeholder: "选填，指出需要修改的地方（最多 400 字）" });
  let board, blocked = r.blocked;
  const modal = openModal({
    title: cards ? "核对我的参战角色" : "核对公开地图", wide: true,
    onClose: () => board?.destroy(),
    buildBody(body) {
      body.classList.add("enc-form");
      body.append(el("strong", null, r.title));
      if (cards) {
        body.append(el("span", { class: "field-hint" }, "请逐张核对原卡全文、先攻、补充值和动作。确认适用于下方全部角色。"));
        for (const u of r.cards) {
          const card = original(view, u);
          if (!card) blocked = "原卡不可见，暂时无法确认。";
          body.append(compare(card, u, r.unit || map?.unit || "（地图单位）"));
        }
      } else {
        const field = el("div", { class: "tac-draft" });
        body.append(el("span", null, "每格 " + map.scale + " " + map.unit + " · 仅展示公开区域与可见棋子"), field);
        try {
          board = mountBoard(field, cell => board.preview(cell.token, cell));
          board.update(map, view);
          board.preview();
        } catch {
          blocked = "地图加载失败，请重新打开核对。";
        }
      }
      if (blocked) body.append(el("div", { class: "banner-alert warn" }, blocked));
      body.append(el("label", { class: "field" }, "打回原因（仅发给 AI 主持）", reason),
        el("span", { class: "field-hint" }, "打回会撤销本轮全部确认。所有人通过后自动布阵，战斗仍由主持开启。"));
    },
    buildFooter(footer, close) {
      const approve = btn("确认无误", "approve", () => decide("accept"), "btn-primary btn-sm");
      const reject = btn("私下打回", "reject", () => decide("reject"));
      approve.disabled = !!blocked;
      async function decide(decision) {
        if (reject.disabled || (decision === "accept" && blocked)) return;
        approve.disabled = reject.disabled = true;
        try {
          const reply = await act("game.encounter_review", { id, revision, part, decision,
            ...(decision === "reject" && reason.value.trim() ? { reason: reason.value.trim() } : {}) });
          toast(reply?.status === "confirmed" ? "已布阵，等待主持开启战斗" :
            reply?.status === "rejected" ? "已私下打回给 AI 主持" :
            reply?.stage === "initiative" ? "等待参战玩家投先攻" : "已确认，等待其余复查", "ok");
          if (footer.isConnected) close();
        } catch (e) {
          toast(e.message, "error");
          approve.disabled = !!blocked;
          reject.disabled = false;
        }
      }
      footer.append(button("关闭", close), reject, approve);
    },
  });
  modal.card.classList.add("enc-modal");
  // Other players can approve while this reviewer is still typing.
  const snapshot = (v, item) => JSON.stringify([item.blocked, item.unit, cards ?
    [item.cardsApproved, item.cards, item.cards.map(u => original(v, u))] : [item.mapApproved, item.map]]);
  const initial = snapshot(view, r);
  modal.valid = next => {
    const item = next?.game?.encounters?.reviews?.find(x => x.id === id && x.revision === revision);
    return item && snapshot(next, item) === initial;
  };
  return modal;
}

export function reviewItems(reviews, current, act, opened) {
  return reviews.map(r => {
    const row = el("div", { class: "enc-row" });
    const add = (label, part) => row.append(btn(label, part, () => opened(review(current(), act, r, part))));
    if (r.cards.length && !r.cardsApproved) add("核对我的角色卡", "cards");
    if (r.map && !r.mapApproved) add("核对公开地图", "map");
    return el("div", { class: "enc-item" }, el("strong", null, r.title),
      el("span", { class: "field-hint" }, progress(r)),
      r.blocked && el("div", { class: "banner-alert warn" }, r.blocked),
      row.childElementCount ? row : el("span", null, "你已确认，等待其他人复查。"));
  });
}
