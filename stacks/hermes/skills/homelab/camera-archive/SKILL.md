---
name: camera-archive
description: Answer questions about what or who the security cameras saw — people, vehicles (garbage truck, delivery van, mail truck, school bus), animals, by day or description — using the mcp__vision__* tools, which hold the full detection archive. Home Assistant's frigate sensors are the wrong source for these questions, and so is this archive for aircraft (planes come from the radio-logs skill, not the cameras).
version: 1.4.1
author: homelab
license: MIT
platforms: [linux]
metadata:
  hermes:
    tags: [cameras, security, frigate, vision, driveway, backyard, garbage truck, homelab]
    category: homelab
---

# Camera archive (vision search)

## Two systems, one archive: who does what

- **Frigate** (on ladybird) watches the camera streams live. It decides in real
  time that "something is moving" and fires an event. It drives the live
  alerts and Home Assistant's frigate sensors. It's fast, but it only ever
  looks at the low-res detect stream and it misses things.
- **The vision worker** (on snibbly) is the **primary source for questions about
  what happened**. It pulls the full-resolution footage for every Frigate
  event and also runs its own **sweep** over the continuous recordings, which
  catches what Frigate missed. It re-detects, recognizes kinds of vehicles
  (garbage truck, delivery van, mail truck, school bus), clusters recurring
  individuals, and **writes a one-to-two-sentence description of every event**
  ("A person in a red top is walking several black dogs on leashes down the
  driveway"). The `mcp__vision__*` tools query it.

So: answer from `mcp__vision__*`. Frigate's events are *inputs* to it — results
with `source: frigate` started as a Frigate event, `source: sweep` are finds
Frigate never flagged. Both are real. Never use HA's frigate sensors for
"what/who/when" questions; they only say what's in frame right now.

## Dates: pass words, not dates

For a named day, pass the words as `since` and leave `until` empty — the
server resolves them in house time:
`since='yesterday'`, `'wednesday morning'`, `'last night'`, `'today afternoon'`,
`'tue night'`. **Do not work out the date yourself**; the default window
(last 24h) is not "yesterday". Morning = 05–12, afternoon = 12–17, evening =
17–21, night = 21–07. Every result echoes the resolved `window` — say it in
your answer.

## Which tool

| Question shape | Tool and call |
|---|---|
| "What happened this morning?" / "Describe yesterday" / "Anything last night?" | `mcp__vision__timeline` since='this morning' / 'yesterday' / 'last night' |
| "Did someone drop off a package?" / "Anyone with a dog?" | `mcp__vision__search` query='carrying a box' / 'dog' — read `caption_matches` first |
| "Did the garbage truck come Wednesday morning?" | `mcp__vision__recent_events` tag='garbage truck', since='wednesday morning' |
| "When did the mail truck last come?" | `mcp__vision__tags` (last_seen per kind), then `recent_events` tag='mail truck' for detail |
| "Who was by the driveway today?" | `mcp__vision__recent_events` label='person', camera='driveway', since='today' |
| "Any people at night?" (a specific label) | `mcp__vision__recent_events` label='person', since='last night' |
| "Was there a red pickup this week?" (not a tag) | `mcp__vision__search` query='red pickup truck', since='7d' |
| "Person walking a dog?" | `mcp__vision__frames_with` labels=['person','dog'] |
| "Is that the same person as yesterday?" | `mcp__vision__entities` label='person' |

Order of preference for "did X come/happen": a **tag** if X is one (check
`mcp__vision__tags`) → a **label** (person, car, truck, dog, cat…) →
`search` with a description. A tag hit is precise; `search` is a fuzzy
similarity ranking and will always return *something* — only trust scores
around 0.28+ and say it's a visual-similarity match.

## Answering well

- For "what happened" questions, summarize the `timeline` entries in a few
  sentences grouped by time of day — don't paste every entry. Quote a caption
  when it's the specific evidence.
- Each event's `caption` is a model-written description of one frame: rich but
  occasionally wrong about details (where exactly, who). Say "the camera
  description says…" for anything surprising, and give the footage link.

- Lead with yes/no and the time: "Yes — a garbage truck passed at 09:53
  Wednesday (driveway camera)", then the footage link (`url`).
- No hit is an answer too, but state the window you searched and that the
  archive only knows what its two outdoor cameras could see: driveway and
  backyard. There is no indoor camera in the archive — for "inside" or "in
  the house" questions, say it doesn't cover indoors rather than reporting
  that nothing happened.
- Group repeats: many events of the same parked car or person minutes apart
  are one thing, not a list of twenty.
- Times in results are already house-local.
