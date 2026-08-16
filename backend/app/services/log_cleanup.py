"""Keep the SQLite request log from consuming the gateway's disk space."""
import asyncio
import logging
import os
import shutil
from pathlib import Path

from sqlalchemy import delete, select, text

from app.config import settings
from app.database import async_session, engine
from app.models import RequestLog

logger = logging.getLogger(__name__)

MAX_DB_BYTES = 3 * 1024 * 1024 * 1024
TARGET_DB_BYTES = 2.5 * 1024 * 1024 * 1024
CHECK_INTERVAL_SECONDS = 10 * 60
DELETE_BATCH_SIZE = 500

_cleanup_task: asyncio.Task | None = None


def _database_path() -> Path | None:
    prefix = "sqlite+aiosqlite:///"
    if not settings.DATABASE_URL.startswith(prefix):
        return None
    raw = settings.DATABASE_URL[len(prefix):]
    return Path(raw)


def _database_size() -> int:
    path = _database_path()
    if not path:
        return 0
    try:
        return path.stat().st_size
    except FileNotFoundError:
        return 0


async def cleanup_request_logs(force: bool = False) -> bool:
    """Delete oldest logs when the database exceeds the configured limit.

    The database is compacted after deletion so deleting rows actually returns
    disk space. The operation is intentionally skipped for non-SQLite DBs.
    """
    path = _database_path()
    if not path:
        return False
    size = _database_size()
    if not force and size < MAX_DB_BYTES:
        return False

    deleted = 0
    deleted_bytes = 0
    bytes_to_remove = max(size - TARGET_DB_BYTES, 0)
    try:
        async with async_session() as session:
            while True:
                rows = (await session.execute(
                    select(RequestLog.id, RequestLog.request_body, RequestLog.response_body)
                    .order_by(RequestLog.id)
                    .limit(DELETE_BATCH_SIZE)
                )).all()
                if not rows:
                    break
                ids = [row[0] for row in rows]
                deleted_bytes += sum(len(row[1] or "") + len(row[2] or "") for row in rows)
                await session.execute(delete(RequestLog).where(RequestLog.id.in_(ids)))
                await session.commit()
                deleted += len(ids)
                # Stop once enough payload has been removed to bring the file
                # below the target after VACUUM. Keep the newest logs intact.
                if deleted_bytes >= bytes_to_remove:
                    break

        # VACUUM INTO only needs room for the compacted database, unlike a
        # regular VACUUM which may need another full-sized database. Replace
        # the original inode only after the compact copy has been completed.
        compact_path = path.with_name(f"{path.name}.compact")
        compact_path.unlink(missing_ok=True)
        try:
            async with engine.connect() as conn:
                await conn.execute(text("PRAGMA wal_checkpoint(TRUNCATE)"))
                await conn.commit()
                await conn.execute(text(f"VACUUM INTO '{compact_path.as_posix()}'"))
                await conn.commit()
            compact_size = compact_path.stat().st_size
            free_bytes = shutil.disk_usage(path.parent).free
            if compact_size and free_bytes < compact_size * 1.2:
                logger.warning(
                    "Skipped database compaction: compact copy needs %.2f GB, only %.2f GB free",
                    compact_size / (1024 ** 3),
                    free_bytes / (1024 ** 3),
                )
            else:
                engine.sync_engine.dispose()
                os.replace(compact_path, path)
        finally:
            compact_path.unlink(missing_ok=True)
        logger.warning(
            "Request log cleanup removed %s rows; database size is now %.2f GB",
            deleted,
            _database_size() / (1024 ** 3),
        )
        return True
    except Exception:
        logger.exception("Request log cleanup failed")
        return False


async def _cleanup_loop() -> None:
    while True:
        await asyncio.sleep(CHECK_INTERVAL_SECONDS)
        await cleanup_request_logs()


async def start_cleanup_task() -> None:
    global _cleanup_task
    if _cleanup_task is None or _cleanup_task.done():
        _cleanup_task = asyncio.create_task(_cleanup_loop())
        # Do not delay application startup on a multi-gigabyte database.
        asyncio.create_task(cleanup_request_logs())


async def stop_cleanup_task() -> None:
    global _cleanup_task
    if _cleanup_task:
        _cleanup_task.cancel()
        try:
            await _cleanup_task
        except asyncio.CancelledError:
            pass
        _cleanup_task = None
