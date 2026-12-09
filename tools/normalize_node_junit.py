"""Wrap Node's top-level testcase elements for the local lab's strict JUnit subset.

No test executes here. Preserve the native report separately. The adapter changes
only a missing testsuite parent, and checks every testcase's content is unchanged.
It never changes an outcome, name, duration, counter or failure message.
"""
import argparse
import hashlib
import json
import os
from pathlib import Path
import sys
import xml.etree.ElementTree as ET

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from tools.atomic_publish import publish_files


def adaptation_path(destination: Path):
    return destination.with_suffix(".adaptation.json")


def normalize_node_junit(source: Path, destination: Path, extra=None):
    """Publish the strict report and its adaptation record as one set.

    The adaptation record is linked first and the report last, so a visible
    report always has its adaptation record with the report's own hash.
    """
    if (source.resolve() == destination.resolve() or os.path.lexists(destination)
            or os.path.lexists(adaptation_path(destination))):
        raise ValueError("Keep the native report immutable and use a new destination.")
    raw = source.read_bytes()
    if len(raw) > 8_000_000 or b"<!DOCTYPE" in raw.upper() or b"<!ENTITY" in raw.upper():
        raise ValueError("Unsupported or oversized report.")
    root = ET.fromstring(raw)
    if root.tag not in {"testsuite", "testsuites"}:
        raise ValueError("Unsupported JUnit root.")
    cases = list(root.iter("testcase"))
    if not cases:
        raise ValueError("An empty report cannot establish passed tests.")
    original = [ET.tostring(case) for case in cases]
    direct = [child for child in root if child.tag == "testcase"]
    changed = root.tag == "testsuites" and bool(direct)
    if changed:
        if len(direct) != len(root):
            raise ValueError("Mixed top-level nesting requires explicit review.")
        wrapper = ET.Element("testsuite", name="node-built-in-runner")
        for case in direct:
            root.remove(case)
            wrapper.append(case)
        root.append(wrapper)
    if [ET.tostring(case) for case in root.iter("testcase")] != original:
        raise ValueError("Testcase content changed during structural adaptation.")
    report = ET.tostring(root, encoding="utf-8", xml_declaration=True)
    result = {"input_sha256": hashlib.sha256(raw).hexdigest(),
              "output_sha256": hashlib.sha256(report).hexdigest(),
              "testcases_preserved": len(cases), "testcase_content_unchanged": True,
              "added_testsuite_parent": changed, "test_execution": False, **(extra or {})}
    try:
        publish_files({destination: report, adaptation_path(destination): json.dumps(result, indent=2) + "\n"},
                      commit=destination)
    except FileExistsError:
        raise ValueError("Keep the native report immutable and use a new destination.") from None
    return result


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--input", type=Path, required=True)
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    destination = args.output or (Path(os.environ["PORTABLE_CI_LAB_JUNIT_XML"])
                                 if "PORTABLE_CI_LAB_JUNIT_XML" in os.environ else None)
    if destination is None:
        parser.error("Provide --output or the local lab JUnit destination.")
    result = normalize_node_junit(args.input, destination, extra={
        "source_report": str(args.input), "output_report": str(destination),
        "evidence_status": "REUSED_NODE_REPORT_NO_TEST_RERUN"})
    print(json.dumps(result))


if __name__ == "__main__":
    main()
