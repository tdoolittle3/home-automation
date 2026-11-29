"""Gyroid voxel sculpture as `instances` (docs/world.md "Spec v2").

Samples the gyroid  sin x cos y + sin y cos z + sin z cos x = 0  on a grid
inside a sphere and puts one small cube wherever the surface passes,
coloured by height. One part, one draw call, a few thousand copies; the
server stores the item list as a blob.

    python gyroid.py [out.json]
"""
import colorsys
import json
import math
import sys

N = 26            # cells per side
CELL = 0.4        # metres
R = N / 2         # sphere radius, in cells
items = []
for i in range(N):
    for j in range(N):
        for k in range(N):
            cx, cy, cz = i - N / 2 + 0.5, j - N / 2 + 0.5, k - N / 2 + 0.5
            if cx * cx + cy * cy + cz * cz > R * R:
                continue
            s = 2 * math.pi / 13  # one gyroid period per 13 cells
            x, y, z = cx * s, cy * s, cz * s
            g = math.sin(x) * math.cos(y) + math.sin(y) * math.cos(z) + math.sin(z) * math.cos(x)
            if abs(g) > 0.3:
                continue
            r, gg, b = colorsys.hsv_to_rgb((j / N) * 0.8, 0.75, 0.95)
            items.append({
                "at": [round(cx * CELL, 3), round((cy + N / 2) * CELL, 3), round(cz * CELL, 3)],
                "color": "#%02x%02x%02x" % (int(r * 255), int(gg * 255), int(b * 255)),
            })

spec = {
    "name": "gyroid_cloud",
    "role": "sculpture",
    "placement": {"at": [0, -45]},
    "parts": [
        {"id": "voxels", "shape": "instances", "of": {"shape": "box", "size": [0.36, 0.36, 0.36]},
         "items": items, "at": [0, 0.3, 0]},
        {"id": "plinth", "shape": "cylinder", "radius": 2.8, "height": 0.3, "color": "#555b66"},
    ],
    "physics": {"body": "static"},
}

out = json.dumps(spec, separators=(",", ":")) + "\n"
if len(sys.argv) > 1:
    with open(sys.argv[1], "w", newline="\n") as f:
        f.write(out)
else:
    sys.stdout.write(out)
