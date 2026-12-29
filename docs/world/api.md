# World: write API, shooting and previews

What the world server on `:8770` answers: how assets are written, how shooting removes them, and how thumbnails are rendered.

Part of [the world docs](../world.md).

## Write API

These routes act on the default world. The same routes under `/api/worlds/<id>/` act on another one
([several worlds](worlds.md)).

All JSON. Reads are open (LAN/tailnet). Writes need
`Authorization: Bearer $WORLD_TOKEN`; with `WORLD_TOKEN` unset the server
answers writes with 503 and says so. Every spec goes through the same
`validateSpec` as the browser, and a rejected spec comes back as
`400 {ok:false, error, errors:[...]}` with the fix-it messages (written for a
model to read and correct).

| Route | Auth | What |
|---|---|---|
| `GET /api/describe` | – | compact world summary for a model: landmarks (name, kind, at, radius), assets (name, role, body, parts, `triangles` (+ `instances`, `drawn_triangles` when it has copies), `at`, `size` [w,h,d], world `bbox`), `extents`, `limits` (per-asset and world [budgets](spec.md#budgets)), `totals` (budget use of everything standing), `spawn`, `destroyed` (shot-to-pieces assets still in world.json: name, role, at, by) and `invalid` (errors of assets in world.json that fail validation). ~3 KB for the seed world |
| `POST /api/validate` | – | body = one spec. `{ok, errors, exists, summary}` (summary includes the triangle / instance counts). Never writes. `exists` = a POST would 409 |
| `GET /api/assets` | – | `{version, assets: [names], destroyed: [names]}`. `assets` = everything in world.json that isn't destroyed |
| `GET /api/assets/:name` | – | `{ok, spec, errors, summary, version}`, plus `hp: {hp, max}` while damaged or `destroyed: {at, by}`. 404 says so if the asset was archived to the graveyard. `?inline=1` returns the spec with [blob](spec.md#storage-blobs) refs replaced by their data |
| `POST /api/blobs` | token | body = one object of bulk part data (`vertices`, `faces`, `items`, …). 201/200 `{ok, hash, bytes}`. Optional: big inline data in a spec is stored as a blob automatically ([Storage](spec.md#storage-blobs)) |
| `GET /api/blobs/:hash` | – | the blob's JSON, `Cache-Control: immutable` (content-addressed) |
| `POST /api/assets` | token | create. 201 `{ok, name, summary, version}`; 400 invalid; 409 name taken (including by a destroyed asset — restore, PUT over it or DELETE it) |
| `PUT /api/assets/:name` | token | **full replace** (send the whole spec; `name` may be omitted). 404 if missing, 400 if the body's name differs from the URL (rename = POST new + DELETE old). A body without `destroyed` brings a destroyed asset back |
| `DELETE /api/assets/:name` | token | 200 `{ok, name, version}`; 404 if missing. Removes for good (no graveyard) |
| `POST /api/assets/:name/hit` | **none** | a player's shots: body `{"hits": n, "client": "<id>"}`. `{ok, applied, hp, max, destroyed}`. Never writes world.json until 0 HP. 429 rate-limited, 410 already destroyed, 403 shooting off ([Shooting](#shooting)) |
| `POST /api/assets/:name/restore` | token | un-destroy: clears `destroyed`, or brings the newest copy back from the graveyard. `{ok, restored, from: "world"\|"graveyard"}`; a standing asset just gets its HP reset (`restored: false`, no write); 400 if the spec no longer validates (e.g. its landmark is gone: PUT a fixed spec instead) |
| `POST /api/assets/:name/remove` | token | soft removal without shooting ([Removed assets](worlds.md#removed-assets)) |
| `POST /api/assets/:name/transfer` | token | move, copy or rename, within a world or to another ([Moving](worlds.md#moving-copying-renaming)) |
| `GET /api/removed` | – | everything removed and not brought back, from world.json and the graveyard |
| `GET /api/graveyard` | – | `{total, entries: [{id, name, destroyed, archived, reason, restored_to?}]}`, newest 100 first |
| `GET /api/graveyard/:id/preview?size=512` | – | PNG of an archived asset |
| `GET /api/session` · `POST` · `DELETE` | – | browser [sign-in](admin.md#signing-in) for the admin pages. Programs use the bearer token |
| `POST /api/graveyard/:id/transfer` | token | bring back one archived asset, here or in another world |
| `GET /api/preview/:name?size=512` | – | PNG of a stored asset ([Preview thumbnails](#preview-thumbnails)) |
| `POST /api/preview?size=512` | token | PNG of an **unsaved** spec — check it before placing it |

Why PUT and not a merge-PATCH: `parts` is an array, and merge rules for
arrays are exactly where a model gets surprised. GET, edit, PUT the whole
thing.

Other rules: spec and blob bodies over 4 MB (`WORLD_MAX_BODY_BYTES`) → 413,
a write that would push the world past a [world budget](spec.md#budgets) → 400
with the numbers, bad JSON or a non-object → 400,
unknown `/api/*` routes → 404, wrong method → 405 with `Allow`. The token is
compared in constant time.

```bash
B=http://192.168.0.13:8770
T="Authorization: Bearer $WORLD_TOKEN"
curl -s $B/api/describe | jq '.landmarks, [.assets[].name]'

cat > tower.json <<'EOF'
{"name":"red_tower","role":"building","placement":{"near":"plaza","offset":[0,0,-8]},
 "parts":[{"id":"base","shape":"cylinder","radius":1.5,"height":5,"color":"#b03a2e"},
  {"id":"roof","shape":"cone","radius":2,"height":2.5,"color":"#34495e","attach":{"to":"base","anchor":"top"}},
  {"id":"door","shape":"box","size":[0.9,1.6,0.15],"color":"#5d4037","attach":{"to":"base","anchor":"front","align":"bottom"}}],
 "physics":{"body":"static","material":"stone"}}
EOF
curl -s -XPOST $B/api/validate --data-binary @tower.json             # {"ok":true,...,"summary":{"size":[4,7.5,4],...}}
curl -s -XPOST -H "$T" "$B/api/preview?size=384" --data-binary @tower.json -o tower.png   # look first
curl -s -XPOST -H "$T" $B/api/assets --data-binary @tower.json       # 201, live in every open client
curl -s -XPUT  -H "$T" $B/api/assets/red_tower --data-binary @tower.json
curl -s -XDELETE -H "$T" $B/api/assets/red_tower

# shooting (no token) and restoring (token)
curl -s -XPOST $B/api/assets/lamp_post/hit -d '{"hits":3,"client":"curl"}'   # {"ok":true,"applied":3,"hp":2,"max":5,"destroyed":false}
curl -s -XPOST $B/api/assets/lamp_post/hit -d '{"hits":3,"client":"curl"}'   # {...,"hp":0,"destroyed":true,"version":…}
curl -s $B/api/describe | jq .destroyed       # [{"name":"lamp_post","role":"decoration","at":"…","by":"curl"}]
curl -s -XPOST -H "$T" $B/api/assets/lamp_post/restore   # {"ok":true,"restored":true,"from":"world",...}
curl -s $B/api/graveyard | jq '.entries[].name'
```

**How writes stay safe.** Every write runs in one in-process queue: re-read
`world.json` (so a hand edit the watcher hasn't processed yet is never lost),
apply the change to a copy, validate, write a temp file in the same
directory, fsync, `rename` over `world.json`. Readers see the old file or
the new one, never half. The server then updates its state and pushes the
new version over SSE itself.

The directory watcher still sees that rename. Its reload goes through the
same queue and compares the file's text with what the server last wrote:
identical, so it's a no-op and the version is bumped exactly once per write
(the tests check this). That's simpler and sturdier than trying to ignore
"our own" fs events by timing, which differ between Linux and Windows.

**Incremental reload.** On every `world` event a client refetches the
document and diffs it against what it has built, by asset name and a key
(the resolved asset serialized: `resolveSpec` output is built in a fixed key
order from the spec and the landmarks it references, so an unchanged asset
always yields the same string). Unchanged assets are left alone, so a crate
someone knocked over stays where it lies when another asset is added or
destroyed; changed ones are rebuilt; removed ones are dropped. Landmarks are
rebuilt only when they change. Reloads run one at a time. Physics is still
per client: each phone simulates its own crates, so a crate you pushed is
only moved on your screen.

## Shooting

Shooting is a game layer on top of the world. The server owns hit points;
clients only report hits.

- **Hit points** live in the server's memory, shared by everyone, never in
  `world.json`: `maxHP = 5 + solid volume in m³`, rounded and capped at 100
  (`maxHp()` in `spec.js`; generated parts count their mesh volume, bounded
  by their box, and instances the sum of their copies). A 1 m crate has 6, a pine 11–17, the mushroom
  house 41, anything over ~95 m³ 100. One projectile = 1 damage. An asset
  that isn't hit for `WORLD_HP_REGEN_S` (default 180 s) is back to full. A
  server restart heals everything.
- **Hits** go to `POST /api/assets/:name/hit`. Clients batch them (one request
  per asset per 250 ms). The server broadcasts a `hit` SSE event
  (`{name, hp, max, by}`) so every client flashes the asset, and it does
  **not** bump the world version or touch the file.
- **At 0 HP** the server soft-deletes the asset: it writes
  `"destroyed": {"at": "<ISO time>", "by": "<client id>"}` into its spec
  through the normal serialized, atomic write path (this bumps the version),
  then broadcasts `destroy` (`{name, by, version}`) just before the usual
  `world` event. Clients explode it on `destroy`: every part becomes a
  short-lived dynamic body flung outward, fading out after ~3.5 s (an
  instances part throws up to 24 of its copies, a generated mesh splits into
  6 slabs with small convex hulls, so a 5000-copy asset costs ~24 bodies). A client
  that connects later simply doesn't build it. Destroyed assets stay in
  `world.json`, are skipped by `resolveWorld`, and show up under `destroyed`
  in `/api/describe` so Hermes knows about them. Seed-world assets are
  destroyable too.
- **Restore** with `POST /api/assets/:name/restore` (token). It clears
  `destroyed` (or brings the asset back from the graveyard, below) and resets
  its HP. Deleting the `destroyed` field by hand works too.
- **Garbage collection** moves destroyed assets out of `world.json` into
  `data/graveyard.jsonl` (append-only, one line per asset:
  `{"archived", "reason": "age"|"size", "spec": {...with destroyed}}`) when
  they are older than `WORLD_GC_DAYS` (default 7), or, while `world.json` is
  bigger than `WORLD_GC_MAX_BYTES` (default 1 MB), oldest destroyed first
  until it fits. It runs at startup, every `WORLD_GC_INTERVAL_S` (default 1
  h) and after every destroy. The graveyard line is fsynced before
  `world.json` is replaced, so a crash in between duplicates an entry rather
  than losing one. Restore looks in the graveyard (newest copy of that name)
  when the asset is no longer in `world.json`. The graveyard is never
  trimmed; at ~1–10 KB per asset that takes a long time to matter. To clear
  it, delete the file.

| Env (`.env`, all optional) | Default | |
|---|---|---|
| `WORLD_SHOOTING` | `on` | `off` = the hit endpoint answers 403 (clients still fire, nothing takes damage) |
| `WORLD_HP_REGEN_S` | `180` | seconds without hits until an asset is back to full HP |
| `WORLD_HIT_RATE` | `10` | damage/s per client id, burst 2 s worth (the client fires ~6.5/s) |
| `WORLD_HIT_RATE_GLOBAL` | `60` | damage/s across all clients, burst 2 s worth |
| `WORLD_GC_DAYS` | `7` | archive destroyed assets older than this (fractions allowed) |
| `WORLD_GC_MAX_BYTES` | `1000000` | archive oldest destroyed while world.json is bigger |
| `WORLD_GC_INTERVAL_S` | `3600` | how often GC runs (also at startup and after each destroy) |
| `WORLD_BLOB_GRACE_S` | `3600` | an unreferenced [blob](spec.md#storage-blobs) younger than this survives GC |
| `WORLD_MAX_BODY_BYTES` | `4194304` | spec / blob request body limit |
| `WORLD_MAX_TRIANGLES` / `_INSTANCES` / `_DRAWN` | `800000` / `20000` / `2000000` | [world budgets](spec.md#budgets) |

**Threat model of the open hit endpoint.** Phones walking the world don't
have `WORLD_TOKEN`, so `/hit` is the one write without it. It can only
subtract HP from a standing asset: at most 10 damage per request, bodies over
1 KB → 413, a per-client token bucket and a global one. The client id in the
body is self-chosen (it's a name for "destroyed by", not auth), so the
global bucket is what actually bounds a script inventing ids: at the
defaults, 60 damage/s means destroying all 13 seed assets (~180 HP) takes a
few seconds, and nothing faster. Source IP isn't used, because behind
Docker's port publishing it can be the bridge gateway for everyone. The
service is LAN/tailnet-only (no port forward), so the worst an
unauthenticated caller on the network can do is destroy assets, which are
soft-deleted and restorable (`/restore`, or the graveyard after GC).
Creating, changing, restoring and deleting still need the token. If that
ever stops being acceptable, `WORLD_SHOOTING=off`.

## Preview thumbnails

`GET /api/preview/:name` / `POST /api/preview` return a PNG (default 512 px,
`?size=128..1024`) of one asset at the origin on a neutral grey ground with a
scale grid, seen from the front-right (+Z is front) and slightly above. The
camera frames the asset's bounding sphere, so small and large assets fill the
frame alike; the `X-Preview-Info` response header says what the grid means:
`{"name","parts","size":[w,h,d],"grid":<metres per cell>,"gl"}`. Placement
and `rotate_y` are ignored; every asset faces the same way.

It is rendered by the real client code. `public/build.js` turns a resolved
spec into meshes for both the world (`main.js`, which adds Rapier colliders)
and `public/preview.html` (which only renders). You can open that page
yourself: `http://192.168.0.13:8770/preview.html?name=mushroom_house`.

**Views and contact sheets.** The page has camera presets — `three_quarter`
(the default above), `front`, `side` (right), `back`, `top` (straight down,
front at the bottom, framed on the footprint so a tall thin asset isn't a
dot) — and `window.renderSheet(spec, {size, views})` composites several of
them into one labelled PNG (one `size` px square tile per view, a row for up
to 3, a grid beyond; the first tile also prints the size and grid cell).
The renderer takes `POST /render {spec, size, views}` for that; worldsmith
uses it directly ([worldsmith](worldsmith.md#hermes-worldsmith)), while the world server's `/api/preview` stays the
single-view thumbnail. By hand:
`preview.html?name=mushroom_house&view=top` or
`&views=front,three_quarter,top`. The page only sees resolved bounds and
whatever `build.js` builds, so new part types need no change here.

**The renderer** is a second, optional container, `world-preview`
(`stacks/world/preview/`): Node + Debian's Chromium, no npm dependencies.
`render.mjs` drives headless Chromium over the DevTools protocol (Node 22's
built-in WebSocket), loads `http://world:8770/preview.html` once, and calls
`window.renderPreview(spec)` for each request. WebGL runs on SwiftShader (CPU),
since there's no GPU in the container. The world server proxies to it
(`PREVIEW_URL`), caches up to 24 MB of PNGs by spec content (stored assets
also get an `ETag`, so a browser re-asking costs a 304), and answers 503 with
a clear message when it's down or unset. Renders are serialized; more than 4
waiting → 429.

Why this shape:

- **Separate container, not inside `world`.** Chromium needs ~300-500 MB
  while running and a crash or OOM in it must not take down the server
  everyone's walking around in. The `world` container keeps its 0.5 CPU /
  256 MB limits; `world-preview` gets 1 CPU / 1 GB.
- **Chromium only while busy.** It starts on the first request (~2-3 s cold)
  and is closed after 60 s idle, so an idle stack costs ~40 MB for the node
  process, not a browser. Warm renders took ~0.1 s in testing.
- **No Playwright.** The official Playwright image is ~2 GB and ships three
  browsers; Playwright with a distro Chromium is "unsupported version"
  territory. Four CDP calls don't need a library. Image: ~700 MB (node
  bookworm-slim + chromium).
- **Security:** no published port, so only the world and worldsmith
  containers (same compose network) reach it.
  Chromium runs `--no-sandbox` (Docker's default seccomp profile blocks its
  own sandbox), so the container is the sandbox. It only ever loads our own
  `preview.html`, and specs reach the page as JSON data that has already
  passed `validateSpec`. Arbitrary-spec previews (`POST`) need the token;
  previews of stored assets are open and cached.

To run without previews, stop the service (`docker compose stop
world-preview`). The API answers 503 for previews and everything else is
unaffected.
