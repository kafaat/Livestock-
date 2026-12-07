"""Independent checks of the temporal boundary consumer's trust boundary."""
import unittest
from uuid import uuid4

from tests import test_tracking_completion_v9 as fixture


INVALID_RINGS = {
    "longitude-out-of-range": [["181", "15"], ["182", "15"], ["182", "16"], ["181", "16"], ["181", "15"]],
    "pole-coordinate": [["44", "89"], ["45", "89"], ["45", "90"], ["44", "90"], ["44", "89"]],
    "unclosed-ring": [["44", "15"], ["45", "15"], ["45", "16"], ["44", "16"], ["44", "15.1"]],
    "repeated-vertex": [["44", "15"], ["45", "15"], ["45", "16"], ["45", "15"], ["44", "15"]],
    "zero-area-ring": [["44", "15"], ["45", "15"], ["46", "15"], ["44", "15"]],
    "self-intersection": [["44", "15"], ["46", "17"], ["44", "17"], ["46", "15"], ["47", "16"], ["44", "15"]],
    "unsupported-extent": [["-100", "15"], ["100", "15"], ["100", "16"], ["-100", "16"], ["-100", "15"]],
}


class TrackingBoundaryProtocolReviewTests(unittest.IsolatedAsyncioTestCase):
    asyncSetUp = fixture.TrackingCompletionV9Tests.asyncSetUp
    request = fixture.TrackingCompletionV9Tests.request
    animal = fixture.TrackingCompletionV9Tests.animal
    device = fixture.TrackingCompletionV9Tests.device
    boundary = fixture.TrackingCompletionV9Tests.boundary
    assignment = fixture.TrackingCompletionV9Tests.assignment
    measurement = fixture.TrackingCompletionV9Tests.measurement
    counts = fixture.TrackingCompletionV9Tests.counts

    async def test_invalid_core_geometry_cannot_be_committed_as_boundary_provenance(self):
        boundary, animal = await self.boundary(), await self.animal()
        for label, ring in INVALID_RINGS.items():
            with self.subTest(protocol=label):
                device = await self.device()
                before = self.counts()
                self.core_transport.boundary_response = (200, {**boundary, "ring": ring})
                result = await self.request("/device-assignments", self.assignment(device, animal, boundary=boundary), status=503)
                self.assertEqual(result["error"]["code"], "BOUNDARY_UNAVAILABLE")
                self.assertEqual(self.counts(), before)
                devices = (await self.request("/devices"))["items"]
                self.assertEqual(next(row["version"] for row in devices if row["id"] == device["id"]), 1)
        self.core_transport.boundary_response = None
        device = await self.device()
        result = await self.request("/device-assignments", self.assignment(device, animal, boundary=boundary))
        self.assertEqual(result["boundary_at_assignment"], boundary)

    async def test_invalid_boundary_geometry_rejects_whole_telemetry_batch_and_same_intent_can_retry(self):
        boundary, animal = await self.boundary(), await self.animal()
        plain, bound = await self.device(), await self.device()
        await self.request("/device-assignments", self.assignment(plain, animal))
        await self.request("/device-assignments", self.assignment(bound, animal, boundary=boundary))
        body = {"events": [self.measurement(plain, fixture.T3), self.measurement(bound, fixture.T3)]}
        key, before = str(uuid4()), self.counts()
        for label, ring in INVALID_RINGS.items():
            with self.subTest(protocol=label):
                self.core_transport.boundary_response = (200, {**boundary, "ring": ring})
                result = await self.request("/telemetry:batch", body, key=key, status=503)
                self.assertEqual(result["error"]["code"], "BOUNDARY_UNAVAILABLE")
                self.assertEqual(self.counts(), before)
        self.core_transport.boundary_response = None
        result = await self.request("/telemetry:batch", body, key=key)
        self.assertEqual(len(result["items"]), 2)
        self.assertIsNone(result["items"][0]["boundary_snapshot"])
        self.assertEqual(result["items"][1]["boundary_snapshot"], boundary)
        after = self.counts()
        self.assertEqual(after["tracking_measurements"], before["tracking_measurements"] + 2)
        self.assertEqual(after["domain_outbox"], before["domain_outbox"] + 2)
        self.assertEqual(await self.request("/telemetry:batch", body, key=key, status=200), result)
        self.assertEqual(self.counts(), after)


if __name__ == "__main__":
    unittest.main()
