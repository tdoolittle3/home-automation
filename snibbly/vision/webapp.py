#!/usr/bin/env python3
"""Vision pipeline web view (Phase 3) — see docs/vision.md.

A small server-rendered UI over the worker's SQLite DB: a day-by-day feed
where one moment is one card (overlapping events on a camera are grouped),
event detail with footage/frames/detections/tags, entity galleries with
rename/merge/delete, and tag management (zero-shot prompts + manual tags).
Runs as the `vision-web` systemd service on :8099, user `vision`, sharing
/opt/vision/data with the worker (WAL handles the two processes).

Only the cameras in [frigate] cameras are shown; rows and media from any
other camera (the indoor one, dropped 2026-12-16) are not served. Times are
shown in [web] timezone — the box itself runs UTC.

No auth — LAN-only by the same policy as Frigate's :5000. Writes are
housekeeping (names, merges, tags), never media.

Deps: fastapi, uvicorn, jinja2, python-multipart, pillow (same venv as the
worker).
"""

import io
import json
import os
import sqlite3
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

import numpy as np
from fastapi import FastAPI, Form, HTTPException, Request
from fastapi.responses import FileResponse, RedirectResponse, Response, StreamingResponse
from fastapi.templating import Jinja2Templates

from vision_worker import load_config

cfg = load_config()
DATA_DIR = os.path.realpath(cfg["storage"]["data_dir"])
DB_PATH = os.path.join(DATA_DIR, "vision.db")
FRIGATE = cfg["frigate"]["base_url"].rstrip("/")
WEB_CFG = cfg["web"]
TZ = ZoneInfo(WEB_CFG["timezone"])
CAMERAS = list(cfg["frigate"].get("cameras") or [])
CAM_SQL = f"camera IN ({','.join(repr(c) for c in CAMERAS)})" if CAMERAS else "1"
PAGE = 48            # entity gallery page
SEARCH_PAGE = 300    # events per page when a search spans every day
NOTHING = "nothing notable"
CLIP_PAD = 5         # seconds of recording either side of a recordings-range clip
CLIP_MAX = 600       # longest recordings-range clip we ask Frigate to build

# what an event without a detection crop is, in words (see event_state)
STATE_LABELS = {"processing": "processing", "empty": "nothing detected",
                "failed": "failed", "discarded": "not kept by Frigate"}
STATUS_SQL = {
    "": "e.status != 'discarded'",
    "all": "1",
    "detected": "EXISTS(SELECT 1 FROM detections d WHERE d.event_id=e.id)",
    "empty": "e.status = 'analyzed' AND NOT EXISTS("
             "SELECT 1 FROM detections d WHERE d.event_id=e.id)",
    "failed": "e.status = 'error'",
    "discarded": "e.status = 'discarded'",
    "processing": "e.status IN ('pending', 'sampled')",
}

app = FastAPI()
templates = Jinja2Templates(
    directory=os.path.join(os.path.dirname(os.path.abspath(__file__)), "templates"))


def cam_sql(alias):
    """CAM_SQL for a table alias in a join."""
    return f"{alias}.{CAM_SQL}" if CAMERAS else "1"


def _local(ts):
    return datetime.fromtimestamp(ts, TZ)


def fmt_dt(ts):
    if not ts:
        return "?"
    t = _local(ts)
    return f"{t:%a %b} {t.day} {t:%H:%M}"


def fmt_dur(secs):
    secs = int(round(secs or 0))
    if secs < 60:
        return f"{secs}s"
    if secs < 3600:
        return f"{secs // 60}m {secs % 60}s"
    return f"{secs // 3600}h {secs % 3600 // 60}m"


def _rel(p):
    return os.path.relpath(p, DATA_DIR).replace(os.sep, "/")


templates.env.filters["dt"] = fmt_dt
templates.env.filters["tm"] = lambda ts: f"{_local(ts):%H:%M}" if ts else "?"
templates.env.filters["dur"] = fmt_dur
templates.env.filters["isoday"] = lambda ts: _local(ts).date().isoformat()
templates.env.filters["media"] = lambda p: "/media/" + _rel(p) if p else ""
templates.env.filters["thumb"] = lambda p, h=192: f"/thumb/{_rel(p)}?h={h}" if p else ""


def db():
    conn = sqlite3.connect(DB_PATH, timeout=15)
    conn.row_factory = sqlite3.Row
    return conn


def render(name, request, **ctx):
    return templates.TemplateResponse(request, name, ctx)


def _in_chunks(c, sql, ids, size=500):
    """Run `sql` (one `{marks}` placeholder) over ids in IN-list sized bites."""
    for i in range(0, len(ids), size):
        part = ids[i:i + size]
        yield from c.execute(sql.format(marks=",".join("?" * len(part))), part)


# ---- media ----

def _media_path(path):
    full = os.path.realpath(os.path.join(DATA_DIR, path))
    if not full.startswith(DATA_DIR + os.sep) or not os.path.isfile(full):
        raise HTTPException(404)
    # crops/<camera>/…, frames/events/<camera>/…, frames/sweep/<camera>/… — a
    # file under a camera that isn't configured is not served
    if CAMERAS and not set(os.path.relpath(full, DATA_DIR).split(os.sep)) & set(CAMERAS):
        raise HTTPException(404)
    return full


@app.get("/media/{path:path}")
def media(path: str):
    return FileResponse(_media_path(path))


@app.get("/thumb/{path:path}")
def thumb(path: str, h: int = 192):
    """A stored frame scaled down to height h. The frames are full camera
    resolution (up to 2688x1520); pages that show them as thumbnails load
    these instead and link to the original."""
    from PIL import Image
    full = _media_path(path)
    h = max(48, min(h, 720))
    try:
        im = Image.open(full)
        im.draft("RGB", (h * 4, h))  # JPEG: decode at 1/2, 1/4, 1/8 scale
        im = im.convert("RGB")
        im.thumbnail((h * 4, h))
        buf = io.BytesIO()
        im.save(buf, "JPEG", quality=80)
    except OSError:
        raise HTTPException(404)
    return Response(buf.getvalue(), media_type="image/jpeg",
                    headers={"Cache-Control": "public, max-age=604800"})


# ---- moments: one card per camera + overlapping time ----

def is_notable(caption):
    return bool(caption) and not caption.strip().lower().startswith(NOTHING)


def event_state(ev):
    """'ok' when the event has detections, else why it has none."""
    if ev["dets"]:
        return "ok"
    if ev["status"] == "discarded":
        return "discarded"
    if ev["status"] == "error":
        return "failed"
    if ev["status"] in ("pending", "sampled"):
        return "processing"
    return "empty"


def group_moments(events, gap, max_secs):
    """Group events into moments, newest first. Frigate raises one event per
    tracked object and the sweep adds its own, so one person walking up the
    driveway used to be three or four cards. Events on the same camera join a
    moment while they start within `gap` seconds of it; a moment stops taking
    new events `max_secs` after it began, and an event open for hours (a
    parked car Frigate keeps tracking) only holds the door open that long too,
    so it can't swallow the whole day."""
    moments, open_by_cam = [], {}
    for ev in sorted(events, key=lambda e: e["start_ts"] or 0):
        start = ev["start_ts"] or 0
        end = max(ev["end_ts"] or start, start)
        m = open_by_cam.get(ev["camera"])
        if m and start <= m["join_until"] + gap and start - m["start"] < max_secs:
            m["events"].append(ev)
            m["end"] = max(m["end"], end)
            m["join_until"] = max(m["join_until"], min(end, start + max_secs))
        else:
            m = {"camera": ev["camera"], "start": start, "end": end,
                 "join_until": min(end, start + max_secs), "events": [ev]}
            open_by_cam[ev["camera"]] = m
            moments.append(m)
    moments.sort(key=lambda m: -m["start"])
    return moments


def describe_moment(m):
    """Fill in what the card shows: lead event, thumbnail, caption, state."""
    evs = m["events"]
    for e in evs:
        e.setdefault("caption", None)  # column arrives with the worker's migration
    lead = max(evs, key=lambda e: (is_notable(e["caption"]), bool(e["thumb"]), e["dets"]))
    states = {event_state(e) for e in evs}
    state = "ok" if "ok" in states else next(
        s for s in ("processing", "empty", "failed", "discarded") if s in states)
    quiet = any(e["caption"] and not is_notable(e["caption"]) for e in evs)
    notable = is_notable(lead["caption"])
    m.update(
        lead=lead, n=len(evs), label=lead["label"], state=state,
        thumb=lead["thumb"] or next((e["thumb"] for e in evs if e["thumb"]), None),
        frame=None, comp=[],
        caption=lead["caption"] if notable else ("Nothing notable." if quiet else None),
        sources=sorted({e["source"] for e in evs}),
        error=next((e["error"] for e in evs if e["status"] == "error" and e["error"]), None),
        # nothing worth a second look: the VLM said so, or nothing was detected
        dim=not notable and (quiet or state in ("empty", "discarded")))
    return m


def _add_composition(c, moments):
    """Per moment: labels with distinct-individual counts ("person ×2 · car"),
    counted across all its events; unclustered detections each count as one."""
    owner = {e["id"]: m for m in moments for e in m["events"] if e["dets"]}
    seen = {}
    for r in _in_chunks(
            c, "SELECT DISTINCT event_id, label, COALESCE(entity_id, -id) who "
               "FROM detections WHERE event_id IN ({marks})", list(owner)):
        seen.setdefault(id(owner[r["event_id"]]), {}).setdefault(
            r["label"], set()).add(r["who"])
    for m in moments:
        labels = seen.get(id(m), {})
        m["comp"] = sorted(((lab, len(who)) for lab, who in labels.items()),
                           key=lambda x: (-x[1], x[0]))


def _add_fallback_frames(c, moments):
    """A moment with no detection crop still gets a picture when any of its
    events kept frames: the middle one (a clip's first frames are pre-roll)."""
    need = {e["id"]: m for m in moments if not m["thumb"] for e in m["events"]}
    frames = {}
    for r in _in_chunks(
            c, "SELECT event_id, path FROM frames WHERE path IS NOT NULL "
               "AND event_id IN ({marks}) ORDER BY ts", list(need)):
        frames.setdefault(r["event_id"], []).append(r["path"])
    for m in moments:
        if m["thumb"]:
            continue
        paths = max((frames.get(e["id"], []) for e in m["events"]), key=len)
        if paths:
            m["frame"] = paths[len(paths) // 2]


# ---- events ----

def _parse_day(text):
    try:
        return date.fromisoformat(text)
    except ValueError:
        return None


def _day_bounds(day):
    start = datetime(day.year, day.month, day.day, tzinfo=TZ)
    nxt = day + timedelta(days=1)
    return start.timestamp(), datetime(nxt.year, nxt.month, nxt.day, tzinfo=TZ).timestamp()


def _event_filters(f):
    """WHERE clauses + params for everything except the time window and status."""
    where, params = [cam_sql("e")], []
    for col in ("camera", "source", "label"):
        if f[col]:
            where.append(f"e.{col} = ?")
            params.append(f[col])
    if f["entity"]:
        where.append("EXISTS(SELECT 1 FROM detections d WHERE d.event_id=e.id"
                     " AND d.entity_id=?)")
        params.append(f["entity"])
    if f["tag"]:
        where.append("EXISTS(SELECT 1 FROM detections d JOIN detection_tags dt"
                     " ON dt.detection_id=d.id WHERE d.event_id=e.id AND dt.tag_id=?)")
        params.append(f["tag"])
    for word in f["q"].lower().split():
        where.append("LOWER(e.caption) LIKE ?")
        params.append(f"%{word}%")
    return where, params


@app.get("/")
def events(request: Request, day: str = "", camera: str = "", source: str = "",
           label: str = "", status: str = "", q: str = "", entity: int = 0,
           tag: int = 0, before: float = 0.0):
    if status not in STATUS_SQL:
        status = ""
    f = {"day": "", "camera": camera, "source": source, "label": label,
         "status": status, "q": q.strip(), "entity": entity, "tag": tag}
    base, params = _event_filters(f)
    shown = base + [STATUS_SQL[status]]
    the_day = _parse_day(day)
    # a search (words, tag, entity) spans every day unless a day is picked;
    # plain browsing is one day at a time, starting at the newest with events
    searching = bool(f["q"] or tag or entity) and not the_day
    with db() as c:
        def one(sql, extra=()):
            return c.execute(sql, params + list(extra)).fetchone()[0]

        if not searching and not the_day:
            newest = one(f"SELECT MAX(e.start_ts) FROM events e WHERE {' AND '.join(shown)}")
            the_day = _local(newest).date() if newest else datetime.now(TZ).date()
        window, wparams = [], []
        prev_day = next_day = None
        if searching:
            if before:
                window, wparams = ["e.start_ts < ?"], [before]
        else:
            f["day"] = the_day.isoformat()
            t0, t1 = _day_bounds(the_day)
            window, wparams = ["e.start_ts >= ?", "e.start_ts < ?"], [t0, t1]
            older = one(f"SELECT MAX(e.start_ts) FROM events e WHERE "
                        f"{' AND '.join(shown)} AND e.start_ts < ?", [t0])
            newer = one(f"SELECT MIN(e.start_ts) FROM events e WHERE "
                        f"{' AND '.join(shown)} AND e.start_ts >= ?", [t1])
            prev_day = _local(older).date().isoformat() if older else None
            next_day = _local(newer).date().isoformat() if newer else None
        rows = [dict(r) for r in c.execute(
            f"""SELECT e.*,
                 (SELECT COUNT(*) FROM detections d WHERE d.event_id=e.id) dets,
                 (SELECT crop_path FROM detections d WHERE d.event_id=e.id
                   ORDER BY conf DESC LIMIT 1) thumb
                FROM events e WHERE {' AND '.join(shown + window)}
                ORDER BY e.start_ts DESC LIMIT ?""",
            params + wparams + [SEARCH_PAGE if searching else -1])]
        hidden = 0
        if status == "":
            hidden = one(f"SELECT COUNT(*) FROM events e WHERE "
                         f"{' AND '.join(base + window)} AND e.status = 'discarded'",
                         wparams)
        moments = [describe_moment(m) for m in group_moments(
            rows, WEB_CFG["moment_gap_secs"], WEB_CFG["moment_max_secs"])]
        _add_composition(c, moments)
        _add_fallback_frames(c, moments)
        cameras = [r[0] for r in c.execute(
            f"SELECT DISTINCT camera FROM events WHERE {CAM_SQL} ORDER BY camera")]
        labels = [r[0] for r in c.execute(
            f"SELECT DISTINCT label FROM events WHERE label IS NOT NULL AND {CAM_SQL}"
            f" ORDER BY label")]
        tags = c.execute("SELECT id, name FROM tags ORDER BY name").fetchall()

    days = []  # [(heading, [moments])], newest day first
    for m in moments:
        t = _local(m["start"])
        heading = f"{t:%A, %B} {t.day}"
        if not days or days[-1][0] != heading:
            days.append((heading, []))
        days[-1][1].append(m)

    def link(**change):
        """This page's URL with some filters changed ('' / 0 drops one)."""
        args = {k: v for k, v in {**f, **change}.items() if v}
        return "/?" + urllib.parse.urlencode(args) if args else "/"

    older_link = None
    if searching and len(rows) == SEARCH_PAGE:
        older_link = link(before=rows[-1]["start_ts"])
    return render("events.html", request, days=days, f=f, link=link,
                  n_moments=len(moments), n_events=len(rows), hidden=hidden,
                  searching=searching, prev_day=prev_day, next_day=next_day,
                  today=datetime.now(TZ).date().isoformat(), older_link=older_link,
                  cameras=cameras, labels=labels, tags=tags,
                  state_labels=STATE_LABELS)


# ---- footage: ask Frigate what it still has, and play it through us ----

def frigate_json(path, timeout=4):
    with urllib.request.urlopen(FRIGATE + path, timeout=timeout) as r:
        return json.load(r)


def clip_source(ev):
    """Where Frigate can serve this event's footage from, checked now.
    Returns (kind, url): 'event' = the event's own clip; 'recordings' = a cut
    of the continuous recordings over the event's time (sweep events, Frigate
    events whose clip is gone but whose recordings aren't, and events Frigate
    never kept at all); 'gone' = retention has removed it; 'unreachable' =
    Frigate didn't answer."""
    cam = urllib.parse.quote(ev["camera"], safe="")
    try:
        if ev["source"] == "frigate" and ev["status"] != "discarded":
            eid = urllib.parse.quote(ev["id"], safe="")
            try:
                if frigate_json(f"/api/events/{eid}").get("has_clip"):
                    return "event", f"{FRIGATE}/api/events/{eid}/clip.mp4"
            except urllib.error.HTTPError as e:
                if e.code != 404:
                    raise
        start = ev["start_ts"]
        if not start:
            return "gone", None
        end = max(ev["end_ts"] or start, start)
        t0, t1 = start - CLIP_PAD, min(end, start + CLIP_MAX) + CLIP_PAD
        if frigate_json(f"/api/{cam}/recordings?after={t0:.0f}&before={t1:.0f}"):
            return "recordings", f"{FRIGATE}/api/{cam}/start/{t0:.0f}/end/{t1:.0f}/clip.mp4"
        return "gone", None
    except (urllib.error.URLError, TimeoutError, OSError, ValueError):
        return "unreachable", None


def _get_event(c, event_id):
    ev = c.execute(f"SELECT * FROM events WHERE id=? AND {CAM_SQL}",
                   (event_id,)).fetchone()
    if not ev:
        raise HTTPException(404)
    return ev


@app.get("/clip/{event_id}")
def clip(event_id: str):
    """The event's footage, streamed from Frigate through this server — so it
    plays wherever this site is reachable (the tailnet name included), not
    only where Frigate's LAN address is."""
    with db() as c:
        ev = _get_event(c, event_id)
    kind, url = clip_source(ev)
    if not url:
        raise HTTPException(404 if kind == "gone" else 502)
    try:
        upstream = urllib.request.urlopen(url, timeout=60)
    except (urllib.error.URLError, TimeoutError, OSError):
        raise HTTPException(502)

    def body():
        with upstream:
            while chunk := upstream.read(1 << 16):
                yield chunk

    name = f"{ev['camera']}-{_local(ev['start_ts'] or 0):%Y%m%d-%H%M%S}.mp4"
    return StreamingResponse(body(), media_type="video/mp4", headers={
        "Content-Disposition": f'inline; filename="{name}"', "Cache-Control": "no-store"})


@app.get("/event/{event_id}")
def event(request: Request, event_id: str):
    gap, max_secs = WEB_CFG["moment_gap_secs"], WEB_CFG["moment_max_secs"]
    with db() as c:
        ev = _get_event(c, event_id)
        dets = c.execute(
            """SELECT d.id, d.ts, d.label, d.conf, d.crop_path, d.entity_id,
                      e.name entity_name
               FROM detections d LEFT JOIN entities e ON e.id=d.entity_id
               WHERE d.event_id=? ORDER BY d.conf DESC""",
            (event_id,)).fetchall()
        det_tags = {}
        for r in c.execute(
                """SELECT dt.detection_id, dt.tag_id, dt.source, t.name,
                          ROUND(dt.score, 3) score
                   FROM detection_tags dt JOIN tags t ON t.id=dt.tag_id
                   WHERE dt.detection_id IN (SELECT id FROM detections WHERE event_id=?)""",
                (event_id,)):
            det_tags.setdefault(r["detection_id"], []).append(r)
        frames = c.execute(
            "SELECT * FROM frames WHERE event_id=? AND path IS NOT NULL "
            "ORDER BY ts LIMIT 24", (event_id,)).fetchall()
        all_tags = c.execute("SELECT id, name FROM tags ORDER BY name").fetchall()
        # the other events of this moment (same grouping rule as the feed)
        start = ev["start_ts"] or 0
        end = max(ev["end_ts"] or start, start)
        siblings = c.execute(
            """SELECT e.*, (SELECT COUNT(*) FROM detections d WHERE d.event_id=e.id) dets
               FROM events e
               WHERE e.camera=? AND e.id != ? AND e.status != 'discarded'
                 AND e.start_ts <= ?
                 AND MIN(COALESCE(e.end_ts, e.start_ts), e.start_ts + ?) >= ?
               ORDER BY e.start_ts LIMIT 30""",
            (ev["camera"], event_id, min(end, start + max_secs) + gap,
             max_secs, start - gap)).fetchall()
    # one card per (entity, label), not one row per near-identical crop; dets
    # arrive conf-desc, so the first member of a group is its best detection
    groups = {}
    for d in dets:
        g = groups.setdefault((d["entity_id"], d["label"]), {
            "best": d, "n": 0, "first": d["ts"], "last": d["ts"],
            "crops": [], "tags": {}})
        g["n"] += 1
        g["first"], g["last"] = min(g["first"], d["ts"]), max(g["last"], d["ts"])
        if d["crop_path"] and len(g["crops"]) < 24:
            g["crops"].append(d)
        for t in det_tags.get(d["id"], []):
            best = g["tags"].get(t["tag_id"])
            if best is None or (t["score"] or 1) > (best["score"] or 1):
                g["tags"][t["tag_id"]] = t
    groups = sorted(groups.values(), key=lambda g: -g["n"])
    state = event_state({"dets": len(dets), "status": ev["status"]})
    poster = frames[len(frames) // 2]["path"] if frames else None
    return render("event.html", request, ev=ev, groups=groups, ndets=len(dets),
                  frames=frames, all_tags=all_tags, siblings=siblings, poster=poster,
                  state=state, state_label=STATE_LABELS.get(state),
                  footage=clip_source(ev)[0])


# ---- entities ----

@app.get("/entities")
def entities(request: Request):
    with db() as c:
        rows = c.execute(
            f"""SELECT e.*,
                 (SELECT crop_path FROM detections d WHERE d.entity_id=e.id
                   AND {cam_sql('d')} ORDER BY d.ts DESC LIMIT 1) thumb
               FROM entities e
               WHERE EXISTS(SELECT 1 FROM detections d WHERE d.entity_id=e.id
                            AND {cam_sql('d')})
               ORDER BY e.label, e.n DESC""").fetchall()
        try:
            statics = c.execute(f"SELECT * FROM static_objects WHERE {CAM_SQL} "
                                "ORDER BY camera, label").fetchall()
        except sqlite3.OperationalError:  # worker hasn't created the table yet
            statics = []
    groups = {}
    for r in rows:
        groups.setdefault(r["label"], []).append(r)
    return render("entities.html", request, groups=groups, statics=statics)


@app.post("/static/{static_id}/delete")
def static_delete(static_id: int):
    """Forget a static object. If it's still in frame and static, the next
    sweep chunk re-registers it — deleting means "re-evaluate", not "allow"."""
    with db() as c:
        c.execute("DELETE FROM static_objects WHERE id=?", (static_id,))
    return RedirectResponse("/entities", status_code=303)


@app.get("/entity/{entity_id}")
def entity(request: Request, entity_id: int, page: int = 0):
    with db() as c:
        ent = c.execute("SELECT * FROM entities WHERE id=?", (entity_id,)).fetchone()
        if not ent:
            raise HTTPException(404)
        dets = c.execute(
            f"""SELECT d.*, ROUND(d.conf, 2) c2 FROM detections d
               WHERE d.entity_id=? AND {cam_sql('d')}
               ORDER BY d.ts DESC LIMIT ? OFFSET ?""",
            (entity_id, PAGE * 2, page * PAGE * 2)).fetchall()
        others = c.execute(
            "SELECT id, label, name, n FROM entities WHERE id != ? ORDER BY n DESC",
            (entity_id,)).fetchall()
    return render("entity.html", request, ent=ent, dets=dets, others=others, page=page)


@app.post("/entity/{entity_id}/rename")
def entity_rename(entity_id: int, name: str = Form("")):
    with db() as c:
        c.execute("UPDATE entities SET name=? WHERE id=?",
                  (name.strip() or None, entity_id))
    return RedirectResponse(f"/entity/{entity_id}", status_code=303)


@app.post("/entity/{entity_id}/merge")
def entity_merge(entity_id: int, into: int = Form(...)):
    """Absorb entity_id into `into`: detections move, centroids blend by
    weight, the absorbed row disappears."""
    with db() as c:
        a = c.execute("SELECT * FROM entities WHERE id=?", (into,)).fetchone()
        b = c.execute("SELECT * FROM entities WHERE id=?", (entity_id,)).fetchone()
        if not a or not b:
            raise HTTPException(404)
        ca = np.frombuffer(a["centroid"], dtype=np.float32) * a["n"]
        cb = np.frombuffer(b["centroid"], dtype=np.float32) * b["n"]
        merged = ca + cb
        merged = merged / np.linalg.norm(merged)
        c.execute("UPDATE detections SET entity_id=? WHERE entity_id=?",
                  (into, entity_id))
        c.execute("UPDATE entities SET centroid=?, n=n+?, "
                  "first_seen=MIN(first_seen, ?), last_seen=MAX(last_seen, ?) WHERE id=?",
                  (merged.astype(np.float32).tobytes(), b["n"],
                   b["first_seen"], b["last_seen"], into))
        c.execute("DELETE FROM entities WHERE id=?", (entity_id,))
    return RedirectResponse(f"/entity/{into}", status_code=303)


@app.post("/entity/{entity_id}/delete")
def entity_delete(entity_id: int):
    with db() as c:
        c.execute("UPDATE detections SET entity_id=NULL WHERE entity_id=?", (entity_id,))
        c.execute("DELETE FROM entities WHERE id=?", (entity_id,))
    return RedirectResponse("/entities", status_code=303)


# ---- tags ----

@app.get("/tags")
def tags(request: Request):
    with db() as c:
        rows = c.execute(
            """SELECT t.*, (SELECT COUNT(*) FROM detection_tags dt
                             WHERE dt.tag_id=t.id) hits
               FROM tags t ORDER BY t.name""").fetchall()
    return render("tags.html", request, tags=rows)


@app.post("/tags/create")
def tag_create(name: str = Form(...), prompt: str = Form(""), threshold: float = Form(0.25)):
    with db() as c:
        c.execute("INSERT OR IGNORE INTO tags(name, prompt, threshold, created_at)"
                  " VALUES(?,?,?,?)",
                  (name.strip(), prompt.strip() or None, threshold, time.time()))
    return RedirectResponse("/tags", status_code=303)


@app.post("/tags/{tag_id}/update")
def tag_update(tag_id: int, prompt: str = Form(""), threshold: float = Form(0.25),
               enabled: int = Form(0)):
    with db() as c:
        c.execute("UPDATE tags SET prompt=?, threshold=?, enabled=? WHERE id=?",
                  (prompt.strip() or None, threshold, enabled, tag_id))
    return RedirectResponse("/tags", status_code=303)


@app.post("/tags/{tag_id}/delete")
def tag_delete(tag_id: int):
    with db() as c:
        c.execute("DELETE FROM detection_tags WHERE tag_id=?", (tag_id,))
        c.execute("DELETE FROM tags WHERE id=?", (tag_id,))
    return RedirectResponse("/tags", status_code=303)


@app.post("/detection/{det_id}/tag")
def detection_tag(det_id: int, tag_id: int = Form(...), back: str = Form("/")):
    with db() as c:
        c.execute("INSERT OR REPLACE INTO detection_tags"
                  "(detection_id, tag_id, score, source) VALUES(?,?,NULL,'manual')",
                  (det_id, tag_id))
    return RedirectResponse(back, status_code=303)


@app.post("/detection/{det_id}/untag")
def detection_untag(det_id: int, tag_id: int = Form(...), back: str = Form("/")):
    with db() as c:
        c.execute("DELETE FROM detection_tags WHERE detection_id=? AND tag_id=?",
                  (det_id, tag_id))
    return RedirectResponse(back, status_code=303)


if __name__ == "__main__":
    import uvicorn
    uvicorn.run(app, host=cfg["web"]["bind"], port=cfg["web"]["port"], log_level="warning")
