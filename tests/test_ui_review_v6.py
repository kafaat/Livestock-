"""Regression witnesses for durable writes and identity changes in the real UI."""
import json
import unittest

from tests import test_browser_application_v6 as live


class UIReviewTests(unittest.IsolatedAsyncioTestCase):
    setUpClass=classmethod(live.BrowserApplicationTests.setUpClass.__func__)
    stop_stack=classmethod(live.BrowserApplicationTests.stop_stack.__func__)
    asyncSetUp=live.BrowserApplicationTests.asyncSetUp
    login=live.BrowserApplicationTests.login

    async def offline_animal(self,tag):
        await self.page.locator("#open-animal").click()
        await self.page.locator("#animal-tag").fill(tag)
        await self.context.set_offline(True)
        await self.page.locator("#animal-form button[type=submit]").click()
        await self.page.locator("#animal-dialog").wait_for(state="hidden")
        self.assertIn(tag,await self.page.locator("#pending-list").inner_text())
        await self.context.set_offline(False)

    async def test_first_offline_delivery_after_session_expiry_remains_retryable_on_relogin(self):
        tag="review-expired-session-intent"
        await self.offline_animal(tag)
        current=await (await self.context.request.get(self.url+"/api/session")).json()
        response=await self.context.request.post(self.url+"/api/logout",data="{}",headers={
            "X-CSRF-Token":current["csrf_token"],"Origin":self.url,"Content-Type":"application/json"})
        self.assertEqual(response.status,204)
        await self.page.locator("#pending-list button").filter(has_text="إعادة المحاولة نفسها").click()
        await self.page.locator("#login-panel").wait_for(state="visible")
        await self.page.locator("#username").fill("browser-owner")
        await self.page.locator("#password").fill(self.password)
        await self.page.locator("#login-submit").click()
        await self.page.locator("#app-shell").wait_for(state="visible")
        self.assertIn(tag,await self.page.locator("#pending-list").inner_text())

    async def test_wrong_farm_2xx_receipt_does_not_close_the_pending_operation(self):
        tag="review-wrong-farm-receipt"
        await self.page.locator("#open-animal").click()
        await self.page.locator("#animal-tag").fill(tag)
        async def send_wrong_receipt(route):
            if route.request.method!="POST":
                await route.continue_()
                return
            await route.fulfill(status=201,content_type="application/json",
                                body=json.dumps({"id":"fixture-wrong-scope","farm_id":"a-different-farm"}))
        await self.page.route(self.url+"/api/farms/"+self.owner["farm_id"]+"/animals",send_wrong_receipt)
        await self.page.locator("#animal-form button[type=submit]").click()
        await self.page.locator("#animal-dialog").wait_for(state="hidden")
        await self.page.wait_for_function("document.querySelector('#mutation-progress').hidden")
        self.assertIn(tag,await self.page.locator("#pending-list").inner_text())

    async def test_old_tab_hides_previous_accounts_intents_after_account_switch(self):
        tag="private-draft-of-previous-owner"
        await self.offline_animal(tag)
        previous=self.page
        second=await self.context.new_page()
        self.page=second
        await second.goto(self.url)
        await second.locator("#app-shell").wait_for(state="visible")
        second.on("dialog",lambda dialog:dialog.accept())
        await second.locator("#logout").click()
        await second.locator("#login-panel").wait_for(state="visible")
        await self.login("browser-accountant")
        current=await (await self.context.request.get(self.url+"/api/session")).json()
        self.assertEqual(current["user"]["id"],self.accountant["actor_id"])
        await previous.bring_to_front()
        await previous.evaluate("window.dispatchEvent(new Event('focus'))")
        try:
            await previous.wait_for_function(
                "tag=>document.querySelector('#app-shell').hidden||!document.querySelector('#pending-list').innerText.includes(tag)",
                arg=tag,timeout=3500)
        except Exception:
            self.fail("A foreground tab still exposes the prior owner's offline draft while the verified account is the accountant.")
