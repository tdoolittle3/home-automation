"""Figure-8 Klein bottle as a raw `mesh` (docs/world.md "Spec v2").

Regenerates examples/klein.json with the code-mode library
(worldgen/surfaces.py klein(): any parametric surface f(u, v) sampled on a
grid becomes vertices + quad faces; per-vertex rainbow along u). Run from a
repo checkout.

    python klein.py [out.json]
"""
import json
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)),
                                *[".."] * 3, "hermes", "skills", "homelab", "world-builder", "scripts"))
from worldgen import surfaces  # noqa: E402

spec = surfaces.surface_spec("klein_bottle", "klein", at=[32, -28])

out = json.dumps(spec, separators=(",", ":")) + "\n"
if len(sys.argv) > 1:
    with open(sys.argv[1], "w", newline="\n") as f:
        f.write(out)
else:
    sys.stdout.write(out)
