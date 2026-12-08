"""
Endpoint checks: probes and the background runner.

  tcp    connect to host:port
  rtsp   RTSP OPTIONS handshake (NVRs / cameras); a 401 still means "alive"
  http   GET a URL: expected status codes, optional text the page must contain;
         for https also the certificate's expiry
  ssl    TLS handshake to host[:port]: trusted? expired? expiring soon?
  ping   ICMP echo (the system ping command, no extra privileges): replies,
         average round trip and packet loss; 50 %+ loss shows as a warning
  dns    look up a name (A, AAAA, MX, TXT …), from the server's own resolver or
         a chosen DNS server; optionally one of the answers must contain the
         expected value

A check is "down" only after `fail_threshold` failures in a row (one failure
shows as "warning" while it is being confirmed), so a blip never pages anyone.
One runner per deployment (Postgres advisory lock), like the incident engine.
"""
import logging
import re
import socket
import ssl
import subprocess
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from urllib.parse import urlsplit

import requests
from sqlalchemy import delete, select, text
from sqlalchemy.orm import Session

from app.core.db import lock_connection
from app.models.check import EndpointCheck, EndpointCheckResult

log = logging.getLogger("checks")

RUNNER_LOCK_ID = 74210403
TICK_SECS = 5
MAX_BODY = 1024 * 1024
USER_AGENT = "InfraPulse-Check/1.0"


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _aware(dt):
    return dt if dt is None or dt.tzinfo else dt.replace(tzinfo=timezone.utc)


@dataclass
class Probe:
    ok: bool
    latency_ms: float | None
    message: str
    cert_expires_at: datetime | None = None
    cert_warning: str = ""          # any "up, but…" warning (certificate due, packet loss)
    packet_loss: float | None = None


# ── targets ──────────────────────────────────────────────────────────────────

def split_host_port(target: str, default_port: int | None) -> tuple[str, int]:
    """'host:port', '[v6]:port', 'host' (default port), or a URL."""
    t = target.strip()
    if "://" in t:
        u = urlsplit(t)
        if not u.hostname:
            raise ValueError("Enter a host name")
        return u.hostname, u.port or default_port or {"https": 443, "http": 80, "rtsp": 554}.get(u.scheme, 0)
    m = re.fullmatch(r"\[([0-9a-fA-F:.]+)\](?::(\d+))?", t) or re.fullmatch(r"([^:\s/]+)(?::(\d+))?", t)
    if not m:
        raise ValueError("Use host:port, e.g. 10.0.0.5:5432")
    port = int(m.group(2)) if m.group(2) else default_port
    if not port or not 0 < port < 65536:
        raise ValueError("Add a port, e.g. 10.0.0.5:5432")
    return m.group(1), port


def status_matches(code: int, expected: str) -> bool:
    """'200-399', '200,204', '2xx', or a mix ('200-299,301')."""
    for part in (expected or "200-399").replace(" ", "").split(","):
        if not part:
            continue
        if re.fullmatch(r"[1-5]xx", part, re.I):
            if code // 100 == int(part[0]):
                return True
        elif "-" in part:
            lo, _, hi = part.partition("-")
            if lo.isdigit() and hi.isdigit() and int(lo) <= code <= int(hi):
                return True
        elif part.isdigit() and int(part) == code:
            return True
    return False


def validate_expected(expected: str) -> bool:
    parts = [p for p in (expected or "").replace(" ", "").split(",") if p]
    return bool(parts) and all(re.fullmatch(r"[1-5]xx|\d{3}(-\d{3})?", p, re.I) for p in parts)


# ── probes ───────────────────────────────────────────────────────────────────

def _ms(t0: float) -> float:
    return round((time.perf_counter() - t0) * 1000, 1)


def _net_error(e: Exception) -> str:
    if isinstance(e, socket.timeout | TimeoutError):
        return "Timed out"
    if isinstance(e, ConnectionRefusedError):
        return "Connection refused (nothing listening on that port)"
    if isinstance(e, socket.gaierror):
        return "Host name not found"
    if isinstance(e, OSError) and e.strerror:
        return e.strerror
    return str(e)[:200] or e.__class__.__name__


def probe_tcp(host: str, port: int, timeout: float) -> Probe:
    t0 = time.perf_counter()
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return Probe(True, _ms(t0), f"Port {port} open")
    except OSError as e:
        return Probe(False, None, _net_error(e))


def probe_rtsp(target: str, timeout: float) -> Probe:
    host, port = split_host_port(target, 554)
    url = target if target.lower().startswith("rtsp://") else f"rtsp://{host}:{port}/"
    t0 = time.perf_counter()
    try:
        s = socket.create_connection((host, port), timeout=timeout)
    except OSError as e:
        return Probe(False, None, _net_error(e))
    try:
        s.settimeout(timeout)
        s.sendall(f"OPTIONS {url} RTSP/1.0\r\nCSeq: 1\r\nUser-Agent: {USER_AGENT}\r\n\r\n".encode())
        data = s.recv(1024)
    except OSError as e:
        return Probe(False, _ms(t0), f"Port {port} is open but didn't answer as RTSP ({_net_error(e).lower()})")
    finally:
        s.close()
    line = data.split(b"\r\n", 1)[0].decode("latin-1", "replace").strip()
    if not line.startswith("RTSP/1."):
        return Probe(False, _ms(t0), f"Port {port} answered, but not with RTSP" + (f": {line[:80]}" if line else ""))
    code = line.split(" ", 2)[1] if len(line.split(" ")) > 1 else ""
    note = " (alive; the stream needs a login)" if code == "401" else ""
    return Probe(True, _ms(t0), f"{line[9:].strip() or line}{note}")


def _cert_expiry(der: bytes) -> datetime | None:
    try:
        from cryptography import x509
        cert = x509.load_der_x509_certificate(der)
        exp = getattr(cert, "not_valid_after_utc", None) or cert.not_valid_after.replace(tzinfo=timezone.utc)
        return exp
    except Exception:  # unparsable certificate: report no expiry rather than fail the check
        return None


def tls_info(host: str, port: int, timeout: float, verify: bool) -> tuple[datetime | None, str]:
    """(expiry, problem). Problem is "" when the certificate is trusted (or verify is off)."""
    problem = ""
    try:
        import certifi                      # same trust store as the HTTP checks (requests)
        ctx = ssl.create_default_context(cafile=certifi.where())
    except ImportError:
        ctx = ssl.create_default_context()
    if verify:
        try:
            with socket.create_connection((host, port), timeout=timeout) as raw, \
                    ctx.wrap_socket(raw, server_hostname=host) as s:
                return _cert_expiry(s.getpeercert(binary_form=True)), ""
        except ssl.SSLCertVerificationError as e:
            problem = f"Certificate not trusted: {e.verify_message or e.reason}"
    ctx = ssl._create_unverified_context()
    with socket.create_connection((host, port), timeout=timeout) as raw, ctx.wrap_socket(raw, server_hostname=host) as s:
        return _cert_expiry(s.getpeercert(binary_form=True)), problem


def _cert_verdict(p: Probe, warn_days: int, now: datetime) -> Probe:
    exp = p.cert_expires_at
    if exp is None:
        return p
    days = (exp - now).total_seconds() / 86400
    if days < 0:
        p.ok, p.message = False, f"Certificate expired on {exp:%d %b %Y}"
    elif days <= warn_days:
        p.cert_warning = f"Certificate expires in {int(days)} day{'s' if int(days) != 1 else ''} ({exp:%d %b %Y})"
    return p


def probe_ssl(target: str, timeout: float, verify: bool, warn_days: int, now: datetime) -> Probe:
    host, port = split_host_port(target, 443)
    t0 = time.perf_counter()
    try:
        exp, problem = tls_info(host, port, timeout, verify)
    except ssl.SSLError as e:
        return Probe(False, None, f"TLS handshake failed: {e.reason or e}")
    except OSError as e:
        return Probe(False, None, _net_error(e))
    p = Probe(not problem, _ms(t0), problem or (f"Valid until {exp:%d %b %Y}" if exp else "TLS OK"), exp)
    return _cert_verdict(p, warn_days, now) if not problem else p


def probe_http(c: dict, now: datetime) -> Probe:
    url = c["target"]
    try:
        r = requests.get(url, timeout=c["timeout_secs"], verify=c["verify_tls"], allow_redirects=True, stream=True,
                         headers={"User-Agent": USER_AGENT})
    except requests.exceptions.SSLError as e:
        return Probe(False, None, f"Certificate problem: {str(e)[-160:]}")
    except requests.exceptions.ConnectTimeout:
        return Probe(False, None, "Timed out connecting")
    except requests.exceptions.ReadTimeout:
        return Probe(False, None, f"No answer within {c['timeout_secs']} s")
    except requests.exceptions.ConnectionError as e:
        msg = str(e)
        return Probe(False, None, "Connection refused" if "refused" in msg.lower() else
                     "Host name not found" if "name or service not known" in msg.lower() or "getaddrinfo" in msg.lower()
                     else f"Can't connect: {msg[-160:]}")
    except requests.RequestException as e:
        return Probe(False, None, str(e)[:200])
    latency = round(r.elapsed.total_seconds() * 1000, 1)
    try:
        body = b""
        if c["keyword"]:
            for chunk in r.iter_content(65536):
                body += chunk
                if len(body) >= MAX_BODY:
                    break
    finally:
        r.close()
    if not status_matches(r.status_code, c["expected_status"]):
        return Probe(False, latency, f"HTTP {r.status_code} {r.reason or ''} (expected {c['expected_status']})".strip())
    if c["keyword"] and c["keyword"].encode() not in body:
        return Probe(False, latency, f"HTTP {r.status_code}, but the page doesn't contain \"{c['keyword']}\"")
    p = Probe(True, latency, f"HTTP {r.status_code} {r.reason or ''}".strip())
    final = urlsplit(r.url or url)
    if final.scheme == "https" and final.hostname:
        try:
            p.cert_expires_at, _ = tls_info(final.hostname, final.port or 443, c["timeout_secs"], False)
        except (OSError, ssl.SSLError):
            pass
        p = _cert_verdict(p, c["cert_warn_days"], now)
    return p


PING_COUNT = 4
_HOST_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9.\-:]{0,252}$")


def valid_ping_host(host: str) -> bool:
    """A bare host name or IP: never something ping could read as an option, never host:port."""
    if not _HOST_RE.match(host or ""):
        return False
    if ":" in host:                                   # only an IPv6 address may contain colons
        import ipaddress  # noqa: PLC0415
        try:
            ipaddress.IPv6Address(host)
        except ValueError:
            return False
    return True


def parse_ping(out: str) -> tuple[int, int, float | None]:
    """(sent, received, average ms) from Linux / macOS / Windows ping output."""
    sent = recv = 0
    m = re.search(r"(\d+) packets transmitted, (\d+) (?:packets )?received", out)
    if m:
        sent, recv = int(m.group(1)), int(m.group(2))
    else:
        m = re.search(r"Sent = (\d+), Received = (\d+)", out)
        if m:
            sent, recv = int(m.group(1)), int(m.group(2))
    avg = None
    m = re.search(r"= [\d.]+/([\d.]+)/", out)                    # rtt min/avg/max/mdev = a/b/c/d ms
    if m:
        avg = float(m.group(1))
    else:
        m = re.search(r"Average = (\d+)ms", out)
        if m:
            avg = float(m.group(1))
    if recv and "TTL expired" in out and "Reply from" not in out.replace("TTL expired", ""):
        recv = 0                                                  # Windows counts router errors as replies
    return sent, recv, avg


def probe_ping(host: str, timeout: float) -> Probe:
    if not valid_ping_host(host):
        return Probe(False, None, "Enter a host name or IP address")
    per = max(1, int(timeout))
    if sys.platform == "win32":
        cmd = ["ping", "-n", str(PING_COUNT), "-w", str(per * 1000), host]
    else:
        cmd = ["ping", "-n", "-c", str(PING_COUNT), "-W", str(per), "-i", "0.3", host]
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=per * PING_COUNT + 5, errors="replace",
                           creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except FileNotFoundError:
        return Probe(False, None, "The ping command isn't installed on this server")
    except subprocess.TimeoutExpired:
        return Probe(False, None, "Timed out", packet_loss=100.0)
    sent, recv, avg = parse_ping(r.stdout + r.stderr)
    if not sent:
        if "could not find host" in r.stdout.lower() or "unknown host" in (r.stdout + r.stderr).lower() \
                or "name or service not known" in r.stderr.lower():
            return Probe(False, None, "Host name not found")
        return Probe(False, None, (r.stderr or r.stdout).strip()[:200] or "No replies", packet_loss=100.0)
    loss = round((sent - recv) * 100 / sent, 1)
    if not recv:
        return Probe(False, None, f"No replies ({sent} sent)", packet_loss=100.0)
    msg = f"{recv}/{sent} replies" + (f", average {avg:g} ms" if avg is not None else "")
    return Probe(True, avg, msg, packet_loss=loss, cert_warning=f"{loss:g}% packet loss" if loss >= 50 else "")


DNS_NAME_RE = re.compile(r"^(?=.{1,253}$)(\*\.)?([A-Za-z0-9_](?:[A-Za-z0-9_\-]{0,61}[A-Za-z0-9_])?\.)*[A-Za-z0-9_](?:[A-Za-z0-9_\-]{0,61}[A-Za-z0-9_])?\.?$")


def valid_dns_name(name: str) -> bool:
    """A host / domain name, or an IP address (for PTR lookups)."""
    import ipaddress  # noqa: PLC0415
    try:
        ipaddress.ip_address(name)
        return True
    except ValueError:
        return bool(DNS_NAME_RE.match(name or ""))


def valid_dns_server(server: str) -> bool:
    """Blank (the system resolver), or an IP address with an optional port: 8.8.8.8, 1.1.1.1:53, [2606:4700::1]:53."""
    if not server:
        return True
    try:
        _dns_server(server)
        return True
    except ValueError:
        return False


def _dns_server(server: str) -> tuple[str, int]:
    import ipaddress  # noqa: PLC0415
    s = server.strip()
    m = re.fullmatch(r"\[([0-9a-fA-F:.]+)\](?::(\d+))?", s)
    if m:
        host, port = m.group(1), m.group(2)
    elif s.count(":") == 1:
        host, port = s.split(":")
    else:
        host, port = s, None
    ipaddress.ip_address(host)                                   # raises ValueError
    p = int(port) if port else 53
    if not 0 < p < 65536:
        raise ValueError("bad port")
    return host, p


def _dns_text(rr) -> str:
    """One answer as people write it: MX "10 mail.example.com", TXT without quotes, names without the final dot."""
    rt = rr.rdtype.name if hasattr(rr.rdtype, "name") else str(rr.rdtype)
    if rt == "TXT":
        return b"".join(rr.strings).decode("utf-8", "replace")
    return rr.to_text().rstrip(".")


def probe_dns(c: dict) -> Probe:
    import dns.exception  # noqa: PLC0415
    import dns.resolver  # noqa: PLC0415
    import dns.reversename  # noqa: PLC0415
    name, rtype = c["target"].strip(), (c.get("dns_record_type") or "A").upper()
    if not valid_dns_name(name):
        return Probe(False, None, "Enter a domain name, e.g. example.com")
    server = (c.get("dns_server") or "").strip()
    timeout = float(c["timeout_secs"])
    if rtype == "PTR":
        try:
            name = dns.reversename.from_address(name).to_text()
        except (ValueError, dns.exception.SyntaxError):
            pass                                                 # already a reverse name
    res = dns.resolver.Resolver(configure=not server)
    if server:
        try:
            host, port = _dns_server(server)
        except ValueError:
            return Probe(False, None, "DNS server: enter an IP address, e.g. 8.8.8.8")
        res.nameservers, res.port = [host], port
    res.timeout = res.lifetime = timeout
    via = f" (from {server})" if server else ""
    t0 = time.perf_counter()
    try:
        ans = res.resolve(name, rtype, raise_on_no_answer=True, search=False)
    except dns.resolver.NXDOMAIN:
        return Probe(False, _ms(t0), f"{name} does not exist (NXDOMAIN){via}")
    except dns.resolver.NoAnswer:
        return Probe(False, _ms(t0), f"No {rtype} record for {name}{via}")
    except dns.resolver.NoNameservers as e:
        return Probe(False, None, f"DNS server refused or failed the query (SERVFAIL){via}" if server else f"No DNS server answered: {str(e)[:150]}")
    except dns.resolver.LifetimeTimeout:
        return Probe(False, None, f"No answer within {c['timeout_secs']} s{via}")
    except dns.exception.DNSException as e:
        return Probe(False, None, f"DNS error: {str(e)[:180] or e.__class__.__name__}")
    ms = _ms(t0)
    answers = [_dns_text(rr) for rr in ans]
    shown = ", ".join(answers[:5]) + (f" +{len(answers) - 5} more" if len(answers) > 5 else "")
    expect = (c.get("keyword") or "").strip()
    if expect and not any(expect.lower().rstrip(".") in a.lower() for a in answers):
        return Probe(False, ms, f"{rtype} answers are {shown}, but none is \"{expect}\"{via}")
    return Probe(True, ms, f"{rtype} {shown}{via}")


def probe(c: dict, now: datetime | None = None) -> Probe:
    """Run one check (a plain dict of its settings). Never raises."""
    now = now or utcnow()
    try:
        if c["kind"] == "tcp":
            host, port = split_host_port(c["target"], None)
            return probe_tcp(host, port, c["timeout_secs"])
        if c["kind"] == "rtsp":
            return probe_rtsp(c["target"], c["timeout_secs"])
        if c["kind"] == "ssl":
            return probe_ssl(c["target"], c["timeout_secs"], c["verify_tls"], c["cert_warn_days"], now)
        if c["kind"] == "http":
            return probe_http(c, now)
        if c["kind"] == "ping":
            return probe_ping(c["target"].strip(), c["timeout_secs"])
        if c["kind"] == "dns":
            return probe_dns(c)
        return Probe(False, None, f"Unknown check type {c['kind']}")
    except ValueError as e:
        return Probe(False, None, str(e))
    except Exception as e:  # a bug in one probe must not stop the runner
        log.exception("check %s failed unexpectedly", c.get("name"))
        return Probe(False, None, f"Check error: {e.__class__.__name__}")


# ── applying results ─────────────────────────────────────────────────────────

def as_dict(c: EndpointCheck) -> dict:
    return {k: getattr(c, k) for k in ("id", "name", "kind", "target", "timeout_secs", "expected_status", "keyword",
                                        "verify_tls", "cert_warn_days", "dns_record_type", "dns_server")}


def apply(db: Session, c: EndpointCheck, p: Probe, now: datetime) -> None:
    if p.ok:
        c.consecutive_failures = 0
        status = "warning" if p.cert_warning else "up"
        message = f"{p.message} · {p.cert_warning}" if p.cert_warning else p.message
    else:
        c.consecutive_failures = (c.consecutive_failures or 0) + 1
        down = c.consecutive_failures >= max(1, c.fail_threshold or 1)
        status = "down" if down else "warning"
        message = p.message if down else f"{p.message} (failure {c.consecutive_failures} of {c.fail_threshold}, confirming)"
    if status != c.status:
        c.last_change_at = now
    c.status, c.last_message, c.last_checked_at = status, message[:1000], now
    c.last_latency_ms = p.latency_ms
    if p.cert_expires_at is not None:
        c.cert_expires_at = p.cert_expires_at
    c.packet_loss = p.packet_loss
    db.add(EndpointCheckResult(check_id=c.id, ts=now, ok=p.ok, status=status, latency_ms=p.latency_ms, message=message[:500]))


def due(db: Session, now: datetime, limit: int = 64) -> list[EndpointCheck]:
    rows = db.scalars(select(EndpointCheck).where(EndpointCheck.enabled.is_(True))).all()
    out = [c for c in rows if c.last_checked_at is None
           or _aware(c.last_checked_at) + timedelta(seconds=c.interval_secs) <= now + timedelta(seconds=1)]
    out.sort(key=lambda c: _aware(c.last_checked_at) or datetime.min.replace(tzinfo=timezone.utc))
    return out[:limit]


def run_now(db: Session, checks: list[EndpointCheck], pool: ThreadPoolExecutor | None = None) -> None:
    """Probe the given checks in parallel (network only), then record the results."""
    if not checks:
        return
    now = utcnow()
    specs = [as_dict(c) for c in checks]
    if pool is None:
        with ThreadPoolExecutor(max_workers=min(16, len(specs))) as ex:
            probes = list(ex.map(lambda s: probe(s, now), specs))
    else:
        probes = list(pool.map(lambda s: probe(s, now), specs))
    for c, p in zip(checks, probes):
        apply(db, c, p, now)


PURGE_BATCH = 20000


def _delete_before(db: Session, model, cutoff: datetime) -> int:
    """Delete rows older than `cutoff` in batches, committing each, so a large
    backlog (first run, shorter retention) never becomes one huge transaction."""
    n = 0
    while True:
        ids = select(model.id).where(model.ts < cutoff).limit(PURGE_BATCH).scalar_subquery()
        got = db.execute(delete(model).where(model.id.in_(ids))).rowcount or 0
        db.commit()
        n += got
        if got < PURGE_BATCH:
            return n


def purge(db: Session, now: datetime) -> int:
    row = db.execute(text("SELECT value FROM app_settings WHERE key = 'data_retention_days'")).scalar()
    try:
        days = max(1, int(row or 7))
    except ValueError:
        days = 7
    cutoff = now - timedelta(days=days)
    from app.models.backup import BackupRun  # noqa: PLC0415
    from app.models.dbhealth import DbSample  # noqa: PLC0415
    from app.models.log import LogEntry  # noqa: PLC0415
    from app.models.network import SnmpSample  # noqa: PLC0415
    n = _delete_before(db, EndpointCheckResult, cutoff)
    n += _delete_before(db, LogEntry, cutoff)                       # agent logs follow the same retention
    # Database-health and SNMP trend samples: purged here too, so they don't
    # depend on the platform's metric purge being switched on.
    n += _delete_before(db, DbSample, cutoff)
    n += _delete_before(db, SnmpSample, cutoff)
    # Backup history is short and useful for longer: keep at least 30 days.
    n += _delete_before(db, BackupRun, now - timedelta(days=max(days, 30)))
    return n


def tick(session_factory, pool: ThreadPoolExecutor, state: dict) -> int:
    now = utcnow()
    with session_factory() as db:
        checks = due(db, now)
        db.commit()        # end the read transaction: don't hold a pooled connection idle through the probes
        run_now(db, checks, pool)
        if now - state.get("purged", datetime.min.replace(tzinfo=timezone.utc)) > timedelta(hours=1):
            n = purge(db, now)
            state["purged"] = now
            if n:
                log.info("Purged %s old check results and log entries", n)
        db.commit()
    return len(checks)


class CheckRunner(threading.Thread):
    """Background loop; holds a Postgres advisory lock so only one runs."""

    def __init__(self, engine, session_factory):
        super().__init__(name="endpoint-checks", daemon=True)
        self.engine, self.session_factory = engine, session_factory
        self.stop_event = threading.Event()

    def run(self):
        lock_conn, state = None, {}
        with ThreadPoolExecutor(max_workers=16, thread_name_prefix="check") as pool:
            while not self.stop_event.is_set():
                try:
                    if lock_conn is None:
                        lock_conn = lock_connection(self.engine)
                        cur = lock_conn.cursor()
                        cur.execute("SELECT pg_try_advisory_lock(%s)", (RUNNER_LOCK_ID,))
                        got = cur.fetchone()[0]
                        lock_conn.commit()
                        if not got:
                            lock_conn.close()
                            lock_conn = None
                            self.stop_event.wait(60)      # another worker runs the checks
                            continue
                        log.info("Endpoint checks started")
                    tick(self.session_factory, pool, state)
                except Exception:
                    log.exception("Endpoint check cycle failed")
                    if lock_conn is not None:
                        try:
                            lock_conn.close()
                        except Exception:
                            pass
                        lock_conn = None
                self.stop_event.wait(TICK_SECS)
        if lock_conn is not None:
            lock_conn.close()


__all__ = ["CheckRunner", "probe", "run_now", "split_host_port", "status_matches", "validate_expected"]
