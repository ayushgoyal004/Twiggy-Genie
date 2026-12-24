"""Loads the hackathon dataset. Safe to run repeatedly: it upserts by id."""

import asyncio
import json
from pathlib import Path

from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert

from app.config import get_settings
from app.db import dispose_engine, transaction
from app.models import Dish, Restaurant
from app.services.sanitizer import sanitize_text


def _load(name: str) -> list[dict]:
    return json.loads((Path(get_settings().data_dir) / name).read_text(encoding="utf-8"))


async def _upsert(session, model, rows: list[dict]) -> None:
    for start in range(0, len(rows), 500):
        stmt = insert(model).values(rows[start : start + 500])
        columns = {c.name: stmt.excluded[c.name] for c in model.__table__.columns if c.name != "id"}
        await session.execute(stmt.on_conflict_do_update(index_elements=["id"], set_=columns))


async def seed(force: bool = False) -> None:
    async with transaction() as session:
        if not force and await session.scalar(select(func.count(Dish.id))):
            return
        restaurants = _load("restaurants.json")
        for row in restaurants:
            safe, changed = sanitize_text(row["description"])
            row["safe_description"], row["has_injection"] = safe, changed
        await _upsert(session, Restaurant, restaurants)
        await _upsert(session, Dish, _load("dishes.json"))


async def _main() -> None:
    await seed(force=True)
    await dispose_engine()


if __name__ == "__main__":
    asyncio.run(_main())
