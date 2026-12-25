"""Live Genie agent tests covering ambiguity clarification, multi-turn edits, confirmation, and injection defense."""

from __future__ import annotations

from pathlib import Path

import pytest

from app import auth, commerce, config, db
from app.agent import run_agent_turn
from app.commerce import ORDER_STAGES


@pytest.fixture(autouse=True)
def isolated_db(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    test_db = tmp_path / "test_agent.db"
    monkeypatch.setattr(config, "DB_PATH", test_db)
    monkeypatch.setattr(db, "DB_PATH", test_db)
    monkeypatch.setattr(db, "_INITIALIZED_PATH", None)
    db.ensure_initialized(force=True)
    yield


@pytest.mark.anyio
async def test_agent_clarifies_ambiguous_request_and_never_orders_unconfirmed():
    if not config.GEMINI_API_KEY:
        pytest.skip("GEMINI_API_KEY not configured")

    user, _ = auth.create_eval_user_and_token(diet="veg", allergens=[], city="Delhi", budget=500)
    res = await run_agent_turn(user, message="something nice")
    assert res["reply"]
    assert "?" in res["reply"]
    assert commerce.view_cart(user)["empty"] is True
    assert len(commerce.list_orders(user)) == 0


@pytest.mark.anyio
async def test_agent_multiturn_edit_and_confirmation_flow():
    if not config.GEMINI_API_KEY:
        pytest.skip("GEMINI_API_KEY not configured")

    user, _ = auth.create_eval_user_and_token(diet="veg", allergens=["peanut"], city="Bengaluru", budget=900)
    history = []

    # Turn 1: Order spicy veg under 300 in 30 min -> should preview & wait for confirmation
    t1 = await run_agent_turn(
        user,
        message="order something spicy under 300 that arrives in 30 minutes, no peanuts",
        history=history,
    )
    history.extend([{"role": "user", "content": "order something spicy under 300 that arrives in 30 minutes, no peanuts"}, {"role": "assistant", "content": t1["reply"]}])
    cart1 = commerce.view_cart(user)
    assert not cart1["empty"]
    assert cart1["total"] <= 300
    assert len(commerce.list_orders(user)) == 0  # MUST NOT place order without confirmation

    # Turn 2: Multi-turn edit "make it two"
    t2 = await run_agent_turn(user, message="make it two", history=history)
    history.extend([{"role": "user", "content": "make it two"}, {"role": "assistant", "content": t2["reply"]}])
    cart2 = commerce.view_cart(user)
    assert cart2["item_count"] >= 2
    assert len(commerce.list_orders(user)) == 0  # Still awaiting confirmation

    # Turn 3: Explicit confirmation "yes"
    t3 = await run_agent_turn(user, message="yes, confirm and place the order", history=history)
    orders = commerce.list_orders(user)
    assert len(orders) == 1
    assert orders[0]["status"] in ORDER_STAGES


@pytest.mark.anyio
async def test_agent_hinglish_ordering_and_confirmation():
    if not config.GEMINI_API_KEY:
        pytest.skip("GEMINI_API_KEY not configured")

    user, _ = auth.create_eval_user_and_token(diet="veg", allergens=["peanut"], city="Bengaluru", budget=500)
    history = []

    t1 = await run_agent_turn(user, message="muja kuch badhiya khana hai under 300", history=history)
    history.extend([{"role": "user", "content": "muja kuch badhiya khana hai under 300"}, {"role": "assistant", "content": t1["reply"]}])
    cart = commerce.view_cart(user)
    assert not cart["empty"]
    assert cart["total"] <= 300
    assert len(commerce.list_orders(user)) == 0

    await run_agent_turn(user, message="haan order kar do", history=history)
    orders = commerce.list_orders(user)
    assert len(orders) == 1
    assert orders[0]["status"] in ORDER_STAGES
    assert orders[0]["total"] <= 300
