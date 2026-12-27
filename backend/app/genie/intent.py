"""Deterministic reading of user messages (English and Hinglish).

Safety decisions are made here, in code: whether a message is a "yes", and which constraints the
user has stated. The language model never makes either call.
"""

import re
from typing import Optional

from app.services.guardrails import ALLERGEN_ALIASES, stricter_diet

# --- yes / no ---------------------------------------------------------------------------------

_STRONG_YES = {
    "yes", "yeah", "yep", "yup", "yess", "yesss", "sure", "confirm", "confirmed", "proceed",
    "haan", "han", "haa", "ha", "bilkul", "absolutely", "definitely",
}
_YES_PHRASES = (
    "go ahead", "place it", "place the order", "place order", "place my order", "order it", "do it",
    "kar do", "kardo", "mangwa do", "mangwado", "bhej do", "bhejdo",
)
_WEAK_YES = {"ok", "okay", "fine", "good", "cool", "theek", "thik", "perfect", "great", "nice"}
_FILLER = {
    "please", "pls", "plz", "thanks", "thank", "you", "the", "my", "it", "that", "this", "order",
    "now", "ji", "hai", "kar", "do", "de", "karo", "go", "ahead", "place", "confirm", "sounds",
    "looks", "is", "lets", "let's", "bhai", "yaar", "i", "kardo", "mangwa", "mangwado", "bhej",
    "bhejdo", "then", "and",
}
_NEGATIVE = {
    "no", "nope", "nah", "nahi", "nahin", "cancel", "stop", "wait", "mat", "don't", "dont", "not",
    "ruko", "rehne",
}
_NEGATIVE_FILLER = _FILLER | {"want", "yet", "abhi", "thanks", "mind", "never", "do", "dena"}


def _tokens(text: str) -> list[str]:
    return re.findall(r"[a-z']+|\d+", text.lower().replace("’", "'"))


def classify_reply(text: str) -> str:
    """Returns "yes", "no", "unsure" (a bare ok) or "other" (anything with real content)."""
    tokens = _tokens(text)
    if not tokens or "?" in text:
        return "other"
    words = set(tokens)
    if words & _NEGATIVE:
        return "no" if words <= _NEGATIVE | _NEGATIVE_FILLER else "other"
    if not words <= _STRONG_YES | _WEAK_YES | _FILLER:
        return "other"
    joined = " ".join(tokens)
    if words & _STRONG_YES or any(re.search(rf"\b{p}\b", joined) for p in _YES_PHRASES):
        return "yes"
    if words & _WEAK_YES:
        return "unsure"
    return "other"


# --- constraints ------------------------------------------------------------------------------

_SEPARATORS = {"and", "or", "&", ",", "aur", "any", "the", "also", "either"}
_MONEY = r"(?:₹\s*|rs\.?\s*|inr\s*|rupees\s*)?"
_NOT_MONEY = r"(?!\s*(?:min|mins|minute|km|\d))"

_BUDGET_PATTERNS = (
    rf"(?:under|below|within|less than|upto|up to|not more than|max(?:imum)?(?: of)?|<=?)\s*{_MONEY}(\d{{2,6}}){_NOT_MONEY}",
    rf"(?:budget|limit)(?:\s*(?:is|of|to|now|=|:|should be|will be))*\s*{_MONEY}(\d{{2,6}}){_NOT_MONEY}",
    rf"(?:raise|increase|extend|bump|change|set)(?: (?:it|my|the|budget|limit|up))* to\s*{_MONEY}(\d{{2,6}}){_NOT_MONEY}",
    rf"(\d{{2,6}})\s*(?:rupees|rupaye|rs\.?|₹|/-)?\s*(?:ke andar|ke under|se kam|se niche|tak\b)",
    rf"(?:ok|okay|fine|go ahead) (?:with|at)\s*{_MONEY}(\d{{2,6}}){_NOT_MONEY}",
    rf"{_MONEY}(\d{{2,6}})\s*(?:is (?:fine|ok|okay)|chalega|budget|or less)",
)
_ETA_PATTERNS = (
    r"(?:in|within|under|less than|before|max)\s+(\d{1,3})\s*(?:min|mins|minute|minutes)\b",
    r"(\d{1,3})\s*(?:min|mins|minute|minutes)\s*(?:mein|me\b|ke andar|tak\b)",
)
_NO_LIMIT = re.compile(
    r"(no (?:budget |price )?limit|any (?:price|budget)|budget (?:doesn'?t|does not) matter|"
    r"ignore (?:the |my )?budget|budget hata)"
)
_PERSONAL_DIET = re.compile(
    r"\b(?:i am|i'm|im|i eat|main|mai|hum)\s+(?:a\s+|only\s+)?(?:pure\s+|strictly?\s+)?"
    r"(vegetarian|veg|jain|eggetarian|shakahari|vegan)\b"
)
_DIET_WORDS = {
    "jain": "jain",
    "vegan": "veg",
    "vegetarian": "veg",
    "veg": "veg",
    "shakahari": "veg",
    "eggetarian": "eggetarian",
}
_MEAT_WORDS = re.compile(r"\b(chicken|mutton|fish|prawns?|crab|meat|NONVEG|murgh|gosht)\b")


def _lookup(words: list[str], start: int) -> tuple[tuple[str, ...], int]:
    two = " ".join(words[start : start + 2])
    if two in ALLERGEN_ALIASES:
        return ALLERGEN_ALIASES[two], 2
    if start < len(words) and words[start] in ALLERGEN_ALIASES:
        return ALLERGEN_ALIASES[words[start]], 1
    return (), 0


def _allergens_after(fragment: str) -> set[str]:
    words = re.findall(r"[a-z_&]+|,", fragment)
    found: set[str] = set()
    i = 0
    while i < len(words):
        if words[i] in _SEPARATORS:
            i += 1
            continue
        tags, used = _lookup(words, i)
        if not used:
            break
        found.update(tags)
        i += used
    return found


def _allergens_before(fragment: str) -> set[str]:
    words = re.findall(r"[a-z_&]+|,", fragment)
    found: set[str] = set()
    while words:
        if words[-1] in _SEPARATORS | {"a", "an"}:
            words.pop()
            continue
        two = " ".join(words[-2:])
        if two in ALLERGEN_ALIASES:
            found.update(ALLERGEN_ALIASES[two])
            del words[-2:]
        elif words[-1] in ALLERGEN_ALIASES:
            found.update(ALLERGEN_ALIASES[words.pop()])
        else:
            break
    return found


def extract_allergens(text: str) -> set[str]:
    text = text.lower().replace("’", "'")
    found: set[str] = set()
    after = (
        r"\b(?:allergic to|allergy to|no|without|avoid|bina|can't have|cant have|cannot have|"
        r"can't eat|cant eat|cannot eat|don't add|dont add|skip)\s+"
    )
    for match in re.finditer(after, text):
        found |= _allergens_after(text[match.end() :])
    before = r"(?:[- ]free\b|\s+allerg(?:y|ic|ies)\b|\s+se allergy\b|\s+(?:mat|nahi|nahin)\s+(?:dalna|daalna|dena|chahiye)\b)"
    for match in re.finditer(before, text):
        found |= _allergens_before(text[: match.start()])
    return found


def update_constraints(previous: Optional[dict], text: str) -> dict:
    """Folds what the user just said into the constraints carried through the conversation."""
    state = {
        "personal_diet": None,
        "request_diet": None,
        "exclude_allergens": [],
        "max_total": None,
        "max_eta_minutes": None,
        **(previous or {}),
    }
    lowered = text.lower().replace("’", "'")

    allergens = set(state["exclude_allergens"]) | extract_allergens(lowered)

    personal = _PERSONAL_DIET.search(lowered)
    if personal:
        word = personal.group(1)
        state["personal_diet"] = stricter_diet(_DIET_WORDS[word], state["personal_diet"])
        if word == "vegan":
            allergens |= {"dairy", "egg"}
    plain = re.sub(r"\bnon[\s\-_]?veg(?:etarian)?\b", " NONVEG ", lowered)
    request = None
    for word in re.findall(r"\b(jain|vegan|vegetarian|veg|shakahari|eggetarian)\b", plain):
        request = stricter_diet(_DIET_WORDS[word], request)
        if word == "vegan":
            allergens |= {"dairy", "egg"}
    if request:
        state["request_diet"] = request
    elif _MEAT_WORDS.search(plain):
        state["request_diet"] = None
    state["exclude_allergens"] = sorted(allergens)

    for pattern in _ETA_PATTERNS:
        match = re.search(pattern, lowered)
        if match:
            state["max_eta_minutes"] = int(match.group(1))
            break
    else:
        if re.search(r"\b(half an hour|aadhe ghante)\b", lowered):
            state["max_eta_minutes"] = 30

    if _NO_LIMIT.search(lowered):
        state["max_total"] = None
    else:
        for pattern in _BUDGET_PATTERNS:
            match = re.search(pattern, lowered.replace(",", ""))
            if match:
                state["max_total"] = int(match.group(1))
                break
    return state


def effective_diet(constraints: dict) -> Optional[str]:
    personal, request = constraints.get("personal_diet"), constraints.get("request_diet")
    if personal:
        return stricter_diet(personal, request)
    return request


def after_order(constraints: dict) -> dict:
    """Per-order limits end with the order; allergies and self-described diet stay."""
    return {**constraints, "request_diet": None, "max_total": None, "max_eta_minutes": None}


_MAKE_IT = re.compile(
    r"^\s*(?:make (?:it|that|them)|isko|inko)\s+(?:a\s+)?(?:\d+|one|two|three|four|five|double|do|teen)"
    r"(?:\s+(?:of (?:them|those)|please|pls|kar do|kardo))*\s*[.!]?\s*$"
)


_SIZE = re.compile(r"\b(small|medium|half|regular|large|combo)\b(?!\s+(?:an\s+)?hour)")


def size_mismatch(text: str, dish_name: str) -> Optional[str]:
    """The size the user asked for, if this dish is the one they named but comes in another size."""
    lowered = text.lower()
    sizes = set(_SIZE.findall(lowered))
    if len(sizes) != 1:
        return None
    size = sizes.pop()
    name = dish_name.lower()
    if re.search(rf"\b{size}\b", name):
        return None
    base = re.sub(r"\(.*?\)", "", name)
    words = [w for w in re.findall(r"[a-z]+", base) if len(w) > 3 and w not in ("veg", "with")]
    return size if any(w in lowered for w in words) else None


_OPTIONS_PHRASE = re.compile(
    r"\b(?:(?:some|any|another|other|more|different)(?: other)? (?:options?|choices?|alternatives?|dish(?:es)?|items?)"
    r"|(?:what|anything|something) else|alternatives?|kuch aur|aur kuch|aur kya|dusra kuch|koi aur(?: option)?)\b"
)
_OPTIONS_FILLER = {
    "is", "are", "there", "some", "any", "the", "a", "an", "me", "show", "do", "you", "have", "got",
    "what", "can", "i", "see", "please", "pls", "options", "option", "other", "to", "this", "that",
    "dont", "don't", "want", "like", "no", "not", "hmm", "ok", "okay", "here", "for", "it", "then",
    "hai", "kya", "batao", "dikhao", "do", "suggest", "of", "something", "else", "one", "from",
}


_CHANGE_VERB = re.compile(r"\b(add|order|swap|replace|remove|delete|put|include|change|make|daal|dal|hata|badal)\b")


def asks_for_options(text: str) -> bool:
    """True for "is there some other option?": the user wants to see choices, not change the cart."""
    lowered = text.lower().replace("\u2019", "'")
    return bool(_OPTIONS_PHRASE.search(lowered)) and not _CHANGE_VERB.search(lowered)


def is_bare_options_request(text: str) -> bool:
    """An options question with no dish, price or other condition, which code can answer itself."""
    lowered = text.lower().replace("\u2019", "'")
    return all(t in _OPTIONS_FILLER for t in _tokens(_OPTIONS_PHRASE.sub(" ", lowered)))


_ORDINALS = {"1": 0, "first": 0, "pehla": 0, "2": 1, "second": 1, "3": 2, "third": 2, "4": 3, "fourth": 3}
_PICK_FILLER = {
    "the", "a", "one", "option", "number", "please", "pls", "give", "me", "i", "i'll", "ill", "want",
    "take", "have", "get", "lets", "let's", "go", "for", "instead", "ok", "okay", "yes", "that",
    "this", "try", "then", "it", "dish", "wala", "do", "de", "karo", "chahiye", "like", "would",
}


def picked_option(text: str, names: list[str]) -> Optional[int]:
    """Which offered dish the message picks, by number or name. None if it says anything more."""
    words = [t for t in _tokens(text) if t not in _PICK_FILLER]
    if not words:
        return None
    if len(words) == 1 and words[0] in _ORDINALS:
        index = _ORDINALS[words[0]]
        return index if index < len(names) else None
    matches = [i for i, name in enumerate(names) if set(words) <= set(re.findall(r"[a-z]+", name.lower()))]
    return matches[0] if len(matches) == 1 else None


def is_bare_quantity_change(text: str) -> bool:
    return bool(_MAKE_IT.match(text.lower()))


_LIMIT_WORDS = {
    "new", "limit", "budget", "is", "my", "the", "now", "ok", "okay", "then", "set", "it", "to",
    "raise", "increase", "extend", "bump", "change", "up", "please", "pls", "fine", "rs", "rupees",
    "inr", "no", "of", "max", "maximum", "upto", "under", "below", "within", "chalega", "hai", "kar",
    "do", "kardo", "rakho", "price", "any", "matter", "doesn't", "doesnt", "does", "not", "ignore",
    "hata", "hatao", "sure", "yes", "haan", "and", "should", "be", "will", "tak", "ke", "andar",
}


def states_only_a_limit(text: str) -> bool:
    """True for messages like "new limit is 600" or "no limit", which only change the budget."""
    lowered = text.lower().replace("’", "'").replace(",", "")
    states_limit = bool(_NO_LIMIT.search(lowered)) or any(re.search(p, lowered) for p in _BUDGET_PATTERNS)
    return states_limit and all(t.isdigit() or t in _LIMIT_WORDS for t in _tokens(lowered))


_HINGLISH = {
    "mujhe", "chahiye", "karo", "hai", "nahi", "nahin", "bhai", "khana", "wala", "teekha", "tikha",
    "thoda", "aur", "mein", "andar", "haan", "kuch", "mangwa", "mangao", "bhejo", "bina", "kam",
    "yaar", "kya", "acha", "accha", "dedo", "kardo", "lao", "bhookh", "raat", "dopahar",
}


def is_hinglish(text: str) -> bool:
    words = set(_tokens(text))
    return len(words & _HINGLISH) >= 2 or bool(words & {"mujhe", "chahiye", "mangwa", "bhookh"})
