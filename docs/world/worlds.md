# World: several worlds

One server holds several worlds. Each has its own assets, landmarks, removed assets and live updates,
and assets can be moved or copied between them.

Part of [the world docs](../world.md). To do all of this on a phone, use the [admin pages](admin.md).

## Picking a world

| | Default world | Another world |
|---|---|---|
| Walk it | `/` | `/?world=<id>` |
| Any API route | `/api/<route>` | `/api/worlds/<id>/<route>` |
| Preview page | `/preview.html?name=<asset>` | `/preview.html?name=<asset>&world=<id>` |

The default world is `main`. It is what every URL meant before there were others, so worldsmith, the
Hermes eval and old bookmarks keep working on it. Every route in the [write API](api.md#write-api)
works under `/api/worlds/<id>/`, including `events` (each world has its own stream), `hit` and
`preview`.

## Managing worlds

| Route | Auth | What |
|---|---|---|
| `GET /api/worlds` | – | `{default, worlds: [{id, name, default, version, assets, removed, invalid, landmarks, loadError}]}` |
| `POST /api/worlds` | token | `{name, id?, like?}` → 201 `{ok, world}`. `id` is made from the name when left out. `like: "<id>"` copies that world's ground: every top-level field (landmarks, spawn, scene settings) except the assets. Without it the world is an empty field |
| `GET /api/worlds/:id` | – | one entry of the list |
| `PATCH /api/worlds/:id` | token | `{name}`: change the display name. The id never changes, it is the folder and part of URLs |
| `DELETE /api/worlds/:id` | token | moves the folder to `data/worlds/.removed/`. Nothing is erased. `main` is refused |

There can be 30 worlds. Fields of a world document that the server doesn't know are kept on every write.

## Removed assets

`GET /api/removed` lists what was removed from a world and not brought back:
`{version, removed: [{where, id?, name, role, created_by, at, by, name_taken}]}`, newest first.
`where` is `world` (still in `world.json`) or `graveyard` (archived by
[garbage collection](api.md#shooting); these have an `id`). `name_taken` means another asset uses that
name now.

`POST /api/assets/:name/remove` (token) takes an asset out without shooting it. It is as restorable as a
destroyed one. `DELETE /api/assets/:name` still removes for good.

## Moving, copying, renaming

`POST /api/assets/:name/transfer` (token) works on a standing or destroyed asset,
`POST /api/graveyard/:id/transfer` on an archived one. The asset always arrives standing.

| Body field | Default | |
|---|---|---|
| `to` | the same world | target world id |
| `mode` | `move` | `move` or `copy`. A move inside one world is a rename or a restore |
| `as` | its name | name in the target world |
| `placement` | unchanged | a new [placement](spec.md#asset-spec) |
| `auto` | `false` | solve problems with the suggestions below instead of answering 409 |
| `dry_run` | `false` | answer what would happen, write nothing (needs no token) |

Two things can be in the way. Without `auto` they come back as `409 {problems: [...]}`:

- `name_taken`: suggests the next free name (`oak` → `oak_2`). Removed assets hold their name too.
- `missing_landmark`: the asset stands `near` a landmark the target world doesn't have. Suggests the same
  spot as plain coordinates.

If the target world has a landmark of the same name somewhere else, the asset follows it there.
[World budgets](spec.md#budgets) of the target world apply.

```bash
B=http://192.168.0.13:8770; T="Authorization: Bearer $WORLD_TOKEN"
curl -s -XPOST -H "$T" $B/api/worlds -d '{"name":"Mountain town","like":"main"}'       # id: mountain-town
curl -s -XPOST -H "$T" $B/api/assets/oak_1/transfer -d '{"to":"mountain-town","mode":"copy","auto":true}'
curl -s $B/api/worlds/mountain-town/describe | jq '.assets[].name'
```

## Hermes and the worlds

Every worldsmith tool takes `world`: an id, a name, or a part of the name only one world has ("old" for
"Old world (Dec 16)"). `list_worlds` shows them.

- You say it: "put a wagon in Beagleton", "remove the blue knot from the old world".
- You don't: Hermes lists the worlds and asks, then stays with your answer for that chat.
- Told not to ask (as the nightly eval does), it uses `main`.

An unclear name changes nothing: the tool answers with the list. When an asset isn't in the world Hermes
looked in, the answer says which world has it. Moving an asset *between* worlds is done in the admin pages.
The [gallery](worldsmith.md) goes by asset name, so two worlds with the same name share one card.

## On disk

```
data/
  world.json  blobs/  graveyard.jsonl      main, where they always were
  worlds/<id>/
    world.json  blobs/  graveyard.jsonl    every other world
  worlds/.removed/<id>-<time>/             deleted worlds
```

- **Nothing is migrated.** `main` stays in place, and `worlds/` appears with the first extra world. An
  older server still runs on this directory: it serves `main` and ignores `worlds/`.
- **A world is one folder**, blobs included, so garbage collection in one world can't delete another
  world's data. A move writes the data into the target world before the source is changed, so a crash in
  between leaves two copies, never none.
- **The graveyard stays append-only.** Bringing an archived asset back adds a line
  `{"restored", "id", "to"}`, which takes it off the removed list.

### Bringing in a world by hand

Any folder with a `world.json` (and `blobs/`, if it uses them) becomes a world when it is put in
`data/worlds/`. Copy it under a name starting with a dot first, so the server never sees half of it:

```bash
cd /opt/stacks/world && mkdir -p data/worlds
cp -a backups/<archive> data/worlds/.incoming && mv data/worlds/.incoming data/worlds/old-world
curl -s http://127.0.0.1:8770/api/worlds/old-world | jq    # assets, invalid (should be 0)
```

This copies, so the archive itself is untouched. To bring a deleted world back, move its folder from
`data/worlds/.removed/` to `data/worlds/<id>`.
