"""Tests for the post-scan notification layer.

The scan otherwise writes reports silently, so a new strong match is only seen
if you remember to open the HTML. These tests pin the selection rules and make
sure a broken channel can never fail a scan.
"""

from __future__ import annotations

import os
import subprocess
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from jobseeker.models import Job  # noqa: E402
from jobseeker.notify import (  # noqa: E402
    NotifyConfig,
    build_summary,
    notify,
    select_highlights,
)
from jobseeker.notify import _osa_escape  # noqa: E402


def job(job_id, score, grade, company="Meta", title="Manufacturing Test Engineer", fresh=False):
    return Job(
        source=company.lower(),
        job_id=job_id,
        title=title,
        company=company,
        match_score=score,
        match_grade=grade,
        matched_this_run=fresh,
    )


class TestSelection(unittest.TestCase):
    def test_only_configured_grades_are_selected(self):
        jobs = [job("1", 88, "A"), job("2", 62, "B"), job("3", 40, "C"), job("4", 10, "D")]
        picked = select_highlights(jobs, min_grade="B", only_new=False)
        self.assertEqual([j.job_id for j in picked], ["1", "2"])

    def test_limit_and_ordering(self):
        jobs = [job(str(i), 50 + i, "B") for i in range(10)]
        picked = select_highlights(jobs, min_grade="B", only_new=False, limit=3)
        self.assertEqual(len(picked), 3)
        self.assertEqual([j.match_score for j in picked], [59, 58, 57])

    def test_new_jobs_are_preferred(self):
        jobs = [job("old", 90, "A", fresh=False), job("new", 55, "B", fresh=True)]
        picked = select_highlights(jobs, min_grade="B", only_new=True)
        self.assertEqual([j.job_id for j in picked], ["new"])

    def test_falls_back_to_shortlist_when_nothing_is_new(self):
        """An empty notification is indistinguishable from a broken one."""
        jobs = [job("a", 90, "A", fresh=False), job("b", 80, "A", fresh=False)]
        picked = select_highlights(jobs, min_grade="B", only_new=True)
        self.assertEqual(len(picked), 2)

    def test_no_matches_yields_nothing(self):
        self.assertEqual(select_highlights([job("1", 5, "D")], min_grade="B"), [])

    def test_summary_format(self):
        text = build_summary([job("1", 88, "A", company="Meta", title="Test Engineer")])
        self.assertIn("88A", text)
        self.assertIn("Meta", text)


class TestNotify(unittest.TestCase):
    def test_disabled_does_nothing(self):
        with mock.patch("jobseeker.notify._send_desktop") as sender:
            self.assertEqual(notify([job("1", 90, "A")], config=NotifyConfig(enabled=False)), {})
        sender.assert_not_called()

    def test_no_highlights_does_nothing(self):
        with mock.patch("jobseeker.notify._send_desktop") as sender:
            self.assertEqual(notify([], config=NotifyConfig()), {})
        sender.assert_not_called()

    def test_macos_invocation_is_well_formed(self):
        completed = subprocess.CompletedProcess(args=[], returncode=0, stdout="", stderr="")
        with mock.patch("jobseeker.notify.sys.platform", "darwin"), \
             mock.patch("jobseeker.notify.subprocess.run", return_value=completed) as run:
            result = notify([job("1", 91, "A")], config=NotifyConfig(email_enabled=False))
        self.assertEqual(result["desktop"], "sent")
        argv = run.call_args[0][0]
        self.assertEqual(argv[0], "osascript")
        self.assertIn("display notification", argv[2])
        self.assertIn("subtitle", argv[2])

    def test_macos_failure_is_swallowed(self):
        completed = subprocess.CompletedProcess(args=[], returncode=1, stdout="", stderr="not allowed")
        with mock.patch("jobseeker.notify.subprocess.run", return_value=completed):
            result = notify([job("1", 91, "A")])
        self.assertTrue(result["desktop"].startswith("failed"))

    def test_macos_exception_is_swallowed(self):
        with mock.patch("jobseeker.notify.subprocess.run", side_effect=OSError("no osascript")):
            result = notify([job("1", 91, "A")])
        self.assertTrue(result["desktop"].startswith("failed"))

    def test_email_skipped_when_unconfigured(self):
        completed = subprocess.CompletedProcess(args=[], returncode=0, stdout="", stderr="")
        with mock.patch("jobseeker.notify.subprocess.run", return_value=completed):
            result = notify([job("1", 91, "A")], config=NotifyConfig(email_enabled=True))
        self.assertIn("skipped", result["email"])

    def test_quotes_are_escaped_for_applescript(self):
        self.assertEqual(_osa_escape('say "hi"'), 'say \\"hi\\"')
        self.assertEqual(_osa_escape("back\\slash"), "back\\\\slash")

    def test_long_bodies_are_trimmed(self):
        jobs = [job(str(i), 70, "A", title=f"Role {i}") for i in range(20)]
        captured = {}

        def fake_run(argv, **kwargs):
            captured["script"] = argv[2]
            return subprocess.CompletedProcess(args=argv, returncode=0, stdout="", stderr="")

        with mock.patch("jobseeker.notify.subprocess.run", side_effect=fake_run):
            notify(jobs, config=NotifyConfig(max_items=20))
        # At most four lines survive into the OS notification.
        self.assertLessEqual(captured["script"].count("\\n"), 4)


if __name__ == "__main__":
    unittest.main(verbosity=2)


class TestWindowsNotifications(unittest.TestCase):
    """Windows delivery goes through a WinRT toast raised from PowerShell.

    The script is passed as base64 -EncodedCommand (UTF-16LE) so that quotes,
    ampersands and CJK characters in job titles cannot break the command line.
    """

    def test_dispatches_to_windows_on_win32(self):
        from jobseeker import notify as notify_mod

        completed = subprocess.CompletedProcess(args=[], returncode=0, stdout="", stderr="")
        with mock.patch.object(notify_mod.sys, "platform", "win32"), \
             mock.patch.object(notify_mod.shutil, "which", return_value="powershell"), \
             mock.patch.object(notify_mod.subprocess, "run", return_value=completed) as run:
            result = notify([job("1", 91, "A", title="制造测试工程师")],
                            config=NotifyConfig(email_enabled=False))
        self.assertEqual(result["desktop"], "sent")
        argv = run.call_args[0][0]
        self.assertIn("-EncodedCommand", argv)
        self.assertNotIn("制造测试工程师", " ".join(argv), "标题不应直接出现在命令行里")

    def test_encoded_command_round_trips_the_title(self):
        import base64

        from jobseeker import notify as notify_mod

        captured = {}

        def fake_run(argv, **kwargs):
            captured["argv"] = argv
            return subprocess.CompletedProcess(args=argv, returncode=0, stdout="", stderr="")

        with mock.patch.object(notify_mod.sys, "platform", "win32"), \
             mock.patch.object(notify_mod.shutil, "which", return_value="powershell"), \
             mock.patch.object(notify_mod.subprocess, "run", side_effect=fake_run):
            notify([job("1", 91, "A", title="Noise & Vibration Engineer")],
                   config=NotifyConfig())

        argv = captured["argv"]
        blob = argv[argv.index("-EncodedCommand") + 1]
        script = base64.b64decode(blob).decode("utf-16-le")
        self.assertIn("Noise & Vibration Engineer", script)
        self.assertIn("ToastNotificationManager", script)

    def test_powershell_literal_escapes_single_quotes(self):
        from jobseeker.notify import _ps_literal

        self.assertEqual(_ps_literal("it's"), "'it''s'")

    def test_missing_powershell_is_reported_not_raised(self):
        from jobseeker import notify as notify_mod

        with mock.patch.object(notify_mod.sys, "platform", "win32"), \
             mock.patch.object(notify_mod.shutil, "which", return_value=None):
            result = notify([job("1", 91, "A")], config=NotifyConfig())
        self.assertTrue(result["desktop"].startswith("failed"))

    def test_toast_failure_is_swallowed(self):
        from jobseeker import notify as notify_mod

        completed = subprocess.CompletedProcess(args=[], returncode=1, stdout="", stderr="denied")
        with mock.patch.object(notify_mod.sys, "platform", "win32"), \
             mock.patch.object(notify_mod.shutil, "which", return_value="powershell"), \
             mock.patch.object(notify_mod.subprocess, "run", return_value=completed):
            result = notify([job("1", 91, "A")], config=NotifyConfig())
        self.assertTrue(result["desktop"].startswith("failed"))

    def test_unsupported_platform_is_skipped(self):
        from jobseeker import notify as notify_mod

        with mock.patch.object(notify_mod.sys, "platform", "linux"):
            result = notify([job("1", 91, "A")], config=NotifyConfig())
        self.assertTrue(result["desktop"].startswith("skipped"))
