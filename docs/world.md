# World: a low-poly 3D world for Hermes to build in

`stacks/world/` serves a small low-poly 3D world on ladybird. You walk it in
first person or fly it like a drone, from a phone or any browser. Everything
in it is described by a JSON **asset spec**: parts (box, sphere, cylinder,
cone), how they attach to each other, where the asset goes in the world, and
its physics. The browser builds the meshes and the physics colliders straight
from that spec.

The end goal is for the Hermes agent to create the assets. A conversation
("a mushroom house by the pond") becomes a spec, the server validates it, and
the result shows up live for everyone in the world. **Steps 1 and 2 are
done: the world, the spec, live reload, a validated write API and preview
thumbnails. There is no AI in it yet** (step 3). See [Roadmap](#roadmap).

```
phone / browser ──http──▶ world container (:8770)
  three.js renders           serves the client + vendored three/rapier
  Rapier simulates           owns data/world.json (seeded from world.seed.json)
  spec.js resolves  ◀─SSE──  validates with the same spec.js, pushes "changed"
                             /api/assets writes (bearer token), /api/describe
program (later: Hermes) ──▶  /api/preview ──▶ world-preview container
                                              headless Chromium + SwiftShader
                                              renders preview.html → PNG
```

## Why a spec and not Blender

Blender-MCP-style tools have the model write free-form Blender Python against
a live Blender session. A local 30B model does that badly: long scripts,
Blender API drift, and parts that end up floating or rotated wrong with
nothing to catch it. The spec avoids those problems:

- **The model writes a small validated document, not code.** Every error
  comes back in words the model can fix ("attach.to "roof" must name a part
  listed EARLIER in parts"). Nothing gets executed, so nothing needs a sandbox.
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

Walk mode is a capsule-shaped character with gravity. It handles steps and
slopes, and it shoves dynamic objects when you walk into them. Fly mode turns
gravity off but still collides with things. Fall off the world and you
respawn.

The HUD shows `live/offline · v<world version> · <asset count>`. A red panel
lists any assets that failed validation. They are skipped; the rest of the
world still loads.

### Editing the world

Two ways, and they mix freely:

- **Through the API** ([Write API](#write-api)): validated, atomic, needs the
  token. This is what programs (and later Hermes) use.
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
| `GET /api/describe` | – | compact world summary for a model: landmarks (name, kind, at, radius), assets (name, role, body, parts, `at`, `size` [w,h,d], world `bbox`), `extents`, `limits`, `spawn`, and `invalid` (errors of assets in world.json that fail validation). ~3 KB for the seed world |
| `POST /api/validate` | – | body = one spec. `{ok, errors, exists, summary}`. Never writes. `exists` = a POST would 409 |
| `GET /api/assets` | – | `{version, assets: [names]}` |
| `GET /api/assets/:name` | – | `{ok, spec, errors, summary, version}` |
| `POST /api/assets` | token | create. 201 `{ok, name, summary, version}`; 400 invalid; 409 name taken |
| `PUT /api/assets/:name` | token | **full replace** (send the whole spec; `name` may be omitted). 404 if missing, 400 if the body's name differs from the URL (rename = POST new + DELETE old) |
| `DELETE /api/assets/:name` | token | 200 `{ok, name, version}`; 404 if missing |
| `GET /api/preview/:name?size=512` | – | PNG of a stored asset ([Preview thumbnails](#preview-thumbnails)) |
| `POST /api/preview?size=512` | token | PNG of an **unsaved** spec — check it before placing it |

Why PUT and not a merge-PATCH: `parts` is an array, and merge rules for
arrays are exactly where a model gets surprised. GET, edit, PUT the whole
thing.

Other rules: bodies over 256 KB → 413, bad JSON or a non-object → 400,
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

Known limitation: each change makes clients rebuild every asset, so dynamic
objects (crates, the ball) reset to their start positions on every write.
Incremental rebuilds are a later improvement.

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
- **Security:** no published port, so only the world container reaches it.
  Chromium runs `--no-sandbox` (Docker's default seccomp profile blocks its
  own sandbox), so the container is the sandbox. It only ever loads our own
  `preview.html`, and specs reach the page as JSON data that has already
  passed `validateSpec`. Arbitrary-spec previews (`POST`) need the token;
  previews of stored assets are open and cached.

To run without previews, stop the service (`docker compose stop
world-preview`). The API answers 503 for previews and everything else is
unaffected.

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
| `parts[].shape` | `box` (`size: [x,y,z]`), `sphere` (`radius`), `cylinder` / `cone` (`radius`, `height`). Max 64 parts; any dimension 0.02–60 m |
| `parts[].scale` | `[x, y, z]`, stretches the part (a squashed sphere for a mushroom cap) |
| `parts[].rotation` | `[x, y, z]` degrees. Attachment ignores it: a rotated part attaches as if unrotated |
| `parts[].color` | `#rrggbb` |
| `parts[].attach` | `{to, anchor, align?, offset?}`. `to` must be a part listed **earlier**. `anchor`: `top` `bottom` `front` `back` `left` `right` `center`. `align` (side anchors): `bottom` / `top` / `center` |
| `parts[].at` | `[x, y, z]` local position, instead of `attach`. With neither, the part rests on the ground |
| `physics.body` | `static` (default) or `dynamic` (falls, can be pushed) |
| `physics.material` | `wood` `stone` `metal` `rubber` `ice` `default`: density, friction, bounciness |
| `physics.mass` / `friction` / `bounciness` | overrides. `mass` (kg) sets density from total volume |

**Colliders:** the part's own primitive (cuboid, ball, cylinder, cone). When a
non-uniform `scale` turns it into an ellipsoid or an oval, the collider is a
convex hull of the rendered vertices. Dynamic bodies have CCD on, so small
fast objects don't tunnel through thin parts.

**World document:** `{ name, spawn: {at: [x,y,z], yaw}, landmarks: {name:
{at: [x,z], radius?, kind}}, assets: [spec…] }`. Landmark kinds that draw
something: `pond`, `plaza`, `path` (discs of `radius`). `marker` is a named
point only.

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
```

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
  thumbnails (see above).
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
  a renderer. No browser or npm install needed. Runs in CI as **world
  tests**.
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
  for the first PR in headless Edge, desktop and phone-landscape.

## Roadmap

1. **World scaffold** (done): walk/fly, phone controls, spec, live reload.
2. **Write API** (done): validated `POST/PUT/DELETE /api/assets` with a
   bearer token and atomic `world.json` writes, `/api/validate`,
   `/api/describe`, and preview thumbnails rendered by headless Chromium from
   the same client code, so no Blender is needed.
3. **Hermes (next):** a `worldsmith` MCP server (`describe_world`, `validate_spec`,
   `render_preview`, `place_asset`, `update_asset`, `remove_asset`) plus a
   skill that walks through role and placement → geometry → physics →
   preview → place. vlm-8b critiques the thumbnail before you see it. A few
   "build X" cases join the nightly eval.
4. **Later:** a Blender bake renderer, simple behaviours (`spin`, `bob`,
   `door`), low-poly recreations of the cars Frigate sees (VLM caption →
   parametric car), neural mesh parts on snibbly as overnight batch jobs (they
   evict coder-30b, so never mid-turn), and the FPV physics/radio input idea.
   Also a Kuma monitor once the stack is something to be woken up for.
