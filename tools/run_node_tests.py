"""Run Node's real frontend tests once and send its own JUnit to the local lab."""
import os
from pathlib import Path
import subprocess
import sys

from normalize_node_junit import normalize_node_junit

ROOT = Path(__file__).resolve().parents[1]


def main():
    destination = os.environ.get("PORTABLE_CI_LAB_JUNIT_XML")
    if not destination:
        raise SystemExit("Run via the local lab with junit_report=true.")
    report = Path(destination)
    if os.path.lexists(report) or os.path.lexists(report.with_suffix(".adaptation.json")):
        raise SystemExit("Evidence already exists; choose a fresh run directory.")
    report.parent.mkdir(parents=True, exist_ok=True)
    tests = sorted(ROOT.glob("tests/frontend/*.test.mjs"))
    if not tests:
        raise SystemExit("No frontend tests collected.")
    modules = sorted(ROOT.glob("services/web/static/*.mjs"))
    for module in modules:
        checked = subprocess.run(["node", "--check", str(module)], cwd=ROOT, timeout=10, check=False)
        if checked.returncode:
            return checked.returncode
    print(f"Syntax checked {len(modules)} production ESM modules; no DOM/browser claim.", flush=True)
    native_report = report.with_suffix(".node-raw.xml")
    if native_report.exists():
        raise SystemExit("Native report already exists; choose a fresh run directory.")
    command = ["node", "--test", "--test-reporter=spec", "--test-reporter=junit",
               "--test-reporter-destination=stdout", f"--test-reporter-destination={native_report}",
               *[str(path) for path in tests]]
    result = subprocess.run(command, cwd=ROOT, timeout=90, check=False)
    if native_report.exists():
        # Publishes the strict report and its adaptation record as one set.
        normalize_node_junit(native_report, report)
    return result.returncode


if __name__ == "__main__":
    sys.exit(main())
