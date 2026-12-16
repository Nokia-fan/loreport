import { api } from "/v2/js/api.js";
import { buildCreateRoomPayload, getRulesetMeta, ROLE_LABELS } from "/v2/js/contract.js";
import { formatRelativeTime } from "/v2/js/dom.js";
import { mountPersonalCards } from "/character-vault-ui.js";
import { options, rulePicker } from "./welcome.js";
import { manageAgents, bringAgent } from "./companions.js";
import { el, glyph, action, iconAction, field, model, sheet, handleForm, toast, uid } from "./ui.js";

function newGame(initial, visit) {
  const { dialog, area } = sheet("创建战役", "new-game");
  const name = el("input", {
    name: "name",
    type: "text",
    maxlength: 80,
    required: true,
    placeholder: "给你们的故事起个名字",
  });
  const label = el("input", { name: "rule", type: "text", maxlength: 48 });
  const preview = el("div", { class: "rule-preview" });
  let selected;
  function choose(rule) {
    selected = rule;
    preview.dataset.rule = rule.code;
    preview.replaceChildren(
      model(rule.code),
      el("div", null, el("strong", null, rule.name), el("small", null, rule.summary)),
    );
    label.placeholder = "选填，如 " + getRulesetMeta(rule.code).defaultRuleName;
  }
  choose(options.find((r) => r.code === initial) ?? options[0]);
  const form = el(
    "form",
    { class: "vertical" },
    field("战役名称", name),
    el(
      "div",
      { class: "choose-system" },
      el("strong", null, "规则系统"),
      rulePicker(choose, selected.code),
      preview,
    ),
    field("规则名称", label),
    el("small", null, "创建的是一间空房。入桌后可邀请朋友和自己的 AI，在「团务」里添加你的模组。"),
  );
  area.append(form);
  handleForm(form, "创建并入桌", async (data) => {
    const result = await api.createRoom(
      buildCreateRoomPayload({
        name: data.get("name"),
        ruleset: selected.code,
        rule: data.get("rule"),
      }),
    );
    if (dialog.open) visit(result.id);
  });
  dialog.showModal();
  name.focus();
}

function joinGame(visit) {
  const { dialog, area } = sheet("凭码加入");
  const code = el("input", {
    type: "text",
    name: "invite",
    placeholder: "粘贴朋友发来的邀请码",
    autocomplete: "off",
    required: true,
    maxlength: 80,
    spellcheck: "false",
  });
  const seatName = el("input", {
    type: "text",
    name: "name",
    placeholder: "可选，留空则使用账号名",
    maxlength: 48,
  });
  const form = el("form", { class: "vertical" }, field("邀请码", code), field("桌内席位名（选填）", seatName));
  handleForm(form, "加入战役", async (data) => {
    const result = await api.joinRoom(data.get("invite"), data.get("name"));
    if (dialog.open) visit(result.id);
  });
  area.append(form);
  dialog.showModal();
  code.focus();
}

const archived = (r) => Boolean(r.archived || r.siteArchived);
const roomUrl = (id) => "#room/" + encodeURIComponent(id);

export function mountClub({ page, bar, nav, user, rooms, current, visitRoom, onAuthInvalid, agents, cards, intent }) {
  const visit = (id) => {
    if (current()) visitRoom(id);
  };
  const safeAuthInvalid = (err) => {
    if (current()) onAuthInvalid?.(err);
  };
  const lounge = action(
    "团友闲聊",
    async () => {
      lounge.disabled = true;
      try {
        visit((await api.enterLounge()).id);
      } catch (err) {
        if (current()) toast(err.message, "error");
      } finally {
        lounge.disabled = false;
      }
    },
    "quiet",
    "bubble",
  );
  const activeTab = agents ? "agents" : cards ? "cards" : "campaigns";
  const links = el(
    "nav",
    { class: "club-links", "aria-label": "大厅导航" },
    el("a", { href: "#", "aria-current": activeTab === "campaigns" ? "page" : null }, glyph("stack"), "战役大厅"),
    el(
      "a",
      {
        href: "#cards",
        "aria-current": activeTab === "cards" ? "page" : null,
        "data-testid": "v3-nav-cards",
      },
      glyph("card"),
      "我的角色卡",
    ),
    el("a", { href: "#agents", "aria-current": activeTab === "agents" ? "page" : null }, glyph("agent"), "我的 AI"),
    lounge,
  );
  bar.insertBefore(links, nav);
  const body = el("div", { class: "club-body" });
  page.replaceChildren(body);
  if (agents) {
    const region = el("section", { class: "agent-desk", "aria-label": "我的 AI" });
    body.append(region);
    return manageAgents(region, rooms, { onAuthInvalid: safeAuthInvalid });
  }
  if (cards) {
    const region = el("section", { class: "cards-desk", "aria-label": "我的角色卡" });
    body.append(region);
    return mountPersonalCards(region, {
      variant: "v3",
      actionId: () => uid("vault"),
      notify: (message, kind) =>
        toast(message, kind === "success" ? "ok" : kind === "error" || kind === "warn" ? kind : "info"),
      onAuthInvalid: safeAuthInvalid,
      dialogHost: page,
    });
  }

  let allRooms = Array.isArray(rooms) ? [...rooms] : [];
  let campaigns = allRooms.filter((r) => r.type !== "lounge");
  let last;
  try {
    last = sessionStorage.getItem("loreport.recent." + user.id);
  } catch {}
  let recent = campaigns.find((r) => r.id === last && !archived(r)) ?? campaigns.find((r) => !archived(r));

  async function refreshRooms() {
    try {
      const session = await api.getMe();
      if (!current() || !Array.isArray(session.rooms)) return;
      allRooms = session.rooms;
      campaigns = allRooms.filter((r) => r.type !== "lounge");
      recent = campaigns.find((r) => r.id === last && !archived(r)) ?? campaigns.find((r) => !archived(r));
      draw();
    } catch {
      // ignore transient refresh failure
    }
  }
  const query = el("input", { type: "search", placeholder: "搜索战役", "aria-label": "搜索战役" });
  const filters = el("div", { class: "status-filter", "aria-label": "战役状态", role: "group" });
  const library = el("section", { class: "collection", "aria-label": "战役目录" });
  let state = "all";
  let asList = false;
  const viewMode = iconAction("列表视图", "list", () => {
    asList = !asList;
    library.classList.toggle("list-view", asList);
    viewMode.setAttribute("aria-label", (viewMode.title = asList ? "卡片视图" : "列表视图"));
    viewMode.replaceChildren(glyph(asList ? "grid" : "list"));
  });
  const count = el("span", { role: "status", class: "club-count" });
  const toolbar = el(
    "div",
    { class: "club-toolbar" },
    filters,
    el("label", { class: "find-game" }, glyph("look", 18), query),
    viewMode,
  );
  const intro = el(
    "div",
    { class: "club-intro" },
    el("div", null, el("span", { class: "hello" }, user.name + " 的跑团桌"), el("h1", null, "我的战役", count)),
    el(
      "div",
      { class: "club-actions" },
      action("凭码加入", () => joinGame(visit), "outline", "key"),
      action("创建战役", () => newGame("coc", visit), "receiver", "plus"),
    ),
  );
  body.append(intro, toolbar, library);
  for (const [id, text] of [
    ["all", "全部"],
    ["active", "进行中"],
    ["archive", "已封存"],
  ]) {
    const btn = action(text, () => {
      state = id;
      draw();
    });
    btn.dataset.state = id;
    filters.append(btn);
  }

  function card(room) {
    const rules = getRulesetMeta(room);
    const link = roomUrl(room.id);
    const label = room.siteArchived
      ? "站点封存"
      : room.archived
        ? "已封存"
        : room === recent
          ? "继续战役"
          : "进入战役";
    const opener = el(
      "a",
      { href: link, class: "cover-link", "aria-label": "打开战役 " + room.name },
      el("div", { class: "artwork" }, model(rules.id), el("span", { class: "rule-slug" }, rules.shortLabel)),
      el(
        "div",
        { class: "box-heading" },
        el("h2", null, room.name),
        el(
          "div",
          { class: "small-print" },
          el("span", null, glyph("group", 16), room.seats + " 席"),
          el("span", null, ROLE_LABELS[room.role]),
          el("time", { dateTime: new Date(room.updated).toISOString() }, formatRelativeTime(room.updated)),
        ),
      ),
    );
    const controls = el(
      "div",
      { class: "box-controls" },
      el("a", { class: "box-link", href: link }, label, glyph("arrow", 17)),
    );
    if (!archived(room) && room.role !== "observer") {
      controls.append(action("带 AI 入桌", () => bringAgent({ current, rooms: allRooms, target: room, onMove: refreshRooms }), "quiet", "agent"));
    }
    return el(
      "article",
      { class: "game-box", dataset: { rule: rules.id, closed: String(archived(room)) } },
      opener,
      controls,
    );
  }

  function draw() {
    for (const btn of filters.children) btn.setAttribute("aria-pressed", String(btn.dataset.state === state));
    const search = query.value.trim().toLowerCase();
    const sorted = campaigns.filter(
      (r) => (state === "all" || archived(r) === (state === "archive")) && r.name.toLowerCase().includes(search),
    );
    if (recent && sorted.includes(recent)) sorted.unshift(...sorted.splice(sorted.indexOf(recent), 1));
    count.textContent = String(sorted.length);
    toolbar.hidden = campaigns.length === 0;
    if (!campaigns.length) {
      library.replaceChildren(
        el(
          "div",
          { class: "first-game" },
          el("div", { class: "box-samples" }, model("dnd"), model("coc"), model("custom")),
          el("h2", null, "第一桌，玩什么？"),
          el("p", null, "选一套规则开团，剧情由你们决定。"),
          el(
            "div",
            { class: "choose-first" },
            options.map((rule) => action(rule.short, () => newGame(rule.code, visit), "outline")),
          ),
          el(
            "div",
            { class: "first-game-vault" },
            el("span", null, "还没决定开哪一桌？"),
            el(
              "a",
              {
                class: "text-link first-game-cards-link",
                href: "#cards",
                "data-testid": "v3-empty-cards-link",
              },
              glyph("card", 18),
              "先去提前车卡",
              glyph("arrow", 16),
            ),
          ),
        ),
      );
    } else if (!sorted.length) {
      library.replaceChildren(
        el(
          "div",
          { class: "no-rooms" },
          "没有符合条件的战役。",
          action(
            "清除筛选",
            () => {
              state = "all";
              query.value = "";
              draw();
            },
            "quiet",
            "restart",
          ),
        ),
      );
    } else library.replaceChildren(...sorted.map(card));
  }
  query.addEventListener("input", draw);
  draw();
  if (intent?.create) newGame(intent.create, visit);
  if (intent === "join") joinGame(visit);
}
