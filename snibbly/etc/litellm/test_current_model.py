"""current_model.py: which model a `current` request goes to. Pure logic, no
litellm and no network (CI installs neither)."""
import asyncio
import os
import re
import sys

import yaml

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import current_model as cm  # noqa: E402

QWEN4 = ("/opt/llama.cpp-qwen4/build-cuda/bin/llama-server --port 5811 --host 127.0.0.1\n"
         "-m /opt/models/Qwen4-35B-A3B-Q4_K_M-00001-of-00003.gguf\n"
         "-ngl 99 --n-cpu-moe 99 -t 4 -c 65536 -ctk q8_0 -ctv q8_0 -fa on -np 1 --jinja\n")
ORA = "llama-server -m x.gguf -ngl 99 --n-cpu-moe 9 --no-op-offload -t 4 -c 32768 -ub 128"


def running(model, cmd=QWEN4, state="ready"):
    return {"model": model, "state": state, "cmd": cmd}


def test_context_per_slot():
    assert cm.context_per_slot(QWEN4) == 65536
    assert cm.context_per_slot(ORA) == 32768
    assert cm.context_per_slot("llama-server -c 16384 -np 2 --jinja") == 8192
    assert cm.context_per_slot("llama-server --fit on") == 0
    assert cm.context_per_slot(None) == 0


def test_follows_a_loaded_allowed_model():
    assert cm.pick([running("coder-30b")]) == ("coder-30b", "loaded")
    assert cm.pick([running("caveling-ora", ORA, "starting")])[0] == "caveling-ora"


def test_nothing_loaded_goes_to_default():
    assert cm.pick([]) == (cm.DEFAULT_MODEL, "nothing loaded")
    assert cm.pick([running("coder-30b", state="stopping")])[0] == cm.DEFAULT_MODEL


def test_loaded_uncensored_models_are_followed():
    for name in ("qwen4-35b-heretic", "qwen36-35b-heretic", "8b-abliterated-32k"):
        assert cm.pick([running(name)]) == (name, "loaded")


def test_uncensored_models_are_never_picked_unless_one_is_loaded():
    for loaded in ([], [running("vlm-8b")], [running("caveling-ora", ORA)]):
        assert cm.pick(loaded, need_tokens=30000)[0] == cm.DEFAULT_MODEL


def test_models_too_small_for_hermes_are_not_followed():
    for name in ("fast-8b", "big-14b", "8b-abliterated"):
        model, reason = cm.pick([running(name)])
        assert model == cm.DEFAULT_MODEL and name in reason


def test_captioner_beside_an_agent_model_is_ignored():
    both = [running("vlm-8b", "llama-server --fit on -c 8192 -np 1"), running("coder-30b")]
    assert cm.pick(both) == ("coder-30b", "loaded")
    assert cm.pick(both[:1])[0] == cm.DEFAULT_MODEL


def test_request_too_big_for_the_loaded_model_goes_to_default():
    assert cm.pick([running("caveling-ora", ORA)], need_tokens=20000)[0] == "caveling-ora"
    model, reason = cm.pick([running("caveling-ora", ORA)], need_tokens=30000)
    assert model == cm.DEFAULT_MODEL and "32768" in reason
    # an uncensored model hands over to the 64k uncensored one, not the clean one
    assert cm.pick([running("qwen36-35b-heretic", ORA)], need_tokens=30000)[0] == cm.UNCENSORED_DEFAULT
    # unknown window: follow rather than guess
    assert cm.pick([running("coder-30b", "llama-server")], need_tokens=10**6)[0] == "coder-30b"


def test_request_tokens_counts_messages_and_tools():
    data = {"messages": [{"role": "user", "content": "x" * 3000}], "tools": [{"a": "y" * 3000}]}
    assert 2000 < cm.request_tokens(data) < 2200
    assert cm.request_tokens({}) == 0


def hook(data, monkeypatch, fetch):
    monkeypatch.setattr(cm, "fetch_running", fetch)
    return asyncio.run(cm.CurrentModel().async_pre_call_hook(None, None, data, "acompletion"))


def test_hook_rewrites_only_the_alias(monkeypatch):
    fetch = lambda: [running("coder-30b")]  # noqa: E731
    assert hook({"model": "openai/current"}, monkeypatch, fetch)["model"] == "coder-30b"
    assert hook({"model": "current"}, monkeypatch, fetch)["model"] == "coder-30b"
    assert hook({"model": "openai/fast-8b"}, monkeypatch, fetch)["model"] == "openai/fast-8b"


def test_hook_survives_llama_swap_being_down(monkeypatch):
    def down():
        raise OSError("connection refused")
    assert hook({"model": "current"}, monkeypatch, down)["model"] == cm.DEFAULT_MODEL


# ---- the two config files this hook has to agree with ----

def _yaml(*parts):
    with open(os.path.join(HERE, *parts), encoding="utf-8") as fh:
        return yaml.safe_load(fh)


def test_allowed_models_exist_and_fit_hermes():
    swap = _yaml("..", "llama-swap", "config.yaml")
    assert cm.ALLOWED <= set(swap["models"]), "ALLOWED names a model llama-swap does not serve"
    assert cm.DEFAULT_MODEL in cm.ALLOWED - cm.UNCENSORED
    assert cm.UNCENSORED_DEFAULT in cm.UNCENSORED
    for name in cm.ALLOWED:
        cmd = swap["models"][name]["cmd"]
        assert cm.context_per_slot(cmd) >= 32768
        # UNCENSORED must be complete, or an oversized chat hops to a clean model
        assert bool(re.search(r"heretic|ablit|uncensored", name + cmd, re.I)) == (name in cm.UNCENSORED)
    for name in (cm.DEFAULT_MODEL, cm.UNCENSORED_DEFAULT):
        assert cm.context_per_slot(swap["models"][name]["cmd"]) >= 65536


def test_every_followed_model_can_also_be_named_in_a_chat():
    routes = {m["model_name"]: m["litellm_params"]["model"] for m in _yaml("config.yaml")["model_list"]}
    for name in cm.ALLOWED:
        assert routes.get("openai/" + name) == "openai/" + name


def test_litellm_config_loads_the_hook_and_has_a_fallback_route():
    cfg = _yaml("config.yaml")
    assert "current_model.proxy_handler_instance" in cfg["litellm_settings"]["callbacks"]
    routes = {m["model_name"]: m["litellm_params"]["model"] for m in cfg["model_list"]}
    # if the hook ever fails to load, `current` still lands on the default
    for alias in cm.ALIASES:
        assert routes[alias] == "openai/" + cm.DEFAULT_MODEL
