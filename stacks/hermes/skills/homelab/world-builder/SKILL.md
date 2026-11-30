---
name: world-builder
description: Build, add, place, change, move or remove things in the household's low-poly 3D world (the walkable game world at 192.168.0.13:8770) — "build a fountain by the pond", "add a bench near the plaza", "make it taller", "remove the block stack" — using the mcp_worldsmith_* tools (describe, design brief, validate, multi-view preview with a scored critique, place). You design every object yourself, from scratch — by hand-written spec for small things, or by code mode (your own Python generator, run in the sandbox, using the worldgen toolkit of geometry tools — it has no ready-made objects) for anything big, repetitive, mathematical or organic. Not for Home Assistant devices, not for real-world objects or the cameras.
version: 4.0.0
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
phones. Everything in it is an **asset spec**: a JSON list of parts attached
to each other, placed near a named landmark. Small things you write as a
spec by hand; anything big, repetitive, mathematical or organic you
generate with a short Python script you write yourself (code mode, below).
The world server checks every spec and explains mistakes.

**You are the designer.** Nothing here hands you a finished object: the
worldgen toolkit gives you *tools* (surfaces from your formulas, SDF
modelling, curves, L-systems, noise, grids, colours, budgets), never
shapes. Whatever the user asks for, you work out what it looks like and
build it from those tools. **Never copy another asset's spec or geometry; build from scratch.**
(worldsmith only shows you full specs of assets *you* built, and refuses a
spec that reuses another asset's stored geometry.)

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
2. **Study the subject, then write the design brief (before any parts).**
   See "Studying the subject" below. The brief is 4–6 short lines:
   - *Concept* — what it is and its character ("a weathered fountain, a bit lopsided").
   - *Silhouette* — the big shapes that make it readable from 20 m away.
   - *Proportions* — the key ratios, in numbers ("bowl 2.4 m wide, 3× its height").
   - *Features* — the 3–5 details that make it *this* thing and not a
     generic blob, and how each will be built.
   - *Palette* — 3–4 colours that belong together (hex), one accent.
   - *Scale* — overall height/width in metres, next to a 1.8 m person.
   Show the brief to the user in your reply (short), and pass it to every
   `render_preview` / `preview_from_file` as `brief=`. worldsmith saves it
   with the asset, so later edits keep the same intent.
3. **Geometry.** Pick the technique ("Which technique" below). Small and
   made of a few distinct solids: write `parts` from the brief, big shapes
   first, then the details. Anything else: **code mode**. The first part
   rests on the ground; every other part uses
   `attach: {to: <an EARLIER part id>, anchor: top|bottom|front|back|left|right|center}`.
   Use `align: "bottom"` to stand a side part on the same floor (a door).
   Nudge with a small `attach.offset`, never with absolute positions.
4. **Physics.** `static` (default) for structures, furniture, anything
   that shouldn't move. `dynamic` only for loose props (a ball, a crate) —
   they fall and can be pushed. Pick a `material` (wood, stone, metal...).
5. **Validate.** `mcp_worldsmith_validate_spec(spec)` (code mode:
   `validate_file(name)`). If `ok` is false, fix EVERY listed error and
   validate again. Don't preview or place an invalid spec.
6. **Preview + critique.** `mcp_worldsmith_render_preview(spec=..., intent="a
   weathered fountain", brief="<your brief>")` (code mode:
   `preview_from_file(name=...)`). Show the user the picture: copy the
   returned `image` value (it starts with `MEDIA:`) onto **its own line**
   in your reply, exactly as given. Relay the score and the main problem in
   one line.
7. **Iterate until it's good.** Read the critique (below). If `score` is
   **below 7**, apply the `fixes` (and anything in `problems`), validate,
   and preview again with the same brief. Stop when the score is 7 or more,
   or after **2 fix rounds** (3 previews) — then show the best one and say in
   one line what is still off. The tool's `next` field tells you where you are.
8. **Confirm, then place.** Ask "Place it?" and call
   `mcp_worldsmith_place_asset(spec)` (code mode: `place_from_file(name)`)
   when the user agrees. Say where it is ("next to the plaza, east side").

If the user says "just build it" (or the request comes from a scheduled job
with nobody to ask): study → brief → build → validate → preview + critique
(iterate as above) → place, with no confirmation step. Still show the final
picture.

**Two different ideas?** When you can see two genuinely different designs,
you may call `mcp_worldsmith_compare_previews(candidates=[specA, specB], intent=..., brief=...)`
(2–3 specs, each validated). The vision model picks the best (`best` = "A"/"B"/"C")
with reasons and a score per candidate. Continue with the winner. It is
slower (one render per candidate), so only use it when the choice matters
or the user asked for options.

Changes: "make it taller / move it / recolour it" on something **you**
built = `mcp_worldsmith_get_asset(name)` (it returns the spec AND the saved
`brief`), edit that spec in the spirit of the brief (or edit and rerun your
script), validate, preview, then `mcp_worldsmith_update_asset(name, spec)`
with the WHOLE spec (code mode: `update_from_file(name)`). For an asset
you didn't build, `get_asset` returns only a summary (size, part count);
only if the user asked to change that exact asset, `get_asset(name,
force=true)` gives its spec, and it may only go back to that same asset
with `update_asset(name, spec, force=true)`.
"Remove it" = `mcp_worldsmith_remove_asset(name)`; "bring it back" =
`mcp_worldsmith_restore_asset(name)`.

## Studying the subject

The difference between a lump and something recognisable is how well you
looked at the subject before building. Before any code or parts, think it
through and write it down (the brief):

1. **Silhouette first.** Picture it from the front and from the side. What
   outline would someone recognise in black against the sky? List the 2–4
   big masses that make that outline, largest first.
2. **Proportions in numbers.** Pick one reference length (overall height,
   or the main mass's length) and express everything else as a ratio of it:
   "the upper mass is 0.4× the lower one", "the supports are 0.1× as thick
   as they are long", "it is twice as long as it is tall". Most "looks
   wrong" critiques are a wrong ratio.
3. **Characteristic features.** What 3–5 details separate this subject from
   its nearest look-alikes? Those are worth exaggerating slightly at low
   poly (a distinctive outline, a protruding part, a pattern, a colour
   contrast). Generic details don't help recognition; characteristic ones do.
4. **Pose / orientation.** Which way does it face (front = +Z)? Is it
   symmetric (build one side, `geometry.mirror` the other)? What touches
   the ground?
5. **Decompose.** For each mass and feature, name the primitive or method:
   an ellipsoid, a tapered capsule between two joints, a lathe profile, a
   formula, a grid you fill with rules, N copies placed by a loop.
6. **Colour.** Base colours from the subject, then one accent; colour by
   region (each SDF piece or part its own colour), or by a function
   (gradient up the height, bands, speckle from noise).

If you aren't sure what something looks like, reason from what it is for
and how it is made (what holds it up, what moves, what people touch), and
say in the brief what you assumed.

## Which technique

| The subject (or a part of it) is... | Build it with | Toolkit |
|---|---|---|
| a few distinct solid pieces (up to ~15 parts) | hand-written JSON parts, the flow above | — |
| smooth, rounded, blended, organic | SDF modelling: position primitives, blend with `k`, cut hollows | `blob` |
| defined by a formula you can write | your f(u, v) surface or f(t) curve | `geometry.parametric_surface`, `geometry.sample_curve` + `tube_from_points` |
| round in plan (symmetric around an axis) | a profile you draw, revolved | `geometry.lathe` |
| a footprint pulled up | your polygon, extruded | `geometry.extrude_polygon` |
| a layout of cells: walls, floors, terraces, tiles | YOUR algorithm fills a grid, then extrude it | `grid` |
| many copies of one shape (rows, rings, scatter) | positions computed in a loop -> `instances` | `spec.instances`, `geometry.ring / grid_points / scatter` |
| branching, growing, self-similar | an L-system with YOUR axiom and rules, or your own recursion | `lsystem` |
| rough, natural, irregular | noise added to a field or a height | `noise` + `blob.custom` / `geometry.heightfield` |

Mix them: an SDF main form on a lathe base with instanced details is
normal. If you'd type more than ~15 parts, the same shape over and over,
or numbers you'd compute anyway: write code. Never paste a generated spec
into `validate_spec` / `place_asset` — big specs go by file.

When the request is itself an algorithm or a structure (a layout of walls,
a pattern, a recursive shape), **write that algorithm yourself** in your
script: the toolkit gives you the grid, the flood-fill to check
connectivity, the extrusion — not the layout.

## Reading the critique

`render_preview` / `preview_from_file` return:

- `score` — 1–10 (1 unrecognisable, 4 recognisable but crude or broken,
  7 good and matches the brief, 9 impressive). Missing = the vision model
  was unavailable or answered in free text; then go by `critique` alone.
- `critique` — compact text, e.g.

  ```
  score 4/10; looks like the intent: yes
  problems: top piece floats above the body (front) | one flat grey colour, no detail
  fixes: attach the top piece to the body's top | add a darker trim band and a contrasting accent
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
more contrasting colour rather than arguing. "Doesn't look like X" means go
back to your study: which silhouette mass or proportion is off?

## Style guide (low-poly that looks deliberate)

- **Cohesive palette.** 3–4 colours per asset plus one accent. Muted bases
  (stone `#8d8d8d`, wood `#6d4c41`, plaster `#f4f1ea`, slate `#37474f`) with
  one saturated accent (`#c0392b` red, `#2e86c1` blue, `#f1c40f` yellow), or
  derive them: `color.analogous(hue)` + `color.complement(...)`.
  Avoid pure `#ff00ff`/`#00ff00`-style colours and avoid every part a
  different colour.
- **Proportion.** Real scale (a person 1.8 m, a door 2 × 1 m, a house 4–8 m
  wide). Caps and roofs overhang by 10–20 %. Bases are wider than what
  stands on them. Thin things are thin: 0.05–0.15 m.
- **Secondary detail is what makes it.** Trims, a base or plinth, caps,
  openings on the front, railings, bands of accent colour. 8–15 parts beats
  3; anything with repeated features gets them all — compute them in a
  loop (`instances`, `repeat`) instead of leaving them out.
- **Vary sizes.** One dominant shape, a few medium ones, several small ones.
  Repeating the same size everywhere reads as a toy.
- **Nothing floats.** Every part touches what it attaches to; use `anchor`
  and `align` (or `geometry.ground` for meshes), and check the front view.
- **Front faces +Z.** Put the face, opening or sign on the front; the top
  view shows the front at the bottom.
- **Dynamic only for props.** Structures and furniture are static.

## "Make it impressive" checklist (before the first preview)

- [ ] Studied: silhouette masses, proportions in numbers, 3–5 characteristic features written down?
- [ ] Reads as the thing from its silhouette alone?
- [ ] A base/plinth or footing, and a top detail?
- [ ] Every characteristic feature from the brief actually built?
- [ ] 3–4 colours that go together, one accent?
- [ ] One dominant shape, varied part sizes?
- [ ] Nothing floating, nothing sunk out of sight?
- [ ] Sized next to a 1.8 m person, not a toy and not a skyscraper?
- [ ] "Impressive" / "detailed" / a building: 8+ parts at the very least,
      every repeated feature present, a lathe or SDF form instead of a
      plain cylinder where it helps — or code mode.
- [ ] Built from scratch: no other asset's spec, parts or geometry reused.

## Hand-written spec: how attach works

An abstract example (8 parts) to show the mechanics, not a design to
reuse: a plinth, a column standing on it, a cap, a side block standing on
the same floor, a sphere on top, a nudged ring. Heights add up: plinth 0.3
+ column 2.0 = cap bottom 2.3.

```json
{"name": "attach_demo", "role": "decoration", "placement": {"near": "plaza", "offset": [-6, 0, 3]},
 "parts": [
  {"id": "plinth", "shape": "box", "size": [1.6, 0.3, 1.6], "color": "#6f6f6f"},
  {"id": "column", "shape": "cylinder", "radius": 0.35, "height": 2.0, "color": "#d8c9a3", "attach": {"to": "plinth", "anchor": "top"}},
  {"id": "cap", "shape": "box", "size": [1.0, 0.15, 1.0], "color": "#8d6e63", "attach": {"to": "column", "anchor": "top"}},
  {"id": "orb", "shape": "sphere", "radius": 0.3, "color": "#2e86c1", "attach": {"to": "cap", "anchor": "top"}},
  {"id": "side_block", "shape": "box", "size": [0.5, 0.8, 0.5], "color": "#8d8d8d", "attach": {"to": "plinth", "anchor": "right", "align": "bottom"}},
  {"id": "side_top", "shape": "cone", "radius": 0.35, "height": 0.4, "color": "#c0392b", "attach": {"to": "side_block", "anchor": "top"}},
  {"id": "band", "shape": "cylinder", "radius": 0.4, "height": 0.1, "color": "#c0392b", "attach": {"to": "column", "anchor": "center"}},
  {"id": "front_plate", "shape": "box", "size": [0.6, 0.4, 0.05], "color": "#f4f1ea", "attach": {"to": "plinth", "anchor": "front", "offset": [0, 0.05, 0]}}],
 "physics": {"body": "static", "material": "stone"}}
```

`dynamic` = one rigid body: the whole group tips and slides together when
pushed or shot:

```json
{"name": "block_stack", "role": "prop", "placement": {"near": "plaza", "offset": [4, 0, -3]},
 "parts": [
  {"id": "low_a", "shape": "box", "size": [0.8, 0.8, 0.8], "color": "#a0522d"},
  {"id": "low_b", "shape": "box", "size": [0.8, 0.8, 0.8], "color": "#8b4513", "attach": {"to": "low_a", "anchor": "right", "align": "bottom", "offset": [0.05, 0, 0]}},
  {"id": "top", "shape": "box", "size": [0.8, 0.8, 0.8], "color": "#cd853f", "attach": {"to": "low_a", "anchor": "top", "offset": [0.4, 0, 0]}}],
 "physics": {"body": "dynamic", "material": "wood"}}
```

## Code mode

You write a short Python script, run it in your sandbox, and the script writes
`/reports/world/gen/<name>.spec.json`. worldsmith reads that file by name.

1. Study + brief first, as always.
2. Write the script to `/reports/world/gen/<name>.py` with your file tool.
   Import the toolkit (`/opt/data/skills/homelab/world-builder/scripts/worldgen/`;
   each module's docstring lists its functions — read them when unsure):

   ```python
   import sys; sys.path.insert(0, "/opt/data/skills/homelab/world-builder/scripts")
   from worldgen import spec as S, geometry as G, blob as B   # + lsystem noise grid color
   ```
3. Run it **as a file**: `python3 /reports/world/gen/<name>.py` (never
   `python3 -c` or a heredoc: the approval guard blocks those).
   `spec.write()` checks the budgets and prints either `wrote ... N parts,
   N triangles` + the next step, or `SPEC PROBLEMS` — fix the script and run
   it again.
4. `mcp_worldsmith_preview_from_file(name="<name>", intent=..., brief=...)` —
   contact sheet + score, exactly like `render_preview`; show the `MEDIA:` line.
5. **Iterate by editing the script**, not JSON: map each critique fix to
   the code (a proportion constant, a piece's position, a colour, the
   resolution), rerun, preview again. Same rule: below 7, at most 2 fix rounds.
   Keep proportions as named constants at the top of the script so fixes
   are one-line edits.
6. `mcp_worldsmith_place_from_file(name="<name>")` places it (it previews
   first if you haven't previewed this exact version). Name taken and it's
   yours: `mcp_worldsmith_update_from_file(name=...)`. `validate_file(name)`
   checks without rendering. Errors come back saying what to change in the
   script.

### The toolkit (tools, no objects)

All lengths in metres, front = +Z, things stand on y = 0.

- `spec`: parts (`box sphere cylinder cone mesh extrude_grid extrude_polygon
  lathe tube instances item`, `on(to, anchor)` for attach), `asset(name,
  parts, near=, offset=, rotate_y=, role=, material=)`, `write(spec)`;
  `align_y(direction)` / `segment(a, b)` to stand a cylinder along a
  segment, `frame(y_dir, z_dir)` to orient a flat piece; `split_mesh`.
- `geometry`: `parametric_surface(f(u, v), u_range, v_range, res, wrap_u,
  wrap_v, color)` -> (V, F, C) for YOUR formula; `heightfield(h(x, z))`;
  `sample_curve(f(t), t_range, n)`, `resample`, `fit(points, size, lift)`;
  parts: `mesh_from_arrays(pid, V, F, colors|face_colors)` (splits over the
  per-part cap), `tube_from_points(pid, pts, radius)`, `lathe(pid,
  profile)`, `extrude_polygon(pid, polygon, height)`; transforms
  `translate scale rotate rotate_axis mirror transform matmul merge bounds
  ground centre normalise`; positions `ring grid_points scatter`.
- `blob`: SDF modelling. `Blob(smooth)`; `add(prim, color, k=, collider=)`
  (smooth union), `cut(prim)` (subtract), `keep(prim)` (intersect);
  primitives `sphere ellipsoid capsule(a, b, r, r2) box(round=) cylinder
  cone(r_bottom, r_top) torus custom(fn, lo, hi)` with `rot=`; `parts(pid,
  budget=3000)` -> one low-poly mesh (marching cubes, decimated to the
  budget) with per-piece colours + invisible colliders from the pieces.
  Ops apply in order: a `cut` carves everything added *before* it, so add
  pieces that must stay whole (a support running into a hollowed piece)
  *after* the cut.
- `lsystem`: `expand(axiom, rules, iterations, seed)`, `turtle(s, angle,
  step, decay, tip=, jitter=)` -> segments + tips (plain data),
  `to_parts(segs, tips, height, seg_color, tip_colors)`.
- `noise`: `Noise(seed)` with `value2/3 perlin2/3 simplex2 fbm2/3 ridged2`
  (array-safe except simplex2), `rng(seed)`.
- `grid`: `Grid(w, h)` with `get set rect line disc neighbours flood
  regions count find to_ascii`, `.extrude(pid, cell, height, colors,
  heights)`, `.positions(value)`.
- `color`: `hsv gradient shade lerp analogous triad tetrad split complement
  monochrome ramp jitter`.

### Worked examples (techniques, not designs to reuse)

Each shows a *technique* on a deliberately abstract subject. For a real
request, do the study first and design your own pieces and numbers.

**SDF modelling** — a leaning stack of pebbles: pieces positioned from
a few ratios, a small blend so they touch, one hollow cut, a colour per piece.

```python
import sys; sys.path.insert(0, "/opt/data/skills/homelab/world-builder/scripts")
from worldgen import spec as S, blob as B, color as C
H = 2.4                                   # reference size; every number below is a ratio of it
b = B.Blob(smooth=0.015 * H)              # a small k: pebbles touch, they don't melt together
y, lean = 0.0, 0.0
for i, (w, h) in enumerate([(0.45, 0.16), (0.36, 0.14), (0.30, 0.13), (0.22, 0.11), (0.15, 0.09)]):
    y += h * H / 2                        # centre = top of the last pebble + half this one
    b.add(B.ellipsoid([lean, y, 0], [w * H / 2, h * H / 2, w * H / 2.4], rot=[0, 25 * i, 5 * i]),
          C.ramp(["#5b6770", "#c9c5ba"], 5)[i])          # one colour per pebble, lighter upward
    y += h * H / 2 * 0.85                 # a little overlap so they touch
    lean += 0.02 * H
b.cut(B.sphere([0.05 * H, 0.32 * H, 0.2 * H], 0.07 * H))     # one worn hollow
S.write(S.asset("pebble_stack", b.parts("stack", budget=2500), near="pond", offset=[-7, 0, 3], role="sculpture"))
```

**Your own formula as a surface** — a ribbon whose centreline sways and
whose width breathes (the formula is invented for this example; write your
own for your subject):

```python
import sys, math; sys.path.insert(0, "/opt/data/skills/homelab/world-builder/scripts")
from worldgen import spec as S, geometry as G, color as C
def f(t, s):                              # t: 0..1 along the ribbon, s: -1..1 across it
    cx, cz = 0.8 * math.sin(3 * math.pi * t), 0.5 * math.sin(2 * math.pi * t)
    w = 0.35 + 0.2 * math.sin(5 * math.pi * t)          # width breathes
    a = 1.4 * math.pi * t                                # gentle twist
    return (cx + s * w * math.cos(a), 0.3 + 4.0 * t, cz + s * w * math.sin(a))
V, F, Cs = G.parametric_surface(f, (0, 1), (-1, 1), res=(120, 4), color=lambda t, s: C.gradient(["#264653", "#e9c46a", "#e76f51"], t))
parts = [S.cylinder("base", 0.9, 0.3, "#37474f")] + G.mesh_from_arrays("ribbon", V, F, colors=Cs, at=[0, 0, 0])
S.write(S.asset("sway_ribbon", parts, near="plaza", offset=[-6, 0, 4], material="metal"))
```

**An L-system with your own rules** — a geometric rod lattice: every
segment sprouts four shorter ones at right angles (rules made up here;
invent yours from how your subject grows or repeats):

```python
import sys; sys.path.insert(0, "/opt/data/skills/homelab/world-builder/scripts")
from worldgen import spec as S, lsystem as L
s = L.expand("A", {"A": "F[+A][-A][&A][^A]"}, 4)
segs, tips = L.turtle(s, angle=90, decay=0.5, tip="A")
parts = [S.box("plinth", [1.2, 0.3, 1.2], "#2b2d42")] + [dict(p, at=[0, 0.3, 0]) for p in
         L.to_parts(segs, tips, height=3.0, width=0.03, taper=0.8, seg_color="#8d99ae",
                    tip_colors=["#f4a261"], tip_shape={"shape": "box", "size": [0.6, 0.6, 0.6]})]
S.write(S.asset("rod_lattice", parts, near="plaza", offset=[7, 0, -3], material="metal"))
```

**Noise for natural roughness** — a boulder: a custom distance field (a
squashed sphere plus fractal noise), coloured with speckle:

```python
import sys; sys.path.insert(0, "/opt/data/skills/homelab/world-builder/scripts")
from worldgen import spec as S, blob as B, noise as N, color as C
n = N.Noise(seed=11)
R = 0.9
def rock(x, y, z):                        # < 0 inside; x, y, z may be arrays (numpy): keep to arithmetic + noise
    m = B.np_or_math(x)
    return m.sqrt((x / 1.3) ** 2 + ((y - R) / 0.8) ** 2 + z ** 2) - R + 0.25 * n.fbm3(x * 1.7, y * 1.7, z * 1.7, octaves=4)
b = B.Blob()
b.add(B.custom(rock, [-1.8, -0.2, -1.4], [1.8, 2.2, 1.4]), lambda x, y, z: C.shade("#7d7468", 0.85 + 0.3 * (n.value3(x * 6, y * 6, z * 6) + 1) / 2))
S.write(S.asset("noise_boulder", b.parts("rock", budget=1800), near="pond", offset=[6, 0, -4], material="stone"))
```

**Your own algorithm on a grid** — raised stepping-stones laid by a seeded
random walk (the algorithm is the point: you write it; the toolkit only
stores cells, checks connectivity and turns cells into geometry):

```python
import sys; sys.path.insert(0, "/opt/data/skills/homelab/world-builder/scripts")
from worldgen import spec as S, grid as GR, noise as N
g, r = GR.Grid(15, 15, fill="."), N.rng(5)
x, z = 7, 7
for _ in range(90):                       # the walk: step to a random neighbour, mark it
    g.set(x, z, "s")
    x, z = r.choice(g.neighbours(x, z))
assert len(g.regions("s")) == 1           # one connected path
n = N.Noise(3)
items = []
for p in g.positions("s", cell=1.1):
    h = 0.4 + 0.6 * (n.value2(p[0], p[2]) + 1) / 2   # height factor varies smoothly over the walk
    items.append(S.item([p[0], 0.15 * h, p[2]], scale=[1, h, 1]))  # box centre: half its height up
parts = [S.box("bed", [16.5, 0.1, 16.5], "#7a9e7e"),
         S.instances("stones", {"shape": "box", "size": [1.0, 0.3, 1.0]}, items, color="#b8b0a2", at=[0, 0.1, 0])]
S.write(S.asset("stepping_walk", parts, near="lookout", offset=[0, 0, 12], role="decoration"))
```

Then for each: `python3 /reports/world/gen/<name>.py` →
`preview_from_file(name=...)` → fix the script while the score is below 7 →
`place_from_file(name=...)`.

### Spec v2 part types (hand-written JSON too)

`mesh` (vertices + faces), `extrude` (a footprint polygon pulled up, or an
ASCII `grid` of walls), `lathe` (a profile revolved), `tube` (along a named
curve or points), `instances` (one shape, up to 5000 copies), and `repeat`
on any part (`linear`, `grid`, `radial`, `curve`). `spec_reference` has the
fields; budgets per asset: 256 parts, 50 000 triangles (20 000 per part),
5000 copies. A part with `"collider": false` only looks (sparkles, fine
detail); `"visible": false` only collides.

## Common mistakes (the validator or the critique will catch them — avoid them up front)

- **Skipping the study and brief.** Specs written straight from the request
  come out as 3 primitives that resemble nothing. Study, brief, then parts.
- **Copying.** Never copy another asset's spec, parts, vertices or stored
  geometry — worldsmith refuses it ("build it yourself"). Build from scratch.
- **Hand-typing what code should compute.** Long rows of features, a
  layout of walls, a spiral of copies: code mode. A generated spec goes by
  file (`*_from_file`), never pasted.
- **Absolute coordinates.** Don't give hand-written parts `at` positions or
  put world coordinates in `offset`. Attach to a part; place near a landmark.
- **Forward references.** `attach.to` must name a part listed EARLIER. Order
  parts from the ground up: base first, top last.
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
