---
name: world-builder
description: Build, add, place, change, move or remove things in the household's low-poly 3D world (the walkable game world at 192.168.0.13:8770) — "build a well by the pond", "add a red mailbox near the plaza", "make the tower taller", "remove the crate stack" — using the mcp_worldsmith_* tools (describe, validate, preview with picture + critique, place). Not for Home Assistant devices, not for real-world objects or the cameras.
version: 1.0.0
author: homelab
license: MIT
platforms: [linux]
metadata:
  hermes:
    tags: [world, 3d, build, asset, game, low-poly, model, place, worldsmith, homelab]
    category: homelab
---

# World builder (worldsmith)

The house has a small low-poly 3D world people walk around in from their
phones. Everything in it is an **asset spec**: a JSON list of primitive parts
(box, sphere, cylinder, cone) attached to each other, placed near a named
landmark. You build by writing specs and calling the `mcp_worldsmith_*`
tools. The world server checks every spec and explains mistakes; you never
write code or coordinates for the world itself.

Everything you place, change or remove is restorable, and you may only
change or remove what **you** built (`yours` in `describe_world`) unless the
user names that exact asset — then pass `force=true`.

## The flow (follow it in order)

1. **Role + placement.** Call `mcp_worldsmith_describe_world`. Pick a
   landmark (`plaza`, `pond`, ...) the user mentioned or that suits the object,
   and an `offset` [x, 0, z] of a few metres that doesn't overlap an existing
   asset (compare with their `at` and `size`). Pick a short snake_case name
   that isn't taken.
2. **Geometry.** Write `parts`: 3–15 primitives, low-poly, real-world sizes
   in metres. The first part rests on the ground; every other part uses
   `attach: {to: <an EARLIER part id>, anchor: top|bottom|front|back|left|right|center}`.
   Use `align: "bottom"` to stand a side part on the same floor (a door).
   Nudge with a small `attach.offset`, never with absolute positions.
3. **Physics.** `static` (default) for buildings, trees, furniture, anything
   that shouldn't move. `dynamic` only for loose props (a ball, a crate) —
   they fall and can be pushed. Pick a `material` (wood, stone, metal...).
4. **Validate.** `mcp_worldsmith_validate_spec(spec)`. If `ok` is false, fix
   EVERY listed error and validate again. Don't place an invalid spec.
5. **Preview.** `mcp_worldsmith_render_preview(spec=..., intent="a red
   mailbox on a post")`. Show the user the picture: copy the returned
   `image` value (it starts with `MEDIA:`) onto **its own line** in your reply,
   exactly as given. Relay the `critique` in one or two lines.
6. **Fix** real problems the critique names (floating or sunk parts, wrong
   proportions, a missing obvious part): change the spec, validate, preview
   again. At most 2 fix rounds, then show what you have.
7. **Confirm, then place.** Ask "Place it?" and call
   `mcp_worldsmith_place_asset(spec)` when the user agrees. Say where it is
   ("next to the plaza, east side").

If the user says "just build it" (or the request comes from a scheduled job
with nobody to ask): validate → place → `render_preview(name=..., critique=false)`
and show the picture. No confirmation step.

Changes: "make it taller / move it / recolour it" = `mcp_worldsmith_get_asset(name)`,
edit that spec, validate, then `mcp_worldsmith_update_asset(name, spec)` with
the WHOLE spec (not just the changed parts).
"Remove it" = `mcp_worldsmith_remove_asset(name)`; "bring it back" =
`mcp_worldsmith_restore_asset(name)`.

## Worked examples

A stone well (static, 5 parts; the roof sits on the posts: ring top 0.8 +
offset 1.1 = post top 1.9):

```json
{"name": "stone_well", "role": "structure", "placement": {"near": "pond", "offset": [-7, 0, 2]},
 "parts": [
  {"id": "ring", "shape": "cylinder", "radius": 0.9, "height": 0.8, "color": "#8d8d8d"},
  {"id": "water", "shape": "cylinder", "radius": 0.7, "height": 0.05, "color": "#2e86c1", "attach": {"to": "ring", "anchor": "top"}},
  {"id": "post_l", "shape": "box", "size": [0.12, 1.9, 0.12], "color": "#6d4c41", "attach": {"to": "ring", "anchor": "left", "align": "bottom"}},
  {"id": "post_r", "shape": "box", "size": [0.12, 1.9, 0.12], "color": "#6d4c41", "attach": {"to": "ring", "anchor": "right", "align": "bottom"}},
  {"id": "roof", "shape": "cone", "radius": 1.15, "height": 0.6, "color": "#a04000", "attach": {"to": "ring", "anchor": "top", "offset": [0, 1.1, 0]}}],
 "physics": {"body": "static", "material": "stone"}}
```

A street lamp (static, 4 parts, stacked with `top`):

```json
{"name": "street_lamp_2", "role": "decoration", "placement": {"near": "plaza", "offset": [-3, 0, 2]},
 "parts": [
  {"id": "base", "shape": "box", "size": [0.4, 0.3, 0.4], "color": "#37474f"},
  {"id": "pole", "shape": "cylinder", "radius": 0.07, "height": 3.0, "color": "#455a64", "attach": {"to": "base", "anchor": "top"}},
  {"id": "lamp", "shape": "sphere", "radius": 0.25, "color": "#ffe082", "attach": {"to": "pole", "anchor": "top"}},
  {"id": "hat", "shape": "cone", "radius": 0.3, "height": 0.2, "color": "#37474f", "attach": {"to": "lamp", "anchor": "top"}}],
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

## Common mistakes (the validator or the critique will catch them — avoid them up front)

- **Absolute coordinates.** Don't give parts `at` positions or put world
  coordinates in `offset`. Attach to a part; place near a landmark.
- **Forward references.** `attach.to` must name a part listed EARLIER. Order
  parts from the ground up: base first, roof last.
- **Giant or tiny sizes.** Metres, real scale: a person 1.8, a door 2 × 1, a
  chair seat 0.45 high, a house 4–8 wide. Every dimension 0.02–60.
- **Rotated parts attach as if unrotated.** A cylinder with `rotation [90,0,0]`
  still attaches by its upright height, so it floats or sinks. Prefer a box,
  or correct with `attach.offset`, and check the preview.
- **Everything dynamic.** A dynamic house collapses into a pile. Static unless
  it's a loose prop.
- **A placement that overlaps** an existing asset — check `at`/`size` in
  `describe_world` and move the offset a few metres.
- **Name taken** (place fails "already exists"): pick a new name, or
  `update_asset` if it's yours.
