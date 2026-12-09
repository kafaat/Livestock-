import tempfile
import unittest
from pathlib import Path
from tests.test_offline_completion_v8 import publish_service_logs

class OfflineEvidenceLayoutTests(unittest.TestCase):
    def test_logs_are_flat_and_byte_identical(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            logs = root / 'logs' / 'run01'
            logs.mkdir(parents=True)
            (logs / 'access.log').write_bytes(b'log\x00')
            out = root / 'evidence'; out.mkdir()
            publish_service_logs(root / 'logs', out)
            self.assertEqual({p.name: p.read_bytes() for p in out.iterdir()},
                             {'offline-service-run01-access.log': b'log\x00'})

    def test_existing_evidence_is_not_overwritten(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp); logs = root / 'logs' / 'run01'; logs.mkdir(parents=True)
            (logs / 'access.log').write_bytes(b'new')
            out = root / 'evidence'; out.mkdir()
            target = out / 'offline-service-run01-access.log'; target.write_bytes(b'old')
            with self.assertRaises(FileExistsError):
                publish_service_logs(root / 'logs', out)
            self.assertEqual(target.read_bytes(), b'old')

    def test_collision_rejected_before_publication(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp); logs = root / 'logs'; out = root / 'out'; out.mkdir()
            for run, name in [('a', 'b-c.log'), ('a-b', 'c.log')]:
                (logs / run).mkdir(parents=True)
                (logs / run / name).write_bytes(b'log')
            with self.assertRaises(ValueError):
                publish_service_logs(logs, out)
            self.assertEqual(list(out.iterdir()), [])

    def test_invalid_later_entry_does_not_publish_earlier_logs(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp); logs = root / 'logs'; out = root / 'out'; out.mkdir()
            (logs / 'a').mkdir(parents=True)
            (logs / 'a' / 'access.log').write_bytes(b'log')
            (logs / 'z').symlink_to(logs / 'a', target_is_directory=True)
            with self.assertRaises(ValueError):
                publish_service_logs(logs, out)
            self.assertEqual(list(out.iterdir()), [])

    def test_write_failure_rolls_back_only_new_evidence(self):
        from unittest.mock import patch
        import errno
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp); logs = root / 'logs' / 'run'; logs.mkdir(parents=True)
            out = root / 'out'; out.mkdir()
            (out / 'prior.log').write_bytes(b'prior')
            for name in ('a.log', 'b.log'):
                (logs / name).write_bytes(b'original')
            def copy(incoming, outgoing):
                outgoing.write(incoming.read())
                if incoming.name.endswith('b.log'):
                    raise OSError(errno.ENOSPC, 'simulated disk full')
            with patch('tests.test_offline_completion_v8.shutil.copyfileobj', side_effect=copy):
                with self.assertRaises(OSError):
                    publish_service_logs(logs.parent, out)
            self.assertEqual({p.name: p.read_bytes() for p in out.iterdir()}, {'prior.log': b'prior'})
            self.assertEqual((logs / 'b.log').read_bytes(), b'original')

    def test_rollback_failure_does_not_stop_cleanup_or_hide_original(self):
        from unittest.mock import patch
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp); logs = root / 'logs' / 'run'; logs.mkdir(parents=True)
            out = root / 'out'; out.mkdir()
            for name in ('a.log', 'b.log'):
                (logs / name).write_bytes(b'original')
            original_unlink = Path.unlink
            def unlink(path, *args, **kwargs):
                if path.name.endswith('b.log'):
                    raise PermissionError('cleanup denied')
                return original_unlink(path, *args, **kwargs)
            def copy(incoming, outgoing):
                outgoing.write(incoming.read())
                if incoming.name.endswith('b.log'):
                    raise OSError('write failed')
            with patch.object(Path, 'unlink', unlink), patch('tests.test_offline_completion_v8.shutil.copyfileobj', side_effect=copy):
                with self.assertRaisesRegex(OSError, 'write failed') as caught:
                    publish_service_logs(logs.parent, out)
            self.assertFalse((out / 'offline-service-run-a.log').exists())
            self.assertIn('cleanup denied', '\n'.join(caught.exception.__notes__))

    def test_stack_cleanup_runs_even_when_evidence_publication_fails(self):
        from types import SimpleNamespace
        from unittest.mock import Mock, patch
        from tests.test_offline_completion_v8 import OfflineCompletionV8Tests
        stack = SimpleNamespace(process=Mock(), temporary=Mock(), logs=Path('logs'), evidence_root=Path('out'))
        stack.process.poll.return_value = 0
        with patch('tests.test_offline_completion_v8.publish_service_logs', side_effect=OSError('publish failed')):
            with self.assertRaisesRegex(OSError, 'publish failed'):
                OfflineCompletionV8Tests.stop_stack.__func__(stack)
        stack.temporary.cleanup.assert_called_once()

    def test_stack_timeout_kills_process_and_preserves_failure(self):
        import subprocess
        from types import SimpleNamespace
        from unittest.mock import Mock, patch
        from tests.test_offline_completion_v8 import OfflineCompletionV8Tests
        stack = SimpleNamespace(process=Mock(), temporary=Mock(), logs=Path('logs'), evidence_root=Path('out'))
        stack.process.poll.return_value = None
        stack.process.communicate.side_effect = [subprocess.TimeoutExpired('stack', 20), (b'', b'')]
        with patch('tests.test_offline_completion_v8.publish_service_logs') as publish:
            with self.assertRaises(subprocess.TimeoutExpired):
                OfflineCompletionV8Tests.stop_stack.__func__(stack)
        stack.process.kill.assert_called_once()
        stack.temporary.cleanup.assert_called_once()
        publish.assert_not_called()

    def test_incomplete_bytes_are_never_visible_under_final_name(self):
        from unittest.mock import patch
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp); logs = root / 'logs' / 'run'; logs.mkdir(parents=True)
            out = root / 'out'; out.mkdir()
            (logs / 'a.log').write_bytes(b'complete')
            target = out / 'offline-service-run-a.log'
            def copy(incoming, outgoing):
                outgoing.write(b'part'); outgoing.flush()
                self.assertFalse(target.exists())
                outgoing.write(b'ial')
            with patch('tests.test_offline_completion_v8.shutil.copyfileobj', side_effect=copy):
                publish_service_logs(logs.parent, out)
            self.assertEqual(target.read_bytes(), b'partial')

    def test_killed_publisher_blocks_reuse_of_same_evidence_root(self):
        import subprocess
        import sys
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp); logs = root / 'logs' / 'run'; logs.mkdir(parents=True)
            out = root / 'out'; out.mkdir()
            (logs / 'a.log').write_bytes(b'original')
            code = '''import os, sys
from pathlib import Path
from unittest.mock import patch
from tests.test_offline_completion_v8 import publish_service_logs
with patch('tests.test_offline_completion_v8.shutil.copyfileobj', side_effect=lambda *a: os._exit(73)):
    publish_service_logs(Path(sys.argv[1]), Path(sys.argv[2]))
'''
            result = subprocess.run([sys.executable, '-B', '-c', code, str(logs.parent), str(out)], timeout=30)
            self.assertEqual(result.returncode, 73)
            with self.assertRaises(FileExistsError):
                publish_service_logs(logs.parent, out)
            self.assertEqual(list(out.iterdir()), [])
            fresh = root / 'fresh'; fresh.mkdir()
            publish_service_logs(logs.parent, fresh)
            self.assertEqual((fresh / 'offline-service-run-a.log').read_bytes(), b'original')

    def test_failed_rollback_keeps_guard_when_published_file_survives(self):
        from unittest.mock import patch
        import os
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp); logs = root / 'logs' / 'run'; logs.mkdir(parents=True)
            out = root / 'out'; out.mkdir()
            for name in ('a.log', 'b.log'):
                (logs / name).write_bytes(b'original')
            link = os.link
            unlink = Path.unlink
            def fail_link(source, target):
                if target.name.endswith('b.log'):
                    raise OSError('publication failed')
                link(source, target)
            def fail_unlink(path, *args, **kwargs):
                if path.parent == out:
                    raise PermissionError('rollback denied')
                return unlink(path, *args, **kwargs)
            with patch('tests.test_offline_completion_v8.os.link', side_effect=fail_link), patch.object(Path, 'unlink', fail_unlink):
                with self.assertRaisesRegex(OSError, 'publication failed'):
                    publish_service_logs(logs.parent, out)
            self.assertTrue((root / '.out.offline-evidence-pending').is_dir())
            self.assertEqual((out / 'offline-service-run-a.log').read_bytes(), b'original')

    def test_concurrent_process_cannot_publish_disjoint_logs(self):
        import subprocess
        import sys
        import time
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp); out = root / 'out'; out.mkdir()
            for name in ('first', 'second'):
                (root / name / 'run').mkdir(parents=True)
                (root / name / 'run' / (name + '.log')).write_bytes(name.encode())
            code = '''import sys, time
from pathlib import Path
from unittest.mock import patch
from tests.test_offline_completion_v8 import publish_service_logs
root = Path(sys.argv[1])
def copy(src, dst):
    (root / 'ready').touch()
    deadline = time.monotonic() + 15
    while not (root / 'release').exists():
        if time.monotonic() > deadline: raise TimeoutError('release')
        time.sleep(.02)
    dst.write(src.read())
with patch('tests.test_offline_completion_v8.shutil.copyfileobj', side_effect=copy):
    publish_service_logs(root / 'first', root / 'out')
'''
            child = subprocess.Popen([sys.executable, '-B', '-c', code, str(root)])
            try:
                deadline = time.monotonic() + 15
                while not (root / 'ready').exists():
                    if child.poll() is not None or time.monotonic() > deadline:
                        self.fail('publisher did not become ready')
                    time.sleep(.02)
                with self.assertRaises(FileExistsError):
                    publish_service_logs(root / 'second', out)
                self.assertEqual(list(out.iterdir()), [])
                (root / 'release').touch()
                self.assertEqual(child.wait(timeout=15), 0)
                self.assertEqual({p.name: p.read_bytes() for p in out.iterdir()}, {'offline-service-run-first.log': b'first'})
            finally:
                if child.poll() is None:
                    child.kill(); child.wait()
