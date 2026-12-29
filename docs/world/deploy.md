# World: deploy and testing

First start, updates, limits and dependencies, then what the tests cover.

Part of [the world docs](../world.md).

## Deploy

```bash
# converge syncs the files (stacks_whole_dirs) and creates data/ owned by thomas
cd /opt/stacks/world
# once: the write token (converge never touches .env; it is gitignored and
# the copy task doesn't delete). Keep a copy in Vaultwarden.
[ -f .env ] || { cp .env.example .env && sed -i "s/^WORLD_TOKEN=.*/WORLD_TOKEN=$(openssl rand -hex 32)/" .env && chmod 600 .env; }
docker compose up -d --build
curl -s http://127.0.0.1:8770/healthz
# {"ok":true,"version":1,"assets":13,...,"writes":"enabled","preview":"http://world-preview:8771"}
curl -s -o /tmp/p.png -w '%{http_code}\n' http://127.0.0.1:8770/api/preview/mushroom_house   # 200
docker exec world-preview node -e "fetch('http://127.0.0.1:8771/healthz').then(r=>r.json()).then(console.log)"
# gl should name SwiftShader
docker logs worldsmith 2>&1 | head -3
# world http://world:8770, writes on, critique vlm-8b @ http://192.168.0.19:8080/v1, previews -> /previews
# build_from_code's runner: healthy, reachable from worldsmith, cut off from everything else
docker exec worldsmith python -c "import urllib.request as u; print(u.urlopen('http://worldgen-runner:8773/health').read())"
docker exec worldgen-runner python -c "import urllib.request as u; u.urlopen('http://world:8770/healthz', timeout=3)"   # must FAIL
```

worldsmith (step 3) needs, once: `VLM_API_KEY=` in `.env` (copy the value of
`OPENAI_API_KEY` from `/opt/stacks/hermes/data/.env`; optional — without it
previews come without a critique), and the converge to have created
`/opt/stacks/hermes/reports/world` (owned by the admin user; if Docker got
there first it is root-owned and previews fail to save → `sudo chown
thomas:thomas` it). Then the Hermes side: docs/hermes.md "Scoped tools →
World builder".

Like radiolog, the images are built in place, so the stack is **not** in
`stacks_auto_up`. Re-run `up -d --build` after a change merges. Without a
`.env` the stack still starts; writes are simply disabled. Compose reads
`WORLD_TOKEN` through its own `.env` interpolation (`${WORLD_TOKEN:-}`)
instead of `env_file:`, because a required `env_file` fails `docker compose
config` (and CI) when the file is absent.

- **Dependencies:** `three` and `@dimforge/rapier3d-compat` are pinned in
  `package-lock.json` and served from `node_modules`. There is no bundler. The
  client is ES modules plus an import map. Renovate's npm manager is off
  repo-wide, so bump them by hand: `npm install three@x --save-exact`, run the
  smoke test, commit the lockfile.
- **Never run `npm install` in the control node's checkout.** The stacks role's
  copy task syncs the working tree, and a local `node_modules/` would ride
  along to the box. It's gitignored, but `copy` doesn't care.
- **Resources:** `world` 0.5 CPU, 256 MB. The server is idle except for file
  serving and the odd write; all world rendering and physics run on the
  client device. `world-preview` 1 CPU, 1 GB, used only while rendering
  thumbnails ([why](api.md#preview-thumbnails)). `worldsmith` 0.5 CPU, 256 MB (one Python process).
- **worldsmith dependencies:** `mcp` and `httpx` are pinned in
  `worldsmith/requirements.txt` (mcp 2.3 uses its own httpx2 fork, so httpx is
  listed separately). Bump by hand, run its tests, `up -d --build`.
- **Chromium updates:** `world-preview` takes whatever Chromium bookworm has
  at build time. `docker compose build --pull world-preview` picks up
  security updates.

### HTTPS (optional)

Plain http is enough for everything step 1 does: pointer lock, fullscreen and
touch. HTTPS only matters for installing it as a proper home-screen app.
Don't serve on `:8770` itself, because Docker already binds that port on every
interface. Use a different port:

```bash
tailscale serve --bg --https=8771 http://127.0.0.1:8770
# → https://ladybird.tail0e6756.ts.net:8771
```

The import map uses absolute `/vendor/...` paths, so serve the app at the
root of a port, not under a sub-path.

## Testing

- `cd stacks/world && npm test`: spec validator and resolver unit tests
  (including "the shipped seed world is fully valid") and API tests that
  start the real `server.mjs` on a free port with a temp `WORLD_DIR`: auth,
  validate, create/duplicate/replace/delete, the file on disk after a write,
  exactly one SSE version bump per write, hand edits still picked up, a
  broken `world.json` blocking writes, request limits, previews off without
  a renderer, and shooting: hits without a token that never write or bump
  the version, the per-request clamp and both rate limits, HP regen, the
  destroy write and its `destroy`-then-`world` event order, restore, GC by
  age / by size / periodically into `graveyard.jsonl`, restore from the
  graveyard, `WORLD_SHOOTING=off`. Timings come from the [shooting env vars](api.md#shooting), so
  regen and GC run in milliseconds. No browser or npm install needed. Runs
  in CI as **world tests**. Spec v2 (`test/spec-v2.test.mjs` + the blob
  tests at the end of `server.test.mjs`): every example validates and
  resolves under budget, v1 parts resolve with no new fields, each new type's
  geometry, counts (counted = generated), volume, bounds and fix-it errors,
  repeat modes, budgets, blob merge / missing blob, `resolvedKey`; server:
  inline data → blob + ref in `world.json`, immutable GET + 304, `?inline=1`,
  dedupe, POST `/api/blobs`, blob GC (unreferenced removed, referenced kept),
  graveyard keeps data inline and restore re-creates the blob, world budget
  refusal. The two GC timing tests ("GC by size", "GC also runs
  periodically") are flaky on Windows only, on master too.
- **Several worlds** (`test/worlds.test.mjs`): a data directory from before worlds existed is served
  unchanged as `main`, worlds don't see each other's assets or events, folders copied in by hand, moves and
  copies with mesh data and garbage collection running in both worlds, name clashes and missing landmarks,
  restoring from `world.json` and from the graveyard.
- **Admin pages:** the sign-in cookie, the gallery's preview caching and archived previews are in
  `test/worlds.test.mjs`. The pages themselves were driven with Playwright in headless Edge at 390 px
  (touch), 320 px dark and 1280 px, against a local server and the real `preview/render.mjs`: every action,
  a wrong token, a live change from another client, and the 3D client in two worlds.
- **Spec v2 in the browser (manual, done for the spec-v2 PR):** the six
  examples POSTed to a local server and walked in headless Edge: zero
  console errors; maze walls block the player (inside and outside), the
  entrance lets them in; the spiral stair climbs ~8 m; incremental reload
  keeps the maze's meshes when another asset changes; the Klein bottle and
  the gyroid shot to pieces (slabs / sampled cubes, debris faded to 0);
  previews of every new type rendered by the unmodified preview camera, and
  `preview.html?name=` on blob-backed assets.
- `python -m pytest stacks/world/worldsmith`: the MCP tools against a fake
  world API and a fake vision model (needs `mcp>=2`, `httpx`, `pytest`):
  JSON-string specs, validate/place/409, the create budget, ownership and
  `force`, soft remove + restore, the contact sheet request + `MEDIA:` line,
  validate-before-render, the single-view fallback, the critique request
  shape (JSON mode, low temperature, intent + brief + rubric), forgiving
  critique parsing and the plain-text fallback, the no-JSON-mode retry,
  fail-soft paths, preview rounds and the stop after 2 fix rounds, brief
  save/reuse/`get_asset`, the gallery page (escaping, statuses, seed assets
  left out, pruning exemption), `compare_previews`, the eval sweep, the
  rebinding guard. Runs in CI in the **vision pipeline tests** job (the
  repo's pytest job).
- **worldsmith end to end (manual):** the real server + the Edge renderer +
  `python worldsmith/worldsmith.py` (with `WORLD_URL`, `WORLD_TOKEN`,
  `WORLDSMITH_PREVIEW_DIR`), driven by an `mcp` client through describe →
  validate (bad, then good) → render_preview → place → `/api/world` →
  409 → refused remove of a seed asset → remove → restore. Done for the
  step-3 PR, including the eval sweep with a 2 s TTL and the Host guard.
  The design-loop PR repeated it with `WORLDSMITH_RENDER_URL` pointed at a
  local `preview/render.mjs` on headless Edge and `VLM_URL` at a stub that
  logs what it receives and answers canned JSON (the real vision model needs
  the LiteLLM key, which stays on the box): 3-view and 4-view sheets of the
  seed `mushroom_house`, a weak 3-part tower and a 10-part lighthouse, read
  back by eye (labels, framing, top view orientation); the stub saw one
  1160×384 image per critique and two in `compare_previews`; brief saved and
  returned by `get_asset`; unknown view and invalid spec errors; every
  `json` example in the skill validated and rendered; the gallery page
  screenshotted at desktop and phone widths in Playwright.
- `python -m pytest stacks/hermes/scripts/test_worldgen.py`: the code-mode
  toolkit, every SDF / noise test twice (numpy + scikit-image, and forced
  pure Python), budgets, rotations against three.js's convention, every
  worked example in `SKILL.md` run as a file, a grep of the whole skill for
  benchmark subjects and presets, and — when node is on PATH (CI runners
  have it) — toolkit output run through the real `spec.js` validator with
  its triangle / instance counts compared to the library's estimate.
  `stacks/world/examples/gen/test_recipes.py`: the reference recipes (maze
  perfection, creatures, buildings, named surfaces), the showcase
  generators regenerating byte-identical, and every recipe through
  `spec.js`. worldsmith's tests cover the file
  tools: name variants, traversal and symlink refusal, size cap, fix-it
  errors, preview-before-place by content hash, the generator link, gen/
  pruning and the eval sweep removing generated files.
- **Code mode end to end (manual, done for the code-mode PR):** local world
  server + Edge renderer + worldsmith with a temp dir as `/reports/world`,
  `VLM_URL` at a logging stub (the real vision model needs the LiteLLM key
  on the box), the library `__main__`s and two agent-style scripts writing
  into `gen/`, an MCP client running validate_file / preview_from_file /
  place_from_file for a maze, Menger sponge, fern, Lorenz trail, conch,
  castle, cat and horse (all placed; refusals for `../secret`, `/etc/passwd`,
  `a/b`); contact sheets read back by eye. In headless Edge: the creatures'
  meshes drawn and their invisible colliders not; walking square into the
  horse and the cat statue stops the player at body half-width + capsule
  radius, an oblique walk slides along the body; the horse shot to pieces
  (6 slabs, faded to 0), zero console errors.
- **Preview renderer (manual):** with the server running, start
  `CHROMIUM=<chrome or msedge path> WORLD_URL=http://127.0.0.1:8770 PORT=8771
  node preview/render.mjs`, run the server with
  `PREVIEW_URL=http://127.0.0.1:8771`, and fetch `/api/preview/<name>`. This
  was verified with headless Edge on SwiftShader for the step-2 PR; the
  Debian-Chromium container itself is checked by the deploy steps above.
- **Browser smoke test (manual):** run `WORLD_DIR=/tmp/w node server.mjs`,
  then drive it with Playwright. The client exposes `window.__world` (scene,
  physics world, player, controls) for this. It is not an API. Things worth
  checking: assets build, dynamic crates settle, walking/jumping/flying move
  the player, an edit to `world.json` shows up live, the error panel names a
  broken asset, and touch controls work at a phone viewport. This was verified
  for the first PR in headless Edge, desktop and phone-landscape. For
  shooting, `__world.shoot()` fires one projectile from the camera and
  `__world.shotsFired` / `hitsSent` / `debris` show what happened. The
  shooting PR checked: projectiles, held mouse auto-fire, a shot crate moves,
  an asset shot to 0 HP explodes in two open clients at once, a pushed crate
  stays put across the destroy and restore reloads, restore, and a held
  SHOOT button (real CDP touch events) at 844×390.
