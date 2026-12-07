"""Read-only Arabic explanations use live owner authority and actual persisted facts."""
import json
import unittest
from uuid import uuid4

import httpx

from common.auth import AccessClient
from common.clients import HerdClient
from services.economics.app import create_app as economics_app
from services.tracking.app import create_app as tracking_app
from services.web.app import create_app as web_app
from tests import test_integration as integration


class EvidenceAssistantTests(unittest.IsolatedAsyncioTestCase):
    asyncSetUp = integration.ServiceIntegrationTests.asyncSetUp
    asyncTearDown = integration.ServiceIntegrationTests.asyncTearDown
    login = integration.ServiceIntegrationTests.login
    headers = integration.ServiceIntegrationTests.headers
    path = integration.ServiceIntegrationTests.path
    animal = integration.ServiceIntegrationTests.animal

    def build_apps(self):
        integration.ServiceIntegrationTests.build_apps(self)
        access = httpx.ASGITransport(app=self.access)
        herd = httpx.ASGITransport(app=self.herd)
        auth = AccessClient('http://access.test', transport=access)
        core = HerdClient('http://herd.test', transport=herd)
        self.tracking = tracking_app(self.root/'tracking.sqlite3', auth, core, clock=lambda:integration.NOW)
        self.economics = economics_app(self.root/'economics.sqlite3', auth, clock=lambda:integration.NOW)
        self.transports = {'access':access, 'herd':herd,
            'operations':httpx.ASGITransport(app=self.operations),
            'tracking':httpx.ASGITransport(app=self.tracking),
            'economics':httpx.ASGITransport(app=self.economics)}
        self.web = self.gateway(self.transports)

    def gateway(self, transports):
        return web_app(access_url='http://access.test',herd_url='http://herd.test',
            operations_url='http://operations.test',tracking_url='http://tracking.test',
            economics_url='http://economics.test',public_origin=integration.ORIGIN,
            allow_insecure_local=True,transports=transports)

    async def brief(self, topic, **query):
        return await self.client.get('/v1/livestock/assistant/'+topic,params={'farm_id':self.farm,**query})

    async def test_animal_explains_unknown_without_inventing_zero_and_selects_latest_instant(self):
        animal = await self.animal()
        result = await self.brief('animal',animal_id=animal['id'])
        self.assertEqual(result.status_code,200,result.text)
        first = result.json()
        self.assertEqual(first['mode'],'record_based_explanation')
        self.assertFalse(first['generation_used'])
        self.assertEqual(first['farm_id'],self.farm)
        self.assertIn('no_weight_observation',first['limitations'])
        self.assertEqual(len(first['evidence']),1)
        ids=[]
        for value,observed,basis in [('10','2026-03-01T10:00:00+03:00','measured'),
                                     ('12.125','2026-03-01T08:30:00+00:00','estimated')]:
            saved=await self.client.post(self.path('animals/'+animal['id']+'/weights'),headers=self.headers(),
                json={'quantity':value,'unit':'kg','observed_at':observed,'method':'scale',
                      'source':'independent field record','measurement_basis':basis})
            self.assertEqual(saved.status_code,201,saved.text);ids.append(saved.json()['id'])
        final=(await self.brief('animal',animal_id=animal['id'])).json()
        weight=next(row for row in final['evidence'] if row['resource_type']=='weight')
        self.assertEqual(weight['resource_id'],ids[1])
        self.assertEqual(weight['fields']['quantity_kg'],'12.125')
        self.assertEqual(weight['fields']['measurement_basis'],'estimated')
        self.assertIn('weight_not_measured',final['limitations'])
        self.assertTrue(all(set(s['evidence_ids'])<={e['id'] for e in final['evidence']} for s in final['statements']))

    async def test_current_farm_authorization_and_strict_query_cannot_be_overridden(self):
        animal=await self.animal()
        for query in ({'farm_id':self.other['farm_id'],'animal_id':animal['id']},
                      {'animal_id':animal['id'],'tenant_id':self.owner['tenant_id']},
                      {'animal_id':'not-a-uuid'}, {'animal_id':animal['id'],'provider_url':'https://example.invalid'}):
            result=await self.brief('animal',**query)
            self.assertIn(result.status_code,(403,422),result.text)
        duplicate=await self.client.get('/v1/livestock/assistant/animal',params=[
            ('farm_id',self.farm),('animal_id',animal['id']),('animal_id',animal['id'])])
        self.assertEqual(duplicate.status_code,422)
        await self.login('other')
        self.assertEqual((await self.brief('animal',animal_id=animal['id'])).status_code,403)
        self.assertEqual((await self.brief('animal',farm_id=self.other['farm_id'],animal_id=animal['id'])).status_code,404)
        self.client.cookies.clear()
        self.assertEqual((await self.brief('animal',animal_id=animal['id'])).status_code,401)

    async def test_alert_keeps_human_review_distinct_from_diagnosis(self):
        animal=await self.animal()
        r=await self.client.post(self.path('alerts'),headers=self.headers(),json={'animal_id':animal['id'],
            'observation':'انخفاض نشاط مسجل؛ يحتاج متابعة','observed_at':'2026-03-02T10:00:00Z',
            'source_reference':'field-note-07'})
        self.assertEqual(r.status_code,201,r.text);alert=r.json()
        review=await self.client.post(self.path('alerts/'+alert['id']+'/reviews'),headers=self.headers(),
            json={'expected_version':1,'outcome':'uncertain','note':'بانتظار فحص المربي','follow_up':'مراقبة فقط'})
        self.assertEqual(review.status_code,201,review.text)
        result=await self.brief('alert',alert_id=alert['id'])
        self.assertEqual(result.status_code,200,result.text)
        value=result.json()
        self.assertIn('observation_is_not_diagnosis',value['limitations'])
        self.assertEqual(value['evidence'][0]['fields']['review_outcome'],'uncertain')
        self.assertIsNone(value['evidence'][0]['fields']['clinical_diagnosis'])
        self.assertEqual((await self.brief('alert',alert_id=str(uuid4()))).status_code,404)

    async def test_finance_explains_only_documented_currency_amounts_not_profit(self):
        r=await self.client.post(self.path('financial-records'),headers=self.headers(),json={
            'kind':'invoice','reference':'evidence-invoice','currency':'SAR','amount':'123.45',
            'occurred_at':'2026-03-02T10:00:00Z','ledger_owner':'local_operational'})
        self.assertEqual(r.status_code,201,r.text)
        result=await self.brief('period',from_at='2026-03-01T00:00:00Z',until_at='2026-04-01T00:00:00Z',revenue_basis='invoice')
        self.assertEqual(result.status_code,200,result.text)
        value=result.json()
        self.assertIn('not_net_profit',value['limitations'])
        fields=value['evidence'][0]['fields']
        self.assertEqual(fields['by_currency'][0]['recorded_revenue'],'123.45')
        self.assertIsNone(fields['by_currency'][0]['documented_contribution'])
        self.assertIsNone(fields['net_profit'])
        self.assertIn('فاتورة', ' '.join(s['text_ar'] for s in value['statements']))

    async def test_health_explanation_obeys_current_clinical_permission(self):
        animal=await self.animal()
        response=await self.client.post(self.path('health/records'),headers=self.headers(),json={
            'animal_id':animal['id'],'kind':'observation','occurred_at':'2026-03-02T09:00:00Z',
            'description':'ملاحظة صحية خاصة','source':'سجل ميداني'})
        self.assertEqual(response.status_code,201,response.text)
        identifier=response.json()['id']
        result=await self.brief('health',record_id=identifier)
        self.assertEqual(result.status_code,200,result.text)
        self.assertIn('ملاحظة صحية خاصة',result.text)
        await self.login('viewer')
        denied=await self.brief('health',record_id=identifier)
        self.assertEqual(denied.status_code,403,denied.text)
        self.assertNotIn('ملاحظة صحية خاصة',denied.text)

    async def test_wrong_scope_upstream_and_outage_do_not_become_successful_advice(self):
        animal=await self.animal()
        def incorrect(request):
            if request.url.path.endswith('/weights'):
                return httpx.Response(200,json={'items':[]})
            return httpx.Response(200,json={**animal,'farm_id':self.other['farm_id'],'tag':'foreign-private'})
        wrong=self.gateway({**self.transports,'herd':httpx.MockTransport(incorrect)})
        async with httpx.AsyncClient(base_url=integration.ORIGIN,transport=httpx.ASGITransport(app=wrong),cookies=self.client.cookies) as client:
            result=await client.get('/v1/livestock/assistant/animal',params={'farm_id':self.farm,'animal_id':animal['id']})
            self.assertEqual(result.status_code,503,result.text)
            self.assertNotIn('foreign-private',result.text)
        def offline(request):
            raise httpx.ConnectError('controlled evidence outage',request=request)
        unavailable=self.gateway({**self.transports,'herd':httpx.MockTransport(offline)})
        async with httpx.AsyncClient(base_url=integration.ORIGIN,transport=httpx.ASGITransport(app=unavailable),cookies=self.client.cookies) as client:
            result=await client.get('/v1/livestock/assistant/animal',params={'farm_id':self.farm,'animal_id':animal['id']})
            self.assertEqual(result.status_code,503,result.text)
            self.assertNotIn('statements',result.json())
