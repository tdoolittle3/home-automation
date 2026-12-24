import sqlite3

import storage_metrics as sm

NOW = 1_000_000_000.0
DAY = sm.DAY
MIB = 1048576


def rec(full, alerts=10, detections=7):
    def ev(days):
        return {"pre_capture": 5, "post_capture": 5, "retain": {"days": days}}
    return {"continuous": {"days": full}, "alerts": ev(alerts), "detections": ev(detections)}


def make_db(recordings, reviews=()):
    db = sqlite3.connect(":memory:")
    db.execute("CREATE TABLE recordings (camera, start_time, end_time, segment_size)")
    db.execute("CREATE TABLE reviewsegment (camera, start_time, end_time, severity)")
    db.executemany("INSERT INTO recordings VALUES (?,?,?,?)", recordings)
    db.executemany("INSERT INTO reviewsegment VALUES (?,?,?,?)", reviews)
    return db


def seg(cam, age_days, mib=10):
    start = NOW - age_days * DAY
    return (cam, start, start + 10, mib)


def test_age_decides_full_versus_motion():
    db = make_db([seg("a", 0.5), seg("a", 1.5), seg("a", 1.6)])
    out = sm.recording_tiers(db, {"a": rec(1)}, NOW)
    assert out == {("a", "full"): 10 * MIB, ("a", "motion"): 20 * MIB, ("a", "event"): 0}


def test_event_overlap_uses_the_severity_retention():
    t = NOW - 8 * DAY
    db = make_db([seg("a", 8)], [("a", t, t + 5, "detection")])
    assert sm.recording_tiers(db, {"a": rec(1)}, NOW)["a", "event"] == 0  # 7 days: expired
    db = make_db([seg("a", 8)], [("a", t, t + 5, "alert")])
    assert sm.recording_tiers(db, {"a": rec(1)}, NOW)["a", "event"] == 10 * MIB


def test_events_do_not_cross_cameras_and_open_reviews_count():
    t = NOW - 2 * DAY
    db = make_db([seg("a", 2), seg("b", 2)], [("a", t, None, "alert")])
    out = sm.recording_tiers(db, {"a": rec(1), "b": rec(1)}, NOW)
    assert out["a", "event"] == 10 * MIB
    assert out["b", "event"] == 0 and out["b", "motion"] == 10 * MIB


def test_cameras_can_have_different_policies():
    db = make_db([seg("a", 1.5), seg("b", 1.5)])
    out = sm.recording_tiers(db, {"a": rec(1), "b": rec(2)}, NOW)
    assert out["a", "motion"] == 10 * MIB and out["b", "full"] == 10 * MIB


def test_overlaps_on_merged_spans():
    m = sm.merge([(10, 20), (15, 30), (50, 60)])
    assert m == [[10, 30], [50, 60]]
    assert sm.overlaps(m, 29, 40) and sm.overlaps(m, 5, 10)
    assert not sm.overlaps(m, 31, 49) and not sm.overlaps(m, 0, 9)


def test_render_and_write(tmp_path, monkeypatch):
    monkeypatch.setattr(sm, "OUT_DIR", str(tmp_path))
    sm.write("x.prom", sm.render("m", "help.", [({"dataset": "models"}, 5)]))
    assert (tmp_path / "x.prom").read_text().endswith('m{dataset="models"} 5\n')
    assert [p.name for p in tmp_path.iterdir()] == ["x.prom"]


def test_datasets_do_not_overlap():
    for groups in sm.DATASETS.values():
        paths = [p.rstrip("*") for g in groups.values() for p in g]
        for a in paths:
            assert not any(b != a and b.startswith(a + "/") for b in paths), a
