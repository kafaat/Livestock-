"""Owner migrations and restricted runtime connections for explicitly ported schemas."""
from functools import lru_cache
import hashlib
import json
from pathlib import Path
import re
import sqlite3

import psycopg
from psycopg import sql


ROOT = Path(__file__).resolve().parents[1] / "deployment/postgres"
SERVICES = {"adapter","access", "herd", "operations", "economics", "tracking"}
METADATA = {"adapter":"adapter_meta","access": "access_schema","herd": "herd_meta", "operations": "operations_schema", "economics": "economics_schema",
            "tracking": "tracking_meta"}
POLICY = """tenant_id = NULLIF(current_setting('livestock.tenant_id', true),'')
            AND farm_id = NULLIF(current_setting('livestock.farm_id', true),'')"""
ROLE_CHECK = """SELECT rolcanlogin AND NOT (rolsuper OR rolbypassrls OR rolcreaterole OR
    rolcreatedb OR rolreplication OR EXISTS(SELECT FROM pg_auth_members WHERE member=r.oid)
    OR EXISTS(SELECT FROM pg_database WHERE datname=current_database() AND datdba=r.oid)
    OR EXISTS(SELECT FROM pg_class WHERE relnamespace='public'::regnamespace AND relowner=r.oid))
    FROM pg_roles r WHERE rolname=%s"""
RUNTIME_GRANTS = """SELECT NOT (
    has_schema_privilege(current_user,'public','CREATE') OR
    has_database_privilege(current_user,current_database(),'CREATE') OR
    has_database_privilege(current_user,current_database(),'TEMP'))"""
CATALOG = (
    """SELECT nspname,pg_get_userbyid(nspowner),a.grantee::regrole::text,privilege_type,is_grantable
       FROM pg_namespace CROSS JOIN LATERAL aclexplode(COALESCE(nspacl,acldefault('n',nspowner))) a
       WHERE left(nspname,3)<>'pg_' AND nspname<>'information_schema' ORDER BY 1,3,4""",
    """SELECT pg_get_userbyid(datdba),a.grantee::regrole::text,privilege_type,is_grantable
       FROM pg_database CROSS JOIN LATERAL aclexplode(COALESCE(datacl,acldefault('d',datdba))) a
       WHERE datname=current_database() ORDER BY 2,3""",
    """SELECT c.relname,c.relkind,c.relrowsecurity,c.relforcerowsecurity,pg_get_userbyid(c.relowner),
       COALESCE(c.relacl::text,''),c.relpersistence FROM pg_class c
       WHERE c.relnamespace='public'::regnamespace ORDER BY 1""",
    """SELECT c.relname,a.attname,format_type(a.atttypid,a.atttypmod),a.attnotnull,
       pg_get_expr(d.adbin,d.adrelid),a.attidentity,a.attgenerated
       FROM pg_attribute a JOIN pg_class c ON c.oid=a.attrelid LEFT JOIN pg_attrdef d
       ON d.adrelid=a.attrelid AND d.adnum=a.attnum WHERE a.attnum>0 AND NOT a.attisdropped
       AND c.relnamespace='public'::regnamespace ORDER BY 1,a.attnum""",
    """SELECT conrelid::regclass::text,conname,pg_get_constraintdef(oid),convalidated FROM pg_constraint
       WHERE connamespace='public'::regnamespace ORDER BY 1,2""",
    """SELECT tablename,indexname,indexdef FROM pg_indexes WHERE schemaname='public' ORDER BY 1,2""",
    """SELECT tablename,policyname,permissive,roles::text,cmd,qual,with_check FROM pg_policies
       WHERE schemaname='public' ORDER BY 1,2""",
    """SELECT c.relname,t.tgname,t.tgenabled,pg_get_triggerdef(t.oid) FROM pg_trigger t JOIN pg_class c
       ON c.oid=t.tgrelid WHERE c.relnamespace='public'::regnamespace AND NOT t.tgisinternal ORDER BY 1,2""",
    """SELECT proname,pg_get_functiondef(oid) FROM pg_proc WHERE pronamespace='public'::regnamespace ORDER BY 1""",
)


def sha(value):
    return hashlib.sha256(value.encode()).hexdigest()


def catalog_hash(con):
    rows = [con.execute(query).fetchall() for query in CATALOG]
    return sha(json.dumps(rows, separators=(",", ":"), default=str))


def bundle(service):
    if service not in SERVICES or not (ROOT / (service+".sql")).is_file():
        raise ValueError("This service has no qualified PostgreSQL migration.")
    script = (ROOT / (service+".sql")).read_text()
    match = re.fullmatch("-- Declared service schema SHA256 ([a-f0-9]{64})",script.splitlines()[0])
    if not match:
        raise ValueError("Invalid PostgreSQL migration header.")
    return script, match[1]


def verify_schema(dsn, declared_sql):
    try:
        with psycopg.connect(dsn, connect_timeout=5) as con:
            con.execute("SET LOCAL search_path = public, pg_catalog")
            row = con.execute("SELECT service,declared_hash,sql_hash,catalog_hash,app_role FROM public.livestock_migration WHERE version=1").fetchone()
            if not row:
                raise sqlite3.DatabaseError("Service migration is missing.")
            service, declared, sql_hash, expected, role = row
            script, source_hash = bundle(service)
            user = con.execute("SELECT current_user").fetchone()[0]
            role_ok = con.execute(ROLE_CHECK,(user,)).fetchone()[0]
            if (not role_ok or not con.execute(RUNTIME_GRANTS).fetchone()[0] or user != role or sha(declared_sql) != declared or declared != source_hash
                    or sha(script) != sql_hash or catalog_hash(con) != expected):
                raise sqlite3.DatabaseError("PostgreSQL role, schema or migration differs from the declared service.")
    except (ValueError,psycopg.Error) as exc:
        raise sqlite3.DatabaseError("Service migration or PostgreSQL readiness failed.") from exc


class Row(dict):
    def __getitem__(self,key):
        return tuple(self.values())[key] if isinstance(key,int) else super().__getitem__(key)


def row_factory(cursor):
    columns = tuple(column.name for column in cursor.description) if cursor.description else ()
    return lambda values: Row(zip(columns, values))


# Only parameter markers change. Never guess SQLite-specific DML semantics.
# Unported functions, PRAGMAs, DDL, named binds, or multi-statements fail closed.
@lru_cache(maxsize=1024)
def bound_query(query):
    access_statements = {
        "INSERT OR IGNORE INTO tenants(id,name) VALUES (?,?)":
            "INSERT INTO tenants(id,name) VALUES (%s,%s) ON CONFLICT(id) DO NOTHING",
        "INSERT OR IGNORE INTO farms(id,tenant_id,name) VALUES(?,?,?)":
            "INSERT INTO farms(id,tenant_id,name) VALUES(%s,%s,%s) ON CONFLICT(id) DO NOTHING",
        "INSERT OR REPLACE INTO login_attempts VALUES(?,?,?)":
            "INSERT INTO login_attempts(username_hash,window_start,failed_count) VALUES(%s,%s,%s) "
            "ON CONFLICT(username_hash) DO UPDATE SET window_start=excluded.window_start,failed_count=excluded.failed_count",
    }
    if query in access_statements:
        return access_statements[query]
    if not re.match(r'^\s*(SELECT|UPDATE|INSERT\s+INTO|DELETE\s+FROM)\b',query,re.I):
        raise sqlite3.NotSupportedError("Unsupported repository statement in PostgreSQL mode.")
    segments = re.split(r"('(?:[^']|'')*')",query)
    for i, segment in enumerate(segments):
        if i % 2:
            segments[i] = segment.replace("%","%%")
        else:
            if any(marker in segment for marker in (';', '"', "'", "--","/*","*/","$","%")):
                raise sqlite3.NotSupportedError("Unported SQL expression in PostgreSQL mode.")
            segments[i] = segment.replace("?","%s")
    return "".join(segments)


class RepositoryConnection:
    def __init__(self, raw):
        self.raw = raw

    def execute(self, query, parameters=()):
        try:
            return self.raw.execute(bound_query(query),parameters)
        except psycopg.IntegrityError as exc:
            raise sqlite3.IntegrityError("Repository constraint failed.") from exc
        except psycopg.Error as exc:
            raise sqlite3.DatabaseError("Repository query failed.") from exc

    def lock_scope(self, principal):
        if principal is None:
            self.raw.execute("SELECT pg_advisory_xact_lock(672150033)")
        else:
            token = json.dumps([principal.tenant_id,principal.farm_id],separators=(",",":"))
            self.raw.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s,0))",(token,))

    def close(self):
        self.raw.close()

    def commit(self):
        self.raw.commit()

    def rollback(self):
        self.raw.rollback()


def connect(dsn, *, principal=None):
    con = None
    try:
        con = psycopg.connect(dsn, connect_timeout=5)
        con.execute("SET LOCAL search_path = pg_catalog, public")
        user = con.execute("SELECT current_user").fetchone()[0]
        if not con.execute(ROLE_CHECK,(user,)).fetchone()[0] or not con.execute(RUNTIME_GRANTS).fetchone()[0]:
            raise sqlite3.DatabaseError("Service runtime requires a restricted application role.")
        if principal is not None:
            if not all(isinstance(value,str) and value for value in (principal.tenant_id,principal.farm_id)):
                raise ValueError("Nonempty authenticated tenant and farm are required.")
            con.execute("SELECT set_config('livestock.tenant_id',%s,true), set_config('livestock.farm_id',%s,true)",
                        (principal.tenant_id, principal.farm_id))
        con.row_factory = row_factory
        return RepositoryConnection(con)
    except BaseException as exc:
        if con is not None:
            con.close()
        if isinstance(exc, psycopg.Error):
            raise sqlite3.DatabaseError("Could not establish a restricted PostgreSQL connection.") from exc
        raise
