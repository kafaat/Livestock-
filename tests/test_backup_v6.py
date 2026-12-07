from contextlib import closing
from pathlib import Path
import json
import sqlite3
import tempfile
import unittest

from services.herd.app import create_app
from common.auth import Principal


class BackupTests(unittest.TestCase):
    def test_restore_keeps_owned_herd_facts_wal_and_attachments_and_excludes_keys(self):
        from tools.backup_restore import backup_sqlite, restore_sqlite
        with tempfile.TemporaryDirectory() as work:
            folder = Path(work)
            state = folder / "state"
            state.mkdir()
            class Auth:
                async def authorize(self, *args):
                    return Principal("actor", "tenant", "farm", "owner")
            app = create_app(state / "herd.sqlite3", Auth(), attachment_dir=state/"attachments")
            from fastapi.testclient import TestClient
            with TestClient(app) as client:
                headers = {"Authorization": "Bearer synthetic-backup-session-token", "Idempotency-Key": "backup-fixture-001"}
                data = {"tag":"BACKUP-1","species":"goat","sex":"female","breed":None,"dam_id":None,"sire_id":None,"birth":{"mode":"unknown"}}
                response = client.post("/v1/farms/farm/animals", headers=headers, json=data)
                self.assertEqual(response.status_code, 201, response.text)
                animal_id = response.json()["id"]
                media = client.post("/v1/farms/farm/attachments",json={
                    "resource_type":"animal","resource_id":animal_id,"media_type":"text/plain",
                    "content_base64":"ZmllbGQgZXZpZGVuY2U="},headers={**headers,"Idempotency-Key":"backup-attachment-001"})
                self.assertEqual(media.status_code,201,media.text)
                attachment_id=media.json()["id"]
            (state / "event-secret").write_bytes(b"private credential")
            backup = folder / "backup"
            backup_sqlite(state, backup)
            self.assertFalse((backup / "event-secret").exists())
            other = folder / "restored"
            restore_sqlite(backup, other)
            with TestClient(create_app(other / "herd.sqlite3", Auth(), attachment_dir=other/"attachments")) as client:
                res = client.get("/v1/farms/farm/animals/" + animal_id, headers=headers)
                self.assertEqual(res.status_code, 200, res.text)
                self.assertEqual(res.json()["tag"], "BACKUP-1")
                self.assertEqual(client.get("/v1/farms/farm/attachments/"+attachment_id,headers=headers).content,b"field evidence")
            with self.assertRaises((ValueError, FileExistsError)):
                restore_sqlite(backup, other)
            (backup / "attachments" / attachment_id).write_bytes(b"changed")
            with self.assertRaises(ValueError):
                restore_sqlite(backup, folder / "corrupt")
            self.assertFalse((folder / "corrupt").exists())

    def test_snapshot_uses_committed_wal_and_refuses_symlink_inputs(self):
        from tools.backup_restore import backup_sqlite, restore_sqlite
        with tempfile.TemporaryDirectory() as work:
            root = Path(work)
            state = root / "state"
            state.mkdir()
            with closing(sqlite3.connect(state/"herd.sqlite3")) as con:
                con.execute("PRAGMA journal_mode=WAL")
                con.execute("PRAGMA wal_autocheckpoint=0")
                con.execute("CREATE TABLE sample(id INTEGER)")
                con.execute("INSERT INTO sample VALUES(42)")
                con.commit()
                backup_sqlite(state, root/"copy")
                restore_sqlite(root/"copy", root/"new")
            with closing(sqlite3.connect(root/"new/herd.sqlite3")) as con:
                self.assertEqual(con.execute("SELECT id FROM sample").fetchone()[0],42)
            (state/"attachments").symlink_to(root)
            with self.assertRaises(ValueError):
                backup_sqlite(state, root/"unsafe")
