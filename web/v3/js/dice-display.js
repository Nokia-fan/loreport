// Convert the seat's private request and matching server record to drawing data.
// The equation and faces are explanatory. The total always comes from the record.
const limit = 12;
const signed = n => (n > 0 ? "+" : "") + n;
const digit = (part, value) => ({
  sides: 10, digit: part, face: value == null ? null : value || 10,
  color: part === "tens" ? "jade" : "bone",
});

export function describeRoll(req) {
  const multi = req.advantage && req.advantage !== "normal";
  const notation = multi ? "1d20" + (req.advantage === "advantage" ? "优势" : "劣势") + (req.extra || "")
    : req.expression;
  if (req.bonus) return notation + " · " + (req.bonus > 0 ? "奖励" : "惩罚") + Math.abs(req.bonus) + " 骰";
  return notation + (req.modifier ? signed(req.modifier) : "");
}

export function diceDisplay(req, record = null) {
  const dice = [], terms = [];
  function addFace(sides, value, color, select) {
    if (sides === 100) {
      dice.push(digit("tens", value == null ? null : Math.floor(value % 100 / 10)),
                digit("ones", value == null ? null : value % 10));
    } else {
      dice.push({ sides, value, face: value ?? null, color, ...select });
    }
  }
  if (typeof req.bonus === "number") {
    const detail = record?.detail[0], count = 1 + Math.abs(req.bonus);
    const chosen = detail?.candidates.indexOf(record.total);
    for (let i = 0; i < count; i++) {
      dice.push({ ...digit("tens", detail?.tens[i]), keep: count > 1 && i === chosen,
        discard: count > 1 && i !== chosen });
    }
    dice.push(digit("ones", detail?.ones));
    if (detail) terms.push("十位 " + detail.tens.map(x => x + "0").join(" / ") + " · 个位 " + detail.ones);
  } else if (!record) {
    // Only preview geometry before a click. No face here is a rolled value.
    for (const m of req.expression.matchAll(/([+-]?)(\d*)d(\d+)/gi)) {
      const count = Math.min(Number(m[2] || 1), 100);
      const color = m[1] === "-" ? "garnet" : dice.length ? "bone" : "jade";
      for (let i = 0; i < count; i++) addFace(Number(m[3]), null, color);
    }
  } else {
    for (const part of record.detail) {
      if (!part.values) {
        terms.push(signed(part.modifier));
        continue;
      }
      const primary = part.chosen != null;
      const sides = primary ? 20 : Number(part.dice.split("d")[1]);
      const negative = part.sign === -1;
      const color = negative ? "garnet" : dice.length ? "bone" : "jade";
      const pick = primary && part.values.length > 1 ? part.values.indexOf(part.chosen) : -1;
      part.values.forEach((value, i) => addFace(sides, value, color, {
        keep: pick === i, discard: pick >= 0 && pick !== i,
      }));
      if (pick >= 0) terms.push("[" + part.values.join("、") + "] 取 " + part.chosen);
      else for (const value of part.values) terms.push((negative ? "-" : terms.length ? "+" : "") + value);
    }
    if (record.detail[0]?.chosen != null && record.detail[0].modifier) {
      terms.push(signed(record.detail[0].modifier));
    }
  }
  return { dice: dice.slice(0, limit), count: dice.length, more: Math.max(0, dice.length - limit),
    breakdown: terms.join(" ") };
}
