# World: SDF parts

One signed-distance formula as a whole shape, drawn live by the browser. In Hermes as `build_sdf`.

Part of [the world docs](../world.md).

## SDF parts

**Status:** in the Hermes skill since 2026-12 as `build_sdf` (below);
bake-off numbers pending.

Code mode measured badly with coder-30b: in 11 generator scripts it never
called the toolkit's curves, surfaces, blobs, L-systems or noise, and
hand-placed 10–20 boxes instead (handoff 2026-11-30). An SDF asset needs no
parts and no positions: **one signed-distance function is the whole
shape**. The vocabulary is small (about 15 primitives and operators, plus
GLSL maths) and all over the model's training data (Shadertoy).

`worldgen/sdf.py` (in the toolkit, so the runner has it) compiles a formula
written in a small language (Python syntax, GLSL/Shadertoy names; the
module docstring is the full reference) **twice from one source**:

- **numpy** → field sampled on a grid → marching cubes → clustered to a
  low-poly `mesh` part (~3–4 k triangles). This is the collider, the
  far-LOD, the debris and the `render="mesh"` look.
- **GLSL** → an `sdf` part the client raymarches live: a box drawn
  back-face-only, one ray per pixel, real depth (it intersects other
  objects correctly), lit like `MeshStandardMaterial` (hemisphere + sun,
  Lambert), scene fog, animated by `t` (seconds). Shadows come from the
  hidden stand-in mesh, drawn into the shadow map only.

The primitives library (`sdSphere`, `sdBox`, `smin`, `twist`, `repeat`,
`noise`, `fbm`…) is written **in the language itself**, so the numpy and
GLSL versions cannot drift. It holds generic maths only: no objects.

```python
from worldgen import sdf as F, spec as S
parts = F.parts(code, bounds=[[-1, 0, -1], [1, 5, 1]], render="shader")
S.write(S.asset("name", parts, near="plaza"))
```

`render`: `"mesh"` (one mesh part, its own collider), `"shader"` (the
`sdf` part + the mesh hidden as collider/shadow/LOD/debris, linked by the
sdf part's `mesh` field), `"both"` (both visible, for comparisons).
`F.check(code, bounds)` reports problems without building: NaN/infinite
values, an empty or full bounds box, the shape cut off by the bounds, and
"distance overestimates" (twist/bend/scaling), with the factor to multiply
by; the measured overestimate also sets the part's raymarch `step`.

**Safety.** The formula never runs as Python: the compiler walks the AST,
allows assignments, `for i in range(N)` (N ≤ 16, nested product ≤ 64), `a if c
else b`, calls to the library and user helpers defined above their use (no
recursion), and nothing else (no imports, attributes other than swizzles,
strings, lists, while, if-blocks). Errors name the line and the fix ("did
you mean sdBox?", "no if-blocks: use `a if cond else b`"). On the world
side, `spec.js` `sdfGlslErrors` accepts only what the compiler emits:
`v_`/`f_`-prefixed names, a fixed list of GLSL built-ins, bounded loops of
the exact emitted form, no preprocessor, uniforms, textures, `discard` or
`gl_` names. `glsl` is a bulk field (blob storage like `vertices`).

**Client cost.** Phones march 64 steps, desktops 128. Beyond 20 m (phones)
or 40 m (desktop) an sdf asset shows its stand-in mesh instead
(`SDF_LOD` in main.js). Not yet measured on a real phone.

**Measured (2026-11-30)**, four abstract fixtures in
`stacks/world/examples/gen/sdf_fixtures.py` (outside the agent's reach,
like `recipes/`): a twisted column, a noise-displaced rock, a 3-level
fractal lattice (a loop), an animated ring. Meshing in the real
`worldgen-runner` image (numpy + scikit-image): 0.15 s, 1.1 s, 4.4 s,
0.2 s; 3.0–4.0 k triangles. The raymarched versions keep detail the mesh
loses (the lattice's smallest holes). Preview sheets ~0.25 s each in
headless Edge; the ladybird preview container (SwiftShader, CPU) is not
measured yet.

### Hermes: build_sdf

> **Back in Hermes since 2026-12-02** next to `draw_curves` (the user's pick: the
> intricate SDF pieces were the ones they liked). It now works like vibe mode: no
> vision critique, mechanical warnings hold placement, the description leads with
> the language rules, a `# MEANING:` line is asked for (see
> [what the traces showed](curves.md#what-the-traces-showed-2026-12-02-and-the-fixes)). The paragraphs below describe the 2026-11 version; the card is a
> short "SDF mode" section in SKILL.md (references/SDF.md is gone).

`mcp__worldsmith__build_sdf(name, formula, bounds, intent, brief, near,
offset, render="shader", color, place, force)`: the model sends only the
formula text and a bounds box. worldsmith checks the plain arguments
(bounds and offset must be numbers, `near` a landmark-shaped name, `render`
one of three words) and wraps the formula, **as a string literal**, in a
fixed five-statement generator script that it runs through the same
`build_from_code` path: isolated runner, validation, contact sheet,
critique, score gate, gallery. A formula error comes back as the
compiler's one line ("line 3 (sdf): unknown function sdBoxx — did you mean
sdBox?"), not a traceback; `check()` warnings (clipping, overestimates)
come back as a `warnings` line.

The skill's SKILL.md has a short "SDF mode" section (when to use it, the
call, syntax rules); the full card is `references/SDF.md`: the steps
(PLAN in at most 6 lines, formula, bounds, read the check), the language,
and tables of primitives and operators. Vocabulary only: no example
objects, no technique recipes.

`stacks/hermes/scripts/sdf_probe.py` measures a model on the card
directly (no agent): card as system prompt, a subject, the formula
checked mechanically, errors fed back for up to 3 rounds. Stateless short
calls, so it isolates "can the model write SDFs" from Hermes's tool
routing. First run on coder-30b looped ("We'll use a simple pattern…"
until the token cap) on the grid-type subject; the probe now sends a
frequency penalty and reports truncation as such.

**coder-30b, 2026-11-30** (7 subjects; maze left to code mode;
`--rounds 4 --fix-warnings`, warnings from the check fed back):

| subject | valid | model time | warnings fed back | what it made |
|---|---|---|---|---|
| knot | yes | 78 s | 2 → 0 | tried a real (3,7) parametric formula, wrong for more than one winding: fragments over a slab; "fixed" by scaling until under the old speck cut (since removed) |
| klein | yes | 76 s | 1 → 0 | two tori side by side, 28 m wide instead of 9 m tall; normal-based rainbow |
| gyroid | yes | 43 s | 1 → 0 | **the real gyroid equation** carved from a box + noise: reads as a gyroid |
| staircase | yes | 132 s | 1 → 1 | 4 steps swallowed by a solid "handrail" cylinder: a column |
| minaret | yes | 140 s | – | 8 boxes + a sphere, correctly stacked, ~8 m not 15 |
| cat | yes | 155 s | 2 → 2 | positioned primitives, legs below the body; fix round broke it |
| horse | no | 134 s | – | `sdCapsule` called with 3 arguments, not fixed in 4 rounds |

Compared with tools-only code mode (no algorithm, unpositioned parts, ~10
min per build): faster, positions right, real maths in 2 of 7, and
concrete warnings fixed in 3 of 5. Still weak: overall size, parts
swallowed or detached, turning a curve into a distance.
