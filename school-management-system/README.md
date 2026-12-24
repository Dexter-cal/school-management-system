# Bitende Junior School Management System

Django 6 + Django REST Framework backend serving a single-page app
(`school/static/school/js/app.js`) with whitenoise. Covers students, teachers,
classes, attendance, timetable, grading/report cards, invoices and payments
(including MTN/Airtel mobile-money callbacks), communication (email/SMS), and
staff payroll.

## Repository layout

- `school-management-system/` — the Django project (`manage.py`, settings at `bjs_management/settings.py`, app in `school/`)
- `Dockerfile`, `docker-compose.yml`, `render.yaml`, `Procfile`, `deploy-start.sh` (in `school-management-system/`) — deployment stack
- `.env.example` — annotated template of every environment variable
- `docs/DEPLOYMENT.md` — full deployment guide (Render, Docker Compose, VPS), env var table, backups/restore, first-run checklist
- `docs/README_DEPLOY.md` — short deployment checklist

## Quick start (development)

```bash
cd school-management-system
python3.12 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
sh start.sh            # or: python setup_env.py && python manage.py runserver
```

Dev defaults: `DEBUG=True`, local `db.sqlite3`, console email backend. A local `.env` next to `manage.py` is picked up automatically (never commit it).

## Tests

```bash
cd school-management-system
python manage.py test
```

## Production

The deploy targets are Render (one-click `render.yaml`), Docker Compose on a VPS, or any PaaS that runs `deploy-start.sh`. Production is environment-driven (`DEBUG=False` enables HSTS, HTTPS-only cookies, SSL redirect, compressed manifest static files) and refuses to boot without a real `SECRET_KEY` and `DATABASE_URL`.

- Health probe: `GET /healthz/` (unauthenticated, returns JSON 200 / 503)
- Full instructions, env var table, backups/restore, and the first-run checklist: **[docs/DEPLOYMENT.md](docs/DEPLOYMENT.md)**

## Data safety

- `db.sqlite3`, `media/`, `debug.log`, `backups/`, `staticfiles/` are gitignored.
- Backups: `python manage.py backup_database` (SQLite online copy or `pg_dump`, plus a media archive) — see [docs/DEPLOYMENT.md](docs/DEPLOYMENT.md).
- Demo seeding is blocked while `DEBUG=False` (`ALLOW_DEMO_SEED_IN_PRODUCTION`).
