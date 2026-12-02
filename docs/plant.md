# plant — semantic plant

Type text and a 3D plant grows from the **embeddings** of what you write:
related thoughts extend and thicken the same limbs, new topics sprout, and
hovering any part shows the sentence that grew it and which signals shaped it.

- **App + design:** [github.com/tdoolittle3/semantic-plant](https://github.com/tdoolittle3/semantic-plant)
  (README, DESIGN.md). This repo only deploys it.
- **Open:** `http://192.168.0.13:8774` (LAN) or `http://ladybird.tail0e6756.ts.net:8774` (tailnet).
  `/?plant=<name>` = one pot per name; profile picker top right.
- **Data:** `/opt/stacks/plant/data/plants/<name>.jsonl` (+ `.meta.json`) — text, growth links,
  signals and embeddings per chunk. Runtime state: converge creates the dir, never touches its contents.
  Deleting a pot = delete its two files.
- **Health:** `GET /api/health` → `{"ready":true,...}` once the model is loaded (~2 s). Kuma monitor "Plant".

## Deploy / update

The app repo's CI publishes `ghcr.io/tdoolittle3/semantic-plant` on every merge to its `main`.
`stacks/plant/docker-compose.yml` pins the image by digest; Renovate opens a bump PR
(any time, not the monthly window), and merging it rolls out through the gated deploy
(`plant` is in `stacks_auto_up`). By hand on the box:

```sh
cd /opt/stacks/plant && docker compose pull && docker compose up -d
```

No secrets, no snibbly dependency (the embedding model is baked into the image).
