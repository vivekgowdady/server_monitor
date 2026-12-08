#!/usr/bin/env bash
# ─────────────────────────────────────────────────────────────────────────────
# InfraPulse agent installer for Linux (any distribution)
#
#   curl -fsSL https://<platform>/api/agent/install.sh | sudo bash -s -- \
#        --url https://<platform> --server http://<platform>:8000 \
#        --access-key IPAK... [--name web-01] [--location BLR] [--interval 10] [--accept-privacy]
#
# The keys are in InfraPulse → Settings → Agents. The secret access key is asked
# for (hidden) when the script runs, so it stays out of shell history; for
# unattended installs pass it as INFRAPULSE_SECRET_KEY=... or --secret-key.
#
#   --url             InfraPulse web address (downloads the agent and the privacy policy)
#   --server          Server address agents send data to (the ingest API, port 8000)
#   --access-key      Access key (IPAK...)
#   --secret-key      Secret access key (prefer the prompt or INFRAPULSE_SECRET_KEY)
#   --name            Name shown in InfraPulse (default: this hostname)
#   --location        Location / site (default: default)
#   --interval        Seconds between reports: 5, 10, 15, 30, 60, 120 or 300 (default 10)
#   --allow-actions   Opt in to admin-approved recovery actions, comma separated:
#                     pm2_restart,service_restart,docker_restart ("" or omitted = none)
#   --allow-updates   yes|no: accept agent updates an admin pushes from InfraPulse
#                     (signed by the server; asked when omitted, default no)
#   --accept-privacy  Accept the agent privacy policy without being asked
#
# Supports apt (Debian/Ubuntu), dnf/yum (RHEL, CentOS, Rocky, Alma, Fedora,
# Amazon Linux), zypper (SUSE), apk (Alpine) and pacman (Arch); systemd,
# OpenRC, or a cron fallback. Re-running upgrades in place.
#
#   Uninstall:  curl -fsSL https://<platform>/api/agent/install.sh | sudo bash -s -- --uninstall
# ─────────────────────────────────────────────────────────────────────────────
set -euo pipefail

URL="" SERVER="" ACCESS_KEY="" SECRET_KEY="${INFRAPULSE_SECRET_KEY:-}" ACCEPT=0
NAME="$(hostname -s 2>/dev/null || hostname)" LOCATION="default" INTERVAL=10 UNINSTALL=0 ACTIONS="" ACTIONS_SET=0 UPDATES="" 
INSTALL_DIR=/opt/infrapulse-agent
SERVICE=infrapulse-agent
LOG_FILE=/var/log/infrapulse-agent.log

log()  { printf '\033[1;36m[InfraPulse]\033[0m %s\n' "$*"; }
warn() { printf '\033[1;33m[InfraPulse]\033[0m %s\n' "$*" >&2; }
die()  { printf '\033[1;31m[InfraPulse] %s\033[0m\n' "$*" >&2; exit 1; }

while [ $# -gt 0 ]; do
  case "$1" in
    --url)       URL="${2:-}"; shift 2 ;;
    --server)    SERVER="${2:-}"; shift 2 ;;
    --access-key) ACCESS_KEY="${2:-}"; shift 2 ;;
    --secret-key) SECRET_KEY="${2:-}"; shift 2 ;;
    --accept-privacy) ACCEPT=1; shift ;;
    --name)      NAME="${2:-}"; shift 2 ;;
    --location)  LOCATION="${2:-}"; shift 2 ;;
    --interval)  INTERVAL="${2:-10}"; shift 2 ;;
    --allow-actions) ACTIONS="${2:-}"; ACTIONS_SET=1; shift 2 ;;
    --allow-updates) UPDATES="${2:-}"; shift 2 ;;
    --uninstall) UNINSTALL=1; shift ;;
    -h|--help)   sed -n '2,30p' "$0" 2>/dev/null || true; exit 0 ;;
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

[ -n "$URL" ] || die "Missing --url. Copy the full command from InfraPulse → Agents."
URL="${URL%/}"
if [ -z "$SERVER" ]; then         # default: the same host on port 8000
  SERVER="$(printf '%s' "$URL" | sed -E 's#^(https?://[^/:]+).*#\1#'):8000"
fi
SERVER="${SERVER%/}"
case "$SERVER" in http://*|https://*) ;; *) die "--server must start with http:// or https://" ;; esac
case "$INTERVAL" in 5|10|15|30|60|120|300) ;; *) die "--interval must be 5, 10, 15, 30, 60, 120 or 300 seconds" ;; esac
for a in ${ACTIONS//,/ }; do
  case "$a" in pm2_restart|service_restart|docker_restart) ;; *) die "--allow-actions: unknown action '$a' (use pm2_restart, service_restart, docker_restart)" ;; esac
done
NAME_RE='^[A-Za-z0-9_ .@()-]{1,60}$'
[[ "$NAME" =~ $NAME_RE ]] || die "--name: use letters, numbers, spaces and . _ - @ ( ) only"
[[ "$LOCATION" =~ $NAME_RE ]] || die "--location: use letters, numbers, spaces and . _ - @ ( ) only"
has_tty() { [ -r /dev/tty ] && [ -w /dev/tty ] && (: </dev/tty) 2>/dev/null; }

# ── 0. Privacy policy and keys ───────────────────────────────────────────────
if [ "$ACCEPT" != 1 ]; then
  has_tty || die "Add --accept-privacy to accept the agent privacy policy ($URL/privacy)."
  printf '\n' >/dev/tty
  curl -fsSL --max-time 30 "$URL/api/agent/privacy" >/dev/tty 2>/dev/null \
    || printf 'Privacy policy: %s/privacy\n' "$URL" >/dev/tty
  printf '\nDo you accept this privacy policy and want to install the agent? [y/N] ' >/dev/tty
  read -r answer </dev/tty || answer=""
  case "$answer" in y|Y|yes|YES|Yes) ;; *) die "Not installed: the privacy policy was not accepted." ;; esac
fi
if [ -z "$ACCESS_KEY" ] && has_tty; then
  printf 'Access key (IPAK…): ' >/dev/tty; read -r ACCESS_KEY </dev/tty || true
fi
if [ -z "$SECRET_KEY" ] && has_tty; then
  printf 'Secret access key (hidden): ' >/dev/tty; read -rs SECRET_KEY </dev/tty || true; printf '\n' >/dev/tty
fi
ACCESS_KEY="$(printf '%s' "$ACCESS_KEY" | tr -d '[:space:]')"
SECRET_KEY="$(printf '%s' "$SECRET_KEY" | tr -d '[:space:]')"
[ -n "$ACCESS_KEY" ] || die "Missing the access key (--access-key). It is in InfraPulse → Settings → Agents."
[ -n "$SECRET_KEY" ] || die "Missing the secret access key. It is in InfraPulse → Settings → Agents."
export INFRAPULSE_ACCESS_KEY="$ACCESS_KEY" INFRAPULSE_SECRET_KEY="$SECRET_KEY"

# Recovery actions: off unless chosen here or with --allow-actions (an admin must still approve each one).
if [ "$ACTIONS_SET" != 1 ] && has_tty; then
  printf '\nAllow InfraPulse admins to restart PM2 apps, services or containers on this server?\n' >/dev/tty
  printf 'Each restart must be approved by an admin and is logged; nothing else can be run. [y/N] ' >/dev/tty
  read -r answer </dev/tty || answer=""
  case "$answer" in y|Y|yes|YES|Yes) ACTIONS="pm2_restart,service_restart,docker_restart" ;; *) ACTIONS="" ;; esac
fi
export INFRAPULSE_ACTIONS_CHOICE="$ACTIONS"

# Pushed agent updates: off unless chosen here or with --allow-updates yes.
if [ -z "$UPDATES" ] && has_tty; then
  printf '\nAllow InfraPulse admins to push agent updates to this server (no need to log in here again)?\n' >/dev/tty
  printf 'Only code signed by your InfraPulse server is installed, and it rolls back if it fails. [y/N] ' >/dev/tty
  read -r answer </dev/tty || answer=""
  UPDATES="$answer"
fi
case "$UPDATES" in y|Y|yes|YES|Yes|1|true) UPDATES=1 ;; *) UPDATES=0 ;; esac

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

# Check the server address and keys before changing anything on this machine.
# (Keys go through the environment, not the command line, so `ps` can't see them.)
log "Checking the connection to $SERVER…"
T=""; has timeout && T="timeout 60"
$T python3 - "$SERVER" <<'CHECK' || exit 1
import json, os, sys, urllib.error, urllib.request
server = sys.argv[1]
req = urllib.request.Request(server + "/auth-check", headers={
    "X-API-Key": os.environ["INFRAPULSE_SECRET_KEY"], "X-Access-Key": os.environ["INFRAPULSE_ACCESS_KEY"]})
def fail(msg):
    sys.exit("\033[1;31m[InfraPulse] " + msg + "\033[0m")
try:
    urllib.request.urlopen(req, timeout=20)
except urllib.error.HTTPError as e:
    if e.code == 401:
        try:
            detail = json.loads(e.read()).get("detail", "")
        except ValueError:
            detail = ""
        fail("The server refused the keys (%s). Copy them again from Settings → Agents." % (detail or "invalid key"))
    if e.code == 404:
        fail("%s is reachable but is not the InfraPulse server address (the ingest API, usually port 8000)." % server)
    fail("%s answered HTTP %s." % (server, e.code))
except Exception as e:
    fail("Cannot reach %s: %s" % (server, getattr(e, "reason", e)))
print("\033[1;36m[InfraPulse]\033[0m Keys accepted by the server.")
CHECK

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
UPDATE_KEY=""
if [ "$UPDATES" = 1 ]; then
  # Checks the signature of pushed updates; the server's public key is pinned now, at install.
  if limit 600 "$PY" -m pip install -q --disable-pip-version-check --timeout 30 cryptography >/dev/null 2>&1; then
    UPDATE_KEY="$(curl -fsSL --max-time 30 "$URL/api/agent/update-key" 2>/dev/null | tr -d '[:space:]')" || UPDATE_KEY=""
    case "$UPDATE_KEY" in *[!A-Za-z0-9+/=]*|"") warn "Couldn't get the update key from $URL; pushed updates stay off."; UPDATES=0; UPDATE_KEY="" ;; esac
  else
    warn "Couldn't install the 'cryptography' package; pushed updates stay off (re-run later to enable)."
    UPDATES=0
  fi
fi
export INFRAPULSE_UPDATES_CHOICE="$UPDATES" INFRAPULSE_UPDATE_KEY_CHOICE="$UPDATE_KEY"
if [ -e /proc/driver/nvidia/version ] || has nvidia-smi; then
  limit 300 "$PY" -m pip install -q --disable-pip-version-check --timeout 30 nvidia-ml-py >/dev/null 2>&1 \
    || warn "Couldn't install nvidia-ml-py; NVIDIA data will come from nvidia-smi instead."
fi
curl -fsSL --max-time 60 "$URL/api/agent/agent.py" -o "$INSTALL_DIR/agent.py.new" || die "Could not download the agent from $URL"
mv "$INSTALL_DIR/agent.py.new" "$INSTALL_DIR/agent.py"
curl -fsSL --max-time 60 "$URL/api/agent/hwinfo.py" -o "$INSTALL_DIR/hwinfo.py.new" || die "Could not download the agent from $URL"
mv "$INSTALL_DIR/hwinfo.py.new" "$INSTALL_DIR/hwinfo.py"
curl -fsSL --max-time 60 "$URL/api/agent/appmon.py" -o "$INSTALL_DIR/appmon.py.new" || die "Could not download the agent from $URL"
mv "$INSTALL_DIR/appmon.py.new" "$INSTALL_DIR/appmon.py"
curl -fsSL --max-time 60 "$URL/api/agent/logmon.py" -o "$INSTALL_DIR/logmon.py.new" || die "Could not download the agent from $URL"
mv "$INSTALL_DIR/logmon.py.new" "$INSTALL_DIR/logmon.py"
curl -fsSL --max-time 60 "$URL/api/agent/inventory.py" -o "$INSTALL_DIR/inventory.py.new" || die "Could not download the agent from $URL"
mv "$INSTALL_DIR/inventory.py.new" "$INSTALL_DIR/inventory.py"
curl -fsSL --max-time 60 "$URL/api/agent/actions.py" -o "$INSTALL_DIR/actions.py.new" || die "Could not download the agent from $URL"
mv "$INSTALL_DIR/actions.py.new" "$INSTALL_DIR/actions.py"

# ── 3. Settings (readable by root only) ─────────────────────────────────────
"$PY" - "$SERVER" "$NAME" "$LOCATION" "$INTERVAL" "$INSTALL_DIR/.env" <<'SETTINGS'
import json, os, sys
server, name, location, interval, env_path = sys.argv[1:6]
lines = {"INFRAPULSE_API_URL": server, "INFRAPULSE_ACCESS_KEY": os.environ["INFRAPULSE_ACCESS_KEY"],
         "INFRAPULSE_API_SECRET": os.environ["INFRAPULSE_SECRET_KEY"],
         "INFRAPULSE_SYSTEM_NAME": name, "INFRAPULSE_LOCATION": location, "INFRAPULSE_INTERVAL": interval,
         "INFRAPULSE_ACTIONS": os.environ.get("INFRAPULSE_ACTIONS_CHOICE", ""),
         "INFRAPULSE_UPDATES": os.environ.get("INFRAPULSE_UPDATES_CHOICE", "0"),
         "INFRAPULSE_UPDATE_KEY": os.environ.get("INFRAPULSE_UPDATE_KEY_CHOICE", "")}
fd = os.open(env_path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
with os.fdopen(fd, "w") as f:
    f.write("# Written by the InfraPulse installer\n")
    for k, v in lines.items():
        f.write(f"{k}={json.dumps(str(v))}\n")
SETTINGS
chmod 600 "$INSTALL_DIR/.env"
unset INFRAPULSE_SECRET_KEY
log "Configured as $NAME @ $LOCATION, reporting every ${INTERVAL}s to $SERVER"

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
