"""Explicit local administration and owned loopback process supervision."""

from __future__ import annotations

import argparse
from contextlib import closing, contextmanager
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import signal
import socket
import sqlite3
import stat
import subprocess
import sys
import threading
import time
from urllib.error import URLError
from urllib.request import ProxyHandler, Request, build_opener

from runtime import DEFAULT_PORTS, RuntimeSettings


class SafeArgumentParser(argparse.ArgumentParser):
    def __init__(self, *args, **kwargs):
        kwargs["allow_abbrev"] = False
        super().__init__(*args, **kwargs)

    def error(self, message):
        # Do not echo unsupported arguments: they might contain a mistakenly
        # supplied password value. The supported interface accepts a file only.
        self.print_usage(sys.stderr)
        self.exit(2, "Invalid or missing arguments. Use --help; passwords require --password-file.\n")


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


def administer(args) -> dict:
    from common.db import Database
    from services.access.app import SCHEMA, provision

    password = read_password_file(args.password_file)
    db_path = Path(args.db).expanduser().resolve()
    if args.db == ":memory:":
        raise ValueError("Administration requires an explicit persistent database file.")
    with administrative_lock(db_path):
        database = Database(db_path)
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
            created = provision(db_path, username=args.username, password=password, **options)
        except sqlite3.IntegrityError:
            raise ValueError("Account could not be created; check whether its username already exists.") from None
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


def serve(args) -> int:
    if os.name != "posix":
        raise ValueError("The owned local launcher currently supports POSIX hosts.")
    ports = {service: getattr(args, f"{service}_port") for service in DEFAULT_PORTS}
    _check_loopback_ports(ports)
    state_dir = Path(args.state_dir).expanduser().resolve()
    log_root = Path(args.log_dir).expanduser().resolve()
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S.%fZ")
    log_dir = log_root / stamp
    state_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
    log_dir.mkdir(parents=True, exist_ok=False, mode=0o700)
    urls = {service: f"http://127.0.0.1:{port}" for service, port in ports.items()}
    root = Path(__file__).resolve().parent
    # Direct runtime honors UVICORN_* configuration. The owned local launcher
    # deliberately fixes its transport and worker settings to four loopback
    # processes, excluding inherited sockets, TLS or reload options.
    base_environment = {key: value for key, value in os.environ.items() if not key.startswith("UVICORN_")}
    base_environment.update({
        "ACCESS_URL": urls["access"], "HERD_URL": urls["herd"], "OPERATIONS_URL": urls["operations"],
        "PUBLIC_ORIGIN": urls["web"], "ALLOW_INSECURE_LOCAL": "true", "UVICORN_HOST": "127.0.0.1",
        "UVICORN_RELOAD": "false", "UVICORN_WORKERS": "1", "UVICORN_ACCESS_LOG": "false",
        "PYTHONUNBUFFERED": "1", "PYTHONDONTWRITEBYTECODE": "1",
    })
    processes, handles = {}, []
    stop = threading.Event()
    previous_handlers = {}
    record = {"event": "starting", "services": urls, "state_dir": str(state_dir), "log_dir": str(log_dir), "pids": {}}
    metadata = log_dir / "process-state.json"

    def write_record():
        descriptor = os.open(metadata, os.O_CREAT | os.O_TRUNC | os.O_WRONLY, 0o600)
        with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
            json.dump(record, handle, ensure_ascii=False, indent=2)
            handle.write("\n")

    try:
        for signum in (signal.SIGINT, signal.SIGTERM):
            previous_handlers[signum] = signal.signal(signum, lambda *_: stop.set())
        for service in DEFAULT_PORTS:
            environment = base_environment.copy()
            environment.update({"SERVICE": service, "PORT": str(ports[service])})
            if service == "web":
                environment.pop("DATA_DB", None)
            else:
                environment["DATA_DB"] = str(state_dir / f"{service}.sqlite3")
            RuntimeSettings.from_env(environment)
            descriptor = os.open(log_dir / f"{service}.log", os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
            handle = os.fdopen(descriptor, "w", encoding="utf-8")
            handles.append(handle)
            process = subprocess.Popen(
                [sys.executable, "-m", "runtime"], cwd=root, env=environment,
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
    for command in ("bootstrap", "provision"):
        sub = commands.add_parser(command)
        sub.add_argument("--db", required=True)
        sub.add_argument("--username", required=True)
        sub.add_argument("--password-file", required=True)
        sub.add_argument("--display-name", required=(command == "provision"))
        if command == "bootstrap":
            sub.add_argument("--tenant-name", required=True)
            sub.add_argument("--farm-name", required=True)
        else:
            sub.add_argument("--tenant-id", required=True)
            sub.add_argument("--farm-id", required=True)
            sub.add_argument("--role", required=True, choices=("owner", "manager", "operator", "viewer"))
    local = commands.add_parser("serve")
    local.add_argument("--state-dir", required=True)
    local.add_argument("--log-dir", required=True)
    for service, port in DEFAULT_PORTS.items():
        local.add_argument(f"--{service}-port", type=_positive_port, default=port)
    local.add_argument("--ready-timeout", type=_positive_seconds, default=30.0)
    local.add_argument("--duration", type=_positive_seconds)
    return result


def main(argv: list[str] | None = None) -> int:
    args = parser().parse_args(argv)
    try:
        if args.command in {"bootstrap", "provision"}:
            print(json.dumps(administer(args), ensure_ascii=False))
            return 0
        return serve(args)
    except (OSError, sqlite3.Error, ValueError, RuntimeError) as error:
        print(json.dumps({"error": "LOCAL_COMMAND_FAILED", "message": str(error)}, ensure_ascii=False), file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
