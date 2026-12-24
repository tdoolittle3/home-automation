# Upgrades

How every layer of both machines gets upgraded: what triggers it, what to do before merging, how
to check it, and how to roll it back. The short version: **container images upgrade through
Renovate PRs and the normal deploy; OS security fixes install every night; the rest of the OS, and
every reboot, waits for a monthly patch window.**

---

## Where versions live

| Layer | Pinned in | Who proposes a bump |
|---|---|---|
| Every registry image (both hosts) | its `docker-compose.yml`, as `tag@sha256:digest` | Renovate, first of the month |
| Hand-installed snibbly parts (llama-swap, litellm, langfuse SDK, vision venv) | [VERSIONS.txt](../VERSIONS.txt) | Renovate (regex manager) — the PR is a reminder + record, merging installs nothing |
| Locally built images (hermes-agent, home-dashboard) | the source ref in [VERSIONS.txt](../VERSIONS.txt) | you (hermes: Renovate once the ref is a release tag) |
| radiolog, mesh-cli, devbox | their source in this repo | normal PRs |
| OS, kernel, Docker, Tailscale, NVIDIA | the hosts' apt state, recorded in [VERSIONS.txt](../VERSIONS.txt) | unattended-upgrades (nightly) + the monthly patch window |

The digest is what is actually pulled; the tag is there so humans and Renovate can read the
version. A rebuild therefore gets exactly what was running, not whatever `latest` means that day.

## The container upgrade flow

1. **Renovate opens PRs** on the 1st of the month (security fixes can come any time). The
   "Dependency Dashboard" issue (repo Issues tab) lists everything pending, and lets you
   request a PR early. Immich (server + ML) and Langfuse (web + worker) come as one
   PR each; all digest-only refreshes (the `main`/`master`/`latest` images, upstream rebuilds of a
   pinned tag) come as one monthly PR.
2. **Read the PR's notes.** Risky services carry a "Before merging" note — do that step first
   (table below). Read the upstream release notes for anything flagged `major`.
3. **Merge → approve the deploy.** Converge's `docker compose up -d` sees the new image string,
   pulls, and recreates that one service.
4. **Stacks outside `stacks_auto_up`** (`dns`, `sdr`, `hermes`) only get the new compose file —
   run `docker compose up -d` in `/opt/stacks/<stack>` yourself. The PR says so.
5. **Rollback** for anything without a data migration: revert the PR, approve the deploy — the
   old digest comes back. For the services marked *one-way* below, the revert alone is not enough;
   restore the backup taken in step 2.

Deliberately blocked in [renovate.json](../renovate.json): Uptime Kuma 2.x (needs
`kuma-provision.py` ported off the 1.x API — a project, not a merge), Postgres/Redis/ClickHouse
majors (dump + restore, not a tag bump), langfuse SDK 5.x (capture fails open), Immich's database
and redis images (they follow upstream's compose file), and the locally built images.

## Per-service notes

| Service | Before merging | After | One-way? |
|---|---|---|---|
| **Immich** | dump the database; diff upstream's compose for database/redis digest moves — [operations.md → Upgrading](operations.md#upgrading) | `docker logs -f immich_server` until migrations finish | **yes** — restore the dump |
| **Frigate** | `sudo tar czf ~/frigate-config-$(date +%F).tgz -C /opt/stacks/frigate config`; read the release notes for config changes | cameras + detections in the UI; then copy the (possibly migrated) live `config.yml` back into [the repo seed](../stacks/frigate/config/config.yml) by PR, or a rebuild gets an outdated seed | **yes** — config + db rewrite themselves |
| **Home Assistant** | Settings → System → Backups → create; check HACS Frigate + Dahua support the release | integrations page shows no errors; automations still fire | **yes** — restore the backup |
| **AdGuard (dns)** | read [dns.md](dns.md); pick a quiet hour | `docker compose up -d` in `/opt/stacks/dns`, then `nslookup doubleclick.net 192.168.0.13` → `0.0.0.0` | no |
| **Vaultwarden** | nothing — the nightly snapshot is the backup | log in from a client | **yes** — restore a snapshot ([vaultwarden.md](vaultwarden.md)) |
| **n8n** | copy `/opt/stacks/n8n/n8n-data/` | UI loads | **yes** — DB migrations; it runs no workflows, consider retiring it instead |
| **Uptime Kuma** | 1.x patches only (2.x blocked) | all monitors green | no |
| **Langfuse** | for big jumps, read the v3 changelog for migration notes | traces still arriving from litellm | **yes** — ClickHouse/Postgres migrations |
| everything else | — | container healthy, its Kuma monitor green | no |

## Hand-built components (snibbly + hermes)

Renovate's PRs against [VERSIONS.txt](../VERSIONS.txt) are the trigger; install first, then merge
the PR so the record matches the box.

- **llama.cpp** — side-directory build and atomic swap: [snibbly.md](snibbly.md) "Upgrading".
  CUDA must stay on 12.x with `CMAKE_CUDA_ARCHITECTURES="61;75"`: the GTX 1050 Ti is Pascal
  (sm_61), which CUDA 13 no longer targets.
- **llama-swap** — download the release binary next to the old one, swap
  `/opt/llama-swap/llama-swap`, `sudo systemctl restart llama-swap`, check `/running` on `:9292`.
- **litellm / langfuse SDK** — `sudo /opt/litellm/venv/bin/pip install 'litellm[proxy]==<v>' 'langfuse==<v>'`,
  restart `litellm`, then check `journalctl -u litellm` for Langfuse errors — capture fails open
  ([langfuse.md](langfuse.md)). Rollback = reinstall the old versions.
- **vision venv** — `uv pip install --python /opt/vision/venv/bin/python '<pkg>==<v>'`, restart
  the `vision-*` units, run the pytest suite ([vision.md](vision.md)).
- **hermes-agent** — check out the new ref in `~/src/hermes-agent`, `docker build -t hermes-agent:latest .`,
  `docker compose up -d` in `/opt/stacks/hermes`, then run the eval ([hermes.md](hermes.md)).
  Rollback = rebuild the previous ref. Its config schema has changed between versions before —
  read the changelog.
- **home-dashboard** — [operations.md → Dashboard](operations.md#dashboard); record the commit
  you built in VERSIONS.txt.

## OS updates: the schedule

| When (Mountain Time) | Host | What happens | Interrupts |
|---|---|---|---|
| nightly, 06:00–07:00 | ladybird | unattended-upgrades: Debian and security updates | nothing; never reboots |
| nightly, 23:00–00:00 (an hour later in summer) | snibbly | unattended-upgrades: security updates, NVIDIA excluded | services using an upgraded library restart ([gotchas](gotchas.md#host-and-hardware)); never reboots |
| first Saturday from the 2nd, 08:30 | snibbly | patch window: everything else, then a reboot if needed | LLMs and vision, a few minutes |
| the Sunday after, 08:30 | ladybird | patch window: also Docker and Tailscale, then a reboot if needed | **house DNS**, Home Assistant, cameras, a few minutes |
| hourly | both | `os-updates check` reports to Uptime Kuma | nothing |

**Both windows start by themselves, including the reboot** (owner's decision, 2026-12-24).
`os_updates_auto_window` in [ladybird.yml](../ansible/ladybird.yml) and
[snibbly.yml](../ansible/snibbly.yml) turns the timer on or off per host.

**Advance notice:** each host publishes its next window over MQTT as
`sensor.snibbly_next_os_update` and `sensor.ladybird_next_os_update`. The Home Assistant automation
"OS update in one hour" sends the phone a ping from it, and the home dashboard can read the same
sensors for its banner.

**To skip one window:** `sudo systemctl stop os-updates-window.timer`, then `start` it again after
the date. A reboot or a deploy also starts it again.

08:30 is after every nightly job (Immich's dump 02:00, the Hermes eval 03:15 to 05:25 at the latest,
the Vaultwarden and Immich backups 03:30 and 04:15, the stock report by 07:00), and someone is awake
to press a power button. The script refuses to start between 22:30 and 07:00, or while the other
host is down.

### Running a window by hand

Not on the same day for both hosts, so the two are never down together:

```bash
sudo os-updates window --dry-run                    # what would block it, how many packages
sudo systemctl start --no-block os-updates-window   # survives the SSH session dropping
journalctl -fu os-updates-window
```

[os_updates.py](../ansible/roles/os_updates/files/os_updates.py) then:

1. Records which services and containers are running.
2. Runs `apt-get --with-new-pkgs upgrade`. This never removes a package and keeps your edited config
   files. Held packages stay put.
3. On snibbly, checks that the NVIDIA module was built for the new kernel. If not, it stops there
   and does not reboot, so the GPUs keep working on the old kernel.
4. Reboots, if a package asked for it or a newer kernel is installed.
5. Ten minutes after boot, checks that the new kernel is running, that every recorded service and
   container is back, and that both GPUs answer. Only then does the window count as done.

Afterwards, by hand: a completion through `:8080` for snibbly, the camera live views for ladybird,
and the host lines in [VERSIONS.txt](../VERSIONS.txt).

### What reaches the phone

The **Snibbly OS updates** and **Ladybird OS updates** Kuma monitors go red, with the reason, when:

- the last completed window was more than 35 days ago (the message includes the package count and
  whether a reboot is pending)
- a window failed, was skipped, or something did not come back after it
- nightly updates have not completed for 3 days, or dpkg is left half-configured
- a GPU is missing, the driver is no longer held, or the newest kernel has no NVIDIA module
- the check itself goes silent for about two hours

A successful window sends nothing. If snibbly does not come back, its ping monitor alerts within
about five minutes. **If ladybird does not come back, nothing alerts**, because Kuma runs on it.
Its window is automatic, so close that gap
([known-gaps.md](known-gaps.md#nothing-watches-ladybird-from-outside-ladybird)).

### When an update breaks something

- **"not back after the patch window"**: the message names it. Fix it, and the next hourly check
  closes the window. If it was retired on purpose: `sudo os-updates check --accept`.
- **"no NVIDIA module for …, do not reboot"**: run `dkms status` and read the build log in
  `/var/lib/dkms/nvidia/`. Usually the answer is to wait for a driver point release.
- **The new kernel misbehaves but SSH works**: boot the previous one, once, without a keyboard.
  On ladybird the menu is called "Advanced options for Debian GNU/Linux".

  ```bash
  sudo grep -E "menuentry '" /boot/grub/grub.cfg | cut -d"'" -f2     # exact titles
  sudo grub-reboot "Advanced options for Ubuntu>Ubuntu, with Linux 7.0.0-48-generic"
  sudo reboot
  ```

  To stay on it, set `GRUB_DEFAULT` in `/etc/default/grub` to that same title and run
  `sudo update-grub`.
- **The host does not come back**: someone has to be there. Power-cycle, and pick the previous kernel
  under "Advanced options" in GRUB. snibbly hides the menu, so press Esc during boot. While ladybird
  is down the house has no DNS; the Pi-hole at `192.168.0.14` is the rollback ([dns.md](dns.md)).
- **One package is bad**: `/var/log/apt/history.log` has the old version. Then
  `sudo apt install <package>=<old version>` and `sudo apt-mark hold <package>`.

### The NVIDIA driver

**It is held on purpose.** The 580 branch is the last one that supports Pascal, so the GTX 1050 Ti
keeps snibbly on 580.x for good. `nvidia-driver-580` is the only package marked held. The other
NVIDIA packages stay put with it because their versions must match, and the nightly policy skips
them by name as well.

580 point releases can carry security fixes and are not automatic. Take them deliberately, after a
window has proven the kernel, so a failure has one possible cause:

```bash
sudo apt-mark unhold nvidia-driver-580
sudo apt install nvidia-driver-580
sudo apt-mark hold nvidia-driver-580
dkms status && sudo reboot
nvidia-smi                                   # both cards, driver 580.x
```

Do not move to a newer branch while the 1050 Ti is in the box.

### Setting up the alerts

Once per host, after the first deploy and after any Kuma rebuild. Run `kuma-provision.py --apply`
([uptime-kuma.md](uptime-kuma.md)). It prints a push URL for each of the two monitors. On each host:

```bash
printf '%s\n' '<that push URL>' | sudo tee /etc/os-updates/kuma-push-url.txt >/dev/null
sudo chmod 600 /etc/os-updates/kuma-push-url.txt
sudo systemctl start os-updates-check
```

Both monitors start red with "no patch window recorded yet". They turn green after the first window.

**OS release upgrades** are not on the horizon: Debian 13 (ladybird) has security support into
2028 and LTS beyond; Ubuntu 26.04 LTS (snibbly) is supported into 2031.

## One-time setup

Install the **Renovate** GitHub App (Mend, free) on `tdoolittle3/home-automation` only. Because
[renovate.json](../renovate.json) already exists, it skips the onboarding PR and opens the
Dependency Dashboard issue, then the first batch of PRs on the next schedule window. Renovate PRs
go through the same CI and branch protection as any other PR; nothing auto-merges.
