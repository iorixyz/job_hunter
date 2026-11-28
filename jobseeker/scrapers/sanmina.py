"""Sanmina careers scraper (Monster Solutions "HR Department" ATS, HTML).

Sanmina's board is the odd one out among the sources: it runs on Monster
Solutions' ``hrdepartment.com`` ATS, which publishes **no JSON API at all**. The
listing is server-rendered HTML, so this scraper parses a table.

What was checked and does *not* work (recorded so it is not retried):

* ``careers.sanmina.com`` does not resolve at all (DNS failure).
* The advanced-search POST needs a per-session CSRF token **and still ignores
  every filter** — passing a location returned all 974 postings, so filters are
  applied client-side here instead.
* ``?f_job_location_0[]=`` is ignored, and path-style filters return HTTP 403.

Two consequences worth knowing:

1. **No posting date is published anywhere** — not in the listing, not on the
   detail page. Jobs therefore carry ``date_source="unknown"`` and the store
   falls back to first-seen, which is the only signal available.
2. Pagination lives in the *path* (``/jobSearchPaginationExternal_page:2``), not
   in a query string.

At the time of writing the board's 974 postings contain **no China roles at all**
(they are Mexico, USA, India, Singapore, Ireland, Hungary…), so this source is
expected to report zero.
"""

from __future__ import annotations

import html as _html
import re
from typing import Any, Dict, List, Optional, Tuple

from ..models import Job, clean_text, strip_html
from .base import BaseScraper, ScrapeResult

BOARD = "https://sanminacareers.mua.hrdepartment.com"
LIST_PATH = "/hr/ats/JobSearch/viewAll"
DETAIL_PATH = "/hr/ats/Posting/view"
PAGE_SIZE = 100

_ROW = re.compile(r"<tr[^>]*>(.*?)</tr>", re.S | re.I)
_CELL = re.compile(r"<td[^>]*>(.*?)</td>", re.S | re.I)
_LINK = re.compile(r'href="([^"]*Posting/view/(\d+)[^"]*)"', re.I)
_DESCRIPTION_MARKER = re.compile(
    r'<div[^>]*class="[^"]*dhtml_editor_render[^"]*"[^>]*>', re.I
)


class SanminaScraper(BaseScraper):
    """Sanmina Corporation — electronics manufacturing services (EMS)."""

    source = "sanmina"
    label = "Sanmina"
    detail_version = "1"

    def scrape(self) -> ScrapeResult:
        result = self.new_result()
        rows = self._fetch_rows(result)

        found: Dict[str, Job] = {}
        for cells, url, job_id in rows:
            job = self._build_job(cells, url, job_id)
            if job is not None:
                found.setdefault(job.key, job)

        result.scanned = len(found)
        self.log.info(
            "%s: %d postings in %s (of %d listed)",
            self.label, len(found), ", ".join(self.config.cities), len(rows),
        )
        if rows and not found:
            self.log.info(
                "%s: 全站 %d 条岗位中没有 %s 的职位（已在客户端逐条核对）",
                self.label, len(rows), " / ".join(self.config.cities),
            )

        pending = [j for j in found.values() if self.needs_detail(j.job_id)]
        self.enrich_many(
            pending,
            self._enrich,
            max_workers=int(self.cfg.get("detail_workers", 4)),
            deadline=float(self.cfg.get("detail_deadline", 180)),
            label=self.label,
        )

        result.jobs.extend(found.values())
        result.ok = True
        return result

    # ------------------------------------------------------------------ scan
    def _fetch_rows(self, result: ScrapeResult) -> List[Tuple[List[str], str, str]]:
        max_pages = int(self.cfg.get("max_pages", 10))
        collected: List[Tuple[List[str], str, str]] = []

        for page in range(1, max_pages + 1):
            url = (
                f"{BOARD}{LIST_PATH}"
                f"/jobSearchPaginationExternal_pageSize:{PAGE_SIZE}"
                f"/jobSearchPaginationExternal_page:{page}"
            )
            response = self.http.get(url, headers={"Accept": "text/html"})
            result.pages += 1
            body = response.text or ""
            if "jobSearchResultsGrid" not in body:
                break

            page_rows = 0
            for row in _ROW.findall(body):
                parsed = self._parse_row(row)
                if parsed is None:
                    continue
                collected.append(parsed)
                page_rows += 1
            if page_rows == 0:
                break

            # Stop once the reported total has been consumed.
            match = re.search(r"Displaying\s+\d+\s*-\s*(\d+)\s+of\s+(\d+)", body)
            if match and int(match.group(1)) >= int(match.group(2)):
                break

        return collected

    def _parse_row(self, row: str) -> Optional[Tuple[List[str], str, str]]:
        cells = [clean_text(strip_html(c)) for c in _CELL.findall(row)]
        if len(cells) < 4:
            return None
        link = _LINK.search(row)
        if not link:
            return None
        job_id = link.group(2)
        href = _html.unescape(link.group(1))
        url = href if href.startswith("http") else f"{BOARD}{href}"
        return cells, url, job_id

    # ----------------------------------------------------------------- build
    def _build_job(self, cells: List[str], url: str, job_id: str) -> Optional[Job]:
        title, _req, category, location = cells[0], cells[1], cells[2], cells[3]
        if not title:
            return None

        cities = [c for c in self.config.cities if c.lower() in location.lower()]
        if not cities:
            return None

        return Job(
            source=self.source,
            job_id=job_id,
            title=title,
            city=" / ".join(cities),
            location=location,
            url=url,
            team=category,
            # This ATS publishes no posting date at all; the store falls back to
            # first-seen, which is the only signal available.
            posted_date=None,
            date_source="unknown",
            extra={"category": category, "detail_fetched": False},
        )

    def _enrich(self, http, job: Job) -> None:
        response = http.get(job.url, headers={"Accept": "text/html"})
        body = response.text or ""
        description = self._extract_description(body)
        if description:
            job.description = description
        job.extra["detail_fetched"] = True
        job.extra["detail_version"] = self.detail_version

    @staticmethod
    def _extract_description(body: str) -> str:
        """Pull the ``dhtml_editor_render`` block, honouring nested ``<div>``s."""
        marker = _DESCRIPTION_MARKER.search(body)
        if not marker:
            return ""
        start = marker.end()
        depth = 1
        pos = start
        for match in re.finditer(r"<div\b[^>]*>|</div>", body[start:], re.I):
            if match.group(0).lower().startswith("<div"):
                depth += 1
            else:
                depth -= 1
                if depth == 0:
                    pos = start + match.start()
                    break
        else:
            pos = min(len(body), start + 40000)
        return strip_html(body[start:pos])
