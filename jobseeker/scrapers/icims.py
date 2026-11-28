"""iCIMS career-portal scraper.

iCIMS is the ATS behind a large share of mid-sized US employers (Shure among
them). There is no public job API, so the server-rendered portal is parsed.

Two behaviours cost time to discover:

* **``in_iframe=1`` is mandatory.** Without it the portal 302s to the employer's
  branded wrapper, which is a marketing page containing none of the postings —
  the response looks fine (HTTP 200, several hundred KB) and parses to zero jobs.
* **The keyword search is fuzzy.** ``searchKeyword=China`` matches text anywhere
  in the posting, so it returns Illinois roles whose description happens to say
  "China". Every result is therefore re-checked against its *Job Locations*
  field, never against the keyword that found it.

Locations are formatted ``US-IL-Niles`` / ``CN-JS-Suzhou`` — country, state,
city — so city matching looks for the city name inside that string.

Posting dates are not exposed reliably: the portal carries a page-build
timestamp that looks like a date but is not the job's. Jobs without a date fall
back to the store's first-seen date, which the report labels honestly.
"""

from __future__ import annotations

import re
from typing import Any, Dict, List, Optional

from ..models import Job, clean_text, strip_html
from .base import BaseScraper, ScrapeResult

_CARD_SPLIT = re.compile(r'class="[^"]*iCIMS_JobCardItem')
_HREF = re.compile(r'href="([^"]*?/jobs/(\d+)/[^"]*)"')
_H3 = re.compile(r"<h3[^>]*>(.*?)</h3>", re.S)
_LOCATION = re.compile(
    r'<dd[^>]*class="[^"]*iCIMS_JobHeaderData[^"]*"[^>]*>\s*<span[^>]*>(.*?)</span>',
    re.S,
)
_TEASER = re.compile(r'<div[^>]*class="[^"]*description[^"]*"[^>]*>(.*?)</div>', re.S)


class IcimsScraper(BaseScraper):
    """Base class for iCIMS portals."""

    #: Portal root, e.g. ``https://careershub-shure.icims.com`` (no trailing /).
    board = ""

    #: iCIMS pages hold 20 cards; the keyword sweep rarely exceeds a few pages.
    max_pages = 6
    per_page = 20

    detail_version = "1"

    def scrape(self) -> ScrapeResult:
        result = self.new_result()
        wanted: Dict[str, Dict[str, Any]] = {}

        for city in self.config.cities:
            try:
                listings = self._search_city(city, result)
            except Exception as exc:  # noqa: BLE001
                self.log.warning("%s %s 搜索失败: %s", self.label, city, exc)
                result.add_note(f"{city} 搜索失败: {exc}")
                continue

            for item in listings:
                job_id = item["job_id"]
                # Trust the location field, not the keyword that matched.
                matched = self._cities_in(item.get("location", ""))
                if not matched:
                    continue
                entry = wanted.setdefault(job_id, {**item, "cities": set()})
                entry["cities"].update(matched)

        result.scanned = len(wanted)
        self.log.info(
            "%s: %d postings in %s",
            self.label, len(wanted), ", ".join(self.config.cities),
        )

        jobs: List[Job] = []
        for item in wanted.values():
            jobs.append(self._build_job(item))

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
    def _search_city(self, city: str, result: ScrapeResult) -> List[Dict[str, Any]]:
        found: List[Dict[str, Any]] = []
        seen = set()

        for page in range(1, int(self.cfg.get("max_pages", self.max_pages)) + 1):
            params = {"ss": "1", "in_iframe": "1", "searchKeyword": city}
            if page > 1:
                params["pageno"] = str(page)
            response = self.http.get(
                f"{self.board}/jobs/search",
                params=params,
                headers={"Accept": "text/html,application/xhtml+xml"},
            )
            result.pages += 1

            items = self._parse_cards(response.text)
            if not items:
                break
            fresh = [i for i in items if i["job_id"] not in seen]
            for item in fresh:
                seen.add(item["job_id"])
            found.extend(fresh)
            if not fresh:
                break

        return found

    @staticmethod
    def _parse_cards(page: str) -> List[Dict[str, Any]]:
        cards = _CARD_SPLIT.split(page)[1:]
        items: List[Dict[str, Any]] = []
        for card in cards:
            href = _HREF.search(card)
            title = _H3.search(card)
            if not href or not title:
                continue
            location = _LOCATION.search(card)
            teaser = _TEASER.search(card)
            items.append({
                "job_id": href.group(2),
                "url": href.group(1).replace("&amp;", "&"),
                "title": clean_text(strip_html(title.group(1))),
                "location": clean_text(strip_html(location.group(1))) if location else "",
                "teaser": clean_text(strip_html(teaser.group(1)))[:400] if teaser else "",
            })
        return items

    def _cities_in(self, location: str) -> List[str]:
        text = (location or "").lower()
        return [c for c in self.config.cities if c.lower() in text]

    # ----------------------------------------------------------------- build
    def _build_job(self, item: Dict[str, Any]) -> Job:
        return Job(
            source=self.source,
            job_id=item["job_id"],
            title=item["title"],
            city=" / ".join(sorted(item["cities"])),
            location=item.get("location", ""),
            url=item["url"],
            description=item.get("teaser", ""),
            posted_date=None,
            date_source="unknown",
            extra={"detail_fetched": False},
        )

    def _enrich(self, http, job: Job) -> None:
        response = http.get(job.url, headers={"Accept": "text/html,application/xhtml+xml"})
        page = response.text

        body = re.search(
            r'<div[^>]*class="[^"]*iCIMS_JobContent[^"]*"[^>]*>(.*?)</div>\s*</div>',
            page, re.S,
        )
        text = strip_html(body.group(1)) if body else ""
        if text:
            job.description = text

        job.extra["detail_fetched"] = True
        job.extra["detail_version"] = self.detail_version


class ShureScraper(IcimsScraper):
    """Shure — microphones, wireless systems and in-ear monitoring.

    Its China site is in Suzhou rather than the target cities, so this board
    currently contributes little; it is wired up because the parser is shared
    and the openings change.
    """

    source = "shure"
    label = "Shure"
    board = "https://careershub-shure.icims.com"
