"""
Cloud collector for Infrastructure → Cloud resources. AWS lives here; Azure and
Google Cloud are in cloud_azure.py / cloud_gcp.py and share sync() / apply().

AWS read-only API calls:

  sts:GetCallerIdentity          check the keys, learn the account id
  ec2:DescribeInstances          state, type, IPs, AZ, Name tag
  ec2:DescribeInstanceStatus     system / instance status checks
  rds:DescribeDBInstances        status, engine, class, storage, Multi-AZ
  s3:ListAllMyBuckets, s3:GetBucketLocation
  cloudwatch:GetMetricData       EC2 / RDS CPU, RDS free storage, S3 size / objects
  ce:GetCostAndUsage             month-to-date and last-month spend (only when costs are on;
                                 at most every 6 hours because AWS bills each request)

Health: ok | impaired (failed status check, broken RDS state) | stopped | unknown.
A sync only removes resources from the (service, region) scopes it read
successfully, so a permission error never makes resources "disappear".
"""
import logging
import threading
import time
from datetime import datetime, timedelta, timezone

from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from app.core.db import lock_connection
from app.models.cloud import KINDS, PROVIDER_KINDS, CloudAccount, CloudResource
from app.services import notify

log = logging.getLogger("cloud")

RUNNER_LOCK_ID = 74210405
TICK_SECS = 30
RDS_BAD = {"failed", "storage-full", "restore-error", "inaccessible-encryption-credentials",
           "incompatible-network", "incompatible-option-group", "incompatible-parameters", "incompatible-restore",
           "insufficient-capacity", "storage-config-upgrade"}
RDS_STOPPED = {"stopped", "stopping"}
# Permissions each service needs (sts:GetCallerIdentity is always used; CloudWatch for CPU / sizes).
SERVICE_ACTIONS = {
    "ec2": ["ec2:DescribeInstances", "ec2:DescribeInstanceStatus", "ec2:DescribeRegions"],
    "rds": ["rds:DescribeDBInstances"],
    "s3": ["s3:ListAllMyBuckets", "s3:GetBucketLocation"],
}
COST_ACTIONS = ["ce:GetCostAndUsage"]
COST_REFRESH_SECS = 6 * 3600
HTTP_TRANSPORT = None          # tests put an httpx.MockTransport here (Azure / Google Cloud REST calls)
IAM_POLICY = {
    "Version": "2012-10-17",
    "Statement": [{"Sid": "InfraPulseReadOnly", "Effect": "Allow", "Resource": "*", "Action": [
        "sts:GetCallerIdentity", "ec2:DescribeInstances", "ec2:DescribeInstanceStatus", "ec2:DescribeRegions",
        "rds:DescribeDBInstances", "s3:ListAllMyBuckets", "s3:GetBucketLocation", "cloudwatch:GetMetricData",
        "ce:GetCostAndUsage"]}],
}


class CloudError(Exception):
    pass


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def http():
    """HTTP client for the Azure / Google Cloud REST APIs."""
    import httpx  # noqa: PLC0415
    return httpx.Client(timeout=httpx.Timeout(20, connect=8), transport=HTTP_TRANSPORT, follow_redirects=False)


def _boto():
    import boto3  # noqa: PLC0415  (only needed when cloud accounts exist)
    from botocore.config import Config  # noqa: PLC0415
    return boto3, Config(connect_timeout=8, read_timeout=20, retries={"max_attempts": 3, "mode": "standard"})


def session(cfg: dict):
    boto3, _ = _boto()
    return boto3.Session(aws_access_key_id=cfg.get("access_key_id"), aws_secret_access_key=cfg.get("secret_access_key"))


def client(sess, service: str, region: str):
    _, conf = _boto()
    return sess.client(service, region_name=region, config=conf)


def _err(e: Exception) -> str:
    code = getattr(e, "response", {}).get("Error", {}).get("Code") if hasattr(e, "response") else None
    msg = getattr(e, "response", {}).get("Error", {}).get("Message") if hasattr(e, "response") else None
    return f"{code}: {msg}" if code else f"{type(e).__name__}: {e}"


def identity(sess) -> str:
    try:
        return client(sess, "sts", "us-east-1").get_caller_identity()["Account"]
    except Exception as e:
        raise CloudError(f"AWS rejected the keys ({_err(e)})") from e


def _tag(tags, key="Name") -> str:
    for t in tags or []:
        if t.get("Key") == key:
            return str(t.get("Value") or "")
    return ""


def _metrics(sess, region: str, queries: list[tuple[str, str, list[dict], str, int, int]]) -> dict[str, float]:
    """{key: latest value} for (key, namespace, dimensions, metric, period, minutes) queries."""
    out: dict[str, float] = {}
    if not queries:
        return out
    cw = client(sess, "cloudwatch", region)
    now = utcnow()
    for i in range(0, len(queries), 400):
        chunk = queries[i:i + 400]
        start = now - timedelta(minutes=max(q[5] for q in chunk))
        ids = {f"q{n}": q[0] for n, q in enumerate(chunk)}
        req = [{"Id": f"q{n}", "ReturnData": True, "MetricStat": {
            "Metric": {"Namespace": ns, "MetricName": metric, "Dimensions": dims}, "Period": period, "Stat": "Average"}}
            for n, (_, ns, dims, metric, period, _m) in enumerate(chunk)]
        token = None
        while True:
            kw = {"MetricDataQueries": req, "StartTime": start, "EndTime": now, "ScanBy": "TimestampDescending"}
            if token:
                kw["NextToken"] = token
            r = cw.get_metric_data(**kw)
            for res in r.get("MetricDataResults", []):
                if res.get("Values") and ids[res["Id"]] not in out:
                    out[ids[res["Id"]]] = float(res["Values"][0])
            token = r.get("NextToken")
            if not token:
                break
    return out


def collect_ec2(sess, region: str) -> list[dict]:
    ec2 = client(sess, "ec2", region)
    found = []
    for page in ec2.get_paginator("describe_instances").paginate():
        for res in page.get("Reservations", []):
            for i in res.get("Instances", []):
                state = i.get("State", {}).get("Name", "")
                if state in ("terminated", "shutting-down"):
                    continue
                found.append(i)
    status = {}
    for page in ec2.get_paginator("describe_instance_status").paginate(IncludeAllInstances=True):
        for s in page.get("InstanceStatuses", []):
            status[s["InstanceId"]] = (s.get("SystemStatus", {}).get("Status"), s.get("InstanceStatus", {}).get("Status"))
    running = [i["InstanceId"] for i in found if i.get("State", {}).get("Name") == "running"]
    try:
        cpu = _metrics(sess, region, [(iid, "AWS/EC2", [{"Name": "InstanceId", "Value": iid}], "CPUUtilization", 300, 20)
                                      for iid in running])
    except Exception as e:                      # metrics are a bonus: keep the inventory
        log.info("cloudwatch ec2 %s: %s", region, _err(e))
        cpu = {}
    out = []
    for i in found:
        iid, state = i["InstanceId"], i.get("State", {}).get("Name", "")
        sys_s, inst_s = status.get(iid, (None, None))
        if state in ("stopped", "stopping"):
            health, detail = "stopped", "Instance is stopped."
        elif state != "running":
            health, detail = "unknown", f"Instance is {state}."
        elif "impaired" in (sys_s, inst_s):
            failing = [n for n, v in (("system", sys_s), ("instance", inst_s)) if v == "impaired"]
            health, detail = "impaired", f"{' and '.join(failing).capitalize()} status check failed."
        elif sys_s == "ok" and inst_s == "ok":
            health, detail = "ok", "2/2 status checks passed."
        else:
            health, detail = "unknown", f"Status checks: system {sys_s or '—'}, instance {inst_s or '—'}."
        out.append({"kind": "ec2", "region": region, "resource_id": iid, "name": _tag(i.get("Tags")) or iid,
                    "state": state, "health": health, "health_detail": detail, "type": i.get("InstanceType", ""),
                    "cpu_percent": round(cpu[iid], 1) if iid in cpu else None,
                    "details": {"az": i.get("Placement", {}).get("AvailabilityZone"), "private_ip": i.get("PrivateIpAddress"),
                                "public_ip": i.get("PublicIpAddress"), "platform": i.get("PlatformDetails"),
                                "launched": i["LaunchTime"].isoformat() if i.get("LaunchTime") else None,
                                "vpc": i.get("VpcId")}})
    return out


def collect_rds(sess, region: str) -> list[dict]:
    rds = client(sess, "rds", region)
    dbs = []
    for page in rds.get_paginator("describe_db_instances").paginate():
        dbs += page.get("DBInstances", [])
    queries = []
    for d in dbs:
        dim = [{"Name": "DBInstanceIdentifier", "Value": d["DBInstanceIdentifier"]}]
        queries.append((f"cpu|{d['DBInstanceIdentifier']}", "AWS/RDS", dim, "CPUUtilization", 300, 20))
        queries.append((f"free|{d['DBInstanceIdentifier']}", "AWS/RDS", dim, "FreeStorageSpace", 300, 20))
    try:
        met = _metrics(sess, region, queries)
    except Exception as e:
        log.info("cloudwatch rds %s: %s", region, _err(e))
        met = {}
    out = []
    for d in dbs:
        ident, status = d["DBInstanceIdentifier"], d.get("DBInstanceStatus", "")
        alloc = d.get("AllocatedStorage")                       # GiB
        free_b = met.get(f"free|{ident}")
        free_gb = round(free_b / 1024 ** 3, 2) if free_b is not None else None
        if status in RDS_BAD:
            health, detail = "impaired", f"Database status is '{status}'."
        elif status in RDS_STOPPED:
            health, detail = "stopped", "Database is stopped."
        elif status == "available":
            health, detail = "ok", "Available."
            if free_gb is not None and alloc and free_gb / alloc < 0.05:
                health, detail = "impaired", f"Only {free_gb} GB of {alloc} GB storage left."
        else:
            health, detail = "unknown", f"Database is {status}."
        engine = f"{d.get('Engine', '')} {d.get('EngineVersion', '')}".strip()
        out.append({"kind": "rds", "region": region, "resource_id": ident, "name": ident, "state": status,
                    "health": health, "health_detail": detail, "type": f"{engine} · {d.get('DBInstanceClass', '')}",
                    "cpu_percent": round(met[f"cpu|{ident}"], 1) if f"cpu|{ident}" in met else None,
                    "details": {"engine": d.get("Engine"), "engine_version": d.get("EngineVersion"),
                                "class": d.get("DBInstanceClass"), "allocated_gb": alloc, "free_gb": free_gb,
                                "multi_az": d.get("MultiAZ"), "az": d.get("AvailabilityZone"),
                                "endpoint": (d.get("Endpoint") or {}).get("Address"),
                                "public": d.get("PubliclyAccessible")}})
    return out


def collect_s3(sess) -> list[dict]:
    s3 = client(sess, "s3", "us-east-1")
    buckets = s3.list_buckets().get("Buckets", [])
    by_region: dict[str, list] = {}
    for b in buckets:
        try:
            loc = s3.get_bucket_location(Bucket=b["Name"]).get("LocationConstraint") or "us-east-1"
        except Exception:
            loc = "unknown"
        by_region.setdefault("eu-west-1" if loc == "EU" else loc, []).append(b)
    out = []
    for region, items in by_region.items():
        met = {}
        if region != "unknown":
            q = []
            for b in items:
                q.append((f"size|{b['Name']}", "AWS/S3", [{"Name": "BucketName", "Value": b["Name"]},
                          {"Name": "StorageType", "Value": "StandardStorage"}], "BucketSizeBytes", 86400, 3 * 1440))
                q.append((f"objs|{b['Name']}", "AWS/S3", [{"Name": "BucketName", "Value": b["Name"]},
                          {"Name": "StorageType", "Value": "AllStorageTypes"}], "NumberOfObjects", 86400, 3 * 1440))
            try:
                met = _metrics(sess, region, q)
            except Exception as e:
                log.info("cloudwatch s3 %s: %s", region, _err(e))
        for b in items:
            size = met.get(f"size|{b['Name']}")
            objs = met.get(f"objs|{b['Name']}")
            out.append({"kind": "s3", "region": region, "resource_id": b["Name"], "name": b["Name"], "state": "available",
                        "health": "ok", "health_detail": "", "type": "S3 bucket", "cpu_percent": None,
                        "details": {"size_gb": round(size / 1024 ** 3, 3) if size is not None else None,
                                    "objects": int(objs) if objs is not None else None,
                                    "created": b["CreationDate"].isoformat() if b.get("CreationDate") else None}})
    return out


def collect(cfg: dict, regions: list[str], services: tuple[str, ...] = ("ec2", "rds", "s3")) -> dict:
    """Everything one account exposes. Returns resources, the scopes read and the errors.
    Services that aren't selected are not called at all (no permission needed)."""
    sess = session(cfg)
    account_id = identity(sess)
    resources, scopes, errors = [], set(), []
    for region in regions:
        for kind, fn in (("ec2", collect_ec2), ("rds", collect_rds)):
            if kind not in services:
                continue
            try:
                resources += fn(sess, region)
                scopes.add((kind, region))
            except Exception as e:
                errors.append(f"{kind.upper()} {region}: {_err(e)}")
    if "s3" in services:
        try:
            resources += collect_s3(sess)
            scopes.add(("s3", "*"))
        except Exception as e:
            errors.append(f"S3: {_err(e)}")
    return {"account_id": account_id, "resources": resources, "scopes": scopes, "errors": errors}


# ═══════════════════════ costs ═══════════════════════

def month_starts(today) -> tuple:
    """(first day of this month, first day of last month)."""
    this = today.replace(day=1)
    last = (this - timedelta(days=1)).replace(day=1)
    return this, last


def cost_summary(rows: list[tuple[str, str, float, str]], today) -> dict:
    """rows of (month "YYYY-MM", service, amount, currency) → the stored cost shape."""
    this, last = month_starts(today)
    tk, lk = this.strftime("%Y-%m"), last.strftime("%Y-%m")
    per: dict[str, list[float]] = {}
    currency = ""
    for month, service, amount, cur in rows:
        if month not in (tk, lk):
            continue
        currency = currency or (cur or "")
        v = per.setdefault(service or "Other", [0.0, 0.0])
        v[0 if month == tk else 1] += float(amount or 0)
    services = [{"name": n, "mtd": round(v[0], 2), "last_month": round(v[1], 2)} for n, v in per.items()
                if abs(v[0]) >= 0.005 or abs(v[1]) >= 0.005]
    services.sort(key=lambda x: (-x["mtd"], -x["last_month"], x["name"]))
    return {"currency": currency or "USD", "mtd": round(sum(v[0] for v in per.values()), 2),
            "last_month": round(sum(v[1] for v in per.values()), 2), "services": services,
            "month": tk, "previous_month": lk, "through": today.isoformat()}


def aws_costs(cfg: dict, today, sess=None) -> dict:
    """Cost Explorer: unblended cost per service, this month so far and last month, in one request."""
    ce = client(sess or session(cfg), "ce", "us-east-1")
    this, last = month_starts(today)
    rows, token = [], None
    while True:
        kw = {"TimePeriod": {"Start": last.isoformat(), "End": (today + timedelta(days=1)).isoformat()},
              "Granularity": "MONTHLY", "Metrics": ["UnblendedCost"], "GroupBy": [{"Type": "DIMENSION", "Key": "SERVICE"}]}
        if token:
            kw["NextPageToken"] = token
        r = ce.get_cost_and_usage(**kw)
        for period in r.get("ResultsByTime", []):
            month = period.get("TimePeriod", {}).get("Start", "")[:7]
            for g in period.get("Groups", []):
                m = g.get("Metrics", {}).get("UnblendedCost", {})
                rows.append((month, (g.get("Keys") or ["Other"])[0], float(m.get("Amount") or 0), m.get("Unit", "USD")))
            if not period.get("Groups"):
                m = period.get("Total", {}).get("UnblendedCost")
                if m:
                    rows.append((month, "Total", float(m.get("Amount") or 0), m.get("Unit", "USD")))
        token = r.get("NextPageToken")
        if not token:
            break
    return cost_summary(rows, today)


def collector_for(provider: str):
    if provider == "azure":
        from app.services import cloud_azure  # noqa: PLC0415
        return cloud_azure.collect
    if provider == "gcp":
        from app.services import cloud_gcp  # noqa: PLC0415
        return cloud_gcp.collect
    return collect


def coster_for(provider: str):
    """Cost reader for a provider, or None (Google Cloud needs a BigQuery billing export)."""
    if provider == "azure":
        from app.services import cloud_azure  # noqa: PLC0415
        return cloud_azure.costs
    if provider == "aws":
        return aws_costs
    return None


def check_credentials(provider: str, cfg: dict) -> str:
    """Account / subscription / project id, or CloudError when the credentials don't work."""
    if provider == "azure":
        from app.services import cloud_azure  # noqa: PLC0415
        return cloud_azure.identity(cfg)
    if provider == "gcp":
        from app.services import cloud_gcp  # noqa: PLC0415
        return cloud_gcp.identity(cfg)
    return identity(session(cfg))


def costs_due(acc: CloudAccount, now: datetime) -> bool:
    if not acc.costs_enabled or (acc.provider or "aws") not in ("aws", "azure"):
        return False
    last = acc.costs_at
    if last is not None and last.tzinfo is None:
        last = last.replace(tzinfo=timezone.utc)
    return last is None or (now - last).total_seconds() >= COST_REFRESH_SECS


def refresh_costs(acc: CloudAccount, cfg: dict, now: datetime, coster=None) -> None:
    fn = coster or coster_for(acc.provider or "aws")
    if fn is None:
        return
    acc.costs_at = now                          # also on failure: never retry faster than every 6 hours
    try:
        acc.costs = fn(cfg, now.date())
        acc.costs_error = ""
    except Exception as e:
        log.info("cloud costs %s: %s", acc.name, _err(e))
        acc.costs_error = _err(e)[:1000] if not isinstance(e, CloudError) else str(e)[:1000]


def apply(db: Session, acc: CloudAccount, result: dict, now: datetime) -> None:
    """Upsert what was found; drop what's gone from the scopes that were read."""
    existing = {(r.kind, r.region, r.resource_id): r
                for r in db.scalars(select(CloudResource).where(CloudResource.account_id == acc.id))}
    seen = set()
    for item in result["resources"]:
        key = (item["kind"], item["region"], item["resource_id"])
        seen.add(key)
        r = existing.get(key)
        if r is None:
            r = CloudResource(account_id=acc.id, first_seen=now, **{k: item[k] for k in ("kind", "region", "resource_id")})
            db.add(r)
        for k in ("name", "state", "health", "health_detail", "type", "cpu_percent", "details"):
            setattr(r, k, item[k])
        r.name, r.type, r.state = (r.name or "")[:255], (r.type or "")[:80], (r.state or "")[:40]
        r.last_seen = now
    scopes = result["scopes"]
    for key, r in existing.items():
        if key in seen:
            continue
        kind, region, _ = key
        if (kind, region) in scopes or (kind, "*") in scopes:
            db.delete(r)


def sync(db: Session, acc: CloudAccount, collector=None, coster=None) -> CloudAccount:
    """Read one account now and store the result (also used by "Sync now"). Costs are
    read too when they're on and the stored figures are older than 6 hours."""
    t0 = time.perf_counter()
    now = utcnow()
    try:
        cfg = notify.decrypt_config(acc.config_enc)
        regions = [r.strip() for r in acc.regions.split(",") if r.strip()]
        services = account_services(acc)
        result = (collector or collector_for(acc.provider or "aws"))(cfg, regions, services)
        apply(db, acc, result, now)
        # A service switched off: forget what was listed for it.
        db.execute(delete(CloudResource).where(CloudResource.account_id == acc.id, CloudResource.kind.notin_(services)))
        acc.aws_account_id = result["account_id"]
        acc.last_error = "; ".join(result["errors"])[:2000]
        if costs_due(acc, now):
            refresh_costs(acc, cfg, now, coster)
    except (CloudError, notify.ChannelConfigError) as e:
        acc.last_error = str(e)[:2000]
    except Exception as e:                      # network etc.: keep the old inventory
        log.warning("cloud sync %s failed: %s", acc.name, e)
        acc.last_error = _err(e)[:2000]
    acc.last_sync_at = now
    acc.last_sync_ms = round((time.perf_counter() - t0) * 1000, 1)
    return acc


def account_services(acc: CloudAccount) -> tuple[str, ...]:
    kinds = PROVIDER_KINDS.get(acc.provider or "aws", KINDS)
    chosen = {s.strip() for s in (acc.services or ",".join(kinds)).split(",")}
    return tuple(k for k in kinds if k in chosen)


def due(db: Session, now: datetime) -> list[CloudAccount]:
    out = []
    for a in db.scalars(select(CloudAccount).where(CloudAccount.enabled.is_(True))):
        last = a.last_sync_at
        if last is not None and last.tzinfo is None:
            last = last.replace(tzinfo=timezone.utc)
        if last is None or (now - last).total_seconds() >= (a.sync_secs or 300):
            out.append(a)
    return out


def tick(session_factory) -> int:
    with session_factory() as db:
        ids = [a.id for a in due(db, utcnow())]
    for aid in ids:                              # one transaction per account
        with session_factory() as db:
            acc = db.get(CloudAccount, aid)
            if acc is not None:
                sync(db, acc)
                db.commit()
    return len(ids)


def remove_account(db: Session, acc: CloudAccount) -> None:
    db.execute(delete(CloudResource).where(CloudResource.account_id == acc.id))
    db.delete(acc)


class CloudRunner(threading.Thread):
    """Background loop; holds a Postgres advisory lock so only one runs."""

    def __init__(self, engine, session_factory):
        super().__init__(name="cloud", daemon=True)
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
                    log.info("Cloud collector started")
                tick(self.session_factory)
            except Exception:
                log.exception("Cloud sync cycle failed")
                if lock_conn is not None:
                    try:
                        lock_conn.close()
                    except Exception:
                        pass
                    lock_conn = None
            self.stop_event.wait(TICK_SECS)
        if lock_conn is not None:
            lock_conn.close()


# ═══════════════════════ graphs (CloudWatch history) ═══════════════════════

# kind → charts: (key, title, unit, [(series name, namespace, metric, stat, scale)])
# unit: "%" | "count" | "bytes" | "bytes/s" | "ops/s" | "ms" | "s"
CHARTS = {
    "rds": [
        ("cpu", "CPU", "%", [("CPU", "AWS/RDS", "CPUUtilization", "Average", 1)]),
        ("connections", "Connections", "count", [("Connections", "AWS/RDS", "DatabaseConnections", "Average", 1)]),
        ("iops", "Read / write IOPS", "ops/s", [("Read", "AWS/RDS", "ReadIOPS", "Average", 1), ("Write", "AWS/RDS", "WriteIOPS", "Average", 1)]),
        ("latency", "Read / write latency", "ms", [("Read", "AWS/RDS", "ReadLatency", "Average", 1000),
                                                  ("Write", "AWS/RDS", "WriteLatency", "Average", 1000)]),
        ("throughput", "Disk throughput", "bytes/s", [("Read", "AWS/RDS", "ReadThroughput", "Average", 1),
                                                      ("Write", "AWS/RDS", "WriteThroughput", "Average", 1)]),
        ("memory", "Freeable memory", "bytes", [("Free memory", "AWS/RDS", "FreeableMemory", "Average", 1),
                                                ("Swap used", "AWS/RDS", "SwapUsage", "Average", 1)]),
        ("storage", "Free storage", "bytes", [("Free storage", "AWS/RDS", "FreeStorageSpace", "Average", 1)]),
        ("network", "Network", "bytes/s", [("In", "AWS/RDS", "NetworkReceiveThroughput", "Average", 1),
                                           ("Out", "AWS/RDS", "NetworkTransmitThroughput", "Average", 1)]),
        ("queue", "Disk queue depth", "count", [("Queue", "AWS/RDS", "DiskQueueDepth", "Average", 1)]),
        ("lag", "Replica lag", "s", [("Lag", "AWS/RDS", "ReplicaLag", "Average", 1)]),
    ],
    "ec2": [
        ("cpu", "CPU", "%", [("CPU", "AWS/EC2", "CPUUtilization", "Average", 1)]),
        ("network", "Network", "bytes/s", [("In", "AWS/EC2", "NetworkIn", "Sum", -1), ("Out", "AWS/EC2", "NetworkOut", "Sum", -1)]),
        ("disk_ops", "Disk read / write operations", "ops/s", [("Read", "AWS/EC2", "EBSReadOps", "Sum", -1),
                                                               ("Write", "AWS/EC2", "EBSWriteOps", "Sum", -1)]),
        ("disk_bytes", "Disk throughput", "bytes/s", [("Read", "AWS/EC2", "EBSReadBytes", "Sum", -1),
                                                      ("Write", "AWS/EC2", "EBSWriteBytes", "Sum", -1)]),
        ("status", "Failed status checks", "count", [("Failed", "AWS/EC2", "StatusCheckFailed", "Maximum", 1)]),
        ("credits", "CPU credit balance", "count", [("Credits", "AWS/EC2", "CPUCreditBalance", "Average", 1)]),
    ],
    "s3": [
        ("size", "Bucket size", "bytes", [("Size", "AWS/S3", "BucketSizeBytes", "Average", 1)]),
        ("objects", "Objects", "count", [("Objects", "AWS/S3", "NumberOfObjects", "Average", 1)]),
    ],
}
_CACHE: dict = {}
CACHE_SECS = 60


def _dims(kind: str, resource_id: str, metric: str) -> list[dict]:
    if kind == "rds":
        return [{"Name": "DBInstanceIdentifier", "Value": resource_id}]
    if kind == "ec2":
        return [{"Name": "InstanceId", "Value": resource_id}]
    storage = "AllStorageTypes" if metric == "NumberOfObjects" else "StandardStorage"
    return [{"Name": "BucketName", "Value": resource_id}, {"Name": "StorageType", "Value": storage}]


def period_for(kind: str, hours: int) -> int:
    if kind == "s3":
        return 86400                                   # S3 storage metrics are daily
    p = 60 if hours <= 3 else 300 if hours <= 24 else 1800 if hours <= 24 * 7 else 3600 * 3
    return max(p, 300) if kind == "ec2" else p        # EC2 basic monitoring: 5 minutes


def metric_history(cfg: dict, kind: str, region: str, resource_id: str, hours: int, now: datetime | None = None,
                   sess=None) -> dict:
    """CloudWatch history for one resource, shaped as charts of [epoch ms, value] series. Cached for a minute."""
    key = (cfg.get("access_key_id"), kind, region, resource_id, hours)
    hit = _CACHE.get(key)
    if hit and time.monotonic() - hit[0] < CACHE_SECS:
        return hit[1]
    charts = CHARTS.get(kind, [])
    now = now or utcnow()
    hours = max(hours, 24 * 14) if kind == "s3" else hours
    period = period_for(kind, hours)
    sess = sess or session(cfg)
    cw = client(sess, "cloudwatch", "us-east-1" if kind == "s3" and region in ("", "*") else region)
    queries, ids = [], {}
    for ci, (_, _, _, series) in enumerate(charts):
        for si, (_, ns, metric, stat, _) in enumerate(series):
            qid = f"m{ci}_{si}"
            ids[qid] = (ci, si)
            queries.append({"Id": qid, "ReturnData": True, "MetricStat": {
                "Metric": {"Namespace": ns, "MetricName": metric, "Dimensions": _dims(kind, resource_id, metric)},
                "Period": period, "Stat": stat}})
    values: dict = {}
    token = None
    while queries:
        kw = {"MetricDataQueries": queries, "StartTime": now - timedelta(hours=hours), "EndTime": now, "ScanBy": "TimestampAscending"}
        if token:
            kw["NextToken"] = token
        r = cw.get_metric_data(**kw)
        for res in r.get("MetricDataResults", []):
            values.setdefault(res["Id"], []).extend(zip(res.get("Timestamps", []), res.get("Values", [])))
        token = r.get("NextToken")
        if not token:
            break
    out = []
    for ci, (ckey, title, unit, series) in enumerate(charts):
        ss = []
        for si, (name, _, _, _, scale) in enumerate(series):
            pts = sorted(values.get(f"m{ci}_{si}", []), key=lambda p: p[0])
            factor = (1 / period) if scale == -1 else scale      # -1: a per-period Sum shown per second
            ss.append({"name": name, "data": [[int(ts.timestamp() * 1000), round(v * factor, 4)] for ts, v in pts]})
        if any(s["data"] for s in ss):
            out.append({"key": ckey, "title": title, "unit": unit, "series": ss})
    result = {"kind": kind, "period_secs": period, "hours": hours, "charts": out}
    _CACHE[key] = (time.monotonic(), result)
    if len(_CACHE) > 500:
        for k in sorted(_CACHE, key=lambda k: _CACHE[k][0])[:250]:
            _CACHE.pop(k, None)
    return result
