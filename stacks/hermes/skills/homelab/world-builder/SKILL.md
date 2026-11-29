---
name: world-builder
description: Build, add, place, change, move or remove things in the household's low-poly 3D world (the walkable game world at 192.168.0.13:8770) — "build a well by the pond", "add a red mailbox near the plaza", "make the tower taller", "remove the crate stack" — using the mcp_worldsmith_* tools (describe, design brief, validate, multi-view preview with a scored critique, place) — by hand-written spec for small things, or by code mode (a Python generator script run in the sandbox with the worldgen library) for mazes, towers, castles, fractals, sculptures and animals. Not for Home Assistant devices, not for real-world objects or the cameras.
version: 3.0.0
author: homelab
license: MIT
platforms: [linux]
metadata:
  hermes:
    tags: [world, 3d, build, asset, game, low-poly, model, place, worldsmith, design, homelab]
    category: homelab
---

# World builder (worldsmith)

The house has a small low-poly 3D world people walk around in from their
phones. Everything in it is an **asset spec**: a JSON list of primitive parts
attached to each other, placed near a named landmark. Small things you
write as a spec by hand; anything big, repetitive or organic you generate
with a short Python script (code mode, see "Advanced shapes"). The world
server checks every spec and explains mistakes.

You can't see pictures, but a vision model can: every preview is a **contact
sheet** (front, 3/4 and top views in one image) that it scores 1–10 against
your intent and your design brief. Use that loop — it is what turns a pile of
coloured cylinders into something people want to walk up to.

Everything you place, change or remove is restorable, and you may only
change or remove what **you** built (`yours` in `describe_world`) unless the
user names that exact asset — then pass `force=true`.

## The flow (follow it in order)

1. **Where.** Call `mcp_worldsmith_describe_world`. Pick a landmark (`plaza`,
   `pond`, ...) the user mentioned or that suits the object, and an `offset`
   [x, 0, z] of a few metres that doesn't overlap an existing asset (compare
   with their `at` and `size`). Pick a short snake_case name that isn't taken.
2. **Design brief (before any parts).** Write 3–5 short lines:
   - *Concept* — what it is and its character ("a cosy fisherman's hut, a bit weathered").
   - *Silhouette* — the big shapes that make it readable from 20 m away.
   - *Palette* — 3–4 colours that belong together (hex), one accent.
   - *Scale* — overall height/width in metres, next to a 1.8 m person.
   - *Details* — 3+ secondary details (trim, base, cap, windows, railing,
     chimney, sign...) and which landmark it faces.
   Show the brief to the user in your reply (short), and pass it to every
   `render_preview` as `brief=`. worldsmith saves it with the asset, so later
   edits keep the same intent.
3. **Geometry.** Big, repetitive or organic (a maze, a castle, a tower with
   rows of windows, an animal)? Use **code mode** ("Advanced shapes" below)
   instead of typing parts. Otherwise write `parts` from the brief: big
   shapes first, then the details. The first part rests on the ground; every other part uses
   `attach: {to: <an EARLIER part id>, anchor: top|bottom|front|back|left|right|center}`.
   Use `align: "bottom"` to stand a side part on the same floor (a door).
   Nudge with a small `attach.offset`, never with absolute positions. See the
   style guide below.
4. **Physics.** `static` (default) for buildings, trees, furniture, anything
   that shouldn't move. `dynamic` only for loose props (a ball, a crate) —
   they fall and can be pushed. Pick a `material` (wood, stone, metal...).
5. **Validate.** `mcp_worldsmith_validate_spec(spec)`. If `ok` is false, fix
   EVERY listed error and validate again. Don't preview or place an invalid spec.
6. **Preview + critique.** `mcp_worldsmith_render_preview(spec=..., intent="a
   fisherman's hut", brief="<your brief>")`. Show the user the picture: copy
   the returned `image` value (it starts with `MEDIA:`) onto **its own line**
   in your reply, exactly as given. Relay the score and the main problem in
   one line.
7. **Iterate until it's good.** Read the critique (below). If `score` is
   **below 7**, apply the `fixes` (and anything in `problems`), validate,
   and preview again with the same brief. Stop when the score is 7 or more,
   or after **2 fix rounds** (3 previews) — then show the best one and say in
   one line what is still off. The tool's `next` field tells you where you are.
8. **Confirm, then place.** Ask "Place it?" and call
   `mcp_worldsmith_place_asset(spec)` when the user agrees. Say where it is
   ("next to the plaza, east side").

If the user says "just build it" (or the request comes from a scheduled job
with nobody to ask): brief → validate → preview + critique (iterate as above)
→ place, with no confirmation step. Still show the final picture.

**Two different ideas?** When you can see two genuinely different designs
(a round tower vs a square keep), you may call
`mcp_worldsmith_compare_previews(candidates=[specA, specB], intent=..., brief=...)`
(2–3 specs, each validated). The vision model picks the best (`best` = "A"/"B"/"C")
with reasons and a score per candidate. Continue with the winner. It is
slower (one render per candidate), so only use it when the choice matters
or the user asked for options.

Changes: "make it taller / move it / recolour it" = `mcp_worldsmith_get_asset(name)`
(it returns the spec AND the saved `brief`), edit that spec in the spirit of
the brief, validate, `render_preview(spec=...)` (the saved brief is reused
automatically), then `mcp_worldsmith_update_asset(name, spec)` with the WHOLE
spec (not just the changed parts).
"Remove it" = `mcp_worldsmith_remove_asset(name)`; "bring it back" =
`mcp_worldsmith_restore_asset(name)`.

## Reading the critique

`render_preview` returns:

- `score` — 1–10 (1 unrecognisable, 4 recognisable but crude or broken,
  7 good and matches the brief, 9 impressive). Missing = the vision model
  was unavailable or answered in free text; then go by `critique` alone.
- `critique` — compact text, e.g.

  ```
  score 4/10; looks like the intent: yes
  problems: roof floats above the walls (front) | plain grey walls, no detail
  fixes: attach the roof to the walls' top | add a wooden door and two windows on the front
  ```

  `problems` name the part and the view where the model saw it; `fixes` are
  concrete changes. Apply the fixes that make sense; ignore ones that fight
  the brief or the user's words.
- `critique_note` — why there's no critique (vision model off or down). The
  preview still worked: show it and carry on without iterating.
- `views`, `size_m`, `preview_round`, `next` — what the sheet shows, the
  overall size, which preview this was, and what to do next.

The vision model sees the sheet at ~1160×384 px. It can miss tiny parts; if
it says something is missing that you know is there, make it bigger or a
more contrasting colour rather than arguing.

## Style guide (low-poly that looks deliberate)

- **Cohesive palette.** 3–4 colours per asset plus one accent. Muted bases
  (stone `#8d8d8d`, wood `#6d4c41`, plaster `#f4f1ea`, slate `#37474f`) with
  one saturated accent (`#c0392b` red, `#2e86c1` blue, `#f1c40f` yellow).
  Avoid pure `#ff00ff`/`#00ff00`-style colours and avoid every part a
  different colour.
- **Proportion.** Real scale (a person 1.8 m, a door 2 × 1 m, a house 4–8 m
  wide). Roofs overhang walls by 10–20 %. Bases are wider than what stands on
  them. Thin things (posts, poles) are thin: 0.05–0.15 m.
- **Secondary detail is what makes it.** Add trims, a base or plinth, caps
  and finials, door + windows on the front, railings, a chimney, a sign,
  bands of accent colour. 8–15 parts beats 3; buildings get **at least 8**
  (base, body, roof/top + details), and anything with repeated features
  (windows, merlons, columns, railings) gets them all — use `repeat`,
  `instances` or code mode instead of leaving them out.
- **Vary sizes.** One dominant shape, a few medium ones, several small ones.
  Repeating the same size everywhere reads as a toy.
- **Nothing floats.** Every part touches what it attaches to; use `anchor`
  and `align`, and check the front view for gaps.
- **Front faces +Z.** Put the door, sign or face of the object on the front;
  the top view shows the front at the bottom.
- **Dynamic only for props.** Buildings, trees and furniture are static.

## "Make it impressive" checklist (before the first preview)

- [ ] Reads as the thing from its silhouette alone?
- [ ] A base/plinth or footing, and a cap/roof/top detail?
- [ ] At least 3 secondary details from the brief?
- [ ] 3–4 colours that go together, one accent?
- [ ] One dominant shape, varied part sizes?
- [ ] Nothing floating, nothing sunk out of sight?
- [ ] Sized next to a 1.8 m person, not a toy and not a skyscraper?
- [ ] "Impressive" / "detailed" / a building: 8+ parts at the very least,
      every repeated feature present (all the windows, the whole railing),
      a lathe or tapered shape instead of a plain cylinder — or code mode
      (`architecture.lighthouse()` is 19 parts with a railed gallery).

## Worked examples

A stone well (static, 8 parts; brief: "rustic village well — round stone
ring on a wider footing, two posts and a red shingle roof; stone grey,
dark wood, red accent; 2.6 m tall; details: footing, rim, water,
crossbeam"). The beam sits on the posts: footing 0.15 + ring 0.65 = 0.8, + offset 1.15 = beam bottom 1.95, beam top 2.05 = post top (0.15 + 1.9).

```json
{"name": "stone_well", "role": "structure", "placement": {"near": "pond", "offset": [-7, 0, 2]},
 "parts": [
  {"id": "footing", "shape": "cylinder", "radius": 1.1, "height": 0.15, "color": "#6f6f6f"},
  {"id": "ring", "shape": "cylinder", "radius": 0.9, "height": 0.65, "color": "#8d8d8d", "attach": {"to": "footing", "anchor": "top"}},
  {"id": "rim", "shape": "cylinder", "radius": 0.95, "height": 0.08, "color": "#a6a6a6", "attach": {"to": "ring", "anchor": "top"}},
  {"id": "water", "shape": "cylinder", "radius": 0.7, "height": 0.02, "color": "#2e86c1", "attach": {"to": "rim", "anchor": "top"}},
  {"id": "post_l", "shape": "box", "size": [0.12, 1.9, 0.12], "color": "#6d4c41", "attach": {"to": "ring", "anchor": "left", "align": "bottom"}},
  {"id": "post_r", "shape": "box", "size": [0.12, 1.9, 0.12], "color": "#6d4c41", "attach": {"to": "ring", "anchor": "right", "align": "bottom"}},
  {"id": "beam", "shape": "box", "size": [2.0, 0.1, 0.1], "color": "#5d4037", "attach": {"to": "ring", "anchor": "top", "offset": [0, 1.15, 0]}},
  {"id": "roof", "shape": "cone", "radius": 1.15, "height": 0.6, "color": "#a04000", "attach": {"to": "beam", "anchor": "top"}}],
 "physics": {"body": "static", "material": "stone"}}
```

A street lamp (static, 6 parts, stacked with `top`; brief: "classic park
lamp — slim dark pole on a stepped base, warm globe under a hat; slate,
warm yellow; 4 m"):

```json
{"name": "street_lamp_2", "role": "decoration", "placement": {"near": "plaza", "offset": [-3, 0, 2]},
 "parts": [
  {"id": "base", "shape": "box", "size": [0.5, 0.2, 0.5], "color": "#37474f"},
  {"id": "step", "shape": "box", "size": [0.3, 0.2, 0.3], "color": "#455a64", "attach": {"to": "base", "anchor": "top"}},
  {"id": "pole", "shape": "cylinder", "radius": 0.06, "height": 2.8, "color": "#37474f", "attach": {"to": "step", "anchor": "top"}},
  {"id": "collar", "shape": "cylinder", "radius": 0.12, "height": 0.08, "color": "#455a64", "attach": {"to": "pole", "anchor": "top"}},
  {"id": "lamp", "shape": "sphere", "radius": 0.25, "color": "#ffe082", "attach": {"to": "collar", "anchor": "top"}},
  {"id": "hat", "shape": "cone", "radius": 0.32, "height": 0.2, "color": "#37474f", "attach": {"to": "lamp", "anchor": "top"}}],
 "physics": {"body": "static", "material": "metal"}}
```

A crate stack (dynamic: one rigid body, so the whole stack tips and slides
together when pushed or shot):

```json
{"name": "crate_stack", "role": "prop", "placement": {"near": "plaza", "offset": [4, 0, -3]},
 "parts": [
  {"id": "low_a", "shape": "box", "size": [0.8, 0.8, 0.8], "color": "#a0522d"},
  {"id": "low_b", "shape": "box", "size": [0.8, 0.8, 0.8], "color": "#8b4513", "attach": {"to": "low_a", "anchor": "right", "align": "bottom", "offset": [0.05, 0, 0]}},
  {"id": "top", "shape": "box", "size": [0.8, 0.8, 0.8], "color": "#cd853f", "attach": {"to": "low_a", "anchor": "top", "offset": [0.4, 0, 0]}}],
 "physics": {"body": "dynamic", "material": "wood"}}
```

## Advanced shapes (spec v2) and code mode

### Which way to build

| What | How |
|---|---|
| A small thing from a few simple shapes (mailbox, well, lamp, crate stack; up to ~15 parts) | hand-written JSON spec, the flow above |
| Anything **repetitive, mathematical or algorithmic**: a maze, a castle with 50 merlons, a tower with 40 windows, a temple's columns, fractals, spirals, a galaxy, a knot, terrain | **code mode** (below) |
| Anything **organic**: animals, creatures, blobby sculptures, a snowman | code mode with `blob` / `creatures` |
| A lighthouse, a tower, a castle, a temple, a bridge | code mode with `architecture` (detailed out of the box: 10-20+ parts) |

If you'd have to type more than ~15 parts, or the same shape over and over,
or numbers you'd compute anyway: write code. Never paste a generated spec
into `validate_spec` / `place_asset` — big specs go by file.

### Code mode

You write a short Python script, run it in your sandbox, and the script writes
`/reports/world/gen/<name>.spec.json`. worldsmith reads that file by name.

1. Brief first, as always (concept, silhouette, palette, scale, details).
2. Write the script to `/reports/world/gen/<name>.py` with your file tool.
   Start from the library (`/opt/data/skills/homelab/world-builder/scripts/worldgen/`,
   each module's docstring lists its functions; `python3 <module>.py --help`
   shows the example's options):

   ```python
   import sys; sys.path.insert(0, "/opt/data/skills/homelab/world-builder/scripts")
   from worldgen import spec as S, maze        # + fractals surfaces curves patterns architecture blob creatures
   S.write(maze.maze_spec("stone_maze", cols=12, rows=12, near="lookout", offset=[0, 0, 14]))
   ```
3. Run it **as a file**: `python3 /reports/world/gen/<name>.py` (never
   `python3 -c` or a heredoc: the approval guard blocks those).
   `spec.write()` checks the budgets and prints either `wrote ... N parts,
   N triangles` + the next step, or `SPEC PROBLEMS` — fix the script and run
   it again.
4. `mcp_worldsmith_preview_from_file(name="<name>", intent=..., brief=...)` —
   contact sheet + score, exactly like `render_preview`; show the `MEDIA:` line.
5. **Iterate by editing the script**, not JSON: apply the critique's fixes
   to the code (bigger windows, more floors, another colour, `scale=2`),
   rerun, preview again. Same rule: below 7, at most 2 fix rounds.
6. `mcp_worldsmith_place_from_file(name="<name>")` places it (it previews
   first if you haven't previewed this exact version). Name taken and it's
   yours: `mcp_worldsmith_update_from_file(name=...)`. `validate_file(name)`
   checks without rendering. Errors come back saying what to change in the
   script.

The library (all lengths in metres, front = +Z, things stand on y=0):

- `spec`: parts (`box sphere cylinder cone mesh extrude_grid extrude_polygon
  lathe tube instances item`, `on(to, anchor)` for attach), `asset(name,
  parts, near=, offset=, role=, material=)`, `write(spec)`; colours `hsv(t)`,
  `gradient([...], t)`, `shade(c, 0.8)`; `align_y(direction)` rotation to
  stand a cylinder along a segment.
- `maze`: `maze_spec(name, cols, rows, seed, algo="backtracker"|"prim", cell, height)`.
- `architecture`: `tower(floors, radius, windows)`, `lighthouse(floors)`,
  `castle_wall(width, depth, height)`, `temple(cols, rows)`, `bridge(span)` —
  each returns parts; combine them with your own.
- `fractals`: `menger_parts(level<=3)`, `sierpinski_parts(level)`,
  `lsystem_parts(fractals.FERN | TREE | BUSH, size)`.
- `surfaces`: `param_mesh(f(u, v), nu, nv)` for any surface, `torus klein
  mobius seashell wave_terrain heightfield`, `gyroid()` voxels.
- `curves`: `fit(points, size, lift)` -> tube points; `lorenz torus_knot
  lissajous helix rose spiral`.
- `patterns`: `phyllotaxis galaxy spiral ring scatter` -> instance items.
- `blob`: `Blob(smooth)` + `add(sphere|ellipsoid|capsule|box|torus, color)`,
  `cut(...)`, `parts(name, budget=3000)`: one low-poly mesh with per-face
  colours plus invisible colliders.
- `creatures`: `animal("cat"|"horse"|"dog"|"giraffe"|"fox"|"penguin"|"robin"|"goldfish", scale=1)`
  or `quadruped(body_len, leg_len, neck_len, neck_angle, head_len, ears=, tail=, mane=, palette=, pattern=)`.
  Real size by default (a cat is 0.7 m): `scale=2.5` for a statue people notice.

### Worked examples (code mode)

A 12x12 hedge maze (brief: "a hedge maze people can get lost in; dark green
hedges on sand paths, 2.2 m walls, entrance facing the lookout"):

```python
import sys; sys.path.insert(0, "/opt/data/skills/homelab/world-builder/scripts")
from worldgen import spec as S, maze
S.write(maze.maze_spec("hedge_maze_2", cols=12, rows=12, seed=4, near="lookout", offset=[0, 0, 14]))
```

A torus-knot sculpture on a plinth (curves + parts by hand):

```python
import sys; sys.path.insert(0, "/opt/data/skills/homelab/world-builder/scripts")
from worldgen import spec as S, curves as C
pts = C.fit(C.torus_knot(p=3, q=7), size=4.0, lift=0.6, n=600, closed=True)  # lowest point on the cap (0.5 + 0.12)
parts = [S.cylinder("plinth", 1.2, 0.5, "#37474f"),
         S.cylinder("cap", 1.35, 0.12, "#c9a227", attach=S.on("plinth", "top")),
         S.tube("knot", pts, 0.28, closed=True, gradient=["#ff3cac", "#2b86c5"], at=[0, 0, 0])]
S.write(S.asset("knot_sculpture", parts, near="plaza", offset=[-6, 0, 3], material="metal"))
```

A potted fern (an L-system; leaves are looks-only, branches collide):

```python
import sys; sys.path.insert(0, "/opt/data/skills/homelab/world-builder/scripts")
from worldgen import spec as S, fractals as R
parts = [S.cylinder("pot", 0.6, 0.5, "#a0522d")] + [dict(p, at=[0, 0.45, 0]) for p in R.lsystem_parts(R.FERN, size=3.5)]
S.write(S.asset("big_fern", parts, near="pond", offset=[-7, 0, 3], role="plant"))
```

A cat (statue size, turned to face the plaza):

```python
import sys; sys.path.insert(0, "/opt/data/skills/homelab/world-builder/scripts")
from worldgen import spec as S, creatures as C
parts = C.animal("cat", scale=2.5)            # orange tabby; or C.quadruped(**dict(C.PRESETS["cat"], palette={...}))
S.write(S.asset("plaza_cat", parts, near="plaza", offset=[5, 0, 4], rotate_y=-30, role="animal"))
```

Then for each: `python3 /reports/world/gen/<name>.py` →
`preview_from_file(name=...)` → fix the script while the score is below 7 →
`place_from_file(name=...)`.

### Spec v2 part types (hand-written JSON too)

`mesh` (vertices + faces), `extrude` (a footprint polygon pulled up, or an
ASCII `grid` of walls), `lathe` (a profile revolved: vases, towers, domes),
`tube` (along a named curve or points), `instances` (one shape, up to 5000
copies), and `repeat` on any part (`linear`, `grid`, `radial`, `curve`).
`spec_reference` has the fields; budgets per asset: 256 parts, 50 000
triangles (20 000 per part), 5000 copies. A part with `"collider": false`
only looks (leaves, sparkles); `"visible": false` only collides.

## Common mistakes (the validator or the critique will catch them — avoid them up front)

- **Skipping the brief.** Specs written straight from the request come out
  as 3 primitives (an "impressive lighthouse" came out as 5 parts once).
  Brief first, then parts.
- **Hand-typing what code should compute.** 40 windows, a maze, a spiral:
  code mode. A generated spec goes by file (`*_from_file`), never pasted.
- **Absolute coordinates.** Don't give parts `at` positions or put world
  coordinates in `offset`. Attach to a part; place near a landmark.
- **Forward references.** `attach.to` must name a part listed EARLIER. Order
  parts from the ground up: base first, roof last.
- **Giant or tiny sizes.** Metres, real scale. Every dimension 0.02–60.
- **Rotated parts attach as if unrotated.** A cylinder with `rotation [90,0,0]`
  still attaches by its upright height, so it floats or sinks. Prefer a box,
  or correct with `attach.offset`, and check the front view.
- **Everything dynamic.** A dynamic house collapses into a pile. Static unless
  it's a loose prop.
- **A placement that overlaps** an existing asset — check `at`/`size` in
  `describe_world` and move the offset a few metres.
- **Name taken** (place fails "already exists"): pick a new name, or
  `update_asset` if it's yours.
- **Iterating forever.** At most 2 fix rounds, then show what you have.
