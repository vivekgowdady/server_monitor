/** Help: what each part of InfraPulse does and how to use it, with screenshots (public/docs/*.png). */
import { useState } from "react";
import { Link } from "react-router-dom";

type Section = { id: string; title: string; img?: string; path?: string; what: string; how: string[] };

const SECTIONS: Section[] = [
  { id: "signin", title: "Signing in", img: "login.png", path: "/login",
    what: "Sign in with your username or email and password, or with Google when an administrator has turned it on. Two-step verification applies to both.",
    how: ["Forgot your password? Click “Forgot password?”, enter your account email, type the 6-digit code from the email (valid 15 minutes) and choose a new password.",
      "Google sign-in only works for accounts an administrator already created with the same email.",
      "Turn on two-step verification on your profile page (top right → My profile)."] },
  { id: "home", title: "Home", img: "home.jpg", path: "/",
    what: "The overview: how many servers are online, active incidents, average load and the servers that need attention.",
    how: ["Click any server or incident to open it.", "The page refreshes by itself."] },
  { id: "servers", title: "Servers", img: "servers.jpg", path: "/servers",
    what: "Every machine running the agent, with live CPU, memory, disk and PM2 status.",
    how: ["Group by organization, department or location with the “Group by” menu; filter by organization or department.",
      "Admins: Edit (name, location, organization, department) or Delete on each row; tick several servers to set their organization / department at once.",
      "Delete removes all the server's data. Uninstall its agent first, or it comes back as a new server."] },
  { id: "server", title: "A server's page", img: "server-detail.jpg",
    what: "Everything about one machine: live gauges, history charts, uptime, disks with a full-disk forecast, Docker containers, services, PM2 apps, GPUs, recent logs and alerts.",
    how: ["Use the time-range buttons (or a custom range) for all charts at once; each chart can be downloaded as CSV or opened full screen.",
      "“Alerts on / muted” switches alert emails for this machine."] },
  { id: "incidents", title: "Incidents", img: "incidents.jpg", path: "/incidents",
    what: "Problems found by InfraPulse: a server offline, high CPU, a disk filling up, a failing check, a missed backup… One incident per problem, closed automatically when it recovers.",
    how: ["Acknowledge to tell others you're on it, assign it, add notes, resolve with a reason.",
      "Viewer and Auditor accounts can read incidents but not act on them."] },
  { id: "alerts", title: "Alerts (admins)", img: "alerts.jpg", path: "/alerts",
    what: "What raises an incident and who hears about it.",
    how: ["Rules: severity, threshold and how long a problem must last.", "Machines / DB Monitor: per server or feed, which alert emails go out and to whom.",
      "Channels: email, Telegram, Slack, Teams, webhook, SMS (Twilio or any HTTP gateway), WhatsApp (Twilio or Meta Cloud API) and “On-call person”.",
      "An On-call person channel reaches whoever is on call on a schedule by email, and by SMS / WhatsApp to the phone on their profile, through an SMS / WhatsApp channel's provider account."] },
  { id: "snmp", title: "SNMP & discovery", path: "/network/snmp",
    what: "Routers, switches, firewalls and UPSes read over SNMP v2c: every interface's state, traffic, use and errors, and the device's CPU and uptime.",
    how: ["Admins: Add device with its IP and read-only community string; Test checks it answers. After the first poll, Edit → tick the uplinks / WAN ports to watch: they raise an incident when down or above the saturation threshold (Alerts → Rules).",
      "Click a device to see its interfaces and traffic chart; click an interface to chart it.",
      "Discovery (admins) ping-sweeps a private range of up to 256 addresses from the platform server, then lists open ports, names and a type guess; tick hosts to add them to Network devices.",
      "Traceroute shows the path from the platform server to a host, router by router. Set PLATFORM_NETTOOLS=0 to turn traceroute and discovery off."] },
  { id: "oncall", title: "On-call", path: "/oncall",
    what: "Who answers incidents right now: rotations that hand over daily or weekly at a set local time, with a primary and a secondary.",
    how: ["Admins: New schedule → name, time zone, hand-over time, first day, and the people in order.",
      "Cover a shift adds an override (holiday swaps): that person is primary from / until the times given.",
      "Everyone with Incidents can see who is on call. Set your phone in Profile so SMS / WhatsApp can reach you."] },
  { id: "logs", title: "Logs", img: "logs.jpg", path: "/logs",
    what: "Warnings and errors collected by the agents: journald and syslog on Linux, PM2 error logs, and the Windows Event Log.",
    how: ["Filter by server, level, time range and program; search the message text.", "Click a long message to expand it."] },
  { id: "network", title: "Network: endpoints, devices, VPN, topology", img: "devices.jpg", path: "/network/devices",
    what: "Checks run from the InfraPulse server: websites and APIs (HTTP), ports (TCP), cameras / NVRs (RTSP), certificates (SSL) and ping for routers, switches, firewalls and VPN tunnels.",
    how: ["Add a check, use “Test now” before saving, and choose how often it runs.", "For a VPN tunnel, ping an address that is only reachable through the tunnel.",
      "Topology groups everything by site and colours each site by its status."] },
  { id: "topology", title: "Topology", img: "topology.jpg", path: "/network/topology",
    what: "Sites (server locations, DVR hospitals, device sites, cloud regions) and what runs at each, linked to the monitoring server.", how: [] },
  { id: "apps", title: "Applications", img: "apps.jpg", path: "/apps/pm2",
    what: "PM2 apps, Docker containers, systemd / Windows services and the busiest processes across all servers.",
    how: ["“Needs attention” shows stopped, crashed, unhealthy or restarting items first."] },
  { id: "cloud", title: "Cloud resources", img: "cloud.jpg", path: "/cloud",
    what: "AWS EC2 instances, RDS databases and S3 buckets, read with a read-only access key.",
    how: ["Admins: “+ Add AWS account”, choose which services to read and the regions; the form shows the exact IAM policy to create.",
      "Untick services the key has no permission for (for example an S3-only key).",
      "Click a resource for its CloudWatch graphs over 1 hour to 30 days: RDS CPU, connections, read / write IOPS and latency, throughput, free memory and storage, network, queue depth and replica lag; EC2 CPU, network, disk and status checks; S3 size and object count."] },
  { id: "inventory", title: "Hardware inventory & virtual machines", img: "inventory.jpg", path: "/inventory",
    what: "Maker, model, serial number, CPU, memory, disks and operating system of every server, and which ones are virtual machines. Download as CSV.", how: [] },
  { id: "security", title: "Security", img: "security.jpg", path: "/security",
    what: "A score per server and the findings behind it: databases or remote desktop open to every network, firewall off, SSH root or password login, failed SSH logins, antivirus, pending (security) updates and reboots, known vulnerabilities (CVEs) in installed packages, and changes to critical files.",
    how: ["Click a server to see each finding, its CVEs with the version that fixes them, and changed files.",
      "File integrity: the agent fingerprints accounts, sudoers, SSH keys and config, cron and startup files every 5 minutes. A change opens an incident until someone acknowledges it as expected.",
      "CVE matching is off until an admin turns it on (Settings → Security); it then sends only package names and versions to OSV.dev.",
      "Admins also see accounts without two-step verification and certificates about to expire."] },
  { id: "dbhealth", title: "Database health", path: "/databases/health",
    what: "PostgreSQL, MySQL, MariaDB, MongoDB and Redis internals with graphs: connections against the limit, throughput, reads and writes per second, CPU (MongoDB / Redis), query latency, cache hit, memory, disk and network I/O, locks and long-running queries, replication role and lag, sizes, Redis keys / evictions / persistence, and (PostgreSQL) WAL and transaction-ID wraparound.",
    how: ["Admins add a database with a read-only account (the form shows the GRANT to run). InfraPulse connects read-only with short timeouts.",
      "Incidents open when a database is unreachable, connections pass 85%, replication lags over 5 minutes, 5+ sessions are blocked, or a query runs over 30 minutes (Alerts → Rules).",
      "Query text is hidden unless turned on per database, and then literals are replaced by ? so values aren't stored.",
      "PostgreSQL: install pg_stat_statements for the slowest statements and latency. MySQL / MariaDB: performance_schema must be on. MongoDB: clusterMonitor role (Atlas: tick DNS seed list). Redis: an ACL user with +info +ping +slowlog|get.",
      "Pick “Runs on server” to add that server's CPU and memory graphs; an AWS RDS host is linked to its CloudWatch graphs automatically."] },
  { id: "audit", title: "Audit log", path: "/audit",
    what: "Every sign-in (and failed or blocked attempt), sign-out, user and policy change, export and other change made in the app: who, from which IP, when, and what changed. Records can't be edited and are kept at least 180 days.",
    how: ["Open it from Insights → Audit log (Super Admins, Auditors and Security Analysts).",
      "Filter by kind, result or period, search a user or IP, and Export CSV for an auditor."] },
  { id: "backups", title: "Backups", img: "backups.jpg", path: "/backups",
    what: "Each backup job calls its own secret URL when it finishes. If it doesn't call in time, or reports a failure, an incident opens.",
    how: ["Add a job with how often it runs; copy the ready-made cron or PowerShell lines into your backup script."] },
  { id: "automation", title: "Automation", img: "automation.jpg", path: "/automation",
    what: "Restart a PM2 app, a service or a container on servers whose agent allows it. Every action needs an admin's approval and is recorded.",
    how: ["Request an action, or add a recovery rule that proposes one when something stays down.",
      "Servers only accept actions chosen when their agent was installed; nothing else can ever be run."] },
  { id: "analytics", title: "Analytics & disk forecast", img: "analytics.jpg", path: "/analytics",
    what: "Fleet load trend, uptime ranking, incidents per day, time to acknowledge and resolve, and which rules alert most. Disk forecast shows when each disk will be full.", how: [] },
  { id: "reports", title: "Reports", img: "reports.jpg", path: "/reports",
    what: "Printable server reports for any date range: charts, statistics and raw readings, downloadable as PDF or CSV.",
    how: ["Filter the server list by organization or department, pick servers, a range and sections, then Generate.",
      "Admins: Scheduled reports (More → Insights) emails a summary daily, weekly or monthly: servers' coverage, CPU and RAM, incidents opened and resolved, alert emails, with a CSV. Send now and Preview check it first."] },
  { id: "users", title: "Users, roles and pages (admins)", img: "users.jpg", path: "/users",
    what: "Accounts, their role, which pages they can open and which servers they can see.",
    how: ["Pick a role; its pages are ticked for you. Untick or tick pages to customise one person.",
      "Give access to whole organizations or departments, or to single servers.", "Require two-step verification per user.",
      "Everyone can see where they're signed in, and sign other devices out, on My profile. Turning on 2-step verification gives 10 one-time recovery codes."] },
  { id: "settings", title: "Settings (admins)", img: "settings.jpg", path: "/settings",
    what: "Sign-in (Google SSO, password reset), security policies, email server, alert recipients, notification channels, maintenance windows, agent keys and installers, and how long data is kept.",
    how: ["Google SSO: create an OAuth client in Google Cloud, paste the redirect URL shown, then the client ID and secret, and turn it on.",
      "Security: require 2-step verification for admins, sign out after inactivity, an IP allowlist, see and sign out any session, and the automation emergency stop and hourly limit."] },
  { id: "agents", title: "Installing the agent", path: "/settings#agents",
    what: "The agent runs on each machine and reports every few seconds. Read-only by default.",
    how: ["Linux: copy the one-line command from Settings → Install agents and run it with sudo.",
      "Windows: download InfraPulseAgent.exe from the same page and follow the setup wizard.",
      "Optional recovery actions (restart a PM2 app, a service or a container) are switched on only during installation."] },
];

const ROLES: [string, string, string][] = [
  ["Super Admin", "Everything", "Manages users, settings, alert setup; approves recovery actions"],
  ["Infrastructure Admin", "All monitoring pages", "Acknowledges incidents, requests recovery actions"],
  ["DevOps Engineer", "Servers, applications, logs, network, cloud, backups, automation", "Acknowledges incidents, requests recovery actions"],
  ["Security Analyst", "Security, logs, network, inventory, cloud, analytics, audit log", "Acknowledges incidents"],
  ["Auditor", "Reports, analytics, security, backups, automation history, audit log", "Read-only"],
  ["Viewer", "Home, incidents, servers, reports", "Read-only"],
  ["Custom", "Chosen page by page", "Acknowledges incidents"],
];

// Product requirements coverage (PRD sections) — kept short and honest.
const COVERAGE: [string, string, "done" | "partial" | "todo"][] = [
  ["2. Server monitoring", "CPU per core, load, I/O wait, steal, temperature, RAM breakdown, swap, disks, I/O, disk-full prediction, GPUs, hardware inventory, OS, failed units", "partial"],
  ["3. Network monitoring", "Interfaces, ping / TCP / HTTP / SSL / RTSP checks, devices, VPN, topology, SNMP v2c polling (interfaces, traffic, errors, CPU) with link-down / saturation incidents, traceroute, subnet discovery (no SNMP v3, NetFlow or LLDP maps)", "done"],
  ["4. Applications", "Processes, PM2, Docker, systemd & Windows services, web / API checks (no APM tracing)", "partial"],
  ["5. Databases", "DB Monitor data-feed watches; Database health for PostgreSQL / MySQL / MariaDB / MongoDB / Redis with graphs: connections, CPU, reads / writes, latency, cache, memory, I/O, long-running and blocked queries, top statements, replication lag, sizes, wraparound, with incidents; RDS CloudWatch graphs (no SQL Server / Oracle yet)", "done"],
  ["6. Security", "Open ports, firewall, SSH config, failed SSH logins, antivirus, updates and pending security updates, reboots, CVE matching (OSV.dev, Linux packages), file-integrity monitoring (no Windows CVEs)", "done"],
  ["7. Alerts", "Rules, severities, dedup, lifecycle, escalation, maintenance windows, email / Telegram / Slack / Teams / webhook / SMS / WhatsApp, on-call schedules with cover (no phone calls or acknowledging by reply)", "done"],
  ["8. Analytics", "Trends, ranges, uptime, incident statistics, disk-capacity forecast (no anomaly / correlation analytics)", "partial"],
  ["9. Automation", "Approved restarts with opt-in agents, recovery rules, audit, emergency stop, hourly limit (no scripts / Ansible / workflows by design)", "partial"],
  ["10. Cloud", "AWS EC2, RDS, S3 (no Azure / GCP / costs)", "partial"],
  ["11. Virtualization", "VMs detected by agents + EC2 (no hypervisor or Kubernetes APIs)", "partial"],
  ["12. Logs", "Collection, search, filters, error-burst alerts, retention", "done"],
  ["13. Uptime / SLA", "Server, endpoint and backup uptime (no SLO / error budgets)", "partial"],
  ["14. Backups", "Heartbeat monitoring with history (no restore tests)", "partial"],
  ["15. Reports", "On-demand PDF / CSV per server, scheduled daily / weekly / monthly email reports with CSV", "done"],
  ["16. Inventory", "Automatic hardware discovery, CSV (no purchase / warranty records)", "partial"],
  ["17. Users", "Roles, per-page access, org / department scopes, 2FA with recovery codes, Google SSO, password reset, sessions you can sign out, audit log, IP allowlist, idle sign-out (single organisation, no billing)", "partial"],
  ["18. Mobile app", "Responsive web only", "todo"],
  ["19. AI", "AI fleet review (Gemini) (no anomaly detection or natural-language queries)", "partial"],
];

export default function Docs() {
  const [zoom, setZoom] = useState<string | null>(null);
  return (
    <>
      <div className="page-header"><div><h1>Documentation</h1><p>What each part of InfraPulse does and how to use it</p></div>
        <Link to="/privacy" className="btn btn-ghost">Privacy policy</Link></div>
      <div style={{ display: "grid", gridTemplateColumns: "minmax(min(200px, 100%),240px) 1fr", gap: 18, alignItems: "start" }} className="docs-grid">
        <nav className="panel" style={{ position: "sticky", top: 90, padding: "12px 10px", maxHeight: "calc(100 * var(--vh) - 110px)", overflowY: "auto" }}>
          {SECTIONS.map((s) => <a key={s.id} href={`#${s.id}`} className="docs-toc">{s.title}</a>)}
          <a href="#roles" className="docs-toc">Roles</a>
          <a href="#coverage" className="docs-toc">What's built</a>
        </nav>
        <div>
          {SECTIONS.map((s) => (
            <section key={s.id} id={s.id} className="panel" style={{ marginBottom: 14, scrollMarginTop: 90 }}>
              <div className="panel-head"><div className="panel-title">{s.title}</div>{s.path && <Link to={s.path} className="btn btn-ghost btn-sm">Open</Link>}</div>
              <p style={{ fontSize: 14, marginTop: 0 }}>{s.what}</p>
              {s.how.length > 0 && <ul style={{ fontSize: 13, paddingLeft: 18, lineHeight: 1.7 }}>{s.how.map((h) => <li key={h}>{h}</li>)}</ul>}
              {s.img && <img src={`/docs/${s.img}`} alt={`Screenshot: ${s.title}`} loading="lazy" onClick={() => setZoom(s.img!)}
                onError={(e) => { (e.target as HTMLImageElement).style.display = "none"; }}
                style={{ width: "100%", borderRadius: 12, border: "1px solid var(--border)", cursor: "zoom-in", marginTop: 6 }} />}
            </section>))}
          <section id="roles" className="panel" style={{ marginBottom: 14, scrollMarginTop: 90 }}>
            <div className="panel-title" style={{ marginBottom: 10 }}>Roles</div>
            <div className="table-wrap"><table><thead><tr><th>Role</th><th>Pages</th><th>Can</th></tr></thead>
              <tbody>{ROLES.map(([r, p, c]) => <tr key={r}><td><b>{r}</b></td><td style={{ fontSize: 13 }}>{p}</td><td style={{ fontSize: 13 }}>{c}</td></tr>)}</tbody></table></div>
            <p className="field-hint">Admins can tick or untick pages for any one person on the Users page.</p>
          </section>
          <section id="coverage" className="panel" style={{ scrollMarginTop: 90 }}>
            <div className="panel-title" style={{ marginBottom: 10 }}>What's built (against the product requirements)</div>
            <div className="table-wrap"><table><thead><tr><th>Area</th><th>Status</th><th>What's there</th></tr></thead>
              <tbody>{COVERAGE.map(([a, d, st]) => <tr key={a}><td style={{ whiteSpace: "nowrap" }}><b>{a}</b></td>
                <td><span className={`badge ${st === "done" ? "badge-online" : st === "partial" ? "badge-warning" : "badge-info"}`}>{st === "done" ? "done" : st === "partial" ? "core done" : "not started"}</span></td>
                <td style={{ fontSize: 13 }}>{d}</td></tr>)}</tbody></table></div>
          </section>
        </div>
      </div>
      {zoom && <div className="modal-backdrop open" onClick={() => setZoom(null)} style={{ cursor: "zoom-out" }}>
        <img src={`/docs/${zoom}`} alt="" style={{ maxWidth: "calc(95 * var(--vw))", maxHeight: "calc(92 * var(--vh))", borderRadius: 12 }} /></div>}
    </>
  );
}
