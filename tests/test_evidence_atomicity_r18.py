"""Evidence sets and snapshots are published all-or-nothing, even under SIGKILL.

Each crash case runs the real tool in a child process that kills itself with
SIGKILL at the Nth file creation or link inside the evidence or snapshot
directory, for every N until a run completes. After each kill the published
names must show either nothing or a complete, self-consistent set. These are
local filesystem witnesses; they do not prove power-loss durability of the
underlying disk or of a network filesystem.
"""
import hashlib
import json
import os
from pathlib import Path
import signal
import sqlite3
import subprocess
import sys
import tempfile
import textwrap
import threading
import unittest
from unittest.mock import patch

from tools import atomic_publish
from tools.backup_restore import backup_sqlite, restore_sqlite, validated_manifest

ROOT = Path(__file__).resolve().parents[1]

# Installed in the child before the tool runs. Counts only writes and links that
# land inside WATCH and kills the process, without cleanup, at the KILL_AT-th.
KILLER = textwrap.dedent("""
    import builtins, io, os, signal, sys
    sys.path.insert(0, os.environ["ROOT"])
    watch = os.path.realpath(os.environ["WATCH"]) + os.sep
    limit = int(os.environ["KILL_AT"])
    seen = [0]
    def inside(path):
        try:
            return os.path.realpath(os.fspath(path)).startswith(watch)
        except TypeError:
            return False
    def tick():
        seen[0] += 1
        if seen[0] == limit:
            os.kill(os.getpid(), signal.SIGKILL)
    real_open, real_os_open, real_link, real_rename = builtins.open, os.open, os.link, os.rename
    def guarded_open(file, mode="r", *args, **kwargs):
        if isinstance(file, (str, bytes, os.PathLike)) and any(c in mode for c in "wax+") and inside(file):
            tick()
        return real_open(file, mode, *args, **kwargs)
    def guarded_os_open(path, flags, *args, **kwargs):
        if flags & (os.O_WRONLY | os.O_RDWR) and inside(path):
            tick()
        return real_os_open(path, flags, *args, **kwargs)
    def guarded_link(src, dst, *args, **kwargs):
        if inside(dst):
            tick()
        return real_link(src, dst, *args, **kwargs)
    def guarded_rename(src, dst, *args, **kwargs):
        if inside(dst):
            tick()
        return real_rename(src, dst, *args, **kwargs)
    # pathlib calls io.open directly, so both names are replaced.
    builtins.open = io.open = guarded_open
    os.open, os.link, os.rename = guarded_os_open, guarded_link, guarded_rename
""")


def sha(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


class CrashHarness(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory(prefix="livestock-atomicity-")
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)

    def run_killed(self, body, watch, kill_at, **env):
        environment = dict(os.environ, ROOT=str(ROOT), WATCH=str(watch), KILL_AT=str(kill_at), **env)
        process = subprocess.run([sys.executable, "-B", "-c", KILLER + textwrap.dedent(body)], cwd=self.root,
                                 env=environment, capture_output=True, text=True, timeout=120)
        if process.returncode not in (0, -signal.SIGKILL):
            self.fail(f"Tool failed instead of completing or being killed: {process.returncode}\n{process.stderr}")
        return process.returncode == -signal.SIGKILL

    def every_kill_point(self, body, watch, check, *, limit=80, **env):
        """Kill at N=1,2,... until the tool completes; check the invariant each time."""
        for kill_at in range(1, limit):
            case = self.root / f"case-{kill_at}"
            case.mkdir()
            killed = self.run_killed(body, case / watch, kill_at, CASE=str(case), **env)
            with self.subTest(kill_at=kill_at, killed=killed):
                check(case, killed)
            if not killed:
                return kill_at
        self.fail("Tool never completed within the kill-point limit.")


SQLITE_STATE = """
    import sqlite3, os
    from pathlib import Path
    state = Path(os.environ["CASE"]) / "state"
    state.mkdir()
    for name in ("access", "herd", "economics"):
        with sqlite3.connect(state / (name + ".sqlite3")) as con:
            con.execute("CREATE TABLE facts(id INTEGER PRIMARY KEY, value TEXT)")
            con.executemany("INSERT INTO facts(value) VALUES (?)", [(name + str(i),) for i in range(50)])
    media = state / "attachments"
    media.mkdir()
    for i in range(3):
        (media / ("file-" + str(i))).write_bytes(os.urandom(2048))
"""


class SnapshotAtomicityTests(CrashHarness):
    def assert_complete_snapshot(self, path):
        entries = validated_manifest(path, "sqlite")
        self.assertEqual(set(entries) & {"access.sqlite3", "herd.sqlite3", "economics.sqlite3"},
                         {"access.sqlite3", "herd.sqlite3", "economics.sqlite3"})
        self.assertEqual(len([name for name in entries if name.startswith("attachments/")]), 3)

    def published(self, parent, name):
        names = sorted(item.name for item in parent.iterdir())
        partial = [item for item in names if item.startswith("." + name + atomic_publish.PARTIAL_MARK)]
        return (parent / name), partial

    def test_killed_backup_never_publishes_a_partial_snapshot(self):
        body = SQLITE_STATE + """
    out = Path(os.environ["CASE"]) / "out"
    out.mkdir()
    from tools.backup_restore import backup_sqlite
    backup_sqlite(state, out / "snapshot")
"""

        def check(case, killed):
            destination, partial = self.published(case / "out", "snapshot")
            if destination.exists() and any(destination.iterdir()):
                self.assert_complete_snapshot(destination)
            elif destination.exists():
                # An empty exclusive claim may survive a kill between mkdir and rename.
                self.assertTrue(killed)
            if not killed:
                self.assert_complete_snapshot(destination)
                self.assertEqual(partial, [])
        self.assertGreater(self.every_kill_point(body, "out", check), 3)

    def test_killed_restore_never_publishes_a_partial_state_directory(self):
        state = self.root / "seed"
        state.mkdir()
        for name in ("access", "herd"):
            with sqlite3.connect(state / (name + ".sqlite3")) as con:
                con.execute("CREATE TABLE facts(id INTEGER PRIMARY KEY, value TEXT)")
                con.executemany("INSERT INTO facts(value) VALUES (?)", [(str(i),) for i in range(100)])
        (state / "attachments").mkdir()
        (state / "attachments" / "media").write_bytes(os.urandom(4096))
        snapshot = self.root / "snapshot"
        backup_sqlite(state, snapshot)
        body = f"""
    import os
    from pathlib import Path
    from tools.backup_restore import restore_sqlite
    target = Path(os.environ["CASE"]) / "restored"
    target.mkdir()
    restore_sqlite({str(snapshot)!r}, target / "state")
"""

        def check(case, killed):
            destination, partial = self.published(case / "restored", "state")
            if destination.exists() and any(destination.iterdir()):
                for name in ("access.sqlite3", "herd.sqlite3", "attachments/media"):
                    self.assertEqual(sha(destination / name), sha(snapshot / name))
                self.assertFalse((destination / "manifest.json").exists())
            elif destination.exists():
                self.assertTrue(killed)
            if not killed:
                self.assertTrue((destination / "herd.sqlite3").exists())
                self.assertEqual(partial, [])
        self.assertGreater(self.every_kill_point(body, "restored", check), 3)

    def test_failed_restore_validation_publishes_nothing(self):
        state = self.root / "seed"
        state.mkdir()
        with sqlite3.connect(state / "herd.sqlite3") as con:
            con.execute("CREATE TABLE facts(id INTEGER PRIMARY KEY)")
        snapshot = self.root / "snapshot"
        backup_sqlite(state, snapshot)
        with patch("tools.backup_restore.validate_sqlite_snapshot", side_effect=ValueError("synthetic rejection")):
            with self.assertRaises(ValueError):
                restore_sqlite(snapshot, self.root / "restored")
        self.assertEqual(sorted(path.name for path in self.root.iterdir()), ["seed", "snapshot"])

    def test_incomplete_snapshot_without_manifest_is_rejected_as_incomplete(self):
        partial = self.root / "partial"
        partial.mkdir()
        with sqlite3.connect(partial / "herd.sqlite3") as con:
            con.execute("CREATE TABLE facts(id INTEGER PRIMARY KEY)")
        with self.assertRaisesRegex(ValueError, "incomplete"):
            restore_sqlite(partial, self.root / "restored")
        self.assertFalse((self.root / "restored").exists())

    def test_concurrent_backups_to_one_name_publish_exactly_one_complete_snapshot(self):
        states = []
        for index in range(2):
            state = self.root / f"state-{index}"
            state.mkdir()
            with sqlite3.connect(state / "herd.sqlite3") as con:
                con.execute("CREATE TABLE facts(id INTEGER PRIMARY KEY, value TEXT)")
                con.executemany("INSERT INTO facts(value) VALUES (?)", [(f"{index}-{i}",) for i in range(2000)])
            states.append(state)
        destination = self.root / "snapshot"
        barrier = threading.Barrier(2)
        outcomes = [None, None]

        def run(index):
            barrier.wait()
            try:
                outcomes[index] = backup_sqlite(states[index], destination)
            except (FileExistsError, ValueError) as error:
                outcomes[index] = error
        threads = [threading.Thread(target=run, args=(index,)) for index in range(2)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(60)
        winners = [outcome for outcome in outcomes if isinstance(outcome, dict)]
        self.assertEqual(len(winners), 1, outcomes)
        self.assertEqual(validated_manifest(destination, "sqlite"), winners[0])
        self.assertEqual([path.name for path in self.root.iterdir() if atomic_publish.PARTIAL_MARK in path.name], [])


class EvidenceAtomicityTests(CrashHarness):
    def assert_bundle(self, junit, companions, hashed_by):
        for name in companions:
            self.assertTrue((junit.parent / name).is_file(), name)
        recorded = json.loads((junit.parent / hashed_by).read_text())
        bundle = recorded.get("bundle_sha256") or {}
        self.assertTrue(bundle, "The published set must record the hashes of its own files.")
        for name, digest in bundle.items():
            self.assertEqual(sha(junit.parent / name), digest, name)
        # Nothing published beside the report may escape the recorded hashes.
        published = {path.name for path in junit.parent.iterdir() if path.is_file() and not path.name.startswith(".")}
        self.assertEqual(set(bundle), published - {hashed_by})

    def test_killed_unittest_adapter_never_exposes_junit_without_its_complete_set(self):
        body = """
    import os, sys, unittest
    from pathlib import Path
    from unittest.mock import patch
    from tools import run_unittest
    class Fixture(unittest.TestCase):
        def test_ok(self):
            self.assertTrue(True)
    suite = unittest.defaultTestLoader.loadTestsFromTestCase(Fixture)
    junit = Path(os.environ["CASE"]) / "evidence" / "python.xml"
    with patch.object(unittest.defaultTestLoader, "loadTestsFromNames", return_value=suite), \\
            patch.object(sys, "argv", ["run_unittest.py", "--module", "synthetic", "--junit", str(junit)]):
        run_unittest.main()
"""
        companions = ("python.events.jsonl", "python.catalog.txt", "python.summary.json")

        def check(case, killed):
            junit = case / "evidence" / "python.xml"
            if junit.exists():
                self.assert_bundle(junit, companions, "python.summary.json")
            self.assertEqual(junit.exists(), not killed)
        self.assertGreater(self.every_kill_point(body, "evidence", check), 4)

    def test_killed_node_adapter_never_exposes_junit_without_its_adaptation(self):
        native = self.root / "native.xml"
        native.write_text('<testsuites><testcase name="ok" time="0.01"/></testsuites>')
        body = f"""
    import os, sys
    from pathlib import Path
    sys.argv = ["normalize_node_junit.py", "--input", {str(native)!r},
                "--output", str(Path(os.environ["CASE"]) / "evidence" / "frontend.xml")]
    from tools.normalize_node_junit import main
    main()
"""

        def check(case, killed):
            junit = case / "evidence" / "frontend.xml"
            if junit.exists():
                adaptation = json.loads((case / "evidence" / "frontend.adaptation.json").read_text())
                self.assertEqual(adaptation["output_sha256"], sha(junit))
            self.assertEqual(junit.exists(), not killed)
        self.assertGreater(self.every_kill_point(body, "evidence", check), 1)

    def test_killed_native_witness_never_exposes_junit_without_its_complete_set(self):
        body = """
    import os
    from pathlib import Path
    from tools.native_acceptance import Witness
    output = Path(os.environ["CASE"]) / "evidence"
    output.mkdir(mode=0o700)
    witness = Witness(output / "native.junit.xml", 110)
    # A real command writes the progressive commands journal before finalization.
    witness.command(["true"], cap=5)
    # The other progressive files: the event stream and the process journal.
    witness.emit({"event": "probe"})
    witness.write_json(witness.path("processes.json"), [{"name": "probe"}])
    witness.finalize()
"""
        companions = ("native.junit.summary.json", "native.junit.catalog.txt", "native.junit.events.jsonl",
                      "native-assertion-groups.json", "native-source-sha256.json", "native-commands.json",
                      "native-events.jsonl", "native-processes.json",
                      "native-requests.jsonl", "native-summary.json", "native-CATALOG.md")

        def check(case, killed):
            junit = case / "evidence" / "native.junit.xml"
            if junit.exists():
                self.assert_bundle(junit, companions, "native.junit.summary.json")
            self.assertEqual(junit.exists(), not killed)
        self.assertGreater(self.every_kill_point(body, "evidence", check), 9)

    def test_stale_companion_blocks_a_new_unittest_run_before_execution(self):
        from contextlib import redirect_stderr
        import io
        from tools import run_unittest
        junit = self.root / "python.xml"
        stale = junit.with_suffix(".summary.json")
        stale.write_text("stale summary from another run")
        executed = []

        class Fixture(unittest.TestCase):
            def test_ok(self):
                executed.append(True)
        suite = unittest.defaultTestLoader.loadTestsFromTestCase(Fixture)
        with patch.object(unittest.defaultTestLoader, "loadTestsFromNames", return_value=suite), \
                patch.object(sys, "argv", ["run_unittest.py", "--module", "synthetic", "--junit", str(junit)]), \
                redirect_stderr(io.StringIO()):
            with self.assertRaises(SystemExit):
                run_unittest.main()
        self.assertEqual(executed, [])
        self.assertEqual(stale.read_text(), "stale summary from another run")
        self.assertFalse(junit.exists())

    def test_stale_companion_blocks_a_new_native_witness_before_execution(self):
        from contextlib import redirect_stderr
        import io
        from tools import native_acceptance
        for suffix in (".summary.json", ".catalog.txt", ".events.jsonl"):
            with self.subTest(suffix=suffix):
                directory = self.root / ("native" + suffix.replace(".", "-"))
                directory.mkdir()
                junit = directory / "native.junit.xml"
                stale = junit.with_suffix(suffix)
                stale.write_text("stale companion from another run")
                with patch.dict(os.environ, {"PORTABLE_CI_LAB_JUNIT_XML": str(junit)}), \
                        patch.object(native_acceptance.Witness, "run", side_effect=AssertionError("ran")), \
                        redirect_stderr(io.StringIO()):
                    with self.assertRaises(SystemExit):
                        native_acceptance.main([])
                self.assertEqual(stale.read_text(), "stale companion from another run")
                self.assertFalse(junit.exists())

    def test_concurrent_publishers_cannot_overwrite_each_other(self):
        target = self.root / "evidence"
        barrier = threading.Barrier(2)
        outcomes = [None, None]

        def publish(index):
            files = {target / "report.xml": f"report {index}", target / "report.summary.json": f"summary {index}",
                     target / "report.events.jsonl": f"events {index}"}
            barrier.wait()
            try:
                outcomes[index] = atomic_publish.publish_files(files, commit=target / "report.xml")
            except FileExistsError as error:
                outcomes[index] = error
        for _ in range(25):
            if target.exists():
                for path in target.iterdir():
                    path.unlink()
            threads = [threading.Thread(target=publish, args=(index,)) for index in range(2)]
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join(10)
            self.assertEqual(sum(isinstance(outcome, list) for outcome in outcomes), 1, outcomes)
            winner = next(index for index, outcome in enumerate(outcomes) if isinstance(outcome, list))
            self.assertEqual({path.name: path.read_text() for path in target.iterdir()},
                             {"report.xml": f"report {winner}", "report.summary.json": f"summary {winner}",
                              "report.events.jsonl": f"events {winner}"})


if __name__ == "__main__":
    unittest.main()
