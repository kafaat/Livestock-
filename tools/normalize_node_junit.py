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
import xml.etree.ElementTree as ET


def normalize_node_junit(source: Path, destination: Path):
    if source.resolve() == destination.resolve() or destination.exists():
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
    destination.parent.mkdir(parents=True, exist_ok=True)
    with destination.open("xb") as stream:
        ET.ElementTree(root).write(stream, encoding="utf-8", xml_declaration=True)
    return {"input_sha256": hashlib.sha256(raw).hexdigest(),
            "output_sha256": hashlib.sha256(destination.read_bytes()).hexdigest(),
            "testcases_preserved": len(cases), "testcase_content_unchanged": True,
            "added_testsuite_parent": changed, "test_execution": False}


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--input", type=Path, required=True)
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    destination = args.output or (Path(os.environ["PORTABLE_CI_LAB_JUNIT_XML"])
                                 if "PORTABLE_CI_LAB_JUNIT_XML" in os.environ else None)
    if destination is None:
        parser.error("Provide --output or the local lab JUnit destination.")
    result = normalize_node_junit(args.input, destination)
    result.update(source_report=str(args.input), output_report=str(destination),
                  evidence_status="REUSED_NODE_REPORT_NO_TEST_RERUN")
    destination.with_suffix(".adaptation.json").write_text(json.dumps(result, indent=2) + "\n")
    print(json.dumps(result))


if __name__ == "__main__":
    main()
