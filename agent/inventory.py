"""
Hardware inventory and security posture for the InfraPulse agent. Read-only:
nothing is changed, installed or started.

Sent at start-up and then every INFRAPULSE_INVENTORY_INTERVAL seconds
(default 6 h) as {"inventory_info": {...}}:

  system      manufacturer, model, serial number, BIOS, virtualization
              (VMware / KVM / Hyper-V / VirtualBox / Xen / AWS / container / none)
  cpu         model, sockets/cores/threads, max MHz
  memory      total GB
  disks       physical disks: name, model, size, SSD/HDD, interface
  os          name, version, kernel, architecture, boot time
  security    listening ports (address, port, process), firewall state,
              SSH root / password login, reboot required, pending updates,
              failed SSH logins in the last 24 h (Linux), Windows Defender
              and pending reboot (Windows)
Each part is best effort; a failing part is left out.
"""
import json
import logging
import os
import platform
import re
import shutil
import subprocess
import sys
import threading
import time
from datetime import datetime, timezone

import psutil

log = logging.getLogger("agent")
IS_WIN = sys.platform == "win32"
INTERVAL = int(os.getenv("INFRAPULSE_INVENTORY_INTERVAL") or os.getenv("REFORMMED_INVENTORY_INTERVAL") or 6 * 3600)
_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
# Ports that should rarely face every network: flagged when bound to all addresses.
RISKY_PORTS = {21: "FTP", 23: "Telnet", 445: "SMB", 1433: "SQL Server", 2375: "Docker API", 3306: "MySQL",
               3389: "RDP", 5432: "PostgreSQL", 5900: "VNC", 6379: "Redis", 9200: "Elasticsearch",
               11211: "Memcached", 27017: "MongoDB"}


def _run(cmd, timeout=20) -> str:
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, errors="replace", creationflags=_NO_WINDOW)
        return r.stdout
    except (OSError, subprocess.TimeoutExpired):
        return ""


def _read(path) -> str:
    try:
        with open(path, encoding="utf-8", errors="replace") as f:
            return f.read().strip()
    except OSError:
        return ""


def _ps_json(script: str, timeout=40):
    """Run a PowerShell snippet that ends in ConvertTo-Json; returns parsed JSON or None."""
    out = _run(["powershell", "-NoProfile", "-NonInteractive", "-Command", script], timeout)
    try:
        return json.loads(out) if out.strip() else None
    except ValueError:
        return None


# ── system / virtualization ──────────────────────────────────────────────────

_VIRT_HINTS = (("vmware", "VMware"), ("virtualbox", "VirtualBox"), ("kvm", "KVM"), ("qemu", "QEMU/KVM"),
               ("hvm domu", "Xen"), ("xen", "Xen"), ("amazon ec2", "AWS EC2"), ("google compute", "Google Cloud"),
               ("virtual machine", "Hyper-V"), ("hyper-v", "Hyper-V"), ("parallels", "Parallels"), ("bochs", "QEMU/KVM"),
               ("openstack", "OpenStack"), ("droplet", "DigitalOcean"))


def _virt_from_text(*texts: str) -> str | None:
    t = " ".join(x.lower() for x in texts if x)
    for needle, name in _VIRT_HINTS:
        if needle in t:
            return name
    return None


def system() -> dict:
    if IS_WIN:
        d = _ps_json("$c=Get-CimInstance Win32_ComputerSystem; $b=Get-CimInstance Win32_BIOS; "
                     "[pscustomobject]@{vendor=$c.Manufacturer; model=$c.Model; hv=$c.HypervisorPresent; "
                     "serial=$b.SerialNumber; bios=$b.SMBIOSBIOSVersion; bios_date=[string]$b.ReleaseDate} | ConvertTo-Json") or {}
        virt = _virt_from_text(d.get("vendor", ""), d.get("model", ""))
        return {"manufacturer": d.get("vendor"), "model": d.get("model"), "serial": d.get("serial"),
                "bios": d.get("bios"), "virtualization": virt or "none", "hypervisor_present": d.get("hv")}
    dmi = {k: _read(f"/sys/class/dmi/id/{k}") for k in ("sys_vendor", "product_name", "product_serial", "bios_version",
                                                         "bios_date", "board_vendor", "board_name", "chassis_vendor")}
    virt = None
    if shutil.which("systemd-detect-virt"):
        v = _run(["systemd-detect-virt"]).strip()
        if v and v != "none":
            virt = {"kvm": "KVM", "qemu": "QEMU/KVM", "vmware": "VMware", "oracle": "VirtualBox", "microsoft": "Hyper-V",
                    "xen": "Xen", "amazon": "AWS EC2", "google": "Google Cloud", "wsl": "WSL", "docker": "Docker container",
                    "lxc": "LXC container", "podman": "Podman container", "openvz": "OpenVZ"}.get(v, v)
    virt = virt or _virt_from_text(dmi["sys_vendor"], dmi["product_name"], dmi["chassis_vendor"])
    if not virt and "microsoft" in _read("/proc/version").lower():
        virt = "WSL"
    if not virt and os.path.exists("/.dockerenv"):
        virt = "Docker container"
    return {"manufacturer": dmi["sys_vendor"] or dmi["board_vendor"] or None, "model": dmi["product_name"] or dmi["board_name"] or None,
            "serial": dmi["product_serial"] or None, "bios": dmi["bios_version"] or None, "bios_date": dmi["bios_date"] or None,
            "virtualization": virt or "none"}


# ── CPU / memory / disks / OS ────────────────────────────────────────────────

def cpu() -> dict:
    model = None
    if IS_WIN:
        d = _ps_json("Get-CimInstance Win32_Processor | Select-Object Name,MaxClockSpeed | ConvertTo-Json")
        d = d[0] if isinstance(d, list) and d else d
        if isinstance(d, dict):
            model = (d.get("Name") or "").strip()
        sockets = len(d) if isinstance(d, list) else 1
    else:
        info = _read("/proc/cpuinfo")
        m = re.search(r"^model name\s*:\s*(.+)$", info, re.M) or re.search(r"^Hardware\s*:\s*(.+)$", info, re.M) \
            or re.search(r"^Model\s*:\s*(.+)$", info, re.M)
        model = m.group(1).strip() if m else platform.processor() or None
        sockets = len(set(re.findall(r"^physical id\s*:\s*(\d+)", info, re.M))) or 1
    freq = psutil.cpu_freq()
    return {"model": model, "sockets": sockets, "cores": psutil.cpu_count(logical=False), "threads": psutil.cpu_count(),
            "max_mhz": round(freq.max) if freq and freq.max else None, "arch": platform.machine()}


def disks() -> list[dict]:
    out = []
    if IS_WIN:
        d = _ps_json("Get-PhysicalDisk | Select-Object FriendlyName,MediaType,BusType,Size,HealthStatus | ConvertTo-Json")
        for x in ([d] if isinstance(d, dict) else d or []):
            out.append({"name": x.get("FriendlyName"), "model": x.get("FriendlyName"), "size_gb": round((x.get("Size") or 0) / 1e9, 1),
                        "type": {3: "HDD", 4: "SSD", 5: "SCM"}.get(x.get("MediaType"), str(x.get("MediaType") or "") or None),
                        "bus": {11: "SATA", 17: "NVMe", 10: "SAS", 7: "USB", 8: "RAID"}.get(x.get("BusType"), str(x.get("BusType") or "") or None),
                        "health": {0: "Healthy", 1: "Warning", 2: "Unhealthy"}.get(x.get("HealthStatus"), x.get("HealthStatus"))})
        return out
    if shutil.which("lsblk"):
        try:
            data = json.loads(_run(["lsblk", "-J", "-d", "-b", "-o", "NAME,MODEL,SIZE,ROTA,TRAN,TYPE"]) or "{}")
        except ValueError:
            data = {}
        for x in data.get("blockdevices", []):
            if x.get("type") != "disk" or str(x.get("name", "")).startswith(("loop", "ram", "zram")):
                continue
            rota = x.get("rota")
            out.append({"name": x.get("name"), "model": (x.get("model") or "").strip() or None,
                        "size_gb": round(int(x.get("size") or 0) / 1e9, 1),
                        "type": "HDD" if rota in (True, "1", 1) else "SSD", "bus": x.get("tran")})
    return out


def os_info() -> dict:
    name = platform.platform()
    if not IS_WIN:
        rel = _read("/etc/os-release")
        m = re.search(r'^PRETTY_NAME="?([^"\n]+)', rel, re.M)
        name = m.group(1) if m else name
    else:
        ver = platform.version()                     # e.g. 10.0.26100
        try:
            build = int(ver.split(".")[2])
        except (IndexError, ValueError):
            build = 0
        edition = platform.win32_edition() if hasattr(platform, "win32_edition") else ""
        # Windows 11 still reports release "10"; build 22000+ is Windows 11.
        name = f"Windows {'11' if build >= 22000 and platform.release() == '10' else platform.release()} {edition or ''} (build {build or ver})".replace("  ", " ")
    return {"name": name, "kernel": platform.release(), "arch": platform.machine(),
            "boot_time": datetime.fromtimestamp(psutil.boot_time(), timezone.utc).isoformat(), "hostname": platform.node()}


# ── security posture ─────────────────────────────────────────────────────────

def listening_ports() -> list[dict]:
    seen, out = set(), []
    try:
        conns = psutil.net_connections(kind="inet")
    except (psutil.Error, OSError):
        return out
    for c in conns:
        if c.status != psutil.CONN_LISTEN or not c.laddr:
            continue
        addr, port = c.laddr.ip, c.laddr.port
        key = (addr, port)
        if key in seen:
            continue
        seen.add(key)
        proc = None
        if c.pid:
            try:
                proc = psutil.Process(c.pid).name()
            except (psutil.Error, OSError):
                pass
        public = addr in ("0.0.0.0", "::", "")
        out.append({"address": addr or "*", "port": port, "process": proc, "all_interfaces": public,
                    "risky": RISKY_PORTS.get(port) if public else None})
    out.sort(key=lambda p: (p["port"], p["address"]))
    return out[:200]


def _sshd() -> dict:
    conf = _read("/etc/ssh/sshd_config")
    if not conf:
        return {}
    text = conf
    for inc in re.findall(r"^\s*Include\s+(\S+)", conf, re.M | re.I):
        import glob  # noqa: PLC0415
        for p in sorted(glob.glob(inc if inc.startswith("/") else f"/etc/ssh/{inc}")):
            text = _read(p) + "\n" + text          # drop-ins come first: first value wins in sshd
    def first(key, default):
        m = re.search(rf"^\s*{key}\s+(\S+)", text, re.M | re.I)
        return (m.group(1).lower() if m else default)
    return {"permit_root_login": first("PermitRootLogin", "prohibit-password"),
            "password_authentication": first("PasswordAuthentication", "yes"), "port": first("Port", "22")}


def _linux_firewall() -> dict:
    if shutil.which("ufw"):
        out = _run(["ufw", "status"])
        if out:
            return {"tool": "ufw", "enabled": "Status: active" in out}
    if shutil.which("firewall-cmd"):
        out = _run(["firewall-cmd", "--state"]).strip()
        if out:
            return {"tool": "firewalld", "enabled": out == "running"}
    if shutil.which("nft"):
        out = _run(["nft", "list", "ruleset"])
        return {"tool": "nftables", "enabled": bool(re.search(r"\b(drop|reject)\b", out))}
    if shutil.which("iptables"):
        out = _run(["iptables", "-S"])
        return {"tool": "iptables", "enabled": any(l.startswith("-A") for l in out.splitlines()) or "-P INPUT DROP" in out}
    return {"tool": None, "enabled": None}


def _pending_updates() -> int | None:
    if os.path.exists("/usr/lib/update-notifier/apt-check"):
        try:   # prints "<updates>;<security updates>" on stderr
            err = subprocess.run(["/usr/lib/update-notifier/apt-check"], capture_output=True, text=True, timeout=60).stderr
        except (OSError, subprocess.TimeoutExpired):
            err = ""
        m = re.match(r"(\d+);(\d+)", err.strip())
        if m:
            return int(m.group(1))
    if shutil.which("apt-get"):
        out = _run(["apt-get", "-s", "-o", "Debug::NoLocking=true", "upgrade"], 60)
        if out:
            return len(re.findall(r"^Inst ", out, re.M))
    if shutil.which("dnf") or shutil.which("yum"):
        tool = "dnf" if shutil.which("dnf") else "yum"
        try:
            r = subprocess.run([tool, "-q", "check-update"], capture_output=True, text=True, timeout=90)
        except (OSError, subprocess.TimeoutExpired):
            return None
        if r.returncode in (0, 100):
            return len([l for l in r.stdout.splitlines() if l.strip() and not l.startswith((" ", "Obsoleting"))])
    return None


def _failed_ssh_24h() -> int | None:
    if not shutil.which("journalctl"):
        return None
    out = _run(["journalctl", "--since", "-24h", "--no-pager", "-q", "-o", "cat", "-t", "sshd", "-t", "sshd-session"], 40)
    if not out and not _run(["journalctl", "-n", "1", "-q"]):
        return None
    return len(re.findall(r"Failed password|Invalid user|authentication failure", out))


def security() -> dict:
    s: dict = {"listening": listening_ports()}
    if IS_WIN:
        fw = _ps_json("Get-NetFirewallProfile | Select-Object Name,Enabled | ConvertTo-Json") or []
        fw = [fw] if isinstance(fw, dict) else fw
        s["firewall"] = {"tool": "Windows Firewall", "enabled": all(bool(p.get("Enabled")) for p in fw) if fw else None,
                         "profiles": {p.get("Name"): bool(p.get("Enabled")) for p in fw}}
        av = _ps_json("Get-MpComputerStatus | Select-Object AntivirusEnabled,RealTimeProtectionEnabled,AntivirusSignatureAge | ConvertTo-Json")
        if isinstance(av, dict):
            s["antivirus"] = {"name": "Microsoft Defender", "enabled": av.get("AntivirusEnabled"),
                              "realtime": av.get("RealTimeProtectionEnabled"), "signature_age_days": av.get("AntivirusSignatureAge")}
        rb = _run(["reg", "query", r"HKLM\SOFTWARE\Microsoft\Windows\CurrentVersion\WindowsUpdate\Auto Update\RebootRequired"])
        s["reboot_required"] = bool(rb.strip())
        return s
    s["firewall"] = _linux_firewall()
    s["ssh"] = _sshd()
    s["reboot_required"] = os.path.exists("/var/run/reboot-required")
    try:
        s["pending_updates"] = _pending_updates()
    except Exception:
        s["pending_updates"] = None
    s["failed_ssh_24h"] = _failed_ssh_24h()
    return s


def snapshot() -> dict:
    out = {"collected_at": datetime.now(timezone.utc).isoformat()}
    for key, fn in (("system", system), ("cpu", cpu), ("disks", disks), ("os", os_info), ("security", security)):
        try:
            out[key] = fn()
        except Exception as e:          # never let one part break the rest
            log.debug("inventory %s: %s", key, e)
    try:
        out["memory"] = {"total_gb": round(psutil.virtual_memory().total / 1024 ** 3, 1)}
    except OSError:
        pass
    return out


_state = {"t": 0.0, "ready": None, "running": False}
_lock = threading.Lock()


def _work():
    try:
        snap = snapshot()
    except Exception as e:
        log.debug("inventory: %s", e)
        snap = None
    with _lock:
        _state["ready"], _state["running"] = snap, False


def collect() -> dict:
    """{"inventory_info": {...}} once after start-up and every INTERVAL seconds, else {}.
    The snapshot takes a few seconds (PowerShell, package managers), so it is
    built in a background thread and sent with the next report after it's done."""
    now = time.time()
    with _lock:
        if _state["ready"] is not None:
            snap, _state["ready"] = _state["ready"], None
            return {"inventory_info": snap}
        if not _state["running"] and (not _state["t"] or now - _state["t"] >= INTERVAL):
            _state["t"], _state["running"] = now, True
            threading.Thread(target=_work, name="inventory", daemon=True).start()
    return {}
