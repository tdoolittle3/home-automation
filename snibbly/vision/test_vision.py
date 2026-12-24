"""Tests for the vision pipeline's pure logic — see docs/vision.md.

Covers _iou/_static_mask, the cross-batch static-object registry, sweep
event clustering, the camera allowlist and discarded events, and the webapp
routes (moment grouping, day navigation, footage, thumbnails), all against
in-memory/throwaway SQLite built from vision_worker.SCHEMA. No GPU, ffmpeg,
or MQTT.

Deps: pytest, numpy, fastapi, jinja2, python-multipart, httpx, pillow, mcp>=2
(the vision-mcp test skips without it).
"""

import json
import os
import sqlite3
import sys
import tempfile
import threading

import pytest

# webapp calls load_config() at import, reading the path vision_worker bound
# from VISION_CONFIG at *its* import — point both at a throwaway config first.
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
_TMP = tempfile.mkdtemp(prefix="vision-test-")
with open(os.path.join(_TMP, "config.toml"), "w", newline="\n") as f:
    f.write(f'[storage]\ndata_dir = "{_TMP.replace(os.sep, "/")}"\n')
os.environ["VISION_CONFIG"] = os.path.join(_TMP, "config.toml")

import vision_worker
from analyzer import Analyzer, _iou, _static_mask, frame_ts

CAR = [100, 100, 200, 200]


class MemDB(vision_worker.DB):
    """vision_worker.DB on :memory: — skips the real constructor's mkdir/WAL."""

    def __init__(self):
        self.conn = sqlite3.connect(":memory:", check_same_thread=False)
        self.conn.row_factory = sqlite3.Row
        self.conn.executescript(vision_worker.SCHEMA)
        self.lock = threading.Lock()


@pytest.fixture
def ana(tmp_path):
    # defaults: static_registry_iou 0.5, static_presence 0.5, expire 3, gap 90
    cfg = {"analyze": dict(vision_worker.DEFAULTS["analyze"]),
           "storage": {"data_dir": str(tmp_path)}}
    return Analyzer(cfg, MemDB())


# ---- _iou ----

def test_iou_identical_boxes():
    assert _iou(CAR, CAR) == 1.0


def test_iou_disjoint_boxes():
    assert _iou([0, 0, 10, 10], [20, 20, 30, 30]) == 0.0


def test_iou_partial_overlap():
    # 50 px² shared of 150 px² union
    assert _iou([0, 0, 10, 10], [5, 0, 15, 10]) == pytest.approx(1 / 3)


# ---- _static_mask ----

def test_static_mask_suppresses_persistent_object():
    # car parked in 12 of 20 frames (60% ≥ 50%); person walks through frame 5
    per_frame = [[("car", 0.9, CAR)] if i < 12 else [] for i in range(20)]
    per_frame[5] = [("car", 0.9, CAR), ("person", 0.8, [300, 300, 350, 400])]
    masks, clusters = _static_mask(per_frame, 0.5)
    assert clusters == [("car", CAR)]
    assert all(0 in masks[i] for i in range(12))  # masked wherever it appears
    assert 1 not in masks[5]                      # the transient stays live
    assert all(not m for m in masks[12:])


def test_static_mask_short_batch_untouched():
    masks, clusters = _static_mask([[("car", 0.9, CAR)] for _ in range(5)], 0.5)
    assert all(m == set() for m in masks) and clusters == []


# ---- static-object registry ----

def test_registry_learn_inserts_then_refreshes(ana):
    ana._registry_learn("driveway", [("car", CAR)], ts=1000)
    drifted = [104, 100, 204, 200]  # IoU ~0.92 — same object, sun moved
    ana._registry_learn("driveway", [("car", drifted)], ts=2000)
    rows = ana.db.query("SELECT * FROM static_objects")
    assert len(rows) == 1
    assert json.loads(rows[0]["box"]) == drifted
    assert rows[0]["last_seen"] == 2000


def test_registry_filter_suppresses_matches_and_passes_rest(ana):
    (sid,) = ana._registry_learn("driveway", [("car", CAR)], ts=1000)
    ana.db.execute("UPDATE static_objects SET misses=2 WHERE id=?", (sid,))
    person = ("person", 0.8, [300, 300, 350, 400])
    latest = [106, 100, 206, 200]
    per_frame = [[("car", 0.9, [104, 100, 204, 200]), person],
                 [("car", 0.9, latest)]]
    out, matched = ana._registry_filter("driveway", per_frame, [1100, 1101])
    assert out == [[person], []]
    assert matched == {sid}
    row = ana.db.query("SELECT * FROM static_objects")[0]
    assert json.loads(row["box"]) == latest    # refreshed to the latest match
    assert row["last_seen"] == 1101
    assert row["hits"] == 2 and row["misses"] == 0
    assert ana.db.query("SELECT value FROM counters WHERE key='static_suppressed'"
                        )[0]["value"] == 2


def test_registry_per_camera_isolation(ana):
    ana._registry_learn("driveway", [("car", CAR)], ts=1000)
    out, matched = ana._registry_filter("backyard", [[("car", 0.9, CAR)]], [1100])
    assert out == [[("car", 0.9, CAR)]] and matched == set()


def test_registry_moved_box_not_suppressed(ana):
    ana._registry_learn("driveway", [("car", CAR)], ts=1000)
    moved = ("car", 0.9, [400, 100, 500, 200])  # IoU 0 — the departure event
    out, matched = ana._registry_filter("driveway", [[moved]], [1100])
    assert out == [[moved]] and matched == set()


def test_registry_expire_deletes_after_consecutive_misses(ana):
    ana._registry_learn("driveway", [("car", CAR)], ts=1000)
    ana._registry_expire("driveway", set())
    ana._registry_expire("driveway", set())
    assert ana.db.query("SELECT misses FROM static_objects")[0]["misses"] == 2
    ana._registry_expire("driveway", set())  # third strike (static_expire_chunks=3)
    assert ana.db.query("SELECT * FROM static_objects") == []


def test_registry_expire_skips_active_entry(ana):
    (sid,) = ana._registry_learn("driveway", [("car", CAR)], ts=1000)
    for _ in range(4):
        ana._registry_expire("driveway", {sid})
    assert ana.db.query("SELECT misses FROM static_objects")[0]["misses"] == 0


# ---- sweep event clustering ----

def test_cluster_sweep_events_splits_on_time_gap(ana):
    db, kept = ana.db, []
    for ts, label in ((1000, "person"), (1010, "person"), (1020, "person"),
                      (1200, "car")):  # 180s gap > 90s default
        fid = db.execute("INSERT INTO frames(camera, ts, path, analyzed) "
                         "VALUES('driveway', ?, 'x.jpg', 1)", (ts,)).lastrowid
        db.execute("INSERT INTO detections(frame_id, camera, ts, label, conf, box)"
                   " VALUES(?, 'driveway', ?, ?, 0.9, '[0,0,10,10]')",
                   (fid, ts, label))
        kept.append({"id": fid, "ts": ts})
    assert ana._cluster_sweep_events("driveway", kept) == 2
    evs = db.query("SELECT * FROM events ORDER BY start_ts")
    assert [e["id"] for e in evs] == ["sweep-driveway-1000", "sweep-driveway-1200"]
    assert all(e["source"] == "sweep" for e in evs)
    assert (evs[0]["label"], evs[0]["start_ts"], evs[0]["end_ts"]) == ("person", 1000, 1020)
    assert db.query("SELECT COUNT(*) n FROM frames "
                    "WHERE event_id='sweep-driveway-1000'")[0]["n"] == 3
    assert db.query("SELECT COUNT(*) n FROM detections "
                    "WHERE event_id='sweep-driveway-1200'")[0]["n"] == 1


# ---- keyframe timestamps (GOP is 1.25 s on the driveway, 2 s on simplicam) ----

def test_frame_ts_reads_pts_names_else_index_step():
    assert frame_ts(1000.0, "pts000000002000.jpg", 1) == 1002.0
    assert frame_ts(1000.0, "/x/y/pts000000119818.jpg", 96) == pytest.approx(1119.818)
    assert frame_ts(1000.0, "000007.jpg", 6) == 1006.0             # fixed 1/s
    assert frame_ts(1000.0, "000007.jpg", 6, step=0.5) == 1003.0   # fixed 2 fps


def test_sweep_chunk_uses_real_keyframe_times(ana, tmp_path, monkeypatch):
    # 20-minute chunk from a 2 s-GOP camera: 600 keyframes, not 1200. The old
    # "frame n = n seconds" put the last one at start+599 instead of start+1198.
    tmp = tmp_path / "chunk"
    tmp.mkdir()
    names = [f"pts{i * 2000:012d}.jpg" for i in range(600)]
    for n in names:
        (tmp / n).write_bytes(b"")
    person = ("person", 0.9, [10, 10, 60, 120])
    seen = {}

    def detect(paths):  # a person only in the last keyframe
        return [[person] if p.endswith(names[-1]) else [] for p in paths]

    def learn(camera, clusters, ts):
        seen["learn_ts"] = ts
        return set()

    monkeypatch.setattr(ana, "_ensure_models", lambda: None)
    monkeypatch.setattr(ana, "_detect", detect)
    monkeypatch.setattr(ana, "_persist", lambda frame, live, event_id=None: None)
    monkeypatch.setattr(ana, "_registry_learn", learn)
    monkeypatch.setattr(ana, "_registry_expire", lambda camera, active: None)
    assert ana.analyze_sweep_chunk("simplicam", 10_000.0, str(tmp)) == (600, 1, 1)
    assert ana.db.query("SELECT ts FROM frames")[0]["ts"] == 10_000.0 + 1198
    assert seen["learn_ts"] == 10_000.0 + 1198  # spans 20 min, so it learns


def test_sample_clip_keyframes_named_by_pts(tmp_path, monkeypatch):
    calls = {}

    def run(cmd, **kw):
        calls["cmd"] = cmd
        return type("P", (), {"returncode": 0, "stderr": ""})()

    monkeypatch.setattr(vision_worker.subprocess, "run", run)
    vision_worker.sample_clip("http://x/clip.mp4", str(tmp_path / "k"), keyframes_only=True)
    cmd = calls["cmd"]
    assert cmd[cmd.index("-frame_pts") + 1] == "1"
    assert cmd[cmd.index("-enc_time_base") + 1] == "1/1000"
    assert os.path.basename(cmd[-1]) == "pts%012d.jpg"
    vision_worker.sample_clip("http://x/clip.mp4", str(tmp_path / "e"), fps=2.0)
    assert "-frame_pts" not in calls["cmd"]
    assert "-frames:v" not in calls["cmd"]
    assert os.path.basename(calls["cmd"][-1]) == "%06d.jpg"
    vision_worker.sample_clip("http://x/clip.mp4", str(tmp_path / "l"), fps=0.01,
                              frame_limit=480)
    cmd = calls["cmd"]
    assert cmd[cmd.index("-frames:v") + 1] == "480"
    assert cmd.index("-frames:v") < len(cmd) - 1  # output options precede the path


def _aged(path, days):
    t = __import__("time").time() - days * 86400
    for name in os.listdir(path):
        os.utime(os.path.join(path, name), (t, t))
    os.utime(path, (t, t))


def test_sweep_orphans_removes_unreferenced_old_folders_only(tmp_path):
    db = MemDB()
    cfg = _event_cfg(tmp_path)
    root = tmp_path / "frames" / "events" / "driveway"

    def folder(name, n, days):
        d = root / name
        d.mkdir(parents=True)
        for i in range(n):
            (d / f"{i:06d}.jpg").write_bytes(b"x" * 10)
        _aged(d, days)
        return d

    live = folder("live", 2, 40)            # rows still point at it: keep
    db.execute("INSERT INTO frames(event_id, camera, ts, path) VALUES(?,?,?,?)",
               ("live", "driveway", 0.0, str(live / "000000.jpg")))
    failed = folder("failed", 3, 2)         # failed sample, no rows: remove
    empty = folder("empty", 0, 2)           # all frames pruned: remove
    writing = folder("writing", 3, 0)       # no rows yet, a job is writing: keep
    tmp = tmp_path / "tmp" / "tmpabc"
    tmp.mkdir(parents=True)
    (tmp / "pts000.jpg").write_bytes(b"x")
    _aged(tmp, 3)
    fresh_tmp = tmp_path / "tmp" / "tmpnow"
    fresh_tmp.mkdir()

    vision_worker.sweep_orphans(cfg, db)
    assert live.exists() and writing.exists() and fresh_tmp.exists()
    assert not failed.exists() and not empty.exists() and not tmp.exists()
    counters = {r["key"]: r["value"] for r in db.query("SELECT * FROM counters")}
    assert counters["orphan_dirs_removed"] == 3


def test_job_runner_holds_jobs_while_disk_low(monkeypatch):
    db = MemDB()
    vision_worker.enqueue(db, "event", {"id": "ev"})
    ran, checks = [], []

    def hold():
        checks.append(1)
        if len(checks) >= 3:
            vision_worker.shutdown.set()
        return True

    monkeypatch.setattr(vision_worker, "shutdown", threading.Event())
    monkeypatch.setattr(vision_worker.shutdown, "wait", lambda s: None)
    vision_worker.job_runner(db, {"event": ran.append}, hold=hold)
    assert ran == []
    job = db.query("SELECT state, attempts FROM jobs")[0]
    assert (job["state"], job["attempts"]) == ("queued", 0)  # no attempts spent


def test_disk_low_uses_floor(tmp_path, monkeypatch):
    cfg = _event_cfg(tmp_path)
    monkeypatch.setattr(vision_worker, "free_gb", lambda p: 10.0)
    cfg["storage"]["min_free_gb"] = 50
    assert vision_worker.disk_low(cfg)
    cfg["storage"]["min_free_gb"] = 5
    assert not vision_worker.disk_low(cfg)
    cfg["storage"]["min_free_gb"] = 0      # 0 turns the hold off
    assert not vision_worker.disk_low(cfg)


def test_handle_event_failed_sample_leaves_no_files(tmp_path, monkeypatch):
    # 2026-12-20: ffmpeg timed out mid-write on parked-car clips and the
    # half-written folders (no frames rows, so retention never saw them)
    # filled snibbly's disk
    def timeout(url, out_dir, **kw):
        os.makedirs(out_dir, exist_ok=True)
        open(os.path.join(out_dir, "000001.jpg"), "w").close()
        raise vision_worker.subprocess.TimeoutExpired("ffmpeg", 900)

    monkeypatch.setattr(vision_worker, "sample_clip", timeout)
    monkeypatch.setattr(vision_worker, "api_json", lambda cfg, path, timeout=10:
                        {"has_clip": True, "start_time": 0.0, "end_time": 8000.0})
    with pytest.raises(vision_worker.subprocess.TimeoutExpired):
        vision_worker.handle_event(_event_cfg(tmp_path), MemDB(),
                                   {"id": "ev", "camera": "driveway", "start_ts": 0.0})
    assert not os.path.exists(tmp_path / "frames" / "events" / "driveway" / "ev")


# ---- webapp ----

@pytest.fixture(scope="session")
def web():
    import webapp
    from fastapi.testclient import TestClient

    conn = sqlite3.connect(webapp.DB_PATH)
    conn.executescript(vision_worker.SCHEMA)
    for eid, label in ((1, "person"), (2, "person"), (3, "car")):
        conn.execute("INSERT INTO entities(id, label, centroid, n) VALUES(?,?,?,1)",
                     (eid, label, b"\0"))
    frames = {}
    for ev, label, t0 in (("ev1", "person", 1000), ("ev2", "car", 2000)):
        conn.execute(
            "INSERT INTO events(id, source, camera, label, start_ts, end_ts,"
            " top_score, status, created_at) "
            "VALUES(?, 'frigate', 'driveway', ?, ?, ?, 0.9, 'analyzed', ?)",
            (ev, label, t0, t0 + 10, t0))
        frames[ev] = conn.execute(
            "INSERT INTO frames(event_id, camera, ts, path, analyzed) "
            "VALUES(?, 'driveway', ?, ?, 1)",
            (ev, t0, os.path.join(webapp.DATA_DIR, "frames", "f.jpg"))).lastrowid

    def det(ev, label, entity_id):
        conn.execute(
            "INSERT INTO detections(frame_id, event_id, camera, ts, label, conf,"
            " box, entity_id) VALUES(?, ?, 'driveway', 1000, ?, 0.9,"
            " '[0,0,10,10]', ?)", (frames[ev], ev, label, entity_id))

    # ev1: 3 person dets over 2 entities + 1 unclustered car -> "person ×2 · car"
    for e in (1, 2, 1):
        det("ev1", "person", e)
    det("ev1", "car", None)
    # ev2: 10 near-identical car sightings of one entity + 1 person
    for _ in range(10):
        det("ev2", "car", 3)
    det("ev2", "person", None)
    conn.execute("INSERT INTO static_objects(camera, label, box, first_seen,"
                 " last_seen, hits, misses) "
                 "VALUES('driveway', 'car', '[10,10,50,50]', 1000, 2000, 5, 0)")
    _seed_evening(conn, webapp.DATA_DIR)
    conn.commit()
    conn.close()
    return TestClient(webapp.app)


# Wed 2026-12-16 19:27 in Denver — which is already Thu 02:27 UTC, the wall
# clock the box runs on and the page used to show
EVENING = 1797474420.0


def _seed_evening(conn, data_dir):
    """One evening on the driveway, as the feed has to digest it."""
    from PIL import Image
    for table, col, decl in vision_worker.DB.ADDED_COLUMNS:  # the worker's migration
        conn.execute(f"ALTER TABLE {table} ADD COLUMN {col} {decl}")

    def ev(eid, camera, label, t0, dur, status="analyzed", source="frigate",
           caption=None, error=None):
        conn.execute(
            "INSERT INTO events(id, source, camera, label, start_ts, end_ts, top_score,"
            " status, error, created_at, caption) VALUES(?,?,?,?,?,?,0.8,?,?,?,?)",
            (eid, source, camera, label, t0, t0 + dur, status, error, t0, caption))

    def det(eid, camera, label, entity_id, ts):
        fid = conn.execute(
            "INSERT INTO frames(event_id, camera, ts, path, analyzed) VALUES(?,?,?,?,1)",
            (eid, camera, ts, os.path.join(data_dir, "frames", "events", camera,
                                           eid, "f.jpg"))).lastrowid
        conn.execute(
            "INSERT INTO detections(frame_id, event_id, camera, ts, label, conf, box,"
            " crop_path, entity_id) VALUES(?,?,?,?,?,0.9,'[0,0,10,10]',?,?)",
            (fid, eid, camera, ts, label,
             os.path.join(data_dir, "crops", camera, "20261216", f"{eid}.jpg"), entity_id))

    # one moment, three events: Frigate's person + car tracks and the sweep's find
    ev("m1", "driveway", "person", EVENING, 10,
       caption="A person walks up the driveway carrying a box.")
    det("m1", "driveway", "person", 1, EVENING + 2)
    ev("m1b", "driveway", "car", EVENING + 5, 15)
    det("m1b", "driveway", "car", 3, EVENING + 6)
    ev("m1c", "driveway", "person", EVENING + 1, 60, source="sweep")
    det("m1c", "driveway", "person", 1, EVENING + 3)
    # analysed, nothing detected — but a frame was kept, so the card has a picture
    ev("e_empty", "driveway", "car", EVENING + 1800, 3)
    frame = os.path.join(data_dir, "frames", "events", "driveway", "e_empty", "000001.jpg")
    os.makedirs(os.path.dirname(frame))
    Image.new("RGB", (1920, 1080), (40, 60, 80)).save(frame)
    conn.execute("INSERT INTO frames(event_id, camera, ts, path, analyzed) "
                 "VALUES('e_empty', 'driveway', ?, ?, 1)", (EVENING + 1801, frame))
    ev("e_disc", "driveway", "car", EVENING + 3600, 1, status="discarded",
       error=vision_worker.DISCARDED_MSG)
    ev("e_fail", "driveway", "car", EVENING + 5400, 400, status="error",
       error="ffmpeg: moov atom not found")
    ev("e_quiet", "driveway", "car", EVENING + 7200, 4, caption="Nothing notable.")
    det("e_quiet", "driveway", "car", 3, EVENING + 7201)
    # the indoor camera's rows are still in the DB; nothing may show them
    ev("e_indoor", "simplicam", "person", EVENING + 9000, 5,
       caption="Somebody indoors.")
    det("e_indoor", "simplicam", "person", 2, EVENING + 9001)
    crop = os.path.join(data_dir, "crops", "simplicam", "20261216", "e_indoor.jpg")
    os.makedirs(os.path.dirname(crop))
    Image.new("RGB", (40, 80)).save(crop)
    # the next morning, on the other camera
    ev("bk", "backyard", "dog", EVENING + 13 * 3600, 6,
       caption="A dog trots along the fence.")
    det("bk", "backyard", "dog", None, EVENING + 13 * 3600 + 1)


def test_events_page_renders_composition_line(web):
    r = web.get("/?day=1969-12-31")
    assert r.status_code == 200
    assert "person ×2" in r.text  # 3 person dets collapse to 2 individuals
    assert "car ×" not in r.text  # a single individual gets no count


def test_event_page_groups_near_identical_detections(web):
    r = web.get("/event/ev2")
    assert r.status_code == 200
    assert "2 distinct" in r.text and "11 total" in r.text
    assert "10×" in r.text  # the car group's sighting count, not 10 rows


def test_entities_page_lists_and_deletes_static_object(web):
    import webapp
    r = web.get("/entities")
    assert r.status_code == 200
    assert "Static right now" in r.text and "driveway" in r.text
    sid = sqlite3.connect(webapp.DB_PATH).execute(
        "SELECT id FROM static_objects").fetchone()[0]
    r = web.post(f"/static/{sid}/delete", follow_redirects=False)
    assert r.status_code == 303
    assert sqlite3.connect(webapp.DB_PATH).execute(
        "SELECT COUNT(*) FROM static_objects").fetchone()[0] == 0


# ---- frame cap + frames.path migration (2026-11-12 disk-full fix) ----

def _fake_clip(monkeypatch, meta, n_at_base):
    """Stub Frigate + ffmpeg: the clip yields duration*fps frames, or
    n_at_base frames when no fps cap is requested."""
    calls = {}

    def sample(url, out_dir, fps=None, keyframes_only=False, timeout=900,
               frame_limit=None):
        calls["fps"] = fps
        calls["frame_limit"] = frame_limit
        os.makedirs(out_dir, exist_ok=True)
        dur = (meta.get("end_time") or 0) - (meta.get("start_time") or 0)
        n = int(dur * fps) + 1 if (fps and dur) else n_at_base
        for i in range(n):
            open(os.path.join(out_dir, f"{i + 1:06d}.jpg"), "w").close()
        return n

    monkeypatch.setattr(vision_worker, "sample_clip", sample)
    monkeypatch.setattr(vision_worker, "api_json", lambda cfg, path, timeout=10: meta)
    monkeypatch.setattr(vision_worker, "enqueue", lambda *a, **k: None)
    return calls


def _event_cfg(tmp_path):
    cfg = vision_worker.load_config()
    cfg["storage"] = dict(cfg["storage"], data_dir=str(tmp_path))
    return cfg


def test_handle_event_caps_frames_over_long_event(tmp_path, monkeypatch):
    # a parked car Frigate tracked for 2 h used to become ~15k full-res JPGs
    db = MemDB()
    calls = _fake_clip(monkeypatch, {"has_clip": True, "start_time": 1000.0,
                                     "end_time": 8553.0}, 0)
    vision_worker.handle_event(_event_cfg(tmp_path), db,
                               {"id": "ev", "camera": "driveway", "start_ts": 1000.0})
    rows = db.query("SELECT ts FROM frames WHERE event_id='ev' ORDER BY ts")
    assert len(rows) == 120
    assert calls["fps"] == pytest.approx(120 / 7553)
    assert calls["frame_limit"] == 120 * vision_worker.EVENT_FRAME_HEADROOM
    assert rows[0]["ts"] == 1000.0 and rows[-1]["ts"] > 8000  # spans the event
    assert len(os.listdir(tmp_path / "frames/events/driveway/ev")) == 120


def test_handle_event_short_event_keeps_full_fps(tmp_path, monkeypatch):
    db = MemDB()
    calls = _fake_clip(monkeypatch, {"has_clip": True, "start_time": 0.0,
                                     "end_time": 20.0}, 0)
    vision_worker.handle_event(_event_cfg(tmp_path), db,
                               {"id": "ev", "camera": "driveway", "start_ts": 0.0})
    assert calls["fps"] == 2.0
    assert db.query("SELECT COUNT(*) n FROM frames")[0]["n"] == 41


def test_handle_event_backstop_thins_when_duration_unknown(tmp_path, monkeypatch):
    db = MemDB()
    _fake_clip(monkeypatch, {"has_clip": True}, 5000)
    vision_worker.handle_event(_event_cfg(tmp_path), db,
                               {"id": "ev", "camera": "driveway", "start_ts": 0.0})
    rows = db.query("SELECT path FROM frames WHERE event_id='ev'")
    assert len(rows) == 120
    assert len(os.listdir(tmp_path / "frames/events/driveway/ev")) == 120
    assert all(os.path.exists(r["path"]) for r in rows)


def test_db_migrates_frames_path_to_nullable(tmp_path):
    # pre-2026-11-12 DBs had path NOT NULL, so retention's SET path=NULL threw
    path = str(tmp_path / "vision.db")
    old = sqlite3.connect(path)
    old.executescript(vision_worker.SCHEMA.replace(
        "path TEXT,", "path TEXT NOT NULL,", 1))
    old.execute("INSERT INTO frames(id, event_id, camera, ts, path) "
                "VALUES(7, 'e', 'driveway', 1, 'a.jpg')")
    old.commit()
    old.close()
    db = vision_worker.DB(path)
    notnull = [c["notnull"] for c in db.query("PRAGMA table_info(frames)")
               if c["name"] == "path"]
    assert notnull == [0]
    db.execute("UPDATE frames SET path=NULL WHERE id=7")  # retention's write
    assert db.query("SELECT event_id, path FROM frames WHERE id=7")[0]["path"] is None
    vision_worker.DB(path)  # second open: no-op, no error


# ---- label allowlist + competitive zero-shot tags ----

def _unit(v):
    import numpy as np
    v = np.asarray(v, dtype=np.float32)
    return v / np.linalg.norm(v)


def test_tag_hits_tag_must_beat_backgrounds_and_siblings():
    import numpy as np
    from analyzer import tag_hits
    e = np.eye(8, dtype=np.float32)  # orthogonal concepts: ties are exact
    truck, van = e[0], e[1]
    negs = ["bg-a", "bg-b", "bg-c"]
    neg_vecs = [e[2], e[3], e[4]]
    tags = [(1, "garbage truck", 0.2, truck), (2, "delivery van", 0.2, van)]
    crops = np.vstack([
        _unit(truck + 0.1 * e[5]),     # clearly a garbage truck
        _unit(e[2] + 0.1 * e[5]),      # background
        _unit(truck + van),            # torn between the two kinds
    ])
    hits = tag_hits(crops, tags, negs, neg_vecs)
    assert [h[0] for h in hits[0]] == [1]
    assert hits[1] == []
    assert hits[2] == []  # neither kind takes >= 0.5 of the vote


def test_tag_hits_cosine_floor_still_applies():
    import numpy as np
    from analyzer import tag_hits
    t = _unit([1, 0, 0, 0])
    crop = _unit([0.3, 1, 1, 1])  # wins the softmax (no rival near it) but cos < 0.5
    hits = tag_hits(crop, [(1, "t", 0.5, t)], ["bg"], [_unit([0, 0, 0, 1])])
    assert hits == [[]]


def test_detect_drops_labels_outside_allowlist(ana):
    class Box:
        def __init__(self, cls, xyxy):
            self.cls, self.conf = cls, 0.9
            self.xyxy = [type("T", (), {"tolist": lambda s, v=xyxy: v})()]

    class Result:
        names = {0: "person", 1: "bench"}
        boxes = [Box(0, [0, 0, 50, 90]), Box(1, [100, 100, 300, 200])]

    ana._labels = {"person", "car"}
    ana.yolo = type("Y", (), {"predict": lambda s, paths, **k: [Result()] * len(paths)})()
    assert [[d[0] for d in f] for f in ana._detect(["a.jpg"])] == [["person"]]


# ---- vision-mcp: named-day windows (local model got weekday maths wrong) ----

def test_named_spans_resolve_in_house_time():
    pytest.importorskip("mcp.server.mcpserver")  # mcp>=2; CI installs it
    from datetime import datetime, timedelta
    import mcp_server as m
    today = datetime.now(m.TZ).date()
    midnight = datetime.combine(today, datetime.min.time(), m.TZ)

    s, e = m._window("yesterday", "")
    assert s == (midnight - timedelta(days=1)).timestamp()
    assert e == midnight.timestamp()

    s, e = m._window("wed morning", "")
    start = datetime.fromtimestamp(s, m.TZ)
    assert start.weekday() == 2 and start.hour == 5
    assert 0 <= (today - start.date()).days < 7
    assert datetime.fromtimestamp(e, m.TZ).hour == 12 or e <= datetime.now().timestamp()

    s, _ = m._window("last night", "")
    assert datetime.fromtimestamp(s, m.TZ) == midnight - timedelta(days=1) + timedelta(
        hours=m.MCP_CFG["night_start_hour"])

    assert m._window("this morning", "")[0] == (midnight + timedelta(hours=5)).timestamp()
    assert m._named_span("2d") is None
    with pytest.raises(ValueError, match="named span"):
        m._window("someday", "")


# ---- caption stage (captioner.py) ----

def _cap_db():
    db = MemDB()
    db._add_columns()
    return db


def _frame(db, event_id, fid, path, dets, tagged=()):
    """dets: [(label, conf)]; tagged: indexes into dets that carry a tag."""
    db.execute("INSERT INTO frames(id, event_id, camera, ts, path, analyzed) "
               "VALUES(?,?,?,?,?,1)", (fid, event_id, "driveway", fid, path))
    for i, (lab, conf) in enumerate(dets):
        cur = db.execute("INSERT INTO detections(frame_id, event_id, camera, ts, label, conf, box)"
                         " VALUES(?,?,?,?,?,?,'[0,0,1,1]')",
                         (fid, event_id, "driveway", fid, lab, conf))
        if i in tagged:
            db.execute("INSERT OR IGNORE INTO tags(id, name, prompt) VALUES(1,'garbage truck','p')")
            db.execute("INSERT INTO detection_tags(detection_id, tag_id, score) VALUES(?,1,0.3)",
                       (cur.lastrowid,))


def _event(db, eid, ts=None, status="analyzed"):
    import time as _t
    db.execute("INSERT INTO events(id, source, camera, label, start_ts, end_ts, status, created_at)"
               " VALUES(?,?,?,?,?,?,?,?)",
               (eid, "frigate", "driveway", "car", ts or _t.time(), ts or _t.time(), status, 0))


LABS = ["person", "car", "truck", "dog"]


def test_add_columns_is_idempotent():
    db = _cap_db()
    db._add_columns()
    cols = {c["name"] for c in db.query("PRAGMA table_info(events)")}
    assert {"caption", "caption_frame_id", "caption_model", "caption_ts"} <= cols


def test_pick_frame_prefers_tagged_then_lively_then_busiest():
    import captioner
    db = _cap_db()
    _event(db, "e")
    _frame(db, "e", 1, "a.jpg", [("car", 0.9), ("car", 0.9), ("car", 0.9)])
    _frame(db, "e", 2, "b.jpg", [("person", 0.5)])
    assert captioner.pick_frame(db, "e", LABS)["id"] == 2      # person beats 3 cars
    _frame(db, "e", 3, "c.jpg", [("truck", 0.4)], tagged=(0,))
    assert captioner.pick_frame(db, "e", LABS)["id"] == 3      # recognized kind wins


def test_pick_frame_ignores_scenery_labels_and_pruned_frames():
    import captioner
    db = _cap_db()
    _event(db, "e")
    _frame(db, "e", 1, "bench.jpg", [("bench", 0.99), ("bench", 0.99)])
    _frame(db, "e", 2, None, [("person", 0.9)])                 # file pruned
    assert captioner.pick_frame(db, "e", LABS) is None


def test_caption_one_stores_text_and_skips_frameless_events(tmp_path):
    import captioner
    from PIL import Image
    img = tmp_path / "f.jpg"
    Image.new("RGB", (64, 48)).save(img)
    db = _cap_db()
    _event(db, "real")
    _frame(db, "real", 1, str(img), [("truck", 0.8)])
    _event(db, "empty")
    seen = {}

    def fake_ask(cfg, image_url, prompt):
        seen["prompt"], seen["img"] = prompt, image_url
        return "  A green garbage truck   passes on the street.\n"

    cfg = dict(vision_worker.DEFAULTS["caption"],
               camera_notes={"driveway": "Top of frame is the street."})
    ev = {r["id"]: r for r in db.query("SELECT id, camera FROM events")}
    assert captioner.caption_one(db, cfg, LABS, ev["real"], ask=fake_ask) == \
        "A green garbage truck passes on the street."
    assert "Top of frame is the street." in seen["prompt"]
    assert seen["img"].startswith("data:image/jpeg;base64,")
    assert captioner.caption_one(db, cfg, LABS, ev["empty"], ask=fake_ask) == ""
    rows = {r["id"]: r for r in db.query("SELECT id, caption, caption_frame_id, caption_model FROM events")}
    assert rows["real"]["caption_frame_id"] == 1 and rows["real"]["caption_model"] == "vlm-8b"
    assert rows["empty"]["caption"] == ""
    assert captioner.next_events(db, 7) == []                   # both done


def test_caption_one_error_leaves_event_for_retry(tmp_path):
    import urllib.error
    import captioner
    from PIL import Image
    img = tmp_path / "f.jpg"
    Image.new("RGB", (8, 8)).save(img)
    db = _cap_db()
    _event(db, "e")
    _frame(db, "e", 1, str(img), [("person", 0.8)])

    def evicted(*a):
        raise urllib.error.URLError("llama-swap swapping")

    ev = db.query("SELECT id, camera FROM events")[0]
    with pytest.raises(urllib.error.URLError):
        captioner.caption_one(db, vision_worker.DEFAULTS["caption"], LABS, ev, ask=evicted)
    assert [r["id"] for r in captioner.next_events(db, 7)] == ["e"]


def test_next_events_newest_first_and_only_analyzed():
    import time as _t
    import captioner
    db = _cap_db()
    now = _t.time()
    _event(db, "old", now - 3600)
    _event(db, "new", now - 60)
    _event(db, "sampled", now, status="sampled")
    _event(db, "ancient", now - 30 * 86400)
    assert [r["id"] for r in captioner.next_events(db, 7)] == ["new", "old"]


def test_mcp_timeline_and_caption_matches(tmp_path, monkeypatch):
    pytest.importorskip("mcp.server.mcpserver")
    import time as _t
    import mcp_server as m
    path = str(tmp_path / "v.db")
    db = vision_worker.DB(path)
    now = _t.time()
    for eid, ts, cap in [("a", now - 300, "A person is walking two black dogs down the driveway."),
                         ("b", now - 200, "Nothing notable."),
                         ("c", now - 100, None)]:
        db.execute("INSERT INTO events(id, source, camera, label, start_ts, end_ts, status,"
                   " created_at, caption) VALUES(?,?,?,?,?,?,?,?,?)",
                   (eid, "sweep", "driveway", "person", ts, ts, "analyzed", 0, cap))
        db.execute("INSERT INTO frames(id, event_id, camera, ts, path) VALUES(?,?,?,?,'x')",
                   (len(eid) + int(ts) % 1000, eid, "driveway", ts))
    monkeypatch.setattr(m, "DB_PATH", path)
    t = m.timeline(since="2h")
    assert [e["caption"] for e in t["entries"]] == [
        "A person is walking two black dogs down the driveway."]
    assert t["not_yet_described"] == 1 and t["nothing_notable"] == 1
    with m.db() as c:
        hits = m._caption_matches(c, "person walking dogs", now - 3600, now)
        assert [h["event_id"] for h in hits] == ["a"]
        assert m._caption_matches(c, "garbage truck", now - 3600, now) == []


def test_mcp_coverage_uses_oldest_pending_sweep_chunk(tmp_path, monkeypatch):
    pytest.importorskip("mcp.server.mcpserver")
    import time as _t
    import mcp_server as m
    path = str(tmp_path / "v.db")
    db = vision_worker.DB(path)
    now = _t.time()
    db.execute("INSERT INTO sweep_progress VALUES('driveway', ?)", (now,))   # scheduled to now...
    vision_worker.enqueue(db, "sweep", {"camera": "driveway", "start": now - 5 * 3600,
                                        "end": now - 5 * 3600 + 1200})   # ...but 5 h still queued
    db.execute("INSERT INTO sweep_progress VALUES('backyard', ?)", (now,))   # fully caught up
    monkeypatch.setattr(m, "DB_PATH", path)
    with m.db() as c:
        cov = m._coverage(c, now)
        assert list(cov["archive_processed_until"]) == ["driveway"]
        assert m._coverage(c, now - 6 * 3600) == {}        # window ends before the gap
    assert "archive_processed_until" in m.timeline(since="2h")


def test_mcp_recent_events_unfiltered_points_to_timeline(tmp_path, monkeypatch):
    # nightly eval 2026-11-12: "anything last night?" was answered by binning
    # unfiltered raw rows; the result itself now redirects to timeline
    pytest.importorskip("mcp.server.mcpserver")
    import mcp_server as m
    path = str(tmp_path / "v.db")
    vision_worker.DB(path)
    monkeypatch.setattr(m, "DB_PATH", path)
    assert "timeline(since='last night')" in m.recent_events(since="last night")["note"]
    assert "note" not in m.recent_events(since="last night", label="person")


# ---- only the configured cameras are processed (the indoor one is out) ----

def _mqtt(event_type="end", **after):
    return {"type": event_type, "after": {"id": "x1", "camera": "driveway", **after}}


def test_mqtt_event_takes_only_ended_events_from_configured_cameras():
    cfg = vision_worker.load_config()
    assert "simplicam" not in cfg["frigate"]["cameras"]
    assert vision_worker.mqtt_event(cfg, _mqtt())["id"] == "x1"
    assert vision_worker.mqtt_event(cfg, _mqtt("update")) is None
    assert vision_worker.mqtt_event(cfg, _mqtt(camera="simplicam")) is None
    assert vision_worker.mqtt_event(cfg, _mqtt(false_positive=True)) is None
    assert vision_worker.mqtt_event(cfg, {"type": "end", "after": {}}) is None
    cfg["frigate"] = dict(cfg["frigate"], cameras=[])  # no list = no restriction
    assert vision_worker.mqtt_event(cfg, _mqtt(camera="simplicam")) is not None


def test_mqtt_event_frigate_is_not_keeping_is_discarded_on_arrival():
    cfg = vision_worker.load_config()
    db = MemDB()
    kept = dict(_mqtt(has_clip=True, has_snapshot=True, start_time=10.0, end_time=12.0,
                      label="car")["after"], id="kept")
    unkept = dict(kept, id="unkept", has_clip=False, has_snapshot=False)
    bare = {"id": "bare", "camera": "driveway"}     # no flags: fetch, 404 check decides
    for after in (kept, unkept, bare):
        vision_worker.record_mqtt_event(cfg, db, after)
    rows = {r["id"]: r for r in db.query("SELECT id, status, error FROM events")}
    assert rows["kept"]["status"] == "pending" and rows["bare"]["status"] == "pending"
    assert rows["unkept"]["status"] == "discarded"
    assert rows["unkept"]["error"] == vision_worker.DISCARDED_MSG
    queued = [json.loads(r["payload"])["id"] for r in db.query("SELECT payload FROM jobs")]
    assert sorted(queued) == ["bare", "kept"]       # nothing to fetch for the third
    counters = {r["key"]: r["value"] for r in db.query("SELECT * FROM counters")}
    assert counters == {"mqtt_events_seen": 3, "events_discarded": 1}
    # only one of clip/snapshot is still an event Frigate stores
    assert vision_worker.frigate_kept({"has_clip": False, "has_snapshot": True})


def test_footage_is_never_fetched_through_clip_mp4(tmp_path, monkeypatch):
    # clip.mp4 leaks an API thread per stalled download until Frigate hangs
    urls = []

    def sample(url, out_dir, **kw):
        urls.append(url)
        raise RuntimeError("ffmpeg: Server returned 404 Not Found")

    monkeypatch.setattr(vision_worker, "sample_clip", sample)
    cfg = _event_cfg(tmp_path)
    os.makedirs(tmp_path / "tmp")
    # a range with no recordings answers 404 and is not an error
    vision_worker.handle_sweep(cfg, MemDB(),
                               {"camera": "driveway", "start": 0, "end": 1200}, None)
    ev = {"id": "ev", "camera": "driveway", "start_ts": 1000.0, "end_ts": 1010.0}
    for has_clip in (True, False):
        monkeypatch.setattr(vision_worker, "api_json",
                            lambda cfg, path, timeout=10, h=has_clip: {"has_clip": h})
        with pytest.raises(RuntimeError):
            vision_worker.handle_event(cfg, MemDB(), dict(ev))
    base = cfg["frigate"]["base_url"]
    assert urls == [
        f"{base}/vod/driveway/start/0.000/end/1200.000/master.m3u8",
        f"{base}/vod/event/ev/master.m3u8",
        f"{base}/vod/driveway/start/1000.000/end/1010.000/master.m3u8",
    ]


def test_sweep_job_for_a_dropped_camera_is_a_noop(tmp_path, monkeypatch):
    def boom(*a, **k):
        raise AssertionError("must not fetch recordings for a dropped camera")

    monkeypatch.setattr(vision_worker, "sample_clip", boom)
    vision_worker.handle_sweep(_event_cfg(tmp_path), MemDB(),
                               {"camera": "simplicam", "start": 0, "end": 1200}, None)


def test_next_events_skips_cameras_outside_the_list():
    import time as _t
    import captioner
    db = _cap_db()
    _event(db, "out", _t.time() - 60)
    db.execute("INSERT INTO events(id, source, camera, label, start_ts, end_ts, status,"
               " created_at) VALUES('in', 'frigate', 'simplicam', 'person', ?, ?,"
               " 'analyzed', 0)", (_t.time(), _t.time()))
    assert [r["id"] for r in captioner.next_events(db, 7)] == ["in", "out"]
    assert [r["id"] for r in captioner.next_events(
        db, 7, cameras=["driveway", "backyard"])] == ["out"]


# ---- events Frigate announced but never stored: discarded, not failed ----

def _missing_in_frigate(monkeypatch):
    import urllib.error

    def not_found(cfg, path, timeout=10):
        raise urllib.error.HTTPError(path, 404, "Not Found", {}, None)

    monkeypatch.setattr(vision_worker, "api_json", not_found)


def test_handle_event_404_retries_briefly_then_discards(tmp_path, monkeypatch):
    import time as _t
    _missing_in_frigate(monkeypatch)
    cfg = _event_cfg(tmp_path)
    fresh = {"id": "ev", "camera": "driveway", "end_ts": _t.time() - 20}
    with pytest.raises(vision_worker.Retry):
        vision_worker.handle_event(cfg, MemDB(), fresh)
    stale = dict(fresh, end_ts=_t.time() - cfg["events"]["discard_after_secs"] - 1)
    with pytest.raises(vision_worker.Discarded):
        vision_worker.handle_event(cfg, MemDB(), stale)


def test_handle_event_discards_a_dropped_camera_without_asking_frigate(tmp_path, monkeypatch):
    monkeypatch.setattr(vision_worker, "api_json",
                        lambda *a, **k: pytest.fail("asked Frigate"))
    with pytest.raises(vision_worker.Discarded):
        vision_worker.handle_event(_event_cfg(tmp_path), MemDB(),
                                   {"id": "ev", "camera": "simplicam"})


def test_job_runner_marks_discarded_event_and_finishes_the_job(monkeypatch):
    db = MemDB()
    db.execute("INSERT INTO events(id, source, camera, created_at) "
               "VALUES('ev', 'frigate', 'driveway', 0)")
    vision_worker.enqueue(db, "event", {"id": "ev", "camera": "driveway"})

    def handler(payload):
        vision_worker.shutdown.set()  # one job, then the runner loop exits
        raise vision_worker.Discarded(vision_worker.DISCARDED_MSG)

    try:
        vision_worker.job_runner(db, {"event": handler})
    finally:
        vision_worker.shutdown.clear()
    ev = db.query("SELECT status, error FROM events")[0]
    assert (ev["status"], ev["error"]) == ("discarded", vision_worker.DISCARDED_MSG)
    job = db.query("SELECT state, error FROM jobs")[0]
    assert job["state"] == "done" and job["error"] is None  # not in the error pile


def test_db_relabels_old_not_in_frigate_errors_as_discarded(tmp_path):
    path = str(tmp_path / "vision.db")
    db = vision_worker.DB(path)
    for eid, error in (("gone", "event 1797472356.16321-8i79if not in Frigate yet"),
                       ("broken", "ffmpeg: moov atom not found")):
        db.execute("INSERT INTO events(id, source, camera, status, error, created_at) "
                   "VALUES(?, 'frigate', 'driveway', 'error', ?, 0)", (eid, error))
    db = vision_worker.DB(path)  # the next start
    rows = {r["id"]: r for r in db.query("SELECT id, status, error FROM events")}
    assert rows["gone"]["status"] == "discarded"
    assert rows["gone"]["error"] == vision_worker.DISCARDED_MSG
    assert rows["broken"]["status"] == "error"  # a real failure stays one


# ---- scenery suppression inside one Frigate event ----

PERSON = [300, 300, 360, 460]


def _stub_analyzer(ana, monkeypatch, per_frame):
    kept = []
    monkeypatch.setattr(ana, "_ensure_models", lambda: None)
    monkeypatch.setattr(ana, "_detect", lambda paths: [list(d) for d in per_frame])
    monkeypatch.setattr(ana, "_persist",
                        lambda frame, live, event_id=None: kept.append((frame["id"], live)))
    return kept


def _frames(n, step):
    return [{"id": i, "camera": "driveway", "ts": 1000.0 + i * step, "path": f"{i}.jpg"}
            for i in range(n)]


def test_event_static_mask_leaves_short_clips_alone(ana, monkeypatch):
    # 2026-12-16: two people sitting still for 4 s were masked as scenery in
    # every frame, so the event had frames and zero detections
    per_frame = [[("person", 0.9, PERSON), ("car", 0.8, CAR)]] * 8
    kept = _stub_analyzer(ana, monkeypatch, per_frame)
    hits = ana.analyze_frames(_frames(8, 0.5), event_id="ev")  # spans 3.5 s
    assert len(hits) == 8
    assert all(len(live) == 2 for _fid, live in kept)


def test_event_static_mask_never_masks_people_or_animals(ana, monkeypatch):
    per_frame = [[("person", 0.9, PERSON), ("car", 0.8, CAR)]] * 10
    kept = _stub_analyzer(ana, monkeypatch, per_frame)
    ana.analyze_frames(_frames(10, 10.0), event_id="ev")  # spans 90 s
    assert len(kept) == 10
    assert all([d[0] for d in live] == ["person"] for _fid, live in kept)  # car masked


def test_event_keeps_its_best_detection_when_everything_was_masked(ana, monkeypatch):
    per_frame = [[("car", 0.95 if i == 4 else 0.7, CAR)] for i in range(10)]
    kept = _stub_analyzer(ana, monkeypatch, per_frame)
    hits = ana.analyze_frames(_frames(10, 10.0), event_id="ev")
    assert kept == [(4, [("car", 0.95, CAR)])]
    assert [f["id"] for f in hits] == [4]


def test_event_registered_static_object_stays_dropped(ana, monkeypatch):
    # the parked car is in the registry: no detection, not even a "best" one
    ana._registry_learn("driveway", [("car", CAR)], ts=900)
    kept = _stub_analyzer(ana, monkeypatch, [[("car", 0.9, CAR)]] * 5)
    assert ana.analyze_frames(_frames(5, 0.5), event_id="ev") == []
    assert kept == []


# ---- webapp: one moment = one card ----

def _mev(eid, camera, start, dur):
    return {"id": eid, "camera": camera, "start_ts": start, "end_ts": start + dur}


def _ids(moments):
    return [[e["id"] for e in m["events"]] for m in moments]


def test_group_moments_joins_overlapping_events_per_camera():
    import webapp
    evs = [_mev("a", "driveway", 100, 10), _mev("b", "driveway", 105, 30),
           _mev("c", "driveway", 190, 5),    # 55 s after b ended: still the moment
           _mev("d", "driveway", 400, 5),    # 205 s later: a new one
           _mev("x", "backyard", 104, 10)]   # same time, other camera
    moments = webapp.group_moments(evs, gap=60, max_secs=600)
    assert _ids(moments) == [["d"], ["x"], ["a", "b", "c"]]  # newest first
    first = moments[-1]
    assert (first["start"], first["end"]) == (100, 195)


def test_group_moments_long_event_does_not_swallow_the_day():
    import webapp
    evs = [_mev("parked", "driveway", 0, 4 * 3600),   # Frigate tracked it for 4 h
           _mev("soon", "driveway", 120, 5), _mev("later", "driveway", 3600, 5)]
    assert _ids(webapp.group_moments(evs, gap=60, max_secs=600)) == [
        ["later"], ["parked", "soon"]]


def test_group_moments_caps_a_moment_of_nonstop_activity():
    import webapp
    evs = [_mev(f"e{i}", "driveway", i * 50, 40) for i in range(30)]  # 25 min, no gaps
    moments = webapp.group_moments(evs, gap=60, max_secs=600)
    assert len(moments) == 3 and all(len(m["events"]) <= 12 for m in moments)


def _cards(html):
    return html.count('<div class="card')


def test_feed_shows_one_card_per_moment_in_house_time(web):
    r = web.get("/?day=2026-12-16")
    assert r.status_code == 200
    assert "Wednesday, December 16" in r.text
    assert "19:27" in r.text and "02:27" not in r.text   # Denver, not the box's UTC
    # m1 + m1b + m1c are one card; e_empty, e_fail, e_quiet one each; e_disc hidden
    assert _cards(r.text) == 4
    assert "3 events" in r.text
    assert "4 moments from 6 events" in r.text
    assert "A person walks up the driveway carrying a box." in r.text
    assert "person · car" in r.text or "car · person" in r.text  # one person, seen thrice
    assert "person ×" not in r.text


def test_feed_default_day_is_the_newest_and_links_to_neighbours(web):
    r = web.get("/")
    assert "Thursday, December 17" in r.text and "A dog trots along the fence." in r.text
    assert 'href="/?day=2026-12-16"' in r.text            # ‹ earlier
    r = web.get("/?day=2026-12-16")
    assert 'href="/?day=2026-12-17"' in r.text            # later ›
    assert 'href="/?day=1969-12-31"' in r.text            # skips the empty decades


def test_feed_states_fallback_frame_and_dimming(web):
    r = web.get("/?day=2026-12-16")
    assert "1 not kept by Frigate hidden" in r.text
    assert "state-empty" in r.text
    assert "/thumb/frames/events/driveway/e_empty/000001.jpg?h=300" in r.text
    assert 'state-failed' in r.text and "ffmpeg: moov atom not found" in r.text
    assert r.text.count('<div class="card dim">') == 2   # e_empty and "Nothing notable."
    r = web.get("/?day=2026-12-16&status=discarded")
    assert _cards(r.text) == 1 and "not kept by Frigate" in r.text
    r = web.get("/?day=2026-12-16&status=failed")
    assert _cards(r.text) == 1


def test_feed_search_spans_days_and_filters(web):
    r = web.get("/?q=dog+fence")
    assert _cards(r.text) == 1 and "A dog trots along the fence." in r.text
    assert "searching every day" in r.text
    r = web.get("/?q=carrying")
    assert _cards(r.text) == 1 and "Wednesday, December 16" in r.text
    r = web.get("/?day=2026-12-16&camera=backyard")
    assert "No events match." in r.text


def test_dropped_camera_is_never_served(web):
    for url in ("/?day=2026-12-16", "/?status=all&q=indoors", "/entities"):
        r = web.get(url)
        assert r.status_code == 200 and "simplicam" not in r.text, url
        assert "Somebody indoors." not in r.text
    assert web.get("/event/e_indoor").status_code == 404
    assert web.get("/clip/e_indoor").status_code == 404
    assert web.get("/media/crops/simplicam/20261216/e_indoor.jpg").status_code == 404
    assert web.get("/thumb/crops/simplicam/20261216/e_indoor.jpg").status_code == 404


def test_thumb_serves_a_small_copy_of_a_full_resolution_frame(web):
    import io
    from PIL import Image
    r = web.get("/thumb/frames/events/driveway/e_empty/000001.jpg?h=192")
    assert r.status_code == 200 and r.headers["content-type"] == "image/jpeg"
    assert "max-age" in r.headers["cache-control"]
    assert Image.open(io.BytesIO(r.content)).size == (341, 192)   # was 1920x1080
    full = web.get("/media/frames/events/driveway/e_empty/000001.jpg")
    assert len(r.content) < len(full.content)
    assert web.get("/thumb/frames/events/driveway/nope.jpg").status_code == 404


# ---- webapp: event page — error text, footage, the rest of the moment ----

def _frigate(monkeypatch, answers):
    """Stub webapp.frigate_json: path prefix -> value, or an exception to raise."""
    import webapp
    asked = []

    def fake(path, timeout=4):
        asked.append(path)
        for prefix, answer in answers.items():
            if path.startswith(prefix):
                if isinstance(answer, Exception):
                    raise answer
                return answer
        raise AssertionError(f"unexpected Frigate call {path}")

    monkeypatch.setattr(webapp, "frigate_json", fake)
    return asked


def _ev_row(eid):
    import webapp
    with webapp.db() as c:
        return c.execute("SELECT * FROM events WHERE id=?", (eid,)).fetchone()


def test_clip_source_prefers_event_clip_then_recordings(monkeypatch):
    import urllib.error
    import webapp
    gone = urllib.error.HTTPError("u", 404, "Not Found", {}, None)
    _frigate(monkeypatch, {"/api/events/m1": {"has_clip": True}})
    assert webapp.clip_source(_ev_row("m1")) == (
        "event", f"{webapp.FRIGATE}/api/events/m1/clip.mp4")
    # Frigate dropped the event but still has that minute of recording
    _frigate(monkeypatch, {"/api/events/m1": gone,
                           "/api/driveway/recordings": [{"id": "seg"}]})
    kind, url = webapp.clip_source(_ev_row("m1"))
    assert kind == "recordings"
    assert url == (f"{webapp.FRIGATE}/api/driveway/start/{EVENING - 5:.0f}"
                   f"/end/{EVENING + 15:.0f}/clip.mp4")
    _frigate(monkeypatch, {"/api/events/m1": gone, "/api/driveway/recordings": []})
    assert webapp.clip_source(_ev_row("m1")) == ("gone", None)
    _frigate(monkeypatch, {"/api/events/m1": urllib.error.URLError("no route")})
    assert webapp.clip_source(_ev_row("m1")) == ("unreachable", None)
    # a sweep event has no Frigate event to ask about — straight to recordings
    asked = _frigate(monkeypatch, {"/api/driveway/recordings": [{"id": "seg"}]})
    assert webapp.clip_source(_ev_row("m1c"))[0] == "recordings"
    assert not any(p.startswith("/api/events") for p in asked)


def test_clip_is_streamed_through_the_site(web, monkeypatch):
    import io
    import webapp
    monkeypatch.setattr(webapp, "clip_source", lambda ev: ("event", "http://frigate/c.mp4"))
    opened = []

    def urlopen(url, timeout=None):
        opened.append(url)
        return io.BytesIO(b"mp4-bytes")

    monkeypatch.setattr(webapp.urllib.request, "urlopen", urlopen)
    r = web.get("/clip/m1")
    assert r.status_code == 200 and r.content == b"mp4-bytes"
    assert r.headers["content-type"] == "video/mp4"
    assert "driveway-20261216-192700.mp4" in r.headers["content-disposition"]
    assert opened == ["http://frigate/c.mp4"]
    monkeypatch.setattr(webapp, "clip_source", lambda ev: ("gone", None))
    assert web.get("/clip/m1").status_code == 404
    monkeypatch.setattr(webapp, "clip_source", lambda ev: ("unreachable", None))
    assert web.get("/clip/m1").status_code == 502


def test_event_page_plays_footage_and_lists_the_moment(web, monkeypatch):
    import webapp
    monkeypatch.setattr(webapp, "clip_source", lambda ev: ("event", "http://frigate/c.mp4"))
    r = web.get("/event/m1")
    assert r.status_code == 200
    assert '<video class="clip" controls preload="none" src="/clip/m1"' in r.text
    assert "192.168.0.13" not in r.text            # no LAN-only link to Frigate
    assert "Wed Dec 16 19:27" in r.text
    assert "Same moment" in r.text and "2 other events" in r.text
    assert 'href="/event/m1b"' in r.text and 'href="/event/m1c"' in r.text
    monkeypatch.setattr(webapp, "clip_source", lambda ev: ("gone", None))
    r = web.get("/event/m1")
    assert "<video" not in r.text and "no longer has footage" in r.text


def test_event_page_shows_why_an_event_has_nothing(web, monkeypatch):
    import webapp
    monkeypatch.setattr(webapp, "clip_source", lambda ev: ("gone", None))
    r = web.get("/event/e_fail")
    assert "Fetching this event failed." in r.text
    assert "ffmpeg: moov atom not found" in r.text
    r = web.get("/event/e_empty")
    assert "nothing was detected" in r.text
    assert "/thumb/frames/events/driveway/e_empty/000001.jpg?h=192" in r.text
    assert 'href="/media/frames/events/driveway/e_empty/000001.jpg"' in r.text
    # the player's poster is a scaled-down stored frame, not the full-size one
    monkeypatch.setattr(webapp, "clip_source", lambda ev: ("recordings", "u"))
    r = web.get("/event/e_empty")
    assert 'poster="/thumb/frames/events/driveway/e_empty/000001.jpg?h=540"' in r.text


def test_event_frigate_did_not_keep_still_offers_the_recordings(web, monkeypatch):
    # no Frigate event to ask about, but that minute of recording may exist
    asked = _frigate(monkeypatch, {"/api/driveway/recordings": [{"id": "seg"}]})
    r = web.get("/event/e_disc")
    assert "Not kept by Frigate." in r.text
    assert 'src="/clip/e_disc"' in r.text and "cut from the recordings" in r.text
    assert asked and all(p.startswith("/api/driveway/recordings") for p in asked)


# ---- vision-mcp: the dropped camera is not in the archive the agent sees ----

def test_mcp_never_serves_a_camera_outside_the_list(tmp_path, monkeypatch):
    pytest.importorskip("mcp.server.mcpserver")
    import time as _t
    import mcp_server as m
    assert "simplicam" not in m.CAMERAS
    path = str(tmp_path / "v.db")
    db = vision_worker.DB(path)
    now = _t.time()
    for eid, cam, cap in (("out", "driveway", "A person walks a dog down the driveway."),
                          ("in", "simplicam", "A person walks a dog down the hallway.")):
        db.execute("INSERT INTO events(id, source, camera, label, start_ts, end_ts, status,"
                   " created_at, caption) VALUES(?, 'frigate', ?, 'person', ?, ?,"
                   " 'analyzed', 0, ?)", (eid, cam, now - 300, now - 290, cap))
        fid = db.execute("INSERT INTO frames(event_id, camera, ts, path) VALUES(?,?,?,'x')",
                         (eid, cam, now - 300)).lastrowid
        for lab in ("person", "dog"):
            db.execute("INSERT INTO detections(frame_id, event_id, camera, ts, label, conf,"
                       " box) VALUES(?,?,?,?,?,0.9,'[0,0,1,1]')",
                       (fid, eid, cam, now - 300, lab))
    db.execute("INSERT INTO sweep_progress VALUES('simplicam', ?)", (now - 9 * 86400,))
    monkeypatch.setattr(m, "DB_PATH", path)
    t = m.timeline(since="2h")
    assert [e["camera"] for e in t["entries"]] == ["driveway"]
    assert "archive_processed_until" not in t      # the stale sweep row is ignored
    assert [e["event_id"] for e in m.recent_events(since="2h", label="person")["events"]] \
        == ["out"]
    assert [e["event_id"] for e in m.frames_with(["person", "dog"], since="2h")["results"]] \
        == ["out"]
    with m.db() as c:
        assert m._event_summary(c, "in") is None
        assert [h["event_id"] for h in m._caption_matches(c, "person dog", now - 3600, now)] \
            == ["out"]


# ---- purge_camera.py ----

def test_purge_camera_removes_one_camera_and_nothing_else(tmp_path):
    import purge_camera
    data = tmp_path
    db = vision_worker.DB(str(data / "vision.db"))
    for eid, label in ((1, "person"), (2, "person")):
        db.execute("INSERT INTO entities(id, label, centroid, n) VALUES(?,?,?,5)",
                   (eid, label, b"\0"))
    db.execute("INSERT INTO tags(id, name) VALUES(1, 'visitor')")
    for eid, cam, entity in (("keep", "driveway", 1), ("drop", "simplicam", 1),
                             ("drop2", "simplicam", 2)):
        db.execute("INSERT INTO events(id, source, camera, created_at) "
                   "VALUES(?, 'frigate', ?, 0)", (eid, cam))
        fid = db.execute("INSERT INTO frames(event_id, camera, ts, path) VALUES(?,?,1,'x')",
                         (eid, cam)).lastrowid
        did = db.execute("INSERT INTO detections(frame_id, event_id, camera, ts, label,"
                         " conf, box, entity_id) VALUES(?,?,?,1,'person',0.9,'[]',?)",
                         (fid, eid, cam, entity)).lastrowid
        db.execute("INSERT INTO detection_tags(detection_id, tag_id) VALUES(?, 1)", (did,))
        vision_worker.enqueue(db, "analyze", {"id": eid})
    vision_worker.enqueue(db, "sweep", {"camera": "simplicam", "start": 0, "end": 1})
    vision_worker.enqueue(db, "sweep", {"camera": "driveway", "start": 0, "end": 1})
    db.execute("INSERT INTO sweep_progress VALUES('simplicam', 1)")
    db.execute("INSERT INTO sweep_progress VALUES('driveway', 1)")
    for cam in ("simplicam", "driveway"):
        d = data / "crops" / cam / "20261216"
        d.mkdir(parents=True)
        (d / "a.jpg").write_bytes(b"12345")

    found = purge_camera.survey(db.conn, str(data), "simplicam")
    assert (found["events"], found["frames"], found["detections"]) == (2, 2, 2)
    assert found["detection_tags"] == 2 and found["jobs"] == 3
    assert found["entities_seen_only_here"] == 1
    assert (found["image_files"], found["image_bytes"]) == (1, 5)

    purge_camera.purge(db.conn, str(data), "simplicam")
    assert [r["id"] for r in db.query("SELECT id FROM events")] == ["keep"]
    for table in ("frames", "detections", "detection_tags"):
        assert db.query(f"SELECT COUNT(*) n FROM {table}")[0]["n"] == 1, table
    assert [r["camera"] for r in db.query("SELECT camera FROM sweep_progress")] == ["driveway"]
    assert db.query("SELECT COUNT(*) n FROM jobs")[0]["n"] == 2
    ents = {r["id"]: r["n"] for r in db.query("SELECT id, n FROM entities")}
    assert ents == {1: 1}       # #2 lived only indoors; #1's count is corrected
    assert not (data / "crops" / "simplicam").exists()
    assert (data / "crops" / "driveway" / "20261216" / "a.jpg").exists()


def test_purge_camera_refuses_a_camera_still_in_the_config(monkeypatch):
    import purge_camera
    with pytest.raises(SystemExit, match="still in"):
        purge_camera.main(["driveway", "--apply"])


def test_image_busy_reads_llama_swap_running(monkeypatch):
    import io
    import captioner

    def fake(models):
        def urlopen(req, timeout=None):
            assert req.full_url == "http://127.0.0.1:9292/running"
            return io.BytesIO(json.dumps({"running": [{"model": m} for m in models]}).encode())
        return urlopen

    cfg = {"base_url": "http://127.0.0.1:9292/v1"}
    monkeypatch.setattr(captioner.urllib.request, "urlopen", fake(["image-klein"]))
    assert captioner.image_busy(cfg)
    monkeypatch.setattr(captioner.urllib.request, "urlopen", fake(["qwen4-35b", "vlm-8b"]))
    assert not captioner.image_busy(cfg)

    def down(req, timeout=None):
        raise captioner.urllib.error.URLError("refused")
    monkeypatch.setattr(captioner.urllib.request, "urlopen", down)
    assert not captioner.image_busy(cfg)


# ---------------------------------------------------------------- /reads_as (mcp_server)

def _mcp():
    pytest.importorskip("mcp")
    import mcp_server
    return mcp_server


def test_reads_as_request_validation():
    ms = _mcp()
    ok = {"image": "aGk=", "tiles": 3, "tile": 384, "gap": 4, "trim": 44, "labels": ["tractor", "car"]}
    assert ms.reads_as_request_error(ok) is None
    for bad, needle in (({**ok, "image": ""}, "image"), ({**ok, "labels": ["car"]}, "labels"),
                        ({**ok, "labels": ["car", "car"]}, "labels"), ({**ok, "tiles": 0}, "tiles"),
                        ({**ok, "tile": 20}, "tile"), ({**ok, "trim": 200}, "trim"),
                        ({**ok, "tiles": True}, "tiles"), (None, "send JSON")):
        assert needle in (ms.reads_as_request_error(bad) or ""), bad


def test_crop_tiles_cuts_one_row_of_views_below_their_labels():
    ms = _mcp()
    from PIL import Image
    img = Image.new("RGB", (3 * 100 + 2 * 4, 100), "grey")
    img.paste((255, 0, 0), (104, 0, 204, 100))  # the second tile is red
    tiles = ms.crop_tiles(img, 3, 100, gap=4, trim=10)
    assert [t.size for t in tiles] == [(100, 80)] * 3
    assert tiles[1].getpixel((50, 40)) == (255, 0, 0) and tiles[0].getpixel((50, 40)) == (128, 128, 128)
    with pytest.raises(ValueError):
        ms.crop_tiles(img, 4, 100, gap=4)


def test_reads_as_scores_rank_by_mean_tile_similarity():
    ms = _mcp()
    import numpy as np
    text = np.eye(3)                     # three labels, orthogonal
    tiles = np.array([[1.0, 0.2, 0], [0.8, 0.0, 0.1]])
    tiles = tiles / np.linalg.norm(tiles, axis=1, keepdims=True)
    ranked = ms.reads_as_scores(tiles, text, ["tractor", "car", "dog"])
    assert [label for label, _ in ranked] == ["tractor", "car", "dog"]
    assert abs(sum(p for _, p in ranked) - 1) < 1e-3 and ranked[0][1] > 0.99
