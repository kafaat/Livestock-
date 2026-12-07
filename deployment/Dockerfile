# The tag and registry digest have not been independently verified in this host.
# A controlled release must resolve and approve an immutable digest before build.
ARG PYTHON_BASE_IMAGE=python:3.12-slim-bookworm
FROM ${PYTHON_BASE_IMAGE}

ARG SERVICE
RUN case "$SERVICE" in access|herd|operations|web) ;; *) echo "SERVICE must be access, herd, operations or web" >&2; exit 2 ;; esac

ENV SERVICE=${SERVICE} \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    UVICORN_HOST=0.0.0.0 \
    PORT=8000

WORKDIR /app
COPY requirements.in requirements.lock ./
RUN python -m pip install --no-cache-dir --disable-pip-version-check -r requirements.lock

COPY common ./common
COPY services ./services
COPY runtime.py cli.py ./
COPY deployment/healthcheck.py ./deployment/healthcheck.py

# Docker initializes a new named volume from this owned directory, including its
# UID/GID and mode. Existing incompatible volumes require an explicit migration.
RUN mkdir -p /data && chown 1000:1000 /data && chmod 0700 /data
USER 1000:1000

HEALTHCHECK --interval=10s --timeout=6s --start-period=20s --retries=5 \
    CMD ["python", "/app/deployment/healthcheck.py"]

CMD ["python", "-m", "runtime"]
