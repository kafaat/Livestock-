"""Independent downstream-fault review of the read-only evidence explainer.

Sessions, authorization and fixture records are real SQLite/ASGI implementations.
Only the expressly malformed owner response is replaced in these fault tests.
"""
import copy
import unittest
from uuid import uuid4

import httpx

from tests import test_assistant_v7 as original
from tests import test_integration as integration
from tests.test_role_concurrency_v7 import evidence


class AssistantProvenanceReviewV7Tests(unittest.IsolatedAsyncioTestCase):
    asyncSetUp = original.EvidenceAssistantTests.asyncSetUp
    asyncTearDown = original.EvidenceAssistantTests.asyncTearDown
    build_apps = original.EvidenceAssistantTests.build_apps
    gateway = original.EvidenceAssistantTests.gateway
    login = original.EvidenceAssistantTests.login
    headers = original.EvidenceAssistantTests.headers
    path = original.EvidenceAssistantTests.path
    animal = original.EvidenceAssistantTests.animal
    brief = original.EvidenceAssistantTests.brief

    async def replaced(self, service, topic, record, params):
        def malformed(_request):
            return httpx.Response(200, json=record)
        gateway = self.gateway({**self.transports, service: httpx.MockTransport(malformed)})
        async with httpx.AsyncClient(base_url=integration.ORIGIN,
                transport=httpx.ASGITransport(app=gateway, raise_app_exceptions=False),
                cookies=self.client.cookies) as client:
            return await client.get("/v1/livestock/assistant/" + topic,
                                    params={"farm_id": self.farm, **params})

    async def test_valid_uuid_forms_are_normalized_before_source_identity_comparison(self):
        animal = await self.animal()
        cases = []
        for value in (animal["id"].upper(), animal["id"].replace("-", "")):
            with self.subTest(uuid_form=value):
                result = await self.brief("animal", animal_id=value)
                cases.append({"input_id": value, "canonical_id": animal["id"],
                              "status": result.status_code, "body": result.json()})
                evidence("assistant_uuid_normalization", cases)
                self.assertEqual(result.status_code, 200, result.text)
                self.assertEqual(result.json()["evidence"][0]["resource_id"], animal["id"])

    async def test_period_explanation_rejects_missing_scope_or_changed_period_and_basis(self):
        params = {"from_at": "2026-03-01T00:00:00Z", "until_at": "2026-04-01T00:00:00Z", "revenue_basis": "invoice"}
        created = await self.client.post(self.path("financial-records"), headers=self.headers(), json={
            "kind": "invoice", "reference": str(uuid4()), "currency": "SAR", "amount": "123.45",
            "occurred_at": "2026-03-02T10:00:00Z", "ledger_owner": "local_operational"})
        self.assertEqual(created.status_code, 201, created.text)
        response = await self.client.get(self.path("reports/period"), params=params)
        self.assertEqual(response.status_code, 200, response.text)
        record = response.json()
        correct = await self.replaced("economics", "period", record, params)
        self.assertEqual(correct.status_code, 200, correct.text)
        cases = []
        for field, value in (("from_at", "2026-02-01T00:00:00Z"),
                             ("until_at", "2026-05-01T00:00:00Z"),
                             ("revenue_basis", "sale"), ("farm_id", None)):
            with self.subTest(field=field):
                malformed = {**record, field: value}
                if value is None:
                    malformed.pop(field)
                result = await self.replaced("economics", "period", malformed, params)
                cases.append({"malformed_field": field, "status": result.status_code, "body": result.json()})
                evidence("assistant_period_provenance_faults", cases)
                self.assertEqual(result.status_code, 503, result.text)
                self.assertEqual(result.json()["error"]["code"], "EVIDENCE_PROTOCOL_ERROR")
                self.assertNotIn("123.45", result.text)

    async def test_alert_explanation_rejects_review_for_another_alert(self):
        animal = await self.animal()
        created = await self.client.post(self.path("alerts"), headers=self.headers(), json={
            "animal_id": animal["id"], "observation": "Recorded observation", "observed_at": "2026-03-02T10:00:00Z",
            "source_reference": "field-sheet-v7"})
        self.assertEqual(created.status_code, 201, created.text)
        alert = created.json()
        review = await self.client.post(self.path("alerts/" + alert["id"] + "/reviews"), headers=self.headers(),
            json={"expected_version": 1, "outcome": "uncertain", "note": "review belongs to this alert", "follow_up": None})
        self.assertEqual(review.status_code, 201, review.text)
        actual = await self.client.get(self.path("alerts/" + alert["id"]))
        self.assertEqual(actual.status_code, 200, actual.text)
        record = copy.deepcopy(actual.json())
        correct = await self.replaced("tracking", "alert", record, {"alert_id": alert["id"]})
        self.assertEqual(correct.status_code, 200, correct.text)
        record["latest_review"]["alert_id"] = str(uuid4())
        record["latest_review"]["note"] = "WRONG_ALERT_REVIEW_PROVENANCE"
        result = await self.replaced("tracking", "alert", record, {"alert_id": alert["id"]})
        evidence("assistant_alert_provenance_fault", {"status": result.status_code, "body": result.json()})
        self.assertEqual(result.status_code, 503, result.text)
        self.assertEqual(result.json()["error"]["code"], "EVIDENCE_PROTOCOL_ERROR")
        self.assertNotIn("WRONG_ALERT_REVIEW_PROVENANCE", result.text)


if __name__ == "__main__":
    unittest.main()
