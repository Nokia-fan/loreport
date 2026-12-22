import { createActionEditor, decodeActions } from "./v3/js/action-editor.js";
/**
 * Loreport Shared Personal Character Vault — UI Components (Lobby Manager & Room Import)
 *
 * Uses safe DOM construction (textContent only, never raw innerHTML for data) and native
 * <dialog> overlays for both the lobby and room workflows.
 */

import {
  CARD_RULESET_LIST,
  DEFAULT_RULE_NAMES,
  RESOURCE_DEFS,
  VAULT_LIMITS,
  createVaultId,
  formatExactTime,
  formatVaultTime,
  getCardTemplate,
  getConflictCode,
  getRulesetDisplayLabel,
  getStatDerivedTag,
  isConflictError,
  normalizeAlertList,
  normalizeCardRuleset,
  normalizeExistingCardDiff,
  sortCardsForRoom,
  summarizeCardStats,
  validateVaultCardDraft,
  vaultClient as defaultVaultClient,
} from "./character-vault.js";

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

function attachImeGuard(inputEl) {
  let composing = false;
  let justComposed = false;
  inputEl.addEventListener("compositionstart", () => {
    composing = true;
    justComposed = false;
  });
  inputEl.addEventListener("compositionend", () => {
    composing = false;
    justComposed = true;
    queueMicrotask(() => {
      justComposed = false;
    });
  });
  return (event) => composing || justComposed || Boolean(event?.isComposing) || event?.keyCode === 229;
}

function resolveDialogHost(explicitHost, fallbackContainer) {
  if (explicitHost && explicitHost.isConnected) return explicitHost;
  const main = document.querySelector("#desk #main");
  if (main && main.isConnected) return main;
  if (fallbackContainer && fallbackContainer.isConnected) return fallbackContainer;
  return document.body;
}

const vaultNavigationGuards = new Map();

function trackVaultDialogNavigation(dialog, canLeave, shouldWarnBeforeUnload) {
  const warnBeforeUnload = (event) => {
    if (!dialog.open || !shouldWarnBeforeUnload()) return;
    event.preventDefault();
    event.returnValue = "";
  };
  vaultNavigationGuards.set(dialog, canLeave);
  window.addEventListener("beforeunload", warnBeforeUnload);
  dialog.addEventListener("close", () => {
    vaultNavigationGuards.delete(dialog);
    window.removeEventListener("beforeunload", warnBeforeUnload);
  }, { once: true });
}

export function guardVaultHashNavigation(event) {
  for (const [dialog, canLeave] of vaultNavigationGuards) {
    if (dialog.open && dialog.isConnected && !canLeave()) {
      history.pushState(null, "", event.oldURL);
      return false;
    }
  }
  return true;
}

function statusLabel(status) {
  return status === "ready" ? "就绪" : "草稿";
}

function seatRoleLabel(role) {
  return (
    {
      kp: "主持人",
      assistant: "副主持",
      pl: "玩家",
      observer: "旁观者",
    }[String(role || "").toLowerCase()] ||
    role ||
    "成员"
  );
}

function rulesetBadge(cardOrRuleset, ruleText = "") {
  const rs = normalizeCardRuleset(cardOrRuleset);
  return dom(
    "span",
    { class: `vault-badge vault-ruleset-${rs}`, dataset: { ruleset: rs } },
    getRulesetDisplayLabel(cardOrRuleset, ruleText),
  );
}

function statusBadge(status) {
  const ready = status === "ready";
  return dom(
    "span",
    { class: `vault-badge ${ready ? "vault-status-ready" : "vault-status-draft"}` },
    statusLabel(status),
  );
}

function clonePlainObject(obj) {
  if (!obj || typeof obj !== "object" || Array.isArray(obj)) return {};
  return { ...obj };
}

function emitNotify(notify, message, kind = "info") {
  if (typeof notify === "function") notify(message, kind);
}

/* ==========================================================================
   Lobby Personal Character Vault Manager
   ========================================================================== */

export function mountPersonalCards(
  container,
  {
    notify = null,
    onAuthInvalid = null,
    actionId = () => createVaultId("req"),
    client = defaultVaultClient,
    dialogHost = null,
    initialAction = null,
  } = {},
) {
  const abortController = new AbortController();
  const { signal } = abortController;
  const activeDialogs = new Set();

  let cards = [];
  let totalCount = 0;
  let ownedCount = 0;
  let cardLimit = VAULT_LIMITS.MAX_CARDS;
  let filterRuleset = "all";
  let filterStatus = "all";
  let searchQuery = "";
  let loading = false;
  let loadError = "";
  let loadSeq = 0;
  let searchTimer = null;
  let duplicateAttempt = null;

  const root = dom("div", {
    class: "vault-shell",
    "data-testid": "vault-root",
  });

  const countPill = dom("span", { class: "vault-count-pill", "data-testid": "vault-count" }, "0 / 100");
  const createBtn = dom(
    "button",
    {
      type: "button",
      class: "vault-btn vault-btn-primary",
      "data-testid": "vault-create-btn",
      onClick: () => openEditorDialog(null),
    },
    "+ 新建角色卡",
  );
  const refreshBtn = dom(
    "button",
    {
      type: "button",
      class: "vault-btn vault-btn-ghost",
      "data-testid": "vault-refresh-btn",
      onClick: () => void loadCards(),
    },
    "↻ 刷新",
  );

  const header = dom(
    "div",
    { class: "vault-header" },
    dom(
      "div",
      { class: "vault-heading-block" },
      dom(
        "div",
        { class: "vault-title-row" },
        dom("h2", { id: "lobby-vault-title", class: "vault-title" }, "我的角色卡"),
        countPill,
      ),
      dom(
        "p",
        { class: "vault-subtitle" },
        "开团前可随时建卡或保存草稿。个人卡库默认仅你本人可见，带入战役后生成独立副本，不跨团互相影响。",
      ),
    ),
    dom("div", { class: "vault-header-actions" }, refreshBtn, createBtn),
  );

  // Filter & search bar
  const rulesetFilterButtons = new Map();
  const rulesetSeg = dom(
    "div",
    {
      class: "vault-segmented",
      role: "group",
      "aria-label": "按规则筛选",
      "data-testid": "vault-filter-ruleset",
    },
    [
      { id: "all", label: "全部规则" },
      { id: "coc", label: "CoC" },
      { id: "dnd", label: "D&D" },
      { id: "custom", label: "自定义" },
    ].map((opt) => {
      const btn = dom(
        "button",
        {
          type: "button",
          class: `vault-seg-btn${opt.id === filterRuleset ? " active" : ""}`,
          "aria-pressed": String(opt.id === filterRuleset),
          dataset: { ruleset: opt.id },
          onClick: () => {
            if (filterRuleset === opt.id) return;
            filterRuleset = opt.id;
            syncFilterControls();
            void loadCards();
          },
        },
        opt.label,
      );
      rulesetFilterButtons.set(opt.id, btn);
      return btn;
    }),
  );

  const statusSelect = dom(
    "select",
    {
      class: "vault-select vault-status-select",
      "aria-label": "按状态筛选",
      "data-testid": "vault-filter-status",
      onChange: () => {
        filterStatus = statusSelect.value;
        void loadCards();
      },
    },
    dom("option", { value: "all" }, "全部状态"),
    dom("option", { value: "draft" }, "仅草稿"),
    dom("option", { value: "ready" }, "仅就绪"),
  );

  const searchInput = dom("input", {
    type: "search",
    class: "vault-input vault-search-input",
    placeholder: "搜索角色名、规则或外貌…",
    maxlength: String(VAULT_LIMITS.MAX_QUERY_LEN),
    "aria-label": "搜索个人角色卡",
    "data-testid": "vault-search",
  });
  const isSearchComposing = attachImeGuard(searchInput);
  const scheduleSearch = () => {
    clearTimeout(searchTimer);
    searchTimer = setTimeout(() => {
      searchQuery = searchInput.value.trim();
      void loadCards();
    }, 220);
  };
  searchInput.addEventListener("input", (event) => {
    if (isSearchComposing(event)) return;
    scheduleSearch();
  });
  searchInput.addEventListener("compositionend", scheduleSearch);

  const toolbar = dom(
    "div",
    { class: "vault-toolbar" },
    rulesetSeg,
    dom("div", { class: "vault-toolbar-right" }, statusSelect, searchInput),
  );

  const feedbackBanner = dom("div", { class: "vault-banner vault-banner-error", role: "alert", hidden: true });
  const listHost = dom("div", { class: "vault-list-host", "data-testid": "vault-card-list" });

  root.append(header, toolbar, feedbackBanner, listHost);
  container.replaceChildren(root);

  function syncFilterControls() {
    for (const [id, btn] of rulesetFilterButtons.entries()) {
      const active = id === filterRuleset;
      btn.classList.toggle("active", active);
      btn.setAttribute("aria-pressed", String(active));
    }
    statusSelect.value = filterStatus;
  }

  function handleError(err, fallbackMsg) {
    if (err?.name === "AbortError" || signal.aborted) return;
    if (err?.status === 401) {
      onAuthInvalid?.(err);
      return;
    }
    const msg = err?.message || fallbackMsg || "操作失败，请重试";
    emitNotify(notify, msg, "error");
    return msg;
  }

  async function loadCards({ quiet = false } = {}) {
    const seq = ++loadSeq;
    loading = true;
    if (!quiet) {
      loadError = "";
      feedbackBanner.hidden = true;
      renderList();
    }
    refreshBtn.disabled = true;
    try {
      const res = await client.listCards({
        ruleset: filterRuleset,
        status: filterStatus,
        q: searchQuery,
        signal,
      });
      if (signal.aborted || seq !== loadSeq) return;
      cards = Array.isArray(res.cards) ? res.cards : [];
      totalCount = Number.isFinite(Number(res.total)) ? Number(res.total) : cards.length;
      ownedCount = Number.isFinite(Number(res.ownedCount)) ? Number(res.ownedCount) : totalCount;
      cardLimit = Number.isFinite(Number(res.limit)) ? Number(res.limit) : VAULT_LIMITS.MAX_CARDS;
      countPill.textContent =
        ownedCount !== totalCount
          ? `${totalCount} / 共 ${ownedCount}（上限 ${cardLimit}）`
          : `${ownedCount} / ${cardLimit}`;
      createBtn.disabled = ownedCount >= cardLimit;
      createBtn.title = ownedCount >= cardLimit ? `已达到个人卡库上限（${cardLimit} 张）` : "";
      loadError = "";
      feedbackBanner.hidden = true;
    } catch (err) {
      if (signal.aborted || seq !== loadSeq) return;
      if (err?.status === 401) {
        onAuthInvalid?.(err);
        return;
      }
      loadError = err?.message || "加载个人角色卡失败";
      feedbackBanner.textContent = loadError;
      feedbackBanner.hidden = false;
    } finally {
      if (!signal.aborted && seq === loadSeq) {
        loading = false;
        refreshBtn.disabled = false;
        renderList();
      }
    }
  }

  async function handleEditCard(cardSummary, triggerBtn) {
    if (duplicateAttempt?.cardId !== cardSummary.id && !duplicateAttempt?.pending) duplicateAttempt = null;
    if (triggerBtn) triggerBtn.disabled = true;
    try {
      const res = await client.getCard(cardSummary.id, { signal });
      if (signal.aborted) return;
      if (!res?.card) throw new Error("角色卡数据不可用");
      openEditorDialog(res.card);
    } catch (err) {
      handleError(err, "读取角色卡详情失败");
    } finally {
      if (triggerBtn && triggerBtn.isConnected) triggerBtn.disabled = false;
    }
  }

  async function handleDuplicateCard(cardSummary, triggerBtn) {
    if (triggerBtn.disabled || duplicateAttempt?.pending) return;
    if (duplicateAttempt?.cardId !== cardSummary.id) {
      duplicateAttempt = { cardId: cardSummary.id, requestId: actionId(), pending: false };
    }
    const attempt = duplicateAttempt;
    attempt.pending = true;
    triggerBtn.disabled = true;
    try {
      const res = await client.duplicateCard(cardSummary.id, { requestId: attempt.requestId }, { signal });
      if (signal.aborted) return;
      const created = res?.card;
      if (!created) throw new Error("未收到复制结果，请重试");
      if (duplicateAttempt === attempt) duplicateAttempt = null;
      emitNotify(notify, `已复制角色卡「${created.name || "未命名草稿"}」`, "success");
      await loadCards({ quiet: true });
    } catch (err) {
      if (duplicateAttempt === attempt && err?.status >= 400 && err.status < 500) {
        duplicateAttempt = null;
      }
      handleError(err, "复制角色卡失败");
    } finally {
      attempt.pending = false;
      if (triggerBtn.isConnected) triggerBtn.disabled = false;
    }
  }

  async function handleDeleteCard(cardSummary, triggerBtn) {
    const displayName = cardSummary.name || "未命名草稿";
    if (
      !window.confirm(
        `确定删除个人角色卡「${displayName}」吗？\n删除后无法恢复，但不会影响已带入各战役的独立角色副本。`,
      )
    ) {
      return;
    }
    triggerBtn.disabled = true;
    try {
      await client.deleteCard(
        cardSummary.id,
        cardSummary.version != null ? { expectedVersion: cardSummary.version } : {},
        { signal },
      );
      if (signal.aborted) return;
      if (duplicateAttempt?.cardId === cardSummary.id) duplicateAttempt = null;
      emitNotify(notify, `已删除角色卡「${displayName}」`, "info");
      await loadCards({ quiet: true });
    } catch (err) {
      if (isConflictError(err)) {
        emitNotify(notify, err.message || "角色卡已在其他窗口更新，已刷新列表", "warn");
        await loadCards({ quiet: true });
      } else {
        handleError(err, "删除角色卡失败");
      }
    } finally {
      if (triggerBtn.isConnected) triggerBtn.disabled = false;
    }
  }

  function renderCardItem(card) {
    const displayName = String(card.name || "").trim();
    const stats = summarizeCardStats(card, 5);
    const coreCount = Number.isFinite(Number(card.coreCount))
      ? Number(card.coreCount)
      : Object.keys(card.core || {}).length;
    const archiveCount = Number.isFinite(Number(card.archiveCount))
      ? Number(card.archiveCount)
      : Object.keys(card.archive || {}).length;

    const editBtn = dom(
      "button",
      {
        type: "button",
        class: "vault-btn vault-btn-soft vault-btn-sm",
        "data-testid": `vault-edit-${card.id}`,
        onClick: () => void handleEditCard(card, editBtn),
      },
      "编辑",
    );
    const dupBtn = dom(
      "button",
      {
        type: "button",
        class: "vault-btn vault-btn-ghost vault-btn-sm",
        "data-testid": `vault-duplicate-${card.id}`,
        onClick: () => void handleDuplicateCard(card, dupBtn),
      },
      "复制",
    );
    const delBtn = dom(
      "button",
      {
        type: "button",
        class: "vault-btn vault-btn-danger vault-btn-sm",
        "data-testid": `vault-delete-${card.id}`,
        onClick: () => void handleDeleteCard(card, delBtn),
      },
      "删除",
    );

    const statChips = stats.length
      ? dom(
          "div",
          { class: "vault-stat-chips" },
          stats.map(({ key, value }) =>
            dom(
              "span",
              { class: "vault-stat-chip" },
              dom("span", { class: "vault-stat-chip-k" }, key),
              dom("strong", { class: "vault-stat-chip-v" }, String(value)),
            ),
          ),
        )
      : dom("div", { class: "vault-card-muted" }, "尚未录入核心数值");

    const updatedLabel = formatVaultTime(card.updatedAt);
    const exactLabel = formatExactTime(card.updatedAt);

    return dom(
      "article",
      {
        class: "vault-card",
        dataset: {
          cardId: card.id,
          ruleset: normalizeCardRuleset(card),
          status: card.status || "draft",
        },
        "data-testid": `vault-card-${card.id}`,
      },
      dom(
        "div",
        { class: "vault-card-top" },
        dom(
          "h3",
          { class: `vault-card-name${displayName ? "" : " is-untitled"}` },
          displayName || "未命名草稿",
        ),
        dom(
          "div",
          { class: "vault-card-badges" },
          rulesetBadge(card),
          statusBadge(card.status),
        ),
      ),
      card.appearance
        ? dom("p", { class: "vault-card-appearance" }, card.appearance)
        : null,
      statChips,
      dom(
        "div",
        { class: "vault-card-meta" },
        dom("span", null, `${coreCount} 项数值 · ${archiveCount} 个栏目`),
        dom("time", { title: exactLabel }, `更新于 ${updatedLabel}`),
      ),
      dom("div", { class: "vault-card-actions" }, editBtn, dupBtn, delBtn),
    );
  }

  function renderList() {
    listHost.replaceChildren();
    if (loading && !cards.length) {
      listHost.append(dom("div", { class: "vault-empty", role: "status" }, "正在加载个人角色卡…"));
      return;
    }
    if (!cards.length) {
      const hasFilters = filterRuleset !== "all" || filterStatus !== "all" || Boolean(searchQuery);
      if (hasFilters) {
        listHost.append(
          dom(
            "div",
            { class: "vault-empty" },
            dom("p", null, "没有符合当前筛选条件的角色卡。"),
            dom(
              "button",
              {
                type: "button",
                class: "vault-btn vault-btn-soft",
                onClick: () => {
                  filterRuleset = "all";
                  filterStatus = "all";
                  searchQuery = "";
                  searchInput.value = "";
                  syncFilterControls();
                  void loadCards();
                },
              },
              "清除筛选",
            ),
          ),
        );
      } else {
        listHost.append(
          dom(
            "div",
            { class: "vault-empty vault-empty-welcome" },
            dom("h3", null, "还没有个人角色卡"),
            dom(
              "p",
              null,
              "无需等待邀请码，现在就可以提前车卡、使用 .st 或整段文本导入，写到一半随时存为草稿。",
            ),
            dom(
              "div",
              { class: "vault-quick-create-row" },
              dom(
                "button",
                {
                  type: "button",
                  class: "vault-btn vault-btn-soft",
                  "data-testid": "vault-quick-coc",
                  onClick: () => openEditorDialog(null, { initialRuleset: "coc" }),
                },
                "新建 CoC 调查员",
              ),
              dom(
                "button",
                {
                  type: "button",
                  class: "vault-btn vault-btn-soft",
                  "data-testid": "vault-quick-dnd",
                  onClick: () => openEditorDialog(null, { initialRuleset: "dnd" }),
                },
                "新建 D&D 冒险者",
              ),
              dom(
                "button",
                {
                  type: "button",
                  class: "vault-btn vault-btn-soft",
                  "data-testid": "vault-quick-custom",
                  onClick: () => openEditorDialog(null, { initialRuleset: "custom" }),
                },
                "新建自定义角色",
              ),
            ),
          ),
        );
      }
      return;
    }
    listHost.append(dom("div", { class: "vault-grid" }, cards.map(renderCardItem)));
  }

  /* ---- Card Editor Modal ---- */

  function openEditorDialog(existingCard, { initialRuleset = "coc" } = {}) {
    const isNew = !existingCard;
    const initRs = existingCard ? normalizeCardRuleset(existingCard) : normalizeCardRuleset(initialRuleset);
    const initTpl = getCardTemplate(initRs);

    let cardId = existingCard?.id || null;
    let version = existingCard?.version ?? null;
    let state = {
      name: String(existingCard?.name || ""),
      ruleset: initRs,
      rule: String(existingCard?.rule || (isNew ? initTpl.defaultRule : "")),
      status: existingCard?.status === "ready" ? "ready" : "draft",
      appearance: String(existingCard?.appearance || ""),
      core: clonePlainObject(existingCard?.core),
      archive: clonePlainObject(existingCard?.archive),
      resourceKeys: clonePlainObject(existingCard?.resourceKeys),
      rawText: String(existingCard?.rawText || ""),
    };

    let dirty = false;
    let operation = "";
    let appliedStText = "";
    let appliedCardText = "";
    let createAttempt = null; // { sig, requestId }

    const dialog = dom("dialog", {
      class: "vault-dialog vault-editor-dialog",
      "aria-labelledby": "vault-editor-heading",
      "data-testid": "vault-editor-dialog",
    });

    const headingEl = dom(
      "h2",
      { id: "vault-editor-heading", class: "vault-dialog-title" },
      isNew ? "新建个人角色卡" : `编辑角色卡 · ${state.name || "未命名草稿"}`,
    );
    const dirtyTag = dom("span", { class: "vault-dirty-tag", hidden: true }, "未保存修改");

    function hasUnappliedInput() {
      const st = stInput.value.trim();
      const text = textInput.value.trim();
      return Boolean(
        (st && st !== appliedStText) ||
        (text && text !== appliedCardText) ||
        addStatKeyInput.value || addStatValInput.value || addStatValInput.validity.badInput
      );
    }

    function syncEditorStatus() {
      const hasChanges = dirty || hasUnappliedInput();
      dirtyTag.hidden = !hasChanges;
      const progress = { save: "正在保存…", parse: "正在解析…", reload: "正在重新加载…" };
      const savedStatus = isNew
        ? "随时可先存为草稿，退出重登后可继续编辑。"
        : `当前版本 v${version ?? 1}`;
      footerStatus.textContent = progress[operation] || (hasChanges ? "有未保存修改" : savedStatus);
    }

    function markDirty() {
      dirty = true;
      syncEditorStatus();
    }

    function setOperation(next) {
      operation = next;
      fields.disabled = saveDraftBtn.disabled = saveReadyBtn.disabled = Boolean(next);
      cancelBtn.disabled = closeBtn.disabled = next === "save";
      syncEditorStatus();
    }

    function canLeave() {
      return operation !== "save" &&
        (!(dirty || hasUnappliedInput() || operation) ||
          window.confirm("有尚未保存的角色卡修改，确定放弃并关闭吗？"));
    }

    function requestClose() {
      if (canLeave()) dialog.close();
    }

    function validateEditorInputs(container = fields, ignoredInput = null) {
      const invalid = [...container.querySelectorAll(".vault-core-num-input:invalid, .vault-archive-key-input:invalid")]
        .find((input) => input !== ignoredInput);
      if (!invalid) return true;
      showEditorError(invalid.validationMessage);
      invalid.focus();
      return false;
    }

    const closeBtn = dom(
      "button",
      {
        type: "button",
        class: "vault-icon-close",
        "aria-label": "关闭编辑器",
        onClick: requestClose,
      },
      "✕",
    );

    dialog.addEventListener("cancel", (event) => {
      if (!canLeave()) event.preventDefault();
    });

    const errorBox = dom("div", { class: "vault-banner vault-banner-error", role: "alert", hidden: true });
    const conflictReloadBtn = dom(
      "button",
      {
        type: "button",
        class: "vault-btn vault-btn-soft vault-btn-sm",
        hidden: true,
        onClick: async () => {
          if (!cardId || operation) return;
          setOperation("reload");
          try {
            const res = await client.getCard(cardId, { signal });
            if (!res?.card || signal.aborted || !dialog.open) return;
            const fresh = res.card;
            version = fresh.version;
            state = {
              name: String(fresh.name || ""),
              ruleset: normalizeCardRuleset(fresh),
              rule: String(fresh.rule || ""),
              status: fresh.status === "ready" ? "ready" : "draft",
              appearance: String(fresh.appearance || ""),
              core: clonePlainObject(fresh.core),
              archive: clonePlainObject(fresh.archive),
              resourceKeys: clonePlainObject(fresh.resourceKeys),
              rawText: String(fresh.rawText || ""),
            };
            dirty = false;
            clearEditorError();
            syncAllEditorControls();
            emitNotify(notify, "已重新载入最新角色卡版本", "info");
          } catch (err) {
            if (signal.aborted || !dialog.open) return;
            if (err?.status === 401) {
              dialog.close();
              onAuthInvalid?.(err);
              return;
            }
            showEditorError(err?.message || "重新加载失败");
          } finally {
            setOperation("");
          }
        },
      },
      "重新加载最新版本",
    );
    const errorWrap = dom("div", { class: "vault-error-row", hidden: true }, errorBox, conflictReloadBtn);

    function showEditorError(msg, { conflict = false } = {}) {
      errorBox.textContent = msg;
      errorBox.hidden = false;
      conflictReloadBtn.hidden = !(conflict && cardId);
      errorWrap.hidden = false;
    }

    function clearEditorError() {
      errorBox.textContent = "";
      errorBox.hidden = true;
      conflictReloadBtn.hidden = true;
      errorWrap.hidden = true;
    }

    // ---- 1. Basic Info ----
    const nameInput = dom("input", {
      type: "text",
      class: "vault-input",
      value: state.name,
      maxlength: String(VAULT_LIMITS.MAX_NAME_LEN),
      placeholder: "角色名称（保存草稿可留空，标记就绪前需填写）",
      "data-testid": "vault-name-input",
      onInput: () => {
        state.name = nameInput.value;
        markDirty();
      },
    });

    const rulesetSelect = dom(
      "select",
      {
        class: "vault-select",
        "data-testid": "vault-ruleset-select",
        onChange: () => {
          if (!validateEditorInputs(coreGrid)) {
            rulesetSelect.value = state.ruleset;
            return;
          }
          const nextRs = normalizeCardRuleset(rulesetSelect.value);
          const prevRuleLower = state.rule.trim().toLowerCase();
          state.ruleset = nextRs;
          if (DEFAULT_RULE_NAMES.has(prevRuleLower)) {
            state.rule = getCardTemplate(nextRs).defaultRule;
            ruleInput.value = state.rule;
          }
          markDirty();
          syncRulesetDependentUi();
        },
      },
      CARD_RULESET_LIST.map((tpl) =>
        dom("option", { value: tpl.id, selected: tpl.id === state.ruleset }, tpl.label),
      ),
    );

    const ruleInput = dom("input", {
      type: "text",
      class: "vault-input",
      value: state.rule,
      maxlength: String(VAULT_LIMITS.MAX_RULE_LEN),
      placeholder: "选填，如 CoC 7th / D&D 5e / 村规",
      "data-testid": "vault-rule-input",
      onInput: () => {
        state.rule = ruleInput.value;
        markDirty();
      },
    });

    const currentStatusPill = statusBadge(state.status);

    // ---- 2. Quick Template / .st / Text Import ----
    const templateConfirmBar = dom("div", { class: "vault-inline-confirm", hidden: true });
    const parseNotice = dom("div", { class: "vault-banner vault-banner-info", role: "status", hidden: true });
    const suggestedAppBar = dom("div", { class: "vault-inline-confirm", hidden: true });

    function applyTemplate(mode) {
      if (!validateEditorInputs()) return;
      const tpl = getCardTemplate(state.ruleset);
      if (mode === "replace") {
        state.core = { ...tpl.core };
        const nextArchive = { ...state.archive };
        for (const [k, v] of Object.entries(tpl.archive)) {
          if (!(k in nextArchive)) nextArchive[k] = v;
        }
        state.archive = nextArchive;
      } else {
        for (const [k, v] of Object.entries(tpl.core)) {
          if (!(k in state.core)) state.core[k] = v;
        }
        for (const [k, v] of Object.entries(tpl.archive)) {
          if (!(k in state.archive)) state.archive[k] = v;
        }
      }
      templateConfirmBar.hidden = true;
      markDirty();
      renderCoreSection();
      renderArchiveSection();
      parseNotice.textContent =
        mode === "replace"
          ? `已按「${tpl.shortLabel}」模板重置核心数值并补充推荐栏目。`
          : `已按「${tpl.shortLabel}」模板补充未录入的数值与推荐栏目。`;
      parseNotice.hidden = false;
    }

    const templateBtn = dom(
      "button",
      {
        type: "button",
        class: "vault-btn vault-btn-soft vault-btn-sm",
        "data-testid": "vault-template-btn",
        onClick: () => {
          const hasCore = Object.keys(state.core).length > 0;
          if (!hasCore) {
            applyTemplate("merge");
            return;
          }
          templateConfirmBar.replaceChildren(
            dom("span", null, "当前已有核心数值，请选择填入方式："),
            dom(
              "button",
              {
                type: "button",
                class: "vault-btn vault-btn-soft vault-btn-xs",
                "data-testid": "vault-template-merge",
                onClick: () => applyTemplate("merge"),
              },
              "仅补充缺失项",
            ),
            dom(
              "button",
              {
                type: "button",
                class: "vault-btn vault-btn-danger vault-btn-xs",
                "data-testid": "vault-template-replace",
                onClick: () => applyTemplate("replace"),
              },
              "替换全部核心数值",
            ),
            dom(
              "button",
              {
                type: "button",
                class: "vault-btn vault-btn-ghost vault-btn-xs",
                onClick: () => {
                  templateConfirmBar.hidden = true;
                },
              },
              "取消",
            ),
          );
          templateConfirmBar.hidden = false;
        },
      },
      "一键填入模板",
    );

    // .st import panel
    const stInput = dom("textarea", {
      class: "vault-textarea",
      rows: "3",
      maxlength: "4000",
      "aria-label": ".st 批量录卡文本",
      "data-testid": "vault-st-input",
      onInput: syncEditorStatus,
    });
    const stMergeSelect = dom(
      "select",
      { class: "vault-select vault-select-sm", "aria-label": ".st 合并方式" },
      dom("option", { value: "merge" }, "合并更新已有数值"),
      dom("option", { value: "replace" }, "替换全部核心数值"),
    );
    const stParseBtn = dom(
      "button",
      {
        type: "button",
        class: "vault-btn vault-btn-soft vault-btn-sm",
        "data-testid": "vault-st-parse-btn",
        onClick: () => void runParse("st"),
      },
      "解析并应用 .st",
    );
    const stDetails = dom(
      "details",
      { class: "vault-collapsible", "data-testid": "vault-st-details" },
      dom("summary", null, ".st 单行 / 批量录卡"),
      dom(
        "div",
        { class: "vault-collapsible-body" },
        stInput,
        dom("div", { class: "vault-inline-row" }, stMergeSelect, stParseBtn),
      ),
    );

    // Full-text import panel
    const textInput = dom("textarea", {
      class: "vault-textarea",
      rows: "6",
      maxlength: String(VAULT_LIMITS.MAX_RAW_TEXT_LEN),
      "aria-label": "整段角色卡文本导入",
      "data-testid": "vault-text-input",
      onInput: syncEditorStatus,
    });
    const textMergeSelect = dom(
      "select",
      { class: "vault-select vault-select-sm", "aria-label": "文本导入合并方式" },
      dom("option", { value: "merge" }, "合并更新数值与栏目"),
      dom("option", { value: "replace" }, "覆盖替换数值与栏目"),
    );
    const saveRawCheck = dom("input", { type: "checkbox" });
    const textParseBtn = dom(
      "button",
      {
        type: "button",
        class: "vault-btn vault-btn-soft vault-btn-sm",
        "data-testid": "vault-text-parse-btn",
        onClick: () => void runParse("text"),
      },
      "拆解并导入整段文本",
    );
    function keepCardText() {
      if (operation || !validateEditorInputs()) return;
      const text = textInput.value;
      if (!text.trim()) return showEditorError("请先粘贴角色卡文本");
      if (text.length > VAULT_LIMITS.MAX_ARCHIVE_VAL_LEN) {
        return showEditorError(`单个档案栏目最多 ${VAULT_LIMITS.MAX_ARCHIVE_VAL_LEN} 字，请分段存入。原文仍在输入框中。`);
      }
      const title = "角色卡原文";
      let key = title;
      let index = 1;
      while (key in state.archive && state.archive[key] !== text) key = title + " " + ++index;
      if (!(key in state.archive) && Object.keys(state.archive).length >= VAULT_LIMITS.MAX_ARCHIVE_ITEMS) {
        return showEditorError("档案栏目已满，请先整理已有栏目。");
      }
      clearEditorError();
      state.archive[key] = text;
      appliedCardText = text.trim();
      markDirty();
      renderArchiveSection();
      parseNotice.textContent = `已放入「${key}」，保存角色卡后可随卡带入战役。`;
      parseNotice.hidden = false;
    }

    const textDetails = dom(
      "details",
      { class: "vault-collapsible", "data-testid": "vault-text-details" },
      dom("summary", null, "粘贴角色卡原文或拆解导入"),
      dom(
        "div",
        { class: "vault-collapsible-body" },
        textInput,
        dom("div", { class: "vault-inline-row" },
          dom("button", {
            type: "button", class: "vault-btn vault-btn-soft vault-btn-sm",
            "data-testid": "vault-keep-text", onClick: keepCardText,
          }, "原文存入档案"),
          dom("span", { class: "vault-hint" }, "保留原格式，带入后可供主持人和获授权的模型查阅。"),
        ),
        dom(
          "div",
          { class: "vault-inline-row" },
          textMergeSelect,
          dom("label", { class: "vault-check-label" }, saveRawCheck, "同步存入个人草稿笔记（不带入战役）"),
          textParseBtn,
        ),
      ),
    );

    async function runParse(mode) {
      if (operation || !validateEditorInputs()) return;
      const sourceText = (mode === "st" ? stInput.value : textInput.value).trim();
      if (!sourceText) {
        showEditorError(mode === "st" ? "请先输入 .st 录卡文本" : "请先粘贴角色卡文本");
        return;
      }
      clearEditorError();
      suggestedAppBar.hidden = true;
      setOperation("parse");
      try {
        const mergeMode = mode === "st" ? stMergeSelect.value : textMergeSelect.value;
        const res = await client.parseSource(
          {
            mode,
            text: sourceText,
            baseCore: state.core,
            baseArchive: state.archive,
            mergeMode,
          },
          { signal },
        );
        if (signal.aborted || !dialog.open) return;
        const nextCore = res.mergedCore && typeof res.mergedCore === "object"
          ? clonePlainObject(res.mergedCore)
          : mergeMode === "replace"
            ? clonePlainObject(res.core)
            : { ...state.core, ...clonePlainObject(res.core) };
        const nextArchive = res.mergedArchive && typeof res.mergedArchive === "object"
          ? clonePlainObject(res.mergedArchive)
          : mode === "text"
            ? mergeMode === "replace"
              ? clonePlainObject(res.archive)
              : { ...state.archive, ...clonePlainObject(res.archive) }
            : state.archive;

        state.core = nextCore;
        if (mode === "text") {
          if ("战棋动作" in state.archive || actionsDirty) {
            if (nextArchive["战棋动作"] != null && nextArchive["战棋动作"] !== state.archive["战棋动作"]) {
              showEditorError("解析结果也包含战棋动作。已保留现有动作，请对照导入文本核对。");
            }
            if ("战棋动作" in state.archive) nextArchive["战棋动作"] = state.archive["战棋动作"];
            else delete nextArchive["战棋动作"];
          } else resetActions(nextArchive);
          state.archive = nextArchive;
          if (saveRawCheck.checked) {
            state.rawText = sourceText.slice(0, VAULT_LIMITS.MAX_RAW_TEXT_LEN);
            rawTextInput.value = state.rawText;
            updateRawTextCount();
          }
          if (typeof res.suggestedAppearance === "string" && res.suggestedAppearance.trim()) {
            const suggested = res.suggestedAppearance.trim().slice(0, VAULT_LIMITS.MAX_APPEARANCE_LEN);
            if (!state.appearance.trim()) {
              state.appearance = suggested;
              appearanceInput.value = state.appearance;
              updateAppearanceCount();
            } else if (state.appearance.trim() !== suggested) {
              suggestedAppBar.replaceChildren(
                dom("span", null, "文本中识别到「外貌」描写，是否替换为当前公开外貌？"),
                dom(
                  "button",
                  {
                    type: "button",
                    class: "vault-btn vault-btn-soft vault-btn-xs",
                    onClick: () => {
                      state.appearance = suggested;
                      appearanceInput.value = suggested;
                      updateAppearanceCount();
                      markDirty();
                      suggestedAppBar.hidden = true;
                    },
                  },
                  "采用识别外貌",
                ),
                dom(
                  "button",
                  {
                    type: "button",
                    class: "vault-btn vault-btn-ghost vault-btn-xs",
                    onClick: () => {
                      suggestedAppBar.hidden = true;
                    },
                  },
                  "保留现有外貌",
                ),
              );
              suggestedAppBar.hidden = false;
            }
          }
        }
        if (mode === "st") appliedStText = sourceText;
        else appliedCardText = sourceText;
        markDirty();
        renderCoreSection();
        renderArchiveSection();

        const appliedCount = Array.isArray(res.appliedKeys)
          ? res.appliedKeys.length
          : Object.keys(res.core || {}).length;
        const overwritten = Array.isArray(res.overwrittenCoreKeys) ? res.overwrittenCoreKeys : [];
        const archCount = Object.keys(res.archive || {}).length;
        const warnList = normalizeAlertList(res.warnings);
        const parts = [];
        if (appliedCount) parts.push(`解析 ${appliedCount} 项核心数值`);
        if (overwritten.length) parts.push(`覆盖更新 ${overwritten.length} 项（${overwritten.slice(0, 4).join("、")}${overwritten.length > 4 ? "…" : ""}）`);
        if (mode === "text" && archCount) parts.push(`拆解 ${archCount} 个档案栏目`);
        if (warnList.length) parts.push(`提示：${warnList.map((w) => w.message).join("；")}`);
        parseNotice.textContent = parts.length ? parts.join("；") : "已完成解析。";
        parseNotice.hidden = false;
      } catch (err) {
        if (signal.aborted || !dialog.open) return;
        if (err?.status === 401) {
          dialog.close();
          onAuthInvalid?.(err);
          return;
        }
        showEditorError(err?.message || "解析失败，请检查格式");
      } finally {
        setOperation("");
      }
    }

    // ---- 3. Appearance ----
    const appearanceCount = dom("span", { class: "vault-char-count" });
    const appearanceInput = dom("textarea", {
      class: "vault-textarea",
      rows: "3",
      value: state.appearance,
      maxlength: String(VAULT_LIMITS.MAX_APPEARANCE_LEN),
      placeholder: "描述角色的外貌与第一印象（带入战役后对同桌公开可见）…",
      "data-testid": "vault-appearance-input",
      onInput: () => {
        state.appearance = appearanceInput.value;
        updateAppearanceCount();
        markDirty();
      },
    });
    function updateAppearanceCount() {
      appearanceCount.textContent = `${state.appearance.length} / ${VAULT_LIMITS.MAX_APPEARANCE_LEN}`;
    }
    updateAppearanceCount();

    // ---- 4. Core Stats ----
    const coreCountBadge = dom("span", { class: "vault-char-count" });
    const addStatKeyInput = dom("input", {
      type: "text",
      class: "vault-input vault-input-sm",
      maxlength: String(VAULT_LIMITS.MAX_CORE_KEY_LEN),
      placeholder: "属性或技能名（如 HP / 侦查 / AC）",
      "aria-label": "新增数值名称",
      "data-testid": "vault-add-stat-key",
      onInput: syncEditorStatus,
    });
    const addStatValInput = dom("input", {
      type: "number",
      class: "vault-input vault-input-sm vault-input-num",
      placeholder: "整数值",
      "aria-label": "新增数值",
      "data-testid": "vault-add-stat-val",
      onInput: syncEditorStatus,
    });
    const isAddKeyComposing = attachImeGuard(addStatKeyInput);
    const addCoreStat = () => {
      if (!validateEditorInputs(coreGrid)) return;
      const k = addStatKeyInput.value.trim();
      const rawVal = addStatValInput.value.trim();
      if (!k) {
        showEditorError("请输入数值名称");
        addStatKeyInput.focus();
        return;
      }
      if (!/^[+-]?\d+$/.test(rawVal)) {
        showEditorError(`数值「${k}」必须为整数`);
        addStatValInput.focus();
        return;
      }
      const n = Number.parseInt(rawVal, 10);
      if (Math.abs(n) > VAULT_LIMITS.MAX_CORE_ABS) {
        showEditorError(`数值绝对值不能超过 ${VAULT_LIMITS.MAX_CORE_ABS}`);
        return;
      }
      if (!(k in state.core) && Object.keys(state.core).length >= VAULT_LIMITS.MAX_CORE_ITEMS) {
        showEditorError(`核心数值最多 ${VAULT_LIMITS.MAX_CORE_ITEMS} 项`);
        return;
      }
      clearEditorError();
      state.core[k] = n;
      addStatKeyInput.value = "";
      addStatValInput.value = "";
      markDirty();
      renderCoreSection();
      addStatKeyInput.focus();
    };
    for (const inp of [addStatKeyInput, addStatValInput]) {
      inp.addEventListener("keydown", (e) => {
        if (e.key === "Enter" && !isAddKeyComposing(e)) {
          e.preventDefault();
          addCoreStat();
        }
      });
    }
    const addStatBtn = dom(
      "button",
      {
        type: "button",
        class: "vault-btn vault-btn-soft vault-btn-sm",
        "data-testid": "vault-add-stat-btn",
        onClick: addCoreStat,
      },
      "+ 添加数值",
    );
    const coreGrid = dom("div", { class: "vault-core-grid", "data-testid": "vault-core-grid" });

    function renderCoreSection() {
      const entries = Object.entries(state.core);
      coreCountBadge.textContent = `${entries.length} / ${VAULT_LIMITS.MAX_CORE_ITEMS}`;
      coreGrid.replaceChildren();
      if (!entries.length) {
        coreGrid.append(
          dom("div", { class: "vault-card-muted" }, "暂无核心数值。可点击上方「一键填入模板」、使用 .st 批量导入，或在上方手动添加。"),
        );
        return;
      }
      for (const [k, v] of entries) {
        const derivedText = getStatDerivedTag(state.ruleset, k, v);
        const derivedEl = dom("span", { class: "vault-core-derived", hidden: !derivedText }, derivedText);
        const valInput = dom("input", {
          type: "number",
          class: "vault-core-num-input",
          value: String(v),
          "aria-label": `${k} 数值`,
          onInput: () => {
            const raw = valInput.value.trim();
            const parsed = Number(raw);
            let error = "";
            if (!/^[+-]?\d+$/.test(raw)) error = `数值「${k}」必须为整数`;
            else if (Math.abs(parsed) > VAULT_LIMITS.MAX_CORE_ABS) {
              error = `数值绝对值不能超过 ${VAULT_LIMITS.MAX_CORE_ABS}`;
            }
            if (!error && !valInput.validity.valid) clearEditorError();
            valInput.setCustomValidity(error);
            markDirty();
            if (error) return;
            state.core[k] = parsed;
            const nextDerived = getStatDerivedTag(state.ruleset, k, parsed);
            derivedEl.textContent = nextDerived;
            derivedEl.hidden = !nextDerived;
          },
          onChange: () => {
            if (!valInput.validity.valid) showEditorError(valInput.validationMessage);
          },
        });
        const rmBtn = dom(
          "button",
          {
            type: "button",
            class: "vault-core-rm",
            "aria-label": `删除 ${k}`,
            title: `删除 ${k}`,
            onClick: () => {
              if (!validateEditorInputs(coreGrid, valInput)) return;
              if (!valInput.validity.valid) clearEditorError();
              delete state.core[k];
              markDirty();
              renderCoreSection();
            },
          },
          "✕",
        );
        coreGrid.append(
          dom(
            "div",
            { class: "vault-core-item", dataset: { statKey: k } },
            dom("span", { class: "vault-core-key", title: k }, k),
            valInput,
            derivedEl,
            rmBtn,
          ),
        );
      }
    }

    // Resource key mapping (optional collapsible)
    const resourceInputs = new Map();
    const resourceGrid = dom(
      "div",
      { class: "vault-resource-grid" },
      RESOURCE_DEFS.map((def) => {
        const inp = dom("input", {
          type: "text",
          class: "vault-input vault-input-sm",
          maxlength: String(VAULT_LIMITS.MAX_CORE_KEY_LEN),
          value: state.resourceKeys[def.id] || "",
          placeholder: `默认：${def.defaultKey}`,
          onInput: () => {
            const val = inp.value.trim();
            if (val) state.resourceKeys[def.id] = val;
            else delete state.resourceKeys[def.id];
            markDirty();
          },
        });
        resourceInputs.set(def.id, inp);
        return dom("label", { class: "vault-field-sm" }, dom("span", null, def.label), inp);
      }),
    );
    const resourceDetails = dom(
      "details",
      { class: "vault-collapsible" },
      dom("summary", null, "自定义资源快捷映射（可选）"),
      dom(
        "div",
        { class: "vault-collapsible-body" },
        dom("p", { class: "vault-hint" }, "如使用非默认属性名表示血量/理智/法术位，可在此指定映射键，留空使用系统默认。"),
        resourceGrid,
      ),
    );

    // ---- 5. Archive Sections ----
    // Keep incomplete rows across archive rerenders. Only malformed data uses the raw editor.
    const actionSummary = dom("summary");
    const actionDetails = dom("details", { class: "vault-collapsible", "data-testid": "vault-actions" }, actionSummary);
    let actionEditor, actionsDirty = false;
    function resetActions(archive) {
      actionsDirty = false;
      actionEditor = null;
      actionDetails.replaceChildren(actionSummary);
      try {
        const actions = decodeActions(archive);
        actionSummary.textContent = "手动补充战棋动作（可选）" + (actions.length ? ` · ${actions.length} 项` : "");
        actionEditor = createActionEditor({
          actions,
          get core() { return state.core; },
          get ruleset() { return state.ruleset; },
          onChange() {
            actionsDirty = true;
            actionSummary.textContent = "手动补充战棋动作（有修改）";
            markDirty();
          },
        });
        actionDetails.append(
          dom("p", { class: "vault-hint" }, "将自由文本放在档案分段中，带入后可交模型整理。没有模型或需要修正时再填动作。动作名可能公开。"),
          actionEditor.el,
        );
      } catch (error) {
        actionSummary.textContent = "战棋动作无法读取 · 已保留栏目原文";
        actionDetails.append(dom("p", { class: "vault-hint" }, error.message + "。请在档案分段中修复，保存后重新打开。"));
      }
    }

    const archiveCountBadge = dom("span", { class: "vault-char-count" });
    const suggestedChipsHost = dom("div", { class: "vault-chip-row" });
    const archiveListHost = dom("div", { class: "vault-archive-list", "data-testid": "vault-archive-list" });

    function addArchiveSection(presetTitle = "") {
      if (!validateEditorInputs(archiveListHost)) return;
      if (Object.keys(state.archive).length >= VAULT_LIMITS.MAX_ARCHIVE_ITEMS) {
        showEditorError(`档案栏目最多 ${VAULT_LIMITS.MAX_ARCHIVE_ITEMS} 个`);
        return;
      }
      let title = presetTitle.trim();
      if (!title) {
        let idx = 1;
        while (`新栏目 ${idx}` in state.archive) idx++;
        title = `新栏目 ${idx}`;
      }
      if (!(title in state.archive)) {
        state.archive[title] = "";
        markDirty();
        renderArchiveSection();
      }
      const targetEl = [...archiveListHost.querySelectorAll("[data-archive-key]")].find(
        (n) => n.dataset.archiveKey === title,
      );
      targetEl?.querySelector("textarea")?.focus();
    }

    const addArchiveBtn = dom(
      "button",
      {
        type: "button",
        class: "vault-btn vault-btn-soft vault-btn-sm",
        "data-testid": "vault-add-archive-btn",
        onClick: () => addArchiveSection(""),
      },
      "+ 新增栏目",
    );

    function renderSuggestedArchiveChips() {
      const tpl = getCardTemplate(state.ruleset);
      suggestedChipsHost.replaceChildren(
        ...tpl.suggestedSections.map((secName) =>
          dom(
            "button",
            {
              type: "button",
              class: "vault-chip-btn",
              onClick: () => addArchiveSection(secName),
            },
            `+ ${secName}`,
          ),
        ),
      );
    }

    function renderArchiveSection() {
      const entries = Object.entries(state.archive);
      archiveCountBadge.textContent = `${entries.length} / ${VAULT_LIMITS.MAX_ARCHIVE_ITEMS}`;
      archiveListHost.replaceChildren();
      if (!entries.length) {
        archiveListHost.append(
          dom("div", { class: "vault-card-muted" }, "暂无档案栏目。可点击上方推荐标签或「+ 新增栏目」编写背景、背包、法术或秘密。"),
        );
        return;
      }
      for (const [secKey, secVal] of entries) {
        if (secKey === "战棋动作" && actionEditor) continue;
        let currentKey = secKey;
        const lenCounter = dom("span", { class: "vault-char-count" }, `${String(secVal).length} / ${VAULT_LIMITS.MAX_ARCHIVE_VAL_LEN}`);
        const keyInput = dom("input", {
          type: "text",
          class: "vault-input vault-input-sm vault-archive-key-input",
          value: currentKey,
          maxlength: String(VAULT_LIMITS.MAX_ARCHIVE_KEY_LEN),
          "aria-label": "档案栏目名称",
          onInput: () => {
            const nextKey = keyInput.value.trim();
            const error = !nextKey
              ? "档案栏目名不能为空"
              : nextKey !== currentKey && nextKey === "战棋动作"
                ? "请使用下方的战棋动作编辑器"
              : nextKey !== currentKey && nextKey in state.archive
                ? `已存在同名栏目「${nextKey}」`
                : "";
            if (!error && !keyInput.validity.valid) clearEditorError();
            keyInput.setCustomValidity(error);
            markDirty();
          },
          onChange: () => {
            if (!keyInput.validity.valid) {
              showEditorError(keyInput.validationMessage);
              return;
            }
            const nextKey = keyInput.value.trim();
            if (nextKey === currentKey) return;
            const rebuilt = {};
            for (const [k, v] of Object.entries(state.archive)) {
              rebuilt[k === currentKey ? nextKey : k] = v;
            }
            state.archive = rebuilt;
            if (currentKey === "战棋动作") resetActions(state.archive);
            currentKey = nextKey;
            itemCard.dataset.archiveKey = nextKey;
            markDirty();
          },
        });
        const valTextarea = dom("textarea", {
          class: "vault-textarea",
          rows: "4",
          value: String(secVal ?? ""),
          maxlength: String(VAULT_LIMITS.MAX_ARCHIVE_VAL_LEN),
          placeholder: `填写「${currentKey}」内容…`,
          "aria-label": `${currentKey} 正文`,
          onInput: () => {
            state.archive[currentKey] = valTextarea.value;
            lenCounter.textContent = `${valTextarea.value.length} / ${VAULT_LIMITS.MAX_ARCHIVE_VAL_LEN}`;
            markDirty();
          },
        });
        const delSecBtn = dom(
          "button",
          {
            type: "button",
            class: "vault-btn vault-btn-ghost vault-btn-xs",
            onClick: () => {
              if (!validateEditorInputs(archiveListHost, keyInput)) return;
              if (!keyInput.validity.valid) clearEditorError();
              delete state.archive[currentKey];
              if (currentKey === "战棋动作") resetActions(state.archive);
              markDirty();
              renderArchiveSection();
            },
          },
          "删除栏目",
        );
        const itemCard = dom(
          "div",
          { class: "vault-archive-item", dataset: { archiveKey: currentKey } },
          dom("div", { class: "vault-archive-head" }, keyInput, lenCounter, delSecBtn),
          valTextarea,
        );
        archiveListHost.append(itemCard);
      }
    }

    // ---- 6. Private Draft Scratchpad (rawText) ----
    const rawTextCount = dom("span", { class: "vault-char-count" });
    const rawTextInput = dom("textarea", {
      class: "vault-textarea",
      rows: "4",
      value: state.rawText,
      maxlength: String(VAULT_LIMITS.MAX_RAW_TEXT_LEN),
      placeholder: "可暂存车卡草稿、灵感备忘或原始纯文本。此区域仅本人大厅可见，带入任何战役时绝不会发送至房间。",
      "data-testid": "vault-rawtext-input",
      onInput: () => {
        state.rawText = rawTextInput.value;
        updateRawTextCount();
        markDirty();
      },
    });
    function updateRawTextCount() {
      rawTextCount.textContent = `${state.rawText.length} / ${VAULT_LIMITS.MAX_RAW_TEXT_LEN}`;
    }
    updateRawTextCount();
    const rawTextDetails = dom(
      "details",
      { class: "vault-collapsible", open: Boolean(state.rawText) },
      dom(
        "summary",
        null,
        "个人车卡草稿笔记 / 原始文本",
        dom("span", { class: "vault-badge vault-badge-private" }, "仅大厅私有 · 不带入战役"),
      ),
      dom(
        "div",
        { class: "vault-collapsible-body" },
        dom("div", { class: "vault-section-subrow" }, dom("span", { class: "vault-hint" }, "仅保存于个人卡库，带入战役时自动剥离。"), rawTextCount),
        rawTextInput,
      ),
    );

    function syncRulesetDependentUi() {
      const tpl = getCardTemplate(state.ruleset);
      templateBtn.textContent = `一键填入 ${tpl.shortLabel} 模板`;
      stInput.placeholder = tpl.stPlaceholder;
      textInput.placeholder = tpl.textPlaceholder;
      renderSuggestedArchiveChips();
      renderCoreSection();
    }

    function syncAllEditorControls() {
      resetActions(state.archive);
      nameInput.value = state.name;
      rulesetSelect.value = state.ruleset;
      ruleInput.value = state.rule;
      appearanceInput.value = state.appearance;
      rawTextInput.value = state.rawText;
      for (const def of RESOURCE_DEFS) {
        const inp = resourceInputs.get(def.id);
        if (inp) inp.value = state.resourceKeys[def.id] || "";
      }
      currentStatusPill.textContent = statusLabel(state.status);
      currentStatusPill.className = `vault-badge ${state.status === "ready" ? "vault-status-ready" : "vault-status-draft"}`;
      updateAppearanceCount();
      updateRawTextCount();
      syncRulesetDependentUi();
      renderArchiveSection();
    }

    // ---- Footer Save Controls ----
    const footerStatus = dom("span", { class: "vault-hint" }, isNew ? "随时可先存为草稿，退出重登后可继续编辑。" : `当前版本 v${version ?? 1}`);
    const cancelBtn = dom("button", { type: "button", class: "vault-btn vault-btn-ghost", onClick: requestClose }, "取消");
    const saveDraftBtn = dom(
      "button",
      {
        type: "button",
        class: "vault-btn vault-btn-soft",
        "data-testid": "vault-save-draft-btn",
        onClick: () => void submitCard("draft"),
      },
      "保存草稿",
    );
    const saveReadyBtn = dom(
      "button",
      {
        type: "button",
        class: "vault-btn vault-btn-primary",
        "data-testid": "vault-save-ready-btn",
        onClick: () => void submitCard("ready"),
      },
      "保存并标记就绪",
    );

    async function submitCard(targetStatus) {
      if (operation || !validateEditorInputs()) return;
      clearEditorError();
      const archive = { ...state.archive };
      if (actionsDirty) {
        try {
          const actions = actionEditor.read();
          if (actions.length) archive["战棋动作"] = JSON.stringify(actions);
          else delete archive["战棋动作"];
        } catch (error) {
          actionDetails.open = true;
          showEditorError(error.message);
          return;
        }
      }
      const payload = {
        name: state.name.trim(),
        ruleset: state.ruleset,
        rule: state.rule.trim(),
        status: targetStatus,
        appearance: state.appearance,
        core: state.core,
        archive,
        resourceKeys: state.resourceKeys,
        rawText: state.rawText,
      };
      const errors = validateVaultCardDraft(payload);
      if (errors.length) {
        showEditorError(errors[0]);
        if (targetStatus === "ready" && !payload.name) nameInput.focus();
        return;
      }

      if (hasUnappliedInput() && !window.confirm("尚有未应用的导入文本或待添加数值，仍要保存并关闭吗？")) return;

      setOperation("save");
      try {
        let saved;
        if (!cardId) {
          const sig = JSON.stringify(payload);
          if (!createAttempt || createAttempt.sig !== sig) {
            createAttempt = { sig, requestId: actionId() };
          }
          const res = await client.createCard({ ...payload, requestId: createAttempt.requestId }, { signal });
          saved = res?.card;
        } else {
          const updatePayload = version != null ? { ...payload, expectedVersion: version } : payload;
          const res = await client.updateCard(cardId, updatePayload, { signal });
          saved = res?.card;
        }
        if (signal.aborted) return;
        if (!saved) throw new Error("未收到保存结果，请重试");
        dirty = false;
        dialog.close();
        emitNotify(
          notify,
          targetStatus === "ready"
            ? `角色卡「${saved?.name || payload.name}」已保存并标记为就绪`
            : `草稿「${saved?.name || "未命名草稿"}」已保存`,
          "success",
        );
        await loadCards({ quiet: true });
      } catch (err) {
        if (signal.aborted) return;
        if (err?.status === 401) {
          dirty = false;
          dialog.close();
          onAuthInvalid?.(err);
          return;
        }
        const conflict = isConflictError(err);
        if (conflict && !cardId) createAttempt = null;
        showEditorError(err?.message || "保存失败，请重试", { conflict });
      } finally {
        setOperation("");
      }
    }

    const fields = dom(
      "fieldset",
      { class: "vault-editor-fields", "aria-label": "角色卡编辑内容" },
      errorWrap,
      dom(
        "section",
        { class: "vault-editor-section" },
        dom("div", { class: "vault-section-head" }, dom("h3", null, "基础信息"), currentStatusPill),
        dom(
          "div",
          { class: "vault-form-grid" },
          dom("label", { class: "vault-field vault-field-wide" }, dom("span", null, "角色名称"), nameInput),
          dom("label", { class: "vault-field" }, dom("span", null, "规则系统"), rulesetSelect),
          dom("label", { class: "vault-field" }, dom("span", null, "规则标注（选填）"), ruleInput),
        ),
      ),
      dom(
        "section",
        { class: "vault-editor-section" },
        dom("div", { class: "vault-section-head" }, dom("h3", null, "快捷模板与导入"), templateBtn),
        templateConfirmBar,
        parseNotice,
        suggestedAppBar,
        stDetails,
        textDetails,
      ),
      dom(
        "section",
        { class: "vault-editor-section" },
        dom(
          "div",
          { class: "vault-section-head" },
          dom("h3", null, "公开外貌", dom("span", { class: "vault-badge vault-badge-public" }, "同桌可见")),
          appearanceCount,
        ),
        appearanceInput,
      ),
      dom(
        "section",
        { class: "vault-editor-section" },
        dom("div", { class: "vault-section-head" }, dom("h3", null, "核心数值与技能"), coreCountBadge),
        dom("div", { class: "vault-add-stat-row" }, addStatKeyInput, addStatValInput, addStatBtn),
        coreGrid,
        resourceDetails,
      ),
      dom(
        "section",
        { class: "vault-editor-section" },
        dom(
          "div",
          { class: "vault-section-head" },
          dom("h3", null, "档案分段", dom("span", { class: "vault-badge vault-badge-private" }, "默认私密")),
          dom("div", { class: "vault-inline-row" }, archiveCountBadge, addArchiveBtn),
        ),
        suggestedChipsHost,
        archiveListHost,
      ),
      dom("section", { class: "vault-editor-section" }, rawTextDetails, actionDetails),
    );

    dialog.append(
      dom(
        "div",
        { class: "vault-dialog-header" },
        dom("div", { class: "vault-dialog-title-wrap" }, headingEl, dirtyTag),
        closeBtn,
      ),
      // A flex-sized fieldset can clip its contents without scrolling in Chromium.
      dom("div", { class: "vault-dialog-body" }, fields),
      dom(
        "div",
        { class: "vault-dialog-footer" },
        footerStatus,
        dom("div", { class: "vault-dialog-footer-actions" }, cancelBtn, saveDraftBtn, saveReadyBtn),
      ),
    );

    syncAllEditorControls();
    const host = resolveDialogHost(dialogHost, container);
    host.appendChild(dialog);
    activeDialogs.add(dialog);
    dialog.addEventListener(
      "close",
      () => {
        activeDialogs.delete(dialog);
        dialog.remove();
      },
      { once: true },
    );
    trackVaultDialogNavigation(dialog, canLeave, () => Boolean(dirty || hasUnappliedInput() || operation));
    dialog.showModal();
    setTimeout(() => nameInput.focus(), 20);
  }

  void loadCards();
  if (initialAction?.create) {
    queueMicrotask(() => {
      if (!signal.aborted) {
        openEditorDialog(null, { initialRuleset: initialAction.ruleset || "coc" });
      }
    });
  }

  function destroy() {
    clearTimeout(searchTimer);
    abortController.abort();
    for (const dlg of activeDialogs) {
      if (dlg.open) dlg.close();
      dlg.remove();
    }
    activeDialogs.clear();
    root.remove();
  }
  destroy.refresh = () => loadCards();
  destroy.openCreate = (ruleset = "coc") => openEditorDialog(null, { initialRuleset: ruleset });
  return destroy;
}

/* ==========================================================================
   In-Room "Import From Personal Vault" Two-Step Dialog
   ========================================================================== */

export function openImportFromVaultDialog({
  roomId = "",
  view = null,
  act,
  actionId = () => createVaultId("vault-import"),
  notify = null,
  onAuthInvalid = null,
  onImported = null,
  targetSeatId = null,
  dialogHost = null,
  client = defaultVaultClient,
} = {}) {
  const effectiveRoomId = roomId || view?.id || "";
  if (!effectiveRoomId || typeof act !== "function") {
    emitNotify(notify, "当前房间暂不支持从个人卡库带入", "error");
    return null;
  }

  const abortController = new AbortController();
  const { signal } = abortController;

  const initialRoomRuleset = normalizeCardRuleset(view);
  const initialRoomName = String(view?.name || "当前战役");
  const initialMe =
    typeof view?.me === "object"
      ? view.me
      : (view?.seats || []).find((s) => s.id === view?.me) || {};

  let step = "pick"; // "pick" | "preview"
  let listCardsData = [];
  let listLoading = false;
  let listError = "";
  let listSeq = 0;
  let listFilterRuleset = "all";
  let listSearch = "";
  let listSearchTimer = null;

  let pickedCardId = "";
  let selectedSeatId = targetSeatId || initialMe?.id || "";
  let draftOverrideName = "";
  let appliedOverrideName = "";
  let previewData = null;
  let previewLoading = false;
  let previewError = "";
  let previewSeq = 0;
  let ackRuleset = false;
  let ackReplace = false;
  let submitting = false;
  let submitAttempt = null; // { key, clientId }

  const hasPendingNameEdit = () => draftOverrideName.trim() !== appliedOverrideName;
  const isInitialCardsAdmin =
    initialMe?.role === "kp" ||
    (initialMe?.role === "assistant" &&
      Array.isArray(initialMe?.permissions) &&
      (initialMe.permissions.includes("*") || initialMe.permissions.includes("cards")));
  const initialNeedsApproval = !isInitialCardsAdmin && Boolean(view?.settings?.cardApproval);

  const dialog = dom("dialog", {
    class: "vault-dialog vault-import-dialog",
    "aria-labelledby": "vault-import-heading",
    "data-testid": "vault-import-dialog",
  });

  const headingEl = dom("h2", { id: "vault-import-heading", class: "vault-dialog-title" }, "从个人卡库带入角色");
  const stepPill = dom("span", { class: "vault-step-pill" }, "第 1 / 2 步：选择角色卡");
  const requestClose = () => {
    if (!submitting) dialog.close();
  };
  const closeBtn = dom(
    "button",
    {
      type: "button",
      class: "vault-icon-close",
      "aria-label": "关闭带入弹窗",
      onClick: requestClose,
    },
    "✕",
  );
  dialog.addEventListener("cancel", (e) => {
    if (submitting) e.preventDefault();
  });

  const bodyHost = dom("div", { class: "vault-dialog-body" });
  const footerLeft = dom("div", { class: "vault-dialog-footer-left" });
  const footerRight = dom("div", { class: "vault-dialog-footer-actions" });

  dialog.append(
    dom("div", { class: "vault-dialog-header" }, dom("div", { class: "vault-dialog-title-wrap" }, headingEl, stepPill), closeBtn),
    bodyHost,
    dom("div", { class: "vault-dialog-footer" }, footerLeft, footerRight),
  );

  // ---- Step 1: Pick Card ----
  const pickSearchInput = dom("input", {
    type: "search",
    class: "vault-input vault-search-input",
    placeholder: "搜索我的角色卡…",
    maxlength: String(VAULT_LIMITS.MAX_QUERY_LEN),
    "aria-label": "搜索个人角色卡",
    "data-testid": "vault-import-search",
  });
  const isPickComposing = attachImeGuard(pickSearchInput);
  const schedulePickSearch = () => {
    clearTimeout(listSearchTimer);
    listSearchTimer = setTimeout(() => {
      listSearch = pickSearchInput.value.trim();
      void loadCardList();
    }, 220);
  };
  pickSearchInput.addEventListener("input", (e) => {
    if (isPickComposing(e)) return;
    schedulePickSearch();
  });
  pickSearchInput.addEventListener("compositionend", schedulePickSearch);

  const pickRulesetSelect = dom(
    "select",
    {
      class: "vault-select vault-select-sm",
      "aria-label": "按规则筛选个人卡",
      onChange: () => {
        listFilterRuleset = pickRulesetSelect.value;
        void loadCardList();
      },
    },
    dom("option", { value: "all" }, "全部规则"),
    dom("option", { value: "coc" }, "CoC"),
    dom("option", { value: "dnd" }, "D&D"),
    dom("option", { value: "custom" }, "自定义"),
  );

  const pickRefreshBtn = dom(
    "button",
    {
      type: "button",
      class: "vault-btn vault-btn-ghost vault-btn-sm",
      onClick: () => void loadCardList(),
    },
    "↻ 刷新",
  );
  const pickListHost = dom("div", { class: "vault-import-list", "data-testid": "vault-import-list" });

  async function loadCardList() {
    const seq = ++listSeq;
    listLoading = true;
    listError = "";
    pickRefreshBtn.disabled = true;
    if (step === "pick") renderPickList();
    try {
      const res = await client.listCards({
        ruleset: listFilterRuleset,
        status: "all",
        q: listSearch,
        signal,
      });
      if (signal.aborted || seq !== listSeq) return;
      listCardsData = sortCardsForRoom(Array.isArray(res.cards) ? res.cards : [], initialRoomRuleset);
      listError = "";
    } catch (err) {
      if (signal.aborted || seq !== listSeq) return;
      if (err?.status === 401) {
        dialog.close();
        onAuthInvalid?.(err);
        return;
      }
      listError = err?.message || "无法加载个人卡库";
    } finally {
      if (!signal.aborted && seq === listSeq) {
        listLoading = false;
        pickRefreshBtn.disabled = false;
        if (step === "pick") renderPickList();
      }
    }
  }

  function renderPickList() {
    pickListHost.replaceChildren();
    if (listLoading && !listCardsData.length) {
      pickListHost.append(dom("div", { class: "vault-empty", role: "status" }, "正在读取个人卡库…"));
      return;
    }
    if (listError) {
      pickListHost.append(dom("div", { class: "vault-banner vault-banner-error", role: "alert" }, listError));
      return;
    }
    if (!listCardsData.length) {
      const hasFilters = listFilterRuleset !== "all" || Boolean(listSearch);
      pickListHost.append(
        dom(
          "div",
          { class: "vault-empty" },
          dom(
            "p",
            null,
            hasFilters
              ? "没有符合条件的个人角色卡。"
              : "你的个人卡库目前为空。可前往大厅「我的角色卡」提前车卡并保存，再来此带入。",
          ),
        ),
      );
      return;
    }
    for (const card of listCardsData) {
      const cardRs = normalizeCardRuleset(card);
      const mismatch =
        initialRoomRuleset !== "custom" &&
        cardRs !== initialRoomRuleset;
      const stats = summarizeCardStats(card, 4);
      const displayName = String(card.name || "").trim();
      const pickBtn = dom(
        "button",
        {
          type: "button",
          class: "vault-btn vault-btn-primary vault-btn-sm",
          "data-testid": `vault-import-pick-${card.id}`,
          onClick: () => enterPreviewStep(card.id),
        },
        "预览带入 →",
      );
      pickListHost.append(
        dom(
          "div",
          {
            class: "vault-pick-row",
            dataset: { cardId: card.id, ruleset: cardRs },
          },
          dom(
            "div",
            { class: "vault-pick-main" },
            dom(
              "div",
              { class: "vault-pick-title-row" },
              dom("strong", { class: displayName ? "" : "is-untitled" }, displayName || "未命名草稿"),
              rulesetBadge(card),
              statusBadge(card.status),
              mismatch ? dom("span", { class: "vault-badge vault-badge-warn" }, "规则不同") : null,
            ),
            card.appearance ? dom("p", { class: "vault-pick-appearance" }, card.appearance) : null,
            dom(
              "div",
              { class: "vault-pick-meta" },
              stats.length
                ? stats.map((s) => `${s.key} ${s.value}`).join(" · ")
                : "暂无核心数值",
              ` · ${Number(card.archiveCount ?? 0)} 个栏目 · 更新于 ${formatVaultTime(card.updatedAt)}`,
            ),
          ),
          dom("div", { class: "vault-pick-action" }, pickBtn),
        ),
      );
    }
  }

  function renderStepPick() {
    if (submitting) return;
    step = "pick";
    stepPill.textContent = "第 1 / 2 步：选择角色卡";
    const contextBar = dom(
      "div",
      { class: "vault-context-bar" },
      dom("span", null, "目标战役：", dom("strong", null, initialRoomName)),
      rulesetBadge(initialRoomRuleset, view?.settings?.rule),
      initialMe?.name ? dom("span", null, `当前席位：${initialMe.name}`) : null,
      initialNeedsApproval ? dom("span", { class: "vault-badge vault-badge-info" }, "需主持审核") : null,
    );
    const filterRow = dom(
      "div",
      { class: "vault-import-toolbar" },
      pickSearchInput,
      pickRulesetSelect,
      pickRefreshBtn,
    );
    bodyHost.replaceChildren(
      dom("div", { class: "vault-step-wrap", "data-testid": "vault-import-step-pick" }, contextBar, filterRow, pickListHost),
    );
    footerLeft.replaceChildren(
      dom("span", { class: "vault-hint" }, "选择角色卡后将先展示目标席位与差异预览，确认后才会写入。"),
    );
    footerRight.replaceChildren(
      dom(
        "button",
        {
          type: "button",
          class: "vault-btn vault-btn-ghost",
          onClick: () => dialog.close(),
        },
        "取消",
      ),
    );
    renderPickList();
  }

  // ---- Step 2: Preview & Confirm ----
  function enterPreviewStep(characterId) {
    pickedCardId = characterId;
    draftOverrideName = "";
    appliedOverrideName = "";
    ackRuleset = false;
    ackReplace = false;
    previewData = null;
    previewError = "";
    submitAttempt = null;
    step = "preview";
    stepPill.textContent = "第 2 / 2 步：核对预览并确认带入";
    renderStepPreview();
    void loadPreview();
  }

  async function loadPreview({ keepError = false } = {}) {
    if (submitting) return;
    const seq = ++previewSeq;
    previewLoading = true;
    if (!keepError) previewError = "";
    renderStepPreview();
    try {
      const reqBody = { characterId: pickedCardId };
      if (selectedSeatId) reqBody.seat = selectedSeatId;
      if (appliedOverrideName) reqBody.name = appliedOverrideName;
      const res = await client.previewRoomImport(effectiveRoomId, reqBody, { signal });
      if (signal.aborted || seq !== previewSeq) return;
      previewData = res;
      if (res?.seat?.id) selectedSeatId = res.seat.id;
      ackRuleset = false;
      ackReplace = false;
      submitAttempt = null;
    } catch (err) {
      if (signal.aborted || seq !== previewSeq) return;
      if (err?.status === 401) {
        dialog.close();
        onAuthInvalid?.(err);
        return;
      }
      previewData = null;
      previewError = err?.message || "无法获取带入预览，请重试";
    } finally {
      if (!signal.aborted && seq === previewSeq) {
        previewLoading = false;
        if (step === "preview") renderStepPreview();
      }
    }
  }

  function buildImportPayload() {
    if (!previewData) return null;
    const payload = {
      characterId: previewData.source?.id || pickedCardId,
      seat: previewData.seat?.id || selectedSeatId,
      replace: Boolean(previewData.existingCard && ackReplace),
      expectedSourceVersion: previewData.source?.version,
      expectedRoomRuleset: previewData.room?.ruleset,
      expectedRequiresApproval: previewData.requiresApproval,
      allowRulesetMismatch: Boolean(previewData.rulesetCheck?.requiresAck ? ackRuleset : false),
    };
    if (appliedOverrideName) {
      payload.name = appliedOverrideName;
    }
    if (payload.replace && previewData.existingCard?.digest) {
      payload.expectedExistingDigest = previewData.existingCard.digest;
    }
    return payload;
  }

  function isSubmitReady() {
    if (!previewData || previewLoading || submitting) return false;
    if (hasPendingNameEdit()) return false;
    if (!previewData.canImport) return false;
    if (previewData.rulesetCheck?.requiresAck && !ackRuleset) return false;
    if (previewData.requiresReplaceConfirm && !ackReplace) return false;
    return true;
  }

  function renderDiffSummary(existingCard) {
    const diff = normalizeExistingCardDiff(existingCard.diff);
    const rows = [];

    if (diff.nameChanged) {
      rows.push(
        dom(
          "div",
          { class: "vault-diff-line" },
          dom("strong", null, "角色名："),
          `${diff.nameChanged.from} → ${diff.nameChanged.to}`,
        ),
      );
    }
    if (diff.appearanceChanged) {
      rows.push(dom("div", { class: "vault-diff-line" }, dom("strong", null, "公开外貌："), "将更新为个人卡的外貌描写"));
    }
    if (diff.coreAdded.length) {
      rows.push(
        dom(
          "div",
          { class: "vault-diff-line vault-diff-add" },
          dom("strong", null, `新增数值 (${diff.coreAdded.length})：`),
          diff.coreAdded
            .slice(0, 12)
            .map((x) => (x.value !== undefined ? `+${x.key}=${x.value}` : `+${x.key}`))
            .join("、") + (diff.coreAdded.length > 12 ? "…" : ""),
        ),
      );
    }
    if (diff.coreChanged.length) {
      rows.push(
        dom(
          "div",
          { class: "vault-diff-line vault-diff-mod" },
          dom("strong", null, `变更数值 (${diff.coreChanged.length})：`),
          diff.coreChanged
            .slice(0, 12)
            .map((x) => `${x.key}: ${x.before ?? "?"} → ${x.after ?? "?"}`)
            .join("、") + (diff.coreChanged.length > 12 ? "…" : ""),
        ),
      );
    }
    if (diff.coreRemoved.length) {
      rows.push(
        dom(
          "div",
          { class: "vault-diff-line vault-diff-del" },
          dom("strong", null, `将移除旧数值 (${diff.coreRemoved.length})：`),
          diff.coreRemoved
            .slice(0, 12)
            .map((x) => (x.value !== undefined ? `−${x.key}(${x.value})` : `−${x.key}`))
            .join("、") + (diff.coreRemoved.length > 12 ? "…" : ""),
        ),
      );
    }
    if (diff.archiveAdded.length) {
      rows.push(
        dom("div", { class: "vault-diff-line vault-diff-add" }, dom("strong", null, "新增栏目："), diff.archiveAdded.join("、")),
      );
    }
    if (diff.archiveChanged.length) {
      rows.push(
        dom("div", { class: "vault-diff-line vault-diff-mod" }, dom("strong", null, "覆盖栏目："), diff.archiveChanged.join("、")),
      );
    }
    if (diff.archiveRemoved.length) {
      rows.push(
        dom("div", { class: "vault-diff-line vault-diff-del" }, dom("strong", null, "将移除旧栏目："), diff.archiveRemoved.join("、")),
      );
    }

    if (!rows.length) {
      rows.push(dom("div", { class: "vault-diff-line" }, "待带入的数值与档案与现有角色卡相同。"));
    }
    return dom("div", { class: "vault-diff-box", "data-testid": "vault-import-diff" }, rows);
  }

  function renderStepPreview() {
    const backBtn = dom(
      "button",
      {
        type: "button",
        class: "vault-btn vault-btn-ghost vault-btn-sm",
        disabled: submitting,
        "data-testid": "vault-import-back",
        onClick: () => renderStepPick(),
      },
      "← 重新选卡",
    );
    const reloadPreviewBtn = dom(
      "button",
      {
        type: "button",
        class: "vault-btn vault-btn-ghost vault-btn-sm",
        disabled: previewLoading || submitting,
        onClick: () => void loadPreview(),
      },
      "↻ 刷新预检",
    );

    const wrap = dom("div", {
      class: "vault-step-wrap",
      "data-testid": "vault-import-preview",
    });
    wrap.append(dom("div", { class: "vault-preview-nav" }, backBtn, reloadPreviewBtn));

    if (previewError) {
      wrap.append(
        dom("div", { class: "vault-banner vault-banner-error", role: "alert", "data-testid": "vault-import-error" }, previewError),
      );
    }

    if (previewLoading && !previewData) {
      wrap.append(dom("div", { class: "vault-empty", role: "status" }, "正在核对目标战役、席位与差异…"));
      bodyHost.replaceChildren(wrap);
      footerLeft.replaceChildren();
      footerRight.replaceChildren(
        dom("button", { type: "button", class: "vault-btn vault-btn-ghost", onClick: () => dialog.close() }, "取消"),
      );
      return;
    }

    if (!previewData) {
      bodyHost.replaceChildren(wrap);
      footerLeft.replaceChildren();
      footerRight.replaceChildren(
        dom("button", { type: "button", class: "vault-btn vault-btn-ghost", onClick: () => dialog.close() }, "取消"),
      );
      return;
    }

    const p = previewData;
    const blockers = normalizeAlertList(p.blockers);
    const warnings = normalizeAlertList(p.warnings);
    const hasMissingNameBlocker = blockers.some((b) => b.code === "missing_name");
    const eligibleSeats = Array.isArray(p.eligibleSeats) ? p.eligibleSeats : [];
    const roomRs = normalizeCardRuleset(p.room || view);

    // Target summary card
    let seatControl;
    if (eligibleSeats.length > 1) {
      seatControl = dom(
        "select",
        {
          class: "vault-select vault-select-sm",
          disabled: submitting || previewLoading,
          "aria-label": "选择目标席位",
          "data-testid": "vault-import-seat-select",
          onChange: () => {
            selectedSeatId = seatControl.value;
            void loadPreview();
          },
        },
        eligibleSeats.map((s) =>
          dom(
            "option",
            { value: s.id, selected: s.id === (p.seat?.id || selectedSeatId) },
            `${s.name}（${seatRoleLabel(s.role)}${s.kind === "ai" ? " · AI" : ""}）${s.hasCard ? ` — 已有卡：${s.cardName || "未命名"}` : " — 空席位"}`,
          ),
        ),
      );
    } else {
      seatControl = dom(
        "span",
        { class: "vault-target-val" },
        `${p.seat?.name || initialMe?.name || "当前席位"}（${seatRoleLabel(p.seat?.role || initialMe?.role)}）`,
      );
    }

    let syncSubmitControls = () => {};

    // Optional in-campaign name override (essential for untitled drafts!)
    const namePendingHint = dom(
      "span",
      {
        class: "vault-hint",
        hidden: !hasPendingNameEdit(),
        "data-testid": "vault-import-name-pending",
      },
      "角色名已修改，请点击「应用名称」重新核对预检后再提交。",
    );
    const nameOverrideInput = dom("input", {
      type: "text",
      class: `vault-input vault-input-sm${hasMissingNameBlocker ? " is-invalid" : ""}`,
      value: draftOverrideName,
      maxlength: String(VAULT_LIMITS.MAX_NAME_LEN),
      disabled: submitting,
      placeholder: hasMissingNameBlocker
        ? "此草稿暂无角色名，请填写本团角色名"
        : `默认沿用「${p.incoming?.name || p.source?.name || ""}」，可在此改名`,
      "aria-label": "本团角色名称",
      "data-testid": "vault-import-name-input",
      onInput: () => {
        draftOverrideName = nameOverrideInput.value;
        syncSubmitControls();
      },
    });
    const isNameOverrideComposing = attachImeGuard(nameOverrideInput);
    const applyOverrideName = () => {
      draftOverrideName = nameOverrideInput.value;
      appliedOverrideName = draftOverrideName.trim();
      void loadPreview();
    };
    nameOverrideInput.addEventListener("keydown", (e) => {
      if (e.key === "Enter" && !isNameOverrideComposing(e)) {
        e.preventDefault();
        applyOverrideName();
      }
    });
    const applyNameBtn = dom(
      "button",
      {
        type: "button",
        class: "vault-btn vault-btn-soft vault-btn-sm",
        disabled: submitting || previewLoading,
        "data-testid": "vault-import-apply-name",
        onClick: applyOverrideName,
      },
      "应用名称",
    );

    const targetCard = dom(
      "section",
      { class: "vault-preview-card" },
      dom(
        "div",
        { class: "vault-kv-grid" },
        dom(
          "div",
          { class: "vault-kv-item" },
          dom("span", { class: "vault-kv-label" }, "目标战役"),
          dom("div", { class: "vault-kv-value" }, dom("strong", null, p.room?.name || initialRoomName), rulesetBadge(p.room || view)),
        ),
        dom(
          "div",
          { class: "vault-kv-item" },
          dom("span", { class: "vault-kv-label" }, "目标席位"),
          dom("div", { class: "vault-kv-value" }, seatControl),
        ),
        dom(
          "div",
          { class: "vault-kv-item" },
          dom("span", { class: "vault-kv-label" }, "来源个人卡"),
          dom(
            "div",
            { class: "vault-kv-value" },
            dom("strong", null, p.source?.name || "未命名草稿"),
            rulesetBadge(p.source),
            statusBadge(p.source?.status),
          ),
        ),
        dom(
          "div",
          { class: "vault-kv-item" },
          dom("span", { class: "vault-kv-label" }, hasMissingNameBlocker ? "本团角色名（必填）" : "本团角色名（可选）"),
          dom("div", { class: "vault-inline-row" }, nameOverrideInput, applyNameBtn),
          namePendingHint,
        ),
      ),
      dom(
        "p",
        { class: "vault-isolation-note" },
        "独立副本说明：带入后将在本战役生成独立角色卡。此后在团内扣减 HP/SAN、增减背包或状态变化仅影响本团，绝不回写个人卡库或其他战役；个人草稿原文不会带入房间。",
      ),
    );
    wrap.append(targetCard);

    // Blockers
    if (blockers.length) {
      wrap.append(
        dom(
          "div",
          { class: "vault-banner vault-banner-error", role: "alert", "data-testid": "vault-import-blockers" },
          dom("strong", null, "当前无法带入，请先处理："),
          dom("ul", { class: "vault-alert-list" }, blockers.map((b) => dom("li", null, b.message))),
        ),
      );
    }

    // Pending import exists warning
    if (Number(p.pendingImportCount || 0) > 0 || warnings.some((w) => w.code === "pending_import_exists")) {
      wrap.append(
        dom(
          "div",
          { class: "vault-banner vault-banner-warn", "data-testid": "vault-import-pending-notice" },
          `该席位当前已有 ${Math.max(1, Number(p.pendingImportCount || 1))} 条待审核的带入申请。请等待主持人处理或先撤回旧申请，避免重复提交。`,
        ),
      );
    }

    // Draft warning
    if (p.source?.status === "draft") {
      wrap.append(
        dom(
          "div",
          { class: "vault-banner vault-banner-info" },
          "该角色卡当前为「草稿」状态，你仍可带入本战役并在房内继续补充数值与档案。",
        ),
      );
    }

    // Ruleset mismatch warning + ack
    if (p.rulesetCheck?.mismatch || p.rulesetCheck?.requiresAck) {
      const hints = Array.isArray(p.rulesetCheck.hints) ? p.rulesetCheck.hints : [];
      const ackRulesetCheck = p.rulesetCheck.requiresAck
        ? dom("input", {
            type: "checkbox",
            checked: ackRuleset,
            disabled: submitting,
            "data-testid": "vault-import-ack-ruleset",
            onChange: () => {
              ackRuleset = ackRulesetCheck.checked;
              syncSubmitButton();
            },
          })
        : null;
      wrap.append(
        dom(
          "section",
          { class: "vault-risk-card vault-risk-warn", "data-testid": "vault-import-ruleset-warning" },
          dom(
            "h3",
            null,
            `规则系统不匹配：个人卡为 ${getCardTemplate(p.rulesetCheck.cardRuleset).shortLabel}，目标战役为 ${getCardTemplate(p.rulesetCheck.roomRuleset).shortLabel}`,
          ),
          hints.length
            ? dom("ul", { class: "vault-alert-list" }, hints.map((h) => dom("li", null, String(h))))
            : dom("p", null, "该角色的属性体系与当前战役规则存在差异，带入后可能需要手动调整检定属性。"),
          ackRulesetCheck
            ? dom(
                "label",
                { class: "vault-ack-row" },
                ackRulesetCheck,
                "我已了解以上规则差异，仍确认将该角色带入本战役",
              )
            : null,
        ),
      );
    } else if (Array.isArray(p.rulesetCheck?.hints) && p.rulesetCheck.hints.length) {
      wrap.append(
        dom(
          "div",
          { class: "vault-banner vault-banner-info" },
          p.rulesetCheck.hints.join("；"),
        ),
      );
    }

    // Existing card diff + explicit replace confirm (NO silent overwrite!)
    if (p.existingCard) {
      const ec = p.existingCard;
      const sharedCount = Array.isArray(ec.sharedSections) ? ec.sharedSections.length : Number(ec.sharedSections || 0);
      const statusCount = Number(ec.statusesCount || 0);
      const ackReplaceCheck = p.requiresReplaceConfirm
        ? dom("input", {
            type: "checkbox",
            checked: ackReplace,
            disabled: submitting,
            "data-testid": "vault-import-ack-replace",
            onChange: () => {
              ackReplace = ackReplaceCheck.checked;
              syncSubmitButton();
            },
          })
        : null;

      wrap.append(
        dom(
          "section",
          { class: "vault-risk-card vault-risk-danger", "data-testid": "vault-import-existing-warning" },
          dom("h3", null, `席位已有角色卡「${ec.name || "未命名"}」，确认将覆盖替换`),
          dom(
            "p",
            null,
            `当前席位卡含 ${Number(ec.coreCount || 0)} 项数值、${Number(ec.archiveCount || 0)} 个档案栏目` +
              (statusCount || sharedCount
                ? `；覆盖生效后将清空旧卡的 ${statusCount} 项状态与 ${sharedCount} 项栏目分享授权，防止旧团隐私错配。`
                : "；覆盖操作默认禁用，须明确勾选下方确认后方可提交。") +
              "覆盖生效后，原卡的待审修改会失效，仍可查看记录。",
          ),
          renderDiffSummary(ec),
          ackReplaceCheck
            ? dom(
                "label",
                { class: "vault-ack-row" },
                ackReplaceCheck,
                `我已核对以上差异，确认用「${p.incoming?.name || p.source?.name || "此角色"}」覆盖当前席位角色卡「${ec.name || ""}」`,
              )
            : null,
        ),
      );
    }

    // Card Approval notice
    if (p.requiresApproval) {
      wrap.append(
        dom(
          "div",
          { class: "vault-banner vault-banner-info", "data-testid": "vault-import-approval-notice" },
          "本战役已开启「角色卡修改需主持审核」。提交后申请将进入待审核队列，审核通过前不会改动当前席位角色卡；若主持驳回或取消，原卡不受影响。",
        ),
      );
    }

    // Other uncategorized warnings
    const extraWarnings = warnings.filter(
      (w) => !["card_is_draft", "ruleset_mismatch", "seat_has_card", "pending_import_exists", "requires_approval"].includes(w.code),
    );
    if (extraWarnings.length) {
      wrap.append(
        dom(
          "div",
          { class: "vault-banner vault-banner-warn" },
          extraWarnings.map((w) => w.message).join("；"),
        ),
      );
    }

    // Incoming content preview
    const incoming = p.incoming || {};
    const incomingCore = Object.entries(incoming.core || {});
    const incomingArchive = Object.entries(incoming.archive || {});

    const incomingSection = dom(
      "section",
      { class: "vault-preview-card", "data-testid": "vault-import-incoming" },
      dom("h3", null, `将带入的内容预览 · ${incoming.name || "（未命名）"}`),
      dom(
        "div",
        { class: "vault-preview-block" },
        dom(
          "div",
          { class: "vault-preview-block-head" },
          dom("strong", null, "公开外貌"),
          dom("span", { class: "vault-badge vault-badge-public" }, "同桌可见"),
        ),
        dom("p", { class: incoming.appearance ? "vault-preview-text" : "vault-card-muted" }, incoming.appearance || "（未填写公开外貌）"),
      ),
      dom(
        "div",
        { class: "vault-preview-block" },
        dom("div", { class: "vault-preview-block-head" }, dom("strong", null, `核心数值 (${incomingCore.length})`)),
        incomingCore.length
          ? dom(
              "div",
              { class: "vault-stat-chips" },
              incomingCore.map(([k, v]) => {
                const derived = getStatDerivedTag(roomRs, k, v);
                return dom(
                  "span",
                  { class: "vault-stat-chip" },
                  dom("span", { class: "vault-stat-chip-k" }, k),
                  dom("strong", { class: "vault-stat-chip-v" }, String(v)),
                  derived ? dom("span", { class: "vault-stat-chip-sub" }, derived) : null,
                );
              }),
            )
          : dom("p", { class: "vault-card-muted" }, "（无核心数值）"),
      ),
      dom(
        "div",
        { class: "vault-preview-block" },
        dom(
          "div",
          { class: "vault-preview-block-head" },
          dom("strong", null, `档案栏目 (${incomingArchive.length})`),
          dom("span", { class: "vault-badge vault-badge-private" }, "仅本人与主持可见"),
        ),
        incomingArchive.length
          ? dom(
              "div",
              { class: "vault-preview-archives" },
              incomingArchive.map(([k, v]) =>
                dom(
                  "details",
                  { class: "vault-collapsible" },
                  dom("summary", null, k),
                  dom("div", { class: "vault-collapsible-body vault-preview-text" }, v || "（空）"),
                ),
              ),
            )
          : dom("p", { class: "vault-card-muted" }, "（无档案栏目）"),
      ),
    );
    wrap.append(incomingSection);
    bodyHost.replaceChildren(wrap);

    // Footer buttons
    const cancelBtn = dom(
      "button",
      {
        type: "button",
        class: "vault-btn vault-btn-ghost",
        disabled: submitting,
        onClick: requestClose,
      },
      "取消",
    );
    const submitLabel = p.requiresApproval
      ? p.existingCard
        ? "提交覆盖带入申请（待审核）"
        : "提交带入申请（待审核）"
      : p.existingCard
        ? "确认覆盖并带入"
        : "确认带入战役";

    const submitBtn = dom(
      "button",
      {
        type: "button",
        class: `vault-btn ${p.existingCard ? "vault-btn-danger" : "vault-btn-primary"}`,
        "data-testid": "vault-import-submit-btn",
        onClick: () => void runImportSubmit(),
      },
      submitting ? "正在提交…" : submitLabel,
    );

    const footerHintEl = dom("span", { class: "vault-hint", "data-testid": "vault-import-footer-hint" });
    syncSubmitControls = () => {
      const pendingName = hasPendingNameEdit();
      submitBtn.disabled = !isSubmitReady();
      namePendingHint.hidden = !pendingName;
      footerHintEl.textContent = pendingName
        ? "已修改本团角色名，请先点击「应用名称」重新核对预检后再提交。"
        : !p.canImport
          ? "请先解决上方阻塞项后再提交。"
          : (p.rulesetCheck?.requiresAck && !ackRuleset) || (p.requiresReplaceConfirm && !ackReplace)
            ? "请先勾选上方风险确认项后再提交。"
            : p.requiresApproval
              ? "提交后需等待主持人审核通过才生效。"
              : "确认后将立即创建本战役独立角色副本。";
    };
    const syncSubmitButton = () => syncSubmitControls();
    syncSubmitControls();

    footerLeft.replaceChildren(footerHintEl);
    footerRight.replaceChildren(cancelBtn, submitBtn);
  }

  async function runImportSubmit() {
    if (!isSubmitReady()) return;
    const payload = buildImportPayload();
    if (!payload) return;

    const attemptKey = JSON.stringify(payload);
    if (!submitAttempt || submitAttempt.key !== attemptKey) {
      submitAttempt = { key: attemptKey, clientId: actionId() };
    }

    submitting = true;
    previewError = "";
    closeBtn.disabled = true;
    renderStepPreview();

    try {
      const res = await act("game.card_import", payload, submitAttempt.clientId);
      if (signal.aborted) return;
      submitting = false;
      dialog.close();
      const pending = res?.status === "pending" || res?.pending === true;
      const charName = res?.name || previewData?.incoming?.name || previewData?.source?.name || "角色";
      if (pending) {
        emitNotify(notify, `已提交「${charName}」带入申请，等待主持人审核后生效。`, "info");
      } else {
        emitNotify(notify, `已将「${charName}」带入本战役（独立副本）。`, "success");
      }
      onImported?.(res);
    } catch (err) {
      if (signal.aborted) return;
      submitting = false;
      closeBtn.disabled = false;
      if (err?.status === 401) {
        dialog.close();
        onAuthInvalid?.(err);
        return;
      }
      const conflictCode = getConflictCode(err);
      if (isConflictError(err)) {
        const conflictHint =
          conflictCode === "source_version_changed"
            ? "个人卡库中的原卡刚刚被修改，已自动刷新最新预览，请重新核对。"
            : conflictCode === "import_context_changed"
              ? "战役规则或审核设置已变化，已自动刷新预览，请重新核对。"
              : conflictCode === "existing_card_changed"
              ? "目标席位的角色卡刚刚发生变化，已自动刷新差异预览，请重新确认。"
              : conflictCode === "seat_has_card"
                ? "目标席位已有角色卡，已刷新差异预览，请核对并确认是否覆盖。"
                : conflictCode === "ruleset_mismatch"
                  ? "规则系统存在差异，请先确认规则差异提示。"
                  : conflictCode === "pending_import_exists"
                    ? "该席位已有待审核的带入申请，请勿重复提交。"
                    : (err?.message || "房间或角色卡状态已变化，已刷新预览，请重新确认。");
        previewError = conflictHint;
        submitAttempt = null;
        await loadPreview({ keepError: true });
      } else {
        previewError = err?.message || "带入失败，请重试";
        renderStepPreview();
      }
    }
  }

  const host = resolveDialogHost(dialogHost, null);
  host.appendChild(dialog);
  dialog.addEventListener(
    "close",
    () => {
      clearTimeout(listSearchTimer);
      abortController.abort();
      dialog.remove();
    },
    { once: true },
  );

  renderStepPick();
  trackVaultDialogNavigation(dialog, () => !submitting, () => submitting);
  dialog.showModal();
  void loadCardList();

  return {
    dialog,
    close() {
      if (dialog.open) dialog.close();
    },
  };
}
