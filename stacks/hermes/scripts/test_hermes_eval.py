"""Tests for hermes_eval.py's pure logic: stream parsing, tool unwrapping,
time/day matching, grading and verdicts. No Hermes, MCP or HA needed."""

import datetime
import io
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import hermes_eval as he  # noqa: E402

STREAM = [
    '{"type": "system", "subtype": "init"}',
    '{"type": "tool_use", "name": "tool_search", "input": {"queries": ["camera"]}}',
    '{"type": "tool_use", "name": "tool_call", "input": {"calls": [{"name": "mcp__vision__tags", "arguments": {}}, {"name": "mcp__vision__recent_events"}]}}',
    '{"type": "tool_use", "name": "ha_get_state", "input": {}}',
    '{"type": "text", "text": "partial"}',
    'not json at all',
    '{"type": "result", "session_id": "local-abc", "exit_code": 0, "text": "Yes, at 9:54 AM on Wednesday."}',
]


def test_parse_stream_unwraps_meta_tools_and_takes_result_text():
    out = he.parse_stream(STREAM)
    assert out["tools"] == ["mcp__vision__tags", "mcp__vision__recent_events", "ha_get_state"]
    assert out["answer"] == "Yes, at 9:54 AM on Wednesday."
    assert out["session_id"] == "local-abc"


def test_parse_stream_falls_back_to_text_events():
    out = he.parse_stream(['{"type":"text","text":"Hel"}', '{"type":"text","text":"lo"}'])
    assert out["answer"] == "Hello" and out["tools"] == []


def test_services_down_lists_down_monitors_and_flags_no_data():
    def opener(rows):
        return lambda url, timeout: io.BytesIO(json.dumps({"data": {"result": rows}}).encode())
    rows = [{"metric": {"monitor_name": n}, "value": [0, v]} for n, v in (("Immich", "0"), ("n8n", "1"))]
    t = he.services_down(opener(rows))
    assert t["facts"] == {"monitors": 2, "down": ["Immich"]} and t["answer"] == "yes"
    assert "unknown" in he.services_down(opener([]))["facts"]


def test_answer_minutes_handles_12h_and_24h():
    assert 9 * 60 + 54 in he.answer_minutes("at 9:54 AM")
    assert 21 * 60 + 5 in he.answer_minutes("at 9:05 pm")
    assert he.answer_minutes("at 12:30 a.m.") == [30]
    bare = he.answer_minutes("around 7:21")          # no am/pm: both readings
    assert 7 * 60 + 21 in bare and 19 * 60 + 21 in bare
    assert he.answer_minutes("ratio 99:99") == []


def test_check_time_tolerance():
    assert he.check_time("It came at 9:54 AM.", ["09:53"])[0]
    assert not he.check_time("It came at 10:10 AM.", ["09:53"])[0]
    assert not he.check_time("It came this morning.", ["09:53"])[0]
    assert he.check_time("anything", [])[0]


def test_check_day_accepts_weekday_date_or_relative_word():
    today = datetime.date(2026, 11, 13)               # a Friday
    assert he.check_day("on Wednesday at 9:54", ["Wed Nov 11 09:54"], today)[0]
    assert he.check_day("on November 11th", ["Wed Nov 11 09:54"], today)[0]
    assert he.check_day("yesterday at 9:54", ["Thu Nov 12 09:54"], today)[0]
    assert not he.check_day("on Tuesday", ["Wed Nov 11 09:54"], today)[0]


def test_tools_check():
    assert he.tools_check(["mcp__vision__tags"], ["mcp__vision__"], ["ha_"])[0]
    ok, note = he.tools_check(["mcp__vision__tags", "ha_get_state"], ["mcp__vision__"], ["ha_"])
    assert not ok and "ha_get_state" in note
    assert not he.tools_check([], ["ha_"])[0]


def test_judge_parses_json_and_survives_garbage():
    ok, why = he.judge("q", "a", {"x": 1}, "r",
                       call=lambda p: 'Sure: {"pass": true, "reason": "matches"}')
    assert ok and why == "matches"
    assert he.judge("q", "a", {}, "r", call=lambda p: "PASS!!")[0] is False


def test_grade_combines_rule_and_judge_checks():
    q = {"prompt": "Did it come?", "checks": {"tools_any": ["mcp__vision__"], "tools_none": ["ha_"],
                                              "time": True, "judge": "say yes"}}
    run = {"answer": "Yes — 9:54 AM.", "tools": ["mcp__vision__recent_events"]}
    truth = {"facts": "yes 09:53", "times": ["09:53"], "answer": "yes"}
    seen = {}

    def fake(prompt):
        seen["p"] = prompt
        return '{"pass": true, "reason": "ok"}'

    checks = he.grade(q, run, truth, datetime.date(2026, 11, 13), judge_call=fake)
    assert [c[0] for c in checks] == ["tools", "time", "judge"]
    assert he.verdict(checks)
    assert "Ground-truth yes/no: yes" in seen["p"]


def test_grade_skips_time_when_truth_is_no_and_fails_empty_answers():
    q = {"prompt": "?", "checks": {"time": True}}
    assert he.grade(q, {"answer": "No.", "tools": []}, {"answer": "no", "times": []},
                    datetime.date.today()) == []
    bad = he.grade(q, {"answer": "", "tools": [], "error": "timeout 420s"}, {}, datetime.date.today())
    assert not he.verdict(bad) and bad[0][2] == "timeout 420s"


def test_truth_word_rejects_contradiction():
    q = {"prompt": "?", "checks": {"truth_word": True}}
    good = he.grade(q, {"answer": "The garage door is closed.", "tools": []}, {"word": "closed"},
                    datetime.date.today())
    bad = he.grade(q, {"answer": "It is open, not closed.", "tools": []}, {"word": "closed"},
                   datetime.date.today())
    assert he.verdict(good) and not he.verdict(bad)


def test_verdict_ignores_unavailable_judge_but_needs_a_real_check():
    assert he.verdict([("tools", True, "", "rule"), ("judge", None, "down", "judge")])
    assert not he.verdict([("judge", None, "down", "judge")])


def test_summary_lines_lists_failures_and_delta():
    run = {"date": "2026-11-13", "passed": 7, "total": 9, "results": [
        {"id": "a", "pass": True, "checks": []},
        {"id": "b", "pass": False, "checks": [("tools", True, "", "rule"),
                                              ("time", False, "want ~09:53", "rule")]}]}
    lines = he.summary_lines(run, {"date": "2026-11-12", "passed": 5})
    assert lines[0] == "Hermes eval 2026-11-13: 7/9 passed (+2 vs 11-12)"
    assert lines[1].startswith("✗ b — time: want ~09:53")
    assert lines[-1].endswith("/2026-11-13.html")


def test_question_file_is_valid():
    with open(he.QUESTIONS, encoding="utf-8") as f:
        qs = json.load(f)["questions"]
    ids = [q["id"] for q in qs]
    assert len(ids) == len(set(ids))
    known = {"tools_any", "tools_none", "time", "day", "regex_all", "regex_none",
             "truth_word", "truth_any", "no_stale", "judge", "tools_all", "asset_placed",
             "critiqued", "brief", "min_parts", "shapes_any", "original", "own_code", "code_regex_all",
             "clean_build"}
    fns = {"none", "fixed", "tag_latest", "tag_in_window", "timeline", "ha_state",
           "adsb_recent", "world_landmarks", "world_asset", "services_down"}
    for q in qs:
        assert q["prompt"] and q.get("why")
        assert isinstance(q.get("timeout", 0), int), q["id"]
        assert set(q.get("checks", {})) <= known, q["id"]
        assert q.get("truth", {}).get("fn", "none") in fns, q["id"]


def test_adsb_recent_reads_window_across_midnight(tmp_path):
    tz = he.TZ

    def line(flight, seen):
        return json.dumps({"hex": "abc", "flight": flight, "last_seen": seen,
                           "min_dist_nm": 3.0, "max_alt": 9000}) + "\n"
    (tmp_path / "2026-11-12.jsonl").write_text(
        line("OLD1", "2026-11-12T02:30:00-07:00") + line("LATE1", "2026-11-12T23:40:00-07:00"))
    (tmp_path / "2026-11-13.jsonl").write_text(
        line("NEW1  ", "2026-11-13T00:10:00-07:00") + "garbage\n")
    now = datetime.datetime(2026, 11, 13, 0, 20, tzinfo=tz)
    t = he.adsb_recent(60, now=now, adsb_dir=str(tmp_path))
    assert t["tokens"] == ["NEW1", "LATE1"] and t["answer"] == "yes"
    assert he.adsb_recent(5, now=now, adsb_dir=str(tmp_path))["answer"] == "no"


def test_truth_any_requires_a_real_callsign():
    q = {"prompt": "?", "checks": {"truth_any": True}}
    truth = {"tokens": ["SKW4643", "UAL12"]}
    ok = he.grade(q, {"answer": "SKW4643 passed at 19:15.", "tools": []}, truth, datetime.date.today())
    bad = he.grade(q, {"answer": "SKW5551 overnight.", "tools": []}, truth, datetime.date.today())
    assert he.verdict(ok) and not he.verdict(bad)


def test_call_transcript_pairs_results_and_flags_blocked():
    events = [json.loads(l) for l in [
        '{"type": "tool_use", "name": "tool_search", "tool_call_id": "s", "input": {}}',
        '{"type": "tool_use", "name": "terminal", "tool_call_id": "a", "input": {"command": "python3 - <<EOF"}}',
        '{"type": "tool_result", "tool_call_id": "a", "output": "{\\"status\\": \\"blocked\\"}"}',
        '{"type": "tool_use", "name": "terminal", "tool_call_id": "b", "input": {"command": "ls"}}',
        '{"type": "tool_result", "tool_call_id": "b", "output": "x.jsonl"}']]
    calls = he.call_transcript(events)
    assert [c["blocked"] for c in calls] == [True, False]
    assert calls[1]["output"] == "x.jsonl" and "ls" in calls[1]["input"]


def test_adsb_truth_lists_every_aircraft(tmp_path):
    now = datetime.datetime(2026, 11, 13, 0, 30, tzinfo=he.TZ)
    rows = "".join(json.dumps({"hex": f"h{i}", "flight": f"F{i}",
                               "last_seen": f"2026-11-13T00:{i % 30:02d}:00-07:00"}) + "\n"
                   for i in range(45))
    (tmp_path / "2026-11-13.jsonl").write_text(rows)
    t = he.adsb_recent(60, now=now, adsb_dir=str(tmp_path))
    assert t["facts"]["count"] == 45 and len(t["facts"]["aircraft"]) == 45


def test_no_stale_flags_callsigns_from_outside_the_window():
    q = {"prompt": "?", "checks": {"no_stale": True}}
    truth = {"tokens": ["UAL504", "SKW4666"], "all_tokens": ["UAL504", "SKW4666", "SKW5551"]}
    today = datetime.date.today()
    good = he.grade(q, {"answer": "UAL504 and SKW4666 passed.", "tools": []}, truth, today)
    bad = he.grade(q, {"answer": "UAL504, and earlier SKW5551.", "tools": []}, truth, today)
    assert he.verdict(good)
    assert not he.verdict(bad) and "SKW5551" in bad[0][2]


def test_hermes_cmd_default_pins_the_model(monkeypatch):
    # config.yaml's default is openai/current, which would follow the judge's
    # model after the first judged question
    monkeypatch.setattr(he, "AGENT_MODEL", "")
    monkeypatch.setattr(he, "AGENT_REASONING", "")
    assert he.hermes_cmd("hi") == ["hermes", "chat", "-q", "hi", "--format", "stream-json",
                                   "-m", "openai/qwen4-35b"]


def test_hermes_cmd_model_override(monkeypatch):
    monkeypatch.setattr(he, "AGENT_MODEL", "vl-30b")
    monkeypatch.setattr(he, "AGENT_REASONING", "low")
    monkeypatch.setattr(he, "LLM_KEY", "k")
    monkeypatch.setenv("OPENAI_BASE_URL", "http://x:8080/v1")
    cmd = he.hermes_cmd("hi")
    assert cmd[cmd.index("--provider") + 1] == "custom"
    assert cmd[cmd.index("--base-url") + 1] == "http://x:8080/v1"
    assert cmd[cmd.index("-m") + 1] == "vl-30b"
    assert cmd[cmd.index("--reasoning") + 1] == "low"


def test_tools_all_needs_every_listed_tool():
    tools = ["mcp__worldsmith__describe_world", "mcp__worldsmith__validate_spec"]
    ok, note = he.tools_check(tools, all_=["mcp__worldsmith__validate_spec", "mcp__worldsmith__place_asset"])
    assert not ok and "never used mcp__worldsmith__place_asset" in note
    assert he.tools_check(tools + ["mcp__worldsmith__place_asset"],
                          all_=["mcp__worldsmith__validate_spec", "mcp__worldsmith__place_asset"])[0]


class _Resp:
    def __init__(self, body):
        self.body = json.dumps(body).encode()

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def read(self, *a):
        return self.body


def test_world_asset_truth_and_asset_placed_check():
    import urllib.error
    spec = {"name": "eval_mailbox", "created_by": "hermes", "parts": [{}, {}]}
    t = he.world_asset("eval_mailbox", opener=lambda url, timeout: _Resp({"ok": True, "spec": spec, "errors": []}))
    assert t["placed"] and t["facts"]["parts"] == 2
    gone = {**spec, "destroyed": {"at": "2026-11-29T00:00:00Z"}}
    assert not he.world_asset("x", opener=lambda u, timeout: _Resp({"ok": True, "spec": gone}))["placed"]
    hand = {**spec, "created_by": None}
    assert not he.world_asset("x", opener=lambda u, timeout: _Resp({"ok": True, "spec": hand}))["placed"]

    def missing(url, timeout):
        raise urllib.error.HTTPError(url, 404, "nf", {}, None)
    assert he.world_asset("x", opener=missing) == {"facts": "no asset 'x' in the world", "placed": False}

    q = {"prompt": "build", "checks": {"tools_all": ["mcp__worldsmith__place_asset"], "asset_placed": True}}
    run = {"answer": "Placed eval_mailbox by the plaza.", "tools": ["mcp__worldsmith__place_asset"]}
    checks = he.grade(q, run, t, datetime.date(2026, 11, 29))
    assert he.verdict(checks) and [c[0] for c in checks] == ["tools", "asset placed"]
    assert not he.verdict(he.grade(q, run, {"placed": False, "facts": "no asset"}, datetime.date(2026, 11, 29)))


def test_world_design_loop_checks(tmp_path):
    now = datetime.datetime(2026, 11, 29, 3, 30, tzinfo=he.TZ)
    gallery = tmp_path / "gallery.json"
    gallery.write_text(json.dumps([
        {"name": "eval_lighthouse", "score": 6, "rounds": 3, "previewed_at": "2026-11-29T03:20:00-07:00",
         "brief": "Concept: a striped lighthouse.\nPalette: white, red, slate."},
        {"name": "eval_mailbox", "score": 8, "rounds": 1, "previewed_at": "2026-11-28T03:20:00-07:00"}]))
    spec = {"name": "eval_lighthouse", "created_by": "hermes", "parts": [{}] * 9}
    t = he.world_asset("eval_lighthouse", opener=lambda u, timeout: _Resp({"ok": True, "spec": spec}),
                       gallery=str(gallery))
    assert t["parts"] == 9 and t["gallery"]["rounds"] == 3
    assert he.check_critiqued(t["gallery"], now=now) == (True, "score 6/10 after 3 preview(s)")
    # last night's card for the same name is not tonight's preview
    stale = he.world_gallery_entry("eval_mailbox", str(gallery))
    assert he.check_critiqued(stale, now=now)[0] is False
    assert he.check_critiqued({}, now=now)[0] is False
    # fresh preview without a score = vision model down: skipped, not failed
    assert he.check_critiqued({"previewed_at": "2026-11-29T03:25:00-07:00", "rounds": 1}, now=now)[0] is None

    q = {"prompt": "build", "checks": {"asset_placed": True, "brief": True, "min_parts": 8}}
    run = {"answer": "Built eval_lighthouse.", "tools": []}
    checks = he.grade(q, run, t, datetime.date(2026, 11, 29))
    assert he.verdict(checks) and [c[0] for c in checks] == ["asset placed", ">= 8 parts", "design brief"]
    thin = {**t, "parts": 3, "gallery": {}}
    bad = {c[0]: c[1] for c in he.grade(q, run, thin, datetime.date(2026, 11, 29))}
    assert bad == {"asset placed": True, ">= 8 parts": False, "design brief": False}


def test_code_mode_checks_and_per_question_timeout(monkeypatch):
    spec = {"name": "eval_maze", "created_by": "hermes",
            "parts": [{"shape": "box"}, {"shape": "extrude", "blob": "ab" * 32}]}
    t = he.world_asset("eval_maze", opener=lambda u, timeout: _Resp({"ok": True, "spec": spec}))
    assert t["shapes"] == ["box", "extrude"]
    q = {"prompt": "build", "checks": {"tools_any": ["terminal", "execute_code"],
                                       "tools_all": ["mcp__worldsmith__place_from_file"],
                                       "asset_placed": True, "shapes_any": ["extrude", "instances"]}}
    run = {"answer": "Built eval_maze.", "tools": ["terminal", "mcp__worldsmith__place_from_file"]}
    checks = he.grade(q, run, t, datetime.date(2026, 11, 29))
    assert he.verdict(checks) and [c[0] for c in checks] == ["tools", "asset placed", "uses extrude/instances"]
    hand = {**t, "shapes": ["box"]}
    assert not he.verdict(he.grade(q, run, hand, datetime.date(2026, 11, 29)))
    no_code = {**run, "tools": ["mcp__worldsmith__place_asset"]}
    assert not he.verdict(he.grade(q, no_code, t, datetime.date(2026, 11, 29)))

    seen = {}

    def fake_run(cmd, timeout, transcript=None, on_timeout=None):
        seen["timeout"] = timeout
        return {"lines": [(80.0, '{"type": "tool_use", "name": "tool_call", "input": {"calls": '
                                 '[{"name": "mcp__worldsmith__describe_world"}]}}')],
                "rc": -9, "timed_out": True, "stderr": "", "secs": float(timeout)}
    monkeypatch.setattr(he, "run_streamed", fake_run)
    r = he.ask_hermes("x", 1200)
    assert r["error"] == "timeout 1200s" and seen["timeout"] == 1200
    # the tools it called before the kill survive the timeout
    assert r["partial"] and r["tools"] == ["mcp__worldsmith__describe_world"] and r["turns_s"] == [80.0]
    assert he.ask_hermes("x")["error"] == f"timeout {he.Q_TIMEOUT}s"


FAKE_AGENT = """import json, sys, time
def ev(**k):
    print(json.dumps(k), flush=True)
ev(type="system", subtype="init")
time.sleep(0.3)
ev(type="tool_use", name="tool_call", tool_call_id="a", input={"calls": [{"name": "mcp__worldsmith__build_from_code"}]})
ev(type="tool_result", tool_call_id="a", output="FAILED at run: NameError")
print("not json", flush=True)
time.sleep(float(sys.argv[1]))
ev(type="result", text="done", session_id="s1")
"""


def test_run_streamed_keeps_a_partial_transcript_on_timeout(tmp_path):
    agent = tmp_path / "agent.py"
    agent.write_text(FAKE_AGENT, encoding="utf-8")
    tr = tmp_path / "t" / "case.jsonl.txt"
    hit = []
    r = he.run_streamed([he.sys.executable, str(agent), "30"], 3, str(tr), on_timeout=lambda: hit.append(1))
    assert r["timed_out"] and hit == [1] and r["secs"] < 25
    out = he.parse_stream([line for _, line in r["lines"]])
    assert out["tools"] == ["mcp__worldsmith__build_from_code"] and out["answer"] == ""
    rows = [json.loads(l) for l in tr.read_text(encoding="utf-8").splitlines()]
    assert rows[0]["type"] == "system" and all("_t" in x for x in rows)
    assert {"_raw": "not json"}.items() <= rows[3].items()
    assert rows[-1]["type"] == "eval_timeout" and rows[-1]["limit_s"] == 3
    # and a run that finishes in time has the answer
    r = he.run_streamed([he.sys.executable, str(agent), "0"], 30)
    assert not r["timed_out"] and he.parse_stream([l for _, l in r["lines"]])["answer"] == "done"


def test_turn_latencies_leave_tool_time_out():
    evs = [(0.0, {"type": "system"}), (87.0, {"type": "tool_use"}), (90.0, {"type": "tool_result"}),
           (226.0, {"type": "tool_use"}), (226.1, {"type": "tool_use"}), (300.0, {"type": "tool_result"}),
           (301.0, {"type": "tool_result"}), (585.0, {"type": "text"}), (586.0, {"type": "text"}),
           (590.0, {"type": "result"})]
    assert he.turn_latencies(evs) == [87.0, 136.0, 284.0]
    assert he.timed_events([(1.0, '{"type": "x"}'), (2.0, "junk"), (3.0, "[1]")]) == [(1.0, {"type": "x"})]


def test_world_vibe_case_expects_draw_curves_and_a_flow_part():
    q = {x["id"]: x for x in json.load(open(he.QUESTIONS, encoding="utf-8"))["questions"]}
    world = [x["id"] for x in q.values() if x.get("truth", {}).get("fn") == "world_asset"]
    # feelings go to the formula tools, named things to draw_object (object mode, 2026-12-22)
    assert world == ["world_vibe", "world_fractal", "world_object"], world
    f = q["world_fractal"]
    assert f["checks"]["tools_all"] == ["skill_view", "mcp__worldsmith__grow_fractal"] and f["timeout"] == 1500
    c = q["world_vibe"]
    assert c["timeout"] == 1200 and c["checks"]["tools_all"] == ["skill_view"]
    assert c["checks"]["tools_any"] == ["mcp__worldsmith__draw_curves", "mcp__worldsmith__build_sdf"]
    run = {"answer": "Made eval_vibe by the plaza.", "tools": ["skill_view", "mcp__worldsmith__describe_world",
                                                              "mcp__worldsmith__draw_curves"],
           "placed_warnings": []}
    t = {"placed": True, "shapes": ["flow", "mesh"], "copied": [], "facts": {}, "source": None}
    assert he.verdict(he.grade(c, run, t, datetime.date(2026, 12, 1)))
    assert not he.verdict(he.grade(c, run, {**t, "shapes": ["mesh"]}, datetime.date(2026, 12, 1)))
    assert not he.verdict(he.grade(c, {**run, "tools": ["mcp__worldsmith__describe_world"]}, t,
                                   datetime.date(2026, 12, 1)))
    # it must read the card first, and must not fake progress with execute_code
    assert not he.verdict(he.grade(c, {**run, "tools": run["tools"][1:]}, t, datetime.date(2026, 12, 1)))
    assert not he.verdict(he.grade(c, {**run, "tools": run["tools"] + ["execute_code"]}, t,
                                   datetime.date(2026, 12, 1)))


def test_originality_checks(tmp_path):
    """Built from scratch: no stored geometry of a non-Hermes asset (blob
    refs), no preset/recipe imports in the generator; the maze case also
    wants carving code of its own (docs/world.md "Code mode: tools, not
    templates")."""
    blob = "cd" * 32
    world = {"world": {"assets": [
        {"name": "klein_bottle", "parts": [{"id": "surface", "shape": "mesh", "blob": blob}]},
        {"name": "eval_old", "created_by": "hermes", "parts": [{"id": "m", "shape": "mesh", "blob": "ef" * 32}]}]}}
    copy = {"name": "eval_klein", "created_by": "hermes", "parts": [{"id": "s", "shape": "mesh", "blob": blob}]}
    own = {"name": "eval_maze", "created_by": "hermes",
           "parts": [{"id": "floor", "shape": "box"}, {"id": "walls", "shape": "extrude", "blob": "ef" * 32}]}

    def opener_for(spec):
        def opener(url, timeout):
            return _Resp(world if url.endswith("/api/world") else {"ok": True, "spec": spec})
        return opener
    reports = tmp_path / "world"
    (reports / "gen").mkdir(parents=True)
    carve = ("import sys; sys.path.insert(0, '/opt/data/skills/homelab/world-builder/scripts')\n"
             "from worldgen import spec as S, grid as GR, noise as N\n"
             "g, r, stack, seen = GR.Grid(25, 25, '#'), N.rng(4), [(1, 1)], {(1, 1)}\n"
             "while stack:\n    x, z = stack[-1]\n    nxt = [c for c in [(x + 2, z), (x, z + 2)] if c not in seen]\n"
             "    if not nxt:\n        stack.pop()\n        continue\n    c = r.choice(nxt)\n    g.set(*c, ' ')\n"
             "    seen.add(c)\n    stack.append(c)\n")
    (reports / "gen" / "eval_maze.py").write_text(carve, encoding="utf-8")
    (reports / "eval_klein.gen.py.txt").write_text("from worldgen import spec as S, surfaces\n", encoding="utf-8")

    t_own = he.world_asset("eval_maze", opener=opener_for(own), reports=str(reports))
    assert t_own["copied"] == [] and "while stack" in t_own["source"]
    t_copy = he.world_asset("eval_klein", opener=opener_for(copy), reports=str(reports))
    assert t_copy["copied"] == [("s", "klein_bottle")] and "surfaces" in t_copy["source"]

    ok, note = he.check_original(t_copy)
    assert not ok and "klein_bottle" in note
    ok, note = he.check_original({**t_copy, "copied": []})
    assert not ok and "surfaces" in note
    assert he.check_original(t_own) == (True, "own geometry, own generator code")
    assert he.check_original({"copied": [], "source": None}) == (True, "own geometry")

    q = json.load(open(he.QUESTIONS, encoding="utf-8"))
    # the retired maze case's patterns: the checker itself stays for any code case
    maze_q = {"prompt": "build", "checks": {"asset_placed": True, "original": True, "own_code": True,
                                            "code_regex_all": ["random|rng\\(|shuffle|choice", "\\b(while|for)\\b",
                                                               "\\.set\\(|\\]\\s*=|visited|seen|stack"]}}
    pats = maze_q["checks"]["code_regex_all"]
    assert he.check_own_code(t_own, pats)[0] is True
    assert he.check_own_code({"source": None}, pats)[0] is False
    preset = {"source": "from worldgen import spec as S, maze\nS.write(maze.maze_spec('eval_maze', 12))\n"}
    ok, note = he.check_own_code(preset, pats)
    assert not ok and "maze" in note
    no_algo = {"source": "from worldgen import spec as S, grid as GR\ng = GR.Grid.from_ascii(ROWS)\n"}
    ok, note = he.check_own_code(no_algo, pats)
    assert not ok and "lacks" in note
    # every flavour of import the model might write
    assert he.preset_imports("from worldgen import (spec as S,\n    creatures)") == ["creatures"]
    assert he.preset_imports("import worldgen.fractals\nfrom worldgen.curves import lorenz") == ["curves", "fractals"]
    assert he.preset_imports("x = 1; from worldgen import architecture as A") == ["architecture"]
    assert he.preset_imports("from recipes import maze") == ["recipes"]
    assert he.preset_imports("from worldgen import spec, blob as B, geometry as G  # maze-like") == []

    # graded end to end: the maze question passes on own code, fails on the preset
    run = {"answer": "Built eval_maze.", "tools": ["terminal", "mcp__worldsmith__place_from_file"]}
    good = he.grade(maze_q, run, {**t_own, "placed": True, "shapes": ["box", "extrude"]}, datetime.date(2026, 11, 29))
    assert he.verdict(good), good
    bad = he.grade(maze_q, run, {**t_own, "placed": True, "shapes": ["extrude"], **preset}, datetime.date(2026, 11, 29))
    assert {c[0]: c[1] for c in bad}["own generator code"] is False and not he.verdict(bad)
    # every world build case asks for originality
    for x in q["questions"]:
        if x.get("truth", {}).get("fn") == "world_asset":
            assert x["checks"].get("original"), x["id"]


def _tool_result(text):
    return json.dumps({"type": "tool_result", "tool_call_id": "c", "output": json.dumps({"result": text})})


def test_placed_warnings_reads_the_build_that_placed():
    built = "BUILT eval_vibe: 4 parts; not placed yet\nwarnings (fix them):\n- the paths barely wave"
    placed_dirty = "BUILT eval_vibe: 4 parts; PLACED in the world\nwarnings (fix them):\n- the paths barely wave\n- x never turns back"
    placed_clean = "BUILT eval_vibe: 4 parts; PLACED in the world\nshape meter: ..."
    run = he.parse_stream([_tool_result(built), _tool_result(placed_dirty)])
    assert run["placed_warnings"] == ["the paths barely wave", "x never turns back"]
    assert he.parse_stream([_tool_result(placed_dirty), _tool_result(placed_clean)])["placed_warnings"] == []
    assert he.parse_stream([_tool_result(built)])["placed_warnings"] is None


def test_world_object_case_expects_draw_object_and_no_curves():
    q = {x["id"]: x for x in json.load(open(he.QUESTIONS, encoding="utf-8"))["questions"]}
    c = q["world_object"]
    assert c["checks"]["tools_all"] == ["skill_view", "mcp__worldsmith__draw_object"]
    run = {"answer": "Made eval_object by the pond.", "placed_warnings": [],
           "tools": ["skill_view", "mcp__worldsmith__describe_world", "mcp__worldsmith__draw_object"]}
    t = {"placed": True, "shapes": ["mesh"], "parts": 6, "copied": [], "facts": {}, "source": None}
    d = datetime.date(2026, 12, 22)
    assert he.verdict(he.grade(c, run, t, d))
    assert not he.verdict(he.grade(c, {**run, "tools": run["tools"] + ["mcp__worldsmith__draw_curves"]}, t, d))
    assert not he.verdict(he.grade(c, run, {**t, "parts": 2}, d))
    assert not he.verdict(he.grade(c, {**run, "placed_warnings": ["part(s) ['wheel'] touch nothing else"]}, t, d))


def test_world_evals_require_a_clean_build():
    q = {x["id"]: x for x in json.load(open(he.QUESTIONS, encoding="utf-8"))["questions"]}
    for case in ("world_vibe", "world_fractal"):
        c = q[case]
        assert c["checks"]["clean_build"] is True
        run = {"answer": "Made it.", "tools": ["skill_view", "mcp__worldsmith__draw_curves",
                                                "mcp__worldsmith__grow_fractal"], "placed_warnings": []}
        t = {"placed": True, "shapes": ["flow", "mesh"], "copied": [], "facts": {}, "source": None}
        assert he.verdict(he.grade(c, run, t, datetime.date(2026, 12, 2)))
        dirty = {**run, "placed_warnings": ["every copy lands in the same place"]}
        assert not he.verdict(he.grade(c, dirty, t, datetime.date(2026, 12, 2)))


def _fake_proc(tmp_path, procs):
    for pid, argv in procs.items():
        d = tmp_path / str(pid)
        d.mkdir()
        (d / "cmdline").write_bytes(("\0".join(argv) + "\0").encode())
    (tmp_path / "self").mkdir()
    return str(tmp_path)


def test_stop_agent_kills_only_that_questions_agent(tmp_path):
    proc = _fake_proc(tmp_path, {
        101: ["/opt/hermes/.venv/bin/python", "-P", "-c", "...", "chat", "-q", "build a calm current",
              "--format", "stream-json"],
        102: ["/opt/hermes/.venv/bin/python", "-P", "-c", "...", "chat", "-q", "grow a fractal"],
        103: ["/opt/hermes/.venv/bin/python", "-P", "-c", "...", "gateway", "run", "--replace"],
        104: ["vim", "-q", "build a calm current"],  # no `chat`: not ours
    })
    assert he.agent_pids("build a calm current", proc) == [101]
    hit = []
    assert he.stop_agent("build a calm current", proc, kill=lambda p, s: hit.append(p), wait_s=0) == [101]
    assert hit == [101]
    assert he.stop_agent("nobody asked this", proc, kill=lambda p, s: hit.append(p), wait_s=0) == []
    assert he.agent_pids("x", str(tmp_path / "missing")) == []


def test_timeout_stops_the_agent(monkeypatch):
    stopped = []
    monkeypatch.setattr(he, "stop_agent", lambda prompt, **k: stopped.append(prompt) or [7])

    def fake_run(cmd, timeout, transcript=None, on_timeout=None):
        on_timeout()
        return {"lines": [], "rc": -9, "timed_out": True, "stderr": "", "secs": float(timeout)}
    monkeypatch.setattr(he, "run_streamed", fake_run)
    r = he.ask_hermes("build it", 5)
    assert stopped == ["build it"] and r["stopped_pids"] == [7]


def test_clear_eval_asset_only_touches_eval_names():
    calls = []

    class Fake:
        def call(self, tool, /, **args):
            calls.append((tool, args))
            return {"ok": True, "name": args["name"], "restorable": True}
    assert he.clear_eval_asset("eval_vibe", lambda: Fake())["ok"]
    assert calls == [("remove_asset", {"name": "eval_vibe"})]
    assert not he.clear_eval_asset("grief_piece", lambda: Fake())["ok"] and len(calls) == 1

    def boom():
        raise OSError("worldsmith down")
    assert "worldsmith down" in he.clear_eval_asset("eval_vibe", boom)["error"]
