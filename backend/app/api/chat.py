import json
from typing import Literal, Optional

from fastapi import APIRouter, Depends, Request
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field

from app.api.deps import current_token, current_user
from app.api.orders import SSE_HEADERS
from app.models import User
from app.services.errors import DomainError

router = APIRouter(prefix="/api/chat", tags=["chat"])


class Action(BaseModel):
    type: Literal["confirm", "decline"]
    confirmation_id: str


class ChatBody(BaseModel):
    message: str = Field(min_length=1, max_length=1000)
    thread_id: str = Field(default="default", min_length=1, max_length=64, pattern=r"^[\w\-]+$")
    action: Optional[Action] = None


@router.post("")
async def chat(
    body: ChatBody,
    request: Request,
    user: User = Depends(current_user),
    token: str = Depends(current_token),
):
    genie = request.app.state.genie
    if not genie.configured:
        raise DomainError(
            "GENIE_NOT_CONFIGURED", "Set OPENAI_API_KEY in .env and restart the server.", 503
        )

    async def stream():
        async for event in genie.run(
            user_id=user.id,
            token=token,
            thread_id=body.thread_id,
            message=body.message,
            action=body.action.model_dump() if body.action else None,
        ):
            yield f"data: {json.dumps(event, ensure_ascii=False)}\n\n"

    return StreamingResponse(stream(), media_type="text/event-stream", headers=SSE_HEADERS)


@router.get("/history")
async def history(request: Request, thread_id: str = "default", user: User = Depends(current_user)):
    return await request.app.state.genie.history(user.id, thread_id)
