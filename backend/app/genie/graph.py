"""Genie as a LangGraph state machine.

    intake ──> agent <──> tools ──> present (preview, then wait for the user)
       │         └──> auto_preview ──> present
       └──> place / second_confirm / reconfirm / declined / clarify

The model understands the customer: it searches, fills the cart, asks when a choice is needed, and
judges each cart change before it happens. Code owns everything that must not go wrong: reading "yes",
carrying stated constraints into tool calls, saying what changed in the cart, showing the preview,
and calling place_order.
"""

import json
import re
from typing import Annotated, Any, Optional, TypedDict

from langchain_core.messages import AIMessage, AnyMessage, SystemMessage, ToolMessage, trim_messages
from langchain_core.runnables import RunnableConfig
from langgraph.constants import TAG_NOSTREAM
from langgraph.graph import END, START, StateGraph
from langgraph.graph.message import add_messages

from app.db import transaction
from app.genie import intent, render
from app.genie.judge import judge_changes
from app.genie.mcp_client import MODEL_TOOLS, McpToolClient
from app.genie.prompts import system_prompt
from app.models import Dish, User
from app.services import catalog
from app.services.context import build_context, cart_summary
from app.services.guardrails import normalize_diet, stricter_diet

MAX_AGENT_STEPS = 8
HISTORY_MESSAGES = 30
MAX_OPTIONS = 4
ASK_TOOL = {
    "type": "function",
    "function": {
        "name": "ask_customer",
        "description": (
            "Ask the customer to choose or clarify, and wait for the answer. Use it to show other "
            "options, or when you cannot tell which dish they mean. Never use it to repeat a question they "
            "have answered: if their reply points to a dish or size, add it. The app prints the dishes "
            "with price and spice level, so do not list them yourself."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "question": {"type": "string", "description": "One short question, in the customer's language."},
                "dish_ids": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": (
                        "Up to 4 dish ids to choose from. Check each name: every one must fit what they "
                        "asked for (only rice dishes when they asked for rice)."
                    ),
                },
            },
            "required": ["question"],
        },
    },
}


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
        "tool_errors": [],
        "cart_error": None,
        "repreview": False,
        "cart_before": None,
        "asked": False,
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
        # Only a limit the user stated is a hard limit; the profile budget is just a warning.
        args.pop("max_total", None)
        if constraints.get("max_total"):
            args["max_total"] = constraints["max_total"]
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


_CONFIRM_INVITE = re.compile(
    r"(?:confirm|place|proceed with|go ahead with) (?:the |this |your |my )?(?:current )?order\b"
    r"|(?:confirm|proceed|go ahead)\s*$"
    r"|order (?:place|confirm) kar",
    re.I,
)


def invites_confirmation(text: str) -> bool:
    """True if the closing question of a reply asks the user to confirm the order."""
    if "?" not in text:
        return False
    question = re.split(r"[.!\n]", text[: text.rindex("?")])[-1]
    return bool(_CONFIRM_INVITE.search(question))


def last_reply(messages: list[AnyMessage]) -> Optional[AnyMessage]:
    """The assistant's last message before the user's newest one."""
    for message in reversed(messages[:-1]):
        if isinstance(message, AIMessage) and message.content:
            return message
    return None


def asked_to_confirm(messages: list[AnyMessage]) -> bool:
    """True if the assistant's last message (before the user's newest) asked to confirm an order."""
    message = last_reply(messages)
    return message is not None and invites_confirmation(str(message.content))


def open_question(messages: list[AnyMessage]) -> bool:
    """True if the assistant's last message asked something while holding back the preview."""
    message = last_reply(messages)
    return message is not None and bool(message.additional_kwargs.get("open_question"))


def for_model(message: AnyMessage) -> AnyMessage:
    """App-written previews become a short note, so the model does not copy their layout."""
    note = message.additional_kwargs.get("preview_note")
    return SystemMessage(content=note) if note else message


_CHANGE_CLAIM = re.compile(
    r"\bI(?:'ve| have)? (?:just |now )?(?:added|removed|replaced|swapped|updated|changed)\b"
    r"|\b(?:has|have) been (?:added|removed|replaced|swapped|updated|changed)\b"
    r"|\b(?:added|removed|quantity now|add kiya|hataya):",  # copying the app's own wording
    re.I,
)


def grounded_reply(content: str, turn: dict, cart: dict, hinglish: bool, limit: Optional[int]) -> str:
    """Cart changes are described by code from the carts themselves, never in the model's words."""
    if not turn["cart_changed"] and not _CHANGE_CLAIM.search(content):
        return content
    before = turn["cart_before"] if turn["cart_changed"] else cart
    parts = [render.cart_change_text(before, cart, hinglish)]
    if turn["cart_error"]:
        parts.append(f"I couldn't do that: {turn['cart_error']}")
    if turn["cart_changed"] and limit and cart["total"] > limit:
        parts.append(render.over_limit_text(cart["total"], limit, hinglish))
    return " ".join(parts)


async def offered_dishes(
    user_id: int, dish_ids: list, constraints: dict, restaurant_id: Optional[str]
) -> list[dict]:
    """The dishes behind ask_customer's ids: only safe ones, and only from the cart's restaurant."""
    found: dict[tuple, dict] = {}  # identical listings are shown once
    menus: dict[str, dict] = {}
    async with transaction() as session:
        user = await session.get(User, user_id)
        for dish_id in dict.fromkeys(str(d).strip().upper() for d in dish_ids):
            dish = await session.get(Dish, dish_id)
            if dish is None or (restaurant_id and dish.restaurant_id != restaurant_id):
                continue
            if dish.restaurant_id not in menus:
                menu = await catalog.get_menu(
                    session, user, dish.restaurant_id, safe_only=True,
                    diet=intent.effective_diet(constraints),
                    exclude_allergens=constraints.get("exclude_allergens") or None,
                )
                menus[dish.restaurant_id] = {d["dish_id"]: d for d in menu["dishes"]}
            view = menus[dish.restaurant_id].get(dish_id)
            if view:
                found.setdefault((view["name"], view["price"], view["spice_level"]), view)
    return list(found.values())[:MAX_OPTIONS]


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
            turn["cart_before"] = context["cart"]
            restaurant_id = context["cart"]["restaurant_id"]
            if restaurant_id:
                # Follow-up edits need the real menu of the cart's restaurant, not remembered results.
                menu = await catalog.get_menu(
                    session, user, restaurant_id, safe_only=True,
                    diet=intent.effective_diet(constraints),
                    exclude_allergens=constraints.get("exclude_allergens") or None,
                )
                context["cart_restaurant_menu"] = [
                    f"{d['dish_id']} {d['name']} ₹{d['price']} spice {d['spice_level']}" for d in menu["dishes"]
                ]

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
            elif not pending and open_question(state["messages"]) and intent.classify_reply(text) == "no":
                # Declining the model's suggestion leaves the cart as it was; offer that cart again.
                ok, cart = await call_tool(config, turn, "view_cart", {}, "intake-cart")
                if ok and cart["items"]:
                    turn["cart"] = cart
                    update["route"] = "auto_preview"
            elif not pending and intent.classify_reply(text) == "yes" and asked_to_confirm(state["messages"]):
                # The model invited a confirmation it cannot take. Show the real preview instead.
                ok, cart = await call_tool(config, turn, "view_cart", {}, "intake-cart")
                if ok and cart["items"]:
                    turn["cart"] = cart
                    update["route"] = "auto_preview"
            elif intent.states_only_a_limit(text):
                # "new limit is 600": the cart is unchanged, so show the preview under the new limit.
                ok, cart = await call_tool(config, turn, "view_cart", {}, "intake-cart")
                if ok and cart["items"]:
                    turn["cart"] = cart
                    update["route"] = "auto_preview"
            if update["route"] == "agent" and open_question(state["messages"]):
                turn["repreview"] = True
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
            specs = config["configurable"]["tool_specs"]
            # With an empty cart there is nothing to protect: the model picks, or asks in plain words.
            has_cart = bool(state["context"]["cart"]["items"])
            model = llm.bind_tools([*specs, ASK_TOOL] if has_cart else specs)
        # With something in the cart, hold the model's words back until they are checked against it.
        quiet = turn["cart_changed"] or bool(state["context"]["cart"]["items"])
        call_config = {**config, "tags": [*(config.get("tags") or []), TAG_NOSTREAM]} if quiet else config
        reply = await model.ainvoke([prompt, *map(for_model, history)], call_config)
        usage = reply.usage_metadata or {}
        turn["input_tokens"] += usage.get("input_tokens", 0)
        turn["output_tokens"] += usage.get("output_tokens", 0)
        turn["cached_tokens"] += (usage.get("input_token_details") or {}).get("cache_read", 0)
        # A failed action must never pass silently, even if the model says nothing about it.
        if turn["tool_errors"] and not reply.tool_calls and not str(reply.content).strip():
            reply.content = "I couldn't do that: " + " ".join(dict.fromkeys(turn["tool_errors"]))
            if not quiet:  # A held-back reply is sent when this node returns.
                emit(config, {"type": "text", "content": reply.content})
        if quiet and not reply.tool_calls:
            reply.content = grounded_reply(
                str(reply.content), turn, state["context"]["cart"], state.get("hinglish", False),
                state["constraints"].get("max_total"),
            )
        content = str(reply.content)
        if (
            not reply.tool_calls
            and "?" in content
            and not invites_confirmation(content)
            and (turn["cart_changed"] or turn["preview"] or turn["repreview"] or state["context"]["cart"]["items"])
        ):
            reply.additional_kwargs["open_question"] = True
        return {"messages": [reply], "turn": turn}

    async def tools(state: GenieState, config: RunnableConfig):
        turn = dict(state["turn"])
        constraints = state["constraints"]
        replies = []
        calls = state["messages"][-1].tool_calls
        changes = [c for c in calls if c["name"] == "add_to_cart"]
        refusal, question = None, None
        if changes:
            verdict, usage = await judge_changes(
                llm, config, state["messages"][:-1], state["context"]["cart"], changes
            )
            turn["input_tokens"] += usage.get("input_tokens", 0)
            turn["output_tokens"] += usage.get("output_tokens", 0)
            turn["cached_tokens"] += (usage.get("input_token_details") or {}).get("cache_read", 0)
            if verdict and not verdict.ok:
                refusal = (
                    f"Not done. The customer wants: {verdict.customer_wants} Problem: {verdict.problem} "
                    "Make the change they meant, or call ask_customer if they need to choose."
                )
        for call in calls:
            name, call_id = call["name"], call["id"]
            if name == "ask_customer":
                question = call["args"]
                continue
            if name not in MODEL_TOOLS:
                ok, data = False, {"code": "TOOL_NOT_ALLOWED", "message": f"{name} is not available."}
            elif name == "add_to_cart" and refusal:
                ok, data = False, {"code": "NOT_WHAT_WAS_ASKED", "message": refusal}
            else:
                args = inject_constraints(name, call["args"], constraints)
                ok, data = await call_tool(config, turn, name, args, call_id)
            if not ok:
                told = data.get("message", "That did not work.")
                if data.get("code") == "NOT_WHAT_WAS_ASKED":  # the detail is for the model only
                    told = "I haven't changed your cart, as I'm not sure what you meant. Which dish would you like?"
                turn["tool_errors"] = [*turn["tool_errors"], told]
                if name == "add_to_cart" and data.get("code") != "NOT_WHAT_WAS_ASKED":
                    turn["cart_error"] = data.get("message", "That did not work.")
            if ok and name == "add_to_cart":
                turn.update(cart_changed=True, cart=data, preview=None, preview_error=None, cart_error=None)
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
        cart = cart_summary(turn["cart"]) if turn["cart"] else state["context"]["cart"]
        if question is not None:
            dishes = await offered_dishes(
                config["configurable"]["user_id"], question.get("dish_ids") or [], constraints,
                cart["restaurant_id"],
            )
            call_id = next(c["id"] for c in calls if c["name"] == "ask_customer")
            listed = ", ".join(f"{n}={d['dish_id']} {d['name']}" for n, d in enumerate(dishes, 1))
            replies.append(
                ToolMessage(content=f"Shown to the customer. {listed}", tool_call_id=call_id, name="ask_customer")
            )
            text = render.question_text(str(question.get("question", "")), dishes)
            if turn["cart_changed"]:
                changed = render.cart_change_text(turn["cart_before"], cart, state.get("hinglish", False))
                text = f"{changed}\n\n{text}"
            message = say(config, text)
            message.additional_kwargs["open_question"] = True
            replies.append(message)
            turn["asked"] = True
        update: dict[str, Any] = {"messages": replies, "turn": turn}
        if turn["cart"]:
            context = {**state["context"], "cart": cart_summary(turn["cart"])}
            if turn["cart"]["restaurant_id"] != state["context"]["cart"]["restaurant_id"]:
                context.pop("cart_restaurant_menu", None)
            update["context"] = context
        return update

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
        last = state["messages"][-1]
        # The model is waiting on an answer, so a "yes" must answer it, not place an order.
        if last.additional_kwargs.get("open_question"):
            return END
        if turn["preview"]:
            return "present"
        if (turn["cart_changed"] or turn["repreview"]) and not turn["preview_error"]:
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
        "tools",
        # A question ends the turn. After a failed cart change the model explains before any preview.
        lambda s: END
        if s["turn"]["asked"]
        else "present" if s["turn"]["preview"] and not s["turn"]["cart_error"] else "agent",
        ["present", "agent", END],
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
