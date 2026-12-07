import unittest

from tools.export_contracts import build_contracts, check_contract


class OpenAPIContractTests(unittest.TestCase):
    def test_service_operations_are_unique_and_references_resolve(self):
        contracts = build_contracts()
        for name, spec in contracts.items():
            with self.subTest(service=name):
                self.assertGreater(check_contract(spec), 0)
        web = contracts["web"]["paths"]
        for path in ("/api/farms/{farm_id}/animals",
                     "/api/farms/{farm_id}/animals/{animal_id}/weights",
                     "/api/farms/{farm_id}/feed-lots",
                     "/api/farms/{farm_id}/feed-issues"):
            self.assertEqual(set(web[path]), {"get", "post"})
            self.assertNotEqual(web[path]["get"]["operationId"], web[path]["post"]["operationId"])


if __name__ == "__main__":
    unittest.main()
