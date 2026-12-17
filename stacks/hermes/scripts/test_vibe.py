"""Tests for worldgen.vibe: the model's curve(i, s) / radius(i, s) / color(i, s)
functions -> mechanical checks, a fit over the animation, coarse stand-in
meshes and the animated `flow` part (docs/world.md "Vibe mode").

With node on PATH, every asset it emits must pass the world's real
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

np = pytest.importorskip("numpy")

from worldgen import spec as S  # noqa: E402
from worldgen import vibe as V  # noqa: E402

# Test fixtures only (abstract maths, not shapes for the agent to copy).
GOOD = """
def curve(i, s):
    a = 6.0 * s + 0.7 * t + i
    return vec3(sin(a) + 0.3 * sin(17.0 * s + i), 2.0 * sin(11.0 * s + 0.5 * i) + s, cos(13.0 * s + 0.4 * t + i))

def radius(i, s):
    w = 0.6 * sin(17.0 * s - 1.1 * t + i) + sin(31.0 * s + 2.0 * i) + 0.5 * sin(47.0 * s + i * i)
    return 0.06 + 0.03 * w + 0.04 * noise(vec3(s * 9.0, i, 0.3 * t)) + 0.03

def color(i, s):
    return mix(vec3(0.1, 0.3, 0.8), vec3(0.9, 0.5, 0.2), s)
"""

STILL_COIL = """
def curve(i, s):
    return vec3(cos(12.0 * s + i), s * 8.0, sin(12.0 * s + i))

def radius(i, s):
    return 0.1
"""


def test_good_functions_pass_without_warnings():
    r = V.check(GOOD, 4)
    assert r["ok"] and r["warnings"] == [], r
    st = r["stats"]
    assert st["wobble_turns"] >= V.MIN_WOBBLE_TURNS and st["moves_per_s"] > V.MIN_MOTION


def test_the_plain_still_coil_gets_every_warning_it_earns():
    r = V.check(STILL_COIL, 3)
    w = "\n".join(r["warnings"])
    assert r["ok"]
    for needle in ("only climbs", "barely changes", "do not move with time", "does not change with time"):
        assert needle in w, needle


@pytest.mark.parametrize("code, strands, needle", [
    ("def curve(i, s):\n    return vec3(s)\n", 2, "def radius(i, s):"),
    ("def curve(i, s):\n    return s\ndef radius(i, s):\n    return 0.1\n", 2, "must return a vec3"),
    ("def curve(i, s):\n    return vec3(1.0 / (s - s))\ndef radius(i, s):\n    return 0.1\n", 2, "not a finite number"),
    ("def curve(i, s):\n    return vec3(1.0)\ndef radius(i, s):\n    return 0.1\n", 2, "single point"),
    ("def curve(i, s):\n    return vec3(s)\ndef radius(i, s):\n    return 0.1 - s\n", 2, "must not go below 0"),
    ("def curve(i, s):\n    t = s\n    return vec3(t)\ndef radius(i, s):\n    return 0.1\n", 2, "reserved"),
    (GOOD, 0, "strands must be"),
    (GOOD, 17, "strands must be"),
])
def test_problems_block_with_a_fix_it_message(code, strands, needle):
    r = V.check(code, strands)
    assert not r["ok"] and needle in r["problems"][0], r


def test_zero_at_a_tip_is_fine():
    code = "def curve(i, s):\n    return vec3(sin(5.0 * s + i), s, cos(3.0 * s))\n" \
           "def radius(i, s):\n    return 0.2 * pow(sin(pi * s), 1.5)\n"
    assert V.check(code, 2)["ok"]


def test_jumps_and_identical_strands_are_warned():
    code = "def curve(i, s):\n    return vec3(fract(s * 3.0) * 5.0, sin(4.0 * s), cos(2.0 * s))\n" \
           "def radius(i, s):\n    return 0.1\n"
    w = "\n".join(V.check(code, 3)["warnings"])
    assert "jumps" in w and "identical" in w


def test_parts_fit_the_whole_animation_into_the_box():
    ps = V.parts(GOOD, 4)
    flow = ps[-1]
    assert [p["shape"] for p in ps] == ["mesh"] * 4 + ["flow"]
    assert all(p["visible"] is False for p in ps[:4]) and flow["meshes"] == [p["id"] for p in ps[:4]]
    assert max(flow["size"]) <= V.FIT + 0.05 and flow["at"][1] - flow["size"][1] / 2 >= -0.05
    prog = V.Program(GOOD)
    scale, off, rk = V.fit(prog, 4)
    for t in (0.0, 2.3, 7.7):  # inside the box (with a little slack) at times the fit never sampled
        P, R, _ = V.sample(prog, 4, 200, t)
        P = (P - off) * scale
        assert P[..., 1].min() > -0.5 and np.ptp(P.reshape(-1, 3), axis=0).max() < V.FIT * 1.1
    assert len(flow["frame"]) == 4 * flow["samples"] * 3
    n = np.array(flow["frame"]).reshape(-1, 3)
    assert np.allclose(np.linalg.norm(n, axis=1), 1.0, atol=0.01)


def test_budget_and_validator_shape():
    a = S.asset("vibe_t", V.parts(GOOD, 8), near="plaza")
    e = S.estimate(a)
    assert e["triangles"] <= S.LIMITS["triangles"] and not S.check(a), (e, S.check(a))
    assert e["colliders"] == 8


def test_density_scales_thickness_only():
    prog = V.Program(GOOD)
    thin = V.parts(GOOD, 4, density=0.0)
    fat = V.parts(GOOD, 4, density=1.0)
    r = lambda ps: max(abs(c) for p in ps[:4] for v in p["vertices"] for c in v)  # noqa: E731
    assert thin[-1]["glsl"] != fat[-1]["glsl"] and r(thin) <= V.FIT * 1.01 and r(fat) <= V.FIT * 1.01
    sc0, off0, rk0 = V.fit(prog, 4, density=0.0)
    sc1, off1, rk1 = V.fit(prog, 4, density=1.0)
    assert rk1 > 4 * rk0
    fills = []
    for sc, off, rk in ((sc0, off0, rk0), (sc1, off1, rk1)):
        P, R, _ = V.sample(prog, 4, 120)
        fills.append(V.fill((P - off) * sc, np.maximum(R, 0) * rk * sc))
    assert fills[0] == pytest.approx(V.density_fill(0.0), rel=0.35)
    assert fills[1] > 10 * fills[0]


def test_static_mode_gives_visible_meshes_only():
    ps = V.parts(GOOD, 2, animate=False)
    assert [p["shape"] for p in ps] == ["mesh", "mesh"] and all("visible" not in p for p in ps)


def test_glsl_bakes_the_fit():
    prog = V.Program(GOOD)
    g = prog.glsl(2.5, [0.1, -0.2, 0.0], 1.5)
    assert "vec3 curveMain(float v_i, float v_s)" in g and "* 2.5; }" in g
    assert "* 3.75, 0.015)" in g and "vec3 colorMain(float v_i, float v_s)" in g
    assert "uTime" in g and "__" not in g


def test_shader_formula_matches_numpy():
    """The client's curveMain/radiusMain = the meshed positions (same maths)."""
    prog = V.Program(GOOD)
    scale, off, rk = V.fit(prog, 3)
    P, R, _ = V.sample(prog, 3, 50, 1.7)
    I, Sv = np.meshgrid(np.arange(3.0), np.linspace(0, 1, 50), indexing="ij")
    P2 = prog.eval("curve", I, Sv, 1.7)
    assert np.allclose(P, P2)
    assert math.isfinite(scale) and scale > 0 and rk == 1.0


VALIDATE_JS = """
import { validateSpec, resolveSpec } from '%s';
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


@pytest.mark.skipif(shutil.which("node") is None, reason="node not installed")
def test_vibe_assets_pass_the_world_validator(tmp_path):
    files = []
    for name, (code, n, dens) in {"v_good": (GOOD, 6, None), "v_dense": (GOOD, 3, 0.9),
                                  "v_plain": (STILL_COIL, 2, 0.2)}.items():
        a = S.asset(name, V.parts(code, n, density=dens), near="plaza")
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


# ---------------------------------------------------------------- 2026-12-02 trace fixes

IF_BLOCKS = """
def curve(i, s):
    if i == 0:
        return vec3(s, 0.0, s)
    else:
        return vec3(0.0, s, 0.0)

def radius(i, s):
    return 0.1
"""


def test_if_blocks_name_themselves_not_a_missing_return():
    """Hermes wrote if/elif blocks and got "line 1: must end with return"
    four times, then gave up: the error must name the real problem."""
    r = V.check(IF_BLOCKS, 2)
    assert not r["ok"], r
    msg = r["problems"][0]
    assert "line 3 (curve)" in msg and "`if` blocks are not allowed" in msg and "a if cond else b" in msg, msg


PLAIN_LOOP = """
def curve(i, s):
    w = s * 4.0
    return vec3(2.0 * sin(0.5 * w + 0.5 * i), 0.5 * sin(0.3 * w + 0.2 * i), 2.0 * cos(0.4 * w + 0.3 * i))

def radius(i, s):
    return 0.3 + 0.2 * sin(s * pi)
"""

COIL = """
def curve(i, s):
    return vec3(cos(12.0 * s + i), 4.0 * s, sin(12.0 * s + i))

def radius(i, s):
    return 0.1
"""


def test_plain_paths_are_told_to_wave_with_numbers():
    r = V.check(PLAIN_LOOP, 3)
    w = " | ".join(r["warnings"])
    assert "the paths barely wave" in w and "x turns back" in w, w
    assert sum(r["stats"]["reversals"]) < V.MIN_REVERSALS


def test_a_coil_is_told_it_bends_evenly():
    r = V.check(COIL, 3)
    w = " | ".join(r["warnings"])
    assert "bend evenly everywhere" in w and r["stats"]["bend_variety"] < V.MIN_BEND_VARIETY, w


def test_good_functions_get_a_meter_line_and_no_waviness_warning():
    r = V.check(GOOD, 4)
    line = V.meter(r["stats"])
    assert line.startswith("shape meter: waves x ") and "bending variety" in line and "sway" in line, line
    assert not [w for w in r["warnings"] if "wave" in w or "bend" in w], r["warnings"]


# ---------------------------------------------------------------- meaning numbers

MEANING_CODE = """
# MEANING: test fixture
def curve(i, s):
    p = vec3(0.0, 0.0, 0.0)
    for k in range(4):
        p += vec3(meaning(k) * sin((k + 2.0) * 6.0 * s + i), meaning(k + 4.0) * cos((k + 3.0) * 5.0 * s),
                  sin((k + 1.0) * 7.0 * s + 0.5 * t))
    return p + vec3(0.0, mood_rise * s, 0.0)

def radius(i, s):
    return 0.05 + 0.03 * (1.0 + mood_energy) * (1.0 + sin(23.0 * s - t + i))
"""


@pytest.fixture
def meaning():
    yield V.F.set_meaning
    V.F.set_meaning()  # back to neutral for the other tests


def test_meaning_numbers_compile_to_their_values(meaning):
    fp = [round(-1.0 + k / 8.0, 3) for k in range(16)]
    meaning({"energy": 0.5, "rise": -0.25}, fp)
    prog = V.Program(MEANING_CODE)
    I, Sv = np.meshgrid(np.arange(2.0), np.linspace(0, 1, 9), indexing="ij")
    R = prog.eval("radius", I, Sv, 0.0)[..., 0]
    assert np.allclose(R, 0.05 + 0.03 * 1.5 * (1.0 + np.sin(23.0 * Sv + I)))
    glsl = prog.glsl(1.0, [0.0, 0.0, 0.0], 1.0)
    assert "(0.5)" in glsl and "(-0.25)" in glsl and "f_meaning" in glsl
    # meaning(k) picks round(k) mod 16, also for negative and large k
    probe = V.Program("def curve(i, s):\n    return vec3(meaning(s * 20.0 - 3.0), 0.0, s)\n"
                      "def radius(i, s):\n    return 0.1\n")
    S_ = np.array([[0.0, 0.15, 0.5, 0.95]])
    got = probe.eval("curve", np.zeros_like(S_), S_, 0.0)[0, :, 0]
    want = [fp[int(np.floor(x * 20.0 - 3.0 + 0.5)) % 16] for x in S_[0]]
    assert np.allclose(got, want), (got, want)


def test_meaning_defaults_to_zero_and_cannot_be_assigned():
    prog = V.Program(MEANING_CODE)
    assert "f_meaning" in prog.glsl(1.0, [0.0, 0.0, 0.0], 1.0)
    bad = "def curve(i, s):\n    mood_energy = 1.0\n    return vec3(s)\ndef radius(i, s):\n    return 0.1\n"
    r = V.check(bad, 1)
    assert not r["ok"] and "meaning number" in r["problems"][0], r
    r = V.check("def meaning(k):\n    return k\n" + MEANING_CODE, 2)
    assert not r["ok"] and "built-in" in r["problems"][0], r


def test_set_meaning_rejects_bad_numbers(meaning):
    for kw in ({"mood": {"joy": 1.0}}, {"mood": {"energy": float("nan")}}, {"fingerprint": [0.0] * 3}):
        with pytest.raises(V.F.SdfError):
            meaning(**kw)
    meaning({"energy": 7.0})
    assert V.F._MEANING["mood"]["energy"] == 1.0  # clamped


@pytest.mark.skipif(shutil.which("node") is None, reason="node not installed")
def test_meaning_glsl_passes_the_world_validator(tmp_path, meaning):
    meaning({"energy": -0.8, "bright": 0.3}, [0.1 * (k % 7) - 0.3 for k in range(16)])
    files = [S.write(S.asset("v_meaning", V.parts(MEANING_CODE, 3), near="plaza"), out=str(tmp_path), quiet=True)]
    script = tmp_path / "v.mjs"
    spec_js = "file:///" + os.path.join(ROOT, "stacks", "world", "public", "spec.js").replace("\\", "/").lstrip("/")
    script.write_text(VALIDATE_JS % spec_js, encoding="utf-8")
    p = subprocess.run(["node", str(script), *files], capture_output=True, text=True, timeout=120)
    assert p.returncode == 0, p.stderr
    res = json.loads(p.stdout)
    assert not isinstance(res["v_meaning"], list), res


# ---------------------------------------------------------------- round-4 fixes

RING = """
def curve(i, s):
    a = 2.0 * pi * 1.5 * s + i
    return vec3(3.0 * cos(a), 0.2 * sin(2.0 * pi * 4.0 * s), 3.0 * sin(a))

def radius(i, s):
    return 0.2
"""


def test_a_single_ring_is_called_a_ring():
    r = V.check(RING, 3)
    w = " | ".join(r["warnings"])
    assert "goes round one ring or coil" in w and r["stats"]["coil_steady"] > V.COIL_STEADY, w


def test_good_functions_are_not_a_ring():
    r = V.check(GOOD, 4)
    assert not [w for w in r["warnings"] if "ring or coil" in w], r["warnings"]


def test_a_flat_axis_gets_its_own_warning_even_with_too_few_waves():
    flat_z = "def curve(i, s):\n    return vec3(sin(2.0 * pi * 2.0 * s + i), cos(2.0 * pi * 1.5 * s), 0.3 * s)\n" \
             "def radius(i, s):\n    return 0.1\n"
    w = " | ".join(V.check(flat_z, 2)["warnings"])
    assert "z never turns back" in w and "barely wave" in w, w


def test_python_habits_compile_or_explain_themselves():
    mathy = "def curve(i, s):\n    return vec3(math.cos(2.0 * math.pi * s), np.sin(s), s)\n" \
            "def radius(i, s):\n    return 0.1\n"
    assert V.check(mathy, 1)["ok"]
    for code, needle in [
        ("def curve(i, s):\n    t = s * 2.0\n    return vec3(t)\ndef radius(i, s):\n    return 0.1\n",
         "`t` is reserved: the built-in time"),
        ("def curve(i, s):\n    radius = 2.0\n    return vec3(s * radius)\ndef radius(i, s):\n    return 0.1\n",
         "e.g. `r`"),
        ("def curve(i, s):\n    return vec3(math.lerp(s, 1.0, 0.5))\ndef radius(i, s):\n    return 0.1\n",
         "no modules"),
    ]:
        r = V.check(code, 1)
        assert not r["ok"] and needle in r["problems"][0], r["problems"]


def test_pieces_are_low_poly_and_25_m_by_default():
    """docs/world.md "Low poly": few flat sides, few rings, flat-shaded, big."""
    ps = V.parts(GOOD, 4)
    flow = ps[-1]
    assert flow["facet"] is True and set(flow["sides"]) <= {V.SIDES, V.SIDES_THICK} and V.SIDES_THICK <= 6
    assert 24 <= flow["samples"] <= V.MAX_SAMPLES
    assert V.flow_tris(flow["samples"], flow["sides"]) <= V.FLOW_TRIS + 200
    assert 24.0 < max(flow["size"]) <= V.FIT + 0.1 and V.FIT == 25.0
    # the far stand-ins keep the same facets: same sides, never more rings than the live tubes
    for k, p in enumerate(ps[:4]):
        rings = (len(p["vertices"]) - 2) // flow["sides"][k]
        assert (len(p["vertices"]) - 2) % flow["sides"][k] == 0 and rings <= flow["samples"]
    total = V.flow_tris(flow["samples"], flow["sides"]) + sum(len(p["faces"]) for p in ps[:4])
    assert total < 8000, total  # was ~15 000 with smooth tubes


def test_size_is_the_callers_choice():
    small, huge = V.parts(GOOD, 4, size=8.0)[-1], V.parts(GOOD, 4, size=45.0)[-1]
    assert 7.5 < max(small["size"]) <= 8.1 and 43.0 < max(huge["size"]) <= 45.2
    assert small["samples"] == huge["samples"]  # the same facets, only larger
