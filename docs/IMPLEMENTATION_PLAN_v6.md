# Livestock v6 implementation plan

## Accepted spec and recovered baseline

Follow docs/spec/livestock_standalone_application_proposal_ar.md and the exact
26-area/40-group matrices. v5 is the verified runnable baseline, not a finished
implementation of that spec. Its historical acceptance is not reused as a v6 run.
Fresh baseline: 124 Python methods / 205 separately counted subtests and 39 Node
tests passed, before v6 product changes.

## Global Constraints

- Four business owners: livestock-core, supply-service, tracking-service,
  economics-service. Access and Web are supporting services, not counted as two
  of these four. sahool-adapter is optional; standalone has no SAHOOL dependency.
- Preserve v5 APIs as compatibility routes. Herd implements livestock-core;
  Operations implements supply-service. Do not duplicate their databases.
- UUID animal identity survives identifier changes; unknown birth remains unknown.
- Farm and tenant authority comes only from the current authenticated principal.
  Every mutation has a stable client operation_id/Idempotency-Key; exact body
  replays return the original receipt and changed bodies produce a conflict.
- Stock and immutable valuation facts stay in Supply's transaction. Economics
  consumes authenticated committed facts into an idempotent read projection;
  missing/stale facts are explicit. It is not a second accounting ledger.
- No default credentials, tokens in browser storage, arbitrary proxy URLs,
  cross-service SQL, inferred diagnoses, fabricated provider ACKs, or fake tests.
- Decimal strings and explicit units; quantities/money never use binary floats.
  Measurement levels and unknown/missing values remain explicit.
- All 40 original acceptance IDs remain; acceptance is graded from actual
  evidence and prerequisites. Field pilots, device qualification and container
  execution cannot be claimed from unit tests or configuration lint.
- No remote push, merge, Railway deployment, production migration or message.

## Shared contracts and paths

Business service internals retain /v1/farms/{farm_id}/... routes. Root exposes
the proposed /v1/livestock/... public family through a bounded BFF mapper with
explicit farm_id query context and operation_id in new mutation envelopes.
Legacy /api/farms/... and direct service routes remain supported.

`common.auth.Principal(actor_id, tenant_id, farm_id, role)` is unchanged.
New permissions: tracking.read/write, economics.read/write, health.read/write,
herd.read/write and operations.read/write. Root owns their current policy.
New handlers must authorize every request and replay before mutable checks.

Database will remain compatible with v5 .connect()/.transaction(); optional
`principal=` supplies PostgreSQL tenant/farm context. Scoped domain code should
pass it explicitly, even with SQLite. Runtime owner adds support without shared
configuration changes. Initializers do not silently migrate production databases.

Outbox: supply writer owns common/outbox.py, used by Core and Supply. Store rows
in a shared-shape table named domain_outbox in EACH owning service DB, never a
shared database. `OUTBOX_SCHEMA` is appended to that service's own schema.
`append_event(con, principal, *, producer, event_type, resource_id,
aggregate_version, operation_id, payload, occurred_at, recorded_at)` writes one
immutable event envelope in the same transaction. Envelope fields: event_id,
schema_version=1, producer, event_type, tenant_id, farm_id, actor_id, resource_id,
aggregate_version, operation_id, occurred_at, recorded_at, payload.
`install_outbox_routes(app, db, access_client, *, producer, permission)` adds
GET/POST /v1/farms/{farm_id}/outbox and /outbox/dispatch as documented by its
owner. Dispatch authenticates envelopes to Economics with service-specific HMAC
keys loaded from private files; public users cannot forge publisher authority.
Outbox retries use the stored envelope, bounded timeouts, ack validation and
consumer deduplication; no deletion of unacknowledged facts.

Cross-service factory additions must be optional keyword-only parameters so
existing in-process integrations keep their contract. Inform root immediately
of exact new URLs/settings and dependencies. Credentials are never literal code.

## Work packages

1. Core domain (brief core.md): identity/history, groups and membership, lifecycle
   and births, clinical records without advice, milk measurement/disposition,
   grazing plans/tasks, outbox, attachment metadata/data boundaries, regression
   tests, schema migration with preserved old data.
2. Supply/Economics (brief supply-economics.md): shared outbox, real authenticated
   delivery and deduplicated projection, ration versions, measured feeding
   evidence, sale/collection separation, independent economics HTTP service.
3. Runtime/Data (brief runtime-data.md): portable DB abstraction and real native
   PostgreSQL isolation tests, migrations, runtime/CLI, four business services
   plus support/optional profiles, backup/restore and local lab scripts. Docker
   engine absence is not a reason to fake container acceptance.
4. Root: Access/OIDC, uniform correlation, bounded canonical BFF routes, Tracking,
   optional SAHOOL adapter, durable browser operation queue and Arabic UI flows.
5. Integration and independent review: actual native service calls and browser,
   concurrency/retry/restart/restore, service-outage boundaries, frozen source
   verification; close defects, regenerate OpenAPI and field traces, package v6.

## Preflight and rulings

| Work packages | Shared boundary | Resolution |
|---|---|---|
| Core / Supply | common/outbox.py | Supply writes it; Core consumes the exact interface above. |
| Domain / Runtime | Database optional principal, schemas | Runtime owns DB; each domain owns schema and forwards Principal explicitly. |
| Root / Runtime | factory URLs and runtime services | Runtime owns runtime.py/cli.py/deployment; root communicates optional factory kwargs. |
| Root / Domains | permissions and public/UI routes | Domain APIs remain farm scoped; root supplies gateway mappings and policy. |
| Root / Supply | authenticated economic ingestion | Supply owns protocol; root adds matching service secret settings only via runtime owner. |
| Core | existing version=1 checks vs updates | Explicit migration plus tests; never silently drop history. |
| Supply | stock/cost atomicity vs service split | Immutable stock valuation stays with Supply; projection only in Economics. |
| Runtime | PostgreSQL/RLS vs local SQLite | Both declared modes; tests state engine, role and source. No SQL-only RLS claim. |
| Root | persistent offline vs session isolation | Persist intent before send, scoped to user/tenant/farm; no stored credentials or blind replay. |
| Review | 40 end-to-end gates vs component tests | Preserve original evidence requirements; grade partial/unproven honestly. |

Ruling: the user explicitly requested parallel agents; use parallel implementers
with disjoint file ownership rather than the skill's default sequential writer
rule. Root integrates and independent reviewers assess the combined result.
Ruling: this is an isolated new repository on a feature branch, restored from an
immutable archive; no second worktree or approval pause is needed.
Ruling: preserve existing business invariants during physical service extraction;
do not replace working v5 code with another unrelated scaffold.

