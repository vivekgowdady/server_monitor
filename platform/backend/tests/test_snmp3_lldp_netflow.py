"""SNMP v3 (USM keys, auth, privacy, sessions), LLDP neighbours and links, the NetFlow collector."""
import dataclasses
import os
import random
import socket
import struct
import time
from datetime import datetime, timedelta, timezone

import pytest
from cryptography.fernet import Fernet

from app.models.check import EndpointCheck
from app.models.network import NetflowTalker, SnmpDevice
from app.services import netflow as nf
from app.services import nettools as nt
from app.services import notify, snmpmon
from app.services import snmpv3 as v3
from tests.conftest import HDR
from tests.test_auth import login
from tests.test_network_tools import FakeAgent, switch_mib

NOW = datetime(2026, 12, 5, 10, tzinfo=timezone.utc)


@pytest.fixture
def key(monkeypatch):
    monkeypatch.setenv("SETTINGS_ENCRYPTION_KEY", Fernet.generate_key().decode())


# ── USM keys and primitives: published test vectors ──

def test_rfc3414_a3_key_localisation():
    eid = bytes.fromhex("000000000000000000000002")
    ku = v3.password_to_key("md5", b"maplesyrup")
    assert ku.hex() == "9faf3283884e92834ebc9847d8edd963"
    assert v3.localize_key("md5", ku, eid).hex() == "526f5eed9fcce26f8964c2930787d82b"
    ku = v3.password_to_key("sha", b"maplesyrup")
    assert ku.hex() == "9fb5cc0381497b3793528939ff788d5d79145211"
    assert v3.localize_key("sha", ku, eid).hex() == "6695febc9288e36282235fc7151f128497b38f3f"
    assert v3.local_key("sha", "maplesyrup", eid).hex() == "6695febc9288e36282235fc7151f128497b38f3f"
    k256 = v3.local_key("sha256", "maplesyrup", eid)
    assert len(k256) == 32 and k256 != v3.local_key("sha256", "maplesyrup", eid[:-1] + b"\x03")


def test_hmac_truncation_vectors():
    data = b"what do ya want for nothing?"
    assert v3.mac("md5", b"Jefe", data).hex() == "750c783e6ab0b503eaa86e31"                           # RFC 2104, 96 bits
    assert v3.mac("sha", b"Jefe", data).hex() == "effcdf6ae5eb2fa2d27416d5"                           # RFC 2202, 96 bits
    assert v3.mac("sha256", b"Jefe", data).hex() == "5bdcc146bf60754e6a042426089575c75a003f089d273983"  # RFC 4231, 192 bits


def test_des_and_aes_ciphers_match_known_answers():
    # DES: key 0123456789abcdef, "Now is t" → 3fa40e8a984d4815 (FIPS 81). Pre-IV = privParameters so the IV is zero.
    priv = (7).to_bytes(4, "big") + (0x11223344).to_bytes(4, "big")
    ct, p = v3.des_encrypt(bytes.fromhex("0123456789abcdef") + priv, 7, 0x11223344, b"Now is t")
    assert p == priv and ct.hex() == "3fa40e8a984d4815"
    assert v3.des_decrypt(bytes.fromhex("0123456789abcdef") + priv, priv, ct) == b"Now is t"
    # AES-128-CFB: NIST SP 800-38A F.3.13 with IV = boots ‖ time ‖ salt
    k = bytes.fromhex("2b7e151628aed2a6abf7158809cf4f3c")
    ct, p = v3.aes_encrypt(k, 0x00010203, 0x04050607, 0x08090A0B0C0D0E0F, bytes.fromhex("6bc1bee22e409f96e93d7e117393172a"))
    assert ct.hex() == "3b3fd92eb72dad20333449f8e83cfb4a" and p.hex() == "08090a0b0c0d0e0f"
    assert v3.aes_decrypt(k, 0x00010203, 0x04050607, p, ct).hex() == "6bc1bee22e409f96e93d7e117393172a"
    with pytest.raises(nt.SnmpError):
        v3.des_decrypt(k, priv, b"123")                                     # not a whole number of blocks


def test_user_validation():
    assert v3.V3User("ro").level == "noAuthNoPriv"
    assert v3.V3User("ro", "sha", "authpass1").level == "authNoPriv"
    assert v3.V3User("ro", "sha256", "authpass1", "aes", "privpass1").level == "authPriv"
    for bad in (dict(username=""), dict(username="u", auth_proto="sha", auth_pass="short"),
                dict(username="u", priv_proto="aes", priv_pass="privpass1"), dict(username="u", auth_proto="sha1", auth_pass="x" * 8)):
        with pytest.raises(nt.SnmpError):
            v3.V3User(**bad)


# ── message round trips ──

EID = bytes.fromhex("80001f8880e9630000d61ff449")
LEVELS = [(None, None), ("md5", None), ("sha", None), ("sha256", None), ("md5", "des"), ("sha", "aes"), ("sha256", "des"), ("sha256", "aes")]


def _user(auth, priv, name="monitor"):
    return v3.V3User(name, auth or "none", "authpass-123" if auth else "", priv or "none", "privpass-456" if priv else "", "ctx1")


@pytest.mark.parametrize("auth,priv", LEVELS)
def test_message_round_trip(auth, priv):
    u = _user(auth, priv)
    pdu = nt.build_pdu(nt.GET, 4242, ["1.3.6.1.2.1.1.5.0"])
    scoped = v3.scoped_pdu(EID, u.context, pdu)
    raw = v3.encode_message(u, EID, 3, 123456, 4242, scoped, salt=0xDEADBEEF)
    m = v3.decode_message(raw)
    assert (m["msg_id"], m["engine_id"], m["boots"], m["time"], m["user"]) == (4242, EID, 3, 123456, b"monitor")
    assert m["flags"] == 4 | (1 if auth else 0) | (2 if priv else 0)
    assert len(m["auth"]) == (0 if not auth else 24 if auth == "sha256" else 12)
    if auth:
        assert m["auth"] != b"\0" * len(m["auth"])                          # the MAC was written in place
        off, n = m["auth_off"], len(m["auth"])
        assert v3.mac(auth, v3.local_key(auth, u.auth_pass, EID), raw[:off] + b"\0" * n + raw[off + n:]) == m["auth"]
    if priv:
        assert m["data_tag"] == nt.OCTETS and b"1.3.6" not in m["data"] and nt.enc_oid("1.3.6.1.2.1.1.5.0") not in raw
        assert len(m["priv"]) == 8
    got = v3.unprotect(u, m, raw)
    assert got == scoped
    ceid, cname, tag, body = v3.split_scoped(got)
    assert (ceid, cname, tag) == (EID, b"ctx1", nt.GET) and nt.pdu_fields(body)[2][0][0] == "1.3.6.1.2.1.1.5.0"
    if auth:                                                                 # one flipped bit anywhere fails the MAC
        bad = bytearray(raw)
        bad[-3] ^= 0x01
        with pytest.raises(nt.SnmpError, match="authentication"):
            v3.unprotect(u, v3.decode_message(bytes(bad)), bytes(bad))
        with pytest.raises(nt.SnmpError, match="authentication"):
            v3.unprotect(dataclasses.replace(u, auth_pass="other-pass-1"), m, raw)


def test_decoder_survives_garbage():
    rnd = random.Random(7)
    good = v3.encode_message(_user("sha", "aes"), EID, 1, 2, 3, v3.scoped_pdu(EID, "", nt.build_pdu(nt.GET, 3, ["1.3.6.1.2.1.1.5.0"])), 9)
    for _ in range(400):
        b = bytearray(good)
        for _ in range(rnd.randint(1, 4)):
            b[rnd.randrange(len(b))] = rnd.randrange(256)
        cut = bytes(b[:rnd.randint(0, len(b))]) if rnd.random() < 0.3 else bytes(b)
        try:
            m = v3.decode_message(cut)
            v3.split_scoped(v3.unprotect(_user("sha", "aes"), m, cut))
        except nt.SnmpError:
            pass


# ── a v3 agent speaking USM, in front of the v2c fake agent ──

def _report(rid, oid):
    vb = nt.tlv(nt.SEQ, nt.enc_oid(oid) + nt.tlv(nt.COUNTER32, b"\x01"))
    return nt.tlv(v3.REPORT, nt.enc_int(rid) + nt.enc_int(0) + nt.enc_int(0) + nt.tlv(nt.SEQ, vb))


class FakeV3Agent:
    def __init__(self, mib, users, boots=5, etime=1000):
        self.inner = FakeAgent(mib, community="v3")
        self.users = {u.username: u for u in users}
        self.boots, self.etime = boots, etime
        self.log = []

    def _send(self, user, mid, pdu, plain_report=False):
        u = None if plain_report else user
        if u is not None and plain_report is None:
            u = dataclasses.replace(u, priv_proto="none", priv_pass="")
        return v3.encode_message(u, EID, self.boots, self.etime, mid, v3.scoped_pdu(EID, "", pdu), salt=77, reportable=False)

    def __call__(self, raw):
        m = v3.decode_message(raw)
        if not m["engine_id"]:
            self.log.append("discovery")
            _, _, _, body = v3.split_scoped(v3.unprotect(None, m, raw))
            return self._send(None, m["msg_id"], _report(nt.pdu_fields(body)[0], v3.UNKNOWN_ENGINE), plain_report=True)
        u = self.users.get(m["user"].decode())
        if u is None:
            self.log.append("unknown user")
            return self._send(None, m["msg_id"], _report(0, v3.UNKNOWN_USER), plain_report=True)
        try:
            scoped = v3.unprotect(u, m, raw)
        except nt.SnmpError:
            self.log.append("bad digest")
            return self._send(None, m["msg_id"], _report(0, v3.WRONG_DIGEST), plain_report=True)
        if u.auth and (m["boots"] != self.boots or abs(m["time"] - self.etime) > 150):
            self.log.append("time")
            return self._send(u, m["msg_id"], _report(0, v3.NOT_IN_TIME), plain_report=None)   # authenticated, not encrypted
        assert m["flags"] & 3 == (1 if u.auth else 0) | (2 if u.priv else 0)
        ceid, cname, tag, body = v3.split_scoped(scoped)
        assert ceid == EID and cname == u.context.encode()
        self.log.append("ok")
        v2 = self.inner(nt.tlv(nt.SEQ, nt.enc_int(1) + nt.tlv(nt.OCTETS, b"v3") + nt.tlv(tag, body)))
        _, msg, _ = nt.read_tlv(v2, 0)
        _, _, p = nt.read_tlv(msg, 0)
        _, _, p = nt.read_tlv(msg, p)
        rtag, rbody, _ = nt.read_tlv(msg, p)
        return self._send(u, m["msg_id"], nt.tlv(rtag, rbody))


@pytest.mark.parametrize("auth,priv", LEVELS)
def test_v3_session_polls_a_device(auth, priv):
    u = _user(auth, priv)
    agent = FakeV3Agent(switch_mib(), [u])
    c = nt.Snmp("sw1", "", transport=agent, v3=u)
    d = nt.poll(c)
    assert d["sys_name"] == "core-sw1" and len(d["interfaces"]) == 3 and d["cpu_pct"] == 30.0
    assert agent.log[0] == "discovery" and agent.log.count("discovery") == 1 and "bad digest" not in agent.log


def test_v3_resyncs_clock_and_reports_errors():
    u = _user("sha", "aes")
    agent = FakeV3Agent(switch_mib(), [u], boots=0, etime=0)
    c = nt.Snmp("sw1", "", transport=agent, v3=u)
    agent.boots, agent.etime = 9, 50000                     # rebooted after discovery: the next request is out of the window
    c.usm.engine_id = EID
    assert c.get([nt.SYS["name"]]) == {nt.SYS["name"]: "core-sw1"}
    assert agent.log[-2:] == ["time", "ok"] and c.usm.boots == 9
    wrong = dataclasses.replace(u, auth_pass="not-the-pass")
    with pytest.raises(nt.SnmpError, match="Wrong auth passphrase"):
        nt.Snmp("sw1", "", transport=agent, v3=wrong, retries=0).get([nt.SYS["name"]])
    with pytest.raises(nt.SnmpError, match="Unknown SNMP v3 user"):
        nt.Snmp("sw1", "", transport=agent, v3=_user("sha", "aes", name="nobody"), retries=0).get([nt.SYS["name"]])
    with pytest.raises(nt.SnmpError, match="No SNMP reply"):
        nt.Snmp("sw1", "", transport=lambda p: (_ for _ in ()).throw(socket.timeout()), v3=u, retries=0).get([nt.SYS["name"]])

    def spoof(raw):                                         # an unauthenticated answer to an authenticated request
        m = v3.decode_message(raw)
        if not m["engine_id"]:
            return agent(raw)
        return v3.encode_message(None, EID, 9, 50000, m["msg_id"], v3.scoped_pdu(EID, "", nt.tlv(nt.RESPONSE, nt.enc_int(m["msg_id"])
                                 + nt.enc_int(0) + nt.enc_int(0) + nt.tlv(nt.SEQ, b""))), reportable=False)
    with pytest.raises(nt.SnmpError, match="Unauthenticated"):
        nt.Snmp("sw1", "", transport=spoof, v3=u, retries=0).get([nt.SYS["name"]])


# ── LLDP ──

LL = "1.0.8802.1.1.2.1.4.1.1"


def lldp_mib(name="core-sw1", peers=(("dist-sw2", "Gi0/24", 1, "10.0.0.3"), ("ap-lobby", "eth0", 2, None))):
    m = switch_mib()
    m["1.3.6.1.2.1.1.5.0"] = (nt.OCTETS, name)
    for i, (sysname, port, lport, ip) in enumerate(peers, 1):
        idx = f"0.{lport}.{i}"
        m.update({f"{LL}.4.{idx}": (nt.INT, 4), f"{LL}.5.{idx}": (nt.OCTETS, bytes([0, 0x1b, 0x54, 0, 0, i])),
                  f"{LL}.6.{idx}": (nt.INT, 5), f"{LL}.7.{idx}": (nt.OCTETS, port), f"{LL}.8.{idx}": (nt.OCTETS, f"{port} uplink"),
                  f"{LL}.9.{idx}": (nt.OCTETS, sysname), f"{LL}.10.{idx}": (nt.OCTETS, "long description")})
        if ip:
            m[f"1.0.8802.1.1.2.1.4.2.1.3.{idx}.1.4.{ip}"] = (nt.INT, 2)
        m[f"1.0.8802.1.1.2.1.3.7.1.4.{lport}"] = (nt.OCTETS, f"GigabitEthernet0/{lport}")
    m["1.0.8802.1.1.2.1.5.0"] = (nt.INT, 0)                                 # something after the LLDP tables
    return m


def test_lldp_walk_and_links():
    nb = nt.lldp(nt.Snmp("sw1", "public", transport=FakeAgent(lldp_mib())))
    assert [(n["local_port"], n["sys_name"], n["port_id"], n["mgmt_ip"]) for n in nb] == [
        ("GigabitEthernet0/1", "dist-sw2", "Gi0/24", "10.0.0.3"), ("GigabitEthernet0/2", "ap-lobby", "eth0", "")]
    assert nb[0]["chassis_id"] == "00:1b:54:00:00:01"
    assert nt.lldp(nt.Snmp("sw1", "public", transport=FakeAgent(switch_mib()))) == []
    assert nt._chassis(5, "01:0a:00:00:09") == "10.0.0.9"
    a = SnmpDevice(id=1, name="Core", host="10.0.0.2", sys_name="core-sw1", lldp_neighbors=nb)
    b = SnmpDevice(id=2, name="Dist", host="10.0.0.3", sys_name="dist-sw2.corp.local",
                   lldp_neighbors=[{"local_port": "Gi0/24", "sys_name": "core-sw1", "port_id": "Gi0/1", "mgmt_ip": ""}])
    links = snmpmon.lldp_links([a, b], {"ap-lobby": "dev:7"})
    assert {(x["a"], x["b"]) for x in links} == {("snmp:1", "snmp:2"), ("snmp:1", "dev:7")}     # the pair seen from both ends once


def test_lldp_polled_every_few_cycles(db_session, key):
    with db_session() as s:
        d = SnmpDevice(name="core", host="10.0.0.2", port=161, secret=notify.encrypt_config({"community": "public"}), group_name="",
                       device_type="switch", interval_secs=60, enabled=True, alerts_enabled=True, watch_ifaces=[], status="unknown",
                       sys_name="", sys_descr="", last_error="", created_at=NOW)
        s.add(d)
        s.flush()
        agent = FakeAgent(lldp_mib())
        fac = lambda dev: nt.Snmp(dev.host, "public", transport=agent)  # noqa: E731
        snmpmon.apply(s, d, snmpmon.collect(d, fac, NOW), NOW)
        assert len(d.lldp_neighbors) == 2 and d.lldp_at == NOW and "lldp" not in d.snapshot
        calls = agent.calls
        snmpmon.apply(s, d, snmpmon.collect(d, fac, NOW + timedelta(seconds=60)), NOW + timedelta(seconds=60))
        polls_only = agent.calls - calls
        calls = agent.calls
        snmpmon.apply(s, d, snmpmon.collect(d, fac, NOW + timedelta(seconds=300)), NOW + timedelta(seconds=300))
        assert agent.calls - calls > polls_only and d.lldp_at == NOW + timedelta(seconds=300)


# ── API: v3 settings, LLDP on the detail, topology links ──

def test_v3_device_api_and_lldp(client, db_session, key, monkeypatch):
    login(client, "admin", "Admin@123")
    body = {"name": "core", "host": "10.0.0.2", "version": "3", "username": "monitor", "auth_proto": "sha256", "auth_pass": "authpass-123",
            "priv_proto": "aes", "priv_pass": "privpass-456", "context": "", "device_type": "switch", "interval_secs": 300}
    assert client.post("/api/network/snmp", json={**body, "auth_pass": "short"}, headers=HDR).status_code == 422
    assert client.post("/api/network/snmp", json={**body, "auth_proto": "none"}, headers=HDR).status_code == 422   # priv needs auth
    assert client.post("/api/network/snmp", json={**body, "version": "1"}, headers=HDR).status_code == 422
    d = client.post("/api/network/snmp", json=body, headers=HDR).json()
    assert (d["version"], d["username"], d["auth_proto"], d["priv_proto"]) == ("3", "monitor", "sha256", "aes")
    assert "authpass" not in client.get("/api/network/snmp").text
    # blank passphrases keep the saved ones; a new priv protocol needs its passphrase again
    assert client.put(f"/api/network/snmp/{d['id']}", json={**body, "auth_pass": "", "priv_pass": ""}, headers=HDR).status_code == 200
    assert client.put(f"/api/network/snmp/{d['id']}", json={**body, "priv_proto": "des", "priv_pass": ""}, headers=HDR).status_code == 422
    with db_session() as s:
        dev = s.get(SnmpDevice, d["id"])
        u = snmpmon.client_for(dev).usm.user
        assert (u.username, u.auth_pass, u.priv_pass, u.priv_proto) == ("monitor", "authpass-123", "privpass-456", "aes")
    # switching back to v2c needs a community
    assert client.put(f"/api/network/snmp/{d['id']}", json={**body, "version": "2c"}, headers=HDR).status_code == 422

    agent = FakeV3Agent(lldp_mib(), [_user("sha256", "aes")])
    monkeypatch.setattr(snmpmon, "client_for", lambda dev: nt.Snmp(dev.host, "", transport=agent, v3=_user("sha256", "aes")))
    polled = client.post(f"/api/network/snmp/{d['id']}/poll", headers=HDR).json()
    assert polled["status"] == "ok" and polled["lldp_neighbors"] == 2
    d2 = client.post("/api/network/snmp", json={**body, "name": "dist", "host": "10.0.0.3", "version": "2c", "community": "c"}, headers=HDR).json()
    det = client.get(f"/api/network/snmp/{d['id']}?hours=1").json()
    assert [(n["sys_name"], n["known"]) for n in det["lldp"]] == [("dist-sw2", "dist"), ("ap-lobby", None)]   # matched by management IP
    assert client.get("/api/network/lldp").json() == [{"a_id": d["id"], "a_name": "core", "a_port": "GigabitEthernet0/1", "b_id": d2["id"],
                                                       "b_name": "dist", "b_port": "Gi0/24 uplink"}]
    monkeypatch.setattr(nt.Snmp, "_udp", lambda self, p: (_ for _ in ()).throw(socket.timeout()))
    r = client.post("/api/network/snmp/test", json={**body, "auth_pass": "", "priv_pass": "", "port": 1161}, headers=HDR).json()
    assert r["ok"] is False and "No SNMP reply" in r["error"]                 # saved passphrases used, then no answer

    with db_session() as s:                                                   # a ping-monitored AP is on the map: linked to core
        s.add(EndpointCheck(name="ap-lobby", kind="ping", target="10.0.0.40", category="device", device_type="access_point",
                            group_name="HQ", status="up", last_message="", consecutive_failures=0))
        s.commit()
    g = client.get("/api/topology").json()["graph"]
    ids = {n["id"]: n for n in g["nodes"]}
    lldp = {(e["source"], e["target"]) for e in g["edges"] if e["kind"] == "lldp"}
    assert ids[f"snmp:{d['id']}"]["name"] == "core" and f"snmp:{d2['id']}" in ids
    assert (f"snmp:{d['id']}", f"snmp:{d2['id']}") in lldp and any(a == f"snmp:{d['id']}" and ids[b]["name"] == "ap-lobby" for a, b in lldp)


# ── NetFlow ──

def v5_packet(flows, count=None, sampling=0):
    hdr = struct.pack("!HHIIIIBBH", 5, len(flows) if count is None else count, 1000, 1764930000, 0, 1, 0, 0, sampling)
    recs = b"".join(struct.pack("!4s4s4sHHIIIIHHBBBBHHBBH", socket.inet_aton(s), socket.inet_aton(d), b"\0" * 4, 1, 2, pk, by, 0, 0,
                                sp, dp, 0, 0, pr, 0, 0, 0, 24, 24, 0) for s, d, pr, sp, dp, by, pk in flows)
    return hdr + recs


def v9_packet(template=True, data=True, tid=300):
    fields = [(8, 4), (12, 4), (4, 1), (7, 2), (11, 2), (1, 4), (2, 4)]
    out = b""
    if template:
        t = struct.pack("!HH", tid, len(fields)) + b"".join(struct.pack("!HH", *f) for f in fields)
        out += struct.pack("!HH", 0, 4 + len(t)) + t
    if data:
        recs = b"".join(socket.inet_aton(s) + socket.inet_aton(d) + struct.pack("!BHHII", p, sp, dp, by, pk)
                        for s, d, p, sp, dp, by, pk in [("10.0.0.5", "8.8.8.8", 17, 53000, 53, 500, 5), ("10.0.0.6", "1.1.1.1", 6, 443, 51000, 9000, 9)])
        recs += b"\0\0\0"                                                       # padding to 32 bits
        out += struct.pack("!HH", tid, 4 + len(recs)) + recs
    return struct.pack("!HHIIII", 9, 2, 1000, 1764930000, 1, 42) + out


FLOWS = [("10.0.0.5", "8.8.8.8", 17, 53000, 53, 1200, 10), ("10.0.0.6", "142.250.1.1", 6, 51000, 443, 900000, 700),
         ("10.0.0.7", "10.0.0.9", 1, 0, 0x0800, 84, 1)]


def test_netflow_v5_parse_and_strictness():
    got = nf.parse_v5(v5_packet(FLOWS))
    assert got == [("10.0.0.5", "8.8.8.8", 17, 53000, 53, 1200, 10), ("10.0.0.6", "142.250.1.1", 6, 51000, 443, 900000, 700),
                   ("10.0.0.7", "10.0.0.9", 1, 0, 2048, 84, 1)]
    assert nf.parse_v5(v5_packet(FLOWS, sampling=(1 << 14) | 100))[0][5:] == (120000, 1000)
    assert nf.parse_v5(v5_packet(FLOWS)[:-1]) == []                          # truncated
    assert nf.parse_v5(v5_packet(FLOWS, count=31)) == [] and nf.parse_v5(v5_packet(FLOWS, count=0)) == []
    assert nf.parse_v5(v5_packet(FLOWS, count=60000)) == [] and nf.parse_v5(b"\x00\x05") == []


def test_netflow_v9_templates_and_strictness():
    p = nf.V9Parser()
    assert p.parse("10.0.0.1", v9_packet(template=False)) == []             # data before its template is dropped
    got = p.parse("10.0.0.1", v9_packet())
    assert got == [("10.0.0.5", "8.8.8.8", 17, 53000, 53, 500, 5), ("10.0.0.6", "1.1.1.1", 6, 443, 51000, 9000, 9)]
    assert len(p.parse("10.0.0.1", v9_packet(template=False))) == 2          # template remembered
    assert p.parse("10.0.0.2", v9_packet(template=False)) == []             # per exporter
    bad_len = bytearray(v9_packet())
    struct.pack_into("!H", bad_len, 22, 60000)                               # flowset longer than the packet
    assert p.parse("10.0.0.1", bytes(bad_len)) == []
    huge = struct.pack("!HHIIII", 9, 1, 0, 0, 0, 42) + struct.pack("!HH", 0, 12) + struct.pack("!HHHH", 301, 65000, 8, 4)
    assert p.parse("10.0.0.1", huge) == [] and ("10.0.0.1", 42, 301) not in p.templates
    for i in range(nf.MAX_TEMPLATES + 50):
        p._templates(f"x{i}", 1, struct.pack("!HHHH", 256, 1, 8, 4))
    assert len(p.templates) == nf.MAX_TEMPLATES


def test_netflow_fuzz_never_raises():
    rnd = random.Random(1)
    c = nf.NetflowCollector(None, port_=2055, allow="")
    seeds = [v5_packet(FLOWS), v9_packet(), v9_packet(template=False)]
    for i in range(3000):
        b = bytearray(rnd.choice(seeds))
        for _ in range(rnd.randint(0, 6)):
            b[rnd.randrange(len(b))] = rnd.randrange(256)
        if rnd.random() < 0.3:
            b = b[:rnd.randint(0, len(b))]
        if rnd.random() < 0.05:
            b = bytearray(os.urandom(rnd.randint(0, 200)))
        c.handle(bytes(b), f"10.0.0.{i % 3}", NOW)                           # must not raise


def test_netflow_aggregation_top_talkers_and_retention(db_session, client, key, monkeypatch):
    c = nf.NetflowCollector(db_session, port_=2055, allow="10.0.0.0/24")
    assert c.handle(v5_packet(FLOWS), "192.0.2.1", NOW) == 0                # not on the allow list
    assert c.handle(v5_packet(FLOWS), "10.0.0.1", NOW + timedelta(seconds=5)) == 3
    assert c.handle(v5_packet(FLOWS), "10.0.0.1", NOW + timedelta(seconds=30)) == 3
    many = [(f"10.1.{i // 250}.{i % 250}", "10.9.9.9", 6, 40000, 22, 100 + i, 1) for i in range(150)]
    for i in range(0, 150, 30):
        c.handle(v5_packet(many[i:i + 30]), "10.0.0.1", NOW + timedelta(seconds=40))
    assert c.flush(now=NOW + timedelta(seconds=50)) == 0                     # the minute isn't over yet
    with db_session() as s:                                                  # a row past retention, purged on flush
        s.add(NetflowTalker(ts=NOW - timedelta(days=8), exporter="10.0.0.1", src="a", dst="b", proto=6, port=1, bytes=1, packets=1, flows=1))
        s.commit()
    c.last_purge = 0
    assert c.flush(now=NOW + timedelta(seconds=65)) == nf.TOP_N + 1
    with db_session() as s:
        rows = s.query(NetflowTalker).all()
        assert all(r.ts.replace(tzinfo=None) == NOW.replace(tzinfo=None) for r in rows) and len(rows) == nf.TOP_N + 1
        https = next(r for r in rows if r.dst == "142.250.1.1")
        assert (https.port, https.bytes, https.packets, https.flows) == (443, 1_800_000, 1400, 2)
        other = next(r for r in rows if r.src == "other")
        assert other.flows == 150 - (nf.TOP_N - 3) and next(r for r in rows if r.proto == 1).port == 0
        top = nf.top_talkers(s, "10.0.0.1", 15, now=NOW + timedelta(minutes=2))
    assert top["talkers"][0]["dst"] == "142.250.1.1" and top["talkers"][0]["proto_name"] == "TCP" and len(top["talkers"]) == 25
    assert top["total_bytes"] == sum(r.bytes for r in rows)

    login(client, "admin", "Admin@123")
    monkeypatch.setenv("PLATFORM_NETFLOW", "1")
    with db_session() as s:
        s.add(NetflowTalker(ts=datetime.now(timezone.utc), exporter="10.0.0.8", src="10.0.0.5", dst="1.1.1.1", proto=17, port=53,
                            bytes=10, packets=1, flows=1))
        s.commit()
    st = client.get("/api/network/netflow").json()
    assert st["enabled"] and st["port"] == 2055 and any(e["exporter"] == "10.0.0.8" and e["bytes_24h"] == 10 for e in st["exporters"])
    assert client.get("/api/network/netflow/top?exporter=10.0.0.8&minutes=15").json()["talkers"][0]["dst"] == "1.1.1.1"
    assert client.get("/api/network/netflow/top?exporter=10.0.0.8&minutes=7").status_code == 422


def test_netflow_listener_start_stop(db_session):
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as probe:
        probe.bind(("127.0.0.1", 0))
        free = probe.getsockname()[1]
    c = nf.NetflowCollector(db_session, port_=free, host="127.0.0.1", allow="")
    assert c.start()
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as tx:
            tx.sendto(v5_packet(FLOWS), ("127.0.0.1", free))
            tx.sendto(b"junk", ("127.0.0.1", free))
        deadline = time.monotonic() + 5
        while c.packets < 1 and time.monotonic() < deadline:
            time.sleep(0.05)
        assert c.packets == 1 and nf.NetflowCollector(db_session, port_=free, host="127.0.0.1").start() is False   # port taken
    finally:
        c.stop()
    with db_session() as s:
        assert s.query(NetflowTalker).count() == 3
