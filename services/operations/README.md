# Operations service — local v5 slice

This service owns a separate SQLite database and exposes real FastAPI endpoints
for feed receipts, individual animal feed issues, explicit issue reversal and
currency-separated cost summaries. It does not read the access or Herd database.
Access decisions come from `AccessClient.authorize`; animal identity and birth
facts come from `HerdClient.get_animal`.

## Implemented API

All domain routes start with `/v1/farms/{farm_id}`. GET routes require
`operations.read`; POST routes require `operations.write`. Each mutation requires
an `Idempotency-Key`. The authenticated principal supplies tenant, actor and farm
scope; request models forbid extra fields and cannot supply authority.

| Route | Behavior |
| --- | --- |
| `GET /feed-lots` | Lists this tenant/farm's receipts and current residual stock/cost. |
| `POST /feed-lots` | Creates opening stock and acquisition cost; first result is 201, completed replay is 200. |
| `GET /feed-issues` | Lists this tenant/farm's original issues, including voided records. |
| `POST /feed-issues` | Verifies the animal through Herd, decrements scoped stock and records the allocated issue cost atomically. |
| `POST /feed-issues/{id}/void` | Requires an explicit reason and matching `expected_version`, restores the original quantity/cost exactly, and records the reversal. |
| `GET /cost-summary` | Returns acquisition cost and active issue expense as separate totals for each currency. |
| `GET /health/live` | Reports process liveness. |
| `GET /health/ready` | Checks this service's schema version and exact tables, columns, constraints, indexes and triggers. |

An issue records feed **issued** to one animal. It does not establish that the
animal consumed that feed. `feed_expense` is the recorded issue cost net of
explicit voids; the API does not infer actual consumption.

## Exact quantity and cost policy

Quantities are decimal strings converted directly to integer milligrams. `kg`
allows at most six fractional digits; `g` allows at most three. Quantities must
be positive. Monetary inputs are nonnegative decimal strings with at most two
fractional digits and are stored as integer minor units. JSON numbers, signs,
exponents, non-finite text, excess precision and leading zero forms such as
`01` are rejected. An explicit cost of `"0"` is accepted; a missing or null cost
is rejected. The maximum stored integer is `2**63 - 1`.

Receipt and issue responses expose `original_quantity` and `original_unit`
alongside normalized kilogram values. Receipts also expose
`original_total_cost`. These are the exact accepted decimal strings, including
their fractional zeros; fresh reads retain them after an issue is voided.

This local edition supports only `SAR`, `YER`, `USD`, `EUR`, `AED`, and `QAR`,
using their two-decimal monetary scale. Every other currency code is rejected,
including `OMR`, `KWD`, `BHD`, and unknown codes such as `XYZ`. A three-letter
shape alone does not establish support. Currencies are kept separate; no exchange
rate or conversion is performed.

The next issue receives a proportional share of the current remaining lot cost,
rounded half up using integer arithmetic:

```text
cost_minor = (2 * remaining_cost_minor * issue_quantity_mg
              + remaining_quantity_mg) // (2 * remaining_quantity_mg)
```

The final issue exhausts the residual cost exactly. For example, three successive
1 kg issues from 3 kg acquired for `1.00` receive `0.33`, `0.34`, and `0.33`.
This deterministic allocation is order dependent at minor-unit boundaries; there
is no floating-point or cumulative rounding loss. Each committed transition
preserves these invariants:

- Opening quantity equals remaining quantity plus the quantities of active issues.
- Original acquisition cost equals remaining cost plus the costs of active issues.
- Remaining quantity and remaining cost are nonnegative.

A void restores the issue's original integer quantity and cost, even after other
issues have changed the lot's remaining allocation pool. It never recalculates a
historical issue price. The issue's quantity, cost, original recording information
and occurrence time remain queryable. State changes from `active` version 1 to
`voided` version 2; `voided_at`, `voided_by`, and `void_reason` expose the explicit
reversal. A stale version or a second distinct void receives 409.

## Chronology and unknown birth facts

Receipt and issue timestamps require an explicit `Z` or numeric offset. Invalid
offset minutes and out-of-range dates are rejected before Python can normalize
them. Future checks and receipt-before-issue checks compare timezone-aware
instants. Known animal birth is compared with the occurrence's calendar date in
its supplied offset. Estimated birth rejects a date earlier than
`as_of - maximum_days`. Unknown birth adds no invented date bound.

## Transactions, retries and audit

Each mutation uses its own `BEGIN IMMEDIATE` transaction. Stock updates, the
issue or receipt, immutable audit event, outbox event and idempotency response are
committed together. Concurrent writers cannot both spend the same remaining
stock. Audit records cannot be updated or deleted through SQLite; the service
has no destructive event API. Outbox events are persisted locally with
`published_at = NULL`. No outbox dispatch worker or external delivery guarantee
is implemented in this slice.

An idempotency record is scoped by tenant, farm, actor, endpoint and key. The
hash covers the exact accepted request values, including the original quantity
string, unit, explicit note and timestamp spelling. Same content returns the
original response; different content returns 409. Authorization is resolved again
before any replay. A completed issue replay is checked before querying Herd or
checking current stock, and again under the write lock to handle a concurrent
first request.

The replayed response is the original response snapshot. A creation replay can
therefore show `active` even after that issue has been voided, or show the initial
lot balance after stock has been issued. A subsequent GET returns current state.
Clients must retain the original key/body when the result of a write is uncertain.

`clock` and `failure_hook` are optional internal factory injections for tests.
They are not HTTP inputs. Failure hooks run after every effect, audit, outbox and
idempotency write, immediately before commit, so tests can prove complete rollback.

## Runtime and verification boundary

Factory: `create_app(db_path, access_client, herd_client, *, clock=None,
failure_hook=None)` in `services.operations.app`.

The single supported entry point is `SERVICE=operations python -m runtime`.
It requires `DATA_DB`; upstream services use `ACCESS_URL` and `HERD_URL`.
The shared image definition is `deployment/Dockerfile`, and
`deployment/compose.yaml` wires all four independent services. The former
operations-only launcher and Dockerfile have been retired to avoid conflicting
environment contracts. See `docs/RUN_LOCAL_AR.md` and `deployment/README.md`.
Component tests below do not claim container or browser acceptance; native
transport acceptance is recorded separately in the release evidence.

Run the endpoint suite from the project root:

```bash
python -m unittest -v tests.test_operations
```

The suite uses actual FastAPI request handling, HTTPX's in-process ASGI transport,
temporary SQLite files, fresh application instances and independent worker
threads/connections for competing mutations. Access and Herd are explicit injected
doubles. Revocation, expiry and membership tests here prove the operations
service obeys the current dependency decision; they do not prove the real access
service's session implementation. The root integration suite owns that boundary.

Covered risks include exact milligram conversion, residual minor-unit allocation,
voids after intervening issues, supported currency retention and unsupported code
rejection without writes, currency isolation, tenant/farm isolation, viewer
denial, repeated authorization, replay after state changes and dependency outage,
conflicting keys, strict negative input, timestamp and birth checks, rollback at
each complete write boundary, simultaneous overdraw attempts, simultaneous
identical issue keys, simultaneous distinct voids, schema readiness, fresh-instance
persistence and integer-boundary sums exceeding SQLite's aggregate integer range.
The original-value regression additionally checks gram inputs and exact decimal
strings across create, void and fresh reads.

Clinical advice, ration optimization, milk, group feeding, growth models, device
ingest, native PostgreSQL/RLS, OIDC, Sahool and ERP integration are outside this
service's implementation and acceptance claims.
