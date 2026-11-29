"""Surfaces: any parametric f(u, v) -> (x, y, z) becomes a `mesh` part, plus
heightfield terrain and gyroid voxels (`instances`).

    from worldgen import surfaces as F, spec as S
    import math
    def f(u, v):            # u, v run 0..1
        return (math.cos(u * 6.283) * 2, v * 3, math.sin(u * 6.283) * 2)
    verts, faces, cols = F.param_mesh(f, 48, 12, wrap_u=True, color=lambda u, v: S.hsv(v))
    S.write(S.asset("ribbon", [S.mesh("s", verts, faces, colors=cols, at=[0, 0, 0])], near="plaza"))

Presets: torus, klein (figure-8 Klein bottle), mobius, seashell, wave_terrain,
gyroid. nu * nv quads = 2 * nu * nv triangles: keep that under 20 000 per
part (e.g. 96 x 64).

    python3 surfaces.py [name] --kind seashell|klein|torus|mobius|terrain|gyroid
"""

if __name__ == "__main__" and not __package__:
    import os
    import sys
    sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import colorsys
import math

from worldgen import spec as S

TAU = 2 * math.pi


def param_mesh(fn, nu, nv, wrap_u=False, wrap_v=False, color=None):
    """Sample fn(u, v) for u, v in 0..1 on an nu x nv grid of quads.
    wrap_u / wrap_v join the seam (a torus wraps both). color(u, v) ->
    "#rrggbb" gives per-vertex colours. Returns (vertices, faces, colors)."""
    cu = nu if wrap_u else nu + 1
    cv = nv if wrap_v else nv + 1
    verts, cols = [], []
    for i in range(cu):
        u = i / nu
        for j in range(cv):
            v = j / nv
            verts.append([round(c, 3) for c in fn(u, v)])
            if color:
                cols.append(color(u, v))
    faces = []
    for i in range(nu):
        for j in range(nv):
            i2 = (i + 1) % cu
            j2 = (j + 1) % cv
            faces.append([i * cv + j, i * cv + j2, i2 * cv + j2, i2 * cv + j])
    return verts, faces, (cols or None)


def _hsv_floor(h, s, v):
    # the shipped examples truncate (int(x * 255)); kept so they regenerate exactly
    r, g, b = colorsys.hsv_to_rgb(h, s, v)
    return "#%02x%02x%02x" % (int(r * 255), int(g * 255), int(b * 255))


def torus(R=2.0, r=0.7, nu=48, nv=16, colors=("#ff3cac", "#2b86c5")):
    def f(u, v):
        a, b = u * TAU, v * TAU
        return ((R + r * math.cos(b)) * math.cos(a), r * math.sin(b), (R + r * math.cos(b)) * math.sin(a))
    return param_mesh(f, nu, nv, True, True, lambda u, v: S.gradient(list(colors), abs(2 * u - 1)))


def klein(U=96, V=32, A=2.2, scale=1.4):
    """Figure-8 Klein bottle. The u seam joins with v flipped (the Klein
    twist), so the grid keeps a duplicate seam column instead of wrapping."""
    verts, colors, faces = [], [], []
    for i in range(U + 1):
        u = TAU * i / U
        c = _hsv_floor(i / U, 0.7, 1.0)
        for j in range(V):
            v = TAU * j / V
            w = A + math.cos(u / 2) * math.sin(v) - math.sin(u / 2) * math.sin(2 * v)
            x, z = w * math.cos(u), w * math.sin(u)
            y = math.sin(u / 2) * math.sin(v) + math.cos(u / 2) * math.sin(2 * v)
            verts.append([round(x * scale, 3), round(y * scale, 3), round(z * scale, 3)])
            colors.append(c)
    for i in range(U):
        for j in range(V):
            a, b = i * V + j, i * V + (j + 1) % V
            c, d = (i + 1) * V + (j + 1) % V, (i + 1) * V + j
            faces.append([a, b, c, d])
    return verts, faces, colors


def mobius(R=2.0, width=1.2, nu=64, nv=6, colors=("#f1c40f", "#c0392b")):
    def f(u, v):
        a, s = u * TAU, (v - 0.5) * width
        return ((R + s * math.cos(a / 2)) * math.cos(a), s * math.sin(a / 2), (R + s * math.cos(a / 2)) * math.sin(a))
    return param_mesh(f, nu, nv, False, False, lambda u, v: S.gradient(list(colors), u))


def seashell(turns=3.0, height=3.0, width=1.0, nu=24, nv=150, colors=("#f6e2c4", "#d98b5f", "#7a3b2e")):
    """A conch (Paul Bourke's seashell): a tube that shrinks as it winds up a
    cone, whorls touching. Spire up, widest whorl at the bottom. u runs
    round the tube, v from the base to the tip."""
    def f(u, v):
        a, r = u * TAU, 1 - v
        w = r * (1 + math.cos(a)) * width
        t = v * turns * TAU
        return (w * math.cos(t), height * v + 0.6 * width * math.sin(a) * r, w * math.sin(t))

    def col(u, v):
        c = S.gradient(list(colors), v)
        return S.shade(c, 0.72) if (v * turns * 8) % 1 < 0.22 else c  # growth bands
    return param_mesh(f, nu, nv, True, False, col)


def heightfield(h, size=20.0, n=48, color=None):
    """Terrain: h(x, z) -> y over a size x size square, n x n quads.
    color(x, y, z) -> hex per vertex."""
    def f(u, v):
        x, z = (u - 0.5) * size, (v - 0.5) * size
        return (x, h(x, z), z)
    verts, faces, _ = param_mesh(f, n, n)
    cols = [color(*p) for p in verts] if color else None
    return verts, faces, cols


def terrain_colors(lo, hi):
    """Sand / grass / rock / snow by height between lo and hi."""
    def c(x, y, z):
        t = (y - lo) / ((hi - lo) or 1)
        return "#d8c48a" if t < 0.15 else "#5d9b46" if t < 0.55 else "#7d7468" if t < 0.82 else "#f2f4f6"
    return c


def wave_terrain(size=20.0, n=48, amp=1.6):
    h = lambda x, z: amp * (math.sin(x * 0.45) * math.cos(z * 0.38) + 0.5 * math.sin(x * 0.9 + z * 0.7) + 1.5)  # noqa: E731
    return heightfield(h, size, n, terrain_colors(0, amp * 3))


def gyroid(N=26, cell=0.4, thickness=0.3, period=13):
    """Gyroid voxel cloud inside a sphere: items for instances(), coloured by
    height. sin x cos y + sin y cos z + sin z cos x = 0."""
    R = N / 2
    items = []
    for i in range(N):
        for j in range(N):
            for k in range(N):
                cx, cy, cz = i - N / 2 + 0.5, j - N / 2 + 0.5, k - N / 2 + 0.5
                if cx * cx + cy * cy + cz * cz > R * R:
                    continue
                s = TAU / period
                x, y, z = cx * s, cy * s, cz * s
                g = math.sin(x) * math.cos(y) + math.sin(y) * math.cos(z) + math.sin(z) * math.cos(x)
                if abs(g) > thickness:
                    continue
                items.append({"at": [round(cx * cell, 3), round((cy + N / 2) * cell, 3), round(cz * cell, 3)],
                              "color": _hsv_floor((j / N) * 0.8, 0.75, 0.95)})
    return items


def surface_spec(name, kind="seashell", **place):
    if kind == "gyroid":
        items = gyroid()
        parts = [S.instances("voxels", {"shape": "box", "size": [0.36, 0.36, 0.36]}, items, at=[0, 0.3, 0]),
                 S.cylinder("plinth", 2.8, 0.3, "#555b66")]
        return S.asset(name, parts, **place)
    if kind == "klein":
        v, f, c = klein()
        parts = [S.mesh("surface", v, f, colors=c, at=[0, 4.2, 0], rotation=[20, 0, 10]),
                 S.cylinder("base", 1.2, 1.8, "#333842")]
        return S.asset(name, parts, **place)
    if kind == "terrain":
        v, f, c = wave_terrain()
        return S.asset(name, [S.mesh("land", v, f, colors=c)], role="terrain", **place)
    gen = {"seashell": seashell, "torus": torus, "mobius": mobius}[kind]
    v, f, c = gen()
    parts = [S.cylinder("plinth", 1.6, 0.5, "#555b66"),
             S.mesh("surface", v, f, colors=c, attach=S.on("plinth", "top"))]
    return S.asset(name, parts, **place)


if __name__ == "__main__":
    a = S.cli("seashell", __doc__, kind="seashell")
    S.write(surface_spec(a.name, a.kind, **a.place), out=a.out)
