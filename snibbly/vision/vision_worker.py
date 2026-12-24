#!/usr/bin/env python3
"""Vision pipeline ingest worker (Phase 1) — see docs/vision.md.

Two ingest paths feed one SQLite database:

  * fast path — MQTT `frigate/events` on ladybird; every ended event's
    full-resolution clip is fetched from Frigate's API and sampled at a few fps.
  * sweep path — the continuous recordings (full quality, 2-day retention) are
    pulled in chunks and sampled keyframe-only (`-skip_frame nokey`, no full
    decode), independent of Frigate's opinion of what moved. Keyframes come
    every 1-2 s depending on the camera's GOP; each file is named by its real
    pts (`pts<ms>.jpg`) so timestamps don't assume any particular spacing.

Phase 2 analyzes what Phase 1 ingests (analyzer.py, GPU): event frames get an
`analyze` job after sampling; sweep keyframes are detected inline and only the
frames containing something are kept — those cluster into `sweep`-source
events, the rest are discarded (keeping all would be ~17 GB/day of empty
driveway). Detections carry crops, CLIP embeddings, entity assignments, and
zero-shot tag scores. Two runner threads: ingest (event/sweep downloads) and
GPU (analyze jobs), sharing one GPU lock with the sweep handler.

Deployed to /opt/vision/vision_worker.py, run by the `vision-worker` systemd
unit as user `vision`, config at /etc/vision/config.toml. ffmpeg reads clip
URLs directly — nothing is buffered to disk. Health/status JSON on :8098.

Deps beyond stdlib: paho-mqtt >= 2 (Phase 2 adds the torch stack to the same
venv; see docs/vision.md for the uv incantation).
"""

import json
import logging
import os
import shutil
import signal
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
import tomllib
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

CONFIG_PATH = os.environ.get("VISION_CONFIG", "/etc/vision/config.toml")

DEFAULTS = {
    # cameras: the only ones the pipeline touches — swept, taken from MQTT,
    # shown on the web UI and served to the agent. The indoor camera is left
    # out on purpose (2026-12-16); an empty list means no restriction.
    "frigate": {"base_url": "http://192.168.0.13:5000", "cameras": ["driveway", "backyard"]},
    "mqtt": {"host": "192.168.0.13", "port": 1883, "topic": "frigate/events"},
    "http": {"bind": "0.0.0.0", "port": 8098},
    "web": {"bind": "0.0.0.0", "port": 8099, "timezone": "America/Denver",
            "moment_gap_secs": 60, "moment_max_secs": 600},
    "storage": {"data_dir": "/opt/vision/data",
                "event_frames_retain_days": 30, "sweep_frames_retain_days": 7,
                "min_free_gb": 50, "orphan_grace_hours": 24},
    "events": {"fps": 2.0, "clip_wait_secs": 15, "max_frames": 120,
               "discard_after_secs": 120},
    "sweep": {"enabled": True, "chunk_minutes": 20, "lag_minutes": 10,
              "start_offset_hours": 6},
    "analyze": {"conf_threshold": 0.40, "sweep_keep_threshold": 0.50,
                "entity_match_threshold": 0.85, "sweep_event_gap_secs": 90,
                "batch_size": 16, "static_presence": 0.5,
                "static_registry_iou": 0.5, "static_expire_chunks": 3,
                "static_min_secs": 60,
                "static_exempt_labels": ["person", "dog", "cat", "bird", "horse",
                                         "sheep", "cow", "bear"],
                "labels": ["person", "bicycle", "car", "motorcycle", "bus", "truck",
                           "dog", "cat", "bird", "horse", "sheep", "cow", "bear",
                           "backpack", "handbag", "umbrella"]},
    "caption": {"enabled": True, "base_url": "http://127.0.0.1:9292/v1",
                "model": "vlm-8b", "max_age_days": 7, "max_side": 1280,
                "max_tokens": 120, "idle_secs": 60, "retry_secs": 120,
                "camera_notes": {}},
    "mcp": {"bind": "0.0.0.0", "port": 8097, "timezone": "America/Denver",
            "night_start_hour": 21, "night_end_hour": 7,
            "web_base_url": "http://snibbly.tail0e6756.ts.net:8099"},
}

SCHEMA = """
CREATE TABLE IF NOT EXISTS events(
  id TEXT PRIMARY KEY,
  source TEXT NOT NULL,              -- 'frigate' | 'sweep' (sweep events arrive in phase 2)
  camera TEXT NOT NULL,
  label TEXT,
  start_ts REAL,
  end_ts REAL,
  top_score REAL,
  status TEXT NOT NULL DEFAULT 'pending',   -- pending | sampled | analyzed | error | discarded
  error TEXT,
  created_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS frames(
  id INTEGER PRIMARY KEY,
  event_id TEXT REFERENCES events(id),      -- NULL for kept sweep frames
  camera TEXT NOT NULL,
  ts REAL NOT NULL,
  path TEXT,                                -- NULL once retention prunes the file
  analyzed INTEGER NOT NULL DEFAULT 0       -- phase 2 flips this
);
CREATE INDEX IF NOT EXISTS frames_event ON frames(event_id);
CREATE TABLE IF NOT EXISTS jobs(
  id INTEGER PRIMARY KEY,
  kind TEXT NOT NULL,                       -- 'event' | 'sweep'
  payload TEXT NOT NULL,
  state TEXT NOT NULL DEFAULT 'queued',     -- queued | running | done | error
  attempts INTEGER NOT NULL DEFAULT 0,
  not_before REAL NOT NULL DEFAULT 0,
  error TEXT,
  created_at REAL NOT NULL,
  updated_at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS jobs_state ON jobs(state, not_before);
CREATE TABLE IF NOT EXISTS sweep_progress(
  camera TEXT PRIMARY KEY,
  swept_until REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS counters(
  key TEXT PRIMARY KEY,
  value REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS detections(
  id INTEGER PRIMARY KEY,
  frame_id INTEGER NOT NULL REFERENCES frames(id),
  event_id TEXT,
  camera TEXT NOT NULL,
  ts REAL NOT NULL,
  label TEXT NOT NULL,
  conf REAL NOT NULL,
  box TEXT NOT NULL,                        -- [x1,y1,x2,y2] px, json
  crop_path TEXT,
  embedding BLOB,                           -- f32[512], L2-normalized CLIP
  entity_id INTEGER REFERENCES entities(id)
);
CREATE INDEX IF NOT EXISTS det_event ON detections(event_id);
CREATE INDEX IF NOT EXISTS det_entity ON detections(entity_id);
CREATE TABLE IF NOT EXISTS entities(
  id INTEGER PRIMARY KEY,
  label TEXT NOT NULL,                      -- yolo class this entity belongs to
  name TEXT,                                -- user-given ("mail truck"); NULL until named
  centroid BLOB NOT NULL,                   -- running mean of member embeddings
  n INTEGER NOT NULL DEFAULT 1,
  first_seen REAL,
  last_seen REAL
);
CREATE TABLE IF NOT EXISTS tags(
  id INTEGER PRIMARY KEY,
  name TEXT UNIQUE NOT NULL,
  prompt TEXT,                              -- CLIP zero-shot text; NULL = manual-only
  threshold REAL NOT NULL DEFAULT 0.25,     -- cosine cutoff for auto-assignment
  enabled INTEGER NOT NULL DEFAULT 1,
  created_at REAL
);
CREATE TABLE IF NOT EXISTS static_objects(
  id INTEGER PRIMARY KEY,
  camera TEXT NOT NULL,
  label TEXT NOT NULL,
  box TEXT NOT NULL,                        -- [x1,y1,x2,y2] px json; refreshed on match
  first_seen REAL NOT NULL,
  last_seen REAL NOT NULL,
  hits INTEGER NOT NULL DEFAULT 0,          -- detections suppressed against this entry
  misses INTEGER NOT NULL DEFAULT 0         -- consecutive sweep chunks without a match
);
CREATE TABLE IF NOT EXISTS detection_tags(
  detection_id INTEGER NOT NULL REFERENCES detections(id),
  tag_id INTEGER NOT NULL REFERENCES tags(id),
  score REAL,
  source TEXT NOT NULL DEFAULT 'auto',      -- auto | manual
  PRIMARY KEY(detection_id, tag_id)
);
"""

RETRY_BACKOFF = [15, 60, 180, 600, 1800]  # seconds; len() == max attempts - 1

log = logging.getLogger("vision")
shutdown = threading.Event()


def load_config():
    cfg = {k: dict(v) for k, v in DEFAULTS.items()}
    with open(CONFIG_PATH, "rb") as f:
        for section, values in tomllib.load(f).items():
            cfg.setdefault(section, {}).update(values)
    return cfg


class DB:
    """One shared connection, writes serialized by a lock — traffic is tiny."""

    def __init__(self, path):
        os.makedirs(os.path.dirname(path), exist_ok=True)
        self.conn = sqlite3.connect(path, check_same_thread=False)
        self.conn.row_factory = sqlite3.Row
        self.conn.executescript("PRAGMA journal_mode=WAL;" + SCHEMA)
        self._relax_frames_path()
        self._add_columns()
        self._reclassify_discarded()
        self.lock = threading.Lock()

    # columns added after the first deploy; CREATE TABLE IF NOT EXISTS can't
    # grow an existing table, so each lands here once via ALTER TABLE
    ADDED_COLUMNS = [
        ("events", "caption", "TEXT"),           # VLM description; '' = no frame to caption
        ("events", "caption_frame_id", "INTEGER"),
        ("events", "caption_model", "TEXT"),
        ("events", "caption_ts", "REAL"),
    ]

    def _add_columns(self):
        for table, col, decl in self.ADDED_COLUMNS:
            have = {c["name"] for c in self.conn.execute(f"PRAGMA table_info({table})")}
            if col not in have:
                self.conn.execute(f"ALTER TABLE {table} ADD COLUMN {col} {decl}")
        self.conn.commit()

    def _reclassify_discarded(self):
        """Before 2026-12-16 an event Frigate announced but never stored ended
        as status 'error' after an hour of retries — 30% of the feed. Those are
        'discarded' now (see Discarded); relabel the old rows the same way."""
        self.conn.execute(
            "UPDATE events SET status='discarded', error=? "
            "WHERE status='error' AND error LIKE 'event % not in Frigate yet'",
            (DISCARDED_MSG,))
        self.conn.commit()

    def _relax_frames_path(self):
        """DBs created before 2026-11-12 have frames.path NOT NULL, which made
        retention's `SET path=NULL` throw. Rebuild the table once without it
        (detections reference frames.id; ids are copied, so they stay valid)."""
        cols = self.conn.execute("PRAGMA table_info(frames)").fetchall()
        if not any(c["name"] == "path" and c["notnull"] for c in cols):
            return
        log.info("migrating frames.path to nullable")
        self.conn.executescript("""
            BEGIN;
            CREATE TABLE frames_new(
              id INTEGER PRIMARY KEY,
              event_id TEXT REFERENCES events(id),
              camera TEXT NOT NULL,
              ts REAL NOT NULL,
              path TEXT,
              analyzed INTEGER NOT NULL DEFAULT 0);
            INSERT INTO frames_new SELECT id, event_id, camera, ts, path, analyzed FROM frames;
            DROP TABLE frames;
            ALTER TABLE frames_new RENAME TO frames;
            CREATE INDEX IF NOT EXISTS frames_event ON frames(event_id);
            COMMIT;""")

    def execute(self, sql, params=()):
        with self.lock, self.conn:
            return self.conn.execute(sql, params)

    def query(self, sql, params=()):
        with self.lock:
            return self.conn.execute(sql, params).fetchall()

    def bump(self, key, n=1):
        self.execute("INSERT INTO counters(key, value) VALUES(?, ?) "
                     "ON CONFLICT(key) DO UPDATE SET value = value + ?", (key, n, n))


def enqueue(db, kind, payload, not_before=0.0):
    now = time.time()
    db.execute("INSERT INTO jobs(kind, payload, not_before, created_at, updated_at) "
               "VALUES(?,?,?,?,?)", (kind, json.dumps(payload), not_before, now, now))


# ---- Frigate API ----

def api_json(cfg, path, timeout=10):
    with urllib.request.urlopen(cfg["frigate"]["base_url"] + path, timeout=timeout) as r:
        return json.load(r)


def footage_url(cfg, camera, start, end):
    """HLS address of a camera's recordings over a time range.

    Never use Frigate's .../clip.mp4 for this. That endpoint pipes ffmpeg
    through the API process without draining ffmpeg's stderr; once the pipe is
    full the clip stops short and one of the API's 40 worker threads is lost
    for good, and when all are gone the whole API hangs (docs/gotchas.md).
    The HLS route is served by nginx straight from the recording files."""
    return (f"{cfg['frigate']['base_url']}/vod/{camera}"
            f"/start/{start:.3f}/end/{end:.3f}/master.m3u8")


def event_url(cfg, event_id):
    """HLS address of one event's footage; see footage_url for why not clip.mp4."""
    return f"{cfg['frigate']['base_url']}/vod/event/{event_id}/master.m3u8"


def sample_clip(url, out_dir, fps=None, keyframes_only=False, timeout=900,
                frame_limit=None):
    """ffmpeg samples frames straight from the URL into out_dir. Returns count.
    frame_limit makes ffmpeg stop after that many files, whatever the clip's
    timestamps claim."""
    os.makedirs(out_dir, exist_ok=True)
    cmd = ["ffmpeg", "-nostdin", "-hide_banner", "-loglevel", "error"]
    pattern = "%06d.jpg"
    if keyframes_only:
        cmd += ["-skip_frame", "nokey", "-i", url]
        if fps:
            cmd += ["-vf", f"fps={fps}"]
        else:
            # every keyframe, each file named by its pts in ms from clip start
            # (analyzer.frame_ts reads it back) — GOP spacing varies by camera
            cmd += ["-fps_mode", "passthrough", "-frame_pts", "1",
                    "-enc_time_base", "1/1000"]
            pattern = "pts%012d.jpg"
    else:
        cmd += ["-i", url, "-vf", f"fps={fps}"]
    if frame_limit:
        cmd += ["-frames:v", str(int(frame_limit))]
    cmd += ["-q:v", "4", os.path.join(out_dir, pattern)]
    proc = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
    if proc.returncode != 0:
        raise RuntimeError(f"ffmpeg: {proc.stderr.strip()[:300]}")
    return len(os.listdir(out_dir))


EVENT_FRAME_HEADROOM = 4  # ffmpeg may write max_frames x this, then we thin


class Retry(Exception):
    """Job failed in a way that time may fix."""


class Discarded(Exception):
    """Nothing to fetch and never will be: Frigate announced the event over
    MQTT but did not store it (a brief or below-threshold track), or its
    camera is not one we process. Not an error; the event row is marked
    'discarded' and the web UI hides it unless asked."""


DISCARDED_MSG = "Frigate did not keep this event (nothing was stored for it)"


def wanted_camera(cfg, camera):
    cameras = cfg["frigate"].get("cameras") or []
    return not cameras or camera in cameras


def mqtt_event(cfg, payload):
    """The `after` block of a frigate/events message worth ingesting, else
    None: only ended events, only from the configured cameras, and not ones
    Frigate itself flags as a false positive."""
    if payload.get("type") != "end":
        return None
    after = payload.get("after") or {}
    if not after.get("id") or not wanted_camera(cfg, after.get("camera")):
        return None
    if after.get("false_positive"):
        return None
    return after


def frigate_kept(after):
    """Whether Frigate stores this ended event. It publishes an `end` for
    every track but keeps only those with a clip or a snapshot: in a listen
    on 2026-12-16 every message with both flags false answered 404 from the
    API afterwards, every one with them true was there. Only an explicit
    false/false counts — a payload without the flags goes the normal route,
    where handle_event's 404 check is the backstop."""
    return not (after.get("has_clip") is False and after.get("has_snapshot") is False)


def record_mqtt_event(cfg, db, after):
    """Store an ended Frigate event and queue its clip fetch — or, when
    Frigate isn't keeping it, store it as 'discarded' with nothing to fetch."""
    event_id = after["id"]
    if db.query("SELECT 1 FROM events WHERE id=? AND status='sampled'", (event_id,)):
        return  # duplicate end message for an event we already have
    top = after.get("top_score")
    if top is None:
        top = (after.get("data") or {}).get("top_score")
    kept = frigate_kept(after)
    db.execute(
        "INSERT OR REPLACE INTO events"
        "(id, source, camera, label, start_ts, end_ts, top_score, status, error,"
        " created_at) VALUES(?,?,?,?,?,?,?,?,?,?)",
        (event_id, "frigate", after.get("camera"), after.get("label"),
         after.get("start_time"), after.get("end_time"), top,
         "pending" if kept else "discarded", None if kept else DISCARDED_MSG,
         time.time()))
    db.bump("mqtt_events_seen")
    if not kept:
        db.bump("events_discarded")
        log.info("mqtt: event %s ended (%s/%s), not kept by Frigate", event_id,
                 after.get("camera"), after.get("label"))
        return
    enqueue(db, "event",
            {"id": event_id, "camera": after.get("camera"),
             "label": after.get("label"), "start_ts": after.get("start_time"),
             "end_ts": after.get("end_time")},
            not_before=time.time() + cfg["events"]["clip_wait_secs"])
    log.info("mqtt: event %s ended (%s/%s)", event_id,
             after.get("camera"), after.get("label"))


# ---- job handlers ----

def handle_event(cfg, db, p):
    event_id, camera = p["id"], p["camera"]
    if not wanted_camera(cfg, camera):
        raise Discarded(f"camera {camera} is not processed")
    try:
        meta = api_json(cfg, f"/api/events/{event_id}")
    except urllib.error.HTTPError as e:
        if e.code == 404:
            # an event Frigate keeps is in its API within seconds of ending
            # (the first fetch, clip_wait_secs after the end, normally finds
            # it), so a 404 a couple of minutes on means it was never kept
            ended = p.get("end_ts") or p.get("start_ts") or 0
            if time.time() - ended >= cfg["events"]["discard_after_secs"]:
                raise Discarded(DISCARDED_MSG)
            raise Retry(f"event {event_id} not in Frigate yet")
        raise
    if meta.get("has_clip"):
        url = event_url(cfg, event_id)
        keyframes = False
    else:
        # detect-only event, or clip not assembled: sample the recordings range
        start = p.get("start_ts") or time.time()
        end = p.get("end_ts") or start + 10
        if time.time() - end < 120:
            raise Retry(f"event {event_id} has no clip yet")
        url = footage_url(cfg, camera, start, end)
        keyframes = True
    out_dir = os.path.join(cfg["storage"]["data_dir"], "frames", "events",
                           camera, event_id)
    # Frigate keeps an event open for as long as a parked car stays tracked —
    # hours. At full fps that was 10-20 GB of full-res JPGs per event and it
    # filled the disk (2026-11-12). Spread at most max_frames over the event.
    max_frames = cfg["events"]["max_frames"]
    base_fps = 1.0 if keyframes else cfg["events"]["fps"]
    t0 = meta.get("start_time") or p.get("start_ts")
    t1 = meta.get("end_time") or p.get("end_ts")
    duration = (t1 - t0) if (t0 and t1) else 0
    fps = base_fps
    if duration * base_fps > max_frames:
        fps = max_frames / duration
    shutil.rmtree(out_dir, ignore_errors=True)  # a retried job starts clean
    # The fps math above is not enough on its own: on 2026-12-20 three parked-
    # car clips (0.015 fps requested) still made 120-140k JPGs each and filled
    # the disk, so ffmpeg also gets a hard file limit (headroom so the thinning
    # backstop below still spreads frames). A failed or timed-out sample leaves
    # no rows behind, so retention would never prune it: remove it here.
    try:
        n = sample_clip(url, out_dir,
                        fps=None if (keyframes and fps == base_fps) else fps,
                        keyframes_only=keyframes,
                        frame_limit=max_frames * EVENT_FRAME_HEADROOM)
    except BaseException:
        shutil.rmtree(out_dir, ignore_errors=True)
        raise
    if n == 0:
        shutil.rmtree(out_dir, ignore_errors=True)
        raise Retry(f"event {event_id}: clip produced 0 frames")
    start_ts = p.get("start_ts") or time.time()
    step = 1.0 / fps
    names = sorted(os.listdir(out_dir))
    keep = range(len(names))
    if len(names) > max_frames:  # backstop when the duration was unknown
        keep = sorted({round(i * (len(names) - 1) / (max_frames - 1))
                       for i in range(max_frames)})
        for i in set(range(len(names))) - set(keep):
            os.unlink(os.path.join(out_dir, names[i]))
        n = len(keep)
    from analyzer import frame_ts  # numpy-only at import; torch loads lazily
    with db.lock, db.conn:
        for i in keep:
            db.conn.execute(
                "INSERT INTO frames(event_id, camera, ts, path) VALUES(?,?,?,?)",
                (event_id, camera, frame_ts(start_ts, names[i], i, step),
                 os.path.join(out_dir, names[i])))
        db.conn.execute("UPDATE events SET status='sampled' WHERE id=?", (event_id,))
    db.bump("event_frames_kept", n)
    enqueue(db, "analyze", {"id": event_id})
    log.info("event %s (%s/%s): %d frames", event_id, camera, p.get("label"), n)


def handle_analyze(cfg, db, p, analyzer):
    event_id = p["id"]
    frames = db.query("SELECT id, camera, ts, path FROM frames "
                      "WHERE event_id=? AND analyzed=0", (event_id,))
    if frames:
        hits = analyzer.analyze_frames(frames, event_id=event_id)
        n_det = db.query("SELECT COUNT(*) n FROM detections WHERE event_id=?",
                         (event_id,))[0]["n"]
        db.bump("detections", n_det)
        log.info("analyze %s: %d/%d frames hit, %d detections",
                 event_id, len(hits), len(frames), n_det)
    db.execute("UPDATE events SET status='analyzed' WHERE id=?", (event_id,))


def handle_sweep(cfg, db, p, analyzer):
    camera, start, end = p["camera"], p["start"], p["end"]
    if not wanted_camera(cfg, camera):
        return  # a chunk queued before the camera was taken out of the config
    url = footage_url(cfg, camera, start, end)
    data_dir = cfg["storage"]["data_dir"]
    with tempfile.TemporaryDirectory(dir=os.path.join(data_dir, "tmp")) as tmp:
        try:
            n = sample_clip(url, tmp, keyframes_only=True)
        except RuntimeError as e:
            # no recordings in this span (camera offline, or pre-retention)
            if "404" in str(e) or "Not Found" in str(e):
                n = 0
            else:
                raise
        kept = events = 0
        if n:
            n, kept, events = analyzer.analyze_sweep_chunk(camera, start, tmp)
    db.bump("sweep_frames_seen", n)
    db.bump("sweep_frames_kept", kept)
    db.bump("sweep_events", events)
    db.bump("sweep_chunks_done")
    log.info("sweep %s %s..%s: %d frames, %d kept, %d events", camera,
             time.strftime("%H:%M", time.localtime(start)),
             time.strftime("%H:%M", time.localtime(end)), n, kept, events)


def free_gb(path):
    return shutil.disk_usage(path).free / 1e9


def disk_low(cfg):
    """True while the data disk has less free space than storage.min_free_gb.
    The ingest runner holds its jobs (they stay queued, no attempts spent)
    rather than keep writing frames into a full disk (2026-12-20)."""
    floor = cfg["storage"].get("min_free_gb") or 0
    return floor > 0 and free_gb(cfg["storage"]["data_dir"]) < floor


def job_runner(db, handlers, hold=None):
    """hold: optional callable; while it returns True no job is started."""
    kinds = ",".join(f"'{k}'" for k in handlers)
    held = False
    while not shutdown.is_set():
        if hold is not None and hold():
            if not held:
                log.warning("disk below the free-space floor: holding %s jobs", kinds)
                held = True
            shutdown.wait(60)
            continue
        if held:
            log.info("free space back above the floor: resuming %s jobs", kinds)
            held = False
        rows = db.query(
            f"SELECT * FROM jobs WHERE state='queued' AND kind IN ({kinds}) "
            "AND not_before <= ? ORDER BY kind='event' DESC, created_at LIMIT 1",
            (time.time(),))
        if not rows:
            shutdown.wait(5)
            continue
        job = rows[0]
        db.execute("UPDATE jobs SET state='running', updated_at=? WHERE id=?",
                   (time.time(), job["id"]))
        payload = json.loads(job["payload"])
        try:
            handlers[job["kind"]](payload)
            db.execute("UPDATE jobs SET state='done', updated_at=? WHERE id=?",
                       (time.time(), job["id"]))
        except Discarded as e:
            log.info("job %d: event %s discarded: %s", job["id"], payload.get("id"), e)
            db.execute("UPDATE jobs SET state='done', updated_at=? WHERE id=?",
                       (time.time(), job["id"]))
            db.execute("UPDATE events SET status='discarded', error=? WHERE id=?",
                       (str(e)[:500], payload.get("id")))
            db.bump("events_discarded")
        except Exception as e:
            attempts = job["attempts"] + 1
            # CUDA OOM is transient (e.g. big-14b borrowing GPU 1) — retry it
            retryable = isinstance(e, Retry) or "out of memory" in str(e).lower()
            if retryable and attempts <= len(RETRY_BACKOFF):
                delay = RETRY_BACKOFF[attempts - 1]
                log.info("job %d retry %d in %ds: %s", job["id"], attempts, delay, e)
                db.execute("UPDATE jobs SET state='queued', attempts=?, not_before=?, "
                           "updated_at=? WHERE id=?",
                           (attempts, time.time() + delay, time.time(), job["id"]))
            else:
                log.error("job %d (%s) failed permanently: %s", job["id"], job["kind"], e)
                db.execute("UPDATE jobs SET state='error', attempts=?, error=?, "
                           "updated_at=? WHERE id=?",
                           (attempts, str(e)[:500], time.time(), job["id"]))
                if job["kind"] == "event":
                    db.execute("UPDATE events SET status='error', error=? WHERE id=?",
                               (str(e)[:500], payload.get("id")))


# ---- MQTT fast path ----

def start_mqtt(cfg, db, state):
    import paho.mqtt.client as mqtt

    def on_connect(client, userdata, flags, reason_code, properties):
        state["mqtt_connected"] = not reason_code.is_failure
        log.info("mqtt connect: %s", reason_code)
        client.subscribe(cfg["mqtt"]["topic"])

    def on_disconnect(client, userdata, flags, reason_code, properties):
        state["mqtt_connected"] = False
        log.warning("mqtt disconnected: %s", reason_code)

    def on_message(client, userdata, msg):
        try:
            payload = json.loads(msg.payload)
        except json.JSONDecodeError:
            return
        after = mqtt_event(cfg, payload)
        if after is not None:
            record_mqtt_event(cfg, db, after)

    client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, client_id="vision-worker")
    client.on_connect, client.on_disconnect, client.on_message = \
        on_connect, on_disconnect, on_message
    client.reconnect_delay_set(min_delay=1, max_delay=60)
    client.connect_async(cfg["mqtt"]["host"], cfg["mqtt"]["port"], keepalive=60)
    client.loop_start()  # paho owns its thread and reconnects forever
    return client


# ---- sweep scheduler + retention ----

def sweep_scheduler(cfg, db):
    chunk = cfg["sweep"]["chunk_minutes"] * 60
    lag = cfg["sweep"]["lag_minutes"] * 60
    while not shutdown.is_set():
        for camera in cfg["frigate"]["cameras"]:
            rows = db.query("SELECT swept_until FROM sweep_progress WHERE camera=?",
                            (camera,))
            until = (rows[0]["swept_until"] if rows
                     else time.time() - cfg["sweep"]["start_offset_hours"] * 3600)
            while until + chunk <= time.time() - lag and not shutdown.is_set():
                enqueue(db, "sweep", {"camera": camera, "start": until,
                                      "end": until + chunk})
                until += chunk
                db.execute("INSERT OR REPLACE INTO sweep_progress VALUES(?,?)",
                           (camera, until))
        retention(cfg, db)
        shutdown.wait(60)


def retention(cfg, db):
    rows = db.query("SELECT value FROM counters WHERE key='last_retention'")
    if rows and time.time() - rows[0]["value"] < 86400:
        return
    db.execute("INSERT OR REPLACE INTO counters VALUES('last_retention', ?)",
               (time.time(),))
    # Full frames are pruned by age; their rows, detections, and crop images
    # stay (crops are ~20 KB and feed the entity galleries indefinitely).
    for source, cutoff_days in (("frigate", cfg["storage"]["event_frames_retain_days"]),
                                ("sweep", cfg["storage"]["sweep_frames_retain_days"])):
        cutoff = time.time() - cutoff_days * 86400
        cond = ("frames.event_id IN (SELECT id FROM events WHERE source=?)"
                if source == "frigate" else
                "(frames.event_id IS NULL OR frames.event_id LIKE 'sweep-%')")
        params = (source, cutoff) if source == "frigate" else (cutoff,)
        old = db.query(f"SELECT id, path FROM frames WHERE {cond} "
                       "AND path IS NOT NULL AND ts < ?", params)
        for row in old:
            try:
                os.unlink(row["path"])
            except FileNotFoundError:
                pass
            db.execute("UPDATE frames SET path=NULL WHERE id=?", (row["id"],))
        if old:
            log.info("retention: dropped %d %s frame files", len(old), source)
    db.execute("DELETE FROM jobs WHERE state='done' AND updated_at < ?",
               (time.time() - 7 * 86400,))
    sweep_orphans(cfg, db)


def sweep_orphans(cfg, db):
    """Remove event frame folders that no frames row points at, and stale
    scratch dirs. The row-based pass above never sees these: a sample that
    failed or timed out left its folder with no rows (393 GB on 2026-12-20),
    and folders whose frames were all pruned stay behind empty. Anything
    touched within orphan_grace_hours is left alone, so a job writing right
    now is never raced."""
    data_dir = cfg["storage"]["data_dir"]
    grace = cfg["storage"].get("orphan_grace_hours", 24) * 3600
    cutoff = time.time() - grace
    live = {r["event_id"] for r in db.query(
        "SELECT DISTINCT event_id FROM frames WHERE path IS NOT NULL")}

    def newest_mtime(d):
        newest = os.path.getmtime(d)
        with os.scandir(d) as it:
            for e in it:
                try:
                    newest = max(newest, e.stat(follow_symlinks=False).st_mtime)
                except FileNotFoundError:
                    pass
        return newest

    removed = freed = 0
    events_root = os.path.join(data_dir, "frames", "events")
    stale = []
    if os.path.isdir(events_root):
        for camera in os.listdir(events_root):
            cam_dir = os.path.join(events_root, camera)
            if not os.path.isdir(cam_dir):
                continue
            for event_id in os.listdir(cam_dir):
                d = os.path.join(cam_dir, event_id)
                if event_id not in live and os.path.isdir(d):
                    stale.append(d)
    tmp_root = os.path.join(data_dir, "tmp")
    if os.path.isdir(tmp_root):
        stale += [os.path.join(tmp_root, n) for n in os.listdir(tmp_root)]
    for d in stale:
        try:
            if not os.path.isdir(d) or newest_mtime(d) >= cutoff:
                continue
            with os.scandir(d) as it:
                freed += sum(e.stat(follow_symlinks=False).st_size
                             for e in it if e.is_file(follow_symlinks=False))
        except FileNotFoundError:
            continue
        shutil.rmtree(d, ignore_errors=True)
        removed += 1
    if removed:
        log.info("retention: removed %d orphan folders (%.1f GB)", removed, freed / 1e9)
    db.bump("orphan_dirs_removed", removed)


# ---- health endpoint ----

def start_health(cfg, db, state):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def do_GET(self):
            jobs = {r["state"]: r["n"] for r in db.query(
                "SELECT state, COUNT(*) n FROM jobs GROUP BY state")}
            sweep = {r["camera"]: round(time.time() - r["swept_until"])
                     for r in db.query("SELECT * FROM sweep_progress")
                     if wanted_camera(cfg, r["camera"])}
            counters = {r["key"]: r["value"] for r in db.query("SELECT * FROM counters")}
            body = json.dumps({
                "ok": state["mqtt_connected"] and jobs.get("queued", 0) < 500,
                "mqtt_connected": state["mqtt_connected"],
                "uptime_secs": round(time.time() - state["started"]),
                "jobs": jobs,
                "sweep_lag_secs": sweep,
                "disk_free_gb": round(free_gb(cfg["storage"]["data_dir"]), 1),
                "ingest_held_low_disk": disk_low(cfg),
                "counters": counters,
            }, indent=2).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    server = ThreadingHTTPServer((cfg["http"]["bind"], cfg["http"]["port"]), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server


def main():
    logging.basicConfig(level=logging.INFO, stream=sys.stdout,
                        format="%(asctime)s %(levelname)s %(message)s")
    cfg = load_config()
    data_dir = cfg["storage"]["data_dir"]
    os.makedirs(os.path.join(data_dir, "tmp"), exist_ok=True)
    db = DB(os.path.join(data_dir, "vision.db"))
    db.execute("UPDATE jobs SET state='queued' WHERE state='running'")  # crash recovery

    from analyzer import Analyzer
    analyzer = Analyzer(cfg, db)

    # self-heal: anything sampled but never analyzed gets an analyze job
    pending = {json.loads(r["payload"])["id"] for r in db.query(
        "SELECT payload FROM jobs WHERE kind='analyze' AND state IN ('queued','running')")}
    for row in db.query("SELECT id FROM events WHERE status='sampled'"):
        if row["id"] not in pending:
            enqueue(db, "analyze", {"id": row["id"]})

    state = {"mqtt_connected": False, "started": time.time()}
    start_health(cfg, db, state)
    mqtt_client = start_mqtt(cfg, db, state)
    ingest = {"event": lambda p: handle_event(cfg, db, p),
              "sweep": lambda p: handle_sweep(cfg, db, p, analyzer)}
    gpu = {"analyze": lambda p: handle_analyze(cfg, db, p, analyzer)}
    threads = [threading.Thread(target=job_runner, args=(db, ingest),
                                kwargs={"hold": lambda: disk_low(cfg)}, daemon=True),
               threading.Thread(target=job_runner, args=(db, gpu), daemon=True),
               threading.Thread(target=sweep_scheduler, args=(cfg, db), daemon=True)]
    if not cfg["sweep"]["enabled"]:
        threads.pop()
    for t in threads:
        t.start()
    log.info("vision-worker up: sweep=%s, health on :%d",
             cfg["sweep"]["enabled"], cfg["http"]["port"])

    signal.signal(signal.SIGTERM, lambda *a: shutdown.set())
    signal.signal(signal.SIGINT, lambda *a: shutdown.set())
    shutdown.wait()
    mqtt_client.loop_stop()
    log.info("vision-worker stopped")


if __name__ == "__main__":
    main()
