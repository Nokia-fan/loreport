// Preview the server default without saving it as an explicit preference.
export function bindHostWake(view, seat, role, wake, hint) {
  if (!wake || seat.kind !== "ai") return;
  const host = new Option("自动主持（主 KP/DM）", "host");
  hint.textContent = "自动主持会合并真人场内发言和战斗中的公开掷骰。思考期间的新消息会排队，玩家自行结束回合。场外消息需 @点名。";
  let choice;
  function refresh() {
    const kp = view.kind !== "lounge" && (role?.value || seat.role) === "kp";
    if (kp) wake.prepend(host);
    else host.remove();
    const saved = seat.wake || "mention";
    const fallback = kp && saved === "mention" && !seat.wakeExplicit
      ? "host"
      : !kp && saved === "host" ? "mention" : saved;
    wake.value = choice === "host" && !kp ? fallback : choice || fallback;
    hint.hidden = !kp;
    wake.dataset.explicit = String(Boolean(choice && choice === wake.value));
  }
  role?.addEventListener("change", refresh);
  wake.addEventListener("change", () => {
    choice = wake.value;
    refresh();
  });
  refresh();
}

export function playerReplyHint(view) {
  const count = (view.seats || []).filter((s) => s.kind === "ai" && s.role === "pl").length;
  return `本桌有 ${count} 名 AI 玩家。非战斗场内每条真人消息单独计算，符合唤醒条件的玩家各可回应一次，自动主持最后接一次。其他公频连发上限设为 0 时也会关闭自动接话。`;
}
