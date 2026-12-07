"""Native PostgreSQL, restricted app role, actual HTTP, concurrency and rollback."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
import json
import os
from pathlib import Path
import shutil
import sqlite3
import tempfile
from threading import Barrier
import unittest
from uuid import uuid4

from fastapi.testclient import TestClient

from common.auth import Principal
from common.db import Database
from services.herd.app import create_app
from tests import test_herd as legacy


class CorePostgresV7Tests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from tools.local_lab_v6 import native_cluster
        from tools.pg_migrate import migrate
        binary = shutil.which("pg_ctl")
        bin_dir = os.environ.get("LIVESTOCK_PG_BIN") or (str(Path(binary).parent) if binary else None)
        if not bin_dir:
            raise unittest.SkipTest("Native PostgreSQL requires LIVESTOCK_PG_BIN or pg_ctl on PATH.")
        cls.temp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(cls.temp.cleanup)
        cluster = native_cluster(Path(bin_dir), Path(cls.temp.name))
        cls.lab = cluster.__enter__()
        cls.addClassCleanup(cluster.__exit__, None, None, None)
        cls.owner, cls.app_dsn, cls.role = cls.lab.provision("herd")
        migrate(cls.owner, cls.role, "herd")
        cls.db = Database(cls.app_dsn)
        cls.scope = Principal("actor-owner", "tenant-a", "farm-a", "owner")

    def setUp(self):
        self.access = legacy.SyntheticAccess()
        self.app = create_app(self.app_dsn, self.access, clock=lambda:"2026-12-07T12:00:00Z",
                              attachment_dir=Path(self.temp.name)/"files")
        self.client = TestClient(self.app, raise_server_exceptions=False)
        self.addCleanup(self.client.close)

    def req(self, path, body=None, *, status=None, key=None):
        headers = legacy.HerdEndpointTests.headers(key=key or str(uuid4()))
        url = "/v1/farms/farm-a/" + path
        response = self.client.get(url,headers=headers) if body is None else self.client.post(url,headers=headers,json=body)
        self.assertEqual(response.status_code,status or (200 if body is None else 201),response.text)
        return response.json()

    def session(self):
        return self.req("milk/sessions",dict(session_ref=str(uuid4()),level="tank",subject_id=str(uuid4()),species="goat",
                        activity="dairy",quantity="12.50",unit="L",interval_start="2026-12-01T06:00:00Z",
                        interval_end="2026-12-01T07:00:00Z",source="native measured log"))

    def disposition(self, **fields):
        return dict(dict(expected_version=1,disposition="excluded",quantity="8",unit="L",occurred_at="2026-12-02T08:00:00Z",
                         source="handling record",reference=str(uuid4()),reason="documented exclusion"),**fields)

    def concurrent(self, path, bodies):
        barrier = Barrier(len(bodies))
        def write(body):
            with TestClient(self.app,raise_server_exceptions=False) as client:
                barrier.wait(timeout=10)
                return client.post("/v1/farms/farm-a/"+path,json=body,headers=legacy.HerdEndpointTests.headers(key=str(uuid4())))
        with ThreadPoolExecutor(max_workers=len(bodies)) as pool:
            return list(pool.map(write,bodies))

    def test_pg_concurrent_dispositions_scope_and_restart_preserve_measured_quantity(self):
        session = self.session()
        path = f"milk/sessions/{session['id']}"
        outcomes = self.concurrent(path+"/dispositions",[self.disposition(),self.disposition()])
        self.assertEqual(sorted(row.status_code for row in outcomes),[201,409],[row.text for row in outcomes])
        view = self.req(path+"/reconciliation")
        self.assertEqual((view["accounted_quantity"],view["unaccounted_quantity"],view["version"]),("8","4.5",2))
        for principal in (self.scope,Principal("actor-owner","tenant-a","farm-b","owner"),
                          Principal("actor-owner","tenant-b","farm-a","owner"),None):
            with self.subTest(principal=principal),closing(self.db.connect(principal=principal)) as con:
                self.assertEqual(con.execute("SELECT count(*) FROM core_facts WHERE id=?",(session["id"],)).fetchone()[0],
                                 int(principal == self.scope))
        restarted = create_app(self.app_dsn,self.access,clock=lambda:"2026-12-07T12:00:00Z",
                                attachment_dir=Path(self.temp.name)/"files")
        with TestClient(restarted) as client:
            response = client.get("/v1/farms/farm-a/"+path+"/reconciliation",headers=legacy.HerdEndpointTests.headers())
            self.assertEqual(response.status_code,200)
            self.assertEqual(response.json(),view)

    def test_pg_correction_outbox_failure_rolls_back_all_effects_and_can_retry(self):
        import psycopg
        session = self.session()
        path = f"milk/sessions/{session['id']}"
        self.req(path+"/dispositions",self.disposition())
        correction = dict(expected_version=2,target_type="production",target_id=session["id"],quantity="10",unit="L",
                          corrected_at="2026-12-03T08:00:00Z",source="verified log",reference=str(uuid4()),reason="transcription")
        key = str(uuid4())
        with psycopg.connect(self.owner) as con:
            con.execute("CREATE TRIGGER test_fail_v7_outbox BEFORE INSERT ON domain_outbox FOR EACH ROW EXECUTE FUNCTION livestock_immutable()")
        try:
            self.req(path+"/corrections",correction,key=key,status=500)
            view = self.req(path+"/reconciliation")
            self.assertEqual((view["version"],view["produced_quantity"],view["corrections"]),(2,"12.5",[]))
            with closing(self.db.connect(principal=self.scope)) as con:
                self.assertEqual(con.execute("SELECT count(*) FROM core_operation_ids WHERE operation_id=?",(key,)).fetchone()[0],0)
                self.assertEqual(con.execute("SELECT count(*) FROM herd_idempotency WHERE key=?",(key,)).fetchone()[0],0)
                self.assertEqual(con.execute("SELECT count(*) FROM herd_audit WHERE request_json LIKE ?",('%'+correction["reference"]+'%',)).fetchone()[0],0)
        finally:
            with psycopg.connect(self.owner) as con:
                con.execute("DROP TRIGGER test_fail_v7_outbox ON domain_outbox")
        saved = self.req(path+"/corrections",correction,key=key)
        self.assertEqual(self.req(path+"/corrections",correction,key=key,status=200),saved)
        with closing(self.db.connect(principal=self.scope)) as con:
            events = [json.loads(row[0]) for row in con.execute("SELECT envelope_json FROM domain_outbox")]
        self.assertEqual(sum(event["operation_id"] == key for event in events),1)
        with self.assertRaises(sqlite3.DatabaseError),self.db.transaction(principal=self.scope) as con:
            con.execute("DELETE FROM core_facts WHERE id=?",(saved["id"],))

    def test_pg_concurrent_confirmed_birth_cannot_reuse_one_exam_reference(self):
        dam = self.req("animals",legacy.HerdEndpointTests.animal_body(None,species="sheep"))
        exam = self.req("reproduction",dict(animal_id=dam["id"],kind="pregnancy_exam",occurred_at="2026-12-01T08:00:00Z",
                        source="qualified log",description="actual recorded exam",reference=str(uuid4()),exam_result="positive",exam_method="source method"))
        birth = dict(dam_id=dam["id"],sire_id=None,occurred_at="2026-12-03T08:00:00Z",offspring_count=1,
                     offspring=[{"sex":"female"}],source="witness",reproduction_event_id=exam["id"])
        outcomes = self.concurrent("births",[birth,birth])
        self.assertEqual(sorted(row.status_code for row in outcomes),[201,409],[row.text for row in outcomes])
        summary = self.req(f"animals/{dam['id']}/reproduction-summary")
        self.assertEqual(len(summary["confirmed_births"]),1)
        self.assertEqual(summary["latest_exam"]["id"],exam["id"])
        with closing(self.db.connect(principal=self.scope)) as con:
            self.assertEqual(con.execute("SELECT count(*) FROM animals WHERE dam_id=?",(dam["id"],)).fetchone()[0],1)
