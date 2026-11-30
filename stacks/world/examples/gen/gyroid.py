"""Gyroid voxel sculpture as `instances` (docs/world.md "Spec v2").

Regenerates examples/gyroid.json with the reference recipe
(recipes/surfaces.py gyroid(): one small cube wherever
sin x cos y + sin y cos z + sin z cos x = 0 passes inside a sphere,
coloured by height). Run from a repo checkout.

    python gyroid.py [out.json]
"""
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))  # recipes/ (it adds the toolkit)
from recipes import surfaces  # noqa: E402

spec = surfaces.surface_spec("gyroid_cloud", "gyroid", at=[0, -45])

out = json.dumps(spec, separators=(",", ":")) + "\n"
if len(sys.argv) > 1:
    with open(sys.argv[1], "w", newline="\n") as f:
        f.write(out)
else:
    sys.stdout.write(out)
