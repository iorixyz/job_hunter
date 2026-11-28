"""Regression tests for official China career boards and honest posting dates."""
import datetime
import json
import logging
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from jobseeker.config import Config
from jobseeker.models import Job
from jobseeker.scrapers.china import GarminChinaScraper, GarminCombinedScraper
from jobseeker.scrapers.suunto import SuuntoScraper, extract_roles
from jobseeker.report import _exceptions

GARMIN_HTML = '''<table class="specStyle"><thead><tr><td>部门</td><td>职位</td><td>工作职责</td><td>职位要求</td><td>地点</td><td>人数</td></tr></thead>
<tbody><tr><td rowspan="2">市场部</td><td>营销</td><td>营销职责</td><td>营销经验</td><td>北京</td><td>1</td></tr>
<tr><td>设计师</td><td><ol><li>设计图</li><li>维护设计</li></ol></td><td>三年设计经验</td><td>上海</td><td>1</td></tr></tbody>
<!-- <tbody><tr><td>工程部</td><td>已撤销设备工程师</td><td>测试</td><td>测试</td><td>东莞</td><td>1</td></tr></tbody> -->
<tbody><tr><td>品质部</td><td>供应商质量工程师 (SQE)</td><td>供应商稽核</td><td>3年以上SQE经验</td><td>东莞或扬州</td><td>2</td></tr></tbody>
<tbody><tr><td>工程部</td><td>金属材料工程师</td><td>金属材料分析</td><td>5年材料开发</td><td>华南地区（居家办公）</td><td>1</td></tr></tbody></table>'''

ROLE = {'id':'18','name':'TE工程师','city':'东莞市','recruitType':'social','publishedAt':'2025-03-07',
        'description':['测试系统NPI及量产测试方案','GR&R报告、应力测报告'],
        'jobRequirements':['5年以上手表产品/耳机产品新产品导入经验','接受广西及湖南出差'],
        'jobType':4,'yearsOfWork':'5年以上'}


def scraper(cls,config=None):
    return cls(config or Config(cities=['Shanghai','Shenzhen','Dongguan','Guangzhou','Huizhou']),
               Mock(),logging.getLogger('test'))


class ChinaBoardTests(unittest.TestCase):
    def test_garmin_rowspan_comments_and_regional_location(self):
        jobs=scraper(GarminChinaScraper).parse_jobs(GARMIN_HTML)
        self.assertEqual(len(jobs),3)
        self.assertEqual(jobs[0].team,'市场部')
        self.assertIn('维护设计',jobs[0].description)
        self.assertEqual(jobs[1].city,'Dongguan')
        self.assertEqual(jobs[2].city,'华南（具体城市待确认）')
        self.assertTrue(jobs[2].extra['location_uncertain'])
        self.assertNotIn('Shenzhen',jobs[2].city)
        self.assertTrue(all(j.posted_date is None for j in jobs))
        self.assertTrue(all('已撤销' not in j.title for j in jobs))

    def test_garmin_key_survives_description_change(self):
        s=scraper(GarminChinaScraper)
        self.assertEqual(s.parse_jobs(GARMIN_HTML)[0].key,
                         s.parse_jobs(GARMIN_HTML.replace('维护设计','更新设计'))[0].key)

    def test_invalid_garmin_html_does_not_become_zero_jobs(self):
        with self.assertRaises(ValueError):scraper(GarminChinaScraper).parse_jobs('<html>blocked</html>')

    def test_china_failure_cannot_delist_international_board(self):
        from jobseeker.scrapers.base import ScrapeResult
        good=ScrapeResult(source='garmin',ok=True,jobs=[Job(source='garmin',job_id='1',title='Engineer')])
        with patch('jobseeker.scrapers.china.GarminScraper.scrape',return_value=good), \
             patch.object(GarminChinaScraper,'scrape',side_effect=RuntimeError('temporary error')):
            result=scraper(GarminCombinedScraper).scrape()
        self.assertTrue(result.ok);self.assertTrue(result.partial);self.assertEqual(len(result.jobs),1)

    def test_global_failure_still_collects_china_jobs(self):
        from jobseeker.scrapers.base import ScrapeResult
        good=ScrapeResult(source='garmin',ok=True,jobs=[Job(source='garmin',job_id='cn-1',title='Engineer')])
        with patch('jobseeker.scrapers.china.GarminScraper.scrape',side_effect=RuntimeError('temporary error')), \
             patch.object(GarminChinaScraper,'scrape',return_value=good):
            result=scraper(GarminCombinedScraper).scrape()
        self.assertTrue(result.ok);self.assertTrue(result.partial);self.assertEqual(result.jobs[0].job_id,'cn-1')

    def test_suunto_literal_data_is_parsed_without_running_script(self):
        data=json.dumps([ROLE],ensure_ascii=False).replace('"id":','id:').replace('"name":','name:')
        script='throw new Error("never run");const data='+data+';'
        self.assertEqual(extract_roles(script),[ROLE])

    def test_suunto_skips_irrelevant_arrays(self):
        script='const ignored=[{id:"x"}];const jobs='+json.dumps([ROLE],ensure_ascii=False)+';'
        self.assertEqual(extract_roles(script),[ROLE])

    def test_suunto_preserves_old_date_and_filters_city_and_recruit_type(self):
        rows=[ROLE,dict(ROLE,id='2',city='成都市'),dict(ROLE,id='3',recruitType='campus')]
        jobs=scraper(SuuntoScraper).build_jobs(rows)
        self.assertEqual(len(jobs),1)
        self.assertEqual(jobs[0].posted_date,'2025-03-07')
        self.assertIn('job-detail/18',jobs[0].url)
        self.assertIn('中资',jobs[0].company)
        self.assertIn('广西',jobs[0].qualifications)

    def test_old_suunto_roles_are_not_reported_as_new_postings(self):
        s=scraper(SuuntoScraper)
        with patch.object(s,'read_listings',return_value=s.build_jobs([ROLE])), \
             patch.object(s,'cutoff_date',return_value=datetime.date(2026,5,26)):
            result=s.scrape()
        self.assertTrue(result.ok);self.assertEqual(result.scanned,1);self.assertEqual(result.jobs,[])
        self.assertIn('未计为近期岗位',result.notes[0])

    def test_suunto_empty_initial_html_is_not_an_empty_live_board(self):
        s=scraper(SuuntoScraper);s.http.get.return_value.text='<h1>在招岗位（0）</h1>'
        with self.assertRaises(ValueError):s.scrape()

    def test_healthy_source_notice_is_visible_and_escaped(self):
        html=_exceptions([('suunto',{'ok':True,'notes':['旧岗位 <需核实>'],'scanned':19})])
        self.assertIn('来源提示',html);self.assertIn('&lt;需核实&gt;',html)


class ChineseRecallTests(unittest.TestCase):
    def test_chinese_manufacturing_test_is_recalled_against_english_resume(self):
        from jobseeker.matching import build_profile, score_jobs
        profile=build_profile('Manufacturing test engineer. FATP test station, GR&R, NPI, Python, acoustic test, yield analysis.')
        job=scraper(SuuntoScraper).build_jobs([dict(ROLE, description=[
            '负责工厂量产测试系统开发，制定测试方案，验证测试设备，改善测试稳定性。',
            '负责试产导入、测试数据分析和良率提升，开展GR&R量测系统分析。'])])[0]
        stats=score_jobs([job],profile)
        self.assertEqual(job.extra['role_fit']['family'],'mte')
        self.assertGreaterEqual(job.match_stage1_score,54)
        self.assertIn('量产/制造测试工程',job.matched_skills)

    def test_chinese_equipment_sales_is_still_gated(self):
        from jobseeker.matching import build_profile, score_jobs
        job=Job(source='suunto',job_id='x',title='测试设备销售工程师',description='负责工厂测试系统销售与客户拓展，讨论量产测试需求。')
        score_jobs([job],build_profile('Manufacturing test engineer, test station, NPI, GR&R'))
        self.assertEqual(job.match_score,0)
        self.assertTrue(job.match_gate)


class ChineseEvidenceTests(unittest.TestCase):
    def matrix(self):
        return [
            dict(kind='responsibility',status='direct',jd_quote='制定量产测试方案',resume_quote='Own production test stations and test plans.',explanation='测试方案有直接经验'),
            dict(kind='responsibility',status='transferable',jd_quote='优化测试稳定性',resume_quote='Run GR&R and station correlation.',explanation='量测认证经验可迁移'),
            dict(kind='essential',status='direct',jd_quote='本科及以上',resume_quote='Bachelor of Electronic Information Engineering.',explanation='学历有原文依据'),
            dict(kind='essential',status='unknown',jd_quote='5年以上',resume_quote='',explanation='不足以证明五年以上专项经验'),
        ]

    def test_complete_short_chinese_requirements_keep_provenance_and_caps(self):
        from jobseeker.evidence import evaluate_evidence
        data=self.matrix();jd='。'.join(row['jd_quote'] for row in data);resume=' '.join(row['resume_quote'] for row in data)
        result=evaluate_evidence(data,jd,resume)
        self.assertIsNotNone(result)
        self.assertLessEqual(result['score'],69)
        self.assertTrue(result['caps'])

    def test_fabricated_short_chinese_quote_is_still_rejected(self):
        from jobseeker.evidence import evaluate_evidence
        data=self.matrix();jd='。'.join(row['jd_quote'] for row in data);resume=' '.join(row['resume_quote'] for row in data)
        data[2]['jd_quote']='硕士及以上'
        self.assertIsNone(evaluate_evidence(data,jd,resume))

    def test_tiny_keywords_do_not_become_citations(self):
        from jobseeker.evidence import _citation_has_substance
        self.assertFalse(_citation_has_substance('测试'))
        self.assertFalse(_citation_has_substance('Python'))
        self.assertFalse(_citation_has_substance('BS degree'))
        self.assertTrue(_citation_has_substance('本科及以上'))
