#!/usr/bin/env python3
"""Beagleton grows at night: 2-3 short agent runs, each adding one thing to the
town and one entry to its journal (docs/world/town.md "The night shift").

Run by Hermes cron (`--script beagleton_night.py --no-agent`). It prints nothing,
so nobody's phone buzzes at 1 am; beagleton_postcard.py tells the story in the
morning. What happened goes to data/logs/beagleton/<date>.json.

The agent decides what to build. This script only decides WHEN:
  - never while someone is talking to the agent, or did in the last 15 min; a
    message that arrives during a run stops the run at once;
  - never while snibbly is warm, or when its temperature can't be read;
  - never past the deadline, so the 03:15 eval has the model to itself.

One off, now:  docker exec -u 1000 -e BEAGLETON_BUILDS=1 hermes python3 /opt/data/scripts/beagleton_night.py
"""
import glob
import json
import os
import random
import sqlite3
import subprocess
import sys
import time
import urllib.request
from datetime import datetime

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import hermes_eval as he  # noqa: E402  stop_agent, parse_stream, delete_session, PINNED_MODEL

DATA = os.environ.get("HERMES_DATA", "/opt/data")
TOWN = os.environ.get("BEAGLETON_WORLD", "beagleton")
WORLD_API = os.environ.get("WORLD_API", "http://127.0.0.1:8770").rstrip("/")
PROM = os.environ.get("PROM_URL", "http://127.0.0.1:9090").rstrip("/")
JOURNAL = os.environ.get("BEAGLETON_JOURNAL", f"{DATA}/reports/world/{TOWN}/journal.json")
LOG_DIR = os.environ.get("BEAGLETON_LOGS", f"{DATA}/logs/beagleton")

IDLE_S = 15 * 60  # quiet this long before a run starts
RUN_S = 20 * 60  # one build
NOTE_S = 7 * 60  # the extra run that writes a forgotten journal entry
NIGHT_S = 2 * 3600  # the whole script; cron.script_timeout_seconds is 7800
COOLDOWN_S = 10 * 60  # between runs
START_BELOW_C = 65
STOP_ABOVE_C = 88  # 86 was normal in the longest image test; the freezes were never this hot
POLL_S = 5
KEEP_LOGS = 30

BUILD_PROMPT = (
    "It is night in Beagleton, the small town in the 3D world that you grow on your own. Load the world-builder skill, "
    "then call town_plan: it has the spirit of the town and its story so far. Decide what happens next in the life of the "
    "town, and build exactly ONE thing that follows from it (place=true). Once it is placed, write it down with "
    "town_journal. Nobody is awake: don't ask anything, decide yourself."
)
NOTE_PROMPT = (
    "In Beagleton, the town in the 3D world, you just built \"{asset}\", but its journal entry is missing. Call town_plan "
    "for the story so far, then town_journal once, for this asset. Build and change nothing. Don't ask anything."
)


def get_json(url, timeout=15):
    with urllib.request.urlopen(url, timeout=timeout) as r:
        return json.load(r)


def last_human_message(data=DATA):
    """Unix time of the newest message a person sent the agent, in any profile
    (Telegram, dashboard). Script runs ("oneshot", "cron") don't count."""
    newest = 0.0
    for path in [f"{data}/state.db", *glob.glob(f"{data}/profiles/*/state.db")]:
        try:
            c = sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=5)
            try:
                row = c.execute(
                    "SELECT max(m.timestamp) FROM messages m JOIN sessions s ON s.id = m.session_id "
                    "WHERE m.role = 'user' AND s.source NOT IN ('oneshot', 'cron')").fetchone()
            finally:
                c.close()
        except sqlite3.Error as e:
            print(f"{path}: {e}", file=sys.stderr)
            return time.time()  # can't tell: act as if someone is there
        newest = max(newest, (row and row[0]) or 0.0)
    return newest


def other_runs(proc="/proc"):
    """Is another scripted agent run going (an eval, someone testing)?"""
    for d in os.listdir(proc) if os.path.isdir(proc) else []:
        if d.isdigit():
            try:
                with open(f"{proc}/{d}/cmdline", "rb") as f:
                    argv = f.read().decode("utf-8", "replace").split("\0")
            except OSError:
                continue
            if "chat" in argv and "-q" in argv:
                return True
    return False


def hottest():
    """The hottest GPU on snibbly in C, or None when it can't be read."""
    try:
        rows = get_json(f"{PROM}/api/v1/query?query=nvidia_smi_temperature_gpu")["data"]["result"]
        return max(float(r["value"][1]) for r in rows)
    except (OSError, ValueError, KeyError):
        return None


def not_now():
    """Why a run can't start at this moment, or None."""
    if time.time() - last_human_message() < IDLE_S:
        return "someone was talking to the agent"
    if other_runs():
        return "another agent run was going"
    t = hottest()
    if t is None:
        return "snibbly's temperature could not be read"
    if t >= START_BELOW_C:
        return f"snibbly was warm ({t:.0f} C)"
    return None


def standing():
    """Names of what stands in the town."""
    d = get_json(f"{WORLD_API}/api/worlds/{TOWN}/describe")
    return {a["name"] for a in d.get("assets", [])}


def journaled():
    try:
        with open(JOURNAL, encoding="utf-8") as f:
            return {e.get("asset") for e in json.load(f).get("entries", [])}
    except (OSError, ValueError):
        return set()


def run_agent(prompt, limit, log_path):
    """One agent run. -> {"end": "done" | "timeout" | "message" | "hot", ...}"""
    t0, began = time.monotonic(), time.time()
    end = "done"
    with open(log_path, "w", encoding="utf-8") as out:
        p = subprocess.Popen(["hermes", "chat", "-q", prompt, "--format", "stream-json", "-m", he.PINNED_MODEL],
                             stdin=subprocess.DEVNULL, stdout=out, stderr=subprocess.DEVNULL)
        checked = 0.0
        while p.poll() is None:
            time.sleep(POLL_S)
            if last_human_message() > began:
                end = "message"
            elif time.monotonic() - t0 > limit:
                end = "timeout"
            elif time.monotonic() - checked > 30:
                checked = time.monotonic()
                if (hottest() or 0) >= STOP_ABOVE_C:
                    end = "hot"
            if end != "done":
                p.kill()
                p.wait()
                he.stop_agent(prompt)  # the run's own child outlives the kill
                break
    with open(log_path, encoding="utf-8") as f:
        r = he.parse_stream(f.read().splitlines())
    he.delete_session(r.get("session_id"))
    return {"end": end, "secs": round(time.monotonic() - t0), "said": (r.get("answer") or "")[-600:]}


def build_one(n, log):
    before = standing()
    r = run_agent(BUILD_PROMPT, RUN_S, f"{LOG_DIR}/{log}-{n}.jsonl")
    r["built"] = sorted(standing() - before)
    missing = [a for a in r["built"] if a not in journaled()]
    if missing and r["end"] in ("done", "timeout"):
        note = run_agent(NOTE_PROMPT.format(asset=missing[0]), NOTE_S, f"{LOG_DIR}/{log}-{n}-note.jsonl")
        r["note"] = note["end"]
    return r


def tidy(keep=KEEP_LOGS):
    for pattern in ("*.json", "*.jsonl"):
        for f in sorted(glob.glob(f"{LOG_DIR}/{pattern}"), key=os.path.getmtime)[:-keep * (1 if pattern == "*.json" else 4)]:
            os.remove(f)


def night(want, sleep=time.sleep):
    """Up to `want` builds before the deadline. Returns the log it wrote."""
    os.makedirs(LOG_DIR, exist_ok=True)
    deadline = time.monotonic() + NIGHT_S
    name = datetime.now().strftime("%Y-%m-%d")
    log = {"date": name, "wanted": want, "runs": [], "held": []}
    built = 0
    while built < want and time.monotonic() + RUN_S + NOTE_S < deadline:
        why = not_now()
        if why:
            if why not in log["held"]:
                log["held"].append(why)
            sleep(120)
            continue
        try:
            r = build_one(len(log["runs"]) + 1, name)
        except OSError as e:  # the world server is down: nothing to build in
            log["held"].append(f"the world could not be reached ({e})")
            break
        log["runs"].append(r)
        built += bool(r["built"])
        with open(f"{LOG_DIR}/{name}.json", "w", encoding="utf-8") as f:
            json.dump(log, f, ensure_ascii=False, indent=1)
        if len(log["runs"]) >= want + 1:  # one spare for a run that placed nothing
            break
        if built < want:
            sleep(COOLDOWN_S)
    with open(f"{LOG_DIR}/{name}.json", "w", encoding="utf-8") as f:
        json.dump(log, f, ensure_ascii=False, indent=1)
    tidy()
    return log


if __name__ == "__main__":
    night(int(os.environ.get("BEAGLETON_BUILDS") or random.choice((2, 3))))
