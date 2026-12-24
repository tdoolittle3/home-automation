"""os_updates.py against a fake box: no apt, systemd or root involved."""
import datetime as dt
import json
import socket
import threading
import types

import pytest

import os_updates as ou

NOW = 1_800_000_000.0
OLD, NEW = "7.0.0-48-generic", "7.0.0-56-generic"
real_in_busy_hours = ou.in_busy_hours   # the box fixture replaces it


@pytest.fixture
def box(tmp_path, monkeypatch):
    """A healthy two-GPU box. Tests break one thing at a time."""
    b = types.SimpleNamespace(
        kernel=OLD, newest=OLD, modules={OLD}, gpus=2, held="nvidia-driver-580",
        audit="", ping=0, upgrade_code=0, installs=None,
        services=["ssh.service", "litellm.service"], containers=["dns"], calls=[], pushed=[])

    def run(*cmd, env=None):
        b.calls.append(cmd)
        if cmd[0] == "nvidia-smi":
            return 0, "\n".join(f"GPU {i}: card" for i in range(b.gpus))
        if cmd[0] == "modinfo":
            return (0 if cmd[2] in b.modules else 1), ""
        if cmd[0] == "apt-mark":
            return 0, b.held
        if cmd[0] == "dpkg":
            return 0, b.audit
        if cmd[0] == "ping":
            return b.ping, ""
        if cmd[:2] == ("apt-get", "-s"):
            return 0, "Inst a\nInst b\nConf a"
        if cmd[0] == "apt-get" and cmd[-1] == "upgrade":
            b.newest = b.installs or b.newest
            return b.upgrade_code, ""
        return 0, ""

    monkeypatch.setattr(ou, "run", run)
    monkeypatch.setattr(ou, "newest_kernel", lambda: b.newest)
    monkeypatch.setattr(ou.os, "uname", lambda: types.SimpleNamespace(release=b.kernel), raising=False)
    monkeypatch.setattr(ou, "running_services", lambda: list(b.services))
    monkeypatch.setattr(ou, "running_containers", lambda: list(b.containers))
    monkeypatch.setattr(ou, "push", lambda problems, note: b.pushed.append(problems))
    monkeypatch.setattr(ou, "in_busy_hours", lambda spec, now: False)
    monkeypatch.setattr(ou.time, "sleep", lambda s: None)
    monkeypatch.setattr(ou.time, "time", lambda: NOW)
    monkeypatch.setattr(ou, "STATE", tmp_path / "state.json")
    monkeypatch.setattr(ou, "REBOOT_FLAG", tmp_path / "reboot-required")
    stamp = tmp_path / "upgrade-stamp"
    stamp.touch()
    ou.os.utime(stamp, (NOW, NOW))
    monkeypatch.setattr(ou, "NIGHTLY_STAMP", stamp)
    b.conf = {**ou.DEFAULTS, "EXPECT_GPUS": "2", "HELD_PACKAGES": "nvidia-driver-580",
              "PEER": "192.0.2.1"}
    b.rebooted = lambda: ("systemctl", "reboot") in b.calls
    ou.save_state({"phase": "done", "last_window_ok": NOW - ou.DAY})
    return b


def problems(box):
    return "; ".join(ou.evaluate(box.conf, ou.load_state(), NOW)[0])


def test_healthy_box_is_quiet(box):
    assert problems(box) == ""


@pytest.mark.parametrize("change, text", [
    ({"audit": "broken"}, "half-installed"),
    ({"held": ""}, "no longer held"),
    ({"gpus": 1}, "1 of 2 GPUs"),
    ({"newest": NEW}, "do not reboot"),
])
def test_static_problems_are_reported(box, change, text):
    vars(box).update(change)
    assert text in problems(box)


def test_stale_nightly_updates(box):
    ou.os.utime(ou.NIGHTLY_STAMP, (NOW - 4 * ou.DAY,) * 2)
    assert "nightly security updates" in problems(box)


def test_overdue_and_never_run_windows(box):
    ou.save_state({"phase": "done", "last_window_ok": NOW - 36 * ou.DAY})
    assert "36 days ago (2 packages waiting" in problems(box)
    ou.save_state({})
    assert "no patch window recorded" in problems(box)


def test_window_with_new_kernel_reboots_then_verifies(box):
    box.installs = NEW
    box.modules.add(NEW)
    assert ou.window(box.conf) == 0
    assert box.rebooted()
    assert ou.load_state()["phase"] == "verify"
    # Booted, but one service is missing: red, and the window stays open.
    box.kernel = NEW
    box.services.remove("litellm.service")
    assert ou.check(box.conf) == 1
    assert "litellm.service" in box.pushed[-1][0]
    # It comes back: green, window recorded.
    box.services.append("litellm.service")
    assert ou.check(box.conf) == 0
    assert ou.load_state()["last_window_ok"] == NOW


def test_booting_the_old_kernel_is_noticed(box):
    box.installs = NEW
    box.modules.add(NEW)
    ou.window(box.conf)
    assert f"kernel {NEW} (running {OLD})" in problems(box)


def test_no_reboot_without_nvidia_module(box):
    box.installs = NEW
    assert ou.window(box.conf) == 1
    assert not box.rebooted()
    assert "patch window failed: not rebooting" in "; ".join(box.pushed[-1])


def test_apt_failure_does_not_reboot(box):
    box.upgrade_code = 100
    assert ou.window(box.conf) == 1
    assert not box.rebooted()


def test_no_reboot_when_not_needed(box):
    assert ou.window(box.conf) == 0
    assert not box.rebooted()
    assert ou.load_state()["phase"] == "done"


def test_window_refused_while_peer_is_down(box):
    box.ping = 1
    assert ou.window(box.conf) == 1
    assert "skipped" in box.pushed[-1][0]
    assert not any(c[0] == "apt-get" for c in box.calls)


def test_dry_run_changes_nothing(box):
    before = ou.load_state()
    assert ou.window(box.conf, dry_run=True) == 0
    assert ou.load_state() == before and not box.pushed
    assert all(c[1] == "-s" for c in box.calls if c[0] == "apt-get")


def test_hourly_check_ignores_a_running_window(box):
    box.audit = "mid-upgrade"
    ou.save_state({"phase": "running", "started": NOW - 600})
    assert problems(box) == ""
    ou.save_state({"phase": "running", "started": NOW - 3 * 3600})
    assert "never finished" in problems(box)


def test_accept_closes_a_window(box):
    ou.save_state({"phase": "verify", "snapshot": {"containers": ["retired"]}})
    assert "container retired" in problems(box)
    assert ou.check(box.conf, accept=True) == 0


@pytest.mark.parametrize("shown, expected", [
    ("Sat 2027-01-02 15:30:00 UTC", "2027-01-02T15:30:00+00:00"), ("", None)])
def test_next_window_from_systemd(monkeypatch, shown, expected):
    monkeypatch.setattr(ou, "run", lambda *cmd, env=None: (0, shown))
    assert ou.next_window() == expected


def test_schedule_reaches_the_broker(box, monkeypatch):
    """A tiny fake broker decodes what publish_schedule sends."""
    monkeypatch.setattr(ou.os, "uname", lambda: types.SimpleNamespace(nodename="snibbly"), raising=False)
    monkeypatch.setattr(ou, "next_window", lambda: "2027-01-02T15:30:00+00:00")
    server = socket.create_server(("127.0.0.1", 0))
    port, received = server.getsockname()[1], []

    def broker():
        conn, _ = server.accept()
        with conn, conn.makefile("rb") as f:
            while (kind := f.read(1)) != b"\xe0":
                size = shift = 0
                while True:
                    digit = f.read(1)[0]
                    size |= (digit & 127) << shift
                    shift += 7
                    if digit < 128:
                        break
                body = f.read(size)
                if kind == b"\x10":
                    conn.sendall(b"\x20\x02\x00\x00")
                else:
                    n = int.from_bytes(body[:2], "big")
                    received.append((kind, body[2:2 + n].decode(), json.loads(body[2 + n:])))

    thread = threading.Thread(target=broker, daemon=True)
    thread.start()
    publish = ou.mqtt_publish
    monkeypatch.setattr(ou, "mqtt_publish", lambda host, messages: publish(host, messages, port))
    ou.publish_schedule({**box.conf, "MQTT_HOST": "127.0.0.1"}, [], "2 packages waiting")
    thread.join(5)
    server.close()
    (kind, topic, config), (_, state_topic, state) = received
    assert kind == b"\x31"   # retained
    assert topic.startswith("homeassistant/sensor/")
    assert config["state_topic"] == state_topic == "snibbly/os_updates/state"
    assert config["default_entity_id"] == "sensor.snibbly_next_os_update"
    assert state["next_window"] == "2027-01-02T15:30:00+00:00"


def test_kernel_order_is_numeric():
    assert max(["7.0.0-9-generic", NEW], key=ou.version_key) == NEW


@pytest.mark.parametrize("clock, busy", [
    ("22:29", False), ("23:00", True), ("06:59", True), ("08:30", False)])
def test_busy_hours_cross_midnight(clock, busy):
    now = dt.datetime.combine(dt.date(2027, 1, 2), dt.time.fromisoformat(clock))
    assert real_in_busy_hours("22:30-07:00", now) is busy
