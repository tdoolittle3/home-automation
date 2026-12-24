# Known gaps

What is deliberately unfinished, and what it would cost to leave it that way. Honest list — if
something here bites, it bit on purpose.

---

## Backups

- **Immich's off-box copy is in the same house.** Since 2026-11-24 the originals and Immich's own
  nightly database dumps go to snibbly every night ([operations.md](operations.md#backing-it-up)),
  which covers ladybird's disk dying but not fire or theft taking both machines. The photo library
  is the one irreplaceable thing here; an out-of-house copy (cloud bucket, a drive at someone
  else's house) is the next step.
- **n8n's database is not backed up.** Workflows can be re-imported from
  [stacks/n8n/workflows/](../stacks/n8n/workflows/), but the credentials and the encryption key
  exist only in `/opt/stacks/n8n/n8n-data/` — losing it means recreating every credential by hand.
- **Uptime Kuma's configuration is not backed up.** The monitors are defined in
  [stacks/net/kuma-monitors.yml](../stacks/net/kuma-monitors.yml) and applied by
  [kuma-provision.py](../stacks/net/kuma-provision.py), but Kuma 1.x keeps the live set in a
  gitignored SQLite database. A wipe means re-running the script *and* reissuing the guards' push
  tokens, which do not survive. See [uptime-kuma.md](uptime-kuma.md).
- **Vaultwarden's backups all live in the same house.** The off-box leg is wired (nightly
  snapshots rsync to snibbly, see [vaultwarden.md](vaultwarden.md#backups)), which covers a dead
  disk but not fire or theft taking both machines. Cover for that: every Bitwarden client keeps an
  offline encrypted cache, and [vaultwarden.md](vaultwarden.md) recommends periodic encrypted
  exports from the desktop app, stored anywhere — they are ciphertext without the master password.
- **The Kuma push monitors need a file that is not in this repo.** The storage guard beats its push
  monitor only if `/opt/stacks/net/kuma-push-url.txt` exists (same for the UPS guard). Those files
  hold push tokens, so they are gitignored and must be recreated on a rebuild — until then those
  monitors, and their "Host and network" group, show down.

## The devbox can reach the LAN

The coding-agent container ([devbox.md](devbox.md)) has no docker socket, no host mounts and its
own bridge network — but NAT still lets an agent curl anything on `192.168.0.x`, including Home
Assistant and the Frigate API (which have no login). Accepted while tasks are human-driven and
watched through collie; no HA token ever goes into that container. The fix, if agents ever run
more autonomously, is a `DOCKER-USER` iptables chain allowing only snibbly `:8080`, DNS and WAN —
an ansible-managed rule, its own PR. Related: unpushed work in its `/workspace` volume has no
off-box copy, and collie's loopback-only bind means no Kuma monitor can see it (the compose
healthcheck is the coverage).

## Nothing watches ladybird from outside ladybird

Uptime Kuma runs on the machine it is monitoring. It notices a stale guard heartbeat while it is
running; it cannot say anything once the host is gone. This matters more now that the whole house's
DNS lives here.

This is not theoretical. Between 2026-11-07 and 2026-12-18 ladybird went down 16 times without a
clean shutdown, seven of the December ones leaving a crash record in `/var/lib/systemd/pstore/`. On
2026-12-09 it was down from 05:13 to 16:38.

The quick fix only needs a URL: [kuma-watchdog.sh](../stacks/net/kuma-watchdog.sh) already runs every
5 minutes and pings an outside service. Create a check at healthchecks.io and put its ping URL in
`/opt/stacks/net/healthchecks-url.txt`. That file does not exist yet, so today the script does nothing.

The Raspberry Pi 2 is earmarked for the job — installed, cabled, powered, and currently serving only
as the DNS rollback. The watchdog role is still not configured, and the hard part is not the
monitoring but the alert path: it must reach the internet without ladybird forwarding traffic. See
[planned Pi watchdog](diagrams/README.md#planned-pi-watchdog).

## Storage has no hard cap

Frigate has no GB quota — retention is days-only, and its internal `StorageMaintainer` only steps in
at under one hour of free space, which is too late to rely on. The storage guard alerts but
deliberately never deletes. A real cap means a separate filesystem for `/srv/storage`, which belongs
with the Phase 2 drive ([operations.md](operations.md#phase-2--drive-migration)).

Frigate's expected footprint is about 160 GB ([operations.md](operations.md#frigate-retention)).

## Single points of failure

- **One disk.** Root, app state, recordings, photos and the file share all live on the same NVMe.
- **DNS.** Ad filtering for the whole house is one container on one machine — the Pi-hole at
  `192.168.0.14` is the rollback for as long as it stays powered. Before ever retiring it, export
  its allowlist with Teleporter and port it into AdGuard's custom rules: that list is years of
  accumulated "this broke, so I unblocked it" and exists nowhere else.
- **The DHCP reservation for MAC `38:05:25:35:71:69` is mandatory.** If ladybird comes back on a
  different address, the house loses DNS.

## Camera clocks

The DST end rule on both outdoor cameras reads `Day=2` where Sunday would be `0`. The November 2026
changeover has passed with no check recorded here, so verify the camera clocks.

---

## Closed

- ~~UPS monitoring (NUT) not configured~~ — **done 2026-09-08.** The rack's CyberPower CP1000AVRLCDa
  is on USB, NUT and `ups-guard.timer` report to the "UPS power" Kuma monitor, and `upsmon` halts
  the box cleanly at low battery. See [operations.md](operations.md) → UPS and power.
- ~~DNS cutover to AdGuard Home pending~~ — **done 2026-09-20.** The router hands out
  `192.168.0.13`; the Pi-hole is now the rollback, not the resolver.
