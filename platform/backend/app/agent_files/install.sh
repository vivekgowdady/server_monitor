#!/usr/bin/env bash
# ─────────────────────────────────────────────────────────────────────────────
# InfraPulse agent installer for Linux (any distribution)
#
#   curl -fsSL https://<platform>/api/agent/install.sh | sudo bash -s -- \
#        --url https://<platform> --token <install-token> [--name web-01] [--location BLR]
#
# Supports apt (Debian/Ubuntu), dnf/yum (RHEL, CentOS, Rocky, Alma, Fedora,
# Amazon Linux), zypper (SUSE), apk (Alpine) and pacman (Arch); systemd,
# OpenRC, or a cron fallback. Re-running upgrades in place.
#
#   Uninstall:  curl -fsSL https://<platform>/api/agent/install.sh | sudo bash -s -- --uninstall
# ─────────────────────────────────────────────────────────────────────────────
set -euo pipefail

URL="" TOKEN="" NAME="$(hostname -s 2>/dev/null || hostname)" LOCATION="default" INTERVAL=15 UNINSTALL=0
INSTALL_DIR=/opt/infrapulse-agent
SERVICE=infrapulse-agent
LOG_FILE=/var/log/infrapulse-agent.log

log()  { printf '\033[1;36m[InfraPulse]\033[0m %s\n' "$*"; }
warn() { printf '\033[1;33m[InfraPulse]\033[0m %s\n' "$*" >&2; }
die()  { printf '\033[1;31m[InfraPulse] %s\033[0m\n' "$*" >&2; exit 1; }

while [ $# -gt 0 ]; do
  case "$1" in
    --url)       URL="${2:-}"; shift 2 ;;
    --token)     TOKEN="${2:-}"; shift 2 ;;
    --name)      NAME="${2:-}"; shift 2 ;;
    --location)  LOCATION="${2:-}"; shift 2 ;;
    --interval)  INTERVAL="${2:-15}"; shift 2 ;;
    --uninstall) UNINSTALL=1; shift ;;
    -h|--help)   sed -n '2,14p' "$0" 2>/dev/null || true; exit 0 ;;
    *) die "Unknown option: $1" ;;
  esac
done

[ "$(id -u)" -eq 0 ] || die "Please run as root (put 'sudo' before 'bash')."

has() { command -v "$1" >/dev/null 2>&1; }
# Run with a time limit and no stdin, so nothing can hang the install or eat
# the rest of this script (in `curl | bash`, stdin IS the script).
limit() { local secs="$1"; shift; if has timeout; then timeout "$secs" "$@" </dev/null; else "$@" </dev/null; fi; }
is_systemd() { has systemctl && [ -d /run/systemd/system ]; }
is_openrc()  { has rc-service && has rc-update; }

stop_service() {
  if is_systemd; then
    limit 60 systemctl disable --now "$SERVICE" >/dev/null 2>&1 || true
    rm -f "/etc/systemd/system/$SERVICE.service"; limit 60 systemctl daemon-reload >/dev/null 2>&1 || true
  fi
  if is_openrc; then
    limit 60 rc-service "$SERVICE" stop >/dev/null 2>&1 || true
    limit 60 rc-update del "$SERVICE" default >/dev/null 2>&1 || true
    rm -f "/etc/init.d/$SERVICE"
  fi
  if has crontab; then
    (crontab -l 2>/dev/null | grep -v "$INSTALL_DIR/agent.py") | crontab - 2>/dev/null || true
  fi
  pkill -f "$INSTALL_DIR/agent.py" </dev/null 2>/dev/null || true
}

if [ "$UNINSTALL" = 1 ]; then
  log "Removing the InfraPulse agent…"
  stop_service
  rm -rf "$INSTALL_DIR"
  log "Done. (This server stays listed in InfraPulse as offline until an admin removes it.)"
  exit 0
fi

[ -n "$URL" ] && [ -n "$TOKEN" ] || die "Missing --url or --token. Copy the full command from InfraPulse → Agents."
URL="${URL%/}"
case "$INTERVAL" in ''|*[!0-9]*) die "--interval must be a number of seconds" ;; esac

# ── 1. Python and tools ─────────────────────────────────────────────────────
# A failing package manager (offline mirror, broken repo) is not fatal: what
# matters is whether Python, venv and curl end up usable, checked below.
pkg() { limit 600 "$@" >/dev/null 2>&1 || warn "Package step '$1' failed or timed out; continuing with what is installed."; }
log "Installing Python and tools…"
if has apt-get; then
  export DEBIAN_FRONTEND=noninteractive
  pkg apt-get -o Acquire::Retries=1 -o Acquire::http::Timeout=20 -o Acquire::https::Timeout=20 update -qq
  pkg apt-get install -y -qq python3 python3-venv python3-pip curl ca-certificates
elif has dnf; then
  pkg dnf install -y -q python3 python3-pip curl ca-certificates
elif has yum; then
  pkg yum install -y -q python3 python3-pip curl ca-certificates
elif has zypper; then
  pkg zypper -n -q install python3 python3-pip curl ca-certificates
elif has apk; then
  pkg apk add --no-cache -q python3 py3-pip curl ca-certificates
elif has pacman; then
  pkg pacman -Sy --noconfirm --needed python python-pip curl ca-certificates
else
  warn "Unknown package manager; using the Python already installed."
fi
has python3 || die "python3 is not installed and could not be installed. Install Python 3 and run this again."
python3 -c 'import sys; sys.exit(sys.version_info < (3, 6))' || die "Python 3.6 or newer is required."
has curl || die "curl is required."

# ── 2. Agent files in their own virtual environment ─────────────────────────
log "Installing the agent in $INSTALL_DIR…"
stop_service
mkdir -p "$INSTALL_DIR"
limit 300 python3 -m venv "$INSTALL_DIR/venv" >/dev/null 2>&1 || die "Could not create a Python virtual environment. Install python3-venv (Debian/Ubuntu) and run this again."
PY="$INSTALL_DIR/venv/bin/python"
limit 300 "$PY" -m pip install -q --disable-pip-version-check --timeout 30 --upgrade pip >/dev/null 2>&1 || true
if ! limit 600 "$PY" -m pip install -q --disable-pip-version-check --timeout 30 psutil requests python-dotenv 2>/dev/null; then
  # No prebuilt psutil for this platform: build it.
  log "Building psutil from source…"
  if has apk; then pkg apk add --no-cache -q gcc musl-dev python3-dev linux-headers
  elif has apt-get; then pkg apt-get install -y -qq gcc python3-dev
  elif has dnf; then pkg dnf install -y -q gcc python3-devel
  elif has yum; then pkg yum install -y -q gcc python3-devel
  elif has zypper; then pkg zypper -n -q install gcc python3-devel
  elif has pacman; then pkg pacman -S --noconfirm --needed gcc
  fi
  limit 900 "$PY" -m pip install -q --disable-pip-version-check --timeout 30 psutil requests python-dotenv || die "Could not install the agent's Python packages (psutil, requests, python-dotenv). Is PyPI reachable from this server?"
fi
curl -fsSL --max-time 60 "$URL/api/agent/agent.py" -o "$INSTALL_DIR/agent.py.new" || die "Could not download the agent from $URL"
mv "$INSTALL_DIR/agent.py.new" "$INSTALL_DIR/agent.py"

# ── 3. Enrol: exchange the install token for this server's settings ─────────
log "Registering with $URL…"
INFRAPULSE_TOKEN="$TOKEN" "$PY" - "$URL" "$NAME" "$LOCATION" "$INTERVAL" "$INSTALL_DIR/.env" <<'PYEOF'
import json, os, socket, sys
import requests
url, name, location, interval, env_path = sys.argv[1:6]
try:
    r = requests.post(f"{url}/api/agent/enroll", timeout=20, json={
        "token": os.environ["INFRAPULSE_TOKEN"], "name": name, "location": location,
        "hostname": socket.gethostname(), "os": "linux"})
except requests.RequestException as e:
    sys.exit(f"Cannot reach {url}: {e}")
if r.status_code != 200:
    try:
        detail = r.json().get("detail")
    except ValueError:
        detail = r.text[:200]
    sys.exit(f"Enrolment refused ({r.status_code}): {detail}")
d = r.json()
lines = {"INFRAPULSE_API_URL": d["api_url"], "INFRAPULSE_API_SECRET": d["api_key"],
         "INFRAPULSE_SYSTEM_NAME": d.get("name") or name, "INFRAPULSE_LOCATION": d.get("location") or location,
         "INFRAPULSE_INTERVAL": interval}
fd = os.open(env_path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
with os.fdopen(fd, "w") as f:
    f.write("# Written by the InfraPulse installer\n")
    for k, v in lines.items():
        f.write(f"{k}={json.dumps(str(v))}\n")
print(f"Enrolled as {lines['INFRAPULSE_SYSTEM_NAME']} @ {lines['INFRAPULSE_LOCATION']}; reporting to {d['api_url']}")
PYEOF
chmod 600 "$INSTALL_DIR/.env"

# ── 4. Run it as a service ──────────────────────────────────────────────────
if is_systemd; then
  cat > "/etc/systemd/system/$SERVICE.service" <<UNIT
[Unit]
Description=InfraPulse monitoring agent
After=network-online.target
Wants=network-online.target

[Service]
Type=simple
WorkingDirectory=$INSTALL_DIR
ExecStart=$PY $INSTALL_DIR/agent.py
Restart=always
RestartSec=10

[Install]
WantedBy=multi-user.target
UNIT
  limit 60 systemctl daemon-reload
  limit 60 systemctl enable "$SERVICE" >/dev/null 2>&1 || true
  limit 60 systemctl restart "$SERVICE" || die "systemd could not start $SERVICE (see: journalctl -u $SERVICE)"
  MANAGER="systemctl status $SERVICE   ·   journalctl -u $SERVICE -f"
elif is_openrc; then
  cat > "/etc/init.d/$SERVICE" <<RC
#!/sbin/openrc-run
description="InfraPulse monitoring agent"
command="$PY"
command_args="$INSTALL_DIR/agent.py"
directory="$INSTALL_DIR"
supervisor=supervise-daemon
respawn_delay=10
output_log="$LOG_FILE"
error_log="$LOG_FILE"
depend() { need net; }
RC
  chmod +x "/etc/init.d/$SERVICE"
  limit 60 rc-update add "$SERVICE" default >/dev/null
  limit 60 rc-service "$SERVICE" restart >/dev/null
  MANAGER="rc-service $SERVICE status   ·   tail -f $LOG_FILE"
else
  # No service manager (containers, WSL without systemd): start it now, and
  # use cron to bring it back after a reboot when cron exists.
  if has crontab; then
    (crontab -l 2>/dev/null | grep -v "$INSTALL_DIR/agent.py"; \
     echo "@reboot cd $INSTALL_DIR && nohup $PY $INSTALL_DIR/agent.py >> $LOG_FILE 2>&1 &") | crontab -
  else
    warn "No systemd, OpenRC or cron here: the agent runs now but won't start again after a reboot."
  fi
  (cd "$INSTALL_DIR" && nohup "$PY" "$INSTALL_DIR/agent.py" </dev/null >> "$LOG_FILE" 2>&1 &)
  MANAGER="tail -f $LOG_FILE"
fi

sleep 3
log "✔ Installed. The server appears in InfraPulse within a minute."
log "  Manage it with: $MANAGER"
