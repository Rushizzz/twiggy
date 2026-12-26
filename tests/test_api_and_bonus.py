"""End-to-end HTTP API tests covering /api/eval/token, order simulator SSE, and Bonus Group Orders."""

from __future__ import annotations

from pathlib import Path

import httpx
import pytest

from app import config, db
from app.main import app


@pytest.fixture(autouse=True)
def isolated_db(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    test_db = tmp_path / "test_api_bonus.db"
    monkeypatch.setattr(config, "DB_PATH", test_db)
    monkeypatch.setattr(db, "DB_PATH", test_db)
    monkeypatch.setattr(db, "_INITIALIZED_PATH", None)
    db.ensure_initialized(force=True)
    yield


@pytest.mark.anyio
async def test_eval_token_health_and_group_order_flow():
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as hc:
        health = await hc.get("/api/health")
        assert health.status_code == 200
        assert health.json()["restaurants"] == 120
        assert health.json()["dishes"] == 3000

        # Mint host token (veg + peanut allergy in Bengaluru)
        tok_resp = await hc.post(
            "/api/eval/token",
            json={"diet": "veg", "allergens": ["peanut"], "city": "Bengaluru", "budget": 600},
        )
        assert tok_resp.status_code == 200
        token = tok_resp.json()["token"]
        headers = {"Authorization": f"Bearer {token}"}

        # Create group order for open restaurant R001
        grp_resp = await hc.post(
            "/api/group-orders",
            headers=headers,
            json={"restaurant_id": "R001", "title": "Team Tiffin"},
        )
        assert grp_resp.status_code == 200
        code = grp_resp.json()["code"]

        # Friend tries to add non-veg dish D0002 -> blocked by host's veg guardrail
        bad_add = await hc.post(
            f"/api/group-orders/{code}/items",
            json={"guest_name": "Sam", "dish_id": "D0002", "quantity": 1},
        )
        assert bad_add.status_code == 400
        assert bad_add.json()["detail"]["error_code"] == "DIET_VIOLATION"

        # Friend adds safe veg dish D0005 -> succeeds without needing login
        ok_add = await hc.post(
            f"/api/group-orders/{code}/items",
            json={"guest_name": "Sam", "dish_id": "D0005", "quantity": 2},
        )
        assert ok_add.status_code == 200
        assert ok_add.json()["total"] == 572

        # Host imports group order into cart, previews, places, and advances simulator
        imp = await hc.post(f"/api/group-orders/{code}/import", headers=headers)
        assert imp.status_code == 200
        assert imp.json()["item_count"] == 2

        prev = await hc.post("/api/orders/preview", headers=headers, json={})
        assert prev.status_code == 200
        conf_id = prev.json()["confirmation_id"]

        placed = await hc.post("/api/orders", headers=headers, json={"confirmation_id": conf_id})
        assert placed.status_code == 200
        order_id = placed.json()["order_id"]
        assert placed.json()["status"] == "PLACED"

        adv = await hc.post(f"/api/orders/{order_id}/advance", headers=headers)
        assert adv.status_code == 200
        assert adv.json()["status"] == "ACCEPTED"
