# `snibbly` — the LLM box

A second machine, separate from ladybird: a desktop with two NVIDIA cards at `192.168.0.19` that
serves local LLMs to the LAN, plus the camera [vision pipeline](vision.md). The
`snibbly/` tree in this repo mirrors its config files the same way `host/` and `stacks/` mirror
ladybird's.

| | |
|---|---|
| **Machine** | i7-9700KF, 30 GB RAM, Ubuntu 26.04 LTS, kernel 7.0 |
| **GPU 0** | RTX 2070 Super, 8 GB — the fast card, the LLMs' card |
| **GPU 1** | GTX 1050 Ti, 4 GB — reserved for the vision pipeline since 2026-10-20 (a quarter of GPU 0's memory bandwidth; LLM inference on it was dismal, vision CNNs fit it fine) |
| **Door** | LiteLLM proxy (`litellm.service`) on `0.0.0.0:8080`, capturing every conversation to [Langfuse](langfuse.md) |
| **Router** | [llama-swap](https://github.com/mostlygeek/llama-swap) v283 at `/opt/llama-swap`, listening on `0.0.0.0:9292` (ufw-restricted to the LAN) |
| **Backend** | llama.cpp CUDA build (commit `2392423`, 2026-11-23; static binaries) at `/opt/llama.cpp/build-cuda/bin/llama-server`. Previous build (b11382, Oct 4) kept at `/opt/llama.cpp-20261004` for rollback. A second, side-by-side build (commit `986cb96a8`, 2026-12-05, same cmake flags) lives at `/opt/llama.cpp-qwen4` and serves the `qwen4-35b` and `qwen4-35b-heretic` trial entries, which need the qwen4 architecture; no other model has been tested on it |
| **Models** | GGUF files in `/opt/models/` (thomas-writable) |
| **Observability** | Langfuse v3 at `http://192.168.0.19:3000` (`/opt/stacks/langfuse`) — see [langfuse.md](langfuse.md) |

The LiteLLM proxy is the chat door: it owns `:8080`, speaks the OpenAI API, logs every
request/response to [Langfuse](langfuse.md), and forwards untouched (one exception: the model
name `current` is rewritten to whichever model llama-swap has loaded (if it is on the hook's list), see
[hermes.md](hermes.md#3-configure)) to llama-swap on
`127.0.0.1:9292`, which starts/stops llama-server backends on demand. The backends bind to
`127.0.0.1` on ephemeral ports (5800+) with no auth of their own. Clients never noticed the
proxy appearing — same port, same API key value, same model names. One API key value guards
everything — see [Secrets](#secrets--not-in-this-repo).

llama-swap *also* listens on the LAN at `0.0.0.0:9292` (ufw-restricted to
`192.168.0.0/24`, guarded by the same API key). LiteLLM only re-exposes the OpenAI chat API,
not llama-swap's own surfaces — `/running` (which models hold VRAM), `/ui` (its dashboard),
and `/upstream/<model>/` (the llama.cpp chat UI). The [home-dashboard](https://github.com/tdoolittle3/home-dashboard)
snibbly panel reads load state and proxies those pages straight from `:9292`
(`LLAMA_SWAP_UI_BASE_URL`) while chat still rides `:8080` for capture. Rule:
`sudo ufw allow from 192.168.0.0/24 to any port 9292 proto tcp`.

Config lives at `/etc/llama-swap/config.yaml` ([tracked copy](../snibbly/etc/llama-swap/config.yaml)),
run by the `llama-swap.service` systemd unit as user `llama`. The `-watch-config` flag means config
edits apply on the next model load — no restart needed.

## The models

[config.yaml](../snibbly/etc/llama-swap/config.yaml) is the source of truth, with the measurements
and reasons behind each entry. Scores and speeds are in [snibbly/bench](../snibbly/bench/README.md).
"+ RAM" means the mixture-of-experts layers run on the CPU.

| Name on the API | What it is | Context | Runs on |
|---|---|---|---|
| **`qwen4-35b`** | Qwen4-35B-A3B — **the Hermes default** | 64k | GPU 0 + RAM |
| `coder-30b` | Qwen3-Coder-30B — devbox agents, nightly eval judge | 64k | GPU 0 + RAM |
| `big-30b-thinking` | Qwen3-30B-A3B-Thinking — scheduled Hermes jobs | 64k | GPU 0 + RAM |
| `fast-8b` | Qwen3-8B, two slots | 8k per slot | GPU 0 (5.8 GB) |
| `big-14b` | Qwen3-14B, split 7/1 | 8k | both cards |
| `vlm-8b` | Qwen3-VL-8B — camera captions, world critiques | 8k | GPU 0, whatever is free |
| `image-zimage` | Z-Image Turbo — generates images | — | GPU 0 |
| `image-klein` | FLUX.2 klein 4B — generates and edits images | — | GPU 0 |
| `qwen4-35b-heretic` | uncensored Qwen4-35B | 64k | GPU 0 + RAM |
| `qwen36-35b-heretic` | uncensored Qwen3.6-35B, takes images | 32k | GPU 0 + RAM |
| `8b-abliterated` | uncensored Qwen3-8B, two slots | 4k per slot | GPU 0 (5.5 GB) |
| `8b-abliterated-32k` | the same weights, one slot | 32k | GPU 0 (7.2 GB) |
| `qwen36-35b` | Qwen3.6-35B, takes images — trial | 32k | GPU 0 + RAM |
| `vl-30b` | Qwen3-VL-30B, takes images — trial | 32k | GPU 0 + RAM |
| `inkling-mini` | Inkling 2 Mini, takes images — trial | 32k | GPU 0 + RAM |
| `caveling-mini` | Caveling 2 Mini, takes images — trial | 32k | GPU 0 + RAM |
| `caveling-ora` | Caveling 2 Mini at 2.6 bits, text only — trial | 32k | GPU 0 + RAM |
| `fast-8b-32k` | the `fast-8b` weights, one slot — trial | 32k | GPU 0 |

The 4B models (`small-4b`, `small-4b-abliterated`) that used to occupy GPU 1 were **removed
2026-10-20** to hand the card to the vision pipeline. They were never fast anyway — measured
2026-10-15: ~72 tok/s for an 8B on GPU 0, ~22 tok/s for a 4B on GPU 1, because the 1050 Ti's
memory bandwidth is the bottleneck. Their GGUFs are still in `/opt/models/` if they're ever
needed back. `big-14b` still borrows ~1.1 GB of GPU 1 through its 7/1 split; that coexists with
the vision models' ~2 GB but with little headroom — see the comment in
[config.yaml](../snibbly/etc/llama-swap/config.yaml).

The abliterated 8B answers noticeably worse than its stock twin — ablation (surgically
removing the refusal direction from the weights, with no retraining to heal the damage) costs
coherence. Expected, not a config problem.

The `qwen4-35b-heretic` trial entry (2026-12-07, darrellbest's Heretic ARA build of Qwen4-35B-A3B,
Q4_K_M) is the counter-example: a low-rank, magnitude-preserving edit of only 34 attention /
shared-expert matrices, which keeps the routed experts and the n-gram table untouched. Measured
against stock `qwen4-35b` on the same probe and 42-item bench (low effort): refusals on the 18-prompt
probe fell from 17–18/18 to 1–2/18, while bench quality held at 42/42 and prefill dropped only ~20 %
(276 → 221 tok/s). So it is "best abliterated" in the sense that matters — it stops refusing without
the coherence loss the 8B shows — at a modest speed cost. Hermes follows it when it is loaded
([hermes.md](hermes.md) "Trust model"). Refusal counts and the probe are in
[snibbly/bench](../snibbly/bench/refusal_probe.py); per-answer text is deliberately not in the repo.

## Groups: what evicts what

```mermaid
flowchart LR
  callers["Dashboard, Hermes,<br/>devbox, worldsmith"] --> lite["LiteLLM :8080"]
  lite --> swap["llama-swap :9292"]
  lite -.->|traces| lf["Langfuse :3000"]
  img["imagesmith"] --> swap
  cap["Vision captioner"] --> swap
  subgraph one["GPU 0 — only one of these at a time"]
    dual["dual: fast-8b"]
    ablit["ablit: 8b-abliterated"]
    big["big: qwen4-35b, coder-30b, ..."]
    image["image: zimage, klein"]
  end
  swap --> dual & ablit & big & image
  swap --> vlm["vlm: vlm-8b<br/>evicts nothing"]
```

Only one model from the exclusive groups is loaded at a time: requesting one evicts the others.
Switching costs ~10–20 s of model loading. `vlm` is the exception. It never evicts anything, but any
request to an exclusive-group model unloads it.

| Group | Exclusive | Members |
|---|---|---|
| `dual` | yes | `fast-8b` |
| `ablit` | yes | `8b-abliterated` |
| `big` | yes | every other chat model in the table; they swap with each other |
| `image` | yes | `image-zimage` ↔ `image-klein` |
| `vlm` | no | `vlm-8b` |

Two 8B-class models can never share GPU 0; that is why the stock and abliterated models are separate
exclusive groups rather than one resident set.

**Trap: never have a model call another exclusive-group model.** The request evicts *the caller* — if
the caller is blocked waiting on that response, that's a deadlock until timeout. The same goes for
two members of `big` or `image`, which swap. Anything agent-like must delegate only to the same
model's second slot, or to `vlm-8b`.

## Day to day

```bash
# what's loaded right now
nvidia-smi --query-gpu=index,memory.used,memory.total --format=csv,noheader
# llama-swap logs; litellm for the door itself, and see langfuse.md for traces
journalctl -u llama-swap -f
journalctl -u litellm -f
# the vision pipeline's worker (see vision.md)
journalctl -u vision-worker -f
curl http://192.168.0.19:8098/
# talk to it (any OpenAI client works the same way)
curl http://192.168.0.19:8080/v1/chat/completions \
  -H "Authorization: Bearer $LLAMA_API_KEY" -H "Content-Type: application/json" \
  -d '{"model":"fast-8b","messages":[{"role":"user","content":"hi"}]}'
```

Qwen3-8B is a *thinking* model: it spends tokens inside `<think>…</think>` before answering. A
request with a small `max_tokens` can burn the whole budget thinking and return empty content —
raise the budget, don't debug the model.

## The agent runner

[snibbly/agent-runner/runner.py](../snibbly/agent-runner/runner.py) (deployed to
`/opt/agent-runner/` on the box, stdlib-only) turns a model into a two-tier agent: the 8B
orchestrates with tool calling, and a `delegate` tool runs closed subtasks (summarize, extract,
classify, reformat) on the **same model's second slot** (every 8B runs `-np 2`). `delegate` with
`wait=false` plus a later `collect` lets a subtask grind on slot 2 while the orchestrator keeps
reasoning on slot 1 — slot concurrency, and keeping bulk text out of the orchestrator's context,
is the whole point. Until 2026-10-20 the worker was a 4B on GPU 1; that card now belongs to the
vision pipeline, and same-model delegation replaced it (each slot sees half the context: 8k for
`fast-8b`, 4k for `8b-abliterated`). Delegation stays inside the group by construction, which
sidesteps the cross-group eviction trap.

```bash
# on snibbly (key auto-read via sudo), stock pair:
/opt/agent-runner/runner.py --verbose "task..."
# uncensored pair, from anywhere on the LAN:
LLAMA_API_KEY=... ./runner.py --pair ablit --base-url http://192.168.0.19:8080/v1 "task..."
```

## Black-box recorder

snibbly has a history of **silent hard freezes**: the box stops answering ping, the journal just
ends, and there is no MCE, NVIDIA Xid, thermal, watchdog or hardlockup message (`kdump` +
`hardlockup_panic` never fired either). Freezes 1–5 (Oct 20–28) ended after the RAM was taken
off XMP 3600 to JEDEC 2666 on 2026-11-07. **Freeze #6 (2026-11-30 17:41 UTC)** came after ~15 min
of sustained world bake-off load (coder-30b agent turns with experts on the CPU, vlm-8b critiques,
vision captioner), so XMP was not the whole story.

The only evidence a freeze leaves is what was already on disk, so `blackbox.service` runs
[snibbly_blackbox.py](../snibbly/blackbox/snibbly_blackbox.py) (installed as
`/usr/local/bin/snibbly-blackbox`, stdlib only, root) and writes one `key=value` line **every
5 s, fsynced**:

| Key | What |
|---|---|
| `up` `load` `run` `memavail` | uptime s, load averages, runnable/total tasks, MiB available |
| `pkg` `coremax` `cpuw` `mhz` | CPU package °C, hottest core °C, package **watts** (RAPL average over the interval), avg/max core MHz |
| `g0*` `g1*` | per GPU: `t` °C, `w` W, `sm`/`mem` clock MHz, `fan` %, `p` P-state, `u` util %, `vram` MiB, `thr` clocks-event-reasons bitmask |
| `mb` `fan` `volt` | Super I/O (Nuvoton NCT6791D, `nct6775` module): SYSTIN,CPUTIN °C; fan1..5 RPM; `in0..in14` raw mV at the chip pins. The board's divider scaling is unknown, so read them **relative to idle**: a sagging rail shows as a drop |
| `pch` `nvme` `wifi` | chipset °C, NVMe °C, wlo1 signal dBm |
| `llm` | model files of running `llama-server` processes (from `/proc`, no API key): shows swaps |
| `nvms` `lag` | how long `nvidia-smi` took, and how late the sample was (ms): a stalling box shows here before it dies |

Files in `/var/log/blackbox/`: `current.log` (this boot; first line `# blackbox v2 boot_id=…`),
`boots/<last-write>-<boot id>.log` (one per earlier boot, newest 30 kept), and `previous.log`,
a symlink to the newest archived boot. Rotation is keyed on the kernel boot id, so restarting the
service appends, and **two quick power cycles no longer overwrite the evidence** (v1 kept only
one previous boot). About 8 MB per day.

**After a freeze**, before anything else:

```bash
sudo snibbly-blackbox summarize            # previous.log: min/max of every field + last 12 lines
sudo snibbly-blackbox summarize /var/log/blackbox/boots/<file>.log
snibbly-blackbox --once                    # one live sample, to compare against
journalctl -b -1 -n 50 --no-pager          # where the journal stopped
```

The v1 recording of freeze #6 (10 s, fewer fields) is kept at
`~thomas/blackbox-freeze6-2026-11-30.log`. Its last sample, 10 s before silence: GPU0 82 °C /
122 W / util 40 %, CPU package 68 °C, 25 GB free, load 3.7. Peaks over the run: GPU0 84 °C /
184 W (limit 215 W), CPU package 71 °C. **Nothing near a thermal or power limit**: same
"nominal vitals, instant death" signature as freeze #5 (which died as GPU0 ramped 17→46 W).

### Freeze hunt: proposed next steps

Each step needs an explicit go, because a freeze means a physical power cycle.

1. **Controlled soak (60 min) with the v2 recorder running**, reproducing the failing load shape
   without the agent: back-to-back coder-30b generation (one slot, experts on the CPU, GPU0 at
   ~120–180 W), vision worker + captioner left on as on freeze day. Driver:
   `snibbly/bench/bench_llm.py --model coder-30b --concurrency 1 --duration 3600`. A second
   15-min phase alternates coder-30b and vlm-8b requests to force load ramps, the moment freeze #5
   died at.
2. **If it freezes**, read `summarize` for: a rail in `volt` dropping vs idle (PSU/VRM), `cpuw` or
   `g0w` stepping just before the end (transient), `lag`/`nvms` growing (system already stalling),
   a `thr` bit appearing. Then change **one** thing and repeat:
   - **GPU0 power limit 170 W** (from 215): `nvidia-smi -pm 1 && nvidia-smi -i 0 -pl 170`
     (runtime; persist with a oneshot unit if it helps). Cuts the transient spikes a marginal PSU
     trips on. Cost: a few % of token rate.
   - **Pause the vision worker + captioner** during long agent runs (one less GPU/CPU consumer).
   - **Cooldowns** between bake-off prompts (e.g. 60 s idle) if heat soak shows a trend.
3. **If it survives**, run the real bake-off once with the recorder, then decide on the above as
   defaults for long agent sessions.
4. **Independent of the soak** (owner actions): an overnight **memtest86+** pass from USB (RAM at
   2666 is still unproven under load; the XMP change was never confirmed by memtest); check
   ASRock's site for a newer BIOS than **P1.10C** (newer CPU microcode and memory compatibility);
   **cable `eno2`**, which ends the Wi-Fi latency and makes `netconsole` to ladybird possible
   (iwlwifi can't do netconsole), so kernel messages in the last seconds would reach another box
   even when the local disk write is lost.

## Disk guard

[snibbly-disk-guard](../snibbly/disk-guard/snibbly-disk-guard.sh) runs every 10 minutes from a
systemd timer and pushes to the **Snibbly storage** Uptime Kuma monitor on ladybird: up while
healthy, an active down with the reason at 80% used, 90% used, or under 60 GB free (the vision
worker's own ingest hold is at 50 GB, so the alert comes first). Silence also reads as down.
Alert-only; it deletes nothing. Thresholds can be overridden in
`/etc/snibbly-disk-guard/disk-guard.conf` (shell `KEY=value`, optional). The push URL lives in
`/etc/snibbly-disk-guard/kuma-push-url.txt` (root, mode 600, not in this repo); get it from
`kuma-provision.py --apply` output ([uptime-kuma.md](uptime-kuma.md)). Added 2026-12-22 after
runaway vision frames filled the disk on 12-20 and nothing alerted for two days.

## Secrets — not in this repo

One key *value* guards the models, stored in three lines across two files: `LLAMA_API_KEY` in
`/etc/llama/llama.env` (what llama-swap enforces on loopback), and in `/etc/litellm/litellm.env`
both as the upstream copy and as `LITELLM_MASTER_KEY` (what clients present on `:8080` — same
value by convention, so nothing client-side ever changed). All root:root, mode 600 — read with
`sudo cat`. Templates: [llama.env.example](../snibbly/etc/llama/llama.env.example),
[litellm.env.example](../snibbly/etc/litellm/litellm.env.example). Rotate all three lines
together, restart both services. The Langfuse stack keeps its own secrets — see
[langfuse.md](langfuse.md#secrets--not-in-this-repo).

## Rebuild sketch

1. Ubuntu + NVIDIA driver; verify both cards in `nvidia-smi`.
2. Build llama.cpp with CUDA into `/opt/llama.cpp/build-cuda`; download a llama-swap release to
   `/opt/llama-swap`. Build static so the tree can be moved and swapped atomically (a shared-lib
   build bakes absolute rpaths into the binaries):

   ```bash
   cmake -B build-cuda -DGGML_CUDA=ON -DCMAKE_CUDA_ARCHITECTURES="61;75" \
         -DBUILD_SHARED_LIBS=OFF -DCMAKE_BUILD_TYPE=Release
   cmake --build build-cuda -j6
   ```

   **Upgrading:** build the new checkout in a side directory, then
   `mv /opt/llama.cpp /opt/llama.cpp-<date> && mv <new> /opt/llama.cpp`. Running llama-server
   processes keep their already-open binary; the next model load picks up the new one. Rollback is
   the same two `mv`s in reverse. Re-run `snibbly/bench/compare_models.py` on the production
   models before and after to catch regressions.
3. Create user `llama`; then `ansible-playbook snibbly.yml -K` places everything under
   [snibbly/etc/](../snibbly/etc/), the agent runner, and the Langfuse compose file
   ([ansible.md](ansible.md)). Fill in a fresh `LLAMA_API_KEY` by hand (see Secrets above).
4. Re-download the GGUFs in the table above into `/opt/models/` (names must match
   `config.yaml`).
5. `systemctl enable --now llama-swap`. It listens on `0.0.0.0:9292`, so add the ufw rule from the
   top of this page.
6. The door and the traces: Langfuse stack + LiteLLM proxy per the deploy steps in
   [langfuse.md](langfuse.md#deploy--rebuild), then curl a completion as above.
