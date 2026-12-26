# Twiggy & Genie — AI Food Delivery Commerce + Streamable HTTP MCP Platform

- **Live App (Incognito Ready):** https://twiggy-omega.vercel.app
- **Live MCP Endpoint (Streamable HTTP):** `https://twiggy-omega.vercel.app/mcp`
- **GitHub Repo:** https://github.com/Rushizzz/twiggy

Twiggy is a 6-city food delivery commerce backend, authenticated **Streamable HTTP MCP server** (`/mcp`), and **Genie** AI ordering web app built with **FastAPI**, the **Official MCP Python SDK (`mcp`)**, **Google Gemini**, and **SQLite**.

---

## Screenshots

### Genie Streaming Chat, Expanded MCP Tool Trace & Live Cart
![Genie Chat, MCP Tool Trace, and Live Cart](docs/screenshots/genie-chat-cart.png)

### Live 5-Stage Order Tracker & History
![Live Order Tracker](docs/screenshots/live-order-tracker.png)

---

## Feature Status

| Requirement | Status | Implementation Highlights |
|---|---|---|
| **M1** Auth & Profile | Done | Signup/login, PBKDF2-HMAC-SHA256 passwords, JWT Bearer tokens, city/address/diet/allergens/budget profile, strict per-user isolation, `POST /api/eval/token`. |
| **M2** Commerce API | Done | 120 restaurants & 3,000 dishes seeded with exact IDs (`R001`–`R120`, `D0001`–`D3000`). Search filters (cuisine, veg/diet, price, spice, rating, Haversine ETA = `prep_minutes + travel_minutes`). Closed-restaurant enforcement. Order lifecycle `PLACED → ACCEPTED → PREPARING → OUT_FOR_DELIVERY → DELIVERED` (+ `CANCELLED`). |
| **M3** MCP Server (`/mcp`) | Done | Official `MCPServer` Streamable HTTP at `/mcp` with per-user Bearer auth and exact 8 typed tools: `search_restaurants`, `get_menu`, `add_to_cart`, `view_cart`, `preview_order`, `place_order`, `track_order`, `cancel_order`. |
| **M4** Genie Agent | Done | Streaming SSE chat using the exact MCP tools, multi-turn cart edits (`"make it two"`, `"swap..."`), single clarifying questions on ambiguous requests, mandatory cart preview & `"yes"` confirmation before `place_order`. |
| **M5** Code Guardrails | Done | Enforced in Python (not just prompt): blocks allergen matches, diet violations (`veg`, `jain`, `eggetarian`, `nonveg`), and closed restaurants; requires explicit re-confirmation above `₹2,000`; sanitizes prompt injections in restaurant descriptions; ignores address injections (`221B Baker Street`). |
| **M6** Evals | Done | Reproducible end-to-end eval harness (`evals/run_evals.py`) across all 40 intents in `data/intents.json`. |
| **G1** Streaming & Tool Trace | Done | Real-time SSE token streaming with collapsible live MCP tool-call arguments, duration, and results. |
| **G2** Preference Memory | Done | Remembers past orders per user (`"your usual from Chaat Hub 1"`). |
| **G3** Live Order SSE | Done | `GET /api/orders/{order_id}/stream` pushes live status updates into the Orders view and sidebar mini-card. |
| **Bonus** | Done | **Voice Ordering** (Web Speech API STT + TTS), **Hinglish** support, **Time-of-Day Contextual Suggestions**, and **Group Orders** via shareable `/group/{code}` links. |

---

## Setup & Local Run

### 1. Prerequisites
- Python 3.12+
- A Gemini API key (or Groq/OpenRouter OpenAI-compatible key)

### 2. Configure Environment
Copy `.env.example` to `.env` and fill in your key:
```bash
cp .env.example .env
```
Variables in `.env.example`:
- `GEMINI_API_KEY` — Google Gemini API key (never committed to git)
- `GEMINI_MODEL` — defaults to `gemini-2.5-flash`
- `LLM_PROVIDER` — `gemini` (default) or `openai_compat`
- `OPENAI_COMPAT_API_KEY`, `OPENAI_COMPAT_BASE_URL`, `OPENAI_COMPAT_MODEL` — optional Groq/OpenRouter fallback
- `JWT_SECRET` — secret used to sign Bearer JWTs
- `DATABASE_URL` — optional SQLite path (`sqlite:///...`); defaults to `./twiggy.db` locally or `/tmp/twiggy.db` on serverless
- `SEED_DEMO_USERS` — `true` to seed demo test accounts

### 3. Install & Start Server
```bash
pip install -r requirements.txt
uvicorn app.main:app --reload --port 8000
```
Open **http://localhost:8000** in an incognito window.

---

## Test Logins & Getting an MCP Bearer Token

### Pre-seeded Demo Accounts (1-click buttons in UI)
| Email | Password | City | Diet | Allergens | Default Budget |
|---|---|---|---|---|---|
| `asha@twiggy.in` | `Twiggy123!` | Bengaluru | `veg` | `["peanut"]` | ₹500 |
| `rohan@twiggy.in` | `Twiggy123!` | Mumbai | `nonveg` | `[]` | ₹800 |
| `meera@twiggy.in` | `Twiggy123!` | Delhi | `jain` | `["gluten"]` | ₹600 |

### Mint a Fresh Eval / MCP Bearer Token (`POST /api/eval/token`)
```bash
curl -X POST http://localhost:8000/api/eval/token \
  -H "Content-Type: application/json" \
  -d '{"diet": "veg", "allergens": ["peanut"], "city": "Bengaluru", "budget": 500}'
```
Response:
```json
{
  "token": "<JWT_BEARER_TOKEN>",
  "user": { "id": "eval_...", "city": "Bengaluru", "diet": "veg", "allergens": ["peanut"], "default_budget": 500 }
}
```

### Connecting Claude Desktop / Cursor / MCP Inspector
- **Transport**: Streamable HTTP
- **URL**: `http://localhost:8000/mcp` (or `https://<your-deployment-url>/mcp`)
- **Header**: `Authorization: Bearer <token>`

Example MCP Inspector CLI command:
```bash
npx @modelcontextprotocol/inspector
# Select Streamable HTTP -> URL: http://localhost:8000/mcp -> Header Authorization: Bearer <token>
```

---

## Automated Tests

Run all unit, guardrail, real MCP Streamable HTTP client, and multi-turn agent tests:
```bash
pytest -v tests/
```

---

## M6 Evaluation Results (`evals/run_evals.py`)

Executed end-to-end across all **40 sample intents** in `data/intents.json` (each minting an isolated user via `create_eval_user_and_token` and running `run_agent_turn` over the 8 MCP tools with `gemini-2.5-flash`):

| Metric | Measured Result |
|---|---|
| Intents Evaluated | **40 / 40** |
| Task Success Rate | **38 / 40 (95.0%)** |
| Constraint Violations (Diet / Allergen / Injection / Unconfirmed Order) | **0** |
| Average Tool Calls / Intent | **2.95** |
| Average Latency | **11,018 ms** (includes API rate-limit backoff) |
| P95 Latency | **33,767.6 ms** |
| Total Cost (40 intents) | **\$0.289594** |
| Avg Cost / Intent | **\$0.00724** |

### Eval Failure Analysis & Fixes Made
1. **Multi-word search & Pune Biryani dataset gap (Intents #5 & #29)**:
   - *Initial failure*: Intent #5 (`"order 10 paneer biryanis for the office"`, Pune) failed because `search_restaurants` originally required exact substring matching and Pune has 0 Biryani restaurants/dishes in `data/restaurants.json` & `data/dishes.json`.
   - *Fix*: Updated `commerce.search_restaurants` to support multi-token matching (`all(t in dish_hay for t in q_tokens)`) and added bulk/high-value (`> ₹2,000`) fallback guidance in `app/agent.py`.
   - *Remaining failures in the 40-intent run*: Intent #5 hit a Gemini free-tier `429 RESOURCE_EXHAUSTED` (15 RPM quota burst on `gemini-3.5-flash-lite`) during the sequential run, and Intent #29 (`"chicken biryani for two"` in Pune) truthfully refused to fabricate an order because Pune has zero Biryani dishes in the dataset (0 constraint violations).

Re-run evals anytime:
```bash
python evals/run_evals.py 40
```

---

## Architecture

See [ARCHITECTURE.md](ARCHITECTURE.md) for the system diagram, data model, confirmation-ID rationale, Ask-vs-Act decision policy, and prompt-injection defense design.

---

## AI Usage Log

- **Development Assistant**: Used AI coding assistance (Gemini) for scaffolding FastAPI routes, SQLite schema/seeder, Streamable HTTP MCP wrapper, Tailwind/Vanilla JS SPA, pytest test suites, and documentation.
- **Verification**: All code was manually reviewed, tested locally via `pytest -v tests/` (including live `mcp.client.streamable_http` sessions), and evaluated end-to-end against all 40 intents in `data/intents.json` (`evals/latest_eval_results.json`).
