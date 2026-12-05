"""
Database health: PostgreSQL, MySQL, MariaDB, MongoDB, Redis, SQL Server and Oracle servers checked with a read-only account.

  db_targets  one database server to check: address, credentials (Fernet-encrypted),
              how often, and its latest full snapshot (connections, long-running and
              blocked queries, slowest statements, replication, sizes)
  db_samples  a few numbers per check, for trends (purged with the metric retention); `metrics`
              holds the per-engine rates and gauges graphed on the detail view (reads/s,
              writes/s, CPU %, memory, cache hit, latency…)
"""
from datetime import datetime

from sqlalchemy import JSON, BigInteger, Boolean, DateTime, Float, ForeignKey, Index, Integer, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base

ENGINES = ("postgresql", "mysql", "mariadb", "mongodb", "redis", "mssql", "oracle")


class DbTarget(Base):
    __tablename__ = "db_targets"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    name: Mapped[str] = mapped_column(String(120), unique=True)
    engine: Mapped[str] = mapped_column(String(20))                       # see ENGINES
    host: Mapped[str] = mapped_column(String(255))
    port: Mapped[int] = mapped_column(Integer)
    dbname: Mapped[str] = mapped_column(String(120), default="")
    username: Mapped[str] = mapped_column(String(120))
    secret: Mapped[str] = mapped_column(Text, default="")                 # Fernet({"password": â€¦})
    ssl: Mapped[str] = mapped_column(String(20), default="prefer")        # disable | prefer | require
    interval_secs: Mapped[int] = mapped_column(Integer, default=60)
    enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    alerts_enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    collect_queries: Mapped[bool] = mapped_column(Boolean, default=False) # show (normalised) query text
    group_name: Mapped[str] = mapped_column(String(120), default="")
    options: Mapped[dict] = mapped_column(JSON, default=dict)             # mongodb auth_source, redis db index (oracle: dbname = service name)
    server_table: Mapped[str | None] = mapped_column(String(120))         # the server it runs on: host CPU / RAM graphs
    status: Mapped[str] = mapped_column(String(10), default="unknown")    # ok | down | unknown
    last_error: Mapped[str] = mapped_column(Text, default="")
    last_check_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_ok_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    snapshot: Mapped[dict] = mapped_column(JSON, default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class DbSample(Base):
    __tablename__ = "db_samples"
    __table_args__ = (Index("ix_db_samples_target_ts", "target_id", "ts"), Index("ix_db_samples_ts", "ts"))

    id: Mapped[int] = mapped_column(BigInteger().with_variant(Integer, "sqlite"), primary_key=True)
    target_id: Mapped[int] = mapped_column(ForeignKey("db_targets.id", ondelete="CASCADE"))
    ts: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    up: Mapped[bool] = mapped_column(Boolean, default=True)
    connections: Mapped[int | None] = mapped_column(Integer)
    max_connections: Mapped[int | None] = mapped_column(Integer)
    active: Mapped[int | None] = mapped_column(Integer)
    blocked: Mapped[int | None] = mapped_column(Integer)
    long_running: Mapped[int | None] = mapped_column(Integer)
    tps: Mapped[float | None] = mapped_column(Float)
    cache_hit: Mapped[float | None] = mapped_column(Float)
    replication_lag: Mapped[float | None] = mapped_column(Float)
    size_bytes: Mapped[int | None] = mapped_column(BigInteger)
    deadlocks: Mapped[int | None] = mapped_column(Integer)
    slow_queries: Mapped[int | None] = mapped_column(Integer)
    metrics: Mapped[dict | None] = mapped_column(JSON)
