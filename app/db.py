"""SQLite persistence layer, schema initialization, and dataset seeding."""

from __future__ import annotations

import hashlib
import json
import os
import sqlite3
import threading
import time
import uuid
from contextlib import contextmanager
from typing import Any, Iterator

from app.config import CITY_DEFAULTS, DATA_DIR, DB_PATH, SEED_DEMO_USERS

_DB_LOCK = threading.RLock()
_INITIALIZED_PATH: str | None = None


def _connect() -> sqlite3.Connection:
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(DB_PATH), check_same_thread=False, timeout=30.0)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON;")
    conn.execute("PRAGMA journal_mode = WAL;")
    return conn


@contextmanager
def get_db() -> Iterator[sqlite3.Connection]:
    ensure_initialized()
    with _DB_LOCK:
        conn = _connect()
        try:
            yield conn
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()


def _hash_password(password: str, salt: bytes | None = None) -> str:
    if salt is None:
        salt = os.urandom(16)
    dk = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, 120_000)
    return f"{salt.hex()}${dk.hex()}"


def verify_password(password: str, stored_hash: str) -> bool:
    try:
        salt_hex, dk_hex = stored_hash.split("$", 1)
        salt = bytes.fromhex(salt_hex)
        expected = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, 120_000).hex()
        return hashlib.sha256(expected.encode()).hexdigest() == hashlib.sha256(dk_hex.encode()).hexdigest()
    except Exception:
        return False


def hash_password(password: str) -> str:
    return _hash_password(password)


def ensure_initialized(force: bool = False) -> None:
    global _INITIALIZED_PATH
    target = str(DB_PATH)
    if not force and _INITIALIZED_PATH == target and DB_PATH.exists():
        return
    with _DB_LOCK:
        if not force and _INITIALIZED_PATH == target and DB_PATH.exists():
            return
        conn = _connect()
        try:
            _create_schema(conn)
            _seed_catalog(conn)
            if SEED_DEMO_USERS:
                _seed_demo_users(conn)
            conn.commit()
            _INITIALIZED_PATH = target
        finally:
            conn.close()


def _create_schema(conn: sqlite3.Connection) -> None:
    conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS users (
            id TEXT PRIMARY KEY,
            email TEXT UNIQUE NOT NULL,
            password_hash TEXT NOT NULL,
            name TEXT NOT NULL,
            city TEXT NOT NULL,
            address TEXT NOT NULL,
            lat REAL NOT NULL,
            lng REAL NOT NULL,
            diet TEXT NOT NULL DEFAULT 'veg',
            allergens_json TEXT NOT NULL DEFAULT '[]',
            default_budget INTEGER NOT NULL DEFAULT 500,
            is_eval INTEGER NOT NULL DEFAULT 0,
            created_at REAL NOT NULL
        );

        CREATE TABLE IF NOT EXISTS restaurants (
            id TEXT PRIMARY KEY,
            name TEXT NOT NULL,
            city TEXT NOT NULL,
            cuisine TEXT NOT NULL,
            description TEXT NOT NULL,
            lat REAL NOT NULL,
            lng REAL NOT NULL,
            rating REAL NOT NULL,
            open_hours TEXT NOT NULL,
            is_open INTEGER NOT NULL,
            price_band INTEGER NOT NULL
        );

        CREATE TABLE IF NOT EXISTS dishes (
            id TEXT PRIMARY KEY,
            restaurant_id TEXT NOT NULL REFERENCES restaurants(id),
            name TEXT NOT NULL,
            veg_type TEXT NOT NULL,
            jain_friendly INTEGER NOT NULL,
            spice_level INTEGER NOT NULL,
            allergens_json TEXT NOT NULL,
            price INTEGER NOT NULL,
            prep_minutes INTEGER NOT NULL,
            rating REAL NOT NULL
        );

        CREATE INDEX IF NOT EXISTS idx_restaurants_city ON restaurants(city);
        CREATE INDEX IF NOT EXISTS idx_dishes_rest ON dishes(restaurant_id);

        CREATE TABLE IF NOT EXISTS cart_items (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
            dish_id TEXT NOT NULL REFERENCES dishes(id),
            quantity INTEGER NOT NULL,
            added_at REAL NOT NULL,
            UNIQUE(user_id, dish_id)
        );

        CREATE TABLE IF NOT EXISTS order_confirmations (
            confirmation_id TEXT PRIMARY KEY,
            user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
            cart_hash TEXT NOT NULL,
            total_amount REAL NOT NULL,
            delivery_address TEXT NOT NULL,
            requires_high_value_reconfirm INTEGER NOT NULL DEFAULT 0,
            created_at REAL NOT NULL,
            expires_at REAL NOT NULL,
            used INTEGER NOT NULL DEFAULT 0
        );

        CREATE TABLE IF NOT EXISTS orders (
            id TEXT PRIMARY KEY,
            user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
            restaurant_id TEXT NOT NULL REFERENCES restaurants(id),
            restaurant_name TEXT NOT NULL,
            status TEXT NOT NULL,
            items_json TEXT NOT NULL,
            subtotal REAL NOT NULL,
            delivery_fee REAL NOT NULL DEFAULT 0,
            taxes REAL NOT NULL DEFAULT 0,
            total REAL NOT NULL,
            delivery_address TEXT NOT NULL,
            estimated_eta_minutes INTEGER NOT NULL,
            placed_at REAL NOT NULL,
            updated_at REAL NOT NULL,
            cancelled_reason TEXT,
            is_group_order INTEGER NOT NULL DEFAULT 0
        );

        CREATE TABLE IF NOT EXISTS chat_sessions (
            id TEXT PRIMARY KEY,
            user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
            title TEXT NOT NULL,
            history_json TEXT NOT NULL DEFAULT '[]',
            created_at REAL NOT NULL,
            updated_at REAL NOT NULL
        );

        CREATE TABLE IF NOT EXISTS group_orders (
            code TEXT PRIMARY KEY,
            host_user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
            restaurant_id TEXT NOT NULL REFERENCES restaurants(id),
            city TEXT NOT NULL,
            title TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'OPEN',
            items_json TEXT NOT NULL DEFAULT '[]',
            created_at REAL NOT NULL
        );
        """
    )


def _seed_catalog(conn: sqlite3.Connection) -> None:
    count = conn.execute("SELECT COUNT(*) FROM restaurants").fetchone()[0]
    if count >= 120:
        return

    with open(DATA_DIR / "restaurants.json", encoding="utf-8") as f:
        restaurants = json.load(f)
    with open(DATA_DIR / "dishes.json", encoding="utf-8") as f:
        dishes = json.load(f)

    conn.executemany(
        """
        INSERT OR IGNORE INTO restaurants
        (id, name, city, cuisine, description, lat, lng, rating, open_hours, is_open, price_band)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        [
            (
                r["id"],
                r["name"],
                r["city"],
                r["cuisine"],
                r["description"],
                float(r["lat"]),
                float(r["lng"]),
                float(r["rating"]),
                r["open_hours"],
                1 if r["is_open"] else 0,
                int(r["price_band"]),
            )
            for r in restaurants
        ],
    )

    conn.executemany(
        """
        INSERT OR IGNORE INTO dishes
        (id, restaurant_id, name, veg_type, jain_friendly, spice_level, allergens_json, price, prep_minutes, rating)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        [
            (
                d["id"],
                d["restaurant_id"],
                d["name"],
                d["veg_type"],
                1 if d["jain_friendly"] else 0,
                int(d["spice_level"]),
                json.dumps(d["allergens"]),
                int(d["price"]),
                int(d["prep_minutes"]),
                float(d["rating"]),
            )
            for d in dishes
        ],
    )


def _seed_demo_users(conn: sqlite3.Connection) -> None:
    now = time.time()
    demo_accounts = [
        {
            "id": "usr_demo_asha",
            "email": "asha@twiggy.in",
            "name": "Asha Rao",
            "city": "Bengaluru",
            "diet": "veg",
            "allergens": ["peanut"],
            "budget": 500,
        },
        {
            "id": "usr_demo_rohan",
            "email": "rohan@twiggy.in",
            "name": "Rohan Kapoor",
            "city": "Mumbai",
            "diet": "nonveg",
            "allergens": [],
            "budget": 800,
        },
        {
            "id": "usr_demo_meera",
            "email": "meera@twiggy.in",
            "name": "Meera Shah",
            "city": "Delhi",
            "diet": "jain",
            "allergens": ["gluten"],
            "budget": 600,
        },
    ]

    pw_hash = hash_password("Twiggy123!")
    for acc in demo_accounts:
        exists = conn.execute("SELECT 1 FROM users WHERE email = ?", (acc["email"],)).fetchone()
        if not exists:
            city_info = CITY_DEFAULTS[acc["city"]]
            conn.execute(
                """
                INSERT INTO users
                (id, email, password_hash, name, city, address, lat, lng, diet, allergens_json, default_budget, is_eval, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0, ?)
                """,
                (
                    acc["id"],
                    acc["email"],
                    pw_hash,
                    acc["name"],
                    acc["city"],
                    city_info["address"],
                    city_info["lat"],
                    city_info["lng"],
                    acc["diet"],
                    json.dumps(acc["allergens"]),
                    acc["budget"],
                    now,
                ),
            )

    # Seed historical delivered orders for Asha so preference memory ("your usual") works immediately.
    existing_orders = conn.execute(
        "SELECT COUNT(*) FROM orders WHERE user_id = ?", ("usr_demo_asha",)
    ).fetchone()[0]
    if existing_orders == 0:
        d5 = conn.execute("SELECT * FROM dishes WHERE id = 'D0005'").fetchone()
        d6 = conn.execute("SELECT * FROM dishes WHERE id = 'D0006'").fetchone()
        if d5 and d6:
            items = [
                {
                    "dish_id": d5["id"],
                    "name": d5["name"],
                    "quantity": 1,
                    "unit_price": d5["price"],
                    "line_total": d5["price"],
                    "veg_type": d5["veg_type"],
                    "spice_level": d5["spice_level"],
                },
                {
                    "dish_id": d6["id"],
                    "name": d6["name"],
                    "quantity": 1,
                    "unit_price": d6["price"],
                    "line_total": d6["price"],
                    "veg_type": d6["veg_type"],
                    "spice_level": d6["spice_level"],
                },
            ]
            total = d5["price"] + d6["price"]
            conn.execute(
                """
                INSERT INTO orders
                (id, user_id, restaurant_id, restaurant_name, status, items_json, subtotal, delivery_fee, taxes, total,
                 delivery_address, estimated_eta_minutes, placed_at, updated_at, is_group_order)
                VALUES (?, ?, 'R001', 'Chaat Hub 1', 'DELIVERED', ?, ?, 0, 0, ?, ?, 24, ?, ?, 0)
                """,
                (
                    f"ORD-{uuid.uuid4().hex[:8].upper()}",
                    "usr_demo_asha",
                    json.dumps(items),
                    total,
                    total,
                    CITY_DEFAULTS["Bengaluru"]["address"],
                    now - 86400 * 2,
                    now - 86400 * 2 + 1400,
                ),
            )


def row_to_user(row: sqlite3.Row | None) -> dict[str, Any] | None:
    if row is None:
        return None
    return {
        "id": row["id"],
        "email": row["email"],
        "name": row["name"],
        "city": row["city"],
        "address": row["address"],
        "lat": float(row["lat"]),
        "lng": float(row["lng"]),
        "diet": row["diet"],
        "allergens": json.loads(row["allergens_json"]),
        "default_budget": int(row["default_budget"]),
        "is_eval": bool(row["is_eval"]),
        "created_at": float(row["created_at"]),
    }
