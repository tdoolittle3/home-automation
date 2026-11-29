// Spec v2 geometry: curves, generators, quaternions. docs/world.md "Spec v2".
//
// Pure numbers in, typed arrays out — no three.js, no Node APIs — because
// spec.js (and so the server) runs it too. Every generator is deterministic:
// the server counts triangles and computes bounds and volume from exactly the
// triangles the browser will draw.
//
// A mesh here is { positions: Float32Array (xyz per vertex), indices:
// Uint32Array (3 per triangle), colors: null | { per: 'vertex'|'face',
// list: ['#rrggbb', ...] } }. Colours stay hex strings: build.js converts
// them with THREE.Color so they get the same sRGB handling as part colours.
// Winding is counter-clockwise seen from outside (signed volume > 0 for a
// closed generator); the renderer draws both sides anyway, so a model that
// gets a raw mesh's winding backwards still sees a solid surface.

export const D2R = Math.PI / 180;

// ---- small vector / quaternion math ([x, y, z] and [x, y, z, w]) ----------

const sub = (a, b) => [a[0] - b[0], a[1] - b[1], a[2] - b[2]];
const dot = (a, b) => a[0] * b[0] + a[1] * b[1] + a[2] * b[2];
const cross = (a, b) => [a[1] * b[2] - a[2] * b[1], a[2] * b[0] - a[0] * b[2], a[0] * b[1] - a[1] * b[0]];
const len = (a) => Math.hypot(a[0], a[1], a[2]);
const norm = (a) => {
  const l = len(a);
  return l > 1e-12 ? [a[0] / l, a[1] / l, a[2] / l] : [0, 0, 0];
};

export const IDENTITY_Q = [0, 0, 0, 1];

// Degrees, XYZ order: the same convention as three.js's Object3D.rotation,
// which is what `rotation: [x, y, z]` on a primitive part means.
export function quatFromEuler(e) {
  const [x, y, z] = [e[0] * D2R * 0.5, e[1] * D2R * 0.5, e[2] * D2R * 0.5];
  const c1 = Math.cos(x), c2 = Math.cos(y), c3 = Math.cos(z);
  const s1 = Math.sin(x), s2 = Math.sin(y), s3 = Math.sin(z);
  return [s1 * c2 * c3 + c1 * s2 * s3, c1 * s2 * c3 - s1 * c2 * s3, c1 * c2 * s3 + s1 * s2 * c3, c1 * c2 * c3 - s1 * s2 * s3];
}

// a * b: rotate by b first, then a (three.js Quaternion.multiply order).
export function quatMul(a, b) {
  const [ax, ay, az, aw] = a;
  const [bx, by, bz, bw] = b;
  return [
    ax * bw + aw * bx + ay * bz - az * by,
    ay * bw + aw * by + az * bx - ax * bz,
    az * bw + aw * bz + ax * by - ay * bx,
    aw * bw - ax * bx - ay * by - az * bz,
  ];
}

export function quatRotate(q, v) {
  const [qx, qy, qz, qw] = q;
  const tx = 2 * (qy * v[2] - qz * v[1]);
  const ty = 2 * (qz * v[0] - qx * v[2]);
  const tz = 2 * (qx * v[1] - qy * v[0]);
  return [v[0] + qw * tx + qy * tz - qz * ty, v[1] + qw * ty + qz * tx - qx * tz, v[2] + qw * tz + qx * ty - qy * tx];
}

// Shortest rotation taking unit vector u onto unit vector v.
export function quatFromTo(u, v) {
  const d = dot(u, v);
  if (d < -0.999999) {
    let ax = cross([1, 0, 0], u);
    if (len(ax) < 1e-6) ax = cross([0, 1, 0], u);
    ax = norm(ax);
    return [ax[0], ax[1], ax[2], 0];
  }
  const c = cross(u, v);
  const q = [c[0], c[1], c[2], 1 + d];
  const l = Math.hypot(...q);
  return q.map((x) => x / l);
}

// Rotate v about unit axis k by angle a (Rodrigues).
function rotAxis(v, k, a) {
  const c = Math.cos(a);
  const s = Math.sin(a);
  const kv = cross(k, v);
  const kd = dot(k, v) * (1 - c);
  return [v[0] * c + kv[0] * s + k[0] * kd, v[1] * c + kv[1] * s + k[1] * kd, v[2] * c + kv[2] * s + k[2] * kd];
}

// ---- colours ---------------------------------------------------------------

const hexRgb = (h) => [parseInt(h.slice(1, 3), 16), parseInt(h.slice(3, 5), 16), parseInt(h.slice(5, 7), 16)];
const rgbHex = (c) => '#' + c.map((v) => Math.round(v).toString(16).padStart(2, '0')).join('');
// Two-stop gradient sampled at k in [0, 1] (in sRGB: what a person picking
// the two colours expects to see half-way).
export function lerpHex(a, b, k) {
  const x = hexRgb(a);
  const y = hexRgb(b);
  return rgbHex(x.map((v, i) => v + (y[i] - v) * k));
}

// ---- named curves ------------------------------------------------------------
//
// No expression strings, ever (security + determinism): a curve is either a
// list of points or one of these, with numeric parameters. t runs 0..1.
// `closed` curves join their end to their start (a tube along one has no caps).

export const CURVES = {
  // Flat ring in the XZ plane (ground plane).
  circle: { closed: true, samples: () => 48, point: (c, t) => {
    const a = 2 * Math.PI * t;
    return [c.radius * Math.cos(a), 0, c.radius * Math.sin(a)];
  } },
  // Rising coil around +Y from y=0 to y=height.
  helix: { closed: false, samples: (c) => Math.ceil(24 * (c.turns ?? 3)) + 1, point: (c, t) => {
    const a = 2 * Math.PI * (c.turns ?? 3) * t;
    return [c.radius * Math.cos(a), (c.height ?? 0) * t, c.radius * Math.sin(a)];
  } },
  // Archimedean spiral: radius grows 0 -> radius over `turns`; optional rise.
  spiral: { closed: false, samples: (c) => Math.ceil(32 * (c.turns ?? 3)) + 1, point: (c, t) => {
    const a = 2 * Math.PI * (c.turns ?? 3) * t;
    const r = c.radius * t;
    return [r * Math.cos(a), (c.height ?? 0) * t, r * Math.sin(a)];
  } },
  // (p, q) torus knot standing upright in the XY plane (faces +Z, "front"),
  // like a sculpture. radius = the big circle, minor = how far it winds out.
  torus_knot: { closed: true, samples: (c) => 48 * Math.max(c.p ?? 2, c.q ?? 3), point: (c, t) => {
    const p = c.p ?? 2;
    const q = c.q ?? 3;
    const minor = c.minor ?? c.radius * 0.4;
    const a = 2 * Math.PI * t;
    const r = c.radius + minor * Math.cos(q * a);
    return [r * Math.cos(p * a), r * Math.sin(p * a), minor * Math.sin(q * a)];
  } },
  // 3D Lissajous figure in a box of `size` (full widths), centred.
  lissajous: { closed: true, samples: (c) => 40 * Math.max(c.a ?? 3, c.b ?? 2, c.c ?? 5), point: (c, t) => {
    const s = c.size;
    const a = 2 * Math.PI * t;
    const ph = (c.phase ?? 90) * D2R;
    return [(s[0] / 2) * Math.sin((c.a ?? 3) * a + ph), (s[1] / 2) * Math.sin((c.b ?? 2) * a), (s[2] / 2) * Math.sin((c.c ?? 5) * a)];
  } },
};

// Points of a curve spec. Named curves sample n points (closed ones don't
// repeat the start); explicit `points` are used as given unless `resample`
// asks for n evenly spaced (by arc length) points along them.
export function sampleCurve(curve, n, resample = false) {
  if (Array.isArray(curve.points)) {
    const closed = !!curve.closed;
    if (!resample) return { points: curve.points.map((p) => [...p]), closed };
    return { points: resamplePolyline(curve.points, n, closed), closed };
  }
  const def = CURVES[curve.type];
  const count = n || curve.samples || def.samples(curve);
  const pts = [];
  for (let i = 0; i < count; i++) pts.push(def.point(curve, def.closed ? i / count : count === 1 ? 0 : i / (count - 1)));
  return { points: pts, closed: def.closed };
}

export function curveSampleCount(curve) {
  if (Array.isArray(curve.points)) return curve.points.length;
  return curve.samples || CURVES[curve.type].samples(curve);
}

function resamplePolyline(points, n, closed) {
  const pts = closed ? [...points, points[0]] : points;
  const cum = [0];
  for (let i = 1; i < pts.length; i++) cum.push(cum[i - 1] + len(sub(pts[i], pts[i - 1])));
  const total = cum[cum.length - 1];
  const out = [];
  let seg = 1;
  for (let k = 0; k < n; k++) {
    const d = total * (closed ? k / n : n === 1 ? 0 : k / (n - 1));
    while (seg < pts.length - 1 && cum[seg] < d) seg++;
    const span = cum[seg] - cum[seg - 1] || 1;
    const f = Math.min(1, Math.max(0, (d - cum[seg - 1]) / span));
    const a = pts[seg - 1];
    const b = pts[seg];
    out.push([a[0] + (b[0] - a[0]) * f, a[1] + (b[1] - a[1]) * f, a[2] + (b[2] - a[2]) * f]);
  }
  return out;
}

// Unit tangents of a sampled curve (central differences).
export function tangents(points, closed) {
  const n = points.length;
  const out = [];
  for (let i = 0; i < n; i++) {
    const a = closed ? points[(i - 1 + n) % n] : points[Math.max(0, i - 1)];
    const b = closed ? points[(i + 1) % n] : points[Math.min(n - 1, i + 1)];
    let t = norm(sub(b, a));
    if (t[0] === 0 && t[1] === 0 && t[2] === 0) t = i > 0 ? out[i - 1] : [0, 1, 0];
    out.push(t);
  }
  return out;
}

// ---- mesh helpers ------------------------------------------------------------

function meshOf(pos, idx, colors = null) {
  return { positions: Float32Array.from(pos), indices: Uint32Array.from(idx), colors };
}

// Triangles, local bounding box and |signed volume| (divergence theorem).
// For a closed surface that is its volume; for an open one (a terrain
// sheet) it is some smaller number, which only feeds HP and density, and is
// clamped to the bounding box there.
export function meshInfo(m) {
  const p = m.positions;
  const min = [Infinity, Infinity, Infinity];
  const max = [-Infinity, -Infinity, -Infinity];
  for (let i = 0; i < p.length; i += 3)
    for (let k = 0; k < 3; k++) {
      if (p[i + k] < min[k]) min[k] = p[i + k];
      if (p[i + k] > max[k]) max[k] = p[i + k];
    }
  let v = 0;
  const ix = m.indices;
  for (let t = 0; t < ix.length; t += 3) {
    const a = ix[t] * 3, b = ix[t + 1] * 3, c = ix[t + 2] * 3;
    v += p[a] * (p[b + 1] * p[c + 2] - p[b + 2] * p[c + 1]) - p[a + 1] * (p[b] * p[c + 2] - p[b + 2] * p[c]) + p[a + 2] * (p[b] * p[c + 1] - p[b + 1] * p[c]);
  }
  if (!p.length) for (let k = 0; k < 3; k++) min[k] = max[k] = 0;
  const box = (max[0] - min[0]) * (max[1] - min[1]) * (max[2] - min[2]);
  return { tris: ix.length / 3, min, max, volume: Math.min(Math.abs(v) / 6, box) };
}

// ---- generators ----------------------------------------------------------------

// Raw mesh: faces are triangles or quads (a quad [a,b,c,d] = (a,b,c)+(a,c,d)).
export function rawMesh(part) {
  const pos = part.vertices.flat();
  const idx = [];
  let faceColors = null;
  if (part.face_colors) faceColors = [];
  part.faces.forEach((f, i) => {
    idx.push(f[0], f[1], f[2]);
    if (faceColors) faceColors.push(part.face_colors[i]);
    if (f.length === 4) {
      idx.push(f[0], f[2], f[3]);
      if (faceColors) faceColors.push(part.face_colors[i]);
    }
  });
  const colors = part.colors ? { per: 'vertex', list: part.colors } : faceColors ? { per: 'face', list: faceColors } : null;
  return meshOf(pos, idx, colors);
}
export const rawMeshTris = (part) => part.faces.reduce((s, f) => s + (f.length === 4 ? 2 : 1), 0);

// Lathe: profile [[r, y], ...] revolved around +Y. A point with r = 0 sits on
// the axis (that's how you close a bottom or a top). `angle` < 360 leaves a
// wedge open. `gradient` colours along the profile, first point to last.
export function latheMesh(part) {
  const prof = part.profile;
  const S = part.segments ?? 12;
  const A = Math.min(360, part.angle ?? 360) * D2R;
  const full = (part.angle ?? 360) >= 360;
  const cols = full ? S : S + 1;
  const pos = [];
  const vcol = part.gradient ? [] : null;
  prof.forEach(([r, y], i) => {
    const c = vcol ? lerpHex(part.gradient[0], part.gradient[1], prof.length > 1 ? i / (prof.length - 1) : 0) : null;
    for (let j = 0; j < cols; j++) {
      const a = (A * j) / S;
      pos.push(r * Math.sin(a), y, r * Math.cos(a));
      if (vcol) vcol.push(c);
    }
  });
  const idx = [];
  for (let i = 0; i < prof.length - 1; i++)
    for (let j = 0; j < S; j++) {
      const j2 = full ? (j + 1) % S : j + 1;
      const a = i * cols + j, b = (i + 1) * cols + j, c = (i + 1) * cols + j2, d = i * cols + j2;
      if (prof[i][0] > 0) idx.push(a, d, b);
      if (prof[i + 1][0] > 0) idx.push(b, d, c);
    }
  return meshOf(pos, idx, vcol ? { per: 'vertex', list: vcol } : null);
}
export function latheTris(part) {
  const S = part.segments ?? 12;
  let n = 0;
  for (let i = 0; i < part.profile.length - 1; i++) n += S * ((part.profile[i][0] > 0) + (part.profile[i + 1][0] > 0));
  return n;
}

// Tube: a ring of `segments` vertices swept along a curve, with parallel-
// transport frames (no sudden flips where a Frenet frame would spin). Closed
// curves get their accumulated twist spread along the length so the seam
// lines up; open ones get flat caps. radius_end tapers; gradient colours
// along the length.
export function tubeMesh(part) {
  const { points, closed } = sampleCurve(part.curve, part.samples);
  const n = points.length;
  const S = part.segments ?? 8;
  const T = tangents(points, closed);
  const N = [];
  const a0 = Math.abs(T[0][0]) < 0.9 ? [1, 0, 0] : [0, 1, 0];
  N.push(norm(cross(T[0], norm(cross(a0, T[0])))));
  for (let i = 1; i < n; i++) {
    const ax = cross(T[i - 1], T[i]);
    const l = len(ax);
    N.push(l > 1e-9 ? norm(rotAxis(N[i - 1], [ax[0] / l, ax[1] / l, ax[2] / l], Math.atan2(l, dot(T[i - 1], T[i])))) : N[i - 1]);
  }
  if (closed && n > 2) {
    // Carry the last frame on to the first point, measure the twist, undo it gradually.
    const ax = cross(T[n - 1], T[0]);
    const l = len(ax);
    const back = l > 1e-9 ? rotAxis(N[n - 1], [ax[0] / l, ax[1] / l, ax[2] / l], Math.atan2(l, dot(T[n - 1], T[0]))) : N[n - 1];
    const twist = Math.atan2(dot(cross(back, N[0]), T[0]), dot(back, N[0]));
    for (let i = 1; i < n; i++) N[i] = norm(rotAxis(N[i], T[i], (twist * i) / n));
  }
  const r0 = part.radius;
  const r1 = part.radius_end ?? r0;
  const pos = [];
  const vcol = part.gradient ? [] : null;
  for (let i = 0; i < n; i++) {
    const k = closed ? i / n : n > 1 ? i / (n - 1) : 0;
    const r = r0 + (r1 - r0) * k;
    const B = cross(T[i], N[i]);
    const c = vcol ? lerpHex(part.gradient[0], part.gradient[1], closed ? Math.min(k, 1 - k) * 2 : k) : null;
    for (let j = 0; j < S; j++) {
      const a = (2 * Math.PI * j) / S;
      const ca = Math.cos(a) * r, sa = Math.sin(a) * r;
      pos.push(points[i][0] + N[i][0] * ca + B[0] * sa, points[i][1] + N[i][1] * ca + B[1] * sa, points[i][2] + N[i][2] * ca + B[2] * sa);
      if (vcol) vcol.push(c);
    }
  }
  const idx = [];
  const rings = closed ? n : n - 1;
  for (let i = 0; i < rings; i++) {
    const i2 = (i + 1) % n;
    for (let j = 0; j < S; j++) {
      const j2 = (j + 1) % S;
      const a = i * S + j, b = i2 * S + j, c = i2 * S + j2, d = i * S + j2;
      idx.push(a, d, b, b, d, c);
    }
  }
  if (!closed) {
    for (const [i, end] of [[0, false], [n - 1, true]]) {
      const c = pos.length / 3;
      pos.push(...points[i]);
      if (vcol) vcol.push(vcol[i * S]);
      for (let j = 0; j < S; j++) {
        const j2 = (j + 1) % S;
        if (end) idx.push(c, i * S + j, i * S + j2);
        else idx.push(c, i * S + j2, i * S + j);
      }
    }
  }
  return meshOf(pos, idx, vcol ? { per: 'vertex', list: vcol } : null);
}
export function tubeTris(part) {
  const n = part.samples || curveSampleCount(part.curve);
  const S = part.segments ?? 8;
  const closed = Array.isArray(part.curve.points) ? !!part.curve.closed : CURVES[part.curve.type].closed;
  return (closed ? n : n - 1) * S * 2 + (closed ? 0 : 2 * S);
}

// Signed area (×2) of a polygon in the XZ plane, oriented so that > 0 means
// triangles in that order face +Y.
function area2(poly) {
  let s = 0;
  for (let i = 0; i < poly.length; i++) {
    const a = poly[i];
    const b = poly[(i + 1) % poly.length];
    s += a[1] * b[0] - a[0] * b[1];
  }
  return s;
}
// y-component of (b - a) x (c - a) for points [x, z]: > 0 = faces +Y.
const turn = (a, b, c) => (b[1] - a[1]) * (c[0] - a[0]) - (b[0] - a[0]) * (c[1] - a[1]);

// Ear-clipping triangulation of a simple polygon ([x, z] points, any
// winding, concave OK). Returns index triples facing +Y, or null if the
// polygon crosses itself / is degenerate.
export function triangulate(poly) {
  let order = poly.map((_, i) => i);
  if (area2(poly) < 0) order.reverse();
  if (Math.abs(area2(poly)) < 1e-9) return null;
  const out = [];
  let guard = 0;
  while (order.length > 3) {
    if (++guard > 10000) return null;
    let clipped = false;
    for (let k = 0; k < order.length; k++) {
      const ia = order[(k - 1 + order.length) % order.length];
      const ib = order[k];
      const ic = order[(k + 1) % order.length];
      const a = poly[ia], b = poly[ib], c = poly[ic];
      if (turn(a, b, c) <= 1e-12) continue; // reflex or flat: not an ear
      let inside = false;
      for (const j of order) {
        if (j === ia || j === ib || j === ic) continue;
        const p = poly[j];
        if (turn(a, b, p) >= -1e-12 && turn(b, c, p) >= -1e-12 && turn(c, a, p) >= -1e-12) {
          inside = true;
          break;
        }
      }
      if (inside) continue;
      out.push([ia, ib, ic]);
      order.splice(k, 1);
      clipped = true;
      break;
    }
    if (!clipped) return null; // self-intersecting: no ear anywhere
  }
  if (turn(poly[order[0]], poly[order[1]], poly[order[2]]) <= 0) return null;
  out.push(order);
  return out;
}

// Extrude: a footprint polygon [[x, z], ...] pulled up from y=0 to `height`.
export function extrudeMesh(part) {
  const poly = part.polygon;
  const tri = triangulate(poly);
  const h = part.height;
  const n = poly.length;
  const pos = [];
  const idx = [];
  for (const [x, z] of poly) pos.push(x, h, z); // top 0..n-1
  for (const [x, z] of poly) pos.push(x, 0, z); // bottom n..2n-1
  for (const [a, b, c] of tri) idx.push(a, b, c, n + a, n + c, n + b);
  const ccw = area2(poly) > 0;
  for (let i = 0; i < n; i++) {
    const [p, q] = ccw ? [poly[i], poly[(i + 1) % n]] : [poly[(i + 1) % n], poly[i]];
    const v = pos.length / 3;
    pos.push(p[0], 0, p[1], q[0], 0, q[1], q[0], h, q[1], p[0], h, p[1]);
    idx.push(v, v + 1, v + 2, v, v + 2, v + 3);
  }
  return meshOf(pos, idx);
}
export const extrudeTris = (part) => (part.polygon.length - 2) * 2 + part.polygon.length * 2;

// ASCII grid -> merged rectangles. Each run of the same solid character in a
// row is one box, and a run directly below one with the same columns and
// character extends it, so a 31×31 maze becomes a few hundred boxes, not
// a thousand cubes. Rows go back (-Z) to front (+Z), columns left (-X) to
// right (+X), centred on the part origin.
export function gridRects(grid, solid) {
  const rects = [];
  let open = new Map();
  grid.forEach((row, z) => {
    const next = new Map();
    let x = 0;
    while (x < row.length) {
      const ch = row[x];
      if (!solid.has(ch)) {
        x++;
        continue;
      }
      let x1 = x;
      while (x1 + 1 < row.length && row[x1 + 1] === ch) x1++;
      const key = `${x},${x1},${ch}`;
      let r = open.get(key);
      if (r) r.z1 = z;
      else rects.push((r = { x0: x, x1, z0: z, z1: z, ch }));
      next.set(key, r);
      x = x1 + 1;
    }
    open = next;
  });
  return rects;
}

// Which characters of a grid are solid: the keys of `colors`/`heights` when
// given, else "#".
export function gridSolid(part) {
  const keys = [...Object.keys(part.colors || {}), ...Object.keys(part.heights || {})];
  return new Set(keys.length ? keys : ['#']);
}
