/* Scene workspace. All untrusted text is inserted with textContent. */

const el = (tag, cls, text) => {
  const node = document.createElement(tag);
  if (cls) node.className = cls;
  if (text !== undefined) node.textContent = String(text);
  return node;
};
const button = (text, fn) => {
  const b = el("button", "", text);
  b.type = "button";
  b.addEventListener("click", fn);
  return b;
};
const manager = (me) =>
  me?.role === "kp" ||
  (me?.role === "assistant" && (me.permissions || []).includes("map"));
const dropdown = (choices, value, label) => {
  const select = el("select");
  select.setAttribute("aria-label", label);
  for (const [id, name] of choices) {
    const option = el("option", "", name);
    option.value = id;
    select.append(option);
  }
  select.value = value || "";
  return select;
};
const field = (label, input) => {
  const wrapper = el("label", "scene-field", label);
  wrapper.append(input);
  return wrapper;
};
const textInput = (value, maxLength) => {
  const input = el("input");
  input.value = value;
  input.maxLength = maxLength;
  return input;
};
const visibilityEditor = (ctx, current = "all") => {
  const publicView = el("input");
  publicView.type = "checkbox";
  publicView.checked = current === "all";
  const box = el("fieldset", "scene-visibility");
  box.append(el("legend", "", "可见席位"), field("所有席位", publicView));
  const choices = el("div", "scene-seat-choices");
  const checks = (ctx.view.seats || []).map((seat) => {
    const check = el("input");
    check.type = "checkbox";
    check.value = seat.id;
    check.checked = Array.isArray(current) && current.includes(seat.id);
    choices.append(field(seat.name, check));
    return check;
  });
  publicView.onchange = () => {
    choices.hidden = publicView.checked;
  };
  publicView.onchange();
  box.append(choices);
  return {
    box,
    value: () =>
      publicView.checked
        ? "all"
        : checks.filter((c) => c.checked).map((c) => c.value),
  };
};
const sceneDropdown = (ctx, sceneId, value) =>
  dropdown(
    [
      ["", "无关联"],
      ...(ctx.view.scenes?.items || [])
        .filter((s) => s.id !== sceneId)
        .map((s) => [s.id, s.name]),
    ],
    value,
    "关联场景",
  );

const MAX_IMAGE_BYTES = 4 * 1024 * 1024;
const ALLOWED_IMAGE_TYPES = new Set(["image/png", "image/jpeg", "image/webp"]);
const MARK_KIND_LABELS = {
  mark: "普通标记",
  terrain: "地形",
  secret: "主持人秘密",
  ping: "Ping 位置",
};

const notifyScene = (ctx, message, kind = "error") => {
  if (ctx.notify) ctx.notify(message, kind);
  else window.alert(message);
};

function editor(container, title, fields, submit, remove) {
  const dialog = el("dialog", "scene-dialog");
  const form = el("form", "scene-form");
  const actions = el("div", "scene-dialog-actions");
  const cancelBtn = button("取消", () => dialog.close());
  const save = el("button", "", "保存");
  save.type = "submit";
  actions.append(cancelBtn, save);
  let removeBtn = null;
  if (remove) {
    removeBtn = button("删除", async () => {
      if (save.disabled) return;
      save.disabled = true;
      removeBtn.disabled = true;
      try {
        if (await remove()) dialog.close();
      } finally {
        save.disabled = false;
        removeBtn.disabled = false;
      }
    });
    actions.prepend(removeBtn);
  }
  form.append(el("h3", "", title), ...fields, actions);
  dialog.append(form);
  container.append(dialog);
  dialog.onclose = () => dialog.remove();
  form.onsubmit = async (event) => {
    event.preventDefault();
    if (save.disabled) return;
    save.disabled = true;
    if (removeBtn) removeBtn.disabled = true;
    try {
      if (await submit()) dialog.close();
    } finally {
      save.disabled = false;
      if (removeBtn) removeBtn.disabled = false;
    }
  };
  dialog.showModal();
}

function showMarkDetail(container, ctx, scene, mark, send, canDelete) {
  const dialog = el("dialog", "scene-dialog");
  const body = el("div", "scene-form scene-mark-detail");
  const kindLabel = MARK_KIND_LABELS[mark.kind] || mark.kind || "地图标记";
  const authorName = mark.author
    ? ctx.view.seats?.find((s) => s.id === mark.author)?.name
    : "";
  body.append(el("h3", "", `地图标记 · ${kindLabel}`));
  body.append(
    el(
      "p",
      "scene-mark-detail-text",
      mark.text ? mark.text : "（无文字说明）",
    ),
  );
  const metaParts = [`坐标 (${mark.x}, ${mark.y})`];
  if (authorName) metaParts.push(`创建者：${authorName}`);
  body.append(el("p", "scene-hint", metaParts.join(" · ")));
  const actions = el("div", "scene-dialog-actions");
  const closeBtn = button("关闭", () => dialog.close());
  actions.append(closeBtn);
  if (canDelete) {
    const deleteBtn = button("删除标记", async () => {
      if (!window.confirm(`删除标记「${mark.text || kindLabel}」？`)) return;
      deleteBtn.disabled = true;
      try {
        if (
          await send("remove", {
            scene: scene.id,
            collection: "marks",
            id: mark.id,
          })
        ) {
          dialog.close();
        }
      } finally {
        deleteBtn.disabled = false;
      }
    });
    actions.prepend(deleteBtn);
  }
  body.append(actions);
  dialog.append(body);
  container.append(dialog);
  dialog.onclose = () => dialog.remove();
  dialog.showModal();
}

function hashKey(text) {
  let hash = 0x811c9dc5;
  for (let i = 0; i < text.length; i++) {
    hash ^= text.charCodeAt(i);
    hash = Math.imul(hash, 0x01000193);
  }
  return (hash >>> 0).toString(36);
}

function mapImageKey(scene, me, isManager, bump = 0) {
  const meId = me?.id || "";
  const ownTokens = isManager
    ? []
    : (scene.tokens || [])
        .filter((token) => token.seat === meId)
        .map((token) => [token.id, token.x, token.y, token.sight || 0]);
  return hashKey(
    JSON.stringify([
      scene.id,
      scene.revision || 0,
      Boolean(scene.fog),
      Boolean(scene.has_image),
      isManager,
      isManager ? null : scene.reveals || [],
      ownTokens,
      bump,
    ]),
  );
}

export function renderScenes(container, ctx) {
  let dirty = true;
  let destroyed = false;
  const workspace = {
    selected: null,
    mapTool: "move",
    cameras: new Map(),
    imageBumps: new Map(),
    cachedImages: new Map(),
    activeInteractions: 0,
    pendingToolStart: null,
    rulerHint: null,
    uploading: false,
    resettingFog: false,
    deferredRender: false,
    isInteracting() {
      return (
        workspace.activeInteractions > 0 ||
        Boolean(workspace.pendingToolStart) ||
        workspace.uploading
      );
    },
    beginInteraction() {
      workspace.activeInteractions += 1;
    },
    endInteraction() {
      workspace.activeInteractions = Math.max(0, workspace.activeInteractions - 1);
      workspace.flushDeferred();
    },
    flushDeferred() {
      if (destroyed || container.hidden || workspace.isInteracting()) return;
      if (workspace.deferredRender || dirty) {
        dirty = false;
        workspace.deferredRender = false;
        renderContent(container, ctx);
      }
    },
  };
  ctx.workspace = workspace;
  const signature = (view) =>
    JSON.stringify([
      view.scenes,
      view.me ? [view.me.id, view.me.role, view.me.permissions] : null,
      view.archived,
      view.game?.mode,
      view.game?.current,
      (view.game?.initiative || []).map((u) => [u.id, u.name]),
      (view.seats || []).map((s) => [s.id, s.name]),
    ]);
  let last = signature(ctx.view);
  let active = ctx.view.scenes?.active;
  const exit = (event) => {
    if (event.key !== "Escape" || container.querySelector("dialog[open]")) return;
    if (workspace.pendingToolStart) {
      workspace.pendingToolStart = null;
      const hintEl = container.querySelector(".scene-hint");
      if (hintEl) {
        hintEl.textContent =
          "坐标 0–1000。拖动棋子移动，测距与迷雾使用两次点击确定范围。";
      }
      workspace.flushDeferred();
      return;
    }
    if (container.classList.contains("scene-fullscreen")) {
      toggleFullscreen(container, false);
    }
  };
  document.addEventListener("keydown", exit);
  if (!container.hidden) {
    dirty = false;
    renderContent(container, ctx);
  }
  return {
    update(view) {
      ctx.view = view;
      if (view.scenes?.active !== active) {
        active = view.scenes?.active;
        if (active) ctx.workspace.selected = active;
      }
      if (
        ctx.workspace.pendingSelection &&
        view.scenes?.items?.some((s) => s.id === ctx.workspace.pendingSelection)
      ) {
        ctx.workspace.selected = ctx.workspace.pendingSelection;
        ctx.workspace.pendingSelection = null;
      }
      const next = signature(view);
      if (next !== last) {
        last = next;
        dirty = true;
      }
      if (!container.hidden && dirty) {
        if (workspace.isInteracting()) {
          workspace.deferredRender = true;
        } else {
          dirty = false;
          workspace.deferredRender = false;
          renderContent(container, ctx);
        }
      }
    },
    destroy() {
      destroyed = true;
      document.removeEventListener("keydown", exit);
      workspace.activeInteractions = 0;
      workspace.pendingToolStart = null;
      workspace.rulerHint = null;
      workspace.uploading = false;
      workspace.resettingFog = false;
      workspace.deferredRender = false;
      ctx.workspace.cachedImages.clear();
      container.replaceChildren();
    },
  };
}

function toggleFullscreen(container, expanded) {
  container.classList.toggle("scene-fullscreen", expanded);
  const toggle = container.querySelector("[data-fullscreen]");
  if (!toggle) return;
  toggle.textContent = expanded ? "返回分屏" : "画布全屏";
  toggle.setAttribute("aria-pressed", String(expanded));
}

function renderContent(container, ctx) {
  const { view, roomId, workspace } = ctx;
  const state = view.scenes || { items: [] };
  const scenes = state.items || [];
  const me = view.me || {};
  const isManager = manager(me);
  const canPlay = !view.archived && (isManager || me.role === "pl");
  const openEditor = container.querySelector("dialog[open]");
  for (const child of Array.from(container.children))
    if (child !== openEditor) child.remove();
  container.classList.add("scenes-workspace");
  if (!scenes.some((s) => s.id === workspace.selected))
    workspace.selected = state.active || scenes[0]?.id || null;
  const scene = scenes.find((s) => s.id === workspace.selected);
  const selectScene = (id) => {
    workspace.selected = id;
    workspace.pendingToolStart = null;
    workspace.rulerHint = null;
    workspace.deferredRender = false;
    renderContent(container, ctx);
  };
  const send = async (op, data) => {
    try {
      const result = (await ctx.act(`scene.${op}`, data)) || true;
      if (!isManager && (op === "move" || op === "approve") && data?.scene) {
        workspace.imageBumps.set(
          data.scene,
          (workspace.imageBumps.get(data.scene) || 0) + 1,
        );
      }
      return result;
    } catch (e) {
      if (!e?._notified) {
        notifyScene(ctx, e?.message || String(e), "error");
      }
      return false;
    }
  };
  const bar = el("div", "scene-bar");
  const select = el("select");
  select.setAttribute("aria-label", "场景");
  for (const s of scenes) {
    const o = el(
      "option",
      "",
      `${s.kind === "map" ? "地图" : "白板"} · ${s.name}`,
    );
    o.value = s.id;
    select.append(o);
  }
  select.value = workspace.selected || "";
  select.onchange = () => selectScene(select.value);
  bar.append(select);
  const fullscreen = button("画布全屏", () =>
    toggleFullscreen(
      container,
      !container.classList.contains("scene-fullscreen"),
    ),
  );
  fullscreen.dataset.fullscreen = "";
  bar.append(fullscreen);
  if (isManager && canPlay) {
    bar.append(
      button("新建", () => {
        const ruleset = String(
          ctx.view?.ruleset || ctx.view?.settings?.ruleset || "",
        ).toLowerCase();
        const inferredCoc =
          ruleset === "coc" ||
          (!ruleset && /coc|克苏鲁|克蘇魯/i.test(ctx.view?.settings?.rule || ""));
        const kind = dropdown(
          [
            ["map", "地图"],
            ["board", "白板"],
          ],
          inferredCoc ? "board" : "map",
          "场景类型",
        );
        const name = textInput("", 100);
        name.required = true;
        const visibility = visibilityEditor(ctx);
        editor(
          container,
          "新建场景",
          [field("类型", kind), field("名称", name), visibility.box],
          async () => {
            const created = await send("create", {
              kind: kind.value,
              name: name.value,
              visibility: visibility.value(),
            });
            if (created?.id) {
              if (ctx.view.scenes?.items?.some((s) => s.id === created.id))
                selectScene(created.id);
              else ctx.workspace.pendingSelection = created.id;
            }
            return created;
          },
        );
      }),
    );
    if (scene) {
      bar.append(
        button("设为当前场景", () => send("activate", { scene: scene.id })),
      );
      bar.append(
        button("场景设置", () => {
          const name = textInput(scene.name, 100);
          name.required = true;
          const visibility = visibilityEditor(ctx, scene.visibility);
          const link = sceneDropdown(ctx, scene.id, scene.link);
          editor(
            container,
            "场景设置",
            [field("名称", name), field("关联场景", link), visibility.box],
            () =>
              send("settings", {
                scene: scene.id,
                name: name.value,
                visibility: visibility.value(),
                link: link.value || null,
              }),
          );
        }),
      );
      bar.append(
        button("删除场景", () => {
          if (window.confirm("删除此场景？"))
            send("delete", { scene: scene.id });
        }),
      );
    }
  }
  container.append(bar);
  toggleFullscreen(container, container.classList.contains("scene-fullscreen"));
  if (!scene) {
    container.append(el("p", "scene-empty", "暂无可见场景"));
    return;
  }
  if (scene.link && scenes.some((s) => s.id === scene.link))
    bar.append(button("进入关联场景", () => selectScene(scene.link)));
  if (scene.kind === "map")
    renderMap(container, ctx, scene, send, isManager, canPlay, roomId);
  else
    renderBoard(container, ctx, scene, send, isManager, canPlay, selectScene);
}

function renderMap(container, ctx, scene, send, isManager, canPlay, roomId) {
  const workspace = ctx.workspace;
  const tools = el("div", "scene-tools");
  if (
    workspace.pendingToolStart &&
    workspace.pendingToolStart.sceneId !== scene.id
  ) {
    workspace.pendingToolStart = null;
  }
  const instruction =
    "坐标 0–1000。拖动棋子移动，测距与迷雾使用两次点击确定范围。";
  const initialHint =
    workspace.pendingToolStart?.sceneId === scene.id
      ? `起点 (${workspace.pendingToolStart.point.x}, ${workspace.pendingToolStart.point.y})，请点击终点（按 Esc 取消）`
      : workspace.rulerHint?.sceneId === scene.id
        ? workspace.rulerHint.text
        : instruction;
  const hint = el("p", "scene-hint", initialHint);
  if (canPlay) {
    const choices = [
      ["move", "移动"],
      ["ping", "Ping"],
      ["ruler", "测距"],
      ["mark", "标记"],
    ];
    if (isManager)
      choices.push(["reveal", "揭露"], ["cover", "遮盖"], ["draw", "绘图"]);
    if (!choices.some(([value]) => value === workspace.mapTool))
      workspace.mapTool = "move";
    for (const [value, label] of choices) {
      const b = button(label, () => {
        workspace.mapTool = value;
        const hadPending = Boolean(workspace.pendingToolStart);
        workspace.pendingToolStart = null;
        workspace.rulerHint = null;
        hint.textContent = instruction;
        for (const c of tools.querySelectorAll("[data-tool]"))
          c.classList.toggle("selected", c.dataset.tool === value);
        if (hadPending) workspace.flushDeferred();
      });
      b.dataset.tool = value;
      b.classList.toggle("selected", workspace.mapTool === value);
      tools.append(b);
    }
  }
  if (isManager && canPlay) {
    tools.append(
      button("地图设置", () => {
        const grid = dropdown(
          [
            ["square", "方格"],
            ["hex", "六边形"],
            ["none", "无网格"],
          ],
          scene.grid,
          "网格",
        );
        const gridSize = numericInput(scene.grid_size, 5, 500);
        const scale = numericInput(scene.scale, 0.001, 100000);
        const unit = textInput(scene.unit, 12);
        unit.required = true;
        const fog = el("input");
        fog.type = "checkbox";
        fog.checked = scene.fog;
        editor(
          container,
          "地图设置",
          [
            field("网格", grid),
            field("每格大小（地图坐标）", gridSize),
            field("每格距离", scale),
            field("距离单位", unit),
            field("战争迷雾", fog),
          ],
          () =>
            send("settings", {
              scene: scene.id,
              grid: grid.value,
              grid_size: gridSize.valueAsNumber,
              scale: scale.valueAsNumber,
              unit: unit.value,
              fog: fog.checked,
            }),
        );
      }),
    );
    const upload = el("label", "scene-upload");
    const uploadText = el("span", "", "上传底图");
    const file = el("input");
    file.type = "file";
    file.accept = "image/png,image/jpeg,image/webp";
    file.onchange = () => {
      const picked = file.files?.[0];
      if (!picked) return;
      if (picked.type && !ALLOWED_IMAGE_TYPES.has(picked.type)) {
        file.value = "";
        notifyScene(ctx, "仅支持 PNG、JPEG 或 WebP 格式底图", "error");
        return;
      }
      if (picked.size <= 0) {
        file.value = "";
        notifyScene(ctx, "所选底图文件为空", "error");
        return;
      }
      if (picked.size > MAX_IMAGE_BYTES) {
        file.value = "";
        notifyScene(ctx, "底图文件不能超过 4 MiB", "error");
        return;
      }
      const finishUpload = () => {
        file.value = "";
        file.disabled = false;
        upload.classList.remove("is-uploading");
        uploadText.textContent = "上传底图";
        workspace.uploading = false;
        workspace.flushDeferred();
      };
      workspace.uploading = true;
      file.disabled = true;
      upload.classList.add("is-uploading");
      uploadText.textContent = "正在上传底图…";
      const reader = new FileReader();
      reader.onerror = () => {
        finishUpload();
        notifyScene(ctx, "读取底图文件失败，请重试", "error");
      };
      reader.onabort = () => {
        finishUpload();
      };
      reader.onload = async () => {
        try {
          const ok = await send("settings", {
            scene: scene.id,
            image: reader.result,
          });
          if (ok) notifyScene(ctx, "底图已更新", "success");
        } finally {
          finishUpload();
        }
      };
      reader.readAsDataURL(picked);
    };
    upload.append(uploadText, file);
    tools.append(upload);
    tools.append(
      button("添加棋子", () => editToken(container, ctx, scene, send)),
    );
    if (scene.fog !== false) {
      const resetFogBtn = button("重置迷雾", async () => {
        if (workspace.resettingFog || resetFogBtn.disabled) return;
        if (!window.confirm("确定重置当前地图的迷雾与探索记录吗？")) return;
        workspace.resettingFog = true;
        resetFogBtn.disabled = true;
        try {
          const ok = await send("fog_reset", { scene: scene.id });
          if (ok) notifyScene(ctx, "地图迷雾已重置", "success");
        } finally {
          workspace.resettingFog = false;
          if (resetFogBtn.isConnected) resetFogBtn.disabled = false;
          const liveBtn = container.querySelector('[data-action="fog-reset"]');
          if (liveBtn) liveBtn.disabled = false;
        }
      });
      resetFogBtn.dataset.action = "fog-reset";
      resetFogBtn.disabled = workspace.resettingFog;
      tools.append(resetFogBtn);
    }
    if (scene.can_undo_draw)
      tools.append(
        button("撤销上笔", () => send("undo_draw", { scene: scene.id })),
      );
  }
  container.append(tools);
  container.append(hint);
  const map = el("div", `scene-map grid-${scene.grid}`);
  map.style.setProperty("--grid-size", `${scene.grid_size / 10}%`);
  const imageKey = mapImageKey(
    scene,
    ctx.view.me,
    isManager,
    workspace.imageBumps.get(scene.id) || 0,
  );
  const mapError = el("div", "scene-map-error");
  mapError.hidden = true;
  mapError.append(
    el("p", "", "地图图片加载失败，可能是网络波动或服务器繁忙。"),
    button("重新加载地图", () => {
      workspace.cachedImages.delete(scene.id);
      workspace.imageBumps.set(
        scene.id,
        (workspace.imageBumps.get(scene.id) || 0) + 1,
      );
      renderContent(container, ctx);
    }),
  );
  const cached = workspace.cachedImages.get(scene.id);
  const cacheUsable =
    cached &&
    cached.key === imageKey &&
    !cached.failed &&
    !(cached.img.complete && cached.img.naturalWidth === 0);
  let img;
  if (cacheUsable) {
    img = cached.img;
    if (img.naturalWidth && img.naturalHeight) {
      map.style.setProperty(
        "--image-ratio",
        String(img.naturalWidth / img.naturalHeight),
      );
    }
  } else {
    if (cached && cached.failed) workspace.cachedImages.delete(scene.id);
    img = el("img", "scene-map-image");
    img.alt = "权限与迷雾裁剪后的地图";
    img.draggable = false;
    img.src = `/api/rooms/${encodeURIComponent(roomId)}/maps/${encodeURIComponent(scene.id)}?v=${encodeURIComponent(imageKey)}`;
    workspace.cachedImages.set(scene.id, { key: imageKey, img, failed: false });
    const liveIds = new Set((ctx.view.scenes?.items || []).map((item) => item.id));
    for (const id of workspace.cachedImages.keys()) {
      if (!liveIds.has(id)) workspace.cachedImages.delete(id);
    }
  }
  img.onload = () => {
    const entry = workspace.cachedImages.get(scene.id);
    if (entry && entry.img === img) entry.failed = false;
    mapError.hidden = true;
    if (img.naturalWidth && img.naturalHeight) {
      map.style.setProperty(
        "--image-ratio",
        String(img.naturalWidth / img.naturalHeight),
      );
    }
  };
  img.onerror = () => {
    const entry = workspace.cachedImages.get(scene.id);
    if (entry && entry.img === img) {
      entry.failed = true;
      workspace.cachedImages.delete(scene.id);
    }
    mapError.hidden = false;
  };
  map.append(img);
  const overlay = el("div", "scene-map-overlay");
  map.append(overlay, mapError);
  const coordsAt = (clientX, clientY) => {
    const r = overlay.getBoundingClientRect();
    return {
      x: Math.max(
        0,
        Math.min(1000, Math.round(((clientX - r.left) / r.width) * 1000)),
      ),
      y: Math.max(
        0,
        Math.min(1000, Math.round(((clientY - r.top) / r.height) * 1000)),
      ),
    };
  };
  const coords = (event) => coordsAt(event.clientX, event.clientY);
  overlay.addEventListener("pointerdown", (event) => {
    if (
      event.target !== overlay ||
      event.button !== 0 ||
      !canPlay ||
      !isManager ||
      workspace.mapTool !== "draw"
    )
      return;
    const svg = document.createElementNS("http://www.w3.org/2000/svg", "svg");
    svg.setAttribute("class", "scene-stroke");
    svg.setAttribute("viewBox", "0 0 1000 1000");
    svg.setAttribute("preserveAspectRatio", "none");
    const line = document.createElementNS(svg.namespaceURI, "polyline");
    const path = [coords(event)];
    svg.append(line);
    overlay.append(svg);
    const sample = (dx, dy) => {
      const end = coordsAt(event.clientX + dx, event.clientY + dy);
      const previous = path[path.length - 1];
      if (
        path.length < 99 &&
        Math.hypot(previous.x - end.x, previous.y - end.y) >= 5
      )
        path.push(end);
      line.setAttribute(
        "points",
        [...path, end].map((p) => `${p.x},${p.y}`).join(" "),
      );
    };
    dragPointer(
      overlay,
      event,
      sample,
      async (dx, dy) => {
        try {
          if (path.length > 1 || Math.hypot(dx, dy) > 3) {
            path.push(coordsAt(event.clientX + dx, event.clientY + dy));
            await send("draw", { scene: scene.id, path });
          }
        } finally {
          svg.remove();
        }
      },
      () => svg.remove(),
      workspace,
    );
  });
  overlay.addEventListener("click", async (ev) => {
    if (ev.target !== overlay || !canPlay) return;
    const p = coords(ev);
    const mapTool = workspace.mapTool;
    if (mapTool === "ping") await send("ping", { scene: scene.id, ...p });
    else if (mapTool === "mark") {
      const text = textInput("", 200);
      const kind = dropdown(
        [
          ["mark", "普通标记"],
          ["terrain", "地形"],
          ["secret", "主持人秘密"],
        ],
        "mark",
        "标记类型",
      );
      const visibility = visibilityEditor(ctx);
      editor(
        container,
        "添加地图标记",
        [
          field("内容", text),
          ...(isManager ? [field("类型", kind), visibility.box] : []),
        ],
        () =>
          send("mark", {
            scene: scene.id,
            ...p,
            text: text.value,
            kind: kind.value,
            visibility: visibility.value(),
          }),
      );
    } else if (["reveal", "cover", "ruler"].includes(mapTool)) {
      const pending = workspace.pendingToolStart;
      if (!pending || pending.sceneId !== scene.id || pending.tool !== mapTool) {
        workspace.pendingToolStart = { sceneId: scene.id, tool: mapTool, point: p };
        workspace.rulerHint = null;
        hint.textContent = `起点 (${p.x}, ${p.y})，请点击终点（按 Esc 取消）`;
        return;
      }
      const start = pending.point;
      workspace.pendingToolStart = null;
      if (mapTool === "ruler") {
        const resultText = `距离 ${((Math.hypot(p.x - start.x, p.y - start.y) / scene.grid_size) * scene.scale).toFixed(2)} ${scene.unit}`;
        workspace.rulerHint = { sceneId: scene.id, text: resultText };
        hint.textContent = resultText;
        workspace.flushDeferred();
      } else {
        const x = Math.min(p.x, start.x),
          y = Math.min(p.y, start.y),
          w = Math.abs(p.x - start.x),
          h = Math.abs(p.y - start.y);
        workspace.beginInteraction();
        try {
          if (w && h)
            await send("fog", { scene: scene.id, mode: mapTool, x, y, w, h });
        } finally {
          workspace.endInteraction();
        }
      }
    }
  });
  for (const mark of scene.marks || []) {
    const kindLabel = MARK_KIND_LABELS[mark.kind] || mark.kind || "地图标记";
    const m = el(
      "button",
      `scene-mark ${mark.kind}`,
      mark.kind === "ping" ? "◎" : mark.kind === "secret" ? "◆" : "✦",
    );
    m.type = "button";
    m.title = mark.text || kindLabel;
    m.setAttribute(
      "aria-label",
      `${kindLabel}：${mark.text || "无文字说明"}`,
    );
    m.style.left = `${mark.x / 10}%`;
    m.style.top = `${mark.y / 10}%`;
    m.onclick = (event) => {
      event.stopPropagation();
      const canDelete =
        canPlay && (isManager || mark.author === ctx.view.me?.id);
      showMarkDetail(container, ctx, scene, mark, send, canDelete);
    };
    overlay.append(m);
  }
  for (const token of scene.tokens || []) {
    const t = el(
      "button",
      `scene-token${scene.current === token.id ? " active" : ""}`,
    );
    t.type = "button";
    t.style.left = `${token.x / 10}%`;
    t.style.top = `${token.y / 10}%`;
    t.append(el("strong", "", token.name));
    if (token.max_hp > 0) {
      const hp = el("meter", "scene-hp");
      hp.min = 0;
      hp.max = token.max_hp;
      hp.value = Math.max(0, Math.min(token.hp, token.max_hp));
      hp.setAttribute(
        "aria-label",
        `${token.name} HP ${token.hp}/${token.max_hp}`,
      );
      t.append(hp, el("small", "", `${token.hp}/${token.max_hp}`));
    }
    if (token.status) t.append(el("small", "", token.status));
    const movable =
      canPlay &&
      (isManager ||
        (ctx.view.me.role === "pl" && token.seat === ctx.view.me.id));
    if (movable) {
      t.addEventListener("pointerdown", (ev) => {
        if (workspace.mapTool !== "move" || ev.button !== 0) return;
        try {
          t.setPointerCapture(ev.pointerId);
        } catch {}
        workspace.beginInteraction();
        let settled = false;
        const finishInteraction = () => {
          if (settled) return;
          settled = true;
          workspace.endInteraction();
        };
        const origin = { x: ev.clientX, y: ev.clientY };
        const path = [{ x: token.x, y: token.y }];
        const move = (e) => {
          const next = coords(e);
          const previous = path[path.length - 1];
          if (
            path.length < 100 &&
            Math.hypot(next.x - previous.x, next.y - previous.y) >= 20
          )
            path.push(next);
          t.style.left = `${next.x / 10}%`;
          t.style.top = `${next.y / 10}%`;
        };
        const cleanup = () => {
          t.removeEventListener("pointermove", move);
          t.removeEventListener("pointerup", done);
          t.removeEventListener("pointercancel", cancel);
          t.removeEventListener("lostpointercapture", cancel);
        };
        const done = async (e) => {
          cleanup();
          try {
            if (Math.hypot(e.clientX - origin.x, e.clientY - origin.y) > 4) {
              const last = coords(e);
              t.style.left = `${last.x / 10}%`;
              t.style.top = `${last.y / 10}%`;
              path.splice(Math.min(path.length, 99), Infinity, last);
              const ok = await send("move", {
                scene: scene.id,
                id: token.id,
                ...last,
                path,
              });
              if (!ok) {
                t.style.left = `${token.x / 10}%`;
                t.style.top = `${token.y / 10}%`;
              }
            } else {
              t.style.left = `${token.x / 10}%`;
              t.style.top = `${token.y / 10}%`;
              if (isManager) editToken(container, ctx, scene, send, token);
            }
          } finally {
            finishInteraction();
          }
        };
        const cancel = () => {
          cleanup();
          t.style.left = `${token.x / 10}%`;
          t.style.top = `${token.y / 10}%`;
          finishInteraction();
        };
        t.addEventListener("pointermove", move);
        t.addEventListener("pointerup", done);
        t.addEventListener("pointercancel", cancel);
        t.addEventListener("lostpointercapture", cancel);
      });
      t.onclick = (event) => {
        if (isManager && event.detail === 0)
          editToken(container, ctx, scene, send, token);
      };
    }
    overlay.append(t);
  }
  container.append(map);
  if (scene.proposals?.length) {
    const list = el("div", "scene-proposals");
    list.append(el("strong", "", "移动申请"));
    for (const p of scene.proposals) {
      const name = ctx.view.seats?.find((s) => s.id === p.seat)?.name || "玩家";
      const end = p.path[p.path.length - 1];
      const row = el("div", "", `${name} → (${end.x}, ${end.y})`);
      row.title = p.path.map((q) => `(${q.x},${q.y})`).join(" → ");
      if (isManager && canPlay) {
        const acceptBtn = button("批准", async () => {
          acceptBtn.disabled = true;
          rejectBtn.disabled = true;
          try {
            await send("approve", {
              scene: scene.id,
              id: p.id,
              decision: "accept",
            });
          } finally {
            acceptBtn.disabled = false;
            rejectBtn.disabled = false;
          }
        });
        const rejectBtn = button("拒绝", async () => {
          acceptBtn.disabled = true;
          rejectBtn.disabled = true;
          try {
            await send("approve", {
              scene: scene.id,
              id: p.id,
              decision: "reject",
            });
          } finally {
            acceptBtn.disabled = false;
            rejectBtn.disabled = false;
          }
        });
        row.append(acceptBtn, rejectBtn);
      }
      list.append(row);
    }
    container.append(list);
  }
}

function numericInput(value, min, max) {
  const input = el("input");
  input.type = "number";
  input.required = true;
  input.value = value;
  input.min = min;
  input.max = max;
  input.step = "any";
  return input;
}

function editToken(container, ctx, scene, send, token) {
  const initiative = dropdown(
    [
      ["", "按控制席位识别"],
      ...(ctx.view.game?.initiative || []).map((u) => [u.id, u.name]),
    ],
    token?.initiative,
    "先攻单位",
  );
  const seat = dropdown(
    [["", "NPC"], ...(ctx.view.seats || []).map((s) => [s.id, s.name])],
    token?.seat,
    "控制席位",
  );
  const name = textInput(token?.name || "", 80);
  name.required = true;
  const hp = numericInput(token?.hp ?? 0, -100000, 100000);
  const maxHp = numericInput(token?.max_hp ?? 0, 0, 100000);
  const status = textInput(token?.status || "", 100);
  const sight = numericInput(token?.sight ?? 100, 0, 1000);
  const visibility = visibilityEditor(ctx, token?.visibility);
  editor(
    container,
    token ? "编辑棋子" : "添加棋子",
    [
      field("名称", name),
      field("控制席位", seat),
      field("先攻单位", initiative),
      field("当前 HP", hp),
      field("最大 HP", maxHp),
      field("状态", status),
      field("视野半径", sight),
      visibility.box,
    ],
    () =>
      send("token", {
        scene: scene.id,
        id: token?.id,
        name: name.value,
        hp: hp.valueAsNumber,
        max_hp: maxHp.valueAsNumber,
        status: status.value,
        sight: sight.valueAsNumber,
        seat: seat.value || null,
        initiative: initiative.value || null,
        visibility: visibility.value(),
      }),
    token &&
      (() =>
        window.confirm("删除棋子？") &&
        send("remove", {
          scene: scene.id,
          collection: "tokens",
          id: token.id,
        })),
  );
}

const boardKinds = [
  ["location", "地点"],
  ["person", "人物"],
  ["clue", "线索"],
  ["group", "分组"],
  ["note", "便利贴"],
];
const boardKindLabels = new Map(boardKinds);

function editNode(container, ctx, scene, send, isManager, position, node) {
  const kind = dropdown(
    boardKinds,
    node?.kind || (isManager ? "clue" : "note"),
    "卡片类型",
  );
  const title = textInput(node?.title || "", 100);
  title.required = true;
  const text = el("textarea");
  text.value = node?.text || "";
  text.maxLength = 2000;
  const visibility = visibilityEditor(ctx, node?.visibility);
  const link = sceneDropdown(ctx, scene.id, node?.link);
  editor(
    container,
    node ? "编辑卡片" : isManager ? "添加卡片" : "添加个人便利贴",
    [
      ...(isManager ? [field("类型", kind)] : []),
      field("标题", title),
      field("内容", text),
      ...(isManager ? [field("关联场景", link), visibility.box] : []),
    ],
    () =>
      send("node", {
        scene: scene.id,
        id: node?.id,
        kind: kind.value,
        title: title.value,
        text: text.value,
        ...position,
        ...(isManager
          ? { visibility: visibility.value(), link: link.value || null }
          : {}),
      }),
    node &&
      (() =>
        window.confirm("删除卡片及其连线？") &&
        send("remove", { scene: scene.id, collection: "nodes", id: node.id })),
  );
}

function editEdge(container, ctx, scene, send, isManager, edge) {
  const nodes = scene.nodes.map((n) => [n.id, n.title]);
  const from = dropdown(nodes, edge?.from || nodes[0][0], "起点");
  const to = dropdown(nodes, edge?.to || nodes[1][0], "终点");
  const text = textInput(edge?.text || "", 200);
  const visibility = visibilityEditor(ctx, edge?.visibility);
  editor(
    container,
    edge?.proposed && isManager
      ? "确认关联提议"
      : edge
        ? "编辑连线"
        : isManager
          ? "添加连线"
          : "提议关联",
    [
      field("起点", from),
      field("终点", to),
      field("关系说明", text),
      ...(isManager ? [visibility.box] : []),
    ],
    () =>
      send("edge", {
        scene: scene.id,
        id: edge?.id,
        from: from.value,
        to: to.value,
        text: text.value,
        ...(isManager ? { visibility: visibility.value() } : {}),
      }),
    edge &&
      (() =>
        window.confirm("删除关联？") &&
        send("remove", { scene: scene.id, collection: "edges", id: edge.id })),
  );
}

function dragPointer(target, down, move, commit, cancel, workspace) {
  try {
    target.setPointerCapture(down.pointerId);
  } catch {}
  workspace?.beginInteraction?.();
  let settled = false;
  const finish = () => {
    if (settled) return;
    settled = true;
    workspace?.endInteraction?.();
  };
  const offset = (event) => [
    event.clientX - down.clientX,
    event.clientY - down.clientY,
  ];
  const moving = (event) => move(...offset(event));
  const cleanup = () => {
    target.removeEventListener("pointermove", moving);
    target.removeEventListener("pointerup", done);
    target.removeEventListener("pointercancel", cancelled);
    target.removeEventListener("lostpointercapture", cancelled);
  };
  const done = async (event) => {
    cleanup();
    try {
      await commit(...offset(event));
    } finally {
      finish();
    }
  };
  const cancelled = () => {
    cleanup();
    try {
      cancel();
    } finally {
      finish();
    }
  };
  target.addEventListener("pointermove", moving);
  target.addEventListener("pointerup", done);
  target.addEventListener("pointercancel", cancelled);
  target.addEventListener("lostpointercapture", cancelled);
}

function renderBoard(
  container,
  ctx,
  scene,
  send,
  isManager,
  canPlay,
  selectScene,
) {
  const tools = el("div", "scene-tools");
  const viewport = el("div", "scene-board-scroll");
  viewport.tabIndex = 0;
  viewport.setAttribute("aria-label", "推理白板");
  const board = el("div", "scene-board");
  const nodes = scene.nodes || [];
  const camera = ctx.workspace.cameras.get(scene.id) || {
    x: -430,
    y: -450,
    scale: 1,
  };
  ctx.workspace.cameras.set(scene.id, camera);

  const paint = () => {
    board.style.transform = `translate(${camera.x}px, ${camera.y}px) scale(${camera.scale})`;
    viewport.style.backgroundSize = `${20 * camera.scale}px ${20 * camera.scale}px`;
    viewport.style.backgroundPosition = `${camera.x}px ${camera.y}px`;
  };
  const zoom = (
    factor,
    x = viewport.clientWidth / 2,
    y = viewport.clientHeight / 2,
  ) => {
    const scale = Math.max(0.15, Math.min(3, camera.scale * factor));
    camera.x = x + ((camera.x - x) * scale) / camera.scale;
    camera.y = y + ((camera.y - y) * scale) / camera.scale;
    camera.scale = scale;
    paint();
  };
  tools.append(
    button("缩小", () => zoom(0.8)),
    button("放大", () => zoom(1.25)),
    button("回到卡片", () => {
      const anchor = nodes[0] || { x: 500, y: 500 };
      Object.assign(camera, { x: 30 - anchor.x, y: 30 - anchor.y, scale: 1 });
      paint();
    }),
  );
  viewport.addEventListener(
    "wheel",
    (event) => {
      event.preventDefault();
      const bounds = viewport.getBoundingClientRect();
      zoom(
        event.deltaY < 0 ? 1.15 : 1 / 1.15,
        event.clientX - bounds.left,
        event.clientY - bounds.top,
      );
    },
    { passive: false },
  );
  viewport.onkeydown = (event) => {
    if (event.target !== viewport) return;
    const offset = {
      ArrowLeft: [45, 0],
      ArrowRight: [-45, 0],
      ArrowUp: [0, 45],
      ArrowDown: [0, -45],
    }[event.key];
    if (!offset) return;
    event.preventDefault();
    camera.x += offset[0];
    camera.y += offset[1];
    paint();
  };
  viewport.onpointerdown = (event) => {
    if (event.button !== 0 || event.target.closest(".scene-card, line")) return;
    const { x, y } = camera;
    const pan = (dx, dy) => {
      camera.x = x + dx;
      camera.y = y + dy;
      paint();
    };
    viewport.classList.add("panning");
    dragPointer(
      viewport,
      event,
      pan,
      (dx, dy) => {
        pan(dx, dy);
        viewport.classList.remove("panning");
      },
      () => {
        pan(0, 0);
        viewport.classList.remove("panning");
      },
      ctx.workspace,
    );
  };
  if (canPlay) {
    tools.append(
      button(isManager ? "添加卡片" : "添加个人便利贴", () => {
        const x =
          Math.round((viewport.clientWidth / 2 - camera.x) / camera.scale) - 90;
        let y =
          Math.round((viewport.clientHeight / 2 - camera.y) / camera.scale) -
          35;
        while (
          nodes.some((n) => Math.abs(n.x - x) < 190 && Math.abs(n.y - y) < 100)
        )
          y += 110;
        editNode(container, ctx, scene, send, isManager, { x, y });
      }),
    );
    const link = button(isManager ? "添加连线" : "提议关联", () =>
      editEdge(container, ctx, scene, send, isManager),
    );
    link.disabled = nodes.length < 2;
    tools.append(link);
  }
  container.append(
    tools,
    el("p", "scene-hint", "拖动空白平移，滚轮缩放。拖动卡片可调整位置。"),
  );
  const svg = document.createElementNS("http://www.w3.org/2000/svg", "svg");
  svg.setAttribute("class", "scene-edges");
  board.append(svg);
  const positions = new Map(nodes.map((n) => [n.id, { x: n.x, y: n.y }]));
  const lines = [];
  const paintLines = () => {
    for (const { edge, line } of lines) {
      const a = positions.get(edge.from),
        b = positions.get(edge.to);
      line.setAttribute("x1", a.x + 90);
      line.setAttribute("y1", a.y + 30);
      line.setAttribute("x2", b.x + 90);
      line.setAttribute("y2", b.y + 30);
    }
  };
  for (const edge of scene.edges || []) {
    const line = document.createElementNS(svg.namespaceURI, "line");
    if (edge.proposed) line.setAttribute("stroke-dasharray", "7 5");
    const title = document.createElementNS(svg.namespaceURI, "title");
    title.textContent = edge.text || "关联";
    line.append(title);
    if (
      canPlay &&
      (isManager || (edge.proposed && edge.author === ctx.view.me.id))
    ) {
      line.setAttribute("role", "button");
      line.setAttribute("tabindex", "0");
      line.setAttribute("aria-label", edge.text || "编辑连线");
      const edit = () => editEdge(container, ctx, scene, send, isManager, edge);
      line.onclick = edit;
      line.onkeydown = (event) => {
        if (event.key === "Enter" || event.key === " ") {
          event.preventDefault();
          edit();
        }
      };
    }
    lines.push({ edge, line });
    svg.append(line);
  }
  for (const node of nodes) {
    const card = el("article", `scene-card ${node.kind}`);
    const place = (x, y) => {
      positions.set(node.id, { x, y });
      card.style.left = `${x}px`;
      card.style.top = `${y}px`;
    };
    place(node.x, node.y);
    card.append(
      el("small", "", boardKindLabels.get(node.kind)),
      el("strong", "", node.title),
      el("p", "", node.text),
    );
    if (node.link)
      card.append(button("进入关联场景", () => selectScene(node.link)));
    const editable =
      canPlay &&
      (isManager || (node.author === ctx.view.me.id && node.kind === "note"));
    if (editable) {
      const edit = () =>
        editNode(container, ctx, scene, send, isManager, {}, node);
      card.append(button("编辑卡片", edit));
      card.ondblclick = (event) => {
        if (!event.target.closest("button")) edit();
      };
      card.onpointerdown = (event) => {
        if (event.button !== 0 || event.target.closest("button")) return;
        const position = (dx, dy) => [
          Math.round(node.x + dx / camera.scale),
          Math.round(node.y + dy / camera.scale),
        ];
        const move = (dx, dy) => {
          place(...position(dx, dy));
          paintLines();
        };
        const done = async (dx, dy) => {
          if (Math.hypot(dx, dy) > 4) {
            const [x, y] = position(dx, dy);
            if (await send("node", { scene: scene.id, id: node.id, x, y }))
              return;
          }
          move(0, 0);
        };
        dragPointer(card, event, move, done, () => move(0, 0), ctx.workspace);
      };
    }
    board.append(card);
  }
  viewport.append(board);
  container.append(viewport);
  paint();
  paintLines();
}
