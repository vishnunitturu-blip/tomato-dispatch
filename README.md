# Tomato Dispatch

[Live API](https://tomato-dispatch-4edt.onrender.com) · [Swagger](https://tomato-dispatch-4edt.onrender.com/docs) · [Health](https://tomato-dispatch-4edt.onrender.com/health)

Free evaluation instance. Allow about a minute for a cold start. Data is temporary. Use synthetic accounts only.

A one-city dispatch API with a durable SQLite queue, nearest-rider offers and customer SSE tracking. Python 3.12, FastAPI, PyJWT and SQLite with R*Tree. See [ARCHITECTURE.md](ARCHITECTURE.md) for the race walkthrough and limits.

## Start locally

Use a clean working directory on a local disk. On Windows PowerShell run the following from this repository.

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -r requirements.txt
$env:JWT_SECRET = python -c "import secrets;print(secrets.token_hex(32))"
$env:WEBHOOK_SECRET = python -c "import secrets;print(secrets.token_hex(32))"
$env:ENABLE_EVAL = "1"
python -m uvicorn main:app --port 8000
```

For Linux or macOS use the following.

```bash
python3.12 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt
export JWT_SECRET=$(openssl rand -hex 32) WEBHOOK_SECRET=$(openssl rand -hex 32) ENABLE_EVAL=1
python -m uvicorn main:app --port 8000
```

Open [Swagger](http://127.0.0.1:8000/docs). GET /health checks worker liveness and database access. GET /openapi.json serves the schema. Environment variables are read from the process. Docker Compose reads .env.

## Test logins and an end-to-end example

No shared passwords. POST /api/eval/actors with the following body on an isolated evaluation server.

```json
{"riders":2,"restaurants":1,"customers":1,"near":{"lat":13.05,"lng":80.24},"rider_capacity":2}
```

Use the token in customers[0], restaurants[0] or riders[0] with Swagger Authorize. Switch tokens as the actor changes. For curl send Authorization: Bearer TOKEN. Tokens last 24 hours. Operators with access to the server environment can run python security.py privately for an admin JWT. Never share its output. New riders must ping before dispatch.

The seed endpoint issues customer, rider and restaurant tokens only. To test admin access locally, run `python security.py` in a terminal using the same JWT_SECRET as your local server and paste the resulting token into Swagger Authorize on localhost. Public admin credentials would allow access to other users' orders.

Support accepts a question alone for a customer with exactly one active order. Include order_id when there are several orders, when asking about a closed order or when using another role. Admins can inspect the delay_reason field using the same support endpoint. Cancellation and refund requests are outside the support tool's scope.

After 60 seconds of rider silence the worker releases a READY assignment and requeues it on the next recovery scan. PICKED_UP orders stay assigned. Confirm pickup online before handing over food.

| Step | Request | Actor and body |
| --- | --- | --- |
| 1 | POST /api/riders/{id}/location | Rider every 5 s, `{"lat":13.051,"lng":80.241}` |
| 2 | POST /api/orders | Customer with Idempotency-Key header, `{"restaurant_id":"SHOP_ID","items":[{"name":"Dosa","qty":2,"unit_price":5000}],"delivery_location":{"lat":13.06,"lng":80.25}}` |
| 3 | POST /api/payments/webhook | Mock provider signs exact bytes as shown below |
| 4 | POST /api/orders/{id}/status | Owning restaurant sends `{"status":"ACCEPTED"}`, then `{"status":"READY"}` |
| 5 | GET /api/riders/{id}/offers | Rider polls for offers containing offer_id and order_id |
| 6 | POST /api/riders/{id}/offers/{offerId}/accept | Offered rider, empty body. Assignment keeps status READY |
| 7 | GET /api/orders/{id}/track | Customer streams snapshots. Use curl -N with the bearer header |
| 8 | POST /api/orders/{id}/status | Assigned rider sends PICKED_UP then DELIVERED in the same JSON format |
| 9 | GET /api/orders/{id} | Customer, owning restaurant, assigned rider or admin |
| 10 | POST /api/support/ask | Authorized reader, `{"order_id":"ORDER_ID","question":"Why is it late?"}` or “Where is my order?” |

Amounts are positive integers in minor units. A total of 10000 means ₹100.00. A second valid body is `{"restaurant_id":"SHOP_ID","total":10000}`. Delivery defaults to the customer's seed point. Prices are supplied by the mock client. Production needs a trusted menu. A repeated customer/key/body returns the same order with current state. A changed body returns 409.

Webhook example body is `{"id":"evt_1","type":"payment.succeeded","data":{"order_id":"ORDER_ID","amount":10000}}`. X-Signature is t=UNIX_SECONDS,v1=HEX. Compute HMAC-SHA256 over ASCII timestamp, a dot and the unchanged body bytes with WEBHOOK_SECRET. See signed() in simulate.py. A matching payment unlocks restaurant acceptance. Five-minute skew limit. Duplicate event IDs or second payments return 409 without changing state.

Customers may cancel PLACED orders. Restaurants and admins may cancel through READY. Send CANCELLED to the status endpoint. Pickup closes cancellation. Refunds are outside this mock. Admin can perform legal transitions with payment and assignment constraints intact.

Errors use `{"error":{"code":409,"message":"offer_closed"}}`. SSE sends data lines with JSON including status, rider_location, rider_id and eta_seconds. Null ETA indicates insufficient data or cancellation. Terminal deliveries return zero. A stream closes on terminal state or JWT expiry. Reconnect for current state. Use fetch streaming or curl because native EventSource cannot set a bearer header.

## Dispatch under load

GET /api/riders/{id}/route returns the authenticated rider's trips, grouped by restaurant and pickup stage. Two destinations within 1 km can share a route. The first stop is the one closer to the restaurant. A cancellation or delivery removes the corresponding stop on the next read. The worker widens its search from 5 to 8 km for orders waiting at least three seconds when ten or more such orders have no active reservation. Both limits use straight-line distance.

## Verification

Run `python -m unittest -v` with dependencies installed. Tests launch an isolated temporary server and wait through actual 30 s and 60 s thresholds. For smoke and load tests use a fresh server per run. In a second shell activate the same virtual environment and supply the same WEBHOOK_SECRET securely. BASE_URL defaults to http://127.0.0.1:8000. No JWT signing key is needed by the simulator.

```bash
python demo.py
python simulate.py
python simulate.py 300
```

The demo checks a complete order and SSE. The simulator seeds 100 moving riders and 200 orders by default. It simulates delivery after six seconds, checks winner uniqueness and peak concurrent load, and fails after 120 seconds. Use separate databases because earlier online riders can reserve new offers for 60 seconds. The December 26 local 300-order run took 19.08 seconds with peak 2 and zero duplicate winners. This measures synthetic loopback traffic only.

## Deployment

Use one always-on Docker host with persistent local storage and HTTPS. Copy .env.example to .env, generate a private 32-byte or longer JWT_SECRET, and set WEBHOOK_SECRET to the exact evaluation value in the brief via the host's secret settings. Keep ENABLE_EVAL=1 for grading only. Never put secrets in Git. On a VPS use `docker compose up -d --build`. Compose binds loopback port 8000 and persists /data. A minimal Caddy configuration follows.

```
your-domain.example {
    reverse_proxy 127.0.0.1:8000 {
        flush_interval -1
    }
}
```

Replace the hostname with an actual DNS name. For a managed Docker service mount a writable volume at /data for UID 10001 and expose the assigned PORT. Disable sleep and response buffering. Keep one replica. Check /docs and /health in a private window, then run demo.py from outside against the HTTPS BASE_URL. Restart and verify an existing order remains readable. Monitor through 31 January 2027. Use synthetic data only. The public seed endpoint and known test payment key make this environment unsuitable for real commerce.

## Feature status and AI usage

Implemented M1–M6, local intent classification with read-only tools for M7, race checks, simulator and process-local rate limits (120 GPS updates per rider, 60 support calls per user and 60 seed calls globally per rolling minute). Demand-aware radius expansion and two-order trip planning are enabled. There is no surge pricing, external LLM or frontend. See architecture for operational limitations.

OpenAI Codex generated the implementation, tests, simulator, deployment configuration and documentation from the challenge brief. Codex ran the local checks and corrected a foreign-key error during integration. Codex also deployed the free demo and updated rider recovery and support after review. Human code review and external evaluation remain separate steps.

### Render demo

[Deploy the Blueprint on Render](https://render.com/deploy?repo=https://github.com/vishnunitturu-blip/tomato-dispatch). Set WEBHOOK_SECRET in the private setup prompt using the exact mock value in the challenge. The Blueprint generates an independent JWT secret. It requests one free Docker service in Singapore. Inspect the price before deploying. For the dashboard's public Git URL flow, copy the same settings from render.yaml and generate a random JWT_SECRET using Render's Generate button.

The [free instance](https://render.com/docs/free) can take about a minute to wake after 15 idle minutes. SQLite data is lost on sleep, redeploy or restart. Create fresh actors after wake-up. This configuration is for short demonstrations. For uninterrupted evaluations use the persistent deployment above.

To check a remote server from Windows, keep WEBHOOK_SECRET in the current terminal environment and run the commands below. The first request allows time for startup. Use only synthetic test data. The demo creates a real test order, signs a webhook, observes SSE, calls support and verifies delivery.

```powershell
$env:BASE_URL = "https://YOUR-SERVICE.onrender.com"
Invoke-RestMethod "$env:BASE_URL/health" -TimeoutSec 120
.\.venv\Scripts\python.exe demo.py
```
