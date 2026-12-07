# Livestock standalone implementation

This is a task-owned independent checkout restored from the verified v5 delivery.
Baseline commit: 5e2df3bf19fb9f5270f7167fe1d9186971f71518.
The accepted specification is docs/spec/livestock_standalone_application_proposal_ar.md
with the unchanged 26-area scope map and 40-group acceptance matrix beside it.

Work on implementation/livestock-standalone-v6. Do not write to remote systems.
Do not edit incoming archives, baseline evidence, or another writer's files.
All agents share this checkout; stage only owned paths, or leave commits to root.
No subagents from implementers. Root dispatches independent reviews.

Read docs/IMPLEMENTATION_PLAN_v6.md and your assigned brief. Preserve existing
working behavior and truthful source-bound evidence. No empty success endpoints.
Persist request effects, idempotency, audit and outbox atomically. Every domain
query is tenant/farm scoped, using the current authenticated principal.
Never derive unknown values as zero or infer animal health/control success.
No provider calls, production credentials, or deployment without its concrete scope.

Runtime state and evidence belong outside source. Keep credentials out of logs.
Tests must prove user behavior/invariants, not merely inspect implementation text.

## Current continuation

The v10 work continues verified v9 commit
`6c9ce19edc9176feac730590904dc4d1ca0a09d7`. Read
`docs/IMPLEMENTATION_PLAN_v10.md` for current ownership and invariants. Preserve
earlier frozen source and evidence. The final gate runs the full catalog on a
fresh immutable source copy; per-slice results do not replace that gate.

