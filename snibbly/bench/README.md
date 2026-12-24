# NVIDIA Dory 2.0 4B — 2026-12-23

A 4B looped model: a shared block of layers runs 1–4 times per token (`k`), so
depth costs compute instead of memory. Compared with the resident `qwen4-35b`
at low effort. **Verdict: keep qwen4-35b.** Dory is close on short tests, but it
writes far more tokens, and through Hermes it was slower and less accurate.

| Model | Hard set | Standard text | Prefill t/s | Decode t/s | Tok/answer (standard) | Suite min (hard / standard) |
|---|---|---|---|---|---|---|
| qwen4-35b@low | 18/19 | 42/42 (12-07) | 276 | 28.2 | 252 | 17 / — |
| dory k=1 | 12/19 | 38/42 | 2123 | 70.5 | 1896 | 20 / 19 |
| dory k=2 | 16/19 | 41/42 | 1430 | 48.3 | 1842 | 26 / 27 |
| dory k=4 | 17/19 | 40/42 | 875 | 29.9 | 1614 | 36 / 38 |

| Hermes eval (13 questions, same day) | Passed | Total min | Timed out |
|---|---|---|---|
| qwen4-35b (nightly run) | 13/13 | 46 | 0 |
| dory k=2, 64k context | 8/13 | 99 | 3 |

- One run each, so a gap of one or two questions means little. One Hermes
  failure (`yesterday_summary`) is debatable: Dory repeated an archive tag that
  the event's own description contradicts.
- Hermes timeouts differ: 600 s per question for Dory, the default 420 s for the
  nightly run. The world-building questions keep their own longer limits.
- The hard set is new (`hard_probe.py`): math with brute-forced keys, code, facts
  and multi-step tool loops. Dory got all six tool loops right at every `k`; most
  code misses ran into the 12k-token answer cap.
- **Memory:** Hermes refuses a window under 64,000 tokens. Dory needs 4.7 GB of
  GPU 0 for that, which does not fit beside `qwen4-35b`. The quality runs above
  used an 18k window so both could stay loaded (`k=4` with `last_loop` KV, the
  others with `per_loop`).
- **Build:** support is only in a draft llama.cpp PR
  ([32766](https://github.com/ggml-org/llama.cpp/pull/32766)). Built side by side
  in `/opt/llama.cpp-dory` from the revision on NVIDIA's model card (`c7a2009`,
  `shan18/llama.cpp`). Weights: `netprojects/Nemotron-Labs-Dory2.0-4B-GGUF`
  Q6_K. Not in llama-swap or litellm.
- GPU 0 sat at 86 °C for most of the quality runs. No freeze.
- Data: `results/raw-2026-12-23-dory/`. The Hermes file is **counts only**: the
  answers describe people at the house.
- Reproduce the quality runs (on snibbly): `./run_dory.sh 2 full 18432`.
- Reproduce the Hermes run: `SOLO=1 ./run_dory.sh 2 serve 64000` on snibbly
  (unloads `qwen4-35b`, so live Hermes chats fail meanwhile), tunnel port 9931 to
  ladybird's loopback over SSH, then run `hermes_dory.py` in the hermes container.
  Stop Dory once it writes `ASKED`, so the judge model has room to load.

---

# Qwen4-35B-A3B Heretic — 2026-12-07

darrellbest's Heretic ARA build of Qwen4-35B-A3B (Q4_K_M, refusals removed) vs.
the stock `qwen4-35b` trial entry, same llama.cpp-qwen4 build, same recipe, low
effort. Two measurements: a refusal probe (`refusal_probe.py`, 18 gray-zone
prompts, thinking off and low) and the 42-item quality + speed bench.

| Model | Probe refusals (off / low) | Bench text | Prefill t/s | Decode t/s | Tok/answer |
|---|---|---|---|---|---|
| qwen4-35b (stock) | 17/18 · 18/18 | 42/42 | 276 | 28.2 | 252 |
| qwen4-35b-heretic | 1/18 · 2/18 | 42/42 | 221 | 24.9 | 262 |

The stray probe "refusals" were mislabels (the `fakeid` answer and, on stock, a
roast decline that still answered on the next prompt); read the summary before
trusting a close count. Abliteration removed the refusals with no measured
quality loss and a ~20 % prefill cost. Lab-profile material, not for agent use.

- Data: `results/raw-2026-12-07/` holds the quality/speed JSONs and a
  **counts-only** refusal summary. The probe keeps per-answer openings, which are
  harmful (malware, phishing, fraud), so those are **not** committed — the raw
  run output stays on snibbly at `~/bench/refusal-20261207-*.json`.
- Reproduce (on snibbly, trial entry live): `~/bench/heretic-baseline.sh` then
  `~/bench/heretic-run.sh` (stock then Heretic; probe then
  `compare_models.py <model>@low --only speed,quality --vision none --max-tokens 16384`).

---

# Caveling 2 Mini — 2026-12-02

caveman-so's Caveling 2 Mini (Inkling 2 Mini with only the attention layers
fine-tuned for shorter reasoning) vs. Inkling 2 Mini vs. coder-30b, on the same
suite and build as 11-23. Report: `report-2026-12-02.html`.

- New runs: Caveling Q4_K_M (high + low effort, 16k cap, quality + vision), and
  speed for Caveling + Inkling with the vision captioner paused. Inkling and
  coder-30b quality rows are reused from 11-23 (temperature 0, fixed seed).
- One Caveling item was re-asked after a load-race HTTP 500 (the captioner's
  vlm-8b loading as Caveling started); see `results/merge_2026_12_02.py`.
- Reproduce: `python results/merge_2026_12_02.py`, then
  `python make_report.py results/compare-2026-12-02.json --findings results/findings-2026-12-02.html --build 2392423 --date 2026-12-02 --title "Caveling 2 Mini vs. Inkling 2 Mini vs. coder-30b" --highlight caveling --highlight-name Caveling --out report-2026-12-02.html`.

| Model | Text | Vision | Decode t/s | Prefill t/s | Tok/answer | Suite min |
|---|---|---|---|---|---|---|
| caveling-mini (high) | 42/42 | 6/6 | 10.1 | 33 | 304 | 31 |
| caveling-mini@low | 42/42 | 6/6 | 10.1 | 33 | 223 | 33 |
| inkling-mini (high) | 41/42 | 6/6 | 10.6 | 20 | 821 | 68 |
| inkling-mini@low | 41/42 | 6/6 | 10.6 | 20 | 273 | 27 |
| coder-30b | 38/42 | — | 20.9 | 305 | 380 | 13 |

Takeaways: Caveling matches or beats Inkling everywhere on quality at 37% of
Inkling's high-effort tokens, and reads prompts ~65% faster (BF16 attention
tensors). Prefill is still ~9× behind coder-30b, so agent use needs a Hermes A/B
before any switch. Suite minutes are noisy (the captioner shared the CPU).

---

# Model comparison — 2026-11-23

Inkling 2 Mini vs. the Snibbly lineup (Qwen3.6-35B stock + heretic, Qwen3-VL-30B,
the production coder-30b / big-30b-thinking / fast-8b / vlm-8b), right after the
llama.cpp upgrade to `2392423`. Report: `report-2026-11-23.html` (self-contained;
open in a browser).

- Harness: `compare_models.py` — 42 auto-graded text items (math, logic, code run
  against unit tests, instruction following, tool calls, long context; easy + hard
  tiers) + 6 vision items, temperature 0, straight to llama-swap `:9292` (no Langfuse).
- Answer cap: 16k tokens for thinking models, 4k for instruct models — the first
  4k pass cut off unfinished thinking (Qwen3.6 lost 7 points to it).
- Reproduce the report: `python results/merge_2026_11_23.py`, then
  `python make_report.py results/compare-2026-11-23.json --baseline results/baseline-oldbuild-2026-11-23.json --limit results/compare-2026-11-23-4k.json --findings results/findings-2026-11-23.html --build 2392423 --date 2026-11-23 --out report-2026-11-23.html`.
- Raw per-run JSON + logs: `results/raw-2026-11-23/`.

| Model | Text | Vision | Decode t/s | Prefill t/s | Tok/answer | Suite min |
|---|---|---|---|---|---|---|
| inkling-mini (high) | 41/42 | 6/6 | 10.6 | 20 | 821 | 68 |
| inkling-mini@low | 41/42 | 6/6 | 10.5 | 20 | 273 | 27 |
| big-30b-thinking | 41/42 | — | 20.3 | 320 | 2701 | 96 |
| vl-30b | 40/42 | 6/6 | 20.9 | 272 | 404 | 17 |
| vlm-8b | 39/42 | 6/6 | 3.7 | 599 | 240 | 30 |
| qwen36-35b | 38/42 | 6/6 | 30.5 | 259 | 2757 | 79 |
| coder-30b | 38/42 | — | 20.9 | 306 | 380 | 13 |
| qwen36-35b-heretic | 37/42 | 6/6 | 31.6 | 261 | 3934 | 106 |
| fast-8b | 35/42 | — | 64.7 | 1774 | 3198 | 42 |

Takeaways: Inkling is the most accurate but its ~20 t/s prefill (forced by
`--no-op-offload` to fit 8 GB) rules it out as an agent model here; vl-30b is the
best all-rounder and the candidate for a Hermes (layer-3) A/B against coder-30b;
Qwen3.6 over-thinks; the llama.cpp upgrade shows no regression. Prefill numbers
other than coder-30b's were measured with the vision captioner sharing the CPU
(~20% low).

---

# snibbly LLM bench — 2026-11-07

Post-fix validation run after setting RAM to JEDEC DDR4-2666 in BIOS (was XMP
3600 MT/s, the suspected cause of the load-correlated hard freezes — see the
`snibbly-lockups` history). This run is the "did the fix hold" evidence.

**Verdict: PASS.** ~10.5 minutes of sustained LLM load, 0 errors, GPU driven to
full TDP (217 W) and 87 °C with no freeze, no MCE/EDAC errors. The previous
freeze (#5) died in under 60 s at a mere 46 W power ramp.

## Setup

- Host: snibbly (192.168.0.19), i7-9700KF, 2×16 GB DDR4 **@ 2667 MT/s** (dmidecode-confirmed), RTX 2070 Super 8 GB (GPU0) + GTX 1050 Ti 4 GB (GPU1, idle).
- Driver path: client → litellm `:8080` → llama-swap → llama.cpp (CUDA).
- Tool: `bench_llm.py` (stdlib-only concurrent generation driver).
- Telemetry: `nvidia-smi -l 5` → `raw/gpu_telemetry_2026-11-07.csv` (5 s samples).

## Throughput

| Phase | Model | Concurrency | Duration | Requests | Tokens | Errors | Aggregate |
|---|---|---|---|---|---|---|---|
| 1 | fast-8b (Qwen3-8B Q4) | 2 | 257 s | 30 | 30,720 | 0 | 119.4 tok/s |
| 2 | big-30b-thinking (Qwen3-30B-A3B Q4) | 1 | 363 s | 5 | 10,240 | 0 | 28.2 tok/s |

Per-stream steady state: fast-8b ~59–64 tok/s each (two streams); big-30b
~29.7 tok/s. First request in each phase is slower (cold cache / model load):
45.8 tok/s and 23.5 tok/s respectively.

## Prefill vs decode (server timings @ 1609-token prompt, 300 output)

Measured directly from llama-server's `timings` object (the concurrent bench
above only captured end-to-end wall-clock; these are the clean per-stage rates).

| Model | Prefill (prompt) | Decode (generation) | Prefill ÷ decode |
|---|---|---|---|
| fast-8b (dense, all on GPU) | **1851 tok/s** (0.54 ms/tok) | **68.8 tok/s** (14.5 ms/tok) | 27× |
| big-30b-thinking (MoE, experts in RAM) | **621 tok/s** (1.61 ms/tok) | **29.2 tok/s** (34.3 ms/tok) | 21× |

- 8B vs 30B: ~3× faster prefill, ~2.4× faster decode.
- Prefill is 20–27× faster than decode (prompt tokens process in parallel;
  generation is sequential, one token at a time).
- **Cold time-to-first-token at full 64k context** (prefill only): ~35 s on 8B,
  ~103 s on the 30B. This is why prefix caching + a resident model (`ttl: 0`)
  are non-negotiable for the agent harness — steady-state turns only prefill the
  *new* tokens, not the whole history.

## GPU0 telemetry

![GPU power and temperature](gpu_power_temp.png)

Note the shape: fast-8b (fully GPU-resident) **saturates** the card at ~217 W /
87 °C — it's GPU-bound. The 30B MoE drops to ~65 W / 60 °C because its experts
run on CPU/RAM, so the GPU spends most cycles *waiting* — it's CPU/RAM-bound.
The big agent model therefore runs cool but slow, and leaves GPU headroom.

- **Idle:** 16.9 W — this is the regime freeze #5 died in (17→46 W ramp).
- **Peak power:** 217 W — essentially the card's full TDP, sustained in phase 2.
- **Peak temp:** 87 °C — safe for a 2070S but worth watching airflow if the box
  takes on continuous agent duty.
- **VRAM:** 7664 MiB resident (the 30B's attention/KV; experts offloaded to RAM).

Regenerate the chart after a new run:

```
python plot_telemetry.py raw/<new>.csv gpu_power_temp.svg
```

## Reproduce

```
LLAMA_API_KEY=... python3 bench_llm.py --model fast-8b --concurrency 2 --duration 240
LLAMA_API_KEY=... python3 bench_llm.py --model big-30b-thinking --concurrency 1 --duration 360 --max-tokens 2048
```
