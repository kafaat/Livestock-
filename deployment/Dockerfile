ARG PYTHON_BASE_IMAGE=python:3.12-slim-bookworm@sha256:44cf1793efa7c7a476bb0f2cff81443f4a072c90c1cb127e2924933daa3e8c64
FROM ${PYTHON_BASE_IMAGE}

ARG SERVICE
RUN case "$SERVICE" in access|herd|operations|web|tracking|economics|adapter) ;; *) echo "Unknown service" >&2; exit 2 ;; esac

ENV SERVICE=${SERVICE} \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    UVICORN_HOST=0.0.0.0 \
    PORT=8000

WORKDIR /app
COPY requirements.in requirements.lock ./
COPY deployment/requirements-v6.lock ./deployment/requirements-v6.lock
RUN python -m pip install --no-cache-dir --disable-pip-version-check -r requirements.lock -r deployment/requirements-v6.lock

COPY common ./common
COPY services ./services
COPY runtime.py cli.py ./
COPY deployment/healthcheck.py ./deployment/healthcheck.py
COPY deployment/postgres ./deployment/postgres
COPY deployment/migrations ./deployment/migrations
COPY tools ./tools

# Docker initializes a new named volume from this owned directory, including its
# UID/GID and mode. Existing incompatible volumes require an explicit migration.
RUN mkdir -p /data && chown 1000:1000 /data && chmod 0700 /data
USER 1000:1000

HEALTHCHECK --interval=10s --timeout=6s --start-period=20s --retries=5 \
    CMD ["python", "/app/deployment/healthcheck.py"]

CMD ["python", "-m", "runtime"]
