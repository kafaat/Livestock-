import json
from pathlib import Path
import tempfile
import time
import unittest
from urllib.parse import parse_qs, urlsplit
from uuid import UUID

import httpx

from services.access.app import create_app, provision


class AccessV6Tests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = Path(self.tmp.name) / 'access.sqlite3'
        self.owner = provision(self.path, username='owner-v6', password='synthetic-private-pass-678', display_name='مالك')

    async def asyncTearDown(self):
        self.tmp.cleanup()

    async def test_errors_and_responses_include_a_bounded_correlation_id(self):
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=create_app(self.path)), base_url='http://access') as client:
            response = await client.post('/v1/login', json={})
            self.assertEqual(response.status_code, 422)
            correlation = response.headers.get('x-correlation-id')
            self.assertIsNotNone(correlation, 'Every failed request must be traceable')
            UUID(correlation)
            self.assertEqual(response.json()['error']['correlation_id'], correlation)
            supplied = '11111111-2222-4333-8444-555555555555'
            response = await client.get('/health/live', headers={'X-Correlation-ID': supplied})
            self.assertEqual(response.headers.get('x-correlation-id'), supplied)
            response = await client.get('/health/live', headers={'X-Correlation-ID': 'not-valid ' * 100})
            self.assertNotEqual(response.headers.get('x-correlation-id'), 'not-valid ' * 100)
            UUID(response.headers['x-correlation-id'])

    async def test_veterinarian_has_health_permission_but_cannot_issue_feed(self):
        try:
            vet = provision(self.path, username='vet-v6', password='synthetic-private-pass-789', display_name='بيطري',
                            role='veterinarian', tenant_id=self.owner['tenant_id'], farm_id=self.owner['farm_id'])
        except ValueError as error:
            self.fail(f'Specialized current role is unavailable: {error}')
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=create_app(self.path)), base_url='http://access') as client:
            session = (await client.post('/v1/login', json={'username':'vet-v6','password':'synthetic-private-pass-789'})).json()
            headers = {'Authorization':'Bearer '+session['access_token']}
            response = await client.post('/v1/authorize', headers=headers, json={'farm_id':vet['farm_id'],'permission':'health.write'})
            self.assertEqual(response.status_code,200)
            self.assertEqual(response.json()['role'],'veterinarian')
            denied = await client.post('/v1/authorize', headers=headers, json={'farm_id':vet['farm_id'],'permission':'operations.write'})
            self.assertEqual(denied.status_code,403)
            self.assertIn('health.write',session['farms'][0]['permissions'])
            self.assertNotIn('operations.write',session['farms'][0]['permissions'])

    async def test_unconfigured_oidc_is_explicitly_disabled(self):
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=create_app(self.path)), base_url='http://access') as client:
            response=await client.get('/v1/oidc/config')
            self.assertEqual(response.status_code,200)
            self.assertEqual(response.json(),{'enabled':False})
            response=await client.post('/v1/oidc/start',json={})
            self.assertEqual(response.status_code,503)
            self.assertEqual(response.json()['error']['code'],'OIDC_DISABLED')

    async def test_collaborator_can_only_request_explicit_shares_and_owner_can_verify_subject(self):
        try:
            guest=provision(self.path,username='cooperative-guest',password='synthetic-cooperative-pass-789',display_name='عضو تعاونية',
                            role='collaborator',tenant_id=self.owner['tenant_id'],farm_id=self.owner['farm_id'])
        except ValueError as error:self.fail(f'Limited cooperative role is unavailable: {error}')
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=create_app(self.path)),base_url='http://access') as client:
            session=(await client.post('/v1/login',json={'username':'cooperative-guest','password':'synthetic-cooperative-pass-789'})).json()
            headers={'Authorization':'Bearer '+session['access_token']}
            for permission in ['herd.read','tracking.read','health.read','economics.read','operations.write','sharing.manage']:
                response=await client.post('/v1/authorize',headers=headers,json={'farm_id':guest['farm_id'],'permission':permission})
                self.assertEqual(response.status_code,403,permission)
            response=await client.post('/v1/authorize',headers=headers,json={'farm_id':guest['farm_id'],'permission':'shared.read'})
            self.assertEqual(response.status_code,200)
            path=f'/v1/farms/{guest["farm_id"]}/members/{guest["actor_id"]}'
            self.assertEqual((await client.get(path,headers=headers)).status_code,403)
            owner=(await client.post('/v1/login',json={'username':'owner-v6','password':'synthetic-private-pass-678'})).json()
            response=await client.get(path,headers={'Authorization':'Bearer '+owner['access_token']})
            self.assertEqual(response.status_code,200,response.text)
            self.assertEqual(response.json(),{'id':guest['actor_id'],'role':'collaborator'})


if __name__ == '__main__':
    unittest.main()
