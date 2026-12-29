# Text-to-speech (Kokoro)

`stacks/tts` runs [Kokoro-FastAPI](https://github.com/remsky/Kokoro-FastAPI) (Kokoro-82M, Apache-2.0)
on ladybird's CPU at `http://192.168.0.13:8880`.

- **House voice:** `hm_omega`, a male Hindi voice reading English, since 2026-12-28. Before that,
  `am_michael` (American male). Set by `TTS_VOICE` in the home-dashboard repo.
- **Speed:** ~4 s to produce ~9 s of speech (about 2x real time), ~1.5 GB RAM.
- **Limits:** capped at 6 CPUs / 3 GB so it can't starve frigate.

## Try it

```sh
curl -s http://192.168.0.13:8880/v1/audio/speech \
  -H 'Content-Type: application/json' \
  -d '{"model":"kokoro","voice":"hm_omega","lang_code":"b","input":"The garage door is open.","response_format":"mp3"}' \
  -o test.mp3
```

Voice list: `GET /v1/audio/voices`. Web UI for trying voices: `http://192.168.0.13:8880/web/`.

## Why Kokoro

Compared 2026-12: the best-sounding open models (Breeze TTS 2, Fish Audio S2 Pro, Orpheus) need a GPU,
and snibbly's GPUs are already shared by the LLMs, captioner and image models. Kokoro is the usual
pick for CPU-only and is close enough for alerts and spoken replies.

## Who uses it

The home dashboard reads replies to spoken questions aloud (`/api/tts` in the home-dashboard repo).
Hermes itself does not call it.

## Names and accents

- **Names:** Kokoro guesses names it does not know. Spell the sound out inline, as UTF-8:
  `[Pradeep](/pɹədˈiːp/)` says "pruh-DEEP".
- **Indian accent:** there is no Indian English voice. The Hindi voices (`hm_omega`, `hm_psi`,
  `hf_alpha`, `hf_beta`) can read English if the request sets `"lang_code": "b"`.
