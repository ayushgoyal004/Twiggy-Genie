import asyncio
import json
from typing import Optional

from fastapi import APIRouter, Depends, Header, Request
from fastapi.responses import StreamingResponse
from pydantic import BaseModel
from sqlalchemy import func, select

from app.api.deps import current_user
from app.db import transaction
from app.models import OrderEvent, User
from app.services import orders

router = APIRouter(prefix="/api/orders", tags=["orders"])

SSE_HEADERS = {"Cache-Control": "no-cache", "X-Accel-Buffering": "no"}


class PlaceBody(BaseModel):
    confirmation_id: str
    confirm_high_value: bool = False


@router.post("/preview")
async def preview(user: User = Depends(current_user)):
    async with transaction() as session:
        return await orders.preview_order(session, user)


@router.post("", status_code=201)
async def place(body: PlaceBody, user: User = Depends(current_user)):
    async with transaction() as session:
        return await orders.place_order(
            session, user, body.confirmation_id, confirm_high_value=body.confirm_high_value
        )


@router.get("")
async def history(user: User = Depends(current_user)):
    async with transaction() as session:
        return await orders.list_orders(session, user)


@router.get("/events")
async def events(
    request: Request,
    user: User = Depends(current_user),
    last_event_id: Optional[str] = Header(default=None),
):
    """Server-sent events for this user's order status changes."""
    async with transaction() as session:
        if last_event_id and last_event_id.isdigit():
            cursor = int(last_event_id)
        else:
            cursor = await session.scalar(
                select(func.coalesce(func.max(OrderEvent.id), 0)).where(
                    OrderEvent.user_id == user.id
                )
            )

    async def stream():
        nonlocal cursor
        idle = 0
        yield ": connected\n\n"
        while not await request.is_disconnected():
            async with transaction() as session:
                rows = (
                    await session.scalars(
                        select(OrderEvent)
                        .where(OrderEvent.user_id == user.id, OrderEvent.id > cursor)
                        .order_by(OrderEvent.id)
                    )
                ).all()
            for row in rows:
                cursor = row.id
                data = {
                    "id": row.id,
                    "order_id": row.order_id,
                    "status": row.status,
                    "at": row.at.isoformat(),
                }
                yield f"id: {row.id}\nevent: order\ndata: {json.dumps(data)}\n\n"
            idle = 0 if rows else idle + 1
            if idle >= 10:
                idle = 0
                yield ": keep-alive\n\n"
            await asyncio.sleep(1.5)

    return StreamingResponse(stream(), media_type="text/event-stream", headers=SSE_HEADERS)


@router.get("/{order_id}")
async def track(order_id: str, user: User = Depends(current_user)):
    async with transaction() as session:
        return await orders.track_order(session, user, order_id)


@router.post("/{order_id}/cancel")
async def cancel(order_id: str, user: User = Depends(current_user)):
    async with transaction() as session:
        return await orders.cancel_order(session, user, order_id)
