import { getRulesetMeta, getSeatStatusMeta, hasPerm, ROLE_LABELS } from "/v3/js/contract.js";
import { inviteSiteInfo } from "/agents.js";
import { createAvatarNode, updateAvatarNode } from "/media-ui.js";
import { el, glyph, action, sheet, copyText, model, toast } from "./ui.js";
import { bringAgent } from "./companions.js";

function invitation(code, { act, onRotated } = {}) {
  let currentCode = code;
  const { dialog, area } = sheet("邀请团友");
  const value = el("code", { class: "invite-value" }, currentCode);
  const { site, note } = inviteSiteInfo();
  const status = el("p", { role: "status", hidden: true });
  const copyBtn = action(
    "复制邀请码",
    async () => {
      const ok = await copyText(currentCode);
      status.hidden = false;
      status.textContent = ok ? "已复制邀请码。" : "未能自动复制，选中上方邀请码即可手动复制。";
    },
    "solid",
    "copy",
  );
  const controls = [copyBtn];
  if (typeof act === "function") {
    const rotateBtn = action(
      "重置邀请码",
      async () => {
        if (rotateBtn.disabled) return;
        if (!window.confirm("重置后旧邀请码立即失效，继续吗？")) return;
        rotateBtn.disabled = true;
        try {
          const res = await act("invite.rotate", {});
          if (res?.invite) {
            currentCode = res.invite;
            value.textContent = currentCode;
            onRotated?.(currentCode);
          }
          status.hidden = false;
          status.textContent = "邀请码已重置，旧邀请码已立即失效。";
          toast("邀请码已重置", "ok");
        } catch (err) {
          toast(err.message || "重置邀请码失败", "error");
        } finally {
          if (rotateBtn.isConnected) rotateBtn.disabled = false;
        }
      },
      "outline",
      "restart",
    );
    controls.push(rotateBtn);
  }
  area.append(el("p", null, `站点地址 ${site}`, el("br"), note), value, status, ...controls);
  dialog.showModal();
}

export function partyPanel({ user, current, rooms, mention, refresh, act, getActiveChannel, onAuthInvalid }) {
  let view;
  let art;
  const roster = el("ul", { class: "party-list" });
  const count = el("span");
  const detail = el("div", { class: "room-mini" });

  function showInvite() {
    if (!current() || !view) return;
    if (view.invite && !view.siteArchived && view.kind !== "lounge") {
      invitation(view.invite, {
        act,
        onRotated: (nextCode) => {
          if (view) view.invite = nextCode;
        },
      });
    }
  }
  const invite = action("邀请团友", showInvite, "solid", "plus");
  invite.hidden = true;
  invite.disabled = true;

  function showAgents() {
    if (!current() || !view || view.archived || view.siteArchived || view.me.role === "observer") return;
    bringAgent({
      current,
      rooms,
      onMove: refresh,
      onAuthInvalid,
      target: {
        name: view.name,
        id: view.id,
        type: view.kind,
        role: view.me.role,
        isOwner: view.owner === user.id,
      },
    });
  }
  const add = action("带 AI 入桌", showAgents, "outline", "agent");
  add.disabled = true;

  const root = el(
    "aside",
    { class: "party", "aria-label": "本桌成员" },
    detail,
    el("div", { class: "party-actions" }, invite, add),
    el("div", { class: "party-heading" }, el("strong", null, "本桌席位"), count),
    roster,
  );
  const rows = new Map();

  async function wakeSeat(seat, btn) {
    if (!act || !view || btn.disabled) return;
    btn.disabled = true;
    const payload = { seat: seat.id };
    const ch = typeof getActiveChannel === "function" ? getActiveChannel() : "";
    if (ch === "ic" || ch === "ooc" || ch.startsWith("dm/")) payload.channel = ch;
    try {
      const res = await act("ai.wake", payload);
      if (res?.woken === false) {
        toast(res.reason || `${seat.name} 当前无法唤醒`, "warn");
      } else {
        toast(`已唤醒 ${seat.name}`, "ok");
      }
    } catch (err) {
      toast(err.message || "唤醒失败", "error");
    } finally {
      if (btn.isConnected) btn.disabled = false;
    }
  }

  function update(next) {
    view = next;
    if (!view) return;
    const rule = getRulesetMeta(view);
    const lounge = view.kind === "lounge";
    const mood = lounge ? "lounge" : rule.id;
    if (art !== mood) {
      art = mood;
      detail.dataset.rule = mood;
      detail.replaceChildren(model(lounge ? "custom" : rule.id), el("span"));
    }
    const description = lounge ? "团友闲聊" : view.settings?.rule || rule.label;
    if (detail.lastChild.textContent !== description) detail.lastChild.textContent = description;
    invite.disabled = false;
    add.disabled = false;
    invite.hidden = !view.invite || view.siteArchived || lounge;
    add.hidden = view.archived || view.siteArchived || view.me.role === "observer";
    count.textContent = String(view.seats.length);

    const canChat = hasPerm(view, "chat") && !view.siteArchived;
    const live = new Set(view.seats.map((s) => s.id));
    for (const [id, row] of rows) {
      if (live.has(id)) continue;
      row.item.remove();
      rows.delete(id);
    }

    for (const s of view.seats) {
      let row = rows.get(s.id);
      const ai = s.kind === "ai";
      if (!row) {
        const avatar = createAvatarNode({
          url: s.avatar || null,
          name: s.name || "",
          fallbackText: s.name || "",
          kind: ai ? "ai" : "human",
          size: "md",
          className: "monogram",
          testId: `v3-seat-avatar-${s.id}`,
        });
        avatar.setAttribute("aria-hidden", "true");
        const name = el("strong");
        const role = el("small");
        const wake = el("button", { type: "button", class: "quiet wake-seat-btn", hidden: true }, "唤醒");
        const ping = action("@", () => mention(s.id), "quiet");
        const info = el("div", { class: "party-seat-info" }, name, role);
        const actionsWrap = el("div", { class: "party-seat-actions" }, wake, ping);
        const item = el("li", { dataset: { seatId: s.id } }, avatar, info, actionsWrap);
        row = { item, avatar, name, role, wake, ping, seatRef: s };
        wake.addEventListener("click", () => wakeSeat(row.seatRef, wake));
        rows.set(s.id, row);
        roster.append(item);
      }
      row.seatRef = s;
      const self = s.id === view.me.id;
      const meta = getSeatStatusMeta(s);
      const status = ai ? meta.label : (self ? "我" : "");
      const caption = [ROLE_LABELS[s.role] || s.role, ai ? "AI" : "", status].filter(Boolean).join(" · ");
      const canWake = Boolean(ai && act && s.status !== "standby" && !view.siteArchived && (canChat || s.admin === user.id));

      updateAvatarNode(row.avatar, {
        url: s.avatar || null,
        name: s.name || "",
        fallbackText: s.name || "",
        kind: ai ? "ai" : "human",
      });

      if (
        row.name.textContent !== s.name ||
        row.role.textContent !== caption ||
        row.role.title !== (meta.title || "")
      ) {
        row.item.classList.toggle("companion", ai);
        row.item.classList.toggle("is-failed", meta.key === "failed");
        row.item.classList.toggle("is-warn", meta.key === "retrying" || meta.key === "draft" || meta.key === "handover" || meta.key === "waiting");
        row.name.textContent = s.name;
        row.role.textContent = caption;
        row.role.title = meta.title || "";
        row.item.title = meta.title || "";
        row.ping.title = "点名 " + s.name;
        row.ping.setAttribute("aria-label", row.ping.title);
        row.wake.title = "唤醒 " + s.name;
        row.wake.setAttribute("aria-label", "唤醒 " + s.name);
      }
      row.wake.hidden = !canWake;
      row.ping.hidden = self || view.siteArchived;
    }
  }
  return { root, update, showInvite, showAgents };
}

function loadLocalAudioPref() {
  let muted = false;
  let volume = 1;
  try {
    muted = localStorage.getItem("loreport.bgm.muted") === "1";
    const raw = Number(localStorage.getItem("loreport.bgm.volume"));
    if (Number.isFinite(raw) && raw >= 0 && raw <= 1) volume = raw;
  } catch {
    // ignore
  }
  return { muted, volume };
}

export function soundDesk() {
  const loop = new Audio();
  const cue = new Audio();
  loop.loop = true;
  let music, effect, clock;
  const local = loadLocalAudioPref();
  const listeners = new Set();

  function saveLocal() {
    try {
      localStorage.setItem("loreport.bgm.muted", local.muted ? "1" : "0");
      localStorage.setItem("loreport.bgm.volume", String(local.volume));
    } catch {
      // ignore
    }
  }

  function applyVolumes() {
    const broadcastVol = Math.max(0, Math.min(1, Number(clock?.volume ?? 0.5)));
    loop.muted = local.muted;
    cue.muted = local.muted;
    loop.volume = local.muted ? 0 : Math.max(0, Math.min(1, broadcastVol * local.volume));
    cue.volume = local.muted ? 0 : Math.max(0, Math.min(1, local.volume));
    muteBtn.replaceChildren(glyph(local.muted ? "mute" : "sound", 17));
    muteBtn.setAttribute("aria-label", local.muted ? "取消静音房间音频" : "静音房间音频");
    muteBtn.title = muteBtn.getAttribute("aria-label");
    muteBtn.setAttribute("aria-pressed", String(local.muted));
    volSlider.disabled = local.muted;
    volSlider.value = String(Math.round(local.volume * 100));
  }

  function notifyListeners() {
    for (const fn of listeners) fn();
  }

  const muteBtn = el("button", {
    type: "button",
    class: "icon-key sound-mute-btn",
    onClick: () => {
      local.muted = !local.muted;
      saveLocal();
      applyVolumes();
      notifyListeners();
    },
  }, glyph(local.muted ? "mute" : "sound", 17));

  const volSlider = el("input", {
    type: "range",
    class: "sound-vol-slider",
    min: "0",
    max: "100",
    step: "5",
    value: String(Math.round(local.volume * 100)),
    "aria-label": "本地收听音量",
    title: "本地收听音量",
    onInput: () => {
      local.volume = Math.max(0, Math.min(1, Number(volSlider.value) / 100));
      saveLocal();
      applyVolumes();
      notifyListeners();
    },
  });

  const controls = el("div", { class: "sound-controls", hidden: true }, muteBtn, volSlider);
  applyVolumes();

  const control = {
    getState: () => ({ muted: local.muted, volume: local.volume }),
    setMuted(next) {
      local.muted = Boolean(next);
      saveLocal();
      applyVolumes();
      notifyListeners();
    },
    setVolume(next) {
      const v = Math.max(0, Math.min(1, Number(next)));
      if (Number.isFinite(v)) local.volume = v;
      saveLocal();
      applyVolumes();
      notifyListeners();
    },
    onChange(fn) {
      listeners.add(fn);
      return () => listeners.delete(fn);
    },
  };

  const resume = action(
    "启用房间声音",
    () =>
      loop
        .play()
        .then(() => {
          resume.hidden = true;
        })
        .catch(() => {}),
    "quiet",
    "sound",
  );
  resume.hidden = true;

  function source(value) {
    if (!value) return "";
    if (value.startsWith("data:audio/")) return value;
    const url = new URL(value, location.origin);
    return url.origin === location.origin && url.pathname.startsWith("/api/rooms/") ? url.href : "";
  }
  function catchUp() {
    if (!Number.isFinite(loop.duration) || loop.duration <= 0 || !clock) return;
    const elapsed = clock.playing && clock.at ? Math.max(0, (Date.now() - clock.at) / 1000) : 0;
    const position = ((clock.position || 0) + elapsed) % loop.duration;
    if (Math.abs(loop.currentTime - position) > 1.5) loop.currentTime = position;
  }
  loop.addEventListener("loadedmetadata", catchUp);
  function update(data = {}) {
    clock = data;
    const url = source(data.track);
    controls.hidden = !url;
    if (url !== music) {
      music = url;
      loop.pause();
      if (url) loop.src = url;
      else loop.removeAttribute("src");
    }
    if (!url || !data.playing) {
      loop.pause();
      resume.hidden = true;
    }
    applyVolumes();
    if (url) {
      catchUp();
      if (data.playing && loop.paused)
        loop
          .play()
          .then(() => {
            resume.hidden = true;
          })
          .catch(() => {
            if (music === url && clock?.playing) resume.hidden = false;
          });
    }
    if (data.effect?.id && effect !== data.effect.id) {
      effect = data.effect.id;
      const src = source(data.effect.track);
      if (src && !local.muted && Date.now() - data.effect.at < 10000) {
        cue.src = src;
        cue.play().catch(() => {});
      }
    }
  }
  function close() {
    clock = null;
    listeners.clear();
    for (const a of [loop, cue]) {
      a.pause();
      a.removeAttribute("src");
      a.load();
    }
  }
  return { update, resume, controls, control, close };
}
