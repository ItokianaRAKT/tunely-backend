import os
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from app.routes.playlists import router as playlist_router
from app.routes.rooms import router as rooms_router
from app.routes.auth import router as auth_router
from app.routes.ws import router as ws_router
from app.services.scheduler import start_lock_scheduler, stop_lock_scheduler


@asynccontextmanager
async def lifespan(app: FastAPI):
    task = await start_lock_scheduler()
    try:
        yield
    finally:
        await stop_lock_scheduler(task)


app = FastAPI(
    title="Tunely API",
    description="API de playlist collaborative en temps réel",
    version="0.3.0",
    lifespan=lifespan,
)

CORS_ORIGINS = [
    origin.strip()
    for origin in os.getenv("CORS_ORIGINS", "*").split(",")
    if origin.strip()
]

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
