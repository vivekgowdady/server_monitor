"""
Google Cloud collector for Infrastructure → Cloud resources, over the REST APIs
(no Google SDK). UNTESTED on a real project: built from the REST API reference
and checked with fake responses only.

Credentials: a service-account JSON key. Give the service account the Viewer
role (roles/viewer) on the project. The token asks only for the read-only
scope cloud-platform.read-only.

Read-only calls:
  POST oauth2.googleapis.com/token                      JWT signed with the key → access token
  GET  compute/v1/projects/{p}/aggregated/instances     Compute Engine VMs in every zone
  GET  sqladmin/v1/projects/{p}/instances               Cloud SQL instances
  GET  storage/v1/b?project={p}                         Cloud Storage buckets

Costs: Google Cloud has no simple cost API; it needs a BigQuery billing export,
so costs are not read.
"""
import json
import re
import time

from app.services import cloud as base
from app.services.cloud import CloudError

TOKEN_URI = "https://oauth2.googleapis.com/token"        # always this one, whatever the key file says
SCOPE = "https://www.googleapis.com/auth/cloud-platform.read-only"
COMPUTE = "https://compute.googleapis.com/compute/v1"
SQLADMIN = "https://sqladmin.googleapis.com/v1"
STORAGE = "https://storage.googleapis.com/storage/v1"
ALLOWED = (COMPUTE, SQLADMIN, STORAGE)
PROJECT_RE = re.compile(r"^[a-z][a-z0-9-]{4,28}[a-z0-9]$|^[a-z0-9.-]+:[a-z][a-z0-9-]{4,28}[a-z0-9]$")
LABEL = {"gce": "Compute Engine", "cloudsql": "Cloud SQL", "gcs": "Cloud Storage"}
GCE_STOPPED = {"TERMINATED", "STOPPED", "STOPPING", "SUSPENDED", "SUSPENDING"}
COSTS_NOTE = "Costs need a BigQuery billing export"


class GcpError(Exception):
    pass


def parse_key(raw) -> dict:
    """The parts of a service-account JSON key InfraPulse keeps. ValueError with a plain message if it's wrong."""
    try:
        key = json.loads(raw) if isinstance(raw, str) else dict(raw)
    except (ValueError, TypeError):
        raise ValueError("The service account key isn't valid JSON. Paste the whole downloaded .json file.")
    if not isinstance(key, dict) or key.get("type") != "service_account":
        raise ValueError("This isn't a service account key (its \"type\" must be \"service_account\").")
    for field in ("project_id", "client_email", "private_key"):
        if not key.get(field):
            raise ValueError(f"The service account key has no {field}.")
    if not PROJECT_RE.match(key["project_id"]):
        raise ValueError("The project ID in the key looks wrong.")
    if "PRIVATE KEY" not in key["private_key"]:
        raise ValueError("The private key in the service account key looks wrong.")
    return {k: key[k] for k in ("type", "project_id", "client_email", "private_key", "private_key_id", "client_id") if key.get(k)}


def _error_text(r) -> str:
    try:
        j = r.json()
    except ValueError:
        return f"HTTP {r.status_code}"
    e = j.get("error") if isinstance(j, dict) else None
    if isinstance(e, dict):
        return f"{e.get('status') or e.get('code') or r.status_code}: {e.get('message') or ''}".strip()
    if isinstance(e, str):                                  # token endpoint
        return f"{e}: {j.get('error_description') or ''}".strip(": ")
    return f"HTTP {r.status_code}"


def token(key: dict, client) -> str:
    import jwt  # noqa: PLC0415  (PyJWT; signing needs cryptography)
    now = int(time.time())
    claims = {"iss": key["client_email"], "scope": SCOPE, "aud": TOKEN_URI, "iat": now, "exp": now + 3600}
    headers = {"kid": key["private_key_id"]} if key.get("private_key_id") else None
    try:
        assertion = jwt.encode(claims, key["private_key"], algorithm="RS256", headers=headers)
    except Exception as e:
        raise CloudError(f"The private key in the service account key can't be used ({type(e).__name__}).") from e
    try:
        r = client.post(TOKEN_URI, data={"grant_type": "urn:ietf:params:oauth:grant-type:jwt-bearer", "assertion": assertion})
    except Exception as e:
        raise CloudError(f"Could not reach Google sign-in ({type(e).__name__}: {e})") from e
    try:
        tok = r.json().get("access_token") if r.status_code == 200 else None
    except ValueError:
        tok = None
    if not tok:
        raise CloudError(f"Google rejected the service account key ({_error_text(r)})")
    return tok


class Gcp:
    def __init__(self, cfg: dict, client=None):
        try:
            self.key = parse_key(cfg.get("service_account") or {})
        except ValueError as e:
            raise CloudError(str(e)) from e
        self.project = self.key["project_id"]
        self.client = client or base.http()
        self.headers = {"Authorization": f"Bearer {token(self.key, self.client)}"}

    def get(self, url: str, params: dict | None = None) -> dict:
        if not url.startswith(ALLOWED):                     # never send the token anywhere else
            raise GcpError(f"Unexpected URL: {url[:80]}")
        r = self.client.get(url, params=params, headers=self.headers)
        if r.status_code >= 400:
            raise GcpError(_error_text(r))
        return r.json() if r.content else {}

    def pages(self, url: str, params: dict | None = None):
        params = dict(params or {})
        for _ in range(200):
            j = self.get(url, params)
            yield j
            tok = j.get("nextPageToken")
            if not tok:
                break
            params["pageToken"] = tok


def identity(cfg: dict, client=None) -> str:
    """Signing in proves the key works; the project comes from the key."""
    return Gcp(cfg, client).project


def _last(url) -> str:
    return str(url or "").rstrip("/").rsplit("/", 1)[-1]


def collect_gce(g: Gcp) -> list[dict]:
    out = []
    for page in g.pages(f"{COMPUTE}/projects/{g.project}/aggregated/instances", {"maxResults": 500}):
        for scope in (page.get("items") or {}).values():
            for i in scope.get("instances") or []:
                status = i.get("status") or ""
                if status in GCE_STOPPED:
                    health, detail = "stopped", "Instance is stopped." if status in ("TERMINATED", "STOPPED") else f"Instance is {status.lower()}."
                elif status == "RUNNING":
                    health, detail = "ok", "Running."
                elif status == "REPAIRING":
                    health, detail = "impaired", "Google is repairing the instance (host error)."
                else:
                    health, detail = "unknown", f"Instance is {status.lower() or 'unknown'}."
                nic = (i.get("networkInterfaces") or [{}])[0]
                acc = (nic.get("accessConfigs") or [{}])[0]
                out.append({"kind": "gce", "region": _last(i.get("zone")), "resource_id": i.get("name") or str(i.get("id")),
                            "name": i.get("name") or "", "state": status.lower(), "health": health, "health_detail": detail,
                            "type": _last(i.get("machineType")), "cpu_percent": None,
                            "details": {"private_ip": nic.get("networkIP"), "public_ip": acc.get("natIP"),
                                        "network": _last(nic.get("network")) or None, "instance_id": str(i.get("id") or "") or None,
                                        "cpu_platform": i.get("cpuPlatform"), "created": i.get("creationTimestamp"),
                                        "spot": (i.get("scheduling") or {}).get("preemptible") or
                                        (i.get("scheduling") or {}).get("provisioningModel") == "SPOT"}})
    return out


def collect_cloudsql(g: Gcp) -> list[dict]:
    out = []
    for page in g.pages(f"{SQLADMIN}/projects/{g.project}/instances"):
        for d in page.get("items") or []:
            state, st = d.get("state") or "", d.get("settings") or {}
            if state == "FAILED":
                health, detail = "impaired", "Instance has failed."
            elif state == "SUSPENDED":
                health, detail = "impaired", "Instance is suspended (often a billing problem)."
            elif state == "RUNNABLE" and st.get("activationPolicy") == "NEVER":
                health, detail = "stopped", "Instance is stopped."
            elif state == "RUNNABLE":
                health, detail = "ok", "Running."
            else:
                health, detail = "unknown", f"Instance is {state.lower().replace('_', ' ') or 'unknown'}."
            ips = {a.get("type"): a.get("ipAddress") for a in d.get("ipAddresses") or []}
            disk = st.get("dataDiskSizeGb")
            out.append({"kind": "cloudsql", "region": d.get("region") or "", "resource_id": d.get("name") or "",
                        "name": d.get("name") or "",
                        "state": "stopped" if health == "stopped" else state.lower(), "health": health, "health_detail": detail,
                        "type": " · ".join(x for x in (d.get("databaseVersion"), st.get("tier")) if x), "cpu_percent": None,
                        "details": {"engine": d.get("databaseVersion"), "tier": st.get("tier"),
                                    "allocated_gb": int(disk) if str(disk or "").isdigit() else None,
                                    "high_availability": st.get("availabilityType") == "REGIONAL", "zone": d.get("gceZone"),
                                    "public_ip": ips.get("PRIMARY"), "private_ip": ips.get("PRIVATE"),
                                    "connection_name": d.get("connectionName"),
                                    "backups": (st.get("backupConfiguration") or {}).get("enabled")}})
    return out


def collect_gcs(g: Gcp) -> list[dict]:
    out = []
    for page in g.pages(f"{STORAGE}/b", {"project": g.project, "maxResults": 1000}):
        for b in page.get("items") or []:
            out.append({"kind": "gcs", "region": (b.get("location") or "").lower(), "resource_id": b.get("name") or "",
                        "name": b.get("name") or "", "state": "available", "health": "ok", "health_detail": "",
                        "type": f"Bucket · {(b.get('storageClass') or 'STANDARD').replace('_', ' ').title()}",
                        "cpu_percent": None,
                        "details": {"location_type": b.get("locationType"), "storage_class": b.get("storageClass"),
                                    "created": b.get("timeCreated"),
                                    "versioning": (b.get("versioning") or {}).get("enabled", False)}})
    return out


def collect(cfg: dict, regions: list[str], services: tuple[str, ...] = ("gce", "cloudsql", "gcs"), client=None) -> dict:
    """Everything one project exposes (regions aren't used: every zone is read)."""
    g = Gcp(cfg, client)
    resources, scopes, errors = [], set(), []
    for kind, fn in (("gce", collect_gce), ("cloudsql", collect_cloudsql), ("gcs", collect_gcs)):
        if kind not in services:
            continue
        try:
            resources += fn(g)
            scopes.add((kind, "*"))
        except Exception as e:
            errors.append(f"{LABEL[kind]}: {e if isinstance(e, GcpError) else f'{type(e).__name__}: {e}'}")
    return {"account_id": g.project, "resources": resources, "scopes": scopes, "errors": errors}
