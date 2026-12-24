"""Genie as a LangGraph state machine.

    intake ──> agent <──> tools ──> present (preview, then wait for the user)
       │         └──> auto_preview ──> present
       └──> place / second_confirm / reconfirm / declined / clarify

The model searches and fills the cart. Code owns everything that must not go wrong: reading "yes",
carrying stated constraints into tool calls, showing the preview, and calling place_order.
"""

import json
from typing import Annotated, Any, Optional, TypedDict

from langchain_core.messages import AIMessage, AnyMessage, SystemMessage, ToolMessage, trim_messages
from langchain_core.runnables import RunnableConfig
from langgraph.graph import END, START, StateGraph
from langgraph.graph.message import add_messages

from app.db import transaction
from app.genie import intent, render
from app.genie.mcp_client import MODEL_TOOLS, McpToolClient
from app.genie.prompts import system_prompt
from app.models import User
from app.services.context import build_context
from app.services.guardrails import normalize_diet, stricter_diet

MAX_AGENT_STEPS = 8
HISTORY_MESSAGES = 30


class GenieState(TypedDict, total=False):
    messages: Annotated[list[AnyMessage], add_messages]
    action: Optional[dict]  # a button press: {"type": "confirm"|"decline", "confirmation_id": ...}
    constraints: dict
    pending: Optional[dict]  # the preview waiting for the user's yes
    context: dict
    hinglish: bool
    route: str
    turn: dict  # per-turn counters and results


def new_turn() -> dict:
    return {
        "steps": 0,
        "tool_calls": 0,
        "input_tokens": 0,
        "cached_tokens": 0,
        "output_tokens": 0,
        "cart_changed": False,
        "cart": None,
        "preview": None,
        "preview_error": None,
        "order": None,
    }


def inject_constraints(name: str, arguments: dict, constraints: dict) -> dict:
    """Stated limits are added by code. The model can only make them stricter, never weaker."""
    args = dict(arguments)
    diet = intent.effective_diet(constraints)
    excluded = constraints.get("exclude_allergens") or []
    if name in ("search_restaurants", "get_menu", "add_to_cart", "preview_order"):
        if diet:
            args["diet"] = stricter_diet(diet, normalize_diet(str(args.get("diet") or "")))
        if excluded:
            args["exclude_allergens"] = sorted(set(args.get("exclude_allergens") or []) | set(excluded))

    def tighter(key: str, limit: Optional[int]) -> None:
        if limit:
            args[key] = min(int(args.get(key) or limit), limit)

    if name == "search_restaurants":
        tighter("max_price", constraints.get("max_total"))
        tighter("max_eta_minutes", constraints.get("max_eta_minutes"))
    if name == "preview_order":
        tighter("max_total", constraints.get("max_total"))
    return args


def compact(name: str, data: dict) -> dict:
    """Keeps tool results small for the model."""
    keep = ("dish_id", "name", "price", "veg_type", "spice_level", "eta_minutes", "allergens")
    if name == "search_restaurants":
        return {
            "hints": data["hints"],
            "total_matching_dishes": data["total_matching_dishes"],
            "restaurants": [
                {
                    **{k: r[k] for k in ("restaurant_id", "name", "cuisine", "rating")},
                    "dishes": [{k: d[k] for k in keep} for d in r["dishes"]],
                }
                for r in data["restaurants"]
            ],
        }
    if name == "get_menu":
        allowed = [d for d in data["dishes"] if d["allowed"]]
        return {
            "restaurant": {
                k: data["restaurant"][k]
                for k in ("restaurant_id", "name", "cuisine", "is_open", "delivers_to_user")
            },
            "safe_dishes": [{k: d[k] for k in (*keep, "rating")} for d in allowed],
            "hidden_unsafe_dishes": len(data["dishes"]) - len(allowed),
        }
    return data


def summarize(name: str, ok: bool, data: dict) -> str:
    if not ok:
        return data.get("message", "failed")
    if name == "search_restaurants":
        if not data["restaurants"]:
            return data["hints"][0] if data["hints"] else "no matches"
        return f"{data['total_matching_dishes']} safe dishes at {data['total_matching_restaurants']} restaurants"
    if name == "get_menu":
        return f"menu of {data['restaurant']['name']}: {len(data['dishes'])} dishes"
    if name in ("add_to_cart", "view_cart"):
        return f"cart: {data['item_count']} item(s), ₹{data['total']}"
    if name == "preview_order":
        return f"preview ready, total ₹{data['total']}"
    return f"order {data.get('order_id')} is {data.get('status')}"


def for_model(message: AnyMessage) -> AnyMessage:
    """App-written previews become a short note, so the model does not copy their layout."""
    note = message.additional_kwargs.get("preview_note")
    return SystemMessage(content=note) if note else message


def emit(config: RunnableConfig, event: dict) -> None:
    """Sends an event to the chat stream. (LangGraph's StreamWriter needs Python 3.11+ here.)"""
    config["configurable"]["emit"](event)


def build_graph(llm, checkpointer=None):
    async def call_tool(
        config: RunnableConfig, turn: dict, name: str, args: dict, call_id: str
    ) -> tuple[bool, dict]:
        mcp: McpToolClient = config["configurable"]["mcp"]
        turn["tool_calls"] += 1
        emit(config, {"type": "tool_start", "id": call_id, "name": name, "args": args})
        ok, data = await mcp.call(name, args)
        emit(config, {"type": "tool_end", "id": call_id, "name": name, "ok": ok, "summary": summarize(name, ok, data)})
        if ok and name in ("add_to_cart", "view_cart"):
            emit(config, {"type": "cart", "cart": data})
        return ok, data

    def say(config: RunnableConfig, text: str) -> AIMessage:
        emit(config, {"type": "text", "content": text})
        return AIMessage(content=text)

    async def run_preview(config, turn, constraints) -> None:
        args = inject_constraints("preview_order", {}, constraints)
        ok, data = await call_tool(config, turn, "preview_order", args, f"preview-{turn['tool_calls']}")
        if ok:
            turn["preview"] = data
        else:
            turn["preview_error"] = data

    async def intake(state: GenieState, config: RunnableConfig):
        text = str(state["messages"][-1].content)
        turn = new_turn()
        constraints = intent.update_constraints(state.get("constraints"), text)
        pending, action = state.get("pending"), state.get("action")

        if action:
            if pending and action.get("confirmation_id") == pending["confirmation_id"]:
                decision = "yes" if action.get("type") == "confirm" else "no"
            else:
                decision = "stale"
        else:
            decision = intent.classify_reply(text) if pending else "other"
        hinglish = (
            intent.is_hinglish(text) if decision == "other" else state.get("hinglish", False)
        ) or intent.is_hinglish(text)

        async with transaction() as session:
            user = await session.get(User, config["configurable"]["user_id"])
            context = await build_context(session, user)

        update: dict[str, Any] = {
            "constraints": constraints,
            "context": context,
            "hinglish": hinglish,
            "turn": turn,
            "action": None,
        }
        if decision == "stale":
            update["route"] = "stale"
        elif decision == "yes":
            needs_second = pending["requires_high_value"] and pending["stage"] == "awaiting_yes"
            update["route"] = "second_confirm" if needs_second else "place"
        elif decision == "unsure":
            update["route"] = "reconfirm"
        elif decision == "no":
            update.update(route="declined", pending=None)
        else:
            # Anything else voids the pending preview, so a later "yes" cannot refer to an old one.
            update.update(route="agent", pending=None)
            if intent.is_bare_quantity_change(text):
                ok, cart = await call_tool(config, turn, "view_cart", {}, "intake-cart")
                if ok and not cart["items"]:
                    update["route"] = "clarify"
            elif intent.states_only_a_limit(text):
                # "new limit is 600": the cart is unchanged, so show the preview under the new limit.
                ok, cart = await call_tool(config, turn, "view_cart", {}, "intake-cart")
                if ok and cart["items"]:
                    turn["cart"] = cart
                    update["route"] = "auto_preview"
        return update

    async def agent(state: GenieState, config: RunnableConfig):
        turn = dict(state["turn"])
        turn["steps"] += 1
        history = trim_messages(
            state["messages"],
            strategy="last",
            token_counter=len,
            max_tokens=HISTORY_MESSAGES,
            start_on="human",
        )
        prompt = SystemMessage(
            content=system_prompt(state["context"], state["constraints"], state.get("hinglish", False))
        )
        model = llm
        if turn["steps"] < MAX_AGENT_STEPS:
            model = llm.bind_tools(config["configurable"]["tool_specs"])
        reply = await model.ainvoke([prompt, *map(for_model, history)], config)
        usage = reply.usage_metadata or {}
        turn["input_tokens"] += usage.get("input_tokens", 0)
        turn["output_tokens"] += usage.get("output_tokens", 0)
        turn["cached_tokens"] += (usage.get("input_token_details") or {}).get("cache_read", 0)
        return {"messages": [reply], "turn": turn}

    async def tools(state: GenieState, config: RunnableConfig):
        turn = dict(state["turn"])
        constraints = state["constraints"]
        replies = []
        for call in state["messages"][-1].tool_calls:
            name, call_id = call["name"], call["id"]
            if name not in MODEL_TOOLS:
                ok, data = False, {"code": "TOOL_NOT_ALLOWED", "message": f"{name} is not available."}
            else:
                args = inject_constraints(name, call["args"], constraints)
                ok, data = await call_tool(config, turn, name, args, call_id)
            if ok and name == "add_to_cart":
                turn.update(cart_changed=True, cart=data, preview=None, preview_error=None)
            if name == "preview_order":
                turn["preview" if ok else "preview_error"] = data
            body = compact(name, data) if ok else {"error": data}
            limit = constraints.get("max_total")
            if ok and name == "add_to_cart" and limit and data["total"] > limit:
                # Tell the model now, while it can still pick something that fits.
                body = {
                    **body,
                    "over_limit": f"The dish WAS added and is in the cart now. The cart total ₹{data['total']} "
                    f"is above the user's ₹{limit} limit, so no preview can be shown yet. Either lower the "
                    "quantity or swap to a cheaper dish, or keep it and say in one sentence what you "
                    "added; the app then tells the user the total and asks for a new limit. Never say an "
                    "item was not added when this result shows it was.",
                }
            replies.append(
                ToolMessage(content=json.dumps(body, ensure_ascii=False), tool_call_id=call_id, name=name)
            )
        return {"messages": replies, "turn": turn}

    async def auto_preview(state: GenieState, config: RunnableConfig):
        """The cart changed, so the user must see a preview even if the model did not ask for one."""
        turn = dict(state["turn"])
        await run_preview(config, turn, state["constraints"])
        error = turn["preview_error"]
        if error and error.get("code") != "CART_EMPTY":
            text = render.preview_failed_text(error, state["hinglish"], turn.get("cart"))
            return {"turn": turn, "messages": [say(config, text)]}
        return {"turn": turn}

    async def present(state: GenieState, config: RunnableConfig):
        preview = state["turn"]["preview"]
        constraints = state["constraints"]
        avoided = sorted(
            set(state["context"]["profile"]["allergens"]) | set(constraints["exclude_allergens"])
        )
        diet = stricter_diet(state["context"]["profile"]["diet"], intent.effective_diet(constraints))
        warnings = list(preview["warnings"])
        limit = constraints.get("max_eta_minutes")
        if limit and preview["eta_minutes"] > limit:
            warnings.append(f"This arrives in {preview['eta_minutes']} min, later than your {limit} min.")
        preview = {**preview, "warnings": warnings}
        emit(config, {"type": "preview", "preview": preview})
        message = say(config, render.preview_text(preview, state["hinglish"], avoided, diet))
        shown = ", ".join(f"{i['quantity']} × {i['name']}" for i in preview["items"])
        message.additional_kwargs["preview_note"] = (
            f"The app showed the user an order preview from {preview['restaurant_name']}: {shown}; "
            f"total ₹{preview['total']}. It asked for a yes or a change."
        )
        pending = {
            "confirmation_id": preview["confirmation_id"],
            "total": preview["total"],
            "requires_high_value": preview["requires_high_value_confirmation"],
            "stage": "awaiting_yes",
        }
        return {"messages": [message], "pending": pending}

    async def place(state: GenieState, config: RunnableConfig):
        turn = dict(state["turn"])
        pending = state["pending"]
        args = {
            "confirmation_id": pending["confirmation_id"],
            "confirm_high_value": pending["stage"] == "awaiting_high_value",
        }
        ok, data = await call_tool(config, turn, "place_order", args, "place")
        if ok:
            turn["order"] = data
            emit(config, {"type": "order", "order": data})
            return {
                "turn": turn,
                "pending": None,
                "constraints": intent.after_order(state["constraints"]),
                "messages": [say(config, render.placed_text(data, state["hinglish"]))],
            }
        if data.get("code") in ("CONFIRMATION_EXPIRED", "CART_CHANGED"):
            await run_preview(config, turn, state["constraints"])
            if turn["preview"]:
                return {"turn": turn, "pending": None}
        return {
            "turn": turn,
            "pending": None,
            "messages": [say(config, f"I couldn't place the order: {data.get('message')}")],
        }

    async def second_confirm(state: GenieState, config: RunnableConfig):
        pending = {**state["pending"], "stage": "awaiting_high_value"}
        text = render.second_confirm_text(pending["total"], state["hinglish"])
        return {"pending": pending, "messages": [say(config, text)]}

    async def reconfirm(state: GenieState, config: RunnableConfig):
        return {"messages": [say(config, render.reconfirm_text(state["hinglish"]))]}

    async def declined(state: GenieState, config: RunnableConfig):
        return {"messages": [say(config, render.declined_text(state["hinglish"]))]}

    async def clarify(state: GenieState, config: RunnableConfig):
        return {"messages": [say(config, render.clarify_empty_cart_text(state["hinglish"]))]}

    async def stale(state: GenieState, config: RunnableConfig):
        text = "That preview is no longer current. Ask me to show your cart again."
        return {"messages": [say(config, text)]}

    def after_agent(state: GenieState) -> str:
        if getattr(state["messages"][-1], "tool_calls", None):
            return "tools"
        turn = state["turn"]
        if turn["preview"]:
            return "present"
        if turn["cart_changed"] and not turn["preview_error"]:
            return "auto_preview"
        return END

    graph = StateGraph(GenieState)
    for name, node in (
        ("intake", intake),
        ("agent", agent),
        ("tools", tools),
        ("auto_preview", auto_preview),
        ("present", present),
        ("place", place),
        ("second_confirm", second_confirm),
        ("reconfirm", reconfirm),
        ("declined", declined),
        ("clarify", clarify),
        ("stale", stale),
    ):
        graph.add_node(name, node)

    graph.add_edge(START, "intake")
    graph.add_conditional_edges(
        "intake",
        lambda s: s["route"],
        ["agent", "auto_preview", "place", "second_confirm", "reconfirm", "declined", "clarify", "stale"],
    )
    graph.add_conditional_edges("agent", after_agent, ["tools", "present", "auto_preview", END])
    graph.add_conditional_edges(
        "tools", lambda s: "present" if s["turn"]["preview"] else "agent", ["present", "agent"]
    )
    graph.add_conditional_edges(
        "auto_preview", lambda s: "present" if s["turn"]["preview"] else END, ["present", END]
    )
    graph.add_conditional_edges(
        "place", lambda s: "present" if s["turn"]["preview"] else END, ["present", END]
    )
    for name in ("present", "second_confirm", "reconfirm", "declined", "clarify", "stale"):
        graph.add_edge(name, END)
    return graph.compile(checkpointer=checkpointer)
