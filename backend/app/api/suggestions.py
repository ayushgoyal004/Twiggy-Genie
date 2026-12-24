"""Suggestion chips from the time of day, the weather and past orders."""

from fastapi import APIRouter, Depends

from app.api.deps import current_user
from app.db import transaction
from app.models import User
from app.services import catalog, context

router = APIRouter(prefix="/api/suggestions", tags=["suggestions"])


@router.get("")
async def suggestions(user: User = Depends(current_user)):
    async with transaction() as session:
        data = await context.build_context(session, user)
        condition = data["weather"]["condition"] if data["weather"] else None
        chips = []
        if data["usual"]:
            chips.append(f"My usual from {data['usual']['restaurant_name']}")
        for query in context.suggestion_queries(data["meal"], condition):
            # Only offer ideas this user can actually eat in their city.
            found = await catalog.search(session, user, query=query, limit=1)
            if found["restaurants"]:
                chips.append(f"Order {query} for {data['meal']}")
    chips.append("Something spicy under ₹300 in 30 minutes")
    return {
        "meal": data["meal"],
        "weather": data["weather"],
        "usual": data["usual"],
        "chips": chips[:4],
    }
