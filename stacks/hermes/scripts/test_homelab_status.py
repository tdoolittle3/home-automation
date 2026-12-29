"""Tests for the homelab-status skill's script (lives in the skill so the
agent's sandbox can run it; tested here so CI covers it)."""

import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "skills", "homelab", "homelab-status", "scripts"))
import homelab_status as h  # noqa: E402


def _mon(name, kind="http"):
    return {"monitor_name": name, "monitor_type": kind}


def test_monitor_lines_put_down_first_and_skip_groups():
    out = h.monitor_lines([(_mon("Jellyfin"), 0.0), (_mon("Immich"), 1.0), (_mon("Core", "group"), 0.0)])
    assert "1 of 2 up" in out[0]
    assert out[1].strip() == "DOWN: Jellyfin"
    assert not any("Core" in line for line in out)


def test_no_monitors_is_unknown_not_healthy():
    out = h.monitor_lines([])
    assert len(out) == 1 and "NO DATA" in out[0] and "unknown" in out[0]


def test_spans_join_down_samples_and_report_gaps():
    vals = [(0, "1"), (60, "0"), (120, "0"), (180, "1"), (1200, "0")]
    down, gaps = h.spans(vals, 0, 1260)
    assert down == [(60, 120), (1200, 1200)]
    assert gaps == [(180, 1200)]


def test_down_either_side_of_a_gap_is_two_spans():
    down, gaps = h.spans([(0, "0"), (1000, "0")], 0, 1000)
    assert down == [(0, 0), (1000, 1000)] and gaps == [(0, 1000)]


def test_history_merges_series_and_lists_monitors_on_a_miss(monkeypatch):
    rows = [{"metric": _mon("Internet"), "values": [[t, "1"] for t in range(0, 1800, 60)]},
            {"metric": _mon("Internet", "ping"), "values": [[t, "0"] for t in range(1800, 3601, 60)]}]
    monkeypatch.setattr(h, "get", lambda *a, **k: rows)
    monkeypatch.setattr(h, "clock", str)  # no tz database needed
    out = "\n".join(h.history("internet", 1, now=3600))
    assert "Internet: DOWN 1800 to now" in out and "gap" not in out
    assert "Monitors: Internet" in h.history("nope", 1, now=3600)[0]
    monkeypatch.setattr(h, "get", lambda *a, **k: [])
    assert "NO DATA" in h.history("", 1, now=3600)[0]


def test_overview_survives_a_dead_source(monkeypatch):
    def refuse(*a, **k):
        raise OSError("connection refused")
    monkeypatch.setattr(h, "get", refuse)
    monkeypatch.setattr(h, "clock", str)
    assert "\n".join(h.overview()).count("NO DATA") == 4


def test_logs_refuses_query_syntax(monkeypatch):
    monkeypatch.setattr(h, "get", lambda *a, **k: 1 / 0)  # must not get as far as a query
    assert "plain container" in h.logs('x"} or {a="b')[0]


def test_main_parses_multiword_names(monkeypatch):
    monkeypatch.setattr(h, "history", lambda n, hrs: [n, hrs])
    assert h.main(["history", "Home", "Assistant", "12"]) == ["Home Assistant", 12.0]
    assert h.main(["history"]) == ["", 24.0]
