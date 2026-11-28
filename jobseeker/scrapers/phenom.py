"""Phenom People scraper — shared by PMI, Bose, Philips and ABB.

Phenom server-renders its whole page state into a ``phApp.ddo`` JavaScript
object rather than exposing a REST API:

* ``/<locale>/search-results?keywords=China&from=N`` embeds
  ``eagerLoadRefineSearch`` with ten postings per page plus ``totalHits``.
* ``/<locale>/job/<jobId>`` embeds ``jobDetail.data.job`` with the full posting.
  Where the employer has Phenom's parser enabled (PMI does) the posting also
  carries machine-parsed ``required_features`` / ``preferred_features``, so the
  requirements arrive as a structured field rather than needing HTML scraping.

Behaviours worth remembering, each of which silently degrades a scraper:

* **Pagination is the ``from=`` offset.** ``p=`` / ``page=`` / ``start=`` /
  ``offset=`` are ignored and quietly return page one forever.
* **A keyword that matches nothing falls back to the entire global board.**
  ``keywords=Shanghai`` on PMI returned 757 postings, almost all in Japan. Every
  result is therefore re-checked against the configured cities, and a sweep that
  matches no target city is reported as suspicious rather than trusted.
* **The list payload's ``ml_job_parser`` is not the full posting.** It carries
  only teasers, so the detail request is still required.
"""

from __future__ import annotations

from typing import Any, Dict, List, Optional

from ..models import Job, clean_text, parse_date_loose, strip_html
from .base import BaseScraper, ScrapeResult, extract_phapp_ddo

PAGE_SIZE = 10


class PhenomScraper(BaseScraper):
    """Base class for Phenom-hosted career sites."""

    #: Locale root, e.g. ``https://join.pmicareers.com/gb/en`` (no trailing /).
    board = ""
    #: Keyword used for the country sweep; results are still verified client-side.
    search_query = "China"
    max_pages = 12

    detail_version = "1"

    def scrape(self) -> ScrapeResult:
        result = self.new_result()
        listings = self._fetch_listings(result)

        wanted: List[Dict[str, Any]] = []
        seen = set()
        for item in listings:
            job_id = str(item.get("jobId") or "").strip()
            if not job_id or job_id in seen:
                continue
            if not self._cities_of(item):
                continue
            seen.add(job_id)
            wanted.append(item)

        result.scanned = len(wanted)
        self.log.info(
            "%s: %d postings in %s (of %d China listings)",
            self.label, len(wanted), ", ".join(self.config.cities), len(listings),
        )

        jobs: List[Job] = []
        for item in wanted:
            job = self._build_job(item)
            if job is None:
                continue
            # Big boards (ABB: 368 China postings) keep old requisitions on the
            # search pages forever. Drop anything older than the fetch window
            # before paying for its detail request; the report could never show
            # it, and without this ABB alone fetched details for nine-month-old
            # postings on the first run.
            posted = parse_date_loose(job.posted_date)
            if posted and posted < self.cutoff_date():
                continue
            jobs.append(job)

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
        max_pages = int(self.cfg.get("max_pages", self.max_pages))
        collected: List[Dict[str, Any]] = []
        offset = 0

        for _ in range(max_pages):
            response = self.http.get(
                f"{self.board}/search-results",
                params={"keywords": self.search_query, "from": offset},
                headers={"Accept": "text/html,application/xhtml+xml"},
            )
            payload = extract_phapp_ddo(response.text)
            result.pages += 1
            if not payload:
                raise RuntimeError(f"无法解析 {self.label} 搜索页 (from={offset})")

            block = payload.get("eagerLoadRefineSearch") or {}
            jobs = ((block.get("data") or {}).get("jobs")) or []
            total = int(block.get("totalHits") or 0)
            if not jobs:
                break

            collected.extend(jobs)
            offset += PAGE_SIZE
            if offset >= total:
                break

        # Guard against the silent "no match -> whole board" fallback.
        if collected and not any(self._cities_of(item) for item in collected):
            self.log.warning(
                "%s: 关键词 %r 未命中任何目标城市，返回的 %d 条看起来是全量列表",
                self.label, self.search_query, len(collected),
            )
        return collected

    # ----------------------------------------------------------------- build
    def _cities_of(self, item: Dict[str, Any]) -> List[str]:
        parts: List[str] = []
        for key in ("city", "standardisedCity", "state", "standardisedState",
                    "country", "location", "cityStateCountry", "mapQueryLocation"):
            value = item.get(key)
            if isinstance(value, str):
                parts.append(value)
        for extra in (item.get("multi_location_array") or []):
            if isinstance(extra, dict):
                parts.append(str(extra.get("city") or ""))
                parts.append(str(extra.get("location") or ""))
        text = " ".join(parts).lower()
        return [c for c in self.config.cities if c.lower() in text]

    def _build_job(self, item: Dict[str, Any]) -> Optional[Job]:
        job_id = str(item.get("jobId") or "").strip()
        title = clean_text(item.get("title"))
        if not job_id or not title:
            return None

        posted = parse_date_loose(item.get("postedDate")) or parse_date_loose(item.get("dateCreated"))

        return Job(
            source=self.source,
            job_id=job_id,
            title=title,
            city=" / ".join(self._cities_of(item)),
            location=clean_text(item.get("location") or item.get("cityStateCountry")),
            url=f"{self.board}/job/{job_id}",
            description=clean_text(item.get("descriptionTeaser")),
            team=clean_text(item.get("category_raw") or item.get("category")),
            employment_type=clean_text(item.get("type")),
            posted_date=posted.isoformat() if posted else None,
            date_source="posted" if posted else "unknown",
            extra={"reqId": item.get("reqId"),
                   "employeeClass": item.get("employeeClass"),
                   "detail_fetched": False},
        )

    def _enrich(self, http, job: Job) -> None:
        response = http.get(job.url, headers={"Accept": "text/html,application/xhtml+xml"})
        payload = extract_phapp_ddo(response.text)
        if not payload:
            return
        detail = ((payload.get("jobDetail") or {}).get("data") or {}).get("job") or {}
        if not detail:
            return

        parser = detail.get("ml_job_parser") or {}
        summary = parser.get("unstructured_summary") or {}

        # Prefer the parser's clean text, then the structured body, then raw HTML.
        description = strip_html((detail.get("structureData") or {}).get("description"))
        if not description:
            description = clean_text(parser.get("completeDescription"))
        if not description:
            description = strip_html(detail.get("description"))
        if description:
            job.description = description

        qualifications = self._qualifications(summary, parser)
        if qualifications:
            job.qualifications = qualifications

        if detail.get("title"):
            job.title = clean_text(detail["title"])
        location = clean_text(detail.get("location") or detail.get("cityStateCountry"))
        if location:
            job.location = location
        cities = self._cities_of(detail)
        if cities:
            job.city = " / ".join(cities)
        if detail.get("category_raw"):
            job.team = clean_text(detail["category_raw"])
        if detail.get("type"):
            job.employment_type = clean_text(detail["type"])
        posted = parse_date_loose(detail.get("postedDate"))
        if posted:
            job.posted_date = posted.isoformat()
            job.date_source = "posted"
        if detail.get("travelRequired"):
            job.extra["travelRequired"] = clean_text(detail["travelRequired"])
        if detail.get("employeeClass"):
            job.extra["employeeClass"] = clean_text(detail["employeeClass"])
        job.extra["detail_fetched"] = True
        job.extra["detail_version"] = self.detail_version

    @staticmethod
    def _qualifications(summary: Dict[str, Any], parser: Dict[str, Any]) -> str:
        """Structured requirements, when the employer enabled Phenom's parser.

        Not every board has it — Bose returns an empty ``unstructured_summary``
        and keeps requirements inline in the description, which is handled by
        this simply returning an empty string.
        """
        required = clean_text(summary.get("required_features")) or clean_text(parser.get("must_have"))
        preferred = clean_text(summary.get("preferred_features")) or clean_text(parser.get("good_to_have"))
        blocks = []
        if required:
            blocks.append("Required\n" + required)
        if preferred:
            blocks.append("Preferred\n" + preferred)
        return "\n\n".join(blocks)


class PmiScraper(PhenomScraper):
    """Philip Morris International — smoke-free products; Shenzhen R&D site."""

    source = "pmi"
    label = "PMI"
    board = "https://join.pmicareers.com/gb/en"


class PhilipsScraper(PhenomScraper):
    """Philips — health technology and consumer electronics (Dutch).

    Philips still runs a substantial Shenzhen site (formerly Philips Lighting and
    domestic appliances, now health technology), which is unusual for a European
    employer of this size: most keep only a sourcing office in China.
    """

    source = "philips"
    label = "Philips"
    board = "https://www.careers.philips.com/global/en"
    max_pages = 20


class BoseScraper(PhenomScraper):
    """Bose — audio hardware (headphones, speakers, car audio).

    Its Shenzhen and Shanghai sites are audio engineering teams, so this board is
    unusually relevant to an acoustic-test background: postings there include
    Acoustic Test Engineer and Digital Signal Processing Engineer.
    """

    source = "bose"
    label = "Bose"
    board = "https://careers.bose.com/us/en"


class AbbScraper(PhenomScraper):
    """ABB — electrification, motion and robotics (Swiss-Swedish).

    ``careers.abb`` is a Phenom board like PMI/Bose/Philips. Its China board is
    large: ``keywords=China`` reported 368 postings on 2026-11-13, paginated ten
    at a time, so ``max_pages`` must stay high enough to reach the Shanghai and
    Shenzhen entries (they are not at the front of the result order). The
    keyword sweep is deliberately broad and the city filter still runs
    client-side, because Phenom's search matches descriptions too — a
    ``keywords=Shenzhen`` sweep returned Guangzhou and Shanghai jobs.

    Detail pages embed the full HTML description and an exact ``postedDate``,
    so no date fallback is needed.
    """

    source = "abb"
    label = "ABB"
    board = "https://careers.abb/global/en"
    max_pages = 40
