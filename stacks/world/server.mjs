// World server — docs/world.md.
//
// Zero npm dependencies on purpose (node:http + node:fs only). It:
//   - serves the three.js client (public/) and the two vendored libraries
//     straight out of node_modules (/vendor/three, /vendor/rapier)
//   - owns the world document, $WORLD_DIR/world.json, seeding it from
//     world.seed.json on first start
//   - validates the world with the same spec.js the browser uses and reports
//     per-asset errors (a bad asset is skipped, never fatal)
//   - pushes "world changed" to every open client over Server-Sent Events, so
//     an edit to world.json shows up live while people are walking around
//   - step 2: a write API (/api/assets, bearer token) that validates with
//     spec.js and writes world.json atomically, plus /api/describe for
//     models and /api/preview thumbnails (proxied to the world-preview
//     renderer container)
//   - shooting: an open, rate-limited POST /api/assets/:name/hit that keeps
//     hit points in memory, soft-deletes an asset at 0 HP ("destroyed" in
//     world.json), and garbage-collects old destroyed assets into
//     $WORLD_DIR/graveyard.jsonl
//   - spec v2 storage: big mesh / instance data lives in content-addressed
//     blobs ($WORLD_DIR/blobs/<sha256>.json, GET /api/blobs/:hash, cached
//     forever) so world.json stays small; unreferenced blobs are GC'd
//
// The file on disk stays the source of truth: hand edits over ssh still work
// and are picked up by the same watcher, and every write re-reads the file
// first so it never clobbers an edit the watcher hasn't seen yet.

import http from 'node:http';
import fs from 'node:fs';
import fsp from 'node:fs/promises';
import path from 'node:path';
import crypto from 'node:crypto';
import { fileURLToPath } from 'node:url';
import {
  resolveWorld, validateSpec, resolveSpec, assetBounds, hpForVolume, blobRefs, inlineBlobs, BULK_KEYS, BLOB_HASH, LIMITS,
} from './public/spec.js';

const HERE = path.dirname(fileURLToPath(import.meta.url));
const PORT = Number(process.env.PORT ?? 8770);
const HOST = process.env.HOST || '0.0.0.0';
const WORLD_DIR = path.resolve(process.env.WORLD_DIR || path.join(HERE, 'data'));
const WORLD_FILE = path.join(WORLD_DIR, 'world.json');
const SEED_FILE = path.join(HERE, 'world.seed.json');
// Writes need `Authorization: Bearer $WORLD_TOKEN`. Unset = writes disabled
// (reads stay open): a fresh deploy without .env can't be edited by anyone.
const TOKEN = process.env.WORLD_TOKEN || '';
// The headless renderer (preview/render.mjs). Unset = previews disabled.
const PREVIEW_URL = (process.env.PREVIEW_URL || '').replace(/\/+$/, '');
const GRAVEYARD_FILE = path.join(WORLD_DIR, 'graveyard.jsonl');

// Shooting (docs/world.md "Shooting"). Every timing is an env var so the
// tests can run regen and GC in milliseconds instead of minutes and days.
const num = (v, d) => (v === undefined || v === '' || !Number.isFinite(Number(v)) ? d : Number(v));
const SHOOTING = !/^(off|0|false|no)$/i.test(process.env.WORLD_SHOOTING || '');
const HP_REGEN_MS = num(process.env.WORLD_HP_REGEN_S, 180) * 1000; // no hits this long -> back to full
const HIT_RATE = num(process.env.WORLD_HIT_RATE, 10); // damage/s per client id (burst = 2 s worth)
const HIT_RATE_GLOBAL = num(process.env.WORLD_HIT_RATE_GLOBAL, 60); // damage/s across everyone
const MAX_HITS_PER_REQUEST = 10; // the client batches ~4 times a second
const HIT_BODY = 1024; // {"hits": 3, "client": "k3x9qa"} is ~30 bytes
const GC_AGE_MS = num(process.env.WORLD_GC_DAYS, 7) * 86400 * 1000;
const GC_MAX_BYTES = num(process.env.WORLD_GC_MAX_BYTES, 1_000_000);
const GC_INTERVAL_MS = Math.max(100, num(process.env.WORLD_GC_INTERVAL_S, 3600) * 1000); // 0 must not spin

// Spec v2 storage (docs/world.md "Storage"). A v1 spec is ~10 KB; a
// generated mesh at the 20k-triangle cap is ~1 MB of JSON, so spec bodies
// may be up to 4 MB. Part data over BLOB_INLINE_MAX bytes is moved out of
// world.json into a blob on write: world.json (watched, re-read and
// re-sent to every client on each change, GC'd by size) stays small, and a
// client fetches each blob once, ever.
const MAX_BODY = num(process.env.WORLD_MAX_BODY_BYTES, 4 * 1024 * 1024);
const BLOB_DIR = path.join(WORLD_DIR, 'blobs');
const BLOB_INLINE_MAX = 1024;
const BLOB_GRACE_MS = num(process.env.WORLD_BLOB_GRACE_S, 3600) * 1000; // an unreferenced blob this young survives GC
const BLOB_CACHE_MAX = 32 * 1024 * 1024; // parsed blobs kept in memory, by JSON bytes
// World-wide soft caps on top of the per-asset LIMITS: a write that would
// push the standing world past one is refused (the world still loads).
const WORLD_MAX = {
  triangles: num(process.env.WORLD_MAX_TRIANGLES, 800_000),
  instances: num(process.env.WORLD_MAX_INSTANCES, 20_000),
  drawn: num(process.env.WORLD_MAX_DRAWN, 2_000_000),
};

// URL prefix -> directory. Order matters only for readability; prefixes don't overlap.
const STATIC = [
  ['/vendor/three/', path.join(HERE, 'node_modules/three/')],
  ['/vendor/rapier/', path.join(HERE, 'node_modules/@dimforge/rapier3d-compat/dist/')],
  ['/', path.join(HERE, 'public/')],
];

const MIME = {
  '.html': 'text/html; charset=utf-8',
  '.js': 'text/javascript; charset=utf-8',
  '.mjs': 'text/javascript; charset=utf-8',
  '.css': 'text/css; charset=utf-8',
  '.json': 'application/json; charset=utf-8',
  '.webmanifest': 'application/manifest+json',
  '.svg': 'image/svg+xml',
  '.png': 'image/png',
  '.wasm': 'application/wasm',
  '.map': 'application/json',
};

// Thrown anywhere in a handler; the router turns it into a JSON response.
class HttpError extends Error {
  constructor(status, message, extra = {}) {
    super(message);
    this.status = status;
    this.extra = extra;
  }
}

// ---- world state ----------------------------------------------------------

// raw = the exact text last loaded or written. It is how the watcher tells a
// real change from an echo of our own write (see loadWorld).
let state = { version: 0, world: null, assets: [], errors: [], destroyed: [], loadError: null, raw: null };
// name -> { hp, max, last (ms), destroying }. Memory only, on purpose: hits
// are a game, not data — a restart heals everything, and a hit never costs
// a disk write (see the hit handler).
const hp = new Map();

// One queue for everything that reads-modifies-writes world.json or reloads
// it: API writes AND watcher reloads. Serializing both is what makes the
// self-write echo harmless — by the time the watcher's reload runs, state.raw
// already holds the text we wrote, so it is a no-op instead of a second bump.
let queue = Promise.resolve();
function serialized(fn) {
  const run = queue.then(fn);
  queue = run.catch(() => {});
  return run;
}

// ---- blobs -----------------------------------------------------------------
//
// A blob is a JSON object of bulk part fields (BULK_KEYS: vertices, faces,
// items, ...), stored as data/blobs/<sha256 of its text>.json. Immutable and
// content-addressed: the same data is stored once, a hash never changes
// meaning, and clients cache it forever. A part references one with
// `blob: "<hash>"`; spec.js merges it in. Reads are synchronous on purpose:
// they keep spec.js's validate/resolve synchronous, and after the first read
// a blob comes from the in-memory cache.

const blobCache = new Map(); // hash -> { data, bytes }
let blobCacheBytes = 0;
const blobFile = (h) => path.join(BLOB_DIR, `${h}.json`);

function getBlob(hash) {
  if (typeof hash !== 'string' || !BLOB_HASH.test(hash)) return undefined;
  const hit = blobCache.get(hash);
  if (hit) {
    blobCache.delete(hash);
    blobCache.set(hash, hit);
    return hit.data;
  }
  let data;
  let text;
  try {
    text = fs.readFileSync(blobFile(hash), 'utf8');
    data = JSON.parse(text);
  } catch {
    return undefined;
  }
  blobCache.set(hash, { data, bytes: text.length });
  blobCacheBytes += text.length;
  for (const [h, e] of blobCache) {
    if (blobCacheBytes <= BLOB_CACHE_MAX || h === hash) break;
    blobCache.delete(h);
    blobCacheBytes -= e.bytes;
  }
  return data;
}

function forgetBlob(hash) {
  const e = blobCache.get(hash);
  if (e) blobCacheBytes -= e.bytes;
  blobCache.delete(hash);
}

const SPEC_OPTS = { blobs: getBlob, geometry: false }; // the server needs counts and bounds, not vertex arrays
const VALIDATE_OPTS = { blobs: getBlob };

// Bulk fields in BULK_KEYS order: the same data always gives the same text,
// so the same hash.
function blobText(obj) {
  const o = {};
  for (const k of BULK_KEYS) if (obj[k] !== undefined) o[k] = obj[k];
  return JSON.stringify(o);
}

function blobBodyError(obj) {
  if (!obj || typeof obj !== 'object' || Array.isArray(obj)) return 'a blob is one JSON object of part data';
  const keys = Object.keys(obj);
  const bad = keys.filter((k) => !BULK_KEYS.includes(k));
  if (!keys.length || bad.length)
    return `a blob holds part data only: ${BULK_KEYS.join(', ')}${bad.length ? ` (not ${bad.join(', ')})` : ''}`;
  return null;
}

// Atomic like world.json: temp file in the same dir, fsync, rename. An
// existing blob is never rewritten (same hash = same bytes), only touched,
// so the GC grace period restarts for data that was just sent again.
async function putBlob(obj) {
  const text = blobText(obj);
  const hash = crypto.createHash('sha256').update(text).digest('hex');
  const file = blobFile(hash);
  const bytes = Buffer.byteLength(text);
  try {
    const t = new Date();
    await fsp.utimes(file, t, t);
    return { hash, bytes, created: false };
  } catch {}
  await fsp.mkdir(BLOB_DIR, { recursive: true });
  const tmp = path.join(BLOB_DIR, `.${hash}.${process.pid}.tmp`);
  const fh = await fsp.open(tmp, 'w');
  try {
    await fh.writeFile(text, 'utf8');
    await fh.sync();
  } finally {
    await fh.close();
  }
  await fsp.rename(tmp, file);
  return { hash, bytes, created: true };
}

// Blobs written for a spec whose world.json write hasn't landed yet: blob GC
// must not collect them in between (only possible with a grace period
// shorter than a write, i.e. in tests, but cheap to rule out).
const pinned = new Map(); // hash -> count
const pinBlob = (h) => pinned.set(h, (pinned.get(h) || 0) + 1);
function unpinBlobs(hashes) {
  for (const h of hashes) {
    const n = (pinned.get(h) || 1) - 1;
    if (n > 0) pinned.set(h, n);
    else pinned.delete(h);
  }
}

// Move every part's bulk data over BLOB_INLINE_MAX into a blob, so what goes
// into world.json is the small spec plus `blob` refs. Parts that already
// reference a blob are left alone. Returns a new spec. Every blob it writes
// is pinned and its hash pushed to `pins`: unpinBlobs(pins) after the write.
async function externalize(spec, pins = []) {
  if (!spec || typeof spec !== 'object' || !Array.isArray(spec.parts)) return spec;
  const parts = [];
  for (const p of spec.parts) {
    if (!p || typeof p !== 'object' || p.blob !== undefined) {
      parts.push(p);
      continue;
    }
    const bulk = {};
    for (const k of BULK_KEYS) if (p[k] !== undefined) bulk[k] = p[k];
    if (!Object.keys(bulk).length || Buffer.byteLength(blobText(bulk)) <= BLOB_INLINE_MAX) {
      parts.push(p);
      continue;
    }
    const hash = crypto.createHash('sha256').update(blobText(bulk)).digest('hex');
    pinBlob(hash);
    pins.push(hash);
    await putBlob(bulk);
    const rest = {};
    for (const [k, v] of Object.entries(p)) if (!(k in bulk)) rest[k] = v;
    rest.blob = hash;
    parts.push(rest);
  }
  return { ...spec, parts };
}

const inline = (spec) => inlineBlobs(spec, VALIDATE_OPTS);

async function ensureWorldFile() {
  await fsp.mkdir(WORLD_DIR, { recursive: true });
  try {
    await fsp.access(WORLD_FILE);
  } catch {
    await fsp.copyFile(SEED_FILE, WORLD_FILE);
    console.log(`seeded ${WORLD_FILE} from world.seed.json`);
  }
}

function applyWorld(world, raw) {
  const { assets, errors, destroyed } = resolveWorld(world, SPEC_OPTS);
  state = { version: state.version + 1, world, assets, errors, destroyed, loadError: null, raw };
  // Damage only means something for assets that still stand: a deleted,
  // destroyed or renamed asset loses its HP entry (a restored one starts full).
  const standing = new Set(assets.map((a) => a.name));
  for (const name of hp.keys()) if (!standing.has(name)) hp.delete(name);
  console.log(`world v${state.version}: ${assets.length} assets, ${destroyed.length} destroyed, ${errors.length} errors`);
  for (const e of errors) console.log(`  ! ${e}`);
}

// Re-read world.json. Returns true when the world actually changed (version
// bumped, clients should reload). Identical text is a no-op, which absorbs
// fs.watch's duplicate events and the echo of our own atomic writes.
async function loadWorld() {
  let raw;
  let world;
  try {
    raw = await fsp.readFile(WORLD_FILE, 'utf8');
    if (raw === state.raw) {
      state.loadError = null;
      return false;
    }
    world = JSON.parse(raw);
  } catch (e) {
    // Keep serving the last good world; a half-saved file shouldn't blank
    // everyone's screen. Clients see loadError in the HUD.
    state = { ...state, loadError: `world.json: ${e.message}` };
    console.error(state.loadError);
    return false;
  }
  applyWorld(world, raw);
  return true;
}

// Atomic replace: write a temp file in the SAME directory (rename is only
// atomic within one filesystem), fsync it, rename over world.json. A reader
// — the watcher, a person with `cat`, a crash mid-write — sees the old file
// or the new one, never half of either.
//
// `events` = extra SSE events [type, data] sent BEFORE the "world" event, so
// a client hears "destroy" (and plays the explosion) before the reload that
// would otherwise just make the asset vanish. They go out only after the
// rename, so nobody explodes an asset whose write then failed.
const worldText = (world) => JSON.stringify(world, null, 2) + '\n';
async function writeWorld(world, events = []) {
  const raw = worldText(world);
  const tmp = path.join(WORLD_DIR, `.world.json.${process.pid}.tmp`);
  const fh = await fsp.open(tmp, 'w');
  try {
    await fh.writeFile(raw, 'utf8');
    await fh.sync();
  } finally {
    await fh.close();
  }
  await fsp.rename(tmp, WORLD_FILE);
  applyWorld(world, raw);
  for (const [type, data] of events) emit(type, { ...data, version: state.version });
  broadcast();
}

// Read-modify-write under the queue. `mutate(world)` gets a deep copy of the
// file's current content and returns the response body (or throws).
//
// `mutate` may return {noWrite: true, ...} to answer without writing (a
// no-op that is only knowable after re-reading the file).
function mutateWorld(mutate, events = []) {
  return serialized(async () => {
    // Pick up a hand edit the watcher hasn't processed yet (it debounces).
    if (await loadWorld()) broadcast();
    if (state.loadError)
      throw new HttpError(409, `${state.loadError} — world.json on the box does not parse; fix or restore it before writing through the API`);
    const world = structuredClone(state.world);
    if (!Array.isArray(world.assets)) world.assets = [];
    const result = mutate(world);
    if (result && result.noWrite) {
      delete result.noWrite;
      return { ok: true, ...result, version: state.version };
    }
    await writeWorld(world, events);
    return { ok: true, ...result, version: state.version };
  });
}

function publicState() {
  return {
    version: state.version,
    world: state.world,
    errors: state.errors,
    loadError: state.loadError,
  };
}

// ---- live updates (SSE) ---------------------------------------------------

const clients = new Set();

function emit(type, data) {
  const text = `event: ${type}\ndata: ${JSON.stringify(data)}\n\n`;
  for (const res of clients) res.write(text);
}

// "world" = the document changed; clients refetch and diff. Shooting adds
// "hit" ({name, hp, max, by}; never bumps the version) and "destroy"
// ({name, by, version}; sent just before the world event of that write).
function broadcast() {
  emit('world', { version: state.version });
}

// Watch the directory, not the file: editors and `mv`-style atomic writes
// (ours included) replace the inode, which a file watch silently stops
// following.
function watchWorld() {
  let timer = null;
  fs.watch(WORLD_DIR, (_evt, name) => {
    if (name && name !== 'world.json') return; // our temp files, editor swap files
    clearTimeout(timer);
    timer = setTimeout(() => {
      serialized(loadWorld).then((changed) => changed && broadcast(), (e) => console.error(e));
    }, 150);
  });
}

setInterval(() => {
  for (const res of clients) res.write(': keepalive\n\n');
}, 25000).unref();

// ---- API helpers ----------------------------------------------------------

const NAME = /^[a-z0-9_-]{1,40}$/;
// Round half away from zero, so a symmetric box reports a symmetric bbox
// (Math.round alone turns -0.75 into -0.7 but 0.75 into 0.8). `|| 0` drops -0.
const rnd = (v, f) => Math.sign(v) * Math.round(Math.abs(v) * f) / f || 0;
const r2 = (v) => rnd(v, 100);
const r1 = (v) => rnd(v, 10);
const landmarksOf = () => (state.world && state.world.landmarks) || {};

function readBody(req, limit = MAX_BODY) {
  return new Promise((resolve, reject) => {
    const declared = Number(req.headers['content-length'] || 0);
    if (declared > limit) return reject(new HttpError(413, `body over ${limit} bytes`));
    const chunks = [];
    let size = 0;
    req.on('data', (c) => {
      size += c.length;
      // Over the limit (chunked upload, no content-length): keep draining
      // but stop buffering, so the 413 still reaches the client.
      if (size > limit) return reject(new HttpError(413, `body over ${limit} bytes`));
      chunks.push(c);
    });
    req.on('end', () => resolve(Buffer.concat(chunks).toString('utf8')));
    req.on('error', reject);
  });
}

async function readJson(req) {
  const text = await readBody(req);
  if (!text.trim()) throw new HttpError(400, 'request body is empty; send one asset spec as JSON');
  let body;
  try {
    body = JSON.parse(text);
  } catch (e) {
    throw new HttpError(400, `body is not valid JSON: ${e.message}`);
  }
  if (!body || typeof body !== 'object' || Array.isArray(body))
    throw new HttpError(400, 'body must be ONE asset spec, a JSON object like {"name": ..., "placement": ..., "parts": [...]}');
  return body;
}

// Constant-time compare of fixed-length digests, so response timing says
// nothing about how much of a guessed token was right.
function tokenOk(header) {
  const m = /^Bearer\s+(.+)$/i.exec(header || '');
  if (!m) return false;
  const a = crypto.createHash('sha256').update(m[1].trim()).digest();
  const b = crypto.createHash('sha256').update(TOKEN).digest();
  return crypto.timingSafeEqual(a, b);
}

function requireToken(req) {
  if (!TOKEN)
    throw new HttpError(503, 'writes are disabled: WORLD_TOKEN is not set on the server (put it in /opt/stacks/world/.env, then docker compose up -d — docs/world.md)');
  if (!tokenOk(req.headers.authorization))
    throw new HttpError(401, 'missing or wrong bearer token: send "Authorization: Bearer <WORLD_TOKEN>"');
}

// Validate a spec as it would be stored. Returns {errors, resolved}.
function check(spec) {
  const errors = validateSpec(spec, landmarksOf(), VALIDATE_OPTS);
  return { errors, resolved: errors.length ? null : resolveSpec(spec, landmarksOf(), SPEC_OPTS) };
}

// World-wide soft caps (WORLD_MAX): would the standing world, with `name`
// replaced by `resolved`, go over one? Assets already over stay; only a
// write that adds to an exceeded total is refused. Replacing an asset with
// one that is no bigger (moving it: same parts, new placement) adds
// nothing, so it passes even in a world that is over a cap.
function worldBudgetErrors(name, resolved) {
  const sum = { triangles: 0, instances: 0, drawn: 0 };
  let was = null;
  for (const a of state.assets) {
    if (a.name === name) was = a.stats;
    else for (const k in sum) sum[k] += a.stats[k];
  }
  const errs = [];
  for (const k in sum) {
    const after = sum[k] + resolved.stats[k];
    if (after > WORLD_MAX[k] && resolved.stats[k] > (was ? was[k] : 0))
      errs.push(
        `${name}: the world would hold ${after} ${k === 'drawn' ? 'drawn triangles' : k} (world cap ${WORLD_MAX[k]}; this asset adds ${resolved.stats[k]}). Simplify it, or remove something first (GET /api/describe shows totals and per-asset counts)`,
      );
  }
  return errs;
}

// Validate + world budget, for writes. Throws the 400 with fix-it errors.
function checkWrite(spec) {
  const { errors, resolved } = check(spec);
  if (errors.length) throw invalid(errors);
  if (spec.destroyed) return resolved; // not built, so it uses no budget (removing must always work)
  const over = worldBudgetErrors(spec.name, resolved);
  if (over.length) throw invalid(over);
  return resolved;
}

function invalid(errors) {
  return new HttpError(400, 'spec is invalid; fix every error and send it again', { errors });
}

// Small numeric summary of a resolved asset: enough for a model to reason
// about size and position without the full part list.
function summarize(resolved) {
  const b = assetBounds(resolved);
  const st = resolved.stats;
  return {
    parts: resolved.parts.length,
    // Budget use (spec v2): unique triangles; instance copies and the
    // triangles they draw only when there are any (keeps describe small).
    triangles: st.triangles,
    ...(st.instances ? { instances: st.instances, drawn_triangles: st.drawn } : {}),
    body: resolved.physics.body,
    at: resolved.origin.map(r2),
    size: b.size.map(r2), // [w, h, d] before rotate_y
    bbox: { min: b.world.min.map(r1), max: b.world.max.map(r1) }, // world-space, after placement
  };
}

function findAsset(world, name) {
  return (world.assets || []).findIndex((a) => a && a.name === name);
}

// GET /api/describe — the world as a model should see it, kept small.
function describe() {
  const w = state.world || {};
  const ext = { min: [Infinity, Infinity], max: [-Infinity, -Infinity] };
  const grow = (x0, z0, x1, z1) => {
    ext.min[0] = Math.min(ext.min[0], x0);
    ext.min[1] = Math.min(ext.min[1], z0);
    ext.max[0] = Math.max(ext.max[0], x1);
    ext.max[1] = Math.max(ext.max[1], z1);
  };
  const landmarks = Object.entries(w.landmarks || {}).map(([name, lm]) => {
    const rad = lm.radius || 0;
    if (Array.isArray(lm.at)) grow(lm.at[0] - rad, lm.at[1] - rad, lm.at[0] + rad, lm.at[1] + rad);
    return { name, kind: lm.kind || null, at: lm.at, radius: lm.radius ?? null };
  });
  // created_by is a top-level spec field resolveSpec doesn't carry, so look
  // it up in the document (worldsmith uses it to tell its own builds apart).
  const by = new Map((w.assets || []).filter((a) => a && a.created_by).map((a) => [a.name, a.created_by]));
  const assets = state.assets.map((a) => {
    const s = summarize(a);
    grow(s.bbox.min[0], s.bbox.min[2], s.bbox.max[0], s.bbox.max[2]);
    return { name: a.name, role: a.role, ...(by.has(a.name) ? { created_by: by.get(a.name) } : {}), ...s };
  });
  const fin = (v) => (Number.isFinite(v) ? r1(v) : 0);
  const totals = { triangles: 0, instances: 0, drawn_triangles: 0 };
  for (const a of state.assets) {
    totals.triangles += a.stats.triangles;
    totals.instances += a.stats.instances;
    totals.drawn_triangles += a.stats.drawn;
  }
  return {
    name: w.name || null,
    version: state.version,
    axes: '+Y up, +Z front, +X right, metres; asset origin = footprint centre at ground level',
    spawn: w.spawn || null,
    extents: { min: ext.min.map(fin), max: ext.max.map(fin) }, // [x, z] of everything placed
    limits: {
      placement: LIMITS.world,
      parts: LIMITS.parts,
      dim: LIMITS.dim,
      triangles: LIMITS.triangles,
      part_triangles: LIMITS.partTriangles,
      instances: LIMITS.instances,
      drawn_triangles: LIMITS.drawn,
      world: { triangles: WORLD_MAX.triangles, instances: WORLD_MAX.instances, drawn_triangles: WORLD_MAX.drawn },
    },
    totals, // budget use of everything standing
    landmarks,
    assets,
    // Shot to pieces: still in world.json, not built. POST
    // /api/assets/:name/restore brings one back.
    destroyed: state.destroyed.map((d) => ({ name: d.name, role: d.role, at: d.at, by: d.by })),
    invalid: state.errors, // assets in world.json that fail validation (skipped)
  };
}

// ---- shooting -------------------------------------------------------------
//
// The hit endpoint is the one write that needs no token: phones walking the
// world don't have WORLD_TOKEN. It is scoped so the worst an anonymous caller
// on the LAN/tailnet can do is destroy assets, which are restorable (soft
// delete + graveyard). It never writes world.json until an asset reaches 0
// HP, and it is rate-limited per client id AND globally — the client id is
// self-chosen, so the global bucket is what actually bounds a script that
// rotates ids. Source IP isn't used: behind Docker's port publishing it can
// be the bridge gateway for everyone.

// Token buckets in damage points. Refill `rate`/s up to 2 s worth.
const buckets = new Map();
const globalBucket = { tokens: HIT_RATE_GLOBAL * 2, t: Date.now() };
function refill(b, rate, now) {
  b.tokens = Math.min(rate * 2, b.tokens + ((now - b.t) / 1000) * rate);
  b.t = now;
}
function takeTokens(client, want, now) {
  if (buckets.size > 2000) {
    // A script inventing ids can't grow this without bound: drop the idle.
    for (const [k, b] of buckets) if (now - b.t > 10000) buckets.delete(k);
    if (buckets.size > 2000) buckets.clear();
  }
  let b = buckets.get(client);
  if (!b) buckets.set(client, (b = { tokens: HIT_RATE * 2, t: now }));
  refill(b, HIT_RATE, now);
  refill(globalBucket, HIT_RATE_GLOBAL, now);
  const n = Math.min(want, Math.floor(b.tokens), Math.floor(globalBucket.tokens));
  if (n > 0) {
    b.tokens -= n;
    globalBucket.tokens -= n;
  }
  return n;
}

// Current HP of a standing asset, regenerating lazily: no hits for
// HP_REGEN_MS = back to full (no timers, nothing to broadcast).
function hpOf(name, now) {
  // From the resolved asset: its volume already counts generated meshes and
  // instance copies (spec.js), and re-resolving on every hit would be waste.
  const resolved = state.assets.find((a) => a.name === name);
  const max = hpForVolume(resolved ? resolved.stats.volume : 0);
  let e = hp.get(name);
  if (e && !e.destroying && now - e.last >= HP_REGEN_MS) {
    hp.delete(name);
    e = null;
  }
  if (!e) return { hp: max, max, last: 0, destroying: false };
  e.max = max;
  e.hp = Math.min(e.hp, max);
  return e;
}

async function hit(name, req) {
  if (!SHOOTING) throw new HttpError(403, 'shooting is disabled on this server (WORLD_SHOOTING=off)');
  const text = await readBody(req, HIT_BODY);
  let body = {};
  if (text.trim()) {
    try {
      body = JSON.parse(text);
    } catch (e) {
      throw new HttpError(400, `body is not valid JSON: ${e.message}`);
    }
  }
  if (!body || typeof body !== 'object' || Array.isArray(body)) throw new HttpError(400, 'body must be {"hits": n, "client": "<id>"}');
  const hits = body.hits === undefined ? 1 : Math.floor(Number(body.hits));
  if (!Number.isFinite(hits) || hits < 1) throw new HttpError(400, 'hits must be a whole number ≥ 1');
  const client = typeof body.client === 'string' && /^[a-z0-9]{1,12}$/.test(body.client) ? body.client : 'player';

  if (!state.world || !state.assets.some((a) => a.name === name)) {
    if (state.destroyed.some((d) => d.name === name)) throw new HttpError(410, `asset "${name}" is already destroyed`);
    throw new HttpError(404, `no standing asset "${name}"`);
  }
  const now = Date.now();
  const e = hpOf(name, now);
  if (e.destroying) throw new HttpError(410, `asset "${name}" is being destroyed`);
  const applied = takeTokens(client, Math.min(hits, MAX_HITS_PER_REQUEST), now);
  if (applied === 0) throw new HttpError(429, 'too many hits; slow down', { hp: e.hp, max: e.max });

  e.hp = Math.max(0, e.hp - applied);
  e.last = now;
  hp.set(name, e);
  emit('hit', { name, hp: e.hp, max: e.max, by: client });
  if (e.hp > 0) return { ok: true, name, applied, hp: e.hp, max: e.max, destroyed: false };

  // 0 HP: soft-delete through the normal serialized, atomic write path.
  e.destroying = true;
  try {
    const out = await mutateWorld(
      (world) => {
        const i = findAsset(world, name);
        if (i < 0 || world.assets[i].destroyed) return { noWrite: true };
        world.assets[i].destroyed = { at: new Date().toISOString(), by: client };
        return {};
      },
      [['destroy', { name, by: client }]],
    );
    queueGc();
    return { ok: true, name, applied, hp: 0, max: e.max, destroyed: true, version: out.version };
  } catch (err) {
    e.destroying = false; // e.g. world.json broken (409): let a later hit retry
    throw err;
  }
}

// Restore = clear `destroyed`, or bring the newest graveyard copy back.
async function restore(name) {
  // Graveyard copies carry their blobs inline (blob GC may have deleted the
  // files since); store the big parts as blobs again before the write.
  const grave = state.world && findAsset(state.world, name) < 0 ? graveyardFind(name) : null;
  const pins = [];
  const fromGrave = grave ? await externalize(grave, pins) : null;
  const out = await mutateWorld((world) => {
    const i = findAsset(world, name);
    let spec;
    if (i >= 0) {
      if (!world.assets[i].destroyed) return { noWrite: true, name, restored: false, note: 'not destroyed; HP reset to full' };
      spec = { ...world.assets[i] };
      delete spec.destroyed;
      const { errors } = check(spec);
      if (errors.length) throw invalid(errors);
      world.assets[i] = spec;
      return { name, restored: true, from: 'world' };
    }
    spec = fromGrave ? structuredClone(fromGrave) : graveyardFind(name);
    if (!spec) throw new HttpError(404, `no asset "${name}" in world.json or the graveyard`);
    delete spec.destroyed;
    const { errors } = check(spec);
    if (errors.length) throw invalid(errors);
    world.assets.push(spec);
    return { name, restored: true, from: 'graveyard' };
  }).finally(() => unpinBlobs(pins));
  hp.delete(name);
  return out;
}

// ---- garbage collection ---------------------------------------------------
//
// Destroyed assets older than WORLD_GC_DAYS — or, while world.json is over
// WORLD_GC_MAX_BYTES, the oldest destroyed ones regardless of age — move to
// graveyard.jsonl: one JSON line per asset, append-only, never rewritten.
// The graveyard append is fsynced BEFORE world.json is replaced, so a crash
// in between leaves a duplicate in the archive, never a lost asset.

let graveyardCache = null; // parsed lines; dropped on every append

function graveyardRead() {
  if (graveyardCache) return graveyardCache;
  let text = '';
  try {
    text = fs.readFileSync(GRAVEYARD_FILE, 'utf8');
  } catch {}
  const lines = [];
  for (const line of text.split('\n')) {
    if (!line.trim()) continue;
    try {
      const j = JSON.parse(line);
      if (j && j.spec && typeof j.spec.name === 'string') lines.push(j);
    } catch {} // a torn last line (crash mid-append) is skipped, not fatal
  }
  return (graveyardCache = lines);
}

function graveyardFind(name) {
  const found = graveyardRead().findLast((l) => l.spec.name === name);
  return found ? structuredClone(found.spec) : null;
}

// Which destroyed assets to archive: index -> 'age' | 'size'.
function gcPlan(world, now) {
  const dead = world.assets
    .map((a, i) => ({ i, t: a && a.destroyed ? Date.parse(a.destroyed.at) || 0 : null }))
    .filter((x) => x.t !== null)
    .sort((x, y) => x.t - y.t); // oldest first
  const out = new Map();
  for (const x of dead) if (now - x.t >= GC_AGE_MS) out.set(x.i, 'age');
  const sizeOf = () => Buffer.byteLength(worldText({ ...world, assets: world.assets.filter((_, i) => !out.has(i)) }));
  for (const x of dead) {
    if (sizeOf() <= GC_MAX_BYTES) break;
    if (!out.has(x.i)) out.set(x.i, 'size');
  }
  return out;
}

function runGc() {
  return serialized(async () => {
    if (await loadWorld()) broadcast();
    if (state.loadError || !state.world || !Array.isArray(state.world.assets)) return 0;
    const n = await gcAssets();
    await gcBlobs();
    return n;
  });
}

async function gcAssets() {
  const world = structuredClone(state.world);
  const out = gcPlan(world, Date.now());
  if (!out.size) return 0;
  const archived = new Date().toISOString();
  // Archived specs carry their blob data inline: the graveyard is a
  // self-contained archive, and blob GC never has to look into it.
  const lines = [...out].map(([i, reason]) => JSON.stringify({ archived, reason, spec: inline(world.assets[i]) }) + '\n').join('');
  const fh = await fsp.open(GRAVEYARD_FILE, 'a');
  try {
    await fh.writeFile(lines, 'utf8');
    await fh.sync();
  } finally {
    await fh.close();
  }
  graveyardCache = null;
  world.assets = world.assets.filter((_, i) => !out.has(i));
  await writeWorld(world);
  console.log(`gc: ${out.size} destroyed asset(s) -> graveyard.jsonl`);
  return out.size;
}

// Blobs nothing in world.json references (destroyed assets count: they can
// still be restored in place), older than WORLD_BLOB_GRACE_S so a blob
// uploaded for an asset that hasn't been written yet survives. Also stray
// temp files from a crash mid-write. Runs inside the GC's serialized slot.
async function gcBlobs() {
  let names;
  try {
    names = await fsp.readdir(BLOB_DIR);
  } catch {
    return 0; // no blobs dir yet
  }
  const used = new Set(state.world.assets.flatMap((a) => blobRefs(a)));
  const now = Date.now();
  let n = 0;
  for (const f of names) {
    const m = /^([0-9a-f]{64})\.json$/.exec(f);
    if (m && (used.has(m[1]) || pinned.has(m[1]))) continue;
    if (!m && !f.endsWith('.tmp')) continue;
    const file = path.join(BLOB_DIR, f);
    try {
      const st = await fsp.stat(file);
      if (now - st.mtimeMs < BLOB_GRACE_MS) continue;
      await fsp.unlink(file);
      if (m) forgetBlob(m[1]);
      n++;
    } catch {}
  }
  if (n) console.log(`gc: ${n} unreferenced blob file(s) removed`);
  return n;
}

// At most one GC in flight. A request that arrives while one is running
// can't just share it: that GC may already have planned against the world as
// it was BEFORE the caller's write (e.g. a destroy that pushes world.json over
// WORLD_GC_MAX_BYTES), so the caller's change would wait for the next hourly
// sweep. Instead it flags one more pass, which runs as soon as this one ends.
let gcPending = null;
let gcAgain = false;
function queueGc() {
  if (gcPending) {
    gcAgain = true;
    return gcPending;
  }
  gcPending = (async () => {
    do {
      gcAgain = false;
      try {
        await runGc();
      } catch (e) {
        console.error('gc failed:', e);
      }
    } while (gcAgain);
  })().finally(() => (gcPending = null));
  return gcPending;
}

// ---- previews -------------------------------------------------------------

// Small in-memory cache: the same spec at the same size renders the same PNG.
// Keyed by content, so an edited asset never serves a stale thumbnail.
const previewCache = new Map();
const PREVIEW_CACHE_MAX = 32;

async function renderPreview(spec, size) {
  if (!PREVIEW_URL)
    throw new HttpError(503, 'previews are disabled: PREVIEW_URL is not set (the world-preview service — docs/world.md "Preview thumbnails")');
  const key = crypto.createHash('sha1').update(JSON.stringify([spec, size])).digest('hex');
  const hit = previewCache.get(key);
  if (hit) {
    previewCache.delete(key); // re-insert = most recently used
    previewCache.set(key, hit);
    return hit;
  }
  let res;
  try {
    res = await fetch(`${PREVIEW_URL}/render`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ spec, size }),
      signal: AbortSignal.timeout(60000),
    });
  } catch (e) {
    throw new HttpError(503, `preview renderer unreachable at ${PREVIEW_URL}: ${e.cause?.code || e.message}`);
  }
  if (!res.ok) {
    const j = await res.json().catch(() => ({}));
    const status = res.status === 429 ? 429 : res.status === 422 ? 400 : 502;
    throw new HttpError(status, `preview failed: ${j.error || `renderer HTTP ${res.status}`}`);
  }
  // X-Preview-Info = {name, parts, size [w,h,d] m, grid m/cell, gl}, passed
  // through so the caller learns the scale of what it is looking at.
  const out = { png: Buffer.from(await res.arrayBuffer()), info: res.headers.get('x-preview-info') || '{}' };
  previewCache.set(key, out);
  if (previewCache.size > PREVIEW_CACHE_MAX) previewCache.delete(previewCache.keys().next().value);
  return out;
}

function previewSize(searchParams) {
  const n = Number(searchParams.get('size') || 512);
  if (!Number.isFinite(n)) throw new HttpError(400, 'size must be a number of pixels (128..1024)');
  return Math.max(128, Math.min(1024, Math.round(n)));
}

// ---- http -----------------------------------------------------------------

function send(res, code, body, type = 'application/json; charset=utf-8', headers = {}) {
  res.writeHead(code, { 'Content-Type': type, 'Cache-Control': 'no-store', ...headers });
  res.end(typeof body === 'string' || Buffer.isBuffer(body) ? body : JSON.stringify(body));
}

function allow(req, methods) {
  const ok = methods.includes(req.method) || (req.method === 'HEAD' && methods.includes('GET'));
  if (!ok) throw new HttpError(405, `method ${req.method} not allowed here (allowed: ${methods.join(', ')})`, { allow: methods });
}

async function serveStatic(req, res, pathname) {
  for (const [prefix, dir] of STATIC) {
    if (!pathname.startsWith(prefix)) continue;
    let rel = decodeURIComponent(pathname.slice(prefix.length));
    if (rel === '' || rel.endsWith('/')) rel += 'index.html';
    const file = path.resolve(dir, rel);
    // Path traversal guard: the resolved file must stay inside its root.
    if (!file.startsWith(dir)) return send(res, 403, { error: 'forbidden' });
    try {
      const st = await fsp.stat(file);
      if (!st.isFile()) throw new Error('not a file');
      const vendor = prefix.startsWith('/vendor/');
      res.writeHead(200, {
        'Content-Type': MIME[path.extname(file)] || 'application/octet-stream',
        'Content-Length': st.size,
        // Vendored libs are version-pinned by package-lock -> cache hard.
        // Our own files change on every deploy -> always revalidate.
        'Cache-Control': vendor ? 'public, max-age=86400' : 'no-cache',
      });
      if (req.method === 'HEAD') return res.end();
      fs.createReadStream(file).pipe(res);
    } catch {
      send(res, 404, { error: 'not found' });
    }
    return;
  }
  send(res, 404, { error: 'not found' });
}

// A valid spec has its big part data stored as blobs before the write; an
// invalid one goes through untouched, so the write fails with the usual
// 400/409 and nothing is stored for it. Blobs written are pinned (see
// externalize) until the caller's write is done.
async function prepare(spec, pins) {
  return check(spec).errors.length ? spec : externalize(spec, pins);
}

async function api(req, res, pathname, searchParams) {
  let m;
  if (pathname === '/api/world') {
    allow(req, ['GET']);
    return send(res, 200, publicState());
  }

  if (pathname === '/api/events') {
    allow(req, ['GET']);
    res.writeHead(200, {
      'Content-Type': 'text/event-stream',
      'Cache-Control': 'no-store',
      Connection: 'keep-alive',
      // Tells nginx-style proxies not to buffer the stream.
      'X-Accel-Buffering': 'no',
    });
    res.write(`event: world\ndata: ${JSON.stringify({ version: state.version })}\n\n`);
    clients.add(res);
    req.on('close', () => clients.delete(res));
    return;
  }

  if (pathname === '/api/describe') {
    allow(req, ['GET']);
    return send(res, 200, describe());
  }

  if (pathname === '/api/validate') {
    allow(req, ['POST']);
    const spec = await readJson(req);
    const { errors, resolved } = check(spec);
    const exists = !!(state.world && findAsset(state.world, spec.name) >= 0);
    return send(res, 200, { ok: errors.length === 0, errors, exists, summary: resolved ? summarize(resolved) : null });
  }

  if (pathname === '/api/assets') {
    allow(req, ['GET', 'POST']);
    if (req.method !== 'POST') {
      // `assets` = everything in world.json that isn't destroyed (including
      // ones that fail validation); `destroyed` = soft-deleted, restorable.
      const all = (state.world && state.world.assets) || [];
      return send(res, 200, {
        version: state.version,
        assets: all.filter((a) => !(a && a.destroyed)).map((a) => a && a.name),
        destroyed: all.filter((a) => a && a.destroyed).map((a) => a.name),
      });
    }
    requireToken(req);
    const pins = [];
    const spec = await prepare(await readJson(req), pins);
    const out = await mutateWorld((world) => {
      const j = typeof spec.name === 'string' ? findAsset(world, spec.name) : -1;
      if (j >= 0 && world.assets[j] && world.assets[j].destroyed)
        throw new HttpError(409, `asset "${spec.name}" exists but is destroyed: POST /api/assets/${spec.name}/restore, PUT a new spec over it, or DELETE it first`);
      if (j >= 0)
        throw new HttpError(409, `asset "${spec.name}" already exists: PUT /api/assets/${spec.name} to replace it, or pick another name`);
      const resolved = checkWrite(spec);
      world.assets.push(spec);
      return { name: spec.name, summary: summarize(resolved) };
    }).finally(() => unpinBlobs(pins));
    return send(res, 201, out);
  }

  if (pathname === '/api/blobs') {
    // Upload bulk part data ahead of the spec that uses it (optional: big
    // inline data in a spec is stored as a blob automatically).
    allow(req, ['POST']);
    requireToken(req);
    const text = await readBody(req);
    let obj;
    try {
      obj = JSON.parse(text);
    } catch (e) {
      throw new HttpError(400, `body is not valid JSON: ${e.message}`);
    }
    const err = blobBodyError(obj);
    if (err) throw new HttpError(400, err);
    const out = await putBlob(obj);
    return send(res, out.created ? 201 : 200, { ok: true, ...out, use: `"blob": "${out.hash}" on a part` });
  }

  m = /^\/api\/blobs\/([^/]+)$/.exec(pathname);
  if (m) {
    allow(req, ['GET']);
    const hash = m[1];
    if (!BLOB_HASH.test(hash)) throw new HttpError(400, 'blob id is a 64-character lowercase sha256 hex string');
    const file = blobFile(hash);
    let st;
    try {
      st = await fsp.stat(file);
    } catch {
      throw new HttpError(404, `no blob ${hash}`);
    }
    // Content-addressed: the bytes behind a hash never change, so clients
    // and proxies may keep it forever.
    const etag = `"${hash}"`;
    const headers = { 'Content-Type': MIME['.json'], 'Cache-Control': 'public, max-age=31536000, immutable', ETag: etag };
    if (req.headers['if-none-match'] === etag) {
      res.writeHead(304, headers);
      return res.end();
    }
    res.writeHead(200, { ...headers, 'Content-Length': st.size });
    if (req.method === 'HEAD') return res.end();
    fs.createReadStream(file).pipe(res);
    return;
  }

  if (pathname === '/api/graveyard') {
    allow(req, ['GET']);
    const all = graveyardRead();
    const entries = all
      .slice(-100)
      .reverse()
      .map((l) => ({ name: l.spec.name, destroyed: l.spec.destroyed || null, archived: l.archived, reason: l.reason }));
    return send(res, 200, { total: all.length, entries });
  }

  m = /^\/api\/assets\/([^/]+)\/(hit|restore)$/.exec(pathname);
  if (m) {
    const name = decodeURIComponent(m[1]);
    allow(req, ['POST']);
    if (!NAME.test(name)) throw new HttpError(400, 'asset name: lowercase letters/digits/_/- only, max 40 chars');
    if (m[2] === 'hit') return send(res, 200, await hit(name, req));
    requireToken(req);
    return send(res, 200, await restore(name));
  }

  m = /^\/api\/assets\/([^/]+)$/.exec(pathname);
  if (m) {
    const name = decodeURIComponent(m[1]);
    allow(req, ['GET', 'PUT', 'DELETE']);
    if (!NAME.test(name)) throw new HttpError(400, 'asset name: lowercase letters/digits/_/- only, max 40 chars');

    if (req.method === 'GET' || req.method === 'HEAD') {
      const i = state.world ? findAsset(state.world, name) : -1;
      if (i < 0) {
        if (graveyardFind(name))
          throw new HttpError(404, `asset "${name}" was destroyed and archived to the graveyard: POST /api/assets/${name}/restore brings it back`);
        throw new HttpError(404, `no asset "${name}" (GET /api/describe lists them)`);
      }
      const spec = state.world.assets[i];
      const { errors, resolved } = check(spec);
      const extra = {};
      if (spec && spec.destroyed) extra.destroyed = spec.destroyed;
      else if (resolved && hp.has(name)) {
        const e = hpOf(name, Date.now());
        extra.hp = { hp: e.hp, max: e.max };
      }
      // ?inline=1: blob refs replaced by their data (to edit and PUT back,
      // or to read the geometry); the stored form keeps the refs.
      const shown = searchParams.get('inline') ? inline(spec) : spec;
      return send(res, 200, { ok: true, spec: shown, errors, summary: resolved ? summarize(resolved) : null, ...extra, version: state.version });
    }

    requireToken(req);
    if (req.method === 'DELETE') {
      const out = await mutateWorld((world) => {
        const i = findAsset(world, name);
        if (i < 0) throw new HttpError(404, `no asset "${name}"`);
        world.assets.splice(i, 1);
        return { name };
      });
      return send(res, 200, out);
    }

    // PUT = full replace. Deliberately not a merge-PATCH: parts is an array,
    // and "merge" semantics for arrays are exactly where a model would get
    // surprised. Send the whole spec (GET it first to edit).
    const body = await readJson(req);
    if (body.name === undefined) body.name = name;
    if (body.name !== name)
      throw new HttpError(400, `body name "${body.name}" differs from the URL's "${name}": PUT replaces in place; to rename, POST the new name and DELETE the old one`);
    const pins = [];
    const spec = await prepare(body, pins);
    const out = await mutateWorld((world) => {
      const i = findAsset(world, name);
      if (i < 0) throw new HttpError(404, `no asset "${name}": POST /api/assets to create it`);
      const resolved = checkWrite(spec);
      world.assets[i] = spec;
      return { name, summary: summarize(resolved) };
    }).finally(() => unpinBlobs(pins));
    return send(res, 200, out);
  }

  if (pathname === '/api/preview') {
    // Arbitrary input -> a Chromium render: costs real CPU, so token only.
    // Previews of STORED assets (below) are open and cached.
    allow(req, ['POST']);
    requireToken(req);
    const spec = await readJson(req);
    const { errors } = check(spec);
    if (errors.length) throw invalid(errors);
    const { png, info } = await renderPreview(inline(spec), previewSize(searchParams));
    return send(res, 200, png, 'image/png', { 'X-Preview-Info': info });
  }

  m =/^\/api\/preview\/([^/]+)$/.exec(pathname);
  if (m) {
    allow(req, ['GET']);
    const name = decodeURIComponent(m[1]);
    const i = state.world ? findAsset(state.world, name) : -1;
    if (i < 0) throw new HttpError(404, `no asset "${name}"`);
    const spec = state.world.assets[i];
    const { errors } = check(spec);
    if (errors.length) throw invalid(errors);
    // The renderer page has no blob store: it gets the data inline.
    const { png, info } = await renderPreview(inline(spec), previewSize(searchParams));
    return send(res, 200, png, 'image/png', { 'X-Preview-Info': info });
  }

  throw new HttpError(404, `no such API route: ${req.method} ${pathname}`);
}

const server = http.createServer(async (req, res) => {
  const { pathname, searchParams } = new URL(req.url, 'http://x');
  try {
    if (pathname === '/healthz') {
      return send(res, state.world ? 200 : 503, {
        ok: !!state.world,
        version: state.version,
        assets: state.assets.length,
        errors: state.errors.length,
        clients: clients.size,
        writes: TOKEN ? 'enabled' : 'disabled (WORLD_TOKEN unset)',
        preview: PREVIEW_URL || 'disabled (PREVIEW_URL unset)',
        shooting: SHOOTING ? 'on' : 'off (WORLD_SHOOTING)',
        destroyed: state.destroyed.length,
      });
    }
    if (pathname.startsWith('/api/')) return await api(req, res, pathname, searchParams);
    if (req.method !== 'GET' && req.method !== 'HEAD') return send(res, 405, { error: 'method not allowed' }, undefined, { Allow: 'GET, HEAD' });
    return serveStatic(req, res, pathname);
  } catch (e) {
    if (e instanceof HttpError) {
      if (res.headersSent) return res.end();
      const headers = {};
      if (e.extra.allow) headers.Allow = e.extra.allow.join(', ');
      if (e.status === 401) headers['WWW-Authenticate'] = 'Bearer realm="world"';
      const { allow: _a, ...extra } = e.extra;
      return send(res, e.status, { ok: false, error: e.message, ...extra }, undefined, headers);
    }
    console.error(e);
    if (!res.headersSent) send(res, 500, { ok: false, error: 'internal error' });
  }
});

await ensureWorldFile();
await serialized(loadWorld);
await queueGc();
setInterval(queueGc, GC_INTERVAL_MS).unref();
watchWorld();
server.listen(PORT, HOST, () => {
  // The real port (PORT=0 picks a free one; the tests rely on this line).
  console.log(`world listening on http://${HOST}:${server.address().port} (world dir ${WORLD_DIR})`);
  console.log(`writes ${TOKEN ? 'enabled' : 'DISABLED (WORLD_TOKEN unset)'}; preview ${PREVIEW_URL || 'disabled (PREVIEW_URL unset)'}`);
});

for (const sig of ['SIGTERM', 'SIGINT']) {
  process.on(sig, () => {
    for (const res of clients) res.end();
    server.close(() => process.exit(0));
    setTimeout(() => process.exit(0), 2000).unref();
  });
}
