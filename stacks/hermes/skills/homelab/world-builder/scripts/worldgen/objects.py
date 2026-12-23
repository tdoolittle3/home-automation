"""Low-poly objects drawn as 2D views (probe stage: scripts/objects_probe.py).

The model never writes 3D coordinates. It draws each part the way a
draughtsman would, as flat outlines seen from the SIDE, FRONT or TOP, and
the tool carves the part as the solid all its views agree on: every outline
is pushed straight through space and the pushed shapes are intersected. Two
views (side silhouette + front silhouette) already give a faceted solid
with the right profile both ways; a round part can be a LATHE profile
instead.

Axes (metres, the same for every view):
    x = back (-) .. front (+)   the object faces +x
    y = up, ground at 0
    z = right (-) .. left (+)   (seen from the front, +z is on your right)
    side view  = points [x, y]  (looking at the object's side)
    front view = points [z, y]  (looking at its front)
    top view   = points [x, z]  (looking down)

A part is a dict:
    {"name": "body", "color": "fur",            # palette key or "#rrggbb"
     "side": [[x, y], ...], "front": [[z, y], ...], "top": [[x, z], ...],
     "length": [x0, x1], "height": [y0, y1], "width": [z0, z1],   # straight edges instead of a view
     "lathe": [[r, y], ...], "at": [x, z], "sides": 6,            # turned part instead of views
     "mirror": true,                       # adds a copy flipped across z = 0 (legs, ears, wheels)
     "repeat": {"count": n, "step": [dx, dy, dz]}}   # n copies, each moved by step (pickets, windows)

Each axis must be bounded by at least one view or range. Nothing here
decides WHAT to draw: no shapes, no subjects, only the drawing method.
check() returns problems (must fix) and warnings (looks wrong), mirroring
the other modes' checkers.
"""

import numpy as np

try:
    import manifold3d as m3
except ImportError:  # pragma: no cover - the sandbox image may lack it
    m3 = None

HEX = "0123456789abcdefABCDEF"
MAX_PARTS = 40
MAX_POINTS = 64
MAX_EXTENT = 60.0
TOUCH = 0.03          # parts closer than this count as touching
VIEWS = {             # view -> (axis of first coord, axis of second coord)
    "side": (0, 1),
    "front": (2, 1),
    "top": (0, 2),
}
RANGES = {"length": 0, "height": 1, "width": 2}
AXIS = "xyz"


class ObjectError(ValueError):
    pass


def _need():
    if m3 is None:
        raise ObjectError("object mode needs the manifold3d package")


def _hex(c):
    return isinstance(c, str) and len(c) == 7 and c[0] == "#" and all(ch in HEX for ch in c[1:])


def _poly(where, pts, problems):
    if not isinstance(pts, list) or not 3 <= len(pts) <= MAX_POINTS:
        problems.append(f"{where}: needs 3..{MAX_POINTS} points [a, b]")
        return None
    out = []
    for i, p in enumerate(pts):
        if not (isinstance(p, (list, tuple)) and len(p) == 2 and all(isinstance(v, (int, float)) for v in p)):
            problems.append(f"{where}[{i}]: each point is [a, b] numbers")
            return None
        if any(abs(v) > MAX_EXTENT for v in p):
            problems.append(f"{where}[{i}]: keep coordinates within +-{MAX_EXTENT:g} m")
            return None
        out.append([float(p[0]), float(p[1])])
    a = np.array(out)
    area = 0.5 * abs(np.dot(a[:, 0], np.roll(a[:, 1], 1)) - np.dot(a[:, 1], np.roll(a[:, 0], 1)))
    if _self_crossing(a):
        problems.append(f"{where}: the outline crosses itself; list the points in order around the edge")
        return None
    if area < 1e-4:
        problems.append(f"{where}: the outline has no area (points on one line?)")
        return None
    return out


def _self_crossing(a):
    n = len(a)

    def cross(o, p, q):
        return (p[0] - o[0]) * (q[1] - o[1]) - (p[1] - o[1]) * (q[0] - o[0])

    for i in range(n):
        p1, p2 = a[i], a[(i + 1) % n]
        for j in range(i + 2, n):
            if i == 0 and j == n - 1:
                continue
            q1, q2 = a[j], a[(j + 1) % n]
            d1, d2 = cross(q1, q2, p1), cross(q1, q2, p2)
            d3, d4 = cross(p1, p2, q1), cross(p1, p2, q2)
            if ((d1 > 1e-9 and d2 < -1e-9) or (d1 < -1e-9 and d2 > 1e-9)) and \
               ((d3 > 1e-9 and d4 < -1e-9) or (d3 < -1e-9 and d4 > 1e-9)):
                return True
    return False


def _section(pts):
    """CrossSection keeps counter-clockwise area only: orient the outline first."""
    a = np.asarray(pts, dtype=float)
    signed = np.dot(a[:, 0], np.roll(a[:, 1], -1)) - np.dot(a[:, 1], np.roll(a[:, 0], -1))
    if signed < 0:
        a = a[::-1]
    return m3.CrossSection([a])


def _prism(pts, axes, lo, hi):
    """Outline in the plane of `axes`, pushed from lo to hi along the third axis."""
    solid = m3.Manifold.extrude(_section(pts), hi - lo).translate([0, 0, lo])     # (u, v, w) with w = third axis
    third = 3 - axes[0] - axes[1]
    m = np.zeros((3, 4))
    m[axes[0], 0] = 1
    m[axes[1], 1] = 1
    m[third, 2] = 1
    return solid.transform(m)


def _lathe(where, part, problems):
    prof = part["lathe"]
    if not isinstance(prof, list) or not 2 <= len(prof) <= MAX_POINTS or not all(
            isinstance(p, (list, tuple)) and len(p) == 2 and all(isinstance(v, (int, float)) for v in p) for p in prof):
        problems.append(f"{where}.lathe: needs 2..{MAX_POINTS} points [radius, y], bottom to top")
        return None
    if any(p[0] < 0 for p in prof) or not any(p[0] > 0 for p in prof):
        problems.append(f"{where}.lathe: radii must be >= 0 and at least one > 0")
        return None
    at = part.get("at", [0, 0])
    if not (isinstance(at, (list, tuple)) and len(at) == 2 and all(isinstance(v, (int, float)) for v in at)):
        problems.append(f"{where}.at: [x, z] of the lathe's axis")
        return None
    sides = part.get("sides", 6)
    if not isinstance(sides, int) or not 3 <= sides <= 16:
        problems.append(f"{where}.sides: a whole number 3..16 (low poly: 5-8)")
        return None
    pts = [[float(r), float(y)] for r, y in prof]
    ys = [p[1] for p in pts]
    # close the profile along the axis so it is an area
    pts = [[0.0, ys[0]]] + pts + [[0.0, ys[-1]]]
    cs = _section(pts)
    if cs.area() < 1e-4:
        problems.append(f"{where}.lathe: the profile has no area")
        return None
    solid = m3.Manifold.revolve(cs, sides)   # revolves about Y of the section; result has that axis as Z
    m = np.zeros((3, 4))
    m[0, 0] = 1
    m[2, 1] = 1
    m[1, 2] = 1
    solid = solid.transform(m)
    return solid.translate([float(at[0]), 0.0, float(at[1])])


def _carve(where, part, problems):
    bounds = [None, None, None]   # (lo, hi) per axis, from views/ranges
    shapes = []
    for view, axes in VIEWS.items():
        if view not in part:
            continue
        pts = _poly(f"{where}.{view}", part[view], problems)
        if pts is None:
            return None
        shapes.append((view, pts, axes))
        a = np.array(pts)
        for k, ax in enumerate(axes):
            lo, hi = a[:, k].min(), a[:, k].max()
            b = bounds[ax]
            bounds[ax] = (lo, hi) if b is None else (max(b[0], lo), min(b[1], hi))
    for key, ax in RANGES.items():
        if key not in part:
            continue
        r = part[key]
        if not (isinstance(r, (list, tuple)) and len(r) == 2 and all(isinstance(v, (int, float)) for v in r) and r[1] > r[0]):
            problems.append(f"{where}.{key}: [from, to] with to > from")
            return None
        b = bounds[ax]
        bounds[ax] = (float(r[0]), float(r[1])) if b is None else (max(b[0], r[0]), min(b[1], r[1]))
    missing = [AXIS[i] for i in range(3) if bounds[i] is None]
    if not shapes and missing:
        problems.append(f"{where}: draw it with side/front/top outlines (or lathe, or all three of "
                        "length/height/width for a plain block)")
        return None
    if missing:
        names = {"x": "side or top view (or length)", "y": "side or front view (or height)", "z": "front or top view (or width)"}
        problems.append(f"{where}: nothing bounds {', '.join(missing)}; add a " + " and a ".join(names[a] for a in missing))
        return None
    for i, b in enumerate(bounds):
        if b[1] - b[0] < 0.01:
            problems.append(f"{where}: its views do not overlap along {AXIS[i]} "
                            f"(each view must cover the same {AXIS[i]} range, e.g. the side's and the top's x)")
            return None
    pad = 0.5
    solid = m3.Manifold.cube([b[1] - b[0] for b in bounds]).translate([b[0] for b in bounds])
    for view, pts, axes in shapes:
        third = 3 - axes[0] - axes[1]
        lo, hi = bounds[third]
        solid = solid ^ _prism(pts, axes, lo - pad, hi + pad)
    if solid.volume() < 1e-5:
        problems.append(f"{where}: its views share no solid space (check they line up on the shared axes)")
        return None
    return solid


def _copies(where, part, solid, problems):
    out = [solid]
    rep = part.get("repeat")
    if rep is not None:
        n, step = (rep.get("count"), rep.get("step")) if isinstance(rep, dict) else (None, None)
        if not (isinstance(n, int) and 1 <= n <= 60 and isinstance(step, (list, tuple)) and len(step) == 3
                and all(isinstance(v, (int, float)) for v in step)):
            problems.append(f"{where}.repeat: {{\"count\": 1..60, \"step\": [dx, dy, dz]}}")
            return None
        out = [solid.translate([k * float(s) for s in step]) for k in range(n)]
    if part.get("mirror"):
        out += [s.mirror([0, 0, 1]) for s in out]
    return out


def build(obj):
    """obj = {"palette": {...}, "parts": [...]} -> (parts list, problems, warnings, stats).
    parts = [(name, color hex, [manifold, ...])]."""
    _need()
    problems, warnings = [], []
    if not isinstance(obj, dict) or not isinstance(obj.get("parts"), list) or not obj["parts"]:
        return [], ["give {\"palette\": {...}, \"parts\": [ ... ]}"], [], {}
    pal = obj.get("palette") or {}
    if not isinstance(pal, dict) or not all(_hex(v) for v in pal.values()):
        problems.append("palette: {\"name\": \"#rrggbb\", ...}")
        pal = {}
    if len(obj["parts"]) > MAX_PARTS:
        problems.append(f"at most {MAX_PARTS} parts (use repeat/mirror for many alike)")
    built, seen = [], set()
    for i, part in enumerate(obj["parts"][:MAX_PARTS]):
        if not isinstance(part, dict):
            problems.append(f"parts[{i}]: each part is an object")
            continue
        name = str(part.get("name") or f"part{i}")
        where = f"part '{name}'"
        if name in seen:
            problems.append(f"{where}: two parts share this name")
        seen.add(name)
        col = part.get("color")
        col = pal.get(col, col)
        if not _hex(col):
            problems.append(f"{where}.color: a palette name or \"#rrggbb\"")
            continue
        unknown = set(part) - {"name", "color", "side", "front", "top", "length", "height", "width",
                               "lathe", "at", "sides", "mirror", "repeat"}
        if unknown:
            warnings.append(f"{where}: ignored keys {sorted(unknown)}")
        if "lathe" in part:
            if any(v in part for v in VIEWS):
                problems.append(f"{where}: a part is EITHER lathe OR views, not both")
                continue
            solid = _lathe(where, part, problems)
        else:
            solid = _carve(where, part, problems)
        if solid is None:
            continue
        copies = _copies(where, part, solid, problems)
        if copies is None:
            continue
        built.append((name, col, copies))
    if problems or not built:
        return built, problems or ["nothing was built"], warnings, {}
    stats = _analyse(built, warnings)
    return built, problems, warnings, stats


def _analyse(built, warnings):
    allsolids = [(name, s) for name, _, cs in built for s in cs]
    lo = np.min([s.bounding_box()[:3] for _, s in allsolids], axis=0)
    hi = np.max([s.bounding_box()[3:] for _, s in allsolids], axis=0)
    size = hi - lo
    # connectivity: union-find over copies, touching = min gap < TOUCH
    n = len(allsolids)
    parent = list(range(n))

    def find(i):
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    boxes = [np.array(s.bounding_box()) for _, s in allsolids]
    for i in range(n):
        for j in range(i + 1, n):
            bi, bj = boxes[i], boxes[j]
            if np.any(bi[:3] - TOUCH > bj[3:]) or np.any(bj[:3] - TOUCH > bi[3:]):
                continue
            if allsolids[i][1].min_gap(allsolids[j][1], TOUCH * 2) < TOUCH:
                parent[find(i)] = find(j)
    groups = {}
    for i in range(n):
        groups.setdefault(find(i), []).append(allsolids[i][0])
    ground = lo[1]
    if len(groups) > 1:
        main = max(groups.values(), key=len)
        loose = sorted({nm for g in groups.values() if g is not main for nm in g})
        warnings.append(f"part(s) {loose} touch nothing else (float in the air or stand apart); "
                        "make their outlines overlap the part they belong to")
    if abs(ground) > 0.05:
        warnings.append(f"the lowest point is at y = {ground:.2f}, not on the ground (0); it will be moved down")
    tris = sum(len(s.to_mesh().tri_verts) for _, s in allsolids)
    return {"size_xyz": [round(float(v), 2) for v in size], "parts": len(built), "pieces": n,
            "groups": len(groups), "triangles": int(tris)}


def to_spec_parts(built, prefix="", scale=1.0):
    """One raw-mesh spec part per drawn part (copies merged), grounded at y = 0
    and centred on x/z, flat colour each; `scale` enlarges the whole object."""
    allb = [s.bounding_box() for _, _, cs in built for s in cs]
    lo = np.min([b[:3] for b in allb], axis=0)
    hi = np.max([b[3:] for b in allb], axis=0)
    shift = np.array([-(lo[0] + hi[0]) / 2, -lo[1], -(lo[2] + hi[2]) / 2])
    parts = []
    # object frame (x front, z the object's left) -> world frame (front = +Z,
    # viewer's right = +X); a swap, so transform() also flips the winding.
    to_world = np.array([[0, 0, 1, 0], [0, 1, 0, 0], [1, 0, 0, 0]], dtype=float)
    shift = shift[[2, 1, 0]]
    for name, col, cs in built:
        verts, faces = [], []
        for s in cs:
            mesh = s.transform(to_world).to_mesh()
            v = (np.asarray(mesh.vert_properties)[:, :3] + shift) * float(scale)
            f = np.asarray(mesh.tri_verts) + len(verts)
            verts.extend(v.tolist())
            faces.extend(f.tolist())
        pid = (prefix + "".join(c if c.isalnum() or c in "_-" else "_" for c in name.lower()))[:40] or "part"
        parts.append({"id": pid, "shape": "mesh", "vertices": [[round(x, 3) for x in p] for p in verts],
                      "faces": faces, "color": col, "at": [0, 0, 0]})
    return parts


def check(obj):
    """{"ok", "problems", "warnings", "stats"} like the other modes' checkers."""
    try:
        _, problems, warnings, stats = build(obj)
    except ObjectError as e:
        return {"ok": False, "problems": [str(e)], "warnings": [], "stats": {}}
    return {"ok": not problems, "problems": problems, "warnings": warnings, "stats": stats}
