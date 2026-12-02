"""A library of well-known geometric concepts for the agent to draw from
(docs/world.md "Inspiration"), served by worldsmith's `inspire` tool as a
RANDOM handful per call.

The user's call (2026-12-02): give the model a very big library of technique
hints so it can pick from many known geometric ideas, recall them from
memory and combine them in its own way, with enough randomness that the
pieces don't converge. Each entry is a NAME and one line on how it is built:
no formulas, no code, nothing to paste. The model knows these from
mathematics and graphics and writes the equations itself.

Entries: (name, family, tools, idea). tools: "curves" (draw_curves: paths of
s), "sdf" (build_sdf: fields of p), "both" (curves and sdf), "fractal"
(grow_fractal: a motif + a child rule applied level by level) or "all".
Every idea must be doable in the formula language (closed form, loops of
at most 16 steps).
"""

import random

C, S, B, FR, A = "curves", "sdf", "both", "fractal", "all"

LIBRARY = (
    # ---- closed curves and knots
    ("Lissajous curve", "knots and closed curves", C, "each axis one sine of s with a different whole-number frequency and phase"),
    ("Lissajous knot", "knots and closed curves", C, "a 3D Lissajous curve whose whole-number frequencies make it close without touching itself"),
    ("torus knot (p, q)", "knots and closed curves", B, "wind p times around a ring's axis while circling q times through its hole"),
    ("trefoil knot", "knots and closed curves", B, "the simplest true knot: three lobes passing over and under each other"),
    ("figure-eight knot", "knots and closed curves", C, "a closed loop with four alternating crossings"),
    ("star knot (5, 2)", "knots and closed curves", B, "a torus knot that traces a five-pointed star seen from above"),
    ("Hopf link", "knots and closed curves", B, "two closed loops, each passing once through the other"),
    ("Borromean rings", "knots and closed curves", B, "three loops linked so that removing any one frees the other two"),
    ("Villarceau circles", "knots and closed curves", B, "tilted circles lying on a torus, each pair crossing twice"),
    ("Hopf fibration", "knots and closed curves", C, "families of circles on nested tori, every pair linked exactly once"),
    ("chain of rings", "knots and closed curves", S, "interlocking rings, each turned a quarter turn from the last"),
    # ---- roulettes and plane classics (lift them into 3D with a third wave)
    ("rose curve (rhodonea)", "roulettes and plane classics", C, "radius = cos(k * angle): k or 2k petals"),
    ("hypotrochoid (spirograph)", "roulettes and plane classics", C, "a pen on a circle rolling inside a bigger circle"),
    ("epitrochoid", "roulettes and plane classics", C, "a pen on a circle rolling around the outside of another"),
    ("hypocycloid with k cusps", "roulettes and plane classics", C, "a point on a small circle rolling inside a big one: deltoid, astroid ..."),
    ("cycloid and prolate cycloid", "roulettes and plane classics", C, "a point on a rolling wheel: arches, or loops when the point is outside the rim"),
    ("cardioid and limacon", "roulettes and plane classics", C, "radius = a + b * cos(angle): heart shape, or an inner loop"),
    ("lemniscate", "roulettes and plane classics", C, "a figure-eight (Bernoulli's or Gerono's)"),
    ("butterfly curve", "roulettes and plane classics", C, "Temple Fay's polar curve built from exp(cos), cos(4t) and a slow sin^5 term"),
    ("superformula (Gielis)", "roulettes and plane classics", B, "a radius from powers of |cos(m*angle/4)| and |sin(m*angle/4)|: stars, flowers, rounded polygons"),
    ("Fourier epicycles", "roulettes and plane classics", C, "a sum of circles of different sizes turning at different whole-number speeds"),
    ("harmonograph", "roulettes and plane classics", C, "decaying sines on each axis, like two damped pendulums drawing"),
    ("catenary", "roulettes and plane classics", C, "a hanging chain: cosh between two anchors"),
    # ---- spirals and helices
    ("logarithmic spiral", "spirals and helices", A, "radius grows exponentially with the angle, like a nautilus"),
    ("golden spiral", "spirals and helices", B, "a logarithmic spiral growing by the golden ratio every quarter turn"),
    ("Fermat spiral", "spirals and helices", C, "radius = sqrt(angle): two interleaved arms"),
    ("Archimedean spiral", "spirals and helices", C, "radius grows evenly with the angle"),
    ("conical helix (conchospiral)", "spirals and helices", C, "a helix on a cone whose radius grows exponentially"),
    ("loxodrome", "spirals and helices", C, "a rhumb line spiralling from pole to pole across a sphere at a constant angle"),
    ("Clelia curve", "spirals and helices", C, "on a sphere, longitude = c * latitude"),
    ("Viviani's curve", "spirals and helices", C, "where a sphere meets a cylinder: a figure-eight on the sphere"),
    ("double helix", "spirals and helices", C, "two helices half a turn apart around one axis"),
    ("supercoil", "spirals and helices", C, "a small helix wound along a larger helix"),
    ("toroidal spiral", "spirals and helices", C, "a helix wrapped around a ring"),
    ("spring with changing pitch", "spirals and helices", C, "a helix whose turns bunch up and stretch out along its length"),
    ("phyllotaxis", "spirals and helices", A, "successive elements turned by the golden angle (~137.5 degrees), radius ~ sqrt(index)"),
    ("Fibonacci sphere", "spirals and helices", B, "points or strands spread evenly over a sphere with the golden angle"),
    ("seashell", "spirals and helices", B, "a tube swept along a logarithmic spiral while it grows"),
    # ---- waves and fields of motion
    ("standing wave", "waves and motion", B, "a fixed-node pattern: sin(k * position) * cos(speed * t)"),
    ("travelling wave packet", "waves and motion", C, "a carrier sine inside a moving envelope"),
    ("beats", "waves and motion", B, "two close frequencies added: a slow swelling envelope"),
    ("damped oscillation", "waves and motion", C, "a sine fading under an exponential"),
    ("interference ripples", "waves and motion", B, "circular waves from several centres added together"),
    ("soliton", "waves and motion", C, "a single sech-shaped bump that travels without spreading"),
    ("kelp in a current", "waves and motion", C, "strands anchored at one end, the phase lag growing along the strand"),
    ("fountain arcs", "waves and motion", C, "parabolic arcs from one point at many angles and speeds"),
    ("vortex ring", "waves and motion", B, "flow circulating around a ring-shaped core"),
    ("magnetic dipole field lines", "waves and motion", C, "loops r = k * sin(angle)^2 in planes around an axis"),
    ("strange-attractor look", "waves and motion", C, "the two-lobed butterfly of Lorenz or the folded band of Rossler, drawn as closed-form loops"),
    ("turbulent eddies", "waves and motion", B, "smooth paths with fbm displacement growing along them"),
    ("braid", "waves and motion", C, "strands swapping over and under each other in turn"),
    ("twisted rope", "waves and motion", C, "strands turning around a common centre line, the bundle itself curving"),
    # ---- minimal and classic surfaces
    ("gyroid", "minimal and classic surfaces", S, "the triply periodic surface built from products of sin and cos of x, y, z"),
    ("Schwarz P surface", "minimal and classic surfaces", S, "the triply periodic surface from cos x + cos y + cos z"),
    ("Schwarz D (diamond) surface", "minimal and classic surfaces", S, "the diamond-lattice triply periodic surface"),
    ("Neovius surface", "minimal and classic surfaces", S, "a triply periodic surface with large cubic chambers"),
    ("I-WP and Fischer-Koch surfaces", "minimal and classic surfaces", S, "more triply periodic minimal surfaces, each with its own channel network"),
    ("Lidinoid", "minimal and classic surfaces", S, "a triply periodic minimal surface related to the gyroid, more twisted"),
    ("helicoid", "minimal and classic surfaces", B, "a screw surface: a line turning steadily as it rises"),
    ("catenoid", "minimal and classic surfaces", S, "the waist-shaped minimal surface of a soap film between two rings"),
    ("Enneper surface", "minimal and classic surfaces", B, "a self-crossing saddle minimal surface"),
    ("Mobius strip", "minimal and classic surfaces", B, "a band whose cross-section makes half a turn around the ring"),
    ("Klein bottle", "minimal and classic surfaces", B, "a closed surface with no inside, as a figure-8 immersion"),
    ("Boy's surface", "minimal and classic surfaces", S, "a three-lobed immersion of the projective plane"),
    ("Dini's surface", "minimal and classic surfaces", B, "a twisted pseudosphere spiralling like a shell"),
    ("Dupin cyclide", "minimal and classic surfaces", S, "a torus whose tube thickens and thins around the ring"),
    ("hyperboloid of one sheet", "minimal and classic surfaces", B, "a waisted surface ruled by two families of straight lines"),
    ("spherical harmonics", "minimal and classic surfaces", B, "a sphere's radius modulated by Y(l, m) lobes"),
    ("superquadric", "minimal and classic surfaces", S, "|x|^n + |y|^n + |z|^n: from star to sphere to rounded cube as n changes"),
    # ---- fractals and folds
    ("Menger sponge", "fractals and folds", S, "a cube with cross-shaped holes, repeated at a third of the scale"),
    ("Sierpinski tetrahedron", "fractals and folds", S, "fold space towards four corners again and again, halving each time"),
    ("Mandelbulb", "fractals and folds", S, "the power-8 3D fractal, iterated a handful of times"),
    ("Mandelbox", "fractals and folds", S, "a box fold then a sphere fold, scaled, repeated"),
    ("kaleidoscopic IFS", "fractals and folds", S, "abs() and mirror folds, plus scale and rotation, iterated"),
    ("Apollonian packing", "fractals and folds", S, "spheres inside spheres by repeated inversion"),
    ("fractal branching", "fractals and folds", S, "repeated fold, scale and turn so each branch splits into smaller ones"),
    ("ridged multifractal", "fractals and folds", S, "1 - |noise| layered at growing frequencies: sharp crests and valleys"),
    ("quasicrystal", "fractals and folds", S, "five plane waves 72 degrees apart added: order that never repeats"),
    # ---- space operations (combine with anything)
    ("domain repetition", "space operations", S, "fract or mod of the position repeats one cell, limited to a region"),
    ("polar repetition", "space operations", B, "fold the angle so one sector repeats n times around an axis"),
    ("mirror symmetry", "space operations", B, "abs() of a coordinate mirrors everything across a plane"),
    ("n-fold rotational symmetry", "space operations", A, "the same idea turned 2*pi/n apart, n times"),
    ("twist", "space operations", A, "turn the cross-section by an angle that grows along an axis"),
    ("bend", "space operations", A, "turn by an angle that grows across the form, curling it"),
    ("domain warping", "space operations", B, "evaluate at position + fbm(position): organic, flowing distortion"),
    ("shell (onion)", "space operations", S, "abs(field) - thickness: a solid becomes a thin membrane, layers nest"),
    ("soft envelope", "space operations", S, "intersect an endless pattern with a smooth blob so the form has edges"),
    ("smooth blending", "space operations", S, "smin / smax melt fields into each other instead of hard joins"),
    ("cut-away", "space operations", S, "subtract a half-space or slab to open a form and show its inside"),
    ("golden ratio proportions", "space operations", A, "sizes, spacings or counts in ratios of 1.618"),
    ("Fibonacci counts", "space operations", A, "3, 5, 8, 13 strands, petals or repeats"),
    # ---- cellular, lattice and natural patterns
    ("Voronoi foam", "cells and lattices", S, "distance to the nearest of jittered points in neighbouring cells: bubbles, cells"),
    ("Truchet tiles", "cells and lattices", S, "each cell holds a randomly turned piece so tubes join into endless paths"),
    ("honeycomb", "cells and lattices", S, "hexagonal repetition of cells with thin walls"),
    ("octet truss", "cells and lattices", S, "struts along the edges of a repeated cell"),
    ("geodesic symmetry", "cells and lattices", S, "icosahedral folds: a sphere covered by near-equal triangles"),
    ("crystal facets", "cells and lattices", S, "the max of many planes: a faceted gem, planes turned at random"),
    ("Chladni pattern", "cells and lattices", S, "nodal lines of sin(m x) sin(n y) - sin(n x) sin(m y), raised into walls"),
    ("reaction-diffusion look", "cells and lattices", S, "labyrinth bands from a thresholded sum of sines, warped by noise"),
    ("coral growth", "cells and lattices", S, "a porous field shell-thinned and warped, denser towards its base"),
    ("erosion", "cells and lattices", S, "subtract a repeated, warped pattern of holes from a solid"),
    # ---- self-similar rules (grow_fractal: motif + child(k, p))
    ("Koch curve", "self-similar rules", FR, "each segment becomes four at a third of the size, the middle two raised into a peak"),
    ("Koch snowflake", "self-similar rules", FR, "Koch curves on the sides of a triangle, or copies turned 120 degrees apart"),
    ("Cesaro fractal", "self-similar rules", FR, "a Koch rule with a sharper, narrower peak"),
    ("Sierpinski triangle", "self-similar rules", FR, "three half-size copies at the corners of a triangle"),
    ("Sierpinski tetrahedron rule", "self-similar rules", FR, "four half-size copies at the corners of a tetrahedron"),
    ("Vicsek fractal", "self-similar rules", FR, "five third-size copies in a plus shape"),
    ("Cantor dust", "self-similar rules", FR, "copies at the ends at a third of the size, leaving gaps between"),
    ("T-square", "self-similar rules", FR, "four half-size copies at the corners of a square"),
    ("Levy C curve", "self-similar rules", FR, "two copies scaled by 1/sqrt(2), turned +45 and -45 degrees"),
    ("Heighway dragon", "self-similar rules", FR, "two copies scaled by 1/sqrt(2), turned 45 and 135 degrees, folding like paper"),
    ("Hilbert curve rule", "self-similar rules", FR, "four half-size copies turned so their ends join into one path"),
    ("Peano curve rule", "self-similar rules", FR, "nine third-size copies snaking back and forth"),
    ("Gosper flowsnake", "self-similar rules", FR, "seven copies on a hexagonal grid, scaled by 1/sqrt(7) and slightly turned"),
    ("Minkowski sausage", "self-similar rules", FR, "eight quarter-size copies along a square wave"),
    ("pentaflake and hexaflake", "self-similar rules", FR, "n copies around a centre plus one in the middle, scaled to just touch"),
    ("H-tree", "self-similar rules", FR, "each piece spawns two half-length copies at right angles at its ends"),
    ("binary canopy", "self-similar rules", FR, "two copies at the tip, each turned outward and shrunk by about 0.7"),
    ("three-way branching", "self-similar rules", FR, "three copies around the tip, turned out of line and shrunk"),
    ("Pythagoras tree", "self-similar rules", FR, "two copies on a right angle at the top, scaled by cos and sin of that angle"),
    ("frond rule", "self-similar rules", FR, "one big copy slightly turned and shrunk, smaller ones off both sides"),
    ("spiral of chambers", "self-similar rules", FR, "one copy per level, turned a little and shrunk a little: a growing spiral"),
    ("frost dendrite", "self-similar rules", FR, "a main arm with side copies at 60 degrees, shrinking along the arm"),
    ("crystal growth", "self-similar rules", FR, "six copies along +-x, +-y, +-z, each a third of the size"),
    ("rosette of rings", "self-similar rules", FR, "a circle motif; children are smaller circles spaced around it"),
    ("breathing self-similarity", "self-similar rules", FR, "the child's scale or turn swings slowly with t, so every level pulses"),
)

FAMILIES = sorted({f for _, f, _, _ in LIBRARY})


TOOL_TAGS = {"draw_curves": ("curves", "both", "all"), "build_sdf": ("sdf", "both", "all"),
             "grow_fractal": ("fractal", "all")}


def for_tool(tool):
    tags = TOOL_TAGS.get(tool, TOOL_TAGS["draw_curves"])
    return [e for e in LIBRARY if e[2] in tags]


def draw(tool="draw_curves", count=6, rng=None):
    """`count` random entries usable with `tool`, at most one per family
    until every family is used once."""
    rng = rng or random.SystemRandom()
    pool = for_tool(tool)
    rng.shuffle(pool)
    out, seen = [], set()
    for e in pool:
        if e[1] not in seen:
            out.append(e)
            seen.add(e[1])
        if len(out) == count:
            return out
    rest = [e for e in pool if e not in out]
    return out + rest[:count - len(out)]


def text(entries, tool):
    lines = [f"- {name}: {idea}" for name, _, _, idea in entries]
    return ("ideas drawn at random from a library of known geometry (call again for others):\n"
            + "\n".join(lines)
            + "\nThese are classics you know: recall their equations yourself. Combine 1 to 3 of them with your "
            "MEANING (or ignore them), in your own way, never a plain textbook copy; then write the code for "
            f"{tool}.")
