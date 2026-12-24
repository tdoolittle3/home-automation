"""Generates grafana/dashboards/*.json — edit HERE, then run:

    python stacks/monitor/grafana/gen_dashboards.py

Grafana loads the JSON read-only (provisioning/dashboards/files.yml), so git
stays the source of truth. docs/monitoring.md.
"""
import json
import pathlib

OUT = pathlib.Path(__file__).parent / "dashboards"
DS = {"type": "prometheus", "uid": "prometheus"}
LOKI = {"type": "loki", "uid": "loki"}
_pid = [0]


def panel(title, typ, targets, x, y, w, h, defaults=None, options=None,
          description=None, instant=False, ds=DS):
    _pid[0] += 1
    p = {
        "id": _pid[0], "title": title, "type": typ, "datasource": ds,
        "gridPos": {"x": x, "y": y, "w": w, "h": h},
        "targets": [
            {"refId": chr(65 + i), "expr": e, "legendFormat": leg, "datasource": ds,
             **({"instant": True, "format": "table"} if instant and typ == "table" else
                {"instant": True} if instant else {})}
            for i, (e, leg) in enumerate(targets)
        ],
        "fieldConfig": {"defaults": defaults or {}, "overrides": []},
        "options": options or {},
    }
    if description:
        p["description"] = description
    return p


def row(title, y):
    _pid[0] += 1
    return {"id": _pid[0], "type": "row", "title": title, "collapsed": False,
            "gridPos": {"x": 0, "y": y, "w": 24, "h": 1}, "panels": []}


def dash(uid, title, tags, frm, panels, links, variables=None):
    return {"uid": uid, "title": title, "tags": tags, "timezone": "America/Denver",
            "schemaVersion": 39, "refresh": "1m", "time": {"from": frm, "to": "now"},
            "links": links, "panels": panels, "editable": True,
            "templating": {"list": variables or []}}


def loki_var(name, label, query_label, selector):
    """Multi-select dropdown fed by a Loki label's values."""
    return {"name": name, "label": label, "type": "query", "datasource": LOKI,
            "query": {"label": query_label, "stream": selector, "type": 1, "refId": "v"},
            "refresh": 2, "multi": True, "includeAll": True, "allValue": ".+",
            "current": {"text": "All", "value": "$__all"}, "sort": 1}


def textbox(name, label):
    return {"name": name, "label": label, "type": "textbox", "query": "",
            "current": {"text": "", "value": ""}}


LOGS_OPTS = {"showTime": True, "wrapLogMessage": True, "sortOrder": "Descending",
             "enableLogDetails": True, "dedupStrategy": "none"}
BARS = {"unit": "short", "custom": {"drawStyle": "bars", "fillOpacity": 70, "stacking": {"mode": "normal"}}}
LOGS_DASH = {"title": "Logs", "type": "dashboards", "tags": ["logs"], "asDropdown": False}


KUMA = {"title": "Uptime Kuma", "type": "link", "url": "http://192.168.0.13:3001", "targetBlank": True}
FRIGATE = {"title": "Frigate", "type": "link", "url": "http://192.168.0.13:8971", "targetBlank": True}
CAMS = {"title": "Cameras", "type": "dashboards", "tags": ["cameras"], "asDropdown": False}
OVERVIEW = {"title": "Homelab overview", "type": "dashboards", "tags": ["overview"], "asDropdown": False}

PCT = {"unit": "percentunit", "min": 0, "max": 1}
UPDOWN = {
    "mappings": [{"type": "value", "options": {
        "0": {"text": "DOWN", "color": "red"}, "1": {"text": "UP", "color": "green"},
        "2": {"text": "PENDING", "color": "yellow"}, "3": {"text": "MAINT", "color": "blue"}}}],
    "color": {"mode": "thresholds"},
    "thresholds": {"mode": "absolute", "steps": [{"color": "red", "value": None}, {"color": "green", "value": 1}]},
}
TL = {"showValue": "never", "rowHeight": 0.85, "mergeValues": True, "legend": {"showLegend": False}}
TEMP_STEPS = {"mode": "absolute", "steps": [{"color": "green", "value": None},
                                            {"color": "orange", "value": 75}, {"color": "red", "value": 85}]}


def overview():
    _pid[0] = 0
    return dash("homelab-overview", "Homelab overview", ["homelab", "overview"], "now-24h", [
        row("Hosts", 0),
        panel("Up since last reboot", "stat", [("host:uptime_seconds", "{{host}}")], 0, 1, 6, 4,
              defaults={"unit": "s", "decimals": 1},
              options={"colorMode": "none", "textMode": "value_and_name"}),
        panel("Host reachable", "state-timeline", [('up{job="node"}', "{{host}}")], 6, 1, 18, 4,
              defaults=UPDOWN, options=TL,
              description="Red = Prometheus could not reach the host's node-exporter "
                          "(host down, network, or exporter). A reboot shows here and resets the uptime stat."),
        panel("CPU busy", "timeseries",
              [('1 - avg by (host) (rate(node_cpu_seconds_total{mode="idle"}[5m]))', "{{host}}")],
              0, 5, 8, 7, defaults=PCT),
        panel("Memory used", "timeseries",
              [("1 - node_memory_MemAvailable_bytes / node_memory_MemTotal_bytes", "{{host}}")],
              8, 5, 8, 7, defaults=PCT),
        panel("Load (1m) per core", "timeseries",
              [('node_load1 / on(host) count by (host) (node_cpu_seconds_total{mode="idle"})', "{{host}}")],
              16, 5, 8, 7, defaults={"unit": "percentunit"}),
        panel("Disk used", "bargauge",
              [('1 - node_filesystem_avail_bytes{fstype!~"tmpfs|overlay|squashfs|vfat|ramfs"}'
                ' / node_filesystem_size_bytes', "{{host}} {{mountpoint}}")],
              0, 12, 8, 8, instant=True,
              defaults={**PCT, "thresholds": {"mode": "absolute", "steps": [
                  {"color": "green", "value": None}, {"color": "orange", "value": 0.8}, {"color": "red", "value": 0.9}]}},
              options={"displayMode": "gradient", "orientation": "horizontal"}),
        panel("Temperatures", "timeseries",
              [("max by (host, chip) (node_hwmon_temp_celsius)", "{{host}} {{chip}}")],
              8, 12, 8, 8, defaults={"unit": "celsius", "thresholds": TEMP_STEPS}),
        panel("snibbly GPUs", "timeseries",
              [("nvidia_smi_temperature_gpu", "{{name}} °C"),
               ("nvidia_smi_power_draw_watts", "{{name}} W")],
              16, 12, 8, 8, description="GPU0 ran 82–87 °C around past freezes (docs/snibbly.md)."),
        row("Containers", 20),
        panel("Container (re)starts per hour", "timeseries",
              [("container:restarts_1h > 0", "{{host}} {{name}}")], 0, 21, 12, 8,
              defaults={"unit": "short", "custom": {"drawStyle": "bars", "fillOpacity": 60}},
              description="The container started at least once in that hour. Deploy recreates count too."),
        panel("Container uptime (shortest first)", "table",
              [('time() - container_start_time_seconds{name!=""}', "")], 12, 21, 12, 8,
              instant=True, defaults={"unit": "s"},
              options={"sortBy": [{"displayName": "Value", "desc": False}]}),
        panel("Top container memory", "timeseries",
              [('topk(8, container_memory_working_set_bytes{name!=""})', "{{host}} {{name}}")],
              0, 29, 12, 8, defaults={"unit": "bytes"}),
        panel("Top container CPU (cores)", "timeseries",
              [('topk(8, rate(container_cpu_usage_seconds_total{name!=""}[5m]))', "{{host}} {{name}}")],
              12, 29, 12, 8),
        row("Uptime Kuma monitors", 37),
        panel("Kuma monitor history", "state-timeline", [("monitor_status", "{{monitor_name}}")],
              0, 38, 24, 22, defaults=UPDOWN, options=TL,
              description="Every Kuma monitor over time. Empty = the Kuma API key is not set up yet "
                          "(docs/monitoring.md)."),
    ], [KUMA, FRIGATE, CAMS, LOGS_DASH])


def cameras():
    _pid[0] = 0
    cov = {**PCT, "color": {"mode": "thresholds"}, "thresholds": {"mode": "absolute", "steps": [
        {"color": "red", "value": None}, {"color": "orange", "value": 0.5}, {"color": "green", "value": 0.95}]}}
    return dash("cameras", "Cameras", ["homelab", "cameras"], "now-2d", [
        panel("Recording coverage — which cameras have footage when", "state-timeline",
              [("frigate_recording_coverage_ratio", "{{camera}}")], 0, 0, 24, 7,
              defaults=cov, options={**TL, "mergeValues": False},
              description="Share of each 5-minute window covered by recording segments. Green = full, "
                          "orange = partial, red = little or none, blank = exporter/Frigate not answering. "
                          "Builds forward from the day this stack was deployed."),
        panel("Frigate errors per camera (log lines / 5 min)", "timeseries",
              [('sum by (camera) (count_over_time({source="frigate", level=~"ERROR|CRITICAL"} [5m]))',
                "{{camera}}")], 0, 7, 24, 6, ds=LOKI, defaults=BARS,
              description="Same time axis as coverage above: a coverage gap with a bar here is "
                          "Frigate saying why (ffmpeg I/O errors, watchdog restarts)."),
        panel("Frigate log (warnings and errors)", "logs",
              [('{source="frigate", level=~"WARNING|ERROR|CRITICAL"}', "")], 0, 13, 24, 9,
              ds=LOKI, options=LOGS_OPTS,
              description="Zoom the time range onto a gap to read what happened."),
        panel("Frames from camera (fps)", "timeseries", [("frigate_camera_fps", "{{camera}}")],
              0, 22, 12, 8,
              description="Drop to 0 = stream lost. Detection-off cameras (simplicam) read near 0 anyway — "
                          "use coverage for those."),
        panel("Newest footage age", "stat", [("frigate_recording_last_segment_age_seconds", "{{camera}}")],
              12, 22, 12, 4,
              defaults={"unit": "s", "thresholds": {"mode": "absolute", "steps": [
                  {"color": "green", "value": None}, {"color": "orange", "value": 120}, {"color": "red", "value": 600}]}},
              options={"colorMode": "background", "textMode": "value_and_name"}),
        panel("Frigate API up", "state-timeline", [("frigate_up", "API")], 12, 26, 12, 4,
              defaults=UPDOWN, options=TL),
        panel("Skipped frames (fps)", "timeseries", [("frigate_camera_skipped_fps", "{{camera}}")], 0, 30, 8, 7),
        panel("Detection fps", "timeseries", [("frigate_camera_detection_fps", "{{camera}}")], 8, 30, 8, 7),
        panel("Detector inference", "timeseries", [("frigate_detector_inference_ms", "{{detector}}")],
              16, 30, 8, 7, defaults={"unit": "ms"}),
        panel("Frigate uptime (drops = restarts)", "timeseries", [("frigate_uptime_seconds", "uptime")],
              0, 37, 12, 7, defaults={"unit": "s"}),
        panel("Recording disk used", "timeseries",
              [('frigate_storage_used_bytes{mount="/media/frigate/recordings"}'
                ' / frigate_storage_total_bytes{mount="/media/frigate/recordings"}', "used")],
              12, 37, 12, 7, defaults=PCT),
        panel("Camera network (ping) vs stream — Kuma", "state-timeline",
              [('monitor_status{monitor_name=~"Camera.*"}', "{{monitor_name}}")], 0, 44, 24, 6,
              defaults=UPDOWN, options=TL,
              description="Ping up + stream down = camera alive but not delivering video. "
                          "Both down = camera power or network."),
    ], [KUMA, FRIGATE, OVERVIEW, LOGS_DASH])


def logs():
    _pid[0] = 0
    sel = '{host=~"$host", container=~"$container"}'
    err = r'|~ "(?i)\\b(error|fatal|panic|exception|traceback|critical)\\b"'  # LogQL string: \b -> regex word boundary
    return dash("logs", "Logs", ["homelab", "logs"], "now-6h", [
        panel("Error-looking lines per container", "timeseries",
              [(f'sum by (host, container) (count_over_time({{source="docker", host=~"$host"}} {err} [5m]))',
                "{{host}} {{container}}")], 0, 0, 12, 8, ds=LOKI, defaults=BARS,
              description="Lines matching error/fatal/panic/exception/traceback. A spike = look below."),
        panel("Journal warnings and errors per unit", "timeseries",
              [('sum by (host, unit) (count_over_time({source="journal", host=~"$host", '
                'level=~"warning|err|crit|alert|emerg"} [5m]))', "{{host}} {{unit}}")],
              0, 8, 12, 8, ds=LOKI, defaults=BARS,
              description="systemd services, guards, NUT, llama-swap, vision worker, kernel."),
        panel("Kernel messages (warning and worse)", "logs",
              [('{source="journal", unit="kernel", host=~"$host", level=~"warning|err|crit|alert|emerg"}', "")],
              12, 0, 12, 16, ds=LOKI, options=LOGS_OPTS,
              description="GPU/iGPU hangs, OOM kills, disk and USB errors. Read next to a freeze or "
                          "'Host reachable' gap on Homelab overview."),
        panel("Container logs ($container, filter: $search)", "logs",
              [(f'{sel} |~ "(?i)$search"', "")], 0, 16, 24, 14, ds=LOKI, options=LOGS_OPTS),
        panel("Journal ($unit, filter: $search)", "logs",
              [('{source="journal", host=~"$host", unit=~"$unit"} |~ "(?i)$search"', "")],
              0, 30, 24, 12, ds=LOKI, options=LOGS_OPTS),
    ], [KUMA, OVERVIEW, CAMS], [
        loki_var("host", "Host", "host", ""),
        loki_var("container", "Container", "container", '{source="docker", host=~"$host"}'),
        loki_var("unit", "Unit", "unit", '{source="journal", host=~"$host"}'),
        textbox("search", "Search"),
    ])


if __name__ == "__main__":
    OUT.mkdir(exist_ok=True)
    for d in (overview(), cameras(), logs()):
        (OUT / f"{d['uid']}.json").write_bytes((json.dumps(d, indent=1, ensure_ascii=False) + "\n").encode())
        print("wrote", d["uid"])
