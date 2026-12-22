import asyncio
import logging
import os
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse

from app.routes.auth import router as auth_router
from app.routes.playlists import router as playlist_router
from app.routes.rooms import router as rooms_router
from app.routes.ws import expire_idle_rooms_forever, resume_advance_timers
from app.routes.ws import router as ws_router

logger = logging.getLogger(__name__)


@asynccontextmanager
async def lifespan(_app: FastAPI):
    resume_advance_timers()
    expiry = asyncio.create_task(expire_idle_rooms_forever())
    yield
    expiry.cancel()


app = FastAPI(
    title="Tunely API",
    description="Real-time collaborative playlist API",
    version="0.4.0",
    lifespan=lifespan,
)

_cors_env = os.getenv("CORS_ORIGINS", "").strip()
CORS_ORIGINS = (
    [origin.strip() for origin in _cors_env.split(",") if origin.strip()]
    if _cors_env
    else [
        "http://localhost:5173",
        "http://127.0.0.1:5173",
    ]
)


# Registered before CORS so it runs inside it: an unexpected error still gets CORS
# headers, and the browser sees a 500 instead of a misleading CORS failure.
@app.middleware("http")
async def unexpected_errors_as_500(request: Request, call_next):
    try:
        return await call_next(request)
    except Exception:
        logger.exception("%s %s failed", request.method, request.url.path)
        return JSONResponse({"detail": "Internal server error"}, status_code=500)


app.add_middleware(
    CORSMiddleware,
    allow_origins=CORS_ORIGINS,
    allow_methods=["*"],
    allow_headers=["*"],
)

app.include_router(auth_router)
app.include_router(playlist_router)
app.include_router(rooms_router)
app.include_router(ws_router)


@app.get("/")
def root():
    return {
        "name": "Tunely API",
        "status": "online",
    }
