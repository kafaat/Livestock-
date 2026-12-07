"""Cold offline use and newly exposed field contracts through the real native stack."""
import unittest
from tests import test_browser_application_v6 as live


class OfflineApplicationTests(unittest.IsolatedAsyncioTestCase):
    setUpClass=classmethod(live.BrowserApplicationTests.setUpClass.__func__)
    stop_stack=classmethod(live.BrowserApplicationTests.stop_stack.__func__)
    asyncSetUp=live.BrowserApplicationTests.asyncSetUp
    login=live.BrowserApplicationTests.login
    records=live.BrowserApplicationTests.records
    add_animal=live.BrowserApplicationTests.add_animal
    domain=live.BrowserApplicationTests.domain

    async def test_cold_offline_reads_and_multiple_drafts_require_real_login_before_delivery(self):
        animal=await self.add_animal('vault-online-animal')
        await self.domain('milk','core-milk',{'level':'individual','subject_id':animal['id'],
            'quantity':'2.125','unit':'L','interval_start':'2026-12-01T10:01',
            'interval_end':'2026-12-01T11:02','source':'cold-offline-milk-fixture','disposition':'produced'})
        await self.page.locator('[data-page="milk"]').click()
        await self.page.locator('#page-milk .domain-result').get_by_text('cold-offline-milk-fixture',exact=True).wait_for()
        await self.page.locator('#open-vault').click()
        phrase='Local offline phrase 47!'
        await self.page.locator('#vault-passphrase').fill(phrase)
        await self.page.locator('#vault-confirm').fill(phrase)
        await self.page.locator('#vault-form button[type=submit]').click()
        await self.page.locator('#vault-dialog').wait_for(state='hidden')
        await self.page.evaluate('async()=>{await navigator.serviceWorker.ready;}')
        await self.page.wait_for_function('()=>!!navigator.serviceWorker.controller')
        await self.context.set_offline(True)
        await self.page.reload()
        await self.page.locator('#login-panel').wait_for(state='visible')
        await self.page.locator('#offline-access summary').click()
        await self.page.locator('#offline-username').fill('browser-owner')
        await self.page.locator('#offline-passphrase').fill(phrase)
        await self.page.locator('#offline-unlock-form button[type=submit]').click()
        await self.page.locator('#app-shell').wait_for(state='visible')
        self.assertTrue(await self.page.locator('#offline-mode-notice').is_visible())
        self.assertIn('vault-online-animal',await self.page.locator('#animal-list').inner_text())
        await self.page.locator('[data-page="milk"]').click()
        await self.page.locator('#page-milk .domain-result').get_by_text('cold-offline-milk-fixture',exact=True).wait_for()
        self.assertIn('2.125',await self.page.locator('#page-milk .domain-result').inner_text())
        await self.page.locator('[data-page="herd"]').click()
        for tag in ['vault-draft-one','vault-draft-two']:
            await self.page.locator('#open-animal').click()
            await self.page.locator('#animal-tag').fill(tag)
            await self.page.locator('#animal-form button[type=submit]').click()
            await self.page.locator('#animal-dialog').wait_for(state='hidden')
        self.assertEqual(await self.page.locator('#pending-list .pending-card').count(),2)
        await self.context.set_offline(False)
        await self.page.locator('#pending-list button').filter(has_text='إعادة المحاولة نفسها').first.click()
        self.assertEqual(await self.page.locator('#pending-list .pending-card').count(),2)
        self.assertFalse(any(a['tag']=='vault-draft-one' for a in (await self.records('/animals'))['items']))
        await self.page.locator('#offline-connect').click()
        await self.login('browser-owner')
        for remaining in [1,0]:
            await self.page.locator('#pending-list button').filter(has_text='إعادة المحاولة نفسها').first.click()
            await self.page.wait_for_function('(n)=>document.querySelectorAll("#pending-list .pending-card").length===n',arg=remaining)
            await self.page.wait_for_function('()=>document.querySelector("#mutation-progress").hidden')
        values=(await self.records('/animals'))['items']
        for tag in ['vault-draft-one','vault-draft-two']:self.assertEqual(sum(a['tag']==tag for a in values),1)
        keys=await self.page.evaluate('async()=>{const out=[];for(const name of await caches.keys())for(const req of await(await caches.open(name)).keys())out.push(new URL(req.url).pathname);return out;}')
        self.assertIn('/static/read-vault.mjs',keys)
        self.assertFalse(any(path.startswith('/api') for path in keys))
        self.assertEqual(self.errors,[])

    async def test_legacy_weight_form_preserves_measurement_basis_and_calibration(self):
        animal=await self.add_animal('weight-metadata-browser')
        await self.page.locator('#open-weight').click()
        await self.page.locator('#weight-quantity').fill('١٢٫٥')
        await self.page.locator('#weight-observed').fill('2026-12-02T10:23')
        await self.page.locator('#weight-method').fill('fixture-scale')
        await self.page.locator('#weight-source').fill('fixture-observation')
        await self.page.locator('#weight-basis').select_option('measured')
        await self.page.locator('#weight-purpose').select_option('weaning')
        await self.page.locator('#weight-calibration').fill('fixture-calibration-17')
        await self.page.locator('#weight-form button[type=submit]').click()
        await self.page.locator('#weight-dialog').wait_for(state='hidden')
        weights=(await self.records('/animals/'+animal['id']+'/weights'))['items']
        self.assertEqual(len(weights),1)
        self.assertEqual(weights[0]['measurement_basis'],'measured')
        self.assertEqual(weights[0]['purpose'],'weaning')
        self.assertEqual(weights[0]['calibration_ref'],'fixture-calibration-17')

    async def test_period_filters_and_medication_forms_are_reachable(self):
        await self.page.locator('[data-page="records"]').click()
        for action in ['material-link','material-link-correction','material-resolve']:
            self.assertTrue(await self.page.locator('[data-action="'+action+'"]').is_visible())
        await self.page.locator('[data-page="finance"]').click()
        await self.page.locator('[data-collection-select="finance"]').select_option('period-contribution')
        panel=self.page.locator('#page-finance')
        await panel.locator('[name="from_at"]').fill('2026-12-01T10:01')
        await panel.locator('[name="until_at"]').fill('2026-12-02T11:02')
        await panel.locator('[name="revenue_basis"]').select_option('invoice')
        async with self.page.expect_response(lambda response:'/reports/period?' in response.url) as received:
            await panel.locator('button[type=submit]').click()
        self.assertEqual((await received.value).status,200)
        self.assertEqual(self.errors,[])

    async def test_paged_group_reader_reaches_and_mutates_the_fifty_first_group(self):
        session=await(await self.context.request.get(self.url+'/api/session')).json()
        headers={'Origin':self.url,'X-CSRF-Token':session['csrf_token']}
        created=[]
        for index in range(51):
            response=await self.context.request.post(self.url+'/api/farms/'+self.owner['farm_id']+'/groups',
                headers={**headers,'Idempotency-Key':'page-group-fixture-'+str(index)},
                data={'name':f'Page-group-{index:02d}','species':'goat','counted_headcount':0,
                      'effective_at':'2026-12-01T10:00:00Z'})
            self.assertEqual(response.status,201,await response.text());created.append(await response.json())
        await self.page.locator('[data-page="groups"]').click()
        panel=self.page.locator('#page-groups .domain-result')
        await panel.get_by_text('Page-group-00',exact=True).wait_for()
        self.assertNotIn('Page-group-50',await panel.inner_text())
        await panel.get_by_role('button',name='الصفحة التالية',exact=True).click()
        await panel.get_by_text('Page-group-50',exact=True).wait_for()
        self.assertNotIn('Page-group-00',await panel.inner_text())
        animal=await self.add_animal('group-page-target-animal')
        await self.domain('groups','core-move',{'$group_id':created[-1]['id'],
            'animal_id':animal['id'],'expected_version':'1','expected_animal_version':'1',
            'effective_at':'2026-12-02T10:15','direction':'enter'})
        result=await self.records('/groups/'+created[-1]['id']+'/snapshot')
        self.assertIn(animal['id'],result['animal_ids'])
        self.assertEqual(result['total_headcount'],1)
        self.assertEqual(await self.page.locator('#pending-list .pending-card').count(),0)
        self.assertEqual(self.errors,[])


if __name__=='__main__':unittest.main()
