# Text-to-speech (Kokoro)

`stacks/tts` runs [Kokoro-FastAPI](https://github.com/remsky/Kokoro-FastAPI) (Kokoro-82M, Apache-2.0)
on ladybird's CPU at `http://192.168.0.13:8880`.

- **House voice:** `am_michael` (American male), picked 2026-12-22 from a sample set.
- **Speed:** ~4 s to produce ~9 s of speech (about 2x real time), ~1.5 GB RAM.
- **Limits:** capped at 6 CPUs / 3 GB so it can't starve frigate.

## Try it

```sh
curl -s http://192.168.0.13:8880/v1/audio/speech \
  -H 'Content-Type: application/json' \
  -d '{"model":"kokoro","voice":"am_michael","input":"The garage door is open.","response_format":"mp3"}' \
  -o test.mp3
```

Voice list: `GET /v1/audio/voices`. Web UI for trying voices: `http://192.168.0.13:8880/web/`.

## Why Kokoro

Compared 2026-12: the best-sounding open models (Breeze TTS 2, Fish Audio S2 Pro, Orpheus) need a GPU,
and snibbly's GPUs are already shared by the LLMs, captioner and image models. Kokoro is the usual
pick for CPU-only and is close enough for alerts and spoken replies.

Not wired to Hermes or the dashboard yet.
