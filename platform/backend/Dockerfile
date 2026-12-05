# InfraPulse platform backend (FastAPI).
# Build from the repo root, because the backend serves the agent files in agent/:
#   docker build -f platform/backend/Dockerfile .
# Layout inside the image mirrors the repo, so app.core.config.REPO_ROOT is /srv.
FROM python:3.12-slim

ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1

# traceroute / ping for Network → SNMP & discovery
RUN apt-get update \
 && apt-get install -y --no-install-recommends iputils-ping traceroute \
 && rm -rf /var/lib/apt/lists/*

WORKDIR /srv/platform/backend
COPY platform/backend/requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY agent /srv/agent
COPY platform/backend /srv/platform/backend

RUN useradd --system --uid 10001 --no-create-home app \
 && mkdir -p /srv/platform/backend/downloads && chown app /srv/platform/backend/downloads
USER app

EXPOSE 8100

# Migrations first, then the API. One worker: the sign-in rate limiter is in
# memory. Listens on 127.0.0.1 only; nginx (platform-web) is the way in and the
# only proxy whose X-Forwarded-For is trusted.
CMD ["sh", "-c", "alembic upgrade head && exec uvicorn app.main:app --host 127.0.0.1 --port ${PLATFORM_BACKEND_PORT:-8100} --workers 1 --proxy-headers --forwarded-allow-ips 127.0.0.1"]
