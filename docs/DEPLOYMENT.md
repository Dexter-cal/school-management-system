# Deployment Guide

This project deploys as a Django-served SPA. The realistic targets are:

1. **Render (one-click Blueprint)** — `render.yaml` at the repo root.
2. **Docker Compose on a small VPS** — `Dockerfile` + `docker-compose.yml` at the repo root.
3. **Manual VPS / any PaaS** — any host that can set environment variables and run `deploy-start.sh`.

Everything is driven by environment variables; there are no host-specific code paths. SQLite remains acceptable for this small school, but hosted Postgres is recommended when running on Render (ephemeral disks) or a VPS with a single container.

The main rule is simple: set environment variables, install `school-management-system/requirements.txt`, then run `school-management-system/deploy-start.sh`.

---

## Required Environment Variables

| Variable | Required | Example / Default | Purpose |
| --- | --- | --- | --- |
| `SECRET_KEY` | **Yes in production** | long random string (50+ chars) | Signs sessions/CSRF/tokens. A dev fallback exists but starting with `DEBUG=False` without a real key **refuses to boot**. |
| `DEBUG` | Yes | `False` in production, `True` locally | Enables production security defaults automatically when `False`. |
| `ALLOWED_HOSTS` | **Yes in production** | `yourdomain.com,www.yourdomain.com` or `.onrender.com` | Comma-separated hosts. |
| `DATABASE_URL` | **Yes when `DEBUG=False`** (unless `ALLOW_SQLITE_IN_PRODUCTION=True`) | `postgresql://user:pass@host:5432/db` | Parsed via `dj-database-url`. Also accepts `sqlite:////abs/path/db.sqlite3`. |
| `CSRF_TRUSTED_ORIGINS` | **Yes in production** | `https://yourdomain.com` | Scheme-qualified origins allowed to POST forms/APIs. Without it, logins from the domain fail CSRF checks. |
| `MOBILE_CALLBACK_SECRET` | Recommended | random string | Shared secret required on unauthenticated MTN/Airtel money callbacks (`?secret=` or `X-Callback-Secret` header); can also be set per credential in `API Credentials > extra fields`. |
| `DB_SSL_REQUIRE` | Optional | `True` for hosted Postgres, `False` for local Docker | Forces SSL on the DB connection. |
| `DB_CONN_MAX_AGE` | Optional | `600` | Persistent DB connection seconds. |
| `ALLOW_SQLITE_IN_PRODUCTION` | Optional | `False` | Only set `True` for a temporary hosted-SQLite test. |

Optional integration variables: `DEFAULT_FROM_EMAIL`, `EMAIL_HOST`, `EMAIL_PORT`, `EMAIL_USE_TLS`, `EMAIL_HOST_USER`, `EMAIL_HOST_PASSWORD`, `TWILIO_ACCOUNT_SID`, `TWILIO_AUTH_TOKEN`, `TWILIO_PHONE_NUMBER`, `GOOGLE_CLIENT_ID`, `GOOGLE_CLIENT_SECRET`, `CORS_ALLOWED_ORIGINS`, `USE_S3` + `AWS_*` (requires uncommenting `django-storages` in requirements.txt). See `.env.example` for the full annotated list.

### Server/runtime variables (used by the Dockerfile and deploy scripts)

| Variable | Default | Purpose |
| --- | --- | --- |
| `PORT` | `8000` | Gunicorn bind port. |
| `WEB_CONCURRENCY` | `3` | Gunicorn workers. |
| `SKIP_MIGRATIONS` | `False` | Skip `migrate` at container start. |
| `SKIP_COLLECTSTATIC` | `False` | Skip `collectstatic` at container start. |
| `LOG_TO_FILE` | `False` in production | Also write `debug.log` next to `manage.py` (production logs go to stdout by default). |
| `SECURE_SSL_REDIRECT` | `True` when `DEBUG=False` | Redirect HTTP → HTTPS. Set `False` behind a proxy that already does it. |
| `SECURE_HSTS_SECONDS` | `31536000` when `DEBUG=False` | HSTS max-age. |
| `SECURE_HSTS_INCLUDE_SUBDOMAINS` | `True` when `DEBUG=False` | HSTS subdomains. |
| `SECURE_HSTS_PRELOAD` | `True` when `DEBUG=False` | HSTS preload-ready. |
| `SESSION_COOKIE_SECURE` / `CSRF_COOKIE_SECURE` | `True` when `DEBUG=False` | Override only if you must serve plain HTTP. |
| `BOOTSTRAP_SUPERADMIN` | `False` | `True` + credentials below creates the first super admin on boot. |
| `BOOTSTRAP_SUPERADMIN_USERNAME` / `_PASSWORD` / `_EMAIL` | — | Credentials for the bootstrap superadmin. **Disable the flag after first run.** |

---

## 1. Render — one-click Blueprint

1. Push this repo to GitHub, then in Render: **New → Blueprint**, select the repo. `render.yaml` creates the web service + a free Postgres database.
2. Render auto-generates `SECRET_KEY` and `MOBILE_CALLBACK_SECRET` (`generateValue: true`); you only fill in `CSRF_TRUSTED_ORIGINS` (e.g. `https://<your-service>.onrender.com`) when the blueprint is applied.
3. Health checks use **`/healthz/`** (`healthCheckPath`), so deploys only complete when the app + DB respond.
4. After the first deploy, log in via the bootstrap superadmin (below) or create staff from Django admin.
5. For real media persistence, upgrade to a paid plan and uncomment the `disk:` block in `render.yaml` (free plans lose uploaded media on redeploy).

Manual Render deploy: create a Postgres instance, copy its connection string into `DATABASE_URL` on the web service, set `SECRET_KEY`, `DEBUG=False`, `ALLOWED_HOSTS`, `CSRF_TRUSTED_ORIGINS`, `DB_SSL_REQUIRE=True`, then redeploy.

## 2. Docker Compose on a VPS

```bash
# on the VPS, from the repo root:
cp .env.example .env      # edit: DEBUG=False, SECRET_KEY, ALLOWED_HOSTS,
                          # CSRF_TRUSTED_ORIGINS, MOBILE_CALLBACK_SECRET
docker compose up -d --build
```

- Compose runs Postgres 15 (`db` service, health-checked with `pg_isready`) and the Django image (`web`), which runs migrations + collectstatic + gunicorn via `deploy-start.sh` (honours `SKIP_MIGRATIONS`/`SKIP_COLLECTSTATIC`).
- The web container runs as **non-root user `django`** and has a Docker `HEALTHCHECK` hitting `http://127.0.0.1:$PORT/healthz/`.
- `media_data` volume persists uploads; `postgres_data` persists the DB.
- Put a TLS reverse proxy (Caddy/nginx/Traefik) in front and point `CSRF_TRUSTED_ORIGINS`/`ALLOWED_HOSTS` at your domain.

## 3. Manual VPS (no Docker)

```bash
python3.12 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt        # repo root; includes school-management-system/requirements.txt
cd school-management-system
# export the env vars from the table above (or use a .env next to manage.py)
python manage.py check --deploy        # should report 0 issues
sh deploy-start.sh                     # migrate + collectstatic + gunicorn on $PORT
```

For systemd, run `deploy-start.sh` under `Restart=always` with `Environment=` lines or an `EnvironmentFile`. Front it with nginx → gunicorn (or serve HTTPS directly with Caddy).

---

## Health endpoint

`GET /healthz/` — unauthenticated, no DB writes. Returns `200 {"status":"ok","database":"ok"}` or `503 {"status":"degraded","database":"error"}` when the database is unreachable. Wired into: Dockerfile `HEALTHCHECK`, `docker-compose.yml` web healthcheck, and `render.yaml` `healthCheckPath`.

## Static files

`whitenoise` serves static files; when `DEBUG=False` the `CompressedManifestStaticFilesStorage` generates `staticfiles/staticfiles.json` (far-future cache headers, hashed names). `deploy-start.sh` runs `collectstatic` on every boot unless `SKIP_COLLECTSTATIC=True`. `STATIC_ROOT` is `school-management-system/staticfiles/` and is gitignored.

## Bootstrap superadmin (first run)

Set once, on an empty database:

```env
BOOTSTRAP_SUPERADMIN=True
BOOTSTRAP_SUPERADMIN_USERNAME=admin
BOOTSTRAP_SUPERADMIN_PASSWORD=<strong unique password>
BOOTSTRAP_SUPERADMIN_EMAIL=admin@yourdomain.com
```

`deploy-start.sh` calls `python manage.py bootstrap_superadmin` on boot. **Then set `BOOTSTRAP_SUPERADMIN=False`** and rotate the password from the UI/admin.

## Backups & restore

Built-in command (safe online SQLite copy via the sqlite3 backup API; `pg_dump` for Postgres):

```bash
cd school-management-system
python manage.py backup_database                       # db + media -> backups/
python manage.py backup_database --skip-media
python manage.py backup_database --output-dir /secure/disk
```

Output files: `backups/db-<timestamp>.sqlite3` (SQLite) or `backups/db-<timestamp>.sql` (Postgres), plus `backups/media-<timestamp>.tar.gz`. `backups/` is gitignored.

**Restore — SQLite:**

1. Stop the app (or pause writers).
2. `cp backups/db-<timestamp>.sqlite3 school-management-system/db.sqlite3`
3. Delete any `db.sqlite3-wal` / `db.sqlite3-shm` next to it.
4. Start the app.

**Restore — Postgres:**

```bash
psql "$DATABASE_URL" < backups/db-<timestamp>.sql
# or on Docker: docker compose exec -T db psql -U bjsuser -d bjsdb < backups/db-<timestamp>.sql
tar -xzf backups/media-<timestamp>.tar.gz -C school-management-system/   # restores media/
```

Schedule the command from cron/systemd timers on a VPS, or run it ad hoc before risky operations. Keep at least one backup copy off the server.

## Switching Databases

- Local SQLite development: `DEBUG=True`, leave `DATABASE_URL` empty.
- Hosted Postgres: `DEBUG=False`, `DATABASE_URL=postgresql://...`, `DB_SSL_REQUIRE=True`.
- Local Docker Postgres: `docker compose up` defaults (`DB_SSL_REQUIRE=False`).

## First-run checklist

- [ ] `SECRET_KEY` set (50+ random chars) — `python -c "import secrets; print(secrets.token_urlsafe(50))"`
- [ ] `DEBUG=False`, `ALLOWED_HOSTS` and `CSRF_TRUSTED_ORIGINS` set to the real HTTPS domain(s)
- [ ] `DATABASE_URL` points at hosted Postgres (`DB_SSL_REQUIRE=True`) — or `ALLOW_SQLITE_IN_PRODUCTION=True` for a temporary test only
- [ ] `MOBILE_CALLBACK_SECRET` set and configured with the mobile-money provider callbacks
- [ ] `python manage.py check --deploy` reports **0 issues**
- [ ] `https://<domain>/healthz/` returns `{"status":"ok"}`
- [ ] HTTPS works (HSTS + SSL redirect active; cookies are Secure in production)
- [ ] Superadmin created via bootstrap or Django admin, then `BOOTSTRAP_SUPERADMIN=False`
- [ ] Backup scheduled (`backup_database`) and restore path tested once
- [ ] Media persistence confirmed (Render paid disk / Docker `media_data` volume / S3)
