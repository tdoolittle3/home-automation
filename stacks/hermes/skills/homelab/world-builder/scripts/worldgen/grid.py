"""2D grids for anything laid out in cells (floor plans, walls, terraces,
tile patterns, voxel layers): YOUR algorithm fills a Grid, the Grid turns
into an `extrude` ASCII-grid part (runs of wall merge into a few boxes,
each its own collider) or into instance positions.

    from worldgen import grid as GR, spec as S
    g = GR.Grid(20, 12, fill=" ")          # 20 columns (x) by 12 rows (z, back -> front)
    g.rect(0, 0, 20, 12, "#", filled=False) # your algorithm sets cells...
    g.line((3, 2), (15, 9), "o")
    part = g.extrude("walls", cell=1.0, height=2.0, colors={"#": "#8d8d8d", "o": "#c0392b"},
                     heights={"o": 2.6})
    S.write(S.asset("my_layout", [part], near="plaza"))

Grid(w, h, fill)                cells[z][x]; row 0 = back (-Z), last row = front (+Z)
  .get(x, z) .set(x, z, v) .inside(x, z)
  .rect(x0, z0, w, h, v, filled) .line(a, b, v) .disc(cx, cz, r, v)
  .neighbours(x, z, diagonal=False)   in-bounds neighbour cells
  .flood(start, passable)             set of cells reachable from start
  .regions(passable)                  connected groups of passable cells
  .count(v) .find(v)                  how many / where
  .to_ascii(mapping) / Grid.from_ascii(lines)
  .extrude(pid, cell, height, colors, heights)   -> an extrude part (max 128x128)
  .positions(v, cell, y)              [x, y, z] centres of cells == v (for instances)
"""

if __name__ == "__main__" and not __package__:
    import os
    import sys
    sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from worldgen import spec as S

N4 = ((1, 0), (-1, 0), (0, 1), (0, -1))
N8 = N4 + ((1, 1), (1, -1), (-1, 1), (-1, -1))


class Grid:
    def __init__(self, w, h, fill=" "):
        if not (1 <= w <= S.LIMITS["grid"] and 1 <= h <= S.LIMITS["grid"]):
            raise S.SpecError(f"grid {w}x{h}: each side must be 1..{S.LIMITS['grid']} cells")
        self.w, self.h = w, h
        self.cells = [[fill] * w for _ in range(h)]

    @classmethod
    def from_ascii(cls, lines):
        g = cls(max(len(r) for r in lines), len(lines))
        for z, row in enumerate(lines):
            for x, ch in enumerate(row):
                g.cells[z][x] = ch
        return g

    def inside(self, x, z):
        return 0 <= x < self.w and 0 <= z < self.h

    def get(self, x, z, default=None):
        return self.cells[z][x] if self.inside(x, z) else default

    def set(self, x, z, v):
        if self.inside(x, z):
            self.cells[z][x] = v

    def rect(self, x0, z0, w, h, v, filled=True):
        for z in range(z0, z0 + h):
            for x in range(x0, x0 + w):
                if filled or x in (x0, x0 + w - 1) or z in (z0, z0 + h - 1):
                    self.set(x, z, v)

    def line(self, a, b, v):
        """Bresenham line of cells from a = (x, z) to b."""
        (x0, z0), (x1, z1) = a, b
        dx, dz = abs(x1 - x0), -abs(z1 - z0)
        sx, sz = (1 if x0 < x1 else -1), (1 if z0 < z1 else -1)
        err = dx + dz
        while True:
            self.set(x0, z0, v)
            if (x0, z0) == (x1, z1):
                break
            e2 = 2 * err
            if e2 >= dz:
                err += dz
                x0 += sx
            if e2 <= dx:
                err += dx
                z0 += sz

    def disc(self, cx, cz, r, v):
        for z in range(int(cz - r), int(cz + r) + 1):
            for x in range(int(cx - r), int(cx + r) + 1):
                if (x - cx) ** 2 + (z - cz) ** 2 <= r * r:
                    self.set(x, z, v)

    def neighbours(self, x, z, diagonal=False):
        return [(x + dx, z + dz) for dx, dz in (N8 if diagonal else N4) if self.inside(x + dx, z + dz)]

    def flood(self, start, passable=" "):
        """Cells reachable from start through cells whose value is in
        `passable` (a string of characters or a set), 4-connected."""
        ok = set(passable)
        if self.get(*start) not in ok:
            return set()
        seen, todo = {tuple(start)}, [tuple(start)]
        while todo:
            x, z = todo.pop()
            for n in self.neighbours(x, z):
                if n not in seen and self.cells[n[1]][n[0]] in ok:
                    seen.add(n)
                    todo.append(n)
        return seen

    def regions(self, passable=" "):
        """Connected groups of passable cells, largest first."""
        ok, seen, out = set(passable), set(), []
        for z in range(self.h):
            for x in range(self.w):
                if (x, z) not in seen and self.cells[z][x] in ok:
                    r = self.flood((x, z), passable)
                    seen |= r
                    out.append(r)
        return sorted(out, key=len, reverse=True)

    def count(self, v):
        return sum(row.count(v) for row in self.cells)

    def find(self, v):
        return [(x, z) for z in range(self.h) for x in range(self.w) if self.cells[z][x] == v]

    def to_ascii(self, mapping=None):
        """List of strings; mapping = {cell value: one character} for grids
        that hold numbers or other values."""
        m = mapping or {}
        return ["".join(str(m.get(c, c))[:1] or " " for c in row) for row in self.cells]

    def extrude(self, pid, cell=1.0, height=2.0, colors=None, heights=None, solid="#", color=None, **kw):
        """An `extrude` part from this grid: every character that is a key of
        colors / heights (or `solid` when neither is given) is a wall cell;
        anything else is open. Centred on the part origin."""
        rows = self.to_ascii()
        if not colors and not heights:
            keep = set(solid)
            rows = ["".join(c if c in keep else " " for c in r) for r in rows]
        return S.extrude_grid(pid, rows, cell=cell, height=height, colors=colors, heights=heights, color=color, **kw)

    def positions(self, v, cell=1.0, y=0.0):
        """[x, y, z] centres (metres, grid centred on the origin) of the cells
        holding v: for instances() of anything that isn't a wall box."""
        return [[(x - (self.w - 1) / 2) * cell, y, (z - (self.h - 1) / 2) * cell] for x, z in self.find(v)]
