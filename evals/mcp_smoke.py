"""Smoke test of the remote MCP server with the official SDK client.

    python evals/mcp_smoke.py            # against http://localhost:8000
"""

import asyncio
import json
import os
import sys

import httpx
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client

BASE = os.getenv("TWIGGY_BASE_URL", "http://localhost:8000")


async def main() -> int:
    async with httpx.AsyncClient(base_url=BASE, timeout=30) as http:
        profile = {"diet": "veg", "allergens": ["peanut"], "city": "Bengaluru", "budget": 500}
        token = (await http.post("/api/eval/token", json=profile)).raise_for_status().json()["token"]
        unauthorized = await http.post("/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "ping"})
        print("no token ->", unauthorized.status_code)

    failures = 0 if unauthorized.status_code == 401 else 1
    client = httpx.AsyncClient(headers={"Authorization": f"Bearer {token}"}, timeout=30)
    async with client, streamable_http_client(f"{BASE}/mcp", http_client=client) as (read, write, _):
        async with ClientSession(read, write) as session:
            await session.initialize()
            tools = (await session.list_tools()).tools
            print("tools:", [t.name for t in tools])
            print("all have output schemas:", all(t.outputSchema for t in tools))

            async def call(name: str, expect_error: str = "", **args):
                nonlocal failures
                result = await session.call_tool(name, args)
                text = result.content[0].text if result.content else ""
                ok = (expect_error in text and result.isError) if expect_error else not result.isError
                failures += 0 if ok else 1
                print(f"{'ok ' if ok else 'BAD'} {name} {args} -> {text[:160]!r}")
                return result.structuredContent

            await call("search_restaurants", min_spice=3, max_price=300, max_eta_minutes=30)
            await call("get_menu", restaurant_id="R001")
            await call("place_order", "INVALID_CONFIRMATION", confirmation_id="cnf_made_up")
            await call("add_to_cart", dish_id="D0001", quantity=2)
            await call("view_cart")
            preview = await call("preview_order")
            await call("add_to_cart", dish_id="D0001")
            await call("place_order", "CART_CHANGED", confirmation_id=preview["confirmation_id"])
            preview = await call("preview_order")
            order = await call("place_order", confirmation_id=preview["confirmation_id"])
            await call("place_order", "CONFIRMATION_USED", confirmation_id=preview["confirmation_id"])
            await call("track_order", order_id=order["order_id"])
            await call("cancel_order", order_id=order["order_id"])
            await call("add_to_cart", dish_id="D0001", quantity=7)
            preview = await call("preview_order")
            print("   high value:", preview["requires_high_value_confirmation"], preview["total"])
            await call(
                "place_order", "HIGH_VALUE", confirmation_id=preview["confirmation_id"]
            )
            await call(
                "place_order",
                confirmation_id=preview["confirmation_id"],
                confirm_high_value=True,
            )
            await call("track_order")

    print(json.dumps({"failures": failures}))
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
