import asyncio
from datetime import timedelta

import pytest
from sqlalchemy import select, update

from app.db import transaction
from app.models import Confirmation, Dish, Order, Restaurant
from app.services import cart, catalog, orders, wakeup
from app.services.errors import DomainError


async def find_dish(restaurant_city="Bengaluru", is_open=True, **filters) -> Dish:
    async with transaction() as session:
        stmt = (
            select(Dish)
            .join(Restaurant)
            .where(Restaurant.city == restaurant_city, Restaurant.is_open == is_open)
            .order_by(Dish.id)
        )
        dishes = (await session.scalars(stmt)).all()
    for dish in dishes:
        if all(check(getattr(dish, field)) for field, check in filters.items()):
            return dish
    raise AssertionError("dataset has no such dish")


async def add(user, dish_id, quantity=1, **kwargs):
    async with transaction() as session:
        return await cart.set_item(session, user, dish_id, quantity, **kwargs)


async def preview(user, **kwargs):
    async with transaction() as session:
        return await orders.preview_order(session, user, **kwargs)


async def place(user, confirmation_id, **kwargs):
    async with transaction() as session:
        return await orders.place_order(session, user, confirmation_id, **kwargs)


async def error_code(awaitable) -> str:
    with pytest.raises(DomainError) as info:
        await awaitable
    return info.value.code


async def user_with_cart(make_user, quantity=1):
    user = await make_user()
    dish = await find_dish()
    await add(user, dish.id, quantity)
    return user, dish


# --- confirmation ids -----------------------------------------------------------------------


async def test_place_order_needs_a_real_confirmation(make_user):
    user, _ = await user_with_cart(make_user)
    for bogus in ("", "cnf_made_up", None):
        assert await error_code(place(user, bogus)) == "INVALID_CONFIRMATION"


async def test_confirmation_of_another_user_is_rejected(make_user):
    owner, dish = await user_with_cart(make_user)
    intruder = await make_user()
    await add(intruder, dish.id)
    confirmation = (await preview(owner))["confirmation_id"]
    assert await error_code(place(intruder, confirmation)) == "INVALID_CONFIRMATION"


async def test_expired_confirmation_is_rejected(make_user):
    user, _ = await user_with_cart(make_user)
    confirmation = (await preview(user))["confirmation_id"]
    async with transaction() as session:
        await session.execute(
            update(Confirmation)
            .where(Confirmation.id == confirmation)
            .values(expires_at=orders.utcnow() - timedelta(seconds=1))
        )
    assert await error_code(place(user, confirmation)) == "CONFIRMATION_EXPIRED"


async def test_cart_change_voids_the_confirmation(make_user):
    user, dish = await user_with_cart(make_user)
    confirmation = (await preview(user))["confirmation_id"]
    await add(user, dish.id)
    assert await error_code(place(user, confirmation)) == "CART_CHANGED"


async def test_confirmation_works_once_even_when_raced(make_user):
    user, dish = await user_with_cart(make_user)
    confirmation = (await preview(user))["confirmation_id"]
    results = await asyncio.gather(
        place(user, confirmation), place(user, confirmation), return_exceptions=True
    )
    placed = [r for r in results if isinstance(r, dict)]
    failed = [r for r in results if isinstance(r, DomainError)]
    assert len(placed) == 1 and failed[0].code == "CONFIRMATION_USED"
    await add(user, dish.id)
    assert await error_code(place(user, confirmation)) == "CONFIRMATION_USED"


async def test_high_value_orders_need_a_second_confirmation(make_user):
    user = await make_user()
    dish = await find_dish(price=lambda p: p > 250)
    await add(user, dish.id, 10)
    result = await preview(user)
    assert result["requires_high_value_confirmation"]
    cid = result["confirmation_id"]
    assert await error_code(place(user, cid)) == "HIGH_VALUE_CONFIRMATION_REQUIRED"
    assert (await place(user, cid, confirm_high_value=True))["status"] == "PLACED"


# --- diet and allergen guardrails -----------------------------------------------------------


async def test_allergen_is_never_added(make_user):
    user = await make_user(allergens=["peanuts"])
    dish = await find_dish(allergens=lambda a: "peanut" in a)
    assert await error_code(add(user, dish.id)) == "ALLERGEN_CONFLICT"


@pytest.mark.parametrize(
    "diet,filters",
    [
        ("veg", {"veg_type": lambda v: v == "nonveg"}),
        ("veg", {"veg_type": lambda v: v == "egg"}),
        ("eggetarian", {"veg_type": lambda v: v == "nonveg"}),
        ("jain", {"veg_type": lambda v: v == "veg", "jain_friendly": lambda j: not j}),
    ],
)
async def test_diet_is_never_broken(make_user, diet, filters):
    user = await make_user(diet=diet)
    dish = await find_dish(**filters)
    assert await error_code(add(user, dish.id)) == "DIET_CONFLICT"


async def test_requests_can_tighten_but_not_loosen(make_user):
    veg_user = await make_user(diet="veg", allergens=["dairy"])
    chicken = await find_dish(veg_type=lambda v: v == "nonveg", allergens=lambda a: not a)
    assert await error_code(add(veg_user, chicken.id, diet="nonveg")) == "DIET_CONFLICT"
    omnivore = await make_user()
    soy = await find_dish(allergens=lambda a: "soy" in a)
    assert await error_code(add(omnivore, soy.id, exclude_allergens=["soya"])) == "ALLERGEN_CONFLICT"
    await add(omnivore, soy.id)
    assert await error_code(preview(omnivore, exclude_allergens=["soy"])) == "UNSAFE_CART"


async def test_unsafe_items_block_preview_after_profile_change(make_user):
    user = await make_user()
    dish = await find_dish(allergens=lambda a: "dairy" in a)
    await add(user, dish.id)
    user.allergens = ["dairy"]
    assert await error_code(preview(user)) == "UNSAFE_CART"


async def test_search_only_returns_safe_dishes(make_user):
    user = await make_user(diet="jain", allergens=["gluten", "nuts"], city="Delhi")
    async with transaction() as session:
        result = await catalog.search(session, user, limit=20, dishes_per_restaurant=25)
    dishes = [d for r in result["restaurants"] for d in r["dishes"]]
    assert dishes
    for d in dishes:
        assert d["veg_type"] == "veg" and d["jain_friendly"]
        assert not {"gluten", "peanut", "tree_nut"} & set(d["allergens"])


async def test_search_respects_price_spice_and_eta(make_user):
    user = await make_user(diet="veg", allergens=["peanut"])
    async with transaction() as session:
        result = await catalog.search(
            session, user, max_price=300, min_spice=3, max_eta_minutes=30, limit=20
        )
    dishes = [d for r in result["restaurants"] for d in r["dishes"]]
    assert dishes
    assert all(d["price"] <= 300 and d["spice_level"] >= 3 and d["eta_minutes"] <= 30 for d in dishes)


async def test_meal_words_do_not_empty_the_search(make_user):
    user = await make_user(diet="veg", allergens=["dairy"])
    async with transaction() as session:
        result = await catalog.search(session, user, query="vegetarian dinner without dairy", max_price=350)
    assert result["restaurants"]


async def test_search_explains_why_nothing_is_safe(make_user):
    user = await make_user(allergens=["shellfish"], city="Chennai")
    async with transaction() as session:
        result = await catalog.search(session, user, query="prawn curry")
    assert not result["restaurants"]
    assert any("shellfish" in hint for hint in result["hints"])


# --- restaurants and lifecycle --------------------------------------------------------------


async def test_closed_restaurants_refuse_orders(make_user):
    user = await make_user()
    dish = await find_dish(is_open=False)
    assert await error_code(add(user, dish.id)) == "RESTAURANT_CLOSED"


async def test_one_city_and_one_restaurant_per_cart(make_user):
    user, first = await user_with_cart(make_user)
    far = await find_dish(restaurant_city="Mumbai")
    assert await error_code(add(user, far.id)) == "OUTSIDE_DELIVERY_AREA"
    other = await find_dish(restaurant_id=lambda r: r != first.restaurant_id)
    assert await error_code(add(user, other.id)) == "DIFFERENT_RESTAURANT"
    view = await add(user, other.id, replace_cart=True)
    assert [i["dish_id"] for i in view["items"]] == [other.id]


async def test_set_quantity_and_remove(make_user):
    user, dish = await user_with_cart(make_user)
    assert (await add(user, dish.id, 3, mode="set"))["item_count"] == 3
    assert (await add(user, dish.id, 0, mode="set"))["items"] == []


async def test_stated_budget_blocks_preview(make_user):
    user, dish = await user_with_cart(make_user, quantity=3)
    assert await error_code(preview(user, max_total=dish.price)) == "OVER_BUDGET"


async def test_simulator_walks_the_lifecycle(make_user):
    user, _ = await user_with_cart(make_user)
    placed = await place(user, (await preview(user))["confirmation_id"])
    for _ in range(4):
        async with transaction() as session:
            await session.execute(
                update(Order)
                .where(Order.id == placed["order_id"])
                .values(next_transition_at=orders.utcnow() - timedelta(seconds=1))
            )
            await orders.advance_due_orders(session)
    async with transaction() as session:
        final = await orders.track_order(session, user, placed["order_id"])
    assert [e["status"] for e in final["timeline"]] == list(orders.LIFECYCLE)


async def test_placing_an_order_wakes_an_idle_simulator(make_user):
    user, _ = await user_with_cart(make_user)
    confirmation_id = (await preview(user))["confirmation_id"]
    wakeup.reset()
    sleeper = asyncio.create_task(wakeup.sleep(30))
    await place(user, confirmation_id)
    await asyncio.wait_for(sleeper, 2)
    async with transaction() as session:
        assert await orders.has_moving_orders(session)


async def test_cancel_is_only_allowed_before_preparing(make_user):
    user, _ = await user_with_cart(make_user)
    placed = await place(user, (await preview(user))["confirmation_id"])
    async with transaction() as session:
        await session.execute(
            update(Order).where(Order.id == placed["order_id"]).values(status=orders.PREPARING)
        )

    async def cancel():
        async with transaction() as session:
            return await orders.cancel_order(session, user, placed["order_id"])

    assert await error_code(cancel()) == "CANNOT_CANCEL"
