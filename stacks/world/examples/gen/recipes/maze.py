"""Mazes as an `extrude` ASCII grid: one part, the server merges runs of wall
into a few hundred boxes (each its own collider, so you can walk it).

    from recipes import maze
    from worldgen import spec as S
    S.write(maze.maze_spec("eval_maze", cols=12, rows=12, near="lookout", offset=[0, 0, 14]))

Grid: (2*cols+1) x (2*rows+1) characters, '#' wall, 'o' pillar where walls
meet (taller, another colour), ' ' corridor. Entrance on the front (+Z)
edge, exit on the back. Up to 63 x 63 cells (the grid caps at 128).

    python3 maze.py [name] --cols 12 --rows 12 --algo prim --near plaza
"""

if __name__ == "__main__" and not __package__:
    import os
    import sys
    sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import recipes  # noqa: E402,F401  puts the toolkit (the skill's worldgen) on sys.path

import random

from worldgen import spec as S

DIRS = ((1, 0), (-1, 0), (0, 1), (0, -1))


def maze_grid(cols=15, rows=None, seed=7, algo="backtracker", pillars=True, openings=True):
    """List of strings. algo: 'backtracker' (long winding corridors) or
    'prim' (many short dead ends). Seeded: same arguments, same maze."""
    rows = rows or cols
    if not (1 <= cols <= 63 and 1 <= rows <= 63):
        raise S.SpecError("maze: cols and rows must be 1..63 (the grid caps at 128 characters)")
    rnd = random.Random(seed)
    w, h = 2 * cols + 1, 2 * rows + 1
    g = [["#"] * w for _ in range(h)]
    if pillars:
        for y in range(0, h, 2):
            for x in range(0, w, 2):
                g[y][x] = "o"

    def carve(a, b):
        (x, y), (nx, ny) = a, b
        g[2 * ny + 1][2 * nx + 1] = " "
        g[y + ny + 1][x + nx + 1] = " "  # the wall between the two cells

    def nbrs(x, y):
        return [(x + dx, y + dy) for dx, dy in DIRS if 0 <= x + dx < cols and 0 <= y + dy < rows]

    g[1][1] = " "
    seen = {(0, 0)}
    if algo == "backtracker":
        stack = [(0, 0)]
        while stack:
            cur = stack[-1]
            nxt = [c for c in nbrs(*cur) if c not in seen]
            if not nxt:
                stack.pop()
                continue
            c = rnd.choice(nxt)
            seen.add(c)
            carve(cur, c)
            stack.append(c)
    elif algo == "prim":
        frontier = [(c, (0, 0)) for c in nbrs(0, 0)]
        while frontier:
            c, frm = frontier.pop(rnd.randrange(len(frontier)))
            if c in seen:
                continue
            seen.add(c)
            carve(frm, c)
            frontier += [(n, c) for n in nbrs(*c) if n not in seen]
    else:
        raise S.SpecError("maze: algo must be 'backtracker' or 'prim'")
    if openings:
        g[h - 1][1] = " "      # entrance: front (+Z) edge, left
        g[0][w - 2] = " "      # exit: back edge, right
    return ["".join(r) for r in g]


def maze_spec(name, cols=15, rows=None, seed=7, algo="backtracker", cell=1.6, height=2.2,
              wall="#3f7d4a", pillar="#2f6338", floor="#cdbf9c", pillar_height=None,
              near=None, at=None, offset=None):
    """A walkable hedge maze on a floor slab. cell = corridor width (m).
    Pillars (where walls meet) are a shade darker and a little taller: a
    contrasting colour reads as a checkerboard from above, not a maze."""
    grid = maze_grid(cols, rows, seed, algo)
    w, d = len(grid[0]) * cell, len(grid) * cell
    ph = pillar_height or round(height * 1.08, 2)
    parts = [
        S.box("floor", [w, 0.1, d], floor),
        S.extrude_grid("walls", grid, cell=cell, height=height,
                       colors={"#": wall, "o": pillar}, heights={"o": ph}, at=[0, 0.1, 0]),
    ]
    return S.asset(name, parts, near=near, at=at, offset=offset, role="building", material="stone")


if __name__ == "__main__":
    a = S.cli("hedge_maze", __doc__, cols=15, rows=0, seed=7, algo="backtracker")  # rows 0 = square
    S.write(maze_spec(a.name, a.cols, a.rows, a.seed, a.algo, **a.place), out=a.out)
