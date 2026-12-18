"""imagesmith -- MCP server that gives the Hermes agent one tool,
generate_image, backed by the stable-diffusion.cpp image models behind
llama-swap on snibbly (docs/hermes.md "Image generation").

- Z-Image Turbo (`image-zimage`): new pictures; best at text on signs,
  sprites, pixel art, posters.
- FLUX.2 klein 4B (`image-klein`): new pictures (better photos) AND edits of
  a previous picture ("change it so that ...").

Pictures are saved into the Hermes reports dir (bind mount): the gateway sees
them as MEDIA:/opt/data/reports/images/<file>.png (a MEDIA line in the reply =
a Telegram photo) and the reports nginx serves them on the tailnet.

Sharing GPU 0 with the chat model (measured 2026-12-18): an image request
unloads the agent model, and a chat request arriving mid-render unloads the
image model again, so the two fight. Hence:
- one image job at a time (a lock; others queue behind it, up to QUEUE_MAX);
- no image jobs in QUIET (03:00-04:30 Mountain: the nightly eval at 03:15);
- the agent's own chat call is paused while it waits on this tool, so its
  turn never fights the render. Other chat clients can't be seen in advance
  (llama-swap reports loaded models, not in-flight requests).
Talks to llama-swap :9292 directly, not through litellm (no multi-MB base64
in Langfuse, multipart edits pass through unchanged).
"""

import datetime as dt
import json
import logging
import os
import random
import re
import threading
import time
import zoneinfo

import httpx
from mcp.server.mcpserver import MCPServer
from mcp.server.transport_security import TransportSecuritySettings

log = logging.getLogger("imagesmith")


def env(name, default=""):
    return os.environ.get(name, default)


LLAMA_URL = env("LLAMA_SWAP_URL", "http://192.168.0.19:9292").rstrip("/")
LLAMA_KEY = env("LLAMA_API_KEY")
IMAGE_DIR = env("IMAGESMITH_DIR", "/images")
MEDIA_PREFIX = env("IMAGESMITH_MEDIA_PREFIX", "/opt/data/reports/images").rstrip("/")
PUBLIC_URL = env("IMAGESMITH_PUBLIC_URL", "https://ladybird.tail0e6756.ts.net:9123/images").rstrip("/")
KEEP = int(env("IMAGESMITH_KEEP", "300"))  # newest N pictures kept
# a cold load + 1024 px render is ~75 s alone; queued behind another job or a
# chat swap it was 200+ s (2026-12-18). Hermes's MCP timeout for this server
# must be larger than QUEUE_WAIT + RENDER_TIMEOUT (config.yaml.example: 900).
RENDER_TIMEOUT = float(env("IMAGESMITH_RENDER_TIMEOUT", "420"))
QUEUE_WAIT = float(env("IMAGESMITH_QUEUE_WAIT", "420"))
TZ = zoneinfo.ZoneInfo(env("IMAGESMITH_TZ", "America/Denver"))
QUIET = (dt.time(3, 0), dt.time(4, 30))

MODELS = {"zimage": "image-zimage", "klein": "image-klein"}
SIZES = ("1024x1024", "768x768", "512x512", "1024x768", "768x1024", "1280x720", "720x1280")
NAME_RE = re.compile(r"^img-\d{8}-\d{6}-[0-9a-f]{4}\.png$")
MAX_PROMPT = 1500

_lock = threading.Lock()


def in_quiet(now=None):
    t = (now or dt.datetime.now(TZ)).astimezone(TZ).time()
    return QUIET[0] <= t < QUIET[1]


def _headers():
    return {"Authorization": f"Bearer {LLAMA_KEY}"} if LLAMA_KEY else {}


def _new_name(now=None):
    now = (now or dt.datetime.now(TZ)).astimezone(TZ)
    return f"img-{now:%Y%m%d-%H%M%S}-{random.randrange(16**4):04x}.png"


def _prune():
    try:
        files = sorted((f for f in os.listdir(IMAGE_DIR) if NAME_RE.match(f)),
                       key=lambda f: os.path.getmtime(os.path.join(IMAGE_DIR, f)))
        for f in files[:-KEEP] if len(files) > KEEP else []:
            os.remove(os.path.join(IMAGE_DIR, f))
            meta = os.path.join(IMAGE_DIR, f[:-4] + ".json")
            if os.path.exists(meta):
                os.remove(meta)
    except OSError as e:
        log.warning("prune failed: %s", e)


def resolve_previous(name):
    """A previous picture by its file name (as generate_image returned it),
    or by a MEDIA line / link ending in it. Only files this server wrote."""
    base = os.path.basename(str(name).strip().split("?")[0])
    if not NAME_RE.match(base):
        raise ValueError(f"previous_image must be a picture name like img-20261218-210500-ab12.png "
                         f"(from an earlier generate_image result), got {name!r}")
    path = os.path.join(IMAGE_DIR, base)
    if os.path.islink(path) or not os.path.isfile(path):
        raise ValueError(f"no picture called {base} (pictures are kept for the newest {KEEP})")
    return base, path


def _with_seed(prompt, seed):
    # sd-server's OpenAI routes take only prompt/n/size/format; anything else
    # rides in the prompt as sd_cpp_extra_args JSON.
    return f"{prompt}<sd_cpp_extra_args>{json.dumps({'seed': seed})}</sd_cpp_extra_args>"


def render(prompt, model, size, seed, previous_path=None, client=None):
    """One request to llama-swap. Returns PNG bytes."""
    import base64
    client = client or httpx.Client(timeout=RENDER_TIMEOUT)
    text = _with_seed(prompt, seed)
    if previous_path:
        with open(previous_path, "rb") as f:
            r = client.post(f"{LLAMA_URL}/v1/images/edits", headers=_headers(),
                            data={"model": MODELS[model], "prompt": text, "size": size,
                                  "response_format": "b64_json"},
                            files={"image": (os.path.basename(previous_path), f, "image/png")})
    else:
        r = client.post(f"{LLAMA_URL}/v1/images/generations", headers=_headers(),
                        json={"model": MODELS[model], "prompt": text, "size": size,
                              "response_format": "b64_json"})
    r.raise_for_status()
    return base64.b64decode(r.json()["data"][0]["b64_json"])


def generate(prompt, model="", size="1024x1024", seed=None, previous_image="", now=None, render_fn=render):
    """The tool body, without MCP (tested directly)."""
    prompt = " ".join(str(prompt or "").split())
    if not prompt:
        return {"error": "prompt is empty: describe the picture (or, with previous_image, the change)."}
    if len(prompt) > MAX_PROMPT:
        return {"error": f"prompt too long ({len(prompt)} chars, max {MAX_PROMPT})."}
    previous_path = None
    if previous_image:
        try:
            previous_image, previous_path = resolve_previous(previous_image)
        except ValueError as e:
            return {"error": str(e)}
        if model and model != "klein":
            return {"error": "only klein can edit a previous picture: leave model empty or use \"klein\"."}
        model = "klein"
    model = model or "zimage"
    if model not in MODELS:
        return {"error": f"model must be one of {sorted(MODELS)}, got {model!r}."}
    if size not in SIZES:
        return {"error": f"size must be one of {list(SIZES)}, got {size!r}."}
    if seed is None or seed == "":
        seed = random.randrange(2**31)
    try:
        seed = int(seed)
    except (TypeError, ValueError):
        return {"error": f"seed must be a whole number, got {seed!r}."}
    if in_quiet(now):
        return {"error": "image generation is paused 03:00-04:30 Mountain (nightly eval on the GPU). "
                         "Tell the user to ask again after 04:30."}
    if not _lock.acquire(timeout=QUEUE_WAIT):
        return {"error": "another picture is still rendering; tell the user to try again in a few minutes."}
    try:
        t0 = time.monotonic()
        png = render_fn(prompt, model, size, seed, previous_path)
        secs = round(time.monotonic() - t0, 1)
    except (httpx.HTTPError, KeyError, ValueError, OSError) as e:
        log.warning("render failed: %s", e)
        return {"error": f"the image server failed ({type(e).__name__}: {str(e)[:200]}). "
                         "Do not retry more than once; tell the user if it fails again."}
    finally:
        _lock.release()
    name = _new_name(now)
    os.makedirs(IMAGE_DIR, exist_ok=True)
    with open(os.path.join(IMAGE_DIR, name), "wb") as f:
        f.write(png)
    meta = {"name": name, "prompt": prompt, "model": model, "size": size, "seed": seed,
            "previous_image": previous_image or None, "seconds": secs}
    with open(os.path.join(IMAGE_DIR, name[:-4] + ".json"), "w") as f:
        json.dump(meta, f)
    _prune()
    log.info("%s %s %s seed=%s %.1fs%s", name, model, size, seed, secs,
             f" edit of {previous_image}" if previous_image else "")
    return {"image": f"MEDIA:{MEDIA_PREFIX}/{name}", "link": f"{PUBLIC_URL}/{name}", "name": name,
            "model": model, "size": size, "seed": seed, "seconds": secs,
            "next": "Put the image line (MEDIA:...) on its own line in your reply so the user gets the "
                    "picture, plus the link. To change this picture later, call generate_image again "
                    f"with previous_image=\"{name}\"."}


server = MCPServer("imagesmith", instructions=(
    "Makes pictures with the local image models on snibbly. Use generate_image whenever the user asks "
    "for a picture, drawing, image, illustration, poster, sprite, texture or photo-like scene, or asks to "
    "change a picture made earlier. Do not write code, SVG or HTML to draw it, and do not search the web "
    "for one."))


@server.tool()
def generate_image(prompt: str, model: str = "", size: str = "1024x1024", seed: int | None = None,
                   previous_image: str = "") -> str:
    """Make a picture with the local image models and send it to the user.

    USE THIS (not code, SVG, HTML or a web search) when the user asks for a picture, drawing, image,
    illustration, poster, sprite, texture or photo, or to change one made earlier ("make the sky
    darker", "change it so that...").

    - New picture: prompt = a full visual description in English (subject, setting, style, light,
      any text that must appear in quotes). Leave model empty (Z-Image: best for text, signs,
      sprites, pixel art) or model="klein" for photo-like pictures.
    - Change a picture made earlier: previous_image = its name from that result
      (img-YYYYMMDD-HHMMSS-xxxx.png), prompt = ONLY the change ("give the fox a blue scarf").
      This always uses klein. Do not re-describe the whole picture.
    - size: 1024x1024 (default), 768x768, 512x512, 1024x768, 768x1024, 1280x720, 720x1280.
    - seed: optional whole number; same prompt + seed = same picture.

    Takes 1-4 minutes (the chat model is swapped out while it renders): call it ONCE and wait, do
    not call it again while one is running. Returns JSON with an `image` line (MEDIA:...) to put on
    its own line in your reply, a `link`, and the `name` for later edits; or an `error` to pass on.
    """
    return json.dumps(generate(prompt, model, size, seed, previous_image))


def transport_security():
    hosts = [h.strip() for h in env("IMAGESMITH_ALLOWED_HOSTS", "192.168.0.13:8775").split(",") if h.strip()]
    hosts += ["127.0.0.1:*", "localhost:*"]
    return TransportSecuritySettings(allowed_hosts=hosts, allowed_origins=[f"http://{h}" for h in hosts])


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    log.info("llama-swap %s (key %s), pictures -> %s", LLAMA_URL, "set" if LLAMA_KEY else "MISSING", IMAGE_DIR)
    import uvicorn
    host = env("HOST", "0.0.0.0")
    app = server.streamable_http_app(stateless_http=True, transport_security=transport_security(), host=host)
    uvicorn.run(app, host=host, port=int(env("PORT", "8775")), log_level="info")
