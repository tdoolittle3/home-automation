# World: code mode

Generator scripts and the isolated runner. Hermes no longer writes scripts itself, but its current tools run on this machinery.

Part of [the world docs](../world.md).

## Code mode

> **Retired from Hermes (2026-12):** the agent builds with [draw_object](objects.md),
> [draw_curves and grow_fractal](curves.md) and [build_sdf](sdf.md) instead.
> build_from_code and the file tools remain in worldsmith as internal helpers
> (those tools run through the same runner, validation and preview path); this
> section documents that machinery.

Hand-writing coordinates is where a local model fails most: the live eval's
"impressive lighthouse" came out with 5 parts, and a maze is 200+ walls no
model types reliably. Code mode lets the agent write an **algorithm** instead:
a short Python script that computes the geometry and emits one spec.

### Code mode: build_from_code

```mermaid
flowchart TD
  h["Hermes calls<br/>build_from_code"] --> chk{"worldsmith:<br/>static check"}
  chk -->|refused| fix["Fix-it errors<br/>back to Hermes"]
  chk -->|passes| run["worldgen-runner<br/>runs the script, isolated"]
  run -->|traceback| fix
  run -->|spec| val{"Validate +<br/>anti-copy"}
  val -->|fails| fix
  val -->|passes| sheet["Contact sheet,<br/>vlm-8b score"]
  sheet -->|"place=true and score 5+, or force"| placed["Placed in the world"]
  sheet -->|otherwise| next["Preview, critique<br/>and next step to Hermes"]
```

**Why** (2026-11 diagnosis of the live code-mode evals, 0/2 at 720 s and a
1200 s bake-off timeout): each coder-30b turn on the 2070S took 87, 136,
284, 334, 335 s — growing with the context, since the MoE experts run on
the CPU and each turn re-processes the prompt — and the file flow (write
the script, run it, preview by name, place by name) needed 8–12 turns. On
top, the model called `mcp_worldsmith_*` names that don't exist (the
runtime names are `mcp__worldsmith__*`, deferred behind `tool_call` —
docs/hermes.md "Tool deferral"), and wrote the script with the gateway's
`write_file` to `/opt/data/reports/world/gen/` where its sandbox command
never ran it. When a script did run, its "maze" was `(i + j) % 3 == 0` —
a decorative pattern, not an algorithm. `build_from_code` makes one build
round one model turn with no paths at all, and the slimmed skill (8 KB, was
27.6 KB) asks for a PLAN that names the algorithm first.

The result is text, not JSON: `BUILT <name>: N parts, W x H x D m; PLACED…`
or `FAILED at <check|run|spec|validate|preview|place>: <error>` with the
trimmed traceback (the model's own frames + the raising one + the
exception; paths shortened to `<name>.py` / `worldgen/<module>.py`), then
the `MEDIA:` line, the critique and `next:`. `place=true` places from
`WORLDSMITH_PLACE_MIN_SCORE` (5) up or with `force=true`; a name the agent
already built is replaced (update), anyone else's is refused. Without
`place`, `place_from_file(name)` places exactly the last build (its
spec_hash matches, so no re-render). The code is kept as `gen/<name>.py`
and on the gallery (`<name>.gen.py.txt`), which is what the eval's
`own_code` check reads. The `*_from_file` tools (script run in the agent's
own sandbox) still work, as the fallback when the runner is down.

### Runner security

`worldgen-runner` (stacks/world/runner, `worldgen-runner:local`) executes
model-written code, so it gets nothing worth taking and nowhere to go:

- **Network:** only on the compose network `worldgen`, declared
  `internal: true` — Docker gives it no gateway, so no internet, no LAN, no
  snibbly, and not the world server or the renderer (they're on `default`
  only). Its one neighbour is worldsmith, whose MCP port refuses requests
  from the runner's address (`DenyPeers` middleware, address re-resolved
  from the name `worldgen-runner` every 30 s), so the code can't call the
  build tools itself. No published ports. (`network_mode: none` would also
  cut worldsmith off, and giving worldsmith the docker socket to
  `docker run --network none` per job would make it root-equivalent.)
- **No secrets:** no `env_file`, no WORLD_TOKEN or VLM key; the script's
  own env is rebuilt from scratch (PATH, PYTHONPATH=toolkit, WORLDGEN_OUT,
  HOME/TMPDIR = its job dir).
- **Filesystem:** read-only rootfs; a 64 MB tmpfs `/tmp` for job dirs
  (deleted after every job); the toolkit mounted read-only from
  `/opt/stacks/hermes/data/skills/homelab/world-builder/scripts/worldgen`
  (the live skill converge syncs, so a toolkit change needs no rebuild).
  The reference recipes aren't in the image or the mount.
- **Process:** uid 10001, `cap_drop: ALL`, `no-new-privileges`,
  64 pids, 1 CPU, 1 GB (cgroup; `deploy.resources.limits`). Per job: one at a time, 60 s
  wall clock (`WORLDSMITH_RUN_TIMEOUT_S`), then the whole process session
  is killed, RLIMIT_AS 1.5 GB / CPU / 16 MB file size, and afterwards every
  other process of uid 10001 is killed too (a double-forked leftover can't
  tamper with the next job). Spec output is capped at the world's 4 MB.
- **Before it runs:** worldsmith parses the code (`ast`) and refuses
  syntax errors and any import from `worldgen` that isn't a toolkit module
  (the old presets) or from `recipes`, including `importlib` strings.

Tests: `stacks/world/runner/test_runner.py` runs the real runner (subprocess,
no Docker: good script, crash, timeout, oversize, wrong name, env without
secrets, HTTP protocol) and checks these compose/Dockerfile settings;
`stacks/world/worldsmith/test_worldsmith.py` covers build_from_code against
a fake runner, world and VLM.

### The file flow (older, still supported)

```mermaid
sequenceDiagram
  participant H as Hermes
  participant S as Sandbox container
  participant W as worldsmith
  participant A as World API
  H->>S: write and run gen/x.py
  S->>S: toolkit writes gen/x.spec.json
  H->>W: preview_from_file("x")
  W->>W: validate, contact sheet, vlm-8b score
  W-->>H: preview and critique
  H->>W: place_from_file("x")
  W->>A: POST /api/assets
```

**The toolkit** lives in the skill:
`stacks/hermes/skills/homelab/world-builder/scripts/worldgen/` (converge
installs it into `data/skills/homelab/`, which the sandbox mounts read-only
at `/opt/data/skills`, and worldgen-runner mounts read-only at the same
path). Small, documented modules of **tools** — the agent
supplies the subject, the numbers and the formulas:

| Module | What |
|---|---|
| `spec` | part constructors, `asset()`, `write()` (rounds to 3 decimals, checks the [budgets](spec.md#budgets) **before** worldsmith sees it, exits with fix-it text, keeps the script beside the spec), colours, rotations (`align_y`, `frame`, `segment`) in three.js XYZ order, `split_mesh` for meshes over the per-part cap |
| `geometry` | `parametric_surface(f(u, v), ranges, res)` for the agent's own formula, `heightfield(h(x, z))`, `sample_curve(f(t))`, `resample`/`fit` (arc length, ≤ 2000 points, scaled into a box); `mesh_from_arrays` (splits over 20 000 triangles), `tube_from_points` (resampled under the point *and* triangle caps), checked `lathe` / `extrude_polygon`; vertex transforms (translate, scale, rotate, rotate_axis, mirror with winding fix, matrix, merge, ground, normalise); `ring` / `grid_points` / `scatter` positions |
| `blob` | SDF modelling: sphere, ellipsoid, capsule (tapered), rounded box, cylinder, cone (frustum), torus, and `custom(fn, lo, hi)` fields; smooth union / subtraction / intersection; marching cubes (pure-Python surface nets fallback), decimation to a triangle budget, colour per source piece or by function, invisible colliders from the source pieces ([below](#blob-meshes)) |
| `lsystem` | rewriter (deterministic or seeded-stochastic rules) + 3D turtle for the agent's own axiom and rules -> plain segments/tips, `to_parts` as instances |
| `noise` | seeded value / Perlin (2D/3D, numpy-array-safe, so usable inside blob fields) / simplex 2D, fbm, ridged, `rng(seed)` |
| `grid` | a 2D cell grid the agent's algorithm fills: rect/line/disc, neighbours, flood fill, connected regions -> `extrude` part or instance positions |
| `color` | palettes from hue maths (analogous, triad, tetrad, split, complement, monochrome), gradients/ramps, shade, jitter |

### Code mode: tools, not templates

Until this change the library also shipped finished objects —
`creatures.animal("cat")`, `architecture.lighthouse()`, `maze.maze_spec()`,
a Klein bottle, a gyroid, named fractals — and the live eval showed the
agent doing exactly what that invites: "build a cat" became
`creatures.animal("cat")`, "build a maze" became `maze.maze_spec(...)`, and
an earlier round rebuilt the showcase Klein bottle triangle for triangle
(the same 6 184 triangles; most likely through `get_asset` on that asset).
That measures nothing of the local model's own design ability, which is the
point of the exercise. So: **the agent gets tools to create shapes, and no
shapes to copy from.**

- The skill's toolkit is subject-agnostic. The finished objects moved to
  **reference recipes** in `stacks/world/examples/gen/recipes/` — not under
  `stacks/hermes/skills/`, so converge never puts them in the agent's skills
  dir or sandbox. They regenerate the showcase specs byte for byte and serve
  as human reference / bake-off baselines.
- `SKILL.md` teaches **method**: study the subject (silhouette, proportions
  in numbers, characteristic features, written into the brief), decompose,
  pick a technique, write the script, preview, read the critique, edit the
  code. Its worked examples show techniques on deliberately abstract
  subjects (a pebble stack in SDF, an invented ribbon formula, an L-system
  with made-up rules, a noise boulder, a random-walk grid) — no benchmark
  subject (maze, knot, Klein bottle, gyroid, stair, minaret, any animal,
  ...) appears anywhere in the skill; `test_worldgen.py` greps the whole
  skill tree for them, and runs every worked example.
- [Anti-copy](#anti-copy) in worldsmith, and an originality check in the
  nightly eval (docs/hermes.md "Nightly eval").

What went where (borderline -> removed):

| Was in the toolkit | Now | Why |
|---|---|---|
| `spec` (parts, budgets, write, colours, rotations) | toolkit | generic bookkeeping |
| `surfaces.param_mesh`, `heightfield` | toolkit `geometry` | the agent supplies f(u, v) / h(x, z) |
| `curves.resample`, `fit` | toolkit `geometry` | generic curve handling; `sample_curve(f(t))` added |
| `patterns.ring`, `scatter` | toolkit `geometry` | positions, no subject |
| `fractals.lsystem`, `turtle` | toolkit `lsystem` (`expand`, `turtle`, `to_parts`) | the engine; rules come from the agent |
| `blob` primitives, ops, meshing, colliders | toolkit `blob` (+ cylinder, cone, custom fields) | SDF modelling tools |
| `blob.snowman()` | recipe (`recipes/creatures.py`) | a finished object; replaced by an abstract `demo()` |
| `creatures` (quadruped/biped/bird/fish templates, cat/horse/dog/giraffe/fox/penguin/robin/goldfish presets) | recipe | templates are the copy problem itself; "cat" is a benchmark prompt |
| `architecture` (tower, lighthouse, castle wall, temple, bridge) | recipe | finished buildings; "lighthouse" is a benchmark prompt |
| `maze` (backtracker, Prim's, `maze_spec`) | recipe | a maze is a benchmark prompt: the agent writes the carving itself; the toolkit's `grid` gives it storage, flood fill and extrusion |
| `fractals.menger_*`, `sierpinski_*`, `FERN`/`TREE`/`BUSH`, `fractal_spec` | recipe | named fractals and named plants |
| `surfaces.torus`, `klein`, `mobius`, `seashell`, `wave_terrain`, `terrain_colors`, `gyroid`, `surface_spec` | recipe | named formulas: the agent writes the formula |
| `curves.lorenz`, `torus_knot`, `lissajous`, `helix`, `rose`, `spiral`, `curve_spec` | recipe | named curves (knot = benchmark) |
| `patterns.phyllotaxis`, `galaxy`, `spiral`, `pattern_spec` | recipe | named patterns |
| `noise`, `grid`, `color` | toolkit (new) | generic engines the removed presets used to hide inside them |

### Anti-copy

worldsmith (`stacks/world/worldsmith/worldsmith.py`):

- `get_asset(name)` returns the full spec only for assets with
  `created_by: "hermes"`. For anything else (seed world, showcase,
  hand-made) it returns name, role, creator, and the server's summary
  (parts, triangles, instances, `at`, `size`, `bbox`) — no parts, no blob
  refs. `force=true` (the user asked to change that exact asset) returns
  the stored spec with a note that it may only go back to `update_asset` for
  the same asset. `describe_world` / `list_assets` never carried geometry
  (tested).
- Every spec-taking tool refuses a spec that **reuses another asset's
  stored geometry**: worldsmith reads the stored world (`GET /api/world`),
  collects the blob hashes of every asset not built by Hermes (plus the hash
  of any inline bulk data over 1 KB, the server's blob threshold), and
  checks each part of the new spec — a `blob` ref, or the sha256 of its
  inline bulk fields computed exactly like `server.mjs` `blobText` (spec.js
  `BULK_KEYS` order, JSON with whole floats as ints; a test checks it
  against node). Pasting the vertices inline therefore fails the same way
  as copying the ref. The refusal: `"this spec reuses another asset's
  geometry: build it yourself"`, per-part errors naming the source asset,
  and a `next` saying to design it from scratch. A forced update of a
  non-Hermes asset may keep that asset's own geometry. The check fails open
  if the world document can't be read (the write fails anyway then).

**worldsmith's file tools** take only the asset **name**; the path is built
by worldsmith (`PREVIEW_DIR/gen/<name>.spec.json`) and checked: the asset-name
regex (no `/`, no `..`), the file must be a regular file (symlinks refused,
opened with `O_NOFOLLOW`) that resolves inside `gen/`, at most
`WORLDSMITH_MAX_FILE_BYTES` (4 MB = the world server's request limit; a
bigger file could never be placed). Why so strict: model-run code can write
that directory, and worldsmith holds the world token — a symlink to
`/proc/self/environ` must never be read back into an error message. Errors
come back as fix-it text aimed at the script ("no /reports/world/gen/x.spec.json:
run your script first (python3 /reports/world/gen/x.py) ...", "fix your
script ... so these errors go away").

| Tool | What |
|---|---|
| `validate_file(name)` | the world's validation of the file, plus its summary |
| `preview_from_file(name, intent, brief, views)` | `render_preview` of the file; `next` says to edit the **script**, rerun it and preview again while the score is below 7 |
| `place_from_file(name, intent, brief)` | places it (`created_by: "hermes"`); if this exact version (content hash) wasn't previewed yet, previews + critiques it first and returns the picture and score with the result |
| `update_from_file(name, force)` | full replace of an asset you built from the re-generated file |

The script itself is copied next to the previews as `<name>.gen.py.txt`
(`.txt` so nginx shows it instead of downloading it) and the gallery card
links it as **generator**. worldsmith keeps the newest
`WORLDSMITH_GEN_KEEP` (100) spec files in `gen/`; the eval sweep deletes a
swept `eval_*` asset's generated files so the next night must generate
again. The hand-written JSON path is unchanged for small things.

### Blob meshes

`blob.Blob` sums signed-distance primitives with polynomial smooth-min
(`k` = how far a blend reaches, in metres), samples the field on a grid and
meshes the zero surface: scikit-image's marching cubes when the sandbox has
numpy + scikit-image, else a pure-Python **surface nets** mesher (one vertex
per sign-changing cell, one quad per sign-changing edge; closed surfaces, a
coarser default grid). Vertex clustering then brings it under a triangle
budget (default 3000-3500 for an animal, ~100 KB of JSON): the facets it
leaves are the low-poly look. Each face takes the colour of the primitive
nearest its centroid; a colour may be a function of position (a pale belly,
bands, speckle from `noise`).

**Colliders from the source primitives.** A marching-cubes mesh as a trimesh
collider would work for a static asset but is thousands of triangles of
physics for a cat, and a dynamic one would get one convex hull of the whole
animal. So `blob.parts()` emits the mesh with `"collider": false` and one
invisible primitive part (`"visible": false`) per blob primitive: spheres,
ellipsoids (a scaled sphere, which main.js already turns into a hull),
capsules as cylinders, boxes. Details (ears, eyes, whiskers) opt out with
`collider=False`; a torus has no primitive and relies on the rest. That
needed two small spec fields, which any part can use (`spec.js`):

| Field | Meaning |
|---|---|
| `visible: false` | collider only: built (and colliding) but not drawn, no debris when shot. Its volume doesn't count toward HP / mass (it stands in for a visible part's volume) |
| `collider: false` | looks only: drawn, no collider (also for leaves, star dust; doesn't count toward a dynamic body's collider cap) |

Both false is an error; a dynamic body needs at least one collider.

**Timings** (measured on the recipes, which use the same meshing; Windows
desktop, Python 3.12, whole `__main__` run including interpreter start;
numpy 2.5.5 + scikit-image 0.26.0 vs pure Python):
maze/castle/fern/Lorenz/seashell/Menger 0.1-0.4 s either way; cat 1.3 s vs
1.9 s, horse 1.4 s vs 2.4 s, giraffe 0.9 s vs 1.5 s. The pure path is
coarser (34-40 cells along the longest side instead of 72-96: ~2.7-3.1 k
instead of ~3.7 k triangles after clustering; the cat's nose and the thin
tail tip get lost) but still reads as the animal. The Hermes sandbox
container is a different machine; expect the same order of magnitude.

### The sandbox image

The default sandbox image (`nousresearch/hermes-sandbox:desktop`) has Python
3.13 but no numpy / scikit-image. `stacks/hermes/sandbox/Dockerfile` is that
image (pinned by release tag + index digest) plus pinned numpy, scipy and
scikit-image, nothing else. Hermes's config key is **`terminal.docker_image`**
(hermes-agent at the pinned ref c4ad213: `hermes_cli/config_defaults.py`
line 337 `"docker_image": DEFAULT_SANDBOX_IMAGE`, line 13
`DEFAULT_SANDBOX_IMAGE = "nousresearch/hermes-sandbox:desktop"`; the docker
backend recreates its persistent sandbox container when an explicitly set
image differs from the running one, `tools/environments/docker.py` lines
938-971, keeping `/root` and `/workspace`, which are host directories; the env var `TERMINAL_DOCKER_IMAGE` is the same setting). It is
built locally like hermes-agent and set by hand; steps in docs/hermes.md
"World builder". Without it everything works on the pure-Python path.
