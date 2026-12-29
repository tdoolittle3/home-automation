"""beagleton_night.py / beagleton_postcard.py: when the town may grow, what stops
a run, and the morning message. No agent, no network."""
import json
import os
import sqlite3
import sys
import time
from datetime import datetime, timedelta

import pytest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import beagleton_night as bn  # noqa: E402
import beagleton_postcard as pc  # noqa: E402


def make_db(path, rows):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    c = sqlite3.connect(path)
    c.execute("create table sessions (id text, source text)")
    c.execute("create table messages (session_id text, role text, timestamp real)")
    for i, (source, role, ts) in enumerate(rows):
        c.execute("insert into sessions values (?, ?)", (str(i), source))
        c.execute("insert into messages values (?, ?, ?)", (str(i), role, ts))
    c.commit()
    c.close()


def test_only_people_count_as_activity(tmp_path):
    make_db(f"{tmp_path}/state.db", [("telegram", "user", 100), ("telegram", "assistant", 900), ("oneshot", "user", 950), ("cron", "user", 960)])
    make_db(f"{tmp_path}/profiles/dashboard/state.db", [("api_server", "user", 200)])
    assert bn.last_human_message(str(tmp_path)) == 200


def test_an_unreadable_db_means_someone_may_be_there(tmp_path):
    (tmp_path / "state.db").write_text("not a database")
    assert time.time() - bn.last_human_message(str(tmp_path)) < 5


@pytest.fixture
def quiet(monkeypatch, tmp_path):
    """Nobody there, snibbly cool, the world reachable."""
    monkeypatch.setattr(bn, "last_human_message", lambda: 0.0)
    monkeypatch.setattr(bn, "other_runs", lambda: False)
    monkeypatch.setattr(bn, "hottest", lambda: 40.0)
    monkeypatch.setattr(bn, "LOG_DIR", str(tmp_path / "logs"))
    monkeypatch.setattr(bn, "JOURNAL", str(tmp_path / "town" / "journal.json"))
    return tmp_path


@pytest.mark.parametrize("what, value, why", [
    ("last_human_message", lambda: time.time() - 60, "talking"), ("other_runs", lambda: True, "another agent run"),
    ("hottest", lambda: None, "could not be read"), ("hottest", lambda: 70.0, "warm (70 C)")])
def test_reasons_to_wait(quiet, monkeypatch, what, value, why):
    assert bn.not_now() is None
    monkeypatch.setattr(bn, what, value)
    assert why in bn.not_now()


class Agent:
    """Stands in for run_agent: each build adds one name to the town."""

    def __init__(self, monkeypatch, journal=True, places=(True,) * 9):
        self.town, self.prompts, self.places, self.journal = {"pump"}, [], list(places), journal
        self.entries = set()
        monkeypatch.setattr(bn, "run_agent", self.run)
        monkeypatch.setattr(bn, "standing", lambda: set(self.town))
        monkeypatch.setattr(bn, "journaled", lambda: set(self.entries))

    def run(self, prompt, limit, path):
        self.prompts.append(prompt)
        if prompt == bn.BUILD_PROMPT and self.places.pop(0):
            self.town.add(name := f"thing_{len(self.town)}")
            if self.journal:
                self.entries.add(name)
        return {"end": "done", "secs": 1, "said": ""}


def test_a_night_builds_what_was_asked_with_pauses(quiet, monkeypatch):
    a, naps = Agent(monkeypatch), []
    log = bn.night(3, sleep=naps.append)
    assert [r["built"] for r in log["runs"]] == [["thing_1"], ["thing_2"], ["thing_3"]]
    assert naps == [bn.COOLDOWN_S] * 2 and len(a.prompts) == 3
    assert json.load(open(f"{bn.LOG_DIR}/{log['date']}.json", encoding="utf-8")) == log


def test_a_missing_journal_entry_gets_one_more_try(quiet, monkeypatch):
    a = Agent(monkeypatch, journal=False)
    bn.night(1, sleep=lambda s: None)
    assert len(a.prompts) == 2 and '"thing_1"' in a.prompts[1] and "Build and change nothing" in a.prompts[1]


def test_failed_builds_get_one_spare_run_not_a_loop(quiet, monkeypatch):
    a = Agent(monkeypatch, places=[False] * 9)
    assert len(bn.night(2, sleep=lambda s: None)["runs"]) == 3 and a.town == {"pump"}


def test_it_gives_up_at_the_deadline_when_someone_is_awake(quiet, monkeypatch):
    clock = [0.0]
    monkeypatch.setattr(bn.time, "monotonic", lambda: clock[0])
    monkeypatch.setattr(bn, "not_now", lambda: "someone was talking to the agent")
    a = Agent(monkeypatch)
    log = bn.night(2, sleep=lambda s: clock.__setitem__(0, clock[0] + s))
    assert not a.prompts and log["held"] == ["someone was talking to the agent"]
    assert clock[0] + bn.RUN_S + bn.NOTE_S <= bn.NIGHT_S + 120


@pytest.mark.parametrize("change, end", [
    (("last_human_message", lambda: time.time() + 1), "message"), (("hottest", lambda: 95.0), "hot"), (None, "timeout")])
def test_a_running_build_is_stopped(quiet, monkeypatch, change, end):
    real, stopped = bn.subprocess.Popen, []
    monkeypatch.setattr(bn.subprocess, "Popen", lambda cmd, **kw: real([sys.executable, "-c", "import time; time.sleep(60)"], **kw))
    monkeypatch.setattr(bn, "POLL_S", 0.05)
    monkeypatch.setattr(bn.he, "stop_agent", stopped.append)
    monkeypatch.setattr(bn.he, "delete_session", lambda sid: None)
    if change:
        monkeypatch.setattr(bn, *change)
    r = bn.run_agent("p", 0.3 if end == "timeout" else 30, str(quiet / "x.jsonl"))
    assert r["end"] == end and stopped == ["p"] and r["secs"] < 10


def test_the_prompt_never_suggests_what_to_build():
    for word in ("saloon", "church", "bank", "store", "barn", "house", "tree", "building", "cabin"):
        assert word not in bn.BUILD_PROMPT.lower(), word


def entry(asset, hours_ago, **kw):
    return {"asset": asset, "at": (datetime.now().astimezone() - timedelta(hours=hours_ago)).isoformat(timespec="seconds"),
            "title": f"The {asset}", "story": "It came to be.", "image": f"{asset}.png", **kw}


def test_postcard_tells_last_nights_entries_with_pictures(quiet):
    town = quiet / "town"
    town.mkdir()
    (town / "pump.png").write_bytes(b"x")
    (town / "journal.json").write_text(json.dumps({"entries": [entry("old", 40), entry("pump", 5), entry("bell", 4)]}))
    text = pc.postcard()
    assert "The pump" in text and "The bell" in text and "The old" not in text
    assert text.count("MEDIA:") == 1 and "?world=beagleton" in text


def test_postcard_is_silent_without_a_night_and_honest_about_an_empty_one(quiet):
    assert pc.postcard() == ""
    os.makedirs(bn.LOG_DIR)
    with open(f"{bn.LOG_DIR}/{datetime.now():%Y-%m-%d}.json", "w") as f:
        json.dump({"held": ["snibbly was warm (70 C)"], "runs": []}, f)
    assert pc.postcard() == "Beagleton: nothing new last night (snibbly was warm (70 C))."
