"""L-system engine: a string rewriter + a 3D turtle. YOU supply the axiom,
the rules, the angle and what to draw; there are no built-in systems.

    from worldgen import lsystem as L, spec as S
    s = L.expand("A", {"A": "F[+A][-A]^FA", "F": "F"}, iterations=4)   # your rules
    segs, tips = L.turtle(s, angle=30, step=1.0, decay=0.8, tip="A")
    parts = L.to_parts(segs, tips, height=3.0, seg_color="#556270", tip_colors=["#c7f464", "#4ecdc4"])
    S.write(S.asset("my_branching_thing", parts, near="plaza"))

Turtle symbols: F (and S) move forward drawing; f moves without drawing;
+ - turn (yaw) about up, & ^ pitch, \\ / roll, | turn round; [ ] push/pop
the state; ! thins the line; any other symbol (A, B, X...) does nothing but
can be rewritten by your rules, and the `tip` symbol (or "]" for the end
of every bracketed run) records a tip position + heading.

turtle() returns plain data -- segments [(a, b, radius_hint, depth)] and
tips [(position, heading)] -- so you can draw them however you like: as
cylinders (to_parts), tubes, SDF capsules (blob.capsule) for a smooth
organic join, or anything else.
"""

if __name__ == "__main__" and not __package__:
    import os
    import sys
    sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import math
import random

from worldgen import spec as S

MAX_LEN = 400000


def expand(axiom, rules, iterations, seed=1):
    """Rewrite every symbol by rules[symbol] (unlisted symbols stay)
    `iterations` times. A rule may be a string, or a list of
    (weight, string) alternatives for a stochastic rule (seeded)."""
    rnd = random.Random(seed)
    s = axiom
    for _ in range(iterations):
        out = []
        for ch in s:
            r = rules.get(ch, ch)
            if isinstance(r, list):
                tot = sum(w for w, _ in r)
                x, acc = rnd.random() * tot, 0.0
                for w, alt in r:
                    acc += w
                    if x <= acc:
                        r = alt
                        break
            out.append(r)
        s = "".join(out)
        if len(s) > MAX_LEN:
            raise S.SpecError("L-system string too long: lower iterations")
    return s


def turtle(s, angle=25.0, step=1.0, radius=0.08, decay=0.85, tip="X", planar=False, seed=1, jitter=0.0):
    """Walk the string from the origin heading +Y. decay shrinks the step
    on every '['; jitter = random degrees added to each turn (seeded).
    planar=True ignores pitch and roll (a flat drawing in the XY plane).
    Returns (segments [(a, b, radius, depth)], tips [(p, heading)]);
    straight runs of F are merged into one segment."""
    rnd = random.Random(seed)
    H, L, U = [0.0, 1.0, 0.0], [-1.0, 0.0, 0.0], [0.0, 0.0, 1.0]
    pos, r, ln, depth = [0.0, 0.0, 0.0], radius, step, 0
    stack, segs, tips = [], [], []
    run = None  # [start, end] of the straight run being merged

    def flush():
        nonlocal run
        if run:
            segs.append((run[0], run[1], r, depth))
            run = None

    def turn(axis, deg):
        nonlocal H, L, U
        flush()
        a = math.radians(deg + (rnd.uniform(-jitter, jitter) if jitter else 0.0))
        m = S.axis_angle_matrix(axis, a)
        H, L, U = S.mat_vec(m, H), S.mat_vec(m, L), S.mat_vec(m, U)
        # re-orthonormalise: thousands of turns otherwise drift the frame
        # until a heading is no longer unit length (and segments shrink/explode)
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
        elif ch == "f":
            flush()
            pos = [pos[k] + H[k] * ln for k in range(3)]
        elif ch == "+":
            turn(U, angle)
        elif ch == "-":
            turn(U, -angle)
        elif ch == "|":
            turn(U, 180.0)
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
            if tip == "]":
                tips.append((list(pos), H))
            if stack:
                pos, H, L, U, r, ln, depth = stack.pop()
        elif ch == tip:
            flush()
            tips.append((list(pos), H))
    flush()
    return segs, tips


def to_parts(segs, tips=(), height=3.0, seg_color="#777777", tip_colors=None, width=0.035, taper=0.62,
             tip_shape=None, tip_size=0.045, seed=1, max_tips=1500, pid="segments"):
    """Draw turtle output as instanced cylinders (+ tip copies), scaled so
    the whole thing is `height` m tall, standing on the part origin.
    width = segment thickness as a fraction of height at depth 0, x taper
    per depth level. tip_shape = a part-like dict ({"shape": "sphere",
    "radius": 0.5}); default a small cone along the heading. Tips are looks
    only (collider=False): thousands of tiny colliders just snag a player."""
    if not segs:
        raise S.SpecError("the turtle drew nothing: the string needs F symbols")
    top = max(max(a[1], b[1]) for a, b, _, _ in segs) or 1.0
    f = height / top
    maxd = max(d for *_, d in segs) or 1
    items = []
    for a, b, _, d in segs:
        c, length, rot = S.segment([x * f for x in a], [x * f for x in b])
        if length < 0.02:
            continue
        w = max(0.02, height * width * (taper ** d))
        col = S.lerp_hex(seg_color, tip_colors[0], d / maxd * 0.6) if tip_colors else seg_color
        items.append(S.item(c, rotation=rot, scale=[w, length, w], color=col))
    if len(items) > 3500:
        raise S.SpecError(f"{len(items)} segments: lower iterations")
    parts = [S.instances(pid, {"shape": "cylinder", "radius": 0.5, "height": 1.0}, items, at=[0, 0, 0])]
    tips = list(tips)[:: max(1, len(tips) // max_tips)] if tips else []
    if tips:
        rnd = random.Random(seed)
        cols = tip_colors or [seg_color]
        tip_items = []
        for p, h in tips:
            k = height * tip_size * rnd.uniform(0.8, 1.3)
            tip_items.append(S.item([x * f for x in p], rotation=S.align_y(h), scale=[k, k * 1.4, k * 0.35],
                                    color=S.gradient(list(cols), rnd.random())))
        parts.append(S.instances(f"{pid}_tips", tip_shape or {"shape": "cone", "radius": 0.5, "height": 1.2},
                                 tip_items, at=[0, 0, 0], collider=False))
    return parts
