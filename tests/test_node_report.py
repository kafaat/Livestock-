"""Negative controls for a report transformation; these are not frontend tests."""
from pathlib import Path
import tempfile
import unittest
import xml.etree.ElementTree as ET

from tools.normalize_node_junit import normalize_node_junit


class NodeReportAdapterTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory(prefix="livestock-report-test-")
        self.addCleanup(self.temporary.cleanup)
        self.source = Path(self.temporary.name) / "native.xml"
        self.destination = Path(self.temporary.name) / "strict.xml"

    def test_failure_error_and_skip_are_preserved_with_their_exact_messages(self):
        self.source.write_text('<testsuites><testcase name="ok" time="0.01"/>'
                               '<testcase name="bad"><failure>assertion &lt;literal&gt;</failure></testcase>'
                               '<testcase name="broken"><error>fixture error</error></testcase>'
                               '<testcase name="missing"><skipped>not executed</skipped></testcase></testsuites>')
        before = self.source.read_bytes()
        result = normalize_node_junit(self.source, self.destination)
        self.assertEqual(self.source.read_bytes(), before)
        self.assertFalse(result["test_execution"])
        self.assertEqual(result["testcases_preserved"], 4)
        root = ET.parse(self.destination).getroot()
        self.assertEqual([case.tag for case in root], ["testsuite"])
        cases = list(root.iter("testcase"))
        self.assertEqual([child.tag for case in cases for child in case], ["failure", "error", "skipped"])
        self.assertEqual(cases[1][0].text, "assertion <literal>")

    def test_existing_destination_and_empty_report_are_refused(self):
        self.source.write_text('<testsuites/>')
        with self.assertRaises(ValueError):
            normalize_node_junit(self.source, self.destination)
        self.assertFalse(self.destination.exists())
        self.source.write_text('<testsuites><testcase name="ok"/></testsuites>')
        self.destination.write_text('existing evidence')
        with self.assertRaises(ValueError):
            normalize_node_junit(self.source, self.destination)
        self.assertEqual(self.destination.read_text(), 'existing evidence')

    def test_duplicate_identity_is_preserved_for_the_strict_checker_to_reject(self):
        self.source.write_text('<testsuites><testcase name="same"/><testcase name="same"/></testsuites>')
        normalize_node_junit(self.source, self.destination)
        self.assertEqual([c.attrib for c in ET.parse(self.destination).iter('testcase')],
                         [{"name": "same"}, {"name": "same"}])
