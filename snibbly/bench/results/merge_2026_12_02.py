#!/usr/bin/env python3
"""Merge the 2026-12-02 Caveling 2 Mini runs with the 2026-11-23 rows.

Same llama.cpp build (2392423) and same suite as 11-23, so quality rows for
inkling-mini (+@low, 16k cap) and coder-30b (4k cap) are reused as-is (temp 0,
fixed seed). New runs (raw-2026-12-02/):
  speed  — caveling-mini AND inkling-mini, vision captioner paused, so both
           speeds are measured the same way (11-23 inkling speed had the
           captioner sharing the CPU); coder-30b's 11-23 speed was already
           measured paused.
  cav16k — caveling-mini (+@low) quality + vision at the 16k cap.
  retry-math-easy-0 — one item re-asked after a load-race 500 (see below).

Writes compare-2026-12-02.json (one row per model).
"""
import json
import os

HERE = os.path.dirname(os.path.abspath(__file__))
RAW = os.path.join(HERE, "raw-2026-12-02")


def load(path):
    with open(path, encoding="utf-8") as f:
        return {r["spec"]: r for r in json.load(f)}


old = load(os.path.join(HERE, "compare-2026-11-23.json"))
speed = load(os.path.join(RAW, "compare-20261202-speed.json"))
cav = load(os.path.join(RAW, "compare-20261202-cav16k.json"))
# caveling-mini (high) item 0 (math easy) got HTTP 500: the vision captioner
# restarted after the speed suite and loaded vlm-8b just as caveling-mini was
# starting, so its first start crashed. Re-asked once on its own; see the file.
with open(os.path.join(RAW, "retry-math-easy-0.json"), encoding="utf-8") as f:
    retry = json.load(f)
assert cav["caveling-mini"]["quality"][0]["err"] and retry["kind"] == "math"
cav["caveling-mini"]["quality"][0] = retry


def with_speed(r, s, note):
    return dict(r, speed=s["speed"], load_and_first_s=s["load_and_first_s"], note=note)


PAUSED = "speed re-measured 2026-12-02 with the vision captioner paused"
rows = [
    with_speed(dict(cav["caveling-mini"], max_tokens=16384), speed["caveling-mini"], PAUSED),
    with_speed(dict(cav["caveling-mini@low"], max_tokens=16384), speed["caveling-mini"], PAUSED),
    with_speed(old["inkling-mini"], speed["inkling-mini"], PAUSED + "; quality from 2026-11-23"),
    with_speed(old["inkling-mini@low"], speed["inkling-mini"], PAUSED + "; quality from 2026-11-23"),
    old["coder-30b"],
]

out = os.path.join(HERE, "compare-2026-12-02.json")
with open(out, "w", encoding="utf-8", newline="\n") as f:
    json.dump(rows, f, indent=1)
print("wrote", out, [r["spec"] for r in rows])
