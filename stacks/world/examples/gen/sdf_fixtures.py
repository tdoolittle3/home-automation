"""SDF pipeline fixtures: hand-written formulas that exercise worldgen/sdf.py
end to end (compiler -> numpy mesh -> GLSL raymarch -> preview), with no
agent involved (docs/world.md "SDF parts").

NOT for the Hermes agent, same rule as recipes/: these live outside the
skill tree and the runner, and are deliberately abstract (no benchmark
subject, nothing recognisable). Each one stresses a different part of the
pipeline:

  spire     twist (distance overestimate -> step scale), smin, a colour ramp
  boulder   fbm displacement (noise in numpy vs GLSL), noise-driven colour
  lattice   a for-loop fractal fold (bounded loops, mod, many small holes)
  ring      animation with t (meshed at t = 0, moving in the world)

    python3 sdf_fixtures.py OUTDIR [mesh|shader|both]   # one asset JSON each
"""
import json
import os
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

import recipes  # noqa: E402,F401  (puts the toolkit on sys.path)
from worldgen import sdf as F  # noqa: E402
from worldgen import spec as S  # noqa: E402

FIXTURES = {
    "spire": ([[-1.1, 0.0, -1.1], [1.1, 5.0, 1.1]], '''
def sdf(p):
    q = twist(p - vec3(0.0, 2.2, 0.0), 0.9)
    body = sdRoundBox(q, vec3(0.42, 1.9, 0.42), 0.08)
    cap = sdOctahedron(p - vec3(0.0, 4.45, 0.0), 0.5)
    foot = sdCylinder(p - vec3(0.0, 0.2, 0.0), 0.2, 0.95)
    return min(smin(body, foot, 0.3), smin(cap, body, 0.15))

def color(p):
    return mix(vec3(0.22, 0.18, 0.42), vec3(0.98, 0.78, 0.36), smoothstep(0.2, 4.6, p.y))
'''),
    "boulder": ([[-2.0, -0.2, -1.8], [2.2, 2.6, 1.8]], '''
def sdf(p):
    d = sdEllipsoid(p - vec3(0.0, 1.0, 0.0), vec3(1.5, 1.0, 1.2))
    d = smin(d, sdSphere(p - vec3(1.0, 1.3, 0.3), 0.7), 0.5)
    return d + 0.18 * fbm(p * 1.7)

def color(p):
    n = fbm(p * 3.1 + vec3(4.0, 0.0, 0.0))
    moss = smoothstep(0.05, 0.35, n + 0.25 * (p.y - 1.2))
    return mix(vec3(0.42, 0.4, 0.37), vec3(0.28, 0.45, 0.2), moss)
'''),
    "lattice": ([[-1.6, 0.0, -1.6], [1.6, 3.2, 1.6]], '''
def sdf(p):
    q = p - vec3(0.0, 1.5, 0.0)
    d = sdBox(q, vec3(1.5))
    s = 1.0
    for i in range(3):
        a = mod(q * s / 1.5, 2.0) - 1.0
        s *= 3.0
        r = abs(1.0 - 3.0 * abs(a))
        c = (min(max(r.x, r.y), min(max(r.y, r.z), max(r.z, r.x))) - 1.0) * 1.5 / s
        d = max(d, c)
    return d

def color(p):
    return mix(vec3(0.2, 0.55, 0.6), vec3(0.9, 0.95, 0.85), smoothstep(0.0, 3.0, p.y))
'''),
    "ring": ([[-1.9, 0.0, -1.9], [1.9, 3.8, 1.9]], '''
def sdf(p):
    q = rotateX(p - vec3(0.0, 1.9, 0.0), 1.1 + 0.25 * sin(t * 0.8))
    q = rotateY(q, t * 0.5)
    wob = 0.06 * sin(atan(q.z, q.x) * 7.0 + t * 2.5)
    return sdTorus(q, 1.3, 0.24 + wob)

def color(p):
    return mix(vec3(0.95, 0.35, 0.25), vec3(1.0, 0.85, 0.3), 0.5 + 0.5 * sin(p.y * 3.0))
'''),
}


def build(name, render="both"):
    bounds, code = FIXTURES[name]
    t0 = time.time()
    parts = F.parts(code, bounds, render=render)
    dt = time.time() - t0
    a = S.asset(f"sdf_{name}", parts, near="plaza", role="sculpture")
    return a, dt


def main(argv):
    out = argv[1] if len(argv) > 1 else "."
    render = argv[2] if len(argv) > 2 else "both"
    os.makedirs(out, exist_ok=True)
    for name in FIXTURES:
        rep = F.check(FIXTURES[name][1], FIXTURES[name][0])
        a, dt = build(name, render)
        m = a["parts"][0]
        print(f"{name:8s} {len(m['faces']):5d} tris  {dt:5.2f} s  stats={rep['stats']} warnings={rep['warnings']}")
        with open(os.path.join(out, f"sdf_{name}.json"), "w", newline="\n") as f:
            json.dump(a, f)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
