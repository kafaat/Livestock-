"""Actual Herd ASGI endpoints and temporary SQLite files; no TCP/browser claim.

SyntheticAccess is an injected test authority, never a production auth bypass.
Root integration tests exercise the real access service and its session store.
"""

import asyncio
from contextlib import closing
from datetime import datetime, timezone
import json
from pathlib import Path
import sqlite3
import tempfile
import threading
import unittest
from uuid import uuid4

import httpx

from common.api import DomainError
from common.auth import Principal
from services.herd.app import create_app


OWNER = "synthetic-owner-000000000001"
RENEWED = "synthetic-renewed-00000000001"
OTHER_ACTOR = "synthetic-other-000000000001"
VIEWER = "synthetic-viewer-00000000001"
TENANT_B = "synthetic-tenantb-0000000001"
FARM_A = "farm-a"
FARM_B = "farm-b"
MISSING = object()


class SyntheticAccess:
    """Explicit principals, farm memberships and mutable test session states."""

    def __init__(self):
        self.sessions = {
            OWNER: ("actor-owner", "tenant-a", "owner"),
            RENEWED: ("actor-owner", "tenant-a", "owner"),
            OTHER_ACTOR: ("actor-operator", "tenant-a", "operator"),
            VIEWER: ("actor-viewer", "tenant-a", "viewer"),
            TENANT_B: ("actor-tenant-b", "tenant-b", "manager"),
        }
        self.invalid = set()
        self.calls = []

    async def authorize(self, token, farm_id, permission):
        self.calls.append((token, farm_id, permission))
        if token not in self.sessions or token in self.invalid:
            raise DomainError(401, "UNAUTHENTICATED", "Synthetic test session is invalid.")
        actor_id, tenant_id, role = self.sessions[token]
        allowed_farms = {FARM_A, FARM_B} if tenant_id == "tenant-a" else {FARM_A}
        if farm_id not in allowed_farms:
            raise DomainError(403, "FARM_FORBIDDEN", "Synthetic test membership denies this farm.")
        if role == "viewer" and permission.endswith(".write"):
            raise DomainError(403, "PERMISSION_DENIED", "Synthetic viewer cannot write.")
        return Principal(actor_id, tenant_id, farm_id, role)


class HerdEndpointTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.db_path = Path(self.temp.name) / "herd.sqlite3"
        self.instant = datetime(2026, 12, 7, 12, 0, 0, tzinfo=timezone.utc)
        self.access = SyntheticAccess()
        self.app = create_app(self.db_path, self.access, clock=lambda: self.instant)
        self.client = self.new_client(self.app)
        self.sequence = 0

    async def asyncTearDown(self):
        await self.client.aclose()
        self.temp.cleanup()

    @staticmethod
    def new_client(app):
        return httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app, raise_app_exceptions=False),
            base_url="http://herd.test",
        )

    def key(self):
        self.sequence += 1
        return f"herd-test-{self.sequence:08d}"

    @staticmethod
    def headers(token=OWNER, key=None):
        result = {"Authorization": f"Bearer {token}"} if token is not None else {}
        if key is not None:
            result["Idempotency-Key"] = key
        return result

    @staticmethod
    def animal_body(tag="A-001", **changes):
        result = {
            "tag": tag, "species": "cattle", "sex": "female", "breed": None,
            "birth": {"mode": "unknown"}, "dam_id": None, "sire_id": None,
        }
        result.update(changes)
        return result

    @staticmethod
    def weight_body(**changes):
        result = {
            "quantity": "100.125", "unit": "kg", "observed_at": "2026-12-06T12:00:00+00:00",
            "method": "individual platform scale", "source": "synthetic manual observation",
        }
        result.update(changes)
        return result

    async def post_animal(self, body=None, *, farm=FARM_A, token=OWNER, key=None):
        return await self.client.post(
            f"/v1/farms/{farm}/animals", json=body or self.animal_body(),
            headers=self.headers(token, key if key is not None else self.key()),
        )

    async def animal(self, body=None, **options):
        response = await self.post_animal(body, **options)
        self.assertEqual(response.status_code, 201, response.text)
        return response.json()

    async def post_weight(self, animal_id, body=None, *, farm=FARM_A, token=OWNER, key=None):
        return await self.client.post(
            f"/v1/farms/{farm}/animals/{animal_id}/weights", json=body or self.weight_body(),
            headers=self.headers(token, key if key is not None else self.key()),
        )

    def rows(self, query, parameters=()):
        with closing(sqlite3.connect(self.db_path)) as connection:
            connection.row_factory = sqlite3.Row
            return [dict(row) for row in connection.execute(query, parameters).fetchall()]

    def execute(self, query, parameters=()):
        with closing(sqlite3.connect(self.db_path)) as connection:
            connection.execute(query, parameters)
            connection.commit()

    def count(self, table):
        return self.rows(f"SELECT COUNT(*) AS count FROM {table}")[0]["count"]

    def assert_error(self, response, status, code=None):
        self.assertEqual(response.status_code, status, response.text)
        error = response.json()["error"]
        self.assertEqual(set(error), {"code", "message", "details", "correlation_id"}
        )
        self.assertRegex(error["correlation_id"], r"^[0-9a-f-]{36}$")
        if code:
            self.assertEqual(error["code"], code)

    async def test_missing_null_and_zero_are_distinct_for_nullable_fields(self):
        for field in ("breed", "dam_id", "sire_id"):
            for value in (MISSING, 0, ""):
                with self.subTest(field=field, value="missing" if value is MISSING else value):
                    body = self.animal_body()
                    if value is MISSING:
                        body.pop(field)
                    else:
                        body[field] = value
                    self.assert_error(await self.post_animal(body), 422, "VALIDATION_ERROR")
        saved = await self.animal()
        self.assertIsNone(saved["breed"])
        self.assertIsNone(saved["dam_id"])
        self.assertIsNone(saved["sire_id"])
        self.assertEqual(self.count("animals"), 1)

    async def test_birth_input_rejects_invalid_modes_dates_ranges_and_types(self):
        invalid = [
            None, {}, {"mode": "inferred"}, {"mode": "unknown", "date": None},
            {"mode": "known"}, {"mode": "known", "date": None},
            {"mode": "known", "date": "2026-02-29"},
            {"mode": "known", "date": "2026-1-01"},
            {"mode": "known", "date": "2026-12-08"},
            {"mode": "estimated", "minimum_days": 2, "maximum_days": 1, "as_of": "2026-12-07", "source": "test"},
            {"mode": "estimated", "minimum_days": -1, "maximum_days": 1, "as_of": "2026-12-07", "source": "test"},
            {"mode": "estimated", "minimum_days": True, "maximum_days": 1, "as_of": "2026-12-07", "source": "test"},
            {"mode": "estimated", "minimum_days": "0", "maximum_days": 1, "as_of": "2026-12-07", "source": "test"},
            {"mode": "estimated", "minimum_days": 0, "maximum_days": 1, "as_of": "2026-12-08", "source": "test"},
            {"mode": "estimated", "minimum_days": 0, "maximum_days": 999999999999, "as_of": "2026-12-07", "source": "test"},
            {"mode": "estimated", "minimum_days": 0, "maximum_days": 1, "as_of": "2026-11-31", "source": "test"},
            {"mode": "estimated", "minimum_days": 0, "maximum_days": 1, "as_of": "2026-12-07", "source": " "},
        ]
        for birth in invalid:
            with self.subTest(birth=birth):
                self.assert_error(await self.post_animal(self.animal_body(birth=birth)), 422)
        self.assertEqual(self.count("animals"), 0)
        self.assertEqual(self.count("herd_audit"), 0)

    async def test_extra_authority_and_unimplemented_species_are_rejected(self):
        invalid = [
            {"actor_id": "forged"}, {"tenant_id": "forged"}, {"farm_id": FARM_B},
            {"species": "camel"}, {"species": None}, {"species": 0}, {"sex": "mixed"},
            {"tag": "   "}, {"tag": 0}, {"tag": "bad\u0000tag"}, {"birth": {"mode": "unknown", "source": "invented"}},
        ]
        for change in invalid:
            with self.subTest(change=change):
                self.assert_error(await self.post_animal(self.animal_body(**change)), 422, "VALIDATION_ERROR")
        self.assertEqual(self.count("animals"), 0)

    async def test_absent_or_invalid_bearer_fails_before_domain_validation(self):
        path = f"/v1/farms/{FARM_A}/animals"
        for authorization in (None, "Basic test", "Bearer short", "Bearer synthetic-unknown-00000000001"):
            with self.subTest(authorization=authorization):
                headers = {"Authorization": authorization} if authorization else {}
                self.assert_error(await self.client.get(path, headers=headers), 401)
                self.assert_error(await self.client.post(path, headers=headers, json={}), 401)
        self.assertEqual(self.count("animals"), 0)

    async def test_viewer_reads_and_cannot_create_animals_or_weights(self):
        animal = await self.animal()
        base = f"/v1/farms/{FARM_A}/animals"
        for path in (base, f"{base}/{animal['id']}", f"{base}/{animal['id']}/weights"):
            self.assertEqual((await self.client.get(path, headers=self.headers(VIEWER))).status_code, 200)
        self.assert_error(await self.post_animal(self.animal_body("viewer-new"), token=VIEWER), 403)
        self.assert_error(await self.post_weight(animal["id"], token=VIEWER), 403)
        self.assertEqual(self.count("animals"), 1)
        self.assertEqual(self.count("weights"), 0)

    async def test_missing_farm_membership_denies_reads_and_writes(self):
        path = "/v1/farms/not-a-member/animals"
        self.assert_error(await self.client.get(path, headers=self.headers()), 403)
        self.assert_error(await self.post_animal(farm="not-a-member"), 403)

    async def test_revoked_or_expired_authority_is_rechecked_before_replay(self):
        body, key = self.animal_body(), self.key()
        await self.animal(body, key=key)
        for state in ("revoked", "expired"):
            with self.subTest(session_state=state):
                self.access.invalid.add(OWNER)
                self.assert_error(await self.post_animal(body, key=key), 401)
                self.assert_error(await self.client.get(f"/v1/farms/{FARM_A}/animals", headers=self.headers()), 401)
                self.access.invalid.remove(OWNER)
        replay = await self.post_animal(body, token=RENEWED, key=key)
        self.assertEqual(replay.status_code, 200)
        self.assertEqual(self.count("herd_idempotency"), 1)

    async def test_actor_role_downgrade_denies_previously_successful_replay(self):
        body, key = self.animal_body(), self.key()
        await self.animal(body, key=key)
        self.access.sessions[OWNER] = ("actor-owner", "tenant-a", "viewer")
        self.assert_error(await self.post_animal(body, key=key), 403)
        self.assertEqual(self.count("animals"), 1)

    async def test_required_idempotency_header_is_validated_without_effect(self):
        for key in (None, "short", " spaces-are-invalid ", "x" * 129):
            with self.subTest(key=key):
                response = await self.client.post(
                    f"/v1/farms/{FARM_A}/animals", json=self.animal_body(), headers=self.headers(key=key),
                )
                self.assert_error(response, 400)
        self.assertEqual(self.count("animals"), 0)

    async def test_scope_isolation_for_list_detail_and_weight_targets(self):
        animal = await self.animal()
        weight = await self.post_weight(animal["id"])
        self.assertEqual(weight.status_code, 201)
        for farm, token in ((FARM_B, OWNER), (FARM_A, TENANT_B)):
            with self.subTest(farm=farm, token_type="tenant-b" if token == TENANT_B else "owner"):
                base = f"/v1/farms/{farm}/animals"
                listing = await self.client.get(base, headers=self.headers(token))
                self.assertEqual(listing.json(), {"items": []})
                self.assert_error(await self.client.get(f"{base}/{animal['id']}", headers=self.headers(token)), 404)
                self.assert_error(await self.client.get(f"{base}/{animal['id']}/weights", headers=self.headers(token)), 404)
                self.assert_error(await self.post_weight(animal["id"], farm=farm, token=token), 404)
        self.assertEqual(self.count("weights"), 1)

    async def test_parent_scope_and_missing_identity_are_not_disclosed(self):
        parent = await self.animal(self.animal_body("dam"))
        cases = [(FARM_B, OWNER, parent["id"]), (FARM_A, TENANT_B, parent["id"]), (FARM_A, OWNER, str(uuid4()))]
        for farm, token, parent_id in cases:
            with self.subTest(farm=farm, parent_id=parent_id):
                self.assert_error(await self.post_animal(self.animal_body("child", dam_id=parent_id), farm=farm, token=token), 404)
        self.assertEqual(self.count("animals"), 1)

    async def test_parent_species_and_known_sex_are_required(self):
        cases = [
            ("dam", "cattle", "male"), ("dam", "cattle", "unknown"), ("dam", "sheep", "female"),
            ("sire", "cattle", "female"), ("sire", "cattle", "unknown"), ("sire", "goat", "male"),
        ]
        for index, (relation, species, sex) in enumerate(cases):
            with self.subTest(relation=relation, species=species, sex=sex):
                parent = await self.animal(self.animal_body(f"parent-{index}", species=species, sex=sex))
                response = await self.post_animal(self.animal_body(f"child-{index}", **{f"{relation}_id": parent["id"]}))
                self.assert_error(response, 422, "invalid_parent")
        self.assertEqual(self.count("animals"), len(cases))

    async def test_parent_cannot_be_born_after_child_without_invented_maturity_threshold(self):
        dam = await self.animal(self.animal_body("dam", birth={"mode": "known", "date": "2026-01-02"}))
        earlier = self.animal_body("child", dam_id=dam["id"], birth={"mode": "known", "date": "2026-01-01"})
        self.assert_error(await self.post_animal(earlier), 422, "parent_born_after_child")
        same_day = await self.animal(self.animal_body("child", dam_id=dam["id"], birth={"mode": "known", "date": "2026-01-02"}))
        self.assertEqual(same_day["dam_id"], dam["id"])

    async def test_missing_null_zero_and_non_string_weights_are_rejected(self):
        animal = await self.animal()
        for value in (MISSING, None, 0, "0", "0.000000", "-1", "NaN", "Infinity", "1e3", "+1", " 1 ", 1.25, True):
            with self.subTest(value="missing" if value is MISSING else value):
                body = self.weight_body()
                if value is MISSING:
                    body.pop("quantity")
                else:
                    body["quantity"] = value
                self.assert_error(await self.post_weight(animal["id"], body), 422)
        self.assertEqual(self.count("weights"), 0)

    async def test_weight_units_and_excess_precision_are_rejected_without_rounding(self):
        animal = await self.animal()
        changes = [
            {"unit": "lb"}, {"unit": "KG"}, {"unit": None}, {"quantity": "1.0000000", "unit": "kg"},
            {"quantity": "1.0000", "unit": "g"}, {"quantity": "0.0000001", "unit": "kg"},
        ]
        for change in changes:
            with self.subTest(change=change):
                self.assert_error(await self.post_weight(animal["id"], self.weight_body(**change)), 422)
        self.assertEqual(self.count("weights"), 0)

    async def test_timestamp_requires_valid_calendar_offset_and_nonfuture_instant(self):
        animal = await self.animal()
        invalid = [
            None, 0, "2026-12-06", "2026-12-06T12:00:00", "2026-02-29T12:00:00Z",
            "2026-12-06T24:00:00Z", "2026-12-06T12:00:00+24:00", "2026-12-08T12:00:00Z",
            "2026-12-06T12:00:00+00:60", "2026-12-06T12:00:00-01:99",
            "2026-12-07T13:00:00+00:00", "2026-12-06T12:00:00.1234567Z",
            "0001-01-01T00:00:00+23:00", "9999-12-31T23:59:59-23:00",
        ]
        for observed_at in invalid:
            with self.subTest(observed_at=observed_at):
                self.assert_error(await self.post_weight(animal["id"], self.weight_body(observed_at=observed_at)), 422)
        self.assertEqual(self.count("weights"), 0)

    async def test_weight_metadata_requires_explicit_nonblank_source_and_method(self):
        animal = await self.animal()
        for field in ("method", "source", "observed_at", "unit"):
            for value in (MISSING, None, "", 0):
                with self.subTest(field=field, value="missing" if value is MISSING else value):
                    body = self.weight_body()
                    if value is MISSING:
                        body.pop(field)
                    else:
                        body[field] = value
                    self.assert_error(await self.post_weight(animal["id"], body), 422)
        self.assert_error(await self.post_weight(animal["id"], self.weight_body(group_id="unimplemented")), 422)
        self.assertEqual(self.count("weights"), 0)

    async def test_known_birth_uses_observations_offset_local_calendar_date(self):
        animal = await self.animal(self.animal_body(birth={"mode": "known", "date": "2026-12-01"}))
        self.assert_error(await self.post_weight(animal["id"], self.weight_body(observed_at="2026-11-30T23:59:59-05:00")), 422, "observation_before_birth")
        accepted = await self.post_weight(animal["id"], self.weight_body(observed_at="2026-12-01T00:00:00+14:00"))
        self.assertEqual(accepted.status_code, 201, accepted.text)

    async def test_estimated_birth_keeps_interval_and_only_rejects_before_earliest_bound(self):
        birth = {"mode": "estimated", "minimum_days": 5, "maximum_days": 10, "as_of": "2026-12-01", "source": "test estimate"}
        animal = await self.animal(self.animal_body(birth=birth))
        self.assertEqual(animal["birth"], birth)
        self.assert_error(await self.post_weight(animal["id"], self.weight_body(observed_at="2026-11-20T12:00:00Z")), 422, "observation_before_birth")
        accepted = await self.post_weight(animal["id"], self.weight_body(observed_at="2026-11-22T12:00:00Z"))
        self.assertEqual(accepted.status_code, 201, accepted.text)
        reread = await self.client.get(f"/v1/farms/{FARM_A}/animals/{animal['id']}", headers=self.headers())
        self.assertEqual(reread.json()["birth"], birth)

    async def test_unknown_birth_never_fabricates_chronology(self):
        animal = await self.animal()
        observed = "1900-01-01T00:00:00Z"
        response = await self.post_weight(animal["id"], self.weight_body(observed_at=observed))
        self.assertEqual(response.status_code, 201, response.text)
        self.assertEqual(animal["birth"], {"mode": "unknown"})
        self.assertEqual(response.json()["observed_at"], observed)

    async def test_tag_normalization_and_duplicate_conflict_are_scope_specific(self):
        first = await self.animal(self.animal_body("  Ａ-001  "))
        self.assertEqual(first["tag"], "A-001")
        self.assert_error(await self.post_animal(self.animal_body("a-001")), 409, "duplicate_tag")
        await self.animal(self.animal_body("A-001"), farm=FARM_B)
        await self.animal(self.animal_body("A-001"), token=TENANT_B)
        self.assertEqual(self.count("animals"), 3)

    async def test_animal_replay_precedes_duplicate_and_current_clock_checks(self):
        body = self.animal_body(birth={"mode": "known", "date": "2026-12-07"})
        key = self.key()
        first = await self.post_animal(body, key=key)
        self.assertEqual(first.status_code, 201, first.text)
        self.instant = datetime(2020, 1, 1, tzinfo=timezone.utc)
        replay = await self.post_animal(dict(reversed(list(body.items()))), key=key)
        self.assertEqual(replay.status_code, 200, replay.text)
        self.assertEqual(replay.json(), first.json())
        self.assertEqual(self.count("animals"), 1)
        self.assertEqual(self.count("herd_audit"), 1)
        self.assertEqual(self.count("herd_idempotency"), 1)

    async def test_raw_changed_content_conflicts_even_if_tag_normalizes_the_same(self):
        key, body = self.key(), self.animal_body(" A-001 ")
        first = await self.post_animal(body, key=key)
        self.assertEqual(first.status_code, 201, first.text)
        self.assert_error(await self.post_animal(self.animal_body("A-001"), key=key), 409, "idempotency_conflict")
        self.assertEqual(self.count("animals"), 1)

    async def test_idempotency_scope_includes_actor_tenant_farm_and_endpoint(self):
        key = self.key()
        animal = await self.animal(self.animal_body("owner"), key=key)
        await self.animal(self.animal_body("operator"), token=OTHER_ACTOR, key=key)
        await self.animal(self.animal_body("other-farm"), farm=FARM_B, key=key)
        await self.animal(self.animal_body("other-tenant"), token=TENANT_B, key=key)
        self.assertEqual((await self.post_weight(animal["id"], key=key)).status_code, 201)
        self.assertEqual(self.count("herd_idempotency"), 5)

    async def test_weight_replay_is_exact_and_conflicting_original_units_are_not_reinterpreted(self):
        animal = await self.animal()
        key = self.key()
        body = self.weight_body(quantity="1000", unit="g")
        first = await self.post_weight(animal["id"], body, key=key)
        self.assertEqual(first.status_code, 201, first.text)
        self.instant = datetime(1900, 1, 1, tzinfo=timezone.utc)
        replay = await self.post_weight(animal["id"], body, token=RENEWED, key=key)
        self.assertEqual(replay.status_code, 200, replay.text)
        self.assertEqual(replay.json(), first.json())
        self.assert_error(await self.post_weight(animal["id"], self.weight_body(quantity="1", unit="kg"), key=key), 409, "idempotency_conflict")
        self.assertEqual(self.count("weights"), 1)

    async def test_atomic_animal_rollback_and_retry_with_same_key(self):
        self.execute("CREATE TRIGGER synthetic_idempotency_failure BEFORE INSERT ON herd_idempotency BEGIN SELECT RAISE(ABORT, 'synthetic test fault'); END")
        key = self.key()
        self.assert_error(await self.post_animal(key=key), 500, "INTERNAL_ERROR")
        for table in ("animals", "herd_audit", "herd_idempotency"):
            self.assertEqual(self.count(table), 0)
        self.execute("DROP TRIGGER synthetic_idempotency_failure")
        self.assertEqual((await self.post_animal(key=key)).status_code, 201)
        self.assertEqual(self.count("animals"), 1)

    async def test_atomic_weight_rollback_and_retry_with_same_key(self):
        animal = await self.animal()
        self.execute("CREATE TRIGGER synthetic_audit_failure BEFORE INSERT ON herd_audit WHEN NEW.event_type = 'weight.recorded' BEGIN SELECT RAISE(ABORT, 'synthetic test fault'); END")
        key = self.key()
        self.assert_error(await self.post_weight(animal["id"], key=key), 500, "INTERNAL_ERROR")
        self.assertEqual(self.count("weights"), 0)
        self.assertEqual(self.count("herd_audit"), 1)
        self.assertEqual(self.count("herd_idempotency"), 1)
        self.execute("DROP TRIGGER synthetic_audit_failure")
        self.assertEqual((await self.post_weight(animal["id"], key=key)).status_code, 201)

    async def test_weights_and_audit_have_no_update_or_delete_path(self):
        animal = await self.animal()
        weight = await self.post_weight(animal["id"])
        self.assertEqual(weight.status_code, 201)
        for query in (
            "UPDATE weights SET quantity_kg = '1'", "DELETE FROM weights",
            "UPDATE herd_audit SET event_type = 'changed'", "DELETE FROM herd_audit",
        ):
            with self.subTest(query=query):
                with self.assertRaises(sqlite3.IntegrityError):
                    self.execute(query)
        path = f"/v1/farms/{FARM_A}/animals/{animal['id']}/weights"
        for method in ("PUT", "PATCH", "DELETE"):
            self.assertEqual((await self.client.request(method, path, headers=self.headers(), json={})).status_code, 405)
        self.assertEqual(self.count("weights"), 1)

    async def test_species_and_age_modes_round_trip_with_actor_and_valid_parents(self):
        dam = await self.animal(self.animal_body("dam", birth={"mode": "known", "date": "2020-02-29"}))
        sire = await self.animal(self.animal_body("sire", sex="male"))
        cattle = await self.animal(self.animal_body("cattle", dam_id=dam["id"], sire_id=sire["id"], breed="test breed"))
        sheep_birth = {"mode": "estimated", "minimum_days": 0, "maximum_days": 0, "as_of": "2026-12-07", "source": "test"}
        sheep = await self.animal(self.animal_body("sheep", species="sheep", sex="unknown", birth=sheep_birth))
        goat = await self.animal(self.animal_body("goat", species="goat"))
        for item in (dam, sire, cattle, sheep, goat):
            self.assertEqual(item["recorded_by"], "actor-owner")
            self.assertEqual(item["version"], 1)
            self.assertEqual(item["farm_id"], FARM_A)
            self.assertNotIn("tenant_id", item)
        self.assertEqual(cattle["dam_id"], dam["id"])
        self.assertEqual(cattle["sire_id"], sire["id"])
        self.assertEqual(sheep["birth"], sheep_birth)

    async def test_exact_weight_decimal_strings_and_original_facts_persist_in_fresh_app(self):
        animal = await self.animal()
        originals = [
            ("0001.230000", "kg", "1.23"), ("1234.567", "g", "1.234567"),
            ("0.001", "g", "0.000001"), ("9999999999999999999999999999.123456", "kg", "9999999999999999999999999999.123456"),
        ]
        results = []
        for quantity, unit, expected in originals:
            response = await self.post_weight(animal["id"], self.weight_body(quantity=quantity, unit=unit, observed_at="2026-12-06T12:00Z"))
            self.assertEqual(response.status_code, 201, response.text)
            result = response.json()
            self.assertEqual((result["quantity"], result["unit"], result["quantity_kg"]), (quantity, unit, expected))
            self.assertEqual(result["recorded_by"], "actor-owner")
            results.append(result)
        fresh_app = create_app(self.db_path, self.access, clock=lambda: self.instant)
        async with self.new_client(fresh_app) as fresh_client:
            reread = await fresh_client.get(f"/v1/farms/{FARM_A}/animals/{animal['id']}", headers=self.headers())
            listing = await fresh_client.get(f"/v1/farms/{FARM_A}/animals/{animal['id']}/weights", headers=self.headers())
        self.assertEqual(reread.json(), animal)
        self.assertCountEqual(listing.json()["items"], results)
        audit = self.rows("SELECT request_json, result_json FROM herd_audit WHERE event_type = 'weight.recorded'")
        self.assertEqual(len(audit), len(originals))
        self.assertCountEqual([json.loads(row["result_json"]) for row in audit], results)
        self.assertCountEqual([json.loads(row["request_json"])["quantity"] for row in audit], [x[0] for x in originals])

    async def test_health_readiness_checks_owned_schema(self):
        self.assertEqual((await self.client.get("/health/live")).status_code, 200)
        ready = await self.client.get("/health/ready")
        self.assertEqual(ready.json(), {"status": "ready", "service": "herd", "schema_version": 2})
        self.execute("UPDATE herd_meta SET value = 'unexpected' WHERE name = 'schema_version'")
        self.assert_error(await self.client.get("/health/ready"), 503, "database_not_ready")
        self.assertEqual((await self.client.get("/health/live")).status_code, 200)

    async def test_health_readiness_rejects_missing_table(self):
        self.execute("DROP TABLE herd_idempotency")
        self.assert_error(await self.client.get("/health/ready"), 503, "database_not_ready")

    async def test_health_readiness_rejects_missing_column_or_immutability_trigger(self):
        self.execute("ALTER TABLE animals RENAME COLUMN tag_key TO unexpected_column")
        self.assert_error(await self.client.get("/health/ready"), 503, "database_not_ready")
        self.execute("ALTER TABLE animals RENAME COLUMN unexpected_column TO tag_key")
        self.execute("DROP TRIGGER weights_no_update")
        self.assert_error(await self.client.get("/health/ready"), 503, "database_not_ready")

    async def test_concurrent_duplicate_tag_creates_one_identity(self):
        barrier = threading.Barrier(2)

        def worker(key):
            async def submit():
                async with self.new_client(self.app) as client:
                    return await client.post(f"/v1/farms/{FARM_A}/animals", json=self.animal_body(), headers=self.headers(key=key))
            barrier.wait(timeout=10)
            return asyncio.run(submit())

        first, second = await asyncio.gather(asyncio.to_thread(worker, self.key()), asyncio.to_thread(worker, self.key()))
        self.assertEqual(sorted([first.status_code, second.status_code]), [201, 409], (first.text, second.text))
        self.assertEqual(self.count("animals"), 1)
        self.assertEqual(self.count("herd_audit"), 1)
        self.assertEqual(self.count("herd_idempotency"), 1)

    async def test_concurrent_same_key_weight_has_one_fact_and_one_replay(self):
        animal = await self.animal()
        key, barrier = self.key(), threading.Barrier(2)

        def worker():
            async def submit():
                async with self.new_client(self.app) as client:
                    return await client.post(
                        f"/v1/farms/{FARM_A}/animals/{animal['id']}/weights",
                        json=self.weight_body(), headers=self.headers(key=key),
                    )
            barrier.wait(timeout=10)
            return asyncio.run(submit())

        first, second = await asyncio.gather(asyncio.to_thread(worker), asyncio.to_thread(worker))
        self.assertEqual(sorted([first.status_code, second.status_code]), [200, 201], (first.text, second.text))
        self.assertEqual(first.json(), second.json())
        self.assertEqual(self.count("weights"), 1)
        self.assertEqual(self.count("herd_audit"), 2)
        self.assertEqual(self.count("herd_idempotency"), 2)


if __name__ == "__main__":
    unittest.main()
