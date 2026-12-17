"""Tests for worldgen.fractal: the model's motif(s) / child(k, p) /
thickness(level, s) rule -> one vibe strand per copy, checks, and parts
(docs/world.md "Fractal mode: grow_fractal").

With node on PATH, the assets must pass the world's real validator
(stacks/world/public/spec.js), GLSL whitelist and budgets included.
"""
import json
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

from worldgen import fractal as FR  # noqa: E402
from worldgen import spec as S  # noqa: E402
from worldgen import vibe as V  # noqa: E402

# Test fixtures only (abstract rules, not shapes for the agent to copy).
FOUR_WAY = """
def motif(s):
    return vec3(s, 0.0, 0.0)

def child(k, p):
    a = (1.0 / 3.0) * p
    turn = 0.0 if k < 0.5 else (pi / 3.0 if k < 1.5 else (-pi / 3.0 if k < 2.5 else 0.0))
    off = vec3(0.0 if k < 0.5 else (1.0 / 3.0 if k < 1.5 else (0.5 if k < 2.5 else 2.0 / 3.0)),
               0.0 if k < 0.5 else (0.0 if k < 1.5 else (0.2887 if k < 2.5 else 0.0)), 0.0)
    q = vec3(a.x * cos(turn) - a.y * sin(turn), a.x * sin(turn) + a.y * cos(turn), 0.1 * sin(t + k) * a.x)
    return q + off

def thickness(level, s):
    return 0.04

def tint(level, s):
    return mix(vec3(0.7, 0.9, 1.0), vec3(0.3, 0.5, 1.0), s)
"""

THREE_WAY = """
def motif(s):
    return vec3(0.0, s, 0.0)

def child(k, p):
    ang = 2.0 * pi * k / 3.0 + 0.3 * sin(0.5 * t)
    q = rotateX(0.55 * p, 0.6)
    q = rotateY(q, ang)
    return q + vec3(0.0, 1.0, 0.0)

def thickness(level, s):
    return 0.08 * (1.0 - 0.5 * s)
"""


def test_strand_counts():
    assert FR.strand_count(4, 4, "leaves") == 256
    assert FR.strand_count(3, 4, "all") == 1 + 3 + 9 + 27 + 81


def test_leaves_rule_places_every_copy_where_its_path_says():
    src, n = FR.composite(FOUR_WAY, 4, 2, "leaves")
    prog = V.Program(src)
    P, R, _ = V.sample(prog, n, 5)
    assert n == 16 and np.isfinite(P).all()
    # strand 0 = child(0, child(0, motif)): the first ninth of the base line
    assert np.allclose(P[0, :, 0], np.linspace(0, 1 / 9, 5), atol=1e-6)
    # every copy is a ninth as long, and its tube a ninth as thick
    assert np.allclose(np.linalg.norm(P[:, -1] - P[:, 0], axis=1), 1 / 9, atol=1e-3)
    assert np.allclose(R, 0.04 / 9, rtol=0.02)  # the copies' small z sway stretches some a little


def test_all_levels_draw_the_base_then_smaller_copies():
    r = FR.check(THREE_WAY, 3, 4, "all")
    assert r["ok"] and r["warnings"] == [], r
    sizes = r["stats"]["size_by_level"]
    assert sizes[0] == pytest.approx(1.0, abs=0.01)
    assert sizes[0] > sizes[1] > sizes[2] > sizes[3] > sizes[4]
    assert "fractal meter: 121 pieces over 4 levels" in FR.meter(r["stats"])


@pytest.mark.parametrize("code, kw, needle", [
    (THREE_WAY, {"copies": 9}, "copies must be"),
    (THREE_WAY, {"depth": 7}, "depth must be"),
    (THREE_WAY, {"levels": "some"}, "levels must be"),
    (THREE_WAY, {"copies": 5, "depth": 4}, "at most 256"),
    (THREE_WAY.replace("def thickness", "def thick"), {}, "def thickness"),
    (THREE_WAY + "\ndef curve(i, s):\n    return vec3(s)\n", {}, "rename `curve`"),
    (THREE_WAY.replace("def child(k, p):", "def child(p):"), {}, "child takes 2"),
    (THREE_WAY.replace("return vec3(0.0, s, 0.0)", "return vec3(0.0)"), {}, "single point"),
])
def test_problems_block_with_a_fix_it_message(code, kw, needle):
    args = dict(copies=3, depth=3, levels="all")
    args.update(kw)
    r = FR.check(code, args["copies"], args["depth"], args["levels"])
    assert not r["ok"] and needle in r["problems"][0], r


def test_warnings_for_copies_that_dont_shrink_or_move():
    big = THREE_WAY.replace("0.55 * p", "p").replace("0.3 * sin(0.5 * t)", "0.0")
    w = " | ".join(FR.check(big, 3, 3, "all")["warnings"])
    assert "don't get smaller" in w and "nothing moves" in w, w


def test_copies_stacked_inside_their_parent_block_with_the_fix():
    """The 2026-12-02 eval: a vertical motif turned around its own axis and
    never moved -> 40 copies inside one pillar, placed after 3 warnings."""
    pillar = (
        "def motif(s):\n    return vec3(0.0, s, 0.0)\n"
        "def child(k, p):\n    q = rotateY(0.3 * p, 2.0 * pi * k / 3.0)\n    return q\n"
        "def thickness(level, s):\n    return 0.1\n")
    r = FR.check(pillar, 3, 3, "all")
    assert not r["ok"], r
    msg = r["problems"][0]
    assert "sits inside its parent" in msg and "motif(1.0)" in msg and "rotateX" in msg, msg


def test_parts_fit_the_budgets_with_merged_stand_ins():
    p = FR.parts(FOUR_WAY, 4, 4, "leaves")
    shapes = [q["shape"] for q in p]
    assert shapes == ["mesh"] * 4 + ["flow"]
    flow = p[-1]
    assert flow["strands"] == 256 and flow["meshes"] == [q["id"] for q in p[:4]]
    est = S.estimate(S.asset("f", p, near="plaza"))
    assert est["triangles"] <= 50000 and est["parts"] == 5, est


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
def test_fractal_assets_pass_the_world_validator(tmp_path):
    files = [S.write(S.asset("f_leaves", FR.parts(FOUR_WAY, 4, 4, "leaves"), near="plaza"), out=str(tmp_path),
                     quiet=True),
             S.write(S.asset("f_all", FR.parts(THREE_WAY, 3, 4, "all"), near="plaza"), out=str(tmp_path),
                     quiet=True)]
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


def test_fractal_sticks_are_low_poly():
    assert FR.SIDES == 4 and FR.FLOW_TRIS <= 6000
