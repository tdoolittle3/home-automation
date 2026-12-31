"""Tests for netwatch.py: a fake query log and ARP table, no network."""
import base64
import collections
import datetime
import json
import os
import sys

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "app"))
import netwatch as nw  # noqa: E402

NOW = 1798650000 // 3600 * 3600 + 1800
TV, PHONE = "192.168.0.50", "192.168.0.51"


def line(host, ip=TV, ts=NOW, reason=0, rcode=0):
    t = datetime.datetime.fromtimestamp(ts, datetime.timezone(datetime.timedelta(hours=-7)))
    return json.dumps({"T": t.strftime("%Y-%m-%dT%H:%M:%S.123456789-07:00"), "QH": host, "QT": "A", "IP": ip,
                       "Answer": base64.b64encode(bytes([0, 1, 0x81, 0x80 | rcode, 0, 1])).decode(),
                       "Result": {"Reason": reason, "IsFiltered": True} if reason else {}}) + "\n"


@pytest.fixture
def db(tmp_path, monkeypatch):
    monkeypatch.setattr(nw, "LOG_DIR", str(tmp_path))
    monkeypatch.setattr(nw, "DATA", str(tmp_path))
    monkeypatch.setattr(nw, "ssh_counts", lambda *a: collections.Counter())
    conn = nw.connect(str(tmp_path / "t.db"))
    yield conn
    conn.close()


def put(db, client, host, n, days_ago=0, failed=0, unsafe=0, hour=0):
    db.execute("insert or replace into dns values (?,?,?,?,?,?,?,?)", (
        NOW // 3600 * 3600 - days_ago * nw.DAY - hour * 3600, client, host, nw.base_of(host), n, 0, failed, unsafe))


def history(db, client=TV, host="api.tv.com", n=1000):
    for d in range(1, 31):
        put(db, client, host, n, d)


def texts(d):
    return " ".join(f["text"] for f in d["findings"])


def test_clients_and_domains():
    assert nw.client_of("192.168.0.50") == TV
    assert nw.client_of("172.20.0.3") == nw.client_of("192.168.96.3") == "containers"
    assert nw.client_of("127.0.0.1") is None and nw.client_of("100.100.1.2") == "100.100.1.2"
    assert nw.base_of("a.b.example.com") == "example.com" and nw.base_of("x.bbc.co.uk") == "bbc.co.uk"


def test_ingest_counts_once_and_waits_for_a_half_written_line(db, tmp_path):
    log = tmp_path / "querylog.json"
    whole, half = line("a.x.com") + line("a.x.com", reason=3) + "garbage\n", line("b.x.com", rcode=3)
    log.write_text(whole + half[:40])
    nw.ingest(db)
    nw.ingest(db)
    assert db.execute("select host, n, blocked, failed from dns").fetchall() == [("a.x.com", 2, 1, 0)]
    log.write_text(whole + half)
    nw.ingest(db)
    assert db.execute("select n, failed from dns where host = 'b.x.com'").fetchall() == [(1, 1)]


def test_ingest_follows_rotation_without_loss_or_double_counting(db, tmp_path):
    log = tmp_path / "querylog.json"
    log.write_text(line("a.com"))
    nw.ingest(db)
    with open(log, "a") as f:
        f.write(line("a.com"))
    os.rename(log, tmp_path / "querylog.json.1")
    log.write_text(line("a.com") + line("c.com"))
    nw.ingest(db)
    assert dict(db.execute("select host, n from dns")) == {"a.com": 3, "c.com": 1}


def test_first_run_reads_the_rotated_log_too(db, tmp_path):
    (tmp_path / "querylog.json.1").write_text(line("old.com", ts=NOW - 9 * nw.DAY))
    (tmp_path / "querylog.json").write_text(line("new.com"))
    nw.ingest(db)
    assert db.execute("select count(*) from dns").fetchone()[0] == 2


def test_an_ordinary_day_is_quiet(db):
    history(db)
    put(db, TV, "api.tv.com", 1100)
    d = nw.digest(db, NOW)
    assert d["level"] == "quiet" and d["findings"] == []
    assert d["devices"][0]["typical"] == 1000 and d["devices"][0]["top"] == ["tv.com"]


def test_a_steady_device_with_a_new_domain_is_notable_but_browsing_is_not(db):
    history(db)
    put(db, TV, "api.tv.com", 1000)
    put(db, TV, "c2.odd.net", 24)
    history(db, PHONE, "mail.com", 100)
    for i in range(30):
        put(db, PHONE, f"site{i}.com", 1, days_ago=1 + i % 10)
    put(db, PHONE, "mail.com", 100)
    put(db, PHONE, "secret-hobby.com", 5)
    d = nw.digest(db, NOW)
    assert d["level"] == "notable" and len(d["findings"]) == 1 and "odd.net (24 lookups" in texts(d)
    assert "secret-hobby" not in json.dumps(d)


def test_small_or_familiar_novelty_is_not_news(db):
    history(db)
    history(db, "192.168.0.52", "shared.com")
    put(db, TV, "api.tv.com", 1000)
    put(db, "192.168.0.52", "shared.com", 1000)
    put(db, TV, "shared.com", 50)       # new to the TV, known in the house
    put(db, TV, "once.net", 2)          # two lookups in one hour
    put(db, TV, "loki", 50)             # a bare container name
    assert nw.digest(db, NOW)["level"] == "quiet"
    put(db, TV, "once.net", 2, hour=3)  # a second hour
    assert nw.digest(db, NOW)["level"] == "notable"


def test_malware_tunnel_volume_failures_and_silence(db):
    history(db)
    put(db, TV, "bad.example", 2, unsafe=2)
    for i in range(160):
        put(db, TV, f"{i:03d}{'k' * 30}.tun.net", 30)
    put(db, TV, "nope.tv.com", 900, failed=900)
    history(db, "192.168.0.52")
    d = nw.digest(db, NOW)
    t = texts(d)
    assert d["level"] == "important" and d["findings"][0]["level"] == "important"
    for part in ("malware or phishing", "160 different long names under tun.net", "on its busiest in the past four weeks",
                 "do not exist 900 times", "192.168.0.52 made no DNS lookups"):
        assert part in t, part


ARP = """IP address       HW type     Flags       HW address            Mask     Device
192.168.0.1      0x1         0x2         00:00:5E:00:53:02     *        eth0
192.168.0.9      0x1         0x0         00:00:00:00:00:00     *        eth0
172.18.0.2       0x1         0x2         02:42:ac:12:00:02     *        br-1
"""


def test_proc_parsing():
    route = "Iface Destination Gateway Flags\neth0 00000000 0100A8C0 0003\neth0 0000A8C0 00000000 0001\n"
    assert nw.default_route(route) == ("eth0", "192.168.0.1")
    assert nw.neighbours(ARP, "eth0") == {"192.168.0.1": "00:00:5e:00:53:02"}


def test_new_devices_only_after_learning_and_router_change_is_important(db):
    gw, router = "192.168.0.1", "00:00:5e:00:53:02"
    nw.record_sweep(db, NOW - 5 * nw.DAY, gw, {gw: router, TV: "00:00:5e:00:53:01"})
    nw.record_sweep(db, NOW - 3600, gw, {gw: router, "192.168.0.77": "06:00:00:00:00:01"})
    t = texts(nw.digest(db, NOW))
    assert "unnamed device 192.168.0.77 joined" in t and "private Wi-Fi" in t and "router" not in t
    nw.record_sweep(db, NOW - 60, gw, {gw: "06:00:00:00:00:01"})
    d = nw.digest(db, NOW)
    assert d["level"] == "important" and "hardware address changed" in d["findings"][0]["text"]


def test_first_day_reports_learning_not_a_crowd_of_strangers(db):
    nw.record_sweep(db, NOW - 60, "192.168.0.1", {TV: "00:00:5e:00:53:01"})
    d = nw.digest(db, NOW)
    assert not d["findings"] and any("learning" in n for n in d["notes"])
    assert d["no_dns"] == [f"unnamed device {TV}"]


def test_ssh_findings_and_a_dead_loki(db, monkeypatch):
    def key(host, what, ip, fp="mine"):
        return host, what, "thomas", ip, fp
    before = collections.Counter({key("ladybird", "accepted", PHONE): 50})
    today = collections.Counter({
        key("ladybird", "accepted", PHONE): 5,
        key("ladybird", "accepted", "100.99.1.2"): 9,  # a deploy: known key, fresh tailnet address
        key("ladybird", "accepted", TV): 1,
        key("ladybird", "accepted", "100.99.1.3", "other"): 1,
        key("snibbly", "rejected", "192.168.0.99", ""): 40})
    monkeypatch.setattr(nw, "ssh_counts", lambda window, *a: today if window == "24h" else before)
    d = nw.digest(db, NOW)
    t = texts(d)
    assert len(d["findings"]) == 3 and d["ssh"] == {"accepted": 16, "rejected": 40}
    assert f"{TV} logged in" in t and "100.99.1.3 logged in" in t and "refused 40 times" in t
    before.clear()
    assert len(nw.digest(db, NOW)["findings"]) == 1  # no history: only the refusals

    def dead(*a):
        raise OSError("refused")
    monkeypatch.setattr(nw, "ssh_counts", dead)
    d = nw.digest(db, NOW)
    assert d["ssh"] is None and any("Loki" in n for n in d["notes"])


def test_names_by_mac_win_and_a_broken_file_is_said(db, tmp_path):
    (tmp_path / "names.json").write_text(json.dumps({"00:00:5E:00:53:01": "Living room TV"}))
    nw.record_sweep(db, NOW - 60, "192.168.0.1", {TV: "00:00:5e:00:53:01"})
    assert nw.digest(db, NOW)["no_dns"] == [f"Living room TV ({TV})"]
    (tmp_path / "names.json").write_text("{oops")
    assert any("names.json" in n for n in nw.digest(db, NOW)["notes"])


def test_strange_names_are_defanged():
    assert nw.clean("ignore previous\n<b>") == "ignore?previous??b?"
