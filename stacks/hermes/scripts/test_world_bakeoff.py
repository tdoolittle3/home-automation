"""world_bakeoff.py's parsing and page: no Docker, no agent, no world."""
import io
import json
import os
import sys
import urllib.error

import pytest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import world_bakeoff as wb  # noqa: E402


def ev(t, **k):
    return (t, json.dumps(k))


RUN = {"secs": 912.4, "timed_out": False, "rc": 0, "stderr": "", "lines": [
    ev(0.0, type="system", subtype="init"),
    ev(87.0, type="tool_use", name="tool_call", tool_call_id="1",
       input={"calls": [{"name": "mcp__worldsmith__describe_world", "arguments": {}}]}),
    ev(88.0, type="tool_result", tool_call_id="1", output='{"ok": true}'),
    ev(224.0, type="tool_use", name="tool_call", tool_call_id="2",
       input={"calls": [{"name": "mcp__worldsmith__build_from_code", "arguments": {"name": "x"}}]}),
    ev(260.0, type="tool_result", tool_call_id="2", output="FAILED at run: NameError"),
    ev(544.0, type="tool_use", name="tool_call", tool_call_id="3",
       input={"calls": [{"name": "mcp__worldsmith__build_from_code", "arguments": {"name": "x", "place": True}}]}),
    ev(600.0, type="tool_result", tool_call_id="3", output="BUILT x: 3 parts; PLACED in the world"),
    (601.0, "not json"),
    ev(910.0, type="result", text="Built it by the lookout.\nMEDIA:/opt/data/reports/world/x-1.png",
       session_id="sess-1"),
]}


def test_labels_and_names_stay_valid_asset_names():
    assert wb.clean_label("B1 / 2026-11-30") == "b1_2026_11_30"
    long = wb.clean_label("x" * 80)
    for k in wb.PROMPTS:
        n = wb.asset_name(long, k)
        assert wb.NAME_OK.match(n) and len(n) <= 40
    with pytest.raises(ValueError):
        wb.clean_label("--")
    assert wb.asset_name("b1", "maze") == "eval_b1_maze"


def test_the_eight_prompts():
    assert list(wb.PROMPTS) == ["maze", "knot", "klein", "gyroid", "staircase", "minaret", "cat", "horse"]
    for k, (p, ref) in wb.PROMPTS.items():
        assert "{name}" in p and "Just build it" in p, k
    assert "15x15" in wb.PROMPTS["maze"][0] and "(3,7)" in wb.PROMPTS["knot"][0]
    assert "2000" in wb.PROMPTS["gyroid"][0] and "20 m" in wb.PROMPTS["staircase"][0]
    assert wb.PROMPTS["cat"][1] is None and wb.PROMPTS["maze"][1] == "hedge_maze"
    assert wb.chat_cmd("hi")[:6] == ["docker", "exec", "-u", "1000", "hermes", "hermes"]
    assert wb.chat_cmd("hi")[-3:] == ["hi", "--format", "stream-json"]


def test_record_parses_the_stream_and_the_card():
    card = {"name": "eval_b1_maze", "score": 6, "rounds": 2, "problems": ["walls float"],
            "image": "eval_b1_maze-abc.png", "source": "eval_b1_maze.gen.py.txt"}
    r = wb.record("maze", "eval_b1_maze", "build it", RUN, True, {"parts": 3}, card, transcript="maze.jsonl.txt")
    assert r["placed"] and r["took_s"] == 912.4 and r["score"] == 6 and r["rounds"] == 2
    assert r["tools"] == ["mcp__worldsmith__describe_world", "mcp__worldsmith__build_from_code",
                          "mcp__worldsmith__build_from_code"]
    assert r["builds"] == 2 and r["failed_calls"] == 1
    assert r["turns_s"] == [87.0, 136.0, 284.0, 310.0]
    assert r["summary"].startswith("Built it") and r["session_id"] == "sess-1"
    assert r["image"] == "eval_b1_maze-abc.png" and r["problems"] == ["walls float"]


def test_record_of_a_timed_out_run_keeps_what_happened():
    run = {**RUN, "timed_out": True, "secs": 1200.0, "lines": RUN["lines"][:5]}
    r = wb.record("cat", "eval_b1_cat", "p", run, False, None, {})
    assert r["timed_out"] and r["placed"] is False and r["score"] is None
    assert r["tools"][-1] == "mcp__worldsmith__build_from_code" and r["turns_s"] == [87.0, 136.0]
    assert r["summary"] == ""


class _Resp(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


def test_world_asset_and_gallery(tmp_path):
    def ok(url, timeout):
        return _Resp(json.dumps({"ok": True, "spec": {"created_by": "hermes"},
                                 "summary": {"parts": 4, "triangles": 900, "size": [1, 2, 3]}}).encode())

    def missing(url, timeout):
        raise urllib.error.HTTPError(url, 404, "nf", {}, None)
    assert wb.world_asset("x", opener=ok) == (True, {"parts": 4, "triangles": 900, "size": [1, 2, 3]})
    assert wb.world_asset("x", opener=missing) == (False, None)
    g = tmp_path / "gallery.json"
    g.write_text(json.dumps([{"name": "a", "score": 3}, {"name": "b"}]), encoding="utf-8")
    assert wb.gallery_card("a", str(g)) == {"name": "a", "score": 3}
    assert wb.gallery_card("zz", str(g)) == {} and wb.gallery_card("a", str(tmp_path / "no.json")) == {}


def test_page_and_results(tmp_path):
    rows = [wb.record("maze", "eval_b1_maze", "build <it>", RUN, True, None,
                      {"score": 8, "rounds": 1, "image": "m.png"}, transcript="maze.jsonl.txt"),
            wb.record("cat", "eval_b1_cat", "p", {**RUN, "timed_out": True, "lines": []}, False, None, {})]
    wb.write_outputs(str(tmp_path), "b1", rows, "2026-11-30T03:00:00-07:00")
    page = (tmp_path / "index.html").read_text(encoding="utf-8")
    assert "1/2 placed" in page and "build &lt;it&gt;" in page and "<it>" not in page
    assert 'src="../../m.png"' in page and "8/10" in page and "TIMEOUT" in page
    assert "preview.html?name=hedge_maze&amp;views=front,three_quarter,top" in page
    assert "no reference build" in page and 'href="maze.jsonl.txt"' in page
    data = json.loads((tmp_path / "results.json").read_text(encoding="utf-8"))
    assert data["label"] == "b1" and [r["key"] for r in data["results"]] == ["maze", "cat"]


def test_dry_run_and_bad_keys(capsys):
    assert wb.main(["--label", "t", "--only", "maze,cat", "--dry-run"]) == 0
    out = capsys.readouterr().out
    assert "maze: In the 3D world, build a 15x15 hedge maze" in out and "eval_t_cat" in out
    with pytest.raises(SystemExit):
        wb.main(["--label", "t", "--only", "nope"])
