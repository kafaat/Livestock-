"""Private service snapshots. Stop independent writers before a multi-store snapshot."""
import argparse
from contextlib import closing, contextmanager
import fcntl
import hashlib
import json
import os
from pathlib import Path
import shutil
import sqlite3
import stat
import subprocess
import tempfile
from uuid import UUID

try:
    from tools.atomic_publish import staged_directory, write_new
except ModuleNotFoundError:  # executed as tools/backup_restore.py
    from atomic_publish import staged_directory, write_new


DATABASES = tuple(name + ".sqlite3" for name in ("access", "herd", "operations", "economics", "tracking", "adapter"))
ATTACHMENT_DIRS = ("attachments", "herd.sqlite3.attachments")


@contextmanager
def state_lock(state):
    fd = os.open(state / ".livestock.lock", os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise ValueError("This state directory has an active launcher or backup.") from None
        yield
    finally:
        os.close(fd)


def new_target(path):
    """Build a private tree that appears at path only once it is complete.

    Yields the staging directory. A rejected or killed run never leaves a
    partial snapshot, state or media directory at the published name.
    """
    return staged_directory(path, mode=0o700)


def checksum(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def write_manifest(root, kind, paths):
    entries = {path.relative_to(root).as_posix(): checksum(path) for path in sorted(paths)}
    write_new(root / "manifest.json", json.dumps({"format": 1, "kind": kind, "sha256": entries},
                                                 sort_keys=True, indent=2) + "\n")
    return entries


def ordinary_file(path):
    if not stat.S_ISREG(path.lstat().st_mode):
        raise ValueError("Only ordinary files can be backed up or restored.")


def copy_file(source, destination):
    ordinary_file(source)
    destination.parent.mkdir(mode=0o700, exist_ok=True, parents=True)
    with source.open("rb") as inp, destination.open("xb") as out:
        shutil.copyfileobj(inp, out)
    destination.chmod(0o600)


def snapshot_sqlite(source, destination):
    ordinary_file(source)
    with closing(sqlite3.connect(source.absolute().as_uri() + "?mode=ro", uri=True)) as inp:
        with closing(sqlite3.connect(destination)) as out:
            inp.backup(out)
            if out.execute("PRAGMA integrity_check").fetchall() != [("ok",)]:
                raise ValueError("SQLite snapshot integrity check failed.")
            out.execute("PRAGMA journal_mode=DELETE")
    destination.chmod(0o600)


def copy_attachments(source, target):
    if source.is_symlink() or (source.exists() and not source.is_dir()):
        raise ValueError("Attachments root must be a regular directory.")
    paths = []
    for path in sorted(source.rglob("*")):
        if path.is_symlink():
            raise ValueError("Attachments cannot contain symbolic links.")
        if path.is_file():
            output = target/path.relative_to(source)
            copy_file(path,output)
            paths.append(output)
        elif not path.is_dir():
            raise ValueError("Unexpected object in private attachment directory.")
    return paths


def validate_sqlite_snapshot(root):
    """Check captured databases and media against Core's committed metadata.

    Checksums alone describe the files present, not whether referenced media is
    absent or already damaged. Validate the private copy before publishing it.
    Legacy owner databases without core_facts remain supported.
    """
    for name in DATABASES:
        path = root / name
        if not path.exists():
            continue
        try:
            with closing(sqlite3.connect(path.absolute().as_uri() + "?mode=ro", uri=True)) as con:
                if con.execute("PRAGMA integrity_check").fetchall() != [("ok",)]:
                    raise ValueError("SQLite snapshot integrity check failed.")
                if name != "herd.sqlite3" or not con.execute(
                        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='core_facts'").fetchone():
                    continue
                for ident, raw in con.execute("SELECT id,result_json FROM core_facts WHERE kind='attachments'"):
                    try:
                        meta = json.loads(raw)
                        valid = (str(UUID(ident)) == ident and isinstance(meta, dict)
                                 and type(meta.get("size_bytes")) is int and meta["size_bytes"] > 0
                                 and isinstance(meta.get("sha256"), str) and len(meta["sha256"]) == 64
                                 and all(c in "0123456789abcdef" for c in meta["sha256"]))
                    except (ValueError, TypeError, AttributeError):
                        valid = False
                    if not valid:
                        raise ValueError("Attachment metadata is invalid.")
                    media = [root / folder / ident for folder in ATTACHMENT_DIRS
                             if (root / folder / ident).exists() or (root / folder / ident).is_symlink()]
                    if not media:
                        raise ValueError("Attachment required by a committed database fact is missing.")
                    for item in media:
                        ordinary_file(item)
                        if item.stat().st_size != meta["size_bytes"] or checksum(item) != meta["sha256"]:
                            raise ValueError("Attachment differs from its committed database fact.")
        except sqlite3.DatabaseError:
            raise ValueError("SQLite snapshot integrity check failed.") from None


def backup_sqlite(state, destination):
    state, destination = Path(state).resolve(strict=True), Path(destination).absolute()
    if destination.resolve().is_relative_to(state):
        raise ValueError("Backup destination must be outside the live state directory.")
    with state_lock(state), new_target(destination) as stage:
        files = []
        for name in DATABASES:
            source = state / name
            if source.exists() or source.is_symlink():
                target = stage / name
                snapshot_sqlite(source, target)
                files.append(target)
        if not files:
            raise ValueError("No service databases found.")
        for name in ATTACHMENT_DIRS:
            files.extend(copy_attachments(state/name, stage/name))
        validate_sqlite_snapshot(stage)
        entries = write_manifest(stage, "sqlite", files)
    return entries


def validated_manifest(root, kind):
    manifest = root / "manifest.json"
    if not manifest.exists() and not manifest.is_symlink():
        raise ValueError("Backup manifest is missing; the snapshot is incomplete.")
    ordinary_file(manifest)
    value = json.loads(manifest.read_text())
    if value.get("format") != 1 or value.get("kind") != kind or not isinstance(value.get("sha256"), dict):
        raise ValueError("Unsupported backup manifest.")
    entries = value["sha256"]
    if not entries or kind == "sqlite" and not set(entries).intersection(DATABASES):
        raise ValueError("Missing database in backup manifest.")
    for name, digest in entries.items():
        relative = Path(name)
        allowed = (name in DATABASES or len(relative.parts) > 1 and relative.parts[0] in ATTACHMENT_DIRS
                   if kind == "sqlite" else name == "service.dump" or len(relative.parts)==2 and relative.parts[0]=="attachments")
        if kind == "postgres" and len(relative.parts)==2 and str(UUID(relative.name)) != relative.name:
            raise ValueError("Noncanonical media identifier.")
        if not allowed or relative.is_absolute() or ".." in relative.parts or relative.as_posix() != name:
            raise ValueError("Invalid manifest entry.")
        path = root / relative
        ordinary_file(path)
        if path.resolve(strict=True) != path or checksum(path) != digest:
            raise ValueError("Backup path or checksum mismatch.")
    return entries


def restore_sqlite(source, destination):
    source, destination = Path(source).resolve(strict=True), Path(destination).absolute()
    entries = validated_manifest(source, "sqlite")
    if destination.resolve().is_relative_to(source):
        raise ValueError("Restore destination must be outside the backup.")
    with new_target(destination) as stage:
        for name, digest in entries.items():
            copy_file(source / name, stage / name)
            if checksum(stage / name) != digest:
                raise ValueError("Restore verification failed.")
        validate_sqlite_snapshot(stage)


def pg_environment(dsn):
    from psycopg.conninfo import conninfo_to_dict
    names = {"host": "PGHOST", "port": "PGPORT", "dbname": "PGDATABASE", "user": "PGUSER",
             "password": "PGPASSWORD", "sslmode": "PGSSLMODE", "sslrootcert": "PGSSLROOTCERT"}
    args = conninfo_to_dict(dsn)
    if set(args) - names.keys() or not all(args.get(key) for key in ("host", "dbname", "user")):
        raise ValueError("Backup DSN requires explicit host, database and user, and supported libpq options.")
    return {"PATH": os.defpath, **{names[k]: v for k,v in args.items()}}


def pg_command(bin_dir, command, dsn, arguments):
    process = subprocess.run([str(Path(bin_dir).resolve() / command), "--no-password", *arguments],
                             env=pg_environment(dsn), capture_output=True, timeout=600)
    if process.returncode:
        raise ValueError(f"{command} failed with status {process.returncode}.")


def backup_postgres(dsn, destination, bin_dir, *, attachments=None):
    import psycopg
    destination = Path(destination).absolute()
    with new_target(destination) as stage, psycopg.connect(dsn) as con:
        con.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
        con.execute("SET LOCAL row_security=off")
        token = con.execute("SELECT pg_export_snapshot()").fetchone()[0]
        service = con.execute("SELECT service FROM public.livestock_migration WHERE version=1").fetchone()
        if not service:
            raise ValueError("The service migration receipt is missing.")
        files = []
        if service[0] == "herd":
            for ident,raw in con.execute("SELECT id,result_json FROM public.core_facts WHERE kind='attachments'"):
                if not attachments or str(UUID(ident)) != ident:
                    raise ValueError("Core attachments require the explicit private media directory.")
                folder = Path(attachments).absolute()
                if folder.is_symlink() or destination.resolve().is_relative_to(folder.resolve()):
                    raise ValueError("Invalid media or snapshot location.")
                meta = json.loads(raw)
                target = stage/"attachments"/ident
                copy_file(folder/ident,target)
                if target.stat().st_size != meta["size_bytes"] or checksum(target) != meta["sha256"]:
                    raise ValueError("Attachment differs from its committed database fact.")
                files.append(target)
        dump = stage / "service.dump"
        pg_command(bin_dir, "pg_dump", dsn, ["--format=custom", "--snapshot", token,"--file", str(dump)])
        dump.chmod(0o600)
        entries = write_manifest(stage, "postgres", [dump,*files])
    return entries


PG_RESTORE_GUARD = """
SELECT pg_catalog.pg_advisory_xact_lock(672150032);
DO $livestock_restore_guard$
BEGIN
    IF EXISTS(SELECT FROM pg_catalog.pg_namespace WHERE left(nspname,3)<>'pg_'
              AND nspname NOT IN ('information_schema','public')) OR
       EXISTS(SELECT FROM pg_catalog.pg_class WHERE relnamespace='public'::regnamespace) OR
       EXISTS(SELECT FROM pg_catalog.pg_proc WHERE pronamespace='public'::regnamespace) OR
       EXISTS(SELECT FROM pg_catalog.pg_type WHERE typnamespace='public'::regnamespace) THEN
        RAISE EXCEPTION 'PostgreSQL restore requires an empty, separately provisioned database.';
    END IF;
END
$livestock_restore_guard$;
"""


PG_RESTORE_MEDIA_CHECK = """
SET LOCAL row_security=off;
DO $livestock_restore_media$
DECLARE
    service_name text;
BEGIN
    SELECT service INTO service_name FROM public.livestock_migration WHERE version=1;
    IF service_name IS NULL THEN
        RAISE EXCEPTION 'The restored service migration receipt is missing.';
    END IF;
    IF service_name='herd' THEN
        IF EXISTS(
            SELECT 1 FROM (
                SELECT id,result_json::jsonb AS metadata FROM public.core_facts WHERE kind='attachments'
            ) AS fact LEFT JOIN pg_temp.livestock_restore_media AS media ON media.id=fact.id
            WHERE fact.id::uuid::text<>fact.id
               OR jsonb_typeof(fact.metadata) IS DISTINCT FROM 'object'
               OR fact.metadata->>'id' IS DISTINCT FROM fact.id
               OR jsonb_typeof(fact.metadata->'size_bytes') IS DISTINCT FROM 'number'
               OR (fact.metadata->>'size_bytes') !~ '^[1-9][0-9]*$'
               OR jsonb_typeof(fact.metadata->'sha256') IS DISTINCT FROM 'string'
               OR (fact.metadata->>'sha256') !~ '^[0-9a-f]{64}$'
               OR media.id IS NULL
               OR (fact.metadata->>'size_bytes')::numeric IS DISTINCT FROM media.size_bytes::numeric
               OR fact.metadata->>'sha256' IS DISTINCT FROM media.sha256
        ) OR EXISTS(
            SELECT 1 FROM pg_temp.livestock_restore_media AS media
            WHERE NOT EXISTS(SELECT FROM public.core_facts AS fact
                             WHERE fact.kind='attachments' AND fact.id=media.id)
        ) THEN
            RAISE EXCEPTION 'Restored attachments differ from committed Core metadata.';
        END IF;
    ELSIF EXISTS(SELECT FROM pg_temp.livestock_restore_media) THEN
        RAISE EXCEPTION 'A non-Core service snapshot cannot contain Core attachments.';
    END IF;
END
$livestock_restore_media$;
"""


def restore_postgres(dsn, source, bin_dir, *, attachments=None):
    from psycopg import sql
    source = Path(source).resolve(strict=True)
    for command in ("pg_restore", "psql"):
        executable = Path(bin_dir).resolve() / command
        if not executable.is_file() or not os.access(executable, os.X_OK):
            raise ValueError(f"PostgreSQL restore requires executable {command} in the supplied bin directory.")
    entries = validated_manifest(source, "postgres")
    if "service.dump" not in entries:
        raise ValueError("PostgreSQL backup lacks its dump.")
    media = [name for name in entries if name.startswith("attachments/")]
    if media and not attachments:
        raise ValueError("Restore requires a new private media directory.")
    directory = Path(attachments).absolute() if attachments else None
    if directory and directory.resolve().is_relative_to(source):
        raise ValueError("Restored attachments must be outside the snapshot.")
    # Media is staged privately, then published complete before the database
    # transaction, so committed Core facts never reference an unpublished file.
    # A rejected transaction removes the published media directory again.
    captured_media = []
    if directory:
        with new_target(directory) as stage:
            for name in media:
                target = stage / Path(name).name
                copy_file(source/name,target)
                actual_hash = checksum(target)
                if actual_hash != entries[name]:
                    raise ValueError("Restored attachment checksum failed.")
                captured_media.append((target.name, target.stat().st_size, actual_hash))
    try:
        # Render only: pg_restore must not connect, start a transaction or commit.
        # One psql transaction owns the empty-target lock, DDL/data and media check.
        # ON_ERROR_STOP rolls that transaction back before the media is removed.
        with tempfile.TemporaryDirectory(prefix="livestock-pg-restore-") as temporary:
            private = Path(temporary)
            dump_sql, guard_sql, verify_sql = (private/name for name in ("restore.sql", "guard.sql", "verify.sql"))
            dump_sql.touch(mode=0o600)
            pg_command(bin_dir, "pg_restore", dsn, ["--exit-on-error", "--file", str(dump_sql),
                                                   str(source / "service.dump")])
            check = "CREATE TEMP TABLE livestock_restore_media(id text PRIMARY KEY, size_bytes bigint, sha256 text) ON COMMIT DROP;\n"
            if captured_media:
                values = sql.SQL(",").join(sql.SQL("({},{},{})").format(*(sql.Literal(value) for value in row))
                                           for row in captured_media)
                check += sql.SQL("INSERT INTO pg_temp.livestock_restore_media VALUES {};\n").format(values).as_string()
            for path, content in ((guard_sql, PG_RESTORE_GUARD), (verify_sql, check + PG_RESTORE_MEDIA_CHECK)):
                descriptor = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
                with os.fdopen(descriptor, "w") as stream:
                    stream.write(content)
            pg_command(bin_dir, "psql", dsn, ["-X", "--single-transaction", "--set=ON_ERROR_STOP=1",
                "--file", str(guard_sql), "--file", str(dump_sql), "--file", str(verify_sql)])
    except BaseException:
        if directory:
            shutil.rmtree(directory, ignore_errors=True)
        raise


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    for command in ("backup", "restore"):
        p = commands.add_parser(command)
        p.add_argument("source", type=Path)
        p.add_argument("destination", type=Path)
    for command in ("pg-backup", "pg-restore"):
        p = commands.add_parser(command)
        p.add_argument("--dsn-file", type=Path, required=True)
        p.add_argument("--bin-dir", type=Path, required=True)
        p.add_argument("snapshot", type=Path)
        p.add_argument("--attachments",type=Path)
    args = parser.parse_args()
    if args.command.startswith("pg-"):
        function = backup_postgres if args.command == "pg-backup" else restore_postgres
        from runtime import read_private_dsn
        function(read_private_dsn(args.dsn_file), args.snapshot, args.bin_dir,attachments=args.attachments)
    else:
        (backup_sqlite if args.command == "backup" else restore_sqlite)(args.source, args.destination)


if __name__ == "__main__":
    main()
