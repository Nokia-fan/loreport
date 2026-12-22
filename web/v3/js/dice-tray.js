import { axisAngle, interpolate, product, restingPose, rotate, solid } from "./dice-geometry.js";

// Faces are painted in the die's own coordinates, then projected with their local
// axes. This works on browsers with GPU acceleration turned off as well.
const materials = {
  jade: { base: [9, 84, 76], light: [64, 119, 104], ink: "#ffe4a3", bevel: "#a8edcf" },
  bone: { base: [192, 158, 109], light: [75, 106, 121], ink: "#152f30", bevel: "#fffae0" },
  garnet: { base: [118, 29, 30], light: [102, 64, 42], ink: "#fff2c9", bevel: "#ffce88" },
};
const TAU = Math.PI * 2;
const clamp = v => Math.min(1, Math.max(0, v));
const easeOut = t => 1 - (1 - t) ** 3;
const view = axisAngle([1, 0, 0], -.24);
const cubeView = axisAngle([1, 0, 0], -.44);
const noise = i => (Math.sin(i * 127.1 + 311.7) * 43758.5453 % 1 + 1) % 1;

function surface(size) {
  const canvas = document.createElement("canvas");
  canvas.width = canvas.height = size;
  return canvas.getContext("2d");
}

// Clouded resin with fine inclusions. These pixels affect only the material.
function resin(m) {
  if (m.tile) return m.tile;
  const n = 192, ctx = surface(n);
  const image = ctx.createImageData(n, n);
  for (let j = 0; j < n; j++) {
    for (let i = 0; i < n; i++) {
      const x = i / n, y = j / n, k = j * n + i;
      const swirl = Math.sin(13 * x + 6 * y) + .7 * Math.sin(16 * y - 5 * x) + .3 * Math.sin(47 * y + 28 * x);
      const wave = 24 * x + 15 * y + 4 * swirl + .29 * Math.sin(74 * x - 112 * y);
      const grain = noise(k);
      const shade = .53 + .16 * Math.sin(wave * .48) + .15 * Math.sin(18 * y + 4 * swirl)
        + .09 * Math.sin(wave) ** 8 + .14 * (grain - .5);
      for (let c = 0; c < 3; c++) {
        image.data[4 * k + c] = grain > .997 ? [243, 199, 126][c] : m.base[c] + shade * m.light[c];
      }
      image.data[4 * k + 3] = 255;
    }
  }
  ctx.putImageData(image, 0, 0);
  return (m.tile = ctx.canvas);
}

function polygon(coords, factor = 1) {
  const path = new Path2D();
  for (const [x, y] of coords) path.lineTo(x * factor, y * factor);
  path.closePath();
  return path;
}

function engraving(ctx, text, height, ink, width) {
  // Work at font-pixel scale to keep small glyphs independent of minimum browser font sizes.
  ctx.save();
  ctx.scale(height / 72, height / 72);
  ctx.font = 'bold 100px Georgia, "Times New Roman", serif';
  ctx.textBaseline = "alphabetic";
  ctx.textAlign = "center";
  const metrics = ctx.measureText(text);
  const h = metrics.actualBoundingBoxAscent || 68;
  const max = width * 72 / height;
  ctx.fillStyle = "#fff9de8a";
  ctx.fillText(text, 0, h / 2 + 3, max);
  ctx.lineJoin = "round";
  ctx.lineWidth = 5;
  ctx.strokeStyle = "#090c12b3";
  ctx.strokeText(text, 0, h / 2, max);
  ctx.fillStyle = ink;
  ctx.fillText(text, 0, h / 2, max);
  if (text === "6" || text === "9") ctx.fillRect(-15, h / 2 + 7, 30, 5);
  ctx.restore();
}

function pips(ctx, number, ink) {
  const dots = [];
  if (number % 2) dots.push([0, 0]);
  if (number > 1) dots.push([-1, 1], [1, -1]);
  if (number > 3) dots.push([-1, -1], [1, 1]);
  if (number === 6) dots.push([1, 0], [-1, 0]);
  for (const [a, b] of dots) {
    const x = a * .31, y = b * .31;
    const grad = ctx.createRadialGradient(x + .02, y + .06, 0, x, y, .105);
    grad.addColorStop(0, ink);
    grad.addColorStop(.7, ink);
    grad.addColorStop(1, "#381807");
    ctx.fillStyle = grad;
    ctx.beginPath();
    ctx.arc(x, y, number === 1 ? .142 : .1, 0, TAU);
    ctx.fill();
    ctx.strokeStyle = "#ffefbcac";
    ctx.lineWidth = .009;
    ctx.stroke();
  }
}

function faceFinish(face, model, die) {
  const m = materials[die.color];
  const n = model.n;
  const value = face.number ? (face.number - 1) % die.sides + 1 : 0;
  const text = die.digit ? (value % 10) + (die.digit === "tens" ? "0" : "")
    : String(n === 2 && die.sides !== 2 ? die.value ?? "?" : value);
  const ctx = surface(208);
  ctx.translate(104, 104);
  ctx.scale(100, 100);
  ctx.clip(polygon(face.xy));
  ctx.rotate(face.number || 0);
  ctx.drawImage(resin(m), -1.05, -1.05, 2.1, 2.1);
  ctx.rotate(-(face.number || 0));
  ctx.lineJoin = "round";
  ctx.lineWidth = .016;
  ctx.strokeStyle = "#06161960";
  ctx.stroke(polygon(face.xy, .965));
  ctx.strokeStyle = m.bevel + "62";
  ctx.lineWidth = .009;
  ctx.stroke(polygon(face.xy, .935));
  if (n === 4) {
    face.xy.forEach(([x, y], k) => {
      ctx.save();
      ctx.translate(x * .51, y * .51);
      ctx.rotate(Math.atan2(x, -y));
      engraving(ctx, String(face.ids[k] + 1), .35, m.ink, .27);
      ctx.restore();
    });
  } else if (n === 6 && die.sides === 6) {
    pips(ctx, value, m.ink);
  } else {
    if (n === 20 || n === 8) ctx.translate(0, .055);
    if (n === 10) ctx.translate(0, .014);
    const [h, w] = ({ 20: [.335, .458], 8: [.51, .56], 10: [.43, .53],
      12: [.50, .73], 6: [.67, .72], 2: [.78, 1.47] })[n];
    engraving(ctx, text, h, m.ink, w);
  }
  return ctx.canvas;
}

function shadow(ctx, x, y, r, height, winner) {
  ctx.save();
  ctx.translate(x + r * (.12 + height * .19), y + r * (.09 + height * .1));
  ctx.scale(r * (1.46 + .18 * height), r * (1.19 + .14 * height));
  const grad = ctx.createRadialGradient(0, 0, .08, 0, 0, 1);
  grad.addColorStop(0, "#000e0dc9");
  grad.addColorStop(.55, "#060e1193");
  grad.addColorStop(1, "#03111100");
  ctx.globalAlpha = 1 / (1 + height * 1.3);
  ctx.fillStyle = grad;
  ctx.fillRect(-1, -1, 2, 2);
  ctx.restore();
  if (winner) {
    ctx.beginPath();
    ctx.arc(x, y, r * 1.06, 0, TAU);
    ctx.lineWidth = 1.4;
    ctx.strokeStyle = "#f7ce7d";
    ctx.shadowColor = "#f5c56e";
    ctx.shadowBlur = 8;
    ctx.stroke();
    ctx.shadowBlur = 0;
  }
}

function renderDie(ctx, textures, die, q, x, y, r, height, settled) {
  const model = solid(die.sides);
  const camera = product(model.n === 6 ? cubeView : view, q);
  const raised = model.points.reduce((z, p) => Math.max(z, -rotate(q, p)[2]), 0);
  const radius = r * (1 + height * .085);
  ctx.save();
  ctx.translate(x, y - r * (.34 * height + .24 * (raised - .73)));
  ctx.scale(radius, radius);
  const pts = model.points.map(p => rotate(camera, p));
  const visible = [];
  for (const f of model.faces) {
    const n = rotate(camera, f.normal);
    if (n[2] <= .002) continue;
    const path = polygon(f.ids.map(i => [pts[i][0], -pts[i][1]]));
    visible.push({ f, n, path });
    // Underpaint the silhouette so fractional pixels between facets never show felt.
    ctx.lineJoin = "round";
    ctx.lineWidth = .024;
    ctx.strokeStyle = "#101d1e";
    ctx.stroke(path);
    ctx.fillStyle = die.color === "bone" ? "#9b8258" : "#072221";
    ctx.fill(path);
  }
  for (const { f, n, path } of visible) {
    const light = -.49 * n[0] + .54 * n[1] + .675 * n[2];
    const glint = Math.max(0, -.25 * n[0] + .36 * n[1] + .898 * n[2]) ** 25;
    const isRim = model.n === 2 && !f.number;
    if (f.bevel) {
      const { base, light: bright } = materials[die.color];
      ctx.fillStyle = "rgb(" + base.map((v, k) => v + .56 * bright[k]).join(",") + ")";
      ctx.fill(path);
    } else if (!isRim) {
      const key = [die.color, die.sides, die.digit, model.n === 2 ? die.value : "", f.number || f.ids[0] + "-" + f.ids[1]].join("/");
      if (!textures.has(key)) textures.set(key, faceFinish(f, model, die));
      const a = rotate(camera, f.u), b = rotate(camera, f.v), c = rotate(camera, f.center);
      ctx.save();
      ctx.transform(a[0], -a[1], -b[0], b[1], c[0], -c[1]);
      ctx.drawImage(textures.get(key), -1.04, -1.04, 2.08, 2.08);
      ctx.restore();
    }
    const dim = clamp(.47 - .54 * light + (settled && die.discard ? .35 : 0));
    ctx.fillStyle = isRim ? "#ad7c3f" : "rgba(6,15,23," + dim + ")";
    ctx.fill(path);
    if (glint > .003 || light > .76) {
      ctx.fillStyle = "rgba(255,252,228," + (.42 * glint + .5 * Math.max(0, light - .76)) + ")";
      ctx.fill(path);
    }
    // The narrow polished bevel catches highlights at different angles from the face.
    ctx.lineWidth = f.bevel ? .005 : .016;
    ctx.strokeStyle = "rgba(255,239,188," + (.12 + .42 * clamp(light) + .32 * glint) + ")";
    ctx.stroke(path);
  }
  ctx.restore();
}

// A ballistic drop, then successively shorter bounces at ~40% restitution.
// Horizontal travel slows on contact; the final few degrees rock to rest.
function flight(t) {
  if (t < .36) return 1.12 * (1 - (t / .36) ** 2);
  for (const [start, duration] of [[.36, .31], [.67, .14], [.81, .06]]) {
    if (t < start + duration) {
      const u = t - start;
      return 1.12 * u * (duration - u) / .36 ** 2;
    }
  }
  return 0;
}

function slots(count, w, h) {
  const cols = count < 4 ? count : count === 4 ? 2 : Math.ceil(Math.sqrt(count * 1.55));
  const rows = Math.ceil(count / cols);
  const r = Math.min((w - 26) / (cols * 2.28 + .56), (h - 16) / (rows * 2.24 + .84));
  return Array.from({ length: count }, (_, i) => {
    const row = Math.floor(i / cols);
    const across = Math.min(count - row * cols, cols);
    const dx = i % cols - (across - 1) / 2, dy = row - (rows - 1) / 2;
    const spacing = rows > 1 ? Math.min(2.8 * r, (w - 32) / cols) : 2.35 * r;
    const y = h / 2 + r * (dy * 2.2 + (count === 1 ? 0 : (i % 2 ? .10 : -.035)));
    return {
      x: w / 2 + dx * spacing + (count === 1 ? 0 : r * (noise(57 + i) - .5) * .14),
      // Start a little closer to the viewer if the airborne die would cross the rim.
      y, approach: Math.min(.2 * r, Math.max(0, 1.78 * r + 9 - y)),
      r, yaw: (noise(42 + i) - .5) * .41,
      axis: [(i % 2 ? -1 : 1) * (.4 + noise(13 * i) * .9), 1, noise(8 + i) - .5],
    };
  });
}

// Rotate the actual outcome face into the final pose. The presentation never
// supplies a number to the game; no local random roll or hidden result is used.
function pose(die, slot, i, elapsed, landedAt, still, offset) {
  const model = solid(die.sides);
  const initial = model.n === 2 ? 1 : die.sides - (offset + i * 7) % die.sides;
  const yaw = slot.yaw * (model.n === 6 ? 3.1 : 1);
  const base = restingPose(model, initial, yaw + (i % 2 ? .42 : -.22));
  const final = die.face ? restingPose(model, die.face, yaw) : base;
  if (still) return { q: die.face ? final : base, t: die.face ? 1 : 0, z: 0, dx: 0, dy: 0 };
  const delay = (i % 4) * 29;
  const time = Math.max(0, elapsed - delay);
  const released = Math.max(178, landedAt - delay);
  const lift = clamp(time / 178);
  const t = clamp((time - released) / (865 + 60 * noise(i + 87)));
  const z = t ? flight(t) : 1.12 * lift * (2 - lift);
  const windup = .009 * Math.min(time, released);
  const left = (1 - t) ** 1.42;
  const roll = windup + (TAU * (2 + (i % 2)) - windup % TAU) * (1 - (1 - t) ** 2.2);
  const rock = .095 * Math.sin((t - .7) * 30) * Math.max(0, 1 - t) * 3;
  let q = product(axisAngle(slot.axis, roll), interpolate(base, final, easeOut(t)));
  if (t > .7) q = product(axisAngle([1, -.38, 0], rock), q);
  return { q, z, t, dx: -easeOut(lift) * left, dy: Math.sin(t * Math.PI) * (i % 2 ? -.46 : .34) };
}

export function createDiceTray(canvas, preview, onUnavailable) {
  const ctx = canvas.getContext("2d");
  if (!ctx) throw new Error("Canvas unavailable");
  const textures = new Map();
  const reduced = matchMedia("(prefers-reduced-motion: reduce)");
  // Vary only the starting orientation. Keep it stable across resize and retry.
  const offset = Math.floor(performance.now());
  let dice = preview, frame = 0, start = null, release = Infinity, finish;
  let w = 0, h = 0, positions = [], unavailable = false;
  function size() {
    const ratio = Math.min(2.5, window.devicePixelRatio || 1);
    w = canvas.clientWidth;
    h = canvas.clientHeight;
    if (!w || !h) return;
    canvas.width = Math.round(w * ratio);
    canvas.height = Math.round(h * ratio);
    ctx.setTransform(canvas.width / w, 0, 0, canvas.height / h, 0, 0);
    positions = slots(dice.length, w, h);
  }
  function stop() {
    cancelAnimationFrame(frame);
    frame = 0;
  }
  function paint(now, still) {
    const elapsed = start === null ? 0 : Math.max(0, now - start);
    let landed = !!finish;
    if (w && h) {
      ctx.clearRect(0, 0, w, h);
      const pieces = dice.map((die, i) => {
        const slot = positions[i];
        const motion = pose(die, slot, i, elapsed, release, still, offset);
        const space = Math.max(0, positions[0].x - slot.r * 1.12 - 9);
        const x = slot.x + motion.dx * Math.min(space, slot.r * (1.55 - .1 * (i % 3)));
        const y = slot.y + slot.approach * motion.z + slot.r * motion.dy * (dice.length <= 3 ? 1 : .35);
        const r = slot.r * (die.sides === 6 ? 1.05 : die.sides === 4 ? 1.03 : 1);
        if (motion.t < 1) landed = false;
        shadow(ctx, x, y, r, motion.z, motion.t === 1 && die.keep);
        return { die, motion, x, y, r };
      });
      for (const { die, motion, x, y, r } of pieces) {
        renderDie(ctx, textures, die, motion.q, x, y, r, motion.z, motion.t === 1);
      }
    }
    return landed;
  }
  function draw(now, resizeCanvas = false) {
    stop();
    let landed = true;
    if (!unavailable) {
      try {
        if (resizeCanvas) size();
        const still = start === null || reduced.matches || !w || !h;
        landed = paint(now, still);
        if (!landed && !still && dice.length) frame = requestAnimationFrame(draw);
      } catch {
        // A lost surface or failed texture allocation must never block a roll.
        disable();
      }
    }
    if (landed && finish) {
      const done = finish;
      finish = null;
      start = null;
      done();
    }
  }
  function redraw() {
    draw(performance.now(), true);
  }
  const resize = new ResizeObserver(redraw);
  resize.observe(canvas);
  reduced.addEventListener("change", redraw);
  redraw();
  canvas.addEventListener("contextlost", lost);
  function disable() {
    unavailable = true;
    resize.disconnect();
    textures.clear();
    onUnavailable();
  }
  function lost() {
    disable();
    draw(performance.now());
  }
  return {
    toss() {
      dice = preview;
      start = performance.now();
      release = Infinity;
      redraw();
    },
    settle(result, done) {
      dice = result;
      release = performance.now() - start;
      finish = done;
      redraw();
    },
    reset() {
      dice = preview;
      start = null;
      finish = null;
      redraw();
    },
    destroy() {
      stop();
      resize.disconnect();
      canvas.removeEventListener("contextlost", lost);
      reduced.removeEventListener("change", redraw);
      textures.clear();
      finish = null;
    },
  };
}
