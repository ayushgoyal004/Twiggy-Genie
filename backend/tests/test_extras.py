"""Group orders, preference memory and time-of-day helpers."""

from datetime import datetime

import pytest

from app.db import transaction
from app.genie import render
from app.services import cart, context, eta, group, orders
from app.services.errors import DomainError
from tests.test_commerce import add, find_dish, place, preview


async def test_friend_items_follow_the_friends_own_rules(make_user):
    host = await make_user()
    chicken = await find_dish(veg_type=lambda v: v == "nonveg")
    safe = await find_dish(
        restaurant_id=lambda r: r == chicken.restaurant_id, veg_type=lambda v: v == "veg"
    )
    await add(host, chicken.id)
    async with transaction() as session:
        code = (await group.create_group(session, host)).code
        token = await group.join(session, code, "Asha", "veg", [])

    with pytest.raises(DomainError) as info:
        async with transaction() as session:
            await group.add_item(session, code, token, chicken.id, 1, "add")
    assert info.value.code == "DIET_CONFLICT"

    async with transaction() as session:
        view = await group.add_item(session, code, token, safe.id, 2, "add")
    assert {i["added_by"] for i in view["items"]} == {None, "Asha"}
    assert "address" not in view

    # The host's chicken is fine for the host, so the shared cart can still be previewed and placed.
    shown = await preview(host)
    text = render.preview_text(shown, False, ["peanut"], "veg")
    assert "whoever added it" in text and "Checked:" not in text

    placed = await place(host, shown["confirmation_id"])
    assert len(placed["items"]) == 2


async def test_strangers_cannot_add_to_a_group(make_user):
    host = await make_user()
    async with transaction() as session:
        code = (await group.create_group(session, host)).code
    with pytest.raises(DomainError) as info:
        async with transaction() as session:
            await group.add_item(session, code, "guess", (await find_dish()).id, 1, "add")
    assert info.value.code == "UNAUTHORIZED"


async def test_usual_order_is_remembered(make_user):
    user = await make_user()
    dish = await find_dish()
    for _ in range(2):
        await add(user, dish.id, 2)
        await place(user, (await preview(user))["confirmation_id"])
    async with transaction() as session:
        usual = await context.usual_order(session, user)
        assert (await cart.cart_view(session, user))["items"] == []
    assert usual["dish_id"] == dish.id and usual["times_ordered"] == 2


def test_meal_slots_and_open_hours():
    at = lambda hour: datetime(2026, 12, 23, hour, 30, tzinfo=eta.IST)
    assert [context.meal_slot(at(h)) for h in (8, 13, 17, 20, 1)] == [
        "breakfast", "lunch", "evening snack", "dinner", "late night",
    ]
    assert eta.within_open_hours("18:00-02:00", at(1))
    assert not eta.within_open_hours("10:00-23:00", at(23))
    assert orders.LIFECYCLE[0] == "PLACED"
