"""worldgen -- generator library for the low-poly 3D world (code mode).

Write a short Python script that computes geometry with these helpers and
writes ONE asset spec to /reports/world/gen/<name>.spec.json; then call
mcp_worldsmith_preview_from_file(name) / place_from_file(name). The world
server validates it like any hand-written spec (docs/world.md "Code mode").

    import sys; sys.path.insert(0, "/opt/data/skills/homelab/world-builder/scripts")
    from worldgen import spec, maze
    s = spec.asset("eval_maze", parts=[...], near="lookout", offset=[0, 0, 12])
    spec.write(s)

Modules (each has a __main__ example that writes a spec):
  spec          parts + budgets + write()            (start here)
  maze          mazes as an extrude ASCII grid
  fractals      Menger sponge, Sierpinski, L-system trees / ferns
  surfaces      parametric f(u, v) meshes: torus, Klein, Moebius, seashell,
                wave terrain; gyroid voxels
  curves        Lorenz attractor, torus knots, Lissajous -> tube points
  patterns      spirals, phyllotaxis, galaxy swarms -> instances
  architecture  towers, castle walls, temples, bridges
  blob          organic shapes: smooth signed-distance blobs -> low-poly mesh
  creatures     quadruped / biped / bird / fish templates + presets (cat,
                horse, dog, giraffe, fox) built on blob

Pure Python everywhere; numpy (and scikit-image for blob meshing) make the
heavy modules faster and finer when the sandbox image has them.
"""
