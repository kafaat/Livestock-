"""Exercise the real evidence adapter with in-memory unittest fixture failures."""
from contextlib import redirect_stderr, redirect_stdout
import errno
import hashlib
import io
import json
import os
from pathlib import Path
import sys
import tempfile
import traceback
import unittest
from unittest.mock import patch
import xml.etree.ElementTree as ET

from tools import run_unittest


class UnittestReportV8Tests(unittest.TestCase):
    def run_report(self, suite):
        evidence = os.environ.get('LIVESTOCK_UNITTEST_REPORT_EVIDENCE_DIR')
        if evidence:
            directory = Path(evidence) / self._testMethodName
            directory.mkdir(parents=True, exist_ok=False)
        else:
            temporary = tempfile.TemporaryDirectory(prefix='livestock-unittest-report-')
            self.addCleanup(temporary.cleanup)
            directory = Path(temporary.name)
        junit = directory / 'python.xml'
        self.report_directory = directory
        ids = [test.id() for test in run_unittest.flatten(suite)]
        stdout, stderr = io.StringIO(), io.StringIO()
        code = None
        error = None
        # Replace collection only: unittest runs the real suite and writes real artifacts.
        with patch.object(unittest.defaultTestLoader, 'loadTestsFromNames', return_value=suite), \
                patch.object(sys, 'argv', ['run_unittest.py', '--module', 'synthetic', '--junit', str(junit)]), \
                redirect_stdout(stdout), redirect_stderr(stderr):
            try:
                code = run_unittest.main()
            except Exception as exc:
                error = repr(exc)
                traceback.print_exc(file=stderr)
        (directory / 'stdout.log').write_text(stdout.getvalue())
        (directory / 'stderr.log').write_text(stderr.getvalue())
        (directory / 'invocation.json').write_text(json.dumps({
            'collected_ids': ids, 'exit_code': code, 'raised': error,
        }, indent=2) + '\n')
        self.assertIsNone(error, stderr.getvalue())
        self.assertTrue(junit.is_file(), 'Adapter must write JUnit even when execution is incomplete')
        summary = json.loads(junit.with_suffix('.summary.json').read_text())
        catalog = junit.with_suffix('.catalog.txt').read_text()
        self.assertEqual(catalog, '\n'.join(ids) + '\n')
        self.assertEqual(summary['catalog_sha256'], hashlib.sha256(catalog.encode()).hexdigest())
        events = [json.loads(line) for line in junit.with_suffix('.events.jsonl').read_text().splitlines()]
        return code, summary, ET.parse(junit).getroot(), events, ids, stderr.getvalue()

    def test_teardown_error_keeps_passed_method_and_original_fixture_traceback(self):
        class Fixture(unittest.TestCase):
            @classmethod
            def tearDownClass(cls):
                raise OSError(errno.ENOSPC, 'synthetic teardown disk exhaustion')

            def test_committed_work(self):
                self.assertEqual(2 + 3, 5)

        code, summary, xml, events, ids, stderr = self.run_report(
            unittest.defaultTestLoader.loadTestsFromTestCase(Fixture))
        self.assertEqual(code, 1)
        self.assertEqual(summary['test_counts'], {'passed': 1, 'failed': 0, 'errors': 0, 'skipped': 0, 'total': 1})
        self.assertTrue(summary['catalog_matches_execution'])
        self.assertEqual(summary['fixture_counts_separate'], {'passed': 0, 'failed': 0, 'errors': 1, 'skipped': 0, 'total': 1})
        self.assertIn('OSError: [Errno 28] synthetic teardown disk exhaustion', json.dumps(summary['fixture_results']))
        self.assertIn('synthetic teardown disk exhaustion', stderr)
        self.assertNotIn('KeyError', stderr)
        self.assertEqual([event['id'] for event in events if event['event'] == 'start'], ids)
        self.assertEqual(xml.tag, 'testsuites')
        canonical = xml.find("testsuite[@name='livestock-unittest']")
        self.assertEqual(len(canonical.findall('testcase')), 1)
        self.assertIsNone(canonical.find('testcase/error'))
        self.assertIn('synthetic teardown disk exhaustion', xml.find("testsuite[@name='livestock-unittest-fixtures']/testcase/error").text)

    def test_multiple_class_cleanup_errors_are_not_deduplicated_as_methods(self):
        def cleanup_failure(marker):
            raise RuntimeError(marker)

        class Fixture(unittest.TestCase):
            @classmethod
            def setUpClass(cls):
                cls.addClassCleanup(cleanup_failure, 'first cleanup failure')
                cls.addClassCleanup(cleanup_failure, 'second cleanup failure')

            def test_passes(self):
                self.assertTrue(True)

        code, summary, xml, events, ids, _ = self.run_report(
            unittest.defaultTestLoader.loadTestsFromTestCase(Fixture))
        self.assertEqual(code, 1)
        self.assertEqual(summary['test_counts']['total'], 1)
        self.assertEqual(summary['test_counts']['passed'], 1)
        self.assertEqual(summary['fixture_counts_separate']['errors'], 2)
        self.assertEqual(len(summary['fixture_results']), 2)
        self.assertEqual(len({row['id'] for row in summary['fixture_results']}), 1)
        self.assertIn('first cleanup failure', json.dumps(summary['fixture_results']))
        self.assertIn('second cleanup failure', json.dumps(summary['fixture_results']))
        fixtures = xml.findall("testsuite[@name='livestock-unittest-fixtures']/testcase")
        self.assertEqual(len(fixtures), 2)
        self.assertEqual(len({case.get('name') for case in fixtures}), 2)
        self.assertEqual(len([event for event in events if event['event'] == 'fixture']), 2)
        self.assertEqual([event['id'] for event in events if event['event'] == 'finish'], ids)

    def test_setup_error_preserves_unexecuted_catalog_and_continues_other_classes(self):
        ran = []

        class Blocked(unittest.TestCase):
            @classmethod
            def setUpClass(cls):
                raise RuntimeError('synthetic setup unavailable')

            def test_first(self):
                ran.append('blocked first')

            def test_second(self):
                ran.append('blocked second')

        class Following(unittest.TestCase):
            def test_runs(self):
                ran.append('following')

        suite = unittest.TestSuite([unittest.defaultTestLoader.loadTestsFromTestCase(Blocked),
                                    unittest.defaultTestLoader.loadTestsFromTestCase(Following)])
        code, summary, xml, events, ids, _ = self.run_report(suite)
        self.assertEqual(code, 1)
        self.assertEqual(ran, ['following'])
        self.assertFalse(summary['catalog_matches_execution'])
        self.assertEqual(summary['test_counts'], {'passed': 1, 'failed': 0, 'errors': 0, 'skipped': 0, 'total': 3, 'not_run': 2})
        self.assertEqual(summary['execution_counts'], {'collected': 3, 'started': 1, 'completed': 1})
        self.assertEqual(summary['execution_discrepancy']['not_started'], ids[:2])
        self.assertEqual(summary['fixture_counts_separate']['errors'], 1)
        self.assertIn('synthetic setup unavailable', json.dumps(summary['fixture_results']))
        self.assertEqual([event['id'] for event in events if event['event'] == 'start'], ids[2:])
        self.assertEqual([event['id'] for event in events if event['event'] == 'finish'], ids[2:])
        cases = xml.findall("testsuite[@name='livestock-unittest']/testcase")
        self.assertEqual(len(cases), 3)
        self.assertEqual([case.find('error').get('type') for case in cases[:2]], ['not_run', 'not_run'])
        self.assertFalse(xml.findall('.//skipped'))

    def test_early_stop_still_writes_missing_methods_without_false_success(self):
        ran = []

        class Fixture(unittest.TestCase):
            def test_first(self):
                ran.append('first')
                self._outcome.result.stop()

            def test_second(self):
                ran.append('second')

        code, summary, xml, events, ids, _ = self.run_report(
            unittest.defaultTestLoader.loadTestsFromTestCase(Fixture))
        self.assertEqual(code, 1)
        self.assertEqual(ran, ['first'])
        self.assertFalse(summary['catalog_matches_execution'])
        self.assertEqual(summary['test_counts'], {'passed': 1, 'failed': 0, 'errors': 0, 'skipped': 0, 'total': 2, 'not_run': 1})
        self.assertEqual(summary['execution_counts'], {'collected': 2, 'started': 1, 'completed': 1})
        self.assertEqual(summary['execution_discrepancy']['not_started'], ids[1:])
        self.assertEqual([event['id'] for event in events if event['event'] == 'start'], ids[:1])
        self.assertEqual(len(xml.findall('testcase')), 2)
        self.assertEqual(xml.get('errors'), '1')
        self.assertEqual(xml.findall('testcase')[1].find('error').get('type'), 'not_run')

    def test_unfinished_method_cannot_be_reported_as_completed_or_passed(self):
        class BrokenLifecycle(unittest.TestCase):
            def run(self, result):
                result.startTest(self)
                result.addSuccess(self)
                # Deliberately omit stopTest to exercise the adapter's completion check.

            def test_incomplete(self):
                pass

        code, summary, xml, events, ids, _ = self.run_report(
            unittest.defaultTestLoader.loadTestsFromTestCase(BrokenLifecycle))
        self.assertEqual(code, 1)
        self.assertFalse(summary['catalog_matches_execution'])
        self.assertEqual(summary['test_counts'], {'passed': 0, 'failed': 0, 'errors': 1, 'skipped': 0, 'total': 1})
        self.assertEqual(summary['execution_counts'], {'collected': 1, 'started': 1, 'completed': 0})
        self.assertEqual(summary['execution_discrepancy']['incomplete'], ids)
        self.assertEqual(len([event for event in events if event['event'] == 'start']), 1)
        self.assertFalse([event for event in events if event['event'] == 'finish'])
        self.assertIn('stopTest', xml.find('testcase/error').text)

    def test_clean_run_keeps_catalog_counts_and_successful_junit_shape(self):
        class Fixture(unittest.TestCase):
            def test_subcases(self):
                for actual in [3, 5]:
                    with self.subTest(actual=actual):
                        self.assertGreater(actual, 2)

        code, summary, xml, events, ids, _ = self.run_report(
            unittest.defaultTestLoader.loadTestsFromTestCase(Fixture))
        self.assertEqual(code, 0)
        bundle = summary.pop('bundle_sha256')
        self.assertEqual(set(bundle), {'python.xml', 'python.events.jsonl', 'python.catalog.txt'})
        for name, digest in bundle.items():
            self.assertEqual(hashlib.sha256((self.report_directory / name).read_bytes()).hexdigest(), digest, name)
        self.assertEqual(summary, {
            'runner': 'unittest',
            'test_counts': {'passed': 1, 'failed': 0, 'errors': 0, 'skipped': 0, 'total': 1},
            'subtest_counts_separate': {'total': 2, 'passed': 2, 'failed': 0, 'errors': 0},
            'catalog_sha256': hashlib.sha256(('\n'.join(ids) + '\n').encode()).hexdigest(),
            'catalog_matches_execution': True,
            'pytest_events_claimed': False,
            'production_accepted': False,
        })
        self.assertEqual(xml.tag, 'testsuite')
        self.assertEqual(xml.attrib, {'name': 'livestock-unittest', 'tests': '1', 'failures': '0', 'errors': '0', 'skipped': '0'})
        self.assertEqual(len(xml.findall('testcase')), 1)
        self.assertEqual([event['event'] for event in events], ['start', 'subtest', 'subtest', 'finish'])
