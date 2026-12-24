# AgentRail Python services image (x402 facilitator, demo paid API, Alembic migrations, agent runtime, compute
# worker and verifiers, indexer). One image.
# Built from the repo root with the pinned uv.lock (--frozen); dev tools are left out. Pins: ADR-038.
FROM ghcr.io/astral-sh/uv:0.13.15 AS uv

FROM python:3.13.18-slim-bookworm AS build
COPY --from=uv /uv /usr/local/bin/uv
ENV UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy UV_PYTHON_DOWNLOADS=never UV_PROJECT_ENVIRONMENT=/opt/venv
WORKDIR /src
COPY pyproject.toml uv.lock ./
COPY services/shared services/shared
COPY services/x402-facilitator services/x402-facilitator
COPY services/api services/api
COPY services/agent-runtime services/agent-runtime
COPY services/compute-worker services/compute-worker
COPY services/compute-verifier services/compute-verifier
COPY services/indexer services/indexer
# workspace packages installed as wheels (not editable), so the runtime stage needs only /opt/venv
RUN uv sync --frozen --no-dev --no-editable

FROM python:3.13.18-slim-bookworm
RUN useradd --system --uid 10001 --no-create-home agentrail
COPY --from=build /opt/venv /opt/venv
COPY infra/migrations /app/infra/migrations
COPY services/compute-worker/models /app/models
ENV ORT_DISABLE_TELEMETRY=1 PATH=/opt/venv/bin:$PATH PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 WORKER_MODEL_DIR=/app/models
WORKDIR /app
USER agentrail
