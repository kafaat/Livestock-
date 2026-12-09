"""Real Chromium forms display a version conflict and require explicit review.

Two isolated browser contexts submit to the real native SQLite stack. This is
the browser complement to the restricted PostgreSQL overlap tests; the two
execution environments are reported separately and are not container evidence.
"""
import asyncio
import json
import os
from pathlib import Path
import unittest
from uuid import uuid4

from playwright.async_api import expect

from tests import test_browser_application_v6 as live
from tests import test_role_concurrency_v7 as fixtures


class BrowserConflictAcceptanceV7Tests(unittest.IsolatedAsyncioTestCase):
    stop_stack = live.BrowserApplicationTests.__dict__["stop_stack"]
    login = live.BrowserApplicationTests.login
    records = live.BrowserApplicationTests.records

    @classmethod
    def setUpClass(cls):
        live.BrowserApplicationTests.setUpClass.__func__(cls)

    async def asyncSetUp(self):
        await live.BrowserApplicationTests.asyncSetUp(self)
        self.other_context = await self.browser.new_context(viewport={"width": 1360, "height": 1000}, timezone_id="UTC")
        self.addAsyncCleanup(self.other_context.close)
        self.other_page = await self.other_context.new_page()
        self.other_page.on("pageerror", lambda error: self.errors.append(str(error)))
        await self.other_page.goto(self.url)
        await self.other_page.locator("#username").fill("browser-owner")
        await self.other_page.locator("#password").fill(self.password)
        await self.other_page.locator("#login-submit").click()
        await self.other_page.locator("#app-shell").wait_for(state="visible")
        await expect(self.other_page.locator("[data-refresh]").first).to_be_enabled()
        self.session = await (await self.context.request.get(self.url + "/api/session")).json()

    async def create(self, suffix, body):
        response = await self.context.request.post(self.url + "/api/farms/" + self.owner["farm_id"] + "/" + suffix,
            headers={"Origin": self.url, "X-CSRF-Token": self.session["csrf_token"], "Idempotency-Key": str(uuid4())},
            data=body)
        self.assertEqual(response.status, 201, await response.text())
        return await response.json()

    async def open_form(self, page, page_name, action, fields, components=False):
        await expect(page.locator("[data-refresh]").first).to_be_enabled()
        await page.locator('[data-page="' + page_name + '"]').click()
        await page.locator('[data-action="' + action + '"]').click()
        dialog = page.locator("#domain-dialog")
        await dialog.wait_for(state="visible")
        for name, value in fields.items():
            control = dialog.locator('[name="' + name + '"]').first
            if await control.evaluate("el=>el.tagName") == "SELECT":
                await control.select_option(value)
            else:
                await control.fill(value)
        if components:
            row = dialog.locator(".repeat-row").first
            await row.locator('[name="name"]').fill("hay")
            await row.locator('[name="quantity"]').fill("10")
            await row.locator('[name="unit"]').select_option("kg")

    async def snapshot(self, page, label):
        root = os.environ.get("LIVESTOCK_RUNTIME_EVIDENCE_DIR")
        if root:
            await page.screenshot(path=str(Path(root) / (label + ".png")), full_page=True)

    async def race(self, page_name, action, suffix, fields, *, components=False):
        pages = [self.page, self.other_page]
        for page, data in zip(pages, fields):
            await self.open_form(page, page_name, action, data, components)
        gate = asyncio.Barrier(2)
        captured = []
        pattern = self.url + "/api/farms/" + self.owner["farm_id"] + "/" + suffix
        async def hold_until_both_are_sending(route):
            if route.request.method == "POST":
                captured.append({"key": route.request.headers["idempotency-key"],
                                 "body": json.loads(route.request.post_data)})
                await asyncio.wait_for(gate.wait(), timeout=12)
            await route.continue_()
        for page in pages:
            await page.route(pattern, hold_until_both_are_sending)
        async def submit(page):
            async with page.expect_response(lambda response: response.url == pattern and response.request.method == "POST") as reply:
                await page.locator("#domain-dialog button[type=submit]").click()
            return await reply.value
        responses = await asyncio.gather(*(submit(page) for page in pages))
        for page in pages:
            await page.unroute(pattern, hold_until_both_are_sending)
        bodies = [await response.json() for response in responses]
        self.assertEqual(sorted(response.status for response in responses), [201, 409], bodies)
        self.assertEqual(len(captured), 2)
        self.assertNotEqual(captured[0]["key"], captured[1]["key"])
        self.assertTrue(all(command["body"]["expected_version"] == 1 for command in captured))
        winner = next(i for i, response in enumerate(responses) if response.status == 201)
        loser = 1 - winner
        self.assertEqual(bodies[loser]["error"]["code"].lower(), "version_conflict")
        await pages[winner].locator("#domain-dialog").wait_for(state="hidden")
        await expect(pages[winner].locator("#app-notice")).to_contain_text("تم تأكيد")
        dialog = pages[loser].locator("#domain-dialog")
        await expect(dialog).to_be_visible()
        await expect(dialog.locator('[role="alert"]')).to_contain_text("تغيّر السجل منذ فتحه")
        await expect(dialog.locator('[name="expected_version"]')).to_have_value("1")
        self.assertFalse(await pages[loser].locator("#app-notice").evaluate("el=>!el.hidden&&el.textContent.includes('تم تأكيد')"))
        record = {"case": self._testMethodName, "backend": "native SQLite six-process TCP",
            "browser": "real Chromium, two isolated contexts", "commands": captured,
            "statuses": [response.status for response in responses], "responses": bodies,
            "visible_conflict": await dialog.locator('[role="alert"]').inner_text(),
            "unchanged_rejected_expected_version": await dialog.locator('[name="expected_version"]').input_value(),
            "close_button_enabled": await dialog.get_by_role("button", name="إغلاق", exact=True).is_enabled(),
            "save_button_enabled": await dialog.locator("button[type=submit]").is_enabled()}
        await self.snapshot(pages[loser], self._testMethodName + "-conflict")
        fixtures.evidence(self._testMethodName, record)
        await expect(dialog.get_by_role("button", name="إغلاق", exact=True)).to_be_enabled(timeout=4000)
        await expect(dialog.locator("button[type=submit]")).to_be_enabled(timeout=4000)
        await dialog.get_by_role("button", name="إغلاق", exact=True).click()
        return pages[loser], fields[loser], bodies[winner], record

    async def reader(self, page, page_name, collection, suffix, fields=None):
        await page.locator('[data-page="' + page_name + '"]').click()
        panel = page.locator("#page-" + page_name)
        await panel.locator("[data-collection-select]").select_option(collection)
        for name, value in (fields or {}).items():
            await panel.locator('[name="' + name + '"]').fill(value)
        async with page.expect_response(lambda response: suffix in response.url and response.request.method == "GET") as reply:
            await panel.locator("form button[type=submit]").click()
        response = await reply.value
        self.assertEqual(response.status, 200, await response.text())
        await expect(panel.locator(".domain-result")).to_contain_text("الإصدار")
        return await response.json()

    async def reviewed_submit(self, page, page_name, action, suffix, fields, record, *, components=False):
        await self.open_form(page, page_name, action, {**fields, "expected_version": "2"}, components)
        pattern = self.url + "/api/farms/" + self.owner["farm_id"] + "/" + suffix
        async with page.expect_response(lambda response: response.url == pattern and response.request.method == "POST") as reply:
            await page.locator("#domain-dialog button[type=submit]").click()
        response = await reply.value
        self.assertEqual(response.status, 201, await response.text())
        submitted = json.loads(response.request.post_data)
        self.assertEqual(submitted["expected_version"], 2)
        self.assertNotIn(response.request.headers["idempotency-key"], [row["key"] for row in record["commands"]])
        await page.locator("#domain-dialog").wait_for(state="hidden")
        await expect(page.locator("#app-notice")).to_contain_text("تم تأكيد")
        record["explicit_reviewed_request"] = submitted
        record["explicit_reviewed_receipt"] = await response.json()
        record["fresh_operation_key"] = response.request.headers["idempotency-key"]
        self.assertEqual(self.errors, [])
        await self.snapshot(page, self._testMethodName + "-resolved")
        fixtures.evidence(self._testMethodName, record)
        return await response.json()

    async def test_group_version_conflict_visible_then_reviewed_without_lost_membership(self):
        animals = [await self.create("animals", fixtures.animal_body()) for _ in range(2)]
        group = await self.create("groups", {"name": "Browser concurrent group", "species": "goat",
            "counted_headcount": 0, "effective_at": fixtures.T0})
        suffix = "groups/" + group["id"] + "/moves"
        fields = [{"$group_id": group["id"], "animal_id": animal["id"], "direction": "enter",
                   "expected_version": "1", "expected_animal_version": "1", "effective_at": "2026-12-02T10:01"}
                  for animal in animals]
        page, rejected, winner, record = await self.race("groups", "core-move", suffix, fields)
        latest = await self.reader(page, "groups", "core-snapshot", "/snapshot", {"$group_id": group["id"]})
        self.assertEqual((latest["version"], latest["identified_headcount"]), (2, 1))
        self.assertEqual(latest["animal_ids"], [winner["animal_id"]])
        record["reviewed_current_state"] = latest
        accepted = await self.reviewed_submit(page, "groups", "core-move", suffix, rejected, record)
        self.assertEqual((accepted["version"], accepted["identified_headcount"], accepted["total_headcount"]), (3, 2, 2))
        self.assertEqual(set(accepted["animal_ids"]), {animal["id"] for animal in animals})

    async def test_ration_version_conflict_visible_then_reviewed_preserving_history(self):
        ration = await self.create("rations", fixtures.ration_body())
        suffix = "rations/" + ration["id"] + "/versions"
        fields = [{"$ration_id": ration["id"], "expected_version": "1", "name": "Reviewed recipe",
            "species": "goat", "activity": "dairy", "state": "approved", "source": source}
            for source in ("browser recipe A", "browser recipe B")]
        page, rejected, winner, record = await self.race("nutrition", "supply-ration-version", suffix, fields, components=True)
        records = await self.reader(page, "nutrition", "rations-list", "/rations")
        versions = [row for row in records["items"] if row["id"] == ration["id"]]
        self.assertEqual(versions, [ration, winner])
        await expect(page.locator("#page-nutrition .domain-result")).to_contain_text(winner["source"])
        record["reviewed_current_state"] = versions
        accepted = await self.reviewed_submit(page, "nutrition", "supply-ration-version", suffix, rejected, record, components=True)
        self.assertEqual(accepted["version"], 3)
        versions = [row for row in (await self.records("/rations"))["items"] if row["id"] == ration["id"]]
        self.assertEqual(versions, [ration, winner, accepted])

    async def test_stock_version_conflict_visible_then_reviewed_conserving_balance(self):
        lot = await self.create("material-lots", {"kind": "material", "product": "Browser measured stock",
            "batch_ref": str(uuid4()), "supplier_ref": "signed delivery", "source": "delivery sheet",
            "received_at": fixtures.T0, "quantity": "10", "unit": "kg", "location": "store",
            "total_cost": "30.00", "currency": "SAR"})
        suffix = "material-lots/" + lot["id"] + "/movements"
        fields = [{"$lot_id": lot["id"], "kind": "waste", "from_location": "store", "quantity": amount,
            "unit": "kg", "expected_version": "1", "occurred_at": "2026-12-02T10:01", "reason": "measured loss"}
            for amount in ("2", "3")]
        page, rejected, winner, record = await self.race("nutrition", "material-movement", suffix, fields)
        records = await self.reader(page, "nutrition", "material-stock", "/material-lots")
        latest = next(row for row in records["items"] if row["id"] == lot["id"])
        self.assertEqual(latest["version"], 2)
        self.assertEqual(winner["lot_version"], 2)
        record["reviewed_current_state"] = latest
        accepted = await self.reviewed_submit(page, "nutrition", "material-movement", suffix, rejected, record)
        self.assertEqual(accepted["lot_version"], 3)
        latest = next(row for row in (await self.records("/material-lots"))["items"] if row["id"] == lot["id"])
        self.assertEqual(latest["version"], 3)
        self.assertEqual(latest["locations"], [{"location": "store", "quantity": "5", "cost": "15.00"}])
        self.assertEqual(len((await self.records("/material-lots/" + lot["id"] + "/movements"))["items"]), 2)


if __name__ == "__main__":
    unittest.main()
