"""Accounts, profiles and bearer tokens. One token type works for REST and MCP."""

import asyncio
import hashlib
import secrets
from datetime import datetime, timedelta, timezone
from typing import Optional

import bcrypt
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import get_settings
from app.models import ApiToken, User
from app.services import eta
from app.services.errors import DomainError
from app.services.guardrails import normalize_allergens, normalize_diet


def hash_token(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


async def issue_token(session: AsyncSession, user: User, label: str) -> str:
    token = f"twg_{secrets.token_urlsafe(32)}"
    session.add(
        ApiToken(
            user_id=user.id,
            token_hash=hash_token(token),
            label=label[:40],
            expires_at=datetime.now(timezone.utc) + timedelta(days=get_settings().token_ttl_days),
        )
    )
    await session.flush()
    return token


async def user_for_token(session: AsyncSession, token: str) -> Optional[User]:
    if not token:
        return None
    return await session.scalar(
        select(User)
        .join(ApiToken, ApiToken.user_id == User.id)
        .where(
            ApiToken.token_hash == hash_token(token),
            ApiToken.expires_at > datetime.now(timezone.utc),
        )
    )


def profile_view(user: User) -> dict:
    return {
        "id": user.id,
        "email": user.email,
        "name": user.name,
        "diet": user.diet,
        "allergens": list(user.allergens),
        "city": user.city,
        "budget": user.budget,
        "address_line": user.address_line,
        "lat": user.lat,
        "lng": user.lng,
    }


def clean_profile(
    *, diet: str, allergens: list[str], city: str, budget: int
) -> tuple[str, list[str], str, int]:
    normalized_diet = normalize_diet(diet)
    if not normalized_diet:
        raise DomainError("INVALID_DIET", "diet must be veg, jain, eggetarian or nonveg.", 422)
    normalized_city = eta.normalize_city(city)
    if not normalized_city:
        raise DomainError(
            "UNSUPPORTED_CITY", f"Twiggy delivers in: {', '.join(eta.CITY_CENTRES)}.", 422
        )
    if budget <= 0:
        raise DomainError("INVALID_BUDGET", "budget must be a positive number.", 422)
    return normalized_diet, normalize_allergens(allergens), normalized_city, budget


async def create_user(
    session: AsyncSession,
    *,
    name: str,
    diet: str,
    allergens: list[str],
    city: str,
    budget: int,
    email: Optional[str] = None,
    password: Optional[str] = None,
    address_line: Optional[str] = None,
    lat: Optional[float] = None,
    lng: Optional[float] = None,
    is_eval: bool = False,
) -> User:
    diet, allergens, city, budget = clean_profile(
        diet=diet, allergens=allergens, city=city, budget=budget
    )
    if email:
        email = email.strip().lower()
        if await session.scalar(select(User.id).where(User.email == email)):
            raise DomainError("EMAIL_TAKEN", "An account with this email already exists.", 409)
    password_hash = None
    if password:
        hashed = await asyncio.to_thread(bcrypt.hashpw, password.encode()[:72], bcrypt.gensalt())
        password_hash = hashed.decode()
    default_lat, default_lng = eta.CITY_CENTRES[city]
    user = User(
        email=email,
        password_hash=password_hash,
        name=name,
        diet=diet,
        allergens=allergens,
        city=city,
        budget=budget,
        address_line=address_line or f"Central {city}",
        lat=default_lat if lat is None else lat,
        lng=default_lng if lng is None else lng,
        is_eval=is_eval,
    )
    session.add(user)
    await session.flush()
    return user


async def authenticate(session: AsyncSession, email: str, password: str) -> User:
    user = await session.scalar(select(User).where(User.email == email.strip().lower()))
    ok = bool(user and user.password_hash) and await asyncio.to_thread(
        bcrypt.checkpw, password.encode()[:72], user.password_hash.encode()
    )
    if not ok:
        raise DomainError("BAD_CREDENTIALS", "Wrong email or password.", 401)
    return user
