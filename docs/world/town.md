# World: Beagleton, the town

A small Western mountain town that Hermes builds, one building at a time, in its own world:
`http://192.168.0.13:8770/?world=beagleton`.

Part of [the world docs](../world.md).

**Only the local model makes the assets.** The plan says what goes where and how big it may be. It
holds no shapes, and nobody adds hand-made or cloud-made buildings, not even as filler. Streets, lot
pads and the [valley](scenes.md) are ground, drawn by the client.

## Ask for a building

In Telegram: "build the bank in Beagleton", or "build the next lot in the town". Hermes then

1. calls `town_lots`: style, colours, empty lots in building order, how big each may be;
2. calls `draw_object(lot="bank", ...)`. The tool places it on the lot, turns its front to the street,
   gives it the town's colours and checks that it fits.

```mermaid
flowchart LR
  plan["Plan in the town's<br/>world document"] --> lots["town_lots"]
  lots --> hermes["Hermes draws<br/>one building"]
  hermes --> draw["draw_object, lot"]
  draw -->|"wrong size: pass this scale"| hermes
  draw -->|fits| world["Beagleton"]
```

Without `lot`, a build goes to the [world the user picks](worlds.md#hermes-and-the-worlds). A loose thing in
Beagleton (a wagon, a tree) keeps off the lots.

- **Names.** A building is called `beagleton_<lot>`. `get_asset`, `remove_asset` and `restore_asset` find
  such names in the town by themselves. A removed or shot building frees its lot.
- **Size.** A building over the lot's size, or under half of it, is never placed. The answer names the
  `scale` that fits.
- **Looks.** The [reads-as check](objects.md#object-mode-reads-as-check) runs, but on a lot "house",
  "cottage", "barn" and "shed" are accepted for any building.

## The plan

[`examples/worlds/beagleton.json`](../../stacks/world/examples/worlds/beagleton.json) is the starting
document. The live one is `data/worlds/beagleton/world.json`; edit its `town` there and open clients
follow. A lot can be changed until something stands on it; after that, rebuild the building.

| `town` field | What |
|---|---|
| `style` | one sentence the agent reads before every building |
| `palette` | colour names for every building; they win over the agent's own |
| `streets` | `{name, from: [x, z], to: [x, z], width}` |
| `lots` | `{id, what, subject, at: [x, z], size: [frontage, depth, height], facing}`, in building order. `facing` is `north` (-z, the big peak), `south`, `east` or `west`. `subject` is what the reads-as check looks for |

`npm test` checks that the example's lots stay on the flat floor and clear of the streets, the landmarks
and each other.

`WORLDSMITH_TOWN` (default `beagleton`) names the town's world for worldsmith; empty turns lots off.
