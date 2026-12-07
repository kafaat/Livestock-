"""Readiness must detect schema drift, not only a live SQLite connection."""
from pathlib import Path
import sqlite3
import tempfile
import unittest

import httpx

from common.auth import AccessClient
from common.clients import HerdClient
from services.access.app import create_app as access_app
from services.herd.app import create_app as herd_app
from services.operations.app import create_app as operations_app


class ReadinessTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.root=Path(self.tmp.name)
        access=AccessClient('http://unused.invalid');herd=HerdClient('http://unused.invalid')
        self.paths={name:self.root/(name+'.sqlite3') for name in ['access','herd','operations']}
        self.apps={'access':access_app(self.paths['access']),
                   'herd':herd_app(self.paths['herd'],access),
                   'operations':operations_app(self.paths['operations'],access,herd)}

    def tearDown(self):self.tmp.cleanup()

    def mutate(self,name,sql):
        con=sqlite3.connect(self.paths[name])
        try:con.executescript(sql)
        finally:con.close()

    async def status(self,name,path='/health/ready'):
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=self.apps[name],raise_app_exceptions=False),base_url='http://unit.test') as client:
            return await client.get(path)

    async def test_pristine_schema_is_ready_for_all_services(self):
        for name in self.apps:
            with self.subTest(service=name):
                self.assertEqual((await self.status(name)).status_code,200)

    async def test_access_missing_login_table_is_not_ready(self):
        self.mutate('access','DROP TABLE login_attempts;')
        self.assertEqual((await self.status('access')).status_code,503)
        self.assertEqual((await self.status('access','/health/live')).status_code,200)

    async def test_operations_renamed_required_column_is_not_ready(self):
        self.mutate('operations','ALTER TABLE feed_lots RENAME COLUMN name TO unrelated;')
        self.assertEqual((await self.status('operations')).status_code,503)

    async def test_replaced_herd_guard_is_not_ready(self):
        self.mutate('herd','DROP TRIGGER weights_no_update; CREATE TRIGGER weights_no_update BEFORE UPDATE ON weights BEGIN SELECT 1; END;')
        self.assertEqual((await self.status('herd')).status_code,503)

    async def test_access_empty_version_table_is_not_ready(self):
        self.mutate('access','DELETE FROM access_schema;')
        self.assertEqual((await self.status('access')).status_code,503)

    async def test_second_service_schema_in_database_is_refused(self):
        self.mutate('access','CREATE TABLE foreign_domain_rows(id TEXT);')
        self.assertEqual((await self.status('access')).status_code,503)
