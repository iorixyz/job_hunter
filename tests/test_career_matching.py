"""Regressions using public job snippets and fictional preferences."""
import copy
import json
import logging
import os
from pathlib import Path
import tempfile
import unittest

from jobseeker.config import Config, LLMConfig
from jobseeker.decision import assess_jobs
from jobseeker.llm import JudgeCache, JudgeResult, LLMClient, PROMPT_VERSION
from jobseeker.matching import build_profile, score_jobs
from jobseeker.models import Job, utc_now
from jobseeker.pipeline import Pipeline
from jobseeker.report import _job_payload
from jobseeker.resume import ensure_resume_text
from jobseeker.store import JobStore, MergeStats

BODY = "Own FATP test station qualification, GR&R, SPC and Cp/Cpk. Develop Python instrument control and test automation."
PROFILE = build_profile("12 years in software; two years in manufacturing test, FATP test station qualification, GR&R, SPC, Cp/Cpk, Python instrument control and test automation.")


class FakeLLM:
    available = True
    cfg = LLMConfig(enabled=True, stage_min_score=0, fresh_floor=0, max_judgments=1)

    def __init__(self, score=80):
        self.score = score
        self.calls = []

    def judge(self, job, resume_text):
        self.calls.append(job.key)
        return JudgeResult(score=self.score, grade="A", reason="测试判断")


class CareerMatchingTests(unittest.TestCase):
    def job(self, identifier="1", **kw):
        fields = dict(source="test", job_id=identifier, title="Manufacturing Test Engineer",
                      description=BODY, city="Shenzhen", location="Shenzhen, China")
        fields.update(kw)
        return Job(**fields)

    def test_zero_is_a_real_model_verdict_and_is_displayed(self):
        job = self.job()
        score_jobs([job], PROFILE, FakeLLM(score=0))
        self.assertEqual(job.match_score, round(0.3 * job.match_stage1_score))
        self.assertIn("细化 0", job.match_reason)
        self.assertEqual(_job_payload(job, MergeStats())["ai_score"], 0)

    def test_model_availability_does_not_change_unreviewed_job_score(self):
        offline, waiting = self.job("offline"), self.job("waiting")
        client = FakeLLM()
        client.cfg = copy.copy(client.cfg)
        client.cfg.stage_min_score = 101
        client.cfg.new_job_days = 0
        score_jobs([offline], PROFILE, bm25_weight_enabled=False)
        score_jobs([waiting], PROFILE, client, bm25_weight_enabled=False)
        self.assertEqual(client.calls, [])
        self.assertEqual(offline.match_stage1_score, waiting.match_stage1_score)
        self.assertEqual(offline.match_score, waiting.match_score)
        self.assertLessEqual(offline.match_score, 68)

    def test_high_word_overlap_remains_a_candidate_pending_requirement_review(self):
        job = self.job(description=BODY + " NPI EVT DVT PVT MP. Acoustic test frequency response, THD, Rub & Buzz. "
                       "Golden samples, DOE, yield improvement and failure analysis.")
        overlap_profile = build_profile(PROFILE.text + " " + job.description)
        score_jobs([job], overlap_profile)
        assess_jobs([job], {"preferred_cities": ["Shenzhen"]})
        self.assertLessEqual(job.match_score, 68)
        self.assertNotEqual(job.match_grade, "A")
        self.assertIn("待模型／人工复核", job.match_label)
        payload = _job_payload(job, MergeStats())
        self.assertEqual(payload["match_source"], "粗筛待复核")
        self.assertEqual(job.extra["decision"]["action"], "核实必需条件")

    def test_zero_blend_weight_is_respected(self):
        client = FakeLLM()
        client.cfg = copy.copy(client.cfg)
        client.cfg.blend_alpha = 0
        job = self.job()
        score_jobs([job], PROFILE, client)
        self.assertEqual(job.match_score, job.match_stage1_score)

    def test_cached_top_does_not_starve_new_api_work(self):
        jobs = [self.job("cached"), self.job("uncached")]
        with tempfile.TemporaryDirectory() as folder:
            cache = JudgeCache(str(Path(folder) / "cache.json"))
            cache.put(JudgeCache.key(PROFILE.hash, jobs[0], PROMPT_VERSION),
                      JudgeResult(score=80, grade="A", reason="cached"))
            client = FakeLLM()
            stats = score_jobs(jobs, PROFILE, client, cache)
        self.assertEqual(stats.llm_cached, 1)
        self.assertEqual(client.calls, ["test:uncached"])
        self.assertTrue(all(job.match_source == "llm" for job in jobs))

    def test_model_and_custom_prompt_change_cache_context(self):
        cfg = LLMConfig()
        client = LLMClient(cfg)
        initial = client.cache_context
        cfg.model = "another-model"
        self.assertNotEqual(initial, client.cache_context)
        second = client.cache_context
        cfg.system_prompt = "new rubric"
        self.assertNotEqual(second, client.cache_context)

    def test_team_change_invalidates_job_cache(self):
        job = self.job()
        before = JudgeCache.key(PROFILE.hash, job, "v4")
        job.team = "different business unit"
        self.assertNotEqual(before, JudgeCache.key(PROFILE.hash, job, "v4"))

    def test_truncated_real_philips_snippet_is_pending_not_rejected(self):
        job = self.job(title="Senior Test Development Engineer", description=(
            "Job TitleSenior Test Development Engineer. Job Description. As a Test Development Engineer, "
            "you will develop new testing methods to help. transform engineering concepts into practical, testable sol..."))
        client = FakeLLM()
        score_jobs([job], PROFILE, client)
        assess_jobs([job], {"preferred_cities": ["Shenzhen"]})
        self.assertEqual(client.calls, [])
        self.assertEqual(job.extra["decision"]["action"], "先补齐 JD")
        self.assertIn("不代表能力不匹配", job.match_reason)

    def test_city_preference_does_not_change_technical_score(self):
        home, away = self.job("home"), self.job("away", city="Shanghai", location="Shanghai")
        score_jobs([home, away], PROFILE, bm25_weight_enabled=False)
        assess_jobs([home, away], {"preferred_cities": ["Shenzhen"]})
        self.assertEqual(home.match_score, away.match_score)
        self.assertLess(home.extra["decision"]["location_rank"], away.extra["decision"]["location_rank"])

    def test_multi_city_does_not_confirm_shenzhen_base(self):
        job = self.job(location="Shanghai, China, Suzhou, China, Shenzhen, China")
        assess_jobs([job], {"preferred_cities": ["Shenzhen"]})
        self.assertEqual(job.extra["decision"]["location"], "可选常驻城市待确认")

    def test_culture_and_salary_are_unknown_without_human_evidence(self):
        job = self.job(description=BODY + " We offer a respectful collaborative culture and competitive compensation.")
        assess_jobs([job], {"preferred_cities": ["Shenzhen"]})
        d = job.extra["decision"]
        self.assertEqual(d["salary"], "待遇待确认")
        self.assertIn("核实直属老板", d["questions"])
        self.assertIn("核实岗位预算与业务持续性", d["questions"])

    def test_recorded_unacceptable_conditions_do_not_change_fit(self):
        job = self.job()
        score_jobs([job], PROFILE)
        original = job.match_score
        assess_jobs([job], {"minimum_annual_total_cny": 200000},
                    {job.key: {"annual_total_cny": 150000, "manager": "不符合"}})
        self.assertEqual(job.match_score, original)
        self.assertEqual(job.extra["decision"]["action"], "条件不符／已结束")

    def test_resume_cache_tracks_source_content_not_only_mtime(self):
        with tempfile.TemporaryDirectory() as folder:
            source, cache = Path(folder)/"resume.md", Path(folder)/"cache.txt"
            source.write_text("First source")
            self.assertEqual(ensure_resume_text(str(cache), str(source)), "First source")
            source.write_text("Updated real experience")
            os.utime(source, (1, 1))
            self.assertEqual(ensure_resume_text(str(cache), str(source)), "Updated real experience")

    def test_valid_score_always_controls_grade_and_nonfinite_is_rejected(self):
        result = LLMClient._parse('{"score": 0, "grade": "A"}')
        self.assertEqual(result.grade, "D")
        for value in ("NaN", "Infinity"):
            self.assertIsNone(LLMClient._parse('{"score": ' + value + '}'))

    def test_report_only_loads_new_feedback_without_changing_technical_fit(self):
        with tempfile.TemporaryDirectory() as folder:
            cfg = Config(output_dir=folder, preferences={"preferred_cities": ["Shenzhen"]})
            job = self.job(first_seen=utc_now().isoformat())
            score_jobs([job], PROFILE)
            original = job.match_score
            store = JobStore(str(Path(folder)/"state.json"), 180)
            store.jobs[job.key] = job
            store.save()
            Path(folder, "job_notes.json").write_text(json.dumps({job.key: {
                "manager": "不符合", "stage": "已撤回", "notes": "面试反馈：评价标准不明确"}}))
            report = Pipeline(cfg, logging.getLogger("feedback-test")).rebuild_reports(store)
            self.assertEqual(report.active_jobs[0].match_score, original)
            self.assertEqual(report.active_jobs[0].extra["decision"]["action"], "条件不符／已结束")
            self.assertIn("评价标准不明确", Path(cfg.html_file).read_text())

    def test_feedback_updates_preserve_previous_fields(self):
        from contextlib import redirect_stdout
        import io
        from scripts.record_feedback import main
        with tempfile.TemporaryDirectory() as folder:
            notes = Path(folder)/"notes.json"
            config = Path(folder)/"config.json"
            config.write_text(json.dumps({"preferences": {"notes_path": str(notes)}}))
            with redirect_stdout(io.StringIO()):
                main(["test:1", "--config", str(config), "--stage", "已投递"])
                main(["test:1", "--config", str(config), "--manager", "符合"])
            saved = json.loads(notes.read_text())["test:1"]
            self.assertEqual(saved["stage"], "已投递")
            self.assertEqual(saved["manager"], "符合")


if __name__ == "__main__":
    unittest.main()
