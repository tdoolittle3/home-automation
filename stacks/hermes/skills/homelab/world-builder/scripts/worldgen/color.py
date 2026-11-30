"""Colour helpers: palettes from hue maths, gradients, shading. Pick a
base hue for YOUR subject; these give you colours that go together.

    from worldgen import color as C
    pal = C.analogous(0.08, n=3)            # three neighbouring warm hues
    acc = C.complement(pal[0])              # the accent across the wheel
    c = C.gradient(["#264653", "#e9c46a"], t)  # t in 0..1
    C.shade("#8d6e63", 0.8)                 # darker trim; 1.2 = lighter

  hsv(h, s, v) / hexc(r, g, b) / rgb(hex) / to_hsv(hex)
  analogous(h, n, spread, s, v)   triad(h)   tetrad(h)   split(h)
  complement(hex)   monochrome(h, n)   gradient(stops, t)   lerp(a, b, t)
  shade(hex, f)   mix(a, b)   jitter(hex, amount, seed)   ramp(stops, n)
"""

if __name__ == "__main__" and not __package__:
    import os
    import sys
    sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import colorsys
import random

from worldgen.spec import gradient, hexc, hsv, lerp_hex, rgb, shade  # noqa: F401  re-exported

lerp = lerp_hex


def to_hsv(hex_):
    return colorsys.rgb_to_hsv(*rgb(hex_))


def analogous(h, n=3, spread=0.08, s=0.6, v=0.85):
    """n hues either side of h (0..1), spread apart: harmonious bases."""
    return [hsv(h + (k - (n - 1) / 2) * spread, s, v) for k in range(n)]


def triad(h, s=0.6, v=0.85):
    return [hsv(h + k / 3, s, v) for k in range(3)]


def tetrad(h, s=0.6, v=0.85):
    return [hsv(h + k / 4, s, v) for k in range(4)]


def split(h, s=0.6, v=0.85, spread=0.08):
    """Base + the two hues beside its complement."""
    return [hsv(h, s, v), hsv(h + 0.5 - spread, s, v), hsv(h + 0.5 + spread, s, v)]


def complement(hex_):
    h, s, v = to_hsv(hex_)
    return hsv(h + 0.5, s, v)


def monochrome(h, n=4, s=0.5):
    """n values of one hue, dark to light."""
    return [hsv(h, s, 0.3 + 0.6 * k / max(1, n - 1)) for k in range(n)]


def mix(a, b):
    return lerp_hex(a, b, 0.5)


def ramp(stops, n):
    """n evenly spaced colours along the gradient stops."""
    return [gradient(stops, k / max(1, n - 1)) for k in range(n)]


def jitter(hex_, amount=0.05, seed=None):
    """A slightly varied copy (value and hue nudged): breaks up flat colour
    on repeated parts. Seeded for repeatable output."""
    r = random.Random(seed)
    h, s, v = to_hsv(hex_)
    return hsv(h + r.uniform(-amount, amount) * 0.3, s, max(0.0, min(1.0, v + r.uniform(-amount, amount))))
