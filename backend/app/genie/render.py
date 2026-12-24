"""Order previews and confirmations are written by code, so prices and items are always exact."""

from typing import Optional


def _lines(items: list[dict]) -> str:
    return "\n".join(
        f"- {i['quantity']} × {i['name']} — ₹{i.get('line_total', i['quantity'] * i['unit_price'])}"
        + (f" (for {i['added_by']})" if i.get("added_by") else "")
        for i in items
    )


def preview_text(preview: dict, hinglish: bool, avoided: list[str], diet: Optional[str]) -> str:
    checked = []
    if diet and diet != "nonveg":
        checked.append(diet)
    if avoided:
        checked.append("no " + ", ".join(a.replace("_", " ") for a in avoided))
    warnings = [w for w in preview["warnings"] if "Ask the user" not in w]
    parts = [
        f"{'Aapka order' if hinglish else 'Here is your order from'} **{preview['restaurant_name']}**"
        + (" se:" if hinglish else ":"),
        _lines(preview["items"]),
        f"**Total ₹{preview['total']}** · "
        + (f"lagbhag {preview['eta_minutes']} min mein" if hinglish else f"arrives in about {preview['eta_minutes']} min"),
        f"Deliver to: {preview['address']}",
    ]
    if any(i.get("added_by") for i in preview["items"]):
        # Group order: each dish was checked against the person who added it, not one shared rule.
        yours = f" Your own dishes: {'; '.join(checked)}." if checked else ""
        parts.append(f"Each dish is checked against the diet and allergies of whoever added it.{yours}")
    elif checked:
        parts.append(f"Checked: {'; '.join(checked)}.")
    parts += [f"⚠ {w}" for w in warnings]
    if preview["requires_high_value_confirmation"]:
        parts.append(
            "Yeh ₹2,000 se upar hai, isliye main do baar confirm karunga."
            if hinglish
            else "This is above ₹2,000, so I will ask you to confirm twice."
        )
    parts.append(
        "Order place karun? **Yes / haan** bolo, ya batao kya badalna hai."
        if hinglish
        else "Reply **yes** to place it, or tell me what to change."
    )
    return "\n\n".join(parts)


def second_confirm_text(total: int, hinglish: bool) -> str:
    if hinglish:
        return f"Pakka? Yeh bada order hai: **₹{total}**. Place karne ke liye dobara **yes** bolo."
    return f"Just to be sure: this is a large order of **₹{total}**. Reply **yes** again to place it."


def placed_text(order: dict, hinglish: bool) -> str:
    if hinglish:
        return (
            f"Order ho gaya! **{order['order_id']}** · ₹{order['total']} · "
            f"lagbhag {order['eta_minutes']} min. Live status yahin dikhega."
        )
    return (
        f"Order placed! **{order['order_id']}** from {order['restaurant_name']} · ₹{order['total']} · "
        f"about {order['eta_minutes']} min. I'll post status updates here."
    )


def declined_text(hinglish: bool) -> str:
    if hinglish:
        return "Theek hai, order place nahi kiya. Cart waise hi hai — kya badalna hai?"
    return "Okay, I have not placed it. Your cart is still there. What would you like to change?"


def reconfirm_text(hinglish: bool) -> str:
    if hinglish:
        return "Order place karne ke liye **yes / haan** bolo, ya batao kya badalna hai."
    return "To place the order please reply **yes**, or tell me what to change."


def clarify_empty_cart_text(hinglish: bool) -> str:
    if hinglish:
        return "Aapka cart khaali hai. Kis dish ke do chahiye?"
    return "Your cart is empty. Which dish would you like two of?"


def preview_failed_text(error: dict, hinglish: bool, cart: Optional[dict] = None) -> str:
    if error.get("code") == "OVER_BUDGET":
        total = error.get("details", {}).get("total")
        limit = error.get("details", {}).get("max_total")
        items = ", ".join(f"{i['quantity']} × {i['name']}" for i in (cart or {}).get("items", []))
        if hinglish:
            held = f"Cart mein hai: {items}. " if items else ""
            return (
                f"{held}Total ₹{total} hai, jo aapke ₹{limit} limit se zyada hai. Naya limit batao "
                "(jaise 'limit 600' ya 'no limit'), ya kuch sasta dhoondhun?"
            )
        held = f"Your cart has {items}. " if items else ""
        return (
            f"{held}The total is ₹{total}, above your ₹{limit} limit. Tell me a new limit "
            "(for example 'limit 600', or 'no limit'), or should I find something cheaper?"
        )
    return f"I can't prepare that order yet: {error.get('message', 'something went wrong')}"
