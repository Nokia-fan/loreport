/** Only the room's private encounter projection feeds this panel. */
import { el, openModal, toast } from "./dom.js";
import { hasPerm, isRoomWritable, normalizeRuleset } from "./contract.js";
import { button } from "./tactical-controls.js";
import { sideNames, draftScene } from "./tactical-grid.js";
import { mountBoard } from "./tactical-board.js";
import { actionText, initiativeText, manualOnly, rulings } from "./encounter-actions.js";
import { reviewItems } from "./encounter-review.js";
import { editEncounter } from "./encounter-editor.js";

const hint = text => el("span", { class: "field-hint" }, text);
const row = (...nodes) => el("div", { class: "enc-row" }, nodes);
const btn = (label, fn, id, cls = "btn-xs") =>
  button(label, fn, { class: cls, "data-testid": "encounter-" + id });
const waitingText = "等待玩家投先攻，完成后布阵";
const helperNote = "请让已配对的辅助 AI 读取本次申请并提交草案。使用 Codex 时，可在本机的助手命令后加 encounter --model 模型名，运行一次会消耗模型额度。";
const canManage = view => isRoomWritable(view) && normalizeRuleset(view) !== "custom" &&
  ["map", "combat", "cards"].every(p => hasPerm(view, p));
const cardName = (view, u) => u.card ? view.game.cards.find(c => c.id === u.card)?.name || "角色卡不可用" : u.name;

async function send(button, act, op, data, message, close) {
  if (button.disabled) return;
  button.disabled = true;
  try {
    const reply = await act("game.encounter_" + op, data);
    const approval = reply?.pending || (reply?.status === "pending" && op !== "prepare");
    toast(op === "confirm" && reply?.status === "waiting" ? waitingText : approval ? "已提交，等待审核" : message, "ok");
    if (button.isConnected) close?.();
  } catch (e) { toast(e.message, "error"); }
  finally { button.disabled = false; }
}

function requestAI(view, act) {
  const { playerReview, hosts = [] } = view.game.encounters;
  const choices = view.game.cards.filter(c => !playerReview || !c.npc);
  const host = el("select", { "aria-label": "生成者", "data-testid": "encounter-host" },
    hosts.map(h => el("option", { value: h.id }, h.name)));
  const scene = el("select", { "aria-label": "战场来源", "data-testid": "encounter-scene" },
    el("option", { value: "" }, "由 AI 根据模组布置"),
    (view.scenes?.items || []).filter(s => s.tactical && s.visibility === "all").map(s => el("option", { value: s.id }, s.name)));
  const inputs = choices.map(c => el("input", { type: "checkbox", value: c.id,
    checked: !!c.seat && !c.npc, "data-testid": "encounter-card" }));
  const brief = el("textarea", { rows: 3, maxlength: 2000, "aria-label": "遭遇要求", "data-testid": "encounter-brief",
    placeholder: "可选，例如第二章的码头伏击，按原文安排守卫和掩体。" });
  const guide = hint(helperNote);
  const update = () => { guide.hidden = !host.value.startsWith("helper:"); };
  host.addEventListener("change", update);
  update();
  const modal = openModal({
    title: "交给 AI 生成战斗模板",
    buildBody(body) {
      body.classList.add("enc-form");
      body.append(hint("AI 会读取所选角色卡与获授权的模组，整理地图、先攻和动作。请求不会发到公开聊天，草案经确认后才会布阵。"));
      if (!hosts.length) body.append(el("div", { class: "banner-alert warn" },
        playerReview ? "暂无可用的 AI 主持。" : "暂无可用的 AI 主持。请先接入有权限的 AI 主持，或为辅助 AI 授权「本席角色卡」「其他可见角色卡」「战斗与先攻」「地图数据与线索板」和「提交战棋草案」。使用资料库时另开「本团资料库查阅」。"));
      else body.append(el("label", { class: "field" }, "交给谁", host), guide);
      body.append(el("b", null, "参战角色卡（可不选）"),
        inputs.length ? el("div", { class: "enc-cards" }, inputs.map((input, i) =>
          el("label", { class: "checkbox-row" }, input, choices[i].name))) : hint("暂无角色卡。可直接按模组原文布置 NPC。"),
        el("label", { class: "field" }, "战场", scene), el("label", { class: "field" }, "章节、地点或特殊要求", brief));
    },
    buildFooter(footer, close) {
      const submit = btn("提交生成请求", () => {
        const cards = inputs.filter(c => c.checked).map(c => c.value);
        send(submit, act, "request", { host: host.value, cards, brief: brief.value.trim(),
          ...(scene.value ? { scene: scene.value } : {}) }, host.value.startsWith("helper:") ? helperNote : "已请求生成，请等待 AI 提交草案", close);
      }, "request", "btn-primary");
      submit.disabled = !hosts.length;
      footer.append(button("取消", close), submit);
    },
  });
  if (playerReview) {
    const choicesKey = v => JSON.stringify([v.game.encounters.hosts,
      v.game.cards.filter(c => !c.npc).map(c => [c.id,c.name,c.seat]),
      v.scenes?.items?.filter(s => s.tactical && s.visibility === "all").map(s => [s.id,s.name])]);
    const initial = choicesKey(view);
    modal.valid = next => next?.game?.encounters?.canRequest && initial === choicesKey(next);
  }
  return modal;
}

function preview(view, act, draft, editing) {
  const { id, revision, map, units, notes } = draft;
  const noScore = units.some(u => u.score == null && !u.initiative);
  const { starting, templateStorage } = view.game.encounters;
  const capacityNote = storageNote(templateStorage);
  const blocked = starting || view.game.mode !== "free" || view.game.collecting || view.game.encounters.active?.pending?.length;
  let board;
  const modal = openModal({
    title: "核对战斗草案 · " + draft.name, wide: true, onClose: () => board?.destroy(),
    buildBody(body) {
      body.classList.add("enc-form");
      const field = el("div", { class: "tac-draft" });
      body.append(el("b", null, [map.name, map.rows[0].length + " × " + map.rows.length,
        "每格 " + (map.scale ?? 1) + " " + (map.unit || "m"), map.fog !== false ? "有迷雾" : "无迷雾"].join(" · ")), field);
      try {
        const scene = draftScene({ ...map, tokens: units.map(u => ({ ...u, name: cardName(view, u) })) }, view);
        board = mountBoard(field, cell => board.preview(cell.token, cell));
        board.update(scene, view);
        board.preview();
      } catch (e) { field.replaceChildren(hint(e.message)); }
      if (notes) body.append(el("div", { class: "enc-notes" }, notes));
      body.append(el("b", null, "参战名单 · " + units.length),
        hint("复杂控制、反应、缺少数值或需要额外判定的动作交主持处理。确认后按模板在新地图布阵，原先攻单位暂停，旧地图和棋子保留。"));
      for (const u of units) {
        const core = u.card ? view.game.cards.find(c => c.id === u.card)?.core : u.core;
        const score = initiativeText(u);
        const item = el("div", { class: "enc-item" },
          el("b", null, [cardName(view, u), sideNames[u.side], u.at, "先攻 " + score, u.hidden && "隐藏"].filter(Boolean).join(" · ")),
          hint(Object.entries(core || {}).map(([k,v]) => k + " " + v).join(" / ") || "未提供数值"));
        if (u.supplement) item.append(el("div", { class: "banner-alert warn" },
          "确认后补入本团角色卡 · " + Object.entries(u.supplement).map(([key,value]) => key + " " + value).join(" / ")));
        for (const a of u.actions || []) item.append(el("div", null,
          el("strong", null, a.name + (manualOnly(a) ? "（主持裁定）" : "")), " · ", actionText(a, map.unit || "m"),
          a.notes ? el("div", { class: "enc-notes" }, a.notes) : null));
        if (!u.actions?.length) item.append(hint("无预设动作，可手动掷骰。"));
        body.append(item);
      }
      if (capacityNote) body.prepend(el("div", { class: "banner-alert warn" }, capacityNote));
      if (starting) body.prepend(hint(waitingText));
      else if (blocked) body.prepend(hint("请先完成待裁定动作、结束战斗和先攻收集，再确认草案。"));
      if (noScore) body.prepend(el("div", { class: "banner-alert warn" },
        "有单位缺少先攻或敏捷依据。请在「编辑副本」中补上先攻值。"));
    },
    buildFooter(footer, close) {
      const discard = btn("丢弃", () => {
        if (window.confirm("丢弃这份战斗草案？")) send(discard, act, "discard", { id, revision }, "草案已丢弃", close);
      }, "discard");
      const confirm = btn("确认并布阵", () => send(confirm, act, "confirm", { id, revision },
        "已布阵，进入战斗轮后即可开始行动", close), "confirm", "btn-primary btn-sm");
      confirm.disabled = Boolean(blocked || noScore || (capacityNote && !templateStorage.automatic));
      const edit = btn("编辑副本", () => editing(draft), "edit");
      discard.disabled = edit.disabled = starting?.id === id;
      footer.append(discard, edit, confirm);
    },
  });
  modal.valid = next => next.game.encounters.starting?.id === starting?.id &&
    storageNote(next.game.encounters.templateStorage) === capacityNote &&
    next.game.encounters.drafts.some(d => d.id === id && d.revision === revision);
  modal.card.classList.add("enc-modal");
  return modal;
}

function storageNote(storage) {
  if (!storage || storage.count < storage.limit) return "";
  return storage.automatic
    ? "模板已满。AI 主持会在下次布阵成功时清理最早的一份闲置模板。"
    : "模板已满。请房主或真人主持先移除一份闲置模板，再确认布阵。";
}

function savedTemplates(data, manager, edit, act, open) {
  const storage = data.templateStorage;
  const list = manager ? data.templates : storage?.inactive;
  if (!list?.length) return null;
  const count = storage ? storage.count + "/" + storage.limit : list.length;
  const label = manager ? "已确认模板" : "清理旧模板";
  const details = el("details", { open, "data-testid": "encounter-saved" },
    el("summary", null, label + " · " + count),
    hint("按保存时间从早到晚排列。移除模板会保留原场景、棋子、角色卡和骰点。"));
  for (const [index, entry] of list.entries()) {
    const current = entry.id === data.active?.id;
    // The owner may be a player. Only use labels granted by the server.
    const name = manager ? entry.name : entry.sceneName || "已保存模板";
    const date = entry.savedAt && new Date(entry.savedAt * 1000).toLocaleString("zh-CN",
      { year: "numeric", month: "2-digit", day: "2-digit", hour: "2-digit", minute: "2-digit" });
    const title = manager ? name : (index + 1) + " · " + name;
    const remove = btn("移除", e => {
      if (window.confirm("移除「" + title + "」的已保存模板？原场景、棋子、角色卡和骰点都会保留。")) {
        send(e.currentTarget, act, "discard", { id: entry.id, revision: entry.revision }, "模板已移除");
      }
    }, "remove");
    remove.disabled = !!data.active?.waiting;
    remove.setAttribute("aria-label", "移除模板 " + title);
    details.append(row(el("span", null, title, date ? el("small", { class: "field-hint" }, date) : null),
      manager && btn("套用", () => edit(entry), "reuse"),
      current ? el("small", { class: "field-hint" }, "当前使用") : remove));
  }
  return details;
}

export function createEncounterPanel(act) {
  const root = el("div", { class: "tool-card enc-panel", hidden: true, "data-testid": "encounter-panel" });
  let view, digest, modal, scope;
  const edit = source => { modal = editEncounter(view, act, source); };
  function update(next) {
    view = next;
    const data = view?.game?.encounters;
    const manager = data && canManage(view);
    const ownerCleanup = !!data?.templateStorage?.inactive?.length;
    const player = !manager && (data?.playerReview || ownerCleanup) && isRoomWritable(view) && normalizeRuleset(view) !== "custom";
    const nextScope = JSON.stringify([view?.id, view?.me?.id, manager, player, data?.canRequest]);
    if (scope !== nextScope || (modal?.valid && !modal.valid(view))) {
      if (modal?.card.isConnected) modal.close();
      modal = null;
      digest = null;
      scope = nextScope;
    }
    if (!manager && !player) {
      if (modal?.card.isConnected) modal.close();
      root.hidden = true;
      root.replaceChildren();
      digest = null;
      return;
    }
    const { drafts = [], templates = [], requests = [], active, hosts = [], templateStorage } = data;
    const expanded = root.querySelector("[data-testid=encounter-saved]")?.open;
    const note = storageNote(templateStorage);
    function appendStorage() {
      const details = savedTemplates(data, manager, edit, act, expanded);
      if (note) root.append(el("div", { class: "banner-alert warn" }, note));
      if (details) root.append(details);
    }
    if (player) {
      const key = JSON.stringify([data, view.game.cards.map(c => [c.id,c.name,c.npc,c.seat])]);
      if (key === digest) return;
      digest = key;
      root.hidden = !data.canRequest && !data.reviews?.length && !ownerCleanup;
      root.replaceChildren();
      if (root.hidden) return;
      root.append(el("h3", { class: "tool-card-title" }, "战斗准备"));
      if (data.canRequest && !data.starting) {
        root.append(btn("交给 AI 生成", () => { modal = requestAI(view, act); }, "ai", "btn-room-accent btn-sm"));
        for (const req of requests) {
          const cancel = btn("取消请求", () => send(cancel, act, "cancel", { id: req.id }, "已取消请求"), "cancel-request");
          root.append(row(hint("等待 AI 主持生成 · " + req.cards.length + " 张卡"), cancel));
        }
      }
      appendStorage();
      if (data.starting) root.append(hint(waitingText));
      else root.append(...reviewItems(data.reviews || [], () => view, act, m => { modal = m; }));
      return;
    }
    const scene = view.scenes?.items?.find(s => s.id === active?.scene);
    const key = JSON.stringify([data.starting, drafts, templates, templateStorage, requests, hosts, active?.waiting, active?.pending, active?.id, scene?.tokens.map(t => [t.id,t.name])]);
    if (key === digest) return;
    digest = key;
    root.hidden = false;
    root.replaceChildren(el("div", { class: "tool-card-head" }, el("h3", { class: "tool-card-title" }, "战斗模板"),
      btn("手动新建", () => edit(), "new")),
      btn("交给 AI 生成", () => { modal = requestAI(view, act); }, "ai", "btn-room-accent btn-sm"));
    for (const req of requests) {
      const who = hosts.find(h => h.id === req.host)?.name || req.helperName || (req.host === "helper" ? "辅助 AI" : "AI 主持");
      const cancel = btn("取消请求", () => send(cancel, act, "cancel", { id: req.id }, "已取消请求"), "cancel-request");
      root.append(el("div", { class: "enc-item" }, row(el("span", null, "等待 " + who + " · " + req.cards.length + " 张卡"), cancel),
        req.brief && hint(req.brief), req.host === "helper" && hint(helperNote)));
    }
    if (data.starting) root.append(hint(waitingText));
    for (const d of drafts) root.append(row(el("span", null, d.name + " · " + d.units.length + " 人"),
      btn("核对草案", () => { modal = preview(view, act, d, edit); }, "preview", "btn-soft btn-xs")));
    appendStorage();
    const pending = rulings(active, scene, act);
    if (pending) root.append(pending);
  }
  return { el: root, update };
}
