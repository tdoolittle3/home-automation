"""15x15 maze as an `extrude` ASCII grid (docs/world.md "Spec v2").

A prototype of what code mode generates: plain Python, no dependencies,
prints (or writes) one asset spec. The grid is (2n+1) x (2n+1) characters:
"#" walls, "o" corner pillars (taller, another colour), " " corridors.
The server turns runs of the same character into a few hundred merged boxes.

    python maze.py [out.json]
"""
import json
import random
import sys


def maze(n=15, seed=7):
    rnd = random.Random(seed)  # seeded: the same maze every run
    w = 2 * n + 1
    g = [["#"] * w for _ in range(w)]
    for y in range(0, w, 2):  # pillars where walls meet
        for x in range(0, w, 2):
            g[y][x] = "o"
    seen = {(0, 0)}
    stack = [(0, 0)]
    g[1][1] = " "
    while stack:  # recursive backtracker
        x, y = stack[-1]
        nxt = [(x + dx, y + dy) for dx, dy in ((1, 0), (-1, 0), (0, 1), (0, -1))
               if 0 <= x + dx < n and 0 <= y + dy < n and (x + dx, y + dy) not in seen]
        if not nxt:
            stack.pop()
            continue
        nx, ny = rnd.choice(nxt)
        seen.add((nx, ny))
        g[2 * ny + 1][2 * nx + 1] = " "
        g[y + ny + 1][x + nx + 1] = " "  # knock out the wall between
        stack.append((nx, ny))
    g[w - 1][1] = " "      # entrance: front (+Z) edge, left
    g[0][w - 2] = " "      # exit: back edge, right
    return ["".join(r) for r in g]


spec = {
    "name": "hedge_maze",
    "role": "building",
    "placement": {"at": [45, 10]},
    "parts": [
        {"id": "floor", "shape": "box", "size": [49.6, 0.1, 49.6], "color": "#cdbf9c"},
        {"id": "walls", "shape": "extrude", "grid": maze(), "cell": 1.6, "height": 2.2,
         "colors": {"#": "#3f7d4a", "o": "#d8c9a3"}, "heights": {"o": 2.6}, "at": [0, 0.1, 0]},
    ],
    "physics": {"body": "static", "material": "stone"},
}

out = json.dumps(spec, indent=1) + "\n"
if len(sys.argv) > 1:
    with open(sys.argv[1], "w", newline="\n") as f:
        f.write(out)
else:
    sys.stdout.write(out)
