# InfraPulse

InfraPulse monitors an organisation's IT estate from one place: servers, databases, CCTV / DVRs,
network devices, applications, cloud accounts and backups. It turns problems into incidents and
tickets, tells the right person, and keeps the history for reports.

![InfraPulse home dashboard](platform/frontend/public/docs/home.jpg)

<details>
<summary>More screenshots: topology, server details, incidents</summary>

![Topology map](platform/frontend/public/docs/topology.jpg)
![Server details](platform/frontend/public/docs/server-detail.jpg)
![Incidents](platform/frontend/public/docs/incidents.jpg)

</details>

## What it does

| Area | Pages |
|---|---|
| **General** | Home dashboard, Incidents (with ticketing), Servers, DB Monitor, Reports, Alerts |
| **Operations** | On-call rotations, Automation (admin-approved restarts) |
| **Infrastructure** | Database health (PostgreSQL, MySQL, MariaDB, MongoDB, Redis, SQL Server, Oracle), CCTV / DVR, virtual machines, cloud resources (AWS, Azure, GCP), hardware inventory |
| **Network** | Endpoint checks (HTTP, TCP, SSL, RTSP), network devices, VPN tunnels, SNMP & discovery, Topology map with traffic, Network diagram editor |
| **Applications** | PM2, Docker, services (systemd / Windows), processes, traces (OpenTelemetry) |
| **Insights** | Disk forecast, logs, AI review, SQL terminal, security, audit log, backups, scheduled reports, analytics, SLOs |
| **Admin** | Users, roles and permissions, settings, two-step sign-in |

The app also works on phones as an installable web app (PWA) with push notifications.
How each page works is in the in-app **Documentation** page.

## How it fits together

```
 Agents (Linux / Windows) ──► Ingest API  :8000  (server/main.py)
                                   │
                                   ▼
                         PostgreSQL / TimescaleDB
                                   ▲
 Browser ──► Web app (React) ──► Backend API :8100 (FastAPI, platform/backend)
```

| Folder | What's in it |
|---|---|
| `platform/frontend` | Web app: React + TypeScript, Vite, ECharts |
| `platform/backend` | Backend API: FastAPI, SQLAlchemy, Alembic migrations, background checks |
| `server` | Ingest API that agents send metrics to |
| `agent` | Python agent for Linux, and the Windows agent build — see [agent/README.md](agent/README.md) |
| `.github/workflows` | CI, manual deploy, Windows agent build |

## Run it locally

Needs Python 3.12, Node 20 and a PostgreSQL database.

```bash
cp .env.example .env            # fill in the database and secrets
pip install -r requirements-dev.txt -r platform/backend/requirements-dev.txt
cd platform/frontend && npm install && cd ../..
python platform/run_dev.py      # migrations, then backend :8100, web app :5173, ingest :8000
```

Open http://localhost:5173.

The first start also downloads the editor behind **Network → Network diagram** (14 MB; `PLATFORM_DIAGRAM_EDITOR=0` skips it):
[homelab-diagram](https://github.com/Goblinmine/homelab-diagram) by Goblinmine, MIT. The Docker image includes it.

### First sign-in

On first start an admin user `admin` is created with the password from `ADMIN_INITIAL_PASSWORD`
in `.env`, or a random one printed in the log if that is empty. Change it after signing in.

Lost the password? `python platform/reset_admin.py` sets a new one (`--list` shows all users).

## Configuration

Everything is in `.env` (see `.env.example` for the full list). The main settings:

| Setting | Purpose |
|---|---|
| `POSTGRES_*` | Database connection |
| `API_SECRET` | Shared secret agents use to send data |
| `PLATFORM_SECRET` | Signs sign-in sessions (64 hex characters) |
| `PLATFORM_PUBLIC_URL` | Address people and agents use to reach InfraPulse |
| `PLATFORM_AGENT_URL` | Where agents send data, if different from the public URL |
| `PLATFORM_HTTP_PORT` / `PLATFORM_BACKEND_PORT` / `API_PORT` | Web, backend and ingest ports (8080 / 8100 / 8000) |
| `SESSION_COOKIE_SECURE` | Keep `1` behind HTTPS; `0` only for plain-http local testing |
| `SETTINGS_ENCRYPTION_KEY` | Encrypts stored credentials (SMTP, cloud keys) |
| `GMAIL_USER` / `GMAIL_APP_PASS` | Email sending |
| `GEMINI_API_KEY` | AI review (optional) |
| `PLATFORM_NETFLOW` | Turn on the NetFlow collector for the traffic map (optional) |

Notification channels, alert rules, ticket teams and most other options are set inside the app.

## Tests

```bash
cd platform/backend && python -m pytest -q          # backend (SQLite, no database needed)
cd platform/frontend && npm test && npm run typecheck
python -m pytest -q tests                           # ingest API and agent
```

CI (`.github/workflows/ci.yml`) runs all of these, plus the Docker image builds, on every push and pull request.

## Deploy

### With Docker

```bash
docker compose -f docker-compose.infrapulse.yml up -d --build
```

This starts the ingest API, `platform-api` (runs `alembic upgrade head`, then listens on
127.0.0.1:8100) and `platform-web` (nginx serving the web app on `PLATFORM_HTTP_PORT` and proxying
`/api`). It has its own containers and volume and uses the database named in `.env`, so it can run
beside other apps on the same server.

### Without Docker

Run `python platform/run_dev.py` under a process manager such as pm2. Use this **or** Docker, not
both: they use the same ports.

### Production checklist

- Set `PLATFORM_SECRET` and `PLATFORM_PUBLIC_URL`.
- Put HTTPS in front of the web app (reverse proxy or load balancer) and keep `SESSION_COOKIE_SECURE=1`.
- Open the ingest port (`API_PORT`) on the firewall for the agents.
- The Windows agent installer is **not in git**: Linux servers download it from this repo's
  `windows-agent` release at startup (`AGENT_WINDOWS_RELEASE` in `.env`).
- Back up `platform/backend/.agent_update_key`: it signs agent updates, and agents reject updates signed with any other key.

The **Deploy — InfraPulse** GitHub Action (run manually) pulls, rebuilds and waits for `/api/health`.

## Agents

Install an agent on each machine to send metrics, logs, services, inventory and security data.
The **Agents** page gives the install command for each platform.

- **Linux:** Python agent installed under `/opt/infrapulse-agent`.
- **Windows:** `InfraPulseAgent.exe`, built by the **Windows agent — build** GitHub Action.

Agents can be updated from the app with signed updates; each update self-tests and rolls back on
failure. Details in [agent/README.md](agent/README.md).

## Checks handover

Server online / offline, DVR pings, DB Monitor and data clean-up run in InfraPulse once
**Alerts → Delivery → Run checks in this app** is on. Set up notification channels first
(Alerts → Channels), then watch **Alerts → Delivery → Readiness** for "Checks: run here".

## Contributing

Bug reports, ideas and pull requests are welcome: see [CONTRIBUTING.md](CONTRIBUTING.md).
Report security problems privately, as described in [SECURITY.md](SECURITY.md).

## License

[MIT](LICENSE). Copyright © 2026 Vivek Dummi ([@vivekgowdady](https://github.com/vivekgowdady)), the sole owner of this project.
