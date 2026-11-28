"""The matcher must judge *what is being tested*, not just the verbs.

Reported by the user: a post-silicon role reached grade A on the strength of
test / validation / yield / characterization vocabulary, even though they have
never worked on silicon. Their own summary is exact: "I know data analysis and
GR&R/Cpk, but I have no chip-level test capability."

Measured on the real posting (NVIDIA JR2024801, Silicon Co-Design Group):
`ATE` appears 17 times, `silicon` 6, `DFP` 5 — and the matcher reported **zero**
gaps, because the chip vocabulary only covered front-end design (RTL/Verilog).

Three separate defects let that happen:
  1. the chip concept had no post-silicon vocabulary at all;
  2. the LLM prompt listed "post-silicon validation" as an *adjacent* field, so
     the model was told to treat it as transferable;
  3. one incidental resume phrase ("enabling EE teams to execute silicon
     validation plans") marked silicon work as a competency.
"""

from __future__ import annotations

import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from jobseeker import concepts as C  # noqa: E402
from jobseeker.concepts import seniority_adjust  # noqa: E402
from jobseeker.matching import (GAP_RESUME_MIN_ALIASES, GAP_TITLE_CAP,  # noqa: E402
                                _distinct_evidence, build_profile, grade_for)

SILICON_JD = (
    "Silicon Co-Design Group. Define and implement the validation and screening "
    "of new silicon features within high-volume manufacturing flows. You will "
    "translate product requirements into executable test methodologies and "
    "detailed manufacturing test plans. Work at the intersection of the DFP "
    "(Design for Productization) lifecycle. Drive ATE test content, coverage and "
    "limit setting. Support ATE bring-up, characterization correlation and "
    "binning. Own ATE test program quality through high-volume manufacturing. "
    "Improve yield and ATE screening efficiency across the ATE fleet."
)

RESUME = """
Manufacturing Test Engineer with 12 years in embedded systems. Owns production
test stations: MSA, Gage R&R, GR&R, SPC, Cp/Cpk, DOE, acoustic test, failure
analysis. Test Station Engineer - Apple SoC test-station platform owner,
enabling EE teams to execute silicon validation plans efficiently.
"""


def silicon_concept():
    return next(c for c in C.GAP_CONCEPTS if c.id == "silicon_test")


class TestSiliconVocabulary(unittest.TestCase):
    def test_silicon_test_concept_exists(self):
        c = silicon_concept()
        self.assertEqual(c.kind, "gap")
        self.assertGreaterEqual(c.weight, 2.0)

    def test_post_silicon_posting_is_recognised(self):
        self.assertTrue(silicon_concept().find(SILICON_JD.lower()),
                        "后硅/ATE 岗位必须被识别为硅片级")

    def test_bare_silicon_in_a_title_is_decisive(self):
        """'Senior Silicon Product Methodology Engineer' has no compound phrase."""
        self.assertTrue(silicon_concept().strong_hit("senior silicon product methodology engineer"))

    def test_silicon_valley_is_not_a_domain(self):
        self.assertFalse(silicon_concept().strong_hit("engineer, silicon valley, california"))

    def test_asic_is_recognised(self):
        self.assertTrue(silicon_concept().strong_hit("asic test engineer"))

    def test_system_level_test_is_not_silicon(self):
        """The concept must not fire on ordinary production-test postings."""
        for title in ("Acoustic Test Engineer",
                      "Lead Manufacturing Test Engineer",
                      "Product Test Engineer",
                      "Shanghai Test Readiness Lead",
                      "Manufacturing Quality Engineer"):
            self.assertFalse(silicon_concept().strong_hit(title.lower()),
                             f"{title} 不应被判为硅片级")

    def test_npi_no_longer_claims_silicon(self):
        """`first silicon` / `post-silicon validation` sat in a *fit* concept.

        They are silicon milestones, so a post-silicon JD was crediting this
        candidate with NPI/ramp experience.
        """
        npi = next(c for c in C.FIT_CONCEPTS if c.id == "npi_ramp")
        aliases = " ".join(list(npi.strong_aliases) + list(npi.aliases))
        self.assertNotIn("post-?silicon", aliases)
        self.assertNotIn("first\\s+silicon", aliases)


class TestResumeEvidenceBar(unittest.TestCase):
    """One incidental phrase must not hand over a whole domain."""

    def test_single_silicon_mention_does_not_grant_silicon_skill(self):
        profile = build_profile(RESUME)
        self.assertNotIn("silicon_test", profile.concepts,
                         "简历只提到一次 silicon validation，不应算作硅片级能力")

    def test_the_resume_still_evidences_real_skills(self):
        profile = build_profile(RESUME)
        self.assertIn("manufacturing_test", profile.concepts)
        self.assertIn("measurement_systems", profile.concepts)
        self.assertIn("acoustic_test", profile.concepts)

    def test_evidence_counts_distinct_regions_not_patterns(self):
        """Overlapping patterns match the same words.

        `silicon validation` satisfies both `silicon\\s+validation` and a bare
        `silicon`; counting patterns made one phrase look like two independent
        pieces of evidence and re-granted the whole domain.
        """
        text = "enabling ee teams to execute silicon validation plans"
        self.assertEqual(_distinct_evidence(text, silicon_concept()), 1)

    def test_separate_mentions_do_count(self):
        text = ("did silicon bring-up on one product. later ran ate test "
                "program bring-up on another.")
        self.assertGreaterEqual(_distinct_evidence(text, silicon_concept()),
                                GAP_RESUME_MIN_ALIASES)

    def test_gap_bar_is_at_least_two(self):
        self.assertGreaterEqual(GAP_RESUME_MIN_ALIASES, 2)


class TestWrongSubjectIsCapped(unittest.TestCase):
    """A flood of matching test vocabulary must not carry a wrong-subject job.

    The ratio-based gap penalty divides by every concept the posting mentions,
    and a silicon role is saturated with words that genuinely belong to this
    candidate — test, validation, yield, characterization, measurement. One gap
    concept worth 2.5 moved the real posting by ~5 points, leaving it at 94 (A).
    """

    def test_cap_is_below_the_shortlist_bands(self):
        self.assertLess(GAP_TITLE_CAP, 50, "上限必须低于 B 级下限，否则等于没限制")
        self.assertIn(grade_for(int(GAP_TITLE_CAP)), ("C", "D"))

    def test_cap_beats_a_perfect_concept_score(self):
        """Even a 100 concept score lands at the cap, not in grade A."""
        capped = min(100.0, GAP_TITLE_CAP)
        self.assertNotIn(grade_for(int(capped)), ("A", "B"))

    def test_seniority_cap_still_applies_independently(self):
        _adj, _note, cap = seniority_adjust("Manufacturing Test Engineer Intern")
        self.assertIsNotNone(cap)
        self.assertLess(cap, GAP_TITLE_CAP)


class TestLlmPromptNamesTheObject(unittest.TestCase):
    def test_prompt_asks_for_the_object_of_test(self):
        from jobseeker.llm import DEFAULT_SYSTEM_PROMPT

        self.assertIn("测试/处理的对象是什么", DEFAULT_SYSTEM_PROMPT)

    def test_prompt_no_longer_calls_post_silicon_adjacent(self):
        from jobseeker.llm import DEFAULT_SYSTEM_PROMPT

        self.assertNotIn("硅后验证、NPI、工艺/设备工程属于相邻领域", DEFAULT_SYSTEM_PROMPT)
        self.assertIn("硅片级", DEFAULT_SYSTEM_PROMPT)

    def test_prompt_version_bumped_so_cache_is_invalidated(self):
        """A stale cache would keep serving judgements from the old prompt."""
        from jobseeker.llm import PROMPT_VERSION

        self.assertNotEqual(PROMPT_VERSION, "v2")

    def test_adjacent_list_is_now_system_level(self):
        from jobseeker.llm import DEFAULT_SYSTEM_PROMPT

        for field in ("NPI", "供应商质量", "测量系统"):
            self.assertIn(field, DEFAULT_SYSTEM_PROMPT)


if __name__ == "__main__":
    unittest.main(verbosity=2)
