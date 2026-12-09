from contextlib import closing
from pathlib import Path
import tempfile
import unittest

from common.auth import Principal
from common.db import Database
from runtime import RuntimeSettings


class RuntimeV6Tests(unittest.TestCase):
    def test_scoped_transaction_and_read_share_owned_sqlite_file(self):
        principal = Principal("actor", "tenant", "farm", "owner")
        with tempfile.TemporaryDirectory() as work:
            database = Database(Path(work) / "scope.sqlite3")
            database.initialize("CREATE TABLE sample(id TEXT PRIMARY KEY)")
            with database.transaction(principal=principal) as con:
                con.execute("INSERT INTO sample VALUES (?)", ("one",))
            with closing(database.connect(principal=principal)) as con:
                self.assertEqual(con.execute("SELECT id FROM sample").fetchone()[0], "one")

    def test_business_aliases_resolve_to_one_existing_service(self):
        for name, internal, port in [
            ("livestock-core", "herd", 8002), ("supply-service", "operations", 8003),
            ("economics-service", "economics", 8004), ("tracking-service", "tracking", 8005)
        ]:
            with self.subTest(name=name):
                settings = RuntimeSettings.from_env({
                    "SERVICE": name, "DATA_DB": "sample.sqlite3",
                    "ACCESS_URL": "http://access:8001", "HERD_URL": "http://herd:8002"
                })
                self.assertEqual((settings.service, settings.port), (internal, port))

    def test_db_url_never_becomes_a_sqlite_path(self):
        with self.assertRaises(ValueError):
            RuntimeSettings.from_env({"SERVICE":"access", "DATA_DB":"mysql://remote/test"})
        with self.assertRaises(ValueError):
            RuntimeSettings.from_env({"SERVICE":"access", "DATA_DB":"postgresql://remote/test"})


    def test_sqlite_startup_never_modifies_existing_incompatible_schema(self):
        import sqlite3
        with tempfile.TemporaryDirectory() as work:
            path = Path(work)/"old.sqlite3"
            db=Database(path)
            db.initialize("CREATE TABLE old_fact(id INTEGER);")
            with self.assertRaises((ValueError, sqlite3.DatabaseError)):
                db.initialize("CREATE TABLE IF NOT EXISTS old_fact(id INTEGER); CREATE TABLE extra(id INTEGER);")
            with closing(db.connect()) as con:
                self.assertIsNone(con.execute("SELECT 1 FROM sqlite_master WHERE name='extra'").fetchone())

    def test_compose_selections_reject_overlap(self):
        from deployment.compose import command
        for key in ("COMPOSE_FILE","COMPOSE_PROFILES"):
            with self.assertRaises(ValueError):
                command("standalone","up",{key:"integrated"})
        self.assertIn("integrated", command("integrated","config",{}))
        self.assertNotIn("--volumes", command("lab","down",{}))

    def test_explicit_access_upgrade_preserves_identity_and_can_be_repeated(self):
        import sqlite3
        from common.sqlite_migrate import migrate_copy
        with tempfile.TemporaryDirectory() as work:
            root=Path(work)
            old=root/"access.sqlite3"
            db=Database(old)
            legacy=(Path(__file__).resolve().parents[1]/"deployment/migrations/access-v5.sql").read_text()
            db.initialize(legacy)
            with db.transaction() as con:
                con.execute("INSERT INTO tenants VALUES('t','Tenant')")
            receipt=migrate_copy("access",old,root/"v6")
            self.assertEqual((receipt["before_release"],receipt["after_release"]),("v5","v6"))
            self.assertNotEqual(receipt["before_schema_sha256"],receipt["after_schema_sha256"])
            copied=root/"v6/access.sqlite3"
            with closing(Database(copied).connect()) as con:
                self.assertEqual(con.execute("SELECT name FROM tenants").fetchone()[0],"Tenant")
            repeated=migrate_copy("access",copied,root/"repeat")
            self.assertEqual(repeated["before_release"],"v6")
            with self.assertRaises(FileExistsError):
                migrate_copy("access",old,root/"v6")

    def test_compose_profiles_have_closed_dependencies_and_private_port_bindings(self):
        import yaml
        root=Path(__file__).resolve().parents[1]
        compose=yaml.safe_load((root/"deployment/compose.yaml").read_text())
        config=compose["services"]
        for profile in ("standalone","integrated","tracking","lab"):
            active={name:s for name,s in config.items() if profile in s["profiles"]}
            ports=[]
            volumes=[]
            for name,service in active.items():
                with self.subTest(profile=profile,service=name):
                    self.assertTrue(set(service.get("depends_on",{}))<=set(active))
                    self.assertTrue(service["read_only"])
                    self.assertEqual(service["user"],"1000:1000")
                    self.assertEqual(service["cap_drop"],["ALL"])
                    env=service["environment"].copy()
                    if env["SERVICE"]=="web":
                        env.update(PUBLIC_ORIGIN="http://127.0.0.1:8000",ALLOW_INSECURE_LOCAL="true")
                    RuntimeSettings.from_env(env)
                    ports.extend(service.get("ports",[]))
                    volumes.extend(v for v in service.get("volumes",[]) if not v.endswith(":ro"))
            self.assertEqual(len(ports),len(set(ports)))
            self.assertTrue(all(port.startswith("127.0.0.1:") for port in ports))
            self.assertEqual(len(set(volumes)),len(volumes))
            self.assertEqual("sahool-adapter" in active,profile=="integrated")

    def test_pg_dsn_file_is_private_and_never_appears_in_settings_repr(self):
        with tempfile.TemporaryDirectory() as work:
            dsn=Path(work)/"private"
            dsn.write_text("postgresql://app:synthetic-password@localhost/owned")
            env={"SERVICE":"economics-service","ACCESS_URL":"http://access:8001","DATA_DSN_FILE":str(dsn)}
            dsn.chmod(0o644)
            with self.assertRaises(ValueError):
                RuntimeSettings.from_env(env)
            dsn.chmod(0o600)
            self.assertNotIn("synthetic-password",repr(RuntimeSettings.from_env(env)))
            with self.assertRaises(ValueError):
                RuntimeSettings.from_env({**env,"DATA_DB":"old.sqlite3"})

    def test_native_six_service_outage_cleanup_and_restart(self):
        import json
        import os
        import signal
        import socket
        import subprocess
        import sys
        import time
        import urllib.request
        from contextlib import ExitStack
        from runtime import DEFAULT_PORTS
        with tempfile.TemporaryDirectory() as work:
            root=Path(work)
            state=root/"state"
            with ExitStack() as held:
                ports={}
                for name in DEFAULT_PORTS:
                    sock=held.enter_context(socket.socket())
                    sock.bind(("127.0.0.1",0))
                    ports[name]=sock.getsockname()[1]
            for attempt in range(2):
                logs=root/("logs-"+str(attempt))
                args=[sys.executable,"-B","-m","cli","serve","--state-dir",str(state),"--log-dir",str(logs),
                      "--ready-timeout","40","--duration","90"]
                for name,port in ports.items():
                    args.extend(["--"+name+"-port",str(port)])
                env={k:os.environ[k] for k in ("PATH","LANG","LC_ALL") if k in os.environ}
                runner=subprocess.Popen(args,stdout=subprocess.PIPE,stderr=subprocess.PIPE,env=env,text=True)
                try:
                    deadline=time.monotonic()+45
                    record={}
                    while time.monotonic()<deadline and runner.poll() is None:
                        paths=list(logs.glob("*/process-state.json"))
                        if paths:
                            try:record=json.loads(paths[0].read_text())
                            except ValueError:pass
                        if record.get("event")=="ready":break
                        time.sleep(.1)
                    self.assertEqual(record.get("event"),"ready",str(record))
                    self.assertEqual(set(record["pids"]),set(ports))
                    for name,port in ports.items():
                        with urllib.request.urlopen(f"http://127.0.0.1:{port}/health/ready",timeout=6) as reply:
                            self.assertEqual(json.load(reply)["status"],"ready")
                    if attempt==0:
                        os.kill(record["pids"]["economics"],signal.SIGTERM)
                        self.assertEqual(runner.wait(timeout=20),1)
                    else:
                        runner.terminate()
                        self.assertEqual(runner.wait(timeout=20),0)
                    stopped=json.loads(paths[0].read_text())
                    self.assertEqual(stopped["event"],"stopped")
                    self.assertTrue(all(v is not None for v in stopped["exit_codes"].values()))
                    if attempt==0:
                        keys={p.name:p.read_bytes() for p in (state/"event-keys").glob("*.key")}
                        self.assertEqual(len(set(keys.values())),3)
                    else:
                        self.assertEqual(keys,{p.name:p.read_bytes() for p in (state/"event-keys").glob("*.key")})
                finally:
                    if runner.poll() is None:
                        runner.terminate()
                    runner.communicate(timeout=18)

    def test_bootstrap_publishes_only_authorized_farm_for_automatic_relay(self):
        import json
        import os
        import secrets
        import subprocess
        import sys
        with tempfile.TemporaryDirectory() as work:
            state=Path(work)
            secret=state/"account-password"
            secret.write_text(secrets.token_urlsafe(34));secret.chmod(0o600)
            result=subprocess.run([sys.executable,"-B","-m","cli","bootstrap","--db",str(state/"access.sqlite3"),
                                   "--username","relay-owner","--password-file",str(secret),"--farm-name","Farm",
                                   "--tenant-name","Tenant"],capture_output=True,text=True,check=True)
            owner=json.loads(result.stdout)
            scope=state/"relay-scopes/scopes.json"
            self.assertTrue(scope.is_file())
            self.assertEqual(scope.stat().st_mode & 0o077,0)
            self.assertEqual(json.loads(scope.read_text()),[{"tenant_id":owner["tenant_id"],"farm_id":owner["farm_id"]}])
