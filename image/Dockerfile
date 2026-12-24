# Floating tag on purpose: the weekly rebuild picks up base image security fixes.
FROM python:3.14-slim

RUN apt-get update \
    && apt-get install -y --no-install-recommends tzdata \
    && rm -rf /var/lib/apt/lists/*

COPY app/ /app/

ENV PYTHONUNBUFFERED=1 \
    CONFIG_FILE=/config/config.json \
    DATA_DIR=/data \
    SYNC_INTERVAL=3600 \
    WEB_GID=101

HEALTHCHECK --interval=60s --timeout=5s --start-period=20s --retries=3 \
    CMD ["python3", "/app/healthcheck.py"]

CMD ["python3", "/app/sync.py"]
