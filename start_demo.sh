#!/bin/bash
# ============================================================
# Yatra — One-command demo startup script (macOS / Linux)
# Run: bash start_demo.sh
# ============================================================

set -e
BASE="$(cd "$(dirname "$0")" && pwd)"
BLUE='\033[0;34m'; GREEN='\033[0;32m'; YELLOW='\033[1;33m'; RED='\033[0;31m'; NC='\033[0m'

echo -e "${BLUE}╔════════════════════════════════════╗${NC}"
echo -e "${BLUE}║   यात्रा Yatra — Demo Startup       ║${NC}"
echo -e "${BLUE}╚════════════════════════════════════╝${NC}"

# ── 1. PostgreSQL ─────────────────────────────────────────────
echo -e "\n${YELLOW}[1/3] Checking PostgreSQL...${NC}"
PG_BIN=""
for dir in \
  "/opt/homebrew/opt/postgresql@16/bin" \
  "/opt/homebrew/opt/postgresql@15/bin" \
  "/usr/lib/postgresql/16/bin" \
  "/usr/lib/postgresql/15/bin" \
  "/usr/local/bin" \
  "/Applications/Postgres.app/Contents/Versions/latest/bin"; do
  [ -x "$dir/pg_isready" ] && PG_BIN="$dir" && break
done
[ -z "$PG_BIN" ] && command -v pg_isready &>/dev/null && PG_BIN="$(dirname "$(command -v pg_isready)")"

POSTGRES_OK=false
if [ -z "$PG_BIN" ]; then
  echo -e "${RED}PostgreSQL client tools not found.${NC}"
  echo -e "   macOS: ${YELLOW}brew install postgresql@16 && brew services start postgresql@16${NC}"
  echo -e "   Linux: ${YELLOW}sudo apt install postgresql && sudo systemctl start postgresql${NC}"
  echo -e "   Or Docker: ${YELLOW}docker compose up --build${NC}"
else
  export PATH="$PG_BIN:$PATH"
  if ! pg_isready -q; then
    if [ "$(uname -s)" = "Darwin" ] && command -v brew &>/dev/null; then
      brew services start postgresql@16 2>/dev/null || brew services start postgresql 2>/dev/null || true
    elif command -v systemctl &>/dev/null; then
      sudo systemctl start postgresql 2>/dev/null || true
    fi
    sleep 2
  fi
  if pg_isready -q; then
    echo -e "${GREEN}PostgreSQL running${NC}"
    createdb yatra_db 2>/dev/null || true
    psql yatra_db -c "SELECT 1 FROM app_user LIMIT 1" &>/dev/null || {
      echo "   Loading schema, seed, and migrations..."
      psql yatra_db < "$BASE/database/schema.sql"
      psql yatra_db < "$BASE/database/seed.sql"
      for m in "$BASE"/database/migrations/*.sql; do
        [ -f "$m" ] && psql yatra_db < "$m"
      done
      echo -e "${GREEN}   Database initialized${NC}"
    }
    POSTGRES_OK=true
  else
    echo -e "${RED}PostgreSQL not responding${NC}"
  fi
fi

# ── 2. Backend ────────────────────────────────────────────────
echo -e "\n${YELLOW}[2/3] Starting FastAPI backend...${NC}"
pkill -f "uvicorn" 2>/dev/null || true
sleep 1

if $POSTGRES_OK; then
  cd "$BASE/backend"
  [ ! -f "$BASE/.env" ] && cp "$BASE/.env.example" "$BASE/.env"
  pip3 install -r requirements.txt -q

  export DATABASE_URL="${DATABASE_URL:-postgresql://$(whoami)@localhost:5432/yatra_db}"
  export MONGO_URL="${MONGO_URL:-mongodb://localhost:27017}"
  export MONGO_DB="${MONGO_DB:-yatra_nosql}"
  export JWT_SECRET="${JWT_SECRET:-yatra-dev-jwt-secret}"

  nohup uvicorn app.main:app --host 0.0.0.0 --port 8000 --reload > /tmp/yatra_backend.log 2>&1 &
  sleep 3
  if lsof -i :8000 &>/dev/null; then
    echo -e "${GREEN}Backend running -> http://localhost:8000/docs${NC}"
  else
    echo -e "${RED}Backend failed. Check /tmp/yatra_backend.log${NC}"
  fi
else
  echo -e "${YELLOW}Skipping backend (no PostgreSQL). Enabling VITE_DEMO_MODE=true for frontend.${NC}"
fi

# ── 3. Frontend ───────────────────────────────────────────────
echo -e "\n${YELLOW}[3/3] Starting React frontend...${NC}"
pkill -f "vite" 2>/dev/null || true
sleep 1
cd "$BASE/frontend"
if ! $POSTGRES_OK; then
  export VITE_DEMO_MODE=true
fi
nohup npx vite --host 0.0.0.0 --port 5173 > /tmp/yatra_vite.log 2>&1 &
sleep 3
if lsof -i :5173 &>/dev/null; then
  echo -e "${GREEN}Frontend running -> http://localhost:5173${NC}"
else
  echo -e "${RED}Frontend failed to start. Check /tmp/yatra_vite.log${NC}"
fi

# ── Summary ───────────────────────────────────────────────────
echo -e "\n${BLUE}════════════════════════════════════${NC}"
echo -e "${GREEN}Frontend:   http://localhost:5173${NC}"
if $POSTGRES_OK; then
  echo -e "${GREEN}API Docs:   http://localhost:8000/docs${NC}"
  echo -e "${GREEN}Login:      arya@yatra.local / yatra123${NC}"
  echo -e "${GREEN}Organizer:  dilraj@yatra.local / yatra123${NC}"
else
  echo -e "${YELLOW}Demo Mode:  VITE_DEMO_MODE=true (offline mock data)${NC}"
fi
echo -e "${BLUE}════════════════════════════════════${NC}"

sleep 1
open http://localhost:5173 2>/dev/null || xdg-open http://localhost:5173 2>/dev/null || true
