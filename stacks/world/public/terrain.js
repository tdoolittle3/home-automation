// Shape of the ground for each scene (docs/world/scenes.md). Pure maths, no
// three.js: the client draws it and collides with it, and the tests (and any
// tool that needs to know where it is flat) can import it in Node.
//
// A world document picks a scene with a top-level `"scene": {"preset": ...}`.
// No scene = "meadow", the flat twilight field.

export const SCENES = ['meadow', 'mountain_valley'];

// -> { preset, error }. An unknown preset falls back to the meadow and says so.
export function sceneOf(world) {
  const s = world && world.scene;
  if (s === undefined || s === null) return { preset: 'meadow', error: null };
  if (SCENES.includes(s.preset)) return { preset: s.preset, error: null };
  return { preset: 'meadow', error: `scene.preset ${JSON.stringify(s.preset)} is unknown (have: ${SCENES.join(', ')})` };
}

// ---- mountain_valley ------------------------------------------------------
//
// A box canyon: a dead-flat floor (y = 0, where the town goes) running along
// z, walls on both sides, the big peak closing it off at -z, low hills at +z.
// The floor is exactly flat so assets keep the "everything stands on y = 0"
// rule the whole asset spec is built on.

export const VALLEY = {
  floor: { x: 45, z: 75, corner: 30 }, // half extents of the flat, rounded rectangle
  size: 520, // edge length of the terrain, centred on the origin
  cell: 8, // metres per grid cell
  treeline: 66,
};

const PEAKS = [
  { x: -8, z: -205, h: 95, r: 125 }, // the one at the end of Main Street
  { x: -175, z: -80, h: 55, r: 95 }, // the ski mountain
  { x: 168, z: -60, h: 68, r: 95 },
  { x: 158, z: 115, h: 38, r: 80 },
  { x: -165, z: 95, h: 42, r: 80 },
];

// Ski runs: tree-free white strips down the ski mountain, as [x, z] polylines.
const RUNS = [
  [[-172, -78], [-140, -62], [-112, -58], [-84, -40], [-60, -34]],
  [[-172, -78], [-146, -92], [-116, -84], [-90, -66], [-62, -58]],
];
const RUN_HALF_WIDTH = 7;

const clamp01 = (v) => Math.min(1, Math.max(0, v));
const smoothstep = (a, b, v) => {
  const t = clamp01((v - a) / (b - a));
  return t * t * (3 - 2 * t);
};

// Integer hash -> 0..1, identical in every JS engine.
export function hash2(ix, iz, seed = 0) {
  let h = Math.imul(ix | 0, 374761393) ^ Math.imul(iz | 0, 668265263) ^ Math.imul(seed | 0, 2147483647);
  h = Math.imul(h ^ (h >>> 13), 1274126177);
  return ((h ^ (h >>> 16)) >>> 0) / 4294967296;
}

// Smooth value noise, 0..1.
export function noise2(x, z, seed = 0) {
  const ix = Math.floor(x);
  const iz = Math.floor(z);
  const fx = x - ix;
  const fz = z - iz;
  const u = fx * fx * (3 - 2 * fx);
  const v = fz * fz * (3 - 2 * fz);
  const a = hash2(ix, iz, seed) * (1 - u) + hash2(ix + 1, iz, seed) * u;
  const b = hash2(ix, iz + 1, seed) * (1 - u) + hash2(ix + 1, iz + 1, seed) * u;
  return a * (1 - v) + b * v;
}

// Ridged noise, 0..1: sharp crests instead of round bumps.
function ridged(x, z) {
  let sum = 0;
  let amp = 0.55;
  let f = 1 / 85;
  for (let o = 0; o < 3; o++) {
    sum += amp * (1 - Math.abs(2 * noise2(x * f, z * f, 11 + o) - 1));
    amp *= 0.5;
    f *= 2.1;
  }
  return sum / 0.9625;
}

// Metres outside the flat floor (negative = on it).
export function valleyFloorDistance(x, z) {
  const { x: fx, z: fz, corner } = VALLEY.floor;
  const qx = Math.abs(x) - (fx - corner);
  const qz = Math.abs(z) - (fz - corner);
  return Math.hypot(Math.max(qx, 0), Math.max(qz, 0)) + Math.min(Math.max(qx, qz), 0) - corner;
}

export function valleyHeight(x, z) {
  // The noise only ever pushes the slopes outward: the floor never shrinks.
  const d = valleyFloorDistance(x, z) - 14 * noise2(x / 28, z / 28, 3);
  if (d <= 0) return 0;
  const r = ridged(x, z);
  const mouth = 1 - 0.65 * smoothstep(40, 160, z) * (1 - smoothstep(30, 120, Math.abs(x)));
  let h = smoothstep(0, 150, d) * (26 + 60 * r) * mouth;
  const lift = smoothstep(0, 70, d);
  for (const p of PEAKS) {
    const k = 1 - Math.hypot(x - p.x, z - p.z) / p.r;
    if (k > 0) h += lift * p.h * k ** 1.25 * (0.65 + 0.5 * r);
  }
  return h;
}

export function onSkiRun(x, z, margin = 0) {
  const w = RUN_HALF_WIDTH + margin;
  for (const run of RUNS)
    for (let i = 1; i < run.length; i++) {
      const [ax, az] = run[i - 1];
      const dx = run[i][0] - ax;
      const dz = run[i][1] - az;
      const t = clamp01(((x - ax) * dx + (z - az) * dz) / (dx * dx + dz * dz));
      if (Math.hypot(x - ax - t * dx, z - az - t * dz) < w) return true;
    }
  return false;
}

// Ground height of a scene; 0 everywhere for the flat ones.
export function groundHeight(preset, x, z) {
  return preset === 'mountain_valley' ? valleyHeight(x, z) : 0;
}

// The terrain as an indexed grid: { positions, indices }. Inner grid points
// are nudged sideways so the facets don't line up in rows; heights are taken
// at the nudged spot, so the flat floor stays flat.
export function valleyGrid() {
  const n = VALLEY.size / VALLEY.cell;
  const half = VALLEY.size / 2;
  const positions = new Float32Array((n + 1) * (n + 1) * 3);
  let k = 0;
  for (let j = 0; j <= n; j++)
    for (let i = 0; i <= n; i++) {
      const edge = i === 0 || j === 0 || i === n || j === n;
      const jit = edge ? 0 : VALLEY.cell * 0.6;
      const x = i * VALLEY.cell - half + (hash2(i, j, 1) - 0.5) * jit;
      const z = j * VALLEY.cell - half + (hash2(i, j, 2) - 0.5) * jit;
      positions[k++] = x;
      positions[k++] = valleyHeight(x, z);
      positions[k++] = z;
    }
  const indices = new Uint32Array(n * n * 6);
  k = 0;
  for (let j = 0; j < n; j++)
    for (let i = 0; i < n; i++) {
      const a = j * (n + 1) + i;
      const b = a + 1;
      const c = a + n + 1;
      const d = c + 1;
      // Alternate the diagonal so slopes don't all lean the same way.
      const tris = (i + j) % 2 ? [a, c, b, b, c, d] : [a, c, d, a, d, b];
      for (const t of tris) indices[k++] = t;
    }
  return { positions, indices };
}

// Height of the drawn surface (the facets, not the smooth function under
// them), so things on a slope stand on it. Looks only at the cells around the
// spot; grid points are nudged by less than a cell.
export function gridHeight({ positions: p, indices }, x, z) {
  const n = VALLEY.size / VALLEY.cell;
  const ci = Math.floor((x + VALLEY.size / 2) / VALLEY.cell);
  const cj = Math.floor((z + VALLEY.size / 2) / VALLEY.cell);
  for (let j = Math.max(0, cj - 1); j <= Math.min(n - 1, cj + 1); j++)
    for (let i = Math.max(0, ci - 1); i <= Math.min(n - 1, ci + 1); i++)
      for (let k = (j * n + i) * 6, end = k + 6; k < end; k += 3) {
        const [a, b, c] = [indices[k] * 3, indices[k + 1] * 3, indices[k + 2] * 3];
        const d = (p[b + 2] - p[c + 2]) * (p[a] - p[c]) + (p[c] - p[b]) * (p[a + 2] - p[c + 2]);
        const u = ((p[b + 2] - p[c + 2]) * (x - p[c]) + (p[c] - p[b]) * (z - p[c + 2])) / d;
        const v = ((p[c + 2] - p[a + 2]) * (x - p[c]) + (p[a] - p[c]) * (z - p[c + 2])) / d;
        if (u >= -1e-6 && v >= -1e-6 && u + v <= 1 + 1e-6) return u * p[a + 1] + v * p[b + 1] + (1 - u - v) * p[c + 1];
      }
  return valleyHeight(x, z);
}

// The triangles that need their own collider: everything that rises above the
// floor, plus what lies beyond the 400 m physics slab. The flat rest is left
// to the slab, because two coincident surfaces make feet jitter.
export function valleySlopes({ positions, indices }) {
  const out = [];
  const needs = (v) => positions[v * 3 + 1] > 0 || Math.abs(positions[v * 3]) > 199 || Math.abs(positions[v * 3 + 2]) > 199;
  for (let i = 0; i < indices.length; i += 3) {
    const t = [indices[i], indices[i + 1], indices[i + 2]];
    if (t.some(needs)) out.push(...t);
  }
  return { positions, indices: new Uint32Array(out) };
}

// Pines on the lower slopes: [{x, y, z, r (turn), and 0..1: s (height), c (shade), pick (kind)}].
// Backdrop only. `max` thins them evenly for phones.
export function valleyTrees(max = 900) {
  const out = [];
  const step = 8;
  const half = VALLEY.size / 2 - 20;
  for (let gx = -half; gx < half; gx += step)
    for (let gz = -half; gz < half; gz += step) {
      const x = gx + hash2(gx, gz, 21) * step;
      const z = gz + hash2(gx, gz, 22) * step;
      if (valleyFloorDistance(x, z) < 8 || onSkiRun(x, z, 3)) continue;
      const y = valleyHeight(x, z);
      if (y < 0.8 || y > VALLEY.treeline - 14 * noise2(x / 20, z / 20, 5)) continue;
      const slope = Math.hypot(valleyHeight(x + 3, z) - y, valleyHeight(x, z + 3) - y) / 3;
      if (slope > 1.15) continue;
      if (noise2(x / 34, z / 34, 6) < 0.36) continue; // clearings
      out.push({
        x, y, z,
        s: hash2(gx, gz, 23), pick: hash2(gx, gz, 27), r: hash2(gx, gz, 24) * 6.283, c: hash2(gx, gz, 25), k: hash2(gx, gz, 26),
      });
    }
  out.sort((a, b) => a.k - b.k);
  return out.slice(0, max);
}
