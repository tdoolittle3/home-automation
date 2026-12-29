// World admin: worlds, their assets, removed assets, and moving things around.
// docs/world/admin.md. Plain DOM, no libraries. Everything from the server goes
// into the page as text, never as HTML.

const $ = (id) => document.getElementById(id);

// h('button', { class: 'btn', onclick }, 'Text', child, ...)
function h(tag, attrs = {}, ...kids) {
  const el = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs)) {
    if (v === undefined || v === null || v === false) continue;
    if (k.startsWith('on')) el.addEventListener(k.slice(2), v);
    else if (k in el && k !== 'list' && typeof v !== 'string') el[k] = v;
    else el.setAttribute(k, v === true ? '' : v);
  }
  el.append(...kids.flat().filter((k) => k !== null && k !== undefined && k !== false));
  return el;
}
function svg(d) {
  const s = document.createElementNS('http://www.w3.org/2000/svg', 'svg');
  s.setAttribute('viewBox', '0 0 24 24');
  s.setAttribute('aria-hidden', 'true');
  const p = document.createElementNS('http://www.w3.org/2000/svg', 'path');
  p.setAttribute('d', d);
  s.append(p);
  return s;
}
const CUBE = 'M12 3l8 4.5v9L12 21l-8-4.5v-9zM4 7.5l8 4.5 8-4.5M12 12v9';
const CHECK = 'M5 12.5l4.5 4.5L19 7.5';

// ---- state ------------------------------------------------------------------

const S = {
  worlds: [],
  id: new URLSearchParams(location.search).get('world') || 'main',
  tab: location.hash === '#removed' ? 'removed' : 'here',
  version: 0,
  here: [], // { key, name, role, by, size, at, triangles, broken }
  removed: [], // { key, name, role, by, when, removedBy, grave, taken }
  loaded: false,
  error: null,
  search: '',
  selecting: false,
  selected: new Set(), // keys
  busy: false,
};
const worldOf = (id) => S.worlds.find((w) => w.id === id);
const nameOf = (id) => worldOf(id)?.name || id;
const api = (id) => `/api/worlds/${encodeURIComponent(id)}`;
const items = () => (S.tab === 'here' ? S.here : S.removed);

// ---- talking to the server ----------------------------------------------------

class ApiError extends Error {
  constructor(status, body) {
    super([body.error || `HTTP ${status}`, ...(body.errors || []).slice(0, 3)].join('\n'));
    this.status = status;
  }
}

async function call(method, url, body) {
  let r;
  try {
    r = await fetch(url, {
      method,
      cache: 'no-store',
      headers: { 'X-World-Admin': '1', ...(body ? { 'Content-Type': 'application/json' } : {}) },
      body: body ? JSON.stringify(body) : undefined,
    });
  } catch {
    throw new Error("Can't reach the world server. Check the connection and try again.");
  }
  const j = await r.json().catch(() => ({}));
  if (!r.ok) throw new ApiError(r.status, j);
  return j;
}
const get = (url) => call('GET', url);

// A write. Not signed in (or the token changed): ask, then carry on with it.
async function write(method, url, body) {
  try {
    return await call(method, url, body);
  } catch (e) {
    if (e.status !== 401 || !(await signIn())) throw e.status === 401 ? new Cancelled() : e;
    return call(method, url, body);
  }
}
class Cancelled extends Error {}

async function loadWorlds() {
  S.worlds = (await get('/api/worlds')).worlds;
}

// Only the answer to the newest question counts: switching worlds quickly
// must not show the slower world's assets under the other one's name.
let asked = 0;
async function load() {
  const mine = ++asked;
  const id = S.id;
  try {
    const [, d, names, rem] = await Promise.all([loadWorlds(), get(`${api(id)}/describe`), get(`${api(id)}/assets`), get(`${api(id)}/removed`)]);
    if (mine !== asked) return;
    const good = new Map(d.assets.map((a) => [a.name, a]));
    S.version = d.version;
    S.here = names.assets.map((name) => {
      const a = good.get(name);
      if (!a) return { key: name, name, broken: d.invalid.filter((e) => e.startsWith(`${name}:`) || e.startsWith(`${name}.`)) };
      return { key: name, name, role: a.role, by: a.created_by, size: a.size, at: a.at, triangles: a.drawn_triangles || a.triangles, parts: a.parts };
    });
    S.removed = rem.removed.map((r) => ({ key: r.id || r.name, name: r.name, role: r.role, by: r.created_by, when: r.at, removedBy: r.by, grave: r.id, taken: r.name_taken }));
    S.error = worldOf(id)?.loadError || null;
    S.loaded = true;
  } catch (e) {
    if (mine !== asked) return;
    if (e.status === 404 && id !== 'main') {
      toast(`There is no world “${id}” any more.`);
      return openWorld('main');
    }
    S.error = e.message;
  }
  const keys = new Set(items().map((x) => x.key));
  for (const k of S.selected) if (!keys.has(k)) S.selected.delete(k);
  render();
}

let events = null;
function listen() {
  events?.close();
  events = new EventSource(`${api(S.id)}/events`);
  events.addEventListener('world', (e) => {
    if (!S.busy && S.loaded && JSON.parse(e.data).version !== S.version) load();
  });
}
// Phones suspend background tabs along with their event stream.
document.addEventListener('visibilitychange', () => document.visibilityState === 'visible' && !S.busy && load());

function openWorld(id) {
  Object.assign(S, { id, loaded: false, here: [], removed: [], search: '', error: null });
  $('search').value = '';
  stopSelecting();
  remember();
  scrollTo(0, 0);
  render();
  listen();
  return load();
}
const remember = () => history.replaceState(null, '', `?world=${encodeURIComponent(S.id)}${S.tab === 'removed' ? '#removed' : ''}`);

// ---- thumbnails ---------------------------------------------------------------
//
// The renderer draws one picture at a time and turns callers away when more
// than a few wait, so: only cards near the screen, two requests at once, and
// another try later when it is busy. The server answers 304 for a picture the
// browser already has, so asking again after a change is cheap.

const pics = new Map(); // url -> { src, version }
const waiting = [];
let running = 0;
let noRenderer = false;

function wantPic(box, url, first = false) {
  const have = pics.get(url);
  if (have) showPic(box, have.src);
  if (noRenderer || (have && have.version === `${S.id}/${S.version}`)) return;
  const job = { box, url, version: `${S.id}/${S.version}`, tries: 0 };
  if (first) waiting.unshift(job);
  else waiting.push(job);
  pump();
}
function showPic(box, src) {
  if (box.firstChild?.src === src) return;
  box.replaceChildren(h('img', { src, alt: '' }));
}
function pump() {
  while (running < 2 && waiting.length) {
    const job = waiting.shift();
    if (!job.box.isConnected) continue; // scrolled into another world meanwhile
    running++;
    fetchPic(job).finally(() => {
      running--;
      pump();
    });
  }
}
async function fetchPic(job) {
  const r = await fetch(job.url, { cache: 'no-cache' }).catch(() => null);
  if (r?.ok) {
    const old = pics.get(job.url);
    const src = URL.createObjectURL(await r.blob());
    pics.set(job.url, { src, version: job.version });
    showPic(job.box, src);
    if (old) setTimeout(() => URL.revokeObjectURL(old.src), 1000);
    return;
  }
  if (r?.status === 503 && /PREVIEW_URL is not set/.test((await r.json().catch(() => ({}))).error)) noRenderer = true;
  else if ((!r || r.status === 429 || r.status >= 502) && ++job.tries < 5)
    setTimeout(() => {
      waiting.push(job);
      pump();
    }, 1500 * job.tries);
}
const seen = new IntersectionObserver(
  (list) => {
    for (const e of list)
      if (e.isIntersecting) {
        seen.unobserve(e.target);
        wantPic(e.target, e.target.dataset.pic);
      }
  },
  { rootMargin: '300px' },
);
const picUrl = (x, size) => (x.grave ? `${api(S.id)}/graveyard/${x.grave}/preview?size=${size}` : `${api(S.id)}/preview/${x.name}?size=${size}`);
function thumb(x, size) {
  const box = h('span', { class: 'thumb', 'data-pic': picUrl(x, size) }, svg(CUBE));
  const have = pics.get(box.dataset.pic);
  if (have) showPic(box, have.src);
  return box;
}

// ---- words --------------------------------------------------------------------

const metres = (v) => String(Math.round(v * 10) / 10).replace('-', '−');
const sizeText = (s) => `${s.map(metres).join(' × ')} m`;
const plural = (n, one) => `${n} ${one}${n === 1 ? '' : 's'}`;
const ago = new Intl.RelativeTimeFormat('en', { numeric: 'auto' });
function when(iso) {
  const s = (Date.parse(iso) - Date.now()) / 1000;
  if (!Number.isFinite(s)) return 'some time ago';
  for (const [unit, n] of [['day', 86400], ['hour', 3600], ['minute', 60]]) if (Math.abs(s) >= n) return ago.format(Math.round(s / n), unit);
  return 'just now';
}
const who = (by) => (by === 'hermes' ? 'by Hermes' : by === 'admin' ? 'here' : by ? `by player ${by}` : '');

// ---- the page -------------------------------------------------------------------

function render() {
  const w = worldOf(S.id);
  $('world-name').textContent = w ? w.name : S.loaded ? S.id : 'Loading…';
  document.title = w ? `${w.name} – Worlds` : 'Worlds';
  $('walk').href = S.id === 'main' ? '/' : `/?world=${encodeURIComponent(S.id)}`;
  for (const t of ['here', 'removed']) {
    $(`tab-${t}`).setAttribute('aria-selected', String(S.tab === t));
    $(`n-${t}`).textContent = S.loaded ? S[t].length : '';
  }
  $('notice').hidden = !S.error;
  $('notice').textContent = S.error || '';

  const q = S.search.trim().toLowerCase();
  const shown = items().filter((x) => !q || `${x.name} ${x.role || ''} ${x.by || ''}`.toLowerCase().includes(q));
  $('select').textContent = S.selecting ? 'Done' : 'Select';
  $('select').disabled = !S.selecting && !items().length;
  $('grid').replaceChildren(...shown.map(card));
  for (const el of $('grid').querySelectorAll('.thumb')) seen.observe(el);

  const empty = $('empty');
  empty.hidden = !S.loaded || shown.length > 0;
  empty.textContent = q
    ? `No asset matches “${S.search.trim()}”.`
    : S.tab === 'here'
      ? 'No assets in this world yet. Open another world and move or copy some here.'
      : 'Nothing has been removed from this world. Assets you remove or shoot show up here.';
  renderBulk();
}

function card(x) {
  let sub;
  if (x.broken) sub = h('span', { class: 'sub warn' }, 'Broken, not shown');
  else if (S.tab === 'removed') sub = h('span', { class: 'sub' }, `Removed ${when(x.when)}`);
  else sub = [x.role && h('span', { class: 'sub' }, x.role), h('span', { class: 'sub' }, sizeText(x.size))];
  return h('li', {},
    h('button', {
      class: 'card', type: 'button', 'data-key': x.key,
      'aria-pressed': S.selecting ? String(S.selected.has(x.key)) : undefined,
      onclick: (e) => (S.selecting ? toggle(x.key, e.currentTarget) : assetSheet(x)),
    },
    thumb(x, 384),
    S.selecting && h('span', { class: 'tick' }, svg(CHECK)),
    h('span', { class: 'text' }, h('span', { class: 'name' }, x.name), sub)));
}

function toggle(key, el) {
  if (!S.selected.delete(key)) S.selected.add(key);
  el.setAttribute('aria-pressed', String(S.selected.has(key)));
  renderBulk();
}
function stopSelecting() {
  S.selecting = false;
  S.selected.clear();
}

function renderBulk() {
  $('bulk').hidden = !S.selecting;
  document.body.classList.toggle('selecting', S.selecting);
  if (!S.selecting) return;
  const n = S.selected.size;
  const picked = () => items().filter((x) => S.selected.has(x.key));
  $('bulk-count').textContent = n ? `${n} selected` : 'Tap the assets you want';
  const b = (text, onclick, cls = '') => h('button', { class: `btn ${cls}`, type: 'button', disabled: !n, onclick }, text);
  $('bulk-actions').replaceChildren(
    ...(S.tab === 'here'
      ? [b('Move', () => transferSheet(picked(), 'move')), b('Copy', () => transferSheet(picked(), 'copy')), b('Remove', () => remove(picked()), 'bad')]
      : [b('Restore', () => restore(picked()), 'main'), b('Move to a world', () => transferSheet(picked(), 'move'))]),
  );
}

let toastTimer = null;
function toast(text, action) {
  clearTimeout(toastTimer);
  $('toast').replaceChildren(h('span', {}, text), ...(action ? [h('button', { type: 'button', onclick: () => ((($('toast').hidden = true)), action.run()) }, action.text)] : []));
  $('toast').hidden = false;
  toastTimer = setTimeout(() => ($('toast').hidden = true), action ? 8000 : 5000);
}

// ---- sheets ---------------------------------------------------------------------

const sheet = $('sheet');
let onClose = null;
function openSheet(title, ...body) {
  closeSheet();
  sheet.replaceChildren(
    h('div', { class: 'top' }, h('h2', { id: 'sheet-title' }, title), h('button', { class: 'x', type: 'button', 'aria-label': 'Close', onclick: closeSheet }, '×')),
    ...body.flat().filter(Boolean),
  );
  sheet.setAttribute('aria-labelledby', 'sheet-title');
  sheet.showModal();
  sheet.scrollTop = 0;
}
function closeSheet() {
  if (sheet.open) sheet.close();
  sheetClosed();
}
function sheetClosed() {
  const f = onClose;
  onClose = null;
  f?.();
}
// The native close event arrives a moment later, maybe after the next sheet
// is already open; that one must not be mistaken for the closed one.
sheet.addEventListener('close', () => sheet.open || sheetClosed());
sheet.addEventListener('click', (e) => {
  if (e.target !== sheet) return;
  const r = sheet.getBoundingClientRect(); // the padding is the dialog too; only the backdrop closes
  if (e.clientY < r.top || e.clientY > r.bottom || e.clientX < r.left || e.clientX > r.right) closeSheet();
});

// Resolves true once signed in, false when the sheet is closed instead.
function signIn() {
  return new Promise((resolve) => {
    const msg = h('p', { class: 'warn', role: 'alert' });
    const input = h('input', { type: 'password', name: 'password', autocomplete: 'current-password', required: true });
    const go = h('button', { class: 'btn main wide', type: 'submit' }, 'Sign in');
    openSheet('Sign in to make changes',
      h('p', {}, 'Paste the world token: WORLD_TOKEN in the server’s .env, saved in Vaultwarden. This device stays signed in for 180 days.'),
      h('form', {
        onsubmit: async (e) => {
          e.preventDefault();
          go.disabled = true;
          msg.textContent = '';
          try {
            await call('POST', '/api/session', { token: input.value });
            onClose = null;
            closeSheet();
            resolve(true);
          } catch (err) {
            msg.textContent = err.status === 401 ? 'That is not the world token. Copy it again and retry.' : err.message;
            go.disabled = false;
          }
        },
      },
      // a user name helps password managers file and find the entry
      h('input', { type: 'text', name: 'username', autocomplete: 'username', value: 'world', hidden: true }),
      h('label', { class: 'field' }, 'World token', input), msg,
      h('div', { class: 'actions' }, go)));
    onClose = () => resolve(false);
    input.focus();
  });
}

function assetSheet(x) {
  const facts = [];
  const fact = (k, v) => v && facts.push(h('dt', {}, k), h('dd', {}, v));
  fact('Kind', x.role);
  if (x.size) {
    fact('Size', sizeText(x.size));
    fact('Position', `${metres(x.at[0])}, ${metres(x.at[2])}${x.at[1] ? `, ${metres(x.at[1])} m up` : ''}`);
    fact('Detail', `${plural(x.parts, 'part')}, ${x.triangles.toLocaleString('en')} triangles`);
  }
  fact('Built by', x.by === 'hermes' ? 'Hermes' : x.by);
  if (x.when) fact('Removed', `${when(x.when)} ${who(x.removedBy)}`.trim());

  const pic = thumb(x, 768);
  const small = pics.get(picUrl(x, 384));
  if (small && !pic.querySelector('img')) showPic(pic, small.src); // until the big one is there
  const b = (text, onclick, cls = '') => h('button', { class: `btn ${cls}`, type: 'button', onclick }, text);
  openSheet(x.name,
    h('div', { class: 'hero' }, pic),
    x.broken && h('p', { class: 'warn' }, `This asset has errors, so the world skips it. ${x.broken.slice(0, 3).join(' ')}`),
    x.taken && h('p', {}, `Another asset is called ${x.name} now. This one gets a number when you restore it.`),
    facts.length > 0 && h('dl', {}, facts),
    h('div', { class: 'actions' }, x.when
      ? [b('Restore here', () => restore([x]), 'main wide'), b('Move to a world', () => transferSheet([x], 'move')), b('Copy to a world', () => transferSheet([x], 'copy'))]
      : [b('Move', () => transferSheet([x], 'move')), b('Copy', () => transferSheet([x], 'copy')), b('Rename', () => renameAsset(x)), b('Remove', () => remove([x]), 'bad')]));
  wantPic(pic, pic.dataset.pic, true);
}

const transferUrl = (x) => (x.grave ? `${api(S.id)}/graveyard/${x.grave}/transfer` : `${api(S.id)}/assets/${encodeURIComponent(x.name)}/transfer`);

function transferSheet(list, mode, target) {
  const verb = mode === 'move' ? 'Move' : 'Copy';
  const what = list.length === 1 ? list[0].name : plural(list.length, 'asset');
  const others = S.worlds.filter((w) => w.id !== S.id);
  if (!others.length)
    return openSheet(`${verb} ${what}`,
      h('p', {}, 'This is the only world. Make another one first.'),
      h('div', { class: 'actions' }, h('button', { class: 'btn main wide', type: 'button', onclick: () => newWorldSheet((id) => transferSheet(list, mode, id)) }, 'New world')));

  let to = target || others[0].id;
  const plan = h('p', { class: 'plan', 'aria-live': 'polite' });
  const go = h('button', { class: 'btn main wide', type: 'submit' });
  // Say what will differ on arrival before it happens.
  let step = 0;
  async function preview() {
    const mine = ++step;
    go.textContent = `${verb} to ${nameOf(to)}`;
    plan.textContent = '';
    if (list.length > 1) {
      plan.textContent = 'A name that is already taken there gets a number. An asset whose landmark is missing there keeps its coordinates.';
      return;
    }
    try {
      const p = await call('POST', transferUrl(list[0]), { to, mode, auto: true, dry_run: true });
      if (mine !== step) return;
      plan.textContent = p.problems.map((q) => (q.kind === 'name_taken'
        ? `It will be called ${p.name}, because ${q.name} is taken there.`
        : `${nameOf(to)} has no landmark “${q.landmark}”, so it goes to the same coordinates: ${p.placement.at.map(metres).join(', ')}.`)).join(' ');
    } catch (e) {
      if (mine === step) plan.textContent = e.message;
    }
  }
  openSheet(`${verb} ${what}`,
    h('form', {
      onsubmit: (e) => {
        e.preventDefault();
        sendAll(list, to, mode);
      },
    },
    h('fieldset', { class: 'list' }, h('legend', {}, 'To'),
      others.map((w) => h('label', { class: 'pick' },
        h('input', { type: 'radio', name: 'to', value: w.id, checked: w.id === to, onchange: () => ((to = w.id), preview()) }),
        h('span', {}, h('span', { class: 'name' }, w.name), h('span', { class: 'sub' }, plural(w.assets, 'asset')))))),
    plan,
    h('div', { class: 'actions' }, go)));
  preview();
}

// Run `job` over the list one at a time; one failure doesn't stop the rest.
async function each(list, doing, job) {
  closeSheet();
  S.busy = true;
  const done = [];
  const failed = [];
  try {
    for (const x of list) {
      if (list.length > 1) toast(`${doing} ${done.length + failed.length + 1} of ${list.length}…`);
      try {
        done.push({ x, r: await job(x) });
      } catch (e) {
        if (e instanceof Cancelled) break;
        failed.push({ x, e });
      }
    }
  } finally {
    S.busy = false;
  }
  if (done.length) stopSelecting();
  await load();
  if (failed.length) {
    $('toast').hidden = true;
    openSheet(done.length ? `${failed.length} of ${list.length} didn’t work` : 'That didn’t work',
      failed.slice(0, 10).map(({ x, e }) => h('p', {}, h('strong', {}, x.name), `: ${e.message}`)));
    return [];
  }
  return done;
}
const label = (done) => (done.length === 1 ? done[0].r.name || done[0].x.name : plural(done.length, 'asset'));

async function sendAll(list, to, mode) {
  const done = await each(list, mode === 'move' ? 'Moving' : 'Copying', (x) => write('POST', transferUrl(x), { to, mode, auto: true }));
  if (done.length) toast(`${mode === 'move' ? 'Moved' : 'Copied'} ${label(done)} to ${nameOf(to)}.`, { text: 'Open it', run: () => showWorld(to) });
}
function showWorld(id) {
  S.tab = 'here';
  openWorld(id);
}

async function restore(list) {
  const done = await each(list, 'Restoring', (x) => write('POST', transferUrl(x), { auto: true }));
  if (!done.length) return;
  const renamed = done.length === 1 && done[0].r.name !== done[0].x.name;
  toast(renamed ? `Restored ${done[0].x.name} as ${done[0].r.name}.` : `Restored ${label(done)}.`);
}

async function remove(list) {
  const done = await each(list, 'Removing', (x) => write('POST', `${api(S.id)}/assets/${encodeURIComponent(x.name)}/remove`));
  if (done.length) toast(`Removed ${label(done)}.`, { text: 'Undo', run: () => restore(done.map((d) => ({ name: d.x.name }))) });
}

// A sheet with one text field. `save` may throw; the message shows in the sheet.
function askText(title, { field, value = '', button, extra, attrs = {} }, save) {
  const input = h('input', { type: 'text', value, required: true, autocomplete: 'off', ...attrs });
  const msg = h('p', { class: 'warn', role: 'alert' });
  const go = h('button', { class: 'btn main wide', type: 'submit' }, button);
  openSheet(title, h('form', {
    onsubmit: async (e) => {
      e.preventDefault();
      go.disabled = true;
      msg.textContent = '';
      try {
        await save(input.value.trim());
      } catch (err) {
        if (err instanceof Cancelled) return;
        // signing in replaced this sheet: show it again with what was typed
        if (!input.isConnected) askText(title, { field, value: input.value, button, extra, attrs }, save);
        sheet.querySelector('[role=alert]').textContent = err.message;
        go.disabled = false;
      }
    },
  }, h('label', { class: 'field' }, field, input), extra, msg, h('div', { class: 'actions' }, go)));
  input.focus();
  input.select();
}

function renameAsset(x) {
  askText(`Rename ${x.name}`, { field: 'New name', value: x.name, button: 'Rename', attrs: { pattern: '[a-z0-9_\\-]{1,40}', title: 'Lowercase letters, digits, _ and -, up to 40', autocapitalize: 'off', spellcheck: 'false' } }, async (as) => {
    if (as !== x.name) await write('POST', transferUrl(x), { as });
    closeSheet();
    await load();
    toast(`Renamed to ${as}.`);
  });
}

function worldsSheet() {
  openSheet('Worlds',
    h('div', { class: 'list' }, S.worlds.map((w) =>
      h('button', { class: 'pick', type: 'button', 'aria-current': String(w.id === S.id), onclick: () => (closeSheet(), w.id !== S.id && openWorld(w.id)) },
        h('span', {}, h('span', { class: 'name' }, w.name),
          h('span', { class: `sub${w.loadError ? ' warn' : ''}` }, w.loadError ? 'Can’t be read' : [plural(w.assets, 'asset'), w.removed && `${w.removed} removed`, w.default && 'Hermes builds here'].filter(Boolean).join(' · ')))))),
    h('div', { class: 'actions' },
      h('button', { class: 'btn main wide', type: 'button', onclick: () => newWorldSheet(openWorld) }, 'New world'),
      h('button', { class: `btn${S.id === 'main' ? ' wide' : ''}`, type: 'button', onclick: renameWorld }, 'Rename this world'),
      S.id !== 'main' && h('button', { class: 'btn bad', type: 'button', onclick: removeWorld }, 'Remove this world'),
      S.signedIn && h('button', { class: 'btn wide', type: 'button', onclick: signOut }, 'Sign out')));
}

function newWorldSheet(then) {
  let like = S.id;
  const pick = (value, title, sub) => h('label', { class: 'pick' },
    h('input', { type: 'radio', name: 'like', checked: like === value, onchange: () => (like = value) }),
    h('span', {}, h('span', { class: 'name' }, title), h('span', { class: 'sub' }, sub)));
  const extra = h('fieldset', { class: 'list' }, h('legend', {}, 'Ground'),
    pick(S.id, `Same as ${nameOf(S.id)}`, 'Its landmarks and scenery, without its assets'),
    pick(null, 'Empty field', 'No landmarks'));
  askText('New world', { field: 'Name', button: 'Create world', extra, attrs: { maxlength: '60' } }, async (name) => {
    const { world } = await write('POST', '/api/worlds', { name, ...(like ? { like } : {}) });
    closeSheet();
    await loadWorlds();
    if (then === openWorld) S.tab = 'here';
    await then(world.id);
    if (then === openWorld) toast(`Created ${world.name}.`);
  });
}

function renameWorld() {
  askText('Rename this world', { field: 'Name', value: nameOf(S.id), button: 'Rename', attrs: { maxlength: '60' } }, async (name) => {
    await write('PATCH', api(S.id), { name });
    closeSheet();
    await load();
    toast(`Renamed to ${name}.`);
  });
}

function removeWorld() {
  const w = worldOf(S.id);
  openSheet(`Remove ${w.name}?`,
    h('p', {}, `${w.assets ? `It holds ${plural(w.assets, 'asset')}. ` : ''}The world disappears from this list. Its files stay on the server, but bringing it back means moving a folder there by hand.`),
    h('div', { class: 'actions' },
      h('button', { class: 'btn', type: 'button', onclick: closeSheet }, 'Keep it'),
      h('button', {
        class: 'btn bad main', type: 'button',
        onclick: async () => {
          closeSheet();
          try {
            await write('DELETE', api(w.id));
            await openWorld('main');
            toast(`Removed ${w.name}.`);
          } catch (e) {
            if (!(e instanceof Cancelled)) openSheet('That didn’t work', h('p', {}, e.message));
          }
        },
      }, 'Remove world')));
}

async function signOut() {
  closeSheet();
  await call('DELETE', '/api/session').catch(() => {});
  toast('Signed out on this device.');
}

// ---- start ------------------------------------------------------------------------

$('switch').addEventListener('click', async () => {
  S.signedIn = (await get('/api/session').catch(() => ({}))).signed_in;
  worldsSheet();
});
for (const t of ['here', 'removed'])
  $(`tab-${t}`).addEventListener('click', () => {
    S.tab = t;
    stopSelecting();
    remember();
    render();
  });
$('search').addEventListener('input', (e) => {
  S.search = e.target.value;
  render();
});
$('select').addEventListener('click', () => {
  if (S.selecting) stopSelecting();
  else S.selecting = true;
  render();
});

render();
load();
listen();
