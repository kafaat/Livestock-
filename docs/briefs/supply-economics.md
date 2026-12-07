# Task 2 — Supply, authenticated event delivery and Economics

Read this first; it is your exact requirements. Read AGENTS.md and the Global
Constraints/shared contracts in docs/IMPLEMENTATION_PLAN_v6.md. Baseline 5e2df3b,
plan a7b1183f. Existing Operations is the stock writer, now supply-service.

## Ownership

Only services/operations/**, services/economics/**, common/outbox.py,
tests/test_supply_v6.py, tests/test_economics_v6.py, tests/test_outbox_v6.py,
docs/SUPPLY_ECONOMICS_v6_AR.md. Existing test_operations.py only for a necessary
additive expectation; never weaken its valuation/reversal/concurrency invariants.
No other common files, runtime, CLI or frontend edits. No commits or subagents.
Evidence outside source in ../livestock-evidence/supply-economics/.

## Shared outbox first

Implement the exact common/outbox.py interface in the plan and tell Core when
it is ready. `domain_outbox` is per owner's DB. Persist immutable envelope,
delivery attempts, acknowledged_at and last bounded failure status separately.
Event contents cannot be changed by an HTTP client. Caller scope comes from
current authorization. Dispatch the stored envelope only. Do not mark delivered
on timeout, malformed/mismatched ack, 5xx or missing consumer persistence.

Economics ingest is machine-authenticated: per-producer HMAC secret files,
timestamp freshness on the HTTP attempt, canonical byte signature and exact
allowed producer. Envelope ID deduplication and payload hash bind effects in
one consumer transaction; conflicting same-ID contents fail. Different tenant
cannot supply authority. Public user routes never accept a service key or
permit arbitrary projection inserts. Valid old event redelivery remains safe.
No database from another service is opened by the consumer or publisher.
Network targets are fixed trusted runtime configuration, no caller URLs or
redirects. Bounded timeout and body, no secret logging. Consumer ack includes
exact event_id/hash, receipt and replay marker. HTTP delivery tests must prove
lost response/retry and no double projection after commit.

## Supply responsibilities

Preserve old feed-lot, issue, void, and cost-summary contracts. Opening receipt
and its consumption valuation remain facts committed with stock movement,
audit, idempotency and outbox. Economics displays confirmed facts only. Keep
the old outbox data/history; migrate/backfill exact old committed facts once,
with deterministic event IDs and no phantom new stock or finance entries.

Add immutable ration versions (species/activity/components/units/analysis/source,
approval actor and state). Editing creates a new version, historical feeding
references the old one. Wrong species or unapproved/unsupported policy rejected.
No inferred nutritional recommendation or guessed dry-matter analysis.
Add feeding evidence that distinguishes planned, provided, leftover and waste;
consumption is computable only from adequate explicit measurements and units.
Group feeding uses the Core API's historical membership/count snapshot with
source/version/as_of; missing/incomplete counts => no fabricated per-head metric.
Keep supply movement and returned/reversed quantities exact, support explicit
return/waste/adjustment with reason and expected version; reject overdraft.

## Economics service

Factory `services.economics.app.create_app(db_path, access_client, *, ...)`.
Own DB, /health/live and /health/ready. Protected reports under
/v1/farms/{farm_id}/... require economics.read; writes economics.write.
Expose currency-separated acquisition versus feed expense, per-source sequence
or coverage/lag and last confirmed event; unknown/stale projection explicitly
marked. Never claim immediate consistency or add acquisition and consumption
into a double-counted total. No currency conversion.
Record explicit sale/invoice/reference and actual collection separately with
immutable history, idempotency and reversal/correction rules. An invoice is not
cash collected. Display financial ledger owner (local operational facts vs
external ERP reference); do not duplicate an authoritative external ledger.
Mixed-species reports keep species/activity denominators separate; safe totals
only for matching unit/currency/measurement kind. Unknown input => unknown KPI.

## Integration and tests

Explicit principal= on domain DB connections/transactions; Runtime owner adds
PostgreSQL support. Publish migration SQL and configuration names early so the
runtime owner can wire Docker/native launch. New factory kwargs optional where
they extend v5. Root owns permissions/public gateway/Arabic frontend.
Document exact endpoint schemas and examples for those integrations.

Behavioral RED→GREEN tests: original stock conservation/valuation, migration
of v5 outbox, ration versions/species, missing consumption/DM, group count
source, authentic/malformed/expired/replayed/conflicting event ingest, outage
and retry/duplicate projection, tenant isolation/current permissions, invoice
vs collection, stale/empty report, all three species and currencies.
Real SQLite files and native HTTP supplement where feasible. Do not claim
PostgreSQL, browser, Docker or field acceptance from unit doubles.
Write ../livestock-evidence/supply-economics/IMPLEMENTER_REPORT.md/json with
owned changes, tests/commands/hashes, routes/settings and explicit remaining gaps.

