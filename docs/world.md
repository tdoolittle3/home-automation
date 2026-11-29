# World: a low-poly 3D world for Hermes to build in

`stacks/world/` serves a small low-poly 3D world on ladybird. You walk it in
first person or fly it like a drone, from a phone or any browser. Everything
in it is described by a JSON **asset spec**: parts (box, sphere, cylinder,
cone), how they attach to each other, where the asset goes in the world, and
its physics. The browser builds the meshes and the physics colliders straight
from that spec.

The end goal is for the Hermes agent to create the assets. A conversation
("a mushroom house by the pond") becomes a spec, the server validates it, and
the result shows up live for everyone in the world. **Step 1, this stack,
covers the world, the spec and live reload. There is no AI in it yet.** See
[Roadmap](#roadmap).

```
phone / browser ──http──▶ world container (:8770)
  three.js renders           serves the client + vendored three/rapier
  Rapier simulates           owns data/world.json (seeded from world.seed.json)
  spec.js resolves  ◀─SSE──  validates with the same spec.js, pushes "changed"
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

### Editing the world (step 1)

The world is `/opt/stacks/world/data/world.json`. Edit it on the box and
every open client rebuilds within about a second (the server watches the
file). A broken JSON save keeps the last good world running and shows the
parse error in the HUD. To reset to the seed world, delete `world.json` and
restart the container.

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
cd /opt/stacks/world && docker compose up -d --build
curl -s http://127.0.0.1:8770/healthz     # {"ok":true,"version":1,"assets":13,...}
```

Like radiolog, the image is built in place, so the stack is **not** in
`stacks_auto_up`. Re-run `up -d --build` after a change merges.

- **Dependencies:** `three` and `@dimforge/rapier3d-compat` are pinned in
  `package-lock.json` and served from `node_modules`. There is no bundler. The
  client is ES modules plus an import map. Renovate's npm manager is off
  repo-wide, so bump them by hand: `npm install three@x --save-exact`, run the
  smoke test, commit the lockfile.
- **Never run `npm install` in the control node's checkout.** The stacks role's
  copy task syncs the working tree, and a local `node_modules/` would ride
  along to the box. It's gitignored, but `copy` doesn't care.
- **Resources:** 0.5 CPU, 256 MB. The server is idle except for file serving;
  all rendering and physics run on the client device.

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

- `cd stacks/world && npm test`: spec validator and resolver unit tests,
  including "the shipped seed world is fully valid". Runs in CI as
  **world tests**.
- **Browser smoke test (manual):** run `WORLD_DIR=/tmp/w node server.mjs`,
  then drive it with Playwright. The client exposes `window.__world` (scene,
  physics world, player, controls) for this. It is not an API. Things worth
  checking: assets build, dynamic crates settle, walking/jumping/flying move
  the player, an edit to `world.json` shows up live, the error panel names a
  broken asset, and touch controls work at a phone viewport. This was verified
  for the first PR in headless Edge, desktop and phone-landscape.

## Roadmap

1. **World scaffold** (this): walk/fly, phone controls, spec, live reload.
2. **Write API:** validated `POST/PATCH/DELETE /api/assets` (the server writes
   `world.json` atomically), `describe_world`, and preview thumbnails
   rendered by headless Chromium from the same client, so no Blender is
   needed.
3. **Hermes:** a `worldsmith` MCP server (`describe_world`, `validate_spec`,
   `render_preview`, `place_asset`, `update_asset`, `remove_asset`) plus a
   skill that walks through role and placement → geometry → physics →
   preview → place. vlm-8b critiques the thumbnail before you see it. A few
   "build X" cases join the nightly eval.
4. **Later:** a Blender bake renderer, simple behaviours (`spin`, `bob`,
   `door`), low-poly recreations of the cars Frigate sees (VLM caption →
   parametric car), neural mesh parts on snibbly as overnight batch jobs (they
   evict coder-30b, so never mid-turn), and the FPV physics/radio input idea.
   Also a Kuma monitor once the stack is something to be woken up for.
