"""Known controls for the unittest evidence adapter, separate from app behavior."""
import io
import unittest

from tools.run_unittest import RecordedResult


class EvidenceAdapterTests(unittest.TestCase):
    def run_fixture(self,case):
        suite=unittest.defaultTestLoader.loadTestsFromTestCase(case)
        return unittest.TextTestRunner(stream=io.StringIO(),resultclass=RecordedResult).run(suite)

    def test_known_success_is_one_method(self):
        class Fixture(unittest.TestCase):
            def test_ok(self):self.assertTrue(True)
        result=self.run_fixture(Fixture)
        self.assertTrue(result.wasSuccessful())
        self.assertEqual(len(result.records),1)
        self.assertEqual(next(iter(result.records.values()))['status'],'passed')

    def test_failed_subtest_marks_parent_failed_without_inflating_methods(self):
        class Fixture(unittest.TestCase):
            def test_subcases(self):
                for actual in [1,2]:
                    with self.subTest(actual=actual):self.assertEqual(actual,1)
        result=self.run_fixture(Fixture)
        self.assertFalse(result.wasSuccessful())
        self.assertEqual(len(result.records),1)
        self.assertEqual(next(iter(result.records.values()))['status'],'failed')
        self.assertEqual(result.subtest_counts,{'total':2,'passed':1,'failed':1,'errors':0})

    def test_fixture_error_is_not_passed_or_skipped(self):
        class Fixture(unittest.TestCase):
            def setUp(self):raise RuntimeError('synthetic broken fixture')
            def test_never_runs(self):self.fail('must not run')
        result=self.run_fixture(Fixture)
        self.assertFalse(result.wasSuccessful())
        self.assertEqual(len(result.records),1)
        self.assertEqual(next(iter(result.records.values()))['status'],'error')
