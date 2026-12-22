// Unit-radius solids. Outward normals, local lettering axes and corner indices stay
// attached to the die through the entire throw. z is upward from the felt.
const Z = [0, 0, 1];
const add = (a, b) => [a[0] + b[0], a[1] + b[1], a[2] + b[2]];
const scale = (p, n) => [p[0] * n, p[1] * n, p[2] * n];
const diff = (a, b) => add(a, scale(b, -1));
const dot = (a, b) => a[0] * b[0] + a[1] * b[1] + a[2] * b[2];
const cross = (a, b) => [a[1] * b[2] - a[2] * b[1], a[2] * b[0] - a[0] * b[2], a[0] * b[1] - a[1] * b[0]];
const unit = a => scale(a, 1 / (Math.hypot(...a) || 1));
const mean = points => scale(points.reduce(add), 1 / points.length);
const solids = new Map();

export function axisAngle(axis, radians) {
  return [...scale(unit(axis), Math.sin(radians / 2)), Math.cos(radians / 2)];
}

export function product(a, b) {
  return [...add(add(scale(a, b[3]), scale(b, a[3])), cross(a, b)), a[3] * b[3] - dot(a, b)];
}

export function rotate(q, p) {
  const v = scale(cross(q, p), 2);
  return add(p, add(scale(v, q[3]), cross(q, v)));
}

export function interpolate(a, b, t) {
  const k = dot(a, b) + a[3] * b[3] < 0 ? -t : t;
  const q = a.map((x, i) => x * (1 - t) + b[i] * k);
  const length = Math.hypot(...q);
  return q.map(x => x / length);
}

function upright(normal, up, yaw) {
  const tilt = normal[2] < -.999999 ? [1, 0, 0, 0] :
    axisAngle(cross(normal, Z), Math.acos(Math.min(1, normal[2])));
  const [x, y] = rotate(tilt, up);
  return product(axisAngle(Z, Math.atan2(x, y) + yaw), tilt);
}

// For these small convex polyhedra the supporting planes of vertex triples
// recover the exact polygon faces, including the pentagons and d10 kites.
function planes(points) {
  const faces = new Map();
  for (let i = 0; i < points.length - 2; i++) {
    for (let j = i + 1; j < points.length - 1; j++) {
      for (let k = j + 1; k < points.length; k++) {
        const n = unit(cross(diff(points[j], points[i]), diff(points[k], points[i])));
        if (Math.abs(dot(n, points[i])) < 1e-6) continue;
        const normal = dot(n, points[i]) > 0 ? n : scale(n, -1);
        const d = points.map(p => dot(normal, diff(p, points[i])));
        if (d.some(x => x > 1e-6)) continue;
        const ids = d.flatMap((x, index) => Math.abs(x) < 1e-6 ? [index] : []);
        faces.set(ids.join(","), { normal, ids });
      }
    }
  }
  return [...faces.values()];
}

function vertices(n) {
  const both = [-1, 1];
  if (n === 4) return both.flatMap(x => both.map(y => unit([x, y, x * y])));
  // Cut the edges and corners off the cube so it catches light as it tumbles.
  if (n === 6) return both.flatMap(x => both.flatMap(y => both.flatMap(z =>
    [0, 1, 2].map(axis => unit([x, y, z].map((c, i) => c * (i === axis ? 1 : .865)))))));
  if (n === 8) return both.flatMap(x => [[x, 0, 0], [0, x, 0], [0, 0, x]]);
  if (n === 10) {
    const c = Math.cos(Math.PI / 5), z = (1 - c) / (1 + c);
    return [Z, [0, 0, -1], ...Array.from({ length: 10 }, (_, i) => [
      .84 * Math.cos(i * Math.PI / 5), .84 * Math.sin(i * Math.PI / 5), i % 2 ? z : -z,
    ])];
  }
  if (n === 12) return solid(20).faces.map(f => f.normal);
  const phi = (1 + Math.sqrt(5)) / 2;
  return both.flatMap(x => both.flatMap(y => [[0, x, phi * y], [phi * y, 0, x], [x, phi * y, 0]].map(unit)));
}

function counter() {
  // A coin for d2 and a numbered counter for non-polyhedral homebrew dice.
  const count = 24;
  const points = [-.16, .16].flatMap(z => Array.from({ length: count }, (_, i) =>
    [.98 * Math.cos(i * 2 * Math.PI / count), .98 * Math.sin(i * 2 * Math.PI / count), z]));
  const faces = [-1, 1].map((s, i) => ({ normal: [0, 0, s], number: 2 - i,
    ids: Array.from({ length: count }, (_, j) => i * count + j) }));
  for (let i = 0; i < count; i++) {
    const j = (i + 1) % count;
    faces.push({ ids: [i, j, j + count, i + count], number: 0, normal: unit([points[i][0] + points[j][0], points[i][1] + points[j][1], 0]) });
  }
  return { points, faces };
}

export function solid(sides) {
  const n = sides === 3 ? 6 : sides === 5 ? 10 : [4, 6, 8, 10, 12, 20].includes(sides) ? sides : 2;
  if (solids.has(n)) return solids.get(n);
  const model = n === 2 ? counter() : { points: vertices(n) };
  const { points } = model;
  const faces = model.faces ?? planes(points);
  let next = 1;
  for (const face of faces) {
    const { normal, ids } = face;
    face.bevel = n === 6 && Math.max(...normal.map(Math.abs)) < .99;
    if (n > 4 && !face.bevel && !face.number) {
      face.number = next++;
      const opposite = faces.find(f => dot(f.normal, normal) < -.99999);
      opposite.number = n + 1 - face.number;
    }
    const center = mean(ids.map(i => points[i]));
    const ref = n === 10 ? ids.find(i => i < 2) : ids[0];
    let v = unit(diff(points[ref], center));
    let u = cross(v, normal);
    ids.sort((i, j) => {
      const angle = k => Math.atan2(dot(diff(points[k], center), v), dot(diff(points[k], center), u));
      return angle(i) - angle(j);
    });
    if (n === 6 && !face.bevel) {
      v = unit(diff(mean([points[ids[0]], points[ids[1]]]), center));
      u = cross(v, normal);
    }
    const xy = ids.map(id => [dot(diff(points[id], center), u), -dot(diff(points[id], center), v)]);
    Object.assign(face, { center, u, v, xy });
  }
  // Scatter high and low faces while preserving opposite pairs (1/20, 2/19, …).
  const order = {
    20: [1, 19, 13, 12, 18, 7, 10, 17, 15, 5, 16, 6, 4, 11, 14, 3, 9, 8, 2, 20],
    12: [1, 5, 10, 11, 4, 6, 7, 9, 2, 3, 8, 12],
    8: [1, 6, 4, 7, 2, 5, 3, 8],
  }[n];
  if (order) for (const f of faces) f.number = order[f.number - 1];
  Object.assign(model, { n, faces });
  solids.set(n, model);
  return model;
}

export function restingPose(model, value, yaw) {
  // A tetrahedron is read at the uppermost vertex, not on a balancing face.
  if (model.n === 4) {
    const apex = model.points[value - 1];
    return upright(apex, model.points[value % 4], yaw);
  }
  const face = model.faces.find(f => f.number === value) ?? model.faces[0];
  return upright(face.normal, face.v, yaw);
}
