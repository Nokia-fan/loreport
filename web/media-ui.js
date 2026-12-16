/**
 * Loreport Shared Media Layer — Safe DOM UI Components
 *
 * Shared across Classic (/), Studio V2 (/v2/), Desk V3 (/v3/), and My AI (/agents.js).
 * All user-controlled strings are set exclusively via textContent / DOM properties.
 */

import {
  MEDIA_LIMITS,
  createMediaRequestId,
  encodePortrayalValue,
  extractClipboardImages,
  extractDroppedFiles,
  formatFileSize,
  isPersistedNpcId,
  mediaClient as defaultMediaClient,
  normalizeAttachments,
  normalizeDesktopBackground,
  normalizeNpcIdentities,
  resolvePortrayalSelection,
  sanitizeMediaUrl,
  validateImageFile,
} from "./media-shared.js";

function dom(tag, props = null, ...children) {
  const node = document.createElement(tag);
  if (props) {
    for (const [key, value] of Object.entries(props)) {
      if (value === undefined || value === null || value === false) continue;
      if (key === "class" || key === "className") {
        node.className = String(value);
      } else if (key === "dataset" && typeof value === "object") {
        for (const [dk, dv] of Object.entries(value)) {
          if (dv !== undefined && dv !== null) node.dataset[dk] = String(dv);
        }
      } else if (key === "style" && typeof value === "object") {
        Object.assign(node.style, value);
      } else if (key.startsWith("on") && typeof value === "function") {
        node.addEventListener(key.slice(2).toLowerCase(), value);
      } else if (key === "value" && "value" in node) {
        node.value = String(value);
      } else if (key === "checked" && "checked" in node) {
        node.checked = Boolean(value);
      } else if (
        key === "disabled" ||
        key === "hidden" ||
        key === "readOnly" ||
        key === "required" ||
        key === "selected" ||
        key === "multiple" ||
        key === "open"
      ) {
        node[key] = Boolean(value);
      } else {
        node.setAttribute(key, value === true ? "" : String(value));
      }
    }
  }
  const appendAll = (items) => {
    for (const item of items) {
      if (item === undefined || item === null || item === false) continue;
      if (Array.isArray(item)) appendAll(item);
      else if (item instanceof Node) node.appendChild(item);
      else node.appendChild(document.createTextNode(String(item)));
    }
  };
  appendAll(children);
  return node;
}

export function detectUiVariant() {
  if (typeof document === "undefined") return "classic";
  if (document.body?.id === "desk") return "v3";
  if (document.documentElement?.hasAttribute("data-theme")) return "v2";
  return "classic";
}

function resolveDialogHost(explicitHost) {
  if (explicitHost && explicitHost.isConnected) return explicitHost;
  const v3Main = document.querySelector("#desk #main");
  if (v3Main && v3Main.isConnected) return v3Main;
  return document.body;
}

function firstGlyph(text, kind = "human") {
  const clean = String(text || "").trim();
  if (clean) {
    const chars = Array.from(clean);
    return (chars[0] || "?").toUpperCase();
  }
  if (kind === "ai") return "AI";
  if (kind === "npc") return "N";
  if (kind === "system") return "✦";
  return "?";
}

function wireDialogDismiss(dialog, onClose, canClose = () => true) {
  let backdropDown = false;
  dialog.addEventListener("pointerdown", (e) => {
    backdropDown = e.target === dialog;
  });
  dialog.addEventListener("click", (e) => {
    if (backdropDown && e.target === dialog) {
      backdropDown = false;
      if (canClose()) {
        dialog.close();
      }
    }
  });
  dialog.addEventListener("close", () => {
    onClose?.();
  });
}

export function closeAllMediaDialogs() {
  if (typeof document === "undefined") return;
  for (const dialog of Array.from(document.querySelectorAll("dialog.lp-dialog"))) {
    try {
      if (dialog.open) {
        dialog.close();
      } else if (dialog.isConnected) {
        dialog.remove();
      }
    } catch {
      try {
        dialog.remove();
      } catch {
        // ignore
      }
    }
  }
}

function appendRetryParam(url, attempt) {
  if (!url || String(url).startsWith("blob:")) return url;
  const sep = url.includes("?") ? "&" : "?";
  return `${url}${sep}_retry=${attempt}_${Date.now()}`;
}

// ============================================================================
// 1. Unified Avatar Component (Player / AI / NPC / System)
// ============================================================================

export function createAvatarNode({
  url = null,
  name = "",
  fallbackText = "",
  kind = "human",
  size = "md",
  shape = "circle",
  interactive = false,
  title = "",
  alt = "",
  testId = "",
  className = "",
} = {}) {
  const tag = interactive ? "button" : "span";
  const node = dom(tag, {
    type: interactive ? "button" : undefined,
    class: [
      "lp-avatar",
      `lp-avatar-${size}`,
      `lp-avatar-${kind}`,
      shape === "rounded" ? "lp-avatar-rounded" : "lp-avatar-circle",
      interactive ? "lp-avatar-interactive" : "",
      className,
    ]
      .filter(Boolean)
      .join(" "),
    title: title || undefined,
    "aria-label": interactive ? title || alt || `${name || "角色"}头像` : undefined,
    "data-kind": kind,
    "data-testid": testId || undefined,
  });

  const fallback = dom("span", { class: "lp-avatar-fallback", "aria-hidden": "true" });
  node.append(fallback);

  updateAvatarNode(node, { url, name, fallbackText, kind, alt });
  return node;
}

export function updateAvatarNode(node, { url = null, name = "", fallbackText = "", kind, alt = "" } = {}) {
  if (!node) return node;
  const effectiveKind = kind || node.dataset.kind || "human";
  if (kind && kind !== node.dataset.kind) {
    node.classList.remove("lp-avatar-human", "lp-avatar-ai", "lp-avatar-npc", "lp-avatar-system");
    node.classList.add(`lp-avatar-${kind}`);
    node.dataset.kind = kind;
  }

  const glyph = firstGlyph(fallbackText || name, effectiveKind);
  const fallback = node.querySelector(".lp-avatar-fallback");
  if (fallback && fallback.textContent !== glyph) {
    fallback.textContent = glyph;
  }

  const safeUrl = sanitizeMediaUrl(url, { allowBlob: true });
  const prevUrl = node.dataset.avatarUrl || "";
  if (!safeUrl) {
    const existingImg = node.querySelector(".lp-avatar-img");
    if (existingImg) existingImg.remove();
    node.classList.remove("has-img");
    node.dataset.avatarUrl = "";
    node.dataset.avatarFailedUrl = "";
    return node;
  }

  if (safeUrl === prevUrl && node.dataset.avatarFailedUrl === safeUrl) {
    return node;
  }

  if (safeUrl === prevUrl && node.querySelector(".lp-avatar-img")) {
    const existingImg = node.querySelector(".lp-avatar-img");
    const nextAlt = alt || (name ? `${name}的头像` : "头像");
    if (existingImg.alt !== nextAlt) existingImg.alt = nextAlt;
    return node;
  }

  node.dataset.avatarUrl = safeUrl;
  node.dataset.avatarFailedUrl = "";
  let img = node.querySelector(".lp-avatar-img");
  if (!img) {
    img = dom("img", {
      class: "lp-avatar-img",
      loading: "lazy",
      decoding: "async",
      draggable: "false",
    });
    img.addEventListener("load", () => {
      const targetUrl = img.dataset.targetUrl || "";
      if (targetUrl && node.dataset.avatarUrl === targetUrl) {
        node.dataset.avatarFailedUrl = "";
        node.classList.add("has-img");
      }
    });
    img.addEventListener("error", () => {
      const targetUrl = img.dataset.targetUrl || "";
      if (targetUrl && node.dataset.avatarUrl === targetUrl) {
        node.dataset.avatarFailedUrl = targetUrl;
        img.remove();
        node.classList.remove("has-img");
      }
    });
    node.append(img);
  }
  img.dataset.targetUrl = safeUrl;
  img.alt = alt || (name ? `${name}的头像` : "头像");
  img.src = safeUrl;
  if (img.complete && img.naturalWidth > 0) {
    node.classList.add("has-img");
  } else {
    node.classList.remove("has-img");
  }
  return node;
}

// ============================================================================
// 2. Composer Pre-Send Attachment Strip + Paste / Drag-Drop / Picker Binding
// ============================================================================

export function createComposerAttachmentsBar({
  queue,
  onOpenLightbox = null,
  testIdPrefix = "composer",
} = {}) {
  const root = dom("div", {
    class: "lp-attach-strip",
    hidden: true,
    "data-testid": `${testIdPrefix}-attachments`,
    role: "region",
    "aria-label": "待发送图片列表",
  });
  const listEl = dom("div", { class: "lp-attach-list" });
  const statusEl = dom("div", { class: "lp-attach-summary", hidden: true, role: "status" });
  root.append(listEl, statusEl);

  let isDisabled = false;

  function render(items = [], { disabled = isDisabled } = {}) {
    isDisabled = Boolean(disabled);
    const list = Array.isArray(items) ? items : [];
    root.hidden = list.length === 0;
    listEl.replaceChildren();
    statusEl.replaceChildren();
    statusEl.hidden = true;

    if (!list.length) return;

    let failedCount = 0;
    let uploadingCount = 0;

    list.forEach((item, index) => {
      if (item.status === "error") failedCount++;
      if (item.status === "uploading") uploadingCount++;

      const thumbSrc = sanitizeMediaUrl(
        item.previewUrl || item.attachment?.thumbUrl || item.attachment?.url,
        { allowBlob: true }
      );
      const card = dom("div", {
        class: `lp-attach-card is-${item.status}`,
        "data-testid": `${testIdPrefix}-attach-item`,
        "data-status": item.status,
        "data-local-id": item.localId,
      });

      const thumbBtn = dom("button", {
        type: "button",
        class: "lp-attach-thumb-btn",
        title: item.name || "预览图片",
        "aria-label": `预览第 ${index + 1} 张图片：${item.name || "图片"}`,
        onClick: () => {
          const previewList = list
            .map((x, idx) => ({
              id: x.attachment?.id || x.localId,
              ord: idx,
              kind: "image",
              mime: x.attachment?.mime || x.mime || "image/png",
              width: x.attachment?.width || 0,
              height: x.attachment?.height || 0,
              size: x.attachment?.size || x.size || 0,
              name: x.attachment?.name || x.name || "图片",
              url: x.attachment?.url || x.previewUrl,
              thumbUrl: x.attachment?.thumbUrl || x.previewUrl,
            }))
            .filter((x) => sanitizeMediaUrl(x.url, { allowBlob: true }));
          if (!previewList.length) return;
          const targetIdx = Math.max(
            0,
            previewList.findIndex((p) => p.id === (item.attachment?.id || item.localId))
          );
          if (typeof onOpenLightbox === "function") {
            onOpenLightbox(previewList, targetIdx, thumbBtn);
          } else {
            openImageLightbox(previewList, targetIdx, { triggerEl: thumbBtn });
          }
        },
      });

      if (thumbSrc) {
        thumbBtn.append(
          dom("img", {
            class: "lp-attach-thumb-img",
            src: thumbSrc,
            alt: item.name || `图片 ${index + 1}`,
            draggable: "false",
          })
        );
      } else {
        thumbBtn.append(dom("span", { class: "lp-attach-placeholder" }, "图"));
      }

      const orderBadge = dom("span", { class: "lp-attach-order", "aria-hidden": "true" }, String(index + 1));

      const removeBtn = dom("button", {
        type: "button",
        class: "lp-attach-remove",
        title: "移除这张图片",
        "aria-label": `移除第 ${index + 1} 张图片`,
        "data-testid": `${testIdPrefix}-attach-remove`,
        disabled: isDisabled,
        onClick: (e) => {
          e.stopPropagation();
          queue?.removeItem(item.localId);
        },
      }, "×");

      card.append(thumbBtn, orderBadge, removeBtn);

      if (item.status === "uploading") {
        card.append(
          dom("div", { class: "lp-attach-overlay is-uploading", "aria-live": "polite" },
            dom("span", { class: "lp-spinner", "aria-hidden": "true" }),
            dom("span", null, "上传中")
          )
        );
      } else if (item.status === "error") {
        const retryBtn = dom("button", {
          type: "button",
          class: "lp-attach-retry-btn",
          "data-testid": `${testIdPrefix}-attach-retry`,
          disabled: isDisabled,
          onClick: (e) => {
            e.stopPropagation();
            queue?.retryItem(item.localId);
          },
        }, "重试");
        card.append(
          dom("div", { class: "lp-attach-overlay is-error", title: item.error || "上传失败" },
            dom("span", { class: "lp-attach-err-label" }, "失败"),
            retryBtn
          )
        );
      }

      listEl.append(card);
    });

    if (failedCount > 0) {
      statusEl.hidden = false;
      statusEl.className = "lp-attach-summary is-error";
      const firstErr = list.find((x) => x.status === "error")?.error || "";
      statusEl.append(
        dom(
          "span",
          { class: "lp-attach-summary-text" },
          firstErr || `有 ${failedCount} 张图片上传失败，可重试或移除后再发送。`
        ),
        dom(
          "button",
          {
            type: "button",
            class: "lp-btn lp-btn-xs lp-btn-soft",
            "data-testid": `${testIdPrefix}-attach-retry-all`,
            disabled: isDisabled,
            onClick: () => queue?.retryAllFailed(),
          },
          "重试失败项"
        )
      );
    } else if (uploadingCount > 0) {
      statusEl.hidden = false;
      statusEl.className = "lp-attach-summary is-uploading";
      statusEl.append(
        dom("span", { class: "lp-attach-summary-text" }, `正在上传 ${uploadingCount} 张图片…`)
      );
    }
  }

  return {
    el: root,
    sync: render,
    destroy() {
      root.remove();
    },
  };
}

export function bindComposerMediaInputs({
  formEl,
  textareaEl,
  dropZoneEl = formEl,
  queue,
  isDisabled = () => false,
  onError = null,
} = {}) {
  const fileInput = dom("input", {
    type: "file",
    accept: "image/png,image/jpeg,image/webp,image/gif,image/*",
    multiple: true,
    class: "lp-sr-file-input",
    tabIndex: -1,
    "aria-hidden": "true",
    "data-testid": "composer-image-input",
  });
  formEl?.append(fileInput);

  const onFileChange = () => {
    if (isDisabled()) {
      fileInput.value = "";
      return;
    }
    const files = fileInput.files ? Array.from(fileInput.files) : [];
    fileInput.value = "";
    if (files.length) {
      void queue?.addFiles(files);
    }
  };
  fileInput.addEventListener("change", onFileChange);

  const onPaste = (event) => {
    if (isDisabled()) return;
    const files = extractClipboardImages(event);
    if (!files.length) return;
    event.preventDefault();
    void queue?.addFiles(files);
  };
  const pasteTarget = textareaEl || formEl;
  pasteTarget?.addEventListener("paste", onPaste);

  let dragDepth = 0;
  const hasFilePayload = (event) => {
    const types = event?.dataTransfer?.types;
    if (!types) return false;
    return Array.from(types).includes("Files");
  };

  const onDragEnter = (event) => {
    if (isDisabled() || !hasFilePayload(event)) return;
    event.preventDefault();
    dragDepth++;
    dropZoneEl?.classList.add("lp-drag-over");
  };
  const onDragOver = (event) => {
    if (isDisabled() || !hasFilePayload(event)) return;
    event.preventDefault();
    if (event.dataTransfer) event.dataTransfer.dropEffect = "copy";
    dropZoneEl?.classList.add("lp-drag-over");
  };
  const onDragLeave = (event) => {
    if (!hasFilePayload(event)) return;
    dragDepth = Math.max(0, dragDepth - 1);
    if (dragDepth === 0) {
      dropZoneEl?.classList.remove("lp-drag-over");
    }
  };
  const onDrop = (event) => {
    dragDepth = 0;
    dropZoneEl?.classList.remove("lp-drag-over");
    if (isDisabled() || !hasFilePayload(event)) return;
    event.preventDefault();
    const files = extractDroppedFiles(event);
    if (!files.length) {
      onError?.("未检测到可上传的图片文件。");
      return;
    }
    void queue?.addFiles(files);
  };

  dropZoneEl?.addEventListener("dragenter", onDragEnter);
  dropZoneEl?.addEventListener("dragover", onDragOver);
  dropZoneEl?.addEventListener("dragleave", onDragLeave);
  dropZoneEl?.addEventListener("drop", onDrop);

  return {
    fileInput,
    openPicker() {
      if (isDisabled()) return;
      fileInput.value = "";
      fileInput.click();
    },
    destroy() {
      fileInput.removeEventListener("change", onFileChange);
      pasteTarget?.removeEventListener("paste", onPaste);
      dropZoneEl?.removeEventListener("dragenter", onDragEnter);
      dropZoneEl?.removeEventListener("dragover", onDragOver);
      dropZoneEl?.removeEventListener("dragleave", onDragLeave);
      dropZoneEl?.removeEventListener("drop", onDrop);
      dropZoneEl?.classList.remove("lp-drag-over");
      fileInput.remove();
    },
  };
}

// ============================================================================
// 3. Message Timeline Image Thumbnails Grid + Lightbox Viewer
// ============================================================================

export function renderMessageAttachments(
  attachments,
  { compact = false, onOpenLightbox = null, onImageLoad = null, testIdPrefix = "msg" } = {}
) {
  const list = normalizeAttachments(attachments);
  if (!list.length) return null;

  const grid = dom("div", {
    class: `lp-msg-attachments${compact ? " is-compact" : ""}`,
    "data-count": String(list.length),
    "data-testid": `${testIdPrefix}-attachments`,
  });

  list.forEach((att, idx) => {
    const btn = dom("button", {
      type: "button",
      class: "lp-msg-thumb-btn",
      "data-testid": `${testIdPrefix}-attachment-item`,
      "data-attachment-id": att.id,
      title: att.name ? `点击查看大图：${att.name}` : "点击查看大图",
      "aria-label": `查看图片 ${idx + 1}/${list.length}${att.name ? `：${att.name}` : ""}`,
    });

    // Reserve stable aspect-ratio to minimize scroll jitter while images decode
    if (!compact && list.length === 1 && att.width > 0 && att.height > 0) {
      const ratio = Math.max(0.65, Math.min(1.85, att.width / att.height));
      btn.style.aspectRatio = `${ratio.toFixed(3)}`;
    }

    let retryCount = 0;
    const baseSrc = att.thumbUrl || att.url;

    const img = dom("img", {
      class: "lp-msg-thumb-img",
      src: baseSrc,
      alt: att.name || `聊天图片 ${idx + 1}`,
      loading: "lazy",
      decoding: "async",
      draggable: "false",
    });

    const fallbackBox = dom(
      "span",
      { class: "lp-msg-thumb-fallback", hidden: true },
      dom("span", { class: "lp-msg-thumb-fallback-title" }, "图片加载失败"),
      dom("span", { class: "lp-msg-thumb-fallback-hint" }, "点击重试")
    );

    img.addEventListener("load", () => {
      btn.classList.remove("is-failed");
      btn.classList.add("is-loaded");
      fallbackBox.hidden = true;
      img.hidden = false;
      onImageLoad?.();
    });

    img.addEventListener("error", () => {
      btn.classList.add("is-failed");
      btn.classList.remove("is-loaded");
      img.hidden = true;
      fallbackBox.hidden = false;
    });

    btn.addEventListener("click", () => {
      if (btn.classList.contains("is-failed")) {
        retryCount++;
        btn.classList.remove("is-failed");
        fallbackBox.hidden = true;
        img.hidden = false;
        img.src = appendRetryParam(baseSrc, retryCount);
        return;
      }
      if (typeof onOpenLightbox === "function") {
        onOpenLightbox(list, idx, btn);
      } else {
        openImageLightbox(list, idx, { triggerEl: btn });
      }
    });

    btn.append(img, fallbackBox);
    grid.append(btn);
  });

  return grid;
}

let activeLightboxDialog = null;

export function openImageLightbox(
  attachments,
  startIndex = 0,
  { triggerEl = null, variant = detectUiVariant(), host = null } = {}
) {
  const list = normalizeAttachments(attachments);
  if (!list.length) return null;

  if (activeLightboxDialog?.isConnected) {
    try {
      activeLightboxDialog.close();
    } catch {
      // ignore
    }
    activeLightboxDialog.remove();
  }

  let index = Math.max(0, Math.min(list.length - 1, Number(startIndex) || 0));
  let zoomed = false;
  let retryAttempt = 0;

  const titleEl = dom("span", { class: "lp-lightbox-name" });
  const metaEl = dom("span", { class: "lp-lightbox-meta" });
  const counterEl = dom("span", { class: "lp-lightbox-counter" });
  const zoomBtn = dom("button", {
    type: "button",
    class: "lp-btn lp-btn-sm lp-btn-ghost-dark",
    onClick: () => {
      zoomed = !zoomed;
      stageEl.classList.toggle("is-zoomed", zoomed);
      zoomBtn.textContent = zoomed ? "适应屏幕" : "原图尺寸";
    },
  }, "原图尺寸");
  const openLink = dom("a", {
    class: "lp-btn lp-btn-sm lp-btn-ghost-dark",
    target: "_blank",
    rel: "noopener noreferrer",
  }, "新标签打开");
  const closeBtn = dom("button", {
    type: "button",
    class: "lp-btn lp-btn-sm lp-btn-ghost-dark",
    "aria-label": "关闭图片预览",
    "data-testid": "lightbox-close",
    onClick: () => dialog.close(),
  }, "关闭 ✕");

  const imgEl = dom("img", { class: "lp-lightbox-img", alt: "" });
  const errBox = dom(
    "div",
    { class: "lp-lightbox-error", hidden: true, role: "alert" },
    dom("p", null, "原图加载失败，可能因网络波动或权限受限。"),
    dom("button", {
      type: "button",
      class: "lp-btn lp-btn-sm lp-btn-primary",
      onClick: () => {
        retryAttempt++;
        loadCurrent(true);
      },
    }, "重新加载")
  );

  const stageEl = dom("div", { class: "lp-lightbox-stage" }, imgEl, errBox);

  const prevBtn = dom("button", {
    type: "button",
    class: "lp-lightbox-nav lp-lightbox-prev",
    "aria-label": "上一张",
    "data-testid": "lightbox-prev",
    onClick: () => step(-1),
  }, "‹");
  const nextBtn = dom("button", {
    type: "button",
    class: "lp-lightbox-nav lp-lightbox-next",
    "aria-label": "下一张",
    "data-testid": "lightbox-next",
    onClick: () => step(1),
  }, "›");

  const dialog = dom(
    "dialog",
    {
      class: "lp-dialog lp-lightbox",
      "data-variant": variant,
      "data-testid": "image-lightbox",
      "aria-label": "查看大图",
    },
    dom(
      "div",
      { class: "lp-lightbox-shell" },
      dom(
        "header",
        { class: "lp-lightbox-head" },
        dom("div", { class: "lp-lightbox-info" }, counterEl, titleEl, metaEl),
        dom("div", { class: "lp-lightbox-actions" }, zoomBtn, openLink, closeBtn)
      ),
      dom("div", { class: "lp-lightbox-body" }, prevBtn, stageEl, nextBtn)
    )
  );

  imgEl.addEventListener("load", () => {
    errBox.hidden = true;
    imgEl.hidden = false;
  });
  imgEl.addEventListener("error", () => {
    imgEl.hidden = true;
    errBox.hidden = false;
  });

  function loadCurrent(isRetry = false) {
    const att = list[index];
    zoomed = false;
    stageEl.classList.remove("is-zoomed");
    zoomBtn.textContent = "原图尺寸";
    errBox.hidden = true;
    imgEl.hidden = false;

    const fullUrl = att.url || att.thumbUrl;
    imgEl.alt = att.name || `图片 ${index + 1}`;
    imgEl.src = isRetry ? appendRetryParam(fullUrl, retryAttempt) : fullUrl;
    titleEl.textContent = att.name || `图片 ${index + 1}`;
    const dims = att.width && att.height ? `${att.width} × ${att.height}` : "";
    const sz = att.size ? formatFileSize(att.size) : "";
    metaEl.textContent = [dims, sz].filter(Boolean).join(" · ");
    counterEl.textContent = `${index + 1} / ${list.length}`;
    counterEl.hidden = list.length <= 1;
    prevBtn.hidden = list.length <= 1;
    nextBtn.hidden = list.length <= 1;
    prevBtn.disabled = index <= 0;
    nextBtn.disabled = index >= list.length - 1;
    if (fullUrl && !fullUrl.startsWith("blob:")) {
      openLink.href = fullUrl;
      openLink.hidden = false;
    } else {
      openLink.hidden = true;
    }
  }

  function step(delta) {
    const next = index + delta;
    if (next < 0 || next >= list.length) return;
    index = next;
    retryAttempt = 0;
    loadCurrent(false);
  }

  const onKeyDown = (event) => {
    if (!dialog.open) return;
    if (event.key === "ArrowLeft") {
      event.preventDefault();
      step(-1);
    } else if (event.key === "ArrowRight") {
      event.preventDefault();
      step(1);
    }
  };

  wireDialogDismiss(dialog, () => {
    window.removeEventListener("keydown", onKeyDown);
    if (activeLightboxDialog === dialog) activeLightboxDialog = null;
    dialog.remove();
    if (triggerEl?.isConnected) {
      triggerEl.focus({ preventScroll: true });
    }
  });

  window.addEventListener("keydown", onKeyDown);
  resolveDialogHost(host).append(dialog);
  activeLightboxDialog = dialog;
  loadCurrent(false);
  dialog.showModal();
  closeBtn.focus({ preventScroll: true });
  return dialog;
}

// ============================================================================
// 4. Universal Avatar Editor Dialog (Player / AI / NPC)
// ============================================================================

export function openAvatarDialog({
  title = "修改头像",
  subtitle = "",
  currentUrl = null,
  fallbackText = "",
  kind = "human",
  allowReset = true,
  onUpload,
  onReset = null,
  onSaved = null,
  onAuthInvalid = null,
  triggerEl = null,
  variant = detectUiVariant(),
  host = null,
} = {}) {
  let selectedFile = null;
  let previewObjectUrl = "";
  let busy = false;
  let activeUrl = sanitizeMediaUrl(currentUrl);

  const previewAvatar = createAvatarNode({
    url: activeUrl,
    fallbackText,
    kind,
    size: "xl",
    testId: "avatar-dialog-preview",
  });

  const fileInput = dom("input", {
    type: "file",
    accept: "image/png,image/jpeg,image/webp,image/gif,image/*",
    class: "lp-sr-file-input",
    "data-testid": "avatar-file-input",
  });

  const fileInfoEl = dom("div", { class: "lp-hint" }, "支持 PNG、JPG、WebP、GIF，大小不超过 2 MB，居中自动裁剪适配头像框。");
  const errorEl = dom("div", { class: "lp-alert lp-alert-error", role: "alert", hidden: true });
  const statusEl = dom("div", { class: "lp-hint", role: "status", hidden: true });

  const pickBtn = dom("button", {
    type: "button",
    class: "lp-btn lp-btn-soft",
    "data-testid": "avatar-pick-btn",
    onClick: () => {
      if (busy) return;
      fileInput.value = "";
      fileInput.click();
    },
  }, "选择图片");

  const saveBtn = dom("button", {
    type: "button",
    class: "lp-btn lp-btn-primary",
    "data-testid": "avatar-save-btn",
    disabled: true,
    onClick: () => void handleSave(),
  }, "保存头像");

  const resetBtn = allowReset && typeof onReset === "function"
    ? dom("button", {
        type: "button",
        class: "lp-btn lp-btn-danger-soft",
        "data-testid": "avatar-reset-btn",
        disabled: !activeUrl,
        onClick: () => void handleReset(),
      }, "恢复默认")
    : null;

  const closeBtn = dom("button", {
    type: "button",
    class: "lp-btn lp-btn-ghost",
    onClick: () => {
      if (!busy) dialog.close();
    },
  }, "取消");

  const dropArea = dom(
    "div",
    { class: "lp-dropzone lp-avatar-dropzone" },
    previewAvatar,
    dom("div", { class: "lp-dropzone-actions" }, pickBtn, dom("span", { class: "lp-hint" }, "或将图片拖拽到此处")),
    fileInfoEl
  );

  const dialog = dom(
    "dialog",
    {
      class: "lp-dialog lp-avatar-dialog",
      "data-variant": variant,
      "data-testid": "avatar-dialog",
      "aria-labelledby": "lp-avatar-dialog-title",
    },
    dom(
      "div",
      { class: "lp-dialog-card" },
      dom(
        "header",
        { class: "lp-dialog-head" },
        dom("div", null,
          dom("h3", { id: "lp-avatar-dialog-title", class: "lp-dialog-title" }, title),
          subtitle ? dom("p", { class: "lp-dialog-sub" }, subtitle) : null
        ),
        dom("button", {
          type: "button",
          class: "lp-dialog-x",
          "aria-label": "关闭",
          onClick: () => {
            if (!busy) dialog.close();
          },
        }, "×")
      ),
      dom("div", { class: "lp-dialog-body" }, fileInput, dropArea, errorEl, statusEl),
      dom(
        "footer",
        { class: "lp-dialog-foot" },
        resetBtn ? dom("div", { class: "lp-dialog-foot-left" }, resetBtn) : null,
        dom("div", { class: "lp-dialog-foot-right" }, closeBtn, saveBtn)
      )
    )
  );

  function setError(msg) {
    errorEl.textContent = msg || "";
    errorEl.hidden = !msg;
  }

  function setBusy(next, message = "") {
    busy = next;
    pickBtn.disabled = next;
    saveBtn.disabled = next || !selectedFile;
    if (resetBtn) resetBtn.disabled = next || !activeUrl;
    closeBtn.disabled = next;
    statusEl.textContent = message;
    statusEl.hidden = !message;
  }

  function revokePreview() {
    if (previewObjectUrl) {
      try {
        URL.revokeObjectURL(previewObjectUrl);
      } catch {
        // ignore
      }
      previewObjectUrl = "";
    }
  }

  async function selectFile(file) {
    if (!file || busy) return;
    setError("");
    const res = await validateImageFile(file, { kind: "avatar" });
    if (!dialog.isConnected || !dialog.open || busy) return;
    if (!res.ok) {
      selectedFile = null;
      saveBtn.disabled = true;
      setError(res.error);
      return;
    }
    revokePreview();
    selectedFile = file;
    try {
      previewObjectUrl = URL.createObjectURL(file);
    } catch {
      previewObjectUrl = "";
    }
    updateAvatarNode(previewAvatar, {
      url: previewObjectUrl || activeUrl,
      fallbackText,
      kind,
    });
    fileInfoEl.textContent = `已选：${res.name}（${formatFileSize(res.size)}）`;
    saveBtn.disabled = false;
  }

  async function handleSave() {
    if (!selectedFile || busy || typeof onUpload !== "function") return;
    setError("");
    setBusy(true, "正在上传头像…");
    try {
      const requestId = createMediaRequestId("avt");
      const result = await onUpload(selectedFile, { requestId });
      activeUrl = sanitizeMediaUrl(result?.avatar ?? result?.url ?? null);
      selectedFile = null;
      revokePreview();
      onSaved?.(result, { action: "upload" });
      if (dialog.open) dialog.close();
    } catch (err) {
      if (err?.status === 401 && !err?._authHandled && typeof onAuthInvalid === "function") {
        onAuthInvalid(err);
      }
      setError(err?.message || "上传头像失败，请重试。");
    } finally {
      if (dialog.isConnected) setBusy(false);
    }
  }

  async function handleReset() {
    if (busy || !activeUrl || typeof onReset !== "function") return;
    setError("");
    setBusy(true, "正在恢复默认头像…");
    try {
      const result = await onReset();
      activeUrl = null;
      selectedFile = null;
      revokePreview();
      updateAvatarNode(previewAvatar, { url: null, fallbackText, kind });
      onSaved?.(result, { action: "reset" });
      if (dialog.open) dialog.close();
    } catch (err) {
      if (err?.status === 401 && !err?._authHandled && typeof onAuthInvalid === "function") {
        onAuthInvalid(err);
      }
      setError(err?.message || "恢复默认头像失败，请重试。");
    } finally {
      if (dialog.isConnected) setBusy(false);
    }
  }

  fileInput.addEventListener("change", () => {
    const file = fileInput.files?.[0];
    fileInput.value = "";
    if (file) void selectFile(file);
  });

  dropArea.addEventListener("dragover", (e) => {
    if (busy) return;
    e.preventDefault();
    dropArea.classList.add("lp-drag-over");
  });
  dropArea.addEventListener("dragleave", () => {
    dropArea.classList.remove("lp-drag-over");
  });
  dropArea.addEventListener("drop", (e) => {
    dropArea.classList.remove("lp-drag-over");
    if (busy) return;
    e.preventDefault();
    const file = extractDroppedFiles(e)[0];
    if (file) void selectFile(file);
  });

  dialog.addEventListener("cancel", (e) => {
    if (busy) e.preventDefault();
  });

  wireDialogDismiss(dialog, () => {
    revokePreview();
    dialog.remove();
    if (triggerEl?.isConnected) {
      triggerEl.focus({ preventScroll: true });
    }
  }, () => !busy);

  resolveDialogHost(host).append(dialog);
  dialog.showModal();
  pickBtn.focus({ preventScroll: true });
  return dialog;
}

// ============================================================================
// 5. Host NPC Portrayal Control & In-Room NPC Avatar Manager Dialog
// ============================================================================

export function createPortrayalControl({
  onChange = null,
  onManageNpcs = null,
  testIdPrefix = "composer",
} = {}) {
  let currentValue = "";
  let currentNpcs = [];
  let currentMe = null;
  let actingForUnit = false;
  let lastOptionsSig = "";

  const avatarEl = createAvatarNode({
    size: "xs",
    kind: "human",
    testId: `${testIdPrefix}-portrayal-avatar`,
  });
  const selectEl = dom("select", {
    class: "lp-portrayal-select",
    "aria-label": "发言身份",
    "data-testid": `${testIdPrefix}-portrayal-select`,
  });
  const resetSelfBtn = dom("button", {
    type: "button",
    class: "lp-btn lp-btn-xs lp-btn-soft lp-portrayal-reset",
    "data-testid": `${testIdPrefix}-portrayal-reset`,
    hidden: true,
    onClick: () => {
      setValue("");
      onChange?.("", resolvePortrayalSelection("", currentNpcs));
    },
  }, "切回本人");
  const manageBtn = dom("button", {
    type: "button",
    class: "lp-btn lp-btn-xs lp-btn-ghost lp-portrayal-manage",
    "data-testid": `${testIdPrefix}-portrayal-manage`,
    hidden: true,
    title: "管理本团 NPC 身份与头像",
    onClick: () => onManageNpcs?.(manageBtn),
  }, "NPC 头像");
  const bannerEl = dom("div", {
    class: "lp-portrayal-banner",
    hidden: true,
    role: "status",
    "data-testid": `${testIdPrefix}-portrayal-banner`,
  });

  const barEl = dom(
    "div",
    { class: "lp-portrayal-bar" },
    dom("span", { class: "lp-portrayal-label" }, "发言身份"),
    avatarEl,
    selectEl,
    resetSelfBtn,
    manageBtn
  );

  const root = dom(
    "div",
    { class: "lp-portrayal", hidden: true, "data-testid": `${testIdPrefix}-portrayal` },
    barEl,
    bannerEl
  );

  selectEl.addEventListener("change", () => {
    currentValue = selectEl.value;
    refreshVisuals();
    onChange?.(currentValue, resolvePortrayalSelection(currentValue, currentNpcs));
  });

  function refreshVisuals() {
    const resolved = resolvePortrayalSelection(currentValue, currentNpcs);
    root.classList.toggle("is-npc-active", resolved.active);
    resetSelfBtn.hidden = actingForUnit || !resolved.active;

    if (resolved.active && resolved.npc) {
      updateAvatarNode(avatarEl, {
        url: resolved.npc.avatar,
        name: resolved.npc.name,
        fallbackText: resolved.npc.name,
        kind: "npc",
      });
      bannerEl.textContent = actingForUnit
        ? `正在代理「${resolved.npc.name}」。结束战斗代理后可切回本人。`
        : `正在以 NPC「${resolved.npc.name}」身份发言（仍使用你的席位与权限，不影响本人头像和历史消息）`;
      bannerEl.hidden = false;
    } else {
      const selfName = currentMe?.name || "主持人本人";
      updateAvatarNode(avatarEl, {
        url: currentMe?.avatar || null,
        name: selfName,
        fallbackText: selfName,
        kind: currentMe?.kind === "ai" ? "ai" : "human",
      });
      bannerEl.textContent = "";
      bannerEl.hidden = true;
    }
  }

  function setValue(nextVal) {
    if (actingForUnit) return;
    currentValue = typeof nextVal === "string" ? nextVal : "";
    if ([...selectEl.options].some((opt) => opt.value === currentValue)) {
      selectEl.value = currentValue;
    } else {
      currentValue = "";
      selectEl.value = "";
    }
    refreshVisuals();
  }

  function sync({
    view = null,
    me = null,
    npcIdentities = null,
    combatProxy = null,
    canManageNpcs = false,
    visible = true,
  } = {}) {
    currentMe = me || view?.me || null;
    const baseList = Array.isArray(npcIdentities) ? npcIdentities : normalizeNpcIdentities(view);

    let effectiveList = baseList;
    if (actingForUnit) currentValue = "";
    actingForUnit = Boolean(combatProxy?.name);
    selectEl.disabled = actingForUnit;
    if (combatProxy?.name) {
      const match = baseList.find((n) => {
        if (n.source === "module") return false;
        if (combatProxy.cardId) return n.cardId === combatProxy.cardId;
        return n.source === "npc" && isPersistedNpcId(n.id) &&
          !n.cardId && !n.requiresCards && n.name === combatProxy.name;
      });
      effectiveList = match
        ? [{ ...match, name: combatProxy.name }]
        : [
            {
              id: "",
              name: combatProxy.name,
              avatar: sanitizeMediaUrl(combatProxy.avatar),
              avatarId: null,
              source: "combat",
              cardId: combatProxy.cardId || null,
              moduleId: null,
              public: true,
            },
          ];
      currentValue = encodePortrayalValue(effectiveList[0]);
    }
    currentNpcs = effectiveList;

    const showBar = Boolean(visible && (effectiveList.length > 0 || canManageNpcs));
    root.hidden = !showBar;
    manageBtn.hidden = actingForUnit || !canManageNpcs || typeof onManageNpcs !== "function";

    if (!showBar) {
      currentValue = "";
      return;
    }

    const selfLabel = currentMe?.name ? `本人（${currentMe.name}）` : "主持人本人";
    const options = actingForUnit ? [] : [["", selfLabel]];
    for (const npc of effectiveList) {
      const val = encodePortrayalValue(npc);
      const suffix = npc.source === "card" ? " · 角色卡" : npc.source === "module" ? " · 模组" : "";
      options.push([val, `NPC · ${npc.name}${suffix}`]);
    }

    const sig = JSON.stringify(options);
    if (sig !== lastOptionsSig) {
      lastOptionsSig = sig;
      selectEl.replaceChildren(
        ...options.map(([value, label]) => dom("option", { value }, label))
      );
    }

    if ([...selectEl.options].some((o) => o.value === currentValue)) {
      selectEl.value = currentValue;
    } else {
      currentValue = "";
      selectEl.value = "";
    }

    refreshVisuals();
  }

  return {
    el: root,
    selectEl,
    sync,
    getValue: () => currentValue,
    setValue,
    // The server resolves the current proxy even when the player cannot manage NPCs.
    getPayload: () => actingForUnit ? {} : resolvePortrayalSelection(currentValue, currentNpcs).payload,
    getSelection: () => resolvePortrayalSelection(currentValue, currentNpcs),
    resetToSelf: () => setValue(""),
  };
}

export function openNpcManagerDialog({
  roomId,
  npcs = [],
  canManage = false,
  canManageCards = false,
  onSaveNpc = null,
  onDeleteNpc = null,
  onUploadAvatar = null,
  onResetAvatar = null,
  onSelectPortrayal = null,
  onChanged = null,
  onAuthInvalid = null,
  client = defaultMediaClient,
  triggerEl = null,
  variant = detectUiVariant(),
  host = null,
} = {}) {
  let list = Array.isArray(npcs) ? npcs.map((n) => ({ ...n })) : [];
  let busy = false;

  const errorEl = dom("div", { class: "lp-alert lp-alert-error", role: "alert", hidden: true });
  const listEl = dom("div", { class: "lp-npc-list", "data-testid": "npc-manager-list" });
  const newNameInput = dom("input", {
    type: "text",
    class: "lp-input",
    maxLength: 80,
    placeholder: "新建团内 NPC 名称（如：守墓人老陈）",
    "aria-label": "新建 NPC 名称",
    "data-testid": "npc-create-name",
  });
  const addBtn = dom("button", {
    type: "submit",
    class: "lp-btn lp-btn-primary lp-btn-sm",
    "data-testid": "npc-create-submit",
  }, "+ 添加 NPC");

  const createForm = dom(
    "form",
    { class: "lp-npc-create-form", hidden: !canManage || typeof onSaveNpc !== "function" },
    newNameInput,
    addBtn
  );

  const closeBtn = dom("button", {
    type: "button",
    class: "lp-btn lp-btn-soft",
    onClick: () => dialog.close(),
  }, "完成");

  const dialog = dom(
    "dialog",
    {
      class: "lp-dialog lp-npc-dialog",
      "data-variant": variant,
      "data-testid": "npc-manager-dialog",
      "aria-labelledby": "lp-npc-dialog-title",
    },
    dom(
      "div",
      { class: "lp-dialog-card" },
      dom(
        "header",
        { class: "lp-dialog-head" },
        dom("div", null,
          dom("h3", { id: "lp-npc-dialog-title", class: "lp-dialog-title" }, "本团 NPC 身份与头像"),
          dom("p", { class: "lp-dialog-sub" }, "为团内 NPC 设置独立头像；更改头像只影响之后的新发言，不会改动历史消息。")
        ),
        dom("button", {
          type: "button",
          class: "lp-dialog-x",
          "aria-label": "关闭",
          onClick: () => dialog.close(),
        }, "×")
      ),
      dom("div", { class: "lp-dialog-body" }, createForm, errorEl, listEl),
      dom("footer", { class: "lp-dialog-foot" }, dom("div", { class: "lp-dialog-foot-right" }, closeBtn))
    )
  );

  function setError(msg) {
    errorEl.textContent = msg || "";
    errorEl.hidden = !msg;
  }

  const isPersistedNpc = (item) => item?.source === "npc" && isPersistedNpcId(item?.id);

  function findListNpc(target, preferredId = "") {
    if (preferredId) {
      const byPreferred = list.find((item) => item.id === preferredId);
      if (byPreferred) return byPreferred;
    }
    if (target?.id) {
      const byId = list.find((item) => item.id === target.id);
      if (byId) return byId;
    }
    if (target?.cardId) {
      const byCard = list.find((item) => item.cardId && item.cardId === target.cardId);
      if (byCard) return byCard;
    }
    if (target?.moduleId) {
      const byMod = list.find((item) => item.moduleId && item.moduleId === target.moduleId);
      if (byMod) return byMod;
    }
    if (target?.name) {
      const byName = list.find((item) => item.name === target.name);
      if (byName) return byName;
    }
    return null;
  }

  async function ensureNpcId(npc) {
    const live = findListNpc(npc);
    if (isPersistedNpc(live)) {
      npc.id = live.id;
      npc.source = "npc";
      return live.id;
    }
    if (isPersistedNpc(npc)) return npc.id;
    if (typeof onSaveNpc !== "function") {
      throw new Error("当前无法为该 NPC 注册独立身份。");
    }
    const sourceObj = live || npc;
    const payload = { name: sourceObj.name };
    if (sourceObj.cardId) payload.cardId = sourceObj.cardId;
    if (sourceObj.moduleId) payload.moduleId = sourceObj.moduleId;
    const saved = await onSaveNpc(payload);
    const createdId = saved?.id || saved?.npc?.id || "";
    if (!isPersistedNpcId(createdId)) throw new Error("服务端未返回有效 NPC ID。");
    const target = findListNpc(npc, createdId);
    if (target) {
      target.id = createdId;
      target.source = "npc";
    }
    npc.id = createdId;
    npc.source = "npc";
    return createdId;
  }

  function openNpcAvatar(npc, btnEl) {
    let resolvedNpcId = isPersistedNpc(npc) ? npc.id : "";
    const resolvePersistedId = async () => {
      if (isPersistedNpcId(resolvedNpcId)) return resolvedNpcId;
      const id = await ensureNpcId(npc);
      resolvedNpcId = id;
      return id;
    };

    openAvatarDialog({
      title: `NPC 头像 · ${npc.name}`,
      subtitle: "更改后仅应用于后续以该 NPC 身份发送的消息，历史消息快照保持不变。",
      currentUrl: npc.avatar,
      fallbackText: npc.name,
      kind: "npc",
      host,
      variant,
      triggerEl: btnEl,
      onAuthInvalid,
      onUpload: async (file, { requestId }) => {
        if (typeof onUploadAvatar === "function") {
          return onUploadAvatar(npc, file, { requestId });
        }
        const npcId = await resolvePersistedId();
        return client.uploadNpcAvatar(roomId, npcId, file, { requestId });
      },
      onReset: async () => {
        if (typeof onResetAvatar === "function") {
          return onResetAvatar(npc);
        }
        const npcId = await resolvePersistedId();
        return client.deleteNpcAvatar(roomId, npcId);
      },
      onSaved: (res) => {
        const nextNpc = res?.npc;
        const nextId =
          nextNpc?.id && isPersistedNpcId(nextNpc.id)
            ? nextNpc.id
            : isPersistedNpcId(resolvedNpcId)
              ? resolvedNpcId
              : isPersistedNpc(npc)
                ? npc.id
                : "";
        const nextAvatar = sanitizeMediaUrl(res?.avatar ?? nextNpc?.avatar ?? null);
        const nextAvatarId = res?.avatarId ?? nextNpc?.avatarId ?? null;
        const target = findListNpc(npc, nextId) || npc;
        if (nextId) {
          target.id = nextId;
          target.source = "npc";
          npc.id = nextId;
          npc.source = "npc";
        }
        for (const item of list) {
          if (item === target || (target.cardId && item.cardId === target.cardId)) {
            item.avatar = nextAvatar;
            item.avatarId = nextAvatarId;
          }
        }
        npc.avatar = nextAvatar;
        npc.avatarId = nextAvatarId;
        renderList();
        onChanged?.(list);
      },
    });
  }

  function renderList() {
    listEl.replaceChildren();
    if (!list.length) {
      listEl.append(
        dom("div", { class: "lp-empty" }, "本团还没有 NPC 身份。可在上方添加一个 NPC，或在角色卡/模组中创建 NPC。")
      );
      return;
    }

    for (const npc of list) {
      const av = createAvatarNode({
        url: npc.avatar,
        name: npc.name,
        fallbackText: npc.name,
        kind: "npc",
        size: "md",
      });
      const sourceLabel =
        npc.source === "card"
          ? "来自 NPC 角色卡"
          : npc.source === "module"
            ? "来自模组 NPC"
            : "本团自定义 NPC";

      const actions = dom("div", { class: "lp-npc-row-actions" });

      if (typeof onSelectPortrayal === "function") {
        actions.append(
          dom("button", {
            type: "button",
            class: "lp-btn lp-btn-xs lp-btn-soft",
            "data-testid": "npc-use-portrayal",
            onClick: () => {
              onSelectPortrayal(npc);
              dialog.close();
            },
          }, "以此发言")
        );
      }

      if (canManage && (!npc.cardId || canManageCards)) {
        const editAvBtn = dom("button", {
          type: "button",
          class: "lp-btn lp-btn-xs lp-btn-soft",
          "data-testid": "npc-edit-avatar",
          onClick: () => openNpcAvatar(npc, editAvBtn),
        }, npc.avatar ? "更换头像" : "设置头像");
        actions.append(editAvBtn);

        if (isPersistedNpc(npc) && typeof onDeleteNpc === "function") {
          const delBtn = dom("button", {
            type: "button",
            class: "lp-btn lp-btn-xs lp-btn-danger-soft",
            "data-testid": "npc-delete-btn",
            onClick: async () => {
              if (busy) return;
              if (!window.confirm(`确定移除 NPC 身份「${npc.name}」吗？（不会影响已发送的历史消息）`)) return;
              busy = true;
              delBtn.disabled = true;
              setError("");
              try {
                await onDeleteNpc(npc);
                list = list.filter((x) => x !== npc && x.id !== npc.id);
                renderList();
                onChanged?.(list);
              } catch (err) {
                if (err?.status === 401 && !err?._authHandled && typeof onAuthInvalid === "function") {
                  onAuthInvalid(err);
                }
                setError(err?.message || "删除 NPC 失败。");
              } finally {
                busy = false;
                if (delBtn.isConnected) delBtn.disabled = false;
              }
            },
          }, "删除");
          actions.append(delBtn);
        }
      }

      listEl.append(
        dom(
          "div",
          { class: "lp-npc-row", "data-npc-id": npc.id || "", "data-npc-name": npc.name },
          av,
          dom(
            "div",
            { class: "lp-npc-meta" },
            dom("strong", { class: "lp-npc-name" }, npc.name),
            dom("span", { class: "lp-hint" }, sourceLabel)
          ),
          actions
        )
      );
    }
  }

  createForm.addEventListener("submit", async (e) => {
    e.preventDefault();
    if (busy || !canManage || typeof onSaveNpc !== "function") return;
    const name = newNameInput.value.trim();
    if (!name) {
      setError("请输入 NPC 名称。");
      newNameInput.focus();
      return;
    }
    busy = true;
    addBtn.disabled = true;
    setError("");
    try {
      const saved = await onSaveNpc({ name });
      const created = saved?.npc || {
        id: saved?.id || "",
        name,
        avatar: null,
        avatarId: null,
        source: "npc",
      };
      if (created.id) {
        list = [...list.filter((x) => x.id !== created.id), created];
      } else {
        list = [...list, created];
      }
      newNameInput.value = "";
      renderList();
      onChanged?.(list);
    } catch (err) {
      if (err?.status === 401 && !err?._authHandled && typeof onAuthInvalid === "function") {
        onAuthInvalid(err);
      }
      setError(err?.message || "创建 NPC 失败。");
    } finally {
      busy = false;
      addBtn.disabled = false;
    }
  });

  wireDialogDismiss(dialog, () => {
    dialog.remove();
    if (triggerEl?.isConnected) {
      triggerEl.focus({ preventScroll: true });
    }
  }, () => !busy);

  renderList();
  resolveDialogHost(host).append(dialog);
  dialog.showModal();
  if (canManage && !createForm.hidden) {
    newNameInput.focus({ preventScroll: true });
  } else {
    closeBtn.focus({ preventScroll: true });
  }

  return {
    dialog,
    updateNpcs(nextList) {
      if (!dialog.open) return;
      list = Array.isArray(nextList) ? nextList.map((n) => ({ ...n })) : [];
      renderList();
    },
  };
}

// ============================================================================
// 6. Per-Campaign Desktop Background Dialog & Stage Layer Controller
// ============================================================================

export function openBackdropDialog({
  roomName = "当前战役",
  desktopBackground = null,
  onUpload,
  onReset,
  onChanged = null,
  onAuthInvalid = null,
  triggerEl = null,
  variant = detectUiVariant(),
  host = null,
} = {}) {
  let state = normalizeDesktopBackground(desktopBackground);
  let busy = false;

  const errorEl = dom("div", { class: "lp-alert lp-alert-error", role: "alert", hidden: true });
  const statusEl = dom("div", { class: "lp-hint", role: "status", hidden: true });
  const bodyContent = dom("div", { class: "lp-backdrop-sections" });

  const personalFileInput = dom("input", {
    type: "file",
    accept: "image/png,image/jpeg,image/webp,image/gif,image/*",
    class: "lp-sr-file-input",
    "data-testid": "backdrop-personal-input",
  });
  const sharedFileInput = dom("input", {
    type: "file",
    accept: "image/png,image/jpeg,image/webp,image/gif,image/*",
    class: "lp-sr-file-input",
    "data-testid": "backdrop-shared-input",
  });

  const closeBtn = dom("button", {
    type: "button",
    class: "lp-btn lp-btn-soft",
    onClick: () => {
      if (!busy) dialog.close();
    },
  }, "完成");

  const dialog = dom(
    "dialog",
    {
      class: "lp-dialog lp-backdrop-dialog",
      "data-variant": variant,
      "data-testid": "backdrop-dialog",
      "aria-labelledby": "lp-backdrop-dialog-title",
    },
    dom(
      "div",
      { class: "lp-dialog-card" },
      dom(
        "header",
        { class: "lp-dialog-head" },
        dom("div", null,
          dom("h3", { id: "lp-backdrop-dialog-title", class: "lp-dialog-title" }, `桌面背景 · ${roomName}`),
          dom("p", { class: "lp-dialog-sub" }, "仅作用于本团聊天桌面背景，不同战役相互独立，绝不影响战术地图、棋子或迷雾。")
        ),
        dom("button", {
          type: "button",
          class: "lp-dialog-x",
          "aria-label": "关闭",
          onClick: () => {
            if (!busy) dialog.close();
          },
        }, "×")
      ),
      dom("div", { class: "lp-dialog-body" }, personalFileInput, sharedFileInput, errorEl, statusEl, bodyContent),
      dom("footer", { class: "lp-dialog-foot" }, dom("div", { class: "lp-dialog-foot-right" }, closeBtn))
    )
  );

  function setError(msg) {
    errorEl.textContent = msg || "";
    errorEl.hidden = !msg;
  }

  function setBusy(next, msg = "") {
    busy = next;
    statusEl.textContent = msg;
    statusEl.hidden = !msg;
    closeBtn.disabled = next;
    renderSections();
  }

  function makePreviewBox(url, emptyLabel) {
    const box = dom("div", { class: "lp-bg-preview-box" });
    if (url) {
      const img = dom("img", { class: "lp-bg-preview-img", src: url, alt: "桌面背景预览" });
      img.addEventListener("error", () => {
        img.remove();
        box.append(dom("span", { class: "lp-hint" }, "预览图加载失败，已自动回退纯色"));
      });
      box.append(img);
    } else {
      box.append(dom("span", { class: "lp-hint" }, emptyLabel));
    }
    return box;
  }

  async function handleUpload(file, scope) {
    if (!file || busy || typeof onUpload !== "function") return;
    setError("");
    const check = await validateImageFile(file, { kind: "background" });
    if (!dialog.isConnected || !dialog.open || busy) return;
    if (!check.ok) {
      setError(check.error);
      return;
    }
    setBusy(true, scope === "room" ? "正在上传全团共享背景…" : "正在上传我的本团背景…");
    try {
      const res = await onUpload(file, { scope, requestId: createMediaRequestId("bg") });
      state = normalizeDesktopBackground(res?.desktopBackground || res);
      onChanged?.(state);
    } catch (err) {
      if (err?.status === 401 && !err?._authHandled && typeof onAuthInvalid === "function") onAuthInvalid(err);
      setError(err?.message || "上传桌面背景失败，请重试。");
    } finally {
      if (dialog.isConnected) setBusy(false);
    }
  }

  async function handleReset(scope, mode = "inherit") {
    if (busy || typeof onReset !== "function") return;
    setError("");
    setBusy(true, "正在更新桌面背景设置…");
    try {
      const res = await onReset({ scope, mode });
      state = normalizeDesktopBackground(res?.desktopBackground || res);
      onChanged?.(state);
    } catch (err) {
      if (err?.status === 401 && !err?._authHandled && typeof onAuthInvalid === "function") onAuthInvalid(err);
      setError(err?.message || "恢复桌面背景失败，请重试。");
    } finally {
      if (dialog.isConnected) setBusy(false);
    }
  }

  function renderSections() {
    bodyContent.replaceChildren();

    const effectiveLabel =
      state.effective.source === "personal"
        ? "当前生效：我的本团背景（已覆盖全团默认）"
        : state.effective.source === "room"
          ? "当前生效：全团共享背景"
          : "当前生效：默认纯色桌面";

    bodyContent.append(
      dom("div", { class: "lp-bg-effective-banner", "data-testid": "backdrop-effective-status" }, effectiveLabel)
    );

    // Section 1: Personal per-room background
    const personalActions = dom("div", { class: "lp-bg-actions" });
    personalActions.append(
      dom("button", {
        type: "button",
        class: "lp-btn lp-btn-primary lp-btn-sm",
        "data-testid": "backdrop-personal-upload",
        disabled: busy,
        onClick: () => {
          personalFileInput.value = "";
          personalFileInput.click();
        },
      }, state.personal.url ? "更换我的背景" : "上传我的背景")
    );

    if (state.personal.mode === "custom") {
      personalActions.append(
        dom("button", {
          type: "button",
          class: "lp-btn lp-btn-soft lp-btn-sm",
          "data-testid": "backdrop-personal-reset",
          disabled: busy,
          onClick: () => void handleReset("personal", "inherit"),
        }, state.shared.url ? "恢复跟随全团共享" : "恢复默认纯色")
      );
    }
    if (state.shared.url && state.personal.mode !== "none") {
      personalActions.append(
        dom("button", {
          type: "button",
          class: "lp-btn lp-btn-ghost lp-btn-sm",
          "data-testid": "backdrop-personal-solid",
          disabled: busy,
          onClick: () => void handleReset("personal", "none"),
        }, "改用纯色（屏蔽全团背景）")
      );
    }
    if (state.shared.url && state.personal.mode === "none") {
      personalActions.append(
        dom("button", {
          type: "button",
          class: "lp-btn lp-btn-soft lp-btn-sm",
          "data-testid": "backdrop-personal-inherit",
          disabled: busy,
          onClick: () => void handleReset("personal", "inherit"),
        }, "恢复跟随全团共享")
      );
    }

    const personalSection = dom(
      "section",
      { class: "lp-bg-card" },
      dom("div", { class: "lp-bg-card-head" },
        dom("h4", null, "我的本团背景"),
        dom("span", { class: "lp-badge" }, "仅自己可见 · 优先级最高")
      ),
      makePreviewBox(
        state.personal.mode === "custom" ? state.personal.url : null,
        state.personal.mode === "none"
          ? "已设置为强制纯色桌面（屏蔽全团共享背景）"
          : state.shared.url
            ? "未设个人覆盖，当前跟随全团共享背景"
            : "尚未设置个人背景（使用默认纯色）"
      ),
      dom("p", { class: "lp-hint" }, "支持 PNG、JPG、WebP、GIF，最大 6 MB。仅对你在当前战役可见。"),
      personalActions
    );

    // Section 2: Shared campaign background
    const sharedActions = dom("div", { class: "lp-bg-actions" });
    if (state.canManageShared) {
      sharedActions.append(
        dom("button", {
          type: "button",
          class: "lp-btn lp-btn-soft lp-btn-sm",
          "data-testid": "backdrop-shared-upload",
          disabled: busy,
          onClick: () => {
            sharedFileInput.value = "";
            sharedFileInput.click();
          },
        }, state.shared.url ? "更换全团共享背景" : "上传全团共享背景")
      );
      if (state.shared.url) {
        sharedActions.append(
          dom("button", {
            type: "button",
            class: "lp-btn lp-btn-danger-soft lp-btn-sm",
            "data-testid": "backdrop-shared-reset",
            disabled: busy,
            onClick: () => void handleReset("room", "inherit"),
          }, "清除全团共享背景")
        );
      }
    }

    const sharedSection = dom(
      "section",
      { class: "lp-bg-card" },
      dom("div", { class: "lp-bg-card-head" },
        dom("h4", null, "全团共享背景"),
        dom("span", { class: "lp-badge" }, state.canManageShared ? "主持可管理" : "全团默认")
      ),
      makePreviewBox(state.shared.url, "本团尚未设置全团共享背景"),
      dom(
        "p",
        { class: "lp-hint" },
        state.canManageShared
          ? "设置后对全团未自定义个人背景的成员生效；玩家可随时用个人背景覆盖或切回纯色。"
          : "由本团主持人设置；你可在上方上传个人背景覆盖，或切回纯色。"
      ),
      state.canManageShared ? sharedActions : null
    );

    bodyContent.append(personalSection, sharedSection);
  }

  personalFileInput.addEventListener("change", () => {
    const file = personalFileInput.files?.[0];
    personalFileInput.value = "";
    if (file) void handleUpload(file, "personal");
  });
  sharedFileInput.addEventListener("change", () => {
    const file = sharedFileInput.files?.[0];
    sharedFileInput.value = "";
    if (file) void handleUpload(file, "room");
  });

  dialog.addEventListener("cancel", (e) => {
    if (busy) e.preventDefault();
  });

  wireDialogDismiss(dialog, () => {
    dialog.remove();
    if (triggerEl?.isConnected) {
      triggerEl.focus({ preventScroll: true });
    }
  }, () => !busy);

  renderSections();
  resolveDialogHost(host).append(dialog);
  dialog.showModal();
  closeBtn.focus({ preventScroll: true });
  return dialog;
}

export function createBackdropController(hostEl, { onLoadError = null } = {}) {
  if (!hostEl) {
    return { apply() {}, clear() {}, destroy() {} };
  }

  hostEl.classList.add("lp-backdrop-host");
  hostEl.dataset.hasBackdrop = "0";

  const scrimEl = dom("div", { class: "lp-backdrop-scrim" });
  const layerEl = dom("div", { class: "lp-backdrop-layer", "aria-hidden": "true", hidden: true }, scrimEl);
  hostEl.prepend(layerEl);

  let activeImg = null;
  let currentUrl = "";
  let loadingUrl = "";
  let failedUrl = "";
  let currentToken = 0;
  let destroyed = false;

  function dropActiveImg() {
    if (activeImg) {
      activeImg.removeAttribute("src");
      activeImg.remove();
      activeImg = null;
    }
  }

  function clear() {
    currentToken++;
    currentUrl = "";
    loadingUrl = "";
    failedUrl = "";
    layerEl.hidden = true;
    hostEl.dataset.hasBackdrop = "0";
    dropActiveImg();
  }

  function apply(desktopBackground) {
    if (destroyed) return;
    const normalized = normalizeDesktopBackground(desktopBackground);
    const nextUrl = normalized.effective.url || "";
    if (!nextUrl) {
      clear();
      return;
    }
    if (nextUrl === currentUrl && (loadingUrl === nextUrl || hostEl.dataset.hasBackdrop === "1")) {
      return;
    }
    if (nextUrl === failedUrl) {
      return;
    }

    const token = ++currentToken;
    currentUrl = nextUrl;
    loadingUrl = nextUrl;
    layerEl.hidden = true;
    hostEl.dataset.hasBackdrop = "0";
    dropActiveImg();

    const imgEl = dom("img", {
      class: "lp-backdrop-img",
      alt: "",
      decoding: "async",
      draggable: "false",
    });
    activeImg = imgEl;
    layerEl.insertBefore(imgEl, scrimEl);

    imgEl.addEventListener("load", () => {
      if (destroyed || token !== currentToken || currentUrl !== nextUrl) return;
      loadingUrl = "";
      failedUrl = "";
      layerEl.hidden = false;
      hostEl.dataset.hasBackdrop = "1";
    });

    imgEl.addEventListener("error", () => {
      if (destroyed || token !== currentToken || currentUrl !== nextUrl) return;
      loadingUrl = "";
      layerEl.hidden = true;
      hostEl.dataset.hasBackdrop = "0";
      dropActiveImg();
      if (failedUrl !== nextUrl) {
        failedUrl = nextUrl;
        onLoadError?.("桌面背景图片加载失败，已自动回退为默认纯色背景。", nextUrl);
      }
    });

    imgEl.src = nextUrl;
    if (imgEl.complete && imgEl.naturalWidth > 0) {
      loadingUrl = "";
      failedUrl = "";
      layerEl.hidden = false;
      hostEl.dataset.hasBackdrop = "1";
    }
  }

  function destroy() {
    destroyed = true;
    clear();
    layerEl.remove();
    hostEl.classList.remove("lp-backdrop-host");
    delete hostEl.dataset.hasBackdrop;
  }

  return { apply, clear, destroy };
}
