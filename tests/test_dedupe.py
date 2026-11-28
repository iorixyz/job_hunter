"""Tests for duplicate collapsing.

Real measurement that motivated this: 13 of 99 stored postings were >95%
identical to another row, plus 4 near-duplicates (17%), and three duplicate
groups sat inside the report's top 15.
"""

from __future__ import annotations

import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from jobseeker.dedupe import dedupe_jobs, duplicate_ids, is_duplicate  # noqa: E402
from jobseeker.models import Job  # noqa: E402

LONG_A = (
    "Meta designs and builds AR/VR products. The manufacturing team owns process "
    "development, station qualification and yield improvement across APAC factories. "
) * 3

LONG_B = (
    "We are hiring a supplier quality engineer to audit contract manufacturers, drive "
    "PPAP and APQP, and improve incoming material quality across the region. "
) * 3


def job(job_id, title, company="Meta", description="", qualifications=""):
    return Job(
        source=company.lower(),
        job_id=job_id,
        title=title,
        company=company,
        description=description,
        qualifications=qualifications,
    )


class TestDedupe(unittest.TestCase):
    def test_identical_postings_are_collapsed(self):
        jobs = [job("1", "Manufacturing Test Engineer", description=LONG_A),
                job("2", "Manufacturing Test Engineer", description=LONG_A)]
        stats = dedupe_jobs(jobs)
        self.assertEqual(stats.groups, 1)
        self.assertEqual(stats.duplicates, 1)
        self.assertEqual(sum(1 for j in jobs if is_duplicate(j)), 1)

    def test_distinct_roles_with_same_title_are_kept(self):
        """Meta really does post two different 'DFX Manufacturing Engineer' reqs."""
        jobs = [job("1", "DFX Manufacturing Engineer", description=LONG_A),
                job("2", "DFX Manufacturing Engineer", description=LONG_B)]
        stats = dedupe_jobs(jobs)
        self.assertEqual(stats.duplicates, 0)
        self.assertFalse(any(is_duplicate(j) for j in jobs))

    def test_same_text_different_company_is_kept(self):
        jobs = [job("1", "Test Engineer", company="Meta", description=LONG_A),
                job("2", "Test Engineer", company="Apple", description=LONG_A)]
        self.assertEqual(dedupe_jobs(jobs).duplicates, 0)

    def test_different_titles_are_never_merged(self):
        jobs = [job("1", "Manufacturing Test Engineer", description=LONG_A),
                job("2", "Supplier Quality Engineer", description=LONG_A)]
        self.assertEqual(dedupe_jobs(jobs).duplicates, 0)

    def test_identical_description_beats_differing_qualifications(self):
        """Meta's two PQE rows: byte-identical description, qualifications differ.

        Comparing description+qualifications together scores them ~0.61 and would
        wrongly keep both, so the description is the primary signal.
        """
        jobs = [
            job("1", "Product Quality Engineer", description=LONG_A,
                qualifications="Minimum qualifications Bachelor's degree in Engineering"),
            job("2", "Product Quality Engineer", description=LONG_A,
                qualifications="Minimum qualifications bachelor's degree in engineering"),
        ]
        self.assertEqual(dedupe_jobs(jobs).duplicates, 1)

    def test_representative_is_the_most_complete(self):
        short = job("1", "Quality Lead", description=LONG_A)
        long = job("2", "Quality Lead", description=LONG_A, qualifications=LONG_B * 2)
        dedupe_jobs([short, long])
        self.assertFalse(is_duplicate(long), "the fuller posting should represent the group")
        self.assertTrue(is_duplicate(short))
        self.assertEqual(duplicate_ids(long), ["1"])

    def test_group_of_five(self):
        jobs = [job(str(i), "Global Sourcing and Supply Manager", company="Apple", description=LONG_A)
                for i in range(5)]
        stats = dedupe_jobs(jobs)
        self.assertEqual(stats.duplicates, 4)
        self.assertEqual(sum(1 for j in jobs if not is_duplicate(j)), 1)

    def test_flags_are_recomputed_each_run(self):
        """A group must re-elect a representative when the old one disappears."""
        first = [job("1", "Quality Lead", description=LONG_A), job("2", "Quality Lead", description=LONG_A)]
        dedupe_jobs(first)
        survivor = first[0] if not is_duplicate(first[0]) else first[1]

        dedupe_jobs([survivor])  # representative delisted, only the copy remains
        self.assertFalse(is_duplicate(survivor))
        self.assertEqual(duplicate_ids(survivor), [])

    def test_threshold_is_configurable(self):
        """A near-identical pair merges at the default threshold but not a strict one."""
        almost = LONG_A + " Additional sentence about APAC travel requirements."
        jobs = [job("1", "Test Engineer", description=LONG_A),
                job("2", "Test Engineer", description=almost)]
        self.assertEqual(dedupe_jobs(jobs, threshold=0.90).duplicates, 1)
        self.assertEqual(dedupe_jobs(jobs, threshold=0.99).duplicates, 0)

    def test_unrelated_text_never_merges(self):
        """difflib is discriminating: unrelated prose scores far below any sane threshold."""
        jobs = [job("1", "Test Engineer", description=LONG_A),
                job("2", "Test Engineer", description=LONG_B)]
        self.assertEqual(dedupe_jobs(jobs).duplicates, 0)

    def test_empty_and_single_inputs(self):
        self.assertEqual(dedupe_jobs([]).duplicates, 0)
        self.assertEqual(dedupe_jobs([job("1", "X", description=LONG_A)]).duplicates, 0)

    def test_missing_description_does_not_crash(self):
        jobs = [job("1", "Test Engineer"), job("2", "Test Engineer")]
        self.assertEqual(dedupe_jobs(jobs).duplicates, 0)


if __name__ == "__main__":
    unittest.main(verbosity=2)
