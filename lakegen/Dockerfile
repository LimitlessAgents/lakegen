FROM ghcr.io/astral-sh/uv:python3.13-bookworm-slim

RUN apt-get update \
    && apt-get install -y --no-install-recommends libpq5 \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app

COPY pyproject.toml uv.lock README.md ./
COPY lakegen ./lakegen

RUN uv sync --frozen --no-dev


EXPOSE 8000

# Proxy trust is handled in app code (LAKEGEN_TRUSTED_PROXIES), not by uvicorn.
CMD [".venv/bin/uvicorn", "lakegen.api.app:app", "--host", "0.0.0.0", "--port", "8000", "--no-proxy-headers"]
