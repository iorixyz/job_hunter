"""Tests for the new / long-open split.

Motivation (measured, not hypothetical): the report originally showed only
postings from the last 14 days. On NVIDIA Shanghai that was 39 of 210 open
roles — 140 had been open 30+ days and were invisible. Senior roles are exactly
the ones that stay open longest, so the blind spot hit the best targets.
"""

from __future__ import annotations

import datetime as _dt
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from jobseeker import tiers  # noqa: E402
from jobseeker.models import Job  # noqa: E402


def job(job_id, days_ago, source="acme"):
    posted = None if days_ago is None else (_dt.date.today() - _dt.timedelta(days=days_ago)).isoformat()
    return Job(source=source, job_id=job_id, title=f"Role {job_id}", posted_date=posted,
               date_source="posted" if posted else "unknown")


class TestTierAnnotate(unittest.TestCase):
    def test_splits_at_the_window(self):
        jobs = [job("fresh", 3), job("edge", 14), job("old", 15), job("older", 89)]
        stats = tiers.annotate(jobs, default_days=14, max_days=90)
        tierset = {j.job_id: tiers.tier_of(j) for j in jobs}
        self.assertEqual(tierset["fresh"], tiers.TIER_NEW)
        self.assertEqual(tierset["edge"], tiers.TIER_NEW, "第 14 天仍属新岗位")
        self.assertEqual(tierset["old"], tiers.TIER_LONG)
        self.assertEqual(tierset["older"], tiers.TIER_LONG)
        self.assertEqual((stats.new, stats.long), (2, 2))

    def test_jobs_past_the_outer_bound_are_dropped(self):
        jobs = [job("keep", 89), job("drop", 91)]
        tiers.annotate(jobs, default_days=14, max_days=90)
        self.assertEqual(tiers.tier_of(jobs[0]), tiers.TIER_LONG)
        self.assertIsNone((jobs[1].extra or {}).get(tiers.TIER_FIELD),
                          "超过 90 天的岗位不应带 tier 标记")

    def test_age_is_recorded(self):
        jobs = [job("a", 40)]
        tiers.annotate(jobs, default_days=14, max_days=90)
        self.assertEqual((jobs[0].extra or {}).get("age_days"), 40)

    def test_undated_jobs_count_as_new(self):
        """A job the store dated by first-seen cannot be older than this run."""
        jobs = [job("nodate", None)]
        stats = tiers.annotate(jobs, default_days=14, max_days=90)
        self.assertEqual(tiers.tier_of(jobs[0]), tiers.TIER_NEW)
        self.assertEqual(stats.new, 1)

    def test_per_source_window_widens_only_that_source(self):
        """PMI posts rarely, so its 60-day window keeps it in the *new* tier."""
        jobs = [job("pmi-40", 40, source="pmi"), job("other-40", 40, source="apple")]
        tiers.annotate(jobs, default_days=14, max_days=90, source_windows={"pmi": 60})
        self.assertEqual(tiers.tier_of(jobs[0]), tiers.TIER_NEW, "PMI 40 天仍算新岗位")
        self.assertEqual(tiers.tier_of(jobs[1]), tiers.TIER_LONG)

    def test_stats_total_matches_kept_jobs(self):
        jobs = [job(str(i), i) for i in (1, 10, 20, 50, 200)]
        stats = tiers.annotate(jobs, default_days=14, max_days=90)
        kept = [j for j in jobs if (j.extra or {}).get(tiers.TIER_FIELD)]
        self.assertEqual(stats.total, len(kept))
        self.assertEqual(stats.total, 4, "200 天的应被剔除")

    def test_is_long_open_helper(self):
        jobs = [job("x", 30)]
        tiers.annotate(jobs, default_days=14, max_days=90)
        self.assertTrue(tiers.is_long_open(jobs[0]))


class TestFetchWindow(unittest.TestCase):
    """The fetch window must cover the display window, or the tier stays empty."""

    def test_fetch_days_covers_the_long_open_tier(self):
        from jobseeker.config import Config

        cfg = Config()
        cfg.long_open_days = 90
        cfg.lookback_days = 14
        self.assertGreaterEqual(cfg.fetch_days, 90)

    def test_fetch_days_covers_a_widened_source(self):
        from jobseeker.config import Config

        cfg = Config()
        cfg.long_open_days = 90
        cfg.sources = {"pmi": {"enabled": True, "lookback_days": 120}}
        self.assertGreaterEqual(cfg.fetch_days, 120,
                                "有源窗口更长时，抓取窗口必须跟着放宽")

    def test_scraper_cutoff_uses_the_fetch_window(self):
        import logging

        from jobseeker.config import Config
        from jobseeker.scrapers.base import BaseScraper

        cfg = Config()
        cfg.long_open_days = 90
        cfg.lookback_days = 14
        scraper = BaseScraper(cfg, None, logging.getLogger("t"))
        self.assertGreaterEqual(
            (_dt.date.today() - scraper.cutoff_date()).days, 90,
            "抓取起点应当覆盖 90 天，而不是只覆盖 14 天",
        )


if __name__ == "__main__":
    unittest.main(verbosity=2)


class TestWindowConfigIsWired(unittest.TestCase):
    """The window settings must actually be read from config.json.

    Loading them into the dataclass but not through the parser is a silent
    failure: the JSON said ``long_open_days: 180`` while ``load_config()``
    returned the 90-day default, so widening the file changed nothing.
    """

    def test_long_open_days_is_parsed_from_json(self):
        import json
        import tempfile

        from jobseeker.config import load_config

        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "config.json")
            with open(path, "w", encoding="utf-8") as fh:
                json.dump({"lookback_days": 10, "long_open_days": 200,
                           "retention_days": 260, "sources": {}}, fh)
            cfg = load_config(path)

        self.assertEqual(cfg.lookback_days, 10)
        self.assertEqual(cfg.long_open_days, 200)
        self.assertEqual(cfg.retention_days, 260)
        self.assertGreaterEqual(cfg.fetch_days, 200)

    def test_defaults_are_sane(self):
        from jobseeker.config import Config

        cfg = Config()
        self.assertEqual(cfg.lookback_days, 14)
        self.assertGreater(cfg.long_open_days, cfg.lookback_days,
                           "长期在招窗口必须比新岗位窗口宽")
        self.assertGreaterEqual(cfg.retention_days, cfg.long_open_days,
                                "保留期必须 >= 展示窗口，否则岗位会在显示前被清掉")
