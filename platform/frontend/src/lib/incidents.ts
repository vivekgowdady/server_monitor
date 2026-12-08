export type Severity = "critical" | "high" | "medium" | "low" | "info";
export const SEVERITIES: Severity[] = ["critical", "high", "medium", "low", "info"];

export type Incident = {
  id: number; key: string; rule: string; rule_label: string; source: "ticket" | "server" | "dvr" | "dbmon" | "check" | "cloud" | "backup" | "security" | "database" | "network" | "slo" | "asset" | "virtualization";
  severity: Severity; status: "open" | "acknowledged" | "resolved"; title: string; detail: string;
  server_table: string | null; hospital_id: number | null; watch_id: number | null;
  opened_at: string; last_seen_at: string; acknowledged_at: string | null; acknowledged_by: string | null;
  assigned_to: number | null; assignee: string | null; resolved_at: string | null; resolved_by: string | null;
  auto_resolved: boolean; resolution: string | null; suppressed: string | null; notified_at: string | null;
  escalated_at: string | null; peak_value: number | null;
  /** Related incidents share the first one's id. */
  group_id?: number | null;
  // ── ticketing ──
  ticket_type: TicketType; type_label: string; ticket_status: TicketStatus; status_label: string; stage: string | null;
  closed_at: string | null; category: string; tags: string[]; requester_name: string; requester_email: string;
  created_by: string | null; manual: boolean; due_at: string | null; first_response_at: string | null;
  sla: Sla; merged_into: number | null;
  approval: "" | "pending" | "approved" | "rejected"; approved_by: string | null; approved_at: string | null;
  planned_start: string | null; planned_end: string | null; root_cause: string; workaround: string;
  csat_score: number | null; csat_comment: string | null; csat_at: string | null;
  team_id?: number | null; team?: string | null; custom?: Record<string, string | number | boolean>; time_spent?: number;
};

export type TicketType = "incident" | "service_request" | "problem" | "change" | "task";
export type TicketStatus = "new" | "open" | "in_progress" | "pending" | "on_hold" | "resolved" | "closed";
export type SlaClock = { due: string; state: "met" | "breached" | "running" | "due_soon" | "paused"; minutes_left: number | null } | null;
export type Sla = { response: SlaClock; resolve: SlaClock; breached: string[] };

export const TYPES: { key: TicketType; label: string; hint: string }[] = [
  { key: "incident", label: "Incident", hint: "Something is broken or down" },
  { key: "service_request", label: "Service request", hint: "Someone needs something: access, a device, an install" },
  { key: "problem", label: "Problem", hint: "The root cause behind one or more incidents" },
  { key: "change", label: "Change", hint: "Planned work that needs approval first" },
  { key: "task", label: "Task", hint: "A piece of work to do" },
];
export const TYPE_LABEL: Record<string, string> = Object.fromEntries(TYPES.map((t) => [t.key, t.label]));
export const STATUSES: { key: TicketStatus; label: string }[] = [
  { key: "new", label: "New" }, { key: "open", label: "Open" }, { key: "in_progress", label: "In progress" },
  { key: "pending", label: "Pending" }, { key: "on_hold", label: "On hold" }, { key: "resolved", label: "Resolved" },
  { key: "closed", label: "Closed" },
];
export const STATUS_LABEL: Record<string, string> = Object.fromEntries(STATUSES.map((s) => [s.key, s.label]));
export const PRIORITIES = ["critical", "high", "medium", "low"] as const;
export const LINK_KINDS: { key: string; label: string }[] = [
  { key: "related", label: "Related to" }, { key: "duplicate", label: "Duplicate of" },
  { key: "caused_by", label: "Caused by (problem)" }, { key: "parent_of", label: "Parent of (subtask)" },
];

/** "2h 10m left", "45m late", "paused", "met". */
export function slaText(c: SlaClock): string {
  if (!c) return "—";
  if (c.state === "met") return "met";
  if (c.state === "paused") return `paused · ${fmtMinutes(Math.abs(c.minutes_left ?? 0))} left`;
  if (c.minutes_left == null) return c.state === "breached" ? "missed" : "—";
  return c.minutes_left < 0 ? `${fmtMinutes(-c.minutes_left)} late` : `${fmtMinutes(c.minutes_left)} left`;
}

/** The clock that matters now: response until answered, then resolution. */
export function slaNow(s: Sla): SlaClock {
  if (s.response && s.response.state !== "met" && s.response.state !== "breached") return s.response;
  return s.resolve ?? s.response;
}

export type Team = { id: number; name: string; description: string; email: string; lead_id: number | null; lead: string | null;
  assign_mode: "none" | "round_robin" | "least_busy"; members: { id: number; username: string }[] };
export type FieldDef = { id?: number; key: string; label: string; kind: "text" | "number" | "select" | "date" | "checkbox";
  ticket_type?: string; required: boolean; position?: number; options: string[] };
export type Template = { id: number; name: string; ticket_type: TicketType; title: string; detail: string; severity: string; category: string;
  tags: string; team_id: number | null; assignee_id: number | null; custom: Record<string, string | number | boolean>; tasks: string[];
  repeat: "none" | "daily" | "weekly" | "monthly"; next_run_at: string | null; last_ticket_id: number | null };
export type AssignRule = { id: number; name: string; position: number; enabled: boolean; match_type: string; match_category: string;
  match_priority: string; match_source: string; match_keyword: string; team_id: number | null; assignee_id: number | null };
export type Escalation = { id: number; name: string; enabled: boolean; match_priority: string; match_type: string;
  trigger: "response" | "resolve" | "idle"; offset_minutes: number; recipients: string[]; reassign_team_id: number | null;
  raise_priority: boolean; describe: string };
export type Hours = { enabled: boolean; tz: string; days: number[]; start: string; end: string; holidays: string[] };

export type TicketMeta = {
  types: { key: TicketType; label: string }[]; priorities: string[];
  categories: { id: number; name: string; ticket_type: string; default_assignee: number | null }[];
  sla: { priority: string; response_minutes: number | null; resolve_minutes: number | null; business_hours?: boolean }[];
  canned: { id: number; title: string; body: string }[];
  views: { id: number; name: string; filters: Record<string, string>; shared: boolean; mine: boolean }[];
  autoclose_days: number; can_manage: boolean;
  hours?: Hours; teams?: Team[]; templates?: Template[]; fields?: FieldDef[]; assign_rules?: AssignRule[];
  notify?: Record<string, { recipients: string[]; enabled: boolean }>; notify_events?: string[]; escalations?: Escalation[];
  recipient_tokens?: { token: string; label: string }[]; roles?: { key: string; label: string }[];
  users?: { id: number; username: string; role: string }[];
};

export const NOTIFY_EVENT_LABEL: Record<string, string> = {
  created: "Ticket created", assigned: "Assigned / moved to a team", status: "Status changed", reply: "Reply to requester",
  note: "Internal note", resolved: "Resolved", reopened: "Reopened", approval: "Change approval", sla_breach: "SLA breached",
};

/** "role:devops" → "Role: DevOps Engineer" etc. */
export function recipientLabel(tok: string, meta: TicketMeta | null): string {
  const fixed = meta?.recipient_tokens?.find((t) => t.token === tok);
  if (fixed) return fixed.label;
  const [kind, val] = [tok.slice(0, tok.indexOf(":")), tok.slice(tok.indexOf(":") + 1)];
  if (kind === "role") return `Role: ${meta?.roles?.find((r) => r.key === val)?.label ?? val}`;
  if (kind === "team") return `Team: ${meta?.teams?.find((t) => String(t.id) === val)?.name ?? `#${val}`}`;
  if (kind === "user") return meta?.users?.find((u) => String(u.id) === val)?.username ?? `user #${val}`;
  if (kind === "email") return val;
  return tok;
}

export type Summary = {
  open: number; acknowledged: number; by_severity: Record<Severity, number>;
  by_source: Record<"server" | "dvr" | "dbmon" | "check" | "cloud" | "backup" | "security" | "database" | "network" | "virtualization" | "slo" | "asset", number>; unassigned: number;
  resolved_24h: number; opened_30d: number; mtta_minutes: number | null; mttr_minutes: number | null;
  by_type?: Record<TicketType, number>; by_status?: Record<string, number>; mine?: number;
  sla_breached?: number; sla_due_soon?: number;
};

export const SOURCE_LABEL: Record<string, string> = { ticket: "Raised by a person", server: "Server", dvr: "DVR", dbmon: "DB feed", check: "Endpoint check", cloud: "Cloud", backup: "Backup", security: "Security", database: "Database", network: "Network device", slo: "SLO", asset: "Hardware", virtualization: "Virtualization" };
export const SUPPRESSED_LABEL: Record<string, string> = {
  muted: "Alerts muted for this item", maintenance: "Maintenance window", master_off: "All alerts switched off",
};

/** Where the incident's subject lives in the app. */
export function subjectLink(i: Incident): string | null {
  if (i.source === "server" && i.server_table) return `/servers/${i.server_table}`;
  if (i.source === "dvr" && i.hospital_id != null) return `/dvr/${i.hospital_id}`;
  if (i.source === "dbmon") return "/databases";
  if (i.source === "check") return "/network/endpoints";
  if (i.source === "cloud") return "/cloud";
  if (i.source === "backup") return "/backups";
  if (i.source === "security") return "/security";
  if (i.source === "database") return "/databases/health";
  if (i.source === "network") return "/network/snmp";
  if (i.source === "slo") return "/slo";
  if (i.source === "asset") return "/inventory";
  if (i.source === "virtualization") return "/vms";
  return null;
}

export function fmtMinutes(m: number | null | undefined): string {
  if (m == null) return "—";
  const t = Math.round(m);
  if (t < 60) return `${t}m`;
  const h = Math.floor(t / 60);
  return h < 24 ? `${h}h ${t % 60}m` : `${Math.floor(h / 24)}d ${h % 24}h`;
}
