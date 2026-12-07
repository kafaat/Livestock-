# Livestock v6 implementation contract — 7 December 2026

The accepted specification is under docs/spec (26 scope areas, 40 acceptance groups).
This source extends verified v5; it does not copy SAHOOL, Navari or Rancher code.
Current evidence boundaries are in docs/ACCEPTANCE_STATUS_v6.csv and the release report.

## Owners and runtime

Business owners: herd/Core, operations/Supply, economics, tracking. Access and Web
support them; sahool-adapter is optional. Standalone runs six independent HTTP
processes. Each data owner has a separate SQLite file or restricted PostgreSQL
database. The BFF owns no business database. Python 3.12/FastAPI/Pydantic/HTTPX
and decimal strings remain the stack; explicit owner migrations precede PG startup.

Supply commits stock, immutable valuation, audit, idempotency and outbox together.
Economics consumes authenticated committed facts into a deduplicated projection;
it is not a second stock ledger. Relays use private producer keys, an explicitly
provisioned farm registry, bounded attempts and signed acknowledgements. A lost
acknowledgement stays pending and cannot create a second consumer effect.

## Authorization and replay

Every owning-service request obtains actor/tenant/farm/live role from Access.
Request JSON cannot establish authority. A successful old key is reauthorized
before replay. The same key with changed content conflicts. Optimistic resource
versions protect writes. Queries, parent references, attachments and operations
remain scope-bound. PostgreSQL business tables enforce FORCE RLS with restricted
non-owner application roles; administration/migration credentials are separate.

Roles in common/permissions.py: owner, manager, operator, viewer, veterinarian,
nutritionist, storekeeper, accountant, collaborator. Clinical permissions are
explicit. Medication reconciliation requires its Supply permission AND health.read.
Collaborators use resource/time-bound grants, with can_locate independently.

Web enforces HttpOnly cookies, Origin/CSRF, typed bounded inputs and a finite route
table. Captured operation actor/tenant headers must match the current cookie
identity. Cross-tab account changes hide prior data. Durable intents are scoped
to actor/tenant/farm and never store auth/CSRF/provider tokens or passwords.

## Routes, errors and receipt contracts

The public family is /v1/livestock/<suffix>?farm_id=<authorized-farm>.
Compatibility /api/farms/<farm>/<suffix> and owners' /v1/farms/<farm>/... remain.
services/web/contracts.py admits paths and query names. Mutations use
Idempotency-Key or canonical flat operation_id; contradictory keys fail.
Domain models reject extra fields. No route accepts an arbitrary proxy target.

Errors include error.code/message/details/correlation_id. A server failure after
a mutation is uncertain, not proof of no write. The browser retains original
body/key until a scoped receipt is confirmed. Entity, batch and delivery receipts
have separate validation. Group snapshot mutation receipts contain farm_id.

The exporter builds seven actual OpenAPI schemas and the admitted read-query table.
tools/export_ui_trace.py checks every declared page, route and query filter. This
is source/interface evidence, not proof that all response/security metadata are
expressible in OpenAPI or that all routes ran in a browser.

## Domain invariants

Animal UUID survives tag changes; absence/estimate/measurement remain distinct.
Group membership and device assignment are temporal. Core owns animals/groups;
Tracking owns dated device assignment (ADR 0001). Late telemetry uses its observed
assignment and cannot replace a newer point. Current coverage and historical
observations are distinct; unknown accuracy is not zero.

Quantities/money use explicit decimal strings/units/source. Purchase and expense
are separate. Stock chronology and valuation conservation are atomic. Backdated
material movements need stock at their location at that time and must preserve
later immutable postings. Adjustment direction cannot be inferred. Planned
clinical activity cannot consume medication; shortages keep reconciliation pending.

Milk level/interval/unit/source/disposition are explicit. Plans do not prove
execution. Human clinical decisions reference administration/policy/qualification.
The product invents no diagnosis, dose, withdrawal duration or provider ACK.
Physical device control stays closed pending a qualified vendor contract.

Economic summaries separate currency/invoice/cash/sale. Allocation uses a recorded
policy/version/basis and exact minor units. Later cost corrections restate their
originating expense period consistently with reversed revenue. Unknown-origin
corrections are disclosed and suppress an unsupported contribution claim.

## Offline behavior

IndexedDB commits an intent before HTTP send. Explicit retry retains key/body;
two tabs cannot lease the same live intent. Multiple unsent drafts can coexist.
Authentication failures retain requests; a wrong-farm 2xx cannot complete one.
Completed/abandoned rows scrub their former payload, label and summary.

The optional read vault encrypts admitted fetched JSON using AES-GCM with a local
PBKDF2-derived key retained only in memory. Unlocking establishes an offline view,
not a server session. Drafts remain unsent even if connectivity returns; a real
login/current server authorization is required before replay. Current verified
farms/permissions prune carried reads. Shared resources and SAHOOL context require
live authority and are not served from the vault. CacheStorage holds the public
shell only. Browser storage is not a server backup or a guarantee against deletion.

## Qualification boundaries

Actual SQLite, native non-root PostgreSQL/restricted roles, six-process HTTP and
Chromium/IndexedDB/WebCrypto are tested. These do not replace Docker execution,
real OIDC/SAHOOL provider acceptance, device qualification or species field pilots.
The final report names exact source and execution receipts. No remote push, merge,
production migration or Railway deployment is claimed.
