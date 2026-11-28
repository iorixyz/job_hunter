"""SmartRecruiters scraper (Bosch, Western Digital).

SmartRecruiters exposes a genuinely public, documented JSON API — by far the
easiest platform in this project::

    GET https://api.smartrecruiters.com/v1/companies/<companyId>/postings
        ?limit=100&offset=0[&country=cn | &city=Shenzhen]
    GET https://api.smartrecruiters.com/v1/companies/<companyId>/postings/<id>

The list returns ``content[]`` with ``id``, ``name``, ``releasedDate`` and a
structured ``location`` object, plus ``totalFound`` for pagination. The detail
call adds ``jobAd.sections`` split into **jobDescription** and
**qualifications** — so, like PMI, Amazon and Jibe, this source needs no HTML
parsing and gets its requirements as a separate field.

Location handling differs per employer, so each subclass declares its own
``location_queries``:

* **Bosch** honours ``city=`` (Shenzhen → 7 of ~4,900 postings). A full-text
  ``q=Shenzhen`` finds a slightly different set (9), so results are re-checked
  against ``location`` client-side.
* **Western Digital** ignores ``city=`` and ``location=`` entirely (both return
  the whole 346-posting board) but honours ``country=cn`` → 45, all Shenzhen.
  Its ``location.city`` casing is inconsistent ("Shenzhen" and "shenzhen"), which
  is why the client-side comparison is case-insensitive.

``limit`` is capped at 100 server-side; larger values are silently reduced.
"""

from __future__ import annotations

from typing import Any, Dict, Iterable, List, Optional, Tuple

from ..models import Job, clean_text, parse_date_loose, strip_html
from .base import BaseScraper, ScrapeResult

API = "https://api.smartrecruiters.com/v1/companies"
PAGE_SIZE = 100


class SmartRecruitersScraper(BaseScraper):
    """Base class for SmartRecruiters-backed career sites."""

    #: SmartRecruiters company identifier (the slug in the public careers URL).
    company_id = ""
    #: Query parameter sets to try; each is a separate sweep. Empty means one
    #: sweep per configured city using ``city=``.
    location_queries: Tuple[Dict[str, Any], ...] = ()

    detail_version = "1"

    def scrape(self) -> ScrapeResult:
        result = self.new_result()
        found: Dict[str, Job] = {}

        queries = list(self.location_queries) or [{"city": city} for city in self.config.cities]
        for query in queries:
            try:
                self._scan(query, result, found)
            except Exception as exc:  # noqa: BLE001
                self.log.warning("%s %s 抓取失败: %s", self.label, query, exc)
                result.add_note(f"{query} 列表抓取失败: {exc}")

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
            max_workers=int(self.cfg.get("detail_workers", 4)),
            deadline=float(self.cfg.get("detail_deadline", 180)),
            label=self.label,
        )

        result.jobs.extend(found.values())
        result.ok = True
        return result

    # ------------------------------------------------------------------ scan
    def _scan(self, query: Dict[str, Any], result: ScrapeResult, found: Dict[str, Job]) -> None:
        cutoff = self.cutoff_date()
        offset = 0
        max_pages = int(self.cfg.get("max_pages", 6))

        for _ in range(max_pages):
            params = {"limit": PAGE_SIZE, "offset": offset}
            params.update(query)
            response = self.http.get(
                f"{API}/{self.company_id}/postings",
                params=params,
                headers={"Accept": "application/json"},
            )
            payload = response.json() or {}
            entries = payload.get("content") or []
            result.pages += 1
            if not entries:
                break

            for raw in entries:
                job = self._build_job(raw)
                if job is None:
                    continue
                posted = parse_date_loose(job.posted_date)
                if posted and posted < cutoff:
                    continue
                if job.key in found:
                    continue
                found[job.key] = job

            offset += PAGE_SIZE
            if offset >= int(payload.get("totalFound") or 0):
                break

    # ----------------------------------------------------------------- build
    def _build_job(self, raw: Dict[str, Any]) -> Optional[Job]:
        job_id = str(raw.get("id") or "").strip()
        title = clean_text(raw.get("name"))
        if not job_id or not title:
            return None

        location = raw.get("location") or {}
        if isinstance(location, dict):
            location_text = clean_text(location.get("fullLocation")) or ", ".join(
                str(part) for part in (
                    location.get("city"), location.get("region"), location.get("country")
                ) if part
            )
        else:
            location_text = clean_text(location)

        # Compare lower-cased: this API mixes "Shenzhen" and "shenzhen".
        lowered = location_text.lower()
        cities = [c for c in self.config.cities if c.lower() in lowered]
        if not cities:
            return None

        posted = parse_date_loose(raw.get("releasedDate"))
        url = (
            clean_text(raw.get("postingUrl"))
            or f"https://jobs.smartrecruiters.com/{self.company_id}/{job_id}"
        )
        department = raw.get("department")
        if isinstance(department, dict):
            department = department.get("label")

        return Job(
            source=self.source,
            job_id=job_id,
            title=title,
            city=" / ".join(dict.fromkeys(cities)),
            location=location_text,
            url=url,
            posted_date=posted.isoformat() if posted else None,
            date_source="posted" if posted else "unknown",
            extra={
                "ref_number": clean_text(raw.get("refNumber")),
                "department": clean_text(department),
                "detail_fetched": False,
            },
        )

    def _enrich(self, http, job: Job) -> None:
        response = http.get(
            f"{API}/{self.company_id}/postings/{job.job_id}",
            headers={"Accept": "application/json"},
        )
        detail = response.json() or {}
        sections = ((detail.get("jobAd") or {}).get("sections")) or {}

        blocks = []
        for key in ("jobDescription", "additionalInformation"):
            text = strip_html((sections.get(key) or {}).get("text"))
            if text:
                blocks.append(text)
        if blocks:
            job.description = "\n\n".join(blocks)

        qualifications = strip_html((sections.get("qualifications") or {}).get("text"))
        if qualifications:
            job.qualifications = qualifications

        employment = detail.get("typeOfEmployment")
        if isinstance(employment, dict):
            employment = employment.get("label")
        if employment:
            job.employment_type = clean_text(employment)

        job.extra["detail_fetched"] = True
        job.extra["detail_version"] = self.detail_version


class BoschScraper(SmartRecruitersScraper):
    """Bosch Group — automotive and consumer hardware (incl. eBike systems)."""

    source = "bosch"
    label = "Bosch"
    company_id = "BoschGroup"


class WesternDigitalScraper(SmartRecruitersScraper):
    """Western Digital — storage hardware; its China site is Shenzhen."""

    source = "westerndigital"
    label = "Western Digital"
    company_id = "WesternDigital"
    # `city=` is ignored by this tenant; `country=cn` is the only filter honoured.
    location_queries = ({"country": "cn"},)
