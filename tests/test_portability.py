"""Static checks that the tool can start on Windows.

The whole tool is dead on arrival if any module does a bare ``import fcntl`` at
module scope — ``fcntl`` does not exist on Windows, so the import (and therefore
``run.py``) fails before anything gets a chance to run. This was exactly the case
before the Windows release, so it is now pinned by a test.

Only module-level imports are inspected: a platform branch such as
``if sys.platform == "win32": import msvcrt else: import fcntl`` is correct and
must not be flagged.
"""

from __future__ import annotations

import ast
import os
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

# Modules that exist only on POSIX and would break an import on Windows.
POSIX_ONLY = {"fcntl", "pwd", "grp", "termios", "tty", "pty", "resource", "crypt", "spwd"}


def _python_files():
    for base, dirs, files in os.walk(ROOT):
        dirs[:] = [d for d in dirs if d not in {"__pycache__", ".git", ".venv", "build", "dist"}]
        for name in files:
            if name.endswith(".py"):
                yield os.path.join(base, name)


class TestPortability(unittest.TestCase):
    def test_no_module_level_posix_only_imports(self):
        offenders = []
        for path in _python_files():
            with open(path, "r", encoding="utf-8") as fh:
                try:
                    tree = ast.parse(fh.read(), filename=path)
                except SyntaxError as exc:  # pragma: no cover
                    self.fail(f"{path} 无法解析: {exc}")
            for node in tree.body:  # module level only
                names = []
                if isinstance(node, ast.Import):
                    names = [a.name.split(".")[0] for a in node.names]
                elif isinstance(node, ast.ImportFrom) and node.module:
                    names = [node.module.split(".")[0]]
                for name in names:
                    if name in POSIX_ONLY:
                        rel = os.path.relpath(path, ROOT)
                        offenders.append(f"{rel}:{node.lineno} 导入了 {name}")
        self.assertEqual(
            offenders, [],
            "模块顶层导入了仅 POSIX 可用的模块，Windows 上会直接 ImportError：\n  "
            + "\n  ".join(offenders),
        )

    def test_platform_specific_imports_are_guarded(self):
        """fcntl/msvcrt must sit inside a platform branch."""
        locking = os.path.join(ROOT, "jobseeker", "locking.py")
        with open(locking, "r", encoding="utf-8") as fh:
            source = fh.read()
        tree = ast.parse(source)
        module_level = set()
        for node in tree.body:
            if isinstance(node, ast.Import):
                module_level.update(a.name.split(".")[0] for a in node.names)
        self.assertNotIn("fcntl", module_level, "locking.py 顶层不应直接 import fcntl")
        self.assertIn("win32", source, "locking.py 应当区分 Windows 分支")
        self.assertIn("msvcrt", source, "locking.py 应当提供 Windows 实现")

    def test_entry_point_has_no_platform_assumptions(self):
        with open(os.path.join(ROOT, "run.py"), "r", encoding="utf-8") as fh:
            source = fh.read()
        tree = ast.parse(source)
        for node in tree.body:
            if isinstance(node, ast.Import):
                for alias in node.names:
                    self.assertNotIn(alias.name.split(".")[0], POSIX_ONLY)

    def test_windows_launchers_and_docs_ship(self):
        for rel in (
            "run.bat",
            "setup_windows.bat",
            "README-Windows.md",
            "scripts/install_schedule.ps1",
            "scripts/uninstall_schedule.ps1",
            "scripts/run_scan.ps1",
            "scripts/build_exe.bat",
        ):
            path = os.path.join(ROOT, rel.replace("/", os.sep))
            self.assertTrue(os.path.exists(path), f"缺少 {rel}")

    def test_batch_files_use_crlf(self):
        """cmd.exe mis-parses LF-only .bat files in some constructs."""
        for rel in ("run.bat", "setup_windows.bat", "scripts/build_exe.bat"):
            path = os.path.join(ROOT, rel.replace("/", os.sep))
            with open(path, "rb") as fh:
                data = fh.read()
            self.assertNotIn(b"\r\n", data.replace(b"\r\n", b""), f"{rel} 含裸 LF")
            self.assertIn(b"\r\n", data, f"{rel} 应为 CRLF 换行")


if __name__ == "__main__":
    unittest.main(verbosity=2)


class TestWindowsLockBranch(unittest.TestCase):
    """Exercise the Windows branch of the lock by faking ``msvcrt``.

    A static "is it guarded?" check is not enough: the branch body could still be
    wrong. Reloading the module with ``sys.platform`` patched and a stub
    ``msvcrt`` in ``sys.modules`` proves the Windows path imports and calls the
    expected primitives.
    """

    def test_windows_branch_imports_and_locks(self):
        import importlib
        import sys as _sys
        import types

        calls = []
        fake = types.ModuleType("msvcrt")
        fake.LK_NBLCK = 2
        fake.LK_UNLCK = 0
        fake.locking = lambda fd, mode, nbytes: calls.append(mode)

        saved_platform = _sys.platform
        saved_msvcrt = _sys.modules.get("msvcrt")
        saved_locking = _sys.modules.pop("jobseeker.locking", None)
        _sys.modules["msvcrt"] = fake
        try:
            _sys.platform = "win32"
            mod = importlib.import_module("jobseeker.locking")
            importlib.reload(mod)
            self.assertIs(mod.msvcrt, fake, "应当使用注入的 msvcrt")

            import tempfile

            with tempfile.TemporaryDirectory() as tmp:
                lock = mod.ScanLock(os.path.join(tmp, "x.lock"))
                lock.acquire()
                self.assertTrue(lock.held)
                lock.release()
                self.assertFalse(lock.held)
            self.assertIn(fake.LK_NBLCK, calls, "应当调用 msvcrt.locking 加锁")
            self.assertIn(fake.LK_UNLCK, calls, "应当调用 msvcrt.locking 解锁")
        finally:
            _sys.platform = saved_platform
            if saved_msvcrt is None:
                _sys.modules.pop("msvcrt", None)
            else:
                _sys.modules["msvcrt"] = saved_msvcrt
            _sys.modules.pop("jobseeker.locking", None)
            if saved_locking is not None:
                _sys.modules["jobseeker.locking"] = saved_locking
            importlib.import_module("jobseeker.locking")

    def test_windows_contention_raises_already_running(self):
        import importlib
        import sys as _sys
        import types

        fake = types.ModuleType("msvcrt")
        fake.LK_NBLCK = 2
        fake.LK_UNLCK = 0

        def deny(fd, mode, nbytes):
            if mode == fake.LK_NBLCK:
                raise OSError(13, "Permission denied")

        fake.locking = deny

        saved_platform = _sys.platform
        saved_msvcrt = _sys.modules.get("msvcrt")
        saved_locking = _sys.modules.pop("jobseeker.locking", None)
        _sys.modules["msvcrt"] = fake
        try:
            _sys.platform = "win32"
            mod = importlib.import_module("jobseeker.locking")
            importlib.reload(mod)

            import tempfile

            with tempfile.TemporaryDirectory() as tmp:
                lock = mod.ScanLock(os.path.join(tmp, "y.lock"))
                with self.assertRaises(mod.AlreadyRunning):
                    lock.acquire()
        finally:
            _sys.platform = saved_platform
            if saved_msvcrt is None:
                _sys.modules.pop("msvcrt", None)
            else:
                _sys.modules["msvcrt"] = saved_msvcrt
            _sys.modules.pop("jobseeker.locking", None)
            if saved_locking is not None:
                _sys.modules["jobseeker.locking"] = saved_locking
            importlib.import_module("jobseeker.locking")


class TestResumePathHandling(unittest.TestCase):
    """A stale ``resume.source_path`` must not silently degrade matching.

    Found while packaging the release: config.json pointed at a resume that had
    been renamed away, and matching kept working off a stale cached text file.
    A fresh install would have had no cache at all and scored every job against
    nothing — with no warning anywhere.
    """

    def test_missing_source_is_reported(self):
        import logging
        import tempfile

        from jobseeker.resume import ensure_resume_text

        messages = []

        class Capture(logging.Handler):
            def emit(self, record):
                messages.append(record.getMessage())

        logger = logging.getLogger("resume-test")
        logger.addHandler(Capture())
        logger.setLevel(logging.WARNING)

        with tempfile.TemporaryDirectory() as tmp:
            text_path = os.path.join(tmp, "resume.txt")
            with open(text_path, "w", encoding="utf-8") as fh:
                fh.write("TEST CANDIDATE\nTest Engineer")
            result = ensure_resume_text(
                text_path, os.path.join(tmp, "does-not-exist.docx"), logger=logger
            )

        self.assertIn("Test Engineer", result, "缓存文本仍应可用")
        self.assertTrue(
            any("简历文件不存在" in m for m in messages),
            f"应当警告简历缺失，实际日志: {messages}",
        )

    def test_fresh_install_without_resume_returns_none(self):
        import tempfile

        from jobseeker.resume import ensure_resume_text

        with tempfile.TemporaryDirectory() as tmp:
            result = ensure_resume_text(
                os.path.join(tmp, "resume.txt"),
                os.path.join(tmp, "missing.docx"),
            )
        self.assertIsNone(result, "既无源文件也无缓存时应返回 None 而不是抛异常")

    def test_docx_extraction_round_trip(self):
        """The shipped resume must actually be readable by the stdlib extractor."""
        import tempfile
        import zipfile

        from jobseeker.resume import extract_docx_text

        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "r.docx")
            with zipfile.ZipFile(path, "w") as z:
                z.writestr(
                    "word/document.xml",
                    '<?xml version="1.0"?><w:document '
                    'xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
                    "<w:body><w:p><w:r><w:t>TEST CANDIDATE</w:t></w:r></w:p>"
                    "<w:p><w:r><w:t>Test Engineer</w:t></w:r></w:p></w:body></w:document>",
                )
            text = extract_docx_text(path)
        self.assertIn("TEST CANDIDATE", text)
        self.assertIn("Test Engineer", text)


class TestReleaseBuild(unittest.TestCase):
    """The release builder must not undo the Windows fixes.

    ``make_release`` reads every text file and writes it back through the
    sanitisation table. Reading with universal newlines turns CRLF into LF, so
    writing the result straight out silently converts the .bat files to LF-only
    — which cmd.exe mis-parses. That regression actually happened; this pins it.
    """

    @classmethod
    def setUpClass(cls):
        import importlib.util

        # scripts/make_release.py is a development tool and is deliberately not
        # part of the shipped release, so these tests skip in that tree rather
        # than erroring.
        path = os.path.join(ROOT, "scripts", "make_release.py")
        if not os.path.exists(path):
            raise unittest.SkipTest("scripts/make_release.py 不在本副本中（发布包已排除开发工具）")

        spec = importlib.util.spec_from_file_location("make_release", path)
        cls.mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(cls.mod)

    def test_sanitisation_table_removes_personal_tokens(self):
        # Tokens come from the module under test rather than being spelled out
        # here: a literal personal string in this file would itself be shipped
        # and flagged by verify().
        for token in self.mod.FORBIDDEN:
            if token == "/home/":
                continue  # covered by the absolute-path rules
            self.assertNotEqual(
                self.mod.sanitize(token), token, f"FORBIDDEN 里的 {token!r} 未被替换"
            )

    def test_built_tree_contains_no_forbidden_token(self):
        """The real guarantee: scan the built tree, not the substitution table.

        Some forbidden tokens live only inside files that are excluded outright
        (a personal resume filename, for instance), so checking that every token
        has a substitution rule would be the wrong assertion. What matters is
        that nothing survives into the release — and ``verify`` is the same
        function the build itself gates on.
        """
        import tempfile

        with tempfile.TemporaryDirectory() as tmp:
            self.mod.build_dir(tmp)
            hits = self.mod.verify(tmp)
        self.assertEqual(hits, [], "构建产物仍含个人信息:\n  " + "\n  ".join(hits))

    def test_build_preserves_crlf_in_windows_scripts(self):
        import shutil
        import tempfile

        with tempfile.TemporaryDirectory() as tmp:
            target = os.path.join(tmp, "out")
            self.mod.build_dir(target)
            for rel in ("run.bat", "setup_windows.bat", "scripts/install_schedule.ps1"):
                path = os.path.join(target, rel.replace("/", os.sep))
                with open(path, "rb") as fh:
                    data = fh.read()
                self.assertIn(b"\r\n", data, f"{rel} 丢失了 CRLF")
                self.assertNotIn(
                    b"\n", data.replace(b"\r\n", b""), f"{rel} 含裸 LF"
                )

    def test_build_excludes_personal_and_generated_data(self):
        import tempfile

        with tempfile.TemporaryDirectory() as tmp:
            target = os.path.join(tmp, "out")
            self.mod.build_dir(target)
            present = set()
            for base, _dirs, names in os.walk(target):
                for name in names:
                    rel = os.path.relpath(os.path.join(base, name), target)
                    present.add(rel.replace(os.sep, "/"))

        self.assertNotIn("secrets.json", present, "API key 文件不应出现在发布包里")
        # Assert by file *kind* rather than by name: hardcoding the personal
        # filename here would itself put personal data into a shipped file (the
        # release scanner flags exactly that).
        self.assertFalse(
            any(p.lower().endswith((".docx", ".doc", ".pdf")) for p in present),
            f"发布包不应包含任何简历文档: {[p for p in present if p.lower().endswith(('.docx', '.doc', '.pdf'))]}",
        )
        self.assertFalse(any(p.startswith("output/") or p.startswith("logs/") for p in present))
        self.assertIn("resume/README.txt", present)
        self.assertIn("config.json", present)

    def test_verify_flags_planted_personal_data(self):
        import tempfile

        with tempfile.TemporaryDirectory() as tmp:
            self.mod.build_dir(tmp)
            planted = os.path.join(tmp, "leak.txt")
            with open(planted, "w", encoding="utf-8") as fh:
                fh.write("contact " + self.mod.FORBIDDEN[0])
            hits = self.mod.verify(tmp)
        self.assertTrue(hits, "verify() 应当发现植入的个人信息")

    def test_generated_config_has_a_generic_resume_path(self):
        import tempfile

        with tempfile.TemporaryDirectory() as tmp:
            self.mod.build_dir(tmp)
            with open(os.path.join(tmp, "config.json"), "r", encoding="utf-8") as fh:
                import json

                cfg = json.load(fh)
        self.assertEqual(cfg["resume"]["source_path"], "resume/resume.docx")
        self.assertTrue(cfg["resume"]["enabled"])


class TestBatteryWarning(unittest.TestCase):
    """The wake-lock alone did not stop the timeouts.

    Two consecutive scheduled runs lost 6 and 7 sources to timeouts while every
    one of those APIs answered in under a second from the shell. The cause was
    power state, not the network: the battery profile has ``sleep 1``, and a scan
    waiting on network I/O is idle by macOS's definition. ``caffeinate -i`` only
    blocked *idle* sleep, so the scan was suspended anyway.
    """

    def test_battery_state_can_be_detected(self):
        from jobseeker.power import on_battery

        value = on_battery()
        self.assertIn(value, (True, False, None))

    def test_battery_check_is_not_macos_only_crash(self):
        """Must degrade to None rather than raise on another platform."""
        import sys
        from unittest import mock

        from jobseeker import power

        with mock.patch.object(sys, "platform", "linux"):
            self.assertIsNone(power.on_battery())

    def test_caffeinate_covers_system_and_disk_sleep(self):
        """`-i` alone blocks idle sleep only; `-s` and `-m` were missing."""
        import inspect

        from jobseeker.power import keep_awake

        src = inspect.getsource(keep_awake)
        self.assertIn('"-i", "-s", "-m"', src.replace("'", '"'))

    def test_wake_lock_engaging_is_logged_at_info(self):
        """It used to log at DEBUG, so the log never showed whether it worked."""
        import inspect

        from jobseeker.power import keep_awake

        src = inspect.getsource(keep_awake)
        self.assertIn("logger.info", src)
