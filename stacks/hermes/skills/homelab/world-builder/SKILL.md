---
name: world-builder
description: Make things in the household's low-poly 3D world (the walkable game world at 192.168.0.13:8770) — "put a little cottage by the pond", "make something calm", "add an energetic tangle", "remove that" — with the worldsmith tools (mcp__worldsmith__*). A named thing is drawn by YOU as flat side, front and top outlines that the tool carves into a low-poly object (mcp__worldsmith__draw_object); a feeling is YOUR OWN maths, a flowing sculpture of tubes from curve(i, s) and radius(i, s) (mcp__worldsmith__draw_curves) or one intricate solid from a distance field sdf(p) (mcp__worldsmith__build_sdf). Not for Home Assistant devices or the cameras.
version: 8.2.0
author: homelab
license: MIT
platforms: [linux]
metadata:
  hermes:
    tags: [world, 3d, build, vibe, curves, tubes, animation, place, worldsmith, homelab]
    category: homelab
---

# World builder

Two kinds of request:
- A THING with a name (a cottage, a lamp, a pet, a vehicle, people,
  a plant, furniture): draw it as an object, see "Object mode" right below.
- A FEELING or an abstract piece ("something calm", "an energetic
  tangle"): vibe curves (the loop after Object mode), a fractal or an SDF.

## Which world

There are several worlds; every tool takes `world="<name>"`.
- The user named one, or one was picked earlier in this chat: use it.
- Otherwise, before you add, change, move or remove anything:
  `mcp__worldsmith__list_worlds()`, show the names, ask which one. Told
  not to ask, or just "the 3D world": leave `world` out (the main one).
- Say in your answer which world you changed.

## Object mode: things with a name

`mcp__worldsmith__draw_object(name, parts, palette, intent, plan, subject)` builds
a faceted low-poly object from flat outlines YOU draw, the way a
draughtsman does: you never write 3D points. Each part is drawn from the
side, the front and/or the top; the tool pushes every outline straight
through space and keeps the solid all of them agree on. Two views (side +
front) are usually enough; add top when the footprint is not a rectangle.

Axes, metres, ground y = 0, the object FACES +x: x back (-) to front (+),
y up, z its right side (-) to its left side (+).
- `"side"`: [x, y] points around the outline seen from its left side
  (front on the right of your drawing); `"front"`: [z, y]; `"top"`: [x, z].
  3..64 points in order around the edge, no crossing.
- Instead of a view, a straight range: `"length": [x0, x1]`,
  `"height": [y0, y1]`, `"width": [z0, z1]`; all three = a plain block.
- Views of one part must cover the same span on the axis they share.
- `"lathe": [[radius, y], ...]` bottom to top + `"at": [x, z]` +
  `"sides"` 5..8: round parts.
- `"mirror": true` adds a copy flipped across z = 0: draw ONE of a pair
  (legs, ears, eyes, wheels, arms) off-centre, z > 0.
- `"repeat": {"count": n, "step": [dx, dy, dz]}`: rows of alike parts.
- `"color"`: a palette name; palette = 3 to 6 flat `"#rrggbb"` colours.

Real size in metres (`scale` enlarges the whole thing: "giant" 5..10).
Big masses and proportions first, then 2 to 4 telling details. Parts must
touch or overlap what they belong to: nothing floats. `plan` = one line of
the parts. Example (draw your own, never this one):

```
plan: seat, slanted back, two leg frames
palette: {"wood": "#9a6b3f", "iron": "#3b3f45"}
parts: [
 {"name": "seat", "color": "wood", "length": [-0.22, 0.22], "height": [0.42, 0.47], "width": [-0.9, 0.9]},
 {"name": "back", "color": "wood", "side": [[-0.24, 0.45], [-0.18, 0.45], [-0.27, 0.9], [-0.33, 0.9]], "width": [-0.9, 0.9]},
 {"name": "leg", "color": "iron", "side": [[-0.24, 0], [0.22, 0], [0.18, 0.42], [-0.2, 0.42]],
  "front": [[0.72, 0], [0.8, 0], [0.8, 0.42], [0.72, 0.42]], "mirror": true}]
```

`subject` = what it is in 1-3 words ("tractor"): the result says what the
preview READS AS (`reads as: tractor 0.71, truck 0.12`). ERRORS name the
part and what to fix; WARNINGS (a floating part, or it reads as something
else) hold placing: fix all at once, call again with the WHOLE parts list
and the same name. When it reads as something else, enlarge and sharpen
what sets yours apart (its telling parts, their size and place).
`near`, `offset`, `place`, moving: as in the loop below.

### The town (Beagleton)

A small town in its own world that YOU grow. Nobody lists what to build.
1. `mcp__worldsmith__town_plan()`: the spirit of the place, its story so
   far, colours, what stands there, free plots. Then decide what happens
   next in the town, and what that adds. Pick up an open thread or start one.
2. Something for a plot: `draw_object(name, parts, intent, subject,
   lot="<plot>", place=true)`; it is placed and turned for you. Anything
   else: `world="Beagleton"`, anywhere on the valley floor.
3. Colours by their names from the plan. When it says too big, send the
   same parts with the `scale` it gives.
4. Once it is PLACED: `mcp__worldsmith__town_journal(asset, title, story,
   summary, people, threads)`. That is the town's memory: keep names and
   facts consistent with it, and write like a storyteller (people, weather,
   reasons), never coordinates, plot names or part lists. Never use your own memory for the town.

## Vibe curves

You write two functions and the tool extrudes low-poly (faceted) tubes:
one says WHERE each tube goes in 3D, the other HOW THICK it is at every
point along its length. Several strands at once, from the same functions,
told apart by their index `i`. Think fluid, wavy, alive.

## The loop

1. If the user names a place, `mcp__worldsmith__describe_world` for its
   landmark name (else leave `near` out).
2. `mcp__worldsmith__inspire(tool)` gives a random handful of well-known
   geometric ideas (curves, spirals, surfaces, folds ...): pick 1 or 2,
   recall how they are built, and combine them with the meaning.
3. Comments first: one `# MEANING:` line (see "Meaning first"), one
   `# IDEAS:` line naming the 1 or 2 concepts you build in (if it is
   missing the tool assigns two), then AT MOST 6 short PLAN lines: how
   the ideas become the path, the waves on each axis, how strands differ
   (use `i`), the thickness, how it moves with `t`, colour.
4. Call `mcp__worldsmith__draw_curves(name, code, strands, intent)`;
   `code` = your comments + the functions; `strands` 1..16; `intent` =
   the user's words. Optional: `density` 0..1 (0 wire-thin, 1 packed;
   "sparse", "airy" ~0.2, "dense", "heavy" ~0.8; leave out to keep your own
   radius), `near` (a free spot there is picked). The tools are deferred:
   call them through `tool_call` with the exact name (`tool_search`).
5. It returns an image line (MEDIA:...): put it on its own line in your
   reply, and a `shape meter` line of numbers (waves per axis, bending
   variety, bulges, sway) to steer by. An ERROR means nothing was built:
   fix exactly that. WARNINGS mean it built but can be better: fix ALL
   of them in the next call, keep everything else, and call again with
   the WHOLE code and the same name (at most 4 rounds).
6. Add `place=true` when the user wants it in the world (or said just make
   it). It is placed once no warnings are left; round 4 places it as it
   is. Never say it is placed or moving unless the result says PLACED. The
   same name again replaces your own earlier build; `remove_asset` /
   `restore_asset` undo.
7. To move, raise, turn or spread out pieces: `move_asset` /
   `spread_assets`. Never remove and rebuild a piece to move it.

## Meaning first

In vibe, fractal and SDF mode the request is a feeling: never draw the
thing the words name with tubes (a named thing goes to Object mode). Pick
4 to 6 qualities of the words and let each one set a number:
`# MEANING: homesick, restless -> two groups of strands drifting apart
and back, slow uneven t, low frequencies swelling at the ends, faded
colour; quiet -> density 0.3`. Write your own, never this one.
Calm, violent, tangled, rising, cold, joyful ... each changes how many
strands, how fast and uneven the waves are, how they grow or close along
`s`, how thickness pulses and how the piece moves.

Put the user's own words in `intent`: the tool reads their meaning into
numbers your code may use, all -1..1: `mood_energy` (calm .. violent),
`mood_weight` (light .. heavy), `mood_rise` (sinking .. rising),
`mood_tangle` (smooth .. tangled), `mood_warmth` (cold .. warm),
`mood_bright` (dark .. bright), and `meaning(k)` for k = 0..15 (how much the
words lean to water, fire, stone, air, growth, decay, order, chaos, motion,
stillness, love, fear, light, night, machine, life). The result lists the
values. Drive amplitudes, frequencies, speeds, strand counts or colour with
them, so the words themselves shape the piece.

## The functions

```
def curve(i, s):    # required -> vec3: the point the tube passes through (+Y up)
def radius(i, s):   # required -> float: the tube's radius at that point
def color(i, s):    # optional -> vec3 rgb 0..1
```

- `i` = which strand, 0.0 .. N-1 (a float). `s` = how far along it, 0.0 .. 1.0.
- `t` = time in seconds: the piece animates live.
- The tool scales the piece to 25 m (`size` 5..50: "huge" ~45). Only
  proportions count (how thick the tubes are next to the path).
- The path must be continuous in `s` (no sudden jumps).

## Shaping the path with waves

- `s` runs 0..1, so `sin(2.0 * pi * 3.0 * s)` is 3 full waves along a
  strand, while `sin(3.0 * s)` is less than half of one.
- Give EACH axis its own sum of 2 to 4 sines or cosines of `s`, with
  different frequencies and phases: x, y and z all wave. Avoid a path where
  one axis just grows (`y = s * h`) while the other two go round a circle:
  that is only a coil.
- Wave counts that do not divide evenly (2 and 3, 3 and 5, 4 and 7) make
  paths that sweep back and cross over themselves.
- Change the amplitude along `s` (multiply a wave by `sin(pi * s)`,
  `smoothstep`, `exp`) so the path opens, closes, grows or settles.
- Layer a small fast wave on top of a big slow one.
- Use `i` for more than a phase: change frequencies, amplitudes or tilt
  each strand's whole path with `rotateX/Y/Z(path, angle)`.
- `noise(vec3(s * k, i, t))` / `fbm(...)` adds organic drift.

## Shaping the thickness

The thickness profile is half the look: make it WOBBLE, irregular and
organic, never a steady tube and never an even, repeating bead.
- Build radius from a base, plus 2 or 3 sines of `s` with uneven
  frequencies (e.g. 17, 31, 47) and different phases, plus
  `noise(vec3(s * k, i, t))` or `fbm(...)`. Many bulges of different sizes
  along each strand; the fattest point at least twice the thinnest.
- Give every strand its own profile: put `i` into the phases and the noise,
  or scale by `hash3(vec3(i, 0.0, 0.0))`.
- `pow(sin(pi * s), k)` tapers both ends to a point; `smoothstep` swells.
- Never below 0 (0 at a tip is fine); at its fattest below about a tenth of
  the piece's size.

## Making it move

`t` MUST appear in both `curve` and `radius`, so the paths sway and the
bulges travel along the strands.
- Add `t` times a slow speed into the phases: `sin(7.0 * s + 0.8 * t + i)`.
  Speeds about 0.3 to 1.5 look fluid; give strands or waves different
  speeds so the motion never simply repeats.
- Inside noise: `noise(vec3(s * k, i, 0.3 * t))` drifts organically.
- In `radius`, `sin(13.0 * s - 1.2 * t)` sends bulges flowing along the tube.
- A gentle sway, not a jump: the shape stays itself at every moment.

## Language

- `def name(args):` blocks; helpers above the function that uses them.
  Top-level `NAME = value` constants are fine (copied into each function
  that reads them).
- Statements: `x = expr`, `x += expr` (`-= *= /=`), `q.xz = expr`,
  `for k in range(N):` (N a literal 1..16; k is a float), `return expr` as
  the last line. Choose with `a if cond else b` (`< <= > >= == !=`, `and`,
  `or`, `not`).
- NOT allowed: `if` blocks, `while`, imports, lists `[ ]`, strings,
  recursion, top-level loops, `**` (use `pow`). Never name a variable
  `t`, `curve`, `radius`, `color` or after a built-in below.
- Types: float, vec2, vec3. Write `1.0` not `1`. `vec3(x, y, z)`,
  `vec3(0.5)`, `vec3(q.xy, 1.0)`; swizzles `.x .y .z .xz .zy`. `+ - * / %`
  work component-wise; floats mix with vectors. `.x` only on a vector.
- `pi`, `t`.

| call | does |
|---|---|
| `sin cos tan asin acos atan` (`atan(y, x)`) | trigonometry, radians |
| `abs sign floor ceil fract mod` | shaping and wrapping |
| `sqrt exp log pow` | growth and decay |
| `min max clamp` | limits |
| `mix(a, b, f)` | blend a to b by f |
| `step(e, x)` / `smoothstep(e0, e1, x)` | hard / soft switch 0 to 1 |
| `length distance dot cross normalize` | vector maths |
| `rotateX(v, ang)` `rotateY` `rotateZ` | turn a vec3 (radians) |
| `noise(v)` / `fbm(v)` | smooth noise -1..1 of a vec3 (fbm = layered) |
| `hash3(v)` | random 0..1 per vec3 (`hash3(vec3(i, 0.0, 0.0))` per strand) |
| `radians(deg)` | degrees to radians |
| `meaning(k)` | the words' k-th meaning number, -1..1 (k = 0..15) |

## Fractal mode: self-similar rules

For frost, crystals, branching growth, detail that repeats inside itself:
`mcp__worldsmith__grow_fractal(name, code, copies, depth, intent, levels)`.
You write the rule; the tool repeats it level after level:

```
def motif(s):             # -> vec3: the piece every copy is made of (s 0..1, ~1 long)
def child(k, p):          # -> vec3: where copy k (0..copies-1) puts point p of its parent
def thickness(level, s):  # -> float: tube radius in motif units (shrinks with each copy)
def tint(level, s):       # optional -> vec3
```

- `child` usually shrinks (`0.3..0.7 * p`), tilts out of line
  (`rotateX/Z`), turns by an angle that depends on `k` (`rotateY`) and
  shifts the copy to a point on its parent (`+ motif(1.0)` = its tip,
  `motif(0.6)` partway): a copy that is never moved sits inside its parent.
- copies^depth pieces, at most 256. `levels="all"` draws every level
  (branching), `"leaves"` only the deepest (each piece replaced).
- `t` in `child` (a slow turn, a breathing scale) animates every level;
  let `mood_*` / `meaning(k)` set angles, scales or spacing.
- `inspire("grow_fractal")` draws known self-similar rules.

## SDF mode: one intricate solid

For a dense, porous, folded or lattice-like form (not a pile of spheres,
boxes or cylinders), `mcp__worldsmith__build_sdf(name, formula, bounds,
intent)`: `def sdf(p):` -> float (negative inside; `p` = vec3 in metres,
+Y up, ground y = 0), optional `def color(p):` -> vec3. Same language,
same MEANING line, same warnings and placing. Extra calls: `sdSphere sdBox
sdRoundBox sdEllipsoid sdCylinder sdCone sdCapsule sdTorus sdOctahedron`,
`smin smax smoothSubtract onion twist bend repeat repeatLimited`.
`bounds` = `[[x0, y0, z0], [x1, y1, z1]]`, a little larger than the form.

Design every piece yourself; never copy another asset.
