# How ladybird is put together

The design decisions behind the running system, and why they are the way they are. For the
picture-book version see the [system atlas](diagrams/README.md); for rebuilding it, see
[rebuild.md](rebuild.md). This guide covers **ladybird** and how the other boxes hang off it;
the LLM box has its own guide ([snibbly.md](snibbly.md)), and the multi-machine picture is in
the [README](../README.md#the-shape-of-it).

---

## The machine

| | |
|---|---|
| Hardware | Minisforum M1 Plus — i5-12600H (12C/16T), Iris Xe 80EU, 16 GB DDR5, 512 GB NVMe, dual 2.5GbE |
| OS | Debian 13 (Trixie), kernel 6.12 — bare metal, no hypervisor |
| Hostname / LAN | `ladybird` · `192.168.0.13` (DHCP, reserved for MAC `38:05:25:35:71:69`) |
| Everything runs as | Docker Compose stacks in `/opt/stacks`, plus a handful of host services |
| Exact versions | image tag + digest in each compose file; host layer + hand-built parts in [VERSIONS.txt](../VERSIONS.txt) |

One disk. `/srv/storage` (recordings, media, photos, file share) and `/opt/stacks` (config and app
state) share the root ext4 filesystem, deliberately: the planned second drive becomes a remount
rather than a reconfiguration.

---

## Two networks, one host

Two *physical* networks, and ladybird is the only thing on both.

```mermaid
flowchart LR
  remote["Remote devices"] -. Tailscale .-> lb
  net(("Internet")) --- router["N600 router<br/>192.168.0.1"]
  subgraph lan["Home LAN — 192.168.0.0/24"]
    router
    snib["snibbly<br/>192.168.0.19, Wi-Fi"]
    heltec["Meshtastic node<br/>192.168.0.16, Wi-Fi"]
    simpli["SimpliCam, indoor<br/>192.168.0.26, Wi-Fi"]
    clients["Phones, TVs, laptops"]
  end
  router --- snib & heltec & simpli & clients
  router ---|enp44s0| lb["ladybird<br/>192.168.0.13<br/>DNS for the whole house"]
  subgraph cam["Camera segment — 10.10.10.0/24, no gateway"]
    sw["PoE switch"]
    drive["Driveway<br/>10.10.10.201"]
    back["Backyard<br/>10.10.10.202"]
    sw --- drive & back
  end
  lb ---|"enp45s0<br/>10.10.10.50"| sw
```

- **Home LAN — `192.168.0.0/24`**, on `enp44s0`. The N600 router connects directly to this NIC.
- **Camera segment — `10.10.10.0/24`**, on `enp45s0`, through patch 5 to port 5 of the PoE switch.

The cameras have **no gateway**, so they cannot reach the internet no matter what their firmware
would like to do. Turning off P2P, UPnP and DDNS in the camera UI is policy; the missing route is
enforcement. The server serves those cameras NTP via chrony and pulls their RTSP streams — nothing
else crosses.

The exception is the indoor **SimpliCam** (`192.168.0.26`), a rooted consumer camera that only has
Wi-Fi. It sits on the home LAN, not the island. Its stream is unauthenticated, and only go2rtc on
ladybird should connect to it.

A **Raspberry Pi 2** sits on the same shelf and used to be the LAN's DNS resolver (Pi-hole at
`192.168.0.14`). Since the AdGuard cutover it is the rollback, not the live resolver, and it is not
managed by this repo. Its intended second job — watching ladybird from outside ladybird — is still
not configured; see [planned Pi watchdog](diagrams/README.md#planned-pi-watchdog).

Remote access is **Tailscale**, as a subnet router advertising `192.168.0.0/24`. Nothing here is
port-forwarded, and Frigate in particular never should be.

---

## DNS is load-bearing

AdGuard Home in the `dns` stack answers DNS for **every device in the house**, handed out by the
router over DHCP. That makes ladybird load-bearing for people who have never heard of it: when this
box is down, nothing in the house resolves, and it does not look like "the server is down" — it
looks like the internet is broken, on every device at once.

Consequences worth internalising:

- Reboots of this box are everyone's reboots. It has a kernel-panic history.
- Do DNS maintenance from a device pinned to a different resolver.
- The DHCP reservation for `192.168.0.13` is now mandatory, not tidy-up.
- The Pi-hole at `192.168.0.14` stays powered as the two-minute rollback.

Read [dns.md](dns.md) before restarting anything in that stack.

---

## Cameras and detection

```mermaid
flowchart LR
  out["Driveway and backyard<br/>main + detect streams"] --> go
  simpli["SimpliCam<br/>one stream"] --> go
  subgraph frigate["Frigate"]
    go["go2rtc"] -->|every camera| rec["Recordings"]
    go -->|outdoor cameras only| det["Object detection<br/>Intel iGPU, OpenVINO"]
  end
  det -->|events| mqtt["Mosquitto"]
  mqtt --> ha["Home Assistant"] --> dash["Dashboard"]
  mqtt -->|events| vision["Vision pipeline<br/>on snibbly"]
  rec -->|clips| vision
```

Object detection runs on the Intel iGPU via OpenVINO (`ssdlite_mobilenet_v2`) at roughly 10 ms per
inference; Frigate decodes with VAAPI. Streams are split by job, because detecting on a 4MP stream
is a waste and recording a 704×480 one is a regret:

| Camera | Detect stream | Record stream |
|---|---|---|
| Driveway (IPC-T54PRO-ZE) | 1280×720 @ 5 fps — its third stream, `subtype=2` | 2688×1520 main |
| Backyard (IPC-T24IR-AS) | 704×480 @ 5 fps | 2688×1520 main |
| SimpliCam (indoor, Wi-Fi) | none — detection is off, it is recorded only | its only stream, 1080p20 H.264 + AAC |

Every camera stream is pulled once through go2rtc; the live view, the dashboard and Frigate's own
detect/record roles all read from there.

Provisioning, white-light control and the Dahua API quirks are in [cameras.md](cameras.md).

Frigate is the real-time stage, not the only stage: a second-stage pipeline on **snibbly** subscribes
to `frigate/events` on Mosquitto, pulls event clips from the Frigate API, and runs deeper detection,
embeddings and recurring-entity clustering on its spare GPU. It covers the two outdoor cameras only. See [vision.md](vision.md).

### Retention

Tiered, so the expensive tier is short and the cheap tier is long:

| Tier | Window | Mode |
|---|---|---|
| Continuous | 1 day | everything |
| Motion | 2 days outdoors, none indoors | motion only |
| Detections | 7 days | motion only |
| Alerts | 10 days | motion only |
| Snapshots | 60 days (person 180, car 90) | JPEG, negligible size |

The live numbers are in [config.yml](../stacks/frigate/config/config.yml); why they are what they are
is in [operations.md](operations.md#frigate-retention). There is no GB quota — retention is
days-only. See [known-gaps.md](known-gaps.md).

---

## Zigbee sensors and the alert tree

```mermaid
flowchart LR
  zig["Doors, garage tilt,<br/>sink leak sensor"] --> ha["Home Assistant<br/>automations"]
  cams["Frigate:<br/>person events"] --> ha
  ha --> cloud["ntfy.sh"] --> phone["Phone"]
  ha --> lan["LAN ntfy :8090"] --> tv["Fire TV banners"]
  guards["Guard timers:<br/>disk, UPS, Frigate"] -->|heartbeat| kuma["Uptime Kuma"]
  svc["Services and hosts"] -->|checks| kuma
  kuma --> cloud
```

A Zigbee coordinator on ladybird's USB, managed by **ZHA inside Home Assistant** (configured through
the UI, so there is little yaml to track). On the network: two door sensors (front door, sun-room
sliding door), a garage-door tilt sensor, and a sink water-leak sensor. The automations in
[stacks/home/homeassistant/automations.yaml](../stacks/home/homeassistant/automations.yaml) turn
them — plus the cameras — into **ntfy push alerts**: doors left open (escalating, urgent overnight),
garage door open (tiered by time of day), water leak, person detected overnight, and an availability
tier (any sensor offline 30 minutes; all four down at once reads as the coordinator being down).
The ntfy topic URL is a secret — it lives in `secrets.yaml` on the server, never in git.

A second, LAN-only path puts the same kind of events on the **Fire TVs**: HA publishes to a
self-hosted ntfy (`stacks/ntfy`, token auth, port 8090) that the Ladybird TV app streams, with
numeric priorities the app turns into banner styles. The TVs themselves are inventoried in one YAML
file and kept provisioned over network ADB by a watchdog timer. See [tv-fleet.md](tv-fleet.md).

## Mesh radio

An ESP32 Meshtastic node (Heltec V4, `192.168.0.16`) on the house Wi‑Fi gateways a private LoRa
channel onto the Mosquitto broker in the `home` stack — decoded JSON in both directions, no
public-mesh uplink. The dashboard subscribes and renders the channel (messages, node roster, a send
box). The node is hardware, not a container; the `mesh/` stack is only a profile-gated CLI wrapper
for administering it. Its runbook is [meshtastic.md](meshtastic.md).

## Voice

The dashboard's mic button records in the browser, posts to the dashboard's `/api/stt`, which
forwards to **whisper.cpp** in the `stt` stack (`:8990`, `small.en` model, CPU). The transcript goes
into the same assistant chat path as typed text — which is served by snibbly's LLM door. Browsers
only allow mic capture on HTTPS, which is why the dashboard also has a `tailscale serve` front at
`https://ladybird.tail0e6756.ts.net`. See [stt.md](stt.md).

## The second machine

**snibbly** (`192.168.0.19`) serves local LLMs to the LAN: LiteLLM on `:8080` is the only chat door
(OpenAI API + key), tracing every conversation to Langfuse (`:3000`) and forwarding to llama-swap,
which starts and stops llama.cpp model backends on demand on the RTX 2070 Super. The GTX 1050 Ti is
carved out for the camera vision pipeline. What crosses between the two:

| From | To | What |
|---|---|---|
| ladybird: dashboard, Hermes, devbox, worldsmith | snibbly LiteLLM `:8080` | LLM requests |
| ladybird: imagesmith | snibbly llama-swap `:9292` | image generation |
| ladybird: dashboard | snibbly llama-swap `:9292` | which models are loaded, and its UI |
| ladybird: Hermes, worldsmith | snibbly vision-mcp `:8097` | camera-archive search, text embeddings |
| snibbly: vision worker | ladybird Mosquitto `:1883`, Frigate `:5000` | events, clips, recordings |
| ladybird: Uptime Kuma, Prometheus | snibbly services and exporters | health checks, metrics |
| snibbly: disk guard | ladybird Uptime Kuma `:3001` | push heartbeat |
| snibbly: Alloy | ladybird Loki `:3100` | logs |
| ladybird: nightly backups | snibbly over ssh | Immich and Vaultwarden copies |

Details: [snibbly.md](snibbly.md), [langfuse.md](langfuse.md), [vision.md](vision.md).

---

## Watching itself

Three layers, arranged so that a failure is noticed by *absence* rather than by someone happening to
look:

1. **Uptime Kuma** (`:3001`) polls every service and hosts the push monitors.
2. **systemd guards** — `disk-guard`, `ups-guard`, `frigate-guard`, `kuma-watchdog` — run on timers,
   publish to MQTT for Home Assistant, and beat a Kuma push monitor while healthy. A dead
   guard therefore alerts by going quiet; `disk-guard` and `ups-guard` also push an active down
   carrying the reason when they find a problem.
3. **NUT** talks to the CyberPower UPS over USB and halts the box cleanly on low battery.

The gap: Kuma runs on the machine it is watching, so it cannot alert after the whole host stops.
That is the Pi's unfinished job.

---

## Where the files live

```
stacks/          -> deploys to /opt/stacks on the server
  dash/          the custom dashboard (image built from the home-dashboard repo)
  devbox/        coding-agent workbench container (docs/devbox.md)
  dns/           AdGuard Home: LAN DNS + ad filtering (AdGuardHome.yaml is the seed config)
  frigate/       docker-compose.yml + config/config.yml
  hermes/        the Hermes agent: prompt, skills, eval scripts (docs/hermes.md)
  home/          Home Assistant + Mosquitto
  imagesmith/    image-generation tool for Hermes, renders on snibbly (docs/hermes.md)
  immich/        Immich photo library
  media/         Jellyfin + the iptv-org EPG grabber (epg/channels.xml is its channel list)
  mesh/          Meshtastic CLI wrapper (profile-gated; the node itself is hardware - docs/meshtastic.md)
  n8n/           workflow automation + workflow definitions
  monitor/       Prometheus + Loki + Grafana + exporters (history and logs; docs/monitoring.md)
  net/           Uptime Kuma, the storage/UPS/Frigate guards, the IPTV playlist builder
                 (kuma-monitors.yml defines the monitor set)
  netwatch/      daily network digest from DNS, LAN and SSH (docs/netwatch.md)
  ntfy/          LAN alert bus for the TVs (docs/tv-fleet.md)
  plant/         the semantic plant, deployed from its own repo (docs/plant.md)
  radiolog/      JSONL logs of mesh, ISM and aircraft traffic (docs/radiolog.md)
  sdr/           RTL-SDR: ADS-B decoding, tar1090 map, adsb.fi/adsb.lol feeding, rtl_433
  stt/           whisper.cpp speech-to-text server for the assistant's mic (docs/stt.md)
  tts/           Kokoro text-to-speech, voice hm_omega (docs/tts.md)
  vaultwarden/   the password vault (docs/vaultwarden.md)
  world/         the 3D world, its renderer and Hermes's build tools (docs/world.md)
host/etc/        -> deploys to /etc on the server
host/snippets/   fragments to append to existing system files
host/scripts/    one-shot host setup scripts (run with sudo on the server)
snibbly/         -> the LLM box's mirror of the same idea (docs/snibbly.md)
  etc/           systemd units + /etc config: llama-swap, litellm, vision, sysctl
  stacks/        its Compose stacks: Langfuse (docs/langfuse.md), metric exporters (docs/monitoring.md)
  vision/        the vision worker + analyzer (docs/vision.md)
  agent-runner/  the two-tier agent runner (docs/snibbly.md)
  bench/         model benchmarks and results
  blackbox/      freeze flight recorder (docs/snibbly.md)
  disk-guard/    disk alert (docs/snibbly.md)
docs/            these guides
  diagrams/      system atlas: stack map, rack and wiring drawings, hardware inventory
  world/         the 3D world in detail (start at world.md)
```

Two configs rewrite themselves on the server — Frigate's `config.yml` and AdGuard's
`AdGuardHome.yaml`. What is tracked here is the seed; pulling live changes back is a manual,
careful job. See [gotchas.md](gotchas.md).
