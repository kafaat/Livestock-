"""Recovery rejects incomplete snapshots and preserves newer owner facts.

These are real SQLite/Core/Economics requests in disposable local directories.
They do not claim a financial or clinical merge across a recovery cutoff.
"""
import base64
from contextlib import closing
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import tempfile
import unittest
from urllib.error import HTTPError
from uuid import uuid4

from fastapi.testclient import TestClient

from common.auth import Principal
from services.economics.app import create_app as economics_app
from services.herd.app import create_app as core_app
from tools.backup_restore import backup_sqlite, restore_sqlite


NOW = datetime(2026, 12, 7, 12, tzinfo=timezone.utc)
CONTENT = b"recorded field observation"


class RecoveryTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory(prefix="livestock-v9-recovery-")
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.state = self.root / "state"
        self.state.mkdir(mode=0o700)

        class Authority:
            async def authorize(self, *args):
                return Principal("actor", "tenant", "farm", "owner")

        self.authority = Authority()
        self.headers = {"Authorization": "Bearer synthetic-recovery-session-token"}
        self.animal_body = {"tag": "RECOVERY-1", "species": "goat", "sex": "female", "breed": None,
                            "dam_id": None, "sire_id": None, "birth": {"mode": "unknown"}}

    def core(self, state=None, media_name="attachments"):
        state = state or self.state
        return TestClient(core_app(state / "herd.sqlite3", self.authority, clock=lambda: NOW,
                                   attachment_dir=state / media_name))

    def economics(self, state=None):
        return TestClient(economics_app((state or self.state) / "economics.sqlite3", self.authority,
                                        clock=lambda: NOW))

    def post(self, client, path, body, key, status=201):
        response = client.post("/v1/farms/farm/" + path, json=body,
                               headers={**self.headers, "Idempotency-Key": key})
        self.assertEqual(response.status_code, status, response.text)
        return response.json()

    def seed(self, media_name="attachments"):
        with self.core(media_name=media_name) as client:
            animal = self.post(client, "animals", self.animal_body, "recovery-animal-001")
            attachment = self.post(client, "attachments", {
                "resource_type": "animal", "resource_id": animal["id"], "media_type": "text/plain",
                "content_base64": base64.b64encode(CONTENT).decode()}, "recovery-attachment-001")
        return animal, attachment

    def test_backup_rejects_missing_or_changed_committed_media(self):
        _, attachment = self.seed()
        media = self.state / "attachments" / attachment["id"]
        for label, content in (("missing", None), ("same-size", b"x" * len(CONTENT)), ("short", b"x")):
            with self.subTest(damage=label):
                media.unlink(missing_ok=True)
                if content is not None:
                    media.write_bytes(content)
                destination = self.root / ("backup-" + label)
                with self.assertRaisesRegex(ValueError, "[Aa]ttachment"):
                    backup_sqlite(self.state, destination)
                self.assertFalse(destination.exists(), "Failed backups must not publish a success-shaped directory")
                with closing(sqlite3.connect(self.state / "herd.sqlite3")) as con:
                    self.assertEqual(con.execute("SELECT count(*) FROM core_facts WHERE kind='attachments'").fetchone()[0], 1)

    def test_restore_rejects_manifest_omission_or_rehashed_media_damage(self):
        for media_name in ("attachments", "herd.sqlite3.attachments"):
            # Each directory is a separate real Core storage configuration.
            with self.subTest(media_root=media_name), tempfile.TemporaryDirectory(dir=self.root) as temporary:
                previous = self.state
                self.state = Path(temporary) / "state"
                self.state.mkdir(mode=0o700)
                try:
                    _, attachment = self.seed(media_name)
                    snapshot = Path(temporary) / "snapshot"
                    backup_sqlite(self.state, snapshot)
                    manifest_file = snapshot / "manifest.json"
                    original = json.loads(manifest_file.read_text())
                    name = media_name + "/" + attachment["id"]
                    for damage in ("omitted", "rehashed"):
                        with self.subTest(damage=damage):
                            manifest = json.loads(json.dumps(original))
                            if damage == "omitted":
                                del manifest["sha256"][name]
                            else:
                                (snapshot / name).write_bytes(b"x" * len(CONTENT))
                                manifest["sha256"][name] = hashlib.sha256((snapshot / name).read_bytes()).hexdigest()
                            manifest_file.write_text(json.dumps(manifest))
                            target = Path(temporary) / ("restored-" + damage)
                            with self.assertRaisesRegex(ValueError, "[Aa]ttachment"):
                                restore_sqlite(snapshot, target)
                            self.assertFalse(target.exists())
                finally:
                    self.state = previous

    def test_restore_rejects_checksummed_non_database_bytes(self):
        self.seed()
        snapshot = self.root / "snapshot"
        backup_sqlite(self.state, snapshot)
        (snapshot / "herd.sqlite3").write_bytes(b"not a SQLite database")
        manifest = json.loads((snapshot / "manifest.json").read_text())
        manifest["sha256"]["herd.sqlite3"] = hashlib.sha256(b"not a SQLite database").hexdigest()
        (snapshot / "manifest.json").write_text(json.dumps(manifest))
        target = self.root / "invalid-restore"
        with self.assertRaisesRegex(ValueError, "SQLite"):
            restore_sqlite(snapshot, target)
        self.assertFalse(target.exists())

    def test_older_restore_refuses_target_with_post_cutoff_clinical_and_financial_facts(self):
        animal, attachment = self.seed()
        with self.economics() as client:
            baseline = self.post(client, "financial-records", {"kind": "invoice", "ledger_owner": "local_operational",
                "reference": "before-cutoff", "currency": "SAR", "amount": "100.01",
                "occurred_at": "2026-12-01T08:00:00Z"}, "recovery-invoice-001")
        snapshot = self.root / "snapshot"
        backup_sqlite(self.state, snapshot)
        with self.core() as client:
            clinical = self.post(client, "health/records", {"animal_id": animal["id"], "kind": "case",
                "source": "recorded after backup cutoff", "occurred_at": "2026-12-02T08:00:00Z",
                "description": "human-recorded observation"}, "recovery-clinical-002")
        with self.economics() as client:
            financial = self.post(client, "financial-records", {"kind": "collection", "ledger_owner": "local_operational",
                "reference": "after-cutoff", "currency": "SAR", "amount": "30.03", "invoice_id": baseline["id"],
                "occurred_at": "2026-12-02T08:00:00Z"}, "recovery-collection-002")
        before = {p.relative_to(self.state).as_posix(): hashlib.sha256(p.read_bytes()).hexdigest()
                  for p in self.state.rglob("*") if p.is_file()}
        with self.assertRaises((ValueError, FileExistsError)):
            restore_sqlite(snapshot, self.state)
        after = {p.relative_to(self.state).as_posix(): hashlib.sha256(p.read_bytes()).hexdigest()
                 for p in self.state.rglob("*") if p.is_file()}
        self.assertEqual(after, before)
        with self.core() as client:
            response = client.get("/v1/farms/farm/health/records", headers=self.headers)
            self.assertEqual(response.status_code, 200, response.text)
            self.assertIn(clinical["id"], [row["id"] for row in response.json()["items"]])
        with self.economics() as client:
            response = client.get("/v1/farms/farm/financial-records", headers=self.headers)
            self.assertEqual(response.status_code, 200, response.text)
            self.assertIn(financial["id"], [row["id"] for row in response.json()["items"]])

        target = self.root / "separate-restore"
        restore_sqlite(snapshot, target)
        with self.core(target) as client:
            self.assertEqual(self.post(client, "animals", self.animal_body, "recovery-animal-001", 200), animal)
            response = client.get("/v1/farms/farm/attachments/" + attachment["id"], headers=self.headers)
            self.assertEqual((response.status_code, response.content), (200, CONTENT))
            self.assertEqual(client.get("/v1/farms/farm/health/records", headers=self.headers).json()["items"], [])
        with self.economics(target) as client:
            response = client.get("/v1/farms/farm/financial-records", headers=self.headers)
            self.assertEqual([row["id"] for row in response.json()["items"]], [baseline["id"]])


class CIClientWitnessTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        # Reuse the six real native HTTP service fixture; no browser is launched.
        from tests.test_browser_application_v6 import BrowserApplicationTests
        BrowserApplicationTests.setUpClass.__func__(cls)

    @classmethod
    def stop_stack(cls):
        from tests.test_browser_application_v6 import BrowserApplicationTests
        BrowserApplicationTests.stop_stack.__func__(cls)

    def test_persistence_client_verifies_saved_receipt_and_never_reseeds_a_missing_record(self):
        from tests.ci_http_smoke import check_stack
        witness = self.root / "ci-witness.json"
        password_file = self.root / "fixture-password"
        check_stack(self.url, "browser-owner", password_file, witness_file=witness, phase="create")
        first = json.loads(witness.read_text())
        check_stack(self.url, "browser-owner", password_file, witness_file=witness, phase="verify")
        self.assertEqual(json.loads(witness.read_text()), first)
        self.assertNotIn(self.password, witness.read_text())
        for secret_field in ("csrf_token", "access_token", "cookie", "password"):
            self.assertNotIn(secret_field, witness.read_text())
        with closing(sqlite3.connect(self.state / "herd.sqlite3")) as con:
            self.assertEqual(con.execute("SELECT count(*) FROM animals").fetchone()[0], 1)
        # If persisted state vanished, verification must fail before any POST.
        # A fresh operation and changed tag would create a second animal if it
        # incorrectly reused the seed path instead of reading the saved ID first.
        broken = json.loads(json.dumps(first))
        broken["receipt"]["id"] = str(uuid4())
        broken["operation_id"] = str(uuid4())
        broken["request"]["tag"] = "MUST-NOT-BE-SEEDED"
        witness.write_text(json.dumps(broken))
        with self.assertRaises(HTTPError) as error:
            check_stack(self.url, "browser-owner", password_file, witness_file=witness, phase="verify")
        self.assertEqual(error.exception.code, 404)
        with closing(sqlite3.connect(self.state / "herd.sqlite3")) as con:
            self.assertEqual(con.execute("SELECT count(*) FROM animals").fetchone()[0], 1)


class CIPreflightTests(unittest.TestCase):
    def test_unqualified_ci_environment_is_rejected_before_any_docker_invocation(self):
        with tempfile.TemporaryDirectory(prefix="livestock-v9-ci-preflight-") as temporary:
            root = Path(temporary)
            marker = root / "docker-invoked"
            docker = root / "docker"
            docker.write_text('#!/bin/sh\n: > "$DOCKER_PROBE_MARKER"\nexit 99\n')
            docker.chmod(0o700)
            for rejected in ({"GITHUB_ACTIONS": "false"},
                             {"GITHUB_ACTIONS": "true", "DOCKER_HOST": "tcp://unrelated.invalid:2375"},
                             {"GITHUB_ACTIONS": "true", "DOCKER_CONTEXT": "unrelated-context"}):
                with self.subTest(environment=rejected):
                    marker.unlink(missing_ok=True)
                    environment = {"PATH": str(root) + os.pathsep + os.defpath, "RUNNER_TEMP": str(root),
                                   "DOCKER_PROBE_MARKER": str(marker), **rejected}
                    result = subprocess.run(["bash", "tests/ci_compose_smoke.sh"], env=environment,
                                            cwd=Path(__file__).resolve().parents[1], capture_output=True, text=True, timeout=5)
                    self.assertNotEqual(result.returncode, 0)
                    self.assertIn("disposable GitHub runner", result.stderr)
                    self.assertFalse(marker.exists(), "Unqualified environment must not invoke an inherited Docker context")


if __name__ == "__main__":
    unittest.main()
