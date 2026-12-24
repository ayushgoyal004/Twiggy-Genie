"""Runs one chat turn and yields events for the web app."""

import asyncio
import logging
import time
from typing import AsyncIterator, Optional
from weakref import WeakValueDictionary

from langchain_core.messages import HumanMessage
from langgraph.checkpoint.memory import MemorySaver

from app.config import get_settings
from app.genie.graph import build_graph
from app.genie.mcp_client import open_mcp

log = logging.getLogger(__name__)

_locks: "WeakValueDictionary[str, asyncio.Lock]" = WeakValueDictionary()
_background: set[asyncio.Task] = set()


def make_llm():
    settings = get_settings()
    if not settings.openai_api_key:
        return None
    from langchain_openai import ChatOpenAI

    return ChatOpenAI(
        model=settings.openai_model,
        api_key=settings.openai_api_key,
        base_url=settings.openai_base_url or None,
        temperature=0,
        stream_usage=True,
        timeout=45,
        max_retries=2,
    )


class Genie:
    def __init__(self, llm, checkpointer=None, mcp_url: Optional[str] = None):
        self.configured = llm is not None
        self.graph = build_graph(llm, checkpointer or MemorySaver())
        self.mcp_url = mcp_url or get_settings().mcp_internal_url

    @staticmethod
    def _thread(user_id: int, thread_id: str) -> str:
        return f"{user_id}:{thread_id}"

    async def history(self, user_id: int, thread_id: str) -> dict:
        snapshot = await self.graph.aget_state(
            {"configurable": {"thread_id": self._thread(user_id, thread_id)}}
        )
        messages = []
        for message in snapshot.values.get("messages", []):
            if message.type == "human":
                messages.append({"role": "user", "content": message.content})
            elif message.type == "ai" and message.content:
                messages.append({"role": "assistant", "content": message.content})
        return {"messages": messages, "pending": snapshot.values.get("pending")}

    async def run(
        self,
        *,
        user_id: int,
        token: str,
        thread_id: str,
        message: str,
        action: Optional[dict] = None,
    ) -> AsyncIterator[dict]:
        queue: asyncio.Queue = asyncio.Queue()
        key = self._thread(user_id, thread_id)
        lock = _locks.get(key)
        if lock is None:
            lock = _locks[key] = asyncio.Lock()

        async def work() -> None:
            started = time.perf_counter()
            try:
                async with lock, open_mcp(self.mcp_url, token) as mcp:
                    config = {
                        "configurable": {
                            "thread_id": key,
                            "user_id": user_id,
                            "mcp": mcp,
                            "tool_specs": await mcp.tool_specs(),
                            "emit": queue.put_nowait,
                        },
                        "recursion_limit": 40,
                    }
                    inputs = {"messages": [HumanMessage(content=message)], "action": action}
                    async for piece, meta in self.graph.astream(
                        inputs, config, stream_mode="messages"
                    ):
                        # Only the model's words are streamed here; code-written text arrives as "text".
                        if (
                            meta.get("langgraph_node") == "agent"
                            and piece.type in ("ai", "AIMessageChunk")
                            and isinstance(piece.content, str)
                            and piece.content
                        ):
                            queue.put_nowait({"type": "token", "content": piece.content})
                    state = (await self.graph.aget_state(config)).values
                    queue.put_nowait(self._done(state, time.perf_counter() - started))
            except Exception as exc:
                log.exception("chat turn failed")
                queue.put_nowait({"type": "error", "message": _friendly(exc)})
            finally:
                queue.put_nowait(None)

        # The turn runs in its own task so a dropped browser connection cannot cut an order in half.
        task = asyncio.create_task(work())
        _background.add(task)
        task.add_done_callback(_background.discard)
        while (event := await queue.get()) is not None:
            yield event

    @staticmethod
    def _done(state: dict, seconds: float) -> dict:
        settings = get_settings()
        turn = state.get("turn", {})
        cached = turn.get("cached_tokens", 0)
        fresh = turn.get("input_tokens", 0) - cached
        cost = (
            fresh * settings.price_input_per_m
            + cached * settings.price_cached_input_per_m
            + turn.get("output_tokens", 0) * settings.price_output_per_m
        ) / 1_000_000
        return {
            "type": "done",
            "pending": state.get("pending"),
            "stats": {
                "tool_calls": turn.get("tool_calls", 0),
                "input_tokens": turn.get("input_tokens", 0),
                "output_tokens": turn.get("output_tokens", 0),
                "cost_usd": round(cost, 6),
                "latency_s": round(seconds, 2),
            },
        }


def _friendly(exc: Exception) -> str:
    text = str(exc)
    name = type(exc).__name__
    if "AuthenticationError" in name or "invalid_api_key" in text:
        return "The OpenAI API key was rejected. Check OPENAI_API_KEY in .env."
    if "RateLimitError" in name:
        return "OpenAI rate limit or quota reached. Please try again shortly."
    return "Something went wrong on my side. Nothing was ordered unless you saw an order id."
