"""CVE matching (OSV.dev, mocked) and file-integrity monitoring."""
from datetime import datetime, timedelta, timezone

import httpx
import pytest

from app.models.security import FimEvent, FimState, VulnAdvisory, VulnFinding
from app.models.user import User
from app.services import app_settings as store
from app.services import incident_engine as eng
from app.services import inventory as inv
from app.services import secscan
from tests.conftest import HDR
from tests.test_auth import login

T = "machine_allowed_one"
NOW = datetime(2026, 12, 4, 10, tzinfo=timezone.utc)


@pytest.mark.parametrize("vec,score", [
    ("CVSS:3.1/AV:N/AC:L/PR:N/UI:N/S:U/C:H/I:H/A:H", 9.8),
    ("CVSS:3.1/AV:N/AC:L/PR:N/UI:N/S:C/C:H/I:H/A:H", 10.0),
    ("CVSS:3.0/AV:L/AC:L/PR:L/UI:N/S:U/C:H/I:N/A:N", 5.5),
    ("CVSS:3.1/AV:N/AC:H/PR:N/UI:R/S:U/C:L/I:L/A:N", 4.2),
    ("CVSS:3.1/AV:N/AC:L/PR:L/UI:N/S:C/C:L/I:L/A:N", 6.4),
    ("CVSS:3.1/AV:N/AC:L/PR:N/UI:N/S:U/C:N/I:N/A:N", 0.0),
    ("garbage", None),
])
def test_cvss3(vec, score):
    assert secscan.cvss3_score(vec) == score


def test_severity_sources():
    assert secscan.severity_of({"severity": [{"type": "CVSS_V3", "score": "CVSS:3.1/AV:N/AC:L/PR:N/UI:N/S:U/C:H/I:H/A:H"}]}) == ("critical", 9.8)
    assert secscan.severity_of({"severity": [{"type": "Ubuntu", "score": "medium"}]}) == ("medium", None)
    assert secscan.severity_of({"affected": [{"ecosystem_specific": {"urgency": "unimportant"}}]}) == ("low", None)
    assert secscan.severity_of({}) == ("unknown", None)


def _f(sha, size=10, mtime=1, mode="0o644", uid=0):
    return [sha, size, mtime, mode, uid]


def test_fim_diff_and_baseline(db_session):
    base = {"/etc/passwd": _f("a"), "/etc/hosts": _f("h"), "/etc/cron.d/x": _f("c")}
    later = {"/etc/passwd": _f("b", 12), "/etc/hosts": _f("h", mtime=99),          # touch only: ignored
             "/etc/cron.d/x": _f("c", mode="0o777"), "/root/.ssh/authorized_keys": _f("k")}
    with db_session() as s:
        assert secscan.process_fim(s, T, [(NOW, {"files": base})]) == 0           # first = baseline
        assert secscan.process_fim(s, T, [(NOW + timedelta(minutes=5), {"files": later})]) == 3
        s.commit()
        ev = {e.path: e for e in s.query(FimEvent)}
        assert ev["/etc/passwd"].change == "modified" and ev["/etc/passwd"].severity == "high"
        assert ev["/etc/cron.d/x"].change == "permissions" and ev["/etc/cron.d/x"].severity == "medium"
        assert ev["/root/.ssh/authorized_keys"].change == "added" and ev["/root/.ssh/authorized_keys"].severity == "high"
        assert "/etc/hosts" not in ev
        assert s.get(FimState, T).files == later
    removed = secscan.diff_files(later, {})
    assert {e["change"] for e in removed} == {"removed"}


def _osv(handler_calls):
    def handler(req: httpx.Request):
        handler_calls.append(req.url.path)
        if req.url.path == "/v1/querybatch":
            qs = __import__("json").loads(req.content)["queries"]
            return httpx.Response(200, json={"results": [
                {"vulns": [{"id": "UBUNTU-CVE-2024-0001"}]} if q["package"]["name"] == "openssl" and q["version"] == "3.0.2-0ubuntu1.10"
                else {} for q in qs]})
        if req.url.path == "/v1/vulns/UBUNTU-CVE-2024-0001":
            return httpx.Response(200, json={
                "id": "UBUNTU-CVE-2024-0001", "summary": "openssl overflow", "aliases": ["CVE-2024-0001"],
                "severity": [{"type": "CVSS_V3", "score": "CVSS:3.1/AV:N/AC:L/PR:N/UI:N/S:U/C:H/I:H/A:H"}],
                "affected": [{"package": {"name": "openssl", "ecosystem": "Ubuntu:22.04:LTS"},
                              "ranges": [{"type": "ECOSYSTEM", "events": [{"introduced": "0"}, {"fixed": "3.0.2-0ubuntu1.12"}]}]}]})
        return httpx.Response(404)
    return httpx.Client(transport=httpx.MockTransport(handler))


def test_osv_scan_and_rescan(db_session):
    calls = []
    http = _osv(calls)
    pk = {"ecosystem": "Ubuntu:22.04:LTS", "list": [["openssl", "3.0.2-0ubuntu1.10"], ["bash", "5.1"]]}
    with db_session() as s:
        assert secscan.due_for_scan(s, T, pk, NOW)
        assert secscan.scan_server(s, T, pk, http, NOW, [10]) == 1
        s.commit()
        f = s.query(VulnFinding).one()
        assert (f.package, f.version, f.fixed_version) == ("openssl", "3.0.2-0ubuntu1.10", "3.0.2-0ubuntu1.12")
        a = s.get(VulnAdvisory, f.vuln_id)
        assert a.severity == "critical" and a.score == 9.8 and a.cves == ["CVE-2024-0001"]
        assert not secscan.due_for_scan(s, T, pk, NOW + timedelta(hours=1))
        assert secscan.due_for_scan(s, T, pk, NOW + timedelta(hours=25))
        fixed = {"ecosystem": "Ubuntu:22.04:LTS", "list": [["openssl", "3.0.2-0ubuntu1.12"], ["bash", "5.1"]]}
        assert secscan.due_for_scan(s, T, fixed, NOW)                          # package list changed
        assert secscan.scan_server(s, T, fixed, http, NOW + timedelta(hours=2), [10]) == 0
        s.commit()
        assert s.query(VulnFinding).count() == 0
    assert calls.count("/v1/vulns/UBUNTU-CVE-2024-0001") == 1                   # advisory cached


def test_findings_from_updates_vulns_files():
    i = {"security": {"security_updates": {"tool": "dnf", "count": 3, "by_severity": {"important": 1}, "packages": ["openssl"]}}}
    titles = {f["title"]: f["severity"] for f in inv.findings(i, {"critical": 2, "high": 1}, {"high": 1})}
    assert titles["3 security update(s) not installed"] == "high"
    assert titles["2 critical / 1 high known vulnerabilities in installed packages"] == "high"
    assert titles["1 unacknowledged change(s) to watched files"] == "high"


def test_api_vulns_files_ack_and_access(client, db_session):
    with db_session() as s:
        s.add(VulnAdvisory(id="X-1", summary="bad", severity="critical", score=9.8, cves=["CVE-1"], affected=[], fetched_at=NOW))
        s.add(VulnFinding(table_name=T, package="openssl", version="1", vuln_id="X-1", fixed_version="2", first_seen=NOW, last_seen=NOW))
        s.add(FimEvent(table_name=T, path="/etc/sudoers", change="modified", severity="high", detail={}, detected_at=NOW))
        s.add(FimEvent(table_name="machine_other", path="/etc/passwd", change="modified", severity="high", detail={}, detected_at=NOW))
        s.commit()
    login(client, "viewer", "Viewer@123")                          # may see machine_allowed_one only
    v = client.get(f"/api/security/servers/{T}/vulns").json()
    assert v["vulns"][0]["cves"] == ["CVE-1"] and v["vulns"][0]["fixed_version"] == "2" and v["enabled"] is False
    assert client.get("/api/security/servers/machine_other/files").status_code == 404
    files = client.get(f"/api/security/servers/{T}/files").json()["events"]
    assert len(files) == 1 and files[0]["acknowledged_at"] is None
    r = client.post(f"/api/security/servers/{T}/files/ack", json={"all": True, "note": "planned change"}, headers=HDR)
    assert r.json() == {"acknowledged": 1}
    assert client.get(f"/api/security/servers/{T}/files").json()["events"][0]["acknowledged_by"] == "viewer"
    assert client.post("/api/security/servers/machine_other/files/ack", json={"all": True}, headers=HDR).status_code == 404
    assert client.post(f"/api/security/servers/{T}/files/rebaseline", headers=HDR).status_code == 403

    login(client, "admin", "Admin@123")
    pol = client.get("/api/security-center/policies").json()
    assert pol["vuln_scan_enabled"] is False
    body = {k: pol[k] for k in ("require_admin_2fa", "ip_allowlist", "session_idle_minutes", "automation_enabled", "automation_max_per_hour")}
    assert client.put("/api/security-center/policies", json={**body, "vuln_scan_enabled": True}, headers=HDR).json()["vuln_scan_enabled"] is True
    with db_session() as s:
        assert store.get(s, "vuln_scan_enabled") == "1"


class FakeCur:
    def __init__(self, data):
        self.data, self.rows = data, []

    def execute(self, q, args=None):
        self.rows = next((v for k, v in self.data.items() if k in q), [])

    def fetchall(self):
        return self.rows


def test_security_incident_conditions():
    class R:
        def __init__(self, t):
            self.threshold = t
    cur = FakeCur({"machine_registry": [{"table_name": "m1", "system_name": "db1", "location": "HQ", "alerts_enabled": True},
                                        {"table_name": "m2", "system_name": "web", "location": "HQ", "alerts_enabled": True}],
                   "fim_events": [{"table_name": "m1", "n": 2, "path": "/etc/shadow"}],
                   "vuln_findings": [{"table_name": "m2", "n": 3, "top": 9.8}]})
    conds = {c.key: c for c in eng._collect_security(cur, {"file_changed": R(None), "vuln_critical": R(9.0)}, {"server:m2:fim"})}
    assert conds["server:m1:fim"].active and conds["server:m1:fim"].source == "security"
    assert conds["server:m2:fim"].active is False                    # open incident clears once acknowledged
    assert conds["server:m2:vulns"].active and "3 known" in conds["server:m2:vulns"].detail
    assert "server:m1:vulns" not in conds
