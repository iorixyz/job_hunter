"""Meta careers scraper (metacareers.com GraphQL).

Meta exposes no public REST API and no posting date. The flow is:

1. ``GET /jobs`` (redirects to ``/jobsearch/``) to obtain the ``LSD`` token and
   the ``datr`` cookie required by the GraphQL endpoint.
2. ``POST /api/graphql/`` with ``CareersJobSearchResultsDataQuery`` to list every
   open requisition with its locations.
3. Filter locally to the target cities, then fetch details only for postings we
   have not already stored (details are cached across runs in ``state.json``).

Because the API rate-limits aggressively, detail requests are throttled and
backed off, and a job already in the store is never re-fetched.
"""

from __future__ import annotations

import json
import re
from typing import Any, Dict, List, Optional

from ..models import Job, clean_text, strip_html
from .base import BaseScraper, ScrapeResult

PAGE_URL = "https://www.metacareers.com/jobs"
GRAPHQL_URL = "https://www.metacareers.com/api/graphql/"
JOB_URL = "https://www.metacareers.com/jobs/{job_id}/"

DOC_SEARCH = "27506805582236862"  # CareersJobSearchResultsDataQuery
DOC_DETAILS = "27371134039243725"  # CandidatePortalJobDetailsViewQuery

_LSD_RE = re.compile(r'"LSD",\[\],\{"token":"([^"]+)"')
_SPIN_RE = re.compile(r'"__spin_r":(\d+),"__spin_b":"([^"]*)","__spin_t":(\d+)')


def _usable_description(text: Optional[str]) -> bool:
    """Reject cached bodies that are actually unparsed JSON.

    Earlier versions stored Meta's ``{"__html": ...}`` wrapper verbatim; those
    entries must be re-fetched rather than shown to the user.
    """
    if not text or len(text) < 30:
        return False
    head = text.lstrip()
    return not (head.startswith("{") and "__html" in head[:80])


class MetaScraper(BaseScraper):
    source = "meta"
    label = "Meta"

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._lsd: Optional[str] = None
        self._spin_r = "0"
        self._spin_b = "trunk"
        self._spin_t = "0"

    def scrape(self) -> ScrapeResult:
        result = self.new_result()
        self._open_session()
        listings = self._fetch_listings(result)

        wanted = self._filter_cities(listings)
        result.scanned = len(wanted)
        self.log.info("Meta: %d postings in %s (of %d total)", len(wanted), ", ".join(self.config.cities), len(listings))

        max_details = int(self.cfg.get("max_detail_fetches", 60))
        detail_interval = float(self.cfg.get("detail_min_interval", 3.0))

        reused = 0
        fetched = 0
        for item in wanted:
            job_id = str(item.get("id") or "")
            if not job_id:
                continue
            cached = self.cached_job(job_id)
            if cached is not None and _usable_description(cached.description):
                job = cached
                job.city = self._city_of(item) or job.city
                job.location = ", ".join(item.get("locations") or []) or job.location
                job.title = clean_text(item.get("title")) or job.title
                reused += 1
                result.jobs.append(job)
                continue

            if fetched >= max_details:
                result.add_note(f"Meta 详情抓取达到上限 {max_details}，其余岗位仅含基本信息")
                continue

            job = self._build_job(item)
            if job is None:
                continue
            self._enrich(job, detail_interval)
            fetched += 1
            result.jobs.append(job)

        result.pages = 1 + fetched
        result.add_note(f"Meta 复用缓存 {reused} 条，新抓取详情 {fetched} 条")
        if not result.jobs and result.notes and len(result.notes) == 1:
            # A listings fetch that yields nothing at all is treated as a failure
            # so the store is not wiped.
            result.ok = False
            result.error = "Meta 未返回任何岗位"
            return result
        result.ok = True
        return result

    # --------------------------------------------------------------- session
    def _open_session(self) -> None:
        """Fetch the search page and extract the tokens GraphQL requires."""
        last_error: Optional[Exception] = None
        for attempt in range(3):
            try:
                body = self.http.get_text(
                    PAGE_URL,
                    headers={
                        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
                        "Sec-Fetch-Dest": "document",
                        "Sec-Fetch-Mode": "navigate",
                        "Sec-Fetch-Site": "none",
                        "Sec-Fetch-User": "?1",
                        "Upgrade-Insecure-Requests": "1",
                    },
                    min_interval=2.0,
                )
            except Exception as exc:  # noqa: BLE001
                last_error = exc
                continue

            lsd = _LSD_RE.search(body)
            if lsd and len(body) > 100_000:
                self._lsd = lsd.group(1)
                spin = _SPIN_RE.search(body)
                if spin:
                    self._spin_r, self._spin_b, self._spin_t = spin.groups()
                return
            last_error = RuntimeError(f"页面未包含 LSD token (len={len(body)})")

        raise RuntimeError(f"无法建立 Meta 会话: {last_error}")

    # -------------------------------------------------------------- graphql
    def _graphql(self, doc_id: str, friendly: str, variables: Dict[str, Any], min_interval: float = 2.0) -> Dict[str, Any]:
        payload = {
            "av": "0",
            "__user": "0",
            "__a": "1",
            "__req": "3",
            "__ccg": "EXCELLENT",
            "dpr": "2",
            "__rev": self._spin_r,
            "__spin_r": self._spin_r,
            "__spin_b": self._spin_b,
            "__spin_t": self._spin_t,
            "fb_api_caller_class": "RelayModern",
            "fb_api_req_friendly_name": friendly,
            "server_timestamps": "true",
            "doc_id": doc_id,
            "variables": json.dumps(variables, separators=(",", ":")),
        }
        if self._lsd:
            payload["lsd"] = self._lsd

        response = self.http.post_form(
            GRAPHQL_URL,
            payload,
            headers={
                "X-FB-LSD": self._lsd or "",
                "X-ASBD-ID": "129477",
                "Origin": "https://www.metacareers.com",
                "Referer": "https://www.metacareers.com/jobsearch/",
                "Accept": "*/*",
                "Sec-Fetch-Dest": "empty",
                "Sec-Fetch-Mode": "cors",
                "Sec-Fetch-Site": "same-origin",
            },
            min_interval=min_interval,
        )
        return response.json()

    def _fetch_listings(self, result: ScrapeResult) -> List[Dict[str, Any]]:
        data = self._graphql(
            DOC_SEARCH,
            "CareersJobSearchResultsDataQuery",
            {"search_input": {"q": ""}, "viewasUserID": None},
            min_interval=2.0,
        )
        block = ((data or {}).get("data") or {}).get("job_search_with_featured_jobs") or {}
        listings = block.get("all_jobs") or []
        if not listings:
            errors = (data or {}).get("errors")
            raise RuntimeError(f"Meta 列表为空: {str(errors)[:200]}")
        return listings

    def _filter_cities(self, listings: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        wanted: List[Dict[str, Any]] = []
        seen = set()
        for item in listings:
            job_id = str(item.get("id") or "")
            if not job_id or job_id in seen:
                continue
            if self._city_of(item):
                seen.add(job_id)
                wanted.append(item)
        return wanted

    def _city_of(self, item: Dict[str, Any]) -> str:
        text = " | ".join(str(loc) for loc in (item.get("locations") or []))
        found = []
        for city in self.config.cities:
            aliases = {"Shanghai": ["shanghai"], "Shenzhen": ["shenzhen"]}.get(city, [city.lower()])
            if any(alias in text.lower() for alias in aliases):
                found.append(city)
        return " / ".join(found)

    # ----------------------------------------------------------------- build
    def _build_job(self, item: Dict[str, Any]) -> Optional[Job]:
        job_id = str(item.get("id") or "").strip()
        title = clean_text(item.get("title"))
        if not job_id or not title:
            return None
        return Job(
            source=self.source,
            job_id=job_id,
            title=title,
            city=self._city_of(item),
            location=", ".join(clean_text(loc) for loc in (item.get("locations") or [])),
            url=JOB_URL.format(job_id=job_id),
            team=", ".join(clean_text(t) for t in (item.get("teams") or [])),
            date_source="first_seen",
        )

    def _enrich(self, job: Job, min_interval: float) -> None:
        try:
            data = self._graphql(
                DOC_DETAILS,
                "CandidatePortalJobDetailsViewQuery",
                {"renderLoggedInView": False, "requisitionID": job.job_id, "viewasUserID": None},
                min_interval=min_interval,
            )
        except Exception as exc:  # noqa: BLE001 - keep the summary-only job
            self.log.debug("Meta detail failed for %s: %s", job.job_id, exc)
            job.date_source = "first_seen"
            return

        block = ((data or {}).get("data") or {}).get("xcp_requisition_job_description") or {}
        if not block:
            return

        description = block.get("description")
        # Meta returns this either as {"__html": "..."} or as a JSON *string*
        # wrapping that object; handle both or raw JSON leaks into the reports.
        if isinstance(description, str) and description.lstrip().startswith("{"):
            try:
                parsed = json.loads(description)
                if isinstance(parsed, dict):
                    description = parsed.get("__html") or ""
            except json.JSONDecodeError:
                pass
        if isinstance(description, dict):
            description = description.get("__html") or ""
        text = strip_html(description)
        if text:
            job.description = text
        if block.get("title"):
            job.title = clean_text(block["title"])
        locations = block.get("locations") or []
        if locations:
            job.location = ", ".join(clean_text(loc) for loc in locations)
            city = self._city_of({"locations": locations})
            if city:
                job.city = city
        departments = block.get("departments") or []
        if departments:
            job.team = ", ".join(clean_text(d) for d in departments)

        quals = []
        for key, heading in (
            ("minimum_qualifications", "Minimum qualifications"),
            ("preferred_qualifications", "Preferred qualifications"),
        ):
            items = block.get(key) or []
            lines = [clean_text(x.get("item")) for x in items if isinstance(x, dict) and x.get("item")]
            if lines:
                quals.append(heading + "\n" + "\n".join(f"• {line}" for line in lines))
        if quals:
            job.qualifications = "\n\n".join(quals)

        # Meta publishes no posting date; first_seen (set by the store) is the
        # only honest signal, so leave posted_date empty and flag the source.
        job.date_source = "first_seen"
