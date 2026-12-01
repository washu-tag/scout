import logging
from pathlib import Path

from psycopg_pool import AsyncConnectionPool
from yoyo import get_backend, read_migrations

from .config import settings

log = logging.getLogger(__name__)

_MIGRATIONS_DIR = Path(__file__).parent / "migrations"


async def create_pool() -> AsyncConnectionPool:
    pool = AsyncConnectionPool(
        conninfo=settings.database_url, min_size=1, max_size=5, timeout=10, open=False
    )
    await pool.open()
    return pool


async def check_ready(pool: AsyncConnectionPool) -> None:
    async with pool.connection(timeout=2.0) as conn:
        await conn.execute("SELECT 1")


def apply_migrations(database_url: str) -> None:
    backend = get_backend(
        database_url.replace("postgresql://", "postgresql+psycopg://", 1)
    )
    migrations = read_migrations(str(_MIGRATIONS_DIR))
    with backend.lock():
        pending = backend.to_apply(migrations)
        if pending:
            backend.apply_migrations(pending)
            log.info("applied %d migration(s)", len(pending))
