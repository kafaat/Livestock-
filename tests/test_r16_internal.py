import unittest
from unittest.mock import patch
from tools.export_internal_trace import build_internal_trace
from tools.export_contracts import build_contracts

class AdditionalInternalTests(unittest.TestCase):
    def test_direct_connections(self):
        rows=build_internal_trace()
        keys={(r['consumer'],r['owner'],r['method'],r['target']) for r in rows if r['status']=='OWNER_CONTRACT_MATCH'}
        for consumer,owner,method,target in [
            ('web','access','POST','/v1/login'),
            ('tracking','herd','GET','/v1/farms/{farm_id}/boundaries/{boundary_id}/at'),
            ('operations','herd','GET','/v1/farms/{farm_id}/health/records/{record_id}'),
            ('herd','tracking','GET','/v1/farms/{farm_id}/alerts/{alert_id}'),
            ('tracking','economics','POST','/internal/v1/events'),
            ('adapter','access','POST','/v1/authorize')]:
            with self.subTest(consumer=consumer,target=target):
                self.assertIn((consumer,owner,method,target),keys)
    def test_missing_ingest_contract(self):
        specs=build_contracts()
        del specs['economics']['paths']['/internal/v1/events']
        with patch('tools.export_internal_trace.build_contracts',return_value=specs):
            rows=build_internal_trace()
        self.assertEqual(3,sum(r['target']=='/internal/v1/events' and r['status']=='UNRESOLVED' for r in rows))
