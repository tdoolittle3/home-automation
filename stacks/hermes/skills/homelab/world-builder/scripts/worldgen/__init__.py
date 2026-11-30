"""worldgen -- a TOOLKIT for the low-poly 3D world's code mode.

There are no ready-made objects in here, on purpose: no presets, no
buildings, no named shapes or famous surfaces. You (the agent) study the
subject, decide its pieces and proportions, and write the geometry; these
modules do the maths and bookkeeping (sampling, meshing, budgets,
transforms, colours). Write a short Python script that builds ONE asset
spec and ends with spec.write(...), and pass the whole script to
mcp__worldsmith__build_from_code(name, code, intent, brief): worldsmith runs
it, and the world server validates the spec like any hand-written one.

    import sys; sys.path.insert(0, "/opt/data/skills/homelab/world-builder/scripts")
    from worldgen import spec as S, geometry as G, blob as B
    parts = [...]                     # your pieces
    S.write(S.asset("my_name", parts, near="plaza", offset=[6, 0, 0]))

Modules (each docstring lists its functions):
  spec      part constructors, asset(), write() + budget checks, colours,
            rotations (align_y, frame, segment)            (start here)
  geometry  your f(u, v) surfaces, f(t) curves, arrays -> mesh / tube /
            lathe / extrude parts; translate/rotate/scale/mirror/merge;
            ring / grid / scatter positions
  blob      SDF modelling: sphere ellipsoid capsule box cylinder cone torus
            + custom fields, smooth union / cut / intersect -> one low-poly
            mesh with per-piece colours and invisible colliders
  lsystem   rewriter + 3D turtle for YOUR axiom and rules
  noise     seeded value / perlin / simplex noise, fbm, ridged
  grid      2D cell grids your algorithm fills -> extrude part / positions
  color     palettes from hue maths, gradients, shading

Pure Python everywhere; numpy (and scikit-image for blob meshing) make the
heavy parts faster and finer when the sandbox image has them.
"""

# Short names, so `from worldgen import *` gives exactly what the examples
# use (S.asset / S.write, G., B., ...) plus bare asset() / write(). The live
# agent kept writing `from worldgen import *` and then calling S.write or
# write(), which failed with NameError round after round (2026-11-29 diag).
from . import blob, color, geometry, grid, lsystem, noise, spec  # noqa: E402

S, G, B, L, N, GR, C = spec, geometry, blob, lsystem, noise, grid, color
asset, write = spec.asset, spec.write

__all__ = ["spec", "geometry", "blob", "lsystem", "noise", "grid", "color",
           "S", "G", "B", "L", "N", "GR", "C", "asset", "write"]
