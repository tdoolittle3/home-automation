// Surroundings for the walk/fly client (main.js only — the preview contact
// sheet keeps its neutral grey studio): a twilight sky dome with slow aurora
// bands and soft stars, lavender haze, cool light, a pearl ground with faint
// glowing contour lines, and a few drifting motes of light.
//
// Everything here is cheap on purpose: one sky shader, one ground material,
// one Points draw — no post-processing. All of it is visual only; physics
// still walks on the flat slab main.js creates.
//
// That is the default "meadow" scene. A world document can pick another one
// (docs/world/scenes.md): setScene swaps sky, light, fog and ground in place.

import * as THREE from 'three';
import { createValley, VALLEY_LOOK } from './valley.js';

// The haze (fog) colour is exactly the sky's colour at the horizon (base
// colour plus its glow), so distant ground and sculptures dissolve into the
// sky instead of meeting it at a seam.
const HORIZON = new THREE.Color('#c4b6e6');
export const HAZE = HORIZON.clone().multiplyScalar(1.18);
const SKY_MID = new THREE.Color('#7d7fcf');
const SKY_ZENITH = new THREE.Color('#1c1f52');
const AURORA_A = new THREE.Color('#7ff5d6');
const AURORA_B = new THREE.Color('#c994ff');

const skyVert = /* glsl */ `
varying vec3 vDir;
void main() {
  vDir = position;
  vec4 p = projectionMatrix * modelViewMatrix * vec4(position, 1.0);
  gl_Position = p.xyww; // pinned to the far plane: always behind everything
}`;

const skyFrag = /* glsl */ `
uniform float uTime;
uniform float uStarScale;
uniform vec3 uHorizon;
uniform vec3 uMid;
uniform vec3 uZenith;
uniform vec3 uAuroraA;
uniform vec3 uAuroraB;
varying vec3 vDir;

float hash3(vec3 p) {
  p = fract(p * 0.3183099 + 0.1);
  p *= 17.0;
  return fract(p.x * p.y * p.z * (p.x + p.y + p.z));
}

void main() {
  vec3 d = normalize(vDir);
  float h = d.y;
  float t = uTime;

  // Twilight gradient: luminous lavender horizon -> periwinkle -> deep indigo.
  vec3 col = mix(uHorizon, uMid, smoothstep(-0.02, 0.38, h));
  col = mix(col, uZenith, smoothstep(0.32, 1.0, h));
  col += uHorizon * 0.18 * exp(-max(h, 0.0) * 14.0); // glow hugging the horizon

  // Aurora: soft curtains in the mid sky, drifting very slowly.
  float az = atan(d.z, d.x);
  float wave = az * 3.0 + t * 0.025 + sin(az * 5.0 - t * 0.04) * 0.9 + h * 3.5;
  float curtain = smoothstep(0.12, 0.4, h) * (1.0 - smoothstep(0.5, 0.88, h));
  float a = pow(0.5 + 0.5 * sin(wave), 5.0) * curtain;
  float folds = 0.65 + 0.35 * sin(az * 19.0 + h * 26.0 + t * 0.15);
  vec3 tint = mix(uAuroraA, uAuroraB, 0.5 + 0.5 * sin(az * 2.0 - t * 0.02));
  col += tint * a * folds * 0.45;

  // Soft stars: one candidate per direction cell, most cells empty.
  vec3 c = d * uStarScale;
  vec3 cell = floor(c);
  float r = hash3(cell);
  if (r > 0.9) {
    vec3 off = vec3(hash3(cell + 7.1), hash3(cell + 3.7), hash3(cell + 1.3)) - 0.5;
    float dist = length(fract(c) - 0.5 - off * 0.5);
    float twinkle = 0.65 + 0.35 * sin(t * (0.6 + r * 1.5) + r * 60.0);
    float s = smoothstep(0.16, 0.0, dist) * twinkle * smoothstep(0.08, 0.45, h);
    col += vec3(0.95, 0.93, 1.0) * s * (r - 0.9) * 9.0;
  }

  gl_FragColor = vec4(col, 1.0);
  #include <tonemapping_fragment>
  #include <colorspace_fragment>
}`;

function makeSky(touchDevice) {
  const mat = new THREE.ShaderMaterial({
    uniforms: {
      uTime: { value: 0 },
      // Fewer, larger star cells on phones (smaller screens, lower ratio).
      uStarScale: { value: touchDevice ? 90 : 140 },
      uHorizon: { value: HORIZON },
      uMid: { value: SKY_MID },
      uZenith: { value: SKY_ZENITH },
      uAuroraA: { value: AURORA_A },
      uAuroraB: { value: AURORA_B },
    },
    vertexShader: skyVert,
    fragmentShader: skyFrag,
    side: THREE.BackSide,
    depthWrite: false,
    fog: false,
  });
  const sky = new THREE.Mesh(new THREE.SphereGeometry(300, 32, 16), mat);
  sky.frustumCulled = false;
  sky.renderOrder = -1;
  sky.name = 'sky';
  return sky;
}

// Pearl ground: large soft swirls of pearl / lilac / pale teal, with faint
// glowing contour lines of that same field that breathe slowly and fade out
// with distance. MeshStandardMaterial underneath, so shadows and fog work.
function groundMaterial(uniforms) {
  const mat = new THREE.MeshStandardMaterial({ color: '#ffffff', roughness: 0.62, metalness: 0 });
  mat.onBeforeCompile = (shader) => {
    shader.uniforms.uTime = uniforms.uTime;
    shader.vertexShader = shader.vertexShader
      .replace('#include <common>', '#include <common>\nvarying vec3 vGroundPos;')
      .replace('#include <begin_vertex>', '#include <begin_vertex>\nvGroundPos = (modelMatrix * vec4(transformed, 1.0)).xyz;');
    shader.fragmentShader = shader.fragmentShader
      .replace(
        '#include <common>',
        `#include <common>
varying vec3 vGroundPos;
uniform float uTime;
float groundField(vec2 p) {
  return sin(p.x * 0.045 + sin(p.y * 0.031) * 1.6) * cos(p.y * 0.052 - p.x * 0.021)
       + 0.35 * sin(length(p) * 0.09);
}`,
      )
      .replace(
        '#include <color_fragment>',
        `#include <color_fragment>
vec2 gp = vGroundPos.xz;
float gf = groundField(gp);
vec3 pearl = vec3(0.80, 0.78, 0.90);
vec3 lilac = vec3(0.62, 0.55, 0.85);
vec3 teal = vec3(0.50, 0.78, 0.82);
vec3 gcol = mix(lilac, teal, smoothstep(-0.8, 0.9, gf));
gcol = mix(gcol, pearl, 0.3 + 0.2 * sin(gf * 2.3 + 1.0));
diffuseColor.rgb *= gcol;`,
      )
      .replace(
        '#include <emissivemap_fragment>',
        `#include <emissivemap_fragment>
float iso = gf * 3.0;
float line = 1.0 - min(abs(fract(iso) - 0.5) / max(fwidth(iso), 1e-4), 1.0);
float camD = length(vGroundPos - cameraPosition);
float breathe = 0.55 + 0.45 * sin(uTime * 0.35 - length(gp) * 0.08);
totalEmissiveRadiance += vec3(0.55, 0.95, 1.0) * line * breathe * 0.22 * (1.0 - smoothstep(25.0, 90.0, camD));`,
      );
  };
  return mat;
}

function makeGround(uniforms) {
  // Same coarse grid and tiny (±4 cm) height noise as before so feet never
  // visibly float or sink on the flat physics slab — now smooth-shaded for a
  // soft, pearly surface instead of facets.
  const g = new THREE.PlaneGeometry(400, 400, 80, 80);
  g.rotateX(-Math.PI / 2);
  const pos = g.attributes.position;
  for (let i = 0; i < pos.count; i++) {
    const x = pos.getX(i);
    const z = pos.getZ(i);
    pos.setY(i, (Math.sin(x * 1.7 + z * 0.9) + Math.cos(z * 1.3 - x * 0.6)) * 0.02);
  }
  g.computeVertexNormals();
  const ground = new THREE.Mesh(g, groundMaterial(uniforms));
  ground.receiveShadow = true;
  ground.name = 'ground';
  return ground;
}

// Motes: drifting points of light in a box that follows the camera. All the
// motion happens in the vertex shader (wrap-around), so the CPU does nothing.
const MOTE_BOX = 50;
function makeMotes(count, uniforms) {
  const g = new THREE.BufferGeometry();
  const base = new Float32Array(count * 3);
  const seed = new Float32Array(count);
  for (let i = 0; i < count; i++) {
    base[i * 3] = (Math.random() - 0.5) * MOTE_BOX;
    base[i * 3 + 1] = Math.random() * 14;
    base[i * 3 + 2] = (Math.random() - 0.5) * MOTE_BOX;
    seed[i] = Math.random();
  }
  g.setAttribute('position', new THREE.BufferAttribute(base, 3));
  g.setAttribute('seed', new THREE.BufferAttribute(seed, 1));
  const mat = new THREE.ShaderMaterial({
    uniforms: { uTime: uniforms.uTime, uCenter: uniforms.uCenter, uPixel: uniforms.uPixel },
    vertexShader: /* glsl */ `
uniform float uTime;
uniform vec3 uCenter;
uniform float uPixel;
attribute float seed;
varying float vAlpha;
void main() {
  float hb = ${(MOTE_BOX / 2).toFixed(1)};
  vec3 p = position;
  p.x += sin(uTime * 0.11 + seed * 40.0) * 2.0 + uTime * 0.25;
  p.z += cos(uTime * 0.09 + seed * 30.0) * 2.0;
  p.y = mod(p.y + uTime * (0.08 + seed * 0.12), 14.0) + 0.2;
  p.xz = mod(p.xz - uCenter.xz + hb, 2.0 * hb) - hb + uCenter.xz;
  vec4 mv = modelViewMatrix * vec4(p, 1.0);
  gl_Position = projectionMatrix * mv;
  gl_PointSize = uPixel * (0.6 + seed * 0.8) * 9.0 / max(-mv.z, 1.0);
  float edge = 1.0 - smoothstep(hb * 0.6, hb, length(p.xz - uCenter.xz));
  float lifeY = smoothstep(0.2, 2.0, p.y) * (1.0 - smoothstep(10.0, 14.0, p.y));
  vAlpha = edge * lifeY * (0.5 + 0.5 * sin(uTime * 0.8 + seed * 50.0));
}`,
    fragmentShader: /* glsl */ `
varying float vAlpha;
void main() {
  float r = length(gl_PointCoord - 0.5);
  float a = smoothstep(0.5, 0.0, r) * vAlpha * 0.7;
  gl_FragColor = vec4(vec3(0.85, 0.97, 1.0) * a, a);
}`,
    transparent: true,
    depthWrite: false,
    blending: THREE.AdditiveBlending,
  });
  const motes = new THREE.Points(g, mat);
  motes.frustumCulled = false;
  motes.name = 'motes';
  return motes;
}

// Landmarks (placement anchors): same discs as before, restyled to fit.
const LANDMARK_MATERIALS = {
  pond: () => new THREE.MeshStandardMaterial({
    color: '#5cc8d6', emissive: '#2a9fb8', emissiveIntensity: 0.45,
    roughness: 0.12, metalness: 0, transparent: true, opacity: 0.88,
  }),
  plaza: () => new THREE.MeshStandardMaterial({
    color: '#f1ecfa', emissive: '#b7a6ff', emissiveIntensity: 0.12, roughness: 0.45, metalness: 0,
  }),
  path: () => new THREE.MeshStandardMaterial({
    color: '#eadbf3', emissive: '#d9b8ff', emissiveIntensity: 0.1, roughness: 0.55, metalness: 0,
  }),
};
// In the valley: ice and packed dirt, no glow.
const VALLEY_LANDMARKS = {
  pond: () => new THREE.MeshStandardMaterial({ color: '#a9d3e6', roughness: 0.18, metalness: 0 }),
  plaza: () => new THREE.MeshStandardMaterial({ color: '#9c8160', roughness: 1, metalness: 0 }),
  path: () => new THREE.MeshStandardMaterial({ color: '#a48a68', roughness: 1, metalness: 0 }),
};
const RING_COLOR = { pond: '#9ff7ff', plaza: '#d8ccff' };
const landmarkMats = new Map();
const ringMats = new Map();

export function landmarkMesh(kind, radius, preset = 'meadow') {
  const valley = preset === 'mountain_valley';
  const make = (valley ? VALLEY_LANDMARKS : LANDMARK_MATERIALS)[kind];
  if (!make) return null;
  const key = `${preset}:${kind}`;
  if (!landmarkMats.has(key)) landmarkMats.set(key, make());
  const mesh = new THREE.Mesh(new THREE.CylinderGeometry(radius, radius, 0.04, 40), landmarkMats.get(key));
  mesh.receiveShadow = true;
  if (RING_COLOR[kind] && !valley) {
    // A thin glowing rim just above the disc.
    if (!ringMats.has(kind)) {
      ringMats.set(kind, new THREE.MeshBasicMaterial({
        color: RING_COLOR[kind], transparent: true, opacity: 0.5, blending: THREE.AdditiveBlending, depthWrite: false,
      }));
    }
    const ring = new THREE.Mesh(new THREE.RingGeometry(radius - 0.06, radius + 0.06, 64), ringMats.get(kind));
    ring.rotation.x = -Math.PI / 2;
    ring.position.y = 0.025;
    mesh.add(ring);
  }
  return mesh;
}

// Installs sky, haze, lights and ground into the scene. Returns the sun (main
// moves its shadow frustum with the player), update(t, camera) for the
// per-frame animation uniforms, and setScene(preset, camera), which returns
// the terrain grid to collide with (null = flat).
export function createAmbience(scene, { touchDevice, pixelRatio }) {
  const uniforms = {
    uTime: { value: 0 },
    uCenter: { value: new THREE.Vector3() },
    uPixel: { value: pixelRatio },
  };

  scene.background = HAZE; // seen only for a frame before the dome draws
  // Luminous haze: starts a little closer than before, ends before the dome.
  scene.fog = new THREE.Fog(HAZE, 40, 175);

  const sky = makeSky(touchDevice);
  scene.add(sky);

  // Cool, soft light: pale periwinkle sky, lilac bounce from the pearl ground,
  // and a moonlit white key that still casts crisp shadows for the sculptures.
  const hemi = new THREE.HemisphereLight('#d9defc', '#b59fd9', 1.15);
  scene.add(hemi);
  const sun = new THREE.DirectionalLight('#f3efff', 1.9);
  sun.castShadow = true;
  sun.shadow.mapSize.set(touchDevice ? 1024 : 2048, touchDevice ? 1024 : 2048);
  Object.assign(sun.shadow.camera, { left: -40, right: 40, top: 40, bottom: -40, near: 1, far: 150 });
  sun.shadow.bias = -0.0005;
  scene.add(sun, sun.target);

  const ground = makeGround(uniforms);
  scene.add(ground);
  const motes = makeMotes(touchDevice ? 90 : 220, uniforms);
  scene.add(motes);

  const MEADOW_LOOK = {
    fog: { color: HAZE, near: 40, far: 175 },
    hemi: { sky: '#d9defc', ground: '#b59fd9', intensity: 1.15 },
    sun: { color: '#f3efff', intensity: 1.9 },
    cameraFar: 400,
  };
  let valley = null; // built the first time a world asks for it, then kept

  return {
    sun,
    setScene(preset, camera) {
      const inValley = preset === 'mountain_valley';
      if (inValley && !valley) {
        valley = createValley({ touchDevice });
        scene.add(valley.group);
      }
      if (valley) valley.group.visible = inValley;
      for (const o of [sky, ground, motes]) o.visible = !inValley;
      const look = inValley ? VALLEY_LOOK : MEADOW_LOOK;
      scene.background = look.fog.color;
      scene.fog.color.copy(look.fog.color);
      scene.fog.near = look.fog.near;
      scene.fog.far = look.fog.far;
      hemi.color.set(look.hemi.sky);
      hemi.groundColor.set(look.hemi.ground);
      hemi.intensity = look.hemi.intensity;
      sun.color.set(look.sun.color);
      sun.intensity = look.sun.intensity;
      camera.far = look.cameraFar;
      camera.updateProjectionMatrix();
      return inValley ? valley.grid : null;
    },
    update(t, camera) {
      if (valley?.group.visible) valley.update(t, camera);
      uniforms.uTime.value = t;
      sky.material.uniforms.uTime.value = t;
      sky.position.copy(camera.position);
      uniforms.uCenter.value.copy(camera.position);
    },
  };
}
