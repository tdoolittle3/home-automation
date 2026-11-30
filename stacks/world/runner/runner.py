#!/usr/bin/env python3
"""worldgen-runner -- runs the Hermes agent's world generator scripts for
worldsmith's build_from_code tool (docs/world.md "Code mode: build_from_code").

Why a separate container: the agent's generator code used to run in its
Hermes sandbox, and the model then had to write the file to the right path,
run it, and hand the output to worldsmith by name -- 4-6 model turns at
minutes each on the local model, and the paths were where it got lost
(2026-11 diagnosis in docs/world.md). build_from_code takes the code as a
tool argument instead, and worldsmith runs it HERE:

  - only the worldgen toolkit (mounted read-only) and numpy/scipy/
    scikit-image; the reference recipes are not in this image at all;
  - no network: the container sits only on an `internal: true` compose
    network whose one other member is worldsmith (no route out, no LAN,
    no world server, no renderer);
  - no secrets: nothing in this container's environment is worth reading
    (no WORLD_TOKEN, no VLM key);
  - non-root, read-only rootfs, a small tmpfs for job dirs, CPU/memory/pids
    limits from compose; per job: a wall-clock timeout, RLIMIT_AS/CPU/FSIZE
    and a fresh process session that is killed as a whole afterwards (plus
    any stray process of ours that escaped it).

Protocol (one job at a time; worldsmith is the only client):
  POST /run {"name": "<asset name>", "code": "<python source>", "timeout_s": 60}
    -> 200 {"ok": true, "spec_json": "<the spec text spec.write() wrote>",
            "stdout": <tail>, "took_s": 1.2}
    -> 200 {"ok": false, "error": "<one line>", "traceback": "<trimmed>",
            "stdout": <tail>, "stderr": <tail>, "timed_out": bool, ...}
  GET /health -> 200 {"ok": true}

The script runs as `python3 -B -s <job>/<name>.py` with WORLDGEN_OUT set to
the job's out dir, so worldgen's spec.write() lands where this reads it.
Stdlib only, so the CI tests run this file directly (no Docker).
"""

import http.server
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
import uuid


def env(name, default=""):
    v = os.environ.get(name, "").strip()
    return v or default


# Where the toolkit is mounted: the same path the Hermes sandbox uses, so a
# script with the skill's `sys.path.insert(0, "/opt/data/skills/...")` line
# runs unchanged here; PYTHONPATH covers scripts without it.
TOOLKIT = env("WORLDGEN_TOOLKIT", "/opt/data/skills/homelab/world-builder/scripts")
JOBS_DIR = env("RUNNER_JOBS_DIR", tempfile.gettempdir())
PORT = int(env("PORT", "8773"))
DEFAULT_TIMEOUT_S = int(env("RUNNER_TIMEOUT_S", "60"))
MAX_TIMEOUT_S = int(env("RUNNER_MAX_TIMEOUT_S", "120"))
# Address space, not RSS: numpy + scikit-image map ~400 MB of shared libs
# before doing anything. The container's cgroup limit (compose) is the real
# memory cap; this one stops a single runaway allocation early.
MEM_MB = int(env("RUNNER_MEM_MB", "1536"))
# A spec may be up to the world server's 4 MB request limit; files over
# FSIZE_MB kill the script (SIGXFSZ) instead of filling the tmpfs.
FSIZE_MB = int(env("RUNNER_FSIZE_MB", "16"))
MAX_SPEC_BYTES = int(env("RUNNER_MAX_SPEC_BYTES", str(4 * 1024 * 1024)))
MAX_CODE_BYTES = 256 * 1024
MAX_BODY_BYTES = MAX_CODE_BYTES + 16 * 1024
TAIL_CHARS = 2000
NAME_OK = re.compile(r"^[a-z0-9][a-z0-9_-]{0,39}$")  # spec.js's asset-name rule

_job_lock = threading.Lock()


# ---------------------------------------------------------------- child side

def child_main(argv):
    """`runner.py --child <mem_mb> <cpu_s> <fsize_mb> <script>`: set the
    limits on this process, then exec the real interpreter on the script.
    A launcher instead of Popen(preexec_fn=...), which is unsafe in the
    threaded server; limits survive the exec."""
    mem_mb, cpu_s, fsize_mb, script = int(argv[0]), int(argv[1]), int(argv[2]), argv[3]
    try:
        import resource
        resource.setrlimit(resource.RLIMIT_AS, (mem_mb * 1024 * 1024,) * 2)
        resource.setrlimit(resource.RLIMIT_CPU, (cpu_s, cpu_s + 2))
        resource.setrlimit(resource.RLIMIT_FSIZE, (fsize_mb * 1024 * 1024,) * 2)
        resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
    except (ImportError, ValueError, OSError):
        pass  # Windows dev box: no rlimits; the wall-clock timeout still applies
    # Run the script through runpy with the toolkit's short names already
    # defined (S, G, B, L, N, GR, C, asset, write), so a script that forgot or
    # garbled its imports still works. run_path keeps the script's own file
    # name and line numbers in tracebacks; the script can still import
    # whatever it likes and shadow these names.
    argv2 = [sys.executable, "-B", "-s", "-c", PRELUDE, script]
    if os.name == "nt":  # no exec that keeps the pid on Windows
        sys.exit(subprocess.call(argv2))
    os.execv(sys.executable, argv2)


PRELUDE = """\
import runpy, sys
script = sys.argv[1]
sys.argv = [script]
try:
    import worldgen as _w
    g = {k: getattr(_w, k) for k in getattr(_w, '__all__', [])}
except Exception:
    g = {}  # a broken toolkit import surfaces when the script imports it
runpy.run_path(script, init_globals=g, run_name='__main__')
"""


# ---------------------------------------------------------------- output help

def _tail(text, n=TAIL_CHARS):
    text = text or ""
    return text if len(text) <= n else "..." + text[-n:]


def _read_capped(path, limit):
    try:
        with open(path, "rb") as f:
            f.seek(0, os.SEEK_END)
            size = f.tell()
            f.seek(max(0, size - limit))
            return f.read().decode("utf-8", "replace"), size
    except OSError:
        return "", 0


FRAME_RE = re.compile(r'^  File "(?P<file>[^"]+)", line (?P<line>\d+)')


def trim_traceback(stderr, script_name, job_dir="", toolkit=TOOLKIT):
    """The useful part of a Python traceback for the model that wrote the
    script: its own frames (with their source lines), the frame that
    raised, and the exception -- not 20 frames of numpy. Paths are
    shortened to "<name>.py" / "worldgen/<module>.py"."""
    text = stderr or ""
    i = text.rfind("Traceback (most recent call last):")
    if i < 0:
        lines = [l for l in text.strip().splitlines() if l.strip()]
        return _shorten("\n".join(lines[-15:]), job_dir, toolkit)
    lines = text[i:].rstrip().splitlines()
    head, frames, tail = lines[0], [], []
    j = 1
    while j < len(lines):
        m = FRAME_RE.match(lines[j])
        if m:
            body = [lines[j]]
            j += 1
            while j < len(lines) and lines[j].startswith("    "):
                body.append(lines[j])
                j += 1
            frames.append((m.group("file"), body))
            continue
        tail = lines[j:]
        break
    keep, skipped = [], False
    for k, (f, body) in enumerate(frames):
        if os.path.basename(f) == script_name or k == len(frames) - 1:
            keep.extend(body)
            skipped = False
        elif not skipped:
            keep.append("  ...")
            skipped = True
    out = "\n".join([head] + keep + tail[-6:])
    out = _shorten(out, job_dir, toolkit)
    return out if len(out) <= 4000 else out[:1500] + "\n...\n" + out[-2400:]


def _shorten(text, job_dir, toolkit):
    for prefix in (job_dir, toolkit):
        if prefix:
            norm = os.path.normpath(prefix)
            for p in {prefix, norm, prefix.replace("\\", "/"), norm.replace("/", "\\")}:
                p = p.rstrip("/\\")
                text = text.replace(p + "\\", "").replace(p + "/", "")
    # site-packages frames: just the package path
    return re.sub(r'"[^"]*site-packages[/\\]', '"', text)


def _error_line(tb):
    """Last line of a traceback: 'NameError: name 'x' is not defined'."""
    for l in reversed((tb or "").splitlines()):
        if l.strip() and not l.startswith(" "):
            return l.strip()[:300]
    return ""


def _script_line(tb, script_name):
    """Line number of the last frame in the model's own script, or None."""
    n = None
    for l in (tb or "").splitlines():
        m = FRAME_RE.match(l)
        if m and os.path.basename(m.group("file")) == script_name:
            n = int(m.group("line"))
    return n


# ---------------------------------------------------------------- stray processes

def _ancestors():
    out, pid = set(), os.getpid()
    while pid > 1:
        out.add(pid)
        try:
            with open(f"/proc/{pid}/stat") as f:
                pid = int(f.read().rsplit(")", 1)[1].split()[1])
        except (OSError, ValueError, IndexError):
            break
    out.add(1)
    return out


def kill_strays():
    """Kill every process of our uid that isn't this server or an ancestor:
    a script that double-forked out of its session must not linger and
    tamper with the next job. Linux only (no /proc elsewhere), and only
    where RUNNER_KILL_STRAYS=1 (the image sets it): on a dev box or CI
    runner the same uid owns unrelated processes."""
    if env("RUNNER_KILL_STRAYS") != "1" or not os.path.isdir("/proc") or not hasattr(os, "getuid"):
        return 0
    keep, uid, n = _ancestors(), os.getuid(), 0
    for d in os.listdir("/proc"):
        if not d.isdigit() or int(d) in keep:
            continue
        try:
            if os.stat(f"/proc/{d}").st_uid != uid:
                continue
            os.kill(int(d), signal.SIGKILL)
            n += 1
        except (OSError, ProcessLookupError):
            pass
    return n


# ---------------------------------------------------------------- one job

def run_job(name, code, timeout_s=None, jobs_dir=None):
    """Run one generator script; returns the response dict (never raises
    for problems in the script itself)."""
    if not isinstance(name, str) or not NAME_OK.match(name):
        return {"ok": False, "error": "name must be an asset name (lowercase a-z 0-9 _ -, max 40)"}
    if not isinstance(code, str) or not code.strip():
        return {"ok": False, "error": "code is empty"}
    if len(code.encode()) > MAX_CODE_BYTES:
        return {"ok": False, "error": f"code is over {MAX_CODE_BYTES // 1024} KB"}
    try:
        timeout = max(1, min(int(timeout_s or DEFAULT_TIMEOUT_S), MAX_TIMEOUT_S))
    except (TypeError, ValueError):
        timeout = DEFAULT_TIMEOUT_S
    base = jobs_dir or JOBS_DIR
    job = os.path.join(base, f"job-{uuid.uuid4().hex[:12]}")
    out_dir = os.path.join(job, "out")
    script = os.path.join(job, f"{name}.py")
    t0 = time.monotonic()
    with _job_lock:
        try:
            os.makedirs(out_dir)
            with open(script, "w", encoding="utf-8", newline="\n") as f:
                f.write(code)
            res = _execute(name, script, job, out_dir, timeout)
        finally:
            kill_strays()
            shutil.rmtree(job, ignore_errors=True)
    res["took_s"] = round(time.monotonic() - t0, 2)
    return res


def _child_env(job, out_dir):
    e = {"PATH": "/usr/local/bin:/usr/bin:/bin", "PYTHONPATH": TOOLKIT, "WORLDGEN_OUT": out_dir,
         "HOME": job, "TMPDIR": job, "PYTHONIOENCODING": "utf-8", "PYTHONUNBUFFERED": "1",
         "WORLDGEN_RUNNER": "1",  # spec.write() skips its "next: preview_from_file" hint
         # one thread each: the container has 1 CPU, and BLAS thread pools
         # reserve address space that RLIMIT_AS counts
         "OMP_NUM_THREADS": "1", "OPENBLAS_NUM_THREADS": "1", "MKL_NUM_THREADS": "1"}
    if os.name == "nt":  # a Windows dev box: Python won't start without these
        for k in ("SYSTEMROOT", "WINDIR", "PATH"):
            if os.environ.get(k):
                e[k] = os.environ[k]
    return e


def _execute(name, script, job, out_dir, timeout):
    so_path, se_path = os.path.join(job, "stdout.txt"), os.path.join(job, "stderr.txt")
    cmd = [sys.executable, "-B", "-s", os.path.abspath(__file__), "--child",
           str(MEM_MB), str(timeout + 1), str(FSIZE_MB), script]
    kw = {"start_new_session": True} if os.name != "nt" else {
        "creationflags": getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)}
    timed_out = False
    with open(so_path, "wb") as so, open(se_path, "wb") as se:
        p = subprocess.Popen(cmd, cwd=job, env=_child_env(job, out_dir), stdin=subprocess.DEVNULL,
                             stdout=so, stderr=se, **kw)
        try:
            rc = p.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            timed_out = True
            _kill_tree(p)
            rc = p.wait()
    stdout, _ = _read_capped(so_path, TAIL_CHARS * 4)
    stderr, _ = _read_capped(se_path, 64 * 1024)
    base = {"stdout": _tail(stdout), "exit_code": rc, "timed_out": timed_out}
    if timed_out:
        return {**base, "ok": False, "stderr": _tail(stderr, 800),
                "error": (f"the script ran longer than {timeout} s and was stopped: lower the resolution "
                          "or budget, compute fewer/larger pieces, or vectorise the loops with numpy")}
    if rc != 0:
        if rc in (-signal.SIGKILL if hasattr(signal, "SIGKILL") else -9, 137):
            why = f"was killed (out of memory? the limit is about {MEM_MB} MB): lower the resolution or budget"
        elif hasattr(signal, "SIGXFSZ") and rc == -signal.SIGXFSZ:
            why = f"wrote a file over {FSIZE_MB} MB and was stopped: lower the resolution or use instances"
        elif hasattr(signal, "SIGXCPU") and rc == -signal.SIGXCPU:
            why = f"used more than {timeout} s of CPU and was stopped"
        else:
            why = None
        if "SPEC PROBLEMS" in stderr:
            probs = stderr[stderr.find("SPEC PROBLEMS"):].strip()
            return {**base, "ok": False, "error": "spec.write() refused the spec (fix the script, run again)",
                    "spec_problems": _tail(probs, 2500)}
        tb = trim_traceback(stderr, os.path.basename(script), job)
        line = _script_line(tb, os.path.basename(script))
        return {**base, "ok": False, "traceback": tb, "line": line, "stderr": "" if tb else _tail(stderr, 800),
                "error": f"the script {why}" if why else
                (f"the script failed{f' at line {line}' if line else ''}: {_error_line(tb) or f'exit {rc}'}")}
    spec_path = os.path.join(out_dir, f"{name}.spec.json")
    if not os.path.isfile(spec_path):
        others = sorted(f[:-len(".spec.json")] for f in os.listdir(out_dir) if f.endswith(".spec.json"))
        return {**base, "ok": False, "wrote": others,
                "error": (f'the script finished but wrote no spec named "{name}"'
                          + (f" (it wrote {', '.join(others)}: name the asset \"{name}\")" if others else
                             f': end it with S.write(S.asset("{name}", parts, near=...))'))}
    size = os.path.getsize(spec_path)
    if size > MAX_SPEC_BYTES:
        return {**base, "ok": False,
                "error": f"the spec is {size // 1024} KB, over the world's {MAX_SPEC_BYTES // 1024} KB limit: "
                         "lower the resolution or use instances"}
    with open(spec_path, encoding="utf-8") as f:
        spec_json = f.read()
    return {**base, "ok": True, "spec_json": spec_json, "spec_bytes": size}


def _kill_tree(p):
    try:
        if os.name != "nt":
            os.killpg(p.pid, signal.SIGKILL)
        else:
            subprocess.run(["taskkill", "/F", "/T", "/PID", str(p.pid)], capture_output=True)
    except (OSError, ProcessLookupError):
        pass
    try:
        p.kill()
    except OSError:
        pass


# ---------------------------------------------------------------- HTTP

class Handler(http.server.BaseHTTPRequestHandler):
    server_version = "worldgen-runner"

    def _send(self, code, obj):
        body = json.dumps(obj).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):  # noqa: N802
        if self.path == "/health":
            return self._send(200, {"ok": True, "busy": _job_lock.locked()})
        self._send(404, {"ok": False, "error": "no route"})

    def do_POST(self):  # noqa: N802
        if self.path != "/run":
            return self._send(404, {"ok": False, "error": "no route"})
        try:
            n = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            n = -1
        if n <= 0 or n > MAX_BODY_BYTES:
            # drain a modest overshoot so the client reads the answer instead
            # of a reset; a huge body just gets the connection closed
            left = min(max(n, 0), 4 * MAX_BODY_BYTES)
            while left > 0:
                chunk = self.rfile.read(min(left, 65536))
                if not chunk:
                    break
                left -= len(chunk)
            self.close_connection = True
            return self._send(413, {"ok": False, "error": f"body must be 1..{MAX_BODY_BYTES} bytes"})
        try:
            req = json.loads(self.rfile.read(n))
        except ValueError:
            return self._send(400, {"ok": False, "error": "body is not JSON"})
        if not isinstance(req, dict):
            return self._send(400, {"ok": False, "error": "body must be a JSON object"})
        self._send(200, run_job(req.get("name"), req.get("code"), req.get("timeout_s")))

    def log_message(self, fmt, *args):  # one line per request, no bodies
        sys.stderr.write("%s %s\n" % (self.address_string(), fmt % args))


def main():
    if not os.path.isdir(os.path.join(TOOLKIT, "worldgen")):
        sys.stderr.write(f"WARNING: no worldgen toolkit at {TOOLKIT} (mount the skill's scripts dir)\n")
    srv = http.server.ThreadingHTTPServer(("0.0.0.0", PORT), Handler)
    sys.stderr.write(f"worldgen-runner on :{PORT}, toolkit {TOOLKIT}, timeout {DEFAULT_TIMEOUT_S}s, "
                     f"mem {MEM_MB} MB\n")
    srv.serve_forever()


if __name__ == "__main__":
    if len(sys.argv) > 1 and sys.argv[1] == "--child":
        child_main(sys.argv[2:])
    else:
        main()
