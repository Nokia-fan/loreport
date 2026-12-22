/** Shared tactical view of the active native scene and the live initiative tracker. */
import { hasPerm, isRoomWritable, normalizeRuleset } from "./contract.js";
import { el, openModal, toast } from "./dom.js";
import { mountBoard, figure } from "./tactical-board.js";
import { canUploadArt, openArtLibrary } from "./tactical-assets.js";
import { personalTheme, sideNames, vitals } from "./tactical-grid.js";
import { button, cardControls, designMap, diceControls } from "./tactical-controls.js";

import { waitingControl } from "./encounter-rolls.js";
import { activeEffects, actionReceipt, actionText, manualOnly, rulings } from "./encounter-actions.js";

const systems = { dnd: "D&D", coc: "CoC", custom: "自定义" };
const actions = {
  inspect: ["查看", "查看"], move: ["移动", "移动"], melee: ["近战", "格斗"],
  ranged: ["远程", "射击"], area: ["范围", "范围"], heal: ["治疗", "急救"], buff: ["增益", "支援"],
};
const activeMap = view => view.scenes?.items?.find(s => s.id === view.scenes.active && s.tactical);
const box = (cls, ...children) => el("div", { class: "tac-" + cls }, children);
const chip = text => el("span", { class: "tac-tag" }, text);

// Recheck the binding on the server with all three IDs, even if the map
// changes while the confirmation is open. No character sheet is deleted.
export function confirmUnitRemoval(view, unit, token = null) {
  const scene = activeMap(view);
  const linked = hasPerm(view, "map") &&
    (token || scene?.tokens.find(t => t.initiative === unit.id));
  if (!linked) {
    return window.confirm(`确定从先攻表移除「${unit.name}」吗？`) ? { id: unit.id } : null;
  }
  const others = view.scenes.items.filter(s => s.tactical && s.id !== scene.id)
    .flatMap(s => s.tokens.filter(t => t.initiative === unit.id).map(t => ({ scene: s.id, token: t.id, name: s.name })));
  const message = `将「${linked.name}」移出当前地图，并从先攻表移除「${unit.name}」？角色卡会保留。` +
    (others.length ? `
还会移除以下 ${others.length} 张地图中绑定同一先攻单位的棋子：${others.map(o => o.name).join("、")}` : "");
  if (!window.confirm(message)) return null;
  const data = { id: unit.id, scene: scene.id, token: linked.id };
  if (others.length) data.also = others.map(({ scene, token }) => ({ scene, token }));
  return data;
}

export function createTacticalPanel({ act }) {
  const root = el("div", { class: "tool-card", hidden: true });
  let dialog, current, digest, library;
  function open() {
    const scene = activeMap(current);
    const modal = openModal({
      title: scene.name, wide: true, buildBody() {},
      onClose() {
        dialog?.destroy();
        dialog = null;
      },
    });
    modal.card.classList.add("tac-modal");
    dialog = mountBattle(modal, act, scene.id);
    dialog.update(current, scene);
  }
  return {
    el: root,
    update(view) {
      current = view;
      const scene = activeMap(view);
      const create = hasPerm(view, "map") && isRoomWritable(view);
      const upload = canUploadArt(view);
      const key = JSON.stringify([scene?.id, scene?.name, scene?.tokens.length, create, upload]);
      if (key !== digest) {
        digest = key;
        root.hidden = !scene && !create && !upload;
        if (root.hidden) root.replaceChildren();
        else {
          const heading = el("div", { class: "tool-card-head tac-heading" },
            el("h3", { class: "tool-card-title" }, "战棋地图"),
            upload ? button("战棋素材", () => { library = openArtLibrary(current, act); },
              { class: "btn-xs", "data-testid": "tactical-assets" }) : null,
            create ? button("新建战棋", () => designMap(current, act),
              { class: "btn-xs", "data-testid": "tactical-design" }) : null);
          root.replaceChildren(heading, scene ?
            button("展开战棋 · " + scene.name + "（" + scene.tokens.length + "）", open,
              { class: "btn-room-accent btn-sm", "data-testid": "tactical-open" }) :
            el("span", { class: "field-hint" }, create ? "从先攻表布阵，或粘贴 AI 生成的战棋地图。" :
              "可先上传背景、棋子和地形图片，供本团主持布图。"));
        }
      }
      library?.(view);
      dialog?.update(view, scene);
    },
  };
}

function mountBattle(modal, act, id) {
  const { card, body, close } = modal;
  const title = card.querySelector(".modal-title");
  const round = box("round");
  const turns = box("turns");
  title.after(round, turns);
  const roster = box("roster");
  const main = box("main");
  const board = mountBoard(main, pick);
  const profile = box("profile");
  const modes = box("modes");
  const hint = box("hint");
  const options = box("options");
  const result = el("output", { class: "tac-result", "aria-live": "polite" });
  const confirm = button("", perform, { class: "tac-confirm", "data-testid": "tactical-confirm" });
  const record = box("record");
  const queue = box("queue");
  const removal = box("removal");
  const skills = box("skills");
  const rulingsBox = box("rulings");
  const panel = box("panel", profile, skills, modes, hint, options, confirm, result, rulingsBox, record, queue, removal);
  main.append(panel);
  body.append(roster, main);
  let view, scene, game, system, grid, actor, target, routes, aim, dice;
  let mode = "inspect", digest, turnKey, settleKey, pending = false;
  let seen, actionIndex;
  const encounter = () => game.encounters?.active;
  function acting() {
    const active = encounter();
    if (!writable() || !actor || active?.waiting || active?.scene !== id || active.current !== actor.id ||
        game.mode !== "combat" || game.ended) return null;
    return active.actors.find(t => t.token === actor.id && t.canAct);
  }
  function renderSkills() {
    const available = acting();
    skills.replaceChildren();
    if (!available?.actions.length) return;
    const picker = el("select", { "aria-label": "角色动作", "data-testid": "encounter-action" },
      el("option", { value: "" }, "选择角色动作…"),
      available.actions.map((a, index) => {
        const used = available.used?.includes(a.slot || "action");
        return el("option", { value: index, disabled: used },
          a.name + (used ? " · 已用" : game.reaction || manualOnly(a) ? " · 交主持" : ""));
      }));
    picker.value = mode === "skill" ? String(actionIndex) : "";
    picker.addEventListener("change", () => {
      actionIndex = Number(picker.value);
      setMode(picker.value ? "skill" : "inspect");
    });
    skills.append(picker);
  }
  const writable = () => isRoomWritable(view) && view.me.role !== "observer";
  const manager = () => writable() && hasPerm(view, "map");
  const label = key => actions[key][system === "coc" ? 1 : 0];
  const unit = t => game.initiative.find(u => u.id === t?.initiative);
  const controlled = (t, types) => encounter()?.effects?.some(e => e.target === t?.id && types.includes(e.type));
  const canMove = () => !encounter()?.waiting && !!actor && !controlled(actor, ["stasis", "immobile", "restrained"]) &&
    writable() && (manager() || actor.canAct);
  const canRoll = () => !encounter()?.waiting && !!actor && writable() && (hasPerm(view, "combat") || actor.canAct);

  async function submit(op, data) {
    if (pending || !card.isConnected) return;
    pending = true;
    card.setAttribute("aria-busy", "true");
    confirm.disabled = true;
    try {
      return await act(op, data);
    } catch (err) {
      toast(err.message, "error");
      return null;
    } finally {
      pending = false;
      card.removeAttribute("aria-busy");
      if (card.isConnected) refresh();
    }
  }

  function pick(cell) {
    if (!cell || pending) return;
    if (mode === "inspect" && cell.token) {
      select(cell.token);
      return;
    }
    target = cell;
    result.textContent = "";
    refresh();
  }

  function select(t) {
    actor = t;
    setMode("inspect");
    renderActor();
  }

  function setMode(next) {
    mode = next;
    target = null;
    result.textContent = "";
    routes = mode === "move" ? grid.routes(actor) : null;
    if (mode === "skill" && acting()?.actions[actionIndex]?.range === 0) target = grid.cells.get(actor.at);
    if (mode !== "skill" && skills.firstChild) skills.firstChild.value = "";
    dice = mode !== "move" && mode !== "inspect" && mode !== "skill" ? diceControls(system, mode, refresh) : null;
    options.replaceChildren(...(dice ? [dice.el] : []));
    refresh();
  }

  function renderActor() {
    profile.replaceChildren();
    if (actor) {
      const { text, tags, ratio } = vitals(game, actor);
      profile.dataset.side = actor.side;
      profile.append(figure(actor, view), box("bio",
        el("small", null, (scene.current === actor.id ? "当前行动" : sideNames[actor.side]) + "  /  " + actor.at +
          (actor.size > 1 ? " · " + actor.size + "×" + actor.size : "")),
        el("strong", null, actor.name),
        text ? el("span", null, "生命  " + text) : null,
        ratio === null ? null : el("progress", { max: 1, value: ratio }),
        tags.length ? box("tags", tags.map(chip)) : null,
      ));
    }
    profile.hidden = !actor;
    removal.replaceChildren();
    if (actor && manager()) {
      const subject = actor;
      const linked = hasPerm(view, "combat") && unit(subject);
      const retire = button(linked ? "移出地图和先攻表" : "移出地图", () => {
        if (pending || subject !== actor || !retire.isConnected) return;
        if (linked) {
          const data = confirmUnitRemoval(view, linked, subject);
          if (data) submit("game.unit_remove", data);
        } else if (window.confirm(`确定从当前地图移除「${subject.name}」？先攻表和角色卡会保留。`)) {
          submit("scene.remove", { scene: id, collection: "tokens", id: subject.id });
        }
      }, { "data-testid": "tactical-retire" });
      removal.append(retire);
    }
    renderSkills();
    modes.replaceChildren(...Object.keys(actions).map(key =>
      button(label(key), () => setMode(key), { "data-mode": key, disabled: !actor && key !== "inspect" })));
    for (const node of roster.children) node.setAttribute("aria-pressed", String(node.dataset.id === actor?.id));
    refresh();
  }

  function refresh() {
    if (!grid) return;
    removal.hidden = mode !== "inspect" || !removal.childElementCount;
    for (const btn of modes.children) btn.setAttribute("aria-pressed", String(btn.dataset.mode === mode));
    const dest = target?.token;
    const info = dest && vitals(game, dest);
    aim = dice || mode === "skill" ? grid.aim(actor, target, dice?.radius(),
      mode === "skill" ? acting()?.actions[actionIndex]?.area : null) : null;
    board.preview(actor, target, routes, aim);
    const lines = [];
    let valid = false;
    const cell = target && [target.id, target.name, ...(target.marks || [])].join(" · ");
    if (mode === "inspect") {
      lines.push(cell || (actor ? "点选角色查看状态，选择行动后再点目标。" : "请在场景面板放置棋子或切换地图。"));
      if (!target) lines.push("每格 " + scene.scale + " " + scene.unit + (scene.tactical.diagonal ? " · 可斜行" : " · 仅直行"));
    } else if (mode === "move") {
      const route = routes.get(target);
      valid = canMove() && !!route && route.path.length <= 100;
      if (!canMove()) lines.push("当前仅可预览路径。");
      if (route) {
        const danger = route.path.some(p => grid.square(p, actor.size).some(c => c.kind === "hazard"));
        lines.push(cell, "消耗 " + route.cost + " 格 · " + +(route.cost * scene.scale).toFixed(3) + " " + scene.unit);
        if (route.path.length > 100) lines.push("路径超过 100 步，请分段移动。");
        if (danger) lines.push("途经危险地形，请主持裁定。");
      } else lines.push(target ? cell + " · 无法到达" : "点选蓝色可达格，预览移动路径。");
      confirm.textContent = !manager() && view.settings?.map_move_approval ? "申请移动" : "确认移动";
    } else if (mode === "skill") {
      const available = acting();
      const a = available?.actions[actionIndex];
      if (a) {
        const checkCover = !a.area && aim?.cover && !controlled(dest, ["cover"]) &&
          (a.kind === "damage" || a.check === "dnd" || (a.check === "save" && /敏捷|dex/i.test(a.attribute)));
        lines.push(actionText(a, scene.unit));
        if (a.notes) lines.push(a.notes);
        if (a.area ? target : dest) {
          const distance = +(aim.length * scene.scale).toFixed(3);
          if (a.area) lines.push("范围内可见目标 · " + (aim.affected.map(t => t.name).join("、") || "无"));
          lines.push((a.area ? target.id : dest.name) + " · " + distance + " " + scene.unit);
          if (a.range != null && distance > a.range) lines.push("超出动作距离");
          else if (aim.blocked || (a.area && ["fog", "void", "wall", "cover"].includes(target.kind))) lines.push("射线被阻挡");
          else if (dest && !a.area && a.effect?.maxSize && dest.size > a.effect.maxSize) lines.push("目标体型超过上限");
          else if (a.area && a.kind === "damage" && !aim.affected.length) lines.push("请选择至少包含一个目标的区域。");
          else {
            if (checkCover) lines.push("途经掩体 · 交主持核对修正");
            valid = !available.used?.includes(game.reaction ? "reaction" : (a.slot || "action"));
          }
        } else if (a.area) lines.push(a.area.shape === "square" ? "点选方形区域的左上格。" : "点选区域中心格。");
        else lines.push("点选棋子或上方头像作为目标。");
        confirm.textContent = (game.reaction || manualOnly(a) || checkCover
          ? "交主持裁定" : "使用") + " · " + a.name;
      } else lines.push("当前无法使用此动作。");
    } else {
      const privateOnly = scene.visibility !== "all" || scene.fog ||
        [actor, ...(aim?.affected || [])].some(t => t && (t.visibility !== "all" || unit(t)?.hidden));
      dice.privacy(privateOnly);
      if (aim) {
        const far = aim.length > dice.range();
        const detail = dest ? [dest.name, info.text, ...info.tags].filter(Boolean).join(" · ") : target.name;
        lines.push(target.id + "  " + detail, aim.length + " 格 · " + +(scene.scale * aim.length).toFixed(3) + " " + scene.unit);
        if (aim.blocked) lines.push("射线被墙、边界或迷雾挡住");
        else if (aim.cover) lines.push(system === "coc" ? "途经掩体 · 核对惩罚骰" : "途经掩体 · 核对防御");
        if (far) lines.push("超出设定距离");
        if (mode === "area") {
          const allies = aim.affected.filter(t => t.side === actor.side);
          lines.push("范围内 " + (aim.affected.map(t => t.name).join("、") || "无可见单位"));
          if (allies.length) lines.push("含同阵营 " + allies.length + " 人");
        }
        valid = canRoll() && !far && !aim.blocked && !["fog", "wall", "void"].includes(target.kind) &&
          (mode === "area" || Boolean(dest)) && (dest !== actor || !["melee", "ranged"].includes(mode));
      } else lines.push(mode === "area" ? "点选中心格，查看覆盖范围与友军。" : "点选" + label(mode) + "目标。");
      if (!canRoll()) lines.push("当前仅可预览。");
      confirm.textContent = label(mode) + " · 掷骰";
    }
    hint.replaceChildren(...lines.map(s => el("span", null, s)));
    confirm.hidden = mode === "inspect";
    confirm.disabled = pending || !valid;
    const linked = (dest ? info : actor && vitals(game, actor))?.card;
    const key = [linked?.id, linked?.name, linked?.resources?.hp, Boolean(linked?.core), writable()].join("/");
    if (key !== settleKey) {
      settleKey = key;
      const edit = writable() && cardControls(linked, submit);
      record.replaceChildren(...(edit ? [edit] : []));
    }
  }

  async function perform() {
    if (pending || confirm.disabled || !target) return;
    if (mode === "move") {
      const reply = await submit("scene.move", { scene: id, id: actor.id, to: target.id });
      if (!reply) return;
      setMode("inspect");
      result.textContent = (reply.pending ? "已申请移动至 " : "已移动至 ") + reply.to + " · " + reply.cost + " 格";
    } else if (mode === "skill") {
      const active = encounter();
      const skill = acting()?.actions[actionIndex];
      if (!skill || (!skill.area && !target.token)) return;
      const reply = await submit("game.encounter_act", {
        id: active.id, scene: id, actor: actor.id, ...(skill.area ? {} : { target: target.token.id }), to: target.id,
        action: actionIndex, turn: active.turn,
      });
      if (!reply || !card.isConnected) return;
      setMode("inspect");
      result.textContent = actionReceipt(reply);
    } else if (aim) {
      const action = mode, who = actor.id;
      let data;
      try {
        data = dice.data("战棋 · " + label(action));
        data.tactical = { scene: id, actor: who, to: target.id, mode: action };
        if (action === "area") data.tactical.radius = dice.radius();
        else data.tactical.target = target.token.id;
      } catch (err) {
        toast(err.message, "error");
        return;
      }
      const roll = await submit("game.roll", data);
      if (!roll || !card.isConnected || who !== actor?.id) return;
      const text = roll.total == null ? "已提交" : [roll.expression, "→", roll.total, roll.result].filter(s => s != null).join(" ");
      result.textContent = text + " · 由主持确认结算";
    }
  }

  function renderTurns() {
    const live = game.mode === "combat";
    const admin = writable() && hasPerm(view, "combat");
    const current = game.initiative.find(u => u.id === game.current);
    const reaction = game.reaction;
    const responder = view.seats.find(s => s.id === reaction?.seat);
    round.textContent = [
      systems[system], live ? "第 " + game.round + " 轮" : "自由探索",
      reaction ? (responder?.name || "临时") + " 响应" : current?.name,
      game.ended ? "已结束" : "",
    ].filter(Boolean).join(" · ");
    turns.replaceChildren();
    if (!writable()) return;
    const wait = waitingControl(game.encounters?.starting || encounter(), admin && hasPerm(view, "cards") && manager(), submit);
    if (wait) { turns.append(wait); return; }
    if (reaction) {
      if (admin || reaction.seat === view.me.id) turns.append(
        button("结束响应", () => submit("game.reaction", { complete: true })));
    } else if (live) {
      if (admin) turns.append(button(current ? "下一位" : "开始行动", () => submit("game.next", {})));
      if (!game.ended && current && (admin || [current.seat, current.controller].includes(view.me.id))) {
        turns.append(button("结束行动", () => submit("game.end_turn", {})));
      }
    } else if (admin && game.initiative.length) {
      turns.append(button("进入战斗", () => submit("game.mode", { mode: "combat" })));
    }
  }

  function update(next, map) {
    if (!map || map.id !== id) {
      close();
      return;
    }
    view = next;
    game = view.game;
    system = normalizeRuleset(view);
    const key = JSON.stringify([map, personalTheme(view, map), system, game.initiative, game.current,
      game.cards.map(({ id, name, avatar, core, resources, statuses, hp, hpMax, condition }) =>
        [id, name, avatar, core, resources, statuses, hp, hpMax, condition]),
      view.seats.map(s => [s.id, s.avatar, s.name]), game.mode, game.round,
      game.ended, game.reaction, game.encounters?.active, view.me.permissions, view.me.role, view.settings?.map_move_approval, writable()]);
    if (key === digest) return;
    digest = key;
    const incoming = JSON.stringify([map.current, game.mode, game.round, game.reaction, system, encounter()?.turn, encounter()?.id, encounter()?.waiting]);
    const changed = turnKey !== incoming;
    turnKey = incoming;
    scene = map;
    title.textContent = map.name;
    renderTurns();
    grid = board.update(scene, view);
    const find = id => scene.tokens.find(t => t.id === id);
    const active = game.reaction ? find(encounter()?.current) || scene.tokens.find(t => t.seat === game.reaction.seat) : find(map.current);
    const before = actor;
    actor = (!changed && find(actor?.id)) || active || scene.tokens.find(t => t.seat === view.me.id) || scene.tokens[0];
    const priorTarget = target?.token?.id;
    target = target && grid.cells.get(target.id);
    // Never retarget a single-target check to a different occupant after a live update.
    if ((dice || mode === "skill") && mode !== "area" && !(mode === "skill" && acting()?.actions[actionIndex]?.area) && priorTarget && target?.token?.id !== priorTarget) {
      target = null;
      result.textContent = "目标位置已变，请重新选择。";
    }
    if (changed || before?.id !== actor?.id || before?.at !== actor?.at) setMode("inspect");
    else if (mode === "move") routes = grid.routes(actor);
    const order = new Map(game.initiative.map((u, i) => [u.id, i]));
    const sorted = [...scene.tokens].sort((a, b) => (order.get(a.initiative) ?? Infinity) - (order.get(b.initiative) ?? Infinity));
    roster.replaceChildren(...sorted.map(t => {
      const life = vitals(game, t);
      return button([figure(t, view), box("mini", el("b", null, t.name), el("small", null, t.at + (life.text ? " · " + life.text : "")))],
        () => {
          if (dice || mode === "skill") pick(grid.cells.get(t.at));
          else { select(t); board.focus(); }
        }, {
          "data-id": t.id, "data-side": t.side, title: t.name,
          class: t.id === scene.current ? "is-current" : "",
        });
    }));
    const decisions = writable() && encounter()?.scene === id && rulings(encounter(), scene, submit);
    const effects = encounter()?.scene === id && activeEffects(encounter(), scene, !encounter().waiting && manager() && hasPerm(view, "cards") && hasPerm(view, "combat"), submit);
    rulingsBox.replaceChildren(...[decisions, effects].filter(Boolean));
    queue.replaceChildren(...scene.proposals.map(p => {
      const end = grid.fromXY(p.path.at(-1));
      const decide = decision => submit("scene.approve", { scene: id, id: p.id, decision });
      return box("proposal", el("span", null, (find(p.token)?.name || "棋子") + " → " + end?.id + " · " + p.cost + " 格"),
        manager() ? [button("批准", () => decide("accept")), button("拒绝", () => decide("reject"))] : "待审批");
    }));
    renderActor();
    // Replay only new cues the server linked to a roll this seat can see.
    const rolls = new Map(game.rolls.map(r => [r.id, r]));
    if (seen) {
      for (const effect of map.effects || []) {
        const roll = rolls.get(effect.roll);
        if (!roll || seen.has(roll.id)) continue;
        const shot = grid.aim(find(effect.actor), grid.cells.get(effect.to), effect.radius);
        board.play(shot, effect.mode, roll.total);
        if (roll.seat !== view.me.id) {
          result.textContent = [find(effect.actor)?.name, label(effect.mode), "→", roll.total, roll.result].filter(v => v != null).join(" ");
        }
      }
    }
    seen = new Set(rolls.keys());
  }

  return { update, destroy: board.destroy };
}
