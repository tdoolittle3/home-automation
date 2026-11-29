#!/usr/bin/env python3
"""worldsmith -- MCP tools that let the Hermes agent build in the low-poly
world (docs/world.md "Hermes: worldsmith", docs/hermes.md).

A thin, opinionated client of the world server's write API. The world server
already validates every spec (spec.js, fix-it errors written for a model),
writes atomically and keeps destroyed assets restorable. What this adds is
what an agent needs on top:

  - the WORLD_TOKEN stays here, never in the agent's context or shell;
  - previews are saved where the Hermes gateway can send them to Telegram
    (a MEDIA:/path line in the reply), not returned as image bytes to a
    text-only model;
  - an optional critique of each preview by the vision model on snibbly;
  - guardrails: a create budget per hour, and update/remove only touch
    assets worldsmith built (created_by "hermes") unless force=true;
  - remove is a SOFT delete (the world's "destroyed" field), so everything
    the agent removes is restorable -- the world's own DELETE is permanent.

Streamable HTTP on :8772, stateless, like vision-mcp. Deps: mcp >= 2 (the 2.x
SDK -- FastMCP became MCPServer), httpx (its own pin: mcp 2.3 uses the
httpx2 fork).
"""

import base64
import collections
import hashlib
import json
import logging
import os
import threading
import time
from datetime import datetime, timezone
from typing import Any

import httpx
from mcp.server.mcpserver import MCPServer
from mcp.server.transport_security import TransportSecuritySettings

log = logging.getLogger("worldsmith")


def env(name, default=""):
    v = os.environ.get(name, "")
    return v.strip() if v.strip() else default


WORLD_URL = env("WORLD_URL", "http://world:8770").rstrip("/")
WORLD_TOKEN = env("WORLD_TOKEN")
# Where people (and the VLM) see things. The world API answers on the LAN.
WORLD_PUBLIC_URL = env("WORLD_PUBLIC_URL", "http://192.168.0.13:8770").rstrip("/")
OWNER = "hermes"  # stamped into created_by on every asset this server creates

# Previews: written into the Hermes reports dir (bind-mounted here at
# PREVIEW_DIR), which the gateway sees at MEDIA_PREFIX and the reports nginx
# serves at PREVIEW_PUBLIC_URL. A MEDIA:<path> line in the agent's reply is
# how Hermes attaches a local file in Telegram.
PREVIEW_DIR = env("WORLDSMITH_PREVIEW_DIR", "/previews")
MEDIA_PREFIX = env("WORLDSMITH_MEDIA_PREFIX", "/opt/data/reports/world").rstrip("/")
PREVIEW_PUBLIC_URL = env("WORLDSMITH_PREVIEW_PUBLIC_URL",
                         "https://ladybird.tail0e6756.ts.net:9123/world").rstrip("/")
PREVIEW_SIZE = int(env("WORLDSMITH_PREVIEW_SIZE", "512"))
PREVIEW_KEEP = int(env("WORLDSMITH_PREVIEW_KEEP", "200"))  # newest N files kept

# Vision critique: snibbly's LiteLLM door (OpenAI-compatible). vlm-8b sits in
# a NON-exclusive llama-swap group, so loading it never evicts coder-30b (the
# agent's own brain, idle while it waits on this tool) -- no deadlock. Empty
# key = critique off; any failure = critique skipped, the tool still works.
VLM_URL = env("VLM_URL", "http://192.168.0.19:8080/v1").rstrip("/")
VLM_MODEL = env("VLM_MODEL", "vlm-8b")
VLM_API_KEY = env("VLM_API_KEY")
VLM_TIMEOUT = float(env("VLM_TIMEOUT", "90"))

MAX_CREATES_PER_HOUR = int(env("WORLDSMITH_MAX_CREATES_PER_HOUR", "30"))
# Nightly-eval junk: assets named eval_* that worldsmith built are hard-deleted
# this long after it first saw them (docs/hermes.md "Nightly eval").
EVAL_PREFIX = "eval_"
EVAL_TTL_S = float(env("WORLDSMITH_EVAL_TTL_S", "3600"))

# Tests swap this for an httpx.MockTransport.
TRANSPORT: httpx.BaseTransport | None = None


def _client(base, timeout):
    return httpx.Client(base_url=base, timeout=timeout, transport=TRANSPORT)


# ---------------------------------------------------------------- spec help

CHEATSHEET = """\
SPEC (JSON object; axes +Y up, +Z front, +X right, metres):
{"name": "red_mailbox",            # a-z 0-9 _ - , max 40, unique
 "role": "prop",                   # free text: building/tree/prop/decoration...
 "placement": {"near": "plaza", "offset": [3, 0, 2], "rotate_y": 0},
 "parts": [                        # 3-15 parts; any size 0.02..60 m
  {"id": "post", "shape": "cylinder", "radius": 0.05, "height": 1.0, "color": "#5d4037"},
  {"id": "box",  "shape": "box", "size": [0.3, 0.3, 0.5], "color": "#c0392b",
   "attach": {"to": "post", "anchor": "top"}}],
 "physics": {"body": "static", "material": "metal"}}
SHAPES: box size [x,y,z] | sphere radius | cylinder/cone radius + height.
  optional: color "#rrggbb", scale [x,y,z], rotation [x,y,z] degrees.
PLACE PARTS RELATIVELY: attach {"to": <id of an EARLIER part>, "anchor":
  top|bottom|front|back|left|right|center, "align": bottom|center|top (side
  anchors), "offset": [x,y,z] small nudge}. The first part (no attach) rests on
  the ground. Avoid "at" coordinates. A rotated part still attaches as if
  unrotated (a sideways cylinder floats): prefer boxes, check the preview.
PLACEMENT: "near" = a landmark name from describe_world; "offset" [x,0,z] in
  metres from it (keep |x|,|z| <= 15); without offset it stands at the edge.
PHYSICS: static (default: buildings, trees, furniture) or dynamic (props that
  fall and can be pushed). material: wood stone metal rubber ice default.
SCALE: a person is 1.8 m, a door 2 m, a house 4-8 m, a crate 1 m."""

server = MCPServer("worldsmith", instructions=(
    "Builds things in the household's low-poly 3D world "
    f"({WORLD_PUBLIC_URL}). Use these tools whenever the user asks to build, "
    "make, add, place, change, move or remove something in the world / 3D "
    "world / game world. Flow: describe_world -> write a spec -> "
    "validate_spec (fix every error) -> render_preview (show the image line "
    "and the critique to the user) -> place_asset. Every write is restorable.\n"
    + CHEATSHEET))


def _parse_spec(spec):
    """Specs arrive as objects, or as JSON text when a model stringifies them.
    Returns (dict, None) or (None, error)."""
    if isinstance(spec, str):
        try:
            spec = json.loads(spec)
        except json.JSONDecodeError as e:
            return None, f"spec is not valid JSON ({e.msg} at char {e.pos}); send the spec as a JSON object"
    if isinstance(spec, dict) and set(spec) == {"spec"}:  # {"spec": {...}} double wrap
        return _parse_spec(spec["spec"])
    if not isinstance(spec, dict):
        return None, "spec must be a JSON object with name, placement, parts"
    return dict(spec), None


def _err(msg, **extra):
    return {"ok": False, "error": msg, **extra}


# ---------------------------------------------------------------- world API

def _world(method, path, body=None, auth=False, timeout=30.0):
    """(status, json-or-None, response). Network errors -> status 0."""
    headers = {}
    if auth:
        headers["Authorization"] = f"Bearer {WORLD_TOKEN}"
    try:
        with _client(WORLD_URL, timeout) as c:
            r = c.request(method, path, json=body, headers=headers)
    except httpx.HTTPError as e:
        return 0, {"error": f"world server unreachable at {WORLD_URL}: {e}"}, None
    try:
        j = r.json()
    except ValueError:
        j = None
    return r.status_code, j, r


def _api_error(status, j):
    j = j or {}
    out = _err(j.get("error") or f"world server answered HTTP {status}")
    if j.get("errors"):
        out["errors"] = j["errors"]
        out["next"] = "fix EVERY error listed, then call validate_spec again"
    return out


def _need_token():
    if not WORLD_TOKEN:
        return _err("writes are disabled: WORLD_TOKEN is not set for worldsmith "
                    "(owner: /opt/stacks/world/.env, then docker compose up -d)")
    return None


def _get_spec(name):
    status, j, _ = _world("GET", f"/api/assets/{name}")
    if status == 200:
        return j.get("spec"), None
    return None, _api_error(status, j)


# ---------------------------------------------------------------- guardrails

_creates = collections.deque()
_eval_seen: dict[str, float] = {}
_lock = threading.Lock()


def _take_create_budget(now=None):
    now = time.time() if now is None else now
    with _lock:
        while _creates and now - _creates[0] > 3600:
            _creates.popleft()
        if len(_creates) >= MAX_CREATES_PER_HOUR:
            wait = int(3600 - (now - _creates[0])) // 60 + 1
            return _err(f"create limit reached ({MAX_CREATES_PER_HOUR} new assets per hour); "
                        f"try again in ~{wait} min, or update an existing asset instead")
        _creates.append(now)
    return None


def _ownership(name, spec, force):
    """update/remove only touch worldsmith's own builds unless force."""
    by = (spec or {}).get("created_by")
    if by == OWNER or force:
        return None
    who = f'created by "{by}"' if by else "hand-made or part of the original world"
    return _err(f'"{name}" was not built by you ({who}). Only change it if the user '
                f"asked for exactly this asset: then call again with force=true.")


def sweep_eval_assets(now=None):
    """Hard-delete eval_* assets worldsmith built, EVAL_TTL_S after first
    sighting. The nightly eval builds one per run; this keeps them from piling
    up without handing the eval script the token. Returns names deleted."""
    now = time.time() if now is None else now
    if not WORLD_TOKEN:
        return []
    status, d, _ = _world("GET", "/api/describe")
    if status != 200:
        return []
    names = {a["name"] for a in d.get("assets", [])
             if a.get("name", "").startswith(EVAL_PREFIX) and a.get("created_by") == OWNER}
    # destroyed ones too (removed by the eval itself, still in world.json)
    for x in d.get("destroyed", []):
        if x.get("name", "").startswith(EVAL_PREFIX):
            spec, _ = _get_spec(x["name"])
            if spec and spec.get("created_by") == OWNER:
                names.add(x["name"])
    gone = []
    with _lock:
        for n in list(_eval_seen):
            if n not in names:
                del _eval_seen[n]
        for n in names:
            _eval_seen.setdefault(n, now)
        due = [n for n, t in _eval_seen.items() if now - t >= EVAL_TTL_S]
    for n in due:
        status, _, _ = _world("DELETE", f"/api/assets/{n}", auth=True)
        if status in (200, 404):
            gone.append(n)
            with _lock:
                _eval_seen.pop(n, None)
    if gone:
        log.info("eval sweep deleted %s", gone)
    return gone


# ---------------------------------------------------------------- previews

def _save_preview(name, png):
    """Write the PNG into the reports dir. Returns (media_line, url) or
    (None, None) when the dir isn't writable (previews still work by URL)."""
    digest = hashlib.sha1(png).hexdigest()[:10]
    fname = f"{name}-{digest}.png"
    try:
        os.makedirs(PREVIEW_DIR, exist_ok=True)
        path = os.path.join(PREVIEW_DIR, fname)
        tmp = path + ".tmp"
        with open(tmp, "wb") as f:
            f.write(png)
        os.replace(tmp, path)
        _prune_previews()
    except OSError as e:
        log.warning("preview not saved to %s: %s", PREVIEW_DIR, e)
        return None, None
    return f"MEDIA:{MEDIA_PREFIX}/{fname}", f"{PREVIEW_PUBLIC_URL}/{fname}"


def _prune_previews():
    files = [os.path.join(PREVIEW_DIR, f) for f in os.listdir(PREVIEW_DIR) if f.endswith(".png")]
    if len(files) <= PREVIEW_KEEP:
        return
    files.sort(key=os.path.getmtime)
    for f in files[:-PREVIEW_KEEP]:
        try:
            os.remove(f)
        except OSError:
            pass


def vlm_critique(png, intent, info):
    """Ask the VLM whether the render looks like `intent`. Returns (text,
    error); text None when skipped/failed. Never raises."""
    if not VLM_API_KEY:
        return None, "critique off (VLM_API_KEY not set)"
    grid = info.get("grid")
    size = info.get("size")
    prompt = (
        "This image is a render of a simple low-poly 3D model built only from boxes, "
        "spheres, cylinders and cones, seen from the front-right and slightly above, "
        f"standing on a grey ground grid{f' (one grid cell = {grid} m)' if grid else ''}"
        f"{f'; overall size w×h×d = {size} m' if size else ''}.\n"
        f"It is meant to be: {intent}.\n"
        "Does it look like that? Reply in at most 6 short lines. Line 1: yes, mostly, "
        "or no. Then list concrete problems only: parts floating or detached, parts "
        "sunk inside others, wrong proportions or scale, an obvious missing part, wrong "
        "colours. No praise, no suggestions about materials or lighting.")
    body = {
        "model": VLM_MODEL, "temperature": 0.2, "max_tokens": 220,
        "messages": [{"role": "user", "content": [
            {"type": "text", "text": prompt},
            {"type": "image_url", "image_url": {
                "url": "data:image/png;base64," + base64.b64encode(png).decode()}},
        ]}],
    }
    try:
        with _client(VLM_URL, VLM_TIMEOUT) as c:
            r = c.post("/chat/completions", json=body,
                       headers={"Authorization": f"Bearer {VLM_API_KEY}"})
        r.raise_for_status()
        text = (r.json()["choices"][0]["message"]["content"] or "").strip()
        return (text or None), (None if text else "vision model returned nothing")
    except (httpx.HTTPError, ValueError, KeyError, IndexError, TypeError) as e:
        log.warning("critique failed: %s", e)
        first = str(e).splitlines()[0] if str(e) else ""
        return None, f"critique unavailable ({type(e).__name__}: {first[:120]})"


# ---------------------------------------------------------------- tools

@server.tool()
def spec_reference() -> dict:
    """The asset spec format with a worked example. Read it before writing
    your first spec in a conversation."""
    return {"cheatsheet": CHEATSHEET, "world": WORLD_PUBLIC_URL}


@server.tool()
def describe_world() -> dict:
    """Landmarks (where things can go) and the assets already in the 3D world,
    with positions and sizes. Call this first when building something."""
    status, d, _ = _world("GET", "/api/describe")
    if status != 200:
        return _api_error(status, d)
    return {
        "ok": True,
        "landmarks": [{k: lm.get(k) for k in ("name", "kind", "at", "radius")}
                      for lm in d.get("landmarks", [])],
        "assets": [{"name": a["name"], "role": a.get("role"), "at": a.get("at"),
                    "size": a.get("size"), **({"yours": True} if a.get("created_by") == OWNER else {})}
                   for a in d.get("assets", [])],
        "destroyed": [x["name"] for x in d.get("destroyed", [])],
        "extents": d.get("extents"),
        "notes": ("at = [x, y, z] of an asset's footprint centre; size = [w, h, d] m. "
                  "Place new things near a landmark with a small offset that doesn't overlap "
                  "existing assets. 'yours' = you built it (you may update/remove it)."),
    }


@server.tool()
def list_assets() -> dict:
    """Names of the assets in the world, which ones you built, and which are
    removed/destroyed (restorable)."""
    status, d, _ = _world("GET", "/api/describe")
    if status != 200:
        return _api_error(status, d)
    return {"ok": True,
            "assets": [a["name"] for a in d.get("assets", [])],
            "yours": [a["name"] for a in d.get("assets", []) if a.get("created_by") == OWNER],
            "removed": [x["name"] for x in d.get("destroyed", [])]}


@server.tool()
def get_asset(name: str) -> dict:
    """The full spec of one asset, to edit and send back with update_asset."""
    spec, err = _get_spec(name)
    if err:
        return err
    return {"ok": True, "spec": spec, "yours": spec.get("created_by") == OWNER,
            **({"removed": True} if spec.get("destroyed") else {})}


@server.tool()
def validate_spec(spec: dict[str, Any] | str) -> dict:
    """Check an asset spec without placing it. Returns ok, or a list of errors
    to fix (fix ALL, then validate again), plus its size."""
    spec, e = _parse_spec(spec)
    if e:
        return _err(e)
    spec.setdefault("created_by", OWNER)
    status, j, _ = _world("POST", "/api/validate", spec)
    if status != 200:
        return _api_error(status, j)
    out = {"ok": j["ok"], "errors": j.get("errors", []), "summary": j.get("summary")}
    if j.get("exists"):
        out["name_taken"] = (f'an asset named "{spec.get("name")}" already exists: pick another '
                             "name, or use update_asset if you built it")
    out["next"] = ("render_preview with this spec, then place_asset" if j["ok"]
                   else "fix every error, then call validate_spec again")
    return out


@server.tool()
def render_preview(spec: dict[str, Any] | str | None = None, name: str = "",
                   intent: str = "", critique: bool = True) -> dict:
    """Render a picture of a spec (before placing it) or of a placed asset
    (by name), and get a vision model's critique. Put the returned `image`
    line (MEDIA:...) on its own line in your reply so the user sees the
    picture. intent = what it should look like, e.g. "a red mailbox"."""
    if spec is not None and spec != "" and spec != {}:
        spec, e = _parse_spec(spec)
        if e:
            return _err(e)
        spec.setdefault("created_by", OWNER)
        if (t := _need_token()):
            return t
        status, j, r = _world("POST", f"/api/preview?size={PREVIEW_SIZE}", spec, auth=True, timeout=90)
        label = spec.get("name") or "preview"
    elif name:
        status, j, r = _world("GET", f"/api/preview/{name}?size={PREVIEW_SIZE}", timeout=90)
        label = name
        spec, _ = _get_spec(name)
    else:
        return _err("pass spec (an unsaved spec) or name (a placed asset)")
    if status != 200 or r is None:
        return _api_error(status, j)
    png = r.content
    try:
        info = json.loads(r.headers.get("x-preview-info") or "{}")
    except ValueError:
        info = {}
    media, url = _save_preview(label, png)
    want = intent or " ".join(x for x in ((spec or {}).get("role"), label.replace("_", " ")) if x)
    text, cerr = vlm_critique(png, want, info) if critique else (None, "critique not requested")
    out = {"ok": True, "size_m": info.get("size"), "parts": info.get("parts")}
    if media:
        out["image"] = media
        out["url"] = url
    elif name:
        out["url"] = f"{WORLD_PUBLIC_URL}/api/preview/{name}"
    out["critique"] = text
    if cerr and critique:
        out["critique_note"] = cerr
    out["next"] = (("copy the image value (MEDIA:...) onto its own line in your reply so the user "
                    "sees the picture; " if media else "give the user the url; ")
                   + "relay the critique in a line or two; if it names real problems, fix the spec "
                   "(at most 2 rounds), else ask the user to confirm, then place_asset")
    return out


@server.tool()
def place_asset(spec: dict[str, Any] | str) -> dict:
    """Add a new asset to the world (it appears live for everyone). Validate
    and preview first. Fails if the name is taken."""
    spec, e = _parse_spec(spec)
    if e:
        return _err(e)
    if (t := _need_token()):
        return t
    spec["created_by"] = OWNER
    if (b := _take_create_budget()):
        return b
    status, j, _ = _world("POST", "/api/assets", spec, auth=True)
    if status == 201:
        if str(spec.get("name", "")).startswith(EVAL_PREFIX):
            with _lock:
                _eval_seen.setdefault(spec["name"], time.time())
        return {"ok": True, "name": j["name"], "summary": j.get("summary"),
                "world": WORLD_PUBLIC_URL,
                "next": "tell the user it's placed; render_preview(name=...) shows the placed asset"}
    with _lock:  # didn't create anything: give the budget back
        if _creates:
            _creates.pop()
    out = _api_error(status, j)
    if status == 409:
        # the server's message names HTTP routes; say it in tool words
        out["error"] = f'an asset named "{spec.get("name")}" already exists'
        out["next"] = ("pick a different name and call place_asset again, or use update_asset "
                       "if you built that asset and want to replace it")
    return out


@server.tool()
def update_asset(name: str, spec: dict[str, Any] | str, force: bool = False) -> dict:
    """Replace an asset you built with a new full spec (send the WHOLE spec,
    not a diff). force=true only when the user asked to change that exact
    asset and you didn't build it. Also brings a removed asset back."""
    spec, e = _parse_spec(spec)
    if e:
        return _err(e)
    if (t := _need_token()):
        return t
    cur, err = _get_spec(name)
    if err:
        return err
    if (o := _ownership(name, cur, force)):
        return o
    spec["name"] = spec.get("name") or name
    # provenance is the original creator's: a forced edit of a seed asset
    # doesn't make it "yours" (the next edit needs force again)
    spec.pop("created_by", None)
    if cur.get("created_by"):
        spec["created_by"] = cur["created_by"]
    spec.pop("destroyed", None)
    status, j, _ = _world("PUT", f"/api/assets/{name}", spec, auth=True)
    if status == 200:
        return {"ok": True, "name": name, "summary": j.get("summary")}
    return _api_error(status, j)


@server.tool()
def remove_asset(name: str, force: bool = False) -> dict:
    """Remove an asset you built from the world. Restorable later with
    restore_asset. force=true only when the user asked to remove that exact
    asset and you didn't build it."""
    if (t := _need_token()):
        return t
    cur, err = _get_spec(name)
    if err:
        return err
    if cur.get("destroyed"):
        return {"ok": True, "name": name, "note": "already removed"}
    if (o := _ownership(name, cur, force)):
        return o
    # Soft delete through the world's own "destroyed" field: not built, still
    # in world.json, archived to the graveyard by GC, /restore brings it back.
    # The world's DELETE would be permanent.
    cur["destroyed"] = {"at": datetime.now(timezone.utc).isoformat(timespec="milliseconds")
                        .replace("+00:00", "Z"), "by": OWNER}
    status, j, _ = _world("PUT", f"/api/assets/{name}", cur, auth=True)
    if status == 200:
        return {"ok": True, "name": name, "restorable": True,
                "next": "restore_asset brings it back if the user changes their mind"}
    return _api_error(status, j)


@server.tool()
def restore_asset(name: str) -> dict:
    """Bring back a removed or shot-to-pieces asset."""
    if (t := _need_token()):
        return t
    status, j, _ = _world("POST", f"/api/assets/{name}/restore", auth=True)
    if status == 200:
        return {"ok": True, "name": name, "restored": j.get("restored"),
                **({"note": "it was standing already"} if j.get("restored") is False else {})}
    return _api_error(status, j)


# ---------------------------------------------------------------- main

def transport_security():
    """DNS-rebinding guard, as on portfolio-advisor: Host must be listed. The
    SDK only turns the guard on by itself for a localhost bind; this binds
    0.0.0.0 in a container, so list the LAN name Hermes uses explicitly."""
    hosts = [h.strip() for h in env("WORLDSMITH_ALLOWED_HOSTS", "192.168.0.13:8772").split(",") if h.strip()]
    hosts += ["127.0.0.1:*", "localhost:*"]
    return TransportSecuritySettings(
        allowed_hosts=hosts,
        allowed_origins=[f"http://{h}" for h in hosts])


def _sweeper(interval):
    while True:
        time.sleep(interval)
        try:
            sweep_eval_assets()
        except Exception as e:  # noqa: BLE001 -- never kill the thread
            log.warning("eval sweep failed: %s", e)


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    log.info("world %s, writes %s, critique %s, previews -> %s", WORLD_URL,
             "on" if WORLD_TOKEN else "OFF (no WORLD_TOKEN)",
             f"{VLM_MODEL} @ {VLM_URL}" if VLM_API_KEY else "off", PREVIEW_DIR)
    threading.Thread(target=_sweeper, args=(float(env("WORLDSMITH_SWEEP_S", "600")),),
                     daemon=True).start()
    # stateless: every request stands alone, so a restart here never strands
    # the session Hermes opened at its own startup
    server.run(transport="streamable-http", host=env("HOST", "0.0.0.0"),
               port=int(env("PORT", "8772")), stateless_http=True,
               transport_security=transport_security())
