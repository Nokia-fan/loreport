// Keep the recovery screen available if authorization expires between the
// HTML response and the protected dashboard module or stylesheet requests.
import { requestJson } from "./js/api.js";
import { el } from "./js/dom.js";

const app = document.querySelector("#app");
let view;
let epoch = 0;
let pending = false;
let styles;

function loadStyles() {
  if (!styles) {
    const link = el("link", { rel: "stylesheet", href: "/admin.css" });
    styles = new Promise((resolve, reject) => {
      link.onload = resolve;
      link.onerror = () => {
        styles = null;
        link.remove();
        reject(new Error("管理页面样式载入失败"));
      };
    });
    document.head.append(link);
  }
  return styles;
}

function hide() {
  epoch++;
  pending = false;
  view?.destroy();
  view = null;
  app.replaceChildren(el("p", { class: "boot", role: "status" }, "正在验证站点管理权限…"));
}

function denied() {
  hide();
  location.replace("/");
}

function unavailable() {
  hide();
  app.replaceChildren(el("div", { class: "boot" },
    el("p", { role: "alert" }, "暂时无法打开站点管理。"),
    el("button", { type: "button", onClick: () => location.reload() }, "重新连接"),
    el("a", { href: "/" }, "返回大厅"),
  ));
}

async function resume() {
  if (document.hidden || pending) return;
  if (view) return view.validateSession();
  const start = epoch;
  pending = true;
  try {
    const { user, settings } = await requestJson("/api/me", { cache: "no-store" });
    if (start !== epoch) return;
    if (!user?.isAdmin) return denied();
    const [{ mountAdmin }] = await Promise.all([import("/admin.js"), loadStyles()]);
    if (start !== epoch) return;
    document.title = "站点管理 · " + settings.siteName;
    view = mountAdmin(app, { user, settings, onDenied: denied, onUnavailable: unavailable });
  } catch {
    if (start !== epoch) return;
    try {
      const { user } = await requestJson("/api/me", { cache: "no-store" });
      if (start === epoch && !user?.isAdmin) return denied();
    } catch {
      // No verified session. Leave the dashboard hidden and offer a full reload.
    }
    if (start === epoch) unavailable();
  } finally {
    if (start === epoch) pending = false;
  }
}

window.addEventListener("pagehide", hide);
window.addEventListener("pageshow", resume);
window.addEventListener("focus", resume);
document.addEventListener("visibilitychange", () => {
  if (!document.hidden) resume();
  else if (!view?.hasOpenTokenModal()) hide();
});
void resume();
