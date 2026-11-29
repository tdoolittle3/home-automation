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
//
// Step 1 has no write API: the world changes by editing world.json on the
// box. Step 2 adds validated POST/PATCH endpoints for the worldsmith MCP.

import http from 'node:http';
import fs from 'node:fs';
import fsp from 'node:fs/promises';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { resolveWorld } from './public/spec.js';

const HERE = path.dirname(fileURLToPath(import.meta.url));
const PORT = Number(process.env.PORT || 8770);
const HOST = process.env.HOST || '0.0.0.0';
const WORLD_DIR = path.resolve(process.env.WORLD_DIR || path.join(HERE, 'data'));
const WORLD_FILE = path.join(WORLD_DIR, 'world.json');
const SEED_FILE = path.join(HERE, 'world.seed.json');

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

// ---- world state ----------------------------------------------------------

let state = { version: 0, world: null, assets: [], errors: [], loadError: null };

async function ensureWorldFile() {
  await fsp.mkdir(WORLD_DIR, { recursive: true });
  try {
    await fsp.access(WORLD_FILE);
  } catch {
    await fsp.copyFile(SEED_FILE, WORLD_FILE);
    console.log(`seeded ${WORLD_FILE} from world.seed.json`);
  }
}

async function loadWorld() {
  let world;
  try {
    world = JSON.parse(await fsp.readFile(WORLD_FILE, 'utf8'));
  } catch (e) {
    // Keep serving the last good world; a half-saved file shouldn't blank
    // everyone's screen. Clients see loadError in the HUD.
    state = { ...state, loadError: `world.json: ${e.message}` };
    console.error(state.loadError);
    return false;
  }
  const { assets, errors } = resolveWorld(world);
  state = { version: state.version + 1, world, assets, errors, loadError: null };
  console.log(`world v${state.version}: ${assets.length} assets, ${errors.length} errors`);
  for (const e of errors) console.log(`  ! ${e}`);
  return true;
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
// replace the inode, which a file watch silently stops following.
function watchWorld() {
  let timer = null;
  fs.watch(WORLD_DIR, (_evt, name) => {
    if (name && name !== 'world.json') return;
    clearTimeout(timer);
    timer = setTimeout(async () => {
      if (await loadWorld()) broadcast();
    }, 150);
  });
}

setInterval(() => {
  for (const res of clients) res.write(': keepalive\n\n');
}, 25000).unref();

// ---- http -----------------------------------------------------------------

function send(res, code, body, type = 'application/json; charset=utf-8') {
  res.writeHead(code, { 'Content-Type': type, 'Cache-Control': 'no-store' });
  res.end(typeof body === 'string' || Buffer.isBuffer(body) ? body : JSON.stringify(body));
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

const server = http.createServer(async (req, res) => {
  const { pathname } = new URL(req.url, 'http://x');
  try {
    if (req.method !== 'GET' && req.method !== 'HEAD') return send(res, 405, { error: 'method not allowed' });

    if (pathname === '/healthz') {
      return send(res, state.world ? 200 : 503, {
        ok: !!state.world,
        version: state.version,
        assets: state.assets.length,
        errors: state.errors.length,
        clients: clients.size,
      });
    }
    if (pathname === '/api/world') return send(res, 200, publicState());
    if (pathname === '/api/events') {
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
    return serveStatic(req, res, pathname);
  } catch (e) {
    console.error(e);
    if (!res.headersSent) send(res, 500, { error: 'internal error' });
  }
});

await ensureWorldFile();
await loadWorld();
watchWorld();
server.listen(PORT, HOST, () => console.log(`world listening on http://${HOST}:${PORT} (world dir ${WORLD_DIR})`));

for (const sig of ['SIGTERM', 'SIGINT']) {
  process.on(sig, () => {
    for (const res of clients) res.end();
    server.close(() => process.exit(0));
    setTimeout(() => process.exit(0), 2000).unref();
  });
}
