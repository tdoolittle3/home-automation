// The "mountain_valley" scene: early winter in a Colorado box canyon. Clear
// daylight, faceted mountains with snow above the treeline, pines and two ski
// runs. Shape comes from terrain.js; this file only draws it.
//
// Cost: one terrain mesh (~9-10k triangles), one instanced draw of pines, one
// sky shader. Nothing here casts shadows; the ground receives them.

import * as THREE from 'three';
import { valleyGrid, valleyTrees, onSkiRun, noise2, hash2 } from './terrain.js';

const HORIZON = new THREE.Color('#cfe0ee');
export const VALLEY_LOOK = {
  fog: { color: HORIZON, near: 90, far: 620 },
  hemi: { sky: '#dcebfa', ground: '#b8a88c', intensity: 1.25 },
  sun: { color: '#fff1d6', intensity: 2.6 },
  cameraFar: 700,
};

const skyVert = /* glsl */ `
varying vec3 vDir;
void main() {
  vDir = position;
  vec4 p = projectionMatrix * modelViewMatrix * vec4(position, 1.0);
  gl_Position = p.xyww; // pinned to the far plane: always behind everything
}`;

const skyFrag = /* glsl */ `
uniform float uTime;
uniform vec3 uHorizon;
uniform vec3 uSun;
varying vec3 vDir;
// Integer hash: a float one rounds differently for a corner shared by two
// cells, which shows as straight seams across the clouds.
float hash(ivec2 p) {
  uint h = uint(p.x) * 374761393u + uint(p.y) * 668265263u;
  h = (h ^ (h >> 13)) * 1274126177u;
  return float((h ^ (h >> 16)) & 0xffffu) / 65535.0;
}
float vnoise(vec2 p) {
  ivec2 i = ivec2(floor(p));
  vec2 f = fract(p);
  f = f * f * (3.0 - 2.0 * f);
  return mix(mix(hash(i), hash(i + ivec2(1, 0)), f.x), mix(hash(i + ivec2(0, 1)), hash(i + ivec2(1, 1)), f.x), f.y);
}
void main() {
  vec3 d = normalize(vDir);
  float h = max(d.y, 0.0);
  vec3 col = mix(uHorizon, vec3(0.30, 0.55, 0.86), smoothstep(0.0, 0.45, h));
  col = mix(col, vec3(0.10, 0.27, 0.62), smoothstep(0.4, 1.0, h));
  // High thin cloud, flattened toward the horizon and faded out there.
  vec2 q = d.xz / (h + 0.18) * vec2(1.1, 2.0) + uTime * 0.004;
  float c = vnoise(q) * 0.55 + vnoise(q * 2.3 + 7.0) * 0.3 + vnoise(q * 5.1) * 0.15;
  col = mix(col, vec3(1.0), smoothstep(0.52, 0.85, c) * smoothstep(0.06, 0.3, h) * 0.65);
  float s = max(dot(d, uSun), 0.0);
  col += vec3(1.0, 0.86, 0.6) * (pow(s, 900.0) * 3.0 + pow(s, 12.0) * 0.12);
  gl_FragColor = vec4(col, 1.0);
  #include <tonemapping_fragment>
  #include <colorspace_fragment>
}`;

function makeSky() {
  const mat = new THREE.ShaderMaterial({
    uniforms: {
      uTime: { value: 0 },
      uHorizon: { value: HORIZON },
      uSun: { value: new THREE.Vector3(30, 60, 20).normalize() }, // the sun's offset in main.js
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

const C = Object.fromEntries(
  Object.entries({
    grass: '#b7a672', grassDark: '#a3945f', sage: '#8b9066', forest: '#66734f',
    rock: '#8d847e', rockDark: '#736b69', red: '#a9694c', snow: '#f4f7fb', snowShade: '#dde7f2',
  }).map(([k, v]) => [k, new THREE.Color(v)]),
);

// One colour per facet, from where it is and how steep it is (`up` = the y of
// its normal: below 0.68 is steeper than 47 degrees).
function facetColor(out, x, y, z, up, id) {
  const n = noise2(x / 18, z / 18, 31);
  const speck = hash2(id, 7, 32);
  if (y < 0.05) {
    out.lerpColors(C.grass, C.grassDark, n);
    if (noise2(x / 13, z / 13, 33) > 0.74) out.lerp(C.snow, 0.8); // first snow, in patches
  } else if (onSkiRun(x, z)) {
    out.lerpColors(C.snow, C.snowShade, speck * 0.4);
  } else if (y > 58 + 22 * n) {
    out.lerpColors(C.snow, C.snowShade, speck);
  } else if (up < 0.68) {
    out.lerpColors(y < 30 && n > 0.5 ? C.red : C.rock, C.rockDark, speck * 0.6);
  } else {
    out.lerpColors(C.sage, C.forest, Math.min(1, y / 22));
    if (noise2(x / 15, z / 15, 34) > 0.78 - y / 160) out.lerp(C.snow, 0.75);
  }
  out.multiplyScalar(0.95 + 0.1 * speck);
}

// The floor is seen from eye height, so its facets are split in four: finer
// ground and snow patches. Colour only; it stays flat, and so does the collider.
function splitFloor({ positions, indices }) {
  const pos = Array.from(positions);
  const idx = [];
  const mid = (a, b) => {
    for (let k = 0; k < 3; k++) pos.push((pos[a * 3 + k] + pos[b * 3 + k]) / 2);
    return pos.length / 3 - 1;
  };
  const split = (a, b, c, depth) => {
    if (depth === 0) return idx.push(a, b, c);
    const [ab, bc, ca] = [mid(a, b), mid(b, c), mid(c, a)];
    for (const t of [[a, ab, ca], [ab, b, bc], [ca, bc, c], [ab, bc, ca]]) split(...t, depth - 1);
  };
  for (let i = 0; i < indices.length; i += 3) {
    const t = [indices[i], indices[i + 1], indices[i + 2]];
    split(...t, t.every((v) => positions[v * 3 + 1] === 0) ? 1 : 0);
  }
  return { positions: pos, indices: idx };
}

function makeTerrain(grid) {
  const { positions: src, indices } = splitFloor(grid);
  const pos = new Float32Array(indices.length * 3);
  const col = new Float32Array(indices.length * 3);
  const v = [new THREE.Vector3(), new THREE.Vector3(), new THREE.Vector3()];
  const e1 = new THREE.Vector3();
  const e2 = new THREE.Vector3();
  const color = new THREE.Color();
  for (let i = 0; i < indices.length; i += 3) {
    v.forEach((p, k) => p.fromArray(src, indices[i + k] * 3));
    const [a, b, c] = v;
    const up = e1.subVectors(b, a).cross(e2.subVectors(c, a)).normalize().y;
    facetColor(color, (a.x + b.x + c.x) / 3, (a.y + b.y + c.y) / 3, (a.z + b.z + c.z) / 3, up, i);
    v.forEach((p, k) => {
      p.toArray(pos, (i + k) * 3);
      color.toArray(col, (i + k) * 3);
    });
  }
  const g = new THREE.BufferGeometry();
  g.setAttribute('position', new THREE.BufferAttribute(pos, 3));
  g.setAttribute('color', new THREE.BufferAttribute(col, 3));
  g.computeVertexNormals(); // unshared vertices: one normal per facet
  const mesh = new THREE.Mesh(g, new THREE.MeshStandardMaterial({ vertexColors: true, roughness: 0.95, metalness: 0 }));
  mesh.receiveShadow = true;
  mesh.name = 'ground';
  return mesh;
}

// A 1 m tall pine: trunk plus three six-sided skirts, frosted toward the top.
function pineGeometry() {
  const pos = [];
  const col = [];
  const put = (p, c) => {
    pos.push(...p);
    col.push(c.r, c.g, c.b);
  };
  const ring = (sides, r0, y0, r1, y1, c0, c1) => {
    const at = (k, r, y) => [Math.sin((k / sides) * 2 * Math.PI) * r, y, Math.cos((k / sides) * 2 * Math.PI) * r];
    for (let i = 0; i < sides; i++) {
      put(at(i, r0, y0), c0);
      put(at(i + 1, r0, y0), c0);
      put(at(i + 1, r1, y1), c1);
      if (r1 > 0) {
        put(at(i, r0, y0), c0);
        put(at(i + 1, r1, y1), c1);
        put(at(i, r1, y1), c1);
      }
    }
  };
  const bark = new THREE.Color('#5b4636');
  const green = new THREE.Color('#2f5a41');
  const frost = new THREE.Color('#dfeaf0');
  ring(4, 0.03, 0, 0.03, 0.22, bark, bark);
  ring(6, 0.22, 0.17, 0, 0.6, green, green);
  ring(6, 0.17, 0.42, 0, 0.82, green, green.clone().lerp(frost, 0.5));
  ring(6, 0.115, 0.66, 0, 1, green.clone().lerp(frost, 0.25), frost);
  const g = new THREE.BufferGeometry();
  g.setAttribute('position', new THREE.Float32BufferAttribute(pos, 3));
  g.setAttribute('color', new THREE.Float32BufferAttribute(col, 3));
  g.computeVertexNormals();
  return g;
}

function makeForest(count) {
  const trees = valleyTrees(count);
  const mat = new THREE.MeshStandardMaterial({ vertexColors: true, roughness: 0.9, metalness: 0, side: THREE.DoubleSide });
  const mesh = new THREE.InstancedMesh(pineGeometry(), mat, trees.length);
  const o = new THREE.Object3D();
  const shade = new THREE.Color();
  trees.forEach((t, i) => {
    o.position.set(t.x, t.y, t.z);
    o.rotation.set(0, t.r, 0);
    o.scale.setScalar(t.s);
    o.updateMatrix();
    mesh.setMatrixAt(i, o.matrix);
    mesh.setColorAt(i, shade.setScalar(0.8 + 0.4 * t.c));
  });
  mesh.name = 'forest';
  return mesh;
}

// -> { group, grid (terrain.js valleyGrid, for the collider), update(t, camera) }
export function createValley({ touchDevice }) {
  const grid = valleyGrid();
  const sky = makeSky();
  const group = new THREE.Group();
  group.name = 'mountain_valley';
  group.add(sky, makeTerrain(grid), makeForest(touchDevice ? 600 : 1100));
  return {
    group,
    grid,
    update(t, camera) {
      sky.material.uniforms.uTime.value = t;
      sky.position.copy(camera.position);
    },
  };
}
