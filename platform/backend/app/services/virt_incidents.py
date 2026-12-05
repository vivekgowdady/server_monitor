"""
Incident engine collector for Virtualization sources (reads virt_sources with plain SQL).

  virt_source_down     the hypervisor / Kubernetes API can't be read (connection, TLS or sign-in failed)
  virt_host_down       a Proxmox node offline, or an ESXi host not connected in vCenter
  k8s_node_not_ready   a Kubernetes node whose Ready condition isn't True
  k8s_deploy_degraded  a Deployment with fewer available replicas than desired
                       (how long it must last = the rule's "for minutes")

Host / node / deployment conditions are "unknown" (left as they are) while the
source is down or its data is stale, so a broken API never looks like a recovery.
"""
from datetime import timedelta

from app.models.virtualization import KIND_LABELS
from app.services.incident_engine import Condition, _aware, utcnow
from app.services.metrics import as_json

RULES = ("virt_source_down", "virt_host_down", "k8s_node_not_ready", "k8s_deploy_degraded")


def collect_virtualization(cur, rules, open_keys):
    if not any(r in rules for r in RULES):
        return
    cur.execute("""SELECT id, name, kind, url, enabled, alerts_enabled, sync_secs, status, last_error,
                          last_sync_at, last_ok_at, snapshot FROM virt_sources""")
    now = utcnow()
    for s in cur.fetchall():
        if not s["enabled"]:
            continue
        base = dict(source="virtualization", muted=not s["alerts_enabled"])
        kind = KIND_LABELS.get(s["kind"], s["kind"])
        label = f"{kind} {s['name']}"
        every = timedelta(seconds=3 * (s["sync_secs"] or 300) + 120)
        last = _aware(s["last_sync_at"])
        never_tried = last is None or s["status"] == "unknown"
        if "virt_source_down" in rules:
            yield Condition(key=f"virt:{s['id']}:down", rule="virt_source_down", title=f"Can't read {label}",
                            detail=f"{label} ({s['url']}): {s['last_error'] or 'no answer'}",
                            active=None if never_tried or now - last > every else s["status"] == "down", **base)
        ok_at = _aware(s["last_ok_at"])
        known = s["status"] in ("ok", "partial") and ok_at is not None and now - ok_at <= every
        snap = as_json(s["snapshot"]) or {}
        if s["kind"] in ("proxmox", "vmware") and "virt_host_down" in rules:
            for h in snap.get("hosts") or []:
                nm = h.get("name") or h.get("id") or "?"
                yield Condition(key=f"virt:{s['id']}:host:{nm}", rule="virt_host_down",
                                title=f"Hypervisor host offline: {nm} ({s['name']})",
                                detail=f"{nm} in {label} is {h.get('status') or 'unknown'}.",
                                active=(h.get("status") != "online") if known else None, **base)
        if s["kind"] != "kubernetes":
            continue
        if "k8s_node_not_ready" in rules:
            for n in snap.get("nodes") or []:
                nm = n.get("name") or "?"
                yield Condition(key=f"virt:{s['id']}:node:{nm}", rule="k8s_node_not_ready",
                                title=f"Kubernetes node NotReady: {nm} ({s['name']})",
                                detail=f"Node {nm} in cluster {s['name']}: {n.get('ready_reason') or 'not ready'}.",
                                active=(not n.get("ready")) if known else None, **base)
        if "k8s_deploy_degraded" in rules:
            for d in snap.get("deployments") or []:
                ref = f"{d.get('namespace')}/{d.get('name')}"
                desired, avail = int(d.get("desired") or 0), int(d.get("available") or 0)
                yield Condition(key=f"virt:{s['id']}:deploy:{ref}"[:300], rule="k8s_deploy_degraded",
                                title=f"Deployment below desired replicas: {ref} ({s['name']})",
                                detail=f"{ref} in cluster {s['name']}: {avail} of {desired} replicas available.",
                                value=float(desired - avail), active=(avail < desired) if known else None, **base)
