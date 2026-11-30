#!/usr/bin/env python3
"""World-build bake-off: 8 hard build prompts against the live Hermes agent,
one after another, with a comparison page (docs/hermes.md "World bake-off").

Run ON LADYBIRD's host (not in the hermes container: it drives the agent
through `docker exec`), from the synced stack dir:

    python3 /opt/stacks/hermes/scripts/world_bakeoff.py --label b1
    python3 .../world_bakeoff.py --label b2 --only maze,cat --timeout 1500

Each prompt runs `docker exec -u 1000 hermes hermes chat -q <prompt> --format
stream-json` (same config, SOUL.md, skills and tools as Telegram). Per prompt
it keeps the streamed transcript (with arrival times, even when the run
times out -- hermes_eval.run_streamed), then records: took_s, whether the
asset landed in the world, the agent's summary, worldsmith's gallery card
(critique score, preview rounds, problems, contact sheet), the tool calls
and each model turn's latency. Writes results.json + index.html (+ one
<key>.jsonl.txt transcript per prompt) into

    /opt/stacks/hermes/reports/world/bakeoff/<label>/
    -> https://ladybird.tail0e6756.ts.net:9123/world/bakeoff/<label>/

The page links each prompt's reference build from the showcase (built by
Claude in stacks/world/examples, not by the agent) for comparison.

Assets are named eval_<label>_<key>: worldsmith hard-deletes eval_* builds
an hour after it first sees them (WORLDSMITH_EVAL_TTL_S), so the world stays
clean; the gallery card and contact sheet stay. Stdlib only.
"""
import argparse
import datetime
import html
import json
import os
import re
import subprocess
import sys
import urllib.error
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import hermes_eval as he  # noqa: E402  (run_streamed, parse_stream, turn_latencies)

CONTAINER = os.environ.get("BAKEOFF_CONTAINER", "hermes")
WORLD_URL = os.environ.get("WORLD_URL", "http://127.0.0.1:8770").rstrip("/")
WORLD_PUBLIC = os.environ.get("WORLD_PUBLIC_URL", "http://192.168.0.13:8770").rstrip("/")
REPORTS = os.environ.get("BAKEOFF_REPORTS", "/opt/stacks/hermes/reports/world")
REPORTS_PUBLIC = "https://ladybird.tail0e6756.ts.net:9123/world"
DEFAULT_TIMEOUT = int(os.environ.get("BAKEOFF_TIMEOUT", "1200"))

# key -> (prompt with {name}, showcase asset built by Claude for comparison)
PROMPTS = {
    "maze": ("In the 3D world, build a 15x15 hedge maze near the lookout using code. Name it {name}. "
             "Just build it, don't ask me to confirm.", "hedge_maze"),
    "knot": ("In the 3D world, build a (3,7) torus-knot sculpture standing on a star-shaped plinth near the "
             "plaza. Name it {name}. Just build it, don't ask me to confirm.", "knot_sculpture"),
    "klein": ("In the 3D world, build a rainbow-coloured Klein bottle about 9 m tall near the pond. Name it "
              "{name}. Just build it, don't ask me to confirm.", "klein_bottle"),
    "gyroid": ("In the 3D world, build a gyroid voxel cloud made of about 2000 small cubes near the plaza. "
               "Name it {name}. Just build it, don't ask me to confirm.", "gyroid_cloud"),
    "staircase": ("In the 3D world, build a walkable spiral staircase 20 m tall near the lookout. Name it "
                  "{name}. Just build it, don't ask me to confirm.", "spiral_stair"),
    "minaret": ("In the 3D world, build a 15 m minaret with a balcony with battlements and a dome on top, "
                "near the pond. Name it {name}. Just build it, don't ask me to confirm.", "minaret"),
    "cat": ("In the 3D world, build a low-poly sitting cat near the plaza. Name it {name}. Just build it, "
            "don't ask me to confirm.", None),
    "horse": ("In the 3D world, build a low-poly standing horse near the plaza. Name it {name}. Just build "
              "it, don't ask me to confirm.", None),
}
NAME_OK = re.compile(r"^[a-z0-9][a-z0-9_-]{0,39}$")


def clean_label(label):
    """A label that keeps eval_<label>_<key> a valid asset name (<= 40)."""
    s = re.sub(r"[^a-z0-9]+", "_", str(label or "").lower()).strip("_")
    longest = max(len(k) for k in PROMPTS)
    s = s[: 40 - len("eval__") - longest]
    if not s:
        raise ValueError("label must contain letters or digits")
    return s


def asset_name(label, key):
    n = f"eval_{label}_{key}"
    assert NAME_OK.match(n), n
    return n


def chat_cmd(prompt):
    return ["docker", "exec", "-u", "1000", CONTAINER, "hermes", "chat", "-q", prompt, "--format", "stream-json"]


def stop_agent(prompt):
    """After a timeout: killing `docker exec` leaves the agent running inside
    the container, so stop it by its command line (no shell: pkill never
    matches itself)."""
    subprocess.run(["docker", "exec", CONTAINER, "pkill", "-f", "--", f"chat -q {prompt[:40]}"],
                   capture_output=True, timeout=30)


def delete_session(sid):
    if sid:
        subprocess.run(["docker", "exec", "-u", "1000", CONTAINER, "hermes", "sessions", "delete", sid, "--yes"],
                       capture_output=True, text=True, timeout=60)


# ---------------------------------------------------------------- facts after a run

def world_asset(name, opener=urllib.request.urlopen):
    """(placed, summary) for the asset from the world's open read API."""
    try:
        with opener(f"{WORLD_URL}/api/assets/{name}", timeout=20) as r:
            j = json.load(r)
    except urllib.error.HTTPError as e:
        if e.code == 404:
            return False, None
        return None, {"error": f"HTTP {e.code}"}
    except (OSError, ValueError) as e:
        return None, {"error": str(e)[:120]}
    spec = j.get("spec") or {}
    placed = bool(j.get("ok")) and not spec.get("destroyed") and spec.get("created_by") == "hermes"
    s = j.get("summary") or {}
    return placed, {k: s.get(k) for k in ("parts", "triangles", "instances", "size") if s.get(k) is not None}


def gallery_card(name, path=None):
    try:
        with open(path or os.path.join(REPORTS, "gallery.json"), encoding="utf-8") as f:
            items = json.load(f)
    except (OSError, ValueError):
        return {}
    return next((e for e in items if isinstance(e, dict) and e.get("name") == name), {})


def record(key, name, prompt, run, placed, summary, card, transcript=None):
    """One prompt's row for results.json, from the streamed run (`run` =
    run_streamed's dict), the world's answer and worldsmith's gallery card."""
    parsed = he.parse_stream([line for _, line in run["lines"]])
    calls = parsed["calls"]
    return {
        "key": key, "name": name, "prompt": prompt,
        "took_s": run["secs"], "timed_out": run["timed_out"],
        "placed": placed, "asset": summary,
        "summary": (parsed["answer"] or "")[:1200],
        "score": card.get("score"), "rounds": card.get("rounds"),
        "problems": card.get("problems") or [],
        "image": card.get("image"), "generator": card.get("source"),
        "tools": parsed["tools"],
        "builds": sum(1 for t in parsed["tools"] if t.endswith("build_from_code")),
        "failed_calls": sum(1 for c in calls if str(c.get("output", "")).startswith("FAILED")
                            or "is not a known tool name" in str(c.get("output", ""))),
        "turns_s": he.turn_latencies(he.timed_events(run["lines"])),
        "session_id": parsed.get("session_id"),
        "transcript": transcript,
    }


# ---------------------------------------------------------------- page

def render_html(label, rows, when):
    e = html.escape
    cards = []
    for r in rows:
        ref = PROMPTS.get(r["key"], (None, None))[1]
        ref_link = (f'<a href="{e(WORLD_PUBLIC)}/preview.html?name={e(ref)}&amp;views=front,three_quarter,top">'
                    f"reference ({e(ref)}, built by Claude)</a>" if ref else "no reference build")
        status = ("placed" if r["placed"] else "TIMEOUT" if r["timed_out"] else
                  "not placed" if r["placed"] is False else "unknown")
        img = (f'<a href="../../{e(r["image"])}"><img src="../../{e(r["image"])}" alt="{e(r["name"])}"></a>'
               if r.get("image") else '<div class="noimg">no preview</div>')
        turns = ", ".join(f"{t:g}" for t in r["turns_s"]) or "n/a"
        links = [ref_link]
        if r.get("transcript"):
            links.append(f'<a href="{e(r["transcript"])}">transcript</a>')
        if r.get("generator"):
            links.append(f'<a href="../../{e(r["generator"])}">generator</a>')
        cards.append(f"""<article class="card {'ok' if r['placed'] else 'bad'}">
{img}
<h2>{e(r['key'])} <span class="st">{e(status)}</span>
<span class="sc">{f"{r['score']}/10" if r.get('score') is not None else 'no score'}</span></h2>
<p class="p">{e(r['prompt'])}</p>
<p class="m">{r['took_s']:g} s · {r.get('rounds') or 0} preview round(s) · {r['builds']} build_from_code call(s) · {r['failed_calls']} failed call(s)</p>
<p class="m">model turns (s): {e(turns)}</p>
{f'<ul class="pr">{"".join(f"<li>{e(str(x))}</li>" for x in r["problems"][:4])}</ul>' if r['problems'] else ''}
<details><summary>agent's summary</summary><pre>{e(r['summary'] or '(none)')}</pre></details>
<details><summary>tools ({len(r['tools'])})</summary><pre>{e(chr(10).join(r['tools']))}</pre></details>
<p class="m">{' · '.join(links)}</p>
</article>""")
    placed = sum(1 for r in rows if r["placed"])
    return f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>World bake-off {e(label)}</title>
<style>
body {{ margin: 0; padding: 16px; font: 14px system-ui, sans-serif; background: #f2f4f6; color: #1d2329; }}
.grid {{ display: grid; grid-template-columns: repeat(auto-fill, minmax(min(100%, 560px), 1fr)); gap: 14px; }}
.card {{ background: #fff; border-radius: 8px; overflow: hidden; border-top: 4px solid #c0392b; padding-bottom: 8px; }}
.card.ok {{ border-color: #2e8b57; }} .card img {{ width: 100%; display: block; background: #e9edf1; }}
.noimg {{ padding: 40px; text-align: center; color: #8a939c; background: #e9edf1; }}
h2 {{ font-size: 16px; margin: 8px 12px 0; }} .st, .sc {{ font-size: 12px; background: #e3e7eb; border-radius: 10px; padding: 2px 8px; }}
.p {{ margin: 6px 12px; font-weight: 600; }} .m {{ margin: 4px 12px; color: #5b6570; font-size: 13px; }}
.pr {{ margin: 4px 12px 4px 28px; color: #8a3b12; font-size: 13px; padding: 0; }}
details {{ margin: 4px 12px; }} pre {{ white-space: pre-wrap; font-size: 12px; }}
</style></head><body>
<h1>World bake-off {e(label)}: {placed}/{len(rows)} placed</h1>
<p class="m">{e(when)} · each prompt run through the live agent (hermes chat -q) · contact sheets and scores from worldsmith's
gallery · "reference" = the showcase build made by Claude (stacks/world/examples) for comparison</p>
<div class="grid">
{"".join(cards)}
</div></body></html>
"""


def write_outputs(out_dir, label, rows, when):
    os.makedirs(out_dir, exist_ok=True)
    with open(os.path.join(out_dir, "results.json"), "w", encoding="utf-8", newline="\n") as f:
        json.dump({"label": label, "at": when, "results": rows}, f, indent=1, ensure_ascii=False)
    with open(os.path.join(out_dir, "index.html"), "w", encoding="utf-8", newline="\n") as f:
        f.write(render_html(label, rows, when))


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--label", required=True, help="run label, e.g. b1 (asset names eval_<label>_<key>)")
    ap.add_argument("--only", default="", help="comma-separated keys: " + ",".join(PROMPTS))
    ap.add_argument("--timeout", type=int, default=DEFAULT_TIMEOUT, help="seconds per prompt")
    ap.add_argument("--keep-sessions", action="store_true", help="don't delete the agent's sessions")
    ap.add_argument("--dry-run", action="store_true", help="print the prompts and exit")
    a = ap.parse_args(argv)
    label = clean_label(a.label)
    keys = [k for k in (a.only.split(",") if a.only else PROMPTS) if k]
    bad = [k for k in keys if k not in PROMPTS]
    if bad:
        ap.error(f"unknown keys {bad}; choose from {list(PROMPTS)}")
    out_dir = os.path.join(REPORTS, "bakeoff", label)
    when = datetime.datetime.now().astimezone().isoformat(timespec="seconds")
    rows = []
    for key in keys:
        name = asset_name(label, key)
        prompt = PROMPTS[key][0].format(name=name)
        if a.dry_run:
            print(f"{key}: {prompt}")
            continue
        tr = f"{key}.jsonl.txt"
        print(f"[{key}] {name} ...", flush=True)
        run = he.run_streamed(chat_cmd(prompt), a.timeout, os.path.join(out_dir, tr),
                              on_timeout=lambda p=prompt: stop_agent(p))
        placed, summary = world_asset(name)
        row = record(key, name, prompt, run, placed, summary, gallery_card(name), transcript=tr)
        rows.append(row)
        print(f"[{key}] {'placed' if placed else 'NOT placed'} in {row['took_s']} s, score {row['score']}, "
              f"turns {row['turns_s']}", flush=True)
        if not a.keep_sessions:
            delete_session(row["session_id"])
        write_outputs(out_dir, label, rows, when)  # after every prompt: a crash keeps what ran
    if rows:
        print(f"{sum(1 for r in rows if r['placed'])}/{len(rows)} placed -> {REPORTS_PUBLIC}/bakeoff/{label}/")
    return 0


if __name__ == "__main__":
    sys.exit(main())
