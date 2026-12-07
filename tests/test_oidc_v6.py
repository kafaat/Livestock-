import base64
import importlib
import json
from pathlib import Path
import tempfile
import time
import unittest
from urllib.parse import parse_qs, urlsplit

import httpx
import jwt
from cryptography.hazmat.primitives.asymmetric import rsa

from services.access.app import create_app, provision


class OIDCFlowTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = Path(self.tmp.name) / 'identity.sqlite3'
        self.owner = provision(self.path, username='owner-oidc', password='synthetic-oidc-owner-789', display_name='مالك')
        self.issuer='http://127.0.0.1:8765'
        self.private=rsa.generate_private_key(public_exponent=65537,key_size=2048)
        n=self.private.public_key().public_numbers()
        enc=lambda v:base64.urlsafe_b64encode(v.to_bytes((v.bit_length()+7)//8,'big')).rstrip(b'=').decode()
        self.jwk={'kty':'RSA','kid':'local-key','use':'sig','alg':'RS256','n':enc(n.n),'e':enc(n.e)}
        self.nonce=None;self.challenge=None;self.claim_changes={};self.seen_verifier=False;self.fail_provider=False
        def provider(request):
            if self.fail_provider:return httpx.Response(503,json={'error':'unavailable'})
            if request.url.path.endswith('openid-configuration'):
                return httpx.Response(200,json={'issuer':self.issuer,'authorization_endpoint':self.issuer+'/authorize',
                    'token_endpoint':self.issuer+'/token','jwks_uri':self.issuer+'/keys'})
            if request.url.path=='/keys':return httpx.Response(200,json={'keys':[self.jwk]})
            if request.url.path=='/token':
                import hashlib
                form=parse_qs(request.content.decode())
                actual=base64.urlsafe_b64encode(hashlib.sha256(form['code_verifier'][0].encode()).digest()).rstrip(b'=').decode()
                self.seen_verifier=(actual==self.challenge)
                claims={'iss':self.issuer,'aud':'livestock-local','sub':'subject-owner','iat':int(time.time()),
                    'exp':int(time.time())+120,'nonce':self.nonce,**self.claim_changes}
                token=jwt.encode(claims,self.private,algorithm='RS256',headers={'kid':'local-key'})
                return httpx.Response(200,json={'id_token':token,'token_type':'Bearer','access_token':'not-retained-by-app'})
            return httpx.Response(404,json={})
        self.transport=httpx.MockTransport(provider)

    async def asyncTearDown(self):self.tmp.cleanup()

    def module(self):
        try:return importlib.import_module('services.access.oidc')
        except ModuleNotFoundError:self.fail('Configured OIDC authorization-code flow is not implemented')

    def configured(self,linked=True):
        m=self.module()
        settings=m.OIDCSettings(issuer=self.issuer,client_id='livestock-local',
            redirect_uri='http://127.0.0.1:8000/api/oidc/callback',allow_local_test=True,transport=self.transport)
        if linked:m.link_identity(self.path,issuer=self.issuer,subject='subject-owner',user_id=self.owner['actor_id'])
        return create_app(self.path,oidc_settings=settings)

    async def start(self,client):
        response=await client.post('/v1/oidc/start',json={})
        self.assertEqual(response.status_code,200,response.text)
        result=response.json();q=parse_qs(urlsplit(result['authorization_url']).query)
        self.assertEqual(q['code_challenge_method'],['S256'])
        self.nonce=q['nonce'][0];self.challenge=q['code_challenge'][0]
        return {'state':q['state'][0],'code':'provider-one-use-code','browser_binding':result['browser_binding']}

    async def test_real_rsa_signature_pkce_and_explicit_subject_binding_issue_local_session(self):
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=self.configured()),base_url='http://access') as client:
            body=await self.start(client)
            response=await client.post('/v1/oidc/callback',json=body)
            self.assertEqual(response.status_code,200,response.text)
            self.assertTrue(self.seen_verifier)
            session=response.json();self.assertEqual(session['user']['id'],self.owner['actor_id'])
            check=await client.get('/v1/session',headers={'Authorization':'Bearer '+session['access_token']})
            self.assertEqual(check.status_code,200)
            replay=await client.post('/v1/oidc/callback',json=body)
            self.assertEqual(replay.status_code,409)

    async def test_wrong_nonce_issuer_or_audience_never_creates_a_session(self):
        app=self.configured()
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),base_url='http://access') as client:
            for change in [{'nonce':'wrong'},{'iss':'https://other.invalid'},{'aud':'another-client'},{'exp':int(time.time())-10}]:
                self.claim_changes=change;body=await self.start(client)
                response=await client.post('/v1/oidc/callback',json=body)
                self.assertEqual(response.status_code,401,(change,response.text))
            with app.state.db.connect() as con:self.assertEqual(con.execute('SELECT count(*) FROM sessions').fetchone()[0],0)

    async def test_unlinked_subject_and_wrong_browser_binding_are_denied(self):
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=self.configured(linked=False)),base_url='http://access') as client:
            body=await self.start(client)
            wrong={**body,'browser_binding':'wrong-browser-binding'}
            self.assertEqual((await client.post('/v1/oidc/callback',json=wrong)).status_code,401)
            self.assertEqual((await client.post('/v1/oidc/callback',json=body)).status_code,403)

    async def test_provider_outage_is_explicit_not_a_local_login(self):
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=self.configured()),base_url='http://access') as client:
            body=await self.start(client);self.fail_provider=True
            response=await client.post('/v1/oidc/callback',json=body)
            self.assertEqual(response.status_code,503)
            self.assertNotIn('access_token',response.json())

    async def test_configuration_rejects_non_https_and_cross_origin_redirect_tricks(self):
        m=self.module()
        for issuer in ['http://idp.example','file:///tmp/key','https://user:pass@idp.example','https://idp.example#fragment']:
            with self.assertRaises(ValueError):
                m.OIDCSettings(issuer=issuer,client_id='x',redirect_uri='https://app.example/api/oidc/callback')


if __name__=='__main__':unittest.main()
