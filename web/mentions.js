// The server binds mentions to the receiving seat. Persist IDs only, never chat text.
export function decorateMention(row, header, event) {
  const mentioned = event.mentioned === true && !event.hidden;
  row.classList.toggle("is-mentioned", mentioned);
  if (!mentioned) return;
  const tag = document.createElement("span");
  tag.className = "mention-tag";
  tag.textContent = "@ 提到了你";
  header.append(tag);
}

export function createMentionInbox({ viewport, jump, onCount }) {
  const button = document.createElement("button");
  button.type = "button";
  button.className = "mention-inbox";
  button.hidden = true;
  button.setAttribute("aria-live", "polite");
  let key = "";
  let state;
  let pending = [];
  let previousEvents;
  let timer;

  function load() {
    try {
      const state = JSON.parse(localStorage.getItem(key));
      if (Number.isSafeInteger(state?.latest) && Array.isArray(state.unread)) return state;
    } catch {}
    return null;
  }

  function render() {
    button.hidden = !pending.length;
    const label = pending.length ? "@ 你 · " + pending.length + " 条未读" : "";
    if (button.textContent !== label) button.textContent = label;
    button.title = "定位到最早的未读点名";
    onCount?.(pending.length);
  }

  function markRead(ids) {
    if (!ids.size) return;
    // A second tab may have seen a newer version of the timeline. Merge
    // acknowledgements, never write a stale unread list back on a storage event.
    const saved = load() || state;
    const unread = new Set(saved?.unread);
    let latest = saved?.latest || 0;
    for (const event of pending) {
      if (event.id > latest) unread.add(event.id);
    }
    for (const id of ids) {
      latest = Math.max(latest, id);
      unread.delete(id);
    }
    state = { latest, unread: [...unread].filter(id => id <= latest) };
    try {
      localStorage.setItem(key, JSON.stringify(state));
    } catch {}
    sync();
  }

  // A selected channel alone is not proof that a mention was on screen.
  function visibleIds() {
    const ids = new Set();
    if (document.hidden || viewport.closest("[inert], [hidden]") || !viewport.clientHeight) return ids;
    const bounds = viewport.getBoundingClientRect();
    for (const tag of viewport.querySelectorAll(".mention-tag")) {
      const rect = tag.getBoundingClientRect();
      if (!rect.height || rect.top < bounds.top || rect.bottom > bounds.bottom) continue;
      const hit = document.elementFromPoint(rect.left + rect.width / 2, rect.top + rect.height / 2);
      if (tag.contains(hit)) ids.add(Number(tag.closest("[data-event-id]").dataset.eventId));
    }
    return ids;
  }

  function checkVisible() {
    clearTimeout(timer);
    if (!pending.length || document.hidden) return;
    timer = setTimeout(() => {
      const visible = visibleIds();
      markRead(new Set(pending.filter(e => visible.has(e.id)).map(e => e.id)));
    }, 2200);
  }

  function sync() {
    const unread = new Set(state?.unread);
    pending = previousEvents.filter(event => event.mentioned && !event.hidden
      && (event.id > (state?.latest || 0) || unread.has(event.id)));
    render();
    checkVisible();
  }

  function storageChanged(e) {
    if (e.key !== key || !previousEvents) return;
    state = load();
    sync();
  }

  button.addEventListener("click", () => {
    const event = pending[0];
    if (!event) return;
    const row = jump(event);
    if (!row) return;
    row.scrollIntoView({ block: "center", behavior: "instant" });
    row.tabIndex = -1;
    row.focus({ preventScroll: true });
    markRead(new Set([event.id]));
  });
  viewport.addEventListener("scroll", checkVisible, { passive: true });
  document.addEventListener("visibilitychange", checkVisible);
  window.addEventListener("storage", storageChanged);
  return {
    button,
    checkVisible,
    update(view) {
      const seat = view.me?.id || view.me;
      if (!view.id || !seat) return;
      const next = "loreport.mentions." + view.id + "." + seat;
      if (next === key && previousEvents === view.events) return;
      if (key !== next) {
        key = next;
        state = load();
      }
      previousEvents = view.events || [];
      sync();
    },
    destroy() {
      clearTimeout(timer);
      viewport.removeEventListener("scroll", checkVisible);
      document.removeEventListener("visibilitychange", checkVisible);
      window.removeEventListener("storage", storageChanged);
    },
  };
}
