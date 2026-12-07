# Task 3 — Runtime, data backend and deployment

Read this first; it is your exact requirements. Read AGENTS.md and the Global
Constraints/shared contracts in docs/IMPLEMENTATION_PLAN_v6.md. Verified v5 source
is in this checkout; earlier runtime capability evidence is ../livestock-lab/.

## Ownership

Only common/db.py, new common/postgres.py (and migration helpers), runtime.py,
cli.py, deployment/**, tools/{pg_migrate.py,backup_restore.py,local_lab_v6.py},
requirements.in/lock with root coordination, tests/test_postgres_v6.py,
tests/test_runtime_v6.py, tests/test_backup_v6.py, docs/RUNTIME_v6_AR.md,
lab.json. Do not edit Core/Operations/Access/Web schemas or application handlers
owned by other writers; request needed changes and coordinate interface.
No commits, no subagents, no shared installs or production/remote writes.

## Runtime goals

Preserve old `access`, `herd`, `operations`, `web` names as documented legacy
aliases. Real business names: livestock-core (Herd), supply-service (Operations),
economics-service and tracking-service. Access/Web remain supporting services.
Optional sahool-adapter must not be required for standalone readiness.
Root writes factories for tracking/adapter and changes Web optional URLs.
Use optional keyword-only additions and send exact settings to root early.

Docker Compose profiles standalone/integrated/tracking/lab and health/dependency
contracts must be coherent. Bind public local ports to loopback, no default
credentials, no embedded secrets, separate owner volumes/DBs, non-root images,
read-only rootfs and necessary writable data/attachments paths. Profile overlap
must not duplicate port bindings or launch two database writers. Local and
integrated are mutually exclusive deployment selections where appropriate;
provide validated commands and an explicit guard if Compose cannot enforce it.
Pin images/dependencies using verified metadata, not invented digests. A missing
engine remains a declared runtime blocker; config validation is not a build.
Native CLI must start and stop only its own processes; record source/settings
without secrets, fail readiness if a required business service is unavailable.

## PostgreSQL and migrations

Extend Database with compatible SQLite behavior plus a documented PostgreSQL
DSN mode. New domain code supplies principal= on connect/transaction. Domain
queries without a scope must fail closed under the restricted DB role; catalog
and readiness/migration metadata use deliberately narrow separate access.
Use real psycopg and a fresh task-owned native PostgreSQL cluster; known working
binaries /workspace/scratch/495ab68d6c48/pgtools/pgserver/pginstall/bin.
Never connect to existing databases. Private DSNs/passwords outside source.

Avoid a permissive arbitrary SQL translator. If adapting the finite existing
SQLite dialect, define supported statements explicitly, reject unsupported
constructs and test every transformed constraint/transaction/idempotency form.
Prefer explicit per-service migration SQL where needed. Each service has its
own DB/role. Owner/migrator separate from app, app has no ownership/BYPASSRLS,
FORCE ROW LEVEL SECURITY on tenant/farm domain tables, correct SET LOCAL context
inside each transaction, with connection/context cleanup and no pooled leakage.
RLS protects actual runtime repositories, not disconnected demonstration tables.
Coordinate schema versions and existing-data upgrades with domain writers.
Readiness must detect schema drift rather than trust only a stored version.
No startup production DDL by privileged role; migrations are explicit CLI/lab
operations, and unsupported backend combinations fail with a clear error.

Add transactional, repeatable migration receipts with before/after versions and
hashes. Test upgrade from genuine v5-generated SQLite fixtures and empty native
PostgreSQL databases; cross-tenant/farm denial must be at DB role level too.
If full legacy PostgreSQL compatibility cannot be safely implemented, do not
fake it: report exact remaining statements and keep unsupported mode closed.

## Backup, restore and test runner

Task-owned backup/restore for service DBs and attachments, with manifest/checksums
and an empty-target guard. Use SQLite backup API / native pg_dump as appropriate,
not raw copy of live WAL files. Restore to a new location, retain original data,
verify a real service round trip and refuse overwriting an active/newer target.
No destructive reset. Exclude credentials from backups intended for delivery.

Use an owned venv if additions needed; current runtime matches v5 direct lock.
Coordinate adding psycopg/PyJWT/crypto/test/browser deps with root. Do not update
shared interpreters. Tests cover runtime env validation, exact service wiring,
readiness/outage/restart, migration drift, DB role isolation and restore. Preserve
existing v5 runtime test behavior or explain a necessary additive change.
Record actual engine versions/roles/source hashes and retain failed attempts.
Write ../livestock-evidence/runtime/IMPLEMENTER_REPORT.md/json. Full-container
and actual deployed identity acceptance remain separate from native tests.

