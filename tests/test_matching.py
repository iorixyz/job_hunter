"""Tests for resume extraction, concept matching, BM25 and the LLM layer.

Run with:  python3 -m unittest discover -s tests -v
"""

from __future__ import annotations

import json
import os
import sys
import tempfile
import threading
import unittest
import zipfile
from http.server import BaseHTTPRequestHandler, HTTPServer

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from jobseeker.bm25 import BM25Index, corpus_text, normalise_scores, tokenize  # noqa: E402
from jobseeker.concepts import concepts_in, seniority_adjust, title_score  # noqa: E402
from jobseeker.llm import JudgeCache, JudgeResult, LLMClient, resume_hash  # noqa: E402
from jobseeker.matching import (  # noqa: E402
    build_profile,
    grade_for,
    is_unjudgeable,
    jd_substance,
    score_jobs,
)
from jobseeker.models import Job  # noqa: E402
from jobseeker.resume import (  # noqa: E402
    ResumeError,
    ensure_resume_text,
    extract_docx_text,
    extract_text,
)

PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
REAL_RESUME = os.path.join(PROJECT_ROOT, "resume", "resume.docx")

RESUME_TEXT = """
TEST CANDIDATE
Synthetic test fixture with 12 years of fictional experience; not a real biography.
Embedded software and manufacturing test automation.
FATP & NPI: Test-station development, qualification and production bring-up.
Station Qualification: Instrument calibration, Golden Unit correlation, GR&R, SPC, Cp/Cpk.
Acoustic Testing: Frequency Response, THD, Rub & Buzz, Rstech systems.
Failure & Data Analysis: DOE, root-cause analysis, board diagnostics and FPY yield analysis.
Test Automation: Python, C/C++, C#, Shell/Bash, VISA, HID, MES, Embedded Linux and ARM.
"""


def make_job(title: str, description: str = "", qualifications: str = "", source: str = "test") -> Job:
    return Job(source=source, job_id=title[:24], title=title, description=description, qualifications=qualifications)


# ==========================================================================
# Resume extraction
# ==========================================================================


class TestResumeExtraction(unittest.TestCase):
    def test_extracts_text_from_docx_without_python_docx(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "r.docx")
            document = (
                '<?xml version="1.0"?>'
                '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
                "<w:body>"
                "<w:p><w:r><w:t>Test Candidate</w:t></w:r></w:p>"
                "<w:p><w:r><w:t>FATP manufacturing test</w:t></w:r></w:p>"
                "</w:body></w:document>"
            )
            with zipfile.ZipFile(path, "w") as archive:
                archive.writestr("word/document.xml", document)
            text = extract_docx_text(path)
            self.assertIn("Test Candidate", text)
            self.assertIn("FATP manufacturing test", text)

    def test_rejects_invalid_docx(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "bad.docx")
            with open(path, "wb") as fh:
                fh.write(b"not a zip")
            with self.assertRaises(ResumeError):
                extract_docx_text(path)

    def test_ensure_resume_text_caches(self):
        with tempfile.TemporaryDirectory() as tmp:
            text_path = os.path.join(tmp, "resume.txt")
            source = os.path.join(tmp, "r.txt")
            with open(source, "w", encoding="utf-8") as fh:
                fh.write("FATP manufacturing test engineer")
            first = ensure_resume_text(text_path, source)
            self.assertTrue(os.path.exists(text_path))
            self.assertEqual(first, ensure_resume_text(text_path, source))

    def test_missing_resume_returns_none(self):
        with tempfile.TemporaryDirectory() as tmp:
            self.assertIsNone(
                ensure_resume_text(os.path.join(tmp, "no.txt"), os.path.join(tmp, "no.docx"))
            )

    def test_real_resume_parses(self):
        if not os.path.exists(REAL_RESUME):
            self.skipTest("resume/resume.docx 不存在")
        self.assertIn("TEST CANDIDATE", extract_text(REAL_RESUME).upper())


# ==========================================================================
# Concept detection
# ==========================================================================


class TestConceptDetection(unittest.TestCase):
    def test_synonyms_collapse_to_one_concept(self):
        """FATP (Amazon) and DFX (Meta) must light up the same concept."""
        for text in ("we run fatp lines", "dfx engineer for new products", "manufacturing test engineer"):
            names = {c.id for c in concepts_in(text)}
            self.assertIn("manufacturing_test", names, msg=text)

    def test_software_test_plan_is_not_manufacturing_test(self):
        """A software JD saying 'execute test plans' must not count."""
        text = "design experiments, execute test plans, and build models that isolate bottlenecks"
        self.assertNotIn("manufacturing_test", {c.id for c in concepts_in(text)})

    def test_test_engineer_title_does_count(self):
        self.assertIn("manufacturing_test", {c.id for c in concepts_in("senior test engineer")})

    def test_measurement_synonyms(self):
        for text in ("gage r&r study", "msa and spc", "process capability cpk"):
            self.assertIn("measurement_systems", {c.id for c in concepts_in(text)}, msg=text)

    def test_false_friend_swift(self):
        """'swift' as an adjective must not imply mobile development."""
        text = "provide swift and effective responses to production issues"
        self.assertNotIn("frontend_mobile", {c.id for c in concepts_in(text)})

    def test_false_friend_gage_inside_engage(self):
        """'engage' contains 'gage'; a word boundary is required."""
        self.assertNotIn("measurement_systems", {c.id for c in concepts_in("engage rate analysis")})

    def test_false_friend_rub_inside_ruby(self):
        self.assertNotIn("acoustic_test", {c.id for c in concepts_in("experience with ruby on rails")})

    def test_ate_is_case_sensitive(self):
        self.assertIn("manufacturing_test", {c.id for c in concepts_in("experience with ATE platforms")})
        # the English word "ate" must not trigger it
        self.assertNotIn("manufacturing_test", {c.id for c in concepts_in("the team ate lunch together")})

    def test_pvt_false_friend(self):
        """NVIDIA's 'PVT corners' is process/voltage/temperature, not production validation test."""
        self.assertNotIn("npi_ramp", {c.id for c in concepts_in("characterization across pvt corners")})

    def test_gap_concepts_detected(self):
        text = "machine learning and deep learning with pytorch; deploy with kubernetes and docker"
        names = {c.id for c in concepts_in(text)}
        self.assertIn("ai_ml", names)
        self.assertIn("cloud_backend", names)


class TestTitleScoring(unittest.TestCase):
    def test_manufacturing_titles_score_high(self):
        for title in ("Manufacturing Test Engineer", "Supplier Quality Engineer",
                      "Manufacturing Design Engineer", "Senior Silicon Validation Engineer"):
            score, _ = title_score(title)
            self.assertGreaterEqual(score, 0.8, msg=title)

    def test_sales_titles_penalised(self):
        score, penalty = title_score("Account Executive, Retail Sales")
        self.assertGreater(penalty, 0)
        self.assertLessEqual(score, 0.15)

    def test_intern_penalty_carries_a_hard_cap(self):
        """An additive penalty alone could not keep intern roles out of grade A.

        A real posting scored 94 before the -22 adjustment and still landed at 72
        (grade A) with its own explanation reading "实习/初级岗位，与候选人的资历级别不匹配".
        The cap is what actually enforces the level mismatch.
        """
        adjustment, note, cap = seniority_adjust("Manufacturing Test Engineer Intern - 2027")
        self.assertLess(adjustment, 0)
        self.assertIn("不匹配", note)
        self.assertIsNotNone(cap, "实习岗位应当有分数上限")
        self.assertLess(cap, 30, "上限必须落在 D 级，否则等于没限制")

    def test_fresh_graduate_is_recognised(self):
        """`fresh graduate` was missing from the patterns entirely."""
        for title in ("Staff Mechanical Engineer (Fresh Graduates) - ATE",
                      "Fresh Graduate Engineer",
                      "Recent Graduate - Test Engineer",
                      "2027 应届生 测试工程师"):
            _, _, cap = seniority_adjust(title)
            self.assertIsNotNone(cap, f"{title!r} 应被识别为应届/实习岗位")

    def test_senior_role_bonus_has_no_cap(self):
        adjustment, _, cap = seniority_adjust("Senior Manufacturing Test Engineer")
        self.assertGreater(adjustment, 0)
        self.assertIsNone(cap, "资深岗位不应被设上限")

    def test_truncated_and_chinese_campus_titles(self):
        """「New College Grad」少了 uate、「（2027校招）」不带「应届」—— 都是真实标题。

        漏掉它们时，一个 NVIDIA 校招岗拿到 30/C，等于让模型去做门槛该做的事。
        """
        for title in ("SCG ArchDesign Engineer - New College Grad 2027",
                      "Applications Engineer 应用工程师-光刻方向（2027校招）"):
            _, _, cap = seniority_adjust(title)
            self.assertIsNotNone(cap, f"{title!r} 应被识别为校招岗位")

    def test_neutral_title_has_no_cap(self):
        adjustment, note, cap = seniority_adjust("Acoustic Test Engineer")
        self.assertEqual(adjustment, 0.0)
        self.assertEqual(note, "")
        self.assertIsNone(cap)

    def test_cap_actually_bounds_the_final_score(self):
        """End-to-end: a strong-text intern posting must not reach grade A."""
        from jobseeker.matching import GRADE_BANDS

        adjustment, note, cap = seniority_adjust("Circuit Validation Engineer Intern - 2027")
        concept, bm25 = 94.0, 90.0
        final = concept + (bm25 - 50.0) * 0.20
        self.assertGreater(final, 70, "未加限制时确实会到 A 级（说明这个 bug 是真实的）")
        capped = min(final, cap)
        self.assertLess(capped, 30)
        grade = next(g for threshold, g in GRADE_BANDS if capped >= threshold)
        self.assertNotIn(grade, ("A", "B"), "加限制后不应再是 A/B 级")


# ==========================================================================
# BM25
# ==========================================================================


class TestBM25(unittest.TestCase):
    def test_tokenizer_keeps_tech_tokens(self):
        tokens = tokenize("C++ and C# with .NET, Python 3, node.js")
        self.assertIn("c++", tokens)
        self.assertIn("python", tokens)
        self.assertIn("node.js", tokens)

    def test_relevant_document_scores_higher(self):
        docs = [
            "manufacturing test engineer responsible for fatp test station qualification and gr&r",
            "marketing manager to drive brand campaigns and social media growth",
            "software engineer building distributed microservices in kubernetes",
        ]
        index = BM25Index(docs)
        scores = index.score_all("fatp test station qualification gr&r manufacturing test")
        self.assertGreater(scores[0], scores[1])
        self.assertGreater(scores[0], scores[2])

    def test_normalisation_is_bounded_and_spreads(self):
        scores = normalise_scores([float(i) for i in range(1, 51)])
        self.assertTrue(all(0.0 <= s <= 100.0 for s in scores))
        self.assertEqual(scores, sorted(scores))
        self.assertGreater(scores[-1], scores[0])
        # The 5th/95th percentile anchors keep the extremes off the rails.
        self.assertEqual(scores[0], 0.0)
        self.assertEqual(scores[-1], 100.0)

    def test_normalisation_handles_tiny_samples(self):
        self.assertEqual(normalise_scores([]), [])
        self.assertEqual(len(normalise_scores([7.0])), 1)

    def test_normalisation_does_not_clamp_most_documents(self):
        """With a realistic corpus only the very top should hit 100."""
        scores = normalise_scores([float(i) for i in range(1, 121)])
        self.assertLess(sum(1 for s in scores if s >= 100.0), 10)

    def test_empty_corpus_is_safe(self):
        index = BM25Index([])
        self.assertEqual(index.score_all("anything"), [])

    def test_corpus_text_repeats_title(self):
        text = corpus_text("Test Engineer", "body", "", "")
        self.assertGreaterEqual(text.count("Test Engineer"), 2)


# ==========================================================================
# LLM layer
# ==========================================================================


class _MockHandler(BaseHTTPRequestHandler):
    """Minimal OpenAI-compatible endpoint for exercising the request path."""

    reply: dict = {}
    status = 200
    seen: list = []

    def do_POST(self):  # noqa: N802
        length = int(self.headers.get("Content-Length", 0))
        body = self.rfile.read(length).decode("utf-8")
        type(self).seen.append({"path": self.path, "headers": dict(self.headers), "body": body})
        payload = json.dumps(type(self).reply).encode("utf-8")
        self.send_response(type(self).status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

    def log_message(self, *args):  # silence the test server
        return


class _LLMConfig:
    enabled = True
    provider = "openai"
    model = "test-model"
    base_url = ""
    api_key_env = "TEST_JOBSEEKER_KEY"
    api_key_file = ""
    top_n = 5
    timeout = 10
    max_tokens = 200
    max_chars = 1000
    max_resume_chars = 1000
    json_mode = True
    system_prompt = "Legacy scalar contract for HTTP transport tests."
    cache_path = ""


class TestLLMParsing(unittest.TestCase):
    def test_parses_plain_json(self):
        result = LLMClient._parse('{"score": 82, "grade": "A", "matched": ["FATP"], "missing": ["ML"], "reason": "对口"}')
        self.assertIsNotNone(result)
        self.assertEqual((result.score, result.grade), (82, "A"))
        self.assertEqual(result.matched, ["FATP"])

    def test_parses_fenced_json(self):
        result = LLMClient._parse('说明如下：\n```json\n{"score": 55, "grade": "B"}\n```\n完毕')
        self.assertIsNotNone(result)
        self.assertEqual(result.score, 55)

    def test_grade_derived_when_missing_or_wrong(self):
        self.assertEqual(LLMClient._parse('{"score": 75}').grade, "A")
        self.assertEqual(LLMClient._parse('{"score": 20, "grade": "Z"}').grade, "D")

    def test_score_is_clamped(self):
        self.assertEqual(LLMClient._parse('{"score": 999}').score, 100)
        self.assertEqual(LLMClient._parse('{"score": -5}').score, 0)

    def test_garbage_returns_none(self):
        for bad in ("", "not json at all", '{"no_score": 1}', "[]"):
            self.assertIsNone(LLMClient._parse(bad), msg=bad)

    def test_chinese_list_separators(self):
        result = LLMClient._parse('{"score": 60, "matched": "FATP、GR&R；SPC"}')
        self.assertEqual(result.matched, ["FATP", "GR&R", "SPC"])


class TestLLMClient(unittest.TestCase):
    def setUp(self):
        _MockHandler.seen = []
        _MockHandler.status = 200
        self.server = HTTPServer(("127.0.0.1", 0), _MockHandler)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.base = f"http://127.0.0.1:{self.server.server_port}"
        os.environ["TEST_JOBSEEKER_KEY"] = "test-key-123"

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        os.environ.pop("TEST_JOBSEEKER_KEY", None)

    def _client(self, **overrides):
        cfg = _LLMConfig()
        cfg.base_url = self.base
        for key, value in overrides.items():
            setattr(cfg, key, value)
        return LLMClient(cfg)

    def test_successful_judge_sends_resume_and_job(self):
        _MockHandler.reply = {
            "choices": [{"message": {"content": '{"score": 88, "grade": "A", "matched": ["FATP"], "missing": [], "reason": "高度对口"}'}}]
        }
        client = self._client()
        self.assertTrue(client.available)
        job = make_job("Manufacturing Test Engineer", "Own FATP test station qualification and GR&R.")
        result = client.judge(job, RESUME_TEXT)
        self.assertEqual(result.score, 88)
        self.assertEqual(result.grade, "A")
        self.assertEqual(client.calls, 1)
        self.assertEqual(client.failures, 0)

        sent = json.loads(_MockHandler.seen[0]["body"])
        self.assertEqual(_MockHandler.seen[0]["path"], "/chat/completions")
        self.assertEqual(_MockHandler.seen[0]["headers"].get("Authorization"), "Bearer test-key-123")
        self.assertIn("Manufacturing Test Engineer", sent["messages"][1]["content"])
        self.assertIn("TEST CANDIDATE", sent["messages"][1]["content"])
        self.assertEqual(sent["model"], "test-model")

    def test_http_error_is_swallowed(self):
        _MockHandler.status = 500
        _MockHandler.reply = {"error": "boom"}
        client = self._client()
        self.assertIsNone(client.judge(make_job("X", "y"), RESUME_TEXT))
        self.assertEqual(client.failures, 1)
        self.assertEqual(client.calls, 0)

    def test_unparseable_reply_returns_none(self):
        _MockHandler.reply = {"choices": [{"message": {"content": "I cannot answer that."}}]}
        client = self._client()
        self.assertIsNone(client.judge(make_job("X", "y"), RESUME_TEXT))

    def test_missing_key_marks_unavailable(self):
        os.environ.pop("TEST_JOBSEEKER_KEY", None)
        client = self._client()
        self.assertFalse(client.available)
        self.assertIn("API key", client.unavailable_reason())

    def test_disabled_config_marks_unavailable(self):
        client = self._client(enabled=False)
        self.assertFalse(client.available)

    def test_anthropic_provider_shape(self):
        _MockHandler.reply = {"content": [{"type": "text", "text": '{"score": 61}'}]}
        client = self._client(provider="anthropic", model="claude-x")
        result = client.judge(make_job("Test Engineer", "FATP"), RESUME_TEXT)
        self.assertEqual(result.score, 61)
        self.assertEqual(_MockHandler.seen[0]["path"], "/v1/messages")
        # urllib title-cases header names; HTTP headers are case-insensitive.
        sent_headers = {k.lower() for k in _MockHandler.seen[0]["headers"]}
        self.assertIn("x-api-key", sent_headers)
        self.assertIn("anthropic-version", sent_headers)


class TestJudgeCache(unittest.TestCase):
    def test_key_changes_with_jd_and_resume(self):
        job = make_job("Test Engineer", "FATP")
        base = JudgeCache.key("hash-a", job)
        self.assertEqual(base, JudgeCache.key("hash-a", job))
        self.assertNotEqual(base, JudgeCache.key("hash-b", job))

        other = make_job("Test Engineer", "FATP plus more detail")
        self.assertNotEqual(base, JudgeCache.key("hash-a", other))

    def test_key_changes_with_prompt_version(self):
        """Editing the prompt must invalidate cached verdicts."""
        job = make_job("Test Engineer", "FATP")
        self.assertNotEqual(
            JudgeCache.key("hash-a", job, "v1"),
            JudgeCache.key("hash-a", job, "v2"),
        )

    def test_round_trip(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "cache.json")
            cache = JudgeCache(path)
            cache.put("k1", JudgeResult(score=77, grade="A", matched=["x"], missing=["y"], reason="r"))
            cache.save()

            reloaded = JudgeCache(path)
            got = reloaded.get("k1")
            self.assertIsNotNone(got)
            self.assertEqual((got.score, got.grade), (77, "A"))
            self.assertIsNone(reloaded.get("missing"))

    def test_corrupt_cache_is_rebuilt(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "cache.json")
            with open(path, "w", encoding="utf-8") as fh:
                fh.write("{broken")
            self.assertEqual(JudgeCache(path).entries, {})


# ==========================================================================
# Orchestration
# ==========================================================================


class TestScoringPipeline(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.profile = build_profile(RESUME_TEXT)

    def test_profile_captures_core_directions(self):
        self.assertEqual(self.profile.years, 12)
        for expected in ("manufacturing_test", "measurement_systems", "acoustic_test", "test_automation"):
            self.assertIn(expected, self.profile.concepts)

    def test_manufacturing_role_scores_high(self):
        jobs = [make_job(
            "Manufacturing Test Engineer",
            "Own FATP test station development and qualification. Test automation in Python, "
            "yield improvement, failure analysis, GR&R, SPC and Cp/Cpk. Acoustic test station bring-up.",
        )]
        stats = score_jobs(jobs, self.profile)
        self.assertEqual(stats.scored, 1)
        self.assertGreaterEqual(jobs[0].match_score, 50, jobs[0].match_reason)
        self.assertLessEqual(jobs[0].match_score, 68)
        self.assertEqual(jobs[0].match_grade, "B")
        self.assertEqual(jobs[0].match_source, "offline")
        self.assertTrue(jobs[0].matched_skills)

    def test_sales_role_scores_low(self):
        jobs = [make_job(
            "Account Executive, Retail Sales",
            "Own a revenue quota, business development, marketing campaigns and brand messaging.",
        )]
        score_jobs(jobs, self.profile)
        self.assertLess(jobs[0].match_score, 30, jobs[0].match_reason)

    def test_relevant_beats_irrelevant_in_same_batch(self):
        jobs = [
            make_job("Test Engineer", "FATP manufacturing test, test station qualification, GR&R, SPC, Python"),
            make_job("Sales Manager", "revenue quota, business development, marketing campaigns"),
            make_job("Machine Learning Engineer", "deep learning with pytorch, kubernetes, docker, aws"),
        ]
        score_jobs(jobs, self.profile)
        self.assertGreater(jobs[0].match_score, jobs[1].match_score)
        self.assertGreater(jobs[0].match_score, jobs[2].match_score)

    def test_gap_concepts_are_reported(self):
        jobs = [make_job("ML Engineer", "deep learning and machine learning with pytorch. Deploy on kubernetes and docker.")]
        score_jobs(jobs, self.profile)
        self.assertTrue(jobs[0].match_gaps)

    def test_bm25_layer_contributes(self):
        jobs = [make_job(f"Role {i}", "generic text about things") for i in range(8)]
        jobs.append(make_job("Test Engineer", "FATP test station qualification GR&R SPC yield"))
        stats = score_jobs(jobs, self.profile)
        self.assertEqual(stats.bm25_docs, len(jobs))
        self.assertGreater(jobs[-1].match_bm25_score, 0)

    def test_llm_verdict_is_blended_into_one_score(self):
        """细化分不再覆盖粗筛分：最终分 = alpha*细化 + (1-alpha)*粗筛。

        覆盖式装配的实测后果：35 条被判定的岗位平均比离线分低 47 分，于是
        "有没有被 AI 看过"决定了排名，而不是"有多对口"。
        """
        class FakeLLM:
            available = True

            class cfg:
                model = "fake"
                blend_alpha = 0.7

            def judge(self, job, resume_text):
                return JudgeResult(score=91, grade="A", matched=["LLM命中"], missing=[], reason="模型判断")

        jobs = [make_job("Manufacturing Test Engineer", "FATP test station, GR&R, SPC")]
        stats = score_jobs(jobs, self.profile, llm_client=FakeLLM())
        self.assertTrue(stats.llm_enabled)
        self.assertEqual(stats.llm_judged, 1)
        job = jobs[0]
        self.assertEqual(job.match_ai_score, 91)
        self.assertTrue(job.match_stage1_score, "粗筛分应当被保留下来")
        expected = round(0.7 * 91 + 0.3 * job.match_stage1_score)
        self.assertEqual(job.match_score, expected)
        self.assertEqual(job.match_source, "llm")
        self.assertEqual(job.matched_skills, ["LLM命中"])
        self.assertIn("细化 91", job.match_reason)

    def test_llm_phase_respects_its_time_budget(self):
        """A suspended run must not keep spending the budget across wake windows."""
        import time as _time

        class SlowLLM:
            available = True

            class cfg:
                top_n = 10
                model = "slow"
                total_deadline = 1        # one second

            def judge(self, job, resume_text):
                _time.sleep(0.6)
                return JudgeResult(score=90, grade="A", matched=[], missing=[], reason="slow")

        jobs = [make_job(f"Test Engineer {i}", "FATP test station, GR&R, SPC, Python") for i in range(10)]
        stats = score_jobs(jobs, self.profile, llm_client=SlowLLM())
        self.assertTrue(stats.llm_enabled)
        self.assertLess(stats.llm_judged, 10, "should stop before judging everything")
        self.assertIn("时间预算", stats.llm_note)

    def test_llm_failure_keeps_offline_score(self):
        class BrokenLLM:
            available = True

            class cfg:
                top_n = 5
                model = "broken"

            def judge(self, job, resume_text):
                return None

        jobs = [make_job("Manufacturing Test Engineer", "FATP test station, GR&R, SPC")]
        stats = score_jobs(jobs, self.profile, llm_client=BrokenLLM())
        self.assertEqual(stats.llm_failed, 1)
        self.assertEqual(jobs[0].match_source, "offline")
        self.assertGreater(jobs[0].match_score, 0)

    def test_no_profile_is_a_noop(self):
        job = make_job("Test Engineer", "FATP")
        self.assertEqual(score_jobs([job], None).scored, 0)
        self.assertEqual(job.match_grade, "")

    def test_acquiring_a_gap_skill_improves_the_score(self):
        """A gap concept must stop penalising once the resume evidences it.

        Otherwise the taxonomy would hard-code the candidate's gaps forever and
        the score could never reflect a genuinely acquired skill.
        """
        body = ("Mechanical supplier quality for CNC machining, injection molding and die casting. "
                "GD&T and tolerance stack-up analysis, CMM measurement, APQP/PPAP, ISO 9001 audits.")
        before = make_job("Supplier Quality Engineer", body)
        score_jobs([before], self.profile)

        enriched = build_profile(RESUME_TEXT + """
        Mechanical and quality systems: CNC machining, injection molding and die casting,
        GD&T and tolerance stack-up analysis, CMM measurement, APQP/PPAP, ISO 9001 audits.
        """)
        after = make_job("Supplier Quality Engineer", body)
        score_jobs([after], enriched)

        self.assertGreater(after.match_score, before.match_score)
        self.assertTrue(any(g.endswith("（已具备）") for g in after.match_gaps))

    def test_scores_are_bounded(self):
        jobs = [
            make_job("Manufacturing Test Engineer", "FATP " * 40),
            make_job("Deep Learning Intern", "machine learning " * 40),
        ]
        score_jobs(jobs, self.profile)
        for job in jobs:
            self.assertGreaterEqual(job.match_score, 0)
            self.assertLessEqual(job.match_score, 100)
            self.assertIn(job.match_grade, ("A", "B", "C", "D"))

    def test_grade_bands(self):
        self.assertEqual(grade_for(75), "A")
        self.assertEqual(grade_for(55), "B")
        self.assertEqual(grade_for(35), "C")
        self.assertEqual(grade_for(10), "D")


class TestThinJdGuard(unittest.TestCase):
    """An empty JD must never score well, whatever the scoring layer says."""

    @classmethod
    def setUpClass(cls):
        cls.profile = build_profile(RESUME_TEXT)

    BOILERPLATE = (
        "Imagine what you could do here. At Apple, great ideas have a way to become "
        "great products, services, or customer experiences very quickly. Bring passion "
        "and dedication to your job and there's no telling what you could accomplish."
    )

    def test_substance_ignores_boilerplate(self):
        job = make_job("Quality Lead", self.BOILERPLATE)
        self.assertLess(jd_substance(job), 50)

    def test_substance_counts_real_content(self):
        job = make_job("Test Engineer", self.BOILERPLATE + " Own FATP test station qualification, GR&R, SPC and yield analysis." * 5)
        self.assertGreater(jd_substance(job), 300)

    def test_boilerplate_only_jd_is_capped(self):
        class GenerousLLM:
            available = True

            class cfg:
                top_n = 5
                model = "generous"

            def judge(self, job, resume_text):
                return JudgeResult(score=88, grade="A", matched=["x"], missing=[], reason="听起来相关")

        class ForcedLLM(GenerousLLM):
            class cfg:
                model = "generous"
                fresh_floor = 0        # 强制送判，本测试只关心「不可判断就得压分」

        job = make_job("Quality Lead", self.BOILERPLATE)
        stats = score_jobs([job], self.profile, llm_client=ForcedLLM())
        self.assertEqual(stats.llm_judged, 0, "空 JD 不应消耗模型调用")
        self.assertLessEqual(job.match_score, 45)
        self.assertIn("JD 无可判断的实质内容", job.match_reason)

    def test_substantive_jd_is_not_capped(self):
        class GenerousLLM:
            available = True

            class cfg:
                top_n = 5
                model = "generous"

            def judge(self, job, resume_text):
                return JudgeResult(score=88, grade="A", matched=["x"], missing=[], reason="对口")

        job = make_job(
            "Manufacturing Test Engineer",
            "Own FATP test station development and qualification. "
            "Drive GR&R, SPC, Cp/Cpk, DOE and yield improvement. "
            "Build Python test automation and perform failure analysis.",
        )
        score_jobs([job], self.profile, llm_client=GenerousLLM())
        self.assertGreaterEqual(job.match_score, 60, job.match_reason)
        self.assertEqual(job.match_ai_score, 88)
        self.assertNotIn("JD 无可判断的实质内容", job.match_reason)


class TestTwoStageFunnel(unittest.TestCase):
    """粗筛（门槛 + 校准）与细化（LLM）的分工。"""

    @classmethod
    def setUpClass(cls):
        cls.profile = build_profile(RESUME_TEXT)

    # ---------------------------------------------------------------- gates
    def test_sales_role_is_gated_to_zero(self):
        """销售类岗位不该"扣点分"，而是直接出局、不再继续打分。"""
        from jobseeker.matching import GATE_ZERO, gate_for
        from jobseeker.models import Job

        job = Job(source="test", job_id="sales", title="Account Executive, Retail Sales")
        gate = gate_for(job, self.profile)
        self.assertIsNotNone(gate)
        self.assertEqual(gate.cap, GATE_ZERO)
        self.assertIn("非工程", gate.reason)

    def test_intern_role_is_gated_to_zero(self):
        from jobseeker.matching import GATE_ZERO, gate_for
        from jobseeker.models import Job

        job = Job(source="test", job_id="intern", title="Manufacturing Test Engineer Intern")
        gate = gate_for(job, self.profile)
        self.assertIsNotNone(gate)
        self.assertEqual(gate.cap, GATE_ZERO)

    def test_program_manager_is_not_gated(self):
        """偏离主线不等于出局：program/product manager 只是相邻岗位。"""
        from jobseeker.matching import gate_for
        from jobseeker.models import Job

        job = Job(source="test", job_id="pm", title="Manufacturing Program Manager")
        self.assertIsNone(gate_for(job, self.profile))

    def test_gated_job_never_reaches_the_llm(self):
        class RecordingLLM:
            available = True
            calls = []

            class cfg:
                model = "recording"

            def judge(self, job, resume_text):
                type(self).calls.append(job.title)
                return JudgeResult(score=90, grade="A", reason="不该被调用")

        jobs = [make_job("Account Executive, Retail Sales", "revenue quota, marketing campaigns")]
        stats = score_jobs(jobs, self.profile, llm_client=RecordingLLM())
        self.assertEqual(RecordingLLM.calls, [], "门槛出局的岗位不应消耗一次细化")
        self.assertEqual(stats.llm_judged, 0)
        self.assertEqual(stats.llm_gated, 1)
        self.assertEqual(jobs[0].match_score, 0)
        self.assertIn("非工程", jobs[0].match_reason)

    # ---------------------------------------------------------- calibration
    def test_calibration_is_monotone_and_leaves_room_for_stage_two(self):
        from jobseeker.matching import calibrate

        values = [calibrate(x) for x in range(0, 101, 5)]
        self.assertEqual(values, sorted(values), "校准必须单调")
        self.assertLess(calibrate(100), 70, "词面证据满分也不该自己拿到 A")
        self.assertEqual(calibrate(0), 0.0)
        # 头部不能饱和：100 分和 90 分仍然要分得开
        self.assertGreater(calibrate(100) - calibrate(90), 3)

    def test_unrefined_job_cannot_reach_grade_a(self):
        """没被细化过的岗位最高只能到 B —— A 必须由模型认可。"""
        import datetime as _dt

        from jobseeker.models import Job, utc_now

        old_seen = (utc_now() - _dt.timedelta(days=30)).isoformat()
        jobs = [Job(
            source="test", job_id="strong", title="Manufacturing Test Engineer",
            description="FATP test station development and qualification. " * 12,
            first_seen=old_seen,
        )]

        class NoopLLM:
            available = True

            class cfg:
                model = "noop"
                stage_min_score = 101      # 没有任何岗位达标
                new_job_days = 2

            def judge(self, job, resume_text):  # pragma: no cover - never called
                raise AssertionError("不应被调用")

        stats = score_jobs(jobs, self.profile, llm_client=NoopLLM())
        self.assertEqual(stats.llm_shortlist, 0, "老岗位达标不了就不该送判")
        self.assertEqual(stats.llm_judged, 0)
        self.assertLess(jobs[0].match_score, 70, "未细化的岗位不该拿到 A")
        self.assertLessEqual(jobs[0].match_score, 68,
                             "MTE职责召回可以提高排队优先级，但仍不能成为已复核高分")

    # -------------------------------------------------------------- funnel
    def test_old_job_below_threshold_is_not_refined(self):
        from jobseeker.matching import calibrate
        from jobseeker.models import Job, utc_now
        import datetime as _dt

        old = (utc_now() - _dt.timedelta(days=30)).isoformat()
        job = Job(source="test", job_id="old", title="Generic Office Coordinator",
                  description="administer the office supplies and the meeting room calendar",
                  first_seen=old)

        class CountingLLM:
            available = True
            calls = 0

            class cfg:
                model = "counting"
                stage_min_score = 45
                new_job_days = 2

            def judge(self, job, resume_text):
                type(self).calls += 1
                return JudgeResult(score=10, grade="D", reason="不相关")

        stats = score_jobs([job], self.profile, llm_client=CountingLLM())
        self.assertEqual(CountingLLM.calls, 0, "老岗位粗筛不达标就不该送判")
        self.assertEqual(stats.llm_shortlist, 0)
        self.assertGreaterEqual(job.match_stage1_score, 0)
        self.assertLess(job.match_stage1_score, 45)

    def test_new_job_is_refined_even_below_threshold(self):
        """新岗位绕开阈值：粗筛是召回筛，它最可能看漏的就是没见过的岗位。"""
        from jobseeker.models import Job, utc_now

        job = Job(source="test", job_id="fresh", title="Manufacturing Test Engineer",
                  description="FATP test station qualification, GR&R, SPC and yield analysis",
                  first_seen=utc_now().isoformat())

        class CountingLLM:
            available = True
            calls = 0

            class cfg:
                model = "counting"
                stage_min_score = 45
                new_job_days = 2

            def judge(self, job, resume_text):
                type(self).calls += 1
                return JudgeResult(score=10, grade="D", reason="不相关")

        stats = score_jobs([job], self.profile, llm_client=CountingLLM())
        self.assertEqual(CountingLLM.calls, 1)
        self.assertEqual(stats.llm_shortlist, 1)

    def test_hopeless_new_job_does_not_take_a_slot(self):
        """新岗位豁免有下限：粗筛 0 分的新岗不该占掉一条细化预算。

        真实事故：导入 TE（240 个岗位）后所有岗位都算"新"，120 条预算被它们
        占满，Apple/Dyson 那批粗筛 68 分的岗位一条都没判到，A 档直接空了。
        """
        from jobseeker.models import Job, utc_now

        class CountingLLM:
            available = True
            calls = 0

            class cfg:
                model = "counting"
                stage_min_score = 45
                new_job_days = 2
                fresh_floor = 25

            def judge(self, job, resume_text):
                type(self).calls += 1
                return JudgeResult(score=10, grade="D", reason="不相关")

        job = Job(source="test", job_id="hopeless", title="Office Supplies Coordinator",
                  description="administer the office supplies and meeting room calendar",
                  first_seen=utc_now().isoformat())
        stats = score_jobs([job], self.profile, llm_client=CountingLLM())
        self.assertEqual(CountingLLM.calls, 0)
        self.assertEqual(stats.llm_shortlist, 0)

    def test_judgment_budget_caps_a_busy_day(self):
        class CountingLLM:
            available = True
            calls = 0

            class cfg:
                model = "counting"
                stage_min_score = 0
                max_judgments = 3

            def judge(self, job, resume_text):
                type(self).calls += 1
                return JudgeResult(score=50, grade="B", reason="一般")

        jobs = [make_job(f"Test Engineer {i}", "FATP test station, GR&R, SPC") for i in range(10)]
        stats = score_jobs(jobs, self.profile, llm_client=CountingLLM())
        self.assertEqual(stats.llm_shortlist, 3)
        self.assertEqual(CountingLLM.calls, 3)

    def test_without_llm_the_coarse_score_uses_the_same_scale(self):
        """模型未启用时仍按统一刻度粗筛，不能把词面原始分当最终判断。"""
        from jobseeker.matching import calibrate

        jobs = [make_job(
            "Manufacturing Test Engineer",
            "FATP test station development and qualification. " * 12,
        )]
        score_jobs(jobs, self.profile)
        from jobseeker.role_fit import screening_score, route_job
        expected = screening_score(calibrate(jobs[0].match_resume_score), route_job(jobs[0]), self.profile)
        self.assertEqual(jobs[0].match_stage1_score, round(expected))
        self.assertEqual(jobs[0].match_score, jobs[0].match_stage1_score)
        self.assertLessEqual(jobs[0].match_score, 68)
        self.assertIn("待模型／人工复核", jobs[0].match_label)


if __name__ == "__main__":
    unittest.main(verbosity=2)
