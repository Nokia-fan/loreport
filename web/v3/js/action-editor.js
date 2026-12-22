const options = {
  kind: {damage:"伤害", heal:"治疗", control:"控制", buff:"增益", debuff:"减益", cover:"掩护", zone:"持续区域", check:"检定"},
  check: {dnd:"D&D 攻击", save:"D&D 豁免", coc:"CoC 检定", none:"无需命中", manual:"交 KP"},
  origin: {"":"未指定", class:"职业能力", spell:"法术", weapon:"武器", item:"物品", other:"其他"},
  onSave: {"":"交 KP", half:"伤害减半（向下取整）", negate:"免除伤害"},
  "area.shape": {"":"单体", square:"方形 · 左上角起", radius:"半径 · 中心格起"},
  "effect.type": {"":"未指定", attack:"命中", ac:"护甲", save:"豁免", coc:"奖惩骰",
    stasis:"失能且不能移动", immobile:"不能移动", restrained:"束缚", cover:"掩护", web:"蛛网"},
  "effect.until": {rounds:"按轮数", sourceEnd:"来源下回合结束"},
  slot: {action:"动作", bonus:"附赠动作"},
  advantage: {normal:"普通", advantage:"优势", disadvantage:"劣势"},
};
const effectTypes = {
  buff: ["attack", "ac", "save", "coc"], debuff: ["attack", "ac", "save", "coc"],
  control: ["stasis", "immobile", "restrained"], cover: ["cover"], zone: ["web"],
};
const flags = new Set(["manual", "effect.breakOnDamage", "effect.concentration"]);
const numbers = {
  dc: [1, 1, 1000000], "area.size": [1, 1, 12], "effect.rounds": [1, 1, 600],
  "effect.maxSize": [1, 1, 4], "effect.value": [-1000000, 1, 1000000],
  range: [0, "any", 1000000], cost: [1, 1, 1000000], bonus: [-2, 1, 2]};
const textLimits = {
  name: ["动作名", 60], attribute: ["命中修正或技能", 80], formula: ["效果骰式", 120],
  adjustment: ["额外修正", 120], "effect.dice": ["状态骰", 16],
  dcKey: ["来源卡 DC 键", 80], resource: ["资源名称", 80], notes: ["规则说明", 600],
};

function flatten(action, fail) {
  const fields = new Map();
  for (const [key, value] of Object.entries(action)) {
    if (key === "effect" || key === "area") {
      if (!value || typeof value !== "object" || Array.isArray(value)) fail("区域或状态格式有误");
      for (const [part, entry] of Object.entries(value)) fields.set(key + "." + part, entry);
    } else {
      if (key.includes(".")) fail("区域与状态请使用嵌套对象");
      fields.set(key, value);
    }
  }
  return fields;
}

function validate(actions, ruleset) {
  if (!Array.isArray(actions) || actions.length > 80) throw Error("战棋动作应为数组，最多 80 项");
  actions.forEach((a, i) => {
    const fail = msg => { throw Error(`第 ${i + 1} 个动作：${msg}`); };
    if (!a || typeof a !== "object" || Array.isArray(a)) fail("格式有误");
    for (const [key, val] of flatten(a, fail)) {
      if (Object.hasOwn(textLimits, key) && typeof val === "string") {
        const [title, limit] = textLimits[key];
        if ([...val].length > limit || (key !== "notes" && !val.trim())) fail(`${title}应为 1 至 ${limit} 字`);
        if (key !== "notes" && (val.includes(String.fromCharCode(13)) || val.includes(String.fromCharCode(10)))) fail(`${title}不能换行`);
        continue;
      }
      if (Object.hasOwn(options, key) && typeof val === "string" && val && Object.hasOwn(options[key], val)) continue;
      if (flags.has(key) && typeof val === "boolean") continue;
      if (Object.hasOwn(numbers, key) && Number.isFinite(val)) {
        const [min, step, max] = numbers[key];
        if (val >= min && (max == null || val <= max) && (step === "any" || Number.isSafeInteger(val))) continue;
      }
      fail(`无法识别字段或取值「${key}」`);
    }
    if (!a.name) fail("请填写 1 至 60 字的动作名");
    if (!a.kind || !a.check) fail("请指定效果和检定");
    if (ruleset && ["dnd", "save", "coc"].includes(a.check) && ruleset !== (a.check === "save" ? "dnd" : a.check)) {
      fail("检定与所选规则不符，请检查 D&D 或 CoC 选项");
    }
    const self = a.kind === "check";
    if (self && (a.check === "save" || (a.range != null && a.range !== 0))) fail("检定只能选自己，范围填 0，不能使用目标豁免");
    if (self && a.formula && a.check !== "none") fail("个人检定仅普通骰使用效果骰式");
    if (a.adjustment && !["dnd", "save"].includes(a.check)) fail("额外修正只用于 D&D 检定、攻击或豁免");
    if (a.bonus && a.check !== "coc") fail("只有 CoC 检定可用奖惩骰");
    if (a.advantage && a.advantage !== "normal" && !["dnd", "save"].includes(a.check)) fail("只有 D&D 攻击、检定或豁免可用优劣势");
    if (a.dc && a.dcKey) fail("固定 DC 和来源卡 DC 键只填一项");
    if ((a.dc || a.dcKey || a.onSave) && a.check !== "save" && !(self && a.check === "dnd")) fail("DC 仅用于 D&D 检定或豁免");
    if (a.onSave && a.kind !== "damage") fail("只有伤害动作可指定豁免后的伤害");
    if (a.area) {
      if (!a.area.shape || !a.area.size) fail("请指定区域形状和格数");
      if (a.area.shape === "radius" && a.area.size > 8) fail("半径最多 8 格");
      if (a.kind !== "zone" && !(a.kind === "damage" && ["save", "none"].includes(a.check))) fail("区域伤害需选豁免或无需命中");
    }
    if (a.kind === "zone" && (!a.area || a.check !== "save" || a.effect?.type !== "web")) fail("蛛网需要区域、D&D 豁免和蛛网状态");
    if (a.effect) {
      const {type, value, rounds, dice} = a.effect;
      if (!effectTypes[a.kind]?.includes(type)) fail("状态类型与效果不符");
      if (!rounds) fail("请填写持续轮数（1 至 600）");
      if (value != null && !["buff", "debuff", "cover"].includes(a.kind)) fail("该状态不接受数值修正");
      if (ruleset && ["buff", "debuff"].includes(a.kind) && ruleset !== (type === "coc" ? "coc" : "dnd")) {
        fail("CoC 使用奖惩骰，D&D 使用命中、护甲或豁免修正");
      }
      if (dice) {
        if (!["attack", "save"].includes(type) || value != null) fail("仅命中或豁免可填状态骰，和状态数值二选一");
        const term = /^([+-]?)([0-9]{0,2})d([0-9]{1,5})$/i.exec(dice);
        if (!term || +(term[2] || 1) < 1 || +term[2] > 20 || +term[3] < 2 || +term[3] > 10000 ||
            (term[1] === "-") !== (a.kind === "debuff")) fail("状态骰限一项，1 至 20 颗、2 至 10000 面。增益如 1d4，减益如 -1d4");
      }
      if (!dice && a.kind === "buff" && !(value > 0)) fail("增益请填正数");
      if (!dice && a.kind === "debuff" && !(value < 0)) fail("减益请填负数");
      if (type === "coc" && Math.abs(value) > 2) fail("奖惩骰最多 2 个");
      if (type === "cover" && ![2, 5].includes(value)) fail("掩护加值请填 2 或 5");
    }
  });
  return actions;
}

export function decodeActions(archive) {
  if (!archive || !Object.hasOwn(archive, "战棋动作")) return [];
  const raw = archive["战棋动作"];
  let actions;
  try {
    if (typeof raw !== "string") throw Error();
    actions = JSON.parse(raw);
  } catch {
    throw Error("「战棋动作」需要有效的 JSON 数组");
  }
  return validate(actions);
}

function node(tag, text) {
  const el = document.createElement(tag);
  if (text != null) el.textContent = text;
  return el;
}

let nextList = 0;

export function createActionEditor(config = {}) {
  const {actions = [], onChange} = config;
  validate(actions);
  const el = node("div");
  el.className = "action-editor";
  const list = node("datalist");
  list.id = "action-stats-" + ++nextList;
  function refreshStats() {
    list.replaceChildren(...Object.keys((typeof config.core === "function" ? config.core() : config.core) || {}).map(key => new Option(key, key)));
  }
  refreshStats();
  const add = node("button", "＋ 添加动作");
  add.type = "button";
  el.append(node("small", "范围按地图单位填写，0 仅限自己。规则不全时交 KP 裁定。"), list, add);
  const rows = new Map();
  function append(action) {
    const row = node("div");
    row.className = "action-editor-row";
    const controls = new Map();
    const original = flatten(action);
    rows.set(row, {controls, original});
    let host = row;
    function field(key, title, hint = "") {
      const choices = options[key];
      const input = node(choices ? "select" : key === "notes" ? "textarea" : "input");
      const label = node("label", title);
      input.setAttribute("aria-label", title);
      if (choices) {
        for (const [value, text] of Object.entries(choices)) input.add(new Option(text, value));
      } else if (numbers[key]) {
        input.type = "number";
        const [min, step, max] = numbers[key];
        input.min = min;
        input.step = step;
        if (max != null) input.max = max;
      } else if (flags.has(key)) {
        input.type = "checkbox";
        input.checked = !!original.get(key);
      } else if (["attribute", "resource", "dcKey"].includes(key)) {
        input.setAttribute("list", list.id);
        input.addEventListener("focus", refreshStats);
      }
      if (key === "notes") { input.rows = 2; label.className = "action-editor-notes"; }
      if (hint) input.placeholder = hint;
      if (!flags.has(key) && original.has(key)) input.value = original.get(key);
      controls.set(key, input);
      label.append(input);
      host.append(label);
      return input;
    }
    const name = field("name", "动作名", "必填，最多 60 字");
    const kind = field("kind", "效果");
    field("slot", "时机");
    const check = field("check", "检定");
    const attribute = field("attribute", "命中修正或技能", "卡上数值名");
    field("formula", "效果骰式", "如 1d8+3");
    const range = field("range", "范围", "地图单位");
    field("resource", "消耗资源", "卡上数值名");
    field("cost", "消耗量", "正整数");
    field("advantage", "D&D 优劣势");
    field("adjustment", "额外修正", "如 1d4+2-1d6");
    const guide = node("small");
    row.append(guide);
    field("bonus", "CoC 奖惩骰", "−2 至 2");
    const advanced = node("details");
    advanced.className = "action-editor-advanced";
    host = node("div");
    const summary = node("summary", "来源、豁免、区域与持续效果");
    advanced.append(summary, host);
    row.append(advanced);
    field("origin", "动作来源");
    field("dc", "固定 DC", "与 DC 键二选一");
    field("dcKey", "来源卡 DC 键", "如法术豁免 DC");
    field("onSave", "豁免成功时");
    const shape = field("area.shape", "作用区域");
    const size = field("area.size", "区域格数");
    const type = field("effect.type", "状态类型");
    const value = field("effect.value", "状态数值");
    field("effect.dice", "状态骰", "增益 1d4，减益 -1d4");
    field("effect.rounds", "持续轮数", "1 至 600");
    field("effect.until", "失效时机");
    field("effect.maxSize", "最大体型", "1 至 4");
    field("effect.breakOnDamage", "受伤解除");
    field("effect.concentration", "需要专注");
    const hint = node("small");
    host.append(hint);
    host = row;
    function show(key, visible) {
      controls.get(key).parentElement.hidden = !visible;
    }
    function syncFields(event) {
      if (event?.target === kind && kind.value === "zone") check.value = "save";
      const self = kind.value === "check";
      if (self && check.value === "save") check.value = "dnd";
      for (const option of check.options) {
        option.hidden = self && option.value === "save";
        option.text = self && option.value === "dnd" ? "D&D 检定" :
          self && option.value === "none" ? "普通骰" : options.check[option.value];
      }
      if (self) range.value = "0";
      range.readOnly = self;
      const dndCheck = self && check.value === "dnd";
      const save = check.value === "save";
      const zone = kind.value === "zone";
      const area = zone || (kind.value === "damage" && (save || check.value === "none"));
      const types = effectTypes[kind.value] || [];
      if (event?.target === kind) {
        if (!types.includes(type.value)) type.value = types.length === 1 ? types[0] : "";
      }
      if (event && (save || types.length) && [kind, check].includes(event.target)) advanced.open = true;
      const title = save ? "目标豁免加值键" : "命中修正或技能";
      attribute.parentElement.firstChild.textContent = title;
      attribute.setAttribute("aria-label", title);
      attribute.placeholder = save ? "如敏捷豁免" : "卡上数值名";
      show("advantage", check.value === "dnd" || save);
      show("bonus", check.value === "coc");
      show("formula", !self || check.value === "none");
      show("adjustment", check.value === "dnd" || save);
      guide.textContent = check.value === "dnd" || save ?
        "系统投 d20 并读取卡上加值，额外修正只加一次。请核对优势和法术是否生效。" +
        (dndCheck ? "可展开填写 DC，留空只报点数。" : "") :
        self && check.value === "none" ? "在效果骰式中填写普通骰。检定只选自己，不改变生命值。" : "";
      guide.hidden = !guide.textContent;
      show("dc", save || dndCheck);
      show("dcKey", save || dndCheck);
      show("onSave", save && kind.value === "damage");
      show("area.shape", area);
      show("area.size", area && shape.value);
      size.placeholder = shape.value === "radius" ? "半径 1 至 8" : "边长 1 至 12";
      for (const option of type.options) option.hidden = !!option.value && !types.includes(option.value);
      show("effect.type", types.length);
      const active = types.includes(type.value);
      for (const key of ["rounds", "until", "maxSize", "breakOnDamage", "concentration"]) show("effect." + key, active);
      show("effect.value", active && ["buff", "debuff", "cover"].includes(kind.value));
      const dice = active && ["attack", "save"].includes(type.value);
      show("effect.dice", dice);
      value.placeholder = kind.value === "cover" ? "2 或 5" : kind.value === "debuff" ? "负整数" : "正整数";
      hint.textContent = dice ? "状态数值与状态骰二选一。同名状态不叠加。" : zone ? "蛛网为困难地形。进入或回合开始时豁免。" :
        kind.value === "cover" ? "掩护加值计入 AC 和敏捷豁免。" :
        save ? "固定 DC 与来源卡 DC 键二选一，豁免加值取自目标卡。" : "";
      hint.hidden = !hint.textContent;
    }
    syncFields();
    for (const input of [kind, check, shape, type]) input.addEventListener("input", syncFields);
    field("notes", "规则说明", "规则出处、持续时间或特殊条件，最多 600 字");
    field("manual", "总是交 KP");
    const remove = node("button", "移除动作");
    remove.type = "button";
    remove.onclick = () => {
      if (name.value.trim() && !window.confirm("移除此动作？保存角色卡或模板后生效。")) return;
      rows.delete(row);
      row.remove();
      add.disabled = false;
      onChange?.();
    };
    row.append(remove);
    el.insertBefore(row, add);
    add.disabled = rows.size >= 80;
    return name;
  }
  actions.forEach(append);
  add.onclick = () => {
    const ruleset = config.ruleset ?? "dnd";
    const name = append({kind:"damage", check:["dnd", "coc"].includes(ruleset) ? ruleset : "manual"});
    name.focus();
    onChange?.();
  };
  el.addEventListener("input", () => onChange?.());
  function read() {
    return validate([...rows.values()].map(({controls, original}, index) => {
      const item = {};
      for (const [key, input] of controls) {
        if (input.parentElement.hidden) {
          if ((key === "bonus" && original.get(key) === 0) || (key === "advantage" && original.get(key) === "normal")) {
            item[key] = original.get(key);
          }
          continue;
        }
        if (!input.validity.valid) throw Error(`第 ${index + 1} 个动作：请检查${input.parentElement.firstChild.textContent}`);
        let val;
        if (flags.has(key)) {
          if (!input.checked && !original.has(key)) continue;
          val = input.checked;
        } else {
          if (!input.value.trim() && !(key === "notes" && original.has(key))) continue;
          if (!original.has(key) && ["slot", "advantage", "effect.until"].includes(key) && input.selectedIndex === 0) continue;
          val = numbers[key] ? input.valueAsNumber : input.value;
        }
        const [group, part] = key.split(".");
        if (part) (item[group] ??= {})[part] = val;
        else item[key] = val;
      }
      return item;
    }), config.ruleset);
  }
  return {el, read};
}
