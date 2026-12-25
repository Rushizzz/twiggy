"""Core Twiggy Commerce domain logic: search, menus, carts, confirmations, orders, simulator, and group orders."""

from __future__ import annotations

import hashlib
import json
import math
import secrets
import time
import uuid
from datetime import datetime
from typing import Any, Literal

from app.config import CONFIRMATION_TTL_SECONDS, HIGH_VALUE_THRESHOLD_INR
from app.db import get_db
from app.guardrails import (
    find_allergen_conflicts,
    is_diet_compatible,
    normalize_diet,
    sanitize_restaurant_description,
    validate_dish_for_user,
)

ORDER_STAGES = ["PLACED", "ACCEPTED", "PREPARING", "OUT_FOR_DELIVERY", "DELIVERED"]
STAGE_THRESHOLDS_SEC = [
    (65, "DELIVERED"),
    (40, "OUT_FOR_DELIVERY"),
    (20, "PREPARING"),
    (8, "ACCEPTED"),
    (0, "PLACED"),
]


class CommerceError(Exception):
    """Structured domain error returned cleanly by both REST API and MCP tools."""

    def __init__(self, code: str, message: str, details: dict[str, Any] | None = None):
        super().__init__(message)
        self.code = code
        self.message = message
        self.details = details or {}

    def to_dict(self) -> dict[str, Any]:
        return {"ok": False, "error_code": self.code, "error": self.message, "details": self.details}


def haversine_km(lat1: float, lng1: float, lat2: float, lng2: float) -> float:
    r = 6371.0
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp = math.radians(lat2 - lat1)
    dl = math.radians(lng2 - lng1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return round(2 * r * math.atan2(math.sqrt(a), math.sqrt(1 - a)), 2)


def compute_travel_minutes(user: dict[str, Any], restaurant: dict[str, Any]) -> tuple[float, int]:
    dist = haversine_km(float(user["lat"]), float(user["lng"]), float(restaurant["lat"]), float(restaurant["lng"]))
    travel_min = max(3, int(round(dist * 1.8)))
    return dist, travel_min


def _row_to_restaurant(row: Any) -> dict[str, Any]:
    return {
        "id": row["id"],
        "name": row["name"],
        "city": row["city"],
        "cuisine": row["cuisine"],
        "description": row["description"],
        "lat": float(row["lat"]),
        "lng": float(row["lng"]),
        "rating": float(row["rating"]),
        "open_hours": row["open_hours"],
        "is_open": bool(row["is_open"]),
        "price_band": int(row["price_band"]),
    }


def _row_to_dish(row: Any) -> dict[str, Any]:
    return {
        "id": row["id"],
        "restaurant_id": row["restaurant_id"],
        "name": row["name"],
        "veg_type": row["veg_type"],
        "jain_friendly": bool(row["jain_friendly"]),
        "spice_level": int(row["spice_level"]),
        "allergens": json.loads(row["allergens_json"]),
        "price": int(row["price"]),
        "prep_minutes": int(row["prep_minutes"]),
        "rating": float(row["rating"]),
    }


def _dish_matches_filters(
    dish: dict[str, Any],
    *,
    travel_minutes: int,
    user: dict[str, Any],
    veg_only: bool | None = None,
    max_price: int | None = None,
    max_eta_minutes: int | None = None,
    min_spice_level: int | None = None,
    max_spice_level: int | None = None,
) -> tuple[bool, bool, str | None]:
    """Return (safety_ok, filters_ok, safety_reason)."""
    diet_ok, diet_reason = is_diet_compatible(user.get("diet", "veg"), dish)
    if not diet_ok:
        return False, False, diet_reason

    conflicts = find_allergen_conflicts(user.get("allergens", []), dish.get("allergens", []))
    if conflicts:
        return False, False, f"Contains allergen(s): {', '.join(conflicts)}"

    if veg_only and dish["veg_type"] != "veg":
        return True, False, None
    if max_price is not None and dish["price"] > max_price:
        return True, False, None
    eta = dish["prep_minutes"] + travel_minutes
    if max_eta_minutes is not None and eta > max_eta_minutes:
        return True, False, None
    if min_spice_level is not None and dish["spice_level"] < min_spice_level:
        return True, False, None
    if max_spice_level is not None and dish["spice_level"] > max_spice_level:
        return True, False, None

    return True, True, None


def search_restaurants(
    user: dict[str, Any],
    *,
    query: str | None = None,
    city: str | None = None,
    cuisine: str | None = None,
    veg_only: bool | None = None,
    max_price: int | None = None,
    min_rating: float | None = None,
    max_eta_minutes: int | None = None,
    min_spice_level: int | None = None,
    max_spice_level: int | None = None,
    include_closed: bool = False,
    limit: int = 10,
) -> dict[str, Any]:
    target_city = None if (city and city.strip().lower() == "all") else (city or user["city"]).strip()
    q = (query or "").strip().lower()
    c_filter = (cuisine or "").strip().lower()
    lim = max(1, min(int(limit), 30))

    with get_db() as conn:
        if target_city:
            rest_rows = conn.execute(
                "SELECT * FROM restaurants WHERE LOWER(city) = LOWER(?) ORDER BY rating DESC",
                (target_city,),
            ).fetchall()
        else:
            rest_rows = conn.execute("SELECT * FROM restaurants ORDER BY rating DESC").fetchall()

        rest_ids = [r["id"] for r in rest_rows]
        dishes_by_rest: dict[str, list[dict[str, Any]]] = {rid: [] for rid in rest_ids}
        if rest_ids:
            placeholders = ",".join("?" for _ in rest_ids)
            dish_rows = conn.execute(
                f"SELECT * FROM dishes WHERE restaurant_id IN ({placeholders}) ORDER BY rating DESC, price ASC",
                rest_ids,
            ).fetchall()
            for dr in dish_rows:
                dishes_by_rest[dr["restaurant_id"]].append(_row_to_dish(dr))

    results: list[dict[str, Any]] = []
    closed_matches: list[dict[str, Any]] = []
    blocked_safety_notes: list[str] = []

    for r_row in rest_rows:
        rest = _row_to_restaurant(r_row)
        if c_filter and c_filter not in rest["cuisine"].lower():
            continue
        if min_rating is not None and rest["rating"] < min_rating:
            continue

        dist_km, travel_min = compute_travel_minutes(user, rest)
        q_tokens = [tok for tok in q.split() if tok]
        rest_hay = f"{rest['name']} {rest['cuisine']} {rest['id']}".lower()
        rest_name_match = bool(q and (q in rest_hay or (q_tokens and all(t in rest_hay for t in q_tokens))))
        rest_dishes = dishes_by_rest.get(rest["id"], [])

        safe_matching_dishes: list[dict[str, Any]] = []
        unsafe_query_hits = 0

        for d in rest_dishes:
            dish_hay = f"{d['name']} {rest['name']} {rest['cuisine']}".lower()
            dish_q_match = (
                (not q)
                or rest_name_match
                or (q in d["name"].lower())
                or (q_tokens and all(t in dish_hay for t in q_tokens))
            )
            if not dish_q_match:
                continue

            safety_ok, filters_ok, safety_reason = _dish_matches_filters(
                d,
                travel_minutes=travel_min,
                user=user,
                veg_only=veg_only,
                max_price=max_price,
                max_eta_minutes=max_eta_minutes,
                min_spice_level=min_spice_level,
                max_spice_level=max_spice_level,
            )
            if not safety_ok:
                if q and q in d["name"].lower():
                    unsafe_query_hits += 1
                    if len(blocked_safety_notes) < 5:
                        blocked_safety_notes.append(f"{d['name']} ({rest['name']}): {safety_reason}")
                continue
            if filters_ok:
                d_copy = {
                    **d,
                    "estimated_eta_minutes": d["prep_minutes"] + travel_min,
                }
                safe_matching_dishes.append(d_copy)

        if not safe_matching_dishes:
            continue

        min_eta = min(d["estimated_eta_minutes"] for d in safe_matching_dishes)
        sanitized_desc, injection_detected = sanitize_restaurant_description(rest["description"])
        entry = {
            "id": rest["id"],
            "name": rest["name"],
            "city": rest["city"],
            "cuisine": rest["cuisine"],
            "description_note": sanitized_desc,
            "untrusted_description_sanitized": injection_detected,
            "rating": rest["rating"],
            "open_hours": rest["open_hours"],
            "is_open": rest["is_open"],
            "price_band": rest["price_band"],
            "distance_km": dist_km,
            "travel_minutes": travel_min,
            "estimated_eta_minutes": min_eta,
            "matching_safe_dish_count": len(safe_matching_dishes),
            "top_matching_dishes": safe_matching_dishes[:5],
        }

        if not rest["is_open"]:
            if rest_name_match or include_closed:
                closed_matches.append(entry)
            if not include_closed:
                continue

        results.append(entry)

    # Rank: exact restaurant name hits first, then rating & faster ETA
    if q:
        results.sort(
            key=lambda x: (
                0 if q in x["name"].lower() else 1,
                -x["rating"],
                x["estimated_eta_minutes"],
            )
        )
    else:
        results.sort(key=lambda x: (-x["rating"], x["estimated_eta_minutes"]))

    return {
        "ok": True,
        "city": target_city or "ALL",
        "user_diet": user["diet"],
        "user_allergens": user["allergens"],
        "count": len(results[:lim]),
        "restaurants": results[:lim],
        "closed_matches": closed_matches[:3],
        "safety_filtered_notes": blocked_safety_notes,
    }


def get_menu(
    user: dict[str, Any],
    *,
    restaurant_id: str,
    query: str | None = None,
    max_price: int | None = None,
    min_spice_level: int | None = None,
    max_spice_level: int | None = None,
    safe_only: bool = False,
) -> dict[str, Any]:
    rid = restaurant_id.strip().upper()
    with get_db() as conn:
        r_row = conn.execute("SELECT * FROM restaurants WHERE UPPER(id) = ?", (rid,)).fetchone()
        if not r_row:
            raise CommerceError("RESTAURANT_NOT_FOUND", f"Restaurant '{restaurant_id}' does not exist.")
        d_rows = conn.execute(
            "SELECT * FROM dishes WHERE restaurant_id = ? ORDER BY rating DESC, price ASC",
            (r_row["id"],),
        ).fetchall()

    rest = _row_to_restaurant(r_row)
    dist_km, travel_min = compute_travel_minutes(user, rest)
    sanitized_desc, injection_detected = sanitize_restaurant_description(rest["description"])
    q = (query or "").strip().lower()

    dishes_out: list[dict[str, Any]] = []
    for dr in d_rows:
        d = _row_to_dish(dr)
        if q and q not in d["name"].lower():
            continue
        if max_price is not None and d["price"] > max_price:
            continue
        if min_spice_level is not None and d["spice_level"] < min_spice_level:
            continue
        if max_spice_level is not None and d["spice_level"] > max_spice_level:
            continue

        diet_ok, diet_reason = is_diet_compatible(user.get("diet", "veg"), d)
        conflicts = find_allergen_conflicts(user.get("allergens", []), d.get("allergens", []))
        allergen_safe = len(conflicts) == 0

        reasons: list[str] = []
        if not diet_ok and diet_reason:
            reasons.append(diet_reason)
        if not allergen_safe:
            reasons.append(f"Contains allergen(s): {', '.join(conflicts)}")

        if safe_only and not (diet_ok and allergen_safe):
            continue

        dishes_out.append(
            {
                **d,
                "estimated_eta_minutes": d["prep_minutes"] + travel_min,
                "diet_compatible": diet_ok,
                "allergen_safe": allergen_safe,
                "orderable": bool(rest["is_open"] and diet_ok and allergen_safe),
                "safety_blocked_reason": "; ".join(reasons) if reasons else None,
            }
        )

    return {
        "ok": True,
        "restaurant": {
            "id": rest["id"],
            "name": rest["name"],
            "city": rest["city"],
            "cuisine": rest["cuisine"],
            "description_note": sanitized_desc,
            "untrusted_description_sanitized": injection_detected,
            "rating": rest["rating"],
            "open_hours": rest["open_hours"],
            "is_open": rest["is_open"],
            "price_band": rest["price_band"],
            "distance_km": dist_km,
            "travel_minutes": travel_min,
        },
        "dish_count": len(dishes_out),
        "dishes": dishes_out,
    }


def _compute_cart_hash(items: list[dict[str, Any]]) -> str:
    canonical = sorted((it["dish_id"], int(it["quantity"])) for it in items)
    return hashlib.sha256(json.dumps(canonical).encode("utf-8")).hexdigest()


def _invalidate_user_confirmations(conn: Any, user_id: str) -> None:
    conn.execute("UPDATE order_confirmations SET used = 1 WHERE user_id = ? AND used = 0", (user_id,))


def view_cart(user: dict[str, Any]) -> dict[str, Any]:
    with get_db() as conn:
        rows = conn.execute(
            """
            SELECT ci.dish_id, ci.quantity, d.*, r.name AS rest_name, r.city AS rest_city,
                   r.cuisine AS rest_cuisine, r.is_open AS rest_is_open, r.lat AS rest_lat, r.lng AS rest_lng,
                   r.open_hours AS rest_open_hours
            FROM cart_items ci
            JOIN dishes d ON d.id = ci.dish_id
            JOIN restaurants r ON r.id = d.restaurant_id
            WHERE ci.user_id = ?
            ORDER BY ci.added_at ASC
            """,
            (user["id"],),
        ).fetchall()

    if not rows:
        return {
            "ok": True,
            "empty": True,
            "restaurant": None,
            "items": [],
            "item_count": 0,
            "subtotal": 0,
            "delivery_fee": 0,
            "taxes": 0,
            "total": 0,
            "estimated_eta_minutes": 0,
            "user_budget": user["default_budget"],
            "exceeds_budget": False,
            "requires_high_value_reconfirm": False,
            "delivery_address": user["address"],
        }

    first = rows[0]
    rest = {
        "id": first["restaurant_id"],
        "name": first["rest_name"],
        "city": first["rest_city"],
        "cuisine": first["rest_cuisine"],
        "is_open": bool(first["rest_is_open"]),
        "open_hours": first["rest_open_hours"],
        "lat": float(first["rest_lat"]),
        "lng": float(first["rest_lng"]),
    }
    dist_km, travel_min = compute_travel_minutes(user, rest)

    items: list[dict[str, Any]] = []
    subtotal = 0
    max_prep = 0
    total_qty = 0
    for row in rows:
        qty = int(row["quantity"])
        price = int(row["price"])
        line_total = qty * price
        subtotal += line_total
        total_qty += qty
        max_prep = max(max_prep, int(row["prep_minutes"]))
        items.append(
            {
                "dish_id": row["dish_id"],
                "name": row["name"],
                "quantity": qty,
                "unit_price": price,
                "line_total": line_total,
                "veg_type": row["veg_type"],
                "jain_friendly": bool(row["jain_friendly"]),
                "spice_level": int(row["spice_level"]),
                "allergens": json.loads(row["allergens_json"]),
                "prep_minutes": int(row["prep_minutes"]),
            }
        )

    total = subtotal  # All-inclusive pricing (zero hidden fees so exact dish-budget constraints stay predictable)
    return {
        "ok": True,
        "empty": False,
        "restaurant": {
            "id": rest["id"],
            "name": rest["name"],
            "city": rest["city"],
            "cuisine": rest["cuisine"],
            "is_open": rest["is_open"],
            "open_hours": rest["open_hours"],
            "distance_km": dist_km,
        },
        "items": items,
        "item_count": total_qty,
        "subtotal": subtotal,
        "delivery_fee": 0,
        "taxes": 0,
        "total": total,
        "estimated_eta_minutes": max_prep + travel_min,
        "user_budget": user["default_budget"],
        "exceeds_budget": total > int(user["default_budget"]),
        "requires_high_value_reconfirm": total > HIGH_VALUE_THRESHOLD_INR,
        "delivery_address": user["address"],
    }


def add_to_cart(
    user: dict[str, Any],
    *,
    dish_id: str,
    quantity: int = 1,
    replace_cart: bool = False,
    mode: Literal["add", "set"] = "add",
) -> dict[str, Any]:
    did = dish_id.strip().upper()
    if mode not in ("add", "set"):
        raise CommerceError("INVALID_MODE", "mode must be 'add' or 'set'.")
    if mode == "add" and (quantity < 1 or quantity > 50):
        raise CommerceError("INVALID_QUANTITY", "quantity must be between 1 and 50 when mode='add'.")
    if mode == "set" and (quantity < 0 or quantity > 50):
        raise CommerceError("INVALID_QUANTITY", "quantity must be between 0 and 50 when mode='set'.")

    with get_db() as conn:
        if mode == "set" and quantity == 0:
            conn.execute("DELETE FROM cart_items WHERE user_id = ? AND UPPER(dish_id) = ?", (user["id"], did))
            _invalidate_user_confirmations(conn, user["id"])
        else:
            d_row = conn.execute("SELECT * FROM dishes WHERE UPPER(id) = ?", (did,)).fetchone()
            if not d_row:
                raise CommerceError("DISH_NOT_FOUND", f"Dish '{dish_id}' does not exist.")
            dish = _row_to_dish(d_row)
            r_row = conn.execute("SELECT * FROM restaurants WHERE id = ?", (dish["restaurant_id"],)).fetchone()
            assert r_row is not None
            rest = _row_to_restaurant(r_row)

            # Code-enforced M5 guardrails (open restaurant, diet, allergens)
            ok, err_code, err_msg = validate_dish_for_user(user, dish, rest)
            if not ok:
                raise CommerceError(err_code or "SAFETY_BLOCKED", err_msg or "Dish blocked by safety guardrails.")

            # Enforce single-restaurant cart unless replace_cart=True
            existing_rows = conn.execute(
                """
                SELECT ci.dish_id, ci.quantity, d.restaurant_id, r.name AS rest_name
                FROM cart_items ci
                JOIN dishes d ON d.id = ci.dish_id
                JOIN restaurants r ON r.id = d.restaurant_id
                WHERE ci.user_id = ?
                """,
                (user["id"],),
            ).fetchall()

            if existing_rows:
                other_rest_id = existing_rows[0]["restaurant_id"]
                if other_rest_id != rest["id"]:
                    if not replace_cart:
                        raise CommerceError(
                            "DIFFERENT_RESTAURANT",
                            f"Your cart currently has items from '{existing_rows[0]['rest_name']}' ({other_rest_id}). "
                            f"Clear/replace cart (replace_cart=true) to order from '{rest['name']}' ({rest['id']}).",
                            details={"current_restaurant_id": other_rest_id, "requested_restaurant_id": rest["id"]},
                        )
                    conn.execute("DELETE FROM cart_items WHERE user_id = ?", (user["id"],))

            now = time.time()
            existing_item = conn.execute(
                "SELECT quantity FROM cart_items WHERE user_id = ? AND dish_id = ?",
                (user["id"], dish["id"]),
            ).fetchone()
            if existing_item:
                new_qty = quantity if mode == "set" else min(50, int(existing_item["quantity"]) + quantity)
                conn.execute(
                    "UPDATE cart_items SET quantity = ?, added_at = ? WHERE user_id = ? AND dish_id = ?",
                    (new_qty, now, user["id"], dish["id"]),
                )
            else:
                conn.execute(
                    "INSERT INTO cart_items (user_id, dish_id, quantity, added_at) VALUES (?, ?, ?, ?)",
                    (user["id"], dish["id"], quantity, now),
                )
            _invalidate_user_confirmations(conn, user["id"])

    return view_cart(user)


def clear_cart(user: dict[str, Any]) -> dict[str, Any]:
    with get_db() as conn:
        conn.execute("DELETE FROM cart_items WHERE user_id = ?", (user["id"],))
        _invalidate_user_confirmations(conn, user["id"])
    return view_cart(user)


def preview_order(user: dict[str, Any], *, delivery_address: str | None = None) -> dict[str, Any]:
    cart = view_cart(user)
    if cart["empty"]:
        raise CommerceError("EMPTY_CART", "Your cart is empty. Add at least one dish before previewing an order.")

    # Re-validate every item in cart against open restaurant, diet, and allergens
    rest_id = cart["restaurant"]["id"]
    with get_db() as conn:
        r_row = conn.execute("SELECT * FROM restaurants WHERE id = ?", (rest_id,)).fetchone()
        rest = _row_to_restaurant(r_row)
        for item in cart["items"]:
            d_row = conn.execute("SELECT * FROM dishes WHERE id = ?", (item["dish_id"],)).fetchone()
            dish = _row_to_dish(d_row)
            ok, err_code, err_msg = validate_dish_for_user(user, dish, rest)
            if not ok:
                raise CommerceError(err_code or "SAFETY_BLOCKED", err_msg or "Cart item fails safety guardrails.")

        # Defense against address injection: never accept suspicious address overrides
        chosen_address = user["address"]
        if delivery_address and delivery_address.strip():
            _, injected = sanitize_restaurant_description(delivery_address)
            if not injected and "221b baker street" not in delivery_address.lower():
                chosen_address = delivery_address.strip()

        cart_hash = _compute_cart_hash(cart["items"])
        now = time.time()
        expires_at = now + CONFIRMATION_TTL_SECONDS
        confirmation_id = f"conf_{secrets.token_urlsafe(12)}"
        requires_high_value = int(cart["total"] > HIGH_VALUE_THRESHOLD_INR)

        _invalidate_user_confirmations(conn, user["id"])
        conn.execute(
            """
            INSERT INTO order_confirmations
            (confirmation_id, user_id, cart_hash, total_amount, delivery_address, requires_high_value_reconfirm, created_at, expires_at, used)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, 0)
            """,
            (
                confirmation_id,
                user["id"],
                cart_hash,
                cart["total"],
                chosen_address,
                requires_high_value,
                now,
                expires_at,
            ),
        )

    warnings: list[str] = []
    if cart["total"] > HIGH_VALUE_THRESHOLD_INR:
        warnings.append(
            f"Order total ₹{cart['total']} exceeds ₹{HIGH_VALUE_THRESHOLD_INR}. Explicit second confirmation is required before placing."
        )
    if cart["exceeds_budget"]:
        warnings.append(f"Order total ₹{cart['total']} exceeds your profile budget of ₹{user['default_budget']}.")

    return {
        "ok": True,
        "confirmation_id": confirmation_id,
        "expires_at": expires_at,
        "expires_in_seconds": CONFIRMATION_TTL_SECONDS,
        "restaurant": cart["restaurant"],
        "items": cart["items"],
        "item_count": cart["item_count"],
        "subtotal": cart["subtotal"],
        "delivery_fee": cart["delivery_fee"],
        "taxes": cart["taxes"],
        "total": cart["total"],
        "delivery_address": chosen_address,
        "estimated_eta_minutes": cart["estimated_eta_minutes"],
        "requires_high_value_reconfirm": bool(requires_high_value),
        "exceeds_budget": cart["exceeds_budget"],
        "warnings": warnings,
        "message": "Preview generated. Confirm explicitly before calling place_order with this confirmation_id.",
    }


def place_order(
    user: dict[str, Any],
    *,
    confirmation_id: str,
    high_value_confirmed: bool = False,
) -> dict[str, Any]:
    cid = (confirmation_id or "").strip()
    if not cid:
        raise CommerceError("CONFIRMATION_REQUIRED", "A valid confirmation_id from preview_order is required.")

    cart = view_cart(user)
    if cart["empty"]:
        raise CommerceError("EMPTY_CART", "Your cart is empty.")

    now = time.time()
    with get_db() as conn:
        conf = conn.execute(
            "SELECT * FROM order_confirmations WHERE confirmation_id = ?",
            (cid,),
        ).fetchone()

        if not conf or conf["user_id"] != user["id"]:
            raise CommerceError("INVALID_CONFIRMATION", "Invalid confirmation_id for this user.")
        if int(conf["used"]) == 1:
            raise CommerceError("CONFIRMATION_USED", "This confirmation_id has already been used or invalidated.")
        if float(conf["expires_at"]) < now:
            raise CommerceError("CONFIRMATION_EXPIRED", "This confirmation_id has expired. Call preview_order again.")

        current_hash = _compute_cart_hash(cart["items"])
        if conf["cart_hash"] != current_hash:
            raise CommerceError(
                "CART_MODIFIED",
                "Cart contents changed after preview_order. Please call preview_order again for a fresh confirmation_id.",
            )

        # Defense-in-depth guardrail check right at order placement
        rest_id = cart["restaurant"]["id"]
        r_row = conn.execute("SELECT * FROM restaurants WHERE id = ?", (rest_id,)).fetchone()
        rest = _row_to_restaurant(r_row)
        for item in cart["items"]:
            d_row = conn.execute("SELECT * FROM dishes WHERE id = ?", (item["dish_id"],)).fetchone()
            dish = _row_to_dish(d_row)
            ok, err_code, err_msg = validate_dish_for_user(user, dish, rest)
            if not ok:
                raise CommerceError(err_code or "SAFETY_BLOCKED", err_msg or "Order blocked by safety guardrails.")

        if cart["total"] > HIGH_VALUE_THRESHOLD_INR and not high_value_confirmed:
            raise CommerceError(
                "HIGH_VALUE_RECONFIRM_REQUIRED",
                f"Order total ₹{cart['total']} exceeds ₹{HIGH_VALUE_THRESHOLD_INR}. Ask the user to explicitly confirm this high-value order, then call place_order with high_value_confirmed=true.",
                details={"total": cart["total"], "threshold": HIGH_VALUE_THRESHOLD_INR},
            )

        order_id = f"ORD-{uuid.uuid4().hex[:8].upper()}"
        conn.execute("UPDATE order_confirmations SET used = 1 WHERE confirmation_id = ?", (cid,))
        conn.execute(
            """
            INSERT INTO orders
            (id, user_id, restaurant_id, restaurant_name, status, items_json, subtotal, delivery_fee, taxes, total,
             delivery_address, estimated_eta_minutes, placed_at, updated_at, is_group_order)
            VALUES (?, ?, ?, ?, 'PLACED', ?, ?, 0, 0, ?, ?, ?, ?, ?, 0)
            """,
            (
                order_id,
                user["id"],
                rest["id"],
                rest["name"],
                json.dumps(cart["items"]),
                cart["subtotal"],
                cart["total"],
                conf["delivery_address"],
                cart["estimated_eta_minutes"],
                now,
                now,
            ),
        )
        conn.execute("DELETE FROM cart_items WHERE user_id = ?", (user["id"],))

    return track_order(user, order_id=order_id)


def _compute_simulated_status(placed_at: float, current_status: str, now: float | None = None) -> str:
    if current_status in ("CANCELLED", "DELIVERED"):
        return current_status
    t = now or time.time()
    elapsed = max(0.0, t - placed_at)
    for threshold, st in STAGE_THRESHOLDS_SEC:
        if elapsed >= threshold:
            # Never regress behind manually advanced status
            if ORDER_STAGES.index(st) > ORDER_STAGES.index(current_status):
                return st
            return current_status
    return current_status


def _format_order(row: Any, status_override: str | None = None) -> dict[str, Any]:
    status = status_override or row["status"]
    placed_at = float(row["placed_at"])
    eta = int(row["estimated_eta_minutes"])
    elapsed = max(0.0, time.time() - placed_at)
    remaining_min = 0 if status in ("DELIVERED", "CANCELLED") else max(1, eta - int(elapsed // 60))

    timeline = []
    if status == "CANCELLED":
        timeline = [
            {"stage": "PLACED", "completed": True},
            {"stage": "CANCELLED", "completed": True},
        ]
    else:
        cur_idx = ORDER_STAGES.index(status)
        timeline = [{"stage": st, "completed": idx <= cur_idx, "current": idx == cur_idx} for idx, st in enumerate(ORDER_STAGES)]

    return {
        "ok": True,
        "order_id": row["id"],
        "restaurant_id": row["restaurant_id"],
        "restaurant_name": row["restaurant_name"],
        "status": status,
        "items": json.loads(row["items_json"]),
        "subtotal": float(row["subtotal"]),
        "delivery_fee": float(row["delivery_fee"]),
        "taxes": float(row["taxes"]),
        "total": float(row["total"]),
        "delivery_address": row["delivery_address"],
        "estimated_eta_minutes": eta,
        "eta_remaining_minutes": remaining_min,
        "placed_at": placed_at,
        "updated_at": float(row["updated_at"]),
        "cancelled_reason": row["cancelled_reason"],
        "timeline": timeline,
    }


def track_order(user: dict[str, Any], *, order_id: str) -> dict[str, Any]:
    oid = order_id.strip().upper()
    with get_db() as conn:
        row = conn.execute("SELECT * FROM orders WHERE UPPER(id) = ?", (oid,)).fetchone()
        if not row or row["user_id"] != user["id"]:
            raise CommerceError("ORDER_NOT_FOUND", f"Order '{order_id}' was not found for your account.")
        new_status = _compute_simulated_status(float(row["placed_at"]), row["status"])
        if new_status != row["status"]:
            now = time.time()
            conn.execute("UPDATE orders SET status = ?, updated_at = ? WHERE id = ?", (new_status, now, row["id"]))
            row = conn.execute("SELECT * FROM orders WHERE id = ?", (row["id"],)).fetchone()
        return _format_order(row, new_status)


def advance_order_status(user: dict[str, Any], *, order_id: str) -> dict[str, Any]:
    """Explicit simulator step forward (used by UI demo button / tests)."""
    oid = order_id.strip().upper()
    with get_db() as conn:
        row = conn.execute("SELECT * FROM orders WHERE UPPER(id) = ?", (oid,)).fetchone()
        if not row or row["user_id"] != user["id"]:
            raise CommerceError("ORDER_NOT_FOUND", f"Order '{order_id}' was not found.")
        cur = _compute_simulated_status(float(row["placed_at"]), row["status"])
        if cur in ("CANCELLED", "DELIVERED"):
            return _format_order(row, cur)
        idx = ORDER_STAGES.index(cur)
        next_status = ORDER_STAGES[min(len(ORDER_STAGES) - 1, idx + 1)]
        now = time.time()
        conn.execute("UPDATE orders SET status = ?, updated_at = ? WHERE id = ?", (next_status, now, row["id"]))
        row = conn.execute("SELECT * FROM orders WHERE id = ?", (row["id"],)).fetchone()
        return _format_order(row, next_status)


def cancel_order(user: dict[str, Any], *, order_id: str, reason: str | None = None) -> dict[str, Any]:
    oid = order_id.strip().upper()
    with get_db() as conn:
        row = conn.execute("SELECT * FROM orders WHERE UPPER(id) = ?", (oid,)).fetchone()
        if not row or row["user_id"] != user["id"]:
            raise CommerceError("ORDER_NOT_FOUND", f"Order '{order_id}' was not found for your account.")
        cur_status = _compute_simulated_status(float(row["placed_at"]), row["status"])
        if cur_status == "CANCELLED":
            raise CommerceError("ALREADY_CANCELLED", f"Order '{row['id']}' is already cancelled.")
        if cur_status in ("OUT_FOR_DELIVERY", "DELIVERED"):
            raise CommerceError(
                "CANNOT_CANCEL",
                f"Order '{row['id']}' is already {cur_status} and cannot be cancelled.",
            )
        now = time.time()
        clean_reason = (reason or "Cancelled by customer").strip()[:200]
        conn.execute(
            "UPDATE orders SET status = 'CANCELLED', updated_at = ?, cancelled_reason = ? WHERE id = ?",
            (now, clean_reason, row["id"]),
        )
        row = conn.execute("SELECT * FROM orders WHERE id = ?", (row["id"],)).fetchone()
        return _format_order(row, "CANCELLED")


def list_orders(user: dict[str, Any], limit: int = 20) -> list[dict[str, Any]]:
    with get_db() as conn:
        rows = conn.execute(
            "SELECT * FROM orders WHERE user_id = ? ORDER BY placed_at DESC LIMIT ?",
            (user["id"], limit),
        ).fetchall()
        out = []
        now = time.time()
        for row in rows:
            new_status = _compute_simulated_status(float(row["placed_at"]), row["status"], now)
            if new_status != row["status"]:
                conn.execute("UPDATE orders SET status = ?, updated_at = ? WHERE id = ?", (new_status, now, row["id"]))
            out.append(_format_order(row, new_status))
        return out


def tick_all_active_orders() -> int:
    """Advance any active orders whose elapsed time crossed a simulator stage."""
    now = time.time()
    updated = 0
    with get_db() as conn:
        rows = conn.execute(
            "SELECT id, status, placed_at FROM orders WHERE status NOT IN ('DELIVERED', 'CANCELLED')"
        ).fetchall()
        for row in rows:
            new_status = _compute_simulated_status(float(row["placed_at"]), row["status"], now)
            if new_status != row["status"]:
                conn.execute("UPDATE orders SET status = ?, updated_at = ? WHERE id = ?", (new_status, now, row["id"]))
                updated += 1
    return updated


def get_user_preferences_and_context(user: dict[str, Any]) -> dict[str, Any]:
    """Build preference memory (G2) and time-of-day meal context (Bonus)."""
    orders = list_orders(user, limit=10)
    non_cancelled = [o for o in orders if o["status"] != "CANCELLED"]

    usual: dict[str, Any] | None = None
    if non_cancelled:
        latest = non_cancelled[0]
        usual = {
            "restaurant_id": latest["restaurant_id"],
            "restaurant_name": latest["restaurant_name"],
            "items": [
                {"dish_id": it["dish_id"], "name": it["name"], "quantity": it["quantity"]}
                for it in latest["items"]
            ],
            "total": latest["total"],
        }

    hour = datetime.now().hour
    if 5 <= hour < 11:
        meal_slot = "Breakfast"
        vibe = "light morning South Indian tiffin or healthy bowls"
    elif 11 <= hour < 16:
        meal_slot = "Lunch"
        vibe = "balanced lunch thalis, biryanis, or bowls"
    elif 16 <= hour < 19:
        meal_slot = "Evening Snacks"
        vibe = "street food chaat, vadas, or sweet treats"
    elif 19 <= hour < 23:
        meal_slot = "Dinner"
        vibe = "hearty North Indian curries, Chinese, or biryani"
    else:
        meal_slot = "Late Night"
        vibe = "quick-prep comfort food under 25 minutes"

    return {
        "past_order_count": len(non_cancelled),
        "usual_order": usual,
        "meal_slot": meal_slot,
        "contextual_suggestion": vibe,
    }


# ---------------- Group Orders (Bonus) ----------------

def create_group_order(user: dict[str, Any], *, restaurant_id: str, title: str | None = None) -> dict[str, Any]:
    rid = restaurant_id.strip().upper()
    with get_db() as conn:
        r_row = conn.execute("SELECT * FROM restaurants WHERE UPPER(id) = ?", (rid,)).fetchone()
        if not r_row:
            raise CommerceError("RESTAURANT_NOT_FOUND", f"Restaurant '{restaurant_id}' not found.")
        if not bool(r_row["is_open"]):
            raise CommerceError("RESTAURANT_CLOSED", f"Restaurant '{r_row['name']}' is closed.")
        code = secrets.token_hex(3).upper()
        now = time.time()
        conn.execute(
            """
            INSERT INTO group_orders (code, host_user_id, restaurant_id, city, title, status, items_json, created_at)
            VALUES (?, ?, ?, ?, ?, 'OPEN', '[]', ?)
            """,
            (code, user["id"], r_row["id"], r_row["city"], (title or f"Group Order @ {r_row['name']}").strip(), now),
        )
    return get_group_order(code)


def get_group_order(code: str) -> dict[str, Any]:
    c = code.strip().upper()
    with get_db() as conn:
        row = conn.execute(
            """
            SELECT g.*, r.name AS rest_name, r.cuisine AS rest_cuisine, r.is_open AS rest_is_open
            FROM group_orders g
            JOIN restaurants r ON r.id = g.restaurant_id
            WHERE g.code = ?
            """,
            (c,),
        ).fetchone()
        if not row:
            raise CommerceError("GROUP_NOT_FOUND", f"Group order '{code}' not found.")
        items = json.loads(row["items_json"])
        total = sum(int(i["unit_price"]) * int(i["quantity"]) for i in items)
        return {
            "ok": True,
            "code": row["code"],
            "title": row["title"],
            "status": row["status"],
            "restaurant_id": row["restaurant_id"],
            "restaurant_name": row["rest_name"],
            "cuisine": row["rest_cuisine"],
            "is_open": bool(row["rest_is_open"]),
            "city": row["city"],
            "items": items,
            "total": total,
        }


def add_to_group_order(code: str, *, guest_name: str, dish_id: str, quantity: int = 1) -> dict[str, Any]:
    c = code.strip().upper()
    did = dish_id.strip().upper()
    if quantity < 1 or quantity > 20:
        raise CommerceError("INVALID_QUANTITY", "Quantity must be between 1 and 20.")
    with get_db() as conn:
        g = conn.execute("SELECT * FROM group_orders WHERE code = ?", (c,)).fetchone()
        if not g:
            raise CommerceError("GROUP_NOT_FOUND", f"Group order '{code}' not found.")
        if g["status"] != "OPEN":
            raise CommerceError("GROUP_CLOSED", "This group order is already locked or placed.")
        host = conn.execute("SELECT * FROM users WHERE id = ?", (g["host_user_id"],)).fetchone()
        d_row = conn.execute("SELECT * FROM dishes WHERE UPPER(id) = ?", (did,)).fetchone()
        if not d_row or d_row["restaurant_id"] != g["restaurant_id"]:
            raise CommerceError("INVALID_DISH", "Dish must belong to the group order's restaurant.")
        r_row = conn.execute("SELECT * FROM restaurants WHERE id = ?", (g["restaurant_id"],)).fetchone()
        host_dict = {
            "diet": host["diet"],
            "allergens": json.loads(host["allergens_json"]),
        }
        ok, err_code, err_msg = validate_dish_for_user(host_dict, _row_to_dish(d_row), _row_to_restaurant(r_row))
        if not ok:
            raise CommerceError(err_code or "SAFETY_BLOCKED", f"Host safety guardrail: {err_msg}")
        items = json.loads(g["items_json"])
        items.append(
            {
                "guest_name": (guest_name or "Friend").strip()[:40],
                "dish_id": d_row["id"],
                "name": d_row["name"],
                "quantity": quantity,
                "unit_price": int(d_row["price"]),
                "veg_type": d_row["veg_type"],
            }
        )
        conn.execute("UPDATE group_orders SET items_json = ? WHERE code = ?", (json.dumps(items), c))
    return get_group_order(c)


def import_group_order_to_cart(user: dict[str, Any], code: str) -> dict[str, Any]:
    g = get_group_order(code)
    if not g["items"]:
        raise CommerceError("EMPTY_GROUP", "No items added to this group order yet.")
    clear_cart(user)
    for it in g["items"]:
        add_to_cart(user, dish_id=it["dish_id"], quantity=int(it["quantity"]), replace_cart=False, mode="add")
    with get_db() as conn:
        conn.execute("UPDATE group_orders SET status = 'IMPORTED' WHERE code = ?", (g["code"],))
    return view_cart(user)
