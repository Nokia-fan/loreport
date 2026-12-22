import { el, openModal, toast } from "./dom.js";
import { normalizeRuleset } from "./contract.js";
import { createActionEditor, decodeActions } from "./action-editor.js";
import { button } from "./tactical-controls.js";
import { sideNames, choices, cellName } from "./tactical-grid.js";

const field = (label, node) => el("label", { class: "field" }, el("span", { class: "field-label" }, label), node);
const group = (...nodes) => el("div", { class: "enc-fields" }, nodes);
const select = (items, value) => el("select", null,
  items.map(([id, label]) => el("option", { value: id, selected: id === value }, label)));
const input = (value, placeholder, props = {}) => el("input", { type: "text", value, placeholder, ...props });
const hint = text => el("span", { class: "field-hint" }, text);

function parseStats(raw) {
  const entries = raw.split(/[,，\n]/).map(s => s.trim()).filter(Boolean).map(pair => {
    const match = /^([^=：:]+)[=：:]\s*([+-]?\d+(?:\.\d+)?)$/.exec(pair);
    if (!match || !match[1].trim() || !Number.isInteger(Number(match[2]))) throw Error("请按「HP=10, AC=12」填写整数数值。");
    return [match[1].trim(), Number(match[2])];
  });
  if (new Set(entries.map(([key]) => key)).size !== entries.length) throw Error("怪物数值中存在重复名称。");
  return Object.fromEntries(entries);
}

function participant(view, initial, remove) {
  const card = view.game.cards.find(c => c.id === initial.card);
  const name = input(initial.name || "", "怪物或 NPC 名称");
  const at = input(initial.at, "如 B2", { maxlength: 3 });
  const score = input(initial.score ?? "", "留空按卡处理", { type: "number" });
  const advantage = select([["normal", "普通"], ["advantage", "优势（取高）"], ["disadvantage", "劣势（取低）"]],
    initial.initiativeRoll?.advantage || "normal");
  const adjustment = input(initial.initiativeRoll?.adjustment || "", "如 1d8", { maxlength: 120 });
  const roll = el("div", { class: "enc-list" },
    group(field("先攻优劣势", advantage), field("先攻额外修正", adjustment)),
    hint("系统按卡上先攻加值投 d20，只填额外项。请确认优势或法术已生效。"));
  const size = input(initial.size ?? 1, "", { type: "number", min: 1, max: 4 });
  const side = select(Object.entries(sideNames), initial.side || (card ? "party" : "hostile"));
  const art = select(Object.entries(choices(view, "token")), initial.art || "pin");
  const hidden = el("input", { type: "checkbox", checked: initial.hidden });
  const initialStats = card ? Object.fromEntries(Object.entries(initial.supplement || {})
    .filter(([key]) => !Object.hasOwn(card.core || {}, key))) : (initial.core || {});
  const stats = el("textarea", { rows: 2, placeholder: normalizeRuleset(view) === "coc" ?
    "HP=10, 斗殴=45" : "HP=10, AC=12, 攻击=3", value: Object.entries(initialStats).map(([k,v]) => k + "=" + v).join(", ") });
  let actions = initial.actions;
  let note;
  if (!actions) {
    try { actions = decodeActions(card?.archive); }
    catch (e) { note = hint(e.message + "。原卡将保留，此处请另行补充动作。"); }
  }
  const editor = createActionEditor({ actions, core: () => {
    try { return { ...card?.core, ...parseStats(stats.value) }; } catch { return card?.core || {}; }
  }, ruleset: normalizeRuleset(view) });
  const label = el("summary");
  const describe = () => {
    roll.hidden = normalizeRuleset(view) !== "dnd" || score.value !== "";
    label.textContent = [initial.card ? card?.name || "卡片已不可用" : name.value || "自定义怪物",
      at.value.toUpperCase(), score.value && "先攻 " + score.value].filter(Boolean).join(" · ");
  };
  describe();
  const node = el("details", { class: "enc-item", open: initial.score == null },
    label, el("div", { class: "enc-list" },
      initial.card ? hint("使用本团卡的最新数值。只补缺失的项目，确认后写入战役卡，个人卡库保持原样。") : field("名称", name),
      group(field("位置", at), field(normalizeRuleset(view) === "coc" ? "敏捷 / 先攻" : "先攻", score), field("占地边长", size)),
      roll, group(field("阵营", side), field("棋子", art)),
      field(initial.card ? "补录数值（可选）" : "数值（可留空，缺项交主持）", stats),
      !initial.card || card?.npc ? el("label", { class: "checkbox-row" }, hidden, "隐藏单位") : null,
      note, editor.el, button("移出名单", remove, { class: "btn-ghost btn-xs" })));
  node.addEventListener("input", describe);
  return { node, at, read() {
    if ((score.value && !Number.isInteger(Number(score.value))) || !at.value.trim()) throw Error("请填写有效位置，先攻填整数或留空。");
    if (!initial.card && !name.value.trim()) throw Error("请填写怪物名称。");
    const initiativeRoll = {};
    if (advantage.value !== "normal" || initial.initiativeRoll?.advantage) initiativeRoll.advantage = advantage.value;
    if (adjustment.value.trim()) initiativeRoll.adjustment = adjustment.value.trim();
    return {
      ...(!roll.hidden && Object.keys(initiativeRoll).length ? { initiativeRoll } : {}),
      ...(initial.card ? { card: initial.card, hidden: hidden.checked, supplement: parseStats(stats.value) }
        : { name: name.value.trim(), core: parseStats(stats.value), hidden: hidden.checked }),
      score: score.value ? Number(score.value) : null, at: at.value.trim().toUpperCase(), size: Number(size.value),
      side: side.value, art: art.value, actions: editor.read(),
    };
  } };
}

export function editEncounter(view, act, source) {
  const name = input(source?.name || "", "例如 码头伏击", { "data-testid": "encounter-name" });
  const notes = el("textarea", { rows: 2, value: source?.notes || "", maxlength: 2000, placeholder: "模组出处、特殊规则或尚需核对的数值" });
  const scenes = (view.scenes?.items || []).filter(s => s.tactical && s.visibility === "all");
  const templates = [["harbor","雾港 · 旧码头"], ["marsh","芦苇荡 · 断桥"], ["keep","暮钟堡 · 守夜厅"],
    ["hall","金菊救济院 · 前厅"], ["street","旧城 · 雨夜街口"]];
  const mapSelect = select([...(source ? [["copy", source.map.name + " · 模板原图"]] : []),
    ...scenes.map(s => ["scene/" + s.id, "本团 · " + s.name]), ...templates], source ? "copy" : undefined);
  mapSelect.dataset.testid = "encounter-map";
  const summary = hint("");
  const units = new Map();
  const list = el("div", { class: "enc-list" });
  const choose = select([["","自定义怪物 / NPC"], ...view.game.cards.map(c => [c.id, c.name])]);
  choose.setAttribute("aria-label", "选择参战角色");
  const save = button("保存草案", submit, { class: "btn-primary", "data-testid": "encounter-prepare" });
  let map, scene, spots, loading = 0;
  async function load() {
    const key = ++loading;
    const value = mapSelect.value;
    map = scene = null;
    spots = [];
    save.disabled = true;
    summary.textContent = "正在读取地图…";
    try {
      if (value === "copy") map = source.map;
      else if (value.startsWith("scene/")) scene = scenes.find(s => s.id === value.slice(6));
      else {
        const res = await fetch("/v3/media/tactical/" + value + ".json");
        if (!res.ok) throw Error("读取地图示例失败，请重新选择。");
        const { tokens, activate, visibility, ...layout } = await res.json();
        if (key !== loading) return;
        map = layout;
        spots = tokens.map(t => t.at);
      }
      const rows = map?.rows || scene.tactical.rows;
      rows.forEach((line, y) => [...line].forEach((ch, x) => {
        if (ch === ".") spots.push(cellName(x, y));
      }));
      const info = map || scene;
      summary.textContent = rows[0].length + " × " + rows.length + " · 每格 " + (info.scale ?? 1) + " " + (info.unit || "m") +
        " · A1 在左上角。切图后请核对位置，保存后可预览布阵。";
      save.disabled = false;
    } catch (e) { if (key === loading) summary.textContent = e.message; }
  }
  function add(initial) {
    const key = initial.card || Symbol();
    if (units.has(key)) return toast("这张卡已在名单中", "warn");
    if (units.size >= 32) return toast("最多 32 个单位", "warn");
    const used = new Set([...units.values()].map(u => u.at.value.toUpperCase()));
    const entry = participant(view, { at: spots.find(pos => !used.has(pos)) || "", ...initial }, () => {
      units.delete(key);
      entry.node.remove();
    });
    units.set(key, entry);
    list.append(entry.node);
    if (initial.score == null) entry.node.scrollIntoView({ block: "nearest" });
  }
  async function submit() {
    if (save.disabled) return;
    if (!name.value.trim() || !units.size) return toast("请填写战斗名并添加参战者", "warn");
    save.disabled = true;
    mapSelect.disabled = true;
    try {
      const data = { version: 1, name: name.value.trim(), notes: notes.value.trim(),
        ...(scene ? { scene: scene.id } : { map }),
        units: [...units.values()].map(u => {
          try { return u.read(); }
          catch (e) {
            u.node.open = true;
            u.node.scrollIntoView({ block: "nearest" });
            throw e;
          }
        }) };
      const reply = await act("game.encounter_prepare", data);
      toast(reply?.pending ? "已提交，等待审核" : "已保存草案，请在战斗面板核对布阵", "ok");
      if (save.isConnected) modal.close();
    } catch (e) { toast(e.message, "error"); }
    finally { save.disabled = mapSelect.disabled = false; }
  }
  mapSelect.addEventListener("change", load);
  load();
  for (const u of source?.units || []) add(u);
  const modal = openModal({
    title: source ? "另存战斗草案" : "手动新建战斗草案", wide: true,
    buildBody(body) {
      body.classList.add("enc-form");
      if (source) body.append(hint("保存为新草案，不会覆盖原件。"));
      body.append(group(field("战斗名", name), field("战棋地图", mapSelect)), summary,
        field("主持备注", notes), el("b", null, "参战名单"), list,
        el("div", { class: "enc-row" }, choose, button("＋ 添加", () => add(choose.value ? { card: choose.value } : {}),
          { "data-testid": "encounter-add" })));
    },
    buildFooter(footer, close) { footer.append(button("取消", close), save); },
  });
  modal.card.classList.add("enc-modal");
  return modal;
}
