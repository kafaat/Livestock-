# v5 implementation contract — 7 December 2026

This is a new, independent implementation slice following the frozen v4 proposal.
The immutable predecessor is ../recovered_v4/bundle. Never edit it.

## Scope and stack

Tested runtime: Python 3.12 / FastAPI / Pydantic 2 / HTTPX; Python sqlite3 with a separate
database per service for the local edition. No new framework dependency is
needed. Each service runs independently under Uvicorn. A shared Dockerfile builds
four service-specific images; deployment/compose.yaml wires them together.
Native PostgreSQL/RLS, OIDC federation, device ingest, clinical decisions,
and the Sahool connector remain separate acceptance gates. Do not claim them.
No references/imports to Sahool or the upstream ERP applications.

Services in this slice: access, herd, operations, web BFF. Native local accounts
and opaque revocable sessions implement standalone login; OIDC remains an
explicit adapter gap, not an implemented feature. Business services resolve the
current principal and farm membership from access on every protected request.
The BFF keeps the bearer token in an HttpOnly cookie and enforces CSRF on writes.

## Ownership

Root owns common/, services/access/, services/web/app.py, deployment, integration
tests, docs and packaging. Herd agent owns services/herd/ and tests/test_herd.py.
Operations agent owns services/operations/ and tests/test_operations.py.
Frontend agent owns services/web/static/ and tests/frontend/ only.
Agents may read other files but must ask root before changing another owner's file.

## Shared interface (root supplies common/)

`from common.api import DomainError, install_errors, require_key, bearer_token`
DomainError(status:int, code:str, message:str, details:dict|None=None).
Errors: {"error":{"code":"...","message":"...","details":{...}}}.
install_errors(app) also normalizes Pydantic request errors to this envelope.
require_key(request) returns a validated Idempotency-Key header (8..128 safe ASCII).
bearer_token(request) returns the bearer value, raises 401 if absent/malformed.

`from common.auth import Principal, AccessClient`
Principal is an immutable dataclass with actor_id, tenant_id, farm_id, role.
`await access.authorize(token, farm_id, permission) -> Principal`.
Permissions: herd.read, herd.write, operations.read, operations.write.
Roles: owner/manager can all, operator can all domain reads/writes,
viewer domain reads only. Membership and session state checked on every call.
Never accept tenant/actor from request JSON. Lists are always scoped by both
tenant_id and farm_id from Principal, including parent and target lookups.

`from common.db import Database, canonical_json, fingerprint, now_utc`
Database(path) has .connect() -> sqlite3 connection (row_factory Row,
foreign_keys on, busy_timeout), .initialize(sql:str), .transaction() context
manager with BEGIN IMMEDIATE/commit/rollback. No shared domain database.
canonical_json(value) returns stable JSON string; fingerprint(value) SHA256.
now_utc() -> timezone-aware ISO8601 string.

Every create request requires Idempotency-Key. Atomically save request hash,
result and effect in one transaction. Replays same actor/farm/endpoint/key and
same content return the original result, different content gives 409.
Reauthorize before replay. Do not run current mutable preconditions before
checking an already completed idempotency request. Never silently change payload.
Use integer scaled values / Decimal strings for weights, stock and money.
Every input model forbids extras. Explicit missing/null/zero distinctions.
Responses use decimal strings. Audit original facts; no destructive event edits.
No credentials, personal data or database files in source/evidence packages.

## Herd API

create_app(db_path, access_client) -> FastAPI; may accept keyword-only clock.
GET /health/live and /health/ready (own database schema readiness).
GET /v1/farms/{farm_id}/animals -> {items:[Animal]}
POST same -> Animal (201; replay 200).
Input {tag, species:cattle|sheep|goat, sex:female|male|unknown, breed:null|string,
birth:{mode:known,date:YYYY-MM-DD}|{mode:estimated,minimum_days:int,
maximum_days:int,as_of:YYYY-MM-DD,source:string}|{mode:unknown},
dam_id:null|uuid, sire_id:null|uuid}. tag trimmed/normalized and unique per farm;
parents must exist in the same tenant/farm/species, with correct known sex;
reject future birth and invalid age range. Do not fabricate unknown birth.
Animal includes id, farm_id, all input fields, recorded_at, recorded_by, version.
GET /v1/farms/{farm_id}/animals/{id} -> Animal (404 for another scope).

GET/POST /v1/farms/{farm_id}/animals/{id}/weights -> {items:[Weight]} / Weight.
Input {quantity:decimal-string, unit:kg|g, observed_at:offset-ISO8601,
method:string, source:string}. Individual only in v5. Positive finite quantity;
timezone required; future/before-birth observations rejected. Store exact
normalized quantity_kg string, original unit/quantity and actor/time; append-only.
No implied group/sample weights or computed growth from invalid chronology.

Groups and group measurements are outside this first implementation unless
root adds a separately agreed contract. UI must not imply they are implemented.

## Operations API

create_app(db_path, access_client, herd_client) -> FastAPI.
Root supplies `common.clients.HerdClient` with async
`get_animal(token, farm_id, animal_id) -> dict` performing the real Herd API read.
GET /health/live and /health/ready.
GET/POST /v1/farms/{farm_id}/feed-lots -> {items:[FeedLot]} / FeedLot.
Input {name, quantity:decimal-string, unit:kg|g, total_cost:decimal-string,
currency:SAR|YER|USD|EUR|AED|QAR, received_at:offset-ISO8601}.
Only these explicitly supported two-decimal currencies are accepted in v5.
Other ISO exponents and FX conversion are not implemented; unsupported codes
must be rejected rather than silently assigned a two-decimal monetary policy.
Opening receipt creates quantity and acquisition cost, not consumption expense.
FeedLot includes id, name, opening_quantity_kg, remaining_quantity_kg,
total_cost, remaining_cost, currency, received_at, recorded_at, version.

GET/POST /v1/farms/{farm_id}/feed-issues -> {items:[FeedIssue]} / FeedIssue.
Input {lot_id, animal_id, quantity:decimal-string, unit:kg|g,
occurred_at:offset-ISO8601, note:null|string}.
Validate the animal by HerdClient, and stock/lot scope under the transaction.
Atomic stock decrement + issue + consumption cost + idempotency + outbox/audit.
Consumed is not inferred; this records issue only. Positive exact quantities;
no overdraft; reject predating receipt or animal birth; timestamp required.
Issue includes id, animal_id, lot_id, quantity_kg, cost, currency, state,
version, occurred_at, recorded_at, recorded_by, note.

POST /v1/farms/{farm_id}/feed-issues/{id}/void -> updated FeedIssue.
Input {expected_version:int, reason:string}; own Idempotency-Key; authorize;
reverse exact original quantity/cost atomically, create immutable reversal audit,
change issue state/version. Wrong version or second distinct void ->409.
The original issue remains queryable. No destructive deletes or silent drafts.
GET /v1/farms/{farm_id}/cost-summary -> {by_currency:[{currency,
acquisition_cost, feed_expense}], ...}. Do not add purchases and expense together.

No clinical advice, ration optimization, milk, group feeding or FX conversion
in this slice. Explicitly document these gaps instead of adding empty endpoints.

## Access and BFF contract

Access create_app(db_path) and CLI bootstrap creates local tenant/farm/owner,
password read from secret file, no default password. Additional synthetic
accounts via test-only provisioning functions (not HTTP bypass).
POST /v1/login {username,password} -> {access_token,csrf_token,expires_at,user}.
GET /v1/session bearer -> {user,farms:[{id,name,role}],csrf_token,expires_at}.
POST /v1/logout bearer ->204; POST /v1/authorize bearer {farm_id,permission}
-> principal. Sessions opaque, hashed at rest, expiring, revoked on logout;
password hashes use a standard salted KDF. Authentication fails closed.

BFF serves static same-origin / and /static/*.
POST /api/login {username,password} -> session response (sets HttpOnly cookie;
token never returned to browser JSON). GET /api/session -> session or401.
POST /api/logout requires X-CSRF-Token ->204 (clears session).
GET /api/farms/{farm_id}/animals and nested weights proxy Herd.
GET/POST /api/farms/{farm_id}/feed-lots,feed-issues and nested /void proxy Ops.
GET /api/farms/{farm_id}/cost-summary proxy Ops.
All BFF mutations except login require X-CSRF-Token matching current session,
Idempotency-Key for domain creates/void. Same-origin checked; no wildcard proxy.
Response bodies/errors/statuses forwarded with bounded timeouts. No fake success.

## Frontend

Arabic RTL, accessible labels/errors/loading/empty states, responsive desktop/mobile.
Login, farm selector, species-filtered animal list, create animal, individual
profile weights, feed lot receipt, animal feed issue, explicit void with reason
and version, currency-separated cost summary, logout.
Use actual endpoints above. Credentials only submitted to login, no localStorage
tokens. Keep pending mutation key/body on network uncertainty; no automatic replay
with a new key. Disable concurrent submission; never insert invented success data.
Dates use explicit offset timestamps; show local timezone to user.
No UI for unimplemented clinical/device/group features; list them in development docs.

## Verification

Tests are Python unittest (pytest adapter can run them later). Use actual SQLite
files and fresh app instances for persistence. In-process ASGI HTTPX transport
is allowed, but must be labeled as such, never claimed as TCP/browser/Docker.
Test negative input, cross-tenant/farm isolation, viewer denial, expired/revoked
session, idempotency replay/conflict, exact decimals, rollback and concurrent issue.
Frontend Node tests use pure modules without mocked browser acceptance claims.
Root integration verifies the real service calls via ASGI transport as one flow.
