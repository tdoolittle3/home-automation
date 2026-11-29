// World client — docs/world.md.
//
// three.js renders, Rapier simulates. The world document comes from the
// server (/api/world) and is turned into meshes + rigid bodies by the same
// spec.js resolver the server validates with. A Server-Sent Events stream
// (/api/events) says when it changed; the client then rebuilds every asset
// in place while the player keeps walking.

import * as THREE from 'three';
import RAPIER from '@dimforge/rapier3d-compat';
import { resolveWorld } from './spec.js';
import { createControls } from './controls.js';

const STEP = 1 / 60;
const WALK_SPEED = 4.5;
const SPRINT_SPEED = 8;
const FLY_SPEED = 9;
const JUMP_SPEED = 5.5;
const GRAVITY = -9.81;
const EYE = 1.6; // camera height above feet
const CAPSULE = { half: 0.55, radius: 0.35 }; // total height 1.8 m
const KILL_Y = -40;

const $ = (id) => document.getElementById(id);
const deg = (d) => (d * Math.PI) / 180;

await RAPIER.init();
$('start-loading').hidden = true;

// ---- renderer / scene -----------------------------------------------------

const canvas = $('view');
const renderer = new THREE.WebGLRenderer({ canvas, antialias: true });
const touchDevice = matchMedia('(pointer: coarse)').matches;
renderer.setPixelRatio(Math.min(devicePixelRatio, touchDevice ? 1.5 : 2));
renderer.shadowMap.enabled = true;
renderer.shadowMap.type = THREE.PCFShadowMap;

const scene = new THREE.Scene();
const SKY = new THREE.Color('#8ec5e8');
scene.background = SKY;
scene.fog = new THREE.Fog(SKY, 60, 180);

const camera = new THREE.PerspectiveCamera(75, 1, 0.05, 400);
camera.rotation.order = 'YXZ';

scene.add(new THREE.HemisphereLight('#dff1ff', '#55703a', 1.1));
const sun = new THREE.DirectionalLight('#fff4e0', 2.0);
sun.castShadow = true;
sun.shadow.mapSize.set(touchDevice ? 1024 : 2048, touchDevice ? 1024 : 2048);
Object.assign(sun.shadow.camera, { left: -40, right: 40, top: 40, bottom: -40, near: 1, far: 150 });
sun.shadow.bias = -0.0005;
scene.add(sun, sun.target);

// Low-poly ground: a coarse grid with a little height noise for the faceted
// look. Visual only — physics uses a flat slab, and the noise is kept small
// (±4 cm) so feet don't visibly float or sink.
{
  const g = new THREE.PlaneGeometry(400, 400, 80, 80);
  g.rotateX(-Math.PI / 2);
  const pos = g.attributes.position;
  for (let i = 0; i < pos.count; i++) {
    const x = pos.getX(i);
    const z = pos.getZ(i);
    pos.setY(i, (Math.sin(x * 1.7 + z * 0.9) + Math.cos(z * 1.3 - x * 0.6)) * 0.02);
  }
  g.computeVertexNormals();
  const ground = new THREE.Mesh(
    g,
    new THREE.MeshStandardMaterial({ color: '#6aa84f', flatShading: true, roughness: 1 }),
  );
  ground.receiveShadow = true;
  scene.add(ground);
}

function resize() {
  const w = window.innerWidth;
  const h = window.innerHeight;
  renderer.setSize(w, h, false);
  camera.aspect = w / h;
  camera.updateProjectionMatrix();
}
window.addEventListener('resize', resize);
resize();

// ---- physics --------------------------------------------------------------

const world = new RAPIER.World({ x: 0, y: GRAVITY, z: 0 });
world.timestep = STEP;
world.createCollider(RAPIER.ColliderDesc.cuboid(200, 0.5, 200).setTranslation(0, -0.5, 0).setFriction(0.8));

// Player: kinematic capsule driven by Rapier's character controller, which
// handles sliding along walls, steps, slopes and pushing dynamic bodies.
const playerBody = world.createRigidBody(RAPIER.RigidBodyDesc.kinematicPositionBased().setTranslation(0, 2, 10));
const playerCollider = world.createCollider(RAPIER.ColliderDesc.capsule(CAPSULE.half, CAPSULE.radius), playerBody);
const controller = world.createCharacterController(0.02);
controller.setUp({ x: 0, y: 1, z: 0 });
controller.setMaxSlopeClimbAngle(deg(50));
controller.setMinSlopeSlideAngle(deg(35));
controller.enableAutostep(0.45, 0.2, false);
controller.enableSnapToGround(0.3);
controller.setApplyImpulsesToDynamicBodies(true);
controller.setCharacterMass(70);

const player = { yaw: 0, pitch: 0, vy: 0, fly: false, grounded: false, spawn: { x: 0, y: 2, z: 10, yaw: 0 } };

function respawn() {
  const s = player.spawn;
  playerBody.setTranslation({ x: s.x, y: s.y, z: s.z }, true);
  playerBody.setNextKinematicTranslation({ x: s.x, y: s.y, z: s.z });
  player.yaw = s.yaw;
  player.pitch = 0;
  player.vy = 0;
}

// ---- world building -------------------------------------------------------

const materials = new Map();
function material(color) {
  if (!materials.has(color)) {
    materials.set(color, new THREE.MeshStandardMaterial({ color, flatShading: true, roughness: 0.85, metalness: 0 }));
  }
  return materials.get(color);
}

// Few segments on purpose: this is the low-poly look, and it keeps hulls cheap.
function geometryFor(part) {
  switch (part.shape) {
    case 'box':
      return new THREE.BoxGeometry(...part.size);
    case 'sphere':
      return new THREE.SphereGeometry(part.radius, 10, 7);
    case 'cylinder':
      return new THREE.CylinderGeometry(part.radius, part.radius, part.height, 10);
    case 'cone':
      return new THREE.ConeGeometry(part.radius, part.height, 10);
  }
}

const near = (a, b) => Math.abs(a - b) < 1e-6;

// Collider = the part's own primitive whenever Rapier has one; a convex hull
// of the rendered vertices when non-uniform scale makes it an ellipsoid or an
// oval cylinder.
function colliderFor(part, geometry) {
  const s = part.scale || [1, 1, 1];
  const [hx, hy, hz] = part.half;
  switch (part.shape) {
    case 'box':
      return RAPIER.ColliderDesc.cuboid(hx, hy, hz);
    case 'sphere':
      if (near(s[0], s[1]) && near(s[1], s[2])) return RAPIER.ColliderDesc.ball(hx);
      break;
    case 'cylinder':
      if (near(s[0], s[2])) return RAPIER.ColliderDesc.cylinder(hy, hx);
      break;
    case 'cone':
      if (near(s[0], s[2])) return RAPIER.ColliderDesc.cone(hy, hx);
      break;
  }
  const src = geometry.attributes.position.array;
  const pts = new Float32Array(src.length);
  for (let i = 0; i < src.length; i += 3) {
    pts[i] = src[i] * s[0];
    pts[i + 1] = src[i + 1] * s[1];
    pts[i + 2] = src[i + 2] * s[2];
  }
  return RAPIER.ColliderDesc.convexHull(pts) || RAPIER.ColliderDesc.cuboid(hx, hy, hz);
}

const live = { assets: [], landmarks: [] }; // what's currently in the scene
const tmpQ = new THREE.Quaternion();
const tmpE = new THREE.Euler();

function buildAsset(a) {
  const group = new THREE.Group();
  group.name = a.name;
  group.position.set(...a.origin);
  group.rotation.y = a.rotateY;

  const desc = a.physics.body === 'dynamic' ? RAPIER.RigidBodyDesc.dynamic().setCcdEnabled(true) : RAPIER.RigidBodyDesc.fixed();
  tmpQ.setFromEuler(tmpE.set(0, a.rotateY, 0));
  desc.setTranslation(...a.origin).setRotation({ x: tmpQ.x, y: tmpQ.y, z: tmpQ.z, w: tmpQ.w });
  const body = world.createRigidBody(desc);

  for (const part of a.parts) {
    const geometry = geometryFor(part);
    const mesh = new THREE.Mesh(geometry, material(part.color || '#cccccc'));
    mesh.position.set(...part.position);
    if (part.scale) mesh.scale.set(...part.scale);
    if (part.rotation) mesh.rotation.set(deg(part.rotation[0]), deg(part.rotation[1]), deg(part.rotation[2]));
    mesh.castShadow = true;
    mesh.receiveShadow = true;
    group.add(mesh);

    const cd = colliderFor(part, geometry)
      .setTranslation(...part.position)
      .setDensity(a.physics.density)
      .setFriction(a.physics.friction)
      .setRestitution(a.physics.restitution);
    if (part.rotation) {
      tmpQ.setFromEuler(mesh.rotation);
      cd.setRotation({ x: tmpQ.x, y: tmpQ.y, z: tmpQ.z, w: tmpQ.w });
    }
    world.createCollider(cd, body);
  }
  scene.add(group);
  return { name: a.name, group, body, dynamic: a.physics.body === 'dynamic' };
}

const LANDMARK_STYLE = {
  pond: { color: '#3d85c6', y: 0.03 },
  plaza: { color: '#b7b7b7', y: 0.02 },
  path: { color: '#c9a66b', y: 0.015 },
};

function buildLandmark(name, lm) {
  const style = LANDMARK_STYLE[lm.kind];
  if (!style || !lm.radius) return null; // "marker" and friends: named point only
  const mesh = new THREE.Mesh(new THREE.CylinderGeometry(lm.radius, lm.radius, 0.04, 20), material(style.color));
  mesh.position.set(lm.at[0], style.y, lm.at[1]);
  mesh.receiveShadow = true;
  mesh.name = `landmark:${name}`;
  scene.add(mesh);
  return mesh;
}

function clearWorld() {
  for (const a of live.assets) {
    world.removeRigidBody(a.body);
    a.group.traverse((o) => o.geometry?.dispose());
    scene.remove(a.group);
  }
  for (const m of live.landmarks) {
    m.geometry.dispose();
    scene.remove(m);
  }
  live.assets = [];
  live.landmarks = [];
}

let worldVersion = -1;
let firstLoad = true;

async function loadWorld() {
  const res = await fetch('/api/world', { cache: 'no-store' });
  const doc = await res.json();
  if (!doc.world) throw new Error(doc.loadError || 'no world');
  const { assets, errors } = resolveWorld(doc.world);

  clearWorld();
  for (const [name, lm] of Object.entries(doc.world.landmarks || {})) {
    const m = buildLandmark(name, lm);
    if (m) live.landmarks.push(m);
  }
  for (const a of assets) live.assets.push(buildAsset(a));
  worldVersion = doc.version;

  const sp = doc.world.spawn;
  if (sp && Array.isArray(sp.at)) player.spawn = { x: sp.at[0], y: sp.at[1] ?? 2, z: sp.at[2], yaw: deg(sp.yaw || 0) };
  if (firstLoad) {
    respawn();
    firstLoad = false;
  }

  const problems = [...(doc.loadError ? [doc.loadError] : []), ...errors];
  const el = $('errors');
  el.hidden = problems.length === 0;
  el.textContent = problems.length
    ? `${problems.length} problem(s) — skipped:\n` + problems.slice(0, 6).join('\n') + (problems.length > 6 ? '\n…' : '')
    : '';
  setStatus();
}

// ---- live updates ---------------------------------------------------------

let connected = false;
function setStatus() {
  $('status').textContent = `${connected ? 'live' : 'offline'} · v${worldVersion} · ${live.assets.length} assets`;
}

function connectEvents() {
  const es = new EventSource('/api/events');
  es.addEventListener('open', () => {
    connected = true;
    setStatus();
  });
  es.addEventListener('error', () => {
    connected = false; // EventSource reconnects on its own
    setStatus();
  });
  es.addEventListener('world', (e) => {
    const { version } = JSON.parse(e.data);
    if (version !== worldVersion) loadWorld().catch((err) => console.error(err));
  });
}

// ---- controls -------------------------------------------------------------

function setFly(fly) {
  player.fly = fly;
  player.vy = 0;
  controls.consumeJump();
  $('mode').textContent = fly ? 'FLY' : 'WALK';
  controls.setFlyUI(fly);
}
const controls = createControls({ canvas, onToggleFly: () => setFly(!player.fly) });
controls.setFlyUI(false);

// ---- loop -----------------------------------------------------------------

const desired = new THREE.Vector3();

function stepPlayer(input) {
  const forward = new THREE.Vector3(-Math.sin(player.yaw), 0, -Math.cos(player.yaw));
  const right = new THREE.Vector3(Math.cos(player.yaw), 0, -Math.sin(player.yaw));

  let speed;
  if (player.fly) {
    speed = FLY_SPEED;
    player.vy = (input.up ? 1 : 0) * FLY_SPEED - (input.down ? 1 : 0) * FLY_SPEED;
  } else {
    speed = input.sprint ? SPRINT_SPEED : WALK_SPEED;
    if (player.grounded) {
      // jump is edge-triggered (a quick tap between two frames still counts)
      player.vy = controls.consumeJump() ? JUMP_SPEED : -0.5; // -0.5 keeps snap-to-ground engaged
    } else {
      controls.consumeJump(); // no air jumps, and no surprise hop on landing
      player.vy += GRAVITY * STEP;
    }
  }

  desired
    .set(0, 0, 0)
    .addScaledVector(forward, input.move.z * speed * STEP)
    .addScaledVector(right, input.move.x * speed * STEP);
  desired.y = player.vy * STEP;

  controller.computeColliderMovement(playerCollider, desired);
  const m = controller.computedMovement();
  const p = playerBody.translation();
  const next = { x: p.x + m.x, y: p.y + m.y, z: p.z + m.z };
  playerBody.setNextKinematicTranslation(next);
  player.grounded = !player.fly && controller.computedGrounded();
  // Hit a ceiling while jumping: stop rising instead of sticking to it.
  if (!player.fly && player.vy > 0 && m.y < desired.y * 0.5) player.vy = 0;

  if (next.y < KILL_Y) respawn();
}

let acc = 0;
let last = performance.now();

function frame(now) {
  const dt = Math.min((now - last) / 1000, 0.1); // clamp after tab-away
  last = now;

  const look = controls.consumeLook();
  player.yaw -= look.dx;
  player.pitch = THREE.MathUtils.clamp(player.pitch - look.dy, -1.5, 1.5);

  const input = controls.read();
  acc += dt;
  while (acc >= STEP) {
    if (controls.state.active) stepPlayer(input);
    world.step();
    acc -= STEP;
  }

  for (const a of live.assets) {
    if (!a.dynamic) continue;
    const t = a.body.translation();
    const r = a.body.rotation();
    a.group.position.set(t.x, t.y, t.z);
    a.group.quaternion.set(r.x, r.y, r.z, r.w);
  }

  const p = playerBody.translation();
  camera.position.set(p.x, p.y - (CAPSULE.half + CAPSULE.radius) + EYE, p.z);
  camera.rotation.set(player.pitch, player.yaw, 0);

  // Shadow frustum follows the player so shadows work anywhere in the world.
  sun.position.set(p.x + 30, 60, p.z + 20);
  sun.target.position.set(p.x, 0, p.z);

  renderer.render(scene, camera);
  requestAnimationFrame(frame);
}

// Exposed for smoke tests and console poking; not an API.
window.__world = { scene, world, live, player, controls, setFly, respawn, get version() { return worldVersion; } };

try {
  await loadWorld();
} catch (e) {
  $('status').textContent = `failed to load world: ${e.message}`;
}
connectEvents();
requestAnimationFrame(frame);
