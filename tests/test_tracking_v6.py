import importlib
from pathlib import Path
import tempfile
import unittest
from datetime import datetime, timezone
from uuid import uuid4

import httpx
from common.api import DomainError
from common.auth import Principal


class Access:
    async def authorize(self,token,farm,permission):
        tenant='tenant-b' if token.startswith('other') else 'tenant-a'
        role='viewer' if token.startswith('viewer') else 'owner'
        if role=='viewer' and permission.endswith('.write'):raise DomainError(403,'FORBIDDEN','لا صلاحية')
        return Principal('actor',tenant,farm,role)


class Herd:
    def __init__(self):self.animals={}
    async def get_animal(self,token,farm,animal):
        if animal not in self.animals:raise DomainError(404,'ANIMAL_NOT_FOUND','غير موجود')
        return self.animals[animal]


class TrackingTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.herd=Herd();self.farm='farm-a'
        self.a=str(uuid4());self.b=str(uuid4());self.herd.animals={self.a:{'id':self.a,'species':'goat'},self.b:{'id':self.b,'species':'cattle'}}
        self.headers={'Authorization':'Bearer owner-synthetic-token-1234567'}
        try:module=importlib.import_module('services.tracking.app')
        except ModuleNotFoundError:self.fail('Tracking business service is not implemented')
        self.app=module.create_app(Path(self.tmp.name)/'tracking.sqlite3',Access(),self.herd,
            clock=lambda:datetime(2026,12,7,10,tzinfo=timezone.utc))
        self.client=httpx.AsyncClient(transport=httpx.ASGITransport(app=self.app),base_url='http://tracking',headers=self.headers)

    async def asyncTearDown(self):
        if hasattr(self,'client'):await self.client.aclose()
        self.tmp.cleanup()

    async def post(self,path,body,key=None,headers=None):
        return await self.client.post('/v1/farms/'+self.farm+path,json=body,
            headers={'Idempotency-Key':key or str(uuid4()),**(headers or {})})

    async def device(self):
        response=await self.post('/devices',{'name':'طوق اختباري','external_id':'device-one','provider':'manual',
            'qualified_species':['goat','cattle'],'source_reference':'سجل اختبار محلي'})
        self.assertEqual(response.status_code,201,response.text)
        return response.json()

    async def assign(self,device,animal,at,version):
        return await self.post('/device-assignments',{'device_id':device['id'],'animal_id':animal,
            'effective_from':at,'expected_version':version,'reason':'نقل موثق'})

    async def test_late_telemetry_uses_historical_assignment_and_cannot_replace_newest_position(self):
        d=await self.device()
        self.assertEqual((await self.assign(d,self.a,'2026-12-01T00:00:00Z',1)).status_code,201)
        self.assertEqual((await self.assign(d,self.b,'2026-12-05T00:00:00Z',2)).status_code,201)
        def event(identifier,at,lat):return {'provider_event_id':identifier,'device_id':d['id'],'observed_at':at,
            'kind':'position','latitude':lat,'longitude':'44.1','accuracy_m':None}
        response=await self.post('/telemetry:batch',{'events':[event('new','2026-12-07T09:59:00Z','15.4'),event('old','2026-12-02T00:00:00Z','15.3')]})
        self.assertEqual(response.status_code,201,response.text)
        assignments={e['provider_event_id']:e['animal_id'] for e in response.json()['items']}
        self.assertEqual(assignments,{'new':self.b,'old':self.a})
        points=(await self.client.get('/v1/farms/farm-a/map')).json()['items']
        mapped={e['animal_id']:e for e in points}
        self.assertEqual(mapped[self.b]['status'],'recent')
        self.assertEqual(mapped[self.a]['status'],'stale')
        self.assertIsNone(mapped[self.a]['accuracy_m'])
        self.assertNotIn('stationary',str(mapped))

    async def test_exact_batch_replay_and_event_collision_have_one_effect(self):
        d=await self.device();await self.assign(d,self.a,'2026-12-01T00:00:00Z',1)
        body={'events':[{'provider_event_id':'one','device_id':d['id'],'observed_at':'2026-12-07T09:59:00Z',
            'kind':'position','latitude':'15.4','longitude':'44.1','accuracy_m':'0'}]}
        key=str(uuid4());first=await self.post('/telemetry:batch',body,key)
        repeat=await self.post('/telemetry:batch',body,key)
        self.assertEqual((first.status_code,repeat.status_code),(201,200))
        self.assertEqual(first.json(),repeat.json())
        changed={'events':[{**body['events'][0],'latitude':'16.2'}]}
        self.assertEqual((await self.post('/telemetry:batch',changed)).status_code,409)
        self.assertEqual(len((await self.client.get('/v1/farms/farm-a/telemetry')).json()['items']),1)

    async def test_scope_and_species_mismatch_reject_writes(self):
        d=await self.device()
        response=await self.assign(d,self.a,'2026-12-01T00:00:00Z',8)
        self.assertEqual(response.status_code,409)
        response=await self.post('/device-assignments',{'device_id':d['id'],'animal_id':self.a,'effective_from':'2026-12-01T00:00:00Z',
            'expected_version':1,'reason':'x'},headers={'Authorization':'Bearer other-synthetic-token-1234567'})
        self.assertEqual(response.status_code,404)
        response=await self.post('/devices',{'name':'x','external_id':'x','provider':'manual','qualified_species':['goat'],
            'source_reference':'test'},headers={'Authorization':'Bearer viewer-synthetic-token-12345'})
        self.assertEqual(response.status_code,403)

    async def test_unqualified_control_cannot_be_submitted_or_claim_applied(self):
        d=await self.device()
        response=await self.post('/commands',{'device_id':d['id'],'action':'apply_boundary','boundary_version':1,
            'expires_at':'2026-12-07T10:05:00Z','approval_reference':'human-record'})
        self.assertEqual(response.status_code,412)
        self.assertEqual(response.json()['error']['code'],'CONTROL_NOT_QUALIFIED')
        self.assertFalse(d['control_qualified'])


if __name__=='__main__':unittest.main()
