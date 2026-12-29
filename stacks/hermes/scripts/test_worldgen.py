"""Tests for the code-mode TOOLKIT the Hermes agent runs in its sandbox
(stacks/hermes/skills/homelab/world-builder/scripts/worldgen, docs/world.md
"Code mode").

The toolkit is tools, not templates: these tests also pin that it stays
subject-agnostic (no object presets, no benchmark subjects in its source,
the old preset modules gone). The reference recipes that used to live here
(maze, creatures, architecture, named surfaces...) are tested in
stacks/world/examples/gen/test_recipes.py.

Runs with and without numpy / scikit-image: the `mode` fixture forces the
pure-Python path (accel.FORCE_PURE) for the SDF and noise tests, so the
fallback the sandbox uses before its image is rebuilt stays honest. When
node is on PATH, toolkit-built specs are also checked by the world's real
validator (stacks/world/public/spec.js); CI runners have node.
"""
import importlib
import json
import math
import os
import re
import shutil
import subprocess
import sys

import pytest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.abspath(os.path.join(HERE, "..", "..", ".."))
TOOLKIT = os.path.join(ROOT, "stacks", "hermes", "skills", "homelab", "world-builder", "scripts")
SKILL = os.path.dirname(TOOLKIT)
sys.path.insert(0, TOOLKIT)

from worldgen import accel, blob, color, geometry, grid, lsystem, noise  # noqa: E402
from worldgen import spec as S  # noqa: E402

EXAMPLES = os.path.join(ROOT, "stacks", "world", "examples")
HAVE_NUMPY = accel._np is not None


@pytest.fixture(params=["accelerated", "pure"])
def mode(request, monkeypatch):
    if request.param == "accelerated" and not HAVE_NUMPY:
        pytest.skip("numpy not installed")
    monkeypatch.setattr(accel, "FORCE_PURE", request.param == "pure")
    return request.param


# ---------------------------------------------------------------- no presets

# Benchmark prompts and the subjects the old preset modules shipped. None
# of them may appear in the skill the agent reads (SKILL.md + toolkit), so
# there is nothing to copy: docs/world.md "Code mode: tools, not templates".
BANNED = re.compile(
    r"\b(maze|mazes|knots?|klein|gyroid|stair\w*|minarets?|towers?|castles?|lighthouses?|ferns?|trees?|"
    r"cats?|kittens?|horses?|dogs?|giraffes?|fox|foxes|penguins?|robins?|goldfish|birds?|fish|animals?|"
    r"creatures?|menger|sierpinski|lorenz|m[oö]bius|seashells?|conch|galax\w*|phyllotaxis|sunflowers?|"
    r"lissajous|temples?|bridges?|snowman|quadruped|biped|tabby|mailbox\w*)\b", re.I)
REMOVED = ("creatures", "architecture", "maze", "fractals", "surfaces", "curves", "patterns")


def _skill_texts():
    for dirpath, _, files in os.walk(SKILL):
        if "__pycache__" in dirpath:
            continue
        for f in files:
            if f.endswith((".py", ".md")):
                p = os.path.join(dirpath, f)
                yield os.path.relpath(p, SKILL), open(p, encoding="utf-8").read()


def test_skill_has_no_presets_or_benchmark_subjects():
    hits = [f"{name}:{text[:m.start()].count(chr(10)) + 1}: {m.group(0)}"
            for name, text in _skill_texts() for m in BANNED.finditer(text)]
    assert not hits, hits


def test_preset_modules_are_gone_from_the_toolkit():
    for m in REMOVED:
        assert not os.path.exists(os.path.join(TOOLKIT, "worldgen", f"{m}.py")), m
        with pytest.raises(ImportError):
            importlib.import_module(f"worldgen.{m}")
    assert not hasattr(blob, "snowman")
    # nothing in the toolkit reaches for the recipes either
    for name, text in _skill_texts():
        assert "recipes" not in text or name == "SKILL.md", name


def test_skill_tells_the_model_to_design_itself():
    text = open(os.path.join(SKILL, "SKILL.md"), encoding="utf-8").read()
    assert "Design every piece yourself; never copy another asset." in text
    # a named thing goes to Object mode (draw_object, outlines the model draws);
    # a feeling stays maths (docs/world.md "Object mode")
    assert "draw it as an object" in text and "mcp__worldsmith__draw_object" in text
    assert "draw your own, never this one" in text


# ---------------------------------------------------------------- spec

def test_r3_rounds_recursively_and_drops_negative_zero():
    assert S.r3([1.23456, [-0.0001, 2.0], {"a": 0.12345}]) == [1.235, [0, 2], {"a": 0.123}]


def test_check_mirrors_the_world_budgets():
    ok = S.asset("ok_one", [S.box("b", [1, 1, 1], "#888888")], near="plaza")
    assert S.check(ok) == []
    too_many = S.asset("many", [S.box(f"b{i}", [1, 1, 1]) for i in range(257)], near="plaza")
    assert any("257 parts" in e for e in S.check(too_many))
    v = [[i * 0.01, 0, 0] for i in range(3)] + [[0, 1, 0]]
    big = S.asset("big", [S.mesh("m", v, [[0, 1, 3]] * 20001)], near="plaza")
    assert any("max 20000 per part" in e for e in S.check(big))
    bad = S.asset("BAD NAME", [S.box("b", [100, 1, 1], "red")], near="plaza")
    errs = " ".join(S.check(bad))
    assert "name:" in errs and "'#rrggbb'" in errs and "outside 0.02..60" in errs
    far = S.asset("far", [S.mesh("m", [[0, 0, 0], [1, 0, 0], [0, 101, 0]], [[0, 1, 2]])], near="plaza")
    assert any("outside +-100" in e for e in S.check(far))
    dyn = S.asset("dyn", [S.instances("i", {"shape": "box", "size": [1, 1, 1]}, [S.item([0, 0, 0])] * 300)],
                  near="plaza", body="dynamic")
    assert any("dynamic body" in e for e in S.check(dyn))


def test_estimate_counts_like_the_server():
    # a shipped showcase spec (data only, read as JSON): 510 merged wall boxes
    spec = json.load(open(os.path.join(EXAMPLES, "maze.json"), encoding="utf-8"))
    e = S.estimate(spec)
    assert e["instances"] == 510 and e["triangles"] == 24
    lathe = S.lathe("l", [[0, 0], [1, 0], [1, 1], [0, 1]], segments=10)
    assert S._tris(lathe) == (40, 0)  # caps: one ring of triangles each, walls: two
    tube = S.tube("t", [[0, 0, 0], [0, 1, 0], [0, 2, 0]], 0.1, segments=6)
    assert S._tris(tube) == (2 * 6 * 2 + 12, 0)


def test_write_keeps_spec_and_source_and_refuses_problems(tmp_path, capsys):
    src = tmp_path / "gen_me.py"
    src.write_text("# generator\n")
    s = S.asset("gen_me", [S.box("b", [1.23456, 1, 1], "#888888")], near="plaza")
    path = S.write(s, out=str(tmp_path / "out"), source=str(src))
    data = open(path, encoding="utf-8").read()
    assert data.endswith("\n") and "\r" not in data and '"size":[1.235,1,1]' in data
    assert open(tmp_path / "out" / "gen_me.py").read() == "# generator\n"
    assert 'preview_from_file(name="gen_me"' in capsys.readouterr().out
    with pytest.raises(SystemExit):
        S.write(S.asset("x", [S.box("b", [99, 1, 1])], near="plaza"), out=str(tmp_path / "out"))
    assert "SPEC PROBLEMS" in capsys.readouterr().err


def test_rotations_match_threejs_xyz_order():
    for d in ([1, 0, 0], [0, 0, -1], [0.3, -0.8, 0.2], [0, -1, 0], [0, 1, 0]):
        v = S.mat_vec(S.rot_matrix(S.align_y(d)), [0, 1, 0])
        n = S.vlen(d)
        assert all(abs(a - b / n) < 1e-9 for a, b in zip(v, d))
    assert [round(x, 6) for x in S.euler_from_matrix(S.rot_matrix([10, 20, 30]))] == [10, 20, 30]
    e = S.frame([1, 0, 0], [0, 1, 0])  # local Y -> +X, local Z -> +Y
    m = S.rot_matrix(e)
    assert [round(c, 6) for c in S.mat_vec(m, [0, 0, 1])] == [0, 1, 0]
    assert S.align_y([0, 0, 0]) == [0.0, 0.0, 0.0]


# ---------------------------------------------------------------- geometry

def test_param_mesh_and_parametric_surface_ranges():
    v, f, c = geometry.param_mesh(lambda u, v: (u, v, 0), 8, 4)
    assert len(v) == 9 * 5 and len(f) == 32 and c is None
    # the model's own ranges reach f unchanged, and colour sees the same u, v
    seen = []
    v, f, c = geometry.parametric_surface(lambda u, v: (u, v, 0), (-2, 2), (10, 12), res=(4, 2),
                                          color=lambda u, v: seen.append((u, v)) or "#ffffff")
    xs, ys = sorted({p[0] for p in v}), sorted({p[1] for p in v})
    assert xs == [-2, -1, 0, 1, 2] and ys == [10, 11, 12] and (2, 12) in seen
    v, f, _ = geometry.parametric_surface(lambda u, v: (math.cos(u), v, math.sin(u)), (0, 2 * math.pi),
                                          res=(12, 3), wrap_u=True)
    assert len(v) == 12 * 4 and len(f) == 36 and max(max(x) for x in f) < len(v)


def test_mesh_from_arrays_splits_big_meshes():
    v, f, _ = geometry.param_mesh(lambda u, v: (u * 4, v * 4, math.sin(u * 9) * 0.2), 150, 80)
    fc = [color.hsv(i / len(f)) for i in range(len(f))]
    parts = geometry.mesh_from_arrays("big", v, f, face_colors=fc)
    assert len(parts) == 2 and [p["id"] for p in parts] == ["big", "big_2"]
    assert sum(S._tris(p)[0] for p in parts) == 24000 and all(S._tris(p)[0] <= 20000 for p in parts)
    for p in parts:
        assert max(max(x) for x in p["faces"]) < len(p["vertices"]) and len(p["face_colors"]) == len(p["faces"])
    assert len(geometry.mesh_from_arrays("small", v[:4], [[0, 1, 2]])) == 1
    with pytest.raises(S.SpecError):
        geometry.mesh_from_arrays("big", v, f, colors=["#ffffff"] * len(v))


def test_curves_resample_fit_and_tubes():
    pts = geometry.sample_curve(lambda t: (t, math.sin(t * 3) * 2, 0), (0, 10), n=3000)
    assert len(pts) == 3000 and pts[-1][0] == 10
    fitted = geometry.fit(pts, size=6.0, lift=1.0, n=500)
    span = max(max(p[k] for p in fitted) - min(p[k] for p in fitted) for k in range(3))
    assert len(fitted) == 500 and abs(span - 6.0) < 0.01 and abs(min(p[1] for p in fitted) - 1.0) < 0.001
    r = geometry.resample([(0, 0, 0), (10, 0, 0)], 11)
    assert [round(p[0], 6) for p in r] == list(range(11))
    t = geometry.tube_from_points("t", pts, 0.1)  # 8 segments: the triangle cap binds first
    assert len(t["curve"]["points"]) == 1250 and S._tris(t)[0] == 20000 and t["at"] == [0, 0, 0]
    thin = geometry.tube_from_points("t", pts, 0.1, segments=4, closed=True)
    assert len(thin["curve"]["points"]) == 2000 and S._tris(thin)[0] <= 20000
    closed = geometry.sample_curve(lambda a: (math.cos(a), 0, math.sin(a)), (0, 2 * math.pi), n=8, closed=True)
    assert len(closed) == 8 and abs(closed[-1][0] - math.cos(2 * math.pi * 7 / 8)) < 1e-9
    with pytest.raises(S.SpecError):
        geometry.lathe("l", [[-1, 0], [1, 1]])
    with pytest.raises(S.SpecError):
        geometry.extrude_polygon("e", [[0, 0], [1, 0]], 1)


def test_transforms():
    v = [[1, 0, 0], [0, 2, 0], [0, 0, 3]]
    assert geometry.translate(v, [1, 1, 1])[0] == [2, 1, 1]
    r = geometry.rotate(v, [0, 90, 0])
    m = S.rot_matrix([0, 90, 0])
    assert all(abs(a - b) < 1e-9 for p, q in zip(r, v) for a, b in zip(p, S.mat_vec(m, q)))
    assert [round(c, 9) for c in geometry.rotate_axis([[1, 0, 0]], [0, 0, 1], 90)[0]] == [0, 1, 0]
    mv, mf = geometry.mirror(v, [[0, 1, 2]], axis=0)
    assert mv[0] == [-1, 0, 0] and mf == [[2, 1, 0]], "mirrored faces keep facing outward"
    V, F, C = geometry.merge([(v, [[0, 1, 2]], "#ff0000"), (v, [[0, 1, 2]], None)])
    assert len(V) == 6 and F[1] == [3, 4, 5] and C[:3] == ["#ff0000"] * 3 and C[3] == "#cccccc"
    n = geometry.normalise([[0, -5, 0], [10, 5, 4]], 2.0)
    lo, hi = geometry.bounds(n)
    assert lo[1] == 0 and abs(max(h - l for h, l in zip(hi, lo)) - 2.0) < 1e-9 and abs(lo[0] + hi[0]) < 1e-9
    assert len(geometry.ring(6, 2.0)) == 6 and len(geometry.grid_points(3, 4, 1.0)) == 12
    assert len(geometry.scatter(30, 10, min_gap=1.0)) == 30


# ---------------------------------------------------------------- blob (SDF)

def test_blob_sphere_mesh_is_round_and_on_the_ground(mode):
    b = blob.Blob()
    b.add(blob.sphere([0, 1, 0], 0.5), "#ff0000")
    parts = b.parts("ball", budget=800)
    mesh, col = parts[0], parts[1]
    assert mesh["shape"] == "mesh" and mesh["collider"] is False and S._tris(mesh)[0] <= 800
    ys = [v[1] for v in mesh["vertices"]]
    assert min(ys) == 0 and abs(max(ys) - 1.0) < 0.08, "lifted to the ground, ~1 m tall"
    for v in mesh["vertices"][::7]:
        r = math.dist(v, (0, 0.5, 0))
        assert 0.4 < r < 0.56
    assert set(mesh["face_colors"]) == {"#ff0000"}
    at = col.pop("at")
    assert col == {"id": "ball_c0", "shape": "sphere", "radius": 0.5, "color": "#ff0000", "visible": False}
    assert at[0] == 0 and at[2] == 0 and abs(at[1] - 0.5) < 0.03, "the collider moved with the lift"


def test_blob_colours_cuts_and_colliders(mode):
    b = blob.Blob(smooth=0.05)
    b.add(blob.box([0, 0.5, 0], [0.5, 0.5, 0.5], round=0.05), "#0000ff")
    b.add(blob.capsule([0, 1.0, 0], [0, 1.6, 0], 0.15), lambda x, y, z: "#00ff00" if y > 1.3 else "#00aa00")
    b.add(blob.ellipsoid([0.6, 0.5, 0], [0.2, 0.3, 0.2], rot=[0, 0, 30]), "#ffff00", collider=False)
    b.add(blob.torus([0, 0.2, 0], 0.6, 0.06), "#ff00ff")
    b.cut(blob.sphere([0, 0.5, 0.5], 0.2))
    parts = b.parts("thing", budget=1500)
    cols = set(parts[0]["face_colors"])
    assert {"#0000ff", "#00ff00", "#00aa00", "#ffff00"} <= cols
    kinds = [(p["shape"], p.get("visible")) for p in parts[1:]]
    # box + capsule (as a cylinder) collide; the ellipsoid opted out, the torus has no primitive
    assert kinds == [("box", False), ("cylinder", False)]
    # the cut made a hollow in the front face: no vertex sits on the original +Z face near the centre
    assert not any(abs(v[2] - 0.5) < 0.02 and abs(v[0]) < 0.08 and abs(v[1] - 0.5) < 0.08
                   for v in parts[0]["vertices"])


def test_cylinder_and_cone_distances():
    cyl, cone = blob.cylinder([0, 0, 0], 1.0, 2.0), blob.cone([0, 0, 0], 1.0, 0.0, 2.0)
    P = blob._Py
    assert abs(cyl.sdf(0, 0, 0, P) + 1.0) < 1e-9          # centre: 1 m to the side wall
    assert abs(cyl.sdf(2, 0, 0, P) - 1.0) < 1e-9
    assert abs(cyl.sdf(0, 3, 0, P) - 2.0) < 1e-9          # above the cap
    assert abs(cone.sdf(0, -1.5, 0, P) - 0.5) < 1e-9       # below the base
    assert cone.sdf(0, 0.9, 0, P) < 0 < cone.sdf(0.6, 0.9, 0, P), "narrow near the point"
    assert abs(cone.sdf(0, 1, 0, P)) < 1e-9                # the point itself
    if HAVE_NUMPY:  # the array path computes the same numbers
        np = accel._np
        pts = np.array([[0, 0, 0], [2, 0, 0], [0.6, 0.9, 0], [0.3, -0.4, 0.2]], dtype=float)
        B = blob._np_backend(np)
        for prim in (cyl, cone, blob.cone([0, 1, 0], 0.2, 0.7, 1.0, rot=[30, 0, 0])):
            arr = prim.sdf(pts[:, 0], pts[:, 1], pts[:, 2], B)
            assert all(abs(a - prim.sdf(*p, P)) < 1e-9 for a, p in zip(arr, pts.tolist()))


def test_custom_field_with_noise_meshes_on_both_paths(mode):
    n = noise.Noise(seed=4)

    def rough(x, y, z):
        m = blob.np_or_math(x)
        return m.sqrt(x * x + (y - 0.8) ** 2 + z * z) - 0.7 - 0.12 * n.fbm3(x * 3, y * 3, z * 3, octaves=3)
    b = blob.Blob(smooth=0.05)
    b.add(blob.custom(rough, [-1, 0, -1], [1, 1.6, 1]), lambda x, y, z: color.shade("#8d8d8d", 0.8 + 0.3 * y))
    b.add(blob.cylinder([0, 0.1, 0], 0.5, 0.2), "#5d4037")
    b.add(blob.cone([0.8, 0.4, 0], 0.15, 0.0, 0.6, rot=[0, 0, -30]), "#c0392b", k=0.02)
    parts = b.parts("lump", budget=1500)
    mesh = parts[0]
    assert S._tris(mesh)[0] <= 1500 and len(set(mesh["face_colors"])) >= 3
    assert [p["shape"] for p in parts[1:]] == ["cylinder", "cylinder"], "custom has no collider; cone -> cylinder"
    lo, hi = geometry.bounds(mesh["vertices"])
    assert lo[1] == 0 and 1.2 < hi[1] < 1.9
    # vectorized=False: any Python, evaluated point by point
    b2 = blob.Blob()
    b2.add(blob.custom(lambda x, y, z: max(abs(x), abs(y - 0.5), abs(z)) - 0.4, [-0.5, 0, -0.5], [0.5, 1, 0.5],
                       vectorized=False), "#123456")
    assert S._tris(b2.parts("cube", budget=400)[0])[0] <= 400


def test_surface_nets_fallback_closes_a_sphere():
    vals, n, h = [], 12, 0.25
    lo = [-1.5, -1.5, -1.5]
    for i in range(n):
        for j in range(n):
            for k in range(n):
                p = [lo[0] + i * h, lo[1] + j * h, lo[2] + k * h]
                vals.append(math.dist(p, (0, 0, 0)) - 1.0)
    verts, faces = blob.surface_nets(vals, [n, n, n], lo, h)
    assert faces and all(0.85 < math.dist(v, (0, 0, 0)) < 1.15 for v in verts)
    # closed surface: every edge is shared by exactly two triangles
    edges = {}
    for f in faces:
        for a, b in ((f[0], f[1]), (f[1], f[2]), (f[2], f[0])):
            edges[tuple(sorted((a, b)))] = edges.get(tuple(sorted((a, b))), 0) + 1
    assert set(edges.values()) == {2}


def test_blob_demo_is_valid(mode):
    s = S.asset("blob_demo", blob.demo().parts("body", budget=1500), near="plaza")
    assert S.check(s) == []


# ---------------------------------------------------------------- lsystem

def test_lsystem_expand_and_turtle_with_model_rules():
    rules = {"A": "F[+A]/[-A]&FA", "F": "F"}
    s = lsystem.expand("A", rules, 5)
    assert s == lsystem.expand("A", rules, 5) and s.count("[") > 20
    sto = {"A": [(1, "F[+A]"), (1, "F[-A]")]}
    assert lsystem.expand("A", sto, 6, seed=3) == lsystem.expand("A", sto, 6, seed=3)
    assert len({lsystem.expand("A", sto, 6, seed=k) for k in range(5)}) > 1, "the seed matters"
    segs, tips = lsystem.turtle(s, angle=28, decay=0.8, tip="A", jitter=5)
    assert segs and tips
    # the frame stays orthonormal over thousands of turns (it drifted once)
    long = lsystem.expand("A", {"A": "F[&FA]/////[&FA]///////[&FA]", "F": "S/////F", "S": "F"}, 6)
    _, t2 = lsystem.turtle(long, 24, 1, 0, 0.78, "A", False, 1, jitter=6)
    assert all(abs(S.vlen(h) - 1) < 1e-6 for _, h in t2)
    parts = lsystem.to_parts(segs, tips, height=3.0, seg_color="#555555", tip_colors=["#c7f464", "#4ecdc4"])
    top = max(it["at"][1] for it in parts[0]["items"])
    assert 1.5 < top <= 3.0001 and parts[1]["collider"] is False
    assert S.check(S.asset("ls", parts, near="plaza")) == []
    with pytest.raises(S.SpecError):
        lsystem.to_parts([], [])
    with pytest.raises(S.SpecError):
        lsystem.expand("A", {"A": "AAAA"}, 12)


# ---------------------------------------------------------------- noise / grid / color

def test_noise_is_seeded_bounded_and_array_safe(mode):
    a, b, c = noise.Noise(1), noise.Noise(1), noise.Noise(2)
    pts = [(i * 0.37, i * 0.11 - 3, i * 0.23 + 1) for i in range(200)]
    assert [a.perlin3(*p) for p in pts] == [b.perlin3(*p) for p in pts]
    assert [a.perlin3(*p) for p in pts] != [c.perlin3(*p) for p in pts]
    for f in (a.value2, a.perlin2, a.simplex2, a.fbm2, a.ridged2):
        vals = [f(p[0], p[1]) for p in pts]
        assert all(-1.01 <= v <= 1.01 for v in vals) and max(vals) - min(vals) > 0.2, f.__name__
    for f in (a.value3, a.perlin3, a.fbm3):
        vals = [f(*p) for p in pts]
        assert all(-1.01 <= v <= 1.01 for v in vals) and max(vals) - min(vals) > 0.2, f.__name__
    assert abs(a.perlin3(3, 4, 5)) < 1e-12, "gradient noise is 0 on the lattice"
    if HAVE_NUMPY:
        np = accel._np
        X = np.array([p[0] for p in pts])
        Y = np.array([p[1] for p in pts])
        Z = np.array([p[2] for p in pts])
        for f, args in ((a.perlin3, (X, Y, Z)), (a.value3, (X, Y, Z)), (a.perlin2, (X, Y)), (a.value2, (X, Y)),
                        (a.fbm3, (X, Y, Z)), (a.simplex2, (X, Y))):
            arr = f(*args)
            ref = [f(*[float(x[i]) for x in args]) for i in range(len(pts))]
            assert np.allclose(arr, ref), f.__name__


def test_grid_tools():
    g = grid.Grid(9, 7, fill="#")
    g.rect(1, 1, 7, 5, " ")
    g.line((1, 3), (7, 3), "#")
    assert len(g.regions(" ")) == 2, "the line split the room in two"
    g.set(4, 3, " ")
    assert len(g.regions(" ")) == 1 and len(g.flood((1, 1))) == 7 * 5 - 6
    assert g.get(99, 99) is None and g.neighbours(0, 0) == [(1, 0), (0, 1)]
    g.disc(4, 3, 1, "o")
    part = g.extrude("walls", cell=1.5, height=2, colors={"#": "#777777", "o": "#c0392b"}, heights={"o": 3})
    assert part["grid"] == g.to_ascii() and len(part["grid"]) == 7
    assert S.check(S.asset("g", [part], near="plaza")) == []
    plain = g.extrude("w2")
    assert "o" not in "".join(plain["grid"]), "without colors only '#' is solid"
    assert grid.Grid.from_ascii(["# #", "###"]).count("#") == 5
    ps = g.positions("o", cell=2.0)
    assert [0, 0, 0] in ps and len(ps) == g.count("o")
    with pytest.raises(S.SpecError):
        grid.Grid(200, 2)


def test_color_helpers():
    hexre = re.compile(r"^#[0-9a-f]{6}$")
    for pal in (color.analogous(0.1), color.triad(0.3), color.tetrad(0.5), color.split(0.9),
                color.monochrome(0.6), color.ramp(["#000000", "#ffffff"], 5)):
        assert pal and all(hexre.match(c) for c in pal)
    assert color.ramp(["#000000", "#ffffff"], 3) == ["#000000", "#808080", "#ffffff"]
    assert color.complement("#ff0000") == color.hsv(0.5, 1.0, 1.0)
    assert color.jitter("#808080", seed=1) == color.jitter("#808080", seed=1)


# ---------------------------------------------------------------- the real validator

def _sculpture():
    b = blob.Blob(smooth=0.08)
    b.add(blob.box([0, 0.2, 0], [0.5, 0.2, 0.5], round=0.06), "#3d405b")
    b.add(blob.ellipsoid([0, 1.0, 0], [0.3, 0.6, 0.25]), "#e07a5f")
    b.add(blob.cone([0, 1.8, 0], 0.2, 0.0, 0.5), "#f2cc8f")
    return b.parts("form", budget=1500)


BUILDERS = {
    "t_sdf": lambda: S.asset("t_sdf", _sculpture(), near="plaza"),
    "t_surface": lambda: S.asset("t_surface", geometry.mesh_from_arrays("s", *geometry.parametric_surface(
        lambda u, v: ((1 + 0.3 * math.sin(3 * v)) * math.cos(u), v, (1 + 0.3 * math.sin(3 * v)) * math.sin(u)),
        (0, 2 * math.pi), (0, 3), res=(40, 24), wrap_u=True, color=lambda u, v: color.hsv(v / 6)), at=[0, 0, 0]),
        near="plaza"),
    "t_tube": lambda: S.asset("t_tube", [S.cylinder("base", 1, 0.3, "#333842"), geometry.tube_from_points(
        "line", geometry.fit(geometry.sample_curve(lambda t: (math.sin(t), t * 0.3, math.cos(2 * t)), (0, 12), 900),
                             size=4, lift=0.4), 0.08, gradient=["#ffd166", "#ef476f"])], near="plaza"),
    "t_lsystem": lambda: S.asset("t_lsystem", lsystem.to_parts(*lsystem.turtle(
        lsystem.expand("A", {"A": "F[+A][-A]^FA"}, 4), angle=30, tip="A"), height=3, seg_color="#555555"),
        near="plaza"),
    "t_terrain": lambda: S.asset("t_terrain", geometry.mesh_from_arrays("land", *geometry.heightfield(
        lambda x, z: 1 + noise.Noise(2).fbm2(x * 0.2, z * 0.2), size=16, n=40,
        color=lambda x, y, z: color.gradient(["#2a9d8f", "#e9c46a"], y / 2))), near="plaza", role="terrain"),
    "t_lathe": lambda: S.asset("t_lathe", [geometry.lathe("vessel", [[0, 0], [0.6, 0], [0.8, 0.5], [0.3, 1.4],
                                                                     [0.45, 1.8], [0, 1.8]], color="#b56576")],
                               near="plaza"),
    "t_grid": lambda: S.asset("t_grid", [grid.Grid.from_ascii(["#####", "#   #", "# o #", "#####"]).extrude(
        "walls", cell=1.2, height=2, colors={"#": "#777777", "o": "#aa3333"})], near="plaza"),
}

VALIDATE_JS = """
import { validateSpec, resolveSpec } from '%s';
import fs from 'node:fs';
const out = {};
const lm = { plaza: { at: [0, 0], radius: 3, kind: 'plaza' }, pond: { at: [20, 0], radius: 5, kind: 'pond' },
             lookout: { at: [-20, 0], radius: 3, kind: 'lookout' } };
for (const f of process.argv.slice(2)) {
  const spec = JSON.parse(fs.readFileSync(f, 'utf8'));
  const errs = validateSpec(spec, lm);
  out[spec.name] = errs.length ? errs : resolveSpec(spec, lm, { geometry: false }).stats;
}
console.log(JSON.stringify(out));
"""


def run_world_validator(specs, tmp_path):
    """{name: errors | stats} from the real spec.js; asserts the library's
    estimate agrees with the server's triangle / instance counts."""
    files = [S.write(s, out=str(tmp_path), quiet=True) for s in specs]
    script = tmp_path / "v.mjs"
    spec_js = "file:///" + os.path.join(ROOT, "stacks", "world", "public", "spec.js").replace("\\", "/").lstrip("/")
    script.write_text(VALIDATE_JS % spec_js, encoding="utf-8")
    p = subprocess.run(["node", str(script), *files], capture_output=True, text=True, timeout=120)
    assert p.returncode == 0, p.stderr
    res = json.loads(p.stdout)
    bad = {n: r for n, r in res.items() if isinstance(r, list)}
    assert not bad, bad
    for name, stats in res.items():
        spec = json.load(open(os.path.join(tmp_path, f"{name}.spec.json"), encoding="utf-8"))
        e = S.estimate(spec)
        assert (e["triangles"], e["instances"]) == (stats["triangles"], stats["instances"]), name
    return res


@pytest.mark.skipif(shutil.which("node") is None, reason="node not installed")
def test_toolkit_output_passes_the_world_validator(tmp_path):
    res = run_world_validator([b() for b in BUILDERS.values()], tmp_path)
    assert set(res) == set(BUILDERS)


# ---------------------------------------------------------------- the skill (vibe mode)

def test_skill_is_short_and_names_the_runtime_tools():
    """The skill is read into a 64k context on every world request and each
    turn re-processes it: the whole card lives in SKILL.md (no reference
    files to fetch) and stays small (docs/world.md "Vibe mode"). Object mode
    (2026-12-22) added ~2.7 KB: cap 10 500 -> 13 500. The town, its journal and several worlds (2026-12-28): -> 15 000."""
    text = open(os.path.join(SKILL, "SKILL.md"), encoding="utf-8").read()
    assert len(text.encode()) < 15000, len(text.encode())
    for must in ("mcp__worldsmith__draw_object", '"side"', '"front"', '"mirror": true', "mcp__worldsmith__draw_curves", "mcp__worldsmith__build_sdf", "mcp__worldsmith__describe_world",
                 "tool_call", "tool_search", "PLAN", "# MEANING:", "def curve(i, s):", "def radius(i, s):",
                 "def sdf(p):", "density", "place=true", "shape meter", "mcp__worldsmith__inspire",
                 "2.0 * pi * 3.0 * s"):
        assert must in text, must
    for old in ("build_from_code", "place_from_file", "render_preview", "references/"):
        assert old not in text, old
    refs = os.path.join(SKILL, "references")
    assert not os.path.isdir(refs) or not [f for f in os.listdir(refs) if f.endswith(".md")]
    for name, t in _skill_texts():
        assert "mcp_worldsmith_" not in t, name


def test_skill_frontmatter_is_valid_yaml():
    """A ': ' inside the description broke the YAML once; Hermes's fallback
    parser then read `platforms` as the string "[linux]" and refused the
    whole skill ("not supported on this platform") in every session."""
    yaml = pytest.importorskip("yaml")
    text = open(os.path.join(SKILL, "SKILL.md"), encoding="utf-8").read()
    assert text.startswith("---\n")
    fm = yaml.safe_load(text.split("---\n", 2)[1])
    assert fm["name"] == "world-builder" and fm["platforms"] == ["linux"], fm
    assert isinstance(fm["description"], str) and "draw_curves" in fm["description"]


def test_skill_vocabulary_compiles():
    """Every call the card's table names exists in the formula language."""
    from worldgen import vibe as V
    text = open(os.path.join(SKILL, "SKILL.md"), encoding="utf-8").read()
    table = text[text.index("| call | does |"):]
    first = re.findall(r"^\| (.*?) \|", table, re.M)[2:]
    names = {w for cell in first for w in re.findall(r"[a-zA-Z][a-zA-Z0-9]*", cell)}
    names -= {"v", "ang", "e", "e0", "e1", "x", "y", "a", "b", "f", "deg", "i", "k", "vec3"}
    prog = V.Program("def curve(i, s):\n    return vec3(s)\ndef radius(i, s):\n    return 0.1\n")
    known = set(prog.funcs) | set(V.F.BUILTINS)
    missing = sorted(n for n in names if n not in known)
    assert not missing, missing


