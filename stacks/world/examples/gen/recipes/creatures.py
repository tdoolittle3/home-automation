"""Low-poly animals from a few intuitive numbers, built on blob.py: smooth
blended body / limbs / head, one mesh with per-face colours, invisible
primitive colliders. Faces +Z (front), feet on y=0, real size in metres
(scale=3 for a statue).

    from recipes import creatures as C
    from worldgen import spec as S
    S.write(S.asset("eval_cat", C.animal("cat"), near="plaza", offset=[3, 0, 2], role="animal"))
    # or tweak a preset / build your own:
    S.write(S.asset("big_fox", C.quadruped(**dict(C.PRESETS["fox"], scale=2.5)), near="pond", role="animal"))

Templates (every argument has a default; lengths in metres before `scale`):
  quadruped(body_len, body_h, body_w, leg_len, leg_r, neck_len, neck_angle,
            neck_r, head_len, head_r, head_tilt, snout_len, snout_r,
            ears ("pointy" | "round" | "floppy" | "long" | "none"), ear_size,
            tail ("up" | "hang" | "bushy" | "short" | "none"), tail_len, tail_r,
            mane, ossicones, palette {body, belly, accent, hoof, nose, eye,
            tail_tip}, pattern ("tabby" | "spots" | "socks" | None), scale)
  biped(height, ...)  bird(size, ...)  fish(length, ...)
Presets: cat, horse, dog, giraffe, fox (quadrupeds), penguin, robin, goldfish.

What reads as what: silhouette first. Legs: thin and long = horse,
giraffe; short = cat, dog. Neck_angle 50-75 deg lifts the head. Ears and
tail are the strongest cues (pointy + up-curled = cat, big pointy + bushy
= fox, floppy + short = dog, small + hanging hair = horse).

    python3 creatures.py [name] --kind cat|horse|dog|giraffe|fox|penguin|robin|goldfish
"""

if __name__ == "__main__" and not __package__:
    import os
    import sys
    sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import recipes  # noqa: E402,F401  puts the toolkit (the skill's worldgen) on sys.path

import math

from worldgen import blob as B
from worldgen import spec as S

D2R = math.pi / 180

DEFAULT_PALETTE = {"body": "#b07d4f", "belly": "#e8d2b0", "accent": "#5a3a22", "hoof": "#2b2320",
                   "nose": "#2b2320", "eye": "#141414", "tail_tip": None}


def _cellnoise(x, y, z, size):
    """Distance to the nearest jittered grid point (0..~1 in cell units),
    deterministic: giraffe patches, dalmatian spots."""
    best = 9.0
    cx, cy, cz = math.floor(x / size), math.floor(y / size), math.floor(z / size)
    for i in (cx - 1, cx, cx + 1):
        for j in (cy - 1, cy, cy + 1):
            for k in (cz - 1, cz, cz + 1):
                h = math.sin(i * 127.1 + j * 311.7 + k * 74.7) * 43758.5453
                jx = h - math.floor(h)
                h = math.sin(i * 269.5 + j * 183.3 + k * 246.1) * 43758.5453
                jy = h - math.floor(h)
                h = math.sin(i * 113.5 + j * 271.9 + k * 124.6) * 43758.5453
                jz = h - math.floor(h)
                d = math.dist((x / size, y / size, z / size), (i + jx, j + jy, k + jz))
                best = min(best, d)
    return best


def _smooth(pts, sub):
    """Catmull-Rom through pts, `sub` pieces per span: a tail drawn as 5
    points becomes a smooth curve instead of a kinked one."""
    out = []
    P = [pts[0]] + pts + [pts[-1]]
    for i in range(1, len(P) - 2):
        p0, p1, p2, p3 = P[i - 1], P[i], P[i + 1], P[i + 2]
        for j in range(sub):
            t = j / sub
            out.append([0.5 * (2 * p1[k] + (-p0[k] + p2[k]) * t + (2 * p0[k] - 5 * p1[k] + 4 * p2[k] - p3[k]) * t * t
                               + (-p0[k] + 3 * p1[k] - 3 * p2[k] + p3[k]) * t ** 3) for k in range(3)])
    out.append(pts[-1])
    return out


def quadruped(body_len=1.0, body_h=0.25, body_w=0.2, leg_len=0.5, leg_r=0.06, neck_len=0.3, neck_angle=45,
              neck_r=0.1, head_len=0.3, head_r=0.12, head_tilt=10, snout_len=0.12, snout_r=0.06,
              ears="pointy", ear_size=0.08, tail="up", tail_len=0.5, tail_r=0.04, mane=False, ossicones=False,
              palette=None, pattern=None, scale=1.0, budget=3500, res=None, pid="body"):
    """Four legs, a body, a neck and a head. Returns parts (mesh + colliders)."""
    pal = dict(DEFAULT_PALETTE, **(palette or {}))
    s = scale
    L, bh, bw, ll = body_len * s, body_h * s, body_w * s, leg_len * s
    yb = ll + bh * 0.55                    # body centre height
    blob = B.Blob(smooth=0.09 * min(bh, bw) * 2.2)

    # colours: functions of position so a belly, socks or a pattern follow the shape
    def body_col(x, y, z):
        if y < yb - bh * 0.45:
            return pal["belly"]
        if pattern == "spots" and _cellnoise(x, y, z, bh * 0.55) < 0.42:
            return pal["accent"]
        if pattern == "tabby" and math.sin(z / (bh * 0.22) + 0.6 * math.sin(y / (bh * 0.3))) > 0.55:
            return pal["accent"]
        return pal["body"]

    def leg_col(x, y, z):
        if y < ll * 0.12:
            return pal["hoof"]
        if pattern == "socks" and y < ll * 0.45:
            return pal["accent"]
        if pattern == "spots" and _cellnoise(x, y, z, bh * 0.55) < 0.42 and y > ll * 0.35:
            return pal["accent"]
        return pal["body"]

    # body: barrel + chest + haunch, blended
    blob.add(B.ellipsoid([0, yb, 0], [bw, bh, L * 0.5]), body_col)
    blob.add(B.ellipsoid([0, yb + bh * 0.08, L * 0.3], [bw * 1.05, bh * 1.05, L * 0.24]), body_col)
    blob.add(B.ellipsoid([0, yb + bh * 0.02, -L * 0.3], [bw * 1.02, bh * 1.0, L * 0.24]), body_col)

    # legs: thigh -> knee -> foot, back legs with the hock bent backwards
    lr = leg_r * s
    for sx in (-1, 1):
        for front in (True, False):
            z0 = L * (0.33 if front else -0.33)
            top = [sx * bw * 0.55, yb - bh * 0.15, z0]
            knee = [sx * bw * 0.6, ll * (0.5 if front else 0.55), z0 + (0.02 if front else -0.1) * ll]
            foot = [sx * bw * 0.6, lr * 0.9, z0 + (0.0 if front else -0.02) * ll]
            blob.add(B.capsule(top, knee, lr * 1.6 if not front else lr * 1.35, lr), leg_col)
            blob.add(B.capsule(knee, foot, lr, lr * 0.85), leg_col)
            blob.add(B.ellipsoid([foot[0], lr * 0.75, foot[2] + lr * 0.4], [lr * 1.05, lr * 0.75, lr * 1.4]),
                     leg_col, k=lr * 0.6, collider=False)

    # neck and head
    na = neck_angle * D2R
    n0 = [0, yb + bh * 0.35, L * 0.4]
    n1 = [0, n0[1] + math.sin(na) * neck_len * s, n0[2] + math.cos(na) * neck_len * s]
    nr = neck_r * s
    blob.add(B.capsule(n0, n1, nr * 1.3, nr * 0.8), body_col)  # thick at the shoulders
    if mane:  # a ridge of hair along the top of the neck, up between the ears
        steps = 8
        up = [0, math.cos(na), -math.sin(na)]  # perpendicular to the neck, upward/back
        for i in range(steps):
            t = i / (steps - 1)
            r = nr * (1.3 - 0.5 * t)
            p = [0, n0[1] + (n1[1] - n0[1]) * t + up[1] * r * 0.9, n0[2] + (n1[2] - n0[2]) * t + up[2] * r * 0.9]
            blob.add(B.ellipsoid(p, [nr * 0.22, nr * 0.5, nr * 0.55], rot=[-(90 - neck_angle), 0, 0]),
                     pal["accent"], k=nr * 0.15, collider=False)
    ht = head_tilt * D2R  # nose down
    hdir = [0, -math.sin(ht), math.cos(ht)]
    hl, hr = head_len * s, head_r * s
    hc = [0, n1[1] + hr * 0.25, n1[2] + hl * 0.25]
    blob.add(B.ellipsoid(hc, [hr * 0.9, hr, hl * 0.5], rot=[head_tilt, 0, 0]), body_col)
    sn0 = [hc[i] + hdir[i] * hl * 0.25 for i in range(3)]
    sn1 = [hc[i] + hdir[i] * (hl * 0.45 + snout_len * s) for i in range(3)]
    sr = snout_r * s
    blob.add(B.capsule(sn0, sn1, sr * 1.15, sr * 0.8), body_col, k=sr * 0.8)
    blob.add(B.sphere([sn1[0], sn1[1] + sr * 0.25, sn1[2] + sr * 0.55], sr * 0.4), pal["nose"],
             k=sr * 0.15, collider=False)
    for sx in (-1, 1):  # eyes
        ex = [sx * hr * 0.72, hc[1] + hr * 0.35, hc[2] + hl * 0.18]
        blob.add(B.sphere(ex, hr * 0.17), pal["eye"], k=hr * 0.03, collider=False)

    # ears
    es = ear_size * s
    hup = [0, math.cos(ht), math.sin(ht)]  # the head's own "up": ears sit on the poll even when it nods
    for sx in (-1, 1):
        base = [sx * hr * 0.55, hc[1] + hup[1] * hr * 0.75 - hdir[1] * hl * 0.15,
                hc[2] + hup[2] * hr * 0.75 - hdir[2] * hl * 0.15]
        if ears == "pointy":
            blob.add(B.capsule(base, [base[0] + sx * es * 0.3, base[1] + es * 1.2, base[2] - es * 0.15],
                               es * 0.5, es * 0.06), pal["body"], k=es * 0.15, collider=False)
        elif ears == "long":
            blob.add(B.capsule(base, [base[0] + sx * es * 0.4, base[1] + es * 2.2, base[2] - es * 0.4],
                               es * 0.35, es * 0.08), pal["body"], k=es * 0.12, collider=False)
        elif ears == "round":
            blob.add(B.sphere([base[0], base[1] + es * 0.3, base[2]], es * 0.55), pal["body"], k=es * 0.15,
                     collider=False)
        elif ears == "floppy":
            blob.add(B.ellipsoid([sx * hr * 0.95, hc[1] - hr * 0.05, hc[2] - hl * 0.08], [es * 0.25, es * 1.1, es * 0.6],
                                 rot=[0, 0, sx * 12]), pal["accent"], k=es * 0.15, collider=False)
    if ossicones:
        for sx in (-1, 1):
            b0 = [sx * hr * 0.3, hc[1] + hr * 0.8, hc[2] - hl * 0.2]
            blob.add(B.capsule(b0, [b0[0], b0[1] + hr * 1.1, b0[2] - hr * 0.15], hr * 0.2, hr * 0.16),
                     pal["accent"], k=hr * 0.1, collider=False)
            blob.add(B.sphere([b0[0], b0[1] + hr * 1.15, b0[2] - hr * 0.15], hr * 0.26), pal["hoof"],
                     k=hr * 0.05, collider=False)

    # tail: a chain of tapering capsules along a curve
    tl, tr = tail_len * s, tail_r * s
    t0 = [0, yb + bh * 0.4, -L * 0.48]
    if tail != "none":
        if tail == "up":       # cat: out, then curling up
            pts = [(0, 0.0, 0.0), (0, 0.15, -0.25), (0, 0.45, -0.4), (0, 0.8, -0.38), (0.05, 1.0, -0.22)]
        elif tail == "hang":   # horse: a short dock, then hair falling down
            pts = [(0, 0.0, 0.0), (0, -0.1, -0.15), (0, -0.4, -0.25), (0, -0.75, -0.28), (0, -0.98, -0.25)]
        elif tail == "bushy":  # fox: low, thick, straight out behind
            pts = [(0, 0.0, 0.0), (0, -0.12, -0.3), (0, -0.22, -0.6), (0, -0.25, -0.85), (0, -0.2, -1.0)]
        else:                  # short: dog, up-tilted
            pts = [(0, 0.0, 0.0), (0, 0.35, -0.3), (0, 0.6, -0.5)]
        P = _smooth([[t0[0] + x * tl, t0[1] + y * tl, t0[2] + z * tl] for x, y, z in pts], 3)
        n = len(P) - 1
        for i in range(n):
            if tail == "bushy":
                r_a, r_b = tr * (1.0 + 1.4 * math.sin(math.pi * i / n)), tr * (1.0 + 1.4 * math.sin(math.pi * (i + 1) / n))
            elif tail == "hang":
                r_a, r_b = tr * (0.8 + 0.6 * i / n), tr * (0.8 + 0.6 * (i + 1) / n)
            else:
                r_a, r_b = tr * (1 - 0.4 * i / n), tr * (1 - 0.4 * (i + 1) / n)
            tip = i == n - 1 and pal.get("tail_tip")
            col = pal["tail_tip"] if tip else (pal["accent"] if tail == "hang" else pal["body"])
            blob.add(B.capsule(P[i], P[i + 1], r_a, r_b), col, k=tr * 0.5, collider=(i == 0 and tail != "hang"))
    return blob.parts(pid, budget=budget, res=res or (96 if B.accel.numpy() is not None else 40))


def biped(height=1.7, body="#3d5a80", skin="#f2c9a0", legs="#293241", accent="#ee6c4d", belly=None,
          arms=True, beak=False, flippers=False, leg_frac=0.42, torso_frac=0.35, head_frac=0.1,
          scale=1.0, budget=3000, res=None, pid="body"):
    """Upright two-legged figure (a person-ish character, a penguin with
    beak=True, flippers=True). Proportions follow `height`: legs, torso and
    head radius as fractions of it."""
    h = height * scale
    blob = B.Blob(smooth=0.04 * h)
    leg_h, torso_h, head_r = h * leg_frac, h * torso_frac, h * head_frac
    yt = leg_h + torso_h / 2
    tw = h * (0.13 if not flippers else 0.17)

    def torso_col(x, y, z):
        if belly and z > tw * 0.35 and abs(x) < tw * 0.75:
            return belly
        return body
    blob.add(B.ellipsoid([0, yt, 0], [tw, torso_h / 2, tw * 0.75]), torso_col)
    hy = leg_h + torso_h + head_r * 0.9
    blob.add(B.sphere([0, hy, 0], head_r), skin if not beak else body)
    for sx in (-1, 1):
        blob.add(B.capsule([sx * tw * 0.45, leg_h, 0], [sx * tw * 0.5, h * 0.04, 0.0], h * 0.045, h * 0.04), legs)
        blob.add(B.ellipsoid([sx * tw * 0.5, h * 0.025, h * 0.04], [h * 0.04, h * 0.025, h * 0.075]),
                 accent if beak else legs, collider=False)
        if arms or flippers:
            a0 = [sx * tw * 0.95, leg_h + torso_h * 0.85, 0]
            a1 = [sx * tw * (1.35 if not flippers else 1.25), leg_h + torso_h * (0.25 if not flippers else 0.3), 0.02 * h]
            blob.add(B.capsule(a0, a1, h * (0.035 if not flippers else 0.03), h * 0.03),
                     body if flippers else skin if not arms else body, k=0.02 * h)
        blob.add(B.sphere([sx * head_r * 0.4, hy + head_r * 0.2, head_r * 0.85], head_r * 0.13), "#141414",
                 k=0.005 * h, collider=False)
    if beak:
        blob.add(B.capsule([0, hy - head_r * 0.1, head_r * 0.7], [0, hy - head_r * 0.2, head_r * 1.6],
                           head_r * 0.25, head_r * 0.04), accent, k=0.01 * h, collider=False)
    return blob.parts(pid, budget=budget, res=res or (80 if B.accel.numpy() is not None else 40))


def bird(size=0.3, body="#7a4e2d", breast="#e4572e", wing="#5b3a22", beak_col="#f4a261", legs_col="#3d2b1f",
         scale=1.0, budget=2500, res=None, pid="body"):
    """A songbird perched upright: round body, head, beak, folded wings,
    a fanned tail and thin legs. size = body length."""
    s = size * scale
    blob = B.Blob(smooth=0.06 * s)
    yb = s * 0.55

    def body_col(x, y, z):
        return breast if z > s * 0.05 and y < yb + s * 0.15 else body
    blob.add(B.ellipsoid([0, yb, 0], [s * 0.32, s * 0.36, s * 0.45], rot=[-25, 0, 0]), body_col)
    hc = [0, yb + s * 0.42, s * 0.22]
    blob.add(B.sphere(hc, s * 0.24), body_col)
    blob.add(B.capsule([0, hc[1], hc[2] + s * 0.18], [0, hc[1] - s * 0.03, hc[2] + s * 0.42], s * 0.07, s * 0.008),
             beak_col, k=s * 0.02, collider=False)
    for sx in (-1, 1):
        blob.add(B.ellipsoid([sx * s * 0.27, yb + s * 0.05, -s * 0.05], [s * 0.07, s * 0.25, s * 0.38], rot=[-30, 0, 0]),
                 wing, k=s * 0.03, collider=False)
        blob.add(B.sphere([sx * s * 0.14, hc[1] + s * 0.06, hc[2] + s * 0.17], s * 0.04), "#111111",
                 k=s * 0.005, collider=False)
        blob.add(B.capsule([sx * s * 0.1, yb - s * 0.3, 0], [sx * s * 0.1, s * 0.0, s * 0.03], s * 0.025, s * 0.02),
                 legs_col, k=s * 0.01, collider=False)
    blob.add(B.ellipsoid([0, yb - s * 0.12, -s * 0.5], [s * 0.18, s * 0.04, s * 0.3], rot=[25, 0, 0]),
             wing, k=s * 0.04, collider=False)
    return blob.parts(pid, budget=budget, res=res or (80 if B.accel.numpy() is not None else 40))


def fish(length=0.6, body="#f4a259", belly="#fbe3c0", fin="#e76f51", stripes=None, height=0.8,
         scale=1.0, budget=2500, res=None, pid="body"):
    """A fish swimming along +Z, `height` m above the ground (it floats:
    pair it with a stand or a pond). stripes = a colour for vertical bands."""
    L = length * scale
    blob = B.Blob(smooth=0.05 * L)
    y = height * scale

    def col(x, yy, z):
        if yy < y - L * 0.08:
            return belly
        if stripes and math.sin(z / (L * 0.06)) > 0.6:
            return stripes
        return body
    blob.add(B.ellipsoid([0, y, 0], [L * 0.12, L * 0.22, L * 0.5]), col)
    blob.add(B.ellipsoid([0, y, -L * 0.62], [L * 0.02, L * 0.2, L * 0.13], rot=[0, 0, 0]), fin, k=L * 0.06)
    blob.add(B.ellipsoid([0, y + L * 0.22, -L * 0.05], [L * 0.015, L * 0.1, L * 0.2], rot=[-20, 0, 0]), fin,
             k=L * 0.04, collider=False)
    for sx in (-1, 1):
        blob.add(B.ellipsoid([sx * L * 0.12, y - L * 0.08, L * 0.15], [L * 0.07, L * 0.015, L * 0.1],
                             rot=[0, sx * 30, sx * 20]), fin, k=L * 0.02, collider=False)
        blob.add(B.sphere([sx * L * 0.09, y + L * 0.06, L * 0.36], L * 0.03), "#111111", k=L * 0.005, collider=False)
    return blob.parts(pid, budget=budget, res=res or (80 if B.accel.numpy() is not None else 40), ground=False)


PRESETS = {
    "cat": dict(body_len=0.42, body_h=0.11, body_w=0.09, leg_len=0.2, leg_r=0.022, neck_len=0.06, neck_angle=55,
                neck_r=0.055, head_len=0.14, head_r=0.085, head_tilt=0, snout_len=0.01, snout_r=0.03,
                ears="pointy", ear_size=0.055, tail="up", tail_len=0.36, tail_r=0.018, pattern="tabby",
                palette={"body": "#e08a3c", "belly": "#f6dfc0", "accent": "#a8551c", "hoof": "#f6dfc0",
                         "nose": "#e07a8a", "eye": "#1b3a1b"}),
    "horse": dict(body_len=1.45, body_h=0.34, body_w=0.27, leg_len=0.9, leg_r=0.062, neck_len=0.62, neck_angle=58,
                  neck_r=0.16, head_len=0.6, head_r=0.15, head_tilt=50, snout_len=0.1, snout_r=0.1,
                  ears="pointy", ear_size=0.12, tail="hang", tail_len=0.75, tail_r=0.06, mane=True,
                  palette={"body": "#8b5a2b", "belly": "#7a4e25", "accent": "#2b1d14", "hoof": "#2b1d14",
                           "nose": "#3a2a20", "eye": "#111111"}),
    "dog": dict(body_len=0.62, body_h=0.16, body_w=0.12, leg_len=0.34, leg_r=0.032, neck_len=0.14, neck_angle=50,
                neck_r=0.08, head_len=0.2, head_r=0.09, head_tilt=8, snout_len=0.09, snout_r=0.045,
                ears="floppy", ear_size=0.08, tail="short", tail_len=0.22, tail_r=0.025,
                palette={"body": "#d9a35f", "belly": "#f1dcb5", "accent": "#9c6b34", "hoof": "#3b2a1e",
                         "nose": "#1f1a17", "eye": "#1f1a17"}),
    "giraffe": dict(body_len=1.3, body_h=0.36, body_w=0.27, leg_len=1.55, leg_r=0.055, neck_len=1.75, neck_angle=68,
                    neck_r=0.12, head_len=0.52, head_r=0.14, head_tilt=35, snout_len=0.08, snout_r=0.075,
                    ears="pointy", ear_size=0.08, tail="hang", tail_len=0.7, tail_r=0.025, mane=True,
                    ossicones=True, pattern="spots",
                    palette={"body": "#f1d39b", "belly": "#f6e4bd", "accent": "#a0581f", "hoof": "#3b2a1e",
                             "nose": "#5a3a22", "eye": "#111111"}),
    "fox": dict(body_len=0.55, body_h=0.13, body_w=0.1, leg_len=0.26, leg_r=0.022, neck_len=0.1, neck_angle=40,
                neck_r=0.065, head_len=0.16, head_r=0.075, head_tilt=0, snout_len=0.1, snout_r=0.03,
                ears="pointy", ear_size=0.08, tail="bushy", tail_len=0.45, tail_r=0.04, pattern="socks",
                palette={"body": "#d8641e", "belly": "#f7efe3", "accent": "#2a1a12", "hoof": "#2a1a12",
                         "nose": "#1a1a1a", "eye": "#1a1a1a", "tail_tip": "#f7efe3"}),
}
OTHER = {
    "penguin": lambda **kw: biped(height=0.9, body="#1d2731", skin="#1d2731", belly="#f4f6f8", legs="#f4a261",
                                  accent="#f4a261", arms=False, beak=True, flippers=True, leg_frac=0.08,
                                  torso_frac=0.62, head_frac=0.12, **kw),
    "robin": lambda **kw: bird(**kw),
    "goldfish": lambda **kw: fish(stripes="#ffffff", **kw),
}


def animal(kind, scale=1.0, budget=None, **overrides):
    """Parts for a preset: animal("cat"), animal("horse", scale=2),
    animal("fox", tail_len=0.6)."""
    if kind in PRESETS:
        p = dict(PRESETS[kind], scale=scale, **overrides)
        if budget:
            p["budget"] = budget
        return quadruped(**p)
    if kind in OTHER:
        return OTHER[kind](scale=scale, **({"budget": budget} if budget else {}), **overrides)
    raise S.SpecError(f"unknown animal {kind!r}: one of {', '.join(list(PRESETS) + list(OTHER))}")


def snowman():
    """The SDF demo that used to ship in the toolkit's blob.py."""
    b = B.Blob(smooth=0.12)
    b.add(B.sphere([0, 0.55, 0], 0.55), "#f4f6f8")
    b.add(B.sphere([0, 1.3, 0], 0.4), "#f4f6f8")
    b.add(B.sphere([0, 1.88, 0], 0.28), "#f4f6f8")
    b.add(B.capsule([0, 1.88, 0.25], [0, 1.86, 0.5], 0.06, 0.01), "#ef8a17", k=0.02, collider=False)  # carrot
    b.add(B.box([0, 2.2, 0], [0.22, 0.14, 0.22], round=0.03), "#263238", k=0.02)                    # hat
    b.add(B.Prim("box", [0, 2.08, 0], half=[0.34, 0.025, 0.34], round=0.01), "#263238", k=0.01, collider=False)
    b.add(B.torus([0, 1.62, 0], 0.26, 0.07), "#c0392b", k=0.03)                                     # scarf
    for x in (-0.1, 0.1):
        b.cut(B.sphere([x, 1.97, 0.25], 0.035), k=0.01)                                               # eyes
    return b


if __name__ == "__main__":
    a = S.cli("cat", __doc__, kind="cat", scale=1.0)
    S.write(S.asset(a.name, animal(a.kind, a.scale), role="animal", **a.place), out=a.out)
