# World: object mode

How Hermes makes recognisable things: drawn as flat outlines, carved into solids.

Part of [the world docs](../world.md).

## Object mode: draw_object

Reopened 2026-12-19 by the owner: Hermes should make recognisable low-poly
THINGS (a cottage, a pet, a vehicle, people, plants, furniture), not only
feelings. The earlier attempts (2026-11-30) failed because the model placed
boxes at 3D coordinates; the fix is a drawing method the model is good at:

- **Draw in 2D, carve in 3D.** Each part is drawn as flat outlines seen
  from the side (`[x, y]`), the front (`[z, y]`) and/or the top (`[x, z]`),
  or a straight range (`length` / `height` / `width`), or a lathe profile.
  `worldgen/objects.py` pushes each outline straight through space and
  intersects them (manifold3d), so a part is the solid all its views agree
  on. `mirror` copies a part across z = 0, `repeat` makes rows.
- **Mechanical feedback, no vision critic.** Errors name the part and the
  fix (outline crosses itself, views miss each other on a shared axis,
  nothing bounds an axis); floating parts (no other part within 3 cm) are
  warnings that hold placing until round 4, as in the formula tools.
- **Same isolation.** The parts travel as a JSON string literal inside a
  fixed script that worldgen-runner runs (`json.loads`, nothing the model
  sends becomes Python). The runner and the Hermes sandbox image pin
  `manifold3d==4.0.0`.
- **Output.** One raw `mesh` part per drawn part (copies merged), flat
  colour, `at: [0, 0, 0]` (without it the client sets every generated part
  on the ground on its own), grounded and centred; the object's +x becomes
  the world's front (+Z). Real size in metres; `scale` 0.1..20.
- **No presets.** The skill's one example is a bench; the test subjects
  and the old banned list stay out of the skill (test_worldgen.py).

Routing: SKILL.md 8.0.0, SOUL.md and the server instructions send a named
thing to `draw_object` and a feeling to the formula tools. Eval case
`world_object` (a tractor, in neither probe set).

### Object mode: reads-as check

`draw_object(..., subject="tractor")` renders its preview from the 3/4,
front and side views (top rarely tells what a thing is) and asks snibbly's
vision-mcp what it looks like: `POST /reads_as` with the contact sheet, its
tile layout and a label list. vision-mcp crops each tile below its label,
embeds the tiles with the CLIP image tower the camera pipeline already uses
(ViT-B-16, CPU), compares their mean with "a low poly 3D model of a <label>"
and returns the softmax ranking (logit scale 100). worldsmith sends the
subject first plus ~55 everyday things (`READS_AS_LABELS`), minus any label
sharing a word with the subject ("farm tractor" drops "tractor").

- The result always shows `reads as: tractor 0.71, truck 0.12, ...`.
- If another label wins, a WARNING (`it reads as "dinosaur" (0.82), not
  "dragon" (0.12) ...`) holds placing like a floating part; round 4 places
  anyway. No subject, or vision-mcp unreachable: a note, never a failure.
- Something over 4 m isn't compared with things that never get that big (a table, a cat): the pictures
  carry no scale, and a general store with a flat porch roof read as "table".
- `WORLDSMITH_READS_AS_URL` (default: the meaning-numbers host with
  `/reads_as`; empty = off), `WORLDSMITH_READS_AS_TIMEOUT_S` (45).

Calibration 2026-12-22 on the 45 probe sheets (both sets, both modes): 43
read as their subject, the 2 dragons read as "dinosaur" (0.82 / 0.68)
(wingless lizard shapes: a real miss). No false alarms; the weakest true
reads were house vs cottage (0.42 / 0.37) and windmill (0.46).

### Probe (2026-12-19, qwen4-35b direct, not via Hermes)

`stacks/hermes/scripts/objects_probe.py` (the skill's Object mode section
as the card; `--mode prims` = the old way, boxes / spheres / cylinders /
cones at 3D centres, as the baseline) and `objects_score.py` (CLIP
ViT-B-16 zero-shot on snibbly's CPU over 3/4, front and side renders,
"a low poly 3D model of a ..." against 37 labels):

| set "basic" (house, cat, fence, tree, person, car) | 2D outlines | primitives |
|---|---|---|
| built | 17/18 | 12/12 (try 3 not run) |
| CLIP top-1 | 17/17 | 10/12 (cat -> dog, car -> truck) |
| mean CLIP p | 0.92 | 0.83 |
| median time / triangles | 173 s / ~212 | 94 s / ~454 |

qwen4-35b with a clear card already makes passable primitive objects; the
outlines win on silhouettes (gables, sloped windscreens, profiles) and
consistency. The basic set saturates CLIP, hence the `--set hard` run.
