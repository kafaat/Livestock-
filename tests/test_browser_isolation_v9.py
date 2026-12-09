"""Finite A11/I04 browser witnesses on actual native owner services and Chromium.

Reads, downloads, scope switches and vault actions use the production browser
application. The route delay holds a real owner reply; it does not fabricate one.
Only account membership withdrawal is fixture administration.
"""
import asyncio
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import unittest

from playwright.async_api import async_playwright, expect

from tests.test_isolation_completion_v9 import NativeIsolationFixture, evidence, values


# Each row is a real UI reader with populated records from its owning service.
VIEWS = (
    ("groups", "core-groups-list", "groups", "group"),
    ("records", "core-health-list", "health/records", "health"),
    ("milk", "milk-sessions", "milk/sessions", "milk_session"),
    ("grazing", "core-facilities", "facilities", "housing_facility"),
    ("nutrition", "rations-list", "rations", "ration"),
    ("tracking", "tracking-devices", "devices", "device"),
    ("finance", "finance-records", "financial-records", "invoice"),
    ("evidence", "core-files", "attachments", "attachment_animal"),
)


class BrowserIsolationV9Tests(NativeIsolationFixture, unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.pw = await async_playwright().start()
        self.addAsyncCleanup(self.pw.stop)
        self.browser = await self.pw.chromium.launch(executable_path=os.environ.get("CHROMIUM_BIN", "/usr/bin/chromium"),
                                                    headless=True, args=["--no-sandbox"])
        self.addAsyncCleanup(self.browser.close)
        self.context = await self.browser.new_context(viewport={"width": 1360, "height": 1000}, timezone_id="UTC")
        self.page = await self.context.new_page()
        self.errors = []
        self.page.on("pageerror", lambda error: self.errors.append(str(error)))
        self.witness = {"test": self.id(), "transport": "six_native_http_services_and_chromium",
                        "engine": "sqlite", "synthetic": True, "physical_phone": False,
                        "assertions_completed": False, "views": []}
        self.addAsyncCleanup(self.capture)
        await self.page.goto(self.url)
        await self.login("multi")

    async def capture(self):
        stem = "browser_isolation_v9_" + self._testMethodName.removeprefix("test_")
        evidence(stem, self.witness)
        directory = os.environ.get("LIVESTOCK_ISOLATION_EVIDENCE_DIR") or os.environ.get("LIVESTOCK_RUNTIME_EVIDENCE_DIR")
        if directory:
            path = Path(directory)
            path.mkdir(parents=True, exist_ok=True)
            await self.page.screenshot(path=str(path / (stem + ".png")), full_page=False)

    async def login(self, identity):
        await self.page.locator("#username").fill(self.identities[identity]["username"])
        await self.page.locator("#password").fill(self.password)
        await self.page.locator("#login-submit").click()
        await self.page.locator("#app-shell").wait_for(state="visible")
        await expect(self.page.locator("[data-refresh]").first).to_be_enabled()

    async def logout(self):
        await self.page.locator("#logout").click()
        await self.page.locator("#login-panel").wait_for(state="visible")

    async def farm(self, scope):
        await self.page.locator("#farm-select").select_option(self.identities[scope]["farm_id"])
        await expect(self.page.locator("[data-refresh]").first).to_be_enabled()

    async def show(self, scope, view, *, offline=False):
        page_name, collection, suffix, record = view
        data = self.seeded[scope]
        await self.page.locator('[data-page="' + page_name + '"]').click()
        panel = self.page.locator("#page-" + page_name)
        await panel.locator("[data-collection-select]").select_option(collection)
        expected_id = data[record]["id"]
        if offline:
            await panel.locator("form button[type=submit]").click()
            payload = None
        else:
            path = "/api/farms/" + self.identities[scope]["farm_id"] + "/" + suffix
            async with self.page.expect_response(lambda response: path in response.url and response.request.method == "GET") as read:
                await panel.locator("form button[type=submit]").click()
            response = await read.value
            self.assertEqual(response.status, 200, await response.text())
            payload = await response.json()
            self.assertIn(expected_id, values(payload))
            other_ids = {row["id"] for other in ("a", "b", "c") if other != scope
                         for row in self.seeded[other].values() if isinstance(row, dict) and "id" in row}
            self.assertTrue(other_ids.isdisjoint(values(payload)))
        result = panel.locator(".domain-result")
        await expect(result).to_contain_text(expected_id)
        for other in ("a", "b", "c"):
            if other != scope:
                await expect(result).not_to_contain_text(self.seeded[other][record]["id"])
        if offline:
            await expect(result).to_contain_text("نسخة محفوظة سابقًا")
        self.witness["views"].append({"scope": scope, "collection": collection, "suffix": suffix,
            "expected_id": expected_id, "mode": "encrypted_offline_copy" if offline else "current_http_response",
            "rendered_and_scoped": True})
        return payload

    async def setup_vault(self, phrase):
        await self.page.locator("#open-vault").click()
        await self.page.locator("#vault-dialog").wait_for(state="visible")
        await self.page.locator("#vault-passphrase").fill(phrase)
        await self.page.locator("#vault-confirm").fill(phrase)
        await self.page.locator("#vault-form button[type=submit]").click()
        await self.page.locator("#vault-dialog").wait_for(state="hidden")

    async def unlock_offline(self, identity, phrase):
        await self.page.locator("#login-panel").wait_for(state="visible")
        await self.page.locator("#offline-access summary").click()
        await self.page.locator("#offline-username").fill(self.identities[identity]["username"])
        await self.page.locator("#offline-passphrase").fill(phrase)
        await self.page.locator("#offline-unlock-form button[type=submit]").click()
        await self.page.locator("#app-shell").wait_for(state="visible")
        await expect(self.page.locator("#offline-mode-notice")).to_be_visible()

    async def test_browser_views_downloads_and_delayed_reply_stay_in_current_scope(self):
        before = self.snapshot()
        await self.farm("a")
        for view in VIEWS:
            await self.show("a", view)
        attachment = self.seeded["a"]["attachment_animal"]
        link = self.page.locator('#page-evidence a[href$="/attachments/' + attachment["id"] + '"]')
        async with self.page.expect_download() as downloaded:
            await link.click()
        download = await downloaded.value
        binary = Path(await download.path()).read_bytes()
        self.assertEqual(binary, b"ISOLATION-V9-A-animal-bytes")
        self.assertEqual(hashlib.sha256(binary).hexdigest(), attachment["sha256"])
        attachment_url = self.url + "/api/farms/" + self.owner["farm_id"] + "/attachments/" + attachment["id"]

        # Hold a committed owner response while the UI switches to the second
        # authorized farm. A late successful response must not repopulate A.
        arrived, release, completed = asyncio.Event(), asyncio.Event(), asyncio.Event()
        captured = {}
        route_path = self.url + "/api/farms/" + self.owner["farm_id"] + "/financial-records*"

        async def hold(route):
            response = await route.fetch()
            captured.update(status=response.status, payload=await response.json())
            arrived.set()
            await release.wait()
            try:
                await route.fulfill(response=response)
            except Exception as error:
                # The browser may cancel the old scope's request while waiting.
                captured["cancelled_on_scope_change"] = type(error).__name__
            finally:
                completed.set()

        await self.page.route(route_path, hold)
        try:
            await self.page.locator('[data-page="finance"]').click()
            await self.page.locator("#page-finance [data-collection-select]").select_option("finance-records")
            await asyncio.wait_for(arrived.wait(), 8)
            self.assertEqual(captured["status"], 200)
            self.assertIn(self.seeded["a"]["invoice"]["id"], values(captured["payload"]))
            await self.farm("b")
            await self.show("b", VIEWS[6])
            release.set()
            await asyncio.wait_for(completed.wait(), 8)
            await expect(self.page.locator("#page-finance .domain-result")).not_to_contain_text(self.seeded["a"]["invoice"]["id"])
        finally:
            release.set()
            await self.page.unroute(route_path, hold)
        for view in VIEWS:
            await self.show("b", view)
        await expect(self.page.locator("#app-shell")).not_to_contain_text(self.seeded["a"]["marker"])

        await self.logout()
        await self.login("c")
        await self.page.set_viewport_size({"width": 390, "height": 844})
        for view in VIEWS:
            await self.show("c", view)
        old_url = await self.context.request.get(attachment_url)
        self.assertEqual(old_url.status, 403, await old_url.text())
        substituted = await self.context.request.get(self.url + "/api/farms/" + self.identities["c"]["farm_id"] +
                                                    "/attachments/" + attachment["id"])
        self.assertEqual(substituted.status, 404, await substituted.text())
        self.assertTrue(await self.page.evaluate("document.documentElement.scrollWidth <= window.innerWidth + 1"))
        self.assertEqual(before, self.snapshot())
        self.assertEqual(self.errors, [])
        self.witness.update(assertions_completed=True, delayed_response={"status": captured["status"],
            "old_invoice_id": self.seeded["a"]["invoice"]["id"], "new_invoice_id": self.seeded["b"]["invoice"]["id"],
            "rendered_only_current_scope": True, "cancelled_on_scope_change": captured.get("cancelled_on_scope_change")},
            attachment={"sha256": hashlib.sha256(binary).hexdigest(), "bytes": len(binary),
                        "old_farm_after_account_switch": 403, "foreign_id_under_current_farm": 404},
            owner_stores_unchanged=True)

    async def test_encrypted_farm_reads_are_separate_and_removed_after_membership_withdrawal(self):
        selected = (VIEWS[0], VIEWS[1], VIEWS[2], VIEWS[4], VIEWS[5], VIEWS[6], VIEWS[7])
        for scope in ("a", "b"):
            await self.farm(scope)
            for view in selected:
                await self.show(scope, view)
        phrase = "Synthetic v9 multi farm read vault phrase"
        await self.setup_vault(phrase)
        await self.page.evaluate("navigator.serviceWorker.ready.then(() => true)")
        await self.context.set_offline(True)
        await self.page.reload()
        await self.unlock_offline("multi", phrase)
        for scope in ("a", "b"):
            await self.farm(scope)
            for view in selected:
                await self.show(scope, view, offline=True)
            self.assertEqual(await self.page.locator("#page-evidence a[download]").count(), 0)
        caches = await self.page.evaluate("""async () => {
            const result=[];
            for (const name of await window.caches.keys()) {
                const store=await window.caches.open(name);
                for (const request of await store.keys()) result.push(new URL(request.url).pathname);
            }
            return result;
        }""")
        self.assertGreater(len(caches), 0)
        self.assertFalse(any(path.startswith(("/api/", "/v1/")) for path in caches))

        with sqlite3.connect(self.state / "access.sqlite3") as con:
            con.execute("UPDATE memberships SET active=0 WHERE user_id=? AND farm_id=?",
                        (self.identities["multi"]["actor_id"], self.identities["b"]["farm_id"]))
        try:
            await self.context.set_offline(False)
            await self.page.locator("#offline-connect").click()
            await self.login("multi")
            self.assertEqual(await self.page.locator("#farm-select option").evaluate_all("items => items.map(item => item.value)"),
                             [self.owner["farm_id"]])
            await self.page.locator("#open-vault").click()
            await self.page.locator("#vault-action").select_option("unlock")
            await self.page.locator("#vault-passphrase").fill(phrase)
            await self.page.locator("#vault-form button[type=submit]").click()
            await self.page.locator("#vault-dialog").wait_for(state="hidden")
            saved = await self.page.evaluate("""async ([username, phrase]) => {
                const {ReadVault}=await import('/static/read-vault.mjs');const vault=new ReadVault();
                const snapshot=await vault.unlock(username, phrase);vault.lock();
                return {farm_ids:snapshot.farms.map(farm=>farm.id),data_ids:Object.keys(snapshot.farmData),
                    collections:Object.fromEntries(Object.entries(snapshot.farmData).map(([id,data])=>[id,Object.keys(data.collections||{})]))};
            }""", [self.identities["multi"]["username"], phrase])
            self.assertEqual(saved["farm_ids"], [self.owner["farm_id"]])
            self.assertEqual(saved["data_ids"], [self.owner["farm_id"]])
            denied = await self.context.request.get(self.url + "/api/farms/" + self.identities["b"]["farm_id"] + "/animals")
            self.assertEqual(denied.status, 403)
            self.witness["membership_withdrawal"] = {"live_denial": 403, "saved_after_verified_unlock": saved}
        finally:
            with sqlite3.connect(self.state / "access.sqlite3") as con:
                con.execute("UPDATE memberships SET active=1 WHERE user_id=? AND farm_id=?",
                            (self.identities["multi"]["actor_id"], self.identities["b"]["farm_id"]))

        await self.logout()
        await self.login("collaborator")
        shared = (("sharing", "core-shared-animals", "shared/animals", "animal"),
                  ("sharing", "core-shared-tasks", "shared/tasks", "task"),
                  ("sharing", "shared-map", "shared/map", "animal"))
        for scope in ("a", "b"):
            await self.farm(scope)
            for view in shared:
                await self.show(scope, view)
        shared_phrase = "Synthetic v9 live grant read vault phrase"
        await self.setup_vault(shared_phrase)
        await self.context.set_offline(True)
        await self.page.reload()
        await self.unlock_offline("collaborator", shared_phrase)
        await self.farm("a")
        for _, collection, suffix, record in shared:
            await self.page.locator('[data-page="sharing"]').click()
            await self.page.locator("#page-sharing [data-collection-select]").select_option(collection)
            await self.page.locator("#page-sharing form button[type=submit]").click()
            result = self.page.locator("#page-sharing .domain-result")
            await expect(result).to_contain_text("تتطلب هذه القراءة اتصالًا")
            await expect(result).not_to_contain_text(self.seeded["a"][record]["id"])
            self.witness["views"].append({"scope": "a", "collection": collection, "suffix": suffix,
                "mode": "offline", "blocked_pending_current_grant_verification": True})
        self.assertEqual(self.errors, [])
        self.witness.update(assertions_completed=True, cached_static_paths=caches,
                            binary_download_links_offline=0, shared_reads_cached_as_authority=False)


if __name__ == "__main__":
    unittest.main()
