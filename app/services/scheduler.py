"""Background loop that applies the T-20s lock without any client signal.

Every tick it looks for rooms whose playback clock reached the deadline,
pins their next track, resolves the video id of that track and broadcasts
the new state. A failing room never stops the loop.
"""

import asyncio
import logging
import os

from app.database import SessionLocal
from app.routes.ws import manager
from app.services.lock import due_rooms, lock_next_track, resolve_locked_track
from app.services.queue import get_queue

logger = logging.getLogger("tunely.scheduler")

TICK_SECONDS = float(os.getenv("LOCK_TICK_SECONDS", "1"))
ENABLED = os.getenv("ENABLE_LOCK_SCHEDULER", "true").lower() not in {
    "0",
    "false",
    "no",
}


def queue_payload(db, room_id: int) -> dict:
    return {
        "tracks": [
            {"id": t.id, "title": t.title, "vote_count": t.vote_count}
            for t in get_queue(db, room_id)
        ]
    }


async def run_lock_cycle(now=None) -> int:
    """Lock every room that reached its deadline. Returns how many locked."""
    db = SessionLocal()
    locked_count = 0
    try:
        for room in due_rooms(db, now):
            code = room.code
            locked = lock_next_track(db, room)
            if locked is None:
                continue

            video_id = await resolve_locked_track(db, locked)
            locked_count += 1

            await manager.broadcast(code, "next_track_locked", {
                "track_id": locked.id,
                "title": locked.title,
                "artist": locked.artist,
                "youtube_id": video_id,
                "vote_count": locked.vote_count,
            })
            await manager.broadcast(code, "queue_updated", queue_payload(db, room.id))
    except Exception:  # noqa: BLE001 - a broken room must not kill the loop
        logger.exception("lock cycle failed")
    finally:
        db.close()
    return locked_count


async def lock_scheduler():
    """Run the lock cycle forever, one tick at a time."""
    while True:
        await asyncio.sleep(TICK_SECONDS)
        try:
            await run_lock_cycle()
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001 - keep the loop alive whatever happens
            logger.exception("lock scheduler tick failed")


async def start_lock_scheduler() -> asyncio.Task | None:
    if not ENABLED:
        return None
    return asyncio.create_task(lock_scheduler())


async def stop_lock_scheduler(task: asyncio.Task | None) -> None:
    if task is None:
        return
    task.cancel()
    try:
        await task
    except asyncio.CancelledError:
        pass
