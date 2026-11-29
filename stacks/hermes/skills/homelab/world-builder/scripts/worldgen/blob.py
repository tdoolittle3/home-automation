"""Organic shapes: signed-distance primitives blended with smooth unions,
meshed into ONE low-poly `mesh` part with per-face colours, plus invisible
primitive colliders that match the blobs (so a walk-into or a shot feels
like the shape, not its bounding box).

    from worldgen import blob as B, spec as S
    b = B.Blob(smooth=0.08)
    b.add(B.ellipsoid([0, 0.6, 0], [0.35, 0.3, 0.6]), color="#e0a96d")    # body
    b.add(B.sphere([0, 0.85, 0.6], 0.2), color="#e0a96d")                  # head
    b.add(B.capsule([0, 0.6, -0.5], [0, 1.0, -0.9], 0.05), color="#8a5a33")
    b.cut(B.sphere([0, 0.9, 0.78], 0.04))                                  # a dent
    S.write(S.asset("blobby", b.parts("body", budget=3000), near="plaza"))

Primitives (positions in metres, part coordinates; rotation = Euler degrees
like any part): sphere, ellipsoid, capsule (a -> b, radius, optional end
radius = a tapered limb or a cone), box (half sizes, optional rounding),
torus (ring in the XZ plane). Blob.add = smooth union (k = how far the
blend reaches, metres), Blob.cut = smooth subtraction, Blob.keep =
intersection. A colour may be "#rrggbb" or a function (x, y, z) -> colour
(spots, stripes, a pale belly).

Meshing: the field is sampled on a grid (resolution = cells along the
longest side) and meshed with scikit-image's marching cubes when present,
else a small pure-Python surface-nets mesher (coarser default resolution,
slower, same output shape). Then vertex clustering brings it under
`budget` triangles: the low-poly look and a small JSON. Each face takes the
colour of the primitive nearest to it.

    python3 blob.py [name]      # a blobby snowman
"""

if __name__ == "__main__" and not __package__:
    import os
    import sys
    sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import math

from worldgen import accel
from worldgen import spec as S

DEFAULT_RES = {"numpy": 72, "pure": 34}


class _Py:
    """Scalar maths for the pure-Python path: the SDFs below are written once
    against this interface and work on floats or numpy arrays alike."""
    sqrt = staticmethod(math.sqrt)
    maximum = staticmethod(max)
    minimum = staticmethod(min)
    abs = staticmethod(abs)

    @staticmethod
    def clip(x, lo, hi):
        return lo if x < lo else hi if x > hi else x


def _np_backend(np):
    class _Np:
        sqrt = np.sqrt
        maximum = np.maximum
        minimum = np.minimum
        abs = np.abs
        clip = staticmethod(np.clip)
    return _Np


# ---------------------------------------------------------------- primitives

class Prim:
    """One SDF primitive. `rot` = Euler degrees; centre `c`."""

    def __init__(self, kind, c, rot=None, **params):
        self.kind, self.c, self.params = kind, [float(x) for x in c], params
        self.rot = list(rot) if rot else None
        self.m = S.rot_matrix(self.rot) if self.rot else None

    def local(self, x, y, z):
        x, y, z = x - self.c[0], y - self.c[1], z - self.c[2]
        if self.m is None:
            return x, y, z
        m = self.m  # world -> local = transpose
        return (m[0][0] * x + m[1][0] * y + m[2][0] * z,
                m[0][1] * x + m[1][1] * y + m[2][1] * z,
                m[0][2] * x + m[1][2] * y + m[2][2] * z)

    def sdf(self, x, y, z, B):
        k, P = self.kind, self.params
        if k == "capsule":  # world-space segment; no centre/rotation needed
            a, b, r1, r2 = P["a"], P["b"], P["r"], P["r2"]
            pax, pay, paz = x - a[0], y - a[1], z - a[2]
            bax, bay, baz = b[0] - a[0], b[1] - a[1], b[2] - a[2]
            bb = bax * bax + bay * bay + baz * baz or 1e-9
            h = B.clip((pax * bax + pay * bay + paz * baz) / bb, 0.0, 1.0)
            dx, dy, dz = pax - bax * h, pay - bay * h, paz - baz * h
            return B.sqrt(dx * dx + dy * dy + dz * dz) - (r1 + (r2 - r1) * h)
        x, y, z = self.local(x, y, z)
        if k == "sphere":
            return B.sqrt(x * x + y * y + z * z) - P["r"]
        if k == "ellipsoid":
            rx, ry, rz = P["radii"]
            k0 = B.sqrt((x / rx) ** 2 + (y / ry) ** 2 + (z / rz) ** 2)
            k1 = B.sqrt((x / (rx * rx)) ** 2 + (y / (ry * ry)) ** 2 + (z / (rz * rz)) ** 2)
            return k0 * (k0 - 1.0) / B.maximum(k1, 1e-9)
        if k == "box":
            hx, hy, hz = P["half"]
            rr = P["round"]
            qx, qy, qz = B.abs(x) - hx + rr, B.abs(y) - hy + rr, B.abs(z) - hz + rr
            ox, oy, oz = B.maximum(qx, 0.0), B.maximum(qy, 0.0), B.maximum(qz, 0.0)
            return B.sqrt(ox * ox + oy * oy + oz * oz) + B.minimum(B.maximum(qx, B.maximum(qy, qz)), 0.0) - rr
        if k == "torus":
            q = B.sqrt(x * x + z * z) - P["R"]
            return B.sqrt(q * q + y * y) - P["r"]
        raise ValueError(k)

    def bounds(self):
        """Loose axis-aligned box (lo, hi)."""
        P = self.params
        if self.kind == "capsule":
            r = max(P["r"], P["r2"])
            return ([min(P["a"][i], P["b"][i]) - r for i in range(3)], [max(P["a"][i], P["b"][i]) + r for i in range(3)])
        e = {"sphere": lambda: P["r"], "ellipsoid": lambda: max(P["radii"]),
             "box": lambda: S.vlen(P["half"]), "torus": lambda: P["R"] + P["r"]}[self.kind]()
        return [c - e for c in self.c], [c + e for c in self.c]

    def collider(self, pid, color):
        """The matching primitive part (invisible, collider only), or None."""
        P, rot = self.params, self.rot
        if self.kind == "sphere":
            return S.sphere(pid, max(0.02, P["r"]), color, at=self.c, visible=False)
        if self.kind == "ellipsoid":
            return S.sphere(pid, 1.0, color, scale=[max(0.02, r) for r in P["radii"]], rotation=rot, at=self.c,
                            visible=False)
        if self.kind == "capsule":
            c, length, r3 = S.segment(P["a"], P["b"])
            r = max(0.02, (P["r"] + P["r2"]) / 2)
            return S.cylinder(pid, r, max(0.02, length + r), color, at=c, rotation=r3, visible=False)
        if self.kind == "box":
            return S.box(pid, [max(0.02, 2 * h) for h in P["half"]], color, at=self.c, rotation=rot, visible=False)
        return None  # torus: no primitive collider; the visual mesh is it


def sphere(c, r):
    return Prim("sphere", c, r=r)


def ellipsoid(c, radii, rot=None):
    return Prim("ellipsoid", c, rot, radii=[float(r) for r in radii])


def capsule(a, b, r, r2=None):
    """A limb from a to b, radius r (r2 at b: tapered; r2 near 0 = a cone)."""
    a, b = [float(x) for x in a], [float(x) for x in b]
    return Prim("capsule", [(a[i] + b[i]) / 2 for i in range(3)], a=a, b=b, r=r, r2=r if r2 is None else r2)


def box(c, half, rot=None, round=0.0):  # noqa: A002
    return Prim("box", c, rot, half=[float(h) for h in half], round=min(round, min(half)))


def torus(c, R, r, rot=None):
    return Prim("torus", c, rot, R=R, r=r)


# ---------------------------------------------------------------- the blob

def _smin(a, b, k, B):
    if k <= 0:
        return B.minimum(a, b)
    h = B.clip(0.5 + 0.5 * (b - a) / k, 0.0, 1.0)
    return b + (a - b) * h - k * h * (1.0 - h)


def _smax(a, b, k, B):
    return -_smin(-a, -b, k, B)


class Blob:
    def __init__(self, smooth=0.1):
        self.smooth = smooth
        self.ops = []  # (op, prim, k, color, collider)

    def add(self, prim, color="#cccccc", k=None, collider=True):
        """Smooth union. collider=False for small details (ears, whiskers)."""
        self.ops.append(("add", prim, self.smooth if k is None else k, color, collider))
        return prim

    def cut(self, prim, k=None):
        """Smooth subtraction (carve a mouth, an eye socket, a hollow)."""
        self.ops.append(("cut", prim, self.smooth * 0.5 if k is None else k, None, False))
        return prim

    def keep(self, prim, k=0.0):
        """Intersection: keep only what is also inside prim."""
        self.ops.append(("keep", prim, k, None, False))
        return prim

    def field(self, x, y, z, B=_Py):
        d = None
        for op, p, k, _, _ in self.ops:
            v = p.sdf(x, y, z, B)
            if d is None:
                d = v
            elif op == "add":
                d = _smin(d, v, k, B)
            elif op == "cut":
                d = _smax(d, -v, k, B)
            else:
                d = _smax(d, v, k, B)
        return d

    def bounds(self):
        lo, hi = [1e9] * 3, [-1e9] * 3
        for op, p, k, _, _ in self.ops:
            if op != "add":
                continue
            a, b = p.bounds()
            lo = [min(lo[i], a[i] - k) for i in range(3)]
            hi = [max(hi[i], b[i] + k) for i in range(3)]
        return lo, hi

    def color_at(self, x, y, z):
        best, col = None, "#cccccc"
        for op, p, _, c, _ in self.ops:
            if op != "add" or c is None:
                continue
            v = p.sdf(x, y, z, _Py)
            if best is None or v < best:
                best, col = v, c
        return col(x, y, z) if callable(col) else col

    # ------------------------------------------------------------ meshing

    def mesh(self, res=None, budget=3000):
        """(vertices, faces, face_colors) of the zero surface, at most
        `budget` triangles."""
        np = accel.numpy()
        res = res or DEFAULT_RES["numpy" if np is not None else "pure"]
        lo, hi = self.bounds()
        span = max(hi[i] - lo[i] for i in range(3))
        h = span / res
        lo = [v - 1.5 * h for v in lo]
        dims = [int(math.ceil((hi[i] - lo[i]) / h)) + 3 for i in range(3)]
        mc = accel.marching_cubes()
        if np is not None:
            xs = [lo[i] + h * np.arange(dims[i]) for i in range(3)]
            X, Y, Z = np.meshgrid(*xs, indexing="ij")
            vol = self.field(X, Y, Z, _np_backend(np))
            if mc is not None:
                v, f, _, _ = mc(vol, 0.0, spacing=(h, h, h))
                verts = (v + np.array(lo)).tolist()
                faces = f.tolist()
            else:
                verts, faces = surface_nets(vol.ravel().tolist(), dims, lo, h)
        else:
            vals = [self.field(lo[0] + i * h, lo[1] + j * h, lo[2] + k * h)
                    for i in range(dims[0]) for j in range(dims[1]) for k in range(dims[2])]
            verts, faces = surface_nets(vals, dims, lo, h)
        if not faces:
            raise S.SpecError("blob has no surface: are the primitives inside the sampling box / too small?")
        # coarser and coarser clustering of the ORIGINAL mesh (not of the last
        # result: re-clustering a clustered mesh compounds its errors)
        v0, f0, cell = verts, faces, h
        while len(faces) > budget and cell < span / 4:
            cell *= 1.18
            v2, f2 = cluster(v0, f0, cell)
            if f2:
                verts, faces = v2, f2
        cols = [self.color_at(*[(verts[a][i] + verts[b][i] + verts[c][i]) / 3 for i in range(3)])
                for a, b, c in faces]
        return verts, faces, cols

    def parts(self, pid="body", budget=3000, res=None, ground=True, colliders=True):
        """[mesh part (+ invisible collider parts)]. ground=True lifts the
        whole thing so its lowest point is y=0 (feet on the floor)."""
        verts, faces, cols = self.mesh(res, budget)
        dy = -min(v[1] for v in verts) if ground else 0.0
        verts = [[round(v[0], 3), round(v[1] + dy, 3), round(v[2], 3)] for v in verts]
        out = [S.mesh(pid, verts, faces, face_colors=cols, at=[0, 0, 0],
                      collider=False if colliders else None)]
        if colliders:
            n = 0
            for op, p, _, c, col in self.ops:
                if op != "add" or not col:
                    continue
                cp = p.collider(f"{pid}_c{n}", c if isinstance(c, str) else "#cccccc")
                if cp:
                    cp["at"] = S.r3([cp["at"][0], cp["at"][1] + dy, cp["at"][2]])
                    out.append(cp)
                    n += 1
            if n == 0:  # nothing to collide with: let the mesh be its own collider
                out[0].pop("collider", None)
        return out


# ---------------------------------------------------------------- meshers

def surface_nets(vals, dims, lo, h):
    """Naive surface nets over a flat list of samples (x-major, then y, z):
    one vertex per sign-changing cell (the mean of its edge crossings), one
    quad per sign-changing grid edge. Pure Python; returns triangles."""
    nx, ny, nz = dims
    idx = lambda i, j, k: (i * ny + j) * nz + k  # noqa: E731
    corners = [(0, 0, 0), (1, 0, 0), (0, 1, 0), (1, 1, 0), (0, 0, 1), (1, 0, 1), (0, 1, 1), (1, 1, 1)]
    edges = [(0, 1), (2, 3), (4, 5), (6, 7), (0, 2), (1, 3), (4, 6), (5, 7), (0, 4), (1, 5), (2, 6), (3, 7)]
    vid, verts = {}, []
    for i in range(nx - 1):
        for j in range(ny - 1):
            for k in range(nz - 1):
                d = [vals[idx(i + a, j + b, k + c)] for a, b, c in corners]
                neg = sum(1 for x in d if x < 0)
                if neg == 0 or neg == 8:
                    continue
                sx = sy = sz = 0.0
                n = 0
                for e0, e1 in edges:
                    a, b = d[e0], d[e1]
                    if (a < 0) != (b < 0):
                        t = a / (a - b)
                        c0, c1 = corners[e0], corners[e1]
                        sx += c0[0] + (c1[0] - c0[0]) * t
                        sy += c0[1] + (c1[1] - c0[1]) * t
                        sz += c0[2] + (c1[2] - c0[2]) * t
                        n += 1
                vid[(i, j, k)] = len(verts)
                verts.append([lo[0] + (i + sx / n) * h, lo[1] + (j + sy / n) * h, lo[2] + (k + sz / n) * h])
    faces = []
    for i in range(nx - 1):
        for j in range(ny - 1):
            for k in range(nz - 1):
                v0 = vals[idx(i, j, k)]
                for axis in range(3):  # the edge from (i,j,k) along +axis
                    di, dj, dk = (1, 0, 0) if axis == 0 else (0, 1, 0) if axis == 1 else (0, 0, 1)
                    v1 = vals[idx(i + di, j + dj, k + dk)]
                    if (v0 < 0) == (v1 < 0):
                        continue
                    # the four cells around that edge
                    if axis == 0:
                        if j == 0 or k == 0:
                            continue
                        q = [(i, j - 1, k - 1), (i, j, k - 1), (i, j, k), (i, j - 1, k)]
                    elif axis == 1:
                        if i == 0 or k == 0:
                            continue
                        q = [(i - 1, j, k - 1), (i - 1, j, k), (i, j, k), (i, j, k - 1)]
                    else:
                        if i == 0 or j == 0:
                            continue
                        q = [(i - 1, j - 1, k), (i, j - 1, k), (i, j, k), (i - 1, j, k)]
                    if not all(c in vid for c in q):
                        continue
                    a, b, c, e = (vid[x] for x in q)
                    if v0 < 0:
                        a, b, c, e = e, c, b, a
                    faces += [[a, b, c], [a, c, e]]
    return verts, faces


def cluster(verts, faces, cell):
    """Vertex clustering: merge vertices in the same cell (their mean), drop
    the triangles that collapse. Crude, fast, and the facets it leaves are
    exactly the low-poly look."""
    np = accel.numpy()
    if np is not None:
        V = np.asarray(verts, dtype=float)
        keys = np.floor(V / cell).astype(np.int64)
        _, inv = np.unique(keys, axis=0, return_inverse=True)
        inv = inv.ravel()
        n = inv.max() + 1
        sums = np.zeros((n, 3))
        np.add.at(sums, inv, V)
        cnt = np.bincount(inv, minlength=n)[:, None]
        newv = sums / cnt
        F = inv[np.asarray(faces)]
        ok = (F[:, 0] != F[:, 1]) & (F[:, 1] != F[:, 2]) & (F[:, 0] != F[:, 2])
        F = F[ok]
        _, first = np.unique(np.sort(F, axis=1), axis=0, return_index=True)
        F = F[np.sort(first)]
        used, remap = np.unique(F, return_inverse=True)
        return newv[used].tolist(), remap.reshape(-1, 3).tolist()
    groups = {}
    remap = []
    for v in verts:
        key = (math.floor(v[0] / cell), math.floor(v[1] / cell), math.floor(v[2] / cell))
        g = groups.get(key)
        if g is None:
            g = groups[key] = [len(groups), 0.0, 0.0, 0.0, 0]
        g[1] += v[0]
        g[2] += v[1]
        g[3] += v[2]
        g[4] += 1
        remap.append(g[0])
    newv = [None] * len(groups)
    for g in groups.values():
        newv[g[0]] = [g[1] / g[4], g[2] / g[4], g[3] / g[4]]
    seen, out = set(), []
    for f in faces:
        a, b, c = remap[f[0]], remap[f[1]], remap[f[2]]
        if a == b or b == c or a == c:
            continue
        key = tuple(sorted((a, b, c)))
        if key in seen:
            continue
        seen.add(key)
        out.append([a, b, c])
    used = sorted({i for f in out for i in f})
    m = {o: n for n, o in enumerate(used)}
    return [newv[i] for i in used], [[m[a], m[b], m[c]] for a, b, c in out]


# ---------------------------------------------------------------- example

def snowman():
    b = Blob(smooth=0.12)
    b.add(sphere([0, 0.55, 0], 0.55), "#f4f6f8")
    b.add(sphere([0, 1.3, 0], 0.4), "#f4f6f8")
    b.add(sphere([0, 1.88, 0], 0.28), "#f4f6f8")
    b.add(capsule([0, 1.88, 0.25], [0, 1.86, 0.5], 0.06, 0.01), "#ef8a17", k=0.02, collider=False)  # carrot
    b.add(box([0, 2.2, 0], [0.22, 0.14, 0.22], round=0.03), "#263238", k=0.02)                    # hat
    b.add(Prim("box", [0, 2.08, 0], half=[0.34, 0.025, 0.34], round=0.01), "#263238", k=0.01, collider=False)
    b.add(torus([0, 1.62, 0], 0.26, 0.07), "#c0392b", k=0.03)                                     # scarf
    for x in (-0.1, 0.1):
        b.cut(sphere([x, 1.97, 0.25], 0.035), k=0.01)                                               # eyes
    return b


if __name__ == "__main__":
    a = S.cli("snowman", __doc__)
    S.write(S.asset(a.name, snowman().parts("body", budget=2500), role="sculpture", **a.place), out=a.out)
