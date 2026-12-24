/** Infrastructure → Cloud resources: AWS, Azure and Google Cloud instances, databases and storage, plus cloud costs. */
import { Fragment, useCallback, useState, type FormEvent } from "react";
import CloudMetrics from "../components/CloudMetrics";
import Icon from "../components/Icon";
import { api } from "../lib/api";
import { usePoll } from "../lib/poll";
import { fmtAgo, fmtDateTime } from "../lib/format";

type Provider = "aws" | "azure" | "gcp";
type Kind = "ec2" | "rds" | "s3" | "azure_vm" | "azure_sql" | "azure_storage" | "gce" | "cloudsql" | "gcs";
type Costs = { currency: string; mtd: number; last_month: number; services: { name: string; mtd: number; last_month: number }[];
  month: string; previous_month: string; through: string };
type Account = { id: number; name: string; provider: Provider; aws_account_id: string | null; regions: string[]; services: Kind[]; enabled: boolean;
  alerts_enabled: boolean; sync_secs: number; last_sync_at: string | null; last_sync_ms: number | null; last_error: string;
  resources: number; access_key_id?: string; config_error?: string; untested: boolean;
  costs_enabled: boolean; costs: Costs | null; costs_at: string | null; costs_error: string; costs_note: string;
  tenant_id?: string; client_id?: string; subscription_id?: string; client_email?: string; project_id?: string };
type Resource = { id: number; account_id: number; account: string; kind: Kind; region: string; resource_id: string;
  name: string; state: string; health: "ok" | "impaired" | "stopped" | "unknown"; health_detail: string; type: string;
  cpu_percent: number | null; details: Record<string, string | number | boolean | null>; first_seen: string | null; last_seen: string | null };
type Summary = { ec2_total: number; ec2_running: number; rds_total: number; rds_available: number; s3_total: number; s3_size_gb: number;
  impaired: number; stopped: number; kinds: Record<Kind, { total: number; up: number }> };
type Svc = "ec2" | "rds" | "s3";
type Out = { accounts: Account[]; resources: Resource[]; summary: Summary; can_manage: boolean; regions: string[]; intervals: number[];
  iam_policy: object; service_actions: Record<Svc, string[]>; cost_actions: string[]; cost_refresh_hours: number };

const KIND: Record<Kind, string> = { ec2: "EC2", rds: "RDS", s3: "S3", azure_vm: "Azure VM", azure_sql: "Azure SQL", azure_storage: "Azure Storage",
  gce: "Compute Engine", cloudsql: "Cloud SQL", gcs: "Cloud Storage" };
const SVC_LABEL: Record<Kind, string> = { ec2: "EC2 instances", rds: "RDS databases", s3: "S3 buckets", azure_vm: "Virtual machines",
  azure_sql: "SQL databases", azure_storage: "Storage accounts", gce: "Compute Engine instances", cloudsql: "Cloud SQL instances", gcs: "Cloud Storage buckets" };
const PROVIDER_LABEL: Record<Provider, string> = { aws: "AWS", azure: "Azure", gcp: "Google Cloud" };
const PROVIDER_KINDS: Record<Provider, Kind[]> = { aws: ["ec2", "rds", "s3"], azure: ["azure_vm", "azure_sql", "azure_storage"], gcp: ["gce", "cloudsql", "gcs"] };
const AWS_KINDS: Kind[] = PROVIDER_KINDS.aws;
const INSTANCE_KINDS: Kind[] = ["ec2", "azure_vm", "gce"];
const DB_KINDS: Kind[] = ["rds", "azure_sql", "cloudsql"];
const STORAGE_KINDS: Kind[] = ["s3", "azure_storage", "gcs"];
const UNTESTED = "Untested — not yet verified on a real account";

function Untested() {
  return <span className="badge badge-warning" title="Built from the official API documentation and checked with test data, but not yet tried against a real account. Please report anything that looks wrong.">{UNTESTED}</span>;
}

function money(v: number, currency: string) {
  try { return new Intl.NumberFormat(undefined, { style: "currency", currency, maximumFractionDigits: 2 }).format(v); }
  catch { return `${v.toFixed(2)} ${currency}`; }
}

/** Least-privilege policy for the chosen services. */
function policyFor(services: Kind[], actions: Record<Svc, string[]>, costActions: string[]) {
  return { Version: "2012-10-17", Statement: [{ Sid: "InfraPulseReadOnly", Effect: "Allow", Resource: "*",
    Action: ["sts:GetCallerIdentity", ...services.filter((s): s is Svc => s in actions).flatMap((s) => actions[s]), "cloudwatch:GetMetricData", ...costActions] }] };
}
const HEALTH_BADGE: Record<Resource["health"], string> = { ok: "badge-online", impaired: "badge-offline", stopped: "badge-warning", unknown: "badge-info" };
const every = (s: number) => (s < 3600 ? `${s / 60} minutes` : "1 hour");
const gb = (v: unknown) => (typeof v !== "number" ? "—" : v >= 1024 ? `${(v / 1024).toFixed(2)} TB` : v >= 1 ? `${v.toFixed(1)} GB` : `${(v * 1024).toFixed(0)} MB`);

function Modal({ title, onClose, children, width = 640 }: { title: string; onClose: () => void; children: React.ReactNode; width?: number }) {
  return (
    <div className="modal-backdrop open" onMouseDown={(e) => { if (e.target === e.currentTarget) onClose(); }}>
      <div className="modal" style={{ width, maxWidth: "calc(100 * var(--vw) - 32px)", maxHeight: "calc(100 * var(--vh) - 48px)", overflowY: "auto" }}>
        <div className="modal-title">{title}</div>
        {children}
      </div>
    </div>
  );
}

function AccountForm({ initial, d, onClose, onSaved }: { initial: Account | null; d: Out; onClose: () => void; onSaved: (m: string) => void }) {
  const [f, setF] = useState({ provider: (initial?.provider ?? "aws") as Provider, name: initial?.name ?? "",
    access_key_id: initial?.access_key_id ?? "", secret_access_key: "",
    tenant_id: initial?.tenant_id ?? "", client_id: initial?.client_id ?? "", client_secret: "", subscription_id: initial?.subscription_id ?? "",
    service_account_json: "",
    regions: initial ? initial.regions : ["ap-south-1"], services: initial?.services ?? AWS_KINDS, sync_secs: initial?.sync_secs ?? 300, enabled: initial?.enabled ?? true,
    alerts_enabled: initial?.alerts_enabled ?? true, costs_enabled: initial ? initial.costs_enabled : true });
  const [err, setErr] = useState("");
  const [busy, setBusy] = useState(false);
  const [ok, setOk] = useState("");
  const [policy, setPolicy] = useState(false);
  const set = <K extends keyof typeof f>(k: K, v: (typeof f)[K]) => { setF((p) => ({ ...p, [k]: v })); setOk(""); };
  const prov = f.provider;
  const label = PROVIDER_LABEL[prov];
  const needsRegions = prov === "aws" && (f.services.includes("ec2") || f.services.includes("rds"));
  const canTest = prov === "aws" ? !!(f.access_key_id && f.secret_access_key)
    : prov === "azure" ? !!(f.tenant_id && f.client_id && f.subscription_id && f.client_secret) : !!f.service_account_json.trim();
  async function submit(e: FormEvent) {
    e.preventDefault(); setErr(""); setBusy(true);
    try {
      if (initial) await api(`/cloud/accounts/${initial.id}`, { method: "PUT", body: f });
      else await api("/cloud/accounts", { method: "POST", body: f });
      onSaved(initial ? `Account '${f.name}' saved. It will be read again within a minute.` : `Account '${f.name}' added. The first read starts within a minute.`);
    } catch (ex) { setErr(ex instanceof Error ? ex.message : "Could not save"); }
    finally { setBusy(false); }
  }
  async function test() {
    setErr(""); setOk(""); setBusy(true);
    try {
      const r = await api<{ aws_account_id: string }>("/cloud/test", { method: "POST", body: f });
      setOk(prov === "aws" ? `Keys work: AWS account ${r.aws_account_id}.` : prov === "azure" ? `Sign-in works: Azure subscription ${r.aws_account_id}.`
        : `Key works: Google Cloud project ${r.aws_account_id}.`);
    }
    catch (ex) { setErr(ex instanceof Error ? ex.message : "Test failed"); }
    finally { setBusy(false); }
  }
  const secretHint = initial ? "•••••••• (unchanged)" : "";
  return (
    <Modal title={initial ? `Edit ${label} account: ${initial.name}` : `Add ${label} account`} onClose={onClose} width={680}>
      <form onSubmit={submit}>
        <div className="form-group"><label htmlFor="c-prov">Cloud</label>
          <div style={{ display: "flex", gap: 10, alignItems: "center", flexWrap: "wrap" }}>
            <select id="c-prov" value={prov} disabled={!!initial} style={{ maxWidth: 220 }}
                    onChange={(e) => { const p = e.target.value as Provider; setF((x) => ({ ...x, provider: p, services: PROVIDER_KINDS[p], costs_enabled: p !== "gcp" })); setOk(""); setErr(""); }}>
              {(Object.keys(PROVIDER_LABEL) as Provider[]).map((p) => <option key={p} value={p}>{PROVIDER_LABEL[p]}</option>)}</select>
            {prov !== "aws" && <Untested />}
          </div>
          {initial && <div className="field-hint">The cloud of an account can't be changed. Add a new account instead.</div>}</div>
        {prov === "aws" && <>
          <p className="field-hint" style={{ marginTop: 0 }}>Create an IAM user with the read-only policy below and an access key for it.
            InfraPulse only reads: it never starts, stops or changes anything. <button type="button" className="btn btn-ghost btn-sm" onClick={() => setPolicy(!policy)}>{policy ? "Hide" : "Show"} IAM policy</button></p>
          {policy && <pre className="mono" style={{ fontSize: 11, background: "var(--bg3)", padding: 10, borderRadius: 10, overflowX: "auto", maxHeight: 220 }}>{JSON.stringify(policyFor(f.services, d.service_actions, f.costs_enabled ? d.cost_actions : []), null, 2)}</pre>}
        </>}
        {prov === "azure" && <p className="field-hint" style={{ marginTop: 0 }}>In Microsoft Entra ID, create an app registration and add a client secret.
          On the subscription, give the app the <b>Reader</b> role, and <b>Cost Management Reader</b> to read costs.
          InfraPulse only reads: it never starts, stops or changes anything.</p>}
        {prov === "gcp" && <p className="field-hint" style={{ marginTop: 0 }}>In the project, create a service account and give it the <b>Viewer</b> role (roles/viewer).
          Then create a JSON key for it and paste the whole file below. InfraPulse asks only for read-only access and never changes anything.</p>}
        <div className="grid-2">
          <div className="form-group"><label htmlFor="c-name">Name</label>
            <input id="c-name" type="text" required maxLength={120} value={f.name} onChange={(e) => set("name", e.target.value)} placeholder={`Production ${label}`} /></div>
          <div className="form-group"><label htmlFor="c-int">Read every</label>
            <select id="c-int" value={f.sync_secs} onChange={(e) => set("sync_secs", Number(e.target.value))}>
              {d.intervals.map((s) => <option key={s} value={s}>{every(s)}</option>)}</select></div>
          {prov === "aws" && <>
            <div className="form-group"><label htmlFor="c-ak">Access key ID</label>
              <input id="c-ak" type="text" required className="mono" autoComplete="off" value={f.access_key_id} onChange={(e) => set("access_key_id", e.target.value.trim())} placeholder="AKIA…" /></div>
            <div className="form-group"><label htmlFor="c-sk">Secret access key</label>
              <input id="c-sk" type="password" autoComplete="new-password" required={!initial} value={f.secret_access_key}
                     onChange={(e) => set("secret_access_key", e.target.value)} placeholder={secretHint} /></div>
          </>}
          {prov === "azure" && <>
            <div className="form-group"><label htmlFor="c-tn">Tenant ID</label>
              <input id="c-tn" type="text" required className="mono" autoComplete="off" value={f.tenant_id} onChange={(e) => set("tenant_id", e.target.value.trim())} placeholder="GUID or yourcompany.onmicrosoft.com" /></div>
            <div className="form-group"><label htmlFor="c-sub">Subscription ID</label>
              <input id="c-sub" type="text" required className="mono" autoComplete="off" value={f.subscription_id} onChange={(e) => set("subscription_id", e.target.value.trim())} placeholder="00000000-0000-0000-0000-000000000000" /></div>
            <div className="form-group"><label htmlFor="c-cid">Client (application) ID</label>
              <input id="c-cid" type="text" required className="mono" autoComplete="off" value={f.client_id} onChange={(e) => set("client_id", e.target.value.trim())} placeholder="00000000-0000-0000-0000-000000000000" /></div>
            <div className="form-group"><label htmlFor="c-cs">Client secret</label>
              <input id="c-cs" type="password" autoComplete="new-password" required={!initial} value={f.client_secret}
                     onChange={(e) => set("client_secret", e.target.value)} placeholder={secretHint} /></div>
          </>}
        </div>
        {prov === "gcp" && <div className="form-group"><label htmlFor="c-key">Service account JSON key</label>
          <textarea id="c-key" className="mono" rows={6} spellCheck={false} required={!initial} value={f.service_account_json} style={{ fontSize: 11 }}
                    onChange={(e) => set("service_account_json", e.target.value)}
                    placeholder={initial ? `Leave empty to keep the saved key (${initial.client_email ?? ""})` : '{ "type": "service_account", "project_id": "…", … }'} />
          <div className="field-hint">Stored encrypted. The private key is never shown again.</div></div>}
        <div className="form-group"><label>What to read</label>
          <div className="recipient-picker">
            {PROVIDER_KINDS[prov].map((s) => (
              <label key={s} className="recipient-chip"><input type="checkbox" checked={f.services.includes(s)}
                onChange={() => set("services", f.services.includes(s) ? f.services.filter((x) => x !== s) : [...f.services, s])} />{SVC_LABEL[s]}</label>))}
          </div>
          <div className="field-hint">{prov === "aws" ? "Untick what this key has no permission for; unticked services are never called. The IAM policy above follows your choice."
            : prov === "azure" ? "Unticked services are never called. The whole subscription is read (every region)." : "Unticked services are never called. Every zone and region of the project is read."}</div></div>
        {needsRegions && <div className="form-group"><label>Regions to scan for EC2 / RDS (S3 buckets are found in every region)</label>
          <div className="recipient-picker">
            {d.regions.map((r) => (
              <label key={r} className="recipient-chip"><input type="checkbox" checked={f.regions.includes(r)}
                onChange={() => set("regions", f.regions.includes(r) ? f.regions.filter((x) => x !== r) : [...f.regions, r])} />{r}</label>))}
          </div></div>}
        <div style={{ display: "flex", gap: 18, flexWrap: "wrap", marginBottom: 8 }}>
          <label style={{ display: "flex", alignItems: "center", gap: 8, margin: 0 }}><span className="toggle"><input type="checkbox" checked={f.enabled} onChange={(e) => set("enabled", e.target.checked)} /><span className="toggle-slider" /></span>Read this account</label>
          <label style={{ display: "flex", alignItems: "center", gap: 8, margin: 0 }}><span className="toggle"><input type="checkbox" checked={f.alerts_enabled} onChange={(e) => set("alerts_enabled", e.target.checked)} /><span className="toggle-slider" /></span>Send alerts (incidents)</label>
          {prov !== "gcp" && <label style={{ display: "flex", alignItems: "center", gap: 8, margin: 0 }}><span className="toggle"><input type="checkbox" checked={f.costs_enabled} onChange={(e) => set("costs_enabled", e.target.checked)} /><span className="toggle-slider" /></span>Read costs</label>}
        </div>
        <div className="field-hint" style={{ marginBottom: 8 }}>
          {prov === "aws" ? `Costs: month to date and last month, per service, from Cost Explorer. Needs ce:GetCostAndUsage (in the policy above). AWS charges $0.01 per request, so costs are read at most every ${d.cost_refresh_hours} hours.`
            : prov === "azure" ? `Costs: month to date and last month, per service, from Cost Management. Needs the Cost Management Reader role. Read at most every ${d.cost_refresh_hours} hours.`
            : "Costs need a BigQuery billing export, so they aren't read for Google Cloud."}
          {prov === "azure" && <> <Untested /></>}</div>
        {ok && <div className="flash success">{ok}</div>}
        {err && <div className="flash danger">{err}</div>}
        <div className="modal-footer">
          <button type="button" className="btn btn-ghost" style={{ marginRight: "auto" }} disabled={busy || !canTest} onClick={test}
                  title={!canTest ? (prov === "gcp" ? "Paste the key to test" : "Enter the secret to test") : ""}>{prov === "aws" ? "Test keys" : "Test sign-in"}</button>
          <button type="button" className="btn btn-ghost" onClick={onClose}>Cancel</button>
          <button type="submit" className="btn btn-primary" disabled={busy || f.services.length === 0 || (needsRegions && f.regions.length === 0)}>{busy ? "Checking…" : "Save"}</button>
        </div>
      </form>
    </Modal>
  );
}

const RANGES: [number, string][] = [[1, "1 h"], [6, "6 h"], [24, "24 h"], [168, "7 days"], [720, "30 days"]];

function Detail({ r, onClose }: { r: Resource; onClose: () => void }) {
  const [hours, setHours] = useState(r.kind === "s3" ? 720 : 6);
  const aws = AWS_KINDS.includes(r.kind);
  const rows: [string, unknown][] = [["Account", r.account], ["Region", r.region], ["ID", r.resource_id], ["Type", r.type], ["State", r.state],
    ["Health", r.health_detail || r.health], ["CPU", r.cpu_percent == null ? null : `${r.cpu_percent}%`],
    ...Object.entries(r.details).map(([k, v]) => [k.replace(/_/g, " "), k.endsWith("_gb") ? gb(v) : typeof v === "boolean" ? (v ? "yes" : "no") : v] as [string, unknown]),
    ["First seen", fmtDateTime(r.first_seen)], ["Last read", fmtDateTime(r.last_seen)]];
  return (
    <Modal title={`${KIND[r.kind]} · ${r.name}`} onClose={onClose} width={1040}>
      {aws ? <>
        <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", gap: 10, flexWrap: "wrap", marginBottom: 10 }}>
          <span className="text-muted" style={{ fontSize: 12 }}>Graphs from AWS CloudWatch{r.kind === "s3" ? " (S3 storage is measured once a day)" : ""}</span>
          <div className="filter-chips">{RANGES.filter(([h]) => r.kind !== "s3" || h >= 168).map(([h, l]) => (
            <button key={h} type="button" className={`fchip${hours === h ? " active" : ""}`} onClick={() => setHours(h)}>{l}</button>))}</div>
        </div>
        <CloudMetrics resourceId={r.id} hours={hours} />
      </> : <p className="field-hint" style={{ marginTop: 0 }}>Graphs are only available for AWS resources for now. Azure and Google Cloud resources show their state and health. <Untested /></p>}
      <div className="graph-section-title" style={{ marginTop: aws ? 16 : 0 }}>Details</div>
      <div className="table-wrap"><table><tbody>
        {rows.filter(([, v]) => v !== null && v !== undefined && v !== "").map(([k, v]) => (
          <tr key={k}><td className="text-muted" style={{ textTransform: "capitalize", whiteSpace: "nowrap" }}>{k}</td><td className="mono" style={{ fontSize: 12, wordBreak: "break-all" }}>{String(v)}</td></tr>))}
      </tbody></table></div>
      <div className="modal-footer"><button className="btn btn-ghost" onClick={onClose}>Close</button></div>
    </Modal>
  );
}

export default function Cloud() {
  const [d, setD] = useState<Out | null>(null);
  const [flash, setFlash] = useState<{ kind: string; msg: string } | null>(null);
  const [kind, setKind] = useState<"all" | Kind | "bad">("all");
  const [openCosts, setOpenCosts] = useState<number | null>(null);
  const [region, setRegion] = useState("");
  const [q, setQ] = useState("");
  const [edit, setEdit] = useState<Account | "new" | null>(null);
  const [view, setView] = useState<Resource | null>(null);
  const [syncing, setSyncing] = useState<number | null>(null);

  const load = useCallback(() => api<Out>("/cloud").then(setD).catch((e) => setFlash({ kind: "danger", msg: e.message })), []);
  usePoll(load, 30000);

  async function syncNow(a: Account) {
    setSyncing(a.id);
    try {
      const r = await api<Account>(`/cloud/accounts/${a.id}/sync`, { method: "POST" });
      setFlash(r.last_error ? { kind: "warning", msg: `Read '${a.name}' with problems: ${r.last_error}` } : { kind: "success", msg: `Read '${a.name}' in ${((r.last_sync_ms ?? 0) / 1000).toFixed(1)} s.` });
      load();
    } catch (e) { setFlash({ kind: "danger", msg: e instanceof Error ? e.message : "Sync failed" }); }
    finally { setSyncing(null); }
  }
  async function remove(a: Account) {
    const p = PROVIDER_LABEL[a.provider] ?? "cloud";
    if (!confirm(`Remove the ${p} account '${a.name}' and its ${a.resources} resources from InfraPulse? Nothing changes in ${p}.`)) return;
    try { await api(`/cloud/accounts/${a.id}`, { method: "DELETE" }); setFlash({ kind: "success", msg: `Account '${a.name}' removed.` }); load(); }
    catch (e) { setFlash({ kind: "danger", msg: e instanceof Error ? e.message : "Could not remove" }); }
  }

  const s = d?.summary;
  const all = d?.resources ?? [];
  const regions = [...new Set(all.map((r) => r.region))].sort();
  const shown = all
    .filter((r) => kind === "all" || (kind === "bad" ? r.health === "impaired" : r.kind === kind))
    .filter((r) => !region || r.region === region)
    .filter((r) => !q.trim() || `${r.name} ${r.resource_id} ${r.type} ${r.account}`.toLowerCase().includes(q.trim().toLowerCase()))
    .sort((a, b) => Number(b.health === "impaired") - Number(a.health === "impaired") || a.kind.localeCompare(b.kind) || a.name.localeCompare(b.name));
  const lastSync = d?.accounts.map((a) => a.last_sync_at).filter(Boolean).sort().pop() ?? null;
  // Only AWS accounts: the cards keep their AWS names. With Azure / Google Cloud they count every cloud.
  const multi = !!d?.accounts.some((a) => a.provider !== "aws");
  const count = (ks: Kind[], f: "total" | "up") => ks.reduce((n, k) => n + (s?.kinds?.[k]?.[f] ?? 0), 0);
  const extraKinds = (Object.keys(KIND) as Kind[]).filter((k) => !AWS_KINDS.includes(k) && (s?.kinds?.[k]?.total ?? 0) > 0);
  const costAccounts = d?.accounts.filter((a) => a.costs_enabled || a.costs || a.costs_note) ?? [];

  return (
    <>
      <div className="page-header">
        <div><h1>Cloud resources</h1><p>AWS, Azure and Google Cloud instances, databases and storage, read-only</p></div>
        {d?.can_manage && <button className="btn btn-primary" onClick={() => setEdit("new")}>+ Add cloud account</button>}
      </div>
      {flash && <div className="flash-messages"><div className={`flash ${flash.kind}`}>{flash.msg}</div></div>}

      <div className="kpi-grid">
        <div className="kpi k-ocean"><div className="kpi-top"><span className="kpi-label">{multi ? "Instances" : "EC2 instances"}</span><span className="kpi-icon"><Icon name="servers" /></span></div>
          <div className="kpi-value">{!s ? "—" : multi ? count(INSTANCE_KINDS, "total") : s.ec2_total}</div>
          <div className="kpi-sub">{multi ? `${count(INSTANCE_KINDS, "up")} running` : `${s?.ec2_running ?? 0} running`}</div></div>
        <div className="kpi k-violet"><div className="kpi-top"><span className="kpi-label">{multi ? "Databases" : "RDS databases"}</span><span className="kpi-icon"><Icon name="database" /></span></div>
          <div className="kpi-value">{!s ? "—" : multi ? count(DB_KINDS, "total") : s.rds_total}</div>
          <div className="kpi-sub">{multi ? `${count(DB_KINDS, "up")} healthy` : `${s?.rds_available ?? 0} available`}</div></div>
        <div className="kpi k-mint"><div className="kpi-top"><span className="kpi-label">{multi ? "Storage" : "S3 buckets"}</span><span className="kpi-icon"><Icon name="grid" /></span></div>
          <div className="kpi-value">{!s ? "—" : multi ? count(STORAGE_KINDS, "total") : s.s3_total}</div>
          <div className="kpi-sub">{multi ? "buckets and storage accounts" : `${s ? gb(s.s3_size_gb) : "—"} stored`}</div></div>
        <div className="kpi k-red"><div className="kpi-top"><span className="kpi-label">Unhealthy</span><span className="kpi-icon"><Icon name="incident" /></span></div>
          <div className="kpi-value">{s?.impaired ?? "—"}</div><div className="kpi-sub">failed checks or bad state</div></div>
        <div className="kpi k-sunset"><div className="kpi-top"><span className="kpi-label">Stopped</span><span className="kpi-icon"><Icon name="bell" /></span></div>
          <div className="kpi-value">{s?.stopped ?? "—"}</div><div className="kpi-sub">instances and databases</div></div>
        <div className="kpi k-pink"><div className="kpi-top"><span className="kpi-label">Last read</span><span className="kpi-icon"><Icon name="reports" /></span></div>
          <div className="kpi-value" style={{ fontSize: 18 }}>{lastSync ? fmtAgo(lastSync) : "—"}</div><div className="kpi-sub">{d?.accounts.length ?? 0} account{d?.accounts.length === 1 ? "" : "s"}</div></div>
      </div>

      {d && d.accounts.length > 0 && (
        <div className="panel" style={{ marginBottom: 14 }}>
          <div className="panel-head"><div><div className="panel-title">Accounts</div><div className="panel-sub">Read on a schedule with read-only keys</div></div></div>
          <div className="table-wrap"><table>
            <thead><tr><th>Account</th><th className="hide-mobile">Reads</th><th>Resources</th><th>Last read</th><th>Status</th>{d.can_manage && <th />}</tr></thead>
            <tbody>{d.accounts.map((a) => (
              <tr key={a.id}>
                <td><b>{a.name}</b> <span className="meta-chip">{PROVIDER_LABEL[a.provider] ?? a.provider}</span>{a.untested && <> <Untested /></>}
                  <div className="text-muted mono" style={{ fontSize: 11 }}>{a.aws_account_id ?? "—"}{(a.access_key_id || a.client_id || a.client_email) ? ` · ${a.access_key_id || a.client_id || a.client_email}` : ""}</div></td>
                <td className="hide-mobile" style={{ fontSize: 12 }}>{a.services.map((s) => KIND[s]).join(", ")}
                  {a.provider === "aws" ? (a.services.includes("ec2") || a.services.includes("rds")) && <div className="text-muted">{a.regions.join(", ")}</div>
                    : <div className="text-muted">all regions</div>}</td>
                <td>{a.resources}</td>
                <td className="text-muted">{a.last_sync_at ? fmtAgo(a.last_sync_at) : "not yet"}<div style={{ fontSize: 11 }}>every {every(a.sync_secs)}</div></td>
                <td>{!a.enabled ? <span className="badge badge-info">paused</span> : a.config_error || a.last_error
                  ? <><span className="badge badge-warning">problem</span><div style={{ fontSize: 11, color: "var(--text-muted)", maxWidth: 360 }}>{a.config_error || a.last_error}</div></>
                  : a.last_sync_at ? <span className="badge badge-online">ok</span> : <span className="badge badge-info">pending</span>}
                  {!a.alerts_enabled && <div style={{ fontSize: 11, color: "var(--text-muted)" }}>alerts off</div>}</td>
                {d.can_manage && <td style={{ whiteSpace: "nowrap", textAlign: "right" }}>
                  <button className="btn btn-ghost btn-sm" disabled={syncing === a.id || !a.enabled} onClick={() => syncNow(a)}>{syncing === a.id ? "Reading…" : "Sync now"}</button>{" "}
                  <button className="btn btn-ghost btn-sm" onClick={() => setEdit(a)}>Edit</button>{" "}
                  <button className="btn btn-danger btn-sm" onClick={() => remove(a)}>Remove</button></td>}
              </tr>))}</tbody>
          </table></div>
        </div>
      )}

      {d && costAccounts.length > 0 && (
        <div className="panel" style={{ marginBottom: 14 }}>
          <div className="panel-head"><div><div className="panel-title">Costs</div>
            <div className="panel-sub">Spend so far this month and last month, per account. Read at most every {d.cost_refresh_hours} hours.</div></div></div>
          <div className="table-wrap"><table>
            <thead><tr><th>Account</th><th>This month</th><th>Last month</th><th className="hide-mobile">Biggest services this month</th><th>Updated</th></tr></thead>
            <tbody>{costAccounts.map((a) => {
              const c = a.costs;
              return (<Fragment key={a.id}>
                <tr style={{ cursor: c?.services.length ? "pointer" : undefined }} onClick={() => c?.services.length && setOpenCosts(openCosts === a.id ? null : a.id)}>
                  <td><b>{a.name}</b> <span className="meta-chip">{PROVIDER_LABEL[a.provider] ?? a.provider}</span>{a.provider === "azure" && <> <Untested /></>}</td>
                  {a.costs_note ? <td colSpan={4} className="text-muted" style={{ fontSize: 12 }}>{a.costs_note}, so costs aren't read for Google Cloud.</td> : <>
                    <td style={{ fontWeight: 600 }}>{c ? money(c.mtd, c.currency) : "—"}</td>
                    <td>{c ? money(c.last_month, c.currency) : "—"}</td>
                    <td className="hide-mobile text-muted" style={{ fontSize: 12 }}>{c ? (c.services.filter((x) => x.mtd > 0).slice(0, 3).map((x) => `${x.name} ${money(x.mtd, c.currency)}`).join(" · ") || "Nothing yet")
                      : !a.costs_enabled ? "Costs are off for this account." : ""}
                      {c && c.services.length > 0 && <span className="text-muted"> · {openCosts === a.id ? "hide" : "show all"}</span>}</td>
                    <td className="text-muted" style={{ fontSize: 12 }}>{a.costs_at ? fmtAgo(a.costs_at) : a.costs_enabled ? "within a minute" : "—"}
                      {a.costs_error && <><div><span className="badge badge-warning">problem</span></div><div style={{ fontSize: 11, maxWidth: 360 }}>{a.costs_error}</div></>}</td>
                  </>}
                </tr>
                {openCosts === a.id && c && c.services.map((x) => (
                  <tr key={`${a.id}-${x.name}`} style={{ fontSize: 12 }}>
                    <td className="text-muted" style={{ paddingLeft: 28 }}>{x.name}</td><td>{money(x.mtd, c.currency)}</td><td>{money(x.last_month, c.currency)}</td>
                    <td className="hide-mobile" /><td /></tr>))}
              </Fragment>);
            })}</tbody>
          </table></div>
        </div>
      )}

      <div className="panel" style={{ marginBottom: 14 }}>
        <div className="panel-head" style={{ flexWrap: "wrap", gap: 10 }}>
          <div className="filter-chips">
            {([["all", `All (${all.length})`], ["ec2", `EC2 (${s?.ec2_total ?? 0})`], ["rds", `RDS (${s?.rds_total ?? 0})`], ["s3", `S3 (${s?.s3_total ?? 0})`],
               ...extraKinds.map((k) => [k, `${KIND[k]} (${s?.kinds[k].total ?? 0})`] as const), ["bad", `Unhealthy (${s?.impaired ?? 0})`]] as const).map(([k, l]) => (
              <button key={k} type="button" className={`fchip${kind === k ? " active" : ""}`} onClick={() => setKind(k)}>{l}</button>))}
          </div>
          <div style={{ display: "flex", gap: 8, flexWrap: "wrap" }}>
            <select aria-label="Region" value={region} onChange={(e) => setRegion(e.target.value)} style={{ maxWidth: 180 }}>
              <option value="">All regions</option>{regions.map((r) => <option key={r}>{r}</option>)}</select>
            <input type="search" placeholder="Search name, ID or type…" value={q} onChange={(e) => setQ(e.target.value)} style={{ maxWidth: 260 }} />
          </div>
        </div>
        {!d ? <div className="text-muted">Loading…</div> : d.accounts.length === 0 ? (
          <div className="empty-chart" style={{ minHeight: 180 }}><b>No cloud accounts yet</b>
            {d.can_manage ? "Add an AWS, Azure or Google Cloud account with read-only access to list its instances, databases and storage." : "An admin can add a cloud account."}</div>
        ) : (
          <div className="table-wrap"><table>
            <thead><tr><th>Resource</th><th>Kind</th><th>State</th><th>Health</th><th className="hide-mobile">Type</th><th>CPU</th><th className="hide-mobile">Details</th><th className="hide-mobile">Region</th></tr></thead>
            <tbody>{shown.map((r) => (
              <tr key={r.id} style={{ cursor: "pointer" }} onClick={() => setView(r)}>
                <td><div style={{ fontWeight: 600 }}>{r.name}</div>{r.name !== r.resource_id && <div className="text-muted mono" style={{ fontSize: 11 }}>{r.resource_id}</div>}</td>
                <td><span className="meta-chip">{KIND[r.kind]}</span></td>
                <td style={{ fontSize: 13 }}>{r.state}</td>
                <td><span className={`badge ${HEALTH_BADGE[r.health]}`}>{r.health}</span>
                  {r.health === "impaired" && <div style={{ fontSize: 11, color: "var(--red)", maxWidth: 260 }}>{r.health_detail}</div>}</td>
                <td className="hide-mobile" style={{ fontSize: 12 }}>{r.type}</td>
                <td style={{ color: r.cpu_percent != null && r.cpu_percent >= 90 ? "var(--red)" : r.cpu_percent != null && r.cpu_percent >= 70 ? "var(--yellow)" : undefined }}>
                  {r.cpu_percent == null ? "—" : `${r.cpu_percent.toFixed(1)}%`}</td>
                <td className="hide-mobile text-muted" style={{ fontSize: 12 }}>
                  {r.kind === "ec2" || r.kind === "gce" ? (r.details.public_ip || r.details.private_ip || "—")
                    : r.kind === "rds" ? `${gb(r.details.free_gb)} free of ${r.details.allocated_gb ?? "—"} GB${r.details.multi_az ? " · Multi-AZ" : ""}`
                    : r.kind === "s3" ? `${gb(r.details.size_gb)}${typeof r.details.objects === "number" ? ` · ${r.details.objects.toLocaleString()} objects` : ""}`
                    : r.kind === "azure_vm" ? [r.details.os, r.details.resource_group].filter(Boolean).join(" · ") || "—"
                    : r.kind === "azure_sql" ? [typeof r.details.max_size_gb === "number" ? `${gb(r.details.max_size_gb)} max` : null, r.details.server].filter(Boolean).join(" · ") || "—"
                    : r.kind === "cloudsql" ? [r.details.allocated_gb != null ? `${r.details.allocated_gb} GB disk` : null, r.details.high_availability ? "HA" : null].filter(Boolean).join(" · ") || "—"
                    : r.kind === "azure_storage" ? [r.details.account_kind, r.details.access_tier].filter(Boolean).join(" · ") || "—"
                    : String(r.details.storage_class ?? "—")}</td>
                <td className="hide-mobile text-muted" style={{ fontSize: 12 }}>{r.region}</td>
              </tr>))}
              {shown.length === 0 && <tr><td colSpan={8} className="text-muted">{all.length ? "Nothing matches." : "No resources found yet. The first read happens within a minute of adding an account."}</td></tr>}
            </tbody>
          </table></div>
        )}
      </div>
      <p className="field-hint">CPU is the CloudWatch average of the last 5 minutes; S3 size and object counts are CloudWatch daily figures. Azure and Google Cloud resources show state and health only. Incidents open for unhealthy resources and for CPU above the limit in Alerts → Rules; a stopped or deallocated VM is not an incident.</p>

      {edit && d && <AccountForm initial={edit === "new" ? null : edit} d={d} onClose={() => setEdit(null)}
                                 onSaved={(m) => { setEdit(null); setFlash({ kind: "success", msg: m }); load(); }} />}
      {view && <Detail r={view} onClose={() => setView(null)} />}
    </>
  );
}
