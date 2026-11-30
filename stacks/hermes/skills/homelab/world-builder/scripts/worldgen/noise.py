"""Seeded noise for organic variation: roughness, wobble, terrain, colour
speckle. Deterministic for a seed. value / perlin take floats OR numpy
arrays (so they work inside blob.custom() fields on the fast path);
simplex2 is floats only.

    from worldgen import noise as N
    n = N.Noise(seed=7)
    h = n.fbm2(x * 0.3, z * 0.3, octaves=4)          # about -1..1
    d = n.perlin3(x * 2, y * 2, z * 2)               # about -1..1
    r = N.rng(7); r.uniform(0, 1)                    # a seeded random.Random

  Noise(seed).value2/value3   lattice value noise, smooth, -1..1
  Noise(seed).perlin2/perlin3 gradient noise, -1..1 (0 at lattice points)
  Noise(seed).simplex2        2D simplex noise, about -1..1 (floats)
  Noise(seed).fbm2/fbm3       octaves of perlin (or kind="value"), about -1..1
  Noise(seed).ridged2         1 - |perlin| octaves: sharp creases, 0..1
  rng(seed)                   random.Random(seed)
"""

if __name__ == "__main__" and not __package__:
    import os
    import sys
    sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import math
import random

from worldgen import accel

_G3 = [(1, 1, 0), (-1, 1, 0), (1, -1, 0), (-1, -1, 0), (1, 0, 1), (-1, 0, 1), (1, 0, -1), (-1, 0, -1),
       (0, 1, 1), (0, -1, 1), (0, 1, -1), (0, -1, -1), (1, 1, 0), (0, -1, 1), (-1, 1, 0), (0, -1, -1)]
_G2 = [(math.cos(a), math.sin(a)) for a in (2 * math.pi * k / 8 for k in range(8))]


def rng(seed=1):
    return random.Random(seed)


def _is_arr(x):
    return hasattr(x, "shape")


def _fade(t):
    return t * t * t * (t * (t * 6 - 15) + 10)


class Noise:
    def __init__(self, seed=1):
        r = random.Random(seed)
        p = list(range(256))
        r.shuffle(p)
        self.perm = p + p
        self.vals = [r.uniform(-1, 1) for _ in range(256)]
        # the raw module, not accel.numpy(): arrays only ever arrive when the
        # caller (blob meshing) is on the numpy path, whatever FORCE_PURE was
        # when this Noise was made
        np = accel._np
        if np is not None:
            self._np = np
            self._perm = np.array(self.perm, dtype=np.int64)
            self._vals = np.array(self.vals)
            self._g3 = np.array(_G3, dtype=float)
            self._g2 = np.array(_G2, dtype=float)
        else:
            self._np = None

    # -------------------------------------------------- lattice helpers

    def _floor(self, x):
        if _is_arr(x):
            f = self._np.floor(x)
            return f.astype(self._np.int64), x - f
        f = math.floor(x)
        return int(f), x - f

    def _h(self, *ix):
        """perm hash of integer lattice coords (ints or int arrays)."""
        if _is_arr(ix[0]):
            P = self._perm
            h = P[ix[0] & 255]
            for i in ix[1:]:
                h = P[(h + i) & 255]
            return h
        h = self.perm[ix[0] & 255]
        for i in ix[1:]:
            h = self.perm[(h + i) & 255]
        return h

    @staticmethod
    def _lerp(a, b, t):
        return a + (b - a) * t

    # -------------------------------------------------- value noise

    def value2(self, x, y):
        xi, xf = self._floor(x)
        yi, yf = self._floor(y)
        V = self._vals if _is_arr(xi) else self.vals
        u, v = _fade(xf), _fade(yf)
        a = V[self._h(xi, yi)]
        b = V[self._h(xi + 1, yi)]
        c = V[self._h(xi, yi + 1)]
        d = V[self._h(xi + 1, yi + 1)]
        return self._lerp(self._lerp(a, b, u), self._lerp(c, d, u), v)

    def value3(self, x, y, z):
        xi, xf = self._floor(x)
        yi, yf = self._floor(y)
        zi, zf = self._floor(z)
        V = self._vals if _is_arr(xi) else self.vals
        u, v, w = _fade(xf), _fade(yf), _fade(zf)
        L = self._lerp
        c = [[[V[self._h(xi + i, yi + j, zi + k)] for k in (0, 1)] for j in (0, 1)] for i in (0, 1)]
        x0 = L(L(c[0][0][0], c[1][0][0], u), L(c[0][1][0], c[1][1][0], u), v)
        x1 = L(L(c[0][0][1], c[1][0][1], u), L(c[0][1][1], c[1][1][1], u), v)
        return L(x0, x1, w)

    # -------------------------------------------------- gradient (Perlin) noise

    def _grad3(self, h, x, y, z):
        if _is_arr(h):
            g = self._g3[h & 15]
            return g[..., 0] * x + g[..., 1] * y + g[..., 2] * z
        g = _G3[h & 15]
        return g[0] * x + g[1] * y + g[2] * z

    def _grad2(self, h, x, y):
        if _is_arr(h):
            g = self._g2[h & 7]
            return g[..., 0] * x + g[..., 1] * y
        g = _G2[h & 7]
        return g[0] * x + g[1] * y

    def perlin2(self, x, y):
        xi, xf = self._floor(x)
        yi, yf = self._floor(y)
        u, v = _fade(xf), _fade(yf)
        L = self._lerp
        n00 = self._grad2(self._h(xi, yi), xf, yf)
        n10 = self._grad2(self._h(xi + 1, yi), xf - 1, yf)
        n01 = self._grad2(self._h(xi, yi + 1), xf, yf - 1)
        n11 = self._grad2(self._h(xi + 1, yi + 1), xf - 1, yf - 1)
        return L(L(n00, n10, u), L(n01, n11, u), v) * 1.41

    def perlin3(self, x, y, z):
        xi, xf = self._floor(x)
        yi, yf = self._floor(y)
        zi, zf = self._floor(z)
        u, v, w = _fade(xf), _fade(yf), _fade(zf)
        L = self._lerp
        g = lambda i, j, k: self._grad3(self._h(xi + i, yi + j, zi + k), xf - i, yf - j, zf - k)  # noqa: E731
        x0 = L(L(g(0, 0, 0), g(1, 0, 0), u), L(g(0, 1, 0), g(1, 1, 0), u), v)
        x1 = L(L(g(0, 0, 1), g(1, 0, 1), u), L(g(0, 1, 1), g(1, 1, 1), u), v)
        return L(x0, x1, w)

    # -------------------------------------------------- simplex (2D, floats)

    def simplex2(self, x, y):
        if _is_arr(x):
            return self._np.vectorize(self.simplex2, otypes=[float])(x, y)
        F2, G2 = 0.5 * (math.sqrt(3) - 1), (3 - math.sqrt(3)) / 6
        s = (x + y) * F2
        i, j = math.floor(x + s), math.floor(y + s)
        t = (i + j) * G2
        x0, y0 = x - (i - t), y - (j - t)
        i1, j1 = (1, 0) if x0 > y0 else (0, 1)
        corners = ((x0, y0, 0, 0), (x0 - i1 + G2, y0 - j1 + G2, i1, j1),
                   (x0 - 1 + 2 * G2, y0 - 1 + 2 * G2, 1, 1))
        n = 0.0
        for cx, cy, di, dj in corners:
            tt = 0.5 - cx * cx - cy * cy
            if tt > 0:
                tt *= tt
                n += tt * tt * self._grad2(self._h(i + di, j + dj), cx, cy)
        return 99.0 * n  # unit gradients (not the usual length-sqrt2 ones): 70 * sqrt(2)

    # -------------------------------------------------- fractal sums

    def fbm2(self, x, y, octaves=4, lacunarity=2.0, gain=0.5, kind="perlin"):
        f = {"perlin": self.perlin2, "value": self.value2, "simplex": self.simplex2}[kind]
        amp, tot, norm = 1.0, 0.0, 0.0
        for o in range(octaves):
            s = lacunarity ** o
            tot = tot + amp * f(x * s + 17.3 * o, y * s - 9.1 * o)
            norm += amp
            amp *= gain
        return tot / norm

    def fbm3(self, x, y, z, octaves=4, lacunarity=2.0, gain=0.5, kind="perlin"):
        f = {"perlin": self.perlin3, "value": self.value3}[kind]
        amp, tot, norm = 1.0, 0.0, 0.0
        for o in range(octaves):
            s = lacunarity ** o
            tot = tot + amp * f(x * s + 17.3 * o, y * s - 9.1 * o, z * s + 5.7 * o)
            norm += amp
            amp *= gain
        return tot / norm

    def ridged2(self, x, y, octaves=4, lacunarity=2.0, gain=0.5):
        amp, tot, norm = 1.0, 0.0, 0.0
        for o in range(octaves):
            s = lacunarity ** o
            n = self.perlin2(x * s + 31.7 * o, y * s - 3.3 * o)
            tot = tot + amp * (1.0 - abs(n))
            norm += amp
            amp *= gain
        return tot / norm
