"""
Azure collector for Infrastructure → Cloud resources, over the Azure Resource
Manager REST API (no Azure SDK). UNTESTED on a real subscription: built from the
REST API reference and checked with fake responses only.

Credentials: a service principal (tenant id, client id, client secret) and the
subscription to read. Grant it, on the subscription:
  Reader                    virtual machines, SQL databases, storage accounts
  Cost Management Reader    month-to-date / last-month spend (only when costs are on)

Read-only calls:
  POST login.microsoftonline.com/{tenant}/oauth2/v2.0/token     client-credentials token
  GET  /subscriptions/{id}                                       check access
  GET  …/Microsoft.Compute/virtualMachines (+ statusOnly=true)   VMs and their power state
  GET  …/Microsoft.Sql/servers, {server}/databases               Azure SQL databases
  GET  …/Microsoft.Storage/storageAccounts                       storage accounts
  POST …/Microsoft.CostManagement/query                          spend per service (a query, changes nothing)
"""
import re

from app.services import cloud as base
from app.services.cloud import CloudError

LOGIN = "https://login.microsoftonline.com"
ARM = "https://management.azure.com"
API = {"sub": "2022-12-01", "vm": "2024-07-01", "sql": "2021-11-01", "storage": "2023-05-01", "cost": "2023-03-01"}
GUID_RE = re.compile(r"^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$")
TENANT_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9.-]{0,252}$")       # GUID or contoso.onmicrosoft.com
LABEL = {"azure_vm": "Virtual machines", "azure_sql": "SQL databases", "azure_storage": "Storage accounts"}
SQL_BAD = {"suspect", "emergencymode", "offline", "inaccessible", "disabled", "offlinesecondary"}
SQL_STOPPED = {"paused", "pausing", "stopped", "stopping", "autoclosed"}


class AzureError(Exception):
    pass


def _error_text(r) -> str:
    try:
        j = r.json()
    except ValueError:
        return f"HTTP {r.status_code}"
    e = j.get("error") if isinstance(j, dict) else None
    if isinstance(e, dict):
        return f"{e.get('code') or r.status_code}: {e.get('message') or ''}".strip()
    if isinstance(e, str):                       # the login endpoint: {"error": "...", "error_description": "..."}
        desc = (j.get("error_description") or "").split("\r\n")[0].split("\n")[0]
        return f"{e}: {desc}" if desc else e
    return f"HTTP {r.status_code}"


def token(cfg: dict, client) -> str:
    tenant = cfg.get("tenant_id", "")
    if not TENANT_RE.match(tenant):
        raise CloudError("Tenant ID looks wrong.")
    try:
        r = client.post(f"{LOGIN}/{tenant}/oauth2/v2.0/token", data={
            "grant_type": "client_credentials", "client_id": cfg.get("client_id", ""),
            "client_secret": cfg.get("client_secret", ""), "scope": f"{ARM}/.default"})
    except Exception as e:
        raise CloudError(f"Could not reach Azure sign-in ({type(e).__name__}: {e})") from e
    try:
        tok = r.json().get("access_token") if r.status_code == 200 else None
    except ValueError:
        tok = None
    if not tok:
        raise CloudError(f"Azure rejected the service principal ({_error_text(r)})")
    return tok


class Arm:
    """A signed-in Resource Manager client for one subscription."""

    def __init__(self, cfg: dict, client=None):
        self.client = client or base.http()
        self.sub = cfg.get("subscription_id", "")
        if not GUID_RE.match(self.sub):
            raise CloudError("Subscription ID looks wrong.")
        self.headers = {"Authorization": f"Bearer {token(cfg, self.client)}"}

    def _url(self, path: str) -> str:
        if path.startswith("https://"):
            if not path.startswith(ARM + "/"):              # never send the token anywhere else
                raise AzureError(f"Unexpected link: {path[:80]}")
            return path
        return ARM + path

    def _check(self, r) -> dict:
        if r.status_code >= 400:
            raise AzureError(_error_text(r))
        return r.json() if r.content else {}

    def get(self, path: str, params: dict | None = None) -> dict:
        return self._check(self.client.get(self._url(path), params=params, headers=self.headers))

    def post(self, path: str, body: dict, params: dict | None = None) -> dict:
        return self._check(self.client.post(self._url(path), params=params, json=body, headers=self.headers))

    def list(self, path: str, api: str, extra: dict | None = None) -> list[dict]:
        out, url, params = [], path, {"api-version": api, **(extra or {})}
        for _ in range(200):                                  # nextLink pages
            j = self.get(url, params)
            out += j.get("value", [])
            url, params = j.get("nextLink"), None              # nextLink carries the query string
            if not url:
                break
        return out


def _rg(arm_id: str) -> str:
    parts = (arm_id or "").split("/")
    for i, p in enumerate(parts[:-1]):
        if p.lower() == "resourcegroups":
            return parts[i + 1]
    return ""


def identity(cfg: dict, client=None) -> str:
    return _subscription(Arm(cfg, client))


def _subscription(arm: Arm) -> str:
    try:
        j = arm.get(f"/subscriptions/{arm.sub}", {"api-version": API["sub"]})
    except AzureError as e:
        raise CloudError(f"Signed in, but can't read the subscription ({e}). Give the app the Reader role on it.") from e
    except Exception as e:
        raise CloudError(f"Could not reach Azure ({type(e).__name__}: {e})") from e
    if (j.get("state") or "Enabled") not in ("Enabled", "PastDue", "Warned"):
        raise CloudError(f"The subscription is {j.get('state')}.")
    return j.get("subscriptionId") or arm.sub


def collect_vms(arm: Arm) -> list[dict]:
    path = f"/subscriptions/{arm.sub}/providers/Microsoft.Compute/virtualMachines"
    vms = arm.list(path, API["vm"])
    views = {}
    for v in arm.list(path, API["vm"], {"statusOnly": "true"}):
        views[(v.get("id") or "").lower()] = (v.get("properties") or {}).get("instanceView") or {}
    out = []
    for v in vms:
        p = v.get("properties") or {}
        view = views.get((v.get("id") or "").lower()) or p.get("instanceView") or {}
        codes = [s.get("code", "") for s in view.get("statuses") or []]
        power = next((c.split("/", 1)[1] for c in codes if c.startswith("PowerState/")), "")
        prov = next((c.split("/", 1)[1] for c in codes if c.startswith("ProvisioningState/")), "")             or p.get("provisioningState") or ""
        if prov.lower() == "failed":
            health, detail = "impaired", "Provisioning failed."
        elif power == "running":
            health, detail = "ok", "Running."
        elif power == "deallocated":
            health, detail = "stopped", "VM is stopped (deallocated)."
        elif power in ("stopped", "stopping", "deallocating"):
            health, detail = "stopped", "VM is stopped but not deallocated, so compute is still billed." if power == "stopped" \
                else f"VM is {power}."
        else:
            health, detail = "unknown", f"Power state: {power or 'unknown'}."
        name = v.get("name") or ""
        rg = _rg(v.get("id", ""))
        os_disk = (p.get("storageProfile") or {}).get("osDisk") or {}
        out.append({"kind": "azure_vm", "region": v.get("location") or "", "resource_id": f"{rg}/{name}", "name": name,
                    "state": power or prov.lower(), "health": health, "health_detail": detail,
                    "type": (p.get("hardwareProfile") or {}).get("vmSize", ""), "cpu_percent": None,
                    "details": {"resource_group": rg, "os": os_disk.get("osType"), "zones": ",".join(v.get("zones") or []) or None,
                                "vm_id": p.get("vmId"), "provisioning": prov or None, "arm_id": v.get("id")}})
    return out


def collect_sql(arm: Arm) -> list[dict]:
    servers = arm.list(f"/subscriptions/{arm.sub}/providers/Microsoft.Sql/servers", API["sql"])
    out = []
    for srv in servers:
        sname, fqdn = srv.get("name") or "", (srv.get("properties") or {}).get("fullyQualifiedDomainName")
        for d in arm.list(f"{srv['id']}/databases", API["sql"]):
            dname = d.get("name") or ""
            if dname.lower() == "master":
                continue
            p, sku = d.get("properties") or {}, d.get("sku") or {}
            status = p.get("status") or ""
            low = status.lower()
            if low in SQL_BAD:
                health, detail = "impaired", f"Database status is '{status}'."
            elif low in SQL_STOPPED:
                health, detail = "stopped", f"Database is {low}."
            elif low == "online":
                health, detail = "ok", "Online."
            else:
                health, detail = "unknown", f"Database is {status or 'unknown'}."
            size = p.get("maxSizeBytes")
            rg = _rg(d.get("id", ""))
            out.append({"kind": "azure_sql", "region": d.get("location") or srv.get("location") or "",
                        "resource_id": f"{rg}/{sname}/{dname}", "name": f"{sname}/{dname}", "state": low,
                        "health": health, "health_detail": detail,
                        "type": " · ".join(x for x in ("Azure SQL", sku.get("tier"), sku.get("name")) if x), "cpu_percent": None,
                        "details": {"server": fqdn, "resource_group": rg, "service_objective": p.get("currentServiceObjectiveName"),
                                    "max_size_gb": round(size / 1024 ** 3, 2) if isinstance(size, (int, float)) else None,
                                    "zone_redundant": p.get("zoneRedundant"), "arm_id": d.get("id")}})
    return out


def collect_storage(arm: Arm) -> list[dict]:
    out = []
    for a in arm.list(f"/subscriptions/{arm.sub}/providers/Microsoft.Storage/storageAccounts", API["storage"]):
        p, sku = a.get("properties") or {}, a.get("sku") or {}
        prov, primary = (p.get("provisioningState") or ""), (p.get("statusOfPrimary") or "")
        if prov.lower() == "failed":
            health, detail = "impaired", "Provisioning failed."
        elif primary.lower() == "unavailable":
            health, detail = "impaired", "The primary location is unavailable."
        else:
            health, detail = "ok", ""
        rg = _rg(a.get("id", ""))
        out.append({"kind": "azure_storage", "region": a.get("location") or "", "resource_id": f"{rg}/{a.get('name', '')}",
                    "name": a.get("name") or "", "state": (primary or prov or "unknown").lower(), "health": health,
                    "health_detail": detail, "type": f"Storage account · {sku.get('name', '')}".rstrip(" ·"), "cpu_percent": None,
                    "details": {"resource_group": rg, "account_kind": a.get("kind"), "access_tier": p.get("accessTier"),
                                "secondary_location": p.get("secondaryLocation"), "https_only": p.get("supportsHttpsTrafficOnly"),
                                "public_blob_access": p.get("allowBlobPublicAccess"), "created": p.get("creationTime"),
                                "arm_id": a.get("id")}})
    return out


def collect(cfg: dict, regions: list[str], services: tuple[str, ...] = ("azure_vm", "azure_sql", "azure_storage"),
            client=None) -> dict:
    """Everything one subscription exposes (regions aren't used: a subscription is read whole)."""
    arm = Arm(cfg, client)
    sub = _subscription(arm)
    resources, scopes, errors = [], set(), []
    for kind, fn in (("azure_vm", collect_vms), ("azure_sql", collect_sql), ("azure_storage", collect_storage)):
        if kind not in services:
            continue
        try:
            resources += fn(arm)
            scopes.add((kind, "*"))
        except Exception as e:
            errors.append(f"{LABEL[kind]}: {e if isinstance(e, AzureError) else f'{type(e).__name__}: {e}'}")
    return {"account_id": sub, "resources": resources, "scopes": scopes, "errors": errors}


def _month(v) -> str:
    """BillingMonth "2026-11-01T00:00:00" or UsageDate 20261101 → "2026-11"."""
    if isinstance(v, (int, float)):
        v = int(v)
        return f"{v // 10000:04d}-{v // 100 % 100:02d}"
    s = str(v or "")
    if re.fullmatch(r"\d{8}", s):
        return f"{s[:4]}-{s[4:6]}"
    return s[:7]


def costs(cfg: dict, today, client=None) -> dict:
    """Cost Management query: actual cost per service name, this month so far and last month."""
    arm = Arm(cfg, client)
    _, last = base.month_starts(today)
    body = {"type": "ActualCost", "timeframe": "Custom",
            "timePeriod": {"from": f"{last.isoformat()}T00:00:00Z", "to": f"{today.isoformat()}T23:59:59Z"},
            "dataset": {"granularity": "Monthly", "aggregation": {"totalCost": {"name": "Cost", "function": "Sum"}},
                        "grouping": [{"type": "Dimension", "name": "ServiceName"}]}}
    url, params, rows = f"/subscriptions/{arm.sub}/providers/Microsoft.CostManagement/query", {"api-version": API["cost"]}, []
    for _ in range(50):
        try:
            j = arm.post(url, body, params)
        except AzureError as e:
            raise CloudError(f"Cost Management: {e}. Give the app the Cost Management Reader role.") from e
        props = j.get("properties") or {}
        cols = [c.get("name", "") for c in props.get("columns") or []]
        low = [c.lower() for c in cols]

        def col(*names):
            return next((low.index(n) for n in names if n in low), None)
        ci, di, si, ki = col("cost", "pretaxcost", "costusd"), col("billingmonth", "usagedate"), col("servicename"), col("currency")
        if ci is None:
            raise CloudError("Cost Management returned no cost column.")
        for r in props.get("rows") or []:
            rows.append((_month(r[di]) if di is not None else today.strftime("%Y-%m"),
                         str(r[si]) if si is not None and r[si] else "Other", float(r[ci] or 0),
                         str(r[ki]) if ki is not None else "USD"))
        url, params = props.get("nextLink"), None
        if not url:
            break
    return base.cost_summary(rows, today)
