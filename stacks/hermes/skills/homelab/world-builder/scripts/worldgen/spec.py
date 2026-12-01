"""Build asset specs in code, check them against the world's budgets, write
them where worldsmith picks them up.

    from worldgen import spec as S
    parts = [S.box("base", [4, 0.5, 4], "#8d8d8d"),
             S.cylinder("column", 1.2, 8, "#d8c9a3", attach=S.on("base", "top"))]
    S.write(S.asset("my_column", parts, near="plaza", offset=[6, 0, 0]))
    # -> /reports/world/gen/my_column.spec.json (+ this script as my_column.py)
    # then: mcp__worldsmith__preview_from_file(name="my_column"); or pass the
    # whole script to mcp__worldsmith__build_from_code (runs it for you)

The world server (spec.js) is the real validator; check() here mirrors its
budgets so a script fails fast, in the sandbox, with a message saying what
to change. Coordinates are rounded to 3 decimals on write (it halves the
JSON and the server stores nothing finer anyway).
"""

import argparse
import colorsys
import json
import math
import os
import re
import shutil
import sys

# Mirrors LIMITS in stacks/world/public/spec.js -- keep in step.
LIMITS = {
    "parts": 256,
    "dim": (0.02, 60.0),      # any size / radius / height, metres
    "world": 200,             # |x|, |z| of placement.at
    "extent": 100,            # |coordinate| inside an asset
    "triangles": 50000,       # unique triangles per asset
    "part_triangles": 20000,  # per mesh / lathe / tube / extrude part
    "vertices": 30000,        # per raw mesh
    "instances": 5000,        # copies per asset (instances + repeat + grid boxes)
    "drawn": 300000,          # triangles drawn per asset, every copy counted
    "dynamic_colliders": 256,
    "points": 2000,           # curve points / tube samples
    "profile": 200,           # lathe profile points
    "polygon": 200,           # extrude footprint points
    "grid": 128,              # extrude grid rows / columns
    "body_bytes": 4 * 1024 * 1024,  # the world server's request limit
}
PRIMITIVE_TRIS = {"box": 12, "sphere": 120, "cylinder": 40, "cone": 30}
NAME_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,39}$")
HEX_RE = re.compile(r"^#[0-9a-fA-F]{6}$")
DEFAULT_OUT = "/reports/world/gen"


# ---------------------------------------------------------------- numbers + colours

def r3(v):
    """Round floats (recursively, in lists/dicts) to 3 decimals; -0.0 -> 0."""
    if isinstance(v, float):
        x = round(v, 3)
        return 0 if x == 0 else (int(x) if x.is_integer() and abs(x) < 1e15 else x)
    if isinstance(v, (list, tuple)):
        return [r3(x) for x in v]
    if isinstance(v, dict):
        return {k: r3(x) for k, x in v.items()}
    if hasattr(v, "tolist"):  # numpy scalars / arrays
        return r3(v.tolist())
    return v


def hexc(r, g, b):
    """0..1 floats -> "#rrggbb"."""
    c = lambda x: max(0, min(255, int(round(x * 255))))  # noqa: E731
    return "#%02x%02x%02x" % (c(r), c(g), c(b))


def hsv(h, s=0.7, v=0.95):
    """Hue 0..1 (wraps), saturation, value -> "#rrggbb". hsv(t * 0.8) = rainbow."""
    return hexc(*colorsys.hsv_to_rgb(h % 1.0, s, v))


def rgb(hex_):
    return tuple(int(hex_[i:i + 2], 16) / 255 for i in (1, 3, 5))


def lerp_hex(a, b, t):
    ra, rb = rgb(a), rgb(b)
    t = max(0.0, min(1.0, t))
    return hexc(*(x + (y - x) * t for x, y in zip(ra, rb)))


def gradient(colors, t):
    """Colour at t (0..1) along a list of "#rrggbb" stops."""
    if len(colors) == 1:
        return colors[0]
    t = max(0.0, min(1.0, t)) * (len(colors) - 1)
    i = min(int(t), len(colors) - 2)
    return lerp_hex(colors[i], colors[i + 1], t - i)


def shade(hex_, f):
    """Darken (f < 1) or lighten (f > 1) a colour: trims, shadows, highlights."""
    r, g, b = rgb(hex_)
    if f <= 1:
        return hexc(r * f, g * f, b * f)
    return hexc(r + (1 - r) * (f - 1), g + (1 - g) * (f - 1), b + (1 - b) * (f - 1))


# ---------------------------------------------------------------- parts

def _part(pid, shape, color=None, geo=None, **kw):
    """Common fields: at [x,y,z] | attach (on()), rotation [x,y,z] deg,
    scale [x,y,z], repeat {...}, visible=False (collider only),
    collider=False (looks only). Key order = how people write them:
    id, shape, the shape's own fields, color, then position."""
    p = {"id": pid, "shape": shape}
    for k, v in (geo or {}).items():
        if v is not None:
            p[k] = v
    if color:
        p["color"] = color
    for k, v in kw.items():
        if v is not None:
            p[k] = v
    return p


def on(to, anchor="top", align=None, offset=None):
    """attach block: on("base", "top"), on("wall", "front", align="bottom")."""
    a = {"to": to, "anchor": anchor}
    if align:
        a["align"] = align
    if offset:
        a["offset"] = list(offset)
    return a


def box(pid, size, color=None, **kw):
    return _part(pid, "box", color, {"size": list(size)}, **kw)


def sphere(pid, radius, color=None, **kw):
    return _part(pid, "sphere", color, {"radius": radius}, **kw)


def cylinder(pid, radius, height, color=None, **kw):
    return _part(pid, "cylinder", color, {"radius": radius, "height": height}, **kw)


def cone(pid, radius, height, color=None, **kw):
    return _part(pid, "cone", color, {"radius": radius, "height": height}, **kw)


def mesh(pid, vertices, faces, colors=None, face_colors=None, color=None, **kw):
    """Raw triangles/quads. vertices [[x,y,z]...], faces [[i,j,k(,l)]...];
    colors = one per vertex OR face_colors = one per face."""
    return _part(pid, "mesh", color, {"vertices": vertices, "faces": faces, "colors": colors,
                                       "face_colors": face_colors}, **kw)


def split_mesh(pid, vertices, faces, face_colors=None, max_tris=None, **kw):
    """One mesh part per chunk of faces, each under the per-part triangle cap
    (20 000), re-indexed. For big generated meshes (36 000 triangles ship
    as two parts); ids are pid, pid_2, pid_3..."""
    cap = max_tris or LIMITS["part_triangles"]
    parts, chunk, tris = [], [], 0

    def emit():
        used, verts, fs = {}, [], []
        for f in chunk:
            fs.append([used.setdefault(i, len(used)) for i in f])
        verts = [None] * len(used)
        for i, j in used.items():
            verts[j] = vertices[i]
        fc = [face_colors[k] for k in idx] if face_colors else None
        parts.append(mesh(pid if not parts else f"{pid}_{len(parts) + 1}", verts, fs, face_colors=fc, **kw))

    idx = []
    for k, f in enumerate(faces):
        t = 2 if len(f) == 4 else 1
        if tris + t > cap:
            emit()
            chunk, idx, tris = [], [], 0
        chunk.append(f)
        idx.append(k)
        tris += t
    if chunk:
        emit()
    return parts


def extrude_grid(pid, grid, cell=1.0, height=2.0, colors=None, heights=None, color=None, **kw):
    """ASCII walls: rows back (-Z) to front (+Z); '#' (or keys of colors /
    heights) are solid, centred on the part origin."""
    return _part(pid, "extrude", color, {"grid": list(grid), "cell": cell, "height": height,
                                          "colors": colors, "heights": heights}, **kw)


def extrude_polygon(pid, polygon, height, color=None, **kw):
    """A footprint [[x, z], ...] pulled up to height (simple outline, 3-200 pts)."""
    return _part(pid, "extrude", color, {"polygon": polygon, "height": height}, **kw)


def lathe(pid, profile, segments=12, gradient=None, color=None, **kw):  # noqa: A002
    """Profile [[radius, y], ...] bottom to top, revolved around +Y. A radius-0
    point closes the bottom / top."""
    return _part(pid, "lathe", color, {"profile": profile, "segments": segments, "gradient": gradient}, **kw)


def tube(pid, points, radius, closed=False, segments=8, radius_end=None, gradient=None,
         color=None, **kw):  # noqa: A002
    """A tube along explicit points [[x,y,z], ...] (2-2000)."""
    curve = {"points": points}
    if closed:
        curve["closed"] = True
    return _part(pid, "tube", color, {"curve": curve, "radius": radius, "segments": segments,
                                       "radius_end": radius_end, "gradient": gradient}, **kw)


def item(at, rotation=None, scale=None, color=None):
    """One copy for instances()."""
    it = {"at": list(at)}
    if rotation is not None:
        it["rotation"] = list(rotation)
    if scale is not None:
        it["scale"] = scale if isinstance(scale, (int, float)) else list(scale)
    if color:
        it["color"] = color
    return it


def instances(pid, of, items, color=None, **kw):
    """Many copies of ONE shape in one draw call. `of` = a part without
    id/position, e.g. {"shape": "box", "size": [1, 1, 1]}; color = the
    colour of copies without their own."""
    of = {k: v for k, v in of.items() if k not in ("id", "at", "attach", "repeat")}
    return _part(pid, "instances", color, {"of": of, "items": items}, **kw)


def asset(name, parts, near=None, at=None, offset=None, rotate_y=None, role="sculpture",
          body="static", material=None):
    """The whole spec. Place it near a landmark (+ offset) or at [x, z]."""
    if near is None and at is None:
        raise SpecError("asset(): give near=<landmark> (from describe_world) or at=[x, z]")
    placement = {"near": near} if near is not None else {"at": list(at)}
    if offset is not None:
        placement["offset"] = list(offset)
    if rotate_y:
        placement["rotate_y"] = rotate_y
    physics = {"body": body}
    if material:
        physics["material"] = material
    return {"name": name, "role": role, "placement": placement, "parts": list(parts),
            "physics": physics}


# ---------------------------------------------------------------- budgets

class SpecError(Exception):
    pass


def _tris(p):
    """(unique triangles, copies) of one part, as spec.js counts them."""
    shape = p.get("shape")
    if shape in PRIMITIVE_TRIS:
        t = PRIMITIVE_TRIS[shape]
    elif shape == "mesh":
        t = sum(2 if len(f) == 4 else 1 for f in p.get("faces", []))
    elif shape == "lathe":
        prof, s = p.get("profile", []), p.get("segments", 12)
        t = sum(s * ((prof[i][0] > 0) + (prof[i + 1][0] > 0)) for i in range(len(prof) - 1))
    elif shape == "tube":
        c = p.get("curve", {})
        n = len(c.get("points", [])) or p.get("samples") or 48
        closed = bool(c.get("closed"))
        s = p.get("segments", 8)
        t = (n if closed else n - 1) * s * 2 + (0 if closed else 2 * s)
    elif shape == "extrude" and "polygon" in p:
        n = len(p["polygon"])
        t = (n - 2) * 2 + n * 2
    elif shape == "extrude":
        return 12, len(grid_rects(p.get("grid", []), _solid(p)))
    elif shape == "instances":
        t, _ = _tris(dict(p.get("of", {}), shape=p.get("of", {}).get("shape")))
        return t, len(p.get("items", []))
    elif shape == "sdf":  # its raymarch box (worldgen.sdf)
        t = PRIMITIVE_TRIS["box"]
    elif shape == "flow":  # the animated tube template (worldgen.vibe)
        m, sides = p.get("samples", 0), p.get("sides") or []
        t = sum((m - 1) * n * 2 + 2 * n for n in sides)
    else:
        t = 0
    rep = p.get("repeat")
    if rep:
        c = rep.get("count", 1)
        return t, (c[0] * c[1] * c[2]) if isinstance(c, list) else c
    return t, 0


def _solid(p):
    keys = list((p.get("colors") or {}).keys()) + list((p.get("heights") or {}).keys())
    return set(keys or ["#"])


def grid_rects(grid, solid):
    """Same run-merging as geom.js gridRects: boxes the server will make."""
    rects, open_ = [], {}
    for z, row in enumerate(grid):
        nxt, x = {}, 0
        while x < len(row):
            ch = row[x]
            if ch not in solid:
                x += 1
                continue
            x1 = x
            while x1 + 1 < len(row) and row[x1 + 1] == ch:
                x1 += 1
            key = (x, x1, ch)
            r = open_.get(key)
            if r:
                r["z1"] = z
            else:
                r = {"x0": x, "x1": x1, "z0": z, "z1": z, "ch": ch}
                rects.append(r)
            nxt[key] = r
            x = x1 + 1
        open_ = nxt
    return rects


def estimate(s):
    """{parts, triangles, instances, drawn, colliders} like /api/validate."""
    out = {"parts": len(s.get("parts", [])), "triangles": 0, "instances": 0, "drawn": 0, "colliders": 0}
    for p in s.get("parts", []):
        t, n = _tris(p)
        out["triangles"] += t
        out["instances"] += n
        out["drawn"] += t * max(1, n)
        if p.get("collider") is not False:
            out["colliders"] += n or 1
    return out


def check(s):
    """Problems a script can fix before worldsmith ever sees the spec; []
    when it looks fine. Not exhaustive: the server checks everything."""
    errs = []
    L = LIMITS
    if not isinstance(s.get("name"), str) or not NAME_RE.match(s["name"]):
        errs.append("name: lowercase letters/digits/_/-, max 40 chars, e.g. 'stone_arch'")
    parts = s.get("parts") or []
    if not parts:
        errs.append("parts: empty")
    if len(parts) > L["parts"]:
        errs.append(f"{len(parts)} parts, max {L['parts']}: merge repeated shapes into instances() or one mesh()")
    ids = set()
    for i, p in enumerate(parts):
        where = f"parts[{i}] ({p.get('id')})"
        if p.get("id") in ids:
            errs.append(f"{where}: duplicate id")
        ids.add(p.get("id"))
        for k in ("color",):
            if k in p and not HEX_RE.match(str(p[k])):
                errs.append(f"{where}: {k} must be '#rrggbb'")
        for k in ("radius", "height", "cell"):
            if k in p and not (L["dim"][0] <= p[k] <= L["dim"][1]):
                errs.append(f"{where}: {k} {p[k]} outside {L['dim'][0]}..{L['dim'][1]} m")
        if p.get("shape") == "box" and any(not (L["dim"][0] <= v <= L["dim"][1]) for v in p.get("size", [])):
            errs.append(f"{where}: box size {p.get('size')} has a side outside {L['dim'][0]}..{L['dim'][1]} m")
        if p.get("shape") == "mesh":
            nv = len(p.get("vertices", []))
            if not 3 <= nv <= L["vertices"]:
                errs.append(f"{where}: {nv} vertices, allowed 3..{L['vertices']}: sample fewer points")
            if any(abs(c) > L["extent"] for v in p.get("vertices", []) for c in v):
                errs.append(f"{where}: a vertex is outside +-{L['extent']} m: scale the shape down")
            bad = [f for f in p.get("faces", []) if len(f) not in (3, 4) or min(f) < 0 or max(f) >= nv]
            if bad:
                errs.append(f"{where}: {len(bad)} faces index outside 0..{nv - 1} or aren't 3/4 indices, e.g. {bad[0]}")
            for k, want in (("colors", nv), ("face_colors", len(p.get("faces", [])))):
                if p.get(k) is not None and len(p[k]) != want:
                    errs.append(f"{where}: {k} has {len(p[k])} entries, needs {want}")
        if p.get("shape") == "instances":
            n = len(p.get("items", []))
            if not 1 <= n <= L["instances"]:
                errs.append(f"{where}: {n} items, allowed 1..{L['instances']}: coarser step / fewer copies")
            if any(abs(c) > L["extent"] for it in p.get("items", []) for c in it.get("at", [])):
                errs.append(f"{where}: an item 'at' is outside +-{L['extent']} m")
        if p.get("shape") == "tube":
            n = len(p.get("curve", {}).get("points", []))
            if n and not 2 <= n <= L["points"]:
                errs.append(f"{where}: {n} curve points, allowed 2..{L['points']}: resample the curve")
        if p.get("shape") == "extrude" and "grid" in p:
            g = p["grid"]
            if len(g) > L["grid"] or any(len(r) > L["grid"] for r in g):
                errs.append(f"{where}: grid larger than {L['grid']}x{L['grid']}")
        t, _ = _tris(p)
        if p.get("shape") in ("mesh", "lathe", "tube", "extrude") and "grid" not in p and t > L["part_triangles"]:
            errs.append(f"{where}: {t} triangles, max {L['part_triangles']} per part: lower the resolution")
    e = estimate(s)
    if e["triangles"] > L["triangles"]:
        errs.append(f"{e['triangles']} triangles, max {L['triangles']} per asset: lower resolutions or reuse one shape with instances")
    if e["instances"] > L["instances"]:
        errs.append(f"{e['instances']} copies, max {L['instances']} per asset")
    if e["drawn"] > L["drawn"]:
        errs.append(f"{e['drawn']} drawn triangles (copies x shape), max {L['drawn']}: copy a simpler shape")
    if (s.get("physics") or {}).get("body") == "dynamic" and e["colliders"] > L["dynamic_colliders"]:
        errs.append(f"dynamic body with {e['colliders']} colliders, max {L['dynamic_colliders']}: make it static")
    return errs


# ---------------------------------------------------------------- output

def out_dir(override=None):
    """Where specs go: $WORLDGEN_OUT, else /reports/world/gen (the Hermes
    sandbox's view of the reports dir worldsmith reads), else ./gen."""
    d = override or os.environ.get("WORLDGEN_OUT")
    if d:
        return d
    return DEFAULT_OUT if os.path.isdir("/reports") else os.path.join(os.getcwd(), "gen")


def _main_file():
    m = sys.modules.get("__main__")
    f = getattr(m, "__file__", None)
    return os.path.abspath(f) if f else None


def write(s, out=None, source=None, quiet=False):
    """Check, round and write the spec as <out>/<name>.spec.json, and keep the
    generating script beside it as <name>.py (the gallery links to it).
    Exits with the problems listed when check() finds any, so the model sees
    them in the terminal output and can fix the script. Returns the path."""
    problems = check(s)
    if problems:
        print("SPEC PROBLEMS (fix the script, run it again):", file=sys.stderr)
        for p in problems:
            print("  - " + p, file=sys.stderr)
        raise SystemExit(1)
    d = out_dir(out)
    os.makedirs(d, exist_ok=True)
    name = s["name"]
    text = json.dumps(r3(s), separators=(",", ":"), ensure_ascii=False) + "\n"
    if len(text.encode()) > LIMITS["body_bytes"]:
        print(f"SPEC PROBLEMS: {len(text) // 1024} KB is over the world's 4 MB limit: "
              "lower the resolution or use instances", file=sys.stderr)
        raise SystemExit(1)
    path = os.path.join(d, f"{name}.spec.json")
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8", newline="\n") as f:
        f.write(text)
    os.replace(tmp, path)
    src = source or _main_file()
    keep = os.path.join(d, f"{name}.py")
    if src and os.path.isfile(src) and os.path.abspath(src) != os.path.abspath(keep):
        try:
            shutil.copyfile(src, keep)
        except OSError:
            pass
    if not quiet:
        e = estimate(s)
        from worldgen import accel  # late: spec.py stays importable on its own
        print(f"wrote {path} ({len(text) // 1024} KB): {e['parts']} parts, {e['triangles']} triangles, "
              f"{e['instances']} copies [{accel.mode()}]")
        if not os.environ.get("WORLDGEN_RUNNER"):  # build_from_code already goes on by itself
            print(f'next: mcp__worldsmith__preview_from_file(name="{name}", intent=..., brief=...)')
    return path


def cli(default_name, description="", **extra):
    """Arguments every __main__ example takes: [name] --near/--at/--offset,
    --out; plus `extra` as --key value (type from the default)."""
    ap = argparse.ArgumentParser(description=description)
    ap.add_argument("name", nargs="?", default=default_name)
    ap.add_argument("--near", default=None, help="landmark name (describe_world)")
    ap.add_argument("--at", default=None, help="x,z instead of --near")
    ap.add_argument("--offset", default=None, help="x,y,z from the landmark")
    ap.add_argument("--out", default=None, help="output dir (default /reports/world/gen)")
    for k, v in extra.items():
        ap.add_argument(f"--{k.replace('_', '-')}", dest=k, default=v, type=type(v) if v is not None else str)
    # "--offset -8,0,4" would read as an unknown option -8: glue vector values on
    argv, raw = [], sys.argv[1:]
    i = 0
    while i < len(raw):
        if raw[i] in ("--offset", "--at") and i + 1 < len(raw):
            argv.append(f"{raw[i]}={raw[i + 1]}")
            i += 2
            continue
        argv.append(raw[i])
        i += 1
    a = ap.parse_args(argv)
    vec = lambda t: [float(x) for x in t.split(",")] if t else None  # noqa: E731
    a.place = {"near": a.near, "at": vec(a.at), "offset": vec(a.offset)}
    if a.near is None and a.at is None:
        a.place["near"] = "plaza"
    return a


def vlen(v):
    return math.sqrt(sum(x * x for x in v))


# ---------------------------------------------------------------- rotations
#
# Part / item `rotation` is Euler degrees in three.js's default XYZ order
# (matrix = Rx * Ry * Rz), the same as spec.js / geom.js quatFromEuler.

def rot_matrix(e):
    """Euler degrees [x, y, z] (XYZ order) -> 3x3 rotation matrix (rows)."""
    x, y, z = (math.radians(a) for a in e)
    cx, sx, cy, sy, cz, sz = math.cos(x), math.sin(x), math.cos(y), math.sin(y), math.cos(z), math.sin(z)
    return [[cy * cz, -cy * sz, sy],
            [cx * sz + sx * sy * cz, cx * cz - sx * sy * sz, -sx * cy],
            [sx * sz - cx * sy * cz, sx * cz + cx * sy * sz, cx * cy]]


def euler_from_matrix(m):
    """3x3 rotation matrix -> Euler degrees [x, y, z] (XYZ order, as three.js)."""
    y = math.asin(max(-1.0, min(1.0, m[0][2])))
    if abs(m[0][2]) < 0.9999999:
        x, z = math.atan2(-m[1][2], m[2][2]), math.atan2(-m[0][1], m[0][0])
    else:
        x, z = math.atan2(m[2][1], m[1][1]), 0.0
    return [math.degrees(x), math.degrees(y), math.degrees(z)]


def mat_vec(m, v):
    return [m[0][0] * v[0] + m[0][1] * v[1] + m[0][2] * v[2],
            m[1][0] * v[0] + m[1][1] * v[1] + m[1][2] * v[2],
            m[2][0] * v[0] + m[2][1] * v[1] + m[2][2] * v[2]]


def axis_angle_matrix(axis, angle):
    """Rotation by `angle` radians about unit `axis` (Rodrigues)."""
    x, y, z = axis
    c, s, t = math.cos(angle), math.sin(angle), 1 - math.cos(angle)
    return [[t * x * x + c, t * x * y - s * z, t * x * z + s * y],
            [t * x * y + s * z, t * y * y + c, t * y * z - s * x],
            [t * x * z - s * y, t * y * z + s * x, t * z * z + c]]


def align_y(d):
    """Euler degrees that turn +Y onto direction d: how to stand a cylinder
    (a strut, a rod, a limb) along a segment."""
    n = vlen(d)
    if n == 0:
        return [0.0, 0.0, 0.0]
    d = [c / n for c in d]
    if d[1] > 0.999999:
        return [0.0, 0.0, 0.0]
    if d[1] < -0.999999:
        return [180.0, 0.0, 0.0]
    axis = [d[2], 0.0, -d[0]]  # +Y x d
    a = vlen(axis)
    m = axis_angle_matrix([c / a for c in axis], math.acos(max(-1.0, min(1.0, d[1]))))
    return euler_from_matrix(m)


def frame(y_dir, z_dir):
    """Euler degrees that turn local +Y onto y_dir and local +Z (as near as
    it can, kept perpendicular) onto z_dir: orient a flat thing (a plate, a
    blade, a vane) exactly, where align_y() only fixes one axis."""
    n = vlen(y_dir)
    y = [c / n for c in y_dir]
    d = sum(a * b for a, b in zip(z_dir, y))
    z = [a - d * b for a, b in zip(z_dir, y)]
    n = vlen(z)
    if n < 1e-9:
        return align_y(y)
    z = [c / n for c in z]
    x = [y[1] * z[2] - y[2] * z[1], y[2] * z[0] - y[0] * z[2], y[0] * z[1] - y[1] * z[0]]
    return euler_from_matrix([[x[0], y[0], z[0]], [x[1], y[1], z[1]], [x[2], y[2], z[2]]])


def segment(a, b):
    """(centre, length, rotation) of a +Y-aligned shape spanning a -> b."""
    d = [b[k] - a[k] for k in range(3)]
    return [(a[k] + b[k]) / 2 for k in range(3)], vlen(d), align_y(d)
