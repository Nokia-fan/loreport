/** Isometric presentation only. All inputs are seat projections. */
import { clear, el } from "./dom.js";
import { hasPerm } from "./contract.js";
import { artNames, artURL, gridFor, isUpload, personalTheme, vitals } from "./tactical-grid.js";

const px = n => n + "px";
const point = p => ({ left: px(p.left), top: px(p.top) });
export function figure(t, view) {
  const art = isUpload(t.art) ? "uploaded" : Object.hasOwn(artNames, t.art) ? t.art : "pin";
  const sprite = el("span", { class: "tac-art tac-" + art, "aria-hidden": "true" });
  if (art === "uploaded" || ["nurse", "civilian", "officer", "cultist"].includes(art)) {
    const url = artURL(view, "token", t.art);
    if (url) sprite.style.backgroundImage = 'url("' + url + '")';
    sprite.classList.add("tac-cutout");
  }
  if (art === "pin") {
    sprite.textContent = [...t.name][0];
    const { card } = vitals(view.game, t);
    const src = card?.avatar || view.seats.find(s => s.id === t.seat)?.avatar;
    if (/^\/api\/avatars\/[0-9a-f]{24}$/.test(src)) {
      const img = el("img", { src, alt: "", onError: () => img.remove() });
      sprite.append(img);
    }
  }
  return sprite;
}

function setBackground(field, scene, view) {
  const personal = !hasPerm(view, "map") && personalTheme(view, scene);
  const key = personal || scene.tactical.theme;
  const masked = key === "masked" && /^[0-9a-f]{32}$/.test(scene.id) && /^[0-9a-f]{24}$/.test(view.id);
  // Only the server knows which pixels can be shown. Refresh on changed
  // coverage even when an initiative visibility change kept the scene revision.
  const version = masked ? scene.tactical.rows.join("").split("").reduce(
    (n, s) => (Math.imul(n, 31) + Number(s === "?")) >>> 0, 0) : 0;
  const url = masked ? "/api/rooms/" + view.id + "/tactical-backgrounds/" + scene.id +
    "?rev=" + Number(scene.revision) + "&v=" + version : artURL(view, "background", key);
  field.dataset.theme = isUpload(key) ? "uploaded" : key;
  if (url) field.style.setProperty("--world", 'url("' + url + '")');
  else field.style.removeProperty("--world");
}

function line(a, b, cls) {
  const x = b.left - a.left, y = b.top - a.top;
  return el("i", {
    class: cls, style: { ...point(a), width: px(Math.hypot(x, y)), transform: "rotate(" + Math.atan2(y, x) + "rad)" },
  });
}

export function mountBoard(parent, pick) {
  const plane = el("div", { class: "tac-plane" });
  const size = el("div", { class: "tac-sizer" }, plane);
  const port = el("div", { class: "tac-port", tabIndex: 0, "aria-label": "战场，可滚动查看" }, size);
  const layer = el("div", { class: "tac-traces" });
  const field = el("div", { class: "tac-field" }, port);
  const readout = el("output", { class: "tac-readout" });
  const buttons = el("div", { class: "tac-zoom" });
  field.append(readout, buttons);
  parent.append(field);
  let grid, scene, actor, scale = 1, zoom = null, drag;
  const cells = new Map(), tokens = new Map();

  function resize(focus) {
    if (!grid || !port.clientWidth || !port.clientHeight) return;
    const { clientWidth: w, clientHeight: h } = port;
    const fit = Math.min(w / grid.width, h / grid.height);
    // Fit the occupied area on narrow screens, retaining an explicit full-map view.
    const points = scene.tokens.map(grid.center);
    const xs = points.map(p => p.left), ys = points.map(p => p.top);
    const mid = { left: grid.width / 2, top: grid.height / 2 };
    let next = Math.min(2.2, fit * (zoom || 1));
    if (zoom === null && points.length) {
      const spanX = Math.max(...xs) - Math.min(...xs) + 154;
      const spanY = Math.max(...ys) - Math.min(...ys) + 270;
      next = Math.max(next, Math.min(0.86, w / spanX, h / spanY));
      mid.left = (Math.min(...xs) + Math.max(...xs)) / 2;
      mid.top = (Math.min(...ys) + Math.max(...ys)) / 2 - 46;
    }
    const anchor = {
      left: (port.scrollLeft + w / 2 - plane.offsetLeft) / scale,
      top: (port.scrollTop + h / 2 - plane.offsetTop) / scale,
    };
    scale = next;
    plane.style.setProperty("--name-size", px(Math.min(25, Math.max(16, 11 / scale))));
    const sw = grid.width * scale, sh = grid.height * scale;
    Object.assign(size.style, { width: px(Math.max(sw, w)), height: px(Math.max(sh, h)) });
    Object.assign(plane.style, {
      width: px(grid.width), height: px(grid.height), transform: "scale(" + scale + ")",
      left: px(Math.max(0, (w - sw) / 2)), top: px(Math.max(0, (h - sh) / 2)),
    });
    const center = focus ? zoom === null ? mid : actor ? grid.center(actor) : mid : anchor;
    port.scrollLeft = center.left * scale + plane.offsetLeft - w / 2;
    port.scrollTop = center.top * scale + plane.offsetTop - h / 2;
  }
  function changeZoom(action) {
    if (!grid) return;
    const fit = Math.min(port.clientWidth / grid.width, port.clientHeight / grid.height);
    if (action === "fit") zoom = 1;
    else if (action === "focus") zoom = Math.max(1, 0.8 / fit);
    else zoom = Math.min(2.2 / fit, Math.max(1, scale / fit * action));
    resize(action === "focus" || action === "fit");
  }
  const labels = el("button", {
    type: "button", title: "显示格号", "aria-pressed": "false",
    onClick: () => labels.setAttribute("aria-pressed", String(plane.classList.toggle("is-labelled"))),
  }, "格号");
  buttons.append(labels);
  for (const [label, action, desc] of [
    ["−", 0.78, "缩小"], ["全图", "fit", "查看全图"], ["聚焦", "focus", "聚焦角色"], ["＋", 1.28, "放大"],
  ]) {
    buttons.append(el("button", { type: "button", title: desc, "aria-label": desc, onClick: () => changeZoom(action) }, label));
  }
  const observer = new ResizeObserver(() => resize(true));
  observer.observe(port);
  port.addEventListener("pointerdown", e => {
    if (e.pointerType !== "mouse" || e.button !== 0) return;
    drag = { x: e.clientX, y: e.clientY, left: port.scrollLeft, top: port.scrollTop };
  });
  port.addEventListener("pointermove", e => {
    if (!drag || !e.buttons) return;
    const dx = drag.x - e.clientX, dy = drag.y - e.clientY;
    if (Math.hypot(dx, dy) < 5 && !drag.moving) return;
    port.setPointerCapture(e.pointerId);
    drag.moving = true;
    port.scrollTo(drag.left + dx, drag.top + dy);
  });
  port.addEventListener("pointercancel", () => { drag = null; });
  port.addEventListener("pointerup", () => { drag = null; });
  plane.addEventListener("click", e => {
    const item = e.target.closest("[data-cell]");
    if (item) pick(grid.cells.get(item.dataset.cell));
  });
  plane.addEventListener("pointerover", e => {
    const cell = grid?.cells.get(e.target.closest("[data-cell]")?.dataset.cell);
    if (cell) readout.textContent = describe(cell);
  });

  function describe(cell) {
    return [cell.id, cell.name, cell.token?.name, ...(cell.marks || [])].filter(Boolean).join(" · ");
  }
  function update(next, view) {
    const first = scene?.id !== next.id;
    scene = next;
    const battle = view.game?.encounters?.active;
    grid = gridFor(scene, battle?.scene === scene.id ? battle.zones : []);
    setBackground(field, scene, view);
    const active = new Set();
    for (const cell of grid.cells.values()) {
      let node = cells.get(cell.id);
      if (!node) {
        node = el("button", {
          type: "button", class: "tac-tile", "data-cell": cell.id,
          tabIndex: -1,
        });
        cells.set(cell.id, node);
        plane.append(node);
      }
      active.add(cell.id);
      Object.assign(node.style, point(cell));
      node.dataset.kind = cell.kind;
      node.classList.toggle("is-web", !!cell.web);
      node.title = describe(cell);
      node.setAttribute("aria-label", node.title);
      node.hidden = cell.kind === "void";
      node.dataset.note = cell.marks?.length ? "◆" : /^[A-Z]$/.test(cell.symbol) ? cell.symbol : "";
      let prop = node.nextElementSibling;
      if (!prop?.classList.contains("tac-prop")) prop = null;
      if (cell.kind !== "void" && (cell.art || ["cover", "wall", "difficult", "hazard"].includes(cell.kind))) {
        if (!prop) {
          prop = el("span", { class: "tac-prop" });
          node.after(prop);
        }
        prop.dataset.kind = cell.kind;
        const url = artURL(view, "terrain", cell.art);
        prop.classList.toggle("tac-decor", Boolean(url));
        prop.style.backgroundImage = url ? 'url("' + url + '")' : "";
        Object.assign(prop.style, point(cell), { zIndex: 10 + cell.x + cell.y });
      } else prop?.remove();
    }
    for (const [id, node] of cells) if (!active.has(id)) {
      if (node.nextElementSibling?.classList.contains("tac-prop")) node.nextElementSibling.remove();
      node.remove();
      cells.delete(id);
    }
    for (const [id, node] of tokens) if (!scene.tokens.some(t => t.id === id)) {
      node.remove();
      tokens.delete(id);
    }
    for (const t of scene.tokens) {
      let node = tokens.get(t.id);
      if (!node) {
        node = el("button", { type: "button", class: "tac-unit" });
        tokens.set(t.id, node);
        plane.append(node);
      }
      const life = vitals(view.game, t);
      const anchor = grid.cells.get(t.at);
      const size = Math.min(2.15, 1 + 0.46 * (t.size - 1));
      Object.assign(node.style, point(grid.center(t)), {
        width: px(68 * size), height: px(122 * size),
        zIndex: 11 + anchor.x + anchor.y + 2 * (t.size - 1),
      });
      node.dataset.side = t.side;
      node.dataset.cell = t.at;
      node.dataset.unit = t.id;
      node.title = [t.name, t.at, life.text, ...life.tags].filter(Boolean).join(" · ");
      node.setAttribute("aria-label", node.title);
      node.classList.toggle("is-current", scene.current === t.id);
      node.classList.toggle("is-out", life.unit?.active === false);
      node.replaceChildren(figure(t, view), el("span", { class: "tac-name" }, t.name,
        life.ratio !== null ? el("i", { style: { width: life.ratio * 100 + "%" } }) : null));
    }
    plane.append(layer);
    if (first) zoom = null;
    return grid;
  }

  function preview(selected, target, routes, aim) {
    const focus = actor?.id !== selected?.id;
    actor = selected;
    const route = routes?.get(target);
    const dest = new Set(route ? grid.square(target, actor.size) : []);
    plane.classList.toggle("is-moving", Boolean(routes));
    clear(layer);
    for (const [id, node] of cells) {
      const cell = grid.cells.get(id);
      node.classList.toggle("is-own", !!actor && cell.token === actor);
      node.classList.toggle("is-reachable", routes?.has(cell) || false);
      node.classList.toggle("is-zone", aim?.area.includes(cell) || false);
      node.classList.toggle("is-target", cell === target || dest.has(cell));
    }
    for (const [id, node] of tokens) node.classList.toggle("is-selected", actor?.id === id);
    if (route) {
      let last = grid.cells.get(actor.at);
      for (const step of route.path) {
        layer.append(line(last, step, "tac-trace"));
        last = step;
      }
    } else if (aim?.length) layer.append(line(aim.a, aim.b, "tac-trace" + (aim.blocked ? " is-blocked" : "")));
    readout.textContent = target ? describe(target) : actor ? actor.at + " · " + actor.name : "点选格子";
    resize(focus);
  }

  function play(aim, mode, result) {
    if (!aim || !plane.isConnected) return;
    const fx = el("div", { class: "tac-fx", "data-fx": mode });
    fx.append(line(aim.a, aim.b, "tac-travel"));
    for (const cell of aim.area) fx.append(el("i", { class: "tac-wave", style: point(cell) }));
    fx.append(el("strong", { style: point(aim.b) }, result));
    plane.append(fx);
    setTimeout(() => fx.remove(), 1500);
  }
  return { update, preview, play, focus: () => changeZoom("focus"), destroy: () => observer.disconnect() };
}
