#!/usr/bin/env python3
"""Monthly OS patch window and hourly update check. Runbook: docs/upgrades.md.

    os-updates check [--no-push] [--accept]   report update health to Uptime Kuma
    os-updates window [--force] [--dry-run]   upgrade everything, reboot if needed

Installed on both hosts as /usr/local/sbin/os-updates, run as root by the
os-updates-check and os-updates-window systemd units. Standard library only.

A window records what was running, upgrades, and reboots only if the OS asks.
The first check after it compares the box with that record, so a window counts
as done only once everything is back. It never removes a package, never touches
a held one, and never reboots into a kernel that has no NVIDIA module.
"""
import argparse
import datetime as dt
import glob
import json
import os
import re
import socket
import subprocess
import sys
import time
import urllib.parse
import urllib.request
from pathlib import Path

CONF = Path("/etc/os-updates/os-updates.conf")
PUSH_URL_FILE = Path("/etc/os-updates/kuma-push-url.txt")
STATE = Path("/var/lib/os-updates/state.json")
NIGHTLY_STAMP = Path("/var/lib/apt/periodic/upgrade-stamp")  # apt touches it on success only
REBOOT_FLAG = Path("/run/reboot-required")

DEFAULTS = {
    "EXPECT_GPUS": "0",           # >0 also turns on the NVIDIA module gate
    "HELD_PACKAGES": "",          # must stay apt-mark held
    "MQTT_HOST": "",              # broker for the Home Assistant sensor
    "PEER": "",                   # the other host: never patch while it is down
    "BUSY_HOURS": "22:30-07:00",  # nightly jobs; no window may start inside
    "TIMEZONE": "America/Denver",
    "WINDOW_MAX_DAYS": "35",
    "NIGHTLY_MAX_DAYS": "3",
}
DAY = 86400
WINDOW_MAX_SECONDS = 2 * 3600


def run(*cmd, env=None):
    """(exit code, output). A missing program counts as a failure."""
    try:
        p = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                           text=True, env={**os.environ, "LC_ALL": "C.UTF-8", **(env or {})})
        return p.returncode, p.stdout.strip()
    except FileNotFoundError:
        return 127, f"{cmd[0]}: not found"


def load_conf():
    conf = dict(DEFAULTS)
    if CONF.exists():
        for line in CONF.read_text().splitlines():
            key, sep, value = line.partition("=")
            if sep and not line.lstrip().startswith("#"):
                conf[key.strip()] = value.strip()
    return conf


def load_state():
    try:
        return json.loads(STATE.read_text())
    except (OSError, ValueError):
        return {}


def save_state(state):
    STATE.parent.mkdir(parents=True, exist_ok=True)
    tmp = STATE.with_suffix(".tmp")
    tmp.write_text(json.dumps(state, indent=1))
    tmp.replace(STATE)


# ---- facts about the box ---------------------------------------------------

def version_key(text):
    return [int(p) if p.isdigit() else p for p in re.split(r"(\d+)", text)]


def newest_kernel():
    kernels = [p.split("vmlinuz-", 1)[1] for p in glob.glob("/boot/vmlinuz-*")]
    return max(kernels, key=version_key) if kernels else os.uname().release


def reboot_needed():
    return REBOOT_FLAG.exists() or newest_kernel() != os.uname().release


def upgradable():
    _, out = run("apt-get", "-s", "--with-new-pkgs", "upgrade")
    return len(re.findall(r"^Inst ", out, re.M))


def running_services():
    """Enabled services that are up. On-demand helpers are not 'enabled'."""
    _, out = run("systemctl", "list-units", "--type=service", "--state=running",
                 "--no-legend", "--plain", "--no-pager")
    names = [line.split()[0] for line in out.splitlines() if line.split()]
    return [n for n in names if run("systemctl", "is-enabled", n)[1] == "enabled"]


def running_containers():
    """Running containers that Docker is meant to bring back by itself."""
    code, ids = run("docker", "ps", "-q")
    if code or not ids:
        return []
    _, out = run("docker", "inspect", "-f",
                 "{{.Name}} {{.HostConfig.RestartPolicy.Name}}", *ids.split())
    pairs = [line.split() for line in out.splitlines()]
    return [p[0].lstrip("/") for p in pairs if len(p) == 2 and p[1] != "no"]


def static_problems(conf):
    """Things that are wrong whether or not a window has just run."""
    problems = []
    if run("dpkg", "--audit")[1]:
        problems.append("dpkg has half-installed packages (dpkg --audit)")
    _, held = run("apt-mark", "showhold")
    for pkg in conf["HELD_PACKAGES"].split():
        if pkg not in held.split():
            problems.append(f"{pkg} is no longer held")
    want = int(conf["EXPECT_GPUS"])
    if want:
        code, out = run("nvidia-smi", "-L")
        have = len(re.findall(r"^GPU \d+:", out, re.M)) if code == 0 else 0
        if have != want:
            problems.append(f"{have} of {want} GPUs visible")
        kernel = newest_kernel()
        if run("modinfo", "-k", kernel, "nvidia")[0]:
            problems.append(f"no NVIDIA module for {kernel}, do not reboot")
    return problems


# ---- check -----------------------------------------------------------------

def missing_since(state):
    snapshot = state.get("snapshot", {})
    services = set(snapshot.get("services", [])) - set(running_services())
    containers = set(snapshot.get("containers", [])) - set(running_containers())
    missing = sorted(services) + sorted(f"container {c}" for c in containers)
    target = state.get("kernel_target")
    if state.get("reboot") and target != os.uname().release:
        missing.insert(0, f"kernel {target} (running {os.uname().release})")
    return missing


def evaluate(conf, state, now, accept=False):
    """(problems, note). Closes the window in `state` once everything is back."""
    phase = state.get("phase")
    if phase == "running" and now - state.get("started", 0) < WINDOW_MAX_SECONDS:
        return [], "patch window in progress"   # half-upgraded on purpose

    problems = static_problems(conf)
    if accept and phase in ("verify", "failed"):
        state.update(phase="done", last_window_ok=now)
    elif phase == "verify":
        missing = missing_since(state)
        if missing:
            problems.append("not back after the patch window: " + ", ".join(missing))
        elif not problems:
            state.update(phase="done", last_window_ok=now)
    elif phase == "failed":
        problems.append("patch window failed: " + state.get("error", "unknown"))
    elif phase == "running":
        problems.append("patch window started but never finished")

    nightly_age = now - NIGHTLY_STAMP.stat().st_mtime if NIGHTLY_STAMP.exists() else None
    if nightly_age is None or nightly_age > int(conf["NIGHTLY_MAX_DAYS"]) * DAY:
        problems.append("nightly security updates are not completing")

    note = f"{upgradable()} packages waiting"
    if reboot_needed():
        note += ", reboot pending"
    last = state.get("last_window_ok")
    if last is None:
        if phase is None:
            problems.append(f"no patch window recorded yet ({note})")
    elif now - last > int(conf["WINDOW_MAX_DAYS"]) * DAY:
        problems.append(f"last patch window was {int((now - last) / DAY)} days ago ({note})")
    return problems, note


def push(problems, note):
    if not PUSH_URL_FILE.exists():
        print(f"os-updates: no push URL in {PUSH_URL_FILE} (docs/uptime-kuma.md)", file=sys.stderr)
        return
    base = PUSH_URL_FILE.read_text().splitlines()[0].strip()   # ends in ?ping=
    query = urllib.parse.urlencode({
        "status": "down" if problems else "up",
        "msg": "; ".join(problems)[:400] if problems else f"ok: {note}",
    })
    try:
        urllib.request.urlopen(f"{base}&{query}", timeout=10).close()
    except OSError as exc:
        # Not the exception text: it can carry the URL, which is a secret.
        print(f"os-updates: Kuma push failed ({type(exc).__name__})", file=sys.stderr)


def next_window():
    """When the window timer fires next (ISO 8601, UTC), or None if it is off."""
    _, out = run("systemctl", "show", "os-updates-window.timer", "--value",
                 "-p", "NextElapseUSecRealtime", env={"TZ": "UTC"})
    try:
        when = dt.datetime.strptime(out, "%a %Y-%m-%d %H:%M:%S UTC")
    except ValueError:
        return None
    return when.replace(tzinfo=dt.timezone.utc).isoformat()


def mqtt_publish(host, messages, port=1883):
    """Publish retained QoS 0 messages (MQTT 3.1.1, no login)."""
    def text(s):
        raw = s.encode()
        return len(raw).to_bytes(2, "big") + raw

    def packet(kind, body):
        size, n = b"", len(body)
        while True:
            n, digit = divmod(n, 128)
            size += bytes([digit | (128 if n else 0)])
            if not n:
                return bytes([kind]) + size + body

    client = f"os-updates-{os.uname().nodename}"
    with socket.create_connection((host, port), timeout=10) as sock:
        sock.sendall(packet(0x10, text("MQTT") + b"\x04\x02\x00\x3c" + text(client)))
        if sock.recv(4) != b"\x20\x02\x00\x00":
            raise OSError("broker refused the connection")
        for topic, payload in messages.items():
            sock.sendall(packet(0x31, text(topic) + payload.encode()))
        sock.sendall(b"\xe0\x00")


def publish_schedule(conf, problems, note):
    """sensor.<host>_next_os_update: the 1-hour phone ping and the dashboard
    banner both read it (docs/upgrades.md)."""
    if not conf["MQTT_HOST"]:
        return
    host = os.uname().nodename
    topic = f"{host}/os_updates/state"
    config = {
        "name": f"{host.capitalize()} next OS update",
        "unique_id": f"{host}_next_os_update",
        "default_entity_id": f"sensor.{host}_next_os_update",
        "device_class": "timestamp",
        "icon": "mdi:update",
        "state_topic": topic,
        "value_template": "{{ value_json.next_window }}",
        "json_attributes_topic": topic,
    }
    state = {"next_window": next_window(), "host": host, "pending": note,
             "problem": "; ".join(problems)}
    try:
        mqtt_publish(conf["MQTT_HOST"], {
            f"homeassistant/sensor/{host}_os_updates/next_window/config": json.dumps(config),
            topic: json.dumps(state),
        })
    except OSError as exc:
        print(f"os-updates: MQTT publish failed ({exc})", file=sys.stderr)


def check(conf, send=True, accept=False):
    state = load_state()
    before = json.dumps(state)
    problems, note = evaluate(conf, state, time.time(), accept)
    if json.dumps(state) != before:
        save_state(state)
    print("os-updates: " + ("; ".join(problems) if problems else "ok") + f" | {note}")
    if send:
        push(problems, note)
        publish_schedule(conf, problems, note)
    return 1 if problems else 0


# ---- window ----------------------------------------------------------------

def in_busy_hours(spec, now):
    start, end = (dt.time.fromisoformat(t) for t in spec.split("-"))
    t = now.time()
    return start <= t < end if start <= end else (t >= start or t < end)


def refusals(conf, state):
    from zoneinfo import ZoneInfo
    found = static_problems(conf)
    if in_busy_hours(conf["BUSY_HOURS"], dt.datetime.now(ZoneInfo(conf["TIMEZONE"]))):
        found.append(f"nightly jobs run during {conf['BUSY_HOURS']} {conf['TIMEZONE']}")
    if conf["PEER"] and run("ping", "-c", "2", "-W", "2", conf["PEER"])[0]:
        found.append(f"the other host ({conf['PEER']}) is down")
    if state.get("phase") == "verify":
        found.append("the last window has not been verified yet")
    return found


def apt(*args):
    code, out = run(
        "apt-get", "-y", "-o", "DPkg::Lock::Timeout=600",
        "-o", "Dpkg::Options::=--force-confdef", "-o", "Dpkg::Options::=--force-confold",
        *args, env={"DEBIAN_FRONTEND": "noninteractive"})
    print(out, flush=True)
    if code:
        raise RuntimeError(f"apt-get {args[-1]} exited {code}")


def window(conf, force=False, dry_run=False):
    state = load_state()
    reasons = refusals(conf, state)
    for reason in reasons:
        print(f"os-updates: blocked: {reason}")
    if dry_run:
        print(f"os-updates: {upgradable()} packages would be upgraded")
        return 1 if reasons else 0
    if reasons and not force:
        # A scheduled run that is refused must not pass silently.
        push(["patch window skipped: " + "; ".join(reasons)], "")
        return 1

    state.update(phase="running", started=time.time(), snapshot={
        "services": running_services(), "containers": running_containers()})
    state.pop("error", None)
    save_state(state)
    try:
        apt("update")
        apt("--with-new-pkgs", "upgrade")   # adds new kernels, never removes a package
        gate = [p for p in static_problems(conf) if "NVIDIA module" in p or "dpkg" in p]
        if gate:
            raise RuntimeError("not rebooting: " + "; ".join(gate))
    except RuntimeError as exc:
        state.update(phase="failed", error=str(exc))
        save_state(state)
        return check(conf)

    state.update(phase="verify", reboot=reboot_needed(), kernel_target=newest_kernel())
    save_state(state)
    if state["reboot"]:
        print("os-updates: rebooting; os-updates-check verifies 10 minutes after boot", flush=True)
        return run("systemctl", "reboot")[0]
    time.sleep(180)   # let restarted services and containers settle
    return check(conf)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest="cmd", required=True)
    c = sub.add_parser("check")
    c.add_argument("--no-push", action="store_true")
    c.add_argument("--accept", action="store_true",
                   help="record the last window as done although something did not come back")
    w = sub.add_parser("window")
    w.add_argument("--force", action="store_true", help="run despite the blocked reasons")
    w.add_argument("--dry-run", action="store_true", help="show blocks and package count only")
    args = parser.parse_args(argv)
    if os.geteuid() != 0:
        parser.error("must run as root")
    conf = load_conf()
    if args.cmd == "check":
        return check(conf, send=not args.no_push, accept=args.accept)
    return window(conf, force=args.force, dry_run=args.dry_run)


if __name__ == "__main__":
    sys.exit(main())
