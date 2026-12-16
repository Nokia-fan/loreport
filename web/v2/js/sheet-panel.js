/**
 * Loreport V2 — Ruleset-Adaptive Character Sheet Panel
 * - coc: HP / SAN / MP / LUCK vital gauges + skill half/fifth thresholds + investigator archive
 * - dnd: HP / Spell Slots vitals + D&D 6-ability modifiers + spells/gear archive (zero SAN/LUCK clutter)
 * - custom: all resource trackers + custom resource-key mapping
 */

import { hasPerm, isRoomWritable, normalizeRuleset } from "./contract.js";
import { clear, el, openModal, toast, uid } from "./dom.js";
import { describeVaultImportChange, replacedCardEdits, resolvePendingCardTitle } from "/character-vault.js";
import { openImportFromVaultDialog } from "/character-vault-ui.js";
import { createMediaClient, normalizeNpcIdentities } from "/media-shared.js";
import { createAvatarNode, openAvatarDialog } from "/media-ui.js";

const COC_VITALS = [
  { res: "hp", label: "HP 体力", cls: "hp", aliases: ["HP", "生命", "体力"], maxAliases: ["HP_MAX", "HP上限", "最大HP", "HPMax", "MAXHP"] },
  { res: "san", label: "SAN 理智", cls: "san", aliases: ["SAN", "理智", "理智值"], maxAliases: ["SAN上限", "最大SAN", "SANMax", "MAXSAN"] },
  { res: "mp", label: "MP 魔法", cls: "mp", aliases: ["MP", "魔法", "魔力"], maxAliases: ["MP上限", "最大MP", "MPMax", "MAXMP"] },
  { res: "luck", label: "幸运 LUCK", cls: "luck", aliases: ["幸运", "LUCK", "运气"], maxAliases: [] },
];

const DND_VITALS = [
  { res: "hp", label: "HP 生命", cls: "hp", aliases: ["HP", "生命", "生命值"], maxAliases: ["HP_MAX", "HP上限", "最大HP", "HPMax", "MAXHP"] },
  { res: "slots", label: "法术位", cls: "slots", aliases: ["法术位", "SLOTS", "环位"], maxAliases: ["法术位上限", "最大法术位"] },
];

const CUSTOM_VITALS = [
  ...COC_VITALS,
  { res: "ammo", label: "弹药", cls: "luck", aliases: ["弹药", "AMMO"], maxAliases: [] },
  { res: "slots", label: "法术位", cls: "slots", aliases: ["法术位", "SLOTS"], maxAliases: [] },
];

const DND_CORE_SIX = new Set(["str", "dex", "con", "int", "wis", "cha", "力量", "敏捷", "体质", "智力", "感知", "魅力"]);

function findCoreKey(card, resName, aliases) {
  const core = card?.core || {};
  const mapped = card?.resources?.[resName];
  if (mapped && core[mapped] !== undefined) return mapped;
  for (const alias of aliases) {
    const found = Object.keys(core).find((k) => k.toLowerCase() === alias.toLowerCase());
    if (found) return found;
  }
  return aliases[0];
}

function findCoreMax(card, maxAliases) {
  const core = card?.core || {};
  for (const alias of maxAliases) {
    const found = Object.keys(core).find((k) => k.toLowerCase() === alias.toLowerCase());
    if (found && Number(core[found]) > 0) return Number(core[found]);
  }
  return null;
}

function isPendingApproval(res, view) {
  if (res?.status === "pending" || res?.pending === true || (Array.isArray(res?.pending) && res.pending.length > 0)) {
    return true;
  }
  if (res?.status === "applied" || res?.deleted) return false;
  return Boolean(view?.settings?.cardApproval && !hasPerm(view, "cards"));
}

function describeCardChange(change) {
  if (!change || typeof change !== "object") return "角色卡变更";
  const vaultDesc = describeVaultImportChange(change);
  if (vaultDesc) return vaultDesc;
  const kind = change.kind;
  if (kind === "st_batch") {
    const entries = Array.isArray(change.entries) ? change.entries : [];
    const sample = entries.slice(0, 4).map((e) => `${e?.key ?? ""}=${e?.value ?? ""}`).join("、");
    const more = entries.length > 4 ? "…" : "";
    return `批量录卡（${entries.length} 项${sample ? `：${sample}${more}` : ""}）`;
  }
  if (kind === "core") {
    const key = change.key || "数值";
    if (change.action === "delta") {
      const n = Number(change.value || 0);
      return `数值 ${key} ${n >= 0 ? "+" : ""}${n}`;
    }
    if (change.action === "half") return `数值 ${key} 减半`;
    return `数值 ${key} = ${change.value ?? ""}`;
  }
  if (kind === "archive") {
    if (change.remove === true) {
      return `删除栏目「${change.key || ""}」`;
    }
    const raw = String(change.value ?? "").replace(/\s+/g, " ").trim();
    const preview = raw.length > 42 ? `${raw.slice(0, 42)}…` : raw;
    return `栏目「${change.key || ""}」${preview ? `：${preview}` : "（清空）"}`;
  }
  if (kind === "archive_sync") {
    const count = change.archive && typeof change.archive === "object" ? Object.keys(change.archive).length : 0;
    return `同步完整档案（${count} 个栏目）`;
  }
  if (kind === "card_rename") {
    const nextName = change.name ?? change.to ?? "";
    return nextName ? `重命名角色卡 → ${nextName}` : "重命名角色卡";
  }
  if (kind === "card_delete") {
    return "删除角色卡";
  }
  if (kind === "status") {
    if (change.remove) return `移除状态「${change.name || ""}」`;
    const rounds = Number(change.rounds || 0);
    return `添加状态「${change.name || ""}」${rounds > 0 ? `（${rounds} 轮）` : "（持续）"}${change.public ? " · 公开" : ""}`;
  }
  if (kind === "appearance") {
    const raw = String(change.value ?? "").replace(/\s+/g, " ").trim();
    return `更新外貌：${raw.length > 42 ? `${raw.slice(0, 42)}…` : (raw || "（清空）")}`;
  }
  if (kind === "item") {
    return `${change.action === "remove" ? "移除" : "获得"}物品「${change.item || ""}」`;
  }
  if (kind === "import") {
    const coreCnt = change.core && typeof change.core === "object" ? Object.keys(change.core).length : 0;
    const archCnt = change.archive && typeof change.archive === "object" ? Object.keys(change.archive).length : 0;
    return `导入角色卡（${coreCnt} 项数值、${archCnt} 个栏目）`;
  }
  if (kind === "resource_key") {
    return `资源快捷映射 ${change.resource || ""} → ${change.key || "默认"}`;
  }
  return Object.entries(change).map(([k, v]) => `${k}=${typeof v === "object" ? "…" : v}`).join(" · ");
}

export function createSheetPanel({
  act,
  onQuickRollAttribute,
  roomId = "",
  variant = "v2",
  onAuthInvalid = null,
  onRefreshView = null,
  actionId = null,
}) {
  let currentView = null;
  let selectedCardId = "";
  let statSearch = "";
  let lastRenderDigest = "";
  let lastRequestsDigest = "";
  let activeVaultDialog = null;
  let activeAvatarDialog = null;
  const media = createMediaClient({ onAuthInvalid });

  const resolveCardAvatar = (card) => {
    if (!card || !card.npc) return null;
    if (card.avatar) return card.avatar;
    const npcs = normalizeNpcIdentities(currentView);
    const match = npcs.find((n) => n.cardId === card.id || n.name === card.name);
    return match?.avatar || null;
  };

  const root = el("div", {
    style: { display: "flex", flexDirection: "column", gap: "12px" },
    "data-testid": "panel-sheet",
  });

  async function runGuarded(btn, fn) {
    if (btn && btn.disabled) return;
    if (btn) btn.disabled = true;
    try {
      await fn();
    } finally {
      if (btn && btn.isConnected) btn.disabled = false;
    }
  }

  function getLatestCard(cardId) {
    return (currentView?.game?.cards || []).find((c) => c.id === cardId) || null;
  }

  function openVaultImport() {
    if (!currentView) return;
    const writable = isRoomWritable(currentView) && currentView.me?.role !== "observer";
    if (!writable) return;
    const effectiveRoomId = roomId || currentView.id || currentView.room?.id || "";
    if (!effectiveRoomId) {
      toast("当前房间暂不支持从个人卡库带入", "error");
      return;
    }
    activeVaultDialog?.close();
    const handle = openImportFromVaultDialog({
      roomId: effectiveRoomId,
      view: currentView,
      act,
      actionId: typeof actionId === "function" ? actionId : () => uid("vault-import"),
      notify: (msg, kind) =>
        toast(msg, kind === "success" ? "ok" : kind === "error" ? "error" : kind === "warn" ? "warn" : "info"),
      variant,
      onAuthInvalid,
      onImported: (res) => {
        if (res?.card && res?.status !== "pending" && res?.pending !== true) {
          selectedCardId = res.card;
          lastRenderDigest = "";
        }
      },
    });
    if (handle?.dialog) {
      activeVaultDialog = handle;
      handle.dialog.addEventListener(
        "close",
        () => {
          if (activeVaultDialog === handle) activeVaultDialog = null;
        },
        { once: true },
      );
    }
  }

  const topSelectorBar = el("div", { class: "sheet-topbar" });
  const cardPicker = el("select", { class: "sheet-card-select", "aria-label": "切换角色卡", "data-testid": "sheet-card-select" });
  cardPicker.addEventListener("change", () => {
    selectedCardId = cardPicker.value;
    lastRenderDigest = "";
    renderCardDetail();
  });

  const createMyCardBtn = el("button", {
    type: "button",
    class: "btn-soft btn-sm",
    "data-testid": "sheet-create-self",
    onClick: () => openCreateCardModal(false),
  }, "+ 建卡");

  const importVaultBtn = el("button", {
    type: "button",
    class: "btn-soft btn-sm",
    hidden: true,
    "data-testid": "sheet-import-vault",
    onClick: () => openVaultImport(),
  }, "从卡库带入");

  const createNpcBtn = el("button", {
    type: "button",
    class: "btn-ghost btn-sm",
    hidden: true,
    onClick: () => openCreateCardModal(true),
  }, "+ NPC");

  topSelectorBar.append(cardPicker, createMyCardBtn, importVaultBtn, createNpcBtn);

  // Persistent hosts so the stat search input is NEVER destroyed on live polls
  const headAndVitalsHost = el("div", { style: { display: "flex", flexDirection: "column", gap: "12px" } });

  const statsCardTitle = el("h3", { class: "tool-card-title" }, "核心数值");
  const addStatBtn = el("button", {
    type: "button",
    class: "btn-xs btn-soft",
    onClick: () => {
      const card = getLatestCard(selectedCardId);
      if (card) openEditStatModal(card, "", 0);
    },
  }, "+ 数值");
  const searchBox = el("input", {
    type: "search",
    value: "",
    placeholder: "筛选属性或技能…",
    style: { padding: "5px 9px", fontSize: "12px" },
    onInput: () => {
      statSearch = searchBox.value.trim().toLowerCase();
      renderStatGrid();
    },
  });
  const statsGrid = el("div", { class: "stats-grid" });
  const statsCard = el(
    "div",
    { class: "tool-card", hidden: true },
    el("div", { class: "tool-card-head" }, statsCardTitle, addStatBtn),
    searchBox,
    statsGrid
  );

  const extraDetailHost = el("div", { style: { display: "flex", flexDirection: "column", gap: "12px" } });
  const requestsHost = el("div", { style: { display: "flex", flexDirection: "column", gap: "8px" } });

  root.append(topSelectorBar, headAndVitalsHost, statsCard, extraDetailHost, requestsHost);

  function notifyChangeOutcome(res, appliedMsg) {
    if (isPendingApproval(res, currentView)) {
      toast("已提交主持审批", "info");
    } else {
      toast(appliedMsg, "ok");
    }
  }

  function openCreateCardModal(isNpc) {
    const nameInput = el("input", {
      type: "text",
      placeholder: isNpc ? "NPC 角色名" : (currentView?.me?.name || "角色名"),
      value: isNpc ? "" : (currentView?.me?.name || ""),
      maxlength: "100",
    });

    openModal({
      title: isNpc ? "创建 NPC 角色卡" : "创建我的角色卡",
      buildBody: (body) => {
        body.append(
          el("label", { class: "field" }, el("span", { class: "field-label" }, "角色名称"), nameInput)
        );
        setTimeout(() => nameInput.focus(), 20);
      },
      buildFooter: (footer, close) => {
        const submitBtn = el("button", {
          type: "button",
          class: "btn-primary",
          onClick: () => runGuarded(submitBtn, async () => {
            const name = nameInput.value.trim();
            if (!name) {
              toast("请输入角色名称", "warn");
              return;
            }
            const data = isNpc ? { name, npc: true, seat: null } : { name };
            try {
              await act("game.card_create", data);
              toast(`角色卡「${name}」已创建`, "ok");
              close();
            } catch (err) {
              toast(err.message || "建卡失败", "error");
            }
          }),
        }, "确认创建");
        footer.append(el("button", { type: "button", class: "btn-ghost", onClick: close }, "取消"), submitBtn);
      },
    });
  }

  function openRenameCardModal(card) {
    const nameInput = el("input", { type: "text", value: card.name || "", maxlength: "100", placeholder: "新的角色卡名称" });
    openModal({
      title: `重命名角色卡 · ${card.name}`,
      buildBody: (body) => {
        body.append(el("label", { class: "field" }, el("span", { class: "field-label" }, "角色名称"), nameInput));
        setTimeout(() => nameInput.focus(), 20);
      },
      buildFooter: (footer, close) => {
        const submitBtn = el("button", {
          type: "button",
          class: "btn-primary",
          onClick: () => runGuarded(submitBtn, async () => {
            const name = nameInput.value.trim();
            if (!name) {
              toast("请输入角色名称", "warn");
              return;
            }
            try {
              const res = await act("game.card_rename", { card: card.id, name });
              notifyChangeOutcome(res, `角色卡已重命名为「${name}」`);
              close();
            } catch (err) {
              toast(err.message || "重命名失败", "error");
            }
          }),
        }, "保存名称");
        footer.append(el("button", { type: "button", class: "btn-ghost", onClick: close }, "取消"), submitBtn);
      },
    });
  }

  function openStModal(card) {
    const rs = normalizeRuleset(currentView);
    const placeholder = rs === "coc"
      ? ".st 力量60 敏捷55 意志65 HP12 HP_MAX12 SAN65 MP13 幸运50 侦查70 图书馆60"
      : rs === "dnd"
        ? ".st 力量16 敏捷14 体质15 智力10 感知12 魅力8 HP24 HP_MAX24 AC16 法术位3"
        : ".st HP12 力量60 敏捷50";
    const input = el("textarea", { rows: "4", placeholder });
    openModal({
      title: `批量录入属性 (.st) · ${card.name}`,
      buildBody: (body) => {
        body.append(
          el("div", { class: "field-hint" }, "支持标准 .st 文本，单次最多 100 项数值。"),
          input
        );
        setTimeout(() => input.focus(), 20);
      },
      buildFooter: (footer, close) => {
        const submitBtn = el("button", {
          type: "button",
          class: "btn-primary",
          onClick: () => runGuarded(submitBtn, async () => {
            if (!input.value.trim()) return;
            try {
              const res = await act("game.st", { card: card.id, text: input.value.trim() });
              notifyChangeOutcome(res, "属性录入已生效");
              close();
            } catch (err) {
              toast(err.message || "录入失败", "error");
            }
          }),
        }, "提交录入");
        footer.append(el("button", { type: "button", class: "btn-ghost", onClick: close }, "取消"), submitBtn);
      },
    });
  }

  function openImportTextModal(card) {
    const input = el("textarea", {
      rows: "8",
      placeholder: "粘贴完整角色卡文本（含属性、技能、HP: 10/12、背包、背景、法术等栏目）…",
    });
    openModal({
      title: `文本导入角色卡 · ${card.name}`,
      wide: true,
      buildBody: (body) => {
        body.append(input);
        setTimeout(() => input.focus(), 20);
      },
      buildFooter: (footer, close) => {
        const submitBtn = el("button", {
          type: "button",
          class: "btn-primary",
          onClick: () => runGuarded(submitBtn, async () => {
            if (!input.value.trim()) return;
            try {
              const res = await act("game.import", { card: card.id, text: input.value });
              notifyChangeOutcome(res, "角色卡文本导入已生效");
              close();
            } catch (err) {
              toast(err.message || "导入失败", "error");
            }
          }),
        }, "导入");
        footer.append(el("button", { type: "button", class: "btn-ghost", onClick: close }, "取消"), submitBtn);
      },
    });
  }

  function openEditStatModal(card, key, currentValue) {
    const keyInput = el("input", { type: "text", value: key || "", placeholder: "属性或技能名", maxlength: "80" });
    const valInput = el("input", { type: "number", value: currentValue !== undefined ? String(currentValue) : "0" });
    const actionSel = el(
      "select",
      null,
      el("option", { value: "set" }, "设为指定值 (set)"),
      el("option", { value: "delta" }, "增减变化量 (delta)"),
      el("option", { value: "half" }, "数值减半 (half)")
    );
    actionSel.addEventListener("change", () => {
      valInput.disabled = actionSel.value === "half";
    });

    openModal({
      title: key ? `修改数值 · ${key}` : "新增数值项",
      buildBody: (body) => {
        body.append(
          el("label", { class: "field" }, el("span", { class: "field-label" }, "属性 / 技能名"), keyInput),
          el("div", { class: "form-row" },
            el("label", { class: "field" }, el("span", { class: "field-label" }, "方式"), actionSel),
            el("label", { class: "field" }, el("span", { class: "field-label" }, "数值"), valInput)
          )
        );
        setTimeout(() => (key ? valInput : keyInput).focus(), 20);
      },
      buildFooter: (footer, close) => {
        const submitBtn = el("button", {
          type: "button",
          class: "btn-primary",
          onClick: () => runGuarded(submitBtn, async () => {
            const k = keyInput.value.trim();
            if (!k) return;
            const change = { kind: "core", key: k, action: actionSel.value };
            if (actionSel.value !== "half") change.value = Number(valInput.value || 0);
            try {
              const res = await act("game.change", { card: card.id, change });
              notifyChangeOutcome(res, `已更新数值 ${k}`);
              close();
            } catch (err) {
              toast(err.message || "修改失败", "error");
            }
          }),
        }, "保存");
        footer.append(el("button", { type: "button", class: "btn-ghost", onClick: close }, "取消"), submitBtn);
      },
    });
  }

  function openStatusModal(card) {
    const nameInput = el("input", { type: "text", placeholder: "如 中毒 / 疯狂 / 祝福 / 潜行", maxlength: "80" });
    const roundsInput = el("input", { type: "number", value: "0", min: "0", max: "10000" });
    const pubCheck = el("input", { type: "checkbox" });
    openModal({
      title: `添加状态 · ${card.name}`,
      buildBody: (body) => {
        body.append(
          el("label", { class: "field" }, el("span", { class: "field-label" }, "状态名称"), nameInput),
          el("label", { class: "field" }, el("span", { class: "field-label" }, "持续轮数（0 表示持续）"), roundsInput),
          el("label", { class: "checkbox-row" }, pubCheck, "对其他席位公开此状态")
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
              const res = await act("game.change", {
                card: card.id,
                change: {
                  kind: "status",
                  name,
                  rounds: Math.max(0, Number(roundsInput.value || 0)),
                  public: pubCheck.checked,
                },
              });
              notifyChangeOutcome(res, `已添加状态「${name}」`);
              close();
            } catch (err) {
              toast(err.message || "添加状态失败", "error");
            }
          }),
        }, "添加");
        footer.append(el("button", { type: "button", class: "btn-ghost", onClick: close }, "取消"), submitBtn);
      },
    });
  }

  function openArchiveModal(card, sectionKey = "", initialText = "") {
    const keyInput = el("input", { type: "text", value: sectionKey, placeholder: "栏目名（如 背景 / 背包 / 法术 / 秘密）", maxlength: "80" });
    const textInput = el("textarea", { rows: "7", value: initialText, placeholder: "填写档案正文…" });
    openModal({
      title: sectionKey ? `编辑档案 · ${sectionKey}` : `新增档案栏目 · ${card.name}`,
      wide: true,
      buildBody: (body) => {
        body.append(
          el("label", { class: "field" }, el("span", { class: "field-label" }, "栏目名"), keyInput),
          el("label", { class: "field" }, el("span", { class: "field-label" }, "正文"), textInput)
        );
        setTimeout(() => (sectionKey ? textInput : keyInput).focus(), 20);
      },
      buildFooter: (footer, close) => {
        if (sectionKey) {
          const deleteBtn = el("button", {
            type: "button",
            class: "btn-danger",
            onClick: () => runGuarded(deleteBtn, async () => {
              if (!window.confirm(`确定删除档案栏目「${sectionKey}」吗？`)) return;
              try {
                const res = await act("game.change", {
                  card: card.id,
                  change: { kind: "archive", key: sectionKey, remove: true },
                });
                notifyChangeOutcome(res, `已删除栏目「${sectionKey}」`);
                close();
              } catch (err) {
                toast(err.message || "删除栏目失败", "error");
              }
            }),
          }, "删除栏目");
          footer.append(deleteBtn);
        }
        const submitBtn = el("button", {
          type: "button",
          class: "btn-primary",
          onClick: () => runGuarded(submitBtn, async () => {
            const k = keyInput.value.trim();
            if (!k) {
              toast("请输入栏目名", "warn");
              return;
            }
            try {
              let res;
              if (sectionKey && k !== sectionKey) {
                // Rename section using the latest archive snapshot
                const fresh = getLatestCard(card.id) || card;
                const nextArchive = { ...(fresh.archive || {}) };
                delete nextArchive[sectionKey];
                nextArchive[k] = textInput.value;
                res = await act("game.card_sync", {
                  card: card.id,
                  base: fresh.archiveVersion ?? 0,
                  archive: nextArchive,
                });
              } else {
                // Single-section update avoids version conflicts and cardApproval deadlocks!
                res = await act("game.change", {
                  card: card.id,
                  change: { kind: "archive", key: k, value: textInput.value },
                });
              }
              notifyChangeOutcome(res, `档案「${k}」已保存`);
              close();
            } catch (err) {
              toast(err.message || "保存档案失败", "error");
            }
          }),
        }, "保存档案");
        footer.append(el("button", { type: "button", class: "btn-ghost", onClick: close }, "取消"), submitBtn);
      },
    });
  }

  function openShareModal(card, sectionKey) {
    const currentShared = new Set(card.shares?.[sectionKey] || []);
    const seats = (currentView?.seats || []).filter((s) => s.id !== card.seat);
    const checks = new Map();

    openModal({
      title: `分享栏目「${sectionKey}」`,
      buildBody: (body) => {
        if (!seats.length) {
          body.append(el("div", { class: "empty-state" }, "房间内暂无其他可分享席位"));
          return;
        }
        for (const s of seats) {
          const cb = el("input", { type: "checkbox", checked: currentShared.has(s.id) });
          checks.set(s.id, cb);
          body.append(el("label", { class: "checkbox-row" }, cb, `${s.name} (${s.role})`));
        }
      },
      buildFooter: (footer, close) => {
        const submitBtn = el("button", {
          type: "button",
          class: "btn-primary",
          onClick: () => runGuarded(submitBtn, async () => {
            const chosen = [...checks.entries()].filter(([, cb]) => cb.checked).map(([id]) => id);
            try {
              await act("game.share", { card: card.id, key: sectionKey, seats: chosen });
              toast("分享权限已更新", "ok");
              close();
            } catch (err) {
              toast(err.message || "更新分享失败", "error");
            }
          }),
        }, "确认保存");
        footer.append(el("button", { type: "button", class: "btn-ghost", onClick: close }, "取消"), submitBtn);
      },
    });
  }

  function openSettleModal(card) {
    const rolls = [...(currentView?.game?.rolls || [])].reverse().filter((r) => Number(r.total) >= 0);
    if (!rolls.length) {
      toast("暂无可用于结算的非负骰点", "warn");
      return;
    }
    const rollSel = el(
      "select",
      null,
      rolls.slice(0, 20).map((r) => el("option", { value: r.id }, `#${r.total} (${r.label || r.expression || r.id})`))
    );
    const keyInput = el("input", { type: "text", value: card.resources?.hp || "HP" });
    const dirSel = el(
      "select",
      null,
      el("option", { value: "damage" }, "扣减 / 伤害 (damage)"),
      el("option", { value: "heal" }, "恢复 / 治疗 (heal)")
    );
    openModal({
      title: `按骰点结算数值 · ${card.name}`,
      buildBody: (body) => {
        body.append(
          el("label", { class: "field" }, el("span", { class: "field-label" }, "选择骰点"), rollSel),
          el("div", { class: "form-row" },
            el("label", { class: "field" }, el("span", { class: "field-label" }, "目标数值键"), keyInput),
            el("label", { class: "field" }, el("span", { class: "field-label" }, "方向"), dirSel)
          )
        );
      },
      buildFooter: (footer, close) => {
        const submitBtn = el("button", {
          type: "button",
          class: "btn-primary",
          onClick: () => runGuarded(submitBtn, async () => {
            try {
              const res = await act("game.settle", {
                card: card.id,
                roll: rollSel.value,
                key: keyInput.value.trim() || "HP",
                direction: dirSel.value,
              });
              notifyChangeOutcome(res, "数值结算已应用");
              close();
            } catch (err) {
              toast(err.message || "结算失败", "error");
            }
          }),
        }, "确认结算");
        footer.append(el("button", { type: "button", class: "btn-ghost", onClick: close }, "取消"), submitBtn);
      },
    });
  }

  function exportCardJson(card) {
    const payload = {
      format: "loreport-card-v1",
      card: card.id,
      name: card.name,
      appearance: card.appearance || "",
      statuses: card.statuses || [],
      core: card.core || {},
      archive: card.archive || {},
      archiveVersion: card.archiveVersion ?? 0,
    };
    const blob = new Blob([JSON.stringify(payload, null, 2)], { type: "application/json" });
    const url = URL.createObjectURL(blob);
    const a = document.createElement("a");
    a.href = url;
    a.download = `${card.name || card.id}.loreport-card.json`;
    a.click();
    setTimeout(() => URL.revokeObjectURL(url), 1000);
  }

  function triggerImportJson(card) {
    const fileInput = document.createElement("input");
    fileInput.type = "file";
    fileInput.accept = "application/json,.json";
    fileInput.addEventListener("change", async () => {
      const file = fileInput.files?.[0];
      if (!file) return;
      try {
        const parsed = JSON.parse(await file.text());
        if (parsed.format !== "loreport-card-v1" || parsed.card !== card.id || typeof parsed.archive !== "object") {
          toast("JSON 格式或角色卡 ID 不匹配", "error");
          return;
        }
        const fresh = getLatestCard(card.id) || card;
        const res = await act("game.card_sync", {
          card: card.id,
          base: parsed.archiveVersion ?? fresh.archiveVersion ?? 0,
          archive: parsed.archive,
        });
        notifyChangeOutcome(res, "已从本地 JSON 同步档案");
      } catch (err) {
        toast(err.message || "读取或同步 JSON 失败", "error");
      }
    });
    fileInput.click();
  }

  function renderStatGrid() {
    clear(statsGrid);
    if (!currentView) return;
    const rs = normalizeRuleset(currentView);
    const cards = currentView.game?.cards || [];
    const card = cards.find((c) => c.id === selectedCardId) || cards[0];
    if (!card || card.core === undefined) return;
    const writable = isRoomWritable(currentView) && currentView.me?.role !== "observer";
    const canEdit = writable && (card.seat === currentView.me?.id || hasPerm(currentView, "cards"));
    const coreEntries = Object.entries(card.core || {});
    const filtered = coreEntries.filter(([k]) => !statSearch || k.toLowerCase().includes(statSearch));
    if (!filtered.length) {
      statsGrid.append(
        el(
          "div",
          { class: "field-hint", style: { gridColumn: "1 / -1" } },
          coreEntries.length ? "无匹配属性或技能。" : "暂无属性，可点击「.st 录入」快速导入。"
        )
      );
      return;
    }
    for (const [k, v] of filtered) {
      const num = Number(v);
      let subTag = null;
      if (rs === "coc" && Number.isFinite(num) && num > 0) {
        subTag = el("span", { class: "stat-half" }, `${Math.floor(num / 2)}/${Math.floor(num / 5)}`);
      } else if (rs === "dnd" && Number.isFinite(num) && DND_CORE_SIX.has(k.toLowerCase())) {
        const mod = Math.floor((num - 10) / 2);
        subTag = el("span", { class: "stat-mod" }, mod >= 0 ? `+${mod}` : String(mod));
      }

      statsGrid.append(
        el(
          "button",
          {
            type: "button",
            class: "stat-cell",
            title: canEdit ? "左键带入检定，右键编辑数值" : "点击带入检定",
            onClick: () => {
              if (onQuickRollAttribute) {
                onQuickRollAttribute(card.id, k);
              } else if (canEdit) {
                openEditStatModal(card, k, v);
              }
            },
            onContextmenu: (e) => {
              if (!canEdit) return;
              e.preventDefault();
              openEditStatModal(card, k, v);
            },
          },
          el("span", { class: "stat-cell-key" }, k),
          el("span", { class: "stat-cell-val" }, el("span", null, String(v)), subTag)
        )
      );
    }
  }

  function renderCardDetail() {
    clear(headAndVitalsHost);
    clear(extraDetailHost);
    if (!currentView) {
      statsCard.hidden = true;
      return;
    }

    const rs = normalizeRuleset(currentView);
    const cards = currentView.game?.cards || [];
    const card = cards.find((c) => c.id === selectedCardId) || cards[0];
    if (!card) {
      statsCard.hidden = true;
      const canCreate = isRoomWritable(currentView) && currentView.me?.role !== "observer";
      headAndVitalsHost.append(
        el(
          "div",
          { class: "empty-state" },
          el(
            "div",
            null,
            canCreate
              ? "房间内暂无可见角色卡。可创建空白角色卡，或直接从个人卡库带入已有角色。"
              : "房间内暂无可见角色卡。"
          ),
          canCreate
            ? el(
                "div",
                { class: "sheet-empty-actions" },
                el("button", {
                  type: "button",
                  class: "btn-soft btn-sm",
                  "data-testid": "sheet-empty-create-self",
                  onClick: () => openCreateCardModal(false),
                }, "+ 创建空白角色卡"),
                el("button", {
                  type: "button",
                  class: "btn-primary btn-sm",
                  "data-testid": "sheet-empty-import-vault",
                  onClick: () => openVaultImport(),
                }, "从个人卡库带入")
              )
            : null
        )
      );
      return;
    }

    const writable = isRoomWritable(currentView) && currentView.me?.role !== "observer";
    const isFull = card.core !== undefined;
    const isCardAdmin = hasPerm(currentView, "cards");
    const canEdit = writable && isFull && (card.seat === currentView.me?.id || isCardAdmin);

    // Header Summary Card
    const headerBadges = [];
    if (card.npc) {
      headerBadges.push(el("span", { class: "badge badge-accent" }, "NPC"));
      if (card.public === true) headerBadges.push(el("span", { class: "badge badge-ok" }, "公开"));
      else if (card.public === false) headerBadges.push(el("span", { class: "badge" }, "仅主持"));
    }
    if (card.seat === currentView.me?.id) headerBadges.push(el("span", { class: "badge badge-ok" }, "我的角色"));
    if (!isFull && card.condition) headerBadges.push(el("span", { class: "badge badge-warn" }, card.condition));

    const headerActions = el("div", { style: { display: "flex", flexWrap: "wrap", gap: "5px" } });
    if (canEdit) {
      headerActions.append(
        el("button", { type: "button", class: "btn-xs btn-soft", onClick: () => openStModal(card) }, ".st 录入"),
        el("button", { type: "button", class: "btn-xs", onClick: () => openImportTextModal(card) }, "文本导入"),
        el("button", { type: "button", class: "btn-xs", onClick: () => openSettleModal(card) }, "骰点结算"),
        el("button", { type: "button", class: "btn-xs btn-ghost", onClick: () => openRenameCardModal(card) }, "改名")
      );
      if (!card.npc && card.seat === currentView.me?.id) {
        headerActions.append(
          el("button", { type: "button", class: "btn-xs btn-ghost", onClick: () => exportCardJson(card) }, "导出JSON"),
          el("button", { type: "button", class: "btn-xs btn-ghost", onClick: () => triggerImportJson(card) }, "导入JSON")
        );
      }
    }
    const npcAvatarUrl = card.npc ? resolveCardAvatar(card) : null;
    if (card.npc && isCardAdmin && writable) {
      const avBtn = el("button", {
        type: "button",
        class: "btn-xs btn-soft",
        "data-testid": "sheet-npc-avatar-btn",
        onClick: () => {
          const rid = roomId || currentView?.id || "";
          activeAvatarDialog = openAvatarDialog({
            title: `NPC 头像 · ${card.name || card.id}`,
            subtitle: "设置后该 NPC 将自动出现在聊天扮演切换器中，仅影响之后的新发言。",
            currentUrl: npcAvatarUrl,
            fallbackText: card.name || "N",
            kind: "npc",
            variant,
            triggerEl: avBtn,
            onAuthInvalid,
            onUpload: (file, { requestId }) => media.uploadCardAvatar(rid, card.id, file, { requestId }),
            onReset: () => media.deleteCardAvatar(rid, card.id),
            onSaved: (_res, { action }) => {
              toast(action === "reset" ? "已恢复 NPC 默认头像" : "已更新 NPC 头像", "ok");
              onRefreshView?.();
            },
          });
        },
      }, npcAvatarUrl ? "更换头像" : "设置头像");
      headerActions.append(avBtn);

      if (card.public === true || card.public === false) {
        const nextPub = !card.public;
        const visBtn = el("button", {
          type: "button",
          class: "btn-xs",
          onClick: () => runGuarded(visBtn, async () => {
            try {
              await act("game.card_visibility", { card: card.id, public: nextPub });
              toast(nextPub ? "已公开此 NPC 角色卡" : "已将此 NPC 角色卡设为仅主持可见", "ok");
            } catch (err) {
              toast(err.message || "切换可见性失败", "error");
            }
          }),
        }, nextPub ? "公开 NPC" : "隐藏 NPC");
        headerActions.append(visBtn);
      } else {
        const pubBtn = el("button", {
          type: "button",
          class: "btn-xs",
          onClick: () => runGuarded(pubBtn, async () => {
            try {
              await act("game.card_visibility", { card: card.id, public: true });
              toast("已公开此 NPC 角色卡", "ok");
            } catch (err) {
              toast(err.message || "切换可见性失败", "error");
            }
          }),
        }, "公开 NPC");
        const hideBtn = el("button", {
          type: "button",
          class: "btn-xs btn-ghost",
          onClick: () => runGuarded(hideBtn, async () => {
            try {
              await act("game.card_visibility", { card: card.id, public: false });
              toast("已隐藏此 NPC 角色卡", "ok");
            } catch (err) {
              toast(err.message || "切换可见性失败", "error");
            }
          }),
        }, "隐藏 NPC");
        headerActions.append(pubBtn, hideBtn);
      }
    }
    if (canEdit) {
      const delCardBtn = el("button", {
        type: "button",
        class: "btn-xs btn-danger",
        onClick: () => runGuarded(delCardBtn, async () => {
          const needsApproval = Boolean(currentView?.settings?.cardApproval && !hasPerm(currentView, "cards"));
          const confirmText = needsApproval
            ? `确定提交删除角色卡「${card.name || card.id}」的申请吗？需主持人审批后生效。`
            : `确定删除角色卡「${card.name || card.id}」吗？此操作不可撤销。`;
          if (!window.confirm(confirmText)) return;
          try {
            const res = await act("game.card_delete", { card: card.id });
            if (isPendingApproval(res, currentView)) {
              toast("已提交主持审批", "info");
            } else {
              toast(`角色卡「${card.name}」已删除`, "info");
            }
          } catch (err) {
            toast(err.message || "删除角色卡失败", "error");
          }
        }),
      }, "删除卡");
      headerActions.append(delCardBtn);
    }

    const headCard = el(
      "div",
      { class: "tool-card" },
      el(
        "div",
        { class: "tool-card-head" },
        el(
          "div",
          { style: { display: "flex", alignItems: "center", gap: "9px", minWidth: "0" } },
          card.npc
            ? createAvatarNode({
                url: npcAvatarUrl,
                name: card.name || card.id,
                fallbackText: card.name || "N",
                kind: "npc",
                size: "md",
                testId: "sheet-npc-avatar",
              })
            : null,
          el("h3", { class: "tool-card-title" }, card.name || card.id)
        ),
        el("div", { style: { display: "flex", gap: "5px", flexWrap: "wrap" } }, headerBadges)
      ),
      card.appearance
        ? el("div", { class: "field-hint", style: { lineHeight: "1.55" } }, card.appearance)
        : null,
      !isFull && card.hp !== undefined && card.hp !== null
        ? el("div", { class: "font-mono", style: { fontSize: "13px" } }, `HP: ${card.hp}${card.hpMax ? ` / ${card.hpMax}` : ""}`)
        : null,
      headerActions.childNodes.length ? headerActions : null
    );
    headAndVitalsHost.append(headCard);

    if (!isFull) {
      statsCard.hidden = true;
      if ((card.statuses || []).length) {
        extraDetailHost.append(
          el(
            "div",
            { class: "tool-card" },
            el("h3", { class: "tool-card-title" }, "公开状态"),
            el("div", { class: "status-chips" }, card.statuses.map((st) => el("span", { class: "badge" }, st.name)))
          )
        );
      }
      const sharedEntries = Object.entries(card.archive || {});
      if (sharedEntries.length) {
        extraDetailHost.append(
          el(
            "div",
            { class: "tool-card" },
            el("h3", { class: "tool-card-title" }, "共享档案"),
            sharedEntries.map(([k, v]) =>
              el("div", { class: "archive-item" }, el("strong", { style: { fontSize: "12px" } }, k), el("div", { class: "archive-item-body" }, v))
            )
          )
        );
      }
      return;
    }

    // 1. Ruleset-Filtered Vital Gauges
    const vitalDefs = rs === "coc" ? COC_VITALS : rs === "dnd" ? DND_VITALS : CUSTOM_VITALS;
    const vitalsGrid = el(
      "div",
      { class: "vitals-grid", "data-testid": `${rs}-vitals` },
      vitalDefs.map((vd) => {
        const coreKey = findCoreKey(card, vd.res, vd.aliases);
        const val = card.core?.[coreKey];
        const maxVal = findCoreMax(card, vd.maxAliases);
        const pct = (val !== undefined && maxVal) ? Math.max(0, Math.min(100, (Number(val) / maxVal) * 100)) : (val !== undefined ? 100 : 0);

        const decBtn = el("button", { type: "button", class: "btn-xs" }, "-1");
        const incBtn = el("button", { type: "button", class: "btn-xs" }, "+1");
        const quickDelta = (btn, delta) => runGuarded(btn, async () => {
          try {
            const res = await act("game.change", { card: card.id, change: { kind: "core", key: coreKey, action: "delta", value: delta } });
            if (isPendingApproval(res, currentView)) toast("已提交主持审批", "info");
          } catch (err) {
            toast(err.message || "更新失败", "error");
          }
        });
        decBtn.addEventListener("click", () => quickDelta(decBtn, -1));
        incBtn.addEventListener("click", () => quickDelta(incBtn, 1));

        return el(
          "div",
          { class: "vital-box" },
          el("div", { class: "vital-head" }, el("span", null, vd.label), el("span", { class: "font-mono text-muted" }, coreKey)),
          el(
            "div",
            { class: "vital-value" },
            val !== undefined ? String(val) : "—",
            maxVal ? el("span", { class: "vital-max" }, `/ ${maxVal}`) : null
          ),
          el("div", { class: "vital-bar-track" }, el("div", { class: `vital-bar-fill ${vd.cls}`, style: { width: `${pct}%` } })),
          canEdit
            ? el(
                "div",
                { class: "vital-controls" },
                decBtn,
                incBtn,
                el("button", { type: "button", class: "btn-xs btn-ghost", onClick: () => openEditStatModal(card, coreKey, val ?? 0) }, "改")
              )
            : null
        );
      })
    );
    headAndVitalsHost.append(vitalsGrid);

    // 2. Persistent Stats Card (searchBox stays mounted & keeps focus/IME!)
    statsCard.hidden = false;
    statsCardTitle.textContent = rs === "coc" ? "调查员属性与技能" : rs === "dnd" ? "六维属性与能力" : "核心数值";
    searchBox.placeholder = rs === "coc" ? "筛选调查员技能或属性…" : "筛选属性或数值…";
    addStatBtn.hidden = !canEdit;
    renderStatGrid();

    // 3. Statuses & Appearance
    const statusChips = el(
      "div",
      { class: "status-chips" },
      (card.statuses || []).length
        ? card.statuses.map((st) => {
            const rmBtn = canEdit
              ? el("button", {
                  type: "button",
                  class: "btn-ghost btn-xs",
                  style: { padding: "0 3px" },
                  onClick: () => runGuarded(rmBtn, async () => {
                    try {
                      const res = await act("game.change", { card: card.id, change: { kind: "status", name: st.name, remove: true } });
                      notifyChangeOutcome(res, `已移除状态「${st.name}」`);
                    } catch (err) {
                      toast(err.message || "移除状态失败", "error");
                    }
                  }),
                }, "✕")
              : null;
            return el(
              "span",
              { class: `badge ${st.expired ? "badge-danger" : st.public ? "badge-ok" : ""}` },
              `${st.name}${st.rounds ? ` (${st.rounds}轮)` : ""}${st.expired ? " · 到期" : ""}`,
              rmBtn
            );
          })
        : el("span", { class: "field-hint" }, "当前无异常状态")
    );

    extraDetailHost.append(
      el(
        "div",
        { class: "tool-card" },
        el(
          "div",
          { class: "tool-card-head" },
          el("h3", { class: "tool-card-title" }, "状态与外貌"),
          canEdit
            ? el(
                "div",
                { style: { display: "flex", gap: "5px" } },
                el("button", { type: "button", class: "btn-xs", onClick: () => openStatusModal(card) }, "+ 状态"),
                el("button", {
                  type: "button",
                  class: "btn-xs btn-ghost",
                  onClick: () => {
                    const inp = el("textarea", { rows: "4", value: card.appearance || "", placeholder: "公开外貌描写…" });
                    openModal({
                      title: `编辑公开外貌 · ${card.name}`,
                      buildBody: (b) => b.append(inp),
                      buildFooter: (f, close) => {
                        const saveBtn = el("button", {
                          type: "button",
                          class: "btn-primary",
                          onClick: () => runGuarded(saveBtn, async () => {
                            try {
                              const res = await act("game.change", { card: card.id, change: { kind: "appearance", value: inp.value } });
                              notifyChangeOutcome(res, "外貌已更新");
                              close();
                            } catch (err) {
                              toast(err.message || "更新失败", "error");
                            }
                          }),
                        }, "保存");
                        f.append(el("button", { type: "button", class: "btn-ghost", onClick: close }, "取消"), saveBtn);
                      },
                    });
                  },
                }, "外貌")
              )
            : null
        ),
        statusChips
      )
    );

    // 4. Quick Inventory Items Card (kind: "item")
    const bagLines = String(card.archive?.["背包"] || "")
      .split(/\r?\n/)
      .map((line) => line.trim())
      .filter(Boolean);
    const itemInput = el("input", {
      type: "text",
      maxlength: "120",
      placeholder: "物品名（如 手电筒 / 治疗药水 ×2）",
      style: { padding: "5px 9px", fontSize: "12px" },
    });
    const addItemBtn = el("button", {
      type: "button",
      class: "btn-xs btn-soft",
      style: { flexShrink: "0" },
      onClick: () => runGuarded(addItemBtn, async () => {
        const item = itemInput.value.trim();
        if (!item) return;
        try {
          const res = await act("game.change", { card: card.id, change: { kind: "item", action: "add", item } });
          itemInput.value = "";
          notifyChangeOutcome(res, `已放入物品「${item}」`);
        } catch (err) {
          toast(err.message || "添加物品失败", "error");
        }
      }),
    }, "+ 物品");
    itemInput.addEventListener("keydown", (e) => {
      if (e.key === "Enter" && !e.isComposing && e.keyCode !== 229) {
        e.preventDefault();
        addItemBtn.click();
      }
    });

    if (canEdit || bagLines.length) {
      extraDetailHost.append(
        el(
          "div",
          { class: "tool-card" },
          el("div", { class: "tool-card-head" }, el("h3", { class: "tool-card-title" }, `🎒 快捷背包 (${bagLines.length})`)),
          bagLines.length
            ? el(
                "div",
                { class: "status-chips" },
                bagLines.map((line) => {
                  const stackMatch = line.match(/^\s*(?:[-*•]\s*)?(.+?)\s*[:：×xX]\s*[0-9]{1,7}\s*$/);
                  const displayName = (stackMatch ? stackMatch[1].trim() : line.replace(/^\s*[-*•]\s*/, "").trim()) || line;
                  const rmItemBtn = canEdit
                    ? el("button", {
                        type: "button",
                        class: "btn-ghost btn-xs",
                        style: { padding: "0 3px" },
                        title: `消耗或移除 ${displayName}`,
                        onClick: () => runGuarded(rmItemBtn, async () => {
                          try {
                            const res = await act("game.change", { card: card.id, change: { kind: "item", action: "remove", item: line } });
                            notifyChangeOutcome(res, `已消耗/移除「${displayName}」`);
                          } catch (err) {
                            toast(err.message || "移除物品失败", "error");
                          }
                        }),
                      }, "−")
                    : null;
                  return el("span", { class: "badge" }, line, rmItemBtn);
                })
              )
            : el("span", { class: "field-hint" }, "背包为空"),
          canEdit ? el("div", { style: { display: "flex", gap: "6px" } }, itemInput, addItemBtn) : null
        )
      );
    }

    // 5. Archive Sections (Background / Inventory / Spells / Secrets)
    const archiveEntries = Object.entries(card.archive || {});
    extraDetailHost.append(
      el(
        "div",
        { class: "tool-card" },
        el(
          "div",
          { class: "tool-card-head" },
          el("h3", { class: "tool-card-title" }, rs === "dnd" ? "背包、法术与背景档案" : "调查员档案与物品"),
          canEdit
            ? el("button", { type: "button", class: "btn-xs btn-soft", onClick: () => openArchiveModal(card) }, "+ 栏目")
            : null
        ),
        archiveEntries.length
          ? archiveEntries.map(([k, v]) => {
              const sharedCount = (card.shares?.[k] || []).length;
              return el(
                "div",
                { class: "archive-item" },
                el(
                  "div",
                  { class: "tool-card-head" },
                  el("strong", { style: { fontSize: "12.5px" } }, k),
                  canEdit
                    ? el(
                        "div",
                        { style: { display: "flex", gap: "4px" } },
                        el("button", { type: "button", class: "btn-xs btn-ghost", onClick: () => openShareModal(card, k) }, sharedCount ? `分享(${sharedCount})` : "分享"),
                        el("button", { type: "button", class: "btn-xs", onClick: () => openArchiveModal(card, k, v) }, "编辑")
                      )
                    : null
                ),
                el("div", { class: "archive-item-body" }, v || "（空）")
              );
            })
          : el("div", { class: "field-hint" }, "暂无文字档案，点击「+ 栏目」记录背景、背包或法术。")
      )
    );
  }

  function renderRequests(view) {
    const pending = (view?.game?.requests || []).filter((r) => r.status === "pending");
    const writable = isRoomWritable(view) && view?.me?.role !== "observer";
    const isCardAdmin = hasPerm(view, "cards") && isRoomWritable(view);
    const meId = view?.me?.id || "";
    const superseded = replacedCardEdits(view?.game?.requests, meId, describeCardChange);
    const cardMap = new Map((view?.game?.cards || []).map((c) => [c.id, c.name]));
    const seatMap = new Map((view?.seats || []).map((s) => [s.id, s.name]));

    const digest = JSON.stringify({
      isCardAdmin,
      writable,
      meId,
      pending,
      superseded,
      cards: pending.map((r) => resolvePendingCardTitle(r, cardMap, seatMap)),
      seats: pending.map((r) => seatMap.get(r.seat) || r.seat),
    });
    if (digest === lastRequestsDigest) return;
    lastRequestsDigest = digest;

    clear(requestsHost);
    if (superseded.length) {
      requestsHost.append(el("details", { class: "tool-card" },
        el("summary", null, `因角色卡被覆盖而失效的修改（${superseded.length}）`),
        superseded.map((text) => el("p", { style: { whiteSpace: "pre-wrap", overflowWrap: "anywhere" } }, text))
      ));
    }
    if (!pending.length) return;

    const bulkControls = isCardAdmin && pending.length > 1
      ? (() => {
          const approveAllBtn = el("button", { type: "button", class: "btn-xs btn-primary" }, "全部通过");
          const rejectAllBtn = el("button", { type: "button", class: "btn-xs btn-danger" }, "全部驳回");
          const runBulk = async (approve) => {
            if (approveAllBtn.disabled || rejectAllBtn.disabled) return;
            approveAllBtn.disabled = rejectAllBtn.disabled = true;
            const targetIds = pending.map((r) => r.id);
            const verb = approve ? "通过" : "驳回";
            try {
              const res = await act("game.review", { ids: targetIds, approve });
              const processed = Number(res?.processed ?? 0);
              const failed = Array.isArray(res?.failed) ? res.failed : [];
              if (failed.length) {
                const detail = failed[0]?.error ? `（${failed[0].error}）` : "";
                toast(
                  processed > 0
                    ? `已${verb} ${processed} 条，${failed.length} 条失败${detail}`
                    : `批量${verb}失败：${failed[0]?.error || `${failed.length} 条未处理`}`,
                  processed > 0 ? "warn" : "error"
                );
                if (approveAllBtn.isConnected) approveAllBtn.disabled = false;
                if (rejectAllBtn.isConnected) rejectAllBtn.disabled = false;
              } else {
                toast(`已批量${verb} ${processed || targetIds.length} 条改卡申请`, approve ? "ok" : "info");
              }
            } catch (err) {
              toast(err.message || "批量审批失败", "error");
              if (approveAllBtn.isConnected) approveAllBtn.disabled = false;
              if (rejectAllBtn.isConnected) rejectAllBtn.disabled = false;
            }
          };
          approveAllBtn.addEventListener("click", () => runBulk(true));
          rejectAllBtn.addEventListener("click", () => runBulk(false));
          return el("div", { style: { display: "flex", gap: "5px" } }, approveAllBtn, rejectAllBtn);
        })()
      : null;

    requestsHost.append(
      el(
        "div",
        { class: "tool-card" },
        el(
          "div",
          { class: "tool-card-head" },
          el("h3", { class: "tool-card-title" }, `待审批改卡申请 (${pending.length})`),
          bulkControls
        ),
        pending.map((req) => {
          const cardTitle = resolvePendingCardTitle(req, cardMap, seatMap);
          const requester = seatMap.get(req.seat) || "";
          const desc = describeCardChange(req.change);
          const canCancel = writable && req.seat === meId;

          const makeCancelBtn = () => {
            const cancelBtn = el("button", {
              type: "button",
              class: "btn-xs btn-ghost",
              "data-testid": `sheet-cancel-request-${req.id}`,
              onClick: () => runGuarded(cancelBtn, async () => {
                try {
                  await act("game.request_cancel", { id: req.id });
                  toast("已撤回待审核申请", "info");
                } catch (err) {
                  toast(err.message || "撤回申请失败", "error");
                }
              }),
            }, "撤回");
            return cancelBtn;
          };

          let actionControls;
          if (isCardAdmin) {
            const okBtn = el("button", { type: "button", class: "btn-xs btn-primary" }, "通过");
            const noBtn = el("button", { type: "button", class: "btn-xs btn-danger" }, "驳回");
            const reviewOne = async (approve) => {
              if (okBtn.disabled || noBtn.disabled) return;
              okBtn.disabled = noBtn.disabled = true;
              try {
                await act("game.review", { id: req.id, approve });
                toast(approve ? "已通过改卡申请" : "已驳回申请", approve ? "ok" : "info");
              } catch (err) {
                toast(err.message || (approve ? "审批失败" : "驳回失败"), "error");
                if (okBtn.isConnected) okBtn.disabled = false;
                if (noBtn.isConnected) noBtn.disabled = false;
              }
            };
            okBtn.addEventListener("click", () => reviewOne(true));
            noBtn.addEventListener("click", () => reviewOne(false));
            actionControls = el(
              "div",
              { style: { display: "flex", gap: "6px", marginTop: "4px", flexWrap: "wrap" } },
              okBtn,
              noBtn,
              canCancel ? makeCancelBtn() : null
            );
          } else {
            actionControls = el(
              "div",
              { style: { display: "flex", gap: "6px", alignItems: "center", marginTop: "4px", flexWrap: "wrap" } },
              el("span", { class: "badge badge-warn" }, "等待主持审核"),
              canCancel ? makeCancelBtn() : null
            );
          }

          return el(
            "div",
            { class: "archive-item" },
            el("div", { style: { fontSize: "12px", fontWeight: "600" } }, `${cardTitle}${requester ? ` · ${requester}` : ""}`),
            el("div", { class: "field-hint" }, desc),
            actionControls
          );
        })
      )
    );
  }

  return {
    el: root,
    update(view) {
      currentView = view;
      const cards = view?.game?.cards || [];
      const meId = view?.me?.id;
      const hasMyCard = cards.some((c) => c.id === meId || c.seat === meId);
      const writable = isRoomWritable(view) && view?.me?.role !== "observer";
      if (!writable && activeVaultDialog) {
        activeVaultDialog.close();
      }
      createMyCardBtn.hidden = hasMyCard || !writable;
      importVaultBtn.hidden = !writable;
      createNpcBtn.hidden = !hasPerm(view, "cards") || !writable;

      // Sync card picker options
      const pickerSig = cards.map((c) => `${c.id}:${c.name}:${c.npc ? 1 : 0}`).join("|");
      if (cardPicker.dataset.sig !== pickerSig) {
        cardPicker.dataset.sig = pickerSig;
        clear(cardPicker);
        if (!cards.length) {
          cardPicker.appendChild(el("option", { value: "" }, "暂无角色卡"));
        } else {
          for (const c of cards) {
            cardPicker.appendChild(el("option", { value: c.id }, `${c.name || c.id}${c.npc ? " [NPC]" : ""}`));
          }
        }
      }
      if (!selectedCardId || !cards.some((c) => c.id === selectedCardId)) {
        const mine = cards.find((c) => c.seat === meId);
        selectedCardId = mine ? mine.id : (cards[0]?.id || "");
      }
      if (cardPicker.value !== selectedCardId) {
        cardPicker.value = selectedCardId;
      }

      const activeCard = cards.find((c) => c.id === selectedCardId) || cards[0] || null;
      const digest = JSON.stringify({
        rs: normalizeRuleset(view),
        card: activeCard,
        npcAvatar: activeCard?.npc ? resolveCardAvatar(activeCard) : null,
        writable,
        isAdmin: hasPerm(view, "cards"),
      });
      if (digest !== lastRenderDigest) {
        lastRenderDigest = digest;
        renderCardDetail();
      }
      renderRequests(view);
    },
    destroy() {
      activeVaultDialog?.close();
      activeVaultDialog = null;
      if (activeAvatarDialog?.open) {
        try { activeAvatarDialog.close(); } catch {}
      }
      activeAvatarDialog = null;
    },
  };
}
