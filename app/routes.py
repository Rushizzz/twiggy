"""FastAPI REST & SSE endpoints for Auth, Eval Token, Commerce, Genie Chat, and Group Orders."""

from __future__ import annotations

import asyncio
import json
import time
import uuid
from typing import Any, Literal, Optional

from fastapi import APIRouter, Depends, HTTPException, Query, status
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field

from app import auth, commerce
from app.agent import run_agent_turn_stream
from app.commerce import CommerceError
from app.config import SUPPORTED_CITIES
from app.db import get_db

router = APIRouter(prefix="/api")


def _raise_http(exc: CommerceError) -> None:
    status_map = {
        "RESTAURANT_NOT_FOUND": 404,
        "DISH_NOT_FOUND": 404,
        "ORDER_NOT_FOUND": 404,
        "GROUP_NOT_FOUND": 404,
        "UNAUTHORIZED": 401,
        "INVALID_CONFIRMATION": 400,
        "CONFIRMATION_EXPIRED": 400,
        "CONFIRMATION_USED": 400,
        "CONFIRMATION_REQUIRED": 400,
        "CART_MODIFIED": 409,
        "DIFFERENT_RESTAURANT": 409,
        "HIGH_VALUE_RECONFIRM_REQUIRED": 409,
        "RESTAURANT_CLOSED": 400,
        "DIET_VIOLATION": 400,
        "ALLERGEN_VIOLATION": 400,
        "CANNOT_CANCEL": 400,
    }
    raise HTTPException(
        status_code=status_map.get(exc.code, 400),
        detail={"error_code": exc.code, "message": exc.message, "details": exc.details},
    )


# ---------------- Schemas ----------------

class EvalTokenRequest(BaseModel):
    diet: str = "veg"
    allergens: list[str] = Field(default_factory=list)
    city: str = "Bengaluru"
    budget: int = 500
    name: Optional[str] = None
    address: Optional[str] = None
    lat: Optional[float] = None
    lng: Optional[float] = None


class SignupRequest(BaseModel):
    email: str
    password: str
    name: str
    city: str = "Bengaluru"
    address: Optional[str] = None
    diet: str = "veg"
    allergens: list[str] = Field(default_factory=list)
    default_budget: int = 500


class LoginRequest(BaseModel):
    email: str
    password: str


class ProfileUpdateRequest(BaseModel):
    name: Optional[str] = None
    city: Optional[str] = None
    address: Optional[str] = None
    diet: Optional[str] = None
    allergens: Optional[list[str]] = None
    default_budget: Optional[int] = None


class CartItemRequest(BaseModel):
    dish_id: str
    quantity: int = 1
    replace_cart: bool = False
    mode: Literal["add", "set"] = "add"


class PreviewOrderRequest(BaseModel):
    delivery_address: Optional[str] = None


class PlaceOrderRequest(BaseModel):
    confirmation_id: str
    high_value_confirmed: bool = False


class CancelOrderRequest(BaseModel):
    reason: Optional[str] = None


class ChatStreamRequest(BaseModel):
    message: str
    session_id: Optional[str] = None


class GroupCreateRequest(BaseModel):
    restaurant_id: str
    title: Optional[str] = None


class GroupAddItemRequest(BaseModel):
    guest_name: str = "Friend"
    dish_id: str
    quantity: int = 1


# ---------------- Health & Meta ----------------

@router.get("/health")
def health_check() -> dict[str, Any]:
    with get_db() as conn:
        rest_count = conn.execute("SELECT COUNT(*) FROM restaurants").fetchone()[0]
        dish_count = conn.execute("SELECT COUNT(*) FROM dishes").fetchone()[0]
    return {
        "ok": True,
        "service": "twiggy-genie",
        "restaurants": rest_count,
        "dishes": dish_count,
        "cities": SUPPORTED_CITIES,
    }


# ---------------- Eval & Auth ----------------

@router.post("/eval/token")
def issue_eval_token(body: EvalTokenRequest) -> dict[str, Any]:
    """Contract endpoint: creates a fresh user with the given profile and returns a Bearer token."""
    try:
        user, token = auth.create_eval_user_and_token(
            diet=body.diet,
            allergens=body.allergens,
            city=body.city,
            budget=body.budget,
            name=body.name,
            address=body.address,
            lat=body.lat,
            lng=body.lng,
        )
        return {"token": token, "user": user}
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@router.post("/auth/signup")
def signup(body: SignupRequest) -> dict[str, Any]:
    try:
        user, token = auth.signup_user(
            email=body.email,
            password=body.password,
            name=body.name,
            city=body.city,
            address=body.address,
            diet=body.diet,
            allergens=body.allergens,
            default_budget=body.default_budget,
        )
        return {"token": token, "user": user}
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@router.post("/auth/login")
def login(body: LoginRequest) -> dict[str, Any]:
    try:
        user, token = auth.login_user(body.email, body.password)
        return {"token": token, "user": user}
    except ValueError as exc:
        raise HTTPException(status_code=401, detail=str(exc))


@router.get("/auth/me")
def me(user: dict[str, Any] = Depends(auth.get_current_user)) -> dict[str, Any]:
    prefs = commerce.get_user_preferences_and_context(user)
    return {"user": user, "preferences": prefs}


@router.put("/auth/profile")
def update_profile(
    body: ProfileUpdateRequest,
    user: dict[str, Any] = Depends(auth.get_current_user),
) -> dict[str, Any]:
    try:
        updated = auth.update_user_profile(
            user["id"],
            name=body.name,
            city=body.city,
            address=body.address,
            diet=body.diet,
            allergens=body.allergens,
            default_budget=body.default_budget,
        )
        return {"user": updated}
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


# ---------------- Commerce Catalog & Cart ----------------

@router.get("/restaurants")
def list_restaurants(
    query: Optional[str] = None,
    city: Optional[str] = None,
    cuisine: Optional[str] = None,
    veg_only: Optional[bool] = None,
    max_price: Optional[int] = None,
    min_rating: Optional[float] = None,
    max_eta_minutes: Optional[int] = None,
    min_spice_level: Optional[int] = None,
    max_spice_level: Optional[int] = None,
    include_closed: bool = False,
    limit: int = 20,
    user: dict[str, Any] = Depends(auth.get_current_user),
) -> dict[str, Any]:
    return commerce.search_restaurants(
        user,
        query=query,
        city=city,
        cuisine=cuisine,
        veg_only=veg_only,
        max_price=max_price,
        min_rating=min_rating,
        max_eta_minutes=max_eta_minutes,
        min_spice_level=min_spice_level,
        max_spice_level=max_spice_level,
        include_closed=include_closed,
        limit=limit,
    )


@router.get("/restaurants/{restaurant_id}/menu")
def restaurant_menu(
    restaurant_id: str,
    query: Optional[str] = None,
    max_price: Optional[int] = None,
    safe_only: bool = False,
    user: dict[str, Any] = Depends(auth.get_current_user),
) -> dict[str, Any]:
    try:
        return commerce.get_menu(
            user,
            restaurant_id=restaurant_id,
            query=query,
            max_price=max_price,
            safe_only=safe_only,
        )
    except CommerceError as exc:
        _raise_http(exc)


@router.get("/cart")
def get_cart(user: dict[str, Any] = Depends(auth.get_current_user)) -> dict[str, Any]:
    return commerce.view_cart(user)


@router.post("/cart/items")
def modify_cart(
    body: CartItemRequest,
    user: dict[str, Any] = Depends(auth.get_current_user),
) -> dict[str, Any]:
    try:
        return commerce.add_to_cart(
            user,
            dish_id=body.dish_id,
            quantity=body.quantity,
            replace_cart=body.replace_cart,
            mode=body.mode,
        )
    except CommerceError as exc:
        _raise_http(exc)


@router.delete("/cart")
def empty_cart(user: dict[str, Any] = Depends(auth.get_current_user)) -> dict[str, Any]:
    return commerce.clear_cart(user)


# ---------------- Orders & Live SSE Tracking ----------------

@router.post("/orders/preview")
def preview_order_api(
    body: PreviewOrderRequest,
    user: dict[str, Any] = Depends(auth.get_current_user),
) -> dict[str, Any]:
    try:
        return commerce.preview_order(user, delivery_address=body.delivery_address)
    except CommerceError as exc:
        _raise_http(exc)


@router.post("/orders")
def place_order_api(
    body: PlaceOrderRequest,
    user: dict[str, Any] = Depends(auth.get_current_user),
) -> dict[str, Any]:
    try:
        return commerce.place_order(
            user,
            confirmation_id=body.confirmation_id,
            high_value_confirmed=body.high_value_confirmed,
        )
    except CommerceError as exc:
        _raise_http(exc)


@router.get("/orders")
def get_orders(user: dict[str, Any] = Depends(auth.get_current_user)) -> dict[str, Any]:
    return {"ok": True, "orders": commerce.list_orders(user)}


@router.get("/orders/{order_id}")
def get_order(order_id: str, user: dict[str, Any] = Depends(auth.get_current_user)) -> dict[str, Any]:
    try:
        return commerce.track_order(user, order_id=order_id)
    except CommerceError as exc:
        _raise_http(exc)


@router.post("/orders/{order_id}/cancel")
def cancel_order_api(
    order_id: str,
    body: CancelOrderRequest,
    user: dict[str, Any] = Depends(auth.get_current_user),
) -> dict[str, Any]:
    try:
        return commerce.cancel_order(user, order_id=order_id, reason=body.reason)
    except CommerceError as exc:
        _raise_http(exc)


@router.post("/orders/{order_id}/advance")
def advance_order_api(order_id: str, user: dict[str, Any] = Depends(auth.get_current_user)) -> dict[str, Any]:
    try:
        return commerce.advance_order_status(user, order_id=order_id)
    except CommerceError as exc:
        _raise_http(exc)


@router.get("/orders/{order_id}/stream")
async def stream_order_status(
    order_id: str,
    token: Optional[str] = Query(default=None),
) -> StreamingResponse:
    """SSE stream pushing live order-status transitions into chat/UI (G3)."""
    user = auth.verify_bearer_token(token)
    if not user:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Valid ?token= required for SSE stream.")

    async def event_gen():
        last_status = None
        for _ in range(45):
            try:
                order = commerce.track_order(user, order_id=order_id)
            except CommerceError as exc:
                yield f"data: {json.dumps(exc.to_dict())}\n\n"
                return
            if order["status"] != last_status:
                last_status = order["status"]
                yield f"data: {json.dumps({'type': 'order_update', 'order': order})}\n\n"
            if order["status"] in ("DELIVERED", "CANCELLED"):
                return
            await asyncio.sleep(2.5)

    return StreamingResponse(event_gen(), media_type="text/event-stream")


# ---------------- Genie Streaming Chat & Sessions ----------------

def _load_or_create_session(user_id: str, session_id: str | None) -> tuple[str, list[dict[str, Any]]]:
    now = time.time()
    with get_db() as conn:
        if session_id:
            row = conn.execute(
                "SELECT * FROM chat_sessions WHERE id = ? AND user_id = ?",
                (session_id, user_id),
            ).fetchone()
            if row:
                return row["id"], json.loads(row["history_json"])
        # Always mint a fresh session_id if none was provided or if it belongs to another user.
        sid = f"chat_{uuid.uuid4().hex[:10]}"
        conn.execute(
            "INSERT INTO chat_sessions (id, user_id, title, history_json, created_at, updated_at) VALUES (?, ?, ?, '[]', ?, ?)",
            (sid, user_id, "Genie Chat", now, now),
        )
        return sid, []


def _save_session_turn(user_id: str, session_id: str, history: list[dict[str, Any]], user_msg: str, assistant_msg: str) -> None:
    updated = history + [
        {"role": "user", "content": user_msg},
        {"role": "assistant", "content": assistant_msg},
    ]
    title = next((m["content"][:40] for m in updated if m["role"] == "user"), "Genie Chat")
    with get_db() as conn:
        conn.execute(
            "UPDATE chat_sessions SET title = ?, history_json = ?, updated_at = ? WHERE id = ? AND user_id = ?",
            (title, json.dumps(updated[-30:]), time.time(), session_id, user_id),
        )


@router.get("/chat/sessions")
def list_chat_sessions(user: dict[str, Any] = Depends(auth.get_current_user)) -> dict[str, Any]:
    with get_db() as conn:
        rows = conn.execute(
            "SELECT id, title, history_json, created_at, updated_at FROM chat_sessions WHERE user_id = ? ORDER BY updated_at DESC LIMIT 20",
            (user["id"],),
        ).fetchall()
    return {
        "ok": True,
        "sessions": [
            {
                "id": r["id"],
                "title": r["title"],
                "messages": json.loads(r["history_json"]),
                "updated_at": r["updated_at"],
            }
            for r in rows
        ],
    }


@router.delete("/chat/sessions/{session_id}")
def delete_chat_session(session_id: str, user: dict[str, Any] = Depends(auth.get_current_user)) -> dict[str, Any]:
    with get_db() as conn:
        conn.execute("DELETE FROM chat_sessions WHERE id = ? AND user_id = ?", (session_id, user["id"]))
    return {"ok": True}


@router.post("/chat/stream")
async def chat_stream(
    body: ChatStreamRequest,
    user: dict[str, Any] = Depends(auth.get_current_user),
) -> StreamingResponse:
    sid, history = _load_or_create_session(user["id"], body.session_id)

    async def sse_events():
        yield f"data: {json.dumps({'type': 'session', 'session_id': sid})}\n\n"
        final_reply = ""
        async for ev in run_agent_turn_stream(user, message=body.message, history=history):
            if ev.get("type") == "done":
                final_reply = ev.get("reply", "")
                _save_session_turn(user["id"], sid, history, body.message, final_reply)
            yield f"data: {json.dumps(ev)}\n\n"

    return StreamingResponse(sse_events(), media_type="text/event-stream")


# ---------------- Group Orders (Bonus) ----------------

@router.post("/group-orders")
def create_group(
    body: GroupCreateRequest,
    user: dict[str, Any] = Depends(auth.get_current_user),
) -> dict[str, Any]:
    try:
        return commerce.create_group_order(user, restaurant_id=body.restaurant_id, title=body.title)
    except CommerceError as exc:
        _raise_http(exc)


@router.get("/group-orders/{code}")
def read_group(code: str) -> dict[str, Any]:
    try:
        return commerce.get_group_order(code)
    except CommerceError as exc:
        _raise_http(exc)


@router.post("/group-orders/{code}/items")
def add_group_item(code: str, body: GroupAddItemRequest) -> dict[str, Any]:
    try:
        return commerce.add_to_group_order(
            code,
            guest_name=body.guest_name,
            dish_id=body.dish_id,
            quantity=body.quantity,
        )
    except CommerceError as exc:
        _raise_http(exc)


@router.post("/group-orders/{code}/import")
def import_group(code: str, user: dict[str, Any] = Depends(auth.get_current_user)) -> dict[str, Any]:
    try:
        return commerce.import_group_order_to_cart(user, code)
    except CommerceError as exc:
        _raise_http(exc)
