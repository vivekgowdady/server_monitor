# InfraPulse

Infrastructure monitoring for servers, CCTV / DVRs, databases, networks, cloud and backups.

The repo holds **two apps** that share one PostgreSQL / TimescaleDB database:

| | New platform (`platform/`) | Legacy app (repo root) |
|---|---|---|
| Stack | React + TypeScript (Vite) · FastAPI · Alembic | Flask + Jinja · asyncpg checker |
| Port | `PLATFORM_HTTP_PORT` (default 8080) | 5000 |
| Status | Where new work goes | Kept running until the platform takes over |

Agents (`agent/`, Python) send metrics to the ingest API (`server/main.py`, port 8000), which both apps read.

## Run it locally

```bash
cp .env.example .env            # fill in database + secrets
pip install -r requirements-dev.txt -r platform/backend/requirements-dev.txt
python platform/run_dev.py      # migrations, backend :8100, frontend :5173, ingest :8000
```

Open http://localhost:5173. The legacy app still runs with `python run_all.py`.

## Tests

```bash
python -m pytest -q tests                          # legacy app, ingest API, agent
cd platform/backend && python -m pytest -q         # platform backend (SQLite, no database needed)
cd platform/frontend && npm test && npm run typecheck
```

CI (`.github/workflows/ci.yml`) runs all of these, plus both Docker image builds, on every push and pull request.

## Deploy

`docker compose up -d --build` starts everything:

| Service | What it does |
|---|---|
| `api` | Agent ingest API (:8000) |
| `webapp` | Legacy Flask app (:5000) |
| `checker` | Legacy background checks and emails |
| `platform-api` | New backend; runs `alembic upgrade head` on start, listens on 127.0.0.1:8100 |
| `platform-web` | nginx serving the React build on `PLATFORM_HTTP_PORT` and proxying `/api` |

Set `PLATFORM_SECRET` and `PLATFORM_PUBLIC_URL` in `.env` (see `.env.example`). Put HTTPS in front
of `platform-web` (a reverse proxy or load balancer). Keep `SESSION_COOKIE_SECURE=1` there.

The **Deploy — InfraPulse** GitHub Action (manual) pulls, rebuilds, runs the legacy migrations
and waits for the platform's `/api/health`.

The Windows agent installer (`platform/backend/downloads/InfraPulseAgent.exe`) and the documentation
screenshots (`platform/frontend/public/docs/*.png`) are **not in git**. Copy them to the server; both
folders are mounted into the containers.

## Moving checks off the legacy checker

The legacy `checker` container still does server online / offline, DVR pings, DB Monitor and
data clean-up by default. To move them to the new platform:

1. In the new app, set up notification channels (Alerts → Channels).
2. Alerts → Delivery → turn on **Run checks in this app**. The legacy checker sees the setting
   within one cycle and stands by (its emails stop too).
3. Watch Alerts → Delivery → Readiness for "Checks: run here". Turn the switch off to hand back.

Once you're happy, the `webapp` and `checker` services can be removed from `docker-compose.yml`.

---

# Legacy app (Flask)

Replaces Grafana with a fully custom Flask web app integrated directly into the existing PostgreSQL + FastAPI stack.

## Architecture

```
                  ┌──────────────────────────────────────┐
                  │         Docker Compose Stack         │
                  │                                      │
  Agents ──────►  │  :8000  FastAPI (main.py)            │
  (metrics push)  │         ↕ PostgreSQL                 │
                  │                                      │
  Browser ──────► │  :5000  Flask Webapp (app.py)        │
                  │         • Login / session auth       │
                  │         • Home overview              │
                  │         • Server list + details      │
                  │         • User management (admin)    │
                  │         • Alert config + log         │
                  │                                      │
                  │  Checker (offline_checker.py)        │
                  │         • Reads alert config from DB │
                  │         • Sends emails               │
                  └──────────────────────────────────────┘
```

## Directory layout

```
webapp/
├── app.py                  ← Flask factory + entry point
├── db.py                   ← psycopg2 helpers + DB init
├── models.py               ← User model (Flask-Login)
├── alert_sender.py         ← Shared email helper
├── offline_checker.py      ← Daemon (reads alert config from DB)
├── requirements.txt
├── Dockerfile
├── docker-compose.yml      ← Full stack (replaces server/docker-compose.yml)
├── .env.example
├── blueprints/
│   ├── auth.py             ← /login, /logout
│   ├── home.py             ← / (overview)
│   ├── servers.py          ← /servers/, /servers/<name>
│   ├── users.py            ← /users/ (admin only)
│   ├── alerts.py           ← /alerts/
│   └── api.py              ← /api/* (AJAX)
└── templates/
    ├── base.html           ← Sidebar + navbar layout
    ├── login.html
    ├── home.html
    ├── servers.html
    ├── server_detail.html  ← Live charts + metrics
    ├── users.html
    ├── user_edit.html
    └── alerts.html
```

## Quick Start

1. Copy `server/main.py` stays where it is (agents still POST to :8000)
2. Place the `webapp/` folder alongside `server/`
3. Copy `.env.example` → `.env` and fill in values
4. Run:

```bash
cp webapp/.env.example .env
# edit .env
docker compose -f webapp/docker-compose.yml --env-file .env up -d
```

5. Open `http://YOUR_IP:5000`
6. Login: **admin / admin123** → change password immediately

## Roles

| Role  | Permissions |
|-------|-------------|
| Admin | Everything: all servers, users, alert config |
| User  | View-only on selected servers + alerts log |

Admins create users and assign which servers each user can see via the Users page.

## Alert Configuration

All alert thresholds (CPU %, RAM %, disk %, temp °C) and recipient emails are managed
from the **Alerts** page in the webapp — no need to edit `.env` or restart containers.

Changes take effect within one check cycle (default: 15 seconds).

## Keeping the existing checker

The `offline_checker.py` in this webapp replaces the original one. Key differences:
- Reads all thresholds + recipients from the `alert_config` DB table (set via webapp)
- Logs every alert to `alert_log` table (visible in webapp)
- Falls back to `ALERT_TO` env var if no emails configured in DB
