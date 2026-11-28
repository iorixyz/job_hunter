"""Oracle Recruiting Cloud scraper (Dell).

Dell's board runs on Oracle Recruiting Cloud. The search REST endpoint is public
and returns JSON::

    GET https://enterpriseplatform.dell.com/hcmRestApi/resources/latest/
        recruitingCEJobRequisitions
        ?onlyData=true
        &expand=requisitionList.secondaryLocations
        &finder=findReqs;siteNumber=CX_1001,limit=200,offset=0,sortBy=POSTING_DATES_DESC

Three things were learned the hard way while probing this endpoint:

* **``expand`` is mandatory.** Without ``expand=requisitionList.secondaryLocations``
  the response still reports ``TotalJobsCount`` but returns an *empty*
  ``requisitionList`` — it looks like the board is empty when it is not.
* ``keyword=`` searches text, not location: ``keyword=China`` returned postings in
  Texas, Malaysia and Singapore. So locations are matched client-side.
* The posting body is not available from the REST API (``ShortDescriptionStr`` is
  empty and the ``recruitingCEJobRequisitionDetails`` finder rejects Dell's
  requisition ids). The description is therefore read from the public posting
  page's ``og:description`` meta tag, which carries the posting summary.
"""

from __future__ import annotations

import html as _html
import re
from typing import Any, Dict, List, Optional

from ..models import Job, clean_text, parse_date_loose, strip_html
from .base import BaseScraper, ScrapeResult

PAGE_SIZE = 200
_OG_DESCRIPTION = re.compile(
    r'<meta[^>]*property=["\']og:description["\'][^>]*content=["\'](.*?)["\']', re.S | re.I
)
_OG_TITLE = re.compile(
    r'<meta[^>]*property=["\']og:title["\'][^>]*content=["\'](.*?)["\']', re.S | re.I
)


class OracleScraper(BaseScraper):
    """Base class for Oracle Recruiting Cloud career sites."""

    api_base = ""
    public_base = ""
    site_number = ""
    #: Template for the human-facing posting URL.
    job_path = "/hcmUI/CandidateExperience/en/sites/{site}/job/{id}"
    detail_version = "1"

    def scrape(self) -> ScrapeResult:
        result = self.new_result()
        found: Dict[str, Job] = {}
        cutoff = self.cutoff_date()

        try:
            self._scan(result, found, cutoff)
        except Exception as exc:  # noqa: BLE001
            self.log.warning("%s 列表抓取失败: %s", self.label, exc)
            result.ok = False
            result.error = str(exc)
            return result

        result.scanned = len(found)
        self.log.info(
            "%s: %d postings in %s (of %d total)",
            self.label, len(found), ", ".join(self.config.cities), result.scanned,
        )

        pending = [j for j in found.values() if self.needs_detail(j.job_id)]
        self.log.info(
            "%s: %d 个岗位，需抓详情 %d 条（缓存复用 %d 条）",
            self.label, len(found), len(pending), len(found) - len(pending),
        )
        self.enrich_many(
            pending,
            self._enrich,
            max_workers=int(self.cfg.get("detail_workers", 3)),
            deadline=float(self.cfg.get("detail_deadline", 180)),
            label=self.label,
        )

        result.jobs.extend(found.values())
        result.ok = True
        return result

    # ------------------------------------------------------------------ scan
    def _scan(self, result: ScrapeResult, found: Dict[str, Job], cutoff) -> None:
        offset = 0
        max_pages = int(self.cfg.get("max_pages", 5))
        total = 0

        for _ in range(max_pages):
            finder = (
                f"findReqs;siteNumber={self.site_number},"
                f"limit={PAGE_SIZE},offset={offset},sortBy=POSTING_DATES_DESC"
            )
            response = self.http.get(
                f"{self.api_base}/hcmRestApi/resources/latest/recruitingCEJobRequisitions",
                params={
                    "onlyData": "true",
                    "expand": "requisitionList.secondaryLocations",
                    "finder": finder,
                },
                headers={"Accept": "application/json"},
            )
            payload = response.json() or {}
            items = payload.get("items") or [{}]
            block = items[0] if items else {}
            requisitions = block.get("requisitionList") or []
            total = int(block.get("TotalJobsCount") or 0)
            result.pages += 1
            if not requisitions:
                if offset < total:
                    result.partial = True
                    result.add_note("列表未返回全部岗位，下次重试；本次不删除旧岗位")
                break

            for raw in requisitions:
                job = self._build_job(raw)
                if job is None:
                    continue
                posted = parse_date_loose(job.posted_date)
                if posted and posted < cutoff:
                    continue
                found.setdefault(job.key, job)

            offset += PAGE_SIZE
            if offset >= total:
                break
        if offset < total:
            result.partial = True
            result.add_note("列表未返回全部岗位，下次重试；本次不删除旧岗位")

    # ----------------------------------------------------------------- build
    def _location_text(self, raw: Dict[str, Any]) -> str:
        parts = [clean_text(raw.get("PrimaryLocation"))]
        for extra in (raw.get("secondaryLocations") or []):
            if isinstance(extra, dict):
                parts.append(clean_text(extra.get("Name") or extra.get("LocationName")))
            elif extra:
                parts.append(str(extra))
        return ", ".join(p for p in parts if p)

    def _build_job(self, raw: Dict[str, Any]) -> Optional[Job]:
        job_id = clean_text(raw.get("Id"))
        title = clean_text(raw.get("Title"))
        if not job_id or not title:
            return None

        location_text = self._location_text(raw)
        cities = [c for c in self.config.cities if c.lower() in location_text.lower()]
        if not cities:
            return None

        posted = parse_date_loose(raw.get("PostedDate"))
        url = f"{self.public_base}{self.job_path.format(site=self.site_number, id=job_id)}"

        return Job(
            source=self.source,
            job_id=job_id,
            title=title,
            city=" / ".join(cities),
            location=location_text,
            url=url,
            posted_date=posted.isoformat() if posted else None,
            date_source="posted" if posted else "unknown",
            employment_type=clean_text(raw.get("WorkplaceType")),
            extra={
                "country": clean_text(raw.get("PrimaryLocationCountry")),
                "detail_fetched": False,
            },
        )

    def _enrich(self, http, job: Job) -> None:
        response = http.get(job.url, headers={"Accept": "text/html"})
        html = response.text or ""
        description = _OG_DESCRIPTION.search(html)
        if description:
            text = clean_text(_html.unescape(description.group(1)))
            if text:
                job.description = text
        title = _OG_TITLE.search(html)
        if title:
            job.extra["og_title"] = clean_text(_html.unescape(title.group(1)))
        job.extra["detail_fetched"] = True
        job.extra["detail_version"] = self.detail_version


class NokiaScraper(OracleScraper):
    """Nokia — telecom network equipment.

    Nokia runs Oracle's Candidate Experience too, but on its own pod rather than
    a branded host, and jobs.nokia.com's own ``/hcmRestApi`` path 302s to a 404 —
    the pod must be addressed directly.
    """

    source = "nokia"
    label = "Nokia"
    api_base = "https://fa-evmr-saasfaprod1.fa.ocs.oraclecloud.com"
    public_base = "https://jobs.nokia.com"
    site_number = "CX_1"
    job_path = "/en/sites/{site}/job/{id}"


class DellScraper(OracleScraper):
    """Dell Technologies — PCs, servers and peripherals."""

    source = "dell"
    label = "Dell"
    api_base = "https://enterpriseplatform.dell.com"
    public_base = "https://enterpriseplatform.dell.com"
    site_number = "CX_1001"


class EmersonScraper(OracleScraper):
    """Emerson — industrial automation, power and embedded computing.

    Shenzhen runs Emerson's embedded-power/network-energy operation, so the
    engineering roles there are board-level test and validation — close to the
    candidate's VISA/instrument-control experience. Endpoint discovered from the
    careers page: tenant ``hdjq`` on ``us2``, site ``CX_1`` (board of ~1,180
    postings worldwide, filtered client-side by city).
    """

    source = "emerson"
    label = "Emerson"
    api_base = "https://hdjq.fa.us2.oraclecloud.com"
    public_base = "https://hdjq.fa.us2.oraclecloud.com"
    site_number = "CX_1"


class TiScraper(OracleScraper):
    """Texas Instruments: Oracle CX listings plus the complete public JD API."""

    source = "ti"
    label = "Texas Instruments (TI)"
    api_base = "https://edbz.fa.us2.oraclecloud.com"
    public_base = "https://careers.ti.com"
    site_number = "CX"
    job_path = "/en/sites/{site}/job/{id}"

    def _enrich(self, http, job: Job) -> None:
        payload = http.get(
            f"{self.api_base}/hcmRestApi/resources/latest/recruitingCEJobRequisitionDetails",
            params={"onlyData": "true", "expand": "all",
                    "finder": f'ById;Id="{job.job_id}",siteNumber={self.site_number}'},
            headers={"Accept": "application/json"},
        ).json()
        rows = (payload or {}).get("items") or []
        if not rows or str(rows[0].get("Id")) != job.job_id:
            raise ValueError("TI 详情未返回对应岗位")
        raw = rows[0]
        job.description = strip_html("\n\n".join(
            str(raw.get(key) or "").replace("\\n", "\n")
            for key in ("ExternalDescriptionStr", "ExternalResponsibilitiesStr")))
        job.qualifications = strip_html(str(raw.get("ExternalQualificationsStr") or "").replace("\\n", "\n"))
        if not job.description.strip():
            raise ValueError("TI 详情缺少 JD 正文，下次重试")
        posted = parse_date_loose(raw.get("ExternalPostedStartDate"))
        if posted:
            job.posted_date = posted.isoformat()
            job.date_source = "posted"
        job.team = clean_text(raw.get("Category"))
        job.employment_type = clean_text(raw.get("JobSchedule") or raw.get("RequisitionType"))
        job.extra.update(detail_fetched=True, detail_version=self.detail_version,
                         experience_level=clean_text(raw.get("RequisitionType")))
