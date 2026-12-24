"""
InfraPulse API — Receives metrics from agents
Improvements:
  - SQL injection protection via table_name whitelist validation
  - /machines endpoint to list registered machines
  - /machines/{table_name}/status endpoint for individual machine status
  - Proper startup/shutdown lifespan handler (replaces deprecated @app.on_event)
"""
import hashlib
import hmac
import re
import json
import logging
import os
from pathlib import Path
from contextlib import asynccontextmanager
from datetime import datetime, timezone

import asyncpg
from fastapi import FastAPI, HTTPException, Header, Request

logging.basicConfig(level=logging.INFO)
log = logging.getLogger("api")

# Settings come from the environment (Docker) or the repo's .env (local runs:
# run_all.py, platform/run_dev.py, plain uvicorn). Real env vars win.
try:
    from pathlib import Path

    from dotenv import load_dotenv
    load_dotenv(Path(__file__).resolve().parents[1] / ".env", override=False)
except ImportError:
    pass

DB_HOST = os.getenv("POSTGRES_HOST")
DB_PORT = int(os.getenv("POSTGRES_PORT", "5432"))
DB_NAME = os.getenv("POSTGRES_DB")
DB_USER = os.getenv("POSTGRES_USER")
DB_PASS = os.getenv("POSTGRES_PASSWORD")
API_SECRET = os.getenv("API_SECRET")

# ── table name safety ────────────────────────────────────────────────────────
# Table names are built from user-supplied system_name + location.
# We only allow lowercase letters, digits, and underscores, max 60 chars.
_TABLE_RE = re.compile(r"^[a-z0-9_]{1,60}$")

def _safe_table_name(system_name: str, location: str) -> str:
    """Build and validate a table name from user input. Raises 400 on bad input."""
    def _slug(s: str) -> str:
        return re.sub(r"[^a-z0-9]+", "_", s.lower().strip()).strip("_")

    table_name = f"machine_{_slug(system_name)}_{_slug(location)}"
    if not _TABLE_RE.match(table_name):
        raise HTTPException(400, f"Invalid system_name/location produces unsafe table name: {table_name!r}")
    return table_name

def _assert_known_table(table_name: str, known: set[str]):
    """Reject table names not in the registry whitelist (prevents 2nd-order injection)."""
    if not _TABLE_RE.match(table_name):
        raise HTTPException(400, "Invalid table_name format")
    if table_name not in known:
        raise HTTPException(404, f"Unknown machine table: {table_name!r}")

# ── pool + registry whitelist ────────────────────────────────────────────────
pool: asyncpg.Pool | None = None
registered_tables: set[str] = set()   # in-memory whitelist populated at startup & registration

async def _load_registered_tables(conn):
    """Populate whitelist from DB (called at startup and after each registration)."""
    rows = await conn.fetch("SELECT table_name FROM machine_registry")
    for r in rows:
        registered_tables.add(r["table_name"])

@asynccontextmanager
async def lifespan(app: FastAPI):
    global pool
    pool = await asyncpg.create_pool(
        host=DB_HOST, port=DB_PORT, database=DB_NAME,
        user=DB_USER, password=DB_PASS,
        # Two uvicorn workers each get a pool — keep the total well inside
        # Postgres' default max_connections alongside the webapp and checker.
        min_size=1, max_size=10, command_timeout=30,
        server_settings={"timezone": "Asia/Kolkata"},
    )
    # Ensure registry table exists and pre-load known tables
    async with pool.acquire() as conn:
        await conn.execute("""
            CREATE TABLE IF NOT EXISTS machine_registry (
                id SERIAL PRIMARY KEY,
                system_name TEXT,
                location TEXT,
                table_name TEXT UNIQUE,
                os_type TEXT,
                hostname TEXT,
                public_ip TEXT,
                registered_at TIMESTAMPTZ DEFAULT NOW(),
                last_seen TIMESTAMPTZ,
                status TEXT DEFAULT 'offline',
                alerts_enabled BOOLEAN NOT NULL DEFAULT TRUE
            )
        """)
        # Idempotent — safe to run on every startup, only matters for DBs
        # created before this column existed.
        await conn.execute("""
            ALTER TABLE machine_registry
            ADD COLUMN IF NOT EXISTS alerts_enabled BOOLEAN NOT NULL DEFAULT TRUE
        """)
        # Seconds between the agent's reports (the platform's offline threshold follows it; migration 0035).
        await conn.execute("ALTER TABLE machine_registry ADD COLUMN IF NOT EXISTS report_interval INTEGER")
        await _load_registered_tables(conn)
    log.info(f"✅ Connected to {DB_HOST} as {DB_USER} — {len(registered_tables)} machines loaded")
    yield
    await pool.close()

# No public Swagger/OpenAPI pages — this API is only for the agents.
app = FastAPI(title="InfraPulse API", lifespan=lifespan,
              docs_url=None, redoc_url=None, openapi_url=None)

# Agent payloads are a few KB; cap them so a key holder can't exhaust memory
# (the whole body is buffered) or bloat the DB with huge JSONB rows.
MAX_BODY_BYTES = 1024 * 1024


async def _read_json(request: Request) -> dict:
    cl = request.headers.get("content-length", "")
    if cl.isdigit() and int(cl) > MAX_BODY_BYTES:
        raise HTTPException(413, "Request body too large")
    body = bytearray()
    async for chunk in request.stream():
        body += chunk
        if len(body) > MAX_BODY_BYTES:
            raise HTTPException(413, "Request body too large")
    try:
        data = json.loads(body)
    except ValueError:
        raise HTTPException(400, "Body must be JSON")
    if not isinstance(data, dict):
        raise HTTPException(400, "Body must be a JSON object")
    return data

# ── auth helper ──────────────────────────────────────────────────────────────
_KEY_CACHE_SECS = 30
_key_cache: dict = {"value": None, "access": None, "at": 0.0}


async def _load_keys() -> None:
    """Agent keys from the Settings page (app_settings): 'agent_api_key' (the
    secret access key) and 'agent_access_key' (the access key ID). Cached
    briefly so a rotation takes effect within _KEY_CACHE_SECS."""
    import time
    now = time.monotonic()
    if _key_cache["at"] and now - _key_cache["at"] < _KEY_CACHE_SECS:
        return
    rows = None
    try:
        async with pool.acquire() as conn:
            rows = {r["key"]: r["value"] for r in await conn.fetch(
                "SELECT key, value FROM app_settings WHERE key IN ('agent_api_key', 'agent_access_key')")}
    except Exception as e:  # pool not open / app_settings not created yet
        log.debug("agent key lookup failed: %s", e)
    if rows is None:            # lookup failed: no cache, try again on the next request
        _key_cache.update(value=None, access=None, at=0.0)
    else:                       # found, or no key set yet: both cached (no query per push)
        _key_cache.update(value=rows.get("agent_api_key") or None,
                          access=rows.get("agent_access_key") if rows.get("agent_api_key") else None, at=now)


async def _current_api_key() -> str:
    """The secret access key (Settings), or API_SECRET before one exists."""
    await _load_keys()
    return _key_cache["value"] or API_SECRET or ""


async def _current_access_key() -> str | None:
    await _load_keys()
    return _key_cache["access"]


def _key_matches(given: str, key: str | None) -> bool:
    return bool(key) and hmac.compare_digest(given.encode(), key.encode())


async def _check_auth(x_api_key: str, x_access_key: str | None = None):
    # Secret access key: the key from Settings (app_settings) or the API_SECRET
    # this container was started with (agents installed before the Settings key
    # existed send API_SECRET). To retire API_SECRET fully, change it in .env
    # as well as regenerating in Settings.
    given = x_api_key or ""
    db_key = await _current_api_key()
    if not (_key_matches(given, db_key) or _key_matches(given, API_SECRET)):
        raise HTTPException(401, "Invalid secret access key")
    # Access key: agents set up with an access key must send the right one.
    # Agents installed before access keys existed send none and still work.
    if x_access_key:
        access = await _current_access_key()
        if access and not _key_matches(x_access_key.strip(), access):
            raise HTTPException(401, "Invalid access key")


async def _ensure_known_table(table_name: str):
    """Like _assert_known_table, but on a cache miss re-checks the DB. Uvicorn
    runs several workers, each with its own in-memory whitelist, so a machine
    registered via worker A was rejected (404) by worker B until a restart."""
    if not _TABLE_RE.match(table_name or ""):
        raise HTTPException(400, "Invalid table_name format")
    if table_name not in registered_tables:
        async with pool.acquire() as conn:
            hit = await conn.fetchval("SELECT 1 FROM machine_registry WHERE table_name=$1", table_name)
        if not hit:
            raise HTTPException(404, f"Unknown machine table: {table_name!r}")
        registered_tables.add(table_name)

# Columns added after the first release. Tables created earlier get them the
# first time this process writes to them (or on register), so agents never
# have to re-register for a new column.
_ADDED_COLUMNS = (("pm2_processes", "JSONB"), ("system_info", "JSONB"), ("docker_info", "JSONB"), ("services_info", "JSONB"),
                  ("inventory_info", "JSONB"), ("fim_info", "JSONB"), ("net_flows", "JSONB"))
_columns_ok: set = set()


async def _ensure_columns(conn, table_name: str):
    if table_name in _columns_ok:
        return
    have = {r["column_name"] for r in await conn.fetch(
        "SELECT column_name FROM information_schema.columns WHERE table_name = $1", table_name)}
    for col, typ in _ADDED_COLUMNS:
        if col not in have:
            await conn.execute(f"ALTER TABLE {table_name} ADD COLUMN IF NOT EXISTS {col} {typ}")
    _columns_ok.add(table_name)


# ── endpoints ────────────────────────────────────────────────────────────────

@app.get("/health")
async def health():
    return {"status": "ok", "time": datetime.now(timezone.utc).isoformat()}


@app.get("/auth-check")
async def auth_check(x_api_key: str = Header(""), x_access_key: str | None = Header(None)):
    """Used by the installers' "Test connection": are these keys accepted?"""
    await _check_auth(x_api_key, x_access_key)
    return {"ok": True}


@app.get("/machines")
async def list_machines(x_api_key: str = Header(...), x_access_key: str | None = Header(None)):
    """Return all registered machines with their current status."""
    await _check_auth(x_api_key, x_access_key)
    async with pool.acquire() as conn:
        rows = await conn.fetch("""
            SELECT system_name, location, table_name, os_type, hostname,
                   public_ip, registered_at, last_seen, status
            FROM machine_registry
            ORDER BY system_name, location
        """)
    return [dict(r) for r in rows]


@app.get("/machines/{table_name}/status")
async def machine_status(table_name: str, x_api_key: str = Header(...), x_access_key: str | None = Header(None)):
    """Return the latest metrics snapshot for a specific machine."""
    await _check_auth(x_api_key, x_access_key)
    await _ensure_known_table(table_name)

    async with pool.acquire() as conn:
        reg = await conn.fetchrow(
            "SELECT * FROM machine_registry WHERE table_name = $1", table_name
        )
        if not reg:
            raise HTTPException(404, "Machine not found")

        latest = await conn.fetchrow(
            f"SELECT * FROM {table_name} ORDER BY ts DESC LIMIT 1"  # safe: validated above
        )

    result = dict(reg)
    if latest:
        result["latest_metrics"] = dict(latest)
    return result


@app.post("/register")
async def register(request: Request, x_api_key: str = Header(...), x_access_key: str | None = Header(None)):
    await _check_auth(x_api_key, x_access_key)

    data = await _read_json(request)
    system_name = data.get("system_name")
    location = data.get("location")

    if not system_name or not location:
        raise HTTPException(400, "system_name and location required")

    table_name = _safe_table_name(system_name, location)

    async with pool.acquire() as conn:
        await conn.execute("""
            INSERT INTO machine_registry
                (system_name, location, table_name, os_type, hostname, public_ip, last_seen, status)
            VALUES ($1, $2, $3, $4, $5, $6, NOW(), 'online')
            ON CONFLICT (table_name) DO UPDATE
            SET last_seen=NOW(), os_type=$4, hostname=$5, public_ip=$6
        """, system_name, location, table_name,
            data.get("os_type"), data.get("hostname"), data.get("public_ip"))
        interval = data.get("interval")
        if isinstance(interval, int) and not isinstance(interval, bool) and 1 <= interval <= 3600:
            await conn.execute("UPDATE machine_registry SET report_interval = $2 WHERE table_name = $1", table_name, interval)

        await conn.execute(f"""
            CREATE TABLE IF NOT EXISTS {table_name} (
                id SERIAL PRIMARY KEY,
                ts TIMESTAMPTZ DEFAULT NOW(),
                cpu_percent FLOAT,
                cpu_per_core JSONB,
                cpu_freq_mhz FLOAT,
                cpu_temp FLOAT,
                ram_total_gb FLOAT,
                ram_used_gb FLOAT,
                ram_percent FLOAT,
                swap_total_gb FLOAT,
                swap_used_gb FLOAT,
                swap_percent FLOAT,
                gpu_info JSONB,
                disk_partitions JSONB,
                disk_io JSONB,
                net_bytes_sent BIGINT,
                net_bytes_recv BIGINT,
                net_packets_sent BIGINT,
                net_packets_recv BIGINT,
                public_ip TEXT,
                top_processes JSONB,
                pm2_processes JSONB,
                system_info JSONB,
                docker_info JSONB,
                services_info JSONB,
                inventory_info JSONB,
                fim_info JSONB,
                uptime_seconds FLOAT,
                boot_time TIMESTAMPTZ,
                os_version TEXT,
                hostname TEXT,
                status TEXT
            )
        """)
        # Postgres truncates identifiers at 63 chars, so long table names could
        # collide on one index name and leave a table unindexed — hash those.
        idx_name = f"idx_{table_name}_ts"
        if len(idx_name) > 63:
            idx_name = f"idx_{hashlib.md5(table_name.encode()).hexdigest()[:16]}_ts"
        # DDL takes an exclusive lock before the IF NOT EXISTS check; don't let
        # a long-running query on this table stall every insert behind us.
        await conn.execute("SET lock_timeout = '3s'")
        await conn.execute(
            f"CREATE INDEX IF NOT EXISTS {idx_name} ON {table_name}(ts DESC)"
        )
        # CREATE TABLE IF NOT EXISTS above is a no-op for machines that
        # already registered before this column existed — this explicit
        # ALTER runs every time (register() is called on every agent
        # restart), so already-registered machines pick up new columns
        # automatically the next time their agent restarts, with no manual
        # per-table SQL needed.
        await _ensure_columns(conn, table_name)
        await conn.execute("RESET lock_timeout")
        await _load_registered_tables(conn)

    log.info(f"✅ Registered: {system_name} ({location}) → {table_name}")
    return {"table_name": table_name}


@app.post("/metrics")
async def metrics(request: Request, x_api_key: str = Header(...), x_access_key: str | None = Header(None)):
    await _check_auth(x_api_key, x_access_key)

    data = await _read_json(request)
    table_name = data.get("table_name")

    if not table_name:
        raise HTTPException(400, "table_name required")

    # Validate against whitelist — prevents SQL injection via table_name
    await _ensure_known_table(table_name)

    cpu_per_core    = json.dumps(data.get("cpu_per_core"))    if data.get("cpu_per_core")    else None
    gpu_info        = json.dumps(data.get("gpu_info"))        if data.get("gpu_info")        else None
    disk_partitions = json.dumps(data.get("disk_partitions")) if data.get("disk_partitions") else None
    disk_io         = json.dumps(data.get("disk_io"))         if data.get("disk_io")         else None
    top_processes   = json.dumps(data.get("top_processes"))   if data.get("top_processes")   else None
    pm2_processes   = json.dumps(data.get("pm2_processes"))   if data.get("pm2_processes")   else None
    system_info     = json.dumps(data.get("system_info"))     if isinstance(data.get("system_info"), dict) else None
    docker_info     = json.dumps(data.get("docker_info"))     if isinstance(data.get("docker_info"), dict) else None
    services_info   = json.dumps(data.get("services_info"))   if isinstance(data.get("services_info"), dict) else None
    inventory_info  = json.dumps(data.get("inventory_info"))  if isinstance(data.get("inventory_info"), dict) else None
    fim_info        = json.dumps(data.get("fim_info"))        if isinstance(data.get("fim_info"), dict) else None
    net_flows       = json.dumps(data.get("net_flows"))       if isinstance(data.get("net_flows"), dict) else None

    boot_time_str = data.get("boot_time")
    try:
        boot_time = datetime.fromisoformat(boot_time_str) if boot_time_str else None
    except (TypeError, ValueError):
        boot_time = None  # malformed value from an agent shouldn't 500 the whole push

    async with pool.acquire() as conn:
        # Deleted in InfraPulse (Servers → Delete) while this worker still had it cached:
        # answer 404 so the agent registers again, instead of failing on a missing table.
        # (The UPDATE doubles as the existence check: one round trip, not two.)
        if not await conn.fetchval("""
            UPDATE machine_registry
            SET last_seen=NOW(), public_ip=$2, hostname=$3
            WHERE table_name=$1
            RETURNING 1
        """, table_name, data.get("public_ip"), data.get("hostname")):
            registered_tables.discard(table_name)
            _columns_ok.discard(table_name)
            raise HTTPException(404, f"Unknown machine table: {table_name!r}")
        if table_name not in _columns_ok:
            await conn.execute("SET lock_timeout = '3s'")
            try:
                await _ensure_columns(conn, table_name)
            finally:
                await conn.execute("RESET lock_timeout")

        await conn.execute(f"""
            INSERT INTO {table_name} (
                cpu_percent, cpu_per_core, cpu_freq_mhz, cpu_temp,
                ram_total_gb, ram_used_gb, ram_percent,
                swap_total_gb, swap_used_gb, swap_percent,
                gpu_info, disk_partitions, disk_io,
                net_bytes_sent, net_bytes_recv, net_packets_sent, net_packets_recv,
                public_ip, top_processes, pm2_processes, uptime_seconds, boot_time, os_version, hostname, status,
                system_info, docker_info, services_info, inventory_info, fim_info, net_flows
            ) VALUES (
                $1,$2,$3,$4,$5,$6,$7,$8,$9,$10,
                $11,$12,$13,$14,$15,$16,$17,$18,$19,$20,$21,$22,$23,$24,$25,$26,$27,$28,$29,$30,$31
            )
        """,
        data.get("cpu_percent"), cpu_per_core, data.get("cpu_freq_mhz"), data.get("cpu_temp"),
        data.get("ram_total_gb"), data.get("ram_used_gb"), data.get("ram_percent"),
        data.get("swap_total_gb"), data.get("swap_used_gb"), data.get("swap_percent"),
        gpu_info, disk_partitions, disk_io,
        data.get("net_bytes_sent"), data.get("net_bytes_recv"),
        data.get("net_packets_sent"), data.get("net_packets_recv"),
        data.get("public_ip"), top_processes, pm2_processes, data.get("uptime_seconds"),
        boot_time, data.get("os_version"), data.get("hostname"), data.get("status"), system_info,
        docker_info, services_info, inventory_info, fim_info, net_flows)

    return {"status": "ok"}


# ── logs ─────────────────────────────────────────────────────────────────────
# Warning / error entries from journald, log files, PM2 error logs and the
# Windows Event Log (agent/logmon.py). Stored in log_entries, which the
# platform's migration 0008 creates; purged with the data retention setting.
LOG_LEVELS = {"emergency", "alert", "critical", "error", "warning", "notice", "info", "debug"}
MAX_LOG_ENTRIES = 1000
MAX_LOG_MESSAGE = 4000
_CTRL_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f]")


def _clean_log_entries(entries) -> list[tuple]:
    """Validate an agent's batch → rows (ts, source, app, level, message). Bad items are skipped."""
    if not isinstance(entries, list):
        raise HTTPException(400, "entries must be a list")
    if len(entries) > MAX_LOG_ENTRIES:
        raise HTTPException(413, f"At most {MAX_LOG_ENTRIES} log entries per request")
    now = datetime.now(timezone.utc)
    rows = []
    for e in entries:
        if not isinstance(e, dict):
            continue
        level = str(e.get("level") or "").lower()
        if level not in LOG_LEVELS:
            continue
        try:
            ts = datetime.fromisoformat(str(e.get("ts") or "").replace("Z", "+00:00"))
            if ts.tzinfo is None:
                ts = ts.replace(tzinfo=timezone.utc)
        except ValueError:
            ts = now
        if abs((ts - now).total_seconds()) > 7 * 86400:      # wildly wrong clock: use arrival time
            ts = now
        msg = _CTRL_RE.sub("", str(e.get("message") or ""))[:MAX_LOG_MESSAGE]
        if not msg.strip():
            continue
        rows.append((ts, _CTRL_RE.sub("", str(e.get("source") or ""))[:120],
                     _CTRL_RE.sub("", str(e.get("app") or ""))[:120], level, msg))
    return rows


@app.post("/logs")
async def logs(request: Request, x_api_key: str = Header(...), x_access_key: str | None = Header(None)):
    await _check_auth(x_api_key, x_access_key)
    data = await _read_json(request)
    table_name = data.get("table_name")
    if not table_name:
        raise HTTPException(400, "table_name required")
    await _ensure_known_table(table_name)
    rows = _clean_log_entries(data.get("entries"))
    if not rows:
        return {"status": "ok", "stored": 0}
    try:
        async with pool.acquire() as conn:
            await conn.executemany(
                "INSERT INTO log_entries (ts, received_at, server_table, source, app, level, message) "
                "VALUES ($1, NOW(), $2, $3, $4, $5, $6)",
                [(ts, table_name, src, app_, lvl, msg) for ts, src, app_, lvl, msg in rows])
    except asyncpg.UndefinedTableError:
        raise HTTPException(503, "Log storage is not set up yet: run the platform migrations (alembic upgrade head).")
    return {"status": "ok", "stored": len(rows)}


# ── recovery actions (opt-in per machine; see agent/actions.py) ───────────────
# The platform stores admin-approved actions in automation_actions (migration
# 0012). Agents that opted in poll here, run what was approved for their own
# machine, and report the result. Nothing is ever pushed to an agent.
ACTION_IDS = {"pm2_restart", "service_restart", "docker_restart", "agent_update"}
# Files an agent may fetch for a pushed update (it checks each one against the signed manifest).
AGENT_DIR = Path(__file__).resolve().parents[1] / "agent"
AGENT_FILES = ("agent.py", "hwinfo.py", "appmon.py", "logmon.py", "inventory.py", "actions.py")
# The Windows agent the platform hands out (fetched / built by platform/backend/app/services/windows_agent.py).
WIN_EXE = Path(__file__).resolve().parents[1] / "platform" / "backend" / "downloads" / "InfraPulseAgent.exe"
_VERSION_RE = re.compile(r"^[0-9a-f]{12}$")
ACTION_TTL_MINUTES = 10
ACTION_RESULT_MINUTES = 15


async def _action_event(conn, action_id: int, kind: str, message: str):
    await conn.execute("INSERT INTO automation_events (action_id, at, kind, message) VALUES ($1, NOW(), $2, $3)",
                       action_id, kind, message[:2000])


@app.post("/actions/poll")
async def actions_poll(request: Request, x_api_key: str = Header(...), x_access_key: str | None = Header(None)):
    await _check_auth(x_api_key, x_access_key)
    data = await _read_json(request)
    table_name = data.get("table_name") or ""
    await _ensure_known_table(table_name)
    allowed = sorted({a for a in (data.get("allowed") or []) if a in ACTION_IDS}) if isinstance(data.get("allowed"), list) else []
    version = data.get("version") if isinstance(data.get("version"), str) and _VERSION_RE.match(data.get("version") or "") else None
    try:
        async with pool.acquire() as conn:
            async with conn.transaction():
                await conn.execute("UPDATE machine_registry SET actions_allowed = $2, actions_seen_at = NOW() WHERE table_name = $1",
                                   table_name, ",".join(allowed))
                if version:
                    try:
                        async with conn.transaction():          # savepoint: column added by platform migration 0034
                            await conn.execute("UPDATE machine_registry SET agent_version = $2 WHERE table_name = $1", table_name, version)
                    except asyncpg.UndefinedColumnError:
                        pass
                expired = await conn.fetch(
                    """UPDATE automation_actions SET status = 'expired', finished_at = NOW(),
                              output = 'Not picked up by the agent within ' || $2 || ' minutes of approval.'
                       WHERE table_name = $1 AND status = 'approved' AND approved_at < NOW() - make_interval(mins => $3)
                       RETURNING id""", table_name, str(ACTION_TTL_MINUTES), ACTION_TTL_MINUTES)
                for r in expired:
                    await _action_event(conn, r["id"], "expired", "Not picked up in time.")
                # Delivered but no result ever came back (agent restarted mid-action, network gone): don't show it running forever.
                lost = await conn.fetch(
                    """UPDATE automation_actions SET status = 'failed', finished_at = NOW(),
                              output = 'The agent took it but never reported a result. Check the target on the server.'
                       WHERE table_name = $1 AND status = 'sent' AND sent_at < NOW() - make_interval(mins => $2)
                       RETURNING id""", table_name, ACTION_RESULT_MINUTES)
                for r in lost:
                    await _action_event(conn, r["id"], "failed", "No result from the agent.")
                if not allowed:
                    return {"actions": []}
                # Emergency stop (platform Settings → Security): deliver nothing.
                stopped = await conn.fetchval("SELECT value FROM app_settings WHERE key = 'automation_enabled'")
                if stopped == "0":
                    return {"actions": []}
                rows = await conn.fetch(
                    """UPDATE automation_actions SET status = 'sent', sent_at = NOW()
                       WHERE id IN (SELECT id FROM automation_actions WHERE table_name = $1 AND status = 'approved'
                                    AND action = ANY($2::text[]) ORDER BY approved_at LIMIT 5 FOR UPDATE SKIP LOCKED)
                       RETURNING id, action, target, approved_at""", table_name, allowed)
                for r in rows:
                    await _action_event(conn, r["id"], "sent", "Delivered to the agent.")
    except (asyncpg.UndefinedTableError, asyncpg.UndefinedColumnError):
        return {"actions": []}                       # platform migrations not applied yet
    return {"actions": [{"id": r["id"], "action": r["action"],
                         "target": json.loads(r["target"]) if isinstance(r["target"], str) else r["target"],
                         "approved_at": r["approved_at"].isoformat()} for r in rows]}


@app.get("/agent/files/{name}")
async def agent_file(name: str, x_api_key: str = Header(...), x_access_key: str | None = Header(None)):
    """One agent source file for a pushed update (LF endings, as the installer serves it). Only agents with the
    keys can fetch it, and the agent accepts it only if its SHA-256 matches the manifest an admin's click signed."""
    await _check_auth(x_api_key, x_access_key)
    if name == WIN_EXE.name:
        from fastapi.responses import FileResponse  # noqa: PLC0415
        if not WIN_EXE.exists():
            raise HTTPException(404, "No Windows agent build on this server")
        return FileResponse(WIN_EXE, media_type="application/vnd.microsoft.portable-executable")
    if name not in AGENT_FILES:
        raise HTTPException(404, "Unknown file")
    from fastapi.responses import Response  # noqa: PLC0415
    return Response((AGENT_DIR / name).read_bytes().replace(bytes([13, 10]), bytes([10])), media_type="text/x-python")


@app.get("/agent/update-key")
async def agent_update_key(x_api_key: str = Header(...), x_access_key: str | None = Header(None)):
    """The platform's public key for signed agent updates (Windows agents pin it at setup)."""
    await _check_auth(x_api_key, x_access_key)
    async with pool.acquire() as conn:
        key = await conn.fetchval("SELECT value FROM app_settings WHERE key = 'agent_update_public_key'")
    if not key:
        raise HTTPException(404, "Open Agents in InfraPulse once so the server creates its update key.")
    from fastapi.responses import PlainTextResponse  # noqa: PLC0415
    return PlainTextResponse(key)


@app.post("/actions/result")
async def actions_result(request: Request, x_api_key: str = Header(...), x_access_key: str | None = Header(None)):
    await _check_auth(x_api_key, x_access_key)
    data = await _read_json(request)
    table_name = data.get("table_name") or ""
    await _ensure_known_table(table_name)
    try:
        action_id = int(data.get("id"))
    except (TypeError, ValueError):
        raise HTTPException(400, "id required")
    ok = data.get("ok") is True
    output = str(data.get("output") or "")[:4000]
    try:
        async with pool.acquire() as conn:
            async with conn.transaction():
                # Only the machine the action was sent to can report on it.
                row = await conn.fetchrow(
                    """UPDATE automation_actions SET status = $3, finished_at = NOW(), output = $4
                       WHERE id = $1 AND table_name = $2 AND status = 'sent' RETURNING id""",
                    action_id, table_name, "succeeded" if ok else "failed", output)
                if not row:
                    raise HTTPException(404, "No action waiting for this result")
                await _action_event(conn, action_id, "succeeded" if ok else "failed", output)
    except asyncpg.UndefinedTableError:
        raise HTTPException(503, "Recovery actions are not set up on the server yet.")
    return {"status": "ok"}


if __name__ == "__main__":
    import uvicorn
    uvicorn.run(app, host=os.getenv("API_HOST", "0.0.0.0"), port=int(os.getenv("API_PORT", "8000")))