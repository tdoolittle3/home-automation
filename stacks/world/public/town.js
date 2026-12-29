// The ground of a town plan (docs/world/town.md): dirt streets and a packed
// pad under every lot. Only paint: what stands on a lot is an asset, and
// those are built by the agent.

import * as THREE from 'three';

const vec2 = (v) => Array.isArray(v) && v.length >= 2 && v.slice(0, 2).every(Number.isFinite);

// Metres [w, d] a lot covers along world x and z: its frontage runs along x
// when it faces north or south, along z when it faces east or west.
export function lotFootprint(lot) {
  const [front, depth] = lot.size;
  return lot.facing === 'east' || lot.facing === 'west' ? [depth, front] : [front, depth];
}

const paint = (color, lift) => new THREE.MeshStandardMaterial({
  color, roughness: 1, metalness: 0,
  polygonOffset: true, polygonOffsetFactor: -lift, polygonOffsetUnits: -lift * 4, // no flicker far away
});
const STREET = paint('#9c8160', 2);
const PAD = paint('#ad9871', 1);

function slab(w, d, x, z, y, turn, material, name) {
  const mesh = new THREE.Mesh(new THREE.PlaneGeometry(w, d), material);
  mesh.rotation.set(-Math.PI / 2, 0, turn);
  mesh.position.set(x, y, z);
  mesh.receiveShadow = true;
  mesh.name = name;
  return mesh;
}

// -> a Group, or null when the world has no plan. Entries that make no sense
// are skipped: a typo in the plan must not take the world down.
export function townGround(plan) {
  if (!plan) return null;
  const group = new THREE.Group();
  group.name = 'town';
  for (const s of Array.isArray(plan.streets) ? plan.streets : []) {
    if (!s || !vec2(s.from) || !vec2(s.to) || !(s.width > 0)) continue;
    const dx = s.to[0] - s.from[0];
    const dz = s.to[1] - s.from[1];
    group.add(slab(s.width, Math.hypot(dx, dz), (s.from[0] + s.to[0]) / 2, (s.from[1] + s.to[1]) / 2, 0.018,
      Math.atan2(dx, dz), STREET, `street:${s.name || ''}`));
  }
  for (const l of Array.isArray(plan.lots) ? plan.lots : []) {
    if (!l || !vec2(l.at) || !vec2(l.size)) continue;
    const [w, d] = lotFootprint(l);
    group.add(slab(w, d, l.at[0], l.at[1], 0.012, 0, PAD, `lot:${l.id}`));
  }
  return group;
}
