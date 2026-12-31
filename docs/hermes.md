# Hermes Agent — the homelab "Operator" harness

**The agent's name is Pradeep**, set in the first line of
[`SOUL.md`](../stacks/hermes/SOUL.md). "Hermes" is the software it runs on and "Operator" is
its main profile. The Telegram bot's display name is separate: change it in BotFather (`/setname`).

Hermes Agent ([NousResearch/hermes-agent](https://github.com/NousResearch/hermes-agent),
MIT) turns the local LLM from a chat box into an **agent**: it loops
call-tool → observe-result → decide-next-step, so it can actually *do* things —
answer "is the garage open?", build a dashboard and hand back a URL, restart a
service — instead of only describing how.

Stack files: `stacks/hermes/`. This doc is the deploy walkthrough.

## Architecture

```mermaid
flowchart TB
  you["You: Telegram or dashboard"] --> gw["Hermes gateway, on ladybird"]
  gw -->|model calls| lite["LiteLLM<br/>on snibbly"]
  gw -->|limited user| ha["Home<br/>Assistant"]
  gw -->|shell| box["Docker<br/>sandbox"]
  gw -->|MCP| mcp["vision-mcp: camera archive<br/>worldsmith: 3D world<br/>imagesmith: pictures<br/>portfolio-advisor"]
  lite --> swap["llama-swap: loaded<br/>model, else qwen4-35b"]
  lite -.->|traces| lf["Langfuse"]
  box -->|read-only| logs["Radio logs,<br/>Frigate incidents"]
```

The **brain** is snibbly (`qwen4-35b` at 64k context unless another model is loaded). The **loop and the
hands** are Hermes on ladybird — lightweight, no GPU. Model calls flow through
litellm, so every step is captured in Langfuse.

## Trust model — read before adding tools

Three profiles:

- **Operator** (the default profile): whatever llama-swap has loaded, else the
  clean `qwen4-35b`. Gets real tools — HA control, scoped service-restart, preview
  deploys.
- **Lab** (`profiles/lab/` in this stack): DeepHat / heretic / abliterated
  models. **Chat-only** — no terminal backend, no plugins, no MCP servers, and
  the shell toolsets disabled inside the profile. See "The Lab profile" below.
- **Dashboard** (`profiles/dashboard/`): the chat on the home dashboard. Web, memory,
  Home Assistant minus the security switches, and a sandboxed terminal and code runner with no host
  files. **Anyone on the LAN or tailnet can use it**, because the dashboard has no login. See "The
  dashboard profile" below.

Until 2026-12-22 abliterated models were kept away from tools on purpose. Since
then, by the owner's decision, the Operator profile also follows a heretic /
abliterated model **that was loaded by hand** and it gets the same tools. The
cost: stripping refusals can degrade tool-calling discipline, and such a model is
less likely to balk at a bad instruction, including one planted in a web page or
message it reads. Cron jobs without a pinned model follow it too. The hook never
picks one unless one is already loaded; load `qwen4-35b` to go back. The real
guardrail is always the **tool allowlist, the command approvals and the limited
HA user**, not the model or the prompt.

## Deploy

Since 2026-11-08 the stack dir **is ansible-managed**: `hermes` is in
`stacks_whole_dirs`, so every converge syncs `docker-compose.yml`, the
`*.example` files, `SOUL.md` and `skills/` to `/opt/stacks/hermes/`, and
installs `SOUL.md` + `skills/homelab/` into `data/` (the rest of the
gitignored `data/` dir survives — copy never deletes). It is deliberately **not** in
`stacks_auto_up`: the image is built locally and the gateway can't start
before `data/.env` exists, so after a synced compose change you still run
`docker compose up -d` there yourself ([ansible.md](ansible.md)).

The steps below are the one-time bring-up on a fresh box (they were first run
manually 2026-11-08; converge now keeps step-3's tracked inputs in sync).

### 1. Build the image (no registry pull)

```
git clone https://github.com/NousResearch/hermes-agent ~/src/hermes-agent
cd ~/src/hermes-agent && git fetch --tags && git checkout <hermes-agent ref in VERSIONS.txt>
docker build -t hermes-agent:latest .
```

Build the ref recorded in [VERSIONS.txt](../VERSIONS.txt), not whatever `main` is today —
upstream moves fast and has changed the config schema under us before.

### 2. Create the limited Home Assistant user + token  ← the safety boundary

In HA: **Settings → People → Users → Add**, a *non-admin* user (e.g. `Snibbly`).
Then **log in as that user** — the token UI only appears on your own profile, not
the admin user-management screen — and go to **Profile → Security → Long-Lived
Access Tokens → Create** (direct link: `http://192.168.0.13:8123/profile/security`;
use a desktop browser, not the phone app). Whatever that user can see and control
is the ceiling on what the agent can do. Put the token in `data/.env` as
`HASS_TOKEN`. (Optionally tighten with `HASS_ENTITY_ALLOWLIST`/`DENYLIST` — see
.env.example.)

### 3. Configure

```
cd /opt/stacks/hermes            # stack dir (ansible-synced; data/ is yours)
mkdir -p data
cp .env.example data/.env && chmod 600 data/.env   # fill in keys/tokens
cp config.yaml.example data/config.yaml
```

`data/SOUL.md` and `data/skills/homelab/` are **not** copied by hand: the
converge installs them from `stacks/hermes/SOUL.md` and
`stacks/hermes/skills/homelab/` (see "Tool routing" below).

`data/config.yaml` sets `model.default: openai/current` (since 2026-12-16):
the agent runs on **whatever model llama-swap has loaded**, so loading another
model by hand moves the agent onto it instead of the agent evicting it. The
name is resolved per request on snibbly by a litellm hook,
[`current_model.py`](../snibbly/etc/litellm/current_model.py):

| llama-swap has loaded… | the agent runs on |
|---|---|
| a model on the hook's `ALLOWED` list: qwen4-35b, coder-30b, big-30b-thinking, qwen36-35b, vl-30b, caveling-ora, caveling-mini, inkling-mini, fast-8b-32k, and the uncensored qwen4-35b-heretic, qwen36-35b-heretic, 8b-abliterated-32k | that model |
| the same, but the request is larger than ~80% of its window (the 32k models, once a chat grows) | `qwen4-35b`, or `qwen4-35b-heretic` if the loaded model is uncensored — llama-swap loads it |
| anything not on the list (fast-8b, big-14b, 8b-abliterated: 8k per slot is smaller than Hermes's own prompt) | `qwen4-35b` — llama-swap loads it, **evicting the other model** |
| nothing, or llama-swap can't be asked | `qwen4-35b` |

Checked 2026-12-23 with one read-only Home Assistant question: both heretic 35Bs
answered through the tools and stayed loaded (143 s and 176 s).
`8b-abliterated-32k` stayed loaded too but gave no answer in 420 s: it opened
tools as if they were skills. Fine to load, not usable as the agent.

Fallbacks are logged (`journalctl -u litellm | grep current_model`). A model
added to llama-swap is not followed until it is added to `ALLOWED` (and to
`UNCENSORED` if it is one). To pin a chat to one model
regardless of what is loaded: `/model openai/<name>` in Telegram (`/model
reset` to undo) — each name needs its own litellm entry, see below. To pin the
whole agent: set `model.default` to that name and `docker compose restart
gateway`. `qwen4-35b` has been the default model since the 2026-12-10 trial
switch from `coder-30b` (the 12-06 A/B scored Qwen 4 10/12 against coder-30b's
8–10/12 nightly, at about twice the time per ordinary question); mentions of
`coder-30b` as the agent model elsewhere in this doc predate that, and it is
still the nightly eval's judge. `data/.env` sets
`OPENAI_BASE_URL` (snibbly litellm) + `OPENAI_API_KEY` (the litellm key) plus the
HA and Telegram secrets. Hermes's schema is `model.default` + OpenAI env vars —
**not** a `providers:` block.

**litellm alias (required per model):** Hermes sends names with the prefix, e.g.
`openai/coder-30b`. litellm's wildcard would double-prefix that, so each model needs an
explicit alias mapping `openai/coder-30b` → the bare `coder-30b`, plus `drop_params: true`
(the coder rejects Hermes's `reasoning.effort` param otherwise). Both live in
`snibbly/etc/litellm/config.yaml`; deploy and restart litellm. The same file
now has an entry for every model on the list (so `/model openai/<name>` works) and
the `openai/current` entry plus the `callbacks:` line that loads the hook.

### 4. Enable Home Assistant + pick the shell posture

The HA plugin ships **installed but disabled** — enabling it is the step that
registers the `ha_*` tools (this is easy to miss):

```
docker compose run --rm gateway hermes plugins enable homeassistant
```

Then choose the agent's code-execution posture:

- **No-shell** (HA/chat only — safe first phase): disable the shell toolsets —
  `docker compose run --rm gateway hermes tools disable terminal code_execution computer_use`
- **Sandboxed shell** (for dashboard/code work): set `terminal.backend` to
  `docker` (the deployed posture; needs the `docker.sock` mount in
  docker-compose.yml — root-equivalent on ladybird) or `ssh` (a low-priv sandbox user; set
  `TERMINAL_SSH_*`). Backend `none` is invalid and just logs errors.

Privileged homelab actions (HA calls, service restarts) are **separate scoped
tools**, not the general shell — so the shell stays sandboxed while narrow,
allowlisted tools do the risky work.

### 5. First run + validate

```
HERMES_UID=$(id -u) HERMES_GID=$(id -g) docker compose up -d
# one-shot headless validation (no messaging gateway needed):
docker compose run --rm gateway hermes -z "Reply with one word: pong"
docker compose run --rm gateway hermes -z "Using Home Assistant, is the garage door open? Read-only."
# messaging gateway (Telegram), when ready:
docker compose run --rm gateway hermes gateway setup
```

Each `docker compose run` re-runs the container init (~20s, noisy — filter the
s6/cont-init lines). Model calls trace into Langfuse on snibbly.

### 6. Day-two changes

Tracked-file changes (compose, examples, SOUL.md, skills) land via PR →
converge, then `docker compose up -d` in `/opt/stacks/hermes` to apply a
compose change (not auto-up'd — see the Deploy intro). Other `data/` changes
(config.yaml, .env, enabling plugins) are live edits on the box, same as ever. Upstream agent updates = bump the
`hermes-agent` ref in [VERSIONS.txt](../VERSIONS.txt) (Renovate opens that PR for new releases),
check it out in the `~/src/hermes-agent` clone, rebuild the image, `up -d`, then run the eval
(see [upgrades.md](upgrades.md)).

## Scoped tools — the build-out

- **Home Assistant plugin** (VALIDATED 2026-11-08): `hermes plugins enable
  homeassistant` registers ha_list_entities / ha_get_state / ha_list_services /
  ha_call_service. The non-admin user + optional HASS_ENTITY_ALLOWLIST/DENYLIST
  are the ceiling.
- **Radio logs** (read-only data, not a tool): `/opt/stacks/radiolog/data`
  (Meshtastic chat, ISM sensor decodes, ADS-B sightings — docs/radiolog.md) is
  mounted at `workspace/radiolog/` in the gateway, and the `radio-logs` skill
  (`stacks/hermes/skills/homelab/radio-logs/`, installed into `data/skills/homelab/` by the converge)
  teaches the agent the file layout and schemas. The `:ro` mount is the
  guarantee that a confused agent can't rewrite history. **The compose mount
  alone is not enough:** with `terminal.backend: docker` the agent's commands run
  in a sandbox child container that only gets `terminal.docker_volumes`, so the
  same host path must be listed there too (config.yaml.example). Same for the
  Frigate incident bundles. Symptom when missing: the skill is chosen correctly
  but the agent reports the directory doesn't exist.
  Known limit: the 30B model mis-scans dozens of JSONL records by eye (asked
  for lowest/closest plane it named the wrong aircraft) — aggregation wants a
  helper script, not eyeballing — the radio-logs skill now carries a ready-to-run
  summary snippet (lowest/closest/fastest), verified to give correct answers.
- **Service status** (a read-only script): the `homelab-status` skill answers "is
  everything up?", "did the internet drop last night?" and "why is Immich failing?".
  Its [`homelab_status.py`](../stacks/hermes/skills/homelab/homelab-status/scripts/homelab_status.py)
  reads Uptime Kuma's monitors and the machine metrics from Prometheus, and error lines
  from Loki ([monitoring.md](monitoring.md)). Both are open read APIs on the LAN, so the
  agent holds no new credential and can change nothing. When a source does not answer it
  prints `NO DATA` instead of implying all is well. No setup beyond the deploy:
  `data/skills` is already mounted in the sandbox.
- **Vision search** (MCP, LIVE 2026-11-09): the camera archive on snibbly answers
  natural-language queries — `vision-mcp` on `:8097` exposes `mcp__vision__search` /
  `recent_events` / `frames_with` / `entities` via Hermes's native MCP client
  (the `mcp_servers:` block in config.yaml.example). Read-only by construction;
  see [docs/vision.md](vision.md) "Agent search" for deploy + validation.
  Tool routing: the model's first instinct for "who was by the driveway?" was
  HA's coarse frigate sensors — countered twice, in the server's tool
  descriptions/instructions and in the `camera-archive` skill
  (`skills/homelab/camera-archive/`, installed to `data/skills/homelab/` like
  radio-logs). If routing regresses, sharpen those, not the prompt.
- **World builder** (MCP): `worldsmith` on ladybird `:8772` (world stack,
  [worldsmith](world/worldsmith.md)) exposes
  `mcp__worldsmith__*` — **draw_curves** (vibe mode) and **build_sdf** (one
  intricate solid from a distance field), describe_world, list_assets,
  get_asset, list_worlds, town_plan and town_journal ([worlds](world/worlds.md#hermes-and-the-worlds),
  [Beagleton](world/town.md)), move_asset, spread_assets (re-place pieces without rebuilding
  them), remove_asset, restore_asset — and the `world-builder` skill (one
  ~8 KB SKILL.md, no reference files; SOUL.md makes `skill_view` the first
  step, and the rules also lead the tool descriptions because Hermes skipped
  the skill in every traced run) is the whole card: the agent starts with a
  `# MEANING:` line (the request's qualities -> its parameters) and writes its own `curve(i, s)` (where each tube goes)
  and `radius(i, s)` (how thick it is along its length), with waves on all
  three axes, an irregular wobbling thickness and `t` in the phases so it
  moves; `draw_curves` checks them mechanically, renders a preview and
  (`place=true`) places a flowing, animated sculpture ([vibe
  mode](world/curves.md)); it places only once the warnings are fixed (round 4
  places as it is); `inspire` hands it a random handful of known geometric
  ideas to combine. The earlier spec / code-mode tools are retired from
  Hermes (still in worldsmith as internal helpers). Builds are listed
  with their contact sheets at `https://ladybird.tail0e6756.ts.net:9123/world/`.
  The agent designs every piece itself; worldsmith shows full specs only of
  its own builds and refuses specs that reuse another asset's stored geometry.
  **Why this is an Operator tool:** it writes only to a toy world, through a
  validated API, with no shell, no code execution and no path to anything
  else on the box; the world token stays inside the worldsmith container.
  **Code mode** ([details](world/code-mode.md)) adds no new capability to the
  agent: `build_from_code` runs its script in worldgen-runner — a container
  on an internal-only network (no route out, no LAN, only worldsmith, which
  refuses MCP calls from it), no secrets, non-root, read-only rootfs,
  60 s / 1 GB / 64 pids — and gets back only the spec JSON or a trimmed
  traceback ([runner security](world/code-mode.md#runner-security)). The older file flow runs
  the script in the agent's own sandbox and only writes a spec file into
  the reports dir. worldsmith reads that file by asset name with strict checks (no
  paths, no symlinks, inside `reports/world/gen/`, ≤ 4 MB) and sends it
  through the same validation, budget and ownership rules.
  Every write is undoable (removes are soft deletes that land in the
  graveyard, updates can be updated back), creates are capped per hour, and
  update/remove refuse assets the agent didn't build unless it passes
  `force` (the skill limits that to an asset the user named). Worst case for
  a confused or injected agent: junk in the 3D world, cleaned up by hand.
  Previews reach Telegram as a `MEDIA:/opt/data/reports/world/<file>.png`
  line in the reply (the gateway attaches local files named that way); the
  critique (a JSON score 1-10 + problems + fixes, handed to the agent as
  compact text) comes from vlm-8b, which loads beside coder-30b instead of
  evicting it.
  **Day-two apply after the PR merges** (converge syncs the skill, SOUL.md
  and the world stack; the live `data/config.yaml` is not synced):
  1. world stack: `VLM_API_KEY` in `/opt/stacks/world/.env`, then
     `cd /opt/stacks/world && docker compose up -d --build` ([deploy](world/deploy.md)).
  2. add the `worldsmith:` entry from `config.yaml.example`'s `mcp_servers:`
     block to `data/config.yaml` (back it up first), then
     `docker compose restart gateway` in `/opt/stacks/hermes`.
  3. `docker exec hermes hermes tools list` should show
     `worldsmith` with its tools enabled.
  4. test in a **fresh** Telegram topic (`/topic`, or `/new`) — a long
     session anchors on the tools it has already used and may never reach for
     the new ones: "build a small stone well by the pond". Expect a photo and
     a critique, then "Place it?".
  5. nightly eval: the cron runs `data/scripts/hermes_eval.py`, which converge
     does not install — `cp scripts/hermes_eval.py scripts/hermes_eval_questions.json data/scripts/`
     (then `docker exec -u 1000 -e EVAL_ONLY=world_landmarks,world_build,world_design_loop hermes python3 /opt/data/scripts/hermes_eval.py`
     once with `REPORT_DIR=/tmp/evaltest` to see all three pass).

  **Code mode apply** (after its PR merges; converge syncs the skill with
  the worldgen library, SOUL.md, `sandbox/`, and creates
  `reports/world/gen` owned by the admin user):
  1. world stack: `cd /opt/stacks/world && docker compose up -d --build`
     (worldsmith's new tools, the `visible`/`collider` flags and collider
     fixes in the client).
  2. sandbox image: `cd /opt/stacks/hermes && docker build -t hermes-sandbox-world:latest sandbox/`
     (the build prints `numpy 2.5.5` from its smoke test). Optional — without
     it the library runs pure Python, coarser.
  3. back up `data/config.yaml`, then set `terminal.docker_image: hermes-sandbox-world:latest`
     (the key, its default and the container-recreate behaviour are cited in
     [the sandbox image](world/code-mode.md#the-sandbox-image); config.yaml.example has the commented
     line), then `docker compose restart gateway`. The next command recreates
     the persistent sandbox container from the new image (`/root` and
     `/workspace` carry over). Check: ask the agent to run
     `python3 -c "import numpy, skimage; print(numpy.__version__)"` — the
     approval guard will ask, which is fine interactively — or
     `docker ps --filter label=hermes-agent --format '{{.Image}}'`.
  4. `docker exec hermes hermes tools list`: worldsmith shows the four
     `*_from_file` tools.
  5. eval: copy the scripts again (step 5 above) and run
     `EVAL_ONLY=world_code_maze,world_creature` once. Test in a fresh
     Telegram topic: "build a 12x12 maze near the lookout using code".

  **Tools-not-templates apply** (after its PR merges): converge syncs the
  slimmed skill and deletes the old preset modules from
  `data/skills/homelab/world-builder/scripts/worldgen/` (its copy task never
  deletes, so a separate task removes them by name; check with `ls` there);
  `cd /opt/stacks/world && docker compose up
  -d --build` (worldsmith's anti-copy); copy the eval scripts to
  `data/scripts/` (step 5 above); `docker compose restart gateway` in
  `/opt/stacks/hermes`; test in a fresh topic.

  **build_from_code apply** (after its PR merges; converge syncs the slimmed
  skill + `references/REFERENCE.md`, SOUL.md, the world stack with
  `runner/`, and `scripts/`):
  1. `cd /opt/stacks/world && docker compose up -d --build` — builds
     `worldgen-runner:local` (numpy/scipy/scikit-image, same pins as the
     sandbox) and rebuilds worldsmith; creates the internal `world_worldgen`
     network. Check: `docker compose ps` shows worldgen-runner healthy;
     `docker exec worldgen-runner python -c "import urllib.request as u; u.urlopen('http://1.1.1.1', timeout=3)"`
     must FAIL (no route); `docker exec worldsmith python -c "import urllib.request as u; print(u.urlopen('http://worldgen-runner:8773/health').read())"`
     prints `{"ok": true, ...}`.
  2. eval: `cp scripts/hermes_eval.py scripts/hermes_eval_questions.json data/scripts/`
     (step 5 above), and in `data/config.yaml` (back it up first) add
     `script_timeout_seconds: 7800` under the existing `cron:` block (the two
     code-mode cases now get 1200 s each; the 3600 s default no longer
     covers a worst-case night).
  3. `docker compose restart gateway` in `/opt/stacks/hermes` (picks up the
     new skill text, SOUL.md and worldsmith's new tool list).
  4. `docker exec -u 1000 -e EVAL_ONLY=world_code_maze,world_creature -e REPORT_DIR=/tmp/evaltest hermes python3 /opt/data/scripts/hermes_eval.py`,
     then the bake-off (below) when there's an hour to spare. Test in a
     fresh Telegram topic.
  No `tools.tool_search` change: see "Tool deferral" below.
- **Tool deferral (why the skill spells out `mcp__worldsmith__…`)**: with ~55
  tools loaded, Hermes (at the pinned ref c4ad213, `tools/tool_search.py`)
  replaces every MCP and plugin tool in the model's tool list with three
  bridges — `tool_search`, `tool_describe`, `tool_call` — plus a name +
  one-line listing of the deferred tools. MCP tools are always deferrable
  (`is_deferrable_tool_name`: toolset `mcp-*`); `tools.tool_search.defer`
  only adds or removes *built-in* tools, and there is no per-server or
  per-tool "always load" key. The only switch is global:
  `tools.tool_search.enabled: off` (all 55 schemas eager on every turn —
  more prompt per turn on a model whose turns already take minutes, so not
  done). Runtime names are `mcp__<server>__<tool>` (`tools/mcp_tool_schema.py`),
  NOT the `mcp_<server>_<tool>` the docs and our skill used to say; a
  deferred tool must go through `tool_call` by that exact name, and a direct
  call fails with "'mcp_worldsmith_describe_world' is not a known tool
  name…" (a wasted turn plus a `tool_search` turn, every time — seen in the
  2026-11 code-mode transcript). So SKILL.md, SOUL.md and worldsmith's
  server instructions now give `tool_call(calls=[{"name":
  "mcp__worldsmith__build_from_code", ...}])` and name `tool_search` as the
  fallback. Hyphens in a server name become
  underscores: `portfolio-advisor` → `mcp__portfolio_advisor__*`.
  MCP tool calls time out after 300 s by default (`mcp_servers.<name>.timeout`
  overrides); build_from_code's worst case (60 s run + render + 90 s
  critique) fits.
- **Image generation** (MCP): `imagesmith` on ladybird `:8775`
  ([stacks/imagesmith](../stacks/imagesmith/docker-compose.yml)) exposes one
  tool, `mcp__imagesmith__generate_image(prompt, model, size, seed,
  previous_image)`. It renders through snibbly's llama-swap `:9292` (models
  `image-zimage` = Z-Image Turbo, generate only, best at text / sprites / pixel
  art; `image-klein` = FLUX.2 klein 4B, photos and **edits**), saves
  `reports/images/img-<time>-<hex>.png` (+ a `.json` with prompt and seed), and
  returns a `MEDIA:/opt/data/reports/images/<name>.png` line (Telegram photo),
  the tailnet link `https://ladybird.tail0e6756.ts.net:9123/images/<name>.png`,
  and the `name` to pass back as `previous_image` for "change it so that ...".
  The routing rules live in the tool description and server instructions (use
  this, not code/SVG/web search; one call, then wait), not only in a skill.
  **Straight to llama-swap, not litellm** (decided 2026-12-18): edits are
  multipart, the busy check needs llama-swap anyway, and 2-3 MB base64 per
  picture would bloat Langfuse; the cost is no Langfuse trace (imagesmith logs
  each render) and llama-swap's key in `stacks/imagesmith/.env`.
  **GPU sharing:** an image request unloads the agent model and a chat request
  mid-render unloads the image model, so the two fight (2026-12-18 test with a
  live Telegram chat: klein 225 s instead of ~20 s, and the chat's stream was
  cut once and retried). So imagesmith runs one render at a time (others wait
  up to 420 s), refuses renders 03:00-04:30 Mountain (nightly eval at 03:15),
  and the vision captioner skips its turn while an `image-*` model is loaded.
  The agent's own chat call is paused while it waits on the tool, so its turn
  never fights the render; other chat clients can't be seen in advance
  (llama-swap reports loaded models, not in-flight requests).
  MCP timeout 900 s (`config.yaml.example`), above queue wait + render.
  **Deploy** (after the PR merges and converge syncs the stack + creates
  `reports/images`): `LLAMA_API_KEY` in `/opt/stacks/imagesmith/.env`, then
  `cd /opt/stacks/imagesmith && docker compose up -d --build`; add the
  `imagesmith:` entry from `config.yaml.example` to `data/config.yaml` (back it
  up first) and `docker compose restart gateway`; `docker exec hermes hermes
  tools list` shows `imagesmith`.
- **World bake-off** ([`scripts/world_bakeoff.py`](../stacks/hermes/scripts/world_bakeoff.py)):
  8 hard build prompts (15x15 hedge maze, (3,7) torus knot on a star plinth,
  rainbow Klein bottle ~9 m, gyroid voxel cloud ~2000 cubes, walkable 20 m
  spiral staircase, 15 m minaret with battlement balcony + dome, low-poly
  sitting cat, standing horse) through the live agent, one at a time. Run
  on ladybird's host (it uses `docker exec`):
  `python3 /opt/stacks/hermes/scripts/world_bakeoff.py --label b1`
  (`--only maze,cat`, `--timeout 1500`, `--dry-run`). Assets are named
  `eval_<label>_<key>` (worldsmith sweeps them after an hour). Per prompt it
  streams the transcript to `<key>.jsonl.txt` (kept on timeout; the agent
  process inside the container is stopped with `pkill -f`), and records
  took_s, placed, the agent's summary, the gallery score / rounds /
  problems / contact sheet, the tool calls and each model turn's latency.
  Output: `reports/world/bakeoff/<label>/results.json` + `index.html`
  (`https://ladybird.tail0e6756.ts.net:9123/world/bakeoff/<label>/`), with a
  link per prompt to the matching showcase build Claude made
  (stacks/world/examples) for comparison. ~8 × up to 20 min: run it when
  nobody chats.
- **Service restart**: a narrow tool/skill with a fixed allowlist of unit names,
  not raw shell. Services on ladybird restart locally; snibbly services
  (llama-swap, vision) restart over SSH — the tool must know which host owns each.
- **Preview deploys**: the agent writes a site to a previews dir that a small web
  server (Caddy) serves, and hands back the URL. (Separate stack, TBD.)

## Telegram layout

Three places to talk to the one bot, each with a job:

- **DM** — interactive Operator chat. Topics are enabled (Bot API 9.4
  "Threaded Mode" turned on in BotFather, then `/topic` in the DM): each topic
  is an isolated session, which is the standing fix for long-session anchoring
  (a chat full of camera answers steering a 30B toward camera tools for every
  question). Start a topic per theme; `/new` still resets within one.
- **"Ladybird tasks" group** — the home channel (`/sethome` was sent there):
  cron output, gateway announcements and background-task updates land here.
- **"Ladybird Lab" group** — routed to the Lab profile (next section). Clean
  chats never see it; it never sees tools.

## The Lab profile — one gateway, two brains

One bot token, one gateway process; `gateway.multiplex_profiles` +
`gateway.profile_routes` (in the **Operator's** `data/config.yaml`) route the
Lab group's `chat_id` to the `lab` profile. Every unrouted chat falls through
to the Operator. Each profile has its own config, SOUL, skills, sessions and
memory — the isolation is structural, not prompt-level. (Feature shipped
upstream Jul 2026 as `profile_routes`; if the gateway logs an unknown-key
error on restart, the image predates it — rebuild from upstream.)

Bring-up (owner, on ladybird, in `/opt/stacks/hermes`):

```
# 1. create the Lab group in Telegram, add the bot, send one message in it,
#    then read the group's chat id:
cat data/channel_directory.json
# 2. create the profile and install its config + soul (examples are synced
#    into this dir by the converge):
docker compose run --rm gateway hermes profiles create lab
cp profiles/lab/config.yaml.example data/profiles/lab/config.yaml
cp profiles/lab/SOUL.md.example    data/profiles/lab/SOUL.md
docker compose run --rm gateway hermes -p lab tools disable terminal code_execution computer_use
# 3. in data/config.yaml: add the cron:/gateway: blocks from
#    config.yaml.example, with the real chat_id; then
docker compose restart gateway
# 4. verify: message the Lab group (expect the abliterated voice, and a
#    refusal-by-design if asked to touch HA); message the DM (Operator
#    unchanged). `hermes -p lab tools list` should show no shell toolsets.
```

The Lab model (`8b-abliterated`) lives in llama-swap's `ablit` group, so a Lab
conversation evicts whatever the `big` group had loaded — Operator replies
stall for one model-load (~tens of seconds) after Lab use, and vice versa. The
two brains time-share the GPU; that's the accepted cost.

## The dashboard profile: Hermes in the home dashboard

The home dashboard's chat has a Hermes mode. The browser only talks to the dashboard; the dashboard's
server calls the gateway's API server at `http://192.168.0.13:8642/p/dashboard` with that profile's
own key. No Tailscale change is involved.

By the owner's decision (2026-12-28) the LAN counts as trusted for now, so neither side has a login.
That is why the profile is narrower than the Operator:

| Tool | In the dashboard chat |
|---|---|
| Web search, memory | yes |
| Home Assistant | sensors, lights and plugs. `HASS_ENTITY_DENYLIST` hides camera settings, sirens, alarm switches and automations |
| Terminal, code | yes, in its own sandbox container: no host files, no `docker.sock`, 1 CPU, 1 GB. It does have network access, so it can reach other services on the LAN |
| File tools | off. Their writes are refused outside `HERMES_WRITE_SAFE_ROOT`; the terminal handles files in the sandbox |
| MCP servers, skills, browser, cron | off, to keep the context small |

A plain question costs about 4,300 input tokens of the 64k window (measured 2026-12-28).

Two traps when changing it:

- **Keep the `api_server` list explicit.** With no `platform_toolsets.api_server` entry, API callers
  get nearly every tool. That is true of every profile, including the Operator and Lab.
- **Keep `terminal.backend: docker`.** Unset means `local`, which runs commands in the gateway
  container next to `docker.sock` (root on ladybird). For the same reason, do not give Lab an
  `API_SERVER_KEY` without both of these settings.

Each profile checks its own `API_SERVER_KEY`: the dashboard's key is refused by the Operator and Lab.

Bring-up (owner, on ladybird, in `/opt/stacks/hermes`; done 2026-12-28):

```
# 1. create the profile, install its config, soul and HA plugin
docker exec -u 1000 hermes /opt/hermes/.venv/bin/hermes profile create dashboard
cp profiles/dashboard/config.yaml.example data/profiles/dashboard/config.yaml
cp profiles/dashboard/SOUL.md.example     data/profiles/dashboard/SOUL.md
mkdir -p data/profiles/dashboard/plugins
cp -r data/plugins/homeassistant data/profiles/dashboard/plugins/
# 2. data/profiles/dashboard/.env (chmod 600): the "dashboard profile" block of .env.example.
#    Secrets are not inherited from data/.env.
# 3. data/.env: API_SERVER_HOST=0.0.0.0, and an API_SERVER_KEY for the Operator
docker compose up -d --force-recreate gateway
# 4. /opt/stacks/dash/.env, then recreate the dashboard:
#      HERMES_BASE_URL=http://192.168.0.13:8642/p/dashboard
#      HERMES_API_KEY=<the dashboard profile's API_SERVER_KEY>
```

The converge syncs the examples but never touches `data/profiles/`, so copy them again after changing
them. The plugin is a copy too: refresh it when the Operator's is updated. For a few seconds after a
restart the API answers chats with `runtime_draining`; try again.

## Scheduled jobs — the thinking engine

The long-term value here is standing scans, not ad-hoc chat: cron jobs the
agent sets up itself (`/cron add "every morning at 7" "…"`, or just ask it)
that read the radio logs, camera archive and HA history and report to the home
channel. Jobs run unattended, so they get the smarter-but-slower model:
`cron.model: openai/big-30b-thinking` in `data/config.yaml` points every job
that doesn't pin its own model at the Thinking tune (same 30B weights as
coder, extended reasoning — and now 64k context in llama-swap, same full-MoE-
offload recipe as coder-30b, since an agent loop doesn't fit in 16k).

Mechanics worth knowing:

- Model resolution per job: per-job pin (`--model`/`--pin`) → `cron.model` →
  the profile default. Delivery default is the chat that created the job;
  `deliver: telegram` sends to the home channel ("Ladybird tasks").
- llama-swap group-swaps `big` members: a firing job evicts `coder-30b`, the
  next DM message swaps it back. Each swap costs a model load, so point heavy
  scans at quiet hours and batch them rather than scattering hourly one-liners.
- Jobs live in `data/cron/jobs.json`; `hermes cron list` / `/cron list` to
  audit what the agent has scheduled for itself.

## Morning briefing

[`scripts/morning_briefing.py`](../stacks/hermes/scripts/morning_briefing.py) sends one Telegram
message a day: weather, last night on the cameras, open doors and low batteries, and what is or
was down. It is a plain script. The model only condenses the camera descriptions, and if its
summary cites a time that is not in them, the latest events are listed instead. A source that does
not answer costs its own line, not the briefing.

It runs on whatever model is loaded, so it does not cause a swap. Converge does not install files
in `data/scripts/`, so set it up once, and repeat the `cp` when a script changes:

```bash
cd /opt/stacks/hermes && cp scripts/morning_briefing.py scripts/hermes_eval.py scripts/hermes_eval_questions.json data/scripts/
docker exec -u 1000 hermes python3 /opt/data/scripts/morning_briefing.py   # prints it, sends nothing
docker exec -u 1000 hermes hermes cron create "45 6 * * *" --script morning_briefing.py \
  --no-agent --name morning-briefing --deliver telegram --timezone America/Denver
```

## Network story

[`scripts/network_story.py`](../stacks/hermes/scripts/network_story.py) sends the last 24 hours on the house
network as one message, longer when something looks odd. Setup and limits: [netwatch.md](netwatch.md).

## Nightly eval — is the agent getting better or worse?

Every change to tools, skills, SOUL.md or the model can quietly break an answer
that used to work. [`scripts/hermes_eval.py`](../stacks/hermes/scripts/hermes_eval.py)
asks the live agent a fixed set of golden questions
([`hermes_eval_questions.json`](../stacks/hermes/scripts/hermes_eval_questions.json))
every night and grades the answers against ground truth fetched at eval time.

- **How a question runs:** `hermes chat -q … --format stream-json`, the same config,
  SOUL.md, skills and tools as Telegram. The JSONL stream gives the final answer and
  every tool called (the lazy loader's `tool_call` wrapper is unwrapped). The eval's
  sessions are deleted afterwards so they don't show up in `session_search`.
  The one difference from Telegram: the eval passes `-m openai/qwen4-35b`
  (`EVAL_PINNED_MODEL`) rather than using the `openai/current` default, because
  each judge call loads the judge model and an unpinned run would then follow
  it. Change the pin when the default model changes.
- **Ground truth:** vision-mcp (`tags`, `recent_events`, `timeline`) for camera facts,
  the HA REST API for device state, the radio-log JSONL for aircraft, or fixed facts for
  anchored history ("garbage truck 09:53, Wed Nov 11") that must stay answerable forever.
- **Grading:** rule checks first. These cover which tools were (not) called, a clock
  time within ±3 min (12/24 h aware), the right day (weekday, date or
  "yesterday"), a real callsign or state word, and regexes. Meaning-level
  criteria get **one** bounded judge call (coder-30b, temperature 0, JSON verdict), shown
  as *model-judged* in the report. A judge outage marks that check "–" rather than failing
  the agent.
- **First dry run (2026-11-12): 6/9.** The two genuine failures are the useful part. "Anything
  last night?" got `recent_events` noise ("4:00–4:10 AM: multiple car detections") instead of the
  caption `timeline`. "Aircraft in the last hour?" mixed real recent flights with stale claims.
  The third failure was the harness's fault (truncated ground truth), fixed before scheduling.
  **Fixes, same day:**
  - "Last night": the `recent_events` description and the camera skill had steered
    open questions there. Both now point at `timeline`, and unfiltered `recent_events` results
    carry a note redirecting to it.
  - Aircraft: the stream showed the radio-logs skill's `python3 - <<EOF` snippet **blocked by
    Hermes's approval guard** ("script execution via heredoc", with no user present to approve).
    The agent fell back to `tail` and guessed.
- **Rule for the harness: rules over the judge for anything countable.** coder-30b as
  judge mis-compared a ~60-callsign set and miscounted a time window, so the aircraft
  question uses `no_stale` instead: every callsign the answer names must be in the window.
  Live truth is fetched *after* the answer, widened by the run time. Every report keeps each
  tool call's input and output (⛔ marks calls the approval guard blocked), since the eval
  deletes its sessions.
- **Rule for skills: ship scripts as files, never inline.** The approval guard
  (`tools/approval_detection.py`) flags `python -c`/`-e` and `python <<` in cron and `-q`
  runs, and asks for approval in Telegram, but leaves `python3 <file>` alone. Skills now ship
  helpers under `skills/<cat>/<skill>/scripts/`, and the sandbox mounts
  `data/skills` read-only at `/opt/data/skills` (`terminal.docker_volumes`). The first one is
  `radio-logs/scripts/adsb_summary.py N` (last N minutes, midnight-safe).
- **Questions cover:** camera history (tags, captions, named days, an honest "no"),
  role knowledge (vision worker vs Frigate), routing (garage state → HA,
  aircraft → radio logs, never the cameras, service status → the `homelab-status`
  script), its name, and the world builder: "what
  landmarks are in the 3D world?" (worldsmith, names a real landmark) and
  "make something that feels like a slow, calm current … eval_vibe, just make
  it and place it" (must call `draw_curves`; ground truth = the asset is in
  the world with `created_by: "hermes"` and a `flow` part, read from the open
  world API at `WORLD_URL`). It also checks **built from scratch**: no part
  reuses stored geometry (a blob) of an asset Hermes didn't build (read from
  the open `/api/world`). It carries `"timeout": 1200` (per-question timeout,
  the larger of it and `EVAL_TIMEOUT` applies). The old mailbox / lighthouse /
  maze / cat build cases were retired with the spec and code-mode tools
  (2026-12). Why the long timeout: in the 2026-11 run world cases timed out
  at 720 s with model turns of 87, 136, 284, 334 and 335 s —
  coder-30b on the 2070S with MoE experts on CPU re-processes a growing
  prompt each turn — and even the one-call build loop is ~4–8 turns. The
  whole nightly run (~14 questions) can now exceed the cron's 1 h script
  limit in a worst case, so the live config sets
  `cron.script_timeout_seconds: 7800` (or `HERMES_CRON_SCRIPT_TIMEOUT`).
  **Timeouts are diagnosable:** every question's stream-json is written to
  `reports/hermes-eval/transcripts/<date>/<id>.jsonl.txt` as it arrives
  (each line stamped with `_t`, seconds since start; an `eval_timeout`
  line marks a kill), and a timed-out case still reports the tools it
  called before the kill and each model turn's latency ("model turns (s)"
  in the report; tool run time excluded). The gallery record is
  `/opt/data/reports/world/gallery.json` (same reports dir); "critique round"
  is skipped, not failed, when the vision model was down. That build really lands in the live world around 03:15 and
  shows up for everyone for up to an hour: worldsmith deletes `eval_*`
  assets it built an hour after it first sees them, so the eval needs no
  token and the name is free the next night. Before each world question the
  eval soft-removes that question's `eval_*` asset through worldsmith's
  `remove_asset` (restorable; no token in the eval), so a re-run or an A/B
  within the hour starts clean instead of finding last run's piece standing
  (on 2026-12-02 it ate the headroom under the 400 k world triangle cap and
  the next build was refused at placement). **A timeout kills the agent,
  not just the `hermes chat` it started:** the eval finds every process
  whose argv is `chat -q <that prompt>` and SIGKILLs it (and checks again
  before each later question). On 2026-12-03 a timed-out world_vibe agent
  kept calling coder-30b for 34 more minutes, sharing its one slot with
  world_fractal, which then timed out too. Each has a `why` saying what a
  failure means.
  Add one when a real conversation goes wrong: a failing question is the regression test.
- **Output:** `reports/hermes-eval/<date>.html` + `.json`, `latest.html` and
  `history.jsonl` (trend), served at
  `https://ladybird.tail0e6756.ts.net:9123/hermes-eval/latest.html`. The 2–4 line
  stdout summary (score, delta vs the last run, each failure's reason, link) is the
  cron delivery to the home channel.

Schedule (`--no-agent` = the script *is* the job, so no cron model swap):

```bash
docker exec hermes hermes cron create "15 3 * * *" --script hermes_eval.py \
  --no-agent --name hermes-eval --deliver telegram --timezone America/Denver
# one-off / subset:  docker exec -u 1000 -e EVAL_ONLY=garage_state hermes python3 /opt/data/scripts/hermes_eval.py
```

Live since 2026-11-12 as job `84b75d43c47d`. 03:15 is quiet: ~14 questions × 1–5 min each, the code-mode builds up to 20,
inside `cron.script_timeout_seconds: 7800` (default 3600 s; `HERMES_CRON_SCRIPT_TIMEOUT` overrides).

## Tool routing — the homelab map

Skills only load when a request matches their description, and the model
describes itself from its *loaded tool list* — which is mostly the ~66 Home
Assistant service domains. Left alone, Hermes calls itself a Home Assistant
assistant and routes everything there (2026-11-09: "who flew over the house?"
went to the vision archive; "what can you access?" listed only HA).

`stacks/hermes/SOUL.md` is the fix: a short identity + routing table (question →
source, with "not this" columns, and an explicit "cannot reach" list) that is
in the system prompt on every turn. The whole file is the prompt — no header
comments, every line costs context on every turn. **Keep the table in step
with reality** — add a row when a new data source or MCP server lands (and its
skill's description), drop rows for things that are removed.

**Git is the source of truth, and the owner is the only author.** The converge
copies `stacks/hermes/SOUL.md` → `data/SOUL.md` and `skills/homelab/` →
`data/skills/homelab/` (stacks role), so a change is PR → converge, then
`docker compose restart gateway` if it doesn't pick up on the next message.
A live edit on the box — by hand or by the agent — is overwritten on the next
converge and shows up in the `--check --diff` plan first, which doubles as the
"did the agent touch its own prompt?" check.

The agent does not get to change SOUL.md, in git or live, on purpose: it is
the text that tells the agent what it may not do, and the agent reads
untrusted input (mesh chat from strangers, camera captions, news). A
self-editable prompt turns one injected message into a permanent one. What the
agent learns belongs in its own memory under `data/`; if it thinks the map is
wrong it should say so in chat and the owner makes the PR.

If routing regresses, in order: fix the table row, sharpen the skill
description (user-phrased triggers + a "not this tool" line), sharpen the MCP
server's tool descriptions. Don't grow the prompt.

## Related

- `snibbly/etc/llama-swap/config.yaml` — the `coder-30b` and `big-30b-thinking`
  entries (both 64k, full MoE offload, `--jinja`) and the `8b-abliterated` Lab
  model.
- `snibbly/bench/` — tool-calling validation (`toolcall_test.py`) and the bench
  that proved the box stable enough for standing agent duty.
- `docs/langfuse.md` — where the agent's every model call is traced.
