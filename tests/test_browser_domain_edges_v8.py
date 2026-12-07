"""C03/C04/C06/C07 live UI witnesses for replay, quantity level and qualification."""
import unittest
from uuid import uuid4

from playwright.async_api import expect
from tests import test_browser_integration_v8 as fixture


class BrowserDomainEdgesV8Tests(unittest.IsolatedAsyncioTestCase):
    setUpClass=classmethod(fixture.BrowserIntegrationV8Tests.setUpClass.__func__)
    stop_stack=classmethod(fixture.BrowserIntegrationV8Tests.stop_stack.__func__)
    asyncSetUp=fixture.BrowserIntegrationV8Tests.asyncSetUp
    capture=fixture.BrowserIntegrationV8Tests.capture
    login=fixture.BrowserIntegrationV8Tests.login
    records=fixture.BrowserIntegrationV8Tests.records
    add_animal=fixture.BrowserIntegrationV8Tests.add_animal
    domain=fixture.BrowserIntegrationV8Tests.domain
    query=fixture.BrowserIntegrationV8Tests.query
    command=fixture.BrowserIntegrationV8Tests.command
    fill_dialog=fixture.BrowserIntegrationV8Tests.fill_dialog

    async def test_milk_reply_loss_replays_same_session_and_keeps_measurement_levels_separate(self):
        witnesses=[]
        financial_before=(await self.records('/financial-records'))['items']
        for species in ('goat','sheep','cattle'):
            with self.subTest(species=species):
                animal=await self.add_animal('v8-replay-milk-'+species,species)
                path=self.url+'/api/farms/'+self.owner['farm_id']+'/milk/sessions'
                captured=[]
                async def lose(route):
                    if route.request.method=='POST':
                        response=await route.fetch();self.assertEqual(response.status,201,await response.text())
                        captured.append({'key':route.request.headers['idempotency-key'],'body':route.request.post_data_json,
                                         'status':response.status,'receipt':await response.json()})
                        await route.abort('connectionreset')
                    else:await route.continue_()
                await self.page.route(path,lose)
                await self.domain('milk','milk-session',{'session_ref':'v8-native-replay-'+species,'level':'individual',
                    'subject_id':animal['id'],'species':species,'activity':'dairy','quantity':'10','unit':'L',
                    'interval_start':'2026-11-24T06:00','interval_end':'2026-11-24T06:10','source':'دفتر جلسة موثقة'})
                await self.page.unroute(path,lose)
                await self.page.reload();await self.page.locator('#app-shell').wait_for(state='visible')
                async def replay(route):
                    if route.request.method=='POST':
                        response=await route.fetch();self.assertEqual(response.status,200,await response.text())
                        captured.append({'key':route.request.headers['idempotency-key'],'body':route.request.post_data_json,
                                         'status':response.status,'receipt':await response.json()})
                        await route.fulfill(response=response)
                    else:await route.continue_()
                await self.page.route(path,replay)
                await self.page.locator('#pending-list button').filter(has_text='إعادة المحاولة نفسها').click()
                await self.page.locator('#pending-requests').wait_for(state='hidden')
                await self.page.unroute(path,replay)
                self.assertEqual(len(captured),2)
                self.assertEqual(captured[0]['key'],captured[1]['key']);self.assertEqual(captured[0]['body'],captured[1]['body'])
                self.assertEqual(captured[0]['receipt'],captured[1]['receipt'])
                records=(await self.records('/milk/sessions'))['items']
                self.assertEqual(sum(row['session_ref']=='v8-native-replay-'+species for row in records),1)
                session=captured[0]['receipt']
                # Another valid measurement of the same period is retained at
                # its own level; neither Core nor Economics claims unique totals.
                await self.domain('milk','milk-session',{'session_ref':'v8-tank-'+species,'level':'tank',
                    'subject_id':'tank-'+species,'species':species,'activity':'dairy','quantity':'12','unit':'L',
                    'interval_start':'2026-11-24T06:00','interval_end':'2026-11-24T06:10','source':'قياس خزان مستقل'})
                witnesses.append({'species':species,'operation_key':captured[0]['key'],'session_id':session['id'],
                                  'statuses':[row['status'] for row in captured],'original_session_count':1})
        await self.page.set_viewport_size({'width':390,'height':844})
        report=await self.query('finance','farm-cycle',{'from_at':'2026-11-24T00:00','until_at':'2026-11-25T00:00',
            'revenue_basis':'sale'},'/reports/farm-cycle')
        for species in ('goat','sheep','cattle'):
            rows=[row for row in report['milk_by_species_activity'] if row['species']==species]
            self.assertEqual(len(rows),2)
            self.assertEqual({row['measurement_level']:row['sum_documented_produced_quantity'] for row in rows},
                             {'individual':'10','tank':'12'})
            for row in rows:
                self.assertIn('multiple_measurement_levels',row['reasons'])
                self.assertIsNone(row['verified_unique_farm_production'])
                self.assertFalse(row['additive_across_measurement_levels']);self.assertFalse(row['recognizes_revenue'])
        self.assertEqual((await self.records('/financial-records'))['items'],financial_before)
        self.assertEqual(report['by_currency'],[])
        await expect(self.page.locator('#page-finance .domain-result')).to_contain_text('لا تُجمع كإنتاج واحد')
        self.assertTrue(await self.page.evaluate('document.documentElement.scrollWidth<=window.innerWidth+1'))
        self.assertEqual(self.errors,[])
        self.witness.update(assertions_completed=True,replays=witnesses,milk=report['milk_by_species_activity'],automatic_revenue_records=0)

    async def test_milk_unit_conflict_is_visible_and_leaves_session_unchanged(self):
        rejected=[]
        for species in ('goat','sheep','cattle'):
            animal=await self.add_animal('v8-milk-unit-'+species,species)
            session=await self.command('/milk/sessions',{'session_ref':'v8-unit-'+species,'level':'individual','subject_id':animal['id'],
                'species':species,'activity':'dairy','quantity':'10','unit':'L','interval_start':'2026-11-23T06:00:00Z',
                'interval_end':'2026-11-23T06:10:00Z','source':'قراءة حجم موثقة'})
            await expect(self.page.locator('[data-refresh]').first).to_be_enabled()
            await self.page.locator('[data-page="milk"]').click();await self.page.locator('[data-action="milk-disposition"]').click()
            dialog=await self.fill_dialog({'$session_id':session['id'],'expected_version':'1','disposition':'sold','quantity':'2',
                'unit':'kg','occurred_at':'2026-11-23T06:20','source':'محاولة بوحدة مختلفة','reference':str(uuid4()),'reason':'لا يوجد تحويل كثافة مؤهل'})
            async with self.page.expect_response(lambda response:'/dispositions' in response.url and response.request.method=='POST') as pending:
                await dialog.locator('button[type=submit]').click()
            response=await pending.value;body=await response.json()
            self.assertEqual(response.status,422);self.assertEqual(body['error']['code'],'milk_unit_conflict')
            await expect(dialog).to_be_visible();await expect(dialog.locator('[role=alert]')).not_to_be_empty()
            await expect(dialog.locator('button[type=submit]')).to_be_enabled()
            await dialog.get_by_role('button',name='إغلاق').click()
            result=await self.query('milk','milk-reconciliation',{'$session_id':session['id']},'/reconciliation')
            self.assertEqual((result['version'],result['produced_quantity'],result['accounted_quantity'],result['unit']),(1,'10','0','L'))
            self.assertEqual(result['dispositions'],[])
            rejected.append({'species':species,'status':response.status,'error':body['error']['code'],'session_id':session['id'],'version':result['version']})
        self.assertEqual(self.errors,[])
        self.witness.update(assertions_completed=True,rejections=rejected)

    async def test_ration_for_other_species_is_rejected_with_reviewable_form(self):
        rejected=[]
        for species,other in [('goat','sheep'),('sheep','cattle'),('cattle','goat')]:
            animal=await self.add_animal('v8-ration-scope-'+species,species)
            ration=await self.command('/rations',{'name':'Qualified for '+other,'species':other,'activity':'dairy','state':'approved',
                'source':'وثيقة مؤهلة لنوع مختلف','components':[{'name':'hay','quantity':'1','unit':'kg'}]})
            await expect(self.page.locator('[data-refresh]').first).to_be_enabled()
            await self.page.locator('[data-page="nutrition"]').click();await self.page.locator('[data-action="supply-feeding"]').click()
            dialog=await self.fill_dialog({'ration_id':ration['id'],'ration_version':'1','animal_id':animal['id'],
                'occurred_at':'2026-11-22T09:00','activity':'dairy','unit':'kg','provided':'1','source':'سجل تقديم للمراجعة'})
            async with self.page.expect_response(lambda response:response.url.endswith('/feedings') and response.request.method=='POST') as pending:
                await dialog.locator('button[type=submit]').click()
            response=await pending.value;body=await response.json()
            self.assertEqual(response.status,422);self.assertEqual(body['error']['code'],'RATION_NOT_QUALIFIED')
            await expect(dialog).to_be_visible();await expect(dialog.locator('[role=alert]')).not_to_be_empty()
            await expect(dialog.locator('[name="ration_id"]')).to_have_value(ration['id'])
            await expect(dialog.locator('button[type=submit]')).to_be_enabled()
            self.assertFalse(any(row.get('animal_id')==animal['id'] for row in (await self.records('/feedings'))['items']))
            await dialog.get_by_role('button',name='إغلاق').click()
            rejected.append({'animal_species':species,'ration_species':other,'error':body['error']['code'],'status':422})
        self.assertEqual(self.errors,[])
        self.witness.update(assertions_completed=True,rejections=rejected)
