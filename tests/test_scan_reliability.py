"""Regression coverage for public TI data and interrupted matching runs."""
import json
import logging
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from jobseeker.config import Config
from jobseeker.codex_client import CodexClient
from jobseeker.llm import JudgeCache, JudgeResult
from jobseeker.matching import build_profile, score_jobs
from jobseeker.models import Job
from jobseeker.resume import ensure_resume_text
from jobseeker.scrapers.oracle import TiScraper


class ReliabilityTests(unittest.TestCase):
    def test_ti_full_jd_keeps_qualifications_and_secondary_city(self):
        http = Mock()
        http.get.return_value.json.return_value = {'items': [{
            'Id': '123', 'ExternalDescriptionStr': '<p>Develop test systems.</p>',
            'ExternalQualificationsStr': '<p>Five years of production test experience.</p>',
            'ExternalPostedStartDate': '2026-11-19T12:00:00+00:00',
            'Category': 'Manufacturing', 'RequisitionType': 'Experienced Professional'}]}
        scraper = TiScraper(Config(), http, logging.getLogger('test'))
        job = scraper._build_job({'Id': '123', 'Title': 'Test Engineer',
                                 'PrimaryLocation': 'Dallas, USA',
                                 'secondaryLocations': [{'Name': 'Shenzhen, China'}]})
        self.assertEqual(job.city, 'Shenzhen')
        self.assertIn('careers.ti.com/en/sites/CX/job/123', job.url)
        scraper._enrich(http, job)
        self.assertIn('Develop test systems', job.description)
        self.assertIn('Five years', job.qualifications)
        self.assertTrue(job.extra['detail_fetched'])
        self.assertEqual(job.company, 'Texas Instruments (TI)')

    def test_ti_empty_detail_is_not_marked_cached(self):
        http = Mock()
        http.get.return_value.json.return_value = {'items': [{'Id': '123'}]}
        scraper = TiScraper(Config(), http, logging.getLogger('test'))
        job = Job(source='ti', job_id='123', title='Engineer', city='Shanghai', url='https://careers.ti.com')
        with self.assertRaises(ValueError):
            scraper._enrich(http, job)
        self.assertFalse(job.extra.get('detail_fetched'))

    def test_truncated_listing_cannot_delist_jobs(self):
        http = Mock()
        http.get.return_value.json.return_value = {'items': [{'TotalJobsCount': 300, 'requisitionList': [
            {'Id': '123', 'Title': 'Engineer', 'PrimaryLocation': 'Tokyo, Japan'}]}]}
        config = Config(sources={'ti': {'max_pages': 1}})
        result = TiScraper(config, http, logging.getLogger('test')).scrape()
        self.assertTrue(result.partial)

    def test_empty_resume_cache_is_rebuilt_and_bad_source_preserves_cache(self):
        with tempfile.TemporaryDirectory() as tmp:
            cache, source = Path(tmp)/'resume.txt', Path(tmp)/'resume.md'
            source.write_text('Manufacturing test engineer, Python automation')
            ensure_resume_text(str(cache), str(source))
            cache.write_text('')
            self.assertIn('Manufacturing', ensure_resume_text(str(cache), str(source)))
            source.write_text('')
            self.assertIn('Manufacturing', ensure_resume_text(str(cache), str(source)))
            self.assertTrue(cache.read_text())

    def jobs(self):
        return [Job(source='ti', job_id=str(i), title='Manufacturing Test Engineer', city='Shanghai',
                    url=f'https://careers.ti.com/{i}',
                    description='FATP manufacturing test station qualification, GR&R, SPC, Python. '
                                'Develop production test systems and improve yield. '*8) for i in range(6)]

    def client(self):
        return SimpleNamespace(available=True, cache_context='test', last_error='网络异常',
            unavailable_reason=lambda:'暂时未登录',
            cfg=SimpleNamespace(stage_min_score=0, max_judgments=6, new_job_days=0,
                                total_deadline=30, timeout=10, max_consecutive_failures=3, blend_alpha=.7))

    def test_failure_streak_stops_queue(self):
        client=self.client();client.judge=Mock(return_value=None)
        stats=score_jobs(self.jobs(), build_profile('FATP manufacturing test station GR&R SPC Python'),client)
        self.assertEqual(client.judge.call_count,3)
        self.assertEqual(stats.llm_failed,3)
        self.assertIn('剩余 3 条',stats.llm_note)

    def test_cli_does_not_launch_with_insufficient_remaining_budget(self):
        client=self.client();client.cfg.provider='codex'
        client.cfg.total_deadline=2;client.cfg.timeout=180
        client.judge=Mock(return_value=None)
        stats=score_jobs(self.jobs(),build_profile('FATP manufacturing test station GR&R SPC Python'),client)
        client.judge.assert_not_called()
        self.assertEqual(stats.llm_failed,0)
        self.assertIn('剩余预算不足',stats.llm_note)

    def test_verified_cache_survives_unavailable_model(self):
        profile=build_profile('FATP manufacturing test station GR&R SPC Python')
        client=self.client();client.available=False;client.judge=Mock()
        with tempfile.TemporaryDirectory() as tmp:
            cache=JudgeCache(str(Path(tmp)/'cache.json'));jobs=self.jobs()
            cache.put(JudgeCache.key(profile.hash,jobs[0],client.cache_context),JudgeResult(score=80,grade='A'))
            stats=score_jobs(jobs,profile,client,cache)
            self.assertEqual(stats.llm_cached,1)
            self.assertEqual(jobs[0].match_source,'llm')
            client.judge.assert_not_called()

    def test_success_is_saved_before_next_call(self):
        profile=build_profile('FATP manufacturing test station GR&R SPC Python')
        client=self.client()
        with tempfile.TemporaryDirectory() as tmp:
            path=Path(tmp)/'cache.json';cache=JudgeCache(str(path));jobs=self.jobs()
            def judge(job, resume):
                if job.job_id!='0':
                    self.assertTrue(json.loads(path.read_text()))
                return JudgeResult(score=80,grade='A')
            client.judge=judge
            stats=score_jobs(jobs,profile,client,cache)
            self.assertEqual(stats.llm_judged,6)

    def test_cli_permission_diagnostic_is_safe(self):
        result=CodexClient._failure_reason('private resume\nError: failed to initialize in-process app-server client: Operation not permitted',1)
        self.assertIn('执行环境权限阻止',result)
        self.assertNotIn('private',result)


class ParallelSourceTests(unittest.TestCase):
    def test_eight_workers_refill_before_slow_first_source_finishes(self):
        import contextlib
        import threading
        from jobseeker.pipeline import Pipeline
        from jobseeker.scrapers.base import BaseScraper
        barrier = threading.Barrier(8)
        ninth_started = threading.Event()
        clients = []

        class Company(BaseScraper):
            def scrape(self):
                clients.append(self.http)
                if self.source != 'company8':
                    barrier.wait(timeout=5)
                if self.source == 'company0':
                    if not ninth_started.wait(timeout=5):
                        raise RuntimeError('空闲 worker 未领取第九家公司')
                elif self.source == 'company8':
                    ninth_started.set()
                result = self.new_result()
                result.ok = True
                return result

        names = [f'company{i}' for i in range(9)]
        scrapers = {name: type(name, (Company,), {'source': name, 'label': name})
                    for name in names}
        with tempfile.TemporaryDirectory() as tmp:
            cfg = Config(output_dir=tmp, log_dir=tmp, source_workers=8,
                         sources={name: {} for name in names}, retry_failed_sources=0)
            cfg.resume.enabled = False
            cfg.notify.enabled = False
            with patch.dict('jobseeker.pipeline.SCRAPERS', scrapers, clear=True), \
                 patch('jobseeker.pipeline.keep_awake', return_value=contextlib.nullcontext()):
                report = Pipeline(cfg).run(write_html_report=False, write_excel_report=False)
        self.assertFalse(report.failures)
        self.assertTrue(ninth_started.is_set())
        self.assertEqual([r.source for r in report.results], names)
        self.assertEqual(len({id(client) for client in clients}), 9)

    def test_sources_overlap_but_keep_independent_clients_and_order(self):
        import contextlib
        import threading
        from jobseeker.pipeline import Pipeline
        from jobseeker.scrapers.base import BaseScraper
        barrier = threading.Barrier(2)
        clients = []
        class First(BaseScraper):
            source = 'first'
            label = 'First'
            def scrape(self):
                clients.append(self.http)
                barrier.wait(timeout=3)
                result = self.new_result()
                result.ok = True
                return result
        class Second(First):
            source = 'second'
            label = 'Second'
        with tempfile.TemporaryDirectory() as tmp:
            cfg = Config(output_dir=tmp, log_dir=tmp, source_workers=2,
                         sources={'first':{},'second':{}})
            cfg.resume.enabled = False
            cfg.notify.enabled = False
            with patch.dict('jobseeker.pipeline.SCRAPERS', {'first':First,'second':Second}, clear=True), \
                 patch('jobseeker.pipeline.keep_awake',return_value=contextlib.nullcontext()):
                result = Pipeline(cfg).run(write_html_report=False,write_excel_report=False)
            self.assertFalse(result.failures)
            self.assertEqual([r.source for r in result.results],['first','second'])
            self.assertEqual(len(clients),2)
            self.assertIsNot(clients[0],clients[1])
