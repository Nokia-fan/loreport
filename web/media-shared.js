/**
 * Loreport Shared Media Layer — Pure Logic, Validation, Binary Upload Client & Attachment Queue
 *
 * Designed as a framework-free ES module shared across Classic (/), Studio V2 (/v2/),
 * Desk V3 (/v3/), and My AI (/agents.js). Also importable in Node.js for unit tests.
 */

export const MEDIA_LIMITS = Object.freeze({
  allowedMimes: Object.freeze(["image/png", "image/jpeg", "image/webp", "image/gif"]),
  allowedExtensions: Object.freeze([".png", ".jpg", ".jpeg", ".webp", ".gif"]),
  chatMaxBytes: 5 * 1024 * 1024,
  chatMaxCount: 6,
  avatarMaxBytes: 2 * 1024 * 1024,
  backgroundMaxBytes: 6 * 1024 * 1024,
  maxFilenameLength: 120,
});

const EXTENSION_MIME_MAP = Object.freeze({
  ".png": "image/png",
  ".jpg": "image/jpeg",
  ".jpeg": "image/jpeg",
  ".webp": "image/webp",
  ".gif": "image/gif",
});

const UNSAFE_EXTENSIONS = new Set([".svg", ".svgz", ".html", ".htm", ".xhtml", ".xml", ".js", ".mjs"]);

export class MediaApiError extends Error {
  constructor(message, status = 0, payload = null, code = "") {
    super(message || (status ? `请求失败 (${status})` : "网络连接异常，请稍后重试"));
    this.name = "MediaApiError";
    this.status = status;
    this.payload = payload;
    this.code = code || (typeof payload?.code === "string" ? payload.code : "");
  }
}

export function createMediaRequestId(prefix = "med") {
  const cleanPrefix = String(prefix || "med").replace(/[^a-zA-Z0-9_-]/g, "").slice(0, 12) || "med";
  try {
    if (typeof crypto !== "undefined" && typeof crypto.randomUUID === "function") {
      return `${cleanPrefix}-${crypto.randomUUID().replace(/-/g, "").slice(0, 16)}`;
    }
  } catch {
    // fallback below
  }
  const rand = Math.random().toString(36).slice(2, 10);
  return `${cleanPrefix}-${Date.now().toString(36)}-${rand}`;
}

export function formatFileSize(bytes) {
  const n = Number(bytes);
  if (!Number.isFinite(n) || n < 0) return "";
  if (n < 1024) return `${Math.round(n)} B`;
  if (n < 1024 * 1024) return `${(n / 1024).toFixed(n < 10 * 1024 ? 1 : 0)} KB`;
  return `${(n / (1024 * 1024)).toFixed(n < 10 * 1024 * 1024 ? 1 : 0)} MB`;
}

export function sanitizeFilename(name, fallback = "image.png") {
  const raw = typeof name === "string" ? name : "";
  const base = raw.split(/[\\/]/).pop() || "";
  const cleaned = base
    .replace(/[\u0000-\u001f\u007f<>:"|?*]/g, "_")
    .replace(/\s+/g, " ")
    .trim()
    .slice(0, MEDIA_LIMITS.maxFilenameLength);
  return cleaned || fallback;
}

export function getFileExtension(name) {
  const clean = sanitizeFilename(name, "").toLowerCase();
  const idx = clean.lastIndexOf(".");
  return idx > 0 ? clean.slice(idx) : "";
}

export function getLimitForKind(kind = "chat") {
  if (kind === "avatar") return MEDIA_LIMITS.avatarMaxBytes;
  if (kind === "background") return MEDIA_LIMITS.backgroundMaxBytes;
  return MEDIA_LIMITS.chatMaxBytes;
}

/**
 * Inspect leading magic bytes of a file buffer.
 * Returns canonical bitmap MIME ("image/png" | "image/jpeg" | "image/webp" | "image/gif"),
 * "unsafe" for SVG/HTML/XML text payloads, or null when unrecognized.
 */
export function sniffImageMime(input) {
  let bytes;
  if (input instanceof Uint8Array) {
    bytes = input;
  } else if (input instanceof ArrayBuffer) {
    bytes = new Uint8Array(input);
  } else if (ArrayBuffer.isView(input)) {
    bytes = new Uint8Array(input.buffer, input.byteOffset, input.byteLength);
  } else {
    return null;
  }
  if (!bytes || bytes.length < 3) return null;

  // PNG: 89 50 4E 47 0D 0A 1A 0A
  if (
    bytes.length >= 8 &&
    bytes[0] === 0x89 &&
    bytes[1] === 0x50 &&
    bytes[2] === 0x4e &&
    bytes[3] === 0x47 &&
    bytes[4] === 0x0d &&
    bytes[5] === 0x0a &&
    bytes[6] === 0x1a &&
    bytes[7] === 0x0a
  ) {
    return "image/png";
  }

  // JPEG: FF D8 FF
  if (bytes[0] === 0xff && bytes[1] === 0xd8 && bytes[2] === 0xff) {
    return "image/jpeg";
  }

  // GIF: GIF87a / GIF89a
  if (
    bytes.length >= 6 &&
    bytes[0] === 0x47 &&
    bytes[1] === 0x49 &&
    bytes[2] === 0x46 &&
    bytes[3] === 0x38 &&
    (bytes[4] === 0x37 || bytes[4] === 0x39) &&
    bytes[5] === 0x61
  ) {
    return "image/gif";
  }

  // WebP: RIFF....WEBP
  if (
    bytes.length >= 12 &&
    bytes[0] === 0x52 &&
    bytes[1] === 0x49 &&
    bytes[2] === 0x46 &&
    bytes[3] === 0x46 &&
    bytes[8] === 0x57 &&
    bytes[9] === 0x45 &&
    bytes[10] === 0x42 &&
    bytes[11] === 0x50
  ) {
    return "image/webp";
  }

  // Detect SVG / HTML / XML payloads even if renamed to .png
  let head = "";
  const len = Math.min(bytes.length, 64);
  for (let i = 0; i < len; i++) {
    head += String.fromCharCode(bytes[i]);
  }
  const trimmed = head.replace(/^\uFEFF/, "").trimStart().toLowerCase();
  if (
    trimmed.startsWith("<svg") ||
    trimmed.startsWith("<?xml") ||
    trimmed.startsWith("<!doctype") ||
    trimmed.startsWith("<html") ||
    trimmed.startsWith("<script")
  ) {
    return "unsafe";
  }

  return null;
}

export function validateImageFileSync(file, { kind = "chat", maxBytes } = {}) {
  const limit = Number.isFinite(maxBytes) && maxBytes > 0 ? maxBytes : getLimitForKind(kind);
  if (!file || typeof file !== "object") {
    return { ok: false, code: "missing_file", error: "未选择有效的图片文件。" };
  }
  const size = Number(file.size ?? 0);
  const name = sanitizeFilename(file.name, "image.png");
  const ext = getFileExtension(name);
  const rawType = typeof file.type === "string" ? file.type.trim().toLowerCase() : "";

  if (!Number.isFinite(size) || size <= 0) {
    return { ok: false, code: "empty_file", error: `文件「${name}」为空，无法上传。` };
  }
  if (size > limit) {
    return {
      ok: false,
      code: "file_too_large",
      error: `图片「${name}」超过 ${formatFileSize(limit)} 上限（当前 ${formatFileSize(size)}）。`,
    };
  }
  if (
    rawType === "image/svg+xml" ||
    rawType === "text/html" ||
    rawType === "application/xhtml+xml" ||
    UNSAFE_EXTENSIONS.has(ext)
  ) {
    return {
      ok: false,
      code: "unsafe_format",
      error: `不支持 SVG 或网页文件（${name}），请上传 PNG、JPG、WebP 或 GIF 位图图片。`,
    };
  }
  if (rawType && !MEDIA_LIMITS.allowedMimes.includes(rawType)) {
    return {
      ok: false,
      code: "unsupported_format",
      error: `不支持的文件格式（${rawType}），仅支持 PNG、JPG、WebP、GIF 图片。`,
    };
  }
  if (!rawType && ext && !EXTENSION_MIME_MAP[ext]) {
    return {
      ok: false,
      code: "unsupported_format",
      error: `不支持的文件扩展名（${ext}），仅支持 PNG、JPG、WebP、GIF 图片。`,
    };
  }

  const guessedMime = rawType || EXTENSION_MIME_MAP[ext] || "";
  return { ok: true, mime: guessedMime, size, name };
}

export async function validateImageFile(file, { kind = "chat", maxBytes } = {}) {
  const syncResult = validateImageFileSync(file, { kind, maxBytes });
  if (!syncResult.ok) return syncResult;

  // Sniff magic bytes when File/Blob slice + arrayBuffer is available
  let headerBytes = null;
  try {
    if (typeof file.slice === "function") {
      const slice = file.slice(0, 64);
      if (typeof slice.arrayBuffer === "function") {
        headerBytes = new Uint8Array(await slice.arrayBuffer());
      }
    } else if (typeof file.arrayBuffer === "function") {
      const full = new Uint8Array(await file.arrayBuffer());
      headerBytes = full.subarray(0, 64);
    }
  } catch {
    headerBytes = null;
  }

  if (headerBytes && headerBytes.length >= 3) {
    const sniffed = sniffImageMime(headerBytes);
    if (sniffed === "unsafe") {
      return {
        ok: false,
        code: "unsafe_format",
        error: `检测到「${syncResult.name}」并非安全位图（疑似 SVG/HTML/XML），仅支持 PNG、JPG、WebP、GIF 图片。`,
      };
    }
    if (!sniffed) {
      return {
        ok: false,
        code: "invalid_image",
        error: `无法识别「${syncResult.name}」的图片内容，请确认文件未损坏且为 PNG、JPG、WebP 或 GIF。`,
      };
    }
    return { ok: true, mime: sniffed, size: syncResult.size, name: syncResult.name };
  }

  return {
    ok: true,
    mime: syncResult.mime || "application/octet-stream",
    size: syncResult.size,
    name: syncResult.name,
  };
}

/**
 * Only allow same-origin relative /api/ media URLs (or local blob: URLs when allowBlob=true).
 */
export function sanitizeMediaUrl(url, { allowBlob = false } = {}) {
  if (typeof url !== "string") return null;
  const trimmed = url.trim();
  if (!trimmed || /[\u0000-\u001f\u007f\s]/.test(trimmed)) return null;
  if (trimmed.startsWith("/api/") && !trimmed.startsWith("//")) {
    return trimmed;
  }
  if (allowBlob && /^blob:[^\s]+$/i.test(trimmed)) {
    return trimmed;
  }
  return null;
}

export function normalizeAttachment(raw, index = 0) {
  if (!raw || typeof raw !== "object") return null;
  const id = typeof raw.id === "string" && raw.id.trim() ? raw.id.trim() : "";
  const url = sanitizeMediaUrl(raw.url, { allowBlob: true });
  const thumbUrl = sanitizeMediaUrl(raw.thumbUrl, { allowBlob: true }) || url;
  if (!id && !url) return null;
  const width = Number(raw.width);
  const height = Number(raw.height);
  const size = Number(raw.size);
  const ord = Number(raw.ord);
  return {
    id,
    ord: Number.isInteger(ord) && ord >= 0 ? ord : index,
    kind: raw.kind || "image",
    mime: typeof raw.mime === "string" ? raw.mime : "image/png",
    width: Number.isFinite(width) && width > 0 ? Math.round(width) : 0,
    height: Number.isFinite(height) && height > 0 ? Math.round(height) : 0,
    size: Number.isFinite(size) && size >= 0 ? Math.round(size) : 0,
    sha256: typeof raw.sha256 === "string" ? raw.sha256 : "",
    name: sanitizeFilename(raw.name || raw.filename || "", "image"),
    url: url || thumbUrl,
    thumbUrl: thumbUrl || url,
  };
}

export function normalizeAttachments(list) {
  if (!Array.isArray(list) || !list.length) return [];
  const items = [];
  let allHaveOrd = true;
  for (let i = 0; i < list.length; i++) {
    const raw = list[i];
    if (!Number.isInteger(raw?.ord)) allHaveOrd = false;
    const norm = normalizeAttachment(raw, i);
    if (norm) items.push(norm);
  }
  if (allHaveOrd && items.length > 1) {
    items.sort((a, b) => a.ord - b.ord);
  }
  return items;
}

export function normalizeNpcIdentity(raw) {
  if (!raw || typeof raw !== "object") return null;
  const name = typeof raw.name === "string" ? raw.name.trim() : "";
  const id = typeof raw.id === "string" && raw.id.trim() ? raw.id.trim() : "";
  if (!name && !id) return null;
  return {
    id,
    name: name || id,
    avatar: sanitizeMediaUrl(raw.avatar),
    avatarId: typeof raw.avatarId === "string" && raw.avatarId.trim() ? raw.avatarId.trim() : null,
    source: typeof raw.source === "string" ? raw.source : "npc",
    cardId: typeof raw.cardId === "string" && raw.cardId.trim() ? raw.cardId.trim() : null,
    requiresCards: raw.requiresCards === true,
    moduleId: typeof raw.moduleId === "string" && raw.moduleId.trim() ? raw.moduleId.trim() : null,
    public: raw.public !== false,
  };
}

/**
 * Normalize NPC portrayal choices from room view.
 * Prefers structured `view.npcIdentities`; falls back cleanly to `view.npcAliases`.
 */
export function normalizeNpcIdentities(view) {
  const result = [];
  const seenIds = new Set();
  const seenNames = new Set();

  if (Array.isArray(view?.npcIdentities)) {
    for (const raw of view.npcIdentities) {
      const item = normalizeNpcIdentity(raw);
      if (!item) continue;
      const dedupeKey = item.id ? `id:${item.id}` : `name:${item.name}`;
      if (seenIds.has(dedupeKey)) continue;
      seenIds.add(dedupeKey);
      seenNames.add(item.name);
      result.push(item);
    }
  }

  if (Array.isArray(view?.npcAliases)) {
    for (const alias of view.npcAliases) {
      const name = typeof alias === "string" ? alias.trim() : "";
      if (!name || seenNames.has(name)) continue;
      seenNames.add(name);
      result.push({
        id: "",
        name,
        avatar: null,
        avatarId: null,
        source: "alias",
        cardId: null,
        moduleId: null,
        public: true,
      });
    }
  }

  return result;
}

// A same-named character card or a different module must never become the edit target.
export function moduleNpc(npcs, module) {
  const candidates = npcs.filter((n) => n.source === "npc" && isPersistedNpcId(n.id));
  return candidates.find((n) => n.moduleId === module.id)
    || candidates.find((n) => !n.moduleId && !n.cardId && !n.requiresCards && n.name === module.name)
    || null;
}

export function isPersistedNpcId(id) {
  return /^[0-9a-f]{24}$/.test(String(id || ""));
}

/**
 * Resolve portrayal selector value into chat.send payload fields `{ asNpc?, as? }`.
 * Value encoding:
 *   ""             -> host self (empty object)
 *   "npc:<id>"     -> { asNpc: "<id>", as?: "<name>" } (structured NPC identity)
 *   "alias:<name>" -> { as: "<name>" } (legacy alias / combat proxy)
 */
export function encodePortrayalValue(identity) {
  if (!identity) return "";
  if (typeof identity === "string") {
    const trimmed = identity.trim();
    return trimmed ? `alias:${trimmed}` : "";
  }
  if (identity.id) return `npc:${identity.id}`;
  if (identity.name) return `alias:${identity.name}`;
  return "";
}

export function resolvePortrayalSelection(value, npcIdentities = []) {
  if (typeof value !== "string" || !value.trim()) {
    return { active: false, value: "", npc: null, payload: {} };
  }
  if (value.startsWith("npc:")) {
    const id = value.slice(4);
    const matched = npcIdentities.find((n) => n.id === id) || null;
    if (matched) {
      return {
        active: true,
        value,
        npc: matched,
        payload: { asNpc: matched.id },
      };
    }
    return { active: false, value: "", npc: null, payload: {} };
  }
  if (value.startsWith("alias:")) {
    const name = value.slice(6);
    const matched = npcIdentities.find((n) => n.name === name) || null;
    if (matched && matched.id) {
      return {
        active: true,
        value: `npc:${matched.id}`,
        npc: matched,
        payload: { asNpc: matched.id },
      };
    }
    return {
      active: Boolean(name),
      value: name ? `alias:${name}` : "",
      npc: matched || (name ? { id: "", name, avatar: null, avatarId: null, source: "alias" } : null),
      payload: name ? { as: name } : {},
    };
  }
  // Bare name compatibility
  const matched = npcIdentities.find((n) => n.id === value || n.name === value) || null;
  if (matched) {
    return {
      active: true,
      value: encodePortrayalValue(matched),
      npc: matched,
      payload: matched.id ? { asNpc: matched.id } : { as: matched.name },
    };
  }
  return {
    active: true,
    value: `alias:${value}`,
    npc: { id: "", name: value, avatar: null, avatarId: null, source: "alias" },
    payload: { as: value },
  };
}

export function normalizeDesktopBackground(raw) {
  const effectiveSource =
    raw?.effective?.source === "personal" || raw?.effective?.source === "room"
      ? raw.effective.source
      : "default";
  const effectiveUrl = sanitizeMediaUrl(raw?.effective?.url);
  const personalMode =
    raw?.personal?.mode === "custom" || raw?.personal?.mode === "none"
      ? raw.personal.mode
      : "inherit";
  const personalUrl = sanitizeMediaUrl(raw?.personal?.url);
  const sharedUrl = sanitizeMediaUrl(raw?.shared?.url);
  return {
    effective: {
      url: effectiveUrl,
      source: effectiveUrl ? effectiveSource : "default",
      assetId: typeof raw?.effective?.assetId === "string" ? raw.effective.assetId : null,
    },
    personal: {
      mode: personalMode,
      url: personalUrl,
      assetId: typeof raw?.personal?.assetId === "string" ? raw.personal.assetId : null,
    },
    shared: {
      url: sharedUrl,
      assetId: typeof raw?.shared?.assetId === "string" ? raw.shared.assetId : null,
    },
    canManageShared: Boolean(raw?.canManageShared),
  };
}

/**
 * Deterministic digest string for incremental timeline renderers (Classic room.js & V2/V3 timeline.js).
 */
export function buildAttachmentSignature(attachments) {
  const list = normalizeAttachments(attachments);
  if (!list.length) return "";
  return list
    .map((a) => `${a.id}:${a.ord}:${a.thumbUrl || ""}:${a.url || ""}:${a.width}x${a.height}`)
    .join("|");
}

export function buildEventMediaSignature(ev) {
  if (!ev || typeof ev !== "object") return "";
  const avatar = sanitizeMediaUrl(ev.avatar) || "";
  const asNpc = typeof ev.asNpc === "string" ? ev.asNpc : "";
  const attSig = buildAttachmentSignature(ev.attachments);
  return `${avatar}#${asNpc}#${attSig}`;
}

/**
 * Deterministic chat.send signature for idempotent retry clientId binding.
 */
export function buildChatIdempotencyKey({
  channel = "ic",
  text = "",
  attachments = [],
  as = "",
  asNpc = "",
  mentions = [],
} = {}) {
  return JSON.stringify([
    String(channel || "ic"),
    String(text || ""),
    Array.isArray(attachments) ? attachments.map((x) => (typeof x === "string" ? x : x?.id || "")) : [],
    String(as || ""),
    String(asNpc || ""),
    Array.isArray(mentions) ? mentions.map(String) : [],
  ]);
}

/**
 * Extract image File objects from a ClipboardEvent without disturbing plain-text paste.
 */
export function extractClipboardImages(clipboardEvent) {
  const data = clipboardEvent?.clipboardData;
  if (!data) return [];
  const files = [];
  if (data.items && data.items.length) {
    for (const item of data.items) {
      if (item.kind === "file") {
        const type = (item.type || "").toLowerCase();
        const file = typeof item.getAsFile === "function" ? item.getAsFile() : null;
        if (file && (type.startsWith("image/") || /\.(png|jpe?g|webp|gif|svg)$/i.test(file.name || ""))) {
          files.push(file);
        }
      }
    }
  }
  if (!files.length && data.files && data.files.length) {
    for (const file of data.files) {
      const type = (file.type || "").toLowerCase();
      if (type.startsWith("image/") || /\.(png|jpe?g|webp|gif|svg)$/i.test(file.name || "")) {
        files.push(file);
      }
    }
  }
  return files;
}

/**
 * Extract dropped File objects from a DragEvent (includes non-image files so validation gives clear errors).
 */
export function extractDroppedFiles(dragEvent) {
  const dt = dragEvent?.dataTransfer;
  if (!dt) return [];
  if (dt.files && dt.files.length) {
    return Array.from(dt.files);
  }
  if (dt.items && dt.items.length) {
    const out = [];
    for (const item of dt.items) {
      if (item.kind === "file" && typeof item.getAsFile === "function") {
        const f = item.getAsFile();
        if (f) out.push(f);
      }
    }
    return out;
  }
  return [];
}

/**
 * HTTP Media API Client using raw binary POST uploads (zero Base64 overhead).
 */
export function createMediaClient({ fetchImpl = null, onAuthInvalid = null } = {}) {
  const doFetch = (...args) => {
    const fn = fetchImpl || (typeof fetch === "function" ? fetch : null);
    if (!fn) throw new MediaApiError("当前环境不支持网络请求", 0);
    return fn(...args);
  };

  async function parseResponse(res) {
    let payload = null;
    const contentType = res.headers?.get?.("content-type") || "";
    if (contentType.includes("application/json")) {
      try {
        payload = await res.json();
      } catch {
        payload = null;
      }
    } else {
      try {
        const text = await res.text();
        if (text) {
          try {
            payload = JSON.parse(text);
          } catch {
            payload = { error: text };
          }
        }
      } catch {
        payload = null;
      }
    }
    if (!res.ok) {
      const msg =
        (payload && typeof payload.error === "string" && payload.error.trim()) ||
        (res.status === 413
          ? "图片体积超过服务端限制，请压缩后重试。"
          : res.status === 401
            ? "登录已失效，请重新登录后重试。"
            : res.status === 403
              ? "没有执行该操作的权限。"
              : `请求失败 (${res.status})`);
      const err = new MediaApiError(msg, res.status, payload);
      if (res.status === 401 && typeof onAuthInvalid === "function") {
        try {
          onAuthInvalid(err);
        } catch {
          // ignore callback errors
        }
        err._authHandled = true;
      }
      throw err;
    }
    return payload ?? {};
  }

  async function uploadBinary(url, file, { kind = "chat", mime = "", requestId = "", extraHeaders = null, signal = undefined } = {}) {
    const valid = await validateImageFile(file, { kind });
    if (!valid.ok) {
      throw new MediaApiError(valid.error, 0, { code: valid.code }, valid.code);
    }
    const effectiveMime =
      (mime && MEDIA_LIMITS.allowedMimes.includes(mime) ? mime : "") ||
      (valid.mime && MEDIA_LIMITS.allowedMimes.includes(valid.mime) ? valid.mime : "") ||
      "application/octet-stream";

    const headers = {
      Accept: "application/json",
      "Content-Type": effectiveMime,
      "X-Filename": encodeURIComponent(valid.name),
    };
    if (requestId) headers["X-Request-Id"] = String(requestId);
    if (extraHeaders && typeof extraHeaders === "object") {
      for (const [k, v] of Object.entries(extraHeaders)) {
        if (v !== undefined && v !== null && v !== "") headers[k] = String(v);
      }
    }

    let res;
    try {
      res = await doFetch(url, {
        method: "POST",
        credentials: "same-origin",
        headers,
        body: file,
        signal,
      });
    } catch (err) {
      if (err && err.name === "AbortError") throw err;
      throw new MediaApiError("网络连接异常，上传未完成，请重试。", 0, null, "network_error");
    }
    return parseResponse(res);
  }

  async function postJson(url, body = {}, { signal = undefined } = {}) {
    let res;
    try {
      res = await doFetch(url, {
        method: "POST",
        credentials: "same-origin",
        headers: {
          Accept: "application/json",
          "Content-Type": "application/json",
        },
        body: JSON.stringify(body ?? {}),
        signal,
      });
    } catch (err) {
      if (err && err.name === "AbortError") throw err;
      throw new MediaApiError("网络连接异常，请稍后重试。", 0, null, "network_error");
    }
    return parseResponse(res);
  }

  const enc = encodeURIComponent;

  return {
    uploadBinary,
    postJson,

    async uploadRoomAttachment(roomId, file, { requestId = createMediaRequestId("att"), signal } = {}) {
      const res = await uploadBinary(`/api/rooms/${enc(roomId)}/attachments`, file, {
        kind: "chat",
        requestId,
        signal,
      });
      const attachment = normalizeAttachment(res?.attachment || res);
      if (!attachment || !attachment.id) {
        throw new MediaApiError("服务端未返回有效的图片附件信息。", 0, res, "invalid_response");
      }
      return attachment;
    },

    discardRoomAttachment(roomId, attachmentId) {
      return postJson(`/api/rooms/${enc(roomId)}/attachments/${enc(attachmentId)}/discard`);
    },

    uploadMyAvatar(file, { requestId = createMediaRequestId("avt"), signal } = {}) {
      return uploadBinary("/api/me/avatar", file, { kind: "avatar", requestId, signal });
    },
    deleteMyAvatar({ signal } = {}) {
      return postJson("/api/me/avatar/delete", {}, { signal });
    },

    uploadAgentAvatar(agentId, file, { requestId = createMediaRequestId("aav"), signal } = {}) {
      return uploadBinary(`/api/agents/${enc(agentId)}/avatar`, file, {
        kind: "avatar",
        requestId,
        signal,
      });
    },
    deleteAgentAvatar(agentId, { signal } = {}) {
      return postJson(`/api/agents/${enc(agentId)}/avatar/delete`, {}, { signal });
    },

    uploadSeatAvatar(roomId, seatId, file, { requestId = createMediaRequestId("sav"), signal } = {}) {
      return uploadBinary(`/api/rooms/${enc(roomId)}/seats/${enc(seatId)}/avatar`, file, {
        kind: "avatar",
        requestId,
        signal,
      });
    },
    deleteSeatAvatar(roomId, seatId, { signal } = {}) {
      return postJson(`/api/rooms/${enc(roomId)}/seats/${enc(seatId)}/avatar/delete`, {}, { signal });
    },

    uploadNpcAvatar(roomId, npcId, file, { requestId = createMediaRequestId("nav"), signal } = {}) {
      return uploadBinary(`/api/rooms/${enc(roomId)}/npcs/${enc(npcId)}/avatar`, file, {
        kind: "avatar",
        requestId,
        signal,
      });
    },
    deleteNpcAvatar(roomId, npcId, { signal } = {}) {
      return postJson(`/api/rooms/${enc(roomId)}/npcs/${enc(npcId)}/avatar/delete`, {}, { signal });
    },

    uploadCardAvatar(roomId, cardId, file, { requestId = createMediaRequestId("cav"), signal } = {}) {
      return uploadBinary(`/api/rooms/${enc(roomId)}/cards/${enc(cardId)}/avatar`, file, {
        kind: "avatar",
        requestId,
        signal,
      });
    },
    deleteCardAvatar(roomId, cardId, { signal } = {}) {
      return postJson(`/api/rooms/${enc(roomId)}/cards/${enc(cardId)}/avatar/delete`, {}, { signal });
    },

    async uploadRoomBackground(
      roomId,
      file,
      { scope = "personal", requestId = createMediaRequestId("bg"), signal } = {}
    ) {
      const safeScope = scope === "room" ? "room" : "personal";
      const res = await uploadBinary(`/api/rooms/${enc(roomId)}/background`, file, {
        kind: "background",
        requestId,
        extraHeaders: { "X-Background-Scope": safeScope },
        signal,
      });
      return {
        ...res,
        desktopBackground: normalizeDesktopBackground(res?.desktopBackground),
      };
    },

    async resetRoomBackground(roomId, { scope = "personal", mode = "inherit", signal } = {}) {
      const safeScope = scope === "room" ? "room" : "personal";
      const safeMode = mode === "none" ? "none" : "inherit";
      const res = await postJson(
        `/api/rooms/${enc(roomId)}/background/reset`,
        safeScope === "room" ? { scope: "room" } : { scope: "personal", mode: safeMode },
        { signal }
      );
      return {
        ...res,
        desktopBackground: normalizeDesktopBackground(res?.desktopBackground),
      };
    },
  };
}

export const mediaClient = createMediaClient();

/**
 * Per-channel composer image attachment queue state machine.
 * Preserves selection order, supports local thumbnail previews, single-item delete & retry
 * with stable requestId (idempotent upload), and keeps staged items intact on chat.send failure.
 */
export function createAttachmentQueue({
  roomId = "",
  uploadFn = null,
  client = mediaClient,
  maxCount = MEDIA_LIMITS.chatMaxCount,
  maxBytes = MEDIA_LIMITS.chatMaxBytes,
  createPreviewUrl = null,
  revokePreviewUrl = null,
  onChange = null,
  onError = null,
  canDiscard = null,
} = {}) {
  const byChannel = new Map();
  const validations = new WeakMap();
  let activeChannel = "ic";
  let destroyed = false;

  const makeUrl =
    createPreviewUrl ||
    ((file) => {
      try {
        if (typeof URL !== "undefined" && typeof URL.createObjectURL === "function" && file instanceof Blob) {
          return URL.createObjectURL(file);
        }
      } catch {
        // ignore in headless/node tests
      }
      return "";
    });

  const dropUrl =
    revokePreviewUrl ||
    ((url) => {
      if (!url || !String(url).startsWith("blob:")) return;
      try {
        if (typeof URL !== "undefined" && typeof URL.revokeObjectURL === "function") {
          URL.revokeObjectURL(url);
        }
      } catch {
        // ignore
      }
    });

  const doUpload =
    uploadFn ||
    ((file, { requestId, signal }) => client.uploadRoomAttachment(roomId, file, { requestId, signal }));

  function listFor(ch = activeChannel) {
    const key = String(ch || "ic");
    if (!byChannel.has(key)) byChannel.set(key, []);
    return byChannel.get(key);
  }

  function snapshotItem(item) {
    return {
      localId: item.localId,
      name: item.name,
      size: item.size,
      mime: item.mime,
      previewUrl: item.previewUrl,
      status: item.status, // "uploading" | "ready" | "error"
      error: item.error,
      attachment: item.attachment,
      requestId: item.requestId,
    };
  }

  function emit(ch = activeChannel) {
    if (destroyed) return;
    if (typeof onChange === "function") {
      onChange(listFor(ch).map(snapshotItem), ch);
    }
  }

  async function runUpload(item, ch) {
    if (destroyed) return;
    item.abort?.abort();
    const abort = typeof AbortController !== "undefined" ? new AbortController() : null;
    item.abort = abort;
    item.status = "uploading";
    item.error = "";
    emit(ch);

    try {
      const uploaded = await doUpload(item.file, {
        requestId: item.requestId,
        signal: abort?.signal,
        channel: ch,
      });
      if (destroyed || item.removed) return;
      const norm = normalizeAttachment(uploaded);
      if (!norm || !norm.id) {
        throw new MediaApiError("上传成功但缺少附件 ID，请重试。", 0);
      }
      item.attachment = norm;
      item.status = "ready";
      item.error = "";
      item.abort = null;
      emit(ch);
    } catch (err) {
      if (destroyed || item.removed || err?.name === "AbortError") return;
      item.status = "error";
      item.error = err?.message || "图片上传失败，请点击重试。";
      item.abort = null;
      emit(ch);
      if (typeof onError === "function") {
        onError(item.error, { item: snapshotItem(item), error: err, channel: ch });
      }
    }
  }

  async function addFiles(fileList, { channel = activeChannel } = {}) {
    if (destroyed) return { accepted: [], rejected: [] };
    const ch = String(channel || activeChannel);
    const items = listFor(ch);
    const incoming = Array.from(fileList || []).filter(Boolean);
    const accepted = [];
    const rejected = [];

    if (!incoming.length) return { accepted, rejected };
    validations.set(items, (validations.get(items) || 0) + 1);
    emit(ch);

    try {
      for (const file of incoming) {
        const validation = await validateImageFile(file, { kind: "chat", maxBytes });
        if (destroyed || byChannel.get(ch) !== items) return { accepted: [], rejected: [] };
        if (!validation.ok) {
          rejected.push({
            name: sanitizeFilename(file?.name, "未命名文件"),
            code: validation.code,
            error: validation.error,
          });
          continue;
        }
        if (items.length >= maxCount) {
          rejected.push({
            name: validation.name,
            code: "too_many_files",
            error: `单条消息最多发送 ${maxCount} 张图片，已跳过「${validation.name}」。`,
          });
          continue;
        }
        const item = {
          localId: createMediaRequestId("img"),
          requestId: createMediaRequestId("att"),
          file,
          name: validation.name,
          size: validation.size,
          mime: validation.mime,
          previewUrl: makeUrl(file),
          status: "uploading",
          error: "",
          attachment: null,
          abort: null,
          removed: false,
        };
        items.push(item);
        accepted.push(item);
      }
    } finally {
      validations.set(items, validations.get(items) - 1);
      if (!destroyed && byChannel.get(ch) === items) emit(ch);
    }

    for (const item of accepted) {
      if (!item.removed) void runUpload(item, ch);
    }

    if (rejected.length && typeof onError === "function") {
      onError(rejected[0].error, { rejected, channel: ch });
    }

    return {
      accepted: accepted.map(snapshotItem),
      rejected,
    };
  }

  function retryItem(localId, { channel = activeChannel } = {}) {
    if (destroyed) return false;
    const ch = String(channel || activeChannel);
    const item = listFor(ch).find((x) => x.localId === localId);
    if (!item || item.status === "uploading" || item.status === "ready") return false;
    void runUpload(item, ch);
    return true;
  }

  function retryAllFailed({ channel = activeChannel } = {}) {
    if (destroyed) return 0;
    const ch = String(channel || activeChannel);
    let count = 0;
    for (const item of listFor(ch)) {
      if (item.status === "error") {
        count++;
        void runUpload(item, ch);
      }
    }
    return count;
  }

  function removeItem(localId, { channel = activeChannel } = {}) {
    if (destroyed) return false;
    const ch = String(channel || activeChannel);
    const items = listFor(ch);
    const idx = items.findIndex((x) => x.localId === localId);
    if (idx < 0) return false;
    const [removed] = items.splice(idx, 1);
    removed.removed = true;
    removed.abort?.abort();
    dropUrl(removed.previewUrl);
    emit(ch);
    const attachmentId = removed.attachment?.id;
    if (attachmentId && canDiscard?.(attachmentId, ch)) {
      void client.discardRoomAttachment(roomId, attachmentId).catch(() => {});
    }
    return true;
  }

  function clearChannel(ch = activeChannel) {
    const key = String(ch || activeChannel);
    const items = listFor(key);
    for (const item of items) {
      item.removed = true;
      item.abort?.abort();
      dropUrl(item.previewUrl);
    }
    byChannel.delete(key);
    emit(key);
  }

  function setChannel(nextChannel) {
    const key = String(nextChannel || "ic");
    if (key === activeChannel) return;
    activeChannel = key;
    emit(activeChannel);
  }

  function destroy() {
    destroyed = true;
    for (const items of byChannel.values()) {
      for (const item of items) {
        item.removed = true;
        item.abort?.abort();
        dropUrl(item.previewUrl);
      }
    }
    byChannel.clear();
  }

  const getItems = (ch = activeChannel) => listFor(ch).map(snapshotItem);
  const hasItems = (ch = activeChannel) => listFor(ch).length > 0;
  const hasUploading = (ch = activeChannel) => {
    const items = listFor(ch);
    return validations.get(items) > 0 || items.some((x) => x.status === "uploading");
  };
  const hasErrors = (ch = activeChannel) => listFor(ch).some((x) => x.status === "error");
  const getReadyAttachments = (ch = activeChannel) =>
    listFor(ch)
      .filter((x) => x.status === "ready" && x.attachment?.id)
      .map((x) => x.attachment);
  const getReadyAttachmentIds = (ch = activeChannel) => getReadyAttachments(ch).map((a) => a.id);
  const isReadyToSend = (ch = activeChannel) => {
    const items = listFor(ch);
    return items.length > 0 && items.every((x) => x.status === "ready" && x.attachment?.id);
  };

  return {
    getChannel: () => activeChannel,
    setChannel,
    getItems,
    hasItems,
    hasUploading,
    hasErrors,
    isReadyToSend,
    getReadyAttachments,
    getReadyAttachmentIds,
    addFiles,
    retryItem,
    retryAllFailed,
    removeItem,
    clearChannel,
    destroy,
  };
}
