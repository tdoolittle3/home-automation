"""LiteLLM hook: the model name "current" means "whatever llama-swap has loaded".

Loaded by /etc/litellm/config.yaml (`litellm_settings.callbacks`), which looks
for this file beside it. A request for `current` (or `openai/current`, the form
Hermes sends) is rewritten before routing to the model llama-swap reports on
its /running endpoint, so an agent pointed at `current` follows a model loaded
by hand instead of evicting it to reload its own.

ALLOWED includes the heretic / abliterated models since 2026-12-22 (owner's
decision): load one by hand and the Hermes Operator profile runs on it, WITH
its tools (docs/hermes.md "Trust model"). None is ever loaded by this hook on
its own: only a model of that kind already being loaded leads to one.

Three cases go to another model instead (which makes llama-swap load it):
  - nothing is loaded: DEFAULT_MODEL;
  - the loaded model is not in ALLOWED (its window is too small for Hermes, or
    it is not a chat model): DEFAULT_MODEL. A model added to llama-swap is NOT
    followed until it is listed;
  - the request is too big for the loaded model's context window. Hermes is
    configured for one context size (64k) and would overflow a 32k model
    before it compresses. DEFAULT_MODEL, or UNCENSORED_DEFAULT when the loaded
    model is an uncensored one, so a long chat keeps the kind of model it had.
Any failure to ask llama-swap also means DEFAULT_MODEL: the door never breaks
because of this hook.
"""
import asyncio
import json
import os
import re
import urllib.request

try:
    from litellm.integrations.custom_logger import CustomLogger
except ImportError:  # the unit tests run without litellm installed
    CustomLogger = object

ALIASES = ("current", "openai/current")
DEFAULT_MODEL = "qwen4-35b"
UNCENSORED_DEFAULT = "qwen4-35b-heretic"  # the 64k one
UNCENSORED = frozenset({
    "qwen4-35b-heretic", "qwen36-35b-heretic", "8b-abliterated-32k",
})
# Models with at least a 32k window (snibbly/etc/llama-swap/config.yaml).
# Not here on purpose: fast-8b, big-14b and 8b-abliterated (8k per slot, smaller
# than Hermes's fixed prompt; the two 8Bs have -32k twins), vlm-8b (captioner),
# image-* (not chat models).
ALLOWED = UNCENSORED | {
    "qwen4-35b", "coder-30b", "big-30b-thinking", "qwen36-35b", "vl-30b",
    "caveling-ora", "caveling-mini", "inkling-mini", "fast-8b-32k",
}
RUNNING_URL = os.environ.get("LLAMA_SWAP_URL", "http://127.0.0.1:9292") + "/running"
# A request may use this share of the window; the rest is the reply.
FILL = 0.8
# Characters of request JSON per token. Low on purpose (JSON and code run
# about 3-4): overestimating sends a long conversation to the 64k default a
# little early, underestimating overflows the loaded model.
CHARS_PER_TOKEN = 3.0


def context_per_slot(cmd):
    """The window one request gets, read from a llama-server command line:
    -c divided by -np. 0 when the command does not say."""
    ctx = re.search(r"(?:^|\s)(?:-c|--ctx-size)\s+(\d+)", cmd or "")
    if not ctx:
        return 0
    slots = re.search(r"(?:^|\s)(?:-np|--parallel)\s+(\d+)", cmd)
    return int(ctx.group(1)) // max(1, int(slots.group(1)) if slots else 1)


def request_tokens(data):
    """A rough, high estimate of the prompt size of a chat request."""
    parts = (data.get("messages"), data.get("tools"), data.get("input"))
    return int(sum(len(json.dumps(p)) for p in parts if p) / CHARS_PER_TOKEN)


def pick(running, need_tokens=0):
    """(model, reason) for a `current` request, given llama-swap's /running list."""
    live = [m for m in running or [] if m.get("state") in ("ready", "starting")]
    for m in live:
        name = m.get("model")
        if name not in ALLOWED:
            continue
        ctx = context_per_slot(m.get("cmd"))
        if ctx and need_tokens > ctx * FILL:
            bigger = UNCENSORED_DEFAULT if name in UNCENSORED else DEFAULT_MODEL
            return bigger, f"{name} loaded but ~{need_tokens} tokens exceed its {ctx} window"
        return name, "loaded"
    others = ", ".join(str(m.get("model")) for m in live)
    return DEFAULT_MODEL, f"not followed: {others}" if others else "nothing loaded"


def fetch_running(timeout=2.0):
    req = urllib.request.Request(RUNNING_URL, headers={
        "Authorization": "Bearer " + os.environ.get("LLAMA_API_KEY", "")})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.load(r).get("running", [])


class CurrentModel(CustomLogger):
    async def async_pre_call_hook(self, user_api_key_dict, cache, data, call_type):
        if data.get("model") not in ALIASES:
            return data
        try:
            running = await asyncio.to_thread(fetch_running)
            model, reason = pick(running, request_tokens(data))
        except Exception as exc:  # llama-swap down or slow: let the default load
            model, reason = DEFAULT_MODEL, f"llama-swap /running failed: {exc}"
        if reason != "loaded":
            print(f"current_model: using {model} ({reason})", flush=True)
        data["model"] = model
        return data


proxy_handler_instance = CurrentModel()
