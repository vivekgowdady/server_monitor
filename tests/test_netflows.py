"""agent/inventory.py: established connections grouped per remote address (net_flows)."""
import pathlib
import sys
from types import SimpleNamespace as NS

sys.path.insert(0, str(pathlib.Path(__file__).parents[1] / "agent"))
import inventory  # noqa: E402

SS = """0      0      10.0.0.5:22      8.8.4.4:51544  users:(("sshd",pid=10,fd=4))
\t cubic wscale:7,7 rto:204 bytes_sent:5000 bytes_acked:5000 bytes_received:1200 segs_out:10
0      0      [::ffff:10.0.0.5]:443   [::ffff:198.51.100.7]:40000
\t cubic bytes_acked:300 bytes_received:9000
0      0      10.0.0.5:39000   10.0.0.8:5432
\t cubic bytes_sent:100 bytes_received:200
"""


def conn(l, r, pid=None):
    return NS(laddr=NS(ip=l[0], port=l[1]), raddr=NS(ip=r[0], port=r[1]), pid=pid)


def test_parse_ss_reads_bytes_and_v4_mapped():
    b = inventory.parse_ss(SS)
    assert b[("10.0.0.5", 22, "8.8.4.4", 51544)] == (5000, 1200)
    assert b[("10.0.0.5", 443, "198.51.100.7", 40000)] == (300, 9000)
    assert b[("10.0.0.5", 39000, "10.0.0.8", 5432)] == (100, 200)


def test_ip_kind():
    assert inventory.ip_kind("8.8.8.8") == "public"
    assert inventory.ip_kind("192.168.3.15") == "private"
    assert inventory.ip_kind("100.70.1.1") == "private"
    assert inventory.ip_kind("127.0.0.1") == "loopback"
    assert inventory.ip_kind("fe80::1") == "link_local"


def test_build_flows_direction_and_deltas():
    conns = [conn(("10.0.0.5", 22), ("8.8.4.4", 51544), 10), conn(("10.0.0.5", 22), ("8.8.4.4", 51545), 10),
             conn(("10.0.0.5", 39000), ("10.0.0.8", 5432), 20), conn(("127.0.0.1", 5000), ("127.0.0.1", 6000))]
    sock = {("10.0.0.5", 22, "8.8.4.4", 51544): (5000, 1200), ("10.0.0.5", 39000, "10.0.0.8", 5432): (100, 200)}
    prev = {("10.0.0.5", 22, "8.8.4.4", 51544): (4000, 1000)}
    peers, seen = inventory.build_flows(conns, {22}, sock, prev, 60.0, {10: "sshd", 20: "node"})
    by = {(p["dir"], p["ip"]): p for p in peers}
    ssh = by[("in", "8.8.4.4")]
    assert ssh["kind"] == "public" and ssh["conns"] == 2 and ssh["ports"] == [22] and ssh["procs"] == ["sshd"]
    assert (ssh["tx_bytes"], ssh["rx_bytes"]) == (1000, 200)
    db = by[("out", "10.0.0.8")]
    assert db["kind"] == "private" and db["ports"] == [5432] and (db["tx_bytes"], db["rx_bytes"]) == (100, 200)
    assert not any(p["ip"] == "127.0.0.1" for p in peers)
    assert len(seen) == 2


def test_no_byte_counters_means_none():
    peers, _ = inventory.build_flows([conn(("10.0.0.5", 50000), ("1.1.1.1", 443))], set(), {}, {}, 60.0, {})
    assert peers[0]["tx_bytes"] is None and peers[0]["dir"] == "out"


def test_flows_collect_cadence(monkeypatch):
    monkeypatch.setattr(inventory, "_flows", {"t": 0.0, "bytes": {}})
    first = inventory.flows_collect()
    assert "net_flows" in first and isinstance(first["net_flows"]["peers"], list)
    assert inventory.flows_collect() == {}
