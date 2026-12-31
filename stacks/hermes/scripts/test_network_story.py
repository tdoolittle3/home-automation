"""Tests for network_story.py: no netwatch or model needed."""
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import network_story as ns  # noqa: E402


def digest(level="quiet", findings=(), notes=()):
    group = {"lookups": 8168, "typical": 8000, "blocked": 900,
             "by_part_of_day": {"night": 100, "morning": 2000, "afternoon": 3000, "evening": 3068}}
    return {"generated": 1000, "from": "Tue 07:00", "to": "Wed 07:00", "level": level, "findings": list(findings),
            "totals": {"house": group, "servers": group}, "devices_online": 11, "no_dns": [], "notes": list(notes),
            "ssh": {"accepted": 5, "rejected": 0},
            "devices": [{"name": "TV (192.168.0.50)", "lookups": 8168, "typical": None, "blocked_percent": 12,
                         "busiest": "Tue 20:00", "top": ["tv.com"]}]}


ODD = {"level": "notable", "subject": "TV (192.168.0.50)", "text": "TV (192.168.0.50) contacted odd.net."}


def test_depth_follows_the_level():
    prompts = {lv: ns.prompt(digest(lv), "") for lv in ns.LENGTH}
    assert "Two or three sentences" in prompts["quiet"] and "220 words" in prompts["important"]


def test_a_good_story_is_used_and_an_invention_is_retried_then_dropped():
    good = "<think>hm</think>A calm day: 8,168 lookups, busiest at 20:00, mostly tv.com."
    assert ns.tell(digest(), lambda p: good).startswith("A calm day")
    answers = ["The TV called evil.ru.", good]
    assert ns.tell(digest(), lambda p: answers.pop(0)).startswith("A calm day")
    for lie in ("The TV called evil.ru.", "There were 9,999 lookups.", "", "word " * 400):
        out = ns.tell(digest("notable", [ODD]), lambda p, lie=lie: lie)
        assert out.startswith("Network, last 24 hours") and "odd.net" in out


def test_a_finding_the_model_skips_is_still_reported():
    assert "Also flagged:\n- TV (192.168.0.50) contacted odd.net." in ns.tell(digest("notable", [ODD]), lambda p: "All calm.")
    assert "Also flagged" not in ns.tell(digest("notable", [ODD]), lambda p: "The TV contacted odd.net.")


def test_a_device_can_be_mentioned_by_address():
    assert ns.mentions("An unnamed device at 192.168.0.53 is new.", "unnamed device 192.168.0.53")
    assert not ns.mentions("All calm.", "unnamed device 192.168.0.53")


def test_dead_model_stale_or_missing_digest(tmp_path):
    def dead(p):
        raise OSError("refused")
    path = tmp_path / "digest.json"
    assert "could not be read" in ns.message(str(path), dead)
    path.write_text(json.dumps(digest(notes=["the DNS log covers only 3 of the last 24 hours"])))
    out = ns.message(str(path), dead, now=1100)
    assert "Nothing unusual." in out and "Gaps: the DNS log" in out
    assert "stopped updating 10 hours ago" in ns.message(str(path), dead, now=1000 + 36000)
