# Livestock Core service

The v6 application owns animal identity and its history, counted groups and measured membership, weight and growth, reproduction, clinical records and human withdrawal reviews, milk, grazing, housing, water, tasks, private media and revocable resource grants. The service keeps its legacy Herd URLs. Current contracts and examples are in [the Core API guide](../../docs/CORE_v6_AR.md). The [device assignment decision](../../docs/adr/0001-device-assignment-ownership.md) records the current boundary with Tracking.

Run the service-specific suite with `python -m unittest -v tests.test_core_v6 tests.test_herd`. The current factory takes an owned database target, Access client and optional `clock` and `attachment_dir`. SQLite v1 files require explicit migration before startup. PostgreSQL uses the declared owner migration and restricted request role.

## Archived v5 slice

The following baseline describes the scope delivered at commit `5e2df3b`. Its verification and limits refer to that version.

This service records individual cattle, sheep and goat identities and their
individual weight observations. `create_app(db_path, access_client, *, clock)`
creates the FastAPI application and initializes its own SQLite schema once.
Importing the module does not open a database or call another service.

The root deployment entrypoint supplies the database path and the real
`common.auth.AccessClient`. The service has no production authentication bypass.
Every protected request resolves the current actor, tenant, farm and permission
from that client, including completed-request replays.

## HTTP surface

| Method | Path | Purpose |
| --- | --- | --- |
| GET | `/health/live` | Process liveness |
| GET | `/health/ready` | Own schema version, required tables/columns and immutable-record triggers |
| GET | `/v1/farms/{farm_id}/animals` | Farm animal list |
| POST | `/v1/farms/{farm_id}/animals` | Create one individual identity |
| GET | `/v1/farms/{farm_id}/animals/{animal_id}` | Read one scoped identity |
| GET | `/v1/farms/{farm_id}/animals/{animal_id}/weights` | Read individual weight facts |
| POST | `/v1/farms/{farm_id}/animals/{animal_id}/weights` | Append one individual weight fact |

Creates require `Idempotency-Key`. First success returns 201, an authorized
identical replay returns 200, and changed content under the same key returns
409. Keys are scoped by tenant, farm, actor and endpoint. Equivalent JSON object
key order does not cause a conflict. Changed string content, including an
equivalent quantity expressed in another unit, does cause a conflict.

Current mutable business checks run after a completed-request lookup. For
example, a successful animal replay does not fail because the tag is now taken
by that same animal. Authorization always runs first.

## Identity validation

All input objects forbid additional fields. `breed`, `dam_id` and `sire_id` must
be present; each accepts explicit JSON `null`. Missing fields, zero, empty text
and null are not interchangeable. Parent identity strings must parse as UUIDs.
The service never accepts an actor or tenant from request JSON.

Tags use Unicode NFKC normalization and surrounding-whitespace removal. The
stored display tag retains its case, and casefolded tags must be unique within
the tenant and farm. Parent lookups use both scopes and require the child's
species plus the required known sex: female for dam, male for sire. If both
birth dates are known, a parent born after the child is rejected. This rule does
not establish reproductive maturity or clinical validity.

Birth is exactly one of:

- `{"mode":"known","date":"YYYY-MM-DD"}` with a real, nonfuture calendar date.
- `{"mode":"estimated","minimum_days":0,"maximum_days":10,"as_of":"YYYY-MM-DD","source":"..."}` with integer nonnegative ordered bounds, a real nonfuture reference date, and an identified source.
- `{"mode":"unknown"}`, with no fabricated date or estimate.

Future date checks use the service's current UTC calendar date. Estimated age
bounds must fit the supported calendar. A zero-day estimate is accepted; a
missing/null age bound is rejected.

## Exact weights and chronology

`quantity` is a positive, finite plain decimal **string**; JSON numbers,
scientific notation, signs, whitespace, zero and nonfinite values are rejected.
Maximum precision is six decimal places for kg or three for g (milligram
precision). Excess places, even trailing zeroes, are rejected instead of rounded.
Strings are limited to 128 characters; the service applies no biological upper
weight threshold.

Responses retain the original `quantity` and `unit` and provide an exact
canonical `quantity_kg` string. Decimal conversion moves decimal digits without
binary floating point or context-limited arithmetic. For example, `"1234.567"`
g becomes `"1.234567"` kg and `"0.001"` g becomes `"0.000001"` kg.

`observed_at` must use a real ISO8601 date/time with `Z` or an explicit numeric
offset. Seconds may be omitted; if fractions are supplied they have at most six
places. Impossible dates, times and offsets are rejected. The original timestamp
is retained. Future checks compare instants; birth chronology compares the
observation's calendar date in its supplied offset.

For known birth, an observation before that date is rejected. For estimated
birth, only dates before the earliest possible date (`as_of - maximum_days`)
are rejected. An observation within the uncertainty interval does not establish
an exact birth date. Unknown birth imposes no invented birth bound. Observations
may be entered retrospectively and do not imply a growth calculation.

## Persistence and audit

The animal or weight fact, original-request audit row and idempotency result
are committed inside one `BEGIN IMMEDIATE` transaction. Failures roll back the
entire effect and leave the same operation key retryable. Every audit row stores
original input plus the result, actor, scope and recording time.

Weights and audit rows have database triggers preventing UPDATE and DELETE.
The HTTP surface exposes no destructive event edits. Composite parent/weight
foreign keys include tenant and farm. Reads open fresh connections and close
them explicitly. No business service shares this database.

## Verification scope

Run from the v5 root:

```bash
python -m unittest -v tests.test_herd
```

The dedicated suite uses real FastAPI ASGI requests, real temporary SQLite
files, fresh application instances and an injected synthetic authority. Two
tests submit requests from two independent OS threads against one database.
Rollback tests intentionally make audit and idempotency inserts fail and verify
that neither the business effect nor its audit/replay result survives.

The synthetic authority tests establish that Herd requests authorization again
and obeys rejection, changed roles and scope. They do not prove the real access
service's password, token-expiry or revocation implementation; those belong to
the root integration suite. No TCP, Uvicorn, Docker, browser, PostgreSQL, RLS or
load-test acceptance is claimed by this dedicated suite.

## Explicit boundaries

There are no groups, group/sample measurements, clinical decisions, growth
calculations, reproductive recommendations, device ingestion, OIDC, PostgreSQL,
native RLS, or Sahool integration in this service. Lists are complete local
lists without a pagination or large-farm throughput claim. Runtime and
deployment acceptance are separate from in-process ASGI verification.
