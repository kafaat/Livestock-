# Livestock v8 continuation

Baseline: verified v7 commit `5a0f01db2f98282b01e9bd404dd0d654de8a5c93`.
The immutable v7 delivery and its evidence remain unchanged. This increment
continues the accepted 26-area proposal and all 40 original acceptance IDs.
It does not replace the original requirements with easier local criteria.

## Parallel ownership

- Core writer: explicit human follow-up from a Tracking alert or a clinical
  observation to a case, task and outcome; owner-side permissions, audit,
  idempotency, concurrency and clinical isolation; `services/herd/` and necessary
  narrow Tracking owner contract.
- Offline writer: real Chromium and six-service journeys for birth, weight,
  counted-to-identified reconciliation, dispensing and cost delivery; durable
  review of a first-send conflict without changing the original intent.
- Economics writer: a finite mixed-farm period report over real Core, Supply and
  Economics records, separated by species, activity, currency and measurement
  level, with explicit corrections, allocation provenance and missing evidence.
- Root: BFF and Arabic forms/readers, runtime wiring, permission-aware read-cache
  integration, remaining UI acceptance journeys, source contract exports,
  independent review, frozen-source portable lab and cumulative delivery.

Each writer owns a separate file set and focused tests. Root owns shared
contracts, integration and generated artifacts. Follow AGENTS.md: local-only
work, no remote writes, no speculative provider credentials or deployment,
private runtime state outside source and no changes to another writer's files.

## Required invariants

1. Follow-up is a recorded human action. A source observation is neither an
   automatic diagnosis nor a treatment recommendation. Store the validated
   source snapshot, actor, time and version with the resulting case and task.
2. Case creation and outcomes are atomic with task/clinical facts, receipts,
   audit and outbox. Reauthorize clinical reads and writes before replay, generic
   task access, sharing, attachment access and batch execution.
3. Clinical cached reads require the corresponding health permission, including
   mixed paths whose sensitivity depends on query parameters or the stored
   record. Permission revocation must not preserve a newly unauthorized cache.
4. An uncertain reply retains the same immutable intent body and key. A definite
   conflict stays reviewable after reload. A revised operation needs an explicit
   human review and a new intent; retries never invent a version or duplicate
   birth, inventory movement, medication or economic source.
5. Explicitly sequence steps requiring an owner-issued receipt. Independent
   queued facts may replay together; do not imply that a generic dependency
   workflow exists when it does not.
6. Farm-cycle output separates sales, invoices and cash. Confirmed expense
   sources occur once; valid allocations replace the source amount, and stale
   allocations require review. Missing dimensions or receipt gaps stay visible.
7. Milk amounts at individual, group and tank levels are separate observations.
   Their sum is not proven unique farm production. Conflicting units are not
   converted without a documented basis. Full net profit remains unknown unless
   the full revenue and expense basis is established.

## Verification and release

Reproduce concrete defects, run focused regression tests, then integrate actual
native HTTP services and Chromium. Use independently calculated mixed-farm
fixtures. Review the completed slices across owners before the final gate.
Regenerate OpenAPI and UI field trace from implementation. Commit and freeze
the source, then run the full portable lab once against that immutable source.
Package the cumulative source, Git history, exact evidence, checksums and a light
Codex handoff; preserve earlier release artifacts.

Grade every matrix row from its actual evidence. Native services and a mobile
browser viewport do not establish physical-phone, farm, provider, container or
production cutover acceptance. Record remaining external conditions explicitly.
