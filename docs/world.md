# World: a low-poly 3D world for Hermes to build in

`stacks/world/` serves a small low-poly 3D world on ladybird. You walk it in
first person or fly it like a drone, from a phone or any browser. Everything
in it is described by a JSON **asset spec**: parts (box, sphere, cylinder,
cone, and since [spec v2](#spec-v2-generated-geometry) raw triangle meshes,
extrusions, lathes, tubes along curves, and thousands of instanced copies),
how they attach to each other, where the asset goes in the world, and its
physics. The browser builds the meshes and the physics colliders straight
from that spec.

The end goal is for the Hermes agent to create the assets. A conversation
("a mushroom house by the pond") becomes a spec, the server validates it, and
the result shows up live for everyone in the world. **Steps 1–3 are
built: the world, the spec, live reload, a validated write API and preview
thumbnails, [shooting](#shooting) (blow up assets you don't like; they're
kept on the server and restorable), and [worldsmith](#hermes-worldsmith),
the MCP server + skill through which the Hermes agent builds from a Telegram
chat, including [code mode](#code-mode): generator scripts the agent writes
itself and runs in its sandbox, on a toolkit of geometry tools with no
ready-made objects ([tools, not templates](#code-mode-tools-not-templates)).** See
[Roadmap](#roadmap).

```
phone / browser ──http──▶ world container (:8770)
  three.js renders           serves the client + vendored three/rapier
  Rapier simulates           owns data/world.json (seeded from world.seed.json)
  spec.js resolves  ◀─SSE──  validates with the same spec.js, pushes "changed"
  shots ──/hit (open)──▶     in-memory HP; 0 HP → "destroyed" in world.json
                             (GC → data/graveyard.jsonl); SSE hit/destroy
                             /api/assets writes (bearer token), /api/describe
                             /api/preview ──▶ world-preview container
                                ▲             headless Chromium + SwiftShader
                                │             renders preview.html → PNG
Hermes ──MCP :8772──▶ worldsmith container (holds WORLD_TOKEN)
                        └─ PNG → hermes/reports/world/ (Telegram photo)
                        └─ PNG → vlm-8b on snibbly (critique, optional)
```

## Why a spec and not Blender

Blender-MCP-style tools have the model write free-form Blender Python against
a live Blender session. A local 30B model does that badly: long scripts,
Blender API drift, and parts that end up floating or rotated wrong with
nothing to catch it. The spec avoids those problems:

- **The model writes a small validated document, not code.** Every error
  comes back in words the model can fix ("attach.to "roof" must name a part
  listed EARLIER in parts"). Nothing gets executed by the world. (Code mode
  adds generator scripts, but they only *compute* a spec, run in the agent's
  existing sandbox, and the output goes through the same validator.)
- **Relative placement.** `attach: {to, anchor}` and `placement: {near:
  landmark}` mean the model never deals in raw coordinates. Raw coordinates
  are where local models fail most.
- **Colliders for free.** Every part is a primitive Rapier also has, so the
  physics shape *is* the visual shape.
- **Easy to score.** Is the spec valid? Within the part budget? Does the
  thumbnail look right? That makes it a clean eval and benchmark target.

Blender comes back later as an optional *renderer* of the same spec: a headless
bake to `.glb` for bevels, booleans and export. Neural mesh generators (Stable
Fast 3D, TripoSR) would plug in as a future `mesh` part type.

## Using it

Open `http://192.168.0.13:8770`. This works on the LAN, or on the tailnet
through the subnet route.

| | Desktop | Phone |
|---|---|---|
| start | click (locks the mouse) | tap (goes fullscreen where the browser allows) |
| move | WASD / arrows | left thumb anywhere on the left side |
| look | mouse | drag on the right side |
| jump / fly up | Space | JUMP / ▲ |
| fly down | Shift or C | ▼ |
| sprint (walk mode) | Shift | – |
| walk ⇄ fly | F | FLY / WALK button |
| shoot | left click (hold = auto-fire) | SHOOT (hold = auto-fire) |

Walk mode is a capsule-shaped character with gravity. It handles steps and
slopes, and it shoves dynamic objects when you walk into them. Fly mode turns
gravity off but still collides with things. Fall off the world and you
respawn.

Shooting fires small fast projectiles along the crosshair (about 6.5 a
second when held). They knock dynamic props around, and every hit on an
asset costs it hit points. Shoot one enough and it blows up for everyone and
is removed from the world (kept on the server, restorable). See
[Shooting](#shooting).

The HUD shows `live/offline · v<world version> · <asset count>`. A red panel
lists any assets that failed validation. They are skipped; the rest of the
world still loads.

### Editing the world

Two ways, and they mix freely:

- **Through the API** ([Write API](#write-api)): validated, atomic, needs the
  token. This is what programs use, including worldsmith (Hermes).
- **By hand:** the world is `/opt/stacks/world/data/world.json`. Edit it on
  the box and every open client rebuilds within about a second (the server
  watches the file). A broken JSON save keeps the last good world running
  and shows the parse error in the HUD; API writes are refused (409) until
  the file parses again, so a half-finished hand edit is never overwritten.
  To reset to the seed world, delete `world.json` and restart the container.

## Write API

All JSON. Reads are open (LAN/tailnet). Writes need
`Authorization: Bearer $WORLD_TOKEN`; with `WORLD_TOKEN` unset the server
answers writes with 503 and says so. Every spec goes through the same
`validateSpec` as the browser, and a rejected spec comes back as
`400 {ok:false, error, errors:[...]}` with the fix-it messages (written for a
model to read and correct).

| Route | Auth | What |
|---|---|---|
| `GET /api/describe` | – | compact world summary for a model: landmarks (name, kind, at, radius), assets (name, role, body, parts, `triangles` (+ `instances`, `drawn_triangles` when it has copies), `at`, `size` [w,h,d], world `bbox`), `extents`, `limits` (per-asset and world [budgets](#budgets)), `totals` (budget use of everything standing), `spawn`, `destroyed` (shot-to-pieces assets still in world.json: name, role, at, by) and `invalid` (errors of assets in world.json that fail validation). ~3 KB for the seed world |
| `POST /api/validate` | – | body = one spec. `{ok, errors, exists, summary}` (summary includes the triangle / instance counts). Never writes. `exists` = a POST would 409 |
| `GET /api/assets` | – | `{version, assets: [names], destroyed: [names]}`. `assets` = everything in world.json that isn't destroyed |
| `GET /api/assets/:name` | – | `{ok, spec, errors, summary, version}`, plus `hp: {hp, max}` while damaged or `destroyed: {at, by}`. 404 says so if the asset was archived to the graveyard. `?inline=1` returns the spec with [blob](#storage-blobs) refs replaced by their data |
| `POST /api/blobs` | token | body = one object of bulk part data (`vertices`, `faces`, `items`, …). 201/200 `{ok, hash, bytes}`. Optional: big inline data in a spec is stored as a blob automatically ([Storage](#storage-blobs)) |
| `GET /api/blobs/:hash` | – | the blob's JSON, `Cache-Control: immutable` (content-addressed) |
| `POST /api/assets` | token | create. 201 `{ok, name, summary, version}`; 400 invalid; 409 name taken (including by a destroyed asset — restore, PUT over it or DELETE it) |
| `PUT /api/assets/:name` | token | **full replace** (send the whole spec; `name` may be omitted). 404 if missing, 400 if the body's name differs from the URL (rename = POST new + DELETE old). A body without `destroyed` brings a destroyed asset back |
| `DELETE /api/assets/:name` | token | 200 `{ok, name, version}`; 404 if missing. Removes for good (no graveyard) |
| `POST /api/assets/:name/hit` | **none** | a player's shots: body `{"hits": n, "client": "<id>"}`. `{ok, applied, hp, max, destroyed}`. Never writes world.json until 0 HP. 429 rate-limited, 410 already destroyed, 403 shooting off ([Shooting](#shooting)) |
| `POST /api/assets/:name/restore` | token | un-destroy: clears `destroyed`, or brings the newest copy back from the graveyard. `{ok, restored, from: "world"\|"graveyard"}`; a standing asset just gets its HP reset (`restored: false`, no write); 400 if the spec no longer validates (e.g. its landmark is gone: PUT a fixed spec instead) |
| `GET /api/graveyard` | – | `{total, entries: [{name, destroyed, archived, reason}]}`, newest 100 first |
| `GET /api/preview/:name?size=512` | – | PNG of a stored asset ([Preview thumbnails](#preview-thumbnails)) |
| `POST /api/preview?size=512` | token | PNG of an **unsaved** spec — check it before placing it |

Why PUT and not a merge-PATCH: `parts` is an array, and merge rules for
arrays are exactly where a model gets surprised. GET, edit, PUT the whole
thing.

Other rules: spec and blob bodies over 4 MB (`WORLD_MAX_BODY_BYTES`) → 413,
a write that would push the world past a [world budget](#budgets) → 400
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
| `WORLD_BLOB_GRACE_S` | `3600` | an unreferenced [blob](#storage-blobs) younger than this survives GC |
| `WORLD_MAX_BODY_BYTES` | `4194304` | spec / blob request body limit |
| `WORLD_MAX_TRIANGLES` / `_INSTANCES` / `_DRAWN` | `800000` / `20000` / `2000000` | [world budgets](#budgets) |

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
uses it directly (below), while the world server's `/api/preview` stays the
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
(`PREVIEW_URL`), caches the last 32 PNGs by spec content, and answers 503 with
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

## Hermes: worldsmith

`stacks/world/worldsmith/` is a small Python MCP server (streamable HTTP,
`:8772`, stateless, MCP SDK 2.x like vision-mcp) that the Hermes agent uses
to build here. With the `world-builder` skill
(`stacks/hermes/skills/homelab/world-builder/`) a Telegram message like "build a
stone well by the pond" becomes: describe → design brief → spec → validate →
multi-view preview + scored critique (fix and re-preview while the score is
below 7, at most 2 fix rounds) → (confirm) → place. It is a thin client of
the write API above; the world server still does all validation.

| Tool | What |
|---|---|
| `describe_world` | landmarks + standing assets (name, role, `at`, `size`, `yours`) + removed names |
| `list_assets` / `get_asset(name, force=false)` | names (all / yours / removed); one of **your** assets' full spec, to edit, plus its saved design `brief`. Anyone else's: a summary only (role, size, part/triangle counts), unless `force` (the user asked to change that exact asset) — see [anti-copy](#anti-copy) |
| `spec_reference` | the spec cheat-sheet with an example (also in the server instructions) |
| `validate_spec(spec)` | `{ok, errors, summary}`; a spec passed as a JSON string is parsed |
| `render_preview(spec \| name, intent, brief, views, critique=true)` | contact sheet saved for Telegram (`image: "MEDIA:/opt/data/reports/world/<name>-<hash>.png"`, `url`) + the vision model's critique as compact text and a bare `score`, `preview_round`, `took_s`, and a `next` that says whether to iterate |
| `compare_previews(candidates, intent, brief)` | best-of-N: 2–3 specs rendered, the vision model picks one (`best: "A"/"B"/"C"`, `reasons`, a score per candidate) |
| `place_asset(spec)` | POST, stamps `created_by: "hermes"`; a taken name says "pick another name or update_asset" |
| `update_asset(name, spec, force=false)` | full replace (PUT) |
| `remove_asset(name, force=false)` | **soft** delete: writes `destroyed: {at, by: "hermes"}` through PUT, so it's restorable and GC'd to the graveyard like a shot asset (the API's DELETE is permanent) |
| `restore_asset(name)` | `/restore` |
| `validate_file` / `preview_from_file` / `place_from_file` / `update_from_file` `(name)` | [code mode](#code-mode): the same, for the spec a generator script wrote to `/reports/world/gen/<name>.spec.json` |

Every tool that takes a spec (validate, preview, compare, place, update and
the file tools) first runs the [anti-copy](#anti-copy) check.

Design decisions:

- **The token stays in worldsmith.** The agent never sees `WORLD_TOKEN`; the
  compose service reads it from the same `.env` as `world`.
- **Previews reach Telegram as files, not image bytes.** coder-30b is
  text-only, and an MCP image result would make Hermes try to attach it to
  the model. Instead worldsmith writes the PNG into
  `/opt/stacks/hermes/reports/world/` (bind mount), which the Hermes gateway
  sees as `/opt/data/reports/world/`. Hermes's gateway turns a
  `MEDIA:/absolute/path` line in a reply into a native photo on Telegram
  (`gateway/platforms/base.py` `extract_media` / `validate_media_delivery_path`
  at the pinned hermes-agent ref; non-strict mode accepts any file outside the
  credential/system denylist). The same file is on the tailnet at
  `https://ladybird.tail0e6756.ts.net:9123/world/<file>` via the reports
  nginx. The newest 200 previews are kept.
- **One contact sheet, not one angle.** A single 3/4 view hid the problems
  that mattered (a roof floating above the walls only shows from the front;
  a lopsided plan only from above), so previews are front / 3/4 / top in ONE
  labelled PNG (`WORLDSMITH_PREVIEW_VIEWS`, per call `views=`). worldsmith
  gets it straight from `world-preview` (`WORLDSMITH_RENDER_URL`) because the
  world server's `/api/preview` only forwards `{spec, size}`; it validates
  through the world API first, and if the renderer can't be reached it falls
  back to the single view (`note` in the result). **Token budget:** vlm-8b's
  vision encoder uses 16 px patches merged 2×2 = 32 px per visual token, and
  it runs with `--image-max-tokens 1024` and `-c 8192`
  (`snibbly/etc/llama-swap/config.yaml`). Computed, not measured: 3 tiles of 384 px = a
  1160×384 sheet ≈ 435 visual tokens, under the cap (so it's never
  downscaled) and leaving room for prompt + answer; 4 views (2×2, 772×772)
  ≈ 580. `compare_previews` sends up to 3 sheets ≈ 1300 tokens, still well
  inside 8k. One image is also one Telegram photo instead of an album.
- **Structured critique by vlm-8b, fail-soft.** The sheet goes to snibbly's
  LiteLLM door (`VLM_URL`, model `vlm-8b`, key `VLM_API_KEY` = the LiteLLM
  key, the same value as Hermes's `OPENAI_API_KEY`) as an art-director
  prompt: what the sheet shows (views, grid cell, overall size), the intent,
  the design brief, a checklist (reads as the thing, floating/sunk parts,
  proportions, missing features, colour harmony, plain/boring) and "reply
  with ONLY `{"score": 1-10, "matches_intent": bool, "problems": [..],
  "fixes": [..]}`" (anchored: 1 unrecognisable, 4 crude, 7 good, 9
  impressive). Temperature 0.1, JSON mode (`response_format: json_object`;
  a 400 retries once without it). Parsing is forgiving — fences, prose
  around the object, `"7/10"`, a string instead of a list — and a reply with
  no JSON at all comes back as plain text with `score: null`. The agent gets
  compact text (`score 4/10; looks like the intent: yes` / `problems: … |
  …` / `fixes: …`) plus the bare `score`, and `next` tells it to iterate
  while the score is below 7, up to 2 fix rounds (`preview_round` counts;
  placing resets it). No key, a timeout (90 s) or any error → `critique:
  null` plus a `critique_note`; the tool still succeeds.
- **Best-of-N is opt-in.** `compare_previews` renders each candidate's sheet
  (~1 s each warm) and asks one question with all of them: "which best
  matches the intent and brief?" → `{best, scores, reasons,
  problems_of_best}`. N=1 stays the default (`render_preview`); the skill
  only reaches for N=2–3 when there are genuinely different designs. Timing:
  the renders were measured locally (warm SwiftShader in Edge: ~0.8–1 s per
  3-view sheet, ~3 s with a cold browser start); the vision-model time was
  NOT measured (no LiteLLM key off the box) — expect the ~8–13 s per
  single-image critique measured for the captioner (+10–14 s cold load),
  and more for 2–3 images in one request. `took_s` in every result records
  the real numbers.
- **The design brief is kept.** `render_preview(brief=...)` saves the
  model's 3–5 line brief as `<name>.brief.json` next to the previews;
  later previews of that name reuse it (and its intent) when none is given,
  and `get_asset` returns it, so "make it taller" keeps the original idea
  and the critique judges against it. The eval sweep deletes the brief of a
  swept `eval_*` asset.
- **Gallery page.** `gallery.json` + `index.html` in the same dir list the
  newest `WORLDSMITH_GALLERY_KEEP` (60) of the agent's builds — contact
  sheet, name, intent, brief, last score and top problems, status
  (preview / placed / updated / removed / swept), time, preview rounds,
  links to the world and a live 3-view page — at
  `https://ladybird.tail0e6756.ts.net:9123/world/` (the reports nginx).
  Static HTML regenerated on every preview, place, update, remove and
  restore; everything the model wrote is HTML-escaped. Seed assets never
  get a card. Images a card shows are exempt from the newest-200 prune.
  **No deadlock with the agent's own model:** vlm-8b is the only member of
  llama-swap's `vlm` group, which is non-exclusive (`snibbly/etc/llama-swap/config.yaml`),
  and it loads with `--fit on` into whatever VRAM is free beside a resident
  coder-30b (~2.2 GB; measured 2026-11-12 for the captioner). So the call
  never evicts coder-30b, which sits idle while Hermes waits on the tool.
  Expect ~10–14 s to load it plus ~8–13 s per critique when cold. The next
  coder-30b request unloads vlm-8b again (any request to an exclusive-group
  model does); that costs the captioner a reload, nothing else.
- **Guardrails.** At most `WORLDSMITH_MAX_CREATES_PER_HOUR` (30) new assets
  per hour; `update_asset` / `remove_asset` refuse assets without
  `created_by: "hermes"` unless `force=true` (the skill says: only when the
  user named that exact asset). A forced edit keeps the original
  provenance, so the next edit needs `force` again. The part limit and sizes
  are the spec's own. Everything worldsmith can do is undoable: removes are
  soft, updates can be reverted with another update, and `world.json` is
  plain JSON on the box.
- **Nightly eval clean-up.** The eval builds `eval_mailbox` every night
  (docs/hermes.md "Nightly eval"). worldsmith hard-deletes `eval_*` assets
  **it** built `WORLDSMITH_EVAL_TTL_S` (1 h) after it first saw them (checked
  every 10 min), so the eval never needs the token and the name is free the
  next night. A worldsmith restart restarts that hour.
- **DNS-rebinding guard** as on portfolio-advisor: the SDK only checks `Host`
  for a localhost bind, so worldsmith (bound to 0.0.0.0 in the container)
  turns it on itself with `WORLDSMITH_ALLOWED_HOSTS` (default
  `192.168.0.13:8772`) plus localhost. Any other host → 421 (verified).
- **Trust:** see docs/hermes.md "Scoped tools" for why this fits the
  Operator profile.

| Env (`.env`) | Default | |
|---|---|---|
| `VLM_API_KEY` | – | LiteLLM key for the critique; empty = no critique |
| `VLM_MODEL` / `VLM_URL` | `vlm-8b` / `http://192.168.0.19:8080/v1` | |
| `WORLDSMITH_ALLOWED_HOSTS` | `192.168.0.13:8772` | Host values the MCP endpoint accepts |
| `WORLDSMITH_MAX_CREATES_PER_HOUR` | `30` | |
| `WORLDSMITH_EVAL_TTL_S` | `3600` | |
| `WORLDSMITH_RENDER_URL` | `http://world-preview:8771` | set in compose; the renderer for contact sheets |
| `WORLDSMITH_PREVIEW_VIEWS` | `front,three_quarter,top` | default sheet (`side`, `back` also exist) |
| `WORLDSMITH_PREVIEW_SIZE` | `384` | px per tile (mind the vision token budget above) |
| `WORLDSMITH_GALLERY_KEEP` | `60` | builds listed on the gallery page |
| `WORLDSMITH_MAX_FILE_BYTES` | `4194304` | code mode: largest spec file read from `gen/` |
| `WORLDSMITH_GEN_KEEP` | `100` | code mode: newest spec files kept in `gen/` |
| `WORLDSMITH_SANDBOX_GEN` | `/reports/world/gen` | code mode: how the agent's sandbox names that dir (in messages) |

## Asset spec

```json
{
  "name": "mushroom_house",
  "role": "building",
  "placement": { "near": "pond", "offset": [0, 0, -9], "rotate_y": -25 },
  "parts": [
    { "id": "stem", "shape": "cylinder", "radius": 1.2, "height": 2.4, "color": "#f2e6d0" },
    { "id": "cap", "shape": "sphere", "radius": 2.2, "scale": [1, 0.55, 1], "color": "#c0392b",
      "attach": { "to": "stem", "anchor": "top", "offset": [0, -0.45, 0] } },
    { "id": "door", "shape": "box", "size": [0.7, 1.3, 0.12], "color": "#6b4226",
      "attach": { "to": "stem", "anchor": "front", "align": "bottom" } }
  ],
  "physics": { "body": "static" }
}
```

The source of truth is `stacks/world/public/spec.js` (`validateSpec`,
`resolveSpec`). The browser and the server both run it.

**Axes:** +Y up, +Z front, +X right, in metres. An asset's origin is the
centre of its footprint at ground level.

| Field | Meaning |
|---|---|
| `name` | unique id, `[a-z0-9_-]`, max 40 chars |
| `role` | free text (`building`, `tree`, `prop`…), for Hermes and future behaviours |
| `placement.near` | a landmark name from the world's `landmarks`. With no `offset`, the asset stands just outside the landmark's edge |
| `placement.at` | `[x, z]` instead of `near` |
| `placement.offset` | `[x, y, z]` added to the landmark or `at`. `y` > 0 drops an object from the sky |
| `placement.rotate_y` | degrees, turns the whole asset |
| `parts[].shape` | `box` (`size: [x,y,z]`), `sphere` (`radius`), `cylinder` / `cone` (`radius`, `height`). Any dimension 0.02–60 m. v2 adds `mesh`, `extrude`, `lathe`, `tube`, `instances` ([Spec v2](#spec-v2-generated-geometry)). Max 256 parts (v1: 64) within the [budgets](#budgets) |
| `parts[].repeat` | v2: many copies of this part in one draw call ([repeat](#repeat)) |
| `parts[].scale` | `[x, y, z]`, stretches the part (a squashed sphere for a mushroom cap) |
| `parts[].rotation` | `[x, y, z]` degrees. Attachment ignores it: a rotated part attaches as if unrotated |
| `parts[].color` | `#rrggbb` |
| `parts[].attach` | `{to, anchor, align?, offset?}`. `to` must be a part listed **earlier**. `anchor`: `top` `bottom` `front` `back` `left` `right` `center`. `align` (side anchors): `bottom` / `top` / `center` |
| `parts[].at` | `[x, y, z]` local position, instead of `attach`. With neither, the part rests on the ground |
| `physics.body` | `static` (default) or `dynamic` (falls, can be pushed) |
| `physics.material` | `wood` `stone` `metal` `rubber` `ice` `default`: density, friction, bounciness |
| `physics.mass` / `friction` / `bounciness` | overrides. `mass` (kg) sets density from total volume |
| `destroyed` | `{at: ISO time, by?}`, set by the server when the asset is shot to pieces (or by worldsmith's `remove_asset`). The asset stays in the file but isn't built. Remove it (or `/restore`) to bring the asset back |
| `parts[].visible` / `parts[].collider` | `false` = collider only / looks only ([Blob meshes](#blob-meshes)) |
| `created_by` | optional short id (`[a-z0-9_-]`, max 40) of whoever made it. worldsmith stamps `"hermes"`; `/api/describe` shows it. Absent = seed or hand-made |

**Colliders:** the part's own primitive (cuboid, ball, cylinder, cone). When a
non-uniform `scale` turns it into an ellipsoid or an oval, the collider is a
convex hull of the rendered vertices. Dynamic bodies have CCD on, so small
fast objects don't tunnel through thin parts. Generated parts: see
[Spec v2](#physics-and-shooting).

**World document:** `{ name, spawn: {at: [x,y,z], yaw}, landmarks: {name:
{at: [x,z], radius?, kind}}, assets: [spec…] }`. Landmark kinds that draw
something: `pond`, `plaza`, `path` (discs of `radius`). `marker` is a named
point only.

## Spec v2: generated geometry

v1 parts are four primitives placed one by one, which is fine for a
mushroom house and hopeless for a maze (150+ walls, past the part cap and
past what a model writes reliably) or anything mathematical. v2 adds
parts that carry **generated geometry**, and is designed as a compilation
target for code: a short script (see `stacks/world/examples/gen/`) computes
vertices, a grid or a list of copies and emits one spec. Hand-written specs
get expressive shortcuts too (`repeat`, named curves, ASCII grids).

Every v1 spec is a valid v2 spec and resolves to exactly the same numbers.
All of it is validated by `spec.js` with fix-it errors, and generated by
`public/geom.js` (pure, deterministic, no three.js), so the server counts
triangles and computes bounds and volume from exactly the triangles the
browser draws. **No expression strings anywhere**: curves are named with
numeric parameters, or explicit points. A formula becomes points in the
generating script, never `eval` in the browser or server.

**Placement of generated parts.** Their coordinates are part-local. `at`
puts the part's origin (copy 0's origin for `repeat`) exactly there. With
neither `at` nor `attach`, the part keeps its x/z and is lifted so its lowest
point rests on y=0. `attach` works by the part's bounding box, both ways (a
box on top of a lathe, a tube on the side of a box). `rotation` turns the
part about its origin; `scale` stretches it (not on `instances` / grids:
give each copy a scale instead). `color` is the fallback colour.

### mesh

The universal target: any surface. `vertices` `[[x,y,z],...]` (≤ 30 000,
|coord| ≤ 100 m), `faces` `[[i,j,k],...]` or quads `[[i,j,k,l],...]`
indexing from 0. Optional `colors` (one `#rrggbb` per vertex) or
`face_colors` (one per face). Max 20 000 triangles per part.

```json
{ "id": "tri", "shape": "mesh", "at": [0, 0, 0],
  "vertices": [[0,0,0], [1,0,0], [0,1,0], [0,0,1]],
  "faces": [[0,2,1], [0,1,3], [0,3,2], [1,2,3]],
  "colors": ["#ff0000", "#00ff00", "#0000ff", "#ffffff"] }
```

Winding: counter-clockwise seen from outside is "right", but generated
surfaces are drawn double-sided, so a backwards face still shows. Round
coordinates to ~3 decimals: it halves the JSON.

### extrude

Two forms. **Polygon:** a footprint `[[x, z], ...]` (3–200 points, any
winding, concave fine, must not cross itself) pulled up from y=0 to
`height`. **ASCII grid:** walls from a picture.

```json
{ "id": "walls", "shape": "extrude", "cell": 1.6, "height": 2.2,
  "grid": ["o#o#o", "#   #", "o o#o", "#   #", "o#o#o"],
  "colors": {"#": "#3f7d4a", "o": "#d8c9a3"}, "heights": {"o": 2.6} }
```

Rows run back (−Z) to front (+Z), columns left (−X) to right (+X), centred
on the part origin; up to 128×128. Solid characters are `#`, or the keys of
`colors` / `heights` when given (per-character colour and height: towers,
voxel art). Runs of the same character are merged into boxes (a 31×31 maze
→ 510 boxes), rendered as one InstancedMesh with one cuboid collider each.

### lathe

A profile `[[radius, y], ...]` (2–200 points, bottom to top) revolved
around +Y with `segments` (3–64, default 12) and optional `angle` (< 360
leaves a wedge open). A point with radius 0 sits on the axis: that is how
you close a bottom or a top (no automatic caps, so a vase stays open).
`gradient: ["#a", "#b"]` colours along the profile.

```json
{ "id": "vase", "shape": "lathe", "segments": 16, "gradient": ["#e8d8b8", "#a0704a"],
  "profile": [[0,0], [0.6,0], [0.9,0.8], [0.4,1.6], [0.5,2]] }
```

### tube

A ring of `segments` (3–32, default 8) swept along a curve with `radius`
(optional `radius_end` tapers, `gradient` colours along the length).
Parallel-transport frames, so no sudden twists; closed curves join without
a seam and have no caps, open ones get flat caps. `samples` (2–2000) sets
how finely a named curve is sampled.

```json
{ "id": "knot", "shape": "tube", "radius": 0.32, "segments": 8, "samples": 600,
  "curve": { "type": "torus_knot", "p": 3, "q": 7, "radius": 2.4, "minor": 0.9 },
  "gradient": ["#ff3cac", "#2b86c5"] }
```

**Curves** (used by `tube` and `repeat: curve`):

| `curve` | Params | Shape |
|---|---|---|
| `{"points": [[x,y,z], ...], "closed"?: bool}` | 2–2000 points | your own polyline |
| `circle` | `radius` | flat ring in the XZ plane |
| `helix` | `radius`, `height`, `turns` (3) | coil up +Y from y=0 |
| `spiral` | `radius`, `turns` (3), `height` (0) | Archimedean spiral, radius 0 → `radius` |
| `torus_knot` | `radius`, `minor` (0.4 × radius), `p` (2), `q` (3) | (p, q) knot standing in the XY plane, facing front |
| `lissajous` | `size` [x,y,z], `a` `b` `c` (3, 2, 5), `phase` (90°) | 3D Lissajous figure |

### instances

One shape, many copies, one draw call. `of` is the shape (any primitive,
`mesh`, `lathe`, `tube` or polygon `extrude`, without position fields),
`items` the copies (1–5000): `{at, rotation?, scale? (number or [x,y,z]),
color?}`, in part coordinates.

```json
{ "id": "voxels", "shape": "instances", "of": {"shape": "box", "size": [0.36, 0.36, 0.36]},
  "items": [{"at": [0, 0.2, 0], "color": "#ff0055"}, {"at": [0.4, 0.2, 0], "scale": 0.5}] }
```

Copies cost no unique triangles (only drawn ones), and each gets its own
collider (a cuboid for boxes; a convex hull for generated shapes).

### repeat

Any primitive or generated part (not `instances` / grids) can carry
`repeat`; it becomes an InstancedMesh of copies of that part.

| `mode` | Fields | Copies |
|---|---|---|
| `linear` | `count`, `step` [x,y,z] | copy k at k × step (copy 0 where the part would be) |
| `grid` | `count` [nx, ny, nz], `step` [x,y,z] | a block of copies from copy 0 |
| `radial` | `count`, `radius`, `axis` (y), `start`/`end` (0 / +360°), `face` (true) | around the part's position; `face` turns each copy so its front faces out |
| `curve` | `count`, `curve`, `align` (false) | evenly along a curve (explicit points: by arc length); `align` turns each copy's +Y along the curve |

All modes take `rotate_step` [x,y,z] (degrees added per copy, about the
copy's own origin), `scale_step` (each copy = previous × it, 0.5–2), and
`colors` (cycled) or `gradient` [start, end]. Copies multiply: a polygon
step with `rotate_step` turns about its own origin, so a wedge whose
footprint starts 0.55 m out from the origin makes a spiral staircase
(`examples/staircase.json`). With `attach`, the whole set is attached as one
block.

### Budgets

v1 capped parts at 64. v2 caps what actually costs a phone, per asset
(`LIMITS` in `spec.js`, shared by browser and server):

| | Per asset | Why |
|---|---|---|
| parts | 256 | (v1: 64) one Object3D and at least one collider each |
| unique triangles | 50 000 (20 000 per generated part) | memory, upload, trimesh colliders |
| instance copies | 5 000 (instances + repeat + grid boxes) | colliders, matrices |
| drawn triangles | 300 000 (copies × their shape) | per-frame vertex work |
| dynamic colliders | 256 | a `dynamic` body with thousands of colliders is slow to simulate |

World-wide soft caps (env, see [Shooting](#shooting) table): 800 000 unique
triangles (400 000 until 2026-12; a curve piece is ~15 000, the older ones
~48 000), 20 000 instances, 2 000 000 drawn triangles across everything
standing. A write that would cross one is refused with the numbers; the
world itself still loads. Only a write that ADDS counts: replacing an asset
with one that is no bigger (a move) and a soft delete always pass, also in
a world that is over a cap, so the agent can still tidy up there. `/api/validate`, the write responses and
`/api/describe` report `triangles`, `instances` and `drawn_triangles`, and
describe has `limits` and `totals`.

### Storage: blobs

A 20 000-triangle mesh is ~1 MB of JSON. Inlined into `world.json` that
would be re-read, re-validated and re-sent to every client on every world
change, push the file into GC-by-size territory, and make each reload
stringify megabytes. So:

- Spec bodies may be up to **4 MB**.
- On write, any part whose bulk fields (`vertices`, `faces`, `colors`,
  `face_colors`, `items`, `of`, `grid`, `polygon`, `profile`, `curve`)
  together exceed 1 KB has them moved into a **content-addressed blob**,
  `data/blobs/<sha256>.json`, and the stored part says `"blob": "<hash>"`
  (merged back in on read; the part's own fields win). `world.json` stays a
  few KB per asset; the same data is stored once however many assets use it.
- `GET /api/blobs/:hash` serves it with `Cache-Control: immutable`: a client
  fetches each blob once, ever. The incremental reload keys on the hash, so
  an unchanged 20k-triangle asset costs nothing on reload.
- `POST /api/blobs` uploads one ahead of time (optional);
  `GET /api/assets/:name?inline=1` gives the spec back with data inline, to
  edit and PUT. A PUT with blob refs works as long as the blobs exist.
- **GC:** the existing GC also deletes blob files that nothing in
  `world.json` references (destroyed assets count) once they are older than
  `WORLD_BLOB_GRACE_S` (1 h, so an uploaded-but-not-yet-used blob survives).
  Graveyard lines store the data **inline**, so the graveyard stays
  self-contained and blob GC never looks into it; restore from the
  graveyard re-creates the blob.
- Previews: the server inlines blobs before sending a spec to the renderer
  (the preview page has no blob store).

Why not just raise the limits and keep everything inline: the world file
is the hand-editable, watched source of truth, and every client refetches
it on every change. Big immutable data belongs next to it, not in it.

### Physics and shooting

- **Colliders:** a generated mesh is a **trimesh when static** (exact: you
  walk into a vase's mouth, under a knot's loops, up a staircase) and a
  **convex hull when dynamic** (Rapier can't simulate a moving trimesh
  well; hull input is subsampled to ≤ 600 points). Instance copies get their
  primitive (a cuboid per maze wall) or a convex hull of their shape,
  shared between same-scale copies. Static assets are the sweet spot; a
  `dynamic` one is limited to 256 colliders.
- **HP / mass:** volume of a generated part = |signed volume| of its mesh,
  clamped to its bounding box (exact for closed surfaces; open sheets just
  get something smaller). Instances = sum of their copies. `mass` sets
  density from that volume as before.
- **Explosions** degrade gracefully: up to 24 sampled copies per instances
  part fly as debris (sharing one ref-counted geometry), the rest vanish in
  the blast; a generated mesh splits into 6 slabs along its longest axis,
  each with a small hull.

### Performance

- One InstancedMesh per instances / repeat / grid part (one draw call
  whatever the count), merged grid walls, no per-frame allocations added.
- The client resolves the world first **without** geometry (keys only) and
  generates vertex arrays only for assets that actually rebuild; `spec.js`
  also caches generated geometry by content (48 entries). The server never
  keeps vertex arrays (`geometry: false`), only counts and bounds.
- Measured in headless Edge on SwiftShader (a CPU renderer, so absolute
  numbers are far below any phone GPU; the ratios are what matter), 1280×720,
  all six showcase assets placed next to the seed world: ~11 fps looking at
  the empty meadow, ~11 fps looking at the maze or the 1 862-cube gyroid,
  11.5 fps with everything in view. A 5 000-instance stress asset (5 000
  cuboid colliders) built in ~130 ms after the POST returned; physics step
  1.1 ms; framed full-screen it took SwiftShader from 10.9 to 6.2 fps
  (7.1 without its shadow pass) — that is CPU vertex work, which a phone GPU
  does in hardware. Not measured on a real phone yet.

### Examples and generators

`stacks/world/examples/` holds six showcase specs (not in the seed world):

| File | Shows | Made by |
|---|---|---|
| `maze.json` | 15×15 maze, `extrude` grid with pillars (510 boxes) | `gen/maze.py` (recipe: recursive backtracker, seeded) |
| `gyroid.json` | gyroid voxel sculpture, `instances` (1 862 cubes, height rainbow) | `gen/gyroid.py` |
| `klein.json` | figure-8 Klein bottle, `mesh` with per-vertex colours (6 144 triangles) | `gen/klein.py` |
| `knot.json` | (3, 7) torus-knot `tube` on a star `extrude` plinth | hand-written |
| `minaret.json` | `lathe` tower + `repeat: radial` merlons and windows | hand-written |
| `staircase.json` | walkable spiral stair: wedge `extrude` × `repeat` with `rotate_step`, `tube` helix rail | hand-written |

```bash
cd stacks/world/examples
python gen/maze.py maze.json        # regenerate (deterministic)
curl -s -XPOST -H "$T" $B/api/assets --data-binary @maze.json
```

The generators are thin wrappers over the **reference recipes** in
`gen/recipes/` (the ready-made objects that used to ship in the agent's
library, see [tools, not templates](#code-mode-tools-not-templates)), which
run on the agent's toolkit — run them from a repo checkout. The recipes are
not in the agent's skill or sandbox. What such code targets: `mesh` for any f(u, v)
surface, `instances` for voxels, swarms and scatter, an `extrude` grid for
anything maze- or floor-plan-like, `tube` with explicit `points` for any
space curve; keep within the budgets above and let the server do the blob
storage.

## Code mode

> **Retired from Hermes (2026-12):** the agent now only has vibe mode
> (["Vibe mode: draw_curves"](#vibe-mode-draw_curves)). build_from_code and the file tools
> remain in worldsmith as internal helpers (draw_curves runs through the same
> runner, validation and preview path); this section documents that machinery.

Hand-writing coordinates is where a local model fails most: the live eval's
"impressive lighthouse" came out with 5 parts, and a maze is 200+ walls no
model types reliably. Code mode lets the agent write an **algorithm** instead:
a short Python script that computes the geometry and emits one spec.

### Code mode: build_from_code

```
Hermes (coder-30b)
  tool_call mcp__worldsmith__build_from_code(name, code, intent, brief, place?)
        │
        ▼
  worldsmith ── saves gen/<name>.py ── static check (syntax, worldgen imports) ──┐
        │  POST /run {name, code, timeout_s}   (internal network "worldgen")     │ refused: fix-it
        ▼                                                                         │ errors, nothing runs
  worldgen-runner: python3 <job>/<name>.py, toolkit ro, WORLDGEN_OUT=<job>/out
        │  -> {spec_json} | {error, trimmed traceback, line}
        ▼
  worldsmith: gen/<name>.spec.json -> validate (+ anti-copy) -> contact sheet -> vlm-8b score
        └─ place=true and score >= 5 (or force): POST /api/assets (or PUT for its own name)
  <- compact text: BUILT/FAILED line, MEDIA:... line, critique, next step
```

**Why** (2026-11 diagnosis of the live code-mode evals, 0/2 at 720 s and a
1200 s bake-off timeout): each coder-30b turn on the 2070S took 87, 136,
284, 334, 335 s — growing with the context, since the MoE experts run on
the CPU and each turn re-processes the prompt — and the file flow (write
the script, run it, preview by name, place by name) needed 8–12 turns. On
top, the model called `mcp_worldsmith_*` names that don't exist (the
runtime names are `mcp__worldsmith__*`, deferred behind `tool_call` —
docs/hermes.md "Tool deferral"), and wrote the script with the gateway's
`write_file` to `/opt/data/reports/world/gen/` where its sandbox command
never ran it. When a script did run, its "maze" was `(i + j) % 3 == 0` —
a decorative pattern, not an algorithm. `build_from_code` makes one build
round one model turn with no paths at all, and the slimmed skill (8 KB, was
27.6 KB) asks for a PLAN that names the algorithm first.

The result is text, not JSON: `BUILT <name>: N parts, W x H x D m; PLACED…`
or `FAILED at <check|run|spec|validate|preview|place>: <error>` with the
trimmed traceback (the model's own frames + the raising one + the
exception; paths shortened to `<name>.py` / `worldgen/<module>.py`), then
the `MEDIA:` line, the critique and `next:`. `place=true` places from
`WORLDSMITH_PLACE_MIN_SCORE` (5) up or with `force=true`; a name the agent
already built is replaced (update), anyone else's is refused. Without
`place`, `place_from_file(name)` places exactly the last build (its
spec_hash matches, so no re-render). The code is kept as `gen/<name>.py`
and on the gallery (`<name>.gen.py.txt`), which is what the eval's
`own_code` check reads. The `*_from_file` tools (script run in the agent's
own sandbox) still work, as the fallback when the runner is down.

### Runner security

`worldgen-runner` (stacks/world/runner, `worldgen-runner:local`) executes
model-written code, so it gets nothing worth taking and nowhere to go:

- **Network:** only on the compose network `worldgen`, declared
  `internal: true` — Docker gives it no gateway, so no internet, no LAN, no
  snibbly, and not the world server or the renderer (they're on `default`
  only). Its one neighbour is worldsmith, whose MCP port refuses requests
  from the runner's address (`DenyPeers` middleware, address re-resolved
  from the name `worldgen-runner` every 30 s), so the code can't call the
  build tools itself. No published ports. (`network_mode: none` would also
  cut worldsmith off, and giving worldsmith the docker socket to
  `docker run --network none` per job would make it root-equivalent.)
- **No secrets:** no `env_file`, no WORLD_TOKEN or VLM key; the script's
  own env is rebuilt from scratch (PATH, PYTHONPATH=toolkit, WORLDGEN_OUT,
  HOME/TMPDIR = its job dir).
- **Filesystem:** read-only rootfs; a 64 MB tmpfs `/tmp` for job dirs
  (deleted after every job); the toolkit mounted read-only from
  `/opt/stacks/hermes/data/skills/homelab/world-builder/scripts/worldgen`
  (the live skill converge syncs, so a toolkit change needs no rebuild).
  The reference recipes aren't in the image or the mount.
- **Process:** uid 10001, `cap_drop: ALL`, `no-new-privileges`,
  64 pids, 1 CPU, 1 GB (cgroup; `deploy.resources.limits`). Per job: one at a time, 60 s
  wall clock (`WORLDSMITH_RUN_TIMEOUT_S`), then the whole process session
  is killed, RLIMIT_AS 1.5 GB / CPU / 16 MB file size, and afterwards every
  other process of uid 10001 is killed too (a double-forked leftover can't
  tamper with the next job). Spec output is capped at the world's 4 MB.
- **Before it runs:** worldsmith parses the code (`ast`) and refuses
  syntax errors and any import from `worldgen` that isn't a toolkit module
  (the old presets) or from `recipes`, including `importlib` strings.

Tests: `stacks/world/runner/test_runner.py` runs the real runner (subprocess,
no Docker: good script, crash, timeout, oversize, wrong name, env without
secrets, HTTP protocol) and checks these compose/Dockerfile settings;
`stacks/world/worldsmith/test_worldsmith.py` covers build_from_code against
a fake runner, world and VLM.

### The file flow (older, still supported)

```
Hermes (coder-30b)                     sandbox container (terminal.backend: docker)
  terminal: script at /reports/world/gen/x.py, python3 /reports/world/gen/x.py
                                           imports worldgen from /opt/data/skills/... (ro)
                                           spec.write() -> /reports/world/gen/x.spec.json (+ x.py kept)
  mcp__worldsmith__preview_from_file("x") ─▶ worldsmith reads /previews/gen/x.spec.json
                                           (same host dir: /opt/stacks/hermes/reports/world/gen)
                                           validate -> contact sheet -> vlm-8b score
  mcp__worldsmith__place_from_file("x")  ─▶  POST /api/assets (blob storage for the bulk data)
```

**The toolkit** lives in the skill:
`stacks/hermes/skills/homelab/world-builder/scripts/worldgen/` (converge
installs it into `data/skills/homelab/`, which the sandbox mounts read-only
at `/opt/data/skills`, and worldgen-runner mounts read-only at the same
path). Small, documented modules of **tools** — the agent
supplies the subject, the numbers and the formulas:

| Module | What |
|---|---|
| `spec` | part constructors, `asset()`, `write()` (rounds to 3 decimals, checks the budgets below **before** worldsmith sees it, exits with fix-it text, keeps the script beside the spec), colours, rotations (`align_y`, `frame`, `segment`) in three.js XYZ order, `split_mesh` for meshes over the per-part cap |
| `geometry` | `parametric_surface(f(u, v), ranges, res)` for the agent's own formula, `heightfield(h(x, z))`, `sample_curve(f(t))`, `resample`/`fit` (arc length, ≤ 2000 points, scaled into a box); `mesh_from_arrays` (splits over 20 000 triangles), `tube_from_points` (resampled under the point *and* triangle caps), checked `lathe` / `extrude_polygon`; vertex transforms (translate, scale, rotate, rotate_axis, mirror with winding fix, matrix, merge, ground, normalise); `ring` / `grid_points` / `scatter` positions |
| `blob` | SDF modelling: sphere, ellipsoid, capsule (tapered), rounded box, cylinder, cone (frustum), torus, and `custom(fn, lo, hi)` fields; smooth union / subtraction / intersection; marching cubes (pure-Python surface nets fallback), decimation to a triangle budget, colour per source piece or by function, invisible colliders from the source pieces ([below](#blob-meshes)) |
| `lsystem` | rewriter (deterministic or seeded-stochastic rules) + 3D turtle for the agent's own axiom and rules -> plain segments/tips, `to_parts` as instances |
| `noise` | seeded value / Perlin (2D/3D, numpy-array-safe, so usable inside blob fields) / simplex 2D, fbm, ridged, `rng(seed)` |
| `grid` | a 2D cell grid the agent's algorithm fills: rect/line/disc, neighbours, flood fill, connected regions -> `extrude` part or instance positions |
| `color` | palettes from hue maths (analogous, triad, tetrad, split, complement, monochrome), gradients/ramps, shade, jitter |

### Code mode: tools, not templates

Until this change the library also shipped finished objects —
`creatures.animal("cat")`, `architecture.lighthouse()`, `maze.maze_spec()`,
a Klein bottle, a gyroid, named fractals — and the live eval showed the
agent doing exactly what that invites: "build a cat" became
`creatures.animal("cat")`, "build a maze" became `maze.maze_spec(...)`, and
an earlier round rebuilt the showcase Klein bottle triangle for triangle
(the same 6 184 triangles; most likely through `get_asset` on that asset).
That measures nothing of the local model's own design ability, which is the
point of the exercise. So: **the agent gets tools to create shapes, and no
shapes to copy from.**

- The skill's toolkit is subject-agnostic. The finished objects moved to
  **reference recipes** in `stacks/world/examples/gen/recipes/` — not under
  `stacks/hermes/skills/`, so converge never puts them in the agent's skills
  dir or sandbox. They regenerate the showcase specs byte for byte and serve
  as human reference / bake-off baselines.
- `SKILL.md` teaches **method**: study the subject (silhouette, proportions
  in numbers, characteristic features, written into the brief), decompose,
  pick a technique, write the script, preview, read the critique, edit the
  code. Its worked examples show techniques on deliberately abstract
  subjects (a pebble stack in SDF, an invented ribbon formula, an L-system
  with made-up rules, a noise boulder, a random-walk grid) — no benchmark
  subject (maze, knot, Klein bottle, gyroid, stair, minaret, any animal,
  ...) appears anywhere in the skill; `test_worldgen.py` greps the whole
  skill tree for them, and runs every worked example.
- [Anti-copy](#anti-copy) in worldsmith, and an originality check in the
  nightly eval (docs/hermes.md "Nightly eval").

What went where (borderline -> removed):

| Was in the toolkit | Now | Why |
|---|---|---|
| `spec` (parts, budgets, write, colours, rotations) | toolkit | generic bookkeeping |
| `surfaces.param_mesh`, `heightfield` | toolkit `geometry` | the agent supplies f(u, v) / h(x, z) |
| `curves.resample`, `fit` | toolkit `geometry` | generic curve handling; `sample_curve(f(t))` added |
| `patterns.ring`, `scatter` | toolkit `geometry` | positions, no subject |
| `fractals.lsystem`, `turtle` | toolkit `lsystem` (`expand`, `turtle`, `to_parts`) | the engine; rules come from the agent |
| `blob` primitives, ops, meshing, colliders | toolkit `blob` (+ cylinder, cone, custom fields) | SDF modelling tools |
| `blob.snowman()` | recipe (`recipes/creatures.py`) | a finished object; replaced by an abstract `demo()` |
| `creatures` (quadruped/biped/bird/fish templates, cat/horse/dog/giraffe/fox/penguin/robin/goldfish presets) | recipe | templates are the copy problem itself; "cat" is a benchmark prompt |
| `architecture` (tower, lighthouse, castle wall, temple, bridge) | recipe | finished buildings; "lighthouse" is a benchmark prompt |
| `maze` (backtracker, Prim's, `maze_spec`) | recipe | a maze is a benchmark prompt: the agent writes the carving itself; the toolkit's `grid` gives it storage, flood fill and extrusion |
| `fractals.menger_*`, `sierpinski_*`, `FERN`/`TREE`/`BUSH`, `fractal_spec` | recipe | named fractals and named plants |
| `surfaces.torus`, `klein`, `mobius`, `seashell`, `wave_terrain`, `terrain_colors`, `gyroid`, `surface_spec` | recipe | named formulas: the agent writes the formula |
| `curves.lorenz`, `torus_knot`, `lissajous`, `helix`, `rose`, `spiral`, `curve_spec` | recipe | named curves (knot = benchmark) |
| `patterns.phyllotaxis`, `galaxy`, `spiral`, `pattern_spec` | recipe | named patterns |
| `noise`, `grid`, `color` | toolkit (new) | generic engines the removed presets used to hide inside them |

### Anti-copy

worldsmith (`stacks/world/worldsmith/worldsmith.py`):

- `get_asset(name)` returns the full spec only for assets with
  `created_by: "hermes"`. For anything else (seed world, showcase,
  hand-made) it returns name, role, creator, and the server's summary
  (parts, triangles, instances, `at`, `size`, `bbox`) — no parts, no blob
  refs. `force=true` (the user asked to change that exact asset) returns
  the stored spec with a note that it may only go back to `update_asset` for
  the same asset. `describe_world` / `list_assets` never carried geometry
  (tested).
- Every spec-taking tool refuses a spec that **reuses another asset's
  stored geometry**: worldsmith reads the stored world (`GET /api/world`),
  collects the blob hashes of every asset not built by Hermes (plus the hash
  of any inline bulk data over 1 KB, the server's blob threshold), and
  checks each part of the new spec — a `blob` ref, or the sha256 of its
  inline bulk fields computed exactly like `server.mjs` `blobText` (spec.js
  `BULK_KEYS` order, JSON with whole floats as ints; a test checks it
  against node). Pasting the vertices inline therefore fails the same way
  as copying the ref. The refusal: `"this spec reuses another asset's
  geometry: build it yourself"`, per-part errors naming the source asset,
  and a `next` saying to design it from scratch. A forced update of a
  non-Hermes asset may keep that asset's own geometry. The check fails open
  if the world document can't be read (the write fails anyway then).

**worldsmith's file tools** take only the asset **name**; the path is built
by worldsmith (`PREVIEW_DIR/gen/<name>.spec.json`) and checked: the asset-name
regex (no `/`, no `..`), the file must be a regular file (symlinks refused,
opened with `O_NOFOLLOW`) that resolves inside `gen/`, at most
`WORLDSMITH_MAX_FILE_BYTES` (4 MB = the world server's request limit; a
bigger file could never be placed). Why so strict: model-run code can write
that directory, and worldsmith holds the world token — a symlink to
`/proc/self/environ` must never be read back into an error message. Errors
come back as fix-it text aimed at the script ("no /reports/world/gen/x.spec.json:
run your script first (python3 /reports/world/gen/x.py) ...", "fix your
script ... so these errors go away").

| Tool | What |
|---|---|
| `validate_file(name)` | the world's validation of the file, plus its summary |
| `preview_from_file(name, intent, brief, views)` | `render_preview` of the file; `next` says to edit the **script**, rerun it and preview again while the score is below 7 |
| `place_from_file(name, intent, brief)` | places it (`created_by: "hermes"`); if this exact version (content hash) wasn't previewed yet, previews + critiques it first and returns the picture and score with the result |
| `update_from_file(name, force)` | full replace of an asset you built from the re-generated file |

The script itself is copied next to the previews as `<name>.gen.py.txt`
(`.txt` so nginx shows it instead of downloading it) and the gallery card
links it as **generator**. worldsmith keeps the newest
`WORLDSMITH_GEN_KEEP` (100) spec files in `gen/`; the eval sweep deletes a
swept `eval_*` asset's generated files so the next night must generate
again. The hand-written JSON path is unchanged for small things.

### Blob meshes

`blob.Blob` sums signed-distance primitives with polynomial smooth-min
(`k` = how far a blend reaches, in metres), samples the field on a grid and
meshes the zero surface: scikit-image's marching cubes when the sandbox has
numpy + scikit-image, else a pure-Python **surface nets** mesher (one vertex
per sign-changing cell, one quad per sign-changing edge; closed surfaces, a
coarser default grid). Vertex clustering then brings it under a triangle
budget (default 3000-3500 for an animal, ~100 KB of JSON): the facets it
leaves are the low-poly look. Each face takes the colour of the primitive
nearest its centroid; a colour may be a function of position (a pale belly,
bands, speckle from `noise`).

**Colliders from the source primitives.** A marching-cubes mesh as a trimesh
collider would work for a static asset but is thousands of triangles of
physics for a cat, and a dynamic one would get one convex hull of the whole
animal. So `blob.parts()` emits the mesh with `"collider": false` and one
invisible primitive part (`"visible": false`) per blob primitive: spheres,
ellipsoids (a scaled sphere, which main.js already turns into a hull),
capsules as cylinders, boxes. Details (ears, eyes, whiskers) opt out with
`collider=False`; a torus has no primitive and relies on the rest. That
needed two small spec fields, which any part can use (`spec.js`):

| Field | Meaning |
|---|---|
| `visible: false` | collider only: built (and colliding) but not drawn, no debris when shot. Its volume doesn't count toward HP / mass (it stands in for a visible part's volume) |
| `collider: false` | looks only: drawn, no collider (also for leaves, star dust; doesn't count toward a dynamic body's collider cap) |

Both false is an error; a dynamic body needs at least one collider.

**Timings** (measured on the recipes, which use the same meshing; Windows
desktop, Python 3.12, whole `__main__` run including interpreter start;
numpy 2.5.5 + scikit-image 0.26.0 vs pure Python):
maze/castle/fern/Lorenz/seashell/Menger 0.1-0.4 s either way; cat 1.3 s vs
1.9 s, horse 1.4 s vs 2.4 s, giraffe 0.9 s vs 1.5 s. The pure path is
coarser (34-40 cells along the longest side instead of 72-96: ~2.7-3.1 k
instead of ~3.7 k triangles after clustering; the cat's nose and the thin
tail tip get lost) but still reads as the animal. The Hermes sandbox
container is a different machine; expect the same order of magnitude.

### The sandbox image

The default sandbox image (`nousresearch/hermes-sandbox:desktop`) has Python
3.13 but no numpy / scikit-image. `stacks/hermes/sandbox/Dockerfile` is that
image (pinned by release tag + index digest) plus pinned numpy, scipy and
scikit-image, nothing else. Hermes's config key is **`terminal.docker_image`**
(hermes-agent at the pinned ref c4ad213: `hermes_cli/config_defaults.py`
line 337 `"docker_image": DEFAULT_SANDBOX_IMAGE`, line 13
`DEFAULT_SANDBOX_IMAGE = "nousresearch/hermes-sandbox:desktop"`; the docker
backend recreates its persistent sandbox container when an explicitly set
image differs from the running one, `tools/environments/docker.py` lines
938-971, keeping `/root` and `/workspace`, which are host directories; the env var `TERMINAL_DOCKER_IMAGE` is the same setting). It is
built locally like hermes-agent and set by hand; steps in docs/hermes.md
"World builder". Without it everything works on the pure-Python path.

## SDF parts

**Status:** in the Hermes skill since 2026-12 as `build_sdf` (below);
bake-off numbers pending.

Code mode measured badly with coder-30b: in 11 generator scripts it never
called the toolkit's curves, surfaces, blobs, L-systems or noise, and
hand-placed 10–20 boxes instead (handoff 2026-11-30). An SDF asset needs no
parts and no positions: **one signed-distance function is the whole
shape**. The vocabulary is small (about 15 primitives and operators, plus
GLSL maths) and all over the model's training data (Shadertoy).

`worldgen/sdf.py` (in the toolkit, so the runner has it) compiles a formula
written in a small language (Python syntax, GLSL/Shadertoy names; the
module docstring is the full reference) **twice from one source**:

- **numpy** → field sampled on a grid → marching cubes → clustered to a
  low-poly `mesh` part (~3–4 k triangles). This is the collider, the
  far-LOD, the debris and the `render="mesh"` look.
- **GLSL** → an `sdf` part the client raymarches live: a box drawn
  back-face-only, one ray per pixel, real depth (it intersects other
  objects correctly), lit like `MeshStandardMaterial` (hemisphere + sun,
  Lambert), scene fog, animated by `t` (seconds). Shadows come from the
  hidden stand-in mesh, drawn into the shadow map only.

The primitives library (`sdSphere`, `sdBox`, `smin`, `twist`, `repeat`,
`noise`, `fbm`…) is written **in the language itself**, so the numpy and
GLSL versions cannot drift. It holds generic maths only: no objects.

```python
from worldgen import sdf as F, spec as S
parts = F.parts(code, bounds=[[-1, 0, -1], [1, 5, 1]], render="shader")
S.write(S.asset("name", parts, near="plaza"))
```

`render`: `"mesh"` (one mesh part, its own collider), `"shader"` (the
`sdf` part + the mesh hidden as collider/shadow/LOD/debris, linked by the
sdf part's `mesh` field), `"both"` (both visible, for comparisons).
`F.check(code, bounds)` reports problems without building: NaN/infinite
values, an empty or full bounds box, the shape cut off by the bounds, and
"distance overestimates" (twist/bend/scaling), with the factor to multiply
by; the measured overestimate also sets the part's raymarch `step`.

**Safety.** The formula never runs as Python: the compiler walks the AST,
allows assignments, `for i in range(N)` (N ≤ 16, nested product ≤ 64), `a if c
else b`, calls to the library and user helpers defined above their use (no
recursion), and nothing else (no imports, attributes other than swizzles,
strings, lists, while, if-blocks). Errors name the line and the fix ("did
you mean sdBox?", "no if-blocks: use `a if cond else b`"). On the world
side, `spec.js` `sdfGlslErrors` accepts only what the compiler emits:
`v_`/`f_`-prefixed names, a fixed list of GLSL built-ins, bounded loops of
the exact emitted form, no preprocessor, uniforms, textures, `discard` or
`gl_` names. `glsl` is a bulk field (blob storage like `vertices`).

**Client cost.** Phones march 64 steps, desktops 128. Beyond 20 m (phones)
or 40 m (desktop) an sdf asset shows its stand-in mesh instead
(`SDF_LOD` in main.js). Not yet measured on a real phone.

**Measured (2026-11-30)**, four abstract fixtures in
`stacks/world/examples/gen/sdf_fixtures.py` (outside the agent's reach,
like `recipes/`): a twisted column, a noise-displaced rock, a 3-level
fractal lattice (a loop), an animated ring. Meshing in the real
`worldgen-runner` image (numpy + scikit-image): 0.15 s, 1.1 s, 4.4 s,
0.2 s; 3.0–4.0 k triangles. The raymarched versions keep detail the mesh
loses (the lattice's smallest holes). Preview sheets ~0.25 s each in
headless Edge; the ladybird preview container (SwiftShader, CPU) is not
measured yet.

### Hermes: build_sdf

> **Back in Hermes since 2026-12-02** next to `draw_curves` (the user's pick: the
> intricate SDF pieces were the ones they liked). It now works like vibe mode: no
> vision critique, mechanical warnings hold placement, the description leads with
> the language rules, a `# MEANING:` line is asked for (see "Vibe mode: what the
> traces showed"). The paragraphs below describe the 2026-11 version; the card is a
> short "SDF mode" section in SKILL.md (references/SDF.md is gone).

`mcp__worldsmith__build_sdf(name, formula, bounds, intent, brief, near,
offset, render="shader", color, place, force)`: the model sends only the
formula text and a bounds box. worldsmith checks the plain arguments
(bounds and offset must be numbers, `near` a landmark-shaped name, `render`
one of three words) and wraps the formula, **as a string literal**, in a
fixed five-statement generator script that it runs through the same
`build_from_code` path: isolated runner, validation, contact sheet,
critique, score gate, gallery. A formula error comes back as the
compiler's one line ("line 3 (sdf): unknown function sdBoxx — did you mean
sdBox?"), not a traceback; `check()` warnings (clipping, overestimates)
come back as a `warnings` line.

The skill's SKILL.md has a short "SDF mode" section (when to use it, the
call, syntax rules); the full card is `references/SDF.md`: the steps
(PLAN in at most 6 lines, formula, bounds, read the check), the language,
and tables of primitives and operators. Vocabulary only: no example
objects, no technique recipes.

`stacks/hermes/scripts/sdf_probe.py` measures a model on the card
directly (no agent): card as system prompt, a subject, the formula
checked mechanically, errors fed back for up to 3 rounds. Stateless short
calls, so it isolates "can the model write SDFs" from Hermes's tool
routing. First run on coder-30b looped ("We'll use a simple pattern…"
until the token cap) on the grid-type subject; the probe now sends a
frequency penalty and reports truncation as such.

**coder-30b, 2026-11-30** (7 subjects; maze left to code mode;
`--rounds 4 --fix-warnings`, warnings from the check fed back):

| subject | valid | model time | warnings fed back | what it made |
|---|---|---|---|---|
| knot | yes | 78 s | 2 → 0 | tried a real (3,7) parametric formula, wrong for more than one winding: fragments over a slab; "fixed" by scaling until under the old speck cut (since removed) |
| klein | yes | 76 s | 1 → 0 | two tori side by side, 28 m wide instead of 9 m tall; normal-based rainbow |
| gyroid | yes | 43 s | 1 → 0 | **the real gyroid equation** carved from a box + noise: reads as a gyroid |
| staircase | yes | 132 s | 1 → 1 | 4 steps swallowed by a solid "handrail" cylinder: a column |
| minaret | yes | 140 s | – | 8 boxes + a sphere, correctly stacked, ~8 m not 15 |
| cat | yes | 155 s | 2 → 2 | positioned primitives, legs below the body; fix round broke it |
| horse | no | 134 s | – | `sdCapsule` called with 3 arguments, not fixed in 4 rounds |

Compared with tools-only code mode (no algorithm, unpositioned parts, ~10
min per build): faster, positions right, real maths in 2 of 7, and
concrete warnings fixed in 3 of 5. Still weak: overall size, parts
swallowed or detached, turning a curve into a distance.

## Vibe mode: draw_curves

The user's redirect (2026-12-01): stop preparing the agent for ordinary
objects; let it only **"vibe" geometry** — it defines its own parametric
function and a tool draws it as mesh tubes, "the old Windows pipes
screensaver, but much more curvy and fluid". Every earlier route failed at
*assembly* (sizes, parts touching, floating parts) and at matching a named
object, never at writing maths; a swept curve has nothing to assemble.

### The functions

The model writes, in the `worldgen/sdf.py` formula language (Python syntax,
GLSL names, AST whitelist; `t` = seconds):

```
def curve(i, s):    # required -> vec3: where strand i (0..N-1) passes at s (0..1)
def radius(i, s):   # required -> float: the tube's radius there (0 at a tip is fine)
def color(i, s):    # optional -> vec3 rgb 0..1
```

and calls `mcp__worldsmith__draw_curves(name, code, strands, intent,
density=None, near="plaza", offset=None, place=False)`. The skill
(`world-builder/SKILL.md`, ~6 KB, the whole card) teaches technique, not
shapes: a sum of 2-4 sines per axis with uneven frequencies, amplitude
envelopes along `s`, `i` changing frequencies or tilting whole strands,
noise for drift; a thickness that **wobbles** irregularly (several uneven
sines + noise, own profile per strand, tapers); and `t` inside the phases
of both functions so the paths sway and bulges travel.

### Checks (worldgen/vibe.py)

`vibe.check(code, strands)` samples 400 points per strand. **Problems**
(nothing is built): a compile error, a non-finite value (also at t = 1 s), a
negative radius, every strand a single point, absurd raw numbers.
**Warnings** (built; fed back as concrete fixes, up to 3 rounds): strands
identical, every strand only climbing in y (the plain coil every first probe
produced), jumps in `s`, thickness ratio < 2, fewer than ~6 bulges per strand,
bulges all the same size, one profile shared by every strand, tubes that
swallow the path, paths that don't move (< 2 % of the piece per second) or
jump (> 50 %), a radius that doesn't change with time. No vision critic: it
could not judge abstract shapes, and mechanical feedback is what the model
acts on.

### Fit, density, parts

- **Fit:** the piece is scaled so its box over the whole animation (8
  sample times up to 11 s) is `size` m (25 by default, 5..50; it was a
  fixed 10 m until 2026-12-16), centred, bottom on the ground. The model
  never judges metres; `size` is for "huge" or "small".
- **density** (optional 0..1): rescales every radius by one factor so the
  tubes fill a target share of the box, log scale: 0 = 0.5 % (wire-thin),
  0.5 ~ 4 %, 1 = 30 % (packed); a tube never gets fatter than 15 % of the
  piece. Path and wobble pattern stay the model's. Left out = the model's own
  radius (probe outputs ranged 0.2 %..67 %).
- **Parts:** one hidden `mesh` per strand (the strand's own sides, at
  most ~3 k triangles in all: collider, far level of detail, debris) and
  one **`flow` part** (~4 k triangles, 24..96 rings, 4 or 5 sides per
  strand by thickness): ~7 k a piece. See [Low poly](#low-poly) for the
  numbers before.

### Low poly

Since 2026-12-16 every curve and fractal piece is low poly and larger. The
functions the model writes are unchanged; only how they are drawn is:

| | before | now |
|---|---|---|
| sides per tube | 8 thin / 16 thick | 4 thin / 5 thick (thick = over 0.5 m); fractal sticks 4 (was 6) |
| rings along a strand | 32..400 | 24..96 |
| shading | smooth | flat: the flow part carries `facet: true` and build.js sets `flatShading`, so three derives one normal per triangle from screen-space derivatives and every facet of the moving tube catches the light on its own |
| size | 10 m | 25 m, or the caller's `size` 5..50 |
| triangles a piece | ~15 k (12 k live + 3 k stand-ins) | ~7 k (4 k + up to 3 k); fractals ~9 k (6 k + 3 k) |
| live animation range | 90 m (45 on phones) | 180 m (90 on phones) |

Facets come from the ratio of piece size to rings, so the same triangle
count over a 25 m piece gives metre-sized facets. The stand-in meshes use
the same sides and no more rings than the live tubes, so the far level of
detail keeps the look. A `flow` part without `facet` (anything built
before) still draws smooth. Distance fields (`build_sdf`) are not changed:
their live surface is smooth, and the faceted route there is a static
mesh.

### Flow parts (client)

```
{"id": "vibe", "shape": "flow", "glsl": "...curveMain/radiusMain/colorMain...",
 "strands": 8, "samples": 157, "sides": [16, 8, ...], "frame": [rest normals],
 "size": [x, y, z], "at": [box centre], "collider": false, "meshes": ["vibe_0", ...]}
```

`vibe.py` compiles the functions to GLSL with the fit and density baked in
as full-precision literals (`curveMain(i, s)` = `(f_curve(i, s) - offset) *
scale`; `radiusMain` = `max(f_radius * rk * scale, 0.015)`), so the spec's
3-decimal rounding changes nothing. spec.js checks it with the sdf GLSL
whitelist (same tokens; entry points `curveMain`/`radiusMain`/`colorMain`).
build.js builds a tube template — per vertex only (strand, s, angle, cap)
plus each ring's **rest normal** (parallel transport at t = 0, the `frame`
array) — and injects the evaluation into `MeshStandardMaterial`'s vertex
shader: path and radius at `uTime`, tangent by central difference, the rest
normal projected onto the live ring plane (twist-free while it sways), the
ring around it. Lights, fog and shadows are the standard ones; the depth
material gets the same code, so the **shadow moves** too. main.js draws the
flow part within 90 m (45 m on phones) and the stand-ins beyond; a hit
flashes it via `emissive`; shot apart, the stand-ins are the debris.

### What the traces showed (2026-12-02) and the fixes

The first two Hermes runs in vibe mode (Langfuse on snibbly) produced one
plain grey loop and, for "add something ominous and overwhelming", nothing:

- **Hermes never opened the skill.** Both runs went `tool_search` →
  `draw_curves` without `skill_view("world-builder")`, so the card (waves on
  every axis, wobble, `t`) never reached the model, and `tool_search` shows
  only the first **500 characters** of a description.
- **A misleading compiler error.** if/elif blocks got "line 1 (curve): must
  end with `return <value>`" (the last-statement check ran before the if-block
  message); four identical failures, then it gave up and printed fake
  progress with `execute_code`.
- **Objects, not feelings:** "ominous" became a pyramid, then a tower,
  anchored on an old stacked-box pyramid in the world.
- **Placed with warnings:** `place=true` on round 1 skipped three useful
  warnings, and it told the user the static piece was "animating live".
- A skill Hermes's own end-of-session review wrote (`world_building_3d`:
  stacked-box pyramids, retired tools) sat beside the real card; moved out of
  the live skills dir (`~/hermes-skill-backups/` on ladybird).

Fixes: the rules lead both tool descriptions (inside 500 characters, tested)
and the server instructions (sent every turn); every failure repeats a
language recap; if-blocks name themselves with their line; SOUL.md makes
`skill_view` the first step, bans execute_code / files for the world and
forbids the review loop from writing world skills; the code must start with
`# MEANING: <qualities> -> <what each sets>` (a warning otherwise); and
**placement is held while warnings remain**, round 3 places as it is
(`force=true` skips the hold). The world_vibe eval now also requires
`skill_view` and no `execute_code`.

### Shape meter

`vibe.check` also measures how much the paths wave and returns one line with
every build, e.g. `shape meter: waves x 6 / y 3 / z 5 (want 9+ in total,
every axis > 0); bending variety 1.4 (want > 0.5); bulges per strand 9
(want 6+); sway 4% of its size per s (want 2%..50%)`:

- **waves** = direction reversals of x(s), y(s), z(s) along a strand (median
  strand); fewer than 9 in total warns "the paths barely wave", an axis with 0
  warns that it never turns back;
- **bending variety** = spread / mean of the curvature along a strand: a coil
  or circle bends evenly (< 0.5 warns).

Calibrated on the 40 probe outputs below: the round-1 helices, plain loops
and the eval's loop scored 0-7 reversals and < 0.5 variety; the pieces the
user liked (rounds 3-4: pipes, molten, splash, swell) 9-54 and above 1.

### Meaning numbers

The user's idea (2026-12-02): "words can be encoded and their meanings,
that's what LLMs do: I'd like that somehow expressed in a 3D complex
shape". worldsmith embeds each build's `intent` words with the CLIP text
tower snibbly's vision-mcp already holds (`POST :8097/embed`, CPU,
[docs/vision.md](vision.md#agent-search-vision-mcp)) and
[`worldsmith/meaning.py`](../stacks/world/worldsmith/meaning.py) turns the
512-dim vector into numbers the formula language exposes, all -1..1:

- six **mood scores**, `mood_energy` (calm .. violent), `mood_weight`
  (light .. heavy), `mood_rise` (sinking .. rising), `mood_tangle`
  (smooth .. tangled), `mood_warmth` (cold .. warm), `mood_bright`
  (dark .. bright): the prompt's position between two anchor phrases,
  scaled so the anchors are exactly -1 and +1;
- **`meaning(k)`**, k = 0..15: how much more or less the words resemble
  each of 16 fixed concepts (water, fire, stone, air and wind, growth,
  decay, order, chaos, motion, stillness, love, fear, light, night,
  machine, life) than they resemble them on average (z-scored cosine
  similarities, tanh-squashed).

The fixed generator script passes them in with `F.set_meaning(...)` before
compiling; `mood_*` compile to literals and `meaning(k)` is a prelude
function written in the language itself (round(k) mod 16 as a chain of
`a if c else b`: the language and the GLSL whitelist have no arrays), so
both run identically in numpy and in the client's shader. Without
set_meaning everything is 0, so code that uses them always compiles; an
unreachable service gives zeros and a note in the result. Every result
lists the values (`meaning of "...": mood_energy -0.82, ...` and
`meaning(k): 0 water +0.41, ...`), so the model can steer by them from
round 2 on, and the same code drawn for other words gives another,
related-if-the-meaning-is-related shape. The agent still writes every
function; the numbers are only material.

Calibration (CLIP ViT-B-16 text tower): "something ominous and
overwhelming" -> `mood_bright` -0.63, `mood_weight` +0.26; "a slow, calm
current" -> `mood_energy` -0.82; "a frantic electric storm" -> +0.64;
"grief" -> `mood_rise` -0.51; "a cold winter night" -> `mood_warmth` -0.47.
Fingerprint distance (RMS): ominous ~ "a menacing dark presence" 0.10 vs
ominous ~ "joy" 0.50; calm current ~ "gentle drifting water" 0.21 vs ~
the storm 0.66; "joy" ~ "happiness and laughter" 0.42 vs ~ "grief" 0.61. A
first version projected the centred vector on 16 random directions: it did
not track meaning (joy came out nearer grief than laughter), hence the
concept similarities.

Config: `WORLDSMITH_MEANING_URL` (default `http://192.168.0.19:8097/embed`,
empty = off), `WORLDSMITH_MEANING_TIMEOUT_S` (30: the first call loads the
tower). The 18 reference phrases are embedded once per worldsmith process;
prompts are cached (256).

### Inspiration

The user's call (2026-12-02), after `build_sdf` turned "an intricate,
porous form" into a sphere with a ring: give the model a very big library
of technique hints, so it can pick from many known geometric concepts,
recall them from memory and combine them its own way, with enough
randomness that pieces don't converge.

[`worldsmith/inspiration.py`](../stacks/world/worldsmith/inspiration.py)
holds ~100 entries in 9 families (knots and closed curves, roulettes,
spirals and helices, waves and motion, minimal and classic surfaces,
fractals and folds, space operations, cells and lattices), each a NAME
and one line on how it is built, tagged for `draw_curves`, `build_sdf` or
both. No formulas or code: the model writes the equations itself (it wrote
the real gyroid unprompted in the SDF probe). The tool
`mcp__worldsmith__inspire(tool, count=6)` returns a random handful, one per
family, so only the draw costs context, never the library; the skill makes
it step 2 of the loop. The skill tree itself still names no subjects
(test_worldgen's banned-word check).

Also from the 2026-12-02 runs: the model wrote `sin(3.0 * s)` as "3 full
waves" (it is under half of one, `s` runs 0..1), so the skill and the
waviness warning now say `sin(2.0 * pi * 3.0 * s)`; no code used the
meaning numbers, so code that never reads `mood_*` / `meaning(k)` gets a
warning that holds placement; it fixed one warning per round, so the hold
asks for all of them at once and allows 4 rounds.

### IDEAS line, ring check, friendlier errors (round 4, 2026-12-02)

Round 4 (inspire live) passed the world_vibe eval and placed 5 of 6
pieces, but: no code used the concepts `inspire` drew; every piece kept
`y` climbing (`y = s * 8`); single rings and coils dominated; and the same
Python habits cost rounds (`t` or `radius` as variable names, `math.cos`).

- **`# IDEAS:` line.** The code must name 1-2 known concepts it builds in
  (matched against the library by name or a distinctive word). Without
  one, worldsmith assigns two at random to that piece -- the same two for
  all its rounds -- and holds placement until the line is there.
- **Per-axis warning** on its own: "y never turns back" no longer hides
  behind the total-waviness warning.
- **Ring / coil check:** per strand, in its best-fit plane, how steadily
  it turns one way (> 0.9), how many turns (>= 0.9) and how much its
  distance from the centre varies (< 0.3) = one plain ring or coil.
  Calibrated on the round-4 pieces (the ring, the wire loops and the flat
  ribbon loop caught; joy_burst_2 and every probe piece the user liked
  pass).
- **Errors:** `math.` / `np.` prefixes are accepted (`math.cos`,
  `math.pi`); an unknown module function says "no modules"; `t` says it is
  the built-in time; a function name used as a variable suggests one
  (`radius` -> `r`).

### Fractal mode: grow_fractal

The user's call (2026-12-02): bring in fractal geometry, "snowflake type of
generative function behaviour, the same way we do with the parametric
functions". The model writes a RULE; the tool repeats it:

```
def motif(s):             # -> vec3: the piece every copy is made of (s 0..1, ~1 long)
def child(k, p):          # -> vec3: where copy k (0..copies-1) puts point p of its parent
def thickness(level, s):  # -> float: tube radius in motif units
def tint(level, s):       # optional -> vec3
```

`mcp__worldsmith__grow_fractal(name, code, copies, depth, intent,
levels="all"|"leaves", density, near, offset, place)`. Every path of
choices k1 .. kL gives one copy, `child(k1, child(k2, ... motif(s)))`;
`levels="all"` draws every level (branching), `"leaves"` only the deepest
(curves that replace each piece). At most 256 copies.

[`worldgen/fractal.py`](../stacks/hermes/skills/homelab/world-builder/scripts/worldgen/fractal.py)
writes the rule into vibe's `curve(i, s)` / `radius(i, s)` / `color(i, s)`
(strand i = one copy: its level from i by literal comparisons, its child
choices from i's base-`copies` digits, applied innermost first), in the
formula language itself, so vibe's compiler, fit, GLSL and `flow` part are
reused unchanged and `t` animates every level. A copy's radius is
`thickness` times its own scale (a finite difference of the composed
rule), so thickness shrinks with depth by itself. Checks: compile errors
with the model's own line numbers (its code comes first), finite values,
motif not a point, thickness >= 0; warnings when copies don't shrink with
depth (arc length per level), when every copy lands in one place (k
unused), or when nothing moves. A `fractal meter` line gives the piece
count and size per level.

Many strands: the client's `flow` limit is now 256 strands (spec.js);
fractal parts use a 12 k triangle template with 6 sides and >= 6 samples
per copy, and above 16 strands vibe merges the hidden stand-ins into
meshes of 64 copies (4 sides, 3+ samples) so parts and triangle budgets
hold (a 256-copy rule = 5 parts, ~34 k triangles). The inspire library
gained ~25 self-similar rules (Koch curve and snowflake, Sierpinski,
Vicsek, Cantor dust, Levy C, dragon, Hilbert / Peano rules, flowsnake,
canopies, frost dendrite, spiral of chambers ...) for
`inspire("grow_fractal")`; the IDEAS line works the same way. Eval:
`world_fractal` ("frost spreading across glass").

First Hermes run (2026-12-02): world_fractal passed but built a pillar --
a vertical motif turned around its own axis by `child` and never moved, so
40 copies sat inside the first; the "same place" warning fired three
rounds and round 4 placed it anyway. Since then copies that all land in one
place are a blocking problem whose message gives the fix (move the copy to
a point on its parent, `+ motif(1.0)` / `motif(0.6)`, tilt it out of line,
turn it by k; turning around the motif's own direction changes nothing),
the skill says the same, and the world evals (`world_vibe`,
`world_fractal`) also require `clean_build`: the result that placed the
asset must list no warnings (hermes_eval.py `placed_warnings`), so a pass
means a clean shape, not only a placed one.

### Probe results (2026-12-01, coder-30b direct, not via Hermes)

`stacks/hermes/scripts/curves_probe.py` (stateless, 10 vibe prompts, the
SKILL.md card as system prompt, checks fed back): round 1 (vocabulary only)
9/10 valid but every answer a helix up the y axis; round 2 (wave
techniques, required radius) left the axis; round 3 (irregular wobble) the
best looks (13-33 bulges per strand); round 4 (`t` in the phases) 10/10
valid and all animated, some compact. 30-200 s of model time each.

## Object mode: draw_object

Reopened 2026-12-19 by the owner: Hermes should make recognisable low-poly
THINGS (a cottage, a pet, a vehicle, people, plants, furniture), not only
feelings. The earlier attempts (2026-11-30) failed because the model placed
boxes at 3D coordinates; the fix is a drawing method the model is good at:

- **Draw in 2D, carve in 3D.** Each part is drawn as flat outlines seen
  from the side (`[x, y]`), the front (`[z, y]`) and/or the top (`[x, z]`),
  or a straight range (`length` / `height` / `width`), or a lathe profile.
  `worldgen/objects.py` pushes each outline straight through space and
  intersects them (manifold3d), so a part is the solid all its views agree
  on. `mirror` copies a part across z = 0, `repeat` makes rows.
- **Mechanical feedback, no vision critic.** Errors name the part and the
  fix (outline crosses itself, views miss each other on a shared axis,
  nothing bounds an axis); floating parts (no other part within 3 cm) are
  warnings that hold placing until round 4, as in the formula tools.
- **Same isolation.** The parts travel as a JSON string literal inside a
  fixed script that worldgen-runner runs (`json.loads`, nothing the model
  sends becomes Python). The runner and the Hermes sandbox image pin
  `manifold3d==4.0.0`.
- **Output.** One raw `mesh` part per drawn part (copies merged), flat
  colour, `at: [0, 0, 0]` (without it the client sets every generated part
  on the ground on its own), grounded and centred; the object's +x becomes
  the world's front (+Z). Real size in metres; `scale` 0.1..20.
- **No presets.** The skill's one example is a bench; the test subjects
  and the old banned list stay out of the skill (test_worldgen.py).

Routing: SKILL.md 8.0.0, SOUL.md and the server instructions send a named
thing to `draw_object` and a feeling to the formula tools. Eval case
`world_object` (a tractor, in neither probe set).

### Object mode: reads-as check

`draw_object(..., subject="tractor")` renders its preview from the 3/4,
front and side views (top rarely tells what a thing is) and asks snibbly's
vision-mcp what it looks like: `POST /reads_as` with the contact sheet, its
tile layout and a label list. vision-mcp crops each tile below its label,
embeds the tiles with the CLIP image tower the camera pipeline already uses
(ViT-B-16, CPU), compares their mean with "a low poly 3D model of a <label>"
and returns the softmax ranking (logit scale 100). worldsmith sends the
subject first plus ~55 everyday things (`READS_AS_LABELS`), minus any label
sharing a word with the subject ("farm tractor" drops "tractor").

- The result always shows `reads as: tractor 0.71, truck 0.12, ...`.
- If another label wins, a WARNING (`it reads as "dinosaur" (0.82), not
  "dragon" (0.12) ...`) holds placing like a floating part; round 4 places
  anyway. No subject, or vision-mcp unreachable: a note, never a failure.
- `WORLDSMITH_READS_AS_URL` (default: the meaning-numbers host with
  `/reads_as`; empty = off), `WORLDSMITH_READS_AS_TIMEOUT_S` (45).

Calibration 2026-12-22 on the 45 probe sheets (both sets, both modes): 43
read as their subject, the 2 dragons read as "dinosaur" (0.82 / 0.68)
(wingless lizard shapes: a real miss). No false alarms; the weakest true
reads were house vs cottage (0.42 / 0.37) and windmill (0.46).

### Probe (2026-12-19, qwen4-35b direct, not via Hermes)

`stacks/hermes/scripts/objects_probe.py` (the skill's Object mode section
as the card; `--mode prims` = the old way, boxes / spheres / cylinders /
cones at 3D centres, as the baseline) and `objects_score.py` (CLIP
ViT-B-16 zero-shot on snibbly's CPU over 3/4, front and side renders,
"a low poly 3D model of a ..." against 37 labels):

| set "basic" (house, cat, fence, tree, person, car) | 2D outlines | primitives |
|---|---|---|
| built | 17/18 | 12/12 (try 3 not run) |
| CLIP top-1 | 17/17 | 10/12 (cat -> dog, car -> truck) |
| mean CLIP p | 0.92 | 0.83 |
| median time / triangles | 173 s / ~212 | 94 s / ~454 |

qwen4-35b with a clear card already makes passable primitive objects; the
outlines win on silhouettes (gables, sloped windscreens, profiles) and
consistency. The basic set saturates CLIP, hence the `--set hard` run.

## Where things go

Two failures from a 2026-12-03 Telegram session, both fixed in worldsmith
(no change to the spec or the client):

- **Every build landed on the same spot.** The formula tools defaulted to
  `near: plaza` with no offset, which the server resolves to one point at
  the plaza's edge, so pieces stood inside each other. Now a build that
  names no `offset` gets a free spot: worldsmith reads `/api/describe`,
  takes every standing asset's footprint (its `bbox` on the ground plane)
  and walks outward from the landmark in 2 m rings, +X first, to the first
  place where the new footprint keeps `WORLDSMITH_PLACE_GAP` (2 m) from all
  of them and stays out of every landmark's disc. The first piece in an
  empty world still stands at the plaza's edge. An `offset` the agent gives
  is used as given. Building the same name again (the fix-it rounds, or a
  later change) keeps the spot the piece stands on, unless a `near` is
  named.
- **"Move it" meant remove + rebuild.** There was no way to move anything,
  so the agent removed pieces and tried to invent them again, usually
  failing. Two tools now change only `placement`; parts, blobs and
  `created_by` are untouched, and they work on any piece (a move is undone
  by moving back):

| Tool | What |
|---|---|
| `move_asset(name, near, offset, at, height, rotate_y)` | name alone: the nearest free spot (un-stacks it). `near`: a free spot by that landmark. `at` `[x, z]` or `near` + `offset`: exactly there (the result lists `overlaps` if it now stands in something). `height`: metres above the ground. `rotate_y`: degrees. Coordinates are the footprint centre, as `describe_world` reports them |
| `spread_assets(names, gap)` | every piece that stands inside or within `gap` m of another is moved to its nearest free spot; larger pieces keep their place. `names` limits which may move |

A moved piece is stored as `placement: {at: [x, z]}` (+ `offset: [0, h, 0]`
for a height, + `rotate_y`). The descriptions lead with "nothing is
rebuilt, never remove + rebuild", because Hermes's tool search shows the
first 500 characters only; the server instructions, `describe_world`'s
notes, the skill and SOUL.md say the same.

## Deploy

```bash
# converge syncs the files (stacks_whole_dirs) and creates data/ owned by thomas
cd /opt/stacks/world
# once: the write token (converge never touches .env; it is gitignored and
# the copy task doesn't delete). Keep a copy in Vaultwarden.
[ -f .env ] || { cp .env.example .env && sed -i "s/^WORLD_TOKEN=.*/WORLD_TOKEN=$(openssl rand -hex 32)/" .env && chmod 600 .env; }
docker compose up -d --build
curl -s http://127.0.0.1:8770/healthz
# {"ok":true,"version":1,"assets":13,...,"writes":"enabled","preview":"http://world-preview:8771"}
curl -s -o /tmp/p.png -w '%{http_code}\n' http://127.0.0.1:8770/api/preview/mushroom_house   # 200
docker exec world-preview node -e "fetch('http://127.0.0.1:8771/healthz').then(r=>r.json()).then(console.log)"
# gl should name SwiftShader
docker logs worldsmith 2>&1 | head -3
# world http://world:8770, writes on, critique vlm-8b @ http://192.168.0.19:8080/v1, previews -> /previews
# build_from_code's runner: healthy, reachable from worldsmith, cut off from everything else
docker exec worldsmith python -c "import urllib.request as u; print(u.urlopen('http://worldgen-runner:8773/health').read())"
docker exec worldgen-runner python -c "import urllib.request as u; u.urlopen('http://world:8770/healthz', timeout=3)"   # must FAIL
```

worldsmith (step 3) needs, once: `VLM_API_KEY=` in `.env` (copy the value of
`OPENAI_API_KEY` from `/opt/stacks/hermes/data/.env`; optional — without it
previews come without a critique), and the converge to have created
`/opt/stacks/hermes/reports/world` (owned by the admin user; if Docker got
there first it is root-owned and previews fail to save → `sudo chown
thomas:thomas` it). Then the Hermes side: docs/hermes.md "Scoped tools →
World builder".

Like radiolog, the images are built in place, so the stack is **not** in
`stacks_auto_up`. Re-run `up -d --build` after a change merges. Without a
`.env` the stack still starts; writes are simply disabled. Compose reads
`WORLD_TOKEN` through its own `.env` interpolation (`${WORLD_TOKEN:-}`)
instead of `env_file:`, because a required `env_file` fails `docker compose
config` (and CI) when the file is absent.

- **Dependencies:** `three` and `@dimforge/rapier3d-compat` are pinned in
  `package-lock.json` and served from `node_modules`. There is no bundler. The
  client is ES modules plus an import map. Renovate's npm manager is off
  repo-wide, so bump them by hand: `npm install three@x --save-exact`, run the
  smoke test, commit the lockfile.
- **Never run `npm install` in the control node's checkout.** The stacks role's
  copy task syncs the working tree, and a local `node_modules/` would ride
  along to the box. It's gitignored, but `copy` doesn't care.
- **Resources:** `world` 0.5 CPU, 256 MB. The server is idle except for file
  serving and the odd write; all world rendering and physics run on the
  client device. `world-preview` 1 CPU, 1 GB, used only while rendering
  thumbnails (see above). `worldsmith` 0.5 CPU, 256 MB (one Python process).
- **worldsmith dependencies:** `mcp` and `httpx` are pinned in
  `worldsmith/requirements.txt` (mcp 2.3 uses its own httpx2 fork, so httpx is
  listed separately). Bump by hand, run its tests, `up -d --build`.
- **Chromium updates:** `world-preview` takes whatever Chromium bookworm has
  at build time. `docker compose build --pull world-preview` picks up
  security updates.

### HTTPS (optional)

Plain http is enough for everything step 1 does: pointer lock, fullscreen and
touch. HTTPS only matters for installing it as a proper home-screen app.
Don't serve on `:8770` itself, because Docker already binds that port on every
interface. Use a different port:

```bash
tailscale serve --bg --https=8771 http://127.0.0.1:8770
# → https://ladybird.tail0e6756.ts.net:8771
```

The import map uses absolute `/vendor/...` paths, so serve the app at the
root of a port, not under a sub-path.

## Testing

- `cd stacks/world && npm test`: spec validator and resolver unit tests
  (including "the shipped seed world is fully valid") and API tests that
  start the real `server.mjs` on a free port with a temp `WORLD_DIR`: auth,
  validate, create/duplicate/replace/delete, the file on disk after a write,
  exactly one SSE version bump per write, hand edits still picked up, a
  broken `world.json` blocking writes, request limits, previews off without
  a renderer, and shooting: hits without a token that never write or bump
  the version, the per-request clamp and both rate limits, HP regen, the
  destroy write and its `destroy`-then-`world` event order, restore, GC by
  age / by size / periodically into `graveyard.jsonl`, restore from the
  graveyard, `WORLD_SHOOTING=off`. Timings come from the env vars above, so
  regen and GC run in milliseconds. No browser or npm install needed. Runs
  in CI as **world tests**. Spec v2 (`test/spec-v2.test.mjs` + the blob
  tests at the end of `server.test.mjs`): every example validates and
  resolves under budget, v1 parts resolve with no new fields, each new type's
  geometry, counts (counted = generated), volume, bounds and fix-it errors,
  repeat modes, budgets, blob merge / missing blob, `resolvedKey`; server:
  inline data → blob + ref in `world.json`, immutable GET + 304, `?inline=1`,
  dedupe, POST `/api/blobs`, blob GC (unreferenced removed, referenced kept),
  graveyard keeps data inline and restore re-creates the blob, world budget
  refusal. The two GC timing tests ("GC by size", "GC also runs
  periodically") are flaky on Windows only, on master too.
- **Spec v2 in the browser (manual, done for the spec-v2 PR):** the six
  examples POSTed to a local server and walked in headless Edge: zero
  console errors; maze walls block the player (inside and outside), the
  entrance lets them in; the spiral stair climbs ~8 m; incremental reload
  keeps the maze's meshes when another asset changes; the Klein bottle and
  the gyroid shot to pieces (slabs / sampled cubes, debris faded to 0);
  previews of every new type rendered by the unmodified preview camera, and
  `preview.html?name=` on blob-backed assets.
- `python -m pytest stacks/world/worldsmith`: the MCP tools against a fake
  world API and a fake vision model (needs `mcp>=2`, `httpx`, `pytest`):
  JSON-string specs, validate/place/409, the create budget, ownership and
  `force`, soft remove + restore, the contact sheet request + `MEDIA:` line,
  validate-before-render, the single-view fallback, the critique request
  shape (JSON mode, low temperature, intent + brief + rubric), forgiving
  critique parsing and the plain-text fallback, the no-JSON-mode retry,
  fail-soft paths, preview rounds and the stop after 2 fix rounds, brief
  save/reuse/`get_asset`, the gallery page (escaping, statuses, seed assets
  left out, pruning exemption), `compare_previews`, the eval sweep, the
  rebinding guard. Runs in CI in the **vision pipeline tests** job (the
  repo's pytest job).
- **worldsmith end to end (manual):** the real server + the Edge renderer +
  `python worldsmith/worldsmith.py` (with `WORLD_URL`, `WORLD_TOKEN`,
  `WORLDSMITH_PREVIEW_DIR`), driven by an `mcp` client through describe →
  validate (bad, then good) → render_preview → place → `/api/world` →
  409 → refused remove of a seed asset → remove → restore. Done for the
  step-3 PR, including the eval sweep with a 2 s TTL and the Host guard.
  The design-loop PR repeated it with `WORLDSMITH_RENDER_URL` pointed at a
  local `preview/render.mjs` on headless Edge and `VLM_URL` at a stub that
  logs what it receives and answers canned JSON (the real vision model needs
  the LiteLLM key, which stays on the box): 3-view and 4-view sheets of the
  seed `mushroom_house`, a weak 3-part tower and a 10-part lighthouse, read
  back by eye (labels, framing, top view orientation); the stub saw one
  1160×384 image per critique and two in `compare_previews`; brief saved and
  returned by `get_asset`; unknown view and invalid spec errors; every
  `json` example in the skill validated and rendered; the gallery page
  screenshotted at desktop and phone widths in Playwright.
- `python -m pytest stacks/hermes/scripts/test_worldgen.py`: the code-mode
  toolkit, every SDF / noise test twice (numpy + scikit-image, and forced
  pure Python), budgets, rotations against three.js's convention, every
  worked example in `SKILL.md` run as a file, a grep of the whole skill for
  benchmark subjects and presets, and — when node is on PATH (CI runners
  have it) — toolkit output run through the real `spec.js` validator with
  its triangle / instance counts compared to the library's estimate.
  `stacks/world/examples/gen/test_recipes.py`: the reference recipes (maze
  perfection, creatures, buildings, named surfaces), the showcase
  generators regenerating byte-identical, and every recipe through
  `spec.js`. worldsmith's tests cover the file
  tools: name variants, traversal and symlink refusal, size cap, fix-it
  errors, preview-before-place by content hash, the generator link, gen/
  pruning and the eval sweep removing generated files.
- **Code mode end to end (manual, done for the code-mode PR):** local world
  server + Edge renderer + worldsmith with a temp dir as `/reports/world`,
  `VLM_URL` at a logging stub (the real vision model needs the LiteLLM key
  on the box), the library `__main__`s and two agent-style scripts writing
  into `gen/`, an MCP client running validate_file / preview_from_file /
  place_from_file for a maze, Menger sponge, fern, Lorenz trail, conch,
  castle, cat and horse (all placed; refusals for `../secret`, `/etc/passwd`,
  `a/b`); contact sheets read back by eye. In headless Edge: the creatures'
  meshes drawn and their invisible colliders not; walking square into the
  horse and the cat statue stops the player at body half-width + capsule
  radius, an oblique walk slides along the body; the horse shot to pieces
  (6 slabs, faded to 0), zero console errors.
- **Preview renderer (manual):** with the server running, start
  `CHROMIUM=<chrome or msedge path> WORLD_URL=http://127.0.0.1:8770 PORT=8771
  node preview/render.mjs`, run the server with
  `PREVIEW_URL=http://127.0.0.1:8771`, and fetch `/api/preview/<name>`. This
  was verified with headless Edge on SwiftShader for the step-2 PR; the
  Debian-Chromium container itself is checked by the deploy steps above.
- **Browser smoke test (manual):** run `WORLD_DIR=/tmp/w node server.mjs`,
  then drive it with Playwright. The client exposes `window.__world` (scene,
  physics world, player, controls) for this. It is not an API. Things worth
  checking: assets build, dynamic crates settle, walking/jumping/flying move
  the player, an edit to `world.json` shows up live, the error panel names a
  broken asset, and touch controls work at a phone viewport. This was verified
  for the first PR in headless Edge, desktop and phone-landscape. For
  shooting, `__world.shoot()` fires one projectile from the camera and
  `__world.shotsFired` / `hitsSent` / `debris` show what happened. The
  shooting PR checked: projectiles, held mouse auto-fire, a shot crate moves,
  an asset shot to 0 HP explodes in two open clients at once, a pushed crate
  stays put across the destroy and restore reloads, restore, and a held
  SHOOT button (real CDP touch events) at 844×390.

## Roadmap

1. **World scaffold** (done): walk/fly, phone controls, spec, live reload.
2. **Write API** (done): validated `POST/PUT/DELETE /api/assets` with a
   bearer token and atomic `world.json` writes, `/api/validate`,
   `/api/describe`, and preview thumbnails rendered by headless Chromium from
   the same client code, so no Blender is needed.
   - **Shooting** (done): projectiles, server-side HP, destroy = soft delete
     with explosion, restore, graveyard GC, incremental client reloads.
3. **Hermes** (built): the [worldsmith](#hermes-worldsmith) MCP server
   (describe, validate, preview + vlm-8b critique, place, update, soft
   remove, restore) and the `world-builder` skill (role and placement →
   geometry → physics → preview → place). Two world cases joined the nightly
   eval.
   - **Spec v2** (done): `mesh`, `extrude` (polygon + ASCII grid),
     `lathe`, `tube` along named curves, `instances`, `repeat`; cost budgets
     instead of a part cap; content-addressed blob storage.
   - **Code mode** (built): a generator toolkit in the skill (formula
     surfaces, curves, SDF modelling, L-system engine, noise, grids,
     colours — tools, not templates: the finished objects moved to
     reference recipes outside the agent's reach, and worldsmith refuses
     copied geometry), scripts run in the docker sandbox, `*_from_file` tools,
     `visible` / `collider` part flags, a sandbox image with numpy +
     scikit-image.
4. **Later:** a Blender bake renderer, simple behaviours (`spin`, `bob`,
   `door`), low-poly recreations of the cars Frigate sees (VLM caption →
   parametric car), neural mesh parts on snibbly as overnight batch jobs (they
   evict coder-30b, so never mid-turn), and the FPV physics/radio input idea.
   Also a Kuma monitor once the stack is something to be woken up for.
