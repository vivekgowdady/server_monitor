"""Windows CVE matching against Microsoft's security update guide (MSRC CVRF), offline.

The fixtures are trimmed copies of real responses from api.msrc.microsoft.com
(/cvrf/v3.0/updates and /cvrf/v3.0/cvrf/2026-Nov), taken on 2026-12-05.
"""
import json
import pathlib
from datetime import datetime, timedelta, timezone

import httpx
import pytest

from app.models.security import MsrcDocument, VulnAdvisory, VulnFinding, VulnScan
from app.services import app_settings as store
from app.services import inventory as inv
from app.services import msrc
from tests.test_auth import login

FIX = pathlib.Path(__file__).parent / "fixtures"
DOC = json.loads((FIX / "msrc_2026_nov_sample.json").read_text(encoding="utf-8"))
INDEX = json.loads((FIX / "msrc_updates_sample.json").read_text(encoding="utf-8"))
NOW = datetime(2026, 12, 5, 10, tzinfo=timezone.utc)
T = "machine_allowed_one"


# ── release names ──

@pytest.mark.parametrize("name,key", [
    ("Windows Server 2016", "Windows Server 2016"),
    ("Windows Server 2016 (Server Core installation)", "Windows Server 2016 (Server Core)"),
    ("Windows Server 2019", "Windows Server 2019"),
    ("Windows Server 2022", "Windows Server 2022"),
    ("Windows Server 2022 (Server Core installation)", "Windows Server 2022 (Server Core)"),
    ("Windows Server 2022, 23H2 Edition (Server Core installation)", "Windows Server 23H2 (Server Core)"),
    ("Windows Server 2025", "Windows Server 2025"),
    ("Windows Server 2012 R2 (Server Core installation)", "Windows Server 2012 R2 (Server Core)"),
    ("Windows Server 2008 R2 for x64-based Systems Service Pack 1", "Windows Server 2008 R2"),
    ("Windows Server 2008 for 32-bit Systems Service Pack 2 (Server Core installation)", "Windows Server 2008 (Server Core)"),
    ("Windows 10 Version 1607 for x64-based Systems", "Windows 10 1607 x64"),
    ("Windows 10 Version 1809 for 32-bit Systems", "Windows 10 1809 x86"),
    ("Windows 10 Version 21H2 for ARM64-based Systems", "Windows 10 21H2 arm64"),
    ("Windows 10 Version 22H2 for x64-based Systems", "Windows 10 22H2 x64"),
    ("Windows 10 for x64-based Systems", "Windows 10 1507 x64"),
    ("Windows 11 version 21H2 for x64-based Systems", "Windows 11 21H2 x64"),
    ("Windows 11 Version 22H2 for ARM64-based Systems", "Windows 11 22H2 arm64"),
    ("Windows 11 Version 23H2 for x64-based Systems", "Windows 11 23H2 x64"),
    ("Windows 11 Version 24H2 for ARM64-based Systems", "Windows 11 24H2 arm64"),
    ("Windows 11 Version 24H2 for x64-based Systems", "Windows 11 24H2 x64"),
    ("Windows 11 version 26H1 for x64-based Systems", "Windows 11 26H1 x64"),
    # not Windows releases
    ("HEVC Video Extensions on Windows 11 version 24H2", None),
    ("Windows Admin Center", None),
    ("Windows Sandbox", None),
    ("Windows App Client for Windows Desktop", None),
    (".NET 8.0 installed on Windows", None),
    ("azl3 hdf5 1.14.6-6 on Azure Linux 3.0", None),
])
def test_msrc_product_names(name, key):
    assert msrc.product_key(name) == key


@pytest.mark.parametrize("wu,key", [
    # servers: the build decides the release, the installation type decides Server Core
    ({"product": "Windows Server 2016 Datacenter", "installation_type": "Server", "build": "14393.7428"}, "Windows Server 2016"),
    ({"product": "Windows Server 2019 Standard", "installation_type": "Server Core", "build": "17763.6414"},
     "Windows Server 2019 (Server Core)"),
    ({"product": "Windows Server 2022 Datacenter", "installation_type": "Server", "display_version": "21H2",
      "build": "20348.2849", "arch": "AMD64"}, "Windows Server 2022"),
    ({"product": "Windows Server 2025 Standard", "installation_type": "Server", "display_version": "24H2",
      "build": "26100.2314", "arch": "AMD64"}, "Windows Server 2025"),
    ({"product": "Windows Server Datacenter", "installation_type": "Server Core", "display_version": "23H2",
      "build": "25398.1189"}, "Windows Server 23H2 (Server Core)"),
    ({"product_name": "Windows Server 2012 R2 Standard", "installation_type": "Server", "build": "9600.22216"},
     "Windows Server 2012 R2"),
    ({"product": "Windows Server 2031 Datacenter", "installation_type": "Server", "build": "30000.1"},
     "Windows Server 2031"),                                            # unknown build: name decides
    # clients: Windows 11 still says "Windows 10" in ProductName
    ({"product": "Windows 10 21H2", "product_name": "Windows 10 Enterprise LTSC 2021", "build": "19044.5131", "arch": "AMD64"},
     "Windows 10 21H2 x64"),
    ({"product": "Windows 10 22H2", "build": "19045.5131", "arch": "ARM64"}, "Windows 10 22H2 arm64"),
    ({"product": "Windows 10 22H2", "build": "19045.5131", "arch": "x86"}, "Windows 10 22H2 x86"),
    ({"product": "Windows 11 23H2", "product_name": "Windows 10 Pro", "build": "22631.4460", "arch": "AMD64"},
     "Windows 11 23H2 x64"),
    ({"product": "Windows 11 24H2", "build": "26100.2314", "arch": "ARM64"}, "Windows 11 24H2 arm64"),
    ({"product": "Windows 11 22H2", "build": "22621.4460", "arch": "AMD64"}, "Windows 11 22H2 x64"),
    ({"product": "Windows 11 21H2", "build": "22000.3260", "arch": "AMD64"}, "Windows 11 21H2 x64"),
    ({"product": "Windows 11 26H2", "product_name": "Windows 10 Home Single Language", "installation_type": "Client",
      "display_version": "26H2", "build": "26300.9974", "arch": "AMD64"}, "Windows 11 26H2 x64"),
    ({"product": "Windows 11 27H2", "display_version": "27H2", "build": "29000.1", "arch": "AMD64"}, "Windows 11 27H2 x64"),
    ({"product": "Windows 10 1607", "edition": "EnterpriseS", "build": "14393.7428", "arch": "AMD64"}, "Windows 10 1607 x64"),
    ({"product": "", "build": ""}, None),
    ("not a dict", None),
])
def test_agent_release_names(wu, key):
    assert msrc.server_key(wu) == key


def test_agent_and_msrc_keys_line_up():
    """Every release the agent can report for the fixture's products finds them in the document."""
    keys = set(msrc.parse_document(DOC)["products"])
    for wu in ({"installation_type": "Server", "build": "20348.1"}, {"installation_type": "Server Core", "build": "26100.1"},
               {"installation_type": "Server", "build": "14393.1"}, {"installation_type": "Server", "build": "17763.1"},
               {"build": "22631.1", "arch": "ARM64"}, {"build": "26100.1", "arch": "AMD64"}, {"build": "19045.1", "arch": "x86"},
               {"build": "19044.1", "arch": "AMD64"}):
        assert msrc.server_key(wu) in keys, wu


def test_parse_build():
    assert msrc.parse_build("10.0.20348.5870") == (20348, 5870)
    assert msrc.parse_build("20348.2849") == (20348, 2849)
    assert msrc.parse_build("6.3.9600.23470") == (9600, 23470)
    assert msrc.parse_build("20348") == (20348, 0)
    assert msrc.parse_build("") is None and msrc.parse_build("abc") is None and msrc.parse_build(None) is None


# ── documents ──

def test_parse_document():
    p = msrc.parse_document(DOC)
    srv = p["products"]["Windows Server 2022"]
    assert set(srv) == {"CVE-2026-100223", "CVE-2026-81384", "CVE-2026-85844", "CVE-2026-88243"}
    assert srv["CVE-2026-85844"] == [["KB5131090"], ["10.0.20348.5870"], 9.8, "high"]      # CVSS 9.8, MS "Important"
    assert p["products"]["Windows Server 2022 (Server Core)"]["CVE-2026-81384"][2] == 8.1
    assert "CVE-2026-81384" not in p["products"]["Windows Server 2016"]                     # DNS server: 2022/2025 only
    hot = p["products"]["Windows Server 2025"]["CVE-2026-100223"]
    assert set(hot[0]) == {"KB5131080", "KB5131077"} and set(hot[1]) == {"10.0.26100.33822", "10.0.26100.33730"}   # + hotpatch
    assert p["products"]["Windows 11 24H2 arm64"]["CVE-2026-100223"][1] == ["10.0.26100.9974", "10.0.26100.9911"]
    assert p["supersedes"]["KB5131090"] == ["KB5126655"]
    assert p["titles"]["CVE-2026-81384"] == "Windows DNS Server Remote Code Execution Vulnerability"
    assert not any("Sandbox" in k or "Linux" in k for k in p["products"])
    assert all(c.startswith("CVE-") for k in p["products"].values() for c in k)


def test_monthly_docs_filter():
    ids = [u["ID"] for u in msrc.monthly_docs(INDEX)]
    assert ids == ["2026-Nov", "2026-Oct", "2025-Nov", "2024-Oct"]      # no Mariner notes, no "Dec-2026" early release


# ── matching ──

def _data():
    p = msrc.parse_document(DOC)
    return {**p, "supersedes": {k: set(v) for k, v in p["supersedes"].items()}, "version": "v1"}


def _cves(wu):
    return {h["cve"] for h in msrc.match(wu, _data())}


S2022 = {"product": "Windows Server 2022 Datacenter", "installation_type": "Server", "build": "20348.5800", "arch": "AMD64",
         "hotfixes": ["KB5126655"]}


def test_match_by_build_and_kb():
    assert _cves(S2022) == {"CVE-2026-100223", "CVE-2026-81384", "CVE-2026-85844", "CVE-2026-88243"}   # build below fix
    assert _cves({**S2022, "build": "20348.5870"}) == set()                    # at the fixed build
    assert _cves({**S2022, "build": "20348.6100"}) == set()                    # later build
    assert _cves({**S2022, "hotfixes": ["KB5131090"]}) == set()                # fix installed, not restarted yet
    assert _cves({**S2022, "hotfixes": None}) == _cves(S2022)                  # KB list unknown: the build still decides
    h = msrc.match(S2022, _data())[0]
    assert h["kbs"] == ["KB5131090"] and h["fixed_build"] == "20348.5870"


def test_match_hotpatch_and_arch():
    s25 = {"installation_type": "Server", "product": "Windows Server 2025 Standard", "build": "26100.33730", "hotfixes": []}
    assert _cves(s25) == set()                                                 # hotpatch build is the lowest fix
    assert len(_cves({**s25, "build": "26100.33000"})) == 4
    w11 = {"product": "Windows 11 24H2", "build": "26100.9000", "arch": "ARM64", "hotfixes": []}
    assert _cves(w11) == {"CVE-2026-100223", "CVE-2026-85844"}
    assert _cves({**w11, "arch": "AMD64"}) == {"CVE-2026-100223", "CVE-2026-85844"}
    # Windows 11 24H2 and Server 2025 share build 26100 but not the list
    assert "CVE-2026-81384" not in _cves(w11) and "CVE-2026-81384" in _cves({**s25, "build": "26100.33000"})
    # a release the month doesn't list (e.g. Windows 11 22H2, out of support) has nothing to match
    assert _cves({"product": "Windows 11 22H2", "build": "22621.100", "arch": "AMD64", "hotfixes": []}) == set()


def test_match_without_fixed_build_uses_kbs_and_supersedence():
    data = {"products": {"Windows Server 2022": {"CVE-1": [["KB100"], [], 9.0, "critical"],
                                                  "CVE-2": [["KB200"], ["10.0.17763.1"], 5.0, "medium"]}},
            "titles": {}, "supersedes": {"KB300": {"KB250"}, "KB250": {"KB100"}}, "version": ""}
    base = {"installation_type": "Server", "build": "20348.10"}
    hits = lambda hf: {h["cve"] for h in msrc.match({**base, "hotfixes": hf}, data)}   # noqa: E731
    assert hits(["KB1"]) == {"CVE-1", "CVE-2"}         # CVE-2's build is for another release: KBs decide
    assert hits(["KB100", "KB200"]) == set()
    assert hits(["KB300", "KB200"]) == set()           # KB300 replaces KB250, which replaces KB100
    assert hits(None) == set()                         # nothing to go on: no guessing


# ── refresh, scan, API (database) ──

def _msrc_http(calls):
    def handler(req: httpx.Request):
        calls.append(req.url.path)
        assert req.headers["accept"] == "application/json"
        if req.url.path == "/cvrf/v3.0/updates":
            return httpx.Response(200, json=INDEX)
        if req.url.path.startswith("/cvrf/v3.0/cvrf/"):
            month = req.url.path.rsplit("/", 1)[1]
            doc = json.loads(json.dumps(DOC))
            if month != "2026-Nov":                    # other months: nothing for Windows
                doc["Vulnerability"] = []
            return httpx.Response(200, json=doc)
        return httpx.Response(404)
    return httpx.Client(transport=httpx.MockTransport(handler))


def test_refresh_fetches_missing_then_latest(db_session, monkeypatch):
    monkeypatch.setattr(msrc, "FETCH_PER_TICK", 2)
    calls = []
    http = _msrc_http(calls)
    with db_session() as s:
        assert msrc.refresh(s, http, NOW) == 2                   # 4 months missing: 2 per cycle
        assert store.get(s, msrc.CHECKED_KEY) == ""              # not done yet
        assert msrc.refresh(s, http, NOW) == 2
        assert store.get(s, msrc.CHECKED_KEY) != ""
        assert {d.id for d in s.query(MsrcDocument)} == {"2026-Nov", "2026-Oct", "2025-Nov", "2024-Oct"}
        assert s.get(MsrcDocument, "2026-Nov").cves == 4
        calls.clear()
        assert msrc.refresh(s, http, NOW + timedelta(hours=2)) == 0 and calls == []     # once a day
        assert msrc.refresh(s, http, NOW + timedelta(hours=25)) == 1
        assert calls == ["/cvrf/v3.0/updates", "/cvrf/v3.0/cvrf/2026-Nov"]             # only the latest month again


def test_run_scans_windows_servers(db_session, monkeypatch):
    monkeypatch.setattr(msrc, "FETCH_PER_TICK", 10)
    calls = []
    http = _msrc_http(calls)
    with db_session() as s:
        s.add(VulnFinding(table_name=T, package="openssl", version="1", vuln_id="OSV-1", first_seen=NOW, last_seen=NOW))
        s.commit()
        win = {T: dict(S2022)}
        assert msrc.run(s, win, http, NOW) == 1
        rows = {f.vuln_id: f for f in s.query(VulnFinding).filter_by(table_name=T, source="msrc")}
        assert set(rows) == {"MSRC-CVE-2026-100223", "MSRC-CVE-2026-81384", "MSRC-CVE-2026-85844", "MSRC-CVE-2026-88243"}
        f = rows["MSRC-CVE-2026-85844"]
        assert (f.package, f.version, f.fixed_version) == ("Windows Server 2022", "20348.5800", "KB5131090 (build 20348.5870)")
        a = s.get(VulnAdvisory, "MSRC-CVE-2026-85844")
        assert a.severity == "critical" and a.score == 9.8 and a.cves == ["CVE-2026-85844"] and a.source == "msrc"
        assert s.get(VulnAdvisory, "MSRC-CVE-2026-100223").severity == "high"
        sc = s.get(VulnScan, T)
        assert sc.ecosystem == "MSRC:Windows Server 2022" and sc.status == "ok" and sc.package_count == 1
        assert s.query(VulnFinding).filter_by(vuln_id="OSV-1").count() == 1    # OSV findings left alone
        assert msrc.run(s, win, http, NOW + timedelta(hours=1)) == 0            # unchanged: not re-matched
        win[T] = {**S2022, "build": "20348.5870", "hotfixes": ["KB5131090"]}    # patched
        assert msrc.run(s, win, http, NOW + timedelta(hours=2)) == 1
        assert s.query(VulnFinding).filter_by(table_name=T, source="msrc").count() == 0


def test_run_reports_unknown_release_and_msrc_errors(db_session):
    def down(req):
        return httpx.Response(503)
    http = httpx.Client(transport=httpx.MockTransport(down))
    with db_session() as s:
        assert msrc.run(s, {T: dict(S2022)}, http, NOW) == 0
        sc = s.get(VulnScan, T)
        assert sc.status == "error" and sc.error.startswith("Microsoft (MSRC)")
        assert store.get(s, msrc.CHECKED_KEY) != ""                             # retried in an hour, not every minute
        s.add(MsrcDocument(id="2026-Nov", current_release="", cves=0, data=msrc.parse_document(DOC), fetched_at=NOW))
        s.commit()
        assert msrc.run(s, {T: {"product": "Windows 8.1", "build": "9600.1"}}, http, NOW + timedelta(hours=1)) == 1
        assert s.get(VulnScan, T).status == "error" and "not recognised" in s.get(VulnScan, T).error


def test_windows_finding_text():
    i = {"windows_updates": {"build": "20348.1"}}
    titles = [f["title"] for f in inv.findings(i, {"critical": 1, "high": 2})]
    assert "1 critical / 2 high known vulnerabilities in Windows" in titles


def test_api_shows_source_and_msrc_link(client, db_session):
    with db_session() as s:
        s.add(VulnAdvisory(id="MSRC-CVE-2026-85844", summary="Kerberos", severity="critical", score=9.8, cves=["CVE-2026-85844"],
                           affected=[], fetched_at=NOW, source="msrc"))
        s.add(VulnFinding(table_name=T, package="Windows Server 2022", version="20348.5800", vuln_id="MSRC-CVE-2026-85844",
                          fixed_version="KB5131090", first_seen=NOW, last_seen=NOW, source="msrc"))
        s.commit()
    login(client, "viewer", "Viewer@123")
    v = client.get(f"/api/security/servers/{T}/vulns").json()["vulns"][0]
    assert v["source"] == "msrc" and v["url"] == "https://msrc.microsoft.com/update-guide/vulnerability/CVE-2026-85844"
