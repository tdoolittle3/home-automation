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
import { resolveWorld, validateSpec, resolveSpec, assetBounds } from './public/spec.js';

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
const MAX_BODY = 256 * 1024; // a 64-part spec is ~10 KB; this is generous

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
let state = { version: 0, world: null, assets: [], errors: [], loadError: null, raw: null };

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
  const { assets, errors } = resolveWorld(world);
  state = { version: state.version + 1, world, assets, errors, loadError: null, raw };
  console.log(`world v${state.version}: ${assets.length} assets, ${errors.length} errors`);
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
async function writeWorld(world) {
  const raw = JSON.stringify(world, null, 2) + '\n';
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
  broadcast();
}

// Read-modify-write under the queue. `mutate(world)` gets a deep copy of the
// file's current content and returns the response body (or throws).
function mutateWorld(mutate) {
  return serialized(async () => {
    // Pick up a hand edit the watcher hasn't processed yet (it debounces).
    if (await loadWorld()) broadcast();
    if (state.loadError)
      throw new HttpError(409, `${state.loadError} — world.json on the box does not parse; fix or restore it before writing through the API`);
    const world = structuredClone(state.world);
    if (!Array.isArray(world.assets)) world.assets = [];
    const result = mutate(world);
    await writeWorld(world);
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

function broadcast() {
  const data = `event: world\ndata: ${JSON.stringify({ version: state.version })}\n\n`;
  for (const res of clients) res.write(data);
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

function readBody(req) {
  return new Promise((resolve, reject) => {
    const declared = Number(req.headers['content-length'] || 0);
    if (declared > MAX_BODY) return reject(new HttpError(413, `body over ${MAX_BODY} bytes`));
    const chunks = [];
    let size = 0;
    req.on('data', (c) => {
      size += c.length;
      // Over the limit (chunked upload, no content-length): keep draining
      // but stop buffering, so the 413 still reaches the client.
      if (size > MAX_BODY) return reject(new HttpError(413, `body over ${MAX_BODY} bytes`));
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
  const errors = validateSpec(spec, landmarksOf());
  return { errors, resolved: errors.length ? null : resolveSpec(spec, landmarksOf()) };
}

function invalid(errors) {
  return new HttpError(400, 'spec is invalid; fix every error and send it again', { errors });
}

// Small numeric summary of a resolved asset: enough for a model to reason
// about size and position without the full part list.
function summarize(resolved) {
  const b = assetBounds(resolved);
  return {
    parts: resolved.parts.length,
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
  const assets = state.assets.map((a) => {
    const s = summarize(a);
    grow(s.bbox.min[0], s.bbox.min[2], s.bbox.max[0], s.bbox.max[2]);
    return { name: a.name, role: a.role, ...s };
  });
  const fin = (v) => (Number.isFinite(v) ? r1(v) : 0);
  return {
    name: w.name || null,
    version: state.version,
    axes: '+Y up, +Z front, +X right, metres; asset origin = footprint centre at ground level',
    spawn: w.spawn || null,
    extents: { min: ext.min.map(fin), max: ext.max.map(fin) }, // [x, z] of everything placed
    limits: { placement: 200, parts: 64, dim: [0.02, 60] },
    landmarks,
    assets,
    invalid: state.errors, // assets in world.json that fail validation (skipped)
  };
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

async function api(req, res, pathname, searchParams) {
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
      return send(res, 200, { version: state.version, assets: ((state.world && state.world.assets) || []).map((a) => a && a.name) });
    }
    requireToken(req);
    const spec = await readJson(req);
    const out = await mutateWorld((world) => {
      if (typeof spec.name === 'string' && findAsset(world, spec.name) >= 0)
        throw new HttpError(409, `asset "${spec.name}" already exists: PUT /api/assets/${spec.name} to replace it, or pick another name`);
      const { errors, resolved } = check(spec);
      if (errors.length) throw invalid(errors);
      world.assets.push(spec);
      return { name: spec.name, summary: summarize(resolved) };
    });
    return send(res, 201, out);
  }

  let m = /^\/api\/assets\/([^/]+)$/.exec(pathname);
  if (m) {
    const name = decodeURIComponent(m[1]);
    allow(req, ['GET', 'PUT', 'DELETE']);
    if (!NAME.test(name)) throw new HttpError(400, 'asset name: lowercase letters/digits/_/- only, max 40 chars');

    if (req.method === 'GET' || req.method === 'HEAD') {
      const i = state.world ? findAsset(state.world, name) : -1;
      if (i < 0) throw new HttpError(404, `no asset "${name}" (GET /api/describe lists them)`);
      const spec = state.world.assets[i];
      const { errors, resolved } = check(spec);
      return send(res, 200, { ok: true, spec, errors, summary: resolved ? summarize(resolved) : null, version: state.version });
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
    const spec = await readJson(req);
    if (spec.name === undefined) spec.name = name;
    if (spec.name !== name)
      throw new HttpError(400, `body name "${spec.name}" differs from the URL's "${name}": PUT replaces in place; to rename, POST the new name and DELETE the old one`);
    const out = await mutateWorld((world) => {
      const i = findAsset(world, name);
      if (i < 0) throw new HttpError(404, `no asset "${name}": POST /api/assets to create it`);
      const { errors, resolved } = check(spec);
      if (errors.length) throw invalid(errors);
      world.assets[i] = spec;
      return { name, summary: summarize(resolved) };
    });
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
    const { png, info } = await renderPreview(spec, previewSize(searchParams));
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
    const { png, info } = await renderPreview(spec, previewSize(searchParams));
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
