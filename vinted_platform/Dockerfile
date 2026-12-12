# syntax=docker/dockerfile:1
# Atlas - free, self-hosted build (web app, REST API, MCP connector)
FROM python:3.12-slim AS base

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    VINTED_HOST=0.0.0.0 \
    VINTED_PORT=8780 \
    VINTED_MODE=selfhost \
    VINTED_DATA_DIR=/data \
    VINTED_DB_PATH=/data/atlas_oss.db \
    VINTED_MEDIA_DIR=/data/media \
    VINTED_BACKUP_DIR=/data/backups \
    VINTED_WEB_WORKERS=1 \
    VINTED_FORWARDED_ALLOW_IPS=127.0.0.1

WORKDIR /app

# Build-only tooling for wheels that need a compiler (kept out of the final layer)
RUN apt-get update \
    && apt-get install -y --no-install-recommends build-essential curl ca-certificates \
    && rm -rf /var/lib/apt/lists/*

COPY vinted_platform/requirements.txt /app/vinted_platform/requirements.txt
RUN pip install --no-cache-dir -r /app/vinted_platform/requirements.txt

COPY vinted_platform /app/vinted_platform

# Drop build tooling that is no longer needed at runtime
RUN apt-get purge -y --auto-remove build-essential \
    && rm -rf /var/lib/apt/lists/* /root/.cache

RUN mkdir -p /data /data/media /data/backups \
    && useradd --system --uid 10001 --home /app atlas \
    && chown -R atlas:atlas /app /data \
    && chmod 0750 /data /data/media /data/backups

USER atlas

VOLUME ["/data", "/data/media", "/data/backups"]
EXPOSE 8780

HEALTHCHECK --interval=30s --timeout=5s --start-period=15s --retries=3 \
    CMD python -c "import json, os, sys, urllib.request; p = os.environ.get('VINTED_PORT', '8780'); d = json.loads(urllib.request.urlopen(f'http://127.0.0.1:{p}/api/health', timeout=4).read()); sys.exit(0 if d.get('ok') and d.get('db_ok') else 1)"

CMD ["sh", "-c", "exec python -m uvicorn vinted_platform.app:app --host ${VINTED_HOST:-0.0.0.0} --port ${VINTED_PORT:-8780} --workers ${VINTED_WEB_WORKERS:-1} --proxy-headers --forwarded-allow-ips=${VINTED_FORWARDED_ALLOW_IPS:-127.0.0.1} --timeout-keep-alive 30 --limit-concurrency 512 --log-level info"]
