---
name: world-builder
description: Build, add, place, change, move or remove things in the household's low-poly 3D world (the walkable game world at 192.168.0.13:8770) — "build a fountain by the pond", "make it taller", "remove the block stack" — with the worldsmith tools (mcp__worldsmith__*). You design every object yourself from scratch: write a short Python generator on the worldgen toolkit (geometry tools, no ready-made objects) and pass it to mcp__worldsmith__build_from_code, which runs, validates, renders and scores it in one call. Not for Home Assistant devices, real-world objects or the cameras.
version: 5.1.0
author: homelab
license: MIT
platforms: [linux]
metadata:
  hermes:
    tags: [world, 3d, build, asset, game, low-poly, model, place, worldsmith, design, homelab]
    category: homelab
---

# World builder (worldsmith)

The house has a low-poly 3D world people walk around in. Every object in it
is an **asset spec** (JSON parts). You generate specs with a short Python
script on the **worldgen toolkit** — tools, never finished shapes.
**Never copy another asset's spec or geometry; build from scratch.**
(worldsmith refuses copies.)

## Tool names

Exact names: `mcp__worldsmith__<tool>` (`describe_world`, `build_sdf`, `build_from_code`,
`place_from_file`, `get_asset`, `remove_asset`, `restore_asset`, ...). If
they are deferred, call them via `tool_call` with that exact name, e.g.
`tool_call(calls=[{"name": "mcp__worldsmith__build_from_code", "arguments": {...}}])`;
`tool_search("worldsmith build")` lists them if a name is rejected.

## The loop (follow it in order)

1. **Where.** `mcp__worldsmith__describe_world`: pick a landmark and an
   `offset` [x, 0, z] of a few metres clear of existing assets; pick a free
   snake_case name.
2. **Study + PLAN** (in your reply, 5–6 short lines, before any code):
   - *subject* — what it is, its silhouette from the front and the side;
   - *technique* — the method or **named algorithm** you'll implement and why;
   - *proportions* — one reference length + 3–5 ratios in numbers;
   - *features* — the 3–5 details that make it *this* thing, and how each is built;
   - *palette* — 3–4 hex colours + one accent; *scale* — metres, next to a 1.8 m person.
3. **Code.** One script: proportions as named constants at the top, then
   the geometry, ending with `S.write(S.asset("<name>", parts, near=..., offset=...))`.
4. **Build.** `mcp__worldsmith__build_from_code(name, code=<the whole
   script>, intent="<what it should look like>", brief="<your PLAN>")`. It
   runs the script (60 s, no network), validates, renders a front / 3/4 /
   top contact sheet and returns a vision-model critique: score 1–10,
   problems, fixes. Copy the `MEDIA:` line onto its own line in your reply.
5. **Fix.** `FAILED` = a traceback or errors: fix those lines, call again
   with the whole script. Score below 7: map each fix to the code (a
   constant, a position, a colour), call again. **At most 2 fix rounds.**
6. **Place.** Call `build_from_code` with `place=true` (it places from
   score 5 up; `force=true` only if the user wants it anyway), or
   `mcp__worldsmith__place_from_file(name)` to place the last build as is.
   If the user said "just build it" (or nobody can be asked), place without
   asking; otherwise show the picture and ask first.

## SDF mode: one object, one formula

For ONE sculptural, organic or mathematical object (blends, twists,
repetition, noise) skip the script: write one signed-distance function and
call `mcp__worldsmith__build_sdf(name, formula, bounds, intent, brief, near=, offset=)`.
`formula` = `def sdf(p): ... return <distance>` (< 0 inside, metres,
y = 0 ground) + optional `def color(p): ... return vec3(r, g, b)`; `bounds` =
`[[x0, y0, z0], [x1, y1, z1]]`, just over the shape. Then as
`build_from_code`.

Language: Python syntax, Shadertoy names (in the tool description). Floats `1.0`,
vectors `vec3(...)`, no if-blocks (`a if c else b`), loops `for i in
range(N)` (N <= 16). Card: `skill_view("world-builder", file_path="references/SDF.md")`.

**Quality rule:** for structures, implement a real named algorithm
appropriate to the subject, not a decorative pattern; state which one in
the PLAN. Curves and surfaces come from a formula you write; organic forms
from SDF pieces sized by your proportions; repetition from loops.

## Toolkit (`from worldgen import spec as S, geometry as G, blob as B, ...`)

In `build_from_code` these names are **already defined, no imports needed**: `S` spec, `G` geometry, `B` blob, `L` lsystem, `N` noise, `GR` grid, `C` color, plus `asset()` and `write()` (= `S.asset`, `S.write`). Always end with `S.write(S.asset("<name>", parts, near=...))`.

Metres, front = +Z, things stand on y = 0. Importable directly in
`build_from_code`. Module docstrings have details.

- `spec`: `box(pid, size, color)`, `sphere(pid, r, color)`, `cylinder/cone(pid, r, h, color)`,
  `mesh(pid, V, F, colors=)`, `extrude_polygon(pid, poly, h)`, `lathe(pid, profile)`,
  `tube(pid, pts, r)`, `instances(pid, of, items, color=)`, `item(at, rotation=, scale=)`,
  `on(to, anchor)` (attach), `asset(name, parts, near=, offset=, rotate_y=, role=, body=, material=)`,
  `write(spec)`; `align_y(d)`, `segment(a, b)`, `frame(y_dir, z_dir)`.
- `geometry`: `parametric_surface(f(u, v), u_range, v_range, res, wrap_u, wrap_v, color)` -> (V, F, C);
  `heightfield(h(x, z))`; `sample_curve(f(t), t_range, n)`, `resample`, `fit`;
  `mesh_from_arrays(pid, V, F, colors=)`, `tube_from_points(pid, pts, r)`, `lathe`, `extrude_polygon`;
  `translate scale rotate rotate_axis mirror merge bounds ground centre normalise`;
  `ring(n, radius)`, `grid_points(nx, nz, step)`, `scatter(n, radius, seed)` -> item dicts.
- `blob`: `Blob(smooth)`; `.add(prim, color, k=)`, `.cut(prim)`, `.keep(prim)`, `.parts(pid, budget=3000)`;
  prims `sphere(c, r)`, `ellipsoid(c, radii, rot=)`, `capsule(a, b, r, r2)`, `box(c, half, round=)`,
  `cylinder(c, r, h)`, `cone(c, r_bottom, r_top, h)`, `torus(c, R, r)`, `custom(fn, lo, hi)`.
- `lsystem`: `expand(axiom, rules, n)`, `turtle(s, angle, step, decay)`, `to_parts(segs, tips, height)`.
- `noise`: `Noise(seed)` `.value2/3 perlin2/3 simplex2 fbm2/3 ridged2`; `rng(seed)`.
- `grid`: `Grid(w, h)` `.get set rect line disc neighbours flood regions count find`,
  `.extrude(pid, cell, height)`, `.positions(value, cell)`.
- `color`: `ramp(stops, n)`, `analogous triad tetrad split complement monochrome`, `jitter`, `mix`.

## Worked example (a technique, not a design to reuse)

PLAN: *subject* a ring of standing stones round a grassy mound · *technique*
SDF mound (blob) + stones on a circle (`G.ring`), heights varied by smooth
noise · *proportions* ring radius R = 3 m, stones 0.5×R tall, mound 0.8×R
wide and 1/6 as tall · *palette* `#6f8f4e` grass, `#9a958c` stone.

```python
from worldgen import spec as S, geometry as G, blob as B, noise as N
R, COUNT, H = 3.0, 9, 1.5                 # ring radius, stones, typical stone height (m)
n = N.Noise(seed=4)
mound = B.Blob(smooth=0.3)
mound.add(B.ellipsoid([0, 0, 0], [0.8 * R, R / 6, 0.8 * R]), "#6f8f4e")
parts = mound.parts("mound", budget=1200)
items = []
for i, it in enumerate(G.ring(COUNT, R)):
    h = H * (0.7 + 0.3 * (n.value2(i * 1.7, 0.3) + 1))      # 0.7..1.3 x H
    items.append(S.item([it["at"][0], h / 2, it["at"][2]], rotation=it["rotation"], scale=[1, h, 1]))
parts.append(S.instances("stones", {"shape": "box", "size": [0.6, 1.0, 0.35]}, items, color="#9a958c"))
S.write(S.asset("stone_ring_demo", parts, near="plaza", offset=[8, 0, 0], role="decoration"))
```

Then: `mcp__worldsmith__build_from_code(name="stone_ring_demo", code=<that script>,
intent="a ring of standing stones round a grassy mound", brief=<the PLAN>)`.

## Hand-written JSON (only up to ~10 simple parts)

`mcp__worldsmith__validate_spec(spec)` -> `render_preview(spec, intent, brief)`
-> `place_asset(spec)`. The first part rests on the ground; every other part
`attach`es to an EARLIER part (`anchor` top|bottom|front|back|left|right|center,
`align: "bottom"` stands a side part on the same floor). No absolute coordinates.

```json
{"name": "attach_mini", "role": "decoration", "placement": {"near": "plaza", "offset": [-6, 0, 3]},
 "parts": [
  {"id": "plinth", "shape": "box", "size": [1.6, 0.3, 1.6], "color": "#6f6f6f"},
  {"id": "column", "shape": "cylinder", "radius": 0.35, "height": 2.0, "color": "#d8c9a3", "attach": {"to": "plinth", "anchor": "top"}},
  {"id": "cap", "shape": "box", "size": [1.0, 0.15, 1.0], "color": "#8d6e63", "attach": {"to": "column", "anchor": "top"}}],
 "physics": {"body": "static", "material": "stone"}}
```

## Changes

Something **you** built (`yours` in `describe_world`): `get_asset(name)`
returns its spec and saved brief; edit the script and `build_from_code` the
same name with `place=true` (replaces it). Someone else's asset: only if the
user names it, with `force=true`. "Remove it" = `remove_asset(name)`
(restorable: `restore_asset(name)`).

More (studying a subject, critique fields, style guide, more technique
examples, spec v2 part types, common mistakes):
`skill_view("world-builder", file_path="references/REFERENCE.md")`.
