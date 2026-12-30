# syntax=docker/dockerfile:1

FROM ghcr.io/astral-sh/uv:0.9.30-python3.13-bookworm-slim AS builder

WORKDIR /app

COPY pyproject.toml uv.lock README.md ./
COPY lakegen ./lakegen

RUN uv sync --frozen --no-dev --no-cache

FROM python:3.13.18-slim-bookworm

RUN apt-get update \
    && apt-get install -y --no-install-recommends libpq5 \
    && rm -rf /var/lib/apt/lists/* \
    && useradd --create-home --uid 10001 lakegen \
    && mkdir -p /data/lakegen \
    && chown -R lakegen:lakegen /data/lakegen

WORKDIR /app

COPY --from=builder --chown=lakegen:lakegen /app/.venv ./.venv
COPY --from=builder --chown=lakegen:lakegen /app/lakegen ./lakegen

ENV PATH="/app/.venv/bin:$PATH" \
    PYTHONUNBUFFERED=1

USER lakegen

EXPOSE 7310

# Apply migrations before serving. The advisory lock inside ensure_schema makes
# this safe when several API replicas start at the same time.
CMD ["sh", "-c", ".venv/bin/python -m lakegen.migrate && exec .venv/bin/uvicorn lakegen.api.app:app --host 0.0.0.0 --port 7310 --no-proxy-headers"]
