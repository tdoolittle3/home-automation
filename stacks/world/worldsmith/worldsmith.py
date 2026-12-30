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
  - multi-view contact sheets (front / 3/4 / top in one labelled PNG) and an
    optional scored critique of each by the vision model on snibbly
    ({score, matches_intent, problems, fixes}), plus best-of-N picking;
  - the model's design brief kept beside each asset, and a gallery page of
    recent builds on the reports nginx;
  - code mode: build_from_code takes the agent's generator script as an
    argument, runs it in the isolated worldgen-runner container (no
    network, no secrets, time/memory limits), then validates, renders and
    critiques the result in ONE call -- a big generated spec never passes
    through the model's context, and a build round costs one model turn,
    not five. The older *_from_file tools (script run in the agent's own
    sandbox, spec file in the reports dir, strict name + path checks) still
    work;
  - guardrails: a create budget per hour, and update/remove only touch
    assets worldsmith built (created_by "hermes") unless force=true;
  - anti-copy: the agent builds from scratch. get_asset shows full specs
    only of its own builds (a summary otherwise), and a spec that reuses
    geometry stored by an asset it didn't build (a blob ref, or the same
    bulk data inline) is refused (docs/world.md "Code mode: tools, not
    templates");
  - remove is a SOFT delete (the world's "destroyed" field), so everything
    the agent removes is restorable -- the world's own DELETE is permanent.

Streamable HTTP on :8772, stateless, like vision-mcp. Deps: mcp >= 2 (the 2.x
SDK -- FastMCP became MCPServer), httpx (its own pin: mcp 2.3 uses the
httpx2 fork).
"""

import ast
import base64
import collections
import contextlib
import contextvars
import functools
import hashlib
import html
import inspect
import json
import logging
import os
import ipaddress
import math
import re
import shutil
import socket
import stat
import threading
import time
from datetime import datetime, timezone
from typing import Annotated, Any

import httpx
from mcp.server.mcpserver import MCPServer
from mcp.server.transport_security import TransportSecuritySettings
from pydantic import Field

import inspiration as INS
import meaning as MN

log = logging.getLogger("worldsmith")


def env(name, default=""):
    v = os.environ.get(name, "")
    return v.strip() if v.strip() else default


WORLD_URL = env("WORLD_URL", "http://world:8770").rstrip("/")
WORLD_TOKEN = env("WORLD_TOKEN")
# Base of the world links handed to the agent and written into the gallery:
# for people to open, so the tailnet name (same port as on the LAN).
WORLD_PUBLIC_URL = env("WORLD_PUBLIC_URL", "http://ladybird.tail0e6756.ts.net:8770").rstrip("/")
OWNER = "hermes"  # stamped into created_by on every asset this server creates

# Previews: written into the Hermes reports dir (bind-mounted here at
# PREVIEW_DIR), which the gateway sees at MEDIA_PREFIX and the reports nginx
# serves at PREVIEW_PUBLIC_URL. A MEDIA:<path> line in the agent's reply is
# how Hermes attaches a local file in Telegram.
PREVIEW_DIR = env("WORLDSMITH_PREVIEW_DIR", "/previews")
MEDIA_PREFIX = env("WORLDSMITH_MEDIA_PREFIX", "/opt/data/reports/world").rstrip("/")
PREVIEW_PUBLIC_URL = env("WORLDSMITH_PREVIEW_PUBLIC_URL",
                         "https://ladybird.tail0e6756.ts.net:9123/world").rstrip("/")
PREVIEW_KEEP = int(env("WORLDSMITH_PREVIEW_KEEP", "200"))  # newest N files kept

# Multi-view contact sheets come straight from the world-preview renderer
# (same compose network): the world server's /api/preview only forwards
# {spec, size} and stays the single-view thumbnail API. If the renderer can't
# be reached directly, previews fall back to that single view.
RENDER_URL = env("WORLDSMITH_RENDER_URL", "http://world-preview:8771").rstrip("/")
# Tile size in px per view. 3 tiles of 384 = a 1160x384 sheet = ~430 vision
# tokens at 32 px/token, well under vlm-8b's --image-max-tokens 1024 (so it is
# never downscaled), and leaves room for 3 sheets in one compare_previews call
# inside its 8k context.
PREVIEW_SIZE = int(env("WORLDSMITH_PREVIEW_SIZE", "384"))
PREVIEW_VIEWS = [v.strip() for v in env("WORLDSMITH_PREVIEW_VIEWS", "front,three_quarter,top").split(",") if v.strip()]
GALLERY_KEEP = int(env("WORLDSMITH_GALLERY_KEEP", "60"))  # assets listed on the gallery page
MAX_CANDIDATES = 3  # compare_previews: 3 sheets ~1300 image tokens of vlm-8b's 8k
GOOD_SCORE = 7  # the skill iterates until the critique scores at least this

# Vision critique: snibbly's LiteLLM door (OpenAI-compatible). vlm-8b sits in
# a NON-exclusive llama-swap group, so loading it never evicts coder-30b (the
# agent's own brain, idle while it waits on this tool) -- no deadlock. Empty
# key = critique off; any failure = critique skipped, the tool still works.
VLM_URL = env("VLM_URL", "http://192.168.0.19:8080/v1").rstrip("/")
VLM_MODEL = env("VLM_MODEL", "vlm-8b")
VLM_API_KEY = env("VLM_API_KEY")
VLM_TIMEOUT = float(env("VLM_TIMEOUT", "90"))

# Code mode (docs/world.md "Code mode"): the agent's sandbox sees the reports
# dir at /reports, so its generator scripts write /reports/world/gen/<name>
# .spec.json, which is GEN_SUBDIR under PREVIEW_DIR here. Capped at the world
# server's own request limit (WORLD_MAX_BODY_BYTES, 4 MB): a bigger file could
# never be placed anyway.
GEN_SUBDIR = "gen"
SANDBOX_GEN = env("WORLDSMITH_SANDBOX_GEN", "/reports/world/gen").rstrip("/")
MAX_FILE_BYTES = int(env("WORLDSMITH_MAX_FILE_BYTES", str(4 * 1024 * 1024)))
MAX_SOURCE_BYTES = 256 * 1024  # a generator script worth showing on the gallery
GEN_KEEP = int(env("WORLDSMITH_GEN_KEEP", "100"))  # newest N spec files kept in gen/

# build_from_code (docs/world.md "Code mode: build_from_code"): the script runs
# in the worldgen-runner container on an internal-only compose network, which
# stops it after RUN_TIMEOUT_S. place=true places only from PLACE_MIN_SCORE up
# (or with force=true) -- below GOOD_SCORE, the bar the skill iterates towards,
# so a build that is fine but not great still lands after its fix rounds.
RUNNER_URL = env("WORLDSMITH_RUNNER_URL", "http://worldgen-runner:8773").rstrip("/")
RUN_TIMEOUT_S = int(env("WORLDSMITH_RUN_TIMEOUT_S", "60"))
# Meaning numbers (meaning.py): the CLIP text tower on snibbly's vision-mcp
# embeds the build's intent words. Empty = off (all numbers 0).
MEANING_URL = env("WORLDSMITH_MEANING_URL", "http://192.168.0.19:8097/embed").strip()
MEANING_TIMEOUT_S = float(env("WORLDSMITH_MEANING_TIMEOUT_S", "30"))
# draw_object's reads-as check (docs/world.md "Object mode: reads-as check"):
# snibbly's vision-mcp scores the preview's views against labels with CLIP.
# Empty = off. Defaults to the same host as the meaning numbers.
READS_AS_URL = env("WORLDSMITH_READS_AS_URL", MEANING_URL.rsplit("/", 1)[0] + "/reads_as" if MEANING_URL else "").strip()
READS_AS_TIMEOUT_S = float(env("WORLDSMITH_READS_AS_TIMEOUT_S", "45"))
PLACE_MIN_SCORE = int(env("WORLDSMITH_PLACE_MIN_SCORE", "5"))
# What a generator may import from worldgen: the toolkit's own modules. The
# reference recipes and the preset modules they replaced are refused before
# anything runs (and aren't in the runner image either).
TOOLKIT_MODULES = frozenset({"spec", "geometry", "blob", "lsystem", "noise", "grid", "color", "accel", "sdf", "vibe", "fractal",
                             "objects"})
# The MCP port refuses requests from these hosts' addresses: the runner shares
# a network with worldsmith, and the agent's generator code must not call the
# build tools itself (it could place things with no preview, no budget sense).
DENY_HOSTS = [h.strip() for h in env("WORLDSMITH_DENY_HOSTS", "worldgen-runner").split(",") if h.strip()]

MAX_CREATES_PER_HOUR = int(env("WORLDSMITH_MAX_CREATES_PER_HOUR", "30"))
# Nightly-eval junk: assets named eval_* that worldsmith built are hard-deleted
# this long after it first saw them (docs/hermes.md "Nightly eval").
# The town (docs/world/town.md): the world whose document has a "town" part.
# draw_object(lot=...) builds there. Empty = no town.
TOWN = env("WORLDSMITH_TOWN", "").strip()

EVAL_PREFIX = "eval_"
EVAL_TTL_S = float(env("WORLDSMITH_EVAL_TTL_S", "3600"))

# Tests swap this for an httpx.MockTransport.
TRANSPORT: httpx.BaseTransport | None = None


def _client(base, timeout):
    return httpx.Client(base_url=base, timeout=timeout, transport=TRANSPORT)


# ---------------------------------------------------------------- spec help

CHEATSHEET = """\
SPEC (JSON object; axes +Y up, +Z front, +X right, metres):
{"name": "my_thing",               # a-z 0-9 _ - , max 40, unique
 "role": "decoration",             # free text: building/plant/prop/decoration...
 "placement": {"near": "plaza", "offset": [3, 0, 2], "rotate_y": 0},
 "parts": [                        # up to 256; buildings 8-20+; any size 0.02..60 m
  {"id": "base", "shape": "box", "size": [0.6, 0.2, 0.6], "color": "#6f6f6f"},
  {"id": "upper", "shape": "cylinder", "radius": 0.2, "height": 1.0, "color": "#2e86c1",
   "attach": {"to": "base", "anchor": "top"}}],
 "physics": {"body": "static", "material": "stone"}}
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
SCALE: a person is 1.8 m, a door 2 m, a house 4-8 m, a crate 1 m.
MORE SHAPES (spec v2): mesh, extrude (polygon or ASCII grid), lathe, tube,
  instances (5000 copies), repeat. Anything repetitive, mathematical or
  organic: CODE MODE -- write your own Python generator with the
  world-builder skill's worldgen toolkit (geometry tools; it has no
  ready-made objects) and pass it to mcp__worldsmith__build_from_code(name,
  code, intent, brief): it runs, validates, previews and critiques in one
  call (place=true places it too).
FROM SCRATCH: design every asset yourself. Never copy another asset's spec
  or geometry: a spec reusing geometry of an asset you didn't build is
  refused."""

server = MCPServer("worldsmith", instructions=(
    "Builds in the household's 3D world "
    f"({WORLD_PUBLIC_URL}). FIRST load the card: skill_view(\"world-builder\"). A named THING (cottage, "
    "pet, vehicle, people, plant, furniture): mcp__worldsmith__draw_object, flat side/front/top outlines "
    "YOU draw per part (JSON, metres, faces +x), carved into a low-poly object. A feeling: YOUR OWN maths, "
    "mcp__worldsmith__draw_curves (flowing, animated tubes from `def curve(i, s)` + `def radius(i, s)`) or "
    "mcp__worldsmith__build_sdf (one intricate solid from `def sdf(p)`) or mcp__worldsmith__grow_fractal "
    "(self-similar copies from `def motif(s)` + `def child(k, p)`). "
    "The formula language is Python syntax but NOT Python: no `if` blocks "
    "(use `a if c else b`), no lists, ONE `return` as the last line, write 1.0 not 1, t = time (never a "
    "variable). Start the code with `# MEANING:` the request's qualities -> your parameters; draw the "
    "feeling with tubes, never the thing; your intent words also become numbers for your code "
    "(mood_energy ... and meaning(k)); mcp__worldsmith__inspire gives random known geometric ideas to "
    "combine. Fix every error and warning: it is placed only when the "
    "warnings are gone (or on round 4). Call the tools through tool_call with the exact name "
    "mcp__worldsmith__<tool> (tool_search finds them). describe_world gives landmark names for near=; a "
    "free spot is picked for each build. To move or spread pieces use move_asset / spread_assets, never "
    "remove + rebuild; remove_asset / restore_asset undo. There are several worlds: every tool takes world=; "
    "if the user didn't say which, list_worlds and ask. The town: town_plan first. Never use execute_code, a terminal or files "
    "for the world."))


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

# Which world _world() talks to: "" = the default one. Set per tool call, never
# globally: two calls can run at once.
_target = contextvars.ContextVar("worldsmith_world", default="")
WorldArg = Annotated[str, Field(description="which world: a name from list_worlds; empty = the main one")]


@contextlib.contextmanager
def _in_world(world_id):
    tok = _target.set(world_id)
    try:
        yield
    finally:
        _target.reset(tok)


def _slug(text):
    return re.sub(r"[^a-z0-9]+", "", str(text or "").lower())


def _worlds():
    """The world server's list of worlds, or (None, error)."""
    with _in_world(""):
        status, j, _ = _world("GET", "/api/worlds")
    if status != 200:
        return None, _api_error(status, j)
    return (j or {}).get("worlds") or [], None


def _pick_world(world):
    """The id _world() needs for what the user called a world: its id, its
    name, or a part of the name only one world has. (id, None) or (None, error)."""
    want = _slug(world)
    if not want:
        return _target.get(), None
    if want in ("main", "default"):
        return "", None
    worlds, err = _worlds()
    if err:
        return None, err
    hits = ([w for w in worlds if want in (_slug(w["id"]), _slug(w.get("name")))]
            or [w for w in worlds if want in _slug(w.get("name")) or want in _slug(w["id"])])
    if len(hits) != 1:
        names = ", ".join(f'"{w["id"]}" ({w.get("name")})' for w in worlds)
        return None, _err(f'{"no world" if not hits else "more than one world"} matches "{world}"',
                          next=f"ask the user which one: {names}")
    return "" if hits[0].get("default") else hits[0]["id"], None


def _elsewhere(name):
    """Ids of the worlds that have an asset of this name."""
    out = []
    for w in (_worlds()[0] or []):
        with _in_world("" if w.get("default") else w["id"]):
            if _get_spec(name)[0]:
                out.append(w["id"])
    return out


def _any_world(fn):
    """Gives a tool a `world` argument and runs it on that world (without one:
    the default world)."""
    sig = inspect.signature(fn)
    by_name = next(iter(sig.parameters), "") == "name" and "place" not in sig.parameters

    @functools.wraps(fn)
    def call(*args, world="", **kw):
        wid, err = _pick_world(world)
        if err:
            return err if sig.return_annotation is dict else f"FAILED: {err['error']}\nnext: {err.get('next', 'try again')}"
        with _in_world(wid):
            out = fn(*args, **kw)
        if by_name and isinstance(out, dict) and not out.get("ok") and str(out.get("error", "")).startswith("no asset"):
            name = str(kw.get("name") or (args[0] if args else ""))
            if (there := _elsewhere(name)):
                out["next"] = f'"{name}" is in another world: call again with world="{there[0]}"'
        return out

    extra = inspect.Parameter("world", inspect.Parameter.KEYWORD_ONLY, default="", annotation=WorldArg)
    call.__signature__ = sig.replace(parameters=[*sig.parameters.values(), extra])
    call.__annotations__ = {**fn.__annotations__, "world": WorldArg}
    return call


def _world_url():
    return WORLD_PUBLIC_URL + (f"/?world={w}" if (w := _target.get()) else "")


def _world(method, path, body=None, auth=False, timeout=30.0):
    """(status, json-or-None, response). Network errors -> status 0."""
    if (w := _target.get()) and path.startswith("/api/"):
        path = f"/api/worlds/{w}/{path[len('/api/'):]}"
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


# ---------------------------------------------------------------- anti-copy
#
# The agent designs its own assets (docs/world.md "Code mode: tools, not
# templates"). It once rebuilt the showcase Klein bottle triangle for
# triangle -- most likely via get_asset on that asset -- so worldsmith now
# (a) shows full specs only of the agent's own builds and (b) refuses a spec
# whose bulk geometry is stored by an asset the agent didn't build. Bulk
# data is content-addressed: the world server stores any part's bulk fields
# over 1 KB as a blob named by the sha256 of their JSON (server.mjs
# blobText), so the same data gives the same hash whether the copy kept the
# blob ref or pasted the data inline.

BULK_KEYS = ("vertices", "faces", "colors", "face_colors", "items", "of", "grid", "polygon", "profile",
             "curve", "glsl", "frame")  # spec.js BULK_KEYS, same order (it is part of the hashed text)
BLOB_INLINE_MAX = 1024  # server.mjs: smaller data stays inline; too small to be worth guarding


def _js_number_safe(v):
    """Floats that are whole numbers as ints, recursively: JSON.stringify
    writes 2.0 as "2", Python as "2.0", and the hash is of JS's text."""
    if isinstance(v, float) and v.is_integer() and abs(v) < 1e15:
        return int(v)
    if isinstance(v, list):
        return [_js_number_safe(x) for x in v]
    if isinstance(v, dict):
        return {k: _js_number_safe(x) for k, x in v.items()}
    return v


def bulk_hash(part):
    """(sha256 hex, bytes) of a part's bulk fields as the world server would
    store them as a blob, or (None, 0) when it has none."""
    if not isinstance(part, dict):
        return None, 0
    bulk = {k: part[k] for k in BULK_KEYS if k in part}
    if not bulk:
        return None, 0
    text = json.dumps(_js_number_safe(bulk), separators=(",", ":"), ensure_ascii=False).encode()
    return hashlib.sha256(text).hexdigest(), len(text)


def foreign_geometry(world_assets, exclude=None):
    """{geometry hash: asset name} for every asset NOT built by the agent
    (blob refs, and inline bulk data big enough to have been a blob).
    exclude = an asset whose own geometry is fair game (a forced edit of
    that very asset)."""
    out = {}
    for a in world_assets or []:
        if not isinstance(a, dict) or a.get("created_by") == OWNER or a.get("name") == exclude:
            continue
        for p in a.get("parts") or []:
            if isinstance(p, dict) and isinstance(p.get("blob"), str):
                out[p["blob"]] = a.get("name")
                continue
            h, n = bulk_hash(p)
            if h and n > BLOB_INLINE_MAX:
                out[h] = a.get("name")
    return out


def _copy_check(spec, exclude=None):
    """None, or a refusal when the spec reuses another asset's stored
    geometry. Fails open when the world document can't be read (the write
    that follows fails anyway if the server is down)."""
    status, j, _ = _world("GET", "/api/world")
    if status != 200 or not isinstance(j, dict):
        log.info("anti-copy check skipped: GET /api/world -> %s", status)
        return None
    foreign = foreign_geometry(((j.get("world") or {}).get("assets")), exclude)
    if not foreign:
        return None
    errs = []
    for i, p in enumerate((spec or {}).get("parts") or []):
        if not isinstance(p, dict):
            continue
        h = p["blob"] if isinstance(p.get("blob"), str) else bulk_hash(p)[0]
        if h in foreign:
            errs.append(f'parts[{i}] ({p.get("id")}): this geometry is copied from "{foreign[h]}", '
                        "an asset you didn't build")
    if not errs:
        return None
    return {"ok": False, "error": "this spec reuses another asset's geometry: build it yourself",
            "errors": errs, "copied": True,
            "next": ("never copy another asset's spec or geometry. Study the subject, write your own design "
                     "brief, and build the shape from scratch (hand-written parts, or your own generator "
                     "script with the worldgen toolkit)")}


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
            # its brief and generated files go too (the next night's run must
            # generate again); the gallery card stays, marked
            for f in (_brief_path(n), os.path.join(_gen_dir(), f"{n}.spec.json"), os.path.join(_gen_dir(), f"{n}.py")):
                try:
                    os.remove(f)
                except (OSError, TypeError):
                    pass
            _gallery_mark(n, "swept")
    if gone:
        log.info("eval sweep deleted %s", gone)
    return gone


# ---------------------------------------------------------------- previews

_NAME_OK = re.compile(r"^[a-z0-9][a-z0-9_-]{0,39}$")  # spec.js's asset-name rule


def _save_preview(name, png):
    """Write the PNG into the reports dir. Returns (media_line, url, fname) or
    (None, None, None) when the dir isn't writable (previews still work by URL)."""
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
        return None, None, None
    return f"MEDIA:{MEDIA_PREFIX}/{fname}", f"{PREVIEW_PUBLIC_URL}/{fname}", fname


def _prune_previews():
    # the image each gallery card shows is kept whatever its age
    keep = {e.get("image") for e in _gallery_load()}
    files = [os.path.join(PREVIEW_DIR, f) for f in os.listdir(PREVIEW_DIR)
             if f.endswith(".png") and f not in keep]
    if len(files) <= PREVIEW_KEEP:
        return
    files.sort(key=os.path.getmtime)
    for f in files[:-PREVIEW_KEEP]:
        try:
            os.remove(f)
        except OSError:
            pass


def _views(views):
    """views arrive as a list or "front, top" text; empty = the default sheet."""
    if isinstance(views, str):
        views = views.split(",")
    out = [str(v).strip() for v in (views or []) if str(v).strip()]
    return out or list(PREVIEW_VIEWS)


def _render(spec, views, name=None):
    """A contact sheet of `views` from the renderer. Falls back to the world
    server's single-view /api/preview when the renderer can't be reached.
    Returns (png, info, None) or (None, None, error dict)."""
    try:
        with _client(RENDER_URL, 90) as c:
            r = c.post("/render", json={"spec": spec, "size": PREVIEW_SIZE, "views": views})
        if r.status_code == 200:
            return r.content, _info(r), None
        if r.status_code in (400, 422):  # a spec the page can't draw, or a bad view name
            try:
                msg = r.json().get("error")
            except ValueError:
                msg = None
            return None, None, _err(f"preview failed: {msg or r.status_code}")
        if r.status_code == 429:
            return None, None, _err("renderer busy; wait a few seconds and call render_preview again")
        log.warning("renderer HTTP %s; falling back to the single-view preview", r.status_code)
    except httpx.HTTPError as e:
        log.warning("renderer unreachable at %s (%s); falling back to the single-view preview", RENDER_URL, e)
    if name:
        status, j, r = _world("GET", f"/api/preview/{name}?size=512", timeout=90)
    else:
        if (t := _need_token()):
            return None, None, t
        status, j, r = _world("POST", "/api/preview?size=512", spec, auth=True, timeout=90)
    if status != 200 or r is None:
        return None, None, _api_error(status, j)
    info = _info(r)
    info["note"] = "single 3/4 view (multi-view renderer unreachable)"
    return r.content, info, None


def _info(r):
    try:
        return json.loads(r.headers.get("x-preview-info") or "{}")
    except ValueError:
        return {}


# ---------------------------------------------------------------- briefs + gallery
#
# A design brief (the model's 3-5 lines of concept, silhouette, palette, scale,
# details) is kept next to the previews as <name>.brief.json, so a later "make
# it taller" keeps the original intent and the critique judges against it.
# gallery.json + index.html list recent builds on the reports nginx
# (PREVIEW_PUBLIC_URL/), regenerated on every preview/place/update/remove.

GALLERY_JSON = "gallery.json"


def _brief_path(name):
    if not _NAME_OK.match(name or ""):
        return None
    return os.path.join(PREVIEW_DIR, f"{name}.brief.json")


def _write_json(path, data):
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8", newline="\n") as f:
        json.dump(data, f, ensure_ascii=False, indent=1)
    os.replace(tmp, path)


def save_brief(name, brief, intent=""):
    p = _brief_path(name)
    if not p or not (brief or "").strip():
        return
    try:
        os.makedirs(PREVIEW_DIR, exist_ok=True)
        _write_json(p, {"name": name, "brief": brief.strip()[:1200], "intent": (intent or "").strip()[:200],
                        "at": _now_iso()})
    except OSError as e:
        log.warning("brief not saved: %s", e)


def load_brief(name):
    p = _brief_path(name)
    try:
        with open(p, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError, TypeError):
        return {}


def _now_iso():
    return datetime.now().astimezone().isoformat(timespec="seconds")


def _gallery_load():
    try:
        with open(os.path.join(PREVIEW_DIR, GALLERY_JSON), encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, list) else []
    except (OSError, ValueError):
        return []


def gallery_record(name, replace=(), **fields):
    """Update the gallery card for `name` (newest first) and rewrite
    index.html. A None field keeps the card's old value, unless the key is in
    `replace` (a new preview without a critique must not keep the last
    score). Fail-soft: a read-only dir just means no gallery."""
    if not _NAME_OK.match(name or ""):
        return
    with _lock:
        try:
            items = _gallery_load()
            old = next((e for e in items if e.get("name") == name), {})
            items = [e for e in items if e.get("name") != name]
            new = {k: v for k, v in fields.items() if v is not None or k in replace}
            entry = {**old, **new, "name": name, "at": _now_iso()}
            items.insert(0, entry)
            items = items[:GALLERY_KEEP]
            os.makedirs(PREVIEW_DIR, exist_ok=True)
            _write_json(os.path.join(PREVIEW_DIR, GALLERY_JSON), items)
            tmp = os.path.join(PREVIEW_DIR, "index.html.tmp")
            with open(tmp, "w", encoding="utf-8", newline="\n") as f:
                f.write(render_gallery(items))
            os.replace(tmp, os.path.join(PREVIEW_DIR, "index.html"))
        except OSError as e:
            log.warning("gallery not updated: %s", e)


def render_gallery(items):
    """Static HTML, one card per asset. Everything the model wrote is escaped
    (this page is on the reports origin)."""
    e = html.escape
    cards = []
    for it in items:
        name = it.get("name", "")
        status = it.get("status") or "preview"
        score = it.get("score")
        # red below 5, amber 5-6, green from GOOD_SCORE (the skill's bar)
        badge = (f'<span class="score s{0 if score < 5 else 1 if score < GOOD_SCORE else 2}">{int(score)}/10</span>'
                 if isinstance(score, (int, float)) else '<span class="score">no score</span>')
        img = (f'<a href="{e(it["image"])}"><img loading="lazy" src="{e(it["image"])}" alt="{e(name)}"></a>'
               if it.get("image") else '<div class="noimg">no preview</div>')
        probs = "".join(f"<li>{e(str(p))}</li>" for p in (it.get("problems") or [])[:3])
        links = [f'<a href="{e(WORLD_PUBLIC_URL)}/">world</a>']
        if it.get("source"):  # code mode: the script that generated it
            links.append(f'<a href="{e(it["source"])}">generator</a>')
        if status in ("placed", "updated"):
            links.append(f'<a href="{e(WORLD_PUBLIC_URL)}/preview.html?name={e(name)}'
                         '&amp;views=front,three_quarter,top">3D views</a>')
        cards.append(f"""<article class="card">
{img}
<div class="meta"><h2>{e(name)}</h2>{badge}<span class="status {e(status)}">{e(status)}</span>{'<span class="status eval">eval</span>' if name.startswith(EVAL_PREFIX) else ''}</div>
<p class="intent">{e(it.get("intent") or "")}</p>
{f'<pre class="brief">{e(it["brief"])}</pre>' if it.get("brief") else ''}
{f'<ul class="problems">{probs}</ul>' if probs else ''}
<p class="foot">{e(str(it.get("at", ""))[:16].replace("T", " "))} · preview round {int(it.get("rounds") or 0)} · {" · ".join(links)}</p>
</article>""")
    body = "\n".join(cards) or "<p>Nothing built yet.</p>"
    return f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>World builds by Hermes</title>
<style>
body {{ margin: 0; padding: 16px; font: 14px system-ui, sans-serif; background: #f2f4f6; color: #1d2329; }}
h1 {{ font-size: 20px; margin: 0 0 4px; }} .sub {{ color: #5b6570; margin: 0 0 16px; }}
.grid {{ display: grid; grid-template-columns: repeat(auto-fill, minmax(min(100%, 560px), 1fr)); gap: 14px; align-items: start; }}
.card {{ background: #fff; border-radius: 8px; overflow: hidden; box-shadow: 0 1px 3px rgba(0,0,0,.12); }}
.card img {{ display: block; width: 100%; height: auto; background: #e9edf1; }}
.noimg {{ padding: 40px; text-align: center; color: #8a939c; background: #e9edf1; }}
.meta {{ display: flex; align-items: center; gap: 8px; padding: 10px 12px 0; flex-wrap: wrap; }}
.meta h2 {{ font-size: 16px; margin: 0; margin-right: auto; }}
.score, .status {{ font-size: 12px; padding: 2px 8px; border-radius: 10px; background: #e3e7eb; }}
.score.s0 {{ background: #f8d7da; }} .score.s1 {{ background: #fff3cd; }} .score.s2 {{ background: #d4edda; }}
.status.placed, .status.updated {{ background: #cfe2ff; }} .status.removed {{ background: #eee; color: #888; }}
.intent {{ margin: 6px 12px; font-weight: 600; }}
.brief {{ margin: 6px 12px; white-space: pre-wrap; font: 13px/1.4 system-ui, sans-serif; color: #39424b; }}
.problems {{ margin: 6px 12px 6px 28px; padding: 0; color: #8a3b12; font-size: 13px; }}
.foot {{ margin: 8px 12px 12px; color: #6b747d; font-size: 12px; }}
</style></head><body>
<h1>World builds by Hermes</h1>
<p class="sub">Newest first. Contact sheets are the worldsmith previews with the vision model's score; regenerated on every preview and placement.</p>
<div class="grid">
{body}
</div>
</body></html>
"""


# ---------------------------------------------------------------- critique

def _vlm_chat(content, max_tokens):
    """One request to the vision model; JSON-mode first, and once more without
    response_format if the door rejects it. Returns (text, error)."""
    if not VLM_API_KEY:
        return None, "critique off (VLM_API_KEY not set)"
    body = {"model": VLM_MODEL, "temperature": 0.1, "max_tokens": max_tokens,
            "response_format": {"type": "json_object"},
            "messages": [{"role": "user", "content": content}]}
    try:
        with _client(VLM_URL, VLM_TIMEOUT) as c:
            r = c.post("/chat/completions", json=body, headers={"Authorization": f"Bearer {VLM_API_KEY}"})
            if r.status_code == 400:  # an older/other backend without JSON mode
                body.pop("response_format")
                r = c.post("/chat/completions", json=body, headers={"Authorization": f"Bearer {VLM_API_KEY}"})
        r.raise_for_status()
        text = (r.json()["choices"][0]["message"]["content"] or "").strip()
        return (text or None), (None if text else "vision model returned nothing")
    except (httpx.HTTPError, ValueError, KeyError, IndexError, TypeError) as e:
        log.warning("vision model call failed: %s", e)
        first = str(e).splitlines()[0] if str(e) else ""
        return None, f"critique unavailable ({type(e).__name__}: {first[:120]})"


def _image_part(png):
    return {"type": "image_url", "image_url": {"url": "data:image/png;base64," + base64.b64encode(png).decode()}}


def _first_json_object(text):
    """The first {...} in a reply that may wrap it in prose, a ```json fence
    or a <think> block. None if there is none."""
    text = re.sub(r"<think>.*?</think>", "", text or "", flags=re.S)
    dec = json.JSONDecoder()
    for m in re.finditer(r"\{", text):
        try:
            obj, _ = dec.raw_decode(text, m.start())
        except ValueError:
            continue
        if isinstance(obj, dict):
            return obj
    return None


def _score(v):
    """7, 7.5, "7", "7/10" -> 1..10 int; anything else None."""
    if isinstance(v, bool):
        return None
    if isinstance(v, str):
        m = re.match(r"\s*(\d+(?:\.\d+)?)", v)
        v = float(m.group(1)) if m else None
    if isinstance(v, (int, float)):
        return max(1, min(10, round(v)))
    return None


def _str_list(v, n=4):
    if isinstance(v, str):
        v = [x for x in re.split(r"\n|;\s", v) if x.strip()]
    if not isinstance(v, list):
        return []
    return [re.sub(r"^\s*[-*\d.)]+\s*", "", str(x)).strip()[:180] for x in v if str(x).strip()][:n]


def parse_critique(text):
    """The vision model's reply -> {score, matches_intent, problems, fixes}.
    Free text that isn't JSON still comes back (as `raw`), with score None, so
    a chatty reply is never thrown away."""
    obj = _first_json_object(text)
    if obj is None:
        return {"score": None, "matches_intent": None, "problems": [], "fixes": [], "raw": (text or "").strip()[:600]}
    mi = obj.get("matches_intent")
    if isinstance(mi, str):
        mi = {"true": True, "yes": True, "false": False, "no": False}.get(mi.strip().lower())
    return {"score": _score(obj.get("score")),
            "matches_intent": mi if isinstance(mi, bool) else None,
            "problems": _str_list(obj.get("problems")),
            "fixes": _str_list(obj.get("fixes"))}


def critique_text(c):
    """Compact text for the agent: one line per field, no JSON to re-parse."""
    if c.get("raw") is not None:
        return c["raw"]
    head = f"score {c['score']}/10" if c.get("score") else "no score"
    if c.get("matches_intent") is not None:
        head += f"; looks like the intent: {'yes' if c['matches_intent'] else 'no'}"
    lines = [head]
    if c.get("problems"):
        lines.append("problems: " + " | ".join(c["problems"]))
    if c.get("fixes"):
        lines.append("fixes: " + " | ".join(c["fixes"]))
    return "\n".join(lines)


def _sheet_words(info):
    views = info.get("views")
    grid = info.get("grid")
    size = info.get("size")
    what = (f"a contact sheet of ONE model from {len(views)} labelled views ({', '.join(views)}; "
            "the top view has the front at the bottom)" if views else
            "a render of ONE model seen from the front-right and slightly above")
    return (f"{what}. It is a low-poly model built from simple primitive shapes, standing on a grey "
            f"ground grid{f' (one grid cell = {grid} m)' if grid else ''}"
            f"{f'; overall size width x height x depth = {size} m' if size else ''}. Front = +Z.")


CRITIQUE_RUBRIC = (
    "Judge it against the intent (and the brief, if there is one). Check: does it read as the intended thing at a "
    "glance; parts floating in the air or detached; parts sunk or hidden inside others; proportions "
    "and real-world scale; an obvious missing feature; colour harmony; and is it plain or boring "
    "(too few parts, no secondary detail such as trims, bases, caps, windows, railings).\n"
    "Reply with ONLY a JSON object, no prose:\n"
    '{"score": <integer 1-10: 1 unrecognisable, 4 recognisable but crude or broken, 7 good and '
    'clearly matches the brief, 9 impressive>, "matches_intent": <true or false>, '
    '"problems": [<up to 4 short concrete problems, naming the part and the view>], '
    '"fixes": [<up to 4 short concrete changes: what to add, move, resize or recolour>]}')


def vlm_critique(png, intent, info, brief=""):
    """Ask the VLM to score the render against `intent` (+ the brief).
    Returns (critique dict, error); dict None when skipped/failed. Never raises."""
    prompt = (
        "You are the art director for a cheerful low-poly game world, reviewing one model.\n"
        f"The image is {_sheet_words(info)}\n"
        f"Intent: {intent}\n"
        + (f"Designer's brief:\n{brief.strip()}\n" if (brief or "").strip() else "")
        + CRITIQUE_RUBRIC)
    text, err = _vlm_chat([{"type": "text", "text": prompt}, _image_part(png)], max_tokens=400)
    if text is None:
        return None, err
    return parse_critique(text), None


def vlm_compare(pngs, intent, info, brief=""):
    """Ask the VLM which candidate best matches the intent. Returns
    ({best: index, scores: [..], reasons}, error)."""
    labels = [chr(ord("A") + i) for i in range(len(pngs))]
    content = [{"type": "text", "text": (
        "You are the art director for a cheerful low-poly game world. Below are "
        f"{len(pngs)} candidate designs ({', '.join(labels)}) for the same model; each image is "
        f"{_sheet_words(info)}\nIntent: {intent}\n"
        + (f"Designer's brief:\n{brief.strip()}\n" if (brief or "").strip() else "")
        + "Pick the candidate that best matches the intent and brief and looks most finished "
        "(nothing floating or sunk, good proportions, cohesive colours, secondary detail).")}]
    for lab, png in zip(labels, pngs):
        content += [{"type": "text", "text": f"Candidate {lab}:"}, _image_part(png)]
    content.append({"type": "text", "text": (
        'Reply with ONLY a JSON object: {"best": "<letter>", "scores": {"A": <1-10>, ...}, '
        '"reasons": "<one or two sentences>", "problems_of_best": [<up to 3 short problems>]}')})
    text, err = _vlm_chat(content, max_tokens=300)
    if text is None:
        return None, err
    obj = _first_json_object(text) or {}
    best = str(obj.get("best") or "").strip().upper()[:1]
    scores = obj.get("scores") if isinstance(obj.get("scores"), dict) else {}
    out = {"best": labels.index(best) if best in labels else None,
           "scores": [_score(scores.get(lab)) for lab in labels],
           "reasons": str(obj.get("reasons") or "").strip()[:400] or None,
           "problems_of_best": _str_list(obj.get("problems_of_best"), 3)}
    if out["best"] is None and any(out["scores"]):  # no letter but scores: take the top one
        out["best"] = max(range(len(labels)), key=lambda i: out["scores"][i] or 0)
    if out["best"] is None:
        return None, "vision model gave no usable pick"
    return out, None


# ---------------------------------------------------------------- tools

def spec_reference() -> dict:
    """The asset spec format with a worked example. Read it before writing
    your first spec in a conversation."""
    return {"cheatsheet": CHEATSHEET, "world": WORLD_PUBLIC_URL}


@server.tool()
def list_worlds() -> dict:
    """The worlds there are, with how much stands in each. Every tool here
    takes world="<id or name>". If the user didn't say which world, show them
    this list and ask."""
    worlds, err = _worlds()
    if err:
        return err
    return {"ok": True, "worlds": [
        {"id": w["id"], "name": w.get("name"), "assets": w.get("assets"), "removed": w.get("removed"),
         "landmarks": w.get("landmarks"), "link": WORLD_PUBLIC_URL + ("" if w.get("default") else f"/?world={w['id']}"),
         **({"main": True} if w.get("default") else {}),
         **({"town": "yours to grow: call town_plan first"} if w["id"] == TOWN else {})}
        for w in worlds]}


@server.tool()
@_any_world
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
                  "New builds get a free spot by their landmark on their own. To move a piece use "
                  "move_asset (spread_assets un-stacks all of them): never remove and rebuild it. "
                  "'yours' = you built it (you may rebuild/remove it)."),
    }


@server.tool()
@_any_world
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


SUMMARY_KEYS = ("parts", "triangles", "instances", "drawn_triangles", "body", "at", "size", "bbox")


@server.tool()
@_any_world
def get_asset(name: str, force: bool = False) -> dict:
    """One asset you built: its spec and the intent it was built from (to
    change it, call draw_curves / build_sdf again with the same name). An
    asset you did NOT build: a summary only (role, size, part and triangle
    counts) -- never copy other assets, build your own."""
    status, j, _ = _world("GET", f"/api/assets/{name}")
    if status != 200:
        return _api_error(status, j)
    spec = (j or {}).get("spec") or {}
    yours = spec.get("created_by") == OWNER
    removed = {"removed": True} if spec.get("destroyed") else {}
    if not yours and not force:
        summ = (j or {}).get("summary") or {}
        return {"ok": True, "name": name, "yours": False, "role": spec.get("role"),
                "created_by": spec.get("created_by") or "hand-made / part of the original world",
                "summary": {k: summ[k] for k in SUMMARY_KEYS if summ.get(k) is not None}
                or {"parts": len(spec.get("parts") or [])},
                **removed,
                "note": ("not built by you, so its spec isn't shown: never copy another asset's spec or "
                         "geometry -- design your own from scratch.")}
    b = load_brief(name)
    out = {"ok": True, "spec": spec, "yours": yours, **removed,
           **({"brief": b["brief"], "intent": b.get("intent")} if b.get("brief") else {})}
    if not yours:
        out["note"] = ("shown because force=true: edit it only to send back with update_asset(name, spec, "
                       "force=true) for this same asset. Reusing its parts or geometry in another asset is "
                       "refused.")
    return out


def validate_spec(spec: dict[str, Any] | str) -> dict:
    """Check an asset spec without placing it. Returns ok, or a list of errors
    to fix (fix ALL, then validate again), plus its size."""
    spec, e = _parse_spec(spec)
    if e:
        return _err(e)
    spec.setdefault("created_by", OWNER)
    if (c := _copy_check(spec)):
        return c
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


def _gallery_get(name):
    return next((e for e in _gallery_load() if e.get("name") == name), {})


def _gallery_mark(name, status):
    """Status change for an asset already on the gallery (seed assets and
    other hand-made ones never get a card from an update/remove)."""
    if _gallery_get(name):
        gallery_record(name, status=status)


def _next_step(media, score, rounds, critiqued=True, code=None):
    """What the agent should do next. code = the asset name when the spec came
    from a generator script (code mode): fixes go into the script, not JSON."""
    show = ("copy the image value (MEDIA:...) onto its own line in your reply so the user sees the "
            "picture; " if media else "give the user the url; ")
    place = f'place_from_file(name="{code}")' if code else "place_asset"
    if not critiqued:
        return show + f"no critique this time: ask the user to confirm, then {place} (or place it if they said just build it)"
    if score is not None and score < GOOD_SCORE and rounds < 3:
        fix = (f"edit your script {SANDBOX_GEN}/{code}.py to apply the fixes (keep the brief), run it again "
               f'with python3, then preview_from_file(name="{code}") with the same brief' if code else
               "apply the fixes to the spec (keep the brief), validate_spec, then render_preview again with "
               "the same brief")
        return (show + f"score {score}/10 is below {GOOD_SCORE}: {fix}. This was preview "
                f"{rounds}; stop after preview 3 (2 fix rounds) and show the best one")
    if score is not None and score < GOOD_SCORE:
        return show + ("that was the last fix round: show the picture, say in one line what is still off, "
                       "then ask the user to confirm (or place it if they said just build it)")
    return (show + "relay the critique in a line or two; "
            + ("it scores well: " if score is not None else
               f"if it names real problems, fix the {'script' if code else 'spec'} (at most 2 rounds), else ")
            + f"ask the user to confirm, then {place} (or place it if they said just build it)")


def render_preview(spec: dict[str, Any] | str | None = None, name: str = "",
                   intent: str = "", brief: str = "", views: list[str] | str | None = None,
                   critique: bool = True, subject: str = "") -> dict:
    """Render a contact sheet (front, 3/4 and top views in one picture) of a
    spec before placing it, or of a placed asset by name, and get a vision
    model's scored critique. Put the returned `image` line (MEDIA:...) on its
    own line in your reply so the user sees the picture. intent = what it
    should look like ("a weathered stone fountain"); brief = your 3-5 line design brief
    (concept, silhouette, palette, scale, details) -- it is saved with the
    asset and reused for later edits. views: optional, e.g. "front,side,back,top"."""
    t0 = time.monotonic()
    if spec is not None and spec != "" and spec != {}:
        spec, e = _parse_spec(spec)
        if e:
            return _err(e)
        spec.setdefault("created_by", OWNER)
        if (c := _copy_check(spec)):
            return c
        # validate first: the world server's errors are written for a model,
        # the renderer's are not
        status, j, _ = _world("POST", "/api/validate", spec)
        if status != 200:
            return _api_error(status, j)
        if not j.get("ok"):
            return {"ok": False, "error": "spec is invalid", "errors": j.get("errors", []),
                    "next": "fix every error, then call render_preview again"}
        label, by_name = spec.get("name") or "preview", None
    elif name:
        spec, err = _get_spec(name)
        if err:
            return err
        label, by_name = name, name
    else:
        return _err("pass spec (an unsaved spec) or name (a placed asset)")

    stored = load_brief(label)
    if brief.strip():
        save_brief(label, brief, intent or stored.get("intent", ""))
    else:
        brief = stored.get("brief", "")
    intent = intent or stored.get("intent", "")

    png, info, err = _render(spec, _views(views), by_name)
    if err:
        return err
    t_render = time.monotonic() - t0
    media, url, fname = _save_preview(label, png)
    want = intent or " ".join(x for x in ((spec or {}).get("role"), label.replace("_", " ")) if x)
    if critique:
        crit, cerr = vlm_critique(png, want, info, brief)
    else:
        crit, cerr = None, None
    t_total = time.monotonic() - t0

    old = _gallery_get(label)
    if by_name:
        rounds = int(old.get("rounds") or 0)
    else:
        # an edit of a placed asset (or a new build reusing a swept eval name)
        # starts counting again
        fresh = old.get("status") in ("placed", "updated", "removed", "swept")
        rounds = 1 if fresh else int(old.get("rounds") or 0) + 1
    score = crit.get("score") if crit else None
    # the gallery is for Hermes's builds: a look at a seed asset gets no card
    if fname and (not by_name or (spec or {}).get("created_by") == OWNER):
        gallery_record(label, image=fname, intent=want, brief=brief or None, rounds=rounds,
                       score=score, matches_intent=crit.get("matches_intent") if crit else None,
                       problems=crit.get("problems") if crit else None,
                       status=old.get("status") if by_name else "preview", spec_hash=_spec_hash(spec),
                       previewed_at=_now_iso(), replace=("score", "matches_intent", "problems", "brief"))

    out = {"ok": True, "size_m": info.get("size"), "parts": info.get("parts"),
           "views": info.get("views") or ["three_quarter"]}
    if info.get("note"):
        out["note"] = info["note"]
    if media:
        out["image"] = media
        out["url"] = url
    elif by_name:
        out["url"] = f"{WORLD_PUBLIC_URL}/api/preview/{by_name}"
    out["critique"] = critique_text(crit) if crit else None
    if crit:
        out["score"] = score
    if cerr and critique:
        out["critique_note"] = cerr
    if subject:
        ranked, rerr = reads_as(png, info, subject)
        if ranked:
            out["reads_as"] = ranked
            w = reads_as_warning(ranked, subject, BUILDING_LABELS if _in_town() else ())
            if w:
                out["reads_as_warning"] = w
        else:
            out["reads_as_note"] = f"reads-as check skipped: {rerr}"
    if brief and not stored.get("brief") == brief:
        out["brief_saved"] = True
    out["preview_round"] = rounds
    out["took_s"] = {"render": round(t_render, 1), "total": round(t_total, 1)}
    out["next"] = _next_step(media, score, rounds, critiqued=crit is not None)
    return out


def compare_previews(candidates: list[dict[str, Any] | str], intent: str, brief: str = "") -> dict:
    """Best-of-N: render 2-3 alternative specs for the SAME request and let
    the vision model pick the one that best matches intent (+ brief), with
    reasons and a score per candidate. Slower than render_preview (one sheet
    per candidate); use it when you have genuinely different designs."""
    if not isinstance(candidates, list) or not 2 <= len(candidates) <= MAX_CANDIDATES:
        return _err(f"candidates must be a list of 2-{MAX_CANDIDATES} specs")
    t0 = time.monotonic()
    specs, sheets, info = [], [], {}
    for i, c in enumerate(candidates):
        lab = chr(ord("A") + i)
        spec, e = _parse_spec(c)
        if e:
            return _err(f"candidate {lab}: {e}")
        spec.setdefault("created_by", OWNER)
        if (c := _copy_check(spec)):
            return {**c, "error": f"candidate {lab}: {c['error']}"}
        status, j, _ = _world("POST", "/api/validate", spec)
        if status != 200:
            return _api_error(status, j)
        if not j.get("ok"):
            return {"ok": False, "error": f"candidate {lab} is invalid", "errors": j.get("errors", []),
                    "next": "fix every error in that candidate, then call compare_previews again"}
        png, info, err = _render(spec, list(PREVIEW_VIEWS))
        if err:
            return {**err, "error": f"candidate {lab}: {err.get('error')}"}
        specs.append(spec)
        sheets.append(png)
    pick, cerr = vlm_compare(sheets, intent, info, brief)
    rows = []
    for i, (spec, png) in enumerate(zip(specs, sheets)):
        media, url, fname = _save_preview(f"{spec.get('name') or 'candidate'}-{chr(ord('a') + i)}", png)
        rows.append({"label": chr(ord("A") + i), "name": spec.get("name"), "image": media, "url": url,
                     "file": fname, "score": pick["scores"][i] if pick else None})
    out = {"ok": True, "candidates": [{k: v for k, v in r.items() if k != "file" and v is not None} for r in rows],
           "took_s": round(time.monotonic() - t0, 1)}
    if pick is None:
        out["best"] = None
        out["critique_note"] = cerr
        out["next"] = ("no pick from the vision model: show the user the candidate images (each MEDIA "
                       "line on its own line) and let them choose")
        return out
    b = rows[pick["best"]]
    out["best"] = b["label"]
    out["reasons"] = pick["reasons"]
    if pick["problems_of_best"]:
        out["problems_of_best"] = pick["problems_of_best"]
    if brief.strip() and b["name"]:
        save_brief(b["name"], brief, intent)
    if b["file"] and b["name"]:
        gallery_record(b["name"], image=b["file"], intent=intent, brief=brief or None, score=b["score"],
                       problems=pick["problems_of_best"] or None, status="preview", previewed_at=_now_iso(),
                       rounds=int(_gallery_get(b["name"]).get("rounds") or 0) + 1)
    out["next"] = (f"candidate {b['label']} wins: put its image line on its own line in your reply with "
                   "the reasons in one line; continue with THAT spec (fix its problems, render_preview, "
                   "then place_asset)")
    return out


def place_asset(spec: dict[str, Any] | str) -> dict:
    """Add a new asset to the world (it appears live for everyone). Validate
    and preview first. Fails if the name is taken."""
    spec, e = _parse_spec(spec)
    if e:
        return _err(e)
    if (t := _need_token()):
        return t
    spec["created_by"] = OWNER
    if (c := _copy_check(spec)):
        return c
    if (b := _take_create_budget()):
        return b
    status, j, _ = _world("POST", "/api/assets", spec, auth=True)
    if status == 201:
        if str(spec.get("name", "")).startswith(EVAL_PREFIX):
            with _lock:
                _eval_seen.setdefault(spec["name"], time.time())
        gallery_record(j["name"], status="placed")
        return {"ok": True, "name": j["name"], "summary": j.get("summary"),
                "world": _world_url(),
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
    # its own geometry may stay (a forced edit of that very asset); nobody else's
    if (c := _copy_check(spec, exclude=name)):
        return c
    spec["name"] = spec.get("name") or name
    # provenance is the original creator's: a forced edit of a seed asset
    # doesn't make it "yours" (the next edit needs force again)
    spec.pop("created_by", None)
    if cur.get("created_by"):
        spec["created_by"] = cur["created_by"]
    spec.pop("destroyed", None)
    status, j, _ = _world("PUT", f"/api/assets/{name}", spec, auth=True)
    if status == 200:
        _gallery_mark(name, "updated")
        return {"ok": True, "name": name, "summary": j.get("summary")}
    return _api_error(status, j)


@server.tool()
@_any_world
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
        _gallery_mark(name, "removed")
        return {"ok": True, "name": name, "restorable": True,
                "next": "restore_asset brings it back if the user changes their mind"}
    return _api_error(status, j)


@server.tool()
@_any_world
def restore_asset(name: str) -> dict:
    """Bring back a removed or shot-to-pieces asset."""
    if (t := _need_token()):
        return t
    status, j, _ = _world("POST", f"/api/assets/{name}/restore", auth=True)
    if status == 200:
        if _gallery_get(name).get("status") == "removed":
            _gallery_mark(name, "placed")
        return {"ok": True, "name": name, "restored": j.get("restored"),
                **({"note": "it was standing already"} if j.get("restored") is False else {})}
    return _api_error(status, j)


# ---------------------------------------------------------------- where things go
# docs/world.md "Where things go". Two failures from the 2026-12-03 Telegram
# session: every build defaulted to the same spot by the plaza, so pieces
# piled up inside each other; and asked to "spread them out" the agent had no
# way to move anything, so it removed seven pieces and failed to rebuild
# them. So: a build without an offset gets a free spot picked here, and a
# piece can be moved (one, or every overlapping one) without rebuilding it.
# All of it is footprint arithmetic on /api/describe: axis-aligned boxes on
# the ground plane, landmark discs kept clear.

PLACE_GAP = float(env("WORLDSMITH_PLACE_GAP", "2"))  # clear metres between two footprints
WORLD_HALF = 200.0  # spec.js LIMITS.world: |x|, |z| of a placement
RING_STEP = 2.0  # the search walks outward in rings this far apart


def _rect(a):
    """[x0, z0, x1, z1, y0, y1]: the ground footprint of a describe / summary
    entry, and how high it reaches."""
    b = a.get("bbox") or {}
    if b.get("min") and b.get("max"):
        return [b["min"][0], b["min"][2], b["max"][0], b["max"][2], b["min"][1], b["max"][1]]
    at, size = a.get("at") or [0, 0, 0], a.get("size") or [1, 1, 1]
    return [at[0] - size[0] / 2, at[2] - size[2] / 2, at[0] + size[0] / 2, at[2] + size[2] / 2,
            at[1], at[1] + size[1]]


def _centre(r):
    return [(r[0] + r[2]) / 2, (r[1] + r[3]) / 2]


def _touch(r, o, gap):
    """Do two footprints come within `gap` metres? A piece hanging clear
    above another (someone raised it) does not touch it."""
    if len(r) > 4 and len(o) > 4 and not (r[4] < o[5] + gap and o[4] < r[5] + gap):
        return False
    return r[0] < o[2] + gap and o[0] < r[2] + gap and r[1] < o[3] + gap and o[1] < r[3] + gap


def _in_disc(r, c, rad):
    dx, dz = max(r[0] - c[0], 0.0, c[0] - r[2]), max(r[1] - c[1], 0.0, c[1] - r[3])
    return dx * dx + dz * dz < rad * rad


def free_spot(hw, hd, centre, rects, discs, start_r=0.0, gap=PLACE_GAP, yr=(), ok=None):
    """The footprint centre [x, z] closest to `centre` (from start_r outward,
    +X first) where a footprint of half sizes hw x hd keeps `gap` metres from
    every rect, stays out of every landmark disc and inside the world. yr =
    its [y0, y1], when known; ok(rect) = one more condition. None when the
    world is full."""
    r = max(0.0, start_r)
    while r <= 2 * WORLD_HALF:
        n = 1 if r == 0 else max(8, int(2 * math.pi * r / RING_STEP))
        for k in range(n):
            a = 2 * math.pi * k / n
            x, z = centre[0] + r * math.cos(a), centre[1] + r * math.sin(a)
            if max(abs(x) + hw, abs(z) + hd) > WORLD_HALF:
                continue
            rect = [x - hw, z - hd, x + hw, z + hd, *yr]
            if ok and not ok(rect):
                continue
            if any(_touch(rect, o, gap) for o in rects) or any(_in_disc(rect, c, rad) for c, rad in discs):
                continue
            return [round(x, 1), round(z, 1)]
        r += RING_STEP
    return None


def _layout(exclude=()):
    """(landmarks by name, {asset name: footprint}, landmark discs) of the
    standing world, or (None, None, None) when it can't be read."""
    status, d, _ = _world("GET", "/api/describe")
    if status != 200 or not isinstance(d, dict):
        return None, None, None
    lms = {lm["name"]: lm for lm in d.get("landmarks", []) if isinstance(lm.get("at"), list)}
    rects = {a["name"]: _rect(a) for a in d.get("assets", []) if a["name"] not in exclude}
    discs = [(lm["at"], lm.get("radius") or 1.0) for lm in lms.values()]
    return lms, rects, discs


def _auto_placement(name, summary, near):
    """The placement of a build that named no offset: a free spot by the
    landmark, as close to its edge as the other pieces allow. None = keep
    the spec's own placement (world unreadable, unknown landmark, no room)."""
    lms, rects, discs = _layout(exclude=(name,))
    lm = {"at": [0, 0]} if near == "" and lms is not None else (lms or {}).get(near)
    if not lm or not summary:
        return None
    ok = None
    if _in_town():  # keep the plots free, the streets too for anything big, and stay on the floor
        town = _town_doc()[0] or {}
        rects.update({f"lot {x['id']}": _lot_rect(x) for x in town.get("lots") or []})
        if max(_rect(summary)[2] - _rect(summary)[0], _rect(summary)[3] - _rect(summary)[1]) > 4:
            for i, st in enumerate(town.get("streets") or []):
                (x0, z0), (x1, z1), h = st["from"], st["to"], st["width"] / 2
                rects[f"street {i}"] = [min(x0, x1) - h, min(z0, z1) - h, max(x0, x1) + h, max(z0, z1) + h]
        ok = lambda r: not _off_floor(r, town.get("floor"))  # noqa: E731
    fp, origin = _rect(summary), summary.get("at") or [0, 0, 0]
    hw, hd = (fp[2] - fp[0]) / 2, (fp[3] - fp[1]) / 2
    spot = free_spot(hw, hd, lm["at"], list(rects.values()), discs,
                     start_r=(lm.get("radius") or 0) + PLACE_GAP + hw, yr=fp[4:], ok=ok)
    if not spot:
        return None
    c = _centre(fp)  # the footprint centre is not always the asset origin
    ox, oz = spot[0] - (c[0] - origin[0]), spot[1] - (c[1] - origin[2])
    if not near:
        return {"at": [round(ox, 1), round(oz, 1)]}
    return {"near": near, "offset": [round(ox - lm["at"][0], 1), 0, round(oz - lm["at"][1], 1)]}


def _town_floor_problem(spec):
    """An error when a spec would stand on the mountainside of the town, else None."""
    if not _in_town():
        return None
    status, j, _ = _world("POST", "/api/validate", spec)
    summ = (j or {}).get("summary") if status == 200 else None
    if summ and _off_floor(_rect(summ), (_town_doc()[0] or {}).get("floor")):
        return _err("that spot is on the mountainside: assets stand at ground level 0, so it would be buried",
                    next="stay on the valley floor: a free plot (town_plan), or leave near / offset out for a free spot")
    return None


def _move(name, to=None, height=None, rotate_y=None):
    """Re-place a standing asset: its footprint centre to `to` [x, z], its
    base to `height`, turned to `rotate_y`; the parts are untouched. Returns
    a dict with from / to, or an error."""
    status, j, _ = _world("GET", f"/api/assets/{name}")
    if status != 200:
        return _api_error(status, j)
    spec, summ = dict((j or {}).get("spec") or {}), (j or {}).get("summary")
    if spec.get("destroyed"):
        return _err(f'"{name}" is removed: restore_asset("{name}") first, then move it')
    if not summ:
        return _err(f'"{name}" does not build (its spec has errors), so it cannot be moved')
    origin, old = summ.get("at") or [0, 0, 0], spec.get("placement") or {}
    c = _centre(_rect(summ))
    to = c if to is None else [float(to[0]), float(to[1])]
    y = float(origin[1]) if height is None else float(height)
    p = {"at": [round(origin[0] + to[0] - c[0], 2), round(origin[2] + to[1] - c[1], 2)]}
    if y:
        p["offset"] = [0, round(y, 2), 0]
    turn = old.get("rotate_y") if rotate_y is None else float(rotate_y)
    if turn:
        p["rotate_y"] = turn
    spec["placement"] = p
    if (off := _town_floor_problem(spec)):
        return off
    status, j2, _ = _world("PUT", f"/api/assets/{name}", spec, auth=True)
    if status != 200:
        return {**_api_error(status, j2), "next": "nothing was moved; give another place"}
    _gallery_mark(name, "updated")
    return {"ok": True, "name": name, "from": [round(c[0], 1), round(c[1], 1)],
            "to": [round(to[0], 1), round(to[1], 1)], **({"height": round(y, 1)} if y else {})}


MOVE_ASSET_DOC = (
    "Move a piece that is already in the world, as it is: nothing is rebuilt. ALWAYS use this (or "
    "spread_assets) when the user says move, shift, put it over there, raise, turn or spread out. NEVER "
    "remove a piece and build it again to move it. name alone = the nearest free spot (un-stacks it). "
    "near = a landmark from describe_world: a free spot beside it. at = [x, z] metres: exactly there. "
    "near + offset [x, 0, z]: exactly that far from the landmark. height = metres above the ground. "
    "rotate_y = degrees. Works on any piece, yours or not; moving it back undoes it.")


@server.tool(description=MOVE_ASSET_DOC)
@_any_world
def move_asset(name: str, near: str = "", offset: list | str | None = None, at: list | str | None = None,
               height: float | None = None, rotate_y: float | None = None) -> dict:
    if (t := _need_token()):
        return t
    for label, v in (("height", height), ("rotate_y", rotate_y)):
        if v is not None and not (isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v)):
            return _err(f"{label} must be a number")
    lms, rects, discs = _layout(exclude=(name,))
    if lms is None:
        return _err("the world server did not answer; nothing was moved")
    status, j, _ = _world("GET", f"/api/assets/{name}")
    if status != 200:
        return _api_error(status, j)
    fp = _rect((j or {}).get("summary") or {})
    hw, hd = (fp[2] - fp[0]) / 2, (fp[3] - fp[1]) / 2
    base = fp[4] if height is None else float(height)
    yr = [base, base + fp[5] - fp[4]]
    to, picked = None, False
    if at is not None:
        xz = _num_list(at, (2,)) or _num_list(at, (3,))
        if xz is None:
            return _err("at must be [x, z] in metres (world coordinates, as in describe_world)")
        to = [xz[0], xz[-1]]
    elif near:
        lm = lms.get(near)
        if not lm:
            return _err(f'near "{near}" is not a landmark (have: {", ".join(sorted(lms)) or "none"})')
        if offset is not None:
            off = _num_list(offset, (3,)) or _num_list(offset, (2,))
            if off is None:
                return _err("offset must be [x, 0, z] metres from the landmark")
            to = [lm["at"][0] + off[0], lm["at"][1] + off[-1]]
            if len(off) == 3 and off[1] and height is None:
                height = off[1]
        else:
            to = free_spot(hw, hd, lm["at"], list(rects.values()), discs,
                           start_r=(lm.get("radius") or 0) + PLACE_GAP + hw, yr=yr)
            picked = True
    elif offset is not None:
        return _err("offset needs near (a landmark); or give at = [x, z]")
    elif height is None and rotate_y is None:
        here = _centre(fp)
        to = free_spot(hw, hd, here, list(rects.values()), discs, yr=yr)
        picked = True
        if to == [round(here[0], 1), round(here[1], 1)]:
            return {"ok": True, "name": name, "at": to, "note": "it already stands clear of everything; not moved"}
    if picked and to is None:
        return _err("no free spot found: the world is full around there; give at = [x, z] yourself")
    if to is not None and max(abs(to[0]) + hw, abs(to[1]) + hd) > WORLD_HALF:
        return _err(f"that is outside the world: x and z must stay within {WORLD_HALF:g} m of the centre "
                    "(describe_world shows where things stand)")
    out = _move(name, to, height, rotate_y)
    if out.get("ok"):
        if height is not None and to is None:  # raised or lowered on the spot
            yr = [float(height), float(height) + fp[5] - fp[4]]
        now = [out["to"][0] - hw, out["to"][1] - hd, out["to"][0] + hw, out["to"][1] + hd, *yr]
        hits = sorted(n for n, o in rects.items() if _touch(now, o, 0.0))
        if hits:
            out["overlaps"] = hits
            out["next"] = (f'it now stands inside {", ".join(hits[:4])}: call move_asset("{name}") with the name '
                           "alone for the nearest free spot, or tell the user it overlaps")
        else:
            out["next"] = "tell the user where it stands now (to = [x, z])"
    return out


SPREAD_ASSETS_DOC = (
    "Spread out pieces that stand inside or too close to each other: every overlapping piece is moved, as "
    "it is, to the nearest free spot (the larger ones stay). Nothing is rebuilt or removed. Use it when "
    "the user says spread them out, un-stack, they are on top of each other, make room. names = only "
    "these pieces may move (left out: any piece). gap = clear metres to keep between them (default 2).")


@server.tool(description=SPREAD_ASSETS_DOC)
@_any_world
def spread_assets(names: list | str | None = None, gap: float = PLACE_GAP) -> dict:
    if (t := _need_token()):
        return t
    if isinstance(names, str):
        try:
            names = json.loads(names)
        except ValueError:
            names = [n.strip() for n in names.split(",") if n.strip()]
    if names is not None and not (isinstance(names, list) and all(isinstance(n, str) for n in names)):
        return _err('names must be a list of asset names, e.g. ["calm_current", "joy_burst"], or left out')
    try:
        gap = min(20.0, max(0.0, float(gap)))
    except (TypeError, ValueError):
        gap = PLACE_GAP
    lms, rects, discs = _layout()
    if lms is None:
        return _err("the world server did not answer; nothing was moved")
    unknown = sorted(set(names or []) - set(rects))
    if unknown:
        return _err(f'not standing in the world: {", ".join(unknown)} (list_assets shows the names)')
    movable = set(rects) if names is None else set(names)
    settled = [r for n, r in rects.items() if n not in movable]
    moved, failed = [], []

    def big_first(n):  # big pieces keep their place
        r = rects[n]
        return -(r[2] - r[0]) * (r[3] - r[1]), n

    for n in sorted(movable, key=big_first):
        r = rects[n]
        if not any(_touch(r, o, gap) for o in settled):
            settled.append(r)
            continue
        hw, hd = (r[2] - r[0]) / 2, (r[3] - r[1]) / 2
        spot = free_spot(hw, hd, _centre(r), settled, discs, gap=gap, yr=r[4:])
        m = _move(n, spot) if spot else _err("no free spot")
        if m.get("ok"):
            moved.append({"name": n, "from": m["from"], "to": m["to"]})
            settled.append([spot[0] - hw, spot[1] - hd, spot[0] + hw, spot[1] + hd, *r[4:]])
        else:
            failed.append({"name": n, "error": m.get("error")})
            settled.append(r)
    out = {"ok": not failed, "moved": moved, "stayed": len(movable) - len(moved) - len(failed)}
    if failed:
        out["failed"] = failed
    out["next"] = (f"tell the user: {len(moved)} moved, the rest already stood clear" if moved
                   else "nothing overlapped; tell the user the pieces already stand clear of each other")
    return out


# ---------------------------------------------------------------- code mode
#
# The agent writes a generator script in its sandbox (worldgen library in the
# world-builder skill), runs it with `python3 <file>`, and the script writes
# /reports/world/gen/<name>.spec.json -- the same directory worldsmith sees as
# PREVIEW_DIR/gen. These tools take only the NAME: the path is built here and
# checked (asset-name regex, no symlinks, must resolve inside gen/, size cap),
# because sandboxed model code can write that directory and worldsmith holds
# the world token (a symlink to /proc/self/environ must not be followed). A
# 20 000-triangle mesh never passes through the model's context, which it
# would not survive.

def _gen_dir():
    return os.path.join(PREVIEW_DIR, GEN_SUBDIR)


def _spec_hash(spec):
    """Content hash of a spec as built (provenance stamp left out), so
    place_from_file can tell whether this exact version was previewed."""
    s = {k: v for k, v in (spec or {}).items() if k != "created_by"}
    return hashlib.sha1(json.dumps(s, sort_keys=True, separators=(",", ":")).encode()).hexdigest()[:16]


def _file_name(name):
    """The asset name from what a model might pass: "eval_arch",
    "eval_arch.spec.json", "/reports/world/gen/eval_arch.spec.json".
    None unless it is a plain asset name (no paths, no "..")."""
    n = str(name or "").strip()
    if n.startswith(SANDBOX_GEN + "/"):
        n = n[len(SANDBOX_GEN) + 1:]
    for suf in (".spec.json", ".json", ".py"):
        if n.endswith(suf):
            n = n[: -len(suf)]
            break
    return n if _NAME_OK.match(n) else None


def _safe_read(path, limit):
    """Bytes of a regular file inside gen/, at most `limit`; None when it is
    missing. Raises ValueError for anything that isn't a plain file there."""
    gen = os.path.realpath(_gen_dir())
    try:
        st = os.lstat(path)
    except FileNotFoundError:
        return None
    if not stat.S_ISREG(st.st_mode):  # a symlink or a directory
        raise ValueError("is not a regular file (symlinks are refused)")
    if not os.path.realpath(path).startswith(gen + os.sep):
        raise ValueError("is outside the gen directory")
    if st.st_size > limit:
        raise ValueError(f"is {st.st_size // 1024} KB, over the {limit // 1024} KB limit")
    # O_NOFOLLOW closes the window between the lstat and the open
    fd = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0))
    with os.fdopen(fd, "rb") as f:
        data = f.read(limit + 1)
    if len(data) > limit:
        raise ValueError(f"is over the {limit // 1024} KB limit")
    return data


def _list_gen():
    try:
        return os.listdir(_gen_dir())
    except OSError:
        return []


def _load_file(name):
    """(spec, None) or (None, fix-it error dict) for gen/<name>.spec.json."""
    n = _file_name(name)
    if not n:
        return None, _err(f'name must be the asset name, e.g. "stone_arch" (lowercase a-z 0-9 _ -, max 40): '
                          f"the file {SANDBOX_GEN}/<name>.spec.json your script wrote")
    shown = f"{SANDBOX_GEN}/{n}.spec.json"
    try:
        data = _safe_read(os.path.join(_gen_dir(), f"{n}.spec.json"), MAX_FILE_BYTES)
    except ValueError as e:
        return None, _err(f"{shown} {e}", next="write the spec with worldgen's spec.write(), which keeps it small")
    except OSError as e:
        return None, _err(f"can't read {shown}: {e.strerror}")
    if data is None:
        have = sorted((f for f in _list_gen() if f.endswith(".spec.json")),
                      key=lambda f: -os.path.getmtime(os.path.join(_gen_dir(), f)))[:5]
        return None, _err(f"no {shown}", next=(
            f"run your script first (python3 {SANDBOX_GEN}/{n}.py); it must end with spec.write(...) for an "
            f'asset named "{n}"' + (f". Files there now: {', '.join(have)}" if have else "")))
    try:
        obj = json.loads(data.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as e:
        where = f" ({e.msg} at line {e.lineno} col {e.colno})" if isinstance(e, json.JSONDecodeError) else ""
        return None, _err(f"{shown} is not valid JSON{where}",
                          next="did the script finish? write the file with worldgen's spec.write(spec), not by hand")
    spec, e = _parse_spec(obj)
    if e:
        return None, _err(f"{shown}: {e}")
    if not spec.get("name"):
        spec["name"] = n
    elif spec["name"] != n:
        return None, _err(f'{shown} contains an asset named "{spec["name"]}", not "{n}"',
                          next=f'make the script build the asset with name "{n}" (or call with name="{spec["name"]}")')
    return spec, None


def _keep_source(name):
    """Copy gen/<name>.py (the generator) next to the previews as
    <name>.gen.py.txt so the gallery can link it (nginx serves .txt as text;
    a .py would download). Returns the file name or None. Fail-soft."""
    try:
        data = _safe_read(os.path.join(_gen_dir(), f"{name}.py"), MAX_SOURCE_BYTES)
        if not data:
            return None
        fname = f"{name}.gen.py.txt"
        tmp = os.path.join(PREVIEW_DIR, fname + ".tmp")
        with open(tmp, "wb") as f:
            f.write(data)
        os.replace(tmp, os.path.join(PREVIEW_DIR, fname))
        return fname
    except (OSError, ValueError) as e:
        log.info("no generator source for %s: %s", name, e)
        return None


def _prune_gen():
    """Keep the newest GEN_KEEP spec files (and their scripts) in gen/."""
    specs = [f for f in _list_gen() if f.endswith(".spec.json")]
    if len(specs) <= GEN_KEEP:
        return
    specs.sort(key=lambda f: os.path.getmtime(os.path.join(_gen_dir(), f)))
    for f in specs[:-GEN_KEEP]:
        for x in (f, f[: -len(".spec.json")] + ".py"):
            try:
                os.remove(os.path.join(_gen_dir(), x))
            except OSError:
                pass


def _code_errors(out, name):
    """A world-server rejection, reworded for a script author."""
    if out.get("errors"):
        out["next"] = (f"fix your script {SANDBOX_GEN}/{name}.py so these errors go away, run it again "
                       "(python3 <file>), then call the same tool again")
    return out


def validate_file(name: str) -> dict:
    """Code mode: check the spec your script wrote to /reports/world/gen/<name>.spec.json
    (pass just the name). Returns ok or the errors to fix IN THE SCRIPT, plus its size."""
    spec, err = _load_file(name)
    if err:
        return err
    out = validate_spec(spec)
    if out.get("ok"):
        out["next"] = f'preview_from_file(name="{spec["name"]}", intent=..., brief=...), then place_from_file'
    return _code_errors(out, spec["name"])


def preview_from_file(name: str, intent: str = "", brief: str = "",
                      views: list[str] | str | None = None, critique: bool = True) -> dict:
    """Code mode: contact sheet + scored critique of the spec your script wrote
    to /reports/world/gen/<name>.spec.json (pass just the name). Like
    render_preview: put the image line (MEDIA:...) in your reply; below 7,
    edit the SCRIPT per the fixes, rerun it, preview again (max 2 fix rounds)."""
    spec, err = _load_file(name)
    if err:
        return err
    n = spec["name"]
    out = render_preview(spec=spec, intent=intent, brief=brief, views=views, critique=critique)
    if not out.get("ok"):
        return _code_errors(out, n)
    src = _keep_source(n)
    if src:
        gallery_record(n, source=src)
        out["generator"] = f"{PREVIEW_PUBLIC_URL}/{src}"
    _prune_gen()
    out["next"] = _next_step(out.get("image"), out.get("score"), out.get("preview_round", 1),
                             critiqued=out.get("critique") is not None, code=n)
    return out


def place_from_file(name: str, intent: str = "", brief: str = "", critique: bool = True) -> dict:
    """Code mode: add the asset your script wrote to /reports/world/gen/<name>.spec.json
    to the world (pass just the name). If this exact version was not
    previewed yet it is previewed and critiqued first, and the picture and
    score come back with the result. Name taken: update_from_file."""
    spec, err = _load_file(name)
    if err:
        return err
    n = spec["name"]
    pre = None
    if critique and _gallery_get(n).get("spec_hash") != _spec_hash(spec):
        pre = render_preview(spec=spec, intent=intent, brief=brief)
        if not pre.get("ok"):
            return _code_errors(pre, n)
    out = place_asset(spec)
    if not out.get("ok"):
        if str(out.get("error", "")).endswith("already exists"):
            out["next"] = (f'pick a different name (in the script), or update_from_file(name="{n}") if you '
                           "built that asset and want to replace it")
        return _code_errors(out, n)
    src = _keep_source(n)
    if src:
        gallery_record(n, source=src)
        out["generator"] = f"{PREVIEW_PUBLIC_URL}/{src}"
    _prune_gen()
    if pre:
        for k in ("image", "url", "critique", "score", "critique_note", "preview_round"):
            if pre.get(k) is not None:
                out[k] = pre[k]
    score = out.get("score")
    show = "put the image line (MEDIA:...) on its own line in your reply; " if out.get("image") else ""
    if score is not None and score < GOOD_SCORE:
        out["next"] = (show + f"it's placed, but the critique scored {score}/10: tell the user, then (if they "
                       f"want it better, or you have fix rounds left) edit {SANDBOX_GEN}/{n}.py per the fixes, "
                       f'rerun it, preview_from_file(name="{n}") and update_from_file(name="{n}")')
    else:
        out["next"] = show + "tell the user it's placed and where"
    return out


def update_from_file(name: str, force: bool = False) -> dict:
    """Code mode: replace an asset you built with the spec your script (re)wrote
    to /reports/world/gen/<name>.spec.json (pass just the name). force=true
    only when the user asked to change that exact asset and you didn't build it."""
    spec, err = _load_file(name)
    if err:
        return err
    n = spec["name"]
    out = update_asset(n, spec, force=force)
    if out.get("ok"):
        src = _keep_source(n)
        if src:
            gallery_record(n, source=src)
        _prune_gen()
    return _code_errors(out, n)


# ---------------------------------------------------------------- build_from_code
#
# One tool call per build round (2026-11 diagnosis, docs/world.md "Code mode:
# build_from_code"): on the local model every turn costs 1.5-5 minutes and
# grows with the context, and the file flow (write the script, run it, pass
# the name on) took 5-6 turns -- the code-mode evals timed out before the
# first preview, and the model kept writing the script where worldsmith
# couldn't see it. Now the code is an argument: worldsmith saves it as
# gen/<name>.py (gallery + eval read it there), runs it in worldgen-runner,
# and goes on exactly like preview_from_file.

def code_problems(code):
    """Fix-it errors found WITHOUT running the code: a syntax error, or an
    import from worldgen of anything that isn't a toolkit module (the
    reference recipes, the old preset modules). [] = fine."""
    try:
        tree = ast.parse(code)
    except SyntaxError as e:
        where = f"line {e.lineno}" + (f": {e.text.strip()[:120]}" if e.text and e.text.strip() else "")
        return [f"syntax error ({e.msg}) at {where}"]
    bad = []

    def check(mod, line):
        top, _, sub = mod.partition(".")
        sub = sub.split(".")[0]
        if top == "recipes":
            bad.append(f"line {line}: imports {mod!r}: there are no recipes -- build it yourself with the toolkit")
        elif top == "worldgen" and sub and sub != "*" and sub not in TOOLKIT_MODULES:
            bad.append(f"line {line}: worldgen has no module {sub!r} (toolkit: "
                       f"{', '.join(sorted(TOOLKIT_MODULES - {'accel'}))}); write that part yourself")

    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for a in node.names:
                check(a.name, node.lineno)
        elif isinstance(node, ast.ImportFrom) and node.module:
            check(node.module, node.lineno)
            if node.module == "worldgen":
                for a in node.names:
                    check(f"worldgen.{a.name}", node.lineno)
        elif isinstance(node, ast.Constant) and isinstance(node.value, str):
            # importlib.import_module("worldgen.x") / __import__("recipes")
            if re.fullmatch(r"(worldgen\.\w+|recipes(\.\w+)*)", node.value):
                check(node.value, node.lineno)
    return list(dict.fromkeys(bad))


def _save_gen(fname, text):
    """Write gen/<fname> atomically. The tmp name is random and created
    O_EXCL|O_NOFOLLOW: the agent's sandbox can write gen/ too, and a planted
    symlink must not redirect this write."""
    d = _gen_dir()
    os.makedirs(d, exist_ok=True)
    tmp = os.path.join(d, f".{fname}.{os.urandom(6).hex()}.tmp")
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0)
    fd = os.open(tmp, flags, 0o644)
    with os.fdopen(fd, "wb") as f:
        f.write(text.encode("utf-8") if isinstance(text, str) else text)
    os.replace(tmp, os.path.join(d, fname))


def _run_code(name, code):
    """POST the script to worldgen-runner. Returns the runner's dict, or
    {ok: False, error} when it can't be reached."""
    try:
        with _client(RUNNER_URL, RUN_TIMEOUT_S + 30) as c:
            r = c.post("/run", json={"name": name, "code": code, "timeout_s": RUN_TIMEOUT_S})
        j = r.json()
    except (httpx.HTTPError, ValueError) as e:
        log.warning("runner unreachable at %s: %s", RUNNER_URL, e)
        return {"ok": False, "runner_down": True,
                "error": (f"the code runner is unreachable ({type(e).__name__}); nothing ran. Tell the user "
                          "worldgen-runner is down (owner: docker compose up -d in /opt/stacks/world)")}
    if not isinstance(j, dict):
        return {"ok": False, "error": f"the code runner answered HTTP {r.status_code} with no result"}
    return j


def _fix_next(n, line=None, tool="build_from_code"):
    at = f" (line {line})" if line else ""
    what = "formula" if tool == "build_sdf" else "script"
    return (f"fix the code{at} and call {tool} again with the WHOLE corrected {what} and the same "
            f'name "{n}"')


def _build(name, code, intent="", brief="", place=False, force=False, views=None, tool="build_from_code",
           critique=True, place_gate=None, auto_near=None, keep_spot=False, subject="", placement=None,
           fit=None):
    """build_from_code's (and build_sdf's / draw_curves') work; returns a dict
    (the tool turns it into text). `tool` names the call to repeat in fix
    hints. place_gate(run, rounds) -> a reason not to place yet, or None
    (force=true skips it). auto_near = the landmark of a build that gave no
    offset: it is placed on a free spot there ("Where things go");
    keep_spot = a rebuild of a standing name stays where that one stands.
    placement = exactly there (a town lot); fit(size_m) -> why it doesn't fit
    there, or None: a misfit is never placed, whatever the round or force."""
    t0 = time.monotonic()
    n = _file_name(name)
    if not n:
        return _err('name must be the asset name, e.g. "stone_arch" (lowercase a-z 0-9 _ -, max 40)',
                    stage="check")
    if not isinstance(code, str) or not code.strip():
        return _err("code is empty: pass the whole Python script", stage="check")
    if len(code.encode()) > MAX_SOURCE_BYTES:
        return _err(f"code is over {MAX_SOURCE_BYTES // 1024} KB: compute the geometry, don't paste it",
                    stage="check")
    try:
        _save_gen(f"{n}.py", code)  # kept even when it fails: the gallery/eval see what was tried
    except OSError as e:
        log.warning("generator not saved: %s", e)
    probs = code_problems(code)
    if probs:
        return {"ok": False, "stage": "check", "error": "the code was not run: " + probs[0], "errors": probs,
                "next": _fix_next(n, tool=tool)}
    run = _run_code(n, code)
    t_run = time.monotonic() - t0
    if not run.get("ok"):
        out = {"ok": False, "stage": "run", "error": run.get("error") or "the script failed"}
        for k in ("traceback", "spec_problems", "stdout", "line"):
            if run.get(k):
                out[k] = run[k]
        if not run.get("runner_down"):
            out["next"] = _fix_next(n, run.get("line"), tool)
        out["took_s"] = {"run": round(t_run, 1)}
        return out
    try:
        _save_gen(f"{n}.spec.json", run.get("spec_json") or "")
    except OSError as e:
        return _err(f"could not keep the spec: {e}", stage="spec")
    spec, err = _load_file(n)
    if err:
        return {**err, "stage": "spec", "next": _fix_next(n, tool=tool)}
    if placement:
        spec["placement"] = placement
    elif auto_near is not None and auto_near != (spec.get("placement") or {}).get("near"):
        spec["placement"] = {"near": auto_near} if auto_near else {"at": [0, 0]}  # this world has no plaza
    v = validate_spec(spec)
    if not v.get("ok"):
        out = {"ok": False, "stage": "validate", "error": v.get("error") or "the world server rejected the spec",
               "errors": v.get("errors") or [], "next": (v.get("next") if v.get("copied") else _fix_next(n, tool=tool))}
        if v.get("copied"):
            out["copied"] = True
        return out
    pre = render_preview(spec=spec, intent=intent, brief=brief, views=views, critique=critique, subject=subject)
    if not pre.get("ok"):
        return {**pre, "stage": "preview"}
    if pre.get("reads_as_warning"):
        run.setdefault("extra_warnings", []).append(pre["reads_as_warning"])
    src = _keep_source(n)
    if src:
        gallery_record(n, source=src)
    _prune_gen()
    score, rounds = pre.get("score"), pre.get("preview_round") or 1
    out = {"ok": True, "stage": "built", "name": n, "parts": pre.get("parts"), "size_m": pre.get("size_m"),
           "placed": False}
    for k in ("image", "url", "critique", "score", "critique_note", "note", "reads_as", "reads_as_warning",
              "reads_as_note"):
        if pre.get(k) is not None:
            out[k] = pre[k]
    out["preview_round"] = rounds
    if run.get("stdout", "").strip():
        out["stdout"] = run["stdout"][-600:]
    if src:
        out["generator"] = f"{PREVIEW_PUBLIC_URL}/{src}"
    held = place_gate(run, rounds) if (place and place_gate and not force) else None
    if fit is None and _in_town() and (limit := (_town_doc()[0] or {}).get("max_size")):
        fit = _town_fit(limit, None, "one thing in the town")
    if fit and (misfit := fit(pre.get("size_m"))):
        out["fit_warning"] = misfit
        if place:
            held = f"NOT placed: {misfit}"
    if held:
        out["held"] = True
        out["next"] = held
    elif place:
        if score is not None and score < PLACE_MIN_SCORE and not force:
            out["next"] = (f"NOT placed: score {score}/10 is below {PLACE_MIN_SCORE}. Apply the fixes to the code "
                           f"and call {tool} again with place=true (force=true places it anyway, only "
                           "if the user wants exactly this)")
        else:
            if auto_near is not None:
                cur = _get_spec(n)[0] if v.get("name_taken") else None
                if keep_spot and cur and isinstance(cur.get("placement"), dict):
                    spec["placement"] = cur["placement"]
                elif (spot := _auto_placement(n, v.get("summary"), auto_near)):
                    spec["placement"] = spot
            if (off := _town_floor_problem(spec)):
                p = off
            elif v.get("name_taken"):
                p = update_asset(n, spec)
                if not p.get("ok") and "not built by you" in str(p.get("error")):
                    p["error"] = f'an asset named "{n}" already exists and is not yours: pick another name'
            else:
                p = place_asset(spec)
            if p.get("ok"):
                out["placed"] = True
                if (p.get("summary") or {}).get("at"):
                    out["at"] = [round(x, 1) for x in _centre(_rect(p["summary"]))]
                gallery_record(n, status="updated" if v.get("name_taken") else "placed")
                out["next"] = ("show the image line, say it's placed and where" +
                               (f"; the critique still lists problems (score {score}/10): mention them in a line"
                                if score is not None and score < GOOD_SCORE else ""))
            else:
                out["ok"] = False
                out["stage"] = "place"
                out["error"] = p.get("error")
                if p.get("errors"):
                    out["errors"] = p["errors"]
                out["next"] = p.get("next") or f"fix the problem and call {tool} again"
    if "next" not in out:
        place_it = (f'mcp__worldsmith__place_from_file(name="{n}") places exactly this build without re-running '
                    f"it (or {tool} again with place=true)")
        if score is None:
            out["next"] = f"no critique: show the image; if the user wants it (or said just build it), {place_it}"
        elif score < GOOD_SCORE and rounds < 3:
            what = "formula" if tool == "build_sdf" else "script"
            out["next"] = (f"score {score}/10 is below {GOOD_SCORE}: edit the code per the fixes (keep your PLAN) "
                           f"and call {tool} again with the whole {what}. This was round {rounds} of 3")
        elif score < GOOD_SCORE:
            out["next"] = (f"last round: show the image, say in a line what is still off; {place_it}"
                           + (f" (below {PLACE_MIN_SCORE} it needs force=true)" if score < PLACE_MIN_SCORE else ""))
        else:
            out["next"] = f"good: show the image line; {place_it}"
    out["took_s"] = {"run": round(t_run, 1), "total": round(time.monotonic() - t0, 1)}
    return out


def build_text(d):
    """build_from_code's result as compact text: what a 30B model reads
    best, with the MEDIA line on its own line ready to copy."""
    lines = []
    if d.get("ok"):
        size = d.get("size_m")
        dims = " x ".join(f"{x:g}" for x in size) + " m" if isinstance(size, list) else "size unknown"
        lines.append(f"BUILT {d['name']}: {d.get('parts')} parts, {dims}; "
                     + (("PLACED in the world" + (f' "{_target.get()}" ({_world_url()})' if _target.get() else ""))
                        if d.get("placed") else "not placed yet")
                     + (f" at x={d['at'][0]:g}, z={d['at'][1]:g}" if d.get("placed") and d.get("at") else ""))
    else:
        lines.append(f"FAILED at {d.get('stage', '?')}: {d.get('error')}")
        errs = [e for e in (d.get("errors") or []) if str(e) not in str(d.get("error"))]
        lines += [f"- {e}" for e in errs[:12]]
        if d.get("traceback"):
            lines += ["traceback:", d["traceback"]]
        if d.get("spec_problems"):
            lines.append(d["spec_problems"])
    if d.get("image"):
        lines.append(d["image"])
    elif d.get("url"):
        lines.append(f"preview: {d['url']}")
    if d.get("critique"):
        lines.append(f"critique (round {d.get('preview_round')}): {d['critique']}")
    if d.get("critique_note"):
        lines.append(f"critique: {d['critique_note']}")
    if d.get("stdout") and not d.get("ok"):
        lines.append("script output (end):\n" + d["stdout"][-800:])
    if d.get("next"):
        lines.append(f"next: {d['next']}")
    t = d.get("took_s")
    if isinstance(t, dict):
        lines.append("took " + ", ".join(f"{k} {v} s" for k, v in t.items()))
    return "\n".join(lines)


def build_from_code(name: str, code: str, intent: str, brief: str = "", place: bool = False,
                    force: bool = False, views: list[str] | str | None = None) -> str:
    """Code mode in ONE call: pass your whole Python generator script (worldgen
    toolkit; it must end with S.write(S.asset("<name>", parts, near=...))).
    worldsmith runs it in an isolated runner (60 s, no network), validates
    the spec, renders the front/3-4/top contact sheet and returns the vision
    model's 1-10 critique (score, problems, fixes) plus an image line
    (MEDIA:...) to put on its own line in your reply. On an error you get the
    traceback / errors: fix the code and call again with the whole script.
    intent = what it should look like; brief = your PLAN (technique,
    proportions, palette). place=true also places it when the score is high
    enough (force=true: regardless). Rebuilding a name you built replaces it."""
    return build_text(_build(name, code, intent, brief, place, force, views))


# ---------------------------------------------------------------- meaning numbers
# docs/world.md "Meaning numbers": the intent words -> mood_* and meaning(k)
# for the formula language. The reference phrases are embedded once per
# process; prompts are cached. Unreachable = neutral numbers and a note.

_meaning_lock = threading.Lock()
_meaning_refs = []
_meaning_cache = collections.OrderedDict()


def _embed(texts):
    with _client(MEANING_URL, MEANING_TIMEOUT_S) as c:
        r = c.post(MEANING_URL, json={"texts": texts})
    r.raise_for_status()
    vecs = (r.json() or {}).get("vectors")
    if not (isinstance(vecs, list) and len(vecs) == len(texts)
            and all(isinstance(v, list) and v and all(isinstance(x, (int, float)) for x in v) for v in vecs)):
        raise ValueError("the embed service answered without one vector per text")
    return vecs


def meaning_for(text):
    """(numbers, None) or (neutral numbers, why not)."""
    text = " ".join(str(text or "").split())[:MN.MAX_TEXT]
    if not text:
        return MN.neutral(), "no intent words to read the meaning from"
    if not MEANING_URL:
        return MN.neutral(), "meaning numbers are off here (all 0)"
    with _meaning_lock:
        if text in _meaning_cache:
            _meaning_cache.move_to_end(text)
            return _meaning_cache[text], None
    try:
        if not _meaning_refs:
            refs = _embed(MN.reference_texts())
            with _meaning_lock:
                _meaning_refs[:] = refs
        m = MN.compute(_embed([text])[0], _meaning_refs)
    except (httpx.HTTPError, ValueError) as e:
        log.warning("meaning service at %s: %s", MEANING_URL, e)
        return MN.neutral(), (f"the meaning service is unreachable ({type(e).__name__}): mood_* and meaning(k) "
                              "are all 0 this time")
    with _meaning_lock:
        _meaning_cache[text] = m
        while len(_meaning_cache) > 256:
            _meaning_cache.popitem(last=False)
    return m, None


def _meaning_args(intent):
    """(mood, fingerprint, result line, real?) for the intent words."""
    m, why = meaning_for(intent)
    line = MN.summary(m, " ".join(str(intent or "").split())) if why is None else f"meaning: {why}"
    return m["mood"], m["fingerprint"], line, why is None


MEANING_USE_RE = re.compile(r"\b(mood_(energy|weight|rise|tangle|warmth|bright)\b|meaning\s*\()")
MEANING_UNUSED_WARNING = (
    "your code never uses the meaning numbers: let mood_* or meaning(k) set some of the amplitudes, "
    "frequencies, speeds, twist, strand spacing or colour (their values are listed above), so the words "
    "themselves shape the piece")


def _comment_free(code):
    return "\n".join(line.split("#", 1)[0] for line in str(code or "").splitlines())


def _formula_extra_warnings(code, meaning_real, name=None, tool="draw_curves"):
    out = [] if MEANING_RE.search(code or "") else [MEANING_WARNING]
    if meaning_real and not MEANING_USE_RE.search(_comment_free(code)):
        out.append(MEANING_UNUSED_WARNING)
    if name:
        w = ideas_warning(name, tool, code)
        if w:
            out.append(w)
    return out


# ---- IDEAS: known geometric concepts the piece builds in (inspiration.py).
# The 2026-12-02 runs called inspire and then ignored the draw, so the code
# must name 1-2 concepts in an `# IDEAS:` line; without one, worldsmith
# assigns two at random to that piece (kept for its later rounds) and holds
# placement until the line is there.

IDEAS_RE = re.compile(r"^\s*#\s*IDEAS?\s*:(.*)$", re.M | re.I)
_GENERIC_WORDS = {"curve", "curves", "surface", "surfaces", "spiral", "spirals", "symmetry", "proportions",
                  "counts", "pattern", "repetition", "operations", "classic", "closed", "strange", "attractor",
                  "domain"}
_assigned_ideas = collections.OrderedDict()


def _idea_keys(entry_name):
    main = re.sub(r"\(.*?\)", "", entry_name).strip().lower()
    words = [w for w in re.findall(r"[a-z']{5,}", main) if w not in _GENERIC_WORDS]
    return main, words


def named_ideas(line):
    """Library entries an IDEAS line names (full name, or a distinctive word of it)."""
    low = (line or "").lower()
    out = []
    for e in INS.LIBRARY:
        main, words = _idea_keys(e[0])
        if main in low or any(re.search(rf"\b{re.escape(w)}\b", low) for w in words):
            out.append(e[0])
    return out


def assigned_ideas(name, tool):
    key = (name, tool)
    if key not in _assigned_ideas:
        _assigned_ideas[key] = INS.draw(tool, 2)
        while len(_assigned_ideas) > 512:
            _assigned_ideas.popitem(last=False)
    return _assigned_ideas[key]


def ideas_warning(name, tool, code):
    m = IDEAS_RE.search(code or "")
    if m and named_ideas(m.group(1)):
        return None
    picks = assigned_ideas(name, tool)
    pair = " + ".join(f"{n} ({idea})" for n, _, _, idea in picks)
    head = ("your `# IDEAS:` line names no concept I know" if m else
            "start the code (after # MEANING) with an `# IDEAS:` line naming the 1 or 2 known geometric concepts "
            "you build in")
    return (f"{head}. For this piece: {pair}. Recall them and weave them into your functions your own way, "
            "driven by the meaning; or name others from inspire")


# ---------------------------------------------------------------- build_sdf
# SDF mode (docs/world.md "SDF parts"): the model sends ONE signed-distance
# formula; worldsmith wraps it in a fixed generator script and runs it like
# build_from_code (same runner isolation, validation, preview, critique and
# score gate). Only the formula is the model's text, and it travels as a
# string literal that worldgen.sdf parses with its own whitelist: nothing the
# model sends becomes Python code here.

SDF_RENDERS = ("shader", "mesh", "both")
SDF_ERROR_TAG = "SDF ERROR: "
_LANDMARK_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,39}$")

SDF_SCRIPT = """from worldgen import sdf as F, spec as S
import sys
F.set_meaning({mood!r}, {fingerprint!r})
FORMULA = {formula!r}
try:
    parts = F.parts(FORMULA, {bounds!r}, render={render!r}, color={color!r})
except F.SdfError as e:
    print({tag!r} + str(e))
    sys.exit(3)
S.write(S.asset({name!r}, parts, near={near!r}, offset={offset!r}, role="sculpture"))
"""


def _num_list(v, shape):
    """v as nested lists of floats with the given shape ((3,) or (2, 3)),
    from a list or its JSON text; None when it doesn't fit."""
    if isinstance(v, str):
        try:
            v = json.loads(v)
        except ValueError:
            return None
    if len(shape) == 2:
        if isinstance(v, (list, tuple)) and len(v) == 3 and all(isinstance(x, (int, float)) for x in v):
            return [[-float(x) for x in v], [float(x) for x in v]]  # [hx, hy, hz] half sizes
        if not (isinstance(v, (list, tuple)) and len(v) == 2):
            return None
        rows = [_num_list(r, (3,)) for r in v]
        return rows if all(rows) else None
    if not (isinstance(v, (list, tuple)) and len(v) == shape[0]):
        return None
    if not all(isinstance(x, (int, float)) and not isinstance(x, bool) and math.isfinite(x) for x in v):
        return None
    return [float(x) for x in v]


def sdf_script(name, formula, bounds, near="plaza", offset=None, render="shader", color="#b0b8c8",
               mood=None, fingerprint=None):
    """(script, None) or (None, error): the generator build_sdf runs."""
    if not isinstance(formula, str) or "def sdf" not in formula:
        return None, "formula must be the text of your `def sdf(p): ...` (and optional `def color(p):`)"
    if len(formula.encode()) > 8000:
        return None, "formula is over 8000 characters: simplify it"
    b = _num_list(bounds, (2, 3))
    if b is None:
        return None, ("bounds must be [[x0, y0, z0], [x1, y1, z1]]: a box (metres) a little larger than the "
                      "shape, y0 slightly below 0")
    if not isinstance(near, str) or not _LANDMARK_RE.match(near):
        return None, 'near must be a landmark name from describe_world, e.g. "plaza"'
    off = None
    if offset is not None:
        off = _num_list(offset, (3,))
        if off is None:
            return None, "offset must be [x, 0, z] metres from the landmark"
    if render not in SDF_RENDERS:
        return None, f'render must be one of {", ".join(SDF_RENDERS)} ("shader" = smooth live surface)'
    if not (isinstance(color, str) and re.match(r"^#[0-9a-fA-F]{6}$", color)):
        return None, 'color must be "#rrggbb" (used when there is no color(p))'
    return SDF_SCRIPT.format(formula=formula, bounds=b, render=render, color=color, tag=SDF_ERROR_TAG,
                             name=name, near=near, offset=off, mood=_clean_mood(mood),
                             fingerprint=_clean_fp(fingerprint)), None


def _clean_mood(mood):
    """Only known names and plain floats reach the script text."""
    return {k: float(v) for k, v in (mood or {}).items()
            if k in {name for name, _, _ in MN.MOOD_AXES} and isinstance(v, (int, float)) and math.isfinite(v)}


def _clean_fp(fp):
    fp = [float(x) for x in (fp or []) if isinstance(x, (int, float)) and math.isfinite(x)]
    return fp if len(fp) == len(MN.CONCEPTS) else [0.0] * len(MN.CONCEPTS)


SDF_WARNING_TAG = "sdf warning: "


def _spot_args(near, offset):
    """_build's placement arguments for a formula tool: an offset is taken as
    given; without one worldsmith picks a free spot by `near` (the plaza
    when none is named), and a rebuild that names no place stays put."""
    if offset is not None:
        return {}
    return {"auto_near": near or _home_landmark(), "keep_spot": not near}


def _home_landmark():
    """Where a build goes when no place is named: the plaza, or another
    world's first landmark; "" = that world has none (its middle, then)."""
    if not _target.get():
        return "plaza"
    lms = _layout()[0]
    return "plaza" if lms is None or "plaza" in lms else next(iter(lms), "")


def _build_sdf(name, formula, bounds, intent, brief="", near="", offset=None, render="shader",
               color="#b0b8c8", place=False, force=False, views=None):
    """build_sdf's work. Like draw_curves: mechanical warnings (pieces, jumps)
    are the feedback and hold placement; the vision critic is off (it scored
    abstract forms at random)."""
    n = _file_name(name)
    if not n:
        return _err('name must be the asset name, e.g. "folded_field" (lowercase a-z 0-9 _ -, max 40)',
                    stage="check")
    again = f'call build_sdf again with the WHOLE formula and the same name "{n}"'
    mood, fp, mline, mreal = _meaning_args(intent)
    script, err = sdf_script(n, formula, bounds, near or _home_landmark() or "plaza", offset, render, color, mood, fp)
    if err:
        return {"ok": False, "stage": "check", "error": err, "next": f"fix that and {again}",
                "recap": LANGUAGE_RECAP}
    extra = _formula_extra_warnings(formula, mreal, n, "build_sdf")
    d = _build(n, script, intent, brief, place, force, views, tool="build_sdf", critique=False,
               place_gate=_hold_until_clean("build_sdf", again, extra, SDF_WARNING_TAG),
               **_spot_args(near, offset))
    d["meaning"] = mline
    return _formula_result(d, n, "build_sdf", SDF_ERROR_TAG, SDF_WARNING_TAG, extra, again)


# ---------------------------------------------------------------- draw_curves
# Vibe mode (docs/world.md "Vibe mode: draw_curves"): the model writes
# curve(i, s) / radius(i, s) (/ color(i, s)) in the worldgen.sdf formula
# language; worldsmith wraps them in a fixed script that worldgen-runner runs
# (same isolation as build_from_code). The code travels as a string literal
# that worldgen.vibe parses with its own AST whitelist: nothing the model
# sends becomes Python here. Feedback is mechanical (worldgen.vibe.check:
# finite, continuous, waviness, wobble, motion ... plus a "shape meter" line
# of numbers), not the vision critic, which could not judge abstract shapes.
#
# Hermes does not reliably open the world-builder skill before calling (the
# 2026-12-02 traces: it never did), and its tool_search shows only the first
# 500 characters of a tool's description. So the rules that decide whether
# code compiles and looks fluid lead each description, every failure repeats
# a language recap, and a build is only placed once its warnings are fixed.

VIBE_ERROR_TAG = "VIBE ERROR: "
VIBE_WARNING_TAG = "VIBE WARNING: "
VIBE_METER_TAG = "VIBE METER: "
MAX_VIBE_ROUNDS = 4  # the 2026-12-02 runs fixed one warning per round and ran out at 3
SEARCH_PREVIEW_CHARS = 500  # what Hermes's tool_search shows of a description

LANGUAGE_RECAP = (
    "formula language (Python syntax, NOT Python): `def name(args):` blocks (top-level `NAME = value` "
    "constants are fine); statements `x = expr`, "
    "`x += expr`, `for k in range(N):` (N a literal 1..16); ONE `return expr` as the last line; choose with "
    "`a if cond else b`. NOT allowed: `if` blocks, while, lists [ ], strings, imports, `**` (use pow), "
    "a variable named t (t is time). Types float / vec2 / vec3: write 1.0 not 1, "
    "vec3(x, y, z). Full card: skill_view(\"world-builder\").")

MEANING_RE = re.compile(r"^\s*#\s*MEANING\b", re.M | re.I)
MEANING_WARNING = (
    "start the code with a `# MEANING:` comment line: 4 to 6 qualities of what was asked (e.g. heavy, slow, "
    "converging, cold) and what each one sets (strands, frequencies, amplitudes along s, twist, thickness "
    "rhythm, speed, colour). Draw the feeling as motion and form, never the object the words name")

DRAW_CURVES_DOC = (
    "Draw a flowing, animated sculpture of tubes from YOUR functions (load skill_view(\"world-builder\") "
    "first). code: `def curve(i, s):` -> vec3(x, y, z), `def radius(i, s):` -> float, optional "
    "`def color(i, s):` -> vec3 rgb 0..1; i = strand 0..N-1, s = 0..1 along it, t = time in s. Formula "
    "language, not Python: no `if` blocks (use `a if c else b`), no lists, ONE return last. x, y AND z "
    "each a sum of 2-4 sines of s, uneven frequencies; t in the phases; radius wobbles."
    "\n\nStart code with `# MEANING: <qualities of the request> -> <what each sets>`, then `# IDEAS: <1-2 "
    "known geometric concepts you combine, from inspire>`, then a PLAN comment "
    "(at most 6 lines), then the functions. intent = the user's own words plus the vibe: they are embedded "
    "into numbers your code may use, mood_energy mood_weight mood_rise mood_tangle mood_warmth mood_bright "
    "and meaning(k) for k = 0..15 (all -1..1; the result lists them). strands = how many, 1..16. "
    "density = optional 0..1 (0 wire-thin, 1 packed; left out = your own radius). near = a landmark from "
    "describe_world (left out: the plaza); a free spot beside it is picked for you, so leave offset "
    "([x, 0, z] m) out unless the user gave an exact place. The piece is drawn low poly (a few flat "
    "sides, faceted) and scaled to size metres across (5..50, left out: 25; \"huge\" ~45, \"small\" ~8); "
    "it animates live. "
    "Returns an image line (MEDIA:...) for its own line in your reply, a shape meter (numbers to steer "
    "by) and fix-it errors or warnings. place=true puts it in the world once the warnings are fixed (on "
    f"round {MAX_VIBE_ROUNDS} it places as it is); the same name again replaces your earlier one.")

VIBE_SCRIPT = """from worldgen import vibe as V, spec as S
import sys
V.F.set_meaning({mood!r}, {fingerprint!r})
CODE = {code!r}
r = V.check(CODE, {strands!r})
if not r["ok"]:
    print({tag!r} + r["problems"][0])
    sys.exit(3)
for w in r["warnings"]:
    print({wtag!r} + w)
print({mtag!r} + V.meter(r["stats"]))
try:
    parts = V.parts(CODE, {strands!r}, density={density!r}, size={size!r})
except V.F.SdfError as e:
    print({tag!r} + str(e))
    sys.exit(3)
S.write(S.asset({name!r}, parts, near={near!r}, offset={offset!r}, role="sculpture"))
"""


PIECE_SIZE, PIECE_SIZE_RANGE = 25.0, (5.0, 50.0)  # metres across; worldgen/vibe.py FIT, FIT_RANGE


def _piece_size(size):
    """(metres, None) or (None, error) for a tool's size argument."""
    if size is None or size == "":
        return PIECE_SIZE, None
    try:
        size = float(size)
    except (TypeError, ValueError):
        size = math.nan
    lo, hi = PIECE_SIZE_RANGE
    if not (math.isfinite(size) and lo <= size <= hi):
        return None, f"size must be metres across, {lo:g}..{hi:g} (left out: {PIECE_SIZE:g})"
    return size, None


def vibe_script(name, code, strands, density=None, near="plaza", offset=None, mood=None, fingerprint=None,
                size=None):
    """(script, None) or (None, error): the generator draw_curves runs."""
    size, err = _piece_size(size)
    if err:
        return None, err
    if not isinstance(code, str) or "def curve" not in code or "def radius" not in code:
        return None, "code must be the text of your `def curve(i, s):` and `def radius(i, s):` (+ optional color)"
    if len(code.encode()) > 8000:
        return None, "code is over 8000 characters: simplify it"
    if isinstance(strands, str) and strands.strip().isdigit():
        strands = int(strands.strip())
    if isinstance(strands, float) and strands.is_integer():
        strands = int(strands)
    if isinstance(strands, bool) or not isinstance(strands, int) or not 1 <= strands <= 16:
        return None, "strands must be a whole number 1..16"
    if density is not None:
        try:
            density = float(density)
        except (TypeError, ValueError):
            return None, "density must be a number 0..1 (0 wire-thin, 1 packed) or left out"
        if not (math.isfinite(density) and 0.0 <= density <= 1.0):
            return None, "density must be a number 0..1 (0 wire-thin, 1 packed) or left out"
    if not isinstance(near, str) or not _LANDMARK_RE.match(near):
        return None, 'near must be a landmark name from describe_world, e.g. "plaza"'
    off = None
    if offset is not None:
        off = _num_list(offset, (3,))
        if off is None:
            return None, "offset must be [x, 0, z] metres from the landmark"
    return VIBE_SCRIPT.format(code=code, strands=strands, density=density, size=size, name=name, near=near, offset=off,
                              tag=VIBE_ERROR_TAG, wtag=VIBE_WARNING_TAG, mtag=VIBE_METER_TAG,
                              mood=_clean_mood(mood), fingerprint=_clean_fp(fingerprint)), None


def _tagged(text, tag):
    return [line[len(tag):].strip() for line in (text or "").splitlines() if line.startswith(tag)]


def _hold_until_clean(tool, again, extra_warnings, tag):
    """place_gate for the formula tools: hold placement while warnings remain
    and rounds are left; the last round places as it is."""
    def gate(run, rounds):
        warns = _tagged(run.get("stdout"), tag) + list(extra_warnings) + list(run.get("extra_warnings") or [])
        if warns and rounds < MAX_VIBE_ROUNDS:
            return (f"NOT placed yet: fix ALL the warnings below in one go (keep everything else) and {again} with "
                    f"place=true. This was round {rounds} of {MAX_VIBE_ROUNDS}; round {MAX_VIBE_ROUNDS} "
                    "places it as it is")
        return None
    return gate


def _formula_result(d, n, tool, error_tag, warn_tag, extra_warnings, again):
    """Shared tail of draw_curves / build_sdf: clean one-line errors with the
    language recap, warnings, the meter line and the next step."""
    out_text = d.get("stdout") or ""
    if not d.get("ok") and d.get("stage") == "run":
        msg = next(iter(_tagged(out_text, error_tag)), None)
        if msg:  # the functions' own error: one line, no wrapper traceback
            d["error"] = msg
            for k in ("traceback", "stdout", "line"):
                d.pop(k, None)
            d["next"] = f"fix exactly that and {again}"
    if not d.get("ok") and d.get("stage") in ("run", "check"):
        d["recap"] = LANGUAGE_RECAP
    warns = _tagged(out_text, warn_tag) + list(extra_warnings)
    for k in ("fit_warning", "reads_as_warning"):
        if d.get(k):
            warns.append(d.pop(k))
    if warns:
        d["warnings"] = warns
    meter = next(iter(_tagged(out_text, VIBE_METER_TAG)), None)
    if meter:
        d["meter"] = meter
    if d.get("ok"):
        d.pop("stdout", None)
        rounds = d.get("preview_round") or 1
        if d.get("placed"):
            d["next"] = ("show the image line, say it's placed and where (it moves live in the world)"
                         + ("; say in a line what the warnings still ask for" if warns else ""))
        elif d.get("held"):
            pass  # the gate's own next step
        elif warns and rounds < MAX_VIBE_ROUNDS:
            d["next"] = (f"it built, but fix ALL the warnings below in one go (keep everything else) and {again}. "
                         f"This was round {rounds} of {MAX_VIBE_ROUNDS}")
        else:
            d["next"] = f"show the image line; to put it in the world call {tool} again with the same code and place=true"
    return d


def _draw_curves(name, code, strands, intent="", density=None, near="", offset=None, place=False,
                 force=False, views=None, size=None):
    n = _file_name(name)
    if not n:
        return _err('name must be the asset name, e.g. "slow_bloom" (lowercase a-z 0-9 _ -, max 40)', stage="check")
    mood, fp, mline, mreal = _meaning_args(intent)
    script, err = vibe_script(n, code, strands, density, near or _home_landmark() or "plaza", offset, mood, fp, size)
    again = f'call draw_curves again with the WHOLE code and the same name "{n}"'
    if err:
        return {"ok": False, "stage": "check", "error": err, "next": f"fix that and {again}",
                "recap": LANGUAGE_RECAP}
    extra = _formula_extra_warnings(code, mreal, n, "draw_curves")
    d = _build(n, script, intent, "", place, force, views, tool="draw_curves", critique=False,
               place_gate=_hold_until_clean("draw_curves", again, extra, VIBE_WARNING_TAG),
               **_spot_args(near, offset))
    d["meaning"] = mline
    return _formula_result(d, n, "draw_curves", VIBE_ERROR_TAG, VIBE_WARNING_TAG, extra, again)


def formula_text(d):
    """A formula tool's result as text: build_text plus meter, warnings and
    (after a failure) the language recap."""
    text = build_text(d)
    if d.get("meaning"):
        text += "\n" + d["meaning"]
    if d.get("meter"):
        text += "\n" + d["meter"]
    if d.get("reads_as"):
        text += "\n" + reads_as_line(d["reads_as"])
    elif d.get("reads_as_note"):
        text += "\n" + d["reads_as_note"]
    if d.get("warnings"):
        text += "\nwarnings (fix them):\n" + "\n".join(f"- {w}" for w in d["warnings"])
    if d.get("recap"):
        text += "\n" + d["recap"]
    return text


@server.tool(description=DRAW_CURVES_DOC)
@_any_world
def draw_curves(name: str, code: str, strands: int, intent: str, density: float | None = None,
                near: str = "", offset: list | str | None = None, place: bool = False,
                force: bool = False, size: float | None = None) -> str:
    return formula_text(_draw_curves(name, code, strands, intent, density, near, offset, place, force,
                                     size=size))


# ---------------------------------------------------------------- reads-as check
# docs/world.md "Object mode: reads-as check": the object's own preview views
# go to vision-mcp's /reads_as (CLIP, snibbly CPU) with the subject the model
# named plus everyday things it could be mistaken for. If something else wins,
# that is a warning, which holds placing like a floating part: the model sees
# "reads as dinosaur 0.83, not dragon 0.14" and changes what tells them apart.
# The labels are words to compare against, not shapes: nothing here is drawn.

READS_AS_LABELS = (
    "house", "cottage", "barn", "shed", "tower", "castle", "church", "windmill", "lighthouse", "bridge", "tent",
    "fence", "wall", "gate", "bench", "chair", "table", "bed", "lamp", "street lamp", "mailbox", "well",
    "tree", "pine tree", "bush", "flower", "mushroom", "rock", "statue", "robot", "person",
    "car", "truck", "bus", "tractor", "train", "boat", "ship", "airplane", "helicopter", "rocket", "bicycle",
    "motorcycle", "cat", "dog", "horse", "cow", "pig", "sheep", "rabbit", "bird", "duck", "fish", "dinosaur",
    "dragon", "box", "barrel")
# Never taller, wider or longer than SMALL_M in real life. The pictures carry
# no scale, so a 9 m general store with a flat porch roof on posts read as
# "table" (2026-12-29): anything bigger isn't compared with these.
READS_AS_SMALL = frozenset({
    "bench", "chair", "table", "bed", "lamp", "mailbox", "flower", "mushroom", "bicycle", "motorcycle", "cat", "dog",
    "pig", "sheep", "rabbit", "bird", "duck", "fish", "box", "barrel", "person"})
SMALL_M = 4.0
READS_AS_TOP = 4
# In the town these are close enough: a bakery that reads as "house" is a
# building like it should be, and there are no better words to compare with.
BUILDING_LABELS = ("house", "cottage", "barn", "shed")


def _norm_label(text):
    return " ".join(re.sub(r"[^a-z0-9 ]+", " ", str(text or "").lower()).split())[:60]


def reads_as_labels(subject, size=None):
    """The subject first, then the stock labels minus any that overlap it in
    words ("farm tractor" drops "tractor": they would split one meaning) and,
    given its [w, h, d] in metres, any that are never that big."""
    sub = _norm_label(subject)
    words = set(sub.split())
    big = isinstance(size, list) and max(size, default=0) > SMALL_M
    out = [sub]
    for lab in READS_AS_LABELS:
        if lab == sub or words & set(lab.split()) or (big and lab in READS_AS_SMALL):
            continue
        out.append(lab)
    return out


def _sheet_trim(tile):
    """Pixels the view label takes at the top of a tile (preview.js tag:
    font = tile/22, min 11, at y = 6, height = font * 1.9); the same off the
    bottom covers the scale tag on the first tile."""
    font = max(11, round(tile / 22))
    return min(tile // 3, 6 + round(font * 1.9) + 2)


def reads_as(png, info, subject):
    """([[label, p], ...] best first, None) or (None, why not)."""
    if not READS_AS_URL:
        return None, "it is off here"
    sub = _norm_label(subject)
    if not sub:
        return None, "no subject"
    views = (info or {}).get("views") or ["three_quarter"]
    tile = int((info or {}).get("tile") or PREVIEW_SIZE)
    body = {"image": base64.b64encode(png).decode(), "tiles": len(views), "tile": tile, "gap": 4 if len(views) > 1 else 0,
            "trim": _sheet_trim(tile), "labels": reads_as_labels(sub, (info or {}).get("size"))}
    try:
        with _client(READS_AS_URL, READS_AS_TIMEOUT_S) as c:
            r = c.post(READS_AS_URL, json=body)
        if r.status_code != 200:
            return None, f"the vision service answered {r.status_code}"
        ranked = (r.json() or {}).get("ranked")
    except (httpx.HTTPError, ValueError) as e:
        log.warning("reads_as at %s failed: %s", READS_AS_URL, e)
        return None, "the vision service is unreachable"
    if not (isinstance(ranked, list) and ranked and all(isinstance(x, list) and len(x) == 2 for x in ranked)):
        return None, "the vision service answered without a ranking"
    return [[str(lab), round(float(p), 2)] for lab, p in ranked], None


def reads_as_warning(ranked, subject, also=()):
    """A warning when something other than the subject (or `also`) reads best,
    else None."""
    sub = _norm_label(subject)
    top, top_p = ranked[0]
    if top == sub or top in also:
        return None
    mine = next((p for lab, p in ranked if lab == sub), 0.0)
    return (f'it reads as "{top}" ({top_p:.2f}), not "{sub}" ({mine:.2f}) in the preview: make what tells a {sub} '
            f"apart from a {top} bigger and clearer (proportions, the telling parts, their size and place), "
            "keep the rest")


def reads_as_line(ranked):
    return "reads as: " + ", ".join(f"{lab} {p:.2f}" for lab, p in ranked[:READS_AS_TOP])


# ---------------------------------------------------------------- draw_object
# Object mode (docs/world.md "Object mode: draw_object"): a named thing is
# drawn by the model as flat side / front / top outlines per part (or a
# lathe profile); worldgen.objects (manifold3d, in worldgen-runner) carves
# the solid all of a part's views agree on. The parts travel as a JSON
# string literal that the fixed script json.loads: nothing the model sends
# becomes Python. Feedback is mechanical (bad outlines, views that miss each
# other, floating parts) and warnings hold placing, as in the formula tools.

OBJECT_ERROR_TAG = "OBJECT ERROR: "
OBJECT_WARNING_TAG = "OBJECT WARNING: "
OBJECT_MAX_BYTES = 24000
OBJECT_SCALE_RANGE = (0.1, 20.0)
OBJECT_VIEWS = ["three_quarter", "front", "side"]  # what a thing is reads from these; top rarely helps

DRAW_OBJECT_DOC = (
    "Build a named THING (a cottage, a lamp, a pet, a vehicle, people, a plant, furniture) as a faceted "
    "low-poly object from flat outlines YOU draw (load skill_view(\"world-builder\") first). parts = list of "
    "{name, color, and views: \"side\" [[x,y]...], \"front\" [[z,y]...], \"top\" [[x,z]...] or ranges "
    "\"length\"/\"height\"/\"width\" [from,to]}; each part = the solid all its views agree on. Metres, "
    "ground y=0, the object faces +x, z = its left side."
    "\n\nAlso per part: \"lathe\" [[radius, y]...] + \"at\" [x, z] + \"sides\" 5..8 (round parts), \"mirror\": "
    "true (copy across z=0: draw one of a pair, z>0), \"repeat\": {\"count\", \"step\": [dx,dy,dz]}. palette = "
    "{name: \"#rrggbb\"} (3-6 flat colours), plan = one line of the parts, intent = the user's words, scale "
    "0.1..20 enlarges it (real size = 1). subject = what it is in 1-3 words (\"tractor\"): the preview is "
    "checked for what it READS AS. Floating parts, or a preview that reads as something else, are WARNINGS "
    f"that hold placing until fixed (round {MAX_VIBE_ROUNDS} places it as it is). near / offset / place / "
    "force as in draw_curves. lot = a free plot of the town (town_plan lists them) instead of near / offset. "
    "Returns an image line (MEDIA:...).")

OBJECT_RECAP = (
    'Object mode recap (skill_view("world-builder") has the full card): every part needs views or ranges '
    "bounding x, y and z (side [x,y] + front [z,y] is usual; length/height/width ranges instead of a view; all "
    "three ranges = a block) OR a lathe profile with at [x,z]. Views of one part cover the same span on the "
    "axis they share. Outlines: 3..64 points in order around the edge, no crossing. Pairs: draw one off-centre "
    "with \"mirror\": true. Colours: palette names or \"#rrggbb\".")

OBJECT_SCRIPT = """from worldgen import objects as O, spec as S
import json, sys
OBJ = json.loads({obj!r})
r = O.check(OBJ)
if not r["ok"]:
    print({tag!r} + " | ".join(r["problems"][:6]))
    sys.exit(3)
for w in r["warnings"]:
    print({wtag!r} + w)
st = r["stats"]
print({mtag!r} + "object: %d parts, %d pieces, size x %.2f / y %.2f / z %.2f m (before scale), %d triangles" % (
    st["parts"], st["pieces"], st["size_xyz"][0], st["size_xyz"][1], st["size_xyz"][2], st["triangles"]))
built, _, _, _ = O.build(OBJ)
S.write(S.asset({name!r}, O.to_spec_parts(built, scale={scale!r}), near={near!r}, offset={offset!r}, role="prop"))
"""


def _json_arg(v, kind):
    """A list/dict argument that may arrive as JSON text."""
    if isinstance(v, str):
        try:
            v = json.loads(v)
        except ValueError as e:
            return None, f"{kind} is not valid JSON: {e}"
    return v, None


def object_script(name, parts, palette=None, plan="", scale=1.0, near="plaza", offset=None):
    """(script, None) or (None, error): the generator draw_object runs."""
    parts, err = _json_arg(parts, "parts")
    if err:
        return None, err
    if not isinstance(parts, list) or not parts or not all(isinstance(p, dict) for p in parts):
        return None, ('parts must be a list of part objects, e.g. [{"name": "body", "color": "main", '
                      '"side": [...], "front": [...]}]')
    palette, err = _json_arg(palette if palette not in (None, "") else {}, "palette")
    if err:
        return None, err
    if not isinstance(palette, dict):
        return None, 'palette must be {"name": "#rrggbb", ...}'
    try:
        scale = 1.0 if scale in (None, "") else float(scale)
    except (TypeError, ValueError):
        scale = math.nan
    if not (math.isfinite(scale) and OBJECT_SCALE_RANGE[0] <= scale <= OBJECT_SCALE_RANGE[1]):
        return None, f"scale must be {OBJECT_SCALE_RANGE[0]:g}..{OBJECT_SCALE_RANGE[1]:g} (1 = real size)"
    obj = json.dumps({"plan": str(plan or "")[:300], "palette": palette, "parts": parts}, separators=(",", ":"))
    if len(obj.encode()) > OBJECT_MAX_BYTES:
        return None, f"the parts are over {OBJECT_MAX_BYTES // 1000} KB: fewer points, use mirror / repeat"
    if not isinstance(near, str) or not _LANDMARK_RE.match(near):
        return None, 'near must be a landmark name from describe_world, e.g. "plaza"'
    off = None
    if offset is not None:
        off = _num_list(offset, (3,))
        if off is None:
            return None, "offset must be [x, 0, z] metres from the landmark"
    return OBJECT_SCRIPT.format(obj=obj, name=name, scale=scale, near=near, offset=off, tag=OBJECT_ERROR_TAG,
                                wtag=OBJECT_WARNING_TAG, mtag=VIBE_METER_TAG), None


# ---------------------------------------------------------------- the town
# docs/world/town.md. The town's world document says what kind of place it is
# ("town": spirit, palette, streets, floor, max_size, lots) and never what to
# build: that is the agent's. A lot is an offer, a spot whose place, facing
# and size are already worked out, because local models are weak at layout.

FACING = {"south": 0, "east": 90, "north": 180, "west": 270}  # rotate_y that turns +Z (an asset's front) there


def _in_town():
    return bool(TOWN) and _target.get() == TOWN


def _town_doc():
    """(the "town" part of the town's world document + its name, None) or (None, error)."""
    if not TOWN:
        return None, _err("there is no town here: leave lot out")
    with _in_world(TOWN):
        status, j, _ = _world("GET", "/api/world")
    if status != 200:
        return None, _api_error(status, j)
    doc = (j or {}).get("world") or {}
    if not isinstance(doc.get("town"), dict):
        return None, _err(f'the world "{TOWN}" has no town plan (docs/world/town.md)')
    return {**doc["town"], "name": doc.get("name") or TOWN}, None


def _lot_rect(lot):
    (x, z), (w, d) = lot["at"], lot["size"][:2]
    if lot.get("facing") in ("east", "west"):  # the frontage runs along z
        w, d = d, w
    return [x - w / 2, z - d / 2, x + w / 2, z + d / 2]


def _on_lots(town):
    """{lot id: names standing on it}, and the names that stand on none."""
    with _in_world(TOWN):
        _, rects, _ = _layout()
    rects = rects or {}
    taken = {x["id"]: [n for n, r in rects.items() if _touch(r[:4], _lot_rect(x), -0.5)] for x in town.get("lots") or []}
    used = {n for ns in taken.values() for n in ns}
    return taken, [n for n in rects if n not in used]


def _off_floor(rect, floor):
    """Does a footprint leave the flat valley floor (a rounded rectangle)?"""
    if not floor:
        return False
    c = floor.get("corner", 0)
    def out(x, z):
        qx, qz = abs(x) - (floor["x"] - c), abs(z) - (floor["z"] - c)
        return math.hypot(max(qx, 0), max(qz, 0)) + min(max(qx, qz), 0) - c > 0.01
    return any(out(x, z) for x in (rect[0], rect[2]) for z in (rect[1], rect[3]))


def _size_words(size):
    return f"{size[0]:g} m wide x {size[1]:g} m deep x {size[2]:g} m high"


@server.tool()
def town_plan() -> str:
    """The town: its spirit, its story so far, its colours, what stands there
    and which plots are free. Call it before building anything in the town.
    What to build is your decision."""
    town, err = _town_doc()
    if err:
        return f"FAILED: {err['error']}"
    taken, loose = _on_lots(town)
    lines = [town.get("spirit") or town["name"], "", *_story_so_far(),
             "", "colours (use these names, 3 to 5 of them): " + ", ".join(f"{k} {v}" for k, v in (town.get("palette") or {}).items()),
             "", "STANDING: " + (", ".join([f"{n} (plot {i})" for i, ns in taken.items() for n in ns] + loose) or "nothing yet"),
             "", "FREE PLOTS (an offer: place and facing are worked out for you):"]
    lines += [f"- {x['id']}: {x['where']}; at most {_size_words(x['size'])}" for x in town.get("lots") or [] if not taken[x["id"]]] or ["- none"]
    lines += ["", 'next: decide what the town needs, then draw_object(name="<yours>", lot="<plot>", parts=..., intent=..., subject=..., '
              'place=true): on a plot its front (+x) turns to the street by itself. Anything else (a wagon, a fence, a tree) goes '
              f'anywhere on the valley floor: world="{TOWN}" with near / offset, or neither for a free spot. Once it is PLACED, town_journal.']
    return "\n".join(lines)


# The town's memory (docs/world/town.md "The journal"): what happened, who
# lives there, what is still open. It is the town's own, not the agent's
# general memory: town_plan reads it back before every build, so the story
# carries on. Plain JSON plus a page, next to the previews (served on the
# tailnet). An entry needs something that really stands in the town.

JOURNAL_LIMITS = {"title": 80, "story": 900, "summary": 1200, "who": 160, "thread": 200}
JOURNAL_PEOPLE = 40
JOURNAL_THREADS = 6
_journal_lock = threading.Lock()


def _journal_dir():
    return os.path.join(PREVIEW_DIR, TOWN)


def _journal():
    try:
        with open(os.path.join(_journal_dir(), "journal.json"), encoding="utf-8") as f:
            j = json.load(f)
    except FileNotFoundError:
        j = {}
    return {"summary": "", "people": [], "threads": [], "entries": [], **j}


def _clip(text, limit):
    """At most `limit` characters, cut at the end of a sentence if there is one."""
    text = " ".join(str(text or "").split())
    if len(text) <= limit:
        return text
    cut = text[:limit]
    end = max(cut.rfind(x) for x in (". ", "! ", "? "))
    return cut[:end + 1] if end > limit // 2 else cut.rstrip() + "..."


def _story_so_far():
    """The journal as town_plan shows it."""
    try:
        j = _journal()
    except (OSError, ValueError) as e:
        return [f"THE STORY SO FAR: the journal can't be read ({e}); don't write to it"]
    if not j["entries"]:
        return ["THE STORY SO FAR: nothing has happened yet. What you add is the first thing in the town."]
    lines = [f"THE STORY SO FAR: {j['summary']}"]
    if j["people"]:
        lines.append("PEOPLE: " + "; ".join(f"{p['name']}, {p['who']}" for p in j["people"]))
    if j["threads"]:
        lines.append("STILL OPEN: " + " | ".join(j["threads"]))
    return lines + ["LATEST: " + " | ".join(f"{e['at'][:10]} {e['title']} ({e['asset']}): {e['story']}" for e in j["entries"][-3:])]


@server.tool()
def town_journal(asset: str, title: str, story: str, summary: str, people: list | str | None = None,
                 threads: list | str | None = None) -> str:
    """Write down what you just added to the town, once it is placed: this is
    the town's memory, and town_plan shows it before the next build. asset =
    its name. title = a few words. story = 2 to 4 sentences, told like a
    storyteller to someone who will never see the plan: what happened, to whom,
    and why this stands here now. No coordinates, sizes, plot names, part lists
    or tool words, here or in the summary and threads. summary = the whole story of the town so far,
    rewritten in up to 8 sentences. people = [{"name", "who"}], only new or
    changed ones. threads = up to 6 things still open, the full list: drop
    what is settled."""
    town, err = _town_doc()
    if err:
        return f"FAILED: {err['error']}"
    with _in_world(TOWN):
        _, rects, _ = _layout()
    name = str(asset or "").strip()
    if name not in (rects or {}):
        return (f'FAILED: nothing called "{name}" stands in {town["name"]}, so nothing was written. '
                f'Standing: {", ".join(rects or {}) or "nothing"}')
    people, perr = _json_arg(people or [], "people")
    threads, terr = _json_arg(threads or [], "threads")
    if perr or terr or not isinstance(people, list) or not isinstance(threads, list):
        return f'FAILED: {perr or terr or "people and threads are lists"}'
    if not all(isinstance(p, dict) and p.get("name") for p in people):
        return 'FAILED: people must be [{"name": "...", "who": "..."}]'
    entry = {"asset": name, "at": _now_iso(), "title": _clip(title, JOURNAL_LIMITS["title"]),
             "story": _clip(story, JOURNAL_LIMITS["story"])}
    new_summary = _clip(summary, JOURNAL_LIMITS["summary"])
    if not (entry["title"] and entry["story"] and new_summary):
        return "FAILED: title, story and summary are all needed"
    with _journal_lock:
        try:
            j = _journal()
            os.makedirs(_journal_dir(), exist_ok=True)
            shot = _gallery_get(name).get("image")
            if shot and os.path.exists(os.path.join(PREVIEW_DIR, shot)):  # its own copy: previews get pruned
                entry["image"] = f"{name}-{hashlib.sha256(shot.encode()).hexdigest()[:8]}.png"
                shutil.copyfile(os.path.join(PREVIEW_DIR, shot), os.path.join(_journal_dir(), entry["image"]))
            last = j["entries"][-1] if j["entries"] else {}
            if last.get("asset") == name and last.get("at", "")[:10] == entry["at"][:10]:
                j["entries"].pop()  # said again, better: one entry per build
            j["entries"].append(entry)
            j["summary"] = new_summary
            who = {p["name"]: p for p in j["people"]}
            for p in people:
                n = _clip(p["name"], 60)
                who[n] = {"name": n, "who": _clip(p.get("who"), JOURNAL_LIMITS["who"])}
            j["people"] = list(who.values())[-JOURNAL_PEOPLE:]
            j["threads"] = [t for t in (_clip(t, JOURNAL_LIMITS["thread"]) for t in threads) if t][:JOURNAL_THREADS]
            _write_json(os.path.join(_journal_dir(), "journal.json"), j)
            tmp = os.path.join(_journal_dir(), "index.html.tmp")
            with open(tmp, "w", encoding="utf-8", newline="\n") as f:
                f.write(render_journal(j, town["name"]))
            os.replace(tmp, os.path.join(_journal_dir(), "index.html"))
        except (OSError, ValueError) as e:
            return f"FAILED: the journal could not be written: {e}"
    return (f'WRITTEN: "{entry["title"]}", entry {len(j["entries"])} of the town journal. {PREVIEW_PUBLIC_URL}/{TOWN}/\n'
            "next: tell the user in a line or two what happened in the town")


def render_journal(j, name):
    """The journal as a page for a phone. Everything the model wrote is escaped."""
    e = html.escape
    cards = []
    for x in reversed(j["entries"]):
        day = datetime.fromisoformat(x["at"])
        img = f'<img loading="lazy" src="{e(x["image"])}" alt="{e(x["asset"])}">' if x.get("image") else ""
        cards.append(f'<article>{img}<div class="t"><time>{day:%B} {day.day}, {day.year}</time><h2>{e(x["title"])}</h2>'
                     f'<p>{e(x["story"])}</p></div></article>')
    people = "".join(f'<li><b>{e(p["name"])}</b> {e(p["who"])}</li>' for p in j["people"])
    threads = "".join(f"<li>{e(t)}</li>" for t in j["threads"])
    return f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{e(name)}: the town journal</title>
<style>
:root {{ color-scheme: light dark; --bg: #f3efe7; --card: #fffdf8; --ink: #2b2621; --soft: #7a6f62; --line: #ddd3c2; }}
@media (prefers-color-scheme: dark) {{ :root {{ --bg: #1d1a17; --card: #28241f; --ink: #ece5d9; --soft: #a79b8a; --line: #3d372f; }} }}
body {{ margin: 0; padding: 20px 16px 48px; background: var(--bg); color: var(--ink); font: 17px/1.55 Georgia, serif; }}
main {{ max-width: 640px; margin: 0 auto; }}
h1 {{ font-size: 30px; margin: 0 0 8px; }} h2 {{ font-size: 21px; margin: 2px 0 6px; }} h3 {{ font-size: 17px; margin: 22px 0 4px; }}
a {{ color: inherit; }} p {{ margin: 0 0 10px; }} ul {{ margin: 0; padding-left: 20px; }}
time {{ color: var(--soft); font-size: 14px; }}
article {{ background: var(--card); border: 1px solid var(--line); border-radius: 10px; overflow: hidden; margin: 18px 0; }}
article img {{ display: block; width: 100%; height: auto; }} .t {{ padding: 12px 16px 6px; }}
</style></head><body><main>
<h1>{e(name)}</h1>
<p>{e(j["summary"])}</p>
<p><a href="{e(WORLD_PUBLIC_URL)}/?world={e(TOWN)}">Walk through the town</a></p>
{f"<h3>Who lives here</h3><ul>{people}</ul>" if people else ""}
{f"<h3>Still open</h3><ul>{threads}</ul>" if threads else ""}
{"".join(cards)}
</main></body></html>
"""


def _town_fit(limit, scale, where):
    """fit() for _build: the preview's [w, h, d] against [width, depth, height]."""
    def fit(size):
        if not (isinstance(size, list) and len(size) == 3 and all(isinstance(v, (int, float)) and v > 0 for v in size)):
            return None
        w, h, d = size
        ratio = min(limit[0] / w, limit[1] / d, limit[2] / h)
        if ratio >= 0.98:
            return None
        return (f"too big: it is {_size_words([round(w, 1), round(d, 1), round(h, 1)])} and {where} takes at most "
                f"{_size_words(limit)}. Keep the parts and pass "
                + (f"scale={math.floor(scale * ratio * 100) / 100:g}" if scale else f"a size {ratio:.2f} times this one"))
    return fit


def _scale_of(v):
    try:
        return float(v or 1.0)
    except (TypeError, ValueError):
        return 1.0  # object_script reports the bad value


def _draw_in_town(name, parts, lot_id="", intent="", palette=None, plan="", scale=1.0, near="", offset=None, place=False,
                  force=False, subject=""):
    """draw_object in the town: the town's colours, a size limit, and with a
    lot also the place and the facing."""
    town, err = _town_doc()
    if err:
        return {**err, "stage": "check"}
    palette, perr = _json_arg(palette if palette not in (None, "") else {}, "palette")
    if perr or not isinstance(palette, dict):
        return _err(perr or 'palette must be {"name": "#rrggbb", ...}', stage="check")
    kw = {"near": near, "offset": offset}
    limit, where = town.get("max_size"), "one thing in the town"
    if lot_id:
        lots = {x["id"]: x for x in town.get("lots") or []}
        lot, (taken, _) = lots.get(lot_id), _on_lots(town)
        free = "free plots: " + (", ".join(k for k in lots if not taken[k]) or "none; build beside the plots")
        if not lot:
            return _err(f'no plot "{lot_id}" in {town["name"]}', stage="check", next=free)
        others = [n for n in taken[lot_id] if n != _file_name(name)]
        if others:
            return _err(f'plot "{lot_id}" is taken by {", ".join(others)}', stage="check",
                        next=f"{free}. To change what stands there, build it again under its own name")
        kw = {"placement": {"at": lot["at"], "rotate_y": FACING.get(lot.get("facing"), 0)}}
        limit, where = lot["size"], f'plot "{lot_id}"'
    d = _draw_object(name, parts, intent, {**palette, **(town.get("palette") or {})}, plan, scale, place=place, force=force,
                     subject=subject, fit=_town_fit(limit, _scale_of(scale), where) if limit else None, **kw)
    if lot_id and d.get("next") and not d.get("placed"):
        d["next"] = d["next"].replace("the same name ", f'the same lot="{lot_id}" and name ')
    if d.get("placed"):
        d["next"] = f'write it down: town_journal(asset="{d["name"]}", ...); then ' + d["next"]
    return d


def _draw_object(name, parts, intent="", palette=None, plan="", scale=1.0, near="", offset=None, place=False,
                 force=False, views=None, subject="", placement=None, fit=None):
    n = _file_name(name)
    if not n:
        return _err('name must be the asset name, e.g. "red_cottage" (lowercase a-z 0-9 _ -, max 40)', stage="check")
    again = f'call draw_object again with the WHOLE parts list and the same name "{n}"'
    script, err = object_script(n, parts, palette, plan, scale, near or _home_landmark() or "plaza", offset)
    if err:
        return {"ok": False, "stage": "check", "error": err, "next": f"fix that and {again}", "recap": OBJECT_RECAP}
    subject = _norm_label(subject)
    d = _build(n, script, intent, plan, place, force, views or OBJECT_VIEWS, tool="draw_object", critique=False,
               place_gate=_hold_until_clean("draw_object", again, [], OBJECT_WARNING_TAG),
               subject=subject, placement=placement, fit=fit, **({} if placement else _spot_args(near, offset)))
    d = _formula_result(d, n, "draw_object", OBJECT_ERROR_TAG, OBJECT_WARNING_TAG, [], again)
    if d.get("recap"):
        d["recap"] = OBJECT_RECAP
    if d.get("ok") and not subject:
        d["reads_as_note"] = 'no reads-as check: pass subject="<what it is>" next time'
    if d.get("ok") and not d.get("placed") and not d.get("held") and not d.get("warnings"):
        d["next"] = ("look at the image: if a part is missing or misplaced, or the proportions read wrong, fix it "
                     f"and {again}; else show the image line, and to put it in the world call draw_object again "
                     "with the same parts and place=true")
    return d


@server.tool(description=DRAW_OBJECT_DOC)
@_any_world
def draw_object(name: str, parts: list | str, intent: str, subject: str = "", palette: dict | str | None = None,
                plan: str = "", scale: float = 1.0, near: str = "", offset: list | str | None = None,
                place: bool = False, force: bool = False, lot: str = "") -> str:
    name = re.sub(r"[^a-z0-9_-]+", "_", str(name or "").strip().lower()).strip("_-")[:40]  # "General Store" is fine too
    lot = str(lot or "").strip()
    if lot and _target.get() not in ("", TOWN):
        return f'FAILED: plots are only in "{TOWN}"; in this world leave lot out'
    if lot or _in_town():
        with _in_world(TOWN):
            return formula_text(_draw_in_town(name, parts, lot, intent, palette, plan, scale, near, offset, place, force, subject))
    return formula_text(_draw_object(name, parts, intent, palette, plan, scale, near, offset, place, force,
                                     subject=subject))


# ---------------------------------------------------------------- grow_fractal
# Fractal mode (docs/world.md "Fractal mode: grow_fractal"): the model writes
# motif(s) + child(k, p) + thickness(level, s) (+ tint); worldgen.fractal
# writes that rule into curve/radius/color (one strand per copy, up to 256)
# and reuses vibe's compiler, fit, stand-ins and animated flow part. Same
# runner isolation, MEANING / IDEAS / meaning numbers, warnings and hold.

FRACTAL_LEVELS = ("all", "leaves")

GROW_FRACTAL_DOC = (
    "Grow a self-similar fractal from YOUR rule (load skill_view(\"world-builder\") first). code: "
    "`def motif(s):` -> vec3 (the piece every copy is made of, s 0..1, about 1 long), `def child(k, p):` "
    "-> vec3 (where copy k = 0..copies-1 puts point p of its parent: shrink, turn, shift), `def "
    "thickness(level, s):` -> float, optional `def tint(level, s):` -> vec3. Formula language, not Python: "
    "no `if` blocks (use `a if c else b`), ONE return last, t = time. copies 1..8, depth 1..6."
    "\n\nStart code with `# MEANING: ...` and `# IDEAS: <1-2 known concepts, inspire(\"grow_fractal\")>`, "
    "then a short PLAN. levels = \"all\" (every level drawn: branching forms) or \"leaves\" (only the "
    "deepest: curves that replace each piece). At most 256 pieces (copies^depth). Thickness is in motif "
    "units and shrinks with each copy by itself. intent = the user's words: mood_* and meaning(k) work here "
    "too. t in child (a slow turn, a breathing scale) animates every level. near / offset / density / "
    "size / place as in draw_curves (low-poly square sticks); it places once the warnings are fixed (round "
    f"{MAX_VIBE_ROUNDS} places it as it is).")

FRACTAL_SCRIPT = """from worldgen import fractal as FR, spec as S
import sys
FR.F.set_meaning({mood!r}, {fingerprint!r})
CODE = {code!r}
r = FR.check(CODE, {copies!r}, {depth!r}, {levels!r})
if not r["ok"]:
    print({tag!r} + r["problems"][0])
    sys.exit(3)
for w in r["warnings"]:
    print({wtag!r} + w)
print({mtag!r} + FR.meter(r["stats"]))
try:
    parts = FR.parts(CODE, {copies!r}, {depth!r}, {levels!r}, density={density!r}, size={size!r})
except FR.F.SdfError as e:
    print({tag!r} + str(e))
    sys.exit(3)
S.write(S.asset({name!r}, parts, near={near!r}, offset={offset!r}, role="sculpture"))
"""


def _whole(v, lo, hi):
    if isinstance(v, str) and v.strip().isdigit():
        v = int(v.strip())
    if isinstance(v, float) and v.is_integer():
        v = int(v)
    return v if isinstance(v, int) and not isinstance(v, bool) and lo <= v <= hi else None


def fractal_script(name, code, copies, depth, levels="all", density=None, near="plaza", offset=None, mood=None,
                   fingerprint=None, size=None):
    """(script, None) or (None, error): the generator grow_fractal runs."""
    size, err = _piece_size(size)
    if err:
        return None, err
    if not isinstance(code, str) or "def motif" not in code or "def child" not in code or "def thickness" not in code:
        return None, ("code must be the text of your `def motif(s):`, `def child(k, p):` and "
                      "`def thickness(level, s):` (+ optional `def tint(level, s):`)")
    if len(code.encode()) > 8000:
        return None, "code is over 8000 characters: simplify it"
    c, d = _whole(copies, 1, 8), _whole(depth, 1, 6)
    if c is None:
        return None, "copies must be a whole number 1..8 (children per piece)"
    if d is None:
        return None, "depth must be a whole number 1..6 (levels of copies)"
    if levels not in FRACTAL_LEVELS:
        return None, 'levels must be "all" (every level: branching) or "leaves" (only the deepest)'
    total = c ** d if levels == "leaves" else sum(c ** k for k in range(d + 1))
    if total > 256:
        return None, f"{c} copies x {d} levels = {total} pieces; at most 256: fewer copies or one level less"
    if density is not None:
        try:
            density = float(density)
        except (TypeError, ValueError):
            return None, "density must be a number 0..1 or left out"
        if not (math.isfinite(density) and 0.0 <= density <= 1.0):
            return None, "density must be a number 0..1 or left out"
    if not isinstance(near, str) or not _LANDMARK_RE.match(near):
        return None, 'near must be a landmark name from describe_world, e.g. "plaza"'
    off = None
    if offset is not None:
        off = _num_list(offset, (3,))
        if off is None:
            return None, "offset must be [x, 0, z] metres from the landmark"
    return FRACTAL_SCRIPT.format(code=code, copies=c, depth=d, levels=levels, density=density, size=size, name=name,
                                 near=near, offset=off, tag=VIBE_ERROR_TAG, wtag=VIBE_WARNING_TAG,
                                 mtag=VIBE_METER_TAG, mood=_clean_mood(mood),
                                 fingerprint=_clean_fp(fingerprint)), None


def _grow_fractal(name, code, copies, depth, intent="", levels="all", density=None, near="", offset=None,
                  place=False, force=False, views=None, size=None):
    n = _file_name(name)
    if not n:
        return _err('name must be the asset name, e.g. "frost_rule" (lowercase a-z 0-9 _ -, max 40)', stage="check")
    mood, fp, mline, mreal = _meaning_args(intent)
    script, err = fractal_script(n, code, copies, depth, levels, density, near or _home_landmark() or "plaza", offset, mood, fp,
                                 size)
    again = f'call grow_fractal again with the WHOLE code and the same name "{n}"'
    if err:
        return {"ok": False, "stage": "check", "error": err, "next": f"fix that and {again}",
                "recap": LANGUAGE_RECAP}
    extra = _formula_extra_warnings(code, mreal, n, "grow_fractal")
    d = _build(n, script, intent, "", place, force, views, tool="grow_fractal", critique=False,
               place_gate=_hold_until_clean("grow_fractal", again, extra, VIBE_WARNING_TAG),
               **_spot_args(near, offset))
    d["meaning"] = mline
    return _formula_result(d, n, "grow_fractal", VIBE_ERROR_TAG, VIBE_WARNING_TAG, extra, again)


@server.tool(description=GROW_FRACTAL_DOC)
@_any_world
def grow_fractal(name: str, code: str, copies: int, depth: int, intent: str, levels: str = "all",
                 density: float | None = None, near: str = "", offset: list | str | None = None,
                 place: bool = False, force: bool = False, size: float | None = None) -> str:
    return formula_text(_grow_fractal(name, code, copies, depth, intent, levels, density, near, offset, place,
                                      force, size=size))


# build_sdf's tool entry sits here: its description shares the vibe constants.

BUILD_SDF_DOC = (
    "Sculpt ONE intricate solid as a distance FIELD you write (load skill_view(\"world-builder\") first). "
    "formula: `def sdf(p):` -> float (negative inside; p = vec3 in metres, +Y up, ground y = 0), optional "
    "`def color(p):` -> vec3 rgb 0..1. Same formula language as draw_curves: no `if` blocks (use `a if c "
    "else b`), no lists, ONE return last, t = time. For lattices, folds, porous, twisted and warped forms: "
    "never a stack of spheres, boxes or cylinders."
    "\n\nStart the formula with `# MEANING: <qualities of the request> -> <what each sets>` and `# IDEAS: "
    "<1-2 known concepts from inspire>`. intent = the "
    "user's words: mood_* and meaning(k) work here too (see draw_curves). Vocabulary: "
    "everything draw_curves has, plus sdSphere sdBox sdRoundBox sdEllipsoid sdCylinder sdCone sdCapsule "
    "sdTorus sdOctahedron, min max smin smax smoothSubtract onion, twist bend repeat repeatLimited. "
    "bounds = [[x0, y0, z0], [x1, y1, z1]], a box a little larger than the form. near / offset = where, "
    "as in draw_curves (a free spot is picked). render = \"shader\" (smooth live surface, default) | "
    "\"mesh\" | \"both\". Returns an image line (MEDIA:...) and fix-it errors or warnings; place=true puts "
    f"it in the world once the warnings are fixed (round {MAX_VIBE_ROUNDS} places it as it is).")


@server.tool(description=BUILD_SDF_DOC)
@_any_world
def build_sdf(name: str, formula: str, bounds: list | str, intent: str, brief: str = "", near: str = "",
              offset: list | str | None = None, render: str = "shader", color: str = "#b0b8c8",
              place: bool = False, force: bool = False) -> str:
    return formula_text(_build_sdf(name, formula, bounds, intent, brief, near, offset, render, color, place,
                                   force))


# ---------------------------------------------------------------- inspire
# docs/world.md "Inspiration": a random handful from a ~100-entry library of
# well-known geometric concepts (inspiration.py), names + one line each, no
# formulas. The randomness is ours, so pieces don't converge on one idea.

INSPIRE_DOC = (
    "A random handful of well-known geometric ideas (knots, spirals, roulettes, minimal surfaces, fractal "
    "folds, waves, lattices, space operations) to recall and combine with your MEANING before you write the "
    "code; call again for different ones. tool = \"draw_curves\" (paths), \"build_sdf\" (fields) or "
    "\"grow_fractal\" (self-similar rules); "
    "count = 3..10.")


@server.tool(description=INSPIRE_DOC)
def inspire(tool: str = "draw_curves", count: int = 6) -> str:
    low = str(tool).strip().lower()
    tool = ("build_sdf" if low in ("build_sdf", "sdf") else
            "grow_fractal" if low in ("grow_fractal", "fractal") else "draw_curves")
    try:
        count = max(3, min(10, int(count)))
    except (TypeError, ValueError):
        count = 6
    return INS.text(INS.draw(tool, count), tool)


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


class DenyPeers:
    """ASGI middleware: 403 for requests from the current addresses of
    `hosts` (worldgen-runner). Addresses are re-resolved every `ttl` s
    (a recreated container gets a new IP); a name that doesn't resolve
    denies nothing -- a runner that's down runs no code either."""

    def __init__(self, app, hosts, ttl=30.0):
        self.app, self.hosts, self.ttl = app, list(hosts), ttl
        self._ips, self._at = set(), -1e9

    def denied_ips(self):
        now = time.monotonic()
        if now - self._at > self.ttl:
            ips = set()
            for h in self.hosts:
                try:
                    ips |= {str(ipaddress.ip_address(i[4][0])) for i in socket.getaddrinfo(h, None)}
                except (OSError, ValueError):
                    pass
            self._ips, self._at = ips, now
        return self._ips

    async def __call__(self, scope, receive, send):
        if scope.get("type") in ("http", "websocket"):
            client = (scope.get("client") or ("",))[0]
            if client and client in self.denied_ips():
                log.warning("refused a request from %s (a denied host: %s)", client, ",".join(self.hosts))
                await send({"type": "http.response.start", "status": 403,
                            "headers": [(b"content-type", b"text/plain")]})
                await send({"type": "http.response.body", "body": b"forbidden"})
                return
        await self.app(scope, receive, send)


def _sweeper(interval):
    while True:
        time.sleep(interval)
        try:
            sweep_eval_assets()
        except Exception as e:  # noqa: BLE001 -- never kill the thread
            log.warning("eval sweep failed: %s", e)


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    log.info("world %s, writes %s, critique %s, renderer %s (%s), previews -> %s", WORLD_URL,
             "on" if WORLD_TOKEN else "OFF (no WORLD_TOKEN)",
             f"{VLM_MODEL} @ {VLM_URL}" if VLM_API_KEY else "off", RENDER_URL,
             ",".join(PREVIEW_VIEWS), PREVIEW_DIR)
    threading.Thread(target=_sweeper, args=(float(env("WORLDSMITH_SWEEP_S", "600")),),
                     daemon=True).start()
    # stateless: every request stands alone, so a restart here never strands
    # the session Hermes opened at its own startup. The app is wrapped (not
    # server.run) so DenyPeers can refuse the code runner.
    import uvicorn
    host = env("HOST", "0.0.0.0")
    app = server.streamable_http_app(stateless_http=True, transport_security=transport_security(), host=host)
    uvicorn.run(DenyPeers(app, DENY_HOSTS), host=host, port=int(env("PORT", "8772")), log_level="info")
