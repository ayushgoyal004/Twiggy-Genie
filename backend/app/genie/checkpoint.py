"""Conversation state lives in Postgres, so chats survive restarts and work across instances."""

from contextlib import asynccontextmanager

from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver
from psycopg.rows import dict_row
from psycopg_pool import AsyncConnectionPool

from app.config import get_settings


@asynccontextmanager
async def postgres_checkpointer():
    url = get_settings().database_url.replace("+asyncpg", "")
    pool = AsyncConnectionPool(
        url,
        min_size=1,
        max_size=10,
        open=False,
        # Hosted databases such as Neon drop idle connections; test each one before using it.
        check=AsyncConnectionPool.check_connection,
        kwargs={"autocommit": True, "row_factory": dict_row, "prepare_threshold": 0},
    )
    await pool.open(wait=True, timeout=15)
    try:
        saver = AsyncPostgresSaver(pool)
        await saver.setup()
        yield saver
    finally:
        await pool.close()
