"""Preview, confirmation, placing, tracking and cancelling orders."""

import hashlib
import json
import secrets
from datetime import datetime, timedelta, timezone
from typing import Optional

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import get_settings
from app.models import CartItem, Confirmation, Order, OrderEvent, Restaurant, User
from app.services import cart as cart_service
from app.services import eta, wakeup
from app.services.errors import DomainError

PLACED = "PLACED"
ACCEPTED = "ACCEPTED"
PREPARING = "PREPARING"
OUT_FOR_DELIVERY = "OUT_FOR_DELIVERY"
DELIVERED = "DELIVERED"
CANCELLED = "CANCELLED"

LIFECYCLE = (PLACED, ACCEPTED, PREPARING, OUT_FOR_DELIVERY, DELIVERED)
CANCELLABLE = (PLACED, ACCEPTED)


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _cart_fingerprint(user: User, restaurant_id: str, items: list[CartItem]) -> str:
    """Changes whenever what would be ordered, the price, or the address changes."""
    payload = {
        "user": user.id,
        "restaurant": restaurant_id,
        "address": [user.address_line, user.lat, user.lng],
        "items": sorted(
            [i.dish_id, i.quantity, i.dish.price, i.participant_id or 0] for i in items
        ),
    }
    return hashlib.sha256(json.dumps(payload).encode()).hexdigest()


async def _validated_cart(
    session: AsyncSession,
    user: User,
    diet: Optional[str] = None,
    exclude_allergens: Optional[list[str]] = None,
):
    cart = await cart_service.get_cart(session, user.id, lock=True)
    items = await cart_service.cart_items(session, cart)
    if not items:
        raise DomainError("CART_EMPTY", "The cart is empty.", 409)
    restaurant = await session.get(Restaurant, cart.restaurant_id)
    if not eta.is_accepting_orders(restaurant):
        raise DomainError("RESTAURANT_CLOSED", f"{restaurant.name} is closed right now.", 409)
    if restaurant.city != user.city:
        raise DomainError(
            "OUTSIDE_DELIVERY_AREA", f"{restaurant.name} does not deliver to {user.city}.", 409
        )
    blocked = cart_service.blocked_items(user, items, diet, exclude_allergens)
    if blocked:
        detail = "; ".join(f"{b['name']}: {', '.join(b['reasons'])}" for b in blocked)
        raise DomainError("UNSAFE_CART", f"Remove unsafe items first. {detail}.", 409, {"items": blocked})
    total = sum(i.dish.price * i.quantity for i in items)
    travel = eta.travel_minutes(restaurant, user.lat, user.lng)
    eta_minutes = eta.delivery_eta(max(i.dish.prep_minutes for i in items), travel)
    return cart, items, restaurant, total, eta_minutes


async def preview_order(
    session: AsyncSession,
    user: User,
    *,
    max_total: Optional[int] = None,
    diet: Optional[str] = None,
    exclude_allergens: Optional[list[str]] = None,
) -> dict:
    settings = get_settings()
    cart, items, restaurant, total, eta_minutes = await _validated_cart(
        session, user, diet, exclude_allergens
    )
    if max_total is not None and total > max_total:
        raise DomainError(
            "OVER_BUDGET",
            f"Total is Rs {total}, above the limit of Rs {max_total}.",
            409,
            {"total": total, "max_total": max_total},
        )
    confirmation = Confirmation(
        id=f"cnf_{secrets.token_urlsafe(18)}",
        user_id=user.id,
        cart_hash=_cart_fingerprint(user, restaurant.id, items),
        total=total,
        expires_at=utcnow() + timedelta(seconds=settings.confirmation_ttl_seconds),
    )
    session.add(confirmation)
    await session.flush()
    view = await cart_service.cart_view(session, user)
    high_value = total > settings.high_value_threshold
    warnings = list(view["warnings"])
    if high_value:
        warnings.append(
            f"This order is above Rs {settings.high_value_threshold}. "
            "Ask the user to confirm the amount a second time."
        )
    return {
        "confirmation_id": confirmation.id,
        "expires_at": confirmation.expires_at.isoformat(),
        "restaurant_id": restaurant.id,
        "restaurant_name": restaurant.name,
        "items": view["items"],
        "total": total,
        "eta_minutes": eta_minutes,
        "address": user.address_line,
        "requires_high_value_confirmation": high_value,
        "warnings": warnings,
    }


async def place_order(
    session: AsyncSession, user: User, confirmation_id: str, *, confirm_high_value: bool = False
) -> dict:
    settings = get_settings()
    invalid = DomainError(
        "INVALID_CONFIRMATION",
        "That confirmation id is not valid. Call preview_order and use the id it returns.",
        409,
    )
    # The row lock makes two concurrent calls with one id resolve to a single order.
    confirmation = await session.scalar(
        select(Confirmation).where(Confirmation.id == (confirmation_id or "")).with_for_update()
    )
    if confirmation is None or confirmation.user_id != user.id:
        raise invalid
    if confirmation.consumed_at is not None:
        raise DomainError("CONFIRMATION_USED", "That confirmation id was already used.", 409)
    if confirmation.expires_at <= utcnow():
        raise DomainError(
            "CONFIRMATION_EXPIRED", "That confirmation expired. Call preview_order again.", 409
        )

    cart, items, restaurant, total, eta_minutes = await _validated_cart(session, user)
    if _cart_fingerprint(user, restaurant.id, items) != confirmation.cart_hash:
        raise DomainError(
            "CART_CHANGED", "The cart changed after the preview. Call preview_order again.", 409
        )
    if total > settings.high_value_threshold and not confirm_high_value:
        raise DomainError(
            "HIGH_VALUE_CONFIRMATION_REQUIRED",
            f"Total is Rs {total}, above Rs {settings.high_value_threshold}. Ask the user to "
            "confirm the amount again, then call place_order with confirm_high_value=true.",
            409,
            {"total": total},
        )

    confirmation.consumed_at = utcnow()
    order = Order(
        id=f"ORD-{secrets.token_hex(5).upper()}",
        user_id=user.id,
        restaurant_id=restaurant.id,
        confirmation_id=confirmation.id,
        status=PLACED,
        total=total,
        items=[
            {
                "dish_id": i.dish_id,
                "name": i.dish.name,
                "quantity": i.quantity,
                "unit_price": i.dish.price,
                "added_by": i.participant.name if i.participant else None,
            }
            for i in items
        ],
        address_line=user.address_line,
        eta_minutes=eta_minutes,
        next_transition_at=utcnow() + timedelta(seconds=settings.simulator_step_seconds),
    )
    session.add(order)
    await session.flush()
    wakeup.wake_after_commit(session)
    session.add(OrderEvent(order_id=order.id, user_id=user.id, status=PLACED))
    await cart_service.clear_cart(session, user)
    return await order_view(session, order)


async def order_view(session: AsyncSession, order: Order) -> dict:
    events = (
        await session.scalars(
            select(OrderEvent).where(OrderEvent.order_id == order.id).order_by(OrderEvent.id)
        )
    ).all()
    restaurant = await session.get(Restaurant, order.restaurant_id)
    placed_at = order.placed_at or utcnow()
    elapsed = (utcnow() - placed_at).total_seconds() / 60
    done = order.status in (DELIVERED, CANCELLED)
    return {
        "order_id": order.id,
        "status": order.status,
        "restaurant_id": order.restaurant_id,
        "restaurant_name": restaurant.name,
        "items": order.items,
        "total": order.total,
        "address": order.address_line,
        "eta_minutes": order.eta_minutes,
        "eta_remaining_minutes": 0 if done else max(1, round(order.eta_minutes - elapsed)),
        "placed_at": placed_at.isoformat(),
        "can_cancel": order.status in CANCELLABLE,
        "timeline": [{"status": e.status, "at": e.at.isoformat()} for e in events],
    }


async def _find_order(
    session: AsyncSession, user: User, order_id: Optional[str], *, lock: bool = False
) -> Order:
    stmt = select(Order).where(Order.user_id == user.id)
    if order_id:
        stmt = stmt.where(Order.id == order_id.strip().upper())
    else:
        stmt = stmt.order_by(Order.placed_at.desc()).limit(1)
    if lock:
        stmt = stmt.with_for_update(of=Order)
    order = await session.scalar(stmt)
    if order is None:
        raise DomainError("ORDER_NOT_FOUND", "No matching order was found.", 404)
    return order


async def track_order(session: AsyncSession, user: User, order_id: Optional[str] = None) -> dict:
    return await order_view(session, await _find_order(session, user, order_id))


async def cancel_order(session: AsyncSession, user: User, order_id: str) -> dict:
    order = await _find_order(session, user, order_id, lock=True)
    if order.status == CANCELLED:
        return await order_view(session, order)
    if order.status not in CANCELLABLE:
        raise DomainError(
            "CANNOT_CANCEL", f"Order is {order.status}; it can only be cancelled before preparing.", 409
        )
    order.status = CANCELLED
    order.next_transition_at = None
    session.add(OrderEvent(order_id=order.id, user_id=user.id, status=CANCELLED))
    await session.flush()
    return await order_view(session, order)


async def list_orders(session: AsyncSession, user: User, limit: int = 20) -> list[dict]:
    orders = (
        await session.scalars(
            select(Order).where(Order.user_id == user.id).order_by(Order.placed_at.desc()).limit(limit)
        )
    ).all()
    return [await order_view(session, o) for o in orders]


async def has_moving_orders(session: AsyncSession) -> bool:
    stmt = select(Order.id).where(Order.next_transition_at.is_not(None)).limit(1)
    return await session.scalar(stmt) is not None


async def advance_due_orders(session: AsyncSession) -> int:
    """One simulator tick. SKIP LOCKED lets several app instances run it safely."""
    now = utcnow()
    due = (
        await session.scalars(
            select(Order)
            .where(Order.next_transition_at.is_not(None), Order.next_transition_at <= now)
            .with_for_update(of=Order, skip_locked=True)
            .limit(100)
        )
    ).all()
    step = timedelta(seconds=get_settings().simulator_step_seconds)
    for order in due:
        if order.status not in LIFECYCLE[:-1]:
            order.next_transition_at = None
            continue
        order.status = LIFECYCLE[LIFECYCLE.index(order.status) + 1]
        order.next_transition_at = None if order.status == DELIVERED else now + step
        session.add(OrderEvent(order_id=order.id, user_id=order.user_id, status=order.status))
    return len(due)
