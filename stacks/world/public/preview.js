// Preview renderer page — docs/world.md "Preview thumbnails".
//
// Renders ONE asset spec at the origin on a neutral backdrop and hands back
// a PNG. The headless renderer (preview/render.mjs) calls
// window.renderPreview(spec, {size, view}) for one view, or
// window.renderSheet(spec, {size, views}) for a labelled contact sheet of
// several; a person can open preview.html?name=x[&view=top | &views=front,top].
//
// Meshes come from build.js, the same code the world client uses, so the
// thumbnail is what the asset will look like in the world, minus placement:
// rotate_y and position are ignored, every asset faces the same way (+Z is
// "front"). The camera presets below frame the asset's bounding sphere, and a
// ground grid gives scale (cell size is reported in the result). Nothing here
// knows about part types -- it renders whatever build.js builds.

import * as THREE from 'three';
import { validateSpec, resolveSpec, assetBounds } from './spec.js';
import { buildMeshes, setSdfClock } from './build.js';

setSdfClock(() => 0); // previews show an animated sdf at t = 0, every time

const canvas = document.getElementById('view');
const msg = document.getElementById('msg');

let renderer = null;
let rendererError = null;
try {
  // preserveDrawingBuffer: a person looking at the page keeps seeing the
  // frame, and the contact sheet copies each view off this canvas with
  // drawImage after the next view's setSize.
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

// Camera presets. azimuth: degrees from +Z (front) toward +X (right);
// elevation: degrees above the horizon. `label` is printed on the contact
// sheet tile and is read by people AND by the vision model, so it says which
// way is front where that isn't obvious (top).
const VIEWS = {
  three_quarter: { azimuth: 35, elevation: 24, label: '3/4 front-right' },
  front: { azimuth: 0, elevation: 8, label: 'front' },
  side: { azimuth: 90, elevation: 8, label: 'right side' },
  back: { azimuth: 180, elevation: 16, label: 'back' },
  top: { azimuth: 0, elevation: 90, label: 'top (front at bottom)' },
};
const VIEW_ALIASES = { '3/4': 'three_quarter', '34': 'three_quarter', threequarter: 'three_quarter', right: 'side' };
const DEFAULT_SHEET = ['front', 'three_quarter', 'top'];
const MAX_VIEWS = 6;
const FOV = 30;

function viewName(v) {
  const k = String(v ?? '')
    .trim()
    .toLowerCase()
    .replace(/[\s-]+/g, '_');
  const name = VIEW_ALIASES[k] || k;
  if (!Object.hasOwn(VIEWS, name)) throw new Error(`unknown view "${v}" (known: ${Object.keys(VIEWS).join(', ')})`);
  return name;
}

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
    // InstancedMesh owns instance matrix / colour buffers on the GPU too;
    // without this every contact sheet of an instances part leaked them
    if (o.isInstancedMesh) o.dispose();
    // Part materials are build.js's shared per-colour cache; only the
    // backdrop's own materials are freed. The renderer page lives for many
    // renders, so this matters.
    if (o.userData.ownMaterial) o.material.dispose();
  });
  scene = null;
}

// Builds the scene for one spec (asset + ground + grid + lights) and returns
// what the cameras need. Throws an Error whose message is the spec's
// validation errors (one per line) when it isn't valid; callers validate
// first, so in practice that only fires for hand-driven use.
function stage(spec) {
  if (!renderer) throw new Error(rendererError);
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

  // Bounding sphere fits the frame; it is conservative for most shapes, so
  // no extra margin.
  const dist = radius / Math.sin(((FOV / 2) * Math.PI) / 180);
  scene.fog = new THREE.Fog('#e9edf1', dist * 1.6, dist * 4);

  const round = (v) => Math.round(v * 100) / 100;
  return {
    center,
    radius,
    dist,
    // Straight down, the bounding sphere would shrink a tall thin asset to a
    // dot: frame the footprint instead, from just above the asset's top.
    topDist: (hi[1] - center.y) + (Math.max(0.25, Math.hypot(b.size[0], b.size[2]) / 2) * 1.15) / Math.tan(((FOV / 2) * Math.PI) / 180),
    info: {
      name: spec.name,
      parts: resolved.parts.length,
      size: b.size.map(round), // [w, h, d] metres
      grid: step, // metres per grid cell
      gl: glName(),
    },
  };
}

// Draws the staged scene from one preset into the WebGL canvas.
function shoot(st, view, size) {
  const v = VIEWS[view];
  const az = (v.azimuth * Math.PI) / 180;
  const el = (v.elevation * Math.PI) / 180;
  const camera = new THREE.PerspectiveCamera(FOV, 1, st.radius / 50, st.radius * 50);
  const dir = new THREE.Vector3(Math.sin(az) * Math.cos(el), Math.sin(el), Math.cos(az) * Math.cos(el));
  // Straight down, the default "up" is parallel to the view direction and
  // lookAt is undefined; make -Z up on screen so the front (+Z) is at the
  // bottom, as the tile label says.
  const top = v.elevation >= 89;
  if (top) camera.up.set(0, 0, -1);
  camera.position.copy(st.center).addScaledVector(dir, top ? Math.min(st.dist, st.topDist) : st.dist);
  camera.lookAt(st.center);
  renderer.setSize(size, size, false);
  canvas.style.width = `${size}px`;
  canvas.style.height = `${size}px`;
  renderer.render(scene, camera);
}

// One view (default the 3/4 front-right one the world's thumbnails use).
function renderPreview(spec, opts = {}) {
  const size = Math.max(64, Math.min(2048, Math.round(opts.size || 512)));
  const view = viewName(opts.view || 'three_quarter');
  const st = stage(spec);
  shoot(st, view, size);
  return { png: canvas.toDataURL('image/png'), info: { ...st.info, view } };
}

// A contact sheet: several views of the same asset, each a square tile of
// `size` px with its label, in ONE PNG. One image instead of several keeps a
// vision model's per-image token budget in check (docs/world.md "Hermes:
// worldsmith") and is one Telegram photo instead of an album. Composited on a
// 2D canvas here, so the renderer needs no image library.
function renderSheet(spec, opts = {}) {
  const size = Math.max(64, Math.min(1024, Math.round(opts.size || 384)));
  const asked = opts.views && opts.views.length ? opts.views : DEFAULT_SHEET;
  if (asked.length > MAX_VIEWS) throw new Error(`at most ${MAX_VIEWS} views per sheet`);
  const views = [...new Set(asked.map(viewName))];
  const st = stage(spec);
  // A row for up to 3 views (reads left to right), else a near-square grid.
  const cols = views.length <= 3 ? views.length : Math.ceil(Math.sqrt(views.length));
  const rows = Math.ceil(views.length / cols);
  const gap = 4;
  const sheet = document.createElement('canvas');
  sheet.width = cols * size + (cols - 1) * gap;
  sheet.height = rows * size + (rows - 1) * gap;
  const ctx = sheet.getContext('2d');
  ctx.fillStyle = '#5b6570'; // the gaps: a visible seam between tiles
  ctx.fillRect(0, 0, sheet.width, sheet.height);
  const font = Math.max(11, Math.round(size / 22));
  const pad = Math.round(font * 0.45);
  const tag = (text, x, y, fromBottom) => {
    ctx.font = `600 ${font}px system-ui, "Segoe UI", sans-serif`;
    const w = ctx.measureText(text).width + pad * 2;
    const h = font + pad * 2;
    const top = fromBottom ? y - h : y;
    ctx.fillStyle = 'rgba(255, 255, 255, 0.85)';
    ctx.fillRect(x, top, w, h);
    ctx.fillStyle = '#1d2329';
    ctx.textBaseline = 'middle';
    ctx.fillText(text, x + pad, top + h / 2 + 1);
  };
  views.forEach((view, i) => {
    shoot(st, view, size);
    const x = (i % cols) * (size + gap);
    const y = Math.floor(i / cols) * (size + gap);
    ctx.drawImage(canvas, 0, 0, size, size, x, y, size, size);
    tag(VIEWS[view].label.toUpperCase(), x + 6, y + 6, false);
  });
  // Scale on the first tile: overall size and what one grid cell is.
  const s = st.info.size;
  tag(`${s[0]} × ${s[1]} × ${s[2]} m · grid ${st.info.grid} m`, 6, size - 6, true);
  return {
    png: sheet.toDataURL('image/png'),
    info: { ...st.info, views, tile: size, sheet: [sheet.width, sheet.height] },
  };
}

window.renderPreview = renderPreview;
window.renderSheet = renderSheet;
window.previewViews = Object.keys(VIEWS);
window.previewReady = true;

// Hand-driven: preview.html?name=<asset>[&world=<id>][&size=640][&view=top | &views=front,top]
const q = new URLSearchParams(location.search);
if (q.get('name')) {
  const api = q.get('world') ? `/api/worlds/${encodeURIComponent(q.get('world'))}` : '/api';
  fetch(`${api}/assets/${encodeURIComponent(q.get('name'))}?inline=1`) // blob data inline: this page has no blob store
    .then((r) => r.json())
    .then((j) => {
      if (!j.ok) throw new Error(j.error || 'not found');
      const fit = Math.min(innerWidth, innerHeight);
      let r;
      if (q.get('views')) {
        const views = q.get('views').split(',');
        // tiles as big as fit in a row (up to 3 across) under the window height
        const tile = Math.floor(Math.min((innerWidth - 12) / Math.min(3, views.length), innerHeight - 40));
        r = renderSheet(j.spec, { size: Number(q.get('size')) || tile, views });
        // show the composited sheet in place of the live canvas
        const img = new Image();
        img.src = r.png;
        canvas.replaceWith(img);
      } else {
        r = renderPreview(j.spec, { size: Number(q.get('size')) || fit, view: q.get('view') || undefined });
      }
      msg.textContent = `${r.info.name}: ${r.info.parts} parts, ${r.info.size.join(' × ')} m, grid ${r.info.grid} m`;
    })
    .catch((e) => (msg.textContent = e.message));
} else if (rendererError) {
  msg.textContent = rendererError;
}
