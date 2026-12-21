/** Shared tactical view of the active native scene and the live initiative tracker. */
import { hasPerm, isRoomWritable, normalizeRuleset } from "./contract.js";
import { el, openModal, toast } from "./dom.js";
import { mountBoard, figure } from "./tactical-board.js";
import { sideNames, vitals } from "./tactical-grid.js";
import { button, cardControls, designMap, diceControls } from "./tactical-controls.js";

const systems = { dnd: "D&D", coc: "CoC", custom: "自定义" };
const actions = {
  inspect: ["查看", "查看"], move: ["移动", "移动"], melee: ["近战", "格斗"],
  ranged: ["远程", "射击"], area: ["范围", "范围"], heal: ["治疗", "急救"], buff: ["增益", "支援"],
};
const activeMap = view => view.scenes?.items?.find(s => s.id === view.scenes.active && s.tactical);
const box = (cls, ...children) => el("div", { class: "tac-" + cls }, children);
const chip = text => el("span", { class: "tac-tag" }, text);

export function createTacticalPanel({ act }) {
  const root = el("div", { class: "tool-card", hidden: true });
  let dialog, current, digest;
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
      const key = JSON.stringify([scene?.id, scene?.name, scene?.tokens.length, create]);
      if (key !== digest) {
        digest = key;
        root.hidden = !scene && !create;
        if (root.hidden) root.replaceChildren();
        else {
          const heading = el("div", { class: "tool-card-head" },
            el("h3", { class: "tool-card-title" }, "战棋地图"),
            create ? button("新建战棋", () => designMap(current, act),
              { class: "btn-xs", "data-testid": "tactical-design" }) : null);
          root.replaceChildren(heading, scene ?
            button("展开战棋 · " + scene.name + "（" + scene.tokens.length + "）", open,
              { class: "btn-room-accent btn-sm", "data-testid": "tactical-open" }) :
            el("span", { class: "field-hint" }, "从先攻表布阵，或粘贴 AI 生成的战棋地图。"));
        }
      }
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
  const panel = box("panel", profile, modes, hint, options, confirm, result, record, queue);
  main.append(panel);
  body.append(roster, main);
  let view, scene, game, system, grid, actor, target, routes, aim, dice;
  let mode = "inspect", digest, turnKey, settleKey, pending = false;
  let seen;
  const writable = () => isRoomWritable(view) && view.me.role !== "observer";
  const manager = () => writable() && hasPerm(view, "map");
  const label = key => actions[key][system === "coc" ? 1 : 0];
  const unit = t => game.initiative.find(u => u.id === t?.initiative);
  const myTurn = () => {
    if (!actor || !writable()) return false;
    if (game.reaction) return actor.seat === view.me.id && game.reaction.seat === view.me.id;
    if (game.mode !== "combat") return actor.seat === view.me.id;
    const u = game.initiative.find(u => u.id === game.current);
    return !game.ended && scene.current === actor.id && (u?.controller || u?.seat) === view.me.id;
  };
  const canMove = () => !!actor && (manager() || (myTurn() && actor.seat === view.me.id));
  const canRoll = () => !!actor && writable() && (hasPerm(view, "combat") || myTurn());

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
    dice = mode !== "move" && mode !== "inspect" ? diceControls(system, mode, refresh) : null;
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
    modes.replaceChildren(...Object.keys(actions).map(key =>
      button(label(key), () => setMode(key), { "data-mode": key, disabled: !actor && key !== "inspect" })));
    for (const node of roster.children) node.setAttribute("aria-pressed", String(node.dataset.id === actor?.id));
    refresh();
  }

  function refresh() {
    if (!grid) return;
    for (const btn of modes.children) btn.setAttribute("aria-pressed", String(btn.dataset.mode === mode));
    const dest = target?.token;
    const info = dest && vitals(game, dest);
    aim = dice ? grid.aim(actor, target, dice.radius()) : null;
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
    const key = JSON.stringify([map, system, game.initiative, game.current,
      game.cards.map(({ id, name, avatar, core, resources, statuses, hp, hpMax, condition }) =>
        [id, name, avatar, core, resources, statuses, hp, hpMax, condition]),
      view.seats.map(s => [s.id, s.avatar, s.name]), game.mode, game.round,
      game.ended, game.reaction, view.me.permissions, view.me.role, view.settings?.map_move_approval, writable()]);
    if (key === digest) return;
    digest = key;
    const incoming = JSON.stringify([map.current, game.mode, game.round, game.reaction, system]);
    const changed = turnKey !== incoming;
    turnKey = incoming;
    scene = map;
    title.textContent = map.name;
    renderTurns();
    grid = board.update(scene, view);
    const find = id => scene.tokens.find(t => t.id === id);
    const active = game.reaction ? scene.tokens.find(t => t.seat === game.reaction.seat) : find(map.current);
    const before = actor;
    actor = (!changed && find(actor?.id)) || active || scene.tokens.find(t => t.seat === view.me.id) || scene.tokens[0];
    const priorTarget = target?.token?.id;
    target = target && grid.cells.get(target.id);
    // Never retarget a single-target check to a different occupant after a live update.
    if (dice && mode !== "area" && priorTarget && target?.token?.id !== priorTarget) {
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
          if (dice) pick(grid.cells.get(t.at));
          else { select(t); board.focus(); }
        }, {
          "data-id": t.id, "data-side": t.side, title: t.name,
          class: t.id === scene.current ? "is-current" : "",
        });
    }));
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
