# SDF card: one distance function is the whole shape

You describe the object as ONE function `sdf(p)` that returns the signed
distance from point `p` (a vec3, metres, +Y up, ground at y = 0) to the
surface: negative inside, positive outside. Nothing is placed part by part:
you build the shape by combining primitives with min / smin and by moving
`p` before measuring. Shadertoy / Inigo Quilez style, in Python syntax.

## Steps

1. PLAN in a comment, AT MOST 6 short lines (never repeat a line): overall size in metres; the pieces as primitives,
   each with its centre (x, y, z) and size; how they join (min = hard,
   smin = blended, max(a, -b) = carve b out of a); what repeats (repeat /
   loop / rotate), what twists or bends.
2. Write `def sdf(p):` (and optionally `def color(p):`) from the plan.
   Move a primitive by subtracting its centre: `sdSphere(p - vec3(0.0, 1.2, 0.0), 0.5)`.
3. Choose BOUNDS: a box `[[x0, y0, z0], [x1, y1, z1]]` a little larger
   than the shape on every side (y0 slightly below 0).
4. Read the check report; fix exactly what it says.

## Language

- `def name(args):` blocks only; helpers above the function that uses them.
- Statements: `x = expr`, `x += expr` (`-= *= /=`), `q.xz = expr`,
  `for i in range(N):` (N a literal 1..16; i is a float),
  `return expr` as the last line. Choose with `a if cond else b`
  (cond: `< <= > >= == !=`, `and`, `or`, `not`).
- NOT allowed: `if` blocks, `while`, imports, lists `[ ]`, strings,
  recursion, top-level variables, `**` (use `pow`).
- Types: float, vec2, vec3. Write `1.0` not `1`. Vectors: `vec3(x, y, z)`,
  `vec3(0.5)` (all three), `vec3(q.xy, 1.0)`. Swizzles `.x .y .z .xz .zy`.
  `+ - * / %` work component-wise; floats mix with vectors.
- `t` = time in seconds (animate with `sin(t)`), `pi`.
- GLSL maths: abs sign floor ceil fract sqrt sin cos tan asin acos atan
  (`atan(y, x)` too) exp log pow min max clamp mix step smoothstep mod
  length distance dot cross normalize radians.

## Primitives (centred on the origin)

| call | shape |
|---|---|
| `sdSphere(p, r)` | ball |
| `sdBox(p, half)` / `sdRoundBox(p, half, r)` | box, half sizes vec3 (rounded edges r) |
| `sdEllipsoid(p, radii)` | stretched ball, radii vec3 |
| `sdCylinder(p, h, r)` | vertical, half-height h |
| `sdCone(p, h, r1, r2)` | vertical frustum, half-height h, bottom r1, top r2 |
| `sdCapsule(p, a, b, r)` | rod between points a and b |
| `sdTorus(p, R, r)` | ring lying flat (XZ plane), radius R, thickness r |
| `sdOctahedron(p, s)` | diamond |
| `sdPlane(p)` | ground y = 0 |

## Combining and moving space

| call | effect |
|---|---|
| `min(a, b)` / `smin(a, b, k)` | union / blended union (k = blend width, m) |
| `max(a, b)` / `smax(a, b, k)` | intersection |
| `max(a, -b)` / `smoothSubtract(a, b, k)` | a with b carved out |
| `onion(d, th)` | hollow shell of thickness th |
| `rotateX(p, ang)` `rotateY` `rotateZ` | turn space (radians) before measuring |
| `twist(p, k)` | twist around Y, k radians per metre |
| `bend(p, k)` | bend in the XY plane |
| `repeat(p, cell)` | infinite copies every `cell` (vec3 or float) |
| `repeatLimited(p, cell, n)` | copies -n..n per axis |
| `noise(p)` / `fbm(p)` | smooth noise -1..1: add `0.1 * fbm(p * 2.0)` for rough surfaces |
| `hash3(p)` | random 0..1 per point (use on `floor(p)` for per-cell variety) |

Rules of thumb: scale a primitive by measuring at `p / s` and multiplying
the result by `s`. Rotate or twist `p`, never the result.

## Colour

`def color(p):` returns `vec3(r, g, b)` in 0..1, e.g.
`mix(vec3(0.2, 0.3, 0.8), vec3(0.9, 0.8, 0.3), clamp(p.y / 3.0, 0.0, 1.0))`.
Colour by height, by `noise(p)`, or by which piece is nearest (compare the
pieces' distances with `a if d1 < d2 else b`).
