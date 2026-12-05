"""
Virtualization sources for Infrastructure → Virtual machines. Read-only API calls over httpx:

  Proxmox VE      Authorization: PVEAPIToken=user@realm!tokenid=secret   (https://host:8006/api2/json)
                    GET /version, /nodes, /cluster/resources?type=vm
  VMware vCenter  vSphere Automation REST: POST /api/session (basic auth) → vmware-api-session-id
                    GET /api/vcenter/host, /api/vcenter/vm, /api/vcenter/vm?hosts=… ; DELETE /api/session
                  vSphere 6.7 (no /api): /rest/com/vmware/cis/session, /rest/vcenter/host, /rest/vcenter/vm
  Kubernetes      Authorization: Bearer <read-only ServiceAccount token>
                    GET /version, /api/v1/nodes, /api/v1/pods, /apis/apps/v1/deployments,
                        /apis/metrics.k8s.io/v1beta1/nodes (optional: skipped when not installed)

Built from the official API docs and checked with fake responses only — not yet
verified against real servers (the UI says so).

Each source keeps one JSON snapshot of what its last good sync found:
  proxmox / vmware   {"version", "hosts": [...], "vms": [...]}
  kubernetes         {"version", "nodes": [...], "pods": {counts}, "unhealthy_pods": [...],
                      "deployments": [...], "metrics": bool}
A failed sync keeps the previous snapshot and sets status "down" + last_error.
"""
import logging
import re
import ssl
import threading
import time
from datetime import datetime, timezone

import httpx
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.db import lock_connection
from app.models.virtualization import KIND_LABELS, VirtSource
from app.services import notify

log = logging.getLogger("virtualization")

RUNNER_LOCK_ID = 74210601
TICK_SECS = 30
TIMEOUT = httpx.Timeout(20.0, connect=8.0)
MAX_HOST_LOOKUPS = 50          # vCenter: per-host VM lists to learn where each VM runs
MAX_UNHEALTHY_PODS = 500
MAX_DEPLOYMENTS = 3000
GIB = 1024 ** 3
BAD_WAIT_REASONS = {"CrashLoopBackOff", "ImagePullBackOff", "ErrImagePull", "CreateContainerConfigError",
                    "CreateContainerError", "InvalidImageName", "RunContainerError"}


class VirtError(Exception):
    pass


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


# ═══════════════════════ HTTP ═══════════════════════

def base_url(kind: str, url: str) -> str:
    u = (url or "").strip().rstrip("/")
    if kind == "proxmox":
        u = re.sub(r"/api2/json$", "", u)
    elif kind == "vmware":
        u = re.sub(r"/(api|rest|ui)$", "", u)
    return u


def make_client(url: str, verify_tls: bool = True, ca_cert: str = "", headers: dict | None = None,
                transport: httpx.BaseTransport | None = None, auth=None) -> httpx.Client:
    if not verify_tls:
        verify: bool | ssl.SSLContext = False
    elif ca_cert.strip():
        try:
            verify = ssl.create_default_context(cadata=ca_cert.strip())
        except (ssl.SSLError, ValueError) as e:
            raise VirtError(f"The CA certificate can't be read ({e}). Paste the PEM text (-----BEGIN CERTIFICATE-----…).") from e
    else:
        verify = True
    kw = {"transport": transport} if transport is not None else {"verify": verify}
    return httpx.Client(base_url=url, headers=headers or {}, timeout=TIMEOUT, auth=auth, follow_redirects=False, **kw)


def _get(c: httpx.Client, path: str, params: dict | None = None, what: str = "") -> httpx.Response:
    try:
        return c.get(path, params=params)
    except httpx.ConnectError as e:
        msg = str(e)
        if "CERTIFICATE_VERIFY_FAILED" in msg or "certificate" in msg.lower():
            raise VirtError("Certificate check failed (self-signed?). Add the CA certificate or turn on "
                            "\"Skip certificate check\".") from e
        raise VirtError(f"Can't connect to {c.base_url}: {msg or type(e).__name__}") from e
    except httpx.TimeoutException as e:
        raise VirtError(f"No answer from {c.base_url} in time{f' ({what})' if what else ''}.") from e
    except httpx.HTTPError as e:
        raise VirtError(f"{type(e).__name__}: {e}") from e


def _check(r: httpx.Response, what: str) -> None:
    if r.status_code in (401, 403):
        raise VirtError(f"The server rejected the credentials for {what} (HTTP {r.status_code}). "
                        "Check the token / user and its read permissions.")
    if r.status_code >= 400:
        body = (r.text or "")[:200].strip()
        raise VirtError(f"{what}: HTTP {r.status_code}{f' — {body}' if body else ''}")


def _json(r: httpx.Response, what: str):
    try:
        return r.json()
    except ValueError as e:
        raise VirtError(f"{what}: the answer isn't JSON (wrong URL?).") from e


def _gb(v) -> float | None:
    try:
        return None if v is None else round(float(v) / GIB, 2)
    except (TypeError, ValueError):
        return None


def _pct(v) -> float | None:
    """Fraction (0..1) → percent."""
    try:
        return None if v is None else round(float(v) * 100, 1)
    except (TypeError, ValueError):
        return None


# ═══════════════════════ Proxmox VE ═══════════════════════

def collect_proxmox(url: str, creds: dict, verify_tls: bool = True, ca_cert: str = "", transport=None) -> dict:
    token_id, secret = (creds.get("token_id") or "").strip(), (creds.get("secret") or "").strip()
    if not token_id or not secret:
        raise VirtError("Enter the API token ID (user@realm!tokenid) and its secret.")
    hdr = {"Authorization": f"PVEAPIToken={token_id}={secret}"}
    errors: list[str] = []
    with make_client(f"{base_url('proxmox', url)}/api2/json", verify_tls, ca_cert, hdr, transport) as c:
        r = _get(c, "/nodes", what="nodes")
        _check(r, "Proxmox nodes")
        nodes = (_json(r, "Proxmox nodes") or {}).get("data") or []
        r = _get(c, "/cluster/resources", {"type": "vm"}, what="VMs")
        _check(r, "Proxmox VMs")
        res = (_json(r, "Proxmox VMs") or {}).get("data") or []
        version = ""
        try:
            r = _get(c, "/version")
            if r.status_code == 200:
                version = ((r.json() or {}).get("data") or {}).get("version") or ""
        except (VirtError, ValueError) as e:
            errors.append(f"version: {e}")
    hosts = [{"name": n.get("node") or "", "status": "online" if n.get("status") == "online" else (n.get("status") or "unknown"),
              "cpu_percent": _pct(n.get("cpu")), "cpus": n.get("maxcpu"),
              "mem_used_gb": _gb(n.get("mem")), "mem_total_gb": _gb(n.get("maxmem")), "uptime_s": n.get("uptime")}
             for n in nodes]
    vms = []
    for v in res:
        if v.get("template") in (1, "1", True):
            continue
        typ = v.get("type") or ("lxc" if str(v.get("id", "")).startswith("lxc/") else "qemu")
        vms.append({"id": str(v.get("id") or f"{typ}/{v.get('vmid')}"), "vmid": v.get("vmid"),
                    "name": v.get("name") or f"VM {v.get('vmid')}", "host": v.get("node") or "",
                    "status": v.get("status") or "unknown", "type": typ, "vcpus": v.get("maxcpu"),
                    "cpu_percent": _pct(v.get("cpu")) if v.get("status") == "running" else None,
                    "mem_used_gb": _gb(v.get("mem")), "memory_gb": _gb(v.get("maxmem")),
                    "disk_gb": _gb(v.get("maxdisk")), "disk_used_gb": _gb(v.get("disk")), "uptime_s": v.get("uptime")})
    return {"snapshot": {"version": f"Proxmox VE {version}".strip(), "hosts": hosts, "vms": vms}, "errors": errors}


# ═══════════════════════ VMware vCenter ═══════════════════════

VM_POWER = {"POWERED_ON": "running", "POWERED_OFF": "stopped", "SUSPENDED": "suspended"}


def _vc_list(data):
    """/api returns a list; /rest wraps it in {"value": [...]}."""
    if isinstance(data, dict):
        data = data.get("value")
    return data if isinstance(data, list) else []


def collect_vmware(url: str, creds: dict, verify_tls: bool = True, ca_cert: str = "", transport=None) -> dict:
    user, pw = (creds.get("username") or "").strip(), creds.get("password") or ""
    if not user or not pw:
        raise VirtError("Enter the vCenter user name and password.")
    errors: list[str] = []
    with make_client(base_url("vmware", url), verify_tls, ca_cert, None, transport) as c:
        try:
            r = c.post("/api/session", auth=(user, pw))
            legacy = r.status_code == 404
            if legacy:                                         # vSphere 6.7: only the /rest API
                r = c.post("/rest/com/vmware/cis/session", auth=(user, pw))
        except httpx.ConnectError as e:
            if "certificate" in str(e).lower():
                raise VirtError("Certificate check failed (self-signed?). Add the CA certificate or turn on "
                                "\"Skip certificate check\".") from e
            raise VirtError(f"Can't connect to {c.base_url}: {e}") from e
        except httpx.HTTPError as e:
            raise VirtError(f"Can't reach vCenter: {type(e).__name__}: {e}") from e
        _check(r, "vCenter sign-in")
        sid = _json(r, "vCenter sign-in")
        sid = sid.get("value") if isinstance(sid, dict) else sid
        if not isinstance(sid, str) or not sid:
            raise VirtError("vCenter didn't return a session id.")
        c.headers["vmware-api-session-id"] = sid
        p = "/rest/vcenter" if legacy else "/api/vcenter"
        hosts_flt = "filter.hosts" if legacy else "hosts"
        try:
            r = _get(c, f"{p}/vm", what="VMs")
            _check(r, "vCenter VMs")
            raw_vms = _vc_list(_json(r, "vCenter VMs"))
            raw_hosts = []
            r = _get(c, f"{p}/host", what="hosts")
            if r.status_code < 400:
                raw_hosts = _vc_list(_json(r, "vCenter hosts"))
            else:
                errors.append(f"hosts: HTTP {r.status_code}")
            where: dict[str, str] = {}
            for h in raw_hosts[:MAX_HOST_LOOKUPS]:
                try:
                    r = _get(c, f"{p}/vm", {hosts_flt: h.get("host")})
                    if r.status_code < 400:
                        for v in _vc_list(r.json()):
                            where[v.get("vm")] = h.get("name") or h.get("host") or ""
                except (VirtError, ValueError) as e:
                    errors.append(f"VMs on {h.get('name')}: {e}")
                    break
        finally:
            try:
                c.delete("/rest/com/vmware/cis/session" if legacy else "/api/session")
            except httpx.HTTPError:
                pass
    hosts = [{"name": h.get("name") or h.get("host") or "", "id": h.get("host"),
              "status": "online" if h.get("connection_state") == "CONNECTED" and h.get("power_state", "POWERED_ON") == "POWERED_ON"
              else (h.get("connection_state") or "unknown").lower().replace("_", " "),
              "connection_state": h.get("connection_state"), "power_state": h.get("power_state")}
             for h in raw_hosts]
    vms = [{"id": v.get("vm") or "", "name": v.get("name") or v.get("vm") or "", "host": where.get(v.get("vm"), ""),
            "status": VM_POWER.get(v.get("power_state"), (v.get("power_state") or "unknown").lower()), "type": "vm",
            "vcpus": v.get("cpu_count"),
            "memory_gb": round(v["memory_size_MiB"] / 1024, 2) if isinstance(v.get("memory_size_MiB"), (int, float)) else None}
           for v in raw_vms]
    return {"snapshot": {"version": "vSphere 6.7 (REST)" if legacy else "vSphere", "hosts": hosts, "vms": vms}, "errors": errors}


# ═══════════════════════ Kubernetes ═══════════════════════

_QTY = re.compile(r"^([0-9.]+(?:e[0-9]+)?)([a-zA-Z]*)$")
_SUFFIX = {"": 1, "n": 1e-9, "u": 1e-6, "m": 1e-3, "k": 1e3, "M": 1e6, "G": 1e9, "T": 1e12, "P": 1e15, "E": 1e18,
           "Ki": 1024, "Mi": 1024 ** 2, "Gi": 1024 ** 3, "Ti": 1024 ** 4, "Pi": 1024 ** 5, "Ei": 1024 ** 6}


def quantity(v) -> float | None:
    """Kubernetes resource quantity → number ("3800m" → 3.8, "16Gi" → 17179869184)."""
    if v is None:
        return None
    m = _QTY.match(str(v).strip())
    if not m or m.group(2) not in _SUFFIX:
        return None
    try:
        return float(m.group(1)) * _SUFFIX[m.group(2)]
    except ValueError:
        return None


def _list_all(c: httpx.Client, path: str, what: str) -> list[dict]:
    items, cont = [], None
    for _ in range(100):                                   # at most 50 000 objects
        params = {"limit": 500}
        if cont:
            params["continue"] = cont
        r = _get(c, path, params, what=what)
        _check(r, f"Kubernetes {what}")
        data = _json(r, f"Kubernetes {what}") or {}
        items += data.get("items") or []
        cont = (data.get("metadata") or {}).get("continue")
        if not cont:
            break
    return items


def _node(n: dict) -> dict:
    meta, st = n.get("metadata") or {}, n.get("status") or {}
    ready = next((c for c in st.get("conditions") or [] if c.get("type") == "Ready"), None)
    cap, alloc = st.get("capacity") or {}, st.get("allocatable") or {}
    labels = meta.get("labels") or {}
    roles = sorted(k.split("/", 1)[1] for k in labels if k.startswith("node-role.kubernetes.io/") and "/" in k) or ["worker"]
    mem_c, mem_a = quantity(cap.get("memory")), quantity(alloc.get("memory"))
    return {"name": meta.get("name") or "", "ready": bool(ready and ready.get("status") == "True"),
            "ready_reason": "" if ready and ready.get("status") == "True" else
            ((ready or {}).get("reason") or (ready or {}).get("message") or "No Ready condition"),
            "unschedulable": bool((n.get("spec") or {}).get("unschedulable")),
            "roles": [r for r in roles if r], "kubelet": (st.get("nodeInfo") or {}).get("kubeletVersion") or "",
            "cpu_capacity": quantity(cap.get("cpu")), "cpu_allocatable": quantity(alloc.get("cpu")),
            "mem_capacity_gb": round(mem_c / GIB, 2) if mem_c else None,
            "mem_allocatable_gb": round(mem_a / GIB, 2) if mem_a else None,
            "cpu_usage": None, "mem_usage_gb": None}


def _pod_problem(p: dict) -> tuple[str, int]:
    """("" if healthy else why, restarts)."""
    st = p.get("status") or {}
    phase = st.get("phase") or "Unknown"
    cs = st.get("containerStatuses") or []
    restarts = sum(int(c.get("restartCount") or 0) for c in cs)
    if phase == "Succeeded":
        return "", restarts
    for c in cs + (st.get("initContainerStatuses") or []):
        w = (c.get("state") or {}).get("waiting") or {}
        if w.get("reason") in BAD_WAIT_REASONS:
            return w["reason"], restarts
        t = (c.get("state") or {}).get("terminated") or {}
        if t and t.get("reason") not in (None, "Completed") and phase != "Running":
            return t.get("reason") or "Terminated", restarts
    if phase in ("Pending", "Failed", "Unknown"):
        return st.get("reason") or phase, restarts
    if phase == "Running" and cs and not all(c.get("ready") for c in cs):
        return "Not ready", restarts
    return "", restarts


def collect_kubernetes(url: str, creds: dict, verify_tls: bool = True, ca_cert: str = "", transport=None) -> dict:
    token = (creds.get("token") or "").strip()
    if not token:
        raise VirtError("Enter the ServiceAccount token.")
    errors: list[str] = []
    with make_client(base_url("kubernetes", url), verify_tls, ca_cert, {"Authorization": f"Bearer {token}"}, transport) as c:
        raw_nodes = _list_all(c, "/api/v1/nodes", "nodes")
        nodes = [_node(n) for n in raw_nodes]
        version = ""
        try:
            r = _get(c, "/version")
            if r.status_code == 200:
                version = (r.json() or {}).get("gitVersion") or ""
        except (VirtError, ValueError):
            pass
        pods = {"total": 0, "running": 0, "pending": 0, "failed": 0, "succeeded": 0, "unhealthy": 0}
        unhealthy = []
        try:
            for p in _list_all(c, "/api/v1/pods", "pods"):
                meta, st = p.get("metadata") or {}, p.get("status") or {}
                phase = (st.get("phase") or "Unknown").lower()
                pods["total"] += 1
                if phase in pods:
                    pods[phase] += 1
                why, restarts = _pod_problem(p)
                if why:
                    pods["unhealthy"] += 1
                    if len(unhealthy) < MAX_UNHEALTHY_PODS:
                        unhealthy.append({"namespace": meta.get("namespace") or "", "name": meta.get("name") or "",
                                          "phase": st.get("phase") or "Unknown", "reason": why, "restarts": restarts,
                                          "node": (p.get("spec") or {}).get("nodeName") or ""})
        except VirtError as e:
            errors.append(f"pods: {e}")
            pods = None
        deployments = []
        try:
            for d in _list_all(c, "/apis/apps/v1/deployments", "deployments")[:MAX_DEPLOYMENTS]:
                meta, spec, st = d.get("metadata") or {}, d.get("spec") or {}, d.get("status") or {}
                desired = spec.get("replicas")
                deployments.append({"namespace": meta.get("namespace") or "", "name": meta.get("name") or "",
                                    "desired": 1 if desired is None else int(desired),
                                    "available": int(st.get("availableReplicas") or 0),
                                    "ready": int(st.get("readyReplicas") or 0),
                                    "updated": int(st.get("updatedReplicas") or 0)})
        except VirtError as e:
            errors.append(f"deployments: {e}")
            deployments = None
        metrics = False
        try:
            r = _get(c, "/apis/metrics.k8s.io/v1beta1/nodes")
            if r.status_code == 200:                       # 404 / 503: metrics-server not installed — fine
                by = {n["name"]: n for n in nodes}
                for m in (r.json() or {}).get("items") or []:
                    n = by.get((m.get("metadata") or {}).get("name"))
                    if n is None:
                        continue
                    u = m.get("usage") or {}
                    cpu, mem = quantity(u.get("cpu")), quantity(u.get("memory"))
                    n["cpu_usage"] = round(cpu, 2) if cpu is not None else None
                    n["mem_usage_gb"] = round(mem / GIB, 2) if mem is not None else None
                metrics = True
        except (VirtError, ValueError):
            pass
    return {"snapshot": {"version": version, "nodes": nodes, "pods": pods, "unhealthy_pods": unhealthy,
                         "deployments": deployments, "metrics": metrics}, "errors": errors}


COLLECTORS = {"proxmox": collect_proxmox, "vmware": collect_vmware, "kubernetes": collect_kubernetes}


def collect(kind: str, url: str, creds: dict, verify_tls: bool = True, ca_cert: str = "", transport=None) -> dict:
    fn = COLLECTORS.get(kind)
    if fn is None:
        raise VirtError(f"Unknown source type: {kind}")
    return fn(url, creds, verify_tls, ca_cert, transport)


# ═══════════════════════ sync ═══════════════════════

def sync(db: Session, src: VirtSource, collector=collect) -> VirtSource:
    """Read one source now and store the result (also used by "Sync now")."""
    t0 = time.perf_counter()
    now = utcnow()
    try:
        creds = notify.decrypt_config(src.config_enc)
        result = collector(src.kind, src.url, creds, src.verify_tls, src.ca_cert or "")
        old = src.snapshot or {}
        snap = dict(result["snapshot"])
        for k in ("pods", "deployments"):                  # a part that failed keeps its last value
            if k in snap and snap[k] is None:
                snap[k] = old.get(k)
        src.snapshot = snap
        src.status = "partial" if result["errors"] else "ok"
        src.last_error = "; ".join(result["errors"])[:2000]
        src.last_ok_at = now
    except (VirtError, notify.ChannelConfigError) as e:
        src.status, src.last_error = "down", str(e)[:2000]
    except Exception as e:                                 # keep the old snapshot
        log.warning("virtualization sync %s failed: %s", src.name, e)
        src.status, src.last_error = "down", f"{type(e).__name__}: {e}"[:2000]
    src.last_sync_at = now
    src.last_sync_ms = round((time.perf_counter() - t0) * 1000, 1)
    return src


def due(db: Session, now: datetime) -> list[VirtSource]:
    out = []
    for s in db.scalars(select(VirtSource).where(VirtSource.enabled.is_(True))):
        last = s.last_sync_at
        if last is not None and last.tzinfo is None:
            last = last.replace(tzinfo=timezone.utc)
        if last is None or (now - last).total_seconds() >= (s.sync_secs or 300):
            out.append(s)
    return out


def tick(session_factory) -> int:
    with session_factory() as db:
        ids = [s.id for s in due(db, utcnow())]
    for sid in ids:                                        # one transaction per source
        with session_factory() as db:
            src = db.get(VirtSource, sid)
            if src is not None:
                sync(db, src)
                db.commit()
    return len(ids)


class VirtRunner(threading.Thread):
    """Background loop; holds a Postgres advisory lock so only one runs per deployment."""

    def __init__(self, engine, session_factory):
        super().__init__(name="virtualization", daemon=True)
        self.engine, self.session_factory = engine, session_factory
        self.stop_event = threading.Event()

    def run(self):
        lock_conn = None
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
                        self.stop_event.wait(60)
                        continue
                    log.info("Virtualization collector started")
                tick(self.session_factory)
            except Exception:
                log.exception("Virtualization sync cycle failed")
                if lock_conn is not None:
                    try:
                        lock_conn.close()
                    except Exception:
                        pass
                    lock_conn = None
            self.stop_event.wait(TICK_SECS)
        if lock_conn is not None:
            lock_conn.close()


# ═══════════════════════ for GET /api/vms ═══════════════════════

def vm_rows(db: Session) -> list[dict]:
    """Hypervisor VMs in the /api/vms row shape (source = proxmox | vmware)."""
    out = []
    for s in db.scalars(select(VirtSource).where(VirtSource.enabled.is_(True), VirtSource.kind.in_(("proxmox", "vmware")))
                        .order_by(VirtSource.name)):
        for v in (s.snapshot or {}).get("vms") or []:
            st = v.get("status") or "unknown"
            if s.kind == "proxmox":
                platform = f"Proxmox VE · {'LXC container' if v.get('type') == 'lxc' else 'VM'}"
            else:
                platform = "VMware vSphere"
            out.append({"source": s.kind, "id": f"{s.id}:{v.get('id')}", "name": v.get("name") or "",
                        "location": f"{s.name}{' · ' + v['host'] if v.get('host') else ''}", "platform": platform,
                        "state": st, "health": "ok" if st == "running" else "stopped" if st in ("stopped", "suspended", "paused") else "unknown",
                        "vcpus": v.get("vcpus"), "memory_gb": v.get("memory_gb"), "os": None,
                        "cpu_percent": v.get("cpu_percent"), "link": "/vms", "source_name": s.name,
                        "stale": s.status == "down"})
    return out


def kind_label(kind: str) -> str:
    return KIND_LABELS.get(kind, kind)
