"""Figure-8 Klein bottle as a raw `mesh` (docs/world.md "Spec v2").

The universal target: any parametric surface f(u, v) -> (x, y, z) sampled on
a grid becomes vertices + quad faces. Per-vertex colours run a rainbow
along u. The u seam joins with v flipped (that's the Klein twist), so the
grid keeps a duplicate seam column instead of wrapping indices.

    python klein.py [out.json]
"""
import colorsys
import json
import math
import sys

U, V = 96, 32     # samples around / across: 96 * 32 quads = 6144 triangles
A = 2.2           # size of the big loop
S = 1.4           # overall scale

verts, colors, faces = [], [], []
for i in range(U + 1):            # +1: duplicate seam column (see above)
    u = 2 * math.pi * i / U
    r, g, b = colorsys.hsv_to_rgb(i / U, 0.7, 1.0)
    hexc = "#%02x%02x%02x" % (int(r * 255), int(g * 255), int(b * 255))
    for j in range(V):
        v = 2 * math.pi * j / V
        w = A + math.cos(u / 2) * math.sin(v) - math.sin(u / 2) * math.sin(2 * v)
        x, z = w * math.cos(u), w * math.sin(u)
        y = math.sin(u / 2) * math.sin(v) + math.cos(u / 2) * math.sin(2 * v)
        verts.append([round(x * S, 3), round(y * S, 3), round(z * S, 3)])
        colors.append(hexc)
for i in range(U):
    for j in range(V):
        a, b = i * V + j, i * V + (j + 1) % V
        c, d = (i + 1) * V + (j + 1) % V, (i + 1) * V + j
        faces.append([a, b, c, d])

spec = {
    "name": "klein_bottle",
    "role": "sculpture",
    "placement": {"at": [32, -28]},
    "parts": [
        {"id": "surface", "shape": "mesh", "vertices": verts, "faces": faces, "colors": colors,
         "at": [0, 4.2, 0], "rotation": [20, 0, 10]},
        {"id": "base", "shape": "cylinder", "radius": 1.2, "height": 1.8, "color": "#333842"},
    ],
    "physics": {"body": "static"},
}

out = json.dumps(spec, separators=(",", ":")) + "\n"
if len(sys.argv) > 1:
    with open(sys.argv[1], "w", newline="\n") as f:
        f.write(out)
else:
    sys.stdout.write(out)
