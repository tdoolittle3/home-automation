// World client — docs/world.md.
//
// three.js renders, Rapier simulates. The world document comes from the
// server (/api/world) and is turned into meshes + rigid bodies by the same
// spec.js resolver the server validates with. A Server-Sent Events stream
// (/api/events) says when it changed; the client then diffs the new world
// against what it has built and only adds, removes or rebuilds the assets
// that changed, while the player keeps walking.
//
// Shooting (docs/world.md "Shooting"): projectiles are small Rapier bodies;
// hits on assets are batched to POST /api/assets/:name/hit. The server owns
// HP; its "hit" and "destroy" SSE events drive the flash and the explosion
// in every open client.

import * as THREE from 'three';
import RAPIER from '@dimforge/rapier3d-compat';
import { resolveWorld } from './spec.js';
import { buildMeshes, material } from './build.js';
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

// Projectiles: small and fast, CCD so they can't skip through a thin wall.
// Heavy for their size (density 20) so a hit visibly shoves a crate.
const SHOT = { speed: 45, radius: 0.07, density: 20, life: 2.5, afterHit: 0.3, max: 40, interval: 0.15 };
const DEBRIS = { life: 3.5, fade: 1.2, max: 256 };
const HIT_FLUSH_MS = 250; // batch hits: at most ~4 requests/s per asset

// Rapier collision groups: (membership << 16) | filter. Projectiles and
// debris don't collide with the player (no shooting yourself in the face,
// no tripping over rubble); debris doesn't collide with other debris, so an
// asset's overlapping parts don't fling each other apart on spawn.
const G = { player: 0x0002, shot: 0x0004, debris: 0x0008 };
const groups = (member, filter) => ((member << 16) | (filter & 0xffff)) >>> 0;
const PLAYER_GROUPS = groups(G.player, ~(G.shot | G.debris));
const SHOT_GROUPS = groups(G.shot, ~G.player);
const DEBRIS_GROUPS = groups(G.debris, ~(G.player | G.debris));

// Self-chosen short id: names who destroyed what, and keys the server's
// per-client rate limit. Not auth — see docs/world.md "threat model".
const CLIENT_ID = (() => {
  const make = () => Math.random().toString(36).slice(2, 8).padEnd(6, '0');
  try {
    let id = localStorage.getItem('world.client');
    if (!/^[a-z0-9]{1,12}$/.test(id || '')) localStorage.setItem('world.client', (id = make()));
    return id;
  } catch {
    return make();
  }
})();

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
const eventQueue = new RAPIER.EventQueue(true); // projectile contacts

// Player: kinematic capsule driven by Rapier's character controller, which
// handles sliding along walls, steps, slopes and pushing dynamic bodies.
const playerBody = world.createRigidBody(RAPIER.RigidBodyDesc.kinematicPositionBased().setTranslation(0, 2, 10));
const playerCollider = world.createCollider(
  RAPIER.ColliderDesc.capsule(CAPSULE.half, CAPSULE.radius).setCollisionGroups(PLAYER_GROUPS),
  playerBody,
);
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

// Meshes come from build.js (shared with the preview page); this file adds
// the physics on top.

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

const live = { assets: [], landmarks: [], landmarksKey: null }; // what's currently in the scene
const tmpQ = new THREE.Quaternion();
const tmpE = new THREE.Euler();
// collider handle -> { entry, mesh }: which asset (and part) a projectile hit.
const colliderOwner = new Map();

// The diff key of a resolved asset. resolveSpec builds its output in a fixed
// key order from the spec and the landmarks it references, so the same
// asset serializes to the same string: equal key = nothing to rebuild.
const keyOf = (a) => JSON.stringify(a);

function buildAsset(a) {
  const group = buildMeshes(a);

  const desc = a.physics.body === 'dynamic' ? RAPIER.RigidBodyDesc.dynamic().setCcdEnabled(true) : RAPIER.RigidBodyDesc.fixed();
  tmpQ.setFromEuler(tmpE.set(0, a.rotateY, 0));
  desc.setTranslation(...a.origin).setRotation({ x: tmpQ.x, y: tmpQ.y, z: tmpQ.z, w: tmpQ.w });
  const body = world.createRigidBody(desc);
  const entry = { name: a.name, a, key: keyOf(a), group, body, dynamic: a.physics.body === 'dynamic', colliders: [], fx: null };

  a.parts.forEach((part, i) => {
    const mesh = group.children[i]; // buildMeshes keeps parts order
    const cd = colliderFor(part, mesh.geometry)
      .setTranslation(...part.position)
      .setDensity(a.physics.density)
      .setFriction(a.physics.friction)
      .setRestitution(a.physics.restitution);
    if (part.rotation) {
      tmpQ.setFromEuler(mesh.rotation);
      cd.setRotation({ x: tmpQ.x, y: tmpQ.y, z: tmpQ.z, w: tmpQ.w });
    }
    const c = world.createCollider(cd, body);
    colliderOwner.set(c.handle, { entry, mesh });
    entry.colliders.push(c.handle);
  });
  scene.add(group);
  return entry;
}

function forgetColliders(entry) {
  for (const h of entry.colliders) colliderOwner.delete(h);
  entry.colliders = [];
}

function removeAsset(entry) {
  forgetColliders(entry);
  flashing.delete(entry);
  world.removeRigidBody(entry.body);
  entry.group.traverse((o) => o.geometry?.dispose());
  scene.remove(entry.group);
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

function setLandmarks(landmarks) {
  const key = JSON.stringify(landmarks);
  if (key === live.landmarksKey) return;
  for (const m of live.landmarks) {
    m.geometry.dispose();
    scene.remove(m);
  }
  live.landmarks = [];
  for (const [name, lm] of Object.entries(landmarks)) {
    const m = buildLandmark(name, lm);
    if (m) live.landmarks.push(m);
  }
  live.landmarksKey = key;
}

let worldVersion = -1;
let firstLoad = true;
// name -> world version of its destroy write. The "destroy" event arrives
// (and the asset explodes) before the reload; a fetch that was already in
// flight can still return the older world with the asset in it, and must
// not resurrect it. Once we've seen that version, the entry is dropped.
const exploded = new Map();

// Incremental: keep every built asset whose key is unchanged — a crate that
// was knocked over stays where it lies when someone else edits the world —
// rebuild the ones whose resolved spec changed, drop the ones that are gone.
async function loadWorld() {
  const res = await fetch('/api/world', { cache: 'no-store' });
  const doc = await res.json();
  if (!doc.world) throw new Error(doc.loadError || 'no world');
  const { assets, errors } = resolveWorld(doc.world);

  setLandmarks(doc.world.landmarks || {});
  const next = new Map(assets.map((a) => [a.name, a]));
  const kept = [];
  for (const e of live.assets) {
    const a = next.get(e.name);
    if (a && keyOf(a) === e.key) kept.push(e);
    else removeAsset(e);
  }
  const have = new Set(kept.map((e) => e.name));
  for (const a of assets) {
    if (have.has(a.name)) continue;
    if (exploded.has(a.name) && doc.version < exploded.get(a.name)) continue;
    kept.push(buildAsset(a));
  }
  for (const [name, v] of exploded) if (doc.version >= v) exploded.delete(name);
  live.assets = kept;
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

// One reload at a time: two quick SSE events must not run two diffs against
// the same live list (that would build an asset twice).
let loading = null;
let reloadAgain = false;
function requestReload() {
  if (loading) {
    reloadAgain = true;
    return loading;
  }
  loading = loadWorld()
    .catch((err) => console.error(err))
    .finally(() => {
      loading = null;
      if (reloadAgain) {
        reloadAgain = false;
        requestReload();
      }
    });
  return loading;
}

// ---- shooting -------------------------------------------------------------

const fxGeo = {
  shot: new THREE.SphereGeometry(SHOT.radius, 6, 4),
  puff: new THREE.IcosahedronGeometry(0.06, 0),
};
const shotMat = new THREE.MeshBasicMaterial({ color: '#ffe066' });
const flashMat = new THREE.MeshBasicMaterial({ color: '#ffffff' });
const puffMats = new Map();
const puffMat = (color) => {
  if (!puffMats.has(color)) puffMats.set(color, new THREE.MeshBasicMaterial({ color }));
  return puffMats.get(color);
};

const shots = []; // { body, mesh, handle, die, hit }
const shotByCollider = new Map();
const debris = []; // { body, mesh, born }
const puffs = []; // { mesh, vel, born, life }
const flashing = new Set(); // entries with fx = { until, shakeUntil }
const now = () => performance.now() / 1000;
const aimDir = new THREE.Vector3();

// Fire one projectile from the eye along the crosshair. Starts half a metre
// out so it never begins inside a wall you're touching.
let shotsFired = 0;
function shoot() {
  shotsFired++;
  camera.getWorldDirection(aimDir);
  const o = camera.position.clone().addScaledVector(aimDir, 0.5);
  const body = world.createRigidBody(
    RAPIER.RigidBodyDesc.dynamic()
      .setTranslation(o.x, o.y, o.z)
      .setLinvel(aimDir.x * SHOT.speed, aimDir.y * SHOT.speed, aimDir.z * SHOT.speed)
      .setCcdEnabled(true),
  );
  const collider = world.createCollider(
    RAPIER.ColliderDesc.ball(SHOT.radius)
      .setDensity(SHOT.density)
      .setRestitution(0.3)
      .setCollisionGroups(SHOT_GROUPS)
      .setActiveEvents(RAPIER.ActiveEvents.COLLISION_EVENTS),
    body,
  );
  const mesh = new THREE.Mesh(fxGeo.shot, shotMat);
  mesh.position.copy(o);
  scene.add(mesh);
  const shot = { body, mesh, handle: collider.handle, die: now() + SHOT.life, hit: false };
  shots.push(shot);
  shotByCollider.set(shot.handle, shot);
  if (shots.length > SHOT.max) removeShot(shots[0]);
}

function removeShot(s) {
  shotByCollider.delete(s.handle);
  world.removeRigidBody(s.body);
  scene.remove(s.mesh);
  shots.splice(shots.indexOf(s), 1);
}

function puff(at, color, n = 6, speed = 2.5, life = 0.45, size = 1) {
  for (let i = 0; i < n; i++) {
    if (puffs.length > 200) break;
    const mesh = new THREE.Mesh(fxGeo.puff, puffMat(color));
    mesh.position.set(at.x, at.y, at.z);
    mesh.scale.setScalar(size);
    const vel = new THREE.Vector3(Math.random() - 0.5, Math.random() * 0.8, Math.random() - 0.5).normalize().multiplyScalar(speed * (0.5 + Math.random()));
    scene.add(mesh);
    puffs.push({ mesh, vel, born: now(), life: life * (0.7 + Math.random() * 0.6), size });
  }
}

// Brief white flash + shake of a hit asset. Materials are shared between
// assets (build.js caches them by colour), so the flash swaps in a flash
// material per mesh rather than tinting the shared one.
function flash(entry) {
  const t = now();
  if (!entry.fx) {
    entry.fx = { until: 0, shakeUntil: 0 };
    entry.group.children.forEach((m) => (m.userData.mat = m.material));
  }
  entry.fx.until = t + 0.08;
  entry.fx.shakeUntil = t + 0.18;
  if (!entry.dynamic && !entry.fx.base) entry.fx.base = entry.group.position.clone();
  flashing.add(entry);
}

function updateFlashes(t) {
  for (const e of flashing) {
    const on = t < e.fx.until;
    e.group.children.forEach((m) => (m.material = on ? flashMat : m.userData.mat));
    const shaking = t < e.fx.shakeUntil;
    const amp = shaking ? 0.04 : 0;
    if (!e.dynamic) e.group.position.copy(e.fx.base);
    if (shaking) e.group.position.add(new THREE.Vector3((Math.random() - 0.5) * amp, (Math.random() - 0.5) * amp, (Math.random() - 0.5) * amp));
    if (!on && !shaking) flashing.delete(e);
  }
}

// HP bar under the crosshair for the asset you last hit; crosshair blink on
// your own hits.
let hpTarget = null;
let hpHideAt = 0;
function showHp(name, hp, max) {
  hpTarget = name;
  hpHideAt = now() + 2.5;
  $('hitbar').hidden = false;
  $('hitbar-name').textContent = `${name} ${hp <= 0 ? 'destroyed' : `${hp}/${max}`}`;
  $('hitbar-fill').style.width = `${Math.max(0, Math.min(1, hp / max)) * 100}%`;
}
let markerOff = 0;
function hitMarker() {
  $('crosshair').classList.add('hit');
  markerOff = now() + 0.12;
}

// Hits are counted per asset and sent in batches (HIT_FLUSH_MS). The server
// decides the damage, HP and destruction; we only report.
const pendingHits = new Map();
let hitsSent = 0;
function reportHit(name) {
  pendingHits.set(name, (pendingHits.get(name) || 0) + 1);
}
function flushHits() {
  for (const [name, hits] of pendingHits) {
    pendingHits.delete(name);
    // Gone locally (exploded / removed since the hit): nothing to report.
    if (!live.assets.some((e) => e.name === name)) continue;
    hitsSent += hits;
    fetch(`/api/assets/${encodeURIComponent(name)}/hit`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ hits, client: CLIENT_ID }),
    })
      .then((r) => (r.ok ? r.json() : null))
      .then((j) => j && showHp(name, j.hp, j.max))
      .catch(() => {});
  }
}
setInterval(flushHits, HIT_FLUSH_MS);

function handleCollisions() {
  eventQueue.drainCollisionEvents((h1, h2, started) => {
    if (!started) return;
    let shot = shotByCollider.get(h1);
    let other = h2;
    if (!shot) {
      shot = shotByCollider.get(h2);
      other = h1;
    }
    if (!shot || shot.hit) return;
    // One projectile = one hit, then it drops away and disappears.
    shot.hit = true;
    shot.die = Math.min(shot.die, now() + SHOT.afterHit);
    const p = shot.body.translation();
    const owner = colliderOwner.get(other);
    puff(p, owner ? (owner.mesh.userData.mat || owner.mesh.material).color.getStyle() : '#d8d0c0');
    if (owner) {
      reportHit(owner.entry.name);
      flash(owner.entry);
      hitMarker();
    }
  });
}

// Destroyed: every part becomes a short-lived dynamic body flung outward
// from the asset's centre, then fades and shrinks away. Debris collides with
// the world but not the player or other debris.
function explode(entry) {
  forgetColliders(entry);
  flashing.delete(entry);
  world.removeRigidBody(entry.body);
  entry.group.updateMatrixWorld(true);
  const box = new THREE.Box3().setFromObject(entry.group);
  const centre = box.getCenter(new THREE.Vector3());
  centre.y = Math.max(box.min.y, centre.y - (box.max.y - box.min.y) * 0.25); // blast from low down: parts go up and out
  const radius = Math.max(0.5, box.getSize(new THREE.Vector3()).length() / 2);
  const t = now();
  [...entry.group.children].forEach((mesh, i) => {
    const part = entry.a.parts[i];
    mesh.material = (mesh.userData.mat || mesh.material).clone();
    mesh.material.transparent = true;
    scene.attach(mesh); // keeps its world transform
    if (debris.length >= DEBRIS.max) {
      mesh.geometry.dispose();
      scene.remove(mesh);
      return;
    }
    const body = world.createRigidBody(
      RAPIER.RigidBodyDesc.dynamic()
        .setTranslation(mesh.position.x, mesh.position.y, mesh.position.z)
        .setRotation({ x: mesh.quaternion.x, y: mesh.quaternion.y, z: mesh.quaternion.z, w: mesh.quaternion.w })
        .setCcdEnabled(true),
    );
    // The body takes the mesh's world pose (part rotation included), so the
    // collider sits at the body origin unrotated.
    const cd = colliderFor(part, mesh.geometry)
      .setDensity(0.5)
      .setFriction(0.6)
      .setRestitution(0.25)
      .setCollisionGroups(DEBRIS_GROUPS);
    world.createCollider(cd, body);
    const dir = mesh.position.clone().sub(centre);
    if (dir.lengthSq() < 1e-4) dir.set(Math.random() - 0.5, 1, Math.random() - 0.5);
    dir.normalize();
    const m = body.mass();
    // Impulse = mass × velocity, so big and small parts fly alike: a few m/s
    // out (more for bigger assets) and a hop up.
    const speed = 3 + Math.random() * 3 + radius * 0.5;
    body.applyImpulse({ x: dir.x * speed * m, y: (Math.abs(dir.y) * speed * 0.5 + 2 + Math.random() * 3) * m, z: dir.z * speed * m }, true);
    body.setAngvel({ x: (Math.random() - 0.5) * 10, y: (Math.random() - 0.5) * 10, z: (Math.random() - 0.5) * 10 }, true);
    debris.push({ body, mesh, born: t });
  });
  scene.remove(entry.group);
  const colors = entry.a.parts.map((p) => p.color || '#cccccc');
  for (let k = 0; k < 4; k++) puff(centre, colors[k % colors.length], 8, 6 + radius, 0.8, 2.5);
  puff(centre, '#fff2b0', 10, 9 + radius, 0.5, 3);
}

function updateEffects(t, dt) {
  for (const s of [...shots]) {
    if (t >= s.die) {
      removeShot(s);
      continue;
    }
    const p = s.body.translation();
    if (p.y < KILL_Y) removeShot(s);
    else s.mesh.position.set(p.x, p.y, p.z);
  }
  for (let i = debris.length - 1; i >= 0; i--) {
    const d = debris[i];
    const age = t - d.born;
    if (age >= DEBRIS.life) {
      world.removeRigidBody(d.body);
      d.mesh.geometry.dispose();
      d.mesh.material.dispose();
      scene.remove(d.mesh);
      debris.splice(i, 1);
      continue;
    }
    const p = d.body.translation();
    const r = d.body.rotation();
    d.mesh.position.set(p.x, p.y, p.z);
    d.mesh.quaternion.set(r.x, r.y, r.z, r.w);
    const fade = Math.min(1, (DEBRIS.life - age) / DEBRIS.fade);
    d.mesh.material.opacity = fade;
    if (fade < 1) d.mesh.scale.multiplyScalar(0.985);
  }
  for (let i = puffs.length - 1; i >= 0; i--) {
    const q = puffs[i];
    const k = (t - q.born) / q.life;
    if (k >= 1) {
      scene.remove(q.mesh);
      puffs.splice(i, 1);
      continue;
    }
    q.vel.y += GRAVITY * 0.3 * dt;
    q.mesh.position.addScaledVector(q.vel, dt);
    q.mesh.scale.setScalar(q.size * (1 - k));
  }
  updateFlashes(t);
  if (hpTarget && t > hpHideAt) {
    hpTarget = null;
    $('hitbar').hidden = true;
  }
  if (markerOff && t > markerOff) {
    markerOff = 0;
    $('crosshair').classList.remove('hit');
  }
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
    if (version !== worldVersion) requestReload();
  });
  // Someone (maybe us) hit an asset: flash it here too, and keep the HP bar
  // current if it's the one we're shooting at. Our own hits already flashed
  // at the moment of impact.
  es.addEventListener('hit', (e) => {
    const { name, hp, max, by } = JSON.parse(e.data);
    const entry = live.assets.find((x) => x.name === name);
    if (entry && by !== CLIENT_ID) flash(entry);
    if (name === hpTarget || by === CLIENT_ID) showHp(name, hp, max);
  });
  // Arrives just before the "world" event of the destroy write: blow it up
  // now, and let the reload find it already gone.
  es.addEventListener('destroy', (e) => {
    const { name, version } = JSON.parse(e.data);
    exploded.set(name, version);
    const i = live.assets.findIndex((x) => x.name === name);
    if (i < 0) return;
    const [entry] = live.assets.splice(i, 1);
    explode(entry);
    if (hpTarget === name) showHp(name, 0, 1);
    setStatus();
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

  // Same groups as the capsule: walk through your own shots and rubble.
  controller.computeColliderMovement(playerCollider, desired, undefined, PLAYER_GROUPS);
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
let nextShot = 0;

function frame(ms) {
  const dt = Math.min((ms - last) / 1000, 0.1); // clamp after tab-away
  last = ms;

  const look = controls.consumeLook();
  player.yaw -= look.dx;
  player.pitch = THREE.MathUtils.clamp(player.pitch - look.dy, -1.5, 1.5);

  const input = controls.read();
  const t = now();
  // A press always fires once (a click shorter than a frame still counts);
  // holding fires every SHOT.interval.
  const pressed = controls.consumeFire();
  if (controls.state.active && (pressed || input.fire) && t >= nextShot) {
    shoot();
    nextShot = t + SHOT.interval;
  }

  acc += dt;
  while (acc >= STEP) {
    if (controls.state.active) stepPlayer(input);
    world.step(eventQueue);
    handleCollisions();
    acc -= STEP;
  }

  for (const a of live.assets) {
    if (!a.dynamic) continue;
    const bt = a.body.translation();
    const r = a.body.rotation();
    a.group.position.set(bt.x, bt.y, bt.z);
    a.group.quaternion.set(r.x, r.y, r.z, r.w);
  }
  updateEffects(t, dt);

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
window.__world = {
  scene, camera, world, live, player, playerBody, controls, setFly, respawn, shoot, shots, debris, clientId: CLIENT_ID,
  get version() { return worldVersion; },
  get hitsSent() { return hitsSent; },
  get shotsFired() { return shotsFired; },
};

try {
  await loadWorld();
} catch (e) {
  $('status').textContent = `failed to load world: ${e.message}`;
}
connectEvents();
requestAnimationFrame(frame);
