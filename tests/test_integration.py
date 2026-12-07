"""Actual Access → BFF → Herd/Operations → SQLite, using in-process ASGI HTTP.

No database, authorization or domain method is mocked on the success paths.
Only the named lost-reply transport test injects a transport failure, after the
real operation has committed. This suite is not TCP/browser/Docker acceptance.
"""
import asyncio
from contextlib import closing
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path
import tempfile
import unittest
from uuid import uuid4

import httpx

from common.auth import AccessClient
from common.clients import HerdClient
from services.access.app import create_app as access_app, provision
from services.herd.app import create_app as herd_app
from services.operations.app import create_app as operations_app
from services.web.app import create_app as web_app

NOW=datetime(2026,12,7,12,tzinfo=timezone.utc)
ORIGIN='http://127.0.0.1:8080'


class LoseOneCommittedReply(httpx.AsyncBaseTransport):
    def __init__(self,app):
        self.inner=httpx.ASGITransport(app=app)
        self.lost=False

    async def handle_async_request(self,request):
        response=await self.inner.handle_async_request(request)
        if request.method=='POST' and request.url.path.endswith('/feed-issues') and response.status_code==201 and not self.lost:
            self.lost=True
            await response.aread();await response.aclose()
            raise httpx.ReadTimeout('Synthetic lost reply after commit',request=request)
        return response


class ServiceIntegrationTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        asyncio.get_running_loop().slow_callback_duration=2
        self.tmp=tempfile.TemporaryDirectory();self.root=Path(self.tmp.name)
        self.access_db=self.root/'access.sqlite3';self.herd_db=self.root/'herd.sqlite3';self.ops_db=self.root/'operations.sqlite3'
        self.owner=provision(self.access_db,username='owner',password='synthetic-only-password',display_name='مالك')
        self.viewer=provision(self.access_db,username='viewer',password='synthetic-only-password',display_name='قارئ',role='viewer',tenant_id=self.owner['tenant_id'],farm_id=self.owner['farm_id'])
        self.other=provision(self.access_db,username='other',password='synthetic-only-password',display_name='آخر')
        self.build_apps()
        self.client=httpx.AsyncClient(transport=httpx.ASGITransport(app=self.web,raise_app_exceptions=False),base_url=ORIGIN)
        self.farm=self.owner['farm_id'];self.csrf=None
        await self.login()

    def build_apps(self,*,lose_reply=False):
        self.access=access_app(self.access_db,clock=lambda:NOW)
        atransport=httpx.ASGITransport(app=self.access)
        aclient=AccessClient('http://access.test',transport=atransport)
        self.herd=herd_app(self.herd_db,aclient,clock=lambda:NOW)
        htransport=httpx.ASGITransport(app=self.herd)
        hclient=HerdClient('http://herd.test',transport=htransport)
        self.operations=operations_app(self.ops_db,aclient,hclient,clock=lambda:NOW)
        otransport=LoseOneCommittedReply(self.operations) if lose_reply else httpx.ASGITransport(app=self.operations)
        self.web=web_app(access_url='http://access.test',herd_url='http://herd.test',operations_url='http://operations.test',
                         public_origin=ORIGIN,allow_insecure_local=True,
                         transports={'access':atransport,'herd':htransport,'operations':otransport})

    async def asyncTearDown(self):
        await self.client.aclose();self.tmp.cleanup()

    async def login(self,username='owner'):
        r=await self.client.post('/api/login',json={'username':username,'password':'synthetic-only-password'},headers={'Origin':ORIGIN})
        self.assertEqual(r.status_code,200,r.text);self.csrf=r.json()['csrf_token']
        return r

    def headers(self,key=None):
        return {'Origin':ORIGIN,'X-CSRF-Token':self.csrf,'Idempotency-Key':key or str(uuid4())}

    def path(self,resource,farm=None):return f'/api/farms/{farm or self.farm}/{resource}'

    async def animal(self,tag='GOAT-01',species='goat'):
        payload={'tag':tag,'species':species,'sex':'female','breed':None,
                 'birth':{'mode':'known','date':'2026-01-01'},'dam_id':None,'sire_id':None}
        r=await self.client.post(self.path('animals'),json=payload,headers=self.headers())
        self.assertEqual(r.status_code,201,r.text)
        return r.json()

    async def lot(self):
        payload={'name':'علف تجريبي','quantity':'5.2','unit':'kg','total_cost':'52.00','currency':'SAR','received_at':'2026-12-05T09:00:00+03:00'}
        r=await self.client.post(self.path('feed-lots'),json=payload,headers=self.headers())
        self.assertEqual(r.status_code,201,r.text);return r.json()

    async def test_login_cookie_never_exposes_bearer_in_browser_json(self):
        r=await self.login()
        self.assertNotIn('access_token',r.json())
        cookie=r.headers['set-cookie'].lower()
        self.assertIn('httponly',cookie);self.assertIn('samesite=strict',cookie)
        session=await self.client.get('/api/session')
        self.assertEqual(session.json()['farms'][0]['id'],self.farm)
        self.assertEqual(session.headers['cache-control'],'no-store')

    async def test_three_species_and_weight_persist_after_service_recreation(self):
        animals=[await self.animal('TAG-'+species,species) for species in ['cattle','sheep','goat']]
        for animal in animals:
            r=await self.client.post(self.path('animals/'+animal['id']+'/weights'),headers=self.headers(),
                                    json={'quantity':'32125','unit':'g','observed_at':'2026-12-06T10:00:00+03:00','method':'ميزان','source':'قياس مباشر'})
            self.assertEqual(r.status_code,201,r.text)
            self.assertEqual(Decimal(r.json()['quantity_kg']),Decimal('32.125'))
        cookies=self.client.cookies
        await self.client.aclose();self.build_apps()
        self.client=httpx.AsyncClient(transport=httpx.ASGITransport(app=self.web),base_url=ORIGIN,cookies=cookies)
        r=await self.client.get(self.path('animals'))
        self.assertEqual({x['species'] for x in r.json()['items']},{'cattle','sheep','goat'})
        for animal in animals:
            r=await self.client.get(self.path('animals/'+animal['id']+'/weights'))
            self.assertEqual(len(r.json()['items']),1)

    async def test_feed_stock_expense_replay_and_exact_void(self):
        animal=await self.animal();lot=await self.lot();issues=[]
        for amount in ['2.1','3']:
            key=str(uuid4());body={'animal_id':animal['id'],'lot_id':lot['id'],'quantity':amount,'unit':'kg','occurred_at':'2026-12-06T12:00:00+03:00','note':None}
            r=await self.client.post(self.path('feed-issues'),json=body,headers=self.headers(key))
            self.assertEqual(r.status_code,201,r.text);issues.append(r.json())
            replay=await self.client.post(self.path('feed-issues'),json=body,headers=self.headers(key))
            self.assertEqual(replay.status_code,200,replay.text);self.assertEqual(replay.json()['id'],r.json()['id'])
        lots=(await self.client.get(self.path('feed-lots'))).json()['items']
        self.assertEqual(Decimal(lots[0]['remaining_quantity_kg']),Decimal('0.1'))
        self.assertEqual(Decimal(lots[0]['remaining_cost']),Decimal('1.00'))
        key=str(uuid4());body={'expected_version':issues[0]['version'],'reason':'تصحيح صرف مكرر مسجل'}
        result=await self.client.post(self.path('feed-issues/'+issues[0]['id']+'/void'),json=body,headers=self.headers(key))
        self.assertEqual(result.status_code,200,result.text);self.assertEqual(result.json()['state'],'voided')
        replay=await self.client.post(self.path('feed-issues/'+issues[0]['id']+'/void'),json=body,headers=self.headers(key))
        self.assertEqual(replay.status_code,200,replay.text)
        lots=(await self.client.get(self.path('feed-lots'))).json()['items']
        self.assertEqual(Decimal(lots[0]['remaining_quantity_kg']),Decimal('2.2'))
        costs=(await self.client.get(self.path('cost-summary'))).json()['by_currency'][0]
        self.assertEqual(Decimal(costs['acquisition_cost']),Decimal('52'))
        self.assertEqual(Decimal(costs['feed_expense']),Decimal('30'))
        self.assertEqual(len((await self.client.get(self.path('feed-issues'))).json()['items']),2)

    async def test_real_membership_denies_other_farm_and_viewer_write(self):
        animal=await self.animal()
        other=await self.client.get(self.path('animals',self.other['farm_id']))
        self.assertEqual(other.status_code,403)
        await self.login('viewer')
        self.assertEqual((await self.client.get(self.path('animals'))).status_code,200)
        body={'quantity':'20','unit':'kg','observed_at':'2026-12-06T10:00:00+03:00','method':'ميزان','source':'مباشر'}
        self.assertEqual((await self.client.post(self.path('animals/'+animal['id']+'/weights'),json=body,headers=self.headers())).status_code,403)

    async def test_csrf_origin_and_logout_are_enforced_by_real_session(self):
        body={'tag':'X','species':'goat','sex':'unknown','breed':None,'birth':{'mode':'unknown'},'dam_id':None,'sire_id':None}
        wrongcsrf=self.headers();wrongcsrf['X-CSRF-Token']='wrong'
        self.assertEqual((await self.client.post(self.path('animals'),json=body,headers=wrongcsrf)).status_code,403)
        wrongorigin=self.headers();wrongorigin['Origin']='https://attacker.invalid'
        self.assertEqual((await self.client.post(self.path('animals'),json=body,headers=wrongorigin)).status_code,403)
        missingorigin=self.headers();del missingorigin['Origin']
        self.assertEqual((await self.client.post(self.path('animals'),json=body,headers=missingorigin)).status_code,403)
        self.assertEqual((await self.client.post('/api/logout',json={},headers=self.headers())).status_code,204)
        self.assertEqual((await self.client.get('/api/session')).status_code,401)
        self.assertEqual((await self.client.get(self.path('animals'))).status_code,401)

    async def test_authority_headers_cannot_spoof_tenant(self):
        headers=self.headers();headers.update({'X-Tenant-ID':self.other['tenant_id'],'X-User-ID':self.other['actor_id']})
        body={'tag':'X','species':'goat','sex':'unknown','breed':None,'birth':{'mode':'unknown'},'dam_id':None,'sire_id':None,'tenant_id':self.other['tenant_id']}
        r=await self.client.post(self.path('animals'),json=body,headers=headers)
        self.assertEqual(r.status_code,422)
        self.assertEqual((await self.client.get(self.path('animals'))).json()['items'],[])

    async def test_missing_and_zero_are_not_silently_normalized(self):
        animal=await self.animal()
        base={'quantity':'0','unit':'kg','observed_at':'2026-12-06T10:00:00+03:00','method':'ميزان','source':'مباشر'}
        r=await self.client.post(self.path('animals/'+animal['id']+'/weights'),json=base,headers=self.headers())
        self.assertEqual(r.status_code,422)
        del base['quantity']
        r=await self.client.post(self.path('animals/'+animal['id']+'/weights'),json=base,headers=self.headers())
        self.assertEqual(r.status_code,422)
        self.assertEqual((await self.client.get(self.path('animals/'+animal['id']+'/weights'))).json()['items'],[])

    async def test_lost_committed_reply_replays_without_second_stock_effect(self):
        animal=await self.animal();lot=await self.lot()
        cookies=self.client.cookies
        await self.client.aclose();self.build_apps(lose_reply=True)
        self.client=httpx.AsyncClient(transport=httpx.ASGITransport(app=self.web),base_url=ORIGIN,cookies=cookies)
        key=str(uuid4());body={'animal_id':animal['id'],'lot_id':lot['id'],'quantity':'2.1','unit':'kg','occurred_at':'2026-12-06T12:00:00+03:00','note':None}
        first=await self.client.post(self.path('feed-issues'),json=body,headers=self.headers(key))
        self.assertEqual(first.status_code,503,first.text)
        second=await self.client.post(self.path('feed-issues'),json=body,headers=self.headers(key))
        self.assertEqual(second.status_code,200,second.text)
        self.assertEqual(len((await self.client.get(self.path('feed-issues'))).json()['items']),1)
        remaining=(await self.client.get(self.path('feed-lots'))).json()['items'][0]['remaining_quantity_kg']
        self.assertEqual(Decimal(remaining),Decimal('3.1'))

    async def test_invalid_json_is_a_client_error_not_internal_failure(self):
        headers=self.headers();headers['Content-Type']='application/json'
        r=await self.client.post(self.path('animals'),content='{broken',headers=headers)
        self.assertEqual(r.status_code,400,r.text)
        self.assertEqual(r.json()['error']['code'],'INVALID_JSON')

    async def test_chunked_oversize_body_is_rejected(self):
        async def chunks():
            yield b'{"tag":"'+b'x'*40000
            yield b'y'*40000+b'"}'
        headers=self.headers();headers['Content-Type']='application/json'
        r=await self.client.post(self.path('animals'),content=chunks(),headers=headers)
        self.assertEqual(r.status_code,413,r.text)

    async def test_nonfinite_json_and_invalid_unicode_are_client_errors(self):
        bodies=[b'{"name":NaN}',b'{"name":Infinity}',b'{"name":1e999}',b'{"name":"\\ud800"}']
        for body in bodies:
            with self.subTest(body=body):
                headers=self.headers();headers['Content-Type']='application/json'
                r=await self.client.post(self.path('feed-lots'),content=body,headers=headers)
                self.assertEqual(r.status_code,400,r.text)
                self.assertEqual(r.json()['error']['code'],'INVALID_JSON')

    def test_insecure_nonloopback_origin_is_refused(self):
        with self.assertRaises(ValueError):
            web_app(access_url='http://access.test',herd_url='http://herd.test',operations_url='http://ops.test',public_origin='http://example.test',allow_insecure_local=True)
