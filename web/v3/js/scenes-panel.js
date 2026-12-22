/**
 * Loreport V3 — Scenes Panel (Interactive Tactical Map + Investigation Clue Board)
 * - Persistent map surface keyed on scene.revision (no image flicker or dropped clicks)
 * - Visibility controls (all / GM-only / selected seats) across scenes, tokens, marks, nodes, edges
 * - Square & hex grid overlays, freehand drawing tool, token edit/delete, honest move approval
 * - Interactive clue board: drag-to-move cards, zoom/pan with pointer capture, editable edge labels
 */

import { api } from "./api.js";
import { hasPerm, isRoomWritable } from "./contract.js";
import { clear, el, openModal, toast } from "./dom.js";
import { choices, sideNames } from "./tactical-grid.js";

const NODE_KIND_LABELS = {
  clue: "线索",
  person: "人物",
  location: "地点",
  group: "组织",
  note: "便笺",
};

const MARK_KIND_LABELS = {
  mark: "普通标记",
  terrain: "地形标记",
  secret: "秘密标记（仅主持）",
};

const MAX_MAP_BYTES = 4 * 1024 * 1024;
const SVG_NS = "http://www.w3.org/2000/svg";

function createVisibilityControl(view, initialVis = "all", labelText = "可见范围") {
  const initialMode = initialVis === "all"
    ? "all"
    : Array.isArray(initialVis) && initialVis.length === 0
      ? "gm"
      : "custom";
  const selectedIds = new Set(Array.isArray(initialVis) ? initialVis : []);
  const modeSel = el(
    "select",
    null,
    el("option", { value: "all", selected: initialMode === "all" }, "全员可见 (all)"),
    el("option", { value: "gm", selected: initialMode === "gm" }, "仅主持可见"),
    el("option", { value: "custom", selected: initialMode === "custom" }, "指定席位可见")
  );
  const seatChecks = new Map();
  const seatList = el(
    "div",
    { style: { display: "grid", gridTemplateColumns: "repeat(2, minmax(0, 1fr))", gap: "6px", marginTop: "4px" } },
    (view?.seats || []).map((s) => {
      const cb = el("input", { type: "checkbox", checked: selectedIds.has(s.id) });
      seatChecks.set(s.id, cb);
      return el("label", { class: "checkbox-row" }, cb, s.name);
    })
  );
  const syncVisibilitySeats = () => {
    seatList.hidden = modeSel.value !== "custom";
  };
  modeSel.addEventListener("change", syncVisibilitySeats);
  syncVisibilitySeats();

  const field = el(
    "div",
    { class: "field" },
    el("span", { class: "field-label" }, labelText),
    modeSel,
    seatList
  );

  return {
    el: field,
    getValue() {
      if (modeSel.value === "all") return "all";
      if (modeSel.value === "gm") return [];
      return [...seatChecks.entries()].filter(([, cb]) => cb.checked).map(([id]) => id);
    },
  };
}

function downsamplePath(points, maxCount = 96) {
  if (points.length <= maxCount) return points;
  const out = [];
  const step = (points.length - 1) / (maxCount - 1);
  for (let i = 0; i < maxCount; i++) {
    out.push(points[Math.round(i * step)]);
  }
  return out;
}

export function createScenesPanel({ roomId, act }) {
  let currentView = null;
  let localSceneId = null;
  let followActive = true;
  let mapTool = "move"; // "move" | "ping" | "mark" | "draw" | "fog_reveal" | "fog_cover"
  let selectedTokenId = null;
  let boardPan = { x: 0, y: 0, zoom: 1 };
  let isInteracting = false;
  let deferredView = null;
  let resettingFog = false;

  // Digests to prevent unnecessary DOM teardown
  let lastHeaderDigest = "";
  let mountedSceneMode = ""; // "none" | "map" | "board"
  let mountedMapImgKey = "";
  let mountedGridKey = "";
  let lastMapOverlayDigest = "";
  let lastBoardDigest = "";

  const root = el("div", {
    style: { display: "flex", flexDirection: "column", gap: "12px" },
    "data-testid": "panel-scenes",
  });

  const headerHost = el("div", { style: { display: "flex", flexDirection: "column", gap: "8px" } });
  const bodyHost = el("div", { style: { display: "flex", flexDirection: "column", gap: "10px" } });
  root.append(headerHost, bodyHost);

  // ---- Persistent Map DOM (never torn down on token selection or tool switch!) ----
  const mapToolBarHost = el("div", { style: { display: "flex", flexWrap: "wrap", gap: "5px", alignItems: "center" } });
  const mapSelectedBar = el("div", { class: "map-selected-bar", hidden: true });
  const mapErrorBar = el("div", { class: "banner-alert error", hidden: true });
  const mapImg = el("img", { class: "map-image", alt: "地图", draggable: "false" });
  const gridLayerHost = el("div", { style: { position: "absolute", inset: "0", pointerEvents: "none" } });
  const drawPreviewSvg = document.createElementNS(SVG_NS, "svg");
  drawPreviewSvg.setAttribute("class", "map-grid-svg");
  drawPreviewSvg.setAttribute("viewBox", "0 0 1000 1000");
  drawPreviewSvg.setAttribute("preserveAspectRatio", "none");
  const tokensMarksLayer = el("div", { class: "map-overlay", "data-testid": "map-overlay" });
  const mapSurface = el(
    "div",
    { class: "map-surface", "data-testid": "map-surface", "data-ready": "0" },
    mapImg,
    gridLayerHost,
    drawPreviewSvg,
    tokensMarksLayer
  );
  const mapViewport = el("div", { class: "map-viewport" }, mapSurface);
  const mapMetaHint = el("div", { class: "field-hint" });
  const mapProposalsHost = el("div", { style: { display: "flex", flexDirection: "column", gap: "6px" } });
  const mapCard = el(
    "div",
    { class: "tool-card" },
    mapToolBarHost,
    mapErrorBar,
    mapViewport,
    mapSelectedBar,
    mapMetaHint,
    mapProposalsHost
  );

  // Map image ratio & error handling
  const readMapRatio = () => {
    const { naturalWidth: width, naturalHeight: height } = mapImg;
    if (width && height) {
      mapSurface.style.width = `${Math.min(1, width / height) * 100}%`;
      mapSurface.style.aspectRatio = `${width} / ${height}`;
      mapSurface.dataset.ready = "1";
      mapErrorBar.hidden = true;
    }
  };
  mapImg.addEventListener("load", readMapRatio);
  mapImg.addEventListener("error", () => {
    mapSurface.dataset.ready = "0";
    clear(mapErrorBar);
    mapErrorBar.append(
      el("span", null, "底图加载失败，请检查网络连接。"),
      el("button", {
        type: "button",
        class: "btn-xs",
        onClick: () => {
          const scene = getActiveScene();
          if (!scene) return;
          mapErrorBar.hidden = true;
          mapImg.src = api.mapImageUrl(roomId, scene.id, `${scene.revision ?? 0}-retry-${Date.now()}`);
        },
      }, "重试")
    );
    mapErrorBar.hidden = false;
  });

  function isSceneAdmin(view) {
    return hasPerm(view, "map") && isRoomWritable(view);
  }

  function getActiveScene(view = currentView) {
    const items = view?.scenes?.items || [];
    return items.find((s) => s.id === localSceneId) || null;
  }

  async function runGuarded(btn, fn) {
    if (btn && btn.disabled) return;
    if (btn) btn.disabled = true;
    try {
      await fn();
    } finally {
      if (btn && btn.isConnected) btn.disabled = false;
    }
  }

  function flushDeferredView() {
    if (!isInteracting && deferredView) {
      const next = deferredView;
      deferredView = null;
      applyView(next);
    }
  }

  // ---- Map coordinate helpers ----
  function surfacePoint(clientX, clientY) {
    if (mapSurface.dataset.ready !== "1") return null;
    const rect = mapSurface.getBoundingClientRect();
    if (!rect.width || !rect.height) return null;
    const localX = clientX - rect.left;
    const localY = clientY - rect.top;
    if (localX < -0.5 || localY < -0.5 || localX > rect.width + 0.5 || localY > rect.height + 0.5) {
      return null;
    }
    return {
      x: Math.round(Math.max(0, Math.min(1, localX / rect.width)) * 1000),
      y: Math.round(Math.max(0, Math.min(1, localY / rect.height)) * 1000),
    };
  }

  const overlayPoint = (x, y) => ({ left: `${x / 10}%`, top: `${y / 10}%` });
  const overlayRect = (x, y, w, h) => ({
    left: `${x / 10}%`,
    top: `${y / 10}%`,
    width: `${w / 10}%`,
    height: `${h / 10}%`,
  });

  // ---- Map pointer interactions (bound once on persistent mapSurface!) ----
  let groundPointer = null;
  let dragStart = null;
  let previewRect = null;
  let drawPoints = [];
  let drawPolyline = null;

  function cancelMapGesture() {
    groundPointer = null;
    dragStart = null;
    if (previewRect) {
      previewRect.remove();
      previewRect = null;
    }
    drawPoints = [];
    if (drawPolyline) {
      drawPolyline.remove();
      drawPolyline = null;
    }
    if (isInteracting) {
      isInteracting = false;
      flushDeferredView();
    }
  }

  mapSurface.addEventListener("pointerdown", (e) => {
    const view = currentView;
    const scene = getActiveScene(view);
    if (!view || !scene || scene.kind !== "map") return;
    const writable = isRoomWritable(view) && view.me?.role !== "observer";
    if (!writable || e.target.closest(".map-token, .map-mark")) return;
    const start = surfacePoint(e.clientX, e.clientY);
    if (!start || e.button !== 0 || !e.isPrimary) return;

    groundPointer = e.pointerId;
    try { mapSurface.setPointerCapture(e.pointerId); } catch {}
    isInteracting = true;

    if (mapTool === "fog_reveal" || mapTool === "fog_cover") {
      dragStart = start;
      previewRect = el("div", { class: "map-fog-preview" });
      tokensMarksLayer.appendChild(previewRect);
    } else if (mapTool === "draw" && isSceneAdmin(view)) {
      drawPoints = [start];
      drawPolyline = document.createElementNS(SVG_NS, "polyline");
      drawPolyline.setAttribute("fill", "none");
      drawPolyline.setAttribute("stroke", "var(--accent)");
      drawPolyline.setAttribute("stroke-width", "4");
      drawPolyline.setAttribute("stroke-linecap", "round");
      drawPolyline.setAttribute("stroke-linejoin", "round");
      drawPolyline.setAttribute("points", `${start.x},${start.y}`);
      drawPreviewSvg.appendChild(drawPolyline);
    }
  });

  mapSurface.addEventListener("pointermove", (e) => {
    if (e.pointerId !== groundPointer) return;
    const cur = surfacePoint(e.clientX, e.clientY);
    if (!cur) return;
    if (dragStart && previewRect) {
      const x0 = Math.min(dragStart.x, cur.x);
      const y0 = Math.min(dragStart.y, cur.y);
      const w = Math.abs(cur.x - dragStart.x);
      const h = Math.abs(cur.y - dragStart.y);
      Object.assign(previewRect.style, overlayRect(x0, y0, w, h));
    } else if (drawPolyline && drawPoints.length) {
      const prev = drawPoints[drawPoints.length - 1];
      if (Math.hypot(cur.x - prev.x, cur.y - prev.y) >= 6) {
        drawPoints.push(cur);
        drawPolyline.setAttribute("points", drawPoints.map((p) => `${p.x},${p.y}`).join(" "));
      }
    }
  });

  mapSurface.addEventListener("pointercancel", cancelMapGesture);
  mapSurface.addEventListener("lostpointercapture", cancelMapGesture);

  mapSurface.addEventListener("pointerup", async (e) => {
    if (e.pointerId !== groundPointer) return;
    const view = currentView;
    const scene = getActiveScene(view);
    const activeDragStart = dragStart;
    const activeDrawPoints = [...drawPoints];
    cancelMapGesture();

    if (!view || !scene || scene.kind !== "map") return;
    const writable = isRoomWritable(view) && view.me?.role !== "observer";
    if (!writable) return;
    const pt = surfacePoint(e.clientX, e.clientY);

    if (activeDragStart && (mapTool === "fog_reveal" || mapTool === "fog_cover")) {
      if (!pt) return;
      const x = Math.min(activeDragStart.x, pt.x);
      const y = Math.min(activeDragStart.y, pt.y);
      const w = Math.max(10, Math.abs(pt.x - activeDragStart.x));
      const h = Math.max(10, Math.abs(pt.y - activeDragStart.y));
      const clampedW = Math.min(w, 1000 - x);
      const clampedH = Math.min(h, 1000 - y);
      if (clampedW >= 1 && clampedH >= 1) {
        try {
          await act("scene.fog", {
            scene: scene.id,
            mode: mapTool === "fog_reveal" ? "reveal" : "cover",
            x, y, w: clampedW, h: clampedH,
          });
          toast(mapTool === "fog_reveal" ? "已揭示该区域迷雾" : "已遮盖该区域", "ok");
        } catch (err) {
          toast(err.message || "迷雾更新失败", "error");
        }
      }
      return;
    }

    if (mapTool === "draw" && isSceneAdmin(view)) {
      if (pt) {
        const last = activeDrawPoints[activeDrawPoints.length - 1];
        if (!last || last.x !== pt.x || last.y !== pt.y) activeDrawPoints.push(pt);
      }
      const path = downsamplePath(activeDrawPoints, 96);
      if (path.length >= 2) {
        try {
          await act("scene.draw", { scene: scene.id, path });
          toast("已落笔绘制", "ok", 1400);
        } catch (err) {
          toast(err.message || "绘制失败", "error");
        }
      }
      return;
    }

    if (mapTool === "move" && selectedTokenId) {
      const tk = (scene.tokens || []).find((t) => t.id === selectedTokenId);
      if (!tk || !pt || (scene.tactical && !isSceneAdmin(view) && !tk.canAct)) return;
      const distUnits = ((Math.hypot(pt.x - tk.x, pt.y - tk.y) / (scene.grid_size || 50)) * (scene.scale || 1)).toFixed(1);
      const needsApproval = !isSceneAdmin(view) && Boolean(view.settings?.map_move_approval);
      try {
        const result = await act("scene.move", {
          scene: scene.id,
          id: tk.id,
          x: pt.x,
          y: pt.y,
          path: [{ x: tk.x, y: tk.y }, pt],
        });
        if (scene.tactical) {
          toast((result.pending ? "已申请移动至 " : "已移动至 ") + result.to + " · 消耗 " + result.cost + " 格", "ok");
        } else if (needsApproval) {
          toast(`已提交「${tk.name}」的移动申请（约 ${distUnits} ${scene.unit || "m"}），等待主持审批`, "info");
        } else {
          toast(`棋子「${tk.name}」移动约 ${distUnits} ${scene.unit || "m"}`, "ok");
        }
      } catch (err) {
        toast(err.message || "移动失败", "error");
      }
    } else if (mapTool === "ping") {
      if (!pt) return;
      try {
        await act("scene.ping", { scene: scene.id, x: pt.x, y: pt.y, text: view.me?.name || "Ping" });
      } catch (err) {
        toast(err.message || "Ping 失败", "error");
      }
    } else if (mapTool === "mark") {
      if (!pt) return;
      openMarkModal(scene, pt);
    }
  });

  // ---- Modals ----
  function openCreateSceneModal(kind) {
    const nameInput = el("input", {
      type: "text",
      placeholder: kind === "map" ? "例如：阿卡姆码头 / 地城一层" : "例如：密斯卡托尼克案件线索板",
      maxlength: "100",
    });
    const visCtrl = createVisibilityControl(currentView, "all");
    openModal({
      title: kind === "map" ? "新建战术地图" : "新建推理白板",
      buildBody: (body) => {
        body.append(
          el("label", { class: "field" }, el("span", { class: "field-label" }, "场景名称"), nameInput),
          visCtrl.el
        );
        setTimeout(() => nameInput.focus(), 20);
      },
      buildFooter: (footer, close) => {
        const submitBtn = el("button", {
          type: "button",
          class: "btn-primary",
          onClick: () => runGuarded(submitBtn, async () => {
            const name = nameInput.value.trim();
            if (!name) return;
            try {
              const res = await act("scene.create", { kind, name, visibility: visCtrl.getValue() });
              if (res?.id) localSceneId = res.id;
              toast(`已创建${kind === "map" ? "地图" : "白板"}「${name}」`, "ok");
              close();
            } catch (err) {
              toast(err.message || "创建场景失败", "error");
            }
          }),
        }, "创建");
        footer.append(el("button", { type: "button", class: "btn-ghost", onClick: close }, "取消"), submitBtn);
      },
    });
  }

  function openTokenModal(scene, existing = null) {
    const select = (options, value) => el("select", null, Object.entries(options).map(
      ([key, label]) => el("option", { value: key, selected: value === key }, label)
    ));
    const at = el("input", { value: existing?.at || "", placeholder: "例如 B3", maxlength: "3" });
    const size = el("input", { type: "number", min: "1", max: "4", value: existing?.size || 1 });
    const art = select(choices(currentView, "token"), existing?.art || "pin");
    const side = select(sideNames, existing?.side || "neutral");
    const units = currentView.game?.initiative || [];
    const initiative = el("select", null,
      el("option", { value: "" }, "未绑定先攻"),
      units.map(u => el("option", { value: u.id, selected: existing?.initiative === u.id }, u.name)));
    initiative.addEventListener("change", () => {
      const unit = units.find(u => u.id === initiative.value);
      if (unit) {
        seatSel.value = unit.hidden ? "" : unit.seat || "";
        if (!nameInput.value) nameInput.value = unit.name.slice(0, 80);
      }
    });
    const field = (title, node) => el("label", { class: "field" }, el("span", { class: "field-label" }, title), node);
    const nameInput = el("input", { type: "text", value: existing?.name || "", placeholder: "棋子名称", maxlength: "80" });
    const xInput = el("input", { type: "number", value: String(existing?.x ?? 500), min: "0", max: "1000" });
    const yInput = el("input", { type: "number", value: String(existing?.y ?? 500), min: "0", max: "1000" });
    const sightInput = el("input", { type: "number", value: String(existing?.sight ?? 150), min: "0", max: "1000" });
    const hpInput = el("input", { type: "number", value: String(existing?.hp ?? 10) });
    const maxHpInput = el("input", { type: "number", value: String(existing?.max_hp ?? 10), min: "0" });
    const statusInput = el("input", { type: "text", value: existing?.status || "", placeholder: "可选状态标记", maxlength: "100" });
    const seatSel = el(
      "select",
      null,
      el("option", { value: "" }, "不绑定控制席位"),
      (currentView?.seats || []).map((s) => el("option", { value: s.id, selected: existing?.seat === s.id }, s.name))
    );
    const visCtrl = createVisibilityControl(currentView, existing?.visibility ?? "all", "棋子可见范围");

    openModal({
      title: existing ? `编辑棋子 · ${existing.name}` : `添加棋子 · ${scene.name}`,
      buildBody: (body) => {
        body.append(
          el("label", { class: "field" }, el("span", { class: "field-label" }, "棋子名称"), nameInput),
          scene.tactical ? el("div", { class: "field" },
            el("div", { class: "form-row" }, field("左上格号", at), field("占格边长", size)),
            el("div", { class: "form-row" }, field("立绘", art), field("阵营", side)),
            field("先攻单位", initiative)
          ) : el("div", { class: "form-row" },
            el("label", { class: "field" }, el("span", { class: "field-label" }, "X (0-1000)"), xInput),
            el("label", { class: "field" }, el("span", { class: "field-label" }, "Y (0-1000)"), yInput)
          ),
          el("div", { class: "form-row" },
            el("label", { class: "field" }, el("span", { class: "field-label" }, "视野半径"), sightInput),
            el("label", { class: "field" }, el("span", { class: "field-label" }, "控制席位"), seatSel)
          ),
          el("div", { class: "form-row" },
            el("label", { class: "field" }, el("span", { class: "field-label" }, "HP"), hpInput),
            el("label", { class: "field" }, el("span", { class: "field-label" }, "Max HP"), maxHpInput)
          ),
          el("label", { class: "field" }, el("span", { class: "field-label" }, "棋子状态标签"), statusInput),
          visCtrl.el
        );
        setTimeout(() => nameInput.focus(), 20);
      },
      buildFooter: (footer, close) => {
        if (existing) {
          const delBtn = el("button", {
            type: "button",
            class: "btn-danger",
            onClick: () => runGuarded(delBtn, async () => {
              if (!window.confirm(`确定移除棋子「${existing.name}」吗？`)) return;
              try {
                await act("scene.remove", { scene: scene.id, collection: "tokens", id: existing.id });
                if (selectedTokenId === existing.id) selectedTokenId = null;
                toast(`已移除棋子「${existing.name}」`, "info");
                close();
              } catch (err) {
                toast(err.message || "移除棋子失败", "error");
              }
            }),
          }, "删除棋子");
          footer.append(delBtn);
        }
        const submitBtn = el("button", {
          type: "button",
          class: "btn-primary",
          onClick: () => runGuarded(submitBtn, async () => {
            const name = nameInput.value.trim();
            if (!name) return;
            const data = {
              scene: scene.id,
              name,
              x: Math.max(0, Math.min(1000, Number(xInput.value || 500))),
              y: Math.max(0, Math.min(1000, Number(yInput.value || 500))),
              sight: Math.max(0, Math.min(1000, Number(sightInput.value || 0))),
              hp: Number(hpInput.value || 0),
              max_hp: Math.max(0, Number(maxHpInput.value || 0)),
              status: statusInput.value.trim(),
              visibility: visCtrl.getValue(),
              seat: seatSel.value || null,
            };
            if (existing) data.id = existing.id;
            if (scene.tactical) {
              delete data.x;
              delete data.y;
              Object.assign(data, {
                at: at.value.trim(), size: Number(size.value), art: art.value,
                side: side.value, initiative: initiative.value || null,
              });
            }
            try {
              await act("scene.token", data);
              toast(existing ? `已更新棋子「${name}」` : `已放置棋子「${name}」`, "ok");
              close();
            } catch (err) {
              toast(err.message || (existing ? "更新棋子失败" : "放置棋子失败"), "error");
            }
          }),
        }, existing ? "保存" : "放置");
        footer.append(el("button", { type: "button", class: "btn-ghost", onClick: close }, "取消"), submitBtn);
      },
    });
  }

  function openMarkModal(scene, pt) {
    const admin = isSceneAdmin(currentView);
    const markInput = el("input", { type: "text", value: "线索点", maxlength: "200", placeholder: "标记说明文字" });
    const kindSel = el(
      "select",
      null,
      Object.entries(MARK_KIND_LABELS)
        .filter(([k]) => admin || k !== "secret")
        .map(([k, lbl]) => el("option", { value: k }, lbl))
    );
    const visCtrl = admin ? createVisibilityControl(currentView, "all", "标记可见范围") : null;

    openModal({
      title: `放置地图标记 (${pt.x}, ${pt.y})`,
      buildBody: (b) => {
        b.append(
          el("label", { class: "field" }, el("span", { class: "field-label" }, "标记文字"), markInput),
          el("label", { class: "field" }, el("span", { class: "field-label" }, "标记类型"), kindSel),
          visCtrl ? visCtrl.el : null
        );
        setTimeout(() => markInput.focus(), 20);
      },
      buildFooter: (f, close) => {
        const submitBtn = el("button", {
          type: "button",
          class: "btn-primary",
          onClick: () => runGuarded(submitBtn, async () => {
            const payload = {
              scene: scene.id,
              x: pt.x,
              y: pt.y,
              text: markInput.value.trim(),
              kind: kindSel.value,
            };
            if (admin && visCtrl) payload.visibility = visCtrl.getValue();
            try {
              await act("scene.mark", payload);
              toast("地图标记已放置", "ok");
              close();
            } catch (err) {
              toast(err.message || "放置标记失败", "error");
            }
          }),
        }, "确认放置");
        f.append(el("button", { type: "button", class: "btn-ghost", onClick: close }, "取消"), submitBtn);
      },
    });
  }

  function openMapSettingsModal(scene) {
    const nameInput = el("input", { type: "text", value: scene.name || "", maxlength: "100" });
    const gridSel = el(
      "select",
      null,
      [
        { v: "square", l: "方格 (square)" },
        { v: "hex", l: "六角格 (hex)" },
        { v: "none", l: "无网格 (none)" },
      ].map((g) => el("option", { value: g.v, selected: scene.grid === g.v }, g.l))
    );
    const gridSizeInput = el("input", { type: "number", value: String(scene.grid_size ?? 50), min: "5", max: "500" });
    const scaleInput = el("input", { type: "number", step: "any", value: String(scene.scale ?? 1) });
    const unitInput = el("input", { type: "text", value: scene.unit || "m", maxlength: "12" });
    const fogCheck = el("input", { type: "checkbox", checked: Boolean(scene.fog) });
    const visCtrl = createVisibilityControl(currentView, scene.visibility ?? "all", "场景可见范围");
    const uploadHint = el("span", { class: "field-hint" }, "");

    let pendingImageDataUrl = undefined;
    let readingImage = false;
    let saveBtnRef = null;

    const fileInput = el("input", { type: "file", accept: "image/png,image/jpeg,image/webp" });
    if (scene.tactical) {
      gridSel.disabled = gridSizeInput.disabled = fileInput.disabled = true;
      uploadHint.textContent = "战棋底图与网格由地形布局决定。";
    }
    fileInput.addEventListener("change", () => {
      const file = fileInput.files?.[0];
      if (!file) {
        pendingImageDataUrl = undefined;
        uploadHint.textContent = "";
        return;
      }
      if (file.size > MAX_MAP_BYTES) {
        toast("地图图片不能超过 4 MiB", "error");
        fileInput.value = "";
        pendingImageDataUrl = undefined;
        uploadHint.textContent = "图片超过 4 MiB 限制，已忽略。";
        return;
      }
      readingImage = true;
      uploadHint.textContent = "正在读取底图文件…";
      if (saveBtnRef) saveBtnRef.disabled = true;
      const reader = new FileReader();
      reader.onerror = () => {
        readingImage = false;
        pendingImageDataUrl = undefined;
        fileInput.value = "";
        uploadHint.textContent = "读取图片文件失败，请重试。";
        if (saveBtnRef) saveBtnRef.disabled = false;
        toast("读取图片文件失败", "error");
      };
      reader.onload = () => {
        readingImage = false;
        pendingImageDataUrl = String(reader.result || "");
        uploadHint.textContent = `已就绪：${file.name} (${(file.size / 1024).toFixed(0)} KB)，点击保存上传。`;
        if (saveBtnRef) saveBtnRef.disabled = false;
      };
      reader.readAsDataURL(file);
    });

    openModal({
      title: `地图设置 · ${scene.name}`,
      buildBody: (body) => {
        body.append(
          el("label", { class: "field" }, el("span", { class: "field-label" }, "地图名称"), nameInput),
          visCtrl.el,
          el("div", { class: "form-row" },
            el("label", { class: "field" }, el("span", { class: "field-label" }, "网格"), gridSel),
            el("label", { class: "field" }, el("span", { class: "field-label" }, "单格像素 (5-500)"), gridSizeInput)
          ),
          el("div", { class: "form-row" },
            el("label", { class: "field" }, el("span", { class: "field-label" }, "单格比例"), scaleInput),
            el("label", { class: "field" }, el("span", { class: "field-label" }, "距离单位"), unitInput)
          ),
          el("label", { class: "checkbox-row" }, fogCheck, "启用战争迷雾 (fog)"),
          el("label", { class: "field" }, el("span", { class: "field-label" }, "上传新底图 (PNG/JPEG/WebP ≤ 4 MiB)"), fileInput, uploadHint),
          scene.has_image
            ? el("button", {
                type: "button",
                class: "btn-sm btn-danger",
                onClick: async () => {
                  try {
                    await act("scene.settings", { scene: scene.id, image: null });
                    toast("已恢复缺省底图", "info");
                  } catch (err) {
                    toast(err.message || "清除底图失败", "error");
                  }
                },
              }, "清除自定义底图")
            : null
        );
      },
      buildFooter: (footer, close) => {
        saveBtnRef = el("button", {
          type: "button",
          class: "btn-primary",
          onClick: () => runGuarded(saveBtnRef, async () => {
            if (readingImage) return;
            const prevLabel = saveBtnRef.textContent;
            saveBtnRef.textContent = pendingImageDataUrl !== undefined ? "上传中…" : "保存中…";
            const data = {
              scene: scene.id,
              name: nameInput.value.trim() || scene.name,
              visibility: visCtrl.getValue(),
              grid: gridSel.value,
              grid_size: Number(gridSizeInput.value || 50),
              scale: Number(scaleInput.value || 1),
              unit: unitInput.value.trim() || "m",
              fog: fogCheck.checked,
            };
            if (pendingImageDataUrl !== undefined) data.image = pendingImageDataUrl;
            try {
              await act("scene.settings", data);
              toast("地图设置已保存", "ok");
              close();
            } catch (err) {
              toast(err.message || "保存失败", "error");
              saveBtnRef.textContent = prevLabel;
            }
          }),
        }, "保存");
        footer.append(el("button", { type: "button", class: "btn-ghost", onClick: close }, "取消"), saveBtnRef);
      },
    });
  }

  function openBoardSettingsModal(scene) {
    const nameInput = el("input", { type: "text", value: scene.name || "", maxlength: "100" });
    const visCtrl = createVisibilityControl(currentView, scene.visibility ?? "all", "白板可见范围");
    openModal({
      title: `白板设置 · ${scene.name}`,
      buildBody: (body) => {
        body.append(
          el("label", { class: "field" }, el("span", { class: "field-label" }, "白板名称"), nameInput),
          visCtrl.el
        );
      },
      buildFooter: (footer, close) => {
        const saveBtn = el("button", {
          type: "button",
          class: "btn-primary",
          onClick: () => runGuarded(saveBtn, async () => {
            try {
              await act("scene.settings", {
                scene: scene.id,
                name: nameInput.value.trim() || scene.name,
                visibility: visCtrl.getValue(),
              });
              toast("白板设置已保存", "ok");
              close();
            } catch (err) {
              toast(err.message || "保存失败", "error");
            }
          }),
        }, "保存");
        footer.append(el("button", { type: "button", class: "btn-ghost", onClick: close }, "取消"), saveBtn);
      },
    });
  }

  function canEditNode(node, view) {
    if (!view || !isRoomWritable(view) || view.me?.role === "observer") return false;
    if (isSceneAdmin(view)) return true;
    return Boolean(node && node.kind === "note" && node.author === view.me?.id);
  }

  function canEditEdge(edge, view) {
    if (!view || !isRoomWritable(view) || view.me?.role === "observer") return false;
    if (isSceneAdmin(view)) return true;
    return Boolean(edge && edge.proposed && edge.author === view.me?.id);
  }

  function openReadOnlyNodeModal(node) {
    openModal({
      title: `${NODE_KIND_LABELS[node.kind] || "线索"} · ${node.title}`,
      buildBody: (body) => {
        body.append(
          el("div", { class: "archive-item-body" }, node.text || "（暂无正文说明）"),
          el("div", { class: "field-hint" }, "此卡片由主持发布，仅可查阅；你可点击「+ 卡片」创建自己的便利贴。")
        );
      },
      buildFooter: (footer, close) => {
        footer.append(el("button", { type: "button", class: "btn-primary", onClick: close }, "关闭"));
      },
    });
  }

  function openNodeModal(scene, existingNode = null) {
    if (existingNode && !canEditNode(existingNode, currentView)) {
      openReadOnlyNodeModal(existingNode);
      return;
    }
    const admin = isSceneAdmin(currentView);
    const titleInput = el("input", { type: "text", value: existingNode?.title || "", placeholder: "卡片标题（如 码头钥匙）", maxlength: "100" });
    const kindSel = el(
      "select",
      { disabled: !admin },
      Object.entries(NODE_KIND_LABELS).map(([k, lbl]) =>
        el("option", { value: k, selected: (existingNode?.kind || (admin ? "clue" : "note")) === k }, lbl)
      )
    );
    const textInput = el("textarea", { rows: "4", value: existingNode?.text || "", placeholder: "线索详情或备注…" });
    const xInput = el("input", { type: "number", value: String(existingNode?.x ?? 120) });
    const yInput = el("input", { type: "number", value: String(existingNode?.y ?? 100) });
    const visCtrl = admin ? createVisibilityControl(currentView, existingNode?.visibility ?? "all", "卡片可见范围") : null;

    openModal({
      title: existingNode ? `编辑白板卡片 · ${existingNode.title}` : "添加白板卡片",
      buildBody: (body) => {
        body.append(
          el("label", { class: "field" }, el("span", { class: "field-label" }, "标题"), titleInput),
          el("label", { class: "field" }, el("span", { class: "field-label" }, "类型"), kindSel),
          el("label", { class: "field" }, el("span", { class: "field-label" }, "正文"), textInput),
          el("div", { class: "form-row" },
            el("label", { class: "field" }, el("span", { class: "field-label" }, "X 坐标"), xInput),
            el("label", { class: "field" }, el("span", { class: "field-label" }, "Y 坐标"), yInput)
          ),
          visCtrl ? visCtrl.el : null
        );
        setTimeout(() => titleInput.focus(), 20);
      },
      buildFooter: (footer, close) => {
        if (existingNode) {
          const delBtn = el("button", {
            type: "button",
            class: "btn-danger",
            onClick: () => runGuarded(delBtn, async () => {
              if (!window.confirm(`确定删除卡片「${existingNode.title}」吗？`)) return;
              try {
                await act("scene.remove", { scene: scene.id, collection: "nodes", id: existingNode.id });
                toast("已删除卡片", "info");
                close();
              } catch (err) {
                toast(err.message || "删除失败", "error");
              }
            }),
          }, "删除");
          footer.append(delBtn);
        }
        const saveBtn = el("button", {
          type: "button",
          class: "btn-primary",
          onClick: () => runGuarded(saveBtn, async () => {
            const title = titleInput.value.trim();
            if (!title) return;
            const data = {
              scene: scene.id,
              title,
              text: textInput.value,
              x: Number(xInput.value || 120),
              y: Number(yInput.value || 100),
            };
            if (existingNode) data.id = existingNode.id;
            if (admin) {
              data.kind = kindSel.value;
              data.visibility = visCtrl.getValue();
            }
            try {
              await act("scene.node", data);
              toast("白板卡片已保存", "ok");
              close();
            } catch (err) {
              toast(err.message || "保存失败", "error");
            }
          }),
        }, "保存");
        footer.append(el("button", { type: "button", class: "btn-ghost", onClick: close }, "取消"), saveBtn);
      },
    });
  }

  function openEdgeModal(scene, existingEdge = null) {
    const nodes = scene.nodes || [];
    if (nodes.length < 2) {
      toast("白板上至少需要两张卡片才能连线", "warn");
      return;
    }
    const admin = isSceneAdmin(currentView);
    const fromSel = el("select", null, nodes.map((n) => el("option", { value: n.id, selected: existingEdge ? n.id === existingEdge.from : false }, n.title)));
    const toSel = el("select", null, nodes.map((n, i) => el("option", { value: n.id, selected: existingEdge ? n.id === existingEdge.to : i === 1 }, n.title)));
    const textInput = el("input", { type: "text", value: existingEdge?.text || "", placeholder: "关系说明（如 嫌疑人 / 线索指向）", maxlength: "200" });
    const visCtrl = admin ? createVisibilityControl(currentView, existingEdge?.visibility ?? "all", "连线可见范围") : null;

    openModal({
      title: existingEdge ? "编辑 / 删除卡片连线" : "添加卡片连线",
      buildBody: (body) => {
        body.append(
          el("div", { class: "form-row" },
            el("label", { class: "field" }, el("span", { class: "field-label" }, "起点"), fromSel),
            el("label", { class: "field" }, el("span", { class: "field-label" }, "终点"), toSel)
          ),
          el("label", { class: "field" }, el("span", { class: "field-label" }, "关系标注"), textInput),
          visCtrl ? visCtrl.el : null
        );
        setTimeout(() => textInput.focus(), 20);
      },
      buildFooter: (footer, close) => {
        if (existingEdge) {
          const delBtn = el("button", {
            type: "button",
            class: "btn-danger",
            onClick: () => runGuarded(delBtn, async () => {
              if (!window.confirm("确定删除这条连线吗？")) return;
              try {
                await act("scene.remove", { scene: scene.id, collection: "edges", id: existingEdge.id });
                toast("连线已删除", "info");
                close();
              } catch (err) {
                toast(err.message || "删除连线失败", "error");
              }
            }),
          }, "删除连线");
          footer.append(delBtn);
        }
        const saveBtn = el("button", {
          type: "button",
          class: "btn-primary",
          onClick: () => runGuarded(saveBtn, async () => {
            if (fromSel.value === toSel.value) {
              toast("起点与终点不能相同", "warn");
              return;
            }
            const data = { scene: scene.id, from: fromSel.value, to: toSel.value, text: textInput.value.trim() };
            if (existingEdge) data.id = existingEdge.id;
            if (admin && visCtrl) data.visibility = visCtrl.getValue();
            try {
              await act("scene.edge", data);
              toast(existingEdge ? "连线已更新" : "连线已添加", "ok");
              close();
            } catch (err) {
              toast(err.message || "保存连线失败", "error");
            }
          }),
        }, existingEdge ? "保存连线" : "添加连线");
        footer.append(el("button", { type: "button", class: "btn-ghost", onClick: close }, "取消"), saveBtn);
      },
    });
  }

  // ---- Map rendering (incremental, zero image reload on selection/tool switch!) ----
  function renderMapToolbar(scene, view) {
    const admin = isSceneAdmin(view);
    const writable = isRoomWritable(view) && view.me?.role !== "observer";
    const tools = [
      { id: "move", label: "移动棋子" },
      { id: "ping", label: "Ping" },
      { id: "mark", label: "标记" },
    ];
    if (admin) {
      tools.push(
        { id: "draw", label: "画笔" },
        { id: "fog_reveal", label: "揭示迷雾" },
        { id: "fog_cover", label: "遮盖迷雾" }
      );
    }
    if (!tools.some((t) => t.id === mapTool)) mapTool = "move";

    clear(mapToolBarHost);
    if (writable) {
      for (const t of tools) {
        mapToolBarHost.append(
          el("button", {
            type: "button",
            class: `btn-xs${mapTool === t.id ? " btn-room-accent" : ""}`,
            onClick: () => {
              if (mapTool === t.id) return;
              mapTool = t.id;
              renderMapToolbar(scene, currentView);
            },
          }, t.label)
        );
      }
    }
    if (admin) {
      mapToolBarHost.append(
        el("button", { type: "button", class: "btn-xs btn-soft", onClick: () => openTokenModal(scene, null) }, "+ 棋子"),
        el("button", { type: "button", class: "btn-xs", onClick: () => openMapSettingsModal(scene) }, "设置")
      );
      if (scene.fog !== false) {
        const resetFogBtn = el("button", {
          type: "button",
          class: "btn-xs btn-danger",
          "data-action": "fog-reset",
          disabled: resettingFog,
          onClick: async () => {
            if (resettingFog || resetFogBtn.disabled) return;
            if (!window.confirm("确定重置当前地图的迷雾与探索记录吗？")) return;
            resettingFog = true;
            resetFogBtn.disabled = true;
            try {
              await act("scene.fog_reset", { scene: scene.id });
              toast("地图迷雾已重置", "ok");
            } catch (err) {
              toast(err.message || "重置迷雾失败", "error");
            } finally {
              resettingFog = false;
              if (resetFogBtn.isConnected) resetFogBtn.disabled = false;
              const liveBtn = mapToolBarHost.querySelector('[data-action="fog-reset"]');
              if (liveBtn) liveBtn.disabled = false;
            }
          },
        }, "重置迷雾");
        mapToolBarHost.append(resetFogBtn);
      }
      if (scene.can_undo_draw) {
        const undoBtn = el("button", {
          type: "button",
          class: "btn-xs btn-ghost",
          onClick: () => runGuarded(undoBtn, () => act("scene.undo_draw", { scene: scene.id }).catch((e) => toast(e.message, "error"))),
        }, "撤销画笔");
        mapToolBarHost.append(undoBtn);
      }
    }
  }

  function renderSelectedTokenBar(scene, view) {
    const tk = (scene.tokens || []).find((t) => t.id === selectedTokenId);
    if (!tk || (scene.tactical && !isSceneAdmin(view) && !tk.canAct)) {
      selectedTokenId = null;
      mapSelectedBar.hidden = true;
      return;
    }
    const admin = isSceneAdmin(view);
    clear(mapSelectedBar);
    mapSelectedBar.hidden = false;
    mapSelectedBar.append(
      el("span", { style: { fontSize: "12px", fontWeight: "600" } }, `已选棋子：${tk.name} (${Math.round(tk.x)}, ${Math.round(tk.y)}) · 点击地图移动`),
      el(
        "div",
        { style: { display: "flex", gap: "5px", flexWrap: "wrap" } },
        admin ? el("button", { type: "button", class: "btn-xs", onClick: () => openTokenModal(scene, tk) }, "编辑") : null,
        admin
          ? el("button", {
              type: "button",
              class: "btn-xs btn-danger",
              onClick: async () => {
                if (!window.confirm(`确定移除棋子「${tk.name}」吗？`)) return;
                try {
                  await act("scene.remove", { scene: scene.id, collection: "tokens", id: tk.id });
                  selectedTokenId = null;
                  toast(`已移除棋子「${tk.name}」`, "info");
                } catch (err) {
                  toast(err.message || "移除失败", "error");
                }
              },
            }, "删除")
          : null,
        el("button", {
          type: "button",
          class: "btn-xs btn-ghost",
          onClick: () => {
            selectedTokenId = null;
            updateTokenSelectionHighlight();
            renderSelectedTokenBar(scene, view);
          },
        }, "取消选中")
      )
    );
  }

  function updateTokenSelectionHighlight() {
    for (const node of tokensMarksLayer.querySelectorAll(".map-token")) {
      const active = node.dataset.tokenId === selectedTokenId;
      node.classList.toggle("is-selected", active);
      node.style.boxShadow = active ? "0 0 0 3px var(--accent)" : "";
    }
  }

  function syncMapGrid(scene) {
    const key = `${scene.grid || "none"}|${scene.grid_size || 50}`;
    if (key === mountedGridKey) return;
    mountedGridKey = key;
    clear(gridLayerHost);
    if (scene.grid === "none" || !scene.grid_size || scene.grid_size < 10) return;

    const svg = document.createElementNS(SVG_NS, "svg");
    svg.setAttribute("class", "map-grid-svg");
    svg.setAttribute("viewBox", "0 0 1000 1000");
    svg.setAttribute("preserveAspectRatio", "none");

    if (scene.grid === "square") {
      const step = Math.max(20, Number(scene.grid_size));
      for (let p = step; p < 1000; p += step) {
        const vLine = document.createElementNS(SVG_NS, "line");
        vLine.setAttribute("x1", String(p));
        vLine.setAttribute("y1", "0");
        vLine.setAttribute("x2", String(p));
        vLine.setAttribute("y2", "1000");
        vLine.setAttribute("stroke", "rgba(255,255,255,0.16)");
        vLine.setAttribute("stroke-width", "1");
        svg.appendChild(vLine);

        const hLine = document.createElementNS(SVG_NS, "line");
        hLine.setAttribute("x1", "0");
        hLine.setAttribute("y1", String(p));
        hLine.setAttribute("x2", "1000");
        hLine.setAttribute("y2", String(p));
        hLine.setAttribute("stroke", "rgba(255,255,255,0.16)");
        hLine.setAttribute("stroke-width", "1");
        svg.appendChild(hLine);
      }
    } else if (scene.grid === "hex") {
      const r = Math.max(16, Number(scene.grid_size) / 2);
      const dx = Math.sqrt(3) * r;
      const dy = 1.5 * r;
      const pathParts = [];
      for (let row = 0; row * dy <= 1000 + r; row++) {
        const cy = row * dy;
        const xOffset = row % 2 === 1 ? dx / 2 : 0;
        for (let col = -1; col * dx + xOffset <= 1000 + dx; col++) {
          const cx = col * dx + xOffset;
          const pts = [];
          for (let k = 0; k < 6; k++) {
            const angle = (Math.PI / 180) * (60 * k - 30);
            pts.push(`${(cx + r * Math.cos(angle)).toFixed(1)},${(cy + r * Math.sin(angle)).toFixed(1)}`);
          }
          pathParts.push(`M${pts[0]}L${pts.slice(1).join("L")}Z`);
        }
      }
      const hexPath = document.createElementNS(SVG_NS, "path");
      hexPath.setAttribute("d", pathParts.join(""));
      hexPath.setAttribute("fill", "none");
      hexPath.setAttribute("stroke", "rgba(255,255,255,0.18)");
      hexPath.setAttribute("stroke-width", "1");
      svg.appendChild(hexPath);
    }
    gridLayerHost.appendChild(svg);
  }

  function updateMapScene(scene, view) {
    if (mountedSceneMode !== "map") {
      clear(bodyHost);
      bodyHost.appendChild(mapCard);
      mountedSceneMode = "map";
      mountedMapImgKey = "";
      mountedGridKey = "";
      lastMapOverlayDigest = "";
    }

    renderMapToolbar(scene, view);

    // Key image URL ONLY on scene.id + scene.revision (NEVER view.revision!)
    const imgKey = `${scene.id}|${scene.revision ?? 0}`;
    if (imgKey !== mountedMapImgKey) {
      mountedMapImgKey = imgKey;
      mapErrorBar.hidden = true;
      mapImg.alt = scene.name || "地图";
      const nextUrl = api.mapImageUrl(roomId, scene.id, scene.revision ?? 0);
      if (mapImg.getAttribute("src") !== nextUrl) {
        mapSurface.dataset.ready = "0";
        mapImg.src = nextUrl;
      } else if (mapImg.complete && mapImg.naturalWidth) {
        readMapRatio();
      }
    }

    syncMapGrid(scene);

    const admin = isSceneAdmin(view);
    const writable = isRoomWritable(view) && view.me?.role !== "observer";
    const meId = view.me?.id;
    const seatMap = new Map((view.seats || []).map((s) => [s.id, s.name]));

    const overlayDigest = JSON.stringify({
      sceneId: scene.id,
      tokens: scene.tokens,
      marks: scene.marks,
      current: scene.current,
      proposals: scene.proposals,
      admin,
      writable,
      meId,
      grid: scene.grid,
      scale: scene.scale,
      unit: scene.unit,
      fog: scene.fog,
      seats: (view.seats || []).map((s) => `${s.id}:${s.name}`),
    });

    if (overlayDigest !== lastMapOverlayDigest) {
      lastMapOverlayDigest = overlayDigest;
      clear(tokensMarksLayer);

      // Tokens
      for (const tk of scene.tokens || []) {
        const isSelected = tk.id === selectedTokenId;
        const isCurrent = tk.id === scene.current;
        const canControl = admin || (scene.tactical ? tk.canAct : tk.seat === meId);
        const tokenEl = el(
          "div",
          {
            class: `map-token${isCurrent ? " is-current" : ""}${isSelected ? " is-selected" : ""}`,
            dataset: { tokenId: tk.id },
            style: {
              ...overlayPoint(tk.x, tk.y),
              boxShadow: isSelected ? "0 0 0 3px var(--accent)" : undefined,
            },
            title: `${tk.name} (${Math.round(tk.x)}, ${Math.round(tk.y)})${tk.max_hp > 0 ? ` HP ${tk.hp}/${tk.max_hp}` : ""}${tk.status ? ` · ${tk.status}` : ""}${admin ? "（右键编辑）" : ""}`,
            onClick: (e) => {
              e.stopPropagation();
              if (canControl) {
                selectedTokenId = selectedTokenId === tk.id ? null : tk.id;
                updateTokenSelectionHighlight();
                renderSelectedTokenBar(scene, currentView);
                if (selectedTokenId === tk.id) {
                  toast(`已选中棋子「${tk.name}」，点击地图任意位置移动`, "info", 2000);
                }
              } else {
                toast(`棋子：${tk.name}${tk.status ? ` · ${tk.status}` : ""}`, "info", 1800);
              }
            },
            onContextmenu: (e) => {
              if (!admin) return;
              e.preventDefault();
              e.stopPropagation();
              openTokenModal(scene, tk);
            },
          },
          (tk.name || "?").slice(0, 2),
          el("span", { class: "map-token-label" }, `${tk.name}${tk.max_hp > 0 ? ` ${tk.hp}/${tk.max_hp}` : ""}`)
        );
        tokensMarksLayer.appendChild(tokenEl);
      }

      // Marks & Pings
      for (const mk of scene.marks || []) {
        const canDelete = admin || mk.author === meId;
        const markPrefix = mk.kind === "ping" ? "◉" : mk.kind === "secret" ? "🔒" : mk.kind === "terrain" ? "▲" : "⚑";
        const markEl = el(
          "div",
          {
            class: `map-mark${mk.kind === "ping" ? " ping" : ""}`,
            style: overlayPoint(mk.x, mk.y),
            title: canDelete ? `${mk.text || mk.kind}（点击移除）` : (mk.text || mk.kind),
            onClick: async (e) => {
              e.stopPropagation();
              if (!canDelete || !writable) {
                toast(`${markPrefix} ${mk.text || mk.kind}`, "info", 2200);
                return;
              }
              if (!window.confirm(`确定移除标记「${mk.text || mk.kind}」吗？`)) return;
              try {
                await act("scene.remove", { scene: scene.id, collection: "marks", id: mk.id });
                toast("已移除标记", "info");
              } catch (err) {
                toast(err.message || "移除标记失败", "error");
              }
            },
          },
          `${markPrefix} ${mk.text || mk.kind}`
        );
        tokensMarksLayer.appendChild(markEl);
      }

      // Proposals
      clear(mapProposalsHost);
      const proposals = scene.proposals || [];
      if (proposals.length) {
        const tokenMap = new Map((scene.tokens || []).map((t) => [t.id, t.name]));
        mapProposalsHost.append(
          el("strong", { style: { fontSize: "12px", marginTop: "4px" } }, `待审批移动申请 (${proposals.length})`),
          ...proposals.map((p) => {
            const requester = seatMap.get(p.seat) || "玩家";
            const tokenName = tokenMap.get(p.token) || p.token;
            const dest = Array.isArray(p.path) && p.path.length ? p.path[p.path.length - 1] : null;
            const destStr = dest ? ` → (${Math.round(dest.x)}, ${Math.round(dest.y)})` : "";
            const acceptBtn = admin
              ? el("button", {
                  type: "button",
                  class: "btn-xs btn-primary",
                  onClick: () => runGuarded(acceptBtn, () => act("scene.approve", { scene: scene.id, id: p.id, decision: "accept" }).catch((e) => toast(e.message, "error"))),
                }, "批准")
              : null;
            const rejectBtn = admin
              ? el("button", {
                  type: "button",
                  class: "btn-xs btn-danger",
                  onClick: () => runGuarded(rejectBtn, () => act("scene.approve", { scene: scene.id, id: p.id, decision: "reject" }).catch((e) => toast(e.message, "error"))),
                }, "拒绝")
              : null;
            return el(
              "div",
              { class: "banner-alert" },
              el("span", null, `${requester} 申请移动「${tokenName}」${destStr}`),
              admin
                ? el("div", { style: { display: "flex", gap: "4px" } }, acceptBtn, rejectBtn)
                : el("span", { class: "badge badge-warn" }, "待审批")
            );
          })
        );
      }

      mapMetaHint.textContent = `网格：${scene.grid} · 比例 1格=${scene.scale}${scene.unit} · 迷雾 ${scene.fog ? "开" : "关"}`;
    }

    renderSelectedTokenBar(scene, view);
  }

  // ---- Board rendering (drag-to-move nodes, zoom/pan, clickable edge labels, theme-aware strokes) ----
  function renderBoardScene(scene, view) {
    const admin = isSceneAdmin(view);
    const writable = isRoomWritable(view) && view.me?.role !== "observer";
    const nodes = scene.nodes || [];
    const edges = scene.edges || [];
    const nodePos = new Map(nodes.map((n) => [n.id, { x: Number(n.x || 0), y: Number(n.y || 0) }]));

    const stage = el("div", {
      class: "board-stage",
      style: { transform: `translate(${boardPan.x}px, ${boardPan.y}px) scale(${boardPan.zoom})` },
    });

    const zoomBadge = el("span", { class: "badge font-mono" }, `${Math.round(boardPan.zoom * 100)}%`);
    const applyTransform = () => {
      stage.style.transform = `translate(${boardPan.x}px, ${boardPan.y}px) scale(${boardPan.zoom})`;
      zoomBadge.textContent = `${Math.round(boardPan.zoom * 100)}%`;
    };

    const svg = document.createElementNS(SVG_NS, "svg");
    svg.setAttribute("style", "position:absolute;inset:0;width:2400px;height:2400px;pointer-events:none;overflow:visible;");

    const edgeEls = [];
    for (const edge of edges) {
      const a = nodePos.get(edge.from);
      const b = nodePos.get(edge.to);
      if (!a || !b) continue;
      const line = document.createElementNS(SVG_NS, "line");
      line.setAttribute("x1", String(a.x + 70));
      line.setAttribute("y1", String(a.y + 28));
      line.setAttribute("x2", String(b.x + 70));
      line.setAttribute("y2", String(b.y + 28));
      line.setAttribute("stroke", edge.proposed ? "var(--board-edge-proposed)" : "var(--board-edge-stroke)");
      line.setAttribute("stroke-width", "2.2");
      if (edge.proposed) line.setAttribute("stroke-dasharray", "6,4");
      svg.appendChild(line);

      const editableEdge = canEditEdge(edge, view);
      const labelPill = el(
        "button",
        {
          type: "button",
          class: `board-edge-label${edge.proposed ? " is-proposed" : ""}`,
          style: {
            left: `${(a.x + b.x) / 2 + 70}px`,
            top: `${(a.y + b.y) / 2 + 28}px`,
          },
          title: editableEdge ? "点击编辑或删除此连线" : (edge.text || "连线"),
          onPointerdown: (e) => e.stopPropagation(),
          onClick: (e) => {
            e.stopPropagation();
            if (editableEdge) {
              openEdgeModal(scene, edge);
            } else {
              toast(edge.text ? `连线说明：${edge.text}` : "此连线由主持创建（仅可查阅）", "info", 2200);
            }
          },
        },
        edge.text || "↔"
      );
      edgeEls.push({ edge, line, labelPill });
    }

    stage.appendChild(svg);
    for (const { labelPill } of edgeEls) stage.appendChild(labelPill);

    function syncEdgePositions() {
      for (const { edge, line, labelPill } of edgeEls) {
        const a = nodePos.get(edge.from);
        const b = nodePos.get(edge.to);
        if (!a || !b) continue;
        const x1 = a.x + 70;
        const y1 = a.y + 28;
        const x2 = b.x + 70;
        const y2 = b.y + 28;
        line.setAttribute("x1", String(x1));
        line.setAttribute("y1", String(y1));
        line.setAttribute("x2", String(x2));
        line.setAttribute("y2", String(y2));
        labelPill.style.left = `${(x1 + x2) / 2}px`;
        labelPill.style.top = `${(y1 + y2) / 2}px`;
      }
    }

    for (const n of nodes) {
      const editable = canEditNode(n, view);
      const nodeEl = el(
        "div",
        {
          class: `board-node${editable ? " is-draggable" : ""}`,
          dataset: { kind: n.kind || "note" },
          style: { left: `${n.x || 0}px`, top: `${n.y || 0}px` },
          title: editable ? "拖拽移动位置，点击编辑卡片" : "点击查看详情",
        },
        el("div", { class: "board-node-title" }, `${NODE_KIND_LABELS[n.kind] || "卡片"} · ${n.title}`),
        n.text ? el("div", { class: "board-node-text" }, n.text) : null
      );

      let dragState = null;
      const cancelDrag = (revert = true) => {
        if (!dragState) return;
        const prev = dragState;
        dragState = null;
        if (revert) {
          nodePos.set(n.id, { x: prev.origX, y: prev.origY });
          nodeEl.style.left = `${prev.origX}px`;
          nodeEl.style.top = `${prev.origY}px`;
          syncEdgePositions();
        }
        nodeEl.classList.remove("is-dragging");
        if (isInteracting) {
          isInteracting = false;
          flushDeferredView();
        }
      };

      nodeEl.addEventListener("pointerdown", (e) => {
        if (e.button !== 0 || !e.isPrimary) return;
        e.stopPropagation();
        if (!editable) {
          openReadOnlyNodeModal(n);
          return;
        }
        dragState = {
          pointerId: e.pointerId,
          startX: e.clientX,
          startY: e.clientY,
          origX: Number(n.x || 0),
          origY: Number(n.y || 0),
          curX: Number(n.x || 0),
          curY: Number(n.y || 0),
          moved: false,
        };
        isInteracting = true;
        try { nodeEl.setPointerCapture(e.pointerId); } catch {}
      });

      nodeEl.addEventListener("pointermove", (e) => {
        if (!dragState || e.pointerId !== dragState.pointerId) return;
        const dx = e.clientX - dragState.startX;
        const dy = e.clientY - dragState.startY;
        if (!dragState.moved && Math.hypot(dx, dy) >= 5) {
          dragState.moved = true;
          nodeEl.classList.add("is-dragging");
        }
        if (dragState.moved) {
          dragState.curX = Math.round(dragState.origX + dx / boardPan.zoom);
          dragState.curY = Math.round(dragState.origY + dy / boardPan.zoom);
          nodeEl.style.left = `${dragState.curX}px`;
          nodeEl.style.top = `${dragState.curY}px`;
          nodePos.set(n.id, { x: dragState.curX, y: dragState.curY });
          syncEdgePositions();
        }
      });

      nodeEl.addEventListener("pointercancel", () => cancelDrag(true));
      nodeEl.addEventListener("lostpointercapture", () => cancelDrag(true));

      nodeEl.addEventListener("pointerup", async (e) => {
        if (!dragState || e.pointerId !== dragState.pointerId) return;
        const finished = dragState;
        dragState = null;
        nodeEl.classList.remove("is-dragging");
        isInteracting = false;
        if (finished.moved) {
          try {
            const payload = { scene: scene.id, id: n.id, x: finished.curX, y: finished.curY };
            await act("scene.node", payload);
          } catch (err) {
            nodePos.set(n.id, { x: finished.origX, y: finished.origY });
            nodeEl.style.left = `${finished.origX}px`;
            nodeEl.style.top = `${finished.origY}px`;
            syncEdgePositions();
            toast(err.message || "移动卡片失败", "error");
          }
          flushDeferredView();
        } else {
          flushDeferredView();
          openNodeModal(scene, n);
        }
      });

      stage.appendChild(nodeEl);
    }

    const canvas = el("div", { class: "board-canvas" }, stage);
    let panning = null;
    const stopPan = () => {
      if (!panning) return;
      panning = null;
      if (isInteracting) {
        isInteracting = false;
        flushDeferredView();
      }
    };
    canvas.addEventListener("pointerdown", (e) => {
      if (e.button !== 0 || !e.isPrimary) return;
      if (e.target !== canvas && e.target !== stage) return;
      panning = { pointerId: e.pointerId, startX: e.clientX, startY: e.clientY, origX: boardPan.x, origY: boardPan.y };
      isInteracting = true;
      try { canvas.setPointerCapture(e.pointerId); } catch {}
    });
    canvas.addEventListener("pointermove", (e) => {
      if (!panning || e.pointerId !== panning.pointerId) return;
      boardPan.x = panning.origX + (e.clientX - panning.startX);
      boardPan.y = panning.origY + (e.clientY - panning.startY);
      applyTransform();
    });
    canvas.addEventListener("pointerup", (e) => { if (panning && e.pointerId === panning.pointerId) stopPan(); });
    canvas.addEventListener("pointercancel", stopPan);
    canvas.addEventListener("lostpointercapture", stopPan);

    const setZoom = (delta) => {
      boardPan.zoom = Math.max(0.4, Math.min(2, Math.round((boardPan.zoom + delta) * 10) / 10));
      applyTransform();
    };

    return el(
      "div",
      { class: "tool-card" },
      el(
        "div",
        { style: { display: "flex", flexWrap: "wrap", gap: "6px", alignItems: "center" } },
        writable ? el("button", { type: "button", class: "btn-xs btn-soft", onClick: () => openNodeModal(scene) }, "+ 卡片") : null,
        writable ? el("button", { type: "button", class: "btn-xs", onClick: () => openEdgeModal(scene) }, "+ 连线") : null,
        admin ? el("button", { type: "button", class: "btn-xs", onClick: () => openBoardSettingsModal(scene) }, "设置") : null,
        el("div", { style: { display: "inline-flex", alignItems: "center", gap: "4px", marginLeft: "auto" } },
          el("button", { type: "button", class: "btn-xs", title: "缩小画布", onClick: () => setZoom(-0.15) }, "−"),
          zoomBadge,
          el("button", { type: "button", class: "btn-xs", title: "放大画布", onClick: () => setZoom(0.15) }, "＋"),
          el("button", {
            type: "button",
            class: "btn-xs btn-ghost",
            onClick: () => {
              boardPan = { x: 0, y: 0, zoom: 1 };
              applyTransform();
            },
          }, "重置视角")
        )
      ),
      canvas,
      el("div", { class: "field-hint" }, `共 ${nodes.length} 张卡片、${edges.length} 条连线 · 拖拽卡片可移位，拖拽空白处平移，点击连线标签可编辑/删除`)
    );
  }

  function applyView(view) {
    currentView = view;
    if (!view) return;
    const scenes = view.scenes || { active: null, items: [] };
    const items = scenes.items || [];
    const admin = isSceneAdmin(view);
    const activeId = scenes.active || null;
    const activeVisible = Boolean(activeId && items.some((it) => it.id === activeId));
    const visibleActiveId = activeVisible ? activeId : null;

    const localVisible = Boolean(localSceneId && items.some((it) => it.id === localSceneId));
    if (!localVisible) {
      followActive = true;
      localSceneId = visibleActiveId || items[0]?.id || null;
      selectedTokenId = null;
    } else if (followActive) {
      if (visibleActiveId && localSceneId !== visibleActiveId) {
        localSceneId = visibleActiveId;
        selectedTokenId = null;
      }
    } else if (visibleActiveId && localSceneId === visibleActiveId) {
      followActive = true;
    }

    const following = followActive && activeVisible;
    const activeScene = items.find((s) => s.id === localSceneId) || null;

    // 1. Header section (scene switcher & admin activate/delete)
    const headerDigest = JSON.stringify({
      items: items.map((s) => `${s.id}:${s.kind}:${s.name}`),
      activeId,
      localSceneId,
      followActive,
      admin,
    });
    if (headerDigest !== lastHeaderDigest) {
      lastHeaderDigest = headerDigest;
      clear(headerHost);

      const sceneSelect = el(
        "select",
        { style: { flex: "1" }, "aria-label": "切换场景", "data-testid": "scene-select" },
        items.length
          ? items.map((s) =>
              el(
                "option",
                { value: s.id, selected: s.id === localSceneId },
                `${s.kind === "board" ? "🗂 白板" : "🗺 地图"} · ${s.name}${s.id === activeId ? " ★" : ""}`
              )
            )
          : el("option", { value: "" }, "暂无可见场景")
      );
      sceneSelect.addEventListener("change", () => {
        const picked = sceneSelect.value;
        localSceneId = picked;
        followActive = picked === activeId;
        selectedTokenId = null;
        lastHeaderDigest = "";
        lastBoardDigest = "";
        lastMapOverlayDigest = "";
        applyView(currentView);
      });

      headerHost.append(
        el(
          "div",
          { style: { display: "flex", gap: "6px", flexWrap: "wrap", alignItems: "center" } },
          sceneSelect,
          activeVisible && !following
            ? el("button", {
                type: "button",
                class: "btn-xs btn-room-accent",
                "data-testid": "scene-follow-active",
                title: "跟随全房当前场景",
                onClick: () => {
                  followActive = true;
                  localSceneId = activeId;
                  selectedTokenId = null;
                  lastHeaderDigest = "";
                  lastBoardDigest = "";
                  lastMapOverlayDigest = "";
                  applyView(currentView);
                  toast("已恢复跟随全房场景", "ok");
                },
              }, "↻ 恢复跟随")
            : null,
          admin ? el("button", { type: "button", class: "btn-xs btn-soft", onClick: () => openCreateSceneModal("map") }, "+ 地图") : null,
          admin ? el("button", { type: "button", class: "btn-xs btn-soft", onClick: () => openCreateSceneModal("board") }, "+ 白板") : null
        )
      );

      if (activeScene) {
        if (following || (!activeVisible && activeId === null)) {
          headerHost.append(
            el("div", { class: "field-hint", "data-testid": "scene-follow-state" },
              following ? "★ 正在跟随全房当前场景" : "全房当前无激活场景，显示本地选择")
          );
        } else if (!followActive || !activeVisible) {
          headerHost.append(
            el("div",
              { class: "banner-alert warn", "data-testid": "scene-local-preview" },
              activeVisible
                ? "本地预览中：全房当前场景是别的场景，其他同步不会把你切走。"
                : "本地预览中：全房当前场景尚未可见（已删除或被隐藏），可切换或恢复跟随。"
            )
          );
        }

        if (admin) {
          headerHost.append(
            el(
              "div",
              { style: { display: "flex", gap: "6px", justifyContent: "space-between", alignItems: "center" } },
              el("span", { class: "field-hint" }, activeScene.id === scenes.active ? "★ 当前全房激活场景" : "仅本人本地预览"),
              el(
                "div",
                { style: { display: "flex", gap: "5px" } },
                activeScene.id !== scenes.active
                  ? el("button", {
                      type: "button",
                      class: "btn-xs btn-soft",
                      onClick: () => {
                        const targetSceneId = activeScene.id;
                        act("scene.activate", { scene: targetSceneId })
                          .then(() => {
                            if (localSceneId === targetSceneId) {
                              followActive = true;
                              lastHeaderDigest = "";
                              if (currentView?.scenes?.active === targetSceneId) applyView(currentView);
                            }
                            toast("已设为当前场景", "ok");
                          })
                          .catch((e) => toast(e.message, "error"));
                      },
                    }, "设为当前")
                  : null,
                el("button", {
                  type: "button",
                  class: "btn-xs btn-danger",
                  onClick: async () => {
                    if (!window.confirm(`确定删除场景「${activeScene.name}」吗？`)) return;
                    try {
                      await act("scene.delete", { scene: activeScene.id });
                      localSceneId = null;
                      followActive = true;
                      toast("场景已删除", "info");
                    } catch (err) {
                      toast(err.message || "删除失败", "error");
                    }
                  },
                }, "删除")
              )
            )
          );
        }
      }
    }

    // 2. Scene Body
    if (!activeScene) {
      if (mountedSceneMode !== "none") {
        clear(bodyHost);
        bodyHost.append(el("div", { class: "empty-state" }, "房间尚无可见地图或推理白板。"));
        mountedSceneMode = "none";
      }
      return;
    }

    if (activeScene.kind === "board") {
      const boardDigest = JSON.stringify({
        scene: activeScene,
        admin,
        writable: isRoomWritable(view) && view.me?.role !== "observer",
        meId: view.me?.id,
      });
      if (mountedSceneMode !== "board" || boardDigest !== lastBoardDigest) {
        mountedSceneMode = "board";
        lastBoardDigest = boardDigest;
        clear(bodyHost);
        bodyHost.appendChild(renderBoardScene(activeScene, view));
      }
    } else {
      updateMapScene(activeScene, view);
    }
  }

  return {
    el: root,
    update(view) {
      if (isInteracting) {
        deferredView = view;
        return;
      }
      applyView(view);
    },
  };
}
