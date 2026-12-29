# Monitoring history: Prometheus + Grafana

Uptime Kuma answers *is it up right now?* and sends the alerts. This stack keeps the **history**
Kuma can't: host uptime and reboots, CPU/RAM/disk/temperatures, container restarts, Frigate's
per-camera frame rate, and a **recording-coverage timeline** showing which cameras have footage when.

| What | Where |
|---|---|
| Grafana (dashboards; anonymous read-only, admin to edit) | `http://192.168.0.13:3002` |
| Prometheus (queries; LAN, read by the home dashboard) | `http://192.168.0.13:9090` |
| Loki (logs; Grafana is the way in) | `http://192.168.0.13:3100` (push API; snibbly ships here) |
| Frigate exporter (metrics + per-camera health) | `http://192.168.0.13:9101/metrics`, `/health/<camera>` |
| Serve probe (health of `tailscale serve` services) | `http://192.168.0.13:9103/health/<name>` |

```mermaid
flowchart LR
  exp["Host, container, GPU<br/>and Frigate exporters"] --> prom["Prometheus<br/>metrics"]
  kuma["Uptime Kuma"] -->|status| prom
  alloy["Alloy, both machines<br/>container and system logs"] --> loki["Loki<br/>logs"]
  prom --> graf["Grafana :3002"]
  loki --> graf
  kuma -->|alerts| ntfy["ntfy"]
```

Alerts still go one way only: **Kuma → ntfy**. Prometheus has recording rules but no alertmanager.

## Logs: Loki + Alloy

**Alloy** runs on both machines and ships logs to **Loki** on ladybird, which keeps them for 30 days.
Every log line carries a `host` label (`ladybird`/`snibbly`) and a `source` label:

| source | what | other labels |
|---|---|---|
| `docker` | every container's stdout/stderr | `container`, `stack` |
| `journal` | systemd journal: guards, NUT, llama-swap, the vision worker, the kernel | `unit` (`kernel` for kernel messages), `level` |
| `frigate` | Frigate's own logs (ladybird only) | `service` (frigate/go2rtc), `logger`, `level`, `camera` |

Frigate's `docker logs` output is empty: it writes to `/dev/shm/logs` inside the container
(s6). `stacks/frigate` mounts `/var/log/frigate` over that folder so Alloy can read it. s6 rotates
the files, so they stay small.

Queries live in Grafana's **Explore → Loki**, for example `{source="frigate", camera="simplicam", level="ERROR"}`
or `{host="snibbly", unit="kernel"}`.

On first start, Alloy offers each container's whole old history and Loki rejects anything older
than 7 days. The `timestamp too old` errors in `docker logs alloy` are therefore one-time.

## Dashboards (Grafana → Homelab folder)

- **Homelab overview**: how long each host has been up and whether it was reachable, CPU, memory,
  load, disk, hwmon temperatures, snibbly's two GPUs, container restarts per hour, container
  uptime, top CPU/memory containers, and a timeline of **every Kuma monitor**.
- **Cameras**:
  - **Frigate errors per camera** (bars) and the **Frigate log**, directly under the coverage grid on the same
    time axis. A gap with a bar under it is Frigate saying why.
  - **Recording coverage**: one row per camera across time. Each cell is the share of a 5-minute
    window that has recording segments: green is full, orange partial, red little or none.
    Cameras that only record on motion show gaps by design.
  - Frames per second from each camera (a drop to 0 means the stream was lost), and the age of
    the newest footage.
  - Frigate API up/down, skipped frames, detection fps, detector inference time.
  - Frigate uptime (a drop means Frigate restarted), and recording disk use.
  - Kuma **ping vs stream** timeline, to tell a dead camera apart from a camera that answers
    pings but sends no video.

Coverage history starts the day the stack was deployed; Frigate keeps no back-history of
fps. For older footage, Frigate's own History view shows one camera and one day at a time.

- **Logs**:
  - error-looking lines per container, and journal warnings per unit
  - kernel messages (GPU hangs, OOM kills, disk errors)
  - a log browser with **Host / Container / Unit** dropdowns and a free-text **Search** box

## Pieces

`stacks/monitor/` on ladybird (auto-up):

- `prometheus` keeps 90 days of data, capped at 8 GB, in `prometheus-data/`. Scrape targets are
  in `prometheus/prometheus.yml`.
- `grafana` (`:3002`, because `:3000` is taken by media). Its datasource and dashboards are
  provisioned read-only from git.
- `node-exporter` (host network, `192.168.0.13:9100`) and `cadvisor` (compose network only).
- `frigate-exporter`: a stdlib Python script (`frigate-exporter/frigate_exporter.py`) on the
  stock `python:alpine` image. It reads Frigate's `/api/stats` and `/api/<cam>/recordings` on
  every scrape.

- `storage-metrics.timer` (both machines, on the host, every 30 minutes) runs
  [storage_metrics.py](../host/storage-metrics/storage_metrics.py) and leaves the results in
  `/var/lib/node-textfile`, which node-exporter publishes: `homelab_storage_bytes{host,dataset}`
  (size per folder group) and `frigate_recordings_bytes{camera,tier}` (recordings by why they are
  still kept: `full`, `motion` or `event`). The home dashboard's Storage section reads both.
- `loki` (`:3100`, LAN, no auth) stores logs in `loki-data/`. `alloy` (root: it reads the
  docker socket, the journal and `/var/log/frigate`) is configured in `alloy/config.alloy`.

`snibbly/stacks/monitor/` on snibbly, plus `alloy` (`alloy/config.alloy`, pushes to ladybird's Loki): `node-exporter :9100`, `cadvisor :9102`, and
`gpu-exporter :9835`. They bind snibbly's LAN IP, and ufw admits only ladybird (the ansible
`snibbly_stacks` role adds those rules). The GPU exporter mounts the host's `nvidia-smi` and
`libnvidia-ml.so.1`, so it needs no nvidia-container-toolkit. If a driver upgrade moves that
library, fix the mount path.

### Serve probe

Hermes (`:9119`) and Hermes Reports (`:9123`) are reachable only through `tailscale serve`. Since
Tailscale 1.104 its listeners are bound to the `tailscale0` interface on purpose
([tailscale#21737](https://github.com/tailscale/tailscale/issues/21737)), so a bridge container on
ladybird gets "connection refused" while the service is fine. The host and other tailnet devices
are not affected.

`serve-probe` (`serve-probe/serve_probe.py`, stdlib Python, host network) makes the request from
the host's side, through the serve proxy and with the certificate checked. `/health/hermes` and
`/health/hermes-reports` return 200 when the service answered and 503 with the reason when it did
not. An unknown name is also 503. The home dashboard's Services tiles read it.

To add a service, add `name=url` to `TARGETS` in the compose file. Callers can only pick a name
from that list, so the probe does not expose other loopback-only ports to the LAN.

### Kuma "stream" monitors

`Camera <name> stream` (group Cameras) is an HTTP monitor on `:9101/health/<camera>`. It returns
200 only while Frigate has written that camera's footage in the last 10 minutes. For cameras
with detection on, it also requires frames above 0 fps. (`camera_fps` still counts frames when
detection is off: simplicam reads about 5, so `camera_fps=0.0` there is a real stream loss.) Read it together with the existing ping monitor:

| ping | stream | meaning |
|---|---|---|
| up | up | fine |
| up | down | camera alive, no video reaching Frigate (stream/ffmpeg/recording) |
| down | down | camera power or network |

The monitors are defined in `stacks/net/kuma-monitors.yml`; apply them with `kuma-provision.py`
as usual ([uptime-kuma.md](uptime-kuma.md)).

## One-time setup after the first deploy

1. **Grafana admin password**: ansible generates it once into `/opt/stacks/monitor/.env`
   (`GRAFANA_ADMIN_PASSWORD`, mode 0600). Copy it into Vaultwarden. You only need it to edit;
   viewing needs no login.
2. **Kuma history in Grafana**: in Kuma, go to Settings → API Keys → add a key, then on ladybird:
   ```sh
   printf '%s' 'uk1_...' > /opt/stacks/monitor/prometheus/kuma-api-key.txt   # no newline
   docker restart prometheus
   ```
   Until then the `kuma` target shows down in Prometheus and the Kuma panels stay empty.
3. Apply the Kuma monitors (`kuma-provision.py`) to create the three stream monitors.

## Editing

- **Dashboards**: edit `stacks/monitor/grafana/gen_dashboards.py`, run it, and commit both it and
  the JSON. UI edits can't be saved over provisioned dashboards; use "Save as" to experiment.
- **Scrape targets / rules**: `prometheus/prometheus.yml` and `prometheus/rules.yml`. A changed
  file triggers the `restart monitor readers` handler on deploy.

## Checks

```sh
curl -s 192.168.0.13:9090/api/v1/targets | jq -r '.data.activeTargets[] | "\(.health) \(.labels.job) \(.scrapeUrl)"'
curl -s http://192.168.0.13:9101/health/driveway
curl -s http://192.168.0.13:9103/health/hermes
```

## On the home dashboard

The home-dashboard **Monitoring** panel (`type: "monitoring"` in its `config/dashboard.json`) shows a digest:
- each camera's last 24 hours of recording coverage, as hourly cells in the same green/orange/red bands as the Grafana grid
- each host's uptime, CPU, RAM and temperatures, plus snibbly's GPUs
- recent problems: Frigate errors per camera, error-looking log lines per container, and containers that restarted twice or more

Each section links to its Grafana dashboard. The dashboard server reads `PROMETHEUS_BASE_URL` and
`LOKI_BASE_URL` (set in `stacks/dash/docker-compose.yml`) and caches the result for 60 seconds.

"Hottest sensor" leaves out board Super I/O chips (`nct67xx`). On snibbly, nct6791 `temp4` is an
unconnected input that reads 90–106 °C at idle. Grafana's Temperatures panel still shows it.
