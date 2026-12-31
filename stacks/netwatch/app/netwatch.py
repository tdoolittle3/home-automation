#!/usr/bin/env python3
"""netwatch: what the house network did in the last 24 hours (docs/netwatch.md).

Three sources, one small SQLite file:
  - AdGuard's query log, tailed into hourly counts per device and name;
  - who is on the LAN: a one-byte UDP packet to every address makes the kernel
    resolve it, then /proc/net/arp says who answered (no raw sockets needed);
  - SSH logins on both machines, from Loki.

Every DIGEST_S it writes data/digest.json: totals, per-device numbers and
findings, each compared with the previous weeks. The rules here decide what is
unusual. The model (stacks/hermes/scripts/network_story.py) only tells it.

Stdlib only.
"""
import base64
import collections
import datetime
import ipaddress
import json
import os
import re
import socket
import sqlite3
import statistics
import sys
import time
import urllib.parse
import urllib.request

LOG_DIR = os.environ.get("ADGUARD_LOG_DIR", "/adguard")
DATA = os.environ.get("NETWATCH_DATA", "/data")
LOKI = os.environ.get("LOKI_URL", "http://127.0.0.1:3100").rstrip("/")
LAN = ipaddress.ip_network(os.environ.get("LAN", "192.168.0.0/24"))
TAILNET = ipaddress.ip_network("100.64.0.0/10")
SERVERS = set(os.environ.get("SERVERS", "192.168.0.13,192.168.0.19").split(",")) | {"containers"}
HERE = os.path.dirname(os.path.abspath(__file__))

HOUR = 3600
DAY = 24 * HOUR
SWEEP_S = 300
DIGEST_S = 1800
KEEP_DAYS = 60
BASELINE_DAYS = 28
LEARN_DAYS = 14        # a device this new has no "normal" yet
STEADY_NEW = 5         # at most this many new domains in LEARN_DAYS = a steady device
STEADY_ACTIVE = 12     # ... and on the network this many of those days
NEW_LOOKUPS = 10       # a new domain counts from this many lookups, or in two different hours
LAN_LEARN_S = 2 * DAY  # after the first start, everyone is new; don't report it
MAX_NAMED = 5          # domains spelled out per finding
SAFE_BROWSING = 4      # AdGuard's result code for "known malware or phishing"

SCHEMA = """
create table if not exists dns (hour int, client text, host text, base text, n int, blocked int,
  failed int, unsafe int, primary key (hour, client, host)) without rowid;
create table if not exists lan (mac text, ip text, first int, last int, primary key (mac, ip));
create table if not exists presence (hour int, mac text, primary key (hour, mac)) without rowid;
create table if not exists sweeps (hour int primary key, n int);
create table if not exists events (ts int, kind text, detail text);
create table if not exists meta (key text primary key, value text);
"""


def connect(path):
    db = sqlite3.connect(path)
    db.executescript(SCHEMA)
    return db


def meta(db, key, default=None):
    row = db.execute("select value from meta where key = ?", (key,)).fetchone()
    return row[0] if row else default


def set_meta(db, key, value):
    db.execute("insert or replace into meta values (?, ?)", (key, str(value)))


# ---------------- DNS ----------------

def client_of(ip):
    """The device a query belongs to, or None for the resolver's own health check."""
    try:
        a = ipaddress.ip_address(ip)
    except ValueError:
        return None
    if a.is_loopback:
        return None
    if a in LAN or a in TAILNET or a.version == 6:
        return str(a)
    return "containers"  # docker networks: 172.16/12 and 192.168.x on ladybird


def base_of(host):
    """example.com for a.b.example.com. A short rule, not the full public suffix list."""
    p = host.split(".")
    if len(p) > 2 and len(p[-1]) == 2 and p[-2] in ("co", "com", "org", "net", "gov", "ac", "edu"):
        return ".".join(p[-3:])
    return ".".join(p[-2:])


def clean(text, limit=80):
    """Names come from outside: keep only characters a hostname or user name needs."""
    return re.sub(r"[^A-Za-z0-9._+@:-]", "?", text)[:limit]


def failed(answer):
    """NXDOMAIN: the low four bits of the fourth byte of the DNS reply."""
    try:
        return base64.b64decode(answer[:8])[3] & 15 == 3
    except (ValueError, IndexError, TypeError):
        return False


def in_lan(ip):
    try:
        return ipaddress.ip_address(ip) in LAN
    except ValueError:
        return False


def read_log(path, offset):
    """Counts from complete lines after offset, and the new offset."""
    counts, hours = collections.defaultdict(lambda: [0, 0, 0, 0]), {}
    with open(path, "rb") as f:
        f.seek(offset)
        for line in f:
            if not line.endswith(b"\n"):
                break  # still being written
            offset += len(line)
            try:
                d = json.loads(line)
                client, t = client_of(d["IP"]), d["T"]
                key = t[:13] + t[19:].lstrip(".0123456789")  # hour + UTC offset
                if key not in hours:
                    zone = key[13:].replace("Z", "+00:00")
                    hours[key] = int(datetime.datetime.fromisoformat(f"{key[:13]}:00:00{zone}").timestamp())
                host = clean(d["QH"].lower().rstrip("."), 253)
                result = d.get("Result") or {}
            except (ValueError, KeyError, TypeError, AttributeError):
                continue
            if client is None:
                continue
            c = counts[hours[key], client, host]
            c[0] += 1
            c[1] += bool(result.get("IsFiltered"))
            c[2] += failed(d.get("Answer"))
            c[3] += result.get("Reason") == SAFE_BROWSING
    return counts, offset


def ingest(db):
    """Tail the query log across AdGuard's rotation (querylog.json -> querylog.json.1)."""
    current, old = os.path.join(LOG_DIR, "querylog.json"), os.path.join(LOG_DIR, "querylog.json.1")
    seen, offset = meta(db, "log_inode"), int(meta(db, "log_offset", 0))
    inode = {p: str(os.stat(p).st_ino) for p in (current, old) if os.path.exists(p)}
    if current not in inode:
        return
    if seen == inode[current]:
        todo = [(current, offset if offset <= os.path.getsize(current) else 0)]
    elif seen is None:
        todo = [(p, 0) for p in (old, current) if p in inode]
    else:
        todo = ([(old, offset)] if inode.get(old) == seen else []) + [(current, 0)]
    for path, start in todo:
        counts, end = read_log(path, start)
        with db:  # counts and position together, so a crash never counts twice
            db.executemany(
                "insert into dns values (?,?,?,?,?,?,?,?) on conflict do update set n = n + excluded.n, "
                "blocked = blocked + excluded.blocked, failed = failed + excluded.failed, "
                "unsafe = unsafe + excluded.unsafe",
                [(h, c, host, base_of(host), *v) for (h, c, host), v in counts.items()])
            set_meta(db, "log_inode", inode[path])
            set_meta(db, "log_offset", end)


# ---------------- who is on the LAN ----------------

def default_route(text):
    """(interface, gateway) from /proc/net/route."""
    for line in text.splitlines()[1:]:
        f = line.split()
        if len(f) > 2 and f[1] == "00000000" and f[2] != "00000000":
            return f[0], socket.inet_ntoa(bytes.fromhex(f[2])[::-1])
    return None, None


def neighbours(text, iface):
    """{ip: mac} for LAN addresses that answered, from /proc/net/arp."""
    out = {}
    for line in text.splitlines()[1:]:
        f = line.split()
        if (len(f) >= 6 and f[5] == iface and int(f[2], 16) & 2 and f[3] != "00:00:00:00:00:00"
                and ipaddress.ip_address(f[0]) in LAN):
            out[f[0]] = f[3].lower()
    return out


def read(path):
    with open(path, encoding="utf-8") as f:
        return f.read()


def sweep():
    """Returns (gateway ip, {ip: mac})."""
    iface, gateway = default_route(read("/proc/net/route"))
    found, hosts = {}, [str(h) for h in LAN.hosts()]
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
        s.setblocking(False)
        for i in range(0, len(hosts), 64):  # small batches: the neighbour table is shared with docker
            for h in hosts[i:i + 64]:
                try:
                    s.sendto(b"\0", (h, 9))  # port 9 is "discard"
                except OSError:
                    pass
            time.sleep(1.5)
            found.update(neighbours(read("/proc/net/arp"), iface))
    return gateway, found


def record_sweep(db, now, gateway, found):
    hour = now // HOUR * HOUR
    with db:
        for ip, mac in found.items():
            db.execute("insert into lan values (?,?,?,?) on conflict do update set last = excluded.last",
                       (mac, ip, now, now))
            db.execute("insert or ignore into presence values (?, ?)", (hour, mac))
        db.execute("insert into sweeps values (?, 1) on conflict do update set n = n + 1", (hour,))
        if meta(db, "first_sweep") is None:
            set_meta(db, "first_sweep", now)
        mac, known = found.get(gateway), meta(db, "gateway_mac")
        if mac and mac != known:
            if known:
                db.execute("insert into events values (?, 'gateway', ?)", (now, f"{known} -> {mac}"))
            set_meta(db, "gateway_mac", mac)


# ---------------- SSH, from Loki ----------------

def ssh_counts(window, offset, now):
    """{(host, outcome, user, source ip, key fingerprint): count}"""
    query = ('sum by (host, what, user, ip, key) (count_over_time({source="journal", unit="ssh.service"} '
             '|~ "^(Accepted|Failed|Invalid user) " '
             '| regexp "^(?P<what>Accepted|Failed|Invalid user) (?:\\\\S+ for )?(?:invalid user )?'
             f'(?P<user>\\\\S+) from (?P<ip>\\\\S+)(?:.* SHA256:(?P<key>\\\\S+))?" [{window}]{offset}))')
    url = f"{LOKI}/loki/api/v1/query?" + urllib.parse.urlencode({"query": query, "time": now})
    with urllib.request.urlopen(url, timeout=60) as r:
        rows = json.load(r)["data"]["result"]
    out = collections.Counter()
    for r in rows:
        m = r["metric"]
        out[m.get("host", "?"), "accepted" if m.get("what") == "Accepted" else "rejected",
            clean(m.get("user", "?"), 32), clean(m.get("ip", "?"), 45), m.get("key", "")] += int(float(r["value"][1]))
    return out


# ---------------- the digest ----------------

def load_names(notes):
    names = {}
    for path in (os.path.join(HERE, "names.json"), os.path.join(DATA, "names.json")):
        try:
            names.update({str(k).lower(): str(v) for k, v in json.loads(read(path)).items()})
        except FileNotFoundError:
            pass
        except (OSError, ValueError, AttributeError):
            notes.append(f"{os.path.basename(os.path.dirname(path))}/names.json could not be read")
    return names


def name_for(client, names, mac=None):
    if client == "containers":
        return "ladybird's containers"
    known = names.get((mac or "").lower()) or names.get(client)
    return f"{known} ({client})" if known else f"unnamed device {client}"


def private_mac(mac):
    return bool(int(mac[:2], 16) & 2)


def times(n, word):
    return f"{n:,} {word}{'' if n == 1 else 's'}"


def listed(items):
    more = len(items) - MAX_NAMED
    return ", ".join(items[:MAX_NAMED]) + (f" and {more} more" if more > 0 else "")


def dns_view(db, now):
    """Per-device numbers and DNS findings for the 24 hours ending now."""
    end = now // HOUR * HOUR
    day_of = lambda h: (end - h) // DAY  # noqa: E731  0 = the last 24 hours, 1 = the day before
    clients = collections.defaultdict(lambda: {
        "days": collections.Counter(), "failed": collections.Counter(), "blocked": 0, "hours": collections.Counter(),
        "first": {}, "today": collections.defaultdict(lambda: [0, 0, set()]), "hosts": collections.defaultdict(set),
        "unsafe": collections.Counter()})
    house_first = {}
    for hour, client, host, base, n, blocked, fail, unsafe in db.execute(
            "select * from dns where hour > ? and hour <= ?", (end - KEEP_DAYS * DAY, end)):
        d, c = day_of(hour), clients[client]
        c["days"][d] += n
        c["failed"][d] += fail
        c["first"][base] = max(d, c["first"].get(base, 0))
        house_first[base] = max(d, house_first.get(base, 0))
        if d == 0:
            c["blocked"] += blocked
            c["hours"][hour] += n
            t = c["today"][base]
            t[0] += n
            t[1] += blocked
            t[2].add(hour)
            c["hosts"][base].add(host)
            if unsafe:
                c["unsafe"][base] += unsafe
    return clients, house_first


def steady(c):
    """Always around, and rarely asks for anything new: a TV or a server, not a phone."""
    return (max(c["days"]) >= LEARN_DAYS
            and sum(1 for d in c["days"] if 1 <= d <= LEARN_DAYS) >= STEADY_ACTIVE
            and sum(1 for d in c["first"].values() if 1 <= d <= LEARN_DAYS) <= STEADY_NEW)


def typical(counter):
    past = [counter[d] for d in counter if 1 <= d <= BASELINE_DAYS]
    return int(statistics.median(past)) if len(past) >= 3 else None


def dns_findings(clients, house_first, label):
    out = []

    def add(level, client, text):
        out.append({"level": level, "subject": label(client), "text": f"{label(client)} {text}"})

    for client, c in clients.items():
        today, usual = c["days"][0], typical(c["days"])
        for base, n in c["unsafe"].items():
            add("important", client, f"asked for {base}, which AdGuard lists as malware or phishing ({times(n, 'lookup')}, blocked).")
        for base, hosts in c["hosts"].items():
            size = statistics.mean(max(map(len, h.split("."))) for h in hosts)
            if len(hosts) >= 150 and size >= 16:
                add("important", client, f"asked for {len(hosts):,} different long names under {base}, "
                                         "a pattern used to smuggle data out through DNS.")
        if steady(c):
            # "." in b: containers also ask for each other by bare name
            new = sorted((b for b, (n, _, hours) in c["today"].items() if "." in b and house_first[b] == 0
                          and (n >= NEW_LOOKUPS or len(hours) > 1)), key=lambda b: -c["today"][b][0])
            if new:
                parts = []
                for b in new:
                    n, blocked, hours = c["today"][b]
                    extra = [times(n, "lookup"), f"in {times(len(hours), 'hour')} of the day"]
                    if blocked == n:
                        extra.append("all blocked")
                    parts.append(f"{b} ({', '.join(extra)})")
                add("notable", client, f"rarely changes its habits, but contacted something no device here had before: {listed(parts)}.")
            if usual and usual >= 50 and today == 0 and sum(1 for d in c["days"] if 1 <= d <= BASELINE_DAYS) >= 26:
                add("notable", client, f"made no DNS lookups at all; it normally makes about {usual:,} a day.")
        record = max((n for d, n in c["days"].items() if 1 <= d <= BASELINE_DAYS), default=0)
        if usual is not None and today >= 3 * usual and today >= usual + 2000 and today > 1.5 * record:
            add("notable", client, f"made {today:,} lookups, against about {usual:,} on a normal day "
                                   f"and {record:,} on its busiest in the past four weeks.")
        fail, fail_usual = c["failed"][0], typical(c["failed"])
        if fail_usual is not None and fail >= 200 and fail >= 5 * (fail_usual + 20):
            add("notable", client, f"asked for names that do not exist {fail:,} times, against about {fail_usual:,} "
                                   "on a normal day. Malware searching for its server looks like this; so does a broken app.")
    return out


def lan_view(db, now, names, asked, notes):
    """LAN findings, plus devices that are online but never use our DNS."""
    out, started = [], int(meta(db, "first_sweep", now))
    since = now - DAY
    for ts, kind, detail in db.execute("select * from events where ts > ?", (since,)):
        if kind == "gateway":
            out.append({"level": "important", "subject": "router",
                        "text": f"The router's hardware address changed at {clock(ts)} ({detail}). A new router does this. "
                                "So does another device posing as the router to read traffic."})
    latest = {}
    for mac, ip, last in db.execute("select mac, ip, last from lan where last > ? order by last", (since,)):
        latest[mac] = ip
    learning = now - started < LAN_LEARN_S
    if learning:
        notes.append("still learning which devices belong here, so new devices are not reported yet")
    for mac, first in db.execute("select mac, min(first) from lan group by mac").fetchall():
        if mac in latest and first > since and first - started > LAN_LEARN_S:
            kind = ("It uses a private Wi-Fi address, so it is probably a phone, tablet or laptop"
                    if private_mac(mac) else f"Its hardware address starts with {mac[:8]}")
            who = name_for(latest[mac], names, mac)
            out.append({"level": "notable", "subject": who, "text": f"{who} joined the network for the first time at {clock(first)}. {kind}."})
    silent = sorted(name_for(ip, names, mac) for mac, ip in latest.items()
                    if ip not in asked and ip != meta(db, "gateway_ip"))
    return out, latest, silent


def ssh_view(now, notes, label):
    try:
        today, before = ssh_counts("24h", "", now), ssh_counts("13d", " offset 24h", now)
    except (OSError, ValueError, KeyError) as e:
        print(f"ssh: {type(e).__name__}: {e}", file=sys.stderr)
        notes.append("SSH logins could not be read from Loki")
        return [], None
    out, rejected = [], collections.Counter()
    before = [k for k in before if k[1] == "accepted"]
    places, keys = {(host, ip) for host, _, _, ip, _ in before}, {k[4] for k in before}
    for (host, what, user, ip, key), n in today.items():
        if what == "accepted" and before:  # no history, no opinion
            why = None
            if key not in keys:
                why = ("with a key that has not been used here before" if key
                       else "without a key, which is not how logins here normally work")
            elif (host, ip) not in places and in_lan(ip):
                # Tailnet addresses are left out: every deploy arrives from a fresh one.
                why = "from an address that has not logged in before"
            if why:
                keys.add(key)
                places.add((host, ip))
                out.append({"level": "important", "subject": label(ip),
                            "text": f"{label(ip)} logged in to {host} over SSH as {user}, {why}. I looked back two weeks."})
        if what == "rejected":
            rejected[host, ip] += n
    for (host, ip), n in rejected.items():
        if n >= 10:
            out.append({"level": "important", "subject": label(ip), "text": f"{label(ip)} was refused {n:,} times when trying to log in to {host} over SSH."})
    return out, {"accepted": sum(n for k, n in today.items() if k[1] == "accepted"), "rejected": sum(rejected.values())}


def clock(ts):
    t = datetime.datetime.fromtimestamp(ts)
    return f"{t:%a} {t:%H:%M}"


def device_row(client, c, label, online):
    today = c["days"][0]
    is_steady = steady(c)
    row = {"name": label(client), "server": client in SERVERS, "lookups": today, "typical": typical(c["days"]),
           "blocked_percent": round(100 * c["blocked"] / today) if today else 0,
           "failed": c["failed"][0], "steady": is_steady, "hours_online": online}
    if c["hours"]:
        row["busiest"] = clock(c["hours"].most_common(1)[0][0])
    if is_steady:  # never spell out where a phone or a laptop went: that is someone's browsing
        row["top"] = [b for b, _ in sorted(c["today"].items(), key=lambda x: -x[1][0])[:3]]
    return row


def digest(db, now):
    notes = []
    names = load_names(notes)
    clients, house_first = dns_view(db, now)
    asked = {c for c, v in clients.items() if v["days"][0]}
    lan, latest, silent = lan_view(db, now, names, asked, notes)
    macs = {ip: mac for mac, ip in latest.items()}

    def label(client):
        return name_for(client, names, macs.get(client))

    ssh, logins = ssh_view(now, notes, label)
    findings = sorted(lan + ssh + dns_findings(clients, house_first, label), key=lambda f: f["level"] != "important")

    end = now // HOUR * HOUR
    dns_hours = {h for c in clients.values() for h in c["hours"]}
    if len(dns_hours) < 23:
        notes.append(f"the DNS log covers only {len(dns_hours)} of the last 24 hours")
    sweeps = db.execute("select coalesce(sum(n), 0) from sweeps where hour > ?", (end - DAY,)).fetchone()[0]
    if sweeps < 0.8 * DAY / SWEEP_S and now - int(meta(db, "first_sweep", now)) > DAY:
        notes.append(f"the device check ran only {sweeps} times out of about {DAY // SWEEP_S}")
    online = dict(db.execute("select mac, count(*) from presence where hour > ? group by mac", (end - DAY,)))

    totals = {}
    for group, members in (("house", [v for c, v in clients.items() if c not in SERVERS]),
                           ("servers", [v for c, v in clients.items() if c in SERVERS])):
        days = collections.Counter()
        for v in members:
            days.update(v["days"])
        hours = collections.Counter()
        for v in members:
            for h, n in v["hours"].items():
                hours[datetime.datetime.fromtimestamp(h).hour // 6] += n
        totals[group] = {"lookups": days[0], "typical": typical(days), "blocked": sum(v["blocked"] for v in members),
                         "by_part_of_day": {p: hours[i] for i, p in enumerate(("night", "morning", "afternoon", "evening"))}}
    return {
        "generated": now, "from": clock(now - DAY), "to": clock(now),
        "level": ("important" if any(f["level"] == "important" for f in findings) else "notable" if findings else "quiet"),
        "findings": findings, "totals": totals,
        "devices": [device_row(c, clients[c], label, online.get(macs.get(c)))
                    for c in sorted(asked, key=lambda c: -clients[c]["days"][0])],
        "devices_online": len(latest), "no_dns": silent, "ssh": logins, "notes": notes}


def write_digest(d):
    tmp = os.path.join(DATA, "digest.json.tmp")
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(d, f, indent=1)
    os.replace(tmp, os.path.join(DATA, "digest.json"))


def step(name, fn):
    """One broken source must not stop the others; the digest notes the gap."""
    try:
        return fn()
    except Exception as e:  # noqa: BLE001
        print(f"{name}: {type(e).__name__}: {e}", file=sys.stderr, flush=True)
        return None


def main():
    db = connect(os.path.join(DATA, "netwatch.db"))
    version, last = os.stat(__file__).st_mtime_ns, 0

    def lan():
        gateway, found = sweep()
        if gateway:
            set_meta(db, "gateway_ip", gateway)
        record_sweep(db, int(time.time()), gateway, found)

    while True:
        start = time.time()
        step("dns", lambda: ingest(db))
        step("lan", lan)
        if start - last >= DIGEST_S:
            last = start
            with db:
                for table in ("dns", "presence", "sweeps"):
                    db.execute(f"delete from {table} where hour < ?", (int(start) - KEEP_DAYS * DAY,))
            step("digest", lambda: write_digest(digest(db, int(time.time()))))
        if os.stat(__file__).st_mtime_ns != version:
            print("netwatch.py changed, restarting", flush=True)
            return  # a deploy replaced the file; docker starts the new one
        time.sleep(max(1, SWEEP_S - (time.time() - start)))


if __name__ == "__main__":
    main()
