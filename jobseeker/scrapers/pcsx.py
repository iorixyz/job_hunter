"""Eightfold **PCSX** scraper — shared by Qualcomm, Microsoft, HP, Plexus and Ericsson.

These employers run Eightfold's newer PCSX API (the site bundles
``/gen/js/pcsxPwa.<hash>.js``). The route the SPA itself calls is::

    GET https://<host>/api/pcsx/search
        ?domain=<groupId>&location=China&start=0
    GET https://<host>/api/pcsx/position_details
        ?position_id=<id>&domain=<groupId>&hl=en

This supersedes two dead ends worth remembering:

* ``/api/apply/v2/jobs`` — Eightfold's *legacy* route. For these tenants it
  answers ``403 {"message": "Not authorized for PCSX"}``. Not a scraping block;
  just the wrong route.
* Microsoft's old ``gcsservices.careers.microsoft.com`` SuccessFactors host is
  decommissioned (its TLS certificate is now ``*.azureedge.net``, so requests
  fail certificate validation). Microsoft has migrated to Eightfold.

Behaviour that matters:

* Page size is fixed at **10**; ``num``/``limit`` are ignored. Paginate ``start``.
* ``location=`` is a *fuzzy free-text* filter: ``location=Shenzhen`` returns 25
  Microsoft jobs of which only 3 actually list Shenzhen (the rest are Hong Kong
  or Guangzhou). So this scraper queries the country once and then filters
  **client-side** on ``locations`` / ``standardizedLocations``.
* Both hosts rate-limit with HTTP 429 (``Please try again later``, no
  ``Retry-After``). Qualcomm's three host aliases sit in separate buckets, so the
  scraper rotates hosts, then backs off with a sleep.
* The list payload has no description, so each surviving job costs one
  ``position_details`` call — only paid for jobs inside the freshness window.

City mapping: Qualcomm has no posting labelled "Shenzhen"; its
``locations: ["Guangdong, China"]`` postings are its Shenzhen operation and
``standardizedLocations`` only says ``Guangdong Province,CN``. That mapping is
therefore configuration (``sources.qualcomm.extra_locations``) rather than a
guess buried in code, and the raw location string is always preserved on the Job.
"""

from __future__ import annotations

import datetime as _dt
import time
from typing import Any, Dict, List, Optional, Tuple

from ..models import Job, clean_text, strip_html
from .base import BaseScraper, ScrapeResult

PAGE_SIZE = 10
MAX_HOST_ATTEMPTS = 2


class PcsxScraper(BaseScraper):
    """Base for Eightfold PCSX career sites."""

    #: Eightfold groupId (``domain`` query parameter).
    domain = ""
    #: One or more interchangeable origins; rotated when throttled.
    hosts: Tuple[str, ...] = ()
    #: Public site root, used to build absolute job URLs.
    public_base = ""
    #: Which location query to run before client-side filtering.
    country_query = "China"

    detail_version = "1"

    def scrape(self) -> ScrapeResult:
        result = self.new_result()
        found: Dict[str, Job] = {}

        try:
            self._scan(self.country_query, result, found)
        except Exception as exc:  # noqa: BLE001
            self.log.warning("%s 列表抓取失败: %s", self.label, exc)
            result.add_note(f"列表抓取失败: {exc}")
            result.ok = False
            result.error = str(exc)
            return result

        result.scanned = len(found)
        self.log.info(
            "%s: %d postings in %s (of %d China listings)",
            self.label, len(found), ", ".join(self.config.cities), result.pages,
        )

        pending = [j for j in found.values() if self.needs_detail(j.job_id)]
        self.log.info(
            "%s: %d 个岗位，需抓详情 %d 条（缓存复用 %d 条）",
            self.label, len(found), len(pending), len(found) - len(pending),
        )
        self.enrich_many(
            pending,
            self._enrich,
            max_workers=int(self.cfg.get("detail_workers", 2)),
            deadline=float(self.cfg.get("detail_deadline", 180)),
            label=self.label,
        )

        result.jobs.extend(found.values())
        result.ok = True
        return result

    # ------------------------------------------------------------------ scan
    def _scan(self, location: str, result: ScrapeResult, found: Dict[str, Job]) -> None:
        cutoff = self.cutoff_date()
        start = 0
        max_pages = int(self.cfg.get("max_pages", 15))

        for _ in range(max_pages):
            payload = self._api("/api/pcsx/search", {"location": location, "start": start})
            data = payload.get("data") or {}
            positions = data.get("positions") or []
            result.pages += 1
            if not positions:
                break

            for raw in positions:
                job = self._build_job(raw)
                if job is None:
                    continue
                posted = job.effective_date()
                if posted is not None and posted < cutoff:
                    continue
                found.setdefault(job.key, job)

            start += PAGE_SIZE
            if start >= int(data.get("count") or 0):
                break

    def _api(
        self,
        path: str,
        params: Dict[str, Any],
        client=None,
        attempts: int = MAX_HOST_ATTEMPTS,
    ) -> Dict[str, Any]:
        http = client or self.http
        query = dict(params)
        query["domain"] = self.domain
        last: Optional[Exception] = None

        for round_index in range(attempts):
            for host in self.hosts:
                try:
                    response = http.get(
                        f"{host}{path}",
                        params=query,
                        headers={"Accept": "application/json", "Referer": f"{self.public_base}/careers"},
                    )
                    if response.status == 429:
                        last = RuntimeError("HTTP 429 限流")
                        continue
                    return response.json() or {}
                except Exception as exc:  # noqa: BLE001
                    last = exc
            # Every host refused: wait before the next round.
            time.sleep(2.0 * (round_index + 1))
        raise RuntimeError(f"{self.label} PCSX 请求失败: {last}")

    # ----------------------------------------------------------------- build
    def _location_text(self, raw: Dict[str, Any]) -> str:
        parts: List[str] = []
        for key in ("locations", "standardizedLocations"):
            value = raw.get(key)
            if isinstance(value, list):
                parts.extend(str(x) for x in value)
            elif value:
                parts.append(str(value))
        return " ".join(parts)

    def _cities_of(self, raw: Dict[str, Any]) -> List[str]:
        text = self._location_text(raw)
        lower = text.lower()
        cities = [c for c in self.config.cities if c.lower() in lower]
        if cities:
            return cities
        # Province-level postings mapped by configuration (see module docstring).
        for raw_value, mapped in (self.cfg.get("extra_locations") or {}).items():
            if str(raw_value).lower() in lower:
                cities.append(str(mapped))
        return cities

    def _build_job(self, raw: Dict[str, Any]) -> Optional[Job]:
        position_id = str(raw.get("id") or "").strip()
        title = clean_text(raw.get("name"))
        if not position_id or not title:
            return None

        cities = self._cities_of(raw)
        if not cities:
            return None

        path = raw.get("positionUrl") or ""
        url = f"{self.public_base}{path}" if path.startswith("/") else (path or self.public_base)

        posted = self._epoch_to_iso(raw.get("postedTs"))

        return Job(
            source=self.source,
            job_id=str(raw.get("displayJobId") or position_id),
            title=title,
            city=" / ".join(dict.fromkeys(cities)),
            location=self._location_text(raw),
            url=url,
            description=clean_text(raw.get("department")),
            team=clean_text(raw.get("department")),
            posted_date=posted,
            date_source="posted" if posted else "unknown",
            extra={
                "position_id": position_id,
                "work_location_option": clean_text(raw.get("workLocationOption")),
                "detail_fetched": False,
            },
        )

    def _enrich(self, http, job: Job) -> None:
        position_id = (job.extra or {}).get("position_id")
        if not position_id:
            return
        payload = self._api(
            "/api/pcsx/position_details",
            {"position_id": position_id, "hl": "en"},
            client=http,
        )
        detail = payload.get("data") or {}
        description = strip_html(detail.get("jobDescription"))
        if description:
            job.description = description
        if detail.get("publicUrl"):
            job.url = clean_text(detail["publicUrl"])
        job.extra["detail_fetched"] = True
        job.extra["detail_version"] = self.detail_version

    @staticmethod
    def _epoch_to_iso(value: Any) -> Optional[str]:
        try:
            seconds = int(value)
        except (TypeError, ValueError):
            return None
        if seconds <= 0:
            return None
        return _dt.datetime.fromtimestamp(seconds, _dt.timezone.utc).date().isoformat()


class QualcommScraper(PcsxScraper):
    source = "qualcomm"
    label = "Qualcomm"
    domain = "qualcomm.com"
    hosts = (
        "https://careers.qualcomm.com",
        "https://qualcomm.eightfold.ai",
        "https://app.eightfold.ai",
    )
    public_base = "https://careers.qualcomm.com"


class MicrosoftScraper(PcsxScraper):
    source = "microsoft"
    label = "Microsoft"
    domain = "microsoft.com"
    hosts = ("https://apply.careers.microsoft.com",)
    public_base = "https://apply.careers.microsoft.com"


class HpScraper(PcsxScraper):
    """HP Inc. — PCs and printers. (HPE is a separate company on other systems.)

    ``jobs.hp.com`` renders the site but does **not** serve the API
    (``/api/pcsx/search`` there 404s); the PCSX endpoints answer on
    ``apply.hp.com`` and ``hp.eightfold.ai``, which is also where postings'
    ``publicUrl`` points.
    """

    source = "hp"
    label = "HP"
    domain = "hp.com"
    hosts = ("https://apply.hp.com", "https://hp.eightfold.ai")
    public_base = "https://apply.hp.com"


class PlexusScraper(PcsxScraper):
    """Plexus Corp — electronics manufacturing services (EMS)."""

    source = "plexus"
    label = "Plexus"
    domain = "plexus.com"
    hosts = ("https://plexus.eightfold.ai",)
    public_base = "https://plexus.eightfold.ai"


class EricssonScraper(PcsxScraper):
    """Ericsson — telecom network infrastructure (Swedish).

    The board runs Eightfold PCSX on ``jobs.ericsson.com`` (the site bundles
    ``/gen/js/pcsxPwa.<hash>.js`` and postings link to
    ``/careers/job/<id>``), with ``domain=ericsson.com`` — the same layout as
    Qualcomm/Microsoft, so no new parser is needed.

    Worth knowing: Ericsson's China hiring is concentrated outside the
    configured cities (Beijing, Nanjing, Chengdu, Chongqing, Dalian). A full
    ``location=China`` sweep measured on 2026-11-13 returned no Shanghai or
    Shenzhen postings; ``location=Shanghai``/``location=Shenzhen`` answer zero.
    The single target-city hit was a 2027 graduate programme in Guangzhou
    (``2027 New Graduates - RAN Integration Engineer``), which the score gate
    rejects anyway. The source is registered so future openings in the target
    cities are picked up automatically; expect few or zero matches per run.
    """

    source = "ericsson"
    label = "Ericsson"
    domain = "ericsson.com"
    hosts = ("https://jobs.ericsson.com",)
    public_base = "https://jobs.ericsson.com"
