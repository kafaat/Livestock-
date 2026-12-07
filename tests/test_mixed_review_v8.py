"""Independent mixed-cycle review regressions using real local owner services.

Expected amounts are stated directly. Only the HTTP transport is ASGI.
"""
import json
import os
from pathlib import Path
import unittest
from uuid import uuid4

from tests import test_mixed_farm_v8 as mixed


class MixedReviewV8Tests(unittest.IsolatedAsyncioTestCase):
    asyncSetUp = mixed.MixedFarmV8Tests.asyncSetUp
    client = mixed.MixedFarmV8Tests.client
    req = mixed.MixedFarmV8Tests.req
    animal = mixed.MixedFarmV8Tests.animal
    ration = mixed.MixedFarmV8Tests.ration
    issue = mixed.MixedFarmV8Tests.issue
    feeding_body = mixed.MixedFarmV8Tests.feeding_body
    relay = mixed.MixedFarmV8Tests.relay
    enable_reports = mixed.MixedFarmV8Tests.enable_reports
    session = mixed.MixedFarmV8Tests.session
    allocate = mixed.MixedFarmV8Tests.allocate
    financial = mixed.MixedFarmV8Tests.financial
    report = mixed.MixedFarmV8Tests.report

    def evidence(self, name, actual):
        directory = os.environ.get("LIVESTOCK_MIXED_REVIEW_EVIDENCE_DIR")
        if directory:
            path = Path(directory)
            path.mkdir(parents=True, exist_ok=True)
            (path / (name + ".json")).write_text(json.dumps(actual, indent=2) + "\n")

    async def qualified_sale_and_expense(self):
        self.enable_reports()
        animal, ration = await self.animal(), await self.ration(activity="dairy")
        issue = await self.issue(animal, cost="12.00")
        await self.req(self.supply_http, "feedings", self.feeding_body(animal, ration, issue))
        await self.financial("sale", "30.00")
        await self.relay()
        return animal, issue

    async def test_unselected_invoice_does_not_change_sale_contribution(self):
        await self.qualified_sale_and_expense()
        before = await self.report(species="goat", activity="dairy")
        self.assertEqual(before["by_currency"][0]["documented_contribution"], "18.00")
        invoice = await self.financial("invoice", "50.00", species=None, activity=None)
        after = await self.report(species="goat", activity="dairy")
        self.evidence("unselected_invoice", {"before": before, "after": after})
        self.assertEqual(after["unattributed_evidence"]["financial_records"][0]["record_id"], invoice["id"])
        self.assertEqual(after["by_currency"][0]["recorded_revenue"], "30.00")
        self.assertEqual(after["by_currency"][0]["documented_expense"], "12.00")
        self.assertEqual(after["by_currency"][0]["documented_contribution"], "18.00")
        self.assertEqual(after["by_species_activity"][0]["documented_contribution"], "18.00")

    async def test_fully_reversed_unattributed_sale_has_zero_dimension_effect(self):
        await self.qualified_sale_and_expense()
        record = await self.financial("sale", "5.00", species=None, activity=None)
        unresolved = await self.report(species="goat", activity="dairy")
        self.assertIsNone(unresolved["by_currency"][0]["documented_contribution"])
        reversal = await self.req(self.economics_http, "financial-records/" + record["id"] + "/reverse",
            {"reason": "cancelled fact has zero effect in every dimension", "expected_version": 1})
        after = await self.report(species="goat", activity="dairy")
        self.evidence("reversed_unattributed_sale", after)
        source = after["unattributed_evidence"]["financial_records"][0]
        self.assertEqual(source["net_amount"], "0.00")
        self.assertEqual(source["reversal_id"], reversal["id"])
        self.assertEqual(after["by_currency"][0]["documented_contribution"], "18.00")

    async def test_period_is_half_open_and_normalizes_timestamp_offsets(self):
        self.enable_reports()
        animal, ration = await self.animal(), await self.ration(activity="dairy")
        periods = (("2026-12-01T10:59:59+03:00", "9.00", "90.00"),
                   ("2026-12-01T11:00:00+03:00", "2.00", "20.00"),
                   ("2026-12-03T10:59:59+03:00", "3.00", "30.00"),
                   ("2026-12-03T11:00:00+03:00", "11.00", "110.00"))
        issues = []
        for when, cost, revenue in periods:
            issues.append(await self.issue(animal, cost=cost, when=when))
            await self.financial("sale", revenue, occurred_at=when)
        await self.req(self.supply_http, "feedings", self.feeding_body(animal, ration, issues[1],
            provided="8", leftover="1", waste="1", feed_issue_ids=[issues[1]["id"], issues[2]["id"]]))
        for left, right in (("2026-11-30T08:00:00Z", mixed.START), (mixed.START, mixed.END),
                            (mixed.END, mixed.LATER)):
            await self.req(self.core_http, "milk/sessions", {"session_ref": str(uuid4()), "level": "individual",
                "subject_id": animal["id"], "species": "goat", "activity": "dairy", "quantity": "7", "unit": "L",
                "interval_start": left, "interval_end": right, "source": "independent boundary measurement",
                "calibration_ref": "test-meter"})
        await self.relay()
        report = await self.report()
        self.evidence("half_open_period", report)
        row = report["by_currency"][0]
        self.assertEqual((row["documented_expense"], row["recorded_sales"], row["documented_contribution"]),
                         ("5.00", "50.00", "45.00"))
        self.assertEqual({row["resource_id"] for row in report["expense_sources"]},
                         {issues[1]["id"], issues[2]["id"]})
        self.assertEqual(report["milk_by_species_activity"][0]["session_count"], 1)
        self.assertEqual(report["milk_by_species_activity"][0]["sum_documented_produced_quantity"], "7")

    async def test_individual_session_cannot_receive_another_subject_expense(self):
        self.enable_reports()
        target, actual_subject = await self.animal(), await self.animal()
        session = await self.session(target)
        issue = await self.issue(actual_subject, cost="12.00")
        await self.financial("sale", "30.00")
        events = await self.relay()
        source = next(item["envelope"] for item in events if item["envelope"]["resource_id"] == issue["id"])
        await self.allocate(session["id"], "goat", "dairy", [source["event_id"]])
        report = await self.report()
        self.evidence("allocation_wrong_individual", report)
        self.assertEqual(report["by_currency"][0]["documented_expense"], "12.00")
        self.assertEqual(report["by_currency"][0]["allocated_expense"], "0.00")
        self.assertEqual(report["by_currency"][0]["unattributed_expense"], "12.00")
        self.assertEqual(report["allocation_reviews"][0]["reason"], "allocation_target_mismatch")
        self.assertEqual(len(report["expense_sources"]), 1)
        self.assertIsNone(report["by_currency"][0]["documented_contribution"])


if __name__ == "__main__":
    unittest.main()
