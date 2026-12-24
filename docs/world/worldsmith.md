# World: worldsmith, the tools Hermes builds with

The MCP server between Hermes and the world. How each kind of shape is made is on its own page: [objects](objects.md), [curves and fractals](curves.md), [distance fields](sdf.md).

Part of [the world docs](../world.md).

## What Hermes can call

| Tool | Use |
|---|---|
| `draw_object` | make a recognisable thing ([object mode](objects.md)) |
| `draw_curves`, `grow_fractal` | make an abstract, animated piece ([vibe and fractal modes](curves.md)) |
| `build_sdf` | make one intricate solid from a formula ([SDF parts](sdf.md)) |
| `inspire` | get a few geometric ideas to combine ([inspiration](curves.md#inspiration)) |
| `describe_world`, `list_assets`, `get_asset` | look at what stands in the world |
| `move_asset`, `spread_assets` | re-place pieces without rebuilding them ([where things go](#where-things-go)) |
| `remove_asset`, `restore_asset` | soft delete and undo |

## Hermes: worldsmith

> **Partly historical.** This section describes the first design, where Hermes wrote whole specs.
> Of the tools in the table here, it can still call only `describe_world`, `list_assets`,
> `get_asset`, `remove_asset` and `restore_asset`; the rest are internal helpers behind the tools
> listed above.

`stacks/world/worldsmith/` is a small Python MCP server (streamable HTTP,
`:8772`, stateless, MCP SDK 2.x like vision-mcp) that the Hermes agent uses
to build here. With the `world-builder` skill
(`stacks/hermes/skills/homelab/world-builder/`) a Telegram message like "build a
stone well by the pond" becomes: describe → design brief → spec → validate →
multi-view preview + scored critique (fix and re-preview while the score is
below 7, at most 2 fix rounds) → (confirm) → place. It is a thin client of
the [write API](api.md#write-api); the world server still does all validation.

| Tool | What |
|---|---|
| `describe_world` | landmarks + standing assets (name, role, `at`, `size`, `yours`) + removed names |
| `list_assets` / `get_asset(name, force=false)` | names (all / yours / removed); one of **your** assets' full spec, to edit, plus its saved design `brief`. Anyone else's: a summary only (role, size, part/triangle counts), unless `force` (the user asked to change that exact asset) — see [anti-copy](code-mode.md#anti-copy) |
| `spec_reference` | the spec cheat-sheet with an example (also in the server instructions) |
| `validate_spec(spec)` | `{ok, errors, summary}`; a spec passed as a JSON string is parsed |
| `render_preview(spec \| name, intent, brief, views, critique=true)` | contact sheet saved for Telegram (`image: "MEDIA:/opt/data/reports/world/<name>-<hash>.png"`, `url`) + the vision model's critique as compact text and a bare `score`, `preview_round`, `took_s`, and a `next` that says whether to iterate |
| `compare_previews(candidates, intent, brief)` | best-of-N: 2–3 specs rendered, the vision model picks one (`best: "A"/"B"/"C"`, `reasons`, a score per candidate) |
| `place_asset(spec)` | POST, stamps `created_by: "hermes"`; a taken name says "pick another name or update_asset" |
| `update_asset(name, spec, force=false)` | full replace (PUT) |
| `remove_asset(name, force=false)` | **soft** delete: writes `destroyed: {at, by: "hermes"}` through PUT, so it's restorable and GC'd to the graveyard like a shot asset (the API's DELETE is permanent) |
| `restore_asset(name)` | `/restore` |
| `validate_file` / `preview_from_file` / `place_from_file` / `update_from_file` `(name)` | [code mode](code-mode.md#code-mode): the same, for the spec a generator script wrote to `/reports/world/gen/<name>.spec.json` |

Every tool that takes a spec (validate, preview, compare, place, update and
the file tools) first runs the [anti-copy](code-mode.md#anti-copy) check.

Design decisions:

- **The token stays in worldsmith.** The agent never sees `WORLD_TOKEN`; the
  compose service reads it from the same `.env` as `world`.
- **Previews reach Telegram as files, not image bytes.** coder-30b is
  text-only, and an MCP image result would make Hermes try to attach it to
  the model. Instead worldsmith writes the PNG into
  `/opt/stacks/hermes/reports/world/` (bind mount), which the Hermes gateway
  sees as `/opt/data/reports/world/`. Hermes's gateway turns a
  `MEDIA:/absolute/path` line in a reply into a native photo on Telegram
  (`gateway/platforms/base.py` `extract_media` / `validate_media_delivery_path`
  at the pinned hermes-agent ref; non-strict mode accepts any file outside the
  credential/system denylist). The same file is on the tailnet at
  `https://ladybird.tail0e6756.ts.net:9123/world/<file>` via the reports
  nginx. The newest 200 previews are kept.
- **One contact sheet, not one angle.** A single 3/4 view hid the problems
  that mattered (a roof floating above the walls only shows from the front;
  a lopsided plan only from above), so previews are front / 3/4 / top in ONE
  labelled PNG (`WORLDSMITH_PREVIEW_VIEWS`, per call `views=`). worldsmith
  gets it straight from `world-preview` (`WORLDSMITH_RENDER_URL`) because the
  world server's `/api/preview` only forwards `{spec, size}`; it validates
  through the world API first, and if the renderer can't be reached it falls
  back to the single view (`note` in the result). **Token budget:** vlm-8b's
  vision encoder uses 16 px patches merged 2×2 = 32 px per visual token, and
  it runs with `--image-max-tokens 1024` and `-c 8192`
  (`snibbly/etc/llama-swap/config.yaml`). Computed, not measured: 3 tiles of 384 px = a
  1160×384 sheet ≈ 435 visual tokens, under the cap (so it's never
  downscaled) and leaving room for prompt + answer; 4 views (2×2, 772×772)
  ≈ 580. `compare_previews` sends up to 3 sheets ≈ 1300 tokens, still well
  inside 8k. One image is also one Telegram photo instead of an album.
- **Structured critique by vlm-8b, fail-soft.** The sheet goes to snibbly's
  LiteLLM door (`VLM_URL`, model `vlm-8b`, key `VLM_API_KEY` = the LiteLLM
  key, the same value as Hermes's `OPENAI_API_KEY`) as an art-director
  prompt: what the sheet shows (views, grid cell, overall size), the intent,
  the design brief, a checklist (reads as the thing, floating/sunk parts,
  proportions, missing features, colour harmony, plain/boring) and "reply
  with ONLY `{"score": 1-10, "matches_intent": bool, "problems": [..],
  "fixes": [..]}`" (anchored: 1 unrecognisable, 4 crude, 7 good, 9
  impressive). Temperature 0.1, JSON mode (`response_format: json_object`;
  a 400 retries once without it). Parsing is forgiving — fences, prose
  around the object, `"7/10"`, a string instead of a list — and a reply with
  no JSON at all comes back as plain text with `score: null`. The agent gets
  compact text (`score 4/10; looks like the intent: yes` / `problems: … |
  …` / `fixes: …`) plus the bare `score`, and `next` tells it to iterate
  while the score is below 7, up to 2 fix rounds (`preview_round` counts;
  placing resets it). No key, a timeout (90 s) or any error → `critique:
  null` plus a `critique_note`; the tool still succeeds.
- **Best-of-N is opt-in.** `compare_previews` renders each candidate's sheet
  (~1 s each warm) and asks one question with all of them: "which best
  matches the intent and brief?" → `{best, scores, reasons,
  problems_of_best}`. N=1 stays the default (`render_preview`); the skill
  only reaches for N=2–3 when there are genuinely different designs. Timing:
  the renders were measured locally (warm SwiftShader in Edge: ~0.8–1 s per
  3-view sheet, ~3 s with a cold browser start); the vision-model time was
  NOT measured (no LiteLLM key off the box) — expect the ~8–13 s per
  single-image critique measured for the captioner (+10–14 s cold load),
  and more for 2–3 images in one request. `took_s` in every result records
  the real numbers.
- **The design brief is kept.** `render_preview(brief=...)` saves the
  model's 3–5 line brief as `<name>.brief.json` next to the previews;
  later previews of that name reuse it (and its intent) when none is given,
  and `get_asset` returns it, so "make it taller" keeps the original idea
  and the critique judges against it. The eval sweep deletes the brief of a
  swept `eval_*` asset.
- **Gallery page.** `gallery.json` + `index.html` in the same dir list the
  newest `WORLDSMITH_GALLERY_KEEP` (60) of the agent's builds — contact
  sheet, name, intent, brief, last score and top problems, status
  (preview / placed / updated / removed / swept), time, preview rounds,
  links to the world and a live 3-view page — at
  `https://ladybird.tail0e6756.ts.net:9123/world/` (the reports nginx).
  Static HTML regenerated on every preview, place, update, remove and
  restore; everything the model wrote is HTML-escaped. Seed assets never
  get a card. Images a card shows are exempt from the newest-200 prune.
  **No deadlock with the agent's own model:** vlm-8b is the only member of
  llama-swap's `vlm` group, which is non-exclusive (`snibbly/etc/llama-swap/config.yaml`),
  and it loads with `--fit on` into whatever VRAM is free beside a resident
  coder-30b (~2.2 GB; measured 2026-11-12 for the captioner). So the call
  never evicts coder-30b, which sits idle while Hermes waits on the tool.
  Expect ~10–14 s to load it plus ~8–13 s per critique when cold. The next
  coder-30b request unloads vlm-8b again (any request to an exclusive-group
  model does); that costs the captioner a reload, nothing else.
- **Guardrails.** At most `WORLDSMITH_MAX_CREATES_PER_HOUR` (30) new assets
  per hour; `update_asset` / `remove_asset` refuse assets without
  `created_by: "hermes"` unless `force=true` (the skill says: only when the
  user named that exact asset). A forced edit keeps the original
  provenance, so the next edit needs `force` again. The part limit and sizes
  are the spec's own. Everything worldsmith can do is undoable: removes are
  soft, updates can be reverted with another update, and `world.json` is
  plain JSON on the box.
- **Nightly eval clean-up.** The eval builds `eval_mailbox` every night
  (docs/hermes.md "Nightly eval"). worldsmith hard-deletes `eval_*` assets
  **it** built `WORLDSMITH_EVAL_TTL_S` (1 h) after it first saw them (checked
  every 10 min), so the eval never needs the token and the name is free the
  next night. A worldsmith restart restarts that hour.
- **DNS-rebinding guard** as on portfolio-advisor: the SDK only checks `Host`
  for a localhost bind, so worldsmith (bound to 0.0.0.0 in the container)
  turns it on itself with `WORLDSMITH_ALLOWED_HOSTS` (default
  `192.168.0.13:8772`) plus localhost. Any other host → 421 (verified).
- **Trust:** see docs/hermes.md "Scoped tools" for why this fits the
  Operator profile.

| Env (`.env`) | Default | |
|---|---|---|
| `VLM_API_KEY` | – | LiteLLM key for the critique; empty = no critique |
| `VLM_MODEL` / `VLM_URL` | `vlm-8b` / `http://192.168.0.19:8080/v1` | |
| `WORLDSMITH_ALLOWED_HOSTS` | `192.168.0.13:8772` | Host values the MCP endpoint accepts |
| `WORLDSMITH_MAX_CREATES_PER_HOUR` | `30` | |
| `WORLDSMITH_EVAL_TTL_S` | `3600` | |
| `WORLDSMITH_RENDER_URL` | `http://world-preview:8771` | set in compose; the renderer for contact sheets |
| `WORLDSMITH_PREVIEW_VIEWS` | `front,three_quarter,top` | default sheet (`side`, `back` also exist) |
| `WORLDSMITH_PREVIEW_SIZE` | `384` | px per tile (mind the vision token budget above) |
| `WORLDSMITH_GALLERY_KEEP` | `60` | builds listed on the gallery page |
| `WORLDSMITH_MAX_FILE_BYTES` | `4194304` | code mode: largest spec file read from `gen/` |
| `WORLDSMITH_GEN_KEEP` | `100` | code mode: newest spec files kept in `gen/` |
| `WORLDSMITH_SANDBOX_GEN` | `/reports/world/gen` | code mode: how the agent's sandbox names that dir (in messages) |

## Where things go

Two failures from a 2026-12-03 Telegram session, both fixed in worldsmith
(no change to the spec or the client):

- **Every build landed on the same spot.** The formula tools defaulted to
  `near: plaza` with no offset, which the server resolves to one point at
  the plaza's edge, so pieces stood inside each other. Now a build that
  names no `offset` gets a free spot: worldsmith reads `/api/describe`,
  takes every standing asset's footprint (its `bbox` on the ground plane)
  and walks outward from the landmark in 2 m rings, +X first, to the first
  place where the new footprint keeps `WORLDSMITH_PLACE_GAP` (2 m) from all
  of them and stays out of every landmark's disc. The first piece in an
  empty world still stands at the plaza's edge. An `offset` the agent gives
  is used as given. Building the same name again (the fix-it rounds, or a
  later change) keeps the spot the piece stands on, unless a `near` is
  named.
- **"Move it" meant remove + rebuild.** There was no way to move anything,
  so the agent removed pieces and tried to invent them again, usually
  failing. Two tools now change only `placement`; parts, blobs and
  `created_by` are untouched, and they work on any piece (a move is undone
  by moving back):

| Tool | What |
|---|---|
| `move_asset(name, near, offset, at, height, rotate_y)` | name alone: the nearest free spot (un-stacks it). `near`: a free spot by that landmark. `at` `[x, z]` or `near` + `offset`: exactly there (the result lists `overlaps` if it now stands in something). `height`: metres above the ground. `rotate_y`: degrees. Coordinates are the footprint centre, as `describe_world` reports them |
| `spread_assets(names, gap)` | every piece that stands inside or within `gap` m of another is moved to its nearest free spot; larger pieces keep their place. `names` limits which may move |

A moved piece is stored as `placement: {at: [x, z]}` (+ `offset: [0, h, 0]`
for a height, + `rotate_y`). The descriptions lead with "nothing is
rebuilt, never remove + rebuild", because Hermes's tool search shows the
first 500 characters only; the server instructions, `describe_world`'s
notes, the skill and SOUL.md say the same.
