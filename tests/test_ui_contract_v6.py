"""The rendered catalog cannot hide a page or omit an admitted read filter."""
import json
import unittest
from pathlib import Path
from tools.export_ui_trace import build_trace
from services.web.contracts import ROUTES

ROOT=Path(__file__).resolve().parents[1]


class UIBoundaryTests(unittest.TestCase):
    def test_all_declared_ui_routes_and_query_filters_match_live_gateway(self):
        trace=build_trace()
        self.assertTrue(any(row['ui_id']=='tracking-reviews' for row in trace))
        self.assertTrue(any(row['paging']=='after' for row in trace))
        self.assertTrue(any(row['paging']=='offset' for row in trace))
        source=(ROOT/'services/web/static/read-queries.mjs').read_text()
        actual=json.loads(source.split('export const readQueries = ',1)[1].rstrip().removesuffix(';'))
        expected=[{'path':'/'+route.suffix,'query':list(route.query)} for route in ROUTES if route.read and not route.binary]
        self.assertEqual(actual,expected)

    def test_write_trace_checks_required_wire_fields(self):
        from unittest.mock import patch
        from tools.export_ui_trace import catalog
        values=catalog()
        action=next(a for a in values['actions'] if a['id']=='core-group')
        action['wire_required_fields'].remove('name')
        with patch('tools.export_ui_trace.catalog',return_value=values):
            with self.assertRaisesRegex(ValueError,'Missing required write fields: core-group'):
                build_trace()

    def test_animal_and_alert_detail_are_available_in_catalog(self):
        rows = build_trace()
        by_id = {r['ui_id']: r for r in rows}
        self.assertEqual(by_id.get('core-animal-detail', {}).get('public_route'), '/v1/livestock/animals/{$animal_id}')
        self.assertEqual(by_id.get('tracking-alert-detail', {}).get('public_route'), '/v1/livestock/alerts/{$alert_id}')

    def test_reverse_inventory_accounts_for_every_gateway_method(self):
        from tools.export_ui_trace import build_reverse_trace, signature
        rows=build_reverse_trace()
        expected={(signature(r.suffix),m) for r in ROUTES for m,b in [('GET',r.read),('POST',r.command)] if b}
        self.assertEqual({(signature(r['route']),r['method']) for r in rows},expected)
        self.assertEqual(len(rows),len(expected))
        indexed={(r['method'],r['route']):r for r in rows}
        self.assertEqual(indexed['GET','/animals']['status'],'DIRECT_UI_SOURCE')
        for method in ('GET','POST'):
            row=indexed[method,'/grazing-plans']
            self.assertEqual(row['status'],'COMPATIBILITY_ALIAS')
            self.assertIn('/grazing/plans',row['evidence'])
        self.assertEqual(indexed['POST','/commands']['status'],'NO_UI_CONSUMER_PROVEN')
        self.assertEqual(indexed['GET','/attachments/{attachment_id}']['status'],'DIRECT_UI_SOURCE')


if __name__=='__main__':unittest.main()
