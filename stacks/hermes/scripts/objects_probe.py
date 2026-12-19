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
Hermes. No shapes or subjects are taught: the card's one example is an
object that is not in the test set.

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

SUBJECTS = ["house", "cat", "fence", "tree", "person", "car"]

AXES = """Axes, metres, ground at y = 0. The object FACES +x.
- x: back (-) to front (+)
- y: up
- z: the object's right side (-) to its left side (+)"""

CARVE_CARD = f"""You draw low-poly 3D objects the way a draughtsman does: as flat 2D outlines seen from the side, the front and the top. You never write 3D points. A tool turns each part into a solid: every outline you give is pushed straight through space and the solid is what ALL of the part's outlines agree on. Two outlines of one part (side + front) are usually enough; add top when the part's footprint is not a rectangle.

{AXES}

Views (each a list of [a, b] points going around the edge, 3..64 points, no crossing):
- "side":  [x, y] points, as seen from the object's left side (front of the object on the right of your drawing)
- "front": [z, y] points, as seen from the front
- "top":   [x, z] points, as seen from above
Instead of a view you may give a straight range: "length": [x0, x1], "height": [y0, y1], "width": [z0, z1].
Every part must be bounded along x, y and z by its views/ranges, and views of one part must cover the same span on the axis they share (the side's y range and the front's y range).

Other part kinds and options:
- "lathe": [[radius, y], ...] bottom to top, with "at": [x, z] and "sides": 3..16 (low poly: 5-8). For round things.
- "mirror": true  adds a copy flipped to the other side of z = 0 (pairs: legs, ears, eyes, wheels, arms). Draw ONE of the pair, off-centre (z > 0).
- "repeat": {{"count": n, "step": [dx, dy, dz]}}  n copies, each moved by step (rows of identical things).
- "color": a palette name or "#rrggbb". Palette: 3-6 flat colours.

Low poly = few, bold, straight-edged outlines. Proportions are what make it recognisable: get the big masses right first, then 2-4 telling details. Parts must touch or overlap the part they belong to; nothing floats. Size it like the real thing in metres.

Example (a mailbox on a post; NOT one of the things you will be asked for):
```json
{{"plan": "post, box with arched top, flag",
 "palette": {{"wood": "#8a6a48", "metal": "#3d6fa8", "red": "#c43c2e"}},
 "parts": [
  {{"name": "post", "color": "wood", "lathe": [[0.06, 0], [0.06, 1.0]], "at": [0, 0], "sides": 6}},
  {{"name": "box", "color": "metal", "side": [[-0.25, 1.0], [0.25, 1.0], [0.25, 1.15], [0.18, 1.24], [-0.18, 1.24], [-0.25, 1.15]], "width": [-0.12, 0.12]}},
  {{"name": "flag", "color": "red", "side": [[-0.1, 1.1], [-0.05, 1.1], [-0.05, 1.32], [-0.1, 1.32]], "width": [0.12, 0.14]}}
 ]}}
```"""

PRIMS_CARD = f"""You build low-poly 3D objects from primitive shapes placed in 3D.

{AXES}

Each part: {{"name", "shape": "box"|"sphere"|"cylinder"|"cone", "color": palette name or "#rrggbb",
 "at": [x, y, z] (the part's centre), "rotate": [rx, ry, rz] degrees (optional),
 box: "size": [sx, sy, sz]; sphere: "radius"; cylinder/cone: "radius", "height" (upright along y)}}
Palette: 3-6 flat colours. Parts must touch or overlap; nothing floats. Size it like the real thing in metres.

Example (a mailbox on a post; NOT one of the things you will be asked for):
```json
{{"plan": "post, box, flag",
 "palette": {{"wood": "#8a6a48", "metal": "#3d6fa8", "red": "#c43c2e"}},
 "parts": [
  {{"name": "post", "shape": "cylinder", "radius": 0.06, "height": 1.0, "at": [0, 0.5, 0], "color": "wood"}},
  {{"name": "box", "shape": "box", "size": [0.5, 0.24, 0.24], "at": [0, 1.12, 0], "color": "metal"}},
  {{"name": "flag", "shape": "box", "size": [0.05, 0.22, 0.02], "at": [-0.08, 1.21, 0.13], "color": "red"}}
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
    card = CARVE_CARD if args.mode == "carve" else PRIMS_CARD
    msgs = [{"role": "system", "content": card},
            {"role": "user", "content": f"Make a low-poly {subject}. {ANSWER}"}]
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
    ap.add_argument("--only", default="", help="comma list of subjects")
    ap.add_argument("--tries", type=int, default=3)
    ap.add_argument("--rounds", type=int, default=4)
    ap.add_argument("--temperature", type=float, default=0.6)
    ap.add_argument("--max-tokens", type=int, default=12000)
    ap.add_argument("--timeout", type=int, default=1200)
    ap.add_argument("--pause", type=float, default=10.0, help="idle seconds between tries (cooldown)")
    args = ap.parse_args(argv)
    os.makedirs(args.out, exist_ok=True)
    subjects = [s for s in SUBJECTS if not args.only or s in args.only.split(",")]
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
