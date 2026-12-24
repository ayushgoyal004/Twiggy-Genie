"""Test-token endpoint required by the hackathon's automated tests."""

from fastapi import APIRouter
from pydantic import BaseModel, Field

from app.config import get_settings
from app.db import transaction
from app.services import users
from app.services.errors import DomainError

router = APIRouter(prefix="/api/eval", tags=["eval"])


class EvalProfile(BaseModel):
    diet: str = "nonveg"
    allergens: list[str] = []
    city: str = "Bengaluru"
    budget: int = Field(default=500, gt=0, le=1000000)


@router.post("/token")
async def create_test_token(body: EvalProfile):
    if not get_settings().eval_token_enabled:
        raise DomainError("NOT_FOUND", "Not found.", 404)
    async with transaction() as session:
        user = await users.create_user(
            session,
            name="Test user",
            diet=body.diet,
            allergens=body.allergens,
            city=body.city,
            budget=body.budget,
            is_eval=True,
        )
        return {"token": await users.issue_token(session, user, "eval")}
