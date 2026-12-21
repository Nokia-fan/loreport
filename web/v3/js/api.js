/**
 * Loreport V3 — HTTP API Client, Idempotent Action Dispatch & Long-Poll Engine
 */

import { uid } from "./dom.js";
import { withPairDeadline } from "/agents.js";
import { mediaClient } from "/media-shared.js";

export class ApiError extends Error {
  constructor(message, status, payload = null) {
    super(message || `请求失败 (${status})`);
    this.name = "ApiError";
    this.status = status;
    this.payload = payload;
    this.code = typeof payload?.code === "string" ? payload.code : "";
  }
}

export async function requestJson(url, { method = "GET", body = undefined, signal = undefined, cache = undefined } = {}) {
  const headers = { Accept: "application/json" };
  const init = {
    method,
    credentials: "same-origin",
    headers,
    signal,
    cache,
  };
  if (body !== undefined) {
    headers["Content-Type"] = "application/json";
    init.body = JSON.stringify(body);
  } else if (method === "POST") {
    headers["Content-Type"] = "application/json";
    init.body = "{}";
  }

  let res;
  const started = performance.now();
  try {
    res = await fetch(url, init);
  } catch (err) {
    if (err && err.name === "AbortError") throw err;
    throw new ApiError("网络连接异常，请检查服务是否在线", 0);
  }

  let payload = null;
  const contentType = res.headers.get("content-type") || "";
  if (contentType.includes("application/json")) {
    try {
      payload = await res.json();
    } catch (err) {
      if (signal?.aborted || err?.name === "AbortError") throw err;
      if (res.ok) throw new ApiError("响应解析异常，正在重试", 0);
      payload = null;
    }
  } else {
    let text = "";
    try {
      text = await res.text();
    } catch (err) {
      if (signal?.aborted || err?.name === "AbortError") throw err;
      text = "";
    }
    if (text) {
      try {
        payload = JSON.parse(text);
      } catch {
        payload = { error: text };
      }
    }
  }

  if (!res.ok) {
    const msg = payload && typeof payload.error === "string"
      ? payload.error
      : `请求失败 (${res.status})`;
    throw new ApiError(msg, res.status, payload);
  }
  return withPairDeadline(payload ?? {}, res, started);
}

export const api = {
  // Auth & Lobby
  getMe: () => requestJson("/api/me"),
  login: (name, password) => requestJson("/api/login", { method: "POST", body: { name, password } }),
  register: (name, password) => requestJson("/api/register", { method: "POST", body: { name, password } }),
  logout: () => requestJson("/api/logout", { method: "POST", body: {} }),
  resetPassword: (token, password) => requestJson("/api/password-reset", { method: "POST", body: { token, password } }),

  createRoom: (payload) => requestJson("/api/rooms", { method: "POST", body: payload }),
  joinRoom: (invite, name = "") => {
    const body = { invite: invite.trim() };
    if (name && name.trim()) body.name = name.trim();
    return requestJson("/api/join", { method: "POST", body });
  },
  enterLounge: () => requestJson("/api/lounge", { method: "POST", body: {} }),

  // Lobby AI Agents
  listAgents: () => requestJson("/api/agents"),
  createAgent: (name, requestId = uid("req")) =>
    requestJson("/api/agents", { method: "POST", body: { name: name.trim(), requestId } }),
  claimLegacyAgent: (legacyRoom, legacySeat, requestId = uid("req")) =>
    requestJson("/api/agents", { method: "POST", body: { legacyRoom, legacySeat, requestId } }),
  pairAgent: (agentId, requestId = uid("req")) =>
    requestJson(`/api/agents/${encodeURIComponent(agentId)}/pair`, { method: "POST", body: { requestId } }),
  moveAgentRoom: (agentId, room, role = undefined) => {
    const body = { room };
    if (role) body.role = role;
    return requestJson(`/api/agents/${encodeURIComponent(agentId)}/room`, { method: "POST", body });
  },
  disconnectAgent: (agentId) =>
    requestJson(`/api/agents/${encodeURIComponent(agentId)}/disconnect`, { method: "POST", body: {} }),

  // Room sync & actions
  getRoomSnapshot: (rid, { after = null, wait = 0, signal = undefined } = {}) => {
    const qs = new URLSearchParams();
    if (after !== null && after !== undefined) qs.set("after", String(after));
    if (wait > 0) qs.set("wait", String(Math.min(20, wait)));
    const suffix = qs.toString() ? `?${qs.toString()}` : "";
    return requestJson(`/api/rooms/${encodeURIComponent(rid)}${suffix}`, { signal });
  },

  sendRoomAction: async (rid, op, data = {}, actionId = uid("act")) => {
    const url = `/api/rooms/${encodeURIComponent(rid)}/action`;
    const body = { id: actionId, op, data };
    try {
      return await requestJson(url, { method: "POST", body });
    } catch (err) {
      if (err instanceof ApiError && err.status === 0) {
        await new Promise((resolve) => setTimeout(resolve, 250));
        return requestJson(url, { method: "POST", body });
      }
      throw err;
    }
  },

  mapImageUrl: (rid, sceneId, rev) =>
    `/api/rooms/${encodeURIComponent(rid)}/maps/${encodeURIComponent(sceneId)}?rev=${encodeURIComponent(String(rev ?? 0))}`,

  exportUrl: (rid, mode = "full") =>
    `/api/rooms/${encodeURIComponent(rid)}/export?mode=${encodeURIComponent(mode)}`,

  // Media, Avatars & Per-Campaign Desktop Backgrounds
  uploadRoomAttachment: (rid, file, opts) => mediaClient.uploadRoomAttachment(rid, file, opts),
  uploadMyAvatar: (file, opts) => mediaClient.uploadMyAvatar(file, opts),
  deleteMyAvatar: (opts) => mediaClient.deleteMyAvatar(opts),
  uploadAgentAvatar: (agentId, file, opts) => mediaClient.uploadAgentAvatar(agentId, file, opts),
  deleteAgentAvatar: (agentId, opts) => mediaClient.deleteAgentAvatar(agentId, opts),
  uploadSeatAvatar: (rid, sid, file, opts) => mediaClient.uploadSeatAvatar(rid, sid, file, opts),
  deleteSeatAvatar: (rid, sid, opts) => mediaClient.deleteSeatAvatar(rid, sid, opts),
  uploadNpcAvatar: (rid, npcId, file, opts) => mediaClient.uploadNpcAvatar(rid, npcId, file, opts),
  deleteNpcAvatar: (rid, npcId, opts) => mediaClient.deleteNpcAvatar(rid, npcId, opts),
  uploadCardAvatar: (rid, cardId, file, opts) => mediaClient.uploadCardAvatar(rid, cardId, file, opts),
  deleteCardAvatar: (rid, cardId, opts) => mediaClient.deleteCardAvatar(rid, cardId, opts),
  uploadRoomBackground: (rid, file, opts) => mediaClient.uploadRoomBackground(rid, file, opts),
  resetRoomBackground: (rid, opts) => mediaClient.resetRoomBackground(rid, opts),
};

/**
 * Exact event merge contract from docs/frontend-api.md
 */
export function applyRoomView(previous, view) {
  if (!view || view.unchanged) return previous;
  const events = view.eventsDelta === true
    ? new Map((previous?.events ?? []).map((event) => [event.id, event]))
    : new Map();
  for (const event of view.events ?? []) {
    events.set(event.id, event);
  }
  return {
    ...view,
    events: [...events.values()].sort((a, b) => a.id - b.id),
  };
}

/**
 * Single in-flight long-poll controller for one room mount.
 * Handles abort on leave, full snapshot resync after network error, and 401/403/404 halt.
 */
export class RoomPoller {
  constructor(roomId, { onView, onFatal, onConnectionChange }) {
    this.roomId = roomId;
    this.onView = onView;
    this.onFatal = onFatal;
    this.onConnectionChange = onConnectionChange;
    this.view = null;
    this.stopped = false;
    this.running = false;
    this.abortController = null;
    this.inFlightLongPoll = false;
    this.poked = false;
    this.needFullSnapshot = true;
    this.timer = null;
    this.sleepResolve = null;
    this._runToken = 0;
  }

  start() {
    this.stopped = false;
    this.needFullSnapshot = true;
    const token = ++this._runToken;
    this.running = true;
    this._loop(token).finally(() => {
      if (this._runToken === token) this.running = false;
    });
  }

  /**
   * Trigger an immediate refresh (e.g. after sending an action) without stacking polls or leaking promises.
   */
  poke() {
    if (this.stopped) return;
    if (this.timer || this.sleepResolve) {
      if (this.timer) {
        clearTimeout(this.timer);
        this.timer = null;
      }
      const resolve = this.sleepResolve;
      this.sleepResolve = null;
      if (resolve) resolve();
      return;
    }
    if (this.inFlightLongPoll && this.abortController) {
      this.poked = true;
      this.abortController.abort();
    }
  }

  stop() {
    this.stopped = true;
    this._runToken++;
    this.poked = false;
    if (this.timer) {
      clearTimeout(this.timer);
      this.timer = null;
    }
    const resolve = this.sleepResolve;
    this.sleepResolve = null;
    if (resolve) resolve();
    if (this.abortController) {
      this.abortController.abort();
      this.abortController = null;
    }
  }

  async _loop(token) {
    while (!this.stopped && this._runToken === token) {
      const controller = new AbortController();
      this.abortController = controller;
      const useDelta = !this.needFullSnapshot && this.view && this.view.revision !== undefined;
      const immediate = this.poked;
      this.poked = false;
      const waitSec = useDelta && !immediate ? 15 : 0;
      this.inFlightLongPoll = waitSec > 0;
      try {
        const payload = await api.getRoomSnapshot(this.roomId, {
          after: useDelta ? this.view.revision : null,
          wait: waitSec,
          signal: controller.signal,
        });
        if (this.stopped || this._runToken !== token) return;
        this.needFullSnapshot = false;
        if (this.onConnectionChange) this.onConnectionChange(true);
        if (!payload.unchanged && payload.id && payload.me) {
          this.view = applyRoomView(this.view, payload);
          if (this.onView) this.onView(this.view);
        }
      } catch (err) {
        if (this.stopped || this._runToken !== token) return;
        if (err && err.name === "AbortError") {
          if (this.poked) continue;
          return;
        }
        if (err instanceof ApiError && (err.status === 401 || err.status === 403 || err.status === 404)) {
          this.stop();
          if (this.onFatal) this.onFatal(err);
          return;
        }
        this.needFullSnapshot = true;
        if (this.onConnectionChange) this.onConnectionChange(false);
        await new Promise((resolve) => {
          this.sleepResolve = resolve;
          this.timer = setTimeout(() => {
            this.timer = null;
            this.sleepResolve = null;
            resolve();
          }, 1800);
        });
      } finally {
        if (this._runToken === token) {
          this.inFlightLongPoll = false;
          if (this.abortController === controller) {
            this.abortController = null;
          }
        }
      }
    }
  }
}
