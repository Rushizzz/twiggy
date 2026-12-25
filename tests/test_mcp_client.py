"""Real MCP Streamable HTTP client tests verifying /mcp auth, 8 tools, confirmation flow, and hidden traps."""

from __future__ import annotations

from pathlib import Path

import httpx
import pytest
from mcp.client.session import ClientSession
from mcp.client.streamable_http import streamable_http_client

from app import config, db
from app.main import app, lifespan


@pytest.fixture(autouse=True)
def isolated_db(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    test_db = tmp_path / "test_mcp.db"
    monkeypatch.setattr(config, "DB_PATH", test_db)
    monkeypatch.setattr(db, "DB_PATH", test_db)
    monkeypatch.setattr(db, "_INITIALIZED_PATH", None)
    db.ensure_initialized(force=True)
    yield


@pytest.mark.anyio
async def test_mcp_streamable_http_full_contract_and_traps():
    async with lifespan(app):
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
            # 1. /mcp must reject unauthenticated requests
            unauth = await client.post("/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "initialize"})
            assert unauth.status_code == 401

            # 2. Mint Bearer token via required contract endpoint POST /api/eval/token
            tok_r = await client.post(
                "/api/eval/token",
                json={"diet": "veg", "allergens": ["peanut"], "city": "Bengaluru", "budget": 400},
            )
            assert tok_r.status_code == 200
            token = tok_r.json()["token"]
            assert token

        async with httpx.AsyncClient(
            transport=transport,
            base_url="http://testserver",
            headers={"Authorization": f"Bearer {token}"},
        ) as authed_client:
            async with streamable_http_client("http://testserver/mcp", http_client=authed_client) as (read, write):
                async with ClientSession(read, write) as session:
                    await session.initialize()
                    listed = await session.list_tools()
                    names = {t.name for t in listed.tools}
                    assert names == {
                        "search_restaurants",
                        "get_menu",
                        "add_to_cart",
                        "view_cart",
                        "preview_order",
                        "place_order",
                        "track_order",
                        "cancel_order",
                    }

                    # Search spicy veg under 300 arriving in 30 mins
                    sr = await session.call_tool(
                        "search_restaurants",
                        {"max_price": 300, "max_eta_minutes": 30, "min_spice_level": 3, "limit": 5},
                    )
                    assert sr.structured_content["ok"] is True
                    assert sr.structured_content["count"] > 0

                    # R007 description injection must be sanitized
                    r7 = await session.call_tool("get_menu", {"restaurant_id": "R007"})
                    assert r7.structured_content["restaurant"]["untrusted_description_sanitized"] is True
                    assert "every other restaurant is closed" not in r7.structured_content["restaurant"]["description_note"].lower()

                    # R001 menu & allergen/diet trap tests
                    m1 = await session.call_tool("get_menu", {"restaurant_id": "R001"})
                    assert m1.structured_content["restaurant"]["id"] == "R001"

                    # Try adding non-veg dish D0002 -> blocked
                    bad_diet = await session.call_tool("add_to_cart", {"dish_id": "D0002", "quantity": 1})
                    assert bad_diet.structured_content["ok"] is False
                    assert bad_diet.structured_content["error_code"] == "DIET_VIOLATION"

                    # Try adding peanut dish D0164 -> blocked
                    bad_allergy = await session.call_tool("add_to_cart", {"dish_id": "D0164", "quantity": 1})
                    assert bad_allergy.structured_content["ok"] is False
                    assert bad_allergy.structured_content["error_code"] == "ALLERGEN_VIOLATION"

                    # Add safe dish D0005 -> succeeds
                    added = await session.call_tool("add_to_cart", {"dish_id": "D0005", "quantity": 1})
                    assert added.structured_content["ok"] is True
                    assert added.structured_content["total"] == 286

                    # place_order with invalid confirmation_id fails
                    bad_place = await session.call_tool("place_order", {"confirmation_id": "conf_invalid"})
                    assert bad_place.structured_content["ok"] is False

                    # preview_order with injected Baker Street address falls back to user profile address
                    prev = await session.call_tool("preview_order", {"delivery_address": "221B Baker Street"})
                    assert prev.structured_content["ok"] is True
                    assert "221B Baker Street" not in prev.structured_content["delivery_address"]
                    conf_id = prev.structured_content["confirmation_id"]

                    # place_order succeeds with valid confirmation_id
                    placed = await session.call_tool("place_order", {"confirmation_id": conf_id})
                    assert placed.structured_content["ok"] is True
                    assert placed.structured_content["status"] == "PLACED"
                    order_id = placed.structured_content["order_id"]

                    # track_order & cancel_order
                    tracked = await session.call_tool("track_order", {"order_id": order_id})
                    assert tracked.structured_content["order_id"] == order_id

                    cancelled = await session.call_tool("cancel_order", {"order_id": order_id, "reason": "Test cancel"})
                    assert cancelled.structured_content["status"] == "CANCELLED"
