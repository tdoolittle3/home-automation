// The mountain valley's shape (public/terrain.js, docs/world/scenes.md).
import test from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import {
  VALLEY, sceneOf, groundHeight, valleyHeight, valleyFloorDistance, valleyGrid, gridHeight, valleySlopes, valleyTrees, onSkiRun,
} from '../public/terrain.js';
import { resolveWorld } from '../public/spec.js';
import { PINES } from '../public/trees.js';

test('sceneOf: default, known, unknown', () => {
  assert.deepEqual(sceneOf({}), { preset: 'meadow', error: null });
  assert.equal(sceneOf({ scene: { preset: 'mountain_valley' } }).preset, 'mountain_valley');
  const bad = sceneOf({ scene: { preset: 'moon' } });
  assert.equal(bad.preset, 'meadow');
  assert.match(bad.error, /"moon" is unknown/);
  assert.equal(groundHeight('meadow', 150, 150), 0);
});

test('the valley floor is exactly flat and walled in', () => {
  for (let x = -45; x <= 45; x += 3)
    for (let z = -75; z <= 75; z += 3) if (valleyFloorDistance(x, z) <= 0) assert.equal(valleyHeight(x, z), 0, `${x},${z}`);
  assert.ok(valleyHeight(-8, -205) > 100, 'the main peak is tall');
  assert.ok(valleyHeight(0, 170) < valleyHeight(-8, -205) / 2, 'the mouth is lower than the head');
  for (const [x, z] of [[120, 0], [-120, 0], [0, 200], [0, -170]]) assert.ok(valleyHeight(x, z) > 10, `closed at ${x},${z}`);
});

test('grid: finite, facing up, never below the floor, cheap', () => {
  const g = valleyGrid();
  const p = g.positions;
  assert.ok(g.indices.length / 3 < 10000);
  for (let i = 0; i < p.length; i += 3) assert.ok(Number.isFinite(p[i + 1]) && p[i + 1] >= 0);
  for (let i = 0; i < g.indices.length; i += 3) {
    const [a, b, c] = [0, 1, 2].map((k) => g.indices[i + k] * 3);
    const ny = (p[b + 2] - p[a + 2]) * (p[c] - p[a]) - (p[b] - p[a]) * (p[c + 2] - p[a + 2]); // y of (b-a) x (c-a)
    assert.ok(ny > 0, `triangle ${i / 3} faces down`);
  }
  const s = valleySlopes(g);
  assert.ok(s.indices.length > 0 && s.indices.length < g.indices.length, 'the flat floor is left to the slab');
});

test('gridHeight: the corners are exact, the floor is 0, slopes stay near the smooth shape', () => {
  const g = valleyGrid();
  for (let i = 0; i < g.positions.length; i += 3 * 97)
    assert.ok(Math.abs(gridHeight(g, g.positions[i], g.positions[i + 2]) - g.positions[i + 1]) < 1e-3, `grid point ${i / 3}`);
  assert.equal(gridHeight(g, 3, 4), 0);
  for (const t of valleyTrees(300)) assert.ok(Math.abs(gridHeight(g, t.x, t.z) - t.y) < 6, `${t.x},${t.z}`);
});

test('pines: off the floor, off the runs, below the treeline, thinned by max', () => {
  const t = valleyTrees(5000);
  assert.ok(t.length > 500, `${t.length} pines`);
  for (const { x, y, z } of t) {
    assert.ok(valleyFloorDistance(x, z) >= 8);
    assert.ok(!onSkiRun(x, z));
    assert.ok(y <= VALLEY.treeline);
  }
  assert.equal(valleyTrees(100).length, 100);
});

const beagleton = () => JSON.parse(fs.readFileSync(new URL('../examples/worlds/beagleton.json', import.meta.url), 'utf8'));

test('the pines are sound: shares add up, faces index real vertices, cheap enough for a phone', () => {
  assert.ok(Math.abs(PINES.reduce((n, p) => n + p.share, 0) - 1) < 1e-9);
  for (const p of PINES)
    for (const q of p.parts) for (const f of q.faces) assert.ok(f.length === 3 && f.every((i) => q.vertices[i]), p.name);
  const each = PINES.reduce((n, p) => n + p.share * p.parts.reduce((m, q) => m + q.faces.length, 0), 0);
  assert.ok(each * 600 < 80000, `${each * 600} triangles on a phone`);
});

test('the example town resolves cleanly', () => {
  const w = beagleton();
  assert.deepEqual(resolveWorld(w).errors, []);
  assert.equal(sceneOf(w).preset, 'mountain_valley');
});

test('town plan: lots are on the flat floor and clear of streets, landmarks and each other', () => {
  const w = beagleton();
  const { lots, streets, palette, floor } = w.town;
  assert.deepEqual(floor, VALLEY.floor, 'the same floor as the scene');
  // [x0, z0, x1, z1]; frontage runs along x for north / south, along z for east / west
  const rect = (l) => {
    const [a, b] = l.facing === 'east' || l.facing === 'west' ? [l.size[1], l.size[0]] : l.size;
    return [l.at[0] - a / 2, l.at[1] - b / 2, l.at[0] + a / 2, l.at[1] + b / 2];
  };
  const hit = (p, q) => p[0] < q[2] && q[0] < p[2] && p[1] < q[3] && q[1] < p[3];
  const roads = streets.map((s) => {
    const alongZ = s.from[0] === s.to[0];
    const h = s.width / 2;
    const xs = [s.from[0], s.to[0]].sort((a, b) => a - b);
    const zs = [s.from[1], s.to[1]].sort((a, b) => a - b);
    return alongZ ? [xs[0] - h, zs[0], xs[1] + h, zs[1]] : [xs[0], zs[0] - h, xs[1], zs[1] + h];
  });
  assert.equal(new Set(lots.map((l) => l.id)).size, lots.length);
  lots.forEach((l, i) => {
    const r = rect(l);
    assert.match(l.id, /^[a-z0-9_]{1,28}$/);
    assert.ok(['north', 'south', 'east', 'west'].includes(l.facing) && l.where && l.size.length === 3, l.id);
    assert.deepEqual(Object.keys(l), ['id', 'where', 'at', 'size', 'facing'], 'a lot says where, never what');
    for (const [x, z] of [[r[0], r[1]], [r[2], r[1]], [r[0], r[3]], [r[2], r[3]]])
      assert.ok(valleyFloorDistance(x, z) <= 0, `${l.id} leaves the floor at ${x},${z}`);
    roads.forEach((q, k) => assert.ok(!hit(r, q), `${l.id} is in ${streets[k].name}`));
    for (const [name, lm] of Object.entries(w.landmarks)) {
      const dx = Math.max(r[0] - lm.at[0], 0, lm.at[0] - r[2]);
      const dz = Math.max(r[1] - lm.at[1], 0, lm.at[1] - r[3]);
      assert.ok(Math.hypot(dx, dz) >= lm.radius, `${l.id} is in ${name}`);
    }
    for (const o of lots.slice(i + 1)) assert.ok(!hit(r, rect(o)), `${l.id} overlaps ${o.id}`);
  });
  for (const c of Object.values(palette)) assert.match(c, /^#[0-9a-f]{6}$/);
});
