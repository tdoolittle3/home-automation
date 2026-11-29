// world-preview — headless thumbnail renderer for the world stack.
// docs/world.md "Preview thumbnails".
//
//   POST /render  {spec, size}         ->  image/png   (422 {error} on a bad spec)
//   POST /render  {spec, size, views}  ->  image/png   labelled contact sheet,
//                                          one `size` px tile per view
//   GET  /healthz                       ->  {ok, browser, renders, gl, lastError}
//
// It drives a headless Chromium over the DevTools protocol, opens the world
// server's /preview.html and calls window.renderPreview(spec) (or
// window.renderSheet(spec, {views}) for several views) there, so the PNG is
// drawn by the same three.js code as the world itself. Only containers on the
// stack's network talk to it (no published port): the world server for its
// single-view thumbnails, worldsmith for multi-view sheets.
//
// Zero npm dependencies, like server.mjs: Node 22's built-in WebSocket is
// enough for the four CDP calls this needs, and it means there is no
// Playwright/Puppeteer version to keep in lockstep with the distro Chromium.
//
// Chromium starts on the first request and is closed after IDLE_MS without
// one, so an idle stack costs ~40 MB (this process), not a browser.

import http from 'node:http';
import os from 'node:os';
import path from 'node:path';
import fsp from 'node:fs/promises';
import { spawn } from 'node:child_process';

const PORT = Number(process.env.PORT ?? 8771);
const HOST = process.env.HOST || '0.0.0.0';
const WORLD_URL = (process.env.WORLD_URL || 'http://world:8770').replace(/\/+$/, '');
const CHROMIUM = process.env.CHROMIUM || '/usr/bin/chromium';
const IDLE_MS = Number(process.env.IDLE_MS || 60000);
const MAX_QUEUE = 4; // renders waiting behind the current one, then 429

const FLAGS = [
  '--headless=new',
  // The container is the sandbox: Chromium's own needs user namespaces /
  // seccomp tweaks a default Docker profile doesn't grant. The page it loads
  // is our own preview.html; specs reach it as JSON data, never as markup.
  '--no-sandbox',
  '--disable-dev-shm-usage', // docker's /dev/shm is 64 MB
  // No GPU in the container: WebGL on SwiftShader (CPU). Newer Chromium
  // refuses the software fallback for WebGL unless told it's fine.
  '--use-angle=swiftshader',
  '--enable-unsafe-swiftshader',
  '--no-first-run',
  '--no-default-browser-check',
  '--disable-extensions',
  '--disable-background-networking',
  '--disable-sync',
  '--mute-audio',
  '--hide-scrollbars',
];

let browser = null; // { proc, ws, dir, session, pending, waiters }
let idleTimer = null;
let renders = 0;
let lastError = null;
let lastGl = null;

// ---- minimal CDP client ---------------------------------------------------

function cdp(b, method, params = {}, sessionId, timeoutMs = 30000) {
  const id = ++b.nextId;
  return new Promise((resolve, reject) => {
    const timer = setTimeout(() => {
      b.pending.delete(id);
      reject(new Error(`CDP ${method} timed out after ${timeoutMs} ms`));
    }, timeoutMs);
    b.pending.set(id, { resolve, reject, timer, method });
    b.ws.send(JSON.stringify({ id, method, params, ...(sessionId ? { sessionId } : {}) }));
  });
}

function waitEvent(b, method, sessionId, timeoutMs = 30000) {
  return new Promise((resolve, reject) => {
    const w = { method, sessionId, resolve };
    b.waiters.add(w);
    setTimeout(() => {
      if (b.waiters.delete(w)) reject(new Error(`timed out waiting for ${method}`));
    }, timeoutMs);
  });
}

async function launch() {
  const dir = await fsp.mkdtemp(path.join(os.tmpdir(), 'world-preview-'));
  const proc = spawn(CHROMIUM, [...FLAGS, `--user-data-dir=${dir}`, '--remote-debugging-port=0', 'about:blank'], {
    stdio: ['ignore', 'ignore', 'pipe'],
  });
  const wsUrl = await new Promise((resolve, reject) => {
    let log = '';
    const timer = setTimeout(() => reject(new Error(`chromium did not start within 20 s: ${log.slice(-400)}`)), 20000);
    proc.on('error', (e) => {
      clearTimeout(timer);
      reject(new Error(`cannot start ${CHROMIUM}: ${e.message}`));
    });
    proc.on('exit', (code) => {
      clearTimeout(timer);
      reject(new Error(`chromium exited (${code}) during start: ${log.slice(-400)}`));
    });
    proc.stderr.on('data', (d) => {
      log += d;
      const m = /DevTools listening on (ws:\/\/\S+)/.exec(log);
      if (m) {
        clearTimeout(timer);
        resolve(m[1]);
      }
    });
  });
  proc.stderr.resume(); // keep draining so Chromium never blocks on a full pipe

  const b = { proc, dir, ws: new WebSocket(wsUrl), nextId: 0, pending: new Map(), waiters: new Set(), session: null };
  await new Promise((resolve, reject) => {
    b.ws.onopen = resolve;
    b.ws.onerror = () => reject(new Error('DevTools websocket failed to open'));
  });
  b.ws.onmessage = (ev) => {
    const msg = JSON.parse(ev.data);
    if (msg.id && b.pending.has(msg.id)) {
      const p = b.pending.get(msg.id);
      b.pending.delete(msg.id);
      clearTimeout(p.timer);
      if (msg.error) p.reject(new Error(`CDP ${p.method}: ${msg.error.message}`));
      else p.resolve(msg.result);
    } else if (msg.method) {
      for (const w of b.waiters)
        if (w.method === msg.method && w.sessionId === msg.sessionId) {
          b.waiters.delete(w);
          w.resolve(msg.params);
        }
    }
  };
  const dead = () => {
    for (const p of b.pending.values()) p.reject(new Error('chromium went away'));
    b.pending.clear();
    if (browser === b) browser = null;
  };
  b.ws.onclose = dead;
  proc.on('exit', dead);

  // One page, reused for every render: loading three.js once, not per thumbnail.
  const { targetId } = await cdp(b, 'Target.createTarget', { url: 'about:blank' });
  const { sessionId } = await cdp(b, 'Target.attachToTarget', { targetId, flatten: true });
  b.session = sessionId;
  await cdp(b, 'Page.enable', {}, sessionId);
  await cdp(b, 'Emulation.setDeviceMetricsOverride', { width: 1024, height: 1024, deviceScaleFactor: 1, mobile: false }, sessionId);
  const loaded = waitEvent(b, 'Page.loadEventFired', sessionId);
  const nav = await cdp(b, 'Page.navigate', { url: `${WORLD_URL}/preview.html` }, sessionId);
  if (nav.errorText) throw new Error(`cannot load ${WORLD_URL}/preview.html: ${nav.errorText}`);
  await loaded;
  // Module scripts finish after load on a slow box; wait for the hook.
  await evaluate(b, `new Promise((ok, fail) => {
    const t0 = Date.now();
    (function poll() {
      if (window.previewReady) return ok(true);
      if (Date.now() - t0 > 20000) return fail(new Error('preview.html never became ready'));
      setTimeout(poll, 50);
    })();
  })`);
  console.log(`chromium up (${CHROMIUM}), preview page loaded from ${WORLD_URL}`);
  return b;
}

async function evaluate(b, expression) {
  const r = await cdp(b, 'Runtime.evaluate', { expression, awaitPromise: true, returnByValue: true }, b.session, 45000);
  if (r.exceptionDetails) {
    const ex = r.exceptionDetails.exception;
    const text = (ex && (ex.description || ex.value)) || r.exceptionDetails.text;
    const err = new Error(String(text).replace(/^Error: /, '').split('\n    at ')[0]);
    err.pageError = true; // a problem with the spec or the page, not the browser
    throw err;
  }
  return r.result.value;
}

async function close() {
  const b = browser;
  browser = null;
  if (!b) return;
  try {
    b.ws.close();
  } catch {}
  b.proc.kill('SIGKILL');
  await new Promise((r) => setTimeout(r, 200));
  await fsp.rm(b.dir, { recursive: true, force: true }).catch(() => {});
  console.log('chromium closed (idle)');
}

async function render(spec, size, views) {
  clearTimeout(idleTimer);
  try {
    for (let attempt = 0; ; attempt++) {
      try {
        if (!browser) browser = await launch();
        // The spec and options go in as JSON literals: data, not code. The
        // page checks view names (unknown -> a page error -> 422).
        const call = views
          ? `window.renderSheet(${JSON.stringify(spec)}, ${JSON.stringify({ size, views })})`
          : `window.renderPreview(${JSON.stringify(spec)}, ${JSON.stringify({ size })})`;
        const out = await evaluate(browser, call);
        lastGl = out.info.gl;
        renders++;
        return out;
      } catch (e) {
        // A bad spec won't get better on retry; a dead/stuck browser might.
        if (e.pageError || attempt >= 1) throw e;
        console.error(`render failed, restarting chromium: ${e.message}`);
        await close();
      }
    }
  } finally {
    idleTimer = setTimeout(close, IDLE_MS);
  }
}

// ---- http -----------------------------------------------------------------

let chain = Promise.resolve();
let waiting = 0;

function readJson(req) {
  return new Promise((resolve, reject) => {
    const chunks = [];
    req.on('data', (c) => chunks.push(c));
    req.on('end', () => {
      try {
        resolve(JSON.parse(Buffer.concat(chunks).toString('utf8')));
      } catch (e) {
        reject(e);
      }
    });
    req.on('error', reject);
  });
}

function send(res, code, body, type = 'application/json; charset=utf-8') {
  res.writeHead(code, { 'Content-Type': type, 'Cache-Control': 'no-store' });
  res.end(Buffer.isBuffer(body) ? body : JSON.stringify(body));
}

const server = http.createServer(async (req, res) => {
  const { pathname } = new URL(req.url, 'http://x');
  try {
    if (pathname === '/healthz' && req.method === 'GET') {
      return send(res, 200, { ok: true, browser: !!browser, renders, waiting, gl: lastGl, lastError, world: WORLD_URL });
    }
    if (pathname !== '/render') return send(res, 404, { error: 'not found' });
    if (req.method !== 'POST') return send(res, 405, { error: 'POST only' });

    const { spec, size, views } = await readJson(req);
    if (views !== undefined && (!Array.isArray(views) || views.length > 6 || !views.every((v) => typeof v === 'string')))
      return send(res, 400, { error: 'views must be a list of up to 6 view names' });
    if (waiting >= MAX_QUEUE) return send(res, 429, { error: `renderer busy (${waiting} queued); retry in a few seconds` });

    // One render at a time: SwiftShader is CPU-bound, parallel renders only
    // make each one slower and push memory toward the container limit.
    // A sheet's tiles are capped at 1024 px (6 x 1024 is plenty of pixels).
    waiting++;
    const px = Math.max(64, Math.min(views?.length ? 1024 : 2048, Number(size) || 512));
    const job = chain.then(() => render(spec, px, views?.length ? views : null));
    chain = job.catch(() => {});
    let out;
    try {
      out = await job;
    } finally {
      waiting--;
    }
    lastError = null;
    const png = Buffer.from(out.png.replace(/^data:image\/png;base64,/, ''), 'base64');
    res.writeHead(200, {
      'Content-Type': 'image/png',
      'Cache-Control': 'no-store',
      'X-Preview-Info': JSON.stringify(out.info),
    });
    res.end(png);
  } catch (e) {
    lastError = e.message;
    console.error(`render error: ${e.message}`);
    if (!res.headersSent) send(res, e.pageError ? 422 : 500, { error: e.message });
  }
});

server.listen(PORT, HOST, () => console.log(`world-preview listening on http://${HOST}:${server.address().port} (world ${WORLD_URL}, chromium ${CHROMIUM})`));

for (const sig of ['SIGTERM', 'SIGINT']) {
  process.on(sig, async () => {
    await close();
    server.close(() => process.exit(0));
    setTimeout(() => process.exit(0), 2000).unref();
  });
}
