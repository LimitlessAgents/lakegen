#!/usr/bin/env bash
# Start LakeGen for local development with hot reload.
# Starts a local PostgreSQL container unless --no-postgres is given.

set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"

CONTAINER_NAME="lakegen-postgres"
PG_USER="lakegen"
PG_PASSWORD="lakegen"
PG_DB="lakegen"
PG_PORT="5432"
PG_IMAGE="postgres:16-alpine"

usage() {
  cat <<EOF
Usage: scripts/dev.sh [--no-postgres]

Options:
  --no-postgres  Skip the PostgreSQL Docker container. Use your own database.
  -h, --help     Show this help message.
EOF
}

use_container=1
while [[ $# -gt 0 ]]; do
  case "$1" in
    --no-postgres) use_container=0; shift ;;
    -h|--help) usage; exit 0 ;;
    *)
      echo "Error: unknown option: $1" >&2
      usage >&2
      exit 2
      ;;
  esac
done

start_postgres() {
  if ! command -v docker >/dev/null 2>&1; then
    echo "Error: Docker is not installed." >&2
    echo "Install Docker, or run with --no-postgres to use your own PostgreSQL." >&2
    exit 1
  fi

  if ! docker info >/dev/null 2>&1; then
    echo "Error: Docker is not running. Start Docker, or run with --no-postgres." >&2
    exit 1
  fi

  local state
  state="$(docker inspect -f '{{.State.Running}}' "$CONTAINER_NAME" 2>/dev/null || true)"

  if [[ "$state" == "true" ]]; then
    echo "PostgreSQL container '$CONTAINER_NAME' is already running."
  elif [[ -n "$state" ]]; then
    echo "Starting existing PostgreSQL container '$CONTAINER_NAME'..."
    docker start "$CONTAINER_NAME" >/dev/null
  else
    echo "Creating PostgreSQL container '$CONTAINER_NAME'..."
    docker run --name "$CONTAINER_NAME" -d -p "127.0.0.1:${PG_PORT}:5432" \
      -e "POSTGRES_USER=${PG_USER}" \
      -e "POSTGRES_PASSWORD=${PG_PASSWORD}" \
      -e "POSTGRES_DB=${PG_DB}" \
      "$PG_IMAGE" >/dev/null
  fi

  echo "Waiting for PostgreSQL..."
  local ready=0 i=0
  while (( i < 30 )); do
    if docker exec "$CONTAINER_NAME" pg_isready -U "$PG_USER" -d "$PG_DB" >/dev/null 2>&1; then
      ready=1
      break
    fi
    sleep 1
    i=$((i + 1))
  done

  if (( ready == 0 )); then
    echo "Error: PostgreSQL did not become ready in time." >&2
    echo "Container logs:" >&2
    docker logs --tail 20 "$CONTAINER_NAME" >&2 || true
    exit 1
  fi
}

if (( use_container == 1 )); then
  start_postgres
else
  echo "Skipping PostgreSQL container (--no-postgres)."
fi

echo "Installing Python dependencies..."
uv sync

echo "Installing web dependencies..."
(cd apps/web && npm install --no-fund --no-audit)

echo "Applying database migrations..."
uv run python -m lakegen.migrate

cleanup() {
  trap - EXIT INT TERM
  pkill -TERM -P "$backend" 2>/dev/null || true
  pkill -TERM -P "$frontend" 2>/dev/null || true
  kill "$backend" "$frontend" 2>/dev/null || true
}

echo "Starting API at http://localhost:7310 ..."
uv run uvicorn lakegen.api.app:app --port 7310 --reload &
backend=$!

echo "Starting web app at http://localhost:5173 ..."
(cd apps/web && npm run dev) &
frontend=$!

trap cleanup EXIT INT TERM
wait
