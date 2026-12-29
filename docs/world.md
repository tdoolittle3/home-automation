# World: a low-poly 3D world for Hermes to build in

`stacks/world/` serves a small low-poly 3D world on ladybird. You walk it in
first person or fly it like a drone, from a phone or any browser. Everything
in it is described by a JSON **asset spec**: parts (box, sphere, cylinder,
cone, and since [spec v2](world/spec.md#spec-v2-generated-geometry) raw triangle meshes,
extrusions, lathes, tubes along curves, and thousands of instanced copies),
how they attach to each other, where the asset goes in the world, and its
physics. The browser builds the meshes and the physics colliders straight
from that spec.

The Hermes agent builds in it. Ask in Telegram for "a mushroom house by the pond": Hermes draws it
with the [worldsmith](world/worldsmith.md) tools, the server validates the result, you get a preview,
and it appears live for everyone in the world. You can also [shoot](world/api.md#shooting) assets you
don't like; they are kept on the server and can be restored.

```mermaid
flowchart LR
  you["Phone or browser<br/>three.js + Rapier"] <-->|"http, live updates"| world["world :8770<br/>validates, serves, stores"]
  world --> data[("data/world.json<br/>graveyard.jsonl")]
  world -->|thumbnails| prev["world-preview<br/>headless Chromium"]
  hermes["Hermes"] -->|MCP| ws["worldsmith :8772<br/>holds the write token"]
  ws -->|"/api/assets"| world
  ws -->|draft renders| prev
  ws -->|critique| vlm["vlm-8b on snibbly"]
  ws -->|previews| tg["Telegram photo"]
```

## The pages

| Page | What it covers |
|---|---|
| [Write API, shooting, previews](world/api.md) | Change the world from a program; shooting, restore and clean-up; thumbnails |
| [Scenes](world/scenes.md) | What surrounds the assets: the twilight meadow or the mountain valley |
| [Beagleton](world/town.md) | The mountain town Hermes grows on its own: its spirit, its limits |
| [Several worlds](world/worlds.md) | More than one world, removed assets, moving assets between worlds |
| [Admin pages](world/admin.md) | Manage worlds and assets from a phone |
| [Asset spec](world/spec.md) | The JSON format of an asset, its limits, blob storage |
| [Worldsmith](world/worldsmith.md) | Hermes's build tools, previews and critique, moving things |
| [Object mode](world/objects.md) | How Hermes makes things: a cottage, a tractor |
| [Vibe and fractal modes](world/curves.md) | How Hermes makes abstract, animated pieces and fractals |
| [SDF parts](world/sdf.md) | Shapes from one distance formula |
| [Code mode](world/code-mode.md) | Generator scripts, the isolated runner, the anti-copy rules |
| [Deploy and testing](world/deploy.md) | Put it on ladybird, update it, test it |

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
[Shooting](world/api.md#shooting).

The HUD shows `live/offline · v<world version> · <asset count>`. A red panel
lists any assets that failed validation. They are skipped; the rest of the
world still loads.

### Editing the world

Three ways, and they mix freely:

- **On a phone:** the [admin pages](world/admin.md) at `http://192.168.0.13:8770/admin/`.
- **Through the API** ([Write API](world/api.md#write-api)): validated, atomic, needs the
  token. This is what programs use, including worldsmith (Hermes).
- **By hand:** the default world is `/opt/stacks/world/data/world.json`
  ([others](world/worlds.md#on-disk) are in `data/worlds/<id>/`). Edit it on
  the box and every open client rebuilds within about a second (the server
  watches the file). A broken JSON save keeps the last good world running
  and shows the parse error in the HUD; API writes are refused (409) until
  the file parses again, so a half-finished hand edit is never overwritten.
  To reset to the seed world, delete `world.json` and restart the container.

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

## Roadmap

1. **World scaffold** (done): walk/fly, phone controls, spec, live reload.
2. **Write API** (done): validated `POST/PUT/DELETE /api/assets` with a
   bearer token and atomic `world.json` writes, `/api/validate`,
   `/api/describe`, and preview thumbnails rendered by headless Chromium from
   the same client code, so no Blender is needed.
   - **Shooting** (done): projectiles, server-side HP, destroy = soft delete
     with explosion, restore, graveyard GC, incremental client reloads.
3. **Hermes** (built): the [worldsmith](world/worldsmith.md#hermes-worldsmith) MCP server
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

## Section finder

Code comments cite this file by section name, such as `docs/world.md "Shooting"`. The sections now live here ("threat model" is in
[Shooting](world/api.md#shooting), "visible / collider" in [Blob meshes](world/code-mode.md#blob-meshes)):

- **[Write API, shooting, previews](world/api.md):** [Write API](world/api.md#write-api) · [Shooting](world/api.md#shooting) · [Preview thumbnails](world/api.md#preview-thumbnails)
- **[Several worlds](world/worlds.md):** [Picking a world](world/worlds.md#picking-a-world) · [Managing worlds](world/worlds.md#managing-worlds) · [Removed assets](world/worlds.md#removed-assets) · [Moving, copying, renaming](world/worlds.md#moving-copying-renaming) · [On disk](world/worlds.md#on-disk)
- **[Admin pages](world/admin.md):** [Using it](world/admin.md#using-it) · [Signing in](world/admin.md#signing-in) · [Pictures](world/admin.md#pictures)
- **[Asset spec](world/spec.md):** [Asset spec](world/spec.md#asset-spec) · [Spec v2: generated geometry](world/spec.md#spec-v2-generated-geometry) · [mesh](world/spec.md#mesh) · [extrude](world/spec.md#extrude) · [lathe](world/spec.md#lathe) · [tube](world/spec.md#tube) · [instances](world/spec.md#instances) · [repeat](world/spec.md#repeat) · [Budgets](world/spec.md#budgets) · [Storage: blobs](world/spec.md#storage-blobs) · [Physics and shooting](world/spec.md#physics-and-shooting) · [Performance](world/spec.md#performance) · [Examples and generators](world/spec.md#examples-and-generators)
- **[Worldsmith](world/worldsmith.md):** [Hermes: worldsmith](world/worldsmith.md#hermes-worldsmith) · [Where things go](world/worldsmith.md#where-things-go)
- **[Object mode](world/objects.md):** [Object mode: draw_object](world/objects.md#object-mode-draw_object) · [Object mode: reads-as check](world/objects.md#object-mode-reads-as-check) · [Probe (2026-12-19, qwen4-35b direct, not via Hermes)](world/objects.md#probe-2026-12-19-qwen4-35b-direct-not-via-hermes)
- **[Vibe and fractal modes](world/curves.md):** [Vibe mode: draw_curves](world/curves.md#vibe-mode-draw_curves) · [The functions](world/curves.md#the-functions) · [Checks (worldgen/vibe.py)](world/curves.md#checks-worldgenvibepy) · [Fit, density, parts](world/curves.md#fit-density-parts) · [Low poly](world/curves.md#low-poly) · [Flow parts (client)](world/curves.md#flow-parts-client) · [What the traces showed (2026-12-02) and the fixes](world/curves.md#what-the-traces-showed-2026-12-02-and-the-fixes) · [Shape meter](world/curves.md#shape-meter) · [Meaning numbers](world/curves.md#meaning-numbers) · [Inspiration](world/curves.md#inspiration) · [IDEAS line, ring check, friendlier errors (round 4, 2026-12-02)](world/curves.md#ideas-line-ring-check-friendlier-errors-round-4-2026-12-02) · [Fractal mode: grow_fractal](world/curves.md#fractal-mode-grow_fractal) · [Probe results (2026-12-01, coder-30b direct, not via Hermes)](world/curves.md#probe-results-2026-12-01-coder-30b-direct-not-via-hermes)
- **[SDF parts](world/sdf.md):** [SDF parts](world/sdf.md#sdf-parts) · [Hermes: build_sdf](world/sdf.md#hermes-build_sdf)
- **[Code mode](world/code-mode.md):** [Code mode](world/code-mode.md#code-mode) · [Code mode: build_from_code](world/code-mode.md#code-mode-build_from_code) · [Runner security](world/code-mode.md#runner-security) · [The file flow (older, still supported)](world/code-mode.md#the-file-flow-older-still-supported) · [Code mode: tools, not templates](world/code-mode.md#code-mode-tools-not-templates) · [Anti-copy](world/code-mode.md#anti-copy) · [Blob meshes](world/code-mode.md#blob-meshes) · [The sandbox image](world/code-mode.md#the-sandbox-image)
- **[Deploy and testing](world/deploy.md):** [Deploy](world/deploy.md#deploy) · [HTTPS (optional)](world/deploy.md#https-optional) · [Testing](world/deploy.md#testing)
