"""FastAPI app: REST API, the MCP endpoint at /mcp, the order simulator and the built web app."""

import asyncio
import logging
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from starlette.routing import Route

from app.api import auth, cart, catalog, chat, eval as eval_api, group, orders, suggestions
from app.config import get_settings
from app.db import dispose_engine
from app.genie.checkpoint import postgres_checkpointer
from app.genie.runner import Genie, make_llm
from app.mcp.auth import BearerAuthMiddleware
from app.mcp.server import build_mcp
from app.seed import seed
from app.services.errors import DomainError
from app.services.simulator import run_simulator

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
logging.getLogger("httpx").setLevel(logging.WARNING)
logging.getLogger("mcp").setLevel(logging.WARNING)


class _McpEndpoint:
    """Plain ASGI wrapper so /mcp is served exactly, without a redirect to /mcp/."""

    def __init__(self, manager):
        self.manager = manager

    async def __call__(self, scope, receive, send):
        await self.manager.handle_request(scope, receive, send)


def create_app() -> FastAPI:
    settings = get_settings()
    mcp = build_mcp()
    mcp.streamable_http_app()  # creates the session manager

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        await seed()
        simulator = asyncio.create_task(run_simulator()) if settings.simulator_enabled else None
        try:
            async with mcp.session_manager.run(), postgres_checkpointer() as checkpointer:
                app.state.genie = Genie(make_llm(), checkpointer)
                yield
        finally:
            if simulator:
                simulator.cancel()
            await dispose_engine()

    app = FastAPI(title="Twiggy Genie", version="1.0.0", lifespan=lifespan)
    app.add_middleware(
        CORSMiddleware,
        allow_origins=[o.strip() for o in settings.cors_origins.split(",") if o.strip()],
        allow_methods=["*"],
        allow_headers=["*"],
        expose_headers=["Mcp-Session-Id"],
    )

    @app.exception_handler(DomainError)
    async def domain_error(_: Request, exc: DomainError):
        return JSONResponse({"error": exc.as_dict()}, status_code=exc.status)

    @app.get("/api/health")
    async def health():
        return {
            "ok": True,
            "genie_configured": bool(settings.openai_api_key),
            "langsmith_tracing": bool(settings.langsmith_api_key and settings.langsmith_tracing),
        }

    for module in (auth, catalog, cart, orders, chat, group, suggestions, eval_api):
        app.include_router(module.router)

    endpoint = BearerAuthMiddleware(_McpEndpoint(mcp.session_manager))
    app.router.routes.append(Route("/mcp", endpoint=endpoint))
    app.router.routes.append(Route("/mcp/", endpoint=endpoint))

    _serve_frontend(app, Path(settings.frontend_dist))
    return app


def _serve_frontend(app: FastAPI, dist: Path) -> None:
    index = dist / "index.html"
    if not index.exists():
        return
    app.mount("/assets", StaticFiles(directory=dist / "assets"), name="assets")

    @app.get("/{path:path}", include_in_schema=False)
    async def spa(path: str):
        if path.startswith("api/"):
            return JSONResponse({"error": {"code": "NOT_FOUND", "message": "Not found."}}, 404)
        candidate = (dist / path).resolve()
        if path and candidate.is_file() and dist.resolve() in candidate.parents:
            return FileResponse(candidate)
        return FileResponse(index)


app = create_app()
