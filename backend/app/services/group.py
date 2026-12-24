"""Group orders: friends add dishes to the host's cart through a shared link.

Each friend's items are checked against that friend's own diet and allergens. Only the host can
preview and place the order.
"""

import secrets
from datetime import datetime, timedelta, timezone
from typing import Optional

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import Dish, GroupOrder, GroupParticipant, Restaurant, User
from app.services import cart, catalog, eta, users
from app.services.errors import DomainError
from app.services.guardrails import constraints_of, normalize_allergens, normalize_diet

GROUP_TTL = timedelta(hours=3)
MAX_PARTICIPANTS = 20


async def active_group(session: AsyncSession, host_id: int) -> Optional[GroupOrder]:
    return await session.scalar(
        select(GroupOrder)
        .where(
            GroupOrder.host_user_id == host_id,
            GroupOrder.active,
            GroupOrder.expires_at > datetime.now(timezone.utc),
        )
        .order_by(GroupOrder.expires_at.desc())
        .limit(1)
    )


async def create_group(session: AsyncSession, host: User) -> GroupOrder:
    group = await active_group(session, host.id)
    if group is None:
        group = GroupOrder(
            code=secrets.token_urlsafe(9),
            host_user_id=host.id,
            expires_at=datetime.now(timezone.utc) + GROUP_TTL,
        )
        session.add(group)
        await session.flush()
    return group


async def _open_group(session: AsyncSession, code: str) -> tuple[GroupOrder, User]:
    group = await session.get(GroupOrder, code)
    if group is None or not group.active or group.expires_at <= datetime.now(timezone.utc):
        raise DomainError("GROUP_NOT_FOUND", "This group order link has expired.", 404)
    return group, await session.get(User, group.host_user_id)


async def group_view(session: AsyncSession, code: str) -> dict:
    """What anyone holding the link may see: no address, no email."""
    _, host = await _open_group(session, code)
    view = await cart.cart_view(session, host)
    return {
        "host_name": host.name.split(" ")[0],
        "city": host.city,
        "restaurant_id": view["restaurant_id"],
        "restaurant_name": view["restaurant_name"],
        "items": [
            {k: i[k] for k in ("dish_id", "name", "quantity", "line_total", "added_by")}
            for i in view["items"]
        ],
        "total": view["total"],
    }


async def join(session: AsyncSession, code: str, name: str, diet: str, allergens: list[str]) -> str:
    await _open_group(session, code)
    normalized = normalize_diet(diet)
    if not normalized:
        raise DomainError("INVALID_DIET", "diet must be veg, jain, eggetarian or nonveg.", 422)
    count = await session.scalar(
        select(func.count(GroupParticipant.id)).where(GroupParticipant.group_code == code)
    )
    if count >= MAX_PARTICIPANTS:
        raise DomainError("GROUP_FULL", "This group order is full.", 409)
    token = secrets.token_urlsafe(24)
    session.add(
        GroupParticipant(
            group_code=code,
            name=name.strip()[:40],
            diet=normalized,
            allergens=normalize_allergens(allergens),
            token_hash=users.hash_token(token),
        )
    )
    await session.flush()
    return token


async def _participant(session: AsyncSession, code: str, token: str) -> GroupParticipant:
    participant = await session.scalar(
        select(GroupParticipant).where(
            GroupParticipant.group_code == code,
            GroupParticipant.token_hash == users.hash_token(token or ""),
        )
    )
    if participant is None:
        raise DomainError("UNAUTHORIZED", "Join the group first.", 401)
    return participant


async def menu(session: AsyncSession, code: str, token: str, restaurant_id: Optional[str]) -> dict:
    _, host = await _open_group(session, code)
    participant = await _participant(session, code, token)
    host_cart = await cart.cart_view(session, host)
    restaurant_id = host_cart["restaurant_id"] or restaurant_id

    restaurants = (
        await session.scalars(
            select(Restaurant)
            .where(Restaurant.city == host.city)
            .order_by(Restaurant.rating.desc(), Restaurant.id)
        )
    ).all()
    listed = [
        {"restaurant_id": r.id, "name": r.name, "cuisine": r.cuisine, "rating": r.rating}
        for r in restaurants
        if eta.is_accepting_orders(r)
    ]
    dishes = []
    if restaurant_id:
        constraints = constraints_of(participant)
        rows = (
            await session.scalars(
                select(Dish).where(Dish.restaurant_id == restaurant_id).order_by(Dish.name)
            )
        ).all()
        views = [catalog.dish_view(d, 0, constraints) for d in rows]
        dishes = [
            {k: v[k] for k in ("dish_id", "name", "price", "spice_level", "veg_type")}
            for v in views
            if v["allowed"]
        ]
    return {"restaurants": listed, "dishes": dishes}


async def add_item(
    session: AsyncSession, code: str, token: str, dish_id: str, quantity: int, mode: str
) -> dict:
    _, host = await _open_group(session, code)
    participant = await _participant(session, code, token)
    await cart.set_item(session, host, dish_id, quantity, mode=mode, participant=participant)
    return await group_view(session, code)
