/** Virtual machines page: hypervisor / Kubernetes API sources (Proxmox VE, VMware vCenter, Kubernetes),
 *  their hosts, and each cluster's nodes, unhealthy pods and deployments below desired replicas. */
import { useCallback, useState, type FormEvent } from "react";
import { ApiError, api } from "../lib/api";
import { usePoll } from "../lib/poll";
import { fmtAgo, fmtDuration } from "../lib/format";

type Kind = "proxmox" | "vmware" | "kubernetes";
export type VirtSource = { id: number; name: string; kind: Kind; kind_label: string; url: string; verify_tls: boolean; has_ca_cert: boolean;
  sync_secs: number; enabled: boolean; alerts_enabled: boolean; status: "unknown" | "ok" | "partial" | "down"; last_sync_at: string | null;
  last_ok_at: string | null; last_sync_ms: number | null; last_error: string; version: string; untested: boolean;
  counts: { hosts: number; vms: number; pods: number | null }; ca_cert?: string; ident?: string; secret_mask?: string; config_error?: string };
type Host = { name: string; status: string; cpu_percent?: number | null; cpus?: number | null; mem_used_gb?: number | null;
  mem_total_gb?: number | null; uptime_s?: number | null; source: string; source_id: number; kind: Kind };
type Node = { name: string; ready: boolean; ready_reason: string; unschedulable: boolean; roles: string[]; kubelet: string;
  cpu_capacity: number | null; cpu_allocatable: number | null; mem_capacity_gb: number | null; mem_allocatable_gb: number | null;
  cpu_usage: number | null; mem_usage_gb: number | null };
type Pod = { namespace: string; name: string; phase: string; reason: string; restarts: number; node: string };
type Deploy = { namespace: string; name: string; desired: number; available: number; ready: number; updated: number };
type Cluster = { source_id: number; name: string; status: string; version: string; last_ok_at: string | null; metrics: boolean;
  nodes: Node[]; pods: { total: number; running: number; pending: number; failed: number; succeeded: number; unhealthy: number } | null;
  unhealthy_pods: Pod[]; deployments_total: number; deployments_degraded: Deploy[] };
type Out = { sources: VirtSource[]; hosts: Host[]; clusters: Cluster[]; can_manage: boolean; kinds: Record<Kind, string>; intervals: number[] };

const UNTESTED = "Untested — not yet verified on a real server";
const STATUS_BADGE: Record<VirtSource["status"], [string, string]> = {
  ok: ["badge-online", "ok"], partial: ["badge-warning", "partly read"], down: ["badge-offline", "can't read"], unknown: ["badge-info", "pending"] };
const every = (s: number) => (s < 3600 ? `${s / 60} minutes` : "1 hour");
const gb = (v: number | null | undefined) => (v == null ? "—" : `${v >= 100 ? Math.round(v) : v.toFixed(1)} GB`);

const HELP: Record<Kind, { url: string; ident?: string; identHint?: string; secret: string; hint: JSX.Element }> = {
  proxmox: { url: "https://pve.example.com:8006", ident: "Token ID", identHint: "monitor@pve!infrapulse", secret: "Token secret",
    hint: <>In Proxmox: Datacenter → Permissions → API Tokens → Add. Give the token (or its user, with Privilege Separation off) the
      <b> PVEAuditor</b> role on <span className="mono">/</span>. InfraPulse only reads.</> },
  vmware: { url: "https://vcenter.example.com", ident: "User name", identHint: "monitor@vsphere.local", secret: "Password",
    hint: <>A vCenter user with the <b>Read-only</b> role. Uses the vSphere Automation REST API (vSphere 6.7 and later).
      A standalone ESXi host without vCenter doesn't have this API.</> },
  kubernetes: { url: "https://k8s.example.com:6443", secret: "ServiceAccount token",
    hint: <>A read-only ServiceAccount that may get / list nodes, pods and deployments (and nodes in metrics.k8s.io, if installed).
      Click "Show setup" for the YAML.</> },
};
const K8S_YAML = `apiVersion: v1
kind: ServiceAccount
metadata: { name: infrapulse, namespace: kube-system }
---
apiVersion: rbac.authorization.k8s.io/v1
kind: ClusterRole
metadata: { name: infrapulse-read }
rules:
- { apiGroups: [""], resources: [nodes, pods], verbs: [get, list] }
- { apiGroups: [apps], resources: [deployments], verbs: [get, list] }
- { apiGroups: [metrics.k8s.io], resources: [nodes], verbs: [get, list] }
---
apiVersion: rbac.authorization.k8s.io/v1
kind: ClusterRoleBinding
metadata: { name: infrapulse-read }
roleRef: { apiGroup: rbac.authorization.k8s.io, kind: ClusterRole, name: infrapulse-read }
subjects: [{ kind: ServiceAccount, name: infrapulse, namespace: kube-system }]
---
apiVersion: v1
kind: Secret
type: kubernetes.io/service-account-token
metadata:
  name: infrapulse-token
  namespace: kube-system
  annotations: { kubernetes.io/service-account.name: infrapulse }
# Token: kubectl -n kube-system get secret infrapulse-token -o jsonpath='{.data.token}' | base64 -d`;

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

const Untested = () => <span className="badge badge-warning" title="Built from the official API docs and tested with sample answers only">{UNTESTED}</span>;

function SourceForm({ initial, d, onClose, onSaved }: { initial: VirtSource | null; d: Out; onClose: () => void; onSaved: (m: string, warn?: boolean) => void }) {
  const [f, setF] = useState({ name: initial?.name ?? "", kind: (initial?.kind ?? "proxmox") as Kind, url: initial?.url ?? "",
    ident: initial?.ident ?? "", secret: "", ca_cert: initial?.ca_cert ?? "", verify_tls: initial?.verify_tls ?? true,
    sync_secs: initial?.sync_secs ?? 300, enabled: initial?.enabled ?? true, alerts_enabled: initial?.alerts_enabled ?? true });
  const [err, setErr] = useState("");
  const [ok, setOk] = useState("");
  const [busy, setBusy] = useState(false);
  const [yaml, setYaml] = useState(false);
  const set = <K extends keyof typeof f>(k: K, v: (typeof f)[K]) => { setF((p) => ({ ...p, [k]: v })); setOk(""); };
  const h = HELP[f.kind];
  const body = () => ({ name: f.name, kind: f.kind, url: f.url, secret: f.secret, ca_cert: f.ca_cert, verify_tls: f.verify_tls,
    sync_secs: f.sync_secs, enabled: f.enabled, alerts_enabled: f.alerts_enabled,
    token_id: f.kind === "proxmox" ? f.ident : "", username: f.kind === "vmware" ? f.ident : "" });
  async function submit(e: FormEvent) {
    e.preventDefault(); setErr(""); setBusy(true);
    try {
      const r = initial ? await api<VirtSource>(`/virtualization/sources/${initial.id}`, { method: "PUT", body: body() })
        : await api<VirtSource>("/virtualization/sources", { method: "POST", body: body() });
      if (initial) onSaved(`'${f.name}' saved. It will be read again within a minute.`);
      else if (r.status === "down") onSaved(`'${f.name}' added, but the first read failed: ${r.last_error}`, true);
      else onSaved(`'${f.name}' added: ${r.counts.hosts} ${f.kind === "kubernetes" ? "nodes" : "hosts"}${f.kind === "kubernetes" ? "" : `, ${r.counts.vms} VMs`}.`);
    } catch (ex) { setErr(ex instanceof Error ? ex.message : "Could not save"); }
    finally { setBusy(false); }
  }
  async function test() {
    setErr(""); setOk(""); setBusy(true);
    try {
      const r = await api<{ version: string; hosts: number; vms: number; pods: number | null; warnings: string[] }>("/virtualization/test", { method: "POST", body: body() });
      setOk(`Connected${r.version ? ` (${r.version})` : ""}: ${r.hosts} ${f.kind === "kubernetes" ? `nodes, ${r.pods ?? "?"} pods` : `hosts, ${r.vms} VMs`}.`
        + (r.warnings.length ? ` Warnings: ${r.warnings.join("; ")}` : ""));
    } catch (ex) { setErr(ex instanceof Error ? ex.message : "Test failed"); }
    finally { setBusy(false); }
  }
  return (
    <Modal title={initial ? `Edit source: ${initial.name}` : "Add virtualization source"} onClose={onClose} width={680}>
      <form onSubmit={submit}>
        <div style={{ marginBottom: 10 }}><Untested /></div>
        <div className="grid-2">
          <div className="form-group"><label htmlFor="v-kind">Type</label>
            <select id="v-kind" value={f.kind} onChange={(e) => { set("kind", e.target.value as Kind); set("ident", ""); }}>
              {(Object.keys(d.kinds) as Kind[]).map((k) => <option key={k} value={k}>{d.kinds[k]}</option>)}</select></div>
          <div className="form-group"><label htmlFor="v-name">Name</label>
            <input id="v-name" type="text" required maxLength={120} value={f.name} onChange={(e) => set("name", e.target.value)} placeholder="Lab cluster" /></div>
        </div>
        <p className="field-hint" style={{ marginTop: 0 }}>{h.hint}{f.kind === "kubernetes" && <> <button type="button" className="btn btn-ghost btn-sm" onClick={() => setYaml(!yaml)}>{yaml ? "Hide" : "Show"} setup</button></>}</p>
        {yaml && f.kind === "kubernetes" && <pre className="mono" style={{ fontSize: 11, background: "var(--bg3)", padding: 10, borderRadius: 10, overflowX: "auto", maxHeight: 260 }}>{K8S_YAML}</pre>}
        <div className="form-group"><label htmlFor="v-url">{f.kind === "kubernetes" ? "API server URL" : "URL"}</label>
          <input id="v-url" type="url" required className="mono" value={f.url} onChange={(e) => set("url", e.target.value.trim())} placeholder={h.url} /></div>
        <div className="grid-2">
          {h.ident && <div className="form-group"><label htmlFor="v-ident">{h.ident}</label>
            <input id="v-ident" type="text" required className="mono" autoComplete="off" value={f.ident} onChange={(e) => set("ident", e.target.value.trim())} placeholder={h.identHint} /></div>}
          {f.kind !== "kubernetes" && <div className="form-group"><label htmlFor="v-secret">{h.secret}</label>
            <input id="v-secret" type="password" autoComplete="new-password" required={!initial} value={f.secret} onChange={(e) => set("secret", e.target.value)}
                   placeholder={initial ? `${initial.secret_mask ?? "••••"} (unchanged)` : ""} /></div>}
          <div className="form-group"><label htmlFor="v-int">Read every</label>
            <select id="v-int" value={f.sync_secs} onChange={(e) => set("sync_secs", Number(e.target.value))}>
              {d.intervals.map((s) => <option key={s} value={s}>{every(s)}</option>)}</select></div>
        </div>
        {f.kind === "kubernetes" && <div className="form-group"><label htmlFor="v-token">{h.secret}</label>
          <textarea id="v-token" rows={3} className="mono" autoComplete="off" required={!initial} value={f.secret} onChange={(e) => set("secret", e.target.value.trim())}
                    placeholder={initial ? `${initial.secret_mask ?? "••••"} (unchanged)` : "eyJhbGciOi…"} style={{ fontSize: 11 }} /></div>}
        <div className="form-group"><label htmlFor="v-ca">CA certificate (optional)</label>
          <textarea id="v-ca" rows={3} className="mono" value={f.ca_cert} onChange={(e) => set("ca_cert", e.target.value)} disabled={!f.verify_tls}
                    placeholder="-----BEGIN CERTIFICATE-----" style={{ fontSize: 11 }} />
          <div className="field-hint">PEM of the CA that signed the server's certificate, for self-signed or private CAs{f.kind === "kubernetes" ? " (certificate-authority-data in kubeconfig, base64-decoded)" : ""}.</div></div>
        <div style={{ display: "flex", gap: 18, flexWrap: "wrap", marginBottom: 8 }}>
          <label style={{ display: "flex", alignItems: "center", gap: 8, margin: 0 }}><span className="toggle"><input type="checkbox" checked={!f.verify_tls} onChange={(e) => set("verify_tls", !e.target.checked)} /><span className="toggle-slider" /></span>Skip certificate check</label>
          <label style={{ display: "flex", alignItems: "center", gap: 8, margin: 0 }}><span className="toggle"><input type="checkbox" checked={f.enabled} onChange={(e) => set("enabled", e.target.checked)} /><span className="toggle-slider" /></span>Read this source</label>
          <label style={{ display: "flex", alignItems: "center", gap: 8, margin: 0 }}><span className="toggle"><input type="checkbox" checked={f.alerts_enabled} onChange={(e) => set("alerts_enabled", e.target.checked)} /><span className="toggle-slider" /></span>Send alerts (incidents)</label>
        </div>
        {!f.verify_tls && <div className="flash warning">Certificate check is off: anyone on the network path could pose as this server and capture the credentials. Use it only on a trusted network, or add the CA certificate instead.</div>}
        {ok && <div className="flash success">{ok}</div>}
        {err && <div className="flash danger">{err}</div>}
        <div className="modal-footer">
          <button type="button" className="btn btn-ghost" style={{ marginRight: "auto" }} disabled={busy || !f.url || !f.secret} onClick={test}
                  title={!f.secret ? "Enter the secret to test" : ""}>Test connection</button>
          <button type="button" className="btn btn-ghost" onClick={onClose}>Cancel</button>
          <button type="submit" className="btn btn-primary" disabled={busy}>{busy ? "Reading…" : "Save"}</button>
        </div>
      </form>
    </Modal>
  );
}

/** Rendered by Vms.tsx. onChange: a source was added / read / removed, so reload the VM list. */
export default function VirtSources({ onChange }: { onChange: () => void }) {
  const [d, setD] = useState<Out | null>(null);
  const [missing, setMissing] = useState(false);
  const [flash, setFlash] = useState<{ kind: string; msg: string } | null>(null);
  const [edit, setEdit] = useState<VirtSource | "new" | null>(null);
  const [syncing, setSyncing] = useState<number | null>(null);

  const load = useCallback(() => api<Out>("/virtualization").then(setD).catch((e) => {
    if (e instanceof ApiError && (e.status === 404 || e.status === 403)) setMissing(true);
    else setFlash({ kind: "danger", msg: e.message });
  }), []);
  usePoll(load, 60000);
  if (missing) return null;

  async function syncNow(s: VirtSource) {
    setSyncing(s.id);
    try {
      const r = await api<VirtSource>(`/virtualization/sources/${s.id}/sync`, { method: "POST" });
      setFlash(r.last_error ? { kind: "warning", msg: `Read '${s.name}' with problems: ${r.last_error}` }
        : { kind: "success", msg: `Read '${s.name}' in ${((r.last_sync_ms ?? 0) / 1000).toFixed(1)} s.` });
      load(); onChange();
    } catch (e) { setFlash({ kind: "danger", msg: e instanceof Error ? e.message : "Sync failed" }); }
    finally { setSyncing(null); }
  }
  async function remove(s: VirtSource) {
    if (!confirm(`Remove '${s.name}' from InfraPulse? Nothing changes on the server.`)) return;
    try { await api(`/virtualization/sources/${s.id}`, { method: "DELETE" }); setFlash({ kind: "success", msg: `'${s.name}' removed.` }); load(); onChange(); }
    catch (e) { setFlash({ kind: "danger", msg: e instanceof Error ? e.message : "Could not remove" }); }
  }

  return (
    <>
      {flash && <div className="flash-messages"><div className={`flash ${flash.kind}`}>{flash.msg}</div></div>}

      {d && d.hosts.length > 0 && (
        <div className="panel" style={{ marginTop: 14 }}>
          <div className="panel-head"><div><div className="panel-title">Hypervisor hosts</div><div className="panel-sub">Proxmox nodes and ESXi hosts</div></div></div>
          <div className="table-wrap"><table>
            <thead><tr><th>Host</th><th>Status</th><th>CPU</th><th>Memory</th><th className="hide-mobile">Uptime</th><th className="hide-mobile">Source</th></tr></thead>
            <tbody>{d.hosts.map((h) => (
              <tr key={`${h.source_id}|${h.name}`}>
                <td><b>{h.name}</b></td>
                <td><span className={`badge ${h.status === "online" ? "badge-online" : "badge-offline"}`}>{h.status}</span></td>
                <td>{h.cpu_percent != null ? `${h.cpu_percent}%` : "—"}{h.cpus ? <span className="text-muted" style={{ fontSize: 11 }}> of {h.cpus} CPUs</span> : null}</td>
                <td>{h.mem_total_gb != null ? `${gb(h.mem_used_gb)} / ${gb(h.mem_total_gb)}` : "—"}</td>
                <td className="hide-mobile">{h.uptime_s ? fmtDuration(h.uptime_s) : "—"}</td>
                <td className="hide-mobile text-muted" style={{ fontSize: 12 }}>{h.source}</td>
              </tr>))}</tbody>
          </table></div>
        </div>
      )}

      {d?.clusters.map((c) => {
        const notReady = c.nodes.filter((n) => !n.ready);
        return (
          <div className="panel" style={{ marginTop: 14 }} key={c.source_id}>
            <div className="panel-head" style={{ flexWrap: "wrap", gap: 10 }}>
              <div><div className="panel-title">Kubernetes · {c.name}</div>
                <div className="panel-sub">{c.version || "version unknown"} · {c.nodes.length} nodes{notReady.length ? `, ${notReady.length} not ready` : ""}
                  {c.pods ? ` · ${c.pods.total} pods, ${c.pods.unhealthy} unhealthy` : ""} · {c.deployments_total} deployments
                  {c.last_ok_at ? ` · read ${fmtAgo(c.last_ok_at)}` : ""}</div></div>
              {c.status === "down" && <span className="badge badge-offline">last read failed: showing older data</span>}
            </div>
            {c.nodes.length > 0 && <div className="table-wrap"><table>
              <thead><tr><th>Node</th><th>Ready</th><th>CPU</th><th>Memory</th><th className="hide-mobile">Roles</th><th className="hide-mobile">Kubelet</th></tr></thead>
              <tbody>{c.nodes.map((n) => (
                <tr key={n.name}>
                  <td><b>{n.name}</b>{n.unschedulable && <div className="text-muted" style={{ fontSize: 11 }}>cordoned</div>}</td>
                  <td><span className={`badge ${n.ready ? "badge-online" : "badge-offline"}`}>{n.ready ? "Ready" : "NotReady"}</span>
                    {!n.ready && n.ready_reason && <div className="text-muted" style={{ fontSize: 11 }}>{n.ready_reason}</div>}</td>
                  <td>{n.cpu_usage != null ? `${n.cpu_usage} / ` : ""}{n.cpu_allocatable ?? "—"} cores</td>
                  <td>{n.mem_usage_gb != null ? `${gb(n.mem_usage_gb)} / ` : ""}{gb(n.mem_allocatable_gb)}</td>
                  <td className="hide-mobile" style={{ fontSize: 12 }}>{n.roles.join(", ")}</td>
                  <td className="hide-mobile mono" style={{ fontSize: 12 }}>{n.kubelet || "—"}</td>
                </tr>))}</tbody>
            </table></div>}
            {!c.metrics && c.nodes.length > 0 && <p className="field-hint">Usage needs metrics-server in the cluster; allocatable capacity is shown.</p>}
            <div className="graph-section-title" style={{ marginTop: 14 }}>Deployments below desired replicas ({c.deployments_degraded.length})</div>
            {c.deployments_degraded.length === 0 ? <div className="text-muted" style={{ fontSize: 13 }}>All deployments have their desired replicas.</div> : (
              <div className="table-wrap"><table>
                <thead><tr><th>Deployment</th><th>Namespace</th><th>Available</th><th className="hide-mobile">Ready</th><th className="hide-mobile">Up to date</th></tr></thead>
                <tbody>{c.deployments_degraded.map((x) => (
                  <tr key={`${x.namespace}/${x.name}`}><td><b>{x.name}</b></td><td className="mono" style={{ fontSize: 12 }}>{x.namespace}</td>
                    <td><span className="badge badge-warning">{x.available} / {x.desired}</span></td><td className="hide-mobile">{x.ready}</td><td className="hide-mobile">{x.updated}</td></tr>))}</tbody>
              </table></div>)}
            <div className="graph-section-title" style={{ marginTop: 14 }}>Unhealthy pods ({c.pods?.unhealthy ?? c.unhealthy_pods.length})</div>
            {c.unhealthy_pods.length === 0 ? <div className="text-muted" style={{ fontSize: 13 }}>{c.pods ? "No unhealthy pods." : "Pods couldn't be read."}</div> : (
              <div className="table-wrap"><table>
                <thead><tr><th>Pod</th><th>Namespace</th><th>Problem</th><th>Restarts</th><th className="hide-mobile">Node</th></tr></thead>
                <tbody>{c.unhealthy_pods.map((p) => (
                  <tr key={`${p.namespace}/${p.name}`}><td className="mono" style={{ fontSize: 12 }}>{p.name}</td><td className="mono" style={{ fontSize: 12 }}>{p.namespace}</td>
                    <td><span className={`badge ${p.phase === "Pending" ? "badge-warning" : "badge-offline"}`}>{p.reason}</span></td>
                    <td>{p.restarts}</td><td className="hide-mobile text-muted" style={{ fontSize: 12 }}>{p.node || "—"}</td></tr>))}</tbody>
              </table></div>)}
          </div>
        );
      })}

      {d && (d.can_manage || d.sources.length > 0) && (
        <div className="panel" style={{ marginTop: 14 }}>
          <div className="panel-head">
            <div><div className="panel-title">Sources</div><div className="panel-sub">Proxmox VE, VMware vCenter and Kubernetes APIs, read-only</div></div>
            {d.can_manage && <button className="btn btn-primary btn-sm" onClick={() => setEdit("new")}>+ Add source</button>}
          </div>
          {d.sources.length === 0 ? <div className="text-muted" style={{ fontSize: 13 }}>No sources yet. Add a Proxmox VE cluster, a vCenter or a Kubernetes cluster to list its VMs, hosts and workloads here.</div> : (
            <div className="table-wrap"><table>
              <thead><tr><th>Source</th><th className="hide-mobile">Type</th><th>Found</th><th>Last read</th><th>Status</th>{d.can_manage && <th />}</tr></thead>
              <tbody>{d.sources.map((s) => {
                const [cls, label] = STATUS_BADGE[s.status];
                return (
                  <tr key={s.id}>
                    <td><b>{s.name}</b><div className="text-muted mono" style={{ fontSize: 11 }}>{s.url}{s.ident ? ` · ${s.ident}` : ""}</div>
                      {s.untested && <div style={{ marginTop: 4 }}><Untested /></div>}</td>
                    <td className="hide-mobile" style={{ fontSize: 12 }}>{s.kind_label}{s.version && <div className="text-muted">{s.version}</div>}
                      {!s.verify_tls && <div style={{ color: "var(--orange)", fontSize: 11 }}>certificate not checked</div>}</td>
                    <td style={{ fontSize: 12 }}>{s.kind === "kubernetes" ? `${s.counts.hosts} nodes${s.counts.pods != null ? `, ${s.counts.pods} pods` : ""}` : `${s.counts.hosts} hosts, ${s.counts.vms} VMs`}</td>
                    <td className="text-muted">{s.last_sync_at ? fmtAgo(s.last_sync_at) : "not yet"}<div style={{ fontSize: 11 }}>every {every(s.sync_secs)}</div></td>
                    <td>{!s.enabled ? <span className="badge badge-info">paused</span> : <span className={`badge ${cls}`}>{label}</span>}
                      {(s.config_error || s.last_error) && <div style={{ fontSize: 11, color: "var(--text-muted)", maxWidth: 360 }}>{s.config_error || s.last_error}</div>}
                      {!s.alerts_enabled && <div style={{ fontSize: 11, color: "var(--text-muted)" }}>alerts off</div>}</td>
                    {d.can_manage && <td style={{ whiteSpace: "nowrap", textAlign: "right" }}>
                      <button className="btn btn-ghost btn-sm" disabled={syncing === s.id || !s.enabled} onClick={() => syncNow(s)}>{syncing === s.id ? "Reading…" : "Sync now"}</button>{" "}
                      <button className="btn btn-ghost btn-sm" onClick={() => setEdit(s)}>Edit</button>{" "}
                      <button className="btn btn-danger btn-sm" onClick={() => remove(s)}>Remove</button></td>}
                  </tr>);
              })}</tbody>
            </table></div>)}
        </div>
      )}

      {edit && d && <SourceForm initial={edit === "new" ? null : edit} d={d} onClose={() => setEdit(null)}
        onSaved={(m, warn) => { setEdit(null); setFlash({ kind: warn ? "warning" : "success", msg: m }); load(); onChange(); }} />}
    </>
  );
}
