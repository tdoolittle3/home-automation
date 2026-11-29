// Spec v2 (docs/world.md "Spec v2"): generated parts, copies, budgets, blobs.
// npm test   (CI: "world tests" job)
import { test } from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import {
  validateSpec, resolveSpec, resolveWorld, expandParts, assetBounds, maxHp, resolvedKey, inlineBlobs, blobRefs, LIMITS,
  boxFallbackOffset,
} from '../public/spec.js';
import { triangulate, meshInfo, tubeMesh, latheMesh } from '../public/geom.js';

const near = (a, b, eps = 1e-6) => Math.abs(a - b) < eps;
const close = (a, b, eps = 1e-6) => a.length === b.length && a.every((v, i) => near(v, b[i], eps));
const asset = (parts, extra = {}) => ({ name: 'a', placement: { at: [0, 0] }, parts, ...extra });
const errsOf = (spec, opts) => validateSpec(spec, {}, opts).join('\n');

// A closed unit cube as a raw mesh, 0..1 on every axis.
const cube = () => ({
  id: 'm',
  shape: 'mesh',
  vertices: [[0, 0, 0], [1, 0, 0], [1, 1, 0], [0, 1, 0], [0, 0, 1], [1, 0, 1], [1, 1, 1], [0, 1, 1]],
  faces: [[0, 3, 2, 1], [4, 5, 6, 7], [0, 1, 5, 4], [2, 3, 7, 6], [1, 2, 6, 5], [0, 4, 7, 3]],
});

test('examples/ are all valid, under budget, and resolve to geometry', () => {
  const dir = new URL('../examples/', import.meta.url);
  const files = fs.readdirSync(dir).filter((f) => f.endsWith('.json'));
  assert.ok(files.length >= 5, `examples: ${files}`);
  for (const f of files) {
    const spec = JSON.parse(fs.readFileSync(new URL(f, dir), 'utf8'));
    assert.deepEqual(validateSpec(spec), [], f);
    const r = resolveSpec(spec);
    assert.ok(r.stats.triangles <= LIMITS.triangles && r.stats.instances <= LIMITS.instances, f);
    for (const p of r.parts) assert.ok(p.half.every((h) => h > 0), `${f} ${p.id} has a box`);
    assert.ok(assetBounds(r).local.min[1] >= -1e-9, `${f} rests on or above the ground`);
  }
});

test('v1 parts resolve exactly as before (no new fields, same numbers)', () => {
  const r = resolveSpec(asset([{ id: 'b', shape: 'box', size: [1, 2, 3], color: '#ff0000' }]));
  assert.deepEqual(Object.keys(r.parts[0]).sort(), ['color', 'half', 'id', 'position', 'shape', 'size']);
  assert.deepEqual(r.parts[0].position, [0, 1, 0]);
  assert.deepEqual(r.stats, { parts: 1, triangles: 12, instances: 0, drawn: 12, volume: 6 });
});

test('mesh: quads split, triangles/volume/box from the vertices, lifted to the ground without at', () => {
  const r = resolveSpec(asset([{ ...cube(), vertices: cube().vertices.map(([x, y, z]) => [x, y - 5, z]) }]));
  const p = r.parts[0];
  assert.equal(p.geom.indices.length / 3, 12);
  assert.equal(r.stats.triangles, 12);
  assert.ok(near(r.stats.volume, 1));
  assert.ok(close(p.half, [0.5, 0.5, 0.5]));
  assert.ok(close(p.position, [0, 5, 0]), 'lowest point (-5) lifted to y=0');
  assert.ok(close(p.center, [0.5, 0.5, 0.5]));
  const at = resolveSpec(asset([{ ...cube(), at: [2, 3, 4] }])).parts[0];
  assert.ok(close(at.position, [2, 3, 4]) && close(at.center, [2.5, 3.5, 4.5]), 'at = the mesh origin, exactly');
});

test('mesh: fix-it errors (indices, colours, extent), capped for long lists', () => {
  const bad = { ...cube(), faces: [[0, 1, 99], [0, 1], ...Array.from({ length: 10 }, () => [0, 1, -1])], colors: ['#fff'] };
  const e = errsOf(asset([bad]));
  assert.match(e, /faces\[0\] must be 3 or 4 vertex indices 0\.\.7/);
  assert.match(e, /… and 7 more problems in faces/);
  assert.match(e, /colors must be a list of 8 "#rrggbb" colours \(one per vertex\)/);
  assert.match(errsOf(asset([{ ...cube(), vertices: [[0, 0, 0], [1, 0, 0], [0, 500, 0]], faces: [[0, 1, 2]] }])), /outside ±100 m/);
  assert.match(errsOf(asset([{ ...cube(), colors: Array(8).fill('#ffffff'), face_colors: Array(6).fill('#ffffff') }])), /not both/);
});

test('mesh: per-part triangle cap', () => {
  const n = 101;
  const vertices = [];
  for (let i = 0; i < n; i++) for (let j = 0; j < n; j++) vertices.push([i * 0.1, 0, j * 0.1]);
  const faces = [];
  for (let i = 0; i < n - 1; i++) for (let j = 0; j < n - 1; j++) faces.push([i * n + j, i * n + j + 1, (i + 1) * n + j + 1, (i + 1) * n + j]);
  const sheet = { id: 's', shape: 'mesh', vertices, faces };
  assert.deepEqual(validateSpec(asset([sheet])), []); // 100×100 quads = 20 000 triangles: at the cap
  faces.push([0, 1, 2]);
  assert.match(errsOf(asset([sheet])), /20001 triangles, max 20000 per part/);
});

test('extrude polygon: concave footprint triangulates, volume = area × height, self-crossing refused', () => {
  const L = [[0, 0], [2, 0], [2, 1], [1, 1], [1, 2], [0, 2]]; // L shape, area 3
  assert.equal(triangulate(L).length, 4);
  assert.equal(triangulate([...L].reverse()).length, 4, 'either winding');
  const r = resolveSpec(asset([{ id: 'l', shape: 'extrude', polygon: L, height: 0.5 }]));
  assert.ok(near(r.stats.volume, 1.5));
  assert.equal(r.stats.triangles, 4 * 2 + 6 * 2);
  assert.match(errsOf(asset([{ id: 'x', shape: 'extrude', polygon: [[0, 0], [1, 1], [1, 0], [0, 1]], height: 1 }])), /simple outline/);
  assert.match(errsOf(asset([{ id: 'x', shape: 'extrude', height: 1 }])), /polygon \[\[x, z\], \.\.\.\] .* OR grid/);
});

test('extrude grid: runs merge into boxes, colours/heights per character, centred on the origin', () => {
  const grid = ['#####', '#   #', '# T #', '#####'];
  const spec = asset([{ id: 'w', shape: 'extrude', grid, cell: 2, height: 3, colors: { '#': '#808080', T: '#ff0000' }, heights: { T: 6 } }]);
  assert.deepEqual(validateSpec(spec), []);
  const p = resolveSpec(spec).parts[0];
  // top row, bottom row, left and right columns (rows 1-2), the tower = 5 boxes
  assert.equal(p.copies.length, 5);
  const top = p.copies.find((c) => close(c.s, [10, 3, 2]) && near(c.p[2], -3));
  assert.ok(top, 'top row = one 10 m box at z = -3');
  const side = p.copies.find((c) => close(c.s, [2, 3, 4]) && near(c.p[0], -4));
  assert.ok(side, 'left column rows 1-2 merged into one 2×4 box');
  const tower = p.copies.find((c) => c.c === '#ff0000');
  assert.ok(close(tower.s, [2, 6, 2]) && close(tower.p, [0, 3, 1]));
  assert.ok(close(p.half, [5, 3, 4]), 'box of the whole grid');
  assert.match(errsOf(asset([{ id: 'w', shape: 'extrude', grid: ['   '], height: 1 }])), /no solid cells/);
  assert.match(errsOf(asset([{ id: 'w', shape: 'extrude', grid, height: 1, scale: [2, 2, 2] }])), /use cell and height/);
});

test('lathe: profile revolves; r=0 points close it without degenerate triangles', () => {
  const part = { id: 'v', shape: 'lathe', profile: [[0, 0], [1, 0], [1, 2], [0, 2]], segments: 32 };
  const m = latheMesh(part);
  assert.equal(m.indices.length / 3, 32 * 4, 'bottom fan + side quads + top fan');
  const r = resolveSpec(asset([part]));
  assert.equal(r.stats.triangles, 128);
  assert.ok(Math.abs(r.stats.volume - Math.PI * 2) < 0.05, `≈ π r² h, got ${r.stats.volume}`);
  assert.match(errsOf(asset([{ ...part, profile: [[0, 0], [0, 1]] }])), /radius > 0/);
  assert.match(errsOf(asset([{ ...part, segments: 2 }])), /segments must be a whole number 3\.\.64/);
});

test('tube: closed curves wrap (no caps), open ones get caps; counted = generated', () => {
  const knot = { id: 'k', shape: 'tube', radius: 0.2, segments: 6, samples: 200, curve: { type: 'torus_knot', p: 2, q: 3, radius: 2 } };
  assert.equal(tubeMesh(knot).indices.length / 3, 200 * 6 * 2);
  const helix = { id: 'h', shape: 'tube', radius: 0.1, segments: 5, curve: { type: 'helix', radius: 1, height: 3, turns: 2 } };
  const n = Math.ceil(24 * 2) + 1;
  assert.equal(tubeMesh(helix).indices.length / 3, (n - 1) * 5 * 2 + 2 * 5);
  for (const part of [knot, helix]) {
    const r = resolveSpec(asset([part]));
    assert.deepEqual(validateSpec(asset([part])), []);
    assert.equal(r.stats.triangles, r.parts[0].geom.indices.length / 3);
  }
  // A straight open tube is a 10-sided prism: volume close to π r² L.
  const rod = { id: 'r', shape: 'tube', radius: 0.5, segments: 32, curve: { points: [[0, 0, 0], [0, 4, 0]] } };
  assert.ok(Math.abs(resolveSpec(asset([rod])).stats.volume - Math.PI * 0.25 * 4) < 0.05);
});

test('curves: named only, numeric params, no expression strings', () => {
  const t = (curve) => errsOf(asset([{ id: 't', shape: 'tube', radius: 0.1, curve }]));
  assert.match(t({ type: 'sin(x)*cos(y)' }), /curve\.type must be one of circle, helix, spiral, torus_knot, lissajous .*Arbitrary formulas are not supported/);
  assert.match(t({ type: 'torus_knot', radius: 2, p: 2.5 }), /curve\.p must be a whole number 1\.\.20/);
  assert.match(t({ type: 'helix', radius: 1 }), /helix needs height/);
  assert.match(t({ type: 'lissajous' }), /lissajous needs size/);
  assert.match(t({ type: 'circle', radius: 1, samples: 5000 }), /curve\.samples must be a whole number 2\.\.2000/);
  assert.match(t({ points: [[0, 0, 0]] }), /2\.\.2000 \[x, y, z\] points/);
  assert.equal(t({ type: 'lissajous', size: [4, 4, 4], a: 3, b: 2, c: 5 }), '');
});

test('instances: copies with rotation/scale/colour, exact box, volume = sum of copies', () => {
  const part = {
    id: 'i',
    shape: 'instances',
    of: { shape: 'box', size: [2, 1, 1] },
    items: [{ at: [0, 0.5, 0] }, { at: [5, 0.5, 0], rotation: [0, 90, 0], scale: 2, color: '#00ff00' }],
  };
  const r = resolveSpec(asset([part]));
  const p = r.parts[0];
  assert.equal(p.copies.length, 2);
  assert.deepEqual(p.copies[1].s, [2, 2, 2]);
  assert.equal(p.copies[1].c, '#00ff00');
  // second copy: 4×2×2 turned 90° about Y -> spans x 4..6, z -2..2 (the set is then lifted 0.5)
  const b = assetBounds(r).local;
  assert.ok(close(b.min, [-1, 0, -2]) && close(b.max, [6, 2, 2]), `${b.min} ${b.max}`);
  assert.ok(near(r.stats.volume, 2 + 16));
  assert.deepEqual([r.stats.triangles, r.stats.instances, r.stats.drawn], [12, 2, 24]);
  assert.equal(maxHp(asset([part])), 23);
});

test('instances: fix-it errors, nesting refused, items capped', () => {
  const e = errsOf(asset([{ id: 'i', shape: 'instances', of: { shape: 'instances' }, items: [{ at: [0, 0] }, { scale: 0 }] }]));
  assert.match(e, /instances need of:/);
  assert.match(e, /items\[0\]\.at must be \[x, y, z\]/);
  assert.match(e, /items\[1\]\.scale must be a number or \[x, y, z\]/);
  assert.match(errsOf(asset([{ id: 'i', shape: 'instances', of: { shape: 'box', size: [1, 1, 1], at: [0, 0, 0] }, items: [{ at: [0, 0, 0] }] }])), /of\.at isn't allowed/);
  const many = Array.from({ length: LIMITS.instances + 1 }, (_, k) => ({ at: [k % 50, 0, Math.floor(k / 50)] }));
  assert.match(errsOf(asset([{ id: 'i', shape: 'instances', of: { shape: 'box', size: [1, 1, 1] }, items: many }])), /items must be a list of 1\.\.5000/);
});

test('instances of a generated shape: base geometry shared, copies only add instances', () => {
  const part = { id: 'i', shape: 'instances', of: { shape: 'lathe', profile: [[0, 0], [0.5, 0], [0, 1]] }, items: [{ at: [0, 0, 0] }, { at: [2, 0, 0] }] };
  const r = resolveSpec(asset([part]));
  assert.ok(r.parts[0].base.geom.positions.length > 0);
  assert.equal(r.stats.triangles, 24); // one cone-ish lathe, 12 segments: bottom fan + side fan
  assert.equal(r.stats.drawn, 48);
});

test('repeat linear / grid: copy 0 where the part would be, steps add up, colours cycle', () => {
  const lin = resolveSpec(asset([{ id: 'p', shape: 'box', size: [1, 1, 1], at: [0, 0.5, 0], repeat: { mode: 'linear', count: 4, step: [2, 0, 0], colors: ['#ff0000', '#0000ff'] } }]));
  const c = lin.parts[0].copies;
  assert.deepEqual(c.map((x) => x.p[0]), [0, 2, 4, 6]);
  assert.deepEqual(c.map((x) => x.c), ['#ff0000', '#0000ff', '#ff0000', '#0000ff']);
  assert.ok(close(lin.parts[0].position, [0, 0.5, 0]));
  assert.ok(close(assetBounds(lin).local.max, [6.5, 1, 0.5]));
  const grid = resolveSpec(asset([{ id: 'p', shape: 'sphere', radius: 0.2, repeat: { mode: 'grid', count: [3, 2, 4], step: [1, 1, 1] } }]));
  assert.equal(grid.parts[0].copies.length, 24);
  assert.ok(near(grid.parts[0].position[1], 0.2), 'set rests on the ground');
  assert.deepEqual(grid.stats.instances, 24);
});

test('repeat radial faces out; scale_step and rotate_step compound; gradient runs start→end', () => {
  const r = resolveSpec(asset([{ id: 'p', shape: 'box', size: [0.2, 0.2, 1], at: [0, 1, 0], repeat: { mode: 'radial', count: 4, radius: 3, gradient: ['#000000', '#ffffff'] } }]));
  const c = r.parts[0].copies;
  assert.ok(close(c[0].p, [0, 0, 3]) && close(c[1].p, [3, 0, 0], 1e-9));
  // copy 1 at 90°: its long (z) side now points along x (outward)
  assert.ok(close(assetBounds({ ...r, parts: [{ ...r.parts[0] }] }).local.max, [3.5, 1.1, 3.5], 1e-9));
  assert.deepEqual([c[0].c, c[3].c], ['#000000', '#ffffff']);
  const s = resolveSpec(asset([{ id: 'p', shape: 'box', size: [1, 1, 1], repeat: { mode: 'linear', count: 3, step: [0, 1, 0], scale_step: 0.5, rotate_step: [0, 45, 0] } }]));
  assert.deepEqual(s.parts[0].copies.map((x) => x.s[0]), [1, 0.5, 0.25]);
  assert.ok(near(s.parts[0].copies[2].q[1], Math.sin(Math.PI / 4)), 'copy 2 turned 90° about Y');
});

test('repeat along a curve: evenly spread, optional align; explicit points resampled by length', () => {
  const r = resolveSpec(asset([{ id: 'p', shape: 'cone', radius: 0.1, height: 0.3, at: [0, 0, 0], repeat: { mode: 'curve', count: 8, curve: { type: 'circle', radius: 2 }, align: true } }]));
  assert.equal(r.parts[0].copies.length, 8);
  assert.ok(r.parts[0].copies.every((c) => near(Math.hypot(c.p[0], c.p[2]), 2)));
  const pts = resolveSpec(asset([{ id: 'p', shape: 'box', size: [0.1, 0.1, 0.1], at: [0, 0, 0], repeat: { mode: 'curve', count: 5, curve: { points: [[0, 0, 0], [1, 0, 0], [4, 0, 0]] } } }]));
  assert.deepEqual(pts.parts[0].copies.map((c) => c.p[0]), [0, 1, 2, 3, 4]);
});

test('repeat: errors and limits', () => {
  const e = (repeat) => errsOf(asset([{ id: 'p', shape: 'box', size: [1, 1, 1], repeat }]));
  assert.match(e({ mode: 'spiral' }), /repeat\.mode must be one of linear, grid, radial, curve/);
  assert.match(e({ mode: 'linear', count: 3 }), /needs step/);
  assert.match(e({ mode: 'grid', count: [100, 1, 100], step: [1, 1, 1] }), /repeat makes 10000 copies, max 5000/);
  assert.match(e({ mode: 'radial', count: 3, radius: 1, colors: ['#ffffff'], gradient: ['#000000', '#ffffff'] }), /not both/);
  assert.match(errsOf(asset([{ id: 'i', shape: 'instances', of: { shape: 'box', size: [1, 1, 1] }, items: [{ at: [0, 0, 0] }], repeat: { mode: 'linear', count: 2, step: [1, 0, 0] } }])), /already many copies/);
});

test('budgets: parts 256, triangles 50k, drawn 300k, dynamic colliders 256', () => {
  const box = (i) => ({ id: `b${i}`, shape: 'box', size: [1, 1, 1], at: [i, 0.5, 0] });
  assert.deepEqual(validateSpec(asset(Array.from({ length: 256 }, (_, i) => box(i)))), []);
  assert.match(errsOf(asset(Array.from({ length: 257 }, (_, i) => box(i)))), /257 parts, max 256 — for many copies of one shape use repeat, instances or an extrude grid/);
  const knot = (id) => ({ id, shape: 'tube', radius: 0.1, segments: 32, samples: 300, curve: { type: 'torus_knot', radius: 2 } }); // 19 200 triangles
  assert.match(errsOf(asset([knot('a'), knot('b'), knot('c')])), /57600 triangles, max 50000 per asset/);
  const lathe = { id: 'l', shape: 'lathe', segments: 64, profile: Array.from({ length: 80 }, (_, i) => [1, i * 0.1]) }; // 10 112 tris
  assert.match(errsOf(asset([{ ...lathe, repeat: { mode: 'linear', count: 40, step: [3, 0, 0] } }])), /triangles drawn .* max 300000/);
  const crowd = { id: 'c', shape: 'box', size: [0.2, 0.2, 0.2], repeat: { mode: 'linear', count: 300, step: [0.3, 0, 0] } };
  assert.equal(errsOf(asset([crowd])), '');
  assert.match(errsOf(asset([crowd], { physics: { body: 'dynamic' } })), /dynamic body can have at most 256 colliders/);
});

test('attach works on generated parts (by their box) and to them', () => {
  const r = resolveSpec(
    asset([
      { ...cube(), at: [0, 0, 0] },
      { id: 'top', shape: 'box', size: [1, 1, 1], attach: { to: 'm', anchor: 'top' } },
      { id: 'ring', shape: 'tube', radius: 0.1, curve: { type: 'circle', radius: 1 }, attach: { to: 'top', anchor: 'right' } },
    ]),
  );
  assert.ok(close(r.parts[1].position, [0.5, 1.5, 0.5]), 'on top of the cube mesh');
  const ring = r.parts[2];
  assert.ok(near(ring.center[0] - ring.half[0], 1), 'ring box starts at the box right face');
  assert.ok(near(ring.center[1], 1.5));
});

test('blobs: refs merge from opts.blobs; missing / bad blobs are fix-it errors; inlineBlobs undoes it', () => {
  const { vertices, faces } = cube();
  const hash = 'a'.repeat(64);
  const blobs = new Map([[hash, { vertices, faces }]]);
  const spec = asset([{ id: 'm', shape: 'mesh', blob: hash, color: '#123456' }]);
  assert.deepEqual(blobRefs(spec), [hash]);
  assert.deepEqual(validateSpec(spec, {}, { blobs }), []);
  assert.ok(near(resolveSpec(spec, {}, { blobs }).stats.volume, 1));
  assert.match(errsOf(spec), /blob "a{64}" not found — POST the data to \/api\/blobs first/);
  assert.match(errsOf(spec, { blobs: new Map([[hash, { vertices, faces, name: 'x' }]]) }), /may only hold/);
  assert.match(errsOf(asset([{ id: 'm', shape: 'mesh', blob: 'nope' }])), /sha256 hex/);
  const inl = inlineBlobs(spec, { blobs });
  assert.deepEqual(inl.parts[0], { vertices, faces, id: 'm', shape: 'mesh', color: '#123456' });
  assert.deepEqual(validateSpec(inl), []);
});

test('resolvedKey ignores generated arrays: same key with or without geometry', () => {
  const spec = JSON.parse(fs.readFileSync(new URL('../examples/staircase.json', import.meta.url), 'utf8'));
  const full = resolveSpec(spec);
  const lean = resolveSpec(spec, {}, { geometry: false });
  assert.ok(full.parts[1].copies && !lean.parts[1].copies);
  assert.equal(resolvedKey(full), resolvedKey(lean));
  assert.ok(resolvedKey(full).length < 3000);
  const moved = { ...spec, parts: spec.parts.map((p) => (p.id === 'rail' ? { ...p, radius: 0.07 } : p)) };
  assert.notEqual(resolvedKey(resolveSpec(moved)), resolvedKey(full));
});

test('resolveWorld passes opts through; v1 world untouched', () => {
  const seed = JSON.parse(fs.readFileSync(new URL('../world.seed.json', import.meta.url), 'utf8'));
  const a = resolveWorld(seed);
  const b = resolveWorld(seed, { geometry: false });
  assert.deepEqual(a.assets.map(resolvedKey), b.assets.map(resolvedKey));
  assert.ok(a.assets.every((x) => x.stats.instances === 0));
  assert.deepEqual(expandParts(seed.assets[0]).parts.map((p) => p.position), resolveSpec(seed.assets[0], seed.landmarks).parts.map((p) => p.position));
});

test('meshInfo: an open sheet has its volume clamped to its box', () => {
  const sheet = { positions: Float32Array.from([0, 0, 0, 1, 0, 0, 0, 0, 1]), indices: Uint32Array.from([0, 1, 2]), colors: null };
  assert.equal(meshInfo(sheet).volume, 0);
});

test('visible / collider: looks-only meshes with invisible primitive colliders (code mode blobs)', () => {
  const body = { ...cube(), collider: false };
  const hit = { id: 'c', shape: 'sphere', radius: 0.5, at: [0.5, 0.5, 0.5], visible: false };
  const spec = asset([body, hit]);
  assert.deepEqual(validateSpec(spec), []);
  // HP / mass count the visible solid once, not again for its stand-in collider
  assert.equal(expandParts(spec).stats.volume, expandParts(asset([cube()])).stats.volume);
  assert.equal(maxHp(spec), maxHp(asset([cube()])));
  // a flag change rebuilds the asset (it is in the diff key)
  assert.notEqual(resolvedKey(resolveSpec(spec)), resolvedKey(resolveSpec(asset([cube(), hit]))));
  assert.match(errsOf(asset([{ ...cube(), visible: 'no' }])), /visible must be true or false/);
  assert.match(errsOf(asset([{ ...cube(), visible: false, collider: false }])), /neither show nor collide/);
  assert.match(errsOf(asset([body], { physics: { body: 'dynamic' } })), /needs at least one part with a collider/);
  assert.deepEqual(validateSpec(asset([body, hit], { physics: { body: 'dynamic' } })), []);
  // a dynamic body's collider budget doesn't count looks-only copies
  const dust = { id: 'd', shape: 'instances', of: { shape: 'box', size: [0.1, 0.1, 0.1] }, collider: false,
    items: Array.from({ length: 300 }, (_, i) => ({ at: [i * 0.1, 0, 0] })) };
  assert.deepEqual(validateSpec(asset([{ id: 'b', shape: 'box', size: [1, 1, 1] }, dust], { physics: { body: 'dynamic' } })), []);
});

test('boxFallbackOffset: a flat generated shape keeps its centre offset per copy', () => {
  // a flat square from x 2..3, z 0..1: no convex hull possible, so main.js
  // gives each copy a box -- which must sit at the square, not the origin
  const flat = { shape: 'mesh', vertices: [[2, 0, 0], [3, 0, 0], [3, 0, 1], [2, 0, 1]], faces: [[0, 1, 2, 3]] };
  const r = resolveSpec(asset([{ id: 'i', shape: 'instances', of: flat, items: [{ at: [0, 0, 0], scale: 2 }] }]));
  const base = r.parts[0].base;
  assert.ok(close(boxFallbackOffset(base, [1, 1, 1]), [2.5, 0, 0.5]));
  assert.ok(close(boxFallbackOffset(base, [2, 2, 2]), [5, 0, 1]));
});

test('destroyed asset with an unresolvable blob: no error with destroyedBlobsOptional (browser), still an error by default (server)', () => {
  const h = 'a'.repeat(64);
  const world = {
    landmarks: {},
    assets: [{ name: 'gone', placement: { at: [0, 0] }, parts: [{ id: 'm', shape: 'mesh', blob: h }], destroyed: { at: new Date().toISOString(), by: 'x' } }],
  };
  const strict = resolveWorld(world, { blobs: new Map() });
  assert.ok(strict.errors.some((e) => e.includes('not found')), 'default stays strict');
  const lenient = resolveWorld(world, { blobs: new Map(), destroyedBlobsOptional: true });
  assert.deepEqual(lenient.errors, []);
  assert.deepEqual(lenient.destroyed.map((d) => d.name), ['gone']);
  // a LIVE asset with a missing blob is still reported even in lenient mode
  const live = structuredClone(world);
  delete live.assets[0].destroyed;
  assert.ok(resolveWorld(live, { blobs: new Map(), destroyedBlobsOptional: true }).errors.some((e) => e.includes('not found')));
});
