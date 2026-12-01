---
name: world-builder
description: Make things in the household's low-poly 3D world (the walkable game world at 192.168.0.13:8770) — "make something calm by the pond", "add an energetic tangle", "remove that" — with the worldsmith tools (mcp__worldsmith__*). Everything you make there is a flowing, animated sculpture of tubes from your OWN parametric functions curve(i, s) and radius(i, s), drawn by mcp__worldsmith__draw_curves. Not for Home Assistant devices, real-world objects or the cameras.
version: 6.0.0
author: homelab
license: MIT
platforms: [linux]
metadata:
  hermes:
    tags: [world, 3d, build, vibe, curves, tubes, animation, place, worldsmith, homelab]
    category: homelab
---

# World builder: vibe curves

You do not build objects. You write two functions and the tool extrudes
smooth tubes: one says WHERE each tube goes in 3D, the other HOW THICK it
is at every point along its length. Several strands at once, from the same
functions, told apart by their index `i`. Think fluid, wavy, alive.

## The loop

1. If the user names a place, `mcp__worldsmith__describe_world` for its
   landmark name (else `near` = "plaza").
2. PLAN in a comment, AT MOST 6 short lines (never repeat a line): the mood,
   the waves on each axis, how strands differ (use `i`), the thickness
   profile, how it moves with `t`, colour.
3. Call `mcp__worldsmith__draw_curves(name, code, strands, intent)`;
   `code` = your PLAN comment + the functions; `strands` 1..16; `intent` =
   the vibe in words. Optional: `density` 0..1 (0 wire-thin, 1 packed;
   "sparse", "airy" ~0.2, "dense", "heavy" ~0.8; leave out to keep your own
   radius), `near`, `offset` [x, 0, z] m. The tools are deferred: call them
   through `tool_call` with the exact name (`tool_search` finds them).
4. It returns an image line (MEDIA:...): put it on its own line in your
   reply. An ERROR means nothing was built: fix exactly that. WARNINGS mean
   it built but can be better: fix exactly those, keep everything else, and
   call again with the WHOLE code and the same name (at most 3 rounds).
5. Place it with the same call plus `place=true` when the user wants it in
   the world (or said just make it). The same name again replaces your own
   earlier build; `remove_asset` / `restore_asset` undo.

## The functions

```
def curve(i, s):    # required -> vec3: the point the tube passes through (+Y up)
def radius(i, s):   # required -> float: the tube's radius at that point
def color(i, s):    # optional -> vec3 rgb 0..1
```

- `i` = which strand, 0.0 .. N-1 (a float). `s` = how far along it, 0.0 .. 1.0.
- `t` = time in seconds: the piece animates live.
- Size does not matter: the tool scales the piece to about 10 m. Only
  proportions count (how thick the tubes are next to the path).
- The path must be continuous in `s` (no sudden jumps).

## Shaping the path with waves

- Give EACH axis its own sum of 2 to 4 sines or cosines of `s`, with
  different frequencies and phases: x, y and z all wave. Avoid a path where
  one axis just grows (`y = s * h`) while the other two go round a circle:
  that is only a coil.
- Frequencies that do not divide evenly (2 and 3, 3 and 5, 4 and 7) make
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

- `def name(args):` blocks only; helpers above the function that uses them.
- Statements: `x = expr`, `x += expr` (`-= *= /=`), `q.xz = expr`,
  `for k in range(N):` (N a literal 1..16; k is a float), `return expr` as
  the last line. Choose with `a if cond else b` (`< <= > >= == !=`, `and`,
  `or`, `not`).
- NOT allowed: `if` blocks, `while`, imports, lists `[ ]`, strings,
  recursion, top-level variables, `**` (use `pow`). Never name a variable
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

Design every piece yourself; never copy another asset.
