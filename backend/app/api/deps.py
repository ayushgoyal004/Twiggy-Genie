from typing import Optional

from fastapi import Header

from app.db import transaction
from app.models import User
from app.services import users
from app.services.errors import DomainError


def bearer_value(authorization: Optional[str]) -> str:
    scheme, _, value = (authorization or "").partition(" ")
    return value.strip() if scheme.lower() == "bearer" else ""


async def current_token(authorization: Optional[str] = Header(default=None)) -> str:
    return bearer_value(authorization)


async def current_user(authorization: Optional[str] = Header(default=None)) -> User:
    token = bearer_value(authorization)
    async with transaction() as session:
        user = await users.user_for_token(session, token)
    if user is None:
        raise DomainError("UNAUTHORIZED", "Sign in again.", 401)
    return user
