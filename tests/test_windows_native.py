"""Native Win32 smoke tests; local Mac runs skip these explicitly."""
import ctypes
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

import update_check


@unittest.skipUnless(sys.platform == 'win32', 'requires actual Windows APIs')
class NativeWindowsTests(unittest.TestCase):
    def test_real_message_box_opens_and_accepts_no(self):
        # Close only our synthetic window. This also bounds a CI dialog wait.
        script = r'''
import ctypes, threading, time
import update_check
from ctypes import wintypes
user32 = ctypes.windll.user32
user32.FindWindowW.argtypes = [wintypes.LPCWSTR, wintypes.LPCWSTR]
user32.FindWindowW.restype = wintypes.HWND
user32.PostMessageW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
title = 'Synthetic Windows updater validation'
found = threading.Event()
def close_dialog():
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline:
        handle = user32.FindWindowW(None, title)
        if handle:
            found.set()
            user32.PostMessageW(handle, 0x0111, 7, 0)
            return
        time.sleep(0.05)
threading.Thread(target=close_dialog, daemon=True).start()
r = update_check.Result('behind', 'a'*40, 'b'*40, 0, 1, False, 'main', '', '')
assert update_check.show_popup(r, title), 'MessageBoxW returned failure'
assert found.is_set(), 'Native dialog window was not found'
print('Native Win32 message box opened and dismissed successfully')
'''
        result = subprocess.run([sys.executable, '-c', script], capture_output=True,
                                text=True, timeout=20)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_detached_background_checker_process(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root/'.git').mkdir()
            (root/'update_check.py').write_text(
                'from pathlib import Path\nPath(__file__).with_name("started.txt").write_text("ok")\n')
            with patch.dict(os.environ, {'CI':'', 'JOBSEEKER_NO_UPDATE_CHECK':''}):
                self.assertTrue(update_check.launch_on_startup(root))
            deadline = time.monotonic() + 10
            while time.monotonic() < deadline and not (root/'started.txt').exists():
                time.sleep(0.05)
            self.assertEqual((root/'started.txt').read_text(), 'ok')


class WindowsBranchTests(unittest.TestCase):
    def test_dialog_error_is_not_recorded_as_shown(self):
        from unittest.mock import Mock
        user32 = Mock()
        user32.MessageBoxW.return_value = 0
        result = update_check.Result('behind', 'a'*40, 'b'*40, 0, 1, False, 'main', '', '')
        with patch.object(sys, 'platform', 'win32'), \
             patch.object(ctypes, 'windll', Mock(user32=user32), create=True):
            self.assertFalse(update_check.show_popup(result))

    def test_demo_does_not_contact_git_or_network(self):
        with patch.object(update_check, 'check') as check, \
             patch.object(update_check, 'show_popup', return_value=True) as popup:
            self.assertEqual(update_check.main(['--demo']), 0)
        check.assert_not_called()
        self.assertIn('演示', popup.call_args[0][1])
