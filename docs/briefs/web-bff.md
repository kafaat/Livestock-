# Web BFF follow-up (2026-12-07)

Implementer: supply_economics_v6 after Supply/Economics handoff. Own services/web/app.py, optional services/web/contracts.py, tests/test_web_v6.py, docs/WEB_BFF_v6_AR.md. Root owns all static UI, common helpers, OIDC Access, Tracking, adapter. No commits. Preserve existing legacy routes and tests.

## Explicit public contracts

- Every admitted domain suffix has legacy `/api/farms/{farm_id}/{suffix}` and canonical `/v1/livestock/{suffix}?farm_id=...`. `farm_id` required on canonical path. Route through an explicit allowlist; no generic arbitrary upstream path. UUID route params validated. Reject unknown query parameters and duplicate farm_id. Allow only owning route's known paging/filter query names; URL-encode values.
- Bodies are the **flat owning service request plus optional operation_id**, never a nested arbitrary payload. For canonical POST, either operation_id or Idempotency-Key required; if both supplied they must match. Remove ONLY operation_id before forwarding, validate format with shared require_key semantics. Legacy headers still supported; don't rewrite business fields. Context tenant derives from authenticated Access; no user-supplied tenant headers forwarded.
- Alias suffixes unchanged for animals, weights, identifiers, corrections, lifecycle, history, groups, moves, reconcile, snapshots/headcount, births, reproduction, health/*, milk/*, grazing/*, tasks/executions, attachments, events:batch, sample-weights, growth, boundaries/versions. Read actual Herd routes, including Core agent's additions in progress. Supply suffixes unchanged. Economics financial-records/reverse and reports/summary. Tracking devices/device-assignments/telemetry:batch/telemetry/map/alerts/reviews/commands.
- Outbox aliases use **core/outbox**, **supply/outbox**, **tracking/outbox**, plus `/dispatch`; strip service prefix only for owning internal outbox route. No unsigned public economics internal-event ingest.
- Adapter GET suffix **sahool/context** -> adapter internal `/v1/farms/{farm_id}/context` (root implementing). Optional unconfigured route returns503 SERVICE_NOT_CONFIGURED. Adapter outage never makes standalone readiness unhealthy. Optional Tracking absence similarly explicit; configured business services should affect readiness.
- Extend factory with tracking_url=None,economics_url=None,adapter_url=None; transport keys tracking,economics,adapter, preserving access/herd/operations.
- Business service enforces actual current role. BFF always passes only local cookie bearer token; every mutation needs authenticated current session and exact CSRF token. Never accept browser Authorization as replacement.

## OIDC browser flow

- GET `/api/oidc/config` delegates Access `/v1/oidc/config` (enabled boolean only).
- POST `/api/oidc/start` body `{}` returns authorization_url/expires_in only. It is pre-login: the strict configured Origin check + application/json contract is the CSRF barrier; do not require a nonexistent session CSRF token. If a valid logged-in session exists, requiring its CSRF is optional but avoid blocking genuine pre-login. Access returns random browser_binding; BFF sets separate HttpOnly SameSite=Lax Secure in HTTPS cookie, path=/, max-age300; never return binding to JS.
- GET `/api/oidc/callback?code=...&state=...` only these bounded fields; read binding cookie, send Access `/v1/oidc/callback` JSON {code,state,browser_binding}. Access returns normal login payload including access_token. Set local opaque session cookie; delete binding cookie; redirect303 to fixed `/`, never user chosen target. Do not put codes/tokens/errors containing them into logs, HTML, redirects. Error page uses generic problem + correlation; always clear binding on consumed/failed callback. Access validates issuer/RS256/audience/nonce/PKCE and explicit subject binding.

## Security and verification

Carry X-Correlation-ID using current_correlation from common.correlation; use returned error's correlation for traceability. Keep actual raw-body guard64KiB except exact attachment routes allow3MiB. BFF's own Content-Length check must match this. Binary attachment GET allow only expected text/plain,image/png,image/jpeg,audio/wav; stream bounded2MiB, safe download filename, no upstream cookies/arbitrary headers. Return private,no-store.

Finite timeouts, no redirects, trust_env=False, validate configured service origins. Bound **streamed** response bytes before allocating final content. Don't expose provider secrets/opaque tokens. Preserve own policy if upstream returns weird status/media. Add meaningful behavior tests for canonical mapping+role/tenant, operation_id conflict, blocked arbitrary paths, optional absence, query preservation, binary evidence, pre-login OIDC binding+fixed redirect, service-down uncertain result.

Root will independently exercise native multi-service HTTP and browser flows. Report exact commands/counts; do not claim real IdP/device/SAHOOL/provider qualification.
