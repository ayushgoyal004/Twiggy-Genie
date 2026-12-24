"""Lets an idle order simulator sleep, so a serverless database (e.g. Neon) can suspend."""

import asyncio
from typing import Optional

from sqlalchemy import event
from sqlalchemy.ext.asyncio import AsyncSession

_signal: Optional[asyncio.Event] = None


def reset() -> None:
    """Call before looking for work, so an order committed during the look is not missed."""
    global _signal
    if _signal is None:
        _signal = asyncio.Event()
    _signal.clear()


async def sleep(seconds: float) -> None:
    """Sleeps for the given time, or less if a new order is committed."""
    try:
        await asyncio.wait_for(_signal.wait(), seconds)
    except asyncio.TimeoutError:
        pass


def wake_after_commit(session: AsyncSession) -> None:
    """Wakes the simulator once this session's transaction is visible to it."""

    def wake(_) -> None:
        if _signal is not None:
            _signal.set()

    event.listen(session.sync_session, "after_commit", wake, once=True)
