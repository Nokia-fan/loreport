const UI_VERSION_KEY = "loreport_ui_version";

export const UI_VERSIONS = Object.freeze([
  Object.freeze({ id: "classic", label: "经典版", title: "经典界面", testId: "ui-switch-classic" }),
  Object.freeze({ id: "v3", label: "V3", title: "幕间跑团桌 V3", testId: "ui-switch-v3" }),
]);

export function parseRoomIdFromLocation(loc = window.location) {
  const hash = String(loc.hash || "");
  const m = hash.match(/^#\/?room\/([^/?#]+)/);
  if (m) return decodeURIComponent(m[1]);
  const params = new URLSearchParams(loc.search || "");
  const qRoom = params.get("room");
  return qRoom ? qRoom.trim() : null;
}

function normalize(value) {
  const version = (value || "").trim().toLowerCase();
  // Old bookmarks and saved Studio preferences now open the V3 table.
  if (version === "v2") return "v3";
  return UI_VERSIONS.some((item) => item.id === version) ? version : null;
}

export function buildUiUrl(version, roomId = null, loc = window.location) {
  const room = roomId || parseRoomIdFromLocation(loc);
  const hash = room ? "#room/" + encodeURIComponent(room) : loc.hash || "";
  return (version === "v3" ? "/v3/" : "/?ui=classic") + hash;
}

export function setUiVersionPref(version) {
  try {
    localStorage.setItem(UI_VERSION_KEY, version);
    return true;
  } catch {
    // Explicit links still work without storage.
    return false;
  }
}

function readUiSelection() {
  const url = new URL(location.href);
  const override = normalize(url.searchParams.get("ui"));
  let stored;
  try {
    stored = localStorage.getItem(UI_VERSION_KEY);
  } catch {
    // A restricted browser can still select a version by URL.
  }
  let pref = normalize(stored);
  const selected = override || pref;
  if (selected && selected !== stored && setUiVersionPref(selected)) pref = selected;
  return { url, override, pref };
}

export function adminUiVersion() {
  const { url, override, pref } = readUiSelection();
  if (override && override === pref) {
    url.searchParams.delete("ui");
    history.replaceState(null, "", url);
  }
  return override || pref || "classic";
}

export function handleUiQueryOverride(current) {
  const { url, override, pref } = readUiSelection();
  // Only the root entry follows preferences. A direct /v3/ link stays on V3.
  const target = override || (current === "classic" && pref);
  if (target && target !== current) {
    location.replace(buildUiUrl(target));
    return true;
  }
  if (override) {
    url.searchParams.delete("ui");
    history.replaceState(null, "", url);
  }
  return false;
}
