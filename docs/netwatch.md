# netwatch: the story of the network's day

Every morning Hermes sends one Telegram message about what the house network did in the last 24
hours. An ordinary day gets two or three sentences. A day with something odd in it gets more.

```mermaid
flowchart LR
  dns["AdGuard<br/>query log"] --> nw["netwatch<br/>counts, compares,<br/>finds"]
  lan["Who answers<br/>on the LAN"] --> nw
  ssh["SSH logins<br/>(Loki)"] --> nw
  nw --> dj["digest.json"] --> job["network_story.py<br/>Hermes cron"]
  job <-->|"one call, no tools"| llm["Local model<br/>on snibbly"]
  job --> tg["Telegram"]
```

**Rules find, the model tells.** `netwatch` decides what is unusual with fixed rules, and that sets
how long the story may be. The model only writes it up.

## What it reports

| Level | Finding |
|---|---|
| 🔴 important | the router's hardware address changed (a new router, or a device posing as it) |
| 🔴 important | an SSH login with a new key, without a key, or from a new LAN address |
| 🔴 important | 10 or more refused SSH logins from one address |
| 🔴 important | very many long random names under one domain (data smuggled out through DNS) |
| 🔴 important | a domain AdGuard knows as malware. **Only if Browsing Security is on in AdGuard**; the seed config has it off |
| 🟡 notable | a device never seen before |
| 🟡 notable | a steady device contacting a domain nobody in the house has used before |
| 🟡 notable | a steady device that went silent, far more lookups than its record, or a burst of names that don't exist |

"Steady" means always on and almost never asking for anything new, like a TV or a server. The exact limits are the
constants at the top of [netwatch.py](../stacks/netwatch/app/netwatch.py). Replayed over three weeks of
December 2026, the DNS rules flagged 5 days out of 21.

## What it can't see

- **Traffic itself.** ladybird sees DNS, its own connections and who is on the LAN. Not downloads, not
  inbound attempts (the router drops those), not traffic between other devices.
- **Devices that skip our DNS**, for example with a hardcoded resolver. The story lists devices that are online
  but never asked AdGuard anything. A device that skips it only sometimes is not noticed.
- **Someone passively listening** on Wi-Fi. Nothing can detect that.

## Privacy

- Collecting, comparing and writing all happen on ladybird and snibbly. **The finished message goes through
  Telegram**, like the other Hermes messages.
- Domains are only spelled out for steady devices. For phones and computers it gives counts, because their
  domains are someone's browsing. The exceptions are malware and smuggling findings.
- Domain names are chosen by strangers and could contain instructions. So odd characters are replaced, the model gets
  no tools, and a story that names a domain or number not in the facts is dropped for a plain list.
- `data/netwatch.db` holds 60 days of hourly DNS counts per device. It stays on ladybird and is gitignored.

## Give devices names

A story about "unnamed device 192.168.0.53" is a dull one. On ladybird, create `/opt/stacks/netwatch/data/names.json`:

```json
{
  "192.168.0.50": "the living room TV",
  "aa:bb:cc:dd:ee:ff": "the kitchen tablet"
}
```

Hardware addresses are better than IPs, which can move. No restart needed. Keep this file out of git; the
[tracked defaults](../stacks/netwatch/app/names.json) only name machines already in these docs.

## Set it up

The deploy starts the `netwatch` container. Its first start reads all of AdGuard's history (about a minute),
so it knows what is normal right away. New devices are reported after two days of learning.

The Hermes side is done once by hand. Repeat the `cp` when a script changes:

```bash
cd /opt/stacks/hermes && docker compose up -d gateway    # picks up the /opt/netwatch mount; restarts the agent
cp scripts/network_story.py scripts/morning_briefing.py scripts/hermes_eval.py data/scripts/
docker exec -u 1000 hermes python3 /opt/data/scripts/network_story.py    # prints it, sends nothing
docker exec -u 1000 hermes hermes cron create "20 7 * * *" --script network_story.py \
  --no-agent --name network-story --deliver telegram --catch-up off --timezone America/Denver
```

## When something looks wrong

- **See the facts the model was given:** `docker exec -u 1000 hermes python3 /opt/data/scripts/network_story.py --facts`
- **The message is a plain list:** the model didn't answer or made something up. The reason is on stderr.
- **"netwatch stopped updating":** `docker logs netwatch`. It prints one line per source that failed.
- **Start over:** stop the container, delete `data/netwatch.db`, start it. It relearns from AdGuard's history, but
  forgets which devices it has seen.
