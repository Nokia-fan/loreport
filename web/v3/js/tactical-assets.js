/** Room-specific uploads and explicit, permission-checked changes to a live board. */
import { mediaClient } from "/media-shared.js";
import { el, openModal, toast } from "./dom.js";
import { hasPerm, isRoomWritable } from "./contract.js";
import { figure } from "./tactical-board.js";
import { artURL, isUpload, personalTheme, savePersonalTheme, stocks } from "./tactical-grid.js";

const kinds = { background: "背景", token: "棋子", terrain: "地形" };
const rules = { cover: "掩体", difficult: "困难地形", hazard: "危险区", wall: "墙体", floor: "可通行" };
const stockRules = { desk: "cover", electric: "hazard", chairs: "difficult", rubble: "difficult" };
const button = (label, onClick, props = {}) => el("button", { type: "button", onClick, ...props }, label);
const field = (title, control) => el("label", null, el("span", null, title), control);
const artList = view => (view.tacticalAssets || []).filter(x => isUpload(x.id) && Object.hasOwn(kinds, x.kind));
const active = view => view.scenes.items.find(s => s.tactical && s.id === view.scenes.active);

export function canUploadArt(view) {
  return isRoomWritable(view) && view.me?.kind === "human" && ["kp", "assistant", "pl"].includes(view.me.role);
}

function thumbnail(view, item) {
  if (item.kind === "token") return figure({ art: item.id, name: "名" }, view);
  return el("img", { src: artURL(view, item.kind, item.id), alt: "", loading: "lazy" });
}

export function openArtLibrary(initial, act) {
  let view = initial, scene = active(view), kind = "background", selected, busy = false;
  const editor = hasPerm(view, "map");
  const endpoint = "/api/rooms/" + view.id + "/tactical-assets";
  const controller = new AbortController();
  const { signal } = controller;
  const isLive = () => !signal.aborted;
  const tabs = el("div", { class: "art-tabs", role: "group", "aria-label": "素材类别" });
  const gallery = el("div", { class: "art-gallery" });
  const note = el("span", { class: "field-hint" });
  const file = el("input", { type: "file", accept: "image/png,image/jpeg,image/webp", hidden: true,
    "aria-label": "选择战棋图片", "data-testid": "art-file" });
  const label = el("input", { maxlength: 24, placeholder: "例如 旧医院前台", "aria-label": "素材名称" });
  const choose = button("上传图片", () => file.click(), { class: "btn-sm", "data-testid": "art-choose" });
  const upload = button("确认上传", send, { class: "btn-primary btn-sm", "data-testid": "art-upload" });
  const cancel = button("取消", reset, { class: "btn-ghost btn-sm" });
  const uploadBox = el("div", { class: "art-upload", hidden: true }, label, upload, cancel);
  const picker = el("select", { "aria-label": "目标棋子" });
  const at = el("input", { maxlength: 3, placeholder: "如 B3", autocapitalize: "characters" });
  const effect = el("select", null, Object.entries(rules).map(([value, name]) => el("option", { value }, name)));
  const terrainName = el("input", { maxlength: 32, placeholder: "地形名称" });
  const settings = el("div", { class: "art-settings" });
  const apply = button("", use, { class: "btn-primary", "data-testid": "art-apply" });
  const follow = button("跟随主持", () => usePersonal(""), { class: "btn-sm" });
  const remove = button("移除素材", discard, { class: "btn-ghost btn-sm art-delete", "data-testid": "art-delete" });
  const status = el("span", { class: "art-summary", role: "status" });
  let items = artList(view), lastCatalog = JSON.stringify(items);
  function reset() {
    file.value = "";
    label.value = "";
    uploadBox.hidden = true;
    choose.hidden = false;
  }
  function chooseItem(item) {
    selected = item;
    for (const node of gallery.querySelectorAll("[data-art]")) {
      node.setAttribute("aria-pressed", String(item.id === node.dataset.art));
    }
    if (kind === "terrain") {
      effect.value = stockRules[item.id] || "cover";
      terrainName.value = item.name;
    }
    updateActions();
  }
  function updateActions() {
    status.textContent = selected ? selected.name : "请选择素材";
    remove.hidden = !isUpload(selected?.id);
    const available = scene && (editor || kind === "background");
    follow.hidden = !scene || editor || kind !== "background" || !personalTheme(view, scene);
    apply.hidden = !available;
    apply.textContent = editor ? { token: "更换棋子立绘", terrain: "应用到格子", background: "设为全团背景" }[kind] : "仅自己使用";
    apply.disabled = busy || !selected || (kind === "token" && !picker.value);
    for (const node of [remove, follow, upload, choose, cancel, ...tabs.children]) node.disabled = busy;
    label.disabled = busy;
  }
  function renderGallery() {
    const uploaded = items.filter(item => item.kind === kind);
    const stock = Object.entries(stocks[kind]).map(([id, name]) => ({ id, name, kind }));
    const section = (title, array) => el("section", null, el("h4", null, title),
      el("div", { class: "art-grid", "data-kind": kind }, array.map(item =>
        button([el("span", { class: "art-picture" }, thumbnail(view, item)),
          el("span", { class: "art-caption" }, item.id === "pin" ? "头像 / 姓名" : item.name)],
          () => chooseItem(item), { "data-art": item.id, "aria-label": item.name,
            "aria-pressed": String(item.id === selected?.id), title: item.name }))));
    gallery.replaceChildren(...(uploaded.length ? [section(editor ? "本团上传" : "我的上传", uploaded)] : []),
      section("内置素材", stock));
    if (isUpload(selected?.id) && !uploaded.some(x => x.id === selected.id)) selected = null;
    updateActions();
  }
  function activate(next) {
    reset();
    kind = next;
    const preset = editor ? scene?.tactical.theme : personalTheme(view, scene);
    selected = null;
    if (kind === "background" && preset) {
      selected = items.find(x => x.id === preset) ||
        (Object.hasOwn(stocks.background, preset) ? { id: preset, name: stocks.background[preset], kind } : null);
    }
    for (const tab of tabs.children) tab.setAttribute("aria-pressed", String(tab.dataset.kind === kind));
    settings.replaceChildren();
    if (editor && scene && kind === "token") settings.append(field("目标棋子", picker));
    if (editor && scene && kind === "terrain") {
      settings.append(field("格号", at), field("地形名称", terrainName), field("通行规则", effect));
    }
    note.textContent = !scene ? "上传后，本团主持和 AI KP 建图时即可选用。" :
      editor ? "应用到「" + scene.name + "」。玩家只会看到已公开的内容。" :
      kind === "background" ? "个人背景仅在本机这张战棋上生效。上传后，本团主持也可选用。" :
      "上传后，可请本团主持或 AI KP 按素材名称布置战棋。";
    renderGallery();
  }
  function updatePieces() {
    const id = picker.value;
    picker.replaceChildren(...(scene?.tokens || []).map(t => el("option", {
      value: t.id, selected: t.id === id,
    }, t.name + " · " + t.at)));
    if (id && !scene?.tokens.some(t => t.id === id)) picker.value = "";
    if (!picker.options.length) picker.append(el("option", { value: "" }, "地图上还没有棋子"));
  }
  async function run(task) {
    if (busy || !isLive()) return;
    busy = true;
    updateActions();
    try { await task(); }
    catch (e) { if (isLive()) toast(e.message || "请稍后重试", "error"); }
    finally {
      busy = false;
      if (isLive()) updateActions();
    }
  }
  function send() {
    const image = file.files[0], name = label.value.trim();
    if (!image || !name) return toast("请选择图片并填写素材名称", "error");
    return run(async () => {
      const result = await mediaClient.uploadBinary(endpoint + "?kind=" + kind, image, {
        kind: "background", signal, extraHeaders: { "X-Filename": encodeURIComponent(name) },
      });
      if (!isLive()) return;
      if (!items.some(item => item.id === result.id)) items = [...items, result];
      reset();
      renderGallery();
      chooseItem(result);
      gallery.querySelector('[aria-pressed="true"]')?.scrollIntoView({ block: "nearest" });
      toast("已上传到本战役，主持可按名称选用", "ok");
    });
  }
  function discard() {
    const item = selected;
    if (!isUpload(item?.id) || !window.confirm("从本战役移除「" + item.name + "」？")) return;
    return run(async () => {
      await mediaClient.postJson(endpoint + "/" + item.id.slice(5) + "/delete", {}, { signal });
      if (!isLive()) return;
      items = items.filter(x => x.id !== item.id);
      renderGallery();
      toast("已移除素材", "ok");
    });
  }
  function usePersonal(key) {
    try { savePersonalTheme(view, scene, key); }
    catch { return toast("浏览器无法保存个人背景", "error"); }
    modal.close();
    toast(key ? "已设置个人战棋背景" : "已跟随主持的背景", "ok");
  }
  function use() {
    if (!selected || !scene || busy) return;
    const item = selected;
    if (!editor) return usePersonal(item.id);
    const target = { scene: scene.id };
    if (kind === "terrain") {
      if (!at.value.trim() || !terrainName.value.trim()) return toast("请填写格号和地形名称", "error");
      target.terrain = { at: at.value.trim().toUpperCase(), kind: effect.value, name: terrainName.value.trim(), art: item.id };
    } else if (kind === "background") target.theme = item.id;
    else Object.assign(target, { id: picker.value, art: item.id });
    return run(async () => {
      await act(kind === "token" ? "scene.token" : "scene.settings", target);
      if (!isLive()) return;
      modal.close();
      toast("已更新战棋素材", "ok");
    });
  }
  file.addEventListener("change", () => {
    const image = file.files[0];
    if (!image) return;
    if (image.size > 4 * 1024 * 1024 || !["image/png", "image/jpeg", "image/webp"].includes(image.type)) {
      reset();
      return toast("请选择不超过 4 MB 的 PNG、JPEG 或 WebP 静态图片", "error");
    }
    label.value = image.name.replace(/\.[^.]+$/, "").slice(0, 24);
    choose.hidden = true;
    uploadBox.hidden = false;
    label.focus();
    label.select();
  });
  picker.addEventListener("change", updateActions);
  for (const [key, title] of Object.entries(kinds)) {
    tabs.append(button(title, () => activate(key), { "data-kind": key }));
  }
  const modal = openModal({
    title: "战棋素材", wide: true, onClose: () => controller.abort(),
    buildBody(body) {
      body.append(el("div", { class: "art-tools" }, tabs, choose), file, uploadBox,
        el("div", { class: "art-info" }, note,
          el("span", { class: "field-hint" }, "仅限本团 · PNG / JPEG / WebP 静态图 · 每张 4 MB 以内")),
        settings, gallery);
    },
    buildFooter(footer) { footer.append(status, remove, follow, apply); },
  });
  modal.card.classList.add("tac-library");
  updatePieces();
  activate(kind);
  return next => {
    if (!isLive()) return;
    const current = active(next);
    if (!canUploadArt(next) || next.id !== view.id || next.me.id !== view.me.id ||
        hasPerm(next, "map") !== editor || current?.id !== scene?.id) {
      modal.close();
      return;
    }
    const changed = JSON.stringify(current?.tokens) !== JSON.stringify(scene?.tokens);
    view = next;
    scene = current;
    if (changed) { updatePieces(); updateActions(); }
    const list = artList(view), digest = JSON.stringify(list);
    if (digest !== lastCatalog) {
      items = list;
      lastCatalog = digest;
      renderGallery();
    }
  };
}
