"""Finite real-role TCP acceptance and overlapping restricted PostgreSQL writes.

The role matrix reuses the existing six-process native browser fixture without
launching Chromium. The concurrency fixture reuses the existing native PG lab;
its HTTP is ASGI, with real Access and owner implementations, not auth doubles.
No test in this module establishes Docker, provider, or field acceptance.
"""
import asyncio
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from datetime import datetime, timedelta, timezone
from decimal import Decimal
import json
import os
from pathlib import Path
import secrets
import threading
import time
import unittest
from uuid import uuid4

import httpx

from common.auth import AccessClient, Principal
from common.clients import HerdClient
from common.db import Database
from tests import test_browser_application_v6 as browser_fixture
from tests import test_postgres_v6 as postgres_fixture


T0 = "2026-12-01T08:00:00Z"
T1 = "2026-12-02T08:00:00Z"
T2 = "2026-12-03T08:00:00Z"
NOW = datetime(2026, 12, 7, 12, tzinfo=timezone.utc)
ORIGIN = "http://127.0.0.1:8080"

# Independent acceptance expectations; do not derive expected results from the
# production permission mapping that these HTTP requests are meant to verify.
READS = {"herd.read", "operations.read", "tracking.read", "economics.read"}
ALL = READS | {"herd.write", "operations.write", "tracking.write", "economics.write",
               "health.read", "health.write", "sharing.manage", "shared.read", "shared.execute"}
EXPECTED = {
    "owner": ALL, "manager": ALL,
    "operator": READS | {"herd.write", "operations.write", "tracking.write"},
    "viewer": READS,
    "veterinarian": {"herd.read", "herd.write", "health.read", "health.write", "tracking.read"},
    "nutritionist": {"herd.read", "operations.read", "operations.write", "economics.read", "tracking.read"},
    "storekeeper": {"herd.read", "operations.read", "operations.write"},
    "accountant": {"herd.read", "operations.read", "economics.read", "economics.write"},
    "collaborator": {"shared.read", "shared.execute"},
}


def animal_body(tag=None):
    return {"tag": tag, "species": "goat", "sex": "female", "breed": None,
            "dam_id": None, "sire_id": None, "birth": {"mode": "unknown"}}


def ration_body(**changes):
    return {"name": "Recorded native ration", "species": "goat", "activity": "dairy",
            "state": "approved", "source": "signed fixture recipe",
            "components": [{"name": "hay", "quantity": "10", "unit": "kg"}], **changes}


def lot_body(**changes):
    return {"name": "Native fixture feed", "quantity": "10", "unit": "kg",
            "total_cost": "30.00", "currency": "SAR", "received_at": T0, **changes}


def evidence(name, value):
    directory = os.environ.get("LIVESTOCK_RUNTIME_EVIDENCE_DIR")
    if directory:
        root = Path(directory)
        root.mkdir(parents=True, exist_ok=True)
        (root / (name + ".json")).write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n")


class NativeRoleAcceptanceV7Tests(unittest.TestCase):
    """Nine provisioned roles, six actual processes, SQLite, TCP owner and BFF."""

    stop_stack = browser_fixture.BrowserApplicationTests.__dict__["stop_stack"]

    @classmethod
    def setUpClass(cls):
        from services.access.app import provision

        browser_fixture.BrowserApplicationTests.setUpClass.__func__(cls)
        cls.identities = {"owner": {**cls.owner, "username": "browser-owner"},
                          "accountant": {**cls.accountant, "username": "browser-accountant"}}
        for role in EXPECTED:
            if role not in cls.identities:
                cls.identities[role] = provision(cls.state / "access.sqlite3",
                    username="native-v7-" + role, password=cls.password, display_name=role,
                    role=role, tenant_id=cls.owner["tenant_id"], farm_id=cls.owner["farm_id"])
        cls.foreign = provision(cls.state / "access.sqlite3", username="native-v7-foreign",
                                password=cls.password, display_name="Other farm")
        cls.tokens, cls.clients, cls.csrf, cls.receipts = {}, {}, {}, []
        for role, identity in cls.identities.items():
            client = httpx.Client(base_url=cls.url, trust_env=False, timeout=12)
            cls.addClassCleanup(client.close)
            direct = client.post(cls.base("access") + "/v1/login",
                                 json={"username": identity["username"], "password": cls.password})
            if direct.status_code != 200:
                raise AssertionError((role, direct.status_code, direct.text))
            cls.tokens[role] = direct.json()["access_token"]
            login = client.post("/api/login", headers={"Origin": cls.url},
                                json={"username": identity["username"], "password": cls.password})
            if login.status_code != 200:
                raise AssertionError((role, login.status_code, login.text))
            cls.clients[role], cls.csrf[role] = client, login.json()["csrf_token"]
        cls.addClassCleanup(lambda: evidence("native_role_http_receipts", cls.receipts))

    @classmethod
    def base(cls, service):
        return f"http://127.0.0.1:{cls.ports[service]}"

    def request(self, role, service, suffix, *, surface="owner", body=None, key=None, farm=None):
        farm = farm or self.owner["farm_id"]
        method = "GET" if body is None else "POST"
        headers = {}
        if body is not None:
            headers["Idempotency-Key"] = key or str(uuid4())
        if surface == "bff":
            url = self.url + "/v1/livestock/" + suffix
            params = {"farm_id": farm}
            if body is not None:
                headers.update({"Origin": self.url, "X-CSRF-Token": self.csrf[role]})
        else:
            url = self.base(service) + f"/v1/farms/{farm}/" + suffix
            params = None
            headers["Authorization"] = "Bearer " + self.tokens[role]
        response = self.clients[role].request(method, url, params=params, headers=headers, json=body)
        result = response.json()
        self.receipts.append({"case": self._testMethodName, "role": role, "surface": surface,
            "service": service, "method": method, "suffix": suffix, "farm_id": farm,
            "status": response.status_code, "error": result.get("error"),
            "resource_id": result.get("id"), "version": result.get("version"),
            "correlation_id": response.headers.get("x-correlation-id")})
        return response

    def create(self, service, suffix, body, *, role="owner", surface="owner", key=None):
        response = self.request(role, service, suffix, surface=surface, body=body, key=key)
        self.assertEqual(response.status_code, 201, response.text)
        self.assertEqual(response.json().get("farm_id"), self.owner["farm_id"], response.text)
        return response.json()

    def test_access_current_roles_allow_and_deny_every_declared_permission(self):
        for role, allowed in EXPECTED.items():
            session = self.clients[role].get(self.base("access") + "/v1/session",
                headers={"Authorization": "Bearer " + self.tokens[role]})
            self.assertEqual(session.status_code, 200, session.text)
            farm = next(row for row in session.json()["farms"] if row["id"] == self.owner["farm_id"])
            self.assertEqual(set(farm["permissions"]), allowed)
            for permission in sorted(ALL):
                with self.subTest(role=role, permission=permission):
                    response = self.clients[role].post(self.base("access") + "/v1/authorize",
                        headers={"Authorization": "Bearer " + self.tokens[role]},
                        json={"farm_id": self.owner["farm_id"], "permission": permission})
                    self.receipts.append({"case": self._testMethodName, "role": role,
                        "surface": "access", "permission": permission, "status": response.status_code})
                    self.assertEqual(response.status_code, 200 if permission in allowed else 403, response.text)
                    if permission in allowed:
                        self.assertEqual(response.json(), {"actor_id": self.identities[role]["actor_id"],
                            "tenant_id": self.owner["tenant_id"], "farm_id": self.owner["farm_id"], "role": role})

    def test_owners_and_canonical_bff_enforce_finite_read_and_write_matrix(self):
        animal = self.create("herd", "animals", animal_body())
        read_routes = [("herd", "animals", "herd.read"),
            ("operations", "feed-lots", "operations.read"), ("tracking", "devices", "tracking.read"),
            ("economics", "financial-records", "economics.read"), ("herd", "health/records", "health.read"),
            ("herd", "sharing/grants", "sharing.manage"), ("herd", "shared/animals", "shared.read"),
            ("herd", "shared/tasks", "shared.read"), ("tracking", "shared/map", "shared.read")]
        for surface in ("owner", "bff"):
            for role, allowed in EXPECTED.items():
                for service, suffix, permission in read_routes:
                    with self.subTest(surface=surface, role=role, method="GET", suffix=suffix):
                        response = self.request(role, service, suffix, surface=surface)
                        self.assertEqual(response.status_code, 200 if permission in allowed else 403, response.text)
                writes = [("herd", "animals", "herd.write", animal_body()),
                    ("operations", "feed-lots", "operations.write", lot_body()),
                    ("tracking", "devices", "tracking.write", {"name": "Fixture device", "provider": "manual",
                        "external_id": str(uuid4()), "qualified_species": ["goat"], "source_reference": "field sheet"}),
                    ("economics", "financial-records", "economics.write", {"kind": "invoice",
                        "ledger_owner": "local_operational", "reference": str(uuid4()), "currency": "SAR",
                        "amount": "10.00", "occurred_at": T0}),
                    ("herd", "health/records", "health.write", {"animal_id": animal["id"], "kind": "case",
                        "description": "Human observation", "source": "field sheet", "occurred_at": T0})]
                for service, suffix, permission, body in writes:
                    with self.subTest(surface=surface, role=role, method="POST", suffix=suffix):
                        response = self.request(role, service, suffix, surface=surface, body=body)
                        self.assertEqual(response.status_code, 201 if permission in allowed else 403, response.text)
                        if permission in allowed:
                            self.assertEqual(response.json()["farm_id"], self.owner["farm_id"])
                # Even the owner and manager cannot use their own token in another farm.
                for service, suffix, body in (("herd", "animals", None),
                                               ("operations", "feed-lots", lot_body())):
                    with self.subTest(surface=surface, role=role, foreign=suffix):
                        response = self.request(role, service, suffix, surface=surface, body=body,
                                                farm=self.foreign["farm_id"])
                        self.assertEqual(response.status_code, 403, response.text)

    def test_specialized_ration_approval_and_joint_clinical_permissions(self):
        lot = self.create("operations", "material-lots", {"kind": "medication", "product": "Reference product",
            "batch_ref": "clinical-v7", "supplier_ref": "signed delivery", "source": "delivery sheet",
            "received_at": T0, "quantity": "10", "unit": "mL", "location": "store",
            "total_cost": "1.00", "currency": "SAR"})
        for surface in ("owner", "bff"):
            for role in EXPECTED:
                with self.subTest(surface=surface, role=role, action="approve_ration"):
                    response = self.request(role, "operations", "rations", surface=surface, body=ration_body())
                    self.assertEqual(response.status_code, 201 if role in {"owner", "manager", "nutritionist"} else 403,
                                     response.text)
                    if response.status_code == 201:
                        self.assertEqual(response.json()["approved_by"], self.identities[role]["actor_id"])
                with self.subTest(surface=surface, role=role, action="clinical_reconciliation_read"):
                    response = self.request(role, "operations", "material-reconciliations", surface=surface)
                    self.assertEqual(response.status_code, 200 if role in {"owner", "manager"} else 403, response.text)
                with self.subTest(surface=surface, role=role, action="clinical_reconciliation_write"):
                    response = self.request(role, "operations", "material-reconciliations", surface=surface,
                        body={"lot_id": lot["id"], "administration_id": str(uuid4()), "from_location": "store",
                              "reason": "Request reconciliation only; no administration claimed"})
                    self.assertEqual(response.status_code, 201 if role in {"owner", "manager"} else 403, response.text)
                    if response.status_code == 201:
                        self.assertEqual(response.json()["status"], "pending")

    def test_sharing_management_and_shared_execution_require_actual_roles(self):
        current = datetime.now(timezone.utc)
        start, end = (current - timedelta(hours=1)).isoformat(), (current + timedelta(hours=1)).isoformat()
        execution = {"occurred_at": (current-timedelta(seconds=5)).isoformat(), "outcome": "completed",
                     "source": "worker observation", "note": "finite role matrix"}
        for surface in ("owner", "bff"):
            for role, allowed in EXPECTED.items():
                animal = self.create("herd", "animals", animal_body())
                grant_body = {"grantee_id": self.identities["collaborator"]["actor_id"], "resource_type": "animal",
                    "resource_id": animal["id"], "can_execute": False, "valid_from": start, "valid_until": end,
                    "source": "finite role matrix"}
                with self.subTest(surface=surface, role=role, action="sharing_manage"):
                    response = self.request(role, "herd", "sharing/grants", surface=surface, body=grant_body)
                    self.assertEqual(response.status_code, 201 if "sharing.manage" in allowed else 403, response.text)
                task = self.create("herd", "tasks", {"title": "Role execution fixture", "due_at": end, "source": "owner plan"})
                self.create("herd", "sharing/grants", {**grant_body, "grantee_id": self.identities[role]["actor_id"],
                    "resource_type": "task", "resource_id": task["id"], "can_execute": True})
                with self.subTest(surface=surface, role=role, action="shared_execute"):
                    response = self.request(role, "herd", "shared/tasks/" + task["id"] + "/executions",
                                            surface=surface, body=execution)
                    self.assertEqual(response.status_code, 201 if "shared.execute" in allowed else 403, response.text)
                    records = self.request("owner", "herd", "tasks/" + task["id"] + "/executions").json()["items"]
                    self.assertEqual(len(records), 1 if "shared.execute" in allowed else 0)

    def test_successful_key_is_reauthorized_after_live_membership_revocation(self):
        from services.access.app import provision

        identity = provision(self.state / "access.sqlite3", username="native-v7-revoked", password=self.password,
            display_name="Revocation fixture", role="operator", tenant_id=self.owner["tenant_id"], farm_id=self.owner["farm_id"])
        client = httpx.Client(base_url=self.url, trust_env=False, timeout=12)
        self.addCleanup(client.close)
        direct = client.post(self.base("access") + "/v1/login",
                             json={"username": identity["username"], "password": self.password})
        self.assertEqual(direct.status_code, 200, direct.text)
        public = client.post("/api/login", headers={"Origin": self.url},
                             json={"username": identity["username"], "password": self.password})
        self.assertEqual(public.status_code, 200, public.text)
        self.clients["revoked"], self.tokens["revoked"], self.csrf["revoked"] = client, direct.json()["access_token"], public.json()["csrf_token"]
        commands = []
        for surface in ("owner", "bff"):
            body, key = animal_body("revoke-" + str(uuid4())), str(uuid4())
            receipt = self.create("herd", "animals", body, role="revoked", surface=surface, key=key)
            commands.append((surface, body, key, receipt))
        with Database(self.state / "access.sqlite3").transaction() as con:
            con.execute("UPDATE memberships SET active=0 WHERE user_id=?", (identity["actor_id"],))
        for surface, body, key, receipt in commands:
            with self.subTest(surface=surface):
                denied = self.request("revoked", "herd", "animals", surface=surface, body=body, key=key)
                self.assertEqual(denied.status_code, 403, denied.text)
                persisted = self.request("owner", "herd", "animals/" + receipt["id"])
                self.assertEqual(persisted.status_code, 200, persisted.text)
                self.assertEqual(persisted.json(), receipt)

    def test_shared_resource_time_location_execution_and_revocation(self):
        current = datetime.now(timezone.utc)
        start, end = (current - timedelta(hours=1)).isoformat(), (current + timedelta(hours=1)).isoformat()
        observed = (current - timedelta(seconds=10)).isoformat()
        for surface in ("owner", "bff"):
            with self.subTest(surface=surface):
                animal = self.create("herd", "animals", animal_body())
                task = self.create("herd", "tasks", {"title": "Shared visit", "due_at": end, "source": "owner plan"})
                device = self.create("tracking", "devices", {"name": "Shared location fixture", "provider": "manual",
                    "external_id": str(uuid4()), "qualified_species": ["goat"], "source_reference": "field sheet"})
                self.create("tracking", "device-assignments", {"device_id": device["id"], "animal_id": animal["id"],
                    "effective_from": start, "expected_version": 1, "reason": "observed assignment"})
                telemetry = self.request("owner", "tracking", "telemetry:batch", body={"events": [{
                    "provider_event_id": str(uuid4()), "device_id": device["id"], "observed_at": observed,
                    "kind": "position", "latitude": "15.3", "longitude": "44.1", "accuracy_m": None}]})
                self.assertEqual(telemetry.status_code, 201, telemetry.text)
                grant_body = {"grantee_id": self.identities["collaborator"]["actor_id"], "resource_type": "animal",
                    "resource_id": animal["id"], "can_execute": False, "valid_from": start, "valid_until": end,
                    "source": "finite native acceptance grant"}
                grant = self.create("herd", "sharing/grants", grant_body)
                visible = self.request("collaborator", "herd", "shared/animals", surface=surface).json()["items"]
                shared = next(row for row in visible if row["id"] == animal["id"])
                self.assertEqual(set(shared), {"id", "farm_id", "tag", "species", "sex", "status", "purpose", "can_locate"})
                self.assertFalse(shared["can_locate"])
                points = self.request("collaborator", "tracking", "shared/map", surface=surface).json()["items"]
                self.assertNotIn(animal["id"], [row["animal_id"] for row in points])
                self.create("herd", "sharing/grants/" + grant["id"] + "/revoke", {"expected_version": 1, "reason": "change grant"})
                self.create("herd", "sharing/grants", {**grant_body, "can_locate": True})
                points = self.request("collaborator", "tracking", "shared/map", surface=surface).json()["items"]
                self.assertIn(animal["id"], [row["animal_id"] for row in points])
                execution = {"occurred_at": observed, "outcome": "completed", "source": "worker observation", "note": "visited"}
                target = "shared/tasks/" + task["id"] + "/executions"
                task_grant_body = {**grant_body, "resource_type": "task", "resource_id": task["id"]}
                task_grant = self.create("herd", "sharing/grants", task_grant_body)
                self.assertEqual(self.request("collaborator", "herd", target, surface=surface, body=execution).status_code, 404)
                self.create("herd", "sharing/grants/" + task_grant["id"] + "/revoke", {"expected_version": 1, "reason": "change grant"})
                task_grant = self.create("herd", "sharing/grants", {**task_grant_body, "can_execute": True})
                key = str(uuid4())
                accepted = self.create("herd", target, execution, role="collaborator", surface=surface, key=key)
                repeat = self.request("collaborator", "herd", target, surface=surface, body=execution, key=key)
                self.assertEqual(repeat.status_code, 200, repeat.text)
                self.assertEqual(repeat.json(), accepted)
                self.create("herd", "sharing/grants/" + task_grant["id"] + "/revoke", {"expected_version": 1, "reason": "permission withdrawn"})
                revoked = self.request("collaborator", "herd", target, surface=surface, body=execution, key=key)
                self.assertEqual(revoked.status_code, 404, revoked.text)
                records = self.request("owner", "herd", "tasks/" + task["id"] + "/executions").json()["items"]
                self.assertEqual([row["id"] for row in records], [accepted["id"]])
                for phase, since, until in (("expired", current-timedelta(hours=3), current-timedelta(hours=2)),
                                            ("scheduled", current+timedelta(hours=2), current+timedelta(hours=3))):
                    hidden = self.create("herd", "animals", animal_body())
                    self.create("herd", "sharing/grants", {**grant_body, "resource_id": hidden["id"],
                        "valid_from": since.isoformat(), "valid_until": until.isoformat()})
                    visible = self.request("collaborator", "herd", "shared/animals", surface=surface).json()["items"]
                    self.assertNotIn(hidden["id"], [row["id"] for row in visible], phase)


class PostgresRoleConcurrencyV7Tests(unittest.TestCase):
    """Two actual PG transactions overlap; owner/BFF HTTP uses real local Access."""

    @classmethod
    def setUpClass(cls):
        from cli import administer, parser
        from services.access.app import create_app as access_app
        from services.herd.app import create_app as herd_app
        from services.operations.app import create_app as operations_app
        from services.web.app import create_app as web_app
        from tools.pg_migrate import migrate

        postgres_fixture.PostgresTests.setUpClass.__func__(cls)
        owner_dsn, access_dsn, role = cls.lab.provision("v7_access")
        migrate(owner_dsn, role, "access")
        maintenance = Path(cls.temp.name) / "access-owner.dsn"
        maintenance.write_text(owner_dsn); maintenance.chmod(0o600)
        secret = Path(cls.temp.name) / "access-password"
        password = secrets.token_urlsafe(34)
        secret.write_text(password); secret.chmod(0o600)
        actor = administer(parser().parse_args(["bootstrap", "--owner-dsn-file", str(maintenance),
            "--username", "pg-v7-owner", "--password-file", str(secret), "--tenant-name", "Native PG tenant",
            "--farm-name", "Native PG farm", "--outbox-scopes-file", str(Path(cls.temp.name) / "relay/scopes.json")]))
        cls.scope = Principal(actor["actor_id"], actor["tenant_id"], actor["farm_id"], "owner")
        owner, app, cls.supply_role = cls.lab.provision("v7_supply")
        migrate(owner, cls.supply_role, "operations")
        cls.supply_dsn, cls.supply_db = app, Database(app)
        import psycopg
        contexts = []
        for service, dsn in (("herd", cls.app), ("operations", cls.supply_dsn), ("access", access_dsn)):
            with psycopg.connect(dsn) as con:
                version, current_role = con.execute("SELECT current_setting('server_version'),current_user").fetchone()
                restrictions = con.execute("SELECT rolsuper,rolbypassrls,rolcreatedb,rolcreaterole,rolreplication "
                                           "FROM pg_roles WHERE rolname=current_user").fetchone()
                if restrictions != (False, False, False, False, False):
                    raise AssertionError((service, restrictions))
                migration = con.execute("SELECT service,declared_hash,sql_hash,catalog_hash,app_role "
                                        "FROM livestock_migration WHERE version=1").fetchone()
                policies = con.execute("SELECT relname,relrowsecurity,relforcerowsecurity, "
                    "pg_get_userbyid(relowner)=current_user FROM pg_class WHERE relnamespace='public'::regnamespace "
                    "AND relkind='r' ORDER BY relname").fetchall()
                contexts.append({"service": service, "server_version": version, "application_role": current_role,
                    "role_flags": dict(zip(("superuser", "bypass_rls", "create_db", "create_role", "replication"), restrictions)),
                    "migration": dict(zip(("service", "declared_hash", "sql_hash", "catalog_hash", "application_role"), migration)),
                    "tables": [dict(zip(("name", "rls_enabled", "rls_forced", "application_owns_table"), row)) for row in policies]})
        evidence("restricted_postgres_context", contexts)
        access = access_app(access_dsn, clock=lambda: NOW)
        atransport = httpx.ASGITransport(app=access, raise_app_exceptions=False)
        aclient = AccessClient("http://access.test", transport=atransport)
        herd = herd_app(cls.app, aclient, attachment_dir=Path(cls.temp.name) / "media", clock=lambda: NOW)
        htransport = httpx.ASGITransport(app=herd, raise_app_exceptions=False)
        supply = operations_app(app, aclient, HerdClient("http://herd.test", transport=htransport), clock=lambda: NOW)
        otransport = httpx.ASGITransport(app=supply, raise_app_exceptions=False)
        web = web_app(access_url="http://access.test", herd_url="http://herd.test", operations_url="http://supply.test",
            public_origin=ORIGIN, allow_insecure_local=True,
            transports={"access": atransport, "herd": htransport, "operations": otransport})
        cls.transports = {"access": atransport, "herd": htransport, "operations": otransport,
                          "web": httpx.ASGITransport(app=web, raise_app_exceptions=False)}
        async def login():
            async with httpx.AsyncClient(transport=atransport, base_url="http://access.test") as client:
                direct = await client.post("/v1/login", json={"username": "pg-v7-owner", "password": password})
                if direct.status_code != 200:
                    raise AssertionError(direct.text)
            async with httpx.AsyncClient(transport=cls.transports["web"], base_url=ORIGIN) as client:
                public = await client.post("/api/login", headers={"Origin": ORIGIN},
                                           json={"username": "pg-v7-owner", "password": password})
                if public.status_code != 200:
                    raise AssertionError(public.text)
                return direct.json()["access_token"], dict(client.cookies), public.json()["csrf_token"]
        cls.token, cls.cookies, cls.csrf = asyncio.run(login())

    def request(self, service, suffix, body=None, *, surface="owner", key=None):
        async def send():
            selected = "web" if surface == "bff" else service
            headers, params = {}, None
            if body is not None:
                headers["Idempotency-Key"] = key or str(uuid4())
            if surface == "bff":
                path = "/v1/livestock/" + suffix
                params = {"farm_id": self.scope.farm_id}
                headers.update({"Origin": ORIGIN, "X-CSRF-Token": self.csrf})
            else:
                path = f"/v1/farms/{self.scope.farm_id}/" + suffix
                headers["Authorization"] = "Bearer " + self.token
            async with httpx.AsyncClient(transport=self.transports[selected], base_url=ORIGIN,
                                         cookies=self.cookies if surface == "bff" else None) as client:
                return await client.request("GET" if body is None else "POST", path, params=params,
                                            headers=headers, json=body)
        return asyncio.run(send())

    def create(self, service, suffix, body):
        response = self.request(service, suffix, body)
        self.assertEqual(response.status_code, 201, response.text)
        return response.json()

    def concurrent(self, service, requests):
        """Observe both clients waiting on PG's real scoped lock before release."""
        import psycopg

        database, name, role = (self.db, "herd", self.role) if service == "herd" else (
            self.supply_db, "v7_supply", self.supply_role)
        ready = threading.Barrier(3)
        commands = [{**item, "key": str(uuid4()), "surface": surface}
                    for item, surface in zip(requests, ("owner", "bff"))]
        def worker(command):
            ready.wait(timeout=10)
            return self.request(service, command["suffix"], command["body"],
                                surface=command["surface"], key=command["key"])
        waiting = []
        with ThreadPoolExecutor(max_workers=2) as pool:
            with database.transaction(principal=self.scope):
                futures = [pool.submit(worker, command) for command in commands]
                ready.wait(timeout=10)
                deadline = time.monotonic() + 10
                with psycopg.connect(self.lab.admin_dsn(name), autocommit=True) as observer:
                    while time.monotonic() < deadline:
                        rows = observer.execute("SELECT pid,usename,datname,state,wait_event_type,wait_event "
                            "FROM pg_stat_activity WHERE datname=%s AND usename=%s AND wait_event_type='Lock' "
                            "AND wait_event='advisory'", (name, role)).fetchall()
                        if len(rows) >= 2:
                            waiting = [dict(zip(("pid", "role", "database", "state", "wait_type", "wait_event"), row))
                                       for row in rows]
                            break
                        if any(future.done() for future in futures):
                            break
                        time.sleep(.025)
            responses = [future.result(timeout=20) for future in futures]
        receipt = {"case": self._testMethodName, "backend": "native PostgreSQL", "transport": "actual ASGI HTTP",
            "authenticated_role": "owner", "overlapping_blocked_sessions": waiting,
            "commands": [{**command, "status": response.status_code, "receipt": response.json(),
                          "correlation_id": response.headers.get("x-correlation-id")}
                         for command, response in zip(commands, responses)]}
        evidence(self._testMethodName, receipt)
        self.assertGreaterEqual(len(waiting), 2, receipt)
        self.assertEqual(sorted(response.status_code for response in responses), [201, 409], receipt)
        winner = next(i for i, response in enumerate(responses) if response.status_code == 201)
        loser = 1 - winner
        self.assertEqual(responses[loser].json()["error"]["code"].lower(), "version_conflict", receipt)
        self.assertTrue(responses[loser].json()["error"]["correlation_id"])
        for i in (winner, loser):
            command = commands[i]
            replay = self.request(service, command["suffix"], command["body"],
                                  surface=command["surface"], key=command["key"])
            self.assertEqual(replay.status_code, 200 if i == winner else 409, replay.text)
            if i == winner:
                self.assertEqual(replay.json(), responses[i].json())
        with closing(database.connect(principal=self.scope)) as con:
            table, field = ("herd_idempotency", "key") if service == "herd" else ("idempotency", "request_key")
            keys = [row[field] for row in con.execute(f"SELECT {field} FROM {table} WHERE {field} IN (?,?)",
                                                     tuple(command["key"] for command in commands))]
            self.assertEqual(keys, [commands[winner]["key"]])
            outbox = [json.loads(row["envelope_json"]) for row in con.execute("SELECT envelope_json FROM domain_outbox")]
            matches = [row for row in outbox if row["operation_id"] in {command["key"] for command in commands}]
            self.assertEqual([row["operation_id"] for row in matches], [commands[winner]["key"]])
        receipt["replay_statuses"] = [200 if i == winner else 409 for i in range(2)]
        receipt["persisted_success_keys"] = keys
        receipt["committed_outbox"] = matches
        evidence(self._testMethodName, receipt)
        return commands[winner], responses[winner].json(), commands[loser]

    def test_same_animal_two_group_transfers_have_one_membership(self):
        animal = self.create("herd", "animals", animal_body())
        groups = [self.create("herd", "groups", {"name": name, "species": "goat",
                   "counted_headcount": 0, "effective_at": T0}) for name in ("Source", "Target A", "Target B")]
        self.create("herd", "groups/" + groups[0]["id"] + "/moves", {"animal_id": animal["id"],
            "expected_animal_version": 1, "from_group_id": None, "expected_source_version": None,
            "expected_version": 1, "effective_at": T1})
        before = self.request("herd", "headcount").json()
        body = {"animal_id": animal["id"], "expected_animal_version": 2, "from_group_id": groups[0]["id"],
                "expected_source_version": 2, "expected_version": 1, "effective_at": T2}
        winner, receipt, _ = self.concurrent("herd", [{"suffix": "groups/" + row["id"] + "/moves", "body": body}
                                                     for row in groups[1:]])
        self.assertEqual((receipt["animal_id"], receipt["animal_version"], receipt["farm_id"]),
                         (animal["id"], 3, self.scope.farm_id))
        snapshots = [self.request("herd", "groups/" + row["id"] + "/snapshot").json() for row in groups]
        self.assertEqual(snapshots[0]["animal_ids"], [])
        self.assertEqual(sum(animal["id"] in row["animal_ids"] for row in snapshots), 1)
        self.assertEqual(next(row["id"] for row in snapshots if animal["id"] in row["animal_ids"]), receipt["id"])
        self.assertEqual(sum(row["total_headcount"] for row in snapshots), 1)
        self.assertEqual(self.request("herd", "headcount").json()["total_headcount"], before["total_headcount"])
        with closing(self.db.connect(principal=self.scope)) as con:
            history = [dict(row) for row in con.execute("SELECT animal_version,group_id FROM core_memberships "
                "WHERE animal_id=? ORDER BY animal_version", (animal["id"],))]
            self.assertEqual(history, [{"animal_version": 2, "group_id": groups[0]["id"]},
                                      {"animal_version": 3, "group_id": receipt["id"]}])
            self.assertEqual(con.execute("SELECT COUNT(*) FROM herd_audit WHERE event_type='membership.changed' "
                "AND resource_id IN (?,?)", (groups[1]["id"], groups[2]["id"])).fetchone()[0], 1)
        evidence("same_animal_group_final_state", {"winning_command": winner, "snapshots": snapshots,
                                                  "membership_history": history})

    def test_group_reconciliation_same_version_has_one_committed_receipt(self):
        group = self.create("herd", "groups", {"name": "Observed anonymous pair", "species": "goat",
                            "counted_headcount": 2, "effective_at": T0})
        before = self.request("herd", "headcount").json()["total_headcount"]
        suffix = "groups/" + group["id"] + "/reconcile"
        _, receipt, _ = self.concurrent("herd", [{"suffix": suffix, "body": {
            "animals": [animal_body(tag)], "expected_version": 1, "effective_at": T1}}
            for tag in ("PG-GROUP-A-" + str(uuid4()), "PG-GROUP-B-" + str(uuid4()))])
        self.assertEqual((receipt["version"], receipt["counted_headcount"], receipt["identified_headcount"],
                          receipt["total_headcount"], receipt["farm_id"]), (2, 1, 1, 2, self.scope.farm_id))
        self.assertEqual(self.request("herd", "headcount").json()["total_headcount"], before)
        latest = self.request("herd", "groups/" + group["id"] + "/snapshot", surface="bff").json()
        self.assertEqual(latest["animal_ids"], [receipt["animals"][0]["id"]])
        with closing(self.db.connect(principal=self.scope)) as con:
            self.assertEqual(con.execute("SELECT COUNT(*) FROM core_group_states WHERE group_id=?", (group["id"],)).fetchone()[0], 2)
            self.assertEqual(con.execute("SELECT COUNT(*) FROM herd_audit WHERE event_type='group.reconciled' AND resource_id=?",
                                         (group["id"],)).fetchone()[0], 1)

    def test_ration_revision_same_version_preserves_winner_and_history(self):
        ration = self.create("operations", "rations", ration_body())
        suffix = "rations/" + ration["id"] + "/versions"
        winner, receipt, _ = self.concurrent("operations", [{"suffix": suffix, "body": ration_body(
            source=source, expected_version=1)} for source in ("recorded revision A", "recorded revision B")])
        self.assertEqual((receipt["id"], receipt["version"], receipt["source"], receipt["farm_id"]),
                         (ration["id"], 2, winner["body"]["source"], self.scope.farm_id))
        versions = [row for row in self.request("operations", "rations", surface="bff").json()["items"]
                    if row["id"] == ration["id"]]
        self.assertEqual(versions, [ration, receipt])
        with closing(self.supply_db.connect(principal=self.scope)) as con:
            self.assertEqual(con.execute("SELECT COUNT(*) FROM audit_events WHERE event_type='ration.version_recorded' "
                                         "AND entity_id=?", (ration["id"],)).fetchone()[0], 2)

    def test_stock_same_version_preserves_quantity_cost_and_single_movement(self):
        lot = self.create("operations", "feed-lots", lot_body())
        suffix = "feed-lots/" + lot["id"] + "/movements"
        winner, receipt, _ = self.concurrent("operations", [{"suffix": suffix, "body": {"kind": "waste",
            "quantity": quantity, "unit": "kg", "expected_version": 1, "reason": "measured loss",
            "occurred_at": T1}} for quantity in ("2", "3")])
        quantity = Decimal(winner["body"]["quantity"])
        self.assertEqual((receipt["lot_id"], receipt["lot_version"], receipt["farm_id"]), (lot["id"], 2, self.scope.farm_id))
        self.assertEqual(Decimal(receipt["quantity_kg"]), quantity)
        self.assertEqual(Decimal(receipt["cost"]), quantity * 3)
        latest = next(row for row in self.request("operations", "feed-lots", surface="bff").json()["items"] if row["id"] == lot["id"])
        self.assertEqual(latest["version"], 2)
        self.assertEqual(Decimal(latest["remaining_quantity_kg"]), Decimal(10) - quantity)
        self.assertEqual(Decimal(latest["remaining_cost"]) + Decimal(receipt["cost"]), Decimal("30.00"))
        with closing(self.supply_db.connect(principal=self.scope)) as con:
            self.assertEqual(con.execute("SELECT COUNT(*) FROM supply_movements WHERE lot_id=?", (lot["id"],)).fetchone()[0], 1)
            self.assertEqual(con.execute("SELECT COUNT(*) FROM audit_events WHERE event_type='stock.movement_recorded' "
                                         "AND entity_id=?", (receipt["id"],)).fetchone()[0], 1)
        evidence("stock_final_state", {"receipt": receipt, "lot": latest})


if __name__ == "__main__":
    unittest.main()
