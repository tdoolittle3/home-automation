#!/usr/bin/env python3
"""Direct SDF probe: can a model write SDF formulas, without the agent?

For each bake-off subject: system = the skill's SDF card, user = the
subject; the model answers with a formula + BOUNDS; worldgen.sdf checks it
and any error goes straight back (up to --rounds). Stateless and short on
purpose (docs/world.md "SDF parts"): it measures the model and the card,
not Hermes's tool routing. Writes OUT/<key>.json (transcript, timings,
check report) and OUT/<key>.spec.json (render="shader") for previews.

    LLAMA_API_KEY=... python3 sdf_probe.py --base-url http://192.168.0.19:8080/v1 \\
        --model coder-30b --out probe-coder [--only maze,cat] [--rounds 3]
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

from worldgen import sdf as F  # noqa: E402
from worldgen import spec as S  # noqa: E402

# The bake-off subjects (world_bakeoff.py PROMPTS), as plain shape requests.
SUBJECTS = {
    "maze": "a 15x15 hedge maze, walls about 2.5 m tall",
    "knot": "a (3,7) torus-knot sculpture standing on a star-shaped plinth",
    "klein": "a rainbow-coloured Klein bottle about 9 m tall",
    "gyroid": "a gyroid voxel cloud made of about 2000 small cubes",
    "staircase": "a walkable spiral staircase 20 m tall",
    "minaret": "a 15 m minaret with a balcony with battlements and a dome on top",
    "cat": "a low-poly sitting cat",
    "horse": "a low-poly standing horse",
}

ANSWER = (
    "Answer with ONE ```python code block holding your PLAN comment, `def sdf(p):` and optionally "
    "`def color(p):`, then one line after the block: BOUNDS: [[x0, y0, z0], [x1, y1, z1]]"
)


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
    """(code, bounds) from a reply, or raise ValueError with what is missing."""
    blocks = re.findall(r"```(?:python|py)?\s*\n(.*?)```", text, re.S)
    if not blocks:
        raise ValueError("no ```python code block found")
    code = max(blocks, key=len)
    m = re.search(r"BOUNDS\s*[:=]\s*(\[\s*\[.*?\]\s*,\s*\[.*?\]\s*\])", text, re.S)
    if not m:
        raise ValueError("no BOUNDS: [[x0, y0, z0], [x1, y1, z1]] line after the code block")
    bounds = json.loads(m.group(1))
    code = "\n".join(l for l in code.split("\n") if not re.match(r"\s*BOUNDS\s*[:=]", l))
    return code, bounds


def probe(args, key, card):
    msgs = [{"role": "system", "content": card},
            {"role": "user", "content": f"Make this as an SDF: {SUBJECTS[key]}. {ANSWER}"}]
    rec = {"key": key, "subject": SUBJECTS[key], "model": args.model, "rounds": []}
    for rnd in range(args.rounds):
        try:
            reply, secs, usage = chat(args, msgs)
        except Exception as e:  # noqa: BLE001 - network/model errors end this subject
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
            code, bounds = extract(reply)
            rep = F.check(code, bounds, res=48)
        except (ValueError, json.JSONDecodeError) as e:
            rep = {"ok": False, "problems": [str(e)], "warnings": []}
            code = bounds = None
        except F.SdfError as e:
            rep = {"ok": False, "problems": [str(e)], "warnings": []}
        r["check"] = rep
        if rep["ok"] and rep["warnings"] and args.fix_warnings and rnd < args.rounds - 1:
            # mechanical feedback: can the model act on "piece 2 floats 0.84 m above ..."?
            rec.setdefault("first_ok", {"round": rnd, "code": code, "bounds": bounds, "warnings": rep["warnings"]})
            msgs.append({"role": "user", "content": "It works, but the checker found:\n- "
                         + "\n- ".join(rep["warnings"]) + "\nFix exactly that, keep everything else. " + ANSWER})
            continue
        if rep["ok"]:
            rec.update(ok=True, code=code, bounds=bounds, warnings=rep["warnings"], stats=rep["stats"])
            try:
                parts = F.parts(code, bounds, render="shader", budget=4000)
                spec = S.asset(f"probe_{key}", parts, near="plaza")
                with open(os.path.join(args.out, f"{key}.spec.json"), "w", newline="\n") as f:
                    json.dump(spec, f)
                rec["triangles"] = len(parts[0]["faces"])
            except F.SdfError as e:
                rec["mesh_error"] = str(e)
            break
        fix = "The checker rejected it:\n- " + "\n- ".join(rep["problems"])
        msgs.append({"role": "user", "content": fix + "\nFix exactly that. " + ANSWER})
    if not rec.get("ok") and rec.get("first_ok"):  # the fix rounds broke it: the first working one stands
        f = rec["first_ok"]
        rec.update(ok=True, code=f["code"], bounds=f["bounds"], warnings=f["warnings"], fix_failed=True)
    rec.setdefault("ok", False)
    rec["total_seconds"] = round(sum(r.get("seconds", 0) for r in rec["rounds"]), 1)
    with open(os.path.join(args.out, f"{key}.json"), "w", newline="\n") as f:
        json.dump(rec, f, indent=1)
    return rec


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--base-url", default="http://192.168.0.19:8080/v1")
    ap.add_argument("--model", default="coder-30b")
    ap.add_argument("--key", default=os.environ.get("LLAMA_API_KEY", ""))
    ap.add_argument("--out", required=True)
    ap.add_argument("--only", default="")
    ap.add_argument("--rounds", type=int, default=3)
    ap.add_argument("--temperature", type=float, default=0.3)
    ap.add_argument("--max-tokens", type=int, default=2500)
    ap.add_argument("--frequency-penalty", type=float, default=0.3, help="discourages the looping seen on coder-30b")
    ap.add_argument("--timeout", type=int, default=600)
    ap.add_argument("--pause", type=float, default=20.0, help="idle seconds between subjects (cooldown)")
    ap.add_argument("--fix-warnings", action="store_true",
                    help="send check warnings (floating pieces, clipping, jumps) back for another round")
    args = ap.parse_args(argv)
    os.makedirs(args.out, exist_ok=True)
    card = open(os.path.join(SKILL, "references", "SDF.md"), encoding="utf-8").read()
    keys = [k for k in SUBJECTS if not args.only or k in args.only.split(",")]
    for i, k in enumerate(keys):
        if i:
            time.sleep(args.pause)
        r = probe(args, k, card)
        last = r["rounds"][-1] if r["rounds"] else {}
        why = "" if r["ok"] else (last.get("error") or "; ".join(last.get("check", {}).get("problems", []))[:160])
        if r.get("first_ok"):
            why = f"warnings {len(r['first_ok']['warnings'])} -> {len(r.get('warnings') or [])}" + (
                " (fix broke it)" if r.get("fix_failed") else "")
        print(f"{k:10s} ok={r['ok']!s:5s} rounds={len(r['rounds'])} {r['total_seconds']:6.1f}s "
              f"tris={r.get('triangles', '-')} {why}", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
