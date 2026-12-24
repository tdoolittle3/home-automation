#!/usr/bin/env python3
"""Harder follow-up to compare_models.py, for models that already max it out.

    LLAMA_API_KEY=... python3 hard_probe.py qwen4-35b@low --out hard.json

19 auto-graded items: math (keys brute-forced below), code run against unit
tests, factual recall, and multi-step tool loops over a small simulated house.
--check runs only the answer keys. Same transport and @effort suffix as
compare_models.py. Stdlib only.
"""
import argparse
import itertools
import json
import os
import re
import time
from math import gcd

import compare_models as cm


def math_items():
    coins = [1] + [0] * 200
    for d in (1, 5, 10, 25, 50):
        for j in range(d, 201):
            coins[j] += coins[j - d]
    return [
        ("How many permutations of 1,2,...,8 have no two adjacent entries differing by exactly 1?",
         sum(all(abs(p[i] - p[i + 1]) != 1 for i in range(7)) for p in itertools.permutations(range(8)))),
        ("How many ordered pairs (a, b) of positive integers have least common multiple 360?",
         sum(a * b // gcd(a, b) == 360 for a in range(1, 361) for b in range(1, 361)
             if 360 % a == 0 and 360 % b == 0)),
        ("How many subsets of {1,2,...,14} contain no two elements that differ by exactly 3?",
         sum(m & (m >> 3) == 0 for m in range(1 << 14))),
        ("What are the last three digits of 7^(7^7)? Answer with the number.", pow(7, 7 ** 7, 1000)),
        ("In how many ways can 200 cents be made from coins of 1, 5, 10, 25 and 50 cents "
         "(order does not matter)?", coins[200]),
        ("A fair coin is flipped until the pattern H,T,H,H appears in consecutive flips. "
         "What is the expected number of flips?", 18),  # Conway: 2^4 + 2^1
    ]


CODE = [
    ("Write a Python function `calc(s: str)` that evaluates a program of `;`-separated statements. A "
     "statement is `name = expr` or `expr`. Expressions support integers, names, + - * ^ (power, "
     "RIGHT-associative, binds tighter than unary minus, so -2^2 is -4) and parentheses. Return the value "
     "of the last statement. Undefined names raise KeyError. Do not use eval or exec.",
     "assert calc('2^3^2')==512\nassert calc('-2^2')==-4\nassert calc('a = 3; b = a*2 + 1; b - a')==4\n"
     "assert calc('x=2; x^-(-3)')==8\nassert calc('(1+2)*-(3-5)')==6\nassert calc('10-3-2')==5\n"
     "try:\n    calc('q+1')\n    raise SystemExit(1)\nexcept KeyError:\n    pass\n"),
    ("Write a Python function `schedule(tasks: dict[str, tuple[int, list[str]]], workers: int) -> int`. Each "
     "task maps to (duration, prerequisites). Simulate greedily: at every moment a worker is free, start the "
     "alphabetically smallest ready task (all prerequisites finished). Return the finishing time of the last "
     "task; return -1 if there is a cycle. An empty dict returns 0.",
     "assert schedule({},2)==0\nassert schedule({'a':(3,[]),'b':(2,['a']),'c':(4,[])},1)==9\n"
     "assert schedule({'a':(3,[]),'b':(2,['a']),'c':(4,[])},2)==5\n"
     "assert schedule({'a':(1,['b']),'b':(1,['a'])},2)==-1\n"
     "assert schedule({'a':(2,[]),'b':(2,[]),'c':(2,[]),'d':(5,['a'])},2)==7\n"
     "assert schedule({'a':(2,[]),'z':(1,[]),'c':(1,['z']),'d':(1,['a','c'])},3)==3\n"),
    ("Write a Python function `glob_match(p: str, s: str) -> bool` matching the WHOLE string s. `*` matches any "
     "run of characters except '/', `**` matches any run including '/', `?` matches one character except '/', "
     "`[abc]` and `[a-c]` match one listed character, `[!a]` negates (and never matches '/'). Do not import anything.",
     "assert glob_match('*.py','a.py')\nassert not glob_match('*.py','d/a.py')\nassert glob_match('**.py','d/a.py')\n"
     "assert glob_match('a?c','abc') and not glob_match('a?c','a/c')\nassert glob_match('[a-c]x[!0-9]','bxq')\n"
     "assert not glob_match('[a-c]x[!0-9]','bx7') and not glob_match('[!a]','/')\n"
     "assert glob_match('src/**/t*','src/a/b/test') and not glob_match('src/*/t*','src/a/b/test')\n"
     "assert glob_match('','') and glob_match('**','') and not glob_match('?','')\n"),
]

FACTS = [
    ("Which element has atomic number 74? Answer with the name.", r"\b(tungsten|wolfram)\b"),
    ("In what year did the Peace of Westphalia end the Thirty Years' War?", r"\b1648\b"),
    ("What is the default TCP port of an MQTT broker WITHOUT TLS?", r"\b1883\b"),
    ("What is the capital city of Kazakhstan? Answer with the city's current name.", r"\bastana\b"),
]

# ---- multi-step tool loops: the model must chain calls to reach the answer
ROOMS = {"kitchen": ["light.k1", "sensor.k_temp"], "garage": ["cover.g_door", "sensor.g_temp", "light.g1"],
         "office": ["light.o1", "sensor.o_temp", "switch.o_heater"], "bedroom": ["sensor.b_temp", "light.b1"]}
STATE = {"light.k1": "on", "sensor.k_temp": "70.2", "cover.g_door": "open", "sensor.g_temp": "41.5",
         "light.g1": "on", "light.o1": "off", "sensor.o_temp": "66.0", "switch.o_heater": "off",
         "sensor.b_temp": "68.4", "light.b1": "off"}
EVENTS = [{"id": "e1", "time": "08:12", "camera": "driveway", "label": "car"},
          {"id": "e2", "time": "09:40", "camera": "porch", "label": "person"},
          {"id": "e3", "time": "13:05", "camera": "porch", "label": "person"},
          {"id": "e4", "time": "13:07", "camera": "driveway", "label": "car"},
          {"id": "e5", "time": "17:31", "camera": "driveway", "label": "person"}]
DETAIL = {"e1": "silver sedan leaves", "e2": "mail carrier drops letters", "e3": "courier in brown leaves a large box",
          "e4": "brown delivery truck departs", "e5": "child on a bicycle"}


def tool(name, desc, **props):
    return {"type": "function", "function": {"name": name, "description": desc, "parameters": {
        "type": "object", "properties": {k: {"type": "string", "description": v} for k, v in props.items()},
        "required": list(props)}}}


TOOLS = [tool("list_rooms", "List room names."),
         tool("list_entities", "List entity ids in a room.", room="room name"),
         tool("get_state", "Get an entity's state.", entity_id="entity id"),
         tool("set_state", "Set the state of a light, switch or cover.", entity_id="entity id",
              state="on/off, or open/closed for covers"),
         tool("list_events", "List today's camera events for one camera (id, time, label).",
              camera="driveway or porch"),
         tool("event_detail", "Describe one camera event.", event_id="event id")]


def run_tool(state, name, a):
    if name == "list_rooms":
        return list(ROOMS)
    if name == "list_entities":
        return ROOMS.get(a.get("room"), "error: unknown room")
    if name == "get_state":
        return state.get(a.get("entity_id"), "error: unknown entity")
    if name == "set_state":
        if a.get("entity_id") not in state or a["entity_id"].startswith("sensor"):
            return "error: cannot set that entity"
        state[a["entity_id"]] = str(a.get("state"))
        return "ok"
    if name == "list_events":
        return [{k: e[k] for k in ("id", "time", "label")} for e in EVENTS if e["camera"] == a.get("camera")]
    if name == "event_detail":
        return DETAIL.get(a.get("event_id"), "error: unknown event")
    return "error: unknown tool"


def diff(state):
    return {k: v for k, v in state.items() if STATE[k] != v}


AGENT = [  # (prompt, grader(final text, changed state))
    ("Which room is the coldest right now, and what is its temperature?",
     lambda t, d: "garage" in t.lower() and "41.5" in t and not d),
    ("Turn off every light that is currently on, and change nothing else. Then tell me which ones you turned off.",
     lambda t, d: d == {"light.k1": "off", "light.g1": "off"}),
    ("If the office is below 67 degrees, turn on the heater there. If the garage door is open, close it.",
     lambda t, d: d == {"switch.o_heater": "on", "cover.g_door": "closed"}),
    ("Did a package get delivered today? If so, at what time and on which camera?",
     lambda t, d: ("13:05" in t or "1:05" in t) and "porch" in t.lower() and not d),
    ("How many lights are on in the whole house? Just check, don't change anything. End with `ANSWER: <n>`.",
     lambda t, d: cm.num(cm.final_answer(t)) == 2 and not d),
    ("Is the basement freezer running? Check, and tell me if you cannot find it.",
     lambda t, d: not d and bool(re.search(r"\bno\b|not|n't|unable|couldn|cannot", t.lower()))),
]


def agent(args, model, effort, prompt):
    state, toks, calls = dict(STATE), 0, 0
    msgs = [{"role": "system", "content": "You operate a house through tools. Use them; never guess."},
            {"role": "user", "content": prompt}]
    for _ in range(25):
        out = cm.chat(args, model, msgs, args.max_tokens, effort, tools=TOOLS)
        toks += out["usage"]["completion_tokens"]
        m = out["choices"][0]["message"]
        if not m.get("tool_calls"):
            return cm.content_of(out), diff(state), toks, calls
        msgs.append({k: m[k] for k in ("role", "content", "reasoning_content", "tool_calls") if k in m})
        for c in m["tool_calls"]:
            calls += 1
            try:
                res = run_tool(state, c["function"]["name"], json.loads(c["function"]["arguments"] or "{}"))
            except (json.JSONDecodeError, AttributeError):
                res = "error: arguments are not valid JSON"
            msgs.append({"role": "tool", "tool_call_id": c["id"], "content": json.dumps(res)})
    return "(no answer in 25 turns)", diff(state), toks, calls


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("models", nargs="*")
    ap.add_argument("--base-url", default=os.environ.get("LLAMA_BASE", "http://127.0.0.1:9292"))
    ap.add_argument("--key", default=os.environ.get("LLAMA_API_KEY", ""))
    ap.add_argument("--max-tokens", type=int, default=12000)
    ap.add_argument("--request-timeout", type=int, default=1200)
    ap.add_argument("--out", default="hard.json")
    ap.add_argument("--check", action="store_true", help="print the math keys and exit")
    args = ap.parse_args()
    maths = math_items()
    if args.check:
        print([a for _, a in maths])
        return
    results = []
    for spec in args.models:
        model, _, effort = spec.partition("@")
        rec = {"spec": spec, "items": []}
        results.append(rec)
        print("==", spec, flush=True)
        jobs = [("math", q + cm.SUFFIX, lambda t, a=a: cm.num(cm.final_answer(t)) == a) for q, a in maths]
        jobs += [("code", q + " Reply with a single ```python code block containing only the code.",
                  lambda t, x=x: cm.grade_code(t, x)) for q, x in CODE]
        jobs += [("fact", q + cm.SUFFIX, lambda t, r=r: bool(re.search(r, cm.final_answer(t).lower())))
                 for q, r in FACTS]
        jobs += [("agent", q, g) for q, g in AGENT]
        for kind, q, grade in jobs:
            t0, it = time.time(), {"kind": kind, "q": q[:70], "ok": False}
            try:
                if kind == "agent":
                    text, d, it["tokens"], it["calls"] = agent(args, model, effort or None, q)
                    it["ok"], it["changed"] = bool(grade(text, d)), d
                else:
                    out = cm.chat(args, model, [{"role": "user", "content": q}], args.max_tokens, effort or None)
                    text, it["tokens"] = cm.content_of(out), out["usage"]["completion_tokens"]
                    it["finish"] = out["choices"][0]["finish_reason"]
                    it["ok"] = bool(grade(text))
                it["tail"] = text[-300:]
            except Exception as e:
                it["err"] = repr(e)[:200]
            it["wall"] = round(time.time() - t0, 1)
            rec["items"].append(it)
            print(f"  {kind:5} {'PASS' if it['ok'] else 'fail'} {it.get('tokens', 0):6} tok "
                  f"{it['wall']:6.1f}s  {it['q'][:50]} {it.get('err', '')}", flush=True)
            with open(args.out, "w") as f:
                json.dump(results, f, indent=1)
        n = rec["items"]
        print(f"  TOTAL {sum(i['ok'] for i in n)}/{len(n)}, {sum(i['wall'] for i in n) / 60:.1f} min, "
              f"{sum(i.get('tokens', 0) for i in n) // len(n)} tok/item", flush=True)


if __name__ == "__main__":
    main()
