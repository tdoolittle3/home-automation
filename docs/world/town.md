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

## The journal

The town has its own memory, apart from the agent's: a summary, the people, up to six open threads, and one
dated entry per build. `town_plan` shows it before each build and `town_journal` writes to it afterwards, so
the story carries on. An entry is refused unless the asset really stands in the town.

- Read it: `https://ladybird.tail0e6756.ts.net:9123/world/beagleton/`
- On disk: `/opt/stacks/hermes/reports/world/beagleton/journal.json`. You can edit it; the page follows with
  the next entry. If it doesn't parse, nothing is written until it is fixed.
- To start the story over, move that folder away.

## The night shift

Two or three times a night the agent adds something on its own.

```mermaid
flowchart LR
  cron["00:40"] --> ok{"Nobody talking,<br/>snibbly cool?"}
  ok -->|no| wait["wait 2 min"] --> ok
  ok -->|yes| run["one agent run:<br/>plan, build, journal"]
  run --> rest["10 min pause"] --> ok
  run -.->|"you write a message,<br/>too hot, 20 min"| stop["run stopped"]
  card["07:10 postcard"] --> tg["Telegram:<br/>story and pictures"]
```

[`beagleton_night.py`](../../stacks/hermes/scripts/beagleton_night.py) decides when, the agent decides what.
It starts a run only after 15 quiet minutes and below 65 C, stops one when a person writes to the agent, at
88 C or after 20 minutes, and is done by 02:45, before the eval. A failed build adds nothing to the town.
[`beagleton_postcard.py`](../../stacks/hermes/scripts/beagleton_postcard.py) sends the morning message.

Set it up once (Ansible does not install scripts into `data/scripts/`; repeat the `cp` when they change):

```bash
cd /opt/stacks/hermes && cp scripts/beagleton_night.py scripts/beagleton_postcard.py scripts/hermes_eval.py data/scripts/
docker exec -u 1000 hermes hermes cron create "40 0 * * *" --script beagleton_night.py \
  --no-agent --name beagleton-night --deliver local --failure-deliver telegram --catch-up off --timezone America/Denver
docker exec -u 1000 hermes hermes cron create "10 7 * * *" --script beagleton_postcard.py \
  --no-agent --name beagleton-postcard --deliver telegram --catch-up off --timezone America/Denver
# one build now:
docker exec -u 1000 -e BEAGLETON_BUILDS=1 hermes python3 /opt/data/scripts/beagleton_night.py
```

Pause it with `hermes cron pause <id>`. What each night did is in `data/logs/beagleton/`.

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
