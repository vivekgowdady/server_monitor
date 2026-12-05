"""
NetFlow collector (Network → SNMP & discovery → NetFlow): top talkers per exporter.

  PLATFORM_NETFLOW=1            turns the collector on (off by default)
  PLATFORM_NETFLOW_PORT=2055    UDP port to listen on
  PLATFORM_NETFLOW_ALLOW=…      optional comma list of exporter IPs / CIDRs; others are ignored

Routers send NetFlow v5 or v9 (RFC 3954) over UDP. Flows are summed per exporter per minute by
(source, destination, protocol, service port); each minute's top TOP_N conversations are stored
in netflow_talkers (the rest as one "other" row) and rows older than RETENTION_DAYS are purged
by the collector. The input is untrusted: every length is checked before it is used, nothing is
allocated from a count in the packet, and a bad packet is dropped, never raised.

Not yet verified against real exporters: built from the specs and tested with synthetic packets.
"""
import ipaddress
import logging
import os
import socket
import struct
import threading
import time
from collections import OrderedDict
from datetime import datetime, timedelta, timezone

from sqlalchemy import delete, func, select

from app.models.network import NetflowTalker

log = logging.getLogger("netflow")

TOP_N = 100                      # conversations kept per exporter per minute
MAX_KEYS = 20000                 # distinct conversations held per exporter per minute (then folded into "other")
MAX_EXPORTERS = 64
MAX_TEMPLATES = 1024
RETENTION_DAYS = 7
FLUSH_SECS = 10
OTHER = ("other", "other", 0, 0)
BIG = 2**62
PROTO = {1: "ICMP", 6: "TCP", 17: "UDP", 47: "GRE", 50: "ESP", 58: "ICMPv6", 89: "OSPF", 132: "SCTP"}

V5_HEADER, V5_RECORD, V5_MAX = 24, 48, 30
V9_HEADER = 20
# v9 field types used
IN_BYTES, IN_PKTS, PROTOCOL, L4_SRC_PORT, IPV4_SRC_ADDR, L4_DST_PORT, IPV4_DST_ADDR = 1, 2, 4, 7, 8, 11, 12
OUT_BYTES, OUT_PKTS, IPV6_SRC_ADDR, IPV6_DST_ADDR = 23, 24, 27, 28


def enabled() -> bool:
    return os.getenv("PLATFORM_NETFLOW", "0") == "1"


def port() -> int:
    try:
        p = int(os.getenv("PLATFORM_NETFLOW_PORT", "2055"))
    except ValueError:
        return 2055
    return p if 1 <= p <= 65535 else 2055


def _service_port(proto: int, sport: int, dport: int) -> int:
    if proto not in (6, 17, 132):
        return 0
    ports = [p for p in (sport, dport) if p]
    return min(ports) if ports else 0


# ── parsers: each returns [(src, dst, proto, sport, dport, bytes, packets)] ──

def parse_v5(data: bytes) -> list[tuple]:
    if len(data) < V5_HEADER:
        return []
    version, count = struct.unpack_from("!HH", data, 0)
    if version != 5 or not 1 <= count <= V5_MAX or len(data) < V5_HEADER + count * V5_RECORD:
        return []
    sampling = struct.unpack_from("!H", data, 22)[0]
    rate = sampling & 0x3FFF if sampling >> 14 and sampling & 0x3FFF > 1 else 1
    out = []
    for i in range(count):
        o = V5_HEADER + i * V5_RECORD
        src, dst = data[o:o + 4], data[o + 4:o + 8]
        pkts, octets = struct.unpack_from("!II", data, o + 16)
        sport, dport = struct.unpack_from("!HH", data, o + 32)
        proto = data[o + 38]
        out.append((str(ipaddress.IPv4Address(src)), str(ipaddress.IPv4Address(dst)), proto, sport, dport, octets * rate, pkts * rate))
    return out


class V9Parser:
    """NetFlow v9: templates are remembered per (exporter, source id, template id), at most MAX_TEMPLATES."""

    def __init__(self):
        self.templates: OrderedDict[tuple, tuple[list[tuple[int, int]], int]] = OrderedDict()

    def _templates(self, exporter: str, source: int, body: bytes) -> None:
        p = 0
        while p + 4 <= len(body):
            tid, n = struct.unpack_from("!HH", body, p)
            p += 4
            if tid < 256 or n == 0 or p + n * 4 > len(body):
                return                                           # padding or a malformed template: stop
            fields = [struct.unpack_from("!HH", body, p + 4 * i) for i in range(n)]
            p += n * 4
            size = sum(ln for _, ln in fields)
            if not 1 <= size <= 65535 or any(ln == 0 for _, ln in fields):
                continue
            key = (exporter, source, tid)
            self.templates.pop(key, None)
            self.templates[key] = (fields, size)
            while len(self.templates) > MAX_TEMPLATES:
                self.templates.popitem(last=False)

    def _records(self, exporter: str, source: int, tid: int, body: bytes) -> list[tuple]:
        t = self.templates.get((exporter, source, tid))
        if t is None:
            return []
        fields, size = t
        offs, o = {}, 0
        for ftype, ln in fields:
            offs.setdefault(ftype, (o, ln))
            o += ln
        src_f = offs.get(IPV4_SRC_ADDR) if offs.get(IPV4_SRC_ADDR, (0, 0))[1] == 4 else offs.get(IPV6_SRC_ADDR)
        dst_f = offs.get(IPV4_DST_ADDR) if offs.get(IPV4_DST_ADDR, (0, 0))[1] == 4 else offs.get(IPV6_DST_ADDR)
        byt_f = offs.get(IN_BYTES) or offs.get(OUT_BYTES)
        if not src_f or not dst_f or not byt_f or src_f[1] not in (4, 16) or dst_f[1] not in (4, 16) or byt_f[1] > 8:
            return []
        pkt_f = offs.get(IN_PKTS) or offs.get(OUT_PKTS)

        def num(rec: bytes, f) -> int:
            return int.from_bytes(rec[f[0]:f[0] + f[1]], "big") if f and f[1] <= 8 else 0

        def addr(rec: bytes, f) -> str:
            raw = rec[f[0]:f[0] + f[1]]
            return str(ipaddress.IPv4Address(raw) if len(raw) == 4 else ipaddress.IPv6Address(raw))

        out, p = [], 0
        while p + size <= len(body):
            rec = body[p:p + size]
            p += size
            out.append((addr(rec, src_f), addr(rec, dst_f), num(rec, offs.get(PROTOCOL)), num(rec, offs.get(L4_SRC_PORT)),
                        num(rec, offs.get(L4_DST_PORT)), num(rec, byt_f), num(rec, pkt_f)))
        return out

    def parse(self, exporter: str, data: bytes) -> list[tuple]:
        if len(data) < V9_HEADER or struct.unpack_from("!H", data, 0)[0] != 9:
            return []
        source = struct.unpack_from("!I", data, 16)[0]
        p, out = V9_HEADER, []
        while p + 4 <= len(data):
            fsid, ln = struct.unpack_from("!HH", data, p)
            if ln < 4 or p + ln > len(data):
                break
            body = data[p + 4:p + ln]
            p += ln
            if fsid == 0:
                self._templates(exporter, source, body)
            elif fsid >= 256:
                out += self._records(exporter, source, fsid, body)
            # 1 = options templates, 2-255 reserved: skipped
        return out


# ── per-minute aggregation ──

class Aggregator:
    def __init__(self):
        self.buckets: dict[tuple[datetime, str], dict[tuple, list[int]]] = {}

    def add(self, exporter: str, flows: list[tuple], now: datetime) -> None:
        minute = now.replace(second=0, microsecond=0)
        b = self.buckets.get((minute, exporter))
        if b is None:
            if len({e for _, e in self.buckets}) >= MAX_EXPORTERS and exporter not in {e for _, e in self.buckets}:
                return
            b = self.buckets[(minute, exporter)] = {}
        for src, dst, proto, sport, dport, byts, pkts in flows:
            key = (src, dst, proto, _service_port(proto, sport, dport))
            v = b.get(key)
            if v is None:
                key = key if len(b) < MAX_KEYS else OTHER
                v = b.setdefault(key, [0, 0, 0])
            v[0] = min(BIG, v[0] + byts)
            v[1] = min(BIG, v[1] + pkts)
            v[2] = min(2**31 - 1, v[2] + 1)

    def drain(self, before: datetime | None) -> list[dict]:
        """Rows for every minute that started before `before` (all of them when None), top TOP_N + "other"."""
        rows = []
        for (minute, exporter) in [k for k in self.buckets if before is None or k[0] < before]:
            b = self.buckets.pop((minute, exporter))
            other = b.pop(OTHER, [0, 0, 0])
            ranked = sorted(b.items(), key=lambda kv: -kv[1][0])
            keep = ranked[:TOP_N]
            for _, v in ranked[TOP_N:]:
                other = [a + c for a, c in zip(other, v)]
            if any(other):
                keep.append((OTHER, other))
            for (src, dst, proto, prt), (byts, pkts, flows) in keep:
                rows.append({"ts": minute, "exporter": exporter, "src": src, "dst": dst, "proto": proto, "port": prt,
                             "bytes": min(BIG, byts), "packets": min(BIG, pkts), "flows": min(2**31 - 1, flows)})
        return rows


def _allow_list(spec: str) -> list:
    nets = []
    for part in (spec or "").split(","):
        part = part.strip()
        if part:
            try:
                nets.append(ipaddress.ip_network(part, strict=False))
            except ValueError:
                log.warning("PLATFORM_NETFLOW_ALLOW: ignoring %r", part)
    return nets


class NetflowCollector:
    """UDP listener: parse → aggregate per minute → write finished minutes every FLUSH_SECS; purge old rows hourly.

        c = NetflowCollector(SessionLocal); c.start() … c.stop()
    """

    def __init__(self, session_factory, port_: int | None = None, host: str = "0.0.0.0", allow: str | None = None):
        self.session_factory = session_factory
        self.port = port_ or port()
        self.host = host
        self.allow = _allow_list(os.getenv("PLATFORM_NETFLOW_ALLOW", "") if allow is None else allow)
        self.v9 = V9Parser()
        self.agg = Aggregator()
        self.sock: socket.socket | None = None
        self.thread: threading.Thread | None = None
        self.stop_event = threading.Event()
        self.last_flush = self.last_purge = 0.0
        self.packets = self.dropped = 0

    def allowed(self, ip: str) -> bool:
        if not self.allow:
            return True
        try:
            a = ipaddress.ip_address(ip)
        except ValueError:
            return False
        return any(a in n for n in self.allow)

    def handle(self, data: bytes, exporter: str, now: datetime | None = None) -> int:
        """One datagram; returns the number of flows taken. Never raises."""
        if not self.allowed(exporter):
            self.dropped += 1
            return 0
        try:
            ver = struct.unpack_from("!H", data, 0)[0] if len(data) >= 2 else 0
            flows = parse_v5(data) if ver == 5 else self.v9.parse(exporter, data) if ver == 9 else []
        except Exception:                                        # belt and braces: the parsers check every length
            log.debug("bad NetFlow packet from %s", exporter, exc_info=True)
            flows = []
        if not flows:
            self.dropped += 1
            return 0
        self.packets += 1
        self.agg.add(exporter, flows, now or datetime.now(timezone.utc))
        return len(flows)

    def flush(self, final: bool = False, now: datetime | None = None) -> int:
        now = now or datetime.now(timezone.utc)
        rows = self.agg.drain(None if final else now.replace(second=0, microsecond=0))
        purge = time.monotonic() - self.last_purge >= 3600 or not self.last_purge
        if not rows and not purge:
            return 0
        with self.session_factory() as db:
            if rows:
                db.bulk_insert_mappings(NetflowTalker, rows)
            if purge:
                db.execute(delete(NetflowTalker).where(NetflowTalker.ts < now - timedelta(days=RETENTION_DAYS)))
                self.last_purge = time.monotonic()
            db.commit()
        return len(rows)

    def start(self) -> bool:
        """Bind and start the listener thread; False (and a log line) if the port can't be bound."""
        if self.thread is not None:
            return True
        fam = socket.AF_INET6 if ":" in self.host else socket.AF_INET
        s = socket.socket(fam, socket.SOCK_DGRAM)
        try:
            s.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 4 * 1024 * 1024)
        except OSError:
            pass
        try:
            s.bind((self.host, self.port))
        except OSError as e:
            s.close()
            log.warning("NetFlow collector can't listen on UDP %s: %s", self.port, e)
            return False
        s.settimeout(1.0)
        self.sock = s
        self.stop_event.clear()
        self.thread = threading.Thread(target=self._run, name="netflow", daemon=True)
        self.thread.start()
        log.info("NetFlow collector listening on UDP %s", self.port)
        return True

    def stop(self) -> None:
        self.stop_event.set()
        if self.thread is not None:
            self.thread.join(timeout=5)
            self.thread = None
        if self.sock is not None:
            self.sock.close()
            self.sock = None
        try:
            self.flush(final=True)
        except Exception:
            log.exception("NetFlow final flush failed")

    def _run(self) -> None:
        while not self.stop_event.is_set():
            try:
                data, addr = self.sock.recvfrom(65535)
                ip = addr[0]
                if ip.startswith("::ffff:"):
                    ip = ip[7:]
                self.handle(data, ip)
            except socket.timeout:
                pass
            except OSError:
                if self.stop_event.is_set():
                    break
                log.warning("NetFlow socket error", exc_info=True)
                self.stop_event.wait(1)
            if time.monotonic() - self.last_flush >= FLUSH_SECS:
                self.last_flush = time.monotonic()
                try:
                    self.flush()
                except Exception:
                    log.exception("NetFlow flush failed")


def top_talkers(db, exporter: str, minutes: int, limit: int = 25, now: datetime | None = None) -> dict:
    since = (now or datetime.now(timezone.utc)) - timedelta(minutes=minutes)
    where = (NetflowTalker.exporter == exporter, NetflowTalker.ts >= since)
    total_b, total_p = db.execute(select(func.sum(NetflowTalker.bytes), func.sum(NetflowTalker.packets)).where(*where)).one()
    sb = func.sum(NetflowTalker.bytes)
    rows = db.execute(select(NetflowTalker.src, NetflowTalker.dst, NetflowTalker.proto, NetflowTalker.port, sb,
                             func.sum(NetflowTalker.packets), func.sum(NetflowTalker.flows))
                      .where(*where).group_by(NetflowTalker.src, NetflowTalker.dst, NetflowTalker.proto, NetflowTalker.port)
                      .order_by(sb.desc()).limit(limit)).all()
    total_b = int(total_b or 0)
    return {"exporter": exporter, "minutes": minutes, "total_bytes": total_b, "total_packets": int(total_p or 0),
            "talkers": [{"src": s, "dst": d, "proto": p, "proto_name": PROTO.get(p, str(p)) if s != "other" else "",
                         "port": prt, "bytes": int(b or 0), "packets": int(pk or 0), "flows": int(f or 0),
                         "pct": round(int(b or 0) * 100 / total_b, 1) if total_b else 0}
                        for s, d, p, prt, b, pk, f in rows]}
