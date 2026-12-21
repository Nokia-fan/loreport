import { el, uid } from "/v3/js/dom.js";
export { el, toast, uid, copyText } from "/v3/js/dom.js";

export function brand(href = "#") {
  return el(
    "a",
    { class: "trademark", href, "aria-label": "幕间首页" },
    el("img", { src: "/v3/media/token.svg", alt: "", width: 43, height: 43 }),
    el("span", { class: "wordmark" }, "幕间", el("small", { lang: "en" }, "Loreport")),
  );
}

const marks = {
  phone:
    "M6.7 3 9 8.2q.4 1-.4 1.7l-1.4 1.4q2 3.6 5.6 5.6l1.5-1.5q.7-.7 1.7-.3l5 2.3q1 5-4.5 4.1C9 20.2 3.8 15 2.5 7.5Q1.6 2 6.7 3M13 6q4 1 5 5M13 2q7.5 1 9 9",
  arrow: "M3 12h17m-7-7 7 7-7 7",
  enter: "M5 7V4h15v16H5v-3M2 12h12m-4-4 4 4-4 4",
  close: "M5 5l14 14M19 5 5 19",
  plus: "M4 12h16M12 4v16",
  back: "m10 5-7 7 7 7M3 12h18",
  go: "M6 18 18 6M7 6h11v11",
  down: "m5 9 7 7 7-7",
  clock: "M22 12a10 10 0 1 1-20 0 10 10 0 0 1 20 0ZM12 6v6l4 2",
  photo: "M3 4h18v16H3zM3 16l5-6 6 7 3-4 4 4M17 8a1 1 0 1 1-2 0 1 1 0 1 1 2 0",
  cat: "M4 10 3 3l6 3q3-1 6 0l6-3-1 7q4 10-8 11Q0 20 4 10M8 12v1m8-1v1m-5 3 1 1 1-1M1 15l4 1m14 0 4-1",
  restart: "M3 4v6h6m-6 0a9.2 9.2 0 1 1 1 7",
  book: "M4 3h16v18H4zM8 3v18M11 8h6m-6 4h4M2 7h3m-3 5h3m-3 5h3",
  die: "M12 1.8 21.5 7v10L12 22.3 2.5 17V7zM12 2l-6 13h12L12 2M2.5 7 6 15l6 7 6-7 3.5-8M6 15l-3.5 2m15.5-2 3.5 2",
  sound: "M3 9h4l5-4v14l-5-4H3zM16 8q4 4 0 8m3-11q7 7 0 14",
  mute: "M3 9h4l5-4v14l-5-4H3zM16 9l6 6m0-6-6 6",
  look: "M10.5 18a7.5 7.5 0 1 1 0-15 7.5 7.5 0 0 1 0 15Zm5.7-1.8 5 5",
  light: "M7 16Q-2 4 12 2q14 2 5 14H7m2 4h6m-5 3h4",
  agent: "M12 2v4M5 7h14q2 0 2 2v9q0 2-2 2H5q-2 0-2-2V9q0-2 2-2ZM8 12v3m8-3v3M1 12v3m22-3v3",
  group: "M14 8a4 4 0 1 1-8 0 4 4 0 1 1 8 0ZM2 20q0-6 8-6t8 6M17 4q6 4 0 8m1 3q4 1 4 5",
  bubble: "M3 5q0-2 2-2h14q2 0 2 2v10q0 2-2 2H9l-6 4zM8 8h8m-8 4h5",
  map: "M2 5l6-2 8 3 6-2v15l-6 2-8-3-6 2zM8 3v15m8-12v15",
  battle: "M7 3H3v4l12 12 4-4zM20 13l-7 7m5-2 3 3M15 7l4-4h2v4l-3 3M9 14l-4 4m-1-5 7 7m-5-2-3 3",
  tune: "M3 6h4m5 0h9M7 4h5v4H7zm-4 8h11m5 0h2m-7-2h5v4h-5zM3 18h3m5 0h10M6 16h5v4H6z",
  card: "M2 5h20v14H2zM11 10a2 2 0 1 1-4 0 2 2 0 1 1 4 0ZM5 16q4-5 8 0m2-6h4m-4 4h3",
  stack: "m3 8 9-5 9 5-9 5zM3 12l9 5 9-5M3 16l9 5 9-5",
  lock: "M5 10h14v11H5zM8 10V7a4 4 0 1 1 8 0v3m-4 5v2",
  tick: "m4 12 5 5L20 6",
  list: "M4 6h16M4 12h16M4 18h16",
  grid: "M4 4h6v6H4zm10 0h6v6h-6zM4 14h6v6H4zm10 0h6v6h-6z",
  copy: "M9 8h11v13H9zM15 5V3H4v13h2",
  key: "M14 13a6 6 0 1 0-3-3l-9 9v3h4l1-3h3l1-3zM17 7h.2",
  mask: "M2 7q4-1 10 2 6-3 10-2 0 13-10 8Q2 20 2 7Zm4 4 3 1m9-1-3 1",
};
export function glyph(key, size = 19) {
  const ns = "http://www.w3.org/2000/svg";
  const svg = document.createElementNS(ns, "svg");
  const curve = document.createElementNS(ns, "path");
  const attrs = {
    width: size,
    height: size,
    viewBox: "0 0 24 24",
    fill: "none",
    stroke: "currentColor",
    "stroke-width": "1.8",
    "stroke-linecap": "round",
    "stroke-linejoin": "round",
    "aria-hidden": "true",
  };
  for (const [k, v] of Object.entries(attrs)) svg.setAttribute(k, v);
  curve.setAttribute("d", marks[key]);
  svg.append(curve);
  return svg;
}

export function action(text, run, style = "quiet", symbol) {
  return el("button", { type: "button", class: style, onClick: run }, symbol && glyph(symbol), text);
}
export function iconAction(label, symbol, run) {
  return el(
    "button",
    { "aria-label": label, title: label, class: "icon-key", type: "button", onClick: run },
    glyph(symbol),
  );
}
export function field(caption, control) {
  return el("label", { class: "form-slot" }, caption, control);
}
export function sheet(title, extraClass = "") {
  const id = uid("sheet");
  const dialog = el("dialog", { class: "paper-sheet " + extraClass, "aria-labelledby": id });
  const heading = el("h2", { id }, title);
  const area = el("div", { class: "sheet-content" });
  dialog.append(
    el(
      "div",
      { class: "sheet-top" },
      heading,
      iconAction("关闭", "close", () => dialog.close()),
    ),
    area,
  );
  document.getElementById("main").append(dialog);
  dialog.addEventListener("close", () => dialog.remove(), { once: true });
  return { dialog, heading, area };
}

// Serialize submissions from this form and report errors inside the dialog.
export function handleForm(form, label, onSubmit) {
  const error = el("p", { class: "form-error", role: "alert" });
  const submit = el("button", { class: "solid", type: "submit" }, label, glyph("arrow"));
  form.append(error, submit);
  form.onsubmit = async (e) => {
    e.preventDefault();
    if (submit.disabled) return;
    error.textContent = "";
    submit.disabled = true;
    try {
      await onSubmit(new FormData(form), error);
    } catch (err) {
      error.textContent = err.message;
    } finally {
      submit.disabled = false;
    }
  };
}

const artFor = (rule) => ({ coc: "office", dnd: "dragon", custom: "airship" })[rule] ?? "office";
export function model(rule, { featured = false, alt = "" } = {}) {
  const office = rule === "coc";
  const size = featured ? "(max-width: 740px) 320px, (max-width: 1250px) 52vw, 760px" : "260px";
  return el("img", {
    sizes: office ? size : null,
    srcset: office ? "/v3/media/office-small.webp 680w, /v3/media/office.webp 1254w" : null,
    src: "/v3/media/" + artFor(rule) + ".webp",
    fetchpriority: featured ? "high" : "auto",
    width: 320,
    height: 320,
    alt,
    draggable: "false",
  });
}
