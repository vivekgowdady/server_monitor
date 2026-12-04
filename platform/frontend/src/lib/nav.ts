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
};

export type NavGroup = { label: string; items: NavItem[] };

const admin = (u: User) => u.is_admin;
const servers = (u: User) => u.permissions.servers;

// Top tabs mirror the legacy app; the rest of the product spec (§21) is
// grouped under "More". Billing is omitted: internal-first.
export const NAV: NavGroup[] = [
  {
    label: "Main",
    items: [
      { label: "Home", path: "/", milestone: "live", icon: "home", tab: "main" },
      { label: "Incidents", path: "/incidents", milestone: "live", icon: "incident", tab: "main" },
      { label: "Servers", path: "/servers", milestone: "live", icon: "servers", tab: "main", visible: servers },
      { label: "DB Monitor", path: "/databases", milestone: "live", icon: "database", tab: "main", visible: (u) => u.permissions.dbmon },
      { label: "Reports", path: "/reports", milestone: "live", icon: "reports", tab: "main", visible: servers },
      { label: "Alerts", path: "/alerts", milestone: "live", icon: "bell", tab: "main", visible: admin },
      { label: "Users", path: "/users", milestone: "live", icon: "users", tab: "admin", visible: admin },
      { label: "Settings", path: "/settings", milestone: "live", icon: "settings", tab: "admin", visible: admin },
    ],
  },
  {
    label: "Operations",
    items: [
      { label: "Maintenance windows", path: "/alerts/maintenance", milestone: "live", icon: "dot", visible: admin, hint: "Silence alerts during planned work" },
      { label: "Notification channels", path: "/alerts/channels", milestone: "live", icon: "dot", visible: admin, hint: "Telegram, Slack, Teams, email, webhooks" },
      { label: "Automation", path: "/automation", milestone: "Later", icon: "dot", visible: admin, hint: "Approved recovery actions" },
    ],
  },
  {
    label: "Infrastructure",
    items: [
      { label: "CCTV / DVR", path: "/dvr", milestone: "live", icon: "dot", visible: (u) => u.permissions.dvr, hint: "NVR connectivity per hospital" },
      { label: "Virtual machines", path: "/vms", milestone: "live", icon: "dot", visible: servers, hint: "VMs found by agents, and EC2" },
      { label: "Cloud resources", path: "/cloud", milestone: "live", icon: "dot", visible: servers, hint: "AWS EC2, RDS, S3" },
      { label: "Agents", path: "/agents", milestone: "live", icon: "dot", visible: admin, hint: "Install on Linux or Windows" },
      { label: "Hardware inventory", path: "/inventory", milestone: "live", icon: "dot", visible: servers, hint: "Model, serial, CPU, memory, disks" },
    ],
  },
  {
    label: "Network",
    items: [
      { label: "Endpoints", path: "/network/endpoints", milestone: "live", icon: "dot", visible: servers, hint: "HTTP, TCP, SSL, RTSP checks" },
      { label: "Network devices", path: "/network/devices", milestone: "live", icon: "dot", visible: servers, hint: "Routers, switches, firewalls by ping" },
      { label: "VPN", path: "/network/vpn", milestone: "live", icon: "dot", visible: servers, hint: "Site-to-site tunnels" },
      { label: "Topology", path: "/network/topology", milestone: "live", icon: "dot", visible: servers, hint: "Sites and what runs there" },
    ],
  },
  {
    label: "Applications",
    items: [
      { label: "PM2", path: "/apps/pm2", milestone: "live", icon: "dot", visible: servers, hint: "PM2 apps on every server" },
      { label: "Docker", path: "/apps/docker", milestone: "live", icon: "dot", visible: servers, hint: "Containers on every server" },
      { label: "Services", path: "/apps/systemd", milestone: "live", icon: "dot", visible: servers, hint: "systemd units and Windows services" },
      { label: "Processes", path: "/apps/processes", milestone: "live", icon: "dot", visible: servers, hint: "Busiest processes everywhere" },
    ],
  },
  {
    label: "Insights",
    items: [
      { label: "Disk forecast", path: "/capacity", milestone: "live", icon: "dot", visible: servers, hint: "When each disk will be full" },
      { label: "Logs", path: "/logs", milestone: "live", icon: "dot", visible: servers, hint: "Warnings and errors from every server" },
      { label: "AI review", path: "/review", milestone: "live", icon: "dot", visible: admin, hint: "AI summary of the whole fleet" },
      { label: "SQL terminal", path: "/terminal", milestone: "live", icon: "dot", visible: admin, hint: "Read-only queries on metric tables" },
      { label: "Security", path: "/security", milestone: "live", icon: "dot", visible: servers, hint: "Open ports, firewall, SSH, updates" },
      { label: "Backups", path: "/backups", milestone: "live", icon: "dot", visible: servers, hint: "Missed or failed backup jobs" },
      { label: "Analytics", path: "/analytics", milestone: "live", icon: "dot", visible: servers, hint: "Trends, uptime, incident stats" },
    ],
  },
];

const allowed = (u: User) => (i: NavItem) => !i.visible || i.visible(u);

export function tabsFor(user: User, kind: "main" | "admin"): NavItem[] {
  return NAV.flatMap((g) => g.items).filter((i) => i.tab === kind && allowed(user)(i));
}

export function moreFor(user: User): NavGroup[] {
  return NAV.map((g) => ({ ...g, items: g.items.filter((i) => !i.tab && allowed(user)(i)) }))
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
