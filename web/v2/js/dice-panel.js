/**
 * Loreport V2 — Ruleset-Adaptive Dice & Checks Panel
 * - coc: strictly CoC 1d100, bonus/penalty dice (-2..+2), SAN/LUCK presets, contest
 * - dnd: strictly D&D d20, advantage/disadvantage, modifier/score mode, DC, initiative
 * - custom: full multi-system switcher (generic / coc / dnd) + macros + contest
 */

import { hasPerm, isRoomWritable, normalizeRuleset } from "./contract.js";
import { clear, el, openModal, toast } from "./dom.js";

const COC_SUCCESS_BADGES = {
  "大成功": "badge-accent",
  "极难成功": "badge-ok",
  "困难成功": "badge-coc",
  "成功": "badge-ok",
  "失败": "",
  "大失败": "badge-danger",
};

export function createDicePanel({ act }) {
  let currentView = null;
  let customSubMode = "generic"; // only used in "custom" ruleset rooms
  let cocBonus = 0;
  let dndAdv = "normal";
  let selectedCardId = "";
  let selectedAttr = "";
  let pendingPrefill = null; // { cardId, attrKey } preserved across async view updates
  let rolling = false;
  let lastStructureKey = "";
  let lastRollsDigest = "";
  let lastMacrosDigest = "";
  let submitBtnEl = null;

  const root = el("div", {
    style: { display: "flex", flexDirection: "column", gap: "14px" },
    "data-testid": "panel-dice",
  });

  // Persistent interactive inputs so polling never wipes user input
  const cardSelect = el("select", { "aria-label": "选择角色卡" });
  const attrSelect = el("select", { "aria-label": "选择属性或技能" });
  const targetInput = el("input", { type: "number", placeholder: "目标值" });
  const targetHintEl = el("div", { class: "field-hint", hidden: true });
  const exprInput = el("input", { type: "text", value: "1d20", placeholder: "如 2d6+3 或 1d100" });
  const cocExprInput = el("input", {
    type: "text",
    value: "",
    placeholder: "如 1d4 / 1d6+1d4 / 2d6+4 / 3d6",
    "aria-label": "CoC 自由骰式",
    "data-testid": "coc-free-expr",
  });
  const modInput = el("input", { type: "number", value: "0", placeholder: "调整值" });
  const attrModeSelect = el(
    "select",
    { "aria-label": "D&D 属性计算方式" },
    el("option", { value: "score" }, "属性值自动换算调整值"),
    el("option", { value: "modifier" }, "直接按加值使用")
  );
  const labelInput = el("input", { type: "text", maxlength: "120", placeholder: "例如，侦查" });
  const visibilitySelect = el(
    "select",
    { "aria-label": "骰点可见性" },
    el("option", { value: "public" }, "公开骰"),
    el("option", { value: "self_gm" }, "暗骰（自己与主持）"),
    el("option", { value: "kp_only" }, "仅主 KP 可见")
  );
  const audienceSelect = el("select", { "aria-label": "额外知情席位", hidden: true });
  const initCheckbox = el("input", { type: "checkbox" });
  const initCheckboxWrap = el("label", { class: "checkbox-row", hidden: true }, initCheckbox, "录入我的先攻值");

  function syncCocTargetHint() {
    const sys = activeRollSystem();
    if (sys !== "coc") {
      targetHintEl.hidden = true;
      return;
    }
    if (selectedCardId && selectedAttr) {
      const card = getWritableCards(currentView).find((c) => c.id === selectedCardId);
      const val = card?.core?.[selectedAttr];
      targetInput.placeholder = val !== undefined ? `读卡 ${selectedAttr} (${val})，输入可改手动` : `读卡 ${selectedAttr}`;
      targetHintEl.textContent = val !== undefined
        ? `当前使用角色卡「${selectedAttr} = ${val}」；若要手动指定目标值，直接输入即可覆盖。`
        : `当前已选属性「${selectedAttr}」；直接输入目标值将改用手动目标。`;
      targetHintEl.hidden = false;
    } else {
      targetInput.placeholder = "技能值 1–99";
      targetHintEl.hidden = true;
    }
  }

  cardSelect.addEventListener("change", () => {
    pendingPrefill = null;
    selectedCardId = cardSelect.value;
    selectedAttr = "";
    syncAttributeDropdown();
    syncCocTargetHint();
  });
  attrSelect.addEventListener("change", () => {
    pendingPrefill = null;
    selectedAttr = attrSelect.value;
    if (selectedAttr) {
      if (activeRollSystem() === "coc") targetInput.value = "";
      if (!labelInput.value.trim()) {
        labelInput.placeholder = `检定：${selectedAttr}`;
      }
    }
    syncCocTargetHint();
  });
  targetInput.addEventListener("input", () => {
    if (activeRollSystem() === "coc" && targetInput.value !== "" && selectedAttr) {
      pendingPrefill = null;
      selectedAttr = "";
      attrSelect.value = "";
      syncCocTargetHint();
    }
  });
  cocExprInput.addEventListener("keydown", (e) => {
    if (e.key === "Enter" && !e.isComposing && e.keyCode !== 229) {
      e.preventDefault();
      fireCocFreeExpr();
    }
  });
  visibilitySelect.addEventListener("change", () => {
    audienceSelect.hidden = visibilitySelect.value !== "self_gm";
  });

  const rollerCard = el("div", { class: "tool-card" });
  const macrosCard = el("div", { class: "tool-card", hidden: true });
  const contestCard = el("div", { class: "tool-card" });
  const rollsLogCard = el("div", { class: "tool-card" });
  const rollsList = el("div", { class: "roll-log-list", "data-testid": "rolls-list" });
  rollsLogCard.append(
    el("div", { class: "tool-card-head" }, el("h3", { class: "tool-card-title" }, "近期检定记录")),
    rollsList
  );

  // Contest selectors
  const contestFirstSel = el("select", { "aria-label": "对抗骰点 A" });
  const contestSecondSel = el("select", { "aria-label": "对抗骰点 B" });
  const contestBtn = el("button", {
    type: "button",
    class: "btn-soft btn-sm",
    onClick: async () => {
      if (!contestFirstSel.value || !contestSecondSel.value) {
        toast("请先选择两条可见骰点", "warn");
        return;
      }
      if (contestFirstSel.value === contestSecondSel.value) {
        toast("请选择两条不同的骰点进行对抗", "warn");
        return;
      }
      try {
        await act("game.contest", { first: contestFirstSel.value, second: contestSecondSel.value });
        toast("对抗检定已公布至主舞台", "ok");
      } catch (err) {
        toast(err.message || "对抗检定失败", "error");
      }
    },
  }, "判定对抗");
  contestCard.append(
    el("div", { class: "tool-card-head" }, el("h3", { class: "tool-card-title" }, "⚔ 对抗检定")),
    el("div", { class: "form-row" }, contestFirstSel, contestSecondSel),
    contestBtn
  );

  root.append(rollerCard, macrosCard, rollsLogCard, contestCard);

  function getWritableCards(view) {
    const cards = view?.game?.cards || [];
    const meId = view?.me?.id;
    const isCardAdmin = hasPerm(view, "cards");
    return cards.filter((c) => c.core !== undefined && (c.seat === meId || isCardAdmin));
  }

  function syncCardAndAudienceDropdowns(view) {
    const cards = getWritableCards(view);
    if (pendingPrefill && cards.some((c) => c.id === pendingPrefill.cardId)) {
      selectedCardId = pendingPrefill.cardId;
      selectedAttr = pendingPrefill.attrKey;
    }
    const sig = cards.map((c) => `${c.id}:${c.name}`).join("|");
    if (cardSelect.dataset.sig !== sig) {
      cardSelect.dataset.sig = sig;
      clear(cardSelect);
      cardSelect.appendChild(el("option", { value: "" }, "不绑定角色卡"));
      for (const c of cards) {
        cardSelect.appendChild(el("option", { value: c.id }, c.name || c.id));
      }
      if (!selectedCardId && view?.me?.id && cards.some((c) => c.id === view.me.id)) {
        selectedCardId = view.me.id;
      }
    }
    if (cards.some((c) => c.id === selectedCardId)) {
      cardSelect.value = selectedCardId;
    } else if (!pendingPrefill) {
      cardSelect.value = "";
      selectedCardId = "";
    }
    syncAttributeDropdown();
    syncCocTargetHint();

    // KP-only visibility option
    const isMainKp = view?.me?.role === "kp";
    const kpOpt = [...visibilitySelect.options].find((o) => o.value === "kp_only");
    if (kpOpt) kpOpt.disabled = !isMainKp;
    if (!isMainKp && visibilitySelect.value === "kp_only") {
      visibilitySelect.value = "public";
    }
    audienceSelect.hidden = visibilitySelect.value !== "self_gm";

    const seats = (view?.seats || []).filter((s) => s.id !== view?.me?.id);
    const seatSig = seats.map((s) => `${s.id}:${s.name}`).join("|");
    if (audienceSelect.dataset.sig !== seatSig) {
      audienceSelect.dataset.sig = seatSig;
      clear(audienceSelect);
      audienceSelect.appendChild(el("option", { value: "" }, "额外知情席位（默认仅自己与主持）"));
      for (const s of seats) {
        audienceSelect.appendChild(el("option", { value: s.id }, s.name));
      }
    }
  }

  function syncAttributeDropdown() {
    const cards = getWritableCards(currentView);
    const card = cards.find((c) => c.id === selectedCardId);
    const keys = card && card.core ? Object.keys(card.core) : [];
    const pendingKey = pendingPrefill && pendingPrefill.cardId === selectedCardId ? pendingPrefill.attrKey : "";
    const sig = `${selectedCardId}|${pendingKey}|${keys.map((k) => `${k}:${card.core[k]}`).join(",")}`;
    if (attrSelect.dataset.sig !== sig) {
      attrSelect.dataset.sig = sig;
      clear(attrSelect);
      attrSelect.appendChild(el("option", { value: "" }, card ? "手动输入（不读卡）" : "先选角色卡"));
      for (const k of keys) {
        attrSelect.appendChild(el("option", { value: k }, `${k} (${card.core[k]})`));
      }
      if (pendingKey && !keys.includes(pendingKey)) {
        attrSelect.appendChild(el("option", { value: pendingKey }, `${pendingKey} (同步中…)`));
      }
    }
    if (pendingKey && keys.includes(pendingKey)) {
      selectedAttr = pendingKey;
      attrSelect.value = pendingKey;
      pendingPrefill = null;
    } else if (pendingKey) {
      selectedAttr = pendingKey;
      attrSelect.value = pendingKey;
    } else {
      attrSelect.value = keys.includes(selectedAttr) ? selectedAttr : "";
      selectedAttr = attrSelect.value;
    }
  }

  function activeRollSystem() {
    const rs = normalizeRuleset(currentView);
    if (rs === "coc") return "coc";
    if (rs === "dnd") return "dnd";
    return customSubMode;
  }

  function buildVisibilityPayload(payload) {
    const vis = visibilitySelect.value;
    if (vis === "kp_only") {
      payload.visibility = "kp_only";
    } else if (vis === "self_gm") {
      payload.visibility = "self_gm";
      if (audienceSelect.value) {
        payload.audience = [audienceSelect.value];
      }
    }
    return payload;
  }

  function fireCocFreeExpr() {
    const expr = cocExprInput.value.trim();
    if (!expr) {
      toast("请输入骰式，如 1d6+1d4 或 2d6+4", "warn");
      cocExprInput.focus();
      return;
    }
    const lbl = labelInput.value.trim() || `自由骰式 ${expr}`;
    const payload = { system: "coc", expression: expr, label: lbl };
    if (currentView?.game?.collecting && initCheckbox.checked) {
      payload.initiative = true;
    }
    return fireRoll(payload);
  }

  async function fireRoll(overrides = null) {
    if (rolling || !currentView) return;
    if (!isRoomWritable(currentView) || currentView.me?.role === "observer") {
      toast("当前无法在房间内掷骰", "warn");
      return;
    }

    const sys = overrides?.system || activeRollSystem();
    const data = { system: sys };

    if (overrides) {
      Object.assign(data, overrides);
    } else {
      const lbl = labelInput.value.trim();
      if (lbl) data.label = lbl;

      if (selectedCardId && selectedAttr) {
        data.card = selectedCardId;
        data.attribute = selectedAttr;
      }

      if (sys === "coc") {
        data.bonus = cocBonus;
        if (!data.attribute && targetInput.value !== "") {
          data.target = Number(targetInput.value);
        }
        if (currentView.game?.collecting && initCheckbox.checked) {
          data.initiative = true;
        }
      } else if (sys === "dnd") {
        const rawMod = modInput.value.trim();
        const numMod = rawMod !== "" ? Number(rawMod) : 0;
        const hasMod = rawMod !== "" && Number.isFinite(numMod) && numMod !== 0;
        if (data.attribute) {
          if (dndAdv !== "normal") data.advantage = dndAdv;
          data.attributeMode = attrModeSelect.value;
          if (hasMod) data.modifier = numMod;
        } else {
          const expr = exprInput.value.trim();
          const isBareD20 = !expr || /^(?:1)?d20$/i.test(expr);
          const isD20Expr = /^(?:1)?d20(?:\s*[+-]\s*\d+)?$/i.test(expr);
          if (isBareD20) {
            if (dndAdv !== "normal") data.advantage = dndAdv;
            data.modifier = Number.isFinite(numMod) ? numMod : 0;
          } else {
            data.expression = expr;
            if (isD20Expr && dndAdv !== "normal") {
              data.advantage = dndAdv;
            }
            if (hasMod) data.modifier = numMod;
          }
        }
        if (targetInput.value !== "") {
          data.target = Number(targetInput.value);
        }
        if (currentView.game?.collecting && initCheckbox.checked) {
          data.initiative = true;
        }
      } else {
        data.expression = exprInput.value.trim() || "1d20";
        if (!data.attribute && targetInput.value !== "") {
          data.target = Number(targetInput.value);
        }
        if (currentView.game?.collecting && initCheckbox.checked) {
          data.initiative = true;
        }
      }
    }

    buildVisibilityPayload(data);

    rolling = true;
    if (submitBtnEl) submitBtnEl.disabled = true;
    try {
      const res = await act("game.roll", data);
      if (res && res.total !== undefined) {
        const resLabel = res.result ? ` · ${res.result}` : "";
        toast(`掷骰结果：${res.total}${resLabel}`, "ok");
      } else {
        toast("暗骰已提交", "info");
      }
    } catch (err) {
      toast(err.message || "掷骰失败", "error");
    } finally {
      rolling = false;
      if (submitBtnEl) submitBtnEl.disabled = false;
    }
  }

  function findCardResourceKey(resourceName, aliases) {
    const cards = getWritableCards(currentView);
    const card = cards.find((c) => c.id === selectedCardId);
    if (!card || !card.core) return { card: null, key: null };
    const mapped = card.resources?.[resourceName];
    if (mapped && card.core[mapped] !== undefined) return { card, key: mapped };
    for (const alias of aliases) {
      const hit = Object.keys(card.core).find((k) => k.toLowerCase() === alias.toLowerCase());
      if (hit) return { card, key: hit };
    }
    return { card, key: null };
  }

  function quickCocCheck(resource, aliases, label) {
    const { card, key } = findCardResourceKey(resource, aliases);
    const roll = { system: "coc", bonus: cocBonus, label };
    if (key) return fireRoll({ ...roll, card: card.id, attribute: key });
    // An empty or pending card has no target. Don't roll against someone else's card.
    const input = el("input", { type: "number", required: true, step: "1", min: "0", inputmode: "numeric" });
    const resourceLabel = resource === "san" ? "理智" : "幸运";
    openModal({
      title: label,
      buildBody(body) {
        const reason = card ? "这张角色卡还没有可用的" + resourceLabel + "值。" : "未选择角色卡。";
        body.append(
          el("p", {class:"field-hint"}, reason + "手动输入本次检定的目标值，或等主持人通过改卡申请后再检定。"),
          el("label", {class:"field"}, el("span", {class:"field-label"}, "当前" + resourceLabel + "值"), input)
        );
      },
      buildFooter(footer, close) {
        const submit = () => {
          if (!input.reportValidity()) return;
          close();
          fireRoll({ ...roll, target: input.valueAsNumber });
        };
        input.addEventListener("keydown", event => {
          if (event.key === "Enter" && !event.isComposing) submit();
        });
        footer.append(
          el("button", {type:"button", class:"btn-ghost", onClick:close}, "取消"),
          el("button", {type:"button", class:"btn-primary", onClick:submit}, "执行检定")
        );
      },
    });
    input.focus();
  }

  function rebuildRollerStructure(view) {
    const rs = normalizeRuleset(view);
    const sys = activeRollSystem();
    const dndDC = view?.settings?.dndDC ?? 10;
    const collecting = Boolean(view?.game?.collecting);
    const key = `${rs}|${sys}|${dndDC}|${collecting}`;
    if (key === lastStructureKey) return;
    lastStructureKey = key;

    clear(rollerCard);

    // Header
    if (rs === "coc") {
      rollerCard.dataset.testid = "dice-coc-section";
      rollerCard.append(
        el(
          "div",
          { class: "tool-card-head" },
          el("h3", { class: "tool-card-title" }, "◈ CoC 百分骰检定"),
          el("span", { class: "badge badge-coc" }, "1d100")
        )
      );
    } else if (rs === "dnd") {
      rollerCard.dataset.testid = "dice-dnd-section";
      rollerCard.append(
        el(
          "div",
          { class: "tool-card-head" },
          el("h3", { class: "tool-card-title" }, "❖ D&D d20 检定"),
          el("span", { class: "badge badge-dnd font-mono" }, `默认 DC ${dndDC}`)
        )
      );
    } else {
      rollerCard.dataset.testid = "dice-custom-section";
      const seg = el(
        "div",
        { class: "segmented" },
        [
          { id: "generic", label: "通用" },
          { id: "coc", label: "CoC" },
          { id: "dnd", label: "D&D" },
        ].map((m) =>
          el("button", {
            type: "button",
            class: customSubMode === m.id ? "active" : "",
            "data-testid": `custom-dice-mode-${m.id}`,
            onClick: () => {
              customSubMode = m.id;
              lastStructureKey = "";
              rebuildRollerStructure(currentView);
            },
          }, m.label)
        )
      );
      rollerCard.append(
        el("div", { class: "tool-card-head" }, el("h3", { class: "tool-card-title" }, "✦ 自由检定工坊"), seg)
      );
    }

    // Quick Presets strictly per system
    if (sys === "coc") {
      const quickBar = el(
        "div",
        { class: "quick-chips", "data-testid": "coc-quick-checks" },
        el("button", {
          type: "button",
          class: "quick-chip",
          "data-testid": "coc-quick-san",
          onClick: () => quickCocCheck("san", ["SAN", "理智", "理智值"], "理智检定 (SAN)"),
        }, "理智检定 SAN"),
        el("button", {
          type: "button",
          class: "quick-chip",
          "data-testid": "coc-quick-luck",
          onClick: () => quickCocCheck("luck", ["幸运", "LUCK", "运气"], "幸运检定"),
        }, "幸运检定"),
        ["1d3", "1d4", "1d6", "1d8", "1d10", "1d20"].map((expr) =>
          el("button", {
            type: "button",
            class: "quick-chip font-mono",
            onClick: () => fireRoll({ system: "coc", expression: expr, label: `损失/伤害 ${expr}` }),
          }, expr)
        )
      );
      rollerCard.append(quickBar);
    } else if (sys === "dnd") {
      const quickBar = el(
        "div",
        { class: "quick-chips", "data-testid": "dnd-quick-checks" },
        ["1d20", "2d6", "1d8", "1d10", "1d12", "1d4"].map((expr) =>
          el("button", {
            type: "button",
            class: "quick-chip font-mono",
            onClick: () => fireRoll({ system: "dnd", expression: expr, label: expr }),
          }, expr)
        ),
        collecting
          ? el("button", {
              type: "button",
              class: "quick-chip",
              onClick: () => fireRoll({ system: "dnd", expression: "1d20", initiative: true, label: "先攻检定" }),
            }, "⚡ 掷先攻")
          : null
      );
      rollerCard.append(quickBar);
    } else {
      const quickBar = el(
        "div",
        { class: "quick-chips" },
        ["1d100", "1d20", "2d6", "3d6", "1d10", "1d6"].map((expr) =>
          el("button", {
            type: "button",
            class: "quick-chip font-mono",
            onClick: () => fireRoll({ system: "generic", expression: expr, label: expr }),
          }, expr)
        )
      );
      rollerCard.append(quickBar);
    }

    // Card + Attribute Picker
    rollerCard.append(
      el(
        "div",
        { class: "form-row" },
        el("label", { class: "field" }, el("span", { class: "field-label" }, "角色卡"), cardSelect),
        el("label", { class: "field" }, el("span", { class: "field-label" }, "属性 / 技能"), attrSelect)
      )
    );

    // System-Specific Core Controls
    if (sys === "coc") {
      syncCocTargetHint();
      initCheckboxWrap.hidden = !collecting;
      const bonusBtns = [-2, -1, 0, 1, 2].map((b) => {
        const text = b < 0 ? `${b} 惩` : b > 0 ? `+${b} 奖` : "常规";
        const btn = el("button", {
          type: "button",
          class: `bonus-btn${cocBonus === b ? " active" : ""}`,
          "data-testid": `coc-bonus-${b}`,
          onClick: () => {
            cocBonus = b;
            for (const sibling of btn.parentElement.children) {
              sibling.classList.remove("active");
            }
            btn.classList.add("active");
          },
        }, text);
        return btn;
      });
      rollerCard.append(
        el("div", { class: "field" }, el("span", { class: "field-label" }, "奖励骰 / 惩罚骰"), el("div", { class: "bonus-bar", "data-testid": "coc-bonus-bar" }, bonusBtns)),
        el("div", { class: "form-row" },
          el("label", { class: "field" }, el("span", { class: "field-label" }, "目标技能值"), targetInput),
          el("label", { class: "field" }, el("span", { class: "field-label" }, "检定标注"), labelInput)
        ),
        targetHintEl,
        el(
          "div",
          { class: "field" },
          el("span", { class: "field-label" }, "自由骰式（伤害 / SAN 损失 / 车卡）"),
          el(
            "div",
            { style: { display: "flex", gap: "6px" } },
            cocExprInput,
            el("button", {
              type: "button",
              class: "btn-soft btn-sm",
              style: { flexShrink: "0" },
              "data-testid": "coc-free-expr-submit",
              onClick: () => fireCocFreeExpr(),
            }, "掷骰式")
          )
        ),
        initCheckboxWrap
      );
    } else if (sys === "dnd") {
      targetHintEl.hidden = true;
      targetInput.placeholder = `难度 DC（默认 ${dndDC}）`;
      const advBtns = [
        { id: "disadvantage", label: "劣势" },
        { id: "normal", label: "常规" },
        { id: "advantage", label: "优势" },
      ].map((opt) => {
        const btn = el("button", {
          type: "button",
          class: `adv-btn${dndAdv === opt.id ? " active" : ""}`,
          "data-testid": `dnd-adv-${opt.id}`,
          onClick: () => {
            dndAdv = opt.id;
            for (const sibling of btn.parentElement.children) {
              sibling.classList.remove("active");
            }
            btn.classList.add("active");
          },
        }, opt.label);
        return btn;
      });
      initCheckboxWrap.hidden = !collecting;
      rollerCard.append(
        el("div", { class: "field" }, el("span", { class: "field-label" }, "优势 / 劣势 (d20)"), el("div", { class: "adv-bar", "data-testid": "dnd-adv-bar" }, advBtns)),
        el(
          "div",
          { class: "form-row" },
          el("label", { class: "field" }, el("span", { class: "field-label" }, "骰式 (如 1d20+5 / 2d6+3)"), exprInput),
          el("label", { class: "field" }, el("span", { class: "field-label" }, "额外调整值（可与属性叠加）"), modInput)
        ),
        el(
          "div",
          { class: "form-row" },
          el("label", { class: "field" }, el("span", { class: "field-label" }, "难度 DC"), targetInput),
          el("label", { class: "field" }, el("span", { class: "field-label" }, "属性换算"), attrModeSelect)
        ),
        el("label", { class: "field" }, el("span", { class: "field-label" }, "检定标注"), labelInput),
        initCheckboxWrap
      );
    } else {
      targetHintEl.hidden = true;
      targetInput.placeholder = "可选目标值";
      initCheckboxWrap.hidden = !collecting;
      rollerCard.append(
        el(
          "div",
          { class: "form-row" },
          el("label", { class: "field" }, el("span", { class: "field-label" }, "通用骰式"), exprInput),
          el("label", { class: "field" }, el("span", { class: "field-label" }, "目标值（可选）"), targetInput)
        ),
        el("label", { class: "field" }, el("span", { class: "field-label" }, "检定标注"), labelInput),
        initCheckboxWrap
      );
    }

    // Visibility + Submit
    submitBtnEl = el("button", {
      type: "button",
      class: "btn-room-accent",
      style: { width: "100%", padding: "9px 14px" },
      "data-testid": "dice-roll-submit",
      disabled: rolling,
      onClick: () => fireRoll(null),
    }, sys === "coc" ? "◈ 执行 CoC 检定" : sys === "dnd" ? "❖ 执行 D&D 掷骰" : "🎲 掷骰");
    rollerCard.append(
      el(
        "div",
        { class: "field", style: { gap: "6px" } },
        el("span", { class: "field-label" }, "可见范围"),
        visibilitySelect,
        audienceSelect
      ),
      submitBtnEl
    );
  }

  function openQuickMacroModal() {
    const nameInput = el("input", { type: "text", placeholder: "宏名称（如 霰弹枪 / 火球术 / 匕首）", maxlength: "80" });
    const exprInputM = el("input", { type: "text", placeholder: "骰式（如 2d6+4 / 1d6+1d4 / 8d6）", maxlength: "120" });
    const visSel = el(
      "select",
      null,
      el("option", { value: "public" }, "公开宏 (public)"),
      el("option", { value: "gm" }, "主持隐藏宏 (gm)")
    );
    openModal({
      title: "新建 / 更新骰点宏",
      buildBody: (body) => {
        body.append(
          el("label", { class: "field" }, el("span", { class: "field-label" }, "名称"), nameInput),
          el("label", { class: "field" }, el("span", { class: "field-label" }, "骰式"), exprInputM),
          el("label", { class: "field" }, el("span", { class: "field-label" }, "可见性"), visSel)
        );
        setTimeout(() => nameInput.focus(), 20);
      },
      buildFooter: (footer, close) => {
        const saveBtn = el("button", {
          type: "button",
          class: "btn-primary",
          onClick: async () => {
            if (saveBtn.disabled) return;
            if (!nameInput.value.trim() || !exprInputM.value.trim()) {
              toast("请填写宏名称与骰式", "warn");
              return;
            }
            saveBtn.disabled = true;
            try {
              await act("game.macro", {
                name: nameInput.value.trim(),
                expression: exprInputM.value.trim(),
                visibility: visSel.value,
              });
              toast("宏已保存", "ok");
              close();
            } catch (err) {
              toast(err.message || "保存宏失败", "error");
              saveBtn.disabled = false;
            }
          },
        }, "保存");
        footer.append(el("button", { type: "button", class: "btn-ghost", onClick: close }, "取消"), saveBtn);
      },
    });
  }

  function renderMacros(view) {
    const rs = normalizeRuleset(view);
    const macros = view?.game?.macros || {};
    const canManage = hasPerm(view, "combat") && isRoomWritable(view);
    const digest = `${rs}|${canManage ? 1 : 0}|${JSON.stringify(macros)}`;
    if (digest === lastMacrosDigest) return;
    lastMacrosDigest = digest;
    const entries = Object.entries(macros);
    if (entries.length === 0 && !canManage) {
      macrosCard.hidden = true;
      return;
    }
    macrosCard.hidden = false;
    clear(macrosCard);
    macrosCard.append(
      el(
        "div",
        { class: "tool-card-head" },
        el("h3", { class: "tool-card-title" }, "⚡ 快捷骰点宏"),
        canManage ? el("button", { type: "button", class: "btn-xs btn-soft", onClick: openQuickMacroModal }, "+ 宏") : null
      ),
      entries.length
        ? el(
            "div",
            { class: "quick-chips" },
            entries.map(([name, expression]) =>
              el("button", {
                type: "button",
                class: "quick-chip",
                title: expression,
                onClick: () => fireRoll({ system: activeRollSystem(), expression: name, label: name }),
              }, `${name} (${expression})`)
            )
          )
        : el("span", { class: "field-hint" }, "尚未配置骰点宏，可点击右上角「+ 宏」新建常用武器/法术骰式。")
    );
  }

  function formatRollDetail(roll) {
    if (!Array.isArray(roll.detail) || !roll.detail.length) return "";
    if (roll.system === "coc" && roll.detail[0]?.candidates) {
      const d = roll.detail[0];
      return `候选十位 [${d.candidates.join(", ")}] · 个位 ${d.ones}${d.bonus ? ` · 奖惩 ${d.bonus > 0 ? "+" : ""}${d.bonus}` : ""}`;
    }
    if (roll.system === "dnd" && roll.detail[0]?.values) {
      const d = roll.detail[0];
      return `d20 [${d.values.join(", ")}] → 取 ${d.chosen}${d.modifier ? ` ${d.modifier >= 0 ? "+" : ""}${d.modifier}` : ""}`;
    }
    return roll.detail
      .map((part) => {
        if (part.values) return `${part.sign === -1 ? "-" : ""}[${part.values.join("+")}]`;
        if (part.modifier !== undefined) return `${part.modifier >= 0 ? "+" : ""}${part.modifier}`;
        return "";
      })
      .filter(Boolean)
      .join(" ");
  }

  function renderRollsAndContest(view) {
    const rollsRaw = view?.game?.rolls || [];
    const rollsDigest = JSON.stringify(rollsRaw.slice(-20));
    if (rollsDigest === lastRollsDigest) return;
    lastRollsDigest = rollsDigest;

    const rolls = [...rollsRaw].reverse();
    const seatMap = new Map((view?.seats || []).map((s) => [s.id, s.name]));

    clear(rollsList);
    if (!rolls.length) {
      rollsList.append(el("div", { class: "empty-state", style: { padding: "16px" } }, "暂无检定记录"));
    } else {
      for (const r of rolls.slice(0, 20)) {
        const resClass = COC_SUCCESS_BADGES[r.result] || (r.result === "成功" ? "badge-ok" : r.result === "失败" ? "badge-danger" : "");
        const detailStr = formatRollDetail(r);
        rollsList.append(
          el(
            "div",
            { class: "roll-entry", "data-testid": "roll-entry" },
            el(
              "div",
              { class: "roll-entry-top" },
              el(
                "div",
                { style: { display: "flex", alignItems: "center", gap: "6px", flexWrap: "wrap" } },
                el("strong", { style: { fontSize: "12.5px" } }, r.label || seatMap.get(r.seat) || "检定"),
                r.audience !== null && r.audience !== undefined ? el("span", { class: "badge badge-dm" }, "暗骰") : null,
                r.result ? el("span", { class: `badge ${resClass}` }, r.result) : null
              ),
              el("span", { class: "roll-total" }, String(r.total))
            ),
            el(
              "div",
              { class: "roll-expr" },
              `${seatMap.get(r.seat) || r.seat || ""} · ${r.expression || ""}${r.target !== null && r.target !== undefined ? ` / 目标 ${r.target}` : ""}`
            ),
            detailStr ? el("div", { class: "field-hint font-mono" }, detailStr) : null
          )
        );
      }
    }

    // Update contest dropdowns preserving selection
    const prevA = contestFirstSel.value;
    const prevB = contestSecondSel.value;
    const sig = rolls.slice(0, 20).map((r) => r.id).join("|");
    if (contestFirstSel.dataset.sig !== sig) {
      contestFirstSel.dataset.sig = sig;
      clear(contestFirstSel);
      clear(contestSecondSel);
      contestFirstSel.appendChild(el("option", { value: "" }, "选择骰点 A"));
      contestSecondSel.appendChild(el("option", { value: "" }, "选择骰点 B"));
      for (const r of rolls.slice(0, 20)) {
        const txt = `#${r.total} ${r.label || seatMap.get(r.seat) || r.expression || ""}`;
        contestFirstSel.appendChild(el("option", { value: r.id }, txt));
        contestSecondSel.appendChild(el("option", { value: r.id }, txt));
      }
      if (rolls.some((r) => r.id === prevA)) contestFirstSel.value = prevA;
      if (rolls.some((r) => r.id === prevB)) contestSecondSel.value = prevB;
    }
    contestCard.hidden = rolls.length < 2;
  }

  return {
    el: root,
    prefillAttributeRoll(cardId, attrKey) {
      pendingPrefill = { cardId, attrKey };
      selectedCardId = cardId;
      selectedAttr = attrKey;
      targetInput.value = "";
      if (currentView) {
        syncCardAndAudienceDropdowns(currentView);
      } else {
        cardSelect.value = cardId;
        syncAttributeDropdown();
      }
      labelInput.value = `${attrKey} 检定`;
      labelInput.focus();
    },
    update(view) {
      currentView = view;
      syncCardAndAudienceDropdowns(view);
      rebuildRollerStructure(view);
      renderMacros(view);
      renderRollsAndContest(view);
    },
  };
}
