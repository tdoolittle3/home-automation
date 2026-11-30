"""Buildings with real detail, from a few numbers: the repetitive parts
(windows, merlons, columns, voussoirs, railings) are computed, so a tower
with 40 windows costs the model one function call.

    from recipes import architecture as A
    from worldgen import spec as S
    S.write(S.asset("harbour_light", A.lighthouse(floors=6), near="pond", offset=[-8, 0, 4],
                    role="building", material="stone"))

    tower(floors, radius, floor_h, ...)    round tower: plinth, floor bands,
                                           windows, balcony, merlons, roof, flag
    lighthouse(floors, ...)                striped tower + gallery + lantern + dome
    castle_wall(width, depth, height, ...) curtain wall square with corner
                                           towers, battlements and a gate
    temple(cols, rows, ...)                stepped base, columns, entablature,
                                           pediment
    bridge(span, width, rise, ...)         stone arch of voussoir blocks, deck,
                                           railings

Each returns a list of parts (front = +Z); wrap it with spec.asset().

    python3 architecture.py [name] --kind tower|lighthouse|castle|temple|bridge
"""

if __name__ == "__main__" and not __package__:
    import os
    import sys
    sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import recipes  # noqa: E402,F401  puts the toolkit (the skill's worldgen) on sys.path

import math

from worldgen import spec as S

TAU = 2 * math.pi


def _ring_items(n, radius, y, face=True, phase=0.0, color=None):
    out = []
    for k in range(n):
        a = TAU * k / n + phase
        out.append(S.item([radius * math.sin(a), y, radius * math.cos(a)],
                          rotation=[0, math.degrees(a), 0] if face else None, color=color))
    return out


def tower(floors=4, radius=2.2, floor_h=3.0, windows=6, wall="#d8c9a3", trim="#8d6e63",
          roof="#7b2d26", window="#2b3a4a", flag="#c0392b", taper=0.06, prefix=""):
    """A round stone tower. Part ids are prefixed (prefix="t1_") so two
    towers fit in one asset."""
    p = prefix
    h = floors * floor_h
    top_r = radius * (1 - taper)
    parts = [
        S.cylinder(p + "plinth", radius * 1.25, 0.6, S.shade(wall, 0.75)),
        S.lathe(p + "body", [[radius, 0], [top_r, h]], segments=16, color=wall, attach=S.on(p + "plinth", "top")),
    ]
    base_y = 0.6
    bands, wins = [], []
    for f in range(floors):
        y = base_y + f * floor_h
        r = radius + (top_r - radius) * (f / floors)
        if f:
            bands.append(S.item([0, y, 0], scale=[r + 0.08, 1, r + 0.08]))
        wins += _ring_items(windows, r + 0.02, y + floor_h * 0.55, phase=(f % 2) * math.pi / windows)
    if bands:
        parts.append(S.instances(p + "bands", {"shape": "cylinder", "radius": 1.0, "height": 0.18}, bands,
                                 at=[0, 0, 0], color=trim))
    parts.append(S.instances(p + "windows", {"shape": "box", "size": [0.55, 1.0, 0.14]}, wins, at=[0, 0, 0],
                             color=window))
    door = S.box(p + "door", [1.1, 2.1, 0.2], S.shade(trim, 0.7), at=[0, base_y + 1.05, radius - 0.02])
    parts.append(door)
    top = base_y + h
    parts += [
        S.cylinder(p + "balcony", top_r * 1.22, 0.35, S.shade(wall, 0.85), at=[0, top + 0.175, 0]),
        S.instances(p + "merlons", {"shape": "box", "size": [0.5, 0.6, 0.35]},
                    _ring_items(14, top_r * 1.15, top + 0.65), at=[0, 0, 0], color=S.shade(wall, 0.85)),
        S.cone(p + "roof", top_r * 1.05, top_r * 1.6, roof, at=[0, top + 0.35 + top_r * 0.8, 0]),
        S.cylinder(p + "pole", 0.05, 1.6, "#37474f", at=[0, top + 0.35 + top_r * 1.6 + 0.8, 0]),
        S.box(p + "flag", [0.9, 0.5, 0.04], flag, at=[0.47, top + 0.35 + top_r * 1.6 + 1.35, 0]),
    ]
    return parts


def lighthouse(floors=6, radius=1.8, floor_h=2.2, stripes=("#f4f1ea", "#c0392b"), lamp="#ffe082",
               cap="#263238"):
    """Tapered striped tower on a rock base, a railed gallery, a glazed
    lantern room and a dome with a vane: ~17 parts, reads from 50 m away."""
    h = floors * floor_h
    top_r = radius * 0.62
    prof, cols = [], []
    for f in range(floors + 1):  # one profile point per floor: the stripes follow the taper
        prof.append([radius + (top_r - radius) * f / floors, f * floor_h])
    parts = [
        S.lathe("rock", [[0, 0], [radius * 1.9, 0], [radius * 1.7, 0.5], [radius * 1.35, 1.0], [0, 1.0]],
                segments=9, color="#6d6a65"),
        S.cylinder("plinth", radius * 1.18, 0.5, "#9e9a92", at=[0, 1.25, 0]),
    ]
    y0 = 1.5
    for f in range(floors):  # one lathe per stripe: alternating colours up the taper
        a, b = prof[f], prof[f + 1]
        parts.append(S.lathe(f"stripe_{f}", [[a[0], 0], [b[0], floor_h]], segments=16,
                             color=stripes[f % 2], at=[0, y0 + f * floor_h, 0]))
        cols.append(stripes[f % 2])
    wins = []
    for f in range(1, floors):
        r = radius + (top_r - radius) * (f + 0.5) / floors
        a = TAU * (f * 0.37)
        wins.append(S.item([r * math.sin(a), y0 + f * floor_h + floor_h * 0.5, r * math.cos(a)],
                           rotation=[0, math.degrees(a), 0]))
    parts.append(S.instances("windows", {"shape": "box", "size": [0.4, 0.7, 0.12]}, wins, at=[0, 0, 0],
                             color="#2b3a4a"))
    parts.append(S.box("door", [0.9, 1.8, 0.2], "#4e342e", at=[0, y0 + 0.9, radius - 0.05]))
    top = y0 + h
    g = top_r * 1.55
    parts += [
        S.cylinder("gallery", g, 0.25, cap, at=[0, top + 0.125, 0]),
        S.instances("rail_posts", {"shape": "cylinder", "radius": 0.04, "height": 0.9},
                    _ring_items(20, g - 0.08, top + 0.7, face=False), at=[0, 0, 0], color=cap),
        S.tube("rail", [[g * math.sin(TAU * k / 32) - 0.0, top + 1.15, g * math.cos(TAU * k / 32)]
                        for k in range(32)], 0.04, closed=True, segments=5, color=cap, at=[0, 0, 0]),
        S.cylinder("lantern_base", top_r * 1.05, 0.4, cap, at=[0, top + 0.45, 0]),
        S.cylinder("lantern", top_r * 0.95, 1.6, lamp, at=[0, top + 1.45, 0]),
        S.instances("mullions", {"shape": "box", "size": [0.08, 1.6, 0.08]},
                    _ring_items(8, top_r * 0.97, top + 1.45), at=[0, 0, 0], color=cap),
        S.sphere("dome", top_r * 1.05, cap, scale=[1, 0.7, 1], at=[0, top + 2.25, 0]),
        S.cylinder("vane", 0.05, 1.0, cap, at=[0, top + 3.2, 0]),
        S.sphere("finial", 0.16, "#c9a227", at=[0, top + 3.75, 0]),
    ]
    return parts


def castle_wall(width=16.0, depth=12.0, height=4.0, thick=1.2, tower_r=1.8, stone="#9e9a92",
                roof="#3f4a7a", gate="#4e342e"):
    """Four curtain walls with merlons, round corner towers with conical
    roofs, a gatehouse arch on the front (+Z) wall."""
    parts = []
    hw, hd = width / 2, depth / 2
    walls = [("wall_back", [width, height, thick], [0, height / 2, -hd]),
             ("wall_l", [thick, height, depth], [-hw, height / 2, 0]),
             ("wall_r", [thick, height, depth], [hw, height / 2, 0])]
    gw = 3.0  # gate opening
    side = (width - gw) / 2
    walls += [("wall_fl", [side, height, thick], [-(gw + side) / 2, height / 2, hd]),
              ("wall_fr", [side, height, thick], [(gw + side) / 2, height / 2, hd]),
              ("gate_lintel", [gw, height * 0.3, thick], [0, height * 0.85, hd])]
    for pid, size, at in walls:
        parts.append(S.box(pid, size, stone, at=at))
    parts.append(S.box("gate", [gw - 0.2, height * 0.7, 0.15], gate, at=[0, height * 0.35, hd + thick / 2 + 0.05]))
    merl, step = [], 1.2
    for x in [i * step - hw + step / 2 for i in range(int(width / step))]:
        merl += [S.item([x, height + 0.3, -hd]), S.item([x, height + 0.3, hd])]
    for z in [i * step - hd + step / 2 for i in range(int(depth / step))]:
        merl += [S.item([-hw, height + 0.3, z], rotation=[0, 90, 0]), S.item([hw, height + 0.3, z], rotation=[0, 90, 0])]
    parts.append(S.instances("merlons", {"shape": "box", "size": [0.6, 0.6, thick]}, merl, at=[0, 0, 0],
                             color=S.shade(stone, 0.9)))
    th = height * 1.5
    for i, (x, z) in enumerate([(-hw, -hd), (hw, -hd), (-hw, hd), (hw, hd)]):
        parts += [S.cylinder(f"tower_{i}", tower_r, th, S.shade(stone, 0.95), at=[x, th / 2, z]),
                  S.cylinder(f"tower_{i}_ring", tower_r * 1.15, 0.4, S.shade(stone, 0.8), at=[x, th + 0.2, z]),
                  S.cone(f"tower_{i}_roof", tower_r * 1.25, tower_r * 2.0, roof, at=[x, th + 0.4 + tower_r, z])]
    parts.append(S.instances("slits", {"shape": "box", "size": [0.25, 0.9, 0.1]},
                             [S.item([x + tower_r * math.sin(a), th * 0.6, z + tower_r * math.cos(a)],
                                     rotation=[0, math.degrees(a), 0])
                              for (x, z) in [(-hw, -hd), (hw, -hd), (-hw, hd), (hw, hd)]
                              for a in (math.atan2(x, z),)], at=[0, 0, 0], color="#1f2a33"))
    return parts


def temple(cols=6, rows=8, col_h=4.0, spacing=1.6, marble="#efe9dd", roof="#b5651d", steps=3):
    """Greek-style temple: stepped stylobate, a peristyle of columns with
    bases and capitals, entablature and a triangular pediment front and back."""
    w, d = (cols - 1) * spacing + 1.6, (rows - 1) * spacing + 1.6
    parts, y = [], 0.0
    for s in range(steps):
        grow = (steps - s) * 0.5
        parts.append(S.box(f"step_{s}", [w + grow, 0.3, d + grow], S.shade(marble, 0.9 + 0.03 * s),
                           at=[0, y + 0.15, 0]))
        y += 0.3
    ring = []
    for i in range(cols):
        for j in range(rows):
            if i in (0, cols - 1) or j in (0, rows - 1):
                ring.append(((i - (cols - 1) / 2) * spacing, (j - (rows - 1) / 2) * spacing))
    parts += [
        S.instances("col_bases", {"shape": "box", "size": [0.75, 0.2, 0.75]},
                    [S.item([x, y + 0.1, z]) for x, z in ring], at=[0, 0, 0], color=marble),
        S.instances("columns", {"shape": "cylinder", "radius": 0.28, "height": col_h - 0.4},
                    [S.item([x, y + col_h / 2, z]) for x, z in ring], at=[0, 0, 0], color=marble),
        S.instances("capitals", {"shape": "box", "size": [0.8, 0.2, 0.8]},
                    [S.item([x, y + col_h - 0.1, z]) for x, z in ring], at=[0, 0, 0], color=S.shade(marble, 0.92)),
        S.box("cella", [w - 2 * spacing, col_h - 0.4, d - 2 * spacing], S.shade(marble, 0.85),
              at=[0, y + col_h / 2, 0]),
        S.box("door", [1.2, 2.4, 0.1], "#5d4037", at=[0, y + 1.2, (d - 2 * spacing) / 2 + 0.05]),
    ]
    y += col_h
    parts.append(S.box("architrave", [w + 0.3, 0.5, d + 0.3], S.shade(marble, 0.95), at=[0, y + 0.25, 0]))
    parts.append(S.box("frieze", [w + 0.4, 0.35, d + 0.4], "#c8bfae", at=[0, y + 0.675, 0]))
    y += 0.85
    ph = w * 0.22
    parts.append(S.extrude_polygon("pediment", [[-(w + 0.5) / 2, 0], [(w + 0.5) / 2, 0], [0, ph]], d + 0.5,
                                   marble, at=[0, y, (d + 0.5) / 2], rotation=[-90, 0, 0]))
    parts.append(S.box("roof_l", [(w + 0.8) / 2 / math.cos(math.atan2(ph, w / 2)) + 0.2, 0.15, d + 0.8], roof,
                       at=[-w / 4, y + ph / 2 + 0.1, 0], rotation=[0, 0, math.degrees(math.atan2(ph, (w + 0.5) / 2))]))
    parts.append(S.box("roof_r", [(w + 0.8) / 2 / math.cos(math.atan2(ph, w / 2)) + 0.2, 0.15, d + 0.8], roof,
                       at=[w / 4, y + ph / 2 + 0.1, 0], rotation=[0, 0, -math.degrees(math.atan2(ph, (w + 0.5) / 2))]))
    return parts


def bridge(span=12.0, width=3.0, rise=3.0, stone="#a1887f", deck="#8d6e63", rail="#5d4037", blocks=17):
    """A stone arch bridge along X: voussoir blocks on a circular arch,
    spandrel fill, a deck that walks, abutments and a railing each side."""
    R = (span ** 2 / 4 + rise ** 2) / (2 * rise)  # circle through both springers and the crown
    cy = rise - R
    half = math.asin((span / 2) / R)
    vous = []
    for k in range(blocks):
        a = -half + 2 * half * (k + 0.5) / blocks
        x, y = R * math.sin(a), cy + R * math.cos(a)
        vous.append(S.item([x, y, 0], rotation=[0, 0, -math.degrees(a)],
                           color=S.shade(stone, 0.9 if k % 2 else 1.0)))
    blen = 2 * half * R / blocks * 1.02
    deck_y = rise + 0.6
    parts = [
        S.instances("arch", {"shape": "box", "size": [blen, 0.7, width]}, vous, at=[0, 0, 0]),
        S.box("abut_l", [2.0, deck_y, width + 0.4], S.shade(stone, 0.8), at=[-span / 2 - 1.0, deck_y / 2, 0]),
        S.box("abut_r", [2.0, deck_y, width + 0.4], S.shade(stone, 0.8), at=[span / 2 + 1.0, deck_y / 2, 0]),
    ]
    fill = []
    n = 10
    for i in range(n):  # spandrel: columns of masonry between arch and deck
        x = -span / 2 + span * (i + 0.5) / n
        ya = cy + math.sqrt(max(0.0, R * R - x * x)) + 0.3
        hgt = deck_y - ya
        if hgt > 0.05:
            fill.append(S.item([x, ya + hgt / 2, 0], scale=[span / n, hgt, 1]))
    parts.append(S.instances("spandrel", {"shape": "box", "size": [1, 1, width * 0.96]}, fill, at=[0, 0, 0],
                             color=S.shade(stone, 0.95)))
    L = span + 4.0
    parts.append(S.box("deck", [L, 0.25, width + 0.3], deck, at=[0, deck_y + 0.125, 0]))
    posts = [S.item([x, deck_y + 0.6, z]) for z in (-width / 2, width / 2)
             for x in [-L / 2 + 0.2 + i * (L - 0.4) / 12 for i in range(13)]]
    parts += [S.instances("posts", {"shape": "box", "size": [0.15, 0.95, 0.15]}, posts, at=[0, 0, 0], color=rail),
              S.box("rail_l", [L, 0.1, 0.12], rail, at=[0, deck_y + 1.05, -width / 2]),
              S.box("rail_r", [L, 0.1, 0.12], rail, at=[0, deck_y + 1.05, width / 2])]
    # ramps down to the ground at both ends, so you can walk over it (the
    # player climbs slopes up to 50 degrees)
    run = max(4.0, deck_y * 1.6)
    ang = math.degrees(math.atan2(deck_y + 0.25, run))
    rl = math.hypot(run, deck_y + 0.25)
    for side, sx in (("l", -1), ("r", 1)):
        parts.append(S.box(f"ramp_{side}", [rl, 0.3, width + 0.3], deck,
                           at=[sx * (L / 2 + run / 2), (deck_y + 0.25) / 2, 0], rotation=[0, 0, -sx * ang]))
    return parts


def building_spec(name, kind="tower", **place):
    gen = {"tower": tower, "lighthouse": lighthouse, "castle": castle_wall, "temple": temple, "bridge": bridge}[kind]
    return S.asset(name, gen(), role="building", material="stone", **place)


if __name__ == "__main__":
    a = S.cli("stone_tower", __doc__, kind="tower")
    S.write(building_spec(a.name, a.kind, **a.place), out=a.out)
