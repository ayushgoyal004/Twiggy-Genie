"""Tests run against a throwaway Postgres database (`docker compose up -d db`)."""

import asyncio
import os
import sys

if sys.platform == "win32":  # the Postgres checkpointer driver needs the selector loop
    asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())

TEST_DATABASE_URL = os.getenv(
    "TEST_DATABASE_URL", "postgresql+asyncpg://twiggy:twiggy@localhost:5433/twiggy_test"
)
os.environ["DATABASE_URL"] = TEST_DATABASE_URL
os.environ["SIMULATOR_ENABLED"] = "false"
os.environ["ENFORCE_OPEN_HOURS"] = "false"
os.environ["LANGSMITH_TRACING"] = "false"

import asyncpg  # noqa: E402
import pytest  # noqa: E402

from app.db import dispose_engine, get_engine, transaction  # noqa: E402
from app.models import Base  # noqa: E402
from app.seed import seed  # noqa: E402
from app.services import users  # noqa: E402


@pytest.fixture(scope="session", autouse=True)
async def database():
    server, name = TEST_DATABASE_URL.replace("+asyncpg", "").rsplit("/", 1)
    admin = await asyncpg.connect(f"{server}/postgres")
    if not await admin.fetchval("select 1 from pg_database where datname=$1", name):
        await admin.execute(f'create database "{name}"')
    await admin.close()
    async with get_engine().begin() as connection:
        await connection.run_sync(Base.metadata.drop_all)
        await connection.run_sync(Base.metadata.create_all)
    await seed()
    yield
    await dispose_engine()


@pytest.fixture
def make_user():
    async def _make(diet="nonveg", allergens=(), city="Bengaluru", budget=500):
        async with transaction() as session:
            return await users.create_user(
                session,
                name="T",
                diet=diet,
                allergens=list(allergens),
                city=city,
                budget=budget,
                is_eval=True,
            )

    return _make
