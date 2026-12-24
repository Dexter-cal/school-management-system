Deployment and Portability Guide

This repo is set up to deploy on Render (one-click Blueprint), Docker Compose on a small VPS, Railway/DigitalOcean/Fly/Heroku-style platforms, or a normal VPS.

For the full provider-neutral guide — env var table, backups/restore, first-run checklist — see `DEPLOYMENT.md`.

Quick production checklist:

- Set `SECRET_KEY` in the provider secret manager (50+ random chars).
- Set `DEBUG=False`.
- Use PostgreSQL and set `DATABASE_URL` (`DB_SSL_REQUIRE=True` for hosted providers).
- Set `ALLOWED_HOSTS` to the real domain.
- Set `CSRF_TRUSTED_ORIGINS` to the scheme-qualified HTTPS domain(s) — logins fail CSRF checks without it.
- Set `MOBILE_CALLBACK_SECRET` and configure the same value with the MTN/Airtel callback URLs.
- Configure persistent media storage before storing real school documents/photos (Render free plan media is ephemeral).
- Run migrations and collect static files before serving traffic (`deploy-start.sh` does both unless `SKIP_*` is set).
- Verify `GET /healthz/` returns `{"status":"ok"}`; Docker/Render health checks use it.
- Create the first superadmin via `BOOTSTRAP_SUPERADMIN=True` (+ username/password/email), then turn the flag back off.

Universal start command:

```bash
cd school-management-system
sh deploy-start.sh
```

The same startup script is used by Docker (`Dockerfile` CMD), Procfile-based hosts, and Render blueprint deploys. It runs migrations + `collectstatic`, optionally bootstraps the superadmin, then launches `gunicorn bjs_management.wsgi:application` on `$PORT` with `$WEB_CONCURRENCY` workers.

Local Docker test:

```bash
docker compose up --build
```

The web container runs as non-root and includes a `HEALTHCHECK` against `/healthz/`; the `db` container is health-checked with `pg_isready`.

Database switching:

- Local SQLite development: `DEBUG=True` and leave `DATABASE_URL` empty.
- Hosted PostgreSQL: set `DATABASE_URL=postgresql://...`, `DEBUG=False`, and usually `DB_SSL_REQUIRE=True`.
- Local Docker PostgreSQL: use the `docker-compose.yml` defaults.

For real school data, use paid/persistent PostgreSQL with backups (`python manage.py backup_database`; restore steps in `DEPLOYMENT.md`). Free databases and temporary disks are useful for testing only.
