"""Teamtailor career-site scraper.

Teamtailor is the career site of choice for a lot of mid-sized European
companies, and unlike most ATSes it is pleasant to parse: the listing is
server-rendered HTML, not a JavaScript app.

Structure, for reference::

    <ul id="jobs_list_container">
      <li class="group ...">
        <a href="https://careersapac.example.com/jobs/1234-slug">Job title</a>
        <span class="text-base">
          <span>Department</span> · <span>LOCATION</span>
        </span>
      </li>
    </ul>

Two things worth knowing:

* **Pagination is a fragment endpoint.** ``/jobs/show_more?page=N`` returns just
  the ``<li>`` items, not a whole page — cheaper, and it starts at page 2.
* **A single board can aggregate regional sites.** WS Audiology's ``/jobs``
  lists roles whose detail URLs live on ``careersusa``/``careersapac``
  subdomains, so the absolute href must be kept rather than rebuilt from the
  board root.

The detail page exposes a clean ``datePosted``, so postings get a real date
instead of falling back to first-seen.
"""

from __future__ import annotations

import re
from typing import Any, Dict, List

from ..models import Job, clean_text, parse_date_loose, strip_html
from .base import BaseScraper, ScrapeResult

_ITEM = re.compile(r"<li[^>]*>(.*?)</li>", re.S)
_LINK = re.compile(r'<a[^>]*href="(https?://[^"]*/jobs/\d+[^"]*)"[^>]*>(.*?)</a>', re.S)
_TAIL = re.compile(r'<span class="text-base"[^>]*>(.*?)</span>\s*</div>', re.S)
_SPAN = re.compile(r"<span[^>]*>(.*?)</span>", re.S)
_DATE = re.compile(r'"datePosted"\s*:\s*"([^"]+)"')

#: Values that appear in the same span track as the location but are not places.
#: The trailing span is usually the city, but some cards append the workplace
#: arrangement, which made 20 postings look like they were in "Onsite".
_NOT_A_PLACE = {
    "onsite", "on-site", "hybrid", "remote", "fully remote", "full remote",
    "office", "home office", "anywhere", "·",
}


class TeamtailorScraper(BaseScraper):
    """Base class for Teamtailor boards."""

    #: Board root, e.g. ``https://careers.wsa.com`` (no trailing /).
    board = ""

    max_pages = 30

    detail_version = "1"

    def scrape(self) -> ScrapeResult:
        result = self.new_result()
        listings = self._fetch_listings(result)

        wanted: List[Dict[str, Any]] = []
        seen = set()
        for item in listings:
            key = item["url"]
            if key in seen:
                continue
            matched = self._cities_in(item.get("location", ""))
            if not matched:
                continue
            seen.add(key)
            item["cities"] = matched
            wanted.append(item)

        result.scanned = len(wanted)
        self.log.info(
            "%s: %d postings in %s (of %d on the board)",
            self.label, len(wanted), ", ".join(self.config.cities), len(listings),
        )

        jobs = [self._build_job(item) for item in wanted]

        pending = [j for j in jobs if self.needs_detail(j.job_id)]
        self.log.info(
            "%s: %d 个岗位，需抓详情 %d 条（缓存复用 %d 条）",
            self.label, len(jobs), len(pending), len(jobs) - len(pending),
        )
        self.enrich_many(
            pending,
            self._enrich,
            max_workers=int(self.cfg.get("detail_workers", 4)),
            deadline=float(self.cfg.get("detail_deadline", 180)),
            label=self.label,
        )

        result.jobs.extend(jobs)
        result.ok = True
        return result

    # ------------------------------------------------------------------ scan
    def _fetch_listings(self, result: ScrapeResult) -> List[Dict[str, Any]]:
        collected: List[Dict[str, Any]] = []
        seen = set()

        response = self.http.get(
            f"{self.board}/jobs", headers={"Accept": "text/html,application/xhtml+xml"}
        )
        result.pages += 1
        for item in self._parse_items(response.text):
            if item["url"] not in seen:
                seen.add(item["url"])
                collected.append(item)

        for page in range(2, int(self.cfg.get("max_pages", self.max_pages)) + 1):
            try:
                response = self.http.get(
                    f"{self.board}/jobs/show_more",
                    params={"page": str(page)},
                    headers={"Accept": "text/html,application/xhtml+xml"},
                )
            except Exception as exc:  # noqa: BLE001
                # The board throttles deep pagination (WS Audiology returns HTTP
                # 400 around page 7). What we already collected is valid, so stop
                # paging rather than failing the whole source — a source that
                # fails reports red status and blocks its own jobs from updating.
                self.log.warning(
                    "%s: 第 %d 页翻页失败，保留已取到的 %d 条: %s",
                    self.label, page, len(collected), exc,
                )
                result.add_note(f"翻页在第 {page} 页停止: {exc}")
                break
            result.pages += 1
            fresh = [i for i in self._parse_items(response.text) if i["url"] not in seen]
            if not fresh:
                break
            for item in fresh:
                seen.add(item["url"])
            collected.extend(fresh)

        return collected

    @staticmethod
    def _parse_items(page: str) -> List[Dict[str, Any]]:
        """Parse job rows from either the full page or a show_more fragment."""
        items: List[Dict[str, Any]] = []
        for chunk in _ITEM.findall(page):
            link = _LINK.search(chunk)
            if not link:
                continue
            title = clean_text(strip_html(link.group(2)))
            if not title:
                continue

            location = ""
            tail = _TAIL.search(chunk)
            if tail:
                spans = [clean_text(strip_html(s)) for s in _SPAN.findall(tail.group(1))]
                places = [s for s in spans if s and s.lower() not in _NOT_A_PLACE]
                if places:
                    location = places[-1]

            items.append({
                "url": link.group(1).replace("&amp;", "&"),
                "title": title,
                "location": location,
            })
        return items

    def _cities_in(self, location: str) -> List[str]:
        text = (location or "").lower()
        return [c for c in self.config.cities if c.lower() in text]

    # ----------------------------------------------------------------- build
    def _build_job(self, item: Dict[str, Any]) -> Job:
        match = re.search(r"/jobs/(\d+)", item["url"])
        job_id = match.group(1) if match else item["url"]
        return Job(
            source=self.source,
            job_id=job_id,
            title=item["title"],
            city=" / ".join(sorted(item["cities"])),
            location=item.get("location", ""),
            url=item["url"],
            description="",
            posted_date=None,
            date_source="unknown",
            extra={"detail_fetched": False},
        )

    def _enrich(self, http, job: Job) -> None:
        response = http.get(job.url, headers={"Accept": "text/html,application/xhtml+xml"})
        page = response.text

        body = re.search(r'<div[^>]*class="[^"]*prose[^"]*"[^>]*>(.*?)</div>\s*</div>', page, re.S)
        if not body:
            body = re.search(r'<main[^>]*>(.*?)</main>', page, re.S)
        text = strip_html(body.group(1)) if body else ""
        if text:
            job.description = text

        posted = _DATE.search(page)
        if posted:
            when = parse_date_loose(posted.group(1))
            if when:
                job.posted_date = when.isoformat()
                job.date_source = "posted"

        job.extra["detail_fetched"] = True
        job.extra["detail_version"] = self.detail_version


class WsaScraper(TeamtailorScraper):
    """WS Audiology — hearing aids (Widex / Signia), a Danish company.

    Hearing instruments are an acoustics-heavy product line, so the Shanghai
    engineering roles are unusually close to this candidate's background. The
    board aggregates several regional career sites.
    """

    source = "wsaudiology"
    label = "WS Audiology"
    board = "https://careers.wsa.com"
