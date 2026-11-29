# syntax=docker/dockerfile:1

ARG PYTHON_IMAGE=python:3.12-slim

# ---------------------------------------------------------------- builder
# Runtime dependencies only, installed into a self-contained virtualenv.
FROM ${PYTHON_IMAGE} AS builder
ENV PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    PYTHONDONTWRITEBYTECODE=1
RUN python -m venv /opt/venv
ENV PATH="/opt/venv/bin:$PATH"
WORKDIR /src
COPY requirements.txt .
RUN pip install -r requirements.txt

# ---------------------------------------------------------------- test
# `docker build --target test .` runs the suite on Python 3.12.
# Dev dependencies live only in this stage, never in the runtime image.
FROM builder AS test
COPY requirements-dev.txt .
RUN pip install -r requirements-dev.txt
COPY pyproject.toml .
COPY app ./app
COPY alembic.ini ./
COPY migrations ./migrations
COPY tests ./tests
RUN python -m pytest

# ---------------------------------------------------------------- venv
# Final virtualenv: runtime deps minus pip itself (a build tool, ~13 MB,
# not needed to run the service).
FROM builder AS venv
RUN pip uninstall -y pip

# ---------------------------------------------------------------- runtime
FROM ${PYTHON_IMAGE} AS runtime
LABEL org.opencontainers.image.title="orders-svc" \
      org.opencontainers.image.source="https://github.com/Reuben-jeffery/eks-microservices-platform"

ENV PATH="/opt/venv/bin:$PATH" \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PORT=8000

# Debian security updates on top of the base image, so a fix ships before the
# upstream python image is rebuilt (e.g. libzstd1 CVE-2026-124851, 2026-11).
# CI passes SECURITY_UPDATES_DATE=<today> so the build cache can't keep serving
# an old, unpatched layer; locally it's empty and the layer is cached as usual.
ARG SECURITY_UPDATES_DATE=
RUN echo "security updates: ${SECURITY_UPDATES_DATE:-local}" \
 && apt-get update \
 && DEBIAN_FRONTEND=noninteractive apt-get upgrade -y --no-install-recommends \
 && apt-get clean \
 && rm -rf /var/lib/apt/lists/*

# Fixed, unprivileged UID/GID (matches Kubernetes runAsUser / runAsNonRoot).
RUN groupadd --system --gid 10001 app \
 && useradd --system --uid 10001 --gid app --no-create-home --shell /usr/sbin/nologin app

COPY --from=venv /opt/venv /opt/venv
WORKDIR /app
COPY --chown=root:root app ./app
# Migrations ship in the same image; run them as a one-shot before the app
# (compose: orders-migrate, K8s: a Job/initContainer): `alembic upgrade head`.
COPY --chown=root:root alembic.ini ./
COPY --chown=root:root migrations ./migrations

USER 10001:10001
EXPOSE 8000

# slim has no curl/wget: probe /healthz with the stdlib.
HEALTHCHECK --interval=15s --timeout=3s --start-period=10s --retries=3 \
  CMD ["python", "-c", "import os, urllib.request, sys; sys.exit(0 if urllib.request.urlopen(f\"http://127.0.0.1:{os.environ.get('PORT', '8000')}/healthz\", timeout=2).status == 200 else 1)"]

CMD ["sh", "-c", "exec uvicorn --factory app.main:create_app --host 0.0.0.0 --port ${PORT} --proxy-headers --no-server-header"]
