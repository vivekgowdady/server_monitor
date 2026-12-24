import os

os.environ["PLATFORM_SECRET"] = "t" * 64
os.environ["SESSION_COOKIE_SECURE"] = "0"
os.environ["PLATFORM_ENGINE"] = "0"
os.environ["API_PORT"] = "8000"  # tests expect the default ingest port, whatever .env says
os.environ["PLATFORM_SELF_TRACE"] = "0"  # tests that want tracing turn it on themselves
os.environ["PLATFORM_AGENT_FETCH"] = "0"  # never build or download the Windows exe during tests

import pyotp  # noqa: E402
import pytest  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402
from sqlalchemy import create_engine  # noqa: E402
from sqlalchemy.orm import sessionmaker  # noqa: E402
from sqlalchemy.pool import StaticPool  # noqa: E402
from werkzeug.security import generate_password_hash  # noqa: E402

from app.core import security  # noqa: E402
from app.core.db import Base, get_db  # noqa: E402
from app.main import app  # noqa: E402
from app.models import audit as _audit_models  # noqa: E402,F401
from app.models import automation as _automation_models  # noqa: E402,F401
from app.models import backup as _backup_models  # noqa: E402,F401
from app.models import check as _check_models  # noqa: E402,F401
from app.models import dbhealth as _dbhealth_models  # noqa: E402,F401
from app.models import cloud as _cloud_models  # noqa: E402,F401
from app.models import incident as _incident_models  # noqa: E402,F401
from app.models import log as _log_models  # noqa: E402,F401
from app.models import oncall as _oncall_models  # noqa: E402,F401
from app.models import network as _network_models  # noqa: E402,F401
from app.models import security as _security_models  # noqa: E402,F401
from app.models import slo as _slo_models  # noqa: E402,F401
from app.models import trace as _trace_models  # noqa: E402,F401
from app.models import virtualization as _virt_models  # noqa: E402,F401
from app.models.user import User  # noqa: E402

HDR = {"X-Requested-With": "XMLHttpRequest"}
TOTP_SECRET = pyotp.random_base32()


@pytest.fixture
def db_session():
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False},
                           poolclass=StaticPool)
    Base.metadata.create_all(engine)
    with engine.begin() as conn:  # legacy table the access checks read
        for ddl in (
            "CREATE TABLE user_server_access (user_id INTEGER, table_name TEXT)",
            "CREATE TABLE user_hospital_access (user_id INTEGER, hospital_id INTEGER)",
            """CREATE TABLE machine_registry (table_name TEXT, system_name TEXT, location TEXT, os_type TEXT,
                   hostname TEXT, public_ip TEXT, registered_at TIMESTAMP, last_seen TIMESTAMP, status TEXT,
                   alerts_enabled BOOLEAN DEFAULT 1, actions_allowed TEXT, actions_seen_at TIMESTAMP, agent_version TEXT,
                   organization TEXT DEFAULT '', department TEXT DEFAULT '', report_interval INTEGER)""",
            """CREATE TABLE alert_config (id INTEGER PRIMARY KEY, alert_type TEXT UNIQUE, enabled BOOLEAN DEFAULT 1,
                   threshold FLOAT, cooldown_minutes INTEGER DEFAULT 10, notify_emails TEXT DEFAULT '', updated_at TIMESTAMP)""",
            "INSERT INTO alert_config (alert_type, enabled, threshold) VALUES ('offline', 1, NULL), ('online', 0, NULL), "
            "('cpu', 1, 90), ('ram', 1, 90), ('disk', 1, 85), ('temp', 1, 80)",
            """CREATE TABLE machine_alert_overrides (id INTEGER PRIMARY KEY, table_name TEXT, alert_type TEXT,
                   enabled BOOLEAN DEFAULT 1, threshold FLOAT, cooldown_minutes INTEGER DEFAULT 10,
                   notify_emails TEXT DEFAULT '', updated_at TIMESTAMP, UNIQUE (table_name, alert_type))""",
            "CREATE TABLE dvr_hospitals (id INTEGER PRIMARY KEY, name TEXT UNIQUE)",
            "CREATE TABLE dvr_locations (id INTEGER PRIMARY KEY, hospital_id INTEGER, name TEXT, UNIQUE (hospital_id, name))",
            """CREATE TABLE dvr_devices (id INTEGER PRIMARY KEY, location_id INTEGER, name TEXT, ip TEXT,
                   port INTEGER DEFAULT 80, status TEXT DEFAULT 'unknown', last_seen TIMESTAMP, went_offline TIMESTAMP,
                   alert_sent BOOLEAN DEFAULT 0, fail_count INTEGER DEFAULT 0)""",
            "CREATE TABLE dvr_settings (key TEXT PRIMARY KEY, value TEXT)",
            "INSERT INTO dvr_settings VALUES ('ping_interval_sec', '30'), ('alerts_enabled', '1'), ('alert_emails', 'cctv@x.com')",
            "CREATE TABLE app_settings (key TEXT PRIMARY KEY, value TEXT)",
            "CREATE TABLE user_avatars (user_id INTEGER PRIMARY KEY, image BLOB, updated_at TIMESTAMP)",
            "CREATE TABLE alert_recipients (id INTEGER PRIMARY KEY, email TEXT UNIQUE, label TEXT)",
            "INSERT INTO user_server_access VALUES (2, 'machine_allowed_one')",
            "INSERT INTO machine_registry (table_name, system_name, location, status) VALUES ('machine_allowed_one', 'srv1', 'site1', 'online')",
            "INSERT INTO dvr_hospitals VALUES (7, 'City Hospital')",
            "INSERT INTO dvr_locations VALUES (70, 7, 'Ground Floor')",
            "INSERT INTO dvr_devices VALUES (700, 70, 'DVR-01', '10.1.1.5', 80, 'online', NULL, NULL, 0, 0)",
            "INSERT INTO dvr_devices VALUES (701, 70, 'DVR-02', '10.1.1.6', 80, 'offline', NULL, NULL, 1, 3)",
            "INSERT INTO user_hospital_access VALUES (2, 7)",
            "INSERT INTO app_settings VALUES ('agent_api_key', 'old-key')",
            # DB Monitor (legacy schema, simplified for SQLite)
            """CREATE TABLE dbmon_connections (id INTEGER PRIMARY KEY, name TEXT UNIQUE, host TEXT, port INTEGER,
                   dbname TEXT, username TEXT, password TEXT, created_at TIMESTAMP)""",
            """CREATE TABLE dbmon_watches (id INTEGER PRIMARY KEY, conn_id INTEGER, schema_name TEXT, table_name TEXT,
                   display_name TEXT, group_name TEXT, monitoring BOOLEAN DEFAULT 1, alerts_enabled BOOLEAN DEFAULT 1,
                   alert_emails TEXT DEFAULT '', last_check TEXT, last_checked_at TIMESTAMP,
                   UNIQUE (conn_id, schema_name, table_name))""",
            """CREATE TABLE dbmon_watch_locations (id INTEGER PRIMARY KEY, watch_id INTEGER, location_value TEXT,
                   monitoring BOOLEAN DEFAULT 1, alerts_enabled BOOLEAN DEFAULT 1, alert_emails TEXT DEFAULT '',
                   last_seen TIMESTAMP, recent_rows INTEGER)""",
            """CREATE TABLE dbmon_watch_areas (id INTEGER PRIMARY KEY, watch_id INTEGER, location_value TEXT,
                   area_value TEXT, monitoring BOOLEAN DEFAULT 1, alerts_enabled BOOLEAN DEFAULT 1,
                   alert_emails TEXT DEFAULT '', last_seen TIMESTAMP, recent_rows INTEGER)""",
            "INSERT INTO dbmon_connections VALUES (1, 'prod', 'db.internal', 5432, 'feeds', 'reader', 's3cret-pw', NULL)",
            """INSERT INTO dbmon_watches VALUES (10, 1, 'public', 'cam_events', 'Cameras', 'City Hospital', 1, 1,
                   'ops@x.com', '{"is_dead": false, "total_rows": 1000, "rows_last_5min": 50, "rows_last_1min": 9,
                   "last_row_time": "2026-12-01T10:00:00", "time_col": "ts", "location_col": "Location",
                   "area_col": "Area"}', NULL)""",
            """INSERT INTO dbmon_watches VALUES (11, 1, 'public', 'billing', NULL, NULL, 1, 1, '',
                   '{"error": "connection to server at db.internal (10.0.0.5) failed"}', NULL)""",
            "INSERT INTO dbmon_watch_locations VALUES (100, 10, 'Vatika', 1, 1, 'loc@x.com', NULL, 12)",
            "INSERT INTO dbmon_watch_locations VALUES (101, 10, 'JP Nagar', 1, 1, '', NULL, 0)",
            "INSERT INTO dbmon_watch_areas VALUES (200, 10, 'Vatika', 'Reception', 1, 1, '', NULL, 12)",
        ):
            conn.exec_driver_sql(ddl)
    Session = sessionmaker(bind=engine, expire_on_commit=False)
    with Session() as s:
        from app.models.incident import DEFAULT_RULES, IncidentRule
        s.add_all([IncidentRule(rule=r, enabled=True, severity=sev, threshold=t, for_minutes=m)
                   for r, _label, sev, t, m in DEFAULT_RULES])
        s.add_all([
            User(id=1, username="admin", email="admin@example.com", role="admin",
                 password_hash=generate_password_hash("Admin@123"), is_active=True),
            User(id=2, username="viewer", email="viewer@example.com", role="user",
                 password_hash=generate_password_hash("Viewer@123"), is_active=True),
            User(id=3, username="locked", email="locked@example.com", role="user",
                 password_hash=generate_password_hash("Locked@123"), is_active=False),
            User(id=4, username="otp", email="otp@example.com", role="user",
                 password_hash=generate_password_hash("Otp@12345"), is_active=True,
                 totp_secret=TOTP_SECRET, totp_enabled=True),
        ])
        s.commit()

    def _get_db():
        s = Session()
        try:
            yield s
            s.commit()
        finally:
            s.close()

    app.dependency_overrides[get_db] = _get_db
    yield Session
    app.dependency_overrides.clear()


@pytest.fixture
def client(db_session):
    for limiter in (security.login_limiter, security.two_factor_limiter):
        limiter._hits.clear()
    security._used_codes.clear()
    from app.services import policy
    policy.reset_cache()
    return TestClient(app)
