"""SAP SuccessFactors Career Site Builder scraper (Teradyne, Celestica).

These boards ("jobs2web" / CSB) render their search results with JavaScript, so
there is no list API to call. What they *do* expose reliably is a job sitemap::

    GET https://jobs.teradyne.com/sitemap.xml

Each ``<loc>`` is a posting URL whose slug encodes the city, e.g.::

    https://careers.celestica.com/job/Shanghai-Sr_-Power-Engineer-SH/1433664733/

That makes the sitemap a good primary source: fetch it, keep the URLs whose slug
starts with a target city, then fetch just those postings. Celestica's board has
~1,140 postings of which 23 are Shanghai/Shenzhen, so this costs a couple of
dozen requests rather than a thousand.

The sitemap carries no posting date, so the date comes from the detail page's
``<meta itemprop="datePosted">``. Consequently a posting cannot be filtered by
freshness until it has been fetched — the sitemap stage filters by city only, and
the freshness filter is applied afterwards using the scraped date.

The detail page also holds the whole body in
``<span itemprop="description" class="jobdescription">``. CSB does not separate
qualifications, so requirements stay inline in the description.
"""

from __future__ import annotations

import urllib.parse

import datetime as _dt
import re
from typing import Any, Dict, List, Optional, Tuple

from ..models import Job, clean_text, parse_date_loose, strip_html
from .base import BaseScraper, ScrapeResult

_LOC = re.compile(r"<loc>\s*([^<\s]+)\s*</loc>", re.I)
_TITLE = re.compile(r"<h1[^>]*>(.*?)</h1>", re.S | re.I)
_DATE_META = re.compile(
    r'<meta[^>]*itemprop=["\']datePosted["\'][^>]*content=["\']([^"\']+)["\']', re.I
)
_DATE_META_REVERSED = re.compile(
    r'<meta[^>]*content=["\']([^"\']+)["\'][^>]*itemprop=["\']datePosted["\']', re.I
)
_DESCRIPTION = re.compile(
    r'<span[^>]*class=["\'][^"\']*jobdescription[^"\']*["\'][^>]*>(.*?)</span>', re.S | re.I
)
# "Sat Oct 03 02:00:00 UTC 2026"
_CSB_DATE = re.compile(r"([A-Z][a-z]{2})\s+(\w{3})\s+(\d{1,2})\s+[\d:]+\s+\S+\s+(\d{4})")
#: TE's rendered body carries "Posting Start Date: 10/29/26" (US M/D/YY).
_SLASH_DATE = re.compile(r"(\d{1,2})/(\d{1,2})/(\d{2,4})")


class SuccessFactorsScraper(BaseScraper):
    """Base class for SAP SuccessFactors / jobs2web career sites."""

    #: Origin of the career site, without a trailing slash.
    board = ""
    detail_version = "1"

    #: Set when the posting pages are built by JavaScript and the stdlib client
    #: only ever sees a shell (TE Connectivity). Requires a headless browser.
    js_rendered = False

    def scrape(self) -> ScrapeResult:
        result = self.new_result()
        urls = self._sitemap_urls(result)

        wanted: List[Job] = []
        seen = set()
        for url in urls:
            job_id = self._job_id_from_url(url)
            if not job_id or job_id in seen:
                continue
            cities = self._cities_from_url(url)
            if not cities:
                continue
            seen.add(job_id)
            wanted.append(self._stub_job(url, job_id, cities))

        result.scanned = len(wanted)
        self.log.info(
            "%s: sitemap 共 %d 条，其中 %s 岗位 %d 条",
            self.label, len(urls), "/".join(self.config.cities), len(wanted),
        )

        for job in wanted:
            if not self.needs_detail(job.job_id):
                self._carry_cached(job)
        pending = [j for j in wanted if self.needs_detail(j.job_id)]
        if self.js_rendered and pending and not self.renderer.available:
            # Producing title-only postings would be worse than failing: they
            # carry no description (so the matcher scores the title), no date
            # (so they never age out) and would sit in the library forever.
            result.ok = False
            result.error = f"{self.label} 的岗位页需要 JS 渲染：{self.renderer.unavailable_reason()}"
            return result
        self.log.info(
            "%s: 需抓详情 %d 条（缓存复用 %d 条）",
            self.label, len(pending), len(wanted) - len(pending),
        )
        self.enrich_many(
            pending,
            self._enrich,
            max_workers=int(self.cfg.get("detail_workers", 4)),
            deadline=float(self.cfg.get("detail_deadline", 240)),
            label=self.label,
        )

        if self.js_rendered:
            # 渲染失败 = 没有正文也没有日期。留着它只会是一条永远"新"、只能按
            # 标题打分的占位记录，所以直接丢弃，等下次扫描重试。
            #
            # 注意：命中了详情缓存（这次不需要抓）的岗位必须保留——它们的
            # stub 本来就带着 detail_fetched=False，若按这个标记过滤，会把
            # 上一次已经渲染好的成果连带删掉（实测一次误删 83 条）。
            pending_ids = {j.job_id for j in pending}
            kept = [
                j for j in wanted
                if j.job_id not in pending_ids or (j.extra or {}).get("detail_fetched")
            ]
            dropped = len(wanted) - len(kept)
            if dropped:
                self.log.info("%s: 丢弃 %d 条未能渲染的岗位（下次重试）", self.label, dropped)
            wanted = kept

        result.jobs.extend(wanted)
        result.ok = True
        return result

    # ------------------------------------------------------------------ scan
    def _sitemap_urls(self, result: ScrapeResult) -> List[str]:
        response = self.http.get(
            f"{self.board}/sitemap.xml", headers={"Accept": "application/xml,text/xml"}
        )
        result.pages += 1
        return _LOC.findall(response.text or "")

    def _job_id_from_url(self, url: str) -> str:
        parts = [p for p in url.rstrip("/").split("/") if p]
        if not parts:
            return ""
        # .../job/<slug>/<id>/ — prefer the trailing numeric id.
        tail = parts[-1]
        return tail if tail.isdigit() else tail

    def _cities_from_url(self, url: str) -> List[str]:
        slug = url.rstrip("/").split("/")[-2] if len(url.rstrip("/").split("/")) >= 2 else url
        text = slug.replace("-", " ").replace("_", " ")
        return [c for c in self.config.cities if c.lower() in text.lower()]

    def _carry_cached(self, stub: Job) -> None:
        """Copy the already-fetched body/date onto a fresh sitemap stub."""
        cached = self.cached_job(stub.job_id)
        if cached is None:
            return
        if (cached.description or "").strip():
            stub.description = cached.description
        if cached.qualifications:
            stub.qualifications = cached.qualifications
        if cached.posted_date:
            stub.posted_date = cached.posted_date
            stub.date_source = cached.date_source
        if cached.title and not stub.title:
            stub.title = cached.title
        stub.extra["detail_fetched"] = bool((cached.extra or {}).get("detail_fetched"))

    def _stub_job(self, url: str, job_id: str, cities: List[str]) -> Job:
        slug = url.rstrip("/").split("/")[-2]
        # 详情页命中缓存时不会再走 _parse_rendered，slug 标题就会原样留在库里
        # （"DONGGUAN SR MANUFACTURING ENGINEER GD 523071"），所以这里也清一次。
        title = self._clean_title(clean_text(re.sub(r"[-_]+", " ", slug)))
        return Job(
            source=self.source,
            job_id=job_id,
            title=title or job_id,
            city=" / ".join(cities),
            url=url,
            date_source="unknown",
            extra={"detail_fetched": False, "sitemap_slug": slug},
        )

    # ----------------------------------------------------------------- parse
    def _enrich(self, http, job: Job) -> None:
        if self.js_rendered:
            html = self.renderer.render(job.url) or ""
            if not html:
                raise RuntimeError(f"渲染失败: {job.url}")
            self._parse_rendered(html, job)
            job.extra["detail_fetched"] = True
            job.extra["detail_version"] = self.detail_version
            return

        response = http.get(job.url, headers={"Accept": "text/html"})
        html = response.text or ""

        title_match = _TITLE.search(html)
        if title_match:
            title = clean_text(strip_html(title_match.group(1)))
            if title:
                job.title = title

        date_match = _DATE_META.search(html) or _DATE_META_REVERSED.search(html)
        posted = None
        if date_match:
            posted = self._parse_csb_date(date_match.group(1))
        if posted:
            job.posted_date = posted.isoformat()
            job.date_source = "posted"

        description = _DESCRIPTION.search(html)
        if description:
            job.description = strip_html(description.group(1))

        job.extra["detail_fetched"] = True
        job.extra["detail_version"] = self.detail_version

    #: 渲染页正文的起止标记（用可见文本切分，页面的 DOM 结构因租户而异）。
    rendered_body_start = ""
    rendered_body_end = ""
    #: 部分租户把发布日期写在正文里而不是 meta 标签里。
    rendered_date_re = ""

    #: 页面没有可用标题时会退化成的占位词，必须当作"没解析到"处理。
    _BAD_TITLES = {"job description", "job details", "careers", "search jobs"}

    _CITY_WORDS = r"SHANGHAI|SHENZHEN|DONGGUAN|GUANGZHOU|HUIZHOU"

    def _clean_title(self, title: str) -> str:
        """Trim the slug artefacts TE puts in front of / behind the real title."""
        text = urllib.parse.unquote(title or "")
        text = re.sub(r"&amp;", "&", text)
        text = re.sub(r"\s+", " ", text).strip()
        # Some sitemap slugs repeat the location list: "SHANGHAI, Shenzhen,
        # Dongguan, MGR II ..." — strip every leading city token, not just one.
        text = re.sub(rf"^(?:(?:{self._CITY_WORDS})\b[\s,]*)+", "", text, flags=re.I)
        text = re.sub(rf"\b(?:{self._CITY_WORDS})\s*,\s*", "", text, flags=re.I)
        # trailing site code: "... ENGINEERING SH" / "... ENGINEER GD 523071"
        text = re.sub(r"\s+(?:SH|GD|SZ|DG|GZ|HZ)\s*\d*$", "", text)
        text = re.sub(r"\s+(Job Details|Careers)$", "", text, flags=re.I)
        return text.strip()

    def _parse_rendered(self, html: str, job: Job) -> None:
        """Extract title/description from a JS-rendered posting page."""
        from ..browser import html_to_text

        title_match = _TITLE.search(html)
        if title_match:
            title = self._clean_title(clean_text(strip_html(title_match.group(1))))
            if title and title.lower() not in self._BAD_TITLES:
                job.title = title
        else:
            page_title = re.search(r"<title[^>]*>(.*?)</title>", html, re.S | re.I)
            if page_title:
                # "PRODUCT MANAGER IV Job Details | TE Connectivity"
                text = clean_text(strip_html(page_title.group(1)))
                text = re.split(r"\s+(?:Job Details|Careers)\s*\|", text)[0].strip()
                text = self._clean_title(text)
                if text and text.lower() not in self._BAD_TITLES:
                    job.title = text

        body = html_to_text(html)

        if self.rendered_date_re:
            found = re.search(self.rendered_date_re, body, re.I)
            if found:
                parsed = self._parse_csb_date(found.group(1))
                if parsed:
                    job.posted_date = parsed.isoformat()
                    job.date_source = "posted"

        start = body.find(self.rendered_body_start) if self.rendered_body_start else 0
        if start >= 0:
            end = body.find(self.rendered_body_end, start + 1) if self.rendered_body_end else -1
            segment = body[start:end] if end > start else body[start:start + 8000]
            if len(segment) > 80:
                job.description = segment

    @staticmethod
    def _parse_csb_date(text: str) -> Optional[_dt.date]:
        """Parse CSB's ``Sat Oct 03 02:00:00 UTC 2026`` meta value."""
        slash = _SLASH_DATE.search(text or "")
        if slash:
            month, day, year = slash.groups()
            year_num = int(year)
            if year_num < 100:
                year_num += 2000
            try:
                return _dt.date(year_num, int(month), int(day))
            except ValueError:
                pass
        match = _CSB_DATE.search(text or "")
        if match:
            _, month, day, year = match.groups()
            try:
                return _dt.datetime.strptime(f"{day} {month} {year}", "%d %b %Y").date()
            except ValueError:
                pass
        return parse_date_loose(text)


class TeradyneScraper(SuccessFactorsScraper):
    """Teradyne — semiconductor and electronics test equipment."""

    source = "teradyne"
    label = "Teradyne"
    board = "https://jobs.teradyne.com"


class CelesticaScraper(SuccessFactorsScraper):
    """Celestica — electronics manufacturing services (EMS)."""

    source = "celestica"
    label = "Celestica"
    board = "https://careers.celestica.com"


class TeConnectivityScraper(SuccessFactorsScraper):
    """TE Connectivity — connectors, sensors, electronic components.

    **停用（config: enabled=false），原因见下。**

    The sitemap works and the city slugs are rich — measured 2026-11-08 it held
    129 Shanghai, 64 Dongguan, 25 Shenzhen and 43 Suzhou postings, the only
    source in the set with a Dongguan manufacturing footprint. But the *detail*
    pages are rendered client-side: every posting URL redirects to
    ``...-en_US/`` and the returned HTML contains no ``<h1>``, no
    ``jobdescription`` block and no ``datePosted`` meta. So a scan can only
    recover titles — no body (the matcher would score on the title alone) and no
    publish date (every posting would look permanently "new" and never age out).

    Rendering the page with a headless browser *does* produce the full body
    ("Job Overview ... What your background should look like: ..."), just in a
    tenant-specific layout, so the text is sliced between markers instead of
    parsed with the CSB selectors. There is still no publish date on the page —
    ``date_source`` stays "unknown" and the posting ages from ``first_seen``,
    the same convention Meta already uses.
    """

    source = "te"
    label = "TE Connectivity"
    board = "https://careers.te.com"
    js_rendered = True
    # 正文前有一段 "Job Alerts Link Apply now..." 的界面文字，从 "Job Title:" 起切。
    rendered_body_start = "Job Title:"
    rendered_body_end = "ABOUT TE CONNECTIVITY"
    # 页面没有 meta 日期，但正文里写着 "Posting Start Date: 10/29/26"。
    rendered_date_re = r"Posting (?:Start )?Date:\s*(\d{1,2}/\d{1,2}/\d{2,4})"
