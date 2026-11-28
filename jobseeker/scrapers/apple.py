"""Apple careers scraper.

jobs.apple.com is a server-rendered Remix app: the search page embeds the full
result set in ``window.__staticRouterHydrationData`` and the detail page embeds
``loaderData.jobDetails``. Both are read with :func:`extract_remix_hydration`.
"""

from __future__ import annotations

import datetime as _dt
import re
from typing import Any, Dict, List, Optional

from ..models import Job, clean_text, strip_html
from .base import BaseScraper, ScrapeResult, extract_remix_hydration

SEARCH_URL = "https://jobs.apple.com/en-us/search"
DETAIL_URL = "https://jobs.apple.com/en-us/details/{pid}/{slug}"

# Apple encodes locations as "<city>-state<id>" / "<country>-<ISO>".
LOCATION_CODES = {
    "Shanghai": "shanghai-state157",
    "Shenzhen": "shenzhen-state174",
}

PAGE_SIZE = 20


class AppleScraper(BaseScraper):
    source = "apple"
    label = "Apple"
    # v2: also read responsibilities + minimum/preferred qualifications.
    detail_version = "2"

    def scrape(self) -> ScrapeResult:
        result = self.new_result()
        max_pages = int(self.cfg.get("max_pages", 20))
        candidates: Dict[str, Dict[str, Any]] = {}

        for city, code in LOCATION_CODES.items():
            try:
                found = self._scan_city(city, code, max_pages, result)
            except Exception as exc:  # noqa: BLE001 - one city must not kill the run
                self.log.warning("Apple %s scan failed: %s", city, exc)
                result.add_note(f"{city} 列表抓取失败: {exc}")
                continue
            for item in found:
                key = item["positionId"]
                entry = candidates.setdefault(key, {"cities": set(), "raw": item})
                entry["cities"].add(city)

        if not candidates and result.notes:
            result.ok = False
            result.error = "; ".join(result.notes)
            return result

        result.scanned = len(candidates)
        self.log.info("Apple: %d fresh postings in %s", len(candidates), ", ".join(LOCATION_CODES))

        jobs: List[Job] = []
        for key, entry in candidates.items():
            raw = entry["raw"]
            cities = sorted(entry["cities"]) or self._cities_from_locations(raw.get("locations") or [])
            job = self._build_job(raw, cities)
            if job is not None:
                jobs.append(job)

        # The detail page holds the full description. Only new postings are
        # fetched (older ones are cached from previous runs), and the batch is
        # bounded by both a count and a time budget.
        max_details = int(self.cfg.get("max_detail_fetches", 40))
        pending = [j for j in jobs if self.needs_detail(j.job_id)]
        cached_count = len(jobs) - len(pending)
        if len(pending) > max_details:
            result.add_note(f"Apple 本次待抓详情 {len(pending)} 条，仅取前 {max_details} 条，其余下次补齐")
            pending = pending[:max_details]

        self.log.info("Apple: %d 个岗位，需抓详情 %d 条（缓存复用 %d 条）", len(jobs), len(pending), cached_count)
        self.enrich_many(
            pending,
            self._enrich,
            max_workers=int(self.cfg.get("detail_workers", 4)),
            deadline=float(self.cfg.get("detail_deadline", 300)),
            label="Apple",
        )

        result.jobs.extend(jobs)
        result.ok = True
        return result

    # ------------------------------------------------------------------ scan
    def _scan_city(self, city: str, code: str, max_pages: int, result: ScrapeResult) -> List[Dict[str, Any]]:
        collected: List[Dict[str, Any]] = []
        cutoff = self.cutoff_date()

        for page in range(1, max_pages + 1):
            url = f"{SEARCH_URL}?location={code}&sort=newest&page={page}"
            html = self.http.get_text(url, headers={"Referer": "https://jobs.apple.com/en-us/search"})
            data = extract_remix_hydration(html)
            if not data:
                raise RuntimeError(f"无法解析 Apple 搜索页 (page {page})")

            search = (data.get("loaderData") or {}).get("search") or {}
            items = search.get("searchResults") or []
            result.pages += 1
            if not items:
                break

            oldest_on_page: Optional[_dt.date] = None
            for item in items:
                posted = self._posted_date(item)
                if posted and (oldest_on_page is None or posted < oldest_on_page):
                    oldest_on_page = posted
                if posted and posted < cutoff:
                    continue
                collected.append(item)

            # Results are sorted newest-first, so once a page reaches past the
            # window every later page is older too.
            if oldest_on_page and oldest_on_page < cutoff:
                break
            if len(items) < PAGE_SIZE:
                break

        return collected

    @staticmethod
    def _posted_date(item: Dict[str, Any]) -> Optional[_dt.date]:
        from ..models import parse_date_loose

        return parse_date_loose(item.get("postDateInGMT")) or parse_date_loose(item.get("postingDate"))

    # ----------------------------------------------------------------- build
    def _build_job(self, raw: Dict[str, Any], cities: List[str]) -> Optional[Job]:
        position_id = str(raw.get("positionId") or "").strip()
        title = clean_text(raw.get("postingTitle"))
        if not position_id or not title:
            return None

        slug = raw.get("transformedPostingTitle") or re.sub(r"[^a-z0-9]+", "-", title.lower()).strip("-")
        posted = self._posted_date(raw)
        locations = raw.get("locations") or []
        location_text = ", ".join(
            dict.fromkeys(
                clean_text(loc.get("name") or loc.get("city") or loc.get("countryName"))
                for loc in locations
                if loc
            )
        )

        return Job(
            source=self.source,
            job_id=position_id,
            title=title,
            city=" / ".join(cities),
            location=location_text,
            url=DETAIL_URL.format(pid=position_id, slug=slug),
            description=clean_text(raw.get("jobSummary")),
            team=clean_text((raw.get("team") or {}).get("teamName")),
            employment_type=clean_text(raw.get("type")),
            posted_date=posted.isoformat() if posted else None,
            date_source="posted" if posted else "unknown",
            extra={"reqId": raw.get("reqId"), "weeklyHours": raw.get("standardWeeklyHours"), "detail_fetched": False},
        )

    def _enrich(self, http, job: Job) -> None:
        """Fetch the detail page for the full posting (best effort).

        Apple splits a posting across several fields. Reading only
        ``description`` throws away roughly three quarters of the text —
        ``responsibilities`` alone is often longer than the description, and the
        two qualification fields hold the actual requirements.
        """
        html = http.get_text(job.url)
        data = extract_remix_hydration(html)
        details = ((data or {}).get("loaderData") or {}).get("jobDetails") or {}
        jd = details.get("jobsData") or {}
        if not jd:
            return

        blocks = [
            strip_html(jd.get("description")),
            clean_text(jd.get("jobSummary")) if not jd.get("description") else "",
            strip_html(jd.get("responsibilities")),
        ]
        description = "\n\n".join(b for b in blocks if b)
        if description:
            job.description = description

        qualifications = []
        for key, heading in (
            ("minimumQualifications", "Minimum qualifications"),
            ("preferredQualifications", "Preferred qualifications"),
        ):
            text = strip_html(jd.get(key))
            if text:
                qualifications.append(f"{heading}\n{text}")
        if qualifications:
            job.qualifications = "\n\n".join(qualifications)

        if jd.get("postingTitle"):
            job.title = clean_text(jd["postingTitle"])
        if jd.get("teamNames"):
            job.team = ", ".join(clean_text(t) for t in jd["teamNames"] if t) or job.team
        if jd.get("employmentType"):
            job.employment_type = clean_text(jd["employmentType"]) or job.employment_type
        locations = jd.get("locations") or []
        if locations:
            job.location = ", ".join(
                dict.fromkeys(clean_text(loc.get("name") or loc.get("city")) for loc in locations if loc)
            ) or job.location
            detected = self._cities_from_locations(locations)
            if detected:
                job.city = " / ".join(detected)
        if jd.get("standardWeeklyHours"):
            job.extra["weeklyHours"] = jd["standardWeeklyHours"]
        if jd.get("team"):
            job.team = clean_text((jd.get("team") or {}).get("teamName")) or job.team
        job.extra["detail_fetched"] = True
        job.extra["detail_version"] = self.detail_version

    def _cities_from_locations(self, locations: List[Dict[str, Any]]) -> List[str]:
        text = " | ".join(
            " ".join(
                str(loc.get(field) or "")
                for field in ("name", "city", "stateProvince", "countryName", "metro")
            )
            for loc in locations
            if loc
        )
        found = []
        for city in self.config.cities:
            aliases = {"Shanghai": ["shanghai"], "Shenzhen": ["shenzhen"]}.get(city, [city.lower()])
            if any(alias in text.lower() for alias in aliases):
                found.append(city)
        return found
