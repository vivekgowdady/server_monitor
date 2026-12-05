"""
Vulnerability (CVE) matching and file-integrity monitoring.

  vuln_advisories  OSV.dev records we've looked up (shared by every server)
  vuln_findings    advisories affecting a package installed on a server (one row
                   per server + package + advisory; removed when fixed)
  vuln_scans       per server: when its package list was last matched, and a hash
                   of that list so an unchanged list isn't re-sent every day
  fim_state        per server: the last file snapshot processed (the baseline)
  fim_events       a watched file added, changed or removed; acknowledged by a person
  msrc_documents   Microsoft's monthly security update documents (MSRC CVRF), reduced to
                   the Windows releases, for matching Windows servers (services/msrc.py)

source: "osv" (Linux packages, OSV.dev) or "msrc" (Windows, Microsoft).
"""
from datetime import datetime

from sqlalchemy import JSON, DateTime, Float, Index, Integer, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base


class VulnAdvisory(Base):
    __tablename__ = "vuln_advisories"

    id: Mapped[str] = mapped_column(String(80), primary_key=True)
    summary: Mapped[str] = mapped_column(Text, default="")
    severity: Mapped[str] = mapped_column(String(12), default="unknown")     # critical | high | medium | low | unknown
    score: Mapped[float | None] = mapped_column(Float)                        # CVSS base score when known
    cves: Mapped[list] = mapped_column(JSON, default=list)
    modified: Mapped[str] = mapped_column(String(40), default="")
    affected: Mapped[list] = mapped_column(JSON, default=list)                # [{package, ecosystem, fixed}]
    fetched_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    source: Mapped[str] = mapped_column(String(10), default="osv", server_default="osv")


class VulnFinding(Base):
    __tablename__ = "vuln_findings"
    __table_args__ = (UniqueConstraint("table_name", "package", "vuln_id", name="uq_vuln_finding"),
                      Index("ix_vuln_findings_table", "table_name"))

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    table_name: Mapped[str] = mapped_column(String(120))
    package: Mapped[str] = mapped_column(String(200))
    version: Mapped[str] = mapped_column(String(120), default="")
    vuln_id: Mapped[str] = mapped_column(String(80))
    fixed_version: Mapped[str] = mapped_column(String(120), default="")
    source: Mapped[str] = mapped_column(String(10), default="osv", server_default="osv")
    first_seen: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    last_seen: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class VulnScan(Base):
    __tablename__ = "vuln_scans"

    table_name: Mapped[str] = mapped_column(String(120), primary_key=True)
    ecosystem: Mapped[str] = mapped_column(String(60), default="")
    package_count: Mapped[int] = mapped_column(Integer, default=0)
    packages_hash: Mapped[str] = mapped_column(String(64), default="")
    scanned_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    status: Mapped[str] = mapped_column(String(10), default="ok")              # ok | error
    error: Mapped[str] = mapped_column(Text, default="")


class FimState(Base):
    __tablename__ = "fim_state"

    table_name: Mapped[str] = mapped_column(String(120), primary_key=True)
    last_ts: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    baseline_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    files: Mapped[dict] = mapped_column(JSON, default=dict)


class FimEvent(Base):
    __tablename__ = "fim_events"
    __table_args__ = (Index("ix_fim_events_table", "table_name", "detected_at"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    table_name: Mapped[str] = mapped_column(String(120))
    path: Mapped[str] = mapped_column(String(500))
    change: Mapped[str] = mapped_column(String(20))                             # added | modified | removed | permissions | owner
    severity: Mapped[str] = mapped_column(String(10), default="medium")         # high | medium
    detail: Mapped[dict] = mapped_column(JSON, default=dict)
    detected_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    acknowledged_by: Mapped[int | None] = mapped_column(Integer)
    acknowledged_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))



class MsrcDocument(Base):
    __tablename__ = "msrc_documents"

    id: Mapped[str] = mapped_column(String(12), primary_key=True)             # "2026-Nov"
    released_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    current_release: Mapped[str] = mapped_column(String(40), default="")      # MSRC CurrentReleaseDate when fetched
    cves: Mapped[int] = mapped_column(Integer, default=0)
    data: Mapped[dict] = mapped_column(JSON, default=dict)                     # see services/msrc.py parse_document
    fetched_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
