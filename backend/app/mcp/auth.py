"""Bearer-token check in front of the MCP endpoint."""

from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Receive, Scope, Send

from app.db import transaction
from app.services import users


class BearerAuthMiddleware:
    def __init__(self, app: ASGIApp):
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        header = dict(scope.get("headers") or []).get(b"authorization", b"").decode("latin-1")
        scheme, _, token = header.partition(" ")
        user = None
        if scheme.lower() == "bearer" and token.strip():
            async with transaction() as session:
                user = await users.user_for_token(session, token.strip())
        if user is None:
            response = JSONResponse(
                {"error": {"code": "UNAUTHORIZED", "message": "A valid bearer token is required."}},
                status_code=401,
                headers={"WWW-Authenticate": 'Bearer realm="twiggy-mcp"'},
            )
            await response(scope, receive, send)
            return
        scope["twiggy_user_id"] = user.id
        await self.app(scope, receive, send)
