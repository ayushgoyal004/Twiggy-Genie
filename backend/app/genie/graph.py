"""Genie as a LangGraph state machine.

    intake ──> agent <──> tools ──> present (preview, then wait for the user)
       │         └──> auto_preview ──> present
       ├──> show_options / which_option / swap (alternatives; a swap ends in a preview)
       └──> place / second_confirm / reconfirm / declined / clarify

The model searches and fills the cart. Code owns everything that must not go wrong: reading "yes",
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
from app.genie.mcp_client import MODEL_TOOLS, McpToolClient
from app.genie.prompts import system_prompt
from app.models import Dish, User
from app.services import catalog
from app.services.context import build_context, cart_summary
from app.services.guardrails import normalize_diet, stricter_diet

MAX_AGENT_STEPS = 8
HISTORY_MESSAGES = 30
MAX_OPTIONS = 4


class GenieState(TypedDict, total=False):
    messages: Annotated[list[AnyMessage], add_messages]
    action: Optional[dict]  # a button press: {"type": "confirm"|"decline", "confirmation_id": ...}
    constraints: dict
    pending: Optional[dict]  # the preview waiting for the user's yes
    offer: Optional[dict]  # options just listed, and the cart dish one of them would replace
    last_added: Optional[str]  # dish id of the newest addition to the cart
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
        "read_only": False,
        "cart_before": None,
        "added_id": None,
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


async def _size_problem(text: str, dish_id: str) -> Optional[str]:
    """Stops the model from quietly adding a different size than the one the user named."""
    if not re.search(r"\b(small|medium|half|regular|large|combo)\b", text, re.I):
        return None
    async with transaction() as session:
        dish = await session.get(Dish, dish_id.strip().upper())
    size = intent.size_mismatch(text, dish.name) if dish else None
    if not size:
        return None
    return (
        f"Not added: the user asked for {size}, but {dish.name} is a different size. Pick the {size} "
        "one if the menu has it; otherwise tell the user which sizes exist and ask which they want."
    )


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


def closing_question(text: str) -> str:
    """The last question in a reply, unless it only asks for a confirmation the preview asks anyway."""
    questions = [s.strip() for s in re.split(r"(?<=[.!?])\s+|\n+", text) if s.strip().endswith("?")]
    return questions[-1] if questions and not invites_confirmation(questions[-1]) else ""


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
    parts.append(closing_question(content))
    return " ".join(p for p in parts if p)


def offer_options(cart: dict, dishes: list[dict], last_added: Optional[str]) -> Optional[dict]:
    """Alternatives from the cart's restaurant, closest in spice and price to the dish in question."""

    def base(name: str) -> str:
        return re.sub(r"\s*\(.*?\)", "", name).strip().lower()

    items = cart["items"]
    target = next((i for i in items if i["dish_id"] == last_added), None)
    if target is None and len(items) == 1:
        target = items[0]
    reference = target or items[-1]
    spice = next((d["spice_level"] for d in dishes if d["dish_id"] == reference["dish_id"]), 0)
    taken = {base(i["name"]) for i in items}
    ranked = sorted(
        dishes,
        key=lambda d: (abs(d["spice_level"] - spice), abs(d["price"] - reference["unit_price"]), -d["rating"]),
    )
    options = []
    for dish in ranked:
        if base(dish["name"]) not in taken:
            taken.add(base(dish["name"]))
            options.append({k: dish[k] for k in ("dish_id", "name", "price")})
    if not options:
        return None
    return {"swap_out": target, "options": options[:MAX_OPTIONS]}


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
            menu = {"dishes": []}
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
            "offer": None,
        }
        offer = state.get("offer")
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
            names = [o["name"] for o in offer["options"]] if offer else []
            picked = intent.picked_option(text, names) if offer else None
            if picked is not None:
                update.update(route="swap", offer={**offer, "choice": offer["options"][picked]})
            elif offer and intent.classify_reply(text) == "yes":
                update.update(route="which_option", offer=offer)
            elif intent.asks_for_options(text):
                # Asking to see choices must never change the cart.
                turn["read_only"] = True
                cart = context["cart"]
                if intent.is_bare_options_request(text) and cart["items"]:
                    listed = offer_options(cart, menu["dishes"], state.get("last_added"))
                    if listed:
                        update.update(route="show_options", offer=listed)
            elif intent.is_bare_quantity_change(text):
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
            if turn["read_only"]:
                specs = [s for s in specs if s["function"]["name"] != "add_to_cart"]
            model = llm.bind_tools(specs)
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
        latest = next((str(m.content) for m in reversed(state["messages"]) if m.type == "human"), "")
        for call in state["messages"][-1].tool_calls:
            name, call_id = call["name"], call["id"]
            mismatch = None
            if name == "add_to_cart" and call["args"].get("quantity", 1) != 0:
                mismatch = await _size_problem(latest, str(call["args"].get("dish_id", "")))
            if name not in MODEL_TOOLS:
                ok, data = False, {"code": "TOOL_NOT_ALLOWED", "message": f"{name} is not available."}
            elif name == "add_to_cart" and turn["read_only"]:
                ok, data = False, {
                    "code": "READ_ONLY",
                    "message": "Nothing was changed because you asked to see options. Tell me which one you want.",
                }
            elif mismatch:
                ok, data = False, {"code": "SIZE_MISMATCH", "message": mismatch}
            else:
                args = inject_constraints(name, call["args"], constraints)
                ok, data = await call_tool(config, turn, name, args, call_id)
            if not ok:
                turn["tool_errors"] = [*turn["tool_errors"], data.get("message", "That did not work.")]
                if name == "add_to_cart" and data.get("code") != "READ_ONLY":
                    turn["cart_error"] = data.get("message", "That did not work.")
            if ok and name == "add_to_cart":
                turn.update(cart_changed=True, cart=data, preview=None, preview_error=None, cart_error=None)
                if call["args"].get("quantity", 1) != 0:
                    turn["added_id"] = str(call["args"].get("dish_id", "")).strip().upper()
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
        update: dict[str, Any] = {"messages": replies, "turn": turn}
        if turn["added_id"]:
            update["last_added"] = turn["added_id"]
        if turn["cart"]:
            context = {**state["context"], "cart": cart_summary(turn["cart"])}
            if turn["cart"]["restaurant_id"] != state["context"]["cart"]["restaurant_id"]:
                context.pop("cart_restaurant_menu", None)
            update["context"] = context
        return update

    async def show_options(state: GenieState, config: RunnableConfig):
        offer = state["offer"]
        replacing = offer["swap_out"]["name"] if offer["swap_out"] else None
        text = render.options_text(
            state["context"]["cart"]["restaurant"], offer["options"], replacing, state["hinglish"]
        )
        message = say(config, text)
        message.additional_kwargs["open_question"] = True
        return {"messages": [message]}

    async def which_option(state: GenieState, config: RunnableConfig):
        message = say(config, render.which_option_text(state["hinglish"]))
        message.additional_kwargs["open_question"] = True
        return {"messages": [message]}

    async def swap(state: GenieState, config: RunnableConfig):
        """The user picked a listed option: add it, and only then take out the dish it replaces."""
        turn = dict(state["turn"])
        choice, old = state["offer"]["choice"], state["offer"]["swap_out"]
        args = {"dish_id": choice["dish_id"], "quantity": old["quantity"] if old else 1}
        args = inject_constraints("add_to_cart", args, state["constraints"])
        ok, data = await call_tool(config, turn, "add_to_cart", args, "swap-add")
        if not ok:
            text = f"I couldn't do that: {data.get('message')} Your cart is unchanged."
            return {"turn": turn, "offer": None, "messages": [say(config, text)]}
        cart = data
        if old:
            remove = {"dish_id": old["dish_id"], "quantity": 0, "mode": "set"}
            ok, data = await call_tool(config, turn, "add_to_cart", remove, "swap-remove")
            if ok:
                cart = data
        turn.update(cart_changed=True, cart=cart)
        text = render.cart_change_text(turn["cart_before"], cart_summary(cart), state["hinglish"])
        return {
            "turn": turn,
            "offer": None,
            "last_added": choice["dish_id"],
            "context": {**state["context"], "cart": cart_summary(cart)},
            "messages": [say(config, text)],
        }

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
        ("show_options", show_options),
        ("which_option", which_option),
        ("swap", swap),
    ):
        graph.add_node(name, node)

    graph.add_edge(START, "intake")
    graph.add_conditional_edges(
        "intake",
        lambda s: s["route"],
        [
            "agent", "auto_preview", "place", "second_confirm", "reconfirm", "declined", "clarify",
            "stale", "show_options", "which_option", "swap",
        ],
    )
    graph.add_conditional_edges(
        "swap", lambda s: "auto_preview" if s["turn"]["cart_changed"] else END, ["auto_preview", END]
    )
    graph.add_conditional_edges("agent", after_agent, ["tools", "present", "auto_preview", END])
    graph.add_conditional_edges(
        "tools",
        # After a failed cart change the model must explain before any preview is shown.
        lambda s: "present" if s["turn"]["preview"] and not s["turn"]["cart_error"] else "agent",
        ["present", "agent"],
    )
    graph.add_conditional_edges(
        "auto_preview", lambda s: "present" if s["turn"]["preview"] else END, ["present", END]
    )
    graph.add_conditional_edges(
        "place", lambda s: "present" if s["turn"]["preview"] else END, ["present", END]
    )
    for name in (
        "present", "second_confirm", "reconfirm", "declined", "clarify", "stale",
        "show_options", "which_option",
    ):
        graph.add_edge(name, END)
    return graph.compile(checkpointer=checkpointer)
