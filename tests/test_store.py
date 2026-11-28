"""Tests for the state store's merge/expiry logic and shared helpers.

Run with:  python3 -m unittest discover -s tests -v
"""

from __future__ import annotations

import datetime as _dt
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from jobseeker.models import (  # noqa: E402
    Job,
    clean_text,
    parse_date_loose,
    strip_html,
)
from jobseeker.scrapers.base import ScrapeResult  # noqa: E402
from jobseeker.store import JobStore, sort_jobs  # noqa: E402


def make_job(job_id: str, source: str = "apple", posted: str | None = None, **kw) -> Job:
    date_source = kw.pop("date_source", "posted" if posted else "unknown")
    return Job(
        source=source,
        job_id=job_id,
        title=kw.pop("title", f"Job {job_id}"),
        city=kw.pop("city", "Shanghai"),
        posted_date=posted,
        date_source=date_source,
        **kw,
    )


def days_ago(n: int) -> str:
    return (_dt.date.today() - _dt.timedelta(days=n)).isoformat()


def result(source: str, jobs, ok: bool = True, partial: bool = False, error: str = "") -> ScrapeResult:
    return ScrapeResult(source=source, jobs=list(jobs), ok=ok, partial=partial, error=error, scanned=len(jobs))


class TestDateParsing(unittest.TestCase):
    def test_iso(self):
        self.assertEqual(parse_date_loose("2026-10-06"), _dt.date(2026, 10, 6))

    def test_datetime_with_zone(self):
        self.assertEqual(parse_date_loose("2026-08-05T17:13:13.208Z"), _dt.date(2026, 8, 5))

    def test_human_formats(self):
        self.assertEqual(parse_date_loose("Oct 06, 2026"), _dt.date(2026, 10, 6))
        self.assertEqual(parse_date_loose("October  1, 2026"), _dt.date(2026, 10, 1))
        self.assertEqual(parse_date_loose("September 30, 2026"), _dt.date(2026, 9, 30))

    def test_unix_seconds_and_pair(self):
        # Google returns [seconds, nanos].
        self.assertEqual(parse_date_loose([1789029722, 22000000]), _dt.date(2026, 9, 10))
        self.assertEqual(parse_date_loose(1789029722), _dt.date(2026, 9, 10))

    def test_garbage_returns_none(self):
        for value in (None, "", "Posted 30+ Days Ago", "today", {}, []):
            self.assertIsNone(parse_date_loose(value), msg=repr(value))


class TestHtmlHelpers(unittest.TestCase):
    def test_strip_html_keeps_bullets(self):
        out = strip_html("<ul><li>One</li><li>Two</li></ul><p>Done &amp; dusted</p>")
        self.assertIn("• One", out)
        self.assertIn("• Two", out)
        self.assertIn("Done & dusted", out)
        self.assertNotIn("<", out)

    def test_clean_text_collapses_whitespace(self):
        self.assertEqual(clean_text("a  \n\n\n  b"), "a\n\nb")


class TestStoreExpiry(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = os.path.join(self.tmp.name, "state.json")

    def tearDown(self):
        self.tmp.cleanup()

    def new_store(self, retention: int = 21) -> JobStore:
        store = JobStore(self.path, retention)
        store.load()
        return store

    def test_added_then_delisted(self):
        store = self.new_store()
        stats = store.merge([result("apple", [make_job("A", posted=days_ago(1)), make_job("B", posted=days_ago(2))])])
        self.assertEqual((stats.added, stats.delisted), (2, 0))
        self.assertEqual(len(store.jobs), 2)

        # A disappears from the site -> it must be deleted.
        stats = store.merge([result("apple", [make_job("B", posted=days_ago(2)), make_job("C", posted=days_ago(1))])])
        self.assertEqual(stats.delisted, 1)
        self.assertEqual(stats.added, 1)
        self.assertNotIn("apple:A", store.jobs)
        self.assertIn("apple:C", store.jobs)

    def test_failed_source_never_deletes(self):
        store = self.new_store()
        store.merge([result("apple", [make_job("A", posted=days_ago(1)), make_job("B", posted=days_ago(1))])])

        stats = store.merge([result("apple", [], ok=False, error="boom")])
        self.assertEqual(stats.delisted, 0)
        self.assertEqual(len(store.jobs), 2)
        self.assertEqual(stats.failed_sources, ["apple"])
        self.assertFalse(store.source_status()["apple"]["ok"])

    def test_partial_scan_adds_but_never_deletes(self):
        store = self.new_store()
        store.merge([result("apple", [make_job("A", posted=days_ago(1)), make_job("B", posted=days_ago(1))])])

        # Partial scan only saw B plus a new C; A must survive.
        stats = store.merge(
            [result("apple", [make_job("B", posted=days_ago(1)), make_job("C", posted=days_ago(1))], partial=True)]
        )
        self.assertEqual(stats.delisted, 0)
        self.assertEqual(stats.added, 1)
        self.assertIn("apple:A", store.jobs)
        self.assertIn("apple:C", store.jobs)
        self.assertTrue(store.source_status()["apple"]["partial"])

    def test_aged_out_jobs_are_purged(self):
        store = self.new_store(retention=21)
        store.merge(
            [
                result(
                    "apple",
                    [
                        make_job("fresh", posted=days_ago(3)),
                        make_job("borderline", posted=days_ago(20)),
                        make_job("stale", posted=days_ago(40)),
                    ],
                )
            ]
        )
        self.assertIn("apple:fresh", store.jobs)
        self.assertIn("apple:borderline", store.jobs)
        self.assertNotIn("apple:stale", store.jobs)

    def test_first_seen_preserved_and_description_kept(self):
        store = self.new_store()
        first = make_job("A", posted=days_ago(1), description="full text")
        store.merge([result("apple", [first])])
        original_seen = store.jobs["apple:A"].first_seen

        # Next run returns the same job without a description (detail fetch skipped).
        stats = store.merge([result("apple", [make_job("A", posted=days_ago(1))])])
        self.assertEqual(stats.updated, 1)
        self.assertEqual(store.jobs["apple:A"].first_seen, original_seen)
        self.assertEqual(store.jobs["apple:A"].description, "full text")

    def test_active_window_excludes_older_jobs(self):
        store = self.new_store(retention=60)
        store.merge(
            [
                result(
                    "apple",
                    [
                        make_job("fresh", posted=days_ago(2)),
                        make_job("old", posted=days_ago(30)),
                    ],
                )
            ]
        )
        active = store.active_jobs(lookback_days=14)
        self.assertEqual([j.job_id for j in active], ["fresh"])

    def test_meta_uses_first_seen_when_no_posted_date(self):
        store = self.new_store()
        store.merge([result("meta", [make_job("M1", source="meta", posted=None, date_source="first_seen")])])
        job = store.jobs["meta:M1"]
        self.assertIsNotNone(job.effective_date())
        self.assertEqual(len(store.active_jobs(lookback_days=14)), 1)

    def test_state_round_trips(self):
        store = self.new_store()
        store.merge([result("amazon", [make_job("Z", source="amazon", posted=days_ago(1), description="hello")])])
        store.save()

        reloaded = self.new_store()
        self.assertIn("amazon:Z", reloaded.jobs)
        self.assertEqual(reloaded.jobs["amazon:Z"].description, "hello")

    def test_corrupt_state_is_backed_up_and_rebuilt(self):
        with open(self.path, "w", encoding="utf-8") as fh:
            fh.write("{not json at all")
        store = self.new_store()
        self.assertEqual(store.jobs, {})
        backups = [f for f in os.listdir(self.tmp.name) if ".corrupt-" in f]
        self.assertEqual(len(backups), 1)

    def test_detail_fetched_flag_is_sticky_across_runs(self):
        """A listing record reports detail_fetched=False; it must not reset the flag."""
        store = self.new_store()
        enriched = make_job("A", posted=days_ago(1), description="full body")
        enriched.extra["detail_fetched"] = True
        store.merge([result("apple", [enriched])])
        self.assertTrue(store.jobs["apple:A"].extra["detail_fetched"])

        # Next run: the listing rebuilds the job with detail_fetched=False.
        listing = make_job("A", posted=days_ago(1))
        listing.extra["detail_fetched"] = False
        store.merge([result("apple", [listing])])

        self.assertTrue(store.jobs["apple:A"].extra["detail_fetched"])
        self.assertEqual(store.jobs["apple:A"].description, "full body")

    def test_stale_postings_are_never_admitted(self):
        """A job past retention must not be added only to be purged moments later.

        PMI's older China postings are returned by the site on every scan; adding
        then deleting them inflated the "new" count on every run.
        """
        store = JobStore(self.path, retention_days=21)
        store.load()
        stats = store.merge([
            result("pmi", [
                make_job("fresh", source="pmi", posted=days_ago(3)),
                make_job("ancient", source="pmi", posted=days_ago(400)),
            ])
        ])
        self.assertEqual(stats.added, 1)
        self.assertEqual(stats.dropped_stale, 1)
        self.assertEqual(stats.aged_out, 0)
        self.assertNotIn("pmi:ancient", store.jobs)

    def test_dropped_stale_respects_a_widened_source_window(self):
        store = JobStore(self.path, retention_days=21, source_lookback={"pmi": 60})
        store.load()
        stats = store.merge([result("pmi", [make_job("old", source="pmi", posted=days_ago(45))])])
        self.assertEqual(stats.added, 1)
        self.assertEqual(stats.dropped_stale, 0)

    def test_per_source_lookback_widens_only_that_source(self):
        """A low-volume employer can have its own freshness window.

        PMI averages under one China posting a month, so the global 14-day
        window would almost always hide it. The override must not leak into
        other sources.
        """
        store = JobStore(self.path, retention_days=21, source_lookback={"pmi": 60})
        store.load()
        store.merge([
            result("apple", [make_job("a5", posted=days_ago(5)), make_job("a18", posted=days_ago(18))]),
            result("pmi", [make_job("p45", source="pmi", posted=days_ago(45)),
                           make_job("p90", source="pmi", posted=days_ago(90))]),
        ])

        active = {j.key for j in store.active_jobs(14)}
        self.assertIn("apple:a5", active)
        self.assertNotIn("apple:a18", active)      # still bound by the global window
        self.assertIn("pmi:p45", active)           # inside PMI's own window
        self.assertNotIn("pmi:p90", active)

        # Retention must not delete what the wider window still wants to show.
        self.assertIn("pmi:p45", store.jobs)
        self.assertNotIn("pmi:p90", store.jobs)

    def test_call_site_override_beats_store_default(self):
        """A call-site override filters more widely but cannot resurrect purged jobs."""
        store = JobStore(self.path, retention_days=21)
        store.load()
        store.merge([result("pmi", [make_job("p18", source="pmi", posted=days_ago(18))])])
        self.assertNotIn("pmi:p18", {j.key for j in store.active_jobs(14)})
        self.assertIn("pmi:p18", {j.key for j in store.active_jobs(14, source_lookback={"pmi": 60})})

    def test_sorting_is_newest_first_globally(self):
        """Newest first across all companies; oldest sinks to the bottom."""
        jobs = [
            make_job("old", source="apple", posted=days_ago(10)),
            make_job("new", source="apple", posted=days_ago(1)),
            make_job("g", source="google", posted=days_ago(5)),
        ]
        ordered = sort_jobs(jobs)
        self.assertEqual([j.job_id for j in ordered], ["new", "g", "old"])

    def test_sorting_breaks_ties_by_company_then_title(self):
        same_day = days_ago(1)
        jobs = [
            make_job("z", source="google", posted=same_day, title="Zeta"),
            make_job("a", source="apple", posted=same_day, title="Alpha"),
            make_job("b", source="apple", posted=same_day, title="Beta"),
        ]
        ordered = sort_jobs(jobs)
        # Same date -> apple before google, alphabetical within a company.
        self.assertEqual([j.job_id for j in ordered], ["a", "b", "z"])

    def test_undated_jobs_sort_last(self):
        jobs = [
            make_job("undated", source="meta", posted=None),
            make_job("dated", source="apple", posted=days_ago(3)),
        ]
        ordered = sort_jobs(jobs)
        self.assertEqual([j.job_id for j in ordered], ["dated", "undated"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
