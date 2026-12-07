"""Apply one immutable PostgreSQL migration to a dedicated database as its owner."""
import argparse
from contextlib import contextmanager
import json
from pathlib import Path

import psycopg
from psycopg import sql

from common.postgres import METADATA, POLICY, ROLE_CHECK, SERVICES, bundle, catalog_hash, sha


def migrate(owner_dsn, app_role, service):
    script, source_hash = bundle(service)
    script_hash = sha(script)
    with psycopg.connect(owner_dsn, connect_timeout=5) as con:
        con.execute("SET LOCAL search_path = public, pg_catalog")
        user, db, owner = con.execute("SELECT current_user,datname,pg_get_userbyid(datdba) FROM pg_database WHERE datname=current_database()").fetchone()
        if user != owner or user == app_role:
            raise ValueError("Use the dedicated database owner and a distinct application role.")
        con.execute("SELECT pg_advisory_xact_lock(672150032)")
        valid_role = con.execute(ROLE_CHECK,(app_role,)).fetchone()
        if not valid_role or not valid_role[0]:
            raise ValueError("Runtime role must be unprivileged.")
        if con.execute("SELECT to_regclass('public.livestock_migration')").fetchone()[0]:
            saved = con.execute("SELECT service,declared_hash,sql_hash,catalog_hash,app_role FROM livestock_migration WHERE version=1").fetchone()
            current = catalog_hash(con)
            if saved != (service,source_hash,script_hash,current,app_role):
                raise ValueError("Existing migration has drift. Automatic reapplication refused.")
            return dict(outcome="already_applied",service=service,before=1,after=1,
                        declared_hash=source_hash,sql_hash=script_hash,catalog_hash=current)
        if con.execute("""SELECT EXISTS(SELECT FROM pg_namespace WHERE left(nspname,3)<>'pg_'
                       AND nspname NOT IN ('public','information_schema')) OR
                       EXISTS(SELECT FROM pg_class WHERE relnamespace='public'::regnamespace)
                       OR EXISTS(SELECT FROM pg_proc WHERE pronamespace='public'::regnamespace)""").fetchone()[0]:
            raise ValueError("First migration requires an empty service database.")
        baseline = catalog_hash(con)
        role, database = sql.Identifier(app_role), sql.Identifier(db)
        con.execute(sql.SQL("REVOKE ALL ON DATABASE {} FROM PUBLIC").format(database))
        con.execute(sql.SQL("GRANT CONNECT ON DATABASE {} TO {}").format(database, role))
        con.execute("REVOKE ALL ON SCHEMA public FROM PUBLIC")
        con.execute(sql.SQL("GRANT USAGE ON SCHEMA public TO {}").format(role))
        con.execute("""CREATE FUNCTION livestock_immutable() RETURNS trigger LANGUAGE plpgsql SET search_path=pg_catalog AS $$
                       BEGIN RAISE EXCEPTION 'Immutable service fact' USING ERRCODE='23514'; END; $$""")
        con.execute(script)
        tables = con.execute("""SELECT c.relname, array_agg(a.attname::text) FROM pg_class c JOIN pg_attribute a
             ON c.oid=a.attrelid WHERE c.relkind='r' AND c.relnamespace='public'::regnamespace AND a.attnum>0
             GROUP BY c.relname ORDER BY c.relname""").fetchall()
        for name, columns in tables:
            table = sql.Identifier(name)
            if name == METADATA[service]:
                con.execute(sql.SQL("GRANT SELECT ON {} TO {}").format(table,role))
                continue
            if service == "access":
                identity_grants = {
                    "tenants": "SELECT", "farms": "SELECT", "users":"SELECT",
                    "memberships":"SELECT", "role_profiles":"SELECT", "oidc_links":"SELECT",
                    "sessions":"SELECT, INSERT, UPDATE", "login_attempts":"SELECT, INSERT, UPDATE, DELETE",
                    "oidc_attempts":"SELECT, INSERT, UPDATE, DELETE",
                }
                if name not in identity_grants:
                    raise ValueError("Identity table lacks an explicit runtime grant.")
                con.execute(sql.SQL("GRANT {} ON {} TO {}").format(sql.SQL(identity_grants[name]),table,role))
                continue
            if not {"tenant_id","farm_id"}.issubset(columns):
                raise ValueError("Unscoped business table in PostgreSQL bundle: "+name)
            con.execute(sql.SQL("ALTER TABLE {} ENABLE ROW LEVEL SECURITY").format(table))
            con.execute(sql.SQL("ALTER TABLE {} FORCE ROW LEVEL SECURITY").format(table))
            con.execute(sql.SQL("CREATE POLICY farm_scope ON {} TO {} USING ({}) WITH CHECK ({})").format(
                table,role,sql.SQL(POLICY),sql.SQL(POLICY)))
            con.execute(sql.SQL("GRANT SELECT, INSERT, UPDATE, DELETE ON {} TO {}").format(table,role))
        con.execute("""CREATE TABLE livestock_migration(version integer PRIMARY KEY CHECK(version=1),
              service text NOT NULL, declared_hash text NOT NULL, sql_hash text NOT NULL,
              before_hash text NOT NULL, catalog_hash text NOT NULL, app_role text NOT NULL,
              applied_at timestamptz NOT NULL DEFAULT clock_timestamp())""")
        con.execute(sql.SQL("GRANT SELECT ON livestock_migration TO {}").format(role))
        result = catalog_hash(con)
        con.execute("INSERT INTO livestock_migration(version,service,declared_hash,sql_hash,before_hash,catalog_hash,app_role) VALUES(1,%s,%s,%s,%s,%s,%s)",
                    (service,source_hash,script_hash,baseline,result,app_role))
        return dict(outcome="applied",service=service,before=0,after=1,before_hash=baseline,
                    declared_hash=source_hash,sql_hash=script_hash,catalog_hash=result)


class IdentityMaintenance:
    """Short-lived capability constructed only by the explicit owner CLI."""
    def __init__(self, dsn, declared_hash):
        self._dsn = dsn
        self._declared_hash = declared_hash

    def initialize(self, declared):
        if sha(declared) != self._declared_hash:
            raise ValueError("Access source schema differs from the migrated database.")

    def connect(self):
        from common.postgres import RepositoryConnection, row_factory
        con = psycopg.connect(self._dsn, connect_timeout=5)
        con.execute("SET LOCAL search_path = pg_catalog, public")
        con.row_factory = row_factory
        return RepositoryConnection(con)

    @contextmanager
    def transaction(self):
        con = self.connect()
        try:
            con.lock_scope(None)
            yield con
            con.commit()
        except BaseException:
            con.rollback()
            raise
        finally:
            con.close()


@contextmanager
def identity_maintenance(dsn):
    # This serializes the bootstrap precondition across independent admin CLIs.
    with psycopg.connect(dsn, connect_timeout=5) as gate:
        gate.execute("SELECT pg_advisory_xact_lock(672150034)")
        gate.execute("SET LOCAL search_path = public, pg_catalog")
        if not gate.execute("SELECT datdba=(SELECT oid FROM pg_roles WHERE rolname=current_user) "
                            "FROM pg_database WHERE datname=current_database()").fetchone()[0]:
            raise ValueError("Identity maintenance requires this database's owner.")
        saved = gate.execute("SELECT service,declared_hash,sql_hash,catalog_hash FROM livestock_migration WHERE version=1").fetchone()
        script, declared = bundle("access")
        if saved != ("access",declared,sha(script),catalog_hash(gate)):
            raise ValueError("Identity ownership or migrated Access schema mismatch.")
        yield IdentityMaintenance(dsn,declared)


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--service",required=True,choices=sorted(SERVICES))
    parser.add_argument("--owner-dsn-file",type=Path,required=True)
    parser.add_argument("--app-role",required=True)
    args=parser.parse_args()
    from runtime import read_private_dsn
    print(json.dumps(migrate(read_private_dsn(args.owner_dsn_file),args.app_role,args.service),indent=2))


if __name__ == "__main__":
    main()
