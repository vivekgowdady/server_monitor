"""Virtualization sources: Proxmox VE, VMware vCenter, Kubernetes — against fake HTTP answers (httpx.MockTransport)."""
import json
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import httpx
import pytest
from cryptography.fernet import Fernet
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.api import virtualization as api
from app.api.deps import current_user
from app.core.db import get_db
from app.models import virtualization as _virt_models  # noqa: F401  (table for create_all)
from app.models.user import User
from app.models.virtualization import VirtSource
from app.services import notify
from app.services import virtualization as svc
from app.services.virt_incidents import collect_virtualization
from tests.conftest import HDR
from tests.test_auth import login


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    monkeypatch.setenv("SETTINGS_ENCRYPTION_KEY", Fernet.generate_key().decode())


def _transport(routes: dict, seen: list | None = None):
    """routes: {(method, path): (status, json) or callable(request) -> Response}"""
    def handler(req: httpx.Request) -> httpx.Response:
        if seen is not None:
            seen.append(req)
        r = routes.get((req.method, req.url.path))
        if r is None:
            return httpx.Response(404, json={"message": "not found"})
        if callable(r):
            return r(req)
        return httpx.Response(r[0], json=r[1])
    return httpx.MockTransport(handler)


# ── Proxmox VE ──

PVE = {
    ("GET", "/api2/json/nodes"): (200, {"data": [
        {"node": "pve1", "status": "online", "cpu": 0.125, "maxcpu": 16, "mem": 8 * 2**30, "maxmem": 64 * 2**30, "uptime": 3600},
        {"node": "pve2", "status": "offline"}]}),
    ("GET", "/api2/json/cluster/resources"): (200, {"data": [
        {"id": "qemu/100", "vmid": 100, "name": "web", "node": "pve1", "status": "running", "cpu": 0.5, "maxcpu": 4,
         "mem": 2**30, "maxmem": 4 * 2**30, "disk": 0, "maxdisk": 32 * 2**30, "uptime": 99, "type": "qemu"},
        {"id": "lxc/101", "vmid": 101, "name": "dns", "node": "pve1", "status": "stopped", "maxcpu": 1, "maxmem": 2**29, "type": "lxc"},
        {"id": "qemu/9000", "vmid": 9000, "name": "tmpl", "node": "pve1", "status": "stopped", "template": 1, "type": "qemu"}]}),
    ("GET", "/api2/json/version"): (200, {"data": {"version": "8.2.4"}}),
}


def test_proxmox_collect():
    seen = []
    out = svc.collect("proxmox", "https://pve.lan:8006/", {"token_id": "mon@pve!ip", "secret": "abc-123"},
                      transport=_transport(PVE, seen))
    snap = out["snapshot"]
    assert seen[0].headers["Authorization"] == "PVEAPIToken=mon@pve!ip=abc-123"
    assert any(r.url.params.get("type") == "vm" for r in seen)
    assert snap["version"] == "Proxmox VE 8.2.4" and out["errors"] == []
    h = {x["name"]: x for x in snap["hosts"]}
    assert h["pve1"]["cpu_percent"] == 12.5 and h["pve1"]["mem_total_gb"] == 64 and h["pve2"]["status"] == "offline"
    vms = {v["name"]: v for v in snap["vms"]}
    assert set(vms) == {"web", "dns"}                                  # templates skipped
    assert vms["web"]["cpu_percent"] == 50.0 and vms["web"]["memory_gb"] == 4 and vms["web"]["vcpus"] == 4
    assert vms["dns"]["type"] == "lxc" and vms["dns"]["status"] == "stopped" and vms["dns"]["cpu_percent"] is None


def test_proxmox_bad_token_and_url_with_api_path():
    routes = {("GET", "/api2/json/nodes"): (401, {"data": None})}
    with pytest.raises(svc.VirtError, match="rejected the credentials"):
        svc.collect("proxmox", "https://pve.lan:8006/api2/json", {"token_id": "a@pve!b", "secret": "x"},
                    transport=_transport(routes))
    with pytest.raises(svc.VirtError, match="token"):
        svc.collect("proxmox", "https://pve.lan:8006", {"token_id": "", "secret": ""}, transport=_transport({}))


def test_certificate_error_is_explained():
    def boom(req):
        raise httpx.ConnectError("[SSL: CERTIFICATE_VERIFY_FAILED] certificate verify failed: self-signed certificate")
    with pytest.raises(svc.VirtError, match="Skip certificate check"):
        svc.collect("proxmox", "https://pve.lan:8006", {"token_id": "a@pve!b", "secret": "x"},
                    transport=httpx.MockTransport(boom))


def test_bad_ca_cert():
    with pytest.raises(svc.VirtError, match="CA certificate"):
        svc.make_client("https://k8s:6443", True, "not a pem")


# ── VMware vCenter ──

def _vc_routes(prefix: str, wrap):
    def session(req):
        assert req.headers["Authorization"].startswith("Basic ")
        return httpx.Response(201 if prefix == "/api" else 200, json=wrap("sid-123"))

    def vms(req):
        assert req.headers["vmware-api-session-id"] == "sid-123"
        host = req.url.params.get("hosts") or req.url.params.get("filter.hosts")
        all_vms = [{"vm": "vm-1", "name": "app01", "power_state": "POWERED_ON", "cpu_count": 2, "memory_size_MiB": 4096},
                   {"vm": "vm-2", "name": "db01", "power_state": "POWERED_OFF", "cpu_count": 8, "memory_size_MiB": 32768}]
        return httpx.Response(200, json=wrap([v for v in all_vms if not host or (host == "host-9") == (v["vm"] == "vm-1")]))

    sess = "/api/session" if prefix == "/api" else "/rest/com/vmware/cis/session"
    return {("POST", sess): session, ("DELETE", sess): (200, None),
            ("GET", f"{prefix}/vcenter/vm"): vms,
            ("GET", f"{prefix}/vcenter/host"): (200, wrap([
                {"host": "host-9", "name": "esx1.lan", "connection_state": "CONNECTED", "power_state": "POWERED_ON"},
                {"host": "host-10", "name": "esx2.lan", "connection_state": "NOT_RESPONDING", "power_state": "POWERED_ON"}]))}


@pytest.mark.parametrize("prefix,wrap,version", [("/api", lambda v: v, "vSphere"),
                                                  ("/rest", lambda v: {"value": v}, "vSphere 6.7 (REST)")])
def test_vmware_collect(prefix, wrap, version):
    seen = []
    out = svc.collect("vmware", "https://vc.lan/", {"username": "ro@vsphere.local", "password": "pw"},
                      transport=_transport(_vc_routes(prefix, wrap), seen))
    snap = out["snapshot"]
    assert snap["version"] == version
    vms = {v["name"]: v for v in snap["vms"]}
    assert vms["app01"]["status"] == "running" and vms["app01"]["memory_gb"] == 4 and vms["app01"]["host"] == "esx1.lan"
    assert vms["db01"]["status"] == "stopped" and vms["db01"]["host"] == "esx2.lan"
    h = {x["name"]: x for x in snap["hosts"]}
    assert h["esx1.lan"]["status"] == "online" and h["esx2.lan"]["status"] == "not responding"
    assert seen[-1].method == "DELETE"                                  # session closed


def test_vmware_bad_password():
    routes = {("POST", "/api/session"): (401, {"error_type": "UNAUTHENTICATED"})}
    with pytest.raises(svc.VirtError, match="rejected the credentials"):
        svc.collect("vmware", "https://vc.lan", {"username": "u", "password": "p"}, transport=_transport(routes))


# ── Kubernetes ──

def _k8s_routes(metrics=True):
    def nodes(req):
        assert req.headers["Authorization"] == "Bearer tok"
        if req.url.params.get("continue") == "page2":
            return httpx.Response(200, json={"items": [_k8s_node("w2", False)], "metadata": {}})
        return httpx.Response(200, json={"items": [_k8s_node("cp1", True, role="control-plane")], "metadata": {"continue": "page2"}})

    pods = {"items": [
        {"metadata": {"namespace": "web", "name": "api-1"}, "spec": {"nodeName": "w2"},
         "status": {"phase": "Running", "containerStatuses": [{"ready": False, "restartCount": 12,
                                                                "state": {"waiting": {"reason": "CrashLoopBackOff"}}}]}},
        {"metadata": {"namespace": "web", "name": "api-2"}, "spec": {"nodeName": "cp1"},
         "status": {"phase": "Running", "containerStatuses": [{"ready": True, "restartCount": 0, "state": {"running": {}}}]}},
        {"metadata": {"namespace": "batch", "name": "job-1"}, "status": {"phase": "Succeeded"}},
        {"metadata": {"namespace": "web", "name": "api-3"}, "status": {"phase": "Pending", "reason": "Unschedulable"}}],
        "metadata": {}}
    deps = {"items": [
        {"metadata": {"namespace": "web", "name": "api"}, "spec": {"replicas": 3}, "status": {"availableReplicas": 1, "readyReplicas": 1}},
        {"metadata": {"namespace": "kube-system", "name": "coredns"}, "spec": {"replicas": 2}, "status": {"availableReplicas": 2}}],
        "metadata": {}}
    r = {("GET", "/api/v1/nodes"): nodes, ("GET", "/api/v1/pods"): (200, pods),
         ("GET", "/apis/apps/v1/deployments"): (200, deps), ("GET", "/version"): (200, {"gitVersion": "v1.30.2"})}
    if metrics:
        r[("GET", "/apis/metrics.k8s.io/v1beta1/nodes")] = (200, {"items": [
            {"metadata": {"name": "cp1"}, "usage": {"cpu": "250m", "memory": "2Gi"}}]})
    return r


def _k8s_node(name, ready, role=None):
    labels = {f"node-role.kubernetes.io/{role}": ""} if role else {}
    return {"metadata": {"name": name, "labels": labels},
            "status": {"conditions": [{"type": "Ready", "status": "True" if ready else "False",
                                       "reason": "KubeletReady" if ready else "KubeletNotReady"}],
                       "capacity": {"cpu": "4", "memory": "16Gi"}, "allocatable": {"cpu": "3800m", "memory": "15Gi"},
                       "nodeInfo": {"kubeletVersion": "v1.30.2"}}}


def test_quantity():
    assert svc.quantity("3800m") == pytest.approx(3.8)
    assert svc.quantity("16Gi") == 16 * 2**30
    assert svc.quantity("123456789n") == pytest.approx(0.123456789)
    assert svc.quantity("500M") == 5e8
    assert svc.quantity("2") == 2 and svc.quantity("bogus") is None and svc.quantity(None) is None


@pytest.mark.parametrize("metrics", [True, False])
def test_kubernetes_collect(metrics):
    out = svc.collect("kubernetes", "https://k8s.lan:6443", {"token": "tok"}, transport=_transport(_k8s_routes(metrics)))
    snap = out["snapshot"]
    assert out["errors"] == [] and snap["version"] == "v1.30.2" and snap["metrics"] is metrics
    nodes = {n["name"]: n for n in snap["nodes"]}                       # both pages read
    assert nodes["cp1"]["ready"] and nodes["cp1"]["roles"] == ["control-plane"] and nodes["cp1"]["cpu_allocatable"] == pytest.approx(3.8)
    assert nodes["cp1"]["mem_capacity_gb"] == 16 and nodes["cp1"]["kubelet"] == "v1.30.2"
    assert not nodes["w2"]["ready"] and nodes["w2"]["ready_reason"] == "KubeletNotReady"
    assert (nodes["cp1"]["cpu_usage"], nodes["cp1"]["mem_usage_gb"]) == ((0.25, 2.0) if metrics else (None, None))
    assert snap["pods"] == {"total": 4, "running": 2, "pending": 1, "failed": 0, "succeeded": 1, "unhealthy": 2}
    bad = {p["name"]: p for p in snap["unhealthy_pods"]}
    assert bad["api-1"]["reason"] == "CrashLoopBackOff" and bad["api-1"]["restarts"] == 12
    assert bad["api-3"]["reason"] == "Unschedulable" and "job-1" not in bad and "api-2" not in bad
    d = {x["name"]: x for x in snap["deployments"]}
    assert (d["api"]["desired"], d["api"]["available"]) == (3, 1) and d["coredns"]["available"] == 2


def test_kubernetes_forbidden_pods_is_partial():
    routes = _k8s_routes()
    routes[("GET", "/api/v1/pods")] = (403, {"message": "forbidden"})
    out = svc.collect("kubernetes", "https://k8s.lan:6443", {"token": "tok"}, transport=_transport(routes))
    assert out["snapshot"]["pods"] is None and out["errors"] and "pods" in out["errors"][0]


# ── sync ──

def _source(db_session, kind="proxmox", creds=None, **kw) -> int:
    with db_session() as s:
        src = VirtSource(name=kw.pop("name", f"{kind}-1"), kind=kind, url="https://h.lan:8006",
                         config_enc=notify.encrypt_config(creds or {"token_id": "a@pve!b", "secret": "s3cret-value"}),
                         ca_cert="", verify_tls=True, sync_secs=300, enabled=True, alerts_enabled=True,
                         **{"status": "unknown", "last_error": "", **kw})
        s.add(src)
        s.commit()
        return src.id


def test_sync_keeps_snapshot_on_failure(db_session):
    sid = _source(db_session)
    with db_session() as db:
        src = db.get(VirtSource, sid)
        svc.sync(db, src, collector=lambda *a: {"snapshot": {"hosts": [], "vms": [{"name": "web"}]}, "errors": []})
        assert src.status == "ok" and src.snapshot["vms"][0]["name"] == "web" and src.last_ok_at

        def down(*a):
            raise svc.VirtError("Can't connect")
        svc.sync(db, src, collector=down)
        assert src.status == "down" and src.last_error == "Can't connect" and src.snapshot["vms"][0]["name"] == "web"
        assert svc.due(db, datetime.now(timezone.utc)) == []
        assert svc.due(db, datetime.now(timezone.utc) + timedelta(seconds=301)) == [src]


# ── API ──

@pytest.fixture
def mini(db_session):
    """Only this router (main.py registers it), signed in as whoever `as_user` names."""
    app = FastAPI()
    app.include_router(api.router, prefix="/api")
    who = {"id": 1}

    def _db():
        s = db_session()
        try:
            yield s
            s.commit()
        finally:
            s.close()

    def _user():
        with db_session() as s:
            return s.get(User, who["id"])
    app.dependency_overrides[get_db] = _db
    app.dependency_overrides[current_user] = _user
    c = TestClient(app)
    c.as_user = lambda uid: who.update(id=uid)
    return c


BODY = {"name": "Lab PVE", "kind": "proxmox", "url": "https://pve.lan:8006", "token_id": "mon@pve!ip",
        "secret": "abcdef-123456-secret", "verify_tls": False, "sync_secs": 300}


def test_api_crud_masks_secret(mini, monkeypatch):
    calls = []

    def fake(url, creds, verify, ca, transport=None):
        calls.append((url, creds, verify))
        return {"snapshot": {"version": "Proxmox VE 8", "hosts": [{"name": "pve1", "status": "online"}],
                             "vms": [{"id": "qemu/100", "name": "web", "host": "pve1", "status": "running", "type": "qemu",
                                      "vcpus": 2, "memory_gb": 4}]}, "errors": []}
    monkeypatch.setitem(svc.COLLECTORS, "proxmox", fake)
    r = mini.post("/api/virtualization/sources", json=BODY)
    assert r.status_code == 201, r.text
    s = r.json()
    assert s["status"] == "ok" and s["ident"] == "mon@pve!ip" and s["secret_mask"] == "••••cret"
    assert "abcdef" not in r.text and s["untested"] is True
    assert calls[0] == ("https://pve.lan:8006", {"secret": "abcdef-123456-secret", "token_id": "mon@pve!ip"}, False)
    # blank secret keeps the old one
    r = mini.put(f"/api/virtualization/sources/{s['id']}", json={**BODY, "secret": "", "name": "Lab"})
    assert r.status_code == 200 and r.json()["name"] == "Lab"
    assert mini.post(f"/api/virtualization/sources/{s['id']}/sync").json()["counts"] == {"hosts": 1, "vms": 1, "pods": None}
    assert calls[-1][1]["secret"] == "abcdef-123456-secret"
    # another token id needs its secret
    assert mini.put(f"/api/virtualization/sources/{s['id']}", json={**BODY, "secret": "", "token_id": "x@pve!y"}).status_code == 422
    assert mini.post("/api/virtualization/sources", json={**BODY, "name": "Lab"}).status_code == 409
    g = mini.get("/api/virtualization").json()
    assert g["can_manage"] and g["hosts"][0]["name"] == "pve1" and g["hosts"][0]["source"] == "Lab"
    # viewer: sees results, not credentials; can't change anything
    mini.as_user(2)
    g = mini.get("/api/virtualization")
    assert g.status_code == 200 and "ident" not in g.json()["sources"][0] and "secret_mask" not in g.text
    assert mini.post("/api/virtualization/sources", json={**BODY, "name": "X"}).status_code == 403
    assert mini.delete(f"/api/virtualization/sources/{s['id']}").status_code == 403
    mini.as_user(1)
    assert mini.delete(f"/api/virtualization/sources/{s['id']}").status_code == 204
    assert mini.get("/api/virtualization").json()["sources"] == []


def test_api_saves_even_when_first_read_fails(mini, monkeypatch):
    def down(*a, **k):
        raise svc.VirtError("Can't connect to https://k8s:6443")
    monkeypatch.setitem(svc.COLLECTORS, "kubernetes", down)
    r = mini.post("/api/virtualization/sources", json={"name": "Prod k8s", "kind": "kubernetes", "url": "https://k8s:6443",
                                                       "secret": "eyJhbGciOi.token"})
    assert r.status_code == 201 and r.json()["status"] == "down" and "Can't connect" in r.json()["last_error"]
    r = mini.post("/api/virtualization/test", json={"name": "t", "kind": "kubernetes", "url": "https://k8s:6443", "secret": "x"})
    assert r.status_code == 422 and "Can't connect" in r.text


@pytest.mark.parametrize("patch,msg", [({"kind": "xen"}, "type"), ({"url": "pve.lan:8006"}, "https"),
                                       ({"token_id": "no-bang"}, "user@realm!tokenid"), ({"secret": ""}, "secret"),
                                       ({"sync_secs": 7}, "interval")])
def test_api_validation(mini, patch, msg):
    r = mini.post("/api/virtualization/sources", json={**BODY, **patch})
    assert r.status_code == 422 and msg.lower() in r.text.lower()


def test_k8s_cluster_view(mini, db_session):
    sid = _source(db_session, "kubernetes", {"token": "t"}, name="k8s", status="ok",
                  snapshot={"nodes": [{"name": "n1", "ready": True}], "pods": {"total": 3},
                            "unhealthy_pods": [{"name": "p"}],
                            "deployments": [{"namespace": "a", "name": "ok", "desired": 2, "available": 2},
                                            {"namespace": "a", "name": "bad", "desired": 3, "available": 0}]})
    c = mini.get("/api/virtualization").json()["clusters"][0]
    assert c["source_id"] == sid and c["deployments_total"] == 2 and [d["name"] for d in c["deployments_degraded"]] == ["bad"]


def test_vms_endpoint_includes_hypervisor_vms(client, db_session):
    _source(db_session, status="ok", snapshot={"hosts": [], "vms": [
        {"id": "qemu/100", "name": "web", "host": "pve1", "status": "running", "type": "qemu", "vcpus": 2, "memory_gb": 4},
        {"id": "lxc/101", "name": "dns", "host": "pve1", "status": "stopped", "type": "lxc"}]})
    login(client, "admin", "Admin@123")
    d = client.get("/api/vms", headers=HDR).json()
    vms = {v["name"]: v for v in d["vms"]}
    assert vms["web"]["source"] == "proxmox" and vms["web"]["platform"] == "Proxmox VE · VM" and vms["web"]["health"] == "ok"
    assert vms["web"]["location"] == "proxmox-1 · pve1" and vms["dns"]["platform"] == "Proxmox VE · LXC container"
    assert d["summary"]["hypervisor"] == 2 and d["summary"]["running"] == 1 and "Proxmox VE" in d["summary"]["platforms"]


# ── incidents (collector reads plain SQL; checked with a fake cursor) ──

class Cur:
    def __init__(self, rows):
        self.rows = rows

    def execute(self, q, *a):
        assert "FROM virt_sources" in q

    def fetchall(self):
        return self.rows


RULES = {r: SimpleNamespace(threshold=None) for r in ("virt_source_down", "virt_host_down", "k8s_node_not_ready", "k8s_deploy_degraded")}


def test_incident_conditions():
    now = datetime.now(timezone.utc)
    pve = {"id": 1, "name": "Lab", "kind": "proxmox", "url": "https://pve", "enabled": True, "alerts_enabled": True,
           "sync_secs": 300, "status": "ok", "last_error": "", "last_sync_at": now, "last_ok_at": now,
           "snapshot": json.dumps({"hosts": [{"name": "pve1", "status": "online"}, {"name": "pve2", "status": "offline"}]})}
    k8s = {**pve, "id": 2, "name": "Prod", "kind": "kubernetes", "alerts_enabled": False,
           "snapshot": {"nodes": [{"name": "n1", "ready": True}, {"name": "n2", "ready": False, "ready_reason": "KubeletNotReady"}],
                        "deployments": [{"namespace": "web", "name": "api", "desired": 3, "available": 1},
                                        {"namespace": "web", "name": "ok", "desired": 1, "available": 1}]}}
    c = {x.key: x for x in collect_virtualization(Cur([pve, k8s]), RULES, set())}
    assert c["virt:1:down"].active is False and c["virt:1:host:pve1"].active is False and c["virt:1:host:pve2"].active is True
    assert c["virt:2:node:n2"].active is True and "KubeletNotReady" in c["virt:2:node:n2"].detail and c["virt:2:node:n1"].active is False
    assert c["virt:2:deploy:web/api"].active is True and c["virt:2:deploy:web/ok"].active is False
    assert c["virt:2:deploy:web/api"].muted and c["virt:2:node:n2"].source == "virtualization"
    # API down: source incident; hosts / nodes unknown (not "recovered")
    down = {**k8s, "status": "down", "last_error": "Can't connect", "last_ok_at": now - timedelta(hours=1)}
    c = {x.key: x for x in collect_virtualization(Cur([down]), RULES, set())}
    assert c["virt:2:down"].active is True and "Can't connect" in c["virt:2:down"].detail
    assert c["virt:2:node:n2"].active is None and c["virt:2:deploy:web/api"].active is None
    # never synced / disabled
    new = {**pve, "status": "unknown", "last_sync_at": None, "last_ok_at": None}
    assert {x.key: x.active for x in collect_virtualization(Cur([new]), RULES, set())}["virt:1:down"] is None
    assert list(collect_virtualization(Cur([{**pve, "enabled": False}]), RULES, set())) == []
