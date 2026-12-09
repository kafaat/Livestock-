"""Runtime configuration and real CLI contracts; native TCP is a separate gate."""

import asyncio
from contextlib import closing
import errno
import importlib.metadata
import json
import os
from pathlib import Path
import secrets
import socket
import sqlite3
import subprocess
import sys
import tempfile
import unittest

import httpx

from cli import _check_loopback_ports, _stop_owned, parser, read_password_file
from runtime import DEFAULT_PORTS, RuntimeSettings, create_application


ROOT = Path(__file__).resolve().parents[1]


class RuntimeConfigurationTests(unittest.TestCase):
    def test_importing_runtime_and_cli_does_not_create_database(self):
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / "not-created.sqlite3"
            environment = os.environ.copy()
            environment.update({"SERVICE": "access", "DATA_DB": str(path)})
            result = subprocess.run(
                [sys.executable, "-B", "-c", "import runtime, cli; print('imported')"],
                cwd=ROOT, env=environment, capture_output=True, text=True, timeout=10,
            )
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(result.stdout.strip(), "imported")
            self.assertFalse(path.exists())
            self.assertEqual(list(Path(temporary).iterdir()), [])

    def test_service_and_data_path_are_explicit(self):
        for environment in ({}, {"SERVICE": "unknown"}, {"SERVICE": "access"}, {"SERVICE": "access", "DATA_DB": ":memory:"}):
            with self.subTest(environment=environment):
                with self.assertRaises(ValueError):
                    RuntimeSettings.from_env(environment)

    def test_service_specific_dependencies_are_required(self):
        cases = [
            {"SERVICE": "herd", "DATA_DB": "herd.sqlite3"},
            {"SERVICE": "operations", "DATA_DB": "operations.sqlite3", "ACCESS_URL": "http://127.0.0.1:8001"},
            {"SERVICE": "web", "ACCESS_URL": "http://127.0.0.1:8001", "HERD_URL": "http://127.0.0.1:8002"},
        ]
        for environment in cases:
            with self.subTest(service=environment["SERVICE"]):
                with self.assertRaises(ValueError):
                    RuntimeSettings.from_env(environment)

    def test_upstream_urls_reject_credentials_paths_and_invalid_ports(self):
        for url in ("http://user:secret@example.test", "http://example.test/api", "file:///tmp/data", "http://example.test:99999", "http://example.test?token=x", "http://exa mple.test"):
            with self.subTest(url=url):
                with self.assertRaises(ValueError):
                    RuntimeSettings.from_env({"SERVICE": "herd", "DATA_DB": "herd.sqlite3", "ACCESS_URL": url})

    def test_port_precedence_and_range(self):
        base = {"SERVICE": "access", "DATA_DB": "access.sqlite3"}
        self.assertEqual(RuntimeSettings.from_env(base).port, DEFAULT_PORTS["access"])
        self.assertEqual(RuntimeSettings.from_env({**base, "UVICORN_PORT": "18001"}).port, 18001)
        self.assertEqual(RuntimeSettings.from_env({**base, "UVICORN_PORT": "18001", "PORT": "28001"}).port, 28001)
        for port in ("0", "65536", "-1", "not-a-port", ""):
            with self.subTest(port=port):
                with self.assertRaises(ValueError):
                    RuntimeSettings.from_env({**base, "PORT": port})

    def test_http_web_origin_requires_explicit_loopback_opt_in(self):
        base = {"SERVICE": "web", "ACCESS_URL": "http://access:8001", "HERD_URL": "http://herd:8002", "OPERATIONS_URL": "http://operations:8003", "PUBLIC_ORIGIN": "http://127.0.0.1:8000"}
        with self.assertRaises(ValueError):
            RuntimeSettings.from_env(base)
        accepted = RuntimeSettings.from_env({**base, "ALLOW_INSECURE_LOCAL": "true"})
        self.assertTrue(accepted.allow_insecure_local)
        self.assertIsNone(accepted.data_db)
        with self.assertRaises(ValueError):
            RuntimeSettings.from_env({**base, "PUBLIC_ORIGIN": "http://public.example", "ALLOW_INSECURE_LOCAL": "true"})
        with self.assertRaises(ValueError):
            RuntimeSettings.from_env({**base, "ALLOW_INSECURE_LOCAL": "perhaps"})
        secure = RuntimeSettings.from_env({**base, "PUBLIC_ORIGIN": "https://farm.example"})
        self.assertFalse(secure.allow_insecure_local)

    def test_required_dependency_versions_match_the_installed_lock(self):
        pinned = {}
        for line in (ROOT / "requirements.lock").read_text().splitlines():
            if line and not line.startswith("#"):
                name, version = line.split("==")
                pinned[name] = version
                self.assertEqual(importlib.metadata.version(name), version, name)
        self.assertEqual(len(pinned), 16)
        self.assertTrue({"fastapi", "pydantic", "httpx", "uvicorn"} <= set(pinned))

    def test_cli_password_values_are_not_an_argument_interface(self):
        root_parser = parser()
        commands = next(action for action in root_parser._actions if action.dest == "command")
        for command in ("bootstrap", "provision"):
            selected = commands.choices[command]
            options = {option for action in selected._actions for option in action.option_strings}
            self.assertIn("--password-file", options)
            self.assertNotIn("--password", options)
            self.assertFalse(selected.allow_abbrev)

    def test_duplicate_local_ports_fail_before_binding_or_starting(self):
        with self.assertRaises(ValueError):
            _check_loopback_ports({"access": 8001, "herd": 8001, "operations": 8003, "web": 8000})

    def test_closed_owned_tcp_port_is_immediately_reusable_but_live_listener_is_preserved(self):
        # Match Uvicorn's listener socket. The server actively closes the one
        # owned connection, leaving TIME_WAIT without a running listener.
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as listener:
            listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            listener.settimeout(1)
            listener.bind(("127.0.0.1", 0))
            listener.listen(1)
            address = listener.getsockname()
            with socket.create_connection(address, timeout=1) as client:
                accepted, _ = listener.accept()
                with accepted:
                    accepted.settimeout(1)
                    accepted.shutdown(socket.SHUT_WR)
                    self.assertEqual(client.recv(1), b"")
                    client.close()
                    self.assertEqual(accepted.recv(1), b"")

        # Demonstrate the original false-negative cause; do not wait for the
        # kernel's TIME_WAIT expiration or change any kernel socket policy.
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as ordinary:
            with self.assertRaises(OSError) as unavailable:
                ordinary.bind(address)
            self.assertEqual(unavailable.exception.errno, errno.EADDRINUSE)
        try:
            _check_loopback_ports({"owned-closed": address[1]})
        except ValueError as error:
            self.fail(f"Closed owned TCP port must immediately support a Uvicorn-style restart: {error}")

        # A listener outside the launcher's ownership remains protected, even
        # when both the existing listener and candidate use SO_REUSEADDR.
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as existing:
            existing.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            existing.settimeout(1)
            existing.bind(address)
            existing.listen(1)
            with self.assertRaises(ValueError):
                _check_loopback_ports({"occupied-not-owned": address[1]})
            with socket.create_connection(address, timeout=1) as client:
                accepted, _ = existing.accept()
                with accepted:
                    accepted.settimeout(1)
                    client.sendall(b"still-owned")
                    self.assertEqual(accepted.recv(11), b"still-owned")

    def test_owned_teardown_leaves_an_unrelated_test_process_alive(self):
        command = [sys.executable, "-B", "-c", "import time; time.sleep(20)"]
        owned = subprocess.Popen(command, start_new_session=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        unrelated = subprocess.Popen(command, start_new_session=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        try:
            result = _stop_owned({"owned-test-child": owned})
            self.assertIsNotNone(result["owned-test-child"])
            self.assertIsNone(unrelated.poll())
        finally:
            _stop_owned({"remaining-owned-test-child": owned, "unrelated-test-child": unrelated})


class RuntimeFactoryTests(unittest.IsolatedAsyncioTestCase):
    async def test_real_factories_initialize_only_their_own_databases(self):
        with tempfile.TemporaryDirectory() as temporary:
            directory = Path(temporary)
            for service in ("access", "herd", "operations"):
                environment = {
                    "SERVICE": service, "DATA_DB": str(directory / f"{service}.sqlite3"),
                    "ACCESS_URL": "http://127.0.0.1:8001", "HERD_URL": "http://127.0.0.1:8002",
                }
                application = create_application(RuntimeSettings.from_env(environment))
                async with httpx.AsyncClient(transport=httpx.ASGITransport(app=application), base_url="http://127.0.0.1") as client:
                    response = await client.get("/health/ready")
                self.assertEqual(response.status_code, 200, response.text)
                self.assertEqual(response.json()["service"], service)
            self.assertEqual({path.name for path in directory.glob("*.sqlite3")}, {"access.sqlite3", "herd.sqlite3", "operations.sqlite3"})
            web = create_application(RuntimeSettings.from_env({
                "SERVICE": "web", "ACCESS_URL": "http://127.0.0.1:8001", "HERD_URL": "http://127.0.0.1:8002",
                "OPERATIONS_URL": "http://127.0.0.1:8003", "PUBLIC_ORIGIN": "http://127.0.0.1:8000", "ALLOW_INSECURE_LOCAL": "true",
            }))
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=web), base_url="http://127.0.0.1:8000") as client:
                response = await client.get("/health/live")
            self.assertEqual(response.json(), {"status": "live", "service": "web"})
            self.assertFalse((directory / "web.sqlite3").exists())


class AdministrativeCliTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.directory = Path(self.temporary.name)
        self.db = self.directory / "access.sqlite3"
        self.secret = secrets.token_urlsafe(24)
        self.secret_file = self.directory / "password.txt"
        self.secret_file.write_text(self.secret + "\n", encoding="utf-8")
        self.secret_file.chmod(0o600)

    def tearDown(self):
        self.temporary.cleanup()

    def command(self, *arguments):
        result = subprocess.run([sys.executable, "-B", "-m", "cli", *arguments], cwd=ROOT, capture_output=True, text=True, timeout=15)
        self.assertNotIn(self.secret, result.stdout + result.stderr)
        return result

    def bootstrap(self, **changes):
        arguments = {
            "--db": str(self.db), "--username": "synthetic-owner", "--password-file": str(self.secret_file),
            "--tenant-name": "Synthetic tenant", "--farm-name": "Synthetic farm",
        }
        arguments.update(changes)
        return self.command("bootstrap", *(value for pair in arguments.items() for value in pair))

    def read_rows(self, query):
        with closing(sqlite3.connect(self.db)) as connection:
            connection.row_factory = sqlite3.Row
            return [dict(row) for row in connection.execute(query)]

    def test_bootstrap_outputs_ids_only_and_creates_real_hashed_owner(self):
        result = self.bootstrap()
        self.assertEqual(result.returncode, 0, result.stderr)
        identities = json.loads(result.stdout)
        self.assertEqual(set(identities), {"actor_id", "tenant_id", "farm_id"})
        users = self.read_rows("SELECT id, password_hash FROM users")
        self.assertEqual(users[0]["id"], identities["actor_id"])
        self.assertTrue(users[0]["password_hash"].startswith("pbkdf2_sha256$"))
        self.assertNotIn(self.secret, users[0]["password_hash"])
        self.assertEqual(self.read_rows("SELECT role FROM memberships"), [{"role": "owner"}])

    def test_bootstrap_refuses_any_existing_account_without_resetting_it(self):
        first = self.bootstrap()
        self.assertEqual(first.returncode, 0, first.stderr)
        before = self.read_rows("SELECT * FROM users")
        repeated = self.bootstrap(**{"--username": "another-synthetic-owner"})
        self.assertEqual(repeated.returncode, 1)
        self.assertIn("Bootstrap refused", repeated.stderr)
        self.assertEqual(self.read_rows("SELECT * FROM users"), before)
        self.assertEqual(len(self.read_rows("SELECT * FROM tenants")), 1)
        self.assertEqual(len(self.read_rows("SELECT * FROM farms")), 1)

    def test_provision_requires_existing_scope_and_preserves_its_identity(self):
        bootstrap = self.bootstrap()
        self.assertEqual(bootstrap.returncode, 0, bootstrap.stderr)
        identities = json.loads(bootstrap.stdout)
        common = ["--db", str(self.db), "--username", "synthetic-viewer", "--password-file", str(self.secret_file), "--display-name", "Synthetic viewer", "--tenant-id", identities["tenant_id"], "--role", "viewer"]
        rejected = self.command("provision", *common, "--farm-id", "missing-farm")
        self.assertEqual(rejected.returncode, 1)
        self.assertEqual(len(self.read_rows("SELECT * FROM users")), 1)
        accepted = self.command("provision", *common, "--farm-id", identities["farm_id"])
        self.assertEqual(accepted.returncode, 0, accepted.stderr)
        provisioned = json.loads(accepted.stdout)
        self.assertEqual(set(provisioned), {"actor_id", "tenant_id", "farm_id"})
        self.assertEqual(provisioned["farm_id"], identities["farm_id"])
        self.assertEqual(provisioned["tenant_id"], identities["tenant_id"])
        self.assertNotEqual(provisioned["actor_id"], identities["actor_id"])
        self.assertEqual(len(self.read_rows("SELECT * FROM tenants")), 1)
        self.assertEqual(len(self.read_rows("SELECT * FROM farms")), 1)
        duplicate = self.command("provision", *common, "--farm-id", identities["farm_id"])
        self.assertEqual(duplicate.returncode, 1)
        self.assertEqual(len(self.read_rows("SELECT * FROM users")), 2)

    def test_invalid_password_file_fails_before_creating_database(self):
        for raw in (b"short\n", b"valid-length-one\nsecond-line", b"\xff" * 16, b"x" * 4097):
            with self.subTest(size=len(raw)):
                self.secret_file.write_bytes(raw)
                result = self.bootstrap()
                self.assertEqual(result.returncode, 1)
                self.assertFalse(self.db.exists())

    def test_password_file_preserves_spaces_and_only_one_optional_line_ending(self):
        self.secret_file.write_text("  preserved password  \r\n", encoding="utf-8", newline="")
        self.assertEqual(read_password_file(self.secret_file), "  preserved password  ")
        self.secret_file.write_text("  preserved password  \n\n", encoding="utf-8")
        with self.assertRaises(ValueError):
            read_password_file(self.secret_file)

    def test_missing_secret_file_has_no_default_credential(self):
        self.secret_file.unlink()
        result = self.bootstrap()
        self.assertEqual(result.returncode, 1)
        self.assertFalse(self.db.exists())


if __name__ == "__main__":
    unittest.main()
