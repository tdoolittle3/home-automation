# World: vibe and fractal modes

How Hermes makes abstract, animated pieces from its own functions. How it works comes first; the rounds of fixes and probe results are kept with it.

Part of [the world docs](../world.md).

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
[docs/vision.md](../vision.md#agent-search-vision-mcp)) and
[`worldsmith/meaning.py`](../../stacks/world/worldsmith/meaning.py) turns the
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

[`worldsmith/inspiration.py`](../../stacks/world/worldsmith/inspiration.py)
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

[`worldgen/fractal.py`](../../stacks/hermes/skills/homelab/world-builder/scripts/worldgen/fractal.py)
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
