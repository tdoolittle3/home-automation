# Operations runbook

Day-to-day commands for `ladybird` (192.168.0.13). Connect with `ssh thomas@192.168.0.13`.

---

## Health check

```bash
docker ps                                    # every container should be Up (healthy)
df -h /srv/storage                           # disk headroom
docker logs --tail 50 frigate                # recent Frigate activity
/opt/stacks/net/disk-guard.sh                # one-line storage summary
sudo intel_gpu_top                           # Video engine active during transcode/decode
```

All three cameras and the detector in one call:

```bash
curl -s http://127.0.0.1:5000/api/stats | python3 -c "
import json,sys
s=json.load(sys.stdin)
for n,c in sorted(s['cameras'].items()):
    print(f\"{n:10} fps={c['camera_fps']} detect={c['detection_fps']}\")
print('inference ms:', s['detectors']['ov']['inference_speed'])"
```

Expect ~5.0 fps per camera and ~10 ms inference (`simplicam` has detection off, so both its numbers read 0). Any other camera at 0.0 fps means the stream is down —
check credentials, then the camera itself.

---

## Storage

The storage guard runs every 10 minutes via `disk-guard.timer` and publishes to MQTT, which
surfaces in Home Assistant as:

- `sensor.ladybird_storage_disk_used` (%)
- `sensor.ladybird_storage_disk_free` (GB)
- `sensor.ladybird_storage_frigate_recordings` (GB)
- `sensor.ladybird_storage_media_library` (GB)
- `sensor.ladybird_storage_immich_library` (GB)
- `sensor.ladybird_storage_nvme_temperature` — read from the kernel's hwmon node, no packages
  needed. Published in °C; HA displays °F because its unit system is US customary.
- `binary_sensor.ladybird_storage_storage_problem` — build notifications on this; the reason is
  exposed as an attribute

Discovery payloads carry `object_id`, so a rebuild reproduces exactly these entity IDs — the
dashboard's `config/dashboard.json` references them by name.

Thresholds live in `/opt/stacks/net/disk-guard.conf` and are re-read every run, so **edits need no
restart**. It **alerts only and never deletes.**

```bash
systemctl status disk-guard.timer
journalctl -u disk-guard.service --since "1 day ago"
du -sh /srv/storage/frigate                  # actual recording footprint
```

### What is kept, and for how long

| Data | Machine | Kept for | Set in |
|---|---|---|---|
| Camera footage | ladybird | see [Frigate retention](#frigate-retention) | `stacks/frigate/config/config.yml` |
| Camera snapshots | ladybird | 60 days (person 180, car 90) | same file |
| Photos (Immich) | ladybird | forever; database dumps: last 14 | Immich |
| Vaultwarden backups | ladybird | 30 days | `KEEP_DAYS` in `vaultwarden-backup.conf` |
| Metrics (Prometheus) | ladybird | 90 days, at most 8 GB | `stacks/monitor/docker-compose.yml` |
| Logs (Loki) | ladybird | 30 days | `stacks/monitor/loki/` |
| Vision event frames / sweep frames | snibbly | 30 / 7 days | `snibbly/etc/vision/config.toml` |
| Vision crops and database | snibbly | **forever** (they feed the entity galleries) | no limit |
| Copies of photos and vault backups | snibbly | **forever** (never pruned, on purpose) | `immich-backup.sh`, `vaultwarden-backup.sh` |
| LLM model files | snibbly | until deleted by hand | no limit |
| Langfuse traces | snibbly | 30 days | `KEEP_DAYS` in `langfuse-trim.service` ([langfuse.md](langfuse.md#gotchas)) |
| Langfuse container logs | snibbly | 150 MB per container | `snibbly/stacks/langfuse/docker-compose.yml` |
| ClickHouse diagnostics | snibbly | 7 days for the few still kept | `snibbly/stacks/langfuse/clickhouse/quiet-logs.xml` |

Current sizes are in Prometheus as `homelab_storage_bytes` and `frigate_recordings_bytes`
([monitoring.md](monitoring.md#pieces)).

To measure the real growth rate — worth doing a few days after any camera is mounted, since a
static bench scene compresses to almost nothing compared to a real one:

```bash
A=$(du -sb /srv/storage/frigate | cut -f1); sleep 300
B=$(du -sb /srv/storage/frigate | cut -f1)
echo "$(( (B-A)*288/1000000 )) MB/day"
```

External watchdog: the guard reports to the Uptime Kuma push monitor "Storage guard" (id 12, 900 s
interval): `status=up` while healthy, and an active `status=down` on a warning or critical whose
message is the reason (e.g. `storage warning: disk 76% >= 75% (free 89.1GB)`), so the phone alert
names the problem. A hung or dead server still alerts by silence. A disk warning clears only below
`WARN_PCT - CLEAR_MARGIN_PCT` (default 2), so usage parked on the threshold does not flap. The
"Host and network" group no longer notifies; groups never do (see `kuma-monitors.yml`). It reads the URL from
`/opt/stacks/net/kuma-push-url.txt` and appends `&status=...&msg=...` to the first line, so the file
must end in `?ping=`. The file is gitignored (it holds the push token); recreate it after a rebuild:

```bash
TOKEN=$(docker exec uptime-kuma sqlite3 /app/data/kuma.db   "select push_token from monitor where name='Storage guard'")
printf 'http://127.0.0.1:3001/api/push/%s?ping=
' "$TOKEN" > /opt/stacks/net/kuma-push-url.txt
chmod 600 /opt/stacks/net/kuma-push-url.txt
curl -fsS "$(head -1 /opt/stacks/net/kuma-push-url.txt)&status=up&msg=test"   # expect {"ok":true}
```

`/opt/stacks/net` is owned by the login user, so this needs no sudo. **Symptom when the file is
missing:** the monitor shows a single manual "up" beat and then stays down, while
`disk-guard.service` exits 0 every 10 minutes and the MQTT state is fresh — the guard is healthy, it
just has nowhere to report. This is exactly what happened 2026-09-05 → 09-06. A second, quieter
failure was found the same day: the script's `msg=` carried a raw space, and curl 8.x rejects the
whole URL as malformed (exit 3) — hidden by the `|| true`. Fixed by using `+` as the separator; if
beats ever stop while the service still exits 0, run the script with `bash -x` and copy the traced
curl line by hand.

---

## UPS and power

The rack UPS (CyberPower CP1000AVRLCDa, as reported by NUT) is cabled to the host over USB. NUT's `usbhid-ups`
driver reads it, `upsmon` shuts the host down cleanly when the battery runs out, and
`ups-guard.timer` runs [ups-guard.sh](../stacks/net/ups-guard.sh) every minute to publish to MQTT
and report to the Uptime Kuma **UPS power** push monitor.

Home Assistant entities (MQTT discovery, device "Ladybird UPS"):

- `sensor.ladybird_ups_battery_charge` (%)
- `sensor.ladybird_ups_battery_runtime` (min)
- `sensor.ladybird_ups_ups_load` (%)
- `sensor.ladybird_ups_input_voltage` (V)
- `binary_sensor.ladybird_ups_power_problem` — the reason is exposed as an attribute

Thresholds live in `/opt/stacks/net/ups-guard.conf` and are re-read every run — **edits need no
restart**.

Alerting is split by severity, and the split is the design: **critical** (on battery, low battery,
failed battery, unreachable UPS) pushes the Kuma monitor down with `status=down`, which is an
immediate ntfy alert — the box survives an outage on battery, so unlike the storage guard it can
report its own emergency. **Warning** (overload, bypass, a battery that will not recover charge or
predicts under 10 minutes of runtime) keeps Kuma up but turns on the HA problem sensor, so a dying
battery is visible without paging. Silence remains the fallback either way: five minutes without a
beat and the monitor goes down, catching a hung timer or a crashed NUT.

### First-time install

NUT and the guard timer are ansible's now ([ansible.md](ansible.md)):

```bash
ansible-playbook ladybird.yml -K -t nut,guards
upsc cyberpower                               # full variable dump; ups.status should be OL
/opt/stacks/net/ups-guard.sh --discovery      # one-time: MQTT discovery so HA creates the sensors
```

The NUT password is machine-local and generated on the box at first install (the playbook's sed
runs only while the `__NUT_MON_PASSWORD__` placeholder is present): `upsd` listens on loopback
only, so nothing else ever needs it — it is not in `.env`, not in ansible's vars, and not worth
managing.

And wire Kuma: create the **UPS power** push monitor (kuma-provision.py or the UI) and put its
push URL — trailing `?ping=` included — into `/opt/stacks/net/kuma-push-url-ups.txt`, mode 600.
Same recovery path as the storage guard if Kuma is ever rebuilt:

```bash
TOKEN=$(docker exec uptime-kuma sqlite3 /app/data/kuma.db   "select push_token from monitor where name='UPS power'")
printf 'http://127.0.0.1:3001/api/push/%s?ping=
' "$TOKEN" > /opt/stacks/net/kuma-push-url-ups.txt
chmod 600 /opt/stacks/net/kuma-push-url-ups.txt
/opt/stacks/net/ups-guard.sh                  # one-line summary; the monitor flips Up in seconds
```

**The UPS power monitor is red.** Three distinct causes, told apart from the host:

```bash
/opt/stacks/net/ups-guard.sh && systemctl status ups-guard.timer
```

The guard's own summary line says which: `on battery` is a real outage in progress, `UPS
unreachable` means NUT or the USB cable (check `lsusb` for `0764:0601` and
`systemctl status nut-server`), and a clean `ok` with the monitor still red is a stale push URL —
same failure mode as the storage guard above.

**Delivery caveat during a real outage:** the alert path is server → LAN → internet → ntfy.sh →
phone. It survives a power cut only as far as the network gear is also on the UPS. If the modem,
router, and switch are not on protected outlets, Kuma still records the event but the push arrives
when power (and the uplink) return.

`upsmon` is configured separately from all alerting: at low battery it runs `shutdown -h now`, so
an exhausted battery produces a clean halt instead of the mid-write power cut this box has already
eaten once. With BIOS "Power on after AC loss" set, the box comes back by itself.

---

## Uptime Kuma

The watchdog at `http://192.168.0.13:3001`. Monitors are defined in
[../stacks/net/kuma-monitors.yml](../stacks/net/kuma-monitors.yml) and applied by hand;
setup and rebuild are in [uptime-kuma.md](uptime-kuma.md).

```bash
docker logs --tail 50 uptime-kuma
cat /opt/stacks/net/kuma-push-url.txt         # empty or stale = the watchdog is off
```

Day-to-day, two failure modes are worth knowing:

**A monitor is red but the service works.** Check the address it is probing. Kuma runs in a bridge
container, so `localhost` means Kuma itself — every monitor must target `192.168.0.13`. The Frigate
UI monitor additionally needs *Ignore TLS/SSL error*, since Frigate self-signs.

**The storage guard monitor is red.** That is the inverted one: the guard beats it **only while
status is ok**, so red means either a real storage problem or that the guard stopped running. Tell
them apart from the host:

```bash
/opt/stacks/net/disk-guard.sh && systemctl status disk-guard.timer
```

A clean exit here with the monitor still red means the push URL is stale — most likely Kuma's
database was recreated, which issues a new token. Copy the current URL off the monitor's page into
`/opt/stacks/net/kuma-push-url.txt`. Nothing logs this failure; the guard POSTs into the void.

**Pausing alerts for planned work.** Pause the affected monitors in the UI before a reboot or a
stack rebuild, rather than muting the ntfy topic on the phone — a muted topic stays muted through
the next real outage.

---

## Dashboard

The custom UI at `http://ladybird/` (`http://192.168.0.13/`, port 80). The application lives at
[github.com/tdoolittle3/home-dashboard](https://github.com/tdoolittle3/home-dashboard); only its
compose file lives here. It is a read-mostly client of Home Assistant's WebSocket API, so it holds
no state of its own — losing it loses nothing.

```bash
curl -s http://127.0.0.1/api/health          # ha.connected, plus the last HA error if any
docker logs --tail 50 home-dashboard
```

`ha.connected: false` with `authFailed: true` means the long-lived access token was revoked or
expired. Issue a new one in HA, update `HA_TOKEN` in `/opt/stacks/dash/.env`, then **force-recreate**
— a plain restart does not reload environment variables:

```bash
cd /opt/stacks/dash && docker compose up -d --force-recreate
```

**Update after changing the app:** push to the `home-dashboard` repo, pull on the server, rebuild —
compose will not rebuild on its own.

```bash
# on the server
git -C ~/src/home-dashboard pull
cd /opt/stacks/dash && docker compose up -d --build
```

If `~/src/home-dashboard` predates the GitHub remote (it began life as a tarball copy), replace it
with a clone once: `rm -rf ~/src/home-dashboard && git clone https://github.com/tdoolittle3/home-dashboard ~/src/home-dashboard`.

**Change which panels appear:** edit `config/dashboard.json` in the `home-dashboard` checkout and
rebuild. The file is validated at startup, so a typo fails loudly in the logs rather than rendering
an empty panel. Its `controls` panels are also the write allowlist — an entity not listed there
cannot be actuated through the dashboard, by design. For quick iteration without rebuilds,
uncomment the bind-mount in `stacks/dash/docker-compose.yml`.

**The Mesh panel** reads the Meshtastic gateway's JSON topics off Mosquitto; its `MESH_*`
environment lives in `stacks/dash/docker-compose.yml`, and the node itself is provisioned per
[meshtastic.md](meshtastic.md). Its state (feed, node roster) lives on the `dash-data` named volume
and survives rebuilds; mesh texts also go to the TVs through the LAN ntfy, which needs
`MESH_NTFY_TOKEN` in `/opt/stacks/dash/.env` (meshtastic.md §3).

---

## Common tasks

**Restart a stack**

```bash
cd /opt/stacks/frigate && docker compose restart
```

**Pick up a changed `.env`** — a plain restart does *not* reload environment variables:

```bash
cd /opt/stacks/frigate && docker compose up -d --force-recreate
```

**Edit Frigate's config** — insert cameras inside the `cameras:` map and **before** the trailing
`version:` key, then validate before restarting:

```bash
python3 -c "import yaml;print(list(yaml.safe_load(open('/opt/stacks/frigate/config/config.yml'))['cameras']))"
```

**Reach a camera's web UI** (from a workstation, not the server):

```bash
ssh -L 8082:10.10.10.201:80 -N thomas@192.168.0.13
# then browse http://localhost:8082
```

**Change a config** — edit it in *this* repo, merge, then deploy with ansible ([ansible.md](ansible.md)).
`/opt/stacks` is no longer its own git repo (retired 2026-10-28): the GitHub repo is the single
source of truth, and drift detection replaced the server-side history:

```bash
ansible-playbook ladybird.yml -K --check --diff   # does the box still match git?
```

A live edit made directly on the server is legitimate in an emergency — but it will show up in the
next check run, and the next converge will overwrite it. Backport anything worth keeping into this
repo (an allowlist copy, never blanket — credential files must not ride along).

---

## Immich

Photo library at `http://192.168.0.13:2283`. Four containers: `immich_server`,
`immich_machine_learning`, `immich_redis`, `immich_postgres`.

```bash
cd /opt/stacks/immich && docker compose ps
docker logs --tail 50 immich_server
curl -s http://127.0.0.1:2283/api/server/ping     # expect {"res":"pong"}
```

### Backing it up

**Automated, nightly, off-box.** Two pieces, in this order:

1. **02:00 — Immich's own Database Backup job** (Administration → Settings → Backup) writes a
   logical dump to `/srv/storage/photos/backups/immich-db-backup-*.sql.gz`, keeping 14. Leave it
   enabled: it is the database half of the backup.
2. **04:15 — [immich-backup.sh](../stacks/net/immich-backup.sh)** (`immich-backup.timer`, root)
   fails unless the newest dump is under 26 h old and a valid gzip, then rsyncs the originals
   (`upload/`, `library/`, `profile/`) and the dumps (`db/`) to snibbly under
   `~thomas/backups/immich/`. Settings: [immich-backup.conf](../stacks/net/immich-backup.conf).
   It beats the **Immich backup** Kuma push monitor only on full success.

The rsync uses `--ignore-existing` and never deletes, the same rule as the Vaultwarden backup: a
photo deleted or damaged on ladybird never propagates, and a compromised ladybird cannot rewrite
the copies. The flip side is that **nothing prunes snibbly** — deleted photos stay there, and the
dumps accumulate at ~40 MB a night (~15 GB a year). Once a year or so, on snibbly:
`find ~/backups/immich/db -name '*.sql.gz' -mtime +90 -delete`.

It reuses root@ladybird's ssh key that the Vaultwarden backup already has authorized on snibbly
([vaultwarden.md](vaultwarden.md#backups) — redo that setup after rebuilding either box). Still
in the same house as ladybird: this covers a dead disk, not fire or theft.

Manual run and check:

```bash
sudo systemctl start immich-backup.service && journalctl -u immich-backup -n 5 --no-pager
ssh thomas@192.168.0.19 'du -sh ~/backups/immich/*; ls -t ~/backups/immich/db | head -2'
```

**Copying the `postgres/` directory is not a valid backup.** Immich's database carries vector
extension state; restore it from a logical dump, not a file copy. Dump the database *first*, then
the library — the other order leaves database rows pointing at files that were not captured yet.

An ad-hoc dump (before an upgrade, say):

```bash
cd /opt/stacks/immich
docker exec -t immich_postgres pg_dump --clean --if-exists --dbname=immich --username=postgres | gzip > /srv/storage/archive/immich-db.sql.gz
```

`library`, `upload`, and `profile` are the originals that matter; `thumbs` and `encoded-video`
are regenerable, so the off-box copy skips them.

To restore from snibbly, copy `~thomas/backups/immich/{upload,library,profile}` back under
`/srv/storage/photos/` (owned root:root, as Immich writes them), copy the newest
`db/immich-db-backup-*.sql.gz` to `/srv/storage/archive/immich-db.sql.gz` (the path the commands
below read), then follow Immich's documented procedure — note the `sed`, which is required, not optional:

```bash
cd /opt/stacks/immich
docker compose down -v && docker compose pull && docker compose create
docker start immich_postgres && sleep 10
SEDFIX="s/SELECT pg_catalog.set_config('search_path', '', false);/SELECT pg_catalog.set_config('search_path', 'public, pg_catalog', true);/g"
gunzip --stdout /srv/storage/archive/immich-db.sql.gz | sed "$SEDFIX" | docker exec -i immich_postgres psql --dbname=immich --username=postgres --single-transaction --set ON_ERROR_STOP=on
docker compose up -d
```

### Upgrading

The server and machine-learning images are pinned to an exact release (tag + digest) in
`docker-compose.yml`, deliberately — Immich ships breaking changes between minor versions and
the database image is version-matched to the server. Renovate opens the PR (both images, one
group); the database dump comes first, **before you merge it**. General flow:
[upgrades.md](upgrades.md).

1. Dump the database (above).
2. Read the release notes for every version between the current pin and the target.
3. Diff the upstream compose against ours — the `database` and `redis` image digests move, and
   Renovate deliberately leaves those two alone (they follow upstream, not their own tags):
   `curl -sL https://github.com/immich-app/immich/releases/latest/download/docker-compose.yml`
   Push any database/redis change onto the Renovate branch so it lands in the same merge.
4. Merge → approve the deploy → converge's `compose up -d` pulls and recreates; watch
   `docker logs -f immich_server` for the migration to complete.

### Machine learning runs on CPU, on purpose

`immich-machine-learning` uses the CPU build. The OpenVINO build would share the iGPU with
Frigate's object detector, and Immich's initial import is a long saturating batch — Frigate is the
workload that must not stall. To switch it later, once the library has finished importing:

```bash
# in docker-compose.yml, on immich-machine-learning:
#   image: ghcr.io/immich-app/immich-machine-learning:<version>-openvino
#   device_cgroup_rules: ['c 189:* rmw']
#   devices: [/dev/dri:/dev/dri]
#   volumes: [model-cache:/cache, /dev/bus/usb:/dev/bus/usb]
```

Watch `sudo intel_gpu_top` and Frigate's inference speed afterwards. If Frigate's ~10 ms
inference degrades, revert — the photo library can wait, the cameras cannot.

---

## Renaming a camera

More than a config edit — four places hold the old name:

1. `config.yml` — rename the key under `cameras:`
2. Recordings — `/srv/storage/frigate/recordings/*/*/<oldname>/` becomes orphaned. Frigate no
   longer knows that camera exists, so it will **not** expire them. Delete manually (as root —
   the container writes as root).
3. MQTT — retained `frigate/<oldname>/*` topics linger. Clear each with an empty retained publish:
   `docker exec mosquitto mosquitto_pub -h localhost -t '<topic>' -r -n`
4. Home Assistant — restart it so the Frigate integration drops stale entities and creates new ones.

Cheapest immediately after adding a camera, before recordings accumulate.

---

## Verifying camera isolation

The cameras must never reach the internet. Confirm from the server:

```bash
sudo tcpdump -i enp45s0 -n "ip and not host 10.10.10.50"
```

Expect near silence. Failed ARP for the nonexistent gateway is normal and healthy. Any successful
outbound flow means something is misconfigured — check that the camera's gateway is still
`10.10.10.1` (an address that deliberately does not exist).

---

## Remote access

Tailscale, with the server as a subnet router for `192.168.0.0/24`:

```bash
tailscale status
tailscale ip -4
```

Every service is reachable at its normal `192.168.0.13` address from any tailnet device once the
subnet route is approved in the admin console. **Never port-forward Frigate** — the API on 5000 is
unauthenticated.

---

## After a crash

If the box is unreachable but powered, assume a kernel panic. Power-cycle it, then, once it is back:

```bash
journalctl --list-boots                          # the previous boot is -1
journalctl -k -b -1 -n 100 --no-pager            # last kernel lines before the freeze
ls /var/lib/systemd/pstore/                      # one <epoch> dir per panic, moved from EFI at boot
sudo cat /var/lib/systemd/pstore/*/001/dmesg.txt # the panic text; parts are stored newest-first
sudo ras-mc-ctl --errors                         # decoded machine checks (rasdaemon; lives in /usr/sbin)
```

`thomas` is in `systemd-journal` and `adm`, so `journalctl -k -b -1` needs no sudo; the pstore
copies are root-only. Uptime Kuma's own database gives the freeze time to the second:

```bash
docker exec uptime-kuma sqlite3 /app/data/kuma.db   "select m.name, max(h.time) from heartbeat h join monitor m on m.id=h.monitor_id group by m.name"
```

Times in that DB are UTC. Frigate's nginx log (`docker logs frigate`) is in local time.

Since 2026-09-06 the host reboots itself 10 s after a panic (`kernel.panic=10`) and runs with
`pcie_aspm=off`; `rasdaemon` records any future machine check. If a panic recurs, the first question is
whether `journalctl -k -b -1` again shows an `igc ... NETDEV WATCHDOG` on `enp45s0` just before it.

---

## Backups

Worth capturing periodically, none of it in git:

| What | Where |
|---|---|
| Stack configs | this repo — the live `/opt/stacks` is reproducible via [ansible.md](ansible.md) |
| HA configuration + state | `/opt/stacks/home/homeassistant/` including `.storage/` |
| Frigate event database | `/opt/stacks/frigate/config/*.db` |
| Immich database + library | **automated** — Immich's nightly dump + `immich-backup.timer` to snibbly; see the Immich section above |
| Camera credentials | `.env` here, `/opt/stacks/frigate/.env`, `.camcreds` |
| Immich database password | `/opt/stacks/immich/.env` |
| n8n database + encryption key | `/opt/stacks/n8n/n8n-data/` — SQLite holds every credential; the workflow JSON alone does not restore them |
| Uptime Kuma | *not* backed up — `net/uptime-kuma/` is recreated from [uptime-kuma.md](uptime-kuma.md) |
| Vaultwarden vault | **automated** — `vaultwarden-backup.timer` snapshots nightly to `/srv/storage/backups/vaultwarden/`, optional off-box rsync; see [vaultwarden.md](vaultwarden.md) |

Recordings in `/srv/storage/frigate` are intentionally *not* backed up — they age out by design.
### Frigate retention

Three cameras write about **120 GB of full footage a day** (driveway 64, backyard 37, simplicam 19,
measured 2026-11-27), and that tier is nearly all of the disk Frigate uses.

| Tier | How long |
|---|---|
| Full footage | 1 day (`record.continuous.days`) |
| Motion-only | 2 days for driveway and backyard, none for simplicam (`record.motion.days`) |
| Alerts / detections | 10 / 7 days |

Expected footprint is about 150 GB. Twenty-four hours of full footage is the stated need, so
recordings are not copied anywhere else.

* **The motion tier is not reliably small.** Wind, snow and shifting light make nearly every
  segment count as motion. At 5 days it reached about 150 GB and tripped the storage guard on
  2026-12-24, which is why it is 2 days now.
* **Do not take `continuous.days` below 1**: the vision sweep on snibbly reads these recordings.
* **An hourly archive of full footage to snibbly was tried and removed (2026-11-27).** snibbly is on
  Wi-Fi; the link carried about 30 Mbps in total, shared with the vision sweep, and the copy ran at
  8-20 Mbps against the 11 Mbps the footage is produced at. Do not retry it without a cable to
  snibbly's wired port.
* The biggest remaining lever is the driveway camera's bitrate (about 6 Mbps, over half the total).

---

## Phase 2 — drive migration

When the larger NVMe arrives, the Stage 3 layout makes this a remount rather than a
reconfiguration; no container paths change.

```bash
lsblk                                        # identify the new disk
sudo mkfs.ext4 /dev/nvme1n1
sudo mkdir /mnt/new && sudo mount /dev/nvme1n1 /mnt/new
cd /opt/stacks && docker compose -f frigate/docker-compose.yml down
sudo rsync -aHAX --info=progress2 /srv/storage/ /mnt/new/
sudo blkid /dev/nvme1n1                      # add UUID to /etc/fstab at /srv/storage
sudo umount /mnt/new
sudo mv /srv/storage /srv/storage.old && sudo mkdir /srv/storage && sudo mount -a
docker compose -f frigate/docker-compose.yml up -d
```

Verify recordings appear, then remove `/srv/storage.old`.

This is also the right moment to give `/srv/storage/frigate` its **own filesystem** — the only way
to get a genuine hard cap, since Frigate has no GB quota and a growing media library can otherwise
starve recordings.
