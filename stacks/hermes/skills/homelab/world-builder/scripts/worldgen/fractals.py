"""Fractals: Menger sponge, Sierpinski tetrahedron, L-system plants.

    from worldgen import fractals as R, spec as S
    S.write(S.asset("sponge", R.menger_parts(level=3, size=4), near="plaza", offset=[8, 0, 0]))
    S.write(S.asset("fern", R.lsystem_parts(R.FERN, size=3.5), near="pond", role="plant"))

Menger level <= 2 is copies of a cube (instances); level 3 (8000 cubes) is
one mesh of only the faces you can see. L-systems: a tiny rewriter + 3D
turtle (F forward, + - yaw, & ^ pitch, \\ / roll, [ ] branch, ! thinner,
X/A/B... no-op symbols for the rules). Straight runs of F merge into one
branch copy, leaves sit at branch tips.

    python3 fractals.py [name] --kind menger|sierpinski|fern|tree
"""

if __name__ == "__main__" and not __package__:
    import os
    import sys
    sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import math
import random

from worldgen import spec as S


# ---------------------------------------------------------------- Menger

def menger_cells(level):
    """Integer cells (i, j, k) of a level-n sponge on a 3^n grid."""
    n = 3 ** level

    def solid(i, j, k):
        while i or j or k:
            if (i % 3 == 1) + (j % 3 == 1) + (k % 3 == 1) >= 2:
                return False
            i, j, k = i // 3, j // 3, k // 3
        return True
    return [(i, j, k) for i in range(n) for j in range(n) for k in range(n) if solid(i, j, k)]


def menger_parts(level=3, size=4.0, colors=("#4361ee", "#f72585"), pid="sponge"):
    """Level <= 2: instances (one cube collider each); level 3: one mesh of
    the visible faces (a trimesh collider: you can walk into the tunnels)."""
    cells = menger_cells(level)
    n = 3 ** level
    c = size / n
    if level <= 2:
        items = [S.item([(i + 0.5) * c - size / 2, (j + 0.5) * c, (k + 0.5) * c - size / 2],
                        color=S.gradient(list(colors), j / max(1, n - 1))) for i, j, k in cells]
        return [S.instances(pid, {"shape": "box", "size": [c, c, c]}, items)]
    solid = set(cells)
    verts, faces, fcols, index = [], [], [], {}

    def vid(p):
        if p not in index:
            index[p] = len(verts)
            verts.append([round(p[0] * c - size / 2, 3), round(p[1] * c, 3), round(p[2] * c - size / 2, 3)])
        return index[p]
    quads = {  # neighbour offset -> corners of that face (unit cube at the origin)
        (1, 0, 0): ((1, 0, 0), (1, 1, 0), (1, 1, 1), (1, 0, 1)),
        (-1, 0, 0): ((0, 0, 0), (0, 0, 1), (0, 1, 1), (0, 1, 0)),
        (0, 1, 0): ((0, 1, 0), (0, 1, 1), (1, 1, 1), (1, 1, 0)),
        (0, -1, 0): ((0, 0, 0), (1, 0, 0), (1, 0, 1), (0, 0, 1)),
        (0, 0, 1): ((0, 0, 1), (1, 0, 1), (1, 1, 1), (0, 1, 1)),
        (0, 0, -1): ((0, 0, 0), (0, 1, 0), (1, 1, 0), (1, 0, 0)),
    }
    for (i, j, k) in cells:
        col = S.gradient(list(colors), j / (n - 1))
        for (di, dj, dk), corners in quads.items():
            if (i + di, j + dj, k + dk) in solid:
                continue  # hidden face between two cubes
            faces.append([vid((i + a, j + b, k + e)) for a, b, e in corners])
            fcols.append(S.shade(col, 0.82) if dj == 0 else col)
    # 36 000 triangles: over the 20 000 per-part cap, so it ships as two parts
    return S.split_mesh(pid, verts, faces, face_colors=fcols, at=[0, 0, 0])


# ---------------------------------------------------------------- Sierpinski

TETRA = {"shape": "mesh", "vertices": [[0, 0, 0.577], [-0.5, 0, -0.289], [0.5, 0, -0.289], [0, 0.816, 0]],
         "faces": [[0, 1, 2], [0, 3, 1], [1, 3, 2], [2, 3, 0]]}


def sierpinski_parts(level=4, size=4.0, colors=("#ffd166", "#06d6a0", "#118ab2"), pid="tetra"):
    """4^level small tetrahedra (instances of one mesh)."""
    corners = [(0.0, 0.0, 0.577), (-0.5, 0.0, -0.289), (0.5, 0.0, -0.289), (0.0, 0.816, 0.0)]
    pts = [((0.0, 0.0, 0.0), 1.0)]
    for _ in range(level):
        pts = [((o[0] + c[0] * s / 2, o[1] + c[1] * s / 2, o[2] + c[2] * s / 2), s / 2) for o, s in pts for c in corners]
    items = [S.item([o[0] * size, o[1] * size, o[2] * size], scale=s * size,
                    color=S.gradient(list(colors), o[1] / 0.816)) for o, s in pts]
    return [S.instances(pid, TETRA, items)]


# ---------------------------------------------------------------- L-systems

FERN = {"axiom": "X", "rules": {"X": "F+[[X]-X]-F[-FX]+X", "F": "FF"}, "angle": 25, "iterations": 5,
        "leaf": "X", "planar": True, "trunk": "#4f7d32", "leaves": ("#2d6a4f", "#95d5b2")}
TREE = {"axiom": "A", "rules": {"A": "F[&FL!A]/////[&FL!A]///////[&FL!A]", "F": "S/////F", "S": "F", "L": ""},
        "angle": 24, "iterations": 6, "leaf": "A", "planar": False, "trunk": "#6d4c41",
        "leaves": ("#40916c", "#b7e4c7"), "decay": 0.78}
BUSH = {"axiom": "F", "rules": {"F": "FF-[-F+F+F]+[+F-F-F]"}, "angle": 22.5, "iterations": 3, "leaf": "]",
        "planar": False, "trunk": "#5d4037", "leaves": ("#52b788", "#d8f3dc")}


def lsystem(axiom, rules, iterations):
    s = axiom
    for _ in range(iterations):
        s = "".join(rules.get(ch, ch) for ch in s)
        if len(s) > 400000:
            raise S.SpecError("L-system string too long: lower iterations")
    return s


def turtle(s, angle=25.0, step=1.0, radius=0.08, decay=0.85, leaf="X", planar=False, seed=1, jitter=6.0):
    """Walk the string. Returns (branches [(a, b, r, depth)], leaves [(p, dir)])."""
    rnd = random.Random(seed)
    H, L, U = [0.0, 1.0, 0.0], [-1.0, 0.0, 0.0], [0.0, 0.0, 1.0]
    pos, r, ln, depth = [0.0, 0.0, 0.0], radius, step, 0
    stack, branches, leaves = [], [], []
    run = None  # [start, end] of the straight run being merged

    def flush():
        nonlocal run
        if run:
            branches.append((run[0], run[1], r, depth))
            run = None

    def turn(axis, deg):
        nonlocal H, L, U
        flush()
        a = math.radians(deg + rnd.uniform(-jitter, jitter))
        m = S.axis_angle_matrix(axis, a)
        H, L, U = S.mat_vec(m, H), S.mat_vec(m, L), S.mat_vec(m, U)
        # re-orthonormalise: thousands of turns otherwise drift the frame
        # until a heading is no longer unit length (and branches shrink/explode)
        n = S.vlen(H)
        H = [c / n for c in H]
        d = sum(a * b for a, b in zip(L, H))
        L = [lc - d * hc for lc, hc in zip(L, H)]
        n = S.vlen(L)
        L = [c / n for c in L]
        U = [H[1] * L[2] - H[2] * L[1], H[2] * L[0] - H[0] * L[2], H[0] * L[1] - H[1] * L[0]]

    for ch in s:
        if ch == "F" or ch == "S":
            nxt = [pos[k] + H[k] * ln for k in range(3)]
            run = [run[0] if run else list(pos), nxt]
            pos = nxt
        elif ch == "+":
            turn(U, angle)
        elif ch == "-":
            turn(U, -angle)
        elif ch == "&" and not planar:
            turn(L, angle)
        elif ch == "^" and not planar:
            turn(L, -angle)
        elif ch == "\\" and not planar:
            turn(H, angle)
        elif ch == "/" and not planar:
            turn(H, -angle)
        elif ch == "!":
            flush()
            r *= 0.7
        elif ch == "[":
            flush()
            stack.append((list(pos), H, L, U, r, ln, depth))
            ln *= decay
            depth += 1
        elif ch == "]":
            flush()
            if leaf == "]":
                leaves.append((list(pos), H))
            pos, H, L, U, r, ln, depth = stack.pop()
        elif ch == leaf:
            flush()
            leaves.append((list(pos), H))
    flush()
    return branches, leaves


def lsystem_parts(preset=FERN, size=3.5, seed=1, max_leaves=1500):
    """Branch copies (cylinders) + leaf copies, scaled so the plant is
    `size` m tall, standing on its part origin."""
    s = lsystem(preset["axiom"], preset["rules"], preset["iterations"])
    br, lv = turtle(s, preset["angle"], 1.0, 0.0, preset.get("decay", 0.85), preset["leaf"], preset["planar"], seed)
    if not br:
        raise S.SpecError("L-system drew nothing: it needs F symbols")
    top = max(max(a[1], b[1]) for a, b, _, _ in br) or 1.0
    f = size / top
    maxd = max(d for *_, d in br) or 1
    stems = []
    for a, b, _, d in br:
        c, length, rot = S.segment([x * f for x in a], [x * f for x in b])
        if length < 0.02:
            continue
        w = max(0.02, size * 0.035 * (0.62 ** d))
        stems.append(S.item(c, rotation=rot, scale=[w, length, w],
                            color=S.lerp_hex(preset["trunk"], preset["leaves"][0], d / maxd * 0.6)))
    if len(stems) > 3500:
        raise S.SpecError(f"{len(stems)} branches: lower iterations")
    rnd = random.Random(seed)
    lv = lv[:: max(1, len(lv) // max_leaves)]
    leafs = []
    for p, h in lv:
        k = size * 0.045 * rnd.uniform(0.8, 1.3)
        # a flattened cone pointing along the branch: a cheap leaf (30 triangles)
        leafs.append(S.item([x * f for x in p], rotation=S.align_y(h), scale=[k, k * 1.4, k * 0.35],
                            color=S.gradient(list(preset["leaves"]), rnd.random())))
    parts = [S.instances("branches", {"shape": "cylinder", "radius": 0.5, "height": 1.0}, stems, at=[0, 0, 0])]
    if leafs:
        # leaves are looks only: thousands of tiny colliders would just snag the player
        parts.append(S.instances("leaves", {"shape": "cone", "radius": 0.5, "height": 1.2}, leafs,
                                 at=[0, 0, 0], collider=False))
    return parts


def fractal_spec(name, kind="menger", **place):
    if kind == "sierpinski":
        parts = [S.box("base", [4.6, 0.3, 4.6], "#3d405b")] + [
            dict(p, at=[0, 0.3, 0]) for p in sierpinski_parts(4, 4.0)]
    elif kind in ("fern", "tree", "bush"):
        preset = {"fern": FERN, "tree": TREE, "bush": BUSH}[kind]
        parts = [S.cylinder("pot", 0.6, 0.5, "#a0522d")] + [
            dict(p, at=[0, 0.45, 0]) for p in lsystem_parts(preset, 3.5 if kind == "fern" else 5.0)]
        return S.asset(name, parts, role="plant", **place)
    else:
        parts = [S.box("plinth", [4.6, 0.4, 4.6], "#2b2d42")] + [
            dict(p, at=[0, 0.4, 0]) for p in menger_parts(3, 4.0)]
    return S.asset(name, parts, **place)


if __name__ == "__main__":
    a = S.cli("menger_sponge", __doc__, kind="menger")
    S.write(fractal_spec(a.name, a.kind, **a.place), out=a.out)
