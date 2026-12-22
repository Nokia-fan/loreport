/**
 * Loreport V3 — Combat & Initiative Panel
 * Rendered in CoC (DEX order), D&D, and Custom ruleset rooms.
 */

import { hasPerm, isRoomWritable, normalizeRuleset } from "./contract.js";
import { clear, el, openModal, toast } from "./dom.js";
import { rollSetting, waitingControl } from "./encounter-rolls.js";
import { createEncounterPanel } from "./encounter.js";
import { confirmUnitRemoval, createTacticalPanel } from "./tactical.js";

export function createCombatPanel({ act }) {
  const tactical = createTacticalPanel({ act });
  const encounters = createEncounterPanel(act);
  let currentView = null;
  let lastDigest = "";

  const root = el("div", {
    style: { display: "flex", flexDirection: "column", gap: "12px" },
    "data-testid": "panel-combat",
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

  function openUnitModal(existing = null) {
    const rs = normalizeRuleset(currentView);
    const nameInput = el("input", {
      type: "text",
      value: existing?.name || "",
      placeholder: rs === "coc" ? "单位名（如 邪教徒 / 调查员）" : "单位名（如 哥布林弓手）",
      maxlength: "100",
    });
    const scoreInput = el("input", { type: "number", value: String(existing?.score ?? (rs === "coc" ? 50 : 10)) });
    const hiddenCheck = el("input", { type: "checkbox", checked: Boolean(existing?.hidden) });
    const activeCheck = el("input", { type: "checkbox", checked: existing ? existing.active !== false : true });
    const seats = currentView?.seats || [];
    const seatSel = el(
      "select",
      null,
      el("option", { value: "" }, "不绑定席位"),
      seats.map((s) => el("option", { value: s.id, selected: existing?.seat === s.id }, s.name))
    );
    const ctrlSel = el(
      "select",
      null,
      el("option", { value: "" }, "无额外代理席位"),
      seats.map((s) => el("option", { value: s.id, selected: existing?.controller === s.id }, s.name))
    );
    const cardSel = el(
      "select",
      null,
      el("option", { value: "" }, "不绑定角色卡"),
      (currentView?.game?.cards || []).map((c) => el("option", { value: c.id, selected: existing?.card === c.id }, c.name || c.id))
    );

    openModal({
      title: existing ? `编辑先攻单位 · ${existing.name}` : "添加先攻单位",
      buildBody: (body) => {
        body.append(
          el("label", { class: "field" }, el("span", { class: "field-label" }, "单位名称"), nameInput),
          el("div", { class: "form-row" },
            el("label", { class: "field" }, el("span", { class: "field-label" }, rs === "coc" ? "敏捷 / 先攻值" : "先攻值"), scoreInput),
            el("label", { class: "field" }, el("span", { class: "field-label" }, "归属席位"), seatSel)
          ),
          el("div", { class: "form-row" },
            el("label", { class: "field" }, el("span", { class: "field-label" }, "代理控制席位"), ctrlSel),
            el("label", { class: "field" }, el("span", { class: "field-label" }, "关联角色卡"), cardSel)
          ),
          el("label", { class: "checkbox-row" }, hiddenCheck, "隐藏单位（仅主持可见）"),
          existing ? el("label", { class: "checkbox-row" }, activeCheck, "在场参战（取消勾选则退场）") : null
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
              toast("请填写单位名称", "warn");
              return;
            }
            const data = {
              name,
              score: Number(scoreInput.value || 0),
              hidden: hiddenCheck.checked,
              active: existing ? activeCheck.checked : true,
              seat: seatSel.value || null,
              controller: ctrlSel.value || null,
              card: cardSel.value || null,
            };
            if (existing) data.id = existing.id;
            try {
              await act("game.unit", data);
              toast(existing ? `已更新先攻单位「${name}」` : `已添加先攻单位「${name}」`, "ok");
              close();
            } catch (err) {
              toast(err.message || (existing ? "更新单位失败" : "添加单位失败"), "error");
            }
          }),
        }, existing ? "保存" : "添加");
        footer.append(
          el("button", { type: "button", class: "btn-ghost", onClick: close }, "取消"),
          submitBtn
        );
      },
    });
  }

  function openBatchUnitsModal() {
    const input = el("textarea", {
      rows: "5",
      placeholder: "每行一个单位，格式：单位名,先攻值,隐藏(可选 1/0)\n例如：\n哥布林A,14,0\n伏击刺客,18,1",
    });
    openModal({
      title: "批量添加先攻单位",
      buildBody: (body) => body.append(input),
      buildFooter: (footer, close) => {
        const submitBtn = el("button", {
          type: "button",
          class: "btn-primary",
          onClick: () => runGuarded(submitBtn, async () => {
            const lines = input.value.split(/\r?\n/).map((l) => l.trim()).filter(Boolean);
            if (!lines.length) return;
            const units = lines.map((line) => {
              const [name, scoreStr, hidStr] = line.split(/[，,]/).map((x) => x.trim());
              return {
                name: name || "单位",
                score: Number(scoreStr || 0),
                hidden: hidStr === "1" || hidStr === "true" || hidStr === "隐藏",
              };
            });
            try {
              await act("game.unit_batch", { units });
              toast(`已批量添加 ${units.length} 个单位`, "ok");
              close();
            } catch (err) {
              toast(err.message || "批量添加失败", "error");
            }
          }),
        }, "导入先攻表");
        footer.append(
          el("button", { type: "button", class: "btn-ghost", onClick: close }, "取消"),
          submitBtn
        );
      },
    });
  }

  function openReactionModal() {
    const seats = currentView?.seats || [];
    if (!seats.length) return;
    const seatSel = el(
      "select",
      null,
      seats.map((s) => el("option", { value: s.id }, s.name))
    );
    const reasonInput = el("input", {
      type: "text",
      maxlength: "300",
      placeholder: "响应缘由（如 借机攻击 / 闪避 / 反击）",
    });
    openModal({
      title: "点名临时响应",
      buildBody: (body) => {
        body.append(
          el("label", { class: "field" }, el("span", { class: "field-label" }, "响应席位"), seatSel),
          el("label", { class: "field" }, el("span", { class: "field-label" }, "响应说明"), reasonInput)
        );
        setTimeout(() => reasonInput.focus(), 20);
      },
      buildFooter: (footer, close) => {
        const submitBtn = el("button", {
          type: "button",
          class: "btn-primary",
          onClick: () => runGuarded(submitBtn, async () => {
            try {
              await act("game.reaction", { seat: seatSel.value, reason: reasonInput.value.trim() });
              toast("已发起临时响应", "ok");
              close();
            } catch (err) {
              toast(err.message || "点名响应失败", "error");
            }
          }),
        }, "发起响应");
        footer.append(
          el("button", { type: "button", class: "btn-ghost", onClick: close }, "取消"),
          submitBtn
        );
      },
    });
  }

  function openImportInitRollModal() {
    const units = currentView?.game?.initiative || [];
    const rolls = [...(currentView?.game?.rolls || [])].reverse();
    if (!units.length || !rolls.length) {
      toast("需要至少一个先攻单位和一条可见骰点", "warn");
      return;
    }
    const unitSel = el("select", null, units.map((u) => el("option", { value: u.id }, `${u.name} (当前 ${u.score ?? 0})`)));
    const rollSel = el("select", null, rolls.slice(0, 25).map((r) => el("option", { value: r.id }, `#${r.total} · ${r.label || r.expression || r.id}`)));
    openModal({
      title: "从骰点录入先攻值",
      buildBody: (body) => {
        body.append(
          el("label", { class: "field" }, el("span", { class: "field-label" }, "目标单位"), unitSel),
          el("label", { class: "field" }, el("span", { class: "field-label" }, "选择骰点结果"), rollSel)
        );
      },
      buildFooter: (footer, close) => {
        const submitBtn = el("button", {
          type: "button",
          class: "btn-primary",
          onClick: () => runGuarded(submitBtn, async () => {
            try {
              await act("game.initiative_roll", { id: unitSel.value, roll: rollSel.value });
              toast("已将骰点结果录入先攻", "ok");
              close();
            } catch (err) {
              toast(err.message || "录入先攻失败", "error");
            }
          }),
        }, "录入先攻");
        footer.append(
          el("button", { type: "button", class: "btn-ghost", onClick: close }, "取消"),
          submitBtn
        );
      },
    });
  }

  function openMacroModal() {
    const nameInput = el("input", { type: "text", placeholder: "宏名称（如 火球术 / 霰弹枪）", maxlength: "80" });
    const exprInput = el("input", { type: "text", placeholder: "骰式（须以骰项开始，如 8d6 或 2d6+4）", maxlength: "120" });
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
          el("label", { class: "field" }, el("span", { class: "field-label" }, "骰式"), exprInput),
          el("label", { class: "field" }, el("span", { class: "field-label" }, "可见性"), visSel)
        );
      },
      buildFooter: (footer, close) => {
        const submitBtn = el("button", {
          type: "button",
          class: "btn-primary",
          onClick: () => runGuarded(submitBtn, async () => {
            if (!nameInput.value.trim() || !exprInput.value.trim()) return;
            try {
              await act("game.macro", {
                name: nameInput.value.trim(),
                expression: exprInput.value.trim(),
                visibility: visSel.value,
              });
              toast("宏已保存", "ok");
              close();
            } catch (err) {
              toast(err.message || "保存宏失败", "error");
            }
          }),
        }, "保存");
        footer.append(
          el("button", { type: "button", class: "btn-ghost", onClick: close }, "取消"),
          submitBtn
        );
      },
    });
  }

  function render() {
    clear(root);
    if (!currentView) return;
    const rs = normalizeRuleset(currentView);
    const game = currentView.game || {};
    const waiting = game.encounters?.starting?.waiting || game.encounters?.active?.waiting;
    const inCombat = game.mode === "combat";
    const isCombatAdmin = hasPerm(currentView, "combat") && isRoomWritable(currentView);
    const units = game.initiative || [];
    const rolls = game.rolls || [];
    const seatMap = new Map((currentView.seats || []).map((s) => [s.id, s.name]));
    const currentUnit = units.find((u) => u.id === game.current) || null;
    const proxiedUnit = game.proxy ? units.find((u) => u.id === game.proxy.unit) : null;
    const meId = currentView.me?.id;
    const canEndTurn = !waiting && inCombat && currentUnit && !game.ended && (
      isCombatAdmin || currentUnit.seat === meId || currentUnit.controller === meId
    );
    const canCompleteReaction = !waiting && Boolean(game.reaction) && (isCombatAdmin || game.reaction.seat === meId);
    const canExitProxy = Boolean(game.proxy) && isCombatAdmin;

    // 1. Turn Flow Card
    const exitProxyBtn = canExitProxy
      ? el("button", {
          type: "button",
          class: "btn-xs btn-soft",
          onClick: () => runGuarded(exitProxyBtn, async () => {
            try {
              await act("game.proxy", { id: null });
              toast("已返回中立主持身份", "ok");
            } catch (e) {
              toast(e.message || "退出代演失败", "error");
            }
          }),
        }, "返回中立主持")
      : null;

    const completeReactionBtn = canCompleteReaction
      ? el("button", {
          type: "button",
          class: "btn-xs",
          onClick: () => runGuarded(completeReactionBtn, async () => {
            try {
              await act("game.reaction", { complete: true });
              toast("临时响应已结束", "ok");
            } catch (e) {
              toast(e.message || "结束响应失败", "error");
            }
          }),
        }, "结束响应")
      : null;

    const toggleModeBtn = !waiting && isCombatAdmin
      ? el("button", {
          type: "button",
          class: inCombat ? "btn-sm" : "btn-room-accent btn-sm",
          "data-testid": "combat-toggle-mode",
          onClick: () => runGuarded(toggleModeBtn, async () => {
            try {
              await act("game.mode", { mode: inCombat ? "free" : "combat" });
              toast(inCombat ? "已退出战斗轮" : "已进入战斗轮", "ok");
            } catch (err) {
              toast(err.message || "切换模式失败", "error");
            }
          }),
        }, inCombat ? "结束战斗" : "进入战斗轮")
      : null;

    const nextTurnBtn = !waiting && isCombatAdmin && inCombat
      ? el("button", {
          type: "button",
          class: "btn-primary btn-sm",
          onClick: () => runGuarded(nextTurnBtn, () => act("game.next", {}).catch((e) => toast(e.message, "error"))),
        }, "下一回合 →")
      : null;

    const endTurnBtn = canEndTurn
      ? el("button", {
          type: "button",
          class: "btn-soft btn-sm",
          onClick: () => runGuarded(endTurnBtn, () => act("game.end_turn", {}).catch((e) => toast(e.message, "error"))),
        }, "结束本回合")
      : null;

    const collectBtn = isCombatAdmin
      ? el("button", {
          type: "button",
          class: `btn-sm${game.collecting ? " btn-soft" : ""}`,
          onClick: () => runGuarded(collectBtn, () => act("game.collect", { enabled: !game.collecting }).catch((e) => toast(e.message, "error"))),
        }, game.collecting ? "✓ 正在收集先攻" : "开启先攻收集")
      : null;

    const reactingName = game.reaction ? (seatMap.get(game.reaction.seat) || game.reaction.seat || "成员") : "";

    const statusCard = el(
      "div",
      { class: "tool-card" },
      el(
        "div",
        { class: "tool-card-head" },
        el("h3", { class: "tool-card-title" }, inCombat ? `⚔ ${rs === "coc" ? "敏捷战斗轮" : "战斗轮"} · 第 ${game.round || 1} 轮` : (rs === "coc" ? "◈ 自由探索模式" : "❖ 自由探索模式")),
        el("span", { class: `badge ${inCombat ? (rs === "coc" ? "badge-coc" : "badge-dnd") : ""}` }, inCombat ? (game.ended ? "本回合已结束" : "行动中") : "非战斗")
      ),
      currentUnit
        ? el(
            "div",
            { class: "banner-alert" },
            el("span", null, `当前行动：${currentUnit.name}`),
            game.proxy
              ? el("div", { style: { display: "flex", alignItems: "center", gap: "6px", flexWrap: "wrap" } },
                  el("span", { class: "badge badge-accent" }, proxiedUnit ? `代演：${proxiedUnit.name}` : "代演中"),
                  exitProxyBtn
                )
              : null
          )
        : game.proxy
          ? el(
              "div",
              { class: "banner-alert" },
              el("span", null, proxiedUnit ? `正在代演：${proxiedUnit.name}` : "当前处于代理发言状态"),
              exitProxyBtn
            )
          : null,
      game.reaction
        ? el(
            "div",
            { class: "banner-alert warn" },
            el("span", null, `临时响应 · ${reactingName}：${game.reaction.reason || "响应中"}`),
            completeReactionBtn
          )
        : null,
      el(
        "div",
        { style: { display: "flex", flexWrap: "wrap", gap: "6px" } },
        toggleModeBtn,
        nextTurnBtn,
        endTurnBtn,
        !waiting && isCombatAdmin && inCombat
          ? el("button", {
              type: "button",
              class: "btn-sm",
              onClick: openReactionModal,
            }, "点名响应")
          : null,
        collectBtn
      )
    );
    const setting = rollSetting(game.encounters, act, isRoomWritable(currentView));
    const wait = waitingControl(game.encounters?.starting || game.encounters?.active, isCombatAdmin && hasPerm(currentView, "map") && hasPerm(currentView, "cards"), act);
    if (setting) statusCard.append(setting);
    if (wait) statusCard.append(wait);
    root.append(statusCard, tactical.el, encounters.el);

    // 2. Initiative Roster Card
    const initHeaderActions = el("div", { style: { display: "flex", gap: "4px", flexWrap: "wrap" } });
    if (isCombatAdmin) {
      initHeaderActions.append(
        el("button", { type: "button", class: "btn-xs btn-soft", onClick: () => openUnitModal(null) }, "+ 单位"),
        el("button", { type: "button", class: "btn-xs", onClick: openBatchUnitsModal }, "批量")
      );
      if (units.length && rolls.length) {
        initHeaderActions.append(
          el("button", { type: "button", class: "btn-xs", onClick: openImportInitRollModal }, "导入骰点")
        );
      }
      if (units.length && !waiting && !game.encounters?.active) {
        const autoBtn = el("button", {
          type: "button",
          class: "btn-xs",
          onClick: () => runGuarded(autoBtn, async () => {
            try {
              await act("game.initiative_auto", { ids: units.map((u) => u.id), expression: rs === "coc" ? "1d100" : "1d20" });
              toast("已自动代掷先攻", "ok");
            } catch (err) {
              toast(err.message || "自动先攻失败", "error");
            }
          }),
        }, rs === "coc" ? "自动 1d100" : "自动 1d20");
        initHeaderActions.append(autoBtn);
      }
    }

    const initList = el("div", { class: "init-list" });
    if (!units.length) {
      initList.append(el("div", { class: "empty-state", style: { padding: "16px" } }, rs === "coc" ? "敏捷顺位表为空。主持人可点击「+ 单位」按 DEX 添加参战者。" : "先攻表为空。主持人可点击「+ 单位」添加参战单位。"));
    } else {
      for (let i = 0; i < units.length; i++) {
        const u = units[i];
        const isCurrent = u.id === game.current;
        const isProxied = game.proxy?.unit === u.id;
        const canProxy = inCombat && isCurrent && !game.ended && !isProxied && (isCombatAdmin || u.controller === meId);
        const ownerLabel = u.seat ? seatMap.get(u.seat) : "";
        const ctrlLabel = u.controller && u.controller !== u.seat ? seatMap.get(u.controller) : "";
        initList.append(
          el(
            "div",
            { class: `init-row${isCurrent ? " is-current" : ""}${u.active === false ? " is-inactive" : ""}` },
            el(
              "div",
              { style: { display: "flex", alignItems: "center", gap: "8px", minWidth: "0" } },
              el("span", { class: "init-score" }, String(u.score ?? 0)),
              el(
                "div",
                { style: { minWidth: "0" } },
                el("div", { class: "truncate", style: { fontWeight: "600", fontSize: "13px" } }, u.name),
                el(
                  "div",
                  { style: { display: "flex", gap: "4px", marginTop: "2px", flexWrap: "wrap" } },
                  u.hidden ? el("span", { class: "badge badge-dm" }, "隐藏") : null,
                  u.active === false ? el("span", { class: "badge" }, "退场") : null,
                  isProxied ? el("span", { class: "badge badge-accent" }, "代演中") : null,
                  ownerLabel ? el("span", { class: "field-hint" }, ownerLabel) : null,
                  ctrlLabel ? el("span", { class: "field-hint" }, `代理:${ctrlLabel}`) : null
                )
              )
            ),
            el(
              "div",
              { style: { display: "flex", gap: "3px", flexShrink: "0", flexWrap: "wrap", justifyContent: "flex-end" } },
              !waiting && isCombatAdmin && inCombat && u.active !== false
                ? el("button", {
                    type: "button",
                    class: "btn-xs btn-ghost",
                    title: "设为当前行动单位",
                    onClick: () => act("game.focus", { id: u.id }).catch((e) => toast(e.message, "error")),
                  }, "▶")
                : null,
              canProxy
                ? el("button", {
                    type: "button",
                    class: "btn-xs btn-ghost",
                    title: "代理此单位场内发言",
                    onClick: () => act("game.proxy", { id: u.id }).catch((e) => toast(e.message, "error")),
                  }, "代演")
                : null,
              isCombatAdmin
                ? el("button", {
                    type: "button",
                    class: "btn-xs btn-ghost",
                    title: u.hidden ? "公开此伏击单位" : "设为仅主持可见",
                    onClick: () => act("game.unit", { id: u.id, hidden: !u.hidden }).catch((e) => toast(e.message, "error")),
                  }, u.hidden ? "公开" : "隐藏")
                : null,
              isCombatAdmin
                ? el("button", {
                    type: "button",
                    class: "btn-xs btn-ghost",
                    title: u.active === false ? "重新加入战斗" : "暂停该单位的回合，保留棋子和先攻记录",
                    onClick: () => act("game.unit", { id: u.id, active: u.active === false }).catch((e) => toast(e.message, "error")),
                  }, u.active === false ? "加入" : "退场")
                : null,
              isCombatAdmin
                ? el("button", {
                    type: "button",
                    class: "btn-xs btn-ghost",
                    title: "编辑单位先攻与归属",
                    onClick: () => openUnitModal(u),
                  }, "编辑")
                : null,
              isCombatAdmin && i > 0
                ? el("button", {
                    type: "button",
                    class: "btn-xs btn-ghost",
                    title: "上移",
                    onClick: () => {
                      const ids = units.map((x) => x.id);
                      [ids[i - 1], ids[i]] = [ids[i], ids[i - 1]];
                      act("game.order", { ids }).catch((e) => toast(e.message, "error"));
                    },
                  }, "↑")
                : null,
              isCombatAdmin && i < units.length - 1
                ? el("button", {
                    type: "button",
                    class: "btn-xs btn-ghost",
                    title: "下移",
                    onClick: () => {
                      const ids = units.map((x) => x.id);
                      [ids[i + 1], ids[i]] = [ids[i], ids[i + 1]];
                      act("game.order", { ids }).catch((e) => toast(e.message, "error"));
                    },
                  }, "↓")
                : null,
              isCombatAdmin
                ? el("button", {
                    type: "button",
                    class: "btn-xs btn-danger",
                    title: "移除单位",
                    onClick: () => {
                      const data = confirmUnitRemoval(currentView, u);
                      if (data) act("game.unit_remove", data).catch((e) => toast(e.message, "error"));
                    },
                  }, "✕")
                : null
            )
          )
        );
      }
    }

    root.append(
      el(
        "div",
        { class: "tool-card" },
        el("div", { class: "tool-card-head" }, el("h3", { class: "tool-card-title" }, `${rs === "coc" ? "敏捷先攻列表" : "先攻列表"} (${units.length})`), initHeaderActions),
        initList
      )
    );

    // 3. Combat Macros Management
    const macros = Object.entries(game.macros || {});
    if (isCombatAdmin || macros.length) {
      root.append(
        el(
          "div",
          { class: "tool-card" },
          el(
            "div",
            { class: "tool-card-head" },
            el("h3", { class: "tool-card-title" }, "⚡ 常用战斗宏"),
            isCombatAdmin ? el("button", { type: "button", class: "btn-xs btn-soft", onClick: openMacroModal }, "+ 宏") : null
          ),
          macros.length
            ? el(
                "div",
                { class: "quick-chips" },
                macros.map(([name, expr]) =>
                  el(
                    "span",
                    { class: "badge" },
                    `${name}: ${expr}`,
                    isCombatAdmin
                      ? el("button", {
                          type: "button",
                          class: "btn-ghost btn-xs",
                          style: { padding: "0 3px" },
                          onClick: () => act("game.macro", { name, delete: true }).catch((e) => toast(e.message, "error")),
                        }, "✕")
                      : null
                  )
                )
              )
            : el("span", { class: "field-hint" }, "尚未配置宏。")
        )
      );
    }
  }

  return {
    el: root,
    update(view) {
      currentView = view;
      tactical.update(view);
      encounters.update(view);
      const g = view?.game || {};
      const digest = JSON.stringify({
        rs: normalizeRuleset(view),
        autoRoll: g.encounters?.autoRoll,
        starting: g.encounters?.starting,
        activePlan: g.encounters?.active?.id,
        waiting: g.encounters?.active?.waiting && [g.encounters.active.id, g.encounters.active.turn],
        mode: g.mode,
        round: g.round,
        current: g.current,
        ended: g.ended,
        collecting: g.collecting,
        initiative: g.initiative,
        reaction: g.reaction,
        proxy: g.proxy,
        macros: g.macros,
        rollsCount: (g.rolls || []).length,
        seats: (view?.seats || []).map((s) => `${s.id}:${s.name}`),
        admin: hasPerm(view, "combat"),
        writable: isRoomWritable(view),
        meId: view?.me?.id,
      });
      if (digest !== lastDigest) {
        lastDigest = digest;
        render();
      }
    },
  };
}
