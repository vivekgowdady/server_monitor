import type { User } from "./auth";

/** Milestone a page ships in. "live" pages are built; the rest show a placeholder. */
export type Milestone = "live" | "M1" | "M2" | "M3" | "M4" | "Later";

export type NavItem = {
  label: string;
  path: string;
  milestone: Milestone;
  icon: string;
  /** Shown as a top tab (like the legacy app). Otherwise listed under "More". */
  tab?: "main" | "admin";
  visible?: (u: User) => boolean;
  hint?: string;
  /** Page key (backend app/core/access.py): shown only to accounts that have it. */
  page?: string;
};

export type NavGroup = { label: string; items: NavItem[] };

const admin = (u: User) => u.is_admin;
/** Accounts from before pages existed have no list: fall back to the old flags. */
export const hasPage = (u: User, page: string) => u.is_admin || (u.pages ? u.pages.includes(page) : page === "dvr" ? u.permissions.dvr
  : page === "dbmon" ? u.permissions.dbmon : u.permissions.servers);

// Top tabs mirror the legacy app; the rest of the product spec (§21) is
// grouped under "More". Billing is omitted: internal-first.
export const NAV: NavGroup[] = [
  {
    label: "Main",
    items: [
      { label: "Home", path: "/", milestone: "live", page: "home", icon: "home", tab: "main" },
      { label: "Incidents", path: "/incidents", milestone: "live", page: "incidents", icon: "incident", tab: "main" },
      { label: "Servers", path: "/servers", milestone: "live", page: "servers", icon: "servers", tab: "main" },
      { label: "DB Monitor", path: "/databases", milestone: "live", page: "dbmon", icon: "database", tab: "main" },
      { label: "Reports", path: "/reports", milestone: "live", page: "reports", icon: "reports", tab: "main" },
      { label: "Alerts", path: "/alerts", milestone: "live", icon: "bell", tab: "main", visible: admin },
      { label: "Users", path: "/users", milestone: "live", icon: "users", tab: "admin", visible: admin },
      { label: "Settings", path: "/settings", milestone: "live", icon: "settings", tab: "admin", visible: admin },
    ],
  },
  {
    label: "Operations",
    items: [
      { label: "On-call", path: "/oncall", milestone: "live", page: "incidents", icon: "phone", hint: "Who answers incidents now; rotations and cover" },
      { label: "Automation", path: "/automation", milestone: "live", page: "automation", icon: "zap", hint: "Admin-approved restarts" },
    ],
  },
  {
    label: "Infrastructure",
    items: [
      { label: "Database health", path: "/databases/health", milestone: "live", page: "dbmon", icon: "activity", hint: "PostgreSQL, MySQL, MariaDB, MongoDB, Redis, SQL Server, Oracle: graphs, slow queries, locks, replication" },
      { label: "CCTV / DVR", path: "/dvr", milestone: "live", page: "dvr", icon: "video", hint: "NVR connectivity per hospital" },
      { label: "Virtual machines", path: "/vms", milestone: "live", page: "inventory", icon: "monitor", hint: "VMs found by agents, and EC2" },
      { label: "Cloud resources", path: "/cloud", milestone: "live", page: "cloud", icon: "cloud", hint: "AWS EC2, RDS, S3" },
      { label: "Hardware inventory", path: "/inventory", milestone: "live", page: "inventory", icon: "box", hint: "Model, serial, CPU, memory, disks" },
    ],
  },
  {
    label: "Network",
    items: [
      { label: "Endpoints", path: "/network/endpoints", milestone: "live", page: "network", icon: "globe", hint: "HTTP, TCP, SSL, RTSP checks" },
      { label: "Network devices", path: "/network/devices", milestone: "live", page: "network", icon: "router", hint: "Routers, switches, firewalls by ping" },
      { label: "VPN", path: "/network/vpn", milestone: "live", page: "network", icon: "key", hint: "Site-to-site tunnels" },
      { label: "SNMP & discovery", path: "/network/snmp", milestone: "live", page: "network", icon: "radar", hint: "Interfaces and traffic over SNMP, subnet scan, traceroute" },
      { label: "Topology", path: "/network/topology", milestone: "live", page: "network", icon: "topology", hint: "Map of servers, networks, databases and devices" },
      { label: "Network diagram", path: "/network/diagram", milestone: "live", page: "network", icon: "layers", hint: "Draw and document how the network is wired" },
    ],
  },
  {
    label: "Applications",
    items: [
      { label: "PM2", path: "/apps/pm2", milestone: "live", page: "apps", icon: "layers", hint: "PM2 apps on every server" },
      { label: "Docker", path: "/apps/docker", milestone: "live", page: "apps", icon: "container", hint: "Containers on every server" },
      { label: "Services", path: "/apps/systemd", milestone: "live", page: "apps", icon: "sliders", hint: "systemd units and Windows services" },
      { label: "Processes", path: "/apps/processes", milestone: "live", page: "apps", icon: "list", hint: "Busiest processes everywhere" },
      { label: "Traces", path: "/apps/traces", milestone: "live", page: "apps", icon: "activity", hint: "Request timings and errors from your applications (OpenTelemetry)" },
    ],
  },
  {
    label: "Insights",
    items: [
      { label: "Disk forecast", path: "/capacity", milestone: "live", page: "capacity", icon: "trending", hint: "When each disk will be full" },
      { label: "Logs", path: "/logs", milestone: "live", page: "logs", icon: "logs", hint: "Warnings and errors from every server" },
      { label: "AI review", path: "/review", milestone: "live", icon: "sparkles", visible: admin, hint: "AI summary of the whole fleet" },
      { label: "SQL terminal", path: "/terminal", milestone: "live", icon: "terminal", visible: admin, hint: "Read-only queries on metric tables" },
      { label: "Security", path: "/security", milestone: "live", page: "security", icon: "shield", hint: "Open ports, firewall, SSH, updates" },
      { label: "Audit log", path: "/audit", milestone: "live", icon: "clipboard", visible: (u) => !!u.can_audit, hint: "Who signed in, changed or exported what" },
      { label: "Backups", path: "/backups", milestone: "live", page: "backups", icon: "archive", hint: "Missed or failed backup jobs" },
      { label: "Scheduled reports", path: "/reports/scheduled", milestone: "live", icon: "calendar", visible: admin, hint: "Daily / weekly / monthly summaries by email" },
      { label: "Analytics", path: "/analytics", milestone: "live", page: "analytics", icon: "chart", hint: "Trends, uptime, incident stats" },
      { label: "SLOs", path: "/slo", milestone: "live", page: "analytics", icon: "target", hint: "Availability targets and error budgets" },
    ],
  },
  {
    label: "Help",
    items: [
      { label: "Documentation", path: "/docs", milestone: "live", icon: "book", hint: "How each page works, with screenshots" },
      { label: "Privacy policy", path: "/privacy", milestone: "live", icon: "privacy", hint: "What InfraPulse stores and shares" },
    ],
  },
];

export const allowed = (u: User) => (i: NavItem) => (!i.page || hasPage(u, i.page)) && (!i.visible || i.visible(u));

/** The standard top tabs (Settings → Appearance → Top bar tabs can change them per browser). */
export const DEFAULT_TABS: string[] = NAV.flatMap((g) => g.items).filter((i) => i.tab).map((i) => i.path);

/** Pages shown as tabs, in the chosen order. Users / Settings keep their place after the divider. */
export function tabsFor(user: User, kind: "main" | "admin", chosen?: string[] | null): NavItem[] {
  const all = allNavItems();
  return (chosen ?? DEFAULT_TABS).map((p) => all.find((i) => i.path === p)).filter((i): i is NavItem => !!i)
    .filter((i) => allowed(user)(i) && (i.tab === "admin") === (kind === "admin"));
}

/** Everything that isn't a tab, by group: the "More" menu and the side bar's sections. */
export function moreFor(user: User, chosen?: string[] | null): NavGroup[] {
  const tabs = new Set(chosen ?? DEFAULT_TABS);
  return NAV.map((g) => ({ ...g, label: g.label === "Main" ? "General" : g.label, items: g.items.filter((i) => !tabs.has(i.path) && allowed(user)(i)) }))
    .filter((g) => g.items.length > 0);
}

export function allNavItems(): NavItem[] {
  return NAV.flatMap((g) => g.items);
}

export function findNavItem(path: string): NavItem | undefined {
  const items = allNavItems();
  return items.find((i) => i.path === path)
    ?? items.find((i) => i.path !== "/" && path.startsWith(i.path + "/"));
}
