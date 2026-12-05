"""
Hardware inventory, virtual machines and security posture, from the agents'
inventory_info snapshots (agent/inventory.py, a few times a day).
"""
from psycopg2 import sql

from app.services import metrics as m

LOOKBACK_DAYS = 14
SEVERITY_ORDER = {"high": 0, "medium": 1, "low": 2}


def latest(cur, table: str) -> tuple[dict | None, str | None]:
    """(inventory, collected-at) of one server, or (None, None)."""
    cur.execute("""SELECT 1 FROM information_schema.columns
                   WHERE table_name = %s AND column_name = 'inventory_info'""", (table,))
    if not cur.fetchone():
        return None, None
    cur.execute(sql.SQL("""SELECT ts, inventory_info FROM {} WHERE inventory_info IS NOT NULL
                           AND ts > NOW() - make_interval(days => %s) ORDER BY ts DESC LIMIT 1""")
                .format(sql.Identifier(table)), (LOOKBACK_DAYS,))
    row = cur.fetchone()
    if not row:
        return None, None
    inv = m.as_json(row["inventory_info"])
    return (inv if isinstance(inv, dict) else None), (row["ts"].isoformat() if row["ts"] else None)


def fleet(cur, allowed: set[str] | None) -> list[dict]:
    """Every visible server with its latest inventory (None when not reported yet).
    cur=None (not PostgreSQL, i.e. the test database) means no machine tables."""
    if cur is None:
        return []
    cur.execute("SELECT system_name, location, table_name, os_type, last_seen FROM machine_registry ORDER BY system_name, location")
    out = []
    for r in cur.fetchall():
        t = r["table_name"] or ""
        if not m.TABLE_RE.match(t) or (allowed is not None and t not in allowed):
            continue
        cur.execute("SAVEPOINT inv")
        try:
            inv, at = latest(cur, t)
            cur.execute("RELEASE SAVEPOINT inv")
        except Exception:
            cur.execute("ROLLBACK TO SAVEPOINT inv")
            inv, at = None, None
        out.append({"table_name": t, "system_name": r["system_name"], "location": r["location"], "os_type": r["os_type"],
                    "status": m.effective_status(r["last_seen"]), "inventory": inv, "collected_at": at})
    return out


def exposed(sec: dict) -> list[dict]:
    """Ports listening on every interface, once per port (IPv4 0.0.0.0 and IPv6 :: are the same service)."""
    by_port: dict[int, dict] = {}
    for p in sec.get("listening") or []:
        if p.get("all_interfaces") and p.get("port") not in by_port:
            by_port[p["port"]] = p
    return sorted(by_port.values(), key=lambda p: p["port"])


def findings(inv: dict | None, vulns: dict | None = None, fim: dict | None = None) -> list[dict]:
    """Security findings for one server: [{severity, title, detail}].
    vulns: {critical, high, …} counts of matched CVEs; fim: {high, medium} unacknowledged file changes."""
    if not inv:
        return []
    s = inv.get("security") or {}
    out = []

    def add(sev, title, detail=""):
        out.append({"severity": sev, "title": title, "detail": detail})

    for p in exposed(s):
        if p.get("risky"):
            add("high", f"{p['risky']} open to every network (port {p['port']})",
                f"{p.get('process') or 'A program'} listens on {p.get('address')}:{p['port']}. "
                "Bind it to a private address or allow only trusted IPs in the firewall.")
    fw = s.get("firewall") or {}
    if fw.get("enabled") is False:
        add("high", "Firewall is off", f"{fw.get('tool') or 'The firewall'} is not enabled.")
    ssh = s.get("ssh") or {}
    if ssh.get("permit_root_login") == "yes":
        add("high", "SSH allows root login with a password", "Set PermitRootLogin to prohibit-password or no.")
    if ssh.get("password_authentication") == "yes":
        add("medium", "SSH accepts passwords", "Use SSH keys and set PasswordAuthentication no.")
    failed = s.get("failed_ssh_24h")
    if isinstance(failed, int) and failed >= 20:
        add("high" if failed >= 200 else "medium", f"{failed} failed SSH logins in 24 hours",
            "Someone is guessing passwords. Use keys only, fail2ban, or restrict SSH by IP.")
    av = s.get("antivirus") or {}
    if av and (av.get("enabled") is False or av.get("realtime") is False):
        add("high", "Antivirus protection is off", f"{av.get('name', 'Antivirus')}: enabled {av.get('enabled')}, real-time {av.get('realtime')}.")
    if isinstance(av.get("signature_age_days"), int) and av["signature_age_days"] > 7:
        add("medium", f"Antivirus signatures are {av['signature_age_days']} days old", "Check that Windows Update can reach Microsoft.")
    upd = s.get("pending_updates")
    if isinstance(upd, int) and upd > 0:
        add("medium" if upd >= 20 else "low", f"{upd} pending package updates", "Install updates during a maintenance window.")
    if s.get("reboot_required"):
        add("low", "Reboot required", "Updates are installed but only take effect after a restart.")
    su = s.get("security_updates") or {}
    if isinstance(su.get("count"), int) and su["count"] > 0:
        sev = su.get("by_severity") or {}
        urgent = (sev.get("critical") or 0) + (sev.get("important") or 0)
        names = ", ".join((su.get("packages") or [])[:6])
        add("high" if urgent or su["count"] >= 10 else "medium", f"{su['count']} security update(s) not installed",
            f"{names}{'…' if su['count'] > 6 else ''}. Install them during a maintenance window.")
    v = vulns or {}
    if (v.get("critical") or v.get("high")) and isinstance(inv.get("windows_updates"), dict):
        add("high" if v.get("critical") else "medium",
            f"{v.get('critical', 0)} critical / {v.get('high', 0)} high known vulnerabilities in Windows",
            "Matched against Microsoft's security updates. Open the server below for the CVEs and the updates that fix them.")
    elif v.get("critical") or v.get("high"):
        add("high" if v.get("critical") else "medium",
            f"{v.get('critical', 0)} critical / {v.get('high', 0)} high known vulnerabilities in installed packages",
            "Matched against OSV.dev. Open the server below for the CVEs and the fixed versions.")
    f = fim or {}
    if f.get("high") or f.get("medium"):
        add("high" if f.get("high") else "medium", f"{(f.get('high') or 0) + (f.get('medium') or 0)} unacknowledged change(s) to watched files",
            "Accounts, sudoers, SSH keys or startup files changed. Check each was expected, then acknowledge it.")
    out.sort(key=lambda f: SEVERITY_ORDER[f["severity"]])
    return out


def score(fs: list[dict]) -> int:
    """0-100, 100 = no findings."""
    return max(0, 100 - sum({"high": 25, "medium": 10, "low": 3}[f["severity"]] for f in fs))
