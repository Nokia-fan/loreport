import { ASSISTANT_PERMISSIONS } from "/seat-permissions.js";
import { bindHostWake, playerReplyHint } from "/host-wake.js";
import { createLibraryEntry } from "/library.js";
/**
 * Loreport V3 — Studio Panel (Human & AI Seats, Modules/Templates,
 * Ruleset-Aware Room Settings with Dirty Protection, Audio Mixer & Local Volume,
 * Archive & Transcript Export)
 */

import { api } from "./api.js";
import { agentAddress, legacyAiSeatNote } from "/agents.js";
import {
  createMediaClient,
  isPersistedNpcId,
  moduleNpc,
  normalizeDesktopBackground,
  normalizeNpcIdentities,
} from "/media-shared.js";
import {
  createAvatarNode,
  openAvatarDialog,
  openBackdropDialog,
  openNpcManagerDialog,
} from "/media-ui.js";
import {
  ROLE_LABELS,
  RULESET_LIST,
  getSeatStatusMeta,
  hasPerm,
  isRoomWritable,
  normalizeRuleset,
} from "./contract.js";
import {
  appendChildren,
  buildSetupInstructions,
  buildWakeInstructions,
  clear,
  copyText,
  el,
  openModal,
  toast,
  uid,
} from "./dom.js";

/** Public body identifier length accepted by the server for `seat.add.persona`. */
const BODY_IDENTITY_LIMIT = 120;

function formatTemplateCore(core) {
  if (!core || typeof core !== "object") return "";
  return Object.entries(core).map(([k, v]) => `${k}: ${v}`).join("\n");
}

function parseTemplateCore(text) {
  const core = {};
  const lines = String(text || "").split(/\r?\n/);
  for (const raw of lines) {
    const line = raw.trim();
    if (!line) continue;
    const match = line.match(/^([^:：\s][^:：]*?)[\s:：]+(-?\d+)$/);
    if (!match) {
      throw new Error(`模板数值格式无效：「${line}」，请使用「名称: 整数」`);
    }
    const key = match[1].trim();
    const num = Number(match[2]);
    if (!Number.isInteger(num)) throw new Error(`模板数值必须是整数：「${line}」`);
    core[key] = num;
  }
  return core;
}

function formatTemplateArchive(archive) {
  if (!archive || typeof archive !== "object") return "";
  return Object.entries(archive).map(([k, v]) => `## ${k}\n${v || ""}`).join("\n\n");
}

function parseTemplateArchive(text) {
  const raw = String(text || "").trim();
  if (!raw) return {};
  const result = {};
  let currentKey = "档案";
  let buf = [];
  for (const line of raw.split(/\r?\n/)) {
    const heading = line.match(/^##\s+(.+?)\s*$/);
    if (heading) {
      if (buf.length && buf.join("\n").trim()) {
        result[currentKey] = buf.join("\n").trim();
      }
      currentKey = heading[1].trim();
      buf = [];
    } else {
      buf.push(line);
    }
  }
  if (buf.length && buf.join("\n").trim()) {
    result[currentKey] = buf.join("\n").trim();
  }
  return result;
}

function formatTemplateStatuses(statuses) {
  if (!Array.isArray(statuses) || !statuses.length) return "";
  return statuses.map((s) => `${s.name},${s.rounds ?? 0},${s.public ? 1 : 0}`).join("\n");
}

function parseTemplateStatuses(text) {
  const list = [];
  for (const raw of String(text || "").split(/\r?\n/)) {
    const line = raw.trim();
    if (!line) continue;
    const [name, roundsStr, pubStr] = line.split(/[，,]/).map((x) => x.trim());
    if (!name) continue;
    const rounds = roundsStr ? Number(roundsStr) : 0;
    if (!Number.isInteger(rounds) || rounds < 0 || rounds > 10000) {
      throw new Error(`状态持续轮数无效：「${line}」`);
    }
    const isPublic = pubStr === "1" || pubStr === "true" || pubStr === "公开";
    list.push({ name, rounds, public: isPublic });
  }
  return list;
}

export function createStudioPanel({
  roomId,
  user,
  act,
  onBringAgent,
  manageAgentHref,
  getActiveChannel,
  audioControl,
  onLeaveRoom,
  variant = "v3",
  onAuthInvalid = null,
  onOpenBackdrop = null,
  onRefreshView = null,
}) {
  let currentView = null;
  let lastSeatsDigest = "";
  let lastModulesDigest = "";
  let lastSettingsDigest = "";
  let lastBackdropDigest = "";
  let lastAudioDigest = "";
  let lastExportDigest = "";
  let settingsDirty = false;
  let settingsRemoteNotice = null;
  let activeDialog = null;
  const media = createMediaClient({ onAuthInvalid });

  const root = el("div", {
    style: { display: "flex", flexDirection: "column", gap: "14px" },
    "data-testid": "panel-studio",
  });

  // Independent render regions so live AI status updates NEVER clobber unsaved Room Settings
  const seatsHost = el("div", { style: { display: "flex", flexDirection: "column", gap: "14px" } });
  const modulesHost = el("div", { style: { display: "flex", flexDirection: "column", gap: "14px" } });
  const settingsHost = el("div", { style: { display: "flex", flexDirection: "column", gap: "14px" } });
  const backdropHost = el("div", { style: { display: "flex", flexDirection: "column", gap: "14px" } });
  const audioHost = el("div", { style: { display: "flex", flexDirection: "column", gap: "14px" } });
  const exportHost = el("div", { style: { display: "flex", flexDirection: "column", gap: "14px" } });

  root.append(seatsHost, modulesHost, settingsHost, backdropHost, audioHost, exportHost);

  async function runGuarded(btn, fn) {
    if (btn && btn.disabled) return;
    if (btn) btn.disabled = true;
    try {
      await fn();
    } finally {
      if (btn && btn.isConnected) btn.disabled = false;
    }
  }

  function wakeChannelArg() {
    const ch = typeof getActiveChannel === "function" ? getActiveChannel() : "";
    if (ch && (ch === "ic" || ch === "ooc" || ch.startsWith("dm/"))) return ch;
    return undefined;
  }

  async function wakeAiSeat(seat, btn) {
    await runGuarded(btn, async () => {
      const payload = { seat: seat.id };
      const ch = wakeChannelArg();
      if (ch) payload.channel = ch;
      try {
        const res = await act("ai.wake", payload);
        if (res?.woken === false) {
          toast(res.reason || `${seat.name} 当前无法唤醒`, "warn");
        } else {
          toast(`已点名唤醒 ${seat.name}`, "ok");
        }
      } catch (e) {
        toast(e.message || "唤醒失败", "error");
      }
    });
  }

  async function pairLegacySeat(seat, btn) {
    if (!agentAddress().supported) {
      toast("请从 HTTPS 地址打开房间后生成配对码。也可使用已有的单房间接入凭证。", "warn");
      return;
    }
    await runGuarded(btn, async () => {
      try {
        const { code, pairDeadline } = await act("seat.pair", { seat: seat.id });
        if (!root.isConnected) return;
        if (!code || !(pairDeadline > performance.now())) {
          toast("本次未取得有效配对码，请重新签发。", "warn");
          return;
        }
        const text = buildSetupInstructions(code, seat.name);
        const status = el("div", { class: "banner-alert warn", role: "status" }, "配对码 10 分钟内有效，仅本次展示。");
        const instructions = el("pre", { class: "copy-box" }, text);
        const expire = () => {
          instructions.textContent = "";
          instructions.remove();
          copy.remove();
          status.textContent = "配对码已过期，请关闭后重新签发。";
        };
        const copy = el("button", {
          type: "button",
          class: "btn-primary",
          onClick: async () => {
            if (pairDeadline <= performance.now()) return expire();
            const ok = await copyText(text);
            toast(ok ? "已复制完整配对文案" : "未能自动复制，请手动选取接入文案", ok ? "ok" : "warn");
          },
        }, "复制接入文案");
        const timer = setTimeout(expire, Math.max(0, pairDeadline - performance.now()));
        openModal({
          title: `签发一次性配对码 · ${seat.name}`,
          buildBody: (body) => body.append(status, instructions),
          buildFooter: (footer, close) => footer.append(copy, el("button", {
            type: "button", class: "btn-ghost", onClick: close,
          }, "关闭")),
          onClose: () => clearTimeout(timer),
        });
      } catch (err) {
        toast(err.message || "签发配对码失败", "error");
      }
    });
  }

  function openAddAiSeatModal() {
    const view = currentView;
    const canAssignHost = Boolean(view && (view.owner === user?.id || view.me?.role === "kp"));
    const nameInput = el("input", {
      type: "text",
      placeholder: "AI 席位名（如 守密人 / 助手小艾）",
      maxlength: "48",
      "data-testid": "seat-add-name",
    });
    const roleOptions = canAssignHost
      ? [
          { v: "pl", l: "玩家 (PL)" },
          { v: "assistant", l: "副 KP" },
          { v: "kp", l: "主 KP" },
          { v: "observer", l: "旁观者" },
        ]
      : [
          { v: "pl", l: "玩家 (PL)" },
          { v: "observer", l: "旁观者" },
        ];
    const roleSel = el(
      "select",
      null,
      roleOptions.map((o) => el("option", { value: o.v }, o.l))
    );
    const identityInput = el("input", {
      type: "text",
      maxlength: String(BODY_IDENTITY_LIMIT),
      placeholder: "公开称呼，如 银钥匙（可留空）",
      "data-testid": "seat-add-body-identity",
    });
    let pending = null;

    function seatAddAction(name, role, bodyIdentity) {
      if (!pending) {
        pending = {
          id: uid("seat-add"),
          data: { name, role, ...(bodyIdentity ? { persona: bodyIdentity } : {}) },
        };
      }
      return pending;
    }

    openModal({
      title: "添加 AI 席位 · 仅本桌",
      buildBody: (body) => {
        body.append(
          el("p", { class: "field-hint" },
            "推荐先在",
            manageAgentHref
              ? el("a", { href: manageAgentHref, target: "_blank", rel: "noopener" }, "大厅的「我的 AI」")
              : "大厅的「我的 AI」",
            "登记并连接，再带 AI 入桌。",
            legacyAiSeatNote,
          ),
          el("label", { class: "field" }, el("span", { class: "field-label" }, "AI 名称"), nameInput),
          el("label", { class: "field" }, el("span", { class: "field-label" }, "席位角色"), roleSel),
          el(
            "label",
            { class: "field" },
            el(
              "span",
              { class: "field-label" },
              "公开本体标识",
              el("span", { class: "field-hint" }, `${BODY_IDENTITY_LIMIT} 字内 · 可留空`),
            ),
            identityInput,
            el(
              "span",
              { class: "field-hint" },
              "仅填公开称呼；不要写人设简介。留空时自动生成独立标识。",
            ),
          )
        );
        setTimeout(() => nameInput.focus(), 20);
      },
      buildFooter: (footer, close) => {
        const submitBtn = el("button", {
          type: "button",
          class: "btn-primary",
          "data-testid": "seat-add-submit",
          onClick: async () => {
            const name = nameInput.value.trim();
            if (!name) {
              toast("请填写 AI 名称", "warn");
              return;
            }
            if (submitBtn.disabled) return;
            submitBtn.disabled = true;
            for (const field of [nameInput, roleSel, identityInput]) field.disabled = true;
            const bodyIdentity = identityInput.value.trim().slice(0, BODY_IDENTITY_LIMIT);
            const request = seatAddAction(name, roleSel.value, bodyIdentity);
            const sentName = request.data.name;
            try {
              const res = await act("seat.add", request.data, request.id);
              if (!submitBtn.isConnected) return;
              close();
              if (res?.credential) {
                openModal({
                  title: `AI 席位已创建 · ${sentName}`,
                  buildBody: (b) => {
                    b.append(
                      el("div", { class: "banner-alert warn" }, "一次性接入凭证仅本次显示，也可稍后使用「配对码」一键接入。"),
                      el("pre", { class: "copy-box" }, res.credential)
                    );
                  },
                  buildFooter: (f, c2) => {
                    f.append(
                      el("button", {
                        type: "button",
                        class: "btn-primary",
                        onClick: async () => {
                          await copyText(res.credential);
                          toast("已复制凭证", "ok");
                        },
                      }, "复制凭证"),
                      el("button", { type: "button", class: "btn-ghost", onClick: c2 }, "关闭")
                    );
                  },
                });
              } else {
                toast(`已添加 AI 席位「${sentName}」`, "ok");
              }
            } catch (err) {
              if (!submitBtn.isConnected) return;
              if ([400, 403, 404, 422].includes(err.status)) {
                pending = null;
                for (const field of [nameInput, roleSel, identityInput]) field.disabled = false;
              }
              toast(err.message || "添加 AI 席位失败，可重试", "error");
              submitBtn.disabled = false;
              submitBtn.textContent = "重试创建 AI 席位";
            }
          },
        }, "创建 AI 席位");
        footer.append(
          el("button", { type: "button", class: "btn-ghost", onClick: close }, "取消"),
          submitBtn
        );
      },
    });
  }

  function openSeatManageModal(seat) {
    const view = currentView;
    const isOwner = view.owner === user?.id;
    const isKp = view.me?.role === "kp";
    const isSelf = seat.id === view.me?.id;
    const canSetRole = isOwner || (isKp && seat.owner !== view.owner);
    const isAiAdmin = seat.kind === "ai" && seat.admin === user?.id;
    const canRename = isSelf || isAiAdmin;
    const isOwnerHumanSeat = seat.kind !== "ai" && seat.owner === view.owner;
    const canRemove = Boolean(
      !view.siteArchived &&
      view.kind !== "lounge" &&
      (isOwner || (isKp && seat.role !== "kp")) &&
      !isSelf &&
      !isOwnerHumanSeat
    );

    const nameInput = el("input", { type: "text", value: seat.name || "", maxlength: "80", disabled: !canRename });
    const roleSel = el(
      "select",
      { disabled: !canSetRole },
      ["kp", "assistant", "pl", "observer"].map((r) => el("option", { value: r, selected: seat.role === r }, ROLE_LABELS[r]))
    );
    const wakeSel = el(
      "select",
      { disabled: !isAiAdmin },
      [
        { v: "mention", l: "仅被 @点名 时唤醒 (mention)" },
        { v: "free", l: "自由接话 (free)" },
        { v: "manual", l: "仅手动唤醒 (manual)" },
      ].map((o) => el("option", { value: o.v, selected: (seat.wake || "mention") === o.v }, o.l))
    );
    const hostHint = el("p", { class: "field-hint", hidden: true });
    bindHostWake(view, seat, roleSel, wakeSel, hostHint);
    const draftCheck = el("input", {
      type: "checkbox",
      checked: Boolean(seat.draft),
      disabled: !(isAiAdmin || hasPerm(view, "drafts")),
    });

    const permChecks = new Map();
    const curPerms = new Set(seat.permissions || []);
    const permGrid = el(
      "div",
      { style: { display: "grid", gridTemplateColumns: "repeat(2, 1fr)", gap: "6px" } },
      Object.entries(ASSISTANT_PERMISSIONS).map(([key, label]) => {
        const cb = el("input", { type: "checkbox", checked: curPerms.has(key) || curPerms.has("*"), disabled: !canSetRole });
        permChecks.set(key, cb);
        return el("label", { class: "checkbox-row" }, cb, label);
      })
    );

    const grants = el("div", { class: "field" }, el("span", { class: "field-label" }, "副 KP 细粒度权限"), permGrid);
    grants.hidden = roleSel.value !== "assistant";
    roleSel.addEventListener("change", () => { grants.hidden = roleSel.value !== "assistant"; });

    openModal({
      title: `管理席位 · ${seat.name}`,
      buildBody: (body) => {
        appendChildren(body, [
          el("label", { class: "field" }, el("span", { class: "field-label" }, "席位显示名"), nameInput),
          canSetRole ? el("label", { class: "field" }, el("span", { class: "field-label" }, "角色身份"), roleSel) : null,
          seat.kind === "ai"
            ? el("label", { class: "field" }, el("span", { class: "field-label" }, "AI 唤醒模式"), wakeSel, hostHint)
            : null,
          seat.kind === "ai"
            ? el("label", { class: "checkbox-row" }, draftCheck, "启用草稿模式（发言需人类审核）")
            : null,
          canSetRole ? grants : null,
        ]);
      },
      buildFooter: (footer, close) => {
        if (canRemove) {
          const removeBtn = el("button", {
            type: "button",
            class: "btn-danger",
            style: { marginRight: "auto" },
            onClick: () => runGuarded(removeBtn, async () => {
              if (!window.confirm(`确定将「${seat.name}」移出房间吗？`)) return;
              try {
                await act("seat.remove", { seat: seat.id });
                toast(`已将「${seat.name}」移出房间`, "info");
                close();
              } catch (err) {
                toast(err.message || "移出席位失败", "error");
              }
            }),
          }, "移出房间");
          footer.append(removeBtn);
        }
        const saveBtn = el("button", {
          type: "button",
          class: "btn-primary",
          onClick: () => runGuarded(saveBtn, async () => {
            const data = { seat: seat.id };
            const nextName = nameInput.value.trim();
            if (canRename && nextName && nextName !== seat.name) {
              data.name = nextName;
            }
            if (canSetRole) {
              if (roleSel.value !== seat.role) {
                data.role = roleSel.value;
              }
              if (roleSel.value === "assistant") {
                data.permissions = [...permChecks.entries()].filter(([, cb]) => cb.checked).map(([p]) => p);
                if (!data.role) data.role = "assistant";
              }
            }
            if (isAiAdmin && wakeSel.dataset.explicit === "true") {
              data.wake = wakeSel.value;
            }
            if (seat.kind === "ai" && (isAiAdmin || hasPerm(view, "drafts")) && draftCheck.checked !== Boolean(seat.draft)) {
              data.draft = draftCheck.checked;
            }
            if (Object.keys(data).length <= 1) {
              close();
              return;
            }
            try {
              await act("seat.update", data);
              toast("席位设置已保存", "ok");
              close();
            } catch (err) {
              toast(err.message || "更新席位失败", "error");
            }
          }),
        }, "保存");
        footer.append(el("button", { type: "button", class: "btn-ghost", onClick: close }, "取消"), saveBtn);
      },
    });
  }

  function openModuleModal(existing = null) {
    const nameInput = el("input", { type: "text", value: existing?.name || "", placeholder: "模组/NPC/怪物名称", maxlength: "100" });
    const kindSel = el(
      "select",
      null,
      [
        { v: "module", l: "模组资料 (module)" },
        { v: "npc", l: "NPC 模板 (npc)" },
        { v: "monster", l: "怪物模板 (monster)" },
      ].map((o) => el("option", { value: o.v, selected: (existing?.kind || "module") === o.v }, o.l))
    );
    const textInput = el("textarea", { rows: "5", value: existing?.text || "", placeholder: "模组背景、秘密线索或模板备注…" });
    const appearanceInput = el("textarea", { rows: "2", value: existing?.appearance || "", maxlength: "2000", placeholder: "公开外貌描写（投放后可见）…" });
    const coreInput = el("textarea", {
      rows: "4",
      value: formatTemplateCore(existing?.core),
      placeholder: "每行一项，格式 名称: 整数，如：\nHP: 14\nHP_MAX: 14\n力量: 65\n侦查: 50",
    });
    const archiveInput = el("textarea", {
      rows: "4",
      value: formatTemplateArchive(existing?.archive),
      placeholder: "可选，用 ## 栏目名 分隔，如：\n## 随身物品\n锈蚀的左轮手枪\n## 秘密\n其实是教会暗线",
    });
    const statusesInput = el("textarea", {
      rows: "2",
      value: formatTemplateStatuses(existing?.statuses),
      placeholder: "可选，每行：状态名,持续轮数,公开(1/0)，如：\n警觉,0,1",
    });

    const structuredWrap = el(
      "div",
      { style: { display: "flex", flexDirection: "column", gap: "10px" } },
      el("label", { class: "field" }, el("span", { class: "field-label" }, "公开外貌 (appearance)"), appearanceInput),
      el("label", { class: "field" }, el("span", { class: "field-label" }, "模板数值 (core)"), coreInput),
      el("label", { class: "field" }, el("span", { class: "field-label" }, "模板档案栏目 (archive)"), archiveInput),
      el("label", { class: "field" }, el("span", { class: "field-label" }, "初始状态 (statuses)"), statusesInput)
    );

    const syncStructured = () => {
      structuredWrap.hidden = !(kindSel.value === "npc" || kindSel.value === "monster");
    };
    kindSel.addEventListener("change", syncStructured);
    syncStructured();

    openModal({
      title: existing ? `编辑资料 · ${existing.name}` : "新建模组 / 模板",
      wide: true,
      buildBody: (body) => {
        body.append(
          el("div", { class: "form-row" },
            el("label", { class: "field" }, el("span", { class: "field-label" }, "名称"), nameInput),
            el("label", { class: "field" }, el("span", { class: "field-label" }, "类型"), kindSel)
          ),
          el("label", { class: "field" }, el("span", { class: "field-label" }, "正文 / 模板备注"), textInput),
          structuredWrap
        );
        setTimeout(() => nameInput.focus(), 20);
      },
      buildFooter: (footer, close) => {
        const saveBtn = el("button", {
          type: "button",
          class: "btn-primary",
          onClick: () => runGuarded(saveBtn, async () => {
            const name = nameInput.value.trim();
            if (!name) {
              toast("请填写名称", "warn");
              return;
            }
            const data = { name, kind: kindSel.value, text: textInput.value };
            if (existing?.id) data.id = existing.id;
            if (kindSel.value === "npc" || kindSel.value === "monster") {
              try {
                data.appearance = appearanceInput.value.trim();
                data.core = parseTemplateCore(coreInput.value);
                data.archive = parseTemplateArchive(archiveInput.value);
                data.statuses = parseTemplateStatuses(statusesInput.value);
              } catch (parseErr) {
                toast(parseErr.message, "warn");
                return;
              }
            }
            try {
              await act("module.save", data);
              toast("资料已保存", "ok");
              close();
            } catch (err) {
              toast(err.message || "保存资料失败", "error");
            }
          }),
        }, "保存");
        footer.append(el("button", { type: "button", class: "btn-ghost", onClick: close }, "取消"), saveBtn);
      },
    });
  }

  function renderSeatsSection(view) {
    const digest = JSON.stringify({
      kind: view.kind,
      owner: view.owner,
      archived: view.archived,
      siteArchived: view.siteArchived,
      me: view.me,
      seats: view.seats,
      hasBring: Boolean(onBringAgent),
      manageAgentHref: manageAgentHref || "",
    });
    if (digest === lastSeatsDigest) return;
    lastSeatsDigest = digest;

    clear(seatsHost);

    const writable = isRoomWritable(view);
    const isLounge = view.kind === "lounge";
    const isKp = view.me?.role === "kp";
    const isOwner = view.owner === user?.id;
    const canChat = hasPerm(view, "chat") && !view.siteArchived;

    // 1A. Human Seats Management
    const humanSeats = (view.seats || []).filter((s) => s.kind !== "ai");
    const humanCard = el(
      "div",
      { class: "tool-card" },
      el(
        "div",
        { class: "tool-card-head" },
        el("h3", { class: "tool-card-title" }, `👥 真人席位 (${humanSeats.length})`)
      )
    );
    if (!humanSeats.length) {
      humanCard.append(el("div", { class: "field-hint" }, "暂无真人席位。"));
    } else {
      for (const s of humanSeats) {
        const isSelf = s.id === view.me?.id;
        const isRoomOwner = s.owner === view.owner;
        const canManage = !view.siteArchived && (isSelf || isOwner || (isKp && !isRoomOwner));
        humanCard.append(
          el(
            "div",
            { class: "archive-item" },
            el(
              "div",
              { class: "tool-card-head" },
              el(
                "div",
                { style: { display: "flex", alignItems: "center", gap: "7px", minWidth: "0", flexWrap: "wrap" } },
                createAvatarNode({
                  url: s.avatar || null,
                  name: s.name,
                  fallbackText: s.name,
                  kind: "human",
                  size: "xs",
                }),
                el("strong", { class: "truncate", style: { fontSize: "13px" } }, s.name),
                el("span", { class: "badge" }, ROLE_LABELS[s.role] || s.role),
                isRoomOwner ? el("span", { class: "badge badge-accent" }, "房主") : null,
                isSelf ? el("span", { class: "badge badge-ok" }, "我") : null
              ),
              el(
                "div",
                { style: { display: "flex", gap: "5px", alignItems: "center", flexWrap: "wrap" } },
                isSelf && !view.siteArchived
                  ? el("button", {
                      type: "button",
                      class: "btn-xs btn-soft",
                      "data-testid": "studio-self-avatar-btn",
                      onClick: (event) => {
                        activeDialog = openAvatarDialog({
                          title: "我的头像",
                          subtitle: "更改后立即应用于你在本团的新消息与大厅个人资料（历史消息快照不变）。",
                          currentUrl: s.avatar || null,
                          fallbackText: s.name,
                          kind: "human",
                          variant,
                          triggerEl: event.currentTarget,
                          onAuthInvalid,
                          onUpload: (file, { requestId }) => media.uploadMyAvatar(file, { requestId }),
                          onReset: () => media.deleteMyAvatar(),
                          onSaved: (res, { action }) => {
                            if (user) {
                              user.avatar = res?.user ? (res.user.avatar ?? null) : (res?.avatar ?? null);
                            }
                            toast(action === "reset" ? "已恢复默认头像" : "已更新我的头像", "ok");
                            onRefreshView?.();
                          },
                        });
                      },
                    }, s.avatar ? "更换头像" : "设置头像")
                  : null,
                canManage
                  ? el("button", { type: "button", class: "btn-xs", onClick: () => openSeatManageModal(s) }, isSelf && !(isKp || isOwner) ? "改名" : "管理")
                  : null
              )
            )
          )
        );
      }
    }
    seatsHost.append(humanCard);

    // 1B. AI Seats & Onboarding Card
    const aiSeats = (view.seats || []).filter((s) => s.kind === "ai");
    const aiCard = el(
      "div",
      { class: "tool-card" },
      el(
        "div",
        { class: "tool-card-head" },
        el("h3", { class: "tool-card-title" }, `✦ AI 席位管理 (${aiSeats.length})`),
        el(
          "div",
          { style: { display: "flex", gap: "5px", flexWrap: "wrap" } },
          writable && view.me?.role !== "observer" && onBringAgent
            ? el("button", { type: "button", class: "btn-xs btn-primary", onClick: onBringAgent }, "带 AI 入桌")
            : null,
          writable && view.me?.role !== "observer"
            ? el("button", { type: "button", class: "btn-xs btn-soft", onClick: openAddAiSeatModal }, onBringAgent ? "+ 仅本桌 AI" : "+ 添加 AI")
            : null,
          isLounge && manageAgentHref
            ? el("a", { href: manageAgentHref, target: "_blank", rel: "noopener", class: "btn btn-xs btn-soft" }, "管理我的 AI")
            : null
        )
      )
    );

    if (!aiSeats.length) {
      const emptyHint = isLounge
        ? "公共闲聊室的 AI 席位统一在大厅「我的 AI」中登记并派往「团友闲聊」。"
        : writable && view.me?.role !== "observer"
          ? "推荐在大厅的「我的 AI」登记并连接，再带 AI 入桌。旧式席位仅用于本桌。"
          : "当前房间暂无 AI 席位。";
      aiCard.append(el("div", { class: "field-hint" }, emptyHint));
    } else {
      for (const s of aiSeats) {
        const isAiAdmin = s.admin === user?.id;
        const meta = getSeatStatusMeta(s);
        const wakeBtn = (canChat || isAiAdmin) && s.status !== "standby" && !view.siteArchived
          ? el("button", {
              type: "button",
              class: "btn-xs btn-soft",
              onClick: () => wakeAiSeat(s, wakeBtn),
            }, "唤醒")
          : null;

        aiCard.append(
          el(
            "div",
            { class: "archive-item" },
            el(
              "div",
              { class: "tool-card-head" },
              el(
                "div",
                { style: { display: "flex", alignItems: "center", gap: "7px", minWidth: "0" } },
                el("span", { class: `agent-status-dot${meta.dotClass ? ` ${meta.dotClass}` : ""}`, title: meta.title }),
                createAvatarNode({
                  url: s.avatar || null,
                  name: s.name,
                  fallbackText: s.name,
                  kind: "ai",
                  size: "xs",
                }),
                el("strong", { class: "truncate", style: { fontSize: "13px" } }, s.name),
                el("span", { class: "badge" }, ROLE_LABELS[s.role] || s.role)
              ),
              el("span", { class: `badge ${meta.badgeClass}`, title: meta.title }, meta.label)
            ),
            meta.reason
              ? el("div", { class: "field-hint text-danger" }, `异常信息：${meta.reason}`)
              : null,
            el(
              "div",
              { style: { display: "flex", flexWrap: "wrap", gap: "5px" } },
              wakeBtn,
              (isKp || isOwner || isAiAdmin) && !view.siteArchived
                ? el("button", { type: "button", class: "btn-xs", onClick: () => openSeatManageModal(s) }, "设置")
                : null,
              isAiAdmin && !view.siteArchived
                ? el("button", {
                    type: "button",
                    class: "btn-xs btn-soft",
                    "data-testid": `studio-ai-avatar-btn-${s.id}`,
                    onClick: (event) => {
                      activeDialog = openAvatarDialog({
                        title: `AI 头像 · ${s.name}`,
                        subtitle: s.agentId
                          ? "更改后将在大厅「我的 AI」及该 AI 入桌后的新消息中生效（历史消息快照不变）。"
                          : "为本桌旧式 AI 席位设置独立头像。",
                        currentUrl: s.avatar || null,
                        fallbackText: s.name,
                        kind: "ai",
                        variant,
                        triggerEl: event.currentTarget,
                        onAuthInvalid,
                        onUpload: (file, { requestId }) =>
                          s.agentId
                            ? media.uploadAgentAvatar(s.agentId, file, { requestId })
                            : media.uploadSeatAvatar(roomId, s.id, file, { requestId }),
                        onReset: () =>
                          s.agentId
                            ? media.deleteAgentAvatar(s.agentId)
                            : media.deleteSeatAvatar(roomId, s.id),
                        onSaved: (_res, { action }) => {
                          toast(action === "reset" ? "已恢复 AI 默认头像" : "已更新 AI 头像", "ok");
                          onRefreshView?.();
                        },
                      });
                    },
                  }, s.avatar ? "更换头像" : "设置头像")
                : null,
              isAiAdmin && !s.agentId
                ? el("button", {
                    type: "button",
                    class: "btn-xs",
                    onClick: (event) => pairLegacySeat(s, event.currentTarget),
                  }, "配对码")
                : null,
              isAiAdmin && s.agentId
                ? manageAgentHref
                  ? el("a", { href: manageAgentHref, target: "_blank", rel: "noopener", class: "btn btn-xs" }, "管理我的 AI")
                  : el("span", { class: "field-hint" }, "在大厅「我的 AI」管理连接")
                : null,
              isAiAdmin && !s.agentId
                ? el("button", {
                    type: "button",
                    class: "btn-xs btn-ghost",
                    onClick: async () => {
                      await copyText(buildWakeInstructions(s.name));
                      toast("已复制点名唤醒配置文案", "ok");
                    },
                  }, "点名唤醒指引")
                : null
            )
          )
        );
      }
    }
    seatsHost.append(aiCard);
  }

  const archiveEntry = createLibraryEntry("btn-xs btn-soft");
  function renderModulesSection(view) {
    const archiveKey = archiveEntry.sync(view, view.me);
    const writable = isRoomWritable(view);
    const isLounge = view.kind === "lounge";
    const canModules = hasPerm(view, "modules") && writable;
    const canCards = hasPerm(view, "cards") && writable;
    const canCombat = hasPerm(view, "combat") && writable;
    const canNpc = (hasPerm(view, "npc") || hasPerm(view, "combat")) && writable && !isLounge;
    const modules = view.modules || [];
    const npcIdentities = normalizeNpcIdentities(view);

    const digest = JSON.stringify({ archiveKey, modules, npcIdentities, canModules, canCards, canCombat, canNpc });
    if (digest === lastModulesDigest) return;
    lastModulesDigest = digest;

    clear(modulesHost);
    if (!canModules && !modules.length && !canNpc) return;

    const openNpcMgr = (triggerEl) => {
      const handle = openNpcManagerDialog({
        roomId: roomId || view.id || "",
        npcs: normalizeNpcIdentities(currentView || view),
        canManage: canNpc,
        canManageCards: canCards,
        client: media,
        variant,
        triggerEl,
        onAuthInvalid,
        onSaveNpc: (payload) => act("npc.save", payload),
        onDeleteNpc: (npc) => act("npc.delete", { id: npc.id }),
        onChanged: () => onRefreshView?.(),
      });
      activeDialog = handle?.dialog || null;
    };

    const headButtons = el("div", { style: { display: "flex", gap: "5px", flexWrap: "wrap" } });
    if (canNpc) {
      headButtons.append(
        el("button", {
          type: "button",
          class: "btn-xs btn-soft",
          "data-testid": "studio-npc-avatars-btn",
          onClick: (e) => openNpcMgr(e.currentTarget),
        }, "管理 NPC 头像")
      );
    }
    if (canModules) {
      headButtons.append(
        el("button", { type: "button", class: "btn-xs btn-soft", onClick: () => openModuleModal(null) }, "+ 新建")
      );
    }

    const modCard = el(
      "div",
      { class: "tool-card" },
      el(
        "div",
        { class: "tool-card-head" },
        el("h3", { class: "tool-card-title" }, `📜 模组与 NPC (${modules.length})`),
        headButtons.childNodes.length ? headButtons : null
      )
    );
    if (archiveKey) modCard.append(archiveEntry.button);
    if (!modules.length) {
      modCard.append(el("div", { class: "field-hint" }, "尚未手动录入模组或 NPC 模板。点击上方「管理 NPC 头像」可直接创建 NPC 身份并配置头像。"));
    } else {
      for (const m of modules) {
        const isNpcModule = m.kind === "npc" || m.kind === "monster";
        const matchedNpc = isNpcModule ? moduleNpc(npcIdentities, m) : null;
        const npcAvatarBtn = (canNpc && isNpcModule && (!matchedNpc?.cardId || canCards))
          ? el("button", {
              type: "button",
              class: "btn-xs btn-soft",
              "data-testid": "studio-module-npc-avatar-btn",
              onClick: (event) => {
                const rid = roomId || currentView?.id || "";
                let resolvedNpcId = matchedNpc?.id || "";
                const ensureNpcId = async () => {
                  if (isPersistedNpcId(resolvedNpcId)) return resolvedNpcId;
                  const saved = await act("npc.save", { name: m.name, moduleId: m.id });
                  const createdId = saved?.id || saved?.npc?.id || "";
                  if (!isPersistedNpcId(createdId)) throw new Error("服务端未返回有效 NPC 身份 ID");
                  resolvedNpcId = createdId;
                  return createdId;
                };
                activeDialog = openAvatarDialog({
                  title: `NPC 头像 · ${m.name}`,
                  subtitle: "设置后将在扮演发言与 NPC 列表中生效，不影响历史消息快照。",
                  currentUrl: matchedNpc?.avatar || null,
                  fallbackText: m.name,
                  kind: "npc",
                  variant,
                  triggerEl: event.currentTarget,
                  onAuthInvalid,
                  onUpload: async (file, { requestId }) => {
                    const id = await ensureNpcId();
                    return media.uploadNpcAvatar(rid, id, file, { requestId });
                  },
                  onReset: async () => {
                    const id = await ensureNpcId();
                    return media.deleteNpcAvatar(rid, id);
                  },
                  onSaved: (_res, { action }) => {
                    toast(action === "reset" ? "已恢复 NPC 默认头像" : "已更新 NPC 头像", "ok");
                    onRefreshView?.();
                  },
                });
              },
            }, matchedNpc?.avatar ? "更换头像" : "设置头像")
          : null;

        const spawnBtn = (canModules && canCards && isNpcModule)
          ? el("button", {
              type: "button",
              class: "btn-xs btn-soft",
              onClick: () => runGuarded(spawnBtn, async () => {
                try {
                  await act("game.spawn_template", { template: m.id, initiative: canCombat });
                  toast(`已从模板「${m.name}」投放角色`, "ok");
                } catch (err) {
                  toast(err.message || "投放失败", "error");
                }
              }),
            }, "投放至战役")
          : null;

        const delBtn = canModules
          ? el("button", {
              type: "button",
              class: "btn-xs btn-danger",
              onClick: () => runGuarded(delBtn, async () => {
                if (!window.confirm(`确定删除资料「${m.name}」吗？`)) return;
                try {
                  await act("module.delete", { id: m.id });
                  toast("资料已删除", "info");
                } catch (e) {
                  toast(e.message || "删除失败", "error");
                }
              }),
            }, "删除")
          : null;

        const statSummary = isNpcModule && m.core && Object.keys(m.core).length
          ? `数值：${Object.entries(m.core).slice(0, 6).map(([k, v]) => `${k} ${v}`).join(" · ")}${Object.keys(m.core).length > 6 ? "…" : ""}`
          : "";

        modCard.append(
          el(
            "div",
            { class: "archive-item" },
            el(
              "div",
              { class: "tool-card-head" },
              el(
                "div",
                { style: { display: "flex", alignItems: "center", gap: "8px", minWidth: "0" } },
                isNpcModule
                  ? createAvatarNode({
                      url: matchedNpc?.avatar || null,
                      name: m.name,
                      fallbackText: m.name,
                      kind: "npc",
                      size: "sm",
                    })
                  : null,
                el("strong", { style: { fontSize: "12.5px" } }, m.name)
              ),
              el("span", { class: "badge" }, m.kind || "module")
            ),
            statSummary ? el("div", { class: "field-hint font-mono" }, statSummary) : null,
            m.text ? el("div", { class: "archive-item-body" }, m.text.slice(0, 260) + (m.text.length > 260 ? "…" : "")) : null,
            el(
              "div",
              { style: { display: "flex", gap: "5px", flexWrap: "wrap" } },
              canModules ? el("button", { type: "button", class: "btn-xs", onClick: () => openModuleModal(m) }, "查看/编辑") : null,
              npcAvatarBtn,
              spawnBtn,
              delBtn
            )
          )
        );
      }
    }
    modulesHost.append(modCard);
  }

  function renderSettingsSection(view, force = false) {
    const rs = normalizeRuleset(view);
    const isKp = view.me?.role === "kp";
    const isOwner = view.owner === user?.id;
    const s = view.settings || {};

    const replyHint = playerReplyHint(view);
    const digest = JSON.stringify({ rs, isKp, isOwner, siteArchived: view.siteArchived, settings: s, replyHint });
    if (!force && digest === lastSettingsDigest) return;
    if (!force && settingsDirty && settingsHost.childNodes.length) {
      if (settingsRemoteNotice) settingsRemoteNotice.hidden = false;
      return;
    }
    lastSettingsDigest = digest;
    settingsDirty = false;
    settingsRemoteNotice = null;

    clear(settingsHost);
    if (!(isKp || isOwner) || view.siteArchived) return;

    const markDirty = () => { settingsDirty = true; };

    const rulesetSel = el(
      "select",
      { disabled: !isKp, "data-testid": "settings-ruleset-select", onChange: markDirty },
      RULESET_LIST.map((r) => el("option", { value: r.id, selected: r.id === rs }, r.label))
    );
    const ruleInput = el("input", { type: "text", value: s.rule || "", disabled: !isKp, maxlength: "48", onInput: markDirty });
    const listenSel = el(
      "select",
      { disabled: !isKp, onChange: markDirty },
      [
        { v: "off", l: "关闭监听 (off)" },
        { v: "read", l: "只读旁听 (read)" },
        { v: "intervene", l: "允许介入 (intervene)" },
      ].map((o) => el("option", { value: o.v, selected: s.listen === o.v }, o.l))
    );
    const teamHpSel = el(
      "select",
      { disabled: !isKp, onChange: markDirty },
      [
        { v: "fuzzy", l: "模糊伤势描述 (fuzzy)" },
        { v: "exact", l: "精确数值 (exact)" },
      ].map((o) => el("option", { value: o.v, selected: s.teamHP === o.v }, o.l))
    );
    const dndDcInput = el("input", { type: "number", value: String(s.dndDC ?? 10), min: "1", max: "40", disabled: !isKp, "data-testid": "settings-dnd-dc", onInput: markDirty });
    const publicLimitInput = el("input", { type: "number", value: String(s.publicLimit ?? (view.kind === "lounge" ? 3 : 4)), min: "0", max: "100", disabled: !isKp, onInput: markDirty });
    const privateLimitInput = el("input", { type: "number", value: String(s.privateLimit ?? 3), min: "0", max: "100", disabled: !isKp, onInput: markDirty });
    const frozenCheck = el("input", { type: "checkbox", checked: Boolean(s.frozen), onChange: markDirty });
    const cardAppCheck = el("input", { type: "checkbox", checked: Boolean(s.cardApproval), disabled: !isKp, onChange: markDirty });
    const mapAppCheck = el("input", { type: "checkbox", checked: Boolean(s.map_move_approval), disabled: !isKp, onChange: markDirty });

    settingsRemoteNotice = el(
      "div",
      { class: "banner-alert warn", hidden: true },
      el("span", null, "房间设置已由他人更新，当前保留你的未保存修改。"),
      el("button", {
        type: "button",
        class: "btn-xs",
        onClick: () => {
          settingsDirty = false;
          if (currentView) renderSettingsSection(currentView, true);
        },
      }, "放弃并同步")
    );

    const saveBtn = el("button", {
      type: "button",
      class: "btn-soft btn-sm",
      onClick: () => runGuarded(saveBtn, async () => {
        const payload = { frozen: frozenCheck.checked };
        if (isKp) {
          payload.ruleset = rulesetSel.value;
          if (ruleInput.value.trim()) payload.rule = ruleInput.value.trim();
          payload.listen = listenSel.value;
          payload.teamHP = teamHpSel.value;
          payload.cardApproval = cardAppCheck.checked;
          payload.map_move_approval = mapAppCheck.checked;
          payload.publicLimit = Math.max(0, Math.min(100, Math.round(Number(publicLimitInput.value || 0))));
          payload.privateLimit = Math.max(0, Math.min(100, Math.round(Number(privateLimitInput.value || 0))));
          if (rs !== "coc" || rulesetSel.value !== "coc") {
            payload.dndDC = Math.max(1, Math.min(40, Math.round(Number(dndDcInput.value || 10))));
          }
        }
        try {
          await act("room.settings", payload);
          settingsDirty = false;
          if (settingsRemoteNotice) settingsRemoteNotice.hidden = true;
          toast("房间设置已保存", "ok");
        } catch (err) {
          toast(err.message || "保存设置失败", "error");
        }
      }),
    }, "保存团务设置");

    settingsHost.append(
      el(
        "div",
        { class: "tool-card", "data-testid": "studio-settings-card" },
        el("h3", { class: "tool-card-title" }, "⚙ 房间规则与团务设置"),
        settingsRemoteNotice,
        isKp ? el("label", { class: "field" }, el("span", { class: "field-label" }, "规则体系"), rulesetSel) : null,
        isKp ? el("label", { class: "field" }, el("span", { class: "field-label" }, "规则名称标注"), ruleInput) : null,
        (isKp && rs !== "coc")
          ? el("label", { class: "field" }, el("span", { class: "field-label" }, "D&D 默认难度 DC (1-40)"), dndDcInput)
          : null,
        isKp
          ? el("div", { class: "form-row" },
              el("label", { class: "field" }, el("span", { class: "field-label" }, "私聊监听"), listenSel),
              el("label", { class: "field" }, el("span", { class: "field-label" }, "队友生命显示"), teamHpSel)
            )
          : null,
        isKp
          ? el("div", { class: "form-row" },
              el("label", { class: "field" }, el("span", { class: "field-label" }, view.kind === "lounge" ? "公开 AI 连发上限" : "其他公频连发上限"), publicLimitInput),
              el("label", { class: "field" }, el("span", { class: "field-label" }, "私聊 AI 连发上限"), privateLimitInput)
            )
          : null,
        isKp && view.kind !== "lounge"
          ? el("p", { class: "field-hint" }, replyHint)
          : null,
        el("label", { class: "checkbox-row" }, frozenCheck, "冻结全部 AI 响应 (frozen)"),
        isKp ? el("label", { class: "checkbox-row" }, cardAppCheck, "玩家改卡需主持审批") : null,
        isKp ? el("label", { class: "checkbox-row" }, mapAppCheck, "地图棋子移动需审批") : null,
        saveBtn
      )
    );
  }

  function renderAudioSection(view) {
    const canChat = hasPerm(view, "chat") && !view.siteArchived;
    const audio = view.audio || {};
    const localState = audioControl ? audioControl.getState() : null;
    const digest = JSON.stringify({ canChat, audio, localState });
    if (digest === lastAudioDigest) return;
    lastAudioDigest = digest;

    clear(audioHost);
    if (!canChat && !audio.track && !audioControl) return;

    const card = el("div", { class: "tool-card" }, el("h3", { class: "tool-card-title" }, "♪ 房间氛围音频"));

    if (audio.track) {
      const togglePlayBtn = canChat
        ? el("button", {
            type: "button",
            class: "btn-xs",
            onClick: () => runGuarded(togglePlayBtn, () =>
              act("audio.set", {
                track: audio.track,
                playing: !audio.playing,
                position: audio.position || 0,
                volume: audio.volume ?? 0.5,
              }).catch((e) => toast(e.message, "error"))
            ),
          }, audio.playing ? "暂停" : "播放")
        : null;

      const clearTrackBtn = canChat
        ? el("button", {
            type: "button",
            class: "btn-xs btn-danger",
            onClick: () => runGuarded(clearTrackBtn, () =>
              act("audio.set", { track: "" }).catch((e) => toast(e.message, "error"))
            ),
          }, "清除音轨")
        : null;

      card.append(
        el(
          "div",
          { style: { display: "flex", gap: "6px", flexWrap: "wrap", alignItems: "center" } },
          el("span", { class: "badge badge-ok" }, audio.playing ? "正在播放" : "已暂停"),
          togglePlayBtn,
          clearTrackBtn
        )
      );

      if (canChat) {
        const roomVolPct = Math.round(Math.max(0, Math.min(1, Number(audio.volume ?? 0.5))) * 100);
        const volValueSpan = el("span", { class: "font-mono field-hint" }, `${roomVolPct}%`);
        const roomVolSlider = el("input", {
          type: "range",
          min: "0",
          max: "100",
          step: "5",
          value: String(roomVolPct),
          "aria-label": "全房广播音量",
          style: { flex: "1" },
          onInput: () => { volValueSpan.textContent = `${roomVolSlider.value}%`; },
          onChange: async () => {
            try {
              await act("audio.set", {
                track: audio.track,
                playing: Boolean(audio.playing),
                position: audio.position || 0,
                volume: Number(roomVolSlider.value) / 100,
              });
            } catch (err) {
              toast(err.message || "调整音量失败", "error");
            }
          },
        });
        card.append(
          el(
            "label",
            { class: "field" },
            el("span", { class: "field-label" }, "全房广播音量", volValueSpan),
            roomVolSlider
          )
        );
      }
    } else {
      card.append(el("span", { class: "field-hint" }, "当前无背景音轨"));
    }

    // Local Player Mute / Volume Control (available for ALL players!)
    if (audioControl) {
      const st = audioControl.getState();
      const localVolPct = Math.round(Math.max(0, Math.min(1, Number(st.volume ?? 1))) * 100);
      const localPctLabel = el("span", { class: "font-mono field-hint" }, st.muted ? "已静音" : `${localVolPct}%`);
      const muteBtn = el("button", {
        type: "button",
        class: `btn-xs${st.muted ? " btn-danger" : ""}`,
        onClick: () => {
          const cur = audioControl.getState();
          audioControl.setMuted(!cur.muted);
          lastAudioDigest = "";
          if (currentView) renderAudioSection(currentView);
        },
      }, st.muted ? "取消本地静音" : "本地静音");
      const localSlider = el("input", {
        type: "range",
        min: "0",
        max: "100",
        step: "5",
        value: String(localVolPct),
        disabled: st.muted,
        "aria-label": "我的本地收听音量",
        style: { flex: "1" },
        onInput: () => {
          const nextVol = Number(localSlider.value) / 100;
          localPctLabel.textContent = `${localSlider.value}%`;
          audioControl.setVolume(nextVol);
        },
      });
      card.append(
        el(
          "div",
          { class: "archive-item" },
          el(
            "div",
            { class: "tool-card-head" },
            el("span", { class: "field-label" }, "个人本地收听音量"),
            el("div", { style: { display: "flex", alignItems: "center", gap: "6px" } }, localPctLabel, muteBtn)
          ),
          localSlider
        )
      );
    }

    if (canChat) {
      const bindAudioUpload = (inputEl, op, successMsg) => {
        inputEl.addEventListener("change", () => {
          const file = inputEl.files?.[0];
          if (!file) return;
          if (file.size > 3 * 1024 * 1024) {
            toast("音频文件不能超过 3 MiB", "error");
            inputEl.value = "";
            return;
          }
          const reader = new FileReader();
          inputEl.disabled = true;
          reader.onerror = () => {
            inputEl.disabled = false;
            inputEl.value = "";
            toast("读取音频文件失败", "error");
          };
          reader.onload = async () => {
            try {
              const payload = op === "audio.set"
                ? { track: String(reader.result || ""), playing: true, position: 0, volume: audio.volume ?? 0.5 }
                : { track: String(reader.result || "") };
              await act(op, payload);
              toast(successMsg, "ok");
            } catch (err) {
              toast(err.message || "音频上传失败", "error");
            } finally {
              inputEl.disabled = false;
              inputEl.value = "";
            }
          };
          reader.readAsDataURL(file);
        });
      };

      const uploadBgmInput = el("input", { type: "file", accept: "audio/*", style: { fontSize: "12px" } });
      bindAudioUpload(uploadBgmInput, "audio.set", "已上传并播放房间背景音轨");

      const uploadSfxInput = el("input", { type: "file", accept: "audio/*", style: { fontSize: "12px" } });
      bindAudioUpload(uploadSfxInput, "audio.effect", "已向全房播报一次性音效");

      card.append(
        el("label", { class: "field" }, el("span", { class: "field-label" }, "上传背景音乐 BGM（≤ 3 MiB）"), uploadBgmInput),
        el("label", { class: "field" }, el("span", { class: "field-label" }, "触发一次性音效 SFX（≤ 3 MiB）"), uploadSfxInput)
      );
    }

    audioHost.append(card);
  }

  function renderExportSection(view) {
    const isKp = view.me?.role === "kp";
    const isOwner = view.owner === user?.id;
    const digest = JSON.stringify({
      isKp,
      isOwner,
      kind: view.kind,
      archived: view.archived,
      siteArchived: view.siteArchived,
      meKind: view.me?.kind,
    });
    if (digest === lastExportDigest) return;
    lastExportDigest = digest;

    clear(exportHost);
    const archiveBtn = (isKp || isOwner) && view.kind !== "lounge" && !view.siteArchived
      ? el("button", {
          type: "button",
          class: `btn-sm ${view.archived ? "btn-soft" : "btn-danger"}`,
          onClick: () => runGuarded(archiveBtn, async () => {
            const nextArchived = !view.archived;
            if (nextArchived && !window.confirm("确定结团封存本战役吗？结团后场内频道与规则操作将关闭。")) return;
            try {
              await act("room.archive", { archived: nextArchived });
              toast(nextArchived ? "战役已结团封存" : "战役已恢复进行", "ok");
            } catch (err) {
              toast(err.message || "操作失败", "error");
            }
          }),
        }, view.archived ? "恢复战役" : "结团封存")
      : null;

    const leaveBtn = !isOwner && view.kind !== "lounge" && !view.siteArchived && view.me?.kind !== "ai"
      ? el("button", {
          type: "button",
          class: "btn-sm btn-danger",
          "data-testid": "studio-leave-room",
          onClick: () => runGuarded(leaveBtn, async () => {
            if (!window.confirm("确定退出该房间吗？退出后需重新凭邀请码加入。")) return;
            try {
              await act("room.leave", {});
              if (typeof onLeaveRoom === "function") {
                await onLeaveRoom();
              }
              toast("已退出房间", "info");
            } catch (err) {
              toast(err.message || "退出房间失败", "error");
            }
          }),
        }, "退出房间")
      : null;

    exportHost.append(
      el(
        "div",
        { class: "tool-card" },
        el("h3", { class: "tool-card-title" }, "📥 战报导出与结团"),
        el(
          "div",
          { style: { display: "flex", flexWrap: "wrap", gap: "6px" } },
          el("a", { class: "btn btn-sm", href: api.exportUrl(roomId, "full"), download: "byoh-transcript.html" }, "完整战报 HTML"),
          el("a", { class: "btn btn-sm", href: api.exportUrl(roomId, "story"), download: "byoh-story.html" }, "纯故事版 HTML"),
          archiveBtn,
          leaveBtn
        )
      )
    );
  }

  if (audioControl && typeof audioControl.onChange === "function") {
    audioControl.onChange(() => {
      if (currentView) {
        lastAudioDigest = "";
        renderAudioSection(currentView);
      }
    });
  }

  function renderBackdropSection(view) {
    const bg = normalizeDesktopBackground(view.desktopBackground);
    const digest = JSON.stringify({ siteArchived: view.siteArchived, bg });
    if (digest === lastBackdropDigest) return;
    lastBackdropDigest = digest;

    clear(backdropHost);
    if (view.siteArchived) return;

    const statusLabel =
      bg.effective.source === "personal"
        ? "当前生效：我的本团背景"
        : bg.effective.source === "room"
          ? "当前生效：全团共享背景"
          : "当前生效：默认纯色桌面";

    backdropHost.append(
      el(
        "div",
        { class: "tool-card" },
        el(
          "div",
          { class: "tool-card-head" },
          el("h3", { class: "tool-card-title" }, "🖼 本团桌面背景"),
          el("button", {
            type: "button",
            class: "btn-xs btn-soft",
            "data-testid": "studio-backdrop-btn",
            onClick: (event) => {
              if (typeof onOpenBackdrop === "function") {
                onOpenBackdrop(event.currentTarget);
                return;
              }
              const rid = roomId || currentView?.id || "";
              activeDialog = openBackdropDialog({
                roomName: currentView?.name || "当前战役",
                desktopBackground: currentView?.desktopBackground,
                variant,
                triggerEl: event.currentTarget,
                onAuthInvalid,
                onUpload: (file, opts) => media.uploadRoomBackground(rid, file, opts),
                onReset: (opts) => media.resetRoomBackground(rid, opts),
                onChanged: () => onRefreshView?.(),
              });
            },
          }, "设置桌面背景")
        ),
        el("div", { class: "field-hint" }, `${statusLabel}。仅影响当前战役聊天桌面，绝不影响战术地图或迷雾。`)
      )
    );
  }

  return {
    el: root,
    newModule() {
      if (isRoomWritable(currentView) && hasPerm(currentView, "modules")) openModuleModal(null);
    },
    update(view) {
      currentView = view;
      if (!view) return;
      renderSeatsSection(view);
      renderModulesSection(view);
      renderSettingsSection(view);
      renderBackdropSection(view);
      renderAudioSection(view);
      renderExportSection(view);
    },
    destroy() {
      archiveEntry.destroy();
      if (activeDialog?.open) {
        try { activeDialog.close(); } catch {}
      }
      activeDialog = null;
    },
  };
}
