"""Explicit local administration and owned loopback process supervision."""

from __future__ import annotations

import argparse
from contextlib import closing, contextmanager
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import secrets
import signal
import socket
import sqlite3
import stat
import subprocess
import sys
import tempfile
import threading
import time
from urllib.error import URLError
from urllib.request import ProxyHandler, Request, build_opener

from runtime import DEFAULT_PORTS, EVENT_KEYS, RuntimeSettings, read_private_dsn
from tools.backup_restore import state_lock


class SafeArgumentParser(argparse.ArgumentParser):
    def __init__(self, *args, **kwargs):
        kwargs["allow_abbrev"] = False
        super().__init__(*args, **kwargs)

    def error(self, message):
        # Do not echo unsupported arguments: they might contain a mistakenly
        # supplied password value. The supported interface accepts a file only.
        self.print_usage(sys.stderr)
        self.exit(2, "Invalid or missing arguments. Use --help; passwords require --password-file.\n")



def python_command():
    """The interpreter for supervised children; keeps -B so a test run never writes bytecode into the source."""
    return [sys.executable, *(["-B"] if sys.flags.dont_write_bytecode else [])]

def read_password_file(path: str | Path) -> str:
    selected = Path(path).expanduser()
    descriptor = os.open(selected, os.O_RDONLY | os.O_NONBLOCK)
    with os.fdopen(descriptor, "rb") as handle:
        if not stat.S_ISREG(os.fstat(handle.fileno()).st_mode):
            raise ValueError("Password source must be a regular file.")
        raw = handle.read(4097)
    if len(raw) > 4096:
        raise ValueError("Password file exceeds the supported size.")
    try:
        value = raw.decode("utf-8")
    except UnicodeDecodeError:
        raise ValueError("Password file must contain UTF-8 text.") from None
    if value.endswith("\r\n"):
        value = value[:-2]
    elif value.endswith("\n"):
        value = value[:-1]
    if "\n" in value or "\r" in value or "\x00" in value or not 12 <= len(value) <= 128:
        raise ValueError("Password file must contain one password of 12..128 characters, optionally followed by one newline.")
    return value


@contextmanager
def administrative_lock(db_path: Path):
    """Serialize local CLI administration without holding a SQLite write lock."""
    import fcntl
    db_path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    descriptor = os.open(str(db_path) + ".admin.lock", os.O_CREAT | os.O_RDWR, 0o600)
    try:
        fcntl.flock(descriptor, fcntl.LOCK_EX)
        yield
    finally:
        fcntl.flock(descriptor, fcntl.LOCK_UN)
        os.close(descriptor)


@contextmanager
def identity_database(args):
    from common.db import Database
    if args.owner_dsn_file:
        from tools.pg_migrate import identity_maintenance
        with identity_maintenance(read_private_dsn(args.owner_dsn_file)) as database:
            yield None,database
        return
    if not args.db or args.db == ":memory:" or "://" in args.db:
        raise ValueError("Administration requires a local SQLite path or --owner-dsn-file.")
    path=Path(args.db).expanduser().resolve()
    if args.command=="oidc-link" and not path.is_file():
        raise ValueError("Identity linking needs an existing account store.")
    with administrative_lock(path):
        yield path,Database(path)


def read_scopes(path):
    from common.outbox import read_scopes as load_authorized_scopes
    return [{"tenant_id":tenant,"farm_id":farm} for tenant,farm in load_authorized_scopes(path)]


def publish_scope(path, scope=None):
    """Update an owner-managed registry atomically, retaining other provisioned farms."""
    folder=path.parent
    folder.mkdir(mode=0o700,parents=True,exist_ok=True)
    if folder.is_symlink() or folder.stat().st_mode & 0o077:
        raise ValueError("Use a dedicated private directory for outbox scopes.")
    with administrative_lock(path):
        present=path.exists() or path.is_symlink()
        values=read_scopes(path) if present else []
        if scope is not None and scope not in values:
            values.append(scope)
        elif present:
            return
        with tempfile.NamedTemporaryFile(dir=folder,mode="w",delete=False) as out:
            temporary=Path(out.name)
            try:
                json.dump(values,out,separators=(",",":"))
                out.flush()
                os.fsync(out.fileno())
                read_scopes(temporary)
                os.replace(temporary,path)
            finally:
                temporary.unlink(missing_ok=True)
        fd=os.open(folder,os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)


def registry_path(args, db_path):
    if args.outbox_scopes_file:
        return args.outbox_scopes_file.absolute()
    if os.environ.get("LIVESTOCK_OUTBOX_SCOPES_FILE"):
        read_scopes(Path(os.environ["LIVESTOCK_OUTBOX_SCOPES_FILE"]))
        return None
    parent=db_path.parent if db_path else args.owner_dsn_file.resolve().parent
    return parent/"relay-scopes"/"scopes.json"


def administer(args) -> dict:
    from common.db import Database
    from services.access.app import SCHEMA, provision

    password = read_password_file(args.password_file)
    with identity_database(args) as (db_path,database):
        registry=registry_path(args,db_path)
        if registry:
            publish_scope(registry)
        database.initialize(SCHEMA)
        with closing(database.connect()) as connection:
            existing_count = connection.execute("SELECT COUNT(*) FROM users").fetchone()[0]
            if args.command == "bootstrap":
                if existing_count:
                    raise ValueError("Account store already contains users. Bootstrap refused; use explicit provision for an existing farm.")
                options = {
                    "tenant_name": args.tenant_name, "farm_name": args.farm_name,
                    "role": "owner", "display_name": args.display_name or "مالك المزرعة",
                }
            else:
                if not existing_count:
                    raise ValueError("Account store has no initial owner. Run bootstrap first.")
                scope = connection.execute(
                    "SELECT f.name AS farm_name, t.name AS tenant_name FROM farms f "
                    "JOIN tenants t ON t.id = f.tenant_id WHERE f.id = ? AND f.tenant_id = ?",
                    (args.farm_id, args.tenant_id),
                ).fetchone()
                if scope is None:
                    raise ValueError("Provision requires an existing farm in the specified tenant.")
                options = {
                    "tenant_id": args.tenant_id, "farm_id": args.farm_id,
                    "tenant_name": scope["tenant_name"], "farm_name": scope["farm_name"],
                    "role": args.role, "display_name": args.display_name,
                }
        try:
            created = provision(db_path, username=args.username, password=password, database=database, **options)
        except sqlite3.IntegrityError:
            raise ValueError("Account could not be created; check whether its username already exists.") from None
        if registry:
            try:
                publish_scope(registry,{key:created[key] for key in ("tenant_id","farm_id")})
            except (OSError,ValueError) as error:
                raise RuntimeError("Account created. Register its verified tenant/farm with cli relay-scope.") from error
    return {key: created[key] for key in ("actor_id", "tenant_id", "farm_id")}


def _positive_port(value: str) -> int:
    if not value.isdecimal() or not 1 <= int(value) <= 65535:
        raise argparse.ArgumentTypeError("Port must be from 1 to 65535.")
    return int(value)


def _positive_seconds(value: str) -> float:
    try:
        seconds = float(value)
    except ValueError:
        raise argparse.ArgumentTypeError("Duration must be a finite positive number.") from None
    if not 0 < seconds <= 86400:
        raise argparse.ArgumentTypeError("Duration must be positive and no more than 86400 seconds.")
    return seconds


def _check_loopback_ports(ports: dict[str, int]) -> None:
    if len(set(ports.values())) != len(ports):
        raise ValueError("Each service must have a distinct local port.")
    sockets = []
    try:
        for port in ports.values():
            probe = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            sockets.append(probe)
            # Match Uvicorn's TCP reuse policy: TIME_WAIT from a stopped owned
            # server must not prevent an immediate restart. Listening also
            # verifies exclusivity against an existing listener; SO_REUSEPORT
            # is deliberately not enabled.
            probe.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            probe.bind(("127.0.0.1", port))
            probe.listen(1)
    except OSError:
        raise ValueError("A requested loopback port is unavailable; no existing process was changed.") from None
    finally:
        for probe in sockets:
            probe.close()


def _stop_owned(processes: dict[str, subprocess.Popen]) -> dict[str, int | None]:
    """Signal only process groups created by this invocation."""
    for process in processes.values():
        if process.poll() is None:
            try:
                os.killpg(process.pid, signal.SIGTERM)
            except ProcessLookupError:
                pass
    deadline = time.monotonic() + 8
    for process in processes.values():
        try:
            process.wait(timeout=max(0.01, deadline - time.monotonic()))
        except subprocess.TimeoutExpired:
            try:
                os.killpg(process.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            process.wait(timeout=3)
    return {service: process.returncode for service, process in processes.items()}


def event_key_paths(state_dir):
    key_dir = state_dir / "event-keys"
    key_dir.mkdir(mode=0o700, exist_ok=True)
    if key_dir.is_symlink() or key_dir.stat().st_mode & 0o077:
        raise ValueError("The event key directory must be private.")
    result = {}
    key_hashes = set()
    for owner, variable in EVENT_KEYS.items():
        provided = os.environ.get(variable)
        if provided:
            key_path = Path(provided).resolve(strict=True)
        else:
            key_path = key_dir / (owner + ".key")
            if not key_path.exists():
                descriptor = os.open(key_path, os.O_CREAT | os.O_EXCL | os.O_WRONLY | os.O_NOFOLLOW, 0o600)
                with os.fdopen(descriptor, "w") as stream:
                    stream.write(secrets.token_hex(32) + "\n")
        if key_path.is_symlink() or not key_path.is_file() or key_path.stat().st_mode & 0o077:
            raise ValueError("An event key file must be regular and private.")
        fd = os.open(key_path,os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW)
        with os.fdopen(fd,"rb") as stream:
            raw=stream.read(4097).rstrip(b"\r\n")
        digest=hashlib.sha256(raw).digest()
        if not 32<=len(raw)<=4096 or digest in key_hashes:
            raise ValueError("Producer event keys must contain distinct private values of 32–4096 bytes.")
        key_hashes.add(digest)
        result[variable] = str(key_path)
    return result


def serve(args) -> int:
    state = Path(args.state_dir).expanduser().resolve()
    state.mkdir(parents=True, mode=0o700, exist_ok=True)
    with state_lock(state):
        return _serve_locked(args)


def service_dsn_files(directory, names):
    if directory is None:
        return {}
    from psycopg.conninfo import conninfo_to_dict
    directory=Path(directory).expanduser().resolve(strict=True)
    databases,roles,files=set(),set(),{}
    for name in names:
        if name == "web":
            continue
        path = directory / (name+".dsn")
        params = conninfo_to_dict(read_private_dsn(path))
        if not all(params.get(key) for key in ("host","dbname","user")):
            raise ValueError("Service DSNs require an explicit host, database and application role.")
        host = (params["host"],params.get("port","5432"))
        database,role = (*host,params["dbname"]),(*host,params["user"])
        if database in databases or role in roles:
            raise ValueError("Each service needs a separate database and application role.")
        databases.add(database)
        roles.add(role)
        files[name]=str(path)
    return files


def _serve_locked(args) -> int:
    if os.name != "posix":
        raise ValueError("The owned local launcher currently supports POSIX hosts.")
    ports = {service: getattr(args, f"{service}_port") for service in DEFAULT_PORTS}
    if args.profile == "integrated":
        ports["adapter"] = args.adapter_port
    _check_loopback_ports(ports)
    postgres_files = service_dsn_files(args.dsn_dir, ports)
    state_dir = Path(args.state_dir).expanduser().resolve()
    log_root = Path(args.log_dir).expanduser().resolve()
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S.%fZ")
    log_dir = log_root / stamp
    state_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
    log_dir.mkdir(parents=True, exist_ok=False, mode=0o700)
    urls = {service: f"http://127.0.0.1:{port}" for service, port in ports.items()}
    root = Path(__file__).resolve().parent
    keys = event_key_paths(state_dir)
    external_registry=os.environ.get("LIVESTOCK_OUTBOX_SCOPES_FILE")
    registry=Path(external_registry).absolute() if external_registry else state_dir/"relay-scopes"/"scopes.json"
    if external_registry:
        read_scopes(registry)
    else:
        publish_scope(registry)
    # Direct runtime honors UVICORN_* configuration. The owned local launcher
    # deliberately fixes its transport and worker settings to four loopback
    # processes, excluding inherited sockets, TLS or reload options.
    base_environment = {key: os.environ[key] for key in ("PATH","LANG","LC_ALL","TZ") if key in os.environ}
    base_environment.update({
        "ACCESS_URL": urls["access"], "HERD_URL": urls["herd"], "OPERATIONS_URL": urls["operations"],
        "LIVESTOCK_ECONOMICS_URL": urls["economics"], "TRACKING_URL": urls["tracking"],
        "PUBLIC_ORIGIN": urls["web"], "ALLOW_INSECURE_LOCAL": "true", "UVICORN_HOST": "127.0.0.1",
        "UVICORN_RELOAD": "false", "UVICORN_WORKERS": "1", "UVICORN_ACCESS_LOG": "false",
        "PYTHONUNBUFFERED": "1", "PYTHONDONTWRITEBYTECODE": "1",
    })
    processes, handles = {}, []
    root_hash = hashlib.sha256()
    for path in sorted([root/"runtime.py", root/"cli.py", *root.glob("common/*.py"), *root.glob("services/**/*")]):
        if path.is_file() and "__pycache__" not in path.parts:
            root_hash.update(path.relative_to(root).as_posix().encode() + b"\0" + hashlib.sha256(path.read_bytes()).digest())
    stop = threading.Event()
    previous_handlers = {}
    record = {"event": "starting", "services": urls, "source_sha256": root_hash.hexdigest(), "profile": args.profile, "backend": "postgres" if postgres_files else "sqlite", "state_dir": str(state_dir), "log_dir": str(log_dir), "pids": {}}
    metadata = log_dir / "process-state.json"

    def write_record():
        descriptor = os.open(metadata, os.O_CREAT | os.O_TRUNC | os.O_WRONLY, 0o600)
        with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
            json.dump(record, handle, ensure_ascii=False, indent=2)
            handle.write("\n")

    try:
        for signum in (signal.SIGINT, signal.SIGTERM):
            previous_handlers[signum] = signal.signal(signum, lambda *_: stop.set())
        for service in ports:
            environment = base_environment.copy()
            environment.update({"SERVICE": service, "PORT": str(ports[service])})
            if service == "access":
                environment.update({k:v for k,v in os.environ.items() if k.startswith("OIDC_")})
            if service == "adapter":
                environment.update({k:v for k,v in os.environ.items() if k.startswith("SAHOOL_")})
            if service == "herd":
                environment["ATTACHMENT_DIR"] = str(state_dir / "attachments")
            if service in EVENT_KEYS:
                environment["LIVESTOCK_OUTBOX_SCOPES_FILE"] = str(registry)
                variable = EVENT_KEYS[service]
                environment[variable] = keys[variable]
            if service == "economics":
                environment.update(keys)
            if service == "web" and "adapter" in urls:
                environment["ADAPTER_URL"] = urls["adapter"]
            if service == "web":
                environment.pop("DATA_DB", None)
            elif postgres_files:
                environment["DATA_DSN_FILE"] = postgres_files[service]
            else:
                environment["DATA_DB"] = str(state_dir / f"{service}.sqlite3")
            RuntimeSettings.from_env(environment)
            descriptor = os.open(log_dir / f"{service}.log", os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
            handle = os.fdopen(descriptor, "w", encoding="utf-8")
            handles.append(handle)
            process = subprocess.Popen(
                [*python_command(), "-m", "runtime"], cwd=root, env=environment,
                stdin=subprocess.DEVNULL, stdout=handle, stderr=subprocess.STDOUT,
                start_new_session=True,
            )
            processes[service] = process
            record["pids"][service] = process.pid
        write_record()
        opener = build_opener(ProxyHandler({}))
        waiting = set(processes)
        deadline = time.monotonic() + args.ready_timeout
        while waiting:
            if stop.is_set():
                raise RuntimeError("Local startup was interrupted.")
            if time.monotonic() >= deadline:
                raise RuntimeError("Timed out waiting for local service readiness; inspect this run's service logs.")
            for service, process in processes.items():
                if process.poll() is not None:
                    raise RuntimeError(f"Owned {service} process exited before readiness with status {process.returncode}.")
            for service in tuple(waiting):
                try:
                    request = Request(urls[service] + "/health/ready")
                    with opener.open(request, timeout=min(1, max(0.1, deadline - time.monotonic()))) as response:
                        payload = json.load(response)
                        if response.status == 200 and payload.get("status") == "ready":
                            waiting.remove(service)
                except (URLError, OSError, ValueError):
                    pass
            if waiting:
                stop.wait(0.1)
        record.update({"event": "ready", "ready_at": datetime.now(timezone.utc).isoformat()})
        if any(process.poll() is not None for process in processes.values()):
            raise RuntimeError("An owned service exited during the readiness check.")
        write_record()
        print(json.dumps(record, ensure_ascii=False), flush=True)
        finish_at = None if args.duration is None else time.monotonic() + args.duration
        while not stop.is_set() and (finish_at is None or time.monotonic() < finish_at):
            for service, process in processes.items():
                if process.poll() is not None:
                    raise RuntimeError(f"Owned {service} process exited unexpectedly with status {process.returncode}.")
            stop.wait(0.1)
        return 0
    finally:
        record.update({"event": "stopped", "stopped_at": datetime.now(timezone.utc).isoformat(), "exit_codes": _stop_owned(processes)})
        for handle in handles:
            handle.close()
        write_record()
        for signum, previous in previous_handlers.items():
            signal.signal(signum, previous)
        print(json.dumps(record, ensure_ascii=False), flush=True)


def parser() -> argparse.ArgumentParser:
    result = SafeArgumentParser(description="Explicit account administration and owned local service processes.")
    commands = result.add_subparsers(dest="command", required=True, parser_class=SafeArgumentParser)
    migrate = commands.add_parser("migrate-sqlite")
    migrate.add_argument("--service", choices=("access","herd","operations"), required=True)
    migrate.add_argument("--source", type=Path, required=True)
    migrate.add_argument("--destination", type=Path, required=True)
    relay = commands.add_parser("relay-scope")
    dest=relay.add_mutually_exclusive_group(required=True)
    dest.add_argument("--db")
    dest.add_argument("--owner-dsn-file",type=Path)
    relay.add_argument("--tenant-id",required=True)
    relay.add_argument("--farm-id",required=True)
    relay.add_argument("--outbox-scopes-file",type=Path,required=True)
    link = commands.add_parser("oidc-link")
    target = link.add_mutually_exclusive_group(required=True)
    target.add_argument("--db")
    target.add_argument("--owner-dsn-file",type=Path)
    for option in ("issuer","subject","user-id"):
        link.add_argument("--"+option, required=True)
    keys = commands.add_parser("event-keys")
    keys.add_argument("--state-dir", type=Path, required=True)
    from common.permissions import ROLE_PERMISSIONS
    for command in ("bootstrap", "provision"):
        sub = commands.add_parser(command)
        target = sub.add_mutually_exclusive_group(required=True)
        target.add_argument("--db")
        target.add_argument("--owner-dsn-file",type=Path)
        sub.add_argument("--outbox-scopes-file",type=Path)
        sub.add_argument("--username", required=True)
        sub.add_argument("--password-file", required=True)
        sub.add_argument("--display-name", required=(command == "provision"))
        if command == "bootstrap":
            sub.add_argument("--tenant-name", required=True)
            sub.add_argument("--farm-name", required=True)
        else:
            sub.add_argument("--tenant-id", required=True)
            sub.add_argument("--farm-id", required=True)
            sub.add_argument("--role", required=True, choices=sorted(ROLE_PERMISSIONS))
    local = commands.add_parser("serve")
    local.add_argument("--state-dir", required=True)
    local.add_argument("--dsn-dir",type=Path,help="Directory of private service-specific PostgreSQL connection files.")
    local.add_argument("--log-dir", required=True)
    for service, port in DEFAULT_PORTS.items():
        local.add_argument(f"--{service}-port", type=_positive_port, default=port)
    local.add_argument("--adapter-port", type=_positive_port, default=8006)
    local.add_argument("--profile", choices=("standalone", "integrated", "lab"), default="standalone")
    local.add_argument("--ready-timeout", type=_positive_seconds, default=30.0)
    local.add_argument("--duration", type=_positive_seconds)
    return result


def main(argv: list[str] | None = None) -> int:
    args = parser().parse_args(argv)
    try:
        if args.command in {"bootstrap", "provision"}:
            print(json.dumps(administer(args), ensure_ascii=False))
            return 0
        if args.command == "migrate-sqlite":
            from common.sqlite_migrate import migrate_copy
            print(json.dumps(migrate_copy(args.service,args.source,args.destination),indent=2))
            return 0
        if args.command == "relay-scope":
            with identity_database(args) as (_,database), closing(database.connect()) as con:
                if not con.execute("SELECT id FROM farms WHERE tenant_id=? AND id=?",
                                   (args.tenant_id,args.farm_id)).fetchone():
                    raise ValueError("The farm must exist in the specified tenant.")
                publish_scope(args.outbox_scopes_file.absolute(),{"tenant_id":args.tenant_id,"farm_id":args.farm_id})
            return 0
        if args.command == "oidc-link":
            from services.access.oidc import link_identity
            with identity_database(args) as (path,database):
                print(json.dumps(link_identity(path,issuer=args.issuer,subject=args.subject,
                                               user_id=args.user_id,database=database)))
            return 0
        if args.command == "event-keys":
            state = args.state_dir.expanduser().resolve()
            state.mkdir(mode=0o700,parents=True,exist_ok=True)
            with state_lock(state):
                event_key_paths(state)
                publish_scope(state/"relay-scopes"/"scopes.json")
            return 0
        return serve(args)
    except (OSError, sqlite3.Error, ValueError, RuntimeError) as error:
        print(json.dumps({"error": "LOCAL_COMMAND_FAILED", "message": str(error)}, ensure_ascii=False), file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
