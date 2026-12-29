"""Tests for morning_briefing.py's pure logic. No Home Assistant, MCP or model needed."""

import datetime
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import morning_briefing as mb  # noqa: E402

NOW = datetime.datetime(2026, 12, 29, 6, 45, tzinfo=mb.TZ)
ENTRIES = [{"when": "Mon Dec 28 23:32", "camera": "driveway", "caption": "A person walks up. It is dark."},
           {"when": "Tue Dec 29 01:05", "camera": "backyard", "caption": "A cat on the fence."}]


def _state(entity, state, device_class=None, name=None):
    return {entity: {"entity_id": entity, "state": state,
                     "attributes": {"device_class": device_class, "friendly_name": name or entity}}}


def test_weather_uses_todays_forecast_and_skips_unavailable_readings():
    fc = [{"datetime": "2026-12-28T19:00:00+00:00", "condition": "rainy", "temperature": 44},
          {"datetime": "2026-12-29T19:00:00+00:00", "condition": "partlycloudy", "temperature": 59}]
    out = mb.weather(_state(mb.OUTDOOR, "41.2"), [{"state": "unavailable"}, {"state": "38.4"}], fc, NOW)
    assert out == "Weather: 41°F outside now, overnight low 38°F, forecast partly cloudy, high 59°F."
    assert "not reporting" in mb.weather(_state(mb.OUTDOOR, "unavailable"), [], [], NOW)


def test_camera_summary_with_an_invented_time_is_dropped():
    assert mb.condense(ENTRIES, lambda p: "<think>hm</think>A person came at 23:32.") == "A person came at 23:32."
    assert mb.condense(ENTRIES, lambda p: "A person came at 22:10.") is None
    out = mb.cameras({"entries": ENTRIES, "not_yet_described": 2}, lambda p: "At 22:10 a burglar.")
    assert "burglar" not in out and "23:32 driveway: A person walks up." in out and "2 clips" in out


def test_cameras_survive_a_dead_model_and_a_quiet_night():
    def dead(prompt):
        raise OSError("refused")
    assert "2 events" in mb.cameras({"entries": ENTRIES}, dead)
    assert "nothing notable" in mb.cameras({"entries": []}, dead)


def test_house_reports_open_doors_dead_sensors_and_low_batteries():
    s = {**_state("a", "on", "opening", "Garage"), **_state("b", "unavailable", "opening", "Front door"),
         **_state("c", "12.0", "battery", "Sink battery"), **_state("d", "90", "battery")}
    assert mb.house(s) == "House: Garage is open; Front door is not reporting; Sink battery at 12%."
    assert "all doors closed" in mb.house(_state("a", "off", "opening"))


def test_homelab_unknown_is_not_healthy_and_blips_are_skipped():
    assert "unknown" in mb.homelab({}, {}, [], {})
    out = mb.homelab({"Immich": 0, "n8n": 1}, {"n8n": [(0, 60)], "Immich": [(0, 9000)]}, [], {"ladybird": 91.0})
    assert out == "Homelab: DOWN now: Immich; ladybird disk 91% full."
    assert "down overnight: n8n" in mb.homelab({"n8n": 1}, {"n8n": [(0, 900)]}, [], {})


def test_a_dead_source_costs_only_its_section(monkeypatch):
    def refuse(*a, **k):
        raise OSError("refused")
    monkeypatch.setattr(mb, "ha", refuse)
    monkeypatch.setattr(mb.hermes_eval.MCP, "init", refuse)
    monkeypatch.setattr(mb.homelab_status, "get", refuse)
    out = mb.briefing(NOW)
    assert out.startswith("Good morning, it's Tuesday, December 29.") and out.count("no data") == 4
