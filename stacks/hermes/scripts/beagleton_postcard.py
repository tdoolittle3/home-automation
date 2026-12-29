#!/usr/bin/env python3
"""The morning postcard from Beagleton: what was added since yesterday, in the
town journal's own words, with a picture each (docs/world/town.md).

Run by Hermes cron (`--script beagleton_postcard.py --no-agent`): what it prints
is the Telegram message. No model is involved.
"""
import json
import os
import sys
import time
from datetime import datetime

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import beagleton_night as bn  # noqa: E402  paths

SINCE_S = 20 * 3600
WORLD_URL = os.environ.get("WORLD_PUBLIC_URL", "http://ladybird.tail0e6756.ts.net:8770")
PAGE_URL = os.environ.get("BEAGLETON_PAGE", f"https://ladybird.tail0e6756.ts.net:9123/world/{bn.TOWN}/")


def load(path):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}


def postcard(now=None):
    now = now or time.time()
    new = [e for e in load(bn.JOURNAL).get("entries", [])
           if now - datetime.fromisoformat(e["at"]).timestamp() < SINCE_S]
    log = load(f"{bn.LOG_DIR}/{datetime.fromtimestamp(now):%Y-%m-%d}.json")
    if not new:
        if not log:
            return ""  # the night shift didn't run: nothing to say
        why = log.get("held") or [f"{len(log.get('runs', []))} tries placed nothing"]
        return f"Beagleton: nothing new last night ({'; '.join(why)})."
    lines = ["Last night in Beagleton"]
    folder = os.path.dirname(bn.JOURNAL)
    for e in new:
        lines += ["", e["title"], e["story"]]
        if e.get("image") and os.path.exists(os.path.join(folder, e["image"])):
            lines.append(f"MEDIA:{folder}/{e['image']}")
    lines += ["", f"Walk there: {WORLD_URL}/?world={bn.TOWN}", f"The whole story: {PAGE_URL}"]
    return "\n".join(lines)


if __name__ == "__main__":
    text = postcard()
    if text:
        print(text)
