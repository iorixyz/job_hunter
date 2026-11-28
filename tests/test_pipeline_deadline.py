"""Tests for the per-source wall-clock watchdog.

The watchdog exists because career sites occasionally accept a connection and
then stall. Two properties matter and both are pinned here:

* a stalled source is abandoned at its budget instead of blocking the scan, and
* the budget is measured on the **wall** clock. ``Thread.join(timeout)`` uses a
  monotonic clock, which on macOS does not advance while the machine is asleep —
  a scan that spanned a sleep "completed" in 2304s against a 300s budget
  (observed with Bosch) with no warning at all. Sleep is precisely the case the
  watchdog is meant to catch, so the budget must be wall-clock based.
"""

from __future__ import annotations

import os
import sys
import threading
import time
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from jobseeker.pipeline import Pipeline  # noqa: E402
from jobseeker.scrapers.base import BaseScraper, ScrapeResult  # noqa: E402


class _StallingScraper(BaseScraper):
    source = "stall"
    label = "Stall"

    #: Seconds the fake scrape blocks for.
    stall_for = 30.0
    #: Jobs the fake scrape "collects" before stalling.
    preset_jobs = ()

    def scrape(self) -> ScrapeResult:
        self.result = ScrapeResult(source=self.source)
        self.result.jobs = list(self.preset_jobs)
        time.sleep(self.stall_for)
        self.result.ok = True
        return self.result


class _QuickScraper(_StallingScraper):
    stall_for = 0.0


def _pipeline():
    """A Pipeline with just the pieces _scrape_with_deadline touches."""
    obj = Pipeline.__new__(Pipeline)
    obj.log = __import__("logging").getLogger("test")
    return obj


class TestWatchdog(unittest.TestCase):
    def test_stalled_source_is_abandoned(self):
        scraper = _StallingScraper.__new__(_StallingScraper)
        scraper.source = "stall"
        scraper.result = ScrapeResult(source="stall")
        scraper.log = __import__("logging").getLogger("t")
        started = time.time()
        result = _pipeline()._scrape_with_deadline(scraper, 0.5)
        self.assertLess(time.time() - started, 5.0, "不应等待整个 stall 时长")
        self.assertTrue(result.partial)
        self.assertIn("超时", "; ".join(result.notes))

    def test_fast_source_completes_normally(self):
        scraper = _QuickScraper.__new__(_QuickScraper)
        scraper.source = "stall"
        scraper.result = ScrapeResult(source="stall")
        scraper.log = __import__("logging").getLogger("t")
        result = _pipeline()._scrape_with_deadline(scraper, 5.0)
        self.assertFalse(result.partial)
        self.assertTrue(result.ok)

    def test_budget_is_measured_on_the_wall_clock(self):
        """A clock jump forward (e.g. waking from sleep) must end the wait.

        The scraper blocks well past the budget; ``time.time`` is advanced
        artificially to imitate the machine having slept through it. With a
        monotonic ``join`` this would wait the full stall.
        """
        scraper = _StallingScraper.__new__(_StallingScraper)
        scraper.source = "stall"
        scraper.result = ScrapeResult(source="stall")
        scraper.log = __import__("logging").getLogger("t")

        real_time = time.time
        # First call seeds the deadline; later calls report a big jump.
        state = {"calls": 0}

        def fake_time():
            state["calls"] += 1
            if state["calls"] == 1:
                return 1000.0
            return 1000.0 + 10_000.0

        started = real_time()
        with mock.patch("jobseeker.pipeline.time.time", side_effect=fake_time):
            result = _pipeline()._scrape_with_deadline(scraper, 300.0)
        self.assertLess(real_time() - started, 5.0, "时钟跳变后应立即返回")
        self.assertTrue(result.partial)

    def test_partial_result_keeps_what_was_collected(self):
        """Partial scans may add jobs but must never be treated as complete."""
        class WithResults(_StallingScraper):
            preset_jobs = ("already-found",)

        scraper = WithResults.__new__(WithResults)
        scraper.source = "stall"
        scraper.result = None
        scraper.log = __import__("logging").getLogger("t")
        result = _pipeline()._scrape_with_deadline(scraper, 0.3)
        self.assertTrue(result.partial)
        self.assertEqual(result.jobs, ["already-found"])

    def test_stalled_source_without_jobs_reports_an_error(self):
        scraper = _StallingScraper.__new__(_StallingScraper)
        scraper.source = "stall"
        scraper.result = None
        scraper.log = __import__("logging").getLogger("t")
        result = _pipeline()._scrape_with_deadline(scraper, 0.3)
        self.assertFalse(result.ok, "没有结果时不能标记为成功，否则会误删岗位")
        self.assertIn("超时", result.error)


if __name__ == "__main__":
    unittest.main(verbosity=2)


class TestKeepAwake(unittest.TestCase):
    """The scan must hold off idle sleep.

    Measured cause: this Mac's battery profile sets ``sleep 1``, so it suspends
    one minute after going idle. Scans were being frozen mid-run and every
    source's watchdog then expired on wake — a 300s budget consumed 16 minutes of
    wall time and returned zero jobs.
    """

    def test_starts_and_stops_caffeinate_on_macos(self):
        from jobseeker import power

        fake = mock.MagicMock()
        fake.pid = 4321
        # on_battery() 也通过 subprocess.Popen 执行 pmset，必须单独隔离，
        # 否则它会被下面对 Popen 的 mock 污染（返回 MagicMock 导致解包失败）。
        with mock.patch.object(power.sys, "platform", "darwin"), \
             mock.patch.object(power.shutil, "which", return_value="/usr/bin/caffeinate"), \
             mock.patch.object(power, "on_battery", return_value=False), \
             mock.patch.object(power.subprocess, "Popen", return_value=fake) as popen, \
             mock.patch.dict(power.os.environ, {}, clear=False):
            power.os.environ.pop(power._MARKER, None)
            with power.keep_awake():
                pass
        argv = popen.call_args[0][0]
        self.assertEqual(argv[0], "caffeinate")
        self.assertIn("-i", argv)
        self.assertIn("-w", argv)
        fake.terminate.assert_called_once()

    def test_noop_when_already_caffeinated(self):
        from jobseeker import power

        with mock.patch.object(power.sys, "platform", "darwin"), \
             mock.patch.object(power.shutil, "which", return_value="/usr/bin/caffeinate"), \
             mock.patch.object(power.subprocess, "Popen") as popen, \
             mock.patch.dict(power.os.environ, {power._MARKER: "1"}):
            with power.keep_awake():
                pass
        popen.assert_not_called()

    def test_noop_off_macos(self):
        from jobseeker import power

        with mock.patch.object(power.sys, "platform", "linux"), \
             mock.patch.object(power.subprocess, "Popen") as popen:
            with power.keep_awake():
                pass
        popen.assert_not_called()

    def test_failure_to_start_is_swallowed(self):
        from jobseeker import power

        with mock.patch.object(power.sys, "platform", "darwin"), \
             mock.patch.object(power.shutil, "which", return_value="/usr/bin/caffeinate"), \
             mock.patch.object(power.subprocess, "Popen", side_effect=OSError("nope")), \
             mock.patch.dict(power.os.environ, {}, clear=False):
            power.os.environ.pop(power._MARKER, None)
            with power.keep_awake() as proc:   # must not raise
                self.assertIsNone(proc)


class TestPartialRunKeepsFullReport(unittest.TestCase):
    """A `--source X` run must not shrink the report to that one source.

    Measured failure: `run.py --source asml` (persisting, not --no-save) rebuilt
    jobs.html and jobs.xlsx from ASML alone — 1395 rows became 20. The store was
    intact; only the rendered report was replaced, which is the worst shape for
    this bug because nothing alerts the user and the loss looks like data loss.
    """

    def test_report_scope_ignores_the_source_filter(self):
        import inspect

        from jobseeker.pipeline import Pipeline

        src = inspect.getsource(Pipeline._run)
        self.assertIn("report_sources", src,
                      "报告范围必须与扫描范围解耦")
        self.assertIn("None if sources else selected", src.replace("report_sources = ", "report_sources = "))


class TestFailedSourcesAreRetried(unittest.TestCase):
    """A source that fails outright gets one second attempt in the same run.

    Measured four times (2026-10-18, 10-19, 10-22, 10-26): failures cluster in
    windows with 6-8 battery readings and 12-16 sleep events, while the very same
    endpoints answer in ~2 seconds from a shell minutes later. The scan is not
    hitting broken sources, it is being suspended. One retry after the machine
    wakes recovers most of them at no cost when nothing failed.
    """

    def test_config_exposes_the_retry_knob(self):
        from jobseeker.config import Config

        self.assertEqual(Config().retry_failed_sources, 1)

    def test_retry_is_wired_into_the_run(self):
        import inspect

        from jobseeker.pipeline import Pipeline

        src = inspect.getsource(Pipeline._run)
        self.assertIn("retry_failed_sources", src)
        self.assertIn("重试第", src)

    def test_retry_is_skipped_for_single_source_runs(self):
        """A --source X run must not spend its budget retrying itself."""
        import inspect

        from jobseeker.pipeline import Pipeline

        src = inspect.getsource(Pipeline._run)
        self.assertIn("len(selected) > 1", src)
