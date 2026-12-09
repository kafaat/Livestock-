"""Fresh native PostgreSQL only. Supply LIVESTOCK_PG_BIN or pg_ctl on PATH."""
from contextlib import closing
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import shutil
import sqlite3
import tempfile
import unittest

from common.auth import Principal
from common.db import Database
from services.herd.migration import schema_v2


class PostgresTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from unittest.mock import patch
        cls.enterClassContext(patch.dict(os.environ,{"LIVESTOCK_OUTBOX_SCOPES_FILE":"","LIVESTOCK_ECONOMICS_URL":""}))
        from tools.local_lab_v6 import native_cluster
        from tools.pg_migrate import migrate
        executable = shutil.which("pg_ctl")
        bin_dir = os.environ.get("LIVESTOCK_PG_BIN") or (str(Path(executable).parent) if executable else None)
        if not bin_dir:
            raise unittest.SkipTest("Native PostgreSQL integration requires LIVESTOCK_PG_BIN or pg_ctl on PATH.")
        cls.temp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(cls.temp.cleanup)
        cls.cluster = native_cluster(Path(bin_dir), Path(cls.temp.name))
        cls.lab = cls.cluster.__enter__()
        cls.addClassCleanup(cls.cluster.__exit__, None, None, None)
        cls.bin_dir = bin_dir
        cls.scope = Principal("actor", "tenant", "farm", "owner")
        cls.farm_b = Principal("actor", "tenant", "farm-b", "owner")
        cls.tenant_b = Principal("actor", "tenant-b", "farm", "owner")
        cls.owner, cls.app, cls.role = cls.lab.provision("herd")
        cls.receipt = migrate(cls.owner, cls.role, "herd")
        cls.db = Database(cls.app)

    def test_scoped_http_animal_and_database_rls(self):
        from fastapi.testclient import TestClient
        from services.herd.app import create_app
        scope = self.scope
        class Auth:
            async def authorize(self, *args):
                return scope
        with TestClient(create_app(self.app, Auth(), attachment_dir=Path(self.temp.name)/"files")) as client:
            response = client.get("/health/ready")
            self.assertEqual(response.status_code, 200, response.text)
            data = {"tag":"NATIVE-PG","species":"goat","sex":"female","breed":None,
                    "dam_id":None,"sire_id":None,"birth":{"mode":"unknown"}}
            headers = {"Authorization":"Bearer synthetic-postgres-session-token",
                       "Idempotency-Key":"native-pg-operation-001"}
            response = client.post("/v1/farms/farm/animals", headers=headers, json=data)
            self.assertEqual(response.status_code, 201, response.text)
            replay = client.post("/v1/farms/farm/animals", headers=headers, json=data)
            self.assertEqual(replay.json(), response.json())
            animal_id = response.json()["id"]
            self.assertEqual(client.get("/v1/farms/farm/animals/"+animal_id,headers=headers).json()["tag"],"NATIVE-PG")
        for principal in (scope,self.farm_b,self.tenant_b,None):
            with self.subTest(principal=principal), closing(self.db.connect(principal=principal)) as con:
                count = con.execute("SELECT COUNT(*) AS n FROM animals WHERE id=?", (animal_id,)).fetchone()["n"]
                self.assertEqual(count, int(principal == scope))
        with self.assertRaises(sqlite3.DatabaseError), self.db.transaction(principal=self.farm_b) as con:
            con.execute("INSERT INTO core_groups(id,tenant_id,farm_id,name,species) VALUES(?,?,?,?,?)",
                        ("foreign-row",scope.tenant_id,scope.farm_id,"foreign","goat"))

    def test_repeated_migration_and_catalog_policy_drift(self):
        import psycopg
        from tools.pg_migrate import migrate
        before = migrate(self.owner, self.role, "herd")
        again = migrate(self.owner, self.role, "herd")
        self.assertEqual(before["catalog_hash"], again["catalog_hash"])
        self.assertEqual(again["outcome"], "already_applied")
        with psycopg.connect(self.owner) as con:
            con.execute("ALTER TABLE animals DISABLE ROW LEVEL SECURITY")
        try:
            with self.assertRaises(sqlite3.DatabaseError):
                self.db.require_schema(schema_v2())
            with self.assertRaises((ValueError, sqlite3.DatabaseError)):
                migrate(self.owner, self.role, "herd")
        finally:
            with psycopg.connect(self.owner) as con:
                con.execute("ALTER TABLE animals ENABLE ROW LEVEL SECURITY")
        self.db.require_schema(schema_v2())

    def test_role_restrictions_and_scope_rollback(self):
        import psycopg
        with psycopg.connect(self.app) as con:
            self.assertEqual(con.execute("SELECT rolbypassrls,rolsuper,rolcreaterole,rolcreatedb FROM pg_roles WHERE rolname=current_user").fetchone(),(False,False,False,False))
            self.assertNotEqual(con.execute("SELECT pg_get_userbyid(relowner) FROM pg_class WHERE oid='animals'::regclass").fetchone()[0],self.role)
            with self.assertRaises(psycopg.errors.InsufficientPrivilege):
                con.execute("CREATE TABLE public.extra(a integer)")
        with self.assertRaisesRegex(RuntimeError, "rollback"), self.db.transaction(principal=self.scope) as con:
            con.execute("INSERT INTO core_groups VALUES(?,?,?,?,?)", ("rolled", "tenant", "farm", "r", "goat"))
            raise RuntimeError("rollback")
        with closing(self.db.connect(principal=self.scope)) as con:
            self.assertEqual(con.execute("SELECT count(*) FROM core_groups WHERE id=?",("rolled",)).fetchone()[0],0)

    def test_pg_dump_restore_to_empty_database_preserves_real_rows(self):
        from tools.backup_restore import backup_postgres, restore_postgres
        from common.postgres import verify_schema
        with self.db.transaction(principal=self.scope) as con:
            con.execute("INSERT INTO core_groups VALUES(?,?,?,?,?)", ("backup", "tenant", "farm", "b", "goat"))
        from uuid import uuid4
        import hashlib
        ident=str(uuid4())
        media_dir=Path(self.temp.name)/"pg-media"
        media_dir.mkdir(mode=0o700)
        content=b"original field observation"
        (media_dir/ident).write_bytes(content)
        meta=json.dumps(dict(id=ident,sha256=hashlib.sha256(content).hexdigest(),size_bytes=len(content)))
        with self.db.transaction(principal=self.scope) as con:
            con.execute("INSERT INTO core_facts VALUES(?,?,?,?,?,?,?,?)",(ident,"tenant","farm","attachments",
                       "animal","2026-01-01","2026-01-01",meta))
        target_admin, target_app = self.lab.clone_target("herd")
        snapshot = Path(self.temp.name)/"dump"
        with self.assertRaises(ValueError):
            backup_postgres(self.lab.admin_dsn("herd"), snapshot, self.bin_dir)
        backup_postgres(self.lab.admin_dsn("herd"), snapshot, self.bin_dir,attachments=media_dir)
        destination=Path(self.temp.name)/"restored-media"
        restore_postgres(target_admin, snapshot, self.bin_dir,attachments=destination)
        self.assertEqual((destination/ident).read_bytes(),content)
        with closing(Database(target_app).connect(principal=self.scope)) as con:
            self.assertEqual(con.execute("SELECT name FROM core_groups WHERE id=?",("backup",)).fetchone()[0],"b")
        verify_schema(target_app, schema_v2())
        with self.assertRaises(ValueError):
            restore_postgres(target_admin, snapshot, self.bin_dir)

    def test_supply_and_economics_http_facts_persist_at_restricted_role(self):
        from fastapi.testclient import TestClient
        from tools.pg_migrate import migrate
        from services.operations.app import create_app as supply
        from services.economics.app import create_app as economics
        scope=self.scope
        class Auth:
            async def authorize(self,*args):
                return scope
        for service,table,path,body in (
            ("operations","feed_lots","feed-lots",{"name":"Native feed","quantity":"5000","unit":"kg",
             "total_cost":"123.45","currency":"USD","received_at":"2026-04-04T00:00:00Z"}),
            ("economics","financial_history","financial-records",{"kind":"sale",
             "ledger_owner":"local_operational","reference":"native-sale","currency":"USD",
             "amount":"987.65","occurred_at":"2026-04-04T00:00:00Z"})):
            with self.subTest(service=service):
                owner,app,role=self.lab.provision(service)
                migrate(owner,role,service)
                clock=lambda: datetime(2026,12,7,10,tzinfo=timezone.utc)
                instance=supply(app,Auth(),None,clock=clock) if service=="operations" else economics(app,Auth(),clock=clock)
                with TestClient(instance) as client:
                    self.assertEqual(client.get("/health/ready").status_code,200)
                    headers={"Authorization":"Bearer synthetic-postgres-session-token","Idempotency-Key":"native-pg-mutation-0001"}
                    endpoint="/v1/farms/farm/"+path
                    response=client.post(endpoint,json=body,headers=headers)
                    self.assertIn(response.status_code,(200,201),response.text)
                    self.assertEqual(client.post(endpoint,json=body,headers=headers).json(),response.json())
                database=Database(app)
                for principal in (scope,self.tenant_b,self.farm_b,None):
                    with closing(database.connect(principal=principal)) as con:
                        self.assertEqual(con.execute("SELECT COUNT(*) FROM "+table).fetchone()[0],int(principal==scope))

    def test_access_pg_runtime_prelogin_and_privileges(self):
        import psycopg
        from fastapi.testclient import TestClient
        from services.access.app import create_app, password_hash
        from tools.pg_migrate import migrate
        import secrets
        owner,app,role=self.lab.provision("access")
        migrate(owner,role,"access")
        password=secrets.token_urlsafe(32)
        with psycopg.connect(owner) as con:
            con.execute("INSERT INTO tenants VALUES('t','Tenant')")
            con.execute("INSERT INTO farms VALUES('f','t','Farm')")
            con.execute("INSERT INTO users VALUES('u','t','pg-owner','Owner',%s,0)",(password_hash(password),))
            con.execute("INSERT INTO memberships VALUES('t','f','u','owner',1)")
        with TestClient(create_app(app)) as client:
            self.assertEqual(client.get("/health/ready").status_code,200)
            for _ in range(2):
                bad=client.post("/v1/login",json={"username":"pg-owner","password":"incorrect"})
                self.assertEqual(bad.status_code,401,bad.text)
            good=client.post("/v1/login",json={"username":"pg-owner","password":password})
            self.assertEqual(good.status_code,200,good.text)
            headers={"Authorization":"Bearer "+good.json()["access_token"]}
            decision=client.post("/v1/authorize",headers=headers,json={"farm_id":"f","permission":"herd.write"})
            self.assertEqual(decision.json()["user_id"] if "user_id" in decision.json() else decision.json()["actor_id"],"u")
            self.assertEqual(client.post("/v1/logout",headers=headers).status_code,204)
            self.assertEqual(client.get("/v1/session",headers=headers).status_code,401)
        with psycopg.connect(app) as con:
            with self.assertRaises(psycopg.errors.InsufficientPrivilege):
                con.execute("UPDATE memberships SET role='viewer'")

    def test_tracking_assignment_late_telemetry_at_native_db_role(self):
        from fastapi.testclient import TestClient
        from uuid import uuid4
        from services.tracking.app import create_app
        from tools.pg_migrate import migrate
        scope=self.scope
        class Auth:
            async def authorize(self,*args):
                return scope
        class Herd:
            async def get_animal(self,token,farm,animal):
                return dict(id=animal,farm_id=farm,species="goat")
        owner,app,role=self.lab.provision("tracking")
        migrate(owner,role,"tracking")
        with TestClient(create_app(app,Auth(),Herd(),clock=lambda:datetime(2026,12,7,10,tzinfo=timezone.utc))) as client:
            def post(path,body):
                r=client.post("/v1/farms/farm/"+path,json=body,headers={
                    "Authorization":"Bearer synthetic-postgres-session-token","Idempotency-Key":str(uuid4())})
                self.assertEqual(r.status_code,201,r.text)
                return r.json()
            d=post("devices",dict(name="D",external_id="one",provider="manual",qualified_species=["goat"],
                                  source_reference="test"))
            animals=[str(uuid4()),str(uuid4())]
            for i,day in enumerate(("01","05")):
                post("device-assignments",dict(device_id=d["id"],animal_id=animals[i],
                    effective_from="2026-12-"+day+"T00:00:00Z",expected_version=i+1,reason="record"))
            def point(key,day):
                return dict(provider_event_id=key,device_id=d["id"],observed_at="2026-12-"+day+"T00:00:00Z",
                    kind="position",latitude="15.3",longitude="44.7",accuracy_m=None)
            records=post("telemetry:batch",dict(events=[point("latest","06"),point("delayed","02")]))
            self.assertEqual([r["animal_id"] for r in records["items"]],list(reversed(animals)))
        for p in (scope,self.farm_b,self.tenant_b,None):
            with closing(Database(app).connect(principal=p)) as c:
                self.assertEqual(c.execute("SELECT COUNT(*) FROM tracking_measurements").fetchone()[0],2 if p==scope else 0)

    def test_owned_pg_identity_cli_bootstrap_provision_and_link(self):
        import subprocess
        import secrets
        import sys
        import psycopg
        from tools.pg_migrate import migrate
        # A distinct database owner and application role exercise the same Access bundle.
        owner, app, role = self.lab.provision("authcli")
        migrate(owner,role,"access")
        root=Path(self.temp.name)
        password,dsn=root/"owner.password",root/"owner.dsn"
        password.write_text(secrets.token_urlsafe(34)); password.chmod(0o600)
        dsn.write_text(owner); dsn.chmod(0o600)
        def run(*args, expected=0):
            proc=subprocess.run([sys.executable,"-B","-m","cli",*args,"--owner-dsn-file",str(dsn)],capture_output=True,text=True)
            self.assertEqual(proc.returncode,expected,proc.stderr)
            return json.loads(proc.stdout) if expected==0 else None
        args=("bootstrap","--username","owner","--password-file",str(password),
              "--tenant-name","Native tenant","--farm-name","Native farm")
        owner_row=run(*args)
        run(*args,expected=1)
        viewer=run("provision","--username","vet","--role","veterinarian","--password-file",str(password),
                   "--farm-id",owner_row["farm_id"],"--tenant-id",owner_row["tenant_id"],"--display-name","Vet")
        self.assertTrue(run("oidc-link","--issuer","https://id.example.test","--subject","vet-oidc",
                            "--user-id",viewer["actor_id"])["linked"])
        with psycopg.connect(app) as con:
            self.assertEqual(con.execute("SELECT count(*) FROM users").fetchone()[0],2)
            self.assertEqual(con.execute("SELECT role FROM role_profiles").fetchone()[0],"veterinarian")

    def test_concurrent_scoped_outbox_sequences_remain_atomic(self):
        from concurrent.futures import ThreadPoolExecutor
        from common.outbox import append_event
        scope=Principal("actor","batch-tenant","batch-farm","owner")
        def write(index):
            with self.db.transaction(principal=scope) as con:
                event=append_event(con,scope,producer="livestock-core",event_type="fixture.received",
                    resource_id=str(index),aggregate_version=1,operation_id="scope-"+str(index),
                    payload={"i":index},occurred_at="2026-01-01",recorded_at="2026-01-01")
                return event["source_sequence"]
        with ThreadPoolExecutor(max_workers=6) as pool:
            self.assertEqual(sorted(pool.map(write,range(12))),list(range(1,13)))
        with closing(self.db.connect(principal=scope)) as con:
            self.assertEqual(con.execute("SELECT COUNT(*) FROM domain_delivery").fetchone()[0],12)

    def test_optional_adapter_restricted_scope_and_health(self):
        from fastapi.testclient import TestClient
        from runtime import RuntimeSettings,create_application
        from tools.pg_migrate import migrate
        owner,app,role=self.lab.provision("adapter")
        migrate(owner,role,"adapter")
        dsn=Path(self.temp.name)/"adapter.dsn"
        dsn.write_text(app);dsn.chmod(0o600)
        config=RuntimeSettings.from_env({"SERVICE":"sahool-adapter","DATA_DSN_FILE":str(dsn),
                                        "ACCESS_URL":"http://127.0.0.1:8001"})
        with TestClient(create_application(config)) as c:
            r=c.get("/health/ready")
            self.assertEqual(r.status_code,200,r.text)
            self.assertEqual(r.json()["service"],"sahool-adapter")
            self.assertFalse(r.json()["configured"])
        database=Database(app)
        with database.transaction(principal=self.scope) as con:
            con.execute("INSERT INTO adapter_snapshots VALUES(?,?,?,?,?,?)",
                        ("local","tenant","farm","maphash","2026-01-01","{}"))
        with closing(database.connect(principal=self.farm_b)) as con:
            self.assertEqual(con.execute("SELECT COUNT(*) FROM adapter_snapshots").fetchone()[0],0)

    def test_native_cli_six_services_use_separate_postgres_databases(self):
        import secrets
        import socket
        import subprocess
        import sys
        import time
        import httpx
        from contextlib import ExitStack
        from tools.pg_migrate import migrate
        from runtime import DEFAULT_PORTS
        directory=Path(self.temp.name)/"native-stack"
        directory.mkdir(mode=0o700)
        files=directory/"dsns";files.mkdir(mode=0o700)
        roles={}
        with ExitStack() as held:
            ports={}
            for name in DEFAULT_PORTS:
                sock=held.enter_context(socket.socket())
                sock.bind(("127.0.0.1",0)); ports[name]=sock.getsockname()[1]
                if name=="web":
                    continue
                owner,app,role=self.lab.provision("stack_"+name)
                roles[name]=role
                migrate(owner,role,name)
                dsn=files/(name+".dsn");dsn.write_text(app);dsn.chmod(0o600)
                if name=="access":
                    maintenance=directory/"admin.dsn";maintenance.write_text(owner);maintenance.chmod(0o600)
        password=secrets.token_urlsafe(34)
        secret=directory/"password";secret.write_text(password);secret.chmod(0o600)
        admin=subprocess.run([sys.executable,"-B","-m","cli","bootstrap","--owner-dsn-file",str(maintenance),
                              "--username","native-owner","--password-file",str(secret),"--farm-name","Farm",
                              "--outbox-scopes-file",str(directory/"state/relay-scopes/scopes.json"),
                              "--tenant-name","Tenant"],capture_output=True,text=True,check=True)
        owner_row=json.loads(admin.stdout)
        farm=owner_row["farm_id"]
        collaborator=subprocess.run([sys.executable,"-B","-m","cli","provision","--owner-dsn-file",str(maintenance),
                     "--username","native-collaborator","--password-file",str(secret),"--role","collaborator",
                     "--display-name","Farm collaborator","--tenant-id",owner_row["tenant_id"],"--farm-id",farm,
                     "--outbox-scopes-file",str(directory/"state/relay-scopes/scopes.json")],
                     capture_output=True,text=True,check=True)
        collaborator_id=json.loads(collaborator.stdout)["actor_id"]
        args=[sys.executable,"-B","-m","cli","serve","--state-dir",str(directory/"state"),
              "--log-dir",str(directory/"logs"),"--dsn-dir",str(files),"--ready-timeout","40"]
        for name,port in ports.items():args.extend(["--"+name+"-port",str(port)])
        run=subprocess.Popen(args,stdout=subprocess.PIPE,stderr=subprocess.PIPE,text=True)
        try:
            until=time.monotonic()+45
            record={}
            while time.monotonic()<until and run.poll() is None:
                found=list((directory/"logs").glob("*/process-state.json"))
                if found:
                    try:record=json.loads(found[0].read_text())
                    except ValueError:pass
                if record.get("event")=="ready":break
                time.sleep(.1)
            if record.get("event") != "ready":
                messages={}
                for path in (directory/"logs").glob("*/*.log"):
                    lines=[line.strip() for line in path.read_text().splitlines() if
                           ("Error:" in line or "error:" in line) and "://" not in line]
                    messages[path.stem]=lines[-3:]
                self.fail("Native services failed readiness: "+str(messages))

            self.assertEqual(record["backend"],"postgres")
            with httpx.Client(trust_env=False,timeout=10) as c:
                self.assertEqual(c.get(f"http://127.0.0.1:{ports['web']}/health/ready").status_code,200)
                login=c.post(f"http://127.0.0.1:{ports['access']}/v1/login",json={"username":"native-owner","password":password})
                self.assertEqual(login.status_code,200,login.text)
                token=login.json()["access_token"]
                r=c.post(f"http://127.0.0.1:{ports['herd']}/v1/farms/{farm}/animals",
                         headers={"Authorization":"Bearer "+token,"Idempotency-Key":"native-pg-stack-0001"},
                         json={"tag":"NATIVE-STACK","species":"sheep","sex":"female","breed":None,
                               "dam_id":None,"sire_id":None,"birth":{"mode":"unknown"}})
                self.assertEqual(r.status_code,201,r.text)
                animal_id=r.json()["id"]
                def endpoint(service,path):
                    return f"http://127.0.0.1:{ports[service]}/v1/farms/{farm}/{path}"
                def command(service,path,body):
                    response=c.post(endpoint(service,path),headers={"Authorization":"Bearer "+token,
                                    "Idempotency-Key":secrets.token_hex(18)},json=body)
                    self.assertIn(response.status_code,(200,201),response.text)
                    return response.json()
                stamp="2026-01-03T08:00:00Z"
                lot=command("operations","material-lots",{"kind":"medication","product":"field product reference",
                            "batch_ref":"B-04","supplier_ref":"delivery","source":"signed receipt",
                            "received_at":"2026-01-01T00:00:00Z","quantity":"10","unit":"mL","location":"A",
                            "total_cost":"1.01","currency":"SAR"})["id"]
                record_id=command("herd","health/records",{"animal_id":animal_id,"kind":"vaccination","occurred_at":stamp,
                                  "source":"field record","description":"field record","product":"field product reference",
                                  "product_lot_ref":lot,"quantity":"3","unit":"mL"})["id"]
                pending=command("operations","material-reconciliations",{"lot_id":lot,"administration_id":record_id,
                                  "from_location":"A","reason":"signed clinical record"})
                material=command("operations","material-reconciliations/"+pending["id"]+"/resolve",{"expected_version":1})
                self.assertEqual((pending["status"],material["cost"],material["administration_id"]),("pending","0.30",record_id))
                joined=c.post(f"http://127.0.0.1:{ports['access']}/v1/login",json={"username":"native-collaborator","password":password})
                self.assertEqual(joined.status_code,200)
                guest={"Authorization":"Bearer "+joined.json()["access_token"]}
                shared=endpoint("herd","shared/animals")
                self.assertEqual(c.get(shared,headers=guest).json()["items"],[])
                self.assertEqual(c.get(endpoint("herd","health/records"),headers=guest).status_code,403)
                # The overlap covers this test run independently of wall-clock year.
                from datetime import timedelta
                current=datetime.now(timezone.utc)
                grant=command("herd","sharing/grants",{"grantee_id":collaborator_id,"resource_type":"animal",
                              "resource_id":animal_id,"can_execute":False,"valid_from":(current-timedelta(hours=1)).isoformat(),
                              "valid_until":(current+timedelta(days=1)).isoformat(),"source":"field agreement"})
                self.assertEqual([x["id"] for x in c.get(shared,headers=guest).json()["items"]],[animal_id])
                command("herd","sharing/grants/"+grant["id"]+"/revoke",{"expected_version":1,"reason":"completed"})
                self.assertEqual(c.get(shared,headers=guest).json()["items"],[])
                deadline=time.monotonic()+18
                delivered=None
                while time.monotonic()<deadline:
                    outbox=c.get(f"http://127.0.0.1:{ports['herd']}/v1/farms/{farm}/outbox",
                                 headers={"Authorization":"Bearer "+token})
                    self.assertEqual(outbox.status_code,200,outbox.text)
                    delivered=next((x for x in outbox.json()["items"] if x.get("acknowledged_at")),None)
                    if delivered:break
                    time.sleep(.15)
                self.assertIsNotNone(delivered,outbox.json())
                owner_row=json.loads(admin.stdout)
                principal=Principal(owner_row["actor_id"],owner_row["tenant_id"],farm,"owner")
                with closing(Database((files/"economics.dsn").read_text()).connect(principal=principal)) as con:
                    receipt=con.execute("SELECT receipt FROM economic_receipts WHERE event_id=?",
                                        (delivered["envelope"]["event_id"],)).fetchone()
                    self.assertEqual(receipt["receipt"],delivered["receipt"])
                deadline=time.monotonic()+15
                while time.monotonic()<deadline:
                    finance=c.get(endpoint("economics","reports/summary"),headers={"Authorization":"Bearer "+token})
                    self.assertEqual(finance.status_code,200,finance.text)
                    ledger=next((x for x in finance.json()["by_currency"] if x["currency"]=="SAR"),None)
                    if ledger and ledger["material_expense"]=="0.30":break
                    time.sleep(.15)
                self.assertIsNotNone(ledger)
                self.assertEqual((ledger["material_acquisition"],ledger["material_expense"]),("1.01","0.30"))

            self.assertFalse(any((directory/"state").glob("*.sqlite3")))
            self.assertEqual(len(set(roles.values())),5)
        finally:
            if run.poll() is None:run.terminate()
            run.communicate(timeout=18)
