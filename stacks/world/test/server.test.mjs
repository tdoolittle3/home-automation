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

// `world` (optional) = a world.json to start from instead of the seed.
async function startServer(env, world) {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), 'world-test-'));
  if (world) fs.writeFileSync(path.join(dir, 'world.json'), worldText(world));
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

// Same formatting as the server's writes, so byte sizes line up in GC tests.
const worldText = (w) => JSON.stringify(w, null, 2) + '\n';
const SEED = JSON.parse(fs.readFileSync(new URL('../world.seed.json', import.meta.url), 'utf8'));

const auth = { Authorization: `Bearer ${TOKEN}`, 'Content-Type': 'application/json' };
const json = (obj) => JSON.stringify(obj);

const crate = (name = 'test_crate') => ({
  name,
  role: 'prop',
  placement: { near: 'plaza', offset: [3, 0, 3] },
  parts: [{ id: 'box', shape: 'box', size: [1, 1, 1], color: '#a0522d' }],
  physics: { body: 'dynamic', material: 'wood' },
});

// SSE reader: collects `event: world` versions as they arrive, and every
// event in order as {type, data}.
async function openEvents(base) {
  const ctrl = new AbortController();
  const res = await fetch(`${base}/api/events`, { signal: ctrl.signal });
  const versions = [];
  const events = [];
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
          const t = /^event: (\w+)$/m.exec(block);
          if (t && m) events.push({ type: t[1], data: JSON.parse(m[1]) });
          if (/^event: world$/m.test(block) && m) versions.push(JSON.parse(m[1]).version);
        }
      }
    } catch {}
  })();
  return { versions, events, close: () => ctrl.abort() };
}

async function waitFor(fn, ms = 3000) {
  const t0 = Date.now();
  while (Date.now() - t0 < ms) {
    // fn may be async (e.g. polls an endpoint)
    if (await fn()) return true;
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

test('created_by: stored, shown in describe, validated', async () => {
  let r = await fetch(`${S.base}/api/assets`, { method: 'POST', body: json({ ...crate('by_crate'), created_by: 'hermes' }), headers: auth });
  assert.equal(r.status, 201);
  const d = await (await fetch(`${S.base}/api/describe`)).json();
  assert.equal(d.assets.find((a) => a.name === 'by_crate').created_by, 'hermes');
  assert.ok(!('created_by' in d.assets.find((a) => a.name === 'mushroom_house')), 'seed assets have no creator');
  r = await fetch(`${S.base}/api/validate`, { method: 'POST', body: json({ ...crate('x'), created_by: 'Hermes Bot' }) });
  assert.match((await r.json()).errors.join(' '), /created_by must be a short id/);
  assert.equal((await fetch(`${S.base}/api/assets/by_crate`, { method: 'DELETE', headers: auth })).status, 200);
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
  r = await fetch(`${S.base}/api/validate`, { method: 'POST', body: 'x'.repeat(4 * 1024 * 1024 + 1) }); // over the 4 MB spec limit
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

// ---- shooting ---------------------------------------------------------------

const hitReq = (base, name, body) =>
  fetch(`${base}/api/assets/${name}/hit`, { method: 'POST', body: typeof body === 'string' ? body : json(body), headers: { 'Content-Type': 'application/json' } });
const version = async (base) => (await (await fetch(`${base}/healthz`)).json()).version;
const daysAgo = (d) => new Date(Date.now() - d * 86400000).toISOString();
// A destroyed asset padded with parts so it is big enough to matter for GC-by-size.
const ruin = (name, at, nparts = 20) => ({
  name,
  role: 'prop',
  placement: { at: [30, 30] },
  parts: Array.from({ length: nparts }, (_, i) => ({ id: `p${i}`, shape: 'box', size: [1, 1, 1], at: [0, 0.5 + i, 0], color: '#777777' })),
  destroyed: { at, by: 'test' },
});

test('shooting: hits need no token and never write; 0 HP soft-deletes atomically with destroy-then-world events; restore needs the token', async () => {
  const s = await startServer({ WORLD_TOKEN: TOKEN, WORLD_HIT_RATE: '1000', WORLD_HIT_RATE_GLOBAL: '1000' }, { ...SEED, assets: [...SEED.assets, crate()] });
  try {
    const ev = await openEvents(s.base);
    assert.ok(await waitFor(() => ev.versions.length === 1));
    const v0 = ev.versions[0];
    const file = path.join(s.dir, 'world.json');
    const before = fs.readFileSync(file, 'utf8');

    // 1 m wooden crate = 6 HP. No Authorization header anywhere below.
    let r = await hitReq(s.base, 'test_crate', { hits: 2, client: 'abc123' });
    assert.equal(r.status, 200);
    let body = await r.json();
    assert.deepEqual([body.hp, body.max, body.destroyed], [4, 6, false]);
    assert.ok(await waitFor(() => ev.events.some((e) => e.type === 'hit' && e.data.hp === 4)), 'hit event broadcast');
    assert.deepEqual(ev.events.find((e) => e.type === 'hit').data, { name: 'test_crate', hp: 4, max: 6, by: 'abc123' });
    assert.equal(await version(s.base), v0, 'hits do not bump the world version');
    assert.equal(fs.readFileSync(file, 'utf8'), before, 'hits do not touch world.json');
    assert.deepEqual((await (await fetch(`${s.base}/api/assets/test_crate`)).json()).hp, { hp: 4, max: 6 });

    // the killing blow
    r = await hitReq(s.base, 'test_crate', { hits: 4, client: 'abc123' });
    body = await r.json();
    assert.equal(body.destroyed, true);
    assert.equal(body.version, v0 + 1);
    const disk = JSON.parse(fs.readFileSync(file, 'utf8'));
    const dead = disk.assets.find((a) => a.name === 'test_crate');
    assert.equal(dead.destroyed.by, 'abc123');
    assert.ok(Number.isFinite(Date.parse(dead.destroyed.at)));
    assert.deepEqual(fs.readdirSync(s.dir).filter((f) => f !== 'world.json'), [], 'no temp file left, nothing archived yet');
    assert.ok(await waitFor(() => ev.versions.includes(v0 + 1)));
    const order = ev.events.filter((e) => e.type !== 'hit').map((e) => `${e.type}:${e.data.version}`);
    assert.deepEqual(order, [`world:${v0}`, `destroy:${v0 + 1}`, `world:${v0 + 1}`], 'destroy arrives just before its world event');
    assert.equal(ev.events.find((e) => e.type === 'destroy').data.name, 'test_crate');

    // destroyed: not standing, listed separately, can't be shot or re-created
    const d = await (await fetch(`${s.base}/api/describe`)).json();
    assert.ok(!d.assets.some((a) => a.name === 'test_crate'));
    assert.deepEqual(d.destroyed.map((x) => [x.name, x.role, x.by]), [['test_crate', 'prop', 'abc123']]);
    const list = await (await fetch(`${s.base}/api/assets`)).json();
    assert.deepEqual(list.destroyed, ['test_crate']);
    assert.ok(!list.assets.includes('test_crate') && list.assets.includes('mushroom_house'));
    assert.equal((await (await fetch(`${s.base}/api/assets/test_crate`)).json()).destroyed.by, 'abc123');
    assert.equal((await hitReq(s.base, 'test_crate', { hits: 1 })).status, 410);
    r = await fetch(`${s.base}/api/assets`, { method: 'POST', body: json(crate()), headers: auth });
    assert.equal(r.status, 409);
    assert.match((await r.json()).error, /destroyed.*restore/);

    // restore: token-gated, clears the field, HP back to full
    assert.equal((await fetch(`${s.base}/api/assets/test_crate/restore`, { method: 'POST' })).status, 401);
    r = await fetch(`${s.base}/api/assets/test_crate/restore`, { method: 'POST', headers: auth });
    body = await r.json();
    assert.deepEqual([r.status, body.restored, body.from, body.version], [200, true, 'world', v0 + 2]);
    assert.ok(!('destroyed' in JSON.parse(fs.readFileSync(file, 'utf8')).assets.find((a) => a.name === 'test_crate')));
    assert.ok((await (await fetch(`${s.base}/api/describe`)).json()).assets.some((a) => a.name === 'test_crate'));
    assert.equal((await (await hitReq(s.base, 'test_crate', { hits: 1 })).json()).hp, 5);
    // restoring something that stands is a no-op (no write)
    body = await (await fetch(`${s.base}/api/assets/test_crate/restore`, { method: 'POST', headers: auth })).json();
    assert.deepEqual([body.restored, body.version], [false, v0 + 2]);

    // seed assets are destroyable too (lamp post: small, 5 HP)
    body = await (await hitReq(s.base, 'lamp_post', { hits: 10 })).json();
    assert.deepEqual([body.destroyed, body.max], [true, 5]);
    ev.close();
  } finally {
    stop(s);
  }
});

test('shooting: per-request damage clamp, per-client and global rate limits, small body limit', async () => {
  const big = { ...crate('big'), physics: { body: 'static' }, parts: [{ id: 'b', shape: 'box', size: [10, 10, 10] }] };
  // per client 5/s (burst 10), global 12/s (burst 24)
  const s = await startServer({ WORLD_HIT_RATE: '5', WORLD_HIT_RATE_GLOBAL: '12' }, { ...SEED, assets: [...SEED.assets, big] });
  try {
    let body = await (await hitReq(s.base, 'big', { hits: 50, client: 'a' })).json();
    assert.deepEqual([body.applied, body.hp, body.max], [10, 90, 100], 'clamped to 10 per request');
    let r = await hitReq(s.base, 'big', { hits: 5, client: 'a' });
    assert.equal(r.status, 429, 'client a used its burst');
    assert.match((await r.json()).error, /slow down/);
    body = await (await hitReq(s.base, 'big', { hits: 10, client: 'b' })).json();
    assert.equal(body.applied, 10, 'another client has its own bucket');
    body = await (await hitReq(s.base, 'big', { hits: 10, client: 'c' })).json();
    assert.ok(body.applied >= 4 && body.applied <= 6, `global bucket nearly empty, applied ${body.applied}`);
    // inventing new client ids doesn't get past the global bucket
    let limited = 0;
    for (const c of ['d', 'e', 'f']) if ((await hitReq(s.base, 'big', { hits: 10, client: c })).status === 429) limited++;
    assert.ok(limited >= 2, `global limit held (${limited}/3 refused)`);

    assert.equal((await hitReq(s.base, 'big', 'x'.repeat(2048))).status, 413);
    assert.equal((await hitReq(s.base, 'big', { hits: 0 })).status, 400);
    assert.equal((await hitReq(s.base, 'big', '{nope')).status, 400);
    assert.equal((await hitReq(s.base, 'nothing_here', { hits: 1 })).status, 404);
    assert.equal((await fetch(`${s.base}/api/assets/big/hit`)).status, 405);
  } finally {
    stop(s);
  }
});

test('shooting: HP regenerates after a quiet spell; WORLD_SHOOTING=off refuses hits', async () => {
  const s = await startServer({ WORLD_HP_REGEN_S: '0.3' }, { ...SEED, assets: [...SEED.assets, crate()] });
  try {
    assert.equal((await (await hitReq(s.base, 'test_crate', { hits: 3 })).json()).hp, 3);
    await sleep(150);
    assert.equal((await (await hitReq(s.base, 'test_crate', { hits: 1 })).json()).hp, 2, 'a hit inside the window keeps the damage');
    await sleep(450);
    assert.equal((await (await hitReq(s.base, 'test_crate', { hits: 1 })).json()).hp, 5, 'regenerated to 6, then hit once');
  } finally {
    stop(s);
  }
  const off = await startServer({ WORLD_SHOOTING: 'off' });
  try {
    const r = await hitReq(off.base, 'lamp_post', { hits: 1 });
    assert.equal(r.status, 403);
    assert.match((await r.json()).error, /WORLD_SHOOTING/);
    assert.match((await (await fetch(`${off.base}/healthz`)).json()).shooting, /^off/);
  } finally {
    stop(off);
  }
});

test('GC by age on startup -> graveyard.jsonl; restore works from the graveyard', async () => {
  const s = await startServer({ WORLD_TOKEN: TOKEN }, { ...SEED, assets: [...SEED.assets, ruin('old_ruin', daysAgo(30), 2), ruin('new_ruin', daysAgo(1), 2)] });
  try {
    const disk = JSON.parse(fs.readFileSync(path.join(s.dir, 'world.json'), 'utf8'));
    assert.ok(!disk.assets.some((a) => a.name === 'old_ruin'), 'older than 7 days: archived');
    assert.ok(disk.assets.some((a) => a.name === 'new_ruin'), 'one day old: kept');
    const lines = fs.readFileSync(path.join(s.dir, 'graveyard.jsonl'), 'utf8').trim().split('\n').map((l) => JSON.parse(l));
    assert.equal(lines.length, 1);
    assert.equal(lines[0].reason, 'age');
    assert.equal(lines[0].spec.name, 'old_ruin');
    assert.equal(lines[0].spec.destroyed.by, 'test');
    assert.ok(Number.isFinite(Date.parse(lines[0].archived)));

    const g = await (await fetch(`${s.base}/api/graveyard`)).json();
    assert.deepEqual([g.total, g.entries[0].name, g.entries[0].reason], [1, 'old_ruin', 'age']);
    let r = await fetch(`${s.base}/api/assets/old_ruin`);
    assert.equal(r.status, 404);
    assert.match((await r.json()).error, /graveyard.*restore/);

    r = await fetch(`${s.base}/api/assets/old_ruin/restore`, { method: 'POST', headers: auth });
    const body = await r.json();
    assert.deepEqual([r.status, body.from], [200, 'graveyard']);
    assert.ok((await (await fetch(`${s.base}/api/describe`)).json()).assets.some((a) => a.name === 'old_ruin'));
    assert.equal((await fetch(`${s.base}/api/assets/nobody/restore`, { method: 'POST', headers: auth })).status, 404);
  } finally {
    stop(s);
  }
});

test('GC by size: oldest destroyed first, only as many as needed, and again after a destroy', async () => {
  const base = { ...SEED, assets: [...SEED.assets, crate()] };
  const a = ruin('ruin_a', daysAgo(3));
  const b = ruin('ruin_b', daysAgo(2));
  const limit = Buffer.byteLength(worldText({ ...base, assets: [...base.assets, b] }));
  const s = await startServer({ WORLD_GC_MAX_BYTES: String(limit), WORLD_HIT_RATE: '1000' }, { ...base, assets: [...base.assets, a, b] });
  try {
    const names = () => JSON.parse(fs.readFileSync(path.join(s.dir, 'world.json'), 'utf8')).assets.map((x) => x.name);
    const grave = () => fs.readFileSync(path.join(s.dir, 'graveyard.jsonl'), 'utf8').trim().split('\n').map((l) => JSON.parse(l));
    assert.ok(!names().includes('ruin_a') && names().includes('ruin_b'), 'removing the oldest was enough');
    assert.deepEqual(grave().map((l) => [l.spec.name, l.reason]), [['ruin_a', 'size']]);

    // destroying the crate adds a `destroyed` field -> over the limit again ->
    // the next-oldest destroyed asset (ruin_b, not the fresh crate) goes
    const v = await version(s.base);
    assert.equal((await (await hitReq(s.base, 'test_crate', { hits: 6 })).json()).destroyed, true);
    assert.ok(await waitFor(() => grave().length === 2), 'GC ran after the destroy');
    assert.deepEqual(grave()[1].spec.name, 'ruin_b');
    // (the graveyard append lands just before the world.json rename)
    assert.ok(await waitFor(() => !names().includes('ruin_b')));
    assert.ok(names().includes('test_crate'));
    // in-memory state (and so the version) updates just after the rename
    assert.ok(await waitFor(async () => (await version(s.base)) === v + 2), 'destroy write + GC write');
  } finally {
    stop(s);
  }
});

test('GC also runs periodically (WORLD_GC_INTERVAL_S)', async () => {
  const s = await startServer({ WORLD_GC_DAYS: String(0.5 / 86400), WORLD_GC_INTERVAL_S: '0.2' }, { ...SEED, assets: [...SEED.assets, crate()] });
  try {
    assert.equal((await (await hitReq(s.base, 'test_crate', { hits: 6 })).json()).destroyed, true);
    const gy = path.join(s.dir, 'graveyard.jsonl');
    assert.ok(await waitFor(() => fs.existsSync(gy), 3000), 'archived by the periodic sweep once 0.5 s old');
    assert.equal(JSON.parse(fs.readFileSync(gy, 'utf8').trim()).reason, 'age');
    // The graveyard append is flushed BEFORE world.json is replaced (crash
    // safety), so the file can exist a moment before describe stops listing
    // the asset. Poll instead of asserting immediately — this raced in CI.
    const describeDestroyed = async () => (await (await fetch(`${s.base}/api/describe`)).json()).destroyed;
    assert.ok(await waitFor(async () => (await describeDestroyed()).length === 0), 'gone from describe after the GC write');
  } finally {
    stop(s);
  }
});

// ---- spec v2: blobs, budgets --------------------------------------------------

// A wavy sheet with enough vertices that its data is well over the 1 KB
// inline limit (-> stored as a blob on write). n×n quads = 2n² triangles.
const sheet = (name = 'wave', n = 20) => {
  const vertices = [];
  const faces = [];
  for (let i = 0; i <= n; i++) for (let j = 0; j <= n; j++) vertices.push([i * 0.5 - n / 4, Math.sin(i * 0.7) * Math.cos(j * 0.5) + 1, j * 0.5 - n / 4]);
  for (let i = 0; i < n; i++) for (let j = 0; j < n; j++) faces.push([i * (n + 1) + j, i * (n + 1) + j + 1, (i + 1) * (n + 1) + j + 1, (i + 1) * (n + 1) + j]);
  return { name, role: 'sculpture', placement: { at: [60, 60] }, parts: [{ id: 'sheet', shape: 'mesh', vertices, faces, color: '#3388ff' }] };
};
const blobFiles = (dir) => (fs.existsSync(path.join(dir, 'blobs')) ? fs.readdirSync(path.join(dir, 'blobs')).filter((f) => f.endsWith('.json')) : []);

test('blobs: big inline mesh data is stored as a blob; world.json keeps a ref; GET serves it immutable; ?inline=1 sees the data', async () => {
  const s = await startServer({ WORLD_TOKEN: TOKEN });
  try {
    const spec = sheet();
    let r = await fetch(`${s.base}/api/assets`, { method: 'POST', body: json(spec), headers: auth });
    const body = await r.json();
    assert.equal(r.status, 201, JSON.stringify(body));
    assert.deepEqual([body.summary.triangles, body.summary.parts], [800, 1]);

    const disk = JSON.parse(fs.readFileSync(path.join(s.dir, 'world.json'), 'utf8'));
    const stored = disk.assets.find((a) => a.name === 'wave').parts[0];
    assert.deepEqual(Object.keys(stored).sort(), ['blob', 'color', 'id', 'shape'], 'bulk fields moved out, the rest stays');
    assert.match(stored.blob, /^[0-9a-f]{64}$/);
    assert.deepEqual(blobFiles(s.dir), [`${stored.blob}.json`]);

    r = await fetch(`${s.base}/api/blobs/${stored.blob}`);
    assert.equal(r.status, 200);
    assert.match(r.headers.get('cache-control'), /immutable/);
    assert.deepEqual(await r.json(), { vertices: spec.parts[0].vertices, faces: spec.parts[0].faces });
    r = await fetch(`${s.base}/api/blobs/${stored.blob}`, { headers: { 'If-None-Match': `"${stored.blob}"` } });
    assert.equal(r.status, 304);
    assert.equal((await fetch(`${s.base}/api/blobs/${'0'.repeat(64)}`)).status, 404);
    assert.equal((await fetch(`${s.base}/api/blobs/nope`)).status, 400);

    const plain = await (await fetch(`${s.base}/api/assets/wave`)).json();
    assert.equal(plain.spec.parts[0].blob, stored.blob);
    const full = await (await fetch(`${s.base}/api/assets/wave?inline=1`)).json();
    assert.deepEqual(full.spec.parts[0].vertices, spec.parts[0].vertices);

    // PUT the stored form back (blob ref) works; the same data again dedupes.
    r = await fetch(`${s.base}/api/assets/wave`, { method: 'PUT', body: json(plain.spec), headers: auth });
    assert.equal(r.status, 200);
    r = await fetch(`${s.base}/api/assets`, { method: 'POST', body: json({ ...spec, name: 'wave2' }), headers: auth });
    assert.equal(r.status, 201);
    assert.equal(blobFiles(s.dir).length, 1, 'same data, same blob');

    const d = await (await fetch(`${s.base}/api/describe`)).json();
    assert.equal(d.assets.find((a) => a.name === 'wave').triangles, 800);
    assert.ok(d.totals.triangles >= 1600);
    assert.equal(d.limits.parts, 256);
    assert.equal(d.limits.instances, 5000);
  } finally {
    stop(s);
  }
});

test('blobs: POST /api/blobs then reference by hash; unknown hash and bad blob bodies are fix-it errors', async () => {
  const s = await startServer({ WORLD_TOKEN: TOKEN });
  try {
    const { vertices, faces } = sheet().parts[0];
    assert.equal((await fetch(`${s.base}/api/blobs`, { method: 'POST', body: json({ vertices, faces }) })).status, 401);
    let r = await fetch(`${s.base}/api/blobs`, { method: 'POST', body: json({ vertices, faces }), headers: auth });
    const up = await r.json();
    assert.equal(r.status, 201);
    r = await fetch(`${s.base}/api/blobs`, { method: 'POST', body: json({ faces, vertices }), headers: auth });
    assert.deepEqual([r.status, (await r.json()).hash], [200, up.hash], 'key order does not change the hash');
    r = await fetch(`${s.base}/api/blobs`, { method: 'POST', body: json({ vertices, name: 'x' }), headers: auth });
    assert.equal(r.status, 400);
    assert.match((await r.json()).error, /part data only/);

    const spec = { name: 'by_ref', placement: { at: [50, 50] }, parts: [{ id: 'm', shape: 'mesh', blob: up.hash }] };
    r = await fetch(`${s.base}/api/validate`, { method: 'POST', body: json(spec) });
    assert.equal((await r.json()).summary.triangles, 800);
    assert.equal((await fetch(`${s.base}/api/assets`, { method: 'POST', body: json(spec), headers: auth })).status, 201);
    r = await fetch(`${s.base}/api/validate`, { method: 'POST', body: json({ ...spec, parts: [{ id: 'm', shape: 'mesh', blob: 'f'.repeat(64) }] }) });
    assert.match((await r.json()).errors.join(' '), /not found — POST the data to \/api\/blobs first/);
  } finally {
    stop(s);
  }
});

test('blobs: GC removes unreferenced blobs, keeps referenced ones; the graveyard keeps data inline and restore re-creates the blob', async () => {
  const env = { WORLD_TOKEN: TOKEN, WORLD_BLOB_GRACE_S: '0', WORLD_GC_INTERVAL_S: '0.2', WORLD_HIT_RATE: '1000', WORLD_HIT_RATE_GLOBAL: '1000', WORLD_GC_DAYS: String(0.3 / 86400) };
  const s = await startServer(env);
  try {
    for (const spec of [sheet('keep'), sheet('gone', 24)])
      assert.equal((await fetch(`${s.base}/api/assets`, { method: 'POST', body: json(spec), headers: auth })).status, 201);
    assert.equal(blobFiles(s.dir).length, 2);
    // DELETE = gone for good -> its blob is unreferenced -> a sweep removes it
    assert.equal((await fetch(`${s.base}/api/assets/gone`, { method: 'DELETE', headers: auth })).status, 200);
    assert.ok(await waitFor(() => blobFiles(s.dir).length === 1, 3000), 'unreferenced blob collected');
    const keepHash = JSON.parse(fs.readFileSync(path.join(s.dir, 'world.json'), 'utf8')).assets.find((a) => a.name === 'keep').parts[0].blob;
    assert.deepEqual(blobFiles(s.dir), [`${keepHash}.json`]);

    // Shoot it to pieces: destroyed (still referenced) -> archived after 0.3 s
    // with its data inline -> blob collected -> restore brings both back.
    let destroyed = false;
    for (let i = 0; i < 20 && !destroyed; i++) destroyed = (await (await hitReq(s.base, 'keep', { hits: 10 })).json()).destroyed;
    assert.ok(destroyed);
    const gy = path.join(s.dir, 'graveyard.jsonl');
    assert.ok(await waitFor(() => fs.existsSync(gy) && blobFiles(s.dir).length === 0, 4000), 'archived, then its blob collected');
    const line = JSON.parse(fs.readFileSync(gy, 'utf8').trim().split('\n').pop());
    assert.equal(line.spec.parts[0].vertices.length, 21 * 21, 'graveyard copy is self-contained');
    const r = await fetch(`${s.base}/api/assets/keep/restore`, { method: 'POST', headers: auth });
    assert.deepEqual([r.status, (await r.json()).from], [200, 'graveyard']);
    assert.deepEqual(blobFiles(s.dir), [`${keepHash}.json`], 'restore stored the data as the same blob again');
    assert.equal((await (await fetch(`${s.base}/api/describe`)).json()).assets.find((a) => a.name === 'keep').triangles, 800);
  } finally {
    stop(s);
  }
});

test('world budget: a write that would push the world past a soft cap is refused with a fix-it error', async () => {
  const s = await startServer({ WORLD_TOKEN: TOKEN, WORLD_MAX_INSTANCES: '100' });
  try {
    const row = (name, count) => ({ name, placement: { at: [40, 40] }, parts: [{ id: 'p', shape: 'box', size: [0.5, 0.5, 0.5], repeat: { mode: 'linear', count, step: [1, 0, 0] } }] });
    assert.equal((await fetch(`${s.base}/api/assets`, { method: 'POST', body: json(row('r1', 60)), headers: auth })).status, 201);
    let r = await fetch(`${s.base}/api/assets`, { method: 'POST', body: json(row('r2', 60)), headers: auth });
    assert.equal(r.status, 400);
    assert.match((await r.json()).errors.join(' '), /world would hold 120 instances \(world cap 100; this asset adds 60\)/);
    // replacing r1 itself is measured without its old copy
    r = await fetch(`${s.base}/api/assets/r1`, { method: 'PUT', body: json(row('r1', 90)), headers: auth });
    assert.equal(r.status, 200);
    const d = await (await fetch(`${s.base}/api/describe`)).json();
    assert.equal(d.totals.instances, 90);
    assert.equal(d.limits.world.instances, 100);
  } finally {
    stop(s);
  }
});

test('world budget: in a world already over a cap, moving or removing an asset still works; growing does not', async () => {
  const row = (name, count, at = [40, 40]) => ({ name, placement: { at }, parts: [{ id: 'p', shape: 'box', size: [0.5, 0.5, 0.5], repeat: { mode: 'linear', count, step: [1, 0, 0] } }] });
  // 120 instances standing under a cap of 100 (the cap was lowered, or assets were restored past it)
  const s = await startServer({ WORLD_TOKEN: TOKEN, WORLD_MAX_INSTANCES: '100' }, { name: 't', landmarks: {}, assets: [row('r1', 60), row('r2', 60)] });
  try {
    const put = (name, body) => fetch(`${s.base}/api/assets/${name}`, { method: 'PUT', body: json(body), headers: auth });
    // same parts, new placement: adds nothing
    let r = await put('r1', row('r1', 60, [-20, 10]));
    assert.equal(r.status, 200);
    assert.deepEqual((await r.json()).summary.at, [-20, 0, 10]);
    // smaller is fine too; bigger is refused
    assert.equal((await put('r1', row('r1', 50))).status, 200);
    r = await put('r1', row('r1', 55));
    assert.equal(r.status, 400);
    assert.match((await r.json()).errors.join(' '), /world would hold 115 instances \(world cap 100/);
    // a soft delete (how worldsmith removes) is never a budget question
    r = await put('r2', { ...row('r2', 60), destroyed: { at: new Date().toISOString(), by: 'hermes' } });
    assert.equal(r.status, 200);
    assert.equal((await (await fetch(`${s.base}/api/describe`)).json()).totals.instances, 50);
  } finally {
    stop(s);
  }
});
