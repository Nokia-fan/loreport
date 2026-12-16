// Combat and character tools. All user content is inserted through textContent.
import {
  describeVaultImportChange,
  replacedCardEdits,
  resolvePendingCardTitle,
} from "./character-vault.js";
import { openImportFromVaultDialog } from "./character-vault-ui.js";
import { createMediaClient } from "./media-shared.js";
import { createAvatarNode, openAvatarDialog } from "./media-ui.js";

export function renderGame(container, ctx) {
  const { act, notify } = ctx;
  // A binding remembers the exact last observed bytes. Never overwrite a file
  // whose bytes changed outside this panel. Directory access is session-only.
  const bindings = new Map();
  const chosenFiles = new Map();
  let syncQueue = Promise.resolve();
  let latestView = ctx.view || {};
  let lastRuleset = null;
  let lastPanelSig = "";
  let dirty = true;
  let cardToolsInitialized = false;
  let lastEditedCardId = "";
  let activeImportDialog = null;
  let activeNpcAvatarDialog = null;
  const mediaApi = createMediaClient({ onAuthInvalid: ctx.onAuthInvalid });

  const RULESET_META = {
    coc: {
      badge: "CoC 规则",
      defaultSystem: "coc",
      defaultExpr: "1d100",
      diceHint:
        "CoC 百分检定：可从调查员卡读取技能或 SAN，支持奖惩骰与困难 / 极难成功判定。",
      combatHeading: "敏捷序与战斗轮",
      combatHint: "CoC 可按敏捷（DEX）录入行动序，或使用 1d100 裁定。",
      rosterHeading: "调查员卡与资源",
      exprPlaceholder: "骰式，如 1d100、1d6+1d4",
      targetPlaceholder: "目标技能值（可选）",
      attrPlaceholder: "调查员技能 / SAN（如 侦查、SAN）",
      stPlaceholder: "单行录卡，如 .st 力量60敏捷50 HP12 SAN55 侦查65",
      keyPlaceholder: "数值名称，如 HP / SAN / 侦查",
      sourcePlaceholder:
        "粘贴 CoC 调查员卡。支持 .st 数值行、属性技能、HP/SAN/MP/幸运，以及背景、随身物品、疯狂症状等栏目。",
      templateLabel: "填入 CoC 调查员模板",
      templateText:
        ".st 力量50体质50体型50敏捷50外貌50智力60意志60教育70 HP10 HP_MAX10 MP12 SAN60 幸运50 侦查60 图书馆60",
      systemOptions: [
        ["coc", "CoC 百分检定"],
        ["generic", "普通骰（伤害 / 理智）"],
      ],
      resourceOptions: [
        ["hp", "HP 生命"],
        ["san", "SAN 理智"],
        ["mp", "MP 魔法"],
        ["luck", "幸运"],
        ["ammo", "弹药"],
      ],
    },
    dnd: {
      badge: "D&D 规则",
      defaultSystem: "dnd",
      defaultExpr: "1d20",
      diceHint:
        "D&D 检定：支持 d20 优势 / 劣势、能力值修正或技能修正，并与 DC 难度对比。",
      combatHeading: "先攻与战斗轮",
      combatHint: "D&D 战斗按 1d20 + 敏捷修正排序，支持临时响应与代理单位。",
      rosterHeading: "冒险者卡与资源",
      exprPlaceholder: "骰式，如 1d20+5、2d6+3",
      targetPlaceholder: "难度等级 DC（可选）",
      attrPlaceholder: "角色属性 / 技能（如 STR、察觉）",
      stPlaceholder: "单行录卡，如 .st STR16 DEX14 HP24 AC16 法术位4",
      keyPlaceholder: "数值名称，如 HP / AC / 法术位",
      sourcePlaceholder:
        "粘贴 D&D 角色卡。支持六维属性、AC/HP、法术位、专长、法术与背包等栏目。",
      templateLabel: "填入 D&D 角色卡模板",
      templateText:
        ".st STR16 DEX14 CON14 INT10 WIS12 CHA10 HP24 HP_MAX24 AC16 法术位4",
      systemOptions: [
        ["dnd", "D&D 检定"],
        ["generic", "普通骰（伤害 / 治疗）"],
      ],
      resourceOptions: [
        ["hp", "HP 生命"],
        ["slots", "法术位"],
      ],
    },
    custom: {
      badge: "自定义规则",
      defaultSystem: "generic",
      defaultExpr: "1d20",
      diceHint:
        "自定义规则：完整支持普通目标值、CoC 百分检定与 D&D d20 检定。",
      combatHeading: "先攻与回合",
      combatHint: "",
      rosterHeading: "角色卡与资源",
      exprPlaceholder: "骰式，如 2d6+3",
      targetPlaceholder: "目标值 / DC（可选）",
      attrPlaceholder: "角色属性名（如 侦查、SAN、STR）",
      stPlaceholder: "单行录卡，如 .st 力量60敏捷50 HP12 SAN55",
      keyPlaceholder: "数值名称，如 HP",
      sourcePlaceholder:
        "粘贴角色卡。支持 .st 数值行、属性与技能，以及背包、法术、背景、秘密等栏目。未识别文字存入私密导入档案。",
      templateLabel: "",
      templateText: "",
      systemOptions: [
        ["generic", "普通（目标值及以上）"],
        ["coc", "CoC 百分检定"],
        ["dnd", "D&D 检定"],
      ],
      resourceOptions: [
        ["hp", "HP"],
        ["san", "SAN"],
        ["mp", "MP"],
        ["luck", "幸运"],
        ["ammo", "弹药"],
        ["slots", "法术位"],
      ],
    },
  };

  const inferRuleset = (ruleValue) => {
    const raw = String(ruleValue || "").trim().toLowerCase();
    if (!raw) return "custom";
    if (/^(coc|coc7|coc7e|call of cthulhu)$|克苏鲁|克蘇魯|\bcoc\b/.test(raw))
      return "coc";
    if (
      /^(dnd|d&d|dnd5e|5e|dungeons & dragons)$|龙与地下城|龍與地下城|\bdnd\b|d&d/.test(
        raw,
      )
    )
      return "dnd";
    return "custom";
  };

  const resolveRuleset = (view = latestView) => {
    const explicit = String(
      view?.ruleset || view?.settings?.ruleset || "",
    )
      .trim()
      .toLowerCase();
    if (explicit === "coc" || explicit === "dnd" || explicit === "custom") {
      return explicit;
    }
    return inferRuleset(view?.settings?.rule);
  };

  const archiveEqual = (a, b) => {
    if (
      !a ||
      !b ||
      typeof a !== "object" ||
      typeof b !== "object" ||
      Array.isArray(a) ||
      Array.isArray(b)
    )
      return false;
    const ak = Object.keys(a).sort(),
      bk = Object.keys(b).sort();
    return (
      ak.length === bk.length &&
      ak.every(
        (key, i) =>
          key === bk[i] && typeof a[key] === "string" && a[key] === b[key],
      )
    );
  };
  const coreEqual = (a, b) => {
    if (
      !a ||
      !b ||
      typeof a !== "object" ||
      typeof b !== "object" ||
      Array.isArray(a) ||
      Array.isArray(b)
    )
      return false;
    const ak = Object.keys(a).sort(),
      bk = Object.keys(b).sort();
    return (
      ak.length === bk.length &&
      ak.every((key, i) => key === bk[i] && a[key] === b[key])
    );
  };
  const snapshot = (card) =>
    JSON.stringify(
      {
        format: "loreport-card-v1",
        card: card.id,
        name: card.name,
        appearance: card.appearance,
        statuses: card.statuses,
        core: card.core,
        archive: card.archive,
        archiveVersion: card.archiveVersion,
      },
      null,
      2,
    ) + "\n";
  const filename = (card) =>
    "loreport-card-" +
    String(card.id).replace(/[^a-zA-Z0-9_-]/g, "_") +
    ".json";
  async function writeFile(handle, text) {
    const writable = await handle.createWritable();
    try {
      await writable.write(text);
      await writable.close();
    } catch (error) {
      try {
        await writable.abort();
      } catch {}
      throw error;
    }
  }

  const el = (tag, text, cls) => {
    const n = document.createElement(tag);
    if (text != null) n.textContent = text;
    if (cls) n.className = cls;
    return n;
  };
  const add = (parent, ...children) => {
    children.forEach((c) => parent.append(c));
    return parent;
  };
  const group = () => el("div", null, "game-group");
  const section = (title) => {
    const s = el("section", null, "game-section");
    const heading = el("h3", title);
    s.append(heading);
    container.append(s);
    return { el: s, heading };
  };
  const input = (placeholder, value = "", type = "text") => {
    const n = el("input");
    n.placeholder = placeholder;
    n.value = value;
    n.type = type;
    n.setAttribute("aria-label", placeholder);
    return n;
  };
  const select = (label, options = []) => {
    const n = el("select");
    n.setAttribute("aria-label", label);
    syncSelect(n, options);
    return n;
  };
  function syncSelect(selectEl, options, defaultIndex = 0) {
    const sig = JSON.stringify(options);
    if (selectEl.dataset.sig === sig) return false;
    const hadOptions = selectEl.options.length > 0;
    const previous = selectEl.value;
    selectEl.dataset.sig = sig;
    selectEl.replaceChildren(
      ...options.map(([value, text]) => {
        const option = el("option", text);
        option.value = String(value);
        return option;
      }),
    );
    if (hadOptions && options.some(([value]) => String(value) === previous)) {
      selectEl.value = previous;
    } else if (options.length) {
      const idx = Math.min(defaultIndex, options.length - 1);
      selectEl.value = String(options[idx][0]);
    }
    return true;
  }
  const button = (text, fn) => {
    const b = el("button", text);
    b.type = "button";
    b.addEventListener("click", async () => {
      b.disabled = true;
      try {
        await fn();
      } catch (err) {
        if (!err?._notified) notify?.(err.message || String(err), "error");
      } finally {
        b.disabled = false;
      }
    });
    return b;
  };

  function getState(view = latestView) {
    const g = view.game || {};
    const seats = view.seats || [];
    const me =
      typeof view.me === "object"
        ? view.me || {}
        : seats.find((s) => s.id === view.me) || {};
    const cards = g.cards || [];
    const units = g.initiative || [];
    const rolls = g.rolls || [];
    const permitted = (p) =>
      me.role === "kp" ||
      (me.role === "assistant" &&
        (me.permissions || []).some((x) => x === p || x === "*"));
    const writable =
      !view.archived &&
      !view.siteArchived &&
      view.kind !== "lounge" &&
      me.role !== "observer";
    return {
      view,
      g,
      seats,
      me,
      cards,
      units,
      rolls,
      writable,
      gmCombat: writable && permitted("combat"),
      gmCards: permitted("cards"),
    };
  }

  const run = (op, data, clientId) => {
    const { writable } = getState();
    if (!writable || latestView.archived || latestView.siteArchived)
      throw new Error("当前仅可查阅战役档案");
    return act("game." + op, data, clientId);
  };
  const needsCardApproval = () => {
    const { view, gmCards } = getState();
    return !gmCards && Boolean(view.settings?.cardApproval);
  };
  const runCardEdit = async (op, data, appliedMsg = "") => {
    const res = await run(op, data);
    if (res?.status === "pending" || res?.pending === true || needsCardApproval()) {
      notify?.("已提交角色卡变更申请，等待主持人审核后生效。", "info");
    } else if (appliedMsg) {
      notify?.(appliedMsg, "success");
    }
    return res;
  };
  const RESOURCE_LABELS = {
    hp: "HP",
    san: "SAN",
    mp: "MP",
    luck: "幸运",
    ammo: "弹药",
    slots: "法术位",
  };
  const clipText = (value, max = 48) => {
    const text = String(value ?? "").replace(/\s+/g, " ").trim();
    return text.length > max ? text.slice(0, max) + "…" : text;
  };
  const formatChangeSummary = (change) => {
    if (!change || typeof change !== "object") return "未知变更";
    if (Array.isArray(change.changes)) {
      const parts = change.changes.slice(0, 4).map(formatChangeSummary);
      const suffix = change.changes.length > 4 ? "…" : "";
      return `批量变更（${change.changes.length} 项）：${parts.join("；")}${suffix}`;
    }
    const vaultSummary = describeVaultImportChange(change);
    if (vaultSummary) return vaultSummary;
    const kind = change.kind;
    if (kind === "st_batch") {
      const entries = Array.isArray(change.entries) ? change.entries : [];
      const sample = entries
        .slice(0, 4)
        .map((e) => `${e?.key ?? ""}=${e?.value ?? ""}`)
        .join("、");
      const more = entries.length > 4 ? "…" : "";
      return `批量录卡（${entries.length} 项${sample ? `：${sample}${more}` : ""}）`;
    }
    if (kind === "core") {
      const key = change.key || "数值";
      const action = change.action || "set";
      if (action === "delta") {
        const num = Number(change.value);
        const signed =
          Number.isFinite(num) && num >= 0 ? `+${num}` : String(change.value);
        return `数值 ${key} ${signed}`;
      }
      if (action === "half") return `数值 ${key} 减半`;
      return `设置 ${key} = ${change.value}`;
    }
    if (kind === "archive") {
      if (change.remove === true) {
        return `删除栏目「${change.key || "未命名"}」`;
      }
      const preview = clipText(change.value);
      return `更新档案「${change.key || "未命名"}」${preview ? `：${preview}` : "（清空）"}`;
    }
    if (kind === "archive_sync") {
      const keys = Object.keys(change.archive || {});
      const list = keys.slice(0, 4).join("、") + (keys.length > 4 ? "…" : "");
      return `同步完整档案（${keys.length} 个栏目${list ? `：${list}` : ""}）`;
    }
    if (kind === "card_rename") {
      const nextName = change.name ?? change.to ?? "";
      return nextName ? `重命名角色卡 → ${nextName}` : "重命名角色卡";
    }
    if (kind === "card_delete") {
      return "删除角色卡";
    }
    if (kind === "item") {
      return `${change.action === "remove" ? "消耗 / 移除物品" : "获得物品"}「${change.item || ""}」`;
    }
    if (kind === "status") {
      if (change.remove) return `移除状态「${change.name || ""}」`;
      const rounds = Number(change.rounds);
      const duration = rounds > 0 ? `${rounds} 轮` : "持续";
      return `设置状态「${change.name || ""}」（${duration}${change.public ? "，公开" : ""}）`;
    }
    if (kind === "appearance") {
      const preview = clipText(change.value);
      return preview ? `更新公开外貌：${preview}` : "清空公开外貌";
    }
    if (kind === "resource_key") {
      const label = RESOURCE_LABELS[change.resource] || change.resource || "资源";
      return change.key
        ? `绑定资源「${label}」→ ${change.key}`
        : `重置资源「${label}」为默认`;
    }
    if (kind === "import") {
      const coreCount = Object.keys(change.core || {}).length;
      const archiveCount = Object.keys(change.archive || {}).length;
      return `拆解导入角色卡（${coreCount} 项数值、${archiveCount} 个栏目）`;
    }
    return Object.entries(change)
      .filter(([, val]) => val !== undefined && val !== null && val !== "")
      .map(([k, v]) => `${k}: ${typeof v === "object" ? "…" : v}`)
      .join("，") || "角色卡变更";
  };

  function syncKeyedList(parent, cache, items, getKey, getSig, build, update) {
    const seen = new Set();
    const ordered = [];
    for (const item of items) {
      const key = String(getKey(item));
      const sig = getSig(item);
      seen.add(key);
      let entry = cache.get(key);
      if (!entry) {
        entry = { el: build(item), sig };
        cache.set(key, entry);
      } else if (entry.sig !== sig) {
        update(entry.el, item);
        entry.sig = sig;
      }
      ordered.push(entry.el);
    }
    for (const [key, entry] of cache) {
      if (!seen.has(key)) {
        entry.el.remove();
        cache.delete(key);
      }
    }
    for (let i = 0; i < ordered.length; i++) {
      const node = ordered[i];
      if (parent.children[i] !== node) {
        parent.insertBefore(node, parent.children[i] || null);
      }
    }
  }

  // Persistent panel skeleton.
  container.replaceChildren();
  container.classList.add("game-panel");

  const heading = el("div", null, "game-heading");
  const headingBadges = el("div", null, "game-heading-badges");
  const rulesetBadge = el("span", "自定义规则", "game-badge game-ruleset-badge");
  rulesetBadge.dataset.gameRuleset = "";
  const modeBadge = el("span", "自由叙事", "game-badge");
  add(headingBadges, rulesetBadge, modeBadge);
  add(heading, el("h2", "战斗与角色"), headingBadges);
  const archivedHint = el(
    "p",
    "战役已封存，可查阅角色卡、骰点、战斗和台账。",
    "game-hint",
  );
  archivedHint.hidden = true;
  container.append(heading, archivedHint);

  // 1. Dice section.
  const diceSec = section("权威掷骰");
  const diceForm = group();
  const diceHint = el("p", RULESET_META.custom.diceHint, "game-hint");
  const expr = input("骰式，如 2d6+3", "1d20");
  const label = input("用途，如伤害、先攻");
  const system = select("规则", RULESET_META.custom.systemOptions);
  const target = input("目标值 / DC（可选）", "", "number");
  const rollCard = select("检定角色", [["", "使用手动目标值"]]);
  const attribute = input("角色属性名（如 侦查、SAN、STR）");
  const attributeMode = select("D&D 卡上数值类型", [
    ["score", "能力值，计算修正"],
    ["modifier", "直接使用技能修正"],
  ]);
  const bonus = select("奖惩骰", [
    ["0", "无奖惩骰"],
    ["1", "奖励骰 ×1"],
    ["2", "奖励骰 ×2"],
    ["-1", "惩罚骰 ×1"],
    ["-2", "惩罚骰 ×2"],
  ]);
  const advantage = select("优势或劣势", [
    ["normal", "普通"],
    ["advantage", "优势"],
    ["disadvantage", "劣势"],
  ]);
  const modifier = input("D&D 检定修正", "0", "number");
  const secret = select("骰点可见范围", [
    ["public", "公开"],
    ["self_gm", "暗骰（自己和主持团队）"],
  ]);
  const extraViewer = select("额外暗骰知情人", [["", "无额外知情人"]]);
  const initFlag = el("label");
  const initCheck = input("作为先攻收集", "", "checkbox");
  add(initFlag, initCheck, document.createTextNode("作为先攻收集"));
  const updateDiceRule = () => {
    const ruleset = resolveRuleset();
    const isCoc = ruleset !== "dnd" && system.value === "coc";
    const isDnd = ruleset !== "coc" && system.value === "dnd";
    bonus.hidden = !isCoc;
    attributeMode.hidden = !isDnd;
    advantage.hidden = !isDnd;
    modifier.hidden = !isDnd;
    extraViewer.hidden = secret.value !== "self_gm";
    initFlag.hidden = !Boolean(getState().g.collecting);
  };
  system.addEventListener("change", updateDiceRule);
  secret.addEventListener("change", updateDiceRule);

  const activeQuickCard = () => {
    const { cards, me } = getState();
    if (rollCard.value) {
      const picked = cards.find((c) => c.id === rollCard.value && c.core);
      if (picked) return picked;
    }
    return cards.find((c) => c.seat === me.id && !c.npc && c.core) || null;
  };
  const findCoreKey = (card, candidates) => {
    if (!card?.core) return null;
    const keys = Object.keys(card.core);
    for (const wanted of candidates) {
      const exact = keys.find(
        (key) => key.toLowerCase() === wanted.toLowerCase(),
      );
      if (exact) return exact;
    }
    return null;
  };
  const quickVisibilityPayload = () => ({
    visibility: secret.value,
    ...(secret.value === "self_gm" && extraViewer.value
      ? { audience: [extraViewer.value] }
      : {}),
  });
  const quickCocAttrRoll = (candidates, rollLabel) => {
    const card = activeQuickCard();
    const key = findCoreKey(card, candidates);
    return run("roll", {
      expression: "1d100",
      system: "coc",
      label: rollLabel,
      bonus: bonus.hidden ? "0" : bonus.value,
      ...(card && key ? { card: card.id, attribute: key } : {}),
      ...quickVisibilityPayload(),
    });
  };
  const makeQuickRow = (rulesetKey, caption, buttons) => {
    const wrap = el("div", null, "game-quick-rolls");
    wrap.dataset.rulesetOnly = rulesetKey;
    wrap.append(el("span", caption, "game-quick-label"), ...buttons);
    return wrap;
  };
  const cocQuickRolls = makeQuickRow("coc", "CoC 快捷检定", [
    button("1d100 技能", () =>
      run("roll", {
        expression: "1d100",
        system: "coc",
        label: "CoC 技能检定",
        bonus: bonus.hidden ? "0" : bonus.value,
        ...quickVisibilityPayload(),
      }),
    ),
    button("SAN 检定", () => quickCocAttrRoll(["SAN", "理智"], "SAN 理智检定")),
    button("幸运检定", () =>
      quickCocAttrRoll(["幸运", "LUCK", "幸運"], "幸运检定"),
    ),
    button("1d6 理智/伤害", () =>
      run("roll", {
        expression: "1d6",
        system: "generic",
        label: "CoC 1d6",
        ...quickVisibilityPayload(),
      }),
    ),
    button("疯狂症状 1d10", () =>
      run("roll", {
        expression: "1d10",
        system: "generic",
        label: "CoC 疯狂症状表",
        ...quickVisibilityPayload(),
      }),
    ),
  ]);
  const dndModifierValue = () => {
    if (modifier.hidden) return 0;
    const raw = String(modifier.value ?? "").trim();
    return raw === "" ? 0 : raw;
  };
  const dndQuickRolls = makeQuickRow("dnd", "D&D 快捷掷骰", [
    button("1d20 检定", () =>
      run("roll", {
        expression: "1d20",
        system: "dnd",
        advantage: "normal",
        modifier: dndModifierValue(),
        label: "D&D 检定",
        ...quickVisibilityPayload(),
      }),
    ),
    button("优势 d20", () =>
      run("roll", {
        expression: "1d20",
        system: "dnd",
        advantage: "advantage",
        modifier: dndModifierValue(),
        label: "D&D 优势检定",
        ...quickVisibilityPayload(),
      }),
    ),
    button("劣势 d20", () =>
      run("roll", {
        expression: "1d20",
        system: "dnd",
        advantage: "disadvantage",
        modifier: dndModifierValue(),
        label: "D&D 劣势检定",
        ...quickVisibilityPayload(),
      }),
    ),
    button("先攻 1d20", () =>
      run("roll", {
        expression: "1d20",
        system: "dnd",
        label: "先攻",
        initiative: Boolean(getState().g.collecting),
        ...quickVisibilityPayload(),
      }),
    ),
    button("1d8 伤害", () =>
      run("roll", {
        expression: "1d8",
        system: "generic",
        label: "D&D 伤害",
        ...quickVisibilityPayload(),
      }),
    ),
    button("2d6 伤害", () =>
      run("roll", {
        expression: "2d6",
        system: "generic",
        label: "D&D 伤害",
        ...quickVisibilityPayload(),
      }),
    ),
  ]);
  const customQuickRolls = makeQuickRow("custom", "快捷掷骰", [
    button("1d100", () =>
      run("roll", {
        expression: "1d100",
        system: "coc",
        label: "1d100",
        ...quickVisibilityPayload(),
      }),
    ),
    button("1d20", () =>
      run("roll", {
        expression: "1d20",
        system: "dnd",
        label: "1d20",
        ...quickVisibilityPayload(),
      }),
    ),
    button("2d6", () =>
      run("roll", {
        expression: "2d6",
        system: "generic",
        label: "2d6",
        ...quickVisibilityPayload(),
      }),
    ),
    button("1d6", () =>
      run("roll", {
        expression: "1d6",
        system: "generic",
        label: "1d6",
        ...quickVisibilityPayload(),
      }),
    ),
  ]);

  const rollData = () => ({
    expression: expr.value,
    label: label.value,
    system: system.value,
    ...(target.value !== "" ? { target: target.value } : {}),
    ...(system.value === "coc" && !bonus.hidden ? { bonus: bonus.value } : {}),
    ...(system.value === "dnd" && !advantage.hidden
      ? { advantage: advantage.value, modifier: dndModifierValue() }
      : {}),
    ...(rollCard.value && attribute.value
      ? {
          card: rollCard.value,
          attribute: attribute.value,
          ...(system.value === "dnd" ? { attributeMode: attributeMode.value } : {}),
        }
      : {}),
    visibility: secret.value,
    ...(secret.value === "self_gm" && extraViewer.value
      ? { audience: [extraViewer.value] }
      : {}),
    initiative: Boolean(getState().g.collecting && initCheck.checked),
  });
  add(
    diceForm,
    diceHint,
    cocQuickRolls,
    dndQuickRolls,
    customQuickRolls,
    expr,
    label,
    system,
    target,
    rollCard,
    attribute,
    attributeMode,
    bonus,
    advantage,
    modifier,
    secret,
    extraViewer,
    initFlag,
    button("掷骰", () => run("roll", rollData())),
  );
  const rollList = el("div", null, "game-list");
  let lastRollsSig = "";
  const contestWrap = group();
  const r1 = select("对抗第一方");
  const r2 = select("对抗第二方");
  add(
    contestWrap,
    r1,
    r2,
    button("比较对抗", () =>
      run("contest", { first: r1.value, second: r2.value }),
    ),
  );
  contestWrap.hidden = true;
  add(diceSec.el, diceForm, rollList, contestWrap);

  // 2. Combat & initiative section.
  const combatSec = section("先攻与回合");
  const combatRuleHint = el("p", "", "game-hint");
  combatRuleHint.hidden = true;
  const gmCombatBtns = group();
  const modeBtn = button("进入战斗轮", () =>
    run("mode", {
      mode: getState().g.mode === "combat" ? "free" : "combat",
    }),
  );
  const nextBtn = button("推进下一回合", () => run("next", {}));
  const collectBtn = button("开启先攻收集", () =>
    run("collect", { enabled: !getState().g.collecting }),
  );
  add(gmCombatBtns, modeBtn, nextBtn, collectBtn);
  const reactionBadge = el("p", "", "game-badge");
  reactionBadge.hidden = true;
  const endReactionBtn = button("完成临时响应", () => {
    const activeSeat = getState().g.reaction?.seat;
    return run(
      "reaction",
      activeSeat ? { seat: activeSeat, complete: true } : { complete: true },
    );
  });
  endReactionBtn.hidden = true;
  const endTurnBtn = button("结束当前行动", () => run("end_turn", {}));
  endTurnBtn.hidden = true;
  const endedHint = el("p", "当前行动已结束，主持人可推进先攻。", "game-hint");
  endedHint.hidden = true;
  const initList = el("ol", null, "game-initiative");
  let lastInitSig = "";

  const gmCombatForms = group();
  const unitName = input("单位名");
  const unitScore = input("先攻值", "0", "number");
  const unitOwner = select("所属席位", [["", "NPC / 环境"]]);
  const unitController = select("代理人", [["", "主持人"]]);
  const linkedCard = select("关联 NPC 卡", [["", "不关联"]]);
  const hiddenLabel = el("label");
  const hiddenCheck = input("隐藏伏兵", "", "checkbox");
  add(hiddenLabel, hiddenCheck, document.createTextNode("隐藏伏兵"));
  const batch = el("textarea");
  batch.placeholder = "批量添加：每行“单位名,先攻值”，可在末尾加 ,隐藏";
  batch.setAttribute("aria-label", "批量先攻单位");
  const autoInitBtn = button("为所有单位代掷先攻（1d20）", () =>
    run("initiative_auto", {
      ids: getState().units.map((u) => u.id),
      expression: resolveRuleset() === "coc" ? "1d100" : "1d20",
    }),
  );
  autoInitBtn.hidden = true;
  const initRollWrap = group();
  const initUnitSelect = select("先攻单位");
  const initRollSelect = select("先攻骰");
  add(
    initRollWrap,
    initUnitSelect,
    initRollSelect,
    button("将骰点录入先攻", () =>
      run("initiative_roll", {
        id: initUnitSelect.value,
        roll: initRollSelect.value,
      }),
    ),
  );
  initRollWrap.hidden = true;
  const reactionSeat = select("响应席位");
  const reactionReason = input("响应原因");
  const macroName = input("规则宏名称");
  const macroExpr = input("宏骰式", "1d20");
  const macroVisibility = select("宏可见范围", [
    ["public", "公开规则宏"],
    ["gm", "仅主持团队"],
  ]);
  add(
    gmCombatForms,
    unitName,
    unitScore,
    unitOwner,
    unitController,
    linkedCard,
    hiddenLabel,
    button("添加单位", async () => {
      await run("unit", {
        name: unitName.value,
        score: unitScore.value,
        seat: unitOwner.value || null,
        controller: unitController.value || null,
        card: linkedCard.value || null,
        hidden: hiddenCheck.checked,
      });
      unitName.value = "";
      unitScore.value = "0";
      hiddenCheck.checked = false;
    }),
    batch,
    button("批量添加单位", async () => {
      const parsed = batch.value
        .split("\n")
        .filter((x) => x.trim())
        .map((line) => {
          const [name, score, flag] = line
            .split(/[,，]/)
            .map((x) => x.trim());
          return { name, score: score || "0", hidden: flag === "隐藏" };
        });
      if (!parsed.length) throw new Error("请输入至少一个先攻单位");
      await run("unit_batch", { units: parsed });
      batch.value = "";
    }),
    autoInitBtn,
    initRollWrap,
    reactionSeat,
    reactionReason,
    button("点名临时响应", () =>
      run("reaction", {
        seat: reactionSeat.value,
        reason: reactionReason.value,
      }),
    ),
    button("完成响应", () => {
      const activeSeat = getState().g.reaction?.seat;
      return run(
        "reaction",
        activeSeat ? { seat: activeSeat, complete: true } : { complete: true },
      );
    }),
    button("返回中立主持", () => run("proxy", { id: null })),
    macroName,
    macroExpr,
    macroVisibility,
    button("保存规则宏", () =>
      run("macro", {
        name: macroName.value,
        expression: macroExpr.value,
        visibility: macroVisibility.value,
      }),
    ),
    button("删除规则宏", () =>
      run("macro", { name: macroName.value, delete: true }),
    ),
  );
  const macrosHint = el("p", "", "game-hint");
  macrosHint.hidden = true;
  add(
    combatSec.el,
    combatRuleHint,
    gmCombatBtns,
    reactionBadge,
    endReactionBtn,
    endTurnBtn,
    endedHint,
    initList,
    gmCombatForms,
    macrosHint,
  );

  // 3. Roster & character cards section.
  const rosterSec = section("角色卡与资源");
  const cardsWrap = group();
  const cardNodes = new Map();

  const renderCardBody = (box, c) => {
    const openDetails = new Set(
      Array.from(
        box.querySelectorAll("details[open][data-game-detail]"),
        (node) => node.dataset.gameDetail,
      ),
    );
    const { writable, gmCards } = getState();
    box.replaceChildren();
    if (c.npc) {
      const head = el("div", null, "game-card-head");
      head.append(
        createAvatarNode({
          url: c.avatar || null,
          name: c.name || "NPC",
          fallbackText: c.name || "N",
          kind: "npc",
          size: "sm",
          testId: `game-npc-avatar-${c.id}`,
        }),
        el("h4", c.name + " · NPC"),
      );
      if (writable && gmCards) {
        const avBtn = el(
          "button",
          c.avatar ? "更换头像" : "设置头像",
          "game-npc-avatar-btn",
        );
        avBtn.type = "button";
        avBtn.dataset.testid = `game-npc-avatar-btn-${c.id}`;
        avBtn.addEventListener("click", () => {
          if (activeNpcAvatarDialog?.open) {
            try {
              activeNpcAvatarDialog.close();
            } catch {}
          }
          const roomId = ctx.roomId || latestView.id || "";
          activeNpcAvatarDialog = openAvatarDialog({
            title: `NPC 头像 · ${c.name}`,
            subtitle:
              "更改后仅应用于后续以该 NPC 身份发送的新消息，已发历史消息快照不变。",
            currentUrl: c.avatar || null,
            fallbackText: c.name || "N",
            kind: "npc",
            variant: "classic",
            triggerEl: avBtn,
            onAuthInvalid: ctx.onAuthInvalid,
            onUpload: (file, opts) =>
              mediaApi.uploadCardAvatar(roomId, c.id, file, opts),
            onReset: () => mediaApi.deleteCardAvatar(roomId, c.id),
            onSaved: (_res, { action }) => {
              notify?.(
                action === "reset" ? "已恢复默认 NPC 头像" : "NPC 头像已更新",
                "success",
              );
            },
          });
        });
        head.append(avBtn);
      }
      box.append(head);
    } else {
      add(box, el("h4", c.name));
    }
    if (c.appearance) add(box, el("p", "外貌：" + c.appearance));
    if (c.core) {
      const values = Object.entries(c.core)
        .map(([k, v]) => `${k}: ${v}`)
        .join(" · ");
      add(box, el("p", values || "尚未录入数值"));
    } else {
      add(
        box,
        el(
          "p",
          c.condition ||
            (c.hp != null
              ? `HP ${c.hp}${c.hpMax != null ? " / " + c.hpMax : ""}`
              : "数值未公开"),
        ),
      );
    }
    if (c.statuses?.length) {
      add(
        box,
        el(
          "p",
          "状态：" +
            c.statuses
              .map(
                (s) =>
                  `${s.name}${s.expired ? "（已到期）" : s.rounds ? `（${s.rounds}轮）` : ""}`,
              )
              .join("、"),
        ),
      );
    }
    Object.entries(c.archive || {}).forEach(([k, v]) => {
      const d = el("details");
      d.dataset.gameDetail = JSON.stringify([c.id, k]);
      d.open = openDetails.has(d.dataset.gameDetail);
      const bodyP = el("p", v, writable && c.core ? "game-archive-body" : "");
      add(d, el("summary", k), bodyP);
      if (writable && c.core) {
        bodyP.title = "点击载入到编辑器";
        bodyP.addEventListener("click", () => {
          if (window.getSelection?.()?.toString()) return;
          loadArchiveSection(c.id, k);
        });
        const loadBtn = el("button", "载入到编辑器", "game-archive-load");
        loadBtn.type = "button";
        loadBtn.addEventListener("click", (ev) => {
          ev.stopPropagation();
          loadArchiveSection(c.id, k);
        });
        d.append(loadBtn);
      }
      box.append(d);
    });
  };

  const createMyCardWrap = group();
  const newName = input("角色名");
  add(
    createMyCardWrap,
    newName,
    button("创建我的角色卡", () =>
      run("card_create", { name: newName.value || getState().me.name }),
    ),
  );
  createMyCardWrap.hidden = true;

  const openVaultImport = () => {
    const { view, writable } = getState();
    if (!writable) return;
    activeImportDialog?.close?.();
    activeImportDialog = openImportFromVaultDialog({
      roomId: ctx.roomId || view.id || "",
      view,
      act: ctx.rawAct || ctx.act,
      ...(ctx.actionId ? { actionId: ctx.actionId } : {}),
      notify: ctx.notify,
      variant: "classic",
      onAuthInvalid: ctx.onAuthInvalid,
      onImported: () => {
        activeImportDialog = null;
      },
    });
  };
  const vaultImportBar = el("div", null, "game-vault-import-bar");
  const vaultImportBtn = el("button", "从个人卡库带入", "game-vault-import-btn");
  vaultImportBtn.type = "button";
  vaultImportBtn.dataset.testid = "sheet-import-vault";
  vaultImportBtn.dataset.action = "import-vault";
  vaultImportBtn.addEventListener("click", openVaultImport);
  const vaultImportHint = el(
    "span",
    "可从大厅个人卡库带入角色卡（独立副本，不跨团影响）。",
    "game-hint",
  );
  add(vaultImportBar, vaultImportBtn, vaultImportHint);
  vaultImportBar.hidden = true;

  const createNpcWrap = group();
  const npcName = input("NPC 名称");
  const npcId = input("NPC 单位 ID（可选）");
  const npcVisWrap = group();
  const npcSelect = select("NPC 卡");
  add(
    npcVisWrap,
    npcSelect,
    button("公开 NPC 卡外观与公开状态", () =>
      run("card_visibility", { card: npcSelect.value, public: true }),
    ),
    button("随先攻自动展示 NPC", () =>
      run("card_visibility", { card: npcSelect.value, public: false }),
    ),
  );
  npcVisWrap.hidden = true;
  add(
    createNpcWrap,
    npcName,
    npcId,
    button("创建 NPC 卡", () =>
      run("card_create", {
        name: npcName.value,
        id: npcId.value || undefined,
        seat: null,
        npc: true,
      }),
    ),
    npcVisWrap,
  );
  createNpcWrap.hidden = true;

  const cardToolsWrap = group();
  const cardSelect = select("角色卡");
  const st = input("单行录卡，如 .st 力量60敏捷50 HP12 SAN55");
  const templateFillBtn = button("填入角色卡模板", () => {
    const meta = RULESET_META[resolveRuleset()];
    if (!meta?.templateText) return;
    st.value = meta.templateText;
    st.focus();
  });
  templateFillBtn.dataset.action = "fill-sheet-template";
  templateFillBtn.hidden = true;
  const keyInput = input("数值名称，如 HP", "HP");
  const amountInput = input("数值", "0", "number");
  const actionSelect = select("数值操作", [
    ["delta", "增减"],
    ["set", "设为"],
    ["half", "减半"],
  ]);
  const selectedCard = () =>
    getState().cards.find((c) => c.id === cardSelect.value);
  const resource = select("资源类型", [
    ["hp", "HP"],
    ["san", "SAN"],
    ["mp", "MP"],
    ["luck", "幸运"],
    ["ammo", "弹药"],
    ["slots", "法术位"],
  ]);
  const configured = input("快捷键对应数值名称，留空使用默认");
  configured.maxLength = 80;
  const resourceState = el("span", null, "game-hint");
  resourceState.setAttribute("role", "status");
  const resourceKey = () => selectedCard()?.resources?.[resource.value];
  const quickChange = (value) => {
    const existing = resourceKey();
    if (!existing) throw new Error("请先录入该资源的数值");
    return runCardEdit("change", {
      card: cardSelect.value,
      change: { kind: "core", key: existing, action: "delta", value },
    });
  };
  const less = button("资源 −1", () => quickChange(-1));
  const more = button("资源 +1", () => quickChange(1));
  const updateShortcuts = (resetInput = false) => {
    const selected = selectedCard();
    const existing = resourceKey();
    if (resetInput)
      configured.value = selected?.resourceKeys?.[resource.value] || "";
    resourceState.textContent = existing
      ? `${existing}：${selected.core[existing]}`
      : "尚未录入该资源";
    less.disabled = more.disabled = !existing;
  };
  const syncCardEditorFields = (resetArchive = true) => {
    const selected = selectedCard();
    appearanceInput.value = selected?.appearance || "";
    if (resetArchive) {
      fieldInput.value = "";
      contentInput.value = "";
    }
    lastEditedCardId = selected?.id || "";
  };
  const loadArchiveSection = (cardId, sectionKey) => {
    const card = getState().cards.find((x) => x.id === cardId && x.core);
    if (!card) return;
    if (cardSelect.value !== card.id) {
      cardSelect.value = card.id;
      updateShortcuts(true);
      syncCardEditorFields(false);
    }
    fieldInput.value = sectionKey;
    contentInput.value = card.archive?.[sectionKey] ?? "";
    contentInput.focus();
    notify?.(`已载入「${card.name} · ${sectionKey}」到编辑器`, "info");
  };
  cardSelect.addEventListener("change", () => {
    updateShortcuts(true);
    syncCardEditorFields(true);
  });
  resource.addEventListener("change", () => updateShortcuts(true));

  const shortcuts = el("div", null, "game-resource");
  add(
    shortcuts,
    resource,
    resourceState,
    less,
    more,
    configured,
    button("保存资源对应数值", () =>
      runCardEdit(
        "change",
        {
          card: cardSelect.value,
          change: {
            kind: "resource_key",
            resource: resource.value,
            key: configured.value,
          },
        },
        "资源快捷键已更新。",
      ),
    ),
  );
  const statusInput = input("状态名称");
  const roundsInput = input("持续轮数（0 为持续）", "0", "number");
  const statusVisibility = el("label");
  const publicStatus = input("向同桌公开状态", "", "checkbox");
  add(
    statusVisibility,
    publicStatus,
    document.createTextNode("向同桌公开状态"),
  );
  const appearanceInput = input("公开外貌，留空可清除");
  appearanceInput.maxLength = 2000;

  const settleWrap = group();
  const settleRoll = select("伤害或治疗骰");
  const settleDirection = select("结算方式", [
    ["damage", "扣减"],
    ["heal", "增加"],
  ]);
  add(
    settleWrap,
    settleRoll,
    settleDirection,
    button("结算骰点到数值", () =>
      runCardEdit(
        "settle",
        {
          card: cardSelect.value,
          roll: settleRoll.value,
          key: keyInput.value,
          direction: settleDirection.value,
        },
        "已将骰点结算到数值。",
      ),
    ),
  );
  settleWrap.hidden = true;

  const fieldInput = input("档案栏目，如背包、背景");
  const contentInput = el("textarea");
  contentInput.placeholder = "栏目内容";
  contentInput.setAttribute("aria-label", "栏目内容");
  const itemInput = input("物品名称，如治疗药水");
  const recipientSelect = select("分享给");
  const sourceInput = el("textarea");
  sourceInput.placeholder =
    "粘贴角色卡。支持 .st 数值行、属性与技能，以及背包、法术、背景、秘密等栏目。未识别文字存入私密导入档案。";
  sourceInput.maxLength = 30000;
  sourceInput.setAttribute("aria-label", "导入角色卡");

  add(
    cardToolsWrap,
    cardSelect,
    st,
    templateFillBtn,
    button("批量录卡", () =>
      runCardEdit("st", { card: cardSelect.value, text: st.value }, "批量录卡已生效。"),
    ),
    el("h4", "数值与状态"),
    keyInput,
    amountInput,
    actionSelect,
    button("提交数值变更", () =>
      runCardEdit(
        "change",
        {
          card: cardSelect.value,
          change: {
            kind: "core",
            key: keyInput.value,
            action: actionSelect.value,
            value: amountInput.value,
          },
        },
        "数值变更已生效。",
      ),
    ),
    shortcuts,
    statusInput,
    roundsInput,
    statusVisibility,
    button("设置状态", () =>
      runCardEdit(
        "change",
        {
          card: cardSelect.value,
          change: {
            kind: "status",
            name: statusInput.value,
            rounds: roundsInput.value,
            public: publicStatus.checked,
          },
        },
        "状态已更新。",
      ),
    ),
    appearanceInput,
    button("更新公开外貌", () =>
      runCardEdit(
        "change",
        {
          card: cardSelect.value,
          change: { kind: "appearance", value: appearanceInput.value },
        },
        "公开外貌已更新。",
      ),
    ),
    button("移除状态", () =>
      runCardEdit(
        "change",
        {
          card: cardSelect.value,
          change: {
            kind: "status",
            name: statusInput.value,
            rounds: 0,
            remove: true,
          },
        },
        "状态已移除。",
      ),
    ),
    settleWrap,
    fieldInput,
    contentInput,
    button("更新栏目", () =>
      runCardEdit(
        "change",
        {
          card: cardSelect.value,
          change: {
            kind: "archive",
            key: fieldInput.value,
            value: contentInput.value,
          },
        },
        "档案栏目已更新。",
      ),
    ),
    itemInput,
    button("获得物品", () =>
      runCardEdit(
        "change",
        {
          card: cardSelect.value,
          change: { kind: "item", action: "add", item: itemInput.value },
        },
        "已添加到背包。",
      ),
    ),
    button("消耗 / 移除物品", () =>
      runCardEdit(
        "change",
        {
          card: cardSelect.value,
          change: { kind: "item", action: "remove", item: itemInput.value },
        },
        "已从背包移除。",
      ),
    ),
    recipientSelect,
    button("分享栏目", () =>
      run("share", {
        card: cardSelect.value,
        key: fieldInput.value,
        seats: [recipientSelect.value],
      }),
    ),
    button("撤销栏目分享", () =>
      run("share", { card: cardSelect.value, key: fieldInput.value, seats: [] }),
    ),
    sourceInput,
    button("拆解导入", () =>
      runCardEdit(
        "import",
        { card: cardSelect.value, text: sourceInput.value },
        "角色卡拆解导入已生效。",
      ),
    ),
  );
  cardToolsWrap.hidden = true;
  add(
    rosterSec.el,
    cardsWrap,
    createMyCardWrap,
    vaultImportBar,
    createNpcWrap,
    cardToolsWrap,
  );

  // 4. Local full character card section.
  const localSec = section("本地完整角色卡");
  localSec.el.hidden = true;
  const getMyCard = () => {
    const { cards, me } = getState();
    return cards.find(
      (c) => c.seat === me.id && !c.npc && c.core && c.archiveVersion,
    );
  };
  const localWriteWrap = group();
  const fileInput = document.createElement("input");
  fileInput.type = "file";
  fileInput.accept = ".json,application/json";
  fileInput.setAttribute("aria-label", "读取本地完整卡");
  const selectedFile = el("span", "尚未选择文件", "game-hint");
  fileInput.addEventListener("change", () => {
    const card = getMyCard();
    const picked = fileInput.files?.[0];
    if (card && picked) {
      chosenFiles.set(card.id, picked);
      selectedFile.textContent = picked.name;
    }
  });
  let dirButton = null;
  const updateDirButtonLabel = () => {
    if (!dirButton) return;
    const card = getMyCard();
    dirButton.textContent =
      card && bindings.has(card.id) ? "重新选择同步目录" : "选择目录并自动同步";
  };

  async function refreshFiles() {
    for (const card of latestView.game?.cards || []) {
      const binding = bindings.get(card.id);
      if (!binding || !card.core || !card.archiveVersion) continue;
      try {
        const text = await (await binding.handle.getFile()).text();
        if (text !== binding.baseline) {
          bindings.delete(card.id);
          updateDirButtonLabel();
          notify?.(
            `本地角色卡 ${card.name} 已被修改，自动同步已暂停；请导入本地卡或重新选择目录。`,
          );
          continue;
        }
        const next = snapshot(card);
        if (next !== text) {
          await writeFile(binding.handle, next);
          binding.baseline = next;
        }
      } catch (error) {
        bindings.delete(card.id);
        updateDirButtonLabel();
        notify?.(`本地角色卡同步已暂停：${error.message || error}`);
      }
    }
  }

  add(
    localWriteWrap,
    fileInput,
    selectedFile,
    button("提交本地档案修改", async () => {
      const myCard = getMyCard();
      if (!myCard) throw new Error("角色卡已不可用");
      const selected = chosenFiles.get(myCard.id);
      if (!selected) throw new Error("请先选择本地角色卡 JSON");
      let parsed;
      try {
        parsed = JSON.parse(await selected.text());
      } catch {
        throw new Error("本地文件不是有效 JSON");
      }
      if (
        parsed.format !== "loreport-card-v1" ||
        parsed.card !== myCard.id ||
        typeof parsed.archiveVersion !== "string" ||
        !parsed.archive ||
        typeof parsed.archive !== "object" ||
        Array.isArray(parsed.archive)
      )
        throw new Error("文件格式或角色不匹配");
      await runCardEdit(
        "card_sync",
        {
          card: myCard.id,
          base: parsed.archiveVersion,
          archive: parsed.archive,
        },
        "本地档案已同步。",
      );
    }),
  );
  if ("showDirectoryPicker" in window) {
    dirButton = button("选择目录并自动同步", async () => {
      const dir = await window.showDirectoryPicker({ mode: "readwrite" });
      const current = getMyCard();
      if (!current?.archiveVersion) throw new Error("角色卡已不可用");
      let handle,
        existed = true;
      try {
        handle = await dir.getFileHandle(filename(current));
      } catch (error) {
        if (error.name !== "NotFoundError") throw error;
        existed = false;
        handle = await dir.getFileHandle(filename(current), { create: true });
      }
      if (!existed) {
        if ((await handle.getFile()).size !== 0)
          throw new Error("目录中的角色卡刚刚发生变化，未覆盖");
        const fresh = snapshot(current);
        await writeFile(handle, fresh);
        bindings.set(current.id, { handle, baseline: fresh });
      } else {
        const text = await (await handle.getFile()).text();
        let existing;
        try {
          existing = JSON.parse(text);
        } catch {
          throw new Error(
            "目录中已有无法解析的卡文件，未覆盖；请先备份或导入",
          );
        }
        if (
          existing.format !== "loreport-card-v1" ||
          existing.card !== current.id ||
          existing.archiveVersion !== current.archiveVersion ||
          !archiveEqual(existing.archive, current.archive) ||
          !coreEqual(existing.core, current.core)
        )
          throw new Error(
            "目录中已有不同的本地修改，未覆盖；请先导入并处理冲突",
          );
        bindings.set(current.id, { handle, baseline: text });
      }
      updateDirButtonLabel();
      notify?.("目录同步已开启；检测到外部修改时会暂停。");
      syncQueue = syncQueue.then(() => refreshFiles());
    });
    add(
      localWriteWrap,
      dirButton,
      el("p", "目录授权只在当前页面有效；重新打开后请重新选择。", "game-hint"),
    );
  } else {
    add(
      localWriteWrap,
      el(
        "p",
        "当前浏览器不支持目录同步，请使用下载和导入进行手动同步。",
        "game-hint",
      ),
    );
  }
  add(
    localSec.el,
    el(
      "p",
      "下载完整卡以离线保存；导入离线修改时会校验版本。数值以服务器为准，导入只更新文字档案。",
      "game-hint",
    ),
    button("下载完整卡", () => {
      const myCard = getMyCard();
      if (!myCard) return;
      const blob = new Blob([snapshot(myCard)], {
        type: "application/json;charset=utf-8",
      });
      const url = URL.createObjectURL(blob),
        link = document.createElement("a");
      link.href = url;
      link.download = filename(myCard);
      link.click();
      setTimeout(() => URL.revokeObjectURL(url), 1000);
    }),
    localWriteWrap,
  );

  // 5. Pending review section.
  const pendingSec = section("待审核变更");
  pendingSec.el.hidden = true;
  const pendingWrap = group();
  pendingSec.el.append(pendingWrap);
  let lastPendingSig = "";

  // 6. Ledger section.
  const ledgerSec = section("变动台账");
  ledgerSec.el.hidden = true;
  const ledgerWrap = group();
  ledgerSec.el.append(ledgerWrap);
  const ledgerNodes = new Map();

  const buildLedgerNode = (item) => {
    if (item.hasDetail) {
      const detail = el("details", null, "game-ledger-detail");
      detail.dataset.gameDetail = `ledger-${item.id}`;
      add(detail, el("summary", item.title), el("pre", item.detailText));
      return detail;
    }
    return el("p", item.title);
  };
  const updateLedgerNode = (node, item) => {
    if (item.hasDetail && node.tagName === "DETAILS") {
      node.querySelector("summary").textContent = item.title;
      node.querySelector("pre").textContent = item.detailText;
    } else if (!item.hasDetail && node.tagName === "P") {
      node.textContent = item.title;
    } else {
      const replacement = buildLedgerNode(item);
      node.replaceWith(replacement);
      ledgerNodes.get(String(item.id)).el = replacement;
    }
  };

  function syncDom() {
    const {
      view,
      g,
      seats,
      me,
      cards,
      units,
      rolls,
      writable,
      gmCombat,
      gmCards,
    } = getState();

    const ruleset = resolveRuleset(view);
    const meta = RULESET_META[ruleset] || RULESET_META.custom;
    container.dataset.ruleset = ruleset;
    rulesetBadge.textContent = meta.badge;
    rulesetBadge.className = `game-badge game-ruleset-badge ruleset-${ruleset}`;
    if (diceHint.textContent !== meta.diceHint)
      diceHint.textContent = meta.diceHint;
    cocQuickRolls.hidden = ruleset !== "coc";
    dndQuickRolls.hidden = ruleset !== "dnd";
    customQuickRolls.hidden = ruleset !== "custom";
    const rulesetChanged = ruleset !== lastRuleset;
    if (rulesetChanged) {
      lastRuleset = ruleset;
    }
    syncSelect(system, meta.systemOptions, 0);
    if (rulesetChanged) {
      system.value = meta.defaultSystem;
      if (
        document.activeElement !== expr &&
        (!expr.value || expr.value === "1d20" || expr.value === "1d100")
      ) {
        expr.value = meta.defaultExpr;
      }
      if (
        document.activeElement !== macroExpr &&
        (!macroExpr.value ||
          macroExpr.value === "1d20" ||
          macroExpr.value === "1d100")
      ) {
        macroExpr.value = meta.defaultExpr;
      }
    }
    expr.placeholder = meta.exprPlaceholder;
    target.placeholder = meta.targetPlaceholder;
    attribute.placeholder = meta.attrPlaceholder;
    st.placeholder = meta.stPlaceholder;
    keyInput.placeholder = meta.keyPlaceholder;
    sourceInput.placeholder = meta.sourcePlaceholder;
    combatSec.heading.textContent = meta.combatHeading;
    combatRuleHint.textContent = meta.combatHint;
    combatRuleHint.hidden = !meta.combatHint;
    autoInitBtn.textContent =
      ruleset === "coc"
        ? "为所有单位代掷先攻（1d100）"
        : "为所有单位代掷先攻（1d20）";
    rosterSec.heading.textContent = meta.rosterHeading;
    templateFillBtn.hidden = !meta.templateLabel;
    if (meta.templateLabel) templateFillBtn.textContent = meta.templateLabel;
    const resourceChanged = syncSelect(resource, meta.resourceOptions, 0);
    updateDiceRule();

    const cardOptions = cards.filter((c) => c.core).map((c) => [c.id, c.name]);
    const unitOptions = units.map((u) => [u.id, u.name]);
    const rollOptions = rolls.map((r) => [
      r.id,
      `${r.label || r.expression}: ${r.total}`,
    ]);
    const seatOptions = seats.map((s) => [s.id, s.name]);
    const npcCardOptions = cards
      .filter((c) => c.npc && c.core)
      .map((c) => [c.id, c.name]);

    // Header.
    modeBadge.textContent =
      g.mode === "combat" ? `战斗中 · 第 ${g.round || 1} 轮` : "自由叙事";
    archivedHint.hidden = !(view.archived || view.siteArchived);

    // 1. Dice section.
    diceSec.heading.textContent = writable ? "权威掷骰" : "骰点记录";
    diceForm.hidden = !writable;
    if (writable) {
      syncSelect(rollCard, [["", "使用手动目标值"], ...cardOptions]);
      syncSelect(secret, [
        ["public", "公开"],
        ["self_gm", "暗骰（自己和主持团队）"],
        ...(me.role === "kp" ? [["kp_only", "全隐（仅主主持）"]] : []),
      ]);
      syncSelect(extraViewer, [["", "无额外知情人"], ...seatOptions]);
    }

    const recentRolls = rolls.slice(-12).reverse();
    const rollsSig = JSON.stringify(recentRolls);
    if (rollsSig !== lastRollsSig) {
      lastRollsSig = rollsSig;
      rollList.replaceChildren(
        ...recentRolls.map((r) =>
          el(
            "div",
            `${r.label || r.expression}：${r.total}${r.target != null ? " / 目标 " + r.target : ""}${r.result ? " · " + r.result : ""}${r.audience ? " 🔒" : ""} · ${r.detail.map((d) => (d.values ? d.values.join(", ") : d.candidates ? "候选 " + d.candidates.join(", ") : (d.modifier ?? ""))).join("；")}`,
          ),
        ),
      );
    }

    const showContest = writable && rolls.length >= 2;
    contestWrap.hidden = !showContest;
    if (showContest) {
      syncSelect(r1, rollOptions, 0);
      syncSelect(r2, rollOptions, 1);
    }

    // 2. Combat section.
    gmCombatBtns.hidden = !gmCombat;
    if (gmCombat) {
      modeBtn.textContent = g.mode === "combat" ? "结束战斗轮" : "进入战斗轮";
      collectBtn.textContent = g.collecting ? "结束先攻收集" : "开启先攻收集";
    }
    reactionBadge.hidden = !g.reaction;
    if (g.reaction) {
      const targetName =
        seats.find((s) => s.id === g.reaction.seat)?.name || g.reaction.seat;
      reactionBadge.textContent = `临时响应：${targetName} ${g.reaction.reason || ""}`;
    }
    endReactionBtn.hidden = !(
      writable &&
      g.reaction &&
      (gmCombat || g.reaction.seat === me.id)
    );
    const currentUnit = units.find((u) => u.id === g.current);
    endTurnBtn.hidden = !(
      writable &&
      g.mode === "combat" &&
      currentUnit &&
      !g.ended &&
      (gmCombat ||
        currentUnit.seat === me.id ||
        currentUnit.controller === me.id)
    );
    endedHint.hidden = !g.ended;

    const initSig = JSON.stringify([
      units,
      g.current,
      gmCombat,
      writable,
      me.id,
    ]);
    if (initSig !== lastInitSig) {
      lastInitSig = initSig;
      initList.replaceChildren(
        ...units.map((u, i) => {
          const row = el("li", null, u.id === g.current ? "game-current" : "");
          add(
            row,
            el(
              "span",
              `${u.name} · ${u.score}${u.hidden ? " 🔒" : ""}${!u.active ? " · 退场" : ""}`,
            ),
          );
          if (gmCombat) {
            add(
              row,
              button("点名", () => run("focus", { id: u.id })),
              button(u.active ? "退场" : "加入", () =>
                run("unit", { ...u, active: !u.active }),
              ),
              button(u.hidden ? "现身" : "隐藏", () =>
                run("unit", { ...u, hidden: !u.hidden }),
              ),
              button("移除", () => run("unit_remove", { id: u.id })),
            );
            if (i > 0) {
              add(
                row,
                button("↑", () => {
                  const ids = getState().units.map((x) => x.id);
                  [ids[i - 1], ids[i]] = [ids[i], ids[i - 1]];
                  return run("order", { ids });
                }),
              );
            }
            if (i < units.length - 1) {
              add(
                row,
                button("↓", () => {
                  const ids = getState().units.map((x) => x.id);
                  [ids[i + 1], ids[i]] = [ids[i], ids[i + 1]];
                  return run("order", { ids });
                }),
              );
            }
          }
          if (
            writable &&
            (gmCombat || u.controller === me.id) &&
            u.id === g.current
          ) {
            add(
              row,
              button("代理此单位", () => run("proxy", { id: u.id })),
            );
          }
          return row;
        }),
      );
    }

    gmCombatForms.hidden = !gmCombat;
    if (gmCombat) {
      syncSelect(unitOwner, [["", "NPC / 环境"], ...seatOptions]);
      syncSelect(unitController, [["", "主持人"], ...seatOptions]);
      syncSelect(linkedCard, [["", "不关联"], ...npcCardOptions]);
      autoInitBtn.hidden = !units.length;
      const showInitRoll = Boolean(units.length && rolls.length);
      initRollWrap.hidden = !showInitRoll;
      if (showInitRoll) {
        syncSelect(initUnitSelect, unitOptions);
        syncSelect(initRollSelect, rollOptions);
      }
      syncSelect(reactionSeat, seatOptions);
    }
    const macroEntries = Object.entries(g.macros || {});
    macrosHint.hidden = !macroEntries.length;
    if (macroEntries.length) {
      macrosHint.textContent =
        "规则宏：" +
        macroEntries.map(([name, exprText]) => `${name} = ${exprText}`).join("；");
    }

    // 3. Roster section (keyed cards preserve <details> state).
    syncKeyedList(
      cardsWrap,
      cardNodes,
      cards,
      (c) => c.id,
      (c) => JSON.stringify([c, writable, gmCards]),
      (c) => {
        const box = el("article", null, "game-card");
        renderCardBody(box, c);
        return box;
      },
      renderCardBody,
    );

    const hasMyCard = cards.some(
      (c) => c.id === me.id || (c.seat === me.id && !c.npc),
    );
    createMyCardWrap.hidden = !(writable && !hasMyCard);
    vaultImportBar.hidden = !writable;
    vaultImportHint.textContent = hasMyCard
      ? "可从个人卡库带入新副本；覆盖已有卡前会先核对差异。"
      : "已有提前建好的卡？可从大厅个人卡库直接带入本战役。";
    if (!writable && activeImportDialog) {
      activeImportDialog.close?.();
      activeImportDialog = null;
    }
    if ((!writable || !gmCards) && activeNpcAvatarDialog?.open) {
      try {
        activeNpcAvatarDialog.close();
      } catch {}
      activeNpcAvatarDialog = null;
    }
    createNpcWrap.hidden = !(writable && gmCards);
    if (writable && gmCards) {
      npcVisWrap.hidden = !npcCardOptions.length;
      if (npcCardOptions.length) syncSelect(npcSelect, npcCardOptions);
    }

    const showCardTools = writable && cardOptions.length > 0;
    cardToolsWrap.hidden = !showCardTools;
    if (showCardTools) {
      const cardChanged = syncSelect(cardSelect, cardOptions);
      syncSelect(recipientSelect, seatOptions);
      settleWrap.hidden = !rolls.length;
      if (rolls.length) syncSelect(settleRoll, rollOptions);
      const switchedCard =
        !cardToolsInitialized || cardSelect.value !== lastEditedCardId;
      updateShortcuts(switchedCard || cardChanged || resourceChanged);
      if (switchedCard) {
        syncCardEditorFields(cardToolsInitialized);
      }
      cardToolsInitialized = true;
    } else {
      cardToolsInitialized = false;
      lastEditedCardId = "";
    }

    // 4. Local full card section.
    const myCard = getMyCard();
    localSec.el.hidden = !(myCard && me.kind === "human");
    if (!localSec.el.hidden) {
      localWriteWrap.hidden = !writable;
      selectedFile.textContent =
        chosenFiles.get(myCard.id)?.name || "尚未选择文件";
      updateDirButtonLabel();
    }

    // 5. Pending requests section (shown to KP for review, and to players for their own pending requests).
    const cardNames = new Map(cards.map((c) => [c.id, c.name]));
    const seatNames = new Map(seats.map((s) => [s.id, s.name]));
    const pendingItems = (g.requests || []).filter(
      (r) => r.status === "pending" && (gmCards || r.seat === me.id),
    );
    const superseded = replacedCardEdits(g.requests, me.id, formatChangeSummary);
    pendingSec.el.hidden = !pendingItems.length && !superseded.length;
    pendingSec.heading.textContent = !pendingItems.length
      ? "角色卡申请记录"
      : gmCards
        ? `待审核变更（${pendingItems.length}）`
        : `我的待审核申请（${pendingItems.length}）`;
    const pendingSig = JSON.stringify([
      writable,
      gmCards,
      me.id,
      pendingItems,
      superseded,
      [...cardNames.entries()],
      [...seatNames.entries()],
    ]);
    if (pendingSig !== lastPendingSig) {
      lastPendingSig = pendingSig;
      const nodes = [];
      if (gmCards && writable && pendingItems.length > 0) {
        const bulkBar = el("div", null, "game-pending-bulk");
        const notifyBulkReview = (res, approve, fallbackCount) => {
          const verb = approve ? "通过" : "驳回";
          const processed = Number(res?.processed ?? 0);
          const failed = Array.isArray(res?.failed) ? res.failed : [];
          if (failed.length) {
            const detail = failed[0]?.error ? `（${failed[0].error}）` : "";
            notify?.(
              processed > 0
                ? `已${verb} ${processed} 条，${failed.length} 条失败${detail}`
                : `批量${verb}失败：${failed[0]?.error || `${failed.length} 条未处理`}`,
              "error",
            );
          } else {
            notify?.(
              `已批量${verb} ${processed || fallbackCount} 条待审核变更。`,
              approve ? "success" : "info",
            );
          }
        };
        add(
          bulkBar,
          button("全部通过", async () => {
            const ids = pendingItems.map((r) => r.id);
            const res = await run("review", { ids, approve: true });
            notifyBulkReview(res, true, ids.length);
          }),
          button("全部驳回", async () => {
            const ids = pendingItems.map((r) => r.id);
            const res = await run("review", { ids, approve: false });
            notifyBulkReview(res, false, ids.length);
          }),
        );
        nodes.push(bulkBar);
      }
      for (const r of pendingItems) {
        const item = el("div", null, "game-pending-item");
        const cardName = resolvePendingCardTitle(r, cardNames, seatNames);
        const requesterName = seatNames.get(r.seat) || "";
        const summary = formatChangeSummary(r.change);
        const headerText = gmCards
          ? `${cardName}${requesterName && requesterName !== cardName ? `（${requesterName}）` : ""} · ${summary}`
          : `${cardName} · ${summary}（待主持人审核）`;
        item.append(el("p", headerText));
        const isMine = r.seat === me.id;
        if (writable && (gmCards || isMine)) {
          const actionsRow = el("div", null, "game-pending-item-actions");
          if (gmCards) {
            add(
              actionsRow,
              button("通过", () => run("review", { id: r.id, approve: true })),
              button("拒绝", () => run("review", { id: r.id, approve: false })),
            );
          }
          if (isMine) {
            const cancelBtn = button("撤回", async () => {
              await run("request_cancel", { id: r.id });
              notify?.("已撤回待审核申请。", "info");
            });
            cancelBtn.dataset.testid = `pending-cancel-${r.id}`;
            actionsRow.append(cancelBtn);
          }
          item.append(actionsRow);
        }
        nodes.push(item);
      }
      if (superseded.length) {
        const history = el("details");
        history.append(el("summary", `因角色卡被覆盖而失效的修改（${superseded.length}）`));
        for (const text of superseded) history.append(el("p", text, "game-archive-body"));
        nodes.push(history);
      }
      pendingWrap.replaceChildren(...nodes);
    }

    // 6. Ledger section (keyed entries preserve <details> state).
    const recentLedger = (g.ledger || []).slice(-20).reverse();
    ledgerSec.el.hidden = !recentLedger.length;
    if (recentLedger.length) {
      const ledgerItems = recentLedger.map((x) => {
        const name = cardNames.get(x.card) || x.card;
        const actor = seatNames.get(x.actor) || x.actor;
        const hasDetail = Boolean(x.detail && Object.keys(x.detail).length);
        return {
          id: x.id,
          title: `${name} · ${x.action} · ${actor}`,
          hasDetail,
          detailText: hasDetail ? JSON.stringify(x.detail, null, 2) : "",
        };
      });
      syncKeyedList(
        ledgerWrap,
        ledgerNodes,
        ledgerItems,
        (item) => item.id,
        (item) => JSON.stringify(item),
        buildLedgerNode,
        updateLedgerNode,
      );
    }
  }

  function update(view) {
    latestView = view || {};
    syncQueue = syncQueue.then(() => refreshFiles());
    const sig = JSON.stringify([
      latestView.game,
      latestView.archived,
      latestView.siteArchived,
      latestView.kind,
      latestView.ruleset,
      latestView.settings?.ruleset,
      latestView.settings?.rule,
      latestView.settings?.cardApproval,
      latestView.me,
      (latestView.seats || []).map((s) => [s.id, s.name]),
    ]);
    if (sig !== lastPanelSig) {
      lastPanelSig = sig;
      dirty = true;
    }
    if (!container.hidden && dirty) {
      dirty = false;
      syncDom();
    }
  }

  update(ctx.view || {});
  return {
    update,
    destroy() {
      activeImportDialog?.close?.();
      activeImportDialog = null;
      if (activeNpcAvatarDialog?.open) {
        try {
          activeNpcAvatarDialog.close();
        } catch {}
      }
      activeNpcAvatarDialog = null;
      bindings.clear();
      chosenFiles.clear();
      cardNodes.clear();
      ledgerNodes.clear();
      container.replaceChildren();
    },
  };
}
