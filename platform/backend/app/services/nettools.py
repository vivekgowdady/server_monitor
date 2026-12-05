"""
Network extras, run from the platform server:

  SNMP       a small built-in client (GET / GETBULK walk, BER encoding), v2c or v3 (USM, see
             snmpv3.py), enough to read system info, the interface tables, CPU load and LLDP
             neighbours from routers, switches, firewalls, UPSes and printers. Read-only: it never sends SET.
  traceroute the system traceroute / tracert, parsed into hops
  discovery  ping sweep of a private range (at most a /24), common TCP ports,
             reverse DNS and, with a community string, the SNMP system name

Discovery refuses public address ranges: it is for your own networks.
"""
import ipaddress
import os
import random
import re
import socket
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor

from app.services.checks import valid_ping_host

# ── BER / SNMP v2c ───────────────────────────────────────────────────────────

INT, OCTETS, NULL, OID, SEQ = 0x02, 0x04, 0x05, 0x06, 0x30
GET, GETNEXT, RESPONSE, GETBULK = 0xA0, 0xA1, 0xA2, 0xA5
IPADDR, COUNTER32, GAUGE32, TICKS, OPAQUE, COUNTER64 = 0x40, 0x41, 0x42, 0x43, 0x44, 0x46
NO_SUCH_OBJECT, NO_SUCH_INSTANCE, END_OF_MIB = 0x80, 0x81, 0x82
MAX_ROWS = 4000


class SnmpError(Exception):
    pass


def _len(n: int) -> bytes:
    if n < 0x80:
        return bytes([n])
    b = n.to_bytes((n.bit_length() + 7) // 8, "big")
    return bytes([0x80 | len(b)]) + b


def tlv(tag: int, payload: bytes) -> bytes:
    return bytes([tag]) + _len(len(payload)) + payload


def enc_int(v: int, tag: int = INT) -> bytes:
    n = max(1, (v.bit_length() + 8) // 8)
    return tlv(tag, v.to_bytes(n, "big", signed=True))


def enc_oid(oid: str) -> bytes:
    parts = [int(x) for x in oid.strip(".").split(".")]
    if len(parts) < 2:
        raise SnmpError(f"Bad OID {oid}")
    out = bytearray([parts[0] * 40 + parts[1]])
    for p in parts[2:]:
        chunk = [p & 0x7F]
        p >>= 7
        while p:
            chunk.append(0x80 | (p & 0x7F))
            p >>= 7
        out += bytes(reversed(chunk))
    return tlv(OID, bytes(out))


def dec_oid(b: bytes) -> str:
    if not b:
        return ""
    parts, v = [b[0] // 40, b[0] % 40], 0
    for x in b[1:]:
        v = (v << 7) | (x & 0x7F)
        if not x & 0x80:
            parts.append(v)
            v = 0
    return ".".join(map(str, parts))


def read_tlv(data: bytes, pos: int) -> tuple[int, bytes, int]:
    if pos + 2 > len(data):
        raise SnmpError("Truncated SNMP reply")
    tag, n = data[pos], data[pos + 1]
    pos += 2
    if n & 0x80:
        k = n & 0x7F
        if k == 0 or k > 4 or pos + k > len(data):
            raise SnmpError("Bad length in SNMP reply")
        n = int.from_bytes(data[pos:pos + k], "big")
        pos += k
    if pos + n > len(data):
        raise SnmpError("Truncated SNMP reply")
    return tag, data[pos:pos + n], pos + n


def _value(tag: int, raw: bytes):
    if tag == INT:
        return int.from_bytes(raw, "big", signed=True)
    if tag in (COUNTER32, GAUGE32, TICKS, COUNTER64):
        return int.from_bytes(raw, "big", signed=False)
    if tag == OCTETS:
        try:
            s = raw.decode("utf-8")
            return s if s.isprintable() or not s else raw.hex(":")
        except UnicodeDecodeError:
            return raw.hex(":")
    if tag == IPADDR and len(raw) == 4:
        return ".".join(map(str, raw))
    if tag == OID:
        return dec_oid(raw)
    if tag in (NULL, NO_SUCH_OBJECT, NO_SUCH_INSTANCE, END_OF_MIB):
        return None
    return raw.hex()


def build_pdu(pdu_tag: int, req_id: int, oids: list[str], a: int = 0, b: int = 0) -> bytes:
    binds = b"".join(tlv(SEQ, enc_oid(o) + tlv(NULL, b"")) for o in oids)
    return tlv(pdu_tag, enc_int(req_id) + enc_int(a) + enc_int(b) + tlv(SEQ, binds))


def build_request(community: str, pdu_tag: int, req_id: int, oids: list[str], a: int = 0, b: int = 0) -> bytes:
    return tlv(SEQ, enc_int(1) + tlv(OCTETS, community.encode()) + build_pdu(pdu_tag, req_id, oids, a, b))


def pdu_fields(pdu: bytes) -> tuple[int, int, list[tuple[str, int, object]]]:
    """(request-id, error-status, [(oid, tag, value)]) of a PDU's contents."""
    _, rid, p = read_tlv(pdu, 0)
    _, es, p = read_tlv(pdu, p)
    _, _ei, p = read_tlv(pdu, p)
    _, binds, _ = read_tlv(pdu, p)
    out, q = [], 0
    while q < len(binds):
        _, vb, q = read_tlv(binds, q)
        _, oid_raw, r = read_tlv(vb, 0)
        vtag, vraw, _ = read_tlv(vb, r)
        out.append((dec_oid(oid_raw), vtag, _value(vtag, vraw)))
    return int.from_bytes(rid, "big", signed=True), int.from_bytes(es, "big"), out


def parse_pdu(tag: int, pdu: bytes, req_id: int) -> list[tuple[str, int, object]]:
    if tag != RESPONSE:
        raise SnmpError("Unexpected SNMP reply type")
    rid, status, out = pdu_fields(pdu)
    if rid != req_id:
        raise SnmpError("Reply to another request")
    if status:
        raise SnmpError({1: "Reply too big", 2: "No such name", 5: "Device error"}.get(status, f"SNMP error {status}"))
    return out


def parse_response(data: bytes, req_id: int) -> list[tuple[str, int, object]]:
    """[(oid, tag, value)]; raises SnmpError on a protocol error."""
    tag, msg, _ = read_tlv(data, 0)
    if tag != SEQ:
        raise SnmpError("Not an SNMP reply")
    _, _ver, p = read_tlv(msg, 0)
    _, _community, p = read_tlv(msg, p)
    tag, pdu, _ = read_tlv(msg, p)
    return parse_pdu(tag, pdu, req_id)


class Snmp:
    """One device. `transport(packet) -> reply bytes` can be swapped out in tests.
    With `v3` (an snmpv3.V3User) it speaks SNMP v3 (USM) instead of v2c and `community` is unused."""

    def __init__(self, host: str, community: str, port: int = 161, timeout: float = 2.0, retries: int = 1, transport=None, v3=None):
        self.host, self.community, self.port, self.timeout, self.retries = host, community, port, timeout, retries
        self.transport = transport or self._udp
        self.usm = None
        if v3 is not None:
            from app.services.snmpv3 import UsmSession
            self.usm = UsmSession(v3)

    def _udp(self, packet: bytes) -> bytes:
        infos = socket.getaddrinfo(self.host, self.port, type=socket.SOCK_DGRAM)
        if not infos:
            raise SnmpError("Host name not found")
        fam, _, _, _, addr = infos[0]
        with socket.socket(fam, socket.SOCK_DGRAM) as s:
            s.settimeout(self.timeout)
            s.sendto(packet, addr)
            data, _ = s.recvfrom(65535)
            return data

    def _ask(self, pdu_tag: int, oids: list[str], a: int = 0, b: int = 0):
        last = None
        for _ in range(self.retries + 1):
            rid = random.randint(1, 2**31 - 1)
            try:
                if self.usm is not None:
                    return self.usm.request(self.transport, pdu_tag, rid, oids, a, b)
                return parse_response(self.transport(build_request(self.community, pdu_tag, rid, oids, a, b)), rid)
            except socket.timeout:
                last = SnmpError("No SNMP reply (wrong user, ACL, or SNMP off)" if self.usm is not None
                                 else "No SNMP reply (wrong community, ACL, or SNMP off)")
            except socket.gaierror:
                raise SnmpError("Host name not found")
            except OSError as e:
                last = SnmpError(f"Network error: {e.strerror or e}")
        raise last or SnmpError("No SNMP reply")

    def get(self, oids: list[str]) -> dict[str, object]:
        return {o: v for o, t, v in self._ask(GET, oids) if t not in (NO_SUCH_OBJECT, NO_SUCH_INSTANCE, END_OF_MIB)}

    def walk(self, base: str, limit: int = MAX_ROWS) -> dict[str, object]:
        """Every value under `base`, keyed by the OID suffix after it."""
        out, cur, prefix = {}, base, base + "."
        while len(out) < limit:
            rows = self._ask(GETBULK, [cur], 0, 25)
            more = False
            for oid, tag, val in rows:
                if tag == END_OF_MIB or not oid.startswith(prefix):
                    return out
                if oid in out or oid == cur:
                    return out                               # a device looping on the same OID
                out[oid[len(prefix):]] = val
                cur, more = oid, True
            if not more:
                break
        return out


SYS = {"descr": "1.3.6.1.2.1.1.1.0", "uptime": "1.3.6.1.2.1.1.3.0", "name": "1.3.6.1.2.1.1.5.0", "location": "1.3.6.1.2.1.1.6.0"}
IF = "1.3.6.1.2.1.2.2.1"
IFX = "1.3.6.1.2.1.31.1.1.1"
HR_CPU = "1.3.6.1.2.1.25.3.3.1.2"
OPER = {1: "up", 2: "down", 3: "testing", 5: "dormant", 6: "notPresent", 7: "lowerLayerDown"}


def _col(table: dict, col: int) -> dict[int, object]:
    out = {}
    for k, v in table.items():
        c, _, idx = k.partition(".")
        if c == str(col) and idx.isdigit():
            out[int(idx)] = v
    return out


def poll(client: Snmp) -> dict:
    """System info, interfaces (with raw counters) and CPU. Raises SnmpError when the device doesn't answer."""
    sysv = client.get(list(SYS.values()))
    info = {k: sysv.get(o) for k, o in SYS.items()}
    iftab = client.walk(IF)
    try:
        ifx = client.walk(IFX)
    except SnmpError:
        ifx = {}
    descr, oper, admin, speed = _col(iftab, 2), _col(iftab, 8), _col(iftab, 7), _col(iftab, 5)
    in32, out32, inerr, outerr = _col(iftab, 10), _col(iftab, 16), _col(iftab, 14), _col(iftab, 20)
    name, hc_in, hc_out, high, alias = _col(ifx, 1), _col(ifx, 6), _col(ifx, 10), _col(ifx, 15), _col(ifx, 18)
    ifaces = []
    for idx in sorted(set(descr) | set(oper))[:512]:
        hs = high.get(idx)
        mbps = hs if isinstance(hs, int) and hs > 0 else (speed.get(idx) or 0) / 1e6 if isinstance(speed.get(idx), int) else None
        ifaces.append({"index": idx, "name": str(name.get(idx) or descr.get(idx) or idx), "descr": str(descr.get(idx) or ""),
                       "alias": str(alias.get(idx) or ""), "oper": OPER.get(oper.get(idx), "unknown"),
                       "admin": "up" if admin.get(idx) == 1 else "down" if admin.get(idx) == 2 else "unknown",
                       "speed_mbps": round(mbps, 1) if mbps else None,
                       "in_oct": hc_in.get(idx, in32.get(idx)), "out_oct": hc_out.get(idx, out32.get(idx)),
                       "bits64": idx in hc_in, "in_err": inerr.get(idx), "out_err": outerr.get(idx)})
    try:
        loads = [v for v in client.walk(HR_CPU, 256).values() if isinstance(v, int)]
    except SnmpError:
        loads = []
    up = info.get("uptime")
    return {"sys_name": str(info.get("name") or ""), "sys_descr": str(info.get("descr") or "")[:500],
            "location": str(info.get("location") or ""), "uptime_secs": up // 100 if isinstance(up, int) else None,
            "cpu_pct": round(sum(loads) / len(loads), 1) if loads else None, "interfaces": ifaces}


LLDP_REM = "1.0.8802.1.1.2.1.4.1.1"          # lldpRemTable: .4 chassis subtype .5 chassis id .7 port id .8 port descr .9 sys name
LLDP_MAN = "1.0.8802.1.1.2.1.4.2.1.3"        # lldpRemManAddrIfSubtype: the address is in the index
LLDP_LOC_PORT = "1.0.8802.1.1.2.1.3.7.1"     # lldpLocPortTable: .3 port id .4 port descr
MAX_NEIGHBOURS = 512


def _rem(table: dict) -> dict[tuple[int, int], object]:
    """{(localPortNum, remIndex): value} from an lldpRemTable column walk (index timeMark.localPort.remIndex)."""
    out = {}
    for k, v in table.items():
        p = k.split(".")
        if len(p) == 3 and all(x.isdigit() for x in p):
            out[(int(p[1]), int(p[2]))] = v
    return out


def _chassis(subtype, value) -> str:
    """networkAddress chassis IDs (subtype 5: IANA family 1 + 4 bytes) as a dotted IPv4; MACs stay a:b:c…"""
    if subtype == 5 and isinstance(value, str):
        b = value.split(":")
        if len(b) == 5 and b[0] == "01" and all(len(x) == 2 for x in b):
            try:
                return ".".join(str(int(x, 16)) for x in b[1:])
            except ValueError:
                pass
    return "" if value is None else str(value)


def lldp(client: Snmp) -> list[dict]:
    """LLDP neighbours: [{local_port, chassis_id, port_id, port_desc, sys_name, mgmt_ip}].
    An empty list when the device has no neighbours or no LLDP-MIB."""
    cols = {c: _rem(client.walk(f"{LLDP_REM}.{c}", MAX_NEIGHBOURS)) for c in (4, 5, 7, 8, 9)}
    if not any(cols.values()):
        return []
    loc = {}
    for c in (3, 4):                                        # port descr wins over port id
        for k, v in client.walk(f"{LLDP_LOC_PORT}.{c}", 2048).items():
            if k.isdigit() and v not in (None, ""):
                loc[int(k)] = str(v)
    mgmt: dict[tuple[int, int], str] = {}
    try:
        for k in client.walk(LLDP_MAN, 2048):
            p = k.split(".")                                 # timeMark.localPort.remIndex.addrSubtype.addrLen.addr…
            if len(p) == 9 and p[3] == "1" and p[4] == "4" and all(x.isdigit() and int(x) < 256 for x in p[5:]):
                mgmt.setdefault((int(p[1]), int(p[2])), ".".join(p[5:]))
    except SnmpError:
        pass
    out = []
    for key in sorted(set().union(*(set(c) for c in cols.values())))[:MAX_NEIGHBOURS]:
        lp = key[0]
        chassis = _chassis(cols[4].get(key), cols[5].get(key))
        out.append({"local_port_num": lp, "local_port": loc.get(lp, str(lp))[:120], "chassis_id": chassis[:120],
                    "port_id": str(cols[7].get(key) or "")[:120], "port_desc": str(cols[8].get(key) or "")[:200],
                    "sys_name": str(cols[9].get(key) or "")[:255],
                    "mgmt_ip": mgmt.get(key) or (chassis if cols[4].get(key) == 5 and chassis.count(".") == 3 else "")})
    return out


def rates(cur: dict, prev: dict | None, secs: float) -> None:
    """Fill in_bps / out_bps / util_pct on cur's interfaces from the previous poll's counters."""
    old = {i["index"]: i for i in (prev or {}).get("interfaces", [])}
    for i in cur["interfaces"]:
        i["in_bps"] = i["out_bps"] = i["util_pct"] = None
        p = old.get(i["index"])
        if not p or secs <= 0:
            continue
        for k, o in (("in_bps", "in_oct"), ("out_bps", "out_oct")):
            a, b = p.get(o), i.get(o)
            if isinstance(a, int) and isinstance(b, int):
                d = b - a
                if d < 0 and not i.get("bits64"):
                    d += 2**32                                # 32-bit counter wrapped
                if d >= 0:
                    i[k] = round(d * 8 / secs)
        if i["speed_mbps"] and i["in_bps"] is not None and i["out_bps"] is not None:
            i["util_pct"] = round(max(i["in_bps"], i["out_bps"]) * 100 / (i["speed_mbps"] * 1e6), 1)


# ── traceroute ───────────────────────────────────────────────────────────────

_HOP_RE = re.compile(r"^\s*(\d+)\s+(.*)$")
_MS_RE = re.compile(r"<?(\d+(?:\.\d+)?)\s*ms")
_IP_RE = re.compile(r"(\d{1,3}(?:\.\d{1,3}){3}|[0-9a-fA-F]*:[0-9a-fA-F:]+)")


def parse_traceroute(out: str) -> list[dict]:
    hops = []
    for line in out.splitlines():
        m = _HOP_RE.match(line)
        if not m or "traceroute to" in line.lower() or "tracing route" in line.lower():
            continue
        rest = m.group(2)
        times = [float(x) for x in _MS_RE.findall(rest)]
        ips = [x for x in _IP_RE.findall(rest) if x.count(".") == 3 or x.count(":") >= 2]
        hops.append({"hop": int(m.group(1)), "ip": ips[-1] if ips else None, "ms": round(sum(times) / len(times), 1) if times else None,
                     "lost": not times})
    return hops


def traceroute(host: str, max_hops: int = 30, runner=subprocess.run) -> dict:
    if not valid_ping_host(host):
        raise ValueError("Enter a host name or IP address")
    max_hops = max(1, min(40, max_hops))
    if sys.platform == "win32":
        cmd = ["tracert", "-d", "-h", str(max_hops), "-w", "1000", host]
    else:
        cmd = ["traceroute", "-n", "-q", "1", "-w", "2", "-m", str(max_hops), host]
    try:
        r = runner(cmd, capture_output=True, text=True, timeout=max_hops * 3 + 10, errors="replace",
                   creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except FileNotFoundError:
        raise ValueError("traceroute isn't installed on the platform server (apt install traceroute)")
    except subprocess.TimeoutExpired:
        raise ValueError("Traceroute took too long")
    text = (r.stdout or "") + (r.stderr or "")
    if "unable to resolve" in text.lower() or "unknown host" in text.lower() or "name or service not known" in text.lower():
        raise ValueError("Host name not found")
    hops = parse_traceroute(r.stdout or "")
    try:
        target = socket.gethostbyname(host)
    except OSError:
        target = host
    reached = bool(hops) and hops[-1]["ip"] == target
    return {"host": host, "address": target, "hops": hops, "reached": reached}


# ── discovery ────────────────────────────────────────────────────────────────

DISCOVERY_PORTS = {22: "SSH", 23: "Telnet", 80: "HTTP", 443: "HTTPS", 554: "RTSP", 3389: "RDP", 8080: "HTTP-alt", 9100: "Printer", 37777: "Dahua DVR"}
MAX_HOSTS = 256


def check_range(cidr: str) -> list[str]:
    try:
        net = ipaddress.ip_network(cidr.strip(), strict=False)
    except ValueError:
        raise ValueError("Enter a range like 192.168.1.0/24")
    if net.version != 4:
        raise ValueError("Only IPv4 ranges can be swept")
    if not (net.is_private or net in ipaddress.ip_network("100.64.0.0/10")) or net.is_loopback:
        raise ValueError("Only private ranges (10.x, 172.16-31.x, 192.168.x, 100.64-127.x) can be scanned")
    hosts = [str(h) for h in (net.hosts() if net.num_addresses > 2 else net)]
    if len(hosts) > MAX_HOSTS:
        raise ValueError(f"At most {MAX_HOSTS} addresses at a time (a /24)")
    return hosts


def ping_once(ip: str) -> float | None:
    cmd = (["ping", "-n", "1", "-w", "800", ip] if sys.platform == "win32" else ["ping", "-n", "-c", "1", "-W", "1", ip])
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=4, errors="replace",
                           creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except (OSError, subprocess.TimeoutExpired):
        return None
    out = r.stdout
    if r.returncode != 0 or "TTL expired" in out or "unreachable" in out.lower():
        return None
    m = re.search(r"time[=<]\s*([\d.]+)\s*ms", out)
    return float(m.group(1)) if m else 0.0


def open_ports(ip: str, ports=tuple(DISCOVERY_PORTS), timeout: float = 0.6) -> list[int]:
    found = []
    for p in ports:
        try:
            with socket.create_connection((ip, p), timeout=timeout):
                found.append(p)
        except OSError:
            pass
    return found


def guess_type(ports: list[int], sys_descr: str = "", ip: str = "") -> str:
    d = sys_descr.lower()
    if any(w in d for w in ("switch", "catalyst", "procurve", "aruba")):
        return "switch"
    if any(w in d for w in ("router", "routeros", "mikrotik", "ios xe", "junos", "edgeos")):
        return "router"
    if any(w in d for w in ("fortigate", "pfsense", "sophos", "palo alto", "firewall", "opnsense")):
        return "firewall"
    if any(w in d for w in ("ups", "apc", "eaton")):
        return "ups"
    if 37777 in ports or (554 in ports and 80 in ports and 22 not in ports):
        return "nvr"
    if 9100 in ports:
        return "printer"
    if ip.rsplit(".", 1)[-1] in ("1", "254") and (80 in ports or 443 in ports) and 3389 not in ports:
        return "router"                                       # the usual gateway address with a web admin page
    if 3389 in ports or 22 in ports:
        return "server"
    return "other"


def discover(cidr: str, community: str = "", pinger=ping_once, porter=open_ports, snmp_factory=None, workers: int = 64) -> list[dict]:
    hosts = check_range(cidr)
    with ThreadPoolExecutor(max_workers=min(workers, len(hosts) or 1)) as pool:
        alive = [(ip, ms) for ip, ms in zip(hosts, pool.map(pinger, hosts)) if ms is not None]

        def detail(item):
            ip, ms = item
            ports = porter(ip)
            try:
                name = socket.gethostbyaddr(ip)[0]
            except OSError:
                name = ""
            sys_name = sys_descr = ""
            if community:
                try:
                    c = (snmp_factory or (lambda h: Snmp(h, community, timeout=1.0, retries=0)))(ip)
                    v = c.get([SYS["name"], SYS["descr"]])
                    sys_name, sys_descr = str(v.get(SYS["name"]) or ""), str(v.get(SYS["descr"]) or "")[:200]
                except SnmpError:
                    pass
            return {"ip": ip, "latency_ms": ms, "hostname": name, "ports": [{"port": p, "service": DISCOVERY_PORTS.get(p, "")} for p in ports],
                    "sys_name": sys_name, "sys_descr": sys_descr, "type": guess_type(ports, sys_descr, ip)}
        found = list(pool.map(detail, alive))
    return sorted(found, key=lambda x: tuple(int(p) for p in x["ip"].split(".")))


def enabled() -> bool:
    """PLATFORM_NETTOOLS=0 turns traceroute / discovery off (e.g. a shared host)."""
    return os.getenv("PLATFORM_NETTOOLS", "1") == "1"
