"""Amazon careers scraper (amazon.jobs search JSON API).

Unlike the other sources this endpoint returns the full posting body inline, so
no detail request is needed.
"""

from __future__ import annotations

from typing import Any, Dict, List, Optional

from ..models import Job, clean_text, parse_date_loose, strip_html
from .base import BaseScraper, ScrapeResult

SEARCH_URL = "https://www.amazon.jobs/en/search.json"
PUBLIC_BASE = "https://www.amazon.jobs"


class AmazonScraper(BaseScraper):
    source = "amazon"
    label = "Amazon"

    def scrape(self) -> ScrapeResult:
        result = self.new_result()
        page_size = int(self.cfg.get("page_size", 100))
        max_pages = int(self.cfg.get("max_pages", 8))
        seen: Dict[str, Job] = {}

        for city in self.config.cities:
            try:
                self._scan_city(city, page_size, max_pages, result, seen)
            except Exception as exc:  # noqa: BLE001
                self.log.warning("Amazon %s scan failed: %s", city, exc)
                result.add_note(f"{city} 列表抓取失败: {exc}")

        if not seen and result.notes:
            result.ok = False
            result.error = "; ".join(result.notes)
            return result

        result.scanned = len(seen)
        self.log.info("Amazon: %d fresh postings in %s", len(seen), ", ".join(self.config.cities))
        result.jobs.extend(seen.values())
        result.ok = True
        return result

    # ------------------------------------------------------------------ scan
    def _scan_city(
        self,
        city: str,
        page_size: int,
        max_pages: int,
        result: ScrapeResult,
        seen: Dict[str, Job],
    ) -> None:
        cutoff = self.cutoff_date()
        offset = 0

        for _ in range(max_pages):
            response = self.http.get(
                SEARCH_URL,
                params={
                    "normalized_country_code[]": "CHN",
                    "city": city,
                    "result_limit": page_size,
                    "offset": offset,
                    "sort": "recent",
                },
                headers={"Referer": f"{PUBLIC_BASE}/en/search", "Accept": "application/json"},
            )
            data = response.json()
            result.pages += 1

            jobs = data.get("jobs") or []
            if not jobs:
                break

            for raw in jobs:
                job = self._build_job(raw, city)
                if job is None:
                    continue
                posted = parse_date_loose(job.posted_date)
                if posted and posted < cutoff:
                    continue
                existing = seen.get(job.key)
                if existing is None:
                    seen[job.key] = job
                elif city not in existing.city:
                    existing.city = f"{existing.city} / {city}".strip(" /")

            offset += page_size
            total = int(data.get("hits") or 0)
            if offset >= total:
                break

    # ----------------------------------------------------------------- build
    def _build_job(self, raw: Dict[str, Any], city: str) -> Optional[Job]:
        job_id = str(raw.get("id_icims") or raw.get("id") or "").strip()
        title = clean_text(raw.get("title"))
        if not job_id or not title:
            return None

        path = raw.get("job_path") or ""
        url = f"{PUBLIC_BASE}{path}" if path.startswith("/") else path
        posted = parse_date_loose(raw.get("posted_date"))

        description = strip_html(raw.get("description"))
        quals = "\n\n".join(
            part
            for part in (
                self._qualifications(raw.get("basic_qualifications"), "Basic qualifications"),
                self._qualifications(raw.get("preferred_qualifications"), "Preferred qualifications"),
            )
            if part
        )

        team = raw.get("team")
        if isinstance(team, dict):
            team_name = clean_text(team.get("label"))
        else:
            team_name = clean_text(team)

        cities = [c for c in self.config.cities if c.lower() in clean_text(raw.get("city")).lower()] or [city]

        return Job(
            source=self.source,
            job_id=job_id,
            title=title,
            city=" / ".join(dict.fromkeys(cities)),
            location=clean_text(raw.get("location")) or clean_text(raw.get("normalized_location")),
            url=url,
            description=description,
            qualifications=quals,
            team=team_name,
            employment_type=clean_text(raw.get("job_schedule_type")),
            posted_date=posted.isoformat() if posted else None,
            date_source="posted" if posted else "unknown",
            extra={
                "job_category": clean_text(raw.get("job_category")),
                "business_category": clean_text(raw.get("business_category")),
                "company_name": clean_text(raw.get("company_name")),
                "updated_time": clean_text(raw.get("updated_time")),
            },
        )

    @staticmethod
    def _qualifications(value: Any, heading: str) -> str:
        text = strip_html(value)
        if not text:
            return ""
        return f"{heading}\n{text}"
