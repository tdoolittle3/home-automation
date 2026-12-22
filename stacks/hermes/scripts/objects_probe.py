#!/usr/bin/env python3
"""Direct object probe: can the local model draw recognisable low-poly objects?

Two modes, same subjects, same model, so the drawing method is the only thing
that changes:

- carve: the model draws each part as flat 2D outlines (side / front / top)
  or a lathe profile; worldgen.objects carves the solid the views agree on
  and checks it (bad outlines, views that miss each other, floating parts).
- prims: the old way, boxes / spheres / cylinders / cones at 3D centres
  (the baseline).

Problems (and warnings, up to --rounds) go back to the model, as the other
probes do. Passing answers are written as asset specs for previews; scoring
(CLIP: does a render read as the subject?) is objects_score.py.
Stateless and short on purpose: it measures the model and the method, not
Hermes. carve uses the skill's own Object mode section as the card; no
shapes or subjects are taught: the one example (a bench) is in neither set.

    LLAMA_API_KEY=... python3 objects_probe.py --out probe-obj --mode carve --tries 3
"""
import argparse
import json
import math
import os
import re
import sys
import time
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
SKILL = os.path.join(HERE, "..", "skills", "homelab", "world-builder")
sys.path.insert(0, os.path.join(SKILL, "scripts"))

from worldgen import objects as O  # noqa: E402
from worldgen import spec as S  # noqa: E402

SETS = {
    "basic": {"house": "house", "cat": "cat", "fence": "fence", "tree": "tree", "person": "person", "car": "car"},
    "hard": {"horse": "horse", "chair": "chair", "bicycle": "bicycle", "boat": "sailing boat",
             "windmill": "windmill", "dragon": "dragon"},
}
SUBJECTS = list(SETS["basic"])

AXES = """Axes, metres, ground at y = 0. The object FACES +x.
- x: back (-) to front (+)
- y: up
- z: the object's right side (-) to its left side (+)"""


def carve_card():
    """The skill's own Object mode section (what Hermes reads), so the probe
    measures the real card."""
    text = open(os.path.join(SKILL, "SKILL.md"), encoding="utf-8").read()
    sec = text[text.index("## Object mode"):text.index("## Vibe curves")]
    return sec.strip() + "\n\nNo tools here: answer with the plan, palette and parts as JSON."


PRIMS_CARD = f"""You build low-poly 3D objects from primitive shapes placed in 3D.

{AXES}

Each part: {{"name", "shape": "box"|"sphere"|"cylinder"|"cone", "color": palette name or "#rrggbb",
 "at": [x, y, z] (the part's centre), "rotate": [rx, ry, rz] degrees (optional),
 box: "size": [sx, sy, sz]; sphere: "radius"; cylinder/cone: "radius", "height" (upright along y)}}
Palette: 3-6 flat colours. Parts must touch or overlap; nothing floats. Size it like the real thing in metres.

Example (draw your own, never this one):
```json
{{"plan": "seat, slanted back, two leg frames",
 "palette": {{"wood": "#9a6b3f", "iron": "#3b3f45"}},
 "parts": [
  {{"name": "seat", "shape": "box", "size": [0.44, 0.05, 1.8], "at": [0, 0.445, 0], "color": "wood"}},
  {{"name": "back", "shape": "box", "size": [0.06, 0.45, 1.8], "at": [-0.26, 0.675, 0], "rotate": [0, 0, 10], "color": "wood"}},
  {{"name": "leg_l", "shape": "box", "size": [0.44, 0.42, 0.08], "at": [0, 0.21, 0.76], "color": "iron"}},
  {{"name": "leg_r", "shape": "box", "size": [0.44, 0.42, 0.08], "at": [0, 0.21, -0.76], "color": "iron"}}
 ]}}
```"""

ANSWER = ("Answer with ONE ```json block: {\"plan\": one short line, \"palette\": {...}, \"parts\": [...]}. "
          "No other code.")


def chat(args, messages):
    body = {"model": args.model, "messages": messages, "temperature": args.temperature,
            "max_tokens": args.max_tokens}
    req = urllib.request.Request(args.base_url.rstrip("/") + "/chat/completions", data=json.dumps(body).encode(),
                                 headers={"content-type": "application/json", "authorization": f"Bearer {args.key}"})
    t0 = time.time()
    with urllib.request.urlopen(req, timeout=args.timeout) as r:
        out = json.load(r)
    choice = out["choices"][0]
    usage = dict(out.get("usage", {}), finish_reason=choice.get("finish_reason"))
    return choice["message"].get("content") or "", time.time() - t0, usage


def extract(text):
    blocks = re.findall(r"```(?:json)?\s*\n(.*?)```", text, re.S)
    if not blocks:
        raise ValueError("no ```json block found")
    try:
        obj = json.loads(max(blocks, key=len))
    except json.JSONDecodeError as e:
        raise ValueError(f"the json does not parse: {e}") from None
    if not isinstance(obj, dict):
        raise ValueError("the json must be one object {plan, palette, parts}")
    return obj


# ---------------------------------------------------------------- prims (baseline)

PRIM_KEYS = {"box": ("size",), "sphere": ("radius",), "cylinder": ("radius", "height"), "cone": ("radius", "height")}


def prims_check(obj):
    problems, out = [], []
    pal = obj.get("palette") or {}
    parts = obj.get("parts")
    if not isinstance(parts, list) or not parts:
        return {"ok": False, "problems": ["give parts: [...]"], "warnings": [], "stats": {}}, []
    for i, p in enumerate(parts[:O.MAX_PARTS]):
        where = f"part '{p.get('name', i)}'" if isinstance(p, dict) else f"parts[{i}]"
        if not isinstance(p, dict) or p.get("shape") not in PRIM_KEYS:
            problems.append(f"{where}: shape must be box/sphere/cylinder/cone")
            continue
        col = pal.get(p.get("color"), p.get("color"))
        at = p.get("at")
        if not O._hex(col):
            problems.append(f"{where}.color: palette name or #rrggbb")
            continue
        if not (isinstance(at, list) and len(at) == 3 and all(isinstance(v, (int, float)) for v in at)):
            problems.append(f"{where}.at: [x, y, z]")
            continue
        geo = {}
        for k in PRIM_KEYS[p["shape"]]:
            v = p.get(k)
            ok = (isinstance(v, list) and len(v) == 3 and all(isinstance(x, (int, float)) and x > 0 for x in v)) \
                if k == "size" else (isinstance(v, (int, float)) and v > 0)
            if not ok:
                problems.append(f"{where}.{k}: " + ("[sx, sy, sz] > 0" if k == "size" else "> 0"))
                break
            # the world's smallest size is 2 cm; whisker-thin parts are lifted to it
            lo = S.LIMITS["dim"][0]
            geo[k] = [max(lo, x) for x in v] if k == "size" else max(lo, v)
        else:
            # object frame -> world frame (x<->z swap), see objects.to_spec_parts
            rot = p.get("rotate") or [0, 0, 0]
            if not (isinstance(rot, list) and len(rot) == 3 and all(isinstance(v, (int, float)) for v in rot)):
                rot = [0, 0, 0]
            if "size" in geo:
                geo["size"] = [geo["size"][2], geo["size"][1], geo["size"][0]]
            part = {"id": f"p{i}", "shape": p["shape"], **geo, "color": col, "at": [at[2], at[1], at[0]]}
            if any(rot):
                part["rotation"] = [-rot[2], -rot[1], -rot[0]]
            out.append(part)
    stats = {"parts": len(out)}
    return {"ok": not problems and bool(out), "problems": problems or ([] if out else ["nothing was built"]),
            "warnings": [], "stats": stats}, out


def ground_prims(parts):
    """Rough grounding: lowest point of axis-aligned extents to y = 0, centred on x/z."""
    lo = [math.inf] * 3
    hi = [-math.inf] * 3
    for p in parts:
        if p["shape"] == "box":
            h = [s / 2 for s in p["size"]]
        elif p["shape"] == "sphere":
            h = [p["radius"]] * 3
        else:
            h = [p["radius"], p["height"] / 2, p["radius"]]
        for k in range(3):
            lo[k] = min(lo[k], p["at"][k] - h[k])
            hi[k] = max(hi[k], p["at"][k] + h[k])
    shift = [-(lo[0] + hi[0]) / 2, -lo[1], -(lo[2] + hi[2]) / 2]
    for p in parts:
        p["at"] = [p["at"][k] + shift[k] for k in range(3)]
    return parts


# ---------------------------------------------------------------- one try

def probe(args, subject, n):
    card = carve_card() if args.mode == "carve" else PRIMS_CARD
    msgs = [{"role": "system", "content": card},
            {"role": "user", "content": f"Make a low-poly {SETS[args.set][subject]}. {ANSWER}"}]
    key = f"{args.mode}_{subject}_{n}"
    rec = {"key": key, "subject": subject, "mode": args.mode, "model": args.model, "rounds": []}
    best = None
    for rnd in range(args.rounds):
        try:
            reply, secs, usage = chat(args, msgs)
        except Exception as e:  # noqa: BLE001 - network/model errors end this try
            rec["rounds"].append({"error": f"request failed: {e}"})
            break
        r = {"seconds": round(secs, 1), "usage": usage, "reply": reply}
        rec["rounds"].append(r)
        msgs.append({"role": "assistant", "content": reply})
        try:
            obj = extract(reply)
            if args.mode == "carve":
                rep = O.check(obj)
            else:
                rep, _ = prims_check(obj)
        except ValueError as e:
            rep, obj = {"ok": False, "problems": [str(e)], "warnings": [], "stats": {}}, None
        if usage.get("finish_reason") == "length":
            rep["problems"].insert(0, f"your answer was cut off at {args.max_tokens} tokens; keep it shorter")
            rep["ok"] = False
        r["check"] = rep
        if rep["ok"]:
            best = (rnd, obj, rep)
            if not rep["warnings"] or rnd == args.rounds - 1:
                break
            msgs.append({"role": "user", "content": "It builds, but the checker found:\n- "
                         + "\n- ".join(rep["warnings"]) + f"\nSize now (x, y, z): {rep['stats'].get('size_xyz')}. "
                         "Fix that, keep the rest. " + ANSWER})
            continue
        msgs.append({"role": "user", "content": "The checker rejected it:\n- " + "\n- ".join(rep["problems"][:8])
                     + "\nFix exactly that. " + ANSWER})
    if best and not rec["rounds"][-1].get("check", {}).get("ok"):
        rec["fix_failed"] = True
    rec["ok"] = best is not None
    if best:
        rnd, obj, rep = best
        rec.update(round_ok=rnd, obj=obj, warnings=rep["warnings"], stats=rep["stats"])
        try:
            if args.mode == "carve":
                built, _, _, _ = O.build(obj)
                parts = O.to_spec_parts(built)
            else:
                _, parts = prims_check(obj)
                parts = ground_prims(parts)
            spec = S.asset(f"probe_{key}", parts, near="plaza")
            with open(os.path.join(args.out, f"{key}.spec.json"), "w", newline="\n") as fh:
                json.dump(S.r3(spec), fh)
            rec["triangles"] = S.estimate(spec)["triangles"]
        except (S.SpecError, O.ObjectError, ValueError) as e:
            rec["mesh_error"] = str(e)
    rec["total_seconds"] = round(sum(r.get("seconds", 0) for r in rec["rounds"]), 1)
    with open(os.path.join(args.out, f"{key}.json"), "w", newline="\n") as fh:
        json.dump(rec, fh, indent=1)
    return rec


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--base-url", default="http://192.168.0.19:8080/v1")
    ap.add_argument("--model", default="qwen4-35b")
    ap.add_argument("--key", default=os.environ.get("LLAMA_API_KEY", ""))
    ap.add_argument("--out", required=True)
    ap.add_argument("--mode", choices=["carve", "prims"], default="carve")
    ap.add_argument("--set", choices=sorted(SETS), default="basic")
    ap.add_argument("--only", default="", help="comma list of subjects")
    ap.add_argument("--tries", type=int, default=3)
    ap.add_argument("--rounds", type=int, default=4)
    ap.add_argument("--temperature", type=float, default=0.6)
    ap.add_argument("--max-tokens", type=int, default=12000)
    ap.add_argument("--timeout", type=int, default=1200)
    ap.add_argument("--pause", type=float, default=10.0, help="idle seconds between tries (cooldown)")
    args = ap.parse_args(argv)
    os.makedirs(args.out, exist_ok=True)
    subjects = [s for s in SETS[args.set] if not args.only or s in args.only.split(",")]
    first = True
    for n in range(1, args.tries + 1):
        for s in subjects:
            if os.path.exists(os.path.join(args.out, f"{args.mode}_{s}_{n}.json")):
                continue  # resumable
            if not first:
                time.sleep(args.pause)
            first = False
            r = probe(args, s, n)
            last = r["rounds"][-1] if r["rounds"] else {}
            why = "" if r["ok"] else (last.get("error") or "; ".join(last.get("check", {}).get("problems", []))[:160])
            print(f"{r['key']:20s} ok={r['ok']!s:5s} rounds={len(r['rounds'])} {r['total_seconds']:6.1f}s "
                  f"parts={r.get('stats', {}).get('parts', '-')} tris={r.get('triangles', '-')} "
                  f"warn={len(r.get('warnings') or [])} {why} {r.get('mesh_error', '')}", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
