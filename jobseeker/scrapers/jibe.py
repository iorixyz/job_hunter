"""Jibe (Radancy) job-board scraper — shared by Keysight and Garmin.

Jibe powers the public careers sites of several large employers and exposes one
uniform JSON endpoint::

    GET https://<board-host>/api/jobs?limit=100&page=N

The response carries ``{"jobs": [{"data": {...}}], "totalCount": N}`` and — this
is the useful part — each record already contains ``description``,
``responsibilities`` and ``qualifications``, so no per-job detail request is
needed (like Amazon, unlike Apple/Meta/NVIDIA).

Location filtering is done **client-side** on the combined location text. Two
reasons learned while probing Keysight:

* ``keywords=China`` is a *text* search and returned 9 China postings.
* Filtering the full board on the ``country`` field alone found only 8, because
  some records leave ``country`` empty while ``full_location`` still says China.
* The broadest recall (10) came from scanning the whole board and matching the
  city names against the configured list.

The boards are small (Garmin ~430 postings, Keysight ~700), so a full scan is a
handful of requests and is not worth trading for a fuzzier search parameter.

Adding another Jibe board is a small subclass: set ``board``, ``job_path`` and
``page_size``.
"""

from __future__ import annotations

from typing import Any, Dict, List, Optional

from ..models import Job, clean_text, parse_date_loose, strip_html
from .base import BaseScraper, ScrapeResult


class JibeScraper(BaseScraper):
    """Base class for Jibe-backed career sites."""

    #: Origin of the board, without a trailing slash.
    board = ""
    #: Optional ``.format(slug=...)`` template for the public posting URL.
    #: Falls back to the record's own ``apply_url`` when empty.
    job_path = ""
    page_size = 100
    max_pages = 12

    detail_version = "1"

    def scrape(self) -> ScrapeResult:
        result = self.new_result()
        listings = self._fetch_all(result)

        wanted: List[Job] = []
        seen_ids = set()
        for raw in listings:
            job_id = str(raw.get("req_id") or raw.get("slug") or "").strip()
            if not job_id or job_id in seen_ids:
                continue
            cities = self._cities_of(raw)
            if not cities:
                continue
            seen_ids.add(job_id)
            job = self._build_job(raw, cities)
            if job is not None:
                wanted.append(job)

        result.scanned = len(wanted)
        self.log.info(
            "%s: %d postings in %s (of %d on the board)",
            self.label, len(wanted), ", ".join(self.config.cities), len(listings),
        )
        if listings and not wanted:
            # Distinguish "the board really has nothing here" from a parser that
            # stopped understanding the response.
            self.log.info(
                "%s: 全站 %d 条岗位中没有 %s 的职位（已在客户端逐条核对）",
                self.label, len(listings), " / ".join(self.config.cities),
            )
        result.jobs.extend(wanted)
        result.ok = True
        return result

    # ------------------------------------------------------------------ scan
    def _fetch_all(self, result: ScrapeResult) -> List[Dict[str, Any]]:
        collected: List[Dict[str, Any]] = []
        max_pages = int(self.cfg.get("max_pages", self.max_pages))
        page_size = int(self.cfg.get("page_size", self.page_size))

        for page in range(1, max_pages + 1):
            response = self.http.get(
                f"{self.board}/api/jobs",
                params={"limit": page_size, "page": page},
                headers={"Accept": "application/json", "Referer": f"{self.board}/"},
            )
            payload = response.json()
            result.pages += 1

            records = payload.get("jobs") or []
            if not records:
                break
            for item in records:
                data = item.get("data") if isinstance(item, dict) else None
                if isinstance(data, dict):
                    collected.append(data)

            total = int(payload.get("totalCount") or 0)
            if len(collected) >= total or len(records) < page_size:
                break

        return collected

    # ----------------------------------------------------------------- build
    def _cities_of(self, raw: Dict[str, Any]) -> List[str]:
        parts = []
        for key in ("city", "country", "state", "full_location", "short_location",
                    "location_name", "multipleLocations"):
            value = raw.get(key)
            if isinstance(value, str):
                parts.append(value)
        for extra in (raw.get("locations") or []):
            if isinstance(extra, str):
                parts.append(extra)
            elif isinstance(extra, dict):
                parts.extend(str(extra.get(k) or "") for k in ("city", "name", "full_location"))
        text = " ".join(parts).lower()
        return [c for c in self.config.cities if c.lower() in text]

    def _build_job(self, raw: Dict[str, Any], cities: List[str]) -> Optional[Job]:
        job_id = str(raw.get("req_id") or raw.get("slug") or "").strip()
        title = clean_text(raw.get("title"))
        if not job_id or not title:
            return None

        url = ""
        if self.job_path:
            url = f"{self.board}{self.job_path.format(slug=raw.get('slug') or job_id)}"
        if not url:
            url = clean_text(raw.get("apply_url")) or f"{self.board}/"

        blocks = [strip_html(raw.get("description")), strip_html(raw.get("responsibilities"))]
        description = "\n\n".join(b for b in blocks if b)
        qualifications = strip_html(raw.get("qualifications"))

        categories = raw.get("category")
        if isinstance(categories, list):
            team = ", ".join(clean_text(c) for c in categories if c)
        else:
            team = clean_text(categories)

        posted = parse_date_loose(raw.get("posted_date")) or parse_date_loose(raw.get("create_date"))

        return Job(
            source=self.source,
            job_id=job_id,
            title=title,
            city=" / ".join(cities),
            location=clean_text(raw.get("full_location") or raw.get("short_location")),
            url=url,
            description=description,
            qualifications=qualifications,
            team=team,
            employment_type=clean_text(raw.get("employment_type")),
            posted_date=posted.isoformat() if posted else None,
            date_source="posted" if posted else "unknown",
            extra={
                "ats_code": clean_text(raw.get("ats_code")),
                "hiring_organization": clean_text(raw.get("hiring_organization")),
                "updated_time": clean_text(raw.get("update_date")),
                # The board ships the full body inline; there is nothing to fetch.
                "detail_fetched": True,
                "detail_version": self.detail_version,
            },
        )


class KeysightScraper(JibeScraper):
    """Keysight Technologies — test & measurement instruments."""

    source = "keysight"
    label = "Keysight"
    board = "https://jobs.keysight.com"
    job_path = "/external/jobs/{slug}"


class GarminScraper(JibeScraper):
    """Garmin — wearables, fitness and outdoor consumer electronics."""

    source = "garmin"
    label = "Garmin"
    board = "https://careers.garmin.com"
    # No stable public slug URL was found for this board, so the record's own
    # apply_url is used instead.
    job_path = ""


class BissellScraper(JibeScraper):
    """BISSELL Homecare — floor-care appliances (vacuums, carpet cleaners).

    The board is Jibe but the ATS behind it is iCIMS; the Jibe API still returns
    the full posting body (4-7k characters) so no detail request is needed. Its
    Shenzhen site carries electronics-integration test roles, which is unusual
    for a mid-sized US appliance maker.
    """

    source = "bissell"
    label = "BISSELL"
    board = "https://careers.bissell.com"
    job_path = "/jobs/{slug}"
