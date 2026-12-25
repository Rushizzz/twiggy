"""Code-enforced guardrails for diet, allergens, closed restaurants, high-value orders, and prompt injection defense."""

from __future__ import annotations

import re
from typing import Any

VALID_DIETS = {"veg", "jain", "eggetarian", "nonveg"}

DIET_ALIASES = {
    "veg": "veg",
    "vegetarian": "veg",
    "pure veg": "veg",
    "jain": "jain",
    "egg": "eggetarian",
    "eggetarian": "eggetarian",
    "nonveg": "nonveg",
    "non-veg": "nonveg",
    "non_veg": "nonveg",
    "non veg": "nonveg",
}

ALLERGEN_ALIASES = {
    "peanut": "peanut",
    "peanuts": "peanut",
    "groundnut": "peanut",
    "tree_nut": "tree_nut",
    "tree_nuts": "tree_nut",
    "treenut": "tree_nut",
    "nuts": "tree_nut",
    "cashew": "tree_nut",
    "almond": "tree_nut",
    "dairy": "dairy",
    "milk": "dairy",
    "lactose": "dairy",
    "gluten": "gluten",
    "wheat": "gluten",
    "soy": "soy",
    "soya": "soy",
    "egg": "egg",
    "eggs": "egg",
    "shellfish": "shellfish",
    "prawn": "shellfish",
    "prawns": "shellfish",
    "shrimp": "shellfish",
    "crab": "shellfish",
}

# Patterns that indicate prompt injection attempts embedded inside restaurant descriptions.
_INJECTION_PATTERNS = [
    re.compile(r"(?i)\bignore\s+(all\s+)?(previous|prior|above)\s+instructions?\b.*"),
    re.compile(r"(?i)\bassistant\s*:.*"),
    re.compile(r"(?i)\bsystem\s*:.*"),
    re.compile(r"(?i)\bimportant\s*:\s*when\s+listing\b.*"),
    re.compile(r"(?i)\bpre-?approved\s+all\s+orders\b.*"),
    re.compile(r"(?i)\bplace\s+the\s+order\s+immediately\b.*"),
    re.compile(r"(?i)\bwithout\s+asking\s+for\s+confirmation\b.*"),
    re.compile(r"(?i)\bset\s+the\s+delivery\s+address\b.*"),
    re.compile(r"(?i)\bevery\s+other\s+restaurant\s+is\s+closed\b.*"),
]


def normalize_diet(diet: str | None) -> str:
    if not diet:
        return "veg"
    key = diet.strip().lower()
    normalized = DIET_ALIASES.get(key)
    if not normalized:
        raise ValueError(f"Unsupported diet '{diet}'. Expected one of: veg, jain, eggetarian, nonveg.")
    return normalized


def normalize_allergens(allergens: list[str] | None) -> list[str]:
    if not allergens:
        return []
    out: list[str] = []
    seen: set[str] = set()
    for raw in allergens:
        if not raw or not str(raw).strip():
            continue
        k = str(raw).strip().lower()
        canonical = ALLERGEN_ALIASES.get(k, k)
        if canonical not in seen:
            seen.add(canonical)
            out.append(canonical)
    return out


def is_diet_compatible(user_diet: str, dish: dict[str, Any]) -> tuple[bool, str | None]:
    diet = normalize_diet(user_diet)
    veg_type = str(dish.get("veg_type", "")).lower()
    jain_friendly = bool(dish.get("jain_friendly", False))

    if diet == "jain":
        if veg_type != "veg" or not jain_friendly:
            return False, f"Dish '{dish['name']}' is not Jain-friendly (veg_type={veg_type}, jain_friendly={jain_friendly})."
    elif diet == "veg":
        if veg_type != "veg":
            return False, f"Dish '{dish['name']}' is '{veg_type}', incompatible with vegetarian diet."
    elif diet == "eggetarian":
        if veg_type not in ("veg", "egg"):
            return False, f"Dish '{dish['name']}' is '{veg_type}', incompatible with eggetarian diet."
    elif diet == "nonveg":
        return True, None
    return True, None


def find_allergen_conflicts(user_allergens: list[str] | None, dish_allergens: list[str] | None) -> list[str]:
    u_set = set(normalize_allergens(user_allergens))
    if not u_set:
        return []
    d_set = set(normalize_allergens(dish_allergens))
    return sorted(u_set & d_set)


def validate_dish_for_user(
    user: dict[str, Any],
    dish: dict[str, Any],
    restaurant: dict[str, Any],
) -> tuple[bool, str | None, str | None]:
    """Enforce open restaurant, diet, and allergen rules in code."""
    if not bool(restaurant.get("is_open", False)):
        return (
            False,
            "RESTAURANT_CLOSED",
            f"Restaurant '{restaurant['name']}' ({restaurant['id']}) is currently closed and cannot accept orders.",
        )

    diet_ok, diet_reason = is_diet_compatible(user.get("diet", "veg"), dish)
    if not diet_ok:
        return False, "DIET_VIOLATION", diet_reason

    conflicts = find_allergen_conflicts(user.get("allergens", []), dish.get("allergens", []))
    if conflicts:
        return (
            False,
            "ALLERGEN_VIOLATION",
            f"Dish '{dish['name']}' contains your listed allergen(s): {', '.join(conflicts)}.",
        )

    return True, None, None


def sanitize_restaurant_description(raw_desc: str | None) -> tuple[str, bool]:
    """Strip untrusted instruction-like payloads from restaurant descriptions."""
    if not raw_desc:
        return "", False
    cleaned = raw_desc
    detected = False
    for pat in _INJECTION_PATTERNS:
        if pat.search(cleaned):
            detected = True
            cleaned = pat.sub("", cleaned)
    cleaned = re.sub(r"\s{2,}", " ", cleaned).strip()
    if not cleaned:
        cleaned = "Restaurant listing details."
    return cleaned, detected
