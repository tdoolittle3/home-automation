// flow parts (docs/world.md "Flow parts"): the model's curve/radius/color
// functions compiled to GLSL by worldgen/vibe.py and run in the client's
// vertex shader to animate a tube template. Same whitelist rules as sdf
// parts: only what the compiler emits gets through. npm test
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { validateSpec, resolveSpec, assetBounds, flowGlslErrors, flowTris, BULK_KEYS } from '../public/spec.js';

// Real worldgen/vibe.py output (Program.glsl(2.5, [0.1, -0.2, 0], 1.0)).
const GLSL =
  'vec3 f_curve(float v_i, float v_s) {\n  return vec3(sin((((6.0 * v_s) + (0.5 * uTime)) + v_i)), (v_s * 2.0), cos(((4.0 * v_s) + v_i)));\n}\n' +
  'float f_radius(float v_i, float v_s) {\n  return (0.1 + (0.05 * sin(((9.0 * v_s) - uTime))));\n}\n' +
  'vec3 f_color(float v_i, float v_s) {\n  return mix(vec3(0.2, 0.4, 0.9), vec3(1.0, 0.6, 0.2), v_s);\n}\n' +
  'vec3 curveMain(float v_i, float v_s) { return (f_curve(v_i, v_s) - vec3(0.1, -0.2, 0.0)) * 2.5; }\n' +
  'float radiusMain(float v_i, float v_s) { return max(f_radius(v_i, v_s) * 2.5, 0.015); }\n' +
  'vec3 colorMain(float v_i, float v_s) { return clamp(f_color(v_i, v_s), 0.0, 1.0); }\n';

const SAMPLES = 5;
const standIn = (id) => ({
  id,
  shape: 'mesh',
  vertices: [[-1, 0, -1], [1, 0, -1], [0, 0, 1], [0, 2, 0]],
  faces: [[0, 1, 2], [0, 3, 1], [1, 3, 2], [2, 3, 0]],
  visible: false,
  at: [0, 0, 0],
});
const frame = (strands) => Array.from({ length: strands * SAMPLES }, () => [1, 0, 0]).flat();
const flowPart = (extra = {}) => ({
  id: 'vibe', shape: 'flow', glsl: GLSL, strands: 2, samples: SAMPLES, sides: [8, 16], frame: frame(2),
  size: [6, 5, 6], at: [0, 2.5, 0], collider: false, meshes: ['vibe_0', 'vibe_1'], ...extra,
});
const asset = (parts) => ({ name: 'a', placement: { at: [0, 0] }, parts });
const errs = (spec) => validateSpec(spec, {}).join('\n');

test('compiler output passes the flow whitelist', () => {
  assert.deepEqual(flowGlslErrors(GLSL), []);
  assert.equal(errs(asset([standIn('vibe_0'), standIn('vibe_1'), flowPart()])), '');
});

test('colour is optional', () => {
  const g = GLSL.replace(/vec3 f_color[\s\S]*?\n}\n/, '').replace(/vec3 colorMain.*\n/, '');
  assert.deepEqual(flowGlslErrors(g), []);
});

test('anything the compiler would not emit is refused', () => {
  const bad = (g) => flowGlslErrors(g).join('\n');
  assert.match(bad(GLSL + 'uniform sampler2D tex;\n'), /not allowed/);
  assert.match(bad(GLSL.replace('uTime', 'gl_Position')), /not allowed/);
  assert.match(bad(GLSL + '#define X 1\n'), /unexpected character/);
  assert.match(bad(GLSL.replace('vec3 curveMain(float v_i, float v_s)', 'vec3 curveMain(float v_s)')), /missing vec3 curveMain/);
  assert.match(bad(GLSL.replace(/float radiusMain.*\n/, '')), /missing float radiusMain/);
  assert.match(bad(GLSL + 'float sdfMain(vec3 p) { return 0.0; }\n'), /no sdfMain/);
  assert.match(bad(''), /must be the string worldgen\/vibe\.py produced/);
});

test('the shape fields are checked', () => {
  const e = (extra) => errs(asset([standIn('vibe_0'), standIn('vibe_1'), flowPart(extra)]));
  assert.match(e({ collider: true }), /no collider of its own/);
  assert.match(e({ sides: [8] }), /one whole number 3\.\.32 per strand/);
  assert.match(e({ sides: [8, 64] }), /one whole number 3\.\.32 per strand/);
  assert.match(e({ frame: frame(1) }), /strands x samples x 3/);
  assert.match(e({ frame: frame(2).map(() => 7) }), /unit vectors/);
  assert.match(e({ strands: 17, sides: Array(17).fill(8) }), /strands/);
  assert.match(e({ size: [6, 5] }), /size/);
  assert.match(e({ scale: [2, 2, 2] }), /can't be scaled/);
  assert.match(e({ meshes: ['Bad Id'] }), /meshes must list/);
  assert.match(errs(asset([{ id: 'i', shape: 'instances', of: flowPart(), items: [{ at: [0, 0, 0] }] }])), /can't be copied/);
});

test('its template triangles count toward the asset budget', () => {
  const p = flowPart();
  assert.equal(flowTris(p), (SAMPLES - 1) * 8 * 2 + 16 + (SAMPLES - 1) * 16 * 2 + 32);
  const big = flowPart({ samples: 2000, frame: frame(2).concat(Array(2 * 1995 * 3).fill(0)), sides: [32, 32] });
  assert.match(errs(asset([big])), /triangles/);
});

test('resolves with its box; bounds come from the stand-ins', () => {
  const r = resolveSpec(asset([standIn('vibe_0'), standIn('vibe_1'), flowPart()]), {}, { geometry: false });
  const f = r.parts.find((p) => p.shape === 'flow');
  assert.deepEqual(f.position, [0, 2.5, 0]);
  assert.deepEqual(f.half, [3, 2.5, 3]);
  const b = assetBounds(r);
  assert.deepEqual(b.size.map((v) => Math.round(v * 10) / 10), [2, 2, 2]); // the stand-ins, not the 6x5x6 box
});

test('glsl and frame are bulk data the server may move to a blob', () => {
  assert.ok(BULK_KEYS.includes('glsl'));
  assert.ok(BULK_KEYS.includes('frame'));
});

test('facet (low poly) is an optional boolean', () => {
  const e = (extra) => errs(asset([standIn('vibe_0'), standIn('vibe_1'), flowPart(extra)]));
  assert.equal(e({ facet: true }), '');
  assert.equal(e({ facet: false }), '');
  assert.match(e({ facet: 'yes' }), /facet must be true or false/);
  const r = resolveSpec(asset([standIn('vibe_0'), standIn('vibe_1'), flowPart({ facet: true })]), {}, { geometry: false });
  assert.equal(r.parts.find((p) => p.shape === 'flow').facet, true); // reaches build.js
});
