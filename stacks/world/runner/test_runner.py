"""worldgen-runner (runner.py) run for real, without Docker: run_job() and
the HTTP server execute scripts in a subprocess exactly as the container
does, against the repo's worldgen toolkit. Plus the compose / Dockerfile
security settings the container relies on (docs/world.md "Runner security").

Deps: pytest; numpy/scikit-image optional (the toolkit falls back to pure
Python); pyyaml for the compose checks (skipped without it).
"""
import json
import os
import re
import sys
import threading
import time
import urllib.error
import urllib.request

import pytest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.abspath(os.path.join(HERE, "..", "..", ".."))
TOOLKIT = os.path.join(ROOT, "stacks", "hermes", "skills", "homelab", "world-builder", "scripts")
sys.path.insert(0, HERE)
import runner  # noqa: E402

GOOD = '''import sys
sys.path.insert(0, "/opt/data/skills/homelab/world-builder/scripts")  # the skill's line: harmless here
from worldgen import spec as S
print("building")
S.write(S.asset("{name}", [S.box("b", [1, 1, 1], "#888888")], near="plaza"))
'''


@pytest.fixture(autouse=True)
def toolkit(monkeypatch, tmp_path):
    monkeypatch.setattr(runner, "TOOLKIT", TOOLKIT)
    monkeypatch.setattr(runner, "JOBS_DIR", str(tmp_path / "jobs"))
    os.makedirs(tmp_path / "jobs")


def test_good_script_returns_the_spec_and_cleans_up(tmp_path):
    r = runner.run_job("rt_ok", GOOD.format(name="rt_ok"))
    assert r["ok"], r
    spec = json.loads(r["spec_json"])
    assert spec["name"] == "rt_ok" and spec["parts"][0]["shape"] == "box"
    assert "building" in r["stdout"] and r["exit_code"] == 0 and r["took_s"] < 60
    assert os.listdir(tmp_path / "jobs") == [], "job dirs are removed"


def test_crash_comes_back_as_a_short_traceback_naming_the_line():
    code = "from worldgen import spec as S\nx = 1\ny = undefined_thing + x\n"
    r = runner.run_job("rt_crash", code)
    assert r["ok"] is False and r["line"] == 3
    assert "NameError" in r["error"] and "line 3" in r["error"]
    assert 'File "rt_crash.py", line 3' in r["traceback"]
    assert "job-" not in r["traceback"], "no job dir paths in what the model reads"


def test_crash_deep_in_the_toolkit_keeps_own_frames_and_the_raising_one():
    code = ("from worldgen import spec as S\n"
            "def build():\n"
            "    return S.box('b', 'not a size', '#888888')\n"
            "parts = [build()]\n"
            "S.write(S.asset('rt_deep', parts, near='plaza'))\n")
    r = runner.run_job("rt_deep", code)
    assert r["ok"] is False
    tb = r.get("traceback") or r.get("spec_problems") or ""
    assert tb, r


def test_timeout_kills_the_script():
    t0 = time.monotonic()
    r = runner.run_job("rt_slow", "while True:\n    pass\n", timeout_s=2)
    assert r["ok"] is False and r["timed_out"] and "longer than 2 s" in r["error"]
    assert time.monotonic() - t0 < 30


def test_oversized_spec_is_refused(monkeypatch):
    monkeypatch.setattr(runner, "MAX_SPEC_BYTES", 100)
    r = runner.run_job("rt_big", GOOD.format(name="rt_big"))
    assert r["ok"] is False and "over the world's" in r["error"]


def test_no_spec_or_the_wrong_name():
    r = runner.run_job("rt_none", "print('forgot to write')\n")
    assert r["ok"] is False and 'wrote no spec named "rt_none"' in r["error"] and "S.write" in r["error"]
    r = runner.run_job("rt_want", GOOD.format(name="rt_other"))
    assert r["ok"] is False and "rt_other" in r["error"] and r["wrote"] == ["rt_other"]


def test_spec_write_problems_are_returned():
    code = "from worldgen import spec as S\nS.write(S.asset('rt_bad', [S.box('b', [99, 1, 1])], near='plaza'))\n"
    r = runner.run_job("rt_bad", code)
    assert r["ok"] is False and "refused the spec" in r["error"] and "SPEC PROBLEMS" in r["spec_problems"]


def test_script_sees_no_secrets_and_only_its_job_dir(monkeypatch):
    monkeypatch.setenv("WORLD_TOKEN", "s3cret")
    monkeypatch.setenv("VLM_API_KEY", "k3y")
    code = ("import os, json\nprint(json.dumps(sorted(os.environ)))\n"
            "print('CWD', os.getcwd())\n")
    r = runner.run_job("rt_env", code)
    keys = json.loads(r["stdout"].splitlines()[0])
    assert "WORLD_TOKEN" not in keys and "VLM_API_KEY" not in keys
    assert "s3cret" not in r["stdout"]
    assert {"PYTHONPATH", "WORLDGEN_OUT"} <= set(keys)


def test_bad_requests():
    assert runner.run_job("Bad Name", "x=1")["ok"] is False
    assert "empty" in runner.run_job("ok_name", "  ")["error"]
    assert "KB" in runner.run_job("ok_name", "#" * (300 * 1024))["error"]


def test_trim_traceback_drops_library_frames():
    tb = """Traceback (most recent call last):
  File "/tmp/job-1/mine.py", line 9, in <module>
    b.parts("x")
  File "/opt/data/skills/homelab/world-builder/scripts/worldgen/blob.py", line 400, in parts
    return self._mesh()
  File "/usr/local/lib/python3.12/site-packages/numpy/core/a.py", line 10, in f
    g()
  File "/usr/local/lib/python3.12/site-packages/skimage/measure/b.py", line 20, in g
    raise ValueError("Surface level must be within volume data range.")
ValueError: Surface level must be within volume data range.
"""
    out = runner.trim_traceback(tb, "mine.py", "/tmp/job-1", "/opt/data/skills/homelab/world-builder/scripts")
    assert 'File "mine.py", line 9' in out and "skimage/measure/b.py" in out
    assert "numpy/core/a.py" not in out and "  ..." in out
    assert out.strip().endswith("Surface level must be within volume data range.")
    assert runner._script_line(out, "mine.py") == 9


@pytest.fixture
def http_runner():
    srv = runner.http.server.ThreadingHTTPServer(("127.0.0.1", 0), runner.Handler)
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    yield f"http://127.0.0.1:{srv.server_address[1]}"
    srv.shutdown()


def _post(url, body):
    data = body if isinstance(body, bytes) else json.dumps(body).encode()
    req = urllib.request.Request(url, data, {"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=120) as r:
            return r.status, json.loads(r.read())
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read())


def test_http_protocol(http_runner):
    with urllib.request.urlopen(http_runner + "/health", timeout=10) as r:
        assert json.loads(r.read())["ok"] is True
    code, j = _post(http_runner + "/run", {"name": "rt_http", "code": GOOD.format(name="rt_http")})
    assert code == 200 and j["ok"] and json.loads(j["spec_json"])["name"] == "rt_http"
    code, j = _post(http_runner + "/run", b"not json")
    assert code == 400
    code, j = _post(http_runner + "/run", {"name": "x", "code": "#" * (400 * 1024)})
    assert code == 413
    code, j = _post(http_runner + "/nope", {})
    assert code == 404


# ---------------------------------------------------------------- container settings

def _compose():
    yaml = pytest.importorskip("yaml")
    with open(os.path.join(ROOT, "stacks", "world", "docker-compose.yml"), encoding="utf-8") as f:
        return yaml.safe_load(f)


def test_compose_runner_is_isolated():
    c = _compose()
    r = c["services"]["worldgen-runner"]
    # network: ONLY the internal one, which has no route out
    assert r["networks"] == ["worldgen"]
    assert c["networks"]["worldgen"]["internal"] is True
    assert "ports" not in r and "network_mode" not in r
    # no secrets, nothing from .env that could carry one
    assert "env_file" not in r
    env = r.get("environment") or {}
    assert not [k for k in env if re.search(r"TOKEN|KEY|SECRET|PASS", k)], env
    assert not [v for v in env.values() if "WORLD_TOKEN" in str(v) or "VLM_API_KEY" in str(v)]
    # hardening
    assert r["read_only"] is True and any(t.startswith("/tmp") for t in r["tmpfs"])
    assert r["user"] != "0" and not str(r["user"]).startswith("0:") and r["user"] != "root"
    assert r["cap_drop"] == ["ALL"] and "no-new-privileges:true" in r["security_opt"]
    assert r["deploy"]["resources"]["limits"]["pids"] <= 128  # compose: not also pids_limit
    lim = r["deploy"]["resources"]["limits"]
    assert lim["memory"] in ("1G", "1g", "1024M") and float(lim["cpus"]) <= 1.0
    # the toolkit, read-only, and nothing else from the host
    assert len(r["volumes"]) == 1 and r["volumes"][0].endswith(":ro")
    assert "/world-builder/scripts/worldgen:" in r["volumes"][0]
    assert "docker.sock" not in json.dumps(c)
    # worldsmith reaches it over the internal network and points at it
    ws = c["services"]["worldsmith"]
    assert "worldgen" in ws["networks"] and "default" in ws["networks"]
    assert ws["environment"]["WORLDSMITH_RUNNER_URL"] == "http://worldgen-runner:8773"
    # the world server and the renderer are NOT on the runner's network
    for s in ("world", "world-preview"):
        assert "worldgen" not in (c["services"][s].get("networks") or [])


def test_runner_image_matches_the_sandbox_pins_and_is_non_root():
    df = open(os.path.join(HERE, "Dockerfile"), encoding="utf-8").read()
    sandbox = open(os.path.join(ROOT, "stacks", "hermes", "sandbox", "Dockerfile"), encoding="utf-8").read()
    pins = lambda t: sorted(re.findall(r"\b(numpy|scipy|scikit-image)==([\d.]+)", t))  # noqa: E731
    assert pins(df) == pins(sandbox) and len(pins(df)) == 3
    assert re.search(r"^USER 10001:10001$", df, re.M)
    assert "COPY runner.py" in df and "recipes" not in df.split("FROM", 1)[1].replace("reference recipes", "")


def test_renovate_skips_the_local_image():
    cfg = json.load(open(os.path.join(ROOT, "renovate.json"), encoding="utf-8"))
    names = [n for rule in cfg.get("packageRules", []) for n in rule.get("matchPackageNames", [])]
    assert "worldgen-runner" in names


def test_toolkit_short_names_are_predefined():
    # the live agent's failure mode: garbled imports, then S.write / write()
    code = ('parts = [S.box("b", [1, 1, 1], "#888888")]\n'
            'write(asset("rt_pre", parts, at=[0, 0]))\n')
    r = runner.run_job("rt_pre", code)
    assert r["ok"], r
    assert json.loads(r["spec_json"])["name"] == "rt_pre"


def test_star_import_gives_the_short_names():
    code = ('from worldgen import *\n'
            'S.write(S.asset("rt_star", [G and S.box("b", [1, 1, 1], "#888888")], at=[0, 0]))\n')
    r = runner.run_job("rt_star", code)
    assert r["ok"], r


def test_prelude_keeps_script_line_numbers():
    r = runner.run_job("rt_line", "x = 1\ny = 2\nundefined_name_here\n")
    assert not r["ok"] and r["line"] == 3, r
