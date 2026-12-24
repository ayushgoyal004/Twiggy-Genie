import asyncio
import logging

from app.db import transaction
from app.services import orders, wakeup

log = logging.getLogger(__name__)


async def run_simulator(interval_seconds: float = 2.0, idle_seconds: float = 3600.0) -> None:
    """Ticks while orders are moving. With none, it waits for a new order before querying again."""
    while True:
        wakeup.reset()
        delay = interval_seconds
        try:
            async with transaction() as session:
                await orders.advance_due_orders(session)
                if not await orders.has_moving_orders(session):
                    delay = idle_seconds
        except asyncio.CancelledError:
            raise
        except Exception:  # keep ticking through transient database errors
            log.exception("order simulator tick failed")
        await wakeup.sleep(delay)
