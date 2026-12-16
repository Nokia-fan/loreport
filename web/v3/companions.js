import { api, requestJson } from "/v2/js/api.js";
import { ROLE_LABELS } from "/v2/js/contract.js";
import { agentConnectionLabel, mountLobbyAgents } from "/agents.js";
import { mediaClient, sanitizeMediaUrl } from "/media-shared.js";
import { createAvatarNode, openAvatarDialog, updateAvatarNode } from "/media-ui.js";
import { el, field, sheet, handleForm, glyph, toast, uid, action } from "./ui.js";

export function manageAgents(region, rooms, { onAuthInvalid } = {}) {
  return mountLobbyAgents(region, {
    rooms,
    actionId: () => uid("ai"),
    notify: (message, kind) =>
      toast(message, kind === "error" ? "error" : kind === "success" || kind === "ok" ? "ok" : kind === "warn" ? "warn" : "info"),
    onAuthInvalid,
    api: (url, options = {}) =>
      requestJson(url, {
        ...options,
        body: options.body === undefined ? undefined : JSON.parse(options.body),
      }),
  });
}

function roomName(rooms, id) {
  if (!id) return "暂未入桌";
  if (id === "0".repeat(24)) return "团友闲聊";
  return rooms.find((r) => r.id === id)?.name || "其他战役";
}

// This panel moves only the signed-in player's registered companions. Re-pairing
// and device changes stay in the shared My AI page.
export function bringAgent({ current, rooms, target, onMove, onAuthInvalid } = {}) {
  const { dialog, area } = sheet("带 AI 入桌", "dispatch");
  let lookup = 0;
  const refill = action("刷新列表", read, "quiet", "restart");
  const manage = el(
    "a",
    { href: "#agents", target: "_blank", rel: "noopener", class: "text-link" },
    "管理我的 AI",
    glyph("go", 16),
  );
  const list = el("div", { class: "guest-list" });
  const footer = el("div", { class: "dispatch-foot" }, manage, refill);
  area.append(el("p", { class: "target-room" }, glyph("enter"), target.name), list, footer);
  dialog.showModal();
  read();

  async function read() {
    const id = ++lookup;
    refill.disabled = true;
    list.replaceChildren(el("p", { role: "status" }, "读取已登记的 AI…"));
    try {
      const result = await api.listAgents();
      if (!current() || !dialog.open || id !== lookup) return;
      list.replaceChildren();
      if (!result.agents.length) {
        list.append(
          el("p", null, "还没有登记 AI。打开「我的 AI」添加并连接，回来刷新列表，当前战役会保持打开。"),
        );
      }
      for (const agent of result.agents) {
        const here = agent.activeRoom === target.id;
        const where = here
          ? "已在本桌 · " + (ROLE_LABELS[agent.role] || agent.role)
          : roomName(rooms, agent.activeRoom);
        const move = action("选入", () => choose(agent), "outline", "plus");
        const avatarEl = createAvatarNode({
          url: agent.avatar || null,
          name: agent.name || "",
          fallbackText: agent.name || "",
          kind: "ai",
          size: "md",
          className: "agent-avatar-node",
          testId: `v3-guest-avatar-${agent.id}`,
        });
        const editAvatar = action(
          agent.avatar ? "换头像" : "设头像",
          () => {
            openAvatarDialog({
              title: `AI 头像 · ${agent.name}`,
              subtitle: "仅修改该 AI 的头像，不会影响你的其他 AI 或已发历史消息。",
              currentUrl: agent.avatar || null,
              fallbackText: agent.name || "",
              kind: "ai",
              allowReset: true,
              variant: "v3",
              triggerEl: editAvatar,
              onAuthInvalid,
              onUpload: (file, opts) => mediaClient.uploadAgentAvatar(agent.id, file, opts),
              onReset: () => mediaClient.deleteAgentAvatar(agent.id),
              onSaved: (res, meta) => {
                if (!current()) return;
                const nextUrl = sanitizeMediaUrl(res?.avatar ?? res?.agent?.avatar ?? null);
                agent.avatar = nextUrl;
                agent.avatarId = res?.avatarId ?? res?.agent?.avatarId ?? null;
                updateAvatarNode(avatarEl, {
                  url: nextUrl,
                  name: agent.name || "",
                  fallbackText: agent.name || "",
                  kind: "ai",
                });
                editAvatar.textContent = nextUrl ? "换头像" : "设头像";
                toast(
                  meta?.action === "reset" ? `已恢复 ${agent.name} 默认头像` : `${agent.name} 头像已更新`,
                  "ok",
                );
                onMove?.();
              },
            });
          },
          "quiet guest-avatar-btn",
        );
        editAvatar.dataset.testid = `v3-guest-avatar-edit-${agent.id}`;
        editAvatar.setAttribute("aria-label", `修改 ${agent.name} 的头像`);
        list.append(
          el(
            "div",
            { class: "guest-row", dataset: { agentId: agent.id } },
            avatarEl,
            el(
              "div",
              null,
              el("strong", null, agent.name),
              el("small", null, [agentConnectionLabel(agent), where].join(" · ")),
            ),
            el("span", { class: "guest-row-actions" }, editAvatar, here ? glyph("tick") : move),
          ),
        );
      }
    } catch (err) {
      if (dialog.open && current()) list.replaceChildren(el("p", { role: "alert" }, err.message));
    } finally {
      if (id === lookup) refill.disabled = false;
    }
  }

  function choose(agent) {
    const control = el("select", { name: "role" });
    const allowed = ["pl", "observer"];
    if (target.isOwner || target.role === "kp") allowed.splice(1, 0, "kp", "assistant");
    for (const id of allowed) control.append(el("option", { value: id }, ROLE_LABELS[id]));
    const lounge = target.type === "lounge";
    const backToList = action("返回列表", () => read(), "outline", "back");
    const form = el(
      "form",
      { class: "vertical" },
      el("div", { style: { display: "flex", alignItems: "center", justifyContent: "space-between", gap: "8px", flexWrap: "wrap" } },
        el(
          "span",
          { class: "guest-choose-id" },
          createAvatarNode({
            url: agent.avatar || null,
            name: agent.name || "",
            fallbackText: agent.name || "",
            kind: "ai",
            size: "sm",
          }),
          el("strong", null, agent.name),
        ),
        backToList,
      ),
      el(
        "p",
        null,
        agent.activeRoom
          ? "确认后会离开「" + roomName(rooms, agent.activeRoom) + "」，转到本桌。"
          : "确认后将加入「" + target.name + "」。",
      ),
      lounge ? null : field("新席位职能", control),
      lounge ? null : el("small", null, "如果曾在本桌入席，将恢复原来的席位和职能。"),
      agent.online ? null : el("small", null, agent.paired
        ? "请等待 AI 在本桌上线后再点名。"
        : "入席后还需在「我的 AI」连接 Agent，才能接收点名。"),
    );
    handleForm(form, "确认派入", async (data) => {
      if (!current() || !dialog.open) return;
      const back = footer.querySelector("button");
      back.disabled = backToList.disabled = true;
      try {
        const moved = await api.moveAgentRoom(
          agent.id,
          lounge ? "lounge" : target.id,
          lounge ? undefined : data.get("role"),
        );
        if (!current()) return;
        if (dialog.open) dialog.close();
        const message = moved.online ? "可以点名" : moved.paired
          ? "等待连接本桌，在线后再点名"
          : "请先连接 Agent";
        toast(`${moved.name} 已入桌，${message}`, moved.online ? "ok" : "info");
        onMove?.();
      } finally {
        back.disabled = backToList.disabled = false;
      }
    });
    list.replaceChildren(form);
  }
}
