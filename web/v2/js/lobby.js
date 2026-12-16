/**
 * Loreport V2 — Lobby View (Campaign Rooms + Ruleset Creation + Join + My AI Agents)
 */

import { api, requestJson } from "./api.js";
import { mountLobbyAgents } from "/agents.js";
import { mountPersonalCards } from "/character-vault-ui.js";
import { createMediaClient } from "/media-shared.js";
import { createAvatarNode, openAvatarDialog, updateAvatarNode } from "/media-ui.js";
import {
  RULESET_LIST,
  ROLE_LABELS,
  applyTheme,
  buildCreateRoomPayload,
  createUiSwitcher,
  getRulesetMeta,
  getStoredTheme,
  normalizeRuleset,
} from "./contract.js";
import {
  clear,
  el,
  formatRelativeTime,
  openModal,
  toast,
  uid,
} from "./dom.js";

export function mountLobbyView(root, { user, rooms, settings, initialTab = "campaigns", onEnterRoom, onRefreshMe, onAuthInvalid, onLoggedOut }) {
  clear(root);

  let activeTab = initialTab === "agents" || initialTab === "cards" ? initialTab : "campaigns"; // "campaigns" | "cards" | "agents"
  let filterMode = "all";      // "all" | "active" | "archived" | "lounge"
  let currentRooms = Array.isArray(rooms) ? rooms : [];
  let currentUser = user ? { ...user } : null;
  let activeAvatarDialog = null;
  let theme = getStoredTheme();
  const media = createMediaClient({ onAuthInvalid });

  const siteName = settings?.siteName || "幕间 BYOH";

  const themeBtn = el("button", {
    type: "button",
    class: "btn-ghost btn-sm",
    "data-testid": "theme-toggle",
    onClick: () => {
      theme = applyTheme(theme === "dark" ? "light" : "dark");
      themeBtn.textContent = theme === "dark" ? "☀ 日间" : "☾ 夜幕";
    },
  }, theme === "dark" ? "☀ 日间" : "☾ 夜幕");

  const uiSwitcher = createUiSwitcher("v2");

  function syncTabHash() {
    const nextHash = activeTab === "agents" ? "#agents" : activeTab === "cards" ? "#cards" : "";
    if (window.location.hash !== nextHash) {
      history.pushState(null, "", `${window.location.pathname}${window.location.search}${nextHash}`);
    }
  }

  function switchTab(nextTab, initialAction = null) {
    activeTab = nextTab === "agents" || nextTab === "cards" ? nextTab : "campaigns";
    syncTabHash();
    renderMain(initialAction);
  }

  const navCampaignsBtn = el("button", {
    type: "button",
    class: "nav-pill active",
    "data-testid": "lobby-tab-campaigns",
    onClick: () => switchTab("campaigns"),
  }, "跑团大厅");

  const navCardsBtn = el("button", {
    type: "button",
    class: "nav-pill",
    "data-testid": "lobby-tab-cards",
    onClick: () => switchTab("cards"),
  }, "我的角色卡");

  const navAgentsBtn = el("button", {
    type: "button",
    class: "nav-pill",
    "data-testid": "lobby-tab-agents",
    onClick: () => switchTab("agents"),
  }, "我的 AI");

  const adminLink = user?.isAdmin
    ? el("a", { href: "/admin", class: "nav-pill", "data-testid": "lobby-admin-link" }, "站点后台")
    : null;

  const logoutBtn = el("button", {
    type: "button",
    class: "btn-ghost btn-sm",
    "data-testid": "lobby-logout",
    onClick: async () => {
      logoutBtn.disabled = true;
      try {
        await api.logout();
      } catch (err) {
        if (err.status !== 401) {
          toast(err.message || "退出失败，请重试", "error");
          logoutBtn.disabled = false;
          return;
        }
      }
      toast("已退出登录", "info");
      await onLoggedOut();
    },
  }, "退出");

  const userAvatarNode = createAvatarNode({
    url: currentUser?.avatar || null,
    name: currentUser?.name || "",
    fallbackText: currentUser?.name || "?",
    kind: "human",
    size: "xs",
    testId: "lobby-user-avatar",
  });

  const userChipBtn = el(
    "button",
    {
      type: "button",
      class: "user-chip user-chip-btn",
      title: "点击修改我的账号头像",
      "aria-label": `账号 ${currentUser?.name || ""}，点击修改头像`,
      "data-testid": "user-avatar-chip",
      onClick: () => {
        activeAvatarDialog = openAvatarDialog({
          title: "我的账号头像",
          subtitle: "仅本人可修改；在所有战役房间和名单中生效，不会改动历史消息。",
          currentUrl: currentUser?.avatar || null,
          fallbackText: currentUser?.name || "?",
          kind: "human",
          variant: "v2",
          triggerEl: userChipBtn,
          onAuthInvalid,
          onUpload: (file, { requestId }) => media.uploadMyAvatar(file, { requestId }),
          onReset: () => media.deleteMyAvatar(),
          onSaved: (res, { action }) => {
            const nextAvatar = res?.user ? res.user.avatar ?? null : res?.avatar ?? null;
            const nextAvatarId = res?.user ? res.user.avatarId ?? null : res?.avatarId ?? null;
            if (currentUser) {
              currentUser = { ...currentUser, ...(res?.user || {}), avatar: nextAvatar, avatarId: nextAvatarId };
            }
            if (user) {
              user.avatar = nextAvatar;
              user.avatarId = nextAvatarId;
            }
            updateAvatarNode(userAvatarNode, {
              url: nextAvatar,
              name: currentUser?.name || "",
              fallbackText: currentUser?.name || "?",
              kind: "human",
            });
            toast(action === "reset" ? "已恢复默认头像" : "个人头像已更新", "ok");
            if (typeof onRefreshMe === "function") {
              void onRefreshMe().catch(() => {});
            }
          },
        });
      },
    },
    userAvatarNode,
    el("span", { "data-testid": "lobby-username" }, currentUser?.name || "")
  );

  const topbar = el(
    "header",
    { class: "topbar" },
    el(
      "div",
      { class: "topbar-left" },
      el(
        "div",
        { class: "brand-mark" },
        el("span", { class: "brand-glyph", "aria-hidden": "true" }, "✦"),
        el("span", null, siteName),
        el("span", { class: "brand-tag" }, "V2")
      ),
      el("nav", { class: "nav-pills", "aria-label": "大厅导航" }, navCampaignsBtn, navCardsBtn, navAgentsBtn, adminLink)
    ),
    el(
      "div",
      { class: "topbar-right" },
      themeBtn,
      uiSwitcher,
      userChipBtn,
      logoutBtn
    )
  );

  const mainContainer = el("main", { class: "lobby-main" });
  let destroyAgents = null;
  let destroyVault = null;
  root.append(topbar, mainContainer);

  function openCreateRoomModal() {
    let selectedRuleset = "coc";
    let customRuleEdited = false;

    const nameInput = el("input", {
      type: "text",
      placeholder: "例如：阿卡姆暗影 / 失落矿坑 / 星海漫游",
      maxlength: "80",
      "data-testid": "create-room-name",
    });

    const ruleSubtitleInput = el("input", {
      type: "text",
      value: getRulesetMeta(selectedRuleset).defaultRuleName,
      placeholder: "可选规则细化标注（最多 48 字）",
      maxlength: "48",
      "data-testid": "create-room-rule-label",
    });

    ruleSubtitleInput.addEventListener("input", () => {
      customRuleEdited = true;
    });

    const errorBanner = el("div", { class: "banner-alert error", hidden: true });
    const optionButtons = new Map();

    function selectRuleset(id) {
      selectedRuleset = id;
      for (const [key, btn] of optionButtons.entries()) {
        btn.classList.toggle("selected", key === id);
        btn.setAttribute("aria-pressed", key === id ? "true" : "false");
      }
      if (!customRuleEdited) {
        ruleSubtitleInput.value = getRulesetMeta(id).defaultRuleName;
      }
    }

    const rulesetGrid = el(
      "div",
      { class: "ruleset-grid", role: "radiogroup", "aria-label": "选择跑团规则" },
      RULESET_LIST.map((rs) => {
        const btn = el(
          "button",
          {
            type: "button",
            class: `ruleset-option${rs.id === selectedRuleset ? " selected" : ""}`,
            dataset: { value: rs.id },
            "data-testid": `ruleset-option-${rs.id}`,
            "aria-pressed": rs.id === selectedRuleset ? "true" : "false",
            onClick: () => selectRuleset(rs.id),
          },
          el("span", { class: "ruleset-option-icon", "aria-hidden": "true" }, rs.icon),
          el("span", { class: "ruleset-option-title" }, rs.label),
          el("span", { class: "ruleset-option-sub" }, rs.description),
          el(
            "div",
            { class: "ruleset-option-tags" },
            rs.tags.map((t) => el("span", { class: "ruleset-tag" }, t))
          )
        );
        optionButtons.set(rs.id, btn);
        return btn;
      })
    );

    let submitting = false;
    let submitBtn = null;

    async function doCreate(close) {
      if (submitting) return;
      const name = nameInput.value.trim();
      if (!name) {
        errorBanner.textContent = "请输入战役房间名称";
        errorBanner.hidden = false;
        nameInput.focus();
        return;
      }
      submitting = true;
      if (submitBtn) submitBtn.disabled = true;
      errorBanner.hidden = true;
      try {
        const payload = buildCreateRoomPayload({
          name,
          ruleset: selectedRuleset,
          rule: ruleSubtitleInput.value,
        });
        const created = await api.createRoom(payload);
        close();
        toast(`战役「${name}」已开团`, "ok");
        onEnterRoom(created.id);
      } catch (err) {
        errorBanner.textContent = err.message || "创建房间失败";
        errorBanner.hidden = false;
      } finally {
        submitting = false;
        if (submitBtn) submitBtn.disabled = false;
      }
    }

    openModal({
      title: "开设新战役",
      wide: true,
      buildBody: (body, close) => {
        const form = el(
          "form",
          {
            class: "field",
            style: { gap: "16px" },
            onSubmit: (e) => {
              e.preventDefault();
              doCreate(close);
            },
          },
          errorBanner,
          el(
            "label",
            { class: "field" },
            el("span", { class: "field-label" }, "战役名称"),
            nameInput
          ),
          el(
            "div",
            { class: "field" },
            el(
              "span",
              { class: "field-label" },
              "选择规则体系",
              el("span", { class: "field-hint" }, "右侧工具面板将自动按所选规则精简")
            ),
            rulesetGrid
          ),
          el(
            "label",
            { class: "field" },
            el(
              "span",
              { class: "field-label" },
              "规则版本标注（可选）",
              el("span", { class: "field-hint" }, "显示在房间简介中，如 CoC 7th / D&D 5e / 村规")
            ),
            ruleSubtitleInput
          )
        );
        body.appendChild(form);
        setTimeout(() => nameInput.focus(), 30);
      },
      buildFooter: (footer, close) => {
        submitBtn = el("button", {
          type: "button",
          class: "btn-primary",
          "data-testid": "create-room-submit",
          onClick: () => doCreate(close),
        }, "确认开团");
        footer.append(
          el("button", { type: "button", class: "btn-ghost", onClick: close }, "取消"),
          submitBtn
        );
      },
    });
  }

  function renderCampaignsTab() {
    const inviteInput = el("input", {
      type: "text",
      placeholder: "粘贴邀请码…",
      "data-testid": "join-invite-input",
    });
    const seatNameInput = el("input", {
      type: "text",
      placeholder: "席位名（可选）",
      maxlength: "48",
      "data-testid": "join-seat-name",
    });
    const joinBtn = el("button", {
      type: "submit",
      class: "btn-soft",
      "data-testid": "join-room-submit",
    }, "加入战役");

    const joinForm = el(
      "form",
      {
        class: "field",
        style: { gap: "10px" },
        onSubmit: async (e) => {
          e.preventDefault();
          const code = inviteInput.value.trim();
          if (!code) {
            toast("请先输入邀请码", "warn");
            inviteInput.focus();
            return;
          }
          joinBtn.disabled = true;
          try {
            const res = await api.joinRoom(code, seatNameInput.value);
            toast("已加入房间", "ok");
            onEnterRoom(res.id);
          } catch (err) {
            toast(err.message || "加入失败", "error");
          } finally {
            joinBtn.disabled = false;
          }
        },
      },
      el("div", { class: "form-row" }, inviteInput, seatNameInput),
      joinBtn
    );

    const hero = el(
      "section",
      { class: "lobby-hero" },
      el(
        "div",
        { class: "lobby-welcome" },
        el(
          "div",
          null,
          el("h1", null, `欢迎入席，${user?.name || ""}`),
          el("p", null, "选择一段正在进行的冒险，或以专属规则（CoC / D&D / 自定义）开启全新跑团战役。")
        ),
        el(
          "div",
          { class: "lobby-hero-actions" },
          el("button", {
            type: "button",
            class: "btn-primary",
            "data-testid": "open-create-room",
            onClick: openCreateRoomModal,
          }, "+ 创建新团"),
          el("button", {
            type: "button",
            class: "btn-soft",
            "data-testid": "lobby-open-cards",
            onClick: () => switchTab("cards"),
          }, "✦ 提前车卡"),
          el("button", {
            type: "button",
            "data-testid": "enter-lounge-btn",
            onClick: async () => {
              try {
                const res = await api.enterLounge();
                onEnterRoom(res.id);
              } catch (err) {
                toast(err.message || "无法进入公共闲聊室", "error");
              }
            },
          }, "☕ 公共闲聊室"),
          el("button", {
            type: "button",
            class: "btn-ghost",
            onClick: async () => {
              await onRefreshMe();
              toast("房间列表已刷新", "info", 1800);
            },
          }, "↻ 刷新")
        )
      ),
      el(
        "div",
        { class: "lobby-join-card" },
        el("h2", null, "凭邀请码加入"),
        el("span", { class: "field-hint" }, "向主持人获取房间邀请码，首次加入将自动分配玩家席位。"),
        joinForm
      )
    );

    const filteredRooms = currentRooms.filter((r) => {
      if (filterMode === "active") return !r.archived && r.type !== "lounge";
      if (filterMode === "archived") return Boolean(r.archived);
      if (filterMode === "lounge") return r.type === "lounge";
      return true;
    });

    const filterSeg = el(
      "div",
      { class: "segmented", role: "tablist" },
      [
        { id: "all", label: `全部 (${currentRooms.length})` },
        { id: "active", label: "进行中" },
        { id: "archived", label: "已归档" },
        { id: "lounge", label: "闲聊室" },
      ].map((f) =>
        el("button", {
          type: "button",
          class: filterMode === f.id ? "active" : "",
          onClick: () => {
            filterMode = f.id;
            renderMain();
          },
        }, f.label)
      )
    );

    const sectionBar = el(
      "div",
      { class: "lobby-section-bar" },
      el("h2", { class: "lobby-section-title" }, "我的战役与房间"),
      filterSeg
    );

    const grid = filteredRooms.length
      ? el(
          "div",
          { class: "room-grid", "data-testid": "lobby-room-grid" },
          filteredRooms.map((r) => {
            const rsId = r.type === "lounge" ? "custom" : normalizeRuleset(r);
            const rsMeta = getRulesetMeta(rsId);
            const badges = [];
            if (r.type === "lounge") {
              badges.push(el("span", { class: "badge badge-ooc" }, "公共闲聊"));
            } else {
              badges.push(el("span", { class: `badge ${rsMeta.badgeClass}` }, `${rsMeta.icon} ${rsMeta.shortLabel}`));
            }
            if (r.archived || r.siteArchived) {
              badges.push(el("span", { class: "badge badge-warn" }, r.siteArchived ? "站点封存" : "已结团"));
            }

            const roleLabel = ROLE_LABELS[r.role] || r.role || "成员";
            return el(
              "button",
              {
                type: "button",
                class: "room-card",
                dataset: { ruleset: rsId, roomId: r.id },
                "data-testid": `room-card-${r.id}`,
                onClick: () => onEnterRoom(r.id),
              },
              el(
                "div",
                { class: "room-card-top" },
                el("div", { class: "room-card-name" }, r.name || "未命名房间"),
                el("div", { style: { display: "flex", gap: "5px", flexShrink: "0" } }, badges)
              ),
              el(
                "div",
                { class: "room-card-meta" },
                el(
                  "div",
                  { style: { display: "flex", gap: "6px", alignItems: "center" } },
                  el("span", { class: "badge" }, roleLabel),
                  r.isOwner ? el("span", { class: "badge badge-accent" }, "房主") : null,
                  el("span", null, `${r.seats ?? 0} 席`)
                ),
                el("span", { class: "font-mono" }, formatRelativeTime(r.updated))
              )
            );
          })
        )
      : el(
          "div",
          { class: "empty-state" },
          el("div", null, "暂无符合筛选条件的房间。点击上方「创建新团」或输入邀请码开始跑团，也可以先提前车卡！"),
          el(
            "div",
            { style: { marginTop: "10px", display: "flex", justifyContent: "center", gap: "8px", flexWrap: "wrap" } },
            el("button", {
              type: "button",
              class: "btn-soft btn-sm",
              "data-testid": "empty-open-cards",
              onClick: () => switchTab("cards"),
            }, "前往「我的角色卡」提前车卡")
          )
        );

    mainContainer.append(hero, sectionBar, grid);
  }

  function renderMain(initialAction = null) {
    navCampaignsBtn.classList.toggle("active", activeTab === "campaigns");
    navCardsBtn.classList.toggle("active", activeTab === "cards");
    navAgentsBtn.classList.toggle("active", activeTab === "agents");
    destroyAgents?.();
    destroyAgents = null;
    destroyVault?.();
    destroyVault = null;
    clear(mainContainer);
    if (activeTab === "agents") {
      const region = el("section", { class: "lobby-agents", "aria-label": "我的 AI" });
      mainContainer.append(region);
      destroyAgents = mountLobbyAgents(region, {
        rooms: currentRooms,
        actionId: () => uid("req"),
        notify: (message, kind) => toast(message, kind === "success" ? "ok" : kind === "error" ? "error" : "info"),
        onAuthInvalid,
        api: (path, options = {}) => requestJson(path, {
          ...options, body: options.body === undefined ? undefined : JSON.parse(options.body),
        }),
      });
    } else if (activeTab === "cards") {
      const region = el("section", { class: "lobby-vault", "aria-label": "我的角色卡" });
      mainContainer.append(region);
      destroyVault = mountPersonalCards(region, {
        variant: "v2",
        actionId: () => uid("req"),
        notify: (message, kind) => toast(
          message,
          kind === "success" ? "ok" : kind === "error" ? "error" : kind === "warn" ? "warn" : "info",
        ),
        onAuthInvalid,
        initialAction,
      });
    } else {
      renderCampaignsTab();
    }
  }

  renderMain();

  return {
    setTab(nextTab) {
      const normalized = nextTab === "agents" || nextTab === "cards" ? nextTab : "campaigns";
      if (activeTab !== normalized) {
        activeTab = normalized;
        renderMain();
      }
    },
    updateRooms(nextRooms) {
      currentRooms = Array.isArray(nextRooms) ? nextRooms : [];
      if (activeTab === "campaigns") renderMain();
    },
    destroy() {
      if (activeAvatarDialog?.open) {
        try { activeAvatarDialog.close(); } catch {}
      }
      activeAvatarDialog = null;
      destroyAgents?.();
      destroyVault?.();
    },
  };
}
