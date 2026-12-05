"""Cloud resources: Azure and Google Cloud collectors (fake HTTP responses) and cloud costs.

The Azure / Google Cloud code is built from the REST API reference only: these
tests check our side of the contract with httpx.MockTransport, not the real APIs.
"""
import json
from datetime import date, datetime, timedelta, timezone
from types import SimpleNamespace
from urllib.parse import parse_qs

import httpx
import jwt
import pytest
import requests
from cryptography.fernet import Fernet
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from moto import mock_aws
from sqlalchemy import select

from app.models.cloud import CloudAccount, CloudResource
from app.services import cloud as svc
from app.services import cloud_azure as az
from app.services import cloud_gcp as gcp
from app.services import incident_engine as eng
from app.services import notify
from tests.conftest import HDR
from tests.test_auth import login

SUB = "11111111-2222-3333-4444-555555555555"
AZ = {"tenant_id": "contoso.onmicrosoft.com", "client_id": "aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee",
      "client_secret": "s3cr3t-value", "subscription_id": SUB}
RG = f"/subscriptions/{SUB}/resourceGroups/prod-rg"
TODAY = date(2026, 12, 5)


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    monkeypatch.setenv("SETTINGS_ENCRYPTION_KEY", Fernet.generate_key().decode())
    for k in ("AWS_PROFILE", "AWS_ACCESS_KEY_ID", "AWS_SECRET_ACCESS_KEY", "AWS_SESSION_TOKEN"):
        monkeypatch.delenv(k, raising=False)


class Fake:
    """httpx.MockTransport handler: routes by (method, host + path); records every request."""

    def __init__(self, routes):
        self.routes, self.calls = routes, []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.calls.append(request)
        key = (request.method, f"{request.url.host}{request.url.path}")
        fn = self.routes.get(key)
        if fn is None:
            return httpx.Response(404, json={"error": {"code": "NotFound", "message": f"no fake for {key}"}})
        out = fn(request)
        return out if isinstance(out, httpx.Response) else httpx.Response(200, json=out)


@pytest.fixture
def fake(monkeypatch):
    def install(routes):
        f = Fake(routes)
        monkeypatch.setattr(svc, "HTTP_TRANSPORT", httpx.MockTransport(f))
        return f
    return install


# ── Azure ──

def _vm(name, size="Standard_B2s"):
    return {"id": f"{RG}/providers/Microsoft.Compute/virtualMachines/{name}", "name": name, "location": "centralindia",
            "properties": {"vmId": f"id-{name}", "hardwareProfile": {"vmSize": size}, "provisioningState": "Succeeded",
                           "storageProfile": {"osDisk": {"osType": "Linux"}}}}


def _view(name, power, prov="succeeded"):
    return {"id": f"{RG}/providers/Microsoft.Compute/virtualMachines/{name}", "name": name,
            "properties": {"instanceView": {"statuses": [{"code": f"ProvisioningState/{prov}"}, {"code": f"PowerState/{power}"}]}}}


def azure_routes(sql_denied=False, token_ok=True):
    arm = "management.azure.com"
    vm_path = f"{arm}/subscriptions/{SUB}/providers/Microsoft.Compute/virtualMachines"

    def tok(req):
        body = parse_qs(req.content.decode())
        assert body["grant_type"] == ["client_credentials"] and body["scope"] == ["https://management.azure.com/.default"]
        if not token_ok:
            return httpx.Response(401, json={"error": "invalid_client", "error_description": "AADSTS7000215: Invalid client secret."})
        return {"access_token": "az-token", "expires_in": 3599}

    def vms(req):
        assert req.headers["authorization"] == "Bearer az-token" and req.url.params["api-version"] == az.API["vm"]
        if req.url.params.get("statusOnly") == "true":
            return {"value": [_view("web-1", "running"), _view("batch-1", "deallocated"), _view("bad-1", "running", "failed")]}
        if req.url.params.get("page") == "2":
            return {"value": [_vm("bad-1")]}
        return {"value": [_vm("web-1"), _vm("batch-1", "Standard_D4s_v5")],
                "nextLink": f"https://{vm_path}?api-version={az.API['vm']}&page=2"}

    srv = f"{RG}/providers/Microsoft.Sql/servers/sqlsrv"

    def servers(req):
        if sql_denied:
            return httpx.Response(403, json={"error": {"code": "AuthorizationFailed", "message": "no access"}})
        return {"value": [{"id": srv, "name": "sqlsrv", "location": "centralindia",
                           "properties": {"fullyQualifiedDomainName": "sqlsrv.database.windows.net"}}]}

    def dbs(req):
        return {"value": [
            {"id": f"{srv}/databases/master", "name": "master", "location": "centralindia", "properties": {"status": "Online"}},
            {"id": f"{srv}/databases/orders", "name": "orders", "location": "centralindia", "sku": {"name": "S1", "tier": "Standard"},
             "properties": {"status": "Online", "maxSizeBytes": 268435456000, "currentServiceObjectiveName": "S1"}},
            {"id": f"{srv}/databases/old", "name": "old", "location": "centralindia", "properties": {"status": "Suspect"}}]}

    def storage(req):
        return {"value": [{"id": f"{RG}/providers/Microsoft.Storage/storageAccounts/prodlogs", "name": "prodlogs",
                           "location": "centralindia", "kind": "StorageV2", "sku": {"name": "Standard_LRS"},
                           "properties": {"provisioningState": "Succeeded", "statusOfPrimary": "available", "accessTier": "Hot"}}]}

    return {
        ("POST", "login.microsoftonline.com/contoso.onmicrosoft.com/oauth2/v2.0/token"): tok,
        ("GET", f"{arm}/subscriptions/{SUB}"): lambda r: {"subscriptionId": SUB, "displayName": "Prod", "state": "Enabled"},
        ("GET", vm_path): vms,
        ("GET", f"{arm}/subscriptions/{SUB}/providers/Microsoft.Sql/servers"): servers,
        ("GET", f"{arm}{srv}/databases"): dbs,
        ("GET", f"{arm}/subscriptions/{SUB}/providers/Microsoft.Storage/storageAccounts"): storage,
    }


def test_azure_collect(fake):
    f = fake(azure_routes())
    out = svc.collector_for("azure")(AZ, [], ("azure_vm", "azure_sql", "azure_storage"))
    assert out["errors"] == [] and out["account_id"] == SUB
    assert out["scopes"] == {("azure_vm", "*"), ("azure_sql", "*"), ("azure_storage", "*")}
    by = {(r["kind"], r["name"]): r for r in out["resources"]}
    web, batch, bad = by[("azure_vm", "web-1")], by[("azure_vm", "batch-1")], by[("azure_vm", "bad-1")]
    assert web["health"] == "ok" and web["state"] == "running" and web["type"] == "Standard_B2s"
    assert web["resource_id"] == "prod-rg/web-1" and web["region"] == "centralindia" and web["details"]["os"] == "Linux"
    assert batch["health"] == "stopped" and "deallocated" in batch["health_detail"]          # not an incident
    assert bad["health"] == "impaired"
    assert ("azure_sql", "sqlsrv/master") not in by
    orders = by[("azure_sql", "sqlsrv/orders")]
    assert orders["health"] == "ok" and orders["details"]["max_size_gb"] == 250.0 and "Standard" in orders["type"]
    assert by[("azure_sql", "sqlsrv/old")]["health"] == "impaired"
    st = by[("azure_storage", "prodlogs")]
    assert st["health"] == "ok" and st["state"] == "available" and st["type"] == "Storage account · Standard_LRS"
    # Read-only: the only POST is the sign-in.
    assert {(c.method, c.url.host) for c in f.calls if c.method != "GET"} == {("POST", "login.microsoftonline.com")}
    assert all(r["kind"] in ("azure_vm", "azure_sql", "azure_storage") for r in out["resources"])


def test_azure_partial_failure_and_bad_secret(fake):
    fake(azure_routes(sql_denied=True))
    out = az.collect(AZ, [], ("azure_vm", "azure_sql"))
    assert ("azure_sql", "*") not in out["scopes"] and ("azure_vm", "*") in out["scopes"]
    assert out["errors"] and "AuthorizationFailed" in out["errors"][0]
    fake(azure_routes(token_ok=False))
    with pytest.raises(svc.CloudError, match="Invalid client secret"):
        svc.check_credentials("azure", AZ)
    with pytest.raises(svc.CloudError, match="Tenant"):
        az.identity({**AZ, "tenant_id": "../evil"})


def test_azure_never_follows_foreign_links(fake):
    routes = azure_routes()
    routes[("GET", f"management.azure.com/subscriptions/{SUB}/providers/Microsoft.Storage/storageAccounts")] = \
        lambda r: {"value": [], "nextLink": "https://evil.example.com/steal"}
    f = fake(routes)
    out = az.collect(AZ, [], ("azure_storage",))
    assert out["errors"] and "Unexpected link" in out["errors"][0]
    assert not any(c.url.host == "evil.example.com" for c in f.calls)


def test_azure_costs(fake):
    routes = azure_routes()
    cost_path = f"management.azure.com/subscriptions/{SUB}/providers/Microsoft.CostManagement/query"
    seen = []

    def query(req):
        body = json.loads(req.content)
        seen.append(body)
        assert body["type"] == "ActualCost" and body["timePeriod"]["from"] == "2026-11-01T00:00:00Z"
        assert body["dataset"]["grouping"] == [{"type": "Dimension", "name": "ServiceName"}]
        cols = [{"name": "Cost", "type": "Number"}, {"name": "BillingMonth", "type": "Datetime"},
                {"name": "ServiceName", "type": "String"}, {"name": "Currency", "type": "String"}]
        if req.url.params.get("page") == "2":
            return {"properties": {"columns": cols, "rows": [[3.5, "2026-12-01T00:00:00", "Storage", "INR"]]}}
        return {"properties": {"columns": cols, "nextLink": f"https://{cost_path}?api-version=2023-03-01&page=2", "rows": [
            [120.25, "2026-11-01T00:00:00", "Virtual Machines", "INR"], [40.0, "2026-12-01T00:00:00", "Virtual Machines", "INR"],
            [10.0, "2026-11-01T00:00:00", "Storage", "INR"], [0.0, "2026-12-01T00:00:00", "Bandwidth", "INR"]]}}
    routes[("POST", cost_path)] = query
    fake(routes)
    c = svc.coster_for("azure")(AZ, TODAY)
    assert len(seen) == 2
    assert c["currency"] == "INR" and c["mtd"] == 43.5 and c["last_month"] == 130.25 and c["month"] == "2026-12"
    assert c["services"] == [{"name": "Virtual Machines", "mtd": 40.0, "last_month": 120.25},
                             {"name": "Storage", "mtd": 3.5, "last_month": 10.0}]
    routes[("POST", cost_path)] = lambda r: httpx.Response(401, json={"error": {"code": "RBACAccessDenied", "message": "no"}})
    fake(routes)
    with pytest.raises(svc.CloudError, match="Cost Management Reader"):
        az.costs(AZ, TODAY)


def test_azure_usage_date_month():
    assert az._month(20261105) == "2026-11" and az._month("20261105") == "2026-11" and az._month("2026-10-01T00:00:00") == "2026-10"


# ── Google Cloud ──

@pytest.fixture(scope="module")
def gkey():
    pk = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    pem = pk.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()).decode()
    key = {"type": "service_account", "project_id": "acme-prod-123", "private_key_id": "kid1", "private_key": pem,
           "client_email": "infrapulse@acme-prod-123.iam.gserviceaccount.com", "client_id": "1",
           "token_uri": "https://evil.example.com/token"}
    return SimpleNamespace(key=key, public=pk.public_key(), json=json.dumps(key))


def gcp_routes(gkey, sql_disabled=False):
    p = "acme-prod-123"

    def tok(req):
        body = parse_qs(req.content.decode())
        assert body["grant_type"] == ["urn:ietf:params:oauth:grant-type:jwt-bearer"]
        claims = jwt.decode(body["assertion"][0], gkey.public, algorithms=["RS256"], audience="https://oauth2.googleapis.com/token")
        assert claims["iss"] == gkey.key["client_email"] and claims["scope"] == gcp.SCOPE
        assert jwt.get_unverified_header(body["assertion"][0])["kid"] == "kid1"
        return {"access_token": "g-token", "expires_in": 3599}

    def inst(req):
        assert req.headers["authorization"] == "Bearer g-token"
        z = "https://www.googleapis.com/compute/v1/projects/acme-prod-123/zones/"
        if req.url.params.get("pageToken") == "p2":
            return {"items": {"zones/europe-west1-b": {"instances": [
                {"name": "old-vm", "id": "2", "status": "TERMINATED", "zone": z + "europe-west1-b", "machineType": z + "europe-west1-b/machineTypes/e2-small"}]}}}
        return {"nextPageToken": "p2", "items": {
            "zones/asia-south1-a": {"instances": [
                {"name": "api-1", "id": "1", "status": "RUNNING", "zone": z + "asia-south1-a",
                 "machineType": z + "asia-south1-a/machineTypes/e2-medium",
                 "networkInterfaces": [{"networkIP": "10.0.0.2", "accessConfigs": [{"natIP": "34.1.2.3"}]}]}]},
            "zones/us-east1-b": {"warning": {"code": "NO_RESULTS_ON_PAGE"}}}}

    def sql(req):
        if sql_disabled:
            return httpx.Response(403, json={"error": {"code": 403, "status": "PERMISSION_DENIED",
                                                       "message": "Cloud SQL Admin API has not been used in project"}})
        return {"items": [
            {"name": "pg-main", "state": "RUNNABLE", "databaseVersion": "POSTGRES_16", "region": "asia-south1",
             "settings": {"tier": "db-custom-2-7680", "activationPolicy": "ALWAYS", "dataDiskSizeGb": "100", "availabilityType": "REGIONAL"},
             "ipAddresses": [{"type": "PRIVATE", "ipAddress": "10.1.0.5"}]},
            {"name": "pg-dev", "state": "RUNNABLE", "databaseVersion": "POSTGRES_15", "region": "asia-south1",
             "settings": {"tier": "db-f1-micro", "activationPolicy": "NEVER"}},
            {"name": "pg-broken", "state": "FAILED", "databaseVersion": "MYSQL_8_0", "region": "asia-south1", "settings": {}}]}

    def buckets(req):
        assert req.url.params["project"] == p
        return {"items": [{"name": "acme-backups", "location": "ASIA-SOUTH1", "storageClass": "NEARLINE", "locationType": "region"}]}

    return {
        ("POST", "oauth2.googleapis.com/token"): tok,
        ("GET", f"compute.googleapis.com/compute/v1/projects/{p}/aggregated/instances"): inst,
        ("GET", f"sqladmin.googleapis.com/v1/projects/{p}/instances"): sql,
        ("GET", "storage.googleapis.com/storage/v1/b"): buckets,
    }


def test_gcp_collect(fake, gkey):
    f = fake(gcp_routes(gkey))
    cfg = {"service_account": gcp.parse_key(gkey.json)}
    out = svc.collector_for("gcp")(cfg, [], ("gce", "cloudsql", "gcs"))
    assert out["errors"] == [] and out["account_id"] == "acme-prod-123"
    by = {(r["kind"], r["name"]): r for r in out["resources"]}
    api = by[("gce", "api-1")]
    assert api["health"] == "ok" and api["region"] == "asia-south1-a" and api["type"] == "e2-medium"
    assert api["details"]["public_ip"] == "34.1.2.3" and api["details"]["private_ip"] == "10.0.0.2"
    assert by[("gce", "old-vm")]["health"] == "stopped"
    main = by[("cloudsql", "pg-main")]
    assert main["health"] == "ok" and main["details"]["allocated_gb"] == 100 and main["details"]["high_availability"] is True
    assert by[("cloudsql", "pg-dev")]["health"] == "stopped" and by[("cloudsql", "pg-broken")]["health"] == "impaired"
    b = by[("gcs", "acme-backups")]
    assert b["region"] == "asia-south1" and b["type"] == "Bucket · Nearline"
    # The key file's token_uri is ignored; the assertion only ever goes to Google.
    assert not any(c.url.host == "evil.example.com" for c in f.calls)
    assert {c.method for c in f.calls if c.url.host != "oauth2.googleapis.com"} == {"GET"}


def test_gcp_api_disabled_is_a_scoped_error(fake, gkey):
    fake(gcp_routes(gkey, sql_disabled=True))
    out = gcp.collect({"service_account": gcp.parse_key(gkey.json)}, [], ("gce", "cloudsql"))
    assert ("cloudsql", "*") not in out["scopes"] and ("gce", "*") in out["scopes"]
    assert "PERMISSION_DENIED" in out["errors"][0] and "Cloud SQL" in out["errors"][0]


@pytest.mark.parametrize("raw, msg", [
    ("not json", "valid JSON"),
    ('{"type": "authorized_user"}', "service account"),
    ('{"type": "service_account", "project_id": "acme-prod-123", "client_email": "a@b"}', "private_key"),
])
def test_gcp_parse_key(raw, msg):
    with pytest.raises(ValueError, match=msg):
        gcp.parse_key(raw)


def test_gcp_rejected_key(fake, gkey):
    fake({("POST", "oauth2.googleapis.com/token"): lambda r: httpx.Response(400, json={"error": "invalid_grant", "error_description": "Invalid JWT Signature."})})
    with pytest.raises(svc.CloudError, match="Invalid JWT Signature"):
        svc.check_credentials("gcp", {"service_account": gcp.parse_key(gkey.json)})
    assert svc.coster_for("gcp") is None


# ── AWS costs (moto's Cost Explorer returns whatever it's told to) ──

def test_aws_costs_with_moto():
    key = {"access_key_id": "AKIAIOSFODNN7EXAMPLE", "secret_access_key": "x" * 40}

    def grp(service, amount):
        return {"Keys": [service], "Metrics": {"UnblendedCost": {"Amount": str(amount), "Unit": "USD"}}}
    result = {"results": [{"ResultsByTime": [
        {"TimePeriod": {"Start": "2026-11-01", "End": "2026-12-01"}, "Total": {}, "Estimated": False,
         "Groups": [grp("Amazon Elastic Compute Cloud - Compute", 310.5), grp("Amazon Simple Storage Service", 12.25)]},
        {"TimePeriod": {"Start": "2026-12-01", "End": "2026-12-06"}, "Total": {}, "Estimated": True,
         "Groups": [grp("Amazon Elastic Compute Cloud - Compute", 52.1), grp("Tax", 0.001)]}]}]}
    with mock_aws():
        requests.post("http://motoapi.amazonaws.com/moto-api/static/ce/cost-and-usage-results", json=result, timeout=5)
        c = svc.aws_costs(key, TODAY)
    assert c["currency"] == "USD" and c["mtd"] == 52.1 and c["last_month"] == 322.75
    assert c["services"][0] == {"name": "Amazon Elastic Compute Cloud - Compute", "mtd": 52.1, "last_month": 310.5}
    assert [s["name"] for s in c["services"]] == ["Amazon Elastic Compute Cloud - Compute", "Amazon Simple Storage Service"]


def test_aws_costs_request_shape():
    calls = []

    class CE:
        def get_cost_and_usage(self, **kw):
            calls.append(kw)
            return {"ResultsByTime": [], "NextPageToken": "t"} if len(calls) == 1 else {"ResultsByTime": []}
    sess = SimpleNamespace(client=lambda service, **kw: (service, kw["region_name"]) == ("ce", "us-east-1") and CE())
    c = svc.aws_costs({}, date(2026, 1, 31), sess=sess)
    assert calls[0]["TimePeriod"] == {"Start": "2025-12-01", "End": "2026-02-01"} and calls[0]["Granularity"] == "MONTHLY"
    assert calls[1]["NextPageToken"] == "t" and c["mtd"] == 0 and c["month"] == "2026-01" and c["previous_month"] == "2025-12"


# ── sync: costs at most every 6 hours, failures kept apart from inventory errors ──

def _acc(db_session, provider="azure", **kw) -> int:
    with db_session() as s:
        a = CloudAccount(name=f"acc-{provider}", provider=provider, config_enc=notify.encrypt_config(AZ), regions="",
                         services="azure_vm,azure_sql,azure_storage", sync_secs=300, enabled=True, alerts_enabled=True,
                         last_error="", costs_error="", **kw)
        s.add(a)
        s.commit()
        return a.id


def test_sync_costs_every_6_hours(db_session):
    aid = _acc(db_session, costs_enabled=True)
    empty = {"account_id": SUB, "errors": [], "scopes": {("azure_vm", "*")},
             "resources": [{"kind": "azure_vm", "region": "centralindia", "resource_id": "rg/vm", "name": "vm", "state": "running",
                            "health": "ok", "health_detail": "", "type": "B2s", "cpu_percent": None, "details": {}}]}
    calls = []

    def coster(cfg, today):
        calls.append(today)
        if len(calls) == 2:
            raise svc.CloudError("Cost Management: RBACAccessDenied")
        return svc.cost_summary([("2026-12", "VMs", 5.0, "USD")], TODAY)
    for _ in range(2):
        with db_session() as s:
            svc.sync(s, s.get(CloudAccount, aid), collector=lambda c, r, sv: empty, coster=coster)
            s.commit()
    assert len(calls) == 1                                       # second sync: costs are fresh
    with db_session() as s:
        a = s.get(CloudAccount, aid)
        assert a.costs["mtd"] == 5.0 and a.costs_error == "" and a.aws_account_id == SUB
        assert s.scalars(select(CloudResource)).one().kind == "azure_vm"
        a.costs_at = datetime.now(timezone.utc) - timedelta(hours=7)
        s.commit()
    with db_session() as s:
        svc.sync(s, s.get(CloudAccount, aid), collector=lambda c, r, sv: empty, coster=coster)
        s.commit()
        a = s.get(CloudAccount, aid)
        assert len(calls) == 2 and "RBACAccessDenied" in a.costs_error and a.last_error == ""
        assert a.costs["mtd"] == 5.0                             # the last good figures stay


def test_costs_off_or_gcp_never_called(db_session):
    off = _acc(db_session, costs_enabled=False)
    g = _acc(db_session, provider="gcp", costs_enabled=True)
    with db_session() as s:
        for aid in (off, g):
            a = s.get(CloudAccount, aid)
            assert svc.costs_due(a, datetime.now(timezone.utc)) is False


def test_engine_labels_new_kinds():
    now = datetime.now(timezone.utc)
    acc = {"id": 1, "name": "Azure prod", "enabled": True, "alerts_enabled": True, "sync_secs": 300, "last_sync_at": now}
    res = [{"id": 9, "account_id": 1, "kind": "azure_vm", "region": "centralindia", "resource_id": "rg/vm", "name": "vm",
            "state": "running", "health": "impaired", "health_detail": "Provisioning failed.", "cpu_percent": None},
           {"id": 10, "account_id": 1, "kind": "gce", "region": "asia-south1-a", "resource_id": "x", "name": "x",
            "state": "terminated", "health": "stopped", "health_detail": "Instance is stopped.", "cpu_percent": None}]

    class Cur:
        q = ""

        def execute(self, q, *a):
            self.q = q

        def fetchall(self):
            return [acc] if "FROM cloud_accounts" in self.q else res
    rules = {"cloud_unhealthy": SimpleNamespace(threshold=None), "cloud_cpu": SimpleNamespace(threshold=90.0)}
    c = {x.key: x for x in eng._collect_cloud(Cur(), rules, set())}
    assert c["cloud:9:health"].active is True and "Azure VM vm" in c["cloud:9:health"].title
    assert c["cloud:10:health"].active is False                 # a stopped VM is not an incident
    assert "cloud:9:cpu" not in c


# ── API ──

def test_api_azure_account(client, db_session, fake):
    fake(azure_routes())
    login(client, "admin", "Admin@123")
    body = {"provider": "azure", "name": "Azure prod", **AZ}
    assert client.post("/api/cloud/test", json=body, headers=HDR).json()["aws_account_id"] == SUB
    r = client.post("/api/cloud/accounts", json=body, headers=HDR)
    assert r.status_code == 201, r.text
    acc = r.json()
    assert acc["provider"] == "azure" and acc["untested"] is True and acc["services"] == ["azure_vm", "azure_sql", "azure_storage"]
    assert acc["client_id"] == AZ["client_id"] and AZ["client_secret"] not in r.text and acc["costs_enabled"] is True
    assert acc["regions"] == []
    # Sync (costs fail with a 404 from the fake: kept apart from the inventory status).
    s = client.post(f"/api/cloud/accounts/{acc['id']}/sync", headers=HDR).json()
    assert s["last_error"] == "" and s["costs_error"]
    ov = client.get("/api/cloud").json()
    assert ov["summary"]["kinds"]["azure_vm"] == {"total": 3, "up": 1} and ov["summary"]["kinds"]["azure_sql"]["total"] == 2
    assert AZ["client_secret"] not in json.dumps(ov)
    rid = next(x["id"] for x in ov["resources"] if x["kind"] == "azure_vm")
    assert client.get(f"/api/cloud/resources/{rid}/metrics", headers=HDR).json()["charts"] == []
    # Blank secret on edit keeps it; a new client id needs its own; the provider can't change.
    assert client.put(f"/api/cloud/accounts/{acc['id']}", json={**body, "client_secret": ""}, headers=HDR).status_code == 200
    with db_session() as dbs:
        assert notify.decrypt_config(dbs.get(CloudAccount, acc["id"]).config_enc)["client_secret"] == AZ["client_secret"]
    bad = {**body, "client_secret": "", "client_id": "ffffffff-bbbb-cccc-dddd-eeeeeeeeeeee"}
    assert client.put(f"/api/cloud/accounts/{acc['id']}", json=bad, headers=HDR).status_code == 422
    assert client.put(f"/api/cloud/accounts/{acc['id']}", json={**body, "provider": "aws", "access_key_id": "AKIAIOSFODNN7EXAMPLE"},
                      headers=HDR).status_code == 422
    # A viewer sees the inventory but no identifiers.
    client.post("/api/auth/logout", headers=HDR)
    login(client, "viewer", "Viewer@123")
    v = client.get("/api/cloud").json()
    assert "client_id" not in v["accounts"][0] and "tenant_id" not in v["accounts"][0]


def test_api_gcp_account(client, fake, gkey):
    fake(gcp_routes(gkey))
    login(client, "admin", "Admin@123")
    body = {"provider": "gcp", "name": "GCP prod", "service_account_json": gkey.json}
    r = client.post("/api/cloud/accounts", json=body, headers=HDR)
    assert r.status_code == 201, r.text
    acc = r.json()
    assert acc["project_id"] == "acme-prod-123" and acc["client_email"].startswith("infrapulse@")
    assert "PRIVATE KEY" not in r.text and acc["costs_enabled"] is False and "BigQuery" in acc["costs_note"]
    assert client.post(f"/api/cloud/accounts/{acc['id']}/sync", headers=HDR).json()["last_error"] == ""
    ov = client.get("/api/cloud").json()
    assert {x["kind"] for x in ov["resources"]} == {"gce", "cloudsql", "gcs"} and "PRIVATE KEY" not in json.dumps(ov)
    # Blank key on edit keeps the saved one; only some services.
    upd = client.put(f"/api/cloud/accounts/{acc['id']}", json={**body, "service_account_json": "", "services": ["gcs"]}, headers=HDR)
    assert upd.status_code == 200 and upd.json()["services"] == ["gcs"]


@pytest.mark.parametrize("patch, msg", [
    ({"provider": "azure", "tenant_id": "bad/tenant", "client_id": AZ["client_id"], "subscription_id": SUB}, "Tenant"),
    ({"provider": "azure", "tenant_id": "t", "client_id": "nope", "subscription_id": SUB}, "Client"),
    ({"provider": "azure", "tenant_id": "t", "client_id": AZ["client_id"], "subscription_id": "x"}, "Subscription"),
    ({"provider": "azure", **AZ, "services": ["ec2"]}, "Unknown service"),
    ({"provider": "gcp", "service_account_json": "{}"}, "service account"),
    ({"provider": "gcp", "service_account_json": ""}, "Paste the service account"),
])
def test_api_validation(client, patch, msg):
    login(client, "admin", "Admin@123")
    r = client.post("/api/cloud/accounts", json={"name": "x", **patch}, headers=HDR)
    assert r.status_code == 422 and msg.lower() in r.text.lower(), r.text


def test_aws_policy_lists_cost_explorer(client):
    login(client, "admin", "Admin@123")
    ov = client.get("/api/cloud").json()
    assert "ce:GetCostAndUsage" in ov["iam_policy"]["Statement"][0]["Action"] and ov["cost_actions"] == ["ce:GetCostAndUsage"]
