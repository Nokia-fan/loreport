// Per-mounted-room state only. No private file data goes into the room DOM or storage.
const categories = { story: "剧情", world: "世界观", npc: "NPC", rules: "规则", chapter: "章节", other: "其他" };
const MiB = 1024 * 1024;
const pageSize = 4000;

function node(tag, text, test) {
  const item = document.createElement(tag);
  if (text) item.textContent = text;
  if (test) item.dataset.testid = "library-" + test;
  return item;
}

function action(text, test, handler) {
  const button = node("button", text, test);
  button.type = "button";
  button.addEventListener("click", handler);
  return button;
}

function row(...items) {
  const line = node("div");
  line.className = "library-row";
  line.append(...items);
  return line;
}

export function createLibraryEntry(className) {
  let key, roomId, roomName, active;
  const button = action("战役资料库", "open", () => {
    if (key && !active?.open) {
      active = openLibrary(roomId, roomName);
      active.addEventListener("close", event => {
        if (active === event.target) active = null;
      }, { once: true });
    }
  });
  button.className = className;
  function destroy() {
    key = roomId = roomName = null;
    active?.close();
    active = null;
  }
  return {
    button, destroy,
    sync(view, seat) {
      const allowed = seat?.kind === "human" && (seat.role === "kp" ||
        (seat.role === "assistant" && seat.permissions?.includes("modules")));
      const next = allowed && view.kind === "campaign" && !view.archived && !view.siteArchived
        ? JSON.stringify([view.id, seat.id]) : null;
      if (key !== next) destroy();
      key = next;
      roomId = view.id;
      roomName = view.name;
      const label = view.library?.count ? `战役资料库（${view.library.count}）` : "战役资料库";
      if (button.textContent !== label) button.textContent = label;
      return key;
    },
  };
}

function readBase64(file) {
  return new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.onload = () => resolve(reader.result.split(",")[1]);
    reader.onerror = () => reject(new Error("无法读取 " + file.name));
    reader.readAsDataURL(file);
  });
}

async function prepareUpload(files, zip) {
  if (files.length > 256 || files.reduce((total, file) => total + file.size, 0) > 6 * MiB) {
    throw new Error("每批最多 256 个文件，上传总量不能超过 6 MiB。");
  }
  if (zip) return { zip: await readBase64(files[0]) };
  const paths = files.map(file => file.webkitRelativePath || file.name);
  for (const [i, path] of paths.entries()) {
    const parts = path.split("/");
    if (!/\.(md|txt|json|ya?ml|csv)$/i.test(path) || parts.some(name => name.startsWith(".")) ||
        parts.length > 16 || Array.from(path).length > 240 || files[i].size > MiB) {
      throw new Error("文件格式、路径或大小不符合导入要求：" + path);
    }
  }
  return { files: await Promise.all(files.map(async (file, i) => ({
    path: paths[i], base64: await readBase64(file),
  }))) };
}

function openLibrary(roomId, roomName) {
  const url = "/api/rooms/" + encodeURIComponent(roomId) + "/library";
  const controller = new AbortController();
  const dialog = node("dialog", null, "dialog");
  dialog.className = "campaign-library";
  dialog.setAttribute("aria-label", "战役资料库");
  dialog.addEventListener("close", () => {
    controller.abort();
    dialog.remove();
    dialog.replaceChildren();
  }, { once: true });
  const status = node("div", "", "status");
  status.setAttribute("role", "status");
  const content = node("div");
  const count = node("small");
  const listing = node("div", "", "list");
  const reader = node("section");
  const search = node("input", null, "search");
  search.type = "search";
  search.placeholder = "全文搜索，按原文匹配";
  search.setAttribute("aria-label", "全文搜索");
  let inventory, selected, busy = false;

  async function request(path = "", data) {
    controller.signal.throwIfAborted();
    const res = await fetch(url + path, {
      signal: controller.signal, cache: "no-store", mode: "same-origin",
      ...(data && { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(data) }),
    });
    if ([401, 403].includes(res.status)) dialog.close();
    const result = await res.json();
    if (!res.ok) throw new Error(result.error || "请求失败，请刷新后重试。");
    if (path === "/query" && result.version !== inventory.version) {
      throw new Error("资料库已更新，请刷新后重试。");
    }
    return result;
  }

  async function run(job) {
    if (busy || !dialog.open) return;
    busy = content.inert = true;
    status.textContent = "处理中…";
    status.classList.remove("failed");
    try {
      status.textContent = await job() || "";
    } catch (err) {
      status.classList.add("failed");
      status.textContent = err.message || "操作失败，请稍后再试。";
    } finally {
      busy = content.inert = false;
    }
  }

  function showTree() {
    listing.replaceChildren();
    search.value = "";
    const folders = new Map();
    for (const file of inventory.files) {
      const parts = file.path.split("/");
      const name = parts.pop();
      let prefix = "", parent = listing;
      for (const part of parts) {
        prefix += part + "/";
        if (!folders.has(prefix)) {
          const folder = node("details");
          folder.open = true;
          folder.append(node("summary", part));
          parent.append(folder);
          folders.set(prefix, folder);
        }
        parent = folders.get(prefix);
      }
      const button = action(name, "file", () => run(() => read(file.id)));
      button.title = file.path;
      button.setAttribute("aria-pressed", String(selected === file.id));
      button.dataset.file = file.id;
      button.append(node("small", [categories[file.kind], file.pinned && "置顶", file.current && "当前章节"].filter(Boolean).join(" · ")));
      parent.append(button);
    }
    if (!inventory.files.length) listing.append(node("p", "资料库为空。导入文件夹或 ZIP 后，原目录结构会保留在这里。"));
  }

  function display(data, keepReader = false) {
    inventory = data;
    count.textContent = data.files.length + " 份 · " + (data.bytes / MiB).toFixed(2) + " MiB";
    if (!keepReader) {
      selected = null;
      reader.replaceChildren(node("p", "选择文件查看正文、编辑摘要或设置当前章节。"));
    }
    showTree();
  }

  async function find(q, offset = 0) {
    if (!q) return showTree();
    if (Array.from(q).length > 100) throw new Error("搜索词最多 100 字。");
    const result = await request("/query", { op: "search", q, offset });
    listing.replaceChildren(action("返回目录", "tree", showTree));
    for (const hit of result.items) {
      const button = action(hit.path, "hit", () => run(() => read(hit.id, Math.max(0, hit.offset - 100))));
      button.append(node("small", hit.snippet));
      listing.append(button);
    }
    if (!result.items.length) listing.append(node("p", "没有找到匹配的资料。"));
    if (result.next != null) listing.append(action("更多结果", "more", () => run(() => find(q, result.next))));
    listing.scrollTop = 0;
  }

  async function read(id, offset = 0, history = []) {
    const file = inventory.files.find(item => item.id === id);
    if (!file) throw new Error("文件列表已变化，请刷新。");
    const page = await request("/query", { op: "read", id, offset, limit: pageSize });
    const text = node("pre", page.text, "text");
    text.tabIndex = 0;
    // Multibyte pages may be shortened by the response byte budget.
    // A jump from search has no page history. Use a conservative overlap so
    // even a page of four-byte characters can reach the current position.
    const previous = history.at(-1) ?? Math.max(0, page.offset - 2000);
    const prev = action("上一页", "prev", () => run(() => read(id, previous, history.slice(0, -1))));
    const next = action("下一页", "next", () => run(() => read(id, page.next, [...history, page.offset])));
    prev.disabled = !page.offset;
    next.disabled = page.next == null;
    const range = page.chars ? (page.offset + 1) + "–" + (page.next ?? page.chars) + " / " + page.chars + " 字" : "空文件";
    if (selected !== id) {
      selected = id;
      reader.replaceChildren(node("strong", page.path), node("div"), metadata(file));
      for (const button of listing.querySelectorAll("[data-file]")) {
        button.setAttribute("aria-pressed", String(button.dataset.file === id));
      }
    }
    reader.children[1].replaceChildren(text, row(prev, node("small", range), next));
    reader.scrollTop = 0;
    if (matchMedia("(max-width: 680px)").matches) reader.scrollIntoView({ block: "start" });
  }

  function metadata(file) {
    const panel = node("div");
    const kind = node("select", null, "kind");
    kind.setAttribute("aria-label", "资料分类");
    for (const [key, label] of Object.entries(categories)) kind.add(new Option(label, key));
    kind.value = file.kind;
    const summary = node("textarea", null, "summary");
    summary.value = file.summary;
    summary.rows = 3;
    summary.placeholder = "手写摘要，最多 300 字";
    summary.setAttribute("aria-label", "手写摘要");
    function toggle(name, label) {
      const box = node("input", null, name);
      box.type = "checkbox";
      box.checked = file[name];
      const wrapper = node("label");
      wrapper.append(box, label);
      return wrapper;
    }
    const pin = toggle("pinned", "置顶（最多 4 份）");
    const chapter = toggle("current", "设为当前章节（替换原章节）");
    const save = action("保存设置", "save", () => run(async () => {
      if (Array.from(summary.value).length > 300) throw new Error("摘要不能超过 300 字。");
      const pinned = pin.firstChild.checked;
      if (pinned && inventory.files.filter(item => item.id !== file.id && item.pinned).length >= 4) {
        throw new Error("最多置顶 4 份，请先取消其他文件的置顶。");
      }
      const data = await request("/update", {
        version: inventory.version, id: file.id, kind: kind.value,
        summary: summary.value, pinned, current: chapter.firstChild.checked,
      });
      display(data, true);
      panel.replaceWith(metadata(data.files.find(item => item.id === file.id)));
      return "设置已保存";
    }));
    const remove = action("删除文件", "delete", () => {
      if (!confirm("确定删除「" + file.path + "」及其摘要？删除后无法恢复。")) return;
      run(async () => {
        display(await request("/delete", { version: inventory.version, id: file.id }));
        return "文件已删除";
      });
    });
    panel.append(row(kind, pin, chapter), summary, row(save, remove));
    return panel;
  }

  function upload(zip) {
    const input = node("input", null, zip ? "zip" : "folder");
    input.type = "file";
    input.hidden = true;
    if (zip) input.accept = ".zip";
    else {
      input.multiple = true;
      input.setAttribute("webkitdirectory", "");
    }
    input.addEventListener("change", () => {
      const files = Array.from(input.files);
      input.value = "";
      if (!files.length) return;
      run(async () => {
        const payload = await prepareUpload(files, zip);
        display(await request("/import", { version: inventory.version, ...payload }));
        return "导入完成";
      });
    });
    return [action(zip ? "导入 ZIP" : "导入文件夹", zip ? "pick-zip" : "pick-folder", () => input.click()), input];
  }

  const reload = () => run(async () => {
    display(await request());
    if (!content.isConnected) dialog.append(content);
  });
  const bar = row(node("strong", "战役资料库 · " + roomName), count, action("刷新", "refresh", reload),
    action("关闭", "close", () => dialog.close()));
  const help = node("details");
  help.append(node("summary", "仅导入可信文本，请勿上传密钥或私人凭据。查看限制"),
    node("p", "支持 UTF-8 的 MD、TXT、JSON、YAML、YML、CSV。每批限 6 MiB，每份限 1 MiB，每场战役最多 256 份、解压后合计 12 MiB。路径最长 240 字、最多 16 层。请移除隐藏项和链接，同路径文件需先删除再导入。"),
    node("p", "只接受未加密的普通 ZIP。含目录最多 512 项，文件名请用 UTF-8。置顶文件和当前章节会随任务提供开头 512 字，AI 可继续按需查阅。"));
  const submit = () => run(() => find(search.value));
  search.addEventListener("keydown", e => {
    if (e.key === "Enter" && !e.isComposing) {
      e.preventDefault();
      submit();
    }
  });
  const sidebar = node("div");
  sidebar.append(row(search, action("搜索", "submit", submit)), listing);
  const split = node("div");
  split.className = "library-split";
  split.append(sidebar, reader);
  content.append(row(...upload(false), ...upload(true)),
    node("small", "本战役的主持和获授模组权限的副主持（含 AI）可查阅。玩家不可见。"),
    help, split);
  dialog.append(bar, status);
  document.body.append(dialog);
  dialog.showModal();
  reload();
  return dialog;
}
