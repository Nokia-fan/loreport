import { replacedCardEdits, resolvePendingCardTitle } from "./character-vault.js";

function node(tag, text, cls) {
  const el = document.createElement(tag);
  if (text != null) el.textContent = text;
  if (cls) el.className = cls;
  return el;
}

function block(root, label, content) {
  root.append(node("strong", label), node("div", content || "（空）", "review-text"));
}

// Changes are proposals, not the already-applied card. Never render Markdown as HTML.
function fillProposal(root, change, card) {
  const { kind } = change;
  if (kind === "library_import") {
    if (change.replace) root.append(node("strong", "将整张覆盖原卡并取消该卡的其他待审修改。", "review-warning"));
    block(root, "角色名", change.name);
    block(root, "公开外貌", change.appearance);
  }
  let stats = ["import", "library_import"].includes(kind) ? Object.entries(change.core) : [];
  if (kind === "st_batch") stats = change.entries.map(({ key, value }) => [key, value]);
  if (kind === "core") {
    const key = String(change.key).trim();
    const old = card?.core && Object.hasOwn(card.core, key) ? card.core[key] : 0;
    const value = change.action === "half" ? Math.floor(old / 2)
      : change.action === "delta" ? old + Number(change.value) : change.value;
    stats = [[key, value]];
  }
  if (stats.length) {
    root.append(node("strong", "数值 · 当前 → 申请"));
    const grid = node("div", null, "review-stats");
    for (const [rawName, value] of stats) {
      const name = String(rawName).trim();
      const item = node("div");
      const old = card?.core && Object.hasOwn(card.core, name) ? card.core[name] : "—";
      item.append(node("span", name), node("b", old + " → " + value));
      grid.append(item);
    }
    root.append(grid);
  } else if (kind === "import" || kind === "library_import") {
    root.append(node("span", "没有可写入的数值，请核对档案正文。", "review-warning"));
  }
  if (kind === "archive_sync") root.append(node("strong", "将替换全部档案栏目。"));
  if (kind === "import") root.append(node("span", "同名数值会覆盖，内容不同的同名档案会追加。"));
  for (const [label, text] of Object.entries(change.archive || {})) block(root, label, text);
  for (const [label, key] of Object.entries(change.resourceKeys || {})) block(root, "快捷资源 · " + label, key);
  if (kind === "archive") block(root, String(change.key).trim(), change.remove ? "删除此栏目" : change.value);
  if (kind === "appearance") block(root, "公开外貌", change.value);
  if (!["import", "library_import", "st_batch", "core", "archive", "archive_sync", "appearance"].includes(kind)) {
    block(root, "申请内容", JSON.stringify(change, null, 2));
  }
}

export function createReviewList({ act, describe, notify, classic = false }) {
  const root = node("section", null, "card-review-list");
  const header = node("div", null, "review-heading");
  const title = node("h3");
  const bulk = node("div", null, "review-actions");
  const list = node("div", null, "review-rows");
  const history = node("div");
  const rows = new Map();
  let lastHistory = "";
  let lastBulk = "";
  header.append(title, bulk);
  root.append(header, list, history);

  function button(label, fn, cls = "") {
    const btn = node("button", label, cls);
    btn.type = "button";
    btn.addEventListener("click", async () => {
      const siblings = [...btn.parentElement.querySelectorAll("button")];
      siblings.forEach(b => { b.disabled = true; });
      try {
        await fn();
      } catch (error) {
        if (!error?._notified) notify(error.message || "审批失败，请刷新后重试", "error");
      } finally {
        siblings.forEach(b => { b.disabled = false; });
      }
    });
    return btn;
  }

  function build(req, label, admin, canCancel, expand) {
    const row = node("article", null, "review-row game-pending-item");
    row.dataset.requestId = req.id;
    const summary = node("summary", "查看完整申请");
    const details = node("details");
    const content = node("div", null, "review-content");
    content.tabIndex = 0;
    details.append(summary, content);
    details.open = expand;
    const heading = node("strong", label);
    heading.title = "申请 ID " + req.id;
    row.append(heading, node("div", describe(req.change), "review-desc"), details);
    const actions = node("div", null, "review-actions");
    if (admin) {
      const feedback = node("input");
      feedback.type = "text";
      feedback.placeholder = "打回意见（选填，仅申请人和审卡人可见）";
      feedback.setAttribute("aria-label", "打回意见");
      feedback.maxLength = 500;
      const review = async approve => {
        const data = { id: req.id, approve };
        if (approve && req.change.kind === "library_import" && req.change.replace
          && !window.confirm("确认覆盖当前角色卡？该卡的其他待审修改将一并取消。")) return;
        if (!approve && feedback.value.trim()) data.feedback = feedback.value.trim();
        await act("game.review", data);
        notify(approve ? "已通过改卡申请" : "已打回改卡申请", approve ? "ok" : "info");
      };
      row.append(feedback);
      actions.append(button("通过", () => review(true), "review-approve"),
        button("打回", () => review(false), "review-reject"));
    } else actions.append(node("span", "等待主持审核"));
    if (canCancel) {
      const cancel = button("撤回", async () => {
        await act("game.request_cancel", { id: req.id });
        notify("已撤回待审核申请", "info");
      });
      cancel.dataset.testid = (classic ? "pending-cancel-" : "sheet-cancel-request-") + req.id;
      actions.append(cancel);
    }
    row.append(actions);
    let currentCard;
    let values;
    function refresh() {
      if (!details.open) return;
      const next = JSON.stringify(currentCard?.core || {});
      if (values === next) return;
      values = next;
      content.replaceChildren();
      fillProposal(content, req.change, currentCard);
    }
    details.addEventListener("toggle", () => {
      summary.textContent = details.open ? "收起完整申请" : "查看完整申请";
      refresh();
    });
    return { row, update(card) { currentCard = card; refresh(); } };
  }

  function update({ game, seats, me, admin, writable }) {
    const requests = game?.requests || [];
    const pending = requests.filter(r => r.status === "pending" && (admin || r.seat === me.id));
    const returned = requests.filter(r => r.seat === me.id && r.status === "rejected" && r.feedback).reverse();
    const superseded = replacedCardEdits(requests, me.id, describe);
    const cards = new Map((game?.cards || []).map(c => [c.id, c]));
    const names = new Map((game?.cards || []).map(c => [c.id, c.name]));
    const people = new Map((seats || []).map(s => [s.id, s.name]));
    const caption = req => resolvePendingCardTitle(req, names, people);
    root.hidden = !(pending.length || returned.length || superseded.length);
    header.hidden = !pending.length;
    const heading = (admin ? "待审角色卡" : "我的申请") + " · " + pending.length;
    if (title.textContent !== heading) title.textContent = heading;
    const ids = pending.map(r => r.id);
    const key = JSON.stringify([ids, admin, writable]);
    if (lastBulk !== key) {
      lastBulk = key;
      bulk.replaceChildren();
      if (admin && writable && ids.length > 1) {
        for (const approve of [true, false]) {
          const verb = approve ? "通过" : "打回";
          bulk.append(button("全部" + verb, async () => {
            if (!window.confirm("确定" + verb + "当前这 " + ids.length + " 条申请？批量操作不附打回意见。")) return;
            const res = await act("game.review", { ids, approve });
            const count = res.processed;
            const first = res.failed?.[0]?.error;
            const left = ids.length - count;
            notify("已" + verb + " " + count + " 条" + (left ? "，另有 " + left + " 条未处理" : "")
              + (first ? "（" + first + "）" : ""), left ? "warn" : "ok");
          }));
        }
      }
    }
    const active = new Set(ids);
    for (const [id, entry] of rows) {
      if (!active.has(id)) {
        entry.row.remove();
        rows.delete(id);
      }
    }
    for (const req of pending) {
      const person = people.get(req.seat);
      const label = caption(req) + (person ? " · " + person : "") + " · #" + req.id.slice(-6);
      const canCancel = writable && req.seat === me.id;
      const signature = JSON.stringify([admin, writable, canCancel, label]);
      let entry = rows.get(req.id);
      if (entry?.signature !== signature) {
        const next = build(req, label, admin && writable, canCancel, admin && pending.length === 1);
        if (entry) entry.row.replaceWith(next.row);
        else list.append(next.row);
        entry = { ...next, signature };
        rows.set(req.id, entry);
      }
      entry.update(cards.get(req.card));
    }
    const historyKey = JSON.stringify([returned.map(r => [r.id, caption(r), r.feedback]), superseded]);
    if (lastHistory !== historyKey) {
      lastHistory = historyKey;
      history.replaceChildren();
      if (returned.length) {
        const details = node("details");
        details.append(node("summary", "打回意见（" + returned.length + "）"));
        for (const req of returned) block(details, caption(req) + " · " + describe(req.change), req.feedback);
        history.append(details);
      }
      if (superseded.length) {
        const details = node("details");
        details.append(node("summary", "因角色卡被覆盖而失效的修改（" + superseded.length + "）"));
        for (const text of superseded) details.append(node("p", text, "review-text"));
        history.append(details);
      }
    }
  }
  return { root, update };
}
