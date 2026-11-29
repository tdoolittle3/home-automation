"""Space curves -> explicit points for a `tube` part (or `repeat: curve`).

    from worldgen import curves as C, spec as S
    pts = C.fit(C.lorenz(), size=6, lift=1.0)        # scaled into a 6 m box, 1 m up
    S.write(S.asset("lorenz", [S.cylinder("base", 1, 0.4, "#333842"),
                               S.tube("trail", pts, 0.08, gradient=["#ffd166", "#ef476f"], at=[0, 0, 0])],
                    near="plaza"))

Any formula works: compute points in a loop, then resample() to at most
2000 points and fit() into a sensible size. Curves: lorenz, torus_knot,
lissajous, helix, rose (flat flower), spiral.

    python3 curves.py [name] --kind lorenz|knot|lissajous|rose
"""

if __name__ == "__main__" and not __package__:
    import os
    import sys
    sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import math

from worldgen import spec as S

TAU = 2 * math.pi


def lorenz(steps=12000, dt=0.005, sigma=10.0, rho=28.0, beta=8.0 / 3.0, start=(0.1, 0.0, 0.0), skip=200):
    """The Lorenz attractor (RK4). Its z axis becomes our up (y)."""
    def d(p):
        x, y, z = p
        return (sigma * (y - x), x * (rho - z) - y, x * y - beta * z)
    p, out = tuple(start), []
    for i in range(steps):
        k1 = d(p)
        k2 = d(tuple(a + dt / 2 * b for a, b in zip(p, k1)))
        k3 = d(tuple(a + dt / 2 * b for a, b in zip(p, k2)))
        k4 = d(tuple(a + dt * b for a, b in zip(p, k3)))
        p = tuple(a + dt / 6 * (b + 2 * c + 2 * e + f) for a, b, c, e, f in zip(p, k1, k2, k3, k4))
        if i >= skip:
            out.append((p[0], p[2], p[1]))
    return out


def torus_knot(p=3, q=7, R=2.4, r=0.9, n=600):
    """(p, q) knot standing in the XY plane, facing front. Closed."""
    out = []
    for i in range(n):
        t = TAU * i / n
        w = R + r * math.cos(q * t)
        out.append((w * math.cos(p * t), w * math.sin(p * t), r * math.sin(q * t)))
    return out


def lissajous(a=3, b=2, c=5, size=(4, 4, 4), phase=math.pi / 2, n=600):
    return [(size[0] / 2 * math.sin(a * TAU * i / n + phase), size[1] / 2 * math.sin(b * TAU * i / n),
             size[2] / 2 * math.sin(c * TAU * i / n)) for i in range(n)]


def helix(radius=1.0, height=4.0, turns=4, n=200):
    return [(radius * math.cos(TAU * turns * i / (n - 1)), height * i / (n - 1),
             radius * math.sin(TAU * turns * i / (n - 1))) for i in range(n)]


def rose(k=5, radius=2.0, n=600, wobble=0.25):
    """A flat k-petal rose curve, gently waved in y so the tube shows depth."""
    return [(radius * math.cos(k * t) * math.cos(t), wobble * math.sin(3 * t), radius * math.cos(k * t) * math.sin(t))
            for t in (TAU * i / n for i in range(n))]


def spiral(radius=3.0, turns=4, height=0.0, n=300):
    return [(radius * (i / (n - 1)) * math.cos(TAU * turns * i / (n - 1)), height * i / (n - 1),
             radius * (i / (n - 1)) * math.sin(TAU * turns * i / (n - 1))) for i in range(n)]


def resample(points, n=1500, closed=False):
    """n points evenly spaced by arc length (max 2000 for a tube)."""
    pts = list(points) + ([points[0]] if closed else [])
    cum = [0.0]
    for a, b in zip(pts, pts[1:]):
        cum.append(cum[-1] + math.dist(a, b))
    total, out, j = cum[-1] or 1.0, [], 0
    count = n if closed else n - 1
    for i in range(n):
        s = total * i / count
        while j < len(cum) - 2 and cum[j + 1] < s:
            j += 1
        seg = (cum[j + 1] - cum[j]) or 1.0
        t = (s - cum[j]) / seg
        out.append(tuple(a + (b - a) * t for a, b in zip(pts[j], pts[j + 1])))
    return out


def fit(points, size=5.0, lift=0.0, n=1500, closed=False):
    """Resample to n points, centre on x/z, scale so the largest side is
    `size` m, and put the lowest point `lift` m above the part origin."""
    pts = resample(points, min(n, S.LIMITS["points"]), closed)
    lo = [min(p[k] for p in pts) for k in range(3)]
    hi = [max(p[k] for p in pts) for k in range(3)]
    span = max(h - l for h, l in zip(hi, lo)) or 1.0
    f = size / span
    cx, cz = (lo[0] + hi[0]) / 2, (lo[2] + hi[2]) / 2
    return [[round((p[0] - cx) * f, 3), round((p[1] - lo[1]) * f + lift, 3), round((p[2] - cz) * f, 3)] for p in pts]


def curve_spec(name, kind="lorenz", **place):
    if kind == "lorenz":
        pts = fit(lorenz(), size=6.0, lift=1.2)
        art = S.tube("trail", pts, 0.07, segments=6, gradient=["#ffd166", "#ef476f"], at=[0, 0, 0])
    elif kind == "knot":
        pts = fit(torus_knot(), size=5.0, lift=1.0, n=600, closed=True)
        art = S.tube("knot", pts, 0.3, closed=True, gradient=["#ff3cac", "#2b86c5"], at=[0, 0, 0])
    elif kind == "lissajous":
        pts = fit(lissajous(), size=5.0, lift=1.0, n=900, closed=True)
        art = S.tube("figure", pts, 0.12, closed=True, gradient=["#06d6a0", "#118ab2"], at=[0, 0, 0])
    else:
        pts = fit(rose(), size=5.0, lift=1.4, n=900, closed=True)
        art = S.tube("petals", pts, 0.1, closed=True, gradient=["#ff8fab", "#fb6f92"], at=[0, 0, 0])
    lo = min(p[1] for p in pts)
    parts = [S.cylinder("base", 1.0, 0.3, "#333842"),
             S.cylinder("stem", 0.06, max(0.05, lo - 0.3 + 0.1), "#555b66", attach=S.on("base", "top")),
             art]
    return S.asset(name, parts, **place)


if __name__ == "__main__":
    a = S.cli("lorenz_trail", __doc__, kind="lorenz")
    S.write(curve_spec(a.name, a.kind, **a.place), out=a.out)
