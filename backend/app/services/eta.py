import math
from datetime import datetime
from zoneinfo import ZoneInfo

from app.config import get_settings

IST = ZoneInfo("Asia/Kolkata")

# Centres of the dataset's restaurants per city, used as default delivery points.
CITY_CENTRES: dict[str, tuple[float, float]] = {
    "Bengaluru": (12.968, 77.5871),
    "Mumbai": (19.059, 72.8782),
    "Delhi": (28.6225, 77.2146),
    "Hyderabad": (17.3892, 78.4804),
    "Chennai": (13.0689, 80.2747),
    "Pune": (18.5116, 73.8745),
}

_CITY_ALIASES = {
    "bangalore": "Bengaluru",
    "bombay": "Mumbai",
    "new delhi": "Delhi",
    "madras": "Chennai",
    "poona": "Pune",
}


def normalize_city(value: str) -> str | None:
    key = (value or "").strip().lower()
    if key in _CITY_ALIASES:
        return _CITY_ALIASES[key]
    return next((c for c in CITY_CENTRES if c.lower() == key), None)


def distance_km(lat1: float, lng1: float, lat2: float, lng2: float) -> float:
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp, dl = p2 - p1, math.radians(lng2 - lng1)
    h = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 12742 * math.asin(math.sqrt(h))


def travel_minutes(restaurant, lat: float, lng: float) -> float:
    return distance_km(restaurant.lat, restaurant.lng, lat, lng) / get_settings().delivery_speed_kmph * 60


def delivery_eta(prep_minutes: int, travel: float) -> int:
    return math.ceil(prep_minutes + travel)


def within_open_hours(open_hours: str, now: datetime | None = None) -> bool:
    start, end = open_hours.split("-")
    current = (now or datetime.now(IST)).strftime("%H:%M")
    if start <= end:
        return start <= current < end
    return current >= start or current < end  # spans midnight


def is_accepting_orders(restaurant) -> bool:
    if not restaurant.is_open:
        return False
    if get_settings().enforce_open_hours:
        return within_open_hours(restaurant.open_hours)
    return True
