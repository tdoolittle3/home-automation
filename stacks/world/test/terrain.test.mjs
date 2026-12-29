// The mountain valley's shape (public/terrain.js, docs/world/scenes.md).
import test from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import {
  VALLEY, sceneOf, groundHeight, valleyHeight, valleyFloorDistance, valleyGrid, valleySlopes, valleyTrees, onSkiRun,
} from '../public/terrain.js';
import { resolveWorld } from '../public/spec.js';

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

test('the example town resolves cleanly', () => {
  const w = JSON.parse(fs.readFileSync(new URL('../examples/worlds/mountain_town.json', import.meta.url), 'utf8'));
  assert.deepEqual(resolveWorld(w).errors, []);
  assert.equal(sceneOf(w).preset, 'mountain_valley');
});
