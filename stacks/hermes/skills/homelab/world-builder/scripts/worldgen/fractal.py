"""Fractal mode: self-similar geometry from the model's own generative rule.

The model writes, in the worldgen.sdf formula language:

    def motif(s):           # required -> vec3: the piece every copy is made of (s = 0..1)
    def child(k, p):        # required -> vec3: where copy k (0..copies-1) puts point p of its parent
    def thickness(level, s):  # required -> float: tube radius in motif units (level 0 = the first piece)
    def tint(level, s):     # optional -> vec3 rgb 0..1

and picks `copies` (children per piece) and `depth` (levels). Every path of
choices k1 .. kL (L <= depth) gives one copy of the motif,
child(k1, child(k2, ... child(kL, motif(s)))), drawn as a tube whose
radius shrinks with the copy's own scale. levels="all" draws every level
(branching forms), "leaves" only the deepest (curves like Koch's).
`t` works everywhere, so a child that turns or breathes with time animates
the whole pattern.

Nothing new is drawn by hand here: this module writes the model's rule
into curve(i, s) / radius(i, s) / color(i, s) (strand i = one copy) and
reuses worldgen.vibe for compiling, fitting, the stand-ins and the
animated `flow` part, so numpy and the client shader agree.
"""

import ast
import math

from . import sdf as F
from . import vibe as V

MAX_COPIES, MAX_DEPTH, MAX_STRANDS = 8, 6, 256
LEVELS = ("all", "leaves")
EPS = 0.01                   # finite-difference step for each copy's scale (motif units)
CHECK_SAMPLES = 32
FLOW_TRIS = 6000             # all copies together (was 12 k, before that 30 k; see vibe.FLOW_TRIS)
SIDES = 4                    # low poly: square sticks (was 6)
MIN_SAMPLES = 6
RESERVED_NAMES = ("curve", "radius", "color")


class FractalError(F.SdfError):
    pass


def strand_count(copies, depth, levels="all"):
    if levels == "leaves":
        return copies ** depth
    return sum(copies ** lev for lev in range(depth + 1))


def _chain(values, var="i"):
    """`a if i < b0 else (c if i < b1 else ...)` over (bound, value) pairs; last value has no bound."""
    *pairs, last = values
    expr = repr(float(last))
    for bound, val in reversed(pairs):
        expr = f"({float(val)!r} if {var} < {float(bound)!r} else {expr})"
    return expr


def _check_args(copies, depth, levels):
    if isinstance(copies, bool) or not isinstance(copies, int) or not 1 <= copies <= MAX_COPIES:
        raise FractalError(f"copies must be a whole number 1..{MAX_COPIES} (children per piece)")
    if isinstance(depth, bool) or not isinstance(depth, int) or not 1 <= depth <= MAX_DEPTH:
        raise FractalError(f"depth must be a whole number 1..{MAX_DEPTH} (levels of copies)")
    if levels not in LEVELS:
        raise FractalError('levels must be "all" (every level drawn: branching) or "leaves" (only the deepest)')
    n = strand_count(copies, depth, levels)
    if n > MAX_STRANDS:
        raise FractalError(f"{copies} copies x {depth} levels = {n} pieces; keep it at most {MAX_STRANDS} "
                           "(fewer copies or one level less)")
    return n


def _user_functions(code):
    try:
        mod = ast.parse(F._dedent(code))
    except SyntaxError as e:
        raise FractalError(f"line {e.lineno}: syntax error: {e.msg}") from None
    return {n.name: n for n in mod.body if isinstance(n, ast.FunctionDef)}


def composite(code, copies, depth, levels="all"):
    """The model's rule written as vibe code: (source, strands). The model's
    code comes first, so compiler line numbers stay the model's own."""
    n = _check_args(copies, depth, levels)
    funcs = _user_functions(code)
    for name in RESERVED_NAMES:
        if name in funcs:
            raise FractalError(f"line {funcs[name].lineno}: in fractal mode the functions are motif(s), "
                               f"child(k, p), thickness(level, s) and tint(level, s); rename `{name}`")
    for name, args, what in (("motif", 1, "motif(s) -> vec3, the piece every copy is made of"),
                             ("child", 2, "child(k, p) -> vec3, where copy k puts point p of its parent"),
                             ("thickness", 2, "thickness(level, s) -> float, the tube radius in motif units")):
        if name not in funcs:
            raise FractalError(f"define `def {what}`")
        if len(funcs[name].args.args) != args:
            raise FractalError(f"line {funcs[name].lineno}: {name} takes {args} argument(s): {what}")
    if "tint" in funcs and len(funcs["tint"].args.args) != 2:
        raise FractalError(f"line {funcs['tint'].lineno}: tint takes 2 arguments: tint(level, s) -> vec3")
    if levels == "leaves":
        level_expr, start_expr = repr(float(depth)), "0.0"
    else:
        starts, acc = [], 0
        for lev in range(depth + 1):
            starts.append(acc)
            acc += copies ** lev
        level_expr = _chain([(starts[lev + 1], lev) for lev in range(depth)] + [depth])
        start_expr = _chain([(lev + 0.5, starts[lev]) for lev in range(depth)] + [starts[depth]], var="lev")
    K = float(copies)
    out = [F._dedent(code).rstrip(), "",
           "def fr_level(i):", f"    return {level_expr}",
           "def fr_start(lev):", f"    return {start_expr}",
           "def fr_place(i, q):",
           "    lev = fr_level(i)",
           "    j = i - fr_start(lev)",
           "    p = q",
           f"    for d in range({depth}):",
           f"        k = mod(j, {K!r})",
           f"        j = floor(j / {K!r})",
           "        p = child(k, p) if d < lev else p",
           "    return p",
           "def curve(i, s):",
           "    return fr_place(i, motif(s))",
           "def radius(i, s):",
           "    q = motif(s)",
           "    a = fr_place(i, q)",
           f"    b = fr_place(i, q + vec3({EPS!r}, 0.0, 0.0))",
           f"    return thickness(fr_level(i), s) * length(b - a) / {EPS!r}"]
    if "tint" in funcs:
        out += ["def color(i, s):", "    return tint(fr_level(i), s)"]
    return "\n".join(out) + "\n", n


def _levels_of(copies, depth, levels):
    if levels == "leaves":
        return [depth] * (copies ** depth)
    return [lev for lev in range(depth + 1) for _ in range(copies ** lev)]


def check(code, copies, depth, levels="all"):
    """{ok, problems, warnings, stats}, like vibe.check but for the rule."""
    np = V._np()
    try:
        src, n = composite(code, copies, depth, levels)
        prog = V.Program(src)
    except F.SdfError as e:
        return {"ok": False, "problems": [str(e)], "warnings": [], "stats": {}}
    problems, warnings = [], []
    P, R, _ = V.sample(prog, n, CHECK_SAMPLES)
    if not (np.isfinite(P).all() and np.isfinite(R).all()):
        return {"ok": False, "problems": ["motif, child or thickness gives a non-finite number (division by "
                                          "zero, log/sqrt of a negative, a huge exponent)"], "warnings": [],
                "stats": {}}
    if float(np.ptp(P[0], axis=0).max()) < 1e-6:
        return {"ok": False, "problems": ["motif(s) is a single point: it must move as s goes 0 -> 1"],
                "warnings": [], "stats": {}}
    if (R < -1e-6).any():
        problems.append("thickness(level, s) goes below 0: keep it positive (0 at a tip is fine)")
    levs = np.array(_levels_of(copies, depth, levels))
    ext = np.linalg.norm(np.diff(P, axis=1), axis=-1).sum(axis=1)   # each copy's length (turning keeps it)
    by_level = {int(lev): float(np.median(ext[levs == lev])) for lev in np.unique(levs)}
    deepest = max(by_level)
    stats = {"pieces": n, "levels": depth, "size_by_level": {k: round(v, 4) for k, v in by_level.items()}}
    span = float((P.reshape(-1, 3).max(0) - P.reshape(-1, 3).min(0)).max())
    if depth >= 2 and min(by_level) == 0 and by_level[deepest] > 0.9 * by_level[0] and n > copies:
        warnings.append("the copies don't get smaller with depth, so the levels pile up at one size: make child "
                        "shrink what it places (multiply p by a factor below 1, e.g. 0.3 to 0.6)")
    last = P[levs == deepest]
    if len(last) > 1 and float(np.abs(last - last[:1]).max()) < 1e-4 * max(span, 1e-9):
        # blocking since the 2026-12-02 eval: three rounds of this warning, then a pillar of 40 copies
        # stacked inside each other (a vertical motif turned around its own axis, never moved)
        problems.append("every copy sits inside its parent, so all the copies are drawn in one place. In "
                        "child(k, p): move the copy to a point on its parent (add motif(1.0) for the parent's "
                        "tip, or motif(0.6) partway along) and tilt it out of line with rotateX or rotateZ by an "
                        "angle, turned differently for each k (e.g. rotateY by 2.0 * pi * k / copies). "
                        "Turning a copy around the motif's own direction changes nothing")
    P1, _, _ = V.sample(prog, n, CHECK_SAMPLES, t=1.0)
    if np.isfinite(P1).all():
        move = float(np.linalg.norm(P1 - P, axis=-1).max()) / max(span, 1e-9)
        stats["moves_per_s"] = round(move, 3)
        if move < V.MIN_MOTION:
            warnings.append("nothing moves: put t into child (a slow turn, a breathing scale, a sway that grows "
                            "with depth) so the whole pattern lives")
        elif move > V.MAX_MOTION:
            warnings.append(f"it moves {move:.0%} of its size per second: slow the t speeds to about 0.2 to 1")
    else:
        problems.append("motif or child stops being finite at t = 1 s")
    return {"ok": not problems, "problems": problems, "warnings": warnings, "stats": stats}


def meter(stats):
    if not stats.get("pieces"):
        return ""
    sizes = " / ".join(f"{v:.3g}" for _, v in sorted(stats["size_by_level"].items()))
    line = f"fractal meter: {stats['pieces']} pieces over {stats['levels']} levels; piece size by level {sizes}"
    if "moves_per_s" in stats:
        line += f"; sway {stats['moves_per_s']:.0%} of its size per s (want {V.MIN_MOTION:.0%}..{V.MAX_MOTION:.0%})"
    return line


def parts(code, copies, depth, levels="all", density=None, size=V.FIT, color=V.DEFAULT_COLOR, pid="fractal"):
    src, n = composite(code, copies, depth, levels)
    return V.parts(src, n, density=density, size=size, color=color, pid=pid,
                   flow_tris=FLOW_TRIS, min_samples=MIN_SAMPLES, sides=(SIDES, SIDES))
