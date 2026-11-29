// Server-level API tests: the real server.mjs as a child process, on a free
// port, with a throwaway WORLD_DIR. No browser and no npm install needed —
// the server's only imports are node: builtins and public/spec.js.
import { test, before, after } from 'node:test';
import assert from 'node:assert/strict';
import { spawn } from 'node:child_process';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';

const SERVER = new URL('../server.mjs', import.meta.url).pathname.replace(/^\/([A-Za-z]:)/, '$1');
const TOKEN = 'test-token-123';
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

async function startServer(env) {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), 'world-test-'));
  const proc = spawn(process.execPath, [SERVER], {
    env: { ...process.env, PORT: '0', HOST: '127.0.0.1', WORLD_DIR: dir, WORLD_TOKEN: '', PREVIEW_URL: '', ...env },
    stdio: ['ignore', 'pipe', 'pipe'],
  });
  let out = '';
  const port = await new Promise((resolve, reject) => {
    const t = setTimeout(() => reject(new Error(`server did not start:\n${out}`)), 10000);
    const onData = (d) => {
      out += d;
      const m = /listening on http:\/\/[^:]+:(\d+)/.exec(out);
      if (m) {
        clearTimeout(t);
        resolve(Number(m[1]));
      }
    };
    proc.stdout.on('data', onData);
    proc.stderr.on('data', onData);
    proc.on('exit', (c) => reject(new Error(`server exited ${c}:\n${out}`)));
  });
  return { proc, dir, base: `http://127.0.0.1:${port}` };
}

function stop(s) {
  s.proc.kill();
  fs.rmSync(s.dir, { recursive: true, force: true });
}

const auth = { Authorization: `Bearer ${TOKEN}`, 'Content-Type': 'application/json' };
const json = (obj) => JSON.stringify(obj);

const crate = (name = 'test_crate') => ({
  name,
  role: 'prop',
  placement: { near: 'plaza', offset: [3, 0, 3] },
  parts: [{ id: 'box', shape: 'box', size: [1, 1, 1], color: '#a0522d' }],
  physics: { body: 'dynamic', material: 'wood' },
});

// SSE reader: collects `event: world` versions as they arrive.
async function openEvents(base) {
  const ctrl = new AbortController();
  const res = await fetch(`${base}/api/events`, { signal: ctrl.signal });
  const versions = [];
  const reader = res.body.getReader();
  const dec = new TextDecoder();
  let buf = '';
  (async () => {
    try {
      for (;;) {
        const { value, done } = await reader.read();
        if (done) break;
        buf += dec.decode(value, { stream: true });
        let i;
        while ((i = buf.indexOf('\n\n')) >= 0) {
          const block = buf.slice(0, i);
          buf = buf.slice(i + 2);
          const m = /^data: (.*)$/m.exec(block);
          if (/^event: world$/m.test(block) && m) versions.push(JSON.parse(m[1]).version);
        }
      }
    } catch {}
  })();
  return { versions, close: () => ctrl.abort() };
}

async function waitFor(fn, ms = 3000) {
  const t0 = Date.now();
  while (Date.now() - t0 < ms) {
    if (fn()) return true;
    await sleep(25);
  }
  return false;
}

let S;
before(async () => {
  S = await startServer({ WORLD_TOKEN: TOKEN });
});
after(() => stop(S));

test('reads are open: healthz, world, describe', async () => {
  const h = await (await fetch(`${S.base}/healthz`)).json();
  assert.equal(h.ok, true);
  assert.equal(h.writes, 'enabled');

  const d = await (await fetch(`${S.base}/api/describe`)).json();
  assert.ok(d.landmarks.some((l) => l.name === 'plaza'));
  assert.ok(d.assets.length > 0);
  const a = d.assets[0];
  for (const k of ['name', 'role', 'body', 'parts', 'at', 'size', 'bbox']) assert.ok(k in a, `describe asset lacks ${k}`);
  assert.equal(d.extents.min.length, 2);
  // "Keep it small": the whole seed world describes in a few KB.
  assert.ok(JSON.stringify(d).length < 8000, `describe is ${JSON.stringify(d).length} bytes`);
});

test('writes need the bearer token', async () => {
  let r = await fetch(`${S.base}/api/assets`, { method: 'POST', body: json(crate()), headers: { 'Content-Type': 'application/json' } });
  assert.equal(r.status, 401);
  assert.match(r.headers.get('www-authenticate'), /Bearer/);
  r = await fetch(`${S.base}/api/assets`, { method: 'POST', body: json(crate()), headers: { ...auth, Authorization: 'Bearer nope' } });
  assert.equal(r.status, 401);
  r = await fetch(`${S.base}/api/assets/bench`, { method: 'DELETE' });
  assert.equal(r.status, 401);
});

test('validate: errors for a bad spec, summary for a good one, never writes', async () => {
  const before = await (await fetch(`${S.base}/api/world`)).json();
  let r = await (await fetch(`${S.base}/api/validate`, { method: 'POST', body: json({ name: 'x', placement: { near: 'lake' }, parts: [] }) })).json();
  assert.equal(r.ok, false);
  assert.ok(r.errors.some((e) => e.includes('"lake" is not a landmark')));
  r = await (await fetch(`${S.base}/api/validate`, { method: 'POST', body: json(crate()) })).json();
  assert.equal(r.ok, true);
  assert.equal(r.exists, false);
  assert.deepEqual(r.summary.size, [1, 1, 1]);
  assert.equal(r.summary.parts, 1);
  const afterW = await (await fetch(`${S.base}/api/world`)).json();
  assert.equal(afterW.version, before.version);
});

test('create -> duplicate 409 -> get -> replace -> delete, file written atomically, SSE fires once per write', async () => {
  const ev = await openEvents(S.base);
  assert.ok(await waitFor(() => ev.versions.length === 1), 'initial SSE event');
  const v0 = ev.versions[0];

  // create
  let r = await fetch(`${S.base}/api/assets`, { method: 'POST', body: json(crate()), headers: auth });
  assert.equal(r.status, 201);
  let body = await r.json();
  assert.equal(body.ok, true);
  assert.equal(body.name, 'test_crate');
  assert.equal(body.version, v0 + 1);
  assert.ok(await waitFor(() => ev.versions.includes(v0 + 1)), 'SSE broadcast after POST');

  // the file on disk is complete, parseable JSON containing the new asset,
  // and no temp file is left behind
  const disk = JSON.parse(fs.readFileSync(path.join(S.dir, 'world.json'), 'utf8'));
  assert.ok(disk.assets.some((a) => a.name === 'test_crate'));
  assert.deepEqual(fs.readdirSync(S.dir).filter((f) => f !== 'world.json'), []);

  // the fs.watch echo of our own write must NOT bump the version again
  await sleep(600);
  assert.equal((await (await fetch(`${S.base}/healthz`)).json()).version, v0 + 1);
  assert.deepEqual(ev.versions, [v0, v0 + 1]);

  // duplicate
  r = await fetch(`${S.base}/api/assets`, { method: 'POST', body: json(crate()), headers: auth });
  assert.equal(r.status, 409);
  assert.match((await r.json()).error, /already exists/);

  // get
  r = await fetch(`${S.base}/api/assets/test_crate`);
  body = await r.json();
  assert.equal(body.spec.parts[0].id, 'box');
  assert.deepEqual(body.errors, []);

  // replace (PUT = whole spec); name may be omitted, comes from the URL
  const bigger = crate();
  delete bigger.name;
  bigger.parts[0].size = [2, 2, 2];
  r = await fetch(`${S.base}/api/assets/test_crate`, { method: 'PUT', body: json(bigger), headers: auth });
  assert.equal(r.status, 200);
  body = await r.json();
  assert.deepEqual(body.summary.size, [2, 2, 2]);

  // replace with a mismatched name is refused
  r = await fetch(`${S.base}/api/assets/test_crate`, { method: 'PUT', body: json(crate('other')), headers: auth });
  assert.equal(r.status, 400);

  // invalid replace keeps the old spec
  r = await fetch(`${S.base}/api/assets/test_crate`, { method: 'PUT', body: json({ ...crate(), parts: [{ id: 'b', shape: 'torus' }] }), headers: auth });
  assert.equal(r.status, 400);
  assert.ok((await r.json()).errors.some((e) => e.includes('shape must be one of')));
  assert.deepEqual((await (await fetch(`${S.base}/api/assets/test_crate`)).json()).spec.parts[0].size, [2, 2, 2]);

  // delete
  r = await fetch(`${S.base}/api/assets/test_crate`, { method: 'DELETE', headers: auth });
  assert.equal(r.status, 200);
  r = await fetch(`${S.base}/api/assets/test_crate`);
  assert.equal(r.status, 404);
  r = await fetch(`${S.base}/api/assets/test_crate`, { method: 'DELETE', headers: auth });
  assert.equal(r.status, 404);

  await sleep(400);
  const vEnd = (await (await fetch(`${S.base}/healthz`)).json()).version;
  assert.equal(vEnd, v0 + 3, 'POST + PUT + DELETE = exactly three versions');
  assert.ok(await waitFor(() => ev.versions.at(-1) === vEnd));
  ev.close();
});

test('invalid POST returns the fix-it errors and writes nothing', async () => {
  const v = (await (await fetch(`${S.base}/healthz`)).json()).version;
  const r = await fetch(`${S.base}/api/assets`, { method: 'POST', body: json({ name: 'bad', placement: { at: [0, 0] }, parts: [{ id: 'a', shape: 'box', size: [1, 1] }] }), headers: auth });
  assert.equal(r.status, 400);
  const body = await r.json();
  assert.equal(body.ok, false);
  assert.ok(body.errors.some((e) => e.includes('box needs size [x, y, z]')));
  assert.equal((await (await fetch(`${S.base}/healthz`)).json()).version, v);
});

test('a hand edit to world.json is still picked up live', async () => {
  const file = path.join(S.dir, 'world.json');
  const w = JSON.parse(fs.readFileSync(file, 'utf8'));
  const v = (await (await fetch(`${S.base}/healthz`)).json()).version;
  w.assets.push(crate('hand_edit'));
  fs.writeFileSync(file, JSON.stringify(w, null, 2));
  let reloaded = false;
  for (let i = 0; i < 60 && !reloaded; i++) {
    reloaded = (await (await fetch(`${S.base}/healthz`)).json()).version > v;
    if (!reloaded) await sleep(50);
  }
  assert.ok(reloaded, 'watcher reloaded the hand edit');
  assert.equal((await fetch(`${S.base}/api/assets/hand_edit`)).status, 200);
});

test('a broken world.json blocks writes with a clear 409 instead of clobbering it', async () => {
  const file = path.join(S.dir, 'world.json');
  const good = fs.readFileSync(file, 'utf8');
  fs.writeFileSync(file, good.slice(0, 50));
  await sleep(400);
  const r = await fetch(`${S.base}/api/assets`, { method: 'POST', body: json(crate('blocked')), headers: auth });
  assert.equal(r.status, 409);
  assert.match((await r.json()).error, /does not parse/);
  assert.equal(fs.readFileSync(file, 'utf8'), good.slice(0, 50), 'broken file left untouched for a human');
  fs.writeFileSync(file, good);
  await sleep(400);
  assert.equal((await fetch(`${S.base}/api/assets/hand_edit`)).status, 200);
});

test('bad requests: malformed JSON, non-object, oversized body, unknown route, wrong method', async () => {
  let r = await fetch(`${S.base}/api/assets`, { method: 'POST', body: '{nope', headers: auth });
  assert.equal(r.status, 400);
  assert.match((await r.json()).error, /not valid JSON/);
  r = await fetch(`${S.base}/api/assets`, { method: 'POST', body: '[1,2]', headers: auth });
  assert.equal(r.status, 400);
  r = await fetch(`${S.base}/api/validate`, { method: 'POST', body: 'x'.repeat(300 * 1024) });
  assert.equal(r.status, 413);
  r = await fetch(`${S.base}/api/nope`);
  assert.equal(r.status, 404);
  r = await fetch(`${S.base}/api/describe`, { method: 'POST' });
  assert.equal(r.status, 405);
  assert.match(r.headers.get('allow'), /GET/);
  r = await fetch(`${S.base}/api/assets/Bad%20Name`);
  assert.equal(r.status, 400);
});

test('previews: 503 with a clear message when no renderer is configured', async () => {
  const r = await fetch(`${S.base}/api/preview/bench`);
  assert.equal(r.status, 503);
  assert.match((await r.json()).error, /PREVIEW_URL/);
  const p = await fetch(`${S.base}/api/preview`, { method: 'POST', body: json(crate()) });
  assert.equal(p.status, 401, 'unsaved-spec preview needs the token');
});

test('without WORLD_TOKEN writes are disabled (503), reads still work', async () => {
  const s = await startServer({ WORLD_TOKEN: '' });
  try {
    const r = await fetch(`${s.base}/api/assets`, { method: 'POST', body: json(crate()), headers: auth });
    assert.equal(r.status, 503);
    assert.match((await r.json()).error, /WORLD_TOKEN is not set/);
    assert.equal((await fetch(`${s.base}/api/describe`)).status, 200);
    assert.equal((await (await fetch(`${s.base}/healthz`)).json()).writes.startsWith('disabled'), true);
  } finally {
    stop(s);
  }
});
