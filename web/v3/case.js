import { action, el, glyph, iconAction, model as miniature, sheet } from "./ui.js";
import { createDie } from "./die.js";

const clues = [
  {
    id: "photo",
    title: "照片墙",
    stat: "观察",
    bonus: 4,
    dc: 12,
    intro: "三张外景照用红线相连。你想起，自己只拍过其中两张。",
    yes: "第三张照片里，有人正对着门外的你微笑。门上的毛玻璃，竟把他的笑容映在了室内。",
    no: "照片被灯烤得卷了边。背后只剩半行铅笔字：「别相信玻璃里……」",
  },
  {
    id: "clock",
    title: "壁钟",
    stat: "聆听",
    bonus: 3,
    dc: 11,
    intro: "你屏住呼吸，试着从雨声中分辨钟摆的节奏。",
    yes: "有两只钟在走。一只在墙上，另一只在窗外，它总比屋里慢半拍。",
    no: "一声惊雷盖过了秒针。雷声过后，窗外又响起了一次微弱的回声。",
  },
  {
    id: "cat",
    title: "黑猫",
    stat: "安抚",
    bonus: 5,
    dc: 13,
    intro: "黑猫弓起背，瞪着窗户。你伸出手，试着把它引到怀里。",
    yes: "它终于跳了下来。只有窗玻璃上那只猫还蹲在原地，隔了一会儿，才学着它的样子跳下去。",
    no: "黑猫一跃而起，消失在桌子底下。窗上的倒影里，尾巴还在轻轻摇晃。",
  },
];

const endings = {
  door: [
    "第四张照片",
    "门外空无一人。你回身时，照片墙上多了一张新相片。相片里，你站在门外，正朝里面的自己挥手。",
  ],
  still: [
    "雨停之前",
    "你一声不响地坐着。那东西也静静地站着。天亮时，门口只剩一行湿漉漉的脚印，从门垫一直通往窗玻璃。",
  ],
  glass: [
    "慢半拍的访客",
    "你猛地合上窗帘。门外传来一声玻璃碎响。红电话再次响起，这回听筒里只有黑猫心满意足的呼噜声。",
  ],
};

function effects() {
  let ctx;
  let enabled = false;
  function play(kind) {
    if (!enabled) return;
    const notes =
      kind === "call" ? [760, 950, 760, 950, 760, 950] : kind === "die" ? [308, 196, 254, 150] : [588, 784];
    for (const [i, frequency] of notes.entries()) {
      const osc = ctx.createOscillator();
      const amp = ctx.createGain();
      const t = ctx.currentTime + i * (kind === "die" ? 0.16 : 0.087);
      osc.frequency.value = frequency;
      osc.type = kind === "die" ? "triangle" : "sine";
      amp.gain.setValueAtTime(0.0001, t);
      amp.gain.exponentialRampToValueAtTime(0.065, t + 0.005);
      amp.gain.exponentialRampToValueAtTime(0.0001, t + 0.19);
      osc.connect(amp).connect(ctx.destination);
      osc.start(t);
      osc.stop(t + 0.2);
    }
  }
  const toggle = action(
    "音效关",
    async () => {
      if (!enabled) {
        try {
          ctx ??= new AudioContext();
          await ctx.resume();
        } catch {
          toggle.textContent = "无可用音频";
          toggle.disabled = true;
          return;
        }
      }
      enabled = !enabled;
      toggle.replaceChildren(glyph(enabled ? "sound" : "mute"), enabled ? "音效开" : "音效关");
      toggle.setAttribute("aria-pressed", String(enabled));
      play("key");
    },
    "quiet",
    "mute",
  );
  toggle.setAttribute("aria-pressed", "false");
  return { toggle, play, close: () => ctx?.close() };
}

function diceTray(clue, sound, onResult) {
  const { dialog, area } = sheet(clue ? clue.title : "自由掷骰", "dice-tray");
  const canvas = el("canvas", { "aria-hidden": "true" });
  const die = createDie(canvas);
  const outcome = el("div", { class: "outcome", role: "status" });
  const throwButton = action("掷骰", roll, "solid", "die");
  const dieButton = el(
    "button",
    { type: "button", class: "throw", "aria-label": "抛出二十面骰", onClick: roll },
    canvas,
  );
  const details = el("p", { class: "tray-intro" }, clue ? clue.intro : "试着掷一枚二十面骰。结果仅在这里显示。");
  const numbers = clue ? clue.stat + "   1d20 + " + clue.bonus + "   /   难度 " + clue.dc : "1d20";
  const controls = el("div", { class: "tray-actions" }, throwButton);
  area.append(details, dieButton, el("div", { class: "roll-caption" }, numbers), outcome, controls);
  let done = false;
  function roll() {
    if (done || throwButton.disabled) return;
    throwButton.disabled = dieButton.disabled = true;
    const value = Math.floor(Math.random() * 20) + 1;
    outcome.replaceChildren();
    sound.play("die");
    die.roll(value, () => {
      if (!dialog.open) return;
      if (!clue) {
        outcome.textContent = "掷出了 " + value + " 点";
        throwButton.disabled = dieButton.disabled = false;
        throwButton.lastChild.textContent = "再掷一次";
        throwButton.focus({ preventScroll: true });
        return;
      }
      done = true;
      const sum = value + clue.bonus;
      const passed = sum >= clue.dc;
      const note = passed ? clue.yes : clue.no;
      const result = value + " + " + clue.bonus + " = " + sum + "  ·  " + (passed ? "成功" : "失败");
      outcome.append(el("strong", null, result), el("p", null, note));
      details.hidden = true;
      dialog.classList.add("settled");
      const next = action("记入手册", () => dialog.close(), "solid", "book");
      controls.replaceChildren(next);
      dialog.addEventListener("close", () => onResult({ result, note, passed }), { once: true });
      next.focus();
    });
  }
  dialog.addEventListener("close", () => die.stop(), { once: true });
  dialog.showModal();
  throwButton.focus({ preventScroll: true });
}

export function playCase(root, login) {
  const sound = effects();
  let answered = false;
  let callHeard = false;
  let ending;
  const notes = new Map();
  const story = el("section", { class: "case-script", "aria-label": "单人试玩" });
  const still = miniature("coc", { featured: true, alt: "一间微缩侦探社，桌上放着红色拨盘电话，黑猫守在窗边" });
  const model = el("div", { class: "model", role: "group", "aria-label": "调查侦探社" }, still);
  const office = el("div", { class: "model-stage" }, model);
  const inventory = el("div", { class: "inventory" });
  const progress = el("span", { class: "evidence-count", "aria-live": "polite" });
  const reset = action(
    "重来",
    () => {
      answered = false;
      callHeard = false;
      ending = null;
      notes.clear();
      refresh(true);
    },
    "quiet",
    "restart",
  );
  const board = el(
    "article",
    { class: "mystery" },
    el("div", { class: "live-case" }, story, office),
    el(
      "footer",
      { class: "case-foot" },
      el("div", { class: "ledger" }, glyph("book", 21), el("strong", null, "调查手册"), progress, inventory),
      el(
        "div",
        { class: "case-extra" },
        reset,
        sound.toggle,
        el("a", { class: "exit-case", href: "#" }, glyph("back", 17), "退出试玩"),
      ),
    ),
  );
  root.replaceChildren(board);

  function answer() {
    if (ending) return;
    if (!answered) {
      answered = true;
      if (notes.size < clues.length) {
        callHeard = true;
      }
      sound.play("call");
      refresh(true);
    } else {
      const { dialog, area } = sheet("通话记录");
      area.append(el("p", null, call), el("p", null, "你又喂了一声，电话已经断了。"));
      dialog.showModal();
    }
  }
  const call = "“三分钟后，有人会敲门。别让它进来。”";
  const phone = iconAction("接起电话", "phone", answer);
  phone.className = "hotspot phone-spot";
  model.append(phone);
  const pins = new Map();
  function examine(clue) {
    const memo = notes.get(clue.id);
    if (memo) {
      const { dialog, area } = sheet(clue.title + " · 调查手册");
      area.append(el("small", null, memo.result), el("p", null, memo.note));
      dialog.showModal();
    } else {
      diceTray(clue, sound, (result) => {
        if (!board.isConnected) return;
        notes.set(clue.id, result);
        refresh(true);
      });
    }
  }
  for (const clue of clues) {
    const pin = el(
      "button",
      {
        type: "button",
        class: "hotspot " + clue.id + "-spot",
        "aria-label": "调查" + clue.title,
        onClick: () => examine(clue),
      },
      el("span", { class: "lens" }),
      el("span", { class: "hot-label" }, clue.title),
    );
    const item = action(clue.title, () => examine(clue), "clue", clue.id);
    pins.set(clue.id, { pin, item });
    model.append(pin);
    inventory.append(item);
  }
  function conclude(choice) {
    ending = choice;
    sound.play("key");
    refresh(true);
  }
  function refresh(focus) {
    const count = notes.size;
    const arrived = answered && count === clues.length && callHeard;
    const waitingForCallAck = answered && count === clues.length && !callHeard;
    const intro = !answered && count === 0;
    const solved = [...notes.values()].filter((note) => note.passed).length;
    progress.textContent = count + " / " + clues.length;
    phone.hidden = Boolean(ending);
    phone.setAttribute("aria-label", answered ? "回听电话" : "接听桌上的红电话");
    phone.title = phone.getAttribute("aria-label");
    phone.classList.toggle("silent", answered);
    reset.hidden = intro;
    for (const [id, { pin, item }] of pins) {
      const checked = notes.has(id);
      pin.hidden = Boolean(ending);
      pin.classList.toggle("found", checked);
      item.classList.toggle("found", checked);
      item.title = checked ? "回看调查结果" : "调查这件物品";
    }
    let title, first, second;
    const options = el("div", { class: "story-actions" });
    const lead = el("div", { class: "case-meta" });
    if (ending) {
      [title, first] = endings[ending];
      lead.append(glyph("book"), "结局 0" + (Object.keys(endings).indexOf(ending) + 1) + " / 03");
      second = "调查结束。你找到了 " + count + " 条线索，成功通过 " + solved + " 次检定。";
      options.append(
        action("再玩一次", () => reset.click(), "solid", "restart"),
        action("登录开团", login, "outline", "enter"),
      );
    } else if (waitingForCallAck) {
      title = "熟悉的声音";
      lead.append(glyph("clock"), "00:03  /  接通电话");
      first = call + "听筒里传来的，竟是你自己的声音。";
      second = "话音刚落，窗外的雨声忽然停了。你调查过屋内每一处角落——三分钟，已经到了。";
      options.append(
        action(
          "听听门外的动静",
          () => {
            callHeard = true;
            sound.play("key");
            refresh(true);
          },
          "solid",
          "arrow",
        ),
      );
    } else if (arrived) {
      title = "门外有人";
      first = "咚，咚，咚。你问了一声“谁？”门外也跟着问了一声“谁？”";
      second = solved ? "黑猫死死盯着玻璃。你还有最后一次选择。" : "房间又静了下来。你得做个决定。";
      lead.append(glyph("clock"), "00:03  /  最后一步");
      if (solved) options.append(action("拉上窗帘", () => conclude("glass"), "solid"));
      options.append(
        action("保持安静", () => conclude("still"), solved ? "outline" : "solid"),
        action("去开门", () => conclude("door"), "outline"),
      );
    } else if (answered) {
      title = count === 0 ? "熟悉的声音" : count === 1 ? "又过了一分钟" : "最后一分钟";
      lead.append(glyph("clock"), "00:0" + count + "  /  调查中");
      first = count
        ? "离敲门声响起还有 " + (3 - count) + " 分钟。每调查一处，时间就过去一分钟。"
        : call + "听筒里传来的，竟是你自己的声音。";
      second = "选一件物品，掷骰调查。你找到的线索会记入手册。";
      for (const clue of clues)
        if (!notes.has(clue.id)) options.append(action(clue.title, () => examine(clue), "outline", clue.id));
    } else {
      title = "午夜来电";
      lead.append(
        el("span", { class: "sample-label" }, glyph("mask", 20), "单人试玩"),
        el("span", null, "悬疑"),
        el("span", { class: "meta-dot" }),
        el("span", null, "约 2 分钟"),
      );
      first = "零点整，侦探社里的红电话响了。";
      second = "可你明明记得，三天前，是你亲手剪断了电话线。";
      const pickUp = action("接起电话", answer, "receiver", "phone");
      pickUp.append(glyph("arrow", 21));
      options.append(
        pickUp,
        action("试掷骰子", () => diceTray(null, sound), "outline", "die"),
      );
    }
    const heading = el("h1", { tabindex: "-1", class: answered || ending ? "scene-title" : "case-title" }, title);
    if (!answered)
      heading.append(el("span", { class: "ringing", "aria-hidden": "true" }, el("i"), el("i"), el("i")));
    const lines = el("div", { class: "case-lines" }, el("p", null, first), el("p", null, second));
    story.replaceChildren(lead, heading, lines, options);
    if (!answered) story.append(el("div", { class: "hint" }, glyph("look", 16), "也可以直接点选场景中的物件"));
    if (focus) heading.focus({ preventScroll: true });
  }
  refresh(false);
  return () => {
    sound.close();
  };
}
