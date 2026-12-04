"""
Roles, pages and scopes.

  * A role is a preset: which pages a user may open, and whether they may act
    (acknowledge / resolve incidents, request automation) or only look.
  * An admin can untick / tick pages per user (stored in webapp_users.pages;
    NULL = the role's preset).
  * Which servers a non-admin sees: servers assigned one by one
    (user_server_access) plus every server in the organizations / departments
    given to them (webapp_users.org_scope / dept_scope).

Super Admin ('admin') is the only role that manages users, settings, alert
setup, the SQL terminal and AI review, and sees everything.
"""
import json

from fastapi import Depends, HTTPException

from app.api.deps import current_user
from app.models.user import User

# Pages a user can be given (key → label). Order = order on the Users form.
PAGES: dict[str, str] = {
    "home": "Home",
    "incidents": "Incidents",
    "servers": "Servers",
    "apps": "Applications (PM2, Docker, services, processes)",
    "logs": "Logs",
    "network": "Network (endpoints, devices, VPN, topology)",
    "cloud": "Cloud resources",
    "inventory": "Hardware inventory & virtual machines",
    "capacity": "Disk forecast",
    "security": "Security",
    "backups": "Backups",
    "automation": "Automation",
    "reports": "Reports",
    "analytics": "Analytics",
    "dbmon": "DB Monitor",
    "dvr": "CCTV / DVR",
}
ALL_PAGES = tuple(PAGES)
# Pages that read server data: they need the legacy can_view_servers flag too.
SERVER_PAGES = {"servers", "apps", "logs", "network", "cloud", "inventory", "capacity", "security", "backups",
                "automation", "reports", "analytics"}

# role → (label, description, pages, can act)
ROLES: dict[str, tuple[str, str, tuple[str, ...], bool]] = {
    "admin": ("Super Admin", "Everything, including users, settings and alert setup.", ALL_PAGES, True),
    "infra_admin": ("Infrastructure Admin", "Every monitoring page; acknowledges incidents and requests recovery actions.",
                    ALL_PAGES, True),
    "devops": ("DevOps Engineer", "Servers, applications, logs, network, cloud, backups and automation.",
               ("home", "incidents", "servers", "apps", "logs", "network", "cloud", "inventory", "capacity", "backups",
                "automation", "reports", "dbmon"), True),
    "security_analyst": ("Security Analyst", "Security posture, logs, network and incidents.",
                         ("home", "incidents", "servers", "logs", "network", "inventory", "security", "cloud", "reports",
                          "analytics"), True),
    "auditor": ("Auditor", "Read-only: reports, analytics, security, backups and the automation audit trail.",
                ("home", "incidents", "reports", "analytics", "security", "backups", "automation"), False),
    "viewer": ("Viewer", "Read-only dashboards: home, incidents, servers and reports.",
               ("home", "incidents", "servers", "reports"), False),
    "user": ("Custom", "Pages chosen one by one below.", ALL_PAGES, True),
}
READ_ONLY_ROLES = {r for r, v in ROLES.items() if not v[3]}


def _json_list(v) -> list[str] | None:
    if v in (None, ""):
        return None
    try:
        out = json.loads(v) if isinstance(v, str) else v
    except ValueError:
        return None
    return [str(x) for x in out] if isinstance(out, list) else None


def role_pages(role: str, user: User | None = None) -> list[str]:
    """The preset. 'Custom' (legacy 'user') without a stored list follows the old feature flags."""
    if role == "user" and user is not None:
        pages = [p for p in ALL_PAGES if p not in ("dvr", "dbmon")]
        if not user.can_view_servers:
            pages = [p for p in pages if p not in SERVER_PAGES]
        if user.can_view_dvr:
            pages.append("dvr")
        if user.can_view_dbmon:
            pages.append("dbmon")
        return pages
    return list(ROLES.get(role, ROLES["viewer"])[2])


def pages_of(user: User) -> list[str]:
    if user.is_admin:
        return list(ALL_PAGES)
    stored = _json_list(getattr(user, "pages", None))
    if stored is not None:
        return [p for p in ALL_PAGES if p in stored]
    return role_pages(user.role, user)


def can_act(user: User) -> bool:
    return user.is_admin or user.role not in READ_ONLY_ROLES


def org_scope(user: User) -> list[str]:
    return _json_list(getattr(user, "org_scope", None)) or []


def dept_scope(user: User) -> list[str]:
    return _json_list(getattr(user, "dept_scope", None)) or []


def require_page(key: str):
    """Dependency: the user may open this page (and so call its API)."""
    def dep(user: User = Depends(current_user)) -> User:
        if key not in pages_of(user):
            raise HTTPException(403, f"Your account doesn't have access to {PAGES.get(key, key)}.")
        return user
    return dep


def require_actor(user: User = Depends(current_user)) -> User:
    if not can_act(user):
        raise HTTPException(403, f"{ROLES.get(user.role, ('This role',))[0]} accounts are read-only.")
    return user


AUDIT_ROLES = {"auditor", "security_analyst"}


def can_audit(user: User) -> bool:
    """Who may read the audit trail: Super Admins, Auditors and Security Analysts."""
    return user.is_admin or (user.role in AUDIT_ROLES and "security" in pages_of(user))


def require_auditor(user: User = Depends(current_user)) -> User:
    if not can_audit(user):
        raise HTTPException(403, "Only admins, auditors and security analysts can read the audit log.")
    return user


def legacy_flags(pages: list[str]) -> dict[str, bool]:
    """Keep the legacy app's feature flags in line with the pages given."""
    return {"can_view_servers": bool(SERVER_PAGES & set(pages)), "can_view_dvr": "dvr" in pages,
            "can_view_dbmon": "dbmon" in pages, "can_view_alerts": "incidents" in pages}
