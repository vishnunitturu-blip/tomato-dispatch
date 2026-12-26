# Tomato Dispatch - Development Progress

## December 22, 2026

### Verified
- FastAPI backend starts successfully.
- Swagger documentation works.
- JWT authentication and role authorization tested.
- Restaurant, customer and rider accounts created.
- Order creation tested successfully.
- Signed payment webhook returned HTTP 200.
- Payment status updated to paid.
- Rider offers endpoint responds successfully.

### Pending
- Restaurant ACCEPTED and READY transitions.
- Automatic rider dispatch.
- Rider offer acceptance.
- Live location tracking.
- End-to-end tests and deployment.

## December 23, 2026

Automated verification covered the earlier pending order transitions, rider selection and acceptance, the 30-second timeout, the 60-second offline rule and SSE updates through delivery. Nine HTTP integration tests passed locally, including checks for support access, admin permissions and per-user throttling. New coverage verifies route pairing, cross-rider access denial, cancellation removing a stop and the surge search radius. Live deployment requires a separate external check.

Codex implemented the routing and surge changes and ran the automated checks. The rider route is advisory and the customer ETA uses a single destination.

The updated local workload completed 300 deliveries with 100 riders in 18.73 seconds. Peak concurrent load was two per rider with zero duplicate winners. This run used simulated travel and loopback HTTP. Codex added a Render demo Blueprint and a separate GitHub Actions job that builds the Docker image, runs the full demo and checks that a restart of the same container preserves a delivery.

## December 26, 2026

Codex reproduced the silent rider issue, added recovery before pickup and tested that recovery leaves picked-up food with its assigned rider. Support now records actual tool calls and handles ambiguous orders. The local 300-order run with 100 riders took 19.08 seconds with peak load two and zero duplicate winners. This is a separate run from December 23. The local demo also verified payment, tracking, support and delivery.
