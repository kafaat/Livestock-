# Standalone livestock application — v9

Arabic RTL goat, sheep and cattle application with four independent business owners,
Access/Web support, optional SAHOOL integration, Docker profiles, PostgreSQL and
SQLite modes, durable offline intents and an encrypted optional read vault.

This increment adds dated boundary provenance for delayed telemetry, closes missing
Arabic form/filter options, verifies inventory valuation through corrections and
signed projections, expands populated resource isolation, and rejects incomplete
SQLite/media snapshots. CI scripts bind source, image and persistence receipts
when executed on an actual local Docker Engine in the hosted runner. Existing
state directories, data and offline intent identities remain compatible.

Start with [README_AR.md](README_AR.md), [v9 completion guide](docs/COMPLETION_v9_AR.md),
[runtime instructions](docs/RUNTIME_v6_AR.md), [implementation contract](IMPLEMENTATION_CONTRACT.md),
and [acceptance matrix](docs/ACCEPTANCE_STATUS_v9.csv).
The accompanying release report contains source-bound verification and remaining
qualification requirements. Tests and configuration validation do not imply hosted
CI, actual Docker execution or field/device/provider acceptance.
