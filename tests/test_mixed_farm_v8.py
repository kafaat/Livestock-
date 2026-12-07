"""C09 mixed-farm period evidence through real Access, Core, Supply and Economics.

The reference amounts are independently written, hand-calculated expectations.
Only transport is ASGI; these tests do not establish device or field acceptance.
"""
import json
import os
from pathlib import Path
import unittest
from uuid import uuid4

import httpx

from services.access.app import provision
from services.economics.app import create_app as economics_app
from services.economics.evidence import CoreEvidenceClient, SupplyEvidenceClient
from tests import test_production_economics_v7 as fixture


START, MID, END = fixture.START, fixture.MID, fixture.END
LATER = "2026-12-06T08:00:00Z"
REFERENCE = {
    "period": {"from_at": START, "until_at": END},
    "basis": "sale",
    "shared_expense": "0.05",
    "shared_weights": ["1", "1", "1"],
    "by_species_activity": [
        {"species": "goat", "activity": "dairy", "direct_expense": "10.01", "allocated_expense": "0.02",
         "documented_expense": "10.03", "recorded_sales": "100.10", "recorded_invoices": "80.08",
         "cash_collected": "30.03", "sale_contribution": "90.07", "invoice_contribution": "70.05"},
        {"species": "sheep", "activity": "breeding", "direct_expense": "20.02", "allocated_expense": "0.02",
         "documented_expense": "20.04", "recorded_sales": "200.20", "recorded_invoices": "150.15",
         "cash_collected": "70.07", "sale_contribution": "180.16", "invoice_contribution": "130.11"},
        {"species": "cattle", "activity": "fattening", "direct_expense": "30.03", "allocated_expense": "0.01",
         "documented_expense": "30.04", "recorded_sales": "300.30", "recorded_invoices": "250.25",
         "cash_collected": "125.12", "sale_contribution": "270.26", "invoice_contribution": "220.21"},
    ],
    "farm": {"currency": "SAR", "direct_expense": "60.06", "allocated_expense": "0.05",
             "documented_expense": "60.11", "recorded_sales": "600.60", "recorded_invoices": "480.48",
             "cash_collected": "225.22", "sale_contribution": "540.49", "invoice_contribution": "420.37"},
    "quantities": {"provided_kg_per_animal": "4", "consumed_kg_per_animal": "3", "consumed_dm_kg_per_animal": "2.4"},
    "net_profit": None,
}


class MixedFarmV8Tests(unittest.IsolatedAsyncioTestCase):
    asyncSetUp = fixture.ProductionEconomicsTests.asyncSetUp
    client = fixture.ProductionEconomicsTests.client
    req = fixture.ProductionEconomicsTests.req
    animal = fixture.ProductionEconomicsTests.animal
    ration = fixture.ProductionEconomicsTests.ration
    issue = fixture.ProductionEconomicsTests.issue
    feeding_body = fixture.ProductionEconomicsTests.feeding_body
    relay = fixture.ProductionEconomicsTests.relay
    enable_reports = fixture.ProductionEconomicsTests.enable_reports
    session = fixture.ProductionEconomicsTests.session
    disposition = fixture.ProductionEconomicsTests.disposition
    allocate = fixture.ProductionEconomicsTests.allocate

    async def report(self, **params):
        return await self.req(self.economics_http, "reports/farm-cycle", params={
            "from_at": START, "until_at": END, "revenue_basis": "sale", **params})

    async def financial(self, kind, amount, species="goat", activity="dairy", **changes):
        return await self.req(self.economics_http, "financial-records", {
            "kind": kind, "ledger_owner": "local_operational", "occurred_at": MID,
            "reference": str(uuid4()), "currency": "SAR", "amount": amount,
            "species": species, "activity": activity, **changes})

    async def mixed_fixture(self):
        self.enable_reports()
        data = {"animals": {}, "issues": {}, "sales": {}, "invoices": {}, "collections": {}}
        for expected in REFERENCE["by_species_activity"]:
            species, activity = expected["species"], expected["activity"]
            animal, ration = await self.animal(species), await self.ration(species, activity)
            issue = await self.issue(animal, cost=expected["direct_expense"])
            await self.req(self.supply_http, "feedings", self.feeding_body(animal, ration, issue))
            data["animals"][species], data["issues"][species] = animal, issue
            data["sales"][species] = await self.financial("sale", expected["recorded_sales"], species, activity)
            invoice = await self.financial("invoice", expected["recorded_invoices"], species, activity)
            data["invoices"][species] = invoice
            data["collections"][species] = await self.financial("collection", expected["cash_collected"],
                                                                species, activity, invoice_id=invoice["id"])
        shared = await self.issue(data["animals"]["goat"], quantity="5", cost="0.05")
        events = await self.relay()
        source = next(item["envelope"] for item in events if item["envelope"]["resource_id"] == shared["id"])
        centers = [{"center_id": str(index + 1).zfill(2) + "-" + row["species"], "weight": "1",
                    "source": "signed farm allocation sheet row " + str(index + 1),
                    "species": row["species"], "activity": row["activity"]}
                   for index, row in enumerate(REFERENCE["by_species_activity"])]
        allocation = await self.allocate("unused", "goat", "dairy", [source["event_id"]], centers=centers)
        data.update(shared=shared, allocation=allocation, source_event=source)
        return data

    async def test_three_species_reference_reconciles_basis_cash_and_allocated_sources_once(self):
        data = await self.mixed_fixture()
        actual = await self.report()
        total = actual["by_currency"][0]
        for name, value in REFERENCE["farm"].items():
            if name not in {"sale_contribution", "invoice_contribution"}:
                self.assertEqual(total[name], value, name)
        self.assertEqual(total["documented_contribution"], "540.49")
        self.assertEqual(total["contribution_scope"], "selected_documented_revenue_less_selected_confirmed_expenses")
        self.assertEqual(total["financial_record_counts"], {"sale": 3, "invoice": 3, "collection": 3})
        self.assertIsNone(total["net_profit"])
        by_dimension = {(row["species"], row["activity"]): row for row in actual["by_species_activity"]}
        for expected in REFERENCE["by_species_activity"]:
            row = by_dimension[(expected["species"], expected["activity"])]
            for name in ("direct_expense", "allocated_expense", "documented_expense", "recorded_sales", "recorded_invoices", "cash_collected"):
                self.assertEqual(row[name], expected[name])
            self.assertEqual(row["documented_contribution"], expected["sale_contribution"])
        allocated = [row for row in actual["expense_sources"] if row["source_event_id"] == data["source_event"]["event_id"]]
        self.assertEqual([row["amount"] for row in allocated], ["0.02", "0.02", "0.01"])
        self.assertTrue(all(row["attribution"] == "allocated" for row in allocated))
        self.assertEqual(actual["coverage"]["distinct_selected_expense_sources"], 4)
        self.assertEqual(len(actual["expense_sources"]), 6)
        self.assertEqual(len(actual["financial_sources"]), 9)
        self.assertTrue(actual["coverage"]["synchronized"])
        self.assertFalse(actual["coverage"]["full_operating_costs_verified"])
        self.assertFalse(actual["coverage"]["full_revenues_verified"])
        self.assertIsNone(actual["net_profit"])
        for feed in actual["feeding_by_species_activity"]:
            self.assertEqual((feed["consumed_kg"], feed["consumed_dm_kg"], feed["unit"]), ("3", "2.4", "kg"))
            self.assertEqual(feed["denominators"][0]["headcount"], 1)
        invoiced = await self.report(revenue_basis="invoice")
        self.assertEqual(invoiced["by_currency"][0]["documented_contribution"], "420.37")
        self.assertEqual(invoiced["by_currency"][0]["cash_collected"], "225.22")
        await self.relay()
        replay = await self.report()
        self.assertEqual(replay["by_currency"], actual["by_currency"])
        self.assertEqual(replay["expense_sources"], actual["expense_sources"])
        directory = os.environ.get("LIVESTOCK_MIXED_EVIDENCE_DIR")
        if directory:
            root = Path(directory)
            root.mkdir(parents=True, exist_ok=True)
            (root / "hand_calculated_reference.json").write_text(json.dumps(REFERENCE, indent=2) + "\n")
            (root / "mixed_cycle_actual.json").write_text(json.dumps(actual, indent=2) + "\n")

    async def test_later_financial_reversals_and_expense_return_restate_original_period(self):
        data = await self.mixed_fixture()
        reversal_ids = []
        for record in (data["sales"]["goat"], data["collections"]["goat"], data["invoices"]["goat"]):
            reversed_record = await self.req(self.economics_http, "financial-records/" + record["id"] + "/reverse",
                {"reason": "correction after original reporting period", "expected_version": 1})
            reversal_ids.append(reversed_record["id"])
        reversed_report = await self.report()
        total = reversed_report["by_currency"][0]
        self.assertEqual((total["recorded_sales"], total["recorded_invoices"], total["cash_collected"]),
                         ("500.50", "400.40", "195.19"))
        self.assertEqual(total["documented_contribution"], "440.39")
        self.assertEqual(set(reversed_report["provenance"]["financial_reversal_ids"]), set(reversal_ids))
        shared = data["shared"]
        correction = await self.req(self.supply_http, f"feed-lots/{shared['lot_id']}/movements", {
            "kind": "return", "issue_id": shared["id"], "quantity": "1", "unit": "kg", "expected_version": 2,
            "occurred_at": LATER, "reason": "unused shared source returned after report period"})
        await self.relay()
        corrected = await self.report()
        total = corrected["by_currency"][0]
        self.assertEqual((total["documented_expense"], total["allocated_expense"], total["unattributed_expense"]),
                         ("60.10", "0.00", "0.04"))
        self.assertIsNone(total["documented_contribution"])
        self.assertTrue(all(row["documented_contribution"] is None for row in corrected["by_species_activity"]))
        self.assertEqual(corrected["allocation_reviews"][0]["reason"], "source_corrected")
        self.assertEqual(corrected["allocation_reviews"][0]["allocation_id"], data["allocation"]["id"])
        self.assertEqual(len(corrected["provenance"]["correction_event_ids"]), 1)
        later = await self.report(from_at=END, until_at="2026-12-07T08:00:00Z")
        self.assertEqual(later["by_currency"], [])
        self.assertEqual(later["financial_sources"], [])

    async def test_contiguous_but_lagging_receipts_and_missing_middle_never_publish_contribution(self):
        self.enable_reports()
        animal, ration = await self.animal(), await self.ration(activity="dairy")
        issue = await self.issue(animal)
        await self.req(self.supply_http, "feedings", self.feeding_body(animal, ration, issue))
        await self.financial("sale", "30.00")
        events = (await self.req(self.supply_http, "outbox"))["items"]
        await self.relay(skip=(events[-1]["envelope"]["event_id"],))
        partial = await self.report()
        self.assertEqual(partial["coverage"]["missing_event_sequences"], 0)
        self.assertFalse(partial["coverage"]["synchronized"])
        self.assertEqual(partial["coverage"]["pending_tail_sequences"], 1)
        self.assertIsNone(partial["by_currency"][0]["documented_contribution"])
        await self.relay()
        self.assertEqual((await self.report())["by_currency"][0]["documented_contribution"], "18.00")
        second = await self.issue(animal, cost="5.00")
        third = await self.issue(animal, cost="7.00")
        events = (await self.req(self.supply_http, "outbox"))["items"]
        skipped = next(item["envelope"]["event_id"] for item in events if item["envelope"]["resource_id"] == second["id"])
        await self.relay(skip=(skipped,))
        gap = await self.report()
        self.assertEqual(gap["coverage"]["missing_event_sequences"], 1)
        self.assertFalse(gap["coverage"]["synchronized"])
        self.assertIsNone(gap["by_currency"][0]["documented_contribution"])

    async def test_species_activity_filters_keep_unattributed_evidence_and_currency_separation(self):
        data = await self.mixed_fixture()
        unknown = await self.issue(data["animals"]["goat"], cost="9.00")
        unidentified = await self.financial("sale", "5.00", species=None, activity=None)
        await self.financial("sale", "8.00", "goat", "dairy", currency="USD")
        await self.relay()
        report = await self.report(species="goat", activity="dairy")
        rows = {row["currency"]: row for row in report["by_currency"]}
        self.assertEqual(rows["SAR"]["documented_expense"], "10.03")
        self.assertEqual(rows["SAR"]["recorded_sales"], "100.10")
        self.assertEqual(rows["USD"]["recorded_sales"], "8.00")
        self.assertIsNone(rows["USD"]["documented_expense"])
        self.assertIsNone(rows["USD"]["documented_contribution"])
        self.assertIsNone(rows["SAR"]["documented_contribution"])
        self.assertIn("unresolved_dimension_attribution", rows["SAR"]["contribution_reasons"])
        self.assertEqual(report["unattributed_evidence"]["expenses"][0]["resource_id"], unknown["id"])
        self.assertEqual(report["unattributed_evidence"]["financial_records"][0]["record_id"], unidentified["id"])
        self.assertEqual({row["species"] for row in report["feeding_by_species_activity"]}, {"goat"})

    async def test_milk_sessions_preserve_units_levels_effective_corrections_and_observation_scope(self):
        self.enable_reports()
        sessions = []
        for species, unit, quantity in (("goat", "L", "10"), ("sheep", "kg", "5"), ("cattle", "L", "20")):
            animal = await self.animal(species)
            session = await self.session(animal, quantity=quantity, unit=unit)
            sessions.append(session)
            await self.disposition(session, 1, "sold", "2")
        goat = sessions[0]
        correction = await self.req(self.core_http, f"milk/sessions/{goat['id']}/corrections", {
            "expected_version": 2, "target_type": "production", "target_id": goat["id"], "quantity": "9",
            "unit": "L", "corrected_at": LATER, "source": "corrected calibrated meter sheet",
            "reference": str(uuid4()), "reason": "transcription correction"})
        group = await self.req(self.core_http, "groups", {"name": "Goat recorded group", "species": "goat",
            "counted_headcount": 2, "effective_at": START})
        for level, subject in (("group", group["id"]), ("tank", "tank-1")):
            await self.req(self.core_http, "milk/sessions", {"session_ref": str(uuid4()), "level": level,
                "subject_id": subject, "species": "goat", "activity": "dairy", "quantity": "9", "unit": "L",
                "interval_start": START, "interval_end": END, "source": "parallel measured level", "calibration_ref": "meter"})
        report = await self.report()
        rows = {(row["species"], row["measurement_level"], row["unit"]): row for row in report["milk_by_species_activity"]}
        self.assertEqual(len(rows), 5)
        self.assertEqual(rows[("goat", "individual", "L")]["sum_documented_produced_quantity"], "9")
        self.assertEqual(rows[("sheep", "individual", "kg")]["sum_documented_produced_quantity"], "5")
        self.assertEqual(rows[("cattle", "individual", "L")]["sum_documented_produced_quantity"], "20")
        for row in rows.values():
            self.assertIsNone(row["verified_unique_farm_production"])
            self.assertFalse(row["additive_across_measurement_levels"])
        self.assertIn("multiple_measurement_levels", rows[("goat", "individual", "L")]["reasons"])
        self.assertIn(correction["id"], rows[("goat", "individual", "L")]["correction_ids"])
        self.assertEqual(report["financial_sources"], [])
        partial = await self.report(from_at=MID)
        self.assertTrue(all(row["sum_documented_produced_quantity"] is None for row in partial["milk_by_species_activity"]))
        self.assertTrue(all("session_crosses_report_period" in row["reasons"] for row in partial["milk_by_species_activity"]))

    async def test_live_roles_foreign_farm_invalid_period_and_client_amounts_are_not_authority(self):
        self.enable_reports()
        for role, expected_status in (("accountant", 200), ("viewer", 200), ("storekeeper", 403), ("veterinarian", 403)):
            provision(self.access_db, username=role, password=fixture.PASSWORD, display_name=role, role=role,
                      tenant_id=self.owner["tenant_id"], farm_id=self.farm)
            token = (await self.auth_client.post("/v1/login", json={"username": role, "password": fixture.PASSWORD})).json()["access_token"]
            with self.subTest(role=role):
                await self.req(self.economics_http, "reports/farm-cycle", params={"from_at": START, "until_at": END,
                    "revenue_basis": "sale"}, token=token, status=expected_status)
        await self.req(self.economics_http, "reports/farm-cycle", params={"from_at": START, "until_at": END,
            "revenue_basis": "sale"}, token=self.other_token, status=403)
        empty = await self.req(self.economics_http, "reports/farm-cycle", params={"from_at": START, "until_at": END,
            "revenue_basis": "sale"}, token=self.other_token, farm=self.other["farm_id"])
        self.assertEqual(empty["by_currency"], [])
        for changes in ({"from_at": END}, {"until_at": "2027-01-01T00:00:00Z"}, {"amount": "999999"}, {"revenue_basis": "cash"}):
            await self.req(self.economics_http, "reports/farm-cycle", params={"from_at": START, "until_at": END,
                "revenue_basis": "sale", **changes}, status=422)
        await self.auth_client.post("/v1/logout", headers={"Authorization": "Bearer " + self.token})
        await self.req(self.economics_http, "reports/farm-cycle", params={"from_at": START, "until_at": END,
            "revenue_basis": "sale"}, status=401)

    async def test_allocation_cannot_relabel_known_session_or_hide_period_mismatch_and_acquisition(self):
        self.enable_reports()
        animal, ration = await self.animal(), await self.ration(activity="dairy")
        session = await self.session(animal)
        issue = await self.issue(animal)
        await self.req(self.supply_http, "feedings", self.feeding_body(animal, ration, issue))
        await self.financial("sale", "30.00", occurred_at=START)
        await self.req(self.supply_http, "feed-lots", {"name": "Unused acquisition inside period", "quantity": "100",
            "unit": "kg", "total_cost": "1000.00", "currency": "SAR", "received_at": MID})
        events = await self.relay()
        event = next(item["envelope"] for item in events if item["envelope"]["resource_id"] == issue["id"])
        await self.allocate(session["id"], "cattle", "dairy", [event["event_id"]])
        wrong_species = await self.report()
        self.assertEqual(wrong_species["by_currency"][0]["documented_expense"], "12.00")
        self.assertEqual(wrong_species["by_currency"][0]["unattributed_expense"], "12.00")
        self.assertEqual(wrong_species["allocation_reviews"][0]["reason"], "allocation_session_dimensions_mismatch")
        self.assertEqual(len(wrong_species["expense_sources"]), 1)
        self.assertIsNone(wrong_species["by_currency"][0]["documented_contribution"])
        narrow = await self.report(until_at=MID)
        self.assertEqual(narrow["by_currency"][0]["documented_expense"], "12.00")
        self.assertEqual(narrow["by_currency"][0]["unattributed_expense"], "12.00")
        self.assertEqual(len(narrow["expense_sources"]), 1)
        self.assertIsNone(narrow["feeding_by_species_activity"][0]["consumed_kg"])

    async def test_revocation_after_actual_source_read_prevents_returning_report(self):
        self.enable_reports()
        owner_transport = httpx.ASGITransport(app=self.supply)
        auth_client, token = self.auth_client, self.token

        class RevokeAfterOwnerRead(httpx.AsyncBaseTransport):
            async def handle_async_request(self, request):
                response = await owner_transport.handle_async_request(request)
                if request.url.path.endswith("/production-evidence") and response.status_code == 200:
                    await auth_client.post("/v1/logout", headers={"Authorization": "Bearer " + token})
                return response

        app = economics_app(self.root / "economics.sqlite", self.authority, clock=lambda: fixture.NOW,
            core_client=CoreEvidenceClient("http://core", transport=httpx.ASGITransport(app=self.core)),
            supply_client=SupplyEvidenceClient("http://supply", transport=RevokeAfterOwnerRead()))
        client = self.client(app, "revocation-economics")
        response = await self.req(client, "reports/farm-cycle", params={"from_at": START, "until_at": END,
            "revenue_basis": "sale"}, status=401)
        self.assertEqual(response["error"]["code"], "SESSION_EXPIRED")

    async def test_known_plan_outside_period_cannot_be_used_as_current_attribution(self):
        self.enable_reports()
        group = await self.req(self.core_http, "groups", {"name": "Earlier goat group", "species": "goat",
            "counted_headcount": 2, "effective_at": START})
        plan = await self.req(self.core_http, "grazing/plans", {"group_id": group["id"], "pasture": "North",
            "starts_at": START, "ends_at": MID, "source": "earlier plan"})
        animal = await self.animal()
        issue = await self.issue(animal, when=MID)
        events = await self.relay()
        event = next(item["envelope"] for item in events if item["envelope"]["resource_id"] == issue["id"])
        await self.allocate(plan["id"], "goat", "maintenance", [event["event_id"]], period_start=MID)
        report = await self.report(from_at=MID)
        self.assertEqual(report["by_currency"][0]["documented_expense"], "12.00")
        self.assertEqual(report["by_currency"][0]["allocated_expense"], "0.00")
        self.assertEqual(report["by_currency"][0]["unattributed_expense"], "12.00")
        self.assertEqual(report["allocation_reviews"][0]["reason"], "allocation_plan_dimensions_mismatch")


if __name__ == "__main__":
    unittest.main()
