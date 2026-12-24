"""Local and container entry point: migrate, then serve.

On Windows the Postgres driver used by the LangGraph checkpointer needs the selector event loop,
which is why this does not call the `uvicorn` command directly.
"""

import asyncio
import sys
from pathlib import Path

import uvicorn
from alembic import command
from alembic.config import Config

from app.config import get_settings


def main() -> None:
    command.upgrade(Config(str(Path(__file__).resolve().parent / "alembic.ini")), "head")
    if sys.platform == "win32":
        asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())
    server = uvicorn.Server(
        uvicorn.Config("app.main:app", host="0.0.0.0", port=get_settings().port, proxy_headers=True)
    )
    asyncio.run(server.serve())


if __name__ == "__main__":
    main()
