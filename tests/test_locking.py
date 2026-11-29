"""Tests for the single-instance scan lock.

The lock exists because macOS suspends a running scan while the machine sleeps;
a suspended run can still be alive when the next day's job fires, and two
processes writing ``state.json`` at once would lose updates.
"""

from __future__ import annotations

import os
import subprocess
import sys
import tempfile
import textwrap
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from jobseeker.locking import AlreadyRunning, ScanLock  # noqa: E402

PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PYTHON = sys.executable


class TestScanLock(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = os.path.join(self.tmp.name, "nested", ".scan.lock")

    def tearDown(self):
        self.tmp.cleanup()

    def test_acquire_creates_parent_dir_and_records_pid(self):
        lock = ScanLock(self.path).acquire()
        try:
            self.assertTrue(os.path.exists(self.path))
            with open(self.path, encoding="utf-8") as fh:
                if sys.platform == "win32":
                    fh.seek(1)  # byte zero is mandatory-locked on Windows
                self.assertIn(f"pid={os.getpid()}", fh.read())
        finally:
            lock.release()

    def test_second_acquire_is_rejected_with_holder_info(self):
        first = ScanLock(self.path).acquire()
        try:
            with self.assertRaises(AlreadyRunning) as ctx:
                ScanLock(self.path).acquire()
            self.assertIn(f"pid={os.getpid()}", str(ctx.exception))
        finally:
            first.release()

    def test_release_allows_reacquire(self):
        ScanLock(self.path).acquire().release()
        second = ScanLock(self.path).acquire()
        self.assertTrue(second.held)
        second.release()

    def test_context_manager_releases(self):
        with ScanLock(self.path):
            pass
        with ScanLock(self.path):
            pass  # would raise if the first had not released

    def test_double_release_is_safe(self):
        lock = ScanLock(self.path).acquire()
        lock.release()
        lock.release()
        self.assertFalse(lock.held)

    def test_lock_is_released_when_holder_process_dies(self):
        """A crashed or killed run must not wedge future scans."""
        script = textwrap.dedent(
            f"""
            import sys, time
            sys.path.insert(0, {PROJECT_ROOT!r})
            from jobseeker.locking import ScanLock
            ScanLock({self.path!r}).acquire()
            print("locked", flush=True)
            time.sleep(30)
            """
        )
        proc = subprocess.Popen(
            [PYTHON, "-c", script], stdout=subprocess.PIPE, text=True,
            cwd=self.tmp.name,
        )
        try:
            self.assertEqual(proc.stdout.readline().strip(), "locked")
            # While the child is alive the lock must be held.
            with self.assertRaises(AlreadyRunning):
                ScanLock(self.path).acquire()
        finally:
            proc.kill()
            proc.wait(timeout=10)
            if proc.stdout:
                proc.stdout.close()

        # After the kill the kernel drops the flock, so we can take it again.
        lock = ScanLock(self.path).acquire()
        self.assertTrue(lock.held)
        lock.release()


if __name__ == "__main__":
    unittest.main(verbosity=2)
