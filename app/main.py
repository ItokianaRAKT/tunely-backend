import asyncio
import os
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from app.routes.auth import router as auth_router
from app.routes.playlists import router as playlist_router
from app.routes.rooms import router as rooms_router
from app.routes.ws import expire_idle_rooms_forever, resume_advance_timers
from app.routes.ws import router as ws_router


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
