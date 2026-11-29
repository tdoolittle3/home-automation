// Asset spec: validation + layout resolution. docs/world.md "Asset spec".
//
// Shared by the browser (public/main.js) and the server (server.mjs), so it
// must stay dependency-free: no three.js, no Rapier, no Node APIs. Everything
// here is plain data in, plain data out.
//
// Coordinate system (same as three.js): +Y up, +Z "front", +X "right".
// Units are metres. An asset's local origin is the centre of its footprint at
// ground level: unattached parts rest on y=0 unless they give `at`.

export const SHAPES = ['box', 'sphere', 'cylinder', 'cone'];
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

export const LIMITS = {
  parts: 64,
  dim: [0.02, 60], // any single size / radius / height, metres
  world: 200, // |x|, |z| of a placement
};

const HEX = /^#[0-9a-fA-F]{6}$/;
const ID = /^[a-z0-9_-]{1,40}$/;

const isNum = (v) => typeof v === 'number' && Number.isFinite(v);
const isVec = (v, n) => Array.isArray(v) && v.length === n && v.every(isNum);

// Half-extents of a part's axis-aligned box, before any `rotation`.
// Attachment uses these, so a rotated part attaches as if unrotated.
export function halfExtents(part) {
  const s = part.scale || [1, 1, 1];
  let h;
  switch (part.shape) {
    case 'box':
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

function checkDim(errs, where, name, v) {
  if (!isNum(v)) errs.push(`${where}: ${name} must be a number`);
  else if (v < LIMITS.dim[0] || v > LIMITS.dim[1])
    errs.push(`${where}: ${name} ${v} outside ${LIMITS.dim[0]}..${LIMITS.dim[1]} m`);
}

// Returns a list of human-readable errors; empty means valid. Messages are
// written for the model that produced the spec to read and fix.
export function validateSpec(spec, landmarks = {}) {
  const errs = [];
  if (!spec || typeof spec !== 'object') return ['spec must be an object'];
  if (typeof spec.name !== 'string' || !ID.test(spec.name))
    errs.push('name: required, lowercase letters/digits/_/- only, max 40 chars');
  const where0 = spec.name || 'asset';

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
  if (spec.parts.length > LIMITS.parts) errs.push(`${where0}: ${spec.parts.length} parts, max ${LIMITS.parts}`);

  const seen = new Set();
  spec.parts.forEach((part, i) => {
    const where = `${where0}.parts[${i}]${part && part.id ? ` (${part.id})` : ''}`;
    if (!part || typeof part !== 'object') {
      errs.push(`${where}: must be an object`);
      return;
    }
    if (typeof part.id !== 'string' || !ID.test(part.id)) errs.push(`${where}: id required (lowercase, _ or -)`);
    else if (seen.has(part.id)) errs.push(`${where}: duplicate id "${part.id}"`);

    if (!SHAPES.includes(part.shape)) errs.push(`${where}: shape must be one of ${SHAPES.join(', ')}`);
    else if (part.shape === 'box') {
      if (!isVec(part.size, 3)) errs.push(`${where}: box needs size [x, y, z]`);
      else part.size.forEach((v, k) => checkDim(errs, where, `size[${k}]`, v));
    } else {
      checkDim(errs, where, 'radius', part.radius);
      if (part.shape !== 'sphere') checkDim(errs, where, 'height', part.height);
    }
    if (part.scale !== undefined) {
      if (!isVec(part.scale, 3) || part.scale.some((v) => v <= 0 || v > 20))
        errs.push(`${where}: scale must be [x, y, z], each 0..20`);
    }
    if (part.rotation !== undefined && !isVec(part.rotation, 3)) errs.push(`${where}: rotation must be [x, y, z] degrees`);
    if (part.color !== undefined && !(typeof part.color === 'string' && HEX.test(part.color)))
      errs.push(`${where}: color must be "#rrggbb"`);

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
    if (typeof part.id === 'string') seen.add(part.id);
  });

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
    }
  }
  return errs;
}

// Local centre of `part`, given its already-resolved parent.
function attachPosition(part, parent, h, ph) {
  const a = part.attach;
  const c = parent.position;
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

// Resolve a VALID spec into concrete numbers. Returns
//   { origin: [x, y, z], rotateY: radians, parts: [{...part, position, half}],
//     physics: { body, density, friction, restitution } }
// Positions are local to the asset origin; the renderer applies origin and
// rotateY to the whole asset (and to its rigid body).
export function resolveSpec(spec, landmarks = {}) {
  const byId = {};
  const parts = spec.parts.map((part) => {
    const half = halfExtents(part);
    let position;
    if (part.attach) {
      const parent = byId[part.attach.to];
      position = attachPosition(part, parent, half, parent.half);
    } else if (part.at) {
      position = [...part.at];
    } else {
      position = [0, half[1], 0]; // rests on the ground
    }
    const r = { ...part, position, half };
    byId[part.id] = r;
    return r;
  });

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
    const v = parts.reduce((s, q) => s + volume(q), 0);
    mat.density = v > 0 ? ph.mass / v / 1000 : mat.density;
  }

  return {
    origin: base,
    rotateY: ((p.rotate_y || 0) * Math.PI) / 180,
    parts,
    physics: { body: ph.body || 'static', ...mat },
  };
}

// Validate a whole world document. Returns
//   { assets: [resolved...], errors, destroyed: [{name, role, at, by}] }
// One bad asset never takes the world down: it is skipped and reported.
// Destroyed assets are validated like any other (their names still count
// for duplicates) but are listed in `destroyed` instead of being resolved,
// so nothing builds them.
export function resolveWorld(world) {
  const errors = [];
  const landmarks = (world && world.landmarks) || {};
  const assets = [];
  const destroyed = [];
  const names = new Set();
  for (const spec of (world && world.assets) || []) {
    const errs = validateSpec(spec, landmarks);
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
    assets.push({ name: spec.name, role: spec.role || null, ...resolveSpec(spec, landmarks) });
  }
  return { assets, errors, destroyed };
}

// Hit points of a spec when shot at (docs/world.md "Shooting"): 5 plus its
// solid volume in m³, so a 1 m crate takes 6 hits and a house ~40, capped
// at 100 so nothing takes more than ~15 s of steady fire.
export const HP = { base: 5, max: 100 };
export function maxHp(spec) {
  const v = (spec.parts || []).reduce((s, p) => s + volume(p), 0);
  return Math.min(HP.max, Math.max(HP.base, Math.round(HP.base + v)));
}

// Axis-aligned bounds of a RESOLVED asset (resolveSpec / resolveWorld output).
//   local: around the asset origin, before placement -> what a preview frames
//   world: after rotate_y + origin                    -> what describe reports
// Rough on purpose: a part with its own `rotation` counts as a cube of its
// half-diagonal, so the box is never too small, only sometimes a bit loose.
export function assetBounds(resolved) {
  const min = [Infinity, Infinity, Infinity];
  const max = [-Infinity, -Infinity, -Infinity];
  for (const part of resolved.parts) {
    let h = part.half;
    if (part.rotation && part.rotation.some((v) => v % 360 !== 0)) {
      const r = Math.hypot(...h);
      h = [r, r, r];
    }
    for (let k = 0; k < 3; k++) {
      min[k] = Math.min(min[k], part.position[k] - h[k]);
      max[k] = Math.max(max[k], part.position[k] + h[k]);
    }
  }
  // Rotate the footprint's four corners about +Y (three.js convention:
  // x' = x cos + z sin, z' = -x sin + z cos), then translate.
  const c = Math.cos(resolved.rotateY || 0);
  const s = Math.sin(resolved.rotateY || 0);
  const o = resolved.origin || [0, 0, 0];
  const wmin = [Infinity, min[1] + o[1], Infinity];
  const wmax = [-Infinity, max[1] + o[1], -Infinity];
  for (const x of [min[0], max[0]])
    for (const z of [min[2], max[2]]) {
      const wx = o[0] + x * c + z * s;
      const wz = o[2] - x * s + z * c;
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
