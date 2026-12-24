#!/usr/bin/env python3
"""What is using the disk, as Prometheus metrics (stdlib only, both machines).

Run as root by storage-metrics.timer. Writes files for node-exporter's textfile
collector; the `host` label comes from the scrape config, not from here.

  homelab_storage_bytes{dataset}            size of each named folder group
  frigate_recordings_bytes{camera,tier}     recordings by why they are still kept:
      full    younger than record.continuous.days
      event   older, but overlapping an alert/detection that has not expired
      motion  older, kept only because something moved

Read-only: it measures and never deletes. Datasets must not overlap, so a
reader can stack them inside the disk's used space.
"""
import bisect
import collections
import glob
import json
import os
import socket
import sqlite3
import subprocess
import sys
import tempfile
import time
import urllib.request

OUT_DIR = os.environ.get("TEXTFILE_DIR", "/var/lib/node-textfile")
FRIGATE = os.environ.get("FRIGATE_URL", "http://127.0.0.1:5000")
FRIGATE_DB = os.environ.get("FRIGATE_DB", "/opt/stacks/frigate/config/frigate.db")
DAY = 86400

DATASETS = {
    "ladybird": {
        "frigate_recordings": ["/srv/storage/frigate/recordings"],
        "frigate_clips": ["/srv/storage/frigate/clips", "/srv/storage/frigate/exports"],
        "photos": ["/srv/storage/photos"],
        "media": ["/srv/storage/media"],
        "files": ["/srv/storage/files"],
        "backups": ["/srv/storage/backups"],
        "docker": ["/var/lib/docker", "/var/lib/containerd"],
        "stacks": ["/opt/stacks"],
    },
    "snibbly": {
        "models": ["/opt/models"],
        "vision_frames": ["/opt/vision/data/frames"],
        "vision_crops": ["/opt/vision/data/crops"],
        "vision_db": ["/opt/vision/data/vision.db*"],
        "llm_builds": ["/opt/llama.cpp*", "/opt/sd.cpp", "/opt/llama-swap"],
        "docker": ["/var/lib/docker", "/var/lib/containerd"],
        "backups": ["/home/thomas/backups"],
        "caches": ["/home/thomas/.cache"],
    },
}


def du(patterns):
    """Bytes on disk under every path the patterns match; 0 if none exist."""
    paths = sorted(p for pat in patterns for p in glob.glob(pat))
    if not paths:
        return 0
    # Files vanish while du walks (Frigate expiry), which makes it exit 1 with
    # a usable total, so the exit code is ignored and the total is not.
    out = subprocess.run(["du", "-scx", "--block-size=1", "--", *paths],
                         capture_output=True, text=True, check=False).stdout
    return int(out.splitlines()[-1].split()[0])


def merge(spans):
    """Overlapping (start, end) pairs joined, sorted."""
    out = []
    for a, b in sorted(spans):
        if out and a <= out[-1][1]:
            out[-1][1] = max(out[-1][1], b)
        else:
            out.append([a, b])
    return out


def overlaps(merged, start, end):
    i = bisect.bisect_right(merged, [end, float("inf")]) - 1
    return i >= 0 and merged[i][1] >= start


def recording_tiers(db, record_cfg, now):
    """{(camera, tier): bytes}. record_cfg: camera -> Frigate's record block."""
    spans = collections.defaultdict(list)
    for cam, start, end, severity in db.execute(
            "SELECT camera, start_time, end_time, severity FROM reviewsegment"):
        cfg = record_cfg.get(cam, {}).get(
            "alerts" if severity == "alert" else "detections")
        if not cfg:
            continue
        end = now if end is None else end
        if now - end <= cfg["retain"]["days"] * DAY:
            spans[cam].append((start - cfg.get("pre_capture", 5),
                               end + cfg.get("post_capture", 5)))
    merged = {cam: merge(s) for cam, s in spans.items()}

    # Every configured camera reports every tier, so an empty tier reads 0
    # rather than disappearing.
    sizes = {(cam, tier): 0.0 for cam in record_cfg for tier in ("full", "motion", "event")}
    for cam, start, end, mib in db.execute(
            "SELECT camera, start_time, end_time, segment_size FROM recordings"):
        full_days = record_cfg.get(cam, {}).get("continuous", {}).get("days", 0)
        if now - end <= full_days * DAY:
            tier = "full"
        elif overlaps(merged.get(cam, []), start, end):
            tier = "event"
        else:
            tier = "motion"
        sizes[cam, tier] = sizes.get((cam, tier), 0.0) + (mib or 0) * 1048576
    return {k: int(v) for k, v in sizes.items()}


def render(name, help_text, rows):
    lines = [f"# HELP {name} {help_text}", f"# TYPE {name} gauge"]
    for labels, value in rows:
        lab = ",".join(f'{k}="{v}"' for k, v in labels.items())
        lines.append(f"{name}{{{lab}}} {value}")
    return "\n".join(lines) + "\n"


def write(filename, text):
    """Atomic, so node-exporter never reads half a file."""
    fd, tmp = tempfile.mkstemp(dir=OUT_DIR, prefix=".tmp-")
    with os.fdopen(fd, "w") as f:
        f.write(text)
    os.chmod(tmp, 0o644)
    os.replace(tmp, os.path.join(OUT_DIR, filename))


def frigate_metrics():
    with urllib.request.urlopen(FRIGATE + "/api/config", timeout=20) as r:
        cameras = json.load(r)["cameras"]
    record_cfg = {name: cam["record"] for name, cam in cameras.items()}
    db = sqlite3.connect(f"file:{FRIGATE_DB}?mode=ro", uri=True, timeout=20)
    try:
        sizes = recording_tiers(db, record_cfg, time.time())
    finally:
        db.close()
    return render("frigate_recordings_bytes", "Recordings on disk by why they are still kept.",
                  [({"camera": c, "tier": t}, v) for (c, t), v in sorted(sizes.items())])


def main():
    host = socket.gethostname().split(".")[0]
    datasets = DATASETS.get(host)
    if datasets is None:
        sys.exit(f"storage-metrics: no datasets defined for host {host!r}")
    write("storage.prom", render("homelab_storage_bytes", "Bytes on disk per dataset.",
                                 [({"dataset": n}, du(p)) for n, p in datasets.items()]))
    if host == "ladybird":
        # Second, so a Frigate restart cannot cost the folder sizes above. On
        # failure the previous frigate.prom stays; node_textfile_mtime_seconds
        # shows its age.
        write("frigate.prom", frigate_metrics())


if __name__ == "__main__":
    main()
