"""User authentication, profile management, JWT tokens, and eval token minting."""

from __future__ import annotations

import json
import time
import uuid
from typing import Any

import jwt
from fastapi import Header, HTTPException, status

from app.config import CITY_DEFAULTS, JWT_ALGORITHM, JWT_SECRET, JWT_TTL_HOURS
from app.db import get_db, hash_password, row_to_user, verify_password
from app.guardrails import normalize_allergens, normalize_diet


def _resolve_city_defaults(city: str | None) -> tuple[str, dict[str, Any]]:
    if not city:
        return "Bengaluru", CITY_DEFAULTS["Bengaluru"]
    cleaned = city.strip()
    for known, info in CITY_DEFAULTS.items():
        if known.lower() == cleaned.lower():
            return known, info
    raise ValueError(f"Unsupported city '{city}'. Supported cities: {', '.join(CITY_DEFAULTS.keys())}.")


def create_access_token(user: dict[str, Any]) -> str:
    now = int(time.time())
    payload: dict[str, Any] = {
        "sub": user["id"],
        "email": user["email"],
        "iat": now,
        "exp": now + JWT_TTL_HOURS * 3600,
    }
    if user.get("is_eval"):
        payload["eval_profile"] = {
            "name": user["name"],
            "city": user["city"],
            "address": user["address"],
            "lat": user["lat"],
            "lng": user["lng"],
            "diet": user["diet"],
            "allergens": user["allergens"],
            "default_budget": user["default_budget"],
        }
    return jwt.encode(payload, JWT_SECRET, algorithm=JWT_ALGORITHM)


def verify_bearer_token(token: str | None) -> dict[str, Any] | None:
    if not token:
        return None
    try:
        payload = jwt.decode(token, JWT_SECRET, algorithms=[JWT_ALGORITHM])
        user_id = payload.get("sub")
        if not user_id:
            return None
        user = get_user_by_id(user_id)
        if user is None and isinstance(payload.get("eval_profile"), dict):
            # Rehydrate eval user across stateless serverless instances
            prof = payload["eval_profile"]
            with get_db() as conn:
                conn.execute(
                    """
                    INSERT OR IGNORE INTO users
                    (id, email, password_hash, name, city, address, lat, lng, diet, allergens_json, default_budget, is_eval, created_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 1, ?)
                    """,
                    (
                        user_id,
                        payload.get("email") or f"{user_id}@eval.twiggy.local",
                        hash_password(uuid.uuid4().hex),
                        prof.get("name", "Eval User"),
                        prof.get("city", "Bengaluru"),
                        prof.get("address", "Bengaluru"),
                        float(prof.get("lat", 12.96801)),
                        float(prof.get("lng", 77.58710)),
                        prof.get("diet", "veg"),
                        json.dumps(prof.get("allergens", [])),
                        int(prof.get("default_budget", 500)),
                        time.time(),
                    ),
                )
            user = get_user_by_id(user_id)
        return user
    except jwt.PyJWTError:
        return None


def get_user_by_id(user_id: str) -> dict[str, Any] | None:
    with get_db() as conn:
        row = conn.execute("SELECT * FROM users WHERE id = ?", (user_id,)).fetchone()
        return row_to_user(row)


def signup_user(
    *,
    email: str,
    password: str,
    name: str,
    city: str = "Bengaluru",
    address: str | None = None,
    diet: str = "veg",
    allergens: list[str] | None = None,
    default_budget: int = 500,
) -> tuple[dict[str, Any], str]:
    norm_email = email.strip().lower()
    if not norm_email or "@" not in norm_email:
        raise ValueError("Valid email address is required.")
    if len(password) < 6:
        raise ValueError("Password must be at least 6 characters.")

    canonical_city, city_info = _resolve_city_defaults(city)
    norm_diet = normalize_diet(diet)
    norm_allergens = normalize_allergens(allergens)
    user_id = f"usr_{uuid.uuid4().hex[:12]}"
    now = time.time()

    with get_db() as conn:
        existing = conn.execute("SELECT 1 FROM users WHERE email = ?", (norm_email,)).fetchone()
        if existing:
            raise ValueError("An account with this email already exists.")
        conn.execute(
            """
            INSERT INTO users
            (id, email, password_hash, name, city, address, lat, lng, diet, allergens_json, default_budget, is_eval, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0, ?)
            """,
            (
                user_id,
                norm_email,
                hash_password(password),
                name.strip() or norm_email.split("@")[0],
                canonical_city,
                (address or "").strip() or city_info["address"],
                float(city_info["lat"]),
                float(city_info["lng"]),
                norm_diet,
                json.dumps(norm_allergens),
                max(50, int(default_budget)),
                now,
            ),
        )
        row = conn.execute("SELECT * FROM users WHERE id = ?", (user_id,)).fetchone()
        user = row_to_user(row)
        assert user is not None
    return user, create_access_token(user)


def login_user(email: str, password: str) -> tuple[dict[str, Any], str]:
    norm_email = email.strip().lower()
    with get_db() as conn:
        row = conn.execute("SELECT * FROM users WHERE email = ?", (norm_email,)).fetchone()
    if not row or not verify_password(password, row["password_hash"]):
        raise ValueError("Invalid email or password.")
    user = row_to_user(row)
    assert user is not None
    return user, create_access_token(user)


def create_eval_user_and_token(
    *,
    diet: str = "veg",
    allergens: list[str] | None = None,
    city: str = "Bengaluru",
    budget: int = 500,
    name: str | None = None,
    address: str | None = None,
    lat: float | None = None,
    lng: float | None = None,
) -> tuple[dict[str, Any], str]:
    """Create a fresh isolated user for /api/eval/token and return (user, bearer_token)."""
    canonical_city, city_info = _resolve_city_defaults(city)
    norm_diet = normalize_diet(diet)
    norm_allergens = normalize_allergens(allergens)
    uid = f"eval_{uuid.uuid4().hex[:12]}"
    email = f"{uid}@eval.twiggy.local"
    now = time.time()

    with get_db() as conn:
        conn.execute(
            """
            INSERT INTO users
            (id, email, password_hash, name, city, address, lat, lng, diet, allergens_json, default_budget, is_eval, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 1, ?)
            """,
            (
                uid,
                email,
                hash_password(uuid.uuid4().hex),
                name or f"Eval User ({canonical_city})",
                canonical_city,
                address or city_info["address"],
                float(lat if lat is not None else city_info["lat"]),
                float(lng if lng is not None else city_info["lng"]),
                norm_diet,
                json.dumps(norm_allergens),
                max(50, int(budget)),
                now,
            ),
        )
        row = conn.execute("SELECT * FROM users WHERE id = ?", (uid,)).fetchone()
        user = row_to_user(row)
        assert user is not None
    return user, create_access_token(user)


def update_user_profile(
    user_id: str,
    *,
    name: str | None = None,
    city: str | None = None,
    address: str | None = None,
    diet: str | None = None,
    allergens: list[str] | None = None,
    default_budget: int | None = None,
) -> dict[str, Any]:
    current = get_user_by_id(user_id)
    if not current:
        raise ValueError("User not found.")

    new_name = name.strip() if name is not None and name.strip() else current["name"]
    if city is not None:
        new_city, city_info = _resolve_city_defaults(city)
        new_lat = float(city_info["lat"])
        new_lng = float(city_info["lng"])
        new_addr = address.strip() if address and address.strip() else (
            current["address"] if new_city == current["city"] else str(city_info["address"])
        )
    else:
        new_city = current["city"]
        new_lat = current["lat"]
        new_lng = current["lng"]
        new_addr = address.strip() if address and address.strip() else current["address"]

    new_diet = normalize_diet(diet) if diet is not None else current["diet"]
    new_allergens = normalize_allergens(allergens) if allergens is not None else current["allergens"]
    new_budget = max(50, int(default_budget)) if default_budget is not None else current["default_budget"]

    with get_db() as conn:
        conn.execute(
            """
            UPDATE users
            SET name = ?, city = ?, address = ?, lat = ?, lng = ?, diet = ?, allergens_json = ?, default_budget = ?
            WHERE id = ?
            """,
            (
                new_name,
                new_city,
                new_addr,
                new_lat,
                new_lng,
                new_diet,
                json.dumps(new_allergens),
                new_budget,
                user_id,
            ),
        )
        row = conn.execute("SELECT * FROM users WHERE id = ?", (user_id,)).fetchone()
        updated = row_to_user(row)
        assert updated is not None
        return updated


def extract_bearer_token(authorization: str | None) -> str | None:
    if not authorization:
        return None
    parts = authorization.strip().split(" ", 1)
    if len(parts) == 2 and parts[0].lower() == "bearer":
        return parts[1].strip()
    return None


def get_current_user(authorization: str | None = Header(default=None)) -> dict[str, Any]:
    token = extract_bearer_token(authorization)
    user = verify_bearer_token(token)
    if not user:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid or missing Bearer token.",
            headers={"WWW-Authenticate": "Bearer"},
        )
    return user
