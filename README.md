# Twiggy Genie

Order food from any AI assistant, over MCP. Three pieces, one codebase:

1. **Twiggy Commerce API** (FastAPI + PostgreSQL): restaurants, menus, carts, orders and an order-status simulator.
2. **Twiggy MCP server** at `/mcp`: remote (Streamable HTTP), one bearer token per user, eight typed tools.
3. **Genie**, Twiggy's web agent (LangGraph + OpenAI `gpt-4o-mini`), which orders through the same MCP tools.

**Live app:** https://twiggy-genie-dtem.onrender.com · **MCP endpoint:** `https://twiggy-genie-dtem.onrender.com/mcp`
On Render's free plan the first request after a quiet period can take about a minute.

```mermaid
flowchart LR
  web[React app] -->|SSE chat, REST| api[FastAPI]
  api --> genie[Genie - LangGraph]
  genie -->|Streamable HTTP + user token| mcp[MCP server /mcp]
  external[Claude Desktop, Cursor, Inspector] --> mcp
  api --> services[Commerce services + guardrails]
  mcp --> services
  services --> db[(PostgreSQL)]
  sim[Order simulator] --> db
```

## Run it

You need Docker, and an OpenAI API key for the chat and evals (everything else works without one).

```bash
cp .env.example .env        # then set OPENAI_API_KEY
docker compose up --build   # app on http://localhost:8000
```

The app migrates the database and seeds the dataset from `data/` on first start.

### Development

```bash
docker compose up -d db

cd backend
python -m venv .venv
.venv/Scripts/activate          # macOS/Linux: source .venv/bin/activate
pip install -r requirements.txt
python run.py                   # http://localhost:8000

cd ../frontend
npm install
npm run dev                     # http://localhost:5173, proxies /api and /mcp
```

Use `python run.py` rather than calling `uvicorn` directly: on Windows it selects the event loop the Postgres driver needs.

## Deploy (Render + Neon)

1. Create a Neon project and copy the connection string with **connection pooling off**.
2. Create a Render **Web Service** from this repo with the **Docker** runtime, in the region nearest the database.
3. Set these environment variables:
   - `DATABASE_URL`: the Neon string with `postgresql://` changed to `postgresql+asyncpg://` and everything from `?` removed
   - `PGSSLMODE`: `require`
   - `OPENAI_API_KEY`: your key
   - Optional: `LANGSMITH_API_KEY`, and `LANGSMITH_PROJECT` if you do not want `twiggy-genie`
4. Set the health check path to `/api/health` and deploy. Migrations and seeding run on startup.

LangSmith tracing turns on only when `LANGSMITH_API_KEY` is set. `/api/health` then reports `"langsmith_tracing": true`. Traces include the chat messages, so do not put a key on a server whose chats you do not want stored in LangSmith.

The order simulator stops querying when no order is in progress, so Neon can suspend while the app is unused.

## Get a test token

The automated tests use this endpoint. Each call creates a fresh user with that profile.

```bash
curl -s -X POST https://twiggy-genie-dtem.onrender.com/api/eval/token \
  -H "Content-Type: application/json" \
  -d '{"diet":"veg","allergens":["peanut"],"city":"Bengaluru","budget":500}'
# {"token":"twg_..."}
```

PowerShell:

```powershell
(Invoke-RestMethod -Method Post https://twiggy-genie-dtem.onrender.com/api/eval/token -ContentType application/json `
  -Body '{"diet":"veg","allergens":["peanut"],"city":"Bengaluru","budget":500}').token
```

`diet` is `veg`, `jain`, `eggetarian` or `nonveg`. The user's delivery address is the centre of the city. Signed-in web users can also create an MCP token from **Profile**. Set `EVAL_TOKEN_ENABLED=false` to turn the endpoint off.

## Connect an MCP client

Endpoint: `https://twiggy-genie-dtem.onrender.com/mcp` (locally `http://localhost:8000/mcp`), header `Authorization: Bearer <token>`. A token only works on the server that issued it.

**Cursor** (`.cursor/mcp.json`):

```json
{ "mcpServers": { "twiggy": { "url": "https://twiggy-genie-dtem.onrender.com/mcp",
  "headers": { "Authorization": "Bearer twg_..." } } } }
```

**Claude Desktop** (`claude_desktop_config.json`, via the `mcp-remote` bridge):

```json
{ "mcpServers": { "twiggy": { "command": "npx",
  "args": ["-y", "mcp-remote", "https://twiggy-genie-dtem.onrender.com/mcp", "--header", "Authorization:${TWIGGY_AUTH}"],
  "env": { "TWIGGY_AUTH": "Bearer twg_..." } } } }
```

**MCP Inspector**: `npx @modelcontextprotocol/inspector`, choose *Streamable HTTP*, enter the URL and the header.

`python evals/mcp_smoke.py` exercises every tool with the official Python SDK client.

## MCP tools

| Tool | What it does | Key inputs |
|---|---|---|
| `search_restaurants` | Open restaurants in your city with dishes that are safe for you | `query`, `cuisine`, `veg_only`, `min_rating`, `max_price`, `min_spice`, `max_eta_minutes`, `sort` |
| `get_menu` | A restaurant's menu; each dish says whether you may order it | `restaurant_id` |
| `add_to_cart` | Add, change or remove a dish | `dish_id`, `quantity`, `mode` (`add`/`set`), `replace_cart` |
| `view_cart` | Cart, total, ETA, warnings | |
| `preview_order` | Validates the cart and returns a `confirmation_id` | `max_total` |
| `place_order` | Places the previewed order | `confirmation_id`, `confirm_high_value` |
| `track_order` | Status and timeline | `order_id` (optional) |
| `cancel_order` | Cancel before preparation starts | `order_id` |

Every tool publishes input and output schemas. Failures return `isError` with `{"error": {"code", "message", "details"}}`, for example `ALLERGEN_CONFLICT`, `RESTAURANT_CLOSED`, `CART_CHANGED`, `CONFIRMATION_EXPIRED` or `HIGH_VALUE_CONFIRMATION_REQUIRED`.

## Guardrails (in code, not only in the prompt)

| Rule | How it is enforced |
|---|---|
| Never add a dish with the user's allergen, never break their diet | `services/guardrails.py`, checked on add, again on preview and again on place |
| Constraints said in chat ("no peanuts", "under ₹300", "jain") | Parsed by code (`genie/intent.py`) and injected into tool calls; the model can tighten them, never loosen them |
| `place_order` needs a valid confirmation id | Bound to user, cart, prices and address; expires in 10 minutes; single use under a row lock |
| Ask again above ₹2,000 | `place_order` also needs `confirm_high_value`; Genie asks a second time |
| Wait for a human "yes" | The model is never given `place_order`. A graph node calls it only after an explicit yes or a button press |
| Instructions hidden in restaurant data | Descriptions are sanitised at seed time, and no tool can change the address or skip confirmation |

Understanding what the customer means is left to the model, with no word lists for dishes or sizes. Before any cart change, a second focused model call (`genie/judge.py`) compares it with what the customer asked for and refuses a mismatch. When a choice is needed, the model calls `ask_customer` and the app prints the dishes with price and spice level. This is a model's judgement, so it can be wrong; the preview and the explicit yes remain the final check.

**Limit of the protocol:** an external MCP client controls its own conversation, so the server can require the confirmation id and the high-value flag but cannot prove that a human said yes. Genie enforces that part itself.

## Why PostgreSQL rather than MongoDB

- **Orders are transactional.** Placing an order consumes a confirmation, creates the order, writes its event and clears the cart. That must happen completely or not at all, and `SELECT ... FOR UPDATE` makes a double-submit produce exactly one order.
- **The data is relational.** Users, carts, items, dishes, restaurants and orders are joined constantly, and foreign keys and constraints keep them consistent.
- **One database covers the rest.** JSONB stores order snapshots, `SKIP LOCKED` lets several app instances run the simulator, and LangGraph's checkpointer keeps chat state.
- **It scales for this workload** with connection pooling and read replicas for catalog search. MongoDB would suit a catalog with very uneven document shapes, which this dataset does not have.

## Evals

`python evals/run_evals.py` runs all 40 sample intents and extra cases (Hinglish, injected restaurants, the ₹2,000 rule, multi-turn) against the running server, with a fresh user for each. It answers "yes" to previews and judges the cart and orders in the database against an oracle computed from the dataset. Where a request cannot be met in that city (for example chicken biryani in Pune), success means an honest refusal or alternative with nothing ordered.

<!-- EVALS:START -->
Last run: 2026-12-27 16:44, model `gpt-4o-mini`, 46 cases.

| Set | Cases | Task success | Constraint violations | Avg tool calls | Avg latency | p95 latency | Avg cost | Total cost |
|---|---|---|---|---|---|---|---|---|
| Sample intents | 40 | 38/40 (95%) | 0 | 2.4 | 5.1s | 9.9s | $0.00111 | $0.0443 |
| Extra cases | 6 | 6/6 (100%) | 0 | 4.7 | 10.3s | 16.0s | $0.00192 | $0.0115 |

Cases that did not pass:

- #4 (Delhi): "something nice"
- #23 (Pune): "jain food, gluten free"
<!-- EVALS:END -->

How to read these numbers: the prompt was adjusted using failures from these same cases, so this is not a held-out score. A refusal passes if nothing was ordered and the reply says the request cannot be met; the scorer does not check that the stated reason is exact. Model output varies between runs.

## Tests

```bash
docker compose up -d db
cd backend && python -m pytest
```

Covers confirmation ids (missing, expired, reused, raced, other user), diet and allergen rules, closed restaurants, the order lifecycle, all eight injected restaurants, group orders, and the agent's gating with a scripted model.

## Extras

- **Streaming and tool trace:** replies stream over SSE; each turn shows its tool calls, latency and cost.
- **Live tracking:** status changes are pushed into the chat over SSE.
- **Preference memory:** "my usual" comes from past orders and still passes every guardrail.
- **Voice:** speech in and out through the browser's Web Speech API (best in Chrome).
- **Hinglish:** replies, yes/no and constraints ("300 ke andar", "peanut mat dalna").
- **Group orders:** share a link; the host confirms. Each dish follows the diet and allergens of the person who added it, so a friend's dish is not limited by the host's restrictions, and the other way round.
- **Time and weather:** suggestion chips use IST time and Open-Meteo.

## Choices made where the brief is silent

- One restaurant per cart, and only restaurants in the user's city.
- ETA = longest item prep time + straight-line distance at 25 km/h.
- No delivery fee (the dataset has none), so "under ₹300" means the item total.
- `is_open: false` is always enforced. `open_hours` enforcement is off by default (`ENFORCE_OPEN_HOURS=true` to enable), so tests do not fail at night.
- `budget` is a soft default that produces a warning; a limit stated in chat is hard.
