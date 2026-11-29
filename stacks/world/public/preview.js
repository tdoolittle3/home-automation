// Preview renderer page — docs/world.md "Preview thumbnails".
//
// Renders ONE asset spec at the origin on a neutral backdrop and hands back
// a PNG. The headless renderer (preview/render.mjs) calls
// window.renderPreview(spec, {size}); a person can open preview.html?name=x.
//
// Meshes come from build.js, the same code the world client uses, so the
// thumbnail is what the asset will look like in the world, minus placement:
// rotate_y and position are ignored, every asset faces the same way. The
// camera always looks from the front-right (+Z is "front") and a bit above,
// and a ground grid gives scale (cell size is reported in the result).

import * as THREE from 'three';
import { validateSpec, resolveSpec, assetBounds } from './spec.js';
import { buildMeshes } from './build.js';

const canvas = document.getElementById('view');
const msg = document.getElementById('msg');

let renderer = null;
let rendererError = null;
try {
  // preserveDrawingBuffer: a person looking at the page keeps seeing the
  // frame; toDataURL works either way because it runs right after render().
  renderer = new THREE.WebGLRenderer({ canvas, antialias: true, preserveDrawingBuffer: true });
  renderer.setPixelRatio(1);
  renderer.shadowMap.enabled = true;
  renderer.shadowMap.type = THREE.PCFShadowMap;
} catch (e) {
  rendererError = `no WebGL in this browser: ${e.message}`;
}

function glName() {
  if (!renderer) return null;
  const gl = renderer.getContext();
  const ext = gl.getExtension('WEBGL_debug_renderer_info');
  return gl.getParameter(ext ? ext.UNMASKED_RENDERER_WEBGL : gl.RENDERER);
}

const AZIMUTH = (35 * Math.PI) / 180; // from +Z (front) toward +X (right)
const ELEVATION = (24 * Math.PI) / 180;
const FOV = 30;

function gridStep(span) {
  if (span <= 3) return 0.5;
  if (span <= 12) return 1;
  if (span <= 40) return 5;
  return 10;
}

let scene = null;

function disposeScene() {
  if (!scene) return;
  scene.traverse((o) => {
    o.geometry?.dispose();
    // Part materials are build.js's shared per-colour cache; only the
    // backdrop's own materials are freed. The renderer page lives for many
    // renders, so this matters.
    if (o.userData.ownMaterial) o.material.dispose();
  });
  scene = null;
}

// Throws an Error whose message is the spec's validation errors (one per
// line) when it isn't valid; the server validates first, so in practice this
// only fires for hand-driven use.
function renderPreview(spec, opts = {}) {
  if (!renderer) throw new Error(rendererError);
  const size = Math.max(64, Math.min(2048, Math.round(opts.size || 512)));

  // Placement is irrelevant for a thumbnail (and `near` would need the
  // world's landmarks), so it is replaced before validating.
  const local = { ...spec, placement: { at: [0, 0] } };
  const errs = validateSpec(local);
  if (errs.length) throw new Error(errs.join('\n'));
  const resolved = resolveSpec(local);
  const b = assetBounds(resolved);

  disposeScene();
  scene = new THREE.Scene();
  scene.background = new THREE.Color('#e9edf1');

  const group = buildMeshes(resolved);
  group.position.set(0, 0, 0);
  group.rotation.set(0, 0, 0);
  scene.add(group);

  const lo = b.local.min;
  const hi = b.local.max;
  const center = new THREE.Vector3((lo[0] + hi[0]) / 2, (lo[1] + hi[1]) / 2, (lo[2] + hi[2]) / 2);
  const radius = Math.max(0.25, Math.hypot(b.size[0], b.size[1], b.size[2]) / 2);
  const span = Math.max(b.size[0], b.size[2]);

  // Neutral ground with a scale grid; fog in the backdrop colour fades its
  // far edge into a soft horizon instead of a hard line.
  const groundSize = radius * 60;
  const ground = new THREE.Mesh(
    new THREE.PlaneGeometry(groundSize, groundSize),
    new THREE.MeshStandardMaterial({ color: '#d3d9df', roughness: 1 }),
  );
  ground.rotation.x = -Math.PI / 2;
  ground.receiveShadow = true;
  ground.userData.ownMaterial = true;
  scene.add(ground);
  const step = gridStep(span);
  const divisions = Math.max(2, Math.round((radius * 6) / step));
  const grid = new THREE.GridHelper(divisions * step, divisions, '#9aa4ae', '#b9c1c9');
  grid.position.y = 0.002;
  grid.userData.ownMaterial = true;
  scene.add(grid);

  scene.add(new THREE.HemisphereLight('#ffffff', '#8a8f94', 1.3));
  const sun = new THREE.DirectionalLight('#fff6e8', 2.0);
  sun.position.set(center.x + radius * 2, center.y + radius * 4, center.z + radius * 3);
  sun.target.position.copy(center);
  sun.castShadow = true;
  sun.shadow.mapSize.set(1024, 1024);
  const sc = radius * 2.5;
  Object.assign(sun.shadow.camera, { left: -sc, right: sc, top: sc, bottom: -sc, near: 0.1, far: radius * 12 });
  sun.shadow.bias = -0.0005;
  scene.add(sun, sun.target);

  const camera = new THREE.PerspectiveCamera(FOV, 1, radius / 50, radius * 50);
  // Bounding sphere fits the frame; it is conservative for most shapes, so
  // no extra margin.
  const dist = radius / Math.sin(((FOV / 2) * Math.PI) / 180);
  scene.fog = new THREE.Fog('#e9edf1', dist * 1.6, dist * 4);
  const dir = new THREE.Vector3(
    Math.sin(AZIMUTH) * Math.cos(ELEVATION),
    Math.sin(ELEVATION),
    Math.cos(AZIMUTH) * Math.cos(ELEVATION),
  );
  camera.position.copy(center).addScaledVector(dir, dist);
  camera.lookAt(center);

  renderer.setSize(size, size, false);
  canvas.style.width = `${size}px`;
  canvas.style.height = `${size}px`;
  renderer.render(scene, camera);

  const round = (v) => Math.round(v * 100) / 100;
  return {
    png: canvas.toDataURL('image/png'),
    info: {
      name: spec.name,
      parts: resolved.parts.length,
      size: b.size.map(round), // [w, h, d] metres
      grid: step, // metres per grid cell
      gl: glName(),
    },
  };
}

window.renderPreview = renderPreview;
window.previewReady = true;

// Hand-driven: preview.html?name=<asset>[&size=640]
const q = new URLSearchParams(location.search);
if (q.get('name')) {
  fetch(`/api/assets/${encodeURIComponent(q.get('name'))}?inline=1`) // blob data inline: this page has no blob store
    .then((r) => r.json())
    .then((j) => {
      if (!j.ok) throw new Error(j.error || 'not found');
      const r = renderPreview(j.spec, { size: Number(q.get('size')) || Math.min(innerWidth, innerHeight) });
      msg.textContent = `${r.info.name}: ${r.info.parts} parts, ${r.info.size.join(' × ')} m, grid ${r.info.grid} m`;
    })
    .catch((e) => (msg.textContent = e.message));
} else if (rendererError) {
  msg.textContent = rendererError;
}
