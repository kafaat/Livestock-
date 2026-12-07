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


if __name__=='__main__':unittest.main()
