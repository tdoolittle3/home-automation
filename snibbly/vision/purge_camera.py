#!/usr/bin/env python3
"""Delete everything the vision pipeline stored for one camera.

Taking a camera out of [frigate] cameras stops new work on it and hides what
is already stored (web UI, vision-mcp, captions), but the rows, frames and
crops stay on disk. This removes them: events, frames, detections and their
tags, queued jobs, the camera's static-object and sweep bookkeeping, entities
left with no sightings anywhere else, and the image directories.

    purge_camera.py simplicam            # dry run: what would go
    purge_camera.py simplicam --apply    # delete it (irreversible)

Refuses a camera that is still configured. Run as a user that can write
/opt/vision/data (the `vision` user, or root); the services can stay up —
SQLite serializes it with the worker. See docs/vision.md "Dropping a camera".
"""

import argparse
import os
import shutil
import sqlite3
import sys

from vision_worker import load_config, wanted_camera

IMAGE_DIRS = ("crops/{cam}", "frames/events/{cam}", "frames/sweep/{cam}")


def _dir_stats(path):
    files = size = 0
    for root, _dirs, names in os.walk(path):
        for n in names:
            files += 1
            try:
                size += os.path.getsize(os.path.join(root, n))
            except OSError:
                pass
    return files, size


def survey(conn, data_dir, camera):
    """What a purge would remove: {thing: count}."""
    def n(sql, *params):
        return conn.execute(sql, params or (camera,)).fetchone()[0]

    out = {
        "events": n("SELECT COUNT(*) FROM events WHERE camera=?"),
        "frames": n("SELECT COUNT(*) FROM frames WHERE camera=?"),
        "detections": n("SELECT COUNT(*) FROM detections WHERE camera=?"),
        "detection_tags": n("SELECT COUNT(*) FROM detection_tags WHERE detection_id IN "
                            "(SELECT id FROM detections WHERE camera=?)"),
        "jobs": n("SELECT COUNT(*) FROM jobs WHERE json_extract(payload, '$.camera')=?1 "
                  "OR json_extract(payload, '$.id') IN "
                  "(SELECT id FROM events WHERE camera=?1)"),
        "static_objects": n("SELECT COUNT(*) FROM static_objects WHERE camera=?"),
        "entities_seen_only_here": n(
            "SELECT COUNT(*) FROM entities e WHERE "
            "EXISTS(SELECT 1 FROM detections d WHERE d.entity_id=e.id AND d.camera=?1) "
            "AND NOT EXISTS(SELECT 1 FROM detections d WHERE d.entity_id=e.id "
            "AND d.camera!=?1)"),
    }
    files = size = 0
    for pattern in IMAGE_DIRS:
        f, s = _dir_stats(os.path.join(data_dir, pattern.format(cam=camera)))
        files, size = files + f, size + s
    out["image_files"] = files
    out["image_bytes"] = size
    return out


def purge(conn, data_dir, camera):
    """Delete the camera's rows (one transaction) and then its image dirs."""
    with conn:
        touched = [r[0] for r in conn.execute(
            "SELECT DISTINCT entity_id FROM detections "
            "WHERE camera=? AND entity_id IS NOT NULL", (camera,))]
        conn.execute("DELETE FROM jobs WHERE json_extract(payload, '$.camera')=?1 "
                     "OR json_extract(payload, '$.id') IN "
                     "(SELECT id FROM events WHERE camera=?1)", (camera,))
        conn.execute("DELETE FROM detection_tags WHERE detection_id IN "
                     "(SELECT id FROM detections WHERE camera=?)", (camera,))
        for table in ("detections", "frames", "events", "static_objects",
                      "sweep_progress"):
            conn.execute(f"DELETE FROM {table} WHERE camera=?", (camera,))
        # entities are shared across cameras: drop the ones this camera alone
        # fed, and correct the sighting count of the rest
        conn.execute("CREATE TEMP TABLE purge_touched(id INTEGER PRIMARY KEY)")
        conn.executemany("INSERT INTO purge_touched VALUES(?)", [(i,) for i in touched])
        conn.execute("DELETE FROM entities WHERE id IN (SELECT id FROM purge_touched) "
                     "AND NOT EXISTS(SELECT 1 FROM detections d "
                     "WHERE d.entity_id=entities.id)")
        conn.execute("UPDATE entities SET n=(SELECT COUNT(*) FROM detections d "
                     "WHERE d.entity_id=entities.id) "
                     "WHERE id IN (SELECT id FROM purge_touched)")
        conn.execute("DROP TABLE purge_touched")
    for pattern in IMAGE_DIRS:
        shutil.rmtree(os.path.join(data_dir, pattern.format(cam=camera)),
                      ignore_errors=True)


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("camera")
    ap.add_argument("--apply", action="store_true",
                    help="actually delete (default is a dry run)")
    args = ap.parse_args(argv)
    cfg = load_config()
    if cfg["frigate"].get("cameras") and wanted_camera(cfg, args.camera):
        sys.exit(f"{args.camera} is still in [frigate] cameras — remove it from "
                 "the config (and restart the services) before purging it")
    data_dir = cfg["storage"]["data_dir"]
    conn = sqlite3.connect(os.path.join(data_dir, "vision.db"), timeout=120)
    found = survey(conn, data_dir, args.camera)
    for key, value in found.items():
        if key == "image_bytes":
            print(f"  {'image size':<26}{value / 2**30:.2f} GB")
        else:
            print(f"  {key.replace('_', ' '):<26}{value}")
    if not args.apply:
        print("dry run — nothing deleted. Re-run with --apply to delete.")
        return
    purge(conn, data_dir, args.camera)
    print(f"purged {args.camera}.")


if __name__ == "__main__":
    main()
