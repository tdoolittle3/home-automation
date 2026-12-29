# World: scenes

The surroundings of a world: sky, light, ground and terrain. Assets stand in a scene; they are not
part of it.

Part of [the world docs](../world.md).

## Pick one

Add a top-level `scene` to the world document. Open clients switch live.

```json
{ "name": "mountain_town", "scene": { "preset": "mountain_valley" }, "landmarks": {}, "assets": [] }
```

| Preset | What it is |
|---|---|
| `meadow` (default, or no `scene`) | flat ground, twilight sky with aurora |
| `mountain_valley` | early winter in a Colorado box canyon: flat valley floor, snowy peaks, pines, two ski runs, clear daylight |

An unknown preset loads the meadow and shows the problem in the HUD.

[`examples/worlds/mountain_town.json`](../../stacks/world/examples/worlds/mountain_town.json) is an
empty world to start the town from: a spawn that looks up the valley at the main peak, a town
square and a pond.

## The mountain valley

- **Build on the floor.** It is exactly flat at y = 0: a rounded rectangle, x from -45 to 45 and
  z from -75 to 75, with 30 m corners. Assets always stand on y = 0, so one placed on a slope is
  buried in it. Nothing checks this yet.
- **Slopes are solid.** You can walk up the gentle ones; above 50 degrees you slide.
- **The pines and ski runs are scenery.** They have no colliders, can't be shot and are not assets.
- **Cost:** about 10k terrain triangles, plus one instanced draw of pines (at most 1100, 600 on
  phones). They don't count toward the [world budgets](spec.md#budgets).

## Where the code is

| File | What |
|---|---|
| `public/terrain.js` | preset names, the height function, the terrain grid, where pines and runs go. No three.js, so Node can use it |
| `public/valley.js` | draws the valley: sky, facets, pines |
| `public/ambience.js` | draws the meadow; `setScene` switches between them |
| `public/main.js` | `applyScene`: swaps the scene and its slope collider |

The preview renderer ignores scenes and keeps its grey studio.
