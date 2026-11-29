"""Tests for the code-mode generator library the Hermes agent runs in its
sandbox (stacks/hermes/skills/homelab/world-builder/scripts/worldgen,
docs/world.md "Code mode").

Runs with and without numpy / scikit-image: the `mode` fixture forces the
pure-Python path (accel.FORCE_PURE) for the blob and creature tests, so the
fallback the sandbox uses before its image is rebuilt stays honest. When
node is on PATH, every builder's output is also checked by the world's real
validator (stacks/world/public/spec.js); CI runners have node.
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
sys.path.insert(0, os.path.join(ROOT, "stacks", "hermes", "skills", "homelab", "world-builder", "scripts"))

from worldgen import accel, architecture, blob, creatures, curves, fractals, maze, patterns, surfaces  # noqa: E402
from worldgen import spec as S  # noqa: E402

EXAMPLES = os.path.join(ROOT, "stacks", "world", "examples")
HAVE_NUMPY = accel._np is not None


@pytest.fixture(params=["accelerated", "pure"])
def mode(request, monkeypatch):
    if request.param == "accelerated" and not HAVE_NUMPY:
        pytest.skip("numpy not installed")
    monkeypatch.setattr(accel, "FORCE_PURE", request.param == "pure")
    return request.param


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
    # the shipped maze example: 510 merged wall boxes (docs/world.md)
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


def test_split_mesh_stays_under_the_part_cap():
    parts = fractals.menger_parts(level=3, size=4)
    assert len(parts) == 2 and all(S._tris(p)[0] <= 20000 for p in parts)
    assert sum(S._tris(p)[0] for p in parts) == 36096
    for p in parts:
        assert max(max(f) for f in p["faces"]) < len(p["vertices"]) and len(p["face_colors"]) == len(p["faces"])


# ---------------------------------------------------------------- generators

def _reachable(grid):
    h, w = len(grid), len(grid[0])
    start = (1, 1)
    seen, todo = {start}, [start]
    while todo:
        y, x = todo.pop()
        for dy, dx in ((1, 0), (-1, 0), (0, 1), (0, -1)):
            ny, nx = y + dy, x + dx
            if 0 <= ny < h and 0 <= nx < w and grid[ny][nx] == " " and (ny, nx) not in seen:
                seen.add((ny, nx))
                todo.append((ny, nx))
    return seen


@pytest.mark.parametrize("algo", ["backtracker", "prim"])
def test_maze_is_perfect_and_seeded(algo):
    g = maze.maze_grid(12, 9, seed=3, algo=algo)
    assert len(g) == 19 and all(len(r) == 25 for r in g)
    assert g == maze.maze_grid(12, 9, seed=3, algo=algo)
    cells = {(2 * y + 1, 2 * x + 1) for y in range(9) for x in range(12)}
    assert cells <= _reachable(g), "every cell reachable"
    # a perfect maze is a tree: corridors (cells + knocked-out walls) = 2*cells - 1, plus 2 openings
    assert sum(r.count(" ") for r in g) == 2 * 12 * 9 - 1 + 2
    assert g[-1][1] == " " and g[0][-2] == " "
    with pytest.raises(S.SpecError):
        maze.maze_grid(64)


def test_examples_regenerate_from_the_library():
    """examples/gen/*.py are thin wrappers now: same JSON as the shipped files."""
    assert S.r3(maze.maze_spec("hedge_maze", 15, seed=7, pillar="#d8c9a3", pillar_height=2.6, at=[45, 10])) == json.load(
        open(os.path.join(EXAMPLES, "maze.json"), encoding="utf-8"))
    assert surfaces.surface_spec("klein_bottle", "klein", at=[32, -28]) == json.load(
        open(os.path.join(EXAMPLES, "klein.json"), encoding="utf-8"))
    assert surfaces.surface_spec("gyroid_cloud", "gyroid", at=[0, -45]) == json.load(
        open(os.path.join(EXAMPLES, "gyroid.json"), encoding="utf-8"))


def test_fractals():
    assert len(fractals.menger_cells(1)) == 20 and len(fractals.menger_cells(2)) == 400
    assert len(fractals.sierpinski_parts(3)[0]["items"]) == 64
    for preset in (fractals.FERN, fractals.TREE, fractals.BUSH):
        parts = fractals.lsystem_parts(preset, size=3)
        stems = parts[0]["items"]
        assert 10 < len(stems) <= 3500
        top = max(it["at"][1] for it in stems)
        assert 2.0 < top <= 3.0001, "scaled to the requested height"
    # the turtle frame stays orthonormal over thousands of turns (it drifted once)
    s = fractals.lsystem(fractals.TREE["axiom"], fractals.TREE["rules"], 6)
    _, leaves = fractals.turtle(s, 24, 1, 0, 0.78, "A", False, 1)
    assert all(abs(S.vlen(h) - 1) < 1e-6 for _, h in leaves)


def test_surfaces_and_curves():
    v, f, c = surfaces.param_mesh(lambda u, v: (u, v, 0), 8, 4)
    assert len(v) == 9 * 5 and len(f) == 32 and c is None
    v, f, c = surfaces.torus(nu=12, nv=6)
    assert len(v) == 72 and len(f) == 72 and len(c) == 72
    pts = curves.fit(curves.lorenz(steps=3000), size=6.0, lift=1.0, n=500)
    assert len(pts) == 500
    span = max(max(p[k] for p in pts) - min(p[k] for p in pts) for k in range(3))
    assert abs(span - 6.0) < 0.01 and abs(min(p[1] for p in pts) - 1.0) < 0.001
    r = curves.resample([(0, 0, 0), (10, 0, 0)], 11)
    assert [round(p[0], 6) for p in r] == list(range(11))


def test_patterns_stay_in_budget():
    g = patterns.galaxy(2500)
    assert len(g) == 2500 and all(abs(c) < 100 for it in g for c in it["at"])
    assert len(patterns.phyllotaxis(300)) == 300
    assert len(patterns.scatter(30, 10, min_gap=1.0)) == 30


@pytest.mark.parametrize("kind", ["tower", "lighthouse", "castle", "temple", "bridge"])
def test_architecture_is_detailed_and_valid(kind):
    s = architecture.building_spec(f"b_{kind}", kind, near="plaza")
    assert S.check(s) == []
    assert len(s["parts"]) >= 8, "the eval wants buildings with real detail"


# ---------------------------------------------------------------- blob + creatures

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


@pytest.mark.parametrize("kind", ["cat", "horse", "dog", "giraffe", "fox", "penguin", "robin", "goldfish"])
def test_creatures_are_valid_low_poly_meshes(kind):
    parts = creatures.animal(kind, budget=2500)
    s = S.asset(f"a_{kind}", parts, near="plaza", role="animal")
    assert S.check(s) == []
    mesh = parts[0]
    assert mesh["shape"] == "mesh" and S._tris(mesh)[0] <= 2500 and len(mesh["face_colors"]) == len(mesh["faces"])
    assert len(set(mesh["face_colors"])) >= 3, "a palette, not one flat colour"
    hidden = [p for p in parts[1:] if p.get("visible") is False]
    assert hidden and len(hidden) == len(parts) - 1 and mesh.get("collider") is False


def test_creature_proportions_follow_the_numbers():
    def size(parts):
        v = parts[0]["vertices"]
        return [max(p[k] for p in v) - min(p[k] for p in v) for k in range(3)]
    cat, horse, giraffe = (size(creatures.animal(k, budget=1500)) for k in ("cat", "horse", "giraffe"))
    assert cat[1] < 0.8 < horse[1] < giraffe[1], "heights: cat < horse < giraffe"
    assert horse[2] > horse[0] * 3, "a horse is long, not wide"
    big = size(creatures.animal("cat", scale=3, budget=1500))
    assert abs(big[1] / cat[1] - 3) < 0.3


def test_creatures_in_pure_python(monkeypatch):
    monkeypatch.setattr(accel, "FORCE_PURE", True)
    parts = creatures.animal("cat", budget=2000)
    assert accel.mode() == "pure" and S._tris(parts[0])[0] <= 2000
    assert S.check(S.asset("pure_cat", parts, near="plaza")) == []


# ---------------------------------------------------------------- the real validator

BUILDERS = {
    "v_maze": lambda: maze.maze_spec("v_maze", 12, near="plaza"),
    "v_menger": lambda: fractals.fractal_spec("v_menger", "menger", near="plaza"),
    "v_fern": lambda: fractals.fractal_spec("v_fern", "fern", near="plaza"),
    "v_tree": lambda: fractals.fractal_spec("v_tree", "tree", near="plaza"),
    "v_sierp": lambda: fractals.fractal_spec("v_sierp", "sierpinski", near="plaza"),
    "v_shell": lambda: surfaces.surface_spec("v_shell", "seashell", near="plaza"),
    "v_terrain": lambda: surfaces.surface_spec("v_terrain", "terrain", near="plaza"),
    "v_mobius": lambda: surfaces.surface_spec("v_mobius", "mobius", near="plaza"),
    "v_lorenz": lambda: curves.curve_spec("v_lorenz", "lorenz", near="plaza"),
    "v_knot": lambda: curves.curve_spec("v_knot", "knot", near="plaza"),
    "v_galaxy": lambda: patterns.pattern_spec("v_galaxy", "galaxy", near="plaza"),
    "v_sunflower": lambda: patterns.pattern_spec("v_sunflower", "phyllotaxis", near="plaza"),
    "v_snowman": lambda: S.asset("v_snowman", blob.snowman().parts("body", budget=1500), near="plaza"),
    **{f"v_{k}": (lambda k=k: architecture.building_spec(f"v_{k}", k, near="plaza"))
       for k in ("tower", "lighthouse", "castle", "temple", "bridge")},
    **{f"v_{k}": (lambda k=k: S.asset(f"v_{k}", creatures.animal(k, budget=2000), near="plaza", role="animal"))
       for k in ("cat", "horse", "fox")},
}

VALIDATE_JS = """
import { validateSpec, resolveSpec, LIMITS } from '%s';
import fs from 'node:fs';
const out = {};
for (const f of process.argv.slice(2)) {
  const spec = JSON.parse(fs.readFileSync(f, 'utf8'));
  const errs = validateSpec(spec, { plaza: { at: [0, 0], radius: 3, kind: 'plaza' } });
  out[spec.name] = errs.length ? errs : resolveSpec(spec, { plaza: { at: [0, 0], radius: 3, kind: 'plaza' } }, { geometry: false }).stats;
}
console.log(JSON.stringify(out));
"""


@pytest.mark.skipif(shutil.which("node") is None, reason="node not installed")
def test_every_builder_passes_the_world_validator(tmp_path):
    files = []
    for name, build in BUILDERS.items():
        files.append(S.write(build(), out=str(tmp_path), quiet=True))
    script = tmp_path / "v.mjs"
    spec_js = "file:///" + os.path.join(ROOT, "stacks", "world", "public", "spec.js").replace("\\", "/").lstrip("/")
    script.write_text(VALIDATE_JS % spec_js, encoding="utf-8")
    p = subprocess.run(["node", str(script), *files], capture_output=True, text=True, timeout=120)
    assert p.returncode == 0, p.stderr
    res = json.loads(p.stdout)
    bad = {n: r for n, r in res.items() if isinstance(r, list)}
    assert not bad, bad
    for name, stats in res.items():  # and the library's estimate agrees with the server's count
        spec = json.load(open(os.path.join(tmp_path, f"{name}.spec.json"), encoding="utf-8"))
        e = S.estimate(spec)
        assert (e["triangles"], e["instances"]) == (stats["triangles"], stats["instances"]), name
