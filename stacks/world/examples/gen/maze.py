"""15x15 maze as an `extrude` ASCII grid (docs/world.md "Spec v2").

Regenerates examples/maze.json with the code-mode library the Hermes agent
uses (stacks/hermes/skills/homelab/world-builder/scripts/worldgen/maze.py,
recursive backtracker, seeded), so the example and the agent's generator
are the same code. Run from a repo checkout.

    python maze.py [out.json]
"""
import json
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)),
                                *[".."] * 3, "hermes", "skills", "homelab", "world-builder", "scripts"))
from worldgen import maze, spec as S  # noqa: E402

# the shipped example keeps its sandstone pillars
spec = S.r3(maze.maze_spec("hedge_maze", cols=15, seed=7, pillar="#d8c9a3", pillar_height=2.6, at=[45, 10]))

out = json.dumps(spec, indent=1) + "\n"
if len(sys.argv) > 1:
    with open(sys.argv[1], "w", newline="\n") as f:
        f.write(out)
else:
    sys.stdout.write(out)
