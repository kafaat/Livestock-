# Livestock v9 continuation

Baseline: verified v8 commit `ce3c435de89aeaa36226eb58cf225c486adcb155`.
Keep its frozen source, evidence, archives and published receipts unchanged.
The accepted proposal, 26 scope areas and 40 original acceptance IDs remain the
requirements; expanded local evidence does not substitute for external gates.

## Parallel ownership

- Tracking writer: P02/C08 historical telemetry-to-boundary provenance and
  explicit species/device monitoring qualification. Own `services/tracking/`,
  narrowly needed Core boundary reader changes after coordination, and new
  `tests/test_tracking_completion_v9.py` / browser tracking tests. Do not claim
  physical control or provider qualification from a synthetic fixture.
- Isolation writer: A11/I04 expand real HTTP/browser resource isolation across
  tenants and farms, including links, attachments, sharing, cache and replay.
  Own new isolation tests; report product defects to root before editing shared
  owner/web files. Catalogue exercised routes and residual combinations.
- Recovery reviewer: inspect I13 backup/restore and CI execution contracts;
  reproduce concrete defects and implement bounded fixes in
  `tools/backup_restore.py`, dedicated tests and CI scripts as coordinated.
  Do not perform remote operations or change final lab budgets to hide failures.
- Root: A04 inventory valuation UI journey and corrections if required; shared
  web contracts/labels, runtime integration, generated schemas/field trace,
  independent review, frozen-source full gate and downloadable v9 delivery.

## Execution and evidence

Use the existing isolated branch and verified tools. Each writer stages only
owned paths or leaves commits to root. No changes to another writer's files;
no subagents from implementers. Keep runtime state/evidence outside source in
new v9 paths. The shared workspace has limited capacity: temporary service
state belongs in unique owned `/tmp` paths and only relevant evidence is
persisted. Never remove other tasks' files or overwrite a prior test attempt.

Reproduce concrete defects, fix the smallest cause, and capture focused checks.
Use actual native HTTP services and Chromium for the designated UI witnesses.
Preserve atomic effects, permissions before replay, tenant/farm scoping,
immutable request intents, explicit unknown values and separate owner stores.
After cross-owner review, commit and freeze one final candidate, run the full
unchanged-coverage lab, verify source-bound receipts, and package source/history,
fresh evidence, original acceptance matrix and clearly stated residual gates.

External phone, farm, provider, Docker-engine, hosted CI, authorized SAHOOL,
production migration and operational restore gates remain unproven unless an
actual authorized environment and direct qualifying evidence become available.
