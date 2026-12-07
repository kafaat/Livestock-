import json
from pathlib import Path
import tempfile
import unittest

import httpx
from fastapi import FastAPI, Request
from pydantic import BaseModel, ConfigDict

from common.api import DomainError, install_errors, require_key, bearer_token
from common.db import Database, canonical_json, fingerprint
from common.auth import AccessClient, Principal


class DatabaseTests(unittest.TestCase):
    def test_commit_and_fresh_connection(self):
        with tempfile.TemporaryDirectory() as d:
            db = Database(Path(d) / 'data.sqlite3')
            db.initialize('CREATE TABLE facts(id INTEGER PRIMARY KEY, value TEXT NOT NULL);')
            with db.transaction() as con:
                con.execute('INSERT INTO facts(value) VALUES (?)', ('saved',))
            with db.connect() as con:
                self.assertEqual(con.execute('SELECT value FROM facts').fetchone()['value'], 'saved')

    def test_rollback_removes_partial_effect(self):
        with tempfile.TemporaryDirectory() as d:
            db = Database(Path(d) / 'data.sqlite3')
            db.initialize('CREATE TABLE facts(id INTEGER PRIMARY KEY, value TEXT NOT NULL);')
            with self.assertRaises(RuntimeError):
                with db.transaction() as con:
                    con.execute('INSERT INTO facts(value) VALUES (?)', ('partial',))
                    raise RuntimeError('synthetic fault')
            with db.connect() as con:
                self.assertEqual(con.execute('SELECT COUNT(*) FROM facts').fetchone()[0], 0)

    def test_hash_is_order_independent_but_content_sensitive(self):
        self.assertEqual(fingerprint({'b': 2, 'a': 1}), fingerprint({'a': 1, 'b': 2}))
        self.assertNotEqual(fingerprint({'a': '1.0'}), fingerprint({'a': '1.00'}))
        self.assertEqual(json.loads(canonical_json({'name':'ماعز'})), {'name':'ماعز'})


class ApiTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.app = FastAPI()
        install_errors(self.app)
        @self.app.get('/key')
        def key(request: Request):
            return {'key': require_key(request), 'token': bearer_token(request)}
        class Input(BaseModel):
            model_config = ConfigDict(extra='forbid')
            count: int
        @self.app.post('/input')
        def check(data: Input):
            return data
        self.client = httpx.AsyncClient(transport=httpx.ASGITransport(app=self.app),base_url='http://unit.test')

    async def asyncTearDown(self):
        await self.client.aclose()

    async def test_missing_key_and_missing_auth_rejected(self):
        response=await self.client.get('/key')
        self.assertEqual(response.status_code,400)
        self.assertEqual(response.json()['error']['code'],'IDEMPOTENCY_KEY_REQUIRED')
        response=await self.client.get('/key',headers={'Idempotency-Key':'test-key-0001'})
        self.assertEqual(response.status_code,401)

    async def test_valid_authority_and_key(self):
        token='synthetic-token-000000000001'
        response=await self.client.get('/key',headers={'Idempotency-Key':'test-key-0001','Authorization':'Bearer '+token})
        self.assertEqual(response.json(),{'key':'test-key-0001','token':token})

    async def test_validation_never_echoes_sensitive_input(self):
        response=await self.client.post('/input',json={'count':'invalid','password':'must-not-leak'})
        self.assertEqual(response.status_code,422)
        self.assertNotIn('must-not-leak',response.text)
        self.assertEqual(response.json()['error']['code'],'VALIDATION_ERROR')

    async def test_authorize_transport_uses_real_contract(self):
        authority=FastAPI()
        @authority.post('/v1/authorize')
        def authorize(request: Request, payload: dict):
            if request.headers.get('authorization')!='Bearer synthetic-token-000000000001':
                raise DomainError(401,'UNAUTHENTICATED','Login required')
            return {'actor_id':'a','tenant_id':'t','farm_id':payload['farm_id'],'role':'viewer'}
        install_errors(authority)
        access=AccessClient('http://access.test',transport=httpx.ASGITransport(app=authority))
        principal=await access.authorize('synthetic-token-000000000001','farm-a','herd.read')
        self.assertEqual(principal,Principal('a','t','farm-a','viewer'))
        with self.assertRaises(DomainError) as error:
            await access.authorize('invalid-token','farm-a','herd.read')
        self.assertEqual(error.exception.status,401)

    async def test_upstream_wrong_scope_fails_closed(self):
        authority=FastAPI()
        @authority.post('/v1/authorize')
        def authorize():
            return {'actor_id':'a','tenant_id':'t','farm_id':'different','role':'owner'}
        access=AccessClient('http://access.test',transport=httpx.ASGITransport(app=authority))
        with self.assertRaises(DomainError) as error:
            await access.authorize('synthetic-token-000000000001','farm-a','herd.read')
        self.assertEqual(error.exception.status,503)
