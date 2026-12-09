"""Every real producer outbox satisfies the Economics ingest contract.

Core, Supply and Tracking write facts through their own HTTP routes and owned
SQLite databases; each committed envelope is then signed with its producer key
and delivered to Economics. This proves the stricter farm/resource contract does
not reject facts the producers actually emit. ASGI transports only; this is not
native TCP, PostgreSQL or container acceptance.
"""
import os
import secrets
import time
import unittest
from unittest.mock import patch

from common.db import canonical_json
from common.outbox import KEY_NAMES, signature
from services.economics.app import SUPPLY_FACTS
from tests import test_independent_release_v6 as harness
from tests.test_independent_release_v6 import T0, T1, T2


class ProducerContractTests(unittest.IsolatedAsyncioTestCase):
    asyncSetUp = harness.IndependentReleaseTests.asyncSetUp
    client = harness.IndependentReleaseTests.client
    request = harness.IndependentReleaseTests.request
    animal = harness.IndependentReleaseTests.animal
    lot = harness.IndependentReleaseTests.lot

    def producer_keys(self):
        keys = {}
        for producer, variable in KEY_NAMES.items():
            key = secrets.token_hex(40).encode()
            path = self.root / (producer + ".key")
            path.write_bytes(key)
            path.chmod(0o600)
            keys[producer] = key
            self.enterContext(patch.dict(os.environ, {variable: str(path)}))
        return keys

    async def deliver(self, service, producer, key):
        items = (await self.request(service, "outbox", status=200)).json()["items"]
        acks = []
        for item in items:
            raw = canonical_json(item["envelope"]).encode()
            stamp = str(int(time.time()))
            response = await self.services["economics"].post("/internal/v1/events", content=raw, headers={
                "Content-Type": "application/json", "X-Event-Producer": producer, "X-Event-Timestamp": stamp,
                "X-Event-Signature": signature(key, stamp, raw)})
            self.assertEqual(response.status_code, 200, (item["envelope"]["event_type"], response.text))
            acks.append(response.json())
        return [item["envelope"] for item in items], acks

    async def test_all_real_producer_facts_are_accepted_and_redelivered_once(self):
        keys = self.producer_keys()
        animal = await self.animal()
        await self.request("core", f"animals/{animal['id']}/weights", {
            "quantity": "21", "unit": "kg", "observed_at": T1, "method": "scale", "source": "local scale"}, status=201)
        await self.request("core", "milk/observations", {
            "level": "individual", "subject_id": animal["id"], "quantity": "1.5", "unit": "L", "interval_start": T0,
            "interval_end": T1, "source": "local record", "disposition": "produced", "species": "goat",
            "activity": "milk"}, status=201)

        lot = await self.lot()
        issue = (await self.request("supply", "feed-issues", {
            "animal_id": animal["id"], "lot_id": lot["id"], "quantity": "2", "unit": "kg", "occurred_at": T1,
            "note": None}, status=201)).json()
        await self.request("supply", f"feed-lots/{lot['id']}/movements", {
            "kind": "return", "quantity": "1", "unit": "kg", "issue_id": issue["id"], "expected_version": 2,
            "occurred_at": T2, "reason": "observed unopened return"}, status=201)
        await self.request("supply", f"feed-issues/{issue['id']}/void",
                           {"expected_version": 2, "reason": "entered twice"}, status=200)
        ration_body = {"name": "documented recipe", "species": "goat", "activity": "maintenance", "state": "approved",
                       "source": "local witness", "components": [{"name": "feed", "quantity": "1", "unit": "kg"}]}
        ration = (await self.request("supply", "rations", ration_body, status=201)).json()
        await self.request("supply", f"rations/{ration['id']}/versions",
                           dict(ration_body, source="revised witness", expected_version=1), status=201)
        await self.request("supply", "feedings", {
            "ration_id": ration["id"], "ration_version": 2, "animal_id": animal["id"], "occurred_at": T2,
            "activity": "maintenance", "unit": "kg", "provided": "1", "leftover": "0.2", "waste": "0"}, status=201)
        material = (await self.request("supply", "material-lots", {
            "kind": "medication", "product": "product-local", "batch_ref": "batch-local",
            "supplier_ref": "supplier-local", "source": "receipt", "location": "store", "received_at": T0,
            "quantity": "3", "unit": "mL", "total_cost": "0.30", "currency": "SAR"}, status=201)).json()
        await self.request("supply", f"material-lots/{material['id']}/movements", {
            "kind": "transfer", "from_location": "store", "to_location": "ward", "quantity": "1", "unit": "mL",
            "expected_version": 1, "occurred_at": T1, "reason": "ward delivery"}, status=201)
        await self.request("supply", "material-reconciliations", {
            "lot_id": material["id"], "administration_id": animal["id"], "from_location": "ward",
            "reason": "match recorded administration"}, status=201)

        device = (await self.request("tracking", "devices", {
            "external_id": "external-1", "provider": "local", "name": "collar", "qualified_species": ["goat"],
            "source_reference": "local contract"}, status=201)).json()
        await self.request("tracking", "device-assignments", {
            "device_id": device["id"], "animal_id": animal["id"], "effective_from": T0, "expected_version": 1,
            "reason": "observed attachment"}, status=201)
        await self.request("tracking", "telemetry:batch", {"events": [{
            "device_id": device["id"], "provider_event_id": "observation-1", "observed_at": T1, "kind": "position",
            "latitude": "15.1", "longitude": "44.1", "accuracy_m": "4"}]}, status=201)

        delivered = {}
        for service, producer in (("core", "livestock-core"), ("supply", "supply-service"),
                                  ("tracking", "tracking-service")):
            envelopes, acks = await self.deliver(service, producer, keys[producer])
            self.assertTrue(envelopes, producer)
            self.assertFalse(any(ack["replay"] for ack in acks))
            delivered[producer] = {envelope["event_type"] for envelope in envelopes}
            # A relay that lost every acknowledgement redelivers the same receipts once.
            _, replays = await self.deliver(service, producer, keys[producer])
            self.assertEqual(replays, [dict(ack, replay=True) for ack in acks])

        self.assertLessEqual({"weight.recorded", "milk.observed"}, delivered["livestock-core"])
        self.assertLessEqual({"tracking.device.registered", "tracking.device.assigned",
                              "tracking.measurement.recorded"}, delivered["tracking-service"])
        # Only a correction of a pending reconciliation is not produced by this journey.
        self.assertEqual(set(SUPPLY_FACTS) - delivered["supply-service"], {"material.reconciliation_corrected"})
        summary = (await self.request("economics", "reports/summary", status=200)).json()
        for producer in delivered:
            self.assertEqual(summary["coverage"][producer]["missing_sequences"], 0, summary["coverage"])

    async def test_empty_optional_links_that_supply_accepts_are_accepted(self):
        # Supply treats "" like an absent issue/movement link, and so does every
        # Economics reader; ingest must not strand such a loss behind a 422.
        keys = self.producer_keys()
        lot = await self.lot()
        movement = (await self.request("supply", f"feed-lots/{lot['id']}/movements", {
            "kind": "waste", "quantity": "1", "unit": "kg", "issue_id": "", "movement_id": "", "expected_version": 1,
            "occurred_at": T2, "reason": "spoiled"}, status=201)).json()
        envelopes, acks = await self.deliver("supply", "supply-service", keys["supply-service"])
        recorded = [envelope for envelope in envelopes if envelope["event_type"] == "stock.movement_recorded"]
        self.assertEqual(len(recorded), 1)
        self.assertEqual(recorded[0]["resource_id"], movement["id"])
        self.assertEqual(len(acks), len(envelopes))


if __name__ == "__main__":
    unittest.main()
