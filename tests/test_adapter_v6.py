import importlib
import json
from pathlib import Path
import tempfile
import unittest
from datetime import datetime, timezone
import httpx
from common.auth import Principal


class Access:
    async def authorize(self,token,farm,permission):
        return Principal('actor','tenant-other' if token.startswith('other') else 'tenant-local',farm,'owner')


class AdapterTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.root=Path(self.tmp.name)
        try:self.module=importlib.import_module('services.sahool_adapter.app')
        except ModuleNotFoundError:self.fail('Optional standalone-safe adapter is missing')
        self.mapping=self.root/'map.json';self.mapping.write_text(json.dumps({'version':1,'mappings':[
            {'tenant_id':'tenant-local','farm_id':'farm-local','sahool_tenant_id':'tenant-remote','sahool_field_id':'field-remote'}]}))
        self.secret=self.root/'token';self.secret.write_text('synthetic-sahool-token-1234567');self.secret.chmod(0o600)
        self.mode='ok';self.calls=[]
        def remote(request):
            self.calls.append(request)
            if self.mode=='down':raise httpx.ConnectError('offline',request=request)
            if self.mode=='revoked':return httpx.Response(403,json={'detail':'denied'})
            return httpx.Response(200,json={'tenant_id':'wrong-tenant' if self.mode=='wrong' else 'tenant-remote',
                'field_id':'field-remote','generated_at':'2026-12-07T10:00:00Z','weather_history':{'available':False},
                'imagery_timeline':{'available':False},'drawing_context':{'available':True,'features':[]},
                'readiness':{'complete':False,'warnings':['weather missing']},'ai_policy_envelope':{'secret':'never-forward'}})
        self.app=self.module.create_app(self.root/'adapter.sqlite3',Access(),sahool_url='https://sahool.example',
            mappings_file=self.mapping,token_file=self.secret,transport=httpx.MockTransport(remote),
            clock=lambda:datetime(2026,12,7,10,tzinfo=timezone.utc))
        self.client=httpx.AsyncClient(transport=httpx.ASGITransport(app=self.app),base_url='http://adapter',
            headers={'Authorization':'Bearer owner-synthetic-token-1234567'})

    async def asyncTearDown(self):
        if hasattr(self,'client'):await self.client.aclose()
        self.tmp.cleanup()

    async def test_source_scoped_context_is_readonly_and_keeps_unknown_data(self):
        response=await self.client.get('/v1/farms/farm-local/context')
        self.assertEqual(response.status_code,200,response.text)
        data=response.json();self.assertEqual(data['status'],'current_response')
        self.assertFalse(data['context']['weather_history']['available']);self.assertNotIn('secret',response.text)
        request=self.calls[0];self.assertEqual(request.method,'GET')
        self.assertEqual(request.url.path,'/api/v1/fields/field-remote/ai-context-pack')
        self.assertNotIn('owner-synthetic',str(request.headers))
        self.assertEqual((await self.client.post('/v1/farms/farm-local/context',json={})).status_code,405)

    async def test_outage_returns_explicitly_stale_cache_but_revocation_does_not(self):
        self.assertEqual((await self.client.get('/v1/farms/farm-local/context')).status_code,200)
        self.mode='down';result=(await self.client.get('/v1/farms/farm-local/context')).json()
        self.assertEqual(result['status'],'cached_stale');self.assertTrue(result['stale'])
        self.mode='revoked';response=await self.client.get('/v1/farms/farm-local/context')
        self.assertEqual(response.status_code,502)
        self.assertNotIn('weather_history',response.text)
        self.mode='down';result=(await self.client.get('/v1/farms/farm-local/context')).json()
        self.assertEqual(result['status'],'unavailable')
        self.assertIsNone(result['context'])
        self.mode='ok';await self.client.get('/v1/farms/farm-local/context')
        self.mode='down';result=(await self.client.get('/v1/farms/farm-local/context')).json()
        self.assertEqual(result['status'],'cached_stale')
        self.assertEqual((await self.client.get('/health/ready')).status_code,200)

    async def test_other_scope_and_wrong_upstream_tenant_never_receive_cached_context(self):
        await self.client.get('/v1/farms/farm-local/context')
        response=await self.client.get('/v1/farms/farm-local/context',headers={'Authorization':'Bearer other-synthetic-token-1234567'})
        self.assertEqual(response.status_code,404)
        self.mode='wrong';response=await self.client.get('/v1/farms/farm-local/context')
        self.assertEqual(response.status_code,502)
        self.assertNotIn('weather_history',response.text)


if __name__=='__main__':unittest.main()
