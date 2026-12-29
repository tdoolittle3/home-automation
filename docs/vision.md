# Vision pipeline — second-stage camera analysis on snibbly

A deeper detection/classification stage for the Frigate cameras, running on snibbly's
GTX 1050 Ti (GPU 1). Frigate stays the real-time motion detector; this pipeline is for what
Frigate misses (its 300×300 SSDLite detector skips plenty — raccoons, notably) and for what it
can't do: re-identifying recurring cars/people/animals and custom tagging, browsable in its own
web view.

**Status: Phases 0–3 are live.** Every ingested frame gets detection, embeddings, entity
clustering and tag scoring; events get [captions](#captions-vision-captioner), a
[web view](#the-web-view-vision-web-8099) and [agent search](#agent-search-vision-mcp). Only the
two outdoor cameras are covered; the indoor `simplicam` is left out on purpose.

## The plan

| Phase | What | Status |
|---|---|---|
| 0 | Hand GPU 1 to vision (drop the 4B LLMs), validate an sm_61 runtime | **done 2026-10-20** |
| 1 | Ingest worker: MQTT fast path + recordings sweep, frame sampling, job queue | **done 2026-10-20** |
| 2 | Detection (YOLO11s), embeddings (CLIP), entity clustering, zero-shot + manual tags | **done 2026-10-21** |
| 3 | Web view: event browser, entity pages, tag management (FastAPI + htmx, on snibbly) | **done** |
| 4 | Kuma monitor, backfill, ops polish | — |

```mermaid
flowchart LR
  ev["Fast path:<br/>Frigate events"] --> worker["vision-worker<br/>samples frames"]
  sweep["Sweep path:<br/>continuous recordings"] --> worker
  worker --> an["Analyzer, GPU 1<br/>YOLO + CLIP"]
  an --> db[("SQLite<br/>events, entities, tags")]
  db <--> cap["vision-captioner<br/>vlm-8b, GPU 0"]
  db --> web["vision-web :8099"]
  db --> mcp["vision-mcp :8097"] --> hermes["Hermes"]
```

Two ingest paths feed one database, each event marked by source:

* **Fast path** — subscribe to `frigate/events` on ladybird's Mosquitto; on event end, pull the
  full-resolution clip (HLS, `http://192.168.0.13:5000/vod/event/<id>/master.m3u8`, never `clip.mp4`:
  [why](gotchas.md#frigate) — the record stream:
  driveway 2688×1520 H.265, backyard 2MP; snapshots are detect-stream res and not worth
  analyzing) and sample frames densely around the event — 2 fps, capped at
  `[events] max_frames` (120) per event. Frigate holds an event open for as long as a parked
  car stays tracked (hours), so a long event gets a lower fps spread over its whole span; before
  the cap, single events reached 10–20 GB of JPGs and filled snibbly's disk (2026-11-12).
  It filled again on 2026-12-20 (393 GB from three parked-car clips that ffmpeg sampled far
  past the requested fps), so there are now three more stops: ffmpeg gets a hard file limit
  (`-frames:v`, 4× `max_frames`) and a failed sample's folder is deleted; the daily retention
  pass also removes event folders no `frames` row points at plus stale `data/tmp` dirs, once
  untouched for `[storage] orphan_grace_hours` (24); and the event/sweep job runner holds its
  queue while free space is under `[storage] min_free_gb` (50), resuming by itself. The
  host-level alert is `snibbly-disk-guard` ([snibbly.md](snibbly.md#disk-guard)).
* **Sweep path** — periodically pull the continuous recordings (retained 1 day at full quality)
  and sample **keyframes only** — no full decode — running detection on everything, Frigate's
  opinion not required. Keyframe spacing is each camera's GOP, and it isn't 1 s everywhere:
  measured 2026-11-23, the driveway's keyframes come every ~1.25 s and the SimpliCam's every 2.0 s.
  So ffmpeg names each keyframe by its real presentation time
  (`-frame_pts 1 -enc_time_base 1/1000` → `pts<ms>.jpg`) and `analyzer.frame_ts` turns that back
  into a timestamp. Until 2026-11-23 the sweep assumed one keyframe per second and stamped
  keyframe *n* as `chunk start + n` s. That squeezed every sweep timestamp toward the start of
  its chunk, by ~20% on the driveway; sweep frames and events stored before the fix carry those
  compressed times. A longer GOP only means fewer sweep frames (one every 2 s from the
  SimpliCam). Measure a camera's GOP with
  `ffprobe -v error -skip_frame nokey -select_streams v -show_entries frame=pts_time -of csv=p=0 -read_intervals %+10 <url>`. Where detections cluster in time, the sweep creates its own events. Downtime is
  caught up from the retention window, which a live-RTSP tap could not do.

## How it runs (Phase 1)

One systemd service on snibbly, `vision-worker`, user `vision`
([unit](../snibbly/etc/systemd/system/vision-worker.service),
[worker](../snibbly/vision/vision_worker.py)). Config at `/etc/vision/config.toml`
([tracked copy](../snibbly/etc/vision/config.toml)) — read once at startup, so restart after
editing. No secrets: the Frigate API and Mosquitto are unauthenticated LAN services.

```bash
curl http://192.168.0.19:8098/            # health + queue depth + sweep lag + counters
sudo journalctl -u vision-worker -f       # one line per event sampled / sweep chunk done
```

Layout on the box: `/opt/vision/venv` (uv Python 3.12 + paho-mqtt; Phase 2 adds torch),
`/opt/vision/vision_worker.py`, and `/opt/vision/data/` (vision-owned) holding `vision.db`
(SQLite, WAL) and `frames/events/<camera>/<event_id>/*.jpg`. Everything flows through a jobs
table in the DB — queue survives restarts, event jobs outrank sweep jobs, failures retry on a
backoff then park as `error`.

**Which cameras.** `[frigate] cameras` is the whole list the pipeline touches: those cameras are
swept, their MQTT events are taken, and only they appear on the web view, in captions and in
the agent's tools. The indoor camera (`simplicam`) was taken out on 2026-12-16 — Frigate still
records it; vision ignores it. See [Dropping a camera](#dropping-a-camera).

**Events Frigate announces but doesn't keep.** Frigate publishes an MQTT `end` for every track,
then stores only some of them; for the rest its API answers 404 forever. The worker used to
retry those for an hour and park them as `error` — 30 % of all Frigate events in a week. Now
they get status `discarded`. The MQTT message says which they are: in a 30-minute listen
(2026-12-16) every `end` with `has_clip` and `has_snapshot` both false was a 404 afterwards and
every one with them true was stored, so those are marked `discarded` on arrival and nothing is
fetched. As a backstop, an event Frigate still doesn't have `discard_after_secs` (120) after it
ended is discarded too. The web view hides discarded events unless asked
(`status: not kept by Frigate`), and the `events_discarded` counter on `:8098` counts them.
Old rows are relabelled the same way on the first start after the change. `error` is left
for real failures (ffmpeg, network), and the event page shows the error text.

Verified at deploy (2026-10-20): a real driveway car event sampled to 2688×1520 frames
(record-stream resolution — the whole point), sweep chunks each yield 1199 keyframes
(1/s exactly) and take ~2 min of mostly-network time, and steady-state sweeping costs ~12 min
of wall-time per hour. Sweep frames are counted and **discarded** until Phase 2's detector
decides which are worth keeping (`keep_frames = false`); event frames are kept 30 days, future
sweep keepers 7 (retention sweep runs daily).

Operational facts that bit once already:

* **Snibbly is on WiFi** (`wlo1`; `eno2` is unplugged). The 2026-10-20 evening "outage" — box
  unreachable for hours, no crash evidence — was almost certainly a wireless drop, and the sweep
  streams gigabytes per hour over that link. Cable it. It also crowds out the SimpliCam, which is
  on the same 2.4 GHz channel ([cameras.md](cameras.md#simplicam-not-dahua)).
* The worker's `:8098` health endpoint answers locally but snibbly's **ufw blocks it from the
  LAN**. Before pointing Kuma at it:
  `sudo ufw allow from 192.168.0.0/24 to any port 8098 proto tcp comment "vision-worker health"`

Two deploy gotchas, both already baked into the tracked files:

* The unit sets `ProtectHome=true`, and a uv venv symlinks its interpreter into
  `~/.local/share/uv` by default — the service dies with `status=203/EXEC`. The managed
  interpreter must live outside /home: `UV_PYTHON_INSTALL_DIR=/opt/uv-python uv python
  install 3.12`, then create the venv with that same env var set.
* `/tmp` on snibbly is a 16 GB **tmpfs** — don't put venvs or sweep scratch there. The worker
  scratches under `/opt/vision/data/tmp`.

## What analysis produces (Phase 2)

`analyzer.py` runs on everything Phase 1 ingests, fp32 on the 1050 Ti (the unit sets
`CUDA_VISIBLE_DEVICES=1`, so `cuda:0` in code is always the vision card; YOLO11s + CLIP
ViT-B/16 load in ~2 s and hold ~700 MiB VRAM):

* **Detections** — YOLO11s over every frame; each detection ≥0.4 confidence becomes a row with
  box, crop JPEG (`data/crops/…`, kept indefinitely — they're ~20 KB and feed the galleries),
  and a 512-d CLIP embedding.
* **Entities** ("have I seen this car before") — each embedding cosine-matches per-label entity
  centroids: ≥0.85 joins and nudges the centroid (running mean); below founds a new unnamed
  entity. Naming/merging is done in the web view. It works: the first live run clustered two distinct
  recurring people (347 and 111 sightings) unprompted. Persons use CLIP like everything else —
  OSNet was the plan but torchreid won't install on py3.12/torch-2.14, so person matching is
  clothing-level for now.
* **Label allowlist** — `[analyze] labels`: only those YOLO classes are kept (people,
  vehicles, animals, a few carried things). The other COCO classes — bench, suitcase, boat,
  train, parking meter — only ever fired on scenery here; one Wednesday morning had 3,581
  "bench" detections burying the real events. The MCP tools apply the same list to older rows.
* **Zero-shot tags** — *kinds* of thing ("garbage truck", "delivery van", "mail truck",
  "school bus"; seeded by [`retag.py --seed`](../snibbly/vision/retag.py)). Every enabled tag
  prompt plus a fixed set of background prompts ("a photo of a car / a person / a shed / a
  trash can"…) compete in one CLIP softmax, and a tag is recorded only where it wins ≥ 0.5 of
  it *and* clears its own cosine threshold. The absolute cosine alone can't do it: a real
  garbage truck scored 0.29 and a shed wall YOLO called a truck 0.25. Because tags compete,
  they must be mutually exclusive kinds — an attribute tag like "white vehicle" would split
  the vote (the old one is disabled). Person-activity tags ("delivery person with a package")
  were tried and fired on anyone holding a phone: a person crop can't carry that, it's VLM
  work. Tags apply to new detections as they're analyzed; `retag.py --since 30` re-scores
  history from the stored embeddings (CPU, seconds), replacing only `auto` rows. Manual tags
  use the same table with `prompt NULL` (added in the web view).
* **Sweep events** — sweep keyframes with a confident detection survive and cluster (90 s gap)
  into `sweep`-source events; this is the Frigate-independent path, so things Frigate never
  noticed become first-class events.

**Scenery suppression**, two layers:

* *Per batch* (`static_presence`, the lesson of the first live run): YOLO on a static scene is
  confidently wrong — a backyard fixture read as "surfboard" in every keyframe, so the first
  chunk kept 1200/1200 frames as one 20-minute "surfboard event", and a parked car was
  re-detected 470 times. A detection whose label+box (IoU ≥ 0.6) recurs in ≥50 % of a batch's
  frames is scenery: suppressed from keeps, events, and entities. Same chunk after the fix:
  2 frames kept, one real 28-second car event. Needs ≥8 frames of context to judge.
* *Across batches* (the `static_objects` registry, the lesson of weeks of the owner's own parked
  car): the per-batch mask starts from zero every time, so short Frigate-event batches (<8
  frames) re-persisted the parked car endlessly, and slow box drift (sun, shadows) leaked it
  into sweep events. Sweep chunks ≥2 min teach the registry — each static cluster becomes a
  per-camera `label+box` entry — and **every** batch, event or sweep, is filtered against it
  before anything persists (`static_registry_iou`; the stored box refreshes on each match, so
  it tracks drift). An entry expires after `static_expire_chunks` consecutive sweep chunks with
  no match; departure still makes an event, because a moving box falls below the IoU threshold
  and comes through live. The registry is visible (and deletable per entry) on the web view's
  entities page; suppressed-detection totals show as `static_suppressed` in `:8098` counters.

Inside one **Frigate event** the per-batch rule is deliberately weaker than in the sweep. A
clip of a few seconds can't tell scenery from someone standing still: re-running the detector on
stored frames (2026-12-16) showed people at 0.91 confidence in every frame of a 4-second event,
all masked as "static", leaving an event with frames and no detections — 29 % of Frigate events
looked like that. So in an event batch nothing is masked unless the frames span
`static_min_secs` (60), `static_exempt_labels` (people and animals) are never masked, and if
everything still ends up masked the single best detection is kept so the event has a crop. The
registry layer is unchanged: a Frigate event whose only object is the registered parked car
still yields no detections, on purpose.

Known rough edge: OpenAI CLIP weights must load as `ViT-B-16-quickgelu` — the plain variant
silently uses the wrong activation.

## The web view (vision-web, :8099)

[`webapp.py`](../snibbly/vision/webapp.py) + [`templates/`](../snibbly/vision/templates/),
server-rendered, no auth (LAN/tailnet only). All times are shown in `[web] timezone`
(America/Denver) — the box runs UTC, and the pages used to show that.

* **Feed: one moment, one card.** Frigate raises an event per tracked object and the sweep adds
  its own, so one person walking up the driveway used to be three or four cards. Events on the
  same camera that start within `moment_gap_secs` (60) of each other are one card, showing the
  best event's crop and caption, who was there across all of them ("person ×2 · car"), and an
  "N events" badge. A moment stops growing after `moment_max_secs` (10 min), and an event Frigate
  keeps open for hours (a tracked parked car) can't swallow the day.
* **Navigation.** The feed is one day at a time — it opens on the newest day with events, with
  earlier/later links that skip empty days and a date picker. Filters: camera, source, label,
  tag, status, and a text search over the captions; a search (or a tag/entity filter) spans every
  day, newest first, with day headings, unless a day is picked too. The summary line counts
  moments and events and says how many discarded events are hidden.
* **Cards without a crop** show the event's middle stored frame instead of a black box, with a
  badge saying why there is no crop: *nothing detected*, *processing*, *failed* (hover for the
  error) or *not kept by Frigate*. Cards the captioner called "Nothing notable." and cards with
  nothing detected are dimmed.
* **Event page.** Error text for failed events; the other events of the same moment; frame
  thumbnails served scaled-down by `/thumb/…` (the stored frames are full camera resolution —
  click for the original); detections grouped one row per (entity, label) — best crop, count,
  time span, the member crops behind a disclosure. The feed and the MCP
  `recent_events`/`search` results carry the same composition line ("person ×2 · car").
* **Footage.** The page asks Frigate what it still has: the event's own clip, else a cut of the
  continuous recordings over the event's time (this is also how sweep events get footage), else
  a note that it has aged out. It plays in the page through `/clip/<event id>`, which streams
  from Frigate via this server — so it works wherever the site does, including over the
  tailnet, instead of linking to Frigate's LAN address. The driveway camera is H.265; a browser
  that can't decode it gets a download link.

## Dropping a camera

Remove it from `[frigate] cameras` and restart the four services. From then on the worker
ignores its MQTT events and stops sweeping it, the captioner skips it, and the web view and
vision-mcp don't show or serve anything stored for it (pages, crops, frames, clips, search).
Its data is still on disk; to delete it:

```bash
cd /opt/vision
sudo -u vision venv/bin/python purge_camera.py simplicam           # dry run: counts only
sudo -u vision venv/bin/python purge_camera.py simplicam --apply   # irreversible
```

[`purge_camera.py`](../snibbly/vision/purge_camera.py) removes the camera's events, frames,
detections and tags, queued jobs, static-object and sweep bookkeeping, entities seen nowhere
else, and its image directories. It refuses a camera that is still configured. The DB file
keeps its size until a `VACUUM`.

## Captions (vision-captioner)

YOLO + CLIP know *which classes* were in frame; the caption stage says what was
happening — "Two people are walking on the driveway near a white Nissan SUV. One person
is carrying a cardboard box." ([captioner.py](../snibbly/vision/captioner.py),
[unit](../snibbly/etc/systemd/system/vision-captioner.service), `[caption]` in
[config.toml](../snibbly/etc/vision/config.toml)).

* **One frame per event**, the most informative surviving one: a frame holding a tagged
  detection (garbage truck…) beats one with a person or animal, which beats the busiest.
  Downscaled to 1280 px (~1k image tokens), sent with a prompt plus per-camera geometry notes
  (`[caption.camera_notes]` — without them the model put a street-side garbage truck "on the
  driveway"). The prompt asks for only what's present; "Nothing notable." is a valid answer
  and the MCP tools hide it.
* **Model: Qwen3-VL-8B Q4 + F16 mmproj** as llama-swap entry `vlm-8b` (GPU 0). `--fit on`
  sizes its GPU layers to the VRAM left when it loads: ~2.2 GB beside a resident coder-30b
  (~8–13 s/caption), the whole card when nothing else is loaded (~3 s). Its llama-swap group
  is non-exclusive: it never unloads anything, and any request to an exclusive-group model
  unloads it — even a request to a model that's already loaded (observed 2026-11-12) — so
  Hermes never waits on it and the captioner just reloads it (~10–14 s) afterwards.
  Qwen3-VL-30B-A3B was ruled out: its 18 GB of experts can't share RAM with coder-30b's.
* **Order and volume**: newest uncaptioned analyzed events first, back `max_age_days` (7).
  ~60 captionable events/day after the label allowlist; a week of backlog is 1–3 h.
* Calls go to llama-swap on `127.0.0.1:9292` directly (key via the unit's
  `EnvironmentFile=/etc/llama/llama.env`), not LiteLLM, so captions don't flood Langfuse.
* Stored on the event row (`caption`, `caption_frame_id`, `caption_model`, `caption_ts`;
  added by `DB._add_columns`); `''` = no usable frame. vision-web shows them on the feed and
  event pages. To regenerate after a prompt change: `UPDATE events SET caption=NULL`.

Deploy: llama-swap config (hot-reloads — but reloading unloads every running model), then
`captioner.py` + unit + `[caption]` config, `systemctl enable --now vision-captioner`.

## Agent search (vision-mcp)

The archive is queryable by the Hermes agent ([docs/hermes.md](hermes.md)): `vision-mcp`
([server](../snibbly/vision/mcp_server.py),
[unit](../snibbly/etc/systemd/system/vision-mcp.service)) serves read-only MCP tools over
streamable HTTP on `:8097`, same venv and config as the worker. Hermes's native MCP client
registers them at startup as `mcp__vision__*`, so from Telegram you can ask "did anyone walk a
dog past the driveway today?" and get event links back.

Six tools, each matched to what the data actually supports. Every `since` accepts a named
span — `yesterday`, `wednesday morning`, `last night`, `tue night` — resolved server-side in
house time (morning 05–12, afternoon 12–17, evening 17–21, night 21–07): the local model
reliably got weekday arithmetic wrong ("Wednesday" → today's date), so it passes words.

* **`search(query, …)`** — semantic: the query goes through the same CLIP text tower (CPU —
  the GPU belongs to the worker) and ranks the stored per-crop embeddings by cosine, grouped
  into events. Good for attributes ("white delivery van", "person carrying a box"); the
  0.22-default threshold is the same ~0.22–0.30 useful range as zero-shot tags.
* **`frames_with(labels, …)`** — compositional: crop embeddings can't see what's *next to* a
  crop, so "person with a dog" is SQL instead — frames where all the labels co-occur.
* **`recent_events(…)`** — plain metadata: time window, camera, label, `source` (frigate vs
  sweep), and `night_only` (21:00–07:00 local by default; snibbly runs UTC, so the `[mcp]`
  timezone config does the translation).
* **`entities(…)`** — the re-ID clusters, named and unnamed, with sighting counts.
* **`timeline(since)`** — the captions in time order ("what happened this morning?"),
  with counts of events not yet described and "nothing notable" ones. Every event summary
  also carries its `caption`, and `search()` adds `caption_matches` — events whose
  description contains every content word of the query ("carrying a box", "dog").
* **`tags()`** — the recognized kinds with each one's recent sightings; `recent_events(tag=…)`
  filters by one. `search()` also notices a query naming a tag and leads with that tag's hits
  in the window plus its latest sightings anywhere — the agent tends to skip `since`, and this
  is what turned "did the garbage truck come Wednesday?" from "no" into the right answer.

Besides MCP, the same process answers **`POST /embed`** `{"texts": [...]}` (1–64 strings, ≤ 300
characters) with `{"model", "vectors"}`: L2-normalized 512-dim CLIP text vectors, the same CPU
text tower as `search()`. Its one client is the world's worldsmith on ladybird, which turns a
build's intent words into "meaning numbers" for the agent's formulas
([meaning numbers](world/curves.md#meaning-numbers)). Same LAN policy as the MCP
endpoint (ufw lets only ladybird reach `:8097`); no GPU, a few hundred ms per call once the
tower is loaded. Update = copy `mcp_server.py` to `/opt/vision/` and
`sudo systemctl restart vision-mcp`.

Deploy (one-time, after the Phase 1–3 install):

```bash
# the venv is uv-managed (no pip binary in it):
uv pip install --python /opt/vision/venv/bin/python "mcp>=2"
# install mcp_server.py + unit + the [mcp] config block (tracked copies), then:
sudo systemctl daemon-reload && sudo systemctl enable --now vision-mcp
sudo ufw allow from 192.168.0.13 to any port 8097 proto tcp comment "hermes vision-mcp"
```

Hermes side: the `mcp_servers:` block in
[stacks/hermes/config.yaml.example](../stacks/hermes/config.yaml.example), then restart the
gateway. Validate end-to-end with
`docker compose run --rm gateway hermes -z "Using the vision tools, list camera events from the last 6 hours."`

No auth, LAN-only, read-only — the same trust posture as Frigate `:5000` and vision-web
`:8099`, and a strictly weaker tool than the HA control Hermes already holds.

## Phase 0 results — what runs on a Pascal card in 2026

Everything below was measured on snibbly 2026-10-20
([bench_sm61.py](../snibbly/vision/bench_sm61.py); scratch venv in `/tmp/torch-venv`, the
durable install comes with Phase 1).

**The stack: uv-managed Python 3.12 + `torch 2.14.1+cu126`.** Two dead ends first:

* **onnxruntime-gpu ≥ 1.31** — built against CUDA 13, which removed Pascal entirely.
* **onnxruntime-gpu 1.29 CUDA-12 build** (ms aiinfra `onnxruntime-cuda-12` pip feed) — the CUDA
  EP initializes on the 1050 Ti, but every Conv fails inside cuDNN 9's graph/frontend API, which
  requires Volta+. No runtime fallback to the legacy path exists.
* **torch cu126** still ships sm_50/sm_60 SASS (sm_61 executes sm_60 binaries), and its conv path
  works on Pascal. The cu126 wheel line is the last one that does — later lines (cu128+) are
  Volta+. Snibbly's system python is 3.14, which cu126 wheels don't cover; `uv` supplies 3.12.

| Measurement | Result |
|---|---|
| Synthetic conv stack @640, fp32 | 7.3 ms/frame, max abs diff vs CPU 7e-08 |
| YOLO11s @640, fp32, end-to-end | 26.5 ms/frame (37.8 fps), 224 MiB VRAM |
| Daily sweep (2 cams × 86.4k keyframes) | ~76 min of GPU time |

**Stay fp32.** Pascal runs fp16 at 1/64 rate — half precision here is a ~60× slowdown, not an
optimization. The VRAM numbers above are fp32 and tiny; the full Phase-2 working set (YOLO +
OSNet + CLIP ViT-B/16, all fp32) projects to ~2 GB of the 4 GB card.

## What Phase 0 changed on the LLM side

GPU 1's previous tenants — `small-4b` and `small-4b-abliterated` — were removed from llama-swap
(GGUFs remain in `/opt/models/`). The agent-runner's `delegate` tool now runs subtasks on the
**same 8B's second slot** (`-np 2`) instead of a 4B partner: slot concurrency and context
hygiene survive, the weaker model doesn't. Each slot sees half the context (8k for `fast-8b`).
Verified live: `fast-8b` serves, `small-4b` 404s, a delegated task round-trips.

One residual coupling, documented in [config.yaml](../snibbly/etc/llama-swap/config.yaml):
`big-14b`'s 7/1 tensor split still borrows ~1.1 GB of GPU 1. Alongside vision's ~2 GB that fits,
but with little headroom — if vision ever OOMs while `big-14b` is loaded, that split is the
first suspect (fix: drop `big-14b` or rebalance its split).

## Rollback

On snibbly: `sudo cp /etc/llama-swap/config.yaml.bak-20261020 /etc/llama-swap/config.yaml` and
`cp /tmp/runner.py.bak-20261020 /opt/agent-runner/runner.py` (the runner backup is in /tmp and
dies on reboot; the git history of this repo is the durable copy).
