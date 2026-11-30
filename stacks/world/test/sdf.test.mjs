// sdf parts (docs/world.md "SDF parts"): a distance function compiled to
// GLSL by worldgen/sdf.py and raymarched by the client. The GLSL runs on
// every viewer's GPU, so the validator only lets through what the compiler
// emits. npm test   (CI: "world tests" job)
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { validateSpec, resolveSpec, assetBounds, sdfGlslErrors, BULK_KEYS } from '../public/spec.js';

// Real worldgen/sdf.py output: helpers, a bounded loop, a ternary, colour,
// and sdfMain/colorMain offset to the box centre.
const GLSL =
  'float f_sdSphere(vec3 v_p, float v_r) {\n  return (length(v_p) - v_r);\n}\n' +
  'float f_sdBox(vec3 v_p, vec3 v_b) {\n  vec3 v_q = vec3(0.0);\n  v_q = (abs(v_p) - v_b);\n' +
  '  return (length(max(v_q, 0.0)) + min(max(v_q.x, max(v_q.y, v_q.z)), 0.0));\n}\n' +
  'float f_sdf(vec3 v_p) {\n  float v_s = 0.0;\n  float v_i = 0.0;\n  v_s = 0.0;\n' +
  '  for (int _i0 = 0; _i0 < 3; _i0++) {\n    v_i = float(_i0);\n' +
  '    v_s = (v_s + f_sdSphere((v_p - vec3(v_i, 0.0, 0.0)), 0.4));\n  }\n' +
  '  return ((v_p.y > 0.0) ? min(v_s, f_sdBox(v_p, vec3(0.5))) : f_sdBox(v_p, vec3(0.5)));\n}\n' +
  'vec3 f_color(vec3 v_p) {\n  return vec3(0.5, 0.6, 0.7);\n}\n' +
  'float sdfMain(vec3 p) { return f_sdf((p + vec3(0.0, 0.5, 0.0))); }\n' +
  'vec3 colorMain(vec3 p) { return clamp(f_color((p + vec3(0.0, 0.5, 0.0))), 0.0, 1.0); }\n';

const standIn = () => ({
  id: 'body',
  shape: 'mesh',
  vertices: [[-1, 0, -1], [1, 0, -1], [0, 0, 1], [0, 2, 0]],
  faces: [[0, 1, 2], [0, 3, 1], [1, 3, 2], [2, 3, 0]],
  visible: false,
  at: [0, 0, 0],
});
const sdfPart = (extra = {}) => ({ id: 'body_fx', shape: 'sdf', size: [3, 3, 3], glsl: GLSL, step: 0.9, collider: false, mesh: 'body', at: [0, 1.5, 0], ...extra });
const asset = (parts) => ({ name: 'a', placement: { at: [0, 0] }, parts });
const errs = (spec) => validateSpec(spec, {}).join('\n');

test('compiler output passes the GLSL whitelist', () => {
  assert.deepEqual(sdfGlslErrors(GLSL), []);
  assert.equal(errs(asset([standIn(), sdfPart()])), '');
});

test('anything the compiler would not emit is refused', () => {
  const bad = {
    preprocessor: GLSL + '#define X 1\n',
    uniform: 'uniform sampler2D tex;\n' + GLSL,
    texture: GLSL.replace('length(v_p)', 'texture(tex, v_p.xy).x'),
    builtinVar: GLSL.replace('return (length(v_p) - v_r);', 'gl_FragColor = vec4(1.0); return 0.0;'),
    whileLoop: GLSL.replace('for (int _i0 = 0; _i0 < 3; _i0++)', 'while (true)'),
    hugeLoop: GLSL.replace('_i0 < 3;', '_i0 < 100000;'),
    loopShape: GLSL.replace('_i0++', '_i0 += 0'),
    discard: GLSL.replace('return (length(v_p) - v_r);', 'discard;'),
    unprefixed: GLSL.replace(/v_r\b/g, 'radius'),
    doubleUnderscore: GLSL.replace(/v_s\b/g, 'v__s'),
    noMain: GLSL.replace('float sdfMain', 'float otherMain'),
    braces: GLSL + '}',
    strings: GLSL + '"x"',
    tooLong: GLSL + ' '.repeat(30000),
  };
  for (const [what, g] of Object.entries(bad)) assert.notDeepEqual(sdfGlslErrors(g), [], what);
  assert.ok(sdfGlslErrors(42).length);
});

test('sdf part rules: size, no collider, no scale/repeat, not in instances', () => {
  assert.match(errs(asset([standIn(), sdfPart({ size: [3, 3] })])), /size \[x, y, z\]/);
  assert.match(errs(asset([standIn(), sdfPart({ collider: true })])), /set collider: false/);
  assert.match(errs(asset([standIn(), sdfPart({ scale: [2, 2, 2] })])), /can't be scaled/);
  assert.match(errs(asset([standIn(), sdfPart({ repeat: { mode: 'linear', count: 2, step: [1, 0, 0] } })])), /can't repeat/);
  assert.match(errs(asset([standIn(), sdfPart({ step: 3 })])), /step must be/);
  assert.match(
    errs(asset([{ id: 'i', shape: 'instances', of: { shape: 'sdf', size: [1, 1, 1], glsl: GLSL, collider: false }, items: [{ at: [0, 0, 0] }] }])),
    /can't be copied by instances/,
  );
});

test('sdf resolves like a box; framing uses its stand-in mesh', () => {
  const r = resolveSpec(asset([standIn(), sdfPart()]), {});
  const fx = r.parts.find((p) => p.id === 'body_fx');
  assert.deepEqual(fx.position, [0, 1.5, 0]);
  assert.deepEqual(fx.half, [1.5, 1.5, 1.5]);
  assert.equal(fx.glsl, GLSL);
  assert.equal(r.stats.triangles, 4 + 12);
  const b = assetBounds(r);
  assert.ok(b.local.max[1] <= 2.0001 && b.local.min[0] >= -1.0001, JSON.stringify(b)); // the mesh, not the 3 m box
});

test('glsl is bulk data (moves into a blob like vertices)', () => {
  assert.ok(BULK_KEYS.includes('glsl'));
});
