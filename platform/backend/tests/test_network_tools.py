"""SNMP v2c client (codec, walk, poll, rates), polling, incidents, traceroute, discovery and the API."""
import socket
import subprocess
from datetime import datetime, timedelta, timezone

import pytest
from cryptography.fernet import Fernet

from app.models.check import EndpointCheck
from app.models.network import SnmpDevice, SnmpSample
from app.services import incident_engine as eng
from app.services import nettools as nt
from app.services import notify, snmpmon
from tests.conftest import HDR
from tests.test_auth import login
from tests.test_secscan import FakeCur

NOW = datetime(2026, 12, 4, 10, tzinfo=timezone.utc)


@pytest.fixture
def key(monkeypatch):
    monkeypatch.setenv("SETTINGS_ENCRYPTION_KEY", Fernet.generate_key().decode())


# ── codec ──

def test_request_bytes_match_the_wire_format():
    # snmpget -v2c -c public host sysDescr.0, request-id 1, as captured on the wire
    want = bytes.fromhex("302602010104067075626c6963a019020101020100020100300e300c06082b060102010101000500")
    assert nt.build_request("public", nt.GET, 1, ["1.3.6.1.2.1.1.1.0"]) == want


def test_oid_and_length_round_trip():
    for oid in ("1.3.6.1.2.1.1.1.0", "1.3.6.1.4.1.9.9.109.1.1.1.1.7.1", "1.3.6.1.4.1.2147483647.128.16383.16384"):
        tag, raw, _ = nt.read_tlv(nt.enc_oid(oid), 0)
        assert tag == nt.OID and nt.dec_oid(raw) == oid
    big = nt.tlv(nt.OCTETS, b"x" * 300)
    assert big[:4] == bytes([0x04, 0x82, 0x01, 0x2C]) and nt.read_tlv(big, 0)[1] == b"x" * 300
    for v in (0, 1, 127, 128, 255, 256, -1, 2**31 - 1):
        assert nt._value(nt.INT, nt.read_tlv(nt.enc_int(v), 0)[1]) == v
    with pytest.raises(nt.SnmpError):
        nt.read_tlv(b"\x30\x05\x02", 0)


# ── a fake agent speaking the same protocol ──

def _key(oid):
    return tuple(int(x) for x in oid.split("."))


class FakeAgent:
    """Answers GET / GETBULK from a dict MIB, the way a real agent does."""

    def __init__(self, mib: dict[str, tuple[int, object]], community="public", error=0):
        self.mib, self.community, self.error, self.calls = mib, community, error, 0
        self.order = sorted(mib, key=_key)

    def _enc(self, tag, v):
        if tag in (nt.COUNTER32, nt.GAUGE32, nt.TICKS, nt.COUNTER64):
            n = max(1, (v.bit_length() + 8) // 8)
            return nt.tlv(tag, v.to_bytes(n, "big"))
        if tag == nt.INT:
            return nt.enc_int(v)
        return nt.tlv(tag, v.encode() if isinstance(v, str) else v)

    def __call__(self, packet: bytes) -> bytes:
        self.calls += 1
        _, msg, _ = nt.read_tlv(packet, 0)
        _, _, p = nt.read_tlv(msg, 0)
        _, com, p = nt.read_tlv(msg, p)
        if com.decode() != self.community:
            raise socket.timeout()                                  # wrong community: agents stay silent
        ptag, pdu, _ = nt.read_tlv(msg, p)
        _, rid, q = nt.read_tlv(pdu, 0)
        _, _, q = nt.read_tlv(pdu, q)
        _, reps, q = nt.read_tlv(pdu, q)
        _, binds, _ = nt.read_tlv(pdu, q)
        oids, r = [], 0
        while r < len(binds):
            _, vb, r = nt.read_tlv(binds, r)
            oids.append(nt.dec_oid(nt.read_tlv(vb, 0)[1]))
        out = []
        for oid in oids:
            if ptag == nt.GET:
                tag, v = self.mib.get(oid, (nt.NO_SUCH_OBJECT, b""))
                out.append((oid, tag, v))
            else:
                after = [o for o in self.order if _key(o) > _key(oid)][:int.from_bytes(reps, "big")]
                out += [(o, *self.mib[o]) for o in after] or [(oid, nt.END_OF_MIB, b"")]
        vbs = b"".join(nt.tlv(nt.SEQ, nt.enc_oid(o) + self._enc(t, v)) for o, t, v in out)
        resp = nt.tlv(nt.RESPONSE, nt.tlv(nt.INT, rid) + nt.enc_int(self.error) + nt.enc_int(0) + nt.tlv(nt.SEQ, vbs))
        return nt.tlv(nt.SEQ, nt.enc_int(1) + nt.tlv(nt.OCTETS, com) + resp)


def switch_mib(in1=1000, out1=2000, n_extra=0, oper2=1):
    m = {"1.3.6.1.2.1.1.1.0": (nt.OCTETS, "Cisco IOS Software, C2960 switch"), "1.3.6.1.2.1.1.3.0": (nt.TICKS, 8640000),
         "1.3.6.1.2.1.1.5.0": (nt.OCTETS, "core-sw1"), "1.3.6.1.2.1.1.6.0": (nt.OCTETS, "Server room"),
         "1.3.6.1.2.1.25.3.3.1.2.1": (nt.INT, 20), "1.3.6.1.2.1.25.3.3.1.2.2": (nt.INT, 40),
         "1.3.6.1.2.1.31.2.1.0": (nt.INT, 0)}                                     # something after ifXTable
    ifs = {1: ("Gi0/1", 1, 1, 1_000_000_000, in1, out1), 2: ("Gi0/2", oper2, 1, 100_000_000, 5, 6), 3: ("Vlan1", 2, 2, 0, 0, 0)}
    for i in range(4, 4 + n_extra):
        ifs[i] = (f"Fa0/{i}", 2, 1, 100_000_000, 0, 0)
    for idx, (name, oper, admin, speed, i_o, o_o) in ifs.items():
        b = "1.3.6.1.2.1.2.2.1"
        m.update({f"{b}.2.{idx}": (nt.OCTETS, name), f"{b}.5.{idx}": (nt.GAUGE32, speed), f"{b}.7.{idx}": (nt.INT, admin),
                  f"{b}.8.{idx}": (nt.INT, oper), f"{b}.10.{idx}": (nt.COUNTER32, i_o % 2**32), f"{b}.14.{idx}": (nt.COUNTER32, 3),
                  f"{b}.16.{idx}": (nt.COUNTER32, o_o % 2**32), f"{b}.20.{idx}": (nt.COUNTER32, 0)})
    x = "1.3.6.1.2.1.31.1.1.1"
    m.update({f"{x}.1.1": (nt.OCTETS, "Gi0/1"), f"{x}.6.1": (nt.COUNTER64, in1), f"{x}.10.1": (nt.COUNTER64, out1),
              f"{x}.15.1": (nt.GAUGE32, 1000), f"{x}.18.1": (nt.OCTETS, "uplink to firewall")})
    return m


def test_poll_walk_and_rates():
    agent = FakeAgent(switch_mib(n_extra=60))
    c = nt.Snmp("sw1", "public", transport=agent)
    walked = c.walk(nt.IF)
    assert len(walked) == 63 * 8 and agent.calls > 10                          # many GETBULK pages, stops at the subtree end
    d = nt.poll(c)
    assert d["sys_name"] == "core-sw1" and d["uptime_secs"] == 86400 and d["cpu_pct"] == 30.0 and d["location"] == "Server room"
    g1 = d["interfaces"][0]
    assert (g1["name"], g1["alias"], g1["oper"], g1["admin"], g1["speed_mbps"], g1["bits64"]) == ("Gi0/1", "uplink to firewall", "up", "up", 1000, True)
    g2 = d["interfaces"][1]
    assert g2["name"] == "Gi0/2" and g2["speed_mbps"] == 100 and not g2["bits64"] and d["interfaces"][2]["admin"] == "down"
    # 60 s later: 7.5 GB in on the 1 Gbit uplink = 1 Gbit/s; the 32-bit counter on Gi0/2 wrapped
    later = nt.poll(nt.Snmp("sw1", "public", transport=FakeAgent(switch_mib(in1=1000 + 7_500_000_000, out1=2000 + 750_000_000, n_extra=60))))
    prev = {"interfaces": [dict(d["interfaces"][0]), dict(d["interfaces"][1], in_oct=2**32 - 100)]}
    nt.rates(later, prev, 60)
    assert later["interfaces"][0]["in_bps"] == 1_000_000_000 and later["interfaces"][0]["out_bps"] == 100_000_000
    assert later["interfaces"][0]["util_pct"] == 100.0
    assert later["interfaces"][1]["in_bps"] == round(105 * 8 / 60)                # wrapped: (2^32 - (2^32-100)) + 5
    assert later["interfaces"][2]["in_bps"] is None                               # no previous reading


def test_snmp_errors():
    with pytest.raises(nt.SnmpError, match="No SNMP reply"):
        nt.Snmp("sw1", "wrong", transport=FakeAgent(switch_mib())).get([nt.SYS["name"]])
    with pytest.raises(nt.SnmpError, match="Device error"):
        nt.Snmp("sw1", "public", transport=FakeAgent(switch_mib(), error=5)).get([nt.SYS["name"]])
    assert nt.Snmp("sw1", "public", transport=FakeAgent(switch_mib())).get(["1.3.6.1.2.1.1.99.0"]) == {}


# ── polling, incidents ──

def test_apply_and_incident_conditions(db_session, key):
    with db_session() as s:
        d = SnmpDevice(name="core", host="10.0.0.2", port=161, secret=notify.encrypt_config({"community": "public"}), group_name="",
                       device_type="switch", interval_secs=60, enabled=True, alerts_enabled=True, watch_ifaces=[1, 2], status="unknown",
                       sys_name="", sys_descr="", last_error="", created_at=NOW)
        s.add(d)
        s.flush()
        assert snmpmon.due(s, NOW) == [d]
        agent = FakeAgent(switch_mib())
        snmpmon.apply(s, d, snmpmon.collect(d, lambda dev: nt.Snmp(dev.host, snmpmon.community(dev), transport=agent)), NOW)
        assert d.status == "ok" and d.sys_name == "core-sw1" and snmpmon.due(s, NOW + timedelta(seconds=30)) == []
        agent2 = FakeAgent(switch_mib(in1=1000 + 7_000_000_000, oper2=2))
        snmpmon.apply(s, d, snmpmon.collect(d, lambda dev: nt.Snmp(dev.host, "public", transport=agent2)), NOW + timedelta(seconds=60))
        snmpmon.apply(s, d, snmpmon.collect(d, lambda dev: nt.Snmp(dev.host, "wrong", transport=agent2, retries=0)), NOW + timedelta(seconds=120))
        s.commit()
        samples = s.query(SnmpSample).order_by(SnmpSample.ts).all()
        assert [x.up for x in samples] == [True, True, False] and samples[1].ifaces["1"][0] == round(7e9 * 8 / 60)
        assert d.status == "down" and "No SNMP reply" in d.last_error

    class R:
        def __init__(self, t):
            self.threshold = t
    rules = {"snmp_down": R(None), "net_if_down": R(None), "net_if_util": R(90.0)}
    row = {"id": 1, "name": "core", "host": "10.0.0.2", "enabled": True, "alerts_enabled": True, "interval_secs": 60,
           "status": "ok", "last_error": "", "last_poll_at": datetime.now(timezone.utc), "watch_ifaces": [1, 2],
           "snapshot": {"interfaces": [{"index": 1, "name": "Gi0/1", "alias": "uplink", "oper": "up", "admin": "up", "util_pct": 93.4, "speed_mbps": 1000},
                                       {"index": 2, "name": "Gi0/2", "alias": "", "oper": "down", "admin": "up", "util_pct": None},
                                       {"index": 3, "name": "Fa0/3", "alias": "", "oper": "down", "admin": "up", "util_pct": None}]}}
    c = {x.key: x for x in eng._collect_network(FakeCur({"snmp_devices": [row]}), rules, set())}
    assert c["snmp:1:down"].active is False and c["snmp:1:if1:util"].active and "uplink" in c["snmp:1:if1:util"].title
    assert c["snmp:1:if2:down"].active and "snmp:1:if3:down" not in c                      # only watched interfaces
    assert all(x.source == "network" for x in c.values())
    stale = dict(row, last_poll_at=datetime.now(timezone.utc) - timedelta(hours=1), status="down")
    c = {x.key: x for x in eng._collect_network(FakeCur({"snmp_devices": [stale]}), rules, set())}
    assert c["snmp:1:down"].active is None and c["snmp:1:if2:down"].active is None


# ── traceroute, discovery ──

LINUX_TR = """traceroute to 8.8.8.8 (8.8.8.8), 30 hops max, 60 byte packets
 1  192.168.1.1  0.512 ms
 2  *
 3  100.64.0.1  8.204 ms
 4  8.8.8.8  12.9 ms
"""
WIN_TR = """
Tracing route to 8.8.8.8 over a maximum of 30 hops

  1    <1 ms    <1 ms    <1 ms  192.168.1.1
  2     *        *        *     Request timed out.
  3     9 ms     8 ms     8 ms  100.64.0.1
  4    13 ms    12 ms    12 ms  8.8.8.8

Trace complete.
"""


def test_traceroute_parsing_and_validation():
    for out in (LINUX_TR, WIN_TR):
        hops = nt.parse_traceroute(out)
        assert [h["hop"] for h in hops] == [1, 2, 3, 4] and hops[1]["lost"] and hops[1]["ip"] is None
        assert hops[0]["ip"] == "192.168.1.1" and hops[3]["ip"] == "8.8.8.8" and hops[2]["ms"] in (8.2, 8.3)
    seen = []
    fake = lambda cmd, **kw: seen.append(cmd) or subprocess.CompletedProcess(cmd, 0, WIN_TR, "")  # noqa: E731
    r = nt.traceroute("8.8.8.8", 12, runner=fake)
    assert r["reached"] and len(r["hops"]) == 4 and "12" in seen[0] and seen[0][-1] == "8.8.8.8"
    with pytest.raises(ValueError):
        nt.traceroute("-a 8.8.8.8", runner=fake)


def test_discovery_ranges_and_results(monkeypatch):
    monkeypatch.setattr(nt.socket, "gethostbyaddr", lambda ip: ("printer.local", [], [ip]) if ip == "10.1.1.20" else (_ for _ in ()).throw(OSError()))
    with pytest.raises(ValueError, match="private"):
        nt.check_range("8.8.8.0/24")
    with pytest.raises(ValueError, match="256"):
        nt.check_range("10.0.0.0/23")
    assert nt.check_range("192.168.1.0/30") == ["192.168.1.1", "192.168.1.2"]
    with pytest.raises(ValueError):
        nt.check_range("not a range")
    alive = {"10.1.1.1": 1.0, "10.1.1.7": 3.5, "10.1.1.20": 0.4}
    ports = {"10.1.1.1": [80, 443], "10.1.1.7": [554, 80, 37777], "10.1.1.20": [22]}
    agent = FakeAgent(switch_mib())
    found = nt.discover("10.1.1.0/24", community="public", pinger=alive.get, porter=lambda ip: ports[ip],
                        snmp_factory=lambda ip: nt.Snmp(ip, "public", transport=agent if ip == "10.1.1.1" else FakeAgent({}, community="x"), retries=0))
    assert [f["ip"] for f in found] == ["10.1.1.1", "10.1.1.7", "10.1.1.20"]
    assert found[0]["sys_name"] == "core-sw1" and found[0]["type"] == "switch"
    assert nt.guess_type([22, 80], "", "192.168.1.1") == "router" and nt.guess_type([22, 80], "", "192.168.1.5") == "server"
    assert found[1]["type"] == "nvr" and found[2]["type"] == "server" and found[2]["hostname"] == "printer.local" and found[1]["ports"][0]["service"] in ("RTSP", "HTTP", "Dahua DVR")


# ── API ──

def test_network_api(client, db_session, key, monkeypatch):
    login(client, "admin", "Admin@123")
    body = {"name": "core", "host": "10.0.0.2", "community": "", "device_type": "switch", "interval_secs": 300, "watch_ifaces": [1]}
    assert client.post("/api/network/snmp", json=body, headers=HDR).status_code == 422                 # community needed
    assert client.post("/api/network/snmp", json={**body, "host": "a b", "community": "c"}, headers=HDR).status_code == 422
    assert client.post("/api/network/snmp", json={**body, "interval_secs": 7, "community": "c"}, headers=HDR).status_code == 422
    d = client.post("/api/network/snmp", json={**body, "community": "s3cret-com"}, headers=HDR).json()
    assert d["status"] == "unknown" and d["watched"] == [1]
    assert "s3cret-com" not in client.get("/api/network/snmp").text
    assert client.put(f"/api/network/snmp/{d['id']}", json={**body, "name": "core-1"}, headers=HDR).status_code == 200    # blank keeps it
    with db_session() as s:
        assert snmpmon.community(s.get(SnmpDevice, d["id"])) == "s3cret-com"
    agent = FakeAgent(switch_mib(), community="s3cret-com")
    monkeypatch.setattr(snmpmon, "client_for", lambda dev: nt.Snmp(dev.host, snmpmon.community(dev), transport=agent))
    polled = client.post(f"/api/network/snmp/{d['id']}/poll", headers=HDR).json()
    assert polled["status"] == "ok" and polled["sys_name"] == "core-sw1" and polled["interfaces"] == 3 and polled["if_up"] == 2
    det = client.get(f"/api/network/snmp/{d['id']}?hours=1").json()
    assert det["ifaces"][0]["alias"] == "uplink to firewall" and "in_oct" not in det["ifaces"][0] and len(det["samples"]) == 1

    assert client.post("/api/network/discover", json={"cidr": "1.1.1.0/24"}, headers=HDR).status_code == 422
    monkeypatch.setattr(nt, "discover", lambda cidr, community="": [
        {"ip": "10.0.0.2", "latency_ms": 1.0, "hostname": "", "ports": [], "sys_name": "", "sys_descr": "", "type": "switch"},
        {"ip": "10.0.0.9", "latency_ms": 1.0, "hostname": "", "ports": [], "sys_name": "", "sys_descr": "", "type": "printer"}])
    found = client.post("/api/network/discover", json={"cidr": "10.0.0.0/24"}, headers=HDR).json()["found"]
    assert found[0]["snmp"] and not found[1]["snmp"]
    r = client.post("/api/network/discover/add", json={"devices": [{"ip": "10.0.0.9", "name": "Printer 2F", "device_type": "printer"},
                                                                   {"ip": "x;y", "name": "bad", "device_type": "other"}]}, headers=HDR).json()
    assert r == {"added": ["Printer 2F"], "skipped": ["bad"]}
    with db_session() as s:
        chk = s.query(EndpointCheck).filter_by(name="Printer 2F").one()
        assert (chk.kind, chk.category, chk.target) == ("ping", "device", "10.0.0.9")
    assert client.post("/api/network/discover", json={"cidr": "10.0.0.0/24"}, headers=HDR).json()["found"][1]["monitored"]

    monkeypatch.setattr(nt, "traceroute", lambda host, hops=30: {"host": host, "address": host, "hops": [], "reached": False})
    client.post("/api/auth/logout", headers=HDR)
    login(client, "viewer", "Viewer@123")
    assert client.get("/api/network/snmp").status_code == 200
    assert client.post("/api/network/snmp", json={**body, "name": "x", "community": "c"}, headers=HDR).status_code == 403
    assert client.post("/api/network/discover", json={"cidr": "10.0.0.0/24"}, headers=HDR).status_code == 403
    assert client.post("/api/network/traceroute", json={"host": "10.0.0.2"}, headers=HDR).json()["host"] == "10.0.0.2"
    monkeypatch.setenv("PLATFORM_NETTOOLS", "0")
    assert client.post("/api/network/traceroute", json={"host": "10.0.0.2"}, headers=HDR).status_code == 403
