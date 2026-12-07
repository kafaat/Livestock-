"""Inventory valuation through real Arabic forms, HTTP owners and Chromium.

All amounts are synthetic. This witnesses the local A04 presentation and
signed economic projection, not acceptance by an external accounting owner.
"""
import json
import os
from pathlib import Path
import unittest

from playwright.async_api import expect
from tests import test_browser_application_v6 as live
from tests import test_browser_core_acceptance_v6 as core_live
from tests import test_browser_completion_v7 as completion_live


class BrowserValuationV9Tests(unittest.IsolatedAsyncioTestCase):
    setUpClass = classmethod(live.BrowserApplicationTests.setUpClass.__func__)
    stop_stack = classmethod(live.BrowserApplicationTests.stop_stack.__func__)
    login = live.BrowserApplicationTests.login
    records = live.BrowserApplicationTests.records
    add_animal = live.BrowserApplicationTests.add_animal
    domain = core_live.BrowserCoreAcceptanceTests.domain
    query = core_live.BrowserCoreAcceptanceTests.query
    command = completion_live.BrowserCompletionTests.command

    async def asyncSetUp(self):
        await live.BrowserApplicationTests.asyncSetUp(self)
        self.witness = {'transport': 'six_native_http_services_and_chromium',
                        'test': self.id(), 'assertions_completed': False,
                        'external_ledger_acceptance': False, 'states': []}
        self.addAsyncCleanup(self.capture)

    async def capture(self):
        directory = os.environ.get('LIVESTOCK_RUNTIME_EVIDENCE_DIR')
        if directory:
            target = Path(directory)
            target.mkdir(parents=True, exist_ok=True)
            stem = 'valuation_v9_' + self._testMethodName.removeprefix('test_')
            (target / (stem + '.json')).write_text(
                json.dumps(self.witness, ensure_ascii=False, indent=2) + '\n')
            await self.page.screenshot(path=str(target / (stem + '.png')))

    async def receive(self, name, currency, cost):
        await self.page.locator('[data-page="feeds"]').click()
        await self.page.locator('#open-lot').click()
        for field, value in [('name', name), ('quantity', '٣٠٠٠'), ('cost', cost),
                             ('received', '2026-12-01T08:00')]:
            await self.page.locator('#lot-' + field).fill(value)
        await self.page.locator('#lot-unit').select_option('g')
        self.witness['currency_options'] = await self.page.locator('#lot-currency').evaluate(
            'el => [...el.options].map(option => ({value:option.value, text:option.text}))')
        await self.page.locator('#lot-currency').select_option(value=currency)
        await self.page.locator('#lot-form button[type=submit]').click()
        await self.page.locator('#lot-dialog').wait_for(state='hidden')
        await expect(self.page.locator('[data-refresh]').first).to_be_enabled()
        return next(row for row in (await self.records('/feed-lots'))['items'] if row['name'] == name)

    async def valuation(self, lot, quantity, remaining, expense):
        await self.page.locator('[data-page="feeds"]').click()
        row = self.page.locator('#lot-list tbody tr').filter(has_text=lot['name'])
        await expect(row).to_have_count(1)
        # Test displayed readback, not merely the JSON returned by the same API.
        shown = [text.replace('٫', '.').replace('٬', '') for text in await row.locator('td .number').all_text_contents()]
        self.assertIn(quantity, shown)
        self.assertEqual(shown[-1], remaining)
        await expect(row).to_contain_text('الكمية الأصلية')
        self.assertIn('3000', shown)
        await self.page.locator('[data-page="costs"]').click()
        card = self.page.locator('.currency-card').filter(has=self.page.get_by_role('heading', name='SAR', exact=True))
        amounts = [text.replace('٫', '.').replace('٬', '') for text in await card.locator('dd .number').all_text_contents()]
        self.assertEqual(amounts, ['1.00', expense])
        await expect(self.page.locator('#page-costs')).to_contain_text('ولا يُجمعان معًا')
        source = next(row for row in (await self.records('/feed-lots'))['items'] if row['id'] == lot['id'])
        self.assertEqual((source['remaining_quantity_kg'], source['remaining_cost']), (quantity, remaining))
        self.witness['states'].append({'quantity_kg': quantity, 'remaining_cost_SAR': remaining,
                                       'acquisition_cost_SAR': '1.00', 'feed_expense_SAR': expense,
                                       'source_version': source['version']})

    async def test_cattle_sheep_goat_filter_options_display_the_matching_saved_animals(self):
        fixtures = {species: await self.add_animal('v9-filter-' + species, species)
                    for species in ('cattle', 'sheep', 'goat')}
        options = await self.page.locator('#species-filter option').evaluate_all(
            'options => options.map(option => option.value)')
        self.witness['species_filter_options'] = options
        self.assertEqual(set(options), {'all', 'cattle', 'sheep', 'goat'})
        for species in fixtures:
            await self.page.locator('#species-filter').select_option(species)
            for other in fixtures:
                button = self.page.get_by_role('button', name='عرض ملف الحيوان v9-filter-' + other, exact=True)
                if species == other:
                    await expect(button).to_be_visible()
                else:
                    await expect(button).to_have_count(0)
        await self.page.locator('#species-filter').select_option('all')
        for species in fixtures:
            await expect(self.page.get_by_role('button', name='عرض ملف الحيوان v9-filter-' + species, exact=True)).to_be_visible()
        self.assertEqual(self.errors, [])
        self.witness.update(assertions_completed=True, species_checked=list(fixtures))

    async def test_purchase_issue_return_void_and_projection_preserve_value_without_double_count(self):
        animal = await self.add_animal('v9-valuation-sheep', 'sheep')
        lot = await self.receive('دفعة التقييم المرجعية', 'SAR', '١٫٠٠')
        self.assertEqual((lot['original_quantity'], lot['original_unit']), ('3000', 'g'))
        await self.valuation(lot, '3', '1.00', '0.00')

        await self.page.locator('[data-page="feeds"]').click()
        await self.page.locator('#open-issue').click()
        await self.page.locator('#issue-lot').select_option(lot['id'])
        await self.page.locator('#issue-animal').select_option(animal['id'])
        await self.page.locator('#issue-quantity').fill('2000')
        await self.page.locator('#issue-unit').select_option('g')
        await self.page.locator('#issue-occurred').fill('2026-12-01T09:00')
        await self.page.locator('#issue-form button[type=submit]').click()
        await self.page.locator('#issue-dialog').wait_for(state='hidden')
        await expect(self.page.locator('[data-refresh]').first).to_be_enabled()
        issue = next(row for row in (await self.records('/feed-issues'))['items'] if row['lot_id'] == lot['id'])
        self.assertEqual((issue['quantity_kg'], issue['cost']), ('2', '0.67'))
        await self.valuation(lot, '1', '0.33', '0.67')

        await self.domain('nutrition', 'supply-movement', {'$lot_id': lot['id'], 'kind': 'return',
            'quantity': '1000', 'unit': 'g', 'expected_version': '2', 'issue_id': issue['id'],
            'occurred_at': '2026-12-01T10:00', 'reason': 'مرتجع موثق من الصرف الأصلي'})
        await self.valuation(lot, '2', '0.67', '0.33')
        await self.page.set_viewport_size({'width': 390, 'height': 844})
        await self.page.locator('[data-page="feeds"]').click()
        await self.page.locator('#issue-list tbody tr').filter(has_text='v9-valuation-sheep').get_by_role('button').click()
        # A partial return must not be presented as a promise to restore all of
        # the original issue again; the owner restores only its remaining value.
        await expect(self.page.locator('#void-dialog')).to_contain_text('بعد طرح المرتجعات السابقة')
        await expect(self.page.locator('#void-summary')).to_contain_text('الصرف الأصلي')
        await self.page.locator('#void-reason').fill('إبطال المتبقي دون مضاعفة المرتجع')
        await self.page.locator('#void-form button[type=submit]').click()
        await self.page.locator('#void-dialog').wait_for(state='hidden')
        await expect(self.page.locator('[data-refresh]').first).to_be_enabled()
        await self.valuation(lot, '3', '1.00', '0.00')
        await self.receive('دفعة بعملة مستقلة', 'USD', '3.00')
        await self.page.locator('[data-page="costs"]').click()
        await expect(self.page.locator('.currency-card')).to_have_count(2)

        events = (await self.records('/supply/outbox'))['items']
        for item in events:
            for _ in range(2):
                await self.command('/supply/outbox/dispatch', {'event_id': item['envelope']['event_id']})
        report = await self.query('finance', 'finance-summary', {}, '/reports/summary')
        totals = {row['currency']: row for row in report['by_currency']}
        self.assertEqual((totals['SAR']['acquisition_cost'], totals['SAR']['feed_expense']), ('1.00', '0.00'))
        self.assertEqual((totals['USD']['acquisition_cost'], totals['USD']['feed_expense']), ('3.00', '0.00'))
        self.assertEqual(report['coverage']['supply-service']['confirmed_count'], len(events))
        self.assertEqual(report['coverage']['supply-service']['missing_sequences'], 0)
        self.assertEqual(report['ledger_owner'], 'local_operational')
        self.assertIsNone(report['operating_margin']['value'])
        panel = self.page.locator('#page-finance .domain-result')
        for label in ('تكلفة الشراء', 'مصروف العلف', 'SAR', 'USD'):
            await expect(panel).to_contain_text(label)
        self.assertTrue(await self.page.evaluate('document.documentElement.scrollWidth <= window.innerWidth + 1'))
        self.assertEqual(self.errors, [])
        self.witness.update(assertions_completed=True, lot_id=lot['id'], issue_id=issue['id'],
                            dispatched_source_events=len(events), deliveries_per_event=2,
                            final_economic_report=report)
