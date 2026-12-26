# Dispatch design and walkthrough

```mermaid
flowchart TD
  C[Customer] --> API[Order API]
  R[Restaurant] --> API
  P[Payment provider] --> H[Signed webhook]
  H --> DB[(SQLite WAL)]
  API --> DB
  API --> Q[Durable jobs table]
  Q --> W[Dispatch worker]
  D[Rider] --> GPS[Location ingestion]
  GPS --> G[R*Tree and latest fix]
  G --> W
  W --> O[Offer reservations]
  D --> A[Accept transaction]
  O --> A
  A --> DB
  DB --> S[SSE snapshots]
  S --> C
  DB --> T[Support tools]
  T --> C
```

The jobs, reservations and spatial index live in the same database. Every request uses a thread-local connection. The dispatch thread runs independently of HTTP. There is no call to nearest() in an HTTP handler.

## Tables and invariants

| Table | Key | Purpose |
| --- | --- | --- |
| actors | integer key, unique public ID | Role, capacity, restaurant/customer coordinates or latest fix and server receipt time |
| geo | actor integer key | R*Tree point bounding boxes for riders who have pinged |
| orders | public ID, unique customer and idempotency key | One rider reference, state, paid flag, amount, destination, normalized request and timestamps |
| payments | unique event ID and unique order ID | Durable deduplication |
| jobs | order ID, indexed due time | Retry until assignment or cancellation |
| offers | offer ID, partial unique order index | One open or winning offer, historical attempts and expiry |

### How two riders are prevented from winning

READY and queue insertion commit together. A worker takes BEGIN IMMEDIATE before reading due jobs. It processes at most 12 per transaction. It filters a 5 km box through the spatial index, checks exact Haversine distance and discards stale riders and full loads. Each active READY or PICKED_UP assignment and each unexpired open offer consumes a slot. The closest untried eligible rider wins the reservation. IDs break distance ties. After all have been tried, oldest attempt wins priority. No candidate means retry in one second.

Acceptance obtains the same write lock, checks rider identity, expiry, freshness and active count, then conditionally updates one unassigned READY row. The offer becomes won and the job is deleted in that transaction. Parallel retries see a closed offer. For example, twenty accepts for one offer yield one success and nineteen conflicts. With capacity two, a rider carrying one order with one pending offer cannot receive a third. Delivery or cancellation releases the active slot because load is derived from current rows.

### What if the worker crashes or acceptance is late?

An uncommitted transaction rolls back. A committed job survives process restart. The worker scans due jobs every 100 ms while idle. Offers expire at server time greater than or equal to their deadline even if the worker is behind. Accept after 30 seconds returns 409. An expired offer cannot be revived by a subsequent ping. The next eligible rider gets a different ID. A rider going offline after accepting stops producing live coordinates. About once per second the worker checks up to 12 READY assignments with GPS age of at least 60 seconds. It rechecks under BEGIN IMMEDIATE, expires the winning offer, clears the rider and restores the job atomically. If pickup committed first, recovery skips it. If recovery committed first, the old rider loses permission to pick up. A physical handoff requires confirmed pickup in the app. After pickup a stale location needs operational intervention.

### How location writes scale

One ping overwrites one actor and one spatial entry atomically. At 100 riders sending every five seconds this is about 20 pings/s. Space for positions grows with riders, independent of trip duration. The freshness cutoff is evaluated on reads, so no cleanup timer is needed. A fix aged 59 seconds qualifies and one aged 60 seconds does not. Candidate scoring grows with the local density of riders. Offline entries remain indexed.

SQLite WAL allows readers during writes but serializes writers. Use one local disk and one application process. NORMAL synchronous mode trades possible loss of recent writes on power failure for throughput. For larger fleets benchmark peak writes first. A migration could use PostgreSQL row locks and PostGIS, separate location ingestion and publish changes through a transactional outbox. Historical orders and offers need a retention policy. The synthetic run does not certify sustained 50,000-order days.

### Tracking and support

SSE sends the initial authorized snapshot, checks every 400 ms, emits changes and sends 15-second keepalives. Fast consecutive transitions may collapse into one snapshot. This is a current-state feed without historical replay. Polling costs approximately 2.5 snapshot reads per second per connected viewer. At high fan-out use per-order subscriptions and shared events.

Before pickup the path is rider to restaurant plus restaurant to drop-off with 90 seconds handling. After pickup only rider to destination remains. ETA uses 1.25 times straight-line distance at 24 km/h. There is no traffic feed. No fresh position means null ETA.

A small multinomial Naive Bayes model scores English tracking and delay terms. get_order_status enforces ownership before returning live data. classify_delay maps evidence to an operational stage such as PAYMENT_PENDING or STALE_LOCATION. The answer renders only returned facts. When the customer omits the ID, find_active_order requires a single active order. Unknown questions get a scope message and a snapshot. The tool trace records functions executed for this request. No promised time, traffic incident or restaurant cause is inferred. This model has a small vocabulary and no measured general-language accuracy. The brief did not supply exact support tool names.

## Demand and shared trips

The default pickup radius is 5 km. The worker checks for at least ten unreserved orders that have waited three seconds across the city. In that case, orders at least three seconds old qualify for an 8 km search. Distance ordering and capacity checks still apply. Once the backlog clears, the normal search radius applies again. This is a citywide heuristic. It does not infer road congestion or change prices.

GET /api/riders/{id}/route derives trips from the signed-in rider's active orders. For each oldest unpaired order, choose the closest compatible delivery within 1 km of its destination, from the same restaurant and at the same stage. Visit the nearer destination from the shop first, which minimizes the straight-line two-stop path. Orders at different stages remain separate until both are picked up. Route grouping is advisory. It never accepts on the rider's behalf or adds capacity. The customer ETA remains a single-order estimate and excludes the second stop's handling time.
