"""Avature scraper — shared by Harman and Siemens.

Avature powers both boards and, importantly, **exposes no JSON API at all**. The
following were all tried against Harman's portal and every one returns HTML:
``?format=json``, ``?json=1``, ``?rss=1``, ``Accept: application/json``,
``X-Requested-With: XMLHttpRequest``, an XHR POST, and the ``SearchJobsData``
map endpoint (an empty shell because ``googleMapsEnabled: 0``). So this scraper
parses HTML.

Two traps cost real time while probing:

* **The marketing site is not the portal.** ``jobs.harman.com`` is an Umbraco
  landing page whose ``/careers/SearchJobs*`` paths all 404; the real portal is
  ``jobsearch.harman.com``. Likewise Siemens' portal lives under
  ``/en_US/externaljobs/``.
* **Siemens needs an unverified TLS context on this machine.** Its host fails
  certificate verification from Python (local TLS interception) even though curl
  succeeds via the system keychain, so that source opts in with
  ``verify_ssl = False``.

Listing differences between the two boards are configuration:

=========================  ==================  =====================
                           Harman              Siemens
=========================  ==================  =====================
page parameter             ``jobOffset``       ``folderOffset``
page size parameter        ``jobRecordsPerPage`` ``folderRecordsPerPage``
page size limit            20 (server-capped)  6 (fixed)
posted date in listing     yes                 **no** — detail page only
=========================  ==================  =====================

Because Siemens' listing carries no date, its postings are filtered by city
first and only then dated from the detail page — which is why the city search
(``search=Shenzhen``) matters: sweeping the whole ~2,050-posting catalogue at six
per page would be 340 requests.
"""

from __future__ import annotations

import html as _html
import re
from typing import Any, Dict, List, Optional, Tuple

from ..models import Job, clean_text, parse_date_loose, strip_html
from .base import BaseScraper, ScrapeResult

_ARTICLE = re.compile(r"<article[^>]*class=\"[^\"]*article--result[^\"]*\"(.*?)</article>", re.S)
_TITLE = re.compile(r"<a[^>]*class=\"[^\"]*link[^\"]*\"[^>]*href=\"([^\"]+)\"[^>]*>(.*?)</a>", re.S)
_LOCATION = re.compile(r"list-item-location[^>]*>(.*?)</span>\s*</span>|list-item-location[^>]*>(.*?)(?:</span>|$)", re.S)
_CITY = re.compile(r"list-item-jobCity[^>]*>([^<]*)", re.I)
_REF = re.compile(r"list-item-ref[^>]*>(?:<strong>\s*Ref\s*#?\s*</strong>)?\s*([^<]*)", re.S)
_JOB_ID = re.compile(r"list-item-jobId[^>]*>\s*Job ID:?\s*([^<]*)", re.I)
_POSTED = re.compile(r"list-item-posted[^>]*>(?:<strong>\s*Date Posted:\s*</strong>)?\s*([^<]*)", re.S)
# Siemens renders `<div class="...label">Posted since</div><div class="...value">10-Sep-2026</div>`
_LABEL_VALUE = re.compile(
    r"article__content__view__field__label[^>]*>\s*([^<]+?)\s*</div>\s*"
    r"<div[^>]*article__content__view__field__value[^>]*>(.*?)</div>",
    re.S | re.I,
)
_DESCRIPTION = re.compile(r"<article[^>]*class=\"[^\"]*article--details[^\"]*\"[^>]*>(.*?)</article>", re.S)


class AvatureScraper(BaseScraper):
    """Base class for Avature career portals."""

    #: Portal root, without a trailing slash, e.g. ``https://host/en_US/careers``.
    portal = ""
    #: Query-parameter names, which differ between Avature deployments.
    offset_param = "jobOffset"
    page_size_param = "jobRecordsPerPage"
    page_size = 20
    #: Listing pages omit the date on some portals; then it comes from the detail.
    listing_has_date = True
    #: Detail pages are only fetched when the listing lacks a usable date.
    detail_version = "1"
    verify_ssl = True

    def scrape(self) -> ScrapeResult:
        result = self.new_result()
        found: Dict[str, Job] = {}

        # Search per city: the keyword matches location text, which keeps this to
        # a few pages instead of walking the entire catalogue.
        for city in self.config.cities:
            try:
                self._search(city, result, found)
            except Exception as exc:  # noqa: BLE001
                self.log.warning("%s %s 搜索失败: %s", self.label, city, exc)
                result.add_note(f"{city} 搜索失败: {exc}")

        if not found and result.notes:
            result.ok = False
            result.error = "; ".join(result.notes)
            return result

        result.scanned = len(found)
        self.log.info(
            "%s: %d postings in %s", self.label, len(found), ", ".join(self.config.cities)
        )

        pending = [j for j in found.values() if self.needs_detail(j.job_id)]
        self.log.info(
            "%s: %d 个岗位，需抓详情 %d 条（缓存复用 %d 条）",
            self.label, len(found), len(pending), len(found) - len(pending),
        )
        self.enrich_many(
            pending,
            self._enrich,
            max_workers=int(self.cfg.get("detail_workers", 3)),
            deadline=float(self.cfg.get("detail_deadline", 180)),
            label=self.label,
        )

        cutoff = self.cutoff_date()
        for job in found.values():
            posted = parse_date_loose(job.posted_date)
            if posted and posted < cutoff:
                continue
            result.jobs.append(job)

        result.ok = True
        return result

    # ------------------------------------------------------------------ scan
    def _search(self, keyword: str, result: ScrapeResult, found: Dict[str, Job]) -> None:
        max_pages = int(self.cfg.get("max_pages", 12))
        offset = 0

        for _ in range(max_pages):
            response = self._get(
                f"{self.portal}/SearchJobs/",
                params={
                    "search": keyword,
                    self.page_size_param: self.page_size,
                    self.offset_param: offset,
                    "listFilterMode": 1,
                },
            )
            result.pages += 1
            added = self._collect(response.text or "", found)
            if added == 0:
                break
            offset += self.page_size

    def _collect(self, body: str, found: Dict[str, Job]) -> int:
        added = 0
        for block in _ARTICLE.findall(body or ""):
            job = self._parse_article(block)
            if job is None or job.key in found:
                continue
            found[job.key] = job
            added += 1
        return added

    # ----------------------------------------------------------------- parse
    def _parse_article(self, block: str) -> Optional[Job]:
        title_match = _TITLE.search(block)
        if not title_match:
            return None
        url = _html.unescape(title_match.group(1)).strip()
        title = clean_text(_html.unescape(re.sub(r"<[^>]+>", " ", title_match.group(2))))
        if not title or not url:
            return None

        location = self._location(block)
        cities = [c for c in self.config.cities if c.lower() in location.lower()]
        if not cities:
            return None

        job_id = self._field(_JOB_ID, block) or self._field(_REF, block) or url.rstrip("/").rsplit("/", 1)[-1]
        posted_text = self._field(_POSTED, block)

        return Job(
            source=self.source,
            job_id=job_id,
            title=title,
            city=" / ".join(cities),
            location=location,
            url=url,
            posted_date=parse_date_loose(posted_text).isoformat() if parse_date_loose(posted_text) else None,
            date_source="posted" if parse_date_loose(posted_text) else "unknown",
            extra={"detail_fetched": False, "posted_text": posted_text},
        )

    @staticmethod
    def _location(block: str) -> str:
        city = _CITY.search(block)
        if city:
            # Siemens splits the location across city/state/country spans.
            parts = re.findall(
                r"list-item-job(?:City|State|Country)[^>]*>([^<]*)", block, re.I
            )
            return ", ".join(clean_text(_html.unescape(p)) for p in parts if clean_text(p))
        match = _LOCATION.search(block)
        if match:
            text = match.group(1) or match.group(2) or ""
            return clean_text(_html.unescape(re.sub(r"<[^>]+>", " ", text)))
        return ""

    @staticmethod
    def _field(pattern: re.Pattern, block: str) -> str:
        match = pattern.search(block)
        return clean_text(_html.unescape(match.group(1))) if match else ""

    # ---------------------------------------------------------------- detail
    def _get(self, url: str, params: Optional[Dict[str, Any]] = None, client=None):
        http = client or self.http
        return http.get(
            url,
            params=params,
            headers={"Accept": "text/html"},
            verify_ssl=self.verify_ssl,
        )

    def _enrich(self, http, job: Job) -> None:
        response = self._get(job.url, client=http)
        body = response.text or ""

        # Portals without a listing date (Siemens) expose "Posted since" as a
        # label/value pair on the detail page.
        if not job.posted_date:
            for label, value in _LABEL_VALUE.findall(body):
                if "posted" in _html.unescape(label).lower():
                    posted = parse_date_loose(strip_html(_html.unescape(value)))
                    if posted:
                        job.posted_date = posted.isoformat()
                        job.date_source = "posted"
                    break

        match = _DESCRIPTION.search(body)
        if match:
            job.description = strip_html(match.group(1))

        job.extra["detail_fetched"] = True
        job.extra["detail_version"] = self.detail_version


class HarmanScraper(AvatureScraper):
    """Harman International — Harman Kardon, JBL, AKG audio brands."""

    source = "harman"
    label = "Harman"
    portal = "https://jobsearch.harman.com/en_US/careers"
    page_size = 20
    listing_has_date = True


class SiemensScraper(AvatureScraper):
    """Siemens — industrial automation, digital industries and smart infrastructure."""

    source = "siemens"
    label = "Siemens"
    portal = "https://jobs.siemens.com/en_US/externaljobs"
    offset_param = "folderOffset"
    page_size_param = "folderRecordsPerPage"
    page_size = 6
    # This portal lists no posting date, so every city match needs its detail page.
    listing_has_date = False
    # Python's certificate verification fails against this host on machines with
    # TLS interception; curl succeeds via the system keychain.
    verify_ssl = False
