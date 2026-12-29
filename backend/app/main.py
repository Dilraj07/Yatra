import asyncio
import logging
from pathlib import Path
import time
from contextlib import asynccontextmanager

import psycopg
from fastapi import FastAPI, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from app.core.config import settings
from app.core.db import close_db, get_pg_conn, init_db, publish_demo_slots
from app.core.exceptions import DomainError, domain_error_handler, psycopg_error_handler
from app.routers import audit, auth, chat, chat_realtime, expenses, inventory, itineraries, payments, radar, saga, trips, voting
from app.repositories import inventory_repo
from app.services import saga_engine
from app.services.realtime_manager import realtime_manager

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s [%(name)s] %(message)s")
# httpx logs every request URL at INFO, and search URLs carry the API key.
logging.getLogger("httpx").setLevel(logging.WARNING)
logger = logging.getLogger("yatra.api")


_draining = False


UPKEEP_INTERVAL_SECS = 60


async def _upkeep_loop() -> None:
    """Free seats whose reservation ran out, and close bookings cut off by a restart."""
    while True:
        try:
            expired = await asyncio.to_thread(inventory_repo.expire_stale_holds)
            closed = await asyncio.to_thread(saga_engine.close_abandoned_sagas)
            await asyncio.to_thread(publish_demo_slots)
            if expired or closed:
                logger.info("Upkeep: %d holds expired, %d abandoned bookings closed.", len(expired), closed)
        except Exception as exc:
            logger.warning("Upkeep skipped: %s", exc)
        await asyncio.sleep(UPKEEP_INTERVAL_SECS)


@asynccontextmanager
async def lifespan(_app: FastAPI):
    global _draining
    _draining = False
    init_db()
    realtime_manager.set_loop(asyncio.get_running_loop())
    logger.info("Yatra backend initialized (PostgreSQL pool + realtime hub).")
    upkeep = asyncio.create_task(_upkeep_loop())
    yield
    _draining = True
    upkeep.cancel()
    close_db()
    logger.info("Yatra backend connections closed.")


app = FastAPI(
    title="Yatra — Smart Group Tourism Management System",
    description="Layered FastAPI + PostgreSQL 16 + MongoDB 7 engine with database-enforced invariants.",
    version="2.0.0",
    lifespan=lifespan,
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.get_allowed_origins(),
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.middleware("http")
async def log_requests(request: Request, call_next):
    start = time.perf_counter()
    response = await call_next(request)
    elapsed_ms = (time.perf_counter() - start) * 1000
    logger.info("%s %s -> %s (%.1fms)", request.method, request.url.path, response.status_code, elapsed_ms)
    return response


app.add_exception_handler(DomainError, domain_error_handler)
app.add_exception_handler(psycopg.Error, psycopg_error_handler)

app.include_router(auth.router)
app.include_router(chat.router)
app.include_router(chat_realtime.router)
app.include_router(trips.router)
app.include_router(inventory.router)
app.include_router(itineraries.router)
app.include_router(voting.router)
app.include_router(saga.router)
app.include_router(radar.router)
app.include_router(expenses.router)
app.include_router(payments.router)
app.include_router(audit.router)


@app.get("/api/health", tags=["Health"])
def health():
    return {
        "status": "ok",
        "service": "yatra-backend",
        "version": "2.0.0",
        "openai_configured": bool(settings.openai_api_key),
        "openai_model": settings.openai_model if settings.openai_api_key else None,
        "ai_engine": f"openai_{settings.openai_model}" if settings.openai_api_key else ("gemini" if settings.gemini_api_key else "local"),
        "email_invites_configured": bool(settings.smtp_host and settings.smtp_from),
    }


@app.get("/api/health/ready", tags=["Health"])
def health_ready():
    if _draining:
        return JSONResponse(status_code=503, content={"status": "draining", "postgres": False})
    try:
        with get_pg_conn() as conn:
            conn.execute("SELECT 1")
        return {"status": "ready", "postgres": True}
    except Exception as exc:
        return JSONResponse(status_code=503, content={"status": "not_ready", "postgres": False, "detail": str(exc)})


_FRONTEND_DIST = Path(__file__).resolve().parents[2] / "frontend" / "dist"


def _mount_frontend_spa(application: FastAPI, dist_dir: Path | None = None) -> bool:
    """Serve built Vite PWA assets and SPA fallback when frontend/dist is bundled."""
    target = (dist_dir or _FRONTEND_DIST).resolve()
    index_file = target / "index.html"
    if not index_file.is_file():
        return False

    assets_dir = target / "assets"
    if assets_dir.is_dir():
        application.mount("/assets", StaticFiles(directory=str(assets_dir)), name="frontend-assets")

    @application.get("/{full_path:path}", include_in_schema=False)
    def serve_spa(full_path: str = ""):
        clean = full_path.lstrip("/")
        if clean == "api" or clean.startswith("api/") or clean in ("docs", "redoc", "openapi.json"):
            raise HTTPException(status_code=404, detail="Not Found")
        if clean:
            candidate = (target / clean).resolve()
            if candidate.is_relative_to(target) and candidate.is_file():
                return FileResponse(candidate)
        return FileResponse(index_file)

    return True


_mount_frontend_spa(app)
