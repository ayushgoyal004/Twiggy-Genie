"""Cart operations. A user has one cart, tied to one restaurant at a time."""

from typing import Optional

from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import get_settings
from app.models import Cart, CartItem, Dish, GroupParticipant, Restaurant, User
from app.services import eta
from app.services.errors import DomainError
from app.services.guardrails import Constraints, constraints_of, dish_violations


async def get_cart(session: AsyncSession, user_id: int, *, lock: bool = False) -> Cart:
    stmt = select(Cart).where(Cart.user_id == user_id)
    if lock:
        stmt = stmt.with_for_update()
    cart = await session.scalar(stmt)
    if cart is None:
        cart = Cart(user_id=user_id, version=0)
        session.add(cart)
        await session.flush()
    return cart


async def cart_items(session: AsyncSession, cart: Cart) -> list[CartItem]:
    stmt = select(CartItem).where(CartItem.cart_id == cart.id).order_by(CartItem.id)
    return list((await session.scalars(stmt.execution_options(populate_existing=True))).all())


def item_constraints(
    user: User,
    participant: Optional[GroupParticipant],
    diet: Optional[str] = None,
    exclude_allergens: Optional[list[str]] = None,
) -> Constraints:
    """A friend's item follows the friend's rules; everything else follows the account owner's."""
    if participant is not None:
        return constraints_of(participant)
    return constraints_of(user).tighten(diet, exclude_allergens)


def blocked_items(
    user: User,
    items: list[CartItem],
    diet: Optional[str] = None,
    exclude_allergens: Optional[list[str]] = None,
) -> list[dict]:
    out = []
    for item in items:
        constraints = item_constraints(user, item.participant, diet, exclude_allergens)
        reasons = dish_violations(item.dish, constraints)
        if reasons:
            out.append({"dish_id": item.dish_id, "name": item.dish.name, "reasons": reasons})
    return out


async def cart_view(session: AsyncSession, user: User) -> dict:
    cart = await get_cart(session, user.id)
    items = await cart_items(session, cart)
    restaurant = await session.get(Restaurant, cart.restaurant_id) if cart.restaurant_id else None
    total = sum(i.dish.price * i.quantity for i in items)
    warnings: list[str] = []
    eta_minutes = None
    if restaurant and items:
        travel = eta.travel_minutes(restaurant, user.lat, user.lng)
        eta_minutes = eta.delivery_eta(max(i.dish.prep_minutes for i in items), travel)
        if not eta.is_accepting_orders(restaurant):
            warnings.append(f"{restaurant.name} is closed right now.")
    for bad in blocked_items(user, items):
        warnings.append(f"{bad['name']} is not safe: {', '.join(bad['reasons'])}.")
    if total > user.budget:
        warnings.append(f"Total Rs {total} is above your usual budget of Rs {user.budget}.")
    return {
        "restaurant_id": restaurant.id if restaurant and items else None,
        "restaurant_name": restaurant.name if restaurant and items else None,
        "items": [
            {
                "dish_id": i.dish_id,
                "name": i.dish.name,
                "quantity": i.quantity,
                "unit_price": i.dish.price,
                "line_total": i.dish.price * i.quantity,
                "veg_type": i.dish.veg_type,
                "spice_level": i.dish.spice_level,
                "allergens": list(i.dish.allergens),
                "added_by": i.participant.name if i.participant else None,
            }
            for i in items
        ],
        "item_count": sum(i.quantity for i in items),
        "total": total,
        "eta_minutes": eta_minutes,
        "address": user.address_line,
        "warnings": warnings,
        "version": cart.version,
    }


async def set_item(
    session: AsyncSession,
    user: User,
    dish_id: str,
    quantity: int = 1,
    *,
    mode: str = "add",
    replace_cart: bool = False,
    diet: Optional[str] = None,
    exclude_allergens: Optional[list[str]] = None,
    participant: Optional[GroupParticipant] = None,
) -> dict:
    """Adds to or sets the quantity of a dish. mode="set" with quantity 0 removes it."""
    settings = get_settings()
    if mode not in ("add", "set"):
        raise DomainError("INVALID_MODE", "mode must be 'add' or 'set'.")
    if quantity < 0 or (quantity == 0 and mode == "add"):
        raise DomainError("INVALID_QUANTITY", "Quantity must be at least 1 (0 removes, with mode='set').")

    dish = await session.get(Dish, dish_id.strip().upper())
    if dish is None:
        raise DomainError("DISH_NOT_FOUND", f"No dish with id {dish_id}.", 404)

    cart = await get_cart(session, user.id, lock=True)
    items = await cart_items(session, cart)
    participant_id = participant.id if participant else None
    existing = next(
        (i for i in items if i.dish_id == dish.id and i.participant_id == participant_id), None
    )
    new_quantity = quantity if mode == "set" else (existing.quantity if existing else 0) + quantity

    if new_quantity > 0:
        restaurant = dish.restaurant
        if restaurant.city != user.city:
            raise DomainError(
                "OUTSIDE_DELIVERY_AREA",
                f"{restaurant.name} is in {restaurant.city}; you are in {user.city}.",
            )
        if not eta.is_accepting_orders(restaurant):
            raise DomainError("RESTAURANT_CLOSED", f"{restaurant.name} is closed right now.", 409)
        reasons = dish_violations(
            dish, item_constraints(user, participant, diet, exclude_allergens)
        )
        if reasons:
            code = "ALLERGEN_CONFLICT" if reasons[0].startswith("contains") else "DIET_CONFLICT"
            raise DomainError(
                code,
                f"{dish.name} cannot be added: {', '.join(reasons)}.",
                409,
                {"dish_id": dish.id, "reasons": reasons},
            )
        if new_quantity > settings.max_item_quantity:
            raise DomainError(
                "QUANTITY_TOO_LARGE",
                f"At most {settings.max_item_quantity} of one dish per order.",
            )
        if items and cart.restaurant_id != dish.restaurant_id:
            if participant is not None or not replace_cart:
                current = await session.get(Restaurant, cart.restaurant_id)
                raise DomainError(
                    "DIFFERENT_RESTAURANT",
                    f"Your cart has items from {current.name}. One order comes from one restaurant. "
                    "Set replace_cart=true to clear it and start again.",
                    409,
                    {"current_restaurant_id": cart.restaurant_id},
                )
            await session.execute(delete(CartItem).where(CartItem.cart_id == cart.id))
            existing, items = None, []
        cart.restaurant_id = dish.restaurant_id

    if new_quantity == 0:
        if existing is None:
            raise DomainError("NOT_IN_CART", f"{dish.name} is not in the cart.", 404)
        await session.delete(existing)
        if len(items) == 1:
            cart.restaurant_id = None
    elif existing:
        existing.quantity = new_quantity
    else:
        session.add(
            CartItem(
                cart_id=cart.id,
                dish_id=dish.id,
                quantity=new_quantity,
                participant_id=participant_id,
            )
        )
    cart.version += 1
    await session.flush()
    return await cart_view(session, user)


async def clear_cart(session: AsyncSession, user: User) -> dict:
    cart = await get_cart(session, user.id, lock=True)
    await session.execute(delete(CartItem).where(CartItem.cart_id == cart.id))
    cart.restaurant_id = None
    cart.version += 1
    await session.flush()
    return await cart_view(session, user)
