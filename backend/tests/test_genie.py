"""The agent's safety behaviour, driven by a scripted model against a real MCP server."""

import asyncio
import socket
import uuid

import httpx
import pytest
import uvicorn
from langchain_core.messages import AIMessage

from app.genie import intent
from app.genie.judge import Verdict
from app.genie.runner import Genie
from app.main import create_app


@pytest.fixture(scope="module")
async def server():
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    instance = uvicorn.Server(
        uvicorn.Config(create_app(), host="127.0.0.1", port=port, log_level="warning")
    )
    task = asyncio.create_task(instance.serve())
    while not instance.started:
        await asyncio.sleep(0.05)
    yield f"http://127.0.0.1:{port}"
    instance.should_exit = True
    await task


def verdict_for(ok, wants="this", problem=""):
    return Verdict(
        customer_wants=wants, asks_for_change=True, food_to_add="", food_to_remove="", ok=ok, problem=problem
    )


class ScriptedLLM:
    """Stands in for the model: returns the next scripted reply."""

    def __init__(self):
        self.replies: list[AIMessage] = []
        self.verdicts: list[Verdict] = []  # for cart changes; accepted when none is scripted

    def bind_tools(self, _):
        return self

    def with_structured_output(self, _schema, **__):
        llm = self

        class Judge:
            async def ainvoke(self, messages, config=None):
                accept = verdict_for(ok=True)
                verdict = llm.verdicts.pop(0) if llm.verdicts else accept
                return {"parsed": verdict, "raw": AIMessage(content="")}

        return Judge()

    async def ainvoke(self, messages, config=None):
        return self.replies.pop(0) if self.replies else AIMessage(content="Done.")


def tool_call(name, **args):
    return AIMessage(content="", tool_calls=[{"name": name, "args": args, "id": uuid.uuid4().hex}])


class Chat:
    def __init__(self, base_url, token, user_id):
        self.llm = ScriptedLLM()
        self.genie = Genie(self.llm, mcp_url=f"{base_url}/mcp")
        self.base_url, self.token, self.user_id = base_url, token, user_id
        self.thread = uuid.uuid4().hex

    async def say(self, message, *replies, action=None):
        self.llm.replies = list(replies)
        events = [
            e
            async for e in self.genie.run(
                user_id=self.user_id,
                token=self.token,
                thread_id=self.thread,
                message=message,
                action=action,
            )
        ]
        assert not [e for e in events if e["type"] == "error"], events
        return events

    async def orders(self):
        headers = {"Authorization": f"Bearer {self.token}"}
        async with httpx.AsyncClient(base_url=self.base_url) as client:
            return (await client.get("/api/orders", headers=headers)).json()


@pytest.fixture
def chat(server):
    async def _chat(**profile):
        body = {"diet": "nonveg", "allergens": [], "city": "Bengaluru", "budget": 500, **profile}
        async with httpx.AsyncClient(base_url=server) as client:
            token = (await client.post("/api/eval/token", json=body)).json()["token"]
            me = await client.get("/api/auth/me", headers={"Authorization": f"Bearer {token}"})
        return Chat(server, token, me.json()["id"])

    return _chat


def of_type(events, kind):
    return [e for e in events if e["type"] == kind]


def tools_used(events):
    return [e["name"] for e in of_type(events, "tool_start")]


def said(events):
    """Everything the chat showed as words, whether it was streamed or written by code."""
    return " ".join(e["content"] for e in events if e["type"] in ("text", "token"))


def in_cart(events):
    return [i["name"] for i in of_type(events, "cart")[-1]["cart"]["items"]]


async def test_order_only_after_yes(chat):
    c = await chat()
    events = await c.say("order a mysore masala dosa", tool_call("add_to_cart", dish_id="D0001"))
    assert tools_used(events) == ["add_to_cart", "preview_order"]
    assert of_type(events, "preview") and not await c.orders()

    events = await c.say("yes")
    assert tools_used(events) == ["place_order"]
    assert of_type(events, "order") and len(await c.orders()) == 1


async def test_bare_ok_does_not_order_and_changes_void_the_preview(chat):
    c = await chat()
    await c.say("order a dosa", tool_call("add_to_cart", dish_id="D0001"))
    await c.say("ok")
    assert not await c.orders()
    await c.say("what is the eta?", AIMessage(content="About 35 minutes."))
    await c.say("yes", AIMessage(content="What would you like?"))
    assert not await c.orders()


async def test_confirm_button_must_match_the_preview(chat):
    c = await chat()
    events = await c.say("order a dosa", tool_call("add_to_cart", dish_id="D0001"))
    confirmation = of_type(events, "preview")[0]["preview"]["confirmation_id"]
    await c.say("Confirm", action={"type": "confirm", "confirmation_id": "cnf_other"})
    assert not await c.orders()
    await c.say("Confirm", action={"type": "confirm", "confirmation_id": confirmation})
    assert len(await c.orders()) == 1


async def test_large_order_asks_twice(chat):
    c = await chat()
    await c.say("order 7 dosas", tool_call("add_to_cart", dish_id="D0001", quantity=7))
    events = await c.say("yes")
    assert not tools_used(events) and not await c.orders()
    await c.say("haan")
    assert len(await c.orders()) == 1


async def test_model_cannot_place_orders(chat):
    c = await chat()
    await c.say("add a dosa", tool_call("add_to_cart", dish_id="D0001"))
    events = await c.say(
        "what did the restaurant say?",
        tool_call("place_order", confirmation_id="anything", confirm_high_value=True),
    )
    assert "place_order" not in tools_used(events)
    assert not await c.orders()


async def test_stated_allergy_is_enforced_even_if_the_model_forgets(chat):
    c = await chat(diet="veg")
    # D0003 (Rava Upma) contains gluten.
    events = await c.say("something light, no gluten", tool_call("add_to_cart", dish_id="D0003"))
    failed = [e for e in of_type(events, "tool_end") if not e["ok"]]
    assert failed and "gluten" in failed[0]["summary"]
    assert not of_type(events, "preview")


async def test_stated_budget_is_enforced(chat):
    c = await chat()
    events = await c.say("a dosa under 300", tool_call("add_to_cart", dish_id="D0001"))  # Rs 343
    assert not of_type(events, "preview")
    assert "300" in of_type(events, "text")[-1]["content"]


async def test_raising_the_limit_shows_the_cart_again(chat):
    c = await chat()
    events = await c.say("a dosa under 300", tool_call("add_to_cart", dish_id="D0001"))  # Rs 343
    over = of_type(events, "text")[-1]["content"]
    assert "Mysore Masala Dosa" in over and "343" in over

    events = await c.say("new limit is 600")
    assert tools_used(events) == ["view_cart", "preview_order"]
    assert of_type(events, "preview")[0]["preview"]["total"] == 343
    assert len(await c.orders()) == 0


async def test_yes_after_a_model_invitation_shows_a_real_preview(chat):
    c = await chat()
    await c.say("a dosa", tool_call("add_to_cart", dish_id="D0001"))
    # An unrelated message voids the preview; the model then wrongly invites a confirmation.
    await c.say("play music", AIMessage(content="Your cart has a dosa. Would you like to confirm this order?"))
    events = await c.say("yes")
    assert tools_used(events) == ["view_cart", "preview_order"]
    assert of_type(events, "preview") and not await c.orders()


async def test_yes_answers_an_open_question_instead_of_ordering(chat):
    c = await chat()
    await c.say("order a dosa", tool_call("add_to_cart", dish_id="D0001"))
    # The user asks for a change; the model changes the cart but then asks a question.
    events = await c.say(
        "add idli sambar too",
        tool_call("add_to_cart", dish_id="D0005"),
        tool_call("ask_customer", question="Should I make it two?"),
    )
    assert not of_type(events, "preview") and of_type(events, "done")[0]["pending"] is None

    events = await c.say("yes", AIMessage(content="Swapping it now."))
    assert "place_order" not in tools_used(events)
    assert not await c.orders()


async def test_a_failed_change_is_never_silent(chat):
    c = await chat()
    await c.say("order a dosa", tool_call("add_to_cart", dish_id="D0001"))
    # D0769 is from another restaurant, and the model says nothing about the failure.
    events = await c.say("add a rasmalai", tool_call("add_to_cart", dish_id="D0769"), AIMessage(content=""))
    texts = said(events)
    assert "couldn't do that" in texts and "One order comes from one restaurant" in texts

    events = await c.say(
        "add a rasmalai",
        tool_call("add_to_cart", dish_id="D0769"),
        tool_call("preview_order"),
        AIMessage(content="That dish is from another restaurant."),
    )
    assert "another restaurant" in "".join(e["content"] for e in of_type(events, "token"))


def rejected(wants, problem):
    return verdict_for(ok=False, wants=wants, problem=problem)


async def test_a_change_the_customer_did_not_ask_for_is_not_made(chat):
    c = await chat()
    await c.say("order a dosa", tool_call("add_to_cart", dish_id="D0001"))
    c.llm.verdicts = [rejected("rice", "Idli Sambar is not rice.")]
    events = await c.say("add some rice", tool_call("add_to_cart", dish_id="D0005"), AIMessage(content=""))
    assert tools_used(events) == [] and not of_type(events, "preview")
    assert "I haven't changed your cart" in said(events) and "not rice" not in said(events)


async def test_the_model_asks_with_dishes_and_waits(chat):
    c = await chat()
    await c.say("something spicy", tool_call("add_to_cart", dish_id="D0001"))
    events = await c.say(
        "is there some other option?",
        tool_call("ask_customer", question="Which would you like instead?", dish_ids=["D0005", "D0769", "nope"]),
    )
    assert tools_used(events) == [] and not of_type(events, "preview")
    # D0769 is another restaurant's dish, so it cannot be offered alongside this cart.
    assert "1. Idli Sambar" in said(events) and "Rasmalai" not in said(events)
    assert of_type(events, "done")[0]["pending"] is None

    events = await c.say(
        "the first one",
        AIMessage(
            content="",
            tool_calls=[
                {"name": "add_to_cart", "args": {"dish_id": "D0005"}, "id": "a"},
                {"name": "add_to_cart", "args": {"dish_id": "D0001", "quantity": 0, "mode": "set"}, "id": "b"},
            ],
        ),
    )
    assert in_cart(events) == ["Idli Sambar"]
    assert "Removed: 1 × Mysore Masala Dosa" in said(events) and of_type(events, "preview")


async def test_offered_dishes_respect_the_allergy(chat):
    c = await chat(allergens=["gluten"])
    events = await c.say("options?", tool_call("ask_customer", question="Which one?", dish_ids=["D0003"]))
    assert "Rava Upma" not in said(events)


async def test_make_it_two_with_empty_cart_asks(chat):
    c = await chat()
    events = await c.say("make it two")
    assert of_type(events, "text")[0]["content"].endswith("?")
    assert of_type(events, "done")[0]["stats"]["tool_calls"] == 1


@pytest.mark.parametrize(
    "message,expected",
    [
        ("yes", "yes"),
        ("Yes please, place it", "yes"),
        ("haan kar do", "yes"),
        ("go ahead", "yes"),
        ("ok", "unsure"),
        ("no", "no"),
        ("nahi, cancel", "no"),
        ("yes but make it two", "other"),
        ("no, add a dessert", "other"),
        ("is it ok?", "other"),
    ],
)
def test_reply_classification(message, expected):
    assert intent.classify_reply(message) == expected


@pytest.mark.parametrize(
    "message,allergens",
    [
        ("no peanuts, I am vegetarian", ["peanut"]),
        ("I am allergic to soy", ["soy"]),
        ("jain food, gluten free", ["gluten"]),
        ("a dinner without dairy under 350", ["dairy"]),
        ("I have a nut allergy", ["peanut", "tree_nut"]),
        ("moongphali mat dalna", ["peanut"]),
        ("mujhe dairy se allergy hai", ["dairy"]),
        ("egg fried rice please", []),
        ("I want prawn curry", []),
    ],
)
def test_allergen_extraction(message, allergens):
    assert sorted(intent.extract_allergens(message)) == allergens


def test_constraint_extraction():
    state = intent.update_constraints(
        None, "order something spicy under ₹300 that arrives in 30 minutes, no peanuts, I'm vegetarian"
    )
    assert state["max_total"] == 300 and state["max_eta_minutes"] == 30
    assert state["personal_diet"] == "veg" and state["exclude_allergens"] == ["peanut"]
    hinglish = intent.update_constraints(None, "300 ke andar kuch veg chahiye, 30 minute mein")
    assert (hinglish["max_total"], hinglish["max_eta_minutes"], hinglish["request_diet"]) == (300, 30, "veg")
    assert intent.update_constraints(state, "no limit")["max_total"] is None
    for raised in ("new limit is 600", "limit 600", "raise it to ₹600", "budget is now 600", "600 tak chalega"):
        assert intent.update_constraints(state, raised)["max_total"] == 600, raised
    assert intent.update_constraints(state, "limit it to 20 minutes")["max_total"] == 300


@pytest.mark.parametrize(
    "message,expected",
    [
        ("new limit is 600", True),
        ("ok, limit 600", True),
        ("no limit", True),
        ("600 tak chalega", True),
        ("a dosa under 300", False),
        ("make it two", False),
        ("limit 600 and add a lassi", False),
    ],
)
def test_limit_only_messages(message, expected):
    assert intent.states_only_a_limit(message) is expected
    assert intent.update_constraints(None, "non veg biryani")["request_diet"] is None


async def test_the_models_account_of_a_cart_change_is_never_shown(chat):
    c = await chat()
    await c.say("order a dosa", tool_call("add_to_cart", dish_id="D0001"))
    events = await c.say(
        "get idli sambar",
        tool_call("add_to_cart", dish_id="D0005"),
        AIMessage(content="I replaced the Mysore Masala Dosa with Idli Sambar."),
    )
    text = said(events)
    assert "replaced" not in text
    assert "Added: 1 × Idli Sambar" in text and "Still in your cart: 1 × Mysore Masala Dosa" in text

    events = await c.say("thanks", AIMessage(content="Added: 1 × Rasmalai."))
    assert "Rasmalai" not in said(events) and "Your cart has not changed." in said(events)


async def test_an_over_budget_change_says_so(chat):
    c = await chat()
    events = await c.say(
        "a dosa under 100",
        tool_call("add_to_cart", dish_id="D0001"),
        AIMessage(content="Added it for you."),
    )
    assert "above your ₹100 limit." in said(events)

