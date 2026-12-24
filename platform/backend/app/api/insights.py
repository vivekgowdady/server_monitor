"""
Network topology and fleet analytics.

  GET /api/topology              sites with their servers, DVRs, network devices, VPN tunnels and cloud regions,
                                 a graph of how they connect (subnets, public IPs, databases, LLDP links between
                                 devices) and every server's network facts
  GET /api/topology/traffic      per-server connection map from the agents (net_flows): inbound / outbound peers
                                 with public / private / fleet-server labels, ports, programs and bytes;
                                 without ?server= the fleet view (which servers talk to each other and to the internet)
  GET /api/analytics?days=7|30   per-server averages / peaks / uptime, fleet daily trend, incident statistics
"""
import ipaddress
import re
import time
from collections import Counter
from datetime import datetime, timedelta, timezone

from fastapi import APIRouter, Depends, HTTPException, Query
from psycopg2 import sql
from sqlalchemy import select, text
from sqlalchemy.orm import Session

from app.api.servers import allowed_tables, raw_cursor, servers_user
from app.core import access
from app.core.access import require_page
from app.core.db import get_db
from app.models.check import EndpointCheck
from app.models.cloud import CloudAccount, CloudResource
from app.models.dbhealth import DbTarget
from app.models.incident import RULE_LABELS, Incident
from app.models.network import SnmpDevice
from app.models.user import User
from app.services import inventory as inv_svc
from app.services import metrics as m
from app.services import snmpmon

router = APIRouter(tags=["insights"])

_CHECK_STATE = {"up": "up", "down": "down", "warning": "warning", "pending": "unknown", "paused": "unknown"}


def _aware(v):
    return v if v is None or v.tzinfo else v.replace(tzinfo=timezone.utc)


# Virtual adapters every machine has (container bridges, hypervisor switches): they'd falsely join unrelated servers.
_VIRTUAL_NIC = re.compile(r"^(docker|br-|veth|virbr|cni|flannel|cali|vethernet|vmware|virtualbox|vboxnet|hyper-v|npcap|lo\b)", re.I)


def _server_nets(nics) -> list[dict]:
    """[{iface, ip, net, private, speed}] for the real IPv4 addresses of one server's interfaces."""
    out = []
    for n in nics or []:
        if not isinstance(n, dict) or n.get("up") is False or _VIRTUAL_NIC.match(str(n.get("name") or "")):
            continue
        cidrs = [c for c in (n.get("ipv4_cidr") or []) if isinstance(c, str)]
        for ip in n.get("ipv4") or []:
            try:
                addr = ipaddress.ip_address(ip)
            except ValueError:
                continue
            if addr.is_loopback or addr.is_link_local:
                continue
            cidr = next((c for c in cidrs if c.split("/")[0] == ip), None)
            try:                                   # older agents send no netmask: assume a /24 LAN
                net = ipaddress.ip_network(cidr or f"{ip}/24", strict=False)
                if net.prefixlen < 16:
                    net = ipaddress.ip_network(f"{ip}/16", strict=False)
            except ValueError:
                continue
            out.append({"iface": n.get("name"), "ip": ip, "net": str(net), "private": addr.is_private,
                        "speed_mbps": n.get("speed_mbps")})
    return out


def _iso(v) -> str | None:
    return v.isoformat() if isinstance(v, datetime) else (v if isinstance(v, str) else None)


def _clean(d: dict) -> dict:
    """Drop missing readings, so the map shows only what was measured."""
    return {k: v for k, v in d.items() if v is not None}


def server_metrics(rows: list[dict]) -> dict:
    """CPU, RAM, fullest disk, network in / out (kB/s, from the two newest rows) and uptime of one server."""
    s = m.live_snapshot(rows)
    if not s:
        return {}
    return _clean({"cpu": s["cpu_percent"], "ram": s["ram_percent"], "disk": m.fullest_disk_pct(rows[0].get("disk_partitions")),
                   "rx_kbs": s["net_recv_kbs"], "tx_kbs": s["net_sent_kbs"], "uptime_secs": s["uptime_seconds"], "at": s["ts"]})


def check_metrics(c: EndpointCheck) -> dict:
    """Round-trip time and packet loss of a device's last ping / port check."""
    return _clean({"latency_ms": round(c.last_latency_ms, 1) if c.last_latency_ms is not None else None,
                   "loss_pct": c.packet_loss, "at": _iso(c.last_checked_at)})


def snmp_metrics(d: SnmpDevice) -> dict:
    """CPU, uptime, total traffic (kB/s), busiest port and ports up / total from an SNMP device's last poll."""
    snap = d.snapshot if isinstance(d.snapshot, dict) else {}
    if not snap:
        return {}
    ifs = [i for i in snap.get("interfaces") or [] if isinstance(i, dict)]
    rx = [i["in_bps"] for i in ifs if isinstance(i.get("in_bps"), (int, float))]
    tx = [i["out_bps"] for i in ifs if isinstance(i.get("out_bps"), (int, float))]
    util = [i["util_pct"] for i in ifs if isinstance(i.get("util_pct"), (int, float))]
    return _clean({"cpu": snap.get("cpu_pct"), "uptime_secs": snap.get("uptime_secs"),
                   "rx_kbs": round(sum(rx) / 8 / 1024, 1) if rx else None, "tx_kbs": round(sum(tx) / 8 / 1024, 1) if tx else None,
                   "util_pct": max(util) if util else None,
                   "ports_up": sum(1 for i in ifs if i.get("oper") == "up") if ifs else None, "ports": len(ifs) or None,
                   "at": snap.get("polled_at")})


def db_metrics(t: DbTarget) -> dict:
    """Connections in use / allowed, transactions per second and cache hit ratio from a database's last check."""
    snap = t.snapshot if isinstance(t.snapshot, dict) else {}
    if not snap:
        return {}
    c = snap.get("connections") if isinstance(snap.get("connections"), dict) else {}
    return _clean({"connections": c.get("total"), "max_connections": c.get("max"), "tps": snap.get("rate"),
                   "cache_hit": snap.get("cache_hit"), "at": snap.get("checked_at")})


# Only what the map reads from a server's metrics table: SELECT * also pulled services_info, top_processes and
# the other large JSON columns (~25 kB a row), which made each server's query about 5x slower.
FACT_COLUMNS = ("ts", "cpu_percent", "ram_percent", "disk_partitions", "net_bytes_recv", "net_bytes_sent",
                "uptime_seconds", "system_info", "pm2_processes")
FACTS_TTL = 10.0      # seconds; the page refreshes on every incident event and every 30 s, from every open tab
COLUMNS_TTL = 600.0   # metrics tables only gain columns when the agent is upgraded
_facts_cache: dict[str, tuple[float, dict]] = {}
_columns_cache: dict[str, tuple[float, frozenset]] = {}


def _columns(cur, table: str) -> frozenset:
    """Column names of one metrics table (older tables lack some), cached."""
    hit = _columns_cache.get(table)
    if hit and time.monotonic() - hit[0] < COLUMNS_TTL:
        return hit[1]
    cur.execute("SELECT column_name FROM information_schema.columns WHERE table_name = %s", (table,))
    cols = frozenset(r["column_name"] for r in cur.fetchall())
    _columns_cache[table] = (time.monotonic(), cols)
    return cols


def _server_facts(cur, table: str) -> dict:
    """Latest interfaces, apps, listening ports and metrics of one server (best effort), cached for FACTS_TTL."""
    hit = _facts_cache.get(table)
    if hit and time.monotonic() - hit[0] < FACTS_TTL:
        return hit[1]
    facts = _read_server_facts(cur, table)
    _facts_cache[table] = (time.monotonic(), facts)
    return facts


def _read_server_facts(cur, table: str) -> dict:
    facts: dict = {"nets": [], "pm2": 0, "containers": 0, "ports": [], "os": None, "metrics": {}}
    cur.execute("SAVEPOINT topo")
    try:
        have = _columns(cur, table)
        cols = [c for c in FACT_COLUMNS if c in have]
        if "ts" not in have:
            raise LookupError(table)
        cur.execute(sql.SQL("SELECT {} FROM {} ORDER BY ts DESC LIMIT 2").format(
            sql.SQL(", ").join(map(sql.Identifier, cols)), sql.Identifier(table)))
        rows = cur.fetchall()
        r = rows[0] if rows else {}
        facts["metrics"] = server_metrics(rows)
        si = m.as_json(r.get("system_info"))
        si = si if isinstance(si, dict) else {}
        facts["nets"] = _server_nets(si.get("net_interfaces"))
        facts["os"] = si.get("os_name")
        facts["pm2"] = len(m.parse_pm2(r.get("pm2_processes")))
        if "docker_info" in have:
            cur.execute(sql.SQL("""SELECT docker_info FROM {} WHERE docker_info IS NOT NULL
                                   AND ts > NOW() - INTERVAL '1 hour' ORDER BY ts DESC LIMIT 1""").format(sql.Identifier(table)))
            d = cur.fetchone()
            dk = m.as_json(d["docker_info"]) if d else None
            facts["containers"] = len([c for c in (dk or {}).get("containers") or [] if isinstance(c, dict)]) if isinstance(dk, dict) else 0
        invd, _ = inv_svc.latest(cur, table)
        if invd:
            facts["ports"] = [{"port": p.get("port"), "process": p.get("process"), "risky": p.get("risky")}
                              for p in inv_svc.exposed(invd.get("security") or {})][:40]
        cur.execute("RELEASE SAVEPOINT topo")
    except Exception:
        cur.execute("ROLLBACK TO SAVEPOINT topo")
    return facts


@router.get("/topology", dependencies=[Depends(require_page("network"))])
def topology(db: Session = Depends(get_db), user: User = Depends(servers_user)):
    """Sites (cards) plus a graph: monitoring hub → sites → servers → their subnets / public IP, with databases,
    network devices, DVRs and cloud resources attached where they belong; and every server's network facts."""
    sites: dict[str, dict] = {}
    nodes: dict[str, dict] = {}
    edges: list[dict] = []

    def site(name: str, kind: str = "site") -> dict:
        name = (name or "").strip() or "Unassigned"
        return sites.setdefault(name, {"name": name, "kind": kind, "nodes": [], "links": []})

    def node(nid: str, **kw) -> str:
        if nid not in nodes:
            nodes[nid] = {"id": nid, "status": "unknown", "detail": "", "link": None, "metrics": {}, **kw}
        return nid

    def edge(a: str, b: str, kind: str, status: str | None = None, label: str = "", metrics: dict | None = None):
        edges.append({"source": a, "target": b, "kind": kind, "status": status, "label": label, "metrics": metrics or {}})

    hub = node("hub", type="hub", name="InfraPulse monitoring server", status="up", detail="Checks run from here")

    def site_node(name: str, kind: str = "site") -> str:
        s = site(name, kind)
        return node(f"site:{s['name']}", type="cloud-region" if kind == "cloud" else "site", name=s["name"])

    allowed = allowed_tables(db, user)
    pg = db.bind.dialect.name == "postgresql"
    cur = raw_cursor(db) if pg else None
    servers: list[dict] = []
    by_ip: dict[str, str] = {}                     # server IP / host name → server node id
    net_nodes: dict[str, str] = {}
    for r in db.execute(text("SELECT * FROM machine_registry")).mappings():
        t = r["table_name"]
        if allowed is not None and t not in allowed:
            continue
        st = m.status_of(r)
        status = "up" if st == "online" else "down"
        site(r["location"])["nodes"].append({"type": "server", "name": r["system_name"], "status": status,
                                             "detail": st, "link": f"/servers/{t}"})
        sid = node(f"srv:{t}", type="server", name=r["system_name"], status=status, detail=st, link=f"/servers/{t}")
        edge(site_node(r["location"]), sid, "site")
        facts = _server_facts(cur, t) if cur is not None and m.TABLE_RE.match(t or "") else {"nets": [], "pm2": 0, "containers": 0, "ports": [], "os": None, "metrics": {}}
        nodes[sid]["metrics"] = facts["metrics"]
        public_ip = r.get("public_ip")
        if str(public_ip or "").strip().lower() in ("", "unknown", "none"):
            public_ip = None                            # the agent couldn't look it up: not a shared address
        for k in (r.get("hostname"), r.get("system_name"), public_ip, *[x["ip"] for x in facts["nets"]]):
            if k:
                by_ip.setdefault(str(k).lower(), sid)
        for x in facts["nets"]:
            if not x["private"]:
                continue
            nid = net_nodes.get(x["net"]) or node(f"net:{x['net']}", type="subnet", name=x["net"], detail="Private network")
            net_nodes[x["net"]] = nid
            edge(sid, nid, "lan", label=f"{x['iface']} · {x['ip']}")
        if public_ip:
            pid = node(f"pub:{public_ip}", type="public-ip", name=public_ip, detail="Public IP (internet egress)")
            edge(sid, pid, "wan")
        servers.append({"id": sid, "table_name": t, "name": r["system_name"], "site": (r["location"] or "").strip() or "Unassigned",
                        "status": status, "detail": st, "hostname": r.get("hostname"), "public_ip": public_ip,
                        "os": facts["os"] or r.get("os_type"), "nets": facts["nets"], "ports": facts["ports"],
                        "pm2": facts["pm2"], "containers": facts["containers"], "databases": [], "devices": []})
    srv_by_id = {x["id"]: x for x in servers}

    def in_subnet(ip: str) -> str | None:
        try:
            a = ipaddress.ip_address(ip)
        except ValueError:
            return None
        for net, nid in net_nodes.items():
            if a in ipaddress.ip_network(net):
                return nid
        return None

    if user.is_admin or user.can_view_dvr:
        hids = None
        if not user.is_admin:
            hids = {x[0] for x in db.execute(text("SELECT hospital_id FROM user_hospital_access WHERE user_id = :u"), {"u": user.id})}
        try:
            with db.begin_nested():
                rows = db.execute(text("""SELECT d.id, d.name, d.ip, d.status, h.id AS hid, h.name AS hosp, l.name AS loc
                                          FROM dvr_devices d JOIN dvr_locations l ON l.id = d.location_id
                                          JOIN dvr_hospitals h ON h.id = l.hospital_id""")).mappings().all()
        except Exception:
            rows = []
        for d in rows:
            if hids is not None and d["hid"] not in hids:
                continue
            st = {"online": "up", "offline": "down"}.get(d["status"], "unknown")
            site(d["hosp"])["nodes"].append({"type": "dvr", "name": d["name"], "detail": f"{d['loc']} · {d['ip']}", "status": st,
                                             "link": f"/dvr/{d['hid']}"})
            nid = node(f"dvr:{d['id']}", type="dvr", name=d["name"], status=st, detail=f"{d['loc']} · {d['ip']}", link=f"/dvr/{d['hid']}")
            edge(in_subnet(str(d["ip"] or "")) or site_node(d["hosp"]), nid, "device")
    dev_keys: dict[str, str] = {}                 # device target / name → node id, for LLDP links
    for c in db.scalars(select(EndpointCheck).where(EndpointCheck.category.in_(("device", "vpn")))):
        s = site(c.group_name)
        st = _CHECK_STATE.get(c.status, "unknown")
        if c.category == "vpn":
            s["links"].append({"name": c.name, "status": st, "detail": c.last_message, "target": c.target})
        else:
            s["nodes"].append({"type": c.device_type or "device", "name": c.name, "status": st,
                               "detail": f"{c.target} · {c.last_message}".strip(" ·"), "link": "/network/devices"})
            nid = node(f"dev:{c.id}", type=c.device_type or "device", name=c.name, status=st,
                       detail=f"{c.target} · {c.last_message}".strip(" ·"), link="/network/devices", metrics=check_metrics(c))
            host = (c.target or "").split(":")[0]
            dev_keys.setdefault(host.lower(), nid)
            dev_keys.setdefault(c.name.lower(), nid)
            sub = in_subnet(host)
            edge(sub or site_node(c.group_name), nid, "device", metrics=nodes[nid]["metrics"])
            for srv in servers:
                if sub and any(x["net"] == nodes[sub]["name"] for x in srv["nets"]):
                    srv["devices"].append(c.name)
    accounts = {a.id: a.name for a in db.scalars(select(CloudAccount))}
    rds_by_endpoint: dict[str, str] = {}
    for r in db.scalars(select(CloudResource).where(CloudResource.kind.in_(("ec2", "rds")))):
        st = {"ok": "up", "impaired": "down", "stopped": "warning"}.get(r.health, "unknown")
        region = f"AWS · {accounts.get(r.account_id, '')} · {r.region}"
        site(region, "cloud")["nodes"].append({"type": r.kind, "name": r.name, "status": st, "detail": r.type, "link": "/cloud"})
        nid = node(f"{r.kind}:{r.id}", type=r.kind, name=r.name, status=st, detail=r.type, link="/cloud")
        edge(site_node(region, "cloud"), nid, "cloud")
        ep = ((r.details or {}).get("endpoint") or "").lower()
        if ep:
            rds_by_endpoint[ep] = nid
        for ip in ((r.details or {}).get("private_ip"), (r.details or {}).get("public_ip")):
            if ip:
                by_ip.setdefault(str(ip).lower(), nid)
    if user.is_admin or "dbmon" in access.pages_of(user):
        for t in db.scalars(select(DbTarget)):
            st = {"ok": "up", "down": "down", "paused": "warning"}.get(t.status, "unknown")
            nid = node(f"db:{t.id}", type="database", name=t.name, status=st, detail=f"{t.engine} · {t.host}:{t.port}",
                       link="/databases/health", engine=t.engine, metrics=db_metrics(t))
            host = (t.host or "").lower().rstrip(".")
            owner = (f"srv:{t.server_table}" if t.server_table and f"srv:{t.server_table}" in nodes else None) \
                or rds_by_endpoint.get(host) or by_ip.get(host) or in_subnet(host)
            if owner is None:
                owner = site_node(t.group_name or "Databases outside the fleet")
                sites[nodes[owner]["name"]]["nodes"].append({"type": "database", "name": t.name, "status": st,
                                                             "detail": nodes[nid]["detail"], "link": "/databases/health"})
            edge(owner, nid, "database")
            if owner in srv_by_id:
                srv_by_id[owner]["databases"].append(t.name)

    # LLDP: device-to-device links from SNMP devices' neighbour tables (an SNMP device not on the map yet joins it)
    snmp_devs = list(db.scalars(select(SnmpDevice).where(SnmpDevice.enabled.is_(True))))
    links = snmpmon.lldp_links(snmp_devs, {**by_ip, **dev_keys}) if any(d.lldp_neighbors for d in snmp_devs) else []
    snmp_by_id = {f"snmp:{d.id}": d for d in snmp_devs}

    def lldp_end(key: str) -> str:
        d = snmp_by_id.get(key)
        if d is None:
            return key
        own = dev_keys.get(d.host.lower()) or by_ip.get(d.host.lower())
        if own:
            return own
        if key not in nodes:
            st = {"ok": "up", "down": "down"}.get(d.status, "unknown")
            node(key, type=d.device_type or "device", name=d.name, status=st, detail=f"{d.host} · SNMP", link="/network/snmp",
                 metrics=snmp_metrics(d))
            sub = in_subnet(d.host)
            if sub is None:
                site(d.group_name)["nodes"].append({"type": d.device_type or "device", "name": d.name, "status": st,
                                                    "detail": f"{d.host} · SNMP", "link": "/network/snmp"})
            edge(sub or site_node(d.group_name), key, "device")
        return key
    for d in snmp_devs:
        own = dev_keys.get(d.host.lower())
        if own:                                    # ping keeps latency / loss; SNMP adds CPU, traffic, ports
            nodes[own]["metrics"] = {**snmp_metrics(d), **nodes[own]["metrics"]}
    for lk in links:
        a, b = lldp_end(lk["a"]), lldp_end(lk["b"])
        if a != b:
            edge(a, b, "lldp", label=f"LLDP · {lk['a_port']} ↔ {lk['b_port']}".rstrip(" ↔"))

    out = []
    for s in sites.values():
        states = Counter(n["status"] for n in s["nodes"])
        link_states = Counter(lk["status"] for lk in s["links"])
        if s["links"]:
            uplink = "down" if link_states["down"] == len(s["links"]) else "warning" if link_states["down"] or link_states["warning"] else "up"
        else:
            uplink = "none"
        health = "down" if s["nodes"] and states["down"] == len(s["nodes"]) else \
            "warning" if states["down"] or states["warning"] or uplink in ("down", "warning") else "up" if s["nodes"] else "unknown"
        out.append({**s, "uplink": uplink, "health": health, "counts": dict(states)})
        sid = f"site:{s['name']}"
        if sid in nodes:
            nodes[sid].update(status=health, detail=f"{len(s['nodes'])} monitored · uplink {uplink}")
            edge(hub, sid, "uplink", status=None if uplink == "none" else uplink,
                 label=", ".join(f"VPN {lk['name']}" for lk in s["links"]))
    out.sort(key=lambda s: (s["kind"] == "cloud", {"down": 0, "warning": 1, "up": 2, "unknown": 3}[s["health"]], s["name"].lower()))
    servers.sort(key=lambda x: (x["site"].lower(), x["name"].lower()))
    return {"sites": out, "graph": {"nodes": list(nodes.values()), "edges": edges}, "servers": servers}


# ── traffic (agent connection lists) ─────────────────────────────────────────

FLOWS_FRESH_MIN = 15
WELL_KNOWN = {20: "FTP data", 21: "FTP", 22: "SSH", 23: "Telnet", 25: "SMTP", 53: "DNS", 80: "HTTP", 110: "POP3",
              123: "NTP", 143: "IMAP", 389: "LDAP", 443: "HTTPS", 445: "SMB", 465: "SMTPS", 587: "SMTP", 636: "LDAPS",
              993: "IMAPS", 995: "POP3S", 1433: "SQL Server", 1521: "Oracle", 2049: "NFS", 3306: "MySQL",
              3389: "RDP", 5000: "App", 5432: "PostgreSQL", 5671: "AMQPS", 5672: "AMQP", 5900: "VNC", 6379: "Redis",
              6443: "Kubernetes", 8000: "HTTP alt", 8080: "HTTP alt", 8443: "HTTPS alt", 9000: "App", 9090: "Prometheus",
              9200: "Elasticsearch", 11211: "Memcached", 27017: "MongoDB", 554: "RTSP", 37777: "DVR", 8554: "RTSP"}


def _latest_flows(cur, table: str) -> dict | None:
    cur.execute("SAVEPOINT flows")
    try:
        if "net_flows" not in _columns(cur, table):
            cur.execute("RELEASE SAVEPOINT flows")
            return None
        cur.execute(sql.SQL("""SELECT ts, net_flows FROM {} WHERE net_flows IS NOT NULL
                               AND ts > NOW() - make_interval(mins => %s) ORDER BY ts DESC LIMIT 1""").format(sql.Identifier(table)),
                    (FLOWS_FRESH_MIN,))
        r = cur.fetchone()
        cur.execute("RELEASE SAVEPOINT flows")
    except Exception:
        cur.execute("ROLLBACK TO SAVEPOINT flows")
        return None
    f = m.as_json(r["net_flows"]) if r else None
    return f if isinstance(f, dict) else None


def peer_view(flows: dict, ip_index: dict[str, list[dict]], self_table: str) -> dict:
    """Agent net_flows → peers labelled for the map: which fleet server an address is (if any), service names, rates."""
    secs = flows.get("interval_s") or 60
    peers = []
    for p in flows.get("peers") or []:
        if not isinstance(p, dict) or not p.get("ip"):
            continue
        hits = [x for x in ip_index.get(str(p["ip"]).lower(), []) if x["table_name"] != self_table]
        tx, rx = p.get("tx_bytes"), p.get("rx_bytes")
        ports = [int(x) for x in p.get("ports") or [] if isinstance(x, int)]
        peers.append({
            "ip": p["ip"], "dir": "in" if p.get("dir") == "in" else "out", "kind": p.get("kind") or "other",
            "ports": ports, "services": sorted({WELL_KNOWN[x] for x in ports if x in WELL_KNOWN}),
            "procs": [str(x) for x in p.get("procs") or []][:6], "conns": int(p.get("conns") or 0),
            "tx_bytes": tx, "rx_bytes": rx,
            "tx_kbs": round(tx / 1024 / secs, 2) if isinstance(tx, (int, float)) else None,
            "rx_kbs": round(rx / 1024 / secs, 2) if isinstance(rx, (int, float)) else None,
            # Several servers behind one NAT share a public IP: then it is "one of", not one server.
            "server": ({"table_name": hits[0]["table_name"], "name": hits[0]["name"]} if len(hits) == 1 else None),
            "servers": [h["name"] for h in hits] if len(hits) > 1 else [],
        })
    return {"collected_at": flows.get("collected_at"), "interval_s": flows.get("interval_s"), "metered": bool(flows.get("metered")),
            "connections": flows.get("connections"), "peers": peers}


@router.get("/topology/traffic", dependencies=[Depends(require_page("network"))])
def traffic(server: str | None = None, db: Session = Depends(get_db), user: User = Depends(servers_user)):
    allowed = allowed_tables(db, user)
    pg = db.bind.dialect.name == "postgresql"
    cur = raw_cursor(db) if pg else None
    servers, ip_index = [], {}
    for r in db.execute(text("SELECT table_name, system_name, location, public_ip, hostname, last_seen, report_interval FROM machine_registry "
                             "ORDER BY system_name")).mappings():
        t = r["table_name"]
        if (allowed is not None and t not in allowed) or not m.TABLE_RE.match(t or ""):
            continue
        facts = _server_facts(cur, t) if cur is not None else {"nets": [], "metrics": {}}
        me = {"table_name": t, "name": r["system_name"], "site": (r["location"] or "").strip() or "Unassigned",
              "status": "up" if m.status_of(r) == "online" else "down",
              "public_ip": r["public_ip"] if r["public_ip"] not in (None, "", "unknown") else None,
              "ips": [x["ip"] for x in facts["nets"]], "rx_kbs": facts["metrics"].get("rx_kbs"), "tx_kbs": facts["metrics"].get("tx_kbs")}
        servers.append(me)
        for k in {me["public_ip"], *me["ips"]}:
            if k:
                ip_index.setdefault(str(k).lower(), []).append(me)
    if server:
        t = server.removeprefix("srv:")
        me = next((x for x in servers if x["table_name"] == t), None)
        if me is None:
            raise HTTPException(404, "Server not found")
        flows = _latest_flows(cur, t) if cur is not None else None
        return {"servers": servers, "server": me, "flows": peer_view(flows, ip_index, t) if flows else None}
    # Fleet: one line per pair of servers that talk, plus each server's internet / other-network traffic.
    links: dict[tuple, dict] = {}
    outside = []
    for me in servers:
        flows = _latest_flows(cur, me["table_name"]) if cur is not None else None
        if not flows:
            continue
        v = peer_view(flows, ip_index, me["table_name"])
        ext = {"public": [0, 0, 0, 0], "private": [0, 0, 0, 0]}      # peers, conns, tx bytes, rx bytes
        for p in v["peers"]:
            if p["server"]:
                a, b = sorted((me["table_name"], p["server"]["table_name"]))
                L = links.setdefault((a, b), {"a": a, "b": b, "conns": 0, "bytes": 0, "services": set()})
                L["conns"] += p["conns"]
                L["bytes"] += (p["tx_bytes"] or 0) + (p["rx_bytes"] or 0)
                L["services"].update(p["services"])
            elif p["kind"] in ext:
                e = ext[p["kind"]]
                e[0] += 1; e[1] += p["conns"]; e[2] += p["tx_bytes"] or 0; e[3] += p["rx_bytes"] or 0
        outside.append({"table_name": me["table_name"], "collected_at": v["collected_at"], "metered": v["metered"], "interval_s": v["interval_s"],
                        **{f"{k}_{n}": e[i] for k, e in ext.items() for i, n in enumerate(("peers", "conns", "tx_bytes", "rx_bytes"))}})
    return {"servers": servers, "links": [{**x, "services": sorted(x["services"])} for x in links.values()], "outside": outside}


@router.get("/analytics", dependencies=[Depends(require_page("analytics"))])
def analytics(days: int = Query(7, ge=1, le=93), db: Session = Depends(get_db), user: User = Depends(servers_user)):
    now = datetime.now(timezone.utc)
    since = now - timedelta(days=days)
    allowed = allowed_tables(db, user)
    servers, daily = [], {}
    if db.bind.dialect.name == "postgresql":
        cur = raw_cursor(db)
        cur.execute("SELECT table_name, system_name, location FROM machine_registry ORDER BY system_name, location")
        for r in cur.fetchall():
            t = r["table_name"] or ""
            if not m.TABLE_RE.match(t) or (allowed is not None and t not in allowed):
                continue
            cur.execute("SAVEPOINT an")
            try:
                cur.execute(sql.SQL("""SELECT AVG(cpu_percent) AS cpu, MAX(cpu_percent) AS cpu_max, AVG(ram_percent) AS ram,
                                              MAX(ram_percent) AS ram_max, COUNT(*) AS n FROM {} WHERE ts > %s""")
                            .format(sql.Identifier(t)), (since,))
                a = cur.fetchone()
                cur.execute(sql.SQL("""SELECT date_trunc('day', ts) AS d, AVG(cpu_percent) AS cpu, AVG(ram_percent) AS ram
                                       FROM {} WHERE ts > %s GROUP BY 1""").format(sql.Identifier(t)), (since,))
                for d in cur.fetchall():
                    slot = daily.setdefault(d["d"].date().isoformat(), {"cpu": [], "ram": []})
                    if d["cpu"] is not None:
                        slot["cpu"].append(float(d["cpu"]))
                    if d["ram"] is not None:
                        slot["ram"].append(float(d["ram"]))
                up = m.uptime_timeline(cur, t, days * 24)
                cur.execute("RELEASE SAVEPOINT an")
            except Exception:
                cur.execute("ROLLBACK TO SAVEPOINT an")
                continue
            r1 = lambda v: round(float(v), 1) if v is not None else None  # noqa: E731
            servers.append({"table_name": t, "system_name": r["system_name"], "location": r["location"],
                            "cpu_avg": r1(a["cpu"]), "cpu_max": r1(a["cpu_max"]), "ram_avg": r1(a["ram"]), "ram_max": r1(a["ram_max"]),
                            "samples": a["n"], "uptime_pct": up.get("uptime_pct"), "outages": up.get("outages"),
                            "longest_outage_secs": up.get("longest_outage_secs")})
    trend = [{"day": d, "cpu": round(sum(v["cpu"]) / len(v["cpu"]), 1) if v["cpu"] else None,
              "ram": round(sum(v["ram"]) / len(v["ram"]), 1) if v["ram"] else None} for d, v in sorted(daily.items())]

    # Incidents in the window (same visibility as the Incidents page).
    from app.api.incidents import visible  # noqa: PLC0415
    q = select(Incident).where(Incident.opened_at >= since)
    f = visible(db, user)
    if f is not None:
        q = q.where(f)
    incs = db.scalars(q).all()
    per_day = Counter(_aware(i.opened_at).date().isoformat() for i in incs)
    day_list = [(since + timedelta(days=k + 1)).date().isoformat() for k in range(days)]
    acked = [(_aware(i.acknowledged_at) - _aware(i.opened_at)).total_seconds() / 60 for i in incs if i.acknowledged_at]
    fixed = [(_aware(i.resolved_at) - _aware(i.opened_at)).total_seconds() / 60 for i in incs if i.resolved_at]
    by_rule = Counter(i.rule for i in incs)
    noisy = Counter((i.title.split(": ", 1)[-1] if ": " in i.title else i.title) for i in incs)
    return {
        "days": days, "servers": servers, "trend": trend,
        "incidents": {
            "total": len(incs), "per_day": [{"day": d, "count": per_day.get(d, 0)} for d in day_list],
            "by_severity": dict(Counter(i.severity for i in incs)), "by_source": dict(Counter(i.source for i in incs)),
            "by_rule": [{"rule": k, "label": RULE_LABELS.get(k, k), "count": v} for k, v in by_rule.most_common(10)],
            "noisiest": [{"subject": k, "count": v} for k, v in noisy.most_common(10)],
            "mtta_minutes": round(sum(acked) / len(acked), 1) if acked else None,
            "mttr_minutes": round(sum(fixed) / len(fixed), 1) if fixed else None,
            "auto_resolved": sum(1 for i in incs if i.resolved_at and i.resolved_by is None),
        },
        "summary": {
            "uptime_pct": round(sum(s["uptime_pct"] for s in servers if s["uptime_pct"] is not None)
                                / max(1, sum(1 for s in servers if s["uptime_pct"] is not None)), 2) if servers else None,
            "cpu_avg": round(sum(s["cpu_avg"] for s in servers if s["cpu_avg"] is not None)
                             / max(1, sum(1 for s in servers if s["cpu_avg"] is not None)), 1) if servers else None,
            "busiest": max(servers, key=lambda s: s["cpu_avg"] or 0)["system_name"] if servers else None,
            "outages": sum(s["outages"] or 0 for s in servers),
        },
    }
