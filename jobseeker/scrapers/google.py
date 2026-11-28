"""Google careers scraper.

The results page server-renders its data into an ``AF_initDataCallback`` chunk
(``ds:1``). Each job is a positional array, so the field indices below are
documented to keep the mapping maintainable.
"""

from __future__ import annotations

import datetime as _dt
import html as _html
import re
from typing import Any, Dict, List, Optional

from ..models import Job, clean_text, parse_date_loose, strip_html
from .base import BaseScraper, ScrapeResult, extract_balanced

RESULTS_URL = "https://www.google.com/about/careers/applications/jobs/results/"
JOB_URL = "https://www.google.com/about/careers/applications/jobs/results/{slug}"

# Positional indices inside each job array of the ds:1 payload.
F_ID = 0
F_TITLE = 1
F_RESPONSIBILITIES = 3
F_QUALIFICATIONS_SHORT = 4
F_LOCATIONS = 9
F_ABOUT = 10
F_DATE_POSTED = 12
F_DATE_UPDATED = 13
F_VALID_THROUGH = 14
F_QUALIFICATIONS = 19

_JOB_ID_RE = re.compile(r"jobs/results/(\d+)-([a-z0-9\-]+)", re.I)


class GoogleScraper(BaseScraper):
    source = "google"
    label = "Google"

    def scrape(self) -> ScrapeResult:
        result = self.new_result()
        max_pages = int(self.cfg.get("max_pages", 12))
        seen: Dict[str, Dict[str, Any]] = {}

        for city in self.config.cities:
            query = f"{city}, China"
            try:
                self._scan_city(city, query, max_pages, result, seen)
            except Exception as exc:  # noqa: BLE001
                self.log.warning("Google %s scan failed: %s", city, exc)
                result.add_note(f"{city} 列表抓取失败: {exc}")

        if not seen and result.notes:
            result.ok = False
            result.error = "; ".join(result.notes)
            return result

        result.scanned = len(seen)
        self.log.info("Google: %d fresh postings in %s", len(seen), ", ".join(self.config.cities))
        result.jobs.extend(seen.values())
        result.ok = True
        return result

    # ------------------------------------------------------------------ scan
    def _scan_city(
        self,
        city: str,
        query: str,
        max_pages: int,
        result: ScrapeResult,
        seen: Dict[str, Job],
    ) -> None:
        cutoff = self.cutoff_date()

        for page in range(1, max_pages + 1):
            url = f"{RESULTS_URL}?location={_quote(query)}&page={page}"
            body = self.http.get_text(url, headers={"Referer": RESULTS_URL})
            payload = self._extract_payload(body)
            result.pages += 1
            if payload is None:
                raise RuntimeError(f"无法解析 Google 结果页 (page {page})")

            jobs = payload[0] if payload and isinstance(payload[0], list) else []
            if not jobs:
                break

            slug_map = self._slug_map(body)
            fresh_on_page = 0
            for entry in jobs:
                job = self._build_job(entry, slug_map)
                if job is None:
                    continue
                posted = parse_date_loose(job.posted_date)
                if posted and posted < cutoff:
                    continue
                fresh_on_page += 1
                # Prefer the record whose locations actually include this city.
                if city.lower() in job.location.lower() or not job.city:
                    job.city = city
                existing = seen.get(job.key)
                if existing is None:
                    seen[job.key] = job
                elif city not in existing.city:
                    existing.city = f"{existing.city} / {city}".strip(" /")

            if fresh_on_page == 0 or len(jobs) < 20:
                break

    @staticmethod
    def _extract_payload(body: str) -> Optional[List[Any]]:
        marker = "AF_initDataCallback({key: 'ds:1'"
        pos = body.find(marker)
        if pos < 0:
            return None
        data_pos = body.find("data:", pos)
        if data_pos < 0:
            return None
        start = body.find("[", data_pos)
        if start < 0:
            return None
        chunk = extract_balanced(body, start, "[", "]")
        if not chunk:
            return None
        import json

        try:
            parsed = json.loads(chunk)
        except json.JSONDecodeError:
            return None
        return parsed if isinstance(parsed, list) else None

    @staticmethod
    def _slug_map(body: str) -> Dict[str, str]:
        mapping: Dict[str, str] = {}
        for match in _JOB_ID_RE.finditer(body):
            job_id, slug = match.group(1), match.group(2)
            mapping.setdefault(job_id, f"{job_id}-{slug}")
        return mapping

    # ----------------------------------------------------------------- build
    def _build_job(self, entry: List[Any], slug_map: Dict[str, str]) -> Optional[Job]:
        try:
            job_id = str(entry[F_ID])
            title = clean_text(entry[F_TITLE])
        except (IndexError, TypeError):
            return None
        if not job_id or not title:
            return None

        locations = self._locations(entry)
        posted = parse_date_loose(self._at(entry, F_DATE_POSTED))
        updated = parse_date_loose(self._at(entry, F_DATE_UPDATED))
        valid_through = parse_date_loose(self._at(entry, F_VALID_THROUGH))

        about = strip_html(self._text_at(entry, F_ABOUT))
        responsibilities = strip_html(self._text_at(entry, F_RESPONSIBILITIES))
        description = "\n\n".join(part for part in (about, responsibilities) if part)

        quals = "\n\n".join(
            part
            for part in (
                strip_html(self._text_at(entry, F_QUALIFICATIONS_SHORT)),
                strip_html(self._text_at(entry, F_QUALIFICATIONS)),
            )
            if part
        )

        cities = [c for c in self.config.cities if c.lower() in locations.lower()]
        slug = slug_map.get(job_id) or f"{job_id}"

        return Job(
            source=self.source,
            job_id=job_id,
            title=title,
            city=" / ".join(cities),
            location=locations,
            url=JOB_URL.format(slug=slug),
            description=description,
            qualifications=quals,
            employment_type="",
            posted_date=posted.isoformat() if posted else None,
            date_source="posted" if posted else "unknown",
            extra={
                "date_updated": updated.isoformat() if updated else None,
                "valid_through": valid_through.isoformat() if valid_through else None,
            },
        )

    @staticmethod
    def _at(entry: List[Any], index: int) -> Any:
        try:
            return entry[index]
        except (IndexError, TypeError):
            return None

    @staticmethod
    def _text_at(entry: List[Any], index: int) -> str:
        value = GoogleScraper._at(entry, index)
        if isinstance(value, list):
            # These fields are [null, "<html>"] shaped.
            for item in value:
                if isinstance(item, str) and item.strip():
                    return item
            return ""
        return value if isinstance(value, str) else ""

    @staticmethod
    def _locations(entry: List[Any]) -> str:
        raw = GoogleScraper._at(entry, F_LOCATIONS)
        names: List[str] = []
        if isinstance(raw, list):
            for group in raw:
                if isinstance(group, list) and group and isinstance(group[0], str):
                    names.append(clean_text(group[0]))
                elif isinstance(group, str):
                    names.append(clean_text(group))
        return ", ".join(dict.fromkeys(n for n in names if n))


def _quote(value: str) -> str:
    import urllib.parse

    return urllib.parse.quote(value)
