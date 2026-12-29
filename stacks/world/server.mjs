// World server — docs/world.md.
//
// Zero npm dependencies on purpose (node:http + node:fs only). It:
//   - serves the three.js client (public/) and the two vendored libraries
//     straight out of node_modules (/vendor/three, /vendor/rapier)
//   - owns the world documents: $WORLD_DIR/world.json (the world "main",
//     seeded from world.seed.json on first start) and one more per folder in
//     $WORLD_DIR/worlds/<id>/ (docs/world/worlds.md)
//   - signs phones in to the admin pages, public/admin/ (docs/world/admin.md)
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
// Every world but "main" is a folder in here: worlds/<id>/world.json, blobs/,
// graveyard.jsonl. "main" stays where the only world always was, straight in
// WORLD_DIR, so there is nothing to migrate and an older server still runs on
// this data directory (docs/world/worlds.md "On disk").
const WORLDS_DIR = path.join(WORLD_DIR, 'worlds');
const REMOVED_DIR = path.join(WORLDS_DIR, '.removed'); // deleted worlds, whole folders
const MAIN = 'main';
const WORLD_ID = /^[a-z0-9][a-z0-9_-]{0,39}$/; // no dots: ".removed" and temp folders are never worlds
const MAX_WORLDS = 30;
const SEED_FILE = path.join(HERE, 'world.seed.json');
// Writes need `Authorization: Bearer $WORLD_TOKEN`. Unset = writes disabled
// (reads stay open): a fresh deploy without .env can't be edited by anyone.
const TOKEN = process.env.WORLD_TOKEN || '';
// The headless renderer (preview/render.mjs). Unset = previews disabled.
const PREVIEW_URL = (process.env.PREVIEW_URL || '').replace(/\/+$/, '');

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

// One of these per world; almost every function below takes it as `w`.
//
// state.raw = the exact text last loaded or written. It is how the watcher
// tells a real change from an echo of our own write (see loadWorld).
//
// hp: name -> { hp, max, last (ms), destroying }. Memory only, on purpose: hits
// are a game, not data — a restart heals everything, and a hit never costs
// a disk write (see the hit handler).
//
// queue: one per world, for everything that reads-modifies-writes world.json
// or reloads it: API writes AND watcher reloads. Serializing both is what makes
// the self-write echo harmless — by the time the watcher's reload runs,
// state.raw already holds the text we wrote, so it is a no-op instead of a
// second bump.
//
// Each world has its OWN blobs directory although blobs are content-addressed
// and could be shared: a world is then one self-contained folder (copy it in,
// back it up), its blob GC only has to look at its own world.json, and an
// older server's GC can't delete another world's data.
function makeWorld(id, dir) {
  const w = {
    id,
    dir,
    file: path.join(dir, 'world.json'),
    graveyard: path.join(dir, 'graveyard.jsonl'),
    blobDir: path.join(dir, 'blobs'),
    state: { version: 0, world: null, assets: [], errors: [], destroyed: [], loadError: null, raw: null },
    hp: new Map(),
    queue: Promise.resolve(),
    clients: new Set(), // open SSE responses
    pinned: new Map(), // see pinBlob
    graves: null, // parsed graveyard index, see graveyardIndex
    watcher: null,
    gone: false, // deleted: queued work must not write into the moved folder
  };
  w.validateOpts = { blobs: (h) => getBlob(w, h) };
  w.specOpts = { ...w.validateOpts, geometry: false }; // the server needs counts and bounds, not vertex arrays
  return w;
}

const worlds = new Map(); // id -> world; "main" is always there and first
const main = makeWorld(MAIN, WORLD_DIR);
worlds.set(MAIN, main);

function serialized(w, fn) {
  const run = w.queue.then(fn);
  w.queue = run.catch(() => {});
  return run;
}

// Both queues at once, for a move between worlds. Always taken in id order,
// so two opposite moves can't each hold one and wait for the other. `fn` runs
// INSIDE the queues: it must use mutateNow, never mutateWorld.
function serializedPair(a, b, fn) {
  if (a === b) return serialized(a, fn);
  const [x, y] = a.id < b.id ? [a, b] : [b, a];
  return serialized(x, () => serialized(y, fn));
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

// Keyed by world AND hash: a blob another world has must not make a spec valid
// in a world whose own folder lacks it.
const blobCache = new Map(); // "<world id>/<hash>" -> { data, bytes }
let blobCacheBytes = 0;
const blobFile = (w, h) => path.join(w.blobDir, `${h}.json`);


function getBlob(w, hash) {
  if (typeof hash !== 'string' || !BLOB_HASH.test(hash)) return undefined;
  const key = `${w.id}/${hash}`;
  const hit = blobCache.get(key);
  if (hit) {
    blobCache.delete(key);
    blobCache.set(key, hit);
    return hit.data;
  }
  let data;
  let text;
  try {
    text = fs.readFileSync(blobFile(w, hash), 'utf8');
    data = JSON.parse(text);
  } catch {
    return undefined;
  }
  blobCache.set(key, { data, bytes: text.length });
  blobCacheBytes += text.length;
  for (const [k, e] of blobCache) {
    if (blobCacheBytes <= BLOB_CACHE_MAX || k === key) break;
    blobCache.delete(k);
    blobCacheBytes -= e.bytes;
  }
  return data;
}

function forgetBlob(w, hash) {
  const key = `${w.id}/${hash}`;
  const e = blobCache.get(key);
  if (e) blobCacheBytes -= e.bytes;
  blobCache.delete(key);
}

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
async function putBlob(w, obj) {
  const text = blobText(obj);
  const hash = crypto.createHash('sha256').update(text).digest('hex');
  const file = blobFile(w, hash);
  const bytes = Buffer.byteLength(text);
  try {
    const t = new Date();
    await fsp.utimes(file, t, t);
    return { hash, bytes, created: false };
  } catch {}
  await fsp.mkdir(w.blobDir, { recursive: true });
  const tmp = path.join(w.blobDir, `.${hash}.${process.pid}.tmp`);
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
// w.pinned: hash -> count
const pinBlob = (w, h) => w.pinned.set(h, (w.pinned.get(h) || 0) + 1);
function unpinBlobs(w, hashes) {
  for (const h of hashes) {
    const n = (w.pinned.get(h) || 1) - 1;
    if (n > 0) w.pinned.set(h, n);
    else w.pinned.delete(h);
  }
}

// Move every part's bulk data over BLOB_INLINE_MAX into a blob, so what goes
// into world.json is the small spec plus `blob` refs. Parts that already
// reference a blob are left alone. Returns a new spec. Every blob it writes
// is pinned and its hash pushed to `pins`: unpinBlobs(pins) after the write.
async function externalize(w, spec, pins = []) {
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
    pinBlob(w, hash);
    pins.push(hash);
    await putBlob(w, bulk);
    const rest = {};
    for (const [k, v] of Object.entries(p)) if (!(k in bulk)) rest[k] = v;
    rest.blob = hash;
    parts.push(rest);
  }
  return { ...spec, parts };
}

const inline = (w, spec) => inlineBlobs(spec, w.validateOpts);

// First start: "main" begins as the seed world.
async function ensureWorldFile() {
  const w = main;
  await fsp.mkdir(WORLD_DIR, { recursive: true });
  try {
    await fsp.access(w.file);
  } catch {
    await fsp.copyFile(SEED_FILE, w.file);
    console.log(`seeded ${w.file} from world.seed.json`);
  }
}

function applyWorld(w, world, raw) {
  const { assets, errors, destroyed } = resolveWorld(world, w.specOpts);
  w.state = { version: w.state.version + 1, world, assets, errors, destroyed, loadError: null, raw };
  // Damage only means something for assets that still stand: a deleted,
  // destroyed or renamed asset loses its HP entry (a restored one starts full).
  const standing = new Set(assets.map((a) => a.name));
  for (const name of w.hp.keys()) if (!standing.has(name)) w.hp.delete(name);
  console.log(`${w.id} v${w.state.version}: ${assets.length} assets, ${destroyed.length} destroyed, ${errors.length} errors`);
  for (const e of errors) console.log(`  ! ${e}`);
}

// Re-read world.json. Returns true when the world actually changed (version
// bumped, clients should reload). Identical text is a no-op, which absorbs
// fs.watch's duplicate events and the echo of our own atomic writes.
async function loadWorld(w) {
  let raw;
  let world;
  try {
    raw = await fsp.readFile(w.file, 'utf8');
    if (raw === w.state.raw) {
      w.state.loadError = null;
      return false;
    }
    world = JSON.parse(raw);
  } catch (e) {
    // Keep serving the last good world; a half-saved file shouldn't blank
    // everyone's screen. Clients see loadError in the HUD.
    w.state = { ...w.state, loadError: `world.json: ${e.message}` };
    console.error(w.state.loadError);
    return false;
  }
  applyWorld(w, world, raw);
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
async function writeWorld(w, world, events = []) {
  const raw = worldText(world);
  const tmp = path.join(w.dir, `.world.json.${process.pid}.tmp`);
  const fh = await fsp.open(tmp, 'w');
  try {
    await fh.writeFile(raw, 'utf8');
    await fh.sync();
  } finally {
    await fh.close();
  }
  await fsp.rename(tmp, w.file);
  applyWorld(w, world, raw);
  for (const [type, data] of events) emit(w, type, { ...data, version: w.state.version });
  broadcast(w);
}

// Read-modify-write under the queue. `mutate(world)` gets a deep copy of the
// file's current content and returns the response body (or throws).
//
// `mutate` may return {noWrite: true, ...} to answer without writing (a
// no-op that is only knowable after re-reading the file).
function mutateWorld(w, mutate, events = []) {
  return serialized(w, () => mutateNow(w, mutate, events));
}

// Re-read the file (a hand edit the watcher hasn't processed yet: it
// debounces) and refuse to go on when there is nothing safe to write over.
async function freshen(w) {
  if (w.gone) throw new HttpError(404, `no world "${w.id}"`);
  if (await loadWorld(w)) broadcast(w);
  if (w.state.loadError)
    throw new HttpError(409, `${w.state.loadError} — ${w === main ? '' : `worlds/${w.id}/`}world.json on the box does not parse; fix or restore it before writing through the API`);
}

// The body of mutateWorld, for callers that already hold the world's queue.
async function mutateNow(w, mutate, events = []) {
  await freshen(w);
  const world = structuredClone(w.state.world);
  if (!Array.isArray(world.assets)) world.assets = [];
  const result = mutate(world);
  if (result && result.noWrite) {
    delete result.noWrite;
    return { ok: true, ...result, version: w.state.version };
  }
  await writeWorld(w, world, events);
  return { ok: true, ...result, version: w.state.version };
}

function publicState(w) {
  return {
    id: w.id,
    version: w.state.version,
    world: w.state.world,
    errors: w.state.errors,
    loadError: w.state.loadError,
  };
}

// ---- live updates (SSE) ---------------------------------------------------

function emit(w, type, data) {
  const text = `event: ${type}\ndata: ${JSON.stringify(data)}\n\n`;
  for (const res of w.clients) res.write(text);
}

// "world" = the document changed; clients refetch and diff. Shooting adds
// "hit" ({name, hp, max, by}; never bumps the version) and "destroy"
// ({name, by, version}; sent just before the world event of that write).
function broadcast(w) {
  emit(w, 'world', { version: w.state.version });
}

// Watch the directory, not the file: editors and `mv`-style atomic writes
// (ours included) replace the inode, which a file watch silently stops
// following.
function watchWorld(w) {
  let timer = null;
  w.watcher = fs.watch(w.dir, (_evt, name) => {
    if (name && name !== 'world.json') return; // our temp files, editor swap files
    clearTimeout(timer);
    timer = setTimeout(() => {
      if (w.gone) return;
      serialized(w, () => loadWorld(w)).then((changed) => changed && broadcast(w), (e) => console.error(e));
    }, 150);
  });
  w.watcher.on('error', (e) => console.error(`watching ${w.dir}: ${e.message}`)); // e.g. the folder was moved away by hand
}

setInterval(() => {
  for (const w of worlds.values()) for (const res of w.clients) res.write(': keepalive\n\n');
}, 25000).unref();

// ---- API helpers ----------------------------------------------------------

const NAME = /^[a-z0-9_-]{1,40}$/;
// Round half away from zero, so a symmetric box reports a symmetric bbox
// (Math.round alone turns -0.75 into -0.7 but 0.75 into 0.8). `|| 0` drops -0.
const rnd = (v, f) => Math.sign(v) * Math.round(Math.abs(v) * f) / f || 0;
const r2 = (v) => rnd(v, 100);
const r1 = (v) => rnd(v, 10);
const landmarksOf = (w) => (w.state.world && w.state.world.landmarks) || {};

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

// The admin pages (public/admin/, docs/world/admin.md) can't hold the token
// safely in page script, so signing in trades it once for a cookie:
// "<expiry>.<hmac of it, keyed with WORLD_TOKEN>", HttpOnly. Nothing is stored
// on the server, and changing WORLD_TOKEN signs every device out.
const SESSION_COOKIE = 'world_session';
const SESSION_S = 180 * 86400;
const sessionMac = (exp) => crypto.createHmac('sha256', TOKEN).update(`world-session:${exp}`).digest('hex');

function sessionOk(req) {
  const m = new RegExp(`(?:^|;\\s*)${SESSION_COOKIE}=(\\d{1,12})\\.([0-9a-f]{64})(?:;|$)`).exec(req.headers.cookie || '');
  if (!TOKEN || !m || Number(m[1]) * 1000 < Date.now()) return false;
  return crypto.timingSafeEqual(Buffer.from(m[2], 'hex'), Buffer.from(sessionMac(m[1]), 'hex'));
}

function sessionCookie(req, value, maxAge) {
  // Behind `tailscale serve` the browser is on https although we see http.
  const secure = req.headers['x-forwarded-proto'] === 'https' ? '; Secure' : '';
  return `${SESSION_COOKIE}=${value}; Path=/; Max-Age=${maxAge}; HttpOnly; SameSite=Strict${secure}`;
}

// Wrong tokens across everyone: a minute's pause after 10. The token is meant
// to be 32 random bytes, so this only matters if someone picked a short one.
const badLogins = [];
function login(req, token) {
  if (!TOKEN) requireToken(req); // throws the "writes are disabled" 503
  const now = Date.now();
  while (badLogins.length && now - badLogins[0] > 60000) badLogins.shift();
  if (badLogins.length >= 10) throw new HttpError(429, 'too many wrong tokens; wait a minute');
  if (typeof token !== 'string' || !tokenOk(`Bearer ${token.trim()}`)) {
    badLogins.push(now);
    throw new HttpError(401, 'that is not the world token');
  }
  const exp = Math.floor(now / 1000) + SESSION_S;
  return sessionCookie(req, `${exp}.${sessionMac(exp)}`, SESSION_S);
}

// A bearer token (programs) or a session cookie (the admin pages). The cookie
// only counts together with the X-World-Admin header: other services on this
// host are the same site to a browser, so SameSite alone would let one of
// their pages post here. A page elsewhere can't add the header without a CORS
// preflight, which this server never answers.
function requireToken(req) {
  if (!TOKEN)
    throw new HttpError(503, 'writes are disabled: WORLD_TOKEN is not set on the server (put it in /opt/stacks/world/.env, then docker compose up -d — docs/world.md)');
  if (!req.headers.authorization && req.headers['x-world-admin'] && sessionOk(req)) return;
  if (!tokenOk(req.headers.authorization))
    throw new HttpError(401, 'missing or wrong bearer token: send "Authorization: Bearer <WORLD_TOKEN>"');
}

// Validate a spec as it would be stored. Returns {errors, resolved}.
function check(w, spec) {
  const errors = validateSpec(spec, landmarksOf(w), w.validateOpts);
  return { errors, resolved: errors.length ? null : resolveSpec(spec, landmarksOf(w), w.specOpts) };
}

// World-wide soft caps (WORLD_MAX): would the standing world, with `name`
// replaced by `resolved`, go over one? Assets already over stay; only a
// write that adds to an exceeded total is refused. Replacing an asset with
// one that is no bigger (moving it: same parts, new placement) adds
// nothing, so it passes even in a world that is over a cap.
function worldBudgetErrors(w, name, resolved) {
  const sum = { triangles: 0, instances: 0, drawn: 0 };
  let was = null;
  for (const a of w.state.assets) {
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
function checkWrite(w, spec) {
  const { errors, resolved } = check(w, spec);
  if (errors.length) throw invalid(errors);
  if (spec.destroyed) return resolved; // not built, so it uses no budget (removing must always work)
  const over = worldBudgetErrors(w, spec.name, resolved);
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
function describe(w) {
  const doc = w.state.world || {};
  const ext = { min: [Infinity, Infinity], max: [-Infinity, -Infinity] };
  const grow = (x0, z0, x1, z1) => {
    ext.min[0] = Math.min(ext.min[0], x0);
    ext.min[1] = Math.min(ext.min[1], z0);
    ext.max[0] = Math.max(ext.max[0], x1);
    ext.max[1] = Math.max(ext.max[1], z1);
  };
  const landmarks = Object.entries(doc.landmarks || {}).map(([name, lm]) => {
    const rad = lm.radius || 0;
    if (Array.isArray(lm.at)) grow(lm.at[0] - rad, lm.at[1] - rad, lm.at[0] + rad, lm.at[1] + rad);
    return { name, kind: lm.kind || null, at: lm.at, radius: lm.radius ?? null };
  });
  // created_by is a top-level spec field resolveSpec doesn't carry, so look
  // it up in the document (worldsmith uses it to tell its own builds apart).
  const by = new Map((doc.assets || []).filter((a) => a && a.created_by).map((a) => [a.name, a.created_by]));
  const assets = w.state.assets.map((a) => {
    const s = summarize(a);
    grow(s.bbox.min[0], s.bbox.min[2], s.bbox.max[0], s.bbox.max[2]);
    return { name: a.name, role: a.role, ...(by.has(a.name) ? { created_by: by.get(a.name) } : {}), ...s };
  });
  const fin = (v) => (Number.isFinite(v) ? r1(v) : 0);
  const totals = { triangles: 0, instances: 0, drawn_triangles: 0 };
  for (const a of w.state.assets) {
    totals.triangles += a.stats.triangles;
    totals.instances += a.stats.instances;
    totals.drawn_triangles += a.stats.drawn;
  }
  return {
    name: doc.name || null,
    version: w.state.version,
    axes: '+Y up, +Z front, +X right, metres; asset origin = footprint centre at ground level',
    spawn: doc.spawn || null,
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
    destroyed: w.state.destroyed.map((d) => ({ name: d.name, role: d.role, at: d.at, by: d.by })),
    invalid: w.state.errors, // assets in world.json that fail validation (skipped)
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
function hpOf(w, name, now) {
  // From the resolved asset: its volume already counts generated meshes and
  // instance copies (spec.js), and re-resolving on every hit would be waste.
  const resolved = w.state.assets.find((a) => a.name === name);
  const max = hpForVolume(resolved ? resolved.stats.volume : 0);
  let e = w.hp.get(name);
  if (e && !e.destroying && now - e.last >= HP_REGEN_MS) {
    w.hp.delete(name);
    e = null;
  }
  if (!e) return { hp: max, max, last: 0, destroying: false };
  e.max = max;
  e.hp = Math.min(e.hp, max);
  return e;
}

async function hit(w, name, req) {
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

  if (!w.state.world || !w.state.assets.some((a) => a.name === name)) {
    if (w.state.destroyed.some((d) => d.name === name)) throw new HttpError(410, `asset "${name}" is already destroyed`);
    throw new HttpError(404, `no standing asset "${name}"`);
  }
  const now = Date.now();
  const e = hpOf(w, name, now);
  if (e.destroying) throw new HttpError(410, `asset "${name}" is being destroyed`);
  const applied = takeTokens(client, Math.min(hits, MAX_HITS_PER_REQUEST), now);
  if (applied === 0) throw new HttpError(429, 'too many hits; slow down', { hp: e.hp, max: e.max });

  e.hp = Math.max(0, e.hp - applied);
  e.last = now;
  w.hp.set(name, e);
  emit(w, 'hit', { name, hp: e.hp, max: e.max, by: client });
  if (e.hp > 0) return { ok: true, name, applied, hp: e.hp, max: e.max, destroyed: false };

  // 0 HP: soft-delete through the normal serialized, atomic write path.
  e.destroying = true;
  try {
    const out = await mutateWorld(
      w,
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
async function restore(w, name) {
  // Graveyard copies carry their blobs inline (blob GC may have deleted the
  // files since); store the big parts as blobs again before the write.
  const entry = w.state.world && findAsset(w.state.world, name) < 0 ? graveyardEntry(w, name) : null;
  const grave = entry ? graveyardSpec(w, entry) : null;
  const pins = [];
  const fromGrave = grave ? await externalize(w, grave, pins) : null;
  const out = await mutateWorld(w, (world) => {
    const i = findAsset(world, name);
    let spec;
    if (i >= 0) {
      if (!world.assets[i].destroyed) return { noWrite: true, name, restored: false, note: 'not destroyed; HP reset to full' };
      spec = { ...world.assets[i] };
      delete spec.destroyed;
      const { errors } = check(w, spec);
      if (errors.length) throw invalid(errors);
      world.assets[i] = spec;
      return { name, restored: true, from: 'world' };
    }
    spec = fromGrave ? structuredClone(fromGrave) : graveyardFind(w, name);
    if (!spec) throw new HttpError(404, `no asset "${name}" in world.json or the graveyard`);
    delete spec.destroyed;
    const { errors } = check(w, spec);
    if (errors.length) throw invalid(errors);
    world.assets.push(spec);
    return { name, restored: true, from: 'graveyard' };
  }).finally(() => unpinBlobs(w, pins));
  w.hp.delete(name);
  if (entry && out.from === 'graveyard') await graveyardMark(w, entry, w.id);
  return out;
}

// ---- garbage collection ---------------------------------------------------
//
// Destroyed assets older than WORLD_GC_DAYS — or, while world.json is over
// WORLD_GC_MAX_BYTES, the oldest destroyed ones regardless of age — move to
// graveyard.jsonl: one JSON line per asset, append-only, never rewritten.
// The graveyard append is fsynced BEFORE world.json is replaced, so a crash
// in between leaves a duplicate in the archive, never a lost asset.

// The index holds everything but the specs: an archived spec carries its mesh
// data inline and can be a megabyte, so specs are read back one at a time.
//
// An entry that was brought back stays in the file; a mark line
// {"restored", "id", "to"} after it says so. `restored` is only bookkeeping
// for the removed list: POST /api/assets/:name/restore still finds the entry.
// Lines without a spec are skipped by older servers, so marks are harmless.
function graveyardIndex(w) {
  let st;
  try {
    st = fs.statSync(w.graveyard);
  } catch {
    return []; // no graveyard yet (or deleted by hand to clear it)
  }
  const stamp = `${st.size}/${st.mtimeMs}`;
  if (w.graves && w.graves.stamp === stamp) return w.graves.list;
  const buf = fs.readFileSync(w.graveyard);
  const list = [];
  const byId = new Map();
  const back = new Map(); // "<name>|<destroyed.at>" -> world id it went to
  // The same removal can be in the file twice (crash between the archive and
  // the world.json write), so marks count for the removal, not for the line.
  const removal = (e) => `${e.name}|${e.destroyed ? e.destroyed.at : e.id}`;
  for (let start = 0; start < buf.length; ) {
    let end = buf.indexOf(10, start);
    if (end < 0) end = buf.length;
    const line = buf.subarray(start, end);
    try {
      const j = JSON.parse(line.toString('utf8'));
      if (j && j.spec && typeof j.spec.name === 'string') {
        const { name, role, created_by, destroyed } = j.spec;
        const id = crypto.createHash('sha1').update(line).digest('hex').slice(0, 16);
        const e = { id, name, role: role || null, created_by: created_by || null, destroyed: destroyed || null, archived: j.archived, reason: j.reason, start, bytes: line.length };
        list.push(e);
        byId.set(id, e);
      } else if (j && j.restored && byId.has(j.id)) back.set(removal(byId.get(j.id)), j.to || w.id);
    } catch {} // a torn last line (crash mid-append) is skipped, not fatal
    start = end + 1;
  }
  for (const e of list) {
    e.removal = removal(e);
    e.restored = back.get(e.removal) || null;
  }
  w.graves = { stamp, list };
  return list;
}

function graveyardSpec(w, entry) {
  try {
    const buf = Buffer.alloc(entry.bytes);
    const fd = fs.openSync(w.graveyard, 'r');
    try {
      fs.readSync(fd, buf, 0, entry.bytes, entry.start);
    } finally {
      fs.closeSync(fd);
    }
    return JSON.parse(buf.toString('utf8')).spec;
  } catch {
    return null;
  }
}

const graveyardEntry = (w, name) => graveyardIndex(w).findLast((e) => e.name === name) || null;
function graveyardFind(w, name) {
  const e = graveyardEntry(w, name);
  return e && graveyardSpec(w, e);
}

// Append whole lines, fsynced. A torn last line gets its newline first, or it
// would swallow the line that follows it.
async function graveyardAppend(w, text) {
  const fh = await fsp.open(w.graveyard, 'a+');
  try {
    const { size } = await fh.stat();
    if (size) {
      const last = Buffer.alloc(1);
      await fh.read(last, 0, 1, size - 1);
      if (last[0] !== 10) text = `\n${text}`;
    }
    await fh.writeFile(text, 'utf8');
    await fh.sync();
  } finally {
    await fh.close();
  }
}

const graveyardMark = (w, entry, to) => graveyardAppend(w, JSON.stringify({ restored: new Date().toISOString(), id: entry.id, to }) + '\n');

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

async function runGc() {
  for (const w of [...worlds.values()]) {
    try {
      await serialized(w, async () => {
        if (w.gone) return;
        if (await loadWorld(w)) broadcast(w);
        if (w.state.loadError || !w.state.world || !Array.isArray(w.state.world.assets)) return;
        await gcAssets(w);
        await gcBlobs(w);
      });
    } catch (e) {
      console.error(`gc of ${w.id} failed:`, e); // the other worlds still get theirs
    }
  }
}

async function gcAssets(w) {
  const world = structuredClone(w.state.world);
  const out = gcPlan(world, Date.now());
  if (!out.size) return 0;
  const archived = new Date().toISOString();
  // Archived specs carry their blob data inline: the graveyard is a
  // self-contained archive, and blob GC never has to look into it.
  const lines = [...out].map(([i, reason]) => JSON.stringify({ archived, reason, spec: inline(w, world.assets[i]) }) + '\n').join('');
  await graveyardAppend(w, lines);
  world.assets = world.assets.filter((_, i) => !out.has(i));
  await writeWorld(w, world);
  console.log(`gc: ${w.id}: ${out.size} destroyed asset(s) -> graveyard.jsonl`);
  return out.size;
}

// Blobs nothing in world.json references (destroyed assets count: they can
// still be restored in place), older than WORLD_BLOB_GRACE_S so a blob
// uploaded for an asset that hasn't been written yet survives. Also stray
// temp files from a crash mid-write. Runs inside the GC's serialized slot.
async function gcBlobs(w) {
  let names;
  try {
    names = await fsp.readdir(w.blobDir);
  } catch {
    return 0; // no blobs dir yet
  }
  const used = new Set(w.state.world.assets.flatMap((a) => blobRefs(a)));
  const now = Date.now();
  let n = 0;
  for (const f of names) {
    const m = /^([0-9a-f]{64})\.json$/.exec(f);
    if (m && (used.has(m[1]) || w.pinned.has(m[1]))) continue;
    if (!m && !f.endsWith('.tmp')) continue;
    const file = path.join(w.blobDir, f);
    try {
      const st = await fsp.stat(file);
      if (now - st.mtimeMs < BLOB_GRACE_MS) continue;
      await fsp.unlink(file);
      if (m) forgetBlob(w, m[1]);
      n++;
    } catch {}
  }
  if (n) console.log(`gc: ${w.id}: ${n} unreferenced blob file(s) removed`);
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

// ---- removed assets and moving between worlds -------------------------------
// docs/world/worlds.md

// Everything that was removed from a world and not brought back: destroyed
// assets still in world.json, then the graveyard. Newest first.
function removedList(w) {
  const all = ((w.state.world && w.state.world.assets) || []).filter((a) => a && typeof a === 'object');
  const names = new Set(all.map((a) => a.name)); // destroyed ones hold their name too
  const out = [];
  const seen = new Set();
  for (const a of all) {
    if (!a.destroyed) continue;
    seen.add(`${a.name}|${a.destroyed.at}`);
    out.push({ where: 'world', name: a.name, role: a.role || null, created_by: a.created_by || null, at: a.destroyed.at, by: a.destroyed.by || null, name_taken: false });
  }
  for (const e of [...graveyardIndex(w)].reverse()) {
    if (e.restored || seen.has(e.removal)) continue;
    seen.add(e.removal);
    out.push({
      where: 'graveyard', id: e.id, name: e.name, role: e.role, created_by: e.created_by,
      at: e.destroyed ? e.destroyed.at : e.archived, by: (e.destroyed && e.destroyed.by) || null, name_taken: names.has(e.name),
    });
  }
  return out.sort((a, b) => (Date.parse(b.at) || 0) - (Date.parse(a.at) || 0));
}

// Soft removal without shooting: the asset stays in world.json, restorable,
// and goes to the graveyard later like any destroyed one.
async function softRemove(w, name) {
  const out = await mutateWorld(w, (world) => {
    const i = findAsset(world, name);
    if (i < 0) throw new HttpError(404, `no asset "${name}"`);
    if (world.assets[i].destroyed) return { noWrite: true, name, removed: false, note: 'already removed' };
    world.assets[i].destroyed = { at: new Date().toISOString(), by: 'admin' };
    return { name, removed: true };
  });
  queueGc();
  return out;
}

function freeName(world, name) {
  for (let n = 2; ; n++) {
    const tail = `_${n}`;
    const s = name.slice(0, 40 - tail.length) + tail;
    if (findAsset(world, s) < 0) return s;
  }
}

// The same spot as `placement` in world `w`, without a landmark. A landmark
// that is gone from `w` as well leaves only the offset.
function absolutePlacement(w, placement) {
  const lm = landmarksOf(w);
  const known = placement.near === undefined || Object.hasOwn(lm, placement.near);
  const p = known ? placement : { at: [0, 0], offset: placement.offset };
  const [x, y, z] = resolveSpec({ placement: p, parts: [{ id: 'o', shape: 'box', size: [1, 1, 1] }] }, lm).origin;
  const fit = (v) => Math.max(-LIMITS.world, Math.min(LIMITS.world, rnd(v, 1000)));
  return {
    at: [fit(x), fit(z)],
    ...(y ? { offset: [0, rnd(y, 1000), 0] } : {}),
    ...(placement.rotate_y !== undefined ? { rotate_y: placement.rotate_y } : {}),
  };
}

const TRANSFER_KEYS = ['to', 'mode', 'as', 'placement', 'auto', 'dry_run'];

// Move or copy one asset: standing, destroyed or archived (`pick` = {name} or
// {grave: id}), to another world or the same one (= rename, duplicate or
// restore). It always arrives standing.
//
// Two things can be in the way: the name is taken there, or the landmark it
// stands near doesn't exist there. Without `auto` that is a 409 listing the
// problems, each with a ready suggestion; with `auto` the suggestions are used.
//
// The target is written before the source is changed, both inside both
// queues: a crash in between leaves the asset in two worlds, never in none.
async function transfer(src, pick, body) {
  const bad = Object.keys(body).filter((k) => !TRANSFER_KEYS.includes(k));
  if (bad.length) throw new HttpError(400, `unknown field ${bad.join(', ')} (known: ${TRANSFER_KEYS.join(', ')})`);
  const { to = src.id, mode = 'move', as, placement, auto = false, dry_run = false } = body;
  if (!['move', 'copy'].includes(mode)) throw new HttpError(400, 'mode must be "move" or "copy"');
  if (as !== undefined && (typeof as !== 'string' || !NAME.test(as))) throw new HttpError(400, 'as (the new name): lowercase letters/digits/_/- only, max 40 chars');
  if (placement !== undefined && (!placement || typeof placement !== 'object' || Array.isArray(placement))) throw new HttpError(400, 'placement must be an object like {"at": [x, z]} or {"near": "<landmark>"}');
  const dst = await findWorld(to);

  const pins = [];
  return serializedPair(src, dst, async () => {
    await freshen(src);
    await freshen(dst);
    let entry = null;
    let index = -1;
    let found;
    if (pick.grave) {
      entry = graveyardIndex(src).find((e) => e.id === pick.grave) || null;
      found = entry && graveyardSpec(src, entry);
      if (!found) throw new HttpError(404, `no graveyard entry "${pick.grave}" in world "${src.id}"`);
    } else {
      index = findAsset(src.state.world, pick.name);
      if (index < 0) throw new HttpError(404, `no asset "${pick.name}" in world "${src.id}"`);
      found = inline(src, src.state.world.assets[index]);
    }
    let spec = structuredClone(found);
    delete spec.destroyed;

    const inPlace = src === dst && mode === 'move' && !pick.grave; // rename, or restore where it was
    const problems = [];
    spec.name = as ?? spec.name;
    const holder = findAsset(dst.state.world, spec.name);
    if (holder >= 0 && !(inPlace && holder === index)) {
      const suggestion = freeName(dst.state.world, spec.name);
      problems.push({ kind: 'name_taken', name: spec.name, suggestion: { as: suggestion } });
      if (auto) spec.name = suggestion;
    }
    if (placement !== undefined) spec.placement = placement;
    const near = spec.placement && spec.placement.near;
    if (near !== undefined && !Object.hasOwn(landmarksOf(dst), near)) {
      // A placement given in the request is meant for the target world, so
      // there is no position in the source world to fall back to.
      const suggestion = absolutePlacement(placement === undefined ? src : dst, spec.placement);
      problems.push({ kind: 'missing_landmark', landmark: near, have: Object.keys(landmarksOf(dst)), suggestion: { placement: suggestion } });
      if (auto) spec.placement = suggestion;
    }
    const plan = { name: spec.name, from: src.id, to: dst.id, mode, placement: spec.placement, problems };
    if (dry_run) return { ok: true, dry_run: true, ...plan };
    if (problems.length && !auto) {
      const said = problems.map((p) => (p.kind === 'name_taken' ? `the name "${p.name}" is taken` : `there is no landmark "${p.landmark}"`));
      throw new HttpError(409, `in world "${dst.id}" ${said.join(' and ')}: send "as" / "placement", or "auto": true to use the suggestions`, { problems });
    }

    // Meshes travel inline and become blobs of the target world. In place the
    // stored form is kept: its blobs are already there.
    if (inPlace) spec = { ...spec, parts: structuredClone(src.state.world.assets[index].parts) };
    else {
      const { errors } = check(dst, spec);
      if (errors.length) throw invalid(errors);
      spec = await externalize(dst, spec, pins);
    }
    // Restoring and renaming are not new load; everything else has to fit.
    const restoring = src === dst && mode === 'move';
    const out = await mutateNow(dst, (world) => {
      if (restoring) {
        const { errors } = check(dst, spec);
        if (errors.length) throw invalid(errors);
      } else checkWrite(dst, spec);
      if (inPlace) world.assets[index] = spec;
      else world.assets.push(spec);
      return {};
    });
    dst.hp.delete(spec.name);
    if (mode === 'move' && !inPlace) {
      if (entry) await graveyardMark(src, entry, dst.id);
      else
        await mutateNow(src, (world) => {
          const i = findAsset(world, pick.name);
          if (i < 0) return { noWrite: true };
          world.assets.splice(i, 1);
          return {};
        });
    }
    return { ok: true, ...plan, version: out.version };
  }).finally(() => unpinBlobs(dst, pins));
}

// ---- worlds -----------------------------------------------------------------

// Creating, deleting and discovering worlds, one at a time.
let worldsQueue = Promise.resolve();
function worldsSerialized(fn) {
  const run = worldsQueue.then(fn);
  worldsQueue = run.catch(() => {});
  return run;
}

async function openWorld(id) {
  const w = makeWorld(id, path.join(WORLDS_DIR, id));
  worlds.set(id, w);
  await serialized(w, () => loadWorld(w));
  watchWorld(w);
  return w;
}

// Pick up world folders put there by hand (an archive copied in over ssh).
function scanWorlds() {
  return worldsSerialized(async () => {
    const dirs = await fsp.readdir(WORLDS_DIR, { withFileTypes: true }).catch(() => []);
    for (const d of dirs.sort((a, b) => (a.name < b.name ? -1 : 1))) {
      if (!d.isDirectory() || !WORLD_ID.test(d.name) || worlds.has(d.name)) continue;
      if (!fs.existsSync(path.join(WORLDS_DIR, d.name, 'world.json'))) continue; // still being copied
      try {
        await openWorld(d.name);
      } catch (e) {
        console.error(`world ${d.name}: ${e.message}`);
      }
    }
  });
}

async function findWorld(id) {
  if (typeof id === 'string' && !worlds.has(id) && WORLD_ID.test(id)) await scanWorlds();
  const w = typeof id === 'string' ? worlds.get(id) : null;
  if (!w || w.gone) throw new HttpError(404, `no world ${JSON.stringify(id)} (GET /api/worlds lists them)`);
  return w;
}

function worldInfo(w) {
  const all = (w.state.world && w.state.world.assets) || [];
  return {
    id: w.id,
    name: (w.state.world && typeof w.state.world.name === 'string' && w.state.world.name) || w.id,
    default: w === main, // what URLs without a world mean
    version: w.state.version,
    assets: all.filter((a) => a && !a.destroyed).length,
    removed: removedList(w).length,
    invalid: w.state.errors.length,
    landmarks: Object.keys(landmarksOf(w)),
    loadError: w.state.loadError,
  };
}

function worldName(v) {
  const name = typeof v === 'string' ? v.trim() : '';
  if (!name || name.length > 60 || /[\u0000-\u001f]/.test(name)) throw new HttpError(400, 'name: 1 to 60 characters');
  return name;
}

// POST /api/worlds {name, id?, like?}. `like` = a world to take the ground
// from: every top-level field (landmarks, spawn, scene settings, ...) except
// the assets. Without it the world is an empty field.
async function createWorld(body) {
  const name = worldName(body.name);
  const like = body.like === undefined || body.like === null ? null : await findWorld(body.like);
  if (like && !like.state.world) throw new HttpError(409, `world "${like.id}" does not load: ${like.state.loadError}`);
  if (body.id !== undefined && (typeof body.id !== 'string' || !WORLD_ID.test(body.id)))
    throw new HttpError(400, 'id: lowercase letters/digits/_/-, starting with a letter or digit, max 40 chars');
  await scanWorlds(); // so a folder put there by hand counts as taken
  return worldsSerialized(async () => {
    if (worlds.size >= MAX_WORLDS) throw new HttpError(409, `there are already ${worlds.size} worlds (max ${MAX_WORLDS})`);
    const taken = (id) => worlds.has(id) || fs.existsSync(path.join(WORLDS_DIR, id));
    let id = body.id;
    if (id !== undefined) {
      if (taken(id)) throw new HttpError(409, `world "${id}" already exists`);
    } else {
      const base = name.normalize('NFKD').toLowerCase().replace(/[̀-ͯ]/g, '').replace(/[^a-z0-9]+/g, '-').replace(/^-+|-+$/g, '').slice(0, 36).replace(/-+$/, '') || 'world';
      id = base;
      for (let n = 2; taken(id); n++) id = `${base}-${n}`;
    }
    const { assets: _drop, ...ground } = like ? structuredClone(like.state.world) : { spawn: { at: [0, 2, 14], yaw: 0 }, landmarks: {} };
    // Built under a name that is never a world, then renamed: a scan or a
    // crash can't see half of it.
    const tmp = path.join(WORLDS_DIR, `.new-${id}`);
    await fsp.rm(tmp, { recursive: true, force: true });
    await fsp.mkdir(tmp, { recursive: true });
    await fsp.writeFile(path.join(tmp, 'world.json'), worldText({ ...ground, name, assets: [] }));
    await fsp.rename(tmp, path.join(WORLDS_DIR, id));
    return worldInfo(await openWorld(id));
  });
}

// DELETE /api/worlds/:id moves the folder to worlds/.removed/; nothing is
// erased, and moving it back brings the world back.
async function removeWorld(w) {
  if (w === main) throw new HttpError(400, `"${MAIN}" is the default world and can't be removed`);
  return worldsSerialized(() =>
    serialized(w, async () => {
      if (w.gone) throw new HttpError(404, `no world "${w.id}"`);
      w.gone = true;
      if (w.watcher) w.watcher.close();
      const kept = `${w.id}-${new Date().toISOString().replace(/[:.]/g, '-')}`;
      try {
        await fsp.mkdir(REMOVED_DIR, { recursive: true });
        await fsp.rename(w.dir, path.join(REMOVED_DIR, kept));
      } catch (e) {
        w.gone = false;
        watchWorld(w);
        throw e;
      }
      for (const res of w.clients) res.end();
      worlds.delete(w.id);
      console.log(`world ${w.id} removed -> worlds/.removed/${kept}`);
      return { ok: true, id: w.id, kept: `worlds/.removed/${kept}` };
    }),
  );
}

// ---- previews -------------------------------------------------------------

// In-memory cache: the same spec at the same size renders the same PNG. Keyed
// by content, so an edited asset never serves a stale thumbnail. Big enough
// for the admin gallery: a 384 px thumbnail is roughly 50 KB.
const previewCache = new Map(); // key -> { png, info }
const PREVIEW_CACHE_MAX = 24 * 1024 * 1024;
let previewCacheBytes = 0;
const rendering = new Map(); // key -> promise: two phones asking for one picture cost one render
// Part of every preview ETag: a restart may be a deploy that draws differently.
const BOOT = crypto.randomBytes(4).toString('hex');

// What a thumbnail depends on: everything in the stored spec (blob refs are
// content hashes) except where it stands.
function previewKey(spec, size) {
  const { placement: _p, destroyed: _d, ...rest } = spec;
  return crypto.createHash('sha1').update(JSON.stringify([rest, size])).digest('hex');
}

// GET of a stored picture: 304 when the browser already has it. `load` gives
// the spec with its data inline (the renderer page has no blob store).
async function sendPreview(req, res, key, size, load) {
  const headers = { 'Cache-Control': 'no-cache', ETag: `"${BOOT}-${key}"` };
  if (PREVIEW_URL && req.headers['if-none-match'] === headers.ETag) {
    res.writeHead(304, headers);
    return res.end();
  }
  const { png, info } = await renderPreview(key, size, load);
  return send(res, 200, png, 'image/png', { ...headers, 'X-Preview-Info': info });
}

async function renderPreview(key, size, load) {
  if (!PREVIEW_URL)
    throw new HttpError(503, 'previews are disabled: PREVIEW_URL is not set (the world-preview service — docs/world.md "Preview thumbnails")');
  const hit = previewCache.get(key);
  if (hit) {
    previewCache.delete(key); // re-insert = most recently used
    previewCache.set(key, hit);
    return hit;
  }
  if (!rendering.has(key)) rendering.set(key, renderFresh(key, size, load()).finally(() => rendering.delete(key)));
  return rendering.get(key);
}

async function renderFresh(key, size, spec) {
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
  previewCacheBytes += out.png.length;
  for (const [k, e] of previewCache) {
    if (previewCacheBytes <= PREVIEW_CACHE_MAX || k === key) break;
    previewCache.delete(k);
    previewCacheBytes -= e.png.length;
  }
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
async function prepare(w, spec, pins) {
  return check(w, spec).errors.length ? spec : externalize(w, spec, pins);
}

// /api/worlds... manages worlds; /api/worlds/<id>/<route> is /api/<route> of
// that world, for every route in api(); /api/<route> alone means "main".
async function route(req, res, pathname, searchParams) {
  if (pathname === '/api/session') {
    // GET: is this browser signed in? POST {token}: sign in. DELETE: sign out.
    allow(req, ['GET', 'POST', 'DELETE']);
    if (req.method === 'POST') {
      const { token } = await readJson(req);
      return send(res, 200, { ok: true, signed_in: true }, undefined, { 'Set-Cookie': login(req, token) });
    }
    if (req.method === 'DELETE') return send(res, 200, { ok: true, signed_in: false }, undefined, { 'Set-Cookie': sessionCookie(req, '', 0) });
    return send(res, 200, { signed_in: sessionOk(req), writes: !!TOKEN });
  }

  if (pathname === '/api/worlds') {
    allow(req, ['GET', 'POST']);
    if (req.method !== 'POST') {
      await scanWorlds();
      return send(res, 200, { default: MAIN, worlds: [...worlds.values()].map(worldInfo) });
    }
    requireToken(req);
    return send(res, 201, { ok: true, world: await createWorld(await readJson(req)) });
  }
  const m = /^\/api\/worlds\/([^/]+)(\/.+)?$/.exec(pathname);
  if (!m) return api(main, req, res, pathname, searchParams);
  const w = await findWorld(decodeURIComponent(m[1]));
  if (m[2]) return api(w, req, res, `/api${m[2]}`, searchParams);

  allow(req, ['GET', 'PATCH', 'DELETE']);
  if (req.method === 'GET' || req.method === 'HEAD') return send(res, 200, worldInfo(w));
  requireToken(req);
  if (req.method === 'DELETE') return send(res, 200, await removeWorld(w));
  // Only the display name: the id is the folder and part of people's URLs.
  const body = await readJson(req);
  const other = Object.keys(body).filter((k) => k !== 'name');
  if (other.length) throw new HttpError(400, `only "name" can be changed here (not ${other.join(', ')})`);
  const name = worldName(body.name);
  await mutateWorld(w, (world) => {
    world.name = name;
    return {};
  });
  return send(res, 200, { ok: true, world: worldInfo(w) });
}

async function api(w, req, res, pathname, searchParams) {
  let m;
  if (pathname === '/api/world') {
    allow(req, ['GET']);
    return send(res, 200, publicState(w));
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
    res.write(`event: world\ndata: ${JSON.stringify({ version: w.state.version })}\n\n`);
    w.clients.add(res);
    req.on('close', () => w.clients.delete(res));
    return;
  }

  if (pathname === '/api/describe') {
    allow(req, ['GET']);
    return send(res, 200, describe(w));
  }

  if (pathname === '/api/validate') {
    allow(req, ['POST']);
    const spec = await readJson(req);
    const { errors, resolved } = check(w, spec);
    const exists = !!(w.state.world && findAsset(w.state.world, spec.name) >= 0);
    return send(res, 200, { ok: errors.length === 0, errors, exists, summary: resolved ? summarize(resolved) : null });
  }

  if (pathname === '/api/assets') {
    allow(req, ['GET', 'POST']);
    if (req.method !== 'POST') {
      // `assets` = everything in world.json that isn't destroyed (including
      // ones that fail validation); `destroyed` = soft-deleted, restorable.
      const all = (w.state.world && w.state.world.assets) || [];
      return send(res, 200, {
        version: w.state.version,
        assets: all.filter((a) => !(a && a.destroyed)).map((a) => a && a.name),
        destroyed: all.filter((a) => a && a.destroyed).map((a) => a.name),
      });
    }
    requireToken(req);
    const pins = [];
    const spec = await prepare(w, await readJson(req), pins);
    const out = await mutateWorld(w, (world) => {
      const j = typeof spec.name === 'string' ? findAsset(world, spec.name) : -1;
      if (j >= 0 && world.assets[j] && world.assets[j].destroyed)
        throw new HttpError(409, `asset "${spec.name}" exists but is destroyed: POST /api/assets/${spec.name}/restore, PUT a new spec over it, or DELETE it first`);
      if (j >= 0)
        throw new HttpError(409, `asset "${spec.name}" already exists: PUT /api/assets/${spec.name} to replace it, or pick another name`);
      const resolved = checkWrite(w, spec);
      world.assets.push(spec);
      return { name: spec.name, summary: summarize(resolved) };
    }).finally(() => unpinBlobs(w, pins));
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
    const out = await putBlob(w, obj);
    return send(res, out.created ? 201 : 200, { ok: true, ...out, use: `"blob": "${out.hash}" on a part` });
  }

  m = /^\/api\/blobs\/([^/]+)$/.exec(pathname);
  if (m) {
    allow(req, ['GET']);
    const hash = m[1];
    if (!BLOB_HASH.test(hash)) throw new HttpError(400, 'blob id is a 64-character lowercase sha256 hex string');
    const file = blobFile(w, hash);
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
    const all = graveyardIndex(w);
    const entries = all
      .slice(-100)
      .reverse()
      .map((e) => ({ id: e.id, name: e.name, destroyed: e.destroyed, archived: e.archived, reason: e.reason, ...(e.restored ? { restored_to: e.restored } : {}) }));
    return send(res, 200, { total: all.length, entries });
  }

  if (pathname === '/api/removed') {
    allow(req, ['GET']);
    return send(res, 200, { version: w.state.version, removed: removedList(w) });
  }

  m = /^\/api\/graveyard\/([0-9a-f]{16})\/transfer$/.exec(pathname);
  if (m) {
    allow(req, ['POST']);
    const body = await readJson(req);
    if (body.dry_run !== true) requireToken(req); // a dry run only reads, like /api/validate
    return send(res, 200, await transfer(w, { grave: m[1] }, body));
  }

  m = /^\/api\/assets\/([^/]+)\/(hit|restore|remove|transfer)$/.exec(pathname);
  if (m) {
    const name = decodeURIComponent(m[1]);
    allow(req, ['POST']);
    if (!NAME.test(name)) throw new HttpError(400, 'asset name: lowercase letters/digits/_/- only, max 40 chars');
    if (m[2] === 'hit') return send(res, 200, await hit(w, name, req));
    const body = m[2] === 'transfer' ? await readJson(req) : {};
    if (body.dry_run !== true) requireToken(req); // a dry run only reads, like /api/validate
    if (m[2] === 'remove') return send(res, 200, await softRemove(w, name));
    if (m[2] === 'transfer') return send(res, 200, await transfer(w, { name }, body));
    return send(res, 200, await restore(w, name));
  }

  m = /^\/api\/assets\/([^/]+)$/.exec(pathname);
  if (m) {
    const name = decodeURIComponent(m[1]);
    allow(req, ['GET', 'PUT', 'DELETE']);
    if (!NAME.test(name)) throw new HttpError(400, 'asset name: lowercase letters/digits/_/- only, max 40 chars');

    if (req.method === 'GET' || req.method === 'HEAD') {
      const i = w.state.world ? findAsset(w.state.world, name) : -1;
      if (i < 0) {
        if (graveyardFind(w, name))
          throw new HttpError(404, `asset "${name}" was destroyed and archived to the graveyard: POST /api/assets/${name}/restore brings it back`);
        throw new HttpError(404, `no asset "${name}" (GET /api/describe lists them)`);
      }
      const spec = w.state.world.assets[i];
      const { errors, resolved } = check(w, spec);
      const extra = {};
      if (spec && spec.destroyed) extra.destroyed = spec.destroyed;
      else if (resolved && w.hp.has(name)) {
        const e = hpOf(w, name, Date.now());
        extra.hp = { hp: e.hp, max: e.max };
      }
      // ?inline=1: blob refs replaced by their data (to edit and PUT back,
      // or to read the geometry); the stored form keeps the refs.
      const shown = searchParams.get('inline') ? inline(w, spec) : spec;
      return send(res, 200, { ok: true, spec: shown, errors, summary: resolved ? summarize(resolved) : null, ...extra, version: w.state.version });
    }

    requireToken(req);
    if (req.method === 'DELETE') {
      const out = await mutateWorld(w, (world) => {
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
    const spec = await prepare(w, body, pins);
    const out = await mutateWorld(w, (world) => {
      const i = findAsset(world, name);
      if (i < 0) throw new HttpError(404, `no asset "${name}": POST /api/assets to create it`);
      const resolved = checkWrite(w, spec);
      world.assets[i] = spec;
      return { name, summary: summarize(resolved) };
    }).finally(() => unpinBlobs(w, pins));
    return send(res, 200, out);
  }

  if (pathname === '/api/preview') {
    // Arbitrary input -> a Chromium render: costs real CPU, so token only.
    // Previews of STORED assets (below) are open and cached.
    allow(req, ['POST']);
    requireToken(req);
    const spec = await readJson(req);
    const { errors } = check(w, spec);
    if (errors.length) throw invalid(errors);
    const size = previewSize(searchParams);
    const { png, info } = await renderPreview(previewKey(spec, size), size, () => inline(w, spec));
    return send(res, 200, png, 'image/png', { 'X-Preview-Info': info });
  }

  // A picture of an archived asset. Its landmark may be long gone, and a
  // thumbnail doesn't show placement anyway.
  m = /^\/api\/graveyard\/([0-9a-f]{16})\/preview$/.exec(pathname);
  if (m) {
    allow(req, ['GET']);
    const entry = graveyardIndex(w).find((e) => e.id === m[1]);
    if (!entry) throw new HttpError(404, `no graveyard entry "${m[1]}" in world "${w.id}"`);
    const size = previewSize(searchParams);
    return sendPreview(req, res, `${entry.id}-${size}`, size, () => {
      const spec = { ...graveyardSpec(w, entry), placement: { at: [0, 0] } };
      delete spec.destroyed;
      const { errors } = check(w, spec);
      if (errors.length) throw invalid(errors);
      return spec;
    });
  }

  m =/^\/api\/preview\/([^/]+)$/.exec(pathname);
  if (m) {
    allow(req, ['GET']);
    const name = decodeURIComponent(m[1]);
    const i = w.state.world ? findAsset(w.state.world, name) : -1;
    if (i < 0) throw new HttpError(404, `no asset "${name}"`);
    // Placement isn't shown, so a lost landmark doesn't cost the picture.
    const spec = { ...w.state.world.assets[i], placement: { at: [0, 0] } };
    const { errors } = check(w, spec);
    if (errors.length) throw invalid(errors);
    const size = previewSize(searchParams);
    return sendPreview(req, res, previewKey(spec, size), size, () => inline(w, spec));
  }

  throw new HttpError(404, `no such API route: ${req.method} ${pathname}`);
}

const server = http.createServer(async (req, res) => {
  const { pathname, searchParams } = new URL(req.url, 'http://x');
  try {
    if (pathname === '/healthz') {
      return send(res, main.state.world ? 200 : 503, {
        ok: !!main.state.world,
        version: main.state.version,
        assets: main.state.assets.length,
        errors: main.state.errors.length,
        clients: [...worlds.values()].reduce((n, w) => n + w.clients.size, 0),
        worlds: worlds.size,
        writes: TOKEN ? 'enabled' : 'disabled (WORLD_TOKEN unset)',
        preview: PREVIEW_URL || 'disabled (PREVIEW_URL unset)',
        shooting: SHOOTING ? 'on' : 'off (WORLD_SHOOTING)',
        destroyed: main.state.destroyed.length,
      });
    }
    if (pathname.startsWith('/api/')) return await route(req, res, pathname, searchParams);
    if (req.method !== 'GET' && req.method !== 'HEAD') return send(res, 405, { error: 'method not allowed' }, undefined, { Allow: 'GET, HEAD' });
    if (pathname === '/admin') {
      res.writeHead(302, { Location: `/admin/${new URL(req.url, 'http://x').search}` });
      return res.end();
    }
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
await serialized(main, () => loadWorld(main));
await scanWorlds();
await queueGc();
setInterval(queueGc, GC_INTERVAL_MS).unref();
watchWorld(main);
server.listen(PORT, HOST, () => {
  // The real port (PORT=0 picks a free one; the tests rely on this line).
  console.log(`world listening on http://${HOST}:${server.address().port} (world dir ${WORLD_DIR})`);
  console.log(`writes ${TOKEN ? 'enabled' : 'DISABLED (WORLD_TOKEN unset)'}; preview ${PREVIEW_URL || 'disabled (PREVIEW_URL unset)'}`);
});

for (const sig of ['SIGTERM', 'SIGINT']) {
  process.on(sig, () => {
    for (const w of worlds.values()) for (const res of w.clients) res.end();
    server.close(() => process.exit(0));
    setTimeout(() => process.exit(0), 2000).unref();
  });
}
