"""SDF assets: ONE distance function is the whole shape.

Write a signed-distance function in a small, safe language (Python syntax,
Shadertoy/GLSL vocabulary). It is compiled twice from the same source: to
numpy, which meshes it into a low-poly `mesh` part (walkable, shootable), and
to GLSL, which the world can raymarch live (infinite detail, animated with
`t`). There is nothing to position part by part: the formula is the object.

    from worldgen import sdf as F, spec as S
    code = '''
    def sdf(p):
        q = twist(p, 0.6)                        # rotate around Y by 0.6 rad per metre
        d = sdRoundBox(q, vec3(0.6, 2.0, 0.6), 0.1)
        return smin(d, sdSphere(p - vec3(0.0, 2.4, 0.0), 0.8), 0.3)

    def color(p):                                # optional, rgb 0..1
        return mix(vec3(0.2, 0.3, 0.8), vec3(1.0, 0.8, 0.2), clamp(p.y / 3.0, 0.0, 1.0))
    '''
    S.write(S.asset("my_thing", F.parts(code, bounds=[1.5, 3.5, 1.5]), near="plaza"))

The language
  def sdf(p): ... return <float>     required; p is a vec3 in metres, +Y up.
                                     < 0 inside, 0 on the surface, > 0 outside.
  def color(p): ... return <vec3>    optional rgb 0..1 (else F.parts(color=...)).
  def helper(a, b): ...              your own helpers, defined above their use.
  Statements: x = expr, x += expr (-= *= /=), p.xz = expr (swizzle assign),
    for i in range(N): ... (N a literal 1..16; i is a float), return expr
    (the last statement). Inline choice: a if cond else b (cond: < <= > >=
    == != and or not). No while, no if-blocks, no imports, no recursion.
  Types: float, vec2, vec3. Swizzles .x .y .z .xy .xz .zy .xyz ...
    Numbers are floats. Arithmetic + - * / and % (= GLSL mod) mix vecs and
    floats component-wise. t = time in seconds (0 when meshed).
  GLSL built-ins: abs sign floor ceil fract sqrt sin cos tan asin acos atan
    (atan(y, x) too) exp log pow min max clamp mix step smoothstep mod length
    distance dot cross normalize radians vec2 vec3.
  Distance primitives (all centred on the origin; move them by
    subtracting from p, e.g. sdSphere(p - vec3(0, 1, 0), 0.5)):
    sdSphere(p, r)  sdBox(p, half)  sdRoundBox(p, half, r)
    sdEllipsoid(p, radii)  sdTorus(p, R, r) (ring in XZ)
    sdCapsule(p, a, b, r) (segment a->b)  sdCylinder(p, h, r) (vertical,
    half-height h)  sdCone(p, h, r1, r2) (vertical frustum, r1 bottom, r2
    top)  sdOctahedron(p, s)  sdPlane(p) (y = 0)
  Combine: min(a, b) union, max(a, b) intersection, max(a, -b) a minus b,
    smin(a, b, k) / smax(a, b, k) smooth union / intersection (k = blend
    width in metres), smoothSubtract(a, b, k) a minus b smoothly,
    onion(d, th) hollow shell.
  Move space (apply to p before a primitive):
    rotateX/Y/Z(p, angle) (radians), twist(p, k) (around Y, k rad/m),
    bend(p, k) (in XY), repeat(p, cell) (infinite tiling, cell vec3 or
    float), repeatLimited(p, cell, n) (tiles -n..n per axis).
  Noise: hash3(p) -> 0..1, noise(p) -> -1..1 (smooth value noise),
    fbm(p) -> about -1..1 (4 octaves).

F.parts(code, bounds, render="mesh"|"shader"|"both", budget=4000,
color="#rrggbb") samples the field inside bounds -- [hx, hy, hz] (half sizes
around the origin) or [[x0, y0, z0], [x1, y1, z1]] (a box; sides up to 60 m)
-- and lifts the result so its lowest point is y = 0. Mistakes come back as SdfError with the line and a
hint; F.check(code, bounds) reports the same problems plus size, NaN and
"distance overestimates" warnings without building anything.
"""

if __name__ == "__main__" and not __package__:
    import os
    import sys
    sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import ast
import difflib
import math

from worldgen import accel
from worldgen import spec as S

MAX_SOURCE = 8000
MAX_NODES = 4000
MAX_LOOP = 16
MAX_LOOP_PRODUCT = 64
MAX_BOUND = 30.0
DEFAULT_RES = {"numpy": 96, "pure": 28}


class SdfError(S.SpecError):
    """A problem in the formula, phrased so the author can fix it."""


# ---------------------------------------------------------------- library
# Written in the language itself, so the numpy and GLSL versions can never
# disagree. Generic maths only: primitives, operators, noise.
PRELUDE = '''
def sdSphere(p, r):
    return length(p) - r

def sdBox(p, b):
    q = abs(p) - b
    return length(max(q, 0.0)) + min(max(q.x, max(q.y, q.z)), 0.0)

def sdRoundBox(p, b, r):
    q = abs(p) - b + r
    return length(max(q, 0.0)) + min(max(q.x, max(q.y, q.z)), 0.0) - r

def sdEllipsoid(p, r):
    k0 = length(p / r)
    k1 = length(p / (r * r))
    return k0 * (k0 - 1.0) / max(k1, 0.000001)

def sdTorus(p, R, r):
    q = vec2(length(p.xz) - R, p.y)
    return length(q) - r

def sdCapsule(p, a, b, r):
    pa = p - a
    ba = b - a
    h = clamp(dot(pa, ba) / max(dot(ba, ba), 0.000001), 0.0, 1.0)
    return length(pa - ba * h) - r

def sdCylinder(p, h, r):
    d = abs(vec2(length(p.xz), p.y)) - vec2(r, h)
    return min(max(d.x, d.y), 0.0) + length(max(d, 0.0))

def sdCone(p, h, r1, r2):
    q = vec2(length(p.xz), p.y)
    k1 = vec2(r2, h)
    k2 = vec2(r2 - r1, 2.0 * h)
    ca = vec2(q.x - min(q.x, r1 if q.y < 0.0 else r2), abs(q.y) - h)
    cb = q - k1 + k2 * clamp(dot(k1 - q, k2) / max(dot(k2, k2), 0.000001), 0.0, 1.0)
    s = -1.0 if (cb.x < 0.0 and ca.y < 0.0) else 1.0
    return s * sqrt(min(dot(ca, ca), dot(cb, cb)))

def sdOctahedron(p, s):
    q = abs(p)
    return (q.x + q.y + q.z - s) * 0.57735027

def sdPlane(p):
    return p.y

def smin(a, b, k):
    h = clamp(0.5 + 0.5 * (b - a) / max(k, 0.000001), 0.0, 1.0)
    return mix(b, a, h) - k * h * (1.0 - h)

def smax(a, b, k):
    return -smin(-a, -b, k)

def smoothSubtract(a, b, k):
    return smax(a, -b, k)

def onion(d, th):
    return abs(d) - th

def rotateX(p, a):
    c = cos(a)
    s = sin(a)
    return vec3(p.x, c * p.y - s * p.z, s * p.y + c * p.z)

def rotateY(p, a):
    c = cos(a)
    s = sin(a)
    return vec3(c * p.x + s * p.z, p.y, -s * p.x + c * p.z)

def rotateZ(p, a):
    c = cos(a)
    s = sin(a)
    return vec3(c * p.x - s * p.y, s * p.x + c * p.y, p.z)

def twist(p, k):
    return rotateY(p, k * p.y)

def bend(p, k):
    return rotateZ(p, k * p.x)

def repeat(p, c):
    return p - c * floor(p / c + 0.5)

def repeatLimited(p, c, n):
    return p - c * clamp(floor(p / c + 0.5), -n, n)

def hash3(p):
    q = fract(p * 0.1031)
    q += dot(q, q.yzx + 33.33)
    return fract((q.x + q.y) * q.z)

def noise(p):
    i = floor(p)
    f = fract(p)
    u = f * f * (3.0 - 2.0 * f)
    a = mix(hash3(i), hash3(i + vec3(1.0, 0.0, 0.0)), u.x)
    b = mix(hash3(i + vec3(0.0, 1.0, 0.0)), hash3(i + vec3(1.0, 1.0, 0.0)), u.x)
    c = mix(hash3(i + vec3(0.0, 0.0, 1.0)), hash3(i + vec3(1.0, 0.0, 1.0)), u.x)
    d = mix(hash3(i + vec3(0.0, 1.0, 1.0)), hash3(i + vec3(1.0, 1.0, 1.0)), u.x)
    return mix(mix(a, b, u.y), mix(c, d, u.y), u.z) * 2.0 - 1.0

def fbm(p):
    s = 0.0
    a = 0.5
    q = p
    for i in range(4):
        s += a * noise(q)
        q = q * 2.03 + vec3(1.7, 9.2, 3.1)
        a *= 0.5
    return s
'''

# ---------------------------------------------------------------- values

FLOAT, VEC2, VEC3, BOOL = "float", "vec2", "vec3", "bool"
SIZE = {FLOAT: 1, VEC2: 2, VEC3: 3}
VEC_OF = {1: FLOAT, 2: VEC2, 3: VEC3}
SWZ = {"x": 0, "y": 1, "z": 2, "r": 0, "g": 1, "b": 2}


class Vec:
    """A vec2/vec3 for the numpy path: a list of float arrays (or floats)."""
    __slots__ = ("c",)

    def __init__(self, c):
        self.c = list(c)


def _np():
    np = accel.numpy()
    if np is None:
        return None
    return np


class _M:
    """Scalar maths, numpy when available (arrays) else math (floats)."""

    def __init__(self):
        self.np = _np()
        self.table = self._table()

    def f(self, name):
        return self.table[name]

    def _table(self):
        np = self.np
        if np is not None:
            return {
                "abs": np.abs, "sign": np.sign, "floor": np.floor, "ceil": np.ceil,
                "fract": lambda x: x - np.floor(x), "sqrt": lambda x: np.sqrt(np.maximum(x, 0.0)),
                "sin": np.sin, "cos": np.cos, "tan": np.tan,
                "asin": lambda x: np.arcsin(np.clip(x, -1.0, 1.0)),
                "acos": lambda x: np.arccos(np.clip(x, -1.0, 1.0)),
                "atan": np.arctan, "atan2": np.arctan2,
                "exp": np.exp, "log": lambda x: np.log(np.maximum(x, 1e-30)),
                "pow": lambda a, b: np.power(np.abs(a), b),
                "min": np.minimum, "max": np.maximum,
                "mod": lambda a, b: a - b * np.floor(a / b),
                "radians": np.radians, "where": np.where,
                "and": np.logical_and, "or": np.logical_or, "not": np.logical_not,
            }
        m = math
        return {
            "abs": abs, "sign": lambda x: (x > 0) - (x < 0), "floor": m.floor, "ceil": m.ceil,
            "fract": lambda x: x - m.floor(x), "sqrt": lambda x: m.sqrt(max(x, 0.0)),
            "sin": m.sin, "cos": m.cos, "tan": m.tan,
            "asin": lambda x: m.asin(min(1.0, max(-1.0, x))),
            "acos": lambda x: m.acos(min(1.0, max(-1.0, x))),
            "atan": m.atan, "atan2": m.atan2, "exp": lambda x: m.exp(min(x, 700.0)),
            "log": lambda x: m.log(max(x, 1e-30)), "pow": lambda a, b: abs(a) ** b,
            "min": min, "max": max, "mod": lambda a, b: a - b * m.floor(a / b) if b else 0.0,
            "radians": m.radians, "where": lambda c, a, b: a if c else b,
            "and": lambda a, b: a and b, "or": lambda a, b: a or b, "not": lambda a: not a,
        }


def _cw(fn, *args):
    """Apply fn component-wise; floats broadcast against vecs."""
    n = max((len(a.c) for a in args if isinstance(a, Vec)), default=0)
    if n == 0:
        return fn(*args)
    return Vec([fn(*[a.c[i] if isinstance(a, Vec) else a for a in args]) for i in range(n)])


# ---------------------------------------------------------------- builtins
# name -> (signature check returning result type or None, glsl name, impl(M, *vals))

def _gen_unary(ts):
    return ts[0] if len(ts) == 1 and ts[0] in SIZE else None


def _gen_binary_f(ts):  # (T, T) or (T, float)
    if len(ts) == 2 and ts[0] in SIZE and (ts[1] == ts[0] or ts[1] == FLOAT):
        return ts[0]
    return None


def _gen_binary_same(ts):
    return ts[0] if len(ts) == 2 and ts[0] in SIZE and ts[1] == ts[0] else None


def _clamp_sig(ts):
    if len(ts) == 3 and ts[0] in SIZE and all(t in (ts[0], FLOAT) for t in ts[1:]):
        return ts[0]
    return None


def _mix_sig(ts):
    if len(ts) == 3 and ts[0] in SIZE and ts[1] == ts[0] and ts[2] in (ts[0], FLOAT):
        return ts[0]
    return None


def _step_sig(ts):
    if len(ts) == 2 and ts[1] in SIZE and ts[0] in (ts[1], FLOAT):
        return ts[1]
    return None


def _smooth_sig(ts):
    if len(ts) == 3 and ts[2] in SIZE and all(t in (ts[2], FLOAT) for t in ts[:2]):
        return ts[2]
    return None


def _atan_sig(ts):
    if len(ts) == 1 and ts[0] in SIZE:
        return ts[0]
    return _gen_binary_same(ts)


def _vec_sig(n):
    def sig(ts):
        if not ts or any(t not in SIZE for t in ts):
            return None
        total = sum(SIZE[t] for t in ts)
        if total == n or (len(ts) == 1 and ts[0] == FLOAT):
            return VEC_OF[n]
        return None
    return sig


def _length_sig(ts):
    return FLOAT if len(ts) == 1 and ts[0] in SIZE else None


def _dot_sig(ts):
    return FLOAT if len(ts) == 2 and ts[0] in SIZE and ts[1] == ts[0] else None


def _impl_unary(name):
    return lambda M, x: _cw(M.f(name), x)


def _comps(v):
    return v.c if isinstance(v, Vec) else [v]


def _length(M, v):
    s = sum(c * c for c in _comps(v))
    return M.f("sqrt")(s)


def _dot(M, a, b):
    return sum(x * y for x, y in zip(_comps(a), _comps(b)))


def _clamp(M, x, lo, hi):
    return _cw(lambda a, b, c: M.f("min")(M.f("max")(a, b), c), x, lo, hi)


def _mix(M, a, b, t):
    return _cw(lambda x, y, s: x + (y - x) * s, a, b, t)


def _step(M, e, x):
    np = M.np
    if np is not None:
        return _cw(lambda a, b: np.where(b < a, 0.0, 1.0), e, x)
    return _cw(lambda a, b: 0.0 if b < a else 1.0, e, x)


def _smoothstep(M, e0, e1, x):
    def f(a, b, v):
        tt = M.f("min")(M.f("max")((v - a) / (b - a), 0.0), 1.0)
        return tt * tt * (3.0 - 2.0 * tt)
    return _cw(f, e0, e1, x)


def _atan(M, y, x=None):
    if x is None:
        return _cw(M.f("atan"), y)
    return _cw(M.f("atan2"), y, x)


def _cross(M, a, b):
    a, b = a.c, b.c
    return Vec([a[1] * b[2] - a[2] * b[1], a[2] * b[0] - a[0] * b[2], a[0] * b[1] - a[1] * b[0]])


def _normalize(M, v):
    n = M.f("max")(_length(M, v), 1e-12)
    return _cw(lambda c: c / n, v)


def _vec(n):
    def make(M, *vals):
        comps = []
        for v in vals:
            comps.extend(_comps(v))
        if len(comps) == 1:
            comps = comps * n
        return Vec(comps)
    return make


BUILTINS = {}
for _n in ("abs", "sign", "floor", "ceil", "fract", "sqrt", "sin", "cos", "tan",
           "asin", "acos", "exp", "log", "radians"):
    BUILTINS[_n] = (_gen_unary, _n, _impl_unary(_n))
for _n in ("min", "max", "mod"):
    BUILTINS[_n] = (_gen_binary_f, _n, (lambda name: lambda M, a, b: _cw(M.f(name), a, b))(_n))
BUILTINS["pow"] = (_gen_binary_same, "pow", lambda M, a, b: _cw(M.f("pow"), a, b))
BUILTINS["atan"] = (_atan_sig, "atan", _atan)
BUILTINS["clamp"] = (_clamp_sig, "clamp", _clamp)
BUILTINS["mix"] = (_mix_sig, "mix", _mix)
BUILTINS["step"] = (_step_sig, "step", _step)
BUILTINS["smoothstep"] = (_smooth_sig, "smoothstep", _smoothstep)
BUILTINS["length"] = (_length_sig, "length", _length)
BUILTINS["distance"] = (_dot_sig, "distance", lambda M, a, b: _length(M, _cw(lambda x, y: x - y, a, b)))
BUILTINS["dot"] = (_dot_sig, "dot", _dot)
BUILTINS["cross"] = (lambda ts: VEC3 if ts == [VEC3, VEC3] else None, "cross", _cross)
BUILTINS["normalize"] = (_gen_unary, "normalize", _normalize)
BUILTINS["vec2"] = (_vec_sig(2), "vec2", _vec(2))
BUILTINS["vec3"] = (_vec_sig(3), "vec3", _vec(3))

BUILTIN_DOC = {
    "clamp": "clamp(x, lo, hi)", "mix": "mix(a, b, t)", "step": "step(edge, x)",
    "smoothstep": "smoothstep(e0, e1, x)", "length": "length(v)", "dot": "dot(a, b) (same type)",
    "cross": "cross(vec3, vec3)", "vec2": "vec2(x, y)", "vec3": "vec3(x, y, z) or vec3(vec2, z)",
    "pow": "pow(a, b) (same type)", "atan": "atan(x) or atan(y, x)", "min": "min(a, b)",
    "max": "max(a, b)", "mod": "mod(a, b)",
}

# GLSL words a user name must not shadow; user names are prefixed anyway, but
# we still refuse them so the source reads like the shader it becomes.
RESERVED = {"p_", "t", "uTime"} | set(BUILTINS) | {
    "float", "int", "bool", "void", "true", "false", "return", "for", "while", "if", "else",
    "discard", "uniform", "const", "in", "out", "inout", "mat2", "mat3", "mat4", "vec4",
}


# ---------------------------------------------------------------- meaning numbers
# worldsmith embeds the build's intent words (worldsmith/meaning.py) and the
# fixed generator script passes the result in with set_meaning() before it
# compiles anything: six mood_* constants and meaning(k), k = 0..15, all in
# -1..1, become part of the language (docs/world.md "Meaning numbers").
# Without set_meaning() they are all 0, so code using them always compiles.

MOOD_NAMES = ("energy", "weight", "rise", "tangle", "warmth", "bright")
MEANING_DIMS = 16
MEANING_CONSTS = tuple(f"mood_{n}" for n in MOOD_NAMES)
_MEANING = {"mood": {n: 0.0 for n in MOOD_NAMES}, "fingerprint": [0.0] * MEANING_DIMS}


def _unit_number(x, what):
    if isinstance(x, bool) or not isinstance(x, (int, float)) or not math.isfinite(x):
        raise SdfError(f"meaning: {what} must be a finite number")
    return max(-1.0, min(1.0, float(x)))


def set_meaning(mood=None, fingerprint=None):
    """Set the numbers mood_* / meaning(k) stand for (each clamped to -1..1)."""
    m = {n: 0.0 for n in MOOD_NAMES}
    for k, v in (mood or {}).items():
        if k not in m:
            raise SdfError(f"meaning: unknown mood {k!r}")
        m[k] = _unit_number(v, f"mood {k}")
    fp = list(fingerprint or [0.0] * MEANING_DIMS)
    if len(fp) != MEANING_DIMS:
        raise SdfError(f"meaning: the fingerprint must have {MEANING_DIMS} numbers")
    _MEANING["mood"] = m
    _MEANING["fingerprint"] = [_unit_number(v, "a fingerprint number") for v in fp]


def meaning_source():
    """`def meaning(k):` in the language itself: the fingerprint number at
    round(k) mod 16, as a chain of `a if cond else b` (no arrays in the
    language or the GLSL whitelist)."""
    fp = _MEANING["fingerprint"]
    expr = repr(float(fp[-1]))
    for j in range(MEANING_DIMS - 2, -1, -1):
        expr = f"({float(fp[j])!r} if j < {j + 0.5} else {expr})"
    return f"def meaning(k):\n    j = mod(floor(k + 0.5), {float(MEANING_DIMS)})\n    return {expr}\n"


# ---------------------------------------------------------------- compiler

def _fmt(x):
    s = repr(float(x))
    if "inf" in s or "nan" in s:
        raise SdfError("numbers must be finite")
    if "e" in s and "." not in s.split("e")[0]:
        a, b = s.split("e")
        s = a + ".0e" + b
    return s


def _vtype(v):
    if isinstance(v, Vec):
        return VEC_OF[len(v.c)]
    return FLOAT


class Expr:
    __slots__ = ("type", "glsl", "ev")

    def __init__(self, typ, glsl, ev):
        self.type, self.glsl, self.ev = typ, glsl, ev


class Instance:
    """One user/prelude function compiled for one list of argument types."""

    def __init__(self, name, argtypes, ret, glsl, run):
        self.name, self.argtypes, self.ret, self.glsl, self.run = name, argtypes, ret, glsl, run


class Program:
    """A compiled SDF program: .glsl (functions + sdfMain/colorMain),
    .field(x, y, z) and .color(x, y, z) on arrays or floats."""

    def __init__(self, source):
        if not isinstance(source, str) or not source.strip():
            raise SdfError("code must be a non-empty string holding `def sdf(p): ...`")
        if len(source) > MAX_SOURCE:
            raise SdfError(f"code is {len(source)} characters; keep it under {MAX_SOURCE}")
        self.M = _M()
        self.funcs = {}       # name -> ast.FunctionDef
        self.origin = {}      # name -> "prelude" | "user"
        self.instances = {}   # (name, tuple(types)) -> Instance
        self.order = []       # emission order of instances
        self.compiling = []   # call stack, for recursion detection
        self._load(PRELUDE, "prelude")
        self._load(meaning_source(), "prelude")
        self._load(source, "user")
        if "sdf" not in self.funcs or self.origin["sdf"] != "user":
            raise SdfError("define the shape as `def sdf(p):` returning a float distance")
        self.sdf_inst = self._instance("sdf", [VEC3], None)
        if self.sdf_inst.ret != FLOAT:
            raise SdfError(f"sdf(p) must return a float distance, it returns a {self.sdf_inst.ret}")
        self.color_inst = None
        if "color" in self.funcs and self.origin["color"] == "user":
            self.color_inst = self._instance("color", [VEC3], None)
            if self.color_inst.ret != VEC3:
                raise SdfError(f"color(p) must return vec3(r, g, b) in 0..1, it returns a {self.color_inst.ret}")
        self.glsl = self._emit()

    # ------------------------------------------------------------ loading

    def _load(self, source, origin):
        source = _dedent(source)
        try:
            module = ast.parse(source)
        except SyntaxError as e:
            raise SdfError(f"line {e.lineno}: syntax error: {e.msg}") from None
        n = sum(1 for _ in ast.walk(module))
        if origin == "user" and n > MAX_NODES:
            raise SdfError(f"the formula is too big ({n} syntax nodes, max {MAX_NODES}); simplify it")
        consts = []  # top-level `NAME = expr` (user code): copied into the functions that read them
        for node in module.body:
            if isinstance(node, ast.Expr) and isinstance(node.value, ast.Constant) and isinstance(node.value.value, str):
                continue  # a docstring
            if isinstance(node, (ast.Import, ast.ImportFrom)):
                raise SdfError(f"line {node.lineno}: no imports: everything you can use is built in "
                               "(see the sdf docs: primitives, operators, noise)")
            if origin == "user" and isinstance(node, ast.Assign) and len(node.targets) == 1 \
                    and isinstance(node.targets[0], ast.Name):
                consts.append(node)
                continue
            if not isinstance(node, ast.FunctionDef):
                raise SdfError(f"line {node.lineno}: only `def name(args):` blocks and `NAME = value` constants may "
                               "sit at the top level; put loops and other statements inside a function")
            name = node.name
            if origin == "user" and self.origin.get(name) == "prelude":
                raise SdfError(f"line {node.lineno}: {name} is a built-in; give your helper another name")
            if origin == "user" and (name in RESERVED or name.startswith("_") or "__" in name):
                raise SdfError(f"line {node.lineno}: {name} is a reserved word; pick another name")
            if name in self.funcs and self.origin[name] == origin:
                raise SdfError(f"line {node.lineno}: {name} is defined twice")
            a = node.args
            if a.vararg or a.kwarg or a.kwonlyargs or a.defaults or a.posonlyargs:
                raise SdfError(f"line {node.lineno}: {name}: plain positional arguments only (no defaults, *args)")
            if node.decorator_list:
                raise SdfError(f"line {node.lineno}: no decorators")
            node._order = len(self.funcs)
            self.funcs[name] = node
            self.origin[name] = origin
        if consts:
            _hoist_consts(consts, [n for n in module.body if isinstance(n, ast.FunctionDef)])

    # ------------------------------------------------------------ instances

    def _instance(self, name, argtypes, caller):
        key = (name, tuple(argtypes))
        if key in self.instances:
            return self.instances[key]
        fn = self.funcs[name]
        if caller is not None and self.origin[name] == "user" and self.origin.get(caller) == "user" \
                and fn._order > self.funcs[caller]._order:
            raise SdfError(f"line {fn.lineno}: {name} is used by {caller} above it; define helpers before they are used")
        if name in self.compiling:
            raise SdfError(f"line {fn.lineno}: {name} calls itself (directly or through another helper); "
                           "recursion is not allowed, use a for loop")
        params = [a.arg for a in fn.args.args]
        if len(params) != len(argtypes):
            raise SdfError(f"line {fn.lineno}: {name} takes {len(params)} argument(s), got {len(argtypes)}")
        self.compiling.append(name)
        try:
            fc = _FuncCompiler(self, fn, params, argtypes)
            ret, body_glsl, run = fc.compile()
        finally:
            self.compiling.pop()
        gname = "f_" + name
        sig = ", ".join(f"{t} v_{p}" for t, p in zip(argtypes, params))
        glsl = f"{ret} {gname}({sig}) {{\n{body_glsl}}}\n"
        inst = Instance(name, list(argtypes), ret, glsl, run)
        self.instances[key] = inst
        self.order.append(inst)
        return inst

    def _emit(self, c=(0.0, 0.0, 0.0)):
        out = [i.glsl for i in self.order]
        q = "p" if not any(c) else f"(p + vec3({_fmt(c[0])}, {_fmt(c[1])}, {_fmt(c[2])}))"
        out.append(f"float sdfMain(vec3 p) {{ return f_sdf({q}); }}\n")
        if self.color_inst:
            out.append(f"vec3 colorMain(vec3 p) {{ return clamp(f_color({q}), 0.0, 1.0); }}\n")
        return "".join(out)

    def shader(self, center=(0.0, 0.0, 0.0)):
        """GLSL whose sdfMain/colorMain take p relative to `center` (the
        middle of the box the client raymarches in)."""
        return self._emit(center)

    # ------------------------------------------------------------ evaluation

    def field(self, x, y, z, t=0.0):
        np = self.M.np
        if np is not None:
            with np.errstate(all="ignore"):
                return self.sdf_inst.run([Vec([x, y, z])], t)
        return self.sdf_inst.run([Vec([x, y, z])], t)

    def color(self, x, y, z, t=0.0):
        """[r, g, b] arrays (or floats) in 0..1, or None without color(p)."""
        if not self.color_inst:
            return None
        np = self.M.np
        if np is not None:
            with np.errstate(all="ignore"):
                v = self.color_inst.run([Vec([x, y, z])], t)
        else:
            v = self.color_inst.run([Vec([x, y, z])], t)
        return v.c


def _dedent(src):
    lines = src.expandtabs(4).split("\n")
    ind = min((len(l) - len(l.lstrip()) for l in lines if l.strip()), default=0)
    return "\n".join(l[ind:] for l in lines)


class _Return(Exception):
    pass


class _FuncCompiler:
    def __init__(self, prog, fn, params, argtypes):
        self.prog, self.fn, self.name = prog, fn, fn.name
        self.env = dict(zip(params, argtypes))  # name -> type
        self.params = params
        self.locals = {}  # declared locals (not params) -> type
        self.loop_depth_product = 1
        self.loops = 0
        self.where = self.prog.origin[self.name]
        for a in fn.args.args:
            if a.arg in RESERVED or a.arg.startswith("_") or "__" in a.arg or a.arg in prog.funcs:
                raise self.err(fn, f"argument `{a.arg}` is reserved or a function name; rename it")

    def err(self, node, msg):
        line = getattr(node, "lineno", self.fn.lineno)
        who = "built-in " if self.where == "prelude" else ""
        return SdfError(f"line {line} ({who}{self.name}): {msg}")

    def compile(self):
        body = [s for s in self.fn.body
                if not (isinstance(s, ast.Expr) and isinstance(s.value, ast.Constant) and isinstance(s.value.value, str))]
        if not body or not isinstance(body[-1], ast.Return) or body[-1].value is None:
            # an if-block / while ending the function is the usual cause: name
            # that statement and its line instead of the generic message
            bad = next((s for s in body if isinstance(s, (ast.If, ast.While, ast.Try, ast.With))), None)
            if bad is not None:
                self.stmt(bad, 1)
            raise self.err(self.fn, "must end with ONE `return <value>` as its last line")
        for s in body[:-1]:
            if isinstance(s, ast.Return):
                raise self.err(s, "only one return, as the last line (use `a if cond else b` or min/max to choose)")
        stmts = [self.stmt(s, 1) for s in body[:-1]]
        ret = self.expr(body[-1].value)
        if ret.type not in SIZE:
            raise self.err(body[-1], f"returns a {ret.type}; return a number or vector")
        decls = "".join(f"  {t} v_{n} = {_zero(t)};\n" for n, t in self.locals.items())
        glsl = decls + "".join(g for g, _ in stmts) + f"  return {ret.glsl};\n"
        runs = [r for _, r in stmts]
        params = self.params
        ret_ev = ret.ev

        def run(args, t):
            env = dict(zip(params, args))
            env["\0t"] = t
            for r in runs:
                r(env)
            return ret_ev(env)
        return ret.type, glsl, run

    # ------------------------------------------------------------ statements

    def stmt(self, s, depth):
        pad = "  " * depth
        if isinstance(s, ast.Pass):
            return "", lambda env: None
        if isinstance(s, ast.Assign):
            if len(s.targets) != 1:
                raise self.err(s, "assign one name at a time (a = ...)")
            return self.assign(s.targets[0], s.value, None, pad)
        if isinstance(s, ast.AugAssign):
            op = _BINOPS.get(type(s.op))
            if op is None or op[0] == "%":
                raise self.err(s, "only += -= *= /= are supported")
            return self.assign(s.target, s.value, s.op, pad)
        if isinstance(s, ast.AnnAssign):
            raise self.err(s, "no type annotations; just write x = ...")
        if isinstance(s, ast.For):
            return self.loop(s, depth)
        if isinstance(s, ast.If):
            raise self.err(s, "`if` blocks are not allowed: choose a value with `a if cond else b` "
                                 "(e.g. `k = 2.0 if i < 3.0 else 5.0`) or blend with min/max/step/mix, "
                                 "and end the function with ONE `return`")
        if isinstance(s, ast.While):
            raise self.err(s, "no while loops: use `for i in range(N)` with N up to 16")
        if isinstance(s, ast.Return):
            raise self.err(s, "return only as the last line of the function")
        if isinstance(s, ast.FunctionDef):
            raise self.err(s, "define helper functions at the top level, above the function that uses them")
        if isinstance(s, ast.Expr):
            raise self.err(s, "this line computes a value and throws it away; assign it (x = ...)")
        raise self.err(s, f"{type(s).__name__} statements are not supported")

    def assign(self, target, value, augop, pad):
        rhs = self.expr(value)
        if isinstance(target, ast.Name):
            name = target.id
            self.check_name(target, name)
            if augop is not None:
                if name not in self.env:
                    raise self.err(target, f"{name} is used before it is assigned")
                cur = Expr(self.env[name], f"v_{name}", lambda env, n=name: env[n])
                rhs = self.binop(target, augop, cur, rhs)
            if rhs.type not in SIZE:
                raise self.err(target, f"cannot store a {rhs.type} in a variable")
            old = self.env.get(name)
            if old is not None and old != rhs.type:
                raise self.err(target, f"{name} was a {old}, now assigned a {rhs.type}; use a new name")
            if old is None:
                self.env[name] = rhs.type
                self.locals[name] = rhs.type
            ev = rhs.ev
            return f"{pad}v_{name} = {rhs.glsl};\n", (lambda env, n=name, e=ev: env.__setitem__(n, e(env)))
        if isinstance(target, ast.Attribute) and isinstance(target.value, ast.Name):
            name = target.value.id
            if name not in self.env:
                raise self.err(target, f"{name} is used before it is assigned")
            vt = self.env[name]
            idx = self.swizzle_idx(target, vt, target.attr)
            if len(set(idx)) != len(idx):
                raise self.err(target, f".{target.attr}: a swizzle you assign to cannot repeat a component")
            want = VEC_OF[len(idx)]
            if augop is not None:
                cur = self.swizzle(target, Expr(vt, f"v_{name}", lambda env, n=name: env[n]), target.attr)
                rhs = self.binop(target, augop, cur, rhs)
            if rhs.type != want:
                raise self.err(target, f"{name}.{target.attr} is a {want}; the right side is a {rhs.type}")
            ev = rhs.ev

            def run(env, n=name, idx=idx, e=ev):
                v = e(env)
                comps = list(env[n].c)
                vals = v.c if isinstance(v, Vec) else [v]
                for i, c in zip(idx, vals):
                    comps[i] = c
                env[n] = Vec(comps)
            return f"{pad}v_{name}.{target.attr} = {rhs.glsl};\n", run
        raise self.err(target, "assign to a name (x = ...) or a swizzle (p.xz = ...)")

    def loop(self, s, depth):
        if s.orelse:
            raise self.err(s, "no for-else")
        if not isinstance(s.target, ast.Name):
            raise self.err(s, "loop over one name: for i in range(N)")
        it = s.iter
        if not (isinstance(it, ast.Call) and isinstance(it.func, ast.Name) and it.func.id == "range"
                and len(it.args) == 1 and not it.keywords):
            raise self.err(s, f"loops must be `for i in range(N)` with a literal N from 1 to {MAX_LOOP}")
        a = it.args[0]
        if not (isinstance(a, ast.Constant) and isinstance(a.value, int) and not isinstance(a.value, bool)
                and 1 <= a.value <= MAX_LOOP):
            raise self.err(s, f"range(N): N must be a literal whole number from 1 to {MAX_LOOP}")
        n = a.value
        self.loop_depth_product *= n
        if self.loop_depth_product > MAX_LOOP_PRODUCT:
            raise self.err(s, f"nested loops run {self.loop_depth_product} times per sample; keep it under {MAX_LOOP_PRODUCT}")
        var = s.target.id
        self.check_name(s.target, var)
        if var in self.env and self.env[var] != FLOAT:
            raise self.err(s, f"{var} is already a {self.env[var]}; use another loop name")
        if var not in self.env:
            self.env[var] = FLOAT
            self.locals[var] = FLOAT
        k = self.loops
        self.loops += 1
        pad = "  " * depth
        body = [self.stmt(b, depth + 1) for b in s.body]
        self.loop_depth_product //= n
        glsl = (f"{pad}for (int _i{k} = 0; _i{k} < {n}; _i{k}++) {{\n"
                f"{pad}  v_{var} = float(_i{k});\n" + "".join(g for g, _ in body) + f"{pad}}}\n")
        runs = [r for _, r in body]

        def run(env, var=var, n=n, runs=runs):
            for i in range(n):
                env[var] = float(i)
                for r in runs:
                    r(env)
        return glsl, run

    def check_name(self, node, name):
        if name in RESERVED or name.startswith("_") or "__" in name:
            if name == "t":
                raise self.err(node, "`t` is reserved: the built-in time in seconds (read it, never assign it); name your "
                                     "variable something else, e.g. `u` or `phase`")
            raise self.err(node, f"`{name}` is reserved; pick another name")
        if name in MEANING_CONSTS:
            raise self.err(node, f"`{name}` is a meaning number (read it, don't assign it); pick another name")
        if name in self.prog.funcs:
            alt = {"radius": "r", "curve": "pos", "color": "col", "sdf": "d"}.get(name, name + "_v")
            raise self.err(node, f"`{name}` is a function name; call the variable something else, e.g. `{alt}`")

    # ------------------------------------------------------------ expressions

    def expr(self, e):
        if isinstance(e, ast.Constant):
            if isinstance(e.value, bool) or not isinstance(e.value, (int, float)):
                raise self.err(e, f"only numbers are allowed, not {e.value!r}")
            v = float(e.value)
            return Expr(FLOAT, _fmt(v), lambda env, v=v: v)
        if isinstance(e, ast.Name):
            n = e.id
            if n == "t":
                return Expr(FLOAT, "uTime", lambda env: env["\0t"])
            if n in ("pi", "PI"):
                return Expr(FLOAT, _fmt(math.pi), lambda env: math.pi)
            if n in MEANING_CONSTS:
                v = _MEANING["mood"][n[len("mood_"):]]
                return Expr(FLOAT, f"({_fmt(v)})", lambda env, v=v: v)
            if n not in self.env:
                if n in self.prog.funcs or n in BUILTINS:
                    raise self.err(e, f"{n} is a function; call it with arguments")
                hint = _close(n, list(self.env))
                raise self.err(e, f"{n} is used before it is assigned{hint}")
            return Expr(self.env[n], f"v_{n}", lambda env, n=n: env[n])
        if isinstance(e, ast.UnaryOp):
            v = self.expr(e.operand)
            if isinstance(e.op, ast.USub):
                if v.type not in SIZE:
                    raise self.err(e, "minus needs a number or vector")
                ev = v.ev
                return Expr(v.type, f"(-{v.glsl})", lambda env, ev=ev: _cw(lambda x: -x, ev(env)))
            if isinstance(e.op, ast.UAdd):
                return v
            if isinstance(e.op, ast.Not):
                if v.type != BOOL:
                    raise self.err(e, "`not` needs a comparison")
                f = self.prog.M.f("not")
                ev = v.ev
                return Expr(BOOL, f"(!{v.glsl})", lambda env, ev=ev: f(ev(env)))
            raise self.err(e, "unsupported unary operator")
        if isinstance(e, ast.BinOp):
            return self.binop(e, e.op, self.expr(e.left), self.expr(e.right))
        if isinstance(e, ast.Compare):
            if len(e.ops) != 1:
                raise self.err(e, "one comparison at a time (a < b and b < c)")
            a, b = self.expr(e.left), self.expr(e.comparators[0])
            if a.type != FLOAT or b.type != FLOAT:
                raise self.err(e, "compare numbers (floats), e.g. p.y < 0.0")
            op = _CMPS.get(type(e.ops[0]))
            if op is None:
                raise self.err(e, "comparisons: < <= > >= == !=")
            g, fn = op
            ea, eb = a.ev, b.ev
            return Expr(BOOL, f"({a.glsl} {g} {b.glsl})", lambda env: fn(ea(env), eb(env)))
        if isinstance(e, ast.BoolOp):
            vals = [self.expr(v) for v in e.values]
            if any(v.type != BOOL for v in vals):
                raise self.err(e, "`and` / `or` join comparisons")
            g = " && " if isinstance(e.op, ast.And) else " || "
            f = self.prog.M.f("and" if isinstance(e.op, ast.And) else "or")
            evs = [v.ev for v in vals]

            def ev(env, evs=evs, f=f):
                r = evs[0](env)
                for x in evs[1:]:
                    r = f(r, x(env))
                return r
            return Expr(BOOL, "(" + g.join(v.glsl for v in vals) + ")", ev)
        if isinstance(e, ast.IfExp):
            c, a, b = self.expr(e.test), self.expr(e.body), self.expr(e.orelse)
            if c.type != BOOL:
                raise self.err(e, "`a if cond else b`: cond must be a comparison")
            if a.type != b.type or a.type not in SIZE:
                raise self.err(e, f"both branches must have the same type ({a.type} vs {b.type})")
            w = self.prog.M.f("where")
            ec, ea, eb = c.ev, a.ev, b.ev
            return Expr(a.type, f"({c.glsl} ? {a.glsl} : {b.glsl})",
                        lambda env: _where(w, ec(env), ea(env), eb(env)))
        if isinstance(e, ast.Attribute):
            if _module_prefix(e) and e.attr in ("pi", "PI", "tau"):
                v = math.tau if e.attr == "tau" else math.pi
                return Expr(FLOAT, _fmt(v), lambda env, v=v: v)
            base = self.expr(e.value)
            return self.swizzle(e, base, e.attr)
        if isinstance(e, ast.Call):
            return self.call(e)
        if isinstance(e, (ast.List, ast.Tuple)):
            raise self.err(e, "write vectors as vec2(x, y) / vec3(x, y, z), not lists")
        if isinstance(e, ast.Subscript):
            raise self.err(e, "no indexing; use .x .y .z")
        raise self.err(e, f"{type(e).__name__} is not allowed in a formula")

    def swizzle_idx(self, node, vt, attr):
        if vt not in (VEC2, VEC3):
            raise self.err(node, f".{attr} needs a vector, this is a {vt}")
        if not (1 <= len(attr) <= 3) or any(ch not in SWZ for ch in attr):
            raise self.err(node, f".{attr} is not a swizzle; use letters from x y z (e.g. .x .xz .zy)")
        idx = [SWZ[ch] for ch in attr]
        if max(idx) >= SIZE[vt]:
            raise self.err(node, f".{attr}: a {vt} has no .z")
        return idx

    def swizzle(self, node, base, attr):
        idx = self.swizzle_idx(node, base.type, attr)
        ev = base.ev
        if len(idx) == 1:
            i = idx[0]
            return Expr(FLOAT, f"{base.glsl}.{attr}", lambda env: ev(env).c[i])
        return Expr(VEC_OF[len(idx)], f"{base.glsl}.{attr}", lambda env: Vec([ev(env).c[i] for i in idx]))

    def binop(self, node, op, a, b):
        spec = _BINOPS.get(type(op))
        if spec is None:
            raise self.err(node, "operators: + - * / %  (no ** — use pow(a, b))")
        g, fn = spec
        if a.type not in SIZE or b.type not in SIZE:
            raise self.err(node, f"cannot do arithmetic on a {a.type if a.type not in SIZE else b.type}")
        if a.type != b.type and FLOAT not in (a.type, b.type):
            raise self.err(node, f"{a.type} {g} {b.type}: sizes differ; use swizzles (p.xz) or vec2()/vec3()")
        typ = a.type if a.type != FLOAT else b.type
        ea, eb = a.ev, b.ev
        if g == "%":
            m = self.prog.M.f("mod")
            left = a.glsl if a.type == typ else f"{typ}({a.glsl})"  # mod(float, vec) does not exist
            return Expr(typ, f"mod({left}, {b.glsl})", lambda env: _cw(m, ea(env), eb(env)))
        return Expr(typ, f"({a.glsl} {g} {b.glsl})", lambda env: _cw(fn, ea(env), eb(env)))

    def call(self, e):
        if isinstance(e.func, ast.Attribute) and _module_prefix(e.func):
            if e.func.attr in BUILTINS or e.func.attr in self.prog.funcs:
                e = ast.Call(func=ast.Name(id=e.func.attr, ctx=ast.Load()), args=e.args, keywords=e.keywords,
                             lineno=getattr(e, "lineno", 1), col_offset=getattr(e, "col_offset", 0))
            else:
                raise self.err(e, f"no modules: write `{e.func.attr}(...)` if it exists; every function is "
                                  "built in (sin cos sqrt pow mix noise ...)")
        if isinstance(e.func, ast.Attribute):
            raise self.err(e, f"`.{e.func.attr}(...)` is not a call here: there are no methods; call functions by "
                              "name, e.g. length(v), normalize(v)")
        if not isinstance(e.func, ast.Name):
            raise self.err(e, "call functions by name, e.g. sin(x) or length(v)")
        if e.keywords:
            raise self.err(e, "no keyword arguments; pass arguments in order")
        name = e.func.id
        if name not in BUILTINS and name not in self.prog.funcs:
            if name == "range":
                raise self.err(e, "range() only in `for i in range(N)`")
            known = list(BUILTINS) + list(self.prog.funcs)
            raise self.err(e, f"unknown function {name}{_close(name, known)}")
        args = [self.expr(a) for a in e.args]
        types = [a.type for a in args]
        if any(t == BOOL for t in types):
            raise self.err(e, f"{name}: a comparison is not a value; use `a if cond else b`")
        if name in BUILTINS:
            sig, gname, impl = BUILTINS[name]
            ret = sig(types)
            if ret is None:
                doc = BUILTIN_DOC.get(name, f"{name}(x)")
                raise self.err(e, f"{name}({', '.join(types)}) does not fit: use {doc}")
            evs = [a.ev for a in args]
            M = self.prog.M
            return Expr(ret, f"{gname}({', '.join(a.glsl for a in args)})",
                        lambda env: impl(M, *[x(env) for x in evs]))
        if name in self.prog.funcs:
            inst = self.prog._instance(name, types, self.name)
            run = inst.run
            evs = [a.ev for a in args]
            return Expr(inst.ret, f"f_{name}({', '.join(a.glsl for a in args)})",
                        lambda env: run([x(env) for x in evs], env["\0t"]))
        if name == "range":
            raise self.err(e, "range() only in `for i in range(N)`")
        known = list(BUILTINS) + list(self.prog.funcs)
        raise self.err(e, f"unknown function {name}{_close(name, known)}")


def _names_read(nodes):
    return {n.id for root in nodes for n in ast.walk(root) if isinstance(n, ast.Name) and isinstance(n.ctx, ast.Load)}


def _hoist_consts(consts, funcs):
    """Top-level `NAME = expr` lines: models keep writing them (2026-12 A/B:
    5 of coder-30b's 13 draw_curves tries failed on the old "only def blocks"
    rule). Copy each one, in source order, to the top of every function that
    reads it (directly or through another constant), unless the function
    already has that name as a parameter or assigns it itself. Copies keep
    their line numbers, so errors still point at the line the model wrote."""
    import copy
    by_name = {}
    for c in consts:
        name = c.targets[0].id
        if name in by_name:
            raise SdfError(f"line {c.lineno}: {name} is set twice at the top level; use a new name")
        by_name[name] = c
    for fn in funcs:
        own = {a.arg for a in fn.args.args} | {
            t.id for n in ast.walk(fn) if isinstance(n, (ast.Assign, ast.AugAssign))
            for t in (n.targets if isinstance(n, ast.Assign) else [n.target]) if isinstance(t, ast.Name)}
        need, todo = set(), _names_read(fn.body) & set(by_name)
        while todo:
            name = todo.pop()
            if name in own or name in need:
                continue
            need.add(name)
            todo |= _names_read([by_name[name].value]) & set(by_name)
        if need:
            fn.body[0:0] = [copy.deepcopy(c) for c in consts if c.targets[0].id in need]


def _module_prefix(node):
    """math.x / np.x / numpy.x: a module name the language doesn't have."""
    return isinstance(node.value, ast.Name) and node.value.id in ("math", "np", "numpy")


def _where(w, c, a, b):
    if isinstance(a, Vec):
        return Vec([w(c, x, y) for x, y in zip(a.c, b.c)])
    return w(c, a, b)


def _zero(t):
    return "0.0" if t == FLOAT else f"{t}(0.0)"


def _close(name, options):
    m = difflib.get_close_matches(name, options, n=1, cutoff=0.6)
    return f" — did you mean {m[0]}?" if m else ""


_BINOPS = {
    ast.Add: ("+", lambda a, b: a + b),
    ast.Sub: ("-", lambda a, b: a - b),
    ast.Mult: ("*", lambda a, b: a * b),
    ast.Div: ("/", lambda a, b: a / b),
    ast.Mod: ("%", None),
}
_CMPS = {
    ast.Lt: ("<", lambda a, b: a < b), ast.LtE: ("<=", lambda a, b: a <= b),
    ast.Gt: (">", lambda a, b: a > b), ast.GtE: (">=", lambda a, b: a >= b),
    ast.Eq: ("==", lambda a, b: a == b), ast.NotEq: ("!=", lambda a, b: a != b),
}


def compile(code):  # noqa: A001 - the natural name
    """Program for `code` (raises SdfError with a line + hint)."""
    return Program(code)


# ---------------------------------------------------------------- meshing

def _box(bounds):
    """bounds -> (lo, hi). [hx, hy, hz] = -h..+h around the origin; or
    [[x0, y0, z0], [x1, y1, z1]] = that box (e.g. [[-1, 0, -1], [1, 5, 1]])."""
    num = (int, float)
    if isinstance(bounds, num):
        bounds = [bounds] * 3
    lo = hi = None
    if isinstance(bounds, (list, tuple)) and len(bounds) == 3 and all(isinstance(v, num) for v in bounds):
        lo, hi = [-float(v) for v in bounds], [float(v) for v in bounds]
    elif (isinstance(bounds, (list, tuple)) and len(bounds) == 2
          and all(isinstance(c, (list, tuple)) and len(c) == 3 and all(isinstance(v, num) for v in c) for c in bounds)):
        lo, hi = [float(v) for v in bounds[0]], [float(v) for v in bounds[1]]
    if lo is None or any(not (0.1 <= hi[i] - lo[i] <= 2 * MAX_BOUND) for i in range(3)) \
            or any(abs(v) > 2 * MAX_BOUND for v in lo + hi):
        raise SdfError("bounds must be [hx, hy, hz] (half sizes around the origin) or "
                       "[[x0, y0, z0], [x1, y1, z1]] (a box), each side 0.1.."
                       f"{2 * MAX_BOUND:g} m: the shape is sampled inside it")
    return lo, hi


def sample(prog, bounds, res=None, t=0.0):
    """(values, lo, h, dims): the field on a grid covering the bounds box."""
    np = accel.numpy()
    blo, bhi = _box(bounds)
    res = res or DEFAULT_RES["numpy" if np is not None else "pure"]
    span = max(bhi[i] - blo[i] for i in range(3))
    h = span / res
    lo = [v - h for v in blo]
    dims = [int(math.ceil((bhi[i] - blo[i]) / h)) + 3 for i in range(3)]
    if np is not None:
        xs = [lo[i] + h * np.arange(dims[i]) for i in range(3)]
        X, Y, Z = np.meshgrid(*xs, indexing="ij")
        vol = prog.field(X, Y, Z, t)
        vol = np.broadcast_to(np.asarray(vol, dtype=float), X.shape).copy()
        return vol, lo, h, dims
    vals = [prog.field(lo[0] + i * h, lo[1] + j * h, lo[2] + k * h, t)
            for i in range(dims[0]) for j in range(dims[1]) for k in range(dims[2])]
    return vals, lo, h, dims


def check(code, bounds, res=None):
    """Compile + sample without building: {ok, problems[], warnings[], stats{}}.
    Problems block a build; warnings are worth fixing (holes, clipping)."""
    out = {"ok": False, "problems": [], "warnings": [], "stats": {}}
    try:
        prog = compile(code)
        vol, lo, h, dims = sample(prog, bounds, res)
    except SdfError as e:
        out["problems"].append(str(e))
        return out
    out["problems"], out["warnings"], out["stats"] = _field_report(vol, lo, h, dims)
    out["ok"] = not out["problems"]
    return out


def _field_report(vol, lo, h, dims):
    np = accel.numpy()
    problems, warnings, stats = [], [], {}
    if np is None:
        vals = vol
        bad = sum(1 for v in vals if not math.isfinite(v))
        inside = sum(1 for v in vals if v < 0)
        n = len(vals)
    else:
        bad = int((~np.isfinite(vol)).sum())
        inside = int((vol < 0).sum())
        n = vol.size
    if bad:
        problems.append(f"sdf is NaN/infinite at {100.0 * bad / n:.1f}% of samples "
                        "(sqrt or log of a negative, division by zero?)")
        return problems, warnings, stats
    stats["filled"] = round(inside / n, 3)
    if inside == 0:
        problems.append("the shape is empty inside the bounds: sdf(p) > 0 everywhere. Check the signs "
                        "(< 0 must be inside) and that the shape sits within -bounds..+bounds")
    elif inside == n:
        problems.append("the whole bounds box is inside the shape: sdf(p) < 0 everywhere. Make the "
                        "bounds bigger than the shape, or check the sign")
    if np is not None and not problems:
        g = np.gradient(vol, h)
        mag = np.sqrt(g[0] ** 2 + g[1] ** 2 + g[2] ** 2)
        near = np.abs(vol) < 3 * h
        if near.any():
            lip = float(np.percentile(mag[near], 99))
            stats["lipschitz"] = round(lip, 2)
            if lip > 8:
                warnings.append(f"the distance jumps near the surface (~{lip:.0f}x too steep): a placeholder like "
                                "1000.0, or `a if cond else b` choosing between unrelated values. Combine real "
                                "distances with min / max / smin instead; the live shader would show holes")
            elif lip > 1.5:
                warnings.append(f"distance overestimates by ~{lip:.1f}x near the surface (twist/bend/"
                                f"scaling): the live shader would show holes. Multiply the result by "
                                f"{1.0 / lip:.2f}, or twist/bend less")
        faces = {"-x": vol[1], "+x": vol[-2], "-y": vol[:, 1], "+y": vol[:, -2],
                 "-z": vol[:, :, 1], "+z": vol[:, :, -2]}
        clipped = [k for k, v in faces.items() if (v < 0).any()]
        if clipped:
            warnings.append("the shape is cut off by the bounds on " + ", ".join(clipped)
                            + ": make those bounds bigger (or the shape smaller)")
        pieces = _pieces(vol, lo, h)
        if pieces is not None:
            stats["pieces"] = len(pieces)
            if len(pieces) > 1:
                warnings.append(_pieces_warning(pieces))
    return problems, warnings, stats


def _pieces(vol, lo, h):
    """Solid pieces of the sampled shape, largest first: [{cells, lo, hi}]
    in formula coordinates. None without scipy (the runner has it)."""
    try:
        from scipy import ndimage
    except ImportError:  # pragma: no cover - depends on the image
        return None
    np = accel.numpy()
    lab, n = ndimage.label(vol < 0)
    if n == 0:
        return []
    counts = np.bincount(lab.ravel())[1:]
    keep = 4  # only sampling noise is smaller; a 0.2%-of-largest cut hid real floating bits (2026-11-30 probe)
    out = []
    for i, sl in enumerate(ndimage.find_objects(lab)):
        if counts[i] < keep:
            continue
        out.append({"cells": int(counts[i]),
                    "lo": [round(lo[k] + sl[k].start * h, 2) for k in range(3)],
                    "hi": [round(lo[k] + (sl[k].stop - 1) * h, 2) for k in range(3)]})
    return sorted(out, key=lambda q: -q["cells"])


def _gap(a, b):
    """Gap (m) between two boxes along the axis where they are apart most, and where."""
    best, where = 0.0, "touching the main piece's box"
    for k, axis in enumerate("xyz"):
        if a["lo"][k] > b["hi"][k] and a["lo"][k] - b["hi"][k] > best:
            best, where = a["lo"][k] - b["hi"][k], {"x": "beside (+x of)", "y": "above", "z": "in front of"}[axis]
        if b["lo"][k] > a["hi"][k] and b["lo"][k] - a["hi"][k] > best:
            best, where = b["lo"][k] - a["hi"][k], {"x": "beside (-x of)", "y": "below", "z": "behind"}[axis]
    return best, where


def _pieces_warning(pieces):
    main = pieces[0]
    lines = [f"{len(pieces)} separate pieces that do not touch (the main piece spans y "
             f"{main['lo'][1]}..{main['hi'][1]}): every part must overlap or touch another"]
    for i, q in enumerate(pieces[1:5], start=2):
        gap, where = _gap(q, main)
        c = [round((q["lo"][k] + q["hi"][k]) / 2, 2) for k in range(3)]
        lines.append(f"piece {i} around ({c[0]}, {c[1]}, {c[2]}), y {q['lo'][1]}..{q['hi'][1]}, floats "
                     + (f"{gap:.2f} m {where} the main piece: move it {gap:.2f} m closer so it touches, or "
                        f"join it with smin(a, b, k) with k above {2 * gap + 0.05:.2f}"
                        if gap > 0 else "inside a gap of the main piece: move it so it touches"))
    return "; ".join(lines)


def mesh(code, bounds, res=None, budget=4000, t=0.0, prog=None):
    """(vertices, faces, face_rgb or None, info) of the zero surface."""
    from worldgen import blob as Bm  # meshers live with the blob modeller
    prog = prog or compile(code)
    blo, bhi = _box(bounds)
    vol, lo, h, dims = sample(prog, [blo, bhi], res, t)
    problems, warnings, stats = _field_report(vol, lo, h, dims)
    if problems:
        raise SdfError(problems[0])
    np = accel.numpy()
    mc = accel.marching_cubes()
    if np is not None and mc is not None:
        v, f, _, _ = mc(vol, 0.0, spacing=(h, h, h))
        verts = (v + np.array(lo)).tolist()
        faces = f.tolist()
    else:
        flat = vol.ravel().tolist() if np is not None else vol
        verts, faces = Bm.surface_nets(flat, dims, lo, h)
    if not faces:
        raise SdfError("no surface found: the shape is thinner than one sample cell; make it thicker or the bounds smaller")
    span = max(bhi[i] - blo[i] for i in range(3))
    v0, f0, cell = verts, faces, h
    while len(faces) > budget and cell < span / 4:
        cell *= 1.15
        v2, f2 = Bm.cluster(v0, f0, cell)
        if f2:
            verts, faces = v2, f2
    cols = None
    if prog.color_inst:
        if np is not None:
            V = np.asarray(verts)
            F = np.asarray(faces)
            c = V[F].mean(axis=1)
            rgb = prog.color(c[:, 0], c[:, 1], c[:, 2], t)
            rgb = [np.broadcast_to(np.asarray(x, dtype=float), (len(F),)) for x in rgb]
            cols = list(zip(*[np.clip(x, 0, 1).tolist() for x in rgb]))
        else:
            cols = []
            for a, bb, c in faces:
                m = [(verts[a][i] + verts[bb][i] + verts[c][i]) / 3 for i in range(3)]
                cols.append(tuple(min(1, max(0, x)) for x in prog.color(*m, t)))
    info = dict(stats, warnings=warnings, triangles=len(faces), cell=round(h, 4))
    return verts, faces, cols, info


def _hex(rgb):
    return "#%02x%02x%02x" % tuple(int(round(255 * min(1.0, max(0.0, c)))) for c in rgb)


def parts(code, bounds, pid="body", render="mesh", budget=4000, color="#b0b8c8", res=None, ground=True):
    """Asset parts for an SDF formula.
    render="mesh":   one low-poly mesh part (its own collider).
    render="shader": the live raymarched `sdf` part + the mesh, hidden, as its collider.
    render="both":   both visible (compare them side by side)."""
    if render not in ("mesh", "shader", "both"):
        raise SdfError('render must be "mesh", "shader" or "both"')
    prog = compile(code)
    lo, hi = _box(bounds)
    verts, faces, cols, info = mesh(code, [lo, hi], res, budget, prog=prog)
    dy = -min(v[1] for v in verts) if ground else 0.0
    verts = [[round(v[0], 3), round(v[1] + dy, 3), round(v[2], 3)] for v in verts]
    face_colors = [_hex(c) for c in cols] if cols else None
    m = S.mesh(pid, verts, faces, face_colors=face_colors, color=None if face_colors else color, at=[0, 0, 0],
               visible=False if render == "shader" else None)
    out = [m]
    if render in ("shader", "both"):
        lip = info.get("lipschitz", 1.0)
        c = [(lo[i] + hi[i]) / 2 for i in range(3)]
        sp = {"id": pid + "_fx", "shape": "sdf",
              "size": [round(hi[i] - lo[i], 3) for i in range(3)], "glsl": prog.shader(c),
              "step": round(max(0.1, min(1.0, 1.0 / max(lip, 1.0)) * 0.95), 3),  # spec.js: 0.05..1
              "collider": False, "mesh": pid, "at": [round(c[0], 3), round(c[1] + dy, 3), round(c[2], 3)]}
        if not prog.color_inst:
            sp["color"] = color
        out.append(sp)
    for w in info.get("warnings", []):
        print("sdf warning:", w)
    return out


# ---------------------------------------------------------------- cli

def main(argv):
    """python3 sdf.py FILE.sdf HX HY HZ   -> check report + mesh stats."""
    import json
    import sys
    import time
    if len(argv) != 5:
        print(main.__doc__)
        return 2
    code = open(argv[1]).read()
    b = [float(x) for x in argv[2:5]]
    t0 = time.time()
    rep = check(code, b)
    print(json.dumps(rep, indent=1))
    if rep["ok"]:
        v, f, c, info = mesh(code, b)
        print(f"mesh: {len(v)} vertices, {len(f)} triangles in {time.time() - t0:.2f} s ({accel.mode()})")
    sys.stdout.flush()
    return 0


if __name__ == "__main__":
    import sys
    sys.exit(main(sys.argv))
