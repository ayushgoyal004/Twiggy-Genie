"""Genie talks to Twiggy exactly like any other assistant: over MCP, with the user's token."""

import json
from contextlib import asynccontextmanager
from typing import Any, AsyncIterator

import httpx
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client

# The model may use these. place_order is deliberately missing: only the confirmation gate calls it.
MODEL_TOOLS = (
    "search_restaurants",
    "get_menu",
    "add_to_cart",
    "view_cart",
    "preview_order",
    "track_order",
    "cancel_order",
)


class McpToolClient:
    def __init__(self, session: ClientSession):
        self._session = session

    async def tool_specs(self) -> list[dict]:
        """The server's own tool schemas, in OpenAI function-calling form."""
        listed = await self._session.list_tools()
        return [
            {
                "type": "function",
                "function": {
                    "name": tool.name,
                    "description": tool.description or "",
                    "parameters": tool.inputSchema,
                },
            }
            for tool in listed.tools
            if tool.name in MODEL_TOOLS
        ]

    async def call(self, name: str, arguments: dict[str, Any]) -> tuple[bool, dict]:
        result = await self._session.call_tool(name, arguments)
        text = "".join(getattr(block, "text", "") for block in result.content)
        if result.isError:
            start = text.find("{")
            try:
                return False, json.loads(text[start:])["error"]
            except (ValueError, KeyError):
                return False, {"code": "TOOL_ERROR", "message": text[:300], "details": {}}
        return True, result.structuredContent or json.loads(text)


@asynccontextmanager
async def open_mcp(url: str, token: str) -> AsyncIterator[McpToolClient]:
    client = httpx.AsyncClient(headers={"Authorization": f"Bearer {token}"}, timeout=30)
    async with client, streamable_http_client(url, http_client=client) as (read, write, _):
        async with ClientSession(read, write) as session:
            await session.initialize()
            yield McpToolClient(session)
