# InfraPulse Agent

Runs on each monitored Linux machine and posts metrics to the ingest API
(`server/main.py`) every `INFRAPULSE_INTERVAL` seconds. Installed at
`/opt/infrapulse-agent/agent.py` with its own `venv` and `.env`.

## Update on a server

```bash
sudo cp /opt/infrapulse-agent/agent.py /opt/infrapulse-agent/agent.py.bak
# copy the new agent.py to /opt/infrapulse-agent/agent.py, then:
sudo /opt/infrapulse-agent/venv/bin/python -m py_compile /opt/infrapulse-agent/agent.py && echo OK
systemctl list-units --type=service | grep -i agent   # find the service name
sudo systemctl restart <service>
sudo journalctl -u <service> -n 30 --no-pager
```

Roll back: copy `agent.py.bak` back over `agent.py` and restart.

## PM2

The agent reports every PM2 daemon on the machine (one per user that
started PM2, e.g. root's `/root/.pm2` and a user's `~/.pm2`). **Run the agent
as root** to see all of them. As a normal user it only reports that user's
own PM2 and logs a warning for the rest.

**Strictly read-only** (since the 22–23 Nov 2026 incident on 192.168.3.25).
The agent never runs the `pm2` CLI. In that incident `pm2 jlist` started a
second daemon inside `infrapulse-agent.service`, and its workers lost the
`render` group and the Intel GPU. The agent now only *connects* to an existing
`<PM2_HOME>/rpc.sock` and asks for `getMonitorData`, which cannot start a
daemon. It never touches files under a PM2_HOME.

It queries a PM2_HOME only when exactly one daemon exists for it, and that
daemon owns `rpc.sock` and `pub.sock`, matches `pm2.pid`, is not inside the
agent's own systemd unit, and is its service's `MainPID`. Otherwise it fails
closed. It logs `CRITICAL PM2 control plane unhealthy …` and sends an
errored pseudo-process `⚠ PM2 daemon <user>: <problem>` (duplicate daemons,
socket/pid mismatch, daemon in agent cgroup, not running, unreachable). That
entry shows as a down PM2 process on the dashboard.

A healthy start logs:

```
✅ PM2 root (/root/.pm2): daemon pid(s) 1234 [ok]
✅ PM2 opsuser (/home/opsuser/.pm2): daemon pid(s) 5678 [ok]
...
PM2      : root, opsuser (read-only)
Run as   : root
📊 1 sent | ... | PM2: 28(0 down) [opsuser, root]
```

Dry-run on a host before (re)starting the service. This only reads, and
doesn't run `main()`:

```bash
sudo /opt/infrapulse-agent/venv/bin/python -I -c "
import importlib.util as u, json
s = u.spec_from_file_location('a', '/opt/infrapulse-agent/agent.py'); a = u.module_from_spec(s); s.loader.exec_module(a)
for h in a._pm2_homes(force=True): print(h)
print(json.dumps(a.get_pm2_processes(), indent=1, ensure_ascii=False)[:3000])"
```

## `.env`

| Variable | Meaning |
|---|---|
| `INFRAPULSE_API_URL` | Ingest API base URL |
| `INFRAPULSE_API_SECRET` | API key (`X-API-Key`) |
| `INFRAPULSE_SYSTEM_NAME` | Machine name shown in the dashboard |
| `INFRAPULSE_LOCATION` | Location shown in the dashboard |
| `INFRAPULSE_INTERVAL` | Seconds between reports (default 15) |

The InfraPulse agent reads only `/opt/infrapulse-agent/.env` and `INFRAPULSE_*` settings. The old ReformMed agent (`/opt/reformmed-agent`, `REFORMMED_*`) is a separate program: both can run on the same machine, each reporting to its own server, and neither reads the other's settings.
