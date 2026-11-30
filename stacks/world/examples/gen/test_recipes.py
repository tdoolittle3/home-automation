"""Tests for the reference recipes (stacks/world/examples/gen/recipes): the
ready-made objects that used to ship in the Hermes skill's worldgen library
and were moved out of the agent's reach (docs/world.md "Code mode: tools,
not templates"). They still regenerate the showcase specs byte for byte and
stay valid against the world's real validator, so a bake-off can compare
the agent's own builds against them.
"""
import json
import os
import shutil
import subprocess
import sys

import pytest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.abspath(os.path.join(HERE, "..", "..", "..", ".."))
EXAMPLES = os.path.dirname(HERE)
sys.path.insert(0, HERE)

import recipes  # noqa: E402,F401  (puts the toolkit on sys.path)
from recipes import architecture, creatures, curves, fractals, maze, patterns, surfaces  # noqa: E402
from worldgen import accel  # noqa: E402
from worldgen import spec as S  # noqa: E402


def test_recipes_are_outside_the_agents_skill_tree():
    skill = os.path.join(ROOT, "stacks", "hermes", "skills")
    assert not os.path.abspath(recipes.__file__).startswith(os.path.abspath(skill))
    assert os.path.isdir(os.path.join(recipes.TOOLKIT, "worldgen"))


# ---------------------------------------------------------------- showcase

@pytest.mark.parametrize("gen", ["maze", "klein", "gyroid"])
def test_showcase_generators_regenerate_byte_identical(gen, tmp_path):
    out = tmp_path / f"{gen}.json"
    subprocess.run([sys.executable, os.path.join(HERE, f"{gen}.py"), str(out)], check=True, timeout=120)
    assert out.read_bytes() == open(os.path.join(EXAMPLES, f"{gen}.json"), "rb").read()


def test_examples_regenerate_from_the_recipes():
    assert S.r3(maze.maze_spec("hedge_maze", 15, seed=7, pillar="#d8c9a3", pillar_height=2.6, at=[45, 10])) == json.load(
        open(os.path.join(EXAMPLES, "maze.json"), encoding="utf-8"))
    assert surfaces.surface_spec("klein_bottle", "klein", at=[32, -28]) == json.load(
        open(os.path.join(EXAMPLES, "klein.json"), encoding="utf-8"))
    assert surfaces.surface_spec("gyroid_cloud", "gyroid", at=[0, -45]) == json.load(
        open(os.path.join(EXAMPLES, "gyroid.json"), encoding="utf-8"))


# ---------------------------------------------------------------- recipes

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


def test_fractals():
    assert len(fractals.menger_cells(1)) == 20 and len(fractals.menger_cells(2)) == 400
    parts = fractals.menger_parts(level=3, size=4)
    assert len(parts) == 2 and all(S._tris(p)[0] <= 20000 for p in parts)
    assert sum(S._tris(p)[0] for p in parts) == 36096
    assert len(fractals.sierpinski_parts(3)[0]["items"]) == 64
    for preset in (fractals.FERN, fractals.TREE, fractals.BUSH):
        parts = fractals.lsystem_parts(preset, size=3)
        stems = parts[0]["items"]
        assert 10 < len(stems) <= 3500
        top = max(it["at"][1] for it in stems)
        assert 2.0 < top <= 3.0001, "scaled to the requested height"


def test_surfaces_curves_patterns():
    v, f, c = surfaces.torus(nu=12, nv=6)
    assert len(v) == 72 and len(f) == 72 and len(c) == 72
    pts = curves.fit(curves.lorenz(steps=3000), size=6.0, lift=1.0, n=500)
    assert len(pts) == 500
    g = patterns.galaxy(2500)
    assert len(g) == 2500 and all(abs(c) < 100 for it in g for c in it["at"])
    assert len(patterns.phyllotaxis(300)) == 300


@pytest.mark.parametrize("kind", ["tower", "lighthouse", "castle", "temple", "bridge"])
def test_architecture_is_detailed_and_valid(kind):
    s = architecture.building_spec(f"b_{kind}", kind, near="plaza")
    assert S.check(s) == [] and len(s["parts"]) >= 8


@pytest.mark.parametrize("kind", ["cat", "horse", "dog", "giraffe", "fox", "penguin", "robin", "goldfish"])
def test_creatures_are_valid_low_poly_meshes(kind):
    parts = creatures.animal(kind, budget=2500)
    s = S.asset(f"a_{kind}", parts, near="plaza", role="animal")
    assert S.check(s) == []
    mesh = parts[0]
    assert mesh["shape"] == "mesh" and S._tris(mesh)[0] <= 2500 and len(mesh["face_colors"]) == len(mesh["faces"])
    assert len(set(mesh["face_colors"])) >= 3
    hidden = [p for p in parts[1:] if p.get("visible") is False]
    assert hidden and len(hidden) == len(parts) - 1 and mesh.get("collider") is False


def test_creature_proportions_follow_the_numbers():
    def size(parts):
        v = parts[0]["vertices"]
        return [max(p[k] for p in v) - min(p[k] for p in v) for k in range(3)]
    cat, horse, giraffe = (size(creatures.animal(k, budget=1500)) for k in ("cat", "horse", "giraffe"))
    assert cat[1] < 0.8 < horse[1] < giraffe[1]
    assert horse[2] > horse[0] * 3
    big = size(creatures.animal("cat", scale=3, budget=1500))
    assert abs(big[1] / cat[1] - 3) < 0.3


def test_creatures_in_pure_python(monkeypatch):
    monkeypatch.setattr(accel, "FORCE_PURE", True)
    parts = creatures.animal("cat", budget=2000)
    assert accel.mode() == "pure" and S._tris(parts[0])[0] <= 2000
    assert S.check(S.asset("pure_cat", parts, near="plaza")) == []


@pytest.mark.parametrize("mod,args", [
    ("maze", ["--cols", "6"]), ("architecture", ["--kind", "castle"]), ("creatures", ["--kind", "fox"]),
    ("fractals", ["--kind", "fern"]), ("surfaces", ["--kind", "seashell"]), ("curves", ["--kind", "knot"]),
    ("patterns", ["--kind", "phyllotaxis"])])
def test_recipe_mains_still_run(mod, args, tmp_path):
    p = subprocess.run([sys.executable, os.path.join(HERE, "recipes", f"{mod}.py"), f"r_{mod}", "--out", str(tmp_path),
                        *args], capture_output=True, text=True, timeout=120)
    assert p.returncode == 0, p.stderr
    assert (tmp_path / f"r_{mod}.spec.json").exists()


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
    "v_snowman": lambda: S.asset("v_snowman", creatures.snowman().parts("body", budget=1500), near="plaza"),
    **{f"v_{k}": (lambda k=k: architecture.building_spec(f"v_{k}", k, near="plaza"))
       for k in ("tower", "lighthouse", "castle", "temple", "bridge")},
    **{f"v_{k}": (lambda k=k: S.asset(f"v_{k}", creatures.animal(k, budget=2000), near="plaza", role="animal"))
       for k in ("cat", "horse", "fox")},
}

VALIDATE_JS = """
import { validateSpec, resolveSpec } from '%s';
import fs from 'node:fs';
const out = {};
const lm = { plaza: { at: [0, 0], radius: 3, kind: 'plaza' } };
for (const f of process.argv.slice(2)) {
  const spec = JSON.parse(fs.readFileSync(f, 'utf8'));
  const errs = validateSpec(spec, lm);
  out[spec.name] = errs.length ? errs : resolveSpec(spec, lm, { geometry: false }).stats;
}
console.log(JSON.stringify(out));
"""


@pytest.mark.skipif(shutil.which("node") is None, reason="node not installed")
def test_every_recipe_passes_the_world_validator(tmp_path):
    files = [S.write(build(), out=str(tmp_path), quiet=True) for build in BUILDERS.values()]
    script = tmp_path / "v.mjs"
    spec_js = "file:///" + os.path.join(ROOT, "stacks", "world", "public", "spec.js").replace("\\", "/").lstrip("/")
    script.write_text(VALIDATE_JS % spec_js, encoding="utf-8")
    p = subprocess.run(["node", str(script), *files], capture_output=True, text=True, timeout=120)
    assert p.returncode == 0, p.stderr
    res = json.loads(p.stdout)
    bad = {n: r for n, r in res.items() if isinstance(r, list)}
    assert not bad, bad
    for name, stats in res.items():
        e = S.estimate(json.load(open(os.path.join(tmp_path, f"{name}.spec.json"), encoding="utf-8")))
        assert (e["triangles"], e["instances"]) == (stats["triangles"], stats["instances"]), name
