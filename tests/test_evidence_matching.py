"""Requirement provenance, missing essentials and MTE recall regressions."""
import copy
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from jobseeker.config import Config, LLMConfig
from jobseeker.decision import assess_jobs
from jobseeker.evidence import evaluate_evidence
from jobseeker.llm import JudgeCache, JudgeResult, LLMClient
from jobseeker.matching import build_profile, score_jobs
from jobseeker.models import Job
from jobseeker.role_fit import route_job
from jobseeker.scrapers.base import BaseScraper

RESUME = 'Manufacturing test engineer. Own production test stations and fixture qualification. Develop Python instrument control and automated test software. Run GR&R and golden sample correlation. Two years of manufacturing test experience.'
JD = ('Develop production test stations and fixture qualification. '
      'Own test limits and station correlation during NPI. '
      'Python instrument control experience is required. '
      'At least ten years of optical design experience is required.')


def job(title='Manufacturing Test Engineer', body=JD):
    return Job(source='test', job_id=title, title=title, description=body)


def rows():
    return [
        dict(kind='responsibility', status='direct', jd_quote='Develop production test stations and fixture qualification.', resume_quote='Own production test stations and fixture qualification.', explanation='工站交付直接对应'),
        dict(kind='responsibility', status='transferable', jd_quote='Own test limits and station correlation during NPI.', resume_quote='Run GR&R and golden sample correlation.', explanation='测量认证可迁移，限值职责需核实'),
        dict(kind='essential', status='direct', jd_quote='Python instrument control experience is required.', resume_quote='Develop Python instrument control and automated test software.', explanation='仪器控制直接对应'),
        dict(kind='essential', status='unknown', jd_quote='At least ten years of optical design experience is required.', resume_quote='', explanation='简历未体现十年光学设计，不以总年限代替'),
    ]


class EvidenceTests(unittest.TestCase):
    def test_missing_essential_blocks_a_grade(self):
        result = evaluate_evidence(rows(), JD, RESUME)
        self.assertIsNotNone(result)
        self.assertLessEqual(result['score'], 69)
        self.assertTrue(result['caps'])

    def test_same_tools_cannot_hide_missing_main_duties(self):
        data = rows()
        for row in data[:2]:
            row.update(status='unknown', resume_quote='')
        result = evaluate_evidence(data, JD, RESUME)
        self.assertLessEqual(result['score'], 49)

    def test_invented_or_translated_quotes_are_rejected(self):
        for field, text in [('resume_quote', 'Led an optical design team for ten years.'),
                            ('jd_quote', '负责制造测试工站')]:
            data = rows(); data[0][field] = text
            self.assertIsNone(evaluate_evidence(data, JD, RESUME))

    def test_unknown_is_not_credited_even_with_resume_quote(self):
        data = rows(); data[-1]['resume_quote'] = RESUME
        result = evaluate_evidence(data, JD, RESUME)
        self.assertEqual(result['requirements'][-1]['resume_quote'], '')

    def test_repeating_easy_requirement_cannot_dilute_gaps(self):
        data = rows(); data.append(copy.deepcopy(data[0]))
        self.assertIsNone(evaluate_evidence(data, JD, RESUME))

    def test_missing_or_invalid_matrix_rejected(self):
        for data in (None, [], rows()[:2], [dict(kind='essential')]*4):
            self.assertIsNone(evaluate_evidence(data, JD, RESUME))

    def test_default_model_rejects_scalar_and_unverified_output(self):
        cfg = LLMConfig(enabled=True)
        client = LLMClient(cfg)
        with patch.object(client, '_call_openai', return_value='{"score":99}'):
            self.assertIsNone(client.judge(job(), RESUME))
        with patch.object(client, '_call_openai', return_value=__import__('json').dumps({'score':99,'requirements':rows()})):
            result = client.judge(job(), RESUME)
        self.assertEqual(result.score, evaluate_evidence(rows(), JD, RESUME)['score'])
        self.assertNotEqual(result.score, 99)

    def test_evidence_review_is_not_blended_with_word_overlap(self):
        review = evaluate_evidence(rows(), JD, RESUME)
        class Model:
            available = True
            cfg = LLMConfig(stage_min_score=0)
            def judge(self, j, resume):
                return JudgeResult(score=review['score'], grade='B', evidence=review)
        j = job(); score_jobs([j], build_profile(RESUME), Model())
        self.assertEqual(j.match_score, review['score'])
        self.assertTrue(j.extra['match_evidence']['requirements'])

    def test_evidence_survives_cache(self):
        with tempfile.TemporaryDirectory() as d:
            path = str(Path(d)/'cache.json'); cache = JudgeCache(path)
            review = evaluate_evidence(rows(), JD, RESUME)
            cache.put('test', JudgeResult(score=review['score'], grade='B', evidence=review));cache.save()
            self.assertEqual(JudgeCache(path).get('test').evidence, review)

    def test_qualifications_survive_long_description(self):
        cfg = LLMConfig(max_chars=1000)
        j = job(body='Marketing. '*500);j.qualifications='Required: ten years optical design experience.'
        prompt = LLMClient(cfg)._build_prompt(j, RESUME)
        self.assertIn(j.qualifications, prompt)

    def test_reviewed_missing_essential_still_needs_requirement_check(self):
        j=job();j.match_source='llm';j.match_score=64;j.match_grade='B'
        j.extra['match_evidence']=evaluate_evidence(rows(),JD,RESUME)
        assess_jobs([j])
        self.assertEqual(j.extra['decision']['action'],'核实必需条件')

    def test_reviewed_strong_fit_precedes_unreviewed_role_candidates(self):
        strong,candidate=job('Hardware Test Engineer'),job()
        strong.match_source='llm';strong.match_score=86;strong.match_grade='A'
        strong.extra['match_evidence']={'requirements':[]}
        candidate.match_source='offline';candidate.match_score=68;candidate.match_grade='B'
        assess_jobs([strong,candidate])
        self.assertLess(strong.extra['decision']['evidence_rank'],candidate.extra['decision']['evidence_rank'])

    def test_per_call_timeout_is_clamped_to_remaining_run_budget(self):
        class Model:
            available=True
            cfg=LLMConfig(stage_min_score=0,timeout=150,total_deadline=20)
            def judge(self,j,resume):
                self.observed=self.cfg.timeout
                return JudgeResult(score=50,grade='B')
        model=Model()
        score_jobs([job()],build_profile(RESUME),model)
        self.assertGreater(model.observed,0)
        self.assertLessEqual(model.observed,20)
        self.assertEqual(model.cfg.timeout,150)


class RecallTests(unittest.TestCase):
    def test_readiness_title_recalled_by_actual_work(self):
        j = job('Test Readiness Lead', 'Own test limits and station correlation before production. Develop production test coverage for NPI.')
        self.assertEqual(route_job(j)['family'], 'mte')

    def test_instrumentation_title_is_not_lost(self):
        j = job('Audio & Acoustic Instrumentation Systems Engineer', 'Own the development, validation and deployment of test equipment for manufacturing lines.')
        self.assertEqual(route_job(j)['family'], 'mte')

    def test_cloud_sdet_does_not_become_mte_from_python(self):
        j = job('Senior SDET', 'Develop Python cloud service test software. Own Kubernetes test coverage and software QA.')
        self.assertEqual(route_job(j)['family'], 'software_qa')
        self.assertFalse(route_job(j)['related'])

    def test_silicon_subject_stays_separate_from_system_test(self):
        j = job('Product Engineer', 'Develop ATE test programs for new wafer products. Own post-silicon characterization and binning.')
        self.assertEqual(route_job(j)['family'], 'specialist')

    def test_title_only_mte_is_kept_without_imaginary_evidence(self):
        r = route_job(job(body=''))
        self.assertTrue(r['related']);self.assertEqual(r['evidence'], [])

    def test_short_truncated_cached_jd_is_retried(self):
        j = job();j.extra.update(detail_fetched=True, detail_version='1', jd_information={'status':'needs_jd'})
        s = BaseScraper(Config(), None, None, known_jobs={j.key:j});s.source='test'
        self.assertTrue(s.needs_detail(j.job_id))
