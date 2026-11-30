"""Tests for the snibbly black-box recorder against a fake /sys + /proc tree."""
import io
import os
import sys
import time

import pytest

import snibbly_blackbox as bb

# Linux-only tool: the fake tree needs ':' in paths (intel-rapl:0) and symlinks.
pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="Linux-only recorder")

# Real output from snibbly, 2026-11-30 (idle, both GPUs).
NVSMI = (
    "0, 39, 18.52, 300, 405, 42, P8, 0, 6866, 0x0000000000000004\n"
    "1, 40, [N/A], 139, 405, 0, P8, 0, 1367, 0x0000000000000001\n"
)


def put(root, path, text):
    p = root / path.lstrip("/")
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text)


@pytest.fixture
def fake(tmp_path, monkeypatch):
    r = tmp_path / "root"
    monkeypatch.setattr(bb, "ROOT", str(r))
    put(r, "/proc/uptime", "700.12 5000.00")
    put(r, "/proc/loadavg", "3.71 3.79 2.86 4/1234 999")
    put(r, "/proc/meminfo", "MemTotal: 32000000 kB\nMemAvailable: 25591808 kB\n")
    put(r, "/sys/class/thermal/thermal_zone0/type", "pch_cannonlake")
    put(r, "/sys/class/thermal/thermal_zone0/temp", "56000")
    put(r, "/sys/class/thermal/thermal_zone2/type", "x86_pkg_temp")
    put(r, "/sys/class/thermal/thermal_zone2/temp", "68000")
    put(r, "/sys/class/hwmon/hwmon3/name", "coretemp")
    put(r, "/sys/class/hwmon/hwmon3/temp1_label", "Package id 0")
    put(r, "/sys/class/hwmon/hwmon3/temp1_input", "68000")
    put(r, "/sys/class/hwmon/hwmon3/temp2_label", "Core 0")
    put(r, "/sys/class/hwmon/hwmon3/temp2_input", "61000")
    put(r, "/sys/class/hwmon/hwmon3/temp3_label", "Core 1")
    put(r, "/sys/class/hwmon/hwmon3/temp3_input", "66000")
    put(r, "/sys/class/hwmon/hwmon1/name", "pch_cannonlake")
    put(r, "/sys/class/hwmon/hwmon1/temp1_input", "56000")
    put(r, "/sys/class/hwmon/hwmon0/name", "nvme")
    put(r, "/sys/class/hwmon/hwmon0/temp1_input", "41850")
    sio = "/sys/class/hwmon/hwmon4/"
    put(r, sio + "name", "nct6791")
    put(r, sio + "temp1_input", "31000")
    put(r, sio + "temp2_input", "37000")
    for i, v in enumerate([831, 2160, 0, 778, 967], start=1):
        put(r, sio + "fan%d_input" % i, str(v))
    for i, v in enumerate([624, 1696, 3472], start=0):
        put(r, sio + "in%d_input" % i, str(v))
    put(r, sio + "in10_input", "216")
    for c, khz in (("cpu0", "4600000"), ("cpu1", "4000000")):
        put(r, "/sys/devices/system/cpu/%s/cpufreq/scaling_cur_freq" % c, khz)
    put(r, "/sys/class/powercap/intel-rapl:0/energy_uj", "1000000")
    put(r, "/sys/class/powercap/intel-rapl:0/max_energy_range_uj", "262143328850")
    put(r, "/proc/net/wireless",
        "Inter-| sta-|   Quality        |\n face | status | link level noise\n"
        " wlo1: 0000   60.  -50.  -256        0      0      0      0      0        0\n")
    return r


def test_parse_nvidia_both_gpus():
    f = bb.parse_nvidia(NVSMI)
    assert f["g0t"] == "39" and f["g0w"] == "18.5" and f["g0sm"] == "300"
    assert f["g0fan"] == "42" and f["g0p"] == "P8" and f["g0vram"] == "6866"
    assert f["g0thr"] == "0x4"
    assert f["g1w"] == "na" and f["g1thr"] == "0x1"


def test_parse_nvidia_ignores_garbage():
    assert bb.parse_nvidia("NVIDIA-SMI has failed\n") == {}
    assert bb.parse_nvidia(None) == {}


def test_system_cpu_board_net(fake):
    hw = bb.hwmon_by_name()
    assert set(hw) == {"coretemp", "pch_cannonlake", "nvme", "nct6791"}
    s = bb.sample_system()
    assert s == {"up": 700, "load": "3.71,3.79,2.86", "run": "4/1234", "memavail": 24992}
    state = {}
    c = bb.sample_cpu(hw, state)
    assert c["pkg"] == 68 and c["coremax"] == 66 and c["mhz"] == "4300/4600"
    assert "cpuw" not in c  # first sample has no RAPL delta yet
    b = bb.sample_board(hw)
    assert b == {"pch": 56, "nvme": 42, "mb": "31,37",
                 "fan": "831,2160,0,778,967", "volt": "624,1696,3472,216"}
    assert bb.sample_net() == {"wifi": -50}


def test_rapl_watts_and_wrap(fake):
    hw = bb.hwmon_by_name()
    state = {"rapl": (0.0, time.monotonic() - 2.0)}
    c = bb.sample_cpu(hw, state)
    assert 0.3 < c["cpuw"] < 0.7  # 1 J over ~2 s
    # counter wrap: previous reading above the current one
    state = {"rapl": (262143328850 - 1000000, time.monotonic() - 1.0)}
    c = bb.sample_cpu(hw, state)
    assert 1.5 < c["cpuw"] < 2.5  # 2 J over ~1 s


def test_loaded_models(fake):
    cmd = "/opt/llama.cpp/build-cuda/bin/llama-server\0--port\0005801\0-m\0/opt/models/Qwen3-Coder-30B-A3B-Q4_K_M.gguf\0"
    put(fake, "/proc/4242/cmdline", cmd)
    put(fake, "/proc/4243/cmdline", "/usr/bin/python3\0-m\0x.gguf\0")
    assert bb.loaded_models() == "Qwen3-Coder-30B-A3B-Q4_K_M"


def test_sample_survives_broken_sensor(fake, monkeypatch):
    def boom():
        raise RuntimeError("x")
    monkeypatch.setattr(bb, "sample_gpu", boom)
    f = bb.sample({})
    assert f["err_boom"] == "RuntimeError"
    assert f["pkg"] == 68 and f["llm"] == "-"


def test_format_line_skips_empty():
    assert bb.format_line("T", {"a": 1, "b": None, "c": "", "d": "x"}) == "T a=1 d=x"


def _bid(tmp, name):
    return os.path.join(tmp, name)


def test_rotation_v1_then_same_boot_then_new_boot(tmp_path):
    d = str(tmp_path / "bb")
    os.makedirs(d)
    # v1 layout: plain previous.log + current.log without a header
    with open(_bid(d, "previous.log"), "w") as f:
        f.write("2026-11-30T17:41:03Z load=3.71 gpu=82,122.19,40\n")
    with open(_bid(d, "current.log"), "w") as f:
        f.write("2026-11-30T19:18:00Z load=0.9\n")

    cur = bb.prepare(d, "aaaaaaaa-1111")
    boots = sorted(os.listdir(_bid(d, "boots")))
    assert len(boots) == 2 and all("-v1" in b for b in boots)
    assert os.path.islink(_bid(d, "previous.log"))
    assert not os.path.exists(cur)

    fd = bb.open_log(cur, "aaaaaaaa-1111")
    os.write(fd, b"2026-11-30T20:00:00Z up=1\n")
    os.close(fd)

    # service restart within the same boot: append, no rotation
    assert bb.prepare(d, "aaaaaaaa-1111") == cur
    fd = bb.open_log(cur, "aaaaaaaa-1111")
    os.write(fd, b"2026-11-30T20:00:05Z up=6\n")
    os.close(fd)
    with open(cur) as f:
        text = f.read()
    assert text.count("# blackbox v2") == 1 and "up=6" in text
    assert len(os.listdir(_bid(d, "boots"))) == 2

    # new boot: archived under the old boot id, previous.log follows it
    bb.prepare(d, "bbbbbbbb-2222")
    boots = sorted(os.listdir(_bid(d, "boots")))
    assert len(boots) == 3 and any("-aaaaaaaa" in b for b in boots)
    with open(_bid(d, "previous.log")) as f:
        assert "up=6" in f.read()


def test_prune_keeps_newest(tmp_path):
    boots = tmp_path / "boots"
    boots.mkdir()
    for i in range(5):
        (boots / ("2026113%dT000000Z-x.log" % i)).write_text("")
    bb.prune(str(boots), keep=2)
    assert sorted(os.listdir(boots)) == ["20261133T000000Z-x.log", "20261134T000000Z-x.log"]


def test_summarize_v1_and_v2(tmp_path):
    p = tmp_path / "log"
    p.write_text(
        "# blackbox v2 boot_id=x started=T interval=5s fields: ...\n"
        "2026-11-30T17:40:53Z g0t=82 g0w=131.0 pkg=63 volt=624,1696\n"
        "2026-11-30T17:41:03Z g0t=80 g0w=183.6 pkg=68 volt=600,1690\n"
        "2026-11-27T01:37:58Z load=1.90 0.48 zone2=50C gpu=37,18.15,0\n"
    )
    buf = io.StringIO()
    bb.summarize(str(p), last=2, out=buf)
    s = buf.getvalue()
    assert "3 samples" in s
    assert "g0w" in s and "183.6" in s and "zone2" in s
    assert "volt" not in s.split("last")[0]
    assert s.rstrip().endswith("gpu=37,18.15,0")
