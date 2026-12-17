// Asset spec: validation + layout resolution. docs/world.md "Asset spec".
//
// Shared by the browser (public/main.js) and the server (server.mjs), so it
// must stay dependency-free: no three.js, no Rapier, no Node APIs. Everything
// here is plain data in, plain data out. Generated geometry (spec v2: mesh,
// extrude, lathe, tube, instances, repeat) comes from geom.js, which follows
// the same rule.
//
// Coordinate system (same as three.js): +Y up, +Z "front", +X "right".
// Units are metres. An asset's local origin is the centre of its footprint at
// ground level: unattached parts rest on y=0 unless they give `at`.

import {
  CURVES, IDENTITY_Q, quatFromEuler, quatMul, quatRotate, quatFromTo, lerpHex, sampleCurve, curveSampleCount,
  tangents, meshInfo, rawMesh, rawMeshTris, latheMesh, latheTris, tubeMesh, tubeTris, extrudeMesh, extrudeTris,
  triangulate, gridRects, gridSolid,
} from './geom.js';

// The v1 primitives (kept under this name: it is what v1 callers import).
export const SHAPES = ['box', 'sphere', 'cylinder', 'cone'];
// v2: generated surfaces (one mesh each) and many copies of one shape.
export const MESH_SHAPES = ['mesh', 'extrude', 'lathe', 'tube'];
// sdf: a distance function raymarched live by the client (docs/world.md
// "SDF parts"); compiled to GLSL by worldgen/sdf.py, never hand-written.
export const PART_SHAPES = [...SHAPES, ...MESH_SHAPES, 'instances', 'sdf', 'flow'];
export const REPEAT_MODES = ['linear', 'grid', 'radial', 'curve'];
export const CURVE_TYPES = Object.keys(CURVES);
export const ANCHORS = ['top', 'bottom', 'front', 'back', 'left', 'right', 'center'];
export const ALIGNS = ['center', 'bottom', 'top'];
export const BODIES = ['static', 'dynamic'];

// density kg/m³ ÷ 1000 (Rapier's density is unitless; relative values matter),
// friction, restitution (bounciness).
export const MATERIALS = {
  default: { density: 1.0, friction: 0.6, restitution: 0.2 },
  wood: { density: 0.6, friction: 0.7, restitution: 0.15 },
  stone: { density: 2.4, friction: 0.8, restitution: 0.05 },
  metal: { density: 7.8, friction: 0.4, restitution: 0.1 },
  rubber: { density: 1.1, friction: 0.9, restitution: 0.8 },
  ice: { density: 0.9, friction: 0.05, restitution: 0.05 },
};

// Budgets (docs/world.md "Budgets"). v1 capped parts at 64; v2 caps what
// actually costs a phone: unique triangles (memory, upload), instances
// (colliders, matrices) and drawn triangles (every instance copy, per
// frame). Edit here to change them: browser and server share this object.
export const LIMITS = {
  parts: 256,
  dim: [0.02, 60], // any single size / radius / height, metres
  world: 200, // |x|, |z| of a placement
  extent: 100, // |coordinate| inside an asset: vertices, instance at, curve points, polygon
  triangles: 50000, // unique triangles per asset
  partTriangles: 20000, // per mesh / extrude / lathe / tube part
  vertices: 30000, // per raw mesh
  instances: 5000, // instance copies per asset (instances + repeat + extrude grid)
  drawn: 300000, // triangles drawn per asset, every copy counted
  dynamicColliders: 256, // a dynamic body with more colliders than this is too slow
  points: 2000, // curve points / samples
  profile: 200, // lathe profile points
  polygon: 200, // extrude footprint points
  segments: [3, 64], // lathe/tube radial segments
  grid: 128, // extrude grid rows / columns
};

// Triangles of each primitive as build.js draws it (low-poly segment counts).
export const PRIMITIVE_TRIS = { box: 12, sphere: 120, cylinder: 40, cone: 30 };

// Part fields that can hold bulk data. The server moves big ones out of
// world.json into content-addressed blobs (docs/world.md "Storage"); a part
// then says `blob: "<sha256>"` and the blob's fields are merged into it.
export const BULK_KEYS = ['vertices', 'faces', 'colors', 'face_colors', 'items', 'of', 'grid', 'polygon', 'profile', 'curve', 'glsl', 'frame'];
export const BLOB_HASH = /^[0-9a-f]{64}$/;

const HEX = /^#[0-9a-fA-F]{6}$/;
const ID = /^[a-z0-9_-]{1,40}$/;

const isNum = (v) => typeof v === 'number' && Number.isFinite(v);
const isInt = (v) => Number.isInteger(v);
const isVec = (v, n) => Array.isArray(v) && v.length === n && v.every(isNum);
const isHex = (v) => typeof v === 'string' && HEX.test(v);
const isObj = (v) => !!v && typeof v === 'object' && !Array.isArray(v);
const inExtent = (v) => v.every((x) => Math.abs(x) <= LIMITS.extent);

// Half-extents of a part's axis-aligned box, before any `rotation`.
// Attachment uses these, so a rotated part attaches as if unrotated.
// (Primitives only; generated parts get theirs from their geometry.)
export function halfExtents(part) {
  const s = part.scale || [1, 1, 1];
  let h;
  switch (part.shape) {
    case 'box':
    case 'sdf':
    case 'flow':
      h = part.size.map((v) => v / 2);
      break;
    case 'sphere':
      h = [part.radius, part.radius, part.radius];
      break;
    case 'cylinder':
    case 'cone':
      h = [part.radius, part.height / 2, part.radius];
      break;
    default:
      h = [0.5, 0.5, 0.5];
  }
  return [h[0] * s[0], h[1] * s[1], h[2] * s[2]];
}

export function volume(part) {
  const [x, y, z] = halfExtents(part);
  switch (part.shape) {
    case 'box':
      return 8 * x * y * z;
    case 'sphere':
      return (4 / 3) * Math.PI * x * y * z;
    case 'cylinder':
      return Math.PI * x * z * 2 * y;
    case 'cone':
      return (Math.PI * x * z * 2 * y) / 3;
    default:
      return 0;
  }
}

// ---- blobs -------------------------------------------------------------------

// opts.blobs: a Map or a function hash -> parsed blob object (or undefined).
function blobGetter(opts) {
  const b = opts && opts.blobs;
  if (!b) return () => undefined;
  return typeof b === 'function' ? b : (h) => b.get(h);
}

// A part with its blob merged in (the part's own fields win). Returns
// {part} or {error}.
function mergeBlob(part, get) {
  if (!isObj(part) || part.blob === undefined) return { part };
  if (typeof part.blob !== 'string' || !BLOB_HASH.test(part.blob))
    return { error: 'blob must be a sha256 hex string returned by POST /api/blobs' };
  const data = get(part.blob);
  if (!data) return { error: `blob "${part.blob}" not found — POST the data to /api/blobs first, or send it inline (the server stores big inline data as a blob for you)` };
  const bad = Object.keys(data).filter((k) => !BULK_KEYS.includes(k));
  if (!isObj(data) || bad.length) return { error: `blob "${part.blob}" may only hold ${BULK_KEYS.join(', ')} (has ${bad.join(', ')})` };
  const { blob: _b, ...rest } = part;
  return { part: { ...data, ...rest } };
}

// Hashes referenced by a spec's parts.
export function blobRefs(spec) {
  const out = [];
  for (const p of (spec && Array.isArray(spec.parts) && spec.parts) || []) if (isObj(p) && typeof p.blob === 'string') out.push(p.blob);
  return out;
}

// The spec with every blob merged back inline (what a person editing it, the
// preview renderer or the graveyard wants). Missing blobs are left as refs.
export function inlineBlobs(spec, opts) {
  const get = blobGetter(opts);
  if (!spec || !Array.isArray(spec.parts) || !spec.parts.some((p) => isObj(p) && p.blob !== undefined)) return spec;
  return { ...spec, parts: spec.parts.map((p) => mergeBlob(p, get).part || p) };
}

// ---- validation --------------------------------------------------------------

function checkDim(errs, where, name, v) {
  if (!isNum(v)) errs.push(`${where}: ${name} must be a number`);
  else if (v < LIMITS.dim[0] || v > LIMITS.dim[1])
    errs.push(`${where}: ${name} ${v} outside ${LIMITS.dim[0]}..${LIMITS.dim[1]} m`);
}

function checkIntIn(errs, where, name, v, lo, hi) {
  if (!isInt(v) || v < lo || v > hi) errs.push(`${where}: ${name} must be a whole number ${lo}..${hi}`);
}

// Long lists (vertices, items) can have thousands of bad entries: report the
// first few and a count, so the model sees the pattern without a wall of text.
function listErrors(errs, where, name) {
  let n = 0;
  return {
    add(msg) {
      if (n++ < 5) errs.push(`${where}: ${name}${msg}`);
    },
    done() {
      if (n > 5) errs.push(`${where}: … and ${n - 5} more problems in ${name}`);
      return n;
    },
  };
}

function checkGradient(errs, where, g) {
  if (g !== undefined && !(Array.isArray(g) && g.length === 2 && g.every(isHex)))
    errs.push(`${where}: gradient must be two colours ["#rrggbb", "#rrggbb"] (start, end)`);
}

// Returns the number of points the curve yields (or 0 if invalid).
function checkCurve(errs, where, c, samples) {
  if (!isObj(c)) {
    errs.push(`${where}: curve must be {"type": one of ${CURVE_TYPES.join(', ')}, ...numbers} or {"points": [[x,y,z], ...]}`);
    return 0;
  }
  const before = errs.length;
  if (c.points !== undefined) {
    if (!Array.isArray(c.points) || c.points.length < 2 || c.points.length > LIMITS.points)
      errs.push(`${where}: curve.points must be a list of 2..${LIMITS.points} [x, y, z] points`);
    else {
      const le = listErrors(errs, where, 'curve.points');
      c.points.forEach((p, i) => {
        if (!isVec(p, 3)) le.add(`[${i}] must be [x, y, z]`);
        else if (!inExtent(p)) le.add(`[${i}] outside ±${LIMITS.extent} m`);
      });
      le.done();
    }
    if (c.closed !== undefined && typeof c.closed !== 'boolean') errs.push(`${where}: curve.closed must be true or false`);
    return errs.length > before ? 0 : c.points.length;
  }
  if (!CURVE_TYPES.includes(c.type)) {
    errs.push(`${where}: curve.type must be one of ${CURVE_TYPES.join(', ')} (or give curve.points). Arbitrary formulas are not supported: sample them into points`);
    return 0;
  }
  const opt = (k, fn) => c[k] !== undefined && fn();
  if (c.type === 'lissajous') {
    if (!isVec(c.size, 3)) errs.push(`${where}: lissajous needs size [x, y, z] (full widths, metres)`);
    else c.size.forEach((v, k) => checkDim(errs, where, `curve.size[${k}]`, v));
    for (const k of ['a', 'b', 'c']) opt(k, () => checkIntIn(errs, where, `curve.${k} (frequency)`, c[k], 1, 20));
    opt('phase', () => !isNum(c.phase) && errs.push(`${where}: curve.phase must be degrees`));
  } else {
    checkDim(errs, where, 'curve.radius', c.radius);
  }
  if (c.type === 'helix') {
    if (!isNum(c.height) || c.height < 0 || c.height > LIMITS.dim[1]) errs.push(`${where}: helix needs height 0..${LIMITS.dim[1]} m`);
  }
  if (c.type === 'spiral') opt('height', () => (!isNum(c.height) || Math.abs(c.height) > LIMITS.dim[1]) && errs.push(`${where}: curve.height must be -60..60 m`));
  if (c.type === 'helix' || c.type === 'spiral')
    opt('turns', () => (!isNum(c.turns) || c.turns <= 0 || c.turns > 50) && errs.push(`${where}: curve.turns must be a number above 0, max 50`));
  if (c.type === 'torus_knot') {
    for (const k of ['p', 'q']) opt(k, () => checkIntIn(errs, where, `curve.${k}`, c[k], 1, 20));
    opt('minor', () => checkDim(errs, where, 'curve.minor', c.minor));
  }
  opt('samples', () => checkIntIn(errs, where, 'curve.samples', c.samples, 2, LIMITS.points));
  if (errs.length > before) return 0;
  const n = samples || curveSampleCount(c);
  if (n > LIMITS.points) {
    errs.push(`${where}: curve gives ${n} samples, max ${LIMITS.points} — set samples lower`);
    return 0;
  }
  return n;
}

// ---- sdf GLSL ------------------------------------------------------------------
// The GLSL in an sdf part runs on every viewer's GPU, so it must be exactly
// what worldgen/sdf.py emits: user names are v_/f_ prefixed, loops are
// `for (int _iN = 0; _iN < K; _iN++)` with K <= 16, and nothing else (no
// uniforms, textures, preprocessor, discard, gl_ built-ins) gets through.
export const SDF_GLSL_MAX = 24000;
const SDF_WORDS = new Set([
  'float', 'int', 'vec2', 'vec3', 'for', 'return', 'p', 'uTime', 'sdfMain', 'colorMain', 'curveMain', 'radiusMain',
  'abs', 'sign', 'floor', 'ceil', 'fract', 'sqrt', 'sin', 'cos', 'tan', 'asin', 'acos', 'atan', 'exp', 'log',
  'pow', 'min', 'max', 'mod', 'clamp', 'mix', 'step', 'smoothstep', 'length', 'distance', 'dot', 'cross',
  'normalize', 'radians',
]);
const SDF_TOKEN = /\s+|[A-Za-z_][A-Za-z0-9_]*|\d+\.\d+(?:e[+-]?\d+)?|\d+|&&|\|\||[<>=!]=|\+\+|[-+*\/(){};,.?:<>=!]/y;
export function sdfGlslErrors(glsl) {
  const errs = glslErrors(glsl, 'worldgen/sdf.py');
  if (typeof glsl === 'string' && glsl.length && !/\bfloat sdfMain\(vec3 p\)/.test(glsl)) errs.push('glsl: missing float sdfMain(vec3 p)');
  return errs;
}

// A flow part's GLSL (worldgen/vibe.py): the same language and whitelist,
// entry points curveMain / radiusMain (/ colorMain) of (strand i, s 0..1).
export function flowGlslErrors(glsl) {
  const errs = glslErrors(glsl, 'worldgen/vibe.py');
  if (typeof glsl !== 'string' || !glsl.length) return errs;
  if (/\bsdfMain\b/.test(glsl)) errs.push('glsl: a flow part has no sdfMain');
  if (!/\bvec3 curveMain\(float v_i, float v_s\)/.test(glsl)) errs.push('glsl: missing vec3 curveMain(float v_i, float v_s)');
  if (!/\bfloat radiusMain\(float v_i, float v_s\)/.test(glsl)) errs.push('glsl: missing float radiusMain(float v_i, float v_s)');
  const col = glsl.match(/\bcolorMain\(/g) || [];
  if (col.length && !/\bvec3 colorMain\(float v_i, float v_s\)/.test(glsl)) errs.push('glsl: colorMain must be vec3 colorMain(float v_i, float v_s)');
  return errs;
}

// Triangles of a flow part as build.js draws it: a capped tube per strand.
export function flowTris(p) {
  return p.sides.reduce((s, n) => s + (p.samples - 1) * n * 2 + 2 * n, 0);
}

function glslErrors(glsl, maker) {
  if (typeof glsl !== 'string' || !glsl.length) return [`glsl must be the string ${maker} produced`];
  if (glsl.length > SDF_GLSL_MAX) return [`glsl is ${glsl.length} characters, max ${SDF_GLSL_MAX}`];
  const errs = [];
  SDF_TOKEN.lastIndex = 0;
  let prev = '';
  let depth = 0;
  while (SDF_TOKEN.lastIndex < glsl.length) {
    const at = SDF_TOKEN.lastIndex;
    const m = SDF_TOKEN.exec(glsl);
    if (!m || m.index !== at) {
      errs.push(`glsl: unexpected character ${JSON.stringify(glsl[at])} at ${at}`);
      break;
    }
    const tok = m[0];
    if (/^\s/.test(tok)) continue;
    if (/^[A-Za-z_]/.test(tok)) {
      const ok = prev === '.' ? /^[xyzrgb]{1,3}$/.test(tok) : SDF_WORDS.has(tok) || /^[vf]_[A-Za-z0-9_]+$/.test(tok) || /^_i\d+$/.test(tok);
      if (!ok || tok.includes('__')) errs.push(`glsl: name "${tok}" is not allowed`);
    }
    if (tok === '{') depth++;
    if (tok === '}') depth--;
    if (depth < 0) errs.push('glsl: unbalanced braces');
    prev = tok;
    if (errs.length > 4) break;
  }
  if (depth !== 0) errs.push('glsl: unbalanced braces');
  const loops = glsl.match(/\bfor\b[^{]*/g) || [];
  for (const l of loops) {
    const m = /^for \(int (_i\d+) = 0; (_i\d+) < (\d+); (_i\d+)\+\+\) $/.exec(l);
    if (!m || m[1] !== m[2] || m[1] !== m[4] || +m[3] < 1 || +m[3] > 16) errs.push(`glsl: loop "${l.trim()}" is not a bounded for (int _iN = 0; _iN < 1..16; _iN++)`);
  }
  return errs;
}

// Shape-specific checks. `p` is the part (blob merged) or an instances `of`.
// Returns {tris, inst, colliders} for the budget, or null when invalid.
function checkShape(errs, where, p, inOf) {
  const before = errs.length;
  const done = (tris, inst = 0, colliders = 1) => (errs.length > before ? null : { tris, inst, colliders });
  switch (p.shape) {
    case 'box':
      if (!isVec(p.size, 3)) errs.push(`${where}: box needs size [x, y, z]`);
      else p.size.forEach((v, k) => checkDim(errs, where, `size[${k}]`, v));
      return done(PRIMITIVE_TRIS.box);
    case 'sphere':
    case 'cylinder':
    case 'cone':
      checkDim(errs, where, 'radius', p.radius);
      if (p.shape !== 'sphere') checkDim(errs, where, 'height', p.height);
      return done(PRIMITIVE_TRIS[p.shape]);

    case 'mesh': {
      const nv = Array.isArray(p.vertices) ? p.vertices.length : 0;
      if (!Array.isArray(p.vertices) || nv < 3 || nv > LIMITS.vertices)
        errs.push(`${where}: mesh needs vertices: a list of 3..${LIMITS.vertices} [x, y, z] points`);
      else {
        const le = listErrors(errs, where, 'vertices');
        p.vertices.forEach((v, i) => {
          if (!isVec(v, 3)) le.add(`[${i}] must be [x, y, z]`);
          else if (!inExtent(v)) le.add(`[${i}] outside ±${LIMITS.extent} m`);
        });
        le.done();
      }
      if (!Array.isArray(p.faces) || p.faces.length === 0) {
        errs.push(`${where}: mesh needs faces: a list of [i, j, k] triangles (or [i, j, k, l] quads) indexing vertices from 0`);
        return null;
      }
      const le = listErrors(errs, where, 'faces');
      p.faces.forEach((f, i) => {
        if (!Array.isArray(f) || (f.length !== 3 && f.length !== 4) || !f.every((k) => isInt(k) && k >= 0 && k < nv))
          le.add(`[${i}] must be 3 or 4 vertex indices 0..${Math.max(0, nv - 1)}`);
      });
      le.done();
      if (p.colors !== undefined && p.face_colors !== undefined) errs.push(`${where}: give colors (per vertex) or face_colors (per face), not both`);
      for (const [k, want] of [['colors', nv], ['face_colors', p.faces.length]])
        if (p[k] !== undefined && !(Array.isArray(p[k]) && p[k].length === want && p[k].every(isHex)))
          errs.push(`${where}: ${k} must be a list of ${want} "#rrggbb" colours (one per ${k === 'colors' ? 'vertex' : 'face'})`);
      if (errs.length > before) return null;
      return done(rawMeshTris(p));
    }

    case 'extrude': {
      if ((p.polygon === undefined) === (p.grid === undefined)) {
        errs.push(`${where}: extrude needs polygon [[x, z], ...] (a footprint) OR grid ["#  #", ...] (ASCII walls), not both`);
        return null;
      }
      if (p.polygon !== undefined) {
        checkDim(errs, where, 'height', p.height);
        if (!Array.isArray(p.polygon) || p.polygon.length < 3 || p.polygon.length > LIMITS.polygon) {
          errs.push(`${where}: polygon must be a list of 3..${LIMITS.polygon} [x, z] points (the footprint, seen from above)`);
          return null;
        }
        if (!p.polygon.every((q) => isVec(q, 2) && inExtent(q))) {
          errs.push(`${where}: every polygon point must be [x, z] within ±${LIMITS.extent} m`);
          return null;
        }
        if (!triangulate(p.polygon)) errs.push(`${where}: polygon must be a simple outline: no edge may cross another, and it needs some area`);
        return done(extrudeTris(p));
      }
      if (inOf) {
        errs.push(`${where}: an extrude grid is already many boxes; it can't be the shape of instances`);
        return null;
      }
      const g = p.grid;
      if (!Array.isArray(g) || g.length < 1 || g.length > LIMITS.grid || !g.every((r) => typeof r === 'string' && r.length <= LIMITS.grid)) {
        errs.push(`${where}: grid must be a list of 1..${LIMITS.grid} strings (rows, back to front), each up to ${LIMITS.grid} characters`);
        return null;
      }
      checkDim(errs, where, 'height', p.height);
      if (p.cell !== undefined) checkDim(errs, where, 'cell', p.cell);
      for (const k of ['colors', 'heights']) {
        if (p[k] === undefined) continue;
        if (!isObj(p[k]) || Object.keys(p[k]).some((ch) => ch.length !== 1 || ch === ' ')) {
          errs.push(`${where}: ${k} must map single grid characters to ${k === 'colors' ? '"#rrggbb"' : 'heights in metres'}, like {"#": ${k === 'colors' ? '"#888888"' : '3'}}`);
          continue;
        }
        for (const [ch, v] of Object.entries(p[k]))
          if (k === 'colors' ? !isHex(v) : !(isNum(v) && v >= LIMITS.dim[0] && v <= LIMITS.dim[1]))
            errs.push(`${where}: ${k}["${ch}"] must be ${k === 'colors' ? '"#rrggbb"' : `${LIMITS.dim[0]}..${LIMITS.dim[1]} m`}`);
      }
      if (errs.length > before) return null;
      const n = gridRects(g, gridSolid(p)).length;
      if (n === 0) errs.push(`${where}: grid has no solid cells (solid = "#", or the keys of colors/heights)`);
      return done(PRIMITIVE_TRIS.box, n, n);
    }

    case 'lathe': {
      if (!Array.isArray(p.profile) || p.profile.length < 2 || p.profile.length > LIMITS.profile) {
        errs.push(`${where}: lathe needs profile: a list of 2..${LIMITS.profile} [radius, y] points, bottom to top`);
        return null;
      }
      if (!p.profile.every((q) => isVec(q, 2) && q[0] >= 0 && q[0] <= LIMITS.dim[1] && Math.abs(q[1]) <= LIMITS.extent))
        errs.push(`${where}: every profile point must be [radius 0..${LIMITS.dim[1]}, y within ±${LIMITS.extent}]`);
      else if (!p.profile.some((q) => q[0] > 0)) errs.push(`${where}: profile needs at least one point with radius > 0`);
      if (p.segments !== undefined) checkIntIn(errs, where, 'segments', p.segments, ...LIMITS.segments);
      if (p.angle !== undefined && !(isNum(p.angle) && p.angle > 0 && p.angle <= 360)) errs.push(`${where}: angle must be degrees 1..360`);
      checkGradient(errs, where, p.gradient);
      return errs.length > before ? null : done(latheTris(p));
    }

    case 'tube': {
      checkDim(errs, where, 'radius', p.radius);
      if (p.radius_end !== undefined) checkDim(errs, where, 'radius_end', p.radius_end);
      if (p.segments !== undefined) checkIntIn(errs, where, 'segments', p.segments, 3, 32);
      if (p.samples !== undefined) checkIntIn(errs, where, 'samples', p.samples, 2, LIMITS.points);
      checkGradient(errs, where, p.gradient);
      const n = checkCurve(errs, where, p.curve, Array.isArray(p.curve?.points) ? 0 : p.samples);
      return errs.length > before || !n ? null : done(tubeTris(p));
    }

    case 'sdf': {
      if (inOf) {
        errs.push(`${where}: an sdf part can't be copied by instances`);
        return null;
      }
      if (!isVec(p.size, 3)) errs.push(`${where}: sdf needs size [x, y, z] (the box it is raymarched in)`);
      else p.size.forEach((v, k) => checkDim(errs, where, `size[${k}]`, v));
      for (const e of sdfGlslErrors(p.glsl)) errs.push(`${where}: ${e}`);
      if (p.step !== undefined && !(isNum(p.step) && p.step >= 0.05 && p.step <= 1)) errs.push(`${where}: step must be 0.05..1 (raymarch step scale)`);
      if (p.collider !== false) errs.push(`${where}: an sdf part has no collider of its own: set collider: false (worldgen/sdf.py adds a mesh that collides)`);
      if (p.scale !== undefined) errs.push(`${where}: an sdf part can't be scaled (it would bend its distances); scale inside the formula`);
      if (p.repeat !== undefined) errs.push(`${where}: an sdf part can't repeat; use repeat() inside the formula`);
      if (p.mesh !== undefined && (typeof p.mesh !== 'string' || !ID.test(p.mesh))) errs.push(`${where}: mesh must be the id of the part that stands in for it`);
      return done(PRIMITIVE_TRIS.box, 0, 0);
    }

    case 'flow': {
      // Animated tubes (docs/world.md "Flow parts"): worldgen/vibe.py's GLSL
      // moves a tube template every frame; hidden stand-in meshes collide.
      if (inOf) {
        errs.push(`${where}: a flow part can't be copied by instances`);
        return null;
      }
      if (!isVec(p.size, 3)) errs.push(`${where}: flow needs size [x, y, z] (the box its animation stays in)`);
      else p.size.forEach((v, k) => checkDim(errs, where, `size[${k}]`, v));
      for (const e of flowGlslErrors(p.glsl)) errs.push(`${where}: ${e}`);
      checkIntIn(errs, where, 'strands', p.strands, 1, 256); // draw_curves sends <= 16, grow_fractal <= 256
      checkIntIn(errs, where, 'samples', p.samples, 2, LIMITS.points);
      if (!Array.isArray(p.sides) || p.sides.length !== p.strands || !p.sides.every((n) => Number.isInteger(n) && n >= 3 && n <= 32))
        errs.push(`${where}: sides must list one whole number 3..32 per strand`);
      const want = Number.isInteger(p.strands) && Number.isInteger(p.samples) ? p.strands * p.samples * 3 : -1;
      if (!Array.isArray(p.frame) || p.frame.length !== want || !p.frame.every((v) => isNum(v) && Math.abs(v) <= 1.01))
        errs.push(`${where}: frame must be strands x samples x 3 rest normals (unit vectors)`);
      if (p.collider !== false) errs.push(`${where}: a flow part has no collider of its own: set collider: false (worldgen/vibe.py adds meshes that collide)`);
      if (p.scale !== undefined) errs.push(`${where}: a flow part can't be scaled; worldgen/vibe.py fits it`);
      if (p.repeat !== undefined) errs.push(`${where}: a flow part can't repeat`);
      if (p.meshes !== undefined && !(Array.isArray(p.meshes) && p.meshes.every((m) => typeof m === 'string' && ID.test(m))))
        errs.push(`${where}: meshes must list the ids of the parts that stand in for it`);
      // facet: flat-shaded (low poly) instead of smooth; older parts have none
      if (p.facet !== undefined && typeof p.facet !== 'boolean') errs.push(`${where}: facet must be true or false`);
      if (errs.length > before) return null;
      return done(flowTris(p), 0, 0);
    }

    case 'instances': {
      if (inOf) {
        errs.push(`${where}: instances can't nest`);
        return null;
      }
      const of = p.of;
      let base = null;
      if (!isObj(of) || !PART_SHAPES.includes(of.shape) || of.shape === 'instances')
        errs.push(`${where}: instances need of: {shape: ${[...SHAPES, 'mesh', 'lathe', 'tube', 'extrude'].join(' | ')}, ...its fields} — the one shape to copy`);
      else {
        for (const k of ['at', 'attach', 'repeat', 'blob'])
          if (of[k] !== undefined) errs.push(`${where}: of.${k} isn't allowed: "of" is only the shape; positions go in items`);
        if (of.color !== undefined && !isHex(of.color)) errs.push(`${where}: of.color must be "#rrggbb"`);
        base = checkShape(errs, `${where}.of`, of, true);
      }
      if (!Array.isArray(p.items) || p.items.length < 1 || p.items.length > LIMITS.instances) {
        errs.push(`${where}: items must be a list of 1..${LIMITS.instances} copies like {"at": [x, y, z], "rotation"?: [x, y, z], "scale"?: 1.5 or [x, y, z], "color"?: "#rrggbb"}`);
        return null;
      }
      const le = listErrors(errs, where, 'items');
      p.items.forEach((it, i) => {
        if (!isObj(it)) return le.add(`[${i}] must be an object {at, rotation?, scale?, color?}`);
        if (!isVec(it.at, 3)) le.add(`[${i}].at must be [x, y, z]`);
        else if (!inExtent(it.at)) le.add(`[${i}].at outside ±${LIMITS.extent} m`);
        if (it.rotation !== undefined && !isVec(it.rotation, 3)) le.add(`[${i}].rotation must be [x, y, z] degrees`);
        if (it.scale !== undefined) {
          const s = isNum(it.scale) ? [it.scale] : it.scale;
          if (!(Array.isArray(s) && (s.length === 1 || s.length === 3) && s.every((v) => isNum(v) && v > 0 && v <= 20)))
            le.add(`[${i}].scale must be a number or [x, y, z], each above 0, max 20`);
        }
        if (it.color !== undefined && !isHex(it.color)) le.add(`[${i}].color must be "#rrggbb"`);
      });
      le.done();
      return errs.length > before || !base ? null : done(base.tris, p.items.length, p.items.length);
    }
  }
  errs.push(`${where}: shape must be one of ${PART_SHAPES.join(', ')}`);
  return null;
}

// Number of copies a valid `repeat` makes (0 when invalid).
function checkRepeat(errs, where, r) {
  const before = errs.length;
  if (!isObj(r) || !REPEAT_MODES.includes(r.mode)) {
    errs.push(`${where}: repeat.mode must be one of ${REPEAT_MODES.join(', ')}`);
    return 0;
  }
  let n = 0;
  if (r.mode === 'grid') {
    if (!(Array.isArray(r.count) && r.count.length === 3 && r.count.every((v) => isInt(v) && v >= 1)))
      errs.push(`${where}: repeat grid needs count [nx, ny, nz] (whole numbers ≥ 1; ny = 1 for a flat grid)`);
    else n = r.count[0] * r.count[1] * r.count[2];
  } else {
    checkIntIn(errs, where, 'repeat.count', r.count, 1, LIMITS.instances);
    n = r.count;
  }
  if (r.mode === 'linear' || r.mode === 'grid') {
    if (!isVec(r.step, 3) || !inExtent(r.step)) errs.push(`${where}: repeat ${r.mode} needs step [x, y, z] (metres between copies)`);
  }
  if (r.mode === 'radial') {
    if (!isNum(r.radius) || r.radius < 0 || r.radius > LIMITS.extent) errs.push(`${where}: repeat radial needs radius 0..${LIMITS.extent} m`);
    if (r.axis !== undefined && !['x', 'y', 'z'].includes(r.axis)) errs.push(`${where}: repeat.axis must be "x", "y" or "z"`);
    for (const k of ['start', 'end']) if (r[k] !== undefined && !isNum(r[k])) errs.push(`${where}: repeat.${k} must be degrees`);
    if (r.face !== undefined && typeof r.face !== 'boolean') errs.push(`${where}: repeat.face must be true or false`);
  }
  if (r.mode === 'curve') {
    checkCurve(errs, where, r.curve, 1);
    if (r.align !== undefined && typeof r.align !== 'boolean') errs.push(`${where}: repeat.align must be true or false`);
  }
  if (r.rotate_step !== undefined && !isVec(r.rotate_step, 3)) errs.push(`${where}: repeat.rotate_step must be [x, y, z] degrees added per copy`);
  if (r.scale_step !== undefined && !(isNum(r.scale_step) && r.scale_step >= 0.5 && r.scale_step <= 2))
    errs.push(`${where}: repeat.scale_step must be 0.5..2 (each copy = previous × scale_step)`);
  if (r.colors !== undefined && r.gradient !== undefined) errs.push(`${where}: give repeat.colors (cycled) or repeat.gradient (start→end), not both`);
  if (r.colors !== undefined && !(Array.isArray(r.colors) && r.colors.length >= 1 && r.colors.length <= 64 && r.colors.every(isHex)))
    errs.push(`${where}: repeat.colors must be a list of 1..64 "#rrggbb" colours (cycled over the copies)`);
  checkGradient(errs, where, r.gradient);
  if (n > LIMITS.instances) errs.push(`${where}: repeat makes ${n} copies, max ${LIMITS.instances}`);
  return errs.length > before ? 0 : n;
}

// Returns a list of human-readable errors; empty means valid. Messages are
// written for the model that produced the spec to read and fix.
// opts.blobs: lookup for parts that reference a blob (server / browser).
export function validateSpec(spec, landmarks = {}, opts = {}) {
  const errs = [];
  if (!spec || typeof spec !== 'object') return ['spec must be an object'];
  if (typeof spec.name !== 'string' || !ID.test(spec.name))
    errs.push('name: required, lowercase letters/digits/_/- only, max 40 chars');
  const where0 = spec.name || 'asset';
  const get = blobGetter(opts);

  const p = spec.placement;
  if (!p || typeof p !== 'object') errs.push(`${where0}: placement is required`);
  else {
    if (p.near !== undefined) {
      if (!(p.near in landmarks))
        errs.push(`${where0}: placement.near "${p.near}" is not a landmark (have: ${Object.keys(landmarks).join(', ') || 'none'})`);
    } else if (!isVec(p.at, 2)) {
      errs.push(`${where0}: placement needs "near" (a landmark) or "at" [x, z]`);
    } else if (p.at.some((v) => Math.abs(v) > LIMITS.world)) {
      errs.push(`${where0}: placement.at outside ±${LIMITS.world} m`);
    }
    if (p.offset !== undefined && !isVec(p.offset, 3)) errs.push(`${where0}: placement.offset must be [x, y, z]`);
    if (p.rotate_y !== undefined && !isNum(p.rotate_y)) errs.push(`${where0}: placement.rotate_y must be degrees`);
  }

  if (!Array.isArray(spec.parts) || spec.parts.length === 0) {
    errs.push(`${where0}: parts must be a non-empty list`);
    return errs;
  }
  if (spec.parts.length > LIMITS.parts)
    errs.push(`${where0}: ${spec.parts.length} parts, max ${LIMITS.parts} — for many copies of one shape use repeat, instances or an extrude grid (one part each)`);

  const seen = new Set();
  const total = { tris: 0, inst: 0, drawn: 0, colliders: 0 };
  spec.parts.forEach((raw, i) => {
    const where = `${where0}.parts[${i}]${raw && raw.id ? ` (${raw.id})` : ''}`;
    if (!raw || typeof raw !== 'object') {
      errs.push(`${where}: must be an object`);
      return;
    }
    if (typeof raw.id !== 'string' || !ID.test(raw.id)) errs.push(`${where}: id required (lowercase, _ or -)`);
    else if (seen.has(raw.id)) errs.push(`${where}: duplicate id "${raw.id}"`);
    const merged = mergeBlob(raw, get);
    if (merged.error) {
      errs.push(`${where}: ${merged.error}`);
      if (typeof raw.id === 'string') seen.add(raw.id);
      return;
    }
    const part = merged.part;

    const many = part.shape === 'instances' || (part.shape === 'extrude' && part.grid !== undefined);
    const cost = PART_SHAPES.includes(part.shape) ? checkShape(errs, where, part, false) : (errs.push(`${where}: shape must be one of ${PART_SHAPES.join(', ')}`), null);
    if (cost && MESH_SHAPES.includes(part.shape) && !many && cost.tris > LIMITS.partTriangles)
      errs.push(`${where}: ${cost.tris} triangles, max ${LIMITS.partTriangles} per part — use fewer segments/samples/faces`);

    let copies = 1;
    if (part.repeat !== undefined) {
      if (many) errs.push(`${where}: repeat can't be used on ${part.shape === 'instances' ? 'instances' : 'an extrude grid'} (it is already many copies)`);
      else copies = checkRepeat(errs, where, part.repeat);
    }
    if (cost && copies) {
      total.tris += cost.tris;
      const n = part.repeat !== undefined && !many ? copies : cost.inst;
      total.inst += n;
      total.drawn += cost.tris * Math.max(1, n);
      if (part.collider !== false) total.colliders += n || 1;
    }

    // Looks vs physics (docs/world.md "visible / collider"): a generated
    // organic mesh can skip its own collider (collider: false) and carry a few
    // invisible primitives (visible: false) that collide like the shape.
    for (const k of ['visible', 'collider'])
      if (part[k] !== undefined && typeof part[k] !== 'boolean') errs.push(`${where}: ${k} must be true or false`);
    if (part.visible === false && part.collider === false)
      errs.push(`${where}: visible false AND collider false: the part would neither show nor collide — drop one`);

    if (part.scale !== undefined) {
      if (many) errs.push(`${where}: scale isn't used on ${part.shape === 'instances' ? 'instances (give each item a scale)' : 'an extrude grid (use cell and height)'}`);
      else if (!isVec(part.scale, 3) || part.scale.some((v) => v <= 0 || v > 20))
        errs.push(`${where}: scale must be [x, y, z], each 0..20`);
    }
    if (part.rotation !== undefined && !isVec(part.rotation, 3)) errs.push(`${where}: rotation must be [x, y, z] degrees`);
    if (part.color !== undefined && !isHex(part.color)) errs.push(`${where}: color must be "#rrggbb"`);

    if (part.attach !== undefined && part.at !== undefined) errs.push(`${where}: use attach or at, not both`);
    if (part.at !== undefined && !isVec(part.at, 3)) errs.push(`${where}: at must be [x, y, z] (local, metres)`);
    if (part.attach !== undefined) {
      const a = part.attach;
      if (!a || typeof a !== 'object') errs.push(`${where}: attach must be an object`);
      else {
        if (!seen.has(a.to))
          errs.push(`${where}: attach.to "${a.to}" must name a part listed EARLIER in parts`);
        if (!ANCHORS.includes(a.anchor)) errs.push(`${where}: attach.anchor must be one of ${ANCHORS.join(', ')}`);
        if (a.align !== undefined && !ALIGNS.includes(a.align)) errs.push(`${where}: attach.align must be one of ${ALIGNS.join(', ')}`);
        if (a.offset !== undefined && !isVec(a.offset, 3)) errs.push(`${where}: attach.offset must be [x, y, z]`);
      }
    }
    if (typeof raw.id === 'string') seen.add(raw.id);
  });

  if (total.tris > LIMITS.triangles)
    errs.push(`${where0}: ${total.tris} triangles, max ${LIMITS.triangles} per asset — lower segments/samples, or reuse one shape with instances/repeat (copies cost no extra unique triangles)`);
  if (total.inst > LIMITS.instances) errs.push(`${where0}: ${total.inst} instance copies, max ${LIMITS.instances} per asset`);
  if (total.drawn > LIMITS.drawn)
    errs.push(`${where0}: ${total.drawn} triangles drawn (copies × their shape), max ${LIMITS.drawn} — copy a simpler shape or make fewer copies`);

  // Who made the asset: free provenance, set by programs that write through
  // the API (worldsmith stamps "hermes" so it only edits/removes its own
  // builds unless told otherwise). Absent = hand-made or seed.
  if (spec.created_by !== undefined && !(typeof spec.created_by === 'string' && ID.test(spec.created_by)))
    errs.push(`${where0}: created_by must be a short id like "hermes" (lowercase letters/digits/_/-, max 40 chars)`);

  // Set by the server when an asset is shot to pieces (docs/world.md
  // "Shooting"). A destroyed asset is kept in world.json but not built;
  // deleting the field (or POST /api/assets/:name/restore) brings it back.
  const d = spec.destroyed;
  if (d !== undefined) {
    if (!d || typeof d !== 'object' || Array.isArray(d))
      errs.push(`${where0}: destroyed must be an object {at, by} (the server sets it when an asset is shot to pieces; remove it to restore)`);
    else {
      if (typeof d.at !== 'string' || !Number.isFinite(Date.parse(d.at)))
        errs.push(`${where0}: destroyed.at must be an ISO timestamp like "2026-11-28T17:00:00.000Z"`);
      if (d.by !== undefined && !(typeof d.by === 'string' && d.by.length <= 40))
        errs.push(`${where0}: destroyed.by must be a short string (max 40 chars)`);
    }
  }

  const ph = spec.physics;
  if (ph !== undefined) {
    if (!ph || typeof ph !== 'object') errs.push(`${where0}: physics must be an object`);
    else {
      if (ph.body !== undefined && !BODIES.includes(ph.body)) errs.push(`${where0}: physics.body must be one of ${BODIES.join(', ')}`);
      if (ph.material !== undefined && !(ph.material in MATERIALS))
        errs.push(`${where0}: physics.material must be one of ${Object.keys(MATERIALS).join(', ')}`);
      if (ph.mass !== undefined && !(isNum(ph.mass) && ph.mass > 0 && ph.mass <= 10000)) errs.push(`${where0}: physics.mass must be 0..10000 kg`);
      for (const k of ['bounciness', 'friction'])
        if (ph[k] !== undefined && !(isNum(ph[k]) && ph[k] >= 0 && ph[k] <= 2)) errs.push(`${where0}: physics.${k} must be 0..2`);
      if (ph.body === 'dynamic' && total.colliders === 0 && spec.parts.some((q) => q && q.collider === false))
        errs.push(`${where0}: a dynamic body needs at least one part with a collider (every part has collider: false), or it falls through the ground`);
      if (ph.body === 'dynamic' && total.colliders > LIMITS.dynamicColliders)
        errs.push(`${where0}: a dynamic body can have at most ${LIMITS.dynamicColliders} colliders (each part, instance or repeat copy is one; this has ${total.colliders}) — make it static, or use fewer copies`);
    }
  }
  return errs;
}

// ---- generated geometry --------------------------------------------------------

// Geometry generation is the expensive step, and the same part is resolved
// again on every world reload (browser) and every load/write (server). Cache
// by the part's generation-relevant content; a blob ref is a content hash,
// so it keys as well as the data would. Small on purpose: 48 big meshes is
// tens of MB.
const baseCache = new Map();
const BASE_CACHE_MAX = 48;
const NOT_GEOMETRY = new Set(['id', 'at', 'attach', 'color', 'rotation', 'scale', 'repeat', 'visible', 'collider']);

function genKey(raw) {
  const o = {};
  for (const k of Object.keys(raw).sort()) if (!NOT_GEOMETRY.has(k)) o[k] = raw[k];
  return JSON.stringify(o);
}

// The shape a part (or an instances `of`) draws, at its own origin, unscaled:
// {shape, size|radius|height (primitives), geom (generated), center, half,
// tris, volume}.
function makeBase(desc, key) {
  if (SHAPES.includes(desc.shape)) {
    const prim = { shape: desc.shape, size: desc.size, radius: desc.radius, height: desc.height };
    return { ...prim, geom: null, center: [0, 0, 0], half: halfExtents(prim), tris: PRIMITIVE_TRIS[desc.shape], volume: volume(prim) };
  }
  const hit = baseCache.get(key);
  if (hit) {
    baseCache.delete(key);
    baseCache.set(key, hit);
    return hit;
  }
  const geom =
    desc.shape === 'mesh' ? rawMesh(desc) : desc.shape === 'lathe' ? latheMesh(desc) : desc.shape === 'tube' ? tubeMesh(desc) : extrudeMesh(desc);
  const info = meshInfo(geom);
  const base = {
    shape: desc.shape,
    geom,
    center: info.min.map((v, k) => (v + info.max[k]) / 2),
    half: info.min.map((v, k) => (info.max[k] - v) / 2),
    tris: info.tris,
    volume: info.volume,
  };
  baseCache.set(key, base);
  if (baseCache.size > BASE_CACHE_MAX) baseCache.delete(baseCache.keys().next().value);
  return base;
}

const scaleVec = (s) => (s === undefined ? [1, 1, 1] : typeof s === 'number' ? [s, s, s] : s.length === 1 ? [s[0], s[0], s[0]] : s);
const isIdentity = (q) => q[0] === 0 && q[1] === 0 && q[2] === 0;

// Copies of an instances part / extrude grid / repeated part, relative to the
// part's origin: [{p: [x,y,z], q: quaternion, s: [x,y,z], c: "#rrggbb"|null}].
function makeCopies(part) {
  if (part.shape === 'instances')
    return part.items.map((it) => ({
      p: [...it.at],
      q: it.rotation ? quatFromEuler(it.rotation) : IDENTITY_Q,
      s: scaleVec(it.scale),
      c: it.color || null,
    }));

  if (part.shape === 'extrude' && part.grid) {
    const cell = part.cell ?? 1;
    const cols = Math.max(...part.grid.map((r) => r.length));
    const rows = part.grid.length;
    return gridRects(part.grid, gridSolid(part)).map((r) => {
      const h = (part.heights && part.heights[r.ch]) ?? part.height;
      return {
        p: [((r.x0 + r.x1 + 1) / 2 - cols / 2) * cell, h / 2, ((r.z0 + r.z1 + 1) / 2 - rows / 2) * cell],
        q: IDENTITY_Q,
        s: [(r.x1 - r.x0 + 1) * cell, h, (r.z1 - r.z0 + 1) * cell],
        c: (part.colors && part.colors[r.ch]) || null,
      };
    });
  }

  // repeat: copy k = arrangement offset, then (arrangement turn × step turn ×
  // the part's own rotation), scale = part scale × scale_step^k.
  const r = part.repeat;
  const q0 = part.rotation ? quatFromEuler(part.rotation) : IDENTITY_Q;
  const s0 = part.scale || [1, 1, 1];
  const slots = []; // [offset, turn]
  if (r.mode === 'linear') for (let k = 0; k < r.count; k++) slots.push([r.step.map((v) => v * k), IDENTITY_Q]);
  else if (r.mode === 'grid') {
    const [nx, ny, nz] = r.count;
    for (let j = 0; j < ny; j++)
      for (let l = 0; l < nz; l++) for (let i = 0; i < nx; i++) slots.push([[i * r.step[0], j * r.step[1], l * r.step[2]], IDENTITY_Q]);
  } else if (r.mode === 'radial') {
    const a0 = r.start ?? 0;
    const a1 = r.end ?? a0 + 360;
    const full = Math.abs(a1 - a0) >= 360;
    const axis = r.axis || 'y';
    for (let k = 0; k < r.count; k++) {
      const a = a0 + ((a1 - a0) * k) / (full ? r.count : Math.max(1, r.count - 1));
      const t = (a * Math.PI) / 180;
      const sn = Math.sin(t) * r.radius;
      const cs = Math.cos(t) * r.radius;
      // Copies turn with the angle so their front (+Z; +Y around the z axis) faces out.
      const off = axis === 'y' ? [sn, 0, cs] : axis === 'x' ? [0, sn, cs] : [sn, cs, 0];
      const turn = r.face === false ? IDENTITY_Q : quatFromEuler(axis === 'y' ? [0, a, 0] : axis === 'x' ? [-a, 0, 0] : [0, 0, -a]);
      slots.push([off, turn]);
    }
  } else {
    const named = !Array.isArray(r.curve.points);
    const { points, closed } = sampleCurve(r.curve, r.count, !named);
    const tan = r.align ? tangents(points, closed) : null;
    points.forEach((pt, k) => slots.push([pt, tan ? quatFromTo([0, 1, 0], tan[k]) : IDENTITY_Q]));
  }
  const n = slots.length;
  return slots.map(([off, turn], k) => {
    const step = r.rotate_step ? quatFromEuler(r.rotate_step.map((v) => v * k)) : IDENTITY_Q;
    const f = r.scale_step ? r.scale_step ** k : 1;
    let c = null;
    if (r.colors) c = r.colors[k % r.colors.length];
    else if (r.gradient) c = lerpHex(r.gradient[0], r.gradient[1], n > 1 ? k / (n - 1) : 0);
    return { p: off, q: quatMul(quatMul(turn, step), q0), s: [s0[0] * f, s0[1] * f, s0[2] * f], c };
  });
}

// Local AABB of all copies (exact: the base box's corners, rotated).
function copiesBox(copies, base) {
  const min = [Infinity, Infinity, Infinity];
  const max = [-Infinity, -Infinity, -Infinity];
  const corners = [];
  for (const sx of [-1, 1]) for (const sy of [-1, 1]) for (const sz of [-1, 1])
    corners.push([base.center[0] + sx * base.half[0], base.center[1] + sy * base.half[1], base.center[2] + sz * base.half[2]]);
  for (const c of copies) {
    const ident = isIdentity(c.q);
    for (const k of corners) {
      const v = [k[0] * c.s[0], k[1] * c.s[1], k[2] * c.s[2]];
      const w = ident ? v : quatRotate(c.q, v);
      for (let a = 0; a < 3; a++) {
        const x = c.p[a] + w[a];
        if (x < min[a]) min[a] = x;
        if (x > max[a]) max[a] = x;
      }
    }
  }
  return { min, max };
}

// Where the box collider of one instance copy sits relative to the copy's
// origin when its generated shape is too flat for a convex hull: the shape's
// own centre, scaled like the copy. main.js turns it by the copy's rotation
// and adds it to the copy's position (instances of a flat mesh whose
// vertices don't surround their origin used to get a box at the origin).
export function boxFallbackOffset(base, s) {
  return base.center.map((c, k) => c * s[k]);
}

// ---- resolution --------------------------------------------------------------

// Local centre of `part`, given its already-resolved parent: the centre the
// part's box (half-extents h) should have.
function attachPosition(part, parent, h) {
  const a = part.attach;
  const c = parent.center || parent.position;
  const ph = parent.half;
  const pos = [c[0], c[1], c[2]];
  const align = a.align || 'center';
  const side = (axis, sign) => {
    pos[axis] = c[axis] + sign * (ph[axis] + h[axis]);
    if (align === 'bottom') pos[1] = c[1] - ph[1] + h[1];
    else if (align === 'top') pos[1] = c[1] + ph[1] - h[1];
  };
  switch (a.anchor) {
    case 'top':
      pos[1] = c[1] + ph[1] + h[1];
      break;
    case 'bottom':
      pos[1] = c[1] - ph[1] - h[1];
      break;
    case 'front':
      side(2, +1);
      break;
    case 'back':
      side(2, -1);
      break;
    case 'right':
      side(0, +1);
      break;
    case 'left':
      side(0, -1);
      break;
    case 'center':
    default:
      break;
  }
  if (a.offset) for (let k = 0; k < 3; k++) pos[k] += a.offset[k];
  return pos;
}

// One part -> { r: resolved part, tris, inst, drawn, volume }.
//
// Primitives resolve exactly as in v1: {...part, position (centre), half}.
// Everything else also gets `center`/`half` (its local box, which is what
// attach and bounds use) and, unless opts.geometry === false:
//   mesh/extrude/lathe/tube: `geom` (geom.js mesh, in part coordinates;
//     `position` is where the part's origin goes)
//   instances/extrude grid/repeat: `base` (the copied shape) and `copies`
// Placement rule for those: `at` puts the part's origin (copy 0's origin for
// repeat) exactly there; with neither at nor attach, the part keeps its x/z
// and is lifted so its lowest point rests on y=0.
function resolvePart(raw, byId, get, geometry) {
  const part = mergeBlob(raw, get).part;
  const isPrim = SHAPES.includes(part.shape) || part.shape === 'sdf' || part.shape === 'flow';
  const many = part.shape === 'instances' || (part.shape === 'extrude' && part.grid !== undefined) || part.repeat !== undefined;

  if (isPrim && !many) {
    const half = halfExtents(part);
    let position;
    if (part.attach) position = attachPosition(part, byId[part.attach.to], half);
    else if (part.at) position = [...part.at];
    else position = [0, half[1], 0]; // rests on the ground
    const tris = PRIMITIVE_TRIS[part.shape] ?? PRIMITIVE_TRIS.box;
    if (part.shape === 'sdf') return { r: { ...part, position, half }, tris, inst: 0, drawn: tris, volume: 0 };
    if (part.shape === 'flow') {
      const ft = flowTris(part);
      return { r: { ...part, position, half }, tris: ft, inst: 0, drawn: ft, volume: 0 };
    }
    return { r: { ...raw, position, half }, tris, inst: 0, drawn: tris, volume: volume(part) };
  }

  let base;
  let copies = null;
  let lmin;
  let lmax;
  let vol;
  if (many) {
    if (part.shape === 'instances') base = makeBase(part.of, `${raw.blob || ''}|of|${raw.of ? genKey(raw.of) : ''}`);
    else if (part.shape === 'extrude' && part.grid) base = makeBase({ shape: 'box', size: [1, 1, 1] });
    else base = makeBase(part, genKey(raw));
    copies = makeCopies(part);
    ({ min: lmin, max: lmax } = copiesBox(copies, base));
    vol = copies.reduce((s, c) => s + base.volume * c.s[0] * c.s[1] * c.s[2], 0);
  } else {
    base = makeBase(part, genKey(raw));
    const s = part.scale || [1, 1, 1];
    lmin = base.center.map((c, k) => (c - base.half[k]) * s[k]);
    lmax = base.center.map((c, k) => (c + base.half[k]) * s[k]);
    vol = base.volume * s[0] * s[1] * s[2];
  }
  const half = lmin.map((v, k) => (lmax[k] - v) / 2);
  const lc = lmin.map((v, k) => (lmax[k] + v) / 2);
  let position;
  if (part.attach) {
    const c = attachPosition(part, byId[part.attach.to], half);
    position = c.map((v, k) => v - lc[k]);
  } else if (part.at) position = [...part.at];
  else position = [0, -lmin[1], 0];
  const center = position.map((v, k) => v + lc[k]);

  const r = { ...raw, position, center, half };
  if (part.repeat !== undefined) {
    // Baked into every copy's transform; the object itself isn't turned.
    delete r.rotation;
    delete r.scale;
  }
  if (geometry) {
    if (many) {
      const { geom, center: bc, half: bh, tris, volume: _v, ...prim } = base;
      r.base = { ...prim, geom, center: bc, half: bh, tris, color: (part.of && part.of.color) || null };
      r.copies = copies;
    } else r.geom = base.geom;
  }
  const n = many ? copies.length : 0;
  return { r, tris: base.tris, inst: n, drawn: base.tris * Math.max(1, n), volume: vol };
}

// Parts of a VALID spec, resolved (no placement needed).
//   { parts: [...], stats: {parts, triangles, instances, drawn, volume} }
export function expandParts(spec, opts = {}) {
  const get = blobGetter(opts);
  const geometry = opts.geometry !== false;
  const byId = {};
  const stats = { parts: spec.parts.length, triangles: 0, instances: 0, drawn: 0, volume: 0 };
  const parts = spec.parts.map((raw) => {
    const x = resolvePart(raw, byId, get, geometry);
    byId[raw.id] = x.r;
    stats.triangles += x.tris;
    stats.instances += x.inst;
    stats.drawn += x.drawn;
    // an invisible collider part stands in for a visible mesh's volume:
    // counting both would double the asset's HP and mass
    if (raw.visible !== false) stats.volume += x.volume;
    return x.r;
  });
  return { parts, stats };
}

// Resolve a VALID spec into concrete numbers. Returns
//   { origin: [x, y, z], rotateY: radians, parts: [{...part, position, half}],
//     physics: { body, density, friction, restitution },
//     stats: { parts, triangles, instances, drawn, volume } }
// Positions are local to the asset origin; the renderer applies origin and
// rotateY to the whole asset (and to its rigid body).
// opts: { blobs, geometry (default true; the server passes false: it only
// needs counts and bounds, not vertex arrays) }.
export function resolveSpec(spec, landmarks = {}, opts = {}) {
  const { parts, stats } = expandParts(spec, opts);

  const p = spec.placement;
  let base;
  if (p.near !== undefined) {
    const lm = landmarks[p.near];
    // No offset given: stand just outside the landmark's edge (+X side),
    // so "near the pond" doesn't mean "in the pond".
    const dflt = [(lm.radius || 0) + 2, 0, 0];
    const off = p.offset || dflt;
    base = [lm.at[0] + off[0], off[1], lm.at[1] + off[2]];
  } else {
    const off = p.offset || [0, 0, 0];
    base = [p.at[0] + off[0], off[1], p.at[1] + off[2]];
  }

  const ph = spec.physics || {};
  const mat = { ...MATERIALS[ph.material || 'default'] };
  if (ph.friction !== undefined) mat.friction = ph.friction;
  if (ph.bounciness !== undefined) mat.restitution = ph.bounciness;
  if (ph.mass !== undefined) {
    const v = stats.volume;
    mat.density = v > 0 ? ph.mass / v / 1000 : mat.density;
  }

  return {
    origin: base,
    rotateY: ((p.rotate_y || 0) * Math.PI) / 180,
    parts,
    physics: { body: ph.body || 'static', ...mat },
    stats,
  };
}

// Validate a whole world document. Returns
//   { assets: [resolved...], errors, destroyed: [{name, role, at, by}] }
// One bad asset never takes the world down: it is skipped and reported.
// Destroyed assets are validated like any other (their names still count
// for duplicates) but are listed in `destroyed` instead of being resolved,
// so nothing builds them.
const BLOB_MISSING = /blob "[0-9a-f]{64}" not found/;

export function resolveWorld(world, opts = {}) {
  const errors = [];
  const landmarks = (world && world.landmarks) || {};
  const assets = [];
  const destroyed = [];
  const names = new Set();
  for (const spec of (world && world.assets) || []) {
    let errs = validateSpec(spec, landmarks, opts);
    // The browser never downloads blobs for destroyed assets (nothing builds
    // them), so their blob refs can't resolve there. With this option those
    // "blob not found" errors are dropped for destroyed assets only; every
    // other check (and the server, which reads blobs from disk) stays strict.
    if (opts.destroyedBlobsOptional && spec && spec.destroyed) errs = errs.filter((e) => !BLOB_MISSING.test(e));
    if (spec && names.has(spec.name)) errs.push(`${spec.name}: duplicate asset name`);
    if (errs.length) {
      errors.push(...errs);
      continue;
    }
    names.add(spec.name);
    if (spec.destroyed) {
      destroyed.push({ name: spec.name, role: spec.role || null, at: spec.destroyed.at, by: spec.destroyed.by || null });
      continue;
    }
    assets.push({ name: spec.name, role: spec.role || null, ...resolveSpec(spec, landmarks, opts) });
  }
  return { assets, errors, destroyed };
}

// The diff key of a resolved asset (main.js's incremental reload): its
// JSON without the generated arrays. Those are a pure function of the part
// fields that ARE in the key (a blob ref is a content hash), so equal key =
// nothing to rebuild, and a 20k-triangle mesh doesn't get stringified on
// every reload.
const DERIVED = new Set(['geom', 'base', 'copies']);
export function resolvedKey(a) {
  return JSON.stringify(a, (k, v) => (DERIVED.has(k) ? undefined : v));
}

// Hit points of a spec when shot at (docs/world.md "Shooting"): 5 plus its
// solid volume in m³, so a 1 m crate takes 6 hits and a house ~40, capped
// at 100 so nothing takes more than ~15 s of steady fire. Generated parts
// count their mesh volume (bounded by their box), instances the sum of
// their copies.
export const HP = { base: 5, max: 100 };
export function hpForVolume(v) {
  return Math.min(HP.max, Math.max(HP.base, Math.round(HP.base + v)));
}
export function maxHp(spec, opts = {}) {
  return hpForVolume(expandParts(spec, { ...opts, geometry: false }).stats.volume);
}

// Axis-aligned bounds of a RESOLVED asset (resolveSpec / resolveWorld output).
//   local: around the asset origin, before placement -> what a preview frames
//   world: after rotate_y + origin                    -> what describe reports
// A part with its own `rotation` contributes its box's eight corners, turned
// about the part's origin: never too small, sometimes a bit loose (a
// turned sphere still counts as a turned box).
export function assetBounds(resolved) {
  const min = [Infinity, Infinity, Infinity];
  const max = [-Infinity, -Infinity, -Infinity];
  const grow = (v) => {
    for (let k = 0; k < 3; k++) {
      min[k] = Math.min(min[k], v[k]);
      max[k] = Math.max(max[k], v[k]);
    }
  };
  // An sdf part's box is only where it may be raymarched; its stand-in mesh
  // has the shape's real extent, so frame/size by that when there is one.
  const ids = new Set(resolved.parts.map((p) => p.id));
  for (const part of resolved.parts) {
    if (part.shape === 'sdf' && part.mesh && ids.has(part.mesh)) continue;
    if (part.shape === 'flow' && (part.meshes || []).some((m) => ids.has(m))) continue;
    const h = part.half;
    const c = part.center || part.position;
    if (part.rotation && part.rotation.some((v) => v % 360 !== 0)) {
      const q = quatFromEuler(part.rotation);
      const o = part.position;
      for (const sx of [-1, 1])
        for (const sy of [-1, 1])
          for (const sz of [-1, 1]) {
            const w = quatRotate(q, [c[0] + sx * h[0] - o[0], c[1] + sy * h[1] - o[1], c[2] + sz * h[2] - o[2]]);
            grow([o[0] + w[0], o[1] + w[1], o[2] + w[2]]);
          }
    } else {
      grow([c[0] - h[0], c[1] - h[1], c[2] - h[2]]);
      grow([c[0] + h[0], c[1] + h[1], c[2] + h[2]]);
    }
  }
  // Rotate the footprint's four corners about +Y (three.js convention:
  // x' = x cos + z sin, z' = -x sin + z cos), then translate.
  const cs = Math.cos(resolved.rotateY || 0);
  const s = Math.sin(resolved.rotateY || 0);
  const o = resolved.origin || [0, 0, 0];
  const wmin = [Infinity, min[1] + o[1], Infinity];
  const wmax = [-Infinity, max[1] + o[1], -Infinity];
  for (const x of [min[0], max[0]])
    for (const z of [min[2], max[2]]) {
      const wx = o[0] + x * cs + z * s;
      const wz = o[2] - x * s + z * cs;
      wmin[0] = Math.min(wmin[0], wx);
      wmax[0] = Math.max(wmax[0], wx);
      wmin[2] = Math.min(wmin[2], wz);
      wmax[2] = Math.max(wmax[2], wz);
    }
  return {
    local: { min, max },
    world: { min: wmin, max: wmax },
    size: [max[0] - min[0], max[1] - min[1], max[2] - min[2]],
  };
}
