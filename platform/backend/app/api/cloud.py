"""
Cloud resources (Infrastructure → Cloud resources). AWS EC2 / RDS / S3, Azure
VMs / SQL databases / storage accounts, Google Cloud Compute Engine / Cloud SQL /
Cloud Storage, and month-to-date / last-month costs (AWS, Azure).

  GET    /api/cloud                         accounts + resources + summary + costs
  POST   /api/cloud/accounts                add an account          (admin; credentials are checked first)
  PUT    /api/cloud/accounts/{id}           change it               (admin; blank secret / key = keep)
  DELETE /api/cloud/accounts/{id}           remove it and its inventory (admin)
  POST   /api/cloud/accounts/{id}/sync      read it now             (admin)
  POST   /api/cloud/test                    check keys without saving (admin)
  GET    /api/cloud/resources/{id}/metrics?hours=6   CloudWatch graphs: RDS CPU, connections, IOPS, latency,
                                                     memory, storage, network…; EC2 CPU, network, disk; S3 size

Anyone with server access can see the inventory; only admins see or change
accounts' settings. Secrets (AWS secret key, Azure client secret, Google private
key) are never returned.
"""
import re
from datetime import datetime, timezone

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.concurrency import run_in_threadpool
from typing import Literal

from pydantic import BaseModel, Field, field_validator, model_validator
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.api.deps import require_admin
from app.api.servers import servers_user
from app.core.access import require_page
from app.core.db import get_db
from app.models.cloud import ALL_KINDS, PROVIDER_KINDS, SYNC_INTERVALS, CloudAccount, CloudResource
from app.models.user import User
from app.services import cloud as svc
from app.services import cloud_azure, cloud_gcp, notify

router = APIRouter(prefix="/cloud", tags=["cloud"], dependencies=[Depends(require_page("cloud"))])

REGION_RE = re.compile(r"^[a-z]{2}(-gov)?-[a-z]+-\d$")
AWS_REGIONS = ("us-east-1", "us-east-2", "us-west-1", "us-west-2", "ap-south-1", "ap-south-2", "ap-southeast-1",
               "ap-southeast-2", "ap-northeast-1", "ap-northeast-2", "ap-east-1", "ca-central-1", "eu-central-1",
               "eu-west-1", "eu-west-2", "eu-west-3", "eu-north-1", "eu-south-1", "me-south-1", "me-central-1",
               "sa-east-1", "af-south-1")


def _iso(v):
    if v is None:
        return None
    return (v if v.tzinfo else v.replace(tzinfo=timezone.utc)).isoformat()


class AccountIn(BaseModel):
    provider: Literal["aws", "azure", "gcp"] = "aws"
    name: str = Field(min_length=1, max_length=120)
    # AWS
    access_key_id: str = Field(default="", max_length=128)
    secret_access_key: str = Field(default="", max_length=256)
    # Azure service principal
    tenant_id: str = Field(default="", max_length=253)
    client_id: str = Field(default="", max_length=36)
    client_secret: str = Field(default="", max_length=256)
    subscription_id: str = Field(default="", max_length=36)
    # Google Cloud service-account key (the whole JSON file)
    service_account_json: str = Field(default="", max_length=20000)
    regions: list[str] = Field(default_factory=list, max_length=30)
    services: list[str] | None = None                        # None = everything the provider offers
    sync_secs: int = 300
    enabled: bool = True
    alerts_enabled: bool = True
    costs_enabled: bool = True

    @field_validator("name", "access_key_id", "secret_access_key", "tenant_id", "client_id", "client_secret",
                     "subscription_id", "service_account_json")
    @classmethod
    def _strip(cls, v: str) -> str:
        return v.strip()

    @field_validator("sync_secs")
    @classmethod
    def _interval(cls, v: int) -> int:
        if v not in SYNC_INTERVALS:
            raise ValueError(f"Sync interval must be one of {', '.join(map(str, SYNC_INTERVALS))} seconds")
        return v

    @model_validator(mode="after")
    def _check(self):
        kinds = PROVIDER_KINDS[self.provider]
        if self.services is None:
            self.services = list(kinds)
        bad = [x for x in self.services if x not in kinds]
        if bad:
            raise ValueError(f"Unknown service: {', '.join(bad)}")
        if not self.services:
            raise ValueError("Pick at least one of the services to read")
        self.services = [k for k in kinds if k in self.services]
        if self.provider == "aws":
            if not re.fullmatch(r"(AKIA|ASIA|AIDA)[A-Z0-9]{12,124}", self.access_key_id):
                raise ValueError("Access key ID looks wrong (it starts with AKIA…)")
            out = []
            for r in self.regions:
                r = r.strip().lower()
                if not REGION_RE.match(r):
                    raise ValueError(f"Unknown region: {r}")
                if r not in out:
                    out.append(r)
            self.regions = out
            if not self.regions and any(x in self.services for x in ("ec2", "rds")):
                raise ValueError("Pick at least one region for EC2 / RDS (S3 needs none)")
        else:
            self.regions = []                                # Azure / Google Cloud are read whole
        if self.provider == "azure":
            if not cloud_azure.TENANT_RE.match(self.tenant_id):
                raise ValueError("Tenant ID looks wrong (a GUID or yourcompany.onmicrosoft.com)")
            if not cloud_azure.GUID_RE.match(self.client_id):
                raise ValueError("Client (application) ID looks wrong (it is a GUID)")
            if not cloud_azure.GUID_RE.match(self.subscription_id):
                raise ValueError("Subscription ID looks wrong (it is a GUID)")
        if self.provider == "gcp":
            self.costs_enabled = False                       # needs a BigQuery billing export
            if self.service_account_json:
                cloud_gcp.parse_key(self.service_account_json)   # ValueError → 422 with the reason
        return self

    def config(self, old: dict | None = None) -> dict:
        """Credentials to store; a blank secret keeps the saved one when the identity is unchanged."""
        old = old or {}
        if self.provider == "azure":
            same = old.get("tenant_id") == self.tenant_id and old.get("client_id") == self.client_id
            secret = self.client_secret or (old.get("client_secret", "") if same else "")
            if not secret:
                raise HTTPException(422, "Enter the client secret." if not old else "Enter the client secret for the new client ID.")
            return {"tenant_id": self.tenant_id, "client_id": self.client_id, "client_secret": secret,
                    "subscription_id": self.subscription_id}
        if self.provider == "gcp":
            if self.service_account_json:
                return {"service_account": cloud_gcp.parse_key(self.service_account_json)}
            if old.get("service_account"):
                return {"service_account": old["service_account"]}
            raise HTTPException(422, "Paste the service account JSON key.")
        secret = self.secret_access_key or (old.get("secret_access_key") if old.get("access_key_id") == self.access_key_id else "")
        if not secret:
            raise HTTPException(422, "Enter the secret access key." if not old else "Enter the secret access key for the new access key ID.")
        return {"access_key_id": self.access_key_id, "secret_access_key": secret}


def _public_config(provider: str, cfg: dict) -> dict:
    """What an admin may see of the credentials: identifiers, never secrets."""
    if provider == "azure":
        return {k: cfg.get(k, "") for k in ("tenant_id", "client_id", "subscription_id")}
    if provider == "gcp":
        key = cfg.get("service_account") or {}
        return {"client_email": key.get("client_email", ""), "project_id": key.get("project_id", "")}
    return {"access_key_id": cfg.get("access_key_id", "")}


def _account_out(a: CloudAccount, admin: bool, counts: dict | None = None) -> dict:
    provider = a.provider or "aws"
    out = {"id": a.id, "name": a.name, "provider": provider, "aws_account_id": a.aws_account_id,
           "regions": [r for r in a.regions.split(",") if r], "services": list(svc.account_services(a)), "enabled": a.enabled, "alerts_enabled": a.alerts_enabled,
           "sync_secs": a.sync_secs, "last_sync_at": _iso(a.last_sync_at), "last_sync_ms": a.last_sync_ms,
           "last_error": a.last_error or "", "resources": (counts or {}).get(a.id, 0),
           "costs_enabled": bool(a.costs_enabled) and provider != "gcp", "costs": a.costs, "costs_at": _iso(a.costs_at),
           "costs_error": a.costs_error or "", "costs_note": cloud_gcp.COSTS_NOTE if provider == "gcp" else "",
           "untested": provider != "aws"}
    if admin:
        try:
            out.update(_public_config(provider, notify.decrypt_config(a.config_enc)))
        except notify.ChannelConfigError as e:
            out.update(_public_config(provider, {}))
            out["config_error"] = str(e)
    return out


def _resource_out(r: CloudResource, accounts: dict[int, CloudAccount]) -> dict:
    a = accounts.get(r.account_id)
    return {"id": r.id, "account_id": r.account_id, "account": a.name if a else "", "kind": r.kind, "region": r.region,
            "resource_id": r.resource_id, "name": r.name, "state": r.state, "health": r.health,
            "health_detail": r.health_detail, "type": r.type, "cpu_percent": r.cpu_percent, "details": r.details or {},
            "first_seen": _iso(r.first_seen), "last_seen": _iso(r.last_seen)}


@router.get("")
def overview(db: Session = Depends(get_db), user: User = Depends(servers_user)):
    accounts = {a.id: a for a in db.scalars(select(CloudAccount).order_by(CloudAccount.name))}
    res = [_resource_out(r, accounts) for r in db.scalars(select(CloudResource).order_by(CloudResource.kind, CloudResource.name))]
    counts: dict[int, int] = {}
    for r in res:
        counts[r["account_id"]] = counts.get(r["account_id"], 0) + 1
    by = lambda k: [r for r in res if r["kind"] == k]  # noqa: E731
    ec2, rds, s3 = by("ec2"), by("rds"), by("s3")
    kinds = {k: {"total": len(by(k)), "up": sum(1 for r in by(k) if r["health"] == "ok")} for k in ALL_KINDS}
    return {
        "accounts": [_account_out(a, user.is_admin, counts) for a in accounts.values()],
        "resources": res,
        "summary": {"ec2_total": len(ec2), "ec2_running": sum(1 for r in ec2 if r["state"] == "running"),
                    "rds_total": len(rds), "rds_available": sum(1 for r in rds if r["state"] == "available"),
                    "s3_total": len(s3), "s3_size_gb": round(sum(r["details"].get("size_gb") or 0 for r in s3), 2),
                    "impaired": sum(1 for r in res if r["health"] == "impaired"),
                    "stopped": sum(1 for r in res if r["health"] == "stopped"), "kinds": kinds},
        "can_manage": user.is_admin, "regions": list(AWS_REGIONS), "intervals": list(SYNC_INTERVALS),
        "iam_policy": svc.IAM_POLICY, "service_actions": svc.SERVICE_ACTIONS, "cost_actions": svc.COST_ACTIONS,
        "provider_kinds": {p: list(k) for p, k in PROVIDER_KINDS.items()}, "cost_refresh_hours": svc.COST_REFRESH_SECS // 3600,
    }


def _get(db: Session, aid: int) -> CloudAccount:
    a = db.get(CloudAccount, aid)
    if a is None:
        raise HTTPException(404, "Account not found")
    return a


def _encrypt(cfg: dict) -> str:
    try:
        return notify.encrypt_config(cfg)
    except notify.ChannelConfigError as e:
        raise HTTPException(503, str(e).replace("channel secrets", "cloud keys"))


async def _check_keys(provider: str, cfg: dict) -> str:
    try:
        return await run_in_threadpool(svc.check_credentials, provider, cfg)
    except svc.CloudError as e:
        raise HTTPException(422, str(e))


@router.post("/test")
async def test(body: AccountIn, _: User = Depends(require_admin)):
    ref = await _check_keys(body.provider, body.config())
    return {"ok": True, "aws_account_id": ref, "provider": body.provider}


@router.post("/accounts", status_code=201)
async def create(body: AccountIn, db: Session = Depends(get_db), admin: User = Depends(require_admin)):
    cfg = body.config()
    account_id = await _check_keys(body.provider, cfg)
    a = CloudAccount(name=body.name, provider=body.provider, config_enc=_encrypt(cfg), regions=",".join(body.regions),
                     services=",".join(body.services), sync_secs=body.sync_secs, enabled=body.enabled,
                     alerts_enabled=body.alerts_enabled, costs_enabled=body.costs_enabled, costs_error="",
                     created_at=datetime.now(timezone.utc), aws_account_id=account_id, last_error="")
    try:
        with db.begin_nested():
            db.add(a)
            db.flush()
    except IntegrityError:
        raise HTTPException(409, "An account with that name already exists.")
    return _account_out(a, True)


@router.put("/accounts/{aid}")
async def update(aid: int, body: AccountIn, db: Session = Depends(get_db), _: User = Depends(require_admin)):
    a = _get(db, aid)
    if body.provider != (a.provider or "aws"):
        raise HTTPException(422, "The provider of an account can't be changed. Add a new account instead.")
    try:
        old = notify.decrypt_config(a.config_enc)
    except notify.ChannelConfigError:
        old = {}
    cfg = body.config(old)
    if cfg != old:
        a.aws_account_id = await _check_keys(body.provider, cfg)
        a.config_enc = _encrypt(cfg)
        a.costs_at = None                                  # new credentials: read costs again soon
    if body.costs_enabled and not a.costs_enabled:
        a.costs_at = None
    a.name, a.regions, a.sync_secs = body.name, ",".join(body.regions), body.sync_secs
    a.services = ",".join(body.services)
    a.enabled, a.alerts_enabled, a.costs_enabled = body.enabled, body.alerts_enabled, body.costs_enabled
    a.last_sync_at = None                                  # re-read soon with the new settings
    try:
        with db.begin_nested():
            db.flush()
    except IntegrityError:
        raise HTTPException(409, "An account with that name already exists.")
    return _account_out(a, True)


@router.delete("/accounts/{aid}", status_code=204)
def remove(aid: int, db: Session = Depends(get_db), _: User = Depends(require_admin)):
    svc.remove_account(db, _get(db, aid))


@router.post("/accounts/{aid}/sync")
async def sync_now(aid: int, db: Session = Depends(get_db), _: User = Depends(require_admin)):
    a = _get(db, aid)
    await run_in_threadpool(svc.sync, db, a)
    return _account_out(a, True)


@router.get("/resources/{rid}/metrics")
async def resource_metrics(rid: int, hours: int = Query(6, ge=1, le=24 * 31), db: Session = Depends(get_db),
                           _: User = Depends(servers_user)):
    r = db.get(CloudResource, rid)
    if r is None:
        raise HTTPException(404, "Resource not found")
    acc = db.get(CloudAccount, r.account_id)
    if (acc.provider or "aws") != "aws":                   # graphs come from CloudWatch only
        return {"kind": r.kind, "period_secs": 300, "hours": hours, "charts": []}
    try:
        cfg = notify.decrypt_config(acc.config_enc)
    except notify.ChannelConfigError as e:
        raise HTTPException(503, str(e))
    try:
        return await run_in_threadpool(svc.metric_history, cfg, r.kind, r.region, r.resource_id, hours)
    except Exception as e:
        raise HTTPException(502, f"CloudWatch: {svc._err(e)}")
