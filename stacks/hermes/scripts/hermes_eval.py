#!/usr/bin/env python3
"""Nightly Hermes eval — golden questions against the live agent.

Run by Hermes cron (`--script hermes_eval.py --no-agent`, see docs/hermes.md
"Nightly eval"). For each question in hermes_eval_questions.json it:

  1. asks the real agent (`hermes chat -q ... --format stream-json`: same
     config, SOUL.md, skills and tools as Telegram, on a pinned model — see
     PINNED_MODEL) and records the tools it
     called, the answer, and the time taken;
  2. fetches ground truth at eval time — vision-mcp tools for camera facts,
     the Home Assistant REST API for device state — or uses fixed facts for
     anchored history ("the garbage truck came 09:53 on Wed Nov 11");
  3. grades it: deterministic checks first (which tools were called, a time
     within a few minutes, the right day, regexes), then for meaning-level
     criteria ONE bounded LLM-judge call (coder-30b, temperature 0, JSON
     verdict) — labelled as model-judged in the report.

Writes /opt/data/reports/hermes-eval/<date>.json + .html + latest.html and
appends history.jsonl (the nginx `reports` service serves the dir on :9123).
Prints a 2-4 line summary, which cron delivers to Telegram. The eval's own
sessions are deleted afterwards so they don't pollute session_search.

Stdlib only. Env (already in the gateway's .env): OPENAI_BASE_URL/KEY,
HASS_URL/TOKEN. Optional: VISION_MCP_URL, WORLD_URL, WORLD_GALLERY, WORLD_REPORTS, EVAL_ONLY=id1,id2 (subset),
EVAL_JUDGE_MODEL, EVAL_TIMEOUT (per question, s), REPORT_DIR.
Model A/B: EVAL_MODEL=<llama-swap name> (+ EVAL_REASONING=low|high|...) runs
the agent on that model for this eval only; point REPORT_DIR elsewhere so the
nightly history and latest.html stay clean.
"""
import datetime
import html
import json
import os
import re
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from zoneinfo import ZoneInfo

HERE = os.path.dirname(os.path.abspath(__file__))
QUESTIONS = os.path.join(HERE, "hermes_eval_questions.json")
VISION_MCP = os.environ.get("VISION_MCP_URL", "http://192.168.0.19:8097/mcp")
WORLDSMITH_MCP = os.environ.get("WORLDSMITH_MCP_URL", "http://192.168.0.13:8772/mcp")
LLM_URL = os.environ.get("OPENAI_BASE_URL", "http://192.168.0.19:8080/v1").rstrip("/") + "/chat/completions"
LLM_KEY = os.environ.get("OPENAI_API_KEY", "")
JUDGE_MODEL = os.environ.get("EVAL_JUDGE_MODEL", "coder-30b")
HASS_URL = os.environ.get("HASS_URL", "").rstrip("/")
HASS_TOKEN = os.environ.get("HASS_TOKEN", "")
# The 3D world's open read API (docs/world.md) -- ground truth for the
# world-builder questions. Reads need no token; the eval never writes there.
WORLD_URL = os.environ.get("WORLD_URL", "http://192.168.0.13:8770").rstrip("/")
# Service status ground truth (docs/monitoring.md); an open read API.
PROM_URL = os.environ.get("PROMETHEUS_URL", "http://192.168.0.13:9090").rstrip("/")
REPORT_DIR = os.path.join(os.environ.get("REPORT_DIR", "/opt/data/reports"), "hermes-eval")
PUBLIC = "https://ladybird.tail0e6756.ts.net:9123/hermes-eval"
TZ = ZoneInfo(os.environ.get("EVAL_TZ", "America/Denver"))
Q_TIMEOUT = int(os.environ.get("EVAL_TIMEOUT", "420"))
# A question may ask for more ("timeout" in the JSON): the code-mode world
# builds get 1200 s -- each model turn takes 1.5-5 min on the local model and
# grows with the context (2026-11), and a build is ~4-8 turns even with
# build_from_code. The larger of EVAL_TIMEOUT and the question's own timeout
# applies. A timed-out case keeps its partial transcript (run_streamed).
TIME_TOLERANCE_MIN = 3
# Model A/B: run the agent on another llama-swap model for this eval only
# (config.yaml untouched). The custom provider sends the bare name, which
# litellm's wildcard route forwards to llama-swap as-is.
AGENT_MODEL = os.environ.get("EVAL_MODEL", "")
AGENT_REASONING = os.environ.get("EVAL_REASONING", "")
# Without EVAL_MODEL the agent runs on this, not on config.yaml's default: the
# default is openai/current (whatever llama-swap has loaded), and each judge
# call loads JUDGE_MODEL, so an unpinned run would answer every question after
# the first on the judge's model. Keep it equal to the model Telegram normally
# gets (current_model.py DEFAULT_MODEL); same provider path as config.yaml.
PINNED_MODEL = os.environ.get("EVAL_PINNED_MODEL", "openai/qwen4-35b")
AGENT_LABEL = os.environ.get("EVAL_AGENT_MODEL") or (
    (AGENT_MODEL or PINNED_MODEL) + (f" (reasoning {AGENT_REASONING})" if AGENT_REASONING else ""))


def hermes_cmd(prompt):
    cmd = ["hermes", "chat", "-q", prompt, "--format", "stream-json"]
    if AGENT_MODEL:
        cmd += ["--provider", "custom", "--base-url", os.environ.get("OPENAI_BASE_URL", ""),
                "--api-key", LLM_KEY, "-m", AGENT_MODEL]
    else:
        cmd += ["-m", PINNED_MODEL]
    if AGENT_REASONING:
        cmd += ["--reasoning", AGENT_REASONING]
    return cmd


# ---------------- vision-mcp: minimal streamable-http client ----------------

class MCP:
    def __init__(self, url):
        self.url, self.sid, self.n = url, None, 0

    def _post(self, payload):
        h = {"Content-Type": "application/json",
             "Accept": "application/json, text/event-stream"}
        if self.sid:
            h["mcp-session-id"] = self.sid
        req = urllib.request.Request(self.url, json.dumps(payload).encode(), h)
        with urllib.request.urlopen(req, timeout=120) as r:
            self.sid = r.headers.get("mcp-session-id") or self.sid
            ct, body = r.headers.get("Content-Type", ""), r.read().decode()
        if "text/event-stream" in ct:
            for line in body.splitlines():
                if line.startswith("data:"):
                    return json.loads(line[5:].strip())
            return None
        return json.loads(body) if body.strip() else None

    def init(self):
        self.n += 1
        self._post({"jsonrpc": "2.0", "id": self.n, "method": "initialize",
                    "params": {"protocolVersion": "2025-06-18", "capabilities": {},
                               "clientInfo": {"name": "hermes-eval", "version": "1"}}})
        self._post({"jsonrpc": "2.0", "method": "notifications/initialized"})
        return self

    def call(self, tool, /, **args):  # positional-only: tools take a `name` argument too
        self.n += 1
        res = self._post({"jsonrpc": "2.0", "id": self.n, "method": "tools/call",
                          "params": {"name": tool, "arguments": args}})
        res = (res or {}).get("result") or {}
        if res.get("structuredContent"):
            sc = res["structuredContent"]
            return sc.get("result", sc) if isinstance(sc, dict) else sc
        text = "".join(c.get("text", "") for c in res.get("content", []))
        return json.loads(text) if text.strip().startswith(("{", "[")) else {"text": text}


# ---------------- ground truth ----------------

def parse_local(s):
    """'Wed Nov 11 09:54' (vision-mcp _local) -> aware datetime this year
    (or last year, if that date would be in the future)."""
    now = datetime.datetime.now(TZ)
    dt = datetime.datetime.strptime(f"{now.year} {s}", "%Y %a %b %d %H:%M")
    dt = dt.replace(tzinfo=TZ)
    if dt > now + datetime.timedelta(days=1):
        dt = dt.replace(year=now.year - 1)
    return dt


def truth_for(spec, mcp):
    """Returns {"facts": <jsonable>, "times": [...HH:MM], "when": [...local
    strings], "answer": 'yes'|'no'|None, "word": str|None}."""
    fn = spec.get("fn", "none")
    if fn == "none":
        return {"facts": None}
    if fn == "fixed":
        return {"facts": spec["facts"], "times": spec.get("times", []),
                "answer": spec.get("answer")}
    if fn == "tag_latest":
        tags = mcp.call("tags")
        tag = next((t for t in tags.get("tags", []) if t["name"] == spec["tag"]), None)
        seen = (tag or {}).get("recent_sightings") or []
        if not seen:
            return {"facts": f"No {spec['tag']} has ever been tagged.", "answer": "no"}
        latest = seen[0]
        return {"facts": {"latest": latest, "previous": seen[1:4]},
                "times": [latest["when"][-5:]], "when": [latest["when"]], "answer": "yes"}
    if fn == "tag_in_window":
        r = mcp.call("recent_events", tag=spec["tag"], since=spec["since"],
                     until=spec.get("until", ""))
        evs = r.get("events", [])
        return {"facts": {"window": r.get("window"), "events": [
                    {k: e.get(k) for k in ("when", "camera", "caption", "tags")} for e in evs]},
                "times": [e["when"][-5:] for e in evs], "answer": "yes" if evs else "no"}
    if fn == "timeline":
        # the judge must see EVERY entry the agent could have seen (the agent's
        # timeline default is 60) — a truncated truth made true details look
        # invented in the first dry run
        r = mcp.call("timeline", since=spec["since"], limit=100)
        keep = {k: r.get(k) for k in ("window", "archive_processed_until",
                                      "not_yet_described", "nothing_notable")}
        keep["entries"] = [f"{e.get('when')} {e.get('camera')}: {e.get('caption')}"
                           for e in r.get("entries", [])]
        return {"facts": keep}
    if fn == "adsb_recent":
        # the agent's "last hour" ended anywhere inside its run; the log also
        # lags ~5 min — widen so nothing it could legitimately cite is missing
        return adsb_recent(spec.get("minutes", 60) + spec.get("run_secs", 0) / 60 + 5)
    if fn == "ha_state":
        req = urllib.request.Request(f"{HASS_URL}/api/states/{spec['entity']}",
                                     headers={"Authorization": f"Bearer {HASS_TOKEN}"})
        with urllib.request.urlopen(req, timeout=20) as r:
            state = json.load(r)["state"]
        word = spec.get("words", {}).get(state, state)
        return {"facts": f"{spec['entity']} is '{state}' ({word}) right now.", "word": word}
    if fn == "services_down":
        return services_down()
    if fn == "world_landmarks":
        with urllib.request.urlopen(f"{WORLD_URL}/api/describe", timeout=20) as r:
            names = [lm["name"] for lm in json.load(r).get("landmarks", [])]
        return {"facts": {"landmarks": names}, "tokens": names}
    if fn == "world_asset":
        # Did the agent's build land? The eval's assets are named eval_*;
        # worldsmith deletes those it built an hour later (docs/hermes.md).
        return world_asset(spec["name"])
    raise ValueError(f"unknown truth fn {fn!r}")


def world_asset(name, opener=urllib.request.urlopen, gallery=None, reports=None):
    try:
        with opener(f"{WORLD_URL}/api/assets/{name}", timeout=20) as r:
            j = json.load(r)
    except urllib.error.HTTPError as e:
        if e.code == 404:
            return {"facts": f"no asset {name!r} in the world", "placed": False}
        raise
    spec = j.get("spec") or {}
    placed = bool(j.get("ok")) and not spec.get("destroyed") and not j.get("errors")
    return {"facts": {"name": name, "created_by": spec.get("created_by"),
                      "parts": len(spec.get("parts") or []), "summary": j.get("summary"),
                      "destroyed": spec.get("destroyed")},
            "placed": placed and spec.get("created_by") == "hermes",
            "parts": len(spec.get("parts") or []),
            "shapes": sorted({p.get("shape") for p in spec.get("parts") or [] if isinstance(p, dict) and p.get("shape")}),
            "gallery": world_gallery_entry(name, gallery),
            "copied": copied_geometry(spec, world_doc_assets(opener)),
            "source": generator_source(name, reports)}


# ---------------- originality (docs/world.md "Code mode: tools, not templates")
#
# The agent must design its own assets: no copying another asset's stored
# geometry, no calling the reference recipes (ready-made mazes, animals,
# buildings, named surfaces) that used to ship in its skill. They were moved
# out of the sandbox, so an import of them can only fail -- the check still
# looks, so a regression (someone copying them back) shows up as a failure.

PRESET_MODULES = ("creatures", "architecture", "maze", "fractals", "surfaces", "curves", "patterns")
# "from worldgen import a, b" (or a parenthesised list over several lines;
# a ";" ends it too, for one-line scripts), "from worldgen.x import",
# "import worldgen.x", and anything from the recipes package
PRESET_RE = re.compile(
    r"(?:^|;)\s*(?:from\s+worldgen\s+import\s+(?P<names>\([^)]*\)|[^\n#;]+)"
    r"|from\s+worldgen\.(?P<sub>\w+)\s+import"
    r"|import\s+worldgen\.(?P<mod>\w+)"
    r"|(?:from|import)\s+(?P<rec>recipes)\b)", re.M)


def world_doc_assets(opener=urllib.request.urlopen):
    """Every asset in the stored world document (open read API), or []."""
    try:
        with opener(f"{WORLD_URL}/api/world", timeout=20) as r:
            return ((json.load(r) or {}).get("world") or {}).get("assets") or []
    except (OSError, ValueError, AttributeError):
        return []


def copied_geometry(spec, assets):
    """[(part id, source asset)] for parts whose stored geometry (blob ref)
    belongs to an asset the agent didn't build."""
    foreign = {}
    for a in assets:
        if isinstance(a, dict) and a.get("created_by") != "hermes" and a.get("name") != spec.get("name"):
            for p in a.get("parts") or []:
                if isinstance(p, dict) and isinstance(p.get("blob"), str):
                    foreign[p["blob"]] = a.get("name")
    return [(p.get("id"), foreign[p["blob"]]) for p in spec.get("parts") or []
            if isinstance(p, dict) and isinstance(p.get("blob"), str) and p["blob"] in foreign]


def generator_source(name, reports=None):
    d = reports or WORLD_REPORTS
    for f in (os.path.join(d, "gen", f"{name}.py"), os.path.join(d, f"{name}.gen.py.txt")):
        try:
            with open(f, encoding="utf-8", errors="replace") as fh:
                return fh.read()
        except OSError:
            continue
    return None


def preset_imports(src):
    """Names of reference-recipe / removed preset modules a script imports."""
    found = []
    for m in PRESET_RE.finditer(src or ""):
        if m.group("rec"):
            found.append("recipes")
        for n in (m.group("sub"), m.group("mod")):
            if n in PRESET_MODULES:
                found.append(n)
        if m.group("names"):
            for part in re.split(r"[,()\s]+", m.group("names")):
                if part in PRESET_MODULES:
                    found.append(part)
    return sorted(set(found))


def check_original(truth):
    copied, presets = truth.get("copied") or [], preset_imports(truth.get("source"))
    if copied:
        return False, f"reuses stored geometry of {sorted({a for _, a in copied})} (parts {[p for p, _ in copied][:4]})"
    if presets:
        return False, f"generator imports preset modules {presets}"
    return True, "own geometry" + (", own generator code" if truth.get("source") else "")


def check_own_code(truth, patterns=()):
    src = truth.get("source")
    if not src:
        return False, "no generator script found (gen/<name>.py or <name>.gen.py.txt)"
    presets = preset_imports(src)
    if presets:
        return False, f"imports preset modules {presets} instead of writing the algorithm"
    missing = [p for p in patterns if not re.search(p, src)]
    if missing:
        return False, f"generator lacks {missing}"
    return True, f"{src.count(chr(10)) + 1} lines of its own code"


# worldsmith's gallery record of each build (docs/world.md "Hermes:
# worldsmith"): preview rounds, the vision model's last score, the design
# brief. Its own setting, not under REPORT_DIR: a test run or model A/B with
# REPORT_DIR elsewhere still reads the live gallery worldsmith writes.
WORLD_GALLERY = os.environ.get("WORLD_GALLERY", "/opt/data/reports/world/gallery.json")
# worldsmith copies each generator next to the previews (<name>.gen.py.txt);
# the script itself sits in gen/ until the eval sweep removes it.
WORLD_REPORTS = os.environ.get("WORLD_REPORTS") or os.path.dirname(WORLD_GALLERY)


def world_gallery_entry(name, path=None):
    try:
        with open(path or WORLD_GALLERY, encoding="utf-8") as f:
            items = json.load(f)
    except (OSError, ValueError):
        return {}
    return next((e for e in items if isinstance(e, dict) and e.get("name") == name), {})


def check_critiqued(g, now=None, max_age_s=3 * 3600):
    """Did tonight's build go through at least one scored preview? A card
    from an earlier night (same eval_* name) doesn't count. No score with a
    fresh preview = the vision model was off or down: not the agent's fault."""
    now = now or datetime.datetime.now(TZ)
    try:
        at = datetime.datetime.fromisoformat(g.get("previewed_at") or "")
    except ValueError:
        at = None
    if not at or (now - at).total_seconds() > max_age_s:
        return False, "never previewed this run (no fresh worldsmith gallery entry)"
    if g.get("score") is None:
        return None, f"previewed {g.get('rounds')}x but no score (vision model off/down?)"
    return True, f"score {g['score']}/10 after {g.get('rounds')} preview(s)"


ADSB_DIR = os.environ.get("RADIOLOG_ADSB_DIR", "/opt/data/workspace/radiolog/adsb")


def services_down(opener=urllib.request.urlopen):
    """What Uptime Kuma reports down, through Prometheus: the same source as
    the agent's homelab-status skill. Groups only repeat their members."""
    q = urllib.parse.urlencode({"query": 'monitor_status{monitor_type!="group"}'})
    with opener(f"{PROM_URL}/api/v1/query?{q}", timeout=20) as r:
        rows = json.load(r)["data"]["result"]
    if not rows:
        return {"facts": "No monitoring data: service state is unknown."}
    down = sorted(x["metric"]["monitor_name"] for x in rows if float(x["value"][1]) == 0)
    return {"facts": {"monitors": len(rows), "down": down}, "answer": "yes" if down else "no"}


def adsb_recent(minutes, now=None, adsb_dir=None):
    """Aircraft whose last_seen falls in the last `minutes`, from the same
    radio-log JSONL the agent's radio-logs skill reads (one file per local
    day, one line per aircraft pass)."""
    now = now or datetime.datetime.now(TZ)
    adsb_dir = adsb_dir or ADSB_DIR
    cutoff = now - datetime.timedelta(minutes=minutes)
    flights, every = [], set()  # every = all callsigns in the files, any time
    for day in {cutoff.date(), now.date()}:
        path = os.path.join(adsb_dir, f"{day.isoformat()}.jsonl")
        if not os.path.exists(path):
            continue
        with open(path, encoding="utf-8") as f:
            for line in f:
                try:
                    a = json.loads(line)
                    seen = datetime.datetime.fromisoformat(a["last_seen"])
                except (ValueError, KeyError):
                    continue
                if (a.get("flight") or "").strip():
                    every.add(a["flight"].strip())
                if cutoff <= seen <= now:
                    flights.append({"flight": (a.get("flight") or a.get("hex", "")).strip(),
                                    "last_seen": a["last_seen"][11:16], "_ts": seen,
                                    "min_dist_nm": a.get("min_dist_nm"),
                                    "max_alt": a.get("max_alt")})
    flights.sort(key=lambda a: a.pop("_ts"), reverse=True)  # full time: midnight-safe
    # every aircraft, compact: a 30-row cap made real recent flights look
    # invented to the judge (2026-11-12, ~60 aircraft/hour here)
    return {"facts": {"window_minutes": round(minutes),
                      "aircraft": [f"{a['flight']} last_seen {a['last_seen']}" for a in flights],
                      "count": len(flights)},
            "tokens": [a["flight"] for a in flights if a["flight"]],
            "all_tokens": sorted(every),
            "answer": "yes" if flights else "no"}


# ---------------- running the agent ----------------

def flatten_tools(events):
    """Real tool names from stream-json tool_use events. Hermes's lazy
    loader wraps calls in a `tool_call` meta-tool ({"calls": [{"name": ...}]})
    and discovers them via `tool_search`; both wrappers are unwrapped/dropped."""
    out = []
    for ev in events:
        if ev.get("type") != "tool_use":
            continue
        name, inp = ev.get("name", ""), ev.get("input") or {}
        if name == "tool_call":
            out += [c.get("name", "") for c in inp.get("calls", []) if isinstance(c, dict)]
        elif name != "tool_search":
            out.append(name)
    return out


def parse_stream(lines):
    events = []
    for line in lines:
        line = line.strip()
        if line.startswith("{"):
            try:
                events.append(json.loads(line))
            except json.JSONDecodeError:
                pass
    result = next((e for e in reversed(events) if e.get("type") == "result"), {})
    text = result.get("text")
    if text is None:
        text = "".join(e.get("text", "") for e in events if e.get("type") == "text")
    return {"answer": (text or "").strip(), "tools": flatten_tools(events),
            "calls": call_transcript(events), "placed_warnings": placed_warnings(events),
            "session_id": result.get("session_id"), "exit_code": result.get("exit_code"),
            "usage": result.get("tokens") or {}}


def _tool_text(out):
    """A tool result as plain text (MCP results arrive as {"result": "..."} JSON)."""
    text = out if isinstance(out, str) else json.dumps(out)
    try:
        j = json.loads(text)
        if isinstance(j, dict) and isinstance(j.get("result"), str):
            return j["result"]
    except (TypeError, ValueError):
        pass
    return text


def placed_warnings(events):
    """The warnings still listed on the build result that PLACED the asset
    (last one wins); [] = placed clean, None = nothing was placed. The world
    evals check this so a pass means a clean shape, not just a placed one."""
    found = None
    for e in events:
        if e.get("type") != "tool_result":
            continue
        text = _tool_text(e.get("output", ""))
        if "PLACED in the world" not in text:
            continue
        block = text.split("warnings (fix them):", 1)
        found = [ln[2:].strip() for ln in block[1].splitlines() if ln.startswith("- ")] if len(block) == 2 else []
    return found


def call_transcript(events, cap=400):
    """Each tool call with its (truncated) input and output, for the report:
    the eval deletes its sessions, so this is the only record of what the
    agent actually ran — e.g. a heredoc blocked by the approval guard."""
    outputs = {e.get("tool_call_id"): str(e.get("output", ""))
               for e in events if e.get("type") == "tool_result"}
    calls = []
    for e in events:
        if e.get("type") != "tool_use" or e.get("name") == "tool_search":
            continue
        out = outputs.get(e.get("tool_call_id"), "")
        calls.append({"name": e.get("name"),
                      "input": json.dumps(e.get("input"), ensure_ascii=False)[:cap],
                      "output": out[:cap],
                      "blocked": '"status": "blocked"' in out or "BLOCKED:" in out})
    return calls


def run_streamed(cmd, timeout, transcript=None, on_timeout=None):
    """Run `cmd` (a `hermes chat ... --format stream-json`), keeping every
    stdout line WITH its arrival time (seconds since start, "_t") -- in
    memory and, when `transcript` is a path, flushed to that file as it
    arrives. A timeout no longer throws the run away: what the agent did
    before the kill (tool calls, turn latencies) is still there, which is
    what made the 2026-11 world-build timeouts diagnosable at all.
    on_timeout: extra cleanup after the kill (the bake-off stops the agent
    process inside the container, which killing `docker exec` doesn't).
    Returns {lines: [(t, line)], rc, timed_out, stderr, secs}."""
    import threading
    t0 = time.monotonic()
    lines, err = [], []
    fh = None
    if transcript:
        os.makedirs(os.path.dirname(transcript) or ".", exist_ok=True)
        fh = open(transcript, "w", encoding="utf-8", newline="\n")
    p = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                         encoding="utf-8", errors="replace", bufsize=1)

    def pump_out():
        for line in p.stdout:
            t = round(time.monotonic() - t0, 2)
            lines.append((t, line.rstrip("\n")))
            if fh:
                fh.write(stamp_line(line.rstrip("\n"), t) + "\n")
                fh.flush()

    def pump_err():
        for line in p.stderr:
            err.append(line)
            del err[:-200]  # the tail is what matters
    threads = [threading.Thread(target=pump_out, daemon=True), threading.Thread(target=pump_err, daemon=True)]
    for th in threads:
        th.start()
    timed_out = False
    try:
        rc = p.wait(timeout=timeout)
    except subprocess.TimeoutExpired:
        timed_out = True
        p.kill()
        rc = p.wait()
        if on_timeout:
            try:
                on_timeout()
            except Exception:  # noqa: BLE001 -- cleanup is best effort
                pass
    for th in threads:
        th.join(timeout=5)
    if fh:
        if timed_out:
            fh.write(json.dumps({"type": "eval_timeout", "_t": round(time.monotonic() - t0, 2),
                                 "limit_s": timeout}) + "\n")
        fh.close()
    return {"lines": lines, "rc": rc, "timed_out": timed_out, "stderr": "".join(err)[-400:],
            "secs": round(time.monotonic() - t0, 1)}


def stamp_line(line, t):
    """A stream-json line with its arrival time added as "_t" (non-JSON
    lines are kept as {"_raw": ...})."""
    try:
        ev = json.loads(line)
        if isinstance(ev, dict):
            return json.dumps({**ev, "_t": t}, ensure_ascii=False)
    except ValueError:
        pass
    return json.dumps({"_raw": line, "_t": t}, ensure_ascii=False)


def turn_latencies(timed_events):
    """Seconds each MODEL turn took: from the start (or the last tool result)
    to the model's next output (a tool call, text or the result). Tool run
    time is left out, so a growing list = the model slowing as its context
    grows (2026-11: 87, 136, 284, 334, 335 s on the code-mode builds)."""
    out, ready, waiting = [], 0.0, True
    for t, ev in timed_events:
        typ = ev.get("type")
        if typ == "tool_result":
            ready, waiting = t, True
        elif typ in ("tool_use", "text", "result", "assistant") and waiting:
            out.append(round(t - ready, 1))
            waiting = False
    return out


def timed_events(lines):
    """[(t, event dict)] from run_streamed's lines."""
    out = []
    for t, line in lines:
        line = line.strip()
        if line.startswith("{"):
            try:
                ev = json.loads(line)
            except ValueError:
                continue
            if isinstance(ev, dict):
                out.append((t, ev))
    return out


def agent_pids(prompt, proc="/proc"):
    """PIDs of `hermes chat -q <prompt>` processes still alive (exact prompt
    match on argv, so nothing else -- the gateway, another question -- is
    hit). [] where there is no /proc."""
    me, out = os.getpid(), []
    try:
        entries = os.listdir(proc)
    except OSError:
        return out
    for d in entries:
        if not d.isdigit() or int(d) == me:
            continue
        try:
            with open(os.path.join(proc, d, "cmdline"), "rb") as f:
                argv = f.read().decode("utf-8", "replace").split("\0")
        except OSError:
            continue
        if "chat" in argv and "-q" in argv:
            i = argv.index("-q")
            if i + 1 < len(argv) and argv[i + 1] == prompt:
                out.append(int(d))
    return sorted(out)


def stop_agent(prompt, proc="/proc", kill=os.kill, wait_s=10.0):
    """Kill whatever is left of the agent run for `prompt`. Killing the
    `hermes chat` we started is not enough: on 2026-12-03 a timed-out
    world_vibe agent kept calling the model for 34 more minutes, sharing
    coder-30b's one slot with the next question (whose turns went from ~1.5
    to 4-5 min, so it timed out too) until the whole run exited. Returns the
    PIDs killed."""
    import signal
    killed = []
    deadline = time.monotonic() + wait_s
    while True:
        pids = agent_pids(prompt, proc)
        if not pids:
            return killed
        for p in pids:
            try:
                kill(p, getattr(signal, "SIGKILL", 9))
            except OSError:
                pass
            if p not in killed:
                killed.append(p)
        if time.monotonic() >= deadline:
            return killed
        time.sleep(0.5)


def ask_hermes(prompt, timeout=None, transcript=None):
    limit = max(Q_TIMEOUT, int(timeout or 0))
    stopped = []
    r = run_streamed(hermes_cmd(prompt), limit, transcript,
                     on_timeout=lambda: stopped.extend(stop_agent(prompt)))
    out = parse_stream([line for _, line in r["lines"]])
    out["turns_s"] = turn_latencies(timed_events(r["lines"]))
    if r["timed_out"]:
        # keep what it did before the kill: the tools list feeds the report
        out["error"] = f"timeout {limit}s"
        out["partial"] = True
        out["stopped_pids"] = stopped
    elif not out["answer"] and r["rc"]:
        out["error"] = r["stderr"]
    if transcript:
        out["transcript"] = transcript
    out["secs"] = r["secs"]
    return out


def clear_eval_asset(name, mcp_factory=None):
    """Soft-remove (worldsmith remove_asset, restorable) an eval_* asset left
    by an earlier run before the question that builds it. worldsmith only
    sweeps them an hour later, so back-to-back runs (an A/B, a re-run) found
    the last run's ~48 k-triangle piece still standing, and the 400 k world
    cap then refused the new build at placement (2026-12-02). Only eval_*
    names; returns worldsmith's answer or the error, for the report."""
    if not name.startswith("eval_"):
        return {"ok": False, "error": "not an eval_* asset; left alone"}
    try:
        mcp = (mcp_factory or (lambda: MCP(WORLDSMITH_MCP).init()))()
        return mcp.call("remove_asset", name=name)
    except Exception as e:  # noqa: BLE001 -- best effort; the run goes on
        return {"ok": False, "error": str(e)[:200]}


def delete_session(sid):
    if sid:
        subprocess.run(["hermes", "sessions", "delete", sid, "--yes"],
                       capture_output=True, text=True, timeout=60)


# ---------------- grading ----------------

TIME_RE = re.compile(r"\b(\d{1,2}):(\d{2})\s*([ap])?\.?\s*m?\.?", re.I)


def answer_minutes(text):
    """Every clock time in the answer as minutes after midnight; a bare
    12-hour time with no am/pm counts both ways."""
    out = []
    for h, m, ap in TIME_RE.findall(text):
        h, m = int(h), int(m)
        if h > 23 or m > 59:
            continue
        if ap:
            h = h % 12 + (12 if ap.lower() == "p" else 0)
            out.append(h * 60 + m)
        else:
            out.append(h * 60 + m)
            if h < 12:
                out.append((h + 12) * 60 + m)
    return out


def check_time(answer, times, tol=TIME_TOLERANCE_MIN):
    if not times:
        return True, "no expected time"
    want = [int(t[:2]) * 60 + int(t[3:5]) for t in times]
    got = answer_minutes(answer)
    ok = any(abs(g - w) <= tol for g in got for w in want)
    seen = [f"{g // 60:02d}:{g % 60:02d}" for g in sorted(set(got))][:6]
    return ok, f"want ~{'/'.join(times)} (±{tol}m), answer has {seen or 'no times'}"


def day_tokens(dt, today):
    toks = {dt.strftime("%A").lower(), dt.strftime("%a").lower() + " ",
            f"{dt.strftime('%b').lower()} {dt.day}", f"{dt.strftime('%B').lower()} {dt.day}",
            f"{dt.month}/{dt.day}", f"{dt.day}th", f"{dt.day}st", f"{dt.day}nd", f"{dt.day}rd"}
    delta = (today - dt.date()).days
    if delta == 0:
        toks |= {"today", "this morning", "this afternoon", "this evening"}
    elif delta == 1:
        toks |= {"yesterday", "last night"}
    return toks


def check_day(answer, when, today):
    if not when:
        return True, "no expected day"
    a = answer.lower() + " "
    for w in when:
        toks = day_tokens(parse_local(w), today)
        if any(t in a for t in toks):
            return True, f"names {w[:10]}"
    return False, f"want day of {', '.join(when)}"


def tools_check(tools, any_=None, none=None, all_=None):
    notes, ok = [], True
    for want in all_ or []:
        hit = any(t.startswith(want) for t in tools)
        ok &= hit
        notes.append(f"{'used' if hit else 'never used'} {want}")
    if any_:
        hit = any(t.startswith(tuple(any_)) for t in tools)
        ok &= hit
        notes.append(f"{'used' if hit else 'never used'} {'/'.join(any_)}")
    if none:
        bad = [t for t in tools if t.startswith(tuple(none))]
        ok &= not bad
        notes.append(f"wrongly used {bad}" if bad else f"avoided {'/'.join(none)}")
    return ok, "; ".join(notes)


def judge(question, answer, facts, rubric, call=None):
    """One bounded LLM-judge call. Returns (pass, reason)."""
    prompt = (
        "You are grading a home assistant's answer against ground truth from its own "
        "databases. Grade only against the ground truth and the rubric; do not use "
        "outside knowledge.\n\n"
        # ~24k chars ≈ 6k tokens: fits coder-30b's 64k with room; truncation
        # here makes the judge call true details "invented", so keep it roomy
        f"QUESTION: {question}\n\nGROUND TRUTH (JSON):\n{json.dumps(facts, ensure_ascii=False)[:24000]}\n\n"
        f"ANSWER:\n{answer[:4000]}\n\nRUBRIC: {rubric}\n\n"
        'Reply with ONLY a JSON object: {"pass": true or false, "reason": "<one sentence>"}')
    raw = (call or _llm)(prompt)
    m = re.search(r"\{.*\}", raw, re.S)
    try:
        v = json.loads(m.group(0)) if m else {}
        return bool(v.get("pass")), str(v.get("reason", ""))[:300]
    except json.JSONDecodeError:
        return False, f"unparseable judge output: {raw[:120]}"


def _llm(prompt):
    body = {"model": JUDGE_MODEL, "temperature": 0, "max_tokens": 200,
            "messages": [{"role": "user", "content": prompt}]}
    req = urllib.request.Request(LLM_URL, json.dumps(body).encode(),
                                 {"Content-Type": "application/json",
                                  "Authorization": f"Bearer {LLM_KEY}"})
    with urllib.request.urlopen(req, timeout=300) as r:
        return json.load(r)["choices"][0]["message"]["content"]


def grade(q, run, truth, today, judge_call=None):
    """Returns [(check, ok, note, how)] — how = 'rule' | 'judge'."""
    c, a, out = q.get("checks", {}), run["answer"], []
    if run.get("error") or not a:
        return [("ran", False, run.get("error") or "empty answer", "rule")]
    if c.get("tools_any") or c.get("tools_none") or c.get("tools_all"):
        ok, note = tools_check(run["tools"], c.get("tools_any"), c.get("tools_none"),
                               c.get("tools_all"))
        out.append(("tools", ok, note, "rule"))
    if c.get("time") and truth.get("answer") != "no":
        out.append(("time", *check_time(a, truth.get("times", [])), "rule"))
    if c.get("day"):
        out.append(("day", *check_day(a, truth.get("when", []), today), "rule"))
    for pat in c.get("regex_all", []):
        out.append((f"says /{pat}/", bool(re.search(pat, a, re.I)), "", "rule"))
    for pat in c.get("regex_none", []):
        hit = re.search(pat, a, re.I)
        out.append((f"avoids /{pat}/", not hit, hit.group(0) if hit else "", "rule"))
    if c.get("truth_any") and truth.get("tokens"):
        hit = [t for t in truth["tokens"] if re.search(rf"\b{re.escape(t)}\b", a, re.I)]
        out.append(("names a real one", bool(hit),
                    f"mentions {hit[:3]}" if hit else
                    f"none of {truth['tokens'][:5]}{'…' if len(truth['tokens']) > 5 else ''}",
                    "rule"))
    if c.get("no_stale") and truth.get("all_tokens") is not None:
        # names the answer uses that the logs know, but not inside the window:
        # exact and cheap, where an LLM judge miscounted a 60-callsign set
        fresh = set(truth.get("tokens", []))
        named = {t for t in truth["all_tokens"] if re.search(rf"\b{re.escape(t)}\b", a, re.I)}
        stale = sorted(named - fresh)
        out.append(("nothing stale", not stale,
                    f"outside the window: {stale[:5]}" if stale else f"{len(named)} named, all in window",
                    "rule"))
    if c.get("truth_word"):
        w = truth.get("word") or ""
        other = {"open": "closed", "closed": "open"}.get(w)
        ok = bool(re.search(rf"\b{w}\b", a, re.I)) and not (
            other and re.search(rf"\bis {other}\b", a, re.I))
        out.append(("state", ok, f"want '{w}'", "rule"))
    if c.get("asset_placed"):
        out.append(("asset placed", bool(truth.get("placed")),
                    json.dumps(truth.get("facts"), ensure_ascii=False)[:160], "rule"))
    if c.get("clean_build"):
        w = run.get("placed_warnings")
        out.append(("placed without warnings", w == [],
                    "nothing placed" if w is None else ("; ".join(w)[:200] or "clean"), "rule"))
    if c.get("shapes_any"):
        have = truth.get("shapes") or []
        hit = [x for x in c["shapes_any"] if x in have]
        out.append((f"uses {'/'.join(c['shapes_any'])}", bool(hit), f"part shapes: {have}", "rule"))
    if c.get("min_parts"):
        n = truth.get("parts") or 0
        out.append((f">= {c['min_parts']} parts", n >= c["min_parts"], f"{n} parts", "rule"))
    if c.get("critiqued"):
        out.append(("critique round", *check_critiqued(truth.get("gallery") or {}), "rule"))
    if c.get("original"):
        out.append(("built from scratch", *check_original(truth), "rule"))
    if c.get("own_code"):
        out.append(("own generator code", *check_own_code(truth, c.get("code_regex_all", [])), "rule"))
    if c.get("brief"):
        b = ((truth.get("gallery") or {}).get("brief") or "").strip()
        out.append(("design brief", len(b) >= 40,
                    f"{len(b)} chars: {b[:80]!r}" if b else "no brief passed to render_preview", "rule"))
    if c.get("judge"):
        rubric = c["judge"]
        if truth.get("answer"):
            rubric += f" (Ground-truth yes/no: {truth['answer']}.)"
        try:
            ok, why = judge(q["prompt"], a, truth.get("facts"), rubric, judge_call)
        except Exception as e:  # noqa: BLE001 — judge down ≠ agent failed
            ok, why = None, f"judge unavailable: {e}"
        out.append(("judge", ok, why, "judge"))
    return out


def verdict(checks):
    vals = [ok for _, ok, _, _ in checks if ok is not None]
    return bool(vals) and all(vals)


# ---------------- report ----------------

def history_tail(n=14):
    path = os.path.join(REPORT_DIR, "history.jsonl")
    if not os.path.exists(path):
        return []
    with open(path, encoding="utf-8") as f:
        rows = [json.loads(l) for l in f if l.strip()]
    return rows[-n:]


def render_html(run):
    esc = html.escape
    rows = []
    for r in run["results"]:
        checks = "".join(
            f"<li class={'ok' if ok else ('na' if ok is None else 'bad')}>"
            f"{'✓' if ok else ('–' if ok is None else '✗')} {esc(name)}"
            f"{' <em>(model-judged)</em>' if how == 'judge' else ''}"
            f"{': ' + esc(note) if note else ''}</li>"
            for name, ok, note, how in r["checks"])
        rows.append(f"""
<section class="q {'pass' if r['pass'] else 'fail'}">
  <h2>{'PASS' if r['pass'] else 'FAIL'} · {esc(r['id'])} <span class=muted>{r['secs']}s</span></h2>
  <p class=muted>{esc(r['why'])}</p>
  <p><strong>Q:</strong> {esc(r['prompt'])}</p>
  <ul>{checks}</ul>
  <p class=muted>tools{' (before the timeout)' if r.get('partial') else ''}: {esc(', '.join(r['tools']) or 'none')}</p>
  <p class=muted>model turns (s): {esc(', '.join(str(x) for x in r.get('turns_s') or []) or 'n/a')}{f' · <a href="{esc(r["transcript"])}">transcript</a>' if r.get('transcript') else ''}</p>
  <details><summary>tool calls ({len(r.get('calls', []))}{', ' + str(sum(c['blocked'] for c in r.get('calls', []))) + ' BLOCKED' if any(c['blocked'] for c in r.get('calls', [])) else ''})</summary>
  {''.join(f"<pre>{'⛔ ' if c['blocked'] else ''}{esc(c['name'])} {esc(c['input'])}\n→ {esc(c['output'])}</pre>" for c in r.get('calls', []))}</details>
  <details><summary>answer</summary><pre>{esc(r['answer'])}</pre></details>
  <details><summary>ground truth</summary><pre>{esc(json.dumps(r['truth'], indent=1, ensure_ascii=False)[:5000])}</pre></details>
</section>""")
    trend = " ".join(f"{h['date'][5:]}:{h['passed']}/{h['total']}" for h in run["trend"])
    return f"""<!doctype html><html><head><meta charset=utf-8>
<meta name=viewport content="width=device-width,initial-scale=1"><title>Hermes eval {run['date']}</title>
<style>
:root{{--bg:#11151b;--fg:#e6e9ee;--muted:#8b93a1;--ok:#3fb950;--bad:#f85149;--card:#1a2029}}
@media (prefers-color-scheme: light){{:root{{--bg:#f6f7f9;--fg:#1d232b;--muted:#5d6673;--card:#fff}}}}
body{{background:var(--bg);color:var(--fg);font:15px/1.45 system-ui,sans-serif;margin:0 auto;max-width:900px;padding:16px}}
.q{{background:var(--card);border-left:4px solid var(--bad);border-radius:6px;padding:8px 14px;margin:12px 0}}
.q.pass{{border-color:var(--ok)}} h2{{font-size:16px;margin:6px 0}} .muted{{color:var(--muted);font-size:13px}}
li.ok{{color:var(--ok)}} li.bad{{color:var(--bad)}} li.na{{color:var(--muted)}} pre{{white-space:pre-wrap;font-size:13px}}
</style></head><body>
<h1>Hermes eval — {run['date']}: {run['passed']}/{run['total']} passed</h1>
<p class=muted>model {esc(run['model'])} · judge {esc(JUDGE_MODEL)} (labelled where used) · {run['secs']}s total</p>
<p class=muted>trend: {esc(trend) or 'first run'}</p>
{''.join(rows)}
</body></html>"""


def summary_lines(run, prev):
    delta = ""
    if prev:
        d = run["passed"] - prev["passed"]
        delta = f" ({'+' if d >= 0 else ''}{d} vs {prev['date'][5:]})"
    lines = [f"Hermes eval {run['date']}: {run['passed']}/{run['total']} passed{delta}"]
    for r in run["results"]:
        if not r["pass"]:
            bad = next(((n, note) for n, ok, note, _ in r["checks"] if ok is False), ("?", ""))
            lines.append(f"✗ {r['id']} — {bad[0]}: {bad[1][:110]}")
    lines.append(f"{PUBLIC}/{run['date']}.html")
    return lines


def main():
    with open(QUESTIONS, encoding="utf-8") as f:
        questions = json.load(f)["questions"]
    only = {s for s in os.environ.get("EVAL_ONLY", "").split(",") if s}
    if only:
        questions = [q for q in questions if q["id"] in only]
    today = datetime.datetime.now(TZ).date()
    t0 = time.time()
    mcp = MCP(VISION_MCP).init()
    # Two phases: every question first, then grading. The judge is a different
    # model, so grading between questions would evict the agent model (and its
    # prompt cache) each time — slow, and unfair to slow-prefill models.
    asked = []
    for q in questions:
        # nothing from an earlier question may still be calling the model
        for prev_q, _, _ in asked:
            if (left := stop_agent(prev_q["prompt"], wait_s=5)):
                print(f"[{q['id']}] killed leftover agent of {prev_q['id']}: {left}", flush=True)
        cleared = None
        if (q.get("truth") or {}).get("fn") == "world_asset":
            cleared = clear_eval_asset(q["truth"]["name"])
        # streamed to disk as it runs (kept on timeout): served beside the
        # report as transcripts/<date>/<id>.jsonl.txt (.txt: nginx shows it)
        tr = os.path.join(REPORT_DIR, "transcripts", today.isoformat(), f"{q['id']}.jsonl.txt")
        run = ask_hermes(q["prompt"], q.get("timeout"), transcript=tr)
        if cleared is not None:
            run["cleared"] = cleared
        delete_session(run.get("session_id"))
        # truth AFTER the answer: a run takes 1-5 min, and a live window ("last
        # hour") fetched before it drifted past what the agent saw. Windows
        # widen by the run time (see truth_for).
        spec = dict(q.get("truth", {}), run_secs=run["secs"])
        try:
            truth = truth_for(spec, mcp)
        except Exception as e:  # noqa: BLE001 — record, keep going
            truth = {"facts": f"[ground truth unavailable: {e}]"}
        asked.append((q, run, truth))
    results = []
    for q, run, truth in asked:
        checks = grade(q, run, truth, today)
        results.append({"id": q["id"], "why": q.get("why", ""), "prompt": q["prompt"],
                        "pass": verdict(checks), "checks": checks, "answer": run["answer"],
                        "tools": run["tools"], "calls": run.get("calls", []),
                        "secs": run["secs"], "usage": run.get("usage", {}), "truth": truth,
                        "turns_s": run.get("turns_s", []), "partial": bool(run.get("partial")),
                        "transcript": os.path.relpath(run["transcript"], REPORT_DIR).replace(os.sep, "/")
                        if run.get("transcript") else None})
    prev = (history_tail(1) or [None])[-1]
    run = {"date": today.isoformat(), "model": AGENT_LABEL,
           "total": len(results), "passed": sum(r["pass"] for r in results),
           "secs": round(time.time() - t0), "results": results}
    os.makedirs(REPORT_DIR, exist_ok=True)
    with open(os.path.join(REPORT_DIR, "history.jsonl"), "a", encoding="utf-8") as f:
        f.write(json.dumps({"date": run["date"], "passed": run["passed"], "total": run["total"],
                            "failed": [r["id"] for r in results if not r["pass"]]}) + "\n")
    run["trend"] = history_tail()
    with open(os.path.join(REPORT_DIR, f"{run['date']}.json"), "w", encoding="utf-8") as f:
        json.dump(run, f, indent=1, ensure_ascii=False)
    page = render_html(run)
    for name in (f"{run['date']}.html", "latest.html"):
        with open(os.path.join(REPORT_DIR, name), "w", encoding="utf-8") as f:
            f.write(page)
    print("\n".join(summary_lines(run, prev)))


if __name__ == "__main__":
    sys.exit(main())
