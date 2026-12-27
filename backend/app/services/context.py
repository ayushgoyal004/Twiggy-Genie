"""Soft signals for suggestions: time of day, weather and what the user ordered before."""

import logging
import time
from collections import Counter
from datetime import datetime
from typing import Optional

import httpx
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import Order, User
from app.services import cart as cart_service
from app.services import eta

log = logging.getLogger(__name__)

_weather_cache: dict[str, tuple[float, Optional[dict]]] = {}
_WEATHER_TTL = 1800


def meal_slot(now: Optional[datetime] = None) -> str:
    hour = (now or datetime.now(eta.IST)).hour
    if 5 <= hour < 11:
        return "breakfast"
    if 11 <= hour < 16:
        return "lunch"
    if 16 <= hour < 19:
        return "evening snack"
    if 19 <= hour < 23:
        return "dinner"
    return "late night"


async def weather(city: str) -> Optional[dict]:
    """Current weather from Open-Meteo (no key). Returns None if it is unavailable."""
    cached = _weather_cache.get(city)
    if cached and time.monotonic() - cached[0] < _WEATHER_TTL:
        return cached[1]
    lat, lng = eta.CITY_CENTRES[city]
    value = None
    try:
        async with httpx.AsyncClient(timeout=2.5) as client:
            response = await client.get(
                "https://api.open-meteo.com/v1/forecast",
                params={"latitude": lat, "longitude": lng, "current": "temperature_2m,precipitation"},
            )
            current = response.raise_for_status().json()["current"]
            temp, rain = current["temperature_2m"], current["precipitation"]
            condition = "rainy" if rain > 0 else "hot" if temp >= 32 else "cool" if temp <= 22 else "pleasant"
            value = {"temperature_c": temp, "condition": condition}
    except (httpx.HTTPError, KeyError, ValueError) as exc:
        log.info("weather unavailable for %s: %s", city, exc)
    _weather_cache[city] = (time.monotonic(), value)
    return value


def suggestion_queries(slot: str, condition: Optional[str]) -> list[str]:
    by_slot = {
        "breakfast": ["dosa", "idli"],
        "lunch": ["biryani", "thali"],
        "evening snack": ["chaat", "vada pav"],
        "dinner": ["paneer", "biryani"],
        "late night": ["biryani", "noodles"],
    }
    by_weather = {"rainy": ["vada", "noodles"], "hot": ["salad", "custard"], "cool": ["khichdi"]}
    return (by_weather.get(condition or "", []) + by_slot[slot])[:3]


async def usual_order(session: AsyncSession, user: User) -> Optional[dict]:
    """The dish this user has ordered most often, with where it came from."""
    orders = (
        await session.scalars(
            select(Order)
            .where(Order.user_id == user.id, Order.status != "CANCELLED")
            .order_by(Order.placed_at.desc())
            .limit(30)
        )
    ).all()
    if not orders:
        return None
    counts: Counter = Counter()
    info: dict[str, dict] = {}
    for order in orders:
        for item in order.items:
            if item.get("added_by"):
                continue
            counts[item["dish_id"]] += 1
            info.setdefault(
                item["dish_id"],
                {
                    "dish_id": item["dish_id"],
                    "dish_name": item["name"],
                    "quantity": item["quantity"],
                    "restaurant_id": order.restaurant_id,
                    "restaurant_name": order.restaurant.name,
                },
            )
    if not counts:
        return None
    dish_id, times = counts.most_common(1)[0]
    last = orders[0]
    return {
        **info[dish_id],
        "times_ordered": times,
        "last_order": [f"{i['quantity']} x {i['name']}" for i in last.items],
        "last_restaurant": last.restaurant.name,
    }


def cart_summary(view: dict) -> dict:
    """The cart with the ids the model needs to edit it."""
    return {
        "restaurant_id": view["restaurant_id"],
        "restaurant": view["restaurant_name"],
        "items": [
            {k: i[k] for k in ("dish_id", "name", "quantity", "unit_price")} for i in view["items"]
        ],
        "total": view["total"],
    }


async def build_context(session: AsyncSession, user: User) -> dict:
    now = datetime.now(eta.IST)
    view = await cart_service.cart_view(session, user)
    return {
        # The live cart, read fresh every turn, so the latest request is not judged against stale history.
        "cart": cart_summary(view),
        "profile": {
            "name": user.name,
            "city": user.city,
            "diet": user.diet,
            "allergens": list(user.allergens),
            "default_budget": user.budget,
        },
        "time": now.strftime("%A %H:%M IST"),
        "meal": meal_slot(now),
        "weather": await weather(user.city),
        "usual": await usual_order(session, user),
    }
