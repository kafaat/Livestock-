"""Independent contract regressions. Existing synthetic Access/Herd/upstream fixtures are explicitly reused."""
import asyncio
from contextlib import closing
from datetime import datetime, timezone
import unittest
from uuid import uuid4

import httpx
from fastapi import FastAPI

from common.api import install_errors
from tests import test_adapter_v6 as adapter
from tests import test_tracking_v6 as tracking


class TrackingReview(unittest.IsolatedAsyncioTestCase):
    asyncSetUp = tracking.TrackingTests.asyncSetUp
    asyncTearDown = tracking.TrackingTests.asyncTearDown
    post = tracking.TrackingTests.post
    device = tracking.TrackingTests.device
    assign = tracking.TrackingTests.assign

    async def test_transferred_collar_coverage_counts_current_animals_only(self):
        collar = await self.device()
        for animal, when, version in (
            (self.a, "2026-12-01T00:00:00Z", 1),
            (self.b, "2026-12-05T00:00:00Z", 2),
        ):
            self.assertEqual((await self.assign(collar, animal, when, version)).status_code, 201)
        events = [
            {"provider_event_id": "before", "device_id": collar["id"], "observed_at": "2026-12-02T00:00:00Z",
             "kind": "position", "latitude": "15.1", "longitude": "44.1"},
            {"provider_event_id": "after", "device_id": collar["id"], "observed_at": "2026-12-07T09:59:30Z",
             "kind": "position", "latitude": "15.2", "longitude": "44.2"},
        ]
        self.assertEqual((await self.post("/telemetry:batch", {"events": events})).status_code, 201)
        result = (await self.client.get("/v1/farms/farm-a/map")).json()
        self.assertEqual(len(result["items"]), 2)  # Keep both animals' last measurements visible.
        self.assertEqual(result["coverage"]["currently_assigned"], 1)
        self.assertEqual(result["coverage"]["located_animals"], 1)

    async def test_known_birth_bounds_device_assignment_without_inventing_unknown_date(self):
        self.herd.animals[self.a].update(farm_id=self.farm, birth={"mode":"known", "date":"2026-12-05"})
        self.herd.animals[self.b].update(farm_id=self.farm, birth={"mode":"unknown"})
        collar = await self.device()
        before_birth = await self.assign(collar,self.a,"2026-12-01T00:00:00Z",1)
        self.assertEqual(before_birth.status_code,422)
        self.assertEqual((await self.assign(collar,self.b,"2026-12-01T00:00:00Z",1)).status_code,201)


class AdapterReview(unittest.IsolatedAsyncioTestCase):
    asyncSetUp = adapter.AdapterTests.asyncSetUp
    asyncTearDown = adapter.AdapterTests.asyncTearDown

    async def test_missing_rotated_credential_reports_explicit_dependency_unavailability(self):
        url = "/v1/farms/farm-local/context"
        self.assertEqual((await self.client.get(url)).status_code,200)
        # A local operator rotated the service credential file between requests.
        self.secret.unlink()
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=self.app,raise_app_exceptions=False),
            base_url="http://adapter", headers=self.client.headers,
        ) as client:
            response = await client.get(url)
        self.assertEqual(response.status_code,503)
        self.assertNotIn("context",response.json())

    async def test_old_inflight_success_cannot_replace_newer_authorization_decision(self):
        started = asyncio.Event()
        release = asyncio.Event()
        calls = 0

        async def upstream(request):
            nonlocal calls
            calls += 1
            if calls == 1:
                started.set()
                await asyncio.wait_for(release.wait(), timeout=3)
                return httpx.Response(200,json={"tenant_id":"tenant-remote","field_id":"field-remote",
                    "generated_at":"2026-12-07T10:00:00Z"})
            return httpx.Response(403,json={"detail":"denied"})

        app = self.module.create_app(self.root/"concurrent.sqlite3",adapter.Access(),
            sahool_url="https://sahool.example",mappings_file=self.mapping,token_file=self.secret,
            transport=httpx.MockTransport(upstream),clock=lambda:datetime(2026,12,7,10,tzinfo=timezone.utc))
        url = "/v1/farms/farm-local/context"
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),base_url="http://local",
                                     headers=self.client.headers) as client:
            earlier = asyncio.create_task(client.get(url))
            await asyncio.wait_for(started.wait(),timeout=3)
            try:
                self.assertEqual((await client.get(url)).status_code,502)
            finally:
                release.set()
            result = await earlier
        self.assertEqual(result.status_code,503)
        self.assertNotIn("context",result.json())
        with closing(app.state.database.connect()) as con:
            self.assertEqual(con.execute("SELECT COUNT(*) FROM adapter_snapshots").fetchone()[0],0)


class ErrorReview(unittest.IsolatedAsyncioTestCase):
    async def test_unexpected_error_preserves_trace_in_body_and_response_header(self):
        app = FastAPI()
        install_errors(app)
        @app.get("/diagnostic")
        def synthetic_fault():
            raise RuntimeError("unit test fault")

        trace = str(uuid4())
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app,raise_app_exceptions=False),base_url="http://local",
        ) as client:
            response = await client.get("/diagnostic",headers={"X-Correlation-ID":trace})
        self.assertEqual(response.status_code,500)
        self.assertEqual(response.json()["error"]["correlation_id"],trace)
        self.assertEqual(response.headers.get("x-correlation-id"),trace)
