"""Fresh unprivileged PostgreSQL cluster for source-bound integration checks."""
from contextlib import contextmanager
import os
from pathlib import Path
import secrets
import socket
import subprocess
from urllib.parse import quote


class LocalCluster:
    def __init__(self, port, password):
        self.port = port
        self.password = password
        self._roles = {}

    def _dsn(self, db, user, password):
        return f"postgresql://{quote(user,safe='')}:{quote(password,safe='')}@127.0.0.1:{self.port}/{db}"

    def admin_dsn(self, name):
        return self._dsn(name, "lab_admin", self.password)

    def provision(self, service):
        import psycopg
        from psycopg import sql
        owner, app = service + "_owner", service + "_app"
        owner_secret, app_secret = secrets.token_hex(32), secrets.token_hex(32)
        with psycopg.connect(self.admin_dsn("postgres"), autocommit=True) as con:
            for role, secret in ((owner, owner_secret), (app, app_secret)):
                con.execute(sql.SQL("CREATE ROLE {} LOGIN PASSWORD {} NOSUPERUSER NOCREATEDB NOCREATEROLE NOBYPASSRLS NOINHERIT")
                            .format(sql.Identifier(role), sql.Literal(secret)))
            con.execute(sql.SQL("CREATE DATABASE {} OWNER {}").format(sql.Identifier(service), sql.Identifier(owner)))
        self._roles[service] = (owner, app, owner_secret, app_secret)
        return self._dsn(service,owner,owner_secret), self._dsn(service,app,app_secret), app

    def clone_target(self, service):
        import psycopg
        from psycopg import sql
        owner, app, _, app_secret = self._roles[service]
        target = service + "_restored"
        with psycopg.connect(self.admin_dsn("postgres"), autocommit=True) as con:
            con.execute(sql.SQL("CREATE DATABASE {} OWNER {}").format(sql.Identifier(target), sql.Identifier(owner)))
            con.execute(sql.SQL("REVOKE ALL ON DATABASE {} FROM PUBLIC").format(sql.Identifier(target)))
            con.execute(sql.SQL("GRANT CONNECT ON DATABASE {} TO {}").format(sql.Identifier(target), sql.Identifier(app)))
        return self.admin_dsn(target), self._dsn(target,app,app_secret)


@contextmanager
def native_cluster(bin_dir, root):
    root, bin_dir = Path(root).resolve(), Path(bin_dir).resolve()
    if os.getuid() == 0:
        raise ValueError("The native cluster requires a real non-root OS user.")
    data = root/"pgdata"
    if data.exists():
        raise ValueError("Fresh cluster requires a new PGDATA.")
    password = secrets.token_hex(32)
    password_file = root/"init-password"
    fd = os.open(password_file, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    with os.fdopen(fd,"w") as stream:
        stream.write(password+"\n")
    env = {"PATH":os.defpath, "LC_ALL":"C", "TZ":"UTC"}
    try:
        subprocess.run([bin_dir/"initdb","-D",data,"-U","lab_admin","--pwfile",password_file,
                        "--auth=scram-sha-256","--encoding=UTF8","--no-locale"], check=True,
                       stdout=subprocess.DEVNULL, env=env, timeout=60)
    finally:
        password_file.unlink()
    with socket.socket() as probe:
        probe.bind(("127.0.0.1",0))
        port = probe.getsockname()[1]
    # pg_ctl -o is shell text. Write typed data to the task-owned configuration instead.
    with (data/"postgresql.conf").open("a") as out:
        out.write(f"\nlisten_addresses = '127.0.0.1'\nport = {port}\n"
                  "unix_socket_directories = ''\n")
    try:
        subprocess.run([bin_dir/"pg_ctl","-D",data,"-l",root/"postgres.log","-w","-t","20","start"],
                       check=True, stdout=subprocess.DEVNULL, timeout=25, env=env)
        yield LocalCluster(port,password)
    finally:
        if (data/"postmaster.pid").exists():
            subprocess.run([bin_dir/"pg_ctl","-D",data,"-w","-t","20","-m","fast","stop"],
                           check=True, stdout=subprocess.DEVNULL, timeout=25, env=env)


def main():
    import argparse
    import sys
    p=argparse.ArgumentParser(description=__doc__)
    import shutil
    p.add_argument("--pg-bin",type=Path,default=os.environ.get("LIVESTOCK_PG_BIN"),
                   help="PostgreSQL binaries, or supply LIVESTOCK_PG_BIN / pg_ctl on PATH")
    p.add_argument("--chromium-bin",type=Path,default=os.environ.get("CHROMIUM_BIN"))
    p.add_argument("--browser",action="store_true",help="Include the genuine Chromium/IndexedDB tests")
    args=p.parse_args()
    pg_bin=args.pg_bin or (Path(shutil.which("pg_ctl")).parent if shutil.which("pg_ctl") else None)
    if not pg_bin:
        p.error("Supply --pg-bin or LIVESTOCK_PG_BIN, or put pg_ctl on PATH.")
    env={**os.environ,"LIVESTOCK_PG_BIN":str(pg_bin.resolve())}
    modules=["tests.test_postgres_v6","tests.test_runtime_v6","tests.test_backup_v6"]
    if args.browser:
        browser=args.chromium_bin or shutil.which("chromium") or shutil.which("google-chrome")
        if not browser:
            p.error("Supply --chromium-bin or CHROMIUM_BIN, or place Chromium on PATH.")
        env["CHROMIUM_BIN"]=str(Path(browser).absolute())
        modules.append("tests.test_browser_queue_v6")
    return subprocess.call([sys.executable,"-B","-m","unittest","-v",*modules],env=env,
                           cwd=Path(__file__).resolve().parents[1])


if __name__ == "__main__":
    raise SystemExit(main())
