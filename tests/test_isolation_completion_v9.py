"""A11/I04: finite populated-resource isolation over six native HTTP services.

Every domain fact is written through its actual owner. Only account provisioning
and membership setup use the administrative fixture. The three scopes are one
farm, another farm in the same tenant, and a farm in a different tenant. This is
SQLite/TCP evidence; it does not extend the earlier restricted-role PG witness.
"""
import base64
from contextlib import ExitStack, closing
from datetime import datetime, timedelta, timezone
import hashlib
import json
import os
from pathlib import Path
import socket
import sqlite3
import subprocess
import sys
import tempfile
import time
import unittest
from urllib.parse import parse_qsl, urlsplit
from uuid import uuid4

import httpx


ROOT = Path(__file__).resolve().parents[1]
T0 = "2026-12-01T08:00:00Z"
T1 = "2026-12-02T08:00:00Z"
T2 = "2026-12-03T08:00:00Z"
T3 = "2026-12-04T08:00:00Z"
SERVICES = ("herd", "operations", "tracking", "economics")
RING = [["44.0", "15.0"], ["44.2", "15.0"], ["44.2", "15.2"],
        ["44.0", "15.2"], ["44.0", "15.0"]]


def animal_body(tag):
    return {"tag": tag, "species": "goat", "sex": "female", "breed": None,
            "dam_id": None, "sire_id": None, "birth": {"mode": "unknown"}}


def values(value):
    """All scalar values, used for structural foreign-ID exclusion assertions."""
    if isinstance(value, dict):
        return {part for item in value.values() for part in values(item)}
    if isinstance(value, list):
        return {part for item in value for part in values(item)}
    return {value} if isinstance(value, str) else set()


def evidence(name, value):
    directory = os.environ.get("LIVESTOCK_ISOLATION_EVIDENCE_DIR") or os.environ.get("LIVESTOCK_RUNTIME_EVIDENCE_DIR")
    if directory:
        root = Path(directory)
        root.mkdir(parents=True, exist_ok=True)
        (root / (name + ".json")).write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n")


class NativeIsolationFixture:
    """One unique /tmp stack per class; never shares a database with another test."""

    @classmethod
    def setUpClass(cls):
        from cli import administer, parser
        from runtime import DEFAULT_PORTS
        from services.access.app import provision

        cls.temporary = tempfile.TemporaryDirectory(prefix="livestock-isolation-v9-", dir="/tmp")
        cls.root = Path(cls.temporary.name)
        cls.state = cls.root / "state"
        cls.state.mkdir()
        cls.password = "Synthetic isolation fixture password 29!"
        secret = cls.root / "fixture-password"
        secret.write_text(cls.password)
        secret.chmod(0o600)
        cls.owner = administer(parser().parse_args(["bootstrap", "--db", str(cls.state / "access.sqlite3"),
            "--username", "browser-owner", "--password-file", str(secret),
            "--tenant-name", "Isolation tenant A", "--farm-name", "Isolation farm A"]))
        cls.identities = {"a": {**cls.owner, "username": "browser-owner"}}
        cls.identities["b"] = provision(cls.state / "access.sqlite3", username="isolation-owner-b",
            password=cls.password, display_name="Same tenant farm B", role="owner",
            tenant_id=cls.owner["tenant_id"], farm_name="Isolation farm B")
        cls.identities["c"] = provision(cls.state / "access.sqlite3", username="isolation-owner-c",
            password=cls.password, display_name="Different tenant farm C", role="owner",
            tenant_name="Isolation tenant C", farm_name="Isolation farm C")
        cls.identities["collaborator"] = provision(cls.state / "access.sqlite3", username="isolation-collaborator",
            password=cls.password, display_name="Shared account", role="collaborator",
            tenant_id=cls.owner["tenant_id"], farm_id=cls.owner["farm_id"])
        cls.identities["multi"] = provision(cls.state / "access.sqlite3", username="isolation-multifarm",
            password=cls.password, display_name="Multi farm owner", role="owner",
            tenant_id=cls.owner["tenant_id"], farm_id=cls.owner["farm_id"])
        with closing(sqlite3.connect(cls.state / "access.sqlite3")) as con, con:
            for name in ("multi", "collaborator"):
                role = "owner" if name == "multi" else "collaborator"
                con.execute("INSERT INTO memberships(tenant_id,farm_id,user_id,role) VALUES (?,?,?,?)",
                            (cls.owner["tenant_id"], cls.identities["b"]["farm_id"], cls.identities[name]["actor_id"],
                             role if role == "owner" else "viewer"))
                if role == "collaborator":
                    con.execute("INSERT INTO role_profiles(tenant_id,farm_id,user_id,role) VALUES (?,?,?,?)",
                                (cls.owner["tenant_id"], cls.identities["b"]["farm_id"], cls.identities[name]["actor_id"], role))
        with ExitStack() as held:
            cls.ports = {}
            for name in DEFAULT_PORTS:
                sock = held.enter_context(socket.socket())
                sock.bind(("127.0.0.1", 0))
                cls.ports[name] = sock.getsockname()[1]
        cls.logs = cls.root / "logs"
        command = [sys.executable, "-B", "-m", "cli", "serve", "--state-dir", str(cls.state),
                   "--log-dir", str(cls.logs), "--ready-timeout", "40", "--duration", "600"]
        for name, port in cls.ports.items():
            command.extend(["--" + name + "-port", str(port)])
        env = {key: os.environ[key] for key in ("PATH", "LANG", "LC_ALL") if key in os.environ}
        env["PYTHONDONTWRITEBYTECODE"] = "1"
        # This fixture dispatches explicit authenticated source events below.
        # Keep the optional background relay idle so before/after hashes cannot
        # include unrelated delivery acknowledgements during a denied command.
        scopes = cls.root / "manual-dispatch-scopes.json"
        scopes.write_text("[]\n")
        scopes.chmod(0o600)
        env["LIVESTOCK_OUTBOX_SCOPES_FILE"] = str(scopes)
        cls.process = subprocess.Popen(command, cwd=ROOT, env=env, stdout=subprocess.PIPE,
                                       stderr=subprocess.PIPE, text=True)
        cls.addClassCleanup(cls.stop_stack)
        deadline = time.monotonic() + 45
        state = {}
        while time.monotonic() < deadline and cls.process.poll() is None:
            paths = list(cls.logs.glob("*/process-state.json"))
            if paths:
                try:
                    state = json.loads(paths[0].read_text())
                except ValueError:
                    pass
            if state.get("event") == "ready":
                break
            time.sleep(.1)
        if state.get("event") != "ready":
            raise RuntimeError("Isolation native stack failed readiness: " + str(state))
        cls.url = cls.base("web")
        cls.clients, cls.tokens, cls.csrf, cls.http_receipts, cls.seeded = {}, {}, {}, [], {}
        cls.route_catalog = []
        cls.addClassCleanup(lambda: evidence(cls.__name__ + "_http", {
            "transport": "six_native_http_processes", "engine": "sqlite", "synthetic": True,
            "native_launch_source_sha256": state.get("source_sha256"),
            "route_catalog": cls.route_catalog, "requests": cls.http_receipts}))
        for name, identity in cls.identities.items():
            client = httpx.Client(base_url=cls.url, timeout=12, trust_env=False)
            cls.addClassCleanup(client.close)
            direct = client.post(cls.base("access") + "/v1/login",
                                 json={"username": identity["username"], "password": cls.password})
            public = client.post("/api/login", headers={"Origin": cls.url},
                                 json={"username": identity["username"], "password": cls.password})
            if direct.status_code != 200 or public.status_code != 200:
                raise AssertionError((name, direct.status_code, public.status_code))
            cls.clients[name], cls.tokens[name], cls.csrf[name] = client, direct.json()["access_token"], public.json()["csrf_token"]
        for service in SERVICES:
            schema = cls.clients["a"].get(cls.base(service) + "/openapi.json")
            if schema.status_code != 200:
                raise AssertionError((service, "live route inventory", schema.status_code))
            cls.route_catalog.extend({"service": service, "method": method.upper(), "path": path}
                for path, methods in schema.json()["paths"].items() if path.startswith("/v1/farms/")
                for method in methods if method in {"get", "post", "put", "patch", "delete"})
        for name in ("a", "b", "c"):
            cls.seeded[name] = cls.seed(name)

    @classmethod
    def stop_stack(cls):
        if cls.process.poll() is None:
            cls.process.terminate()
        cls.process.communicate(timeout=20)
        cls.temporary.cleanup()

    @classmethod
    def base(cls, service):
        return f"http://127.0.0.1:{cls.ports[service]}"

    @classmethod
    def request(cls, identity, service, suffix, *, body=None, key=None, farm=None,
                surface="owner", purpose="fixture", expected=None):
        farm = farm or cls.identities[identity]["farm_id"]
        parts = urlsplit("/" + suffix.lstrip("/"))
        suffix_path = parts.path.lstrip("/")
        params = dict(parse_qsl(parts.query))
        headers = {}
        method = "GET" if body is None else "POST"
        if body is not None:
            headers["Idempotency-Key"] = key or str(uuid4())
        if surface == "owner":
            url = cls.base(service) + "/v1/farms/" + farm + "/" + suffix_path
            headers["Authorization"] = "Bearer " + cls.tokens[identity]
        else:
            if suffix_path.startswith("outbox"):
                suffix_path = {"herd": "core", "operations": "supply", "tracking": "tracking"}[service] + "/" + suffix_path
            if surface == "bff":
                url = cls.url + "/v1/livestock/" + suffix_path
                params["farm_id"] = farm
            else:
                url = cls.url + "/api/farms/" + farm + "/" + suffix_path
            headers.update({"Origin": cls.url, "X-CSRF-Token": cls.csrf[identity]})
        response = cls.clients[identity].request(method, url, params=params, headers=headers, json=body)
        try:
            result = response.json()
        except ValueError:
            result = {}
        cls.http_receipts.append({"purpose": purpose, "identity": identity, "service": service,
            "surface": surface, "method": method, "suffix": suffix, "farm_id": farm,
            "request_body": body, "operation_id": headers.get("Idempotency-Key"),
            "status": response.status_code, "expected_status": expected,
            "response_id": result.get("id"), "response_sha256": hashlib.sha256(response.content).hexdigest(),
            "error": result.get("error"), "correlation_id": response.headers.get("x-correlation-id")})
        if expected is not None and response.status_code != expected:
            raise AssertionError((purpose, service, suffix, response.status_code, expected, response.text))
        return response

    @classmethod
    def seed(cls, identity):
        marker = "ISOLATION-V9-" + identity.upper()
        factor = {"a": 1, "b": 2, "c": 3}[identity]
        records = {"marker": marker, "factor": factor}

        def create(name, service, suffix, body, expected=201):
            result = cls.request(identity, service, suffix, body=body,
                                 expected=expected, purpose="seed:" + name).json()
            records[name] = result
            return result

        a = create("animal", "herd", "animals", animal_body(marker + "-animal"))
        for name, quantity, observed in (("first_weight", "40", T0), ("last_weight", "42", T2)):
            create(name, "herd", "animals/" + a["id"] + "/weights", {"quantity": quantity, "unit": "kg",
                "observed_at": observed, "method": "fixture scale", "source": marker, "measurement_basis": "measured"})
        g = create("group", "herd", "groups", {"name": marker + "-group", "species": "goat",
                                                "counted_headcount": 2, "effective_at": T0})
        create("sample_weight", "herd", "groups/" + g["id"] + "/sample-weights", {"quantity": "35", "unit": "kg",
            "sample_size": 1, "observed_at": T1, "method": "fixture sample", "source": marker})
        birth = create("birth", "herd", "births", {"dam_id": a["id"], "sire_id": None, "occurred_at": T0,
            "offspring_count": 1, "offspring": [{"sex": "female", "tag": marker + "-offspring", "breed": None}], "source": marker})
        create("reproduction", "herd", "reproduction", {"animal_id": a["id"], "kind": "pregnancy",
            "occurred_at": "2026-11-01T08:00:00Z", "description": marker, "source": marker})
        cycle = create("lactation", "herd", "milk/lactations", {"animal_id": a["id"], "birth_id": birth["id"],
            "started_at": T0, "source": marker})
        create("dry_off", "herd", "milk/lactations/" + cycle["id"] + "/dry-off-plans", {
            "expected_version": 1, "planned_for": "2027-01-01T08:00:00Z", "source": marker, "reason": marker})
        obs = create("milk_observation", "herd", "milk/observations", {"level": "individual", "subject_id": a["id"],
            "quantity": "10", "unit": "L", "interval_start": T0, "interval_end": T1, "source": marker,
            "disposition": "produced", "lactation_id": cycle["id"], "species": "goat", "activity": "milk"})
        create("quality", "herd", "milk/quality", {"observation_id": obs["id"], "sample_ref": marker,
            "laboratory": "synthetic laboratory", "analyte": "fat", "quantity": "4", "unit": "%", "observed_at": T1, "source": marker})
        milk = create("milk_session", "herd", "milk/sessions", {"session_ref": marker, "level": "individual",
            "subject_id": a["id"], "species": "goat", "activity": "dairy", "quantity": "12", "unit": "L",
            "interval_start": T1, "interval_end": T2, "source": marker, "lactation_id": cycle["id"]})
        create("milk_disposition", "herd", "milk/sessions/" + milk["id"] + "/dispositions", {
            "expected_version": 1, "disposition": "calf_internal", "quantity": "1", "unit": "L",
            "occurred_at": T2, "source": marker, "reference": marker, "reason": marker})
        health = create("health", "herd", "health/records", {"animal_id": a["id"], "kind": "observation",
            "occurred_at": T0, "source": marker, "description": marker})
        policy = create("withdrawal_policy", "herd", "health/withdrawal-policies", {"species": "goat",
            "product": marker, "market": "fixture market", "version_label": "v1", "source": marker,
            "qualified_by": "synthetic qualification", "reference": marker, "effective_at": T0})
        actual = create("administration", "herd", "health/records", {"animal_id": a["id"], "kind": "administration",
            "occurred_at": T1, "source": marker, "description": marker, "product": marker, "market": "fixture market"})
        create("withdrawal_decision", "herd", "health/withdrawal-decisions", {"administration_id": actual["id"],
            "expected_version": 1, "policy_id": policy["id"], "decision": "held", "reviewed_at": T2,
            "reviewer_qualification_ref": "synthetic qualification", "reference": marker, "reason": marker, "source": marker})
        follow = create("followup", "herd", "follow-up/cases", {"animal_id": a["id"], "category": "clinical",
            "source_kind": "health_observation", "source_id": health["id"], "expected_source_version": 1,
            "opened_at": T1, "source": marker, "note": marker, "task_title": marker + "-clinical", "due_at": T3})
        create("followup_outcome", "herd", "follow-up/cases/" + follow["id"] + "/outcomes", {
            "expected_version": 1, "occurred_at": T2, "source": marker, "outcome": "uncertain",
            "task_outcome": "partial", "note": marker})
        boundary = create("boundary", "herd", "boundaries", {"name": marker + "-boundary", "ring": RING,
                                                               "effective_at": T0, "source": marker})
        for name, kind in (("housing_facility", "housing"), ("water_facility", "water")):
            create(name, "herd", "facilities", {"kind": kind, "name": marker + "-" + kind,
                "capacity_headcount": 20, "effective_at": T0, "source": marker})
        create("occupancy", "herd", "housing/occupancies", {"facility_id": records["housing_facility"]["id"],
            "facility_version": 1, "subject_type": "individual", "subject_id": a["id"], "starts_at": T1,
            "ends_at": None, "observed_headcount": 1, "source": marker})
        create("water", "herd", "watering/observations", {"facility_id": records["water_facility"]["id"],
            "facility_version": 1, "group_id": g["id"], "observed_at": T1, "kind": "inspection",
            "quantity": None, "unit": None, "observed_headcount": 2, "source": marker, "note": marker})
        contract = create("grazing_contract", "herd", "grazing/contracts", {"group_id": g["id"], "pasture": marker,
            "counterparty": marker, "reference": marker, "starts_at": T0, "ends_at": T3, "contracted_headcount": 2,
            "source": marker, "boundary_id": boundary["id"], "boundary_version": 1})
        plan = create("grazing_plan", "herd", "grazing/plans", {"group_id": g["id"], "pasture": marker,
            "starts_at": T0, "ends_at": T3, "source": marker, "contract_id": contract["id"],
            "boundary_id": boundary["id"], "boundary_version": 1})
        create("grazing_assignment", "herd", "grazing/assignments", {"plan_id": plan["id"], "effective_at": T1,
            "ends_at": T2, "source": marker, "observed_headcount": 2})
        task = create("task", "herd", "tasks", {"title": marker + "-task", "due_at": T3, "source": marker, "plan_id": plan["id"]})
        create("execution", "herd", "tasks/" + task["id"] + "/executions", {
            "occurred_at": T2, "source": marker, "outcome": "completed", "note": marker})
        for name, resource in (("animal", a), ("group", g), ("task", task)):
            create("attachment_" + name, "herd", "attachments", {"resource_type": name, "resource_id": resource["id"],
                "media_type": "text/plain", "content_base64": base64.b64encode((marker + "-" + name + "-bytes").encode()).decode()})
        ration = create("ration", "operations", "rations", {"name": marker + "-ration", "species": "goat",
            "activity": "dairy", "state": "approved", "source": marker,
            "components": [{"name": "hay", "quantity": "4", "unit": "kg"}],
            "analysis": {"source": marker, "dry_matter_percent": "80"}})
        lot = create("lot", "operations", "feed-lots", {"name": marker + "-lot", "quantity": "10", "unit": "kg",
            "total_cost": str(30 * factor) + ".00", "currency": "SAR", "received_at": T0})
        issue = create("issue", "operations", "feed-issues", {"animal_id": a["id"], "lot_id": lot["id"],
            "quantity": "4", "unit": "kg", "occurred_at": T1, "note": marker})
        create("feeding", "operations", "feedings", {"ration_id": ration["id"], "ration_version": 1,
            "animal_id": a["id"], "occurred_at": T2, "activity": "dairy", "unit": "kg", "provided": "4",
            "leftover": "1", "waste": "0", "interval_start": T0, "interval_end": T2, "feed_issue_ids": [issue["id"]],
            "source": marker, "measurement_basis": "measured_mass_balance", "coverage": "complete_interval"})
        material = create("material_lot", "operations", "material-lots", {"kind": "medication", "product": marker,
            "batch_ref": marker, "supplier_ref": marker, "source": marker, "location": "store", "received_at": T0,
            "quantity": "10", "unit": "mL", "total_cost": "5.00", "currency": "SAR"})
        create("material_movement", "operations", "material-lots/" + material["id"] + "/movements", {
            "kind": "transfer", "from_location": "store", "to_location": "field", "quantity": "1", "unit": "mL",
            "expected_version": 1, "occurred_at": T1, "reason": marker})
        create("reconciliation", "operations", "material-reconciliations", {"lot_id": material["id"],
            "administration_id": actual["id"], "from_location": "store", "reason": marker})
        device = create("device", "tracking", "devices", {"name": marker + "-device", "external_id": marker,
            "provider": "manual", "qualified_species": ["goat"], "source_reference": marker})
        create("device_assignment", "tracking", "device-assignments", {"device_id": device["id"], "animal_id": a["id"],
            "effective_from": T0, "expected_version": 1, "reason": marker})
        create("telemetry", "tracking", "telemetry:batch", {"events": [{"provider_event_id": marker, "device_id": device["id"],
            "observed_at": T1, "kind": "position", "latitude": "15.1", "longitude": "44.1", "accuracy_m": "5"}]})
        alert = create("alert", "tracking", "alerts", {"animal_id": a["id"], "observation": marker,
            "observed_at": T1, "source_reference": marker})
        create("alert_review", "tracking", "alerts/" + alert["id"] + "/reviews", {
            "expected_version": 1, "outcome": "uncertain", "note": marker})
        invoice = create("invoice", "economics", "financial-records", {"kind": "invoice", "ledger_owner": "local_operational",
            "occurred_at": T1, "reference": marker + "-invoice", "currency": "SAR", "amount": str(10 * factor) + ".00",
            "species": "goat", "activity": "dairy"})
        create("collection", "economics", "financial-records", {"kind": "collection", "ledger_owner": "local_operational",
            "occurred_at": T2, "reference": marker + "-collection", "currency": "SAR", "amount": str(2 * factor) + ".00",
            "invoice_id": invoice["id"], "species": "goat", "activity": "dairy"})
        allocation_policy = create("allocation_policy", "economics", "allocation-policies", {
            "name": marker + "-allocation", "period_start": T0, "period_end": T3, "basis": "actual_issue", "source": marker,
            "centers": [{"center_id": marker, "source": marker, "weight": "1", "species": "goat", "activity": "dairy"}]})
        events = cls.request(identity, "operations", "outbox?limit=100", expected=200, purpose="seed:supply_events").json()["items"]
        for event in events:
            cls.request(identity, "operations", "outbox/dispatch", body={"event_id": event["envelope"]["event_id"]},
                        expected=200, purpose="seed:authenticated_dispatch")
        expense_event = next(item["envelope"] for item in events if item["envelope"]["resource_id"] == issue["id"])
        records["expense_event"] = expense_event
        create("allocation", "economics", "cost-allocations", {"policy_id": allocation_policy["id"], "policy_version": 1,
            "source_event_ids": [expense_event["event_id"]]})
        if identity in {"a", "b"}:
            now = datetime.now(timezone.utc)
            for kind, resource in (("animal", a), ("task", task)):
                create("grant_" + kind, "herd", "sharing/grants", {"grantee_id": cls.identities["collaborator"]["actor_id"],
                    "resource_type": kind, "resource_id": resource["id"], "valid_from": (now - timedelta(days=1)).isoformat(),
                    "valid_until": (now + timedelta(days=1)).isoformat(), "can_execute": kind == "task",
                    "can_locate": kind == "animal", "source": marker})
        return records

    @classmethod
    def snapshot(cls):
        """Hash actual rows and attachment bytes, not timestamps of database files."""
        result = {}
        for service in SERVICES:
            with closing(sqlite3.connect(cls.state / (service + ".sqlite3"))) as con:
                tables = [row[0] for row in con.execute("SELECT name FROM sqlite_master WHERE type='table' ORDER BY name")]
                result[service] = {}
                for table in tables:
                    quoted = '"' + table.replace('"', '""') + '"'
                    rows = sorted((repr(tuple(row)) for row in con.execute("SELECT * FROM " + quoted)))
                    result[service][table] = {"rows": len(rows), "sha256": hashlib.sha256("\n".join(rows).encode()).hexdigest()}
        folder = cls.state / "attachments"
        result["attachments"] = {str(path.relative_to(folder)): hashlib.sha256(path.read_bytes()).hexdigest()
                                 for path in folder.rglob("*") if path.is_file()}
        return result


COLLECTIONS = (
    ("herd", "animals", "animal"), ("herd", "groups", "group"),
    ("herd", "births", "birth"), ("herd", "reproduction", "reproduction"),
    ("herd", "health/records", "health"), ("herd", "health/withdrawal-policies", "withdrawal_policy"),
    ("herd", "health/withdrawal-decisions", "withdrawal_decision"),
    ("herd", "follow-up/cases?category=clinical", "followup"),
    ("herd", "milk/observations", "milk_observation"), ("herd", "milk/sessions", "milk_session"),
    ("herd", "milk/lactations", "lactation"), ("herd", "milk/quality", "quality"),
    ("herd", "grazing/contracts", "grazing_contract"), ("herd", "grazing/plans", "grazing_plan"),
    ("herd", "grazing/assignments", "grazing_assignment"), ("herd", "tasks", "task"),
    ("herd", "boundaries", "boundary"), ("herd", "facilities", "housing_facility"),
    ("herd", "housing/occupancies", "occupancy"), ("herd", "watering/observations", "water"),
    ("herd", "attachments", "attachment_animal"),
    ("operations", "feed-lots", "lot"), ("operations", "feed-issues", "issue"),
    ("operations", "rations", "ration"), ("operations", "feedings", "feeding"),
    ("operations", "material-lots", "material_lot"), ("operations", "material-reconciliations", "reconciliation"),
    ("tracking", "devices", "device"), ("tracking", "device-assignments", "device_assignment"),
    ("tracking", "alerts", "alert"), ("tracking", "telemetry", "device"), ("tracking", "map", "animal"),
    ("economics", "financial-records", "invoice"), ("economics", "allocation-policies", "allocation_policy"),
    ("economics", "cost-allocations", "allocation"),
)


class NativeIsolationCompletionV9Tests(NativeIsolationFixture, unittest.TestCase):
    def test_aggregate_reads_use_current_farm_sources_and_deny_foreign_farm_paths(self):
        reports = []
        for scope in ("a", "b", "c"):
            with self.subTest(scope=scope):
                factor = self.seeded[scope]["factor"]
                costs = self.request(scope, "operations", "cost-summary", expected=200, purpose="scoped_stock_totals").json()
                self.assertEqual(costs["by_currency"], [{"currency": "SAR", "acquisition_cost": str(30 * factor) + ".00",
                                                       "feed_expense": str(12 * factor) + ".00"}])
                summary = self.request(scope, "economics", "reports/summary", expected=200, purpose="scoped_projection_totals").json()
                money = next(row for row in summary["by_currency"] if row["currency"] == "SAR")
                self.assertEqual((money["invoiced"], money["cash_collected"]), (str(10 * factor) + ".00", str(2 * factor) + ".00"))
                self.assertEqual(money["feed_expense"], str(12 * factor) + ".00")
                reports.append({"scope": scope, "costs": costs, "projection": summary})
        own = self.seeded["a"]
        queries = [
            ("herd", "headcount"),
            ("operations", "production-evidence?from_at=" + T0 + "&until_at=" + T3 + "&animal_id=" + own["animal"]["id"]),
            ("economics", "reports/period?from_at=" + T0 + "&until_at=" + T3 + "&revenue_basis=invoice"),
            ("economics", "reports/operations?from_at=" + T0 + "&until_at=" + T3 + "&plan_id=" + own["grazing_plan"]["id"]),
            ("economics", "reports/farm-cycle?from_at=" + T0 + "&until_at=" + T3 + "&revenue_basis=invoice"),
            ("economics", "reports/growth-cost?animal_id=" + own["animal"]["id"] + "&first_weight_id=" + own["first_weight"]["id"] +
             "&last_weight_id=" + own["last_weight"]["id"] + "&activity=dairy"),
        ]
        foreign_ids = {row["id"] for scope in ("b", "c") for row in self.seeded[scope].values()
                       if isinstance(row, dict) and "id" in row}
        for service, suffix in queries:
            with self.subTest(aggregate=suffix):
                # The authenticated producer evidence bundle is deliberately an
                # owner endpoint, not part of the browser/canonical BFF catalog.
                surface = "owner" if suffix.startswith("production-evidence") else "bff"
                response = self.request("a", service, suffix, surface=surface, expected=200, purpose="owned_aggregate")
                self.assertTrue(response.json())
                self.assertTrue(foreign_ids.isdisjoint(values(response.json())))
                for foreign in ("b", "c"):
                    self.request("a", service, suffix, farm=self.identities[foreign]["farm_id"], surface=surface,
                                 expected=403, purpose="foreign_aggregate_farm:" + foreign)
        evidence("isolation_v9_scoped_totals", {"independent_factors": {"a": 1, "b": 2, "c": 3}, "actual": reports})

    def test_populated_collections_exclude_both_foreign_scopes_and_deny_foreign_farm_paths(self):
        own = self.seeded["a"]
        foreign_ids = {row["id"] for scope in ("b", "c") for row in self.seeded[scope].values()
                       if isinstance(row, dict) and "id" in row}
        for surface in ("owner", "bff"):
            for service, suffix, record in COLLECTIONS:
                with self.subTest(surface=surface, service=service, suffix=suffix):
                    response = self.request("a", service, suffix, surface=surface,
                                            expected=200, purpose="populated_collection")
                    content = response.json()
                    self.assertIn(own[record]["id"], values(content))
                    self.assertTrue(foreign_ids.isdisjoint(values(content)))
                    for foreign in ("b", "c"):
                        self.request("a", service, suffix, farm=self.identities[foreign]["farm_id"],
                                     surface=surface, expected=403, purpose="foreign_farm_read:" + foreign)
        for service in ("herd", "operations", "tracking"):
            with self.subTest(outbox=service):
                page = self.request("a", service, "outbox?limit=100", expected=200, purpose="scoped_outbox").json()
                self.assertGreater(len(page["items"]), 0)
                self.assertEqual({row["envelope"]["farm_id"] for row in page["items"]}, {self.owner["farm_id"]})
                self.assertEqual({row["envelope"]["tenant_id"] for row in page["items"]}, {self.owner["tenant_id"]})
                for foreign in ("b", "c"):
                    self.request("a", service, "outbox?limit=100", farm=self.identities[foreign]["farm_id"],
                                 expected=403, purpose="foreign_outbox:" + foreign)

    @staticmethod
    def detail_routes(data):
        routes = [
            ("herd", "animals/" + data["animal"]["id"]),
            ("herd", "animals/" + data["animal"]["id"] + "/weights"),
            ("herd", "animals/" + data["animal"]["id"] + "/history"),
            ("herd", "animals/" + data["animal"]["id"] + "/reproduction-summary"),
            ("herd", "groups/" + data["group"]["id"] + "/snapshot"),
            ("herd", "groups/" + data["group"]["id"] + "/sample-weights"),
            ("herd", "health/records/" + data["health"]["id"]),
            ("herd", "follow-up/cases/" + data["followup"]["id"]),
            ("herd", "follow-up/cases/" + data["followup"]["id"] + "/outcomes"),
            ("herd", "tasks/" + data["task"]["id"] + "/executions"),
            ("herd", "milk/sessions/" + data["milk_session"]["id"] + "/reconciliation"),
            ("herd", "milk/lactations/" + data["lactation"]["id"] + "/dry-off-plans"),
            ("herd", "boundaries/" + data["boundary"]["id"] + "/versions"),
            ("herd", "boundaries/" + data["boundary"]["id"] + "/at?at=" + T1),
            ("herd", "facilities/" + data["housing_facility"]["id"] + "/versions"),
            ("operations", "material-lots/" + data["material_lot"]["id"] + "/movements"),
            ("tracking", "alerts/" + data["alert"]["id"]),
            ("tracking", "alerts/" + data["alert"]["id"] + "/reviews"),
            ("economics", "reports/milk-cost?session_id=" + data["milk_session"]["id"]),
            ("herd", "animals/" + data["animal"]["id"] + "/growth?first_weight_id=" + data["first_weight"]["id"] + "&last_weight_id=" + data["last_weight"]["id"]),
        ]
        return routes

    def test_foreign_detail_ids_and_attachment_bytes_are_not_available_in_authorized_farm(self):
        before = self.snapshot()
        for surface in ("owner", "bff"):
            for service, suffix in self.detail_routes(self.seeded["a"]):
                with self.subTest(surface=surface, own=suffix):
                    response = self.request("a", service, suffix, surface=surface, expected=200, purpose="owned_detail_control")
                    self.assertTrue(response.json())
            for foreign in ("b", "c"):
                for service, suffix in self.detail_routes(self.seeded[foreign]):
                    with self.subTest(surface=surface, foreign=foreign, detail=suffix):
                        self.request("a", service, suffix, surface=surface, expected=404, purpose="foreign_detail:" + foreign)
            for resource_type in ("animal", "group", "task"):
                with self.subTest(surface=surface, attachment=resource_type):
                    own = self.seeded["a"]["attachment_" + resource_type]
                    response = self.request("a", "herd", "attachments/" + own["id"], surface=surface,
                                            expected=200, purpose="owned_attachment_bytes")
                    self.assertEqual(response.content, ("ISOLATION-V9-A-" + resource_type + "-bytes").encode())
                    self.assertIn("no-store", {part.strip() for part in response.headers["cache-control"].split(",")})
                    self.assertEqual(response.headers["x-content-sha256"], hashlib.sha256(response.content).hexdigest())
                    for foreign in ("b", "c"):
                        path = "attachments/" + self.seeded[foreign]["attachment_" + resource_type]["id"]
                        self.request("a", "herd", path, surface=surface, expected=404, purpose="foreign_attachment_id:" + foreign)
        after = self.snapshot()
        evidence("isolation_v9_read_only_state", {"before": before, "after": after, "unchanged": before == after})
        self.assertEqual(before, after)

    def foreign_mutations(self, target):
        own, foreign = self.seeded["a"], self.seeded[target]
        a, f = own["animal"]["id"], foreign["animal"]["id"]
        source = "Cross scope rejection fixture"
        return [
            ("herd", "animals", {**animal_body(None), "dam_id": f}),
            ("herd", "animals/" + a + "/corrections", {"expected_version": 1, "reason": source, "changes": {"dam_id": f}}),
            ("herd", "groups/" + own["group"]["id"] + "/moves", {"animal_id": f, "direction": "enter", "expected_version": 1,
                "expected_animal_version": 1, "from_group_id": None, "expected_source_version": None, "effective_at": T2}),
            ("herd", "births", {"dam_id": f, "sire_id": None, "occurred_at": T1, "offspring_count": 1,
                "offspring": [{"sex": "unknown"}], "source": source}),
            ("herd", "health/records", {"animal_id": a, "kind": "follow_up", "related_record_id": foreign["health"]["id"],
                "occurred_at": T2, "description": source, "source": source}),
            ("herd", "follow-up/cases", {"animal_id": a, "category": "clinical", "source_kind": "health_observation",
                "source_id": foreign["health"]["id"], "expected_source_version": 1, "opened_at": T1,
                "source": source, "note": source, "task_title": source, "due_at": T3}),
            ("herd", "milk/sessions", {"session_ref": str(uuid4()), "level": "individual", "subject_id": f,
                "species": "goat", "activity": "dairy", "quantity": "1", "unit": "L", "interval_start": T1,
                "interval_end": T2, "source": source}),
            ("herd", "grazing/plans", {"group_id": own["group"]["id"], "pasture": source, "starts_at": T1,
                "ends_at": T2, "source": source, "boundary_id": foreign["boundary"]["id"], "boundary_version": 1}),
            ("herd", "tasks", {"title": source, "due_at": T3, "source": source, "plan_id": foreign["grazing_plan"]["id"]}),
            ("herd", "housing/occupancies", {"facility_id": foreign["housing_facility"]["id"], "facility_version": 1,
                "subject_type": "individual", "subject_id": a, "starts_at": T3, "ends_at": None,
                "observed_headcount": 1, "source": source}),
            ("herd", "attachments", {"resource_type": "group", "resource_id": foreign["group"]["id"],
                "media_type": "text/plain", "content_base64": base64.b64encode(b"forbidden synthetic bytes").decode()}),
            ("herd", "tasks/" + foreign["task"]["id"] + "/executions", {
                "occurred_at": T3, "source": source, "outcome": "completed", "note": source}),
            ("operations", "feed-issues", {"animal_id": a, "lot_id": foreign["lot"]["id"], "quantity": "1",
                "unit": "kg", "occurred_at": T2, "note": source}),
            ("operations", "feed-issues", {"animal_id": f, "lot_id": own["lot"]["id"], "quantity": "1",
                "unit": "kg", "occurred_at": T2, "note": source}),
            ("operations", "feed-issues/" + foreign["issue"]["id"] + "/void", {"expected_version": 1, "reason": source}),
            ("operations", "feedings", {"ration_id": foreign["ration"]["id"], "ration_version": 1, "animal_id": a,
                "occurred_at": T2, "activity": "dairy", "unit": "kg", "provided": "1"}),
            ("operations", "rations", {"name": source, "species": "goat", "activity": "dairy", "state": "approved",
                "source": source, "components": [{"name": "hay", "quantity": "1", "unit": "kg"}],
                "assigned_group_id": foreign["group"]["id"]}),
            ("operations", "material-lots/" + foreign["material_lot"]["id"] + "/movements", {
                "kind": "waste", "from_location": "store", "quantity": "1", "unit": "mL", "expected_version": 2,
                "occurred_at": T2, "reason": source}),
            ("operations", "material-reconciliations/" + foreign["reconciliation"]["id"] + "/resolve", {"expected_version": 2}),
            ("tracking", "device-assignments", {"device_id": own["device"]["id"], "animal_id": f,
                "effective_from": T2, "expected_version": 2, "reason": source}),
            ("tracking", "device-assignments", {"device_id": foreign["device"]["id"], "animal_id": a,
                "effective_from": T2, "expected_version": 2, "reason": source}),
            ("tracking", "device-assignments", {"device_id": own["device"]["id"], "animal_id": a,
                "boundary_id": foreign["boundary"]["id"], "effective_from": T2, "expected_version": 2, "reason": source}),
            ("tracking", "telemetry:batch", {"events": [{"provider_event_id": str(uuid4()), "device_id": foreign["device"]["id"],
                "observed_at": T2, "kind": "heartbeat"}]}),
            ("tracking", "alerts", {"animal_id": f, "observation": source, "observed_at": T2, "source_reference": source}),
            ("tracking", "alerts/" + foreign["alert"]["id"] + "/reviews", {"expected_version": 2, "outcome": "uncertain", "note": source}),
            ("economics", "financial-records", {"kind": "collection", "ledger_owner": "local_operational", "occurred_at": T3,
                "reference": source, "currency": "SAR", "amount": "1.00", "invoice_id": foreign["invoice"]["id"]}),
            ("economics", "financial-records/" + foreign["invoice"]["id"] + "/reverse", {"reason": source, "expected_version": 1}),
            ("economics", "cost-allocations", {"policy_id": foreign["allocation_policy"]["id"], "policy_version": 1,
                "source_event_ids": [own["expense_event"]["event_id"]]}),
        ]

    def test_foreign_mutable_links_and_resource_writes_leave_all_owner_stores_unchanged(self):
        before = self.snapshot()
        for foreign in ("b", "c"):
            for index, (service, suffix, body) in enumerate(self.foreign_mutations(foreign)):
                # Both scopes exercise every link; alternate surfaces to bound
                # repeated transport coverage already supplied by read/replay tests.
                surface = "owner" if index % 2 == 0 else "bff"
                with self.subTest(foreign=foreign, service=service, suffix=suffix, link=index):
                    response = self.request("a", service, suffix, body=body, surface=surface,
                                            purpose="foreign_mutable_link:" + foreign)
                    self.assertEqual(response.status_code, 404, response.text)
        after = self.snapshot()
        evidence("isolation_v9_denied_mutation_state", {"before": before, "after": after, "unchanged": before == after})
        self.assertEqual(before, after)

    def test_cross_scope_replay_and_batch_do_not_reveal_receipts_or_commit_foreign_links(self):
        commands = [
            ("herd", "tasks", {"title": "Receipt scoped to A", "due_at": T3, "source": "synthetic replay"}),
            ("operations", "feed-lots", {"name": "Receipt scoped to A", "quantity": "1", "unit": "kg", "total_cost": "1.00",
                "currency": "SAR", "received_at": T0}),
            ("tracking", "devices", {"name": "Receipt scoped to A", "external_id": str(uuid4()), "provider": "manual",
                "qualified_species": ["goat"], "source_reference": "synthetic replay"}),
            ("economics", "financial-records", {"kind": "sale", "ledger_owner": "local_operational", "occurred_at": T1,
                "reference": str(uuid4()), "currency": "SAR", "amount": "1.00"}),
        ]
        receipts = []
        for service, suffix, body in commands:
            key = str(uuid4())
            original = self.request("a", service, suffix, body=body, key=key, expected=201, purpose="original_scoped_receipt").json()
            original_state = self.snapshot()
            for surface in ("owner", "bff"):
                replay = self.request("a", service, suffix, body=body, key=key, surface=surface,
                                      expected=200, purpose="owned_exact_replay").json()
                self.assertEqual(replay, original)
                for foreign in ("b", "c"):
                    self.request(foreign, service, suffix, body=body, key=key, farm=self.owner["farm_id"], surface=surface,
                                 expected=403, purpose="foreign_receipt_replay:" + foreign)
                field = {"herd": "title", "operations": "name", "tracking": "name", "economics": "reference"}[service]
                changed = {**body, field: "Changed original request"}
                self.request("a", service, suffix, body=changed, key=key, surface=surface,
                             expected=409, purpose="changed_body_conflict")
            self.assertEqual(original_state, self.snapshot())
            # A client operation identity is farm scoped. The same key used by
            # another authorized owner creates that farm's own fact and receipt.
            for foreign in ("b", "c"):
                independent = self.request(foreign, service, suffix, body=body, key=key,
                    expected=201, purpose="independent_same_key:" + foreign).json()
                self.assertNotEqual(independent["id"], original["id"])
                self.assertEqual(independent["farm_id"], self.identities[foreign]["farm_id"])
            receipts.append({"service": service, "id": original["id"], "operation_id": key})
        before_revocation = self.snapshot()
        with closing(sqlite3.connect(self.state / "access.sqlite3")) as con, con:
            con.execute("UPDATE memberships SET active=0 WHERE user_id=? AND farm_id=?",
                        (self.owner["actor_id"], self.owner["farm_id"]))
        try:
            for (service, suffix, body), receipt in zip(commands, receipts):
                for surface in ("owner", "bff"):
                    self.request("a", service, suffix, body=body, key=receipt["operation_id"], surface=surface,
                                 expected=403, purpose="current_membership_before_replay")
        finally:
            with closing(sqlite3.connect(self.state / "access.sqlite3")) as con, con:
                con.execute("UPDATE memberships SET active=1 WHERE user_id=? AND farm_id=?",
                            (self.owner["actor_id"], self.owner["farm_id"]))
        self.assertEqual(before_revocation, self.snapshot())
        before = self.snapshot()
        for foreign in ("b", "c"):
            data = self.seeded[foreign]
            operations = [{"operation_id": str(uuid4()), "kind": "tasks/{resource_id}/executions",
                "resource_id": data["task"]["id"], "payload": {"occurred_at": T3, "source": "foreign batch",
                    "outcome": "completed", "note": "foreign batch"}},
                {"operation_id": str(uuid4()), "kind": "attachments", "resource_id": None,
                 "payload": {"resource_type": "animal", "resource_id": data["animal"]["id"],
                    "media_type": "text/plain", "content_base64": base64.b64encode(b"foreign batch bytes").decode()}}]
            body = {"operations": operations}
            first = None
            for surface in ("owner", "bff"):
                result = self.request("a", "herd", "events:batch", body=body, surface=surface,
                                      expected=200, purpose="foreign_batch:" + foreign).json()
                self.assertEqual([row["status"] for row in result["results"]], ["rejected", "rejected"])
                self.assertTrue(all("receipt" not in row for row in result["results"]))
                if first is not None:
                    self.assertEqual(result, first)
                first = result
        after = self.snapshot()
        self.assertEqual(before, after)
        evidence("isolation_v9_batch_replay_state", {"before": before, "after": after,
            "unchanged": True, "owned_receipts": receipts})

    def test_shared_resources_are_bound_to_farm_grantee_and_revocation(self):
        before = self.snapshot()
        for surface in ("owner", "bff"):
            for scope in ("a", "b"):
                data = self.seeded[scope]
                for service, suffix, expected_id, key in (
                    ("herd", "shared/animals", data["animal"]["id"], "id"),
                    ("herd", "shared/tasks", data["task"]["id"], "id"),
                    ("tracking", "shared/map", data["animal"]["id"], "animal_id")):
                    with self.subTest(surface=surface, scope=scope, shared=suffix):
                        result = self.request("collaborator", service, suffix, farm=self.identities[scope]["farm_id"],
                                              surface=surface, expected=200, purpose="shared_scoped_read").json()["items"]
                        self.assertEqual([row[key] for row in result], [expected_id])
                foreign = self.seeded["b" if scope == "a" else "a"]
                response = self.request("collaborator", "herd", "shared/tasks/" + foreign["task"]["id"] + "/executions",
                    farm=self.identities[scope]["farm_id"], surface=surface, body={"occurred_at": datetime.now(timezone.utc).isoformat(),
                    "source": "wrong farm shared task", "outcome": "completed", "note": "synthetic"}, purpose="foreign_shared_execution")
                self.assertEqual(response.status_code, 404, response.text)
            for service, suffix in (("herd", "shared/animals"), ("herd", "shared/tasks"), ("tracking", "shared/map")):
                self.request("collaborator", service, suffix, farm=self.identities["c"]["farm_id"],
                             surface=surface, expected=403, purpose="shared_foreign_tenant")
            # A grant to another user does not confer visibility on the owner.
            self.assertEqual(self.request("a", "herd", "shared/animals", surface=surface,
                expected=200, purpose="grant_not_transitive").json()["items"], [])
        self.assertEqual(before, self.snapshot())
        # Current membership is rechecked even with an active persisted grant.
        with closing(sqlite3.connect(self.state / "access.sqlite3")) as con, con:
            con.execute("UPDATE memberships SET active=0 WHERE user_id=? AND farm_id=?",
                        (self.identities["collaborator"]["actor_id"], self.identities["b"]["farm_id"]))
        try:
            for service, suffix in (("herd", "shared/animals"), ("herd", "shared/tasks"), ("tracking", "shared/map")):
                self.request("collaborator", service, suffix, farm=self.identities["b"]["farm_id"],
                             expected=403, purpose="shared_revoked_membership")
        finally:
            with closing(sqlite3.connect(self.state / "access.sqlite3")) as con, con:
                con.execute("UPDATE memberships SET active=1 WHERE user_id=? AND farm_id=?",
                            (self.identities["collaborator"]["actor_id"], self.identities["b"]["farm_id"]))
        self.assertEqual(before, self.snapshot())


if __name__ == "__main__":
    unittest.main()
