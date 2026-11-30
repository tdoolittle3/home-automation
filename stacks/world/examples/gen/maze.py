"""15x15 maze as an `extrude` ASCII grid (docs/world.md "Spec v2").

Regenerates examples/maze.json with the reference recipe recipes/maze.py
(recursive backtracker, seeded) on the worldgen toolkit. The recipe is NOT
available to the Hermes agent (docs/world.md "Code mode: tools, not
templates"): a maze is one of its benchmark prompts. Run from a repo
checkout.

    python maze.py [out.json]
"""
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))  # recipes/ (it adds the toolkit)
from recipes import maze  # noqa: E402
from worldgen import spec as S  # noqa: E402

# the shipped example keeps its sandstone pillars
spec = S.r3(maze.maze_spec("hedge_maze", cols=15, seed=7, pillar="#d8c9a3", pillar_height=2.6, at=[45, 10]))

out = json.dumps(spec, indent=1) + "\n"
if len(sys.argv) > 1:
    with open(sys.argv[1], "w", newline="\n") as f:
        f.write(out)
else:
    sys.stdout.write(out)
