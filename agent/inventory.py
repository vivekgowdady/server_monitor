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
              and pending reboot (Windows), pending *security* updates
              (apt -security pocket / dnf updateinfo)
  packages    Linux only: installed OS packages as [source name, version]
              and the OSV ecosystem (e.g. "Ubuntu:22.04:LTS"), so the
              platform can match them against known CVEs. Names and
              versions only.
  windows_updates  Windows only: product (e.g. "Windows Server 2022
              Datacenter"), version (23H2), full build with UBR
              (20348.2849), architecture and the installed hotfix KB
              numbers (Get-HotFix, wmic qfe as fallback; at most every 4 h),
              so the platform can match Microsoft's security updates.
Each part is best effort; a failing part is left out.

File integrity (also here, separate cadence): every INFRAPULSE_FIM_INTERVAL
seconds (default 300) the agent hashes a fixed list of security-critical
files (accounts, sudoers, SSH config and authorized_keys, cron, systemd
units, ld.so.preload, hosts) and sends {"fim_info": {...}} when anything
changed, and at least every 6 h. Only SHA-256, size, mtime, mode and owner
are sent: never file contents. INFRAPULSE_FIM_PATHS adds paths / globs
(separated by ";"); INFRAPULSE_FIM=0 turns it off.

Network connections (also here): every INFRAPULSE_FLOWS_INTERVAL seconds
(default 60) the agent lists established TCP connections and sends
{"net_flows": {...}}: per remote address, whether it is inbound (to a port
this machine listens on) or outbound, the ports, the program, how many
connections and, on Linux (from `ss -ti`), the bytes sent and received in
the interval. Addresses and counters only, never contents.
INFRAPULSE_FLOWS=0 turns it off.
"""
import glob
import hashlib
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
INTERVAL = int(os.getenv("INFRAPULSE_INVENTORY_INTERVAL") or 6 * 3600)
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
    try:
        s["security_updates"] = security_updates()
    except Exception:
        s["security_updates"] = None
    return s


# ── installed packages (for CVE matching on the platform) ────────────────────

def _os_release() -> dict:
    out = {}
    for line in _read("/etc/os-release").splitlines():
        if "=" in line:
            k, v = line.split("=", 1)
            out[k] = v.strip().strip('"')
    return out


def osv_ecosystem() -> str | None:
    """OSV.dev ecosystem name for this distribution, or None if it isn't covered."""
    r = _os_release()
    dist, ver = r.get("ID", "").lower(), r.get("VERSION_ID", "")
    if dist == "ubuntu" and ver:
        return f"Ubuntu:{ver}:LTS" if ver.endswith(".04") and int(ver.split(".")[0]) % 2 == 0 else f"Ubuntu:{ver}"
    if dist == "debian" and ver:
        return f"Debian:{ver.split('.')[0]}"
    major = ver.split(".")[0]
    if dist == "almalinux" and major:
        return f"AlmaLinux:{major}"
    if dist == "rocky" and major:
        return f"Rocky Linux:{major}"
    if dist in ("rhel", "redhat"):
        return "Red Hat"
    if dist == "alpine" and ver:
        return f"Alpine:v{'.'.join(ver.split('.')[:2])}"
    return None


def packages() -> dict | None:
    eco = osv_ecosystem()
    if IS_WIN or not eco:
        return None
    rows: set[tuple[str, str]] = set()
    if shutil.which("dpkg-query"):
        out = _run(["dpkg-query", "-W", "-f", "${db:Status-Abbrev}\t${source:Package}\t${source:Version}\n"], 60)
        for line in out.splitlines():
            parts = line.split("\t")
            if len(parts) == 3 and parts[0].startswith("ii") and parts[1] and parts[2]:
                rows.add((parts[1], parts[2]))
    elif shutil.which("rpm"):
        out = _run(["rpm", "-qa", "--qf", "%{NAME}\t%{EPOCHNUM}\t%{VERSION}-%{RELEASE}\n"], 60)
        for line in out.splitlines():
            parts = line.split("\t")
            if len(parts) == 3 and parts[0] != "gpg-pubkey":
                rows.add((parts[0], (parts[1] + ":" if parts[1] not in ("", "0") else "") + parts[2]))
    elif shutil.which("apk"):
        for line in _run(["apk", "info", "-v"], 60).splitlines():
            m = re.match(r"^(.+)-(\d[^-]*-r\d+)$", line.strip())
            if m:
                rows.add((m.group(1), m.group(2)))
    if not rows:
        return None
    return {"ecosystem": eco, "list": sorted(rows)[:5000]}


def security_updates() -> dict | None:
    """Updates the package manager marks as security fixes (no third party involved)."""
    if IS_WIN:
        return None
    if shutil.which("apt-get"):
        out = _run(["apt-get", "-s", "-o", "Debug::NoLocking=true", "upgrade"], 60)
        names = sorted({m.group(1) for m in re.finditer(r"^Inst (\S+) .*?\(\S+ [^)]*-security[ ,)/]", out, re.M)})
        return {"tool": "apt", "count": len(names), "packages": names[:200]}
    tool = "dnf" if shutil.which("dnf") else "yum" if shutil.which("yum") else None
    if tool:
        out = _run([tool, "-q", "updateinfo", "list", "--security"], 90)
        items = []
        for line in out.splitlines():
            p = line.split()
            if len(p) >= 3 and re.match(r"^[A-Z]+-\d{4}", p[0]):
                items.append({"advisory": p[0], "severity": p[1].split("/")[0].lower(), "package": p[2]})
        sev = {}
        for i in items:
            sev[i["severity"]] = sev.get(i["severity"], 0) + 1
        return {"tool": tool, "count": len(items), "by_severity": sev, "packages": sorted({i["package"] for i in items})[:200],
                "advisories": sorted({i["advisory"] for i in items})[:200]}
    return None


# ── Windows build and installed updates (for CVE matching on the platform) ───

WINUPD_INTERVAL = 4 * 3600          # Get-HotFix is slow: at most every 4 h, cached in between
_winupd: dict = {"t": 0.0, "data": None}
_NT_KEY = r"SOFTWARE\Microsoft\Windows NT\CurrentVersion"
_KB_RE = re.compile(r"\bKB(\d{6,8})\b", re.I)


def _reg_values(path: str, names: tuple) -> dict:
    """Read some HKLM values (read-only); missing ones are left out."""
    out = {}
    try:
        import winreg
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, path) as k:
            for n in names:
                try:
                    out[n] = winreg.QueryValueEx(k, n)[0]
                except OSError:
                    pass
    except (ImportError, OSError):
        pass
    return out


def parse_hotfixes(text: str) -> list[str]:
    """KB numbers ("KB5044281") from Get-HotFix / wmic qfe output, sorted, no duplicates."""
    return sorted({f"KB{m.group(1)}" for m in _KB_RE.finditer(text or "")})


def windows_product(v: dict) -> str:
    """Readable product from the CurrentVersion values: "Windows Server 2022 Datacenter",
    "Windows 11 23H2". Windows 11 still says "Windows 10" in ProductName; build 22000+ is 11."""
    name = str(v.get("ProductName") or "").strip()
    ver = str(v.get("DisplayVersion") or v.get("ReleaseId") or "").strip()
    try:
        build = int(str(v.get("CurrentBuild") or v.get("CurrentBuildNumber") or "0"))
    except ValueError:
        build = 0
    if "server" in name.lower() or str(v.get("InstallationType") or "").lower().startswith("server"):
        return name or "Windows Server"
    major = "11" if build >= 22000 else "10"
    return f"Windows {major} {ver}".strip()


def windows_updates() -> dict | None:
    """Windows only: product, full build (CurrentBuild.UBR), version and installed hotfix KBs.
    Read-only (registry reads and Get-HotFix); cached for WINUPD_INTERVAL."""
    if not IS_WIN:
        return None
    now = time.time()
    if _winupd["data"] is not None and now - _winupd["t"] < WINUPD_INTERVAL:
        return _winupd["data"]
    v = _reg_values(_NT_KEY, ("ProductName", "EditionID", "InstallationType", "DisplayVersion", "ReleaseId",
                              "CurrentBuild", "CurrentBuildNumber", "UBR"))
    build = str(v.get("CurrentBuild") or v.get("CurrentBuildNumber") or "")
    if not build:
        return None
    arch = _reg_values(r"SYSTEM\CurrentControlSet\Control\Session Manager\Environment",
                       ("PROCESSOR_ARCHITECTURE",)).get("PROCESSOR_ARCHITECTURE") or platform.machine()
    source, kbs = "Get-HotFix", None
    out = _run(["powershell", "-NoProfile", "-NonInteractive", "-Command",
                "Get-HotFix | Select-Object -ExpandProperty HotFixID"], 90)
    if out.strip():
        kbs = parse_hotfixes(out)
    elif shutil.which("wmic"):
        source, out = "wmic qfe", _run(["wmic", "qfe", "get", "HotFixID"], 90)
        kbs = parse_hotfixes(out) if out.strip() else None
    data = {"product": windows_product(v), "product_name": v.get("ProductName"), "edition": v.get("EditionID"),
            "installation_type": v.get("InstallationType"), "display_version": v.get("DisplayVersion") or v.get("ReleaseId"),
            "build": f"{build}.{v['UBR']}" if isinstance(v.get("UBR"), int) else build, "arch": str(arch),
            "hotfixes": kbs[:500] if kbs is not None else None, "hotfix_source": source if kbs is not None else None,
            "checked_at": datetime.now(timezone.utc).isoformat()}
    _winupd.update(t=now, data=data)
    return data


# ── file integrity ───────────────────────────────────────────────────────────

FIM_ON = (os.getenv("INFRAPULSE_FIM") or "1") != "0"
FIM_INTERVAL = int(os.getenv("INFRAPULSE_FIM_INTERVAL") or 300)
FIM_HEARTBEAT = 6 * 3600
FIM_MAX_FILES = 500
_FIM_LINUX = ("/etc/passwd", "/etc/shadow", "/etc/group", "/etc/gshadow", "/etc/sudoers", "/etc/sudoers.d/*",
              "/etc/ssh/sshd_config", "/etc/ssh/sshd_config.d/*", "/root/.ssh/authorized_keys", "/home/*/.ssh/authorized_keys",
              "/etc/crontab", "/etc/cron.d/*", "/var/spool/cron/crontabs/*", "/var/spool/cron/*", "/etc/ld.so.preload",
              "/etc/hosts", "/etc/resolv.conf", "/etc/pam.d/sshd", "/etc/pam.d/sudo", "/etc/pam.d/common-auth",
              "/etc/systemd/system/*.service", "/etc/rc.local", "/etc/profile", "/etc/bash.bashrc", "/etc/environment",
              "/usr/bin/sudo", "/usr/sbin/sshd", "/usr/bin/passwd", "/bin/login", "/usr/bin/login")
_FIM_WINDOWS = (r"C:\Windows\System32\drivers\etc\hosts",
                r"C:\ProgramData\Microsoft\Windows\Start Menu\Programs\StartUp\*",
                r"C:\Windows\System32\GroupPolicy\Machine\Scripts\*\*")


def fim_paths() -> list[str]:
    pats = list(_FIM_WINDOWS if IS_WIN else _FIM_LINUX)
    pats += [p.strip() for p in (os.getenv("INFRAPULSE_FIM_PATHS") or "").split(";") if p.strip()]
    seen, out = set(), []
    for pat in pats:
        for p in sorted(glob.glob(pat)) if any(c in pat for c in "*?[") else [pat]:
            if p not in seen and os.path.isfile(p) and not os.path.islink(p):
                seen.add(p)
                out.append(p)
    return out[:FIM_MAX_FILES]


def fim_entry(path: str) -> list | None:
    """[sha256, size, mtime, mode, uid] (hash skipped above 64 MB)."""
    try:
        st = os.stat(path)
        h = ""
        if st.st_size <= 64 * 1024 * 1024:
            d = hashlib.sha256()
            with open(path, "rb") as f:
                for chunk in iter(lambda: f.read(1 << 16), b""):
                    d.update(chunk)
            h = d.hexdigest()
        return [h, st.st_size, int(st.st_mtime), oct(st.st_mode & 0o7777), getattr(st, "st_uid", 0)]
    except OSError:
        return None


def fim_snapshot() -> dict:
    files = {}
    for p in fim_paths():
        e = fim_entry(p)
        if e is not None:
            files[p] = e
    return files


_fim = {"checked": 0.0, "sent": 0.0, "digest": ""}


def fim_collect() -> dict:
    """{"fim_info": {...}} when the watched files changed (or every 6 h), else {}."""
    now = time.time()
    if not FIM_ON or now - _fim["checked"] < FIM_INTERVAL:
        return {}
    _fim["checked"] = now
    try:
        files = fim_snapshot()
    except Exception as e:
        log.debug("fim: %s", e)
        return {}
    digest = hashlib.sha256(json.dumps(files, sort_keys=True).encode()).hexdigest()
    if digest == _fim["digest"] and now - _fim["sent"] < FIM_HEARTBEAT:
        return {}
    _fim["digest"], _fim["sent"] = digest, now
    return {"fim_info": {"collected_at": datetime.now(timezone.utc).isoformat(), "files": files}}


# ── network connections ──────────────────────────────────────────────────────

FLOWS_ON = os.getenv("INFRAPULSE_FLOWS", "1").strip().lower() not in ("0", "false", "no", "off")
FLOWS_INTERVAL = max(15, int(os.getenv("INFRAPULSE_FLOWS_INTERVAL") or 60))
FLOWS_MAX_PEERS = 150
_flows = {"t": 0.0, "bytes": {}}


def _norm_ip(ip: str) -> str:
    ip = (ip or "").strip("[]")
    if ip.startswith("::ffff:") and "." in ip:
        ip = ip[7:]
    return ip.split("%")[0]


def _split_hostport(s: str) -> tuple[str, int] | None:
    i = s.rfind(":")
    if i < 0:
        return None
    try:
        return _norm_ip(s[:i]), int(s[i + 1:])
    except ValueError:
        return None


def parse_ss(text: str) -> dict:
    """`ss -tinH state established` → {(lip, lport, rip, rport): (sent, received)}.
    Each socket is one line with the addresses, then an indented line of tcp_info."""
    out, key = {}, None
    for line in text.splitlines():
        if not line.strip():
            continue
        if not line[0].isspace():
            parts = line.split()
            # With "state established" the state column is left out: Recv-Q Send-Q Local Peer [Process]
            addrs = [p for p in parts if ":" in p and not p.startswith("users:")]
            key = None
            if len(addrs) >= 2:
                a, b = _split_hostport(addrs[0]), _split_hostport(addrs[1])
                if a and b:
                    key = (*a, *b)
            continue
        if key is None:
            continue
        m_s = re.search(r"\bbytes_sent:(\d+)", line) or re.search(r"\bbytes_acked:(\d+)", line)
        m_r = re.search(r"\bbytes_received:(\d+)", line)
        if m_s or m_r:
            out[key] = (int(m_s.group(1)) if m_s else 0, int(m_r.group(1)) if m_r else 0)
        key = None
    return out


def _socket_bytes() -> dict:
    if IS_WIN or not shutil.which("ss"):
        return {}
    return parse_ss(_run(["ss", "-tinH", "state", "established"], timeout=10))


def ip_kind(ip: str) -> str:
    import ipaddress
    try:
        a = ipaddress.ip_address(ip)
    except ValueError:
        return "other"
    if a.is_loopback:
        return "loopback"
    if a.is_link_local:
        return "link_local"
    if a.is_private or (a.version == 4 and a in ipaddress.ip_network("100.64.0.0/10")):
        return "private"
    if a.is_multicast or a.is_unspecified or a.is_reserved:
        return "other"
    return "public"


def build_flows(conns, listen: set, sock_bytes: dict, prev: dict, dt: float | None, procs: dict) -> tuple[list[dict], dict]:
    """Group established connections by (direction, remote ip). Returns (peers, byte counters for next time)."""
    peers: dict[tuple, dict] = {}
    seen = {}
    for c in conns:
        if not c.raddr or not c.laddr:
            continue
        lip, lport = _norm_ip(c.laddr.ip), c.laddr.port
        rip, rport = _norm_ip(c.raddr.ip), c.raddr.port
        kind = ip_kind(rip)
        if kind == "loopback":
            continue
        inbound = lport in listen
        key = ("in" if inbound else "out", rip)
        p = peers.get(key)
        if p is None:
            p = peers[key] = {"ip": rip, "dir": key[0], "kind": kind, "ports": set(), "procs": set(), "conns": 0,
                              "tx": 0, "rx": 0, "metered": False}
        p["conns"] += 1
        p["ports"].add(lport if inbound else rport)
        name = procs.get(c.pid) if c.pid else None
        if name:
            p["procs"].add(name)
        sk = (lip, lport, rip, rport)
        b = sock_bytes.get(sk)
        if b is not None:
            seen[sk] = b
            p["metered"] = True
            old = prev.get(sk)
            if old and dt:
                p["tx"] += max(0, b[0] - old[0])
                p["rx"] += max(0, b[1] - old[1])
            elif dt:
                p["tx"] += b[0]                          # opened during the interval: everything counts
                p["rx"] += b[1]
    out = []
    for p in peers.values():
        out.append({"ip": p["ip"], "dir": p["dir"], "kind": p["kind"], "ports": sorted(p["ports"])[:12],
                    "procs": sorted(p["procs"])[:6], "conns": p["conns"],
                    "tx_bytes": p["tx"] if p["metered"] else None, "rx_bytes": p["rx"] if p["metered"] else None})
    out.sort(key=lambda x: (-((x["tx_bytes"] or 0) + (x["rx_bytes"] or 0)), -x["conns"], x["ip"]))
    return out[:FLOWS_MAX_PEERS], seen


def flows_collect() -> dict:
    """{"net_flows": {...}} every FLOWS_INTERVAL seconds, else {}."""
    now = time.time()
    if not FLOWS_ON or now - _flows["t"] < FLOWS_INTERVAL:
        return {}
    dt = now - _flows["t"] if _flows["t"] else None
    _flows["t"] = now
    try:
        conns = psutil.net_connections(kind="tcp")
    except (psutil.Error, OSError) as e:
        log.debug("flows: %s", e)
        return {}
    listen = {c.laddr.port for c in conns if c.status == psutil.CONN_LISTEN and c.laddr}
    est = [c for c in conns if c.status == psutil.CONN_ESTABLISHED]
    procs = {}
    for pid in {c.pid for c in est if c.pid}:
        try:
            procs[pid] = psutil.Process(pid).name()
        except (psutil.Error, OSError):
            pass
    try:
        sock_bytes = _socket_bytes()
    except Exception as e:
        log.debug("flows ss: %s", e)
        sock_bytes = {}
    peers, seen = build_flows(est, listen, sock_bytes, _flows["bytes"], dt, procs)
    _flows["bytes"] = seen
    return {"net_flows": {"collected_at": datetime.now(timezone.utc).isoformat(), "interval_s": round(dt) if dt else None,
                          "metered": bool(sock_bytes), "connections": len(est), "peers": peers}}


def snapshot() -> dict:
    out = {"collected_at": datetime.now(timezone.utc).isoformat()}
    for key, fn in (("system", system), ("cpu", cpu), ("disks", disks), ("os", os_info), ("security", security),
                    ("packages", packages), ("windows_updates", windows_updates)):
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


def requeue(payload: dict) -> None:
    """The report that carried a snapshot / file-integrity data wasn't accepted
    (timeout, server error, re-register): send it again with the next report
    instead of waiting for the next INTERVAL (6 h)."""
    with _lock:
        if payload.get("inventory_info") is not None and _state["ready"] is None:
            _state["ready"] = payload["inventory_info"]
        if payload.get("fim_info") is not None:
            _fim["digest"], _fim["checked"] = "", 0.0


def collect() -> dict:
    """{"inventory_info": {...}} once after start-up and every INTERVAL seconds, else {}.
    The snapshot takes a few seconds (PowerShell, package managers), so it is
    built in a background thread and sent with the next report after it's done."""
    now = time.time()
    with _lock:
        fim = fim_collect()
        try:
            fim.update(flows_collect())
        except Exception as e:          # never let connection listing break the report
            log.debug("flows: %s", e)
        if _state["ready"] is not None:
            snap, _state["ready"] = _state["ready"], None
            return {"inventory_info": snap, **fim}
        if not _state["running"] and (not _state["t"] or now - _state["t"] >= INTERVAL):
            _state["t"], _state["running"] = now, True
            threading.Thread(target=_work, name="inventory", daemon=True).start()
    return fim
