"""Patterns: many copies of one small shape -> one `instances` part (one draw
call, up to 5000 copies; mind drawn triangles = copies x shape, max 300 000:
a box is 12, a sphere 120).

    from worldgen import patterns as P, spec as S
    items = P.phyllotaxis(600, spacing=0.12)
    S.write(S.asset("sunflower", [S.instances("seeds", {"shape": "sphere", "radius": 0.06}, items)],
                    near="plaza"))

Patterns: spiral_stairs-like spiral, phyllotaxis (sunflower), galaxy swarm,
ring, scatter (seeded random within a radius, e.g. rocks or flowers).

    python3 patterns.py [name] --kind galaxy|phyllotaxis|spiral
"""

if __name__ == "__main__" and not __package__:
    import os
    import sys
    sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import math
import random

from worldgen import spec as S

TAU = 2 * math.pi
GOLDEN = math.pi * (3 - math.sqrt(5))  # 137.5 degrees


def phyllotaxis(n=600, spacing=0.12, dome=0.6, colors=("#5b3a1e", "#c98f2b")):
    """Sunflower seed head: seed k at radius spacing*sqrt(k), angle k*137.5 deg,
    on a shallow dome (dome = height of its centre)."""
    rmax = spacing * math.sqrt(n)
    out = []
    for k in range(n):
        r, a = spacing * math.sqrt(k), k * GOLDEN
        y = dome * (1 - (r / rmax) ** 2)
        out.append(S.item([r * math.cos(a), y, r * math.sin(a)], color=S.gradient(list(colors), r / rmax)))
    return out


def spiral(n=240, turns=5, radius=4.0, height=3.0, colors=("#2b86c5", "#ff3cac")):
    """Copies wound up a widening spiral, each turned to face along it."""
    out = []
    for k in range(n):
        t = k / (n - 1)
        a = TAU * turns * t
        out.append(S.item([radius * t * math.cos(a), height * t, radius * t * math.sin(a)],
                          rotation=[0, -math.degrees(a), 0], scale=0.4 + 0.8 * t,
                          color=S.gradient(list(colors), t)))
    return out


def galaxy(n=2500, arms=2, radius=8.0, twist=0.85, thickness=0.5, seed=3):
    """Spiral galaxy: a dense bright core and `arms` trailing arms of stars
    with gaussian scatter (`twist` = turns an arm makes from core to rim);
    hot white-blue at the centre, red at the rim."""
    rnd = random.Random(seed)
    out = []
    for k in range(n):
        arm = k % arms
        t = rnd.random() ** 1.4  # more stars near the core
        r = radius * (0.08 + 0.92 * t)
        a = arm * TAU / arms + twist * TAU * t + rnd.gauss(0, 0.18)
        spread = 0.15 + 0.5 * (1 - t)
        x = r * math.cos(a) + rnd.gauss(0, spread)
        z = r * math.sin(a) + rnd.gauss(0, spread)
        y = rnd.gauss(0, thickness * (1 - t) ** 2 + 0.04)
        c = S.gradient(["#ffffff", "#9ad1ff", "#ffd27f", "#ff6b4a"], t)
        out.append(S.item([x, y, z], rotation=[rnd.uniform(0, 90), rnd.uniform(0, 90), 0],
                          scale=0.6 + 1.4 * (1 - t) * rnd.random(), color=c))
    return out


def ring(n, radius, y=0.0, face=True):
    """n copies evenly round a circle, optionally turned to face outward."""
    return [S.item([radius * math.sin(TAU * k / n), y, radius * math.cos(TAU * k / n)],
                   rotation=[0, math.degrees(TAU * k / n), 0] if face else None) for k in range(n)]


def scatter(n, radius, seed=1, min_gap=0.0, scale=(0.6, 1.4), colors=None):
    """Seeded random copies on the ground inside a disc (rocks, flowers,
    trees), optionally at least min_gap apart."""
    rnd = random.Random(seed)
    out, pts, tries = [], [], 0
    while len(out) < n and tries < n * 50:
        tries += 1
        r, a = radius * math.sqrt(rnd.random()), rnd.uniform(0, TAU)
        p = (r * math.cos(a), r * math.sin(a))
        if min_gap and any(math.dist(p, q) < min_gap for q in pts):
            continue
        pts.append(p)
        out.append(S.item([p[0], 0, p[1]], rotation=[0, rnd.uniform(0, 360), 0], scale=rnd.uniform(*scale),
                          color=rnd.choice(colors) if colors else None))
    return out


def pattern_spec(name, kind="galaxy", **place):
    if kind == "phyllotaxis":
        # a sunflower: the seed head tilted to face the front, petals round it
        tilt = [70, 0, 0]
        head = [0, 3.0, 0.2]
        petals = [dict(it, at=[it["at"][0] * 1.0, 0.0, it["at"][2]], scale=[0.42, 0.75, 0.1], color=c)
                  for it, c in zip(ring(28, 1.35, face=True), ["#f4c430", "#e9a800"] * 14)]
        for it in petals:  # lay each petal flat in the disc, pointing outward
            x, _, z = it["at"]
            it["rotation"] = S.frame([x, 0, z], [0, 1, 0])
            it["at"] = [x, 0.05, z]
        parts = [S.cylinder("stem", 0.1, 3.0, "#4f7d32"),
                 S.box("leaf_l", [0.9, 0.05, 0.35], "#5c9e3a", at=[-0.5, 1.3, 0], rotation=[0, 0, 20]),
                 S.box("leaf_r", [0.9, 0.05, 0.35], "#5c9e3a", at=[0.5, 1.8, 0], rotation=[0, 0, -20]),
                 S.cylinder("disc", 1.2, 0.18, "#6b4a1f", at=head, rotation=tilt),
                 S.instances("petals", {"shape": "cone", "radius": 0.5, "height": 1.0}, petals, at=head,
                             rotation=tilt, collider=False),
                 S.instances("seeds", {"shape": "sphere", "radius": 0.06}, phyllotaxis(420, 0.055, 0.1),
                             at=head, rotation=tilt, collider=False)]
    elif kind == "spiral":
        parts = [S.cylinder("base", 4.4, 0.2, "#555b66"),
                 S.instances("tiles", {"shape": "box", "size": [0.5, 0.12, 0.3]}, spiral(), at=[0, 0.3, 0])]
    else:
        parts = [S.cylinder("pedestal", 1.2, 1.4, "#333842"),
                 S.instances("stars", {"shape": "box", "size": [0.16, 0.16, 0.16]}, galaxy(), at=[0, 3.2, 0],
                             collider=False)]
    return S.asset(name, parts, **place)


if __name__ == "__main__":
    a = S.cli("galaxy_swarm", __doc__, kind="galaxy")
    S.write(pattern_spec(a.name, a.kind, **a.place), out=a.out)
