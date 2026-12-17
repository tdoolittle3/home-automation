"""Vibe geometry: flowing tubes from the model's own parametric functions.

The model writes, in the worldgen.sdf formula language (Python syntax, GLSL
names, whitelisted AST):

    def curve(i, s):    # required -> vec3: where strand i passes at s (0..1)
    def radius(i, s):   # required -> float: the tube's radius there
    def color(i, s):    # optional -> vec3 rgb 0..1

with `t` (seconds) available everywhere. This module checks the functions
mechanically (finite, continuous, not a plain climb, thickness that wobbles,
strands that differ, motion that sways), fits the piece to a fixed size over
its whole animation, and turns it into asset parts:

  - one hidden, coarse `mesh` stand-in per strand (collider, shadow, the far
    level of detail, debris when shot), swept at t = 0 with twist-free
    (parallel-transport) frames;
  - one `flow` part: the same functions compiled to GLSL that the world
    client runs in a vertex shader, moving a fine tube template every frame.
    The fit (scale, centring) and the density factor are baked into that GLSL
    as full-precision literals, so nothing depends on the spec's rounding.

    from worldgen import vibe as V, spec as S
    parts = V.parts(CODE, strands=8, density=0.4)
    S.write(S.asset("my_vibe", parts, near="plaza"))

numpy is required (the runner image and the Hermes sandbox have it).
"""

import math

from . import accel
from . import sdf as F

MAX_STRANDS = 16
FIT = 25.0                  # metres: the largest side over the whole animation (10 until 2026-12-16)
FIT_RANGE = (5.0, 50.0)     # what a caller may ask for
MIN_RADIUS = 0.015          # metres after fitting: thinner (even 0) is drawn this thin
DEFAULT_COLOR = "#c8d0e0"
# Low poly (docs/world.md "Low poly"): few flat sides and few rings, drawn
# flat-shaded (the flow part's `facet`), so a piece reads as facets, not as
# a smooth hose. Was 8 / 16 sides and 12 000 triangles.
SIDES, SIDES_THICK, THICK = 4, 5, 0.5      # flow tube sides: thin / thick (> THICK m) strands
MAX_SAMPLES = 96            # rings along a strand, at most
# ~15 k a piece (was ~48 k): the world's 400 k triangle cap held only ~8 vibe
# pieces, so evals and new builds were refused at placement (2026-12 A/B)
FLOW_TRIS = 4000            # the animated template
STAND_TRIS = 3000           # the hidden stand-ins (colliders, shadow, far LOD)
FILL_SPARSE, FILL_DENSE = 0.005, 0.30      # tube volume / box at density 0 and 1
MAX_RADIUS_FRAC = 0.15      # density never makes a tube fatter than this share of the piece
ENVELOPE_T = (0.0, 0.7, 1.9, 3.1, 4.6, 6.2, 8.3, 11.0)  # times the fit box covers
CHECK_SAMPLES = 400

# warning thresholds (all relative, so they hold at any size the model picks)
MIN_THICKNESS_RATIO = 2.0
MIN_WOBBLE_TURNS = 12       # thickness extrema per strand (median): ~6 bulges
MIN_IRREGULARITY = 0.12     # spread of bulge heights / mean bulge height
MIN_VARIETY = 0.1           # mean |profile difference| between strands / mean radius
MAX_RADIUS_SHARE = 0.2      # fattest radius / piece size
MIN_MOTION, MAX_MOTION = 0.02, 0.5   # path displacement over 1 s / piece size
MIN_PULSE = 0.05            # radius change over 1 s / fattest radius
# path waviness, calibrated on the 2026-12-01 probe rounds: the plain loops,
# coils and single-sine paths scored <= 7 reversals in total and a bending
# variety < 0.5; the fluid pieces 9+ and > 0.8 (docs/world.md "Shape meter")
MIN_REVERSALS = 9           # direction reversals summed over x, y, z (median strand)
MIN_BEND_VARIETY = 0.5      # spread of curvature along a strand / its mean
# a plain ring / coil (calibrated on the 2026-12-02 Hermes pieces: the ring,
# the wire loops and the flat ribbon loop scored steady 1.0, >= 1 turn,
# radius spread 0.15-0.18; no probe piece the user liked had steady > 0.9)
COIL_STEADY, COIL_TURNS, COIL_RADIUS_SPREAD = 0.9, 0.9, 0.3


class VibeError(F.SdfError):
    pass


def _np():
    np = accel.numpy()
    if np is None:
        raise VibeError("vibe needs numpy (missing in this environment)")
    return np


# ---------------------------------------------------------------- compiler

class Program(F.Program):
    """curve(i, s) -> vec3, radius(i, s) -> float, color(i, s) -> vec3."""

    def __init__(self, source):  # noqa: D107 - F.Program.__init__ with other entry points
        if not isinstance(source, str) or not source.strip():
            raise VibeError("code must be the text of `def curve(i, s):` and `def radius(i, s):`")
        if len(source) > F.MAX_SOURCE:
            raise VibeError(f"code is {len(source)} characters; keep it under {F.MAX_SOURCE}")
        self.M = F._M()
        self.funcs, self.origin, self.instances, self.order, self.compiling = {}, {}, {}, [], []
        self._load(F.PRELUDE, "prelude")
        self._load(F.meaning_source(), "prelude")
        self._load(source, "user")
        self.fns = {}
        for name, ret, need in (("curve", F.VEC3, True), ("radius", F.FLOAT, True), ("color", F.VEC3, False)):
            if name not in self.funcs or self.origin[name] != "user":
                if need:
                    what = "the point the tube passes through" if name == "curve" else "the tube's radius there"
                    raise VibeError(f"define `def {name}(i, s):` returning a {ret} ({what})")
                continue
            inst = self._instance(name, [F.FLOAT, F.FLOAT], None)
            if inst.ret != ret:
                raise VibeError(f"{name}(i, s) must return a {ret}, it returns a {inst.ret}")
            self.fns[name] = inst
        self.sdf_inst = self.color_inst = None

    @property
    def has_color(self):
        return "color" in self.fns

    def eval(self, name, I, Sv, t=0.0):
        """(…, 3) or (…, 1) array of the function on arrays I, Sv; None if undefined."""
        np = _np()
        inst = self.fns.get(name)
        if inst is None:
            return None
        with np.errstate(all="ignore"):
            v = inst.run([I, Sv], t)
        comps = v.c if isinstance(v, F.Vec) else [v]
        return np.stack([np.broadcast_to(np.asarray(c, dtype=float), I.shape) for c in comps], axis=-1)

    def glsl(self, scale, offset, rk, min_radius=MIN_RADIUS):
        """The functions as GLSL plus curveMain / radiusMain (/ colorMain) in the
        fitted asset space: (curve - offset) * scale, radius * rk * scale."""
        lit = F._fmt
        off = f"vec3({lit(offset[0])}, {lit(offset[1])}, {lit(offset[2])})"
        out = [i.glsl for i in self.order]
        out.append(f"vec3 curveMain(float v_i, float v_s) {{ return (f_curve(v_i, v_s) - {off}) * {lit(scale)}; }}\n")
        out.append(f"float radiusMain(float v_i, float v_s) {{ return max(f_radius(v_i, v_s) * {lit(rk * scale)}, "
                   f"{lit(min_radius)}); }}\n")
        if self.has_color:
            out.append("vec3 colorMain(float v_i, float v_s) { return clamp(f_color(v_i, v_s), 0.0, 1.0); }\n")
        return "".join(out)


def compile(code):  # noqa: A001 - the natural name, like sdf.compile
    return Program(code)


def sample(prog, n, m, t=0.0):
    """P (n, m, 3), R (n, m), C (n, m, 3) or None: strands n, samples m along s."""
    np = _np()
    I, Sv = np.meshgrid(np.arange(n, dtype=float), np.linspace(0.0, 1.0, m), indexing="ij")
    P = prog.eval("curve", I, Sv, t)
    R = prog.eval("radius", I, Sv, t)[..., 0]
    C = prog.eval("color", I, Sv, t)
    return P, R, C


# ---------------------------------------------------------------- checks

def _wobble(R):
    """How much and how irregularly the thickness wobbles, and how strands differ."""
    np = _np()
    turns, irr = [], []
    for r in R:
        d = np.diff(r)
        d = d[np.abs(d) > 1e-4 * max(float(np.ptp(r)), 1e-9) + 1e-12]
        turns.append(int((np.sign(d[1:]) != np.sign(d[:-1])).sum()) if len(d) > 1 else 0)
        pk = r[1:-1][(r[1:-1] > r[:-2]) & (r[1:-1] >= r[2:])]
        irr.append(float(pk.std() / max(pk.mean(), 1e-9)) if len(pk) > 1 else 0.0)
    var = float(np.abs(R - R[:1]).mean() / max(float(R.mean()), 1e-9)) if len(R) > 1 else 0.0
    return {"turns": float(np.median(turns)), "irregularity": round(float(np.median(irr)), 3), "variety": round(var, 3)}


def waviness(P):
    """How much the paths wave: direction reversals per axis and the variety
    of bending along each strand (median over strands)."""
    np = _np()
    rev = []
    for a in range(3):
        d = np.diff(P[..., a], axis=1)
        d = np.where(np.abs(d) < 1e-5 * (np.ptp(P[..., a], axis=1, keepdims=True) + 1e-12), 0.0, d)
        counts = []
        for row in np.sign(d):
            nz = row[row != 0]
            counts.append(int((np.diff(nz) != 0).sum()) if len(nz) > 1 else 0)
        rev.append(int(np.median(counts)))
    T = np.diff(P, axis=1)
    L = np.linalg.norm(T, axis=-1)
    Tn = T / np.maximum(L[..., None], 1e-12)
    ang = np.arccos(np.clip((Tn[:, 1:] * Tn[:, :-1]).sum(-1), -1, 1))
    kappa = ang / np.maximum((L[:, 1:] + L[:, :-1]) / 2, 1e-12)
    bend = float(np.median(kappa.std(axis=1) / np.maximum(kappa.mean(axis=1), 1e-12)))
    turns = float(np.median(ang.sum(axis=1))) / (2 * math.pi)
    return {"reversals": rev, "bend_variety": round(bend, 2), "turns": round(turns, 1)}


def coil(P):
    """Per strand, in its own best-fit plane: how steadily it turns one way
    around its centre (1 = always), how many turns, and how much its distance
    from the centre varies (median over strands)."""
    np = _np()
    res = []
    for p in P:
        q = p - p.mean(axis=0)
        vt = np.linalg.svd(q, full_matrices=False)[2]
        xy = q @ vt[:2].T
        r = np.linalg.norm(xy, axis=1)
        d = np.diff(np.unwrap(np.arctan2(xy[:, 1], xy[:, 0])))
        res.append((abs(d.sum()) / max(float(np.abs(d).sum()), 1e-9), abs(d.sum()) / (2 * math.pi),
                    float(r.std() / max(r.mean(), 1e-9))))
    a = np.median(np.array(res), axis=0)
    return {"steady": round(float(a[0]), 2), "loops": round(float(a[1]), 1), "radius_spread": round(float(a[2]), 2)}


def meter(stats):
    """One line of numbers the model can steer by (shown with every build)."""
    rv = stats.get("reversals")
    if not rv:
        return ""
    bits = [f"waves x {rv[0]} / y {rv[1]} / z {rv[2]} (want {MIN_REVERSALS}+ in total, every axis > 0)",
            f"bending variety {stats.get('bend_variety')} (want > {MIN_BEND_VARIETY})",
            f"bulges per strand {stats.get('wobble_turns', 0) / 2:.0f} (want {MIN_WOBBLE_TURNS // 2}+)"]
    if "moves_per_s" in stats:
        bits.append(f"sway {stats['moves_per_s']:.0%} of its size per s (want {MIN_MOTION:.0%}..{MAX_MOTION:.0%})")
    return "shape meter: " + "; ".join(bits)


def check(code, strands):
    """{ok, problems, warnings, stats}. Problems block the build; warnings are
    concrete advice the model can act on (it built fine)."""
    np = _np()
    problems, warnings, stats = [], [], {}
    if isinstance(strands, bool) or not isinstance(strands, int) or not 1 <= strands <= MAX_STRANDS:
        return {"ok": False, "problems": [f"strands must be a whole number 1..{MAX_STRANDS}"], "warnings": [],
                "stats": {}}
    try:
        prog = Program(code)
    except F.SdfError as e:
        return {"ok": False, "problems": [str(e)], "warnings": [], "stats": {}}
    n, m = strands, CHECK_SAMPLES
    P, R, _ = sample(prog, n, m)
    bad = ~np.isfinite(P).all(axis=-1) | ~np.isfinite(R)
    if bad.any():
        k, j = np.argwhere(bad)[0]
        problems.append(f"curve or radius is not a finite number at strand i={k}, s={j / (m - 1):.3f} "
                        "(division by zero, log/sqrt of a negative, or a huge exponent)")
        return {"ok": False, "problems": problems, "warnings": warnings, "stats": stats}
    seg = np.linalg.norm(np.diff(P, axis=1), axis=-1)
    length = seg.sum(axis=1)
    ext = P.reshape(-1, 3).max(axis=0) - P.reshape(-1, 3).min(axis=0)
    span = float(ext.max())
    stats.update(strands=n, raw_size=[round(float(x), 3) for x in ext],
                 radius_range=[round(float(R.min()), 4), round(float(R.max()), 4)])
    neg = R < -max(0.02 * float(np.abs(R).max()), 1e-6)  # ~0 is fine: drawn MIN_RADIUS thin
    if neg.any():
        k, j = np.argwhere(neg)[0]
        problems.append(f"radius is {R[k, j]:.3f} at strand i={k}, s={j / (m - 1):.2f}; it must not go below 0 "
                        "(e.g. 0.05 + 0.3 * something between 0 and 1)")
    dead = [k for k in range(n) if length[k] < 1e-3 * max(span, 1e-9) or length[k] < 1e-9]
    if len(dead) == n:
        problems.append("every strand is a single point: curve(i, s) must change as s goes 0 -> 1")
        return {"ok": False, "problems": problems, "warnings": warnings, "stats": stats}
    if span < 1e-3 or span > 1e4:
        problems.append(f"the paths span {span:.4g} units: keep the numbers between about 0.1 and 1000 "
                        "(the size itself does not matter, it is scaled to fit)")
    if dead:
        warnings.append(f"strands {dead} barely move: make every strand change with s")
    if problems:
        return {"ok": False, "problems": problems, "warnings": warnings, "stats": stats}

    if n > 1 and float(np.abs(P[1:] - P[:1]).max()) < 1e-3 * span:
        warnings.append("all strands are identical: use i to give each strand its own offset, phase or path")
    dy = np.diff(P[..., 1], axis=1)
    climbs = bool(((dy >= -1e-9).all(axis=1) | (dy <= 1e-9).all(axis=1)).all())
    if climbs:
        warnings.append("every strand only climbs (or only falls) in y from start to end: let y wave up and down "
                        "too, with its own sines, so the path flows in all three axes")
    wav = waviness(P)
    stats.update(wav)
    rv = wav["reversals"]
    if sum(rv) < MIN_REVERSALS:
        warnings.append(f"the paths barely wave: along a strand x turns back {rv[0]} times, y {rv[1]}, z {rv[2]}. "
                        "Give EACH axis its own sum of 2 to 4 sines of s with uneven wave counts and different "
                        "phases: s runs 0..1, so sin(2.0 * pi * 3.0 * s) is 3 full waves while sin(3.0 * s) "
                        "is less than half of one")
    flat = [ax for ax, n_rev in zip("xyz", rv) if n_rev == 0 and not (ax == "y" and climbs)]
    if flat:  # its own warning: the 2026-12-02 runs kept y = s * h under the total-count warning
        what = " and ".join(flat)
        warnings.append(f"{what} never turns back along a strand (e.g. y = s * h only climbs): give {what} its own "
                        "waves too, like sin(2.0 * pi * 2.0 * s + i)")
    cl = coil(P)
    stats.update(coil_steady=cl["steady"], coil_loops=cl["loops"], coil_radius_spread=cl["radius_spread"])
    if cl["steady"] > COIL_STEADY and cl["loops"] >= COIL_TURNS and cl["radius_spread"] < COIL_RADIUS_SPREAD:
        warnings.append(f"each strand just goes round one ring or coil ({cl['loops']:g} turns, always the same way, "
                        "at a nearly constant distance from its centre): break it up -- let that distance swell and "
                        "shrink along s, let the direction wander or reverse, or build in one of your IDEAS")
    if wav["bend_variety"] < MIN_BEND_VARIETY:
        warnings.append(f"the paths bend evenly everywhere (bending variety {wav['bend_variety']}, a coil or a "
                        "circle): change the wave amplitudes along s (multiply by sin(pi * s), smoothstep, exp) "
                        "and layer a small fast wave on a big slow one")
    med = np.median(seg, axis=1, keepdims=True)
    jumps = np.argwhere((seg > 10 * med + 1e-12) & (seg > 0.03 * span))
    if len(jumps):
        k, j = jumps[0]
        warnings.append(f"strand i={k} jumps between s={j / (m - 1):.3f} and s={(j + 1) / (m - 1):.3f}; the path must "
                        "be continuous (mod/fract/floor of s, or a switch, cause this)")
    Rp = np.maximum(R, 0.0)
    ratio = Rp.max(axis=1) / np.maximum(Rp.min(axis=1), 1e-3 * max(float(Rp.max()), 1e-12))
    stats["thickness_ratio"] = round(float(ratio.max()), 2)
    wob = _wobble(Rp)
    stats.update(wobble_turns=wob["turns"], wobble_irregularity=wob["irregularity"], strand_variety=wob["variety"])
    if ratio.max() < MIN_THICKNESS_RATIO:
        warnings.append("the thickness barely changes along the strands: make radius(i, s) vary with s so the "
                        "fattest point is at least twice the thinnest (swell, pinch, bead, taper)")
    elif wob["turns"] < MIN_WOBBLE_TURNS:
        warnings.append(f"the thickness only swells and shrinks about {wob['turns'] / 2:.0f} times along a strand: "
                        "make it wobble much more, e.g. add 2 or 3 sines of different, uneven frequencies plus "
                        "noise(vec3(s * k, i, t)) to radius(i, s)")
    elif wob["irregularity"] < MIN_IRREGULARITY:
        warnings.append("the thickness wobble is too regular (every bulge is the same size): mix sines of uneven "
                        "frequencies and add noise(vec3(s * k, i, t)) so the bulges differ")
    if n > 1 and wob["variety"] < MIN_VARIETY:
        warnings.append("every strand has the same thickness profile: use i (hash3(vec3(i, 0.0, 0.0)), or i inside "
                        "the noise and the phases) so each strand gets its own wobble")
    if float(Rp.max()) > MAX_RADIUS_SHARE * span:
        warnings.append(f"the tubes are up to {Rp.max():.3g} in radius for paths {span:.3g} across, so they swallow "
                        "the path: make radius smaller relative to the size of the curve")
    T = np.diff(P, axis=1)
    T /= np.maximum(np.linalg.norm(T, axis=-1, keepdims=True), 1e-12)
    turn = np.degrees(np.arccos(np.clip((T[:, 1:] * T[:, :-1]).sum(-1), -1, 1)))
    stats["max_turn_deg_per_step"] = round(float(turn.max()), 1)
    P1, R1, _ = sample(prog, n, m, t=1.0)
    if not (np.isfinite(P1).all() and np.isfinite(R1).all()):
        problems.append("curve or radius stops being a finite number at t = 1 s (time makes it divide by zero "
                        "or blow up)")
    else:
        move = float(np.linalg.norm(P1 - P, axis=-1).max()) / span
        pulse = float(np.abs(R1 - R).max()) / max(float(Rp.max()), 1e-12)
        stats.update(moves_per_s=round(move, 3), pulses_per_s=round(pulse, 3))
        if move < MIN_MOTION:
            warnings.append("the paths do not move with time: put t into the phases of curve(i, s) "
                            "(e.g. sin(7.0 * s + 0.8 * t + i)) so the piece sways when live")
        elif move > MAX_MOTION:
            warnings.append(f"the paths move {move:.0%} of the piece's size in one second: slow the t speeds "
                            "down (about 0.3 to 1.5) so it sways instead of jumping")
        if pulse < MIN_PULSE:
            warnings.append("the thickness does not change with time: put t into radius(i, s) too "
                            "(e.g. sin(13.0 * s - 1.2 * t)) so the bulges flow along the strands")
    if n > 1:
        sub, rr = P[:, ::8].reshape(-1, 3), Rp[:, ::8].reshape(-1)
        own = np.repeat(np.arange(n), sub.shape[0] // n)
        d = np.linalg.norm(sub[:, None] - sub[None], axis=-1)
        touch = (d < (rr[:, None] + rr[None])) & (own[:, None] != own[None])
        stats["crossing_fraction"] = round(float(touch.any(axis=1).mean()), 3)
    return {"ok": not problems, "problems": problems, "warnings": warnings, "stats": stats}


# ---------------------------------------------------------------- fit + sweep

def density_fill(density):
    """density 0..1 -> target tube fill (tube volume / box), log scale: 0 wiry, 0.5 ~4 %, 1 packed."""
    d = min(1.0, max(0.0, float(density)))
    return FILL_SPARSE * (FILL_DENSE / FILL_SPARSE) ** d


def _box(Ps, Rs):
    np = _np()
    lo = np.min([(P - R[..., None]).reshape(-1, 3).min(axis=0) for P, R in zip(Ps, Rs)], axis=0)
    hi = np.max([(P + R[..., None]).reshape(-1, 3).max(axis=0) for P, R in zip(Ps, Rs)], axis=0)
    return lo, hi


def fill(P, R):
    """Tube volume (overlaps counted twice) / bounding box volume, at one time."""
    np = _np()
    seg = np.linalg.norm(np.diff(P, axis=1), axis=-1)
    rm = (R[:, 1:] + R[:, :-1]) / 2
    lo, hi = _box([P], [R])
    return float((math.pi * rm ** 2 * seg).sum() / max(float(np.prod(np.maximum(hi - lo, 1e-9))), 1e-30))


def fit(prog, strands, size=FIT, density=None, m=120):
    """(scale, offset, rk): asset = (curve - offset) * scale, radius * rk * scale.
    The box is the union over ENVELOPE_T, so the animated piece stays inside
    `size` m and above the ground. density rescales radii (rk) at t = 0."""
    np = _np()
    snaps = [sample(prog, strands, m, t)[:2] for t in ENVELOPE_T]
    Ps = [s[0] for s in snaps]
    Rs = [np.maximum(s[1], 0.0) for s in snaps]
    rk = 1.0

    def frame(rk):
        lo, hi = _box(Ps, [R * rk for R in Rs])
        mid = (lo + hi) / 2
        return size / max(float((hi - lo).max()), 1e-12), np.array([mid[0], lo[1], mid[2]])

    scale, off = frame(rk)
    if density is not None:
        target = density_fill(density)
        for _ in range(6):  # fatter tubes grow the box: re-fit and converge
            R0 = Rs[0] * rk * scale
            k = math.sqrt(target / max(fill((Ps[0] - off) * scale, R0), 1e-12))
            rk *= min(k, MAX_RADIUS_FRAC * size / max(float(R0.max()), 1e-12))
            scale, off = frame(rk)
    return scale, off, rk


def transport_frames(P):
    """Rest normals N (m, 3) along one strand: parallel transport by projection."""
    np = _np()
    T = np.gradient(P, axis=0)
    nrm = np.linalg.norm(T, axis=-1)
    for k in range(len(T)):  # pauses reuse the previous direction
        if nrm[k] < 1e-12:
            T[k] = T[k - 1] if k else np.array([0.0, 1.0, 0.0])
            nrm[k] = np.linalg.norm(T[k]) or 1.0
    T = T / nrm[:, None]
    a = np.array([0.0, 1.0, 0.0]) if abs(T[0][1]) < 0.9 else np.array([1.0, 0.0, 0.0])
    N = np.empty_like(T)
    v = np.cross(T[0], a)
    v /= np.linalg.norm(v)
    for k in range(len(T)):
        v = v - np.dot(v, T[k]) * T[k]
        ln = np.linalg.norm(v)
        if ln < 1e-6:
            v = np.cross(T[k], a)
            ln = np.linalg.norm(v) or 1.0
        v = v / ln
        N[k] = v
    return T, N


def tube(P, R, sides):
    """Vertices (m*sides + 2, 3) and faces of a capped tube. Layout (the flow
    shader relies on it): ring j, side q -> j*sides + q; then the start cap
    centre, then the end cap centre."""
    np = _np()
    m = len(P)
    T, N = transport_frames(P)
    B = np.cross(T, N)
    ang = np.linspace(0, 2 * math.pi, sides, endpoint=False)
    ring = (np.cos(ang)[None, :, None] * N[:, None] + np.sin(ang)[None, :, None] * B[:, None]) * R[:, None, None]
    V = np.vstack([(P[:, None] + ring).reshape(-1, 3), P[0], P[-1]])
    faces, seg = tube_faces(m, sides)
    return V, faces, seg, N


def tube_faces(m, sides):
    faces, seg = [], []
    for k in range(m - 1):
        for j in range(sides):
            a, b = k * sides + j, k * sides + (j + 1) % sides
            faces += [[a, a + sides, b], [b, a + sides, b + sides]]
            seg += [k, k]
    c0, c1 = m * sides, m * sides + 1
    for j in range(sides):
        faces.append([c0, (j + 1) % sides, j])
        faces.append([c1, (m - 1) * sides + j, (m - 1) * sides + (j + 1) % sides])
        seg += [0, m - 2]
    return faces, seg


def flow_tris(samples, sides):
    """Triangles of a flow part (spec.js flowTris): per strand (m-1)*sides*2 + caps."""
    return sum((samples - 1) * n * 2 + 2 * n for n in sides)


def _hex(rgb):
    return "#%02x%02x%02x" % tuple(int(round(255 * min(1.0, max(0.0, float(c))))) for c in rgb)


MERGE_STANDS_ABOVE = 16      # more strands (fractal mode): stand-ins merged into a few meshes
STAND_GROUP = 64


def parts(code, strands, density=None, size=FIT, animate=True, color=DEFAULT_COLOR, pid="vibe",
          flow_tris=FLOW_TRIS, min_samples=24, sides=None):
    """Asset parts for the functions (see the module docstring). animate=False
    gives visible full-resolution meshes only (no shader); the default gives
    hidden coarse stand-ins + one `flow` part. flow_tris / min_samples /
    sides=(thin, thick) tune the flow template (fractal mode: many short
    strands); above MERGE_STANDS_ABOVE strands the stand-ins are merged."""
    from . import spec as S
    np = _np()
    prog = Program(code)
    n = strands
    scale, off, rk = fit(prog, n, size, density)

    def at(t, m):
        P, R, C = sample(prog, n, m, t)
        return (P - off) * scale, np.maximum(R * rk * scale, MIN_RADIUS), C

    P0, R0, _ = at(0.0, 120)
    thin_sides, thick_sides = sides or (SIDES, SIDES_THICK)
    thick = [bool(R0[k].max() > THICK) for k in range(n)]
    sides = [thick_sides if th else thin_sides for th in thick]
    per = sum((s * 2) for s in sides)  # triangles per sample step, all strands
    m_flow = int(max(min_samples, min(MAX_SAMPLES, flow_tris // per)))
    merged = animate and n > MERGE_STANDS_ABOVE
    # a stand-in has its strand's own sides, so the far LOD keeps the facets
    stand_sides = min(sides) if merged else None
    if not animate:
        m_stand = m_flow
    elif merged:
        m_stand = int(max(3, min(m_flow, STAND_TRIS // (n * stand_sides * 2))))
    else:
        m_stand = int(max(min(12, m_flow), min(m_flow, STAND_TRIS // per)))
    out = []
    Ps, Rs, Cs = at(0.0, m_stand)
    ids = []
    groups = [list(range(g, min(n, g + STAND_GROUP))) for g in range(0, n, STAND_GROUP)] if merged \
        else [[k] for k in range(n)]
    for gi, members in enumerate(groups):
        verts, faces, fcs = [], [], []
        for k in members:
            sd = stand_sides or sides[k]
            Vk, fk, seg, _ = tube(Ps[k], Rs[k], sd)
            base = sum(len(v) for v in verts)
            verts.append(Vk)
            faces += [[a + base, b + base, c + base] for a, b, c in fk]
            if Cs is not None:
                c = np.clip(Cs[k], 0.0, 1.0)
                mid = (c[:-1] + c[1:]) / 2
                fcs += [_hex(mid[s]) for s in seg]
        pid_k = f"{pid}_{gi}" if merged else f"{pid}_{members[0]}"
        ids.append(pid_k)
        fc = fcs or None
        out.append(S.mesh(pid_k, np.round(np.vstack(verts), 3).tolist(), faces, face_colors=fc,
                          color=None if fc else color, at=[0, 0, 0], visible=False if animate else None))
    if not animate:
        return out
    Pf, _, _ = at(0.0, m_flow)
    frame = []
    for k in range(n):
        _, N = transport_frames(Pf[k])
        frame += np.round(N, 3).reshape(-1).tolist()
    lo, hi = np.full(3, np.inf), np.full(3, -np.inf)
    for t in ENVELOPE_T:
        P, R, _ = at(t, 60)
        lo = np.minimum(lo, (P - R[..., None]).reshape(-1, 3).min(axis=0))
        hi = np.maximum(hi, (P + R[..., None]).reshape(-1, 3).max(axis=0))
    fp = {"id": pid, "shape": "flow", "glsl": prog.glsl(scale, off, rk), "strands": n, "samples": m_flow,
          "sides": sides, "frame": frame, "size": [round(float(max(x, 0.05)), 3) for x in hi - lo],
          "at": [round(float(x), 3) for x in (lo + hi) / 2], "collider": False, "meshes": ids, "facet": True}
    if not prog.has_color:
        fp["color"] = color
    out.append(fp)
    return out
