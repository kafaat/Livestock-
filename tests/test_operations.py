"""Operations acceptance at the ASGI/SQLite boundary.

These tests send real HTTP-shaped requests through FastAPI's in-process ASGI
transport and use disposable SQLite files. Access and Herd are explicit injected
doubles: these tests do not establish network, browser, Docker or real identity
provider acceptance. The separate integration suite owns real service wiring.
"""
import asyncio
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from copy import deepcopy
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
from services.operations.app import create_app


OWNER = "synthetic_owner_token_0000000001"
VIEWER = "synthetic_viewer_token_000000001"
COLLEAGUE = "synthetic_other_actor_0000000001"
OTHER_TENANT = "synthetic_other_tenant_00000001"
ANIMAL = "11111111-1111-4111-8111-111111111111"
OTHER_ANIMAL = "22222222-2222-4222-8222-222222222222"
FARM = "synthetic-farm-a"
OTHER_FARM = "synthetic-farm-b"
BASE = f"/v1/farms/{FARM}"
NOW = datetime(2026, 1, 15, 12, 0, tzinfo=timezone.utc)


class AccessDouble:
    """Only a protocol test double; actual sessions are tested elsewhere."""
    def __init__(self):
        self.identities = {
            OWNER: ("tenant-a", "owner-a", "owner", {FARM, OTHER_FARM}),
            VIEWER: ("tenant-a", "viewer-a", "viewer", {FARM}),
            COLLEAGUE: ("tenant-a", "operator-b", "operator", {FARM}),
            OTHER_TENANT: ("tenant-b", "owner-b", "owner", {FARM}),
        }
        self.calls = []
        self.revoked = set()
        self.expired = set()

    async def authorize(self, token, farm_id, permission):
        self.calls.append((token, farm_id, permission))
        if token not in self.identities or token in self.revoked or token in self.expired:
            raise DomainError(401, "UNAUTHENTICATED", "Synthetic unavailable session")
        tenant, actor, role, farms = self.identities[token]
        if farm_id not in farms or (role == "viewer" and permission.endswith(".write")):
            raise DomainError(403, "FORBIDDEN", "Synthetic denied membership")
        return Principal(actor, tenant, farm_id, role)


class HerdDouble:
    """Owns synthetic animals, with no reads of the Herd service's database."""
    def __init__(self, access):
        self.access = access
        self.calls = []
        self.unavailable = False
        self.override = None
        self.animals = {}
        for tenant, farm, identifier in (
            ("tenant-a", FARM, ANIMAL), ("tenant-a", OTHER_FARM, OTHER_ANIMAL),
            ("tenant-b", FARM, ANIMAL),
        ):
            self.animals[(tenant, farm, identifier)] = {
                "id": identifier, "farm_id": farm,
                "birth": {"mode": "known", "date": "2025-01-01"},
            }

    async def get_animal(self, token, farm_id, animal_id):
        self.calls.append((token, farm_id, animal_id))
        if self.unavailable:
            raise DomainError(503, "HERD_UNAVAILABLE", "Synthetic Herd outage")
        if self.override is not None:
            return deepcopy(self.override)
        tenant = self.access.identities[token][0]
        try:
            return deepcopy(self.animals[(tenant, farm_id, animal_id)])
        except KeyError as exc:
            raise DomainError(404, "ANIMAL_UNAVAILABLE", "Synthetic scoped animal not found") from exc


class BarrierHerd:
    """Force two real worker threads to reach the pre-transaction animal read."""
    def __init__(self, herd, barrier):
        self.herd, self.barrier = herd, barrier

    async def get_animal(self, *args):
        animal = await self.herd.get_animal(*args)
        self.barrier.wait(timeout=10)
        return animal


class OperationsTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.temporary = tempfile.TemporaryDirectory(prefix="livestock-operations-test-")
        self.db_path = Path(self.temporary.name) / "operations.sqlite3"
        self.access = AccessDouble()
        self.herd = HerdDouble(self.access)
        self.now = NOW
        self.app = create_app(self.db_path, self.access, self.herd, clock=lambda: self.now)
        self.client = self.make_client(self.app)

    async def asyncTearDown(self):
        await self.client.aclose()
        self.temporary.cleanup()

    def make_client(self, app):
        return httpx.AsyncClient(base_url="http://operations.test",
                                transport=httpx.ASGITransport(app=app, raise_app_exceptions=False))

    async def send(self, method, path, body=None, *, key=None, token=OWNER, client=None):
        headers = {"Authorization": f"Bearer {token}"}
        if method == "POST":
            headers["Idempotency-Key"] = key or f"synthetic-{uuid4()}"
        return await (client or self.client).request(method, path, json=body, headers=headers)

    def lot_body(self, **changes):
        return {"name": "Synthetic feed", "quantity": "10", "unit": "kg",
                "total_cost": "23.45", "currency": "USD",
                "received_at": "2026-01-01T09:00:00+00:00", **changes}

    def issue_body(self, lot, **changes):
        return {"lot_id": lot["id"], "animal_id": ANIMAL, "quantity": "2", "unit": "kg",
                "occurred_at": "2026-01-02T10:00:00+00:00", "note": None, **changes}

    async def lot(self, *, key=None, token=OWNER, farm=FARM, **changes):
        response = await self.send("POST", f"/v1/farms/{farm}/feed-lots", self.lot_body(**changes),
                                   key=key, token=token)
        self.assertEqual(response.status_code, 201, response.text)
        return response.json()

    async def issue(self, lot, *, key=None, **changes):
        response = await self.send("POST", BASE + "/feed-issues", self.issue_body(lot, **changes), key=key)
        self.assertEqual(response.status_code, 201, response.text)
        return response.json()

    async def test_original_units_and_decimal_strings_remain_queryable_after_void(self):
        lot = await self.lot(quantity="5200.000", unit="g", total_cost="52.0")
        self.assertEqual((lot.get("original_quantity"), lot.get("original_unit"),
                          lot.get("original_total_cost")), ("5200.000", "g", "52.0"))
        issue = await self.issue(lot, quantity="2100.0", unit="g")
        self.assertEqual((issue.get("original_quantity"), issue.get("original_unit")), ("2100.0", "g"))
        self.assertEqual(issue["quantity_kg"], "2.1")
        response = await self.send("POST", BASE + f'/feed-issues/{issue["id"]}/void',
                                   {"expected_version": 1, "reason": "تصحيح تخصيص العلف"})
        self.assertEqual(response.status_code, 200)
        read_lot = (await self.send("GET", BASE + "/feed-lots")).json()["items"][0]
        read_issue = (await self.send("GET", BASE + "/feed-issues")).json()["items"][0]
        self.assertEqual((read_lot["original_quantity"], read_lot["original_unit"],
                          read_lot["original_total_cost"]), ("5200.000", "g", "52.0"))
        self.assertEqual((read_issue["original_quantity"], read_issue["original_unit"]), ("2100.0", "g"))
        self.assertEqual(read_issue["void_reason"], "تصحيح تخصيص العلف")
        self.assertEqual(read_issue["voided_by"], "owner-a")
        self.assertIsNotNone(read_issue["voided_at"])

    def rows(self, table):
        self.assertIn(table, {"feed_lots", "feed_issues", "audit_events", "outbox", "idempotency"})
        with closing(sqlite3.connect(self.db_path)) as con:
            con.row_factory = sqlite3.Row
            return [dict(row) for row in con.execute(f"SELECT * FROM {table}")]

    def counts(self):
        return {table: len(self.rows(table)) for table in
                ("feed_lots", "feed_issues", "audit_events", "outbox", "idempotency")}

    def assert_conservation(self, lot_id):
        lot = next(row for row in self.rows("feed_lots") if row["id"] == lot_id)
        active = [row for row in self.rows("feed_issues") if row["lot_id"] == lot_id and row["state"] == "active"]
        self.assertEqual(lot["opening_quantity_mg"], lot["remaining_quantity_mg"] + sum(r["quantity_mg"] for r in active))
        self.assertEqual(lot["total_cost_minor"], lot["remaining_cost_minor"] + sum(r["cost_minor"] for r in active))
        self.assertGreaterEqual(lot["remaining_quantity_mg"], 0)
        self.assertGreaterEqual(lot["remaining_cost_minor"], 0)
        for row in [lot, *active]:
            for name, value in row.items():
                if name.endswith(("_mg", "_minor")):
                    self.assertIs(type(value), int)

    async def test_receipt_is_acquisition_and_does_not_create_feed_expense(self):
        lot = await self.lot(quantity="50", total_cost="125.75")
        self.assertEqual(lot["opening_quantity_kg"], "50")
        self.assertEqual(lot["remaining_quantity_kg"], "50")
        self.assertEqual(lot["remaining_cost"], "125.75")
        response = await self.send("GET", BASE + "/feed-lots")
        self.assertEqual(response.json(), {"items": [lot]})
        summary = await self.send("GET", BASE + "/cost-summary")
        self.assertEqual(summary.json(), {"by_currency": [
            {"currency": "USD", "acquisition_cost": "125.75", "feed_expense": "0.00"}]})
        self.assertEqual(self.counts(), {"feed_lots": 1, "feed_issues": 0,
                                       "audit_events": 1, "outbox": 1, "idempotency": 1})
        self.assertEqual(self.herd.calls, [])
        self.assert_conservation(lot["id"])

    async def test_milligram_quantities_and_explicit_zero_cost_are_exact(self):
        lot = await self.lot(quantity="3.001", unit="g", total_cost="0")
        issue = await self.issue(lot, quantity="1.001", unit="g", note="")
        self.assertEqual(lot["opening_quantity_kg"], "0.003001")
        self.assertEqual(issue["quantity_kg"], "0.001001")
        self.assertEqual(issue["cost"], "0.00")
        self.assertEqual(issue["note"], "")
        remaining = (await self.send("GET", BASE + "/feed-lots")).json()["items"][0]
        self.assertEqual(remaining["remaining_quantity_kg"], "0.002")
        self.assertEqual(remaining["remaining_cost"], "0.00")
        facts = json.loads(self.rows("audit_events")[1]["payload_json"])["facts"]
        self.assertEqual(facts["input"]["quantity"], "1.001")
        self.assertEqual(facts["input"]["unit"], "g")
        self.assert_conservation(lot["id"])

    async def test_residual_cost_rounding_and_exact_original_void_restoration(self):
        lot = await self.lot(quantity="0.003", unit="g", total_cost="0.01")
        issues = []
        for unused in range(3):
            issues.append(await self.issue(lot, quantity="0.001", unit="g"))
            self.assert_conservation(lot["id"])
        self.assertEqual([issue["cost"] for issue in issues], ["0.00", "0.01", "0.00"])
        exhausted = (await self.send("GET", BASE + "/feed-lots")).json()["items"][0]
        self.assertEqual((exhausted["remaining_quantity_kg"], exhausted["remaining_cost"]), ("0", "0.00"))
        response = await self.send("POST", BASE + f"/feed-issues/{issues[1]['id']}/void",
                                   {"expected_version": 1, "reason": "Synthetic correction"})
        self.assertEqual(response.status_code, 200, response.text)
        restored = (await self.send("GET", BASE + "/feed-lots")).json()["items"][0]
        self.assertEqual((restored["remaining_quantity_kg"], restored["remaining_cost"]), ("0.000001", "0.01"))
        self.assert_conservation(lot["id"])
        replacement = await self.issue(lot, quantity="0.001", unit="g")
        self.assertEqual(replacement["cost"], "0.01")
        self.assert_conservation(lot["id"])

    async def test_nonterminating_cost_ratio_exhausts_all_money_without_drift(self):
        lot = await self.lot(quantity="3", total_cost="1.00")
        issues = [await self.issue(lot, quantity="1") for unused in range(3)]
        self.assertEqual([item["cost"] for item in issues], ["0.33", "0.34", "0.33"])
        self.assert_conservation(lot["id"])
        denied = await self.send("POST", BASE + "/feed-issues", self.issue_body(lot, quantity="0.000001"))
        self.assertEqual(denied.status_code, 409)
        self.assertEqual(denied.json()["error"]["code"], "INSUFFICIENT_STOCK")
        for issue in reversed(issues):
            response = await self.send("POST", BASE + f"/feed-issues/{issue['id']}/void",
                                       {"expected_version": 1, "reason": "Synthetic reversal"})
            self.assertEqual(response.status_code, 200, response.text)
            self.assert_conservation(lot["id"])
        restored = (await self.send("GET", BASE + "/feed-lots")).json()["items"][0]
        self.assertEqual((restored["remaining_quantity_kg"], restored["remaining_cost"]), ("3", "1.00"))

    async def test_void_version_replay_conflict_and_immutable_audit(self):
        lot = await self.lot()
        issue = await self.issue(lot)
        path = BASE + f"/feed-issues/{issue['id']}/void"
        wrong = await self.send("POST", path, {"expected_version": 99, "reason": "Stale edit"})
        self.assertEqual(wrong.status_code, 409)
        self.assertEqual(wrong.json()["error"]["details"]["current_version"], 1)
        body = {"expected_version": 1, "reason": "Synthetic explicit correction"}
        response = await self.send("POST", path, body, key="synthetic-void-0001")
        self.assertEqual(response.status_code, 200, response.text)
        voided = response.json()
        self.assertEqual((voided["state"], voided["version"]), ("voided", 2))
        for field in ("quantity_kg", "cost", "currency", "occurred_at", "recorded_at", "recorded_by", "note"):
            self.assertEqual(voided[field], issue[field])
        self.assertEqual(voided["void_reason"], body["reason"])
        self.assertEqual((await self.send("POST", path, body, key="synthetic-void-0001")).json(), voided)
        changed = await self.send("POST", path, {**body, "reason": "Changed"}, key="synthetic-void-0001")
        self.assertEqual(changed.status_code, 409)
        second = await self.send("POST", path, {"expected_version": 2, "reason": "Second void"})
        self.assertEqual(second.status_code, 409)
        self.assertEqual(second.json()["error"]["code"], "ISSUE_ALREADY_VOIDED")
        self.assertEqual((await self.send("GET", BASE + "/feed-issues")).json(), {"items": [voided]})
        audit = self.rows("audit_events")
        self.assertEqual(len(audit), 3)
        reversal = json.loads(audit[-1]["payload_json"])["facts"]
        self.assertEqual(reversal["original_issue"], issue)
        self.assertEqual(reversal["restored_cost"], issue["cost"])
        self.assertEqual(reversal["input"]["reason"], body["reason"])
        with closing(sqlite3.connect(self.db_path)) as con:
            with self.assertRaises(sqlite3.IntegrityError):
                con.execute("UPDATE audit_events SET payload_json='{}'")
            with self.assertRaises(sqlite3.IntegrityError):
                con.execute("DELETE FROM audit_events")
        self.assertEqual(audit, self.rows("audit_events"))
        self.assert_conservation(lot["id"])

    async def test_replays_precede_changed_stock_herd_and_time_preconditions(self):
        lot_body = self.lot_body(quantity="1", total_cost="2.00")
        first = await self.send("POST", BASE + "/feed-lots", lot_body, key="synthetic-lot-replay")
        lot = first.json()
        issue_body = self.issue_body(lot, quantity="1")
        first_issue = await self.send("POST", BASE + "/feed-issues", issue_body, key="synthetic-issue-replay")
        self.assertEqual(first_issue.status_code, 201, first_issue.text)
        original_issue = first_issue.json()
        herd_calls = len(self.herd.calls)
        self.herd.unavailable = True
        self.now = datetime(2020, 1, 1, tzinfo=timezone.utc)
        for suffix, body, key, original in (
            ("/feed-lots", lot_body, "synthetic-lot-replay", lot),
            ("/feed-issues", issue_body, "synthetic-issue-replay", original_issue),
        ):
            response = await self.send("POST", BASE + suffix, body, key=key)
            self.assertEqual(response.status_code, 200, response.text)
            self.assertEqual(response.json(), original)
        self.assertEqual(len(self.herd.calls), herd_calls)
        conflict = await self.send("POST", BASE + "/feed-issues", {**issue_body, "note": "different"},
                                   key="synthetic-issue-replay")
        self.assertEqual(conflict.status_code, 409)
        self.assertEqual(conflict.json()["error"]["code"], "IDEMPOTENCY_CONFLICT")
        self.now = NOW
        void = await self.send("POST", BASE + f"/feed-issues/{original_issue['id']}/void",
                               {"expected_version": 1, "reason": "Synthetic reversal"})
        self.assertEqual(void.status_code, 200)
        replayed = await self.send("POST", BASE + "/feed-issues", issue_body, key="synthetic-issue-replay")
        self.assertEqual(replayed.json(), original_issue)
        self.assertEqual(replayed.json()["state"], "active")
        current = (await self.send("GET", BASE + "/feed-issues")).json()["items"][0]
        self.assertEqual(current["state"], "voided")
        self.assert_conservation(lot["id"])

    async def test_every_request_and_replay_uses_current_access_decision(self):
        body = self.lot_body()
        response = await self.send("POST", BASE + "/feed-lots", body, key="synthetic-auth-replay")
        self.assertEqual(response.status_code, 201)
        for denied in (self.access.revoked, self.access.expired):
            denied.add(OWNER)
            for method, suffix, payload in (("GET", "/feed-lots", None),
                                            ("POST", "/feed-lots", body)):
                response = await self.send(method, BASE + suffix, payload, key="synthetic-auth-replay")
                self.assertEqual(response.status_code, 401, response.text)
            denied.remove(OWNER)
        identity = self.access.identities[OWNER]
        self.access.identities[OWNER] = (identity[0], identity[1], "viewer", identity[3])
        response = await self.send("POST", BASE + "/feed-lots", body, key="synthetic-auth-replay")
        self.assertEqual(response.status_code, 403)
        self.assertEqual(len(self.rows("feed_lots")), 1)
        self.assertEqual(len(self.access.calls), 6)

    async def test_idempotency_scope_includes_actor_tenant_farm_and_endpoint(self):
        key = "synthetic-shared-key"
        first = await self.lot(key=key)
        colleague = await self.lot(key=key, token=COLLEAGUE)
        foreign_tenant = await self.lot(key=key, token=OTHER_TENANT)
        foreign_farm = await self.lot(key=key, farm=OTHER_FARM)
        issue = await self.issue(first, key=key)
        self.assertEqual(len({first["id"], colleague["id"], foreign_tenant["id"], foreign_farm["id"]}), 4)
        self.assertNotEqual(first["id"], issue["id"])
        self.assertEqual(len(self.rows("idempotency")), 5)
        altered = await self.send("POST", BASE + "/feed-lots", self.lot_body(name="Changed name"), key=key)
        self.assertEqual(altered.status_code, 409)

    async def test_currency_summaries_keep_acquisition_and_issue_expense_separate(self):
        usd = await self.lot(quantity="10", total_cost="100.00", currency="USD")
        eur = await self.lot(quantity="10", total_cost="20.00", currency="EUR")
        await self.lot(quantity="1", total_cost="7.00", currency="USD")
        usd_issue = await self.issue(usd, quantity="2")
        await self.issue(eur, quantity="5")
        self.assertEqual((await self.send("GET", BASE + "/cost-summary")).json(), {"by_currency": [
            {"currency": "EUR", "acquisition_cost": "20.00", "feed_expense": "10.00"},
            {"currency": "USD", "acquisition_cost": "107.00", "feed_expense": "20.00"},
        ]})
        await self.send("POST", BASE + f"/feed-issues/{usd_issue['id']}/void",
                        {"expected_version": 1, "reason": "Synthetic currency correction"})
        self.assertEqual((await self.send("GET", BASE + "/cost-summary")).json(), {"by_currency": [
            {"currency": "EUR", "acquisition_cost": "20.00", "feed_expense": "10.00"},
            {"currency": "USD", "acquisition_cost": "107.00", "feed_expense": "0.00"},
        ]})
        self.assert_conservation(usd["id"])
        self.assert_conservation(eur["id"])

    async def test_supported_currency_codes_are_preserved_in_receipts_issues_and_summary(self):
        supported = ("SAR", "YER", "USD", "EUR", "AED", "QAR")
        for currency in supported:
            with self.subTest(currency=currency):
                lot = await self.lot(currency=currency)
                self.assertEqual(lot["currency"], currency)
                issue = await self.issue(lot)
                self.assertEqual(issue["currency"], currency)
                self.assertEqual(issue["cost"], "4.69")
                self.assert_conservation(lot["id"])
        lots = (await self.send("GET", BASE + "/feed-lots")).json()["items"]
        self.assertEqual({lot["currency"] for lot in lots}, set(supported))
        summary = (await self.send("GET", BASE + "/cost-summary")).json()
        self.assertEqual(summary, {"by_currency": [
            {"currency": currency, "acquisition_cost": "23.45", "feed_expense": "4.69"}
            for currency in sorted(supported)
        ]})

    async def test_unsupported_or_unknown_currency_codes_are_rejected_without_writes(self):
        for currency in ("OMR", "KWD", "BHD", "XYZ"):
            with self.subTest(currency=currency):
                response = await self.send("POST", BASE + "/feed-lots", self.lot_body(currency=currency))
                self.assertEqual(response.status_code, 422, response.text)
                self.assertEqual(response.json()["error"]["code"], "VALIDATION_ERROR")
                self.assertTrue(all(count == 0 for count in self.counts().values()))
        self.assertEqual((await self.send("GET", BASE + "/cost-summary")).json(), {"by_currency": []})

    async def test_cross_tenant_and_farm_lists_targets_and_summaries_are_scoped(self):
        lot = await self.lot()
        issue = await self.issue(lot)
        before = self.counts()
        for token, farm, animal in ((OWNER, OTHER_FARM, OTHER_ANIMAL), (OTHER_TENANT, FARM, ANIMAL)):
            base = f"/v1/farms/{farm}"
            for resource in ("feed-lots", "feed-issues"):
                response = await self.send("GET", base + "/" + resource, token=token)
                self.assertEqual(response.json(), {"items": []})
            self.assertEqual((await self.send("GET", base + "/cost-summary", token=token)).json(), {"by_currency": []})
            response = await self.send("POST", base + "/feed-issues", self.issue_body(lot, animal_id=animal), token=token)
            self.assertEqual(response.status_code, 404, response.text)
            response = await self.send("POST", base + f"/feed-issues/{issue['id']}/void",
                                       {"expected_version": 1, "reason": "Cross-scope attempt"}, token=token)
            self.assertEqual(response.status_code, 404, response.text)
        foreign_animal = await self.send("POST", BASE + "/feed-issues", self.issue_body(lot, animal_id=OTHER_ANIMAL))
        self.assertEqual(foreign_animal.status_code, 404)
        denied_farm = await self.send("GET", "/v1/farms/unauthorized-farm/feed-lots")
        self.assertEqual(denied_farm.status_code, 403)
        self.assertEqual(before, self.counts())
        self.assert_conservation(lot["id"])

    async def test_viewer_reads_and_denial_on_each_write_endpoint(self):
        lot = await self.lot()
        issue = await self.issue(lot)
        before = self.counts()
        for resource in ("feed-lots", "feed-issues", "cost-summary"):
            response = await self.send("GET", BASE + "/" + resource, token=VIEWER)
            self.assertEqual(response.status_code, 200)
        for path, body in ((BASE + "/feed-lots", self.lot_body()),
                           (BASE + "/feed-issues", self.issue_body(lot)),
                           (BASE + f"/feed-issues/{issue['id']}/void", {"expected_version": 1, "reason": "Viewer attempt"})):
            response = await self.send("POST", path, body, token=VIEWER)
            self.assertEqual(response.status_code, 403, response.text)
        self.assertEqual(before, self.counts())

    async def test_invalid_receipts_and_spoofed_authority_fields_have_no_effect(self):
        bad = [
            {"name": "   "}, {"quantity": "NaN"}, {"quantity": "Infinity"},
            {"quantity": "-1"}, {"quantity": "0"}, {"quantity": "1e3"},
            {"quantity": 1}, {"quantity": None}, {"quantity": "1.0000001"},
            {"quantity": "0.0001", "unit": "g"}, {"quantity": "01"},
            {"unit": "lb"}, {"total_cost": "-0.01"}, {"total_cost": "NaN"},
            {"total_cost": "Infinity"}, {"total_cost": "0.001"}, {"total_cost": 0},
            {"total_cost": False}, {"total_cost": None}, {"currency": "usd"},
            {"currency": "USD\n"}, {"currency": "US"},
            {"received_at": "2026-01-01T00:00:00"},
            {"received_at": "2026-01-01T00:00:00+00:99"},
            {"received_at": "2026-02-01T00:00:00Z"},
            {"received_at": "0001-01-01T00:00:00+01:00"},
            {"tenant_id": "spoof"}, {"actor_id": "spoof"}, {"recorded_by": "spoof"},
            {"farm_id": "spoof"}, {"role": "owner"}, {"version": 100},
        ]
        for fields in bad:
            with self.subTest(fields=fields):
                response = await self.send("POST", BASE + "/feed-lots", self.lot_body(**fields))
                self.assertEqual(response.status_code, 422, response.text)
                self.assertIn("error", response.json())
        for field in ("quantity", "total_cost", "received_at"):
            body = self.lot_body()
            del body[field]
            response = await self.send("POST", BASE + "/feed-lots", body)
            self.assertEqual(response.status_code, 422)
        self.assertTrue(all(count == 0 for count in self.counts().values()))

    async def test_invalid_issues_and_spoofed_fields_have_no_effect(self):
        lot = await self.lot()
        before = self.counts()
        invalid = [
            {"quantity": "NaN"}, {"quantity": "-1"}, {"quantity": "0"},
            {"quantity": 1.5}, {"quantity": "1e0"}, {"quantity": "1.0000001"},
            {"unit": "lb"}, {"note": 0}, {"lot_id": "not-a-uuid"},
            {"animal_id": None}, {"occurred_at": "2026-01-02T10:00:00"},
            {"occurred_at": "2026-02-01T00:00:00Z"},
            {"occurred_at": "2026-01-01T08:59:59Z"},
            {"actor_id": "spoof"}, {"tenant_id": "spoof"}, {"farm_id": "spoof"},
            {"currency": "EUR"}, {"cost": "0.00"}, {"state": "voided"},
        ]
        for fields in invalid:
            with self.subTest(fields=fields):
                response = await self.send("POST", BASE + "/feed-issues", self.issue_body(lot, **fields))
                self.assertEqual(response.status_code, 422, response.text)
        missing_note = self.issue_body(lot)
        del missing_note["note"]
        self.assertEqual((await self.send("POST", BASE + "/feed-issues", missing_note)).status_code, 422)
        self.assertEqual(before, self.counts())
        self.assert_conservation(lot["id"])

    async def test_receipt_order_and_future_compare_offset_instants(self):
        lot = await self.lot(received_at="2026-01-02T10:00:00+03:00")
        before_receipt = await self.send("POST", BASE + "/feed-issues",
                                         self.issue_body(lot, occurred_at="2026-01-02T06:59:59Z"))
        self.assertEqual(before_receipt.status_code, 422)
        self.assertEqual(before_receipt.json()["error"]["code"], "ISSUE_BEFORE_RECEIPT")
        at_receipt = await self.issue(lot, occurred_at="2026-01-02T07:00:00Z")
        self.assertEqual(at_receipt["occurred_at"], "2026-01-02T07:00:00Z")
        await self.issue(lot, occurred_at="2026-01-15T13:00:00+02:00")
        future = await self.send("POST", BASE + "/feed-issues",
                                 self.issue_body(lot, occurred_at="2026-01-15T11:00:00-02:00"))
        self.assertEqual(future.status_code, 422)
        self.assertEqual(future.json()["error"]["code"], "FUTURE_ISSUE")
        self.assert_conservation(lot["id"])

    async def test_known_birth_uses_supplied_offset_calendar_date(self):
        self.herd.animals[("tenant-a", FARM, ANIMAL)]["birth"] = {"mode": "known", "date": "2026-01-02"}
        lot = await self.lot(received_at="2026-01-01T00:00:00Z")
        before = await self.send("POST", BASE + "/feed-issues",
                                 self.issue_body(lot, occurred_at="2026-01-01T23:30:00-02:00"))
        self.assertEqual(before.status_code, 422)
        self.assertEqual(before.json()["error"]["code"], "ISSUE_BEFORE_BIRTH")
        await self.issue(lot, occurred_at="2026-01-02T00:30:00+02:00")
        self.assert_conservation(lot["id"])

    async def test_estimated_birth_uses_earliest_possible_date_and_unknown_stays_unknown(self):
        lot = await self.lot(received_at="2025-12-01T00:00:00Z")
        animal = self.herd.animals[("tenant-a", FARM, ANIMAL)]
        animal["birth"] = {"mode": "estimated", "minimum_days": 5, "maximum_days": 10,
                           "as_of": "2026-01-10", "source": "Synthetic estimate"}
        denied = await self.send("POST", BASE + "/feed-issues",
                                 self.issue_body(lot, occurred_at="2025-12-30T12:00:00Z"))
        self.assertEqual(denied.status_code, 422)
        self.assertEqual(denied.json()["error"]["code"], "ISSUE_BEFORE_BIRTH")
        await self.issue(lot, occurred_at="2025-12-31T12:00:00Z")
        animal["birth"] = {"mode": "unknown"}
        await self.issue(lot, occurred_at="2025-12-02T12:00:00Z")
        self.assert_conservation(lot["id"])

    async def test_herd_unavailable_or_invalid_response_fails_without_writes(self):
        lot = await self.lot()
        before = self.counts()
        self.herd.unavailable = True
        response = await self.send("POST", BASE + "/feed-issues", self.issue_body(lot))
        self.assertEqual(response.status_code, 503)
        self.herd.unavailable = False
        for animal in (
            {"id": ANIMAL, "farm_id": OTHER_FARM, "birth": {"mode": "unknown"}},
            {"id": OTHER_ANIMAL, "farm_id": FARM, "birth": {"mode": "unknown"}},
            {"id": ANIMAL, "farm_id": FARM, "birth": {"mode": "estimated", "minimum_days": 5,
             "maximum_days": -1, "as_of": "2026-01-01"}},
            {"id": ANIMAL, "farm_id": FARM},
        ):
            self.herd.override = animal
            response = await self.send("POST", BASE + "/feed-issues", self.issue_body(lot))
            self.assertEqual(response.status_code, 503, response.text)
        self.assertEqual(before, self.counts())
        self.assert_conservation(lot["id"])

    async def test_atomic_rollback_at_each_before_commit_boundary(self):
        async def failing_request(stage, path, body, key):
            def fault(current_stage):
                if stage == current_stage:
                    raise RuntimeError("synthetic injected transaction fault")
            app = create_app(self.db_path, self.access, self.herd, clock=lambda: self.now, failure_hook=fault)
            async with self.make_client(app) as client:
                response = await self.send("POST", path, body, key=key, client=client)
            self.assertEqual(response.status_code, 500, response.text)
            self.assertEqual(response.json()["error"]["code"], "INTERNAL_ERROR")
            self.assertNotIn("injected", response.text)

        lot_body = self.lot_body()
        await failing_request("feed_lot.before_commit", BASE + "/feed-lots", lot_body, "synthetic-fault-lot")
        self.assertTrue(all(count == 0 for count in self.counts().values()))
        response = await self.send("POST", BASE + "/feed-lots", lot_body, key="synthetic-fault-lot")
        self.assertEqual(response.status_code, 201, response.text)
        lot = response.json()
        before = self.counts()
        lot_before = self.rows("feed_lots")
        issue_body = self.issue_body(lot)
        await failing_request("feed_issue.before_commit", BASE + "/feed-issues", issue_body, "synthetic-fault-issue")
        self.assertEqual(before, self.counts())
        self.assertEqual(lot_before, self.rows("feed_lots"))
        response = await self.send("POST", BASE + "/feed-issues", issue_body, key="synthetic-fault-issue")
        self.assertEqual(response.status_code, 201, response.text)
        issue = response.json()
        before, issue_before, lot_before = self.counts(), self.rows("feed_issues"), self.rows("feed_lots")
        path = BASE + f"/feed-issues/{issue['id']}/void"
        body = {"expected_version": 1, "reason": "Synthetic correction"}
        await failing_request("feed_issue_void.before_commit", path, body, "synthetic-fault-void")
        self.assertEqual(before, self.counts())
        self.assertEqual(issue_before, self.rows("feed_issues"))
        self.assertEqual(lot_before, self.rows("feed_lots"))
        retry = await self.send("POST", path, body, key="synthetic-fault-void")
        self.assertEqual(retry.status_code, 200, retry.text)
        self.assertEqual(retry.json()["state"], "voided")
        self.assertEqual(self.counts(), {"feed_lots": 1, "feed_issues": 1,
                                       "audit_events": 3, "outbox": 3, "idempotency": 3})
        self.assert_conservation(lot["id"])

    def competing_requests(self, bodies, keys, *, path=None, synchronize_herd=True):
        barrier = threading.Barrier(2)
        herd = BarrierHerd(self.herd, barrier) if synchronize_herd else self.herd
        apps = [create_app(self.db_path, self.access, herd, clock=lambda: NOW) for unused in range(2)]

        def run(index):
            async def submit():
                async with self.make_client(apps[index]) as client:
                    if not synchronize_herd:
                        barrier.wait(timeout=10)
                    response = await self.send("POST", path or BASE + "/feed-issues", bodies[index],
                                               key=keys[index], client=client)
                    return response.status_code, response.json()
            return asyncio.run(submit())

        with ThreadPoolExecutor(max_workers=2) as pool:
            futures = [pool.submit(run, index) for index in range(2)]
            return [future.result(timeout=15) for future in futures]

    async def test_concurrent_competing_issues_cannot_overdraw_stock_or_cost(self):
        lot = await self.lot(quantity="1", total_cost="10.00")
        bodies = [self.issue_body(lot, quantity="0.75") for unused in range(2)]
        responses = self.competing_requests(bodies, ["synthetic-compete-one", "synthetic-compete-two"])
        self.assertEqual(sorted(status for status, body in responses), [201, 409], responses)
        loser = next(body for status, body in responses if status == 409)
        self.assertEqual(loser["error"]["code"], "INSUFFICIENT_STOCK")
        actual = (await self.send("GET", BASE + "/feed-lots")).json()["items"][0]
        self.assertEqual((actual["remaining_quantity_kg"], actual["remaining_cost"]), ("0.25", "2.50"))
        self.assertEqual(len(self.rows("feed_issues")), 1)
        self.assertEqual(len(self.rows("outbox")), 2)
        self.assert_conservation(lot["id"])

    async def test_concurrent_identical_issue_key_creates_one_effect(self):
        lot = await self.lot(quantity="1", total_cost="10.00")
        bodies = [self.issue_body(lot, quantity="1") for unused in range(2)]
        responses = self.competing_requests(bodies, ["synthetic-identical-key", "synthetic-identical-key"])
        self.assertEqual(sorted(status for status, body in responses), [200, 201], responses)
        self.assertEqual(responses[0][1], responses[1][1])
        self.assertEqual(self.counts(), {"feed_lots": 1, "feed_issues": 1,
                                       "audit_events": 2, "outbox": 2, "idempotency": 2})
        self.assert_conservation(lot["id"])

    async def test_concurrent_distinct_voids_restore_original_effect_only_once(self):
        lot = await self.lot(quantity="1", total_cost="10.00")
        issue = await self.issue(lot, quantity="0.5")
        bodies = [{"expected_version": 1, "reason": "Synthetic parallel correction"} for unused in range(2)]
        responses = self.competing_requests(bodies, ["synthetic-void-one", "synthetic-void-two"],
                                           path=BASE + f"/feed-issues/{issue['id']}/void", synchronize_herd=False)
        self.assertEqual(sorted(status for status, body in responses), [200, 409], responses)
        actual = (await self.send("GET", BASE + "/feed-lots")).json()["items"][0]
        self.assertEqual((actual["remaining_quantity_kg"], actual["remaining_cost"]), ("1", "10.00"))
        self.assertEqual(self.counts(), {"feed_lots": 1, "feed_issues": 1,
                                       "audit_events": 3, "outbox": 3, "idempotency": 3})
        self.assert_conservation(lot["id"])

    async def test_fresh_app_instance_reads_persisted_facts_and_replays(self):
        lot = await self.lot(key="synthetic-persisted-lot")
        issue = await self.issue(lot)
        second = create_app(self.db_path, self.access, self.herd, clock=lambda: self.now)
        async with self.make_client(second) as client:
            read = await self.send("GET", BASE + "/feed-issues", client=client)
            self.assertEqual(read.json(), {"items": [issue]})
            replayed = await self.send("POST", BASE + "/feed-lots", self.lot_body(),
                                       key="synthetic-persisted-lot", client=client)
            self.assertEqual(replayed.status_code, 200)
            self.assertEqual(replayed.json(), lot)
            actual_lot = (await self.send("GET", BASE + "/feed-lots", client=client)).json()["items"][0]
            self.assertEqual(actual_lot["remaining_quantity_kg"], "8")
        events = {row["id"]: row for row in self.rows("audit_events")}
        for item in self.rows("outbox"):
            self.assertEqual(item["payload_json"], events[item["event_id"]]["payload_json"])
            self.assertIsNone(item["published_at"])
        self.assertNotIn(OWNER, json.dumps(self.rows("audit_events")))
        self.assert_conservation(lot["id"])

    async def test_health_readiness_checks_the_owned_schema(self):
        live = await self.client.get("/health/live")
        ready = await self.client.get("/health/ready")
        self.assertEqual(live.status_code, 200)
        self.assertEqual(ready.status_code, 200)
        self.assertEqual(ready.json()["schema_version"], 1)
        with closing(sqlite3.connect(self.db_path)) as con:
            con.execute("DROP TABLE outbox")
            con.commit()
        failed = await self.client.get("/health/ready")
        self.assertEqual(failed.status_code, 503)
        self.assertEqual(failed.json()["error"]["code"], "DATABASE_NOT_READY")
        self.assertEqual((await self.client.get("/health/live")).status_code, 200)

    async def test_missing_or_invalid_key_and_bearer_are_rejected(self):
        no_token = await self.client.get(BASE + "/feed-lots")
        self.assertEqual(no_token.status_code, 401)
        malformed = await self.client.get(BASE + "/feed-lots", headers={"Authorization": "Bearer too-short"})
        self.assertEqual(malformed.status_code, 401)
        for key in (None, "short", "invalid/key"):
            headers = {"Authorization": "Bearer " + OWNER}
            if key is not None:
                headers["Idempotency-Key"] = key
            response = await self.client.post(BASE + "/feed-lots", json=self.lot_body(), headers=headers)
            self.assertEqual(response.status_code, 400)
        lot = await self.lot()
        no_key_issue = await self.client.post(BASE + "/feed-issues", json=self.issue_body(lot),
                                              headers={"Authorization": "Bearer " + OWNER})
        self.assertEqual(no_key_issue.status_code, 400)
        self.assertEqual(len(self.herd.calls), 0)
        issue = await self.issue(lot)
        no_key_void = await self.client.post(BASE + f"/feed-issues/{issue['id']}/void",
                                             json={"expected_version": 1, "reason": "Synthetic correction"},
                                             headers={"Authorization": "Bearer " + OWNER})
        self.assertEqual(no_key_void.status_code, 400)
        self.assertEqual(self.rows("feed_issues")[0]["state"], "active")

    async def test_void_rejects_missing_null_zero_and_spoofed_fields(self):
        lot = await self.lot()
        issue = await self.issue(lot)
        before = self.counts()
        for body in ({"reason": "x"}, {"expected_version": None, "reason": "x"},
                     {"expected_version": 0, "reason": "x"}, {"expected_version": True, "reason": "x"},
                     {"expected_version": "1", "reason": "x"}, {"expected_version": 1},
                     {"expected_version": 1, "reason": None}, {"expected_version": 1, "reason": " "},
                     {"expected_version": 1, "reason": "x", "actor_id": "spoof"},
                     {"expected_version": 1, "reason": "x", "restored_cost": "0.00"}):
            response = await self.send("POST", BASE + f"/feed-issues/{issue['id']}/void", body)
            self.assertEqual(response.status_code, 422, response.text)
        self.assertEqual(before, self.counts())

    async def test_integer_bounds_and_currency_totals_avoid_database_sum_overflow(self):
        lot = await self.lot(quantity="9223372036854.775807", total_cost="92233720368547758.07")
        issue = await self.issue(lot, quantity="9223372036854.775807")
        self.assertEqual(issue["cost"], "92233720368547758.07")
        await self.lot(quantity="1", total_cost="92233720368547758.07")
        summary = (await self.send("GET", BASE + "/cost-summary")).json()
        self.assertEqual(summary, {"by_currency": [{"currency": "USD",
                         "acquisition_cost": "184467440737095516.14", "feed_expense": "92233720368547758.07"}]})
        for changes in ({"quantity": "9223372036854.775808"}, {"total_cost": "92233720368547758.08"}):
            response = await self.send("POST", BASE + "/feed-lots", self.lot_body(**changes))
            self.assertEqual(response.status_code, 422, response.text)
        self.assert_conservation(lot["id"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
