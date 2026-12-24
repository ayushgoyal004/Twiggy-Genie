from typing import Optional

from fastapi import APIRouter, Depends, Header
from pydantic import BaseModel, Field

from app.api.deps import current_user
from app.db import transaction
from app.models import User
from app.services import group

router = APIRouter(prefix="/api/group", tags=["group"])


class JoinBody(BaseModel):
    name: str = Field(min_length=1, max_length=40)
    diet: str = "veg"
    allergens: list[str] = []


class GroupItemBody(BaseModel):
    dish_id: str
    quantity: int = Field(default=1, ge=0, le=20)
    mode: str = "add"


def _summary(found) -> Optional[dict]:
    return {"code": found.code, "expires_at": found.expires_at.isoformat()} if found else None


@router.post("")
async def create(user: User = Depends(current_user)):
    async with transaction() as session:
        return _summary(await group.create_group(session, user))


@router.get("/mine")
async def mine(user: User = Depends(current_user)):
    async with transaction() as session:
        return _summary(await group.active_group(session, user.id))


@router.get("/{code}")
async def view(code: str):
    async with transaction() as session:
        return await group.group_view(session, code)


@router.post("/{code}/join")
async def join(code: str, body: JoinBody):
    async with transaction() as session:
        token = await group.join(session, code, body.name, body.diet, body.allergens)
        return {"participant_token": token}


@router.get("/{code}/menu")
async def menu(
    code: str, restaurant_id: Optional[str] = None, x_participant_token: str = Header(default="")
):
    async with transaction() as session:
        return await group.menu(session, code, x_participant_token, restaurant_id)


@router.post("/{code}/items")
async def add_item(code: str, body: GroupItemBody, x_participant_token: str = Header(default="")):
    async with transaction() as session:
        return await group.add_item(
            session, code, x_participant_token, body.dish_id, body.quantity, body.mode
        )
