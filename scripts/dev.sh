#!/usr/bin/env bash
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT_DIR"

LOG_FILE="$ROOT_DIR/output.txt"
exec > >(tee "$LOG_FILE") 2>&1

POSTGRES_CONTAINER="codesage-postgres"
REDIS_CONTAINER="codesage-redis"
POSTGRES_IMAGE="postgres:16-alpine"
REDIS_IMAGE="redis:alpine"

MODE="${1:-run}"

log() {
  printf '\n[%s] %s\n' "$(date '+%H:%M:%S')" "$*"
}

log "Writing terminal output to $LOG_FILE"

container_exists() {
  docker inspect "$1" >/dev/null 2>&1
}

container_running() {
  [ "$(docker inspect -f '{{.State.Running}}' "$1" 2>/dev/null || true)" = "true" ]
}

ensure_postgres() {
  if container_exists "$POSTGRES_CONTAINER"; then
    if ! container_running "$POSTGRES_CONTAINER"; then
      log "Starting existing PostgreSQL container"
      docker start "$POSTGRES_CONTAINER" >/dev/null
    fi
  else
    log "Creating PostgreSQL container"
    docker run -d \
      --name "$POSTGRES_CONTAINER" \
      -e POSTGRES_DB=codesage \
      -e POSTGRES_USER=codesage \
      -e POSTGRES_PASSWORD=codesage \
      -p 5432:5432 \
      "$POSTGRES_IMAGE" >/dev/null
  fi

  log "Waiting for PostgreSQL"
  for _ in {1..30}; do
    if docker exec "$POSTGRES_CONTAINER" pg_isready -U codesage -d codesage >/dev/null 2>&1; then
      return 0
    fi
    sleep 1
  done
  echo "PostgreSQL did not become ready in time" >&2
  return 1
}

ensure_redis() {
  if container_exists "$REDIS_CONTAINER"; then
    if ! container_running "$REDIS_CONTAINER"; then
      log "Starting existing Redis container"
      docker start "$REDIS_CONTAINER" >/dev/null
    fi
  else
    log "Creating Redis container"
    docker run -d \
      --name "$REDIS_CONTAINER" \
      -p 6379:6379 \
      "$REDIS_IMAGE" >/dev/null
  fi

  log "Waiting for Redis"
  for _ in {1..30}; do
    if docker exec "$REDIS_CONTAINER" redis-cli ping >/dev/null 2>&1; then
      return 0
    fi
    sleep 1
  done
  echo "Redis did not become ready in time" >&2
  return 1
}

cleanup() {
  if [ -n "${CELERY_PID:-}" ] && kill -0 "$CELERY_PID" >/dev/null 2>&1; then
    log "Stopping Celery worker"
    kill "$CELERY_PID" >/dev/null 2>&1 || true
  fi
  if [ -n "${DJANGO_PID:-}" ] && kill -0 "$DJANGO_PID" >/dev/null 2>&1; then
    log "Stopping Django server"
    kill "$DJANGO_PID" >/dev/null 2>&1 || true
  fi
}

usage() {
  cat <<'EOF'
Usage:
  ./scripts/dev.sh          Start PostgreSQL, Redis, Celery, and Django
  ./scripts/dev.sh run      Same as above
  ./scripts/dev.sh test     Start infrastructure, migrate, and run tests
  ./scripts/dev.sh seed     Start services and run scripts/seed_data.py

Open:
  http://127.0.0.1:8000/
  http://127.0.0.1:8000/api/
  http://127.0.0.1:8000/admin/
EOF
}

case "$MODE" in
  run|test|seed|--help|-h)
    ;;
  *)
    usage
    exit 2
    ;;
esac

if [ "$MODE" = "--help" ] || [ "$MODE" = "-h" ]; then
  usage
  exit 0
fi

ensure_postgres
ensure_redis

log "Applying migrations"
python manage.py migrate

if [ "$MODE" = "test" ]; then
  log "Running focused test suite"
  pytest tests/test_tools.py tests/test_db_tools.py tests/test_api_views.py tests/test_agent.py -v
  exit 0
fi

trap cleanup EXIT INT TERM

log "Starting Celery worker"
celery -A codesage worker -l info &
CELERY_PID=$!

log "Starting Django server"
python manage.py runserver 127.0.0.1:8000 &
DJANGO_PID=$!

sleep 3

if [ "$MODE" = "seed" ]; then
  log "Running seed script"
  python scripts/seed_data.py
  log "Seed run finished. Services are still running; press Ctrl-C to stop."
else
  log "Project is running"
  log "Open http://127.0.0.1:8000/ or http://127.0.0.1:8000/api/"
fi

wait "$DJANGO_PID"
