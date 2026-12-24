from typing import Optional

from fastapi import APIRouter, Depends, Query

from app.api.deps import current_user
from app.db import transaction
from app.models import User
from app.services import catalog
from app.services.eta import CITY_CENTRES
from app.services.guardrails import ALLERGENS, DIETS

router = APIRouter(prefix="/api", tags=["catalog"])


@router.get("/meta")
async def meta():
    return {
        "cities": list(CITY_CENTRES),
        "diets": list(DIETS),
        "allergens": list(ALLERGENS),
        "cuisines": list(catalog.CUISINES),
    }


@router.get("/restaurants")
async def search_restaurants(
    user: User = Depends(current_user),
    q: Optional[str] = None,
    cuisine: Optional[str] = None,
    veg_only: bool = False,
    min_rating: Optional[float] = None,
    max_price: Optional[int] = None,
    max_eta_minutes: Optional[int] = None,
    sort: str = Query(default="rating", pattern="^(rating|price|eta)$"),
    limit: int = Query(default=20, ge=1, le=20),
):
    async with transaction() as session:
        return await catalog.search(
            session,
            user,
            query=q,
            cuisine=cuisine,
            diet="veg" if veg_only else None,
            min_rating=min_rating,
            max_price=max_price,
            max_eta_minutes=max_eta_minutes,
            sort=sort,
            limit=limit,
        )


@router.get("/restaurants/{restaurant_id}/menu")
async def menu(restaurant_id: str, safe_only: bool = False, user: User = Depends(current_user)):
    async with transaction() as session:
        return await catalog.get_menu(session, user, restaurant_id, safe_only=safe_only)
