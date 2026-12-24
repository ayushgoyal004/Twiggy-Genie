"""Search and menus. Results are always filtered by the caller's diet and allergens."""

import difflib
import re
from collections import Counter
from typing import Optional

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import Dish, Restaurant, User
from app.services import eta
from app.services.errors import DomainError
from app.services.guardrails import Constraints, constraints_of, dish_violations

CUISINES = (
    "South Indian",
    "North Indian",
    "Chinese",
    "Street Food",
    "Healthy",
    "Seafood",
    "Biryani",
    "Desserts",
)

_QUERY_SYNONYMS = {"biriyani": "biryani", "briyani": "biryani", "panner": "paneer"}
_QUERY_FILLER = {
    "food", "dish", "dishes", "item", "items", "a", "an", "the", "some", "curry's",
    # Words that describe a meal but never appear in a dish name; other filters cover them.
    "dinner", "lunch", "breakfast", "meal", "snack", "vegetarian", "healthy", "light", "something",
    "spicy", "dairy", "free", "without", "cheap", "nice", "good", "tasty", "starter", "main",
    "course", "option", "for", "with", "no", "any", "anything",
}


def _match_cuisine(value: str) -> Optional[str]:
    key = value.strip().lower()
    for cuisine in CUISINES:
        if key in (cuisine.lower(), cuisine.lower().rstrip("s")):
            return cuisine
    return None


def _query_tokens(query: str) -> list[str]:
    tokens = []
    for raw in re.findall(r"[a-z]+", query.lower()):
        word = _QUERY_SYNONYMS.get(raw, raw)
        if word in _QUERY_FILLER:
            continue
        if len(word) > 3 and word.endswith("s"):
            word = word[:-1]
        tokens.append(word)
    return tokens


def dish_view(dish: Dish, travel: float, constraints: Constraints) -> dict:
    reasons = dish_violations(dish, constraints)
    return {
        "dish_id": dish.id,
        "name": dish.name,
        "price": dish.price,
        "veg_type": dish.veg_type,
        "jain_friendly": dish.jain_friendly,
        "spice_level": dish.spice_level,
        "allergens": list(dish.allergens),
        "rating": dish.rating,
        "eta_minutes": eta.delivery_eta(dish.prep_minutes, travel),
        "allowed": not reasons,
        "blocked_reasons": reasons,
    }


def restaurant_view(restaurant: Restaurant, travel: float) -> dict:
    return {
        "restaurant_id": restaurant.id,
        "name": restaurant.name,
        "city": restaurant.city,
        "cuisine": restaurant.cuisine,
        "rating": restaurant.rating,
        "price_band": restaurant.price_band,
        "is_open": eta.is_accepting_orders(restaurant),
        "open_hours": restaurant.open_hours,
        "description": restaurant.safe_description,
        "travel_minutes": round(travel),
    }


async def search(
    session: AsyncSession,
    user: User,
    *,
    query: Optional[str] = None,
    cuisine: Optional[str] = None,
    restaurant_name: Optional[str] = None,
    min_rating: Optional[float] = None,
    max_price: Optional[int] = None,
    min_spice: Optional[int] = None,
    max_spice: Optional[int] = None,
    max_eta_minutes: Optional[int] = None,
    diet: Optional[str] = None,
    exclude_allergens: Optional[list[str]] = None,
    sort: str = "rating",
    limit: int = 5,
    dishes_per_restaurant: int = 4,
) -> dict:
    constraints = constraints_of(user).tighten(diet, exclude_allergens)
    hints: list[str] = []

    if query and not cuisine:
        as_cuisine = _match_cuisine(query)
        if as_cuisine:
            cuisine, query = as_cuisine, None
    if cuisine:
        matched = _match_cuisine(cuisine)
        if matched:
            cuisine = matched
        else:
            query = f"{query or ''} {cuisine}".strip()
            cuisine = None

    restaurants = list(
        (await session.scalars(select(Restaurant).where(Restaurant.city == user.city))).all()
    )

    if restaurant_name:
        wanted = restaurant_name.strip().lower()
        matches = [r for r in restaurants if r.name.lower() == wanted] or [
            r for r in restaurants if re.search(rf"\b{re.escape(wanted)}\b", r.name.lower())
        ]
        if not matches:
            close = difflib.get_close_matches(restaurant_name, [r.name for r in restaurants], 3, 0.5)
            hint = f"There is no restaurant called '{restaurant_name}' in {user.city}."
            if close:
                hint += f" Similar names here: {', '.join(close)}."
            hints.append(hint)
        restaurants = matches

    if cuisine:
        restaurants = [r for r in restaurants if r.cuisine == cuisine]
        if not restaurants and not restaurant_name:
            hints.append(f"There are no {cuisine} restaurants in {user.city}.")
    # A restaurant the user named is never hidden by a rating filter.
    if min_rating is not None and not restaurant_name:
        restaurants = [r for r in restaurants if r.rating >= min_rating]

    closed = [r for r in restaurants if not eta.is_accepting_orders(r)]
    if closed and restaurant_name:
        hints.append(f"Closed right now: {', '.join(r.name for r in closed)}.")
    open_restaurants = {r.id: r for r in restaurants if eta.is_accepting_orders(r)}
    travel = {rid: eta.travel_minutes(r, user.lat, user.lng) for rid, r in open_restaurants.items()}

    dishes: list[Dish] = []
    if open_restaurants:
        stmt = select(Dish).where(Dish.restaurant_id.in_(open_restaurants))
        for token in _query_tokens(query or ""):
            stmt = stmt.where(Dish.name.ilike(f"%{token}%"))
        dishes = list((await session.scalars(stmt)).all())
    if query and open_restaurants and not dishes:
        hints.append(f"No dish matching '{query}' is served by open restaurants in {user.city}.")

    safe = [d for d in dishes if not dish_violations(d, constraints)]
    if dishes and not safe:
        reasons = Counter(r for d in dishes for r in dish_violations(d, constraints))
        summary = ", ".join(f"{reason} ({count})" for reason, count in reasons.most_common(4))
        hints.append(
            f"{len(dishes)} dishes match, but none is safe for this user: {summary}. "
            "Offer a safe alternative instead."
        )

    def passes(d: Dish) -> bool:
        return (
            (max_price is None or d.price <= max_price)
            and (min_spice is None or d.spice_level >= min_spice)
            and (max_spice is None or d.spice_level <= max_spice)
            and (
                max_eta_minutes is None
                or eta.delivery_eta(d.prep_minutes, travel[d.restaurant_id]) <= max_eta_minutes
            )
        )

    results = [d for d in safe if passes(d)]
    if safe and not results:
        cheapest = min(d.price for d in safe)
        fastest = min(eta.delivery_eta(d.prep_minutes, travel[d.restaurant_id]) for d in safe)
        hints.append(
            f"Safe dishes exist but none meets the price, spice or time limits. "
            f"Cheapest is Rs {cheapest}; fastest arrives in about {fastest} minutes."
        )

    def dish_key(d: Dish):
        arrival = travel[d.restaurant_id] + d.prep_minutes
        if sort == "price":
            return (d.price, -d.rating)
        if sort == "eta":
            return (arrival, -d.rating)
        return (-d.rating, d.price)

    grouped: dict[str, list[Dish]] = {}
    for dish in sorted(results, key=dish_key):
        grouped.setdefault(dish.restaurant_id, []).append(dish)

    def restaurant_key(rid: str):
        if sort == "price":
            return (grouped[rid][0].price, -open_restaurants[rid].rating)
        if sort == "eta":
            return (travel[rid] + grouped[rid][0].prep_minutes, -open_restaurants[rid].rating)
        return (-open_restaurants[rid].rating, travel[rid])

    out = []
    for rid in sorted(grouped, key=restaurant_key)[: max(1, min(limit, 20))]:
        picked, seen = [], set()
        for dish in grouped[rid]:
            base = re.sub(r"\s*\(.*?\)\s*", "", dish.name)
            if base in seen:
                continue  # one size or variant per dish keeps results short
            seen.add(base)
            picked.append(dish_view(dish, travel[rid], constraints))
            if len(picked) >= dishes_per_restaurant:
                break
        out.append({**restaurant_view(open_restaurants[rid], travel[rid]), "dishes": picked})

    return {
        "city": user.city,
        "restaurants": out,
        "total_matching_dishes": len(results),
        "total_matching_restaurants": len(grouped),
        "hints": hints,
        "applied_diet": constraints.diet,
        "excluded_allergens": sorted(constraints.allergens),
    }


async def get_menu(
    session: AsyncSession,
    user: User,
    restaurant_id: str,
    *,
    safe_only: bool = False,
    exclude_allergens: Optional[list[str]] = None,
    diet: Optional[str] = None,
) -> dict:
    restaurant = await session.get(Restaurant, restaurant_id.strip().upper())
    if restaurant is None:
        raise DomainError(
            "RESTAURANT_NOT_FOUND",
            f"No restaurant with id {restaurant_id}. get_menu takes an id such as R001; to find a "
            "restaurant by name, call search_restaurants with restaurant_name.",
            404,
        )
    constraints = constraints_of(user).tighten(diet, exclude_allergens)
    travel = eta.travel_minutes(restaurant, user.lat, user.lng)
    dishes = (
        await session.scalars(
            select(Dish).where(Dish.restaurant_id == restaurant.id).order_by(Dish.id)
        )
    ).all()
    views = [dish_view(d, travel, constraints) for d in dishes]
    if safe_only:
        views = [v for v in views if v["allowed"]]
    view = restaurant_view(restaurant, travel)
    view["delivers_to_user"] = restaurant.city == user.city
    return {"restaurant": view, "dishes": views}
