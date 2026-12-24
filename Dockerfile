FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

WORKDIR /app

# Install system dependencies for common Python packages
RUN apt-get update && apt-get install -y --no-install-recommends \
    build-essential \
    libpq-dev \
    && rm -rf /var/lib/apt/lists/*


# Copy requirements.txt from the correct subdirectory
COPY school-management-system/requirements.txt /app/requirements.txt
RUN pip install --upgrade pip && pip install -r /app/requirements.txt

# Copy project
COPY . /app

# Set working dir to the django project folder
WORKDIR /app/school-management-system

# Run as an unprivileged user; only media/, staticfiles/ and (optionally)
# db.sqlite3 need write access at runtime.
RUN useradd --create-home --uid 1001 django \
    && mkdir -p media staticfiles \
    && chown -R django:django /app

USER django

ENV PORT=8000 \
    WEB_CONCURRENCY=3
EXPOSE 8000

# Probe the unauthenticated /healthz/ endpoint (app + database check).
HEALTHCHECK --interval=30s --timeout=5s --start-period=40s --retries=3 \
    CMD python -c "import os, urllib.request, sys; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:' + os.environ.get('PORT', '8000') + '/healthz/', timeout=4).status == 200 else 1)" || exit 1

CMD ["sh", "deploy-start.sh"]
