"""Bounded six-process standalone HTTP acceptance; no browser/container claims.

Run once with --output NEW_DIRECTORY, or let Unified Local Lab supply
PORTABLE_CI_LAB_JUNIT_XML. --catalog performs collection only. All synthetic
credentials, SQLite files and unredacted runtime logs live in an owned temporary
directory outside source/evidence and are removed after the two-phase witness.
"""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import errno
import hashlib
import json
import os
from pathlib import Path
import secrets
import shutil
import signal
import socket
import stat
import subprocess
import sys
import tempfile
import time
import xml.etree.ElementTree as ET
from urllib.request import build_opener, ProxyHandler


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.dont_write_bytecode = True
from runtime import DEFAULT_PORTS
from contextlib import suppress
from tools.atomic_publish import publish_files, write_new

SERVICES = tuple(DEFAULT_PORTS)
CLIENT_GROUPS = {
    "initial": (
        "static_assets_and_client_modules", "owner_login_session", "three_species_birth_modes",
        "individual_weights", "feed_receipt", "uncertain_issue_same_intent_replay", "second_issue_exact_balance",
        "overdraw_rejection", "void_original_exact_reversal", "viewer_denial", "other_farm_and_tenant_denial",
        "production_logout_revokes_session",
    ),
    "restart": ("owner_relogin", "persisted_animals_and_weights", "persisted_stock_issues_summary",
                "production_logout_revokes_session"),
}
CATALOG = (
    "native.setup.temporary_fixture", "native.setup.owner_bootstrap_cli", "native.setup.viewer_provision_cli",
    "native.setup.other_tenant_fixture", "native.initial.stack_ready", "native.initial.client_process",
    *(f"native.initial.{name}" for name in CLIENT_GROUPS["initial"]),
    "native.initial.stack_cleanup", "native.restart.stack_ready", "native.restart.client_process",
    *(f"native.restart.{name}" for name in CLIENT_GROUPS["restart"]),
    "native.restart.stack_cleanup", "native.cleanup.source_unchanged", "native.cleanup.temporary_secrets_state",
)


def now():
    return datetime.now(timezone.utc).isoformat()


class BudgetExceeded(RuntimeError):
    pass


class Witness:
    def __init__(self, junit: Path, budget_seconds: int):
        self.junit = junit
        self.output = junit.parent
        self.started_at = now()
        self.started = time.monotonic()
        self.deadline = self.started + budget_seconds
        self.work_deadline = self.deadline - 20
        self.budget_seconds = budget_seconds
        self.secrets = []
        self.records = {}
        self.events = []
        self.commands = []
        self.processes = []
        self.stacks = []
        self.current = None
        self.first_failure = None
        self.temporary = None
        self.accounts = {}
        self.source_before = {}
        self.source_after = {}
        self.snapshot = self.path("domain-snapshot.json")

    def path(self, suffix):
        return self.output / f"native-{suffix}"

    def redact(self, value):
        if isinstance(value, str):
            for secret in self.secrets:
                if secret:
                    value = value.replace(secret, "[redacted]")
            return value
        if isinstance(value, list):
            return [self.redact(item) for item in value]
        if isinstance(value, dict):
            return {key: "[redacted]" if any(word in key.lower() for word in
                    ("password", "token", "authorization", "cookie", "username")) else self.redact(item)
                    for key, item in value.items()}
        return value

    def write_json(self, path, value):
        """Replace a progressive journal atomically; a crash keeps the previous full copy."""
        partial = path.with_name("." + path.name + ".partial")
        with suppress(FileNotFoundError):
            partial.unlink()
        write_new(partial, json.dumps(self.redact(value), ensure_ascii=False, indent=2) + "\n", 0o600)
        os.replace(partial, path)

    def emit(self, event):
        clean = self.redact({"at": now(), **event})
        self.events.append(clean)
        with self.path("events.jsonl").open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(clean, ensure_ascii=False) + "\n")

    def timeout(self, cap):
        remaining = self.work_deadline - time.monotonic()
        if remaining <= 0:
            raise BudgetExceeded("Work deadline reached; final cleanup time is reserved.")
        return min(cap, remaining)

    def check(self, name, condition, **facts):
        if self.current is None:
            raise RuntimeError("Assertion has no active group")
        item = {"name": name, "passed": bool(condition), "facts": self.redact(facts)}
        self.current["assertions"].append(item)
        self.emit({"event": "assertion", "id": self.current["id"], **item})
        if not condition:
            raise AssertionError(name)

    def group(self, identifier, action):
        if identifier not in CATALOG or identifier in self.records:
            raise RuntimeError("Invalid or duplicated assertion group")
        previous = self.current
        row = {"id": identifier, "status": "running", "assertions": [], "started_at": now(), "runner": "python-native-supervisor"}
        self.current = row
        started = time.monotonic()
        self.emit({"event": "group_start", "id": identifier})
        try:
            result = action()
            if not row["assertions"]:
                raise AssertionError("Group had no executed assertions")
            row["status"] = "passed"
            return result
        except BaseException as error:
            row["status"] = "failed" if isinstance(error, AssertionError) else "error"
            row["error"] = {"type": type(error).__name__, "message": self.redact(str(error))}
            if self.first_failure is None:
                self.first_failure = {"id": identifier, **row["error"], "at": now()}
            raise
        finally:
            row["seconds"] = time.monotonic() - started
            row["completed_at"] = now()
            self.records[identifier] = row
            self.emit({"event": "group_finish", **row})
            self.current = previous

    def command(self, argv, *, cap=10, environment=None):
        started = time.monotonic()
        entry = {"argv": argv, "cwd": str(ROOT), "started_at": now()}
        environment = dict(os.environ if environment is None else environment)
        environment.update(PYTHONDONTWRITEBYTECODE="1", PYTHONUNBUFFERED="1")
        try:
            result = subprocess.run(argv, cwd=ROOT, env=environment, stdin=subprocess.DEVNULL,
                                    stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
                                    timeout=self.timeout(cap))
            entry.update(exit_code=result.returncode, output=result.stdout)
            return result
        except subprocess.TimeoutExpired as error:
            output = error.stdout or ""
            if isinstance(output, bytes):
                output = output.decode("utf-8", errors="replace")
            entry.update(exit_code=None, output=output, timed_out=True)
            raise
        finally:
            entry["seconds"] = time.monotonic() - started
            self.commands.append(self.redact(entry))
            self.write_json(self.path("commands.json"), self.commands)

    def source_hashes(self):
        files = [ROOT / "cli.py", ROOT / "runtime.py"]
        for directory in ("common", "services", "tools"):
            files.extend(path for path in (ROOT / directory).rglob("*") if path.is_file()
                         and path.suffix in {".py", ".mjs", ".html", ".css", ".sql", ".svg"}
                         and "__pycache__" not in path.parts)
        return {str(path.relative_to(ROOT)): hashlib.sha256(path.read_bytes()).hexdigest()
                for path in sorted(set(files))}

    def setup(self):
        self.source_before = self.source_hashes()
        self.temporary = Path(tempfile.mkdtemp(prefix="livestock-v5-native-", dir="/tmp"))
        self.temporary.chmod(0o700)
        self.state = self.temporary / "state"
        self.state.mkdir(mode=0o700)
        for role in ("owner", "viewer", "other"):
            username = f"synthetic-native-{role}-{secrets.token_hex(5)}"
            password = secrets.token_urlsafe(32)
            self.secrets.extend((password, username))
            secret_path = self.temporary / f"{role}.secret"
            descriptor = os.open(secret_path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
            with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
                handle.write(password + "\n")
            self.accounts[role] = {"username": username, "password": password, "password_file": str(secret_path)}
        self.check("Temporary state is outside source and evidence", not self.temporary.is_relative_to(ROOT)
                   and not self.temporary.is_relative_to(self.output))
        self.check("Temporary directory mode 0700", stat.S_IMODE(self.temporary.stat().st_mode) == 0o700)
        self.check("Every secret file mode 0600", all(stat.S_IMODE(Path(account["password_file"]).stat().st_mode) == 0o600
                   for account in self.accounts.values()))
        self.check("Source snapshot contains runtime and production client", all(name in self.source_before for name in
                   ("runtime.py", "cli.py", "services/web/static/api.mjs", "services/web/static/intent.mjs", "services/web/static/serialization.mjs")))
        self.emit({"event": "synthetic_fixture_created", "state_dir": str(self.state), "uid": os.getuid(),
                   "credential_values_retained_in_evidence": False})

    def bootstrap(self):
        account = self.accounts["owner"]
        result = self.command([sys.executable, "-B", "-m", "cli", "bootstrap", "--db", str(self.state / "access.sqlite3"),
                               "--username", account["username"], "--password-file", account["password_file"],
                               "--display-name", "Synthetic native owner", "--tenant-name", "Synthetic native tenant",
                               "--farm-name", "Synthetic native farm"])
        self.check("Real owner bootstrap CLI exited zero", result.returncode == 0, exit_code=result.returncode)
        receipt = json.loads(result.stdout)
        self.check("Bootstrap emitted only identifiers", set(receipt) == {"actor_id", "tenant_id", "farm_id"}, keys=sorted(receipt))
        self.check("Bootstrap identifiers present", all(isinstance(value, str) and len(value) == 36 for value in receipt.values()))
        account.update(receipt)

    def provision_viewer(self):
        owner, account = self.accounts["owner"], self.accounts["viewer"]
        result = self.command([sys.executable, "-B", "-m", "cli", "provision", "--db", str(self.state / "access.sqlite3"),
                               "--username", account["username"], "--password-file", account["password_file"],
                               "--display-name", "Synthetic native viewer", "--tenant-id", owner["tenant_id"],
                               "--farm-id", owner["farm_id"], "--role", "viewer"])
        self.check("Real viewer provision CLI exited zero", result.returncode == 0, exit_code=result.returncode)
        receipt = json.loads(result.stdout)
        self.check("Viewer uses owner's tenant/farm", receipt["tenant_id"] == owner["tenant_id"]
                   and receipt["farm_id"] == owner["farm_id"], tenant_id=receipt["tenant_id"], farm_id=receipt["farm_id"])
        self.check("Viewer is a separate actor", receipt["actor_id"] != owner["actor_id"])
        account.update(receipt)

    def provision_other(self):
        from services.access.app import provision
        account = self.accounts["other"]
        receipt = provision(self.state / "access.sqlite3", username=account["username"], password=account["password"],
                            display_name="Synthetic other tenant owner", tenant_name="Synthetic isolated tenant",
                            farm_name="Synthetic isolated farm", role="owner")
        account.update({key: receipt[key] for key in ("actor_id", "tenant_id", "farm_id")})
        self.check("Trusted fixture created a separate tenant", account["tenant_id"] != self.accounts["owner"]["tenant_id"])
        self.check("Trusted fixture created a separate farm", account["farm_id"] != self.accounts["owner"]["farm_id"])
        self.emit({"event": "trusted_fixture", "function": "services.access.app.provision",
                   "purpose": "Synthetic second tenant setup only; all protected actions afterward use live HTTP",
                   "actor_id": account["actor_id"], "tenant_id": account["tenant_id"], "farm_id": account["farm_id"]})

    @staticmethod
    def fingerprint_pid(pid):
        try:
            text = Path(f"/proc/{pid}/stat").read_text()
            fields = text[text.rfind(")") + 2:].split()
            return {"pid": pid, "start_ticks": fields[19], "parent_pid": int(fields[1]), "state": fields[0]}
        except (OSError, ValueError, IndexError):
            return None

    def same_process(self, fingerprint):
        if fingerprint is None:
            return False
        current = self.fingerprint_pid(fingerprint["pid"])
        return current is not None and current["start_ticks"] == fingerprint["start_ticks"]

    @staticmethod
    def choose_ports():
        holders = []
        try:
            for unused in SERVICES:
                holder = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
                holder.bind(("127.0.0.1", 0))
                holders.append(holder)
            return {name: holder.getsockname()[1] for name, holder in zip(SERVICES, holders)}
        finally:
            for holder in holders:
                holder.close()

    def refresh_processes(self, stack):
        candidates = sorted(stack["log_root"].glob("*/process-state.json"))
        if not candidates:
            return None
        try:
            metadata = json.loads(candidates[-1].read_text())
        except (OSError, ValueError):
            return None
        stack["metadata_path"] = candidates[-1]
        stack["last_metadata"] = metadata
        for name, pid in metadata.get("pids", {}).items():
            if name in SERVICES and name not in stack["children"]:
                fingerprint = self.fingerprint_pid(pid)
                if fingerprint and fingerprint["parent_pid"] == stack["process"].pid:
                    stack["children"][name] = fingerprint
        return metadata

    def start_stack(self, phase, ports):
        log_root = self.temporary / f"{phase}-logs"
        log_root.mkdir(mode=0o700)
        supervisor_path = self.temporary / f"{phase}-supervisor.log"
        descriptor = os.open(supervisor_path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        log_handle = os.fdopen(descriptor, "w", encoding="utf-8")
        argv = [sys.executable, "-B", "-m", "cli", "serve", "--state-dir", str(self.state), "--log-dir", str(log_root),
                "--ready-timeout", "12", "--duration", "60"]
        for name in SERVICES:
            argv.extend((f"--{name}-port", str(ports[name])))
        environment = os.environ.copy()
        environment.update(PYTHONDONTWRITEBYTECODE="1", PYTHONUNBUFFERED="1")
        process = subprocess.Popen(argv, cwd=ROOT, env=environment, stdin=subprocess.DEVNULL,
                                   stdout=log_handle, stderr=subprocess.STDOUT, start_new_session=True)
        stack = {"phase": phase, "process": process, "supervisor": self.fingerprint_pid(process.pid),
                 "children": {}, "ports": dict(ports), "log_root": log_root, "log_handle": log_handle,
                 "supervisor_log": supervisor_path, "stopped": False, "last_metadata": None}
        self.stacks.append(stack)
        self.commands.append(self.redact({"argv": argv, "cwd": str(ROOT), "started_at": now(),
                                          "supervisor_pid": process.pid, "kind": "owned_cli_serve"}))
        deadline = time.monotonic() + self.timeout(15)
        while time.monotonic() < deadline:
            metadata = self.refresh_processes(stack)
            if process.poll() is not None:
                raise RuntimeError(f"Owned {phase} CLI exited before readiness: {process.returncode}")
            if metadata and metadata.get("event") == "ready":
                break
            time.sleep(0.1)
        else:
            raise TimeoutError(f"Owned {phase} stack readiness deadline reached")
        self.check("Exactly the standalone service PIDs are owned", set(stack["children"]) == set(SERVICES),
                   pids={name: row["pid"] for name, row in stack["children"].items()})
        self.check("All standalone service processes are distinct and live", len({row["pid"] for row in stack["children"].values()}) == len(SERVICES)
                   and all(self.same_process(row) for row in stack["children"].values()))
        expected_urls = {name: f"http://127.0.0.1:{port}" for name, port in ports.items()}
        self.check("CLI readiness is for exact owned loopback ports", metadata["services"] == expected_urls,
                   services=metadata["services"])
        client = build_opener(ProxyHandler({}))
        for name, base in expected_urls.items():
            with client.open(base + "/health/ready", timeout=5) as response:
                self.check(f"{name} responds ready on its owned port", response.status == 200 and
                           json.load(response)["status"] == "ready")
        files = {f"{name}.sqlite3": {"inode": (self.state / f"{name}.sqlite3").stat().st_ino,
                 "bytes": (self.state / f"{name}.sqlite3").stat().st_size} for name in SERVICES if name != "web"}
        self.check("Every stateful standalone service has its persistent file", len(files) == len(SERVICES) - 1 and all(item["bytes"] > 0 for item in files.values()), files=files)
        if phase == "initial":
            self.database_files = files
        else:
            self.check("Restart reused the exact original SQLite files", all(files[name]["inode"] == original["inode"]
                       for name, original in self.database_files.items()), files=files)
        self.processes.append({"phase": phase, "event": "ready", "supervisor": stack["supervisor"],
                               "services": stack["children"], "ports": ports, "database_files": files, "at": now()})
        self.write_json(self.path("processes.json"), self.processes)
        return stack

    def merge_client(self, phase, result_path, events_path):
        rows = []
        if events_path.is_file():
            for line in events_path.read_text(encoding="utf-8").splitlines():
                try:
                    event = json.loads(line)
                except ValueError:
                    self.emit({"event": "incomplete_client_event", "phase": phase})
                    continue
                self.emit({"source": "production-js-native-client", **event})
                if event.get("event") == "group_finish":
                    rows.append({key: value for key, value in event.items() if key not in {"event", "at"}})
        result = None
        if result_path.is_file():
            try:
                result = json.loads(result_path.read_text(encoding="utf-8"))
                rows = result.get("groups", rows)
            except ValueError:
                pass
        expected = {f"native.{phase}.{name}" for name in CLIENT_GROUPS[phase]}
        for row in rows:
            identifier = row.get("id")
            if identifier not in expected or identifier in self.records:
                raise RuntimeError("Unexpected or duplicated native client assertion group")
            row["runner"] = "production-js-client-over-native-http"
            self.records[identifier] = self.redact(row)
            if row.get("status") != "passed" and self.first_failure is None:
                self.first_failure = {"id": identifier, **row.get("error", {"message": "Native client group failed"}), "at": now()}
        return result

    def run_client(self, phase, stack):
        config_path = self.temporary / f"{phase}-client-config.json"
        result_path, events_path = self.path(f"client-{phase}.json"), self.path(f"client-{phase}.events.jsonl")
        config = {"phase": phase, "origin": f"http://127.0.0.1:{stack['ports']['web']}",
                  "accounts": {role: {key: value for key, value in account.items() if key != "password"}
                               for role, account in self.accounts.items()},
                  "result_path": str(result_path), "events_path": str(events_path), "snapshot_path": str(self.snapshot)}
        descriptor = os.open(config_path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
            json.dump(config, handle)
        environment = {key: value for key, value in os.environ.items()
                       if key.lower() not in {"http_proxy", "https_proxy", "all_proxy", "node_options", "node_use_env_proxy"}}
        environment.update(TZ="UTC", NO_PROXY="127.0.0.1,localhost", NODE_USE_ENV_PROXY="0")
        command = None
        try:
            command = self.command(["node", str(ROOT / "tools/native_client_journey.mjs"), "--config", str(config_path)],
                                   cap=35 if phase == "initial" else 15, environment=environment)
        finally:
            result = self.merge_client(phase, result_path, events_path)
        self.check("Native production JS process exited zero", command.returncode == 0, exit_code=command.returncode)
        self.check("Client wrote its observed result", isinstance(result, dict))
        self.check("Client executed every expected group", result.get("catalog_matches_execution") is True,
                   executed=[row["id"] for row in result.get("groups", [])])
        self.check("Client assertion groups passed", result.get("status") == "passed"
                   and all(row.get("status") == "passed" and row.get("assertions") for row in result.get("groups", [])))
        self.check("All client results contain actual assertions", result.get("executed_assertions", 0) > 0,
                   executed_assertions=result.get("executed_assertions"))

    @staticmethod
    def probe_ports(ports):
        sockets, proof = [], {}
        try:
            for name, port in ports.items():
                result = {"port": port, "listener_absent": False,
                          "so_reuseaddr": True, "so_reuseport": False,
                          "bind_succeeded": False, "listen_succeeded": False, "reusable": False}
                proof[name] = result
                try:
                    # A refused connection witnesses absence of an accepting
                    # listener. Other connection errors are not absence proof.
                    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as listener_probe:
                        listener_probe.settimeout(0.2)
                        result["connect_errno"] = listener_probe.connect_ex(("127.0.0.1", port))
                    result["listener_absent"] = result["connect_errno"] == errno.ECONNREFUSED
                    if not result["listener_absent"]:
                        result["reason"] = "active_listener" if result["connect_errno"] == 0 else "listener_absence_unconfirmed"
                        continue
                    # Match Uvicorn/asyncio's POSIX server reuse semantics:
                    # TIME_WAIT must not masquerade as an occupied listener.
                    # SO_REUSEPORT is deliberately absent, so a newly occupied
                    # listener between these two probes still blocks acceptance.
                    probe = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
                    sockets.append(probe)
                    probe.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
                    probe.bind(("127.0.0.1", port))
                    result["bind_succeeded"] = True
                    probe.listen(1)
                    result["listen_succeeded"] = True
                    result["reusable"] = True
                except OSError as error:
                    result["errno"] = error.errno
            return proof
        finally:
            for probe in sockets:
                probe.close()

    def collect_logs(self, stack):
        sources = [stack["supervisor_log"], *stack["log_root"].glob("*/*.log"), *stack["log_root"].glob("*/process-state.json")]
        for source in sources:
            if source.is_file():
                raw = source.read_bytes()
                limited = raw[-1_000_000:]
                safe = self.redact(limited.decode("utf-8", errors="replace"))
                destination = self.path(f"{stack['phase']}-{source.name}")
                destination.write_text(safe, encoding="utf-8")
                destination.chmod(0o600)
                if len(raw) != len(limited):
                    self.emit({"event": "log_truncated", "file": destination.name, "original_bytes": len(raw), "retained_bytes": len(limited)})

    def stop_stack(self, stack):
        self.refresh_processes(stack)
        process = stack["process"]
        forced = False
        # A live Popen child is owned even if an early /proc read was unavailable.
        if process.poll() is None:
            process.send_signal(signal.SIGTERM)
            try:
                process.wait(timeout=max(0.1, min(10, self.deadline - time.monotonic() - 3)))
            except subprocess.TimeoutExpired:
                forced = True
        # Child runtimes have their own process groups; supervisor-group killing
        # alone would leak them. Only PID/start-time matches belong to this run.
        for fingerprint in stack["children"].values():
            if self.same_process(fingerprint):
                forced = True
                try:
                    if os.getpgid(fingerprint["pid"]) == fingerprint["pid"]:
                        os.killpg(fingerprint["pid"], signal.SIGKILL)
                    else:
                        os.kill(fingerprint["pid"], signal.SIGKILL)
                except ProcessLookupError:
                    pass
        if process.poll() is None:
            forced = True
            process.kill()
        if process.poll() is None:
            process.wait(timeout=max(0.1, min(2, self.deadline - time.monotonic())))
        stack["log_handle"].close()
        settle_until = min(self.deadline, time.monotonic() + 2)
        fingerprints = [stack["supervisor"], *stack["children"].values()]
        while any(self.same_process(item) for item in fingerprints) and time.monotonic() < settle_until:
            time.sleep(0.1)
        ports = self.probe_ports(stack["ports"])
        while not all(item["reusable"] for item in ports.values()) and time.monotonic() < settle_until:
            time.sleep(0.1)
            ports = self.probe_ports(stack["ports"])
        gone = {str(item["pid"]): not self.same_process(item) for item in fingerprints if item}
        metadata = self.refresh_processes(stack)
        proof = {"phase": stack["phase"], "event": "cleanup", "at": now(), "pid_start_time_matches_gone": gone,
                 "ports": ports, "supervisor_exit_code": process.returncode, "forced_cleanup": forced,
                 "cli_stopped_record": bool(metadata and metadata.get("event") == "stopped")}
        stack["stopped"] = all(gone.values()) and all(item["reusable"] for item in ports.values())
        self.processes.append(proof)
        self.write_json(self.path("processes.json"), self.processes)
        self.collect_logs(stack)
        self.check("All owned original PIDs are gone", bool(gone) and all(gone.values()), pids=gone)
        self.check("No accepting listener remains on owned service ports", all(item["listener_absent"] for item in ports.values()), ports=ports)
        self.check("All owned service ports support Uvicorn-style bind and listen", all(item["reusable"] for item in ports.values()), ports=ports)
        self.check("CLI completed graceful shutdown", process.returncode == 0 and not forced, exit_code=process.returncode, forced=forced)
        self.check("CLI persisted stopped process record", proof["cli_stopped_record"])

    def assert_source_unchanged(self):
        self.source_after = self.source_hashes()
        self.check("Source stayed frozen throughout the native witness", self.source_before == self.source_after,
                   changed=[name for name in sorted(set(self.source_before) | set(self.source_after))
                            if self.source_before.get(name) != self.source_after.get(name)])

    def clean_temporary(self):
        path = self.temporary
        if path is not None:
            shutil.rmtree(path)
        self.check("Owned temporary secrets, logs and SQLite state removed", path is None or not path.exists(), temporary_path=str(path))
        forbidden = [str(path.relative_to(self.output)) for path in self.output.rglob("*") if path.is_file()
                     and path.suffix in {".sqlite3", ".sqlite", ".db", ".secret"}]
        self.check("Evidence contains no database or secret files", not forbidden, unexpected=forbidden)

    def finalize(self):
        for identifier in CATALOG:
            if identifier not in self.records:
                self.records[identifier] = {"id": identifier, "status": "skipped", "seconds": 0, "assertions": [],
                                            "reason": "Not attempted after an earlier failure; never counted as passed."}
        rows = [self.records[identifier] for identifier in CATALOG]
        counts = {name: sum(row["status"] == status for row in rows) for name, status in
                  (("passed", "passed"), ("failed", "failed"), ("errors", "error"), ("skipped", "skipped"))}
        counts["total"] = len(rows)
        elapsed = time.monotonic() - self.started
        assertions = [item for row in rows for item in row.get("assertions", [])]
        accepted = counts["passed"] == len(CATALOG) and elapsed <= self.budget_seconds
        summary = {"runner": "native-loopback-http", "status": "passed" if accepted else "failed",
                   "started_at": self.started_at, "completed_at": now(), "seconds": elapsed,
                   "budget_seconds": self.budget_seconds, "test_counts": counts,
                   "executed_assertions": len(assertions), "failed_assertions": sum(not row["passed"] for row in assertions),
                   "catalog_matches_execution": counts["skipped"] == 0,
                   "first_failure": self.first_failure, "native_tcp_accepted": accepted,
                   "browser_accepted": False, "docker_accepted": False, "postgresql_rls_accepted": False,
                   "oidc_accepted": False, "production_accepted": False,
                   "synthetic_second_tenant_setup": "trusted services.access.app.provision fixture",
                   "response_loss_fault": "Client discarded a real HTTP 201 after response receipt; no service outage was injected",
                   "state_removed": self.temporary is None or not self.temporary.exists()}
        suite = ET.Element("testsuite", name="livestock-v5-native-http", tests=str(counts["total"]),
                           failures=str(counts["failed"]), errors=str(counts["errors"]), skipped=str(counts["skipped"]),
                           time=f"{elapsed:.6f}", timestamp=self.started_at)
        for row in rows:
            classname, name = row["id"].rsplit(".", 1)
            case = ET.SubElement(suite, "testcase", classname=classname, name=name, time=f"{row.get('seconds', 0):.6f}")
            if row["status"] != "passed":
                tag = {"failed": "failure", "error": "error", "skipped": "skipped"}[row["status"]]
                ET.SubElement(case, tag).text = json.dumps(self.redact(row.get("error", {"reason": row.get("reason")})), ensure_ascii=False)
            ET.SubElement(case, "system-out").text = json.dumps({"executed_assertions": len(row.get("assertions", []))})
        def encoded(value):
            return (json.dumps(self.redact(value), ensure_ascii=False, indent=2) + "\n").encode("utf-8")

        def lines_of(rows):
            return "".join(json.dumps(row, ensure_ascii=False) + "\n" for row in rows).encode("utf-8")

        catalog = "\n".join(CATALOG) + "\n"
        lines = ["# Native HTTP assertion catalog", "", "Each case below is an observed assertion group or an explicitly unattempted group.",
                 "This uses six real standalone loopback service processes and the production JavaScript client with a Node-only cookie adapter.",
                 "It is not a browser, DOM, Docker, PostgreSQL, OIDC or production acceptance result.", "",
                 "| Group | Status | Executed assertions |", "| --- | --- | --- |"]
        lines.extend(f"| `{row['id']}` | {row['status']} | {len(row.get('assertions', []))} |" for row in rows)
        contents = {
            self.junit: ET.tostring(suite, encoding="utf-8", xml_declaration=True),
            self.path("assertion-groups.json"): encoded(rows),
            self.path("source-sha256.json"): encoded({"before": self.source_before, "after": self.source_after}),
            self.junit.with_suffix(".catalog.txt"): catalog.encode("utf-8"),
            self.junit.with_suffix(".events.jsonl"): lines_of(self.events),
            self.path("requests.jsonl"): lines_of(row for row in self.events if row.get("event") == "http_request"),
            self.path("summary.json"): encoded(summary),
            self.path("CATALOG.md"): ("\n".join(lines) + "\n").encode("utf-8"),
        }
        # Progressive journals were rewritten during the run; record their final state.
        self.write_json(self.path("commands.json"), self.commands)
        # Every native-* file written during the run (commands, processes, events, snapshot) is bound too.
        journals = {path.name: hashlib.sha256(path.read_bytes()).hexdigest()
                    for path in sorted(self.output.glob("native-*")) if path.is_file() and path not in contents}
        # The JUnit summary binds every other file; the JUnit report is linked last.
        summary = dict(summary, bundle_sha256={**journals, **{path.name: hashlib.sha256(data).hexdigest()
                                                             for path, data in contents.items()}})
        contents[self.junit.with_suffix(".summary.json")] = encoded(summary)
        publish_files(contents, commit=self.junit, mode=0o600)
        print(json.dumps(summary, ensure_ascii=False))
        return 0 if accepted else 1

    def run(self):
        try:
            self.group("native.setup.temporary_fixture", self.setup)
            self.group("native.setup.owner_bootstrap_cli", self.bootstrap)
            self.group("native.setup.viewer_provision_cli", self.provision_viewer)
            self.group("native.setup.other_tenant_fixture", self.provision_other)
            ports = self.choose_ports()
            first = self.group("native.initial.stack_ready", lambda: self.start_stack("initial", ports))
            self.group("native.initial.client_process", lambda: self.run_client("initial", first))
            self.group("native.initial.stack_cleanup", lambda: self.stop_stack(first))
            restarted = self.group("native.restart.stack_ready", lambda: self.start_stack("restart", ports))
            self.group("native.restart.client_process", lambda: self.run_client("restart", restarted))
            self.group("native.restart.stack_cleanup", lambda: self.stop_stack(restarted))
        except BaseException as error:
            self.emit({"event": "journey_aborted_without_retry", "error_type": type(error).__name__, "message": str(error)})
        finally:
            for stack in self.stacks:
                if not stack["stopped"]:
                    identifier = f"native.{stack['phase']}.stack_cleanup"
                    try:
                        if identifier not in self.records:
                            self.group(identifier, lambda stack=stack: self.stop_stack(stack))
                        else:
                            # A failed cleanup stays failed even if emergency
                            # final cleanup later releases an owned resource.
                            previous = self.current
                            self.current = {"id": identifier, "assertions": []}
                            try:
                                self.stop_stack(stack)
                            finally:
                                self.current = previous
                    except BaseException as error:
                        self.emit({"event": "cleanup_error", "phase": stack["phase"], "error_type": type(error).__name__, "message": str(error)})
            for identifier, action in (("native.cleanup.source_unchanged", self.assert_source_unchanged),
                                       ("native.cleanup.temporary_secrets_state", self.clean_temporary)):
                try:
                    self.group(identifier, action)
                except BaseException:
                    pass
        return self.finalize()


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--catalog", action="store_true", help="Print planned group IDs; do not start a process or HTTP journey.")
    parser.add_argument("--output", type=Path, help="A new evidence directory, outside source.")
    parser.add_argument("--budget-seconds", type=int, default=110)
    args = parser.parse_args(argv)
    if args.catalog:
        print("\n".join(CATALOG))
        return 0
    if not 60 <= args.budget_seconds <= 120:
        parser.error("Budget must be between 60 and 120 seconds.")
    supplied = os.environ.get("PORTABLE_CI_LAB_JUNIT_XML")
    if supplied and args.output:
        parser.error("Use the lab JUnit location or --output, not both.")
    if supplied:
        junit = Path(supplied).resolve()
        if junit.exists():
            parser.error("JUnit evidence already exists; choose a fresh run.")
        output = junit.parent
    elif args.output:
        output = args.output.resolve()
        if output.exists():
            parser.error("--output must be a new directory.")
        junit = output / "native.junit.xml"
    else:
        parser.error("Provide --output NEW_DIR or PORTABLE_CI_LAB_JUNIT_XML.")
    if output.is_relative_to(ROOT):
        parser.error("Evidence must be outside the source directory.")
    output.mkdir(parents=True, exist_ok=bool(supplied), mode=0o700)
    # Check the whole bundle before running, so a stale companion cannot discard a finished run.
    companions = [junit.with_suffix(suffix) for suffix in (".summary.json", ".catalog.txt", ".events.jsonl")]
    if any(output.glob("native-*")) or any(os.path.lexists(path) for path in companions):
        parser.error("Native evidence already exists; refuse overwrite.")
    return Witness(junit, args.budget_seconds).run()


if __name__ == "__main__":
    raise SystemExit(main())
