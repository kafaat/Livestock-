import unittest
from unittest.mock import patch
from tools.export_internal_trace import build_internal_trace

class InternalClientTests(unittest.TestCase):
    def test_economics_owner_calls_are_included(self):
        rows=build_internal_trace()
        direct=[r for r in rows if r.get('consumer')=='economics' and r['method']=='GET']
        self.assertEqual(len(direct),10)
        self.assertTrue(all(r['status']=='OWNER_CONTRACT_MATCH' for r in direct))

    def test_missing_owner_query_is_unresolved(self):
        from tools.export_contracts import build_contracts
        specs=build_contracts()
        op=specs['herd']['paths']['/v1/farms/{farm_id}/animals/{resource_id}/growth']['get']
        op['parameters']=[p for p in op['parameters'] if p['name']!='first_weight_id']
        with patch('tools.export_internal_trace.build_contracts',return_value=specs):
            rows=build_internal_trace()
        self.assertTrue(any(r.get('consumer')=='economics' and r['target'].endswith('/growth') and r['status']=='UNRESOLVED' for r in rows))
