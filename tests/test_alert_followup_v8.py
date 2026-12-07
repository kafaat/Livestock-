"""A07: actual Access/Core/Tracking HTTP, human decisions and owner persistence.

These tests establish the local software boundary, not a medical finding,
provider qualification, container execution, or a field pilot.
"""
import asyncio
import base64
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import secrets
import shutil
import tempfile
import threading
import time
import unittest
from uuid import uuid4

import httpx

from common.auth import AccessClient, Principal
from common.clients import HerdClient
from common.db import Database
from services.access.app import create_app as access_app, provision
from services.herd.app import create_app as herd_app
from services.tracking.app import create_app as tracking_app


NOW = datetime(2026, 12, 7, 12, tzinfo=timezone.utc)
T0 = "2026-12-01T08:00:00Z"
T1 = "2026-12-02T08:00:00Z"
T2 = "2026-12-03T08:00:00Z"
T3 = "2026-12-04T08:00:00Z"


def write_evidence(name, value):
    location = os.environ.get("LIVESTOCK_ALERT_EVIDENCE_DIR")
    if location:
        root = Path(location)
        root.mkdir(parents=True, exist_ok=True)
        (root / (name + ".json")).write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n")


class AlertReadFault(httpx.AsyncBaseTransport):
    """Faults only at the HTTP owner boundary; Access and owner handlers are real."""
    def __init__(self, real, *, mode=None, after_read=None, foreign_farm=None):
        self.real, self.mode, self.after_read, self.foreign_farm = real, mode, after_read, foreign_farm

    async def handle_async_request(self, request):
        if self.mode == "timeout":
            raise httpx.ReadTimeout("Injected alert-owner timeout", request=request)
        if self.mode == "unavailable":
            return httpx.Response(503, json={"error": {"code": "OWNER_DOWN"}})
        if self.mode == "oversize":
            return httpx.Response(200, content=b"x" * 131073)
        if self.mode == "malformed":
            return httpx.Response(200, json={"id": "not-an-alert"})
        response = await self.real.handle_async_request(request)
        raw = await response.aread()
        if self.after_read:
            await self.after_read()
        if self.mode == "foreign_scope" and response.status_code == 200:
            body = json.loads(raw)
            body["farm_id"] = self.foreign_farm
            return httpx.Response(200, json=body)
        return response


class AlertFollowUpV8Tests(unittest.IsolatedAsyncioTestCase):
    @classmethod
    def setUpClass(cls):
        cls.temp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(cls.temp.cleanup)
        cls.root = Path(cls.temp.name)
        cls.password = secrets.token_urlsafe(34)
        cls.identities = {}
        cls.owner = provision(cls.root / "access.sqlite3", username="v8-owner", password=cls.password,
                              display_name="Owner")
        cls.identities["owner"] = cls.owner
        for role in ("manager", "operator", "viewer", "veterinarian", "nutritionist", "storekeeper", "accountant", "collaborator"):
            cls.identities[role] = provision(cls.root / "access.sqlite3", username="v8-" + role,
                password=cls.password, display_name=role, role=role,
                tenant_id=cls.owner["tenant_id"], farm_id=cls.owner["farm_id"])
        cls.foreign = provision(cls.root / "access.sqlite3", username="v8-foreign", password=cls.password,
                                display_name="Other farm")
        cls.identities["foreign"] = cls.foreign
        cls.scope = Principal(cls.owner["actor_id"], cls.owner["tenant_id"], cls.owner["farm_id"], "owner")
        cls.farm = cls.owner["farm_id"]
        cls.access = access_app(cls.root / "access.sqlite3", clock=lambda: NOW)
        cls.access_transport = httpx.ASGITransport(app=cls.access, raise_app_exceptions=False)
        cls.authority = AccessClient("http://access.test", transport=cls.access_transport)
        cls.herd = herd_app(cls.root / "herd.sqlite3", cls.authority, clock=lambda: NOW)
        cls.herd_transport = httpx.ASGITransport(app=cls.herd, raise_app_exceptions=False)
        cls.tracking = tracking_app(cls.root / "tracking.sqlite3", cls.authority,
            HerdClient("http://core.test", transport=cls.herd_transport), clock=lambda: NOW)
        cls.tracking_transport = httpx.ASGITransport(app=cls.tracking, raise_app_exceptions=False)
        from services.herd.owner_clients import TrackingClient
        cls.herd.state.tracking_client = TrackingClient("http://tracking.test", transport=cls.tracking_transport)
        cls.receipts = []
        cls.addClassCleanup(lambda: write_evidence("sqlite_owner_http_receipts", cls.receipts))

        async def login():
            result = {}
            async with httpx.AsyncClient(transport=cls.access_transport, base_url="http://access.test") as client:
                for role, identity in cls.identities.items():
                    response = await client.post("/v1/login", json={"username": identity["username"], "password": cls.password})
                    if response.status_code != 200:
                        raise AssertionError((role, response.status_code, response.text))
                    result[role] = response.json()["access_token"]
            return result
        cls.tokens = asyncio.run(login())

    async def asyncSetUp(self):
        self.core = httpx.AsyncClient(transport=self.herd_transport, base_url="http://core.test")
        self.track = httpx.AsyncClient(transport=self.tracking_transport, base_url="http://tracking.test")
        self.addAsyncCleanup(self.core.aclose)
        self.addAsyncCleanup(self.track.aclose)

    async def request(self, suffix, body=None, *, role="owner", key=None, service="core", farm=None, query=None):
        headers = {"Authorization": "Bearer " + self.tokens[role]}
        if body is not None:
            headers["Idempotency-Key"] = key or str(uuid4())
        client = self.core if service == "core" else self.track
        response = await client.request("GET" if body is None else "POST",
            f"/v1/farms/{farm or self.farm}/{suffix}", headers=headers, json=body, params=query)
        self.receipts.append({"case": self._testMethodName, "service": service, "role": role,
            "suffix": suffix, "status": response.status_code, "body": response.json() if response.headers.get("content-type", "").startswith("application/json") else "binary",
            "correlation_id": response.headers.get("x-correlation-id")})
        return response

    async def create(self, suffix, body, **kwargs):
        response = await self.request(suffix, body, **kwargs)
        self.assertEqual(response.status_code, 201, response.text)
        return response.json()

    async def animal(self):
        return await self.create("animals", {"tag": None, "species": "goat", "sex": "female", "breed": None,
            "dam_id": None, "sire_id": None, "birth": {"mode": "unknown"}})

    async def observation(self, animal):
        return await self.create("health/records", {"animal_id": animal["id"], "kind": "observation",
            "description": "ملاحظة بشرية تحتاج متابعة ولا تثبت مرضًا", "occurred_at": T0, "source": "سجل ملاحظة موقّع"}, role="veterinarian")

    async def alert(self, animal, **changes):
        return await self.create("alerts", {"animal_id": animal["id"], "observation": "سلوك يحتاج تحققًا بشريًا",
            "observed_at": T0, "source_reference": "ورقة رصد فعلية", **changes}, service="tracking")

    def case_body(self, animal, source, **changes):
        return {"animal_id": animal["id"], "category": "clinical", "source_kind": "health_observation",
            "source_id": source["id"], "expected_source_version": 1, "opened_at": T1,
            "source": "طلب متابعة بشري", "note": "التحقق البشري مطلوب؛ لم يسجَّل تشخيص",
            "task_title": "فحص الملاحظة وتسجيل النتيجة", "due_at": T3, **changes}

    def outcome_body(self, **changes):
        return {"expected_version": 1, "occurred_at": T2, "source": "سجل زيارة المربي",
            "outcome": "uncertain", "task_outcome": "completed", "note": "تم التحقق لكن النتيجة غير محسومة", **changes}

    def facts(self, kind, subject=None):
        with closing(self.herd.state.database.connect(principal=self.scope)) as con:
            rows = con.execute("SELECT result_json FROM core_facts WHERE tenant_id=? AND farm_id=? AND kind=?" +
                (" AND subject_id=?" if subject else ""),
                (self.scope.tenant_id, self.farm, kind, *([subject] if subject else [])))
            return [json.loads(row[0]) for row in rows]

    def effect_counts(self):
        with closing(self.herd.state.database.connect(principal=self.scope)) as con:
            return {table: con.execute(f"SELECT count(*) FROM {table} WHERE tenant_id=? AND farm_id=?",
                (self.scope.tenant_id, self.farm)).fetchone()[0]
                for table in ("core_facts", "core_operation_ids", "herd_idempotency", "herd_audit", "domain_outbox")}

    def alert_client(self, transport):
        from services.herd.owner_clients import TrackingClient
        previous = self.herd.state.tracking_client
        self.herd.state.tracking_client = TrackingClient("http://tracking.test", transport=transport)
        self.addCleanup(setattr, self.herd.state, "tracking_client", previous)

    def role_profile(self, role, profile):
        with self.access.state.db.transaction() as con:
            scope = (self.owner["tenant_id"], self.farm, self.identities[role]["actor_id"])
            con.execute("DELETE FROM role_profiles WHERE tenant_id=? AND farm_id=? AND user_id=?", scope)
            con.execute("UPDATE memberships SET role=? WHERE tenant_id=? AND farm_id=? AND user_id=?",
                (profile if profile in {"owner", "manager", "operator", "viewer"} else "viewer", *scope))
            if profile not in {"owner", "manager", "operator", "viewer"}:
                con.execute("INSERT INTO role_profiles (tenant_id,farm_id,user_id,role) VALUES (?,?,?,?)", (*scope, profile))

    async def test_health_observation_opens_case_task_and_records_explicit_human_outcome(self):
        animal = await self.animal()
        observation = await self.observation(animal)
        body = self.case_body(animal, observation)
        key = str(uuid4())
        created = await self.create("follow-up/cases", body, key=key, role="veterinarian")
        self.assertEqual((created["state"], created["version"], created["category"]), ("open", 1, "clinical"))
        self.assertEqual(created["source_snapshot"]["resource_id"], observation["id"])
        self.assertEqual(created["source_snapshot"]["version"], 1)
        self.assertEqual(created["source_snapshot"]["observed_at"], T0)
        self.assertEqual(created["recorded_by"], self.identities["veterinarian"]["actor_id"])
        self.assertEqual(created["task"]["follow_up_case_id"], created["id"])
        self.assertEqual(created["task"]["visibility"], "clinical")
        health = (await self.request("health/records/" + created["health_case_id"], role="veterinarian")).json()
        self.assertEqual((health["kind"], health["related_record_id"]), ("case", observation["id"]))
        self.assertIsNone(health["quantity"])
        self.assertIsNone(health["product"])
        repeated = await self.request("follow-up/cases", body, key=key, role="veterinarian")
        self.assertEqual((repeated.status_code, repeated.json()), (200, created))
        self.assertEqual(len([row for row in self.facts("tasks") if row.get("follow_up_case_id") == created["id"]]), 1)

        outcome_key = str(uuid4())
        conclusion = await self.create(f"follow-up/cases/{created['id']}/outcomes", self.outcome_body(),
                                       key=outcome_key, role="veterinarian")
        self.assertEqual((conclusion["version"], conclusion["state"], conclusion["outcome"]), (2, "open", "uncertain"))
        self.assertEqual(conclusion["recorded_by"], self.identities["veterinarian"]["actor_id"])
        self.assertEqual(conclusion["task_id"], created["task_id"])
        state = (await self.request("follow-up/cases/" + created["id"], role="veterinarian")).json()
        self.assertEqual((state["version"], state["state"], state["latest_outcome"]["id"]), (2, "open", conclusion["id"]))
        self.assertEqual(len(self.facts("task.executions", created["task_id"])), 1)
        clinical = self.facts("health/records", animal["id"])
        self.assertEqual(sorted(row["kind"] for row in clinical), ["case", "follow_up", "observation"])
        self.assertTrue(all(row.get("quantity") is None and row.get("product") is None for row in clinical))
        replay = await self.request(f"follow-up/cases/{created['id']}/outcomes", self.outcome_body(),
                                    key=outcome_key, role="veterinarian")
        self.assertEqual((replay.status_code, replay.json()), (200, conclusion))
        self.assertEqual(len(self.facts("task.executions", created["task_id"])), 1)

    async def test_real_alert_creates_general_followup_without_creating_clinical_facts(self):
        animal = await self.animal()
        alert = await self.alert(animal)
        body = self.case_body(animal, alert, category="general", source_kind="tracking_alert")
        key = str(uuid4())
        created = await self.create("follow-up/cases", body, key=key, role="operator")
        self.assertIsNone(created["health_case_id"])
        self.assertEqual(created["task"]["visibility"], "general")
        self.assertEqual(created["source_snapshot"]["producer"], "tracking-service")
        self.assertEqual(created["source_snapshot"]["resource_id"], alert["id"])
        self.assertEqual(created["source_snapshot"]["observed_at"], T0)
        self.assertEqual(created["source_snapshot"]["recorded_by"], self.owner["actor_id"])
        self.assertEqual(self.facts("health/records", animal["id"]), [])
        tracked = await self.request("alerts/" + alert["id"], service="tracking")
        self.assertEqual(tracked.json(), alert)
        self.assertEqual((await self.request("alerts/" + alert["id"] + "/reviews", service="tracking")).json(), {"items": []})
        outcome = await self.create(f"follow-up/cases/{created['id']}/outcomes", self.outcome_body(outcome="resolved"), role="operator")
        self.assertEqual((outcome["state"], outcome["version"], outcome["health_record_id"]), ("closed", 2, None))
        self.assertEqual(self.facts("health/records", animal["id"]), [])
        repeat = await self.request("follow-up/cases", body, key=key, role="operator")
        self.assertEqual((repeat.status_code, repeat.json()), (200, created))

    async def test_source_scope_revision_and_time_are_checked_before_persisting_followup(self):
        animal, other = await self.animal(), await self.animal()
        alert = await self.alert(animal)
        foreign_animal = await self.create("animals", {"tag": None, "species": "goat", "sex": "female", "breed": None,
            "dam_id": None, "sire_id": None, "birth": {"mode": "unknown"}}, role="foreign", farm=self.foreign["farm_id"])
        foreign_alert = await self.create("alerts", {"animal_id": foreign_animal["id"], "observation": "Other farm observation",
            "observed_at": T0, "source_reference": "Other farm source"}, service="tracking", role="foreign", farm=self.foreign["farm_id"])
        review = await self.create(f"alerts/{alert['id']}/reviews", {"expected_version": 1,
            "outcome": "uncertain", "note": "تحقق المربي غير محسوم"}, service="tracking")
        body = self.case_body(animal, alert, source_kind="tracking_alert", category="general")
        before = self.effect_counts()
        for changes, status in (({}, 409), ({"animal_id": other["id"], "expected_source_version": 2}, 409),
                                 ({"source_id": str(uuid4())}, 404),
                                 ({"source_id": foreign_alert["id"]}, 404),
                                 ({"opened_at": "2026-11-30T08:00:00Z", "expected_source_version": 2}, 422),
                                 ({"opened_at": "2026-12-08T08:00:00Z", "expected_source_version": 2}, 422),
                                 ({"due_at": T0, "expected_source_version": 2}, 422)):
            with self.subTest(changes=changes):
                denied = await self.request("follow-up/cases", {**body, **changes}, role="operator")
                self.assertEqual(denied.status_code, status, denied.text)
                self.assertEqual(self.effect_counts(), before)
        denied = await self.request("follow-up/cases", {**body, "expected_source_version": 2}, role="foreign")
        self.assertEqual(denied.status_code, 403, denied.text)
        saved = await self.create("follow-up/cases", {**body, "expected_source_version": 2}, role="operator")
        self.assertEqual(saved["source_snapshot"]["review_outcome"], "uncertain")
        self.assertEqual(saved["source_snapshot"]["reviewer_id"], self.owner["actor_id"])
        self.assertEqual(saved["source_snapshot"]["reviewed_at"], review["reviewed_at"])
        self.assertEqual(saved["source_snapshot"].get("captured_at"), NOW.isoformat())
        # A later owner review is a separate fact and does not rewrite the case's source snapshot.
        await self.create(f"alerts/{alert['id']}/reviews", {"expected_version": 2,
            "outcome": "false_positive", "note": "مراجعة لاحقة مستقلة"}, service="tracking")
        current = await self.request("follow-up/cases/" + saved["id"], role="operator")
        self.assertEqual(current.json()["source_snapshot"], saved["source_snapshot"])

    async def test_dependency_faults_write_nothing_and_exact_committed_retry_does_not_need_tracking(self):
        animal = await self.animal()
        alert = await self.alert(animal)
        body = self.case_body(animal, alert, source_kind="tracking_alert", category="general")
        before = self.effect_counts()
        for mode in ("timeout", "unavailable", "oversize", "malformed", "foreign_scope"):
            with self.subTest(mode=mode):
                self.alert_client(AlertReadFault(self.tracking_transport, mode=mode, foreign_farm=self.foreign["farm_id"]))
                failed = await self.request("follow-up/cases", body, role="operator")
                self.assertEqual(failed.status_code, 503, failed.text)
                self.assertEqual(self.effect_counts(), before)
        self.alert_client(self.tracking_transport)
        key = str(uuid4())
        saved = await self.create("follow-up/cases", body, role="operator", key=key)
        after = self.effect_counts()
        self.alert_client(AlertReadFault(self.tracking_transport, mode="timeout"))
        retry = await self.request("follow-up/cases", body, role="operator", key=key)
        self.assertEqual((retry.status_code, retry.json()), (200, saved))
        self.assertEqual(self.effect_counts(), after)
        conflict = await self.request("follow-up/cases", {**body, "note": "محتوى مختلف"}, role="operator", key=key)
        self.assertEqual(conflict.status_code, 409, conflict.text)

    async def test_revocation_during_owner_read_and_after_receipt_blocks_clinical_writes_and_replays(self):
        animal = await self.animal()
        alert = await self.alert(animal)
        body = self.case_body(animal, alert, source_kind="tracking_alert")
        before = self.effect_counts()
        async def revoke():
            self.role_profile("veterinarian", "operator")
        self.alert_client(AlertReadFault(self.tracking_transport, after_read=revoke))
        try:
            failed = await self.request("follow-up/cases", body, role="veterinarian")
            self.assertEqual(failed.status_code, 403, failed.text)
            self.assertEqual(self.effect_counts(), before)
        finally:
            self.role_profile("veterinarian", "veterinarian")
        self.alert_client(self.tracking_transport)
        case_key, outcome_key, task_key, attachment_key = (str(uuid4()) for _ in range(4))
        saved = await self.create("follow-up/cases", body, role="veterinarian", key=case_key)
        outcome = self.outcome_body()
        await self.create(f"follow-up/cases/{saved['id']}/outcomes", outcome, role="veterinarian", key=outcome_key)
        execution = {"occurred_at": T2, "source": "سجل خاص", "outcome": "partial", "note": "نتيجة سريرية خاصة"}
        await self.create(f"tasks/{saved['task_id']}/executions", execution, role="veterinarian", key=task_key)
        attachment = {"resource_type": "task", "resource_id": saved["task_id"], "media_type": "text/plain",
                      "content_base64": base64.b64encode(b"private clinical record").decode()}
        await self.create("attachments", attachment, role="veterinarian", key=attachment_key)
        after = self.effect_counts()
        self.role_profile("veterinarian", "operator")
        try:
            for suffix, payload, key in (("follow-up/cases", body, case_key),
                (f"follow-up/cases/{saved['id']}/outcomes", outcome, outcome_key),
                (f"tasks/{saved['task_id']}/executions", execution, task_key), ("attachments", attachment, attachment_key)):
                with self.subTest(suffix=suffix):
                    denied = await self.request(suffix, payload, role="veterinarian", key=key)
                    self.assertEqual(denied.status_code, 403, denied.text)
                    self.assertNotIn(saved["note"], denied.text)
            batch = await self.request("events:batch", {"operations": [{"operation_id": outcome_key,
                "kind": "follow-up/cases/{resource_id}/outcomes", "resource_id": saved["id"], "payload": outcome}]}, role="veterinarian")
            self.assertEqual(batch.status_code, 200, batch.text)
            self.assertEqual(batch.json()["results"][0]["status"], "rejected")
            self.assertNotIn("receipt", batch.json()["results"][0])
            self.assertEqual(self.effect_counts(), after)
        finally:
            self.role_profile("veterinarian", "veterinarian")

    async def test_case_and_outcome_rollback_with_outbox_failure_then_replay_once(self):
        animal = await self.animal()
        observation = await self.observation(animal)
        body = self.case_body(animal, observation)
        case_key, outcome_key = str(uuid4()), str(uuid4())
        async def failing_write(suffix, payload, key):
            before = self.effect_counts()
            with self.herd.state.database.transaction(principal=self.scope) as con:
                con.execute("CREATE TRIGGER test_fail_v8_outbox BEFORE INSERT ON domain_outbox BEGIN SELECT RAISE(ABORT, 'injected commit boundary'); END")
            try:
                failed = await self.request(suffix, payload, role="veterinarian", key=key)
                self.assertEqual(failed.status_code, 500, failed.text)
                self.assertEqual(self.effect_counts(), before)
            finally:
                with self.herd.state.database.transaction(principal=self.scope) as con:
                    con.execute("DROP TRIGGER test_fail_v8_outbox")
        await failing_write("follow-up/cases", body, case_key)
        saved = await self.create("follow-up/cases", body, role="veterinarian", key=case_key)
        suffix = f"follow-up/cases/{saved['id']}/outcomes"
        await failing_write(suffix, self.outcome_body(), outcome_key)
        self.assertEqual((await self.request("follow-up/cases/" + saved["id"], role="veterinarian")).json()["version"], 1)
        result = await self.create(suffix, self.outcome_body(), role="veterinarian", key=outcome_key)
        repeated = await self.request(suffix, self.outcome_body(), role="veterinarian", key=outcome_key)
        self.assertEqual((repeated.status_code, repeated.json()), (200, result))
        self.assertEqual(len(self.facts("task.executions", saved["task_id"])), 1)
        with closing(self.herd.state.database.connect(principal=self.scope)) as con:
            events = [json.loads(row[0]) for row in con.execute("SELECT envelope_json FROM domain_outbox WHERE tenant_id=? AND farm_id=?", (self.scope.tenant_id, self.farm))]
            selected = [event for event in events if event["operation_id"] in {case_key, outcome_key}]
            self.assertEqual(len(selected), 2)
            self.assertTrue(all(set(event["payload"]) == {"resource_id"} for event in selected))

    async def test_one_open_case_per_source_and_category_and_versioned_closure(self):
        animal = await self.animal()
        observation = await self.observation(animal)
        body = self.case_body(animal, observation)
        saved = await self.create("follow-up/cases", body, role="veterinarian")
        before = self.effect_counts()
        duplicate = await self.request("follow-up/cases", body, role="veterinarian")
        self.assertEqual(duplicate.status_code, 409, duplicate.text)
        self.assertEqual(duplicate.json()["error"]["code"], "follow_up_already_open")
        self.assertEqual(self.effect_counts(), before)
        suffix = f"follow-up/cases/{saved['id']}/outcomes"
        for changes, status in (({"expected_version": 2}, 409), ({"occurred_at": T0}, 409),
            ({"outcome": "resolved", "task_outcome": "failed"}, 422), ({"outcome": "diagnosis"}, 422),
            ({"dose": "5"}, 422), ({"product": "invented"}, 422)):
            denied = await self.request(suffix, self.outcome_body(**changes), role="veterinarian")
            self.assertEqual(denied.status_code, status, denied.text)
            self.assertEqual(self.effect_counts(), before)
        closed = await self.create(suffix, self.outcome_body(outcome="dismissed"), role="veterinarian")
        self.assertEqual((closed["state"], closed["version"]), ("closed", 2))
        stale = await self.request(suffix, self.outcome_body(), role="veterinarian")
        self.assertEqual(stale.status_code, 409, stale.text)
        closed_again = await self.request(suffix, self.outcome_body(expected_version=2, occurred_at=T3), role="veterinarian")
        self.assertEqual(closed_again.status_code, 409, closed_again.text)
        after_close = self.effect_counts()
        backdated = await self.request("follow-up/cases", body, role="veterinarian")
        self.assertEqual(backdated.status_code, 409, backdated.text)
        self.assertEqual(self.effect_counts(), after_close)
        # A new human operation after closure is explicitly a new case, preserving the old one.
        reopened = await self.create("follow-up/cases", {**body, "opened_at": T3}, role="veterinarian")
        self.assertNotEqual(reopened["id"], saved["id"])
        self.assertNotEqual(reopened["task_id"], saved["task_id"])
        self.assertEqual((reopened["state"], reopened["version"]), ("open", 1))

    async def test_actual_access_role_matrix_for_followup_create_list_and_batch(self):
        animal = await self.animal()
        clinical_case = None
        for role in ("owner", "manager", "operator", "viewer", "veterinarian", "nutritionist", "storekeeper", "accountant", "collaborator"):
            for category in ("general", "clinical"):
                with self.subTest(role=role, category=category):
                    alert = await self.alert(animal)
                    body = self.case_body(animal, alert, category=category, source_kind="tracking_alert")
                    allowed = role in ({"owner", "manager", "operator", "veterinarian"} if category == "general" else {"owner", "manager", "veterinarian"})
                    result = await self.request("follow-up/cases", body, role=role)
                    self.assertEqual(result.status_code, 201 if allowed else 403, result.text)
                    if category == "clinical" and allowed:
                        clinical_case = result.json()
                    listing = await self.request("follow-up/cases", role=role, query={"category": category})
                    can_read = role != "collaborator" and (category == "general" or role in {"owner", "manager", "veterinarian"})
                    self.assertEqual(listing.status_code, 200 if can_read else 403, listing.text)
                    if can_read:
                        self.assertTrue(all(row["category"] == category for row in listing.json()["items"]))
        denied = await self.request("follow-up/cases/" + clinical_case["id"], role="operator")
        self.assertEqual(denied.status_code, 403, denied.text)
        alert = await self.alert(animal)
        body = self.case_body(animal, alert, category="general", source_kind="tracking_alert")
        key = str(uuid4())
        batch_body = {"operations": [{"operation_id": key, "kind": "follow-up/cases", "payload": body}]}
        first = await self.request("events:batch", batch_body, role="operator")
        repeated = await self.request("events:batch", batch_body, role="operator")
        self.assertEqual(first.status_code, 200, first.text)
        self.assertEqual(first.json()["results"][0]["status"], "accepted")
        self.assertFalse(first.json()["results"][0]["replay"])
        self.assertTrue(repeated.json()["results"][0]["replay"])
        self.assertEqual(first.json()["results"][0]["receipt"], repeated.json()["results"][0]["receipt"])

    async def test_clinical_tasks_and_attachments_do_not_leak_through_general_or_shared_routes(self):
        animal = await self.animal()
        observation = await self.observation(animal)
        created = await self.create("follow-up/cases", self.case_body(animal, observation), role="veterinarian")
        task_id = created["task_id"]
        executions = f"tasks/{task_id}/executions"
        actual = {"occurred_at": T2, "source": "زيارة", "outcome": "completed", "note": "ملاحظة سريرية خاصة"}
        attachment = {"resource_type": "task", "resource_id": task_id, "media_type": "text/plain",
                      "content_base64": base64.b64encode("مرفق سريري خاص".encode()).decode()}
        for role in ("operator", "viewer", "accountant", "nutritionist", "storekeeper"):
            with self.subTest(role=role):
                tasks = await self.request("tasks", role=role)
                self.assertEqual(tasks.status_code, 200, tasks.text)
                self.assertNotIn(task_id, [row["id"] for row in tasks.json()["items"]])
                for suffix, payload, query in (
                    ("tasks", None, {"include_clinical": "true"}),
                    (executions, None, None), (executions, actual, None),
                    ("attachments", attachment, None),
                    ("follow-up/cases/" + created["id"], None, None),
                    (f"follow-up/cases/{created['id']}/outcomes", self.outcome_body(), None),
                ):
                    denied = await self.request(suffix, payload, role=role, query=query)
                    self.assertEqual(denied.status_code, 403, denied.text)
                    self.assertNotIn("ملاحظة سريرية خاصة", denied.text)
        allowed = await self.request("tasks", role="veterinarian", query={"include_clinical": "true"})
        self.assertIn(task_id, [row["id"] for row in allowed.json()["items"]])
        executed = await self.create(executions, actual, role="veterinarian")
        self.assertEqual(executed["category"], "clinical")
        still_open = await self.request("follow-up/cases/" + created["id"], role="veterinarian")
        self.assertEqual((still_open.json()["state"], still_open.json()["version"]), ("open", 1))
        saved = await self.create("attachments", attachment, role="veterinarian")
        self.assertEqual(saved["category"], "clinical")
        for role in ("operator", "viewer", "accountant", "nutritionist", "storekeeper"):
            listed = await self.request("attachments", role=role)
            self.assertNotIn(saved["id"], [row["id"] for row in listed.json()["items"]])
            denied = await self.request("attachments/" + saved["id"], role=role)
            self.assertEqual(denied.status_code, 403, denied.text)
        downloadable = await self.request("attachments/" + saved["id"], role="veterinarian")
        self.assertEqual((downloadable.status_code, downloadable.content.decode()), (200, "مرفق سريري خاص"))
        grant_body = {"grantee_id": self.identities["collaborator"]["actor_id"], "resource_type": "task",
            "resource_id": task_id, "valid_from": T0, "valid_until": "2026-12-10T08:00:00Z",
            "can_execute": True, "source": "مشاركة عمل محددة"}
        denied = await self.request("sharing/grants", grant_body)
        self.assertEqual(denied.status_code, 422, denied.text)
        # A previously stored grant must not override the task's clinical boundary.
        from services.herd.store import Store
        with self.herd.state.database.transaction(principal=self.scope) as con:
            Store(con, self.scope, NOW).record("sharing/grants", grant_body["grantee_id"],
                {**grant_body, "can_locate": False, "reason": None}, T0)
        shared = await self.request("shared/tasks", role="collaborator")
        self.assertEqual(shared.status_code, 200, shared.text)
        self.assertNotIn(task_id, [row["id"] for row in shared.json()["items"]])
        denied = await self.request(f"shared/tasks/{task_id}/executions", actual, role="collaborator")
        self.assertEqual(denied.status_code, 404, denied.text)


class AlertFollowUpPostgresV8Tests(unittest.TestCase):
    """All three real services use dedicated restricted native PostgreSQL roles."""
    @classmethod
    def setUpClass(cls):
        from services.herd.owner_clients import TrackingClient
        from tools.local_lab_v6 import native_cluster
        from tools.pg_migrate import identity_maintenance, migrate
        binary = shutil.which("pg_ctl")
        bin_dir = os.environ.get("LIVESTOCK_PG_BIN") or (str(Path(binary).parent) if binary else None)
        if not bin_dir:
            raise unittest.SkipTest("Native PostgreSQL requires LIVESTOCK_PG_BIN or pg_ctl on PATH.")
        cls.temp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(cls.temp.cleanup)
        cls.root = Path(cls.temp.name)
        cluster = native_cluster(Path(bin_dir), cls.root)
        cls.lab = cluster.__enter__()
        cls.addClassCleanup(cluster.__exit__, None, None, None)
        cls.dsns, cls.owner_dsns, cls.roles, contexts = {}, {}, {}, []
        import psycopg
        for service in ("access", "herd", "tracking"):
            owner, app, role = cls.lab.provision("v8_" + service)
            migration = migrate(owner, role, service)
            cls.dsns[service], cls.owner_dsns[service], cls.roles[service] = app, owner, role
            with psycopg.connect(app) as con:
                version = con.execute("SELECT current_setting('server_version')").fetchone()[0]
                flags = con.execute("SELECT rolsuper,rolbypassrls,rolcreatedb,rolcreaterole,rolreplication FROM pg_roles WHERE rolname=current_user").fetchone()
                if flags != (False, False, False, False, False):
                    raise AssertionError((service, flags))
                policies = con.execute("SELECT relname,relrowsecurity,relforcerowsecurity,pg_get_userbyid(relowner)=current_user "
                    "FROM pg_class WHERE relnamespace='public'::regnamespace AND relkind='r' ORDER BY relname").fetchall()
                contexts.append({"service": service, "server_version": version, "application_role": role,
                    "role_flags": dict(zip(("superuser", "bypass_rls", "create_db", "create_role", "replication"), flags)),
                    "migration": migration, "tables": [dict(zip(("name", "rls_enabled", "rls_forced", "application_owns_table"), row)) for row in policies]})
        write_evidence("native_postgres_context", contexts)
        password = secrets.token_urlsafe(34)
        with identity_maintenance(cls.owner_dsns["access"]) as admin:
            cls.owner = provision(None, username="pg-v8-owner", password=password, display_name="Native owner", database=admin)
        cls.scope = Principal(cls.owner["actor_id"], cls.owner["tenant_id"], cls.owner["farm_id"], "owner")
        cls.farm = cls.scope.farm_id
        cls.db = Database(cls.dsns["herd"])
        access = access_app(cls.dsns["access"], clock=lambda: NOW)
        access_transport = httpx.ASGITransport(app=access, raise_app_exceptions=False)
        cls.authority = AccessClient("http://access.test", transport=access_transport)
        cls.herd = herd_app(cls.dsns["herd"], cls.authority, clock=lambda: NOW, attachment_dir=cls.root / "files")
        core_transport = httpx.ASGITransport(app=cls.herd, raise_app_exceptions=False)
        tracking = tracking_app(cls.dsns["tracking"], cls.authority,
            HerdClient("http://core.test", transport=core_transport), clock=lambda: NOW)
        track_transport = httpx.ASGITransport(app=tracking, raise_app_exceptions=False)
        cls.alert_owner = TrackingClient("http://tracking.test", transport=track_transport)
        cls.herd.state.tracking_client = cls.alert_owner
        cls.transports = {"core": core_transport, "tracking": track_transport, "access": access_transport}
        cls.receipts = []
        cls.addClassCleanup(lambda: write_evidence("native_postgres_owner_http_receipts", cls.receipts))
        async def login():
            async with httpx.AsyncClient(transport=access_transport, base_url="http://access.test") as client:
                response = await client.post("/v1/login", json={"username": "pg-v8-owner", "password": password})
                if response.status_code != 200:
                    raise AssertionError(response.text)
                return response.json()["access_token"]
        cls.token = asyncio.run(login())

    def request(self, suffix, body=None, *, key=None, service="core", transport=None):
        async def send():
            headers = {"Authorization": "Bearer " + self.token}
            if body is not None:
                headers["Idempotency-Key"] = key or str(uuid4())
            async with httpx.AsyncClient(transport=transport or self.transports[service], base_url="http://owner.test") as client:
                return await client.request("GET" if body is None else "POST", f"/v1/farms/{self.farm}/{suffix}",
                                            json=body, headers=headers)
        response = asyncio.run(send())
        self.receipts.append({"case": self._testMethodName, "service": service, "suffix": suffix,
            "status": response.status_code, "body": response.json(), "correlation_id": response.headers.get("x-correlation-id")})
        return response

    def create(self, suffix, body, **kwargs):
        response = self.request(suffix, body, **kwargs)
        self.assertEqual(response.status_code, 201, response.text)
        return response.json()

    def origin(self):
        animal = self.create("animals", {"tag": None, "species": "goat", "sex": "female", "breed": None,
            "dam_id": None, "sire_id": None, "birth": {"mode": "unknown"}})
        alert = self.create("alerts", {"animal_id": animal["id"], "observation": "Native PG human observation",
            "observed_at": T0, "source_reference": "native source sheet"}, service="tracking")
        return animal, alert

    def case_body(self, animal, alert):
        return {"animal_id": animal["id"], "category": "clinical", "source_kind": "tracking_alert",
            "source_id": alert["id"], "expected_source_version": 1, "opened_at": T1,
            "source": "native human request", "note": "Human follow-up without diagnosis",
            "task_title": "Observe and record human outcome", "due_at": T3}

    def outcome_body(self, **changes):
        return {"expected_version": 1, "occurred_at": T2, "source": "native human visit",
            "outcome": "uncertain", "task_outcome": "completed", "note": "No medical inference", **changes}

    def counts(self):
        with closing(self.db.connect(principal=self.scope)) as con:
            return {table: con.execute(f"SELECT count(*) FROM {table}").fetchone()[0]
                    for table in ("core_facts", "core_operation_ids", "herd_idempotency", "herd_audit", "domain_outbox")}

    def overlap(self, commands, statuses):
        """Hold the real farm lock until both independent HTTP workers are blocked."""
        import psycopg
        barrier = threading.Barrier(3)
        def worker(command):
            barrier.wait(timeout=10)
            return self.request(command["suffix"], command["body"], key=command["key"])
        waiting = []
        with ThreadPoolExecutor(max_workers=2) as pool:
            with self.db.transaction(principal=self.scope):
                futures = [pool.submit(worker, command) for command in commands]
                barrier.wait(timeout=10)
                deadline = time.monotonic() + 10
                with psycopg.connect(self.lab.admin_dsn("v8_herd"), autocommit=True) as observer:
                    while time.monotonic() < deadline:
                        rows = observer.execute("SELECT pid,usename,datname,state,wait_event_type,wait_event FROM pg_stat_activity "
                            "WHERE datname='v8_herd' AND usename=%s AND wait_event_type='Lock' AND wait_event='advisory'", (self.roles["herd"],)).fetchall()
                        if len(rows) >= 2:
                            waiting = [dict(zip(("pid", "role", "database", "state", "wait_type", "wait_event"), row)) for row in rows]
                            break
                        if any(future.done() for future in futures):
                            break
                        time.sleep(.025)
            results = [future.result(timeout=20) for future in futures]
        proof = {"case": self._testMethodName, "backend": "native PostgreSQL", "transport": "actual Access/Core/Tracking ASGI",
            "overlapping_blocked_sessions": waiting, "commands": [
                {**command, "status": result.status_code, "receipt": result.json()} for command, result in zip(commands, results)]}
        write_evidence(self._testMethodName, proof)
        self.assertGreaterEqual(len(waiting), 2, proof)
        self.assertEqual(sorted(result.status_code for result in results), statuses, proof)
        return results

    def test_native_concurrent_same_source_creates_one_open_clinical_case_and_task(self):
        animal, alert = self.origin()
        body = self.case_body(animal, alert)
        before = self.counts()
        commands = [{"suffix": "follow-up/cases", "body": {**body, "note": note}, "key": str(uuid4())}
                    for note in ("first human request", "second human request")]
        responses = self.overlap(commands, [201, 409])
        winner = next(i for i, response in enumerate(responses) if response.status_code == 201)
        self.assertEqual(responses[1 - winner].json()["error"]["code"], "follow_up_already_open")
        saved = responses[winner].json()
        after = self.counts()
        self.assertEqual({name: after[name] - before[name] for name in after}, {
            "core_facts": 3, "core_operation_ids": 1, "herd_idempotency": 1, "herd_audit": 1, "domain_outbox": 1})
        repeated = self.request("follow-up/cases", commands[winner]["body"], key=commands[winner]["key"])
        self.assertEqual((repeated.status_code, repeated.json()), (200, saved))
        for principal in (self.scope, Principal(self.scope.actor_id, self.scope.tenant_id, str(uuid4()), "owner"),
                          Principal(self.scope.actor_id, str(uuid4()), self.farm, "owner"), None):
            with self.subTest(principal=principal), closing(self.db.connect(principal=principal)) as con:
                self.assertEqual(con.execute("SELECT count(*) FROM core_facts WHERE id=?", (saved["id"],)).fetchone()[0], int(principal == self.scope))

    def test_native_concurrent_outcomes_preserve_one_version_and_atomic_execution(self):
        animal, alert = self.origin()
        saved = self.create("follow-up/cases", self.case_body(animal, alert))
        before = self.counts()
        suffix = f"follow-up/cases/{saved['id']}/outcomes"
        commands = [{"suffix": suffix, "body": self.outcome_body(note=note), "key": str(uuid4())}
                    for note in ("first observation", "second observation")]
        responses = self.overlap(commands, [201, 409])
        winner = next(i for i, response in enumerate(responses) if response.status_code == 201)
        self.assertEqual(responses[1 - winner].json()["error"]["code"], "version_conflict")
        after = self.counts()
        self.assertEqual({name: after[name] - before[name] for name in after}, {
            "core_facts": 3, "core_operation_ids": 1, "herd_idempotency": 1, "herd_audit": 1, "domain_outbox": 1})
        current = self.request("follow-up/cases/" + saved["id"]).json()
        self.assertEqual((current["version"], current["latest_outcome"]["id"]), (2, responses[winner].json()["id"]))
        repeated = self.request(suffix, commands[winner]["body"], key=commands[winner]["key"])
        self.assertEqual((repeated.status_code, repeated.json()), (200, responses[winner].json()))
        self.assertEqual(len(self.request(f"tasks/{saved['task_id']}/executions").json()["items"]), 1)

    def test_native_concurrent_exact_retry_and_restart_keep_one_receipt(self):
        animal, alert = self.origin()
        body, key = self.case_body(animal, alert), str(uuid4())
        command = {"suffix": "follow-up/cases", "body": body, "key": key}
        before = self.counts()
        responses = self.overlap([command, command], [200, 201])
        self.assertEqual(responses[0].json(), responses[1].json())
        after = self.counts()
        self.assertEqual({name: after[name] - before[name] for name in after}, {
            "core_facts": 3, "core_operation_ids": 1, "herd_idempotency": 1, "herd_audit": 1, "domain_outbox": 1})
        restarted = herd_app(self.dsns["herd"], self.authority, clock=lambda: NOW,
                            attachment_dir=self.root / "files", tracking_client=self.alert_owner)
        transport = httpx.ASGITransport(app=restarted, raise_app_exceptions=False)
        saved = responses[0].json()
        self.assertEqual(self.request("follow-up/cases/" + saved["id"], transport=transport).json(), saved)
        replay = self.request("follow-up/cases", body, key=key, transport=transport)
        self.assertEqual((replay.status_code, replay.json()), (200, saved))

    def test_native_outbox_failure_rolls_back_clinical_case_then_retry_succeeds(self):
        import psycopg
        animal, alert = self.origin()
        body, key = self.case_body(animal, alert), str(uuid4())
        before = self.counts()
        with psycopg.connect(self.owner_dsns["herd"]) as con:
            con.execute("CREATE TRIGGER test_fail_v8_outbox BEFORE INSERT ON domain_outbox FOR EACH ROW EXECUTE FUNCTION livestock_immutable()")
        try:
            failed = self.request("follow-up/cases", body, key=key)
            self.assertEqual(failed.status_code, 500, failed.text)
            self.assertEqual(self.counts(), before)
        finally:
            with psycopg.connect(self.owner_dsns["herd"]) as con:
                con.execute("DROP TRIGGER test_fail_v8_outbox ON domain_outbox")
        saved = self.create("follow-up/cases", body, key=key)
        repeated = self.request("follow-up/cases", body, key=key)
        self.assertEqual((repeated.status_code, repeated.json()), (200, saved))
