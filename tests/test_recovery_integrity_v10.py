"""Native PostgreSQL restore integrity in disposable, locally owned databases.

These tests verify database/media consistency and refusal without partial
publication. They do not qualify operational reconciliation or recovery RPO/RTO.
"""
import base64
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import shutil
import tempfile
import unittest
from unittest.mock import patch
from urllib.parse import urlsplit, urlunsplit
from uuid import uuid4

import psycopg
from psycopg import sql
from fastapi.testclient import TestClient

from common.auth import Principal
from services.herd.app import create_app as core_app
from services.economics.app import create_app as economics_app
from tools.backup_restore import backup_postgres, restore_postgres
from tools.local_lab_v6 import native_cluster
from tools.pg_migrate import migrate


NOW = datetime(2026, 12, 7, 12, tzinfo=timezone.utc)
CONTENT = b"recorded native PostgreSQL attachment"


class Authority:
    async def authorize(self, *args):
        return Principal("actor", "tenant", "farm", "owner")


class PostgresRestoreIntegrityV10Tests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        executable = shutil.which("pg_ctl")
        cls.bin_dir = os.environ.get("LIVESTOCK_PG_BIN") or (
            str(Path(executable).parent) if executable else None)
        if not cls.bin_dir:
            raise unittest.SkipTest("Native PostgreSQL requires LIVESTOCK_PG_BIN or pg_ctl on PATH.")
        cls.enterClassContext(patch.dict(os.environ, {
            "LIVESTOCK_OUTBOX_SCOPES_FILE": "", "LIVESTOCK_ECONOMICS_URL": ""}))
        cls.temporary = tempfile.TemporaryDirectory(prefix="livestock-pg-integrity-v10-", dir="/tmp")
        cls.addClassCleanup(cls.temporary.cleanup)
        cls.root = Path(cls.temporary.name)
        cls.lab = cls.enterClassContext(native_cluster(Path(cls.bin_dir), cls.root))
        owner, cls.app_dsn, role = cls.lab.provision("herd")
        migrate(owner, role, "herd")
        cls.media = cls.root / "original-media"
        cls.headers = {"Authorization": "Bearer synthetic-integrity-session-token"}
        cls.animal_body = {"tag": "PG-INTEGRITY-1", "species": "goat", "sex": "female", "breed": None,
                           "dam_id": None, "sire_id": None, "birth": {"mode": "unknown"}}
        with TestClient(core_app(cls.app_dsn, Authority(), clock=lambda: NOW,
                                 attachment_dir=cls.media)) as client:
            response = client.post("/v1/farms/farm/animals", json=cls.animal_body,
                                   headers={**cls.headers, "Idempotency-Key": "integrity-animal-001"})
            assert response.status_code == 201, response.text
            cls.animal = response.json()
            cls.attachment_body = {"resource_type": "animal", "resource_id": cls.animal["id"],
                "media_type": "text/plain", "content_base64": base64.b64encode(CONTENT).decode()}
            response = client.post("/v1/farms/farm/attachments", json=cls.attachment_body,
                                   headers={**cls.headers, "Idempotency-Key": "integrity-attachment-001"})
            assert response.status_code == 201, response.text
            cls.attachment = response.json()
        cls.original = cls.root / "original-snapshot"
        backup_postgres(cls.lab.admin_dsn("herd"), cls.original, cls.bin_dir, attachments=cls.media)
        cls.original_files = cls.file_hashes(cls.original)

    @staticmethod
    def file_hashes(directory):
        return {p.relative_to(directory).as_posix(): hashlib.sha256(p.read_bytes()).hexdigest()
                for p in directory.rglob("*") if p.is_file()}

    def tearDown(self):
        self.assertEqual(self.file_hashes(self.original), self.original_files)
        self.assertEqual((self.media / self.attachment["id"]).read_bytes(), CONTENT)

    def new_target(self, service="herd", app_dsn=None):
        name = "restore_" + uuid4().hex
        with psycopg.connect(self.lab.admin_dsn("postgres"), autocommit=True) as con:
            con.execute(sql.SQL("CREATE DATABASE {} OWNER {}").format(
                sql.Identifier(name), sql.Identifier(service + "_owner")))
            con.execute(sql.SQL("REVOKE ALL ON DATABASE {} FROM PUBLIC").format(sql.Identifier(name)))
            con.execute(sql.SQL("GRANT CONNECT ON DATABASE {} TO {}").format(
                sql.Identifier(name), sql.Identifier(service + "_app")))
        # The product explicitly selects PostgreSQL from a PostgreSQL URI.
        parts = urlsplit(app_dsn or self.app_dsn)
        return self.lab.admin_dsn(name), urlunsplit(parts._replace(path="/" + name))

    @staticmethod
    def catalog(dsn):
        with psycopg.connect(dsn) as con:
            return {
                "schemas": con.execute("SELECT nspname,nspowner::regrole::text,nspacl::text FROM pg_namespace "
                    "WHERE left(nspname,3)<>'pg_' AND nspname<>'information_schema' ORDER BY nspname").fetchall(),
                "relations": con.execute("SELECT n.nspname,c.relname,c.relkind FROM pg_class c JOIN pg_namespace n "
                    "ON n.oid=c.relnamespace WHERE left(n.nspname,3)<>'pg_' "
                    "AND n.nspname<>'information_schema' ORDER BY 1,2,3").fetchall(),
                "functions": con.execute("SELECT n.nspname,p.proname FROM pg_proc p JOIN pg_namespace n "
                    "ON n.oid=p.pronamespace WHERE left(n.nspname,3)<>'pg_' "
                    "AND n.nspname<>'information_schema' ORDER BY 1,2").fetchall(),
                "types": con.execute("SELECT n.nspname,t.typname FROM pg_type t JOIN pg_namespace n "
                    "ON n.oid=t.typnamespace WHERE left(n.nspname,3)<>'pg_' "
                    "AND n.nspname<>'information_schema' ORDER BY 1,2").fetchall(),
            }

    def test_incomplete_or_rehashed_media_rejects_and_rolls_back_every_restored_object(self):
        for damage in ("omitted", "same-size-rehashed", "short-rehashed", "unreferenced-media"):
            with self.subTest(damage=damage):
                snapshot = self.root / ("snapshot-" + damage)
                shutil.copytree(self.original, snapshot)
                manifest_file = snapshot / "manifest.json"
                manifest = json.loads(manifest_file.read_text())
                relative = "attachments/" + self.attachment["id"]
                if damage == "omitted":
                    del manifest["sha256"][relative]
                    (snapshot / relative).unlink()
                elif damage == "unreferenced-media":
                    extra = "attachments/" + str(uuid4())
                    (snapshot / extra).write_bytes(b"not a committed attachment")
                    manifest["sha256"][extra] = hashlib.sha256((snapshot / extra).read_bytes()).hexdigest()
                else:
                    content = b"x" * (len(CONTENT) if damage == "same-size-rehashed" else 1)
                    (snapshot / relative).write_bytes(content)
                    manifest["sha256"][relative] = hashlib.sha256(content).hexdigest()
                manifest_file.write_text(json.dumps(manifest))
                admin, _ = self.new_target()
                before = self.catalog(admin)
                target_media = self.root / ("restored-" + damage)
                with self.assertRaises(ValueError):
                    restore_postgres(admin, snapshot, self.bin_dir, attachments=target_media)
                self.assertEqual(self.catalog(admin), before, "Failed validation must roll back DDL and data")
                self.assertFalse(target_media.exists(), "Failed validation must not publish attachment files")

    def test_valid_restore_preserves_media_receipts_and_refuses_newer_occupied_state(self):
        admin, app = self.new_target()
        media = self.root / "valid-restored-media"
        restore_postgres(admin, self.original, self.bin_dir, attachments=media)
        self.assertEqual((media / self.attachment["id"]).read_bytes(), CONTENT)
        with TestClient(core_app(app, Authority(), clock=lambda: NOW, attachment_dir=media)) as client:
            for path, body, key, saved in (
                ("animals", self.animal_body, "integrity-animal-001", self.animal),
                ("attachments", self.attachment_body, "integrity-attachment-001", self.attachment),
            ):
                replay = client.post("/v1/farms/farm/" + path, json=body,
                                     headers={**self.headers, "Idempotency-Key": key})
                self.assertEqual(replay.status_code, 200, replay.text)
                self.assertEqual(replay.json(), saved)
            response = client.get("/v1/farms/farm/attachments/" + self.attachment["id"], headers=self.headers)
            self.assertEqual((response.status_code, response.content), (200, CONTENT))
            clinical = client.post("/v1/farms/farm/health/records", json={"animal_id": self.animal["id"],
                "kind": "case", "source": "after restore cutoff", "occurred_at": "2026-12-06T08:00:00Z",
                "description": "new independent observation"}, headers={**self.headers,
                "Idempotency-Key": "integrity-new-clinical-001"})
            self.assertEqual(clinical.status_code, 201, clinical.text)
            before_catalog, before_files = self.catalog(admin), self.file_hashes(media)
            with psycopg.connect(admin) as con:
                before_facts = con.execute("SELECT id,result_json FROM core_facts ORDER BY id").fetchall()
            rejected_media = self.root / "occupied-target-rejected-media"
            with self.assertRaises(ValueError):
                restore_postgres(admin, self.original, self.bin_dir, attachments=rejected_media)
            self.assertFalse(rejected_media.exists())
            self.assertEqual(self.catalog(admin), before_catalog)
            self.assertEqual(self.file_hashes(media), before_files)
            with psycopg.connect(admin) as con:
                self.assertEqual(con.execute("SELECT id,result_json FROM core_facts ORDER BY id").fetchall(), before_facts)
            rows = client.get("/v1/farms/farm/health/records", headers=self.headers).json()["items"]
            self.assertIn(clinical.json()["id"], [row["id"] for row in rows])
        with psycopg.connect(app) as con:
            self.assertEqual(con.execute("SELECT rolsuper,rolbypassrls,rolcreatedb,rolcreaterole FROM pg_roles "
                                         "WHERE rolname=current_user").fetchone(), (False, False, False, False))

    def test_existing_user_schemas_are_refused_without_changing_their_catalog(self):
        for namespace in ("preserved_history", "pgx_user"):
            with self.subTest(namespace=namespace):
                admin, _ = self.new_target()
                with psycopg.connect(admin) as con:
                    con.execute(sql.SQL("CREATE SCHEMA {}").format(sql.Identifier(namespace)))
                    if namespace == "pgx_user":
                        con.execute("CREATE TABLE pgx_user.newer_observation(value integer)")
                        con.execute("INSERT INTO pgx_user.newer_observation VALUES(42)")
                before = self.catalog(admin)
                media = self.root / ("schema-target-rejected-media-" + namespace)
                with self.assertRaises(ValueError):
                    restore_postgres(admin, self.original, self.bin_dir, attachments=media)
                self.assertEqual(self.catalog(admin), before)
                self.assertFalse(media.exists())
                if namespace == "pgx_user":
                    with psycopg.connect(admin) as con:
                        self.assertEqual(con.execute("SELECT value FROM pgx_user.newer_observation").fetchall(), [(42,)])

    def test_non_core_snapshot_without_media_restores_its_original_receipt(self):
        owner, app, role = self.lab.provision("economics")
        migrate(owner, role, "economics")
        body = {"kind": "invoice", "ledger_owner": "local_operational", "reference": "before-cutoff",
                "currency": "SAR", "amount": "100.01", "occurred_at": "2026-12-01T08:00:00Z"}
        headers = {**self.headers, "Idempotency-Key": "integrity-invoice-001"}
        with TestClient(economics_app(app, Authority(), clock=lambda: NOW)) as client:
            created = client.post("/v1/farms/farm/financial-records", json=body, headers=headers)
            self.assertEqual(created.status_code, 201, created.text)
        snapshot = self.root / "economics-snapshot"
        backup_postgres(self.lab.admin_dsn("economics"), snapshot, self.bin_dir)
        target_admin, target_app = self.new_target("economics", app)
        restore_postgres(target_admin, snapshot, self.bin_dir)
        with TestClient(economics_app(target_app, Authority(), clock=lambda: NOW)) as client:
            replay = client.post("/v1/farms/farm/financial-records", json=body, headers=headers)
            self.assertEqual(replay.status_code, 200, replay.text)
            self.assertEqual(replay.json(), created.json())

    def test_missing_psql_is_rejected_before_target_or_media_changes(self):
        incomplete_bin = self.root / "bin-without-psql"
        incomplete_bin.mkdir()
        (incomplete_bin / "pg_restore").symlink_to(Path(self.bin_dir).resolve() / "pg_restore")
        admin, _ = self.new_target()
        before = self.catalog(admin)
        media = self.root / "missing-tool-rejected-media"
        with self.assertRaisesRegex(ValueError, "requires executable psql"):
            restore_postgres(admin, self.original, incomplete_bin, attachments=media)
        self.assertEqual(self.catalog(admin), before)
        self.assertFalse(media.exists())


if __name__ == "__main__":
    unittest.main()
