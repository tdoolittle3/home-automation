// npm test   (CI: "world tests" job)
import { test } from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import { validateSpec, resolveSpec, resolveWorld, halfExtents, assetBounds, maxHp } from '../public/spec.js';

const landmarks = { pond: { at: [10, -5], radius: 4, kind: 'pond' } };
const close = (a, b, eps = 1e-9) => a.every((v, i) => Math.abs(v - b[i]) < eps);

const house = () => ({
  name: 'house',
  placement: { near: 'pond', offset: [0, 0, -6] },
  parts: [
    { id: 'stem', shape: 'cylinder', radius: 1, height: 2 },
    { id: 'cap', shape: 'sphere', radius: 2, scale: [1, 0.5, 1], attach: { to: 'stem', anchor: 'top' } },
    { id: 'door', shape: 'box', size: [0.6, 1, 0.1], attach: { to: 'stem', anchor: 'front', align: 'bottom' } },
  ],
});

test('the shipped seed world is fully valid', () => {
  const seed = JSON.parse(fs.readFileSync(new URL('../world.seed.json', import.meta.url), 'utf8'));
  const { assets, errors } = resolveWorld(seed);
  assert.deepEqual(errors, []);
  assert.equal(assets.length, seed.assets.length);
});

test('valid spec has no errors', () => {
  assert.deepEqual(validateSpec(house(), landmarks), []);
});

test('unattached root part rests on the ground', () => {
  const r = resolveSpec(house(), landmarks);
  assert.ok(close(r.parts[0].position, [0, 1, 0]));
});

test('attach top stacks child on parent, respecting scale', () => {
  const r = resolveSpec(house(), landmarks);
  // stem top at y=2; scaled sphere half-height 1 -> centre y=3
  assert.ok(close(r.parts[1].position, [0, 3, 0]));
});

test('attach front + align bottom puts the door on the front face, at floor level', () => {
  const r = resolveSpec(house(), landmarks);
  assert.ok(close(r.parts[2].position, [0, 0.5, 1.05]));
});

test('side anchors and offsets', () => {
  const spec = {
    name: 'x',
    placement: { at: [0, 0] },
    parts: [
      { id: 'a', shape: 'box', size: [2, 2, 2] },
      { id: 'l', shape: 'box', size: [1, 1, 1], attach: { to: 'a', anchor: 'left' } },
      { id: 'r', shape: 'box', size: [1, 1, 1], attach: { to: 'a', anchor: 'right', align: 'top', offset: [0.1, 0, 0] } },
      { id: 'b', shape: 'box', size: [1, 1, 1], attach: { to: 'a', anchor: 'back' } },
      { id: 'u', shape: 'box', size: [1, 1, 1], attach: { to: 'a', anchor: 'bottom' } },
    ],
  };
  const p = resolveSpec(spec).parts.map((q) => q.position);
  assert.ok(close(p[1], [-1.5, 1, 0]));
  assert.ok(close(p[2], [1.6, 1.5, 0]));
  assert.ok(close(p[3], [0, 1, -1.5]));
  assert.ok(close(p[4], [0, -0.5, 0]));
});

test('placement near a landmark adds offset to the landmark centre', () => {
  const r = resolveSpec(house(), landmarks);
  assert.ok(close(r.origin, [10, 0, -11]));
});

test('placement near a landmark without offset stands outside its edge', () => {
  const s = house();
  delete s.placement.offset;
  const r = resolveSpec(s, landmarks);
  assert.ok(close(r.origin, [16, 0, -5]));
});

test('attach.to must reference an EARLIER part (no forward refs, no cycles)', () => {
  const s = house();
  s.parts.reverse();
  const errs = validateSpec(s, landmarks);
  assert.ok(errs.some((e) => e.includes('listed EARLIER')));
});

test('errors are specific and actionable', () => {
  const bad = {
    name: 'Bad Name',
    placement: { near: 'lake' },
    parts: [
      { id: 'a', shape: 'torus' },
      { id: 'a', shape: 'box', size: [1, 1] },
      { id: 'c', shape: 'sphere', radius: 500, color: 'red' },
    ],
    physics: { body: 'floaty', material: 'jelly', mass: -1 },
  };
  const errs = validateSpec(bad, landmarks).join('\n');
  for (const needle of ['name:', '"lake" is not a landmark', 'shape must be one of', 'duplicate id', 'size [x, y, z]', 'radius 500 outside', '#rrggbb', 'physics.body', 'physics.material', 'physics.mass'])
    assert.ok(errs.includes(needle), `missing error: ${needle}\n${errs}`);
});

test('mass sets density from total volume', () => {
  const s = { name: 'c', placement: { at: [0, 0] }, parts: [{ id: 'b', shape: 'box', size: [1, 1, 1] }], physics: { body: 'dynamic', mass: 500 } };
  const r = resolveSpec(s);
  assert.equal(r.physics.body, 'dynamic');
  assert.ok(Math.abs(r.physics.density - 0.5) < 1e-9);
});

test('material presets and overrides', () => {
  const s = { name: 'b', placement: { at: [0, 0] }, parts: [{ id: 'b', shape: 'sphere', radius: 0.3 }], physics: { body: 'dynamic', material: 'rubber', friction: 0.2 } };
  const r = resolveSpec(s);
  assert.equal(r.physics.restitution, 0.8);
  assert.equal(r.physics.friction, 0.2);
});

test('a bad asset is skipped, the rest of the world still loads', () => {
  const world = { landmarks, assets: [house(), { name: 'oops', placement: { at: [0, 0] }, parts: [] }] };
  const { assets, errors } = resolveWorld(world);
  assert.equal(assets.length, 1);
  assert.equal(errors.length, 1);
});

test('duplicate asset names are rejected', () => {
  const { assets, errors } = resolveWorld({ landmarks, assets: [house(), house()] });
  assert.equal(assets.length, 1);
  assert.ok(errors[0].includes('duplicate asset name'));
});

test('assetBounds: local box, rotate_y footprint, placement offset', () => {
  const s = { name: 'b', placement: { at: [10, 0], rotate_y: 90 }, parts: [{ id: 'a', shape: 'box', size: [4, 2, 1] }] };
  const b = assetBounds(resolveSpec(s));
  assert.ok(close(b.size, [4, 2, 1]));
  assert.ok(close(b.local.min, [-2, 0, -0.5]));
  // turned 90°: the 4 m side now runs along Z
  assert.ok(close(b.world.min, [9.5, 0, -2], 1e-9));
  assert.ok(close(b.world.max, [10.5, 2, 2], 1e-9));
});

test('halfExtents for each shape', () => {
  assert.deepEqual(halfExtents({ shape: 'box', size: [2, 4, 6] }), [1, 2, 3]);
  assert.deepEqual(halfExtents({ shape: 'cone', radius: 1, height: 3, scale: [2, 1, 1] }), [2, 1.5, 1]);
});

test('destroyed: accepted when well-formed, skipped by resolveWorld and listed separately', () => {
  const dead = { ...house(), name: 'ruin', destroyed: { at: '2026-11-28T17:00:00.000Z', by: 'k3x9qa' } };
  assert.deepEqual(validateSpec(dead, landmarks), []);
  const { assets, errors, destroyed } = resolveWorld({ landmarks, assets: [house(), dead] });
  assert.deepEqual(errors, []);
  assert.deepEqual(assets.map((a) => a.name), ['house']);
  assert.deepEqual(destroyed, [{ name: 'ruin', role: null, at: '2026-11-28T17:00:00.000Z', by: 'k3x9qa' }]);
});

test('destroyed: malformed values get fix-it errors; names still count as duplicates', () => {
  const errs = (d) => validateSpec({ ...house(), destroyed: d }, landmarks).join('\n');
  assert.match(errs(true), /destroyed must be an object/);
  assert.match(errs([]), /destroyed must be an object/);
  assert.match(errs({ at: 'yesterday-ish' }), /destroyed.at must be an ISO timestamp/);
  assert.match(errs({ at: '2026-11-28T17:00:00Z', by: 'x'.repeat(41) }), /destroyed.by/);
  const dup = resolveWorld({ landmarks, assets: [{ ...house(), destroyed: { at: '2026-11-28T17:00:00Z' } }, house()] });
  assert.equal(dup.assets.length, 0);
  assert.ok(dup.errors[0].includes('duplicate asset name'));
});

test('created_by: optional short id', () => {
  assert.deepEqual(validateSpec({ ...house(), created_by: 'hermes' }, landmarks), []);
  for (const bad of ['', 'Hermes', 42, 'x'.repeat(41)])
    assert.match(validateSpec({ ...house(), created_by: bad }, landmarks).join(' '), /created_by must be a short id/);
});

test('maxHp: 5 + solid volume, clamped to 5..100', () => {
  const box = (s) => ({ parts: [{ id: 'b', shape: 'box', size: [s, s, s] }] });
  assert.equal(maxHp(box(1)), 6); // 1 m crate
  assert.equal(maxHp(box(0.1)), 5); // tiny things still take a few shots
  assert.equal(maxHp(box(10)), 100); // 1000 m³ caps at 100
  assert.equal(maxHp(box(3)), 32);
});
