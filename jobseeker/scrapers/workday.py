"""Workday CXS scraper — shared by NVIDIA, Zebra and the other tenants below.

Workday's public JSON endpoint is::

    POST https://<tenant>.wdN.myworkdayjobs.com/wday/cxs/<tenant>/<Site>/jobs
    Content-Type: application/json
    {"appliedFacets": {"locations": ["<facetId>"]}, "limit": 20, "offset": 0,
     "searchText": "", "sortBy": "postedDate"}

    GET  .../wday/cxs/<tenant>/<Site><externalPath>   -> .jobPostingInfo

Several Workday behaviours are worth recording, because each one silently
degrades a scraper:

* **Tenant names are not company names**, and the pod number is not a constant —
  NVIDIA lives on ``nvidia.wd5``, Zebra on ``zebra.wd501``. Guessing wd1/wd3/wd5
  fails with HTTP 422 ("tenant not found").
* ``Content-Type: application/json`` is **required**; without it Workday answers
  HTTP 500. ``GET`` on the jobs endpoint returns 400 — it must be POST.
* **``total`` is only populated on the first request.** Later pages report
  ``total: 0``, so a loop that terminates on ``offset >= total`` stops after one
  page. This scraper instead loops until ``jobPostings`` comes back empty, and
  de-duplicates by job id because deep offsets repeat entries.
* The list only exposes a *relative* ``postedOn`` ("Posted 3 Days Ago"), so the
  list pass uses the age to stop early (results are newest-first) and the exact
  ``startDate`` is read from the detail endpoint for postings that survive.
* Location facets are discovered from the first response's ``facets[]`` entry
  ``locationMainGroup`` rather than hard-coded — facet ids are tenant-specific
  opaque hashes.
"""

from __future__ import annotations

import datetime as _dt
import re
from typing import Any, Dict, List, Optional

from ..models import Job, clean_text, parse_date_loose, strip_html
from .base import BaseScraper, ScrapeResult

PAGE_SIZE = 20
_DAYS_RE = re.compile(r"(\d+)\s*\+?\s*days?", re.I)


class WorkdayScraper(BaseScraper):
    """Base class for Workday CXS career sites."""

    #: ``https://<tenant>.wdN.myworkdayjobs.com/wday/cxs/<tenant>/<Site>``
    cxs_base = ""
    #: ``https://<tenant>.wdN.myworkdayjobs.com/<Site>`` (for human-facing URLs)
    public_base = ""
    sort_by = "postedDate"

    #: Whether to resolve a city -> location facet id and filter by it.
    #:
    #: Some tenants expose a *nested* location facet (Country / State / City
    #: groups) whose ids the CXS endpoint rejects with HTTP 502 instead of
    #: ignoring them. Where that happens the keyword fallback works fine, so the
    #: facet lookup is simply skipped rather than retried.
    use_location_facets = True

    detail_version = "1"

    def scrape(self) -> ScrapeResult:
        result = self.new_result()
        max_pages = int(self.cfg.get("max_pages", 15))
        candidates: Dict[str, Dict[str, Any]] = {}

        if self.use_location_facets:
            try:
                facets = self._location_facets()
            except Exception as exc:  # noqa: BLE001
                self.log.warning("%s: 无法获取地点 facet: %s", self.label, exc)
                facets = {}
        else:
            facets = {}

        for city in self.config.cities:
            facet = facets.get(city)
            try:
                listings = self._scan_city(city, facet, max_pages, result)
            except Exception as exc:  # noqa: BLE001
                self.log.warning("%s %s 扫描失败: %s", self.label, city, exc)
                result.add_note(f"{city} 列表抓取失败: {exc}")
                continue
            for listing in listings:
                path = listing.get("externalPath") or ""
                if not path:
                    continue
                entry = candidates.setdefault(path, {"cities": set(), "raw": listing})
                entry["cities"].add(city)

        if not candidates and result.notes:
            result.ok = False
            result.error = "; ".join(result.notes)
            return result

        result.scanned = len(candidates)
        self.log.info(
            "%s: %d recent postings in %s",
            self.label, len(candidates), ", ".join(self.config.cities),
        )

        jobs: List[Job] = []
        for path, entry in candidates.items():
            job = self._build_job(entry["raw"], path, sorted(entry["cities"]))
            if job is not None:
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
            deadline=float(self.cfg.get("detail_deadline", 240)),
            label=self.label,
        )

        for job in jobs:
            posted = parse_date_loose(job.posted_date)
            if posted and posted < self.cutoff_date():
                continue
            result.jobs.append(job)

        result.ok = True
        return result

    # ----------------------------------------------------------------- facets
    def _location_facets(self) -> Dict[str, str]:
        """Map configured city names to Workday location facet ids."""
        response = self.http.post_json(
            f"{self.cxs_base}/jobs",
            {"appliedFacets": {}, "limit": PAGE_SIZE, "offset": 0, "searchText": ""},
            headers={"Referer": f"{self.public_base}/", "Accept": "application/json"},
        )
        payload = response.json() or {}
        found: Dict[str, str] = {}
        for group in payload.get("facets") or []:
            if group.get("facetParameter") != "locationMainGroup":
                continue
            for bucket in group.get("values") or []:
                for value in bucket.get("values") or []:
                    descriptor = str(value.get("descriptor") or "")
                    for city in self.config.cities:
                        if city.lower() in descriptor.lower() and city not in found:
                            found[city] = str(value.get("id"))
        if found:
            self.log.debug("%s 地点 facet: %s", self.label, found)
        return found

    # ------------------------------------------------------------------ scan
    def _scan_city(
        self, city: str, facet: Optional[str], max_pages: int, result: ScrapeResult
    ) -> List[Dict[str, Any]]:
        collected: List[Dict[str, Any]] = []
        offset = 0

        for _ in range(max_pages):
            applied: Dict[str, Any] = {"locations": [facet]} if facet else {}
            payload: Dict[str, Any] = {
                "appliedFacets": applied,
                "limit": PAGE_SIZE,
                "offset": offset,
                "searchText": "" if facet else city,
                "sortBy": self.sort_by,
            }
            response = self.http.post_json(
                f"{self.cxs_base}/jobs",
                payload,
                headers={"Referer": f"{self.public_base}/", "Accept": "application/json"},
            )
            data = response.json() or {}
            result.pages += 1

            postings = data.get("jobPostings") or []
            if not postings:
                break

            stop = False
            for item in postings:
                age = self._age_days(item.get("postedOn"))
                if age is not None and age > self.fetch_days:
                    # Sorted newest-first: everything after this is older.
                    stop = True
                    continue
                collected.append(item)

            offset += PAGE_SIZE
            if stop:
                break

        return collected

    @staticmethod
    def _age_days(posted_on: Optional[str]) -> Optional[int]:
        """Convert Workday's relative ``postedOn`` text to an age in days."""
        if not posted_on:
            return None
        low = str(posted_on).strip().lower()
        if "today" in low:
            return 0
        if "yesterday" in low:
            return 1
        match = _DAYS_RE.search(low)
        if match:
            return 30 if "+" in low else int(match.group(1))
        return None

    # ----------------------------------------------------------------- build
    def _build_job(self, listing: Dict[str, Any], path: str, cities: List[str]) -> Optional[Job]:
        title = clean_text(listing.get("title"))
        if not title:
            return None
        location = clean_text(listing.get("locationsText"))
        detected = self._cities_in(location) or cities

        return Job(
            source=self.source,
            job_id=self._job_id(listing, path),
            title=title,
            city=" / ".join(detected),
            location=location,
            url=f"{self.public_base}{path}",
            posted_date=None,
            date_source="unknown",
            extra={
                "externalPath": path,
                "postedOn": listing.get("postedOn"),
                "reqId": self._req_id(listing),
                "detail_fetched": False,
            },
        )

    def _enrich(self, http, job: Job) -> None:
        path = (job.extra or {}).get("externalPath") or ""
        if not path:
            self._apply_relative_date(job)
            return
        try:
            data = http.get_json(
                f"{self.cxs_base}{path}",
                headers={"Referer": f"{self.public_base}/", "Accept": "application/json"},
            )
        except Exception as exc:  # noqa: BLE001 - fall back to the relative date
            self.log.debug("%s detail failed for %s: %s", self.label, job.job_id, exc)
            self._apply_relative_date(job)
            return

        info = (data or {}).get("jobPostingInfo") or {}
        if not info:
            self._apply_relative_date(job)
            return

        posted = parse_date_loose(info.get("startDate"))
        if posted:
            job.posted_date = posted.isoformat()
            job.date_source = "posted"
        else:
            self._apply_relative_date(job)

        description = strip_html(info.get("jobDescription"))
        if description:
            job.description = description
        if info.get("location"):
            job.location = clean_text(info["location"])
            detected = self._cities_in(job.location)
            if detected:
                job.city = " / ".join(detected)
        if info.get("timeType"):
            job.employment_type = clean_text(info["timeType"])
        if info.get("externalUrl"):
            job.url = info["externalUrl"]
        job.extra["reqId"] = info.get("jobReqId") or job.extra.get("reqId")
        job.extra["detail_fetched"] = True
        job.extra["detail_version"] = self.detail_version

    def _apply_relative_date(self, job: Job) -> None:
        age = self._age_days((job.extra or {}).get("postedOn"))
        if age is None:
            return
        job.posted_date = (_dt.date.today() - _dt.timedelta(days=age)).isoformat()
        job.date_source = "posted_relative"

    def _cities_in(self, text: str) -> List[str]:
        low = (text or "").lower()
        return [c for c in self.config.cities if c.lower() in low]

    @staticmethod
    def _job_id(listing: Dict[str, Any], path: str) -> str:
        for value in listing.get("bulletFields") or []:
            if value:
                return str(value)
        return path.rstrip("/").split("_")[-1] or path

    @staticmethod
    def _req_id(listing: Dict[str, Any]) -> Optional[str]:
        fields = listing.get("bulletFields") or []
        return str(fields[0]) if fields else None


class NvidiaScraper(WorkdayScraper):
    """NVIDIA — GPUs and accelerated computing."""

    source = "nvidia"
    label = "NVIDIA"
    cxs_base = "https://nvidia.wd5.myworkdayjobs.com/wday/cxs/nvidia/NVIDIAExternalCareerSite"
    public_base = "https://nvidia.wd5.myworkdayjobs.com/NVIDIAExternalCareerSite"


class LogitechScraper(WorkdayScraper):
    """Logitech — peripherals (mice, keyboards, webcams, video conferencing).

    The Shenzhen site carries manufacturing/NPI roles while Shanghai is mostly
    marketing. Note the site id keeps a capital ``L`` in the CXS path.
    """

    source = "logitech"
    label = "Logitech"
    cxs_base = "https://logitech.wd5.myworkdayjobs.com/wday/cxs/logitech/Logitech"
    public_base = "https://logitech.wd5.myworkdayjobs.com/Logitech"


class DysonScraper(WorkdayScraper):
    """Dyson — consumer appliances (vacuums, hair care, air treatment).

    ``careers.dyson.com`` sits behind Cloudflare and answers 403 for every
    header combination tried, so the Workday tenant was found via a job deep
    link instead. Its China engineering site is Shenzhen.
    """

    source = "dyson"
    label = "Dyson"
    cxs_base = "https://dyson.wd3.myworkdayjobs.com/wday/cxs/dyson/dyson_careers"
    public_base = "https://dyson.wd3.myworkdayjobs.com/dyson_careers"


class ZebraScraper(WorkdayScraper):
    """Zebra Technologies — barcode, RFID and mobile computing hardware.

    Note the unusual pod: Zebra's tenant lives on ``wd501`` (not wd1/wd3/wd5).
    """

    source = "zebra"
    label = "Zebra"
    cxs_base = "https://zebra.wd501.myworkdayjobs.com/wday/cxs/zebra/Zebra_careers"
    public_base = "https://zebra.wd501.myworkdayjobs.com/Zebra_careers"


class SonosScraper(WorkdayScraper):
    """Sonos — multi-room audio (speakers, amps, headphones).

    A mid-sized Western consumer-electronics company (~2,000 staff) with a small
    Shenzhen sourcing office rather than a large manufacturing presence, so the
    postings are few but the operational ones are directly relevant.
    """

    source = "sonos"
    label = "Sonos"
    cxs_base = "https://sonos.wd1.myworkdayjobs.com/wday/cxs/sonos/Sonos"
    public_base = "https://sonos.wd1.myworkdayjobs.com/Sonos"


class SignifyScraper(WorkdayScraper):
    """Signify — Philips Hue and connected lighting (Dutch, ex-Philips Lighting).

    The tenant is ``lighting`` and the career site is ``jobs-and-careers``;
    neither matches the company name, which is why guessing the usual
    ``<company>.wdN`` pattern does not find it.
    """

    source = "signify"
    label = "Signify"
    #: This tenant's location facet is nested (Country/State/City groups) and its
    #: ids make the CXS endpoint return HTTP 502, so the keyword sweep is used.
    use_location_facets = False
    cxs_base = "https://lighting.wd3.myworkdayjobs.com/wday/cxs/lighting/jobs-and-careers"
    public_base = "https://lighting.wd3.myworkdayjobs.com/jobs-and-careers"


class IntelScraper(WorkdayScraper):
    """Intel — semiconductors.

    The career site is ``intel.wd1`` with the site name ``External``; the
    company name alone (``Intel_Careers``, ``IntelCareers``) 404s, which is why
    probing by name fails. Its China postings are concentrated in Shanghai and
    are mostly software/AI roles rather than manufacturing test.
    """

    source = "intel"
    label = "Intel"
    cxs_base = "https://intel.wd1.myworkdayjobs.com/wday/cxs/intel/External"
    public_base = "https://intel.wd1.myworkdayjobs.com/External"


class JabilScraper(WorkdayScraper):
    """Jabil — EMS (electronics manufacturing services).

    Shenzhen and Guangzhou are Jabil's China manufacturing bases, so the
    engineering roles here are test/NPI/sustaining rather than R&D — which is
    exactly the shape of the candidate's experience. Board is small in China
    (measured 2026-11-07: 3 Shenzhen + 24 Shanghai via ``searchText``), but the
    Shenzhen postings are the manufacturing-test kind that no other added source
    covers.
    """

    source = "jabil"
    label = "Jabil"
    cxs_base = "https://jabil.wd5.myworkdayjobs.com/wday/cxs/jabil/Jabil_Careers"
    public_base = "https://jabil.wd5.myworkdayjobs.com/Jabil_Careers"


class FlexScraper(WorkdayScraper):
    """Flex — EMS (formerly Flextronics).

    Note the tenant is still ``flextronics`` and lives on ``wd1``. Measured
    2026-11-07: 5 Shenzhen + 1 Shanghai postings.
    """

    source = "flex"
    label = "Flex"
    # Flex exposes a location facet, but passing its id back to the CXS
    # endpoint answers HTTP 400 (the same nested-facet trap Signify hits), so
    # the keyword sweep is used instead.
    use_location_facets = False
    cxs_base = "https://flextronics.wd1.myworkdayjobs.com/wday/cxs/flextronics/Careers"
    public_base = "https://flextronics.wd1.myworkdayjobs.com/Careers"


class AirbusScraper(WorkdayScraper):
    """Airbus — commercial aircraft and defence (European).

    Tenant ``ag`` on ``wd3``, career site ``Airbus``. Airbus China's sites are
    Beijing (HQ), Tianjin (FAL Asia) and Guangzhou; there is no Shanghai or
    Shenzhen presence, so of the configured cities only Guangzhou can match.
    The location facet is nested (Country > Locations) yet the CXS endpoint
    accepts its ids — verified against the Guangzhou facet, unlike Signify/Flex
    where the same shape returns 502/400.
    """

    source = "airbus"
    label = "Airbus"
    cxs_base = "https://ag.wd3.myworkdayjobs.com/wday/cxs/ag/Airbus"
    public_base = "https://ag.wd3.myworkdayjobs.com/Airbus"
