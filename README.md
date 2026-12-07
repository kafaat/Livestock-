# Standalone livestock application — v7

Arabic RTL goat, sheep and cattle application with four independent business owners,
Access/Web support, optional SAHOOL integration, Docker profiles, PostgreSQL and
SQLite modes, durable offline intents and an encrypted optional read vault.

This increment adds reconciled milk sessions and immutable corrections, recorded
pregnancy evidence, authenticated production cost and operational reports, and a
bounded Arabic evidence explainer. Existing data and offline intent identities
remain compatible. No schema or state directory is silently replaced.

Start with [README_AR.md](README_AR.md), [v7 completion guide](docs/COMPLETION_v7_AR.md),
[runtime instructions](docs/RUNTIME_v6_AR.md), [implementation contract](IMPLEMENTATION_CONTRACT.md),
and [acceptance matrix](docs/ACCEPTANCE_STATUS_v7.csv).
The accompanying release report contains source-bound verification and remaining
qualification requirements. Tests and configuration validation do not imply hosted
CI, actual Docker execution or field/device/provider acceptance.
