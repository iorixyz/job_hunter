"""Concurrency regressions using controlled events, without real model calls."""
import json
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import patch

from jobseeker.config import LLMConfig, load_config
from jobseeker.llm import JudgeCache, JudgeResult, LLMClient
from jobseeker.matching import build_profile, score_jobs
from jobseeker.models import Job


class FakeModel(LLMClient):
    def __init__(self, callback, **options):
        super().__init__(LLMConfig(enabled=True, workers=8, stage_min_score=0,
                                 max_judgments=30, new_job_days=0, **options))
        self.callback = callback

    def _resolve_key(self):
        return 'fake'

    def judge(self, job, resume):
        self.calls += 1
        return self.callback(self, job)


class ParallelMatchingTests(unittest.TestCase):
    def jobs(self, count):
        return [Job(source='ti', job_id=str(i), title='Manufacturing Test Engineer',
                    city='Shanghai', url=f'https://example.test/{i}',
                    description=('Develop production test systems and improve yield. '
                                 'FATP test station qualification, GR&R, SPC, Python. ') * 8)
                for i in range(count)]

    def score(self, jobs, client, cache=None, logger=None):
        profile = build_profile('FATP manufacturing test station GR&R SPC Python')
        return score_jobs(jobs, profile, client, cache, logger=logger)

    def test_eight_in_flight_and_ninth_starts_before_slow_first_finishes(self):
        barrier = threading.Barrier(8)
        ninth_started = threading.Event()
        guard = threading.Lock()
        observed = {'active': 0, 'peak': 0, 'configs': []}
        main_thread = threading.get_ident()
        with tempfile.TemporaryDirectory() as tmp:
            cache = JudgeCache(str(Path(tmp) / 'cache.json'))
            original_save = cache.save

            def save():
                self.assertEqual(threading.get_ident(), main_thread)
                original_save()

            def judge(local, job):
                with guard:
                    observed['active'] += 1
                    observed['peak'] = max(observed['peak'], observed['active'])
                    observed['configs'].append(local.cfg)
                try:
                    i = int(job.job_id)
                    if i < 8:
                        barrier.wait(timeout=5)
                    if i == 0:
                        self.assertTrue(ninth_started.wait(timeout=5))
                    elif i == 8:
                        self.assertTrue(json.loads(Path(cache.path).read_text()))
                        ninth_started.set()
                    return JudgeResult(score=70 + i, grade='A')
                finally:
                    with guard:
                        observed['active'] -= 1

            client = FakeModel(judge, timeout=30)
            jobs = self.jobs(9)
            with patch.object(cache, 'save', side_effect=save):
                stats = self.score(jobs, client, cache)
            self.assertEqual(observed['peak'], 8)
            self.assertEqual(len({id(cfg) for cfg in observed['configs']}), 9)
            self.assertTrue(all(cfg is not client.cfg for cfg in observed['configs']))
            self.assertEqual(stats.llm_judged, 9)
            self.assertEqual(len(json.loads(Path(cache.path).read_text())), 9)
            self.assertEqual([j.match_ai_score for j in jobs], list(range(70, 79)))
            self.assertEqual(client.calls, 9)
            self.assertEqual(client.cfg.timeout, 30)

    def test_failure_streak_stops_refilling_but_bounds_in_flight_calls(self):
        barrier = threading.Barrier(8)
        def judge(local, job):
            if int(job.job_id) < 8:
                barrier.wait(timeout=5)
            local.last_error = '网络异常'
            return None
        client = FakeModel(judge)
        stats = self.score(self.jobs(20), client)
        self.assertGreaterEqual(client.calls, 8)
        self.assertLessEqual(client.calls, 10)  # 8 in flight + at most two refills
        self.assertEqual(stats.llm_failed, client.calls)
        self.assertIn('已停止', stats.llm_note)

    def test_fatal_failure_still_saves_successful_in_flight_result(self):
        from unittest.mock import Mock
        barrier = threading.Barrier(2)
        failure_processed = threading.Event()
        def judge(local, job):
            barrier.wait(timeout=5)
            if job.job_id == '0':
                local.last_error = '执行环境权限阻止'
                return None
            self.assertTrue(failure_processed.wait(timeout=5))
            return JudgeResult(score=80, grade='A')
        logger = Mock()
        logger.warning.side_effect = lambda *args: failure_processed.set()
        client = FakeModel(judge)
        client.cfg.workers = 2
        with tempfile.TemporaryDirectory() as tmp:
            cache = JudgeCache(str(Path(tmp) / 'cache.json'))
            stats = self.score(self.jobs(4), client, cache, logger)
            self.assertEqual(client.calls, 2)
            self.assertEqual(stats.llm_judged, 1)
            self.assertEqual(stats.llm_failed, 1)
            self.assertEqual(len(json.loads(Path(cache.path).read_text())), 1)
            self.assertIn('剩余 2 条', stats.llm_note)

    def test_deadline_caps_each_timeout_and_stops_refilling(self):
        barrier = threading.Barrier(8)
        clock = [1000.0]
        timeouts = []
        def judge(local, job):
            timeouts.append(local.cfg.timeout)
            barrier.wait(timeout=5)
            clock[0] = 1020.0
            return JudgeResult(score=80, grade='A')
        client = FakeModel(judge, total_deadline=10, timeout=180)
        with patch('time.time', side_effect=lambda: clock[0]):
            stats = self.score(self.jobs(10), client)
        self.assertEqual(client.calls, 8)
        self.assertEqual(timeouts, [10.0] * 8)
        self.assertEqual(client.cfg.timeout, 180)
        self.assertEqual(stats.llm_judged, 8)
        self.assertIn('剩余 2 条', stats.llm_note)
        self.assertIn('时间预算', stats.llm_note)

    def test_codex_does_not_start_eight_calls_with_insufficient_budget(self):
        def judge(local, job):
            self.fail('预算不足时不应发起调用')
        client = FakeModel(judge, provider='codex', total_deadline=2, timeout=180)
        stats = self.score(self.jobs(10), client)
        self.assertEqual(client.calls, 0)
        self.assertEqual(stats.llm_failed, 0)
        self.assertIn('剩余 10 条', stats.llm_note)

    def test_unexpected_worker_setup_failure_keeps_coarse_results(self):
        from unittest.mock import Mock
        client = FakeModel(lambda local, job: JudgeResult(score=80, grade='A'))
        client.clone = Mock(side_effect=RuntimeError('private transport context'))
        jobs = self.jobs(10)
        stats = self.score(jobs, client)
        self.assertEqual(stats.llm_judged, 0)
        self.assertGreaterEqual(stats.llm_failed, 3)
        self.assertTrue(all(j.match_grade for j in jobs))
        self.assertNotIn('private transport context', stats.llm_note)
        self.assertIn('worker 异常', stats.llm_note)

    def test_quote_rejections_do_not_stop_other_jobs(self):
        def judge(local, job):
            local.last_error = '模型证据引用校验未通过，保留粗筛结果'
            local.last_error_kind = 'validation'
            return None
        for workers in (1, 8):
            with self.subTest(workers=workers):
                client = FakeModel(judge)
                client.cfg.workers = workers
                stats = self.score(self.jobs(20), client)
                self.assertEqual(client.calls, 20)
                self.assertEqual(stats.llm_failed, 20)
                self.assertEqual(stats.llm_note, '')

    def test_worker_limits_load_as_eight_and_clamp_invalid_values(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'config.json'
            for value, expected in ((8, 8), (100, 8), (0, 1)):
                path.write_text(json.dumps({'source_workers': value, 'llm': {'workers': value}}))
                config = load_config(str(path))
                self.assertEqual(config.source_workers, expected)
                self.assertEqual(config.llm.workers, expected)
