"""Diet and allergen rules. Every path that puts food in a cart goes through here."""

from dataclasses import dataclass
from typing import Iterable, Optional

DIETS = ("nonveg", "eggetarian", "veg", "jain")  # loosest to strictest
ALLERGENS = ("dairy", "gluten", "soy", "peanut", "tree_nut", "egg", "shellfish")

_DIET_ALIASES = {
    "nonveg": "nonveg",
    "non-veg": "nonveg",
    "non veg": "nonveg",
    "non_veg": "nonveg",
    "non-vegetarian": "nonveg",
    "non vegetarian": "nonveg",
    "veg": "veg",
    "vegetarian": "veg",
    "shakahari": "veg",
    "eggetarian": "eggetarian",
    "eggitarian": "eggetarian",
    "jain": "jain",
}

ALLERGEN_ALIASES: dict[str, tuple[str, ...]] = {
    "peanut": ("peanut",),
    "peanuts": ("peanut",),
    "groundnut": ("peanut",),
    "groundnuts": ("peanut",),
    "moongphali": ("peanut",),
    "mungfali": ("peanut",),
    "tree_nut": ("tree_nut",),
    "tree_nuts": ("tree_nut",),
    "tree nut": ("tree_nut",),
    "tree nuts": ("tree_nut",),
    "treenut": ("tree_nut",),
    "treenuts": ("tree_nut",),
    "cashew": ("tree_nut",),
    "cashews": ("tree_nut",),
    "kaju": ("tree_nut",),
    "almond": ("tree_nut",),
    "almonds": ("tree_nut",),
    "badam": ("tree_nut",),
    "walnut": ("tree_nut",),
    "walnuts": ("tree_nut",),
    "pistachio": ("tree_nut",),
    "pistachios": ("tree_nut",),
    # "nuts" is ambiguous, so exclude both kinds.
    "nut": ("peanut", "tree_nut"),
    "nuts": ("peanut", "tree_nut"),
    "dairy": ("dairy",),
    "milk": ("dairy",),
    "lactose": ("dairy",),
    "doodh": ("dairy",),
    "gluten": ("gluten",),
    "wheat": ("gluten",),
    "soy": ("soy",),
    "soya": ("soy",),
    "egg": ("egg",),
    "eggs": ("egg",),
    "anda": ("egg",),
    "shellfish": ("shellfish",),
    "shell fish": ("shellfish",),
    "prawn": ("shellfish",),
    "prawns": ("shellfish",),
    "shrimp": ("shellfish",),
    "shrimps": ("shellfish",),
    "crab": ("shellfish",),
}


def normalize_diet(value: str) -> Optional[str]:
    return _DIET_ALIASES.get((value or "").strip().lower())


def stricter_diet(a: str, b: Optional[str]) -> str:
    if not b:
        return a
    return max(a, b, key=DIETS.index)


def normalize_allergens(values: Optional[Iterable[str]]) -> list[str]:
    """Maps words like "nuts" or "milk" to dataset tags. Unknown words are kept, lower-cased."""
    out: set[str] = set()
    for value in values or []:
        word = str(value).strip().lower()
        if not word:
            continue
        out.update(ALLERGEN_ALIASES.get(word, (word[:20],)))
    return sorted(out)


@dataclass(frozen=True)
class Constraints:
    diet: str
    allergens: frozenset[str]

    def tighten(
        self, diet: Optional[str] = None, exclude_allergens: Optional[Iterable[str]] = None
    ) -> "Constraints":
        """Extra requirements can only narrow what is allowed, never widen it."""
        return Constraints(
            diet=stricter_diet(self.diet, normalize_diet(diet) if diet else None),
            allergens=self.allergens | frozenset(normalize_allergens(exclude_allergens)),
        )


def constraints_of(person) -> Constraints:
    return Constraints(diet=person.diet, allergens=frozenset(person.allergens or []))


def allowed_veg_types(diet: str) -> tuple[str, ...]:
    if diet in ("veg", "jain"):
        return ("veg",)
    if diet == "eggetarian":
        return ("veg", "egg")
    return ("veg", "egg", "nonveg")


def dish_violations(dish, constraints: Constraints) -> list[str]:
    """Human-readable reasons this dish is not allowed. Empty means safe."""
    reasons: list[str] = []
    allergens = set(dish.allergens or [])
    if dish.veg_type == "egg":
        allergens.add("egg")
    for allergen in sorted(allergens & constraints.allergens):
        reasons.append(f"contains {allergen}")
    if dish.veg_type not in allowed_veg_types(constraints.diet):
        reasons.append(f"{dish.veg_type} dish is not allowed on a {constraints.diet} diet")
    elif constraints.diet == "jain" and not dish.jain_friendly:
        reasons.append("not Jain-friendly")
    return reasons
