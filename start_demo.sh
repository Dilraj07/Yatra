#!/bin/bash
# Yatra: start everything for the demo with Docker.
#   bash start_demo.sh           start (or restart) and keep the saved trips
#   bash start_demo.sh --fresh   erase this app's saved data and load the demo trip with new dates
set -euo pipefail
cd "$(dirname "$0")"

say() { printf '\n%s\n' "$*"; }
fail() { printf '\nCould not start: %s\n' "$*" >&2; exit 1; }

FRESH=false
case "${1:-}" in
  "") ;;
  --fresh) FRESH=true ;;
  *) fail "unknown option '$1'. Use --fresh or nothing." ;;
esac

command -v docker >/dev/null || fail "Docker is not installed. Get Docker Desktop from docker.com."
docker info >/dev/null 2>&1 || fail "Docker is not running. Open Docker Desktop, wait for it to say it is running, then try again."

if [ ! -f .env ]; then
  cp .env.example .env
  say "Created .env from .env.example. The app works without keys; add OPENAI_API_KEY for the AI planner."
fi

if $FRESH; then
  say "This erases every trip, chat, payment and upload saved in the local Yatra database."
  read -r -p "Type yes to continue: " answer
  [ "$answer" = "yes" ] || fail "nothing was erased."
  docker compose down -v
fi

say "Building and starting (the first time takes a few minutes)..."
docker compose up --build -d || fail "see the message above. If a port is in use, change it in docker-compose.override.yml."

# Ask Docker for the real ports, since docker-compose.override.yml may change them.
port() { docker compose port "$1" "$2" | sed 's/.*://'; }
WEB="http://localhost:$(port frontend 80)"
API="http://localhost:$(port backend 8000)"

say "Waiting for the app..."
for _ in $(seq 1 60); do
  if curl -fsS "$WEB/api/health/ready" >/dev/null 2>&1; then
    say "Yatra is ready:  $WEB"
    echo "API docs:        $API/docs"
    echo "Demo accounts:   dilraj@yatra.local, arya@yatra.local, aarush@yatra.local, operator@asi.gov.in"
    echo "Password:        yatra123"
    echo "Stop it with:    docker compose stop"
    if [ -z "${NO_OPEN:-}" ]; then open "$WEB" 2>/dev/null || xdg-open "$WEB" 2>/dev/null || true; fi
    exit 0
  fi
  sleep 2
done
docker compose logs --tail 30 backend
fail "the server did not answer within two minutes. Its last messages are above."
