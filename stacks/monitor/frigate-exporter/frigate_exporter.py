"""Frigate → Prometheus exporter + per-camera health endpoints (stdlib only).

GET /metrics          Prometheus text format, built fresh on each scrape:
  frigate_up                              1 if /api/stats answered
  frigate_uptime_seconds                  Frigate service uptime
  frigate_camera_fps{camera}              frames arriving from the camera
  frigate_camera_process_fps{camera}      frames Frigate processed
  frigate_camera_skipped_fps{camera}      frames dropped
  frigate_camera_detection_fps{camera}    object detections per second
  frigate_detector_inference_ms{detector} detector speed
  frigate_storage_used_bytes{mount} / frigate_storage_total_bytes{mount}
  frigate_recording_coverage_ratio{camera}
      share of the window [now-6m, now-1m] covered by recording segments
      (0..1). The 1-minute lag skips the segment still being written. Graphed
      over time this IS the "which cameras have footage when" grid.
  frigate_recording_last_segment_age_seconds{camera}

GET /health/<camera>  200 if recent footage exists (and camera_fps > 0 when
                      detection is on), else
                      503 with the reason — Uptime Kuma's "stream" monitors.
"""
import json
import os
import time
import urllib.parse
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

FRIGATE = os.environ.get("FRIGATE_URL", "http://192.168.0.13:5000").rstrip("/")
PORT = int(os.environ.get("LISTEN_PORT", "9101"))
WINDOW_END_LAG = 60
WINDOW = 300
STALE_FOOTAGE = 600  # /health fails when the newest segment is older than this
TIMEOUT = 8


def get(path, **params):
    url = FRIGATE + path + ("?" + urllib.parse.urlencode(params) if params else "")
    with urllib.request.urlopen(url, timeout=TIMEOUT) as r:
        return json.load(r)


def coverage(camera, now):
    """(ratio over the window, age of newest segment end or None)."""
    start, end = now - WINDOW_END_LAG - WINDOW, now - WINDOW_END_LAG
    segs = get(f"/api/{urllib.parse.quote(camera)}/recordings",
               after=int(now - 3600), before=int(now))
    covered, newest = 0.0, None
    for s in segs:
        a, b = float(s["start_time"]), float(s["end_time"])
        newest = b if newest is None else max(newest, b)
        covered += max(0.0, min(b, end) - max(a, start))
    return min(1.0, covered / WINDOW), (None if newest is None else now - newest)


def esc(v):
    return str(v).replace("\\", "\\\\").replace('"', '\\"').replace("\n", " ")


def collect():
    lines, now = [], time.time()

    def m(name, value, **labels):
        lab = ",".join(f'{k}="{esc(v)}"' for k, v in labels.items())
        lines.append(f"{name}{{{lab}}} {value}" if lab else f"{name} {value}")

    try:
        stats = get("/api/stats")
    except Exception as e:  # noqa: BLE001 — any failure means "Frigate down"
        m("frigate_up", 0)
        lines.append(f"# error: {esc(e)}")
        return "\n".join(lines) + "\n", {}
    m("frigate_up", 1)
    svc = stats.get("service", {})
    if "uptime" in svc:
        m("frigate_uptime_seconds", svc["uptime"])
    for mount, st in (svc.get("storage") or {}).items():
        if isinstance(st, dict) and "total" in st:
            # Frigate reports MiB
            m("frigate_storage_total_bytes", int(st["total"] * 1048576), mount=mount)
            m("frigate_storage_used_bytes", int(st.get("used", 0) * 1048576), mount=mount)
    for det, d in (stats.get("detectors") or {}).items():
        if "inference_speed" in d:
            m("frigate_detector_inference_ms", d["inference_speed"], detector=det)

    health = {}
    for cam, c in (stats.get("cameras") or {}).items():
        fps = c.get("camera_fps", 0) or 0
        m("frigate_camera_fps", fps, camera=cam)
        m("frigate_camera_process_fps", c.get("process_fps", 0) or 0, camera=cam)
        m("frigate_camera_skipped_fps", c.get("skipped_fps", 0) or 0, camera=cam)
        m("frigate_camera_detection_fps", c.get("detection_fps", 0) or 0, camera=cam)
        try:
            ratio, age = coverage(cam, now)
            m("frigate_recording_coverage_ratio", round(ratio, 4), camera=cam)
            if age is not None:
                m("frigate_recording_last_segment_age_seconds", int(age), camera=cam)
        except Exception as e:  # noqa: BLE001
            ratio, age = None, None
            lines.append(f"# coverage error {esc(cam)}: {esc(e)}")
        # camera_fps reads 0 when detection is off (simplicam since #128),
        # so the frame check only applies to detecting cameras; footage age
        # covers the rest.
        if c.get("detection_enabled", True) and fps <= 0:
            health[cam] = (False, f"no frames from camera (camera_fps={fps})")
        elif age is None or age > STALE_FOOTAGE:
            health[cam] = (False, f"no footage written in {STALE_FOOTAGE}s")
        else:
            health[cam] = (True, f"ok fps={fps} coverage={ratio}")
    return "\n".join(lines) + "\n", health


class Handler(BaseHTTPRequestHandler):
    def _send(self, code, body, ctype="text/plain; charset=utf-8"):
        data = body.encode()
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):  # noqa: N802
        path = self.path.split("?", 1)[0]
        if path == "/metrics":
            body, _ = collect()
            return self._send(200, body, "text/plain; version=0.0.4")
        if path.startswith("/health/"):
            cam = urllib.parse.unquote(path[len("/health/"):])
            _, health = collect()
            if not health:
                return self._send(503, "frigate unreachable\n")
            if cam not in health:
                return self._send(404, f"unknown camera {cam}\n")
            ok, why = health[cam]
            return self._send(200 if ok else 503, why + "\n")
        return self._send(404, "try /metrics or /health/<camera>\n")

    def log_message(self, *a):
        pass


if __name__ == "__main__":
    ThreadingHTTPServer(("0.0.0.0", PORT), Handler).serve_forever()
