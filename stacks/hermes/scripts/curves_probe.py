#!/usr/bin/env python3
"""Direct vibe-curves probe: can a model "vibe" flowing tube geometry?

For each vibe prompt: system = the world-builder SKILL.md (the card Hermes
reads), user = the prompt; the model answers with `curve(i, s)`,
`radius(i, s)` (+ optional `color`) and `STRANDS: N`. worldgen.vibe checks
them exactly as draw_curves does; problems (and, with --fix-warnings,
warnings) go straight back, up to --rounds. Passing answers are written as
asset specs (stand-in meshes + the animated flow part) for previews.
Stateless and short on purpose: it measures the model and the card, not
Hermes's tool routing (docs/world.md "Vibe mode").

    LLAMA_API_KEY=... python3 curves_probe.py --out probe-vibe [--only calm,braid] [--fix-warnings] [--density 0.4]
"""
import argparse
import json
import os
import re
import sys
import time
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
SKILL = os.path.join(HERE, "..", "skills", "homelab", "world-builder")
sys.path.insert(0, os.path.join(SKILL, "scripts"))

from worldgen import spec as S  # noqa: E402
from worldgen import vibe as V  # noqa: E402

PROMPTS = {
    "calm": "calm flowing ribbons",
    "tangle": "an energetic tangle",
    "bloom": "a slow spiral bloom",
    "pipes": "pipes wandering through space, very fluid",
    "braid": "a braid of three",
    "wind": "something that feels like wind",
    "splash": "a splash frozen in mid-air",
    "molten": "molten glass being pulled and folded",
    "electric": "a nervous electric scribble",
    "swell": "ocean swell at dusk",
}

ANSWER = ("No tools here: answer with ONE ```python code block holding your PLAN comment, `def curve(i, s):`, "
          "`def radius(i, s):` and optionally `def color(i, s):`, then one line after the block: STRANDS: N")


def card():
    text = open(os.path.join(SKILL, "SKILL.md"), encoding="utf-8").read()
    return text.split("---", 2)[2].strip() if text.startswith("---") else text


def chat(args, messages):
    body = json.dumps({"model": args.model, "messages": messages, "temperature": args.temperature,
                       "max_tokens": args.max_tokens, "frequency_penalty": args.frequency_penalty}).encode()
    req = urllib.request.Request(args.base_url.rstrip("/") + "/chat/completions", data=body, headers={
        "content-type": "application/json", "authorization": f"Bearer {args.key}"})
    t0 = time.time()
    with urllib.request.urlopen(req, timeout=args.timeout) as r:
        out = json.load(r)
    choice = out["choices"][0]
    usage = dict(out.get("usage", {}), finish_reason=choice.get("finish_reason"))
    return choice["message"]["content"] or "", time.time() - t0, usage


def extract(text):
    blocks = re.findall(r"```(?:python|py)?\s*\n(.*?)```", text, re.S)
    if not blocks:
        raise ValueError("no ```python code block found")
    code = max(blocks, key=len)
    m = re.search(r"STRANDS\s*[:=]\s*(\d+)", text)
    if not m:
        raise ValueError("no `STRANDS: N` line after the code block")
    code = "\n".join(l for l in code.split("\n") if not re.match(r"\s*STRANDS\s*[:=]", l))
    return code, int(m.group(1))


def probe(args, key, system):
    msgs = [{"role": "system", "content": system},
            {"role": "user", "content": f"Vibe this: {PROMPTS[key]}. {ANSWER}"}]
    rec = {"key": key, "prompt": PROMPTS[key], "model": args.model, "rounds": []}
    for rnd in range(args.rounds):
        try:
            reply, secs, usage = chat(args, msgs)
        except Exception as e:  # noqa: BLE001 - network/model errors end this prompt
            rec["rounds"].append({"error": f"request failed: {e}"})
            break
        r = {"seconds": round(secs, 1), "usage": usage, "reply": reply}
        rec["rounds"].append(r)
        msgs.append({"role": "assistant", "content": reply})
        if usage.get("finish_reason") == "length":
            rep = {"ok": False, "problems": [f"your answer was cut off at {args.max_tokens} tokens before the code "
                                             "was complete: keep the PLAN to 6 short lines and never repeat a line"],
                   "warnings": []}
            r["check"] = rep
            msgs.append({"role": "user", "content": rep["problems"][0] + ". " + ANSWER})
            continue
        try:
            code, strands = extract(reply)
            rep = V.check(code, strands)
        except ValueError as e:
            rep = {"ok": False, "problems": [str(e)], "warnings": []}
            code = strands = None
        r["check"] = rep
        if rep["ok"] and rep["warnings"] and args.fix_warnings and rnd < args.rounds - 1:
            rec.setdefault("first_ok", {"round": rnd, "code": code, "strands": strands, "warnings": rep["warnings"],
                                        "stats": rep["stats"]})
            msgs.append({"role": "user", "content": "It works, but the checker found:\n- "
                         + "\n- ".join(rep["warnings"]) + "\nFix exactly that, keep everything else. " + ANSWER})
            continue
        if rep["ok"]:
            rec.update(ok=True, code=code, strands=strands, warnings=rep["warnings"], stats=rep["stats"])
            break
        msgs.append({"role": "user", "content": "The checker rejected it:\n- " + "\n- ".join(rep["problems"])
                     + "\nFix exactly that. " + ANSWER})
    if not rec.get("ok") and rec.get("first_ok"):
        f = rec["first_ok"]
        rec.update(ok=True, code=f["code"], strands=f["strands"], warnings=f["warnings"], stats=f["stats"],
                   fix_failed=True)
    rec.setdefault("ok", False)
    if rec["ok"]:
        try:
            ps = V.parts(rec["code"], rec["strands"], density=args.density)
            spec = S.asset(f"probe_vibe_{key}", ps, near="plaza")
            with open(os.path.join(args.out, f"{key}.spec.json"), "w", newline="\n") as fh:
                json.dump(S.r3(spec), fh)
            rec["triangles"] = S.estimate(spec)["triangles"]
        except (V.F.SdfError, S.SpecError) as e:
            rec["mesh_error"] = str(e)
    rec["total_seconds"] = round(sum(r.get("seconds", 0) for r in rec["rounds"]), 1)
    with open(os.path.join(args.out, f"{key}.json"), "w", newline="\n") as fh:
        json.dump(rec, fh, indent=1)
    return rec


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--base-url", default="http://192.168.0.19:8080/v1")
    ap.add_argument("--model", default="coder-30b")
    ap.add_argument("--key", default=os.environ.get("LLAMA_API_KEY", ""))
    ap.add_argument("--out", required=True)
    ap.add_argument("--only", default="")
    ap.add_argument("--rounds", type=int, default=4)
    ap.add_argument("--temperature", type=float, default=0.6)
    ap.add_argument("--max-tokens", type=int, default=2500)
    ap.add_argument("--frequency-penalty", type=float, default=0.3, help="discourages the looping seen on coder-30b")
    ap.add_argument("--timeout", type=int, default=600)
    ap.add_argument("--pause", type=float, default=20.0, help="idle seconds between prompts (cooldown)")
    ap.add_argument("--fix-warnings", action="store_true", help="send check warnings back for another round")
    ap.add_argument("--density", type=float, default=None, help="0..1 tube density for the written specs")
    args = ap.parse_args(argv)
    os.makedirs(args.out, exist_ok=True)
    system = card()
    keys = [k for k in PROMPTS if not args.only or k in args.only.split(",")]
    for i, k in enumerate(keys):
        if i:
            time.sleep(args.pause)
        r = probe(args, k, system)
        last = r["rounds"][-1] if r["rounds"] else {}
        why = "" if r["ok"] else (last.get("error") or "; ".join(last.get("check", {}).get("problems", []))[:160])
        if r.get("first_ok"):
            why = f"warnings {len(r['first_ok']['warnings'])} -> {len(r.get('warnings') or [])}" + (
                " (fix broke it)" if r.get("fix_failed") else "")
        print(f"{k:9s} ok={r['ok']!s:5s} rounds={len(r['rounds'])} {r['total_seconds']:6.1f}s "
              f"strands={r.get('strands', '-')} tris={r.get('triangles', '-')} {why} {r.get('mesh_error', '')}",
              flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
