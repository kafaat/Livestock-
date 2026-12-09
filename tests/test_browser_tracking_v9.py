"""P02/C08 Arabic UI witnesses through six native services and real Chromium."""
from contextlib import ExitStack
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import tempfile
import time
import unittest
from uuid import uuid4

from playwright.async_api import expect

from tests import test_browser_application_v6 as live
from tests import test_browser_core_acceptance_v6 as core_live
from tests.test_tracking_completion_v9 import RING


class BrowserTrackingV9Tests(unittest.IsolatedAsyncioTestCase):
    stop_stack = classmethod(live.BrowserApplicationTests.stop_stack.__func__)
    login = live.BrowserApplicationTests.login
    records = live.BrowserApplicationTests.records
    add_animal = live.BrowserApplicationTests.add_animal
    domain = core_live.BrowserCoreAcceptanceTests.domain
    query = core_live.BrowserCoreAcceptanceTests.query

    @classmethod
    def setUpClass(cls):
        from cli import administer, parser
        from runtime import DEFAULT_PORTS

        cls.temporary = tempfile.TemporaryDirectory(prefix='livestock-browser-tracking-v9-', dir='/tmp')
        cls.root = Path(cls.temporary.name)
        cls.state = cls.root / 'state'
        cls.state.mkdir()
        cls.password = 'Synthetic tracking browser fixture 29!'
        secret = cls.root / 'fixture-password'
        secret.write_text(cls.password)
        secret.chmod(0o600)
        cls.owner = administer(parser().parse_args(['bootstrap', '--db', str(cls.state / 'access.sqlite3'),
            '--username', 'browser-owner', '--password-file', str(secret),
            '--tenant-name', 'تجربة تتبع محلية', '--farm-name', 'مزرعة الأدلة المحلية']))
        with ExitStack() as held:
            cls.ports = {}
            for name in DEFAULT_PORTS:
                sock = held.enter_context(socket.socket())
                sock.bind(('127.0.0.1', 0))
                cls.ports[name] = sock.getsockname()[1]
        cls.logs = cls.root / 'logs'
        command = [sys.executable, '-B', '-m', 'cli', 'serve', '--state-dir', str(cls.state), '--log-dir', str(cls.logs),
                   '--ready-timeout', '40', '--duration', '600']
        for name, port in cls.ports.items():
            command.extend(['--' + name + '-port', str(port)])
        env = {key: os.environ[key] for key in ('PATH', 'LANG', 'LC_ALL') if key in os.environ}
        env['PYTHONDONTWRITEBYTECODE'] = '1'
        cls.process = subprocess.Popen(command, cwd=live.ROOT, env=env, stdout=subprocess.PIPE,
                                       stderr=subprocess.PIPE, text=True)
        cls.addClassCleanup(cls.stop_stack)
        deadline = time.monotonic() + 45
        record = {}
        while time.monotonic() < deadline and cls.process.poll() is None:
            paths = list(cls.logs.glob('*/process-state.json'))
            if paths:
                try:
                    record = json.loads(paths[0].read_text())
                except ValueError:
                    pass
            if record.get('event') == 'ready':
                break
            time.sleep(.1)
        if record.get('event') != 'ready':
            raise RuntimeError('Native tracking browser stack failed readiness: ' + str(record))
        cls.url = f'http://127.0.0.1:{cls.ports["web"]}'

    async def asyncSetUp(self):
        await live.BrowserApplicationTests.asyncSetUp(self)
        self.witness = {'test': self.id(), 'transport': 'six_native_http_services_and_chromium',
                        'physical_phone': False, 'real_farm': False, 'qualified_provider': False,
                        'physical_control': False, 'assertions_completed': False}
        self.addAsyncCleanup(self.capture)

    async def capture(self):
        target = os.environ.get('LIVESTOCK_RUNTIME_EVIDENCE_DIR')
        if target:
            path = Path(target)
            path.mkdir(parents=True, exist_ok=True)
            stem = 'browser_v9_' + self._testMethodName.removeprefix('test_')
            (path / (stem + '.json')).write_text(json.dumps(self.witness, ensure_ascii=False, indent=2) + '\n')
            panel = self.page.locator('#page-tracking .domain-result')
            label = 'إصدار الحدود وقت الرصد' if 'dated_boundary' in self._testMethodName else 'مؤهل للتحكم الفعلي'
            fact = panel.get_by_text(label, exact=True).first
            if await fact.count():
                await fact.evaluate("node=>node.scrollIntoView({block:'start'})")
            await self.page.screenshot(path=str(path / (stem + '.png')), full_page=False)

    async def fill_dialog(self, fields):
        dialog = self.page.locator('#domain-dialog')
        await dialog.wait_for(state='visible')
        for name, value in fields.items():
            control = dialog.locator('[name="' + name + '"]')
            if await control.evaluate('el=>el.tagName') == 'SELECT':
                await control.select_option(value)
            else:
                await control.fill(value)
        return dialog

    async def post(self, suffix, body, *, status=201, key=None):
        session = await (await self.context.request.get(self.url + '/api/session')).json()
        response = await self.context.request.post(self.url + '/api/farms/' + self.owner['farm_id'] + suffix,
            data=body, headers={'Origin': self.url, 'X-CSRF-Token': session['csrf_token'],
                                'Idempotency-Key': key or str(uuid4())})
        self.assertEqual(response.status, status, await response.text())
        return await response.json()

    async def polygon(self, fields, boundary=None):
        await expect(self.page.locator('[data-refresh]').first).to_be_enabled()
        await self.page.locator('[data-page="grazing"]').click()
        action = 'core-boundary-revision' if boundary else 'core-boundary'
        await self.page.locator('[data-action="' + action + '"]').click()
        dialog = await self.fill_dialog(fields)
        group = dialog.get_by_role('group', name='رؤوس حدود المرعى')
        for index, (longitude, latitude) in enumerate(RING):
            if index:
                await group.get_by_role('button', name='إضافة سطر', exact=True).click()
            row = group.locator('.repeat-row').nth(index)
            await row.locator('[name="longitude"]').fill(longitude)
            await row.locator('[name="latitude"]').fill(latitude)
        suffix = '/boundaries/' + boundary + '/versions' if boundary else '/boundaries'
        async with self.page.expect_response(lambda r: r.url.endswith(suffix) and r.request.method == 'POST') as pending:
            await dialog.locator('button[type=submit]').click()
        response = await pending.value
        self.assertEqual(response.status, 201, await response.text())
        await dialog.wait_for(state='hidden')
        await expect(self.page.locator('[data-refresh]').first).to_be_enabled()
        return await response.json()

    async def device(self, external, species):
        await self.domain('tracking', 'tracking-device', {'name': external, 'external_id': external,
            'provider': 'manual', 'qualified_species': species, 'source_reference': 'إقرار رصد اصطناعي محلي'})
        return next(row for row in (await self.records('/devices'))['items'] if row['external_id'] == external)

    async def test_dated_boundary_transfer_and_delayed_position_remain_visible(self):
        goat = await self.add_animal('v9-historical-goat', 'goat')
        cattle = await self.add_animal('v9-current-cattle', 'cattle')
        sheep = await self.add_animal('v9-unlocated-sheep', 'sheep')
        first = await self.polygon({'name': 'مرعى مؤرخ لا يثبت التحكم', 'effective_at': '2026-12-01T00:00',
                                    'source': 'سجل حدود اصطناعي محلي'})
        second = await self.polygon({'$record_id': first['boundary_id'], 'expected_version': '1',
            'effective_at': '2026-12-03T00:00', 'source': 'المراجعة الثانية', 'reason': 'تحديث مسجل'}, first['boundary_id'])
        third = await self.polygon({'$record_id': first['boundary_id'], 'expected_version': '2',
            'effective_at': '2026-12-05T00:00', 'source': 'المراجعة الثالثة', 'reason': 'تحديث لاحق'}, first['boundary_id'])
        device = await self.device('v9-transferred-observation-device', ['goat', 'sheep', 'cattle'])
        for animal, at, version in ((goat, '2026-12-02T00:00', '1'), (cattle, '2026-12-04T00:00', '2')):
            await self.domain('tracking', 'tracking-assignment', {'device_id': device['id'], 'animal_id': animal['id'],
                'effective_from': at, 'expected_version': version, 'reason': 'تخصيص إداري مؤرخ', 'boundary_id': first['boundary_id']})
        unknown = await self.device('v9-unlocated-observation-device', ['sheep'])
        await self.domain('tracking', 'tracking-assignment', {'device_id': unknown['id'], 'animal_id': sheep['id'],
            'effective_from': '2026-12-02T00:00', 'expected_version': '1', 'reason': 'رصد غير وارد بعد'})
        imports = []
        for event, at, animal, version in (
                ('native-latest', '2026-12-06T00:00', cattle, 3),
                ('native-before-revision', '2026-12-02T23:59', goat, 1),
                ('native-exact-revision', '2026-12-03T00:00', goat, 2),
                ('native-exact-transfer', '2026-12-04T00:00', cattle, 2)):
            fields = {'provider_event_id': event, 'device_id': device['id'], 'observed_at': at,
                      'kind': 'position', 'latitude': '15.4000001', 'longitude': '44.1000001'}
            if event == 'native-latest':
                fields['accuracy_m'] = '0'
            async with self.page.expect_response(lambda r: '/telemetry:batch' in r.url and r.request.method == 'POST') as pending:
                await self.domain('tracking', 'tracking-import', fields)
            response = await pending.value
            self.assertEqual(response.status, 201, await response.text())
            receipt = await response.json()
            row = receipt['items'][0]
            self.assertEqual(row['animal_id'], animal['id'])
            self.assertEqual(row['boundary_version'], version)
            self.assertEqual(row['boundary_snapshot']['version'], version)
            self.assertEqual(row['boundary_status'], 'administrative_reference')
            self.assertEqual(row['boundary_assessment'], 'not_evaluated')
            imports.append({'receipt': receipt, 'body': response.request.post_data_json,
                            'operation_id': response.request.headers['idempotency-key']})
        # A subsequently recorded revision can change a fresh as-of query, but
        # must never rewrite the provenance already captured in telemetry.
        await self.polygon({'$record_id': first['boundary_id'], 'expected_version': '3',
            'effective_at': '2026-12-05T12:00', 'source': 'مراجعة بعد إدخال القياس', 'reason': 'مصدر إضافي مؤرخ'}, first['boundary_id'])
        original = imports[0]
        self.assertEqual(await self.post('/telemetry:batch', original['body'], key=original['operation_id'], status=200), original['receipt'])
        repeated = await self.post('/telemetry:batch', original['body'])
        self.assertEqual(repeated['items'], original['receipt']['items'])
        historical = await self.query('grazing', 'core-boundary-at', {'$record_id': first['boundary_id'],
            'at': '2026-12-03T00:00'}, '/at')
        self.assertEqual(historical, second)
        await self.page.set_viewport_size({'width': 390, 'height': 844})
        mapped = await self.query('tracking', 'tracking-map', {}, '/map')
        rows = {row['animal_id']: row for row in mapped['items']}
        self.assertEqual(rows[goat['id']]['boundary_snapshot'], second)
        self.assertEqual(rows[cattle['id']]['boundary_snapshot'], third)
        self.assertEqual(rows[cattle['id']]['accuracy_m'], '0')
        self.assertIsNone(rows[goat['id']]['accuracy_m'])
        self.assertEqual(rows[sheep['id']]['status'], 'unknown')
        self.assertIsNone(rows[sheep['id']]['latitude'])
        for animal in (goat, cattle):
            self.assertEqual(rows[animal['id']]['status'], 'stale')
            self.assertEqual(rows[animal['id']]['motion_state'], 'unknown')
        self.assertFalse(mapped['coverage']['complete'])
        self.assertEqual(mapped['coverage']['currently_assigned'], 2)
        self.assertEqual(mapped['coverage']['located_animals'], 1)
        panel = self.page.locator('#page-tracking .domain-result')
        await expect(panel).to_contain_text('إصدار الحدود وقت الرصد')
        await expect(panel).to_contain_text('مرجع إداري؛ لا يثبت تطبيق الحدود')
        await expect(panel).to_contain_text('لم يقيّم الموقع بالنسبة للحدود')
        self.assertTrue(await self.page.evaluate('document.documentElement.scrollWidth<=window.innerWidth+1'))
        self.assertEqual(len([row for row in (await self.records('/telemetry'))['items'] if row['device_id'] == device['id']]), 4)
        self.assertEqual(self.errors, [])
        self.witness.update(assertions_completed=True, imports=imports, historical_boundary=historical,
                            map=mapped, unchanged_replay=True, narrow_viewport={'width': 390, 'height': 844})

    async def test_three_species_device_scope_rejection_retains_form_and_blocks_control(self):
        animals = {species: await self.add_animal('v9-scope-' + species, species) for species in ('goat', 'sheep', 'cattle')}
        results = []
        for species, declared in (('goat', 'sheep'), ('sheep', 'cattle'), ('cattle', 'goat')):
            with self.subTest(animal_species=species, device_species=declared):
                if species == 'sheep':
                    await self.page.set_viewport_size({'width': 390, 'height': 844})
                device = await self.device('v9-scope-device-' + species, [declared])
                self.assertFalse(device['control_qualified'])
                self.assertEqual(device['qualification_status'], 'operator_declared_observation_only')
                await self.page.locator('[data-action="tracking-assignment"]').click()
                dialog = await self.fill_dialog({'device_id': device['id'], 'animal_id': animals[species]['id'],
                    'effective_from': '2026-12-02T00:00', 'expected_version': '1', 'reason': 'محاولة نوع غير مصرح برصده'})
                async with self.page.expect_response(lambda r: r.url.endswith('/device-assignments') and r.request.method == 'POST') as pending:
                    await dialog.locator('button[type=submit]').click()
                response = await pending.value
                rejected = await response.json()
                self.assertEqual(response.status, 422)
                self.assertEqual(rejected['error']['code'], 'SPECIES_MISMATCH')
                await expect(dialog).to_be_visible()
                await expect(dialog.locator('[role=alert]')).not_to_be_empty()
                await expect(dialog.locator('[name="device_id"]')).to_have_value(device['id'])
                await expect(dialog.locator('button[type=submit]')).to_be_enabled()
                retry = await self.post('/device-assignments', response.request.post_data_json,
                                        key=response.request.headers['idempotency-key'], status=422)
                self.assertEqual(retry['error']['code'], 'SPECIES_MISMATCH')
                self.assertEqual((await self.records('/device-assignments?device_id=' + device['id']))['items'], [])
                await dialog.get_by_role('button', name='إغلاق', exact=True).click()
                await self.domain('tracking', 'tracking-assignment', {'device_id': device['id'],
                    'animal_id': animals[declared]['id'], 'effective_from': '2026-12-02T00:00',
                    'expected_version': '1', 'reason': 'رصد النوع المسجل فقط'})
                effects = len((await self.records('/tracking/outbox'))['items'])
                command = {'device_id': device['id'], 'action': 'apply_boundary', 'boundary_version': 1,
                    'expires_at': (datetime.now(timezone.utc) + timedelta(minutes=5)).isoformat(),
                    'approval_reference': 'طلب اصطناعي؛ لا يوجد مورد مؤهل'}
                key = str(uuid4())
                for _ in range(2):
                    denied = await self.post('/commands', command, key=key, status=412)
                    self.assertEqual(denied['error']['code'], 'CONTROL_NOT_QUALIFIED')
                self.assertEqual(len((await self.records('/tracking/outbox'))['items']), effects)
                results.append({'animal_species': species, 'device_declared_species': declared,
                    'device_id': device['id'], 'rejected_status': 422, 'rejected_code': rejected['error']['code'],
                    'matching_assignment_accepted': True, 'control_status': 412, 'control_code': denied['error']['code']})
        devices = await self.query('tracking', 'tracking-devices', {}, '/devices')
        await expect(self.page.locator('#page-tracking .domain-result')).to_contain_text('مؤهل للتحكم الفعلي')
        self.assertTrue(all(not row['control_qualified'] for row in devices['items']))
        self.assertTrue(await self.page.evaluate('document.documentElement.scrollWidth<=window.innerWidth+1'))
        self.assertEqual(self.errors, [])
        self.witness.update(assertions_completed=True, rejections=results)


if __name__ == '__main__':
    unittest.main()
