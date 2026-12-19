// Preview the server default without saving it as an explicit preference.
export function bindHostWake(view, seat, role, wake, hint) {
  if (!wake || seat.kind !== "ai") return;
  const host = new Option("自动主持（主 KP/DM）", "host");
  hint.textContent = "自动主持会短暂合并真人在非战斗时的场内消息。AI 思考期间的新消息会排队，场外消息需 @点名。";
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
