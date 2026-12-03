"""Tests for worldgen.sdf: the SDF formula language (one distance function
compiled to numpy for meshing and to GLSL for live raymarching).

Checks the compiler's numbers, its LLM-readable errors, the field report
(empty / full / NaN / clipped / overestimating), meshing on both paths, and,
with node on PATH, that every part it emits passes the world's real
validator (stacks/world/public/spec.js), GLSL whitelist included.
"""
import json
import math
import os
import shutil
import subprocess
import sys

import pytest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.abspath(os.path.join(HERE, "..", "..", ".."))
TOOLKIT = os.path.join(ROOT, "stacks", "hermes", "skills", "homelab", "world-builder", "scripts")
sys.path.insert(0, TOOLKIT)

from worldgen import accel  # noqa: E402
from worldgen import sdf as F  # noqa: E402
from worldgen import spec as S  # noqa: E402

HAVE_NUMPY = accel._np is not None

BALL = """
def sdf(p):
    return sdSphere(p - vec3(0.0, 1.0, 0.0), 1.0)
"""


@pytest.fixture(params=["accelerated", "pure"])
def mode(request, monkeypatch):
    if request.param == "accelerated" and not HAVE_NUMPY:
        pytest.skip("numpy not installed")
    monkeypatch.setattr(accel, "FORCE_PURE", request.param == "pure")
    return request.param


def val(code, x, y, z, t=0.0):
    return float(F.compile(code).field(x, y, z, t))


# ---------------------------------------------------------------- numbers

def test_primitives_measure_distance():
    assert val(BALL, 0, 1, 0) == pytest.approx(-1.0)
    assert val(BALL, 3, 1, 0) == pytest.approx(2.0)
    box = "def sdf(p):\n    return sdBox(p, vec3(1.0, 2.0, 0.5))\n"
    assert val(box, 0, 0, 0) == pytest.approx(-0.5)
    assert val(box, 2, 0, 0) == pytest.approx(1.0)
    assert val(box, 2, 3, 0) == pytest.approx(math.sqrt(2))
    torus = "def sdf(p):\n    return sdTorus(p, 2.0, 0.5)\n"
    assert val(torus, 2, 0, 0) == pytest.approx(-0.5)
    assert val(torus, 0, 0, 0) == pytest.approx(1.5)
    cyl = "def sdf(p):\n    return sdCylinder(p, 1.0, 0.5)\n"
    assert val(cyl, 0, 0, 0) == pytest.approx(-0.5)
    assert val(cyl, 0, 2, 0) == pytest.approx(1.0)
    cap = "def sdf(p):\n    return sdCapsule(p, vec3(0.0), vec3(0.0, 2.0, 0.0), 0.25)\n"
    assert val(cap, 1, 1, 0) == pytest.approx(0.75)


def test_operators_and_space_moves():
    k = """
def sdf(p):
    a = sdSphere(p, 1.0)
    b = sdSphere(p - vec3(1.5, 0.0, 0.0), 1.0)
    return smin(a, b, 0.5)
"""
    # midway both spheres are 0.25 deep; the smooth blend digs deeper than the hard union
    assert val(k, 0.75, 0, 0) < -0.25 - 0.01
    rot = "def sdf(p):\n    q = rotateY(p, 1.5707963)\n    return q.x\n"
    assert val(rot, 0, 0, 1) == pytest.approx(1.0, abs=1e-6)
    rep = "def sdf(p):\n    return sdSphere(repeat(p, 4.0), 1.0)\n"
    assert val(rep, 8, 0, 0) == pytest.approx(-1.0)
    assert val(rep, 2, 0, 0) == pytest.approx(1.0)


def test_statements_swizzles_loops_choices():
    code = """
def bump(x):
    return x * 2.0

def sdf(p):
    q = p
    q.xz = q.zx
    s = 0.0
    for i in range(4):
        s += i
    w = 1.0 if q.x > 0.0 else -1.0
    return bump(s) + w + 7.0 % 3.0 + q.x * 0.0 + t
"""
    assert val(code, 0, 0, 5) == pytest.approx(12 + 1 + 1)
    assert val(code, 0, 0, -5) == pytest.approx(12 - 1 + 1)
    assert val(code, 0, 0, 5, t=2.0) == pytest.approx(16)


def test_noise_is_bounded_and_deterministic():
    code = "def sdf(p):\n    return noise(p * 3.7)\n"
    vs = [val(code, x * 0.31, x * 0.17, x * 0.53) for x in range(40)]
    assert all(-1.0 <= v <= 1.0 for v in vs)
    assert len({round(v, 6) for v in vs}) > 30
    assert vs == [val(code, x * 0.31, x * 0.17, x * 0.53) for x in range(40)]


def test_numpy_and_pure_paths_agree(monkeypatch):
    if not HAVE_NUMPY:
        pytest.skip("numpy not installed")
    import numpy as np
    code = """
def sdf(p):
    q = twist(p, 0.7)
    return smin(sdRoundBox(q, vec3(0.5, 1.0, 0.4), 0.1), sdTorus(p, 1.0, 0.2), 0.3) + 0.1 * fbm(p)
"""
    pts = [(0.3, 0.2, -0.1), (1.0, 0.0, 0.0), (-0.4, 0.9, 0.7)]
    arr = F.compile(code).field(*[np.array(c) for c in zip(*pts)])
    monkeypatch.setattr(accel, "FORCE_PURE", True)
    pure = [F.compile(code).field(*p) for p in pts]
    assert np.allclose(arr, pure)


# ---------------------------------------------------------------- errors an LLM can act on

@pytest.mark.parametrize("code, needle", [
    ("def shape(p):\n    return 1.0\n", "def sdf(p):"),
    ("def sdf(p):\n    return sdBoxx(p, vec3(1.0))\n", "did you mean sdBox"),
    ("def sdf(p):\n    while True:\n        x = 1.0\n    return 1.0\n", "no while"),
    ("def sdf(p):\n    if p.x > 0.0:\n        x = 1.0\n    return 1.0\n", "if cond else"),
    ("import math\ndef sdf(p):\n    return 1.0\n", "no imports"),
    ("def f(x):\n    return f(x)\ndef sdf(p):\n    return f(1.0)\n", "recursion"),
    ("def sdf(p):\n    return d\n", "used before it is assigned"),
    ("def sdf(p):\n    for i in range(100):\n        x = 1.0\n    return 1.0\n", "1 to 16"),
    ("def sdf(p):\n    return p\n", "must return a float"),
    ("def sdf(p):\n    return p.xy + p\n", "sizes differ"),
    ("def sdf(p):\n    return sdBox(p, [1, 1, 1])\n", "vec3(x, y, z)"),
    ("def sdf(p):\n    return p.w\n", "not a swizzle"),
    ("def sdf(p):\n    return clamp(p, 0.0)\n", "clamp(x, lo, hi)"),
    ("def sdf(p):\n    return open('x')\n", "unknown function open"),
    ("def sdf(p):\n    return p.__class__\n", "not a swizzle"),
    ("def sdf(p)\n    return 1.0\n", "syntax error"),
    ("def sdf(p):\n    x = 1.0\n    x = p\n    return 1.0\n", "use a new name"),
    ("def sdBox(p):\n    return 1.0\ndef sdf(p):\n    return 1.0\n", "built-in"),
    ("for k in range(3):\n    k = 1.0\ndef sdf(p):\n    return 1.0\n", "top level"),
    ("x = 1.0\nx = 2.0\ndef sdf(p):\n    return x\n", "set twice"),
    ("def sdf(p):\n    return helper(p)\ndef helper(p):\n    return 1.0\n", "before they are used"),
])
def test_errors_name_the_line_and_the_fix(code, needle):
    with pytest.raises(F.SdfError) as e:
        F.compile(code)
    assert needle in str(e.value), str(e.value)


def test_top_level_constants_are_copied_into_the_functions_that_read_them():
    code = ("R = 1.5\nPAD = R * 0.5 + 0.25\n"
            "def grow(d):\n    return d - PAD\n"
            "def sdf(p):\n    return grow(length(p) - R)\n"
            "def color(p):\n    R = 0.2\n    return vec3(R)\n")
    # grow reads PAD, which reads R: both copied; color sets its own R
    assert val(code, 3, 0, 0) == pytest.approx(3 - 1.5 - 1.0)
    prog = F.compile(code)
    assert "v_PAD" in prog.glsl and prog.color(0.0, 0.0, 0.0) is not None
    with pytest.raises(F.SdfError) as e:  # an error inside a copy names the line the model wrote
        F.compile("\n\nK = nosuch(2.0)\ndef sdf(p):\n    return length(p) - K\n")
    assert "line 3" in str(e.value) and "nosuch" in str(e.value), str(e.value)
    with pytest.raises(F.SdfError) as e:  # a constant is still not a way to set the time
        F.compile("t = 1.0\ndef sdf(p):\n    return length(p) - t\n")
    assert "`t` is reserved" in str(e.value)


def test_field_report_catches_empty_full_nan_and_clipping():
    empty = F.check("def sdf(p):\n    return sdSphere(p - vec3(9.0, 9.0, 9.0), 0.5)\n", [2, 2, 2], res=16)
    assert not empty["ok"] and "empty" in empty["problems"][0]
    full = F.check("def sdf(p):\n    return sdSphere(p, 50.0)\n", [2, 2, 2], res=16)
    assert not full["ok"] and "inside the shape" in full["problems"][0]
    nan = F.check("def sdf(p):\n    return 0.0 / (p.x - p.x)\n", [1, 1, 1], res=8)
    assert not nan["ok"] and "NaN" in nan["problems"][0]
    if HAVE_NUMPY:
        clipped = F.check("def sdf(p):\n    return sdSphere(p, 1.5)\n", [1, 1, 1], res=16)
        assert clipped["ok"] and any("cut off" in w for w in clipped["warnings"])
        steep = F.check("def sdf(p):\n    return sdBox(twist(p, 6.0), vec3(0.8, 1.0, 0.2))\n", [1.2, 1.2, 1.2], res=40)
        assert any("overestimates" in w for w in steep["warnings"]), steep


def test_bounds_forms_and_limits():
    assert F._box([1, 2, 3]) == ([-1, -2, -3], [1, 2, 3])
    assert F._box([[-1, 0, -1], [1, 5, 1]]) == ([-1, 0, -1], [1, 5, 1])
    for bad in ([0, 1, 1], [100, 1, 1], "big", [[0, 0, 0], [0, 1, 1]]):
        with pytest.raises(F.SdfError):
            F._box(bad)


# ---------------------------------------------------------------- meshing + parts

def test_mesh_both_paths(mode):
    v, f, c, info = F.mesh(BALL, [[-1.2, -0.2, -1.2], [1.2, 2.2, 1.2]], res=20 if mode == "pure" else 40, budget=800)
    assert 50 < len(f) <= 800 and c is None
    ys = [p[1] for p in v]
    assert min(ys) == pytest.approx(0.0, abs=0.15) and max(ys) == pytest.approx(2.0, abs=0.15)


def test_parts_mesh_and_shader_modes():
    code = BALL + "\ndef color(p):\n    return vec3(1.0, 0.5, 0.0)\n"
    (m,) = F.parts(code, [[-1.2, -0.2, -1.2], [1.2, 2.2, 1.2]], res=24, budget=600)
    assert m["shape"] == "mesh" and set(m["face_colors"]) == {"#ff8000"}
    assert min(v[1] for v in m["vertices"]) == pytest.approx(0.0, abs=1e-6)
    m, fx = F.parts(code, [[-1.2, -0.2, -1.2], [1.2, 2.2, 1.2]], render="shader", res=24, budget=600)
    assert m["visible"] is False and "collider" not in m
    assert fx["shape"] == "sdf" and fx["collider"] is False and fx["mesh"] == m["id"]
    assert fx["size"] == [2.4, 2.4, 2.4]
    # the box centre moved to the origin: sdfMain is offset by it
    assert "f_sdf((p + vec3(0.0, 1.0, 0.0)))" in fx["glsl"]
    assert "colorMain" in fx["glsl"] and "color" not in fx
    assert 0.5 < fx["step"] <= 0.95


def test_glsl_is_plain_and_prefixed():
    g = F.compile("""
def sdf(p):
    s = 0.0
    for i in range(3):
        s += sdSphere(p - vec3(i, 0.0, 0.0), 0.4)
    return s % 2.0
""").glsl
    assert "for (int _i0 = 0; _i0 < 3; _i0++) {" in g
    assert "float sdfMain(vec3 p)" in g and "mod(" in g
    for bad in ("#", "uniform", "while", "texture", "gl_", "discard"):
        assert bad not in g


# ---------------------------------------------------------------- the world's validator

VALIDATE_JS = """
import { validateSpec, resolveSpec, sdfGlslErrors } from '%s';
import fs from 'node:fs';
const lm = { plaza: { at: [0, 0], radius: 3, kind: 'plaza' } };
const out = {};
for (const f of process.argv.slice(2)) {
  const spec = JSON.parse(fs.readFileSync(f, 'utf8'));
  const errs = validateSpec(spec, lm);
  out[spec.name] = errs.length ? errs : resolveSpec(spec, lm, { geometry: false }).stats;
}
console.log(JSON.stringify(out));
"""

FORMULAS = {
    "f_plain": ([1.2, 1.2, 1.2], "def sdf(p):\n    return sdOctahedron(p, 1.0)\n"),
    "f_loop": ([[-1.6, 0.0, -1.6], [1.6, 3.2, 1.6]], """
def sdf(p):
    q = p - vec3(0.0, 1.5, 0.0)
    d = sdBox(q, vec3(1.5))
    s = 1.0
    for i in range(2):
        a = mod(q * s / 1.5, 2.0) - 1.0
        s *= 3.0
        r = abs(1.0 - 3.0 * abs(a))
        d = max(d, (min(max(r.x, r.y), min(max(r.y, r.z), max(r.z, r.x))) - 1.0) * 1.5 / s)
    return d
"""),
    "f_anim": ([[-1.6, 0.0, -1.6], [1.6, 3.2, 1.6]], """
def sdf(p):
    q = rotateX(p - vec3(0.0, 1.6, 0.0), 1.0 + 0.2 * sin(t))
    return sdTorus(q, 1.1, 0.2 + 0.04 * sin(atan(q.z, q.x) * 5.0 + t)) if t >= 0.0 else 1.0

def color(p):
    return mix(vec3(0.9, 0.3, 0.2), vec3(1.0, 0.8, 0.3), smoothstep(0.0, 3.0, p.y))
"""),
}


@pytest.mark.skipif(shutil.which("node") is None, reason="node not installed")
def test_sdf_parts_pass_the_world_validator(tmp_path):
    files = []
    for name, (bounds, code) in FORMULAS.items():
        a = S.asset(name, F.parts(code, bounds, render="shader", res=32, budget=1500), near="plaza")
        assert not S.check(a), S.check(a)
        files.append(S.write(a, out=str(tmp_path), quiet=True))
    script = tmp_path / "v.mjs"
    spec_js = "file:///" + os.path.join(ROOT, "stacks", "world", "public", "spec.js").replace("\\", "/").lstrip("/")
    script.write_text(VALIDATE_JS % spec_js, encoding="utf-8")
    p = subprocess.run(["node", str(script), *files], capture_output=True, text=True, timeout=120)
    assert p.returncode == 0, p.stderr
    res = json.loads(p.stdout)
    assert not {n: r for n, r in res.items() if isinstance(r, list)}, res
    for name, stats in res.items():
        spec = json.load(open(os.path.join(tmp_path, f"{name}.spec.json"), encoding="utf-8"))
        assert S.estimate(spec)["triangles"] == stats["triangles"], name


def test_separate_pieces_are_reported_with_where_they_float():
    pytest.importorskip("scipy")
    if not HAVE_NUMPY:
        pytest.skip("numpy not installed")
    code = """
def sdf(p):
    body = sdBox(p - vec3(0.0, 1.0, 0.0), vec3(0.5, 1.0, 0.5))
    top = sdSphere(p - vec3(0.0, 3.0, 0.0), 0.5)
    return min(body, top)
"""
    rep = F.check(code, [[-1, -0.2, -1], [1, 3.8, 1]], res=48)
    assert rep["ok"] and rep["stats"]["pieces"] == 2
    w = [x for x in rep["warnings"] if "separate pieces" in x][0]
    assert "piece 2 around (0.0, 3.0" in w and "m above the main piece" in w and "k above 1." in w, w
    joined = F.check(code.replace("min(body, top)", "smin(body, top, 1.2)"), [[-1, -0.2, -1], [1, 3.8, 1]], res=48)
    assert joined["stats"]["pieces"] == 1 and not any("separate" in x for x in joined["warnings"])
