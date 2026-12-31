# syntax=docker/dockerfile:1.7
# Production-hardened multi-stage image for Nyay Saathi FastAPI backend (Azure Container Apps ready).
# Also supports running background workers from the exact same immutable SHA-tagged image.

FROM python:3.12-slim AS builder

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    PIP_NO_CACHE_DIR=1

WORKDIR /build

RUN python -m venv /opt/venv
ENV PATH="/opt/venv/bin:${PATH}"

COPY backend/requirements.txt /build/backend/requirements.txt
RUN --mount=type=secret,id=ca \
    if [ -f /run/secrets/ca ]; then export PIP_CERT=/run/secrets/ca; fi \
    && pip install --no-cache-dir -r /build/backend/requirements.txt \
    && python -m pip check


FROM python:3.12-slim AS runtime

ARG GIT_SHA=dev

LABEL org.opencontainers.image.title="nyay-saathi-backend" \
      org.opencontainers.image.description="Nyay Saathi FastAPI Backend API & Workers" \
      org.opencontainers.image.source="https://github.com/YASH859-hub/Nyay_AI" \
      org.opencontainers.image.revision="${GIT_SHA}"

ENV PATH="/opt/venv/bin:${PATH}" \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PYTHONFAULTHANDLER=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    NYAY_IGNORE_ENV_FILE=true \
    PORT=8000 \
    UVICORN_WORKERS=1 \
    UVICORN_TIMEOUT_KEEP_ALIVE=30 \
    UVICORN_TIMEOUT_GRACEFUL_SHUTDOWN=30

WORKDIR /srv

RUN groupadd --system --gid 10001 nyay \
    && useradd --system --uid 10001 --gid 10001 --no-create-home --shell /usr/sbin/nologin nyay

COPY --from=builder /opt/venv /opt/venv
COPY backend/__init__.py /srv/backend/__init__.py
COPY backend/app /srv/backend/app
COPY data/raw /srv/data/raw
COPY scripts/run_notification_dispatcher.py /srv/scripts/run_notification_dispatcher.py
COPY scripts/run_sla_monitor.py /srv/scripts/run_sla_monitor.py
COPY scripts/run_escalation_monitor.py /srv/scripts/run_escalation_monitor.py

# Fail fast at image build time if bytecode compilation or FastAPI app wiring breaks
RUN python -m compileall -q /srv/backend /srv/scripts \
    && python -c "from backend.app.main import app; assert app is not None" \
    && chown -R root:root /srv /opt/venv \
    && chmod -R a-w,a+rX /srv /opt/venv

USER 10001:10001

EXPOSE 8000

STOPSIGNAL SIGTERM

HEALTHCHECK --interval=15s --timeout=3s --start-period=10s --retries=3 \
    CMD python -c "import os, urllib.request; port = os.environ.get('PORT', '8000'); urllib.request.urlopen(f'http://127.0.0.1:{port}/health', timeout=2)"

CMD ["sh", "-c", "exec python -m uvicorn backend.app.main:app --host 0.0.0.0 --port ${PORT:-8000} --workers ${UVICORN_WORKERS:-1} --proxy-headers --forwarded-allow-ips='*' --no-server-header --timeout-keep-alive ${UVICORN_TIMEOUT_KEEP_ALIVE:-30} --timeout-graceful-shutdown ${UVICORN_TIMEOUT_GRACEFUL_SHUTDOWN:-30}"]
