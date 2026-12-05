export type Severity = "critical" | "high" | "medium" | "low" | "info";
export const SEVERITIES: Severity[] = ["critical", "high", "medium", "low", "info"];

export type Incident = {
  id: number; key: string; rule: string; rule_label: string; source: "server" | "dvr" | "dbmon" | "check" | "cloud" | "backup" | "security" | "database" | "network" | "slo" | "asset" | "virtualization";
  severity: Severity; status: "open" | "acknowledged" | "resolved"; title: string; detail: string;
  server_table: string | null; hospital_id: number | null; watch_id: number | null;
  opened_at: string; last_seen_at: string; acknowledged_at: string | null; acknowledged_by: string | null;
  assigned_to: number | null; assignee: string | null; resolved_at: string | null; resolved_by: string | null;
  auto_resolved: boolean; resolution: string | null; suppressed: string | null; notified_at: string | null;
  escalated_at: string | null; peak_value: number | null;
  /** Related incidents share the first one's id. */
  group_id?: number | null;
};

export type Summary = {
  open: number; acknowledged: number; by_severity: Record<Severity, number>;
  by_source: Record<"server" | "dvr" | "dbmon" | "check" | "cloud" | "backup" | "security" | "database" | "network" | "virtualization" | "slo" | "asset", number>; unassigned: number;
  resolved_24h: number; opened_30d: number; mtta_minutes: number | null; mttr_minutes: number | null;
};

export const SOURCE_LABEL: Record<string, string> = { server: "Server", dvr: "DVR", dbmon: "DB feed", check: "Endpoint check", cloud: "Cloud", backup: "Backup", security: "Security", database: "Database", network: "Network device", slo: "SLO", asset: "Hardware", virtualization: "Virtualization" };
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
  if (m < 60) return `${Math.round(m)}m`;
  const h = Math.floor(m / 60);
  return h < 24 ? `${h}h ${Math.round(m % 60)}m` : `${Math.floor(h / 24)}d ${h % 24}h`;
}
