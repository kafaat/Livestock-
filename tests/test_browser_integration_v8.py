"""v8 user journeys through Chromium and six real native HTTP owner services.

These are local browser witnesses, not physical-phone, farm or OCI acceptance.
Fixture administration only establishes an isolated account/role state. All
domain commands, reads, receipts and subsequent permissions use the services.
"""
import asyncio
import base64
import json
import os
from pathlib import Path
import sqlite3
import unittest
from uuid import uuid4

from playwright.async_api import expect
from tests import test_browser_application_v6 as live
from tests import test_browser_core_acceptance_v6 as core_live
from tests import test_browser_completion_v7 as completion_live
from tests.test_mixed_farm_v8 import REFERENCE


class BrowserIntegrationV8Tests(unittest.IsolatedAsyncioTestCase):
    setUpClass=classmethod(live.BrowserApplicationTests.setUpClass.__func__)
    stop_stack=classmethod(live.BrowserApplicationTests.stop_stack.__func__)
    login=live.BrowserApplicationTests.login
    records=live.BrowserApplicationTests.records
    add_animal=live.BrowserApplicationTests.add_animal
    domain=core_live.BrowserCoreAcceptanceTests.domain
    query=core_live.BrowserCoreAcceptanceTests.query
    command=completion_live.BrowserCompletionTests.command

    async def asyncSetUp(self):
        await live.BrowserApplicationTests.asyncSetUp(self)
        self.witness={"test":self.id(),"transport":"six_native_http_services_and_chromium",
                      "physical_phone":False,"real_farm":False,"assertions_completed":False}
        self.addAsyncCleanup(self.capture)

    async def capture(self):
        target=os.environ.get('LIVESTOCK_RUNTIME_EVIDENCE_DIR')
        if target:
            path=Path(target);path.mkdir(parents=True,exist_ok=True)
            stem='browser_v8_'+self._testMethodName.removeprefix('test_')
            (path/(stem+'.json')).write_text(json.dumps(self.witness,ensure_ascii=False,indent=2)+'\n')
            await self.page.screenshot(path=str(path/(stem+'.png')),full_page=False)

    async def fill_dialog(self,fields):
        dialog=self.page.locator('#domain-dialog');await dialog.wait_for(state='visible')
        for name,value in fields.items():
            control=dialog.locator('[name="'+name+'"]')
            if await control.evaluate('el=>el.tagName')=='SELECT':await control.select_option(value)
            else:await control.fill(value)
        return dialog

    async def test_followup_from_alert_and_health_has_explicit_human_task_outcome(self):
        results=[]
        for species,category,kind in [('goat','general','tracking_alert'),('sheep','clinical','tracking_alert'),('cattle','clinical','health_observation')]:
            with self.subTest(species=species,source_kind=kind):
                if species=='sheep':await self.page.set_viewport_size({'width':390,'height':844})
                animal=await self.add_animal('v8-followup-'+species,species)
                if kind=='tracking_alert':
                    reference='v8-native-alert-'+species
                    await self.domain('tracking','tracking-alert',{'animal_id':animal['id'],'observation':'ملاحظة تحتاج تحققًا بشريًا',
                        'observed_at':'2026-12-01T08:00','source_reference':reference})
                    original=next(row for row in (await self.records('/alerts'))['items'] if row['source_reference']==reference)
                else:
                    original=await self.command('/health/records',{'animal_id':animal['id'],'kind':'observation',
                        'occurred_at':'2026-12-01T08:00:00Z','source':'دفتر الملاحظة البشرية','description':'ملاحظة بلا تشخيص'})
                await self.domain('records','followup-open',{'animal_id':animal['id'],'category':category,'source_kind':kind,
                    'source_id':original['id'],'expected_source_version':'1','opened_at':'2026-12-01T09:00',
                    'source':'قرار المسؤول بعد المراجعة','note':'التحقق مطلوب؛ لم يسجَّل تشخيص',
                    'task_title':'زيارة الحيوان وتسجيل النتيجة','due_at':'2026-12-01T12:00'})
                case=next(row for row in (await self.records('/follow-up/cases?category='+category))['items'] if row['source_id']==original['id'])
                self.assertEqual(case['source_snapshot']['resource_id'],original['id'])
                self.assertEqual(case['task']['follow_up_case_id'],case['id'])
                self.assertEqual(case['state'],'open');self.assertEqual(case['basis'],'explicit_human_follow_up')
                await self.domain('records','followup-outcome',{'$resource_id':case['id'],'expected_version':'1',
                    'occurred_at':'2026-12-01T10:00','source':'سجل الزيارة الفعلية','outcome':'uncertain',
                    'task_outcome':'completed','note':'اكتملت الزيارة والسبب لا يزال غير محسوم'})
                current=await self.query('records','followup-case',{'$resource_id':case['id']},'/follow-up/cases/'+case['id'])
                self.assertEqual((current['version'],current['state'],current['latest_outcome']['outcome']),(2,'open','uncertain'))
                self.assertEqual(current['latest_outcome']['basis'],'explicit_human_outcome')
                self.assertEqual(current['latest_outcome']['task_outcome'],'completed')
                self.assertEqual(current['latest_outcome']['task_id'],case['task_id'])
                self.assertEqual(len((await self.records('/tasks/'+case['task_id']+'/executions'))['items']),1)
                if category=='clinical':
                    health=(await self.records('/health/records'))['items']
                    owned=[row for row in health if row['animal_id']==animal['id']]
                    self.assertFalse(any(row['kind']=='diagnosis' or row.get('product') or row.get('quantity') for row in owned))
                    self.assertTrue(any(row['kind']=='case' for row in owned))
                    self.assertTrue(any(row['kind']=='follow_up' for row in owned))
                await expect(self.page.locator('#page-records .domain-result')).to_contain_text('غير محسومة')
                self.assertTrue(await self.page.evaluate('document.documentElement.scrollWidth<=window.innerWidth+1'))
                results.append({'species':species,'category':category,'source_kind':kind,'source_id':original['id'],
                    'case_id':case['id'],'task_id':case['task_id'],'case_version':current['version'],
                    'case_state':current['state'],'outcome':current['latest_outcome']['outcome']})
        self.assertEqual(self.errors,[])
        self.witness.update(assertions_completed=True,cases=results)

    async def test_clinical_cache_is_removed_after_current_health_permission_revocation(self):
        animal=await self.add_animal('v8-private-followup')
        observation=await self.command('/health/records',{'animal_id':animal['id'],'kind':'observation',
            'occurred_at':'2026-12-01T08:00:00Z','source':'ملاحظة خاصة','description':'علامة سريرية محفوظة'})
        case=await self.command('/follow-up/cases',{'animal_id':animal['id'],'category':'clinical',
            'source_kind':'health_observation','source_id':observation['id'],'expected_source_version':1,
            'opened_at':'2026-12-01T09:00:00Z','source':'قرار صاحب الصلاحية','note':'محتوى سريري خاص',
            'task_title':'مهمة سريرية خاصة','due_at':'2026-12-01T12:00:00Z'})
        await self.command('/follow-up/cases/'+case['id']+'/outcomes',{'expected_version':1,
            'occurred_at':'2026-12-01T10:00:00Z','source':'مراجع بشري','outcome':'uncertain',
            'task_outcome':'partial','note':'نتيجة سريرية خاصة'})
        await self.command('/attachments',{'resource_type':'task','resource_id':case['task_id'],
            'media_type':'text/plain','content_base64':base64.b64encode(b'synthetic clinical note').decode()})
        general=await self.command('/tasks',{'title':'مهمة عامة','due_at':'2026-12-01T12:00:00Z','source':'قرار عام'})
        await self.command('/tasks/'+general['id']+'/executions',{'occurred_at':'2026-12-01T11:00:00Z',
            'source':'سجل عام','outcome':'completed','note':'نتيجة عامة'})
        protected=['/follow-up/cases?category=clinical','/follow-up/cases/'+case['id'],
            '/follow-up/cases/'+case['id']+'/outcomes','/tasks?include_clinical=true','/tasks?include_clinical=t','/tasks?include_clinical=y',
            '/tasks/'+case['task_id']+'/executions','/attachments?include_clinical=true']
        retained=['/tasks','/tasks/'+general['id']+'/executions','/follow-up/cases?category=general']
        phrase='v8 native clinical read vault phrase'
        await self.page.evaluate('''async ([farm,routes,phrase])=>{
            const {ReadVault}=await import('/static/read-vault.mjs');const vault=new ReadVault();
            const session=await (await fetch('/api/session')).json();const collections={};
            for(const suffix of routes){const response=await fetch('/api/farms/'+farm+suffix);
                if(!response.ok)throw Error('Owner read failed '+suffix);collections[suffix]=await response.json();}
            await vault.setup(session.user.username,phrase,{verifiedUser:session.user,farms:session.farms,
                verified_at:new Date().toISOString(),farmData:{[farm]:{collections}}});vault.lock();
        }''',[self.owner['farm_id'],protected+retained,phrase])
        try:
            with sqlite3.connect(self.state/'access.sqlite3') as con:
                con.execute("UPDATE memberships SET role='viewer' WHERE farm_id=? AND user_id=?",
                            (self.owner['farm_id'],self.owner['actor_id']))
            await self.page.reload();await self.page.locator('#app-shell').wait_for(state='visible')
            await expect(self.page.locator('[data-refresh]').first).to_be_enabled()
            denied=await self.context.request.get(self.url+'/api/farms/'+self.owner['farm_id']+protected[1])
            self.assertEqual(denied.status,403)
            await self.page.locator('#open-vault').click();await self.page.locator('#vault-action').select_option('unlock')
            await self.page.locator('#vault-passphrase').fill(phrase);await self.page.locator('#vault-form button[type=submit]').click()
            await self.page.locator('#vault-dialog').wait_for(state='hidden',timeout=8000)
            keys=await self.page.evaluate('''async ([farm,phrase])=>{
                const {ReadVault}=await import('/static/read-vault.mjs');const vault=new ReadVault();
                const snapshot=await vault.unlock('browser-owner',phrase);vault.lock();
                return Object.keys(snapshot.farmData[farm].collections);
            }''',[self.owner['farm_id'],phrase])
            for suffix in protected:self.assertNotIn(suffix,keys,suffix)
            for suffix in retained:self.assertIn(suffix,keys,suffix)
            self.assertEqual(self.errors,[])
            self.witness.update(assertions_completed=True,protected_removed=protected,general_retained=retained,live_denial=403)
        finally:
            with sqlite3.connect(self.state/'access.sqlite3') as con:
                con.execute("UPDATE memberships SET role='owner' WHERE farm_id=? AND user_id=?",
                            (self.owner['farm_id'],self.owner['actor_id']))

    async def test_three_species_mixed_farm_report_matches_independent_reference(self):
        start,mid,end='2026-12-04T00:00:00Z','2026-12-04T12:00:00Z','2026-12-05T00:00:00Z'
        animals={};references=[]
        for row in REFERENCE['by_species_activity']:
            species,activity=row['species'],row['activity']
            animal=await self.add_animal('v8-cycle-'+species,species);animals[species]=animal
            ration=await self.command('/rations',{'name':'ration-'+species,'species':species,'activity':activity,
                'state':'approved','source':'وثيقة مؤهلة للنوع','components':[{'name':'hay','quantity':'4','unit':'kg'}],
                'analysis':{'source':'مختبر المادة الجافة','dry_matter_percent':'80'}})
            lot=await self.command('/feed-lots',{'name':'cycle-lot-'+species,'quantity':'4','unit':'kg',
                'total_cost':row['direct_expense'],'currency':'SAR','received_at':start})
            issue=await self.command('/feed-issues',{'animal_id':animal['id'],'lot_id':lot['id'],
                'quantity':'4','unit':'kg','occurred_at':mid,'note':None})
            await self.command('/feedings',{'ration_id':ration['id'],'ration_version':1,'animal_id':animal['id'],
                'activity':activity,'unit':'kg','provided':'4','leftover':'0.5','waste':'0.5','occurred_at':end,
                'interval_start':start,'interval_end':end,'source':'وزن تقديم وبقايا للفترة كاملة',
                'measurement_basis':'measured_mass_balance','coverage':'complete_interval','feed_issue_ids':[issue['id']]})
            invoice=None
            for kind,amount in [('sale',row['recorded_sales']),('invoice',row['recorded_invoices']),('collection',row['cash_collected'])]:
                reference='v8-cycle-'+species+'-'+kind
                fields={'kind':kind,'reference':reference,'currency':'SAR','amount':amount,
                    'occurred_at':'2026-12-04T12:00','species':species,'activity':activity}
                if kind=='collection':fields['invoice_id']=invoice['id']
                await self.domain('finance','finance-record',fields)
                fact=next(record for record in (await self.records('/financial-records'))['items'] if record['reference']==reference)
                if kind=='invoice':invoice=fact
                references.append(fact['id'])
        shared=await self.command('/feed-lots',{'name':'v8-shared-cost','quantity':'5','unit':'kg','total_cost':'0.05',
            'currency':'SAR','received_at':start})
        issue=await self.command('/feed-issues',{'animal_id':animals['goat']['id'],'lot_id':shared['id'],
            'quantity':'5','unit':'kg','occurred_at':mid,'note':None})
        envelopes=[row['envelope'] for row in (await self.records('/supply/outbox?limit=100'))['items']]
        for envelope in envelopes:
            await self.command('/supply/outbox/dispatch',{'event_id':envelope['event_id']})
        event=next(envelope for envelope in envelopes if envelope['resource_id']==issue['id'])
        policy=await self.command('/allocation-policies',{'name':'independent thirds','period_start':start,'period_end':end,
            'basis':'head_days','source':'documented allocation sheet','centers':[
                {'center_id':str(index+1).zfill(2)+'-'+row['species'],'weight':'1','source':'verified share '+str(index+1),
                 'species':row['species'],'activity':row['activity']} for index,row in enumerate(REFERENCE['by_species_activity'])]})
        allocation=await self.command('/cost-allocations',{'policy_id':policy['id'],'policy_version':1,'source_event_ids':[event['event_id']]})
        params={'from_at':start,'until_at':end,'revenue_basis':'sale'}
        for _ in range(40):
            response=await self.context.request.get(self.url+'/api/farms/'+self.owner['farm_id']+'/reports/farm-cycle',params=params)
            self.assertEqual(response.status,200,await response.text());report=await response.json()
            if report['coverage']['synchronized']:break
            await asyncio.sleep(.2)
        self.assertTrue(report['coverage']['synchronized'])
        result=await self.query('finance','farm-cycle',{'from_at':'2026-12-04T00:00','until_at':'2026-12-05T00:00',
            'revenue_basis':'sale'},'/reports/farm-cycle')
        self.assertEqual(len(result['by_species_activity']),3)
        self.assertEqual(len(result['by_currency']),1)
        for expected in REFERENCE['by_species_activity']:
            actual=next(row for row in result['by_species_activity'] if row['species']==expected['species'])
            for field in ('activity','direct_expense','allocated_expense','documented_expense','recorded_sales','recorded_invoices','cash_collected'):
                self.assertEqual(actual[field],expected[field],(expected['species'],field))
            self.assertEqual(actual['documented_contribution'],expected['sale_contribution']);self.assertIsNone(actual['net_profit'])
        for field in ('documented_expense','recorded_sales','recorded_invoices','cash_collected'):
            self.assertEqual(result['by_currency'][0][field],REFERENCE['farm'][field])
        self.assertEqual(result['by_currency'][0]['documented_contribution'],'540.49')
        self.assertIsNone(result['by_currency'][0]['net_profit'])
        self.assertEqual(result['coverage']['distinct_selected_expense_sources'],4)
        self.assertEqual(set(result['provenance']['financial_record_ids']),set(references))
        self.assertEqual(result['provenance']['allocation_ids'],[allocation['id']])
        await expect(self.page.locator('#page-finance .domain-result')).to_contain_text('الهامش من السجلات المحددة')
        self.assertEqual(self.errors,[])
        self.witness.update(assertions_completed=True,reference=REFERENCE,actual=result)

    async def test_invoice_without_collection_remains_separate_in_financial_view(self):
        await self.domain('finance','finance-record',{'kind':'invoice','reference':'v8-uncollected-invoice','currency':'QAR',
            'amount':'101.01','occurred_at':'2026-11-25T10:00','species':'cattle','activity':'dairy'})
        result=await self.query('finance','farm-cycle',{'from_at':'2026-11-25T00:00','until_at':'2026-11-26T00:00',
            'revenue_basis':'invoice'},'/reports/farm-cycle')
        row=next(item for item in result['by_currency'] if item['currency']=='QAR')
        self.assertEqual(row['recorded_invoices'],'101.01');self.assertEqual(row['recorded_revenue'],'101.01')
        self.assertIsNone(row['cash_collected']);self.assertIsNone(row['recorded_sales'])
        self.assertIsNone(row['documented_contribution']);self.assertIsNone(row['net_profit'])
        self.assertEqual(row['financial_record_counts'],{'sale':0,'invoice':1,'collection':0})
        panel=self.page.locator('#page-finance .domain-result')
        await expect(panel).to_contain_text('الفواتير المسجلة');await expect(panel).to_contain_text('المحصّل نقدًا')
        await expect(panel).to_contain_text('غير معلوم / غير مسجّل')
        self.assertEqual(self.errors,[])
        self.witness.update(assertions_completed=True,actual=row)
