import asyncio
import logging

from app.db import transaction
from app.services import orders

log = logging.getLogger(__name__)


async def run_simulator(interval_seconds: float = 2.0) -> None:
    while True:
        try:
            async with transaction() as session:
                await orders.advance_due_orders(session)
        except asyncio.CancelledError:
            raise
        except Exception:  # keep ticking through transient database errors
            log.exception("order simulator tick failed")
        await asyncio.sleep(interval_seconds)
