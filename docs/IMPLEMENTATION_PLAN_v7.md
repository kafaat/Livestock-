# Livestock v7 continuation

Baseline: verified v6 commit `16b465685044eefdf8f9458979734347b7c481d9`.
The immutable v6 delivery remains unchanged. This increment continues the accepted
26-area proposal and preserves all 40 acceptance IDs and original requirements.

## Parallel ownership

- Core writer: milk session/disposition quantity reconciliation, append-only
  corrections, reproductive events and pregnancy evidence; `services/herd/`.
- Economics writer: period-aligned growth cost, milk disposition cost, operational
  reports; `services/economics/` and necessary Supply evidence extensions.
- Runtime verifier: actual Access role matrix, restricted PostgreSQL concurrent
  transfer/version witnesses, bounded read-only container-runtime preflight.
- Root: finite BFF contracts, Arabic forms/readers and evidence explanations,
  runtime integration, browser journeys, independent review and final delivery.

Writers do not edit each other's files. Root owns shared contracts and generated
artifacts. Follow the existing AGENTS.md restrictions, including local-only work,
private runtime state outside source and no unqualified remote/provider actions.

## Required invariants

1. Milk production, disposition and correction are separate immutable facts.
   Reconciliation chooses one session/measurement level and unit. Legacy milk
   observations are not silently included or treated as complete sessions.
2. Cost reports read real authorized owner facts and the economic projection;
   they never accept client-supplied amounts as authoritative or update stock.
3. Growth needs comparable weights, a positive gain and aligned period, animal,
   feed measurement and financial coverage. Unknown inputs remain unknown.
4. New milk sessions use the Supply activity vocabulary (`dairy`, etc.). Historic
   animal purpose and ambiguous activities are not silently equated.
5. The Arabic evidence explainer is read-only and deterministic. It cites admitted
   records with their time and scope; it cannot diagnose, prescribe, infer device
   application, fabricate a measurement or bypass current permissions.
6. Every UI action reaches its actual owner with the same stable operation key.
   Optimistic versions, conflicting content and offline session binding persist.

## Verification and release

Meaningful regression tests first for new boundaries; each owned slice has fresh
evidence. Then integrate the actual browser and six-service paths, independently
review the changes, and run the complete portable lab on a frozen source copy.
Regenerate OpenAPI and UI field trace from implementation. Package cumulative
source/history and evidence with hashes, and a light Codex handoff.

Docker configuration is not container execution. No engine was assumed available;
record the bounded probe. Real provider/device/field/production cutover conditions
remain separate from local software completion. Grade each original matrix row
from its evidence, without turning a successful suite into blanket acceptance.
