"""Reference recipes: ready-made objects built on the worldgen toolkit.

NOT for the Hermes agent. These used to live in the world-builder skill's
worldgen library (stacks/hermes/skills/homelab/world-builder/scripts/), and
the agent just called them ("build a cat" -> creatures.animal("cat"),
"build a maze" -> maze.maze_spec(...)), which measured nothing of its own
design ability (docs/world.md "Code mode: tools, not templates"). They live
here now, outside everything converge syncs into the agent's skills dir or
its sandbox, and serve only:

  - the showcase examples (../*.py regenerate ../../maze.json, klein.json,
    gyroid.json byte for byte),
  - human reference / bake-off baselines ("what does a hand-tuned cat look
    like next to the agent's?").

Importing this package puts the toolkit (the skill's worldgen) on sys.path,
so `from worldgen import spec` works in every recipe. Run from a repo
checkout.

  maze          recursive backtracker / Prim's -> extrude ASCII grid
  architecture  tower, lighthouse, castle wall, temple, bridge
  creatures     quadruped / biped / bird / fish templates + animal presets,
                snowman (SDF via worldgen.blob)
  fractals      Menger sponge, Sierpinski tetrahedron, named L-systems
                (fern, tree, bush) on the toolkit's lsystem engine
  surfaces      torus, figure-8 Klein bottle, Moebius, seashell, wave
                terrain, gyroid voxels (on geometry.param_mesh)
  curves        Lorenz, torus knot, Lissajous, helix, rose, spiral
  patterns      phyllotaxis, spiral, galaxy swarm
"""

import os
import sys

TOOLKIT = os.path.abspath(os.path.join(os.path.dirname(os.path.abspath(__file__)), *[".."] * 4, "hermes",
                                       "skills", "homelab", "world-builder", "scripts"))
if TOOLKIT not in sys.path:
    sys.path.insert(0, TOOLKIT)
