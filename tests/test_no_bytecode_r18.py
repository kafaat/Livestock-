"""A test run must not write into the source tree.

The lab compares a source inventory before and after the run (it includes
__pycache__), so a child interpreter started without -B made a passing run
SOURCE_CHANGED. Every interpreter a test or tool starts keeps -B, and the CLI
supervisor forwards it to the services it starts.
"""
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
LAUNCH = re.compile(r"sys\.executable\b")


class NoBytecodeTests(unittest.TestCase):
    def test_every_interpreter_launch_in_tests_and_tools_keeps_dash_b(self):
        offenders = []
        for path in sorted([*ROOT.glob("tests/*.py"), *ROOT.glob("tools/*.py"), ROOT / "cli.py", ROOT / "runtime.py"]):
            for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
                if LAUNCH.search(line) and not re.search(r"""["']-B["']|python_command|LAUNCH|no -B:""", line):
                    offenders.append(f"{path.relative_to(ROOT)}:{number}: {line.strip()}")
        self.assertEqual(offenders, [])

    def test_cli_forwards_dash_b_only_when_it_has_it(self):
        probe = "import cli; print(cli.python_command()[1:])"
        with tempfile.TemporaryDirectory() as prefix:
            clean = {key: value for key, value in os.environ.items() if key != "PYTHONDONTWRITEBYTECODE"}
            with_flag = subprocess.run([sys.executable, "-B", "-c", probe], cwd=ROOT, env=clean,
                                       capture_output=True, text=True, timeout=30, check=True)
            # Without -B, bytecode goes to a temporary prefix, never into the source.
            without = subprocess.run([sys.executable, "-c", probe], cwd=ROOT,  # no -B: cache prefix below
                                     env=dict(clean, PYTHONPYCACHEPREFIX=prefix),
                                     capture_output=True, text=True, timeout=30, check=True)
        self.assertEqual(with_flag.stdout.strip(), "['-B']")
        self.assertEqual(without.stdout.strip(), "[]")


if __name__ == "__main__":
    unittest.main()
