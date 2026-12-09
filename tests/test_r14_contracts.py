import unittest
from unittest.mock import patch
from tools.export_ui_trace import catalog, build_trace

class R14Tests(unittest.TestCase):
    def test_missing_nested_component_field(self):
        values=catalog()
        action=next(a for a in values['actions'] if a['id']=='supply-ration')
        action['wire_sample']['components'][0].pop('name')
        with patch('tools.export_ui_trace.catalog',return_value=values):
            with self.assertRaisesRegex(ValueError,'components'):
                build_trace()

    def test_gateway_owner_routes(self):
        from tools.export_internal_trace import build_internal_trace
        rows=build_internal_trace()
        self.assertTrue(rows)
        self.assertTrue(all(r['status']=='OWNER_CONTRACT_MATCH' for r in rows))

    def test_directory_sync_order(self):
        from tests.test_offline_completion_v8 import publish_service_logs
        from pathlib import Path
        import tempfile
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp); logs=root/'logs'/'run'; logs.mkdir(parents=True)
            (logs/'a.log').write_text('data'); out=root/'out'; out.mkdir()
            with patch('tests.test_offline_completion_v8.sync_directory') as sync:
                publish_service_logs(logs.parent,out)
            paths=[c.args[0] for c in sync.call_args_list]
            self.assertEqual(paths[0],root)
            self.assertIn(out,paths)
            self.assertEqual(paths[-1],root)
