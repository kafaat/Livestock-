"""P02/C08 behavior through real Core and Tracking HTTP handlers and owned stores.

Access is the explicit synthetic fixture from test_herd. Network failure/race
injection wraps real Core responses; the browser companion uses native services.
No assertion here qualifies a physical collar, provider or farm deployment.
"""
import asyncio
from contextlib import closing
from datetime import datetime, timezone
import json
from pathlib import Path
import tempfile
import unittest
from uuid import uuid4

import httpx

from common.api import DomainError
from common.clients import HerdClient
from services.herd.app import create_app as create_core
from services.tracking.app import create_app as create_tracking
from tests import test_herd as legacy


T0 = '2026-12-01T00:00:00Z'
T1 = '2026-12-02T00:00:00Z'
T2 = '2026-12-03T00:00:00Z'
T3 = '2026-12-04T00:00:00Z'
T4 = '2026-12-05T00:00:00Z'
T5 = '2026-12-06T00:00:00Z'
RING = [['44', '15'], ['45', '15'], ['45', '16'], ['44', '16'], ['44', '15']]


class CoreTransport(httpx.AsyncBaseTransport):
    def __init__(self, app):
        self.inner = httpx.ASGITransport(app=app)
        self.fail_boundaries = False
        self.boundary_calls = []
        self.started = None
        self.release = None
        self.boundary_response = None

    async def handle_async_request(self, request):
        if '/boundaries/' in request.url.path:
            self.boundary_calls.append(str(request.url))
            if self.fail_boundaries:
                raise httpx.ConnectError('Injected Core outage', request=request)
            if self.started is not None:
                self.started.set()
                await self.release.wait()
            if self.boundary_response is not None:
                status, body = self.boundary_response
                return httpx.Response(status, json=body, request=request)
        return await self.inner.handle_async_request(request)


class TrackingCompletionV9Tests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix='livestock-tracking-v9-', dir='/tmp')
        self.addCleanup(self.tmp.cleanup)
        self.access = legacy.SyntheticAccess()
        self.instant = datetime(2026, 12, 7, 12, tzinfo=timezone.utc)
        self.core_app = create_core(Path(self.tmp.name) / 'core.sqlite3', self.access, clock=lambda: self.instant)
        self.core_transport = CoreTransport(self.core_app)
        self.herd = HerdClient('http://core.test', transport=self.core_transport)
        self.app = create_tracking(Path(self.tmp.name) / 'tracking.sqlite3', self.access, self.herd,
                                   clock=lambda: self.instant)
        self.core = httpx.AsyncClient(transport=httpx.ASGITransport(app=self.core_app), base_url='http://core.test')
        self.tracking = httpx.AsyncClient(transport=httpx.ASGITransport(app=self.app), base_url='http://tracking.test')
        self.addAsyncCleanup(self.core.aclose)
        self.addAsyncCleanup(self.tracking.aclose)

    async def request(self, path, body=None, *, core=False, status=None, key=None,
                      farm=legacy.FARM_A, token=legacy.OWNER):
        client = self.core if core else self.tracking
        headers = legacy.HerdEndpointTests.headers(token, key or str(uuid4()))
        url = '/v1/farms/' + farm + path
        response = await (client.get(url, headers=headers) if body is None else
                          client.post(url, headers=headers, json=body))
        self.assertEqual(response.status_code, status or (200 if body is None else 201), response.text)
        return response.json()

    async def animal(self, species='goat'):
        return await self.request('/animals', legacy.HerdEndpointTests.animal_body(None, species=species), core=True)

    async def device(self, species=('goat', 'sheep', 'cattle')):
        return await self.request('/devices', {'name': 'Local observation fixture', 'external_id': str(uuid4()),
            'provider': 'manual', 'qualified_species': list(species), 'source_reference': 'Synthetic local observation declaration'})

    async def boundary(self, at=T0):
        return await self.request('/boundaries', {'name': 'Administrative pasture', 'effective_at': at,
            'source': 'Synthetic dated survey', 'ring': RING}, core=True)

    async def revise(self, boundary, at, version):
        return await self.request('/boundaries/' + boundary['boundary_id'] + '/versions', {
            'expected_version': version, 'effective_at': at, 'source': 'Synthetic dated revision',
            'reason': 'Recorded survey correction', 'ring': RING}, core=True)

    def assignment(self, device, animal, at=T1, version=1, boundary=None):
        body = {'device_id': device['id'], 'animal_id': animal['id'], 'effective_from': at,
                'expected_version': version, 'reason': 'Dated administrative assignment'}
        if boundary is not None:
            body['boundary_id'] = boundary['boundary_id']
        return body

    def measurement(self, device, at, event=None, accuracy=None):
        return {'device_id': device['id'], 'provider_event_id': event or str(uuid4()), 'observed_at': at,
                'kind': 'position', 'latitude': '15.4000001', 'longitude': '44.1000001', 'accuracy_m': accuracy}

    def counts(self):
        with closing(self.app.state.database.connect()) as con:
            return {name: con.execute('SELECT COUNT(*) FROM ' + name).fetchone()[0]
                    for name in ('tracking_assignments', 'tracking_measurements', 'tracking_operations', 'domain_outbox')}

    async def test_core_boundary_at_uses_half_open_intervals_and_scope(self):
        first = await self.boundary(T1)
        second = await self.revise(first, T3, 1)
        route = '/boundaries/' + first['boundary_id'] + '/at?at='
        for at, expected in ((T1, first), ('2026-12-03T23:59:59.999999Z', first), (T3, second), (T5, second)):
            with self.subTest(at=at):
                self.assertEqual(await self.request(route + at, core=True), expected)
        before = await self.request(route + T0, core=True, status=404)
        self.assertEqual(before['error']['code'], 'boundary_not_effective')
        for farm, token in ((legacy.FARM_B, legacy.OWNER), (legacy.FARM_A, legacy.TENANT_B)):
            with self.subTest(farm=farm, token=token):
                result = await self.request(route + T3, core=True, farm=farm, token=token, status=404)
                self.assertEqual(result['error']['code'], 'resource_not_found')
        result = await self.request('/boundaries/' + second['id'] + '/at?at=' + T3, core=True, status=404)
        self.assertEqual(result['error']['code'], 'boundary_not_found')
        for at in ('invalid', '2026-12-03T00:00:00'):
            with self.subTest(invalid_time=at):
                await self.request(route + at, core=True, status=422)

    async def test_late_import_preserves_historical_animal_and_boundary_versions(self):
        first = await self.boundary()
        second = await self.revise(first, T2, 1)
        third = await self.revise(first, T4, 2)
        goat, cattle = await self.animal(), await self.animal('cattle')
        device = await self.device()
        assignment_a = await self.request('/device-assignments', self.assignment(device, goat, boundary=first))
        assignment_b = await self.request('/device-assignments', self.assignment(device, cattle, T3, 2, first))
        self.assertEqual(assignment_a['boundary_at_assignment'], first)
        self.assertEqual(assignment_b['boundary_at_assignment'], second)
        points = [self.measurement(device, at, key) for key, at in (
            ('latest', T5), ('old-before-revision', '2026-12-02T23:59:59.999999Z'),
            ('exact-revision', T2), ('exact-transfer', T3))]
        receipt = await self.request('/telemetry:batch', {'events': points})
        expected = [(cattle, assignment_b, third), (goat, assignment_a, first),
                    (goat, assignment_a, second), (cattle, assignment_b, second)]
        for row, (animal, assignment, boundary) in zip(receipt['items'], expected):
            with self.subTest(event=row['provider_event_id']):
                self.assertEqual(row['animal_id'], animal['id'])
                self.assertEqual(row['assignment_id'], assignment['id'])
                self.assertEqual(row['assignment_version'], assignment['version'])
                self.assertEqual(row['boundary_id'], first['boundary_id'])
                self.assertEqual(row['boundary_version'], boundary['version'])
                self.assertEqual(row['boundary_snapshot'], boundary)
                self.assertEqual(row['boundary_status'], 'administrative_reference')
                self.assertEqual(row['boundary_assessment'], 'not_evaluated')
                self.assertIsNone(row['accuracy_m'])
        rows = {row['animal_id']: row for row in (await self.request('/map'))['items']}
        self.assertEqual(rows[goat['id']]['boundary_version'], 2)
        self.assertEqual(rows[cattle['id']]['boundary_version'], 3)
        self.assertTrue(all(row['status'] == 'stale' and row['motion_state'] == 'unknown' for row in rows.values()))
        self.assertEqual((await self.request('/map'))['coverage']['currently_assigned'], 1)

    async def test_missing_administrative_boundary_stays_explicitly_unknown(self):
        animal, device = await self.animal('sheep'), await self.device()
        await self.request('/device-assignments', self.assignment(device, animal))
        result = await self.request('/telemetry:batch', {'events': [self.measurement(device, T2)]})
        row = result['items'][0]
        self.assertIn('boundary_status', row, 'Telemetry must expose missing administrative provenance explicitly')
        self.assertIsNone(row['boundary_id'])
        self.assertIsNone(row['boundary_version'])
        self.assertIsNone(row['boundary_snapshot'])
        self.assertIsNone(row['boundary_resolved_at'])
        self.assertEqual(row['boundary_status'], 'not_recorded')
        self.assertEqual(row['boundary_assessment'], 'not_evaluated')
        self.assertEqual(self.core_transport.boundary_calls, [])

    async def test_boundary_not_yet_effective_rejects_assignment_without_any_effect(self):
        boundary, animal, device = await self.boundary(T2), await self.animal(), await self.device()
        before = self.counts()
        result = await self.request('/device-assignments', self.assignment(device, animal, T1, boundary=boundary), status=404)
        self.assertEqual(result['error']['code'], 'BOUNDARY_NOT_EFFECTIVE')
        self.assertEqual(self.counts(), before)
        self.assertEqual((await self.request('/devices'))['items'][0]['version'], 1)

    async def test_assignment_cannot_reference_other_farm_or_tenant_boundary(self):
        boundary = await self.boundary()
        for farm, token in ((legacy.FARM_B, legacy.OWNER), (legacy.FARM_A, legacy.TENANT_B)):
            with self.subTest(farm=farm, token=token):
                animal = await self.request('/animals', legacy.HerdEndpointTests.animal_body(None), core=True, farm=farm, token=token)
                device = await self.request('/devices', {'name': 'Scoped fixture', 'external_id': str(uuid4()), 'provider': 'manual',
                    'qualified_species': ['cattle'], 'source_reference': 'Synthetic scope record'}, farm=farm, token=token)
                before = self.counts()
                result = await self.request('/device-assignments', self.assignment(device, animal, boundary=boundary),
                                            farm=farm, token=token, status=404)
                self.assertEqual(result['error']['code'], 'BOUNDARY_UNAVAILABLE')
                self.assertEqual(self.counts(), before)

    async def test_exact_replay_preserves_snapshot_after_revision_and_core_outage(self):
        boundary, animal, device = await self.boundary(), await self.animal(), await self.device()
        assignment_body = self.assignment(device, animal, boundary=boundary)
        assignment_key = str(uuid4())
        assignment = await self.request('/device-assignments', assignment_body, key=assignment_key)
        body = {'events': [self.measurement(device, T3, 'stored-once')]}
        key = str(uuid4())
        first = await self.request('/telemetry:batch', body, key=key)
        self.assertEqual(first['items'][0]['boundary_version'], 1)
        await self.revise(boundary, T2, 1)
        self.core_transport.fail_boundaries = True
        calls = len(self.core_transport.boundary_calls)
        before = self.counts()
        self.assertEqual(await self.request('/device-assignments', assignment_body, key=assignment_key, status=200), assignment)
        self.assertEqual(await self.request('/telemetry:batch', body, key=key, status=200), first)
        self.assertEqual(self.counts(), before)
        repeated_event = await self.request('/telemetry:batch', body)
        self.assertEqual(repeated_event['items'], first['items'])
        self.assertEqual(len(self.core_transport.boundary_calls), calls)
        self.assertEqual(self.counts()['tracking_measurements'], 1)
        self.assertEqual(self.counts()['domain_outbox'], before['domain_outbox'])
        changed = {'events': [{**body['events'][0], 'latitude': '15.5'}]}
        for reuse in (key, str(uuid4())):
            with self.subTest(operation_id=reuse):
                response = await self.request('/telemetry:batch', changed, key=reuse, status=409)
                self.assertIn(response['error']['code'], {'IDEMPOTENCY_CONFLICT', 'PROVIDER_EVENT_CONFLICT'})
        self.access.invalid.add(legacy.OWNER)
        await self.request('/telemetry:batch', body, key=key, status=401)

    async def test_core_outage_rolls_back_whole_batch_then_retry_records_once(self):
        animal = await self.animal()
        plain, bound = await self.device(), await self.device()
        boundary = await self.boundary()
        await self.request('/device-assignments', self.assignment(plain, animal))
        await self.request('/device-assignments', self.assignment(bound, animal, boundary=boundary))
        body = {'events': [self.measurement(plain, T3), self.measurement(bound, T3)]}
        key, before = str(uuid4()), self.counts()
        self.core_transport.fail_boundaries = True
        result = await self.request('/telemetry:batch', body, key=key, status=503)
        self.assertEqual(result['error']['code'], 'BOUNDARY_UNAVAILABLE')
        self.assertEqual(self.counts(), before)
        self.core_transport.fail_boundaries = False
        result = await self.request('/telemetry:batch', body, key=key)
        self.assertEqual(len(result['items']), 2)
        self.assertEqual(self.counts()['tracking_measurements'], before['tracking_measurements'] + 2)
        self.assertEqual(self.counts()['domain_outbox'], before['domain_outbox'] + 2)
        self.assertEqual(await self.request('/telemetry:batch', body, key=key, status=200), result)

    async def test_device_transfer_during_boundary_lookup_requires_retry(self):
        boundary = await self.boundary()
        goat, cattle, device = await self.animal(), await self.animal('cattle'), await self.device()
        await self.request('/device-assignments', self.assignment(device, goat, boundary=boundary))
        self.core_transport.started = asyncio.Event()
        self.core_transport.release = asyncio.Event()
        body = {'events': [self.measurement(device, T4)]}
        key = str(uuid4())
        pending = asyncio.create_task(self.request('/telemetry:batch', body, key=key, status=409))
        try:
            await asyncio.wait_for(self.core_transport.started.wait(), timeout=3)
            # The new assignment is unbound, so it does not need the paused lookup.
            moved = await self.request('/device-assignments', self.assignment(device, cattle, T3, 2))
        finally:
            self.core_transport.release.set()
        result = await pending
        self.assertEqual(result['error']['code'], 'TRACKING_CONTEXT_CHANGED')
        self.assertEqual(self.counts()['tracking_measurements'], 0)
        result = await self.request('/telemetry:batch', body, key=key)
        self.assertEqual(result['items'][0]['animal_id'], cattle['id'])
        self.assertEqual(result['items'][0]['assignment_id'], moved['id'])
        self.assertEqual(result['items'][0]['boundary_status'], 'not_recorded')

    async def test_malformed_boundary_protocol_cannot_create_administrative_provenance(self):
        boundary, animal, device = await self.boundary(), await self.animal(), await self.device()
        invalid = [
            ('foreign-farm', 200, {**boundary, 'farm_id': legacy.FARM_B}),
            ('foreign-boundary', 200, {**boundary, 'boundary_id': str(uuid4())}),
            ('boolean-version', 200, {**boundary, 'version': True}),
            ('missing-field', 200, {k: v for k, v in boundary.items() if k != 'ring'}),
            ('invalid-fact-identity', 200, {**boundary, 'id': 'not-a-fact-uuid'}),
            ('future-effective-time', 200, {**boundary, 'effective_at': T3}),
            ('oversized', 200, {**boundary, 'extra': 'x' * 131073}),
            ('malformed-error', 404, {'error': ['not-an-object']}),
        ]
        for label, status, body in invalid:
            with self.subTest(protocol=label):
                before = self.counts()
                self.core_transport.boundary_response = (status, body)
                result = await self.request('/device-assignments', self.assignment(device, animal, boundary=boundary), status=503)
                self.assertEqual(result['error']['code'], 'BOUNDARY_UNAVAILABLE')
                self.assertEqual(self.counts(), before)
        self.core_transport.boundary_response = None
        accepted = await self.request('/device-assignments', self.assignment(device, animal, boundary=boundary))
        self.assertEqual(accepted['boundary_at_assignment'], boundary)

    async def test_location_share_excludes_boundary_geometry_and_tracks_revocation(self):
        grantee = str(uuid4())
        self.access.sessions[legacy.OTHER_ACTOR] = (grantee, 'tenant-a', 'partner')
        async def member(method, path, *, token=None):
            if (method, path, token) != ('GET', '/v1/farms/farm-a/members/' + grantee, legacy.OWNER):
                raise DomainError(404, 'MEMBER_NOT_FOUND', 'No fixture member in this scope')
            return {'id': grantee, 'role': 'partner'}
        self.access.request = member
        boundary, animal, device = await self.boundary(), await self.animal(), await self.device()
        await self.request('/device-assignments', self.assignment(device, animal, boundary=boundary))
        await self.request('/telemetry:batch', {'events': [self.measurement(device, T3)]})
        grant = await self.request('/sharing/grants', {'grantee_id': grantee, 'resource_type': 'animal',
            'resource_id': animal['id'], 'valid_from': T0, 'valid_until': '2026-12-08T00:00:00Z',
            'can_execute': False, 'can_locate': True, 'source': 'Synthetic explicit location-only share'}, core=True)
        shared = await self.request('/shared/map', token=legacy.OTHER_ACTOR)
        self.assertEqual(len(shared['items']), 1)
        self.assertEqual(set(shared['items'][0]), {'animal_id', 'latitude', 'longitude', 'accuracy_m', 'observed_at',
            'age_seconds', 'status', 'stale_after_seconds', 'motion_state'})
        self.assertNotIn(boundary['boundary_id'], json.dumps(shared))
        self.assertNotIn('ring', json.dumps(shared))
        self.assertNotIn(device['id'], json.dumps(shared))
        await self.request('/sharing/grants/' + grant['id'] + '/revoke',
                           {'expected_version': 1, 'reason': 'Withdraw location grant'}, core=True)
        self.assertEqual((await self.request('/shared/map', token=legacy.OTHER_ACTOR))['items'], [])

    async def test_all_species_reject_undeclared_device_scope_without_enabling_control(self):
        animals = {species: await self.animal(species) for species in ('goat', 'sheep', 'cattle')}
        for declared in animals:
            device = await self.device((declared,))
            self.assertFalse(device['control_qualified'])
            self.assertEqual(device['qualification_status'], 'operator_declared_observation_only')
            for actual, animal in animals.items():
                if actual == declared:
                    continue
                with self.subTest(device_species=declared, rejected_species=actual):
                    before = self.counts()
                    body = self.assignment(device, animal)
                    key = str(uuid4())
                    for _ in range(2):
                        result = await self.request('/device-assignments', body, key=key, status=422)
                        self.assertEqual(result['error']['code'], 'SPECIES_MISMATCH')
                    self.assertEqual(self.counts(), before)
            body = self.assignment(device, animals[declared])
            key = str(uuid4())
            assigned = await self.request('/device-assignments', body, key=key)
            self.assertEqual(assigned['species'], declared)
            self.assertEqual(await self.request('/device-assignments', body, key=key, status=200), assigned)
            for action in ('apply_boundary', 'stop_control'):
                with self.subTest(species=declared, blocked_action=action):
                    before = self.counts()
                    command = {'device_id': device['id'], 'action': action, 'boundary_version': 1,
                               'expires_at': '2026-12-07T12:05:00Z', 'approval_reference': 'Synthetic human request'}
                    key = str(uuid4())
                    for _ in range(2):
                        result = await self.request('/commands', command, key=key, status=412)
                        self.assertEqual(result['error']['code'], 'CONTROL_NOT_QUALIFIED')
                    self.assertEqual(self.counts(), before)


if __name__ == '__main__':
    unittest.main()
