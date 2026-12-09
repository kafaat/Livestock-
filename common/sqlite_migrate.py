"""Upgrade an exact v5 service snapshot in a new directory. The source remains available."""
from contextlib import closing
import json
from pathlib import Path
import sqlite3

from common.db import Database, _reference_schema, _schema_objects, execute_schema, fingerprint
from tools.atomic_publish import write_new
from tools.backup_restore import checksum, new_target, snapshot_sqlite, state_lock


def migrate_copy(service, source, destination):
    from services.access.app import SCHEMA as access_schema
    from services.herd.migration import migrate_v1_to_v2, schema_v2
    from services.operations.app import LEGACY_SCHEMA, SCHEMA as supply_schema, migrate_v5
    root=Path(__file__).resolve().parents[1]
    declared={
        "access":((root/"deployment/migrations/access-v5.sql").read_text(),access_schema),
        "herd":((root/"services/herd/schema_v1.sql").read_text(),schema_v2()),
        "operations":(LEGACY_SCHEMA,supply_schema),
    }
    if service not in declared:
        raise ValueError("This service has no v5 source schema.")
    source=Path(source).expanduser().absolute()
    destination=Path(destination).expanduser().absolute()
    old,new=declared[service]
    # Built in a private staging directory; the destination appears only when complete.
    with state_lock(source.parent),new_target(destination) as stage:
        target=stage / (service+".sqlite3")
        snapshot_sqlite(source,target)
        db=Database(target)
        with closing(db.connect()) as con:
            before=_schema_objects(con)
        if before == _reference_schema(old):
            release="v5"
        elif before == _reference_schema(new):
            release="v6"
        else:
            raise ValueError("Source schema differs from both declared releases.")
        if service == "herd":
            migrate_v1_to_v2(target)
        elif service == "operations":
            migrate_v5(target)
        elif release == "v5":
            with db.transaction() as con:
                if [row[0] for row in con.execute("SELECT version FROM access_schema")] != [1]:
                    raise ValueError("Unsupported identity schema version.")
                execute_schema(con,new)
        db.require_schema(new)
        with closing(db.connect()) as con:
            if con.execute("PRAGMA foreign_key_check").fetchone() or con.execute("PRAGMA integrity_check").fetchall()[0][0] != "ok":
                raise ValueError("Migrated database failed integrity checks.")
            con.execute("PRAGMA wal_checkpoint(TRUNCATE)")
            after=_schema_objects(con)
        result={"service":service,"before_release":release,"after_release":"v6",
                "before_schema_sha256":fingerprint(before),"after_schema_sha256":fingerprint(after),
                "output_sha256":checksum(target)}
        write_new(stage/"migration.json",json.dumps(result,indent=2,sort_keys=True)+"\n")
    return result
