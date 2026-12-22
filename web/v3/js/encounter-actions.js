import { el, toast } from "./dom.js";
import { button } from "./tactical-controls.js";

const kinds = { damage: "伤害", heal: "治疗", control: "控制", buff: "增益", debuff: "减益", cover: "掩护", zone: "持续区域", check: "检定" };
const checks = { dnd: "对 AC 检定", coc: "百分骰", none: "免检定", manual: "主持裁定", save: "目标豁免" };
const origins = { class: "职业能力", spell: "法术", weapon: "武器", item: "物品", other: "其他" };
const effects = { attack: "命中", ac: "护甲", save: "豁免", coc: "奖惩骰", stasis: "失能且不能移动",
  immobile: "不能移动", restrained: "束缚", cover: "护甲与敏捷豁免", web: "蛛网 · 困难地形，进入或回合开始时豁免" };
function effectText(e) {
  if (!e) return "";
  return [effects[e.type], e.dice && (e.dice.match(/^[+-]/) ? e.dice : "+" + e.dice) + "（同名不叠加）", e.value && (e.value > 0 ? "+" : "") + e.value,
    e.until === "sourceEnd" ? "至来源下回合结束" : e.rounds + " 轮",
    e.concentration && "专注", e.breakOnDamage && "受伤解除"].filter(Boolean).join(" · ");
}
function rollText(roll) {
  return [roll?.advantage === "advantage" ? "优势（取高）" : roll?.advantage === "disadvantage" ? "劣势（取低）" : "",
    roll?.adjustment && "额外修正 " + roll.adjustment + "（只加一次）"].filter(Boolean).join(" · ");
}
export function initiativeText(unit) {
  if (unit.score != null) return String(unit.score);
  const init = unit.initiative;
  if (!init) return "待补";
  if (init.mode === "value") return "按 " + init.key;
  const extra = rollText(unit.initiativeRoll);
  return ["确认时投骰 · d20 + " + init.key + (init.mode === "score" ? "调整值" : ""), extra, extra && "请核对优劣势和法术是否生效"].filter(Boolean).join(" · ");
}
export function actionText(a, unit) {
  const self = a.kind === "check";
  const check = self && a.check === "dnd" ? "D&D 检定" : self && a.check === "none" ? "普通骰" : checks[a.check];
  return [
    origins[a.origin], a.slot === "bonus" ? "附赠动作" : "动作", kinds[a.kind], check, a.attribute,
    self && a.check === "dnd" && (a.dc || a.dcKey ? "DC " + (a.dc ?? a.dcKey) : "只报点数"),
    a.check === "save" && ("DC " + (a.dc ?? a.dcKey ?? "待定")),
    a.onSave && (a.onSave === "half" ? "成功伤害减半" : "成功免除"),
    a.area && "点击落点 · " + (a.area.shape === "square" ? "方形边长 " : "半径 ") + a.area.size + " 格",
    effectText(a.effect),
    rollText(a),
    a.bonus ? (a.bonus > 0 ? "奖励" : "惩罚") + Math.abs(a.bonus) + " 骰" : "",
    a.formula, a.range === 0 ? "仅自己" : a.range == null ? "距离待定" : a.range + " " + unit,
    a.resource && ("消耗 " + a.resource + " × " + (a.cost ?? "待定")),
  ].filter(Boolean).join(" · ");
}
export const manualOnly = a => a.manual || (!a.effect && !["damage", "heal", "check"].includes(a.kind)) || a.check === "manual" ||
  ((["damage", "heal"].includes(a.kind) || (a.kind === "check" && a.check === "none")) && !a.formula) || a.range == null || Boolean(a.resource) !== Boolean(a.cost) || (a.check !== "none" && !a.attribute);

export function actionReceipt(reply) {
  if (reply.pending || reply.status === "pending") return "已提交，等待审核";
  return ({ waiting: "等待掷骰", resolved: "已结算，请查看战斗记录", miss: "未命中", manual: "已交主持裁定，尚未自动结算" })[reply.status] || "已提交，请查看战斗记录";
}

export function rulings(active, scene, act) {
  if (!active?.pending?.length) return null;
  const name = id => scene?.tokens.find(t => t.id === id)?.name || "未知单位";
  return el("div", { class: "enc-list", "data-testid": "encounter-rulings" },
    el("strong", null, "待裁定 · " + active.pending.length),
    el("small", null, "请先手动处理数值，再标记完成。撤销会释放本回合占用的动作。"),
    active.pending.map(p => {
      const row = el("div", { class: "enc-item" }, el("b", null, name(p.actor) + " → " + (p.to && !p.target ? p.to : name(p.target))),
        el("span", null, p.name + " · " + p.reason), p.notes && el("small", null, p.notes));
      const decide = async decision => {
        const buttons = row.querySelectorAll("button");
        if (buttons[0].disabled) return;
        buttons.forEach(b => b.disabled = true);
        try {
          const reply = await act("game.encounter_rule", { id: active.id, request: p.id, decision });
          if (reply?.pending || reply?.status === "pending") toast("等待审核");
        } catch (e) { toast(e.message, "error"); }
        finally { buttons.forEach(b => b.disabled = false); }
      };
      row.append(el("div", { class: "enc-row" },
        button("标记完成", () => decide("resolved"), { class: "btn-xs", "data-testid": "encounter-resolve" }),
        button("撤销", () => decide("cancel"), { class: "btn-xs", "data-testid": "encounter-cancel" })));
      return row;
    }));
}

export function activeEffects(active, scene, admin, act) {
  const entries = [...(active?.effects || []), ...(active?.zones || [])];
  if (!entries.length) return null;
  return el("div", { class: "enc-list", "data-testid": "encounter-effects" },
    entries.map(e => {
      const target = e.cells ? e.cells[0] + " 等 " + e.cells.length + " 格"
        : scene.tokens.find(t => t.id === e.target)?.name || "未知单位";
      const remove = admin && button("移除", async () => {
        if (!window.confirm("移除「" + e.name + "」？")) return;
        await act("game.encounter_remove_effect", { id: active.id, effect: e.id });
      }, { class: "btn-xs", "data-testid": "encounter-remove-effect" });
      return el("div", { class: "enc-item" },
        el("div", { class: "enc-row" }, el("span", null, target + " · " + e.name), remove),
        el("small", null, effectText(e)));
    }));
}
