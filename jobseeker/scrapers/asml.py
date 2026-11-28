"""ASML careers scraper (Sitecore Discover search API).

ASML's careers site is a Next.js app whose postings come from **Sitecore
Discover** rather than a conventional ATS. The site bundle ships a public
client-side search key, and the same POST the browser makes can be replayed:

    POST https://discover-euc1.sitecorecloud.io/discover/v2/126200477

**Authentication changed in October 2026.** It used to be a public search key
embedded in ``/_next/static/chunks/66-*.js``, replayed as ``authorization: <key>``.
ASML now mints a short-lived JWT instead:

    POST https://www.asml.com/api/search-token   {"force": false}
      -> {"accessToken": "<jwt>", "accessTokenExpiry": <epoch ms>}

and the Discover call wants ``Authorization: Bearer <jwt>``. The static key
still sits in ``sources.asml.api_key`` as a fallback, but on the current site it
is rejected with HTTP 401 — the token path is what works.

The response envelope changed in the same release: the payload is now a
``widgets`` **array** (was a single ``widget`` object). Both shapes are accepted
below so a revert does not break the source again.

Two quirks worth knowing:

* ``search.content`` must be present (even empty) or no job objects come back.
* ``locale.country`` must be valid for the domain: ``us``/``en`` works, ``cn``
  returns HTTP 400. Results are global regardless of locale.

ASML puts requirements *inside* ``description`` as HTML, so there is no separate
qualifications field — the whole body is stored as the description.
"""

from __future__ import annotations

from typing import Any, Dict, List

from ..models import Job, clean_text, parse_date_loose, strip_html
from .base import BaseScraper, ScrapeResult

ENDPOINT = "https://discover-euc1.sitecorecloud.io/discover/v2/126200477"
TOKEN_URL = "https://www.asml.com/api/search-token"
DEFAULT_KEY = ""
WIDGET_ID = "asml_job_search"
PAGE_URI = "https://www.asml.com/en/careers/find-your-job"
PAGE_SIZE = 100


class AsmlScraper(BaseScraper):
    source = "asml"
    label = "ASML"
    detail_version = "1"

    def scrape(self) -> ScrapeResult:
        result = self.new_result()
        api_key = self.cfg.get("api_key") or DEFAULT_KEY
        endpoint = self.cfg.get("endpoint") or ENDPOINT
        max_pages = int(self.cfg.get("max_pages", 4))

        found: Dict[str, Job] = {}
        for city in self.config.cities:
            try:
                self._scan_city(endpoint, api_key, city, max_pages, result, found)
            except Exception as exc:  # noqa: BLE001
                self.log.warning("ASML %s 抓取失败: %s", city, exc)
                result.add_note(f"{city} 列表抓取失败: {exc}")

        if not found and result.notes:
            result.ok = False
            result.error = "; ".join(result.notes)
            return result

        result.scanned = len(found)
        self.log.info(
            "ASML: %d postings in %s", len(found), ", ".join(self.config.cities)
        )
        result.jobs.extend(found.values())
        result.ok = True
        return result

    # ------------------------------------------------------------------ scan
    def _scan_city(
        self,
        endpoint: str,
        api_key: str,
        city: str,
        max_pages: int,
        result: ScrapeResult,
        found: Dict[str, Job],
    ) -> None:
        cutoff = self.cutoff_date()
        offset = 0

        for _ in range(max_pages):
            payload = self._search(endpoint, api_key, city, offset)
            widget = self._first_widget(payload)
            records = widget.get("content") or []
            result.pages += 1
            if not records:
                break

            for raw in records:
                job = self._build_job(raw, city)
                if job is None:
                    continue
                posted = parse_date_loose(job.posted_date)
                if posted and posted < cutoff:
                    continue
                found.setdefault(job.key, job)

            offset += PAGE_SIZE
            total = int(widget.get("total_item") or 0)
            if len(records) < PAGE_SIZE or offset >= total:
                break

    def _token(self, api_key: str) -> str:
        """Return a bearer token, falling back to the legacy static key.

        Minted per scan and reused for every page: the JWT carries an expiry and
        the endpoint is a real network round-trip to asml.com.
        """
        cached = getattr(self, "_cached_token", None)
        if cached:
            return cached
        try:
            resp = self.http.post_json(
                TOKEN_URL,
                {"force": False},
                headers={"Accept": "application/json",
                         "Referer": "https://www.asml.com/en/careers/find-your-job"},
            )
            token = (resp.json() or {}).get("accessToken") or ""
            if token:
                self._cached_token = f"Bearer {token}"
                return self._cached_token
        except Exception as exc:  # noqa: BLE001
            self.log.warning("ASML: 获取搜索 token 失败，回退到静态密钥: %s", exc)
        return api_key

    @staticmethod
    def _first_widget(payload: Dict[str, Any]) -> Dict[str, Any]:
        """Accept both envelopes: new ``widgets`` array and old ``widget`` object."""
        widgets = payload.get("widgets")
        if isinstance(widgets, list) and widgets:
            return widgets[0] or {}
        widget = payload.get("widget")
        return widget if isinstance(widget, dict) else {}

    def _search(self, endpoint: str, api_key: str, city: str, offset: int) -> Dict[str, Any]:
        body = {
            "context": {
                "page": {"uri": PAGE_URI},
                "locale": {"country": "us", "language": "en"},
            },
            "widget": {
                "items": [
                    {
                        "entity": "content",
                        "rfk_id": WIDGET_ID,
                        "search": {
                            "limit": PAGE_SIZE,
                            "offset": offset,
                            # Required: without it the API returns no job objects.
                            "content": {},
                            "filter": {
                                "type": "and",
                                "filters": [
                                    {"name": "job_city", "type": "anyOf", "values": [city]}
                                ],
                            },
                        },
                    }
                ]
            },
        }
        response = self.http.post_json(
            endpoint,
            body,
            headers={"Accept": "application/json", "Authorization": self._token(api_key)},
        )
        if response.status in (401, 403):
            raise RuntimeError(
                f"ASML 搜索鉴权失败 (HTTP {response.status})："
                "/api/search-token 未返回可用 token，静态密钥也已被拒绝"
            )
        return response.json() or {}

    # ----------------------------------------------------------------- build
    def _build_job(self, raw: Dict[str, Any], city: str) -> Job | None:
        job_id = clean_text(raw.get("job_id") or raw.get("id"))
        title = clean_text(raw.get("name"))
        if not job_id or not title:
            return None

        detected = [
            c
            for c in self.config.cities
            if c.lower()
            in " ".join(
                str(raw.get(k) or "") for k in ("job_city", "job_location", "job_country")
            ).lower()
        ]
        posted = parse_date_loose(raw.get("job_date_posted"))

        return Job(
            source=self.source,
            job_id=job_id,
            title=title,
            city=" / ".join(detected or [city]),
            location=clean_text(raw.get("job_location")),
            url=clean_text(raw.get("url")),
            description=strip_html(raw.get("description")),
            qualifications="",
            team=clean_text(raw.get("job_teams")) if isinstance(raw.get("job_teams"), str) else ", ".join(raw.get("job_teams") or []),
            employment_type=clean_text(raw.get("job_type")),
            posted_date=posted.isoformat() if posted else None,
            date_source="posted" if posted else "unknown",
            extra={
                "experience_levels": raw.get("job_experience_levels"),
                # The full body ships with the search result.
                "detail_fetched": True,
                "detail_version": self.detail_version,
            },
        )
