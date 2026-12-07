"""Independent A07 boundary review using real Access/Core/Tracking handlers.

Only setup/request helpers are borrowed. No inherited author test catalog, no
mocked authority, and no product writes from the reviewer.
"""
import base64
from datetime import timedelta
import json
import os
from pathlib import Path
import unittest
from unittest.mock import patch
from uuid import uuid4

from tests import test_alert_followup_v8 as fixtures


class FollowUpReviewV8Tests(unittest.IsolatedAsyncioTestCase):
    setUpClass = classmethod(fixtures.AlertFollowUpV8Tests.setUpClass.__func__)
    asyncSetUp = fixtures.AlertFollowUpV8Tests.asyncSetUp
    request = fixtures.AlertFollowUpV8Tests.request
    create = fixtures.AlertFollowUpV8Tests.create
    animal = fixtures.AlertFollowUpV8Tests.animal
    observation = fixtures.AlertFollowUpV8Tests.observation
    alert = fixtures.AlertFollowUpV8Tests.alert
    case_body = fixtures.AlertFollowUpV8Tests.case_body
    outcome_body = fixtures.AlertFollowUpV8Tests.outcome_body
    facts = fixtures.AlertFollowUpV8Tests.facts
    effect_counts = fixtures.AlertFollowUpV8Tests.effect_counts
    role_profile = fixtures.AlertFollowUpV8Tests.role_profile

    def evidence(self, value):
        root = os.environ.get("LIVESTOCK_FOLLOWUP_REVIEW_EVIDENCE_DIR")
        if root:
            path = Path(root)
            path.mkdir(parents=True, exist_ok=True)
            (path / (self._testMethodName + ".json")).write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n")

    async def test_mixed_batch_revocation_rejects_all_clinical_receipt_surfaces_but_keeps_independent_task(self):
        animal = await self.animal()
        observation = await self.observation(animal)
        case_body = self.case_body(animal, observation, note="INDEPENDENT_PRIVATE_CASE")
        keys = [str(uuid4()) for _ in range(5)]
        case = await self.create("follow-up/cases", case_body, role="veterinarian", key=keys[0])
        outcome = self.outcome_body(note="INDEPENDENT_PRIVATE_OUTCOME")
        await self.create(f"follow-up/cases/{case['id']}/outcomes", outcome, role="veterinarian", key=keys[1])
        execution = {"occurred_at": fixtures.T2, "source": "private visit", "outcome": "partial", "note": "INDEPENDENT_PRIVATE_EXECUTION"}
        await self.create(f"tasks/{case['task_id']}/executions", execution, role="veterinarian", key=keys[2])
        attachment = {"resource_type": "task", "resource_id": case["task_id"], "media_type": "text/plain",
                      "content_base64": base64.b64encode(b"INDEPENDENT_PRIVATE_ATTACHMENT").decode()}
        await self.create("attachments", attachment, role="veterinarian", key=keys[3])
        permitted = {"title": "Independent permitted task", "due_at": fixtures.T3, "source": "general task sheet", "plan_id": None}
        operations = [
            {"operation_id": keys[0], "kind": "follow-up/cases", "payload": case_body},
            {"operation_id": keys[1], "kind": "follow-up/cases/{resource_id}/outcomes", "resource_id": case["id"], "payload": outcome},
            {"operation_id": keys[2], "kind": "tasks/{resource_id}/executions", "resource_id": case["task_id"], "payload": execution},
            {"operation_id": keys[3], "kind": "attachments", "payload": attachment},
            {"operation_id": keys[4], "kind": "tasks", "payload": permitted},
        ]
        before = self.effect_counts()
        self.role_profile("veterinarian", "operator")
        try:
            response = await self.request("events:batch", {"operations": operations}, role="veterinarian")
            self.assertEqual(response.status_code, 200, response.text)
            results = response.json()["results"]
            self.assertEqual(len(results), 5)
            for item in results[:4]:
                self.assertEqual(item["status"], "rejected")
                self.assertNotIn("receipt", item)
            self.assertNotIn("INDEPENDENT_PRIVATE_", response.text)
            self.assertEqual((results[4]["status"], results[4]["replay"]), ("accepted", False))
            after = self.effect_counts()
            self.assertEqual({name:after[name]-before[name] for name in after}, {
                "core_facts": 1, "core_operation_ids": 1, "herd_idempotency": 1, "herd_audit": 1, "domain_outbox": 1})
            self.evidence({"backend": "actual Access/Core/Tracking ASGI with real separate SQLite files",
                "batch": response.json(), "effects_before": before, "effects_after": after,
                "semantics": "five independent sequential operations; four revoked clinical replays rejected; permitted task committed once"})
        finally:
            self.role_profile("veterinarian", "veterinarian")

    async def test_clinical_filter_precedes_pagination_for_tasks_and_attachment_metadata(self):
        animal = await self.animal()
        observation = await self.observation(animal)
        case = await self.create("follow-up/cases", self.case_body(animal, observation), role="veterinarian")
        clinical_attachment = await self.create("attachments", {"resource_type": "task", "resource_id": case["task_id"],
            "media_type": "text/plain", "content_base64": base64.b64encode(b"hidden clinical document").decode()}, role="veterinarian")
        # Move only the deterministic fixture clock so the private attachment
        # sorts before the following general attachments, using actual handlers.
        general_tasks, general_attachments = [], []
        with patch.object(fixtures, "NOW", fixtures.NOW + timedelta(seconds=1)):
            for index in range(2):
                task = await self.create("tasks", {"title": "Public pagination task " + str(index),
                    "due_at": "2026-12-06T08:00:00Z", "source": "general schedule", "plan_id": None})
                general_tasks.append(task)
                general_attachments.append(await self.create("attachments", {"resource_type": "task", "resource_id": task["id"],
                    "media_type": "text/plain", "content_base64": base64.b64encode(("public document " + str(index)).encode()).decode()}))
        observations = {}
        for kind, hidden_id, required_ids in (("tasks", case["task_id"], {row["id"] for row in general_tasks}),
                                             ("attachments", clinical_attachment["id"], {row["id"] for row in general_attachments})):
            admitted = await self.request(kind, role="operator", query={"limit": 100})
            self.assertEqual(admitted.status_code, 200, admitted.text)
            rows = admitted.json()["items"]
            self.assertTrue(required_ids <= {row["id"] for row in rows})
            self.assertNotIn(hidden_id, [row["id"] for row in rows])
            pages = []
            for offset in range(len(rows) + 1):
                page = await self.request(kind, role="operator", query={"limit": 1, "offset": offset})
                self.assertEqual(page.status_code, 200, page.text)
                self.assertEqual(page.json()["items"], rows[offset:offset+1])
                pages.append(page.json())
            clinical = await self.request(kind, role="veterinarian", query={"include_clinical": "true", "limit": 100})
            self.assertEqual(clinical.status_code, 200, clinical.text)
            self.assertIn(hidden_id, [row["id"] for row in clinical.json()["items"]])
            unauthorized = await self.request(kind, role="operator", query={"include_clinical": "true"})
            self.assertEqual(unauthorized.status_code, 403, unauthorized.text)
            observations[kind] = {"public_ids": [row["id"] for row in rows], "hidden_id": hidden_id,
                                  "pages": pages, "clinical_inclusion_rejection": unauthorized.json()}
        self.evidence(observations)

    async def test_linked_task_execution_cannot_precede_the_followup_opening(self):
        results = []
        for category in ("general", "clinical"):
            animal = await self.animal()
            origin = await (self.alert(animal) if category == "general" else self.observation(animal))
            case = await self.create("follow-up/cases", self.case_body(animal, origin, category=category,
                source_kind="tracking_alert" if category == "general" else "health_observation"))
            if category == "general":
                await self.create("sharing/grants", {"grantee_id": self.identities["collaborator"]["actor_id"],
                    "resource_type": "task", "resource_id": case["task_id"], "valid_from": fixtures.T0,
                    "valid_until": "2026-12-10T08:00:00Z", "can_execute": True, "source": "explicit task grant"})
            before = self.effect_counts()
            body = {"occurred_at": fixtures.T0, "source": "dated visit sheet", "outcome": "completed",
                    "note": "Execution time before the linked human case opened"}
            routes = [(f"tasks/{case['task_id']}/executions", "owner")]
            if category == "general":
                routes.append((f"shared/tasks/{case['task_id']}/executions", "collaborator"))
            for suffix, role in routes:
                with self.subTest(category=category, surface=suffix):
                    response = await self.request(suffix, body, role=role)
                    results.append({"category": category, "surface": suffix, "case_id": case["id"],
                        "case_opened_at": case["opened_at"], "execution_status": response.status_code, "execution": response.json()})
                    self.evidence(results)
                    self.assertIn(response.status_code, (409, 422), response.text)
                    self.assertEqual(self.effect_counts(), before)
            with self.subTest(category=category, surface="events:batch"):
                batched = await self.request("events:batch", {"operations": [{"operation_id": str(uuid4()),
                    "kind": "tasks/{resource_id}/executions", "resource_id": case["task_id"], "payload": body}]})
                self.assertEqual(batched.status_code, 200, batched.text)
                item = batched.json()["results"][0]
                results.append({"category": category, "surface": "events:batch", "case_id": case["id"], "execution": item})
                self.evidence(results)
                self.assertIn(item["status"], ("rejected", "conflict"))
                self.assertNotIn("receipt", item)
                self.assertEqual(self.effect_counts(), before)
            # Execution before the task's due date remains valid after opening.
            accepted = await self.create(f"tasks/{case['task_id']}/executions", {**body, "occurred_at": fixtures.T2})
            self.assertEqual(accepted["occurred_at"], fixtures.T2)
            current = await self.request("follow-up/cases/" + case["id"])
            self.assertEqual((current.json()["state"], current.json()["version"]), ("open", 1))


if __name__ == "__main__":
    unittest.main()
