// Several worlds in one server (docs/world/worlds.md): old data untouched,
// isolation, create / rename / remove, the removed list, and moving assets
// between worlds. Same setup as server.test.mjs: the real server.mjs as a
// child process on a free port with a throwaway WORLD_DIR.
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { spawn } from 'node:child_process';
import http from 'node:http';
import crypto from 'node:crypto';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';

const SERVER = new URL('../server.mjs', import.meta.url).pathname.replace(/^\/([A-Za-z]:)/, '$1');
const TOKEN = 'test-token-123';
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
const text = (w) => JSON.stringify(w, null, 2) + '\n';

function run(dir, env = {}) {
  const proc = spawn(process.execPath, [SERVER], {
    env: { ...process.env, PORT: '0', HOST: '127.0.0.1', WORLD_DIR: dir, WORLD_TOKEN: TOKEN, PREVIEW_URL: '', ...env },
    stdio: ['ignore', 'pipe', 'pipe'],
  });
  let out = '';
  return new Promise((resolve, reject) => {
    const t = setTimeout(() => reject(new Error(`server did not start:\n${out}`)), 10000);
    const onData = (d) => {
      out += d;
      const m = /listening on http:\/\/[^:]+:(\d+)/.exec(out);
      if (m) {
        clearTimeout(t);
        resolve({ proc, base: `http://127.0.0.1:${m[1]}` });
      }
    };
    proc.stdout.on('data', onData);
    proc.stderr.on('data', onData);
    proc.on('exit', (c) => reject(new Error(`server exited ${c}:\n${out}`)));
  });
}

// files: path in WORLD_DIR -> text. fn(call, dir, server)
async function withServer(files, env, fn) {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), 'worlds-test-'));
  for (const [f, body] of Object.entries(files)) {
    fs.mkdirSync(path.dirname(path.join(dir, f)), { recursive: true });
    fs.writeFileSync(path.join(dir, f), body);
  }
  const s = await run(dir, env);
  const call = async (method, url, body, token = TOKEN) => {
    const r = await fetch(s.base + url, {
      method,
      headers: { 'Content-Type': 'application/json', ...(token ? { Authorization: `Bearer ${token}` } : {}) },
      body: body === undefined ? undefined : JSON.stringify(body),
    });
    return { status: r.status, ...(await r.json()) };
  };
  try {
    await fn(call, dir, s);
  } finally {
    const gone = new Promise((r) => s.proc.once('exit', r));
    s.proc.kill();
    await gone;
    fs.rmSync(dir, { recursive: true, force: true, maxRetries: 5, retryDelay: 50 });
  }
}

async function waitFor(fn, ms = 4000) {
  const t0 = Date.now();
  while (Date.now() - t0 < ms) {
    if (await fn()) return true;
    await sleep(25);
  }
  return false;
}

const crate = (name, placement = { at: [5, 5] }, more = {}) => ({
  name, role: 'prop', placement, parts: [{ id: 'box', shape: 'box', size: [1, 1, 1], color: '#a0522d' }], ...more,
});
// n x n quads: enough data to be stored as a blob
function sheet(name, n = 20, placement = { at: [30, 30] }) {
  const vertices = [];
  const faces = [];
  for (let j = 0; j <= n; j++) for (let i = 0; i <= n; i++) vertices.push([i * 0.1, Math.sin(i) * 0.1, j * 0.1]);
  for (let j = 0; j < n; j++) for (let i = 0; i < n; i++) {
    const a = j * (n + 1) + i;
    faces.push([a, a + n + 1, a + 1], [a + 1, a + n + 1, a + n + 2]);
  }
  return { name, placement, parts: [{ id: 'm', shape: 'mesh', vertices, faces }] };
}
const world = (assets = [], more = {}) => ({
  name: 'meadow', spawn: { at: [0, 2, 14], yaw: 0 }, landmarks: { plaza: { at: [0, 0], radius: 3, kind: 'plaza' }, pond: { at: [12, -8], radius: 5, kind: 'pond' } }, ...more, assets,
});
const dead = (spec, at = new Date().toISOString(), by = 'k3x9') => ({ ...spec, destroyed: { at, by } });
const read = (dir, f) => JSON.parse(fs.readFileSync(path.join(dir, f), 'utf8'));
const names = (dir, f) => read(dir, f).assets.map((a) => a.name);
const blobs = (dir, w = '') => {
  const d = path.join(dir, w ? `worlds/${w}/blobs` : 'blobs');
  return fs.existsSync(d) ? fs.readdirSync(d).filter((f) => f.endsWith('.json')) : [];
};
const EMPTY = { 'world.json': text(world()) };

test('migration: a data directory from before worlds existed is served byte for byte as "main"', async () => {
  const bulk = (({ vertices, faces }) => JSON.stringify({ vertices, faces }))(sheet('x').parts[0]);
  const hash = crypto.createHash('sha256').update(bulk).digest('hex');
  const files = {
    'world.json': text(world([crate('stands'), dead(crate('shot')), { name: 'mesh', placement: { at: [30, 30] }, parts: [{ id: 'm', shape: 'mesh', blob: hash }] }], { scene: { terrain: 'peaks' } })),
    [`blobs/${hash}.json`]: bulk,
    'graveyard.jsonl': JSON.stringify({ archived: '2026-12-01T00:00:00.000Z', reason: 'age', spec: dead(crate('old'), '2026-11-20T00:00:00.000Z') }) + '\n',
  };
  // grace 0: the start-up GC would delete any blob it doesn't see referenced
  await withServer(files, { WORLD_BLOB_GRACE_S: '0' }, async (call, dir) => {
    for (const [f, body] of Object.entries(files)) assert.equal(fs.readFileSync(path.join(dir, f), 'utf8'), body, `${f} unchanged`);
    assert.deepEqual(fs.readdirSync(dir).sort(), ['blobs', 'graveyard.jsonl', 'world.json'], 'nothing new on disk');

    const list = await call('GET', '/api/worlds');
    assert.equal(list.default, 'main');
    assert.equal(list.worlds.length, 1);
    const { id, name, assets, removed, invalid } = list.worlds[0];
    assert.deepEqual({ id, name, assets, removed, invalid }, { id: 'main', name: 'meadow', assets: 2, removed: 2, invalid: 0 });

    // the old URLs and the scoped ones are the same thing
    for (const r of ['world', 'describe', 'assets', 'assets/mesh', 'removed', `blobs/${hash}`])
      assert.deepEqual(await call('GET', `/api/${r}`), await call('GET', `/api/worlds/main/${r}`), r);
    assert.deepEqual((await call('GET', '/api/removed')).removed.map((r) => [r.where, r.name, r.by]), [['world', 'shot', 'k3x9'], ['graveyard', 'old', 'k3x9']]);
    // unknown top-level fields survive a write
    assert.equal((await call('POST', '/api/assets', crate('new'))).status, 201);
    assert.deepEqual(read(dir, 'world.json').scene, { terrain: 'peaks' });
  });
});

test('worlds: create, rename, isolation, live events per world, soft delete of a world', async () => {
  await withServer({ 'world.json': text(world([crate('a')], { scene: { sky: 'dusk' } })) }, {}, async (call, dir, s) => {
    assert.equal((await call('POST', '/api/worlds', { name: 'X' }, null)).status, 401);
    assert.equal((await call('POST', '/api/worlds', { name: '  ' })).status, 400);
    assert.equal((await call('POST', '/api/worlds', { name: 'X', id: '../up' })).status, 400);
    assert.equal((await call('POST', '/api/worlds', { name: 'X', like: 'nope' })).status, 404);

    let r = await call('POST', '/api/worlds', { name: 'Été Town!', like: 'main' });
    assert.deepEqual([r.status, r.world.id, r.world.name, r.world.assets], [201, 'ete-town', 'Été Town!', 0]);
    const doc = read(dir, 'worlds/ete-town/world.json');
    assert.deepEqual(doc.scene, { sky: 'dusk' }, 'like copies the ground, unknown fields included');
    assert.deepEqual(Object.keys(doc.landmarks), ['plaza', 'pond']);
    r = await call('POST', '/api/worlds', { name: 'ete town' });
    assert.equal(r.world.id, 'ete-town-2', 'same name, next free id');
    assert.deepEqual(r.world.landmarks, [], 'without like: an empty field');
    assert.equal((await call('POST', '/api/worlds', { name: 'x', id: 'main' })).status, 409);

    // the same asset name in two worlds is two assets; a write in one is an event in that one only
    const seen = { main: '', town: '' };
    const ctrl = new AbortController();
    for (const [k, url] of [['main', '/api/events'], ['town', '/api/worlds/ete-town/events']]) {
      const res = await fetch(s.base + url, { signal: ctrl.signal });
      (async () => { for await (const c of res.body) seen[k] += Buffer.from(c).toString(); })().catch(() => {});
    }
    await waitFor(() => seen.main && seen.town);
    const before = seen.main;
    assert.equal((await call('POST', '/api/worlds/ete-town/assets', crate('a', { near: 'pond' }))).status, 201);
    assert.ok(await waitFor(() => (seen.town.match(/event: world/g) || []).length === 2));
    await sleep(250); // past the watcher's debounce
    assert.equal(seen.main, before);
    ctrl.abort();
    assert.equal((await call('DELETE', '/api/assets/a')).status, 200);
    assert.equal((await call('GET', '/api/worlds/ete-town/assets/a')).status, 200);

    r = await call('PATCH', '/api/worlds/ete-town', { name: 'Mountain town' });
    assert.deepEqual([r.world.id, r.world.name], ['ete-town', 'Mountain town']);
    assert.equal((await call('PATCH', '/api/worlds/ete-town', { id: 'b' })).status, 400);

    assert.equal((await call('DELETE', '/api/worlds/main')).status, 400, 'the default world stays');
    r = await call('DELETE', '/api/worlds/ete-town');
    assert.equal(r.status, 200);
    assert.deepEqual(names(dir, `${r.kept}/world.json`), ['a'], 'the folder is kept');
    assert.equal((await call('GET', '/api/worlds/ete-town/world')).status, 404);
    assert.deepEqual((await call('GET', '/api/worlds')).worlds.map((w) => w.id), ['main', 'ete-town-2']);
    assert.equal((await call('GET', '/api/worlds/ete-town-2/worlds')).status, 404, 'no nesting');
  });
});

test('worlds: a folder copied in by hand is picked up, with its own blobs and hand edits; worlds survive a restart', async () => {
  await withServer(EMPTY, {}, async (call, dir) => {
    assert.equal((await call('GET', '/api/worlds')).worlds.length, 1);
    fs.mkdirSync(path.join(dir, 'worlds/archive'), { recursive: true });
    assert.equal((await call('GET', '/api/worlds')).worlds.length, 1, 'no world.json yet: still being copied');
    fs.writeFileSync(path.join(dir, 'worlds/archive/world.json'), text(world([crate('relic')], { name: 'Old world' })));
    assert.equal((await call('GET', '/api/worlds/archive/describe')).assets[0].name, 'relic', 'found by URL, without listing first');
    fs.writeFileSync(path.join(dir, 'worlds/archive/world.json'), text(world([crate('relic'), crate('second')])));
    assert.ok(await waitFor(async () => (await call('GET', '/api/worlds/archive/describe')).assets.length === 2), 'its file is watched too');

    fs.writeFileSync(path.join(dir, 'worlds/archive/world.json'), '{ half');
    assert.ok(await waitFor(async () => (await call('GET', '/api/worlds/archive')).loadError));
    assert.equal((await call('POST', '/api/worlds/archive/assets', crate('x'))).status, 409);
    assert.equal((await call('POST', '/api/assets', crate('x'))).status, 201, 'a broken world does not block the others');

    fs.writeFileSync(path.join(dir, 'worlds/archive/world.json'), text(world([crate('relic')])));
    const again = await run(dir);
    try {
      const l = await (await fetch(`${again.base}/api/worlds`)).json();
      assert.deepEqual(l.worlds.map((w) => [w.id, w.assets]), [['main', 1], ['archive', 1]]);
    } finally {
      again.proc.kill();
    }
  });
});

test('remove is soft, needs the token, and restore undoes it', async () => {
  await withServer({ 'world.json': text(world([crate('a')])) }, {}, async (call, dir) => {
    assert.equal((await call('POST', '/api/assets/a/remove', undefined, null)).status, 401);
    let r = await call('POST', '/api/assets/a/remove');
    assert.equal(r.removed, true);
    assert.equal(read(dir, 'world.json').assets[0].destroyed.by, 'admin');
    assert.equal((await call('POST', '/api/assets/a/remove')).removed, false, 'twice is fine');
    r = (await call('GET', '/api/removed')).removed;
    assert.deepEqual([r.length, r[0].where, r[0].name], [1, 'world', 'a']);
    assert.equal((await call('POST', '/api/assets/a/restore')).from, 'world');
    assert.deepEqual((await call('GET', '/api/removed')).removed, []);
    assert.equal((await call('POST', '/api/assets/nope/remove')).status, 404);
  });
});

test('moving between worlds: mesh data goes along, GC in either world keeps what is needed', async () => {
  await withServer({ ...EMPTY, 'worlds/b/world.json': text(world()) }, { WORLD_BLOB_GRACE_S: '0', WORLD_GC_INTERVAL_S: '0.2' }, async (call, dir) => {
    assert.equal((await call('POST', '/api/assets', { ...sheet('wave'), created_by: 'hermes' })).status, 201);
    const [file] = blobs(dir);
    assert.equal((await call('POST', '/api/assets/wave/transfer', { to: 'b' }, null)).status, 401);
    assert.equal((await call('POST', '/api/assets/wave/transfer', { to: 'b', dry_run: true }, null)).status, 200, 'a dry run only reads');

    let r = await call('POST', '/api/assets/wave/transfer', { to: 'b', mode: 'copy' });
    assert.deepEqual([r.status, r.name, r.from, r.to, r.problems], [200, 'wave', 'main', 'b', []]);
    assert.deepEqual([names(dir, 'world.json'), names(dir, 'worlds/b/world.json')], [['wave'], ['wave']]);
    assert.deepEqual(blobs(dir, 'b'), [file]);
    assert.equal(read(dir, 'worlds/b/world.json').assets[0].created_by, 'hermes');

    // gone from main for good: main's copy of the data is collected, b's is not
    assert.equal((await call('DELETE', '/api/assets/wave')).status, 200);
    assert.ok(await waitFor(() => blobs(dir).length === 0));
    await sleep(500); // two more sweeps
    assert.deepEqual(blobs(dir, 'b'), [file]);

    r = await call('POST', '/api/worlds/b/assets/wave/transfer', { to: 'main' });
    assert.equal(r.status, 200);
    assert.deepEqual([names(dir, 'world.json'), names(dir, 'worlds/b/world.json')], [['wave'], []]);
    assert.equal((await call('GET', '/api/describe')).assets[0].triangles, 800);
    assert.ok(await waitFor(() => blobs(dir, 'b').length === 0));
    assert.deepEqual(blobs(dir), [file]);
  });
});

test('moving: name collisions and missing landmarks are reported with suggestions, or solved with auto', async () => {
  const files = {
    'world.json': text(world([crate('oak', { near: 'pond', offset: [1, 0.5, 2], rotate_y: 30 }), crate('b1', { near: 'plaza' })])),
    'worlds/bare/world.json': text({ name: 'bare', landmarks: {}, assets: [dead(crate('oak')), crate('oak_2')] }),
  };
  await withServer(files, {}, async (call, dir) => {
    const unchanged = () => {
      for (const f of Object.keys(files)) assert.equal(fs.readFileSync(path.join(dir, f), 'utf8'), files[f], `${f} not written`);
    };
    const at = { at: [13, -6], offset: [0, 0.5, 0], rotate_y: 30 }; // pond [12,-8] + offset
    let r = await call('POST', '/api/assets/oak/transfer', { to: 'bare' });
    assert.equal(r.status, 409);
    assert.deepEqual(r.problems, [
      { kind: 'name_taken', name: 'oak', suggestion: { as: 'oak_3' } },
      { kind: 'missing_landmark', landmark: 'pond', have: [], suggestion: { placement: at } },
    ]);
    unchanged();
    r = await call('POST', '/api/assets/oak/transfer', { to: 'bare', auto: true, dry_run: true });
    assert.deepEqual([r.status, r.dry_run, r.name, r.placement], [200, true, 'oak_3', at]);
    unchanged();
    for (const [body, status] of [[{ to: 'nope' }, 404], [{ to: 'bare', mode: 'swap' }, 400], [{ to: 'bare', as: 'No Good' }, 400], [{ to: 'bare', world: 'x' }, 400], [{ to: 'bare', as: 'free', placement: { at: [1e9, 0] } }, 400]])
      assert.equal((await call('POST', '/api/assets/oak/transfer', body)).status, status, JSON.stringify(body));
    unchanged();

    r = await call('POST', '/api/assets/oak/transfer', { to: 'bare', auto: true });
    assert.equal(r.status, 200);
    assert.deepEqual(read(dir, 'worlds/bare/world.json').assets[2], { ...crate('oak_3', at) });
    assert.deepEqual(names(dir, 'world.json'), ['b1']);
    // own answers instead of the suggestions
    r = await call('POST', '/api/assets/b1/transfer', { to: 'bare', as: 'crate', placement: { at: [1, 2] } });
    assert.deepEqual([r.status, r.name, r.placement], [200, 'crate', { at: [1, 2] }]);
    // same world: rename keeps its place in the list, copy = duplicate
    r = await call('POST', '/api/worlds/bare/assets/oak_2/transfer', { as: 'elm' });
    assert.deepEqual(names(dir, 'worlds/bare/world.json'), ['oak', 'elm', 'oak_3', 'crate']);
    r = await call('POST', '/api/worlds/bare/assets/elm/transfer', { mode: 'copy', auto: true });
    assert.equal(r.name, 'elm_2');
  });
});

test('removed assets go to another world from world.json and from the graveyard, once', async () => {
  const old = '2026-11-20T00:00:00.000Z';
  const line = (spec, archived = '2026-12-01T00:00:00.000Z') => JSON.stringify({ archived, reason: 'age', spec: dead(spec, old) });
  const files = {
    'world.json': text(world([dead(crate('shot', { near: 'pond' })), crate('twin')])),
    // `mesh` twice (a crash between archive and write), and a torn last line
    'graveyard.jsonl': [line(sheet('mesh')), line(sheet('mesh'), '2026-12-02T00:00:00.000Z'), line(crate('twin')), '{"archived": "20'].join('\n'),
    'worlds/b/world.json': text(world()),
  };
  await withServer(files, {}, async (call, dir) => {
    let { removed } = await call('GET', '/api/removed');
    assert.deepEqual(removed.map((r) => [r.name, r.where, r.name_taken]).sort(), [['mesh', 'graveyard', false], ['shot', 'world', false], ['twin', 'graveyard', true]]);
    let r = await call('POST', '/api/assets/shot/transfer', { to: 'b' });
    assert.equal(r.status, 200);
    assert.ok(!('destroyed' in read(dir, 'worlds/b/world.json').assets[0]), 'arrives standing');

    const id = (n) => removed.find((x) => x.name === n).id;
    assert.equal((await call('POST', `/api/graveyard/${'0'.repeat(16)}/transfer`, { to: 'b' })).status, 404);
    assert.equal((await call('POST', `/api/graveyard/${id('mesh')}/transfer`, { to: 'b' })).status, 200);
    assert.equal(blobs(dir, 'b').length, 1);
    assert.equal((await call('GET', '/api/worlds/b/describe')).assets.find((a) => a.name === 'mesh').triangles, 800);
    // its name is in use where it came from: a clash, then restored next to the other
    assert.equal((await call('POST', `/api/graveyard/${id('twin')}/transfer`, {})).status, 409);
    r = await call('POST', `/api/graveyard/${id('twin')}/transfer`, { auto: true });
    assert.equal(r.name, 'twin_2');
    assert.deepEqual((await call('GET', '/api/removed')).removed, [], 'each came back once and is off the list');
    // the archive itself is append-only: every original line is still there
    assert.ok(fs.readFileSync(path.join(dir, 'graveyard.jsonl'), 'utf8').startsWith(files['graveyard.jsonl']));
    assert.equal((await call('GET', '/api/graveyard')).entries.filter((e) => e.restored_to).length, 3);
    // and the old route still finds an archived copy by name
    assert.equal((await call('POST', '/api/assets/mesh/restore')).from, 'graveyard');
  });
});

test('GC archives into the graveyard of the same world; removing again after a restore lists it again', async () => {
  const env = { WORLD_GC_DAYS: String(0.2 / 86400), WORLD_GC_INTERVAL_S: '0.2' };
  await withServer({ ...EMPTY, 'worlds/b/world.json': text(world([crate('x')])) }, env, async (call, dir) => {
    for (let round = 0; round < 2; round++) {
      assert.equal((await call('POST', '/api/worlds/b/assets/x/remove')).removed, true);
      assert.ok(await waitFor(() => names(dir, 'worlds/b/world.json').length === 0), 'archived');
      const { removed } = await call('GET', '/api/worlds/b/removed');
      assert.deepEqual(removed.map((r) => [r.where, r.name]), [['graveyard', 'x']]);
      assert.equal((await call('POST', '/api/worlds/b/assets/x/restore')).from, 'graveyard');
      assert.deepEqual((await call('GET', '/api/worlds/b/removed')).removed, []);
    }
    assert.ok(!fs.existsSync(path.join(dir, 'graveyard.jsonl')), "main's graveyard is not involved");
  });
});

test('world budget applies where an asset arrives; opposite moves at the same time do not deadlock', async () => {
  const row = (name, count) => ({ name, placement: { at: [40, 40] }, parts: [{ id: 'p', shape: 'box', size: [0.5, 0.5, 0.5], repeat: { mode: 'linear', count, step: [1, 0, 0] } }] });
  const files = { 'world.json': text(world([row('r1', 60), crate('m1'), crate('m2')])), 'worlds/b/world.json': text(world([row('r2', 60), crate('n1'), crate('n2')])) };
  await withServer(files, { WORLD_MAX_INSTANCES: '100' }, async (call, dir) => {
    const r = await call('POST', '/api/assets/r1/transfer', { to: 'b' });
    assert.equal(r.status, 400);
    assert.match(r.errors.join(' '), /world cap 100/);
    assert.ok(names(dir, 'world.json').includes('r1'), 'a refused move leaves the source alone');
    const all = await Promise.all([
      ...['m1', 'm2'].map((n) => call('POST', `/api/assets/${n}/transfer`, { to: 'b' })),
      ...['n1', 'n2'].map((n) => call('POST', `/api/worlds/b/assets/${n}/transfer`, { to: 'main' })),
    ]);
    assert.deepEqual(all.map((x) => x.status), [200, 200, 200, 200]);
    assert.deepEqual([names(dir, 'world.json').sort(), names(dir, 'worlds/b/world.json').sort()], [['n1', 'n2', 'r1'], ['m1', 'm2', 'r2']]);
  });
});

// ---- admin pages (docs/world/admin.md) ----------------------------------------

test('admin sign-in: the token buys an HttpOnly cookie that only works with the admin header', async () => {
  await withServer({ 'world.json': text(world([crate('a')])) }, {}, async (call, dir, s) => {
    const page = await fetch(`${s.base}/admin?world=b`, { redirect: 'manual' });
    assert.deepEqual([page.status, page.headers.get('location')], [302, '/admin/?world=b']);
    assert.match(await (await fetch(`${s.base}/admin/`)).text(), /admin\.js/);

    assert.deepEqual(await call('GET', '/api/session', undefined, null), { status: 200, signed_in: false, writes: true });
    assert.equal((await call('POST', '/api/session', { token: 'nope' }, null)).status, 401);
    let r = await fetch(`${s.base}/api/session`, { method: 'POST', body: JSON.stringify({ token: ` ${TOKEN}\n` }), headers: { 'X-Forwarded-Proto': 'https' } });
    assert.equal(r.status, 200);
    const set = r.headers.get('set-cookie');
    assert.match(set, /; HttpOnly; SameSite=Strict; Secure$/);
    assert.ok(!set.includes(TOKEN), 'the token itself is not in the cookie');
    const cookie = set.split(';')[0];

    const remove = async (headers) => (await fetch(`${s.base}/api/assets/a/remove`, { method: 'POST', headers })).status;
    assert.equal(await remove({ Cookie: cookie }), 401, 'a page on another port of this host cannot add the header');
    const [name, value] = cookie.split('=');
    const [exp, mac] = value.split('.');
    for (const bad of [`${Number(exp) + 1}.${mac}`, `${exp}.${'0'.repeat(64)}`, `1.${mac}`, ''])
      assert.equal(await remove({ Cookie: `${name}=${bad}`, 'X-World-Admin': '1' }), 401, `cookie ${bad}`);
    assert.equal(await remove({ Cookie: `x=1; ${cookie}`, 'X-World-Admin': '1' }), 200);
    r = await fetch(`${s.base}/api/session`, { method: 'DELETE' });
    assert.match(r.headers.get('set-cookie'), /^world_session=; .*Max-Age=0/);

    // changing the token signs everyone out
    const other = await run(dir, { WORLD_TOKEN: 'another-token' });
    try {
      assert.equal((await fetch(`${other.base}/api/assets/a/restore`, { method: 'POST', headers: { Cookie: cookie, 'X-World-Admin': '1' } })).status, 401);
    } finally {
      other.proc.kill();
    }
    for (let i = 0; i < 9; i++) await call('POST', '/api/session', { token: 'nope' }, null);
    assert.equal((await call('POST', '/api/session', { token: TOKEN }, null)).status, 429, 'guessing is slowed down');
  });
  await withServer(EMPTY, { WORLD_TOKEN: '' }, async (call) => {
    assert.equal((await call('POST', '/api/session', { token: '' }, null)).status, 503);
    assert.equal((await call('GET', '/api/session', undefined, null)).writes, false);
  });
});

test('previews for the gallery: archived assets too, one render per picture, 304 when unchanged', async () => {
  const asked = [];
  const renderer = http.createServer(async (req, res) => {
    let body = '';
    for await (const c of req) body += c;
    asked.push(JSON.parse(body).spec);
    await sleep(50);
    res.writeHead(200, { 'Content-Type': 'image/png' }).end('png');
  });
  await new Promise((r) => renderer.listen(0, '127.0.0.1', r));
  const files = {
    'world.json': text(world([crate('a'), dead(crate('b', { near: 'gone' }))])),
    'graveyard.jsonl': JSON.stringify({ archived: '2026-12-01T00:00:00.000Z', reason: 'age', spec: dead(sheet('old', 20, { near: 'gone' }), '2026-11-20T00:00:00.000Z') }) + '\n',
  };
  try {
    await withServer(files, { PREVIEW_URL: `http://127.0.0.1:${renderer.address().port}` }, async (call, dir, s) => {
      const pic = (url, headers) => fetch(s.base + url, { headers });
      const [x, y] = await Promise.all([pic('/api/preview/a?size=384'), pic('/api/preview/a?size=384')]);
      assert.deepEqual([x.status, y.status, asked.length], [200, 200, 1]);
      const etag = x.headers.get('etag');
      assert.equal((await pic('/api/preview/a?size=384', { 'If-None-Match': etag })).status, 304);
      // moving it does not change the picture, repainting it does
      const put = (spec) => call('PUT', '/api/assets/a', spec);
      await put(crate('a', { at: [9, 9] }));
      assert.equal((await pic('/api/preview/a?size=384', { 'If-None-Match': etag })).status, 304);
      const red = crate('a');
      red.parts[0].color = '#ff0000';
      await put(red);
      assert.equal((await pic('/api/preview/a?size=384', { 'If-None-Match': etag })).status, 200);
      assert.equal(asked.length, 2);
      // removed assets have pictures even when their landmark is gone
      assert.equal((await pic('/api/preview/b')).status, 200);
      const { id } = (await call('GET', '/api/removed')).removed.find((r) => r.name === 'old');
      assert.equal((await pic(`/api/graveyard/${id}/preview`)).status, 200);
      assert.equal(asked.at(-1).parts[0].vertices.length, 441);
      assert.equal((await pic(`/api/graveyard/${'0'.repeat(16)}/preview`)).status, 404);
    });
  } finally {
    renderer.close();
  }
});
