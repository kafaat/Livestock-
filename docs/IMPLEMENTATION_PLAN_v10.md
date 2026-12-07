# Livestock v10 recovery and container acceptance continuation

Baseline: verified v9 commit `6c9ce19edc9176feac730590904dc4d1ca0a09d7`.
Keep its frozen source, evidence, archives and published receipts unchanged.
The accepted proposal, 26 scope areas and 40 original acceptance IDs remain the
requirements. New native evidence does not substitute for external gates.

## Proven defect and bounded work

A disposable native PostgreSQL probe on v9 proved that restore could accept a
missing Core attachment when it was also removed from the file manifest, or a
changed attachment with a recomputed manifest hash. The restored Core record
then referenced unavailable or incorrect content. The repair must compare the
restored committed metadata with the attachment bytes before the database
transaction commits. A rejected restore must leave no restored schema, rows,
or published attachment directory, and must preserve a used target unchanged.

The existing Compose acceptance script deliberately requires a GitHub runner.
Add an explicit local mode while retaining that hosted guard. Both modes must
bind the source commit to image/container/volume evidence, exercise persistence
after recreation, and clean up only their own project. A harness using doubles
can prove orchestration and rejection behavior; it cannot prove Docker runtime.

## Parallel ownership

- Recovery implementer: `tools/backup_restore.py` and new
  `tests/test_recovery_integrity_v10.py`; reproduce and fix the attachment
  integrity defect on a disposable native PostgreSQL database. Preserve the
  successful restore and original request receipt, and prove atomic rejection.
- Container acceptance implementer: `tests/ci_compose_smoke.sh`,
  `tests/ci_http_smoke.py`, new `tools/run_compose_acceptance.sh`,
  `tests/test_compose_acceptance_v10.py`, and `docs/DOCKER_ACCEPTANCE_v10_AR.md`.
  Keep hosted execution explicit and reject inherited remote Docker settings.
- Independent reviewer: inspect recovery transaction boundaries, empty-target
  protection, attachment metadata matching and rollback. Review the completed
  patch independently of the implementer and report concrete remaining risks.
- Root: integration, versioned documentation and acceptance evidence, release
  identifiers, source freeze, full catalog gate, artifact verification and
  downloadable v10 delivery. Coordinate any shared-path changes first.

## Execution and evidence

Use the existing isolated branch and verified tools. Keep runtime state in
unique owned `/tmp` paths and evidence in new v10 directories outside source.
Do not overwrite earlier attempts or remove other tasks' files. No subagents
from implementers; root assigns independent reviews. Leave commits to root.

No remote push, merge, Railway mutation, production migration, provider calls,
or messages are part of this continuation. Plugin inspection may read the
existing lab's capability and status. Do not apply another task's staged patch,
change account features, or borrow an unreserved worker. A missing Docker
Engine is a documented prerequisite, not a reason to bypass host restrictions
or impersonate a hosted runner.

After focused red-to-green checks and independent review, commit and freeze a
fresh immutable candidate. Run the full Python, Node and native catalog with
its existing coverage and budgets. Verify source binding, individual stage
exit codes, JUnit/catalog events, no failures or skips, and owned-process cleanup.
Only that final gate supplies release totals. Preserve acceptance requirements
and explicitly distinguish local database proof from operational I13 recovery,
actual Docker execution, hosted CI, device/provider and field qualification.
