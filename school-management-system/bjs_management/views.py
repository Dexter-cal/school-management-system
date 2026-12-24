"""Lightweight operational views (no DB writes, safe for health checks)."""

from django.db import connections
from django.http import JsonResponse


def healthz(request):
    """
    Unauthenticated readiness probe for Docker/Render/VPS health checks.

    Returns 200 with JSON when the app can serve traffic and the default
    database accepts a trivial read query; 503 when the database is
    unreachable. Performs no writes, so it is safe to call as often as the
    platform likes.
    """
    database_ok = True
    try:
        with connections["default"].cursor() as cursor:
            cursor.execute("SELECT 1")
            cursor.fetchone()
    except Exception:
        database_ok = False

    payload = {
        "status": "ok" if database_ok else "degraded",
        "database": "ok" if database_ok else "error",
    }
    return JsonResponse(payload, status=200 if database_ok else 503)
