# World: Beagleton, the town

A small Western mountain town that Hermes grows on its own, in its own world:
`http://192.168.0.13:8770/?world=beagleton`.

Part of [the world docs](../world.md).

**Hermes decides everything that stands here.** It knows the spirit of the town, not a list of buildings.
Only the local model makes assets: nobody adds hand-made or cloud-made ones, not even as filler or as
examples. Streets, plot marks and the [valley](scenes.md) are ground, drawn by the client.

## How it builds

Say "add something to the town". Hermes calls `town_plan`, decides what the town needs, and draws it with
`draw_object`.

```mermaid
flowchart LR
  doc["Spirit, colours, limits<br/>in the world document"] --> plan["town_plan"]
  world["What stands there"] --> plan
  plan --> hermes["Hermes decides<br/>and draws"]
  hermes --> check["draw_object: size,<br/>place, looks"]
  check -->|"too big: pass this scale"| hermes
  check -->|fits| world
```

- **Plots are an offer.** With `lot="main_w3"` a build gets that plot's place and faces the street. Local
  models are weak at layout, so this part is worked out for them. A plot says where it is, never what for.
- **Anything else goes anywhere on the valley floor:** `world="Beagleton"` with `near` / `offset`, or
  neither for a free spot. Free spots keep off the plots, and off the streets for anything over 4 m.
- **A plot is taken** while something stands on it. Building again under the same name replaces it.

## Limits

| Limit | What happens |
|---|---|
| Size: the plot's, or `max_size` elsewhere | never placed; the answer names the `scale` that fits |
| Valley floor only | a spot on the mountainside is refused, for builds and moves |
| The town's colours | they win over the agent's own colours of the same name |
| [Reads-as check](objects.md#object-mode-reads-as-check) | runs, but "house", "cottage", "barn" and "shed" are fine for any building |

The [world budgets](spec.md#budgets) and worldsmith's hourly limit apply too.

## The town in the world document

[`examples/worlds/beagleton.json`](../../stacks/world/examples/worlds/beagleton.json) is the starting
document. The live one is `data/worlds/beagleton/world.json`; edit its `town` there and open clients
follow.

| `town` field | What |
|---|---|
| `spirit` | what kind of place it is; the agent reads it before every build |
| `palette` | colour names for the whole town |
| `floor` | the buildable ground, the same as the [scene's](scenes.md#the-mountain-valley) |
| `max_size` | `[width, depth, height]` of anything that isn't on a plot |
| `streets` | `{name, from: [x, z], to: [x, z], width}` |
| `lots` | the plots: `{id, where, at: [x, z], size: [frontage, depth, height], facing}`. `facing` is `north` (-z, the big peak), `south`, `east` or `west` |

`npm test` checks that the plots stay on the floor and clear of the streets, the landmarks and each other.
The worldsmith tests check that the plan never suggests a building.

`WORLDSMITH_TOWN` (default `beagleton`) names the town's world for worldsmith; empty turns plots off.
