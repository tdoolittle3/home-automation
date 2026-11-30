"""Geometry tools: turn YOUR numbers, formulas and functions into mesh /
tube / instance data. Nothing here knows what any object looks like -- you
supply the formula, the profile, the points; these do the sampling,
indexing, transforming and budget-keeping.

    from worldgen import geometry as G, spec as S
    import math
    def f(u, v):                      # your surface; u, v run over the ranges you give
        return (math.cos(u) * (1 + v), v * 2, math.sin(u) * (1 + v))
    V, F, C = G.parametric_surface(f, (0, 2 * math.pi), (0, 1), res=(48, 8), wrap_u=True,
                                   color=lambda u, v: S.hsv(v * 0.3))
    parts = G.mesh_from_arrays("shell", V, F, colors=C)          # split under the per-part cap
    S.write(S.asset("my_thing", parts, near="plaza"))

Meshes are plain lists: vertices [[x, y, z], ...], faces [[i, j, k(, l)], ...].
Surfaces / curves:
  parametric_surface(f, u_range, v_range, res, wrap_u, wrap_v, color)
  param_mesh(f, nu, nv, ...)        same, u and v in 0..1
  heightfield(h, size, n, color)    y = h(x, z) over a square
  sample_curve(f, t_range, n)       points of f(t) -> (x, y, z)
  resample(points, n, closed)       evenly by arc length
  fit(points, size, lift, n)        resample + centre + scale into a box
Parts (each returns a list of parts or one part, ready for spec.asset):
  mesh_from_arrays(pid, V, F, colors | face_colors)   split over 20 000 triangles
  tube_from_points(pid, points, radius, closed, ...)  resampled to <= 2000 points
  lathe(pid, profile, ...), extrude_polygon(...)      (from spec, checked here)
Transforms on vertex lists (return new lists):
  translate scale rotate (Euler degrees, three.js XYZ) mirror transform(matrix)
  merge([(V, F, C), ...])  bounds(V)  ground(V)  centre(V)  normalise(V, size)
Placement helpers (positions for spec.item / instances):
  ring(n, radius)  grid_points(nx, nz, step)  scatter(n, radius, seed, min_gap)
"""

if __name__ == "__main__" and not __package__:
    import os
    import sys
    sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import math
import random

from worldgen import spec as S

TAU = 2 * math.pi


# ---------------------------------------------------------------- surfaces

def param_mesh(fn, nu, nv, wrap_u=False, wrap_v=False, color=None):
    """Sample fn(u, v) for u, v in 0..1 on an nu x nv grid of quads.
    wrap_u / wrap_v join the seam (a closed tube wraps u; a closed ring
    wraps both). color(u, v) -> "#rrggbb" gives per-vertex colours.
    Returns (vertices, faces, colors|None)."""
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


def parametric_surface(f, u_range=(0.0, 1.0), v_range=(0.0, 1.0), res=(48, 16), wrap_u=False,
                       wrap_v=False, color=None):
    """Your surface f(u, v) -> (x, y, z), u over u_range and v over v_range,
    res = (quads along u, quads along v): 2 * nu * nv triangles, so keep it
    under 20 000 per part (96 x 96 is 18 432). color(u, v) gets the same
    u, v as f. wrap_u: the u = end column IS the u = start column (a closed
    loop: do this only when f really closes, else you get a torn seam)."""
    (u0, u1), (v0, v1) = u_range, v_range
    nu, nv = res
    U = lambda a: u0 + (u1 - u0) * a  # noqa: E731
    V = lambda b: v0 + (v1 - v0) * b  # noqa: E731
    return param_mesh(lambda a, b: f(U(a), V(b)), nu, nv, wrap_u, wrap_v,
                      (lambda a, b: color(U(a), V(b))) if color else None)


def heightfield(h, size=20.0, n=48, color=None):
    """Ground-like sheet: y = h(x, z) over a size x size square centred on
    the origin, n x n quads. color(x, y, z) -> hex per vertex."""
    def f(u, v):
        x, z = (u - 0.5) * size, (v - 0.5) * size
        return (x, h(x, z), z)
    verts, faces, _ = param_mesh(f, n, n)
    cols = [color(*p) for p in verts] if color else None
    return verts, faces, cols


# ---------------------------------------------------------------- curves

def sample_curve(f, t_range=(0.0, 1.0), n=400, closed=False):
    """n points of your curve f(t) -> (x, y, z). closed=True omits the
    end point (it equals the start) for a closed tube."""
    t0, t1 = t_range
    count = n if closed else max(1, n - 1)
    return [tuple(f(t0 + (t1 - t0) * i / count)) for i in range(n)]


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


# ---------------------------------------------------------------- parts

def mesh_from_arrays(pid, vertices, faces, colors=None, face_colors=None, **kw):
    """Your vertex/face arrays as mesh part(s). Over the per-part cap
    (20 000 triangles) it splits by faces into pid, pid_2, ... (needs
    face_colors or one colour, not per-vertex colours, to split). Returns a
    LIST of parts; accepts numpy arrays."""
    vertices = S.r3(vertices)
    faces = [list(map(int, f)) for f in (faces.tolist() if hasattr(faces, "tolist") else faces)]
    tris = sum(2 if len(f) == 4 else 1 for f in faces)
    if tris <= S.LIMITS["part_triangles"]:
        return [S.mesh(pid, vertices, faces, colors=colors, face_colors=face_colors, **kw)]
    if colors is not None:
        raise S.SpecError(f"{pid}: {tris} triangles with per-vertex colours can't be split; "
                          "lower the resolution or pass face_colors")
    return S.split_mesh(pid, vertices, faces, face_colors=face_colors, **kw)


def tube_from_points(pid, points, radius, closed=False, segments=8, radius_end=None, gradient=None,
                     color=None, **kw):
    """A tube through your points, resampled by arc length when there are
    more than the server allows: 2000 points, and 20 000 triangles per part
    (2 x segments per point, so 1250 points at 8 segments). radius_end
    tapers it; gradient = colour stops along it."""
    pts = list(points)
    cap = min(S.LIMITS["points"], (S.LIMITS["part_triangles"] - (0 if closed else 2 * segments)) // (2 * segments)
              + (0 if closed else 1))
    if len(pts) > cap:
        pts = resample(pts, cap, closed)
    if len(pts) < 2:
        raise S.SpecError(f"{pid}: a tube needs at least 2 points")
    kw.setdefault("at", [0, 0, 0])
    return S.tube(pid, S.r3([list(p) for p in pts]), radius, closed=closed, segments=segments,
                  radius_end=radius_end, gradient=gradient, color=color, **kw)


def lathe(pid, profile, segments=16, gradient=None, color=None, **kw):
    """Your profile [[radius, y], ...] (bottom to top, radius >= 0) revolved
    around +Y. Checked: 2..200 points, no negative radius."""
    if not 2 <= len(profile) <= S.LIMITS["profile"]:
        raise S.SpecError(f"{pid}: lathe profile needs 2..{S.LIMITS['profile']} points, has {len(profile)}")
    if any(p[0] < 0 for p in profile):
        raise S.SpecError(f"{pid}: lathe profile radius must be >= 0")
    return S.lathe(pid, S.r3([list(p) for p in profile]), segments=segments, gradient=gradient,
                   color=color, **kw)


def extrude_polygon(pid, polygon, height, color=None, **kw):
    """Your footprint [[x, z], ...] (simple outline, 3..200 points) pulled up."""
    if not 3 <= len(polygon) <= S.LIMITS["polygon"]:
        raise S.SpecError(f"{pid}: polygon needs 3..{S.LIMITS['polygon']} points, has {len(polygon)}")
    return S.extrude_polygon(pid, S.r3([list(p) for p in polygon]), height, color, **kw)


# ---------------------------------------------------------------- transforms

def translate(verts, d):
    return [[v[0] + d[0], v[1] + d[1], v[2] + d[2]] for v in verts]


def scale(verts, s, origin=(0, 0, 0)):
    """s = one factor or [sx, sy, sz], about origin."""
    s = [s] * 3 if isinstance(s, (int, float)) else list(s)
    return [[origin[k] + (v[k] - origin[k]) * s[k] for k in range(3)] for v in verts]


def transform(verts, m, origin=(0, 0, 0)):
    """Apply a 3x3 matrix (rows) about origin."""
    o = origin
    return [[o[k] + m[k][0] * (v[0] - o[0]) + m[k][1] * (v[1] - o[1]) + m[k][2] * (v[2] - o[2])
             for k in range(3)] for v in verts]


def rotate(verts, euler, origin=(0, 0, 0)):
    """Euler degrees [x, y, z] in three.js XYZ order (same as a part's rotation)."""
    return transform(verts, S.rot_matrix(euler), origin)


def rotate_axis(verts, axis, degrees, origin=(0, 0, 0)):
    n = S.vlen(axis) or 1.0
    return transform(verts, S.axis_angle_matrix([c / n for c in axis], math.radians(degrees)), origin)


def mirror(verts, faces=None, axis=0):
    """Reflect across the plane axis = 0 (0 = x, 1 = y, 2 = z). Pass faces
    too and they come back with reversed winding (so they still face out):
    returns (verts, faces) then, else just verts."""
    v2 = [[-v[k] if k == axis else v[k] for k in range(3)] for v in verts]
    if faces is None:
        return v2
    return v2, [list(reversed(f)) for f in faces]


def matmul(a, b):
    """3x3 @ 3x3 (rows): chain rotations, then transform() once."""
    return [[sum(a[i][k] * b[k][j] for k in range(3)) for j in range(3)] for i in range(3)]


def merge(meshes):
    """[(verts, faces, colors_or_None), ...] -> one (verts, faces, colors).
    Colours: per-vertex lists, or one "#rrggbb" for a whole mesh."""
    V, F, C = [], [], []
    any_col = any(m[2] for m in meshes if len(m) > 2)
    for m in meshes:
        v, f = m[0], m[1]
        c = m[2] if len(m) > 2 else None
        base = len(V)
        V += [list(p) for p in v]
        F += [[base + i for i in face] for face in f]
        if any_col:
            C += c if isinstance(c, list) else [c or "#cccccc"] * len(v)
    return V, F, (C if any_col else None)


def bounds(verts):
    """(lo [x, y, z], hi [x, y, z])."""
    return ([min(v[k] for v in verts) for k in range(3)], [max(v[k] for v in verts) for k in range(3)])


def ground(verts):
    """Lift/lower so the lowest vertex sits on y = 0."""
    lo = min(v[1] for v in verts)
    return [[v[0], v[1] - lo, v[2]] for v in verts]


def centre(verts):
    """Centre on x/z (y untouched)."""
    lo, hi = bounds(verts)
    return translate(verts, [-(lo[0] + hi[0]) / 2, 0, -(lo[2] + hi[2]) / 2])


def normalise(verts, size):
    """Scale so the largest side is `size` m, centred on x/z, on the ground."""
    lo, hi = bounds(verts)
    span = max(h - l for h, l in zip(hi, lo)) or 1.0
    return ground(centre(scale(verts, size / span)))


# ---------------------------------------------------------------- placement helpers

def ring(n, radius, y=0.0, face=True, phase=0.0):
    """n items evenly round a circle (as spec.item dicts), optionally turned
    to face outward."""
    out = []
    for k in range(n):
        a = TAU * k / n + phase
        out.append(S.item([radius * math.sin(a), y, radius * math.cos(a)],
                          rotation=[0, math.degrees(a), 0] if face else None))
    return out


def grid_points(nx, nz, step, y=0.0):
    """nx x nz positions centred on the origin (as [x, y, z] lists)."""
    return [[(i - (nx - 1) / 2) * step, y, (k - (nz - 1) / 2) * step] for i in range(nx) for k in range(nz)]


def scatter(n, radius, seed=1, min_gap=0.0, scale=(0.6, 1.4), colors=None):
    """Seeded random items on the ground inside a disc, optionally at least
    min_gap apart, random turn and size."""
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
