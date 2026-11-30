#!/usr/bin/env python3
"""snibbly black-box flight recorder, v2 (docs/snibbly.md#black-box-recorder).

snibbly hard-freezes without a single kernel message (no MCE, no Xid, no
watchdog), so the only evidence is what was on disk the moment it died. This
writes one key=value line every few seconds and fsyncs it, so the last lines
before a freeze survive the power cycle.

    snibbly-blackbox                     # run the recorder (blackbox.service)
    snibbly-blackbox --once              # print one sample to stdout and exit
    snibbly-blackbox summarize [FILE]    # peaks + last lines (default: previous.log)

Files under /var/log/blackbox:
    current.log           this boot (first line: "# blackbox v2 boot_id=...")
    boots/<end>-<id>.log  one file per earlier boot, newest 30 kept
    previous.log          symlink to the newest file in boots/

A service restart within the same boot appends to current.log; only a new
boot_id archives it. That way two quick power cycles no longer overwrite the
freeze evidence (v1 kept exactly one previous boot).

Stdlib only; runs as root (RAPL energy and some sensors are root-readable).
"""
import os
import re
import subprocess
import sys
import time

LOG_DIR = os.environ.get("BLACKBOX_DIR", "/var/log/blackbox")
INTERVAL = float(os.environ.get("BLACKBOX_INTERVAL", "5"))
KEEP_BOOTS = int(os.environ.get("BLACKBOX_KEEP", "30"))
MAX_BYTES = int(os.environ.get("BLACKBOX_MAX_BYTES", str(256 * 1024 * 1024)))
# Test hook: prefix for /sys and /proc so the samplers can read a fake tree.
ROOT = os.environ.get("BLACKBOX_ROOT", "")

NVSMI_FIELDS = (
    "index,temperature.gpu,power.draw,clocks.sm,clocks.mem,fan.speed,pstate,"
    "utilization.gpu,memory.used,clocks_event_reasons.active"
)
NVSMI_KEYS = ("t", "w", "sm", "mem", "fan", "p", "u", "vram", "thr")

HEADER_FIELDS = (
    "up=s load=1m,5m,15m run=runnable/total memavail=MiB "
    "pkg=CPU package C coremax=hottest core C cpuw=CPU package W (RAPL avg) "
    "mhz=avg/max core MHz pch=C nvme=C "
    "g<N>t=C g<N>w=W g<N>sm/g<N>mem=MHz g<N>fan=% g<N>p=pstate g<N>u=util% "
    "g<N>vram=MiB g<N>thr=clocks_event_reasons hex "
    "mb=SYSTIN,CPUTIN C fan=fan1..5 RPM volt=in0..in14 raw mV at the NCT6791D pins "
    "(board scaling unknown, compare against idle) "
    "wifi=dBm llm=loaded llama-server models nvms=nvidia-smi ms lag=ms late"
)


# ---------------------------------------------------------------- helpers

def _read(path):
    try:
        with open(ROOT + path) as f:
            return f.read().strip()
    except OSError:
        return None


def _num(text):
    """First number in text, or None."""
    if text is None:
        return None
    m = re.search(r"-?\d+(?:\.\d+)?", text)
    return float(m.group()) if m else None


def _list(pattern_dir, regex):
    """Sorted entries of a directory matching regex (natural number order)."""
    try:
        names = os.listdir(ROOT + pattern_dir)
    except OSError:
        return []
    out = [n for n in names if re.fullmatch(regex, n)]
    return sorted(out, key=lambda n: [int(x) if x.isdigit() else x
                                      for x in re.split(r"(\d+)", n)])


def hwmon_by_name():
    """{name: /sys/class/hwmon/hwmonN}; hwmon numbering changes between boots."""
    out = {}
    for h in _list("/sys/class/hwmon", r"hwmon\d+"):
        path = "/sys/class/hwmon/" + h
        name = _read(path + "/name")
        if name and name not in out:
            out[name] = path
    return out


def _milli(path):
    v = _num(_read(path))
    return None if v is None else int(round(v / 1000))


# ---------------------------------------------------------------- samplers

def sample_system():
    f = {}
    up = _num(_read("/proc/uptime"))
    if up is not None:
        f["up"] = int(up)
    la = (_read("/proc/loadavg") or "").split()
    if len(la) >= 4:
        f["load"] = ",".join(la[:3])
        f["run"] = la[3]
    mi = _read("/proc/meminfo") or ""
    m = re.search(r"MemAvailable:\s+(\d+)", mi)
    if m:
        f["memavail"] = int(m.group(1)) // 1024
    return f


def sample_cpu(hw, state):
    f = {}
    # Package temp: the x86_pkg_temp thermal zone (zone2 on snibbly; v1 logged it as zone2).
    for z in _list("/sys/class/thermal", r"thermal_zone\d+"):
        base = "/sys/class/thermal/" + z
        if _read(base + "/type") == "x86_pkg_temp":
            f["pkg"] = _milli(base + "/temp")
            break
    ct = hw.get("coretemp")
    if ct:
        temps = []
        for t in _list(ct, r"temp\d+_input"):
            label = _read(ct + "/" + t.replace("_input", "_label")) or ""
            if label.startswith("Core"):
                v = _milli(ct + "/" + t)
                if v is not None:
                    temps.append(v)
        if temps:
            f["coremax"] = max(temps)
    # RAPL package energy -> average watts since the last sample.
    e = _num(_read("/sys/class/powercap/intel-rapl:0/energy_uj"))
    now = time.monotonic()
    if e is not None:
        prev = state.get("rapl")
        if prev:
            pe, pt = prev
            de = e - pe
            if de < 0:  # counter wrapped
                rng = _num(_read("/sys/class/powercap/intel-rapl:0/max_energy_range_uj"))
                de += rng or 0
            if now > pt and de >= 0:
                f["cpuw"] = round(de / (now - pt) / 1e6, 1)
        state["rapl"] = (e, now)
    mhz = []
    for c in _list("/sys/devices/system/cpu", r"cpu\d+"):
        v = _num(_read("/sys/devices/system/cpu/%s/cpufreq/scaling_cur_freq" % c))
        if v:
            mhz.append(v / 1000)
    if mhz:
        f["mhz"] = "%d/%d" % (sum(mhz) / len(mhz), max(mhz))
    return f


def sample_board(hw):
    f = {}
    pch = hw.get("pch_cannonlake")
    if pch:
        f["pch"] = _milli(pch + "/temp1_input")
    nvme = hw.get("nvme")
    if nvme:
        f["nvme"] = _milli(nvme + "/temp1_input")
    sio = next((p for n, p in sorted(hw.items()) if n.startswith("nct")), None)
    if sio:
        mb = [_milli(sio + "/temp%d_input" % i) for i in (1, 2)]  # SYSTIN, CPUTIN
        if any(v is not None for v in mb):
            f["mb"] = ",".join("" if v is None else str(v) for v in mb)
        fans = [_read(sio + "/" + n) for n in _list(sio, r"fan\d+_input")]
        if fans:
            f["fan"] = ",".join(x or "" for x in fans)
        volts = [_read(sio + "/" + n) for n in _list(sio, r"in\d+_input")]
        if volts:
            f["volt"] = ",".join(x or "" for x in volts)
    return f


def parse_nvidia(text):
    """nvidia-smi csv,noheader,nounits -> {g0t: .., g0w: .., ...}."""
    f = {}
    for line in (text or "").splitlines():
        cols = [c.strip() for c in line.split(",")]
        if len(cols) != len(NVSMI_KEYS) + 1 or not cols[0].isdigit():
            continue
        idx = cols[0]
        for key, val in zip(NVSMI_KEYS, cols[1:]):
            if val in ("", "[N/A]", "N/A", "[Not Supported]"):
                val = "na"
            elif key == "thr":
                try:
                    val = hex(int(val, 16))
                except ValueError:
                    pass
            elif key == "w":
                try:
                    val = "%.1f" % float(val)
                except ValueError:
                    pass
            f["g%s%s" % (idx, key)] = val
    return f


def sample_gpu():
    t0 = time.monotonic()
    try:
        out = subprocess.run(
            ["nvidia-smi", "--query-gpu=" + NVSMI_FIELDS, "--format=csv,noheader,nounits"],
            capture_output=True, text=True, timeout=4,
        ).stdout
        f = parse_nvidia(out) or {"gpu": "noparse"}
    except subprocess.TimeoutExpired:
        f = {"gpu": "timeout"}  # a hung driver call is itself a symptom
    except OSError:
        f = {"gpu": "missing"}
    f["nvms"] = int((time.monotonic() - t0) * 1000)
    return f


def loaded_models():
    """Model file stems of running llama-server processes (no API key needed)."""
    names = []
    for pid in _list("/proc", r"\d+"):
        raw = None
        try:
            with open(ROOT + "/proc/%s/cmdline" % pid, "rb") as fh:
                raw = fh.read()
        except OSError:
            continue
        args = raw.decode("utf-8", "replace").split("\0")
        if not args or not os.path.basename(args[0]).startswith("llama-server"):
            continue
        model = "?"
        for i, a in enumerate(args[:-1]):
            if a in ("-m", "--model"):
                model = os.path.basename(args[i + 1])
                model = re.sub(r"\.gguf$", "", model)
                break
        names.append(model)
    return "+".join(sorted(names)) or "-"


def sample_net():
    txt = _read("/proc/net/wireless") or ""
    for line in txt.splitlines():
        parts = line.split()
        if parts and parts[0].rstrip(":") == "wlo1" and len(parts) > 3:
            v = _num(parts[3])
            return {"wifi": int(v) if v is not None else "na"}
    return {}


def _safe(fn, *args):
    try:
        return fn(*args)
    except Exception as exc:  # one broken sensor must never stop the recorder
        return {"err_" + fn.__name__: type(exc).__name__}


def sample(state):
    hw = _safe(hwmon_by_name)
    if not isinstance(hw, dict) or any(k.startswith("err_") for k in hw):
        hw = {}
    f = {}
    for part in (
        _safe(sample_system),
        _safe(sample_cpu, hw, state),
        _safe(sample_gpu),
        _safe(sample_board, hw),
        _safe(sample_net),
    ):
        f.update(part)
    f["llm"] = _safe(loaded_models)
    if isinstance(f["llm"], dict):
        f.update(f.pop("llm"))
    return f


def format_line(ts, fields):
    parts = [ts]
    for k, v in fields.items():
        if v is None or v == "":
            continue
        parts.append("%s=%s" % (k, v))
    return " ".join(parts)


# ---------------------------------------------------------------- files

def boot_id():
    return _read("/proc/sys/kernel/random/boot_id") or "unknown"


def _header_boot_id(path):
    try:
        with open(path) as f:
            first = f.readline()
    except OSError:
        return None
    m = re.match(r"# blackbox v2 boot_id=(\S+)", first)
    return m.group(1) if m else None


def _fsync_dir(path):
    try:
        fd = os.open(path, os.O_RDONLY)
    except OSError:
        return
    try:
        os.fsync(fd)
    except OSError:
        pass
    finally:
        os.close(fd)


def _stamp(t):
    return time.strftime("%Y%m%dT%H%M%SZ", time.gmtime(t))


def archive(log_dir, path, tag):
    """Move path into boots/<mtime>-<tag>.log, repoint previous.log, prune."""
    boots = os.path.join(log_dir, "boots")
    os.makedirs(boots, exist_ok=True)
    stem = "%s-%s" % (_stamp(os.path.getmtime(path)), tag)
    dest = os.path.join(boots, stem + ".log")
    n = 1
    while os.path.exists(dest):
        n += 1
        dest = os.path.join(boots, "%s.%d.log" % (stem, n))
    os.replace(path, dest)
    prev = os.path.join(log_dir, "previous.log")
    if os.path.islink(prev) or not os.path.exists(prev):
        tmp = prev + ".tmp"
        if os.path.lexists(tmp):
            os.remove(tmp)
        os.symlink(os.path.join("boots", os.path.basename(dest)), tmp)
        os.replace(tmp, prev)
    prune(boots)
    _fsync_dir(boots)
    _fsync_dir(log_dir)
    return dest


def prune(boots, keep=None):
    keep = KEEP_BOOTS if keep is None else keep
    files = sorted(n for n in os.listdir(boots) if n.endswith(".log"))
    for n in files[:-keep] if keep > 0 else []:
        os.remove(os.path.join(boots, n))


def prepare(log_dir, bid):
    """Rotate at a new boot; returns the path to append to."""
    os.makedirs(log_dir, exist_ok=True)
    cur = os.path.join(log_dir, "current.log")
    prev = os.path.join(log_dir, "previous.log")
    # v1 left previous.log as a plain file: keep it as an archived boot.
    if os.path.isfile(prev) and not os.path.islink(prev):
        archive(log_dir, prev, "v1")
    if os.path.exists(cur):
        old = _header_boot_id(cur)
        if old != bid:
            archive(log_dir, cur, (old or "v1")[:8])
    return cur


def open_log(path, bid):
    fresh = not os.path.exists(path) or os.path.getsize(path) == 0
    fd = os.open(path, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o644)
    if fresh:
        hdr = "# blackbox v2 boot_id=%s started=%s interval=%gs fields: %s\n" % (
            bid, time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), INTERVAL, HEADER_FIELDS)
        os.write(fd, hdr.encode())
        os.fsync(fd)
    return fd


def run():
    bid = boot_id()
    path = prepare(LOG_DIR, bid)
    fd = open_log(path, bid)
    state = {}
    next_t = time.monotonic()
    last = None
    while True:
        now = time.monotonic()
        fields = sample(state)
        if last is not None:
            fields["lag"] = int(max(0.0, (now - last) - INTERVAL) * 1000)
        last = now
        line = format_line(time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), fields)
        os.write(fd, (line + "\n").encode())
        os.fsync(fd)
        if os.fstat(fd).st_size > MAX_BYTES:  # weeks of uptime: split, keep going
            os.close(fd)
            archive(LOG_DIR, path, bid[:8] + "-part")
            fd = open_log(path, bid)
        next_t += INTERVAL
        delay = next_t - time.monotonic()
        if delay < 0:
            next_t = time.monotonic()
            delay = 0
        time.sleep(delay)


# ---------------------------------------------------------------- summarize

def parse_line(line):
    parts = line.split()
    if not parts or parts[0].startswith("#"):
        return None, {}
    out = {}
    for p in parts[1:]:
        if "=" in p:
            k, v = p.split("=", 1)
            out[k] = v
    return parts[0], out


def summarize(path, last=12, out=sys.stdout):
    peaks = {}
    lines = []
    n = 0
    with open(path, errors="replace") as f:
        for line in f:
            ts, kv = parse_line(line)
            if ts is None:
                continue
            n += 1
            lines.append(line.rstrip("\n"))
            if len(lines) > last:
                lines.pop(0)
            for k, v in kv.items():
                if k in ("load", "mhz", "mb", "fan", "volt", "gpu", "llm", "run"):
                    continue  # composite fields: read them in the tail
                x = _num(v)
                if x is None:
                    continue
                lo, lo_t, hi, hi_t = peaks.get(k, (x, ts, x, ts))
                if x < lo:
                    lo, lo_t = x, ts
                if x > hi:
                    hi, hi_t = x, ts
                peaks[k] = (lo, lo_t, hi, hi_t)
    out.write("%s: %d samples\n" % (path, n))
    for k in sorted(peaks):
        lo, lo_t, hi, hi_t = peaks[k]
        out.write("  %-10s min %-9g (%s)  max %-9g (%s)\n" % (k, lo, lo_t, hi, hi_t))
    out.write("last %d samples:\n" % len(lines))
    for line in lines:
        out.write("  " + line + "\n")


def main(argv):
    if argv[1:2] == ["--once"]:
        state = {}
        sample(state)
        time.sleep(1)
        print(format_line(time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), sample(state)))
        return 0
    if argv[1:2] == ["summarize"]:
        path = argv[2] if len(argv) > 2 else os.path.join(LOG_DIR, "previous.log")
        summarize(path)
        return 0
    if len(argv) > 1:
        print(__doc__)
        return 2
    run()
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
