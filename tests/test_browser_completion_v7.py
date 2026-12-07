"""v7 Arabic journeys over the real six-service HTTP stack and actual Chromium."""
import asyncio
import unittest
from uuid import uuid4

from playwright.async_api import expect
from tests import test_browser_application_v6 as live
from tests import test_browser_core_acceptance_v6 as core_live


class BrowserCompletionTests(unittest.IsolatedAsyncioTestCase):
    setUpClass=classmethod(live.BrowserApplicationTests.setUpClass.__func__)
    stop_stack=classmethod(live.BrowserApplicationTests.stop_stack.__func__)
    asyncSetUp=live.BrowserApplicationTests.asyncSetUp
    login=live.BrowserApplicationTests.login
    records=live.BrowserApplicationTests.records
    add_animal=live.BrowserApplicationTests.add_animal
    domain=core_live.BrowserCoreAcceptanceTests.domain
    query=core_live.BrowserCoreAcceptanceTests.query

    async def command(self,suffix,body):
        session=await self.context.request.get(self.url+'/api/session')
        csrf=(await session.json())['csrf_token']
        response=await self.context.request.post(self.url+'/api/farms/'+self.owner['farm_id']+suffix,
            data=body,headers={'Origin':self.url,'X-CSRF-Token':csrf,'Idempotency-Key':str(uuid4())})
        self.assertIn(response.status,(200,201),await response.text())
        return await response.json()

    async def allocate_native_source(self,center,species,activity,source_id,start,end):
        # Dispatch actual producer envelopes through the authenticated native BFF.
        # No client-supplied expense amount or mocked financial projection.
        events=(await self.records('/supply/outbox'))['items']
        for item in events:
            await self.command('/supply/outbox/dispatch',{'event_id':item['envelope']['event_id']})
        source=next(item['envelope'] for item in events if item['envelope']['resource_id']==source_id)
        policy=await self.command('/allocation-policies',{'name':'Native documented allocation','period_start':start,
            'period_end':end,'basis':'actual_issue','source':'reviewed source attribution','centers':[{
                'center_id':center,'source':'production owner reference','weight':'1','species':species,'activity':activity}]})
        return await self.command('/cost-allocations',{'policy_id':policy['id'],'policy_version':1,
            'source_event_ids':[source['event_id']]})

    async def test_three_species_milk_session_disposition_correction_roundtrip(self):
        for species in ('goat','sheep','cattle'):
            with self.subTest(species=species):
                if species=='sheep':await self.page.set_viewport_size({'width':390,'height':844})
                animal=await self.add_animal('v7-milk-'+species,species)
                source='milking-'+species
                await self.domain('milk','milk-session',{'session_ref':source,'level':'individual','subject_id':animal['id'],
                    'species':species,'activity':'dairy','quantity':'10','unit':'L','interval_start':'2026-12-01T06:00',
                    'interval_end':'2026-12-01T06:10','source':'دفتر جلسة حلب موثق'})
                session=next(row for row in (await self.records('/milk/sessions'))['items'] if row['session_ref']==source)
                for version,kind,quantity in [('1','excluded','4'),('2','calf_internal','6')]:
                    await self.domain('milk','milk-disposition',{'$session_id':session['id'],'expected_version':version,
                        'disposition':kind,'quantity':quantity,'unit':'L','occurred_at':'2026-12-01T06:20',
                        'source':'قياس توزيع الحليب','reference':str(uuid4()),'reason':'تصرف موثق منفصل عن البيع'})
                view=await self.query('milk','milk-reconciliation',{'$session_id':session['id']},'/reconciliation')
                self.assertEqual((view['produced_quantity'],view['accounted_quantity'],view['unaccounted_quantity']),('10','10','0'))
                self.assertTrue(view['complete'])
                excluded=next(row for row in view['dispositions'] if row['disposition']=='excluded')
                await self.domain('milk','milk-correction',{'$session_id':session['id'],'expected_version':'3',
                    'target_type':'disposition','target_id':excluded['id'],'quantity':'2','unit':'L',
                    'corrected_at':'2026-12-01T06:30','source':'إعادة وزن محفوظة','reference':str(uuid4()),'reason':'تصحيح الكمية'})
                view=await self.query('milk','milk-reconciliation',{'$session_id':session['id']},'/reconciliation')
                self.assertEqual((view['accounted_quantity'],view['unaccounted_quantity']),('8','2'))
                self.assertFalse(view['complete']);self.assertEqual(len(view['corrections']),1)
                self.assertEqual(next(row for row in view['dispositions'] if row['id']==excluded['id'])['quantity'],'4')
        self.assertEqual(self.errors,[])

    async def test_reproduction_exam_expected_date_and_confirmed_birth_remain_separate(self):
        animal=await self.add_animal('v7-reproduction','cattle')
        before=await self.query('records','reproduction-summary',{'$animal_id':animal['id']},'/reproduction-summary')
        self.assertEqual(before['exam_status'],'not_recorded')
        self.assertIsNone(before['latest_exam'])
        await self.domain('records','core-reproduction',{'animal_id':animal['id'],'kind':'pregnancy_exam',
            'occurred_at':'2026-11-01T10:00','description':'نتيجة الفحص المسجلة','source':'وثيقة فحص مستقلة',
            'exam_result':'positive','exam_method':'طريقة الفاحص المسجلة','reference':'exam-native-browser'})
        exam=next(row for row in (await self.records('/reproduction'))['items'] if row['animal_id']==animal['id'])
        await self.domain('records','core-reproduction',{'animal_id':animal['id'],'kind':'expected_birth',
            'occurred_at':'2026-11-01T11:00','description':'موعد من تقرير المختص','source':'المرجع المكتوب',
            'related_event_id':exam['id'],'expected_birth_at':'2026-12-02T10:00','reference':'expected-native-browser'})
        view=await self.query('records','reproduction-summary',{'$animal_id':animal['id']},'/reproduction-summary')
        self.assertEqual(view['latest_exam']['exam_result'],'positive')
        self.assertEqual(len(view['expected_births']),1);self.assertEqual(view['confirmed_births'],[])
        expected=view['expected_births'][0]
        await self.command('/births',{'dam_id':animal['id'],'sire_id':None,'occurred_at':'2026-12-02T11:00:00Z',
            'offspring_count':1,'offspring':[{'sex':'female','tag':'v7-confirmed-calf','breed':None}],
            'source':'سجل ولادة مرصودة','reproduction_event_id':expected['id']})
        final=await self.query('records','reproduction-summary',{'$animal_id':animal['id']},'/reproduction-summary')
        self.assertEqual(len(final['expected_births']),1);self.assertEqual(len(final['confirmed_births']),1)
        self.assertEqual(self.errors,[])

    async def test_arabic_explainer_sources_permissions_and_no_offline_authority(self):
        animal=await self.add_animal('v7-explainer')
        brief=await self.query('assistant','assistant-animal',{'animal_id':animal['id']},'/assistant/animal')
        self.assertIn('no_weight_observation',brief['limitations'])
        panel=self.page.locator('#page-assistant .domain-result')
        await expect(panel).to_contain_text('غياب القياس لا يعني وزنًا صفرًا')
        await expect(panel.locator('details')).to_have_count(1)
        await panel.locator('summary').click()
        self.assertIn('farm_id='+self.owner['farm_id'],await panel.get_by_role('link',name='فتح سجل المصدر').get_attribute('href'))
        result=await self.page.evaluate('''async()=>{
            const {ReadVault}=await import('/static/read-vault.mjs');const vault=new ReadVault();
            const s=await (await fetch('/api/session')).json();const farm=s.farms[0];
            const snapshot={verifiedUser:s.user,farms:s.farms,verified_at:new Date().toISOString(),
                farmData:{[farm.id]:{collections:{'/assistant/animal?animal_id=stored':{farm_id:farm.id}}}}};
            try{await vault.setup(s.user.username,'independent test passphrase',snapshot);return false;}catch{return true;}
        }''')
        self.assertTrue(result)
        await self.page.locator('#logout').click();await self.page.locator('#login-panel').wait_for(state='visible')
        await self.login('browser-accountant')
        await self.page.locator('[data-page="assistant"]').click()
        options=await self.page.locator('#page-assistant [data-collection-select] option').all_text_contents()
        self.assertNotIn('تفسير سجل صحي مأذون',options)
        self.assertIn('تفسير التقرير المالي وحدود اكتماله',options)
        self.assertEqual(self.errors,[])

    async def test_measured_feeding_form_drives_actual_native_growth_cost_report(self):
        animal=await self.add_animal('v7-growth')
        weights=[]
        for amount,stamp in [('40','2026-12-01T00:00:00Z'),('42','2026-12-03T00:00:00Z')]:
            weights.append(await self.command('/animals/'+animal['id']+'/weights',{'quantity':amount,'unit':'kg',
                'observed_at':stamp,'method':'same scale','source':'weighed independently','measurement_basis':'measured'}))
        ration=await self.command('/rations',{'name':'Native ration','species':'goat','activity':'fattening','state':'approved',
            'source':'reviewed ration record','components':[{'name':'hay','quantity':'4','unit':'kg'}],
            'analysis':{'source':'DM measurement','dry_matter_percent':'80'}})
        lot=await self.command('/feed-lots',{'name':'Native feed lot','quantity':'4','unit':'kg','total_cost':'12.00',
            'currency':'SAR','received_at':'2026-11-30T00:00:00Z'})
        issue=await self.command('/feed-issues',{'animal_id':animal['id'],'lot_id':lot['id'],'quantity':'4','unit':'kg',
            'occurred_at':'2026-12-01T00:00:00Z','note':None})
        await expect(self.page.locator('[data-refresh]').first).to_be_enabled()
        await self.page.locator('[data-page="nutrition"]').click()
        await self.page.locator('[data-action="supply-feeding"]').click()
        dialog=self.page.locator('#domain-dialog');await dialog.wait_for(state='visible')
        fields={'ration_id':ration['id'],'ration_version':'1','animal_id':animal['id'],'activity':'fattening','unit':'kg',
            'provided':'4','leftover':'0.5','waste':'0.5','occurred_at':'2026-12-03T00:00',
            'interval_start':'2026-12-01T00:00','interval_end':'2026-12-03T00:00','source':'weighed interval statement',
            'measurement_basis':'measured_mass_balance','coverage':'complete_interval'}
        for name,value in fields.items():
            control=dialog.locator('[name="'+name+'"]')
            if await control.evaluate('e=>e.tagName')=='SELECT':await control.select_option(value)
            else:await control.fill(value)
        group=dialog.get_by_role('group',name='وقائع الصرف الموثقة لهذه التغذية',exact=True)
        await group.get_by_role('button',name='إضافة سطر').click()
        await group.locator('[name="issue_id"]').fill(issue['id'])
        await dialog.locator('button[type=submit]').click()
        try:await dialog.wait_for(state='hidden',timeout=8000)
        except Exception as error:raise AssertionError(await dialog.inner_text()) from error
        params={'animal_id':animal['id'],'first_weight_id':weights[0]['id'],'last_weight_id':weights[1]['id'],'activity':'fattening'}
        response=None
        for _ in range(40):
            actual=await self.context.request.get(self.url+'/api/farms/'+self.owner['farm_id']+'/reports/growth-cost',params=params)
            self.assertEqual(actual.status,200,await actual.text());response=await actual.json()
            if response['status']=='computed':break
            await asyncio.sleep(.2)
        self.assertEqual(response['status'],'computed',response)
        result=await self.query('finance','growth-cost',params,'/reports/growth-cost')
        self.assertEqual(result['by_currency'],[{'currency':'SAR','documented_feed_expense':'12.00','cost_per_kg_gain':'6'}])
        self.assertEqual(result['feeding']['consumed_dm_kg'],'2.4')
        await expect(self.page.locator('#page-finance .domain-result')).to_contain_text('تكلفة العلف الموثقة لكل كغ نمو')
        self.assertEqual(self.errors,[])

    async def test_late_weight_refresh_cannot_reset_user_report_selection(self):
        animal=await self.add_animal('v7-refresh-selection')
        await self.page.wait_for_function("()=>!document.querySelector('#weight-list').textContent.includes('جارٍ')")
        entered=asyncio.Event();released=asyncio.Event()
        endpoint=self.url+'/api/farms/'+self.owner['farm_id']+'/animals/'+animal['id']+'/weights'
        async def hold(route):
            response=await route.fetch()
            self.assertEqual(response.status,200)
            entered.set()
            await released.wait()
            await route.fulfill(response=response)
        await self.page.route(endpoint,hold)
        try:
            await self.domain('records','core-tag',{'$animal_id':animal['id'],'tag':'v7-refresh-selection-corrected',
                'expected_version':'1','reason':'تأكيد هوية الحيوان'})
            await asyncio.wait_for(entered.wait(),5)
            await self.query('assistant','assistant-period',{'from_at':'2026-12-01T00:00',
                'until_at':'2026-12-02T00:00','revenue_basis':'invoice'},'/assistant/period')
            async with self.page.expect_response(lambda response:response.url==endpoint):
                released.set()
            await self.page.evaluate('()=>new Promise(resolve=>requestAnimationFrame(()=>requestAnimationFrame(resolve)))')
            await expect(self.page.locator('#page-assistant [data-collection-select]')).to_have_value('assistant-period')
            await expect(self.page.locator('#page-assistant [name="revenue_basis"]')).to_have_value('invoice')
        finally:
            released.set();await self.page.unroute(endpoint,hold)
        self.assertEqual(self.errors,[])

    async def test_native_milk_cost_follows_quantity_correction_without_sale(self):
        start,end='2026-12-01T06:00:00Z','2026-12-01T06:10:00Z'
        animal=await self.add_animal('v7-native-milk-cost')
        session=await self.command('/milk/sessions',{'session_ref':'native-cost-session','level':'individual',
            'subject_id':animal['id'],'species':'goat','activity':'dairy','quantity':'10','unit':'L',
            'interval_start':start,'interval_end':end,'source':'observed calibrated milk session'})
        dispositions=[]
        for version,kind,quantity in [(1,'excluded','4'),(2,'calf_internal','6')]:
            dispositions.append(await self.command('/milk/sessions/'+session['id']+'/dispositions',{
                'expected_version':version,'disposition':kind,'quantity':quantity,'unit':'L','occurred_at':end,
                'source':'measured milk disposition','reference':str(uuid4()),'reason':'documented use'}))
        lot=await self.command('/feed-lots',{'name':'Milk session feed','quantity':'4','unit':'kg','total_cost':'12.00',
            'currency':'SAR','received_at':'2026-11-30T00:00:00Z'})
        issue=await self.command('/feed-issues',{'animal_id':animal['id'],'lot_id':lot['id'],'quantity':'4','unit':'kg',
            'occurred_at':'2026-12-01T06:01:00Z','note':None})
        allocation=await self.allocate_native_source(session['id'],'goat','dairy',issue['id'],start,end)
        report=await self.query('finance','milk-cost',{'session_id':session['id']},'/reports/milk-cost')
        self.assertEqual(report['status'],'computed')
        self.assertEqual(report['provenance']['allocation_ids'],[allocation['id']])
        row=report['by_currency'][0]
        self.assertEqual((row['documented_session_cost'],row['excluded_milk_cost'],row['calf_internal_cost']),('12.00','4.80','7.20'))
        await expect(self.page.locator('#page-finance .domain-result')).to_contain_text('تكلفة الحليب المستبعد')
        await self.domain('milk','milk-correction',{'$session_id':session['id'],'expected_version':'3',
            'target_type':'disposition','target_id':dispositions[0]['id'],'quantity':'2','unit':'L',
            'corrected_at':'2026-12-01T06:30','source':'corrected measurement','reference':str(uuid4()),'reason':'measured correction'})
        revised=await self.query('finance','milk-cost',{'session_id':session['id']},'/reports/milk-cost')
        self.assertEqual((revised['by_currency'][0]['excluded_milk_cost'],revised['by_currency'][0]['unaccounted_disposition_cost']),('2.40','2.40'))
        self.assertFalse(revised['coverage']['dispositions_complete'])
        self.assertFalse(revised['coverage']['complete_production_costs_verified'])
        self.assertEqual((await self.records('/financial-records'))['items'],[])
        self.assertEqual(self.errors,[])

    async def test_native_operational_report_retains_unknown_inputs_and_group_denominator(self):
        start,end='2026-12-01T10:00:00Z','2026-12-01T12:00:00Z'
        group=await self.command('/groups',{'name':'Native pasture group','species':'goat','counted_headcount':2,'effective_at':start})
        plan=await self.command('/grazing/plans',{'group_id':group['id'],'pasture':'North pasture','starts_at':start,
            'ends_at':end,'source':'documented plan'})
        await self.command('/grazing/assignments',{'plan_id':plan['id'],'effective_at':start,'ends_at':end,
            'source':'actual assignment record','observed_headcount':2})
        task=await self.command('/tasks',{'title':'Observe pasture water','due_at':'2026-12-01T11:00:00Z',
            'source':'task sheet','plan_id':plan['id']})
        await self.command('/tasks/'+task['id']+'/executions',{'occurred_at':'2026-12-01T11:00:00Z','source':'worker observation',
            'outcome':'completed','note':'Recorded observation, without a measured grazing duration'})
        ration=await self.command('/rations',{'name':'Native group ration','species':'goat','activity':'maintenance','state':'approved',
            'source':'reviewed ration record','components':[{'name':'hay','quantity':'4','unit':'kg'}],
            'analysis':{'source':'observed DM','dry_matter_percent':'80'}})
        await self.command('/feedings',{'group_id':group['id'],'ration_id':ration['id'],'ration_version':1,
            'activity':'maintenance','unit':'kg','provided':'4','leftover':'0.5','waste':'0.5','occurred_at':end,
            'interval_start':start,'interval_end':end,'source':'group aggregate mass measurements',
            'measurement_basis':'measured_mass_balance','coverage':'complete_interval'})
        lot=await self.command('/material-lots',{'kind':'material','product':'pasture maintenance material','batch_ref':'native-B1',
            'supplier_ref':'native-S1','source':'receipt','location':'shed','received_at':start,'quantity':'4','unit':'kg',
            'total_cost':'8.00','currency':'SAR'})
        movement=await self.command('/material-lots/'+lot['id']+'/movements',{'kind':'issue','from_location':'shed',
            'quantity':'2','unit':'kg','expected_version':1,'occurred_at':'2026-12-01T11:00:00Z','reason':'recorded pasture use'})
        allocation=await self.allocate_native_source(plan['id'],'goat','maintenance',movement['id'],start,end)
        report=await self.query('grazing','operations-report',{'from_at':'2026-12-01T10:00','until_at':'2026-12-01T12:00',
            'plan_id':plan['id'],'species':'goat','activity':'maintenance'},'/reports/operations')
        self.assertEqual(report['plans'][0]['allocation_ids'],[allocation['id']])
        self.assertEqual(report['plans'][0]['denominator']['total_headcount'],2)
        self.assertEqual(report['plans'][0]['execution']['completed_tasks'],1)
        self.assertIsNone(report['plans'][0]['execution']['actual_grazing_duration_seconds'])
        self.assertEqual(set(report['plans'][0]['missing_inputs']),{'weather_ref','water_ref','dry_matter_ref'})
        self.assertEqual(report['feeding_by_species_activity'][0]['consumed_kg'],'3')
        self.assertEqual(report['by_currency'][0]['documented_expense'],'4.00')
        self.assertIsNone(report['net_profit'])
        await expect(self.page.locator('#page-grazing .domain-result')).to_contain_text('إجمالي الرؤوس')
        self.assertEqual(self.errors,[])
