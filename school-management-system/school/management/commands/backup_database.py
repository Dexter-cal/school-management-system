"""
Database + media backup command for small deployments.

Usage:
    python manage.py backup_database                 # db + media into ./backups/
    python manage.py backup_database --skip-media    # database only
    python manage.py backup_database --output-dir /path/to/backups

- SQLite: a consistent online copy via the sqlite3 backup API (safe while the
  app is running; WAL/-shm sidecar files are handled automatically).
- PostgreSQL: runs `pg_dump` if it is on PATH, otherwise prints the exact
  command to run yourself (hosted providers usually expose this via pg_dump).

Restore steps are documented in docs/DEPLOYMENT.md (Backups section) and are
printed after every backup.
"""

import os
import shutil
import sqlite3
import subprocess
import tarfile
from datetime import datetime
from pathlib import Path

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from django.db import connections


class Command(BaseCommand):
    help = "Back up the database (SQLite copy or PostgreSQL pg_dump) and the media directory."

    def add_arguments(self, parser):
        parser.add_argument(
            "--output-dir",
            default=str(Path(settings.BASE_DIR) / "backups"),
            help="Directory to write backups into (default: <project>/backups).",
        )
        parser.add_argument(
            "--skip-media",
            action="store_true",
            help="Do not archive the media/ directory.",
        )

    def handle(self, *args, **options):
        output_dir = Path(options["output_dir"]).expanduser().resolve()
        output_dir.mkdir(parents=True, exist_ok=True)
        stamp = datetime.now().strftime("%Y%m%d-%H%M%S")

        db_settings = settings.DATABASES["default"]
        engine = db_settings["ENGINE"]

        if engine.endswith("sqlite3"):
            backup_path = self._backup_sqlite(db_settings["NAME"], output_dir, stamp)
        elif engine.endswith("postgresql"):
            backup_path = self._backup_postgres(db_settings, output_dir, stamp)
        else:
            raise CommandError(f"Unsupported database engine: {engine}")

        media_path = None
        if not options["skip_media"]:
            media_path = self._archive_media(settings.MEDIA_ROOT, output_dir, stamp)

        self.stdout.write(self.style.SUCCESS("Backup complete."))
        self.stdout.write(f"  Database backup : {backup_path}")
        if media_path:
            self.stdout.write(f"  Media archive   : {media_path}")

        self.stdout.write("")
        self.stdout.write("Restore steps (see docs/DEPLOYMENT.md for full details):")
        if engine.endswith("sqlite3"):
            self.stdout.write(
                "  1. Stop the app (or at least writers). 2. Copy the backup over "
                "the live db file. 3. Remove any -wal/-shm files next to it. 4. Start the app."
            )
        else:
            self.stdout.write(
                "  1. Create/empty the target database. 2. "
                f"psql \"$DATABASE_URL\" < {backup_path.name} 3. Start the app."
            )

    # ------------------------------------------------------------------
    def _backup_sqlite(self, db_name, output_dir: Path, stamp: str) -> Path:
        target = output_dir / f"db-{stamp}.sqlite3"
        src_conn = connections["default"]
        raw = src_conn.connection  # underlying sqlite3 connection (ensure open)
        if raw is None:
            raw = sqlite3.connect(str(db_name))
            should_close = True
        else:
            should_close = False
        try:
            with sqlite3.connect(str(target)) as dst:
                raw.backup(dst)
        finally:
            if should_close:
                raw.close()
        return target

    def _backup_postgres(self, db_settings: dict, output_dir: Path, stamp: str) -> Path:
        target = output_dir / f"db-{stamp}.sql"
        env = os.environ.copy()
        if db_settings.get("PASSWORD"):
            env["PGPASSWORD"] = db_settings["PASSWORD"]
        cmd = [
            "pg_dump",
            "--no-owner",
            "--no-privileges",
            "--format=plain",
            "--file", str(target),
            "-h", db_settings.get("HOST") or "localhost",
            "-p", str(db_settings.get("PORT") or 5432),
            "-U", db_settings.get("USER") or "postgres",
            db_settings.get("NAME") or "postgres",
        ]
        if shutil.which("pg_dump"):
            self.stdout.write("Running pg_dump...")
            subprocess.run(cmd, env=env, check=True)
        else:
            self.stdout.write(self.style.WARNING(
                "pg_dump is not installed locally. Run this on a machine with "
                "pg_dump (or in the db container) to create the backup:"
            ))
            self.stdout.write("  " + " ".join(cmd))
            self.stdout.write(
                "  Hint: docker compose exec db pg_dump --no-owner --no-privileges "
                "-U bjsuser bjsdb > backups/db.sql"
            )
        return target

    def _archive_media(self, media_root, output_dir: Path, stamp: str) -> Path | None:
        media_root = Path(media_root)
        if not media_root.exists() or not any(media_root.iterdir()):
            self.stdout.write("No media files found; skipping media archive.")
            return None
        target = output_dir / f"media-{stamp}.tar.gz"
        with tarfile.open(target, "w:gz") as tar:
            tar.add(media_root, arcname="media")
        return target
