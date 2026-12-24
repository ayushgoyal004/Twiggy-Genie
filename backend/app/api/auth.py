from typing import Optional

from fastapi import APIRouter, Depends
from pydantic import BaseModel, EmailStr, Field

from app.api.deps import current_user
from app.db import transaction
from app.models import User
from app.services import users

router = APIRouter(prefix="/api", tags=["auth"])


class ProfileFields(BaseModel):
    name: str = Field(min_length=1, max_length=80)
    diet: str
    allergens: list[str] = []
    city: str
    budget: int = Field(default=500, gt=0, le=100000)
    address_line: str = Field(min_length=3, max_length=250)
    lat: Optional[float] = Field(default=None, ge=-90, le=90)
    lng: Optional[float] = Field(default=None, ge=-180, le=180)


class SignupBody(ProfileFields):
    email: EmailStr
    password: str = Field(min_length=8, max_length=72)


class LoginBody(BaseModel):
    email: EmailStr
    password: str


@router.post("/auth/signup", status_code=201)
async def signup(body: SignupBody):
    async with transaction() as session:
        user = await users.create_user(session, **body.model_dump())
        token = await users.issue_token(session, user, "web")
        return {"token": token, "user": users.profile_view(user)}


@router.post("/auth/login")
async def login(body: LoginBody):
    async with transaction() as session:
        user = await users.authenticate(session, body.email, body.password)
        token = await users.issue_token(session, user, "web")
        return {"token": token, "user": users.profile_view(user)}


@router.get("/auth/me")
async def me(user: User = Depends(current_user)):
    return users.profile_view(user)


@router.post("/auth/mcp-token")
async def mcp_token(user: User = Depends(current_user)):
    """A separate token to paste into Claude Desktop, Cursor or MCP Inspector."""
    async with transaction() as session:
        return {"token": await users.issue_token(session, user, "mcp-client")}


@router.put("/profile")
async def update_profile(body: ProfileFields, user: User = Depends(current_user)):
    diet, allergens, city, budget = users.clean_profile(
        diet=body.diet, allergens=body.allergens, city=body.city, budget=body.budget
    )
    async with transaction() as session:
        row = await session.get(User, user.id)
        moved = row.city != city
        row.name, row.diet, row.allergens = body.name, diet, allergens
        row.city, row.budget, row.address_line = city, budget, body.address_line
        if body.lat is not None and body.lng is not None:
            row.lat, row.lng = body.lat, body.lng
        elif moved:
            row.lat, row.lng = users.eta.CITY_CENTRES[city]
        return users.profile_view(row)
