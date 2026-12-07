from contextlib import closing
from datetime import datetime, timedelta, timezone
from pathlib import Path
import tempfile
import unittest

import httpx

from services.access.app import create_app,provision


class AccessTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.path=Path(self.tmp.name)/'access.sqlite3'
        self.now=datetime(2026,12,7,12,tzinfo=timezone.utc)
        self.owner=provision(self.path,username='owner',password='synthetic-only-password',display_name='مالك')
        self.viewer=provision(self.path,username='viewer',password='synthetic-only-password',display_name='قارئ',
                              tenant_id=self.owner['tenant_id'],farm_id=self.owner['farm_id'],role='viewer')
        self.other=provision(self.path,username='other',password='synthetic-only-password',display_name='آخر')
        self.app=create_app(self.path,clock=lambda:self.now,session_seconds=60)
        self.client=httpx.AsyncClient(transport=httpx.ASGITransport(app=self.app),base_url='http://access.test')

    async def asyncTearDown(self):
        await self.client.aclose();self.tmp.cleanup()

    async def login(self,username='owner'):
        r=await self.client.post('/v1/login',json={'username':username,'password':'synthetic-only-password'})
        self.assertEqual(r.status_code,200,r.text)
        return r.json()

    async def test_login_session_and_hash_at_rest(self):
        data=await self.login();token=data['access_token'];headers={'Authorization':'Bearer '+token}
        session=await self.client.get('/v1/session',headers=headers)
        self.assertEqual(session.json()['farms'][0]['id'],self.owner['farm_id'])
        self.assertNotIn('access_token',session.json())
        with closing(self.app.state.db.connect()) as con:
            row=con.execute('SELECT * FROM sessions').fetchone()
            self.assertNotEqual(row['token_hash'],token)
            self.assertNotIn('synthetic-only-password',con.execute('SELECT password_hash FROM users').fetchone()[0])

    async def test_current_permissions_and_cross_tenant_denial(self):
        data=await self.login('viewer');headers={'Authorization':'Bearer '+data['access_token']}
        read=await self.client.post('/v1/authorize',headers=headers,json={'farm_id':self.owner['farm_id'],'permission':'herd.read'})
        write=await self.client.post('/v1/authorize',headers=headers,json={'farm_id':self.owner['farm_id'],'permission':'herd.write'})
        other=await self.client.post('/v1/authorize',headers=headers,json={'farm_id':self.other['farm_id'],'permission':'herd.read'})
        self.assertEqual([read.status_code,write.status_code,other.status_code],[200,403,403])

    async def test_expiry_and_logout_revoke_actual_session(self):
        data=await self.login();headers={'Authorization':'Bearer '+data['access_token']}
        self.assertEqual((await self.client.post('/v1/logout',headers=headers)).status_code,204)
        self.assertEqual((await self.client.get('/v1/session',headers=headers)).status_code,401)
        data=await self.login();headers={'Authorization':'Bearer '+data['access_token']}
        self.now+=timedelta(seconds=61)
        self.assertEqual((await self.client.get('/v1/session',headers=headers)).status_code,401)

    async def test_membership_revocation_is_immediate(self):
        data=await self.login();headers={'Authorization':'Bearer '+data['access_token']}
        with self.app.state.db.transaction() as con:
            con.execute('UPDATE memberships SET active=0 WHERE user_id=?',(self.owner['actor_id'],))
        response=await self.client.post('/v1/authorize',headers=headers,json={'farm_id':self.owner['farm_id'],'permission':'herd.read'})
        self.assertEqual(response.status_code,403)

    async def test_unknown_password_rate_limit_and_time_window(self):
        payload={'username':'missing','password':'wrong-password'}
        responses=[await self.client.post('/v1/login',json=payload) for _ in range(6)]
        self.assertEqual([r.status_code for r in responses],[401,401,401,401,401,429])
        self.now+=timedelta(seconds=301)
        self.assertEqual((await self.client.post('/v1/login',json=payload)).status_code,401)

    async def test_cannot_spoof_actor_or_tenant(self):
        data=await self.login();headers={'Authorization':'Bearer '+data['access_token']}
        response=await self.client.post('/v1/authorize',headers=headers,json={'farm_id':self.owner['farm_id'],'permission':'herd.read','tenant_id':self.other['tenant_id']})
        self.assertEqual(response.status_code,422)

    async def test_sessions_persist_without_reprovisioning(self):
        data=await self.login();new=create_app(self.path,clock=lambda:self.now)
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=new),base_url='http://access.test') as client:
            response=await client.get('/v1/session',headers={'Authorization':'Bearer '+data['access_token']})
        self.assertEqual(response.status_code,200)
        self.assertEqual(response.json()['user']['id'],self.owner['actor_id'])

    async def test_disabled_user_cannot_reuse_session(self):
        data=await self.login();headers={'Authorization':'Bearer '+data['access_token']}
        with self.app.state.db.transaction() as con:
            con.execute('UPDATE users SET disabled=1 WHERE id=?',(self.owner['actor_id'],))
        self.assertEqual((await self.client.get('/v1/session',headers=headers)).status_code,401)

    def test_cross_tenant_membership_rejected_by_real_fk(self):
        import sqlite3
        with self.assertRaises(sqlite3.IntegrityError):
            with self.app.state.db.transaction() as con:
                con.execute('INSERT INTO memberships(tenant_id,farm_id,user_id,role) VALUES(?,?,?,?)',
                             (self.other['tenant_id'],self.other['farm_id'],self.owner['actor_id'],'owner'))
