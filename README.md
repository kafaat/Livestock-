# Standalone livestock application — v10

Arabic RTL goat, sheep and cattle application with four independent business owners,
Access/Web support, optional SAHOOL integration, Docker profiles, PostgreSQL and
SQLite modes, durable offline intents and an encrypted optional read vault.

This increment validates PostgreSQL attachment integrity within the restore
transaction and provides an explicit local Docker acceptance entry point alongside
the guarded GitHub runner. Existing v9 boundary provenance, valuation, isolation
and SQLite recovery behavior is retained. State directories, data and offline
intent identities remain compatible. Docker acceptance requires an actual local
Engine; orchestration tests do not establish that it has run.

Start with [README_AR.md](README_AR.md), [v10 completion guide](docs/COMPLETION_v10_AR.md),
[runtime instructions](docs/RUNTIME_v6_AR.md), [implementation contract](IMPLEMENTATION_CONTRACT.md),
and [acceptance matrix](docs/ACCEPTANCE_STATUS_v12.csv). The [v12 notes](docs/COMPLETION_v12_AR.md)
cover producer event scope and all-or-nothing evidence and snapshot publication.
The accompanying release report contains source-bound verification and remaining
qualification requirements. Tests and configuration validation do not imply hosted
CI, actual Docker execution or field/device/provider acceptance.
