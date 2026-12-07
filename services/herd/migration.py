"""Explicit, transactional SQLite migration. Runtime bootstrap never upgrades a v1 file."""
from contextlib import closing
from pathlib import Path
import sqlite3

from services.herd.animals import _animal, record_registration
from common.db import Database
from common.outbox import OUTBOX_SCHEMA

HERE = Path(__file__).parent


def schema_v2():
    return (HERE / "schema.sql").read_text() + "\n" + OUTBOX_SCHEMA


def _objects(con):
    return con.execute("SELECT name,type,tbl_name,sql FROM sqlite_master WHERE name NOT LIKE 'sqlite_%' ORDER BY name").fetchall()


def _verify(con, script):
    with closing(sqlite3.connect(":memory:")) as ref:
        ref.executescript(script)
        if [tuple(row) for row in _objects(con)] != _objects(ref):
            raise ValueError("Core database schema differs from the declared version.")


def initialize(db):
    if db.backend == "postgres":
        db.require_schema(schema_v2())
        return
    with closing(db.connect()) as con:
        if _objects(con):
            version = con.execute("SELECT value FROM herd_meta WHERE name='schema_version'").fetchone()
            if not version or version[0] != "2":
                raise ValueError("Core database requires an explicit validated migration.")
            db.require_schema(schema_v2())
            return
    db.initialize(schema_v2())


def migrate_v1_to_v2(path):
    if not Path(path).is_file():
        raise ValueError("An existing Core SQLite database is required.")
    db = Database(path)
    with closing(db.connect()) as con:
        con.execute("PRAGMA foreign_keys=OFF")
        con.execute("BEGIN EXCLUSIVE")
        try:
            version = con.execute("SELECT value FROM herd_meta WHERE name='schema_version'").fetchone()
            if version is not None and version[0] == "2":
                _verify(con, schema_v2())
                con.commit()
                return
            if version is None or version[0] != "1":
                raise ValueError("Unsupported Core schema version.")
            _verify(con, (HERE / "schema_v1.sql").read_text())
            if con.execute("PRAGMA foreign_key_check").fetchone():
                raise ValueError("Original Core data has unresolved foreign keys.")
            con.execute("CREATE TEMP TABLE saved_animals AS SELECT * FROM animals")
            con.execute("DROP TABLE animals")
            statement = ""
            for line in schema_v2().splitlines(keepends=True):
                statement += line
                if sqlite3.complete_statement(statement):
                    con.execute(statement)
                    statement = ""
            columns = "id,tenant_id,farm_id,tag,tag_key,species,sex,breed,birth_json,dam_id,sire_id,recorded_at,recorded_by,version"
            con.execute(f"INSERT INTO animals ({columns}) SELECT {columns} FROM saved_animals")
            con.execute("INSERT INTO core_identifiers SELECT id,tenant_id,farm_id,id,version,NULL,tag,'v1 registration',recorded_by,recorded_at FROM saved_animals")
            for animal in con.execute("SELECT * FROM animals"):
                record_registration(con, animal["tenant_id"], _animal(animal))
            if con.execute(f"SELECT {columns} FROM saved_animals EXCEPT SELECT {columns} FROM animals").fetchone():
                raise ValueError("Migrated animal facts differ.")
            con.execute("UPDATE herd_meta SET value='2' WHERE name='schema_version'")
            _verify(con, schema_v2())
            if con.execute("PRAGMA foreign_key_check").fetchone() or con.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
                raise ValueError("Core migration integrity check failed.")
            con.commit()
        except BaseException:
            con.rollback()
            raise
