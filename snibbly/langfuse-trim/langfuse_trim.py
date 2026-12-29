#!/usr/bin/env python3
"""Delete Langfuse traces older than KEEP_DAYS (stdlib only).

Run daily by langfuse-trim.timer. Built-in retention needs Langfuse's paid
licence, so this uses the public API, which also removes the observations,
scores and stored events of each trace. Deletion is queued: Langfuse's worker
does it in the background after this script exits.

    langfuse-trim --dry-run      # only say how many would go
"""
import argparse
import base64
import datetime
import json
import os
import sys
import urllib.parse
import urllib.request

URL = os.environ.get("LANGFUSE_URL", "http://127.0.0.1:3000")
ENV_FILE = os.environ.get("LANGFUSE_ENV_FILE", "/opt/stacks/langfuse/.env")
KEEP_DAYS = int(os.environ.get("KEEP_DAYS", "30"))
MIN_KEEP_DAYS = 7      # a typo in KEEP_DAYS must not empty the history
PAGE = 100


def read_env(path):
    out = {}
    with open(path, encoding="utf-8") as f:
        for line in f:
            key, sep, value = line.strip().partition("=")
            if sep and not key.startswith("#"):
                out[key] = value.strip().strip("\"'")
    return out


def make_api(url, public_key, secret_key):
    auth = "Basic " + base64.b64encode(f"{public_key}:{secret_key}".encode()).decode()

    def api(method, path, params=None, body=None):
        query = "?" + urllib.parse.urlencode(params) if params else ""
        req = urllib.request.Request(
            url + path + query, method=method,
            data=None if body is None else json.dumps(body).encode(),
            headers={"Authorization": auth, "Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=60) as r:
            return json.load(r)
    return api


def old_trace_ids(api, cutoff):
    """Every id is listed before anything is deleted: deleting while paging
    would shift the pages and skip traces."""
    ids, page = [], 1
    while True:
        res = api("GET", "/api/public/traces", {
            "toTimestamp": cutoff, "limit": PAGE, "page": page,
            "fields": "core", "orderBy": "timestamp.asc"})
        ids += [t["id"] for t in res["data"]]
        if page >= res["meta"]["totalPages"]:
            return list(dict.fromkeys(ids))
        page += 1


def trim(api, keep_days, now, dry_run=False):
    if keep_days < MIN_KEEP_DAYS:
        sys.exit(f"langfuse-trim: KEEP_DAYS={keep_days} is below the {MIN_KEEP_DAYS}-day minimum")
    cutoff = (now - datetime.timedelta(days=keep_days)).strftime("%Y-%m-%dT%H:%M:%SZ")
    ids = old_trace_ids(api, cutoff)
    if not dry_run:
        for i in range(0, len(ids), PAGE):
            api("DELETE", "/api/public/traces", body={"traceIds": ids[i:i + PAGE]})
    print(f"langfuse-trim: {len(ids)} traces older than {keep_days} days (before {cutoff}) "
          + ("would be deleted" if dry_run else "queued for deletion"))
    return len(ids)


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()
    env = read_env(ENV_FILE)
    api = make_api(URL, env["LANGFUSE_INIT_PROJECT_PUBLIC_KEY"],
                   env["LANGFUSE_INIT_PROJECT_SECRET_KEY"])
    trim(api, KEEP_DAYS, datetime.datetime.now(datetime.timezone.utc), args.dry_run)


if __name__ == "__main__":
    main()
