from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field

from app.api.deps import current_user
from app.db import transaction
from app.models import User
from app.services import cart

router = APIRouter(prefix="/api/cart", tags=["cart"])


class CartItemBody(BaseModel):
    dish_id: str
    quantity: int = Field(default=1, ge=0, le=50)
    mode: str = "add"
    replace_cart: bool = False


@router.get("")
async def view(user: User = Depends(current_user)):
    async with transaction() as session:
        return await cart.cart_view(session, user)


@router.post("/items")
async def set_item(body: CartItemBody, user: User = Depends(current_user)):
    async with transaction() as session:
        return await cart.set_item(
            session,
            user,
            body.dish_id,
            body.quantity,
            mode=body.mode,
            replace_cart=body.replace_cart,
        )


@router.delete("")
async def clear(user: User = Depends(current_user)):
    async with transaction() as session:
        return await cart.clear_cart(session, user)
