# Contributing to InfraPulse

Thank you for helping improve InfraPulse!

## Development setup

1. Fork this repository and clone your fork.
2. Follow **Run it locally** in [README.md](README.md). Use a database of your own: starting the
   app applies migrations to whatever database `.env` names.
3. Create a branch for your change: `git checkout -b fix/short-description`

New work goes in `platform/`, `server/` and `agent/`. The Flask app in the repo root is the older
version and only gets fixes.

## Run the tests before submitting

None of these need a database.

```bash
# Backend
cd platform/backend && python -m pytest -q

# Frontend
cd platform/frontend && npm run typecheck && npm test && npm run build

# Ingest API and agent (from the repo root)
python -m pyflakes *.py blueprints agent server
python -m pytest -q tests
```

CI runs the same checks on every pull request.

## Pull requests

1. Keep each pull request to one feature or fix.
2. Add or update tests when you change backend, agent or frontend logic.
3. Database changes need an Alembic migration in `platform/backend/migrations/versions`, committed
   together with the code that uses it.
4. Never commit `.env`, keys, or real server names, addresses or screenshots of real systems.
5. Open the pull request against `main` and say what changed and how you tested it.

Security problems: please don't open an issue, see [SECURITY.md](SECURITY.md).

By contributing you agree that your work is released under the [MIT License](LICENSE).
