# AGENTS.md

Start here if you are a coding agent. People should start at [README.md](README.md).

This repo is the configuration for a two-machine home lab: **ladybird** (`192.168.0.13`, the house
server) and **snibbly** (`192.168.0.19`, the LLM box). It is **public**, and it controls a house
people live in.

## Hard rules

1. **Never commit secrets or location data.** No `.env`, token, push URL, password hash or antenna
   position. Commit an `.env.example` with placeholders and add the file to the table in
   [rebuild.md](docs/rebuild.md#secrets--not-in-this-repo).
2. **Change the repo, not the box.** Branch, PR, merge, deploy. `/opt/stacks` on the server is not a
   git repo, and the next deploy overwrites live edits.
3. **Merging can deploy.** A merge touching `ansible/`, `stacks/`, `snibbly/` or `host/` starts the
   deploy workflow, which waits for the owner's approval. Never merge or approve it yourself.
4. **Leave DNS alone unless that is the task.** The `dns` stack answers for every device in the
   house. Read [dns.md](docs/dns.md) first.
5. **`stacks/hermes/SOUL.md` belongs to the owner.** Propose changes in a PR, never edit it live.

## Where the truth is

If a doc and a config disagree, the config wins. Fix the doc in the same PR.

| Question | Source |
|---|---|
| What runs on ladybird | `stacks/<name>/docker-compose.yml` |
| What deploys and starts automatically | `ansible/roles/stacks/defaults/main.yml` (`monitor`, `frigate`, `home`: `tasks/main.yml`) |
| Which LLMs exist, and what evicts what | `snibbly/etc/llama-swap/config.yaml` |
| Which model Hermes uses | `snibbly/etc/litellm/current_model.py` |
| Cameras and retention | `stacks/frigate/config/config.yml` (seed) |
| Monitors | `stacks/net/kuma-monitors.yml` (intended set) |
| Versions not in a compose file | `VERSIONS.txt` |

## Files that do not deploy the way you expect

- **Frigate's `config.yml` and `AdGuardHome.yaml` are seeds.** The live copies rewrite themselves,
  and a merge does not update them. See [gotchas.md](docs/gotchas.md).
- **`kuma-monitors.yml` does nothing until** `kuma-provision.py` is run
  ([uptime-kuma.md](docs/uptime-kuma.md)).
- **Locally built images need a manual build** after a merge: `dash`, `hermes`, `radiolog`,
  `devbox`, `world`, `imagesmith`.
- **`snibbly/vision/` code is copied to `/opt/vision` by hand.** Only its config deploys
  ([vision.md](docs/vision.md)).

## Which doc to read

Read the one you need, not all of them.

| Task | Read |
|---|---|
| Understand the system | [architecture.md](docs/architecture.md) |
| Avoid a known trap | [gotchas.md](docs/gotchas.md) |
| Health checks, restarts, storage, backups | [operations.md](docs/operations.md) |
| Ansible, CI, deploys | [ansible.md](docs/ansible.md) |
| Upgrade something | [upgrades.md](docs/upgrades.md) |
| Cameras or Frigate | [cameras.md](docs/cameras.md) |
| Second-stage camera analysis | [vision.md](docs/vision.md) |
| Models, GPUs, freezes | [snibbly.md](docs/snibbly.md), then [bench](snibbly/bench/README.md) for results |
| The Hermes agent, its tools and eval | [hermes.md](docs/hermes.md) |
| The 3D world | [world.md](docs/world.md), a hub for the pages in `docs/world/` |
| Alerts, metrics, logs | [uptime-kuma.md](docs/uptime-kuma.md), [monitoring.md](docs/monitoring.md) |
| The network watcher and its daily story | [netwatch.md](docs/netwatch.md) |
| TVs and banners | [tv-fleet.md](docs/tv-fleet.md) |
| Secrets | [vaultwarden.md](docs/vaultwarden.md) |
| Known unfinished work | [known-gaps.md](docs/known-gaps.md) |

Everything else is in the [README's guide table](README.md#the-guides).

## Check your work

CI runs on every PR ([ci.yml](.github/workflows/ci.yml)). Locally, run the part you touched:

```bash
python .github/scripts/validate-yaml.py        # any YAML (needs pyyaml)
python -m pytest snibbly/vision/               # or whichever tested folder you changed
(cd stacks/world && npm test)                  # world spec and server
```

Ansible does not run from Windows; use WSL. CI passing does not prove the live boxes work, so say
which of the two you checked.

## Writing docs

- Lead with what it is and how to use it. Put history and measurements lower down or on their own page.
- Keep each fact in one place and link to it. Avoid counts ("eleven stacks"), which go stale.
- **Diagrams are mermaid**, on the page they explain. Keep them under about 15 boxes, quote labels,
  and don't set colours, so they work in light and dark. The SVGs in `docs/diagrams/` are only for
  the fleet banner and the physical rack and wiring.
- Adding a stack? Update the tree in [architecture.md](docs/architecture.md#where-the-files-live), the
  map in the [atlas](docs/diagrams/README.md#01--inside-ladybird) and the README tables.
