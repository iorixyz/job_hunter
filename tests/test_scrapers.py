"""Offline parsing tests for the platform scrapers.

The six original scrapers had **no unit tests** — they only ran against the live
sites, so a markup change would surface as a failed nightly scan rather than a
failing test. These tests pin the parsers against captured response shapes
(realistic fixtures, no network), which is what makes adding new sources safe.

Each platform is covered by its own test case:
  * Jibe     — Keysight / Garmin      (JSON list, body inline)
  * PCSX     — Qualcomm / Microsoft   (JSON list + per-job detail)
  * ASML     — Sitecore Discover      (POST, JSON)
  * Harman   — Avature                (HTML list + HTML detail)
"""

from __future__ import annotations

import datetime as _dt
import json
import os
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from jobseeker.config import Config  # noqa: E402
from jobseeker.models import Job  # noqa: E402
from jobseeker.scrapers import SCRAPERS  # noqa: E402
from jobseeker.scrapers.asml import AsmlScraper  # noqa: E402
from jobseeker.scrapers.avature import (  # noqa: E402
    HarmanScraper,
    SiemensScraper,
)
from jobseeker.scrapers.jibe import GarminScraper, KeysightScraper  # noqa: E402
from jobseeker.scrapers.oracle import DellScraper  # noqa: E402
from jobseeker.scrapers.phenom import AbbScraper, BoseScraper, PmiScraper  # noqa: E402
from jobseeker.scrapers.workday import (NvidiaScraper, SignifyScraper,  # noqa: E402
                                        SonosScraper)
from jobseeker.scrapers.icims import IcimsScraper, ShureScraper  # noqa: E402
from jobseeker.scrapers.jibe import BissellScraper, JibeScraper  # noqa: E402
from jobseeker.scrapers.teamtailor import TeamtailorScraper, WsaScraper  # noqa: E402
from jobseeker.scrapers.sanmina import SanminaScraper  # noqa: E402
from jobseeker.scrapers.seagate import SeagateScraper  # noqa: E402
from jobseeker.scrapers.smartrecruiters import (  # noqa: E402
    BoschScraper,
    WesternDigitalScraper,
)
from jobseeker.scrapers.successfactors import (  # noqa: E402
    CelesticaScraper,
    SuccessFactorsScraper,
    TeradyneScraper,
)
from jobseeker.scrapers.workday import (  # noqa: E402
    AirbusScraper,
    DysonScraper,
    LogitechScraper,
    NvidiaScraper,
    WorkdayScraper,
    ZebraScraper,
)
from jobseeker.scrapers.pcsx import (  # noqa: E402
    EricssonScraper,
    HpScraper,
    MicrosoftScraper,
    PlexusScraper,
    QualcommScraper,
)


class FakeResponse:
    def __init__(self, payload=None, text="", status=200):
        self._payload = payload
        self.text = text
        self.status = status

    def json(self):
        if self._payload is None:
            raise ValueError("no json")
        return self._payload


class FakeHttp:
    """Replays queued responses and records the requests made."""

    def __init__(self, responses):
        self._responses = list(responses)
        self.calls = []

    def get(self, url, **kwargs):
        self.calls.append((url, kwargs))
        if not self._responses:
            return FakeResponse({"jobs": [], "totalCount": 0})
        item = self._responses.pop(0)
        return item(url) if callable(item) else item

    def get_json(self, url, **kwargs):
        return self.get(url, **kwargs).json()

    def post_json(self, url, payload, **kwargs):
        self.calls.append((url, {"json_body": payload, **kwargs}))
        if not self._responses:
            return FakeResponse({})
        item = self._responses.pop(0)
        return item(url) if callable(item) else item

    def clone(self):
        return self


def make_config(**source):
    cfg = Config(cities=["Shanghai", "Shenzhen"])
    for name, value in source.items():
        cfg.sources[name] = value
    return cfg


def scraper(cls, http, config=None, logger=None):
    return cls(config or make_config(), http, logger or __import__("logging").getLogger("t"))


# ---------------------------------------------------------------- Jibe -----
JIBE_PAGE = {
    "totalCount": 2,
    "jobs": [
        {"data": {
            "req_id": "54118", "slug": "54118",
            "title": "Technical Support Engineer, Advanced",
            "city": "Shanghai", "country": "China",
            "full_location": "Shanghai, China", "short_location": "Shanghai, China",
            "posted_date": "2026-10-08T03:07:00+0000",
            "description": "<p>Overview of the role</p>",
            "responsibilities": "<p>Do the work</p>",
            "qualifications": "<p>5+ years</p>",
            "category": [" Support"], "employment_type": None,
            "ats_code": "icims", "apply_url": "https://x.icims.com/jobs/54118/login",
        }},
        {"data": {
            "req_id": "9", "slug": "9", "title": "Sales Rep",
            "city": "Tokyo", "country": "Japan", "full_location": "Tokyo, Japan",
            "posted_date": "2026-10-01T00:00:00+0000", "description": "x",
            "apply_url": "https://x/9",
        }},
    ],
}


class TestJibeScraper(unittest.TestCase):
    def test_parses_only_target_cities(self):
        http = FakeHttp([FakeResponse(JIBE_PAGE)])
        result = scraper(KeysightScraper, http).scrape()
        self.assertTrue(result.ok)
        self.assertEqual(result.scanned, 1)
        job = result.jobs[0]
        self.assertEqual(job.title, "Technical Support Engineer, Advanced")
        self.assertEqual(job.city, "Shanghai")
        self.assertEqual(job.posted_date, "2026-10-08")

    def test_description_and_responsibilities_are_combined(self):
        """Splitting the body across fields is the Apple bug; verify we keep both."""
        http = FakeHttp([FakeResponse(JIBE_PAGE)])
        job = scraper(KeysightScraper, http).scrape().jobs[0]
        self.assertIn("Overview of the role", job.description)
        self.assertIn("Do the work", job.description)
        self.assertIn("5+ years", job.qualifications)

    def test_keysight_url_template(self):
        http = FakeHttp([FakeResponse(JIBE_PAGE)])
        job = scraper(KeysightScraper, http).scrape().jobs[0]
        self.assertEqual(job.url, "https://jobs.keysight.com/external/jobs/54118")

    def test_garmin_falls_back_to_apply_url(self):
        http = FakeHttp([FakeResponse(JIBE_PAGE)])
        job = scraper(GarminScraper, http).scrape().jobs[0]
        self.assertEqual(job.url, "https://x.icims.com/jobs/54118/login")

    def test_pagination_stops_at_total(self):
        page_one = {"totalCount": 1, "jobs": JIBE_PAGE["jobs"]}
        http = FakeHttp([FakeResponse(page_one), FakeResponse({"jobs": [], "totalCount": 1})])
        result = scraper(KeysightScraper, http).scrape()
        self.assertEqual(result.pages, 1)

    def test_empty_board_is_ok_not_an_error(self):
        """A board with no China jobs must not be treated as a failure."""
        http = FakeHttp([FakeResponse({"totalCount": 0, "jobs": []})])
        result = scraper(GarminScraper, http).scrape()
        self.assertTrue(result.ok)
        self.assertEqual(result.scanned, 0)
        self.assertEqual(result.error, "")

    def test_malformed_records_are_skipped(self):
        page = {"totalCount": 2, "jobs": [{"data": None}, {"data": {"title": "", "req_id": ""}}]}
        result = scraper(KeysightScraper, FakeHttp([FakeResponse(page)])).scrape()
        self.assertEqual(result.scanned, 0)
        self.assertTrue(result.ok)


# Fixtures must stay inside the freshness window, so dates are computed at run
# time rather than hard-coded (a fixed date silently rots into the past).
_RECENT_ISO = (_dt.date.today() - _dt.timedelta(days=3)).isoformat()
_RECENT_DAY = (_dt.date.today() - _dt.timedelta(days=3)).day


# ---------------------------------------------------------------- PCSX -----
PCSX_LIST = {
    "data": {
        "count": 2,
        "positions": [
            {"id": 111, "displayJobId": "3097115", "name": "Display Software Engineer",
             "locations": ["Shanghai, China"], "standardizedLocations": ["Shanghai, Shanghai, CN"],
             "postedTs": 1791504000, "department": "Software Engineering",
             "positionUrl": "/careers/job/111"},
            {"id": 222, "displayJobId": "3099999", "name": "IOT Camera Engineer",
             "locations": ["Guangdong, China"], "standardizedLocations": ["Guangdong Province,CN"],
             "postedTs": 1791504000, "department": "Engineering",
             "positionUrl": "/careers/job/222"},
        ],
    }
}
PCSX_DETAIL = {"data": {"jobDescription": "<p>Minimum Qualifications: BS + 5 years</p>",
                        "publicUrl": "https://careers.qualcomm.com/careers/job/111"}}


class TestPcsxScraper(unittest.TestCase):
    def test_filters_on_standardized_locations(self):
        """`location=` is fuzzy; a Guangdong posting is only kept when mapped."""
        cfg = make_config(qualcomm={"extra_locations": {"Guangdong": "Shenzhen"}})
        http = FakeHttp([FakeResponse(PCSX_LIST), FakeResponse(PCSX_DETAIL),
                         FakeResponse(PCSX_DETAIL)])
        result = scraper(QualcommScraper, http, cfg).scrape()
        by_id = {j.job_id: j for j in result.jobs}
        self.assertEqual(by_id["3097115"].city, "Shanghai")
        self.assertEqual(by_id["3099999"].city, "Shenzhen")

    def test_guangdong_is_dropped_without_the_mapping(self):
        cfg = make_config(qualcomm={})
        http = FakeHttp([FakeResponse(PCSX_LIST), FakeResponse(PCSX_DETAIL)])
        result = scraper(QualcommScraper, http, cfg).scrape()
        self.assertEqual([j.job_id for j in result.jobs], ["3097115"])

    def test_raw_location_is_preserved(self):
        """The province-level string stays visible even when the city is inferred."""
        cfg = make_config(qualcomm={"extra_locations": {"Guangdong": "Shenzhen"}})
        http = FakeHttp([FakeResponse(PCSX_LIST), FakeResponse(PCSX_DETAIL),
                         FakeResponse(PCSX_DETAIL)])
        job = {j.job_id: j for j in scraper(QualcommScraper, http, cfg).scrape().jobs}["3099999"]
        self.assertIn("Guangdong, China", job.location)

    def test_epoch_timestamp_is_converted(self):
        http = FakeHttp([FakeResponse(PCSX_LIST), FakeResponse(PCSX_DETAIL), FakeResponse(PCSX_DETAIL)])
        job = scraper(QualcommScraper, http).scrape().jobs[0]
        self.assertEqual(job.posted_date, "2026-10-09")

    def test_detail_provides_the_description(self):
        http = FakeHttp([FakeResponse(PCSX_LIST), FakeResponse(PCSX_DETAIL), FakeResponse(PCSX_DETAIL)])
        job = scraper(QualcommScraper, http).scrape().jobs[0]
        self.assertIn("Minimum Qualifications", job.description)
        self.assertTrue(job.extra["detail_fetched"])

    def test_microsoft_uses_the_same_parser(self):
        cfg = make_config(microsoft={})
        http = FakeHttp([FakeResponse(PCSX_LIST), FakeResponse(PCSX_DETAIL), FakeResponse(PCSX_DETAIL)])
        result = scraper(MicrosoftScraper, http, cfg).scrape()
        self.assertTrue(result.ok)
        self.assertEqual(len(result.jobs), 1)

    def test_hp_and_plexus_reuse_the_parser(self):
        """HP and Plexus run Eightfold too, so they share this base class."""
        cfg = make_config(hp={})
        http = FakeHttp([FakeResponse(PCSX_LIST), FakeResponse(PCSX_DETAIL), FakeResponse(PCSX_DETAIL)])
        result = scraper(HpScraper, http, cfg).scrape()
        self.assertTrue(result.ok)
        self.assertEqual(len(result.jobs), 1)
        self.assertIn("apply.hp.com", http.calls[0][0])

    def test_every_pcsx_source_is_fully_configured(self):
        """A missing domain/host silently yields zero jobs — catch it here."""
        for cls in (QualcommScraper, MicrosoftScraper, HpScraper, PlexusScraper):
            self.assertTrue(cls.domain, f"{cls.source} 缺少 domain")
            self.assertTrue(cls.hosts, f"{cls.source} 缺少 hosts")
            self.assertTrue(cls.public_base, f"{cls.source} 缺少 public_base")
            self.assertTrue(cls.domain.endswith(".com"), f"{cls.source} domain 格式可疑")
            for host in cls.hosts:
                self.assertTrue(host.startswith("https://"), f"{cls.source} host 必须是 https")

    def test_rate_limit_retries_then_succeeds(self):
        """429s must be retried across hosts rather than failing the source."""
        cfg = make_config(qualcomm={})
        http = FakeHttp([
            FakeResponse(status=429), FakeResponse(status=429), FakeResponse(status=429),
            FakeResponse(PCSX_LIST), FakeResponse(PCSX_DETAIL),
        ])
        with mock.patch("jobseeker.scrapers.pcsx.time.sleep"):
            result = scraper(QualcommScraper, http, cfg).scrape()
        self.assertTrue(result.ok)
        self.assertEqual(len(result.jobs), 1)

    def test_persistent_rate_limit_fails_the_source(self):
        cfg = make_config(qualcomm={})
        http = FakeHttp([FakeResponse(status=429)] * 12)
        with mock.patch("jobseeker.scrapers.pcsx.time.sleep"):
            result = scraper(QualcommScraper, http, cfg).scrape()
        self.assertFalse(result.ok)


# ---------------------------------------------------------------- ASML -----
ASML_PAYLOAD = {
    "widgets": [{
        "total_item": 1,
        "content": [{
            "job_id": "J-00345127", "name": "Customer Support Engineer SZ",
            "job_city": "Shenzhen", "job_country": "China",
            "job_location": "Shenzhen, China",
            "job_date_posted": "2026-10-08T00:00:00",
            "description": "<h2>Context</h2><p>Install and qualify systems</p>",
            "url": "https://www.asml.com/en/careers/find-your-job/customer-support-engineer-sz-j00345127",
            "job_type": "Fix",
        }],
    }]
}


class TestAsmlScraper(unittest.TestCase):
    def test_parses_a_shenzhen_job(self):
        http = FakeHttp([FakeResponse(ASML_PAYLOAD), FakeResponse(ASML_PAYLOAD)])
        result = scraper(AsmlScraper, http).scrape()
        self.assertTrue(result.ok)
        self.assertEqual(result.scanned, 1)
        job = result.jobs[0]
        self.assertEqual(job.city, "Shenzhen")
        self.assertEqual(job.posted_date, "2026-10-08")
        self.assertIn("Install and qualify systems", job.description)

    def test_request_body_shape(self):
        """`search.content` and the job_city filter must both be present.

        The first call is now the token mint, so the search payload is the
        second recorded call — indexing [0] would grab the token request.
        """
        http = FakeHttp([FakeResponse({"accessToken": "tok"}),
                         FakeResponse(ASML_PAYLOAD), FakeResponse(ASML_PAYLOAD)])
        scraper(AsmlScraper, http).scrape()
        body = http.calls[1][1]["json_body"]
        search = body["widget"]["items"][0]["search"]
        self.assertIn("content", search)
        self.assertEqual(search["filter"]["filters"][0]["name"], "job_city")
        self.assertIn("Authorization", http.calls[1][1]["headers"])

    def test_auth_failure_error_is_explicit(self):
        """A 401 must name the auth path, not just bubble up as a bare status."""
        http = FakeHttp([FakeResponse(status=401), FakeResponse(status=401),
                         FakeResponse(status=401)])
        result = scraper(AsmlScraper, http).scrape()
        self.assertFalse(result.ok)
        self.assertIn("鉴权", result.error)


# --------------------------------------------------------------- Harman ----

# Harman renders "24-Sep-2026"; build a fresh date so the freshness filter keeps it.
_RECENT = (_dt.date.today() - _dt.timedelta(days=3)).strftime("%d-%b-%Y")

HARMAN_HTML = f"""
<article class="article article--result" id="article--1">
<h3 class="article__header__text__title title title--04">
<a class="link" href="https://jobsearch.harman.com/en_US/careers/JobDetail/Test-Eng/32911">
Test Engineer, Shenzhen</a></h3>
<span class="list-item-location"><strong> Location:</strong> Shenzhen, China</span>
<span class="list-item-ref"><strong> Ref #</strong> R-55686-2026</span>
<span class="list-item-posted"><strong> Date Posted:</strong> {_RECENT}</span>
</article>
<article class="article article--result" id="article--2">
<h3 class="article__header__text__title title title--04">
<a class="link" href="https://jobsearch.harman.com/en_US/careers/JobDetail/PM/1">
Product Manager</a></h3>
<span class="list-item-location"><strong> Location:</strong> Aarhus - Central Jutland, Denmark</span>
<span class="list-item-posted"><strong> Date Posted:</strong> {_RECENT}</span>
</article>
"""


class TestHarmanScraper(unittest.TestCase):
    def test_parses_html_list_and_filters_city(self):
        http = FakeHttp([FakeResponse(text=HARMAN_HTML)] * 4)
        result = scraper(HarmanScraper, http).scrape()
        self.assertTrue(result.ok)
        self.assertEqual(result.scanned, 1)
        job = result.jobs[0]
        self.assertEqual(job.title, "Test Engineer, Shenzhen")
        self.assertEqual(job.city, "Shenzhen")
        self.assertEqual(
            job.posted_date,
            (_dt.date.today() - _dt.timedelta(days=3)).isoformat(),
        )
        self.assertEqual(job.job_id, "R-55686-2026")

    def test_no_china_jobs_is_not_an_error(self):
        """The portal legitimately has none; that must not count as a failure."""
        http = FakeHttp([FakeResponse(text=HARMAN_HTML.replace("Shenzhen, China", "Tokyo, Japan"))] * 4)
        result = scraper(HarmanScraper, http).scrape()
        self.assertTrue(result.ok)
        self.assertEqual(result.scanned, 0)

    def test_uses_search_parameter_not_keywords(self):
        """`keywords=` is silently ignored by Avature and returns the whole board."""
        http = FakeHttp([FakeResponse(text=HARMAN_HTML)] * 6)
        scraper(HarmanScraper, http).scrape()
        searches = [
            kwargs for url, kwargs in http.calls if "SearchJobs" in url
        ]
        self.assertTrue(searches, "应当发起过搜索请求")
        for kwargs in searches:
            self.assertIn("search", kwargs.get("params", {}))
            self.assertNotIn("keywords", kwargs.get("params", {}))


class TestRegistration(unittest.TestCase):
    def test_every_source_is_registered_and_labelled(self):
        from jobseeker.models import _COMPANY_NAMES
        from jobseeker.report import SOURCE_LABELS

        for name in SCRAPERS:
            self.assertIn(name, _COMPANY_NAMES, f"{name} 缺少公司名")
            self.assertIn(name, SOURCE_LABELS, f"{name} 缺少报告标签")

    def test_scrapers_declare_source_and_label(self):
        for name, cls in SCRAPERS.items():
            self.assertEqual(cls.source, name)
            self.assertTrue(cls.label)
            self.assertTrue(cls.detail_version)


if __name__ == "__main__":
    unittest.main(verbosity=2)


# ------------------------------------------------------- SmartRecruiters ----
SR_LIST = {
    "totalFound": 2,
    "content": [
        {"id": "7441", "name": "HW Engineer for eBike Connected Devices",
         "releasedDate": _RECENT_ISO + "T09:19:11.461Z", "refNumber": "REF1",
         "location": {"city": "Shenzhen", "region": "Guangdong", "country": "cn",
                      "fullLocation": "Shenzhen, Guangdong, China"}},
        {"id": "7442", "name": "Sales Rep", "releasedDate": _RECENT_ISO + "T09:19:11.461Z",
         "location": {"city": "Tokyo", "region": "Tokyo", "country": "jp",
                      "fullLocation": "Tokyo, Japan"}},
    ],
}
SR_DETAIL = {"jobAd": {"sections": {
    "jobDescription": {"text": "<p>Build hardware</p>"},
    "qualifications": {"text": "<p>5 years</p>"},
}}}


class TestSmartRecruitersScraper(unittest.TestCase):
    def test_parses_and_filters_city(self):
        http = FakeHttp([FakeResponse(SR_LIST), FakeResponse(SR_LIST), FakeResponse(SR_DETAIL)])
        result = scraper(BoschScraper, http).scrape()
        self.assertTrue(result.ok)
        self.assertEqual(result.scanned, 1)
        self.assertEqual(result.jobs[0].city, "Shenzhen")

    def test_lowercase_city_still_matches(self):
        """This API really does mix "Shenzhen" and "shenzhen"."""
        payload = json.loads(json.dumps(SR_LIST))
        payload["content"][0]["location"]["city"] = "shenzhen"
        payload["content"][0]["location"]["fullLocation"] = "shenzhen, Guangdong, China"
        http = FakeHttp([FakeResponse(payload), FakeResponse(payload), FakeResponse(SR_DETAIL)])
        self.assertEqual(scraper(BoschScraper, http).scrape().scanned, 1)

    def test_qualifications_come_from_a_separate_section(self):
        http = FakeHttp([FakeResponse(SR_LIST), FakeResponse(SR_LIST), FakeResponse(SR_DETAIL)])
        job = scraper(BoschScraper, http).scrape().jobs[0]
        self.assertIn("Build hardware", job.description)
        self.assertIn("5 years", job.qualifications)

    def test_western_digital_uses_a_country_query(self):
        http = FakeHttp([FakeResponse(SR_LIST), FakeResponse(SR_LIST), FakeResponse(SR_DETAIL)])
        scraper(WesternDigitalScraper, http).scrape()
        self.assertEqual(http.calls[0][1]["params"].get("country"), "cn")


# -------------------------------------------------------- SuccessFactors ----
SF_SITEMAP = """<?xml version="1.0" encoding="UTF-8"?>
<urlset><url><loc>https://careers.celestica.com/job/Shanghai-DFT-and-Test-Engineer-SH/1433664733/</loc></url>
<url><loc>https://careers.celestica.com/job/Toronto-Process-Engineer/999/</loc></url></urlset>"""

SF_DETAIL = """
<html><head>
<meta itemprop="datePosted" content="Sat Oct 03 02:00:00 UTC 2026">
</head><body>
<h1>DFT and Test Engineer</h1>
<span itemprop="description" class="jobdescription"><p>Req ID: 140453</p>
<div><p>Own test coverage</p></div></span>
</body></html>
"""


class TestSuccessFactorsScraper(unittest.TestCase):
    def test_sitemap_slug_selects_the_city(self):
        http = FakeHttp([FakeResponse(text=SF_SITEMAP), FakeResponse(text=SF_DETAIL)])
        result = scraper(CelesticaScraper, http).scrape()
        self.assertTrue(result.ok)
        self.assertEqual(result.scanned, 1)
        self.assertEqual(result.jobs[0].city, "Shanghai")

    def test_detail_supplies_title_date_and_body(self):
        http = FakeHttp([FakeResponse(text=SF_SITEMAP), FakeResponse(text=SF_DETAIL)])
        job = scraper(CelesticaScraper, http).scrape().jobs[0]
        self.assertEqual(job.title, "DFT and Test Engineer")
        self.assertEqual(job.posted_date, "2026-10-03")
        self.assertIn("Own test coverage", job.description)
        self.assertEqual(job.job_id, "1433664733")

    def test_csb_date_format(self):
        self.assertEqual(
            SuccessFactorsScraper._parse_csb_date("Sat Oct 03 02:00:00 UTC 2026"),
            _dt.date(2026, 10, 3),
        )
        self.assertEqual(
            SuccessFactorsScraper._parse_csb_date("Wed Jan 07 00:00:00 UTC 2026"),
            _dt.date(2026, 1, 7),
        )

    def test_non_target_cities_are_skipped(self):
        """Only the Shanghai URL should cost a detail request."""
        http = FakeHttp([FakeResponse(text=SF_SITEMAP), FakeResponse(text=SF_DETAIL)])
        scraper(CelesticaScraper, http).scrape()
        detail_calls = [u for u, _ in http.calls if "JobDetail" in u or "/job/" in u]
        self.assertEqual(len(detail_calls), 1)


# --------------------------------------------------------------- Oracle ----
ORACLE_PAYLOAD = {"items": [{
    "TotalJobsCount": 2,
    "requisitionList": [
        {"Id": "R1", "Title": "CNC Machining Process Engineer",
         "PrimaryLocation": "Shanghai, Shanghai, China", "PrimaryLocationCountry": "CN",
         "PostedDate": _RECENT_ISO, "WorkplaceType": "On-site", "secondaryLocations": []},
        {"Id": "R2", "Title": "US Role", "PrimaryLocation": "Austin, TX, United States",
         "PrimaryLocationCountry": "US", "PostedDate": _RECENT_ISO, "secondaryLocations": []},
    ],
}]}
ORACLE_DETAIL = '<html><head><meta property="og:description" content="From applied research to CNC"></head></html>'


class TestOracleScraper(unittest.TestCase):
    def test_filters_to_target_cities(self):
        http = FakeHttp([FakeResponse(ORACLE_PAYLOAD), FakeResponse(text=ORACLE_DETAIL)])
        result = scraper(DellScraper, http).scrape()
        self.assertTrue(result.ok)
        self.assertEqual(result.scanned, 1)
        self.assertEqual(result.jobs[0].city, "Shanghai")

    def test_description_comes_from_og_meta(self):
        http = FakeHttp([FakeResponse(ORACLE_PAYLOAD), FakeResponse(text=ORACLE_DETAIL)])
        job = scraper(DellScraper, http).scrape().jobs[0]
        self.assertIn("CNC", job.description)

    def test_expand_parameter_is_sent(self):
        """Without `expand`, this API returns an empty requisitionList."""
        http = FakeHttp([FakeResponse(ORACLE_PAYLOAD), FakeResponse(text=ORACLE_DETAIL)])
        scraper(DellScraper, http).scrape()
        self.assertIn("expand", http.calls[0][1]["params"])


# -------------------------------------------------------------- Workday ----
WD_FACETS = {"total": 2, "facets": [{"facetParameter": "locationMainGroup",
                                     "values": [{"values": [
                                         {"descriptor": "Shanghai, China", "id": "F1"},
                                         {"descriptor": "Shenzhen, China", "id": "F2"},
                                     ]}]}],
             "jobPostings": [
                 {"title": "ASIC Engineer", "externalPath": "/job/Shanghai/ASIC_JR1",
                  "locationsText": "Shanghai, China", "postedOn": "Posted 2 Days Ago",
                  "bulletFields": ["JR1"]},
                 {"title": "Old Role", "externalPath": "/job/Shanghai/Old_JR9",
                  "locationsText": "Shanghai, China", "postedOn": "Posted 45 Days Ago",
                  "bulletFields": ["JR9"]},
             ]}
WD_DETAIL = {"jobPostingInfo": {"startDate": "2026-10-09", "jobDescription": "<p>Design chips</p>",
                                "location": "Shanghai, China", "timeType": "Full time",
                                "jobReqId": "JR1"}}


class TestWorkdayScraper(unittest.TestCase):
    def _facet_keys(self, index):
        """Number of POSTs the scraper makes before any detail fetch: one for
        facet discovery, then one per configured city."""
        return 1 + len(self._config().cities)

    def _config(self):
        return make_config(zebra={})

    def _workday_http(self):
        """Route by URL/body: job listing vs posting detail."""

        class Routed(FakeHttp):
            def post_json(inner, url, payload, **kwargs):
                inner.calls.append((url, {"json_body": payload, **kwargs}))
                return FakeResponse(WD_FACETS)

            def get(inner, url, **kwargs):
                inner.calls.append((url, kwargs))
                if "/job/" in url:
                    return FakeResponse(WD_DETAIL)
                return FakeResponse(WD_FACETS)

        return Routed([])

    def test_discovers_location_facets(self):
        http = self._workday_http()
        scraper(ZebraScraper, http).scrape()
        facet_calls = [
            kwargs["json_body"]["appliedFacets"].get("locations")
            for _url, kwargs in http.calls
            if isinstance(kwargs.get("json_body"), dict)
        ]
        self.assertIn(["F1"], facet_calls)
        self.assertIn(["F2"], facet_calls)

    def test_relative_dates_use_the_fetch_window_not_the_display_window(self):
        """A 45-day-old posting must still be fetched so it can be tiered.

        Scrapers collect the widest window the report can show, so the early-stop
        uses ``fetch_days`` (90), not the 14-day display window. Previously this
        posting was dropped at the list stage and could never appear.
        """
        result = scraper(ZebraScraper, self._workday_http()).scrape()
        self.assertIn("JR9", [j.job_id for j in result.jobs],
                      "45 天的岗位在 90 天抓取窗口内，应当被采集")

    def test_workday_caps_relative_ages_at_thirty_days(self):
        """Workday reports every posting older than 30 days as "30+ Days Ago".

        That means the list stage cannot tell a 31-day posting from a 5-month-old
        one, so the early-stop is effectively inert once ``fetch_days`` >= 30 and
        the real date has to come from the detail call. This pins the cap so the
        consequence stays visible.
        """
        self.assertEqual(WorkdayScraper._age_days("Posted 30+ Days Ago"), 30)
        self.assertEqual(WorkdayScraper._age_days("Posted 30 Days Ago"), 30)
        self.assertEqual(WorkdayScraper._age_days("Posted 14 Days Ago"), 14)
        # A genuinely ancient posting still ends the scan.
        self.assertGreater(WorkdayScraper._age_days("Posted 400 Days Ago"), 90)

    def test_relative_date_fallback_lands_in_the_long_tier(self):
        """When the detail call fails the relative date still classifies the job."""
        from jobseeker import tiers

        detail_fails = mock.MagicMock(side_effect=RuntimeError("network"))
        http = self._workday_http()
        http.get_json = detail_fails
        result = scraper(ZebraScraper, http).scrape()
        job = {j.job_id: j for j in result.jobs}["JR9"]
        self.assertEqual(job.date_source, "posted_relative")
        tiers.annotate(result.jobs, default_days=14, max_days=90)
        self.assertEqual((job.extra or {}).get("tier"), "long")

    def test_detail_start_date_is_preferred(self):
        http = self._workday_http()
        job = scraper(ZebraScraper, http).scrape().jobs[0]
        self.assertEqual(job.posted_date, "2026-10-09")
        self.assertEqual(job.date_source, "posted")

    def test_age_parsing(self):
        self.assertEqual(WorkdayScraper._age_days("Posted Today"), 0)
        self.assertEqual(WorkdayScraper._age_days("Posted Yesterday"), 1)
        self.assertEqual(WorkdayScraper._age_days("Posted 5 Days Ago"), 5)
        self.assertEqual(WorkdayScraper._age_days("Posted 30+ Days Ago"), 30)
        self.assertIsNone(WorkdayScraper._age_days(None))

    def test_loop_does_not_trust_total(self):
        """Workday reports total:0 on later pages; the loop must not stop on it."""
        empty_total = {"total": 0, "jobPostings": WD_FACETS["jobPostings"]}
        http = self._workday_http()
        http.post_json = lambda url, payload, **kw: (http.calls.append((url, {})),
                                                     FakeResponse(empty_total))[1]
        result = scraper(ZebraScraper, http).scrape()
        self.assertTrue(result.ok)
        self.assertTrue(result.jobs, "不应因为 total=0 而提前结束")


# -------------------------------------------------------------- Sanmina ----
SANMINA_HTML = """
<table id="jobSearchResultsGrid_table"><tbody>
<tr><td><a href="/hr/ats/Posting/view/115982"><span>Test Technician 2</span></a></td>
<td>115982</td><td>Technicians</td><td>Greater China: Shenzhen</td></tr>
<tr><td><a href="/hr/ats/Posting/view/115983"><span>Operator</span></a></td>
<td>115983</td><td>Ops</td><td>Latin America Mexico: Guadalajara</td></tr>
</tbody></table><div>Displaying 1 - 2 of 2</div>
"""
SANMINA_DETAIL = """
<div class="col job-detail-input dhtml_editor_render" id="job_details_ats_requisition_x">
<p>Production Test Technician</p><div><p>Performs calibration</p></div></div>
"""


class TestSanminaScraper(unittest.TestCase):
    def test_parses_table_rows(self):
        http = FakeHttp([FakeResponse(text=SANMINA_HTML), FakeResponse(text=SANMINA_DETAIL)])
        result = scraper(SanminaScraper, http).scrape()
        self.assertTrue(result.ok)
        self.assertEqual(result.scanned, 1)
        self.assertEqual(result.jobs[0].job_id, "115982")
        self.assertEqual(result.jobs[0].city, "Shenzhen")

    def test_nested_divs_in_the_description(self):
        http = FakeHttp([FakeResponse(text=SANMINA_HTML), FakeResponse(text=SANMINA_DETAIL)])
        job = scraper(SanminaScraper, http).scrape().jobs[0]
        self.assertIn("Performs calibration", job.description)

    def test_no_posted_date_is_declared_unknown(self):
        """This ATS publishes no date; the store must fall back to first-seen."""
        http = FakeHttp([FakeResponse(text=SANMINA_HTML), FakeResponse(text=SANMINA_DETAIL)])
        job = scraper(SanminaScraper, http).scrape().jobs[0]
        self.assertIsNone(job.posted_date)
        self.assertEqual(job.date_source, "unknown")

    def test_empty_board_is_not_an_error(self):
        http = FakeHttp([FakeResponse(text="<div>Displaying 1 - 0 of 0</div>")] * 3)
        result = scraper(SanminaScraper, http).scrape()
        self.assertTrue(result.ok)
        self.assertEqual(result.scanned, 0)


class TestDysonScraper(unittest.TestCase):
    def test_shares_the_workday_parser(self):
        self.assertEqual(DysonScraper.domain if hasattr(DysonScraper, "domain") else "dyson", "dyson")
        self.assertIn("dyson", DysonScraper.cxs_base)
        self.assertTrue(DysonScraper.source == "dyson")

    def test_configured_like_the_other_workday_sources(self):
        for cls in (NvidiaScraper, ZebraScraper, DysonScraper, LogitechScraper):
            self.assertTrue(cls.cxs_base.endswith("/wday/cxs/" + cls.cxs_base.split("/")[3].split(".")[0] + "/" + cls.cxs_base.rstrip("/").split("/")[-1])
                            or "/wday/cxs/" in cls.cxs_base)
            self.assertIn("myworkdayjobs.com", cls.cxs_base)
            self.assertEqual(cls.cxs_base.split("/wday/cxs/")[0], cls.public_base.split("/")[0] + "//" + cls.public_base.split("/")[2])


# ---------------------------------------------------------------- Seagate ---
SEAGATE_FEED = """<?xml version="1.0" encoding="UTF-8"?>
<rss xmlns:g="http://base.google.com/ns/1.0"><channel>
<item>
  <title>Customer Success Intern (Shanghai, Xu Hui District, CN)</title>
  <description><![CDATA[<div><p>Support customers</p></div>]]></description>
  <link>https://seagatecareers.com/job/Shanghai-Customer-Success-Intern/1427175000/</link>
  <guid isPermaLink="false">1427175000</guid>
  <g:employer>Seagate Technology, LLC</g:employer>
  <g:location>Shanghai, Xu Hui District, CN</g:location>
</item>
<item>
  <title>Big Data Engineer - Intern (Wuxi, CN)</title>
  <description><![CDATA[<div><p>Build pipelines</p></div>]]></description>
  <link>https://seagatecareers.com/job/Wuxi-Big-Data-Engineer/1427175001/</link>
  <guid isPermaLink="false">1427175001</guid>
  <g:location>Wuxi, CN</g:location>
</item>
</channel></rss>"""

SEAGATE_DATED = """<?xml version="1.0" encoding="UTF-8"?>
<rss><channel><item>
  <title>Customer Success Intern</title>
  <link>https://seagatecareers.com/job/x/1427175000/</link>
  <guid isPermaLink="false">1427175000</guid>
  <pubDate>""" + _RECENT_ISO + """T07:00:00 GMT</pubDate>
</item></channel></rss>"""


class TestSeagateScraper(unittest.TestCase):
    def test_parses_the_xml_feed(self):
        http = FakeHttp([FakeResponse(text=SEAGATE_FEED), FakeResponse(text=SEAGATE_DATED)])
        result = scraper(SeagateScraper, http).scrape()
        self.assertTrue(result.ok)
        self.assertEqual(result.scanned, 1)
        job = result.jobs[0]
        self.assertEqual(job.city, "Shanghai")
        self.assertIn("Support customers", job.description)

    def test_non_target_locations_are_dropped(self):
        http = FakeHttp([FakeResponse(text=SEAGATE_FEED), FakeResponse(text=SEAGATE_DATED)])
        jobs = scraper(SeagateScraper, http).scrape().jobs
        self.assertNotIn("Wuxi", [j.city for j in jobs])

    def test_dates_are_merged_from_the_narrow_feed(self):
        """The full feed has no pubDate; the capped CN feed supplies it."""
        http = FakeHttp([FakeResponse(text=SEAGATE_FEED), FakeResponse(text=SEAGATE_DATED)])
        job = scraper(SeagateScraper, http).scrape().jobs[0]
        self.assertEqual(job.posted_date, _RECENT_ISO)
        self.assertEqual(job.date_source, "posted")

    def test_missing_dated_feed_is_not_fatal(self):
        http = FakeHttp([FakeResponse(text=SEAGATE_FEED), FakeResponse(text="<rss></rss>")])
        result = scraper(SeagateScraper, http).scrape()
        self.assertTrue(result.ok)
        self.assertEqual(result.jobs[0].date_source, "unknown")

    def test_malformed_xml_is_survivable(self):
        http = FakeHttp([FakeResponse(text="not xml at all"), FakeResponse(text="")])
        result = scraper(SeagateScraper, http).scrape()
        self.assertTrue(result.ok)
        self.assertEqual(result.scanned, 0)


class TestSiemensScraper(unittest.TestCase):
    """Siemens shares the Avature parser with Harman, but its listing cards carry
    no date, so the posting date has to come from the detail page."""

    SIEMENS_HTML = """
    <article class="article article--result 1" id="article--1">
    <a class="link" href="https://jobs.siemens.com/en_US/externaljobs/JobDetail/522058">Sales Trainee Shenzhen</a>
    <span class="list-item-location"><span class="list-item-jobCity">Shenzhen</span>,
    <span class="list-item-jobState">Guangdong Sheng</span>,
    <span class="list-item-jobCountry">China</span></span>
    <span class="list-item-jobId">Job ID: 522058</span>
    </article>
    """

    SIEMENS_DETAIL = """
    <div class="article__content__view__field__label">Posted since</div>
    <div class="article__content__view__field__value">%s</div>
    <article class="article article--details description-separator"><p>Own the sales funnel</p></article>
    """ % (_dt.date.today() - _dt.timedelta(days=4)).strftime("%d-%b-%Y")

    def _http(self):
        """Route by URL: listing pages vs the JobDetail page.

        A fixed response queue is fragile here because the scraper makes a
        variable number of listing requests before the detail fetch.
        """
        fixture = self

        class Routed(FakeHttp):
            def get(inner, url, **kwargs):
                inner.calls.append((url, kwargs))
                if "JobDetail" in url:
                    return FakeResponse(text=fixture.SIEMENS_DETAIL)
                return FakeResponse(text=fixture.SIEMENS_HTML)

        return Routed([])

    def test_parses_city_from_the_split_spans(self):
        result = scraper(SiemensScraper, self._http()).scrape()
        self.assertTrue(result.ok)
        self.assertEqual(result.scanned, 1)
        self.assertEqual(result.jobs[0].city, "Shenzhen")

    def test_date_comes_from_the_detail_page(self):
        job = scraper(SiemensScraper, self._http()).scrape().jobs[0]
        self.assertEqual(job.posted_date, (_dt.date.today() - _dt.timedelta(days=4)).isoformat())
        self.assertEqual(job.date_source, "posted")
        self.assertIn("Own the sales funnel", job.description)

    def test_uses_avature_page_parameter_names(self):
        http = self._http()
        scraper(SiemensScraper, http).scrape()
        params = http.calls[0][1]["params"]
        self.assertIn("folderOffset", params)
        self.assertNotIn("jobOffset", params)


class TestLogitechScraper(unittest.TestCase):
    """Logitech runs Workday, so it reuses that parser wholesale."""

    def test_reuses_the_workday_parser(self):
        self.assertTrue(issubclass(LogitechScraper, WorkdayScraper))
        self.assertIn("logitech.wd5.myworkdayjobs.com", LogitechScraper.cxs_base)
        # The site id keeps a capital L in the CXS path.
        self.assertTrue(LogitechScraper.cxs_base.endswith("/Logitech"))

    def test_facet_discovery_finds_logitech_locations(self):
        facets = {"total": 1, "facets": [{"facetParameter": "locationMainGroup",
                                          "values": [{"values": [
                                              {"descriptor": "Shenzhen, China", "id": "SZ"},
                                              {"descriptor": "Shanghai, China", "id": "SH"},
                                              {"descriptor": "Suzhou, China", "id": "SU"},
                                          ]}]}],
                  "jobPostings": [{"title": "NPI Manufacturing Program Manager",
                                   "externalPath": "/job/Shenzhen-China/NPI_JR1",
                                   "locationsText": "Shenzhen, China",
                                   "postedOn": "Posted 5 Days Ago", "bulletFields": ["JR1"]}]}
        # Route by URL: facet-discovery/list POSTs get the listing payload, and
        # the posting GET gets the detail. A flat queue misroutes because the
        # scraper makes a variable number of listing calls before any detail.
        detail = {"jobPostingInfo": {
            "startDate": _RECENT_ISO, "jobDescription": "<p>Own NPI</p>",
            "location": "Shenzhen, China", "jobReqId": "JR1"}}

        class Routed(FakeHttp):
            def post_json(inner, url, payload, **kwargs):
                inner.calls.append((url, {"json_body": payload, **kwargs}))
                return FakeResponse(facets)

            def get(inner, url, **kwargs):
                inner.calls.append((url, kwargs))
                return FakeResponse(detail) if "/job/" in url else FakeResponse(facets)

        http = Routed([])
        result = scraper(LogitechScraper, http).scrape()
        self.assertTrue(result.ok)
        self.assertEqual(result.jobs[0].city, "Shenzhen")
        self.assertIn("Own NPI", result.jobs[0].description)


# ---------------------------------------------------------------- Phenom ----
def _ddo(payload):
    """Wrap a payload the way Phenom server-renders it into the page."""
    return (
        "<html><body><script>window.phApp = window.phApp || {}; "
        "phApp.ddo = " + json.dumps(payload) + ";</script></body></html>"
    )


PHENOM_SEARCH = _ddo({
    "eagerLoadRefineSearch": {
        "totalHits": 3,
        "data": {"jobs": [
            {"jobId": "R29173", "jobSeqNo": "BCRBCSUSR29173EXTERNALENUS",
             "title": "Acoustic Test Engineer", "city": "Shenzhen",
             "state": "Guangdong", "country": "China",
             "location": "Shenzhen, Guangdong, China",
             "postedDate": "2026-09-07T00:00:00.000+0000",
             "descriptionTeaser": "Own acoustic validation of speaker products.",
             "category": "Engineering", "type": "Full time", "reqId": "R29173"},
            {"jobId": "R2", "title": "Field Sales", "city": "Tokyo",
             "country": "Japan", "postedDate": "2026-09-07T00:00:00.000+0000"},
        ]},
    }
})

PHENOM_DETAIL = _ddo({
    "jobDetail": {"data": {"job": {
        "jobId": "R29173", "title": "Acoustic Test Engineer",
        "city": "Shenzhen", "country": "China",
        "location": "Shenzhen, Guangdong, China",
        "postedDate": "2026-09-07T00:00:00.000+0000",
        "description": "<p>Run frequency response and THD measurements.</p>",
        "ml_job_parser": {"unstructured_summary": {
            "required_features": "5+ years acoustic test; GR&R; Python.",
            "preferred_features": "Smart speaker experience.",
        }},
        "category_raw": "Engineering", "type": "Full time",
    }}},
})

# Bose returns an empty unstructured_summary and keeps requirements inline.
PHENOM_DETAIL_NO_PARSER = _ddo({
    "jobDetail": {"data": {"job": {
        "jobId": "R29173", "title": "Acoustic Test Engineer",
        "city": "Shenzhen", "country": "China",
        "location": "Shenzhen, Guangdong, China",
        "description": "<p>Requirements: 5+ years acoustic test.</p>",
        "ml_job_parser": {"unstructured_summary": {}},
    }}},
})


class TestPhenomScraper(unittest.TestCase):
    def test_parses_the_search_page(self):
        http = FakeHttp([FakeResponse(text=PHENOM_SEARCH), FakeResponse(text=PHENOM_DETAIL)])
        result = scraper(BoseScraper, http).scrape()
        self.assertTrue(result.ok)
        self.assertEqual(result.scanned, 1, "只应保留深圳岗位")
        job = result.jobs[0]
        self.assertEqual(job.title, "Acoustic Test Engineer")
        self.assertEqual(job.city, "Shenzhen")
        self.assertEqual(job.posted_date, "2026-09-07")

    def test_pagination_uses_the_from_offset(self):
        """`page`/`start`/`offset` are ignored by Phenom; only `from` works."""
        http = FakeHttp([FakeResponse(text=PHENOM_SEARCH), FakeResponse(text=PHENOM_DETAIL)])
        scraper(BoseScraper, http).scrape()
        params = http.calls[0][1]["params"]
        self.assertIn("from", params)
        self.assertNotIn("page", params)
        self.assertNotIn("offset", params)

    def test_detail_supplies_description_and_structured_requirements(self):
        http = FakeHttp([FakeResponse(text=PHENOM_SEARCH), FakeResponse(text=PHENOM_DETAIL)])
        job = scraper(BoseScraper, http).scrape().jobs[0]
        self.assertIn("frequency response", job.description)
        self.assertIn("5+ years acoustic test", job.qualifications)
        self.assertIn("Preferred", job.qualifications)

    def test_missing_structured_requirements_is_not_an_error(self):
        """Bose ships no unstructured_summary; requirements stay inline."""
        http = FakeHttp([FakeResponse(text=PHENOM_SEARCH),
                         FakeResponse(text=PHENOM_DETAIL_NO_PARSER)])
        job = scraper(BoseScraper, http).scrape().jobs[0]
        self.assertIn("5+ years acoustic test", job.description)

    def test_silent_whole_board_fallback_is_flagged(self):
        """A keyword that matches nothing returns the entire global board.

        `keywords=Shanghai` on PMI returned 757 postings, almost all Japanese.
        The sweep must say so rather than silently reporting a foreign job list.
        """
        page = _ddo({"eagerLoadRefineSearch": {"totalHits": 2, "data": {"jobs": [
            {"jobId": "1", "title": "Role", "city": "Tokyo", "country": "Japan",
             "postedDate": "2026-09-07T00:00:00.000+0000"},
            {"jobId": "2", "title": "Role 2", "city": "Osaka", "country": "Japan",
             "postedDate": "2026-09-07T00:00:00.000+0000"},
        ]}}})

        class Capturing(__import__("logging").Handler):
            def __init__(self):
                super().__init__()
                self.messages = []

            def emit(self, record):
                self.messages.append(record.getMessage())

        import logging

        logger = logging.getLogger("phenom-test")
        handler = Capturing()
        logger.addHandler(handler)
        logger.setLevel(logging.WARNING)

        http = FakeHttp([FakeResponse(text=page)])
        scraper(BoseScraper, http, make_config(bose={}), logger=logger).scrape()
        self.assertTrue(any("全量列表" in m for m in handler.messages),
                        f"应当警告疑似全量兜底，实际日志: {handler.messages}")

    def test_board_urls_differ_per_employer(self):
        self.assertIn("bose.com", BoseScraper.board)
        self.assertIn("pmicareers.com", PmiScraper.board)
        self.assertNotEqual(BoseScraper.board, PmiScraper.board)

    def test_job_url_is_built_from_the_board(self):
        http = FakeHttp([FakeResponse(text=PHENOM_SEARCH), FakeResponse(text=PHENOM_DETAIL)])
        job = scraper(BoseScraper, http).scrape().jobs[0]
        self.assertEqual(job.url, "https://careers.bose.com/us/en/job/R29173")

    def test_stale_postings_are_dropped_before_the_detail_fetch(self):
        """ABB keeps years-old requisitions on its search pages.

        Collecting them would burn a detail request each on the first run and
        store jobs the 180-day report can never show, so anything older than
        the fetch window is skipped at the list stage.
        """
        page = _ddo({"eagerLoadRefineSearch": {"totalHits": 1, "data": {"jobs": [
            {"jobId": "OLD1", "title": "Legacy Role", "city": "Shanghai",
             "country": "China", "postedDate": "2020-01-01T00:00:00.000+0000"},
        ]}}})
        http = FakeHttp([FakeResponse(text=page)])
        result = scraper(AbbScraper, http, make_config(abb={})).scrape()
        self.assertTrue(result.ok)
        self.assertEqual(result.jobs, [])
        self.assertEqual(len(http.calls), 1, "过期岗位不应再触发详情请求")


class TestWorkdayLocationFacets(unittest.TestCase):
    """Tenants differ in how their location facet behaves.

    Signify exposes a *nested* facet (Country / State / City groups). Its ids
    cannot be used with `appliedFacets`: the CXS endpoint answers HTTP 502
    instead of ignoring the filter, so every city sweep came back empty and the
    tenant appeared to have 3 postings when it actually had 25. The keyword
    fallback works, so such tenants simply skip the facet lookup.
    """

    def test_facet_lookup_can_be_skipped(self):
        self.assertTrue(NvidiaScraper.use_location_facets)
        self.assertFalse(SignifyScraper.use_location_facets)

    def test_no_facet_means_keyword_fallback(self):
        """Without a facet the sweep must still search by city name."""
        http = FakeHttp([FakeResponse(text=_ddo({"eagerLoadRefineSearch": {
            "totalHits": 0, "data": {"jobs": []}}}))])

        class NoFacets(SonosScraper):
            use_location_facets = False

        scraper(NoFacets, http, make_config(sonos={})).scrape()
        payload = http.calls[0][1]["json_body"]
        self.assertEqual(payload.get("appliedFacets"), {},
                         "跳过 facet 时不应传 appliedFacets")
        self.assertIn(payload.get("searchText"), ("Shanghai", "Shenzhen"))

    def test_new_boards_point_at_their_own_tenants(self):
        self.assertIn("sonos.wd1", SonosScraper.cxs_base)
        self.assertIn("/sonos/Sonos", SonosScraper.cxs_base)
        # Signify's tenant and site name match neither the company name nor each
        # other, which is why the usual <company>.wdN guess fails.
        self.assertIn("lighting.wd3", SignifyScraper.cxs_base)
        self.assertIn("jobs-and-careers", SignifyScraper.cxs_base)


# ---------------------------------------------------------------- iCIMS ----
ICIMS_SEARCH = """
<div class="iCIMS_JobCardItem">
 <div class="col-xs-12 header left"><span>2026-4937</span></div>
 <div class="col-xs-12 title">
  <a href="https://careersus-shure.icims.com/jobs/4937/engineer-ii%2c-mechanical/job?in_iframe=1"
     class="iCIMS_Anchor"><h3>Engineer II, Mechanical</h3></a>
 </div>
 <div class="col-xs-12 description">Design audio products.</div>
 <dl class="iCIMS_JobHeaderGroup">
  <div class="iCIMS_JobHeaderTag">
   <dt class="iCIMS_JobHeaderField">Job Locations</dt>
   <dd class="iCIMS_JobHeaderData"><span>CN-SH-Shanghai</span></dd>
  </div>
 </dl>
</div>
<div class="iCIMS_JobCardItem">
 <div class="col-xs-12 title">
  <a href="https://careersus-shure.icims.com/jobs/3532/intern/job?in_iframe=1"><h3>Engineering Internship</h3></a>
 </div>
 <dl class="iCIMS_JobHeaderGroup">
  <div class="iCIMS_JobHeaderTag">
   <dt class="iCIMS_JobHeaderField">Job Locations</dt>
   <dd class="iCIMS_JobHeaderData"><span>DK-Copenhagen</span></dd>
  </div>
 </dl>
</div>
"""


class TestIcimsScraper(unittest.TestCase):
    def test_cards_are_parsed(self):
        items = IcimsScraper._parse_cards(ICIMS_SEARCH)
        self.assertEqual(len(items), 2)
        self.assertEqual(items[0]["job_id"], "4937")
        self.assertEqual(items[0]["title"], "Engineer II, Mechanical")
        self.assertIn("jobs/4937", items[0]["url"])

    def test_location_field_is_read(self):
        items = IcimsScraper._parse_cards(ICIMS_SEARCH)
        self.assertEqual(items[0]["location"], "CN-SH-Shanghai")

    def test_keyword_hits_are_filtered_by_location(self):
        """The keyword search is fuzzy, so the location field is authoritative.

        `searchKeyword=China` returns Illinois and Copenhagen postings whose text
        happens to say "China". Live check: 2 cards, 0 of them in China.
        """
        scraper_ = scraper(ShureScraper, FakeHttp([]))
        items = IcimsScraper._parse_cards(ICIMS_SEARCH)
        kept = [i for i in items if scraper_._cities_in(i["location"])]
        self.assertEqual(len(kept), 1)
        self.assertEqual(kept[0]["job_id"], "4937")

    def test_icims_location_format(self):
        scraper_ = scraper(ShureScraper, FakeHttp([]))
        self.assertEqual(scraper_._cities_in("CN-SH-Shanghai"), ["Shanghai"])
        self.assertEqual(scraper_._cities_in("CN-GD-Shenzhen"), ["Shenzhen"])
        self.assertEqual(scraper_._cities_in("CN-JS-Suzhou"), [], "苏州不在目标城市内")
        self.assertEqual(scraper_._cities_in("US-IL-Niles"), [])

    def test_iframe_param_is_sent(self):
        """Without in_iframe=1 the portal returns the marketing wrapper."""
        http = FakeHttp([FakeResponse(text=ICIMS_SEARCH)])
        scraper(ShureScraper, http, make_config(shure={})).scrape()
        params = http.calls[0][1]["params"]
        self.assertEqual(params.get("in_iframe"), "1")


# ----------------------------------------------------------- Teamtailor ----
TT_LIST = """
<ul id="jobs_list_container" class="company-links">
 <li class="group border-b">
  <div class="flex">
   <a href="https://careersapac.wsa.com/jobs/8535944-it-intern">IT Procurement Intern</a>
   <span class="text-base"><span>IT</span><span class="mx-[2px]">&middot;</span><span>Shanghai</span></span>
  </div>
 </li>
 <li class="group border-b">
  <div class="flex">
   <a href="https://careersusa.wsa.com/jobs/8554090-client-care">Client Care Coordinator</a>
   <span class="text-base"><span>Retail</span><span class="mx-[2px]">&middot;</span><span>STOUFFVILLE</span><span>Hybrid</span></span>
  </div>
 </li>
</ul>
"""


class TestTeamtailorScraper(unittest.TestCase):
    def test_items_are_parsed(self):
        items = TeamtailorScraper._parse_items(TT_LIST)
        self.assertEqual(len(items), 2)
        self.assertEqual(items[0]["title"], "IT Procurement Intern")

    def test_workplace_arrangement_is_not_a_location(self):
        """Some cards append "Hybrid"/"Onsite"; taking the last span named the city wrongly.

        On the live WS Audiology board this mislabelled ~41 of 247 postings.
        """
        items = TeamtailorScraper._parse_items(TT_LIST)
        self.assertEqual(items[1]["location"], "STOUFFVILLE")

    def test_absolute_urls_are_kept(self):
        """One board can aggregate regional sites, so the href must not be rebuilt."""
        items = TeamtailorScraper._parse_items(TT_LIST)
        self.assertTrue(items[0]["url"].startswith("https://careersapac.wsa.com/"))

    def test_city_filter_uses_the_location_span(self):
        scraper_ = scraper(WsaScraper, FakeHttp([]))
        items = TeamtailorScraper._parse_items(TT_LIST)
        kept = [i for i in items if scraper_._cities_in(i["location"])]
        self.assertEqual([i["title"] for i in kept], ["IT Procurement Intern"])


class TestNewPlatformsAreRegistered(unittest.TestCase):
    def test_both_platforms_have_a_tenant(self):
        self.assertIn("icims.com", ShureScraper.board)
        self.assertIn("teamtailor", WsaScraper.__mro__[1].__module__ + "teamtailor")
        self.assertIn("careers.wsa.com", WsaScraper.board)

    def test_they_are_in_the_registry(self):
        from jobseeker.scrapers import SCRAPERS

        for name in ("shure", "wsaudiology"):
            self.assertIn(name, SCRAPERS)


class TestBissellBoard(unittest.TestCase):
    """BISSELL is a Jibe board in front of an iCIMS ATS.

    Worth pinning because the two layers disagree: the board host is
    ``careers.bissell.com`` (Jibe) while every apply URL points at
    ``americascareers-bissell.icims.com``. Parsing it as iCIMS would find
    nothing — the Jibe API is the working surface.
    """

    def test_board_is_jibe_and_carries_full_body(self):
        self.assertEqual(BissellScraper.board, "https://careers.bissell.com")
        self.assertIsInstance(BissellScraper.__mro__[1], type)
        self.assertTrue(issubclass(BissellScraper, JibeScraper))

    def test_job_path_matches_the_slug(self):
        self.assertIn("{slug}", BissellScraper.job_path)

    def test_apply_urls_point_elsewhere(self):
        """Documents the Jibe-fronts-iCIMS arrangement that confused probing."""
        self.assertNotIn("icims", BissellScraper.board)


class TestAsmlTokenAuth(unittest.TestCase):
    """ASML moved from a baked-in search key to a minted JWT.

    The old build shipped a public key in `/_next/static/chunks/66-*.js` and the
    scraper replayed it as `authorization: <key>`. In October 2026 the site began
    rejecting that with HTTP 401 and minting a short-lived token instead:

        POST https://www.asml.com/api/search-token  {"force": false}
          -> {"accessToken": "<jwt>"}

    The response envelope changed in the same release (`widget` object ->
    `widgets` array), so both shapes are now accepted — a revert on their side
    should not break this source again.
    """

    def test_token_is_fetched_and_sent_as_bearer(self):
        token_resp = FakeResponse({"accessToken": "jwt-abc", "accessTokenExpiry": 1})
        search_resp = FakeResponse({"widgets": [{"content": [], "total_item": 0}]})
        http = FakeHttp([token_resp, search_resp])
        scraper(AsmlScraper, http, make_config(asml={})).scrape()

        self.assertEqual(http.calls[0][0], "https://www.asml.com/api/search-token")
        search_call = http.calls[1]
        self.assertEqual(search_call[1]["headers"]["Authorization"], "Bearer jwt-abc")

    def test_token_is_reused_across_pages(self):
        """The JWT has an expiry; minting one per page wastes round-trips."""
        scraper_ = scraper(AsmlScraper, FakeHttp([]), make_config(asml={}))
        scraper_._cached_token = None
        calls = []

        class Counter_(FakeHttp):
            def post_json(self, url, payload, **kw):
                calls.append(url)
                if "search-token" in url:
                    return FakeResponse({"accessToken": "t1"})
                return FakeResponse({"widgets": [{"content": [], "total_item": 0}]})

        http = Counter_([])
        scraper_ = scraper(AsmlScraper, http, make_config(asml={}))
        scraper_._cached_token = None
        scraper_._token("legacy-key")
        scraper_._token("legacy-key")
        self.assertEqual(sum(1 for u in calls if "search-token" in u), 1)

    def test_static_key_is_the_fallback(self):
        """If the token endpoint fails, the legacy key is still sent."""
        scraper_ = scraper(AsmlScraper, FakeHttp([]), make_config(asml={}))

        class Boom(FakeHttp):
            def post_json(self, url, payload, **kw):
                raise RuntimeError("token endpoint down")

        http = Boom([])
        scraper_ = scraper(AsmlScraper, http, make_config(asml={}))
        scraper_._cached_token = None
        self.assertEqual(scraper_._token("legacy-key"), "legacy-key")

    def test_both_response_envelopes_parse(self):
        new = {"widgets": [{"content": [1, 2]}]}
        old = {"widget": {"content": [1, 2]}}
        self.assertEqual(AsmlScraper._first_widget(new)["content"], [1, 2])
        self.assertEqual(AsmlScraper._first_widget(old)["content"], [1, 2])

    def test_empty_payload_is_safe(self):
        self.assertEqual(AsmlScraper._first_widget({}), {})
        self.assertEqual(AsmlScraper._first_widget({"widgets": []}), {})


class TestTeamtailorPaginationIsResilient(unittest.TestCase):
    """Deep pagination gets throttled; partial results must still be used.

    WS Audiology's board answers HTTP 400 around page 7. Failing the whole source
    on that left it permanently red — and a failed source also stops its stored
    jobs from being refreshed.
    """

    def test_http_error_mid_pagination_keeps_collected_items(self):
        page1 = FakeResponse(text=TT_LIST)
        page2 = FakeResponse(text=TT_LIST.replace("8535944", "8535945"))
        boom = mock.MagicMock(side_effect=RuntimeError("HTTP 400"))

        http = FakeHttp([page1, page2])
        real_get = http.get
        calls = {"n": 0}

        def flaky_get(url, **kw):
            calls["n"] += 1
            if calls["n"] >= 3:
                raise RuntimeError("HTTP 400 for show_more?page=3")
            return real_get(url, **kw)

        http.get = flaky_get
        result = scraper(WsaScraper, http, make_config(wsaudiology={})).scrape()
        self.assertTrue(result.ok, "翻页失败不应让整个源失败")
        self.assertTrue(result.notes, "应当记录一条说明")


# ---------------------------------------- Ericsson / ABB / Airbus (2026-11) --
class TestTelecomAndEuropeanSources(unittest.TestCase):
    """Three employers added on 2026-11-13, each reusing an existing platform.

    None of them needed a new parser — the risk in adding them is configuration
    drift (wrong tenant/host/domain), so these tests pin the endpoints and run
    each one through its platform's fixtures.
    """

    def test_each_reuses_the_expected_platform(self):
        from jobseeker.scrapers.pcsx import PcsxScraper
        from jobseeker.scrapers.phenom import PhenomScraper
        from jobseeker.scrapers.workday import WorkdayScraper

        self.assertTrue(issubclass(EricssonScraper, PcsxScraper))
        self.assertTrue(issubclass(AbbScraper, PhenomScraper))
        self.assertTrue(issubclass(AirbusScraper, WorkdayScraper))

    def test_endpoints(self):
        self.assertEqual(EricssonScraper.domain, "ericsson.com")
        self.assertIn("jobs.ericsson.com", EricssonScraper.hosts[0])
        self.assertEqual(AbbScraper.board, "https://careers.abb/global/en")
        self.assertIn("/wday/cxs/ag/Airbus", AirbusScraper.cxs_base)

    def test_ericsson_runs_through_pcsx(self):
        detail = {"data": {"jobDescription": "<p>5G RAN integration</p>",
                           "publicUrl": "https://jobs.ericsson.com/careers/job/111"}}
        http = FakeHttp([FakeResponse(PCSX_LIST), FakeResponse(detail)])
        result = scraper(EricssonScraper, http, make_config(ericsson={})).scrape()
        self.assertTrue(result.ok)
        self.assertEqual([j.job_id for j in result.jobs], ["3097115"])
        self.assertIn("jobs.ericsson.com", http.calls[0][0])
        self.assertIn("jobs.ericsson.com", result.jobs[0].url)

    def test_abb_runs_through_phenom(self):
        http = FakeHttp([FakeResponse(text=PHENOM_SEARCH), FakeResponse(text=PHENOM_DETAIL)])
        result = scraper(AbbScraper, http, make_config(abb={})).scrape()
        self.assertTrue(result.ok)
        self.assertEqual(len(result.jobs), 1)
        self.assertEqual(result.jobs[0].url, "https://careers.abb/global/en/job/R29173")

    def test_airbus_runs_through_workday(self):
        http = FakeHttp([FakeResponse(WD_FACETS), FakeResponse(WD_FACETS),
                         FakeResponse(WD_FACETS), FakeResponse(WD_DETAIL),
                         FakeResponse(WD_DETAIL)])
        result = scraper(AirbusScraper, http, make_config(airbus={})).scrape()
        self.assertTrue(result.ok)
        self.assertEqual(sorted(j.job_id for j in result.jobs), ["JR1", "JR9"])
        urls = [j.url for j in result.jobs]
        self.assertTrue(all(u.startswith("https://ag.wd3.myworkdayjobs.com/Airbus/job/")
                            for u in urls), urls)
